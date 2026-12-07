"""EUR 10,000 paper portfolio (spec section 38, Paper Portfolio Mode).

- Orders are filled at the close of the first trading day *after* the order date (execution delay),
  never at a price known when the decision was made.
- Costs: ING cost model (fees verified, spreads ESTIMATE). Cash is EUR; US prices converted at the
  USD/EUR rate available on the fill date.
- Positions are derived from the immutable fill log (single source of truth) and can be reconciled
  against an external holdings list.
- Safeguards: kill switch, idempotency keys (duplicate-order prevention), stale-price guard,
  risk-limit veto before any fill, integer shares, no shorts, no leverage.
"""
from __future__ import annotations

import hashlib
import uuid
from dataclasses import dataclass
from datetime import date, timedelta

import polars as pl

from rtr.core.mandate import DEFAULT_MANDATE, Mandate
from rtr.portfolio.costs import IngCostModel
from rtr.portfolio.performance import stats
from rtr.portfolio.risk import Position, check_portfolio
from rtr.warehouse.store import Warehouse

DDL = """
CREATE TABLE IF NOT EXISTS paper_accounts (account VARCHAR PRIMARY KEY, created_at TIMESTAMPTZ, start_date DATE,
  initial_cash_eur DOUBLE, kill_switch BOOLEAN, notes VARCHAR);
CREATE TABLE IF NOT EXISTS paper_orders (order_id VARCHAR PRIMARY KEY, account VARCHAR, idempotency_key VARCHAR UNIQUE,
  created_at TIMESTAMPTZ, order_date DATE, ticker VARCHAR, sector VARCHAR, side VARCHAR, qty INTEGER, reason VARCHAR,
  status VARCHAR, status_detail VARCHAR);
CREATE TABLE IF NOT EXISTS paper_fills (fill_id VARCHAR PRIMARY KEY, order_id VARCHAR, account VARCHAR, fill_date DATE,
  ticker VARCHAR, sector VARCHAR, side VARCHAR, qty INTEGER, price_usd DOUBLE, exec_price_usd DOUBLE, usd_per_eur DOUBLE,
  gross_eur DOUBLE, commission_eur DOUBLE, cash_delta_eur DOUBLE, price_source VARCHAR, fx_source VARCHAR);
CREATE TABLE IF NOT EXISTS audit_log (ts TIMESTAMPTZ, account VARCHAR, event VARCHAR, detail VARCHAR);
"""


class PaperError(RuntimeError):
    pass


@dataclass
class MarketData:
    """Reads prices / FX from the warehouse. Symbols are stored as '<TICKER>.US' (Stooq convention)."""
    wh: Warehouse

    def close_after(self, ticker: str, d: date) -> tuple[date, float, str] | None:
        df = self.wh.query("SELECT px_date, close, provider FROM prices WHERE symbol = ? AND px_date > ? "
                           "ORDER BY px_date LIMIT 1", [f"{ticker}.US", d])
        return None if df.is_empty() else (df["px_date"][0], df["close"][0], df["provider"][0])

    def close_on_or_before(self, ticker: str, d: date) -> tuple[date, float] | None:
        df = self.wh.query("SELECT px_date, close FROM prices WHERE symbol = ? AND px_date <= ? "
                           "ORDER BY px_date DESC LIMIT 1", [f"{ticker}.US", d])
        return None if df.is_empty() else (df["px_date"][0], df["close"][0])

    def usd_per_eur(self, d: date) -> tuple[float, str] | None:
        for sid, src in (("EXR.D.USD.EUR", "ecb"), ("DEXUSEU", "fred")):
            df = self.wh.query("SELECT obs_date, value FROM macro_obs WHERE series_id = ? AND obs_date <= ? "
                               "ORDER BY obs_date DESC LIMIT 1", [sid, d])
            if not df.is_empty() and (d - df["obs_date"][0]).days <= 7:
                return df["value"][0], f"{src}:{sid}@{df['obs_date'][0]}"
        return None

    def trading_days(self, symbol: str, start: date, end: date) -> list[date]:
        return self.wh.query("SELECT px_date FROM prices WHERE symbol = ? AND px_date BETWEEN ? AND ? ORDER BY px_date",
                             [symbol, start, end])["px_date"].to_list()


