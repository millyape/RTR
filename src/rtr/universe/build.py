"""Initial research universe (spec section 12).

Phase One universe = US-listed common equities known to the SEC ticker file on NYSE / Nasdaq / CBOE,
because that is the only listing set for which RTR has a free, primary, machine-readable
fundamentals source (XBRL). Non-US markets are NOT covered yet and are reported as such.
"""
from __future__ import annotations

import polars as pl

SUPPORTED_EXCHANGES = {"NYSE", "Nasdaq", "CBOE"}

COVERAGE = {
    "US": "supported: SEC XBRL fundamentals + EOD prices (price source unverified)",
    "DE": "not supported yet: no free primary XBRL feed integrated (ESEF filings via filings.xbrl.org under evaluation)",
    "UK": "not supported yet", "FR": "not supported yet", "CH": "not supported yet",
    "Scandinavia": "not supported yet", "JP": "not supported yet (EDINET API candidate)",
    "KR": "not supported yet (DART OpenAPI candidate, needs free key)", "TW": "not supported yet",
    "SG": "not supported yet", "CA": "not supported yet (SEDAR+ has no bulk API)", "AU": "not supported yet",
    "foreign private issuers on US exchanges": "partially: 20-F filers with IFRS XBRL use the ifrs-full taxonomy, not yet mapped",
}


def build_universe(securities: pl.DataFrame) -> pl.DataFrame:
    if securities.is_empty():
        return securities
    latest = securities.filter(pl.col("as_of") == securities["as_of"].max())
    u = latest.filter(pl.col("exchange").is_in(list(SUPPORTED_EXCHANGES)))
    # drop obvious non-common lines: warrants, units, rights, preferreds (ticker suffix conventions)
    u = u.filter(~pl.col("ticker").str.contains(r"-(WT|WS|U|UN|R|RT|P[A-Z]?)$|\.(WS|U|R)$"))
    return u.unique(subset=["ticker"], keep="first").sort("ticker")
