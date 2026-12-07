"""Stage-three company analysis: statements -> metrics -> forensics -> valuation -> expectations.

Inputs that are not observed (ERP, beta when unmeasured, terminal growth, scenario spreads) are
returned under `assumptions` and labelled ESTIMATE. If price or shares are missing, valuation
outputs per share are reported as unavailable rather than guessed.
"""
from __future__ import annotations

import hashlib
import json
import statistics
from dataclasses import asdict, replace
from datetime import date

import numpy as np
import polars as pl

from rtr.forensics.scores import assess, is_financial
from rtr.fundamentals.metrics import cagr, compute_metrics, effective_tax_rate, total_debt
from rtr.fundamentals.normalize import annual_statements, shares_for_valuation
from rtr.quality.checks import check_statements, overall_status
from rtr.valuation import dcf

TERMINAL_GROWTH = 0.02      # ESTIMATE: long-run nominal growth, kept <= risk-free
ERP = 0.05                  # ESTIMATE


def estimate_beta(stock: pl.DataFrame, market: pl.DataFrame, min_weeks: int = 52) -> dict:
    """Weekly OLS beta over the last 2 years with Blume adjustment (0.67*raw + 0.33)."""
    if stock.is_empty() or market.is_empty():
        return {"beta": None, "reason": "no price data"}
    # total-return prices: raw closes jump at stock splits and would wreck the regression
    sc = "adj_close" if "adj_close" in stock.columns and stock["adj_close"].null_count() == 0 else "close"
    mc = "adj_close" if "adj_close" in market.columns and market["adj_close"].null_count() == 0 else "close"
    j = (stock.select(["px_date", pl.col(sc).alias("s")])
         .join(market.select(["px_date", pl.col(mc).alias("m")]), on="px_date").sort("px_date"))
    j = j.with_columns(pl.col("px_date").dt.truncate("1w").alias("wk")).group_by("wk").last().sort("wk").tail(105)
    s, m = np.array(j["s"]), np.array(j["m"])
    if len(s) < min_weeks + 1:
        return {"beta": None, "reason": f"only {len(s)} weeks of overlapping prices"}
    rs, rm = np.diff(s) / s[:-1], np.diff(m) / m[:-1]
    raw = float(np.cov(rs, rm)[0, 1] / np.var(rm, ddof=1))
    return {"beta": 0.67 * raw + 0.33, "raw_beta": raw, "weeks": len(rs), "method": "weekly OLS 2y, Blume-adjusted"}


def base_assumptions(st_rows: list[dict], risk_free: float, beta: float | None, market_cap: float | None) -> dict:
    last = st_rows[-1]
    revs = [r["revenue"] for r in st_rows if r.get("revenue")]
    hist_years = min(5, len(revs) - 1)
    hist_cagr = cagr(revs[-hist_years - 1], revs[-1], hist_years) if hist_years >= 1 else None
    # base growth: historical CAGR shrunk 50% toward terminal growth, bounded to [-5%, 25%]
    g = TERMINAL_GROWTH if hist_cagr is None else 0.5 * hist_cagr + 0.5 * TERMINAL_GROWTH
    g = min(max(g, -0.05), 0.25)
    margins = []
    for r in st_rows[-5:]:
        if r.get("cfo") is None or r.get("capex") is None or not r.get("revenue"):
            continue
        t = effective_tax_rate(r)
        fcff = r["cfo"] + (r.get("interest_expense") or 0) * (1 - t) - r["capex"]
        margins.append(fcff / r["revenue"])
    margin = statistics.median(margins) if margins else None
    debt = total_debt(last) or 0.0
    kd = (last.get("interest_expense") / debt) if last.get("interest_expense") and debt > 0 else None
    w = dcf.wacc(dcf.DiscountRateInputs(risk_free=risk_free, equity_risk_premium=ERP, beta=beta or 1.0,
                                        pre_tax_cost_of_debt=kd, tax_rate=effective_tax_rate(last),
                                        market_cap=market_cap, debt=debt))
    tg = min(TERMINAL_GROWTH, risk_free)
    return {"historical_revenue_cagr": hist_cagr, "cagr_years": hist_years, "growth": g, "fcff_margin": margin,
            "fcff_margin_history": margins, "wacc": w, "terminal_growth": tg,
            "beta_used": beta or 1.0, "beta_source": "measured" if beta else "ESTIMATE (default 1.0, no price history)",
            "erp": ERP}


