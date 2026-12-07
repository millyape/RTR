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
