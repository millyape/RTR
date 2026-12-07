import pytest

from rtr.core.mandate import DEFAULT_MANDATE, ExecutionMode, LiveTradingDisabled, Mandate, RiskLimits
from rtr.portfolio.risk import Position, check_portfolio, max_shares


def test_default_mandate_matches_spec():
    m = DEFAULT_MANDATE
    assert m.initial_capital == 10_000 and m.base_currency == "EUR"
    assert m.risk.max_position_weight == 0.15 and m.risk.max_sector_weight == 0.30
    assert m.risk.min_cash_weight == 0.10 and m.risk.max_invested_weight == 0.90
    assert m.mode is ExecutionMode.RESEARCH


def test_live_mode_cannot_be_enabled():
    with pytest.raises(LiveTradingDisabled):
        Mandate(mode=ExecutionMode.LIVE)


@pytest.mark.parametrize("kw", [{"leverage_allowed": True}, {"short_selling_allowed": True},
                                {"derivatives_allowed": True}, {"crypto_allowed": True}])
def test_forbidden_instruments(kw):
    with pytest.raises(ValueError):
        RiskLimits(**kw)


def test_paid_budget_rejected():
    with pytest.raises(ValueError):
        Mandate(monthly_research_budget=10)


def test_risk_check_passes_compliant_portfolio():
    pos = [Position(f"T{i}", f"S{i%4}", 10, 100.0) for i in range(6)]   # 6 x 1000 = 6000
    assert check_portfolio(pos, cash=4000) == []


def test_risk_check_vetoes_each_breach():
    pos = [Position("A", "Tech", 20, 100.0), Position("B", "Tech", 14, 100.0), Position("C", "X", -1, 10.0)]
    v = check_portfolio(pos, cash=200)  # 200 / 3590 NAV = 5.6% cash
    text = " ".join(v)
    assert "A: weight" in text and "sector Tech" in text and "short" in text and "cash" in text


def test_negative_cash_is_leverage():
    assert any("leverage" in x for x in check_portfolio([], cash=-1))


def test_max_shares_integer_and_capped():
    assert max_shares(333.0, 10_000) == 4      # 4*333 = 1332 <= 1500, 5*333 = 1665 > 1500
    assert max_shares(0, 10_000) == 0
