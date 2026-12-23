"""How demand itself has changed, with the weather held constant.

A hot summer raises demand without any growth. For each year a regression relates daily demand to
heating and cooling degrees, the previous day's degrees, and the kind of day. Each year's fitted
curve is then applied to the same reference weather, all days since 2016, so years differ only in
how the state uses electricity. Residuals show days that temperature does not explain.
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
OUTCOMES = ("demand_mean", "demand_low", "demand_peak")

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


def build(connection: duckdb.DuckDBPyConnection) -> tuple[int, int]:
    """Returns the number of years fitted and of days that temperature does not explain."""
    columns = connection.execute(
        """
        SELECT operating_day, year, day_type, demand_mean, demand_low, demand_peak, tmean,
               lag(tmean) OVER days AS tmean_before,
               (dayofyear(operating_day) - 0.5) / 366 AS year_position
        FROM day_fact
        WHERE demand_hours = hours AND NOT curtailed AND tmean IS NOT NULL
        WINDOW days AS (ORDER BY operating_day)
        QUALIFY tmean_before IS NOT NULL
        ORDER BY operating_day
        """
    ).fetchnumpy()
    columns = {name: np.asarray(values) for name, values in columns.items()}
    features = _features(columns) if len(columns["year"]) else np.empty((0, 11))
    years = [
        int(year)
        for year, days in zip(*np.unique(columns["year"], return_counts=True), strict=True)
        if days >= MINIMUM_DAYS
    ]
    reference = features[columns["year"] >= REFERENCE_FROM].mean(axis=0) if years else None
    if reference is not None:
        reference[-1] = 0  # mid-year level in every year

    trend_rows = []
    day_rows: list[tuple[object, float]] = []
    for year in years:
        mask = columns["year"] == year
        own = features[mask]
        draws = block_weights(len(own), replicates=REPLICATES)
        for outcome in OUTCOMES:
            actual = columns[outcome][mask].astype(np.float64)
            coefficients, weights = fit_robust(own, actual)
            resampled = np.array([_solve(own, actual, weights * draw) for draw in draws])
            levels = resampled @ reference
            low, high = np.quantile(levels, [0.025, 0.975])
            residuals = actual - own @ coefficients
            explained = 1 - residuals.var() / actual.var()
            trend_rows.append(
                (
                    year,
                    outcome,
                    len(own),
                    float(actual.mean()),
                    float(coefficients @ reference),
                    float(low),
                    float(high),
                    _slope(coefficients, 1, 2, SLOPE_AT_C),
                    _slope(coefficients, 3, 4, SLOPE_AT_C),
                    float(coefficients[0]),
                    float(explained),
                )
            )
            if outcome == "demand_mean":
                day_rows.extend(
                    zip(columns["operating_day"][mask], (own @ coefficients).tolist(), strict=True)
                )
    with transaction(connection):
        _store(connection, trend_rows, day_rows)
        run_sql(connection, "60_trends.sql", score=UNEXPLAINED_SCORE, cutoff_hour=CUTOFF_HOUR)
    return len(years), single_row(connection, "SELECT count(*) FROM unexplained_day")[0]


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
            year INTEGER, outcome VARCHAR, days INTEGER, observed_mw DOUBLE,
            normal_mw DOUBLE, normal_low DOUBLE, normal_high DOUBLE,
            cooling_mw_per_c DOUBLE, heating_mw_per_c DOUBLE, base_mw DOUBLE, explained DOUBLE
        )
        """
    )
    if trend_rows:
        connection.executemany(f"INSERT INTO trend_year VALUES ({', '.join('?' * 11)})", trend_rows)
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
