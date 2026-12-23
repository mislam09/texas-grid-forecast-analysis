"""The catalogue of remote files, one partition per file."""

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date
from enum import StrEnum

from texas_grid.config import FIRST_OPERATING_DAY

EIA_BASE = "https://www.eia.gov/electricity/gridmonitor/sixMonthFiles"
NOAA_BASE = "https://www.ncei.noaa.gov/data/global-historical-climatology-network-daily/access"

SUBREGION_START = date(2018, 7, 1)


class Dataset(StrEnum):
    BALANCE = "balance"
    SUBREGION = "subregion"
    WEATHER = "weather"


ZONE_SHARE_2020 = {
    "COAS": 0.2815,
    "EAST": 0.0375,
    "FWES": 0.0849,
    "NCEN": 0.3033,
    "NRTH": 0.0217,
    "SCEN": 0.1592,
    "SOUT": 0.0802,
    "WEST": 0.0317,
}
"""Share of ERCOT's energy by weather zone in 2020, the first full year of demand by zone (EIA-930).
One year for all, so that growth in one part of the state does not look like a change in the
weather. Fixed here, so that the temperature does not depend on which files were downloaded."""


@dataclass(frozen=True)
class Station:
    """A NOAA station and the ERCOT weather zones whose demand it stands for."""

    id: str
    city: str
    zones: tuple[str, ...]

    @property
    def weight(self) -> float:
        return sum(ZONE_SHARE_2020[zone] for zone in self.zones)


STATIONS = (
    Station("USW00003927", "Dallas-Fort Worth", ("NCEN", "NRTH", "EAST")),
    Station("USW00012960", "Houston", ("COAS",)),
    Station("USW00012921", "San Antonio", ("SCEN",)),
    Station("USW00012924", "Corpus Christi", ("SOUT",)),
    Station("USW00023023", "Midland", ("FWES", "WEST")),
)


@dataclass(frozen=True)
class Partition:
    """One remote file. `first_day` and `last_day` are inclusive local operating days."""

    dataset: Dataset
    name: str
    url: str
    first_day: date
    last_day: date

    @property
    def key(self) -> str:
        return f"{self.dataset}/{self.name}"


def half_year_bounds(year: int, half: int) -> tuple[date, date]:
    if half == 1:
        return date(year, 1, 1), date(year, 6, 30)
    return date(year, 7, 1), date(year, 12, 31)


def _half_years(since: date, today: date) -> Iterator[tuple[int, int]]:
    for year in range(since.year, today.year + 1):
        for half in (1, 2):
            first, last = half_year_bounds(year, half)
            if last >= since and first <= today:
                yield year, half


def catalogue(
    today: date,
    since: date = FIRST_OPERATING_DAY,
    eia_base: str = EIA_BASE,
    noaa_base: str = NOAA_BASE,
) -> list[Partition]:
    """Every file that should exist on `today`, oldest first."""
    since = max(since, FIRST_OPERATING_DAY)
    partitions = []
    for dataset, earliest in (
        (Dataset.BALANCE, FIRST_OPERATING_DAY),
        (Dataset.SUBREGION, SUBREGION_START),
    ):
        for year, half in _half_years(max(since, earliest), today):
            months = "Jan_Jun" if half == 1 else "Jul_Dec"
            first, last = half_year_bounds(year, half)
            url = f"{eia_base}/EIA930_{dataset.upper()}_{year}_{months}.csv"
            partitions.append(Partition(dataset, f"{year}H{half}", url, first, last))
    for station in STATIONS:
        partitions.append(
            Partition(
                Dataset.WEATHER,
                station.id,
                f"{noaa_base}/{station.id}.csv",
                FIRST_OPERATING_DAY,
                date(today.year, 12, 31),
            )
        )
    return partitions