def analyze_company(facts: pl.DataFrame, *, as_of: date, sic: int | None, price: float | None,
                    price_date: date | None, risk_free: float | None, beta: float | None = None,
                    name: str = "", ticker: str = "", mc_draws: int = 10_000,
                    consensus_growth: float | None = None, price_history: pl.DataFrame | None = None) -> dict:
    st = annual_statements(facts, as_of=as_of)
    issues = check_statements(st, as_of)
    res: dict = {"ticker": ticker, "name": name, "as_of": as_of.isoformat(), "sic": sic,
                 "data_quality": {"status": overall_status(issues), "issues": [asdict(i) for i in issues]}}
    if st.is_empty():
        res["status"] = "insufficient_data"
        return res
    rows = st.to_dicts()
    res["statements"] = st
    res["metrics"] = compute_metrics(st)
    res["forensics"] = assess(rows, sic)
    sh = shares_for_valuation(facts, as_of, price_history)
    shares, shares_date = sh["shares"], sh["date"]
    if shares is None:
        res["data_quality"]["issues"].append({"check": "share_count", "severity": "error",
                                              "detail": sh.get("reason") or "no share count", "period_end": None})
        res["data_quality"]["status"] = "error"
    res["market"] = {"price": price, "price_date": price_date.isoformat() if price_date else None,
                     "shares_outstanding": shares, "shares_date": shares_date.isoformat() if shares_date else None,
                     "shares_source": sh.get("source"), "shares_split_factor": sh.get("split_factor"),
                     "market_cap": price * shares if price and shares else None}
    val: dict = {"status": "not_run"}
    if risk_free is None:
        val = {"status": "unavailable", "reason": "no risk-free rate in warehouse (sync FRED DGS10)"}
    elif is_financial(sic):
        last = rows[-1]
        eq, ni = last.get("equity"), last.get("net_income")
        if eq and ni and shares and eq > 0:
            ke = risk_free + (beta or 1.0) * ERP
            payout = min(max((last.get("dividends_paid") or 0) / ni, 0), 1) if ni > 0 else 0.0
            ri = dcf.residual_income_value(eq / shares, ni / eq, ke, payout)
            val = {"status": "ok", "method": "residual_income (financial company: DCF on FCFF not meaningful)",
                   "base": ri["value_per_share"], "cost_of_equity": ke}
        else:
            val = {"status": "unavailable", "reason": "missing equity, net income or shares"}
    else:
        a = base_assumptions(rows, risk_free, beta, res["market"]["market_cap"])
        last = rows[-1]
        cash = (last.get("cash") or 0) + (last.get("short_term_investments") or 0)
        net_debt = (total_debt(last) or 0) - cash
        if a["fcff_margin"] is None or a["fcff_margin"] <= 0 or not last.get("revenue") or not shares:
            val = {"status": "unavailable", "assumptions": a,
                   "reason": "non-positive or missing FCFF margin, revenue or share count: FCFF DCF not meaningful"}
        else:
            base = dcf.DcfAssumptions(revenue0=last["revenue"], growth=a["growth"], fcff_margin=a["fcff_margin"],
                                      wacc=a["wacc"]["wacc"], terminal_growth=a["terminal_growth"])
            cs = dcf.CapitalStructure(net_debt=net_debt, shares=shares)
            ev = dcf.enterprise_value(base)
            sc = dcf.scenarios(base, cs)
            mc = dcf.monte_carlo(base, cs, n=mc_draws)
            _v = mc["_values"]
            _lo, _hi = np.percentile(_v, [1, 99])
            _cnt, _edges = np.histogram(np.clip(_v, _lo, _hi), bins=40)
            mc["histogram"] = {"counts": _cnt.tolist(), "edges": _edges.tolist()}
            val = {"status": "ok", "method": "FCFF DCF, 5y growth + 5y fade, Gordon terminal",
                   "assumptions": a, "net_debt": net_debt, "ev": ev["ev"], "terminal_share": ev["terminal_share"],
                   "scenarios": sc, "monte_carlo": {k: v for k, v in mc.items() if k != "_values"},
                   "sensitivity": dcf.sensitivity(base, cs)}
            if consensus_growth is not None:
                # Same margin, WACC and terminal assumptions; only years 1-5 growth swapped for the
                # captured analyst consensus revenue CAGR. ESTIMATE.
                cg = min(max(consensus_growth, -0.5), 1.0)
                val["value_at_consensus_growth"] = dcf.value_per_share(replace(base, growth=cg), cs)
            if price:
                b = sc["base"]["value_per_share"]
                val["margin_of_safety"] = 1 - price / b if b > 0 else None
                val["upside_to_base"] = b / price - 1
                val["upside_to_conservative"] = sc["conservative"]["value_per_share"] / price - 1
                val["prob_value_above_price"] = dcf.probability_value_above(mc, price)
                val["reverse_dcf"] = {**dcf.implied_growth(base, cs, price), **dcf.implied_margin(base, cs, price),
                                      "historical_revenue_cagr": a["historical_revenue_cagr"]}
            else:
                val["price_note"] = "no price available: margin of safety and reverse DCF not computed"
    res["valuation"] = val
    res["status"] = "ok"
    res["inputs_hash"] = hashlib.sha256(json.dumps({
        "facts_rows": len(facts), "facts_max_filed": str(facts["filed"].max()) if len(facts) else None,
        "as_of": as_of.isoformat(), "price": price, "rf": risk_free, "beta": beta}, sort_keys=True).encode()).hexdigest()[:16]
    return res
