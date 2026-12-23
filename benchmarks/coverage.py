"""Measure how often the 95% intervals of the application contain the true value.

    uv run python benchmarks/coverage.py [--data DIR]

Needs a data directory filled by `texas-grid run`. An autoregressive model is fitted to the
forecast's daily error, so that simulated days are related the way real days are, at one week's
distance too. Each simulated period has a known true mean, and gets the same percentile interval
from the same resampled blocks as in the application, also where that refuses to give one.
"""

import argparse
from collections.abc import Iterator
from pathlib import Path

import duckdb
import numpy as np

from texas_grid.config import Paths, default_data_dir
from texas_grid.model import CUTOFF_HOUR
from texas_grid.stats import BLOCK_DAYS, LEVEL, MINIMUM_BLOCKS, Floats, block_weights

ERRORS = {"mean absolute error": "abs(forecast - actual)", "bias": "forecast - actual"}
LAGS = (1, 14, 28)
"""A model with one lag forgets a bad day within a week. Real errors do not, so it is too kind."""

PERIODS = {
    "four weeks": 2 * BLOCK_DAYS,
    "ten weeks": (MINIMUM_BLOCKS - 1) * BLOCK_DAYS + 1,
    "half a year": 182,
    "one year": 365,
    "all years": 4_190,
}
TRIALS = 2_000
WARM_UP = 200
SEED = 930


def daily_errors(connection: duckdb.DuckDBPyConnection, expression: str) -> Floats:
    columns = connection.execute(
        f"""
        SELECT avg({expression}) AS error FROM evaluation_hour
        WHERE basis = 'comparable' AND cutoff_hour = ? AND NOT curtailed
          AND actual IS NOT NULL AND forecast IS NOT NULL
        GROUP BY operating_day ORDER BY operating_day
        """,
        [CUTOFF_HOUR],
    ).fetchnumpy()
    return np.asarray(columns["error"], dtype=np.float64)


def fit(errors: Floats, lags: int) -> tuple[Floats, Floats]:
    """Coefficients by least squares, nearest day first, and the residuals they leave."""
    centred = errors - errors.mean()
    earlier = np.column_stack([centred[lags - lag : -lag] for lag in range(1, lags + 1)])
    coefficients = np.linalg.lstsq(earlier, centred[lags:], rcond=None)[0]
    residuals = centred[lags:] - earlier @ coefficients
    return coefficients, residuals - residuals.mean()


def simulate(coefficients: Floats, residuals: Floats, days: int) -> Floats:
    """One row per trial, with a true mean of zero. Shocks are drawn from the real ones, which have
    a long tail."""
    shocks = np.random.default_rng(SEED).choice(residuals, size=(TRIALS, WARM_UP + days))
    lags = len(coefficients)
    series = np.zeros((TRIALS, lags + WARM_UP + days))
    for day in range(shocks.shape[1]):
        series[:, lags + day] = series[:, day : lags + day] @ coefficients[::-1] + shocks[:, day]
    return series[:, -days:]


def coverage(series: Floats) -> float:
    """Share of the trials whose interval contains the true mean of zero."""
    days = series.shape[1]
    resampled = series @ block_weights(days).T / days
    tail = (1 - LEVEL) / 2
    low, high = np.quantile(resampled, [tail, 1 - tail], axis=1)
    return float(np.mean((low <= 0) & (high >= 0)))


def _rows(connection: duckdb.DuckDBPyConnection) -> Iterator[str]:
    for name, expression in ERRORS.items():
        errors = daily_errors(connection, expression)
        for lags in LAGS:
            series = simulate(*fit(errors, lags), max(PERIODS.values()))
            shares = [f"{coverage(series[:, :days]):.0%}" for days in PERIODS.values()]
            yield f"| {name.capitalize()}, {lags} | {' | '.join(shares)} |"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--data", type=Path, default=default_data_dir())
    arguments = parser.parse_args()
    print(f"| Error, lags in the model | {' | '.join(PERIODS)} |")
    print(f"| --- |{' ---: |' * len(PERIODS)}")
    with duckdb.connect(str(Paths(arguments.data).published), read_only=True) as connection:
        for row in _rows(connection):
            print(row, flush=True)


if __name__ == "__main__":
    main()
