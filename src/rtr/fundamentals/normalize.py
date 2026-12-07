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
                            # first public date of this fiscal year = earliest annual filing that reported it
                            # (search all filings, not the latest-per-period reduction, which keeps only the
                            # most recent comparative)
                            allf = src.filter((pl.col("concept") == concept) & (pl.col("period_end") == row["period_end"]))
                            f0 = allf["filed"].min() if not allf.is_empty() else hit["filed"].min()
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
    # EBIT fallback for filers that do not tag OperatingIncomeLoss (e.g. JNJ): pretax income + interest expense
    df = df.with_columns(
        pl.when(pl.col("operating_income").is_null() & pl.col("pretax_income").is_not_null())
        .then(pl.col("pretax_income") + pl.col("interest_expense").fill_null(0.0)).otherwise(pl.col("operating_income"))
        .alias("operating_income"),
        pl.when(pl.col("operating_income__concept").is_null() & pl.col("pretax_income").is_not_null())
        .then(pl.lit("derived:pretax_income+interest_expense")).otherwise(pl.col("operating_income__concept"))
        .alias("operating_income__concept"),
    )
    return split_adjust(df.sort("period_end"))


SPLIT_RATIOS = [2, 3, 4, 5, 6, 7, 8, 10, 15, 20, 25, 30, 40, 50]


def detect_split(prev_shares: float | None, cur_shares: float | None, tol: float = 0.04) -> float | None:
    """Return the split factor if the year-over-year share change matches a common forward split ratio."""
    if not prev_shares or not cur_shares or prev_shares <= 0:
        return None
    r = cur_shares / prev_shares
    for f in SPLIT_RATIOS:
        if abs(r / f - 1) <= tol:
            return float(f)
    return None


def split_adjust(st: pl.DataFrame) -> pl.DataFrame:
    """Restate older per-share data for forward splits detected in the diluted share count.

    Later 10-Ks restate only recent comparatives, so a split shows up as a jump between the oldest
    restated year and the year before. Adjusted rows get `split_factor` != 1 (DERIVED, heuristic)."""
    if st.is_empty() or "shares_diluted" not in st.columns:
        return st
    rows = st.to_dicts()
    factors = [1.0] * len(rows)
    for i in range(len(rows) - 1, 0, -1):
        f = detect_split(rows[i - 1].get("shares_diluted"), rows[i].get("shares_diluted"))
        if f:
            for j in range(i):
                factors[j] *= f
    for r, f in zip(rows, factors):
        r["split_factor"] = f
        if f != 1.0:
            for k in ("shares_diluted", "shares_outstanding"):
                if r.get(k) is not None:
                    r[k] = r[k] * f
            if r.get("eps_diluted") is not None:
                r["eps_diluted"] = r["eps_diluted"] / f
    return pl.DataFrame(rows, schema=st.schema | {"split_factor": pl.Float64})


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


COVER_MAX_AGE_DAYS = 200      # dei cover-page count must be this fresh to be used as-is
SHARES_MAX_AGE_DAYS = 450     # older than this: no usable share count (valuation per share not possible)


def _price_split_factor(px: pl.DataFrame | None, then: date, now: date) -> float:
    """Forward-split factor between two dates, from raw vs adjusted closes (dividend drift ignored by
    snapping to a common split ratio). 1.0 when no price data or no recognisable split."""
    if px is None or px.is_empty() or "adj_close" not in px.columns:
        return 1.0

    def ratio(d):
        hit = px.filter(pl.col("px_date") <= d).tail(1)
        if hit.is_empty() or not hit["adj_close"][0]:
            return None
        return hit["close"][0] / hit["adj_close"][0]

    a, b = ratio(then), ratio(now)
    if not a or not b:
        return 1.0
    f = a / b
    for s in SPLIT_RATIOS:
        if abs(f / s - 1) <= 0.12:          # wide enough to absorb years of dividend adjustment
            return float(s)
    return 1.0


def shares_for_valuation(facts: pl.DataFrame, as_of: date, px: pl.DataFrame | None = None) -> dict:
    """Share count to divide equity value by at `as_of`, with its source and age.

    1. dei cover-page count (EntityCommonStockSharesOutstanding) if filed recently enough;
    2. otherwise diluted weighted-average shares of the latest 10-Q/10-K period;
    3. either one is scaled by any stock split between its date and `as_of` seen in the price series.
    Multi-class filers whose counts are only tagged per class (V, MA, BRK, ...) can end up with nothing
    fresh: then shares is None and per-share valuation is refused rather than guessed."""
    f = facts.filter(pl.col("filed") <= as_of)
    cands = []
    cov = f.filter(pl.col("concept").is_in(["EntityCommonStockSharesOutstanding", "CommonStockSharesOutstanding"])
                   & (pl.col("unit") == "shares"))
    if not cov.is_empty():
        r = cov.sort(["period_end", "filed"]).row(-1, named=True)
        if (as_of - r["period_end"]).days <= COVER_MAX_AGE_DAYS:
            cands.append(("cover", r))
    wd = f.filter((pl.col("concept") == "WeightedAverageNumberOfDilutedSharesOutstanding") & (pl.col("unit") == "shares"))
    if not wd.is_empty():
        r = wd.sort(["period_end", "filed"]).row(-1, named=True)
        cands.append(("diluted_weighted", r))
    if not cands:
        return {"shares": None, "date": None, "source": None, "reason": "no share count on file"}
    src, r = max(cands, key=lambda c: (c[1]["period_end"], c[0] == "cover"))
    age = (as_of - r["period_end"]).days
    if age > SHARES_MAX_AGE_DAYS:
        return {"shares": None, "date": r["period_end"], "source": src,
                "reason": f"latest share count is {age} days old ({r['period_end']})"}
    # a filing made after a split already reports post-split counts: measure splits from the FILING date
    k = _price_split_factor(px, r["filed"], as_of)
    return {"shares": r["value"] * k, "date": r["period_end"], "source": src, "split_factor": k, "age_days": age}
