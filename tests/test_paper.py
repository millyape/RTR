from datetime import date, timedelta

import polars as pl
import pytest

from rtr.core.provenance import utcnow
from rtr.portfolio.costs import IngCostModel
from rtr.portfolio.paper import PaperError, PaperPortfolio
from rtr.portfolio.performance import stats
from rtr.warehouse.store import Warehouse

D0 = date(2025, 1, 6)  # Monday


def seed(wh, tickers=("AAA", "BBB", "SPY"), days=30, fx=1.10, gap_after=None):
    now = utcnow()
    rows, mrows = [], []
    d, i = D0, 0
    while i < days:
        if d.weekday() < 5:
            for t in tickers:
                p = 100.0 + i if t != "SPY" else 500.0 + 2 * i
                rows.append(dict(provider="test", symbol=f"{t}.US", px_date=d, open=p, high=p, low=p, close=p,
                                 adj_close=None, volume=1.0, currency="USD", source="test", snapshot_id="t", ingested_at=now))
            mrows.append(dict(provider="ecb", series_id="EXR.D.USD.EUR", obs_date=d, value=fx, unit="", available_at=d,
                              source="test", snapshot_id="t", ingested_at=now))
            i += 1
        d += timedelta(days=1)
    wh.insert_df("prices", pl.DataFrame(rows, schema_overrides={"adj_close": pl.Float64}))
    wh.insert_df("macro_obs", pl.DataFrame(mrows))


@pytest.fixture
def pp():
    wh = Warehouse()
    seed(wh)
    p = PaperPortfolio(wh)
    p.open(D0)
    return p


def test_ing_commission_verified_schedule():
    c = IngCostModel(venue="DE_direct")
    assert c.commission(500) == pytest.approx(6.15)          # ING's own example
    assert c.commission(100_000) == pytest.approx(69.90)      # cap
    assert IngCostModel(venue="US").commission(1000) == pytest.approx(4.90 + 2.5 + 14.90)


def test_fill_uses_next_day_close_and_charges_costs(pp):
    oid = pp.submit(D0, "AAA", "buy", 10, "Tech", "thesis T1: undervalued vs reverse DCF")
    r = pp.process(through=D0)
    assert r[0]["status"] == "pending"                       # same-day price is never used
    r = pp.process(through=D0 + timedelta(days=1))[0]
    assert r["status"] == "filled" and r["fill_date"] == D0 + timedelta(days=1)
    f = pp.fills().row(0, named=True)
    assert f["price_usd"] == 101.0 and f["exec_price_usd"] == pytest.approx(101.0 * 1.0015)
    gross = 10 * 101.0 * 1.0015 / 1.10
    assert f["commission_eur"] == pytest.approx(4.90 + 0.0025 * gross)
    assert pp.cash() == pytest.approx(10_000 - gross - f["commission_eur"])
    assert pp.holdings()["AAA"]["qty"] == 10


def test_duplicate_order_prevented(pp):
    a = pp.submit(D0, "AAA", "buy", 5, "Tech", "thesis T1 duplicate check")
    b = pp.submit(D0, "AAA", "buy", 5, "Tech", "thesis T1 duplicate check")
    assert a == b
    pp.process(D0 + timedelta(days=3))
    assert pp.holdings()["AAA"]["qty"] == 5


def test_risk_veto_position_cap(pp):
    pp.submit(D0, "AAA", "buy", 20, "Tech", "too large: 20*101/1.1 = 1836 EUR > 15%")
    r = pp.process(D0 + timedelta(days=2))[0]
    assert r["status"] == "vetoed" and "weight" in r["detail"][0]
    assert pp.fills().is_empty()


def test_no_short_selling(pp):
    pp.submit(D0, "BBB", "sell", 1, "Ind", "attempted short sale test")
    assert pp.process(D0 + timedelta(days=2))[0]["detail"] == "no short selling"


def test_kill_switch_blocks_everything(pp):
    pp.submit(D0, "AAA", "buy", 5, "Tech", "queued before kill switch")
    pp.set_kill_switch(True, "test")
    assert pp.process(D0 + timedelta(days=2))[0]["status"] == "rejected"
    oid = pp.submit(D0 + timedelta(days=2), "BBB", "buy", 1, "Ind", "submitted under kill switch")
    st = pp.wh.query("SELECT status FROM paper_orders WHERE order_id = ?", [oid])["status"][0]
    assert st == "rejected"


def test_reason_and_integer_qty_required(pp):
    with pytest.raises(PaperError):
        pp.submit(D0, "AAA", "buy", 1, "Tech", "")
    with pytest.raises(PaperError):
        pp.submit(D0, "AAA", "buy", 1.5, "Tech", "fractional shares test")


def test_sell_round_trip_and_reconcile(pp):
    pp.submit(D0, "AAA", "buy", 10, "Tech", "thesis T2 entry order")
    pp.process(D0 + timedelta(days=1))
    pp.submit(D0 + timedelta(days=7), "AAA", "sell", 10, "Tech", "thesis T2 exit: target reached")
    pp.process(D0 + timedelta(days=10))
    assert pp.holdings() == {}
    assert pp.cash() > 10_000 - 30  # gained from +6 USD/share, minus costs
    assert pp.reconcile({})["matched"]
    assert not pp.reconcile({"AAA": 3})["matched"]


def test_stale_price_rejected():
    wh = Warehouse()
    seed(wh, days=3)
    p = PaperPortfolio(wh)
    p.open(D0)
    later = D0 - timedelta(days=30)
    p.submit(later, "AAA", "buy", 1, "Tech", "order dated long before next price")
    assert p.process(D0 + timedelta(days=5))[0]["detail"] == "stale data"


def test_nav_and_performance(pp):
    pp.submit(D0, "AAA", "buy", 10, "Tech", "thesis T3 entry order")
    pp.process(D0 + timedelta(days=1))
    s = pp.nav_series(D0, D0 + timedelta(days=40))
    assert s.height == 30 and s["nav_eur"][0] == pytest.approx(10_000)
    perf = pp.performance(D0, D0 + timedelta(days=40))
    assert perf["status"] == "ok" and "dividends NOT included" in perf["benchmark"]


def test_performance_stats_known_values():
    nav = [100, 110, 99, 108.9]
    s = stats(nav, bench=[100, 100, 100, 100.0001])
    assert s["cumulative_return"] == pytest.approx(0.089)
    assert s["max_drawdown"] == pytest.approx(99 / 110 - 1)
    assert stats([100])["status"] == "insufficient_data"
