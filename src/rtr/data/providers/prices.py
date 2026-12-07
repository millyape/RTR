"""End-of-day price adapters.

There is no free *primary* source of global EOD prices with clear automated-use terms.
- Stooq CSV: free, no key; terms for automated use are not clearly published -> UNVERIFIED.
- Alpha Vantage: free key, 25 requests/day on the free tier (per their docs); user supplies own key.
Prices from either source are labelled with their provider and never mixed silently.
"""
from __future__ import annotations

import csv
import io
from datetime import date

import polars as pl

from rtr.core.provenance import utcnow
from rtr.data.http import HttpClient, ProviderError
from rtr.data.providers.base import ProviderInfo
from rtr.warehouse.store import Warehouse

STOOQ_INFO = ProviderInfo(
    name="Stooq", kind="EOD prices (global)", access="CSV download, no key",
    license_note="Automated-use terms not clearly published: treat as UNVERIFIED, personal research only",
    rate_limit="unpublished; RTR throttles to 1 request / 2 s", coverage="US, DE, UK, JP and others via suffixes",
    integration="public download", status="implemented_unverified_live",
    limitations=["Close prices may be split-adjusted only; dividend adjustment not documented",
                 "No corporate-action file: total return must be built separately"],
)
ALPHAVANTAGE_INFO = ProviderInfo(
    name="Alpha Vantage", kind="EOD prices, fundamentals, FX", access="REST with free API key (user-supplied)",
    license_note="Alpha Vantage terms of service; free tier for personal use",
    rate_limit="free tier: 25 requests/day", coverage="global equities via exchange suffixes",
    integration="official API", status="implemented_unverified_live",
    limitations=["25 requests/day makes it a spot-check / cross-check source, not a bulk source",
                 "Adjusted daily series is a premium endpoint; RTR uses TIME_SERIES_DAILY (unadjusted)"],
)


def parse_stooq_csv(text: str, symbol: str, snapshot_id: str, currency: str) -> pl.DataFrame:
    if not text.strip() or text.strip().lower().startswith("no data"):
        raise ProviderError(f"stooq: no data for {symbol}")
    rd = csv.DictReader(io.StringIO(text))
    rows = [r for r in rd if r.get("Close")]
    n, now = len(rows), utcnow()
    f = lambda k: [float(r[k]) if r.get(k) not in (None, "") else None for r in rows]  # noqa: E731
    return pl.DataFrame({
        "provider": ["stooq"] * n, "symbol": [symbol] * n,
        "px_date": [date.fromisoformat(r["Date"]) for r in rows],
        "open": f("Open"), "high": f("High"), "low": f("Low"), "close": f("Close"),
        "adj_close": pl.Series([None] * n, dtype=pl.Float64), "volume": f("Volume"),
        "currency": [currency] * n, "source": ["stooq:csv"] * n, "snapshot_id": [snapshot_id] * n,
        "ingested_at": [now] * n,
    })


def parse_alphavantage_daily(js: dict, symbol: str, snapshot_id: str, currency: str) -> pl.DataFrame:
    if "Note" in js or "Information" in js or "Error Message" in js:
        raise ProviderError(f"alphavantage: {js.get('Note') or js.get('Information') or js.get('Error Message')}")
    ts = js.get("Time Series (Daily)", {})
    items = sorted(ts.items())
    n, now = len(items), utcnow()
    g = lambda k: [float(v[k]) for _, v in items]  # noqa: E731
    return pl.DataFrame({
        "provider": ["alphavantage"] * n, "symbol": [symbol] * n,
        "px_date": [date.fromisoformat(d) for d, _ in items],
        "open": g("1. open"), "high": g("2. high"), "low": g("3. low"), "close": g("4. close"),
        "adj_close": pl.Series([None] * n, dtype=pl.Float64), "volume": g("5. volume"),
        "currency": [currency] * n, "source": ["alphavantage:TIME_SERIES_DAILY"] * n,
        "snapshot_id": [snapshot_id] * n, "ingested_at": [now] * n,
    })


class PriceProvider:
    def __init__(self, http: HttpClient, wh: Warehouse, alphavantage_key: str | None = None):
        self.http, self.wh, self._av_key = http, wh, alphavantage_key

    def sync_stooq(self, symbol: str, currency: str = "USD") -> int:
        resp = self.http.get("https://stooq.com/q/d/l/", params={"s": symbol.lower(), "i": "d"})
        self.wh.record_snapshot(resp.sha256, "stooq", resp.url, resp.fetched_at, resp.snapshot_path)
        return self.wh.insert_df("prices", parse_stooq_csv(resp.text(), symbol.upper(), resp.sha256, currency))

    def sync_alphavantage(self, symbol: str, currency: str = "USD") -> int:
        if not self._av_key:
            raise ProviderError("RTR_ALPHAVANTAGE_KEY not set")
        resp = self.http.get("https://www.alphavantage.co/query", params={
            "function": "TIME_SERIES_DAILY", "symbol": symbol, "outputsize": "compact", "apikey": self._av_key})
        js = resp.json()
        df = parse_alphavantage_daily(js, symbol.upper(), resp.sha256, currency)
        # the cached URL contains the key; the snapshot record stores the URL without it
        self.wh.record_snapshot(resp.sha256, "alphavantage", resp.url.split("&apikey=")[0], resp.fetched_at,
                                resp.snapshot_path)
        return self.wh.insert_df("prices", df)
