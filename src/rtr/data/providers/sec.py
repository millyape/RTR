"""SEC EDGAR + XBRL Company Facts adapter (primary US source, free, no key).

Docs: https://www.sec.gov/edgar/sec-api-documentation ; fair access: <=10 req/s with a
descriptive User-Agent including contact details.
"""
from __future__ import annotations

from datetime import date

import polars as pl

from rtr.core.provenance import utcnow
from rtr.data.http import HttpClient, ProviderError
from rtr.data.providers.base import ProviderInfo
from rtr.warehouse.store import Warehouse

INFO = ProviderInfo(
    name="SEC EDGAR / XBRL",
    kind="filings, financial statements",
    access="public REST (data.sec.gov), no key, User-Agent with contact required",
    license_note="US government public data; SEC fair-access policy applies",
    rate_limit="max 10 requests/second (RTR uses <=5)",
    coverage="US SEC registrants (10-K/10-Q filers, some 20-F/40-F foreign private issuers)",
    integration="official API",
    status="implemented_unverified_live",
    limitations=[
        "XBRL data from ~2009 onward; small-company detail tagging from ~2011",
        "Companies may use custom/extension tags not mapped by RTR",
        "Not a source of prices, estimates or non-US-listed issuers",
    ],
)

TICKERS_URL = "https://www.sec.gov/files/company_tickers_exchange.json"
FACTS_URL = "https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010d}.json"
SUBMISSIONS_URL = "https://data.sec.gov/submissions/CIK{cik:010d}.json"


class SecProvider:
    name = "sec"

    def __init__(self, http: HttpClient, wh: Warehouse, user_agent: str | None):
        if not user_agent:
            raise ProviderError(
                "Set RTR_SEC_USER_AGENT, e.g. 'RTR research your-email@example.com' (SEC fair-access policy)"
            )
        self.http, self.wh = http, wh

    def _snap(self, resp):
        self.wh.record_snapshot(resp.sha256, self.name, resp.url, resp.fetched_at, resp.snapshot_path)

    def sync_tickers(self) -> pl.DataFrame:
        resp = self.http.get(TICKERS_URL)
        self._snap(resp)
        df = parse_tickers(resp.json(), resp.sha256)
        self.wh.insert_df("securities", df, conflict_ignore=False)
        return df

    def sync_submissions(self, cik: int) -> dict:
        resp = self.http.get(SUBMISSIONS_URL.format(cik=cik))
        self._snap(resp)
        js = resp.json()
        self.wh.insert_df("filings", parse_filings(js, resp.sha256))
        return {
            "cik": cik, "name": js.get("name"), "sic": _int(js.get("sic")),
            "sic_description": js.get("sicDescription"), "fiscal_year_end": js.get("fiscalYearEnd"),
            "tickers": js.get("tickers", []), "exchanges": js.get("exchanges", []),
        }

    def sync_company_facts(self, cik: int) -> int:
        resp = self.http.get(FACTS_URL.format(cik=cik))
        self._snap(resp)
        df = parse_company_facts(resp.json(), resp.sha256)
        return self.wh.insert_df("xbrl_facts", df)


def _int(x):
    try:
        return int(x)
    except (TypeError, ValueError):
        return None


def parse_tickers(js: dict, snapshot_id: str) -> pl.DataFrame:
    fields = js["fields"]
    rows = [dict(zip(fields, r)) for r in js["data"]]
    now = utcnow()
    return pl.DataFrame({
        "security_id": [f"US:{r['ticker']}" for r in rows],
        "cik": [int(r["cik"]) for r in rows],
        "ticker": [r["ticker"] for r in rows],
        "name": [r["name"] for r in rows],
        "exchange": [r.get("exchange") for r in rows],
        "country": ["US"] * len(rows),          # listing venue, not necessarily domicile
        "currency": ["USD"] * len(rows),
        "status": ["listed_per_sec_ticker_file"] * len(rows),
        "source": ["sec:company_tickers_exchange"] * len(rows),
        "snapshot_id": [snapshot_id] * len(rows),
        "as_of": [now.date()] * len(rows),
        "ingested_at": [now] * len(rows),
    })


def parse_filings(js: dict, snapshot_id: str) -> pl.DataFrame:
    rec = js.get("filings", {}).get("recent", {})
    n = len(rec.get("accessionNumber", []))
    if n == 0:
        return pl.DataFrame()
    now = utcnow()

    def d(s):
        return date.fromisoformat(s) if s else None

    return pl.DataFrame({
        "cik": [int(js["cik"])] * n,
        "accn": rec["accessionNumber"],
        "form": rec["form"],
        "filing_date": [d(x) for x in rec["filingDate"]],
        "report_date": [d(x) for x in rec.get("reportDate", [None] * n)],
        "acceptance_ts": rec.get("acceptanceDateTime", [None] * n),
        "primary_doc": rec.get("primaryDocument", [None] * n),
        "source": ["sec:submissions"] * n,
        "snapshot_id": [snapshot_id] * n,
        "ingested_at": [now] * n,
    })


def parse_company_facts(js: dict, snapshot_id: str) -> pl.DataFrame:
    cik = int(js["cik"])
    out = {k: [] for k in ("taxonomy", "concept", "unit", "period_start", "period_end", "value",
                           "accn", "form", "fy", "fp", "filed", "frame")}
    for tax, concepts in js.get("facts", {}).items():
        for concept, body in concepts.items():
            for unit, facts in body.get("units", {}).items():
                for f in facts:
                    if f.get("val") is None or f.get("end") is None:
                        continue
                    out["taxonomy"].append(tax)
                    out["concept"].append(concept)
                    out["unit"].append(unit)
                    out["period_start"].append(date.fromisoformat(f["start"]) if f.get("start") else None)
                    out["period_end"].append(date.fromisoformat(f["end"]))
                    out["value"].append(float(f["val"]))
                    out["accn"].append(f.get("accn"))
                    out["form"].append(f.get("form"))
                    out["fy"].append(f.get("fy"))
                    out["fp"].append(f.get("fp"))
                    out["filed"].append(date.fromisoformat(f["filed"]) if f.get("filed") else None)
                    out["frame"].append(f.get("frame"))
    n = len(out["value"])
    now = utcnow()
    df = pl.DataFrame(out, schema_overrides={"fy": pl.Int32, "period_start": pl.Date})
    return df.with_columns(
        pl.lit(cik, dtype=pl.Int64).alias("cik"),
        pl.lit("sec:companyfacts").alias("source"),
        pl.lit(snapshot_id).alias("snapshot_id"),
        pl.lit(now).alias("ingested_at"),
    ).select(["cik", *out.keys(), "source", "snapshot_id", "ingested_at"]) if n else pl.DataFrame()
