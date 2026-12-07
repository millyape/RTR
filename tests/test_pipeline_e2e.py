"""End-to-end: sync -> warehouse -> analysis -> report -> API, with a mock network (test data only)."""
import json
from datetime import date

import httpx
import pytest
from fastapi.testclient import TestClient

from conftest import build_facts, price_csv
from rtr.api.server import create_app
from rtr.app import Rtr
from rtr.core.settings import Settings


@pytest.fixture
def rtr(tmp_path, tickers_json, submissions_json):
    facts = build_facts()
    calls = []

    def handler(req: httpx.Request):
        u = str(req.url)
        calls.append(u)
        if "sec.gov" in u:
            assert req.headers["user-agent"] == "RTR test contact@example.org"
        if u.endswith("company_tickers_exchange.json"):
            return httpx.Response(200, json=tickers_json)
        if "/submissions/CIK0001234567.json" in u:
            return httpx.Response(200, json=submissions_json)
        if "/companyfacts/CIK0001234567.json" in u:
            return httpx.Response(200, json=facts)
        if "fredgraph.csv" in u:
            sid = req.url.params["id"]
            return httpx.Response(200, text=f"observation_date,{sid}\n2025-03-03,4.20\n2025-03-04,.\n")
        if "data-api.ecb.europa.eu" in u:
            return httpx.Response(200, text="KEY,TIME_PERIOD,OBS_VALUE\nX,2025-03-03,1.05\n")
        if "stooq.com" in u:
            s = req.url.params["s"]
            p0, drift = (100.0, 0.0004) if s == "spy.us" else (20.0, 0.0006)
            return httpx.Response(200, text=price_csv(date(2023, 1, 2), 560, p0, drift))
        return httpx.Response(404)

    s = Settings(home=tmp_path / "rtrhome", sec_user_agent="RTR test contact@example.org")
    r = Rtr(s, transport=httpx.MockTransport(handler))
    r.calls = calls
    return r


def test_full_pipeline(rtr):
    assert rtr.sync_universe() == 4
    meta = rtr.sync_company("TST")
    assert meta["sic"] == 3560 and meta["new_facts"] > 100
    assert rtr.sync_company("TST")["new_facts"] == 0          # cached + deduped
    rtr.sync_macro()
    assert rtr.sync_prices("SPY", "stooq") > 500 and rtr.sync_prices("TST", "stooq") > 500
    res = rtr.analyze("TST", as_of=date(2025, 3, 5))
    assert res["status"] == "ok" and res["data_quality"]["status"] == "ok"
    assert res["market"]["shares_outstanding"] == 100.0
    assert res["beta_estimate"]["beta"] is not None
    v = res["valuation"]
    assert v["status"] == "ok" and v["assumptions"]["wacc"]["cost_of_equity"] > 0.042
    sc = v["scenarios"]
    assert sc["conservative"]["value_per_share"] < sc["base"]["value_per_share"] < sc["optimistic"]["value_per_share"]
    assert v["reverse_dcf"]["implied_growth"] is not None or v["reverse_dcf"]["bound"]
    rep = open(res["report_path"]).read()
    for section in ("## Data quality", "## Financial statement analysis", "## Financial quality / forensics",
                    "## Intrinsic valuation (ESTIMATE)", "## Reverse valuation", "Analyst consensus: NOT AVAILABLE",
                    "Catalyst calendar: NOT RESEARCHED", "## Sources"):
        assert section in rep, section
    st = rtr.status()
    assert st["tables"]["research_runs"] == 1 and st["tables"]["snapshots"] >= 5
    assert st["tables"]["request_log"] == len(rtr.calls)


def test_point_in_time_analysis_uses_only_past_filings(rtr):
    rtr.sync_universe(); rtr.sync_company("TST"); rtr.sync_macro()
    res = rtr.analyze("TST", as_of=date(2023, 6, 1), write=False)
    assert res["statements"]["period_end"].max() == date(2022, 12, 31)


def test_missing_price_is_reported_not_invented(rtr):
    rtr.sync_universe(); rtr.sync_company("TST"); rtr.sync_macro()
    res = rtr.analyze("TST", as_of=date(2025, 3, 5), write=False)
    assert res["market"]["price"] is None and "margin_of_safety" not in res["valuation"]
    assert "no price" in res["valuation"]["price_note"]


