"""Fair-value range and UNDERVALUED / FAIR / OVERVALUED verdict.

Point-in-time by construction, so the same function drives the backtest:
- intrinsic: the DCF base value (or residual income for financials)
- relative to the company's own history: median P/E, P/FCF and EV/EBIT (P/B for financials) over the
  fiscal years available at `as_of`, each measured at the date the annual report became public, using
  the share count that was on file at that date (no split mismatch, no look-ahead)

Analyst consensus is NOT an input (it is not available historically); it is shown next to the verdict
as a cross-check only. Thresholds are fixed rules written down before any backtest.
"""
from __future__ import annotations

import statistics
from datetime import date, timedelta

import polars as pl

from rtr.fundamentals.normalize import shares_for_valuation

BAND = 0.15            # +/- 15% around fair value counts as FAIR
MIN_YEARS = 3          # history years needed for a multiple to count
MAX_YEARS = 10
AVG_YEARS = 3          # earnings, FCF and EBIT are averaged over 3 fiscal years (normalises one-offs and cycles)
MAX_MULTIPLE = 100.0   # a P/E or EV/EBIT above this is a one-off earnings collapse, not a valuation level


def _price_on_or_after(px: pl.DataFrame, d: date, max_days: int = 10) -> float | None:
    hit = px.filter((pl.col("px_date") >= d) & (pl.col("px_date") <= d + timedelta(days=max_days)))
    return None if hit.is_empty() else hit["close"][0]


def historical_multiples(st: pl.DataFrame, metrics: pl.DataFrame, facts: pl.DataFrame, px: pl.DataFrame,
                         as_of: date) -> dict:
    """Own-history valuation multiples, each observed when that year's annual report became public."""
    if st.is_empty() or px is None or px.is_empty():
        return {"years": 0}
    m = metrics.select(["period_end", "fcf", "net_debt"]) if "fcf" in metrics.columns else None
    rows = st.join(m, on="period_end", how="left").to_dicts() if m is not None else st.to_dicts()
    rows = _with_averages(rows)
    obs = {"pe": [], "pfcf": [], "ev_ebit": [], "pb": []}
    detail = []
    for r in rows[-(MAX_YEARS + 1):-1] if len(rows) > 1 else []:   # exclude the latest year: it is "now"
        fa = r.get("first_available")
        if fa is None or fa > as_of:
            continue
        p = _price_on_or_after(px, fa)
        sh = shares_for_valuation(facts, fa, px)["shares"]
        if not p or not sh:
            continue
        mcap = p * sh
        ni, fcf, ebit, eq, nd = r.get("avg_net_income"), r.get("avg_fcf"), r.get("avg_operating_income"), r.get("equity"), r.get("net_debt")
        d = {"period_end": str(r["period_end"]), "date": str(fa), "price": p, "market_cap": mcap}
        if ni and ni > 0:
            d["pe"] = mcap / ni
            if d["pe"] <= MAX_MULTIPLE:
                obs["pe"].append(d["pe"])
        if fcf and fcf > 0:
            d["pfcf"] = mcap / fcf
            if d["pfcf"] <= MAX_MULTIPLE:
                obs["pfcf"].append(d["pfcf"])
        if ebit and ebit > 0:
            d["ev_ebit"] = (mcap + (nd or 0)) / ebit
            if d["ev_ebit"] <= MAX_MULTIPLE:
                obs["ev_ebit"].append(d["ev_ebit"])
        if eq and eq > 0:
            obs["pb"].append(mcap / eq); d["pb"] = mcap / eq
        detail.append(d)
    med = {k: (statistics.median(v) if len(v) >= MIN_YEARS else None) for k, v in obs.items()}
    return {"years": len(detail), "median": med, "n": {k: len(v) for k, v in obs.items()}, "history": detail}


def _with_averages(rows: list[dict]) -> list[dict]:
    """Add avg_<item> = mean of the last AVG_YEARS values (needs all of them, else None)."""
    for i, r in enumerate(rows):
        win = rows[max(0, i - AVG_YEARS + 1):i + 1]
        for k in ("net_income", "fcf", "operating_income"):
            vals = [w.get(k) for w in win]
            r[f"avg_{k}"] = sum(vals) / len(vals) if len(win) == AVG_YEARS and None not in vals else None
    return rows


