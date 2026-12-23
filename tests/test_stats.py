import numpy as np
import pytest

from texas_grid.stats import block_weights, diebold_mariano, ratio_estimate


def autocorrelated(days: int, persistence: float, seed: int) -> np.ndarray:
    generator = np.random.default_rng(seed)
    noise = generator.normal(size=days)
    series = np.empty(days)
    series[0] = noise[0] / np.sqrt(1 - persistence**2)
    for day in range(1, days):
        series[day] = persistence * series[day - 1] + noise[day]
    return series


def test_each_replicate_draws_as_many_days_as_there_are():
    assert (block_weights(days=100, block=14, replicates=50).sum(axis=1) == 100).all()


def test_days_are_drawn_in_whole_blocks_and_every_day_equally_often():
    weights = block_weights(days=28, block=14, replicates=20_000)
    # Two blocks of 14 on a circle of 28 days: a day is drawn 0, 1 or 2 times, and the count
    # changes only where a block starts or ends.
    changes = (weights != np.roll(weights, 1, axis=1)).sum(axis=1)
    assert changes.max() <= 4
    assert weights.mean(axis=0) == pytest.approx(np.ones(28), abs=0.03)


@pytest.mark.parametrize("days", [1, 3, 14, 15, 28, 70, 71, 100])
def test_an_interval_has_width_or_is_left_out(days):
    values = np.random.default_rng(1).gamma(2, 1, days)
    estimate = ratio_estimate(values, np.ones(days), block_weights(days))
    assert estimate.value == pytest.approx(values.mean())
    if days > 70:
        assert estimate.low < estimate.value < estimate.high
        assert estimate.high - estimate.low > 0.1
    else:
        assert (estimate.low, estimate.high) == (None, None)


def test_a_segment_found_in_few_weeks_of_a_long_period_has_no_interval():
    """January is 31 days however long the period around it is. Eleven Januaries are enough."""
    values = np.random.default_rng(1).gamma(2, 1, 365 * 11)
    january = np.arange(len(values)) % 365 < 31
    one_year = ratio_estimate(values[:365] * january[:365], january[:365] * 1.0, block_weights(365))
    assert (one_year.low, one_year.high) == (None, None)
    all_years = ratio_estimate(values * january, january * 1.0, block_weights(len(values)))
    assert all_years.low < all_years.value < all_years.high


def test_interval_covers_the_truth_when_days_are_related():
    """With persistence 0.5 a day-by-day bootstrap covers far less than it claims."""
    trials, days = 300, 730
    covered = {1: 0, 14: 0}
    for block in covered:
        weights = block_weights(days, block=block, replicates=400)
        for seed in range(trials):
            daily = 5 + autocorrelated(days, 0.5, seed)
            interval = ratio_estimate(daily, np.ones(days), weights)
            covered[block] += interval.low <= 5 <= interval.high
    assert covered[14] / trials > 0.89
    assert covered[1] / trials < 0.82


def test_skill_interval_is_the_mirror_of_the_ratio():
    weights = block_weights(100)
    own, reference = np.linspace(1, 2, 100), np.linspace(4, 5, 100)
    ratio = ratio_estimate(own, reference, weights)
    skill = ratio_estimate(own, reference, weights, complement=True)
    assert skill.value == pytest.approx(1 - ratio.value)
    assert (skill.low, skill.high) == pytest.approx((1 - ratio.high, 1 - ratio.low))


def test_segment_without_data_has_no_interval():
    assert ratio_estimate(np.zeros(20), np.zeros(20), block_weights(20)) is None


def test_better_forecast_has_a_negative_statistic():
    generator = np.random.default_rng(1)
    loss, reference = generator.gamma(2, 1, 400), generator.gamma(2, 2, 400)
    result = diebold_mariano(loss, reference)
    assert result.statistic < -5
    assert result.p_value < 0.001
    assert diebold_mariano(reference, loss).statistic == pytest.approx(-result.statistic)


def test_equal_forecasts_are_rarely_called_different_when_days_are_related():
    rejected = sum(
        diebold_mariano(autocorrelated(730, 0.5, seed), np.zeros(730)).p_value < 0.05
        for seed in range(400)
    )
    # A test that ignored the relation between days would reject about a quarter of the time.
    assert rejected / 400 < 0.10


def test_no_test_without_variation_or_enough_days():
    assert diebold_mariano(np.ones(100), np.zeros(100)) is None
    assert diebold_mariano(np.arange(70.0), np.zeros(70)) is None
    assert diebold_mariano(np.arange(71.0), np.zeros(71)) is not None
