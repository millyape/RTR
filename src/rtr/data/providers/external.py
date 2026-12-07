"""Findings for providers RTR does NOT (yet) integrate. Checked 2026-12-07 from public pages only.

Nothing here claims a working integration.
"""
from __future__ import annotations

from rtr.data.providers.base import ProviderInfo

CAPITAL_FLUERE = ProviderInfo(
    name="Capital Fluere (Fluere Terminal)",
    kind="web terminal: prices, news, SEC-based fundamentals, DCF / reverse DCF panels, screener, insider, 13F, macro",
    access="browser only (web terminal); no public API or export documentation found",
    license_note=(
        "Public terms (capitalfluere.com/terms.html, s.6) forbid scraping or reselling data; s.9 grants a "
        "personal, non-transferable licence. The user holds a written support e-mail (dated from 12.11.) "
        "permitting AI assistants and automation with Fluere incl. on own server. RTR has not verified that "
        "letter with Fluere; it is treated as a user-supplied permission for personal, non-redistributed use. "
        "On 2026-12-07 the user confirmed in the project thread that browser-based use was cleared with Fluere "
        "and that no API exists."
    ),
    rate_limit="none published",
    coverage="per marketing page: large-cap universe screener, 9+ news wires, macro for 217 countries (unverified)",
    integration="browser-assisted capture in the user's own logged-in session (adapter: rtr.data.providers.fluere_capture); "
                "no capture run yet",
    status="verified_browser_access",
    verified=[
        "capitalfluere.com landing page lists features; no developer/API link (checked 2026-12-07)",
        "terms.html reviewed (checked 2026-12-07)",
        "user confirmed: no Fluere API; browser use cleared with Fluere (project thread, 2026-12-07)",
        "2026-12-07, user's logged-in dashboard read via built-in browser (read only, no clicks): panels seen = "
        "Statements (annual/quarterly income, balance, cash flow; marked 'second source: as originally filed' when "
        "its filings index is busy), Forecast (analyst consensus FY26-FY30: revenue, EPS, EBITDA, EBIT, net income, "
        "OCF, capex, FCF, DPS), Analyst Ratings (count, mean/min/max 1y target, rating distribution, dated rating "
        "changes by firm), Valuations (market cap, P/E, P/S, P/B, EV/EBITDA, PEG, beta, margins, ROE/ROA, 52w range), "
        "Financial Model (DCF; showed 'filings feed is busy'), Notes",
    ],
    limitations=[
        "Consensus estimates and analyst ratings are the main gap Fluere fills; no free primary source exists for them",
        "Fluere statements can come from a 'second source' without restatements: SEC XBRL stays primary",
        "Fluere fundamentals are sourced from SEC filings, so RTR treats SEC as primary and Fluere as cross-check",
        "Credentials are never stored by RTR; any browser session stays the user's own",
    ],
)

ING_GERMANY = ProviderInfo(
    name="ING Germany (Direkt-Depot)",
    kind="broker",
    access="FinTS/HBCI server https://fints.ing.de/fints/ (read: Depotbestand, Umsaetze); no public trading API found",
    license_note="Retail online banking terms; PSD2 APIs cover payment accounts, not securities orders",
    rate_limit="n/a",
    coverage="holdings and transactions read-only via FinTS",
    integration="none (candidate: read-only holdings sync via FinTS, or CSV export import)",
    status="not_integrated",
    verified=["ing.de/hilfe/log-in/fints lists Direkt-Depot holdings and transactions via FinTS (checked 2026-12-07)"],
    limitations=[
        "No documented way to place securities orders automatically: autonomous ING execution is not available",
        "RTR will only produce order proposals for manual entry at ING",
    ],
)

INTERACTIVE_BROKERS = ProviderInfo(
    name="Interactive Brokers (alternative broker, not opened)",
    kind="broker",
    access="official TWS API / IB Gateway, Client Portal Web API; paper-trading accounts exist",
    license_note="Requires an account; RTR will not open one without explicit authorization",
    rate_limit="API pacing limits per IB docs",
    coverage="global equities",
    integration="none",
    status="not_integrated",
    verified=["IB API offered to German clients via IBKR and introducing brokers such as CapTrader (checked 2026-12-07)"],
    limitations=["Market-data subscriptions may cost money: needs authorization before use"],
)
