"""Runtime settings. Everything is local; secrets only come from the environment."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True)
class Settings:
    home: Path
    sec_user_agent: str | None
    alphavantage_key: str | None = field(repr=False, default=None)
    tiingo_key: str | None = field(repr=False, default=None)
    offline: bool = False

    @property
    def db_path(self) -> Path:
        return self.home / "warehouse" / "rtr.duckdb"

    @property
    def raw_dir(self) -> Path:
        return self.home / "raw"

    @property
    def cache_dir(self) -> Path:
        return self.home / "cache"

    @property
    def reports_dir(self) -> Path:
        return self.home / "reports"

    def ensure_dirs(self) -> None:
        for p in (self.db_path.parent, self.raw_dir, self.cache_dir, self.reports_dir):
            p.mkdir(parents=True, exist_ok=True)


def load_settings(home: str | Path | None = None) -> Settings:
    root = Path(home or os.environ.get("RTR_HOME", Path.home() / ".rtr")).expanduser()
    return Settings(
        home=root,
        # SEC fair-access policy requires a descriptive User-Agent with contact info.
        # It is never hard-coded: the user sets it once, e.g. "RTR research you@example.com".
        sec_user_agent=os.environ.get("RTR_SEC_USER_AGENT"),
        alphavantage_key=os.environ.get("RTR_ALPHAVANTAGE_KEY"),
        tiingo_key=os.environ.get("RTR_TIINGO_KEY"),
        offline=os.environ.get("RTR_OFFLINE", "0") == "1",
    )
