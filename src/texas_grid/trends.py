"""How demand itself has changed, with the weather held constant.

A hot summer raises demand without any growth. For each year a regression relates daily demand to
heating and cooling degrees, the previous day's degrees, and the kind of day. Each year's fitted
curve is then applied to the same reference weather, all days since 2016, so years differ only in
how the state uses electricity. Residuals show days that temperature does not explain.

The reference comes from the weather files alone. They always cover all years, so the result for a
year does not depend on which years of demand have been downloaded.
"""

import duckdb
import numpy as np
import pyarrow as pa

from texas_grid.model import CUTOFF_HOUR, run_sql
from texas_grid.stats import Floats, block_weights
from texas_grid.warehouse import single_row, transaction

COOLING_BASE_C = 18.0
HEATING_BASE_C = 16.0
"""Between the two, demand hardly depends on temperature. Also used for event candidates."""

MINIMUM_DAYS = 330
"""A year needs all its seasons, otherwise winter or summer response is extrapolated."""

REFERENCE_FROM = 2016
REPLICATES = 300
HUBER_LIMIT = 1.5
OUTCOMES = {
    "demand_mean": ("mean", True),
    "demand_low": ("low", True),
    "demand_peak": ("peak", True),
    "mean_without_charging": ("mean", False),
    "low_without_charging": ("low", False),
    "peak_without_charging": ("peak", False),
}
"""Columns of day_fact: which value of the day, and whether battery charging counts as demand."""

SLOPE_AT_C = 12.0
"""Temperature response is reported this far beyond the base: a mean of 30 °C or 4 °C."""

UNEXPLAINED_SCORE = 4.0


def _features(columns: dict[str, np.ndarray]) -> Floats:
    """Design matrix. The last column is the position in the year, for growth within a year."""
    cooling = np.maximum(columns["tmean"] - COOLING_BASE_C, 0)
    heating = np.maximum(HEATING_BASE_C - columns["tmean"], 0)
    cooling_before = np.maximum(columns["tmean_before"] - COOLING_BASE_C, 0)
    heating_before = np.maximum(HEATING_BASE_C - columns["tmean_before"], 0)
    kind = columns["day_type"]
    return np.column_stack(
        [
            np.ones(len(cooling)),
            cooling,
            cooling**2,
            heating,
            heating**2,
            cooling_before,
            heating_before,
            kind == "saturday",
            kind == "sunday",
            kind == "holiday",
            columns["year_position"] - 0.5,
        ]
    ).astype(np.float64)


def _solve(features: Floats, outcome: Floats, weights: Floats) -> Floats:
    scaled = features * weights[:, None]
    return np.linalg.lstsq(scaled.T @ features, scaled.T @ outcome, rcond=None)[0]


def fit_robust(features: Floats, outcome: Floats, iterations: int = 20) -> tuple[Floats, Floats]:
    """Huber regression by reweighting. A storm that cuts demand should not bend the curve.

    Returns the coefficients and the final weights.
    """
    weights = np.ones(len(outcome))
    coefficients = _solve(features, outcome, weights)
    for _ in range(iterations):
        residuals = outcome - features @ coefficients
        spread = 1.4826 * float(np.median(np.abs(residuals - np.median(residuals))))
        if spread == 0:
            break
        weights = np.minimum(1, HUBER_LIMIT * spread / np.maximum(np.abs(residuals), 1e-9))
        updated = _solve(features, outcome, weights)
        converged = np.allclose(updated, coefficients, rtol=1e-6)
        coefficients = updated
        if converged:
            break
    return coefficients, weights


def _columns(
    connection: duckdb.DuckDBPyConnection, query: str, parameters: object = None
) -> dict[str, np.ndarray]:
    """Query result by column, with NaN for a missing number."""
    result = connection.execute(query, parameters).fetchnumpy()
    return {
        name: np.ma.filled(values, np.nan) if np.ma.is_masked(values) else np.asarray(values)
        for name, values in result.items()
    }


def _reference_weather(connection: duckdb.DuckDBPyConnection) -> Floats:
    """Mean features of all days since `REFERENCE_FROM`, at the middle of the year."""
    columns = _columns(
        connection,
        """
        SELECT tmean, lag(tmean) OVER (ORDER BY day) AS tmean_before,
               kind_of_day(day, h.name) AS day_type, 0.5 AS year_position
        FROM weather_day LEFT JOIN holiday AS h USING (day)
        WHERE year(day) >= ? QUALIFY tmean_before IS NOT NULL
        """,
        [REFERENCE_FROM],
    )
    return _features(columns).mean(axis=0)


