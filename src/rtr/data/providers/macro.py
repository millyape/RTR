"""Macro & FX adapters: FRED (no-key CSV endpoint) and ECB Data Portal (SDMX CSV)."""
from __future__ import annotations

import csv
import io
from datetime import date

import polars as pl

from rtr.core.provenance import utcnow
from rtr.data.http import HttpClient
from rtr.data.providers.base import ProviderInfo
from rtr.warehouse.store import Warehouse

FRED_INFO = ProviderInfo(
    name="FRED (St. Louis Fed)", kind="US macro, rates", access="fredgraph.csv download, no key",
    license_note="Most series public domain; some third-party series carry their own copyright - check per series",
    rate_limit="not published for fredgraph.csv; RTR throttles to 1 req/s and caches 12h",
    coverage="~800k US and international series", integration="official download endpoint",
    status="implemented_unverified_live",
    limitations=["No vintage (ALFRED) history via this endpoint: values may be revised; "
                 "available_at is unknown and recorded as NULL, so backtests must apply a publication lag"],
)
ECB_INFO = ProviderInfo(
    name="ECB Data Portal", kind="euro FX reference rates, euro-area macro",
    access="SDMX REST (data-api.ecb.europa.eu), no key", license_note="ECB reuse policy: free reuse with attribution",
    rate_limit="not published; RTR throttles to 1 req/s", coverage="EXR reference rates since 1999",
    integration="official API", status="implemented_unverified_live",
    limitations=["Reference rates are published ~16:00 CET on TARGET days only"],
)

FRED_CSV = "https://fred.stlouisfed.org/graph/fredgraph.csv"
ECB_EXR = "https://data-api.ecb.europa.eu/service/data/EXR/D.{ccy}.EUR.SP00.A"

# Series RTR needs for valuation and regime work (all FRED ids).
CORE_FRED_SERIES = {
    "DGS10": "US 10y Treasury constant maturity, %",
    "DGS3MO": "US 3m Treasury, %",
    "T10Y2Y": "10y-2y spread, %",
    "BAMLH0A0HYM2": "US high-yield OAS, %",
    "CPIAUCSL": "US CPI all items, index",
    "UNRATE": "US unemployment rate, %",
    "INDPRO": "US industrial production, index",
    "DEXUSEU": "USD per 1 EUR (Fed H.10 noon rate), fallback for ECB",
}


def parse_fred_csv(text: str, series_id: str, snapshot_id: str) -> pl.DataFrame:
    rows = list(csv.reader(io.StringIO(text)))
    header, body = rows[0], rows[1:]
    di = 0
    vi = header.index(series_id) if series_id in header else 1
    dates, vals = [], []
    for r in body:
        if len(r) <= vi or r[vi] in (".", ""):
            continue
        dates.append(date.fromisoformat(r[di]))
        vals.append(float(r[vi]))
    n, now = len(vals), utcnow()
    return pl.DataFrame({
        "provider": ["fred"] * n, "series_id": [series_id] * n, "obs_date": dates, "value": vals,
        "unit": [CORE_FRED_SERIES.get(series_id, "")] * n, "available_at": pl.Series([None] * n, dtype=pl.Date),
        "source": ["fred:fredgraph.csv"] * n, "snapshot_id": [snapshot_id] * n, "ingested_at": [now] * n,
    })


def parse_ecb_csv(text: str, ccy: str, snapshot_id: str) -> pl.DataFrame:
    reader = csv.DictReader(io.StringIO(text))
    dates, vals = [], []
    for r in reader:
        if not r.get("OBS_VALUE"):
            continue
        dates.append(date.fromisoformat(r["TIME_PERIOD"]))
        vals.append(float(r["OBS_VALUE"]))
    n, now = len(vals), utcnow()
    return pl.DataFrame({
        "provider": ["ecb"] * n, "series_id": [f"EXR.D.{ccy}.EUR"] * n, "obs_date": dates, "value": vals,
        "unit": [f"{ccy} per 1 EUR"] * n, "available_at": dates,  # published same TARGET day
        "source": ["ecb:EXR"] * n, "snapshot_id": [snapshot_id] * n, "ingested_at": [now] * n,
    })


class MacroProvider:
    def __init__(self, http: HttpClient, wh: Warehouse):
        self.http, self.wh = http, wh

    def sync_fred(self, series_id: str) -> int:
        resp = self.http.get(FRED_CSV, params={"id": series_id})
        self.wh.record_snapshot(resp.sha256, "fred", resp.url, resp.fetched_at, resp.snapshot_path)
        return self.wh.insert_df("macro_obs", parse_fred_csv(resp.text(), series_id, resp.sha256))

    def sync_ecb_fx(self, ccy: str = "USD") -> int:
        resp = self.http.get(ECB_EXR.format(ccy=ccy), params={"format": "csvdata"})
        self.wh.record_snapshot(resp.sha256, "ecb", resp.url, resp.fetched_at, resp.snapshot_path)
        return self.wh.insert_df("macro_obs", parse_ecb_csv(resp.text(), ccy, resp.sha256))
