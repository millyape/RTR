"""Deterministic intrinsic valuation (spec sections 16-17).

All functions are pure: same inputs -> same outputs. Every assumption is passed explicitly and
returned with the result, labelled as an estimate. Monte Carlo uses a fixed seed.
"""
from __future__ import annotations

import math
from dataclasses import asdict, dataclass, replace

import numpy as np
from scipy.optimize import brentq


@dataclass(frozen=True)
class DcfAssumptions:
    revenue0: float            # last fiscal-year revenue (observed)
    growth: float              # annual revenue growth, years 1..5
    fcff_margin: float         # FCFF / revenue in steady state
    wacc: float
    terminal_growth: float
    high_growth_years: int = 5
    fade_years: int = 5        # linear fade from `growth` to `terminal_growth`

    def check(self):
        if self.wacc <= self.terminal_growth + 0.005:
            raise ValueError(f"WACC {self.wacc:.3f} must exceed terminal growth {self.terminal_growth:.3f} by >= 0.5pp")
        if self.revenue0 <= 0:
            raise ValueError("revenue0 must be positive")


@dataclass(frozen=True)
class CapitalStructure:
    net_debt: float            # debt - cash (observed, may be negative)
    shares: float              # shares outstanding (observed)
    minority_and_other: float = 0.0


def growth_path(a: DcfAssumptions) -> list[float]:
    path = [a.growth] * a.high_growth_years
    for i in range(1, a.fade_years + 1):
        path.append(a.growth + (a.terminal_growth - a.growth) * i / (a.fade_years + 1))
    return path


def enterprise_value(a: DcfAssumptions) -> dict:
    a.check()
    rev, pv, flows = a.revenue0, 0.0, []
    path = growth_path(a)
    for t, g in enumerate(path, start=1):
        rev *= 1 + g
        f = rev * a.fcff_margin
        d = (1 + a.wacc) ** t
        pv += f / d
        flows.append({"year": t, "growth": g, "revenue": rev, "fcff": f, "pv": f / d})
    n = len(path)
    tv = rev * (1 + a.terminal_growth) * a.fcff_margin / (a.wacc - a.terminal_growth)
    pv_tv = tv / (1 + a.wacc) ** n
    ev = pv + pv_tv
    return {"ev": ev, "pv_explicit": pv, "pv_terminal": pv_tv, "terminal_share": pv_tv / ev if ev else None,
            "flows": flows}


def equity_per_share(ev: float, cs: CapitalStructure) -> float:
    return (ev - cs.net_debt - cs.minority_and_other) / cs.shares


def value_per_share(a: DcfAssumptions, cs: CapitalStructure) -> float:
    return equity_per_share(enterprise_value(a)["ev"], cs)


# ---------- discount rate ----------

@dataclass(frozen=True)
class DiscountRateInputs:
    risk_free: float           # observed (e.g. FRED DGS10 / 100)
    equity_risk_premium: float = 0.05   # ESTIMATE: long-run US ERP assumption
    beta: float = 1.0          # ESTIMATE unless measured
    pre_tax_cost_of_debt: float | None = None
    tax_rate: float = 0.21
    market_cap: float | None = None
    debt: float = 0.0


def wacc(d: DiscountRateInputs) -> dict:
    ke = d.risk_free + d.beta * d.equity_risk_premium
    kd = d.pre_tax_cost_of_debt
    kd = min(max(kd if kd is not None else d.risk_free + 0.015, d.risk_free), d.risk_free + 0.06)
    if not d.market_cap or d.market_cap <= 0:
        return {"wacc": ke, "cost_of_equity": ke, "cost_of_debt": kd, "weight_debt": 0.0}
    wd = d.debt / (d.debt + d.market_cap) if d.debt > 0 else 0.0
    w = (1 - wd) * ke + wd * kd * (1 - d.tax_rate)
    return {"wacc": w, "cost_of_equity": ke, "cost_of_debt": kd, "weight_debt": wd}


# ---------- scenarios ----------

def scenarios(base: DcfAssumptions, cs: CapitalStructure) -> dict:
    cons = replace(base, growth=max(base.growth - 0.05, -0.05), fcff_margin=base.fcff_margin * 0.8,
                   wacc=base.wacc + 0.01)
    opt = replace(base, growth=base.growth + 0.05, fcff_margin=base.fcff_margin * 1.15,
                  wacc=max(base.wacc - 0.005, base.terminal_growth + 0.02))
    out = {}
    for name, a in (("conservative", cons), ("base", base), ("optimistic", opt)):
        out[name] = {"value_per_share": value_per_share(a, cs), "assumptions": asdict(a)}
    return out


def sensitivity(base: DcfAssumptions, cs: CapitalStructure,
                waccs=(-0.01, -0.005, 0, 0.005, 0.01), growths=(-0.04, -0.02, 0, 0.02, 0.04)) -> dict:
    grid = []
    for dw in waccs:
        row = []
        for dg in growths:
            a = replace(base, wacc=base.wacc + dw, growth=base.growth + dg)
            try:
                row.append(value_per_share(a, cs))
            except ValueError:
                row.append(None)
        grid.append(row)
    return {"wacc": [base.wacc + d for d in waccs], "growth": [base.growth + d for d in growths], "value": grid}


