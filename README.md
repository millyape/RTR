# RTR

Quantamental equity research platform (greenfield build of the "AXON" specification, renamed RTR).
**Research mode only.** There is no code path that sends broker orders; `ExecutionMode.LIVE` raises.

## Status (2026-12-07)

| Area | State |
|---|---|
| Mandate + risk limits (EUR 10k, 15% / 30% / 10% cash, no leverage/shorts/derivatives/crypto) | implemented, tested |
| HTTP layer: throttling, cache, ETag, retries, raw snapshots, request log | implemented, tested (mock network) |
| DuckDB warehouse: append-only, provenance on every row, NULL-safe dedupe | implemented, tested |
| SEC EDGAR tickers / submissions / XBRL companyfacts | implemented, tested on fixtures, **not yet run live** |
| FRED (no-key CSV), ECB FX | implemented, tested on fixtures, **not yet run live** |
| Prices: Stooq (terms unverified), Alpha Vantage (own free key, 25 req/day) | implemented, **not yet run live** |
| Universe: US listings on NYSE/Nasdaq/CBOE from SEC ticker file | implemented; **non-US markets not covered** |
| Point-in-time annual statement normalization (restatement-aware) | implemented, tested |
| Fundamental metrics (growth, margins, FCF, ROIC, ROE, dilution, SBC, incremental ROIC ...) | implemented, hand-checked |
| Forensics: Piotroski F, Beneish M, Altman Z'', Sloan accruals + rule flags, applicability gates | implemented, tested |
| Valuation: FCFF DCF, 3 scenarios, sensitivity grid, correlated Monte Carlo, reverse DCF (implied growth & margin), residual income for financials | implemented, tested incl. closed-form checks |
| Company report (Markdown, timestamped, inputs hash; unresearched sections marked NOT RESEARCHED) | implemented |
| Read-only local API (FastAPI) + CLI | implemented |
| Capital Fluere | no API exists; browser-capture *ingestion* module built; **no capture run yet** |
| ING Germany | FinTS read-only (holdings/transactions) exists; **no trading API** found -> order proposals only |
| Paper portfolio (EUR 10k simulated, next-day-close fills, ING fees, risk veto, kill switch, idempotency, reconciliation, benchmark stats) | implemented, tested on fixtures |
| Phases 3-7 remaining (news, macro regimes, knowledge graph, alpha models, backtesting, paper portfolio, terminal UI, background workers) | **not started** |

## Run (macOS, Apple Silicon)

```bash
cd ~/RTR
uv venv -p 3.12 && source .venv/bin/activate
uv pip install -e '.[dev]'
pytest -q                                   # offline unit + integration tests
export RTR_SEC_USER_AGENT="RTR research your-email@example.com"   # SEC fair-access requirement
pytest -m network -q                        # live checks against SEC / FRED / ECB
rtr sync-universe && rtr sync-macro
rtr sync-company AAPL MSFT && rtr sync-prices AAPL MSFT
rtr analyze AAPL MSFT                       # reports in ~/.rtr/reports/
rtr status
```

Data lives in `~/.rtr` (override with `RTR_HOME`). Secrets come only from environment variables.

## Layout

```
src/rtr/core         settings, mandate, provenance labels
src/rtr/data         http layer, provider adapters, provider registry (verified facts per source)
src/rtr/warehouse    DuckDB schema + append-only store
src/rtr/universe     supported universe + coverage statement
src/rtr/quality      statement data-quality checks
src/rtr/fundamentals XBRL concept map, point-in-time normalization, metrics
src/rtr/forensics    accounting-quality / distress models
src/rtr/valuation    DCF, scenarios, Monte Carlo, reverse DCF, residual income
src/rtr/research     company analysis pipeline
src/rtr/reports      Markdown research report
src/rtr/portfolio    pre-trade risk veto (paper mode groundwork)
src/rtr/api          read-only FastAPI
```

See `docs/FINDINGS.md` for environment and provider research.
