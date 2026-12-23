"""Uncertainty for hourly forecast errors, which are strongly correlated in time.

A bad day is bad for many hours and often followed by another, so treating hours as independent
would give intervals several times too narrow. The unit here is the day, and days are resampled
in blocks.
"""

import math
from dataclasses import dataclass

import numpy as np
from numpy.typing import NDArray

Floats = NDArray[np.float64]

BLOCK_DAYS = 14
"""Two whole weeks. The forecast's daily mean absolute error has an autocorrelation of 0.43 after
one day, 0.13 after seven and 0.04 after fourteen (2015-2026)."""

MINIMUM_BLOCKS = 6
"""Fewest blocks that must hold data for an interval. With one block every replicate is the same
days in another order, so the interval has no width. With two it contains the true value 55% to 61%
of the time and not 95%. Six blocks give 74% to 79% and a year 84% to 87%. This comes from
benchmarks/coverage.py, which simulates errors as related as the real ones."""

REPLICATES = 1_000
SEED = 930
LEVEL = 0.95


@dataclass(frozen=True)
class Estimate:
    """`low` and `high` are None when the data is too short for an interval."""

    value: float
    low: float | None
    high: float | None


def block_weights(
    days: int, block: int = BLOCK_DAYS, replicates: int = REPLICATES, seed: int = SEED
) -> Floats:
    """How often each day is drawn in each replicate of a circular block bootstrap.

    The result has one row per replicate. Multiplying it by a table of daily sums gives resampled
    totals, so one draw serves any number of statistics and segments.
    """
    if days < 1:
        raise ValueError("at least one day is needed")
    block = min(block, days)
    generator = np.random.default_rng(seed)
    starts = generator.integers(0, days, size=(replicates, math.ceil(days / block)))
    drawn = (starts[:, :, None] + np.arange(block)).reshape(replicates, -1)[:, :days] % days
    offsets = np.arange(replicates)[:, None] * days
    counts = np.bincount((drawn + offsets).ravel(), minlength=replicates * days)
    return counts.reshape(replicates, days).astype(np.float64)


def ratio_estimate(
    numerator: Floats, denominator: Floats, weights: Floats, *, complement: bool = False
) -> Estimate | None:
    """sum(numerator) / sum(denominator) with its percentile interval, given daily sums.

    `complement` gives 1 minus the ratio, which turns two error sums into a skill score. Returns
    None when the denominator is zero, as for a segment without data.

    What counts for the interval is how many blocks hold data, not how long the period is: the month
    of January has 31 days in a year of 365.
    """
    total = float(denominator.sum())
    if total == 0:
        return None
    value = float(numerator.sum()) / total
    if len(np.unique(np.flatnonzero(denominator) // BLOCK_DAYS)) < MINIMUM_BLOCKS:
        return Estimate(1 - value if complement else value, None, None)
    drawn = weights @ denominator
    usable = drawn > 0
    ratios = (weights @ numerator)[usable] / drawn[usable]
    tail = (1 - LEVEL) / 2
    low, high = np.quantile(ratios, [tail, 1 - tail])
    if complement:
        return Estimate(1 - value, 1 - float(high), 1 - float(low))
    return Estimate(value, float(low), float(high))


@dataclass(frozen=True)
class DieboldMariano:
    statistic: float
    p_value: float
    days: int
    lags: int


def diebold_mariano(loss: Floats, reference_loss: Floats) -> DieboldMariano | None:
    """Test whether two forecasts have equal expected daily loss.

    Uses a Bartlett-weighted long-run variance with days^(1/3) lags and the one-step small-sample
    factor of Harvey, Leybourne and Newbold. A negative statistic favours the first forecast.
    Returns None if the difference does not vary, because the statistic is then undefined, and for
    periods too short for an interval, where the test rejects far more often than it should.
    """
    difference = loss - reference_loss
    days = len(difference)
    if days <= (MINIMUM_BLOCKS - 1) * BLOCK_DAYS:
        return None
    lags = max(1, int(days ** (1 / 3)))
    centred = difference - difference.mean()
    variance = float(centred @ centred) / days
    for lag in range(1, lags + 1):
        variance += 2 * (1 - lag / (lags + 1)) * float(centred[lag:] @ centred[:-lag]) / days
    if variance <= 0:
        return None
    correction = math.sqrt((days - 1) / days)
    statistic = float(difference.mean()) / math.sqrt(variance / days) * correction
    p_value = math.erfc(abs(statistic) / math.sqrt(2))
    return DieboldMariano(statistic, p_value, days, lags)
