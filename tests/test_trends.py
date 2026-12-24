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
        WHERE measure = 'mean' AND charging_counted ORDER BY year"""
    ).fetchall()
    assert second[4] / first[4] == pytest.approx(GROWTH, abs=0.01)
    # Growth applies to the level, not to heating and cooling, so the total grows a little less.
    assert second[0] - first[0] == pytest.approx(FIRST_LEVEL * (GROWTH - 1), rel=0.1)
    assert second[1] - first[1] > 1.5 * (second[0] - first[0])
    assert second[2] <= second[0] <= second[3]


def test_level_of_a_year_does_not_depend_on_other_years_of_demand(invented, tmp_path):
    """`--since` loads fewer years. The weather files always cover all of them."""
    level = "SELECT normal_mw FROM trend_year WHERE year = 2022 AND charging_counted ORDER BY ALL"
    observations = invented.sql("FROM observation").to_arrow_table()
    with warehouse.connect(tmp_path / "warehouse.duckdb") as connection:
        connection.register("everything", observations)
        connection.execute(
            """INSERT INTO observation FROM everything
            WHERE partition = 'weather/x' OR ts > '2022-01-01 06:00'"""
        )
        model.build(connection)
        trends.build(connection)
        alone = connection.execute(level).fetchall()
    assert np.array(alone) == pytest.approx(np.array(invented.execute(level).fetchall()), rel=1e-3)


def test_the_day_after_a_gap_in_demand_keeps_the_temperature_of_the_day_before(invented, tmp_path):
    observations = invented.sql("FROM observation").to_arrow_table()
    with warehouse.connect(tmp_path / "warehouse.duckdb") as connection:
        connection.register("everything", observations)
        connection.execute(
            """INSERT INTO observation FROM everything
            WHERE series <> 'demand' OR ts <> '2022-03-08 18:00'"""
        )
        model.build(connection)
        days = trends.model_days(connection)
        ((before,),) = connection.execute(
            "SELECT tmean FROM weather_day WHERE day = '2022-03-08'"
        ).fetchall()
    known = dict(zip(days["operating_day"].astype("M8[D]"), days["tmean_before"], strict=True))
    assert np.datetime64("2022-03-08") not in known
    assert known[np.datetime64("2022-03-09")] == before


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


LAST_HOURS = (16, 17, 21, 22)


@pytest.fixture(scope="module")
def sunny(tmp_path_factory):
    """A year of days with the same shape. Solar output ends over three hours, and the last of them
    begins at 16:00, 17:00, 21:00 or 22:00 in turn. Batteries charge just before.

    `h` is the hour counted from that last one:   -4      -3      -2      -1       0
    demand minus solar, in GW                      30      30      33      37      40
    charging                                        2       2       0       0       0
    """
    with warehouse.connect(tmp_path_factory.mktemp("ramps") / "warehouse.duckdb") as connection:
        connection.execute(
            """
            CREATE TEMP TABLE hour AS
            WITH local AS (
                SELECT ts, hour(start)::INTEGER AS clock,
                       hour(start) - $last_hours[1 + dayofyear(start) % 4] AS h
                FROM (SELECT ts, (ts - INTERVAL 1 HOUR) AT TIME ZONE 'UTC'
                                 AT TIME ZONE 'America/Chicago' AS start
                      FROM generate_series(TIMESTAMP '2025-01-01 07:00',
                                           TIMESTAMP '2026-01-01 06:00', INTERVAL 1 HOUR) AS t(ts))
            )
            SELECT ts, 40000 AS demand, 0 AS gen_wind,
                   CASE WHEN h BETWEEN -8 AND -3 THEN 10000 WHEN h = -2 THEN 7000
                        WHEN h = -1 THEN 3000 ELSE 0 END AS gen_solar,
                   CASE WHEN h BETWEEN -5 AND -3 THEN -2000 ELSE 1500 END AS gen_battery
            FROM local
            """,
            {"last_hours": list(LAST_HOURS)},
        )
        connection.execute(
            """
            INSERT INTO observation SELECT 'balance/x', series, ts, value
            FROM (UNPIVOT hour ON demand, gen_wind, gen_solar, gen_battery
                  INTO NAME series VALUE value)
            """
        )
        model.build(connection)
        trends.build(connection)
        yield connection


def test_ramp_is_the_rise_over_three_hours_with_and_without_charging(sunny):
    rows = sunny.execute(
        "SELECT charging_counted, year, net_ramp_median, demand_ramp_median FROM ramp_year"
    ).fetchall()
    # Without charging demand is flat and only solar moves. With it the midday low is less deep.
    assert rows == [(True, 2025, 8_000, 2_000), (False, 2025, 10_000, 0)]


def test_evening_share_counts_rises_that_end_between_18_and_22_hours(sunny):
    shares = sunny.execute("SELECT evening_share, days FROM ramp_year").fetchall()
    # Of the four last hours, those from 17:00 and 21:00 end in the evening. The one from 16:00 ends
    # at 17:00 and the one from 22:00 at 23:00.
    assert [share for share, _ in shares] == pytest.approx([0.5, 0.5], abs=0.01)
    assert all(days >= 360 for _, days in shares)


def test_growth_includes_charging_unless_said_otherwise(sunny):
    (day,) = sunny.execute(
        "SELECT DISTINCT demand_mean - mean_without_charging, demand_hours FROM day_fact "
        "WHERE hours = 24"
    ).fetchall()
    assert day == (pytest.approx(3 * 2_000 / 24), 24)
