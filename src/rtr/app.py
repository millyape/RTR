"""Wiring: settings -> HTTP client -> warehouse -> providers -> research."""
from __future__ import annotations

import json
import uuid
from datetime import date
from pathlib import Path

import polars as pl

from rtr import __version__
from rtr.core.provenance import utcnow
from rtr.data.http import HttpClient, ProviderError, default_policies
from rtr.data.providers.macro import CORE_FRED_SERIES, MacroProvider
from rtr.data.providers.prices import PriceProvider
from rtr.data.providers.sec import SecProvider
from rtr.reports.company_report import render
from rtr.research.company import analyze_company, estimate_beta
from rtr.research.consensus import consensus_comparison
from rtr.universe.build import build_universe
from rtr.warehouse.store import Warehouse
from rtr.core.settings import Settings, load_settings


# Successor CIK -> predecessor CIKs whose filings carry the same business's history.
# 2115436 ExxonMobil Holdings Corp took over the XOM ticker from Exxon Mobil Corp (CIK 34088), as seen in
# SEC company_tickers_exchange.json on 2026-12-07.
CIK_PREDECESSORS: dict[int, list[int]] = {2115436: [34088]}


class Rtr:
    def __init__(self, settings: Settings | None = None, transport=None):
        self.s = settings or load_settings()
        self.s.ensure_dirs()
        self.wh = Warehouse(self.s.db_path)
        self.http = HttpClient(self.s.cache_dir, self.s.raw_dir, default_policies(self.s.sec_user_agent),
                               transport=transport, offline=self.s.offline, on_request=self.wh.log_request)

    # ----- providers -----
    def sec(self) -> SecProvider:
        return SecProvider(self.http, self.wh, self.s.sec_user_agent)

    def _health(self, provider, fn):
        try:
            out = fn()
            self.wh.log_health(provider, True, f"ok: {out}")
            return out
        except ProviderError as e:
            self.wh.log_health(provider, False, str(e)[:500])
            raise

    def sync_universe(self) -> int:
        return len(self._health("sec", lambda: self.sec().sync_tickers()))

    def resolve(self, ticker: str) -> dict:
        df = self.wh.query("SELECT * FROM securities WHERE ticker = ? ORDER BY ingested_at DESC LIMIT 1", [ticker.upper()])
        if df.is_empty() and "." in ticker:   # SEC lists class shares with a dash (BRK-B)
            df = self.wh.query("SELECT * FROM securities WHERE ticker = ? ORDER BY ingested_at DESC LIMIT 1",
                               [ticker.upper().replace(".", "-")])
        if df.is_empty():
            raise ProviderError(f"{ticker} not in universe: run `rtr sync-universe` first")
        return df.row(0, named=True)

    def facts_for(self, sec: dict) -> pl.DataFrame:
        """XBRL facts of the filer plus any predecessor filer (e.g. after a holding-company reorganisation)."""
        ciks = [sec["cik"], *CIK_PREDECESSORS.get(sec["cik"], [])]
        return self.wh.query(f"SELECT * FROM xbrl_facts WHERE cik IN ({','.join('?' * len(ciks))})", ciks)

    def sync_company(self, ticker: str) -> dict:
        sec = self.resolve(ticker)
        cik = sec["cik"]
        for pred in CIK_PREDECESSORS.get(cik, []):
            self._health("sec", lambda p=pred: self.sec().sync_company_facts(p))
        meta = self._health("sec", lambda: self.sec().sync_submissions(cik))
        n = self._health("sec", lambda: self.sec().sync_company_facts(cik))
        self.wh.con.execute("UPDATE securities SET sic = ?, sic_description = ?, fiscal_year_end = ? WHERE cik = ?",
                            [meta["sic"], meta["sic_description"], meta["fiscal_year_end"], cik])
        return {"cik": cik, "new_facts": n, **meta}

    def sync_macro(self) -> dict:
        mp = MacroProvider(self.http, self.wh)
        out = {}
        for sid in CORE_FRED_SERIES:
            out[sid] = self._health("fred", lambda sid=sid: mp.sync_fred(sid))
        out["EUR/USD"] = self._health("ecb", lambda: mp.sync_ecb_fx("USD"))
        return out

    def sync_prices(self, ticker: str, provider: str = "tiingo") -> int:
        pp = PriceProvider(self.http, self.wh, self.s.alphavantage_key, self.s.tiingo_key)
        if provider == "tiingo":
            return self._health("tiingo", lambda: pp.sync_tiingo(ticker))
        if provider == "alphavantage":
            return self._health("alphavantage", lambda: pp.sync_alphavantage(ticker))
        return self._health("stooq", lambda: pp.sync_stooq(f"{ticker}.US"))

    # ----- reads -----
    def latest_macro(self, series: str, as_of: date) -> tuple[float | None, date | None]:
        df = self.wh.query("SELECT obs_date, value FROM macro_obs WHERE series_id = ? AND obs_date <= ? "
                           "ORDER BY obs_date DESC LIMIT 1", [series, as_of])
        return (None, None) if df.is_empty() else (df["value"][0], df["obs_date"][0])

    def prices(self, symbol: str) -> pl.DataFrame:
        return self.wh.query("SELECT * FROM prices WHERE symbol = ? ORDER BY px_date", [symbol])

    def analyze(self, ticker: str, as_of: date | None = None, write: bool = True) -> dict:
        as_of = as_of or date.today()
        sec = self.resolve(ticker)
        facts = self.facts_for(sec)
        sym = f"{ticker.upper()}.US"
        px = self.prices(sym).filter(pl.col("px_date") <= as_of)
        price = price_date = None
        if not px.is_empty():
            price, price_date = px["close"][-1], px["px_date"][-1]
        rf, rf_date = self.latest_macro("DGS10", as_of)
        spy = self.prices("SPY.US").filter(pl.col("px_date") <= as_of)
        beta = estimate_beta(px, spy)
        run_id = uuid.uuid4().hex[:12]
        started = utcnow()
        from rtr.data.providers.fluere_capture import consensus_for
        cons = consensus_for(self.wh, ticker, as_of)
        res = analyze_company(facts, as_of=as_of, sic=sec.get("sic"), price=price, price_date=price_date,
                              risk_free=rf / 100 if rf is not None else None, beta=beta.get("beta"),
                              name=sec["name"], ticker=ticker.upper(),
                              consensus_growth=cons["revenue_cagr"] if cons else None, price_history=px)
        res["beta_estimate"] = beta
        res["consensus"] = consensus_comparison(res, cons)
        if res.get("status") == "ok":
            from rtr.forensics.scores import is_financial
            from rtr.research.verdict import fair_value, historical_multiples, verdict
            hist = historical_multiples(res["statements"], res["metrics"], facts, px, as_of)
            res["multiples_history"] = hist
            res["fair_value"] = fair_value(res, hist, is_financial(sec.get("sic")))
        else:
            res["fair_value"] = {"methods": {}, "fair": None}
        from rtr.research.verdict import verdict as _verdict
        res["verdict"] = _verdict(res, res["fair_value"])
        sources = [f"SEC XBRL companyfacts CIK {sec['cik']:010d} (facts filed <= {as_of})",
                   f"Price: {px['provider'][-1] + ' ' + str(price_date) if price else 'none'}",
                   f"Risk-free: FRED DGS10 {rf}% on {rf_date}" if rf is not None else "Risk-free: unavailable"]
        if res["consensus"]:
            sources.append(f"Analyst consensus: Capital Fluere (browser capture {res['consensus']['captured_at']}, "
                           "secondary source, not verified against primary data)")
        res["_sources"] = sources
        out_path = None
        if write:
            md = render(res, sources)
            out_path = self.s.reports_dir / f"{ticker.upper()}_{as_of.isoformat()}_{run_id}.md"
            out_path.write_text(md)
        self.wh.con.execute("INSERT INTO research_runs VALUES (?, 'company_analysis', ?, ?, now(), ?, ?, ?, ?, ?)",
                            [run_id, ticker.upper(), started, res.get("status"), __version__,
                             res.get("inputs_hash"), str(out_path) if out_path else None,
                             json.dumps({"dq": res["data_quality"]["status"]})])
        res["report_path"] = str(out_path) if out_path else None
        return res

    def dashboard(self, tickers: list[str] | None = None, as_of: date | None = None) -> Path:
        from rtr.reports.dashboard import build, company_payload
        as_of = as_of or date.today()
        if not tickers:
            tickers = [r[0] for r in self.wh.con.execute(
                "SELECT subject FROM research_runs WHERE kind = 'company_analysis' GROUP BY subject "
                "ORDER BY min(started_at)").fetchall()]
        spy = self.prices("SPY.US").filter(pl.col("px_date") <= as_of)
        companies = []
        for t in tickers:
            res = self.analyze(t, as_of, write=False)
            res["ticker"] = t.upper()
            px = self.prices(f"{t.upper()}.US").filter(pl.col("px_date") <= as_of)
            companies.append(company_payload(res, px, spy, res.pop("_sources", [])))
        paper = None
        try:
            from rtr.portfolio.paper import PaperPortfolio
            pp = PaperPortfolio(self.wh)
            paper = {"cash": pp.cash(), "holdings": pp.holdings()}
        except Exception:  # no paper account opened yet
            paper = None
        out = self.s.reports_dir / "dashboard.html"
        out.write_text(build(companies, paper))
        return out

    def sync_backtest_universe(self, tickers: list[str], pause_s: float = 75.0, log=print) -> dict:
        """Fill SEC facts + Tiingo prices for a list. Tiingo's free tier is rate-limited per hour, so this
        waits `pause_s` between price downloads and skips tickers that already have recent prices."""
        import time
        done, failed = [], {}
        for i, t in enumerate(tickers, 1):
            try:
                have = self.wh.query("SELECT count(*) AS n, max(px_date) AS last FROM prices WHERE symbol = ?",
                                     [f"{t.upper()}.US"])
                if not self.wh.query("SELECT 1 FROM xbrl_facts f JOIN securities s ON f.cik = s.cik "
                                     "WHERE s.ticker = ? LIMIT 1", [t.upper()]).height:
                    self.sync_company(t)
                if have["n"][0] < 1000:
                    self.sync_prices(t, "tiingo")
                    time.sleep(pause_s)
                done.append(t)
                log(f"[{i}/{len(tickers)}] {t} ok")
            except Exception as e:  # keep going; report at the end
                failed[t] = str(e)[:200]
                log(f"[{i}/{len(tickers)}] {t} FAILED: {str(e)[:120]}")
        return {"done": done, "failed": failed}

    def backtest_data(self, tickers: list[str]):
        from rtr.backtest.engine import Data
        facts, sic, prices, names = {}, {}, {}, {}
        for t in tickers:
            try:
                sec = self.resolve(t)
            except Exception:
                continue
            f = self.facts_for(sec)
            px = self.prices(f"{t.upper()}.US").select(["px_date", "close", "adj_close"]).drop_nulls()
            if f.is_empty() or px.height < 500:
                continue
            facts[t.upper()], sic[t.upper()], prices[t.upper()], names[t.upper()] = f, sec.get("sic"), px, sec["name"]
        spy = self.prices("SPY.US").select(["px_date", "close", "adj_close"]).drop_nulls()
        fx = self.wh.query("SELECT obs_date, value FROM macro_obs WHERE series_id = 'DEXUSEU' AND value IS NOT NULL ORDER BY obs_date")
        rf = self.wh.query("SELECT obs_date, value FROM macro_obs WHERE series_id = 'DGS10' AND value IS NOT NULL ORDER BY obs_date")
        return Data(facts=facts, sic=sic, prices=prices, spy=spy, fx=fx, rf=rf, names=names)

    def ingest_fluere(self, path) -> int:
        from rtr.data.providers.fluere_capture import ingest, load_capture_file
        return sum(ingest(self.wh, c) for c in load_capture_file(path))

    def status(self) -> dict:
        q = lambda s: self.wh.con.execute(s).fetchall()  # noqa: E731
        return {
            "version": __version__, "home": str(self.s.home),
            "tables": {t: self.wh.count(t) for t in ("securities", "xbrl_facts", "filings", "macro_obs", "prices",
                                                     "snapshots", "research_runs", "request_log")},
            "provider_health": q("SELECT provider, CAST(max(ts) AS VARCHAR), bool_and(ok) FILTER (WHERE ts > now() - INTERVAL 1 DAY), "
                                 "count(*) FROM provider_health GROUP BY provider"),
            "http": self.http.stats,
            "storage_bytes": sum(p.stat().st_size for p in Path(self.s.home).rglob("*") if p.is_file()),
        }
