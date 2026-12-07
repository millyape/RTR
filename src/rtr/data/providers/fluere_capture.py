"""Capital Fluere browser-capture ingestion.

Fluere has no API (confirmed by the user). Capture happens in the user's own logged-in browser
session, driven interactively and only with the user's go-ahead; RTR never sees or stores
credentials. This module only *ingests* what was captured: each observation keeps the page URL,
capture time and the verbatim text excerpt it came from, and is labelled source=capital_fluere so it
is never confused with primary data. Numeric fields are cross-checked against SEC XBRL where an
equivalent exists.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import datetime

from rtr.core.provenance import utcnow
from rtr.warehouse.store import Warehouse

DDL = """
CREATE TABLE IF NOT EXISTS fluere_observations (
  obs_id VARCHAR PRIMARY KEY, ticker VARCHAR, field VARCHAR, value DOUBLE, text_value VARCHAR,
  unit VARCHAR, page_url VARCHAR, page_title VARCHAR, excerpt VARCHAR, captured_at TIMESTAMPTZ,
  ingested_at TIMESTAMPTZ, source VARCHAR, quality VARCHAR
);
"""

_NUM = re.compile(r"^\s*([-+]?)\$?\s*([0-9][0-9,]*\.?[0-9]*)\s*([KMBT%]?)\s*$", re.I)
_MULT = {"": 1, "K": 1e3, "M": 1e6, "B": 1e9, "T": 1e12}


def parse_number(s: str) -> tuple[float | None, str]:
    """Parse '1.2B', '$45.10', '12.5%', '(3.4)' style terminal values. Returns (value, unit)."""
    s = s.strip()
    neg = s.startswith("(") and s.endswith(")")
    if neg:
        s = s[1:-1]
    m = _NUM.match(s.replace("−", "-"))
    if not m:
        return None, ""
    sign, num, suf = m.groups()
    v = float(num.replace(",", ""))
    suf = suf.upper()
    if suf == "%":
        return (-1 if (neg or sign == "-") else 1) * v / 100, "ratio"
    return (-1 if (neg or sign == "-") else 1) * v * _MULT[suf], ""


@dataclass
class Capture:
    ticker: str
    page_url: str
    page_title: str
    captured_at: datetime
    fields: dict[str, str]          # label -> raw displayed text
    excerpts: dict[str, str]        # label -> surrounding verbatim text


def ingest(wh: Warehouse, cap: Capture) -> int:
    if not cap.page_url.startswith("https://capitalfluere.com/") and not cap.page_url.startswith("https://www.capitalfluere.com/"):
        raise ValueError("capture must come from capitalfluere.com")
    wh.con.execute(DDL)
    n = 0
    now = utcnow()
    for label, raw in cap.fields.items():
        val, unit = parse_number(raw)
        oid = hashlib.sha256(json.dumps([cap.ticker, label, raw, cap.page_url, cap.captured_at.isoformat()]).encode()).hexdigest()[:24]
        wh.con.execute("INSERT OR IGNORE INTO fluere_observations VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", [
            oid, cap.ticker.upper(), label, val, raw, unit, cap.page_url, cap.page_title[:200],
            cap.excerpts.get(label, "")[:1000], cap.captured_at, now, "capital_fluere:browser_capture",
            "unverified" if val is None else "captured"])
        n += 1
    return n


def cross_check(fluere_value: float, primary_value: float, tolerance: float = 0.02) -> dict:
    if primary_value == 0:
        return {"agrees": fluere_value == 0, "rel_diff": None}
    d = abs(fluere_value - primary_value) / abs(primary_value)
    return {"agrees": d <= tolerance, "rel_diff": d}
