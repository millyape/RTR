from dataclasses import replace

import numpy as np
import pytest

from rtr.valuation import dcf

BASE = dcf.DcfAssumptions(revenue0=1000, growth=0.08, fcff_margin=0.12, wacc=0.09, terminal_growth=0.02)
CS = dcf.CapitalStructure(net_debt=100, shares=50)


def test_constant_growth_equals_gordon_closed_form():
    a = replace(BASE, growth=0.02)
    ev = dcf.enterprise_value(a)["ev"]
    assert ev == pytest.approx(1000 * 1.02 * 0.12 / (0.09 - 0.02), rel=1e-12)


def test_growth_path_fades_to_terminal():
    p = dcf.growth_path(BASE)
    assert p[:5] == [0.08] * 5 and p[5] > p[-1] > 0.02 and len(p) == 10


def test_equity_bridge():
    ev = dcf.enterprise_value(BASE)["ev"]
    assert dcf.value_per_share(BASE, CS) == pytest.approx((ev - 100) / 50)


def test_wacc_must_exceed_terminal_growth():
    with pytest.raises(ValueError):
        dcf.enterprise_value(replace(BASE, wacc=0.022))


def test_scenarios_ordered():
    s = dcf.scenarios(BASE, CS)
    assert s["conservative"]["value_per_share"] < s["base"]["value_per_share"] < s["optimistic"]["value_per_share"]


def test_sensitivity_monotone():
    g = np.array(dcf.sensitivity(BASE, CS)["value"], dtype=float)
    assert (np.diff(g, axis=0) < 0).all()   # higher WACC -> lower value
    assert (np.diff(g, axis=1) > 0).all()   # higher growth -> higher value


def test_reverse_dcf_round_trip():
    price = dcf.value_per_share(replace(BASE, growth=0.13), CS)
    r = dcf.implied_growth(BASE, CS, price)
    assert r["implied_growth"] == pytest.approx(0.13, abs=1e-6)
    m = dcf.implied_margin(BASE, CS, dcf.value_per_share(replace(BASE, fcff_margin=0.2), CS))
    assert m["implied_fcff_margin"] == pytest.approx(0.2)


def test_reverse_dcf_out_of_bounds_reports_honestly():
    r = dcf.implied_growth(BASE, CS, price=1e9)
    assert r["implied_growth"] is None and "above" in r["bound"]


def test_monte_carlo_reproducible_and_centred():
    a = dcf.monte_carlo(BASE, CS, n=20_000, seed=1)
    b = dcf.monte_carlo(BASE, CS, n=20_000, seed=1)
    assert a["percentiles"] == b["percentiles"]
    base_v = dcf.value_per_share(BASE, CS)
    assert abs(a["percentiles"]["p50"] / base_v - 1) < 0.10
    assert a["percentiles"]["p10"] < base_v < a["percentiles"]["p90"]
    assert 0.3 < dcf.probability_value_above(a, base_v) < 0.7


def test_monte_carlo_vectorized_matches_scalar():
    draws = np.array([[0.05, 0.1, 0.08, 0.02], [0.12, 0.15, 0.10, 0.025]])
    v = dcf._vectorized_values(BASE, CS, draws)
    for row, val in zip(draws, v):
        a = replace(BASE, growth=row[0], fcff_margin=row[1], wacc=row[2], terminal_growth=row[3])
        assert val == pytest.approx(dcf.value_per_share(a, CS), rel=1e-12)


def test_wacc_inputs():
    w = dcf.wacc(dcf.DiscountRateInputs(risk_free=0.04, beta=1.2, equity_risk_premium=0.05,
                                         pre_tax_cost_of_debt=0.06, tax_rate=0.25, market_cap=800, debt=200))
    assert w["cost_of_equity"] == pytest.approx(0.10)
    assert w["wacc"] == pytest.approx(0.8 * 0.10 + 0.2 * 0.06 * 0.75)


def test_residual_income_at_cost_of_equity_equals_book():
    r = dcf.residual_income_value(20.0, roe=0.09, cost_of_equity=0.09, payout=0.4)
    assert r["value_per_share"] == pytest.approx(20.0)
    assert dcf.residual_income_value(20.0, 0.15, 0.09, 0.4)["value_per_share"] > 20
