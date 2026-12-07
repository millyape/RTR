"""Broker cost model for paper trading.

ING Direkt-Depot, from ing.de/wertpapiere/direkt-depot/konditionen (checked 2026-12-07):
  order fee 4.90 EUR + 0.25 % of order value, max 69.90 EUR;
  venue fee: direct trade (Direkthandel) 0, Xetra/Frankfurt 2.90, US/Canada venues 14.90 EUR.
Not published on that page and therefore ESTIMATES: FX conversion spread, bid-ask / market impact.
"""
from __future__ import annotations

from dataclasses import dataclass

VENUE_FEES_EUR = {"DE_direct": 0.0, "DE_xetra": 2.90, "US": 14.90}


@dataclass(frozen=True)
class IngCostModel:
    base_fee: float = 4.90
    pct_fee: float = 0.0025
    max_fee: float = 69.90
    venue: str = "DE_direct"
    fx_spread: float = 0.0010        # ESTIMATE: EUR<->USD conversion margin, not published by ING
    half_spread: float = 0.0005      # ESTIMATE: half bid-ask spread for liquid US large caps

    def commission(self, value_eur: float) -> float:
        return min(self.base_fee + self.pct_fee * abs(value_eur), self.max_fee) + VENUE_FEES_EUR[self.venue]

    def execution_price(self, ref_price: float, side: str) -> float:
        """Reference price adjusted for half-spread + FX margin against the trader."""
        adj = self.half_spread + self.fx_spread
        return ref_price * (1 + adj) if side == "buy" else ref_price * (1 - adj)

    def round_trip_cost_pct(self, value_eur: float) -> float:
        return 2 * (self.commission(value_eur) / value_eur + self.half_spread + self.fx_spread)
