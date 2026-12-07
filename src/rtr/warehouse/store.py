"""Append-only DuckDB warehouse with point-in-time semantics.

Rules:
- Nothing is updated in place. Restatements arrive as new rows with their own `filed` date.
- Every row carries source, snapshot (sha256 of the raw payload), ingested_at and quality.
- Point-in-time reads filter on the date the information became public (`filed` / `available_at`).
"""
from __future__ import annotations

from pathlib import Path

import duckdb

SCHEMA = """
CREATE TABLE IF NOT EXISTS snapshots (
  snapshot_id VARCHAR PRIMARY KEY,   -- sha256 of raw payload
  provider VARCHAR, url VARCHAR, fetched_at TIMESTAMPTZ, path VARCHAR
);
CREATE TABLE IF NOT EXISTS securities (
  security_id VARCHAR, cik BIGINT, ticker VARCHAR, name VARCHAR, exchange VARCHAR,
  country VARCHAR, currency VARCHAR, sic INTEGER, sic_description VARCHAR,
  fiscal_year_end VARCHAR, status VARCHAR, source VARCHAR, snapshot_id VARCHAR,
  as_of DATE, ingested_at TIMESTAMPTZ
);
CREATE TABLE IF NOT EXISTS xbrl_facts (
  cik BIGINT, taxonomy VARCHAR, concept VARCHAR, unit VARCHAR,
  period_start DATE, period_end DATE, value DOUBLE,
  accn VARCHAR, form VARCHAR, fy INTEGER, fp VARCHAR, filed DATE, frame VARCHAR,
  source VARCHAR, snapshot_id VARCHAR, ingested_at TIMESTAMPTZ
);
CREATE TABLE IF NOT EXISTS filings (
  cik BIGINT, accn VARCHAR, form VARCHAR, filing_date DATE, report_date DATE,
  acceptance_ts VARCHAR, primary_doc VARCHAR, source VARCHAR, snapshot_id VARCHAR, ingested_at TIMESTAMPTZ
);
CREATE TABLE IF NOT EXISTS macro_obs (
  provider VARCHAR, series_id VARCHAR, obs_date DATE, value DOUBLE, unit VARCHAR,
  available_at DATE, source VARCHAR, snapshot_id VARCHAR, ingested_at TIMESTAMPTZ
);
CREATE TABLE IF NOT EXISTS prices (
  provider VARCHAR, symbol VARCHAR, px_date DATE, open DOUBLE, high DOUBLE, low DOUBLE,
  close DOUBLE, adj_close DOUBLE, volume DOUBLE, currency VARCHAR,
  source VARCHAR, snapshot_id VARCHAR, ingested_at TIMESTAMPTZ
);
CREATE TABLE IF NOT EXISTS provider_health (
  provider VARCHAR, ts TIMESTAMPTZ, ok BOOLEAN, detail VARCHAR, latency_s DOUBLE
);
CREATE TABLE IF NOT EXISTS request_log (
  host VARCHAR, url VARCHAR, status INTEGER, latency_s DOUBLE, bytes BIGINT, ts TIMESTAMPTZ
);
CREATE TABLE IF NOT EXISTS quality_issues (
  entity VARCHAR, check_name VARCHAR, severity VARCHAR, detail VARCHAR, period_end DATE, ts TIMESTAMPTZ
);
CREATE TABLE IF NOT EXISTS research_runs (
  run_id VARCHAR, kind VARCHAR, subject VARCHAR, started_at TIMESTAMPTZ, finished_at TIMESTAMPTZ,
  status VARCHAR, code_version VARCHAR, inputs_hash VARCHAR, output_path VARCHAR, notes VARCHAR
);
CREATE TABLE IF NOT EXISTS hypotheses (
  hypothesis_id VARCHAR PRIMARY KEY, created_at TIMESTAMPTZ, title VARCHAR, rationale VARCHAR,
  spec_json VARCHAR, status VARCHAR
);
"""


DEDUPE_KEYS = {
    "xbrl_facts": ["cik", "taxonomy", "concept", "unit", "period_start", "period_end", "accn", "value"],
    "filings": ["cik", "accn"],
    "macro_obs": ["provider", "series_id", "obs_date", "value", "available_at"],
    "prices": ["provider", "symbol", "px_date", "close"],
}


class Warehouse:
    def __init__(self, path: str | Path = ":memory:"):
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.con = duckdb.connect(str(path))
        self.con.execute("SET TimeZone='UTC'")
        self.con.execute(SCHEMA)

    def insert_df(self, table: str, df, conflict_ignore: bool = True) -> int:
        """Insert a polars/pandas/arrow frame; rows violating the unique index are skipped."""
        if df is None or len(df) == 0:
            return 0
        before = self.count(table)
        self.con.register("_incoming", df)
        cols = ", ".join(df.columns)
        keys = DEDUPE_KEYS.get(table) if conflict_ignore else None
        if keys:
            # NULL-safe dedupe (unique indexes treat NULLs as distinct, e.g. period_start of instants)
            cond = " AND ".join(f"t.{k} IS NOT DISTINCT FROM i.{k}" for k in keys)
            self.con.execute(
                f"INSERT INTO {table} ({cols}) SELECT DISTINCT ON ({', '.join(keys)}) {cols} FROM _incoming i "
                f"WHERE NOT EXISTS (SELECT 1 FROM {table} t WHERE {cond})")
        else:
            self.con.execute(f"INSERT INTO {table} ({cols}) SELECT {cols} FROM _incoming")
        self.con.unregister("_incoming")
        return self.count(table) - before

    def count(self, table: str) -> int:
        return self.con.execute(f"SELECT count(*) FROM {table}").fetchone()[0]

    def query(self, sql: str, params: list | None = None):
        return self.con.execute(sql, params or []).pl()

    def record_snapshot(self, snapshot_id, provider, url, fetched_at, path):
        self.con.execute(
            "INSERT OR IGNORE INTO snapshots VALUES (?, ?, ?, ?, ?)", [snapshot_id, provider, url, fetched_at, path]
        )

    def log_request(self, rec: dict):
        self.con.execute("INSERT INTO request_log VALUES (?, ?, ?, ?, ?, ?)",
                         [rec["host"], rec["url"], rec["status"], rec["latency_s"], rec["bytes"], rec["ts"]])

    def log_health(self, provider: str, ok: bool, detail: str, latency_s: float | None = None):
        self.con.execute("INSERT INTO provider_health VALUES (?, now(), ?, ?, ?)", [provider, ok, detail, latency_s])

    def log_quality(self, entity, check_name, severity, detail, period_end=None):
        self.con.execute("INSERT INTO quality_issues VALUES (?, ?, ?, ?, ?, now())",
                         [entity, check_name, severity, detail, period_end])

    def close(self):
        self.con.close()
