"""Forecast accuracy for any period and condition, computed on demand from hourly data."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date

import duckdb
import numpy as np

from texas_grid.model import BASELINES, CUTOFF_HOUR
from texas_grid.stats import (
    DieboldMariano,
    Estimate,
    Floats,
    block_weights,
    diebold_mariano,
    ratio_estimate,
)

SEGMENTS = {
    "all": "'all'",
    "year": "year",
    "month": "month",
    "season": "season",
    "clock_hour": "clock_hour",
    "day_type": "day_type",
    "load_band": "load_band",
    "ramp_band": "ramp_band",
    "temperature_band": "temperature_band",
}


@dataclass(frozen=True)
class Scope:
    """Which hours count. `basis` is explained in 30_baselines.sql."""

    first_day: date
    last_day: date
    basis: str = "comparable"
    include_curtailed: bool = False
    cutoff_hour: int = CUTOFF_HOUR

    @property
    def parameters(self) -> dict[str, object]:
        return {
            "first_day": self.first_day,
            "last_day": self.last_day,
            "basis": self.basis,
            "include_curtailed": self.include_curtailed,
            "cutoff_hour": self.cutoff_hour,
        }


@dataclass(frozen=True)
class Accuracy:
    """Errors are forecast minus actual, so a positive bias means the forecast was too high.

    `skill` is the share of the baseline's absolute error that the forecast removes.
    """

    segment: str | int
    hours: int
    days: int
    mean_demand: float
    mae: Estimate
    wape: Estimate
    mape: float
    bias: Estimate
    baseline_wape: dict[str, float]
    skill: dict[str, Estimate]


# Every forecast is judged on the same hours: those where the actual, the ERCOT forecast and all
# baselines exist.
_COMMON_HOURS = f"""
    SELECT e.*, c.year, c.month, c.season, c.clock_hour, c.day_type, c.load_band, c.ramp_band,
           c.temperature_band
    FROM evaluation_hour AS e JOIN condition_hour AS c USING (utc_end)
    WHERE e.basis = $basis AND e.cutoff_hour = $cutoff_hour
      AND e.operating_day BETWEEN $first_day AND $last_day
      AND (NOT e.curtailed OR $include_curtailed)
      AND e.actual IS NOT NULL AND e.forecast IS NOT NULL
      AND {" AND ".join(f"e.{name} IS NOT NULL" for name in BASELINES)}
"""

_LOSSES = ("forecast", *BASELINES)


def accuracy(
    connection: duckdb.DuckDBPyConnection, scope: Scope, segment: str = "all"
) -> list[Accuracy]:
    """One row per value of `segment`, in order. Empty when no hour qualifies."""
    if segment not in SEGMENTS:
        raise ValueError(f"unknown segment {segment!r}")
    columns = connection.execute(
        f"""
        SELECT {SEGMENTS[segment]} AS segment,
               dense_rank() OVER (ORDER BY operating_day) - 1 AS day,
               count(*) AS hours, sum(actual) AS actual, sum(forecast - actual) AS error,
               sum(abs(forecast - actual) / actual) AS relative,
               {", ".join(f"sum(abs({name} - actual)) AS abs_{name}" for name in _LOSSES)}
        FROM ({_COMMON_HOURS})
        WHERE {SEGMENTS[segment]} IS NOT NULL
        GROUP BY segment, operating_day
        """,
        scope.parameters,
    ).fetchnumpy()
    if len(columns["day"]) == 0:
        return []
    days = int(columns["day"].max()) + 1
    weights = block_weights(days)
    labels = np.asarray(columns["segment"])
    return [
        _summarise(label, columns, labels == label, days, weights) for label in np.unique(labels)
    ]


def _summarise(
    label: object, columns: dict[str, np.ndarray], mask: np.ndarray, days: int, weights: Floats
) -> Accuracy:
    def daily(name: str) -> Floats:
        """Sums on the full run of days, with zero where the segment has no hours."""
        values = np.zeros(days)
        values[columns["day"][mask]] = columns[name][mask]
        return values

    hours, actual, own = daily("hours"), daily("actual"), daily("abs_forecast")
    mae = ratio_estimate(own, hours, weights)
    wape = ratio_estimate(own, actual, weights)
    bias = ratio_estimate(daily("error"), hours, weights)
    assert mae and wape and bias, "a segment has at least one hour"
    skill = {}
    baseline_wape = {}
    for name in BASELINES:
        reference = daily(f"abs_{name}")
        baseline_wape[name] = float(reference.sum() / actual.sum())
        score = ratio_estimate(own, reference, weights, complement=True)
        if score is not None:
            skill[name] = score
    return Accuracy(
        segment=int(label) if isinstance(label, np.integer) else str(label),
        hours=int(hours.sum()),
        days=int((hours > 0).sum()),
        mean_demand=float(actual.sum() / hours.sum()),
        mae=mae,
        wape=wape,
        mape=float(columns["relative"][mask].sum() / hours.sum()),
        bias=bias,
        baseline_wape=baseline_wape,
        skill=skill,
    )


def compare_with_baseline(
    connection: duckdb.DuckDBPyConnection, scope: Scope, baseline: str
) -> DieboldMariano | None:
    """Diebold-Mariano test on daily mean absolute error."""
    if baseline not in BASELINES:
        raise ValueError(f"unknown baseline {baseline!r}")
    losses = connection.execute(
        f"""
        SELECT avg(abs(forecast - actual)) AS own, avg(abs({baseline} - actual)) AS reference
        FROM ({_COMMON_HOURS}) GROUP BY operating_day ORDER BY operating_day
        """,
        scope.parameters,
    ).fetchnumpy()
    return diebold_mariano(np.asarray(losses["own"]), np.asarray(losses["reference"]))


@dataclass(frozen=True)
class PeakAccuracy:
    """How well the forecast had each day's peak: its height and its hour."""

    year: int
    days: int
    mae: float
    bias: float
    same_hour: float
    within_one_hour: float


