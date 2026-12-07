"""Binding investment mandate (spec section 2 and 34) as validated, immutable configuration.

The limits are *proposed research parameters*. Live execution is hard-disabled in code: there is
no broker adapter capable of sending orders, and ExecutionMode.LIVE cannot be activated.
"""
from __future__ import annotations

from enum import Enum

from pydantic import BaseModel, ConfigDict, Field, model_validator


class ExecutionMode(str, Enum):
    RESEARCH = "research"
    PAPER = "paper"
    LIVE = "live"


class LiveTradingDisabled(RuntimeError):
    pass


class RiskLimits(BaseModel):
    model_config = ConfigDict(frozen=True)

    min_holdings: int = 5
    max_holdings: int = 8
    max_position_weight: float = Field(0.15, gt=0, le=1)
    max_sector_weight: float = Field(0.30, gt=0, le=1)
    min_cash_weight: float = Field(0.10, ge=0, lt=1)
    max_invested_weight: float = Field(0.90, gt=0, le=1)
    leverage_allowed: bool = False
    short_selling_allowed: bool = False
    derivatives_allowed: bool = False
    crypto_allowed: bool = False

    @model_validator(mode="after")
    def _consistent(self) -> "RiskLimits":
        if self.leverage_allowed or self.short_selling_allowed or self.derivatives_allowed or self.crypto_allowed:
            raise ValueError("Mandate forbids leverage, shorts, derivatives and crypto")
        if abs((1 - self.min_cash_weight) - self.max_invested_weight) > 1e-9:
            raise ValueError("max_invested_weight must equal 1 - min_cash_weight")
        if self.min_holdings > self.max_holdings:
            raise ValueError("min_holdings > max_holdings")
        return self


class Mandate(BaseModel):
    model_config = ConfigDict(frozen=True)

    base_currency: str = "EUR"
    initial_capital: float = 10_000.0
    monthly_research_budget: float = 0.0
    horizon_months: tuple[int, int] = (3, 6)
    universe: str = "global listed equities"
    primary_benchmark: str = "SPY total return in EUR"
    target_annual_excess_return: float = 0.05  # research target, NOT a promise
    current_broker: str = "ING Germany"
    risk: RiskLimits = RiskLimits()
    mode: ExecutionMode = ExecutionMode.RESEARCH

    @model_validator(mode="after")
    def _no_live(self) -> "Mandate":
        if self.mode is ExecutionMode.LIVE:
            raise LiveTradingDisabled(
                "Live execution is disabled: no verified broker integration, no user authorization, "
                "no validated paper record. See spec section 38."
            )
        if self.monthly_research_budget != 0.0:
            raise ValueError("Paid services are prohibited without explicit authorization")
        return self


DEFAULT_MANDATE = Mandate()
