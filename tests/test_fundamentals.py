from datetime import date

import polars as pl
import pytest

from conftest import build_facts
from rtr.data.providers.sec import parse_company_facts
from rtr.fundamentals.metrics import compute_metrics
from rtr.fundamentals.normalize import annual_statements, is_stale, latest_shares_outstanding
from rtr.quality.checks import check_statements, overall_status


def facts(**kw):
    return parse_company_facts(build_facts(**kw), "s")


def test_annual_statements_shape_and_quarter_excluded():
    st = annual_statements(facts())
    assert st["period_end"].to_list() == [date(y, 12, 31) for y in range(2020, 2025)]
    assert st["revenue"].to_list() == pytest.approx([1000, 1100, 1210, 1331, 1464.1])
    assert st["revenue__concept"][0] == "Revenues"


def test_point_in_time_hides_future_filings():
    f = facts()
    st = annual_statements(f, as_of=date(2023, 6, 30))   # FY2022 10-K filed 2023-02-15 is the latest visible
    assert st["period_end"].max() == date(2022, 12, 31)
    assert annual_statements(f, as_of=date(2021, 1, 1)).is_empty()


def test_restatement_respected_only_after_it_was_filed():
    f = facts(restate_2023_revenue=1300.0)
    before = annual_statements(f, as_of=date(2024, 12, 31)).filter(pl.col("period_end") == date(2023, 12, 31))
    after = annual_statements(f, as_of=date(2025, 3, 1)).filter(pl.col("period_end") == date(2023, 12, 31))
    assert before["revenue"][0] == pytest.approx(1331.0)
    assert after["revenue"][0] == pytest.approx(1300.0)


def test_shares_outstanding_point_in_time():
    v, d = latest_shares_outstanding(facts(), date(2023, 3, 1))
    assert v == 100.0 and d == date(2023, 2, 1)


def test_metrics_hand_calculated():
    m = compute_metrics(annual_statements(facts())).row(-1, named=True)
    rev = 1464.1
    assert m["revenue_growth"] == pytest.approx(0.10)
    assert m["gross_margin"] == pytest.approx(0.40) and m["operating_margin"] == pytest.approx(0.20)
    assert m["fcf"] == pytest.approx(rev * 0.2 - 60)
    assert m["tax_rate"] == pytest.approx(0.25)
    # NOPAT / avg invested capital; IC = equity + debt - cash
    nopat = rev * 0.2 * 0.75
    ic24, ic23 = 1500 + 200 - 300, 1400 + 200 - 300
    assert m["roic"] == pytest.approx(nopat / ((ic24 + ic23) / 2))
    assert m["net_debt"] == pytest.approx(-100)
    assert m["interest_coverage"] == pytest.approx(rev * 0.2 / 10)
    assert m["share_dilution"] == pytest.approx(0.0)
    nopat23 = 1331 * 0.2 * 0.75
    assert m["incremental_roic"] == pytest.approx((nopat - nopat23) / (ic24 - ic23))


def test_quality_checks():
    st = annual_statements(facts())
    assert overall_status(check_statements(st, date(2025, 3, 1))) == "ok"
    stale = check_statements(st, date(2027, 1, 1))
    assert any(i.check == "freshness" and i.severity == "error" for i in stale)
    assert is_stale(st, date(2027, 1, 1)) and not is_stale(st, date(2025, 3, 1))
    broken = st.with_columns(pl.lit(9999.0).alias("liabilities_and_equity"))
    assert any(i.check == "identity" and i.severity == "error" for i in check_statements(broken, date(2025, 3, 1)))
    assert check_statements(pl.DataFrame(), date(2025, 1, 1))[0].severity == "error"


