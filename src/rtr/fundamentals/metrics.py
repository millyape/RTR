"""Deterministic fundamental metrics from standardized annual statements (spec section 14)."""
from __future__ import annotations

import math

import polars as pl

DEFAULT_TAX = 0.21  # US federal statutory rate; used only when the effective rate is unusable


def _safe_div(a, b):
    if a is None or b is None or b == 0 or (isinstance(b, float) and math.isnan(b)):
        return None
    return a / b


def _nz(x):
    return 0.0 if x is None else x


def effective_tax_rate(row: dict) -> float:
    r = _safe_div(row.get("income_tax"), row.get("pretax_income"))
    if r is None or r < 0 or r > 0.5:
        return DEFAULT_TAX
    return r


def total_debt(row: dict) -> float | None:
    lt, st = row.get("long_term_debt"), row.get("short_term_debt")
    if lt is None and st is None:
        return None
    return _nz(lt) + _nz(st)


def invested_capital(row: dict) -> float | None:
    eq = row.get("equity")
    if eq is None:
        return None
    cash = _nz(row.get("cash")) + _nz(row.get("short_term_investments"))
    return eq + _nz(total_debt(row)) - cash


def compute_metrics(st: pl.DataFrame) -> pl.DataFrame:
    """One row per fiscal year. Ratios needing averages use (begin+end)/2 where the prior year exists."""
    rows = st.to_dicts()
    out = []
    prev = None
    for r in rows:
        t = effective_tax_rate(r)
        ebit = r.get("operating_income")
        nopat = ebit * (1 - t) if ebit is not None else None
        ebitda = ebit + r["dna"] if ebit is not None and r.get("dna") is not None else None
        capex = r.get("capex")
        fcf = r["cfo"] - capex if r.get("cfo") is not None and capex is not None else None
        ic = invested_capital(r)
        debt = total_debt(r)
        cash = _nz(r.get("cash")) + _nz(r.get("short_term_investments"))
        avg = lambda k: (r[k] + prev[k]) / 2 if prev and r.get(k) is not None and prev.get(k) is not None else r.get(k)  # noqa: E731
        avg_ic = (ic + invested_capital(prev)) / 2 if prev and ic is not None and invested_capital(prev) is not None else ic
        m = {
            "period_end": r["period_end"],
            "revenue": r.get("revenue"),
            "revenue_growth": _safe_div(r.get("revenue"), prev.get("revenue")) - 1 if prev and _safe_div(r.get("revenue"), prev.get("revenue")) is not None else None,
            "gross_margin": _safe_div(r.get("gross_profit"), r.get("revenue")),
            "operating_margin": _safe_div(ebit, r.get("revenue")),
            "net_margin": _safe_div(r.get("net_income"), r.get("revenue")),
            "ebitda": ebitda,
            "ebit": ebit,
            "net_income": r.get("net_income"),
            "eps_diluted": r.get("eps_diluted"),
            "cfo": r.get("cfo"),
            "capex": capex,
            "fcf": fcf,
            "fcf_margin": _safe_div(fcf, r.get("revenue")),
            "cash_conversion": _safe_div(fcf, r.get("net_income")) if (r.get("net_income") or 0) > 0 else None,
            "tax_rate": t,
            "nopat": nopat,
            "invested_capital": ic,
            "roic": _safe_div(nopat, avg_ic) if avg_ic and avg_ic > 0 else None,
            "roe": _safe_div(r.get("net_income"), avg("equity")) if (avg("equity") or 0) > 0 else None,
            "roa": _safe_div(r.get("net_income"), avg("total_assets")),
            "total_debt": debt,
            "net_debt": (debt - cash) if debt is not None else (-cash if cash else None),
            "net_debt_to_ebitda": _safe_div((_nz(debt) - cash), ebitda) if ebitda and ebitda > 0 else None,
            "interest_coverage": _safe_div(ebit, r.get("interest_expense")) if r.get("interest_expense") else None,
            "working_capital": (r["current_assets"] - r["current_liabilities"])
            if r.get("current_assets") is not None and r.get("current_liabilities") is not None else None,
            "current_ratio": _safe_div(r.get("current_assets"), r.get("current_liabilities")),
            "share_dilution": (_safe_div(r.get("shares_diluted"), prev.get("shares_diluted")) - 1)
            if prev and _safe_div(r.get("shares_diluted"), prev.get("shares_diluted")) is not None else None,
            "sbc_to_revenue": _safe_div(r.get("sbc"), r.get("revenue")),
            "sbc_to_fcf": _safe_div(r.get("sbc"), fcf) if fcf and fcf > 0 else None,
            "dividends_paid": r.get("dividends_paid"),
            "dividend_fcf_payout": _safe_div(r.get("dividends_paid"), fcf) if fcf and fcf > 0 else None,
            "buybacks": r.get("buybacks"),
            "shareholder_return_fcf": _safe_div(_nz(r.get("dividends_paid")) + _nz(r.get("buybacks")), fcf) if fcf and fcf > 0 else None,
            "capex_to_revenue": _safe_div(capex, r.get("revenue")),
            "reinvestment_rate": _safe_div(_nz(capex) - _nz(r.get("dna")), nopat) if nopat and nopat > 0 else None,
            "incremental_roic": None,
        }
        if prev is not None and out:
            p = out[-1]
            if nopat is not None and p["nopat"] is not None and ic is not None and p["invested_capital"] is not None:
                d_ic = ic - p["invested_capital"]
                m["incremental_roic"] = (nopat - p["nopat"]) / d_ic if abs(d_ic) > 1e-6 * max(abs(ic), 1) and d_ic > 0 else None
        out.append(m)
        prev = r
    return pl.DataFrame(out, infer_schema_length=None)


def cagr(first: float | None, last: float | None, years: float) -> float | None:
    if first is None or last is None or first <= 0 or last <= 0 or years <= 0:
        return None
    return (last / first) ** (1 / years) - 1