def test_missing_risk_free_blocks_valuation(rtr):
    rtr.sync_universe(); rtr.sync_company("TST")
    res = rtr.analyze("TST", as_of=date(2025, 3, 5), write=False)
    assert res["valuation"]["status"] == "unavailable"


def test_api_read_only(rtr):
    rtr.sync_universe(); rtr.sync_company("TST"); rtr.sync_macro()
    c = TestClient(create_app(rtr))
    assert c.get("/health").json()["live_trading"] == "disabled"
    provs = c.get("/providers").json()
    fl = [p for p in provs if p["name"].startswith("Capital Fluere")][0]
    assert fl["status"] == "verified_browser_access"
    a = c.get("/company/TST/analysis", params={"as_of": "2025-03-05"}).json()
    assert a["status"] == "ok" and len(a["metrics"]) == 5
    json.dumps(a)  # serialisable
    assert c.get("/company/NOPE/analysis").status_code == 404
    assert c.post("/company/TST/analysis").status_code == 405


def test_fluere_consensus_flows_into_report(rtr, tmp_path):
    rtr.sync_universe(); rtr.sync_company("TST"); rtr.sync_macro()
    rtr.sync_prices("SPY", "stooq"); rtr.sync_prices("TST", "stooq")
    cap = {"source": "capital_fluere:browser_capture", "page_url": "https://capitalfluere.com/fluere-dashboard",
           "captured_at": "2025-03-04T12:00:00+00:00",
           "tickers": {"TST": {"forecast": {"revenue_cagr": "+6.0%", "eps_cagr": "+9.0%", "window": "FY25-FY29",
                                            "rows": [{"period": "FY 2025", "revenue": "1.10B +5.0%", "eps": "2.10 +4.0%", "ebitda": "-"}]},
                               "ratings": {"n_analysts": 12, "mean_target": "30.00", "min_target": "20.00",
                                           "max_target": "40.00", "consensus": "BUY", "as_of": "2025-03-01"}}}}
    f = tmp_path / "cap.json"; f.write_text(json.dumps(cap))
    assert rtr.ingest_fluere(f) > 5
    assert rtr.ingest_fluere(f) > 5            # idempotent: INSERT OR IGNORE
    res = rtr.analyze("TST", as_of=date(2025, 3, 5))
    c = res["consensus"]
    assert c["revenue_cagr"] == pytest.approx(0.06) and c["mean_target"] == 30.0 and c["n_analysts"] == 12
    assert c["value_at_consensus_growth"] is not None and c["reading"] is not None or c["implied_growth"] is None
    rep = open(res["report_path"]).read()
    assert "## Analyst consensus vs model vs market" in rep and "Capital Fluere" in rep
    assert "NOT AVAILABLE" not in rep.split("## Analyst consensus")[1].split("##")[0]
    # a capture made after as_of must not leak into a point-in-time analysis
    assert rtr.analyze("TST", as_of=date(2025, 3, 3), write=False)["consensus"] is None


def test_dashboard_html(rtr):
    rtr.sync_universe(); rtr.sync_company("TST"); rtr.sync_macro()
    rtr.sync_prices("SPY", "stooq"); rtr.sync_prices("TST", "stooq")
    rtr.analyze("TST", as_of=date(2025, 3, 5))
    out = rtr.dashboard(as_of=date(2025, 3, 5))
    page = out.read_text()
    import os, shutil
    if os.environ.get("RTR_KEEP_DASHBOARD"):          # manual visual check only
        shutil.copy(out, os.environ["RTR_KEEP_DASHBOARD"])
    assert page.startswith("<!DOCTYPE html>") and '"ticker": "TST"' in page
    assert "Intrinsic valuation (ESTIMATE)" in page and '"histogram"' in page and '"is": {"periods"' in page


def test_verdict_present_and_point_in_time(rtr):
    rtr.sync_universe(); rtr.sync_company("TST"); rtr.sync_macro()
    rtr.sync_prices("SPY", "stooq"); rtr.sync_prices("TST", "stooq")
    res = rtr.analyze("TST", as_of=date(2025, 3, 5), write=False)
    fv, vd = res["fair_value"], res["verdict"]
    assert vd["label"] in ("UNDERVALUED", "FAIR", "OVERVALUED", "NO VERDICT")
    assert "DCF (base)" in fv["methods"]
    for h in res["multiples_history"].get("history", []):
        assert h["date"] <= "2025-03-05"
    if fv["fair"] is not None:
        assert fv["low"] <= fv["fair"] <= fv["high"]
