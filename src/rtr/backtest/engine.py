"""Point-in-time backtest of the RTR valuation strategy.

Rules are fixed in `StrategyParams` before any run; nothing here is fitted to results.

At each rebalance date t (first trading day of each quarter):
  1. For every ticker, rebuild the analysis exactly as it would have looked at t: only SEC facts
     filed <= t-1, prices <= t-1, the 10y Treasury yield on t-1, beta from the 2 years before t.
  2. Eligible = verdict UNDERVALUED, confidence MEDIUM or HIGH (or LOW if params allow), forensics not
     red, no recent data-quality error.
  3. Hold the top `max_positions` by upside to fair value, equal weight, capped at `max_weight`,
     keeping at least `min_cash`. Positions whose upside fell below `sell_below_upside` are sold.
  4. Orders fill at the close of t (signals use t-1 data), with ING commissions, FX margin and half
     spread from IngCostModel; whole shares only; EUR account, USD stocks converted with FRED DEXUSEU.
Daily NAV in EUR uses adjusted closes (dividends reinvested, before tax; German withholding and
Abgeltungsteuer are NOT modelled).
"""
from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field
from datetime import date, timedelta

import numpy as np
import polars as pl

from rtr.forensics.scores import is_financial
from rtr.portfolio.costs import IngCostModel
from rtr.research.company import analyze_company, estimate_beta
from rtr.research.verdict import fair_value, historical_multiples, verdict


@dataclass(frozen=True)
class StrategyParams:
    max_positions: int = 6
    max_weight: float = 0.15
    min_cash: float = 0.10
    min_confidence: str = "MEDIUM"        # LOW | MEDIUM | HIGH
    min_upside: float = 0.15              # = the UNDERVALUED band
    sell_below_upside: float = 0.0        # sell once price reaches fair value
    rebalance: str = "quarterly"
    initial_eur: float = 10_000.0
    mc_draws: int = 200                   # DCF Monte Carlo is not used for signals; keep it cheap
    park_in_spy: bool = False             # variant: hold uninvested money (above min_cash) in SPY instead of cash


CONF_RANK = {"LOW": 0, "MEDIUM": 1, "HIGH": 2}


@dataclass
class Data:
    facts: dict[str, pl.DataFrame]
    sic: dict[str, int | None]
    prices: dict[str, pl.DataFrame]       # px_date, close, adj_close (USD)
    spy: pl.DataFrame
    fx: pl.DataFrame                      # obs_date, value = USD per EUR (FRED DEXUSEU)
    rf: pl.DataFrame                      # obs_date, value = 10y yield in percent (FRED DGS10)
    names: dict[str, str] = field(default_factory=dict)


def _asof(df: pl.DataFrame, col: str, d: date, val: str):
    hit = df.filter(pl.col(col) <= d)
    return None if hit.is_empty() else hit[val][-1]


