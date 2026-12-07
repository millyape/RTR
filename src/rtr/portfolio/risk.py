"""Pre-trade mandate checks with veto authority (spec sections 31, 34). Used by paper mode only."""
from __future__ import annotations

import math
from dataclasses import dataclass

from rtr.core.mandate import DEFAULT_MANDATE, Mandate


@dataclass(frozen=True)
class Position:
    ticker: str
    sector: str
    shares: int
    price: float


def check_portfolio(positions: list[Position], cash: float, mandate: Mandate = DEFAULT_MANDATE) -> list[str]:
    """Return a list of violations; empty list = passes. Any violation is a veto."""
    v = []
    lim = mandate.risk
    for p in positions:
        if p.shares < 0:
            v.append(f"{p.ticker}: short position not allowed")
        if p.shares != int(p.shares):
            v.append(f"{p.ticker}: fractional shares")
        if p.price <= 0 or math.isnan(p.price):
            v.append(f"{p.ticker}: invalid price")
    if cash < 0:
        v.append("negative cash: leverage not allowed")
    invested = sum(p.shares * p.price for p in positions)
    nav = invested + cash
    if nav <= 0:
        return v + ["non-positive NAV"]
    for p in positions:
        w = p.shares * p.price / nav
        if w > lim.max_position_weight + 1e-9:
            v.append(f"{p.ticker}: weight {w:.1%} > {lim.max_position_weight:.0%}")
    sectors: dict[str, float] = {}
    for p in positions:
        sectors[p.sector] = sectors.get(p.sector, 0) + p.shares * p.price / nav
    for s, w in sectors.items():
        if w > lim.max_sector_weight + 1e-9:
            v.append(f"sector {s}: {w:.1%} > {lim.max_sector_weight:.0%}")
    if cash / nav < lim.min_cash_weight - 1e-9:
        v.append(f"cash {cash/nav:.1%} < {lim.min_cash_weight:.0%}")
    n = sum(1 for p in positions if p.shares > 0)
    if n > lim.max_holdings:
        v.append(f"{n} holdings > {lim.max_holdings}")
    return v


def max_shares(price: float, nav: float, mandate: Mandate = DEFAULT_MANDATE) -> int:
    """Largest integer share count that keeps a new position within the single-name cap."""
    if price <= 0:
        return 0
    return int(math.floor(mandate.risk.max_position_weight * nav / price))