def peak_accuracy(connection: duckdb.DuckDBPyConnection, scope: Scope) -> list[PeakAccuracy]:
    rows = connection.execute(
        """
        WITH daily AS (
            SELECT operating_day, max(actual) AS actual, max(forecast) AS forecast,
                   arg_max(clock_hour, actual ORDER BY utc_end) AS actual_hour,
                   arg_max(clock_hour, forecast ORDER BY utc_end) AS forecast_hour
            FROM evaluation_hour JOIN (SELECT utc_end, clock_hour FROM hour_fact) USING (utc_end)
            WHERE basis = $basis AND cutoff_hour = $cutoff_hour
              AND operating_day BETWEEN $first_day AND $last_day
              AND (NOT curtailed OR $include_curtailed)
            GROUP BY operating_day
            HAVING count(actual) >= 23 AND count(forecast) >= 23
        )
        SELECT year(operating_day), count(*), avg(abs(forecast - actual)), avg(forecast - actual),
               avg((forecast_hour = actual_hour)::INTEGER),
               avg((abs(forecast_hour - actual_hour) <= 1)::INTEGER)
        FROM daily GROUP BY ALL ORDER BY 1
        """,
        scope.parameters,
    ).fetchall()
    return [PeakAccuracy(*row) for row in rows]


@dataclass(frozen=True)
class WorstDay:
    operating_day: date
    mae: float
    bias: float
    explanations: Sequence[str]
    """Events, weather and data problems on that day, as candidates."""
    temperature_known: bool


def worst_days(
    connection: duckdb.DuckDBPyConnection, scope: Scope, limit: int = 15
) -> list[WorstDay]:
    rows = connection.execute(
        f"""
        WITH daily AS (
            SELECT operating_day, avg(abs(forecast - actual)) AS mae,
                   avg(forecast - actual) AS bias
            FROM ({_COMMON_HOURS}) GROUP BY operating_day
        ),
        reasons AS (
            SELECT d.operating_day, k.name AS reason FROM daily AS d
            JOIN hour_fact AS h USING (operating_day)
            JOIN known_event AS k ON h.utc_end > k.utc_start AND h.utc_end <= k.utc_end
            UNION
            SELECT operating_day, holiday FROM day_fact WHERE holiday IS NOT NULL
            UNION
            SELECT d.operating_day,
                   format('{{:.0f}} °C {{}} than usual', abs(departure),
                          CASE WHEN departure > 0 THEN 'warmer' ELSE 'colder' END)
            FROM daily AS d JOIN weather_day AS w ON w.day = d.operating_day
            WHERE abs(departure) >= 5
            UNION
            SELECT operating_day, 'Clock change' FROM day_fact WHERE hours <> 24
            UNION
            -- The comparable series already corrects for the break in the reported total.
            SELECT d.operating_day, 'Data: ' || lower(q.title[1]) || q.title[2:] FROM daily AS d
            JOIN hour_fact AS h USING (operating_day)
            JOIN quality_finding AS q ON h.utc_end BETWEEN q.first_hour AND q.last_hour
            WHERE q.series IN ('demand', 'forecast') AND q.severity <> 'info'
              AND (q.check_id <> 'series_break' OR $basis = 'reported')
        )
        SELECT d.operating_day, d.mae, d.bias,
               coalesce(list_sort(list(r.reason) FILTER (r.reason IS NOT NULL)), []),
               d.operating_day IN (SELECT day FROM weather_day)
        FROM daily AS d LEFT JOIN reasons AS r USING (operating_day)
        GROUP BY ALL ORDER BY d.mae DESC LIMIT {int(limit)}
        """,
        scope.parameters,
    ).fetchall()
    return [WorstDay(*row) for row in rows]
