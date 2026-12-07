from datetime import date

import pytest

from rtr.data.http import ProviderError
from rtr.data.providers.fluere_capture import Capture, cross_check, ingest, parse_number
from rtr.data.providers.macro import parse_ecb_csv, parse_fred_csv
from rtr.data.providers.prices import parse_alphavantage_daily, parse_stooq_csv
from rtr.data.providers.sec import SecProvider, parse_company_facts, parse_filings, parse_tickers
from rtr.universe.build import build_universe
from rtr.warehouse.store import Warehouse


def test_parse_tickers_and_universe(tickers_json):
    df = parse_tickers(tickers_json, "snap")
    assert df.height == 4 and set(df.columns) >= {"cik", "ticker", "exchange", "source", "snapshot_id", "as_of"}
    u = build_universe(df)
    assert set(u["ticker"]) == {"TST", "SPY"}          # warrant + OTC removed


def test_parse_company_facts_keeps_provenance(companyfacts):
    df = parse_company_facts(companyfacts, "snap1")
    assert (df["snapshot_id"] == "snap1").all() and df["filed"].null_count() == 0
    rev = df.filter(df["concept"] == "Revenues")
    assert rev.height == 6   # 5 annual + 1 quarterly


def test_warehouse_dedupes_reingest(companyfacts):
    wh = Warehouse()
    df = parse_company_facts(companyfacts, "s")
    n1 = wh.insert_df("xbrl_facts", df)
    n2 = wh.insert_df("xbrl_facts", df)
    assert n1 == df.height and n2 == 0


def test_parse_filings(submissions_json):
    f = parse_filings(submissions_json, "s")
    assert f["form"][0] == "10-K" and f["filing_date"][0] == date(2025, 2, 15)


def test_sec_requires_user_agent():
    with pytest.raises(ProviderError):
        SecProvider(None, None, None)


def test_fred_csv_handles_missing_and_both_headers():
    t1 = "observation_date,DGS10\n2024-01-02,3.95\n2024-01-03,.\n2024-01-04,3.99\n"
    t2 = "DATE,DGS10\n2024-01-02,3.95\n"
    d1, d2 = parse_fred_csv(t1, "DGS10", "s"), parse_fred_csv(t2, "DGS10", "s")
    assert d1["value"].to_list() == [3.95, 3.99] and d2.height == 1
    assert d1["available_at"].null_count() == 2   # vintage unknown -> NULL, never invented


def test_ecb_csv():
    t = "KEY,FREQ,TIME_PERIOD,OBS_VALUE\nEXR.D.USD.EUR.SP00.A,D,2024-01-02,1.0956\n"
    d = parse_ecb_csv(t, "USD", "s")
    assert d["value"][0] == 1.0956 and d["unit"][0] == "USD per 1 EUR"


def test_stooq_and_alphavantage():
    s = parse_stooq_csv("Date,Open,High,Low,Close,Volume\n2024-01-02,1,2,0.5,1.5,100\n", "X.US", "s", "USD")
    assert s["close"][0] == 1.5
    with pytest.raises(ProviderError):
        parse_stooq_csv("No data", "X.US", "s", "USD")
    with pytest.raises(ProviderError):
        parse_stooq_csv("<html><script>verify you are human</script></html>", "X.US", "s", "USD")
    with pytest.raises(ProviderError):
        parse_alphavantage_daily({"Note": "rate limit"}, "X", "s", "USD")
    a = parse_alphavantage_daily({"Time Series (Daily)": {"2024-01-02": {"1. open": "1", "2. high": "2", "3. low": "0.5",
                                                                         "4. close": "1.5", "5. volume": "10"}}}, "X", "s", "USD")
    assert a["close"][0] == 1.5


@pytest.mark.parametrize("raw,val,unit", [("1.2B", 1.2e9, ""), ("$45.10", 45.10, ""), ("12.5%", 0.125, "ratio"),
                                          ("(3.4)", -3.4, ""), ("1,234", 1234.0, ""), ("n/a", None, "")])
def test_fluere_number_parsing(raw, val, unit):
    v, u = parse_number(raw)
    assert (v == pytest.approx(val) if val is not None else v is None) and u == unit


def test_fluere_ingest_restricted_to_domain_and_labelled():
    from datetime import datetime, timezone
    wh = Warehouse()
    cap = Capture("tst", "https://capitalfluere.com/terminal/TST", "TST", datetime(2026, 12, 7, tzinfo=timezone.utc),
                  {"Revenue TTM": "1.46B", "Moat": "wide"}, {"Revenue TTM": "Revenue TTM 1.46B"})
    assert ingest(wh, cap) == 2
    df = wh.query("SELECT * FROM fluere_observations ORDER BY field")
    assert df["source"].unique().to_list() == ["capital_fluere:browser_capture"]
    assert df.filter(df["field"] == "Moat")["quality"][0] == "unverified"
    with pytest.raises(ValueError):
        ingest(wh, Capture("x", "https://evil.example/", "", cap.captured_at, {}, {}))
    assert cross_check(1.46e9, 1.4641e9)["agrees"]


def test_tiingo_parse_and_header_token(tmp_path):
    import httpx
    from rtr.data.http import HttpClient, default_policies
    from rtr.data.providers.prices import PriceProvider, parse_tiingo_daily
    seen = {}

    def h(req):
        seen["auth"] = req.headers.get("authorization"); seen["url"] = str(req.url)
        return httpx.Response(200, json=[{"date": "2025-01-02T00:00:00.000Z", "open": 1, "high": 2, "low": 0.5,
                                          "close": 1.5, "adjClose": 1.4, "volume": 10}])
    wh = Warehouse()
    http = HttpClient(tmp_path / "c", tmp_path / "r", default_policies(None), transport=httpx.MockTransport(h))
    n = PriceProvider(http, wh, tiingo_key="SECRET").sync_tiingo("spy")
    assert n == 1 and seen["auth"] == "Token SECRET" and "SECRET" not in seen["url"]
    assert wh.query("SELECT adj_close FROM prices")["adj_close"][0] == 1.4
    with pytest.raises(ProviderError):
        parse_tiingo_daily({"detail": "Invalid token"}, "X", "s")