def model_days(connection: duckdb.DuckDBPyConnection) -> dict[str, np.ndarray]:
    """The days to fit. The day before counts with its temperature even if it is not one of them."""
    return _columns(
        connection,
        f"""
        SELECT d.operating_day, d.year, d.day_type, {", ".join(f"d.{name}" for name in OUTCOMES)},
               d.tmean, before.tmean AS tmean_before,
               (dayofyear(d.operating_day) - 0.5) / 366 AS year_position
        FROM day_fact AS d JOIN weather_day AS before ON before.day = d.operating_day - 1
        WHERE d.demand_hours = d.hours AND NOT d.curtailed AND d.tmean IS NOT NULL
          AND before.tmean IS NOT NULL
        ORDER BY d.operating_day
        """,
    )


def build(connection: duckdb.DuckDBPyConnection) -> tuple[int, int]:
    """Returns the number of years fitted and of days that temperature does not explain."""
    columns = model_days(connection)
    reference = _reference_weather(connection) if len(columns["year"]) else np.empty(0)
    trend_rows: list[tuple[object, ...]] = []
    day_rows: list[tuple[object, float]] = []
    for year in np.unique(columns["year"]):
        for outcome, (measure, charging_counted) in OUTCOMES.items():
            mask = (columns["year"] == year) & ~np.isnan(columns[outcome].astype(np.float64))
            if mask.sum() < MINIMUM_DAYS:
                continue
            own = {name: values[mask] for name, values in columns.items()}
            row, expected = _fit_year(_features(own), own[outcome].astype(np.float64), reference)
            trend_rows.append((int(year), measure, charging_counted, *row))
            if outcome == "demand_mean":
                day_rows.extend(zip(own["operating_day"], expected.tolist(), strict=True))
    with transaction(connection):
        _store(connection, trend_rows, day_rows)
        run_sql(connection, "60_trends.sql", score=UNEXPLAINED_SCORE, cutoff_hour=CUTOFF_HOUR)
    years = len({row[0] for row in trend_rows})
    return years, single_row(connection, "SELECT count(*) FROM unexplained_day")[0]


def _fit_year(
    features: Floats, actual: Floats, reference: Floats
) -> tuple[tuple[object, ...], Floats]:
    """One row of trend_year from `days` on, and the demand the fit expects on each day."""
    coefficients, weights = fit_robust(features, actual)
    draws = block_weights(len(features), replicates=REPLICATES)
    resampled = np.array([_solve(features, actual, weights * draw) for draw in draws])
    low, high = np.quantile(resampled @ reference, [0.025, 0.975])
    expected = features @ coefficients
    row = (
        len(features),
        float(actual.mean()),
        float(coefficients @ reference),
        float(low),
        float(high),
        _slope(coefficients, 1, 2, SLOPE_AT_C),
        _slope(coefficients, 3, 4, SLOPE_AT_C),
        float(coefficients[0]),
        float(1 - (actual - expected).var() / actual.var()),
    )
    return row, expected


def _slope(coefficients: Floats, linear: int, quadratic: int, degrees: float) -> float:
    """MW added by the next degree when it is `degrees` beyond the base temperature."""
    return float(coefficients[linear] + 2 * degrees * coefficients[quadratic])


def _store(
    connection: duckdb.DuckDBPyConnection,
    trend_rows: list[tuple[object, ...]],
    day_rows: list[tuple[object, float]],
) -> None:
    connection.execute(
        """
        CREATE OR REPLACE TABLE trend_year (
            year INTEGER, measure VARCHAR, charging_counted BOOLEAN, days INTEGER,
            observed_mw DOUBLE, normal_mw DOUBLE, normal_low DOUBLE, normal_high DOUBLE,
            cooling_mw_per_c DOUBLE, heating_mw_per_c DOUBLE, base_mw DOUBLE, explained DOUBLE
        )
        """
    )
    if trend_rows:
        connection.executemany(f"INSERT INTO trend_year VALUES ({', '.join('?' * 12)})", trend_rows)
    expected = pa.table(
        {
            "operating_day": pa.array(
                [np.datetime64(day, "D").astype(object) for day, _ in day_rows], pa.date32()
            ),
            "expected_mw": pa.array([value for _, value in day_rows], pa.float64()),
        }
    )
    connection.register("expected", expected)
    connection.execute("CREATE OR REPLACE TABLE day_expected AS SELECT * FROM expected")
    connection.unregister("expected")
