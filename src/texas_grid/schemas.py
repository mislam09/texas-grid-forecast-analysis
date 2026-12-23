"""Column layouts of the source files.

EIA has changed the balance file twice. Each layout is named here with the columns it
must contain, so a silent change upstream becomes a recorded finding and not a wrong number.
"""

from dataclasses import dataclass, field
from datetime import date

from texas_grid.sources import Dataset, Partition

UTC_COLUMN = "UTC Time at End of Hour"
LOCAL_COLUMN = "Local Time at End of Hour"
DATE_COLUMN = "Data Date"
HOUR_COLUMN = "Hour Number"
ZONE_COLUMN = "Sub-Region"

_CORE = {
    "forecast": "Demand Forecast (MW)",
    "demand": "Demand (MW)",
    "net_generation": "Net Generation (MW)",
    "interchange": "Total Interchange (MW)",
    "demand_imputed": "Demand (MW) (Imputed)",
}
_FUELS_2018 = {
    "coal": "Coal",
    "gas": "Natural Gas",
    "nuclear": "Nuclear",
    "petroleum": "All Petroleum Products",
    "hydro": "Hydropower and Pumped Storage",
    "solar": "Solar",
    "wind": "Wind",
    "other": "Other Fuel Sources",
    "unknown": "Unknown Fuel Sources",
}
_FUELS_2024 = {
    "coal": "Coal",
    "gas": "Natural Gas",
    "nuclear": "Nuclear",
    "petroleum": "All Petroleum Products",
    "hydro": "Hydropower Excluding Pumped Storage",
    "pumped_storage": "Pumped Storage",
    "solar": "Solar without Integrated Battery Storage",
    "solar_with_battery": "Solar with Integrated Battery Storage",
    "wind": "Wind without Integrated Battery Storage",
    "wind_with_battery": "Wind with Integrated Battery Storage",
    "battery": "Battery Storage",
    "other_storage": "Other Energy Storage",
    "unknown_storage": "Unknown Energy Storage",
    "geothermal": "Geothermal",
    "other": "Other Fuel Sources",
    "unknown": "Unknown Fuel Sources",
}
_KEYS = (UTC_COLUMN, LOCAL_COLUMN, DATE_COLUMN, HOUR_COLUMN, "Balancing Authority")
_CORE_UNUSED = (
    "Region",
    "Sum(Valid DIBAs) (MW)",
    "Net Generation (MW) (Imputed)",
    "Total Interchange (MW) (Imputed)",
    "Demand (MW) (Adjusted)",
    "Net Generation (MW) (Adjusted)",
    "Total Interchange (MW) (Adjusted)",
    "Net Generation (MW) from Unknown Fuel Sources (Imputed)",
    "Net Generation (MW) from Unknown Fuel Sources (Adjusted)",
)


class SchemaDrift(Exception):
    """A file lacks columns that every known layout needs."""


@dataclass(frozen=True)
class Layout:
    """`series` maps our series name to the source column; `unused` lists known extra columns.

    A layout does not apply to files that start after `retired`. Without that limit, a renamed
    fuel column would make a new file fall back to the 2015 layout and lose generation by fuel.
    """

    name: str
    keys: tuple[str, ...]
    series: dict[str, str]
    unused: frozenset[str] = field(default_factory=frozenset)
    retired: date | None = None

    @property
    def required(self) -> set[str]:
        return {*self.keys, *self.series.values()}


_MISSPELLED_2024 = (
    "Net Generation (MW) from Pumped Storage  (Adjusted)",
    "Net Generation (MW) from Solar witho Integrated Battery Storage (Adjusted)",
)
"""Spelled this way in EIA's own header."""


def _with_fuels(name: str, fuels: dict[str, str], unused: tuple[str, ...] = ()) -> Layout:
    series = {f"gen_{fuel}": f"Net Generation (MW) from {label}" for fuel, label in fuels.items()}
    variants = {f"{column} ({kind})" for column in series.values() for kind in _VARIANTS}
    return Layout(name, _KEYS, _CORE | series, frozenset({*_CORE_UNUSED, *variants, *unused}))


_VARIANTS = ("Imputed", "Adjusted")

LAYOUTS: dict[Dataset, tuple[Layout, ...]] = {
    Dataset.BALANCE: (
        Layout("balance-2015", _KEYS, _CORE, frozenset(_CORE_UNUSED), retired=date(2018, 6, 30)),
        _with_fuels("balance-2018", _FUELS_2018),
        _with_fuels("balance-2024", _FUELS_2024, _MISSPELLED_2024),
    ),
    Dataset.SUBREGION: (Layout("subregion-2018", (*_KEYS, ZONE_COLUMN), {"zone": "Demand (MW)"}),),
    Dataset.WEATHER: (
        Layout(
            "ghcn-daily",
            ("STATION", "DATE", "TMAX_ATTRIBUTES", "TMIN_ATTRIBUTES"),
            {"tmax": "TMAX", "tmin": "TMIN"},
        ),
    ),
}


def detect_layout(partition: Partition, header: list[str]) -> tuple[Layout, list[str]]:
    """Return the richest layout the header satisfies and any columns it does not know.

    Raises SchemaDrift when no layout fits.
    """
    present = set(header)
    if len(present) != len(header):
        repeated = sorted({name for name in header if header.count(name) > 1})
        raise SchemaDrift(f"repeated columns: {', '.join(repeated)}")
    candidates = [
        layout
        for layout in LAYOUTS[partition.dataset]
        if layout.retired is None or partition.first_day <= layout.retired
    ]
    fitting = [layout for layout in candidates if layout.required <= present]
    if not fitting:
        closest = min(candidates, key=lambda layout: len(layout.required - present))
        missing = ", ".join(sorted(closest.required - present))
        raise SchemaDrift(f"no known layout fits; closest is {closest.name}, missing: {missing}")
    layout = max(fitting, key=lambda candidate: len(candidate.required))
    unknown = [name for name in header if name not in layout.required | layout.unused]
    return layout, unknown


PLAUSIBLE_RANGE_MW: dict[str, tuple[float, float]] = {
    "forecast": (10_000, 150_000),
    "demand": (10_000, 150_000),
    "demand_imputed": (10_000, 150_000),
    "net_generation": (10_000, 150_000),
    "interchange": (-3_000, 3_000),
    "zone": (1, 60_000),
    "gen": (-20_000, 120_000),
}
"""Physical limits for ERCOT. The record demand in this data is about 91 GW, the lowest hour
about 25 GW, and the DC ties to other grids carry little over 1 GW."""

PLAUSIBLE_RANGE_C = (-40.0, 55.0)


def plausible_range(series: str) -> tuple[float, float]:
    if series.startswith(("tmax", "tmin")):
        return PLAUSIBLE_RANGE_C
    family = series.split("_", maxsplit=1)[0]
    return PLAUSIBLE_RANGE_MW[family if family in ("zone", "gen") else series]
