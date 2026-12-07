"""Provenance metadata that every stored record carries (spec section 10)."""
from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum


class Quality(str, Enum):
    OK = "ok"
    WARN = "warn"
    STALE = "stale"
    UNVERIFIED = "unverified"
    INSUFFICIENT = "insufficient_data"
    ERROR = "error"


class Origin(str, Enum):
    OBSERVED = "observed"      # reported by a primary or authorized source
    DERIVED = "derived"        # deterministic calculation from observed data
    ESTIMATE = "estimate"      # model output / assumption: never a fact


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)