# ---------- Monte Carlo with correlated assumptions ----------

DEFAULT_CORR = np.array([
    # growth, margin, wacc, terminal_g
    [1.0, 0.3, 0.0, 0.2],
    [0.3, 1.0, 0.0, 0.0],
    [0.0, 0.0, 1.0, 0.4],
    [0.2, 0.0, 0.4, 1.0],
])


def monte_carlo(base: DcfAssumptions, cs: CapitalStructure, n: int = 10_000, seed: int = 7,
                sd_growth: float = 0.04, sd_margin_rel: float = 0.20, sd_wacc: float = 0.01,
                sd_tg: float = 0.005, corr: np.ndarray = DEFAULT_CORR) -> dict:
    rng = np.random.default_rng(seed)
    sds = np.array([sd_growth, abs(base.fcff_margin) * sd_margin_rel, sd_wacc, sd_tg])
    cov = corr * np.outer(sds, sds)
    mean = np.array([base.growth, base.fcff_margin, base.wacc, base.terminal_growth])
    draws = rng.multivariate_normal(mean, cov, size=n)
    draws[:, 0] = np.clip(draws[:, 0], -0.20, 0.60)
    draws[:, 3] = np.clip(draws[:, 3], 0.0, 0.04)
    draws[:, 2] = np.maximum(draws[:, 2], draws[:, 3] + 0.01)
    vals = _vectorized_values(base, cs, draws)
    pct = np.percentile(vals, [5, 10, 25, 50, 75, 90, 95])
    return {"n": n, "seed": seed, "percentiles": dict(zip(["p5", "p10", "p25", "p50", "p75", "p90", "p95"], pct.tolist())),
            "mean": float(vals.mean()), "std": float(vals.std()),
            "inputs": {"sd_growth": sd_growth, "sd_margin_rel": sd_margin_rel, "sd_wacc": sd_wacc, "sd_tg": sd_tg,
                       "corr": corr.tolist()},
            "_values": vals}


def _vectorized_values(base: DcfAssumptions, cs: CapitalStructure, draws: np.ndarray) -> np.ndarray:
    g, m, w, tg = draws.T
    H, F = base.high_growth_years, base.fade_years
    rev = np.full(len(g), base.revenue0)
    pv = np.zeros(len(g))
    for t in range(1, H + F + 1):
        gt = g if t <= H else g + (tg - g) * (t - H) / (F + 1)
        rev = rev * (1 + gt)
        pv += rev * m / (1 + w) ** t
    tv = rev * (1 + tg) * m / (w - tg)
    ev = pv + tv / (1 + w) ** (H + F)
    return (ev - cs.net_debt - cs.minority_and_other) / cs.shares


def probability_value_above(mc: dict, price: float) -> float:
    return float((mc["_values"] > price).mean())


# ---------- reverse DCF ----------

def implied_growth(base: DcfAssumptions, cs: CapitalStructure, price: float,
                   lo: float = -0.30, hi: float = 0.80) -> dict:
    """Revenue growth (years 1-5) that equates DCF value to the market price, holding margin/WACC."""
    f = lambda g: value_per_share(replace(base, growth=g), cs) - price  # noqa: E731
    flo, fhi = f(lo), f(hi)
    if flo > 0:
        return {"implied_growth": None, "bound": f"below {lo:.0%}", "note": "price below value even at lowest growth"}
    if fhi < 0:
        return {"implied_growth": None, "bound": f"above {hi:.0%}", "note": "price above value even at highest growth"}
    g = brentq(f, lo, hi, xtol=1e-7)
    return {"implied_growth": g, "bound": None, "note": "holding FCFF margin, WACC and terminal growth at base"}


def implied_margin(base: DcfAssumptions, cs: CapitalStructure, price: float) -> dict:
    """Steady-state FCFF margin that equates value to price, holding growth at base."""
    v1 = value_per_share(replace(base, fcff_margin=1.0), cs)
    v0 = value_per_share(replace(base, fcff_margin=0.0), cs)
    # value is linear in margin
    m = (price - v0) / (v1 - v0) if v1 != v0 else math.nan
    return {"implied_fcff_margin": m}


# ---------- residual income (for financials) ----------

def residual_income_value(book_value_ps: float, roe: float, cost_of_equity: float, payout: float,
                          years: int = 10, fade_to_coe: bool = True) -> dict:
    if cost_of_equity <= 0:
        raise ValueError("cost_of_equity must be positive")
    bv, v = book_value_ps, book_value_ps
    for t in range(1, years + 1):
        r = roe + (cost_of_equity - roe) * t / years if fade_to_coe else roe
        ri = (r - cost_of_equity) * bv
        v += ri / (1 + cost_of_equity) ** t
        bv = bv + r * bv * (1 - payout)
    return {"value_per_share": v, "model": "residual income, ROE fading linearly to cost of equity"}
