import pytest

from rtr.forensics.scores import altman_z2, assess, beneish, piotroski, sloan_accruals

PREV = dict(net_income=90, cfo=120, total_assets=1000, current_assets=400, current_liabilities=200, revenue=1000,
            gross_profit=400, long_term_debt=300, shares_diluted=100, receivables=100, ppe_net=300, dna=30, sga=150,
            operating_income=150, interest_expense=10, equity=500, retained_earnings=200, total_liabilities=500,
            capex=40)
CUR = dict(PREV, net_income=110, cfo=150, total_assets=1050, current_assets=450, revenue=1100, gross_profit=460,
           long_term_debt=280, receivables=105, operating_income=170)


def test_piotroski_hand_count():
    r = piotroski(CUR, PREV)
    # roa+ cfo+ roa up, cfo>ni, lev down, cr up, no dilution, gm up (41.8>40), turnover up -> 9
    assert r.applicable and r.value == 9 and r.reading.startswith("strong")


def test_piotroski_not_for_financials():
    assert not piotroski(CUR, PREV, sic=6022).applicable


def test_beneish_formula():
    r = beneish(CUR, PREV)
    c = r.components
    m = (-4.84 + 0.92 * c["dsri"] + 0.528 * c["gmi"] + 0.404 * c["aqi"] + 0.892 * c["sgi"] + 0.115 * c["depi"]
         - 0.172 * c["sgai"] + 4.679 * c["tata"] - 0.327 * c["lvgi"])
    assert r.value == pytest.approx(m)
    assert c["sgi"] == pytest.approx(1.1) and c["tata"] == pytest.approx((110 - 150) / 1050)
    assert r.value < -1.78


def test_beneish_missing_inputs_not_applicable():
    r = beneish({k: v for k, v in CUR.items() if k != "sga"}, PREV)
    assert not r.applicable and "sga" in r.reason


def test_altman_z2():
    r = altman_z2(CUR)
    ta = 1050
    z = 6.56 * (250 / ta) + 3.26 * (200 / ta) + 6.72 * (170 / ta) + 1.05 * (500 / 500)
    assert r.value == pytest.approx(z) and r.reading.startswith("safe")


def test_sloan():
    assert sloan_accruals(CUR, PREV).value == pytest.approx((110 - 150) / 1025)


def test_assess_combines_and_flags():
    ok = assess([PREV, CUR])
    assert ok["status"] == "green" and ok["flags"] == []
    bad = dict(CUR, receivables=200, sbc=200, cfo=20, operating_income=20, interest_expense=10)
    out = assess([PREV, bad])
    assert out["status"] in ("amber", "red") and any("receivables" in f for f in out["flags"])
    assert assess([CUR])["status"] == "insufficient_data"
