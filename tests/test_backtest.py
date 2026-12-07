"""Backtest engine on synthetic data (test data only)."""
import io
from datetime import date

import polars as pl
import pytest

from conftest import build_facts, price_csv
from rtr.backtest.engine import Data, StrategyParams, bootstrap, rebalance_dates, run, select, signal, trade_returns
from rtr.backtest.report import evaluate, page
from rtr.data.providers.sec import parse_company_facts


def _px(p0, drift, n=900, start=date(2021, 6, 1)):
    df = pl.read_csv(io.StringIO(price_csv(start, n, p0, drift)), try_parse_dates=True)
    return df.select(pl.col("Date").alias("px_date"), pl.col("Close").alias("close"), pl.col("Close").alias("adj_close"))


@pytest.fixture
def data():
    f = parse_company_facts(build_facts(), "s")
    prices = {"CHEAP": _px(8.0, 0.0004), "MID": _px(20.0, 0.0004), "DEAR": _px(60.0, 0.0002)}
    spy = _px(100.0, 0.0003)
    days = spy["px_date"].to_list()
    fx = pl.DataFrame({"obs_date": days, "value": [1.10] * len(days)})
    rf = pl.DataFrame({"obs_date": days, "value": [4.0] * len(days)})
    return Data(facts={t: f for t in prices}, sic={t: 3560 for t in prices}, prices=prices, spy=spy, fx=fx, rf=rf)


def test_rebalance_dates_quarterly():
    days = [date(2024, 1, 2), date(2024, 1, 3), date(2024, 4, 1), date(2024, 4, 2), date(2024, 7, 1)]
    assert rebalance_dates(days, date(2024, 1, 1), date(2024, 12, 31)) == [date(2024, 1, 2), date(2024, 4, 1), date(2024, 7, 1)]


def test_signal_is_point_in_time(data):
    # FY2023 10-K is filed 2024-02-15: a signal on that day must not see it, the next day must
    before = signal(data, "MID", date(2024, 2, 15), StrategyParams())
    after = signal(data, "MID", date(2024, 2, 17), StrategyParams())
    assert before["label"] != "NO VERDICT" and after["label"] != "NO VERDICT"
    assert before["fair"] != after["fair"]


def test_select_rules():
    p = StrategyParams(max_positions=2)
    sigs = [{"ticker": "A", "label": "UNDERVALUED", "upside": 0.5, "confidence": "HIGH", "forensics": "green"},
            {"ticker": "B", "label": "UNDERVALUED", "upside": 0.9, "confidence": "LOW", "forensics": "green"},
            {"ticker": "C", "label": "UNDERVALUED", "upside": 0.3, "confidence": "MEDIUM", "forensics": "red"},
            {"ticker": "D", "label": "UNDERVALUED", "upside": 0.2, "confidence": "MEDIUM", "forensics": "amber"},
            {"ticker": "E", "label": "FAIR", "upside": 0.1, "confidence": "HIGH", "forensics": "green"}]
    assert [s["ticker"] for s in select(sigs, p)] == ["A", "D"]


def test_run_accounts_for_costs_and_cash(data):
    p = StrategyParams(min_confidence="LOW", max_positions=2)
    r = run(data, date(2023, 1, 1), date(2024, 12, 31), p)
    assert len(r["nav"]) == len(r["days"]) == len(r["bench"])
    assert r["bench"][0] == pytest.approx(10_000)
    if r["trades"]:
        assert all(t["fee_eur"] >= 4.90 for t in r["trades"])
        first = r["trades"][0]
        assert first["side"] == "buy" and first["date"] >= "2023-01-01"
    for h in r["holdings"]:
        assert h["cash_eur"] >= -1e-6
    assert all(isinstance(x, float) for x in trade_returns(r))


def test_bootstrap_shapes():
    nav = [100 * (1.0003 ** i) for i in range(400)]
    b = bootstrap(nav, n_paths=500, horizon_days=63)
    assert b["status"] == "ok" and b["return"]["p50"] > 0 and b["prob_loss"] < 0.5


def test_evaluate_and_page(data):
    res = evaluate(data, date(2023, 1, 1), date(2024, 12, 31), StrategyParams(min_confidence="LOW"), n_random=3)
    assert res["segments"] and res["random_test"]["n"] == 3 and len(res["sensitivity"]) == 7
    html = page(res)
    assert html.startswith("<!DOCTYPE html>") and "Random-portfolio test" in html


def test_spy_parking_variant_invests_idle_money(data):
    base = run(data, date(2023, 1, 1), date(2024, 12, 31), StrategyParams(min_confidence="LOW", max_positions=2))
    park = run(data, date(2023, 1, 1), date(2024, 12, 31), StrategyParams(min_confidence="LOW", max_positions=2, park_in_spy=True))
    assert any(t.get("parking") for t in park["trades"]) and not any(t.get("parking") for t in base["trades"])
    assert min(h["cash_eur"] for h in park["holdings"]) < min(h["cash_eur"] for h in base["holdings"])


def test_spy_parking_does_not_block_stock_buys(data):
    p = StrategyParams(min_confidence="LOW", max_positions=2)
    base = run(data, date(2023, 1, 1), date(2024, 12, 31), p)
    from dataclasses import replace
    park = run(data, date(2023, 1, 1), date(2024, 12, 31), replace(p, park_in_spy=True))
    stock_buys = lambda r: sorted((t["date"], t["ticker"]) for t in r["trades"] if t["side"] == "buy" and not t.get("parking"))  # noqa: E731
    assert stock_buys(park) == stock_buys(base)
