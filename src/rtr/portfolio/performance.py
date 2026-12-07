"""Benchmark-relative performance statistics (spec section 30). Daily NAV series in EUR."""
from __future__ import annotations

import math

import numpy as np

TRADING_DAYS = 252


def stats(nav: list[float], bench: list[float] | None = None, rf_annual: float = 0.0) -> dict:
    nav = np.asarray(nav, dtype=float)
    if len(nav) < 2:
        return {"status": "insufficient_data", "observations": len(nav)}
    r = nav[1:] / nav[:-1] - 1
    n = len(r)
    cum = nav[-1] / nav[0] - 1
    ann = (1 + cum) ** (TRADING_DAYS / n) - 1
    vol = r.std(ddof=1) * math.sqrt(TRADING_DAYS) if n > 1 else None
    rf_d = (1 + rf_annual) ** (1 / TRADING_DAYS) - 1
    ex = r - rf_d
    sharpe = ex.mean() / r.std(ddof=1) * math.sqrt(TRADING_DAYS) if n > 1 and r.std(ddof=1) > 0 else None
    downside = r[r < 0]
    sortino = (ex.mean() / math.sqrt((downside ** 2).mean()) * math.sqrt(TRADING_DAYS)) if len(downside) else None
    peak = np.maximum.accumulate(nav)
    mdd = float((nav / peak - 1).min())
    out = {"status": "ok", "observations": n, "cumulative_return": cum, "annualized_return": ann,
           "volatility": vol, "sharpe": sharpe, "sortino": sortino, "max_drawdown": mdd,
           "note": "annualized figures over short windows are not meaningful" if n < 126 else ""}
    if bench is not None:
        b = np.asarray(bench, dtype=float)
        if len(b) != len(nav):
            raise ValueError("benchmark length mismatch")
        rb = b[1:] / b[:-1] - 1
        active = r - rb
        te = active.std(ddof=1) * math.sqrt(TRADING_DAYS) if n > 1 else None
        beta = float(np.cov(r, rb)[0, 1] / np.var(rb, ddof=1)) if n > 2 and np.var(rb) > 0 else None
        bcum = b[-1] / b[0] - 1
        bann = (1 + bcum) ** (TRADING_DAYS / n) - 1
        alpha = None
        if beta is not None:
            alpha = ((r - rf_d).mean() - beta * (rb - rf_d).mean()) * TRADING_DAYS
        dc = rb < 0
        out.update({
            "benchmark_cumulative": bcum, "benchmark_annualized": bann, "excess_return_annualized": ann - bann,
            "tracking_error": te, "information_ratio": (active.mean() * TRADING_DAYS / te) if te else None,
            "beta": beta, "alpha_annualized": alpha,
            "downside_capture": (r[dc].mean() / rb[dc].mean()) if dc.any() and rb[dc].mean() != 0 else None,
        })
    return out