class PaperPortfolio:
    def __init__(self, wh: Warehouse, account: str = "paper-eur-10k", mandate: Mandate = DEFAULT_MANDATE,
                 costs: IngCostModel = IngCostModel(), max_price_age_days: int = 5):
        self.wh, self.account, self.mandate, self.costs = wh, account, mandate, costs
        self.md = MarketData(wh)
        self.max_price_age_days = max_price_age_days
        self.wh.con.execute(DDL)

    # ----- account -----
    def open(self, start_date: date) -> None:
        if not self.wh.query("SELECT 1 FROM paper_accounts WHERE account = ?", [self.account]).is_empty():
            return
        self.wh.con.execute("INSERT INTO paper_accounts VALUES (?, now(), ?, ?, false, 'simulated, no real money')",
                            [self.account, start_date, self.mandate.initial_capital])
        self._audit("open", f"initial cash {self.mandate.initial_capital} EUR, start {start_date}")

    def _acct(self) -> dict:
        df = self.wh.query("SELECT * FROM paper_accounts WHERE account = ?", [self.account])
        if df.is_empty():
            raise PaperError("account not opened")
        return df.row(0, named=True)

    def set_kill_switch(self, on: bool, reason: str) -> None:
        self.wh.con.execute("UPDATE paper_accounts SET kill_switch = ? WHERE account = ?", [on, self.account])
        self._audit("kill_switch", f"{'ON' if on else 'OFF'}: {reason}")

    def _audit(self, event: str, detail: str) -> None:
        self.wh.con.execute("INSERT INTO audit_log VALUES (now(), ?, ?, ?)", [self.account, event, detail])

    # ----- state from fills -----
    def fills(self) -> pl.DataFrame:
        return self.wh.query("SELECT * FROM paper_fills WHERE account = ? ORDER BY fill_date, fill_id", [self.account])

    def cash(self, as_of: date | None = None) -> float:
        f = self.fills()
        if as_of is not None and not f.is_empty():
            f = f.filter(pl.col("fill_date") <= as_of)
        return self._acct()["initial_cash_eur"] + (f["cash_delta_eur"].sum() if not f.is_empty() else 0.0)

    def holdings(self, as_of: date | None = None) -> dict[str, dict]:
        f = self.fills()
        if as_of is not None and not f.is_empty():
            f = f.filter(pl.col("fill_date") <= as_of)
        out: dict[str, dict] = {}
        for r in f.iter_rows(named=True):
            h = out.setdefault(r["ticker"], {"qty": 0, "sector": r["sector"], "cost_eur": 0.0})
            if r["side"] == "buy":
                h["cost_eur"] += -r["cash_delta_eur"]
                h["qty"] += r["qty"]
            else:
                avg = h["cost_eur"] / h["qty"] if h["qty"] else 0.0
                h["cost_eur"] -= avg * r["qty"]
                h["qty"] -= r["qty"]
        return {k: v for k, v in out.items() if v["qty"] != 0}

    # ----- orders -----
    def submit(self, order_date: date, ticker: str, side: str, qty: int, sector: str, reason: str,
               idempotency_key: str | None = None) -> str:
        if side not in ("buy", "sell"):
            raise PaperError("side must be buy or sell")
        if not isinstance(qty, int) or qty <= 0:
            raise PaperError("qty must be a positive integer")
        if not reason or len(reason.strip()) < 10:
            raise PaperError("every order needs a documented reason / thesis reference")
        key = idempotency_key or hashlib.sha256(f"{self.account}|{order_date}|{ticker}|{side}|{qty}".encode()).hexdigest()[:20]
        dup = self.wh.query("SELECT order_id FROM paper_orders WHERE idempotency_key = ?", [key])
        if not dup.is_empty():
            self._audit("duplicate_rejected", key)
            return dup["order_id"][0]
        oid = uuid.uuid4().hex[:12]
        status, detail = "pending", ""
        if self._acct()["kill_switch"]:
            status, detail = "rejected", "kill switch active"
        self.wh.con.execute("INSERT INTO paper_orders VALUES (?, ?, ?, now(), ?, ?, ?, ?, ?, ?, ?, ?)",
                            [oid, self.account, key, order_date, ticker.upper(), sector, side, qty, reason, status, detail])
        self._audit("order", f"{oid} {side} {qty} {ticker} -> {status} {detail}")
        return oid

    def _set_status(self, oid: str, status: str, detail: str) -> None:
        self.wh.con.execute("UPDATE paper_orders SET status = ?, status_detail = ? WHERE order_id = ?", [status, detail, oid])
        self._audit("order_status", f"{oid} {status} {detail}")

    def process(self, through: date) -> list[dict]:
        """Fill pending orders whose next trading day close is available and <= `through`."""
        results = []
        pending = self.wh.query("SELECT * FROM paper_orders WHERE account = ? AND status = 'pending' ORDER BY created_at",
                                [self.account])
        for o in pending.iter_rows(named=True):
            results.append(self._try_fill(o, through))
        return results

    def _try_fill(self, o: dict, through: date) -> dict:
        oid, t = o["order_id"], o["ticker"]
        if self._acct()["kill_switch"]:
            self._set_status(oid, "rejected", "kill switch active")
            return {"order_id": oid, "status": "rejected", "detail": "kill switch active"}
        nxt = self.md.close_after(t, o["order_date"])
        if nxt is None or nxt[0] > through:
            return {"order_id": oid, "status": "pending", "detail": "no next-day close yet"}
        fill_date, px, src = nxt
        if (fill_date - o["order_date"]).days > self.max_price_age_days + 2:
            self._set_status(oid, "rejected", f"stale data: next price {fill_date} too far after order")
            return {"order_id": oid, "status": "rejected", "detail": "stale data"}
        fx = self.md.usd_per_eur(fill_date)
        if fx is None:
            return {"order_id": oid, "status": "pending", "detail": "no USD/EUR rate within 7 days"}
        usd_per_eur, fx_src = fx
        side, qty = o["side"], o["qty"]
        exec_px = self.costs.execution_price(px, side)
        gross_eur = exec_px * qty / usd_per_eur
        comm = self.costs.commission(gross_eur)
        cash_delta = -(gross_eur + comm) if side == "buy" else gross_eur - comm
        hold = self.holdings(fill_date)
        if side == "sell" and hold.get(t, {}).get("qty", 0) < qty:
            self._set_status(oid, "rejected", "sell exceeds holding (no short selling)")
            return {"order_id": oid, "status": "rejected", "detail": "no short selling"}
        # pro-forma risk check at fill prices (risk management has veto authority)
        new_hold = {k: dict(v) for k, v in hold.items()}
        h = new_hold.setdefault(t, {"qty": 0, "sector": o["sector"]})
        h["qty"] += qty if side == "buy" else -qty
        positions = []
        for k, v in new_hold.items():
            if v["qty"] == 0:
                continue
            p = px if k == t else (self.md.close_on_or_before(k, fill_date) or (None, None))[1]
            if p is None:
                self._set_status(oid, "rejected", f"no price to value existing holding {k}")
                return {"order_id": oid, "status": "rejected", "detail": "valuation gap"}
            positions.append(Position(k, v["sector"], v["qty"], p / usd_per_eur))
        violations = check_portfolio(positions, self.cash(fill_date) + cash_delta, self.mandate)
        if side == "buy" and violations:
            self._set_status(oid, "vetoed", "; ".join(violations))
            return {"order_id": oid, "status": "vetoed", "detail": violations}
        fid = uuid.uuid4().hex[:12]
        self.wh.con.execute("INSERT INTO paper_fills VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", [
            fid, oid, self.account, fill_date, t, o["sector"], side, qty, px, exec_px, usd_per_eur, gross_eur, comm,
            cash_delta, src, fx_src])
        self._set_status(oid, "filled", f"{fill_date} @ {exec_px:.4f} USD, commission {comm:.2f} EUR")
        return {"order_id": oid, "status": "filled", "fill_date": fill_date, "cash_delta_eur": cash_delta}

    # ----- valuation & reconciliation -----
    def nav_series(self, start: date, end: date, bench: str = "SPY") -> pl.DataFrame:
        days = self.md.trading_days(f"{bench}.US", start, end)
        rows = []
        for d in days:
            fx = self.md.usd_per_eur(d)
            if fx is None:
                continue
            val = 0.0
            ok = True
            for k, v in self.holdings(d).items():
                p = self.md.close_on_or_before(k, d)
                if p is None:
                    ok = False
                    break
                val += v["qty"] * p[1] / fx[0]
            b = self.md.close_on_or_before(bench, d)
            if ok and b:
                rows.append({"date": d, "nav_eur": self.cash(d) + val, "cash_eur": self.cash(d),
                             "bench_eur": b[1] / fx[0]})
        return pl.DataFrame(rows)

    def performance(self, start: date, end: date) -> dict:
        s = self.nav_series(start, end)
        if s.is_empty():
            return {"status": "insufficient_data"}
        out = stats(s["nav_eur"].to_list(), s["bench_eur"].to_list())
        out["benchmark"] = "SPY price return in EUR (dividends NOT included: understates the total-return benchmark)"
        return out

    def reconcile(self, external: dict[str, int]) -> dict:
        """Compare fill-derived holdings to an external holdings list (e.g. a broker export)."""
        internal = {k: v["qty"] for k, v in self.holdings().items()}
        keys = set(internal) | set(external)
        diffs = {k: {"internal": internal.get(k, 0), "external": external.get(k, 0)}
                 for k in keys if internal.get(k, 0) != external.get(k, 0)}
        self._audit("reconcile", f"{len(diffs)} differences")
        return {"matched": not diffs, "differences": diffs}