def test_split_detection_and_adjustment():
    from rtr.fundamentals.normalize import detect_split, split_adjust
    assert detect_split(2500.0, 25000.0) == 10.0 and detect_split(100.0, 103.0) is None
    st = pl.DataFrame({"period_end": [date(2022, 1, 1), date(2023, 1, 1), date(2024, 1, 1)],
                       "shares_diluted": [2500.0, 24900.0, 24800.0], "shares_outstanding": [2480.0, None, None],
                       "eps_diluted": [10.0, 1.2, 1.3]})
    a = split_adjust(st)
    assert a["shares_diluted"].to_list() == [25000.0, 24900.0, 24800.0]
    assert a["eps_diluted"][0] == pytest.approx(1.0) and a["split_factor"].to_list() == [10.0, 1.0, 1.0]


def test_operating_income_derived_when_untagged():
    import json
    from conftest import build_facts
    js = build_facts()
    del js["facts"]["us-gaap"]["OperatingIncomeLoss"]
    st = annual_statements(parse_company_facts(js, "s"))
    r = st.row(-1, named=True)
    assert r["operating_income__concept"] == "derived:pretax_income+interest_expense"
    assert r["operating_income"] == pytest.approx(1464.1 * 0.2 - 10 + 10)


def test_first_available_is_original_filing_not_later_comparative():
    raw = build_facts()
    # every FY2023 duration fact is repeated as a comparative in the FY2024 10-K (filed 2025-02-15)
    for c in raw["facts"]["us-gaap"].values():
        for unit, rows in c["units"].items():
            rows += [dict(r, filed="2025-02-15", accn="comparative") for r in list(rows)
                     if r.get("end") == "2023-12-31" and r.get("form") == "10-K"]
    st = annual_statements(parse_company_facts(raw, "s"))
    fa = dict(zip(st["period_end"].to_list(), st["first_available"].to_list()))
    assert fa[date(2023, 12, 31)] == date(2024, 2, 15)


def _shares_facts(rows):
    return pl.DataFrame(rows, schema={"concept": pl.Utf8, "unit": pl.Utf8, "period_end": pl.Date, "filed": pl.Date,
                                      "value": pl.Float64})


def test_shares_for_valuation_prefers_fresh_and_adjusts_for_splits():
    from rtr.fundamentals.normalize import shares_for_valuation
    f = _shares_facts([
        {"concept": "EntityCommonStockSharesOutstanding", "unit": "shares", "period_end": date(2010, 10, 27), "filed": date(2010, 11, 2), "value": 122.5e6},
        {"concept": "WeightedAverageNumberOfDilutedSharesOutstanding", "unit": "shares", "period_end": date(2013, 12, 31), "filed": date(2014, 2, 14), "value": 121.5e6},
    ])
    # 10:1 split on 2014-01-22: raw close / adjusted close ratio drops 10x
    px = pl.DataFrame({"px_date": [date(2013, 12, 31), date(2014, 2, 14), date(2014, 3, 31)], "close": [760.0, 75.0, 76.0],
                       "adj_close": [70.0, 69.8, 70.5]})
    # FY2013 count filed 2014-02-14, after the split: already post-split, must NOT be scaled again
    out = shares_for_valuation(f, date(2014, 4, 1), px)
    assert out["source"] == "diluted_weighted" and out["split_factor"] == 1.0
    assert out["shares"] == pytest.approx(121.5e6)
    # a pre-split count filed before the split IS scaled
    f2 = _shares_facts([{"concept": "WeightedAverageNumberOfDilutedSharesOutstanding", "unit": "shares",
                         "period_end": date(2013, 9, 30), "filed": date(2013, 10, 31), "value": 121.6e6}])
    px2 = pl.DataFrame({"px_date": [date(2013, 10, 31), date(2014, 3, 31)], "close": [760.0, 76.0], "adj_close": [70.0, 70.5]})
    out2 = shares_for_valuation(f2, date(2014, 4, 1), px2)
    assert out2["split_factor"] == 10.0 and out2["shares"] == pytest.approx(1.216e9)
    # nothing fresh at all -> refuse
    stale = shares_for_valuation(f, date(2016, 1, 1), px)
    assert stale["shares"] is None and "days old" in stale["reason"]
