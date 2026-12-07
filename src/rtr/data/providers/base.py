from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class ProviderInfo:
    """Verified facts about a provider. `verified` lists what was checked and how; nothing is assumed."""
    name: str
    kind: str
    access: str                    # e.g. "public REST, no key"
    license_note: str
    rate_limit: str
    coverage: str
    integration: str               # official API / export / browser / manual / none
    status: str                    # implemented | implemented_unverified_live | not_integrated
    verified: list[str] = field(default_factory=list)
    limitations: list[str] = field(default_factory=list)
