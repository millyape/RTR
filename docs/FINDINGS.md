# Environment and provider findings (2026-12-07)

## Environment
- Build/test sandbox (cloud): Ubuntu 24.04 x86_64, 4 vCPU, 15 GB RAM, no GPU, Python 3.13. Egress policy blocks
  sec.gov, FRED, ECB, Stooq, Alpha Vantage and capitalfluere.com, so **no live data was fetched here**. PyPI works.
- User's Mac (reported by the desktop app): macOS, arm64 (Apple Silicon), device "macbook-pro". The file sandbox
  attached to it is an aarch64 Linux VM with 4 CPU / 3 GB and **no network**. CPU model and the expected 24 GB RAM
  were not verifiable from that sandbox. Live runs need to happen on the Mac itself.
- Design consequence: single-process, DuckDB + Parquet-friendly, no server infrastructure, no GPU dependency.
  Monte Carlo is vectorised NumPy (10k draws in milliseconds).
- Local LLM inference: not evaluated yet (needs the real Mac; candidates: llama.cpp / MLX). Financial
  calculations are deterministic code and never depend on a language model.

## Dependencies (all OSI-licensed, from PyPI)
duckdb (MIT, pinned <2 because 2.0 changed result semantics), polars (MIT), pyarrow (Apache-2.0), numpy/scipy (BSD),
pydantic (MIT), httpx (BSD), fastapi/uvicorn (MIT/BSD), pytest (MIT).

## Providers
| Provider | Access | Limits / terms | RTR status |
|---|---|---|---|
| SEC EDGAR / XBRL | data.sec.gov JSON, no key | <=10 req/s, descriptive User-Agent with contact required | adapter built, not run live |
| FRED | fredgraph.csv, no key | no published limit for CSV; no vintages (ALFRED needs a free key) | adapter built, not run live |
| ECB Data Portal | SDMX REST, no key | free reuse with attribution | adapter built, not run live |
| Stooq | CSV, no key | automated-use terms not clearly published: UNVERIFIED | adapter built, not run live |
| Alpha Vantage | free key | 25 requests/day free tier | adapter built (user's own key); a connector exists in the Claude session but RTR does not depend on it |
| Capital Fluere | web terminal only | ToS s.6 bans scraping/resale; user holds written permission for AI/automation (dated 12.11.) and confirmed browser use on 2026-12-07; no API | capture-ingestion module built; no capture run |
| ING Germany | FinTS https://fints.ing.de/fints/ | holdings + transactions read-only; no order API documented | not integrated; order proposals only |
| Interactive Brokers | TWS API / Client Portal API, paper accounts | needs an account (not opened) | not integrated |

## Capital Fluere: what the public site claims (unverified inside the terminal)
SEC-sourced statements and ratios, earnings vs estimates, analyst ratings/targets, DCF and reverse-DCF panels,
screener (30+ filters, large caps), news from 9+ wires, macro for 217 countries, insider trades, 13F holdings.
Because its fundamentals come from SEC filings, RTR uses SEC as primary and Fluere as cross-check plus a source
for things RTR lacks for free (analyst estimates/revisions, news). Each item must be verified in a supervised
browser session before it is used.

## 2026-12-07: Capital Fluere analyst consensus captured

- Read-only capture of the Forecast (consensus revenue/EPS/EBITDA by fiscal year, CAGRs) and Analyst
  Ratings (1y target mean/min/max, analyst count, label) panels for MSFT, AAPL, GOOGL, NVDA, MCO, KO,
  CAT, XOM, JNJ, JPM. Stored verbatim in `captures/fluere/2026-12-07.json`; load with
  `rtr ingest-fluere captures/fluere/2026-12-07.json`.
- The per-grade rating split was not captured reliably and is left out rather than guessed.
- Reports now compare four growth views: historical CAGR, RTR model base, consensus CAGR and the
  price-implied growth, plus a DCF value at consensus growth with every other assumption unchanged.
- Fixes in the same change: stock-split adjustment of shares/EPS (NVDA "+867% dilution" flag) and an
  EBIT fallback from pre-tax income + interest (JNJ).
