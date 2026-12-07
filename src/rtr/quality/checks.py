"""Data-quality controls for normalized statements (spec sections 10, 45)."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

import polars as pl

CORE_ITEMS = ["revenue", "operating_income", "net_income", "cfo", "capex", "total_assets", "equity", "cash"]


@dataclass
class Issue:
    check: str
    severity: str       # info | warn | error
    detail: str
    period_end: date | None = None


def check_statements(st: pl.DataFrame, as_of: date) -> list[Issue]:
    issues: list[Issue] = []
    if st.is_empty():
        return [Issue("presence", "error", "no annual statements found")]
    if len(st) < 3:
        issues.append(Issue("history", "warn", f"only {len(st)} fiscal years available"))
    last = st.row(-1, named=True)
    if as_of - last["period_end"] > timedelta(days=456):
        issues.append(Issue("freshness", "error", f"latest fiscal year ends {last['period_end']}: stale", last["period_end"]))
    for r in st.iter_rows(named=True):
        pe = r["period_end"]
        miss = [k for k in CORE_ITEMS if r.get(k) is None]
        if miss and pe == last["period_end"]:
            issues.append(Issue("completeness", "warn", f"missing {miss}", pe))
        if r.get("revenue") is not None and r["revenue"] < 0:
            issues.append(Issue("sign", "error", "negative revenue", pe))
        if r.get("total_assets") is not None and r["total_assets"] <= 0:
            issues.append(Issue("sign", "error", "non-positive total assets", pe))
        rev, cogs, gp = r.get("revenue"), r.get("cost_of_revenue"), r.get("gross_profit")
        if None not in (rev, cogs, gp) and (r.get("gross_profit__concept") or "").startswith("GrossProfit") and rev:
            if abs(rev - cogs - gp) / abs(rev) > 0.02:
                issues.append(Issue("identity", "warn", "revenue - cost_of_revenue != gross_profit (>2%): "
                                    "concept mismatch (e.g. revenue tag scope) likely", pe))
        tl, eq_nci, le = r.get("total_liabilities"), r.get("equity_incl_nci") or r.get("equity"), r.get("liabilities_and_equity")
        ta = r.get("total_assets")
        if None not in (ta, le) and ta and abs(ta - le) / ta > 0.001:
            issues.append(Issue("identity", "error", "assets != liabilities_and_equity", pe))
        if None not in (ta, tl, eq_nci) and ta and abs(ta - tl - eq_nci) / ta > 0.05:
            issues.append(Issue("identity", "info", "assets - liabilities - equity > 5% of assets "
                                "(mezzanine / temporary equity or tag scope)", pe))
        if r.get("net_income") and r.get("revenue") and abs(r["net_income"]) > 3 * abs(r["revenue"]):
            issues.append(Issue("outlier", "warn", "|net income| > 3x revenue", pe))
    return issues


def overall_status(issues: list[Issue]) -> str:
    if any(i.severity == "error" for i in issues):
        return "error"
    if any(i.severity == "warn" for i in issues):
        return "warn"
    return "ok"