def fair_value(res: dict, hist: dict, financial: bool) -> dict:
    """Combine methods into a per-share fair-value range. Median of available methods = fair value."""
    mk = res.get("market") or {}
    shares, price = mk.get("shares_outstanding"), mk.get("price")
    st = res.get("statements")
    if st is not None and res.get("metrics") is not None and "fcf" in res["metrics"].columns:
        st = st.join(res["metrics"].select(["period_end", "fcf", "net_debt"]), on="period_end", how="left")
    rows = _with_averages(st.to_dicts()) if st is not None else []
    last = rows[-1] if rows else {}
    v = res.get("valuation") or {}
    med = (hist or {}).get("median") or {}
    methods: dict[str, float] = {}
    if "scenarios" in v:
        methods["DCF (base)"] = v["scenarios"]["base"]["value_per_share"]
    elif v.get("base"):
        methods["Residual income"] = v["base"]
    if shares:
        ni, fcf, ebit = last.get("avg_net_income"), last.get("avg_fcf"), last.get("avg_operating_income")
        eq, nd = last.get("equity"), last.get("net_debt")
        if med.get("pe") and ni and ni > 0:
            methods["P/E vs own history"] = med["pe"] * ni / shares
        if not financial and med.get("pfcf") and fcf and fcf > 0:
            methods["P/FCF vs own history"] = med["pfcf"] * fcf / shares
        if not financial and med.get("ev_ebit") and ebit and ebit > 0:
            methods["EV/EBIT vs own history"] = (med["ev_ebit"] * ebit - (nd or 0)) / shares
        if financial and med.get("pb") and eq and eq > 0:
            methods["P/B vs own history"] = med["pb"] * eq / shares
    vals = [x for x in methods.values() if x is not None and x > 0]
    if not vals:
        return {"methods": methods, "fair": None, "low": None, "high": None}
    regime = None
    revs = [r.get("revenue") for r in rows[-(MAX_YEARS + 1):] if r.get("revenue")]
    if len(revs) >= 4 and revs[0] > 0 and revs[-1] / revs[0] > 5:
        regime = f"multiples history spans a different growth regime (revenue x{revs[-1] / revs[0]:.0f} over the window)"
    return {"methods": methods, "fair": statistics.median(vals), "regime_note": regime, "low": min(vals), "high": max(vals),
            "price": price, "upside": (statistics.median(vals) / price - 1) if price else None}


def verdict(res: dict, fv: dict) -> dict:
    price, fair = fv.get("price"), fv.get("fair")
    dq = res.get("data_quality") or {}
    recent_errors = [i for i in dq.get("issues", []) if i["severity"] == "error"
                     and (i.get("period_end") is None or str(i["period_end"]) >= str(int(res["as_of"][:4]) - 3))]
    reasons = []
    if res.get("status") != "ok" or fair is None or not price:
        return {"label": "NO VERDICT", "confidence": None,
                "reasons": ["insufficient data for a fair-value estimate"] + [i["detail"] for i in recent_errors]}
    if recent_errors:
        return {"label": "NO VERDICT", "confidence": None,
                "reasons": ["recent data-quality error: " + "; ".join(i["detail"] for i in recent_errors)]}
    gap = price / fair - 1
    label = "UNDERVALUED" if gap < -BAND else "OVERVALUED" if gap > BAND else "FAIR"
    n = len([x for x in fv["methods"].values() if x and x > 0])
    spread = fv["high"] / fv["low"] if fv.get("low") else None
    fo = (res.get("forensics") or {}).get("status")
    conf = "HIGH"
    if n < 3 or (spread and spread > 2.0) or fo in ("red",) or dq.get("status") == "error":
        conf = "LOW"
    elif (spread and spread > 1.5) or fo == "amber" or dq.get("status") == "warning":
        conf = "MEDIUM"
    reasons.append(f"price {price:,.2f} vs fair value {fair:,.2f} ({-gap:+.1%} to fair); band ±{BAND:.0%}")
    reasons.append(f"{n} methods, range {fv['low']:,.2f} – {fv['high']:,.2f}" + (f" (high/low {spread:.2f}x)" if spread else ""))
    if fo:
        reasons.append(f"forensics {fo}")
    if fv.get("regime_note"):
        reasons.append(fv["regime_note"])
        conf = "LOW"
    reasons.append(f"earnings, FCF and EBIT averaged over {AVG_YEARS} years for the multiples methods")
    if price < fv["low"]:
        reasons.append("price is below every method")
    elif price > fv["high"]:
        reasons.append("price is above every method")
    return {"label": label, "confidence": conf, "gap": gap, "reasons": reasons}
