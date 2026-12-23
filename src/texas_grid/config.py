"""Fixed facts about the grid and where files live."""

import os
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from zoneinfo import ZoneInfo

BALANCING_AUTHORITY = "ERCO"
TIMEZONE = "America/Chicago"
CHICAGO = ZoneInfo(TIMEZONE)

FIRST_OPERATING_DAY = date(2015, 7, 1)
"""EIA-930 collection began on this day."""


@dataclass(frozen=True)
class Paths:
    """Locations inside one data directory."""

    root: Path

    @property
    def snapshots(self) -> Path:
        return self.root / "snapshots"

    @property
    def manifest(self) -> Path:
        return self.root / "manifest.json"

    @property
    def warehouse(self) -> Path:
        """Private to the pipeline: the only database it writes in place."""
        return self.root / "warehouse.duckdb"

    @property
    def published(self) -> Path:
        """Read by the application. Replaced whole, never modified."""
        return self.root / "published.duckdb"

    @property
    def lock(self) -> Path:
        return self.root / "pipeline.lock"


def default_data_dir() -> Path:
    return Path(os.environ.get("TEXAS_GRID_DATA", "data"))
