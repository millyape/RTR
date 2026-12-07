"""rtr command line. Research mode only: there is no order-sending command."""
from __future__ import annotations

import argparse
import json
import sys
from datetime import date

from rtr.data.providers.registry import ALL


def main(argv=None):
    ap = argparse.ArgumentParser(prog="rtr")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status")
    sub.add_parser("providers")
    sub.add_parser("sync-universe")
    sub.add_parser("sync-macro")
    p = sub.add_parser("sync-company"); p.add_argument("tickers", nargs="+")
    p = sub.add_parser("sync-prices"); p.add_argument("tickers", nargs="+"); p.add_argument("--provider", default="tiingo", choices=["tiingo", "stooq", "alphavantage"])
    p = sub.add_parser("analyze"); p.add_argument("tickers", nargs="+"); p.add_argument("--as-of")
    p = sub.add_parser("dashboard"); p.add_argument("tickers", nargs="*"); p.add_argument("--no-open", action="store_true")
    p = sub.add_parser("ingest-fluere"); p.add_argument("files", nargs="+")
    p = sub.add_parser("universe"); p.add_argument("--limit", type=int, default=20)
    p = sub.add_parser("paper-open"); p.add_argument("--start", required=True)
    p = sub.add_parser("paper-order"); p.add_argument("side", choices=["buy", "sell"]); p.add_argument("ticker")
    p.add_argument("qty", type=int); p.add_argument("--sector", required=True); p.add_argument("--reason", required=True)
    p.add_argument("--date")
    sub.add_parser("paper-process")
    p = sub.add_parser("paper-status"); p.add_argument("--start")
    p = sub.add_parser("paper-kill"); p.add_argument("state", choices=["on", "off"]); p.add_argument("--reason", required=True)
    a = ap.parse_args(argv)

    if a.cmd == "providers":
        for i in ALL:
            print(f"- {i.name} [{i.status}] {i.integration}: {i.access}")
        return 0
    from rtr.app import Rtr
    r = Rtr()
    if a.cmd == "status":
        print(json.dumps(r.status(), indent=2, default=str))
    elif a.cmd == "sync-universe":
        print(f"securities rows: {r.sync_universe()}")
    elif a.cmd == "universe":
        from rtr.universe.build import build_universe
        u = build_universe(r.wh.query("SELECT * FROM securities"))
        print(f"{len(u)} securities in supported universe (US listings only)")
        print(u.head(a.limit).select(["ticker", "name", "exchange", "cik"]))
    elif a.cmd == "sync-macro":
        print(json.dumps(r.sync_macro(), indent=2))
    elif a.cmd == "sync-company":
        for t in a.tickers:
            print(json.dumps(r.sync_company(t), default=str))
    elif a.cmd == "sync-prices":
        for t in ["SPY", *a.tickers]:
            print(t, r.sync_prices(t, a.provider))
    elif a.cmd == "dashboard":
        out = r.dashboard(a.tickers or None)
        print("dashboard:", out)
        if not a.no_open:
            import webbrowser
            webbrowser.open(out.resolve().as_uri())
    elif a.cmd == "ingest-fluere":
        for f in a.files:
            print(f, "observations:", r.ingest_fluere(f))
    elif a.cmd == "analyze":
        as_of = date.fromisoformat(a.as_of) if a.as_of else None
        for t in a.tickers:
            res = r.analyze(t, as_of)
            print(f"{t}: {res['status']} dq={res['data_quality']['status']} report={res['report_path']}")
    elif a.cmd.startswith("paper-"):
        from rtr.portfolio.paper import PaperPortfolio
        pp = PaperPortfolio(r.wh)
        today = date.today()
        if a.cmd == "paper-open":
            pp.open(date.fromisoformat(a.start)); print("paper account open (simulated EUR 10,000)")
        elif a.cmd == "paper-order":
            d = date.fromisoformat(a.date) if a.date else today
            print("order", pp.submit(d, a.ticker.upper(), a.side, a.qty, a.sector, a.reason))
        elif a.cmd == "paper-process":
            for x in pp.process(today):
                print(x)
        elif a.cmd == "paper-kill":
            pp.set_kill_switch(a.state == "on", a.reason); print("kill switch", a.state)
        elif a.cmd == "paper-status":
            print("cash EUR", round(pp.cash(), 2))
            for k, v in pp.holdings().items():
                print(k, v)
            if a.start:
                print(json.dumps(pp.performance(date.fromisoformat(a.start), today), indent=2, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
