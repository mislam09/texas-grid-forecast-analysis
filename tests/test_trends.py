"""Trends on invented demand whose growth is known."""

import numpy as np
import pytest

from texas_grid import model, quality, trends, warehouse

FIRST_LEVEL, GROWTH = 40_000, 1.05
ZONE_SHARES = {
    "COAS": 0.25, "EAST": 0.05, "FWES": 0.10, "NCEN": 0.25,
    "NRTH": 0.05, "SCEN": 0.15, "SOUT": 0.10, "WEST": 0.05,
}  # fmt: skip


@pytest.fixture(scope="module")
def invented(tmp_path_factory):
    """Two years and five days. Year two uses 5% more at any temperature and is also 3 °C hotter."""
    with warehouse.connect(tmp_path_factory.mktemp("trends") / "warehouse.duckdb") as connection:
        connection.execute("SELECT setseed(0.5)")
        connection.execute(
            """
            CREATE TEMP TABLE day AS
            SELECT day::DATE AS day, year(day) AS year,
                   20 + 12 * sin((dayofyear(day) - 110) / 365 * 2 * pi())
                      + 6 * (random() - 0.5) + CASE year(day) WHEN 2022 THEN 3 ELSE 0 END AS tmean
            FROM generate_series(DATE '2020-12-31', DATE '2023-01-05', INTERVAL 1 DAY) AS t(day)
            """
        )
        connection.execute(
            """
            INSERT INTO observation
            SELECT 'weather/x', prefix || station, day, tmean + swing
            FROM day, (VALUES ('tmax_', 6), ('tmin_', -6)) AS p(prefix, swing),
                 (SELECT unnest($stations) AS station)
            """,
            {"stations": [station.id for station in model.STATIONS]},
        )
        connection.execute(
            """
            CREATE TEMP TABLE hour AS
            SELECT h AS utc_end,
                   round(($level * CASE WHEN year >= 2022 THEN $growth ELSE 1 END
                          + 1200 * greatest(tmean - 18, 0) + 900 * greatest(16 - tmean, 0))
                         * (1 + 0.1 * sin(hour(h) / 24 * 2 * pi()))) AS demand
            FROM generate_series(TIMESTAMP '2021-01-01 07:00', TIMESTAMP '2023-01-06 06:00',
                                 INTERVAL 1 HOUR) AS t(h)
            JOIN day ON day.day = ((h - INTERVAL 1 HOUR) AT TIME ZONE 'UTC'
                                   AT TIME ZONE 'America/Chicago')::DATE
            """,
            {"level": FIRST_LEVEL, "growth": GROWTH},
        )
        connection.execute(
            """
            INSERT INTO observation SELECT 'balance/x', series, utc_end, demand
            FROM hour, (VALUES ('demand'), ('forecast')) AS s(series)
            """
        )
        for zone, share in ZONE_SHARES.items():
            connection.execute(
                "INSERT INTO observation SELECT 'subregion/x', ?, utc_end, demand * ? FROM hour",
                [f"zone_{zone}", share],
            )
        model.build(connection)
        quality.build(connection)
        trends.build(connection)
        yield connection


def test_a_hotter_year_is_not_counted_as_growth(invented):
    first, second = invented.execute(
        """SELECT normal_mw, observed_mw, normal_low, normal_high, base_mw FROM trend_year
        WHERE outcome = 'demand_mean' ORDER BY year"""
    ).fetchall()
    assert second[4] / first[4] == pytest.approx(GROWTH, abs=0.01)
    # Growth applies to the level, not to heating and cooling, so the total grows a little less.
    assert second[0] - first[0] == pytest.approx(FIRST_LEVEL * (GROWTH - 1), rel=0.1)
    assert second[1] - first[1] > 1.5 * (second[0] - first[0])
    assert second[2] <= second[0] <= second[3]


def test_a_year_that_has_only_begun_does_not_hide_the_others(invented):
    rows = invented.execute("SELECT year, zone, mean_mw FROM zone_year ORDER BY year, zone")
    years, zones, means = zip(*rows.fetchall(), strict=True)
    assert sorted(set(years)) == [2021, 2022]
    assert zones[:8] == tuple(ZONE_SHARES)
    assert np.array(means[:8]) / sum(means[:8]) == pytest.approx(list(ZONE_SHARES.values()))
    assert {year for (year,) in invented.execute("SELECT year FROM trend_year").fetchall()} == {
        2021,
        2022,
    }


def test_an_hour_without_a_known_ramp_is_in_no_ramp_band(invented):
    bands = invented.execute(
        "SELECT ramp_band FROM condition_hour ORDER BY utc_end LIMIT 4"
    ).fetchall()
    assert [band for (band,) in bands[:3]] == [None] * 3
    assert bands[3][0] is not None
