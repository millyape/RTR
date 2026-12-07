"""Read-only local API (binds to 127.0.0.1). No write or order endpoints exist."""
from __future__ import annotations

from dataclasses import asdict
from datetime import date

from fastapi import FastAPI, HTTPException

from rtr.data.http import ProviderError
from rtr.data.providers.registry import ALL


def create_app(rtr=None) -> FastAPI:
    app = FastAPI(title="RTR", version="0.1.0")
    state = {"rtr": rtr}

    def r():
        if state["rtr"] is None:
            from rtr.app import Rtr
            state["rtr"] = Rtr()
        return state["rtr"]

    @app.get("/health")
    def health():
        return {"ok": True, "mode": "research", "live_trading": "disabled"}

    @app.get("/providers")
    def providers():
        return [asdict(i) for i in ALL]

    @app.get("/status")
    def status():
        return r().status()

    @app.get("/company/{ticker}/analysis")
    def analysis(ticker: str, as_of: date | None = None):
        try:
            res = r().analyze(ticker, as_of, write=False)
        except ProviderError as e:
            raise HTTPException(404, str(e))
        out = {k: v for k, v in res.items() if k not in ("statements", "metrics", "forensics")}
        if "metrics" in res:
            out["metrics"] = res["metrics"].to_dicts()
            out["forensics"] = {**res["forensics"], "scores": [asdict(s) for s in res["forensics"]["scores"]]}
        return out

    return app
