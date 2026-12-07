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
from rtr.universe.build import build_universe
from rtr.warehouse.store import Warehouse
from rtr.core.settings import Settings, load_settings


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
        if df.is_empty():
            raise ProviderError(f"{ticker} not in universe: run `rtr sync-universe` first")
        return df.row(0, named=True)

    def sync_company(self, ticker: str) -> dict:
        sec = self.resolve(ticker)
        cik = sec["cik"]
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
        facts = self.wh.query("SELECT * FROM xbrl_facts WHERE cik = ?", [sec["cik"]])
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
        res = analyze_company(facts, as_of=as_of, sic=sec.get("sic"), price=price, price_date=price_date,
                              risk_free=rf / 100 if rf is not None else None, beta=beta.get("beta"),
                              name=sec["name"], ticker=ticker.upper())
        res["beta_estimate"] = beta
        sources = [f"SEC XBRL companyfacts CIK {sec['cik']:010d} (facts filed <= {as_of})",
                   f"Price: {px['provider'][-1] + ' ' + str(price_date) if price else 'none'}",
                   f"Risk-free: FRED DGS10 {rf}% on {rf_date}" if rf is not None else "Risk-free: unavailable"]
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
