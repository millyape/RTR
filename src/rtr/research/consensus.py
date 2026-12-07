"""Compare three growth views: RTR's model, the market (reverse DCF) and analyst consensus.

Consensus comes from Capital Fluere browser captures (secondary source). It is used as a reference
point for the model, never as an input that silently replaces the model's own assumptions.
"""
from __future__ import annotations

IN_LINE_PP = 0.02  # within +/- 2 percentage points counts as in line


def _reading(implied: float | None, consensus: float | None) -> str | None:
    if implied is None or consensus is None:
        return None
    d = implied - consensus
    if abs(d) <= IN_LINE_PP:
        return "price implies growth in line with consensus"
    if d > 0:
        return "price implies MORE growth than analysts expect (expensive vs consensus)"
    return "price implies LESS growth than analysts expect (cheap vs consensus)"


def consensus_comparison(res: dict, cons: dict | None) -> dict | None:
    if not cons:
        return None
    out = dict(cons)
    v = res.get("valuation") or {}
    price = (res.get("market") or {}).get("price")
    a = v.get("assumptions") or {}
    rev = v.get("reverse_dcf") or {}
    out["model_growth"] = a.get("growth")
    out["historical_revenue_cagr"] = a.get("historical_revenue_cagr")
    out["implied_growth"] = rev.get("implied_growth")
    out["implied_minus_consensus"] = (None if out["implied_growth"] is None or cons.get("revenue_cagr") is None
                                      else out["implied_growth"] - cons["revenue_cagr"])
    out["reading"] = _reading(out["implied_growth"], cons.get("revenue_cagr"))
    out["value_at_consensus_growth"] = v.get("value_at_consensus_growth")
    base = (v.get("scenarios") or {}).get("base", {}).get("value_per_share") if "scenarios" in v else v.get("base")
    out["model_base_value"] = base
    mt = cons.get("mean_target")
    out["target_upside"] = mt / price - 1 if (mt and price) else None
    out["upside_at_consensus_growth"] = (out["value_at_consensus_growth"] / price - 1
                                         if (out["value_at_consensus_growth"] and price) else None)
    return out
