"""Point-in-time normalization of XBRL facts into annual standardized statements.

For an as-of date D only facts with filed <= D are visible. For each fiscal period the most
recently filed value (<= D) wins, so restatements are respected without look-ahead.
"""
from __future__ import annotations

from datetime import date, timedelta

import polars as pl

from rtr.fundamentals.concepts import ANNUAL_FORMS, ITEMS
from rtr.warehouse.store import Warehouse


def load_facts(wh: Warehouse, cik: int, as_of: date | None = None) -> pl.DataFrame:
    sql = "SELECT * FROM xbrl_facts WHERE cik = ?"
    params: list = [cik]
    if as_of is not None:
        sql += " AND filed <= ?"
        params.append(as_of)
    return wh.query(sql, params)


def _latest_per_period(df: pl.DataFrame, keys: list[str]) -> pl.DataFrame:
    return df.sort(["filed", "accn"]).group_by(keys, maintain_order=True).last()


def annual_statements(facts: pl.DataFrame, as_of: date | None = None) -> pl.DataFrame:
    """Return one row per fiscal-year end with standardized columns + `<item>__concept` provenance.

    Fiscal years are anchored on duration facts of ~1 year reported in annual forms. Instant items
    are taken at the same period_end.
    """
    if facts.is_empty():
        return pl.DataFrame()
    if as_of is not None:
        facts = facts.filter(pl.col("filed") <= as_of)
    facts = facts.filter(pl.col("form").is_in(list(ANNUAL_FORMS)))
    dur = facts.filter(pl.col("period_start").is_not_null()).with_columns(
        ((pl.col("period_end") - pl.col("period_start")).dt.total_days()).alias("days"))
    dur = dur.filter((pl.col("days") >= 340) & (pl.col("days") <= 380))
    inst = facts.filter(pl.col("period_start").is_null())

    # fiscal year ends = period ends of annual duration facts for revenue/net income/cfo
    anchor = dur.filter(pl.col("concept").is_in(ITEMS["net_income"][2] + ITEMS["revenue"][2] + ITEMS["cfo"][2]))
    fy_ends = sorted(set(anchor["period_end"].to_list()))
    if not fy_ends:
        return pl.DataFrame()

    out: dict[str, list] = {"period_end": fy_ends}
    first_filed: dict[date, date] = {}
    for item, (kind, unit, concepts) in ITEMS.items():
        src = dur if kind == "duration" else inst
        src = src.filter((pl.col("unit") == unit) & pl.col("concept").is_in(concepts))
        latest = _latest_per_period(src, ["concept", "period_end"]) if not src.is_empty() else src
        vals, used = [], []
        for pe in fy_ends:
            v, c = None, None
            if not latest.is_empty():
                cand = latest.filter(pl.col("period_end") == pe)
                if kind == "instant" and cand.is_empty():
                    # tolerate instant tagged a few days off the fiscal year end (52/53-week years)
                    cand = latest.filter((pl.col("period_end") - pe).dt.total_days().abs() <= 7)
                for concept in concepts:
                    hit = cand.filter(pl.col("concept") == concept)
                    if not hit.is_empty():
                        row = hit.sort("filed").row(-1, named=True)
                        v, c = row["value"], concept
                        if item in ("revenue", "net_income", "cfo"):
                            f0 = hit["filed"].min()
                            first_filed[pe] = min(first_filed.get(pe, f0), f0)
                        break
            vals.append(v)
            used.append(c)
        out[item] = vals
        out[f"{item}__concept"] = used
    out["first_available"] = [first_filed.get(pe) for pe in fy_ends]
    df = pl.DataFrame(out, schema_overrides={k: pl.Float64 for k in ITEMS})
    # derived fills (labelled via __concept = "derived")
    df = df.with_columns(
        pl.when(pl.col("gross_profit").is_null() & pl.col("revenue").is_not_null() & pl.col("cost_of_revenue").is_not_null())
        .then(pl.col("revenue") - pl.col("cost_of_revenue")).otherwise(pl.col("gross_profit")).alias("gross_profit"),
        pl.when(pl.col("gross_profit__concept").is_null() & pl.col("revenue").is_not_null() & pl.col("cost_of_revenue").is_not_null())
        .then(pl.lit("derived:revenue-cost_of_revenue")).otherwise(pl.col("gross_profit__concept")).alias("gross_profit__concept"),
    )
    return df.sort("period_end")


def latest_shares_outstanding(facts: pl.DataFrame, as_of: date | None = None) -> tuple[float | None, date | None]:
    f = facts.filter(pl.col("concept").is_in(["EntityCommonStockSharesOutstanding", "CommonStockSharesOutstanding"])
                     & (pl.col("unit") == "shares"))
    if as_of is not None:
        f = f.filter(pl.col("filed") <= as_of)
    if f.is_empty():
        return None, None
    row = f.sort(["period_end", "filed"]).row(-1, named=True)
    return row["value"], row["period_end"]


def is_stale(statements: pl.DataFrame, as_of: date, max_age_days: int = 456) -> bool:
    if statements.is_empty():
        return True
    return (as_of - statements["period_end"].max()) > timedelta(days=max_age_days)