def rebalance_dates(trading_days: list[date], start: date, end: date, freq: str = "quarterly") -> list[date]:
    out, seen = [], set()
    for d in trading_days:
        if d < start or d > end:
            continue
        key = (d.year, (d.month - 1) // 3) if freq == "quarterly" else (d.year, d.month)
        if key not in seen:
            seen.add(key)
            out.append(d)
    return out


def signal(data: Data, ticker: str, t: date, params: StrategyParams) -> dict:
    """The verdict for `ticker` as it would have been computed with data up to the day before t."""
    cut = t - timedelta(days=1)
    facts = data.facts[ticker].filter(pl.col("filed") <= cut)
    px = data.prices[ticker].filter(pl.col("px_date") <= cut)
    if facts.is_empty() or px.is_empty():
        return {"ticker": ticker, "label": "NO VERDICT", "reason": "no data yet"}
    price, pdate = px["close"][-1], px["px_date"][-1]
    if (cut - pdate).days > 7:
        return {"ticker": ticker, "label": "NO VERDICT", "reason": "stale price"}
    rf = _asof(data.rf, "obs_date", cut, "value")
    spy = data.spy.filter(pl.col("px_date") <= cut)
    beta = estimate_beta(px.tail(600), spy.tail(600)).get("beta")
    res = analyze_company(facts, as_of=cut, sic=data.sic.get(ticker), price=price, price_date=pdate,
                          risk_free=rf / 100 if rf is not None else None, beta=beta, ticker=ticker,
                          mc_draws=params.mc_draws, price_history=px)
    if res.get("status") != "ok":
        return {"ticker": ticker, "label": "NO VERDICT", "reason": "insufficient statements"}
    hist = historical_multiples(res["statements"], res["metrics"], facts, px, cut)
    fv = fair_value(res, hist, is_financial(data.sic.get(ticker)))
    vd = verdict(res, fv)
    return {"ticker": ticker, "label": vd["label"], "confidence": vd.get("confidence"), "fair": fv.get("fair"),
            "price": price, "upside": fv.get("upside"), "forensics": (res.get("forensics") or {}).get("status"),
            "methods": fv.get("methods")}


def select(signals: list[dict], params: StrategyParams) -> list[dict]:
    ok = [s for s in signals if s["label"] == "UNDERVALUED" and s.get("upside") is not None
          and s["upside"] >= params.min_upside and s.get("forensics") != "red"
          and CONF_RANK.get(s.get("confidence") or "LOW", 0) >= CONF_RANK[params.min_confidence]]
    return sorted(ok, key=lambda s: -s["upside"])[:params.max_positions]


def run(data: Data, start: date, end: date, params: StrategyParams = StrategyParams(),
        costs: IngCostModel = IngCostModel(), progress=None, signal_cache: dict | None = None) -> dict:
    days = sorted(set(data.spy.filter((pl.col("px_date") >= start) & (pl.col("px_date") <= end))["px_date"].to_list()))
    if len(days) < 30:
        raise ValueError("not enough benchmark trading days in range")
    rdates = set(rebalance_dates(days, start, end, params.rebalance))
    px_idx = {t: dict(zip(df["px_date"].to_list(), zip(df["close"].to_list(), df["adj_close"].to_list())))
              for t, df in data.prices.items()}
    px_idx["__SPY__"] = dict(zip(data.spy["px_date"].to_list(), zip(data.spy["close"].to_list(), data.spy["adj_close"].to_list())))
    fx_rows = data.fx.sort("obs_date")
    fx_dates, fx_vals = fx_rows["obs_date"].to_list(), fx_rows["value"].to_list()

    def fx_on(d):  # USD per EUR, last observation on or before d
        import bisect
        i = bisect.bisect_right(fx_dates, d) - 1
        return fx_vals[i] if i >= 0 else None

    cash = params.initial_eur
    units: dict[str, float] = {}      # adjusted-price units (shares * close / adj_close at entry)
    shares: dict[str, int] = {}
    last_adj: dict[str, float] = {}
    nav, trades, holdings_log, signals_log = [], [], [], []
    cache = signal_cache if signal_cache is not None else {}
    for d in days:
        fx = fx_on(d)
        if d in rdates and fx:
            key = d.isoformat()
            if key not in cache:
                cache[key] = [signal(data, t, d, params) for t in data.prices]
                if progress:
                    progress(d)
            sigs = cache[key]
            signals_log.append({"date": key, "signals": sigs})
            chosen = select(sigs, params)
            target = {s["ticker"] for s in chosen}
            by = {s["ticker"]: s for s in sigs}
            # sells: not in target, or reached fair value
            for t in list(shares):
                if t == "__SPY__":
                    continue
                s = by.get(t, {})
                if t not in target or (s.get("upside") is not None and s["upside"] < params.sell_below_upside):
                    p = px_idx[t].get(d)
                    if not p:
                        continue
                    exec_usd = costs.execution_price(p[0], "sell")
                    gross_eur = shares[t] * exec_usd / fx
                    fee = costs.commission(gross_eur)
                    cash += gross_eur - fee
                    trades.append({"date": key, "ticker": t, "side": "sell", "shares": shares[t], "price_usd": p[0],
                                   "value_eur": gross_eur, "fee_eur": fee, "upside_at_signal": s.get("upside")})
                    del shares[t], units[t]
            # buys: equal weight of current NAV, capped
            port_val = cash + sum(units[t] * px_idx[t][d][1] / fx for t in units if d in px_idx[t])
            per = min(params.max_weight, (1 - params.min_cash) / max(params.max_positions, 1)) * port_val
            if "__SPY__" in shares:
                # free up parked money for the new stock buys (sell only what is needed, whole shares)
                new = [s for s in chosen if s["ticker"] not in shares]
                need = len(new) * per * 1.01 - (cash - params.min_cash * port_val)
                p = px_idx["__SPY__"].get(d)
                if need > 0 and p:
                    ex = costs.execution_price(p[0], "sell")
                    n = min(shares["__SPY__"], math.ceil(need * fx / ex))
                    g = n * ex / fx
                    fee = costs.commission(g)
                    cash += g - fee
                    trades.append({"date": key, "ticker": "SPY", "side": "sell", "shares": n, "price_usd": p[0],
                                   "value_eur": g, "fee_eur": fee, "parking": True})
                    if n == shares["__SPY__"]:
                        del shares["__SPY__"], units["__SPY__"]
                    else:
                        units["__SPY__"] *= (shares["__SPY__"] - n) / shares["__SPY__"]
                        shares["__SPY__"] -= n
            for s in chosen:
                t = s["ticker"]
                if t in shares:
                    continue
                p = px_idx[t].get(d)
                if not p:
                    continue
                exec_usd = costs.execution_price(p[0], "buy")
                n = math.floor(per * fx / exec_usd)
                if n < 1:
                    continue
                gross_eur = n * exec_usd / fx
                fee = costs.commission(gross_eur)
                if gross_eur + fee > cash - params.min_cash * port_val:
                    continue
                cash -= gross_eur + fee
                shares[t] = n
                units[t] = n * p[0] / p[1]
                trades.append({"date": key, "ticker": t, "side": "buy", "shares": n, "price_usd": p[0],
                               "value_eur": gross_eur, "fee_eur": fee, "upside_at_signal": s["upside"],
                               "fair_at_signal": s["fair"], "confidence": s.get("confidence")})
            if params.park_in_spy:
                p = px_idx["__SPY__"].get(d)
                stock_val = sum(units[t] * px_idx[t][d][1] / fx for t in units if t != "__SPY__" and d in px_idx[t])
                spy_val = units.get("__SPY__", 0) * p[1] / fx if p and "__SPY__" in units else 0.0
                nav_now = cash + stock_val + spy_val
                want = max(nav_now * (1 - params.min_cash) - stock_val, 0.0)
                if p and want - spy_val > 0.05 * nav_now:      # top up the parking position
                    ex = costs.execution_price(p[0], "buy")
                    n = math.floor(min(want - spy_val, cash - params.min_cash * nav_now) * fx / ex)
                    if n >= 1:
                        g = n * ex / fx
                        fee = costs.commission(g)
                        if g + fee <= cash:
                            cash -= g + fee
                            shares["__SPY__"] = shares.get("__SPY__", 0) + n
                            units["__SPY__"] = units.get("__SPY__", 0.0) + n * p[0] / p[1]
                            trades.append({"date": key, "ticker": "SPY", "side": "buy", "shares": n, "price_usd": p[0],
                                           "value_eur": g, "fee_eur": fee, "parking": True})
            holdings_log.append({"date": key, "holdings": sorted(x for x in shares if x != "__SPY__"),
                                 "spy_parking": "__SPY__" in shares, "cash_eur": cash})
        val = cash
        for t in units:
            p = px_idx[t].get(d)
            if p:
                last_adj[t] = p[1]
            if t in last_adj and fx:
                val += units[t] * last_adj[t] / fx
        nav.append(val)
    # benchmark: SPY total return in EUR, same days
    spy_idx = dict(zip(data.spy["px_date"].to_list(), data.spy["adj_close"].to_list()))
    bench = [spy_idx[d] / fx_on(d) for d in days]
    bench = [b / bench[0] * params.initial_eur for b in bench]
    return {"params": asdict(params), "days": [x.isoformat() for x in days], "nav": nav, "bench": bench,
            "trades": trades, "holdings": holdings_log, "signals": signals_log}


def trade_returns(result: dict) -> list[float]:
    """Round-trip returns (EUR, after costs) of closed positions."""
    open_, out = {}, []
    for tr in result["trades"]:
        if tr.get("parking"):
            continue
        if tr["side"] == "buy":
            open_[tr["ticker"]] = tr
        elif tr["ticker"] in open_:
            b = open_.pop(tr["ticker"])
            out.append((tr["value_eur"] - tr["fee_eur"]) / (b["value_eur"] + b["fee_eur"]) - 1)
    return out


def bootstrap(nav: list[float], n_paths: int = 10_000, horizon_days: int = 126, block: int = 21, seed: int = 7) -> dict:
    """Stationary block bootstrap of daily NAV returns: distribution of horizon return and max drawdown."""
    r = np.diff(np.asarray(nav)) / np.asarray(nav[:-1])
    if len(r) < block * 2:
        return {"status": "insufficient_data"}
    rng = np.random.default_rng(seed)
    nblocks = math.ceil(horizon_days / block)
    starts = rng.integers(0, len(r) - block, size=(n_paths, nblocks))
    paths = np.stack([r[s:s + block] for s in starts.ravel()]).reshape(n_paths, -1)[:, :horizon_days]
    eq = np.cumprod(1 + paths, axis=1)
    tot = eq[:, -1] - 1
    mdd = (eq / np.maximum.accumulate(eq, axis=1) - 1).min(axis=1)
    pct = lambda a: {f"p{q}": float(np.percentile(a, q)) for q in (5, 25, 50, 75, 95)}  # noqa: E731
    hist_c, hist_e = np.histogram(tot, bins=40)
    return {"status": "ok", "n_paths": n_paths, "horizon_days": horizon_days, "block": block, "seed": seed,
            "return": pct(tot), "max_drawdown": pct(mdd), "prob_loss": float((tot < 0).mean()),
            "histogram": {"counts": hist_c.tolist(), "edges": hist_e.tolist()}}


def random_portfolios(data: Data, result: dict, n: int = 500, seed: int = 11, params: StrategyParams = StrategyParams(),
                      costs: IngCostModel = IngCostModel()) -> dict:
    """Skill test: same dates, same number of holdings, but tickers drawn at random from the names that had a
    verdict (any label) at each rebalance. Returns where the strategy's final NAV ranks among them."""
    rng = np.random.default_rng(seed)
    finals = []
    sig_by_date = {s["date"]: s["signals"] for s in result["signals"]}
    held_counts = {h["date"]: len(h["holdings"]) for h in result["holdings"]}
    for _ in range(n):
        cache = {}
        for dkey, sigs in sig_by_date.items():
            pool = [s for s in sigs if s["label"] != "NO VERDICT" and s.get("upside") is not None]
            k = min(held_counts.get(dkey, 0), len(pool))
            pick = set(rng.choice(len(pool), size=k, replace=False).tolist()) if k else set()
            cache[dkey] = [dict(s, label="UNDERVALUED", upside=1.0, confidence="HIGH", forensics="green") if i in pick
                           else dict(s, label="FAIR") for i, s in enumerate(pool)]
        r = run(data, date.fromisoformat(result["days"][0]), date.fromisoformat(result["days"][-1]), params, costs,
                signal_cache=cache)
        finals.append(r["nav"][-1])
    finals = np.asarray(finals)
    strat = result["nav"][-1]
    return {"n": n, "seed": seed, "strategy_final": strat, "random_median": float(np.median(finals)),
            "percentile": float((finals < strat).mean()), "random_p5": float(np.percentile(finals, 5)),
            "random_p95": float(np.percentile(finals, 95))}
