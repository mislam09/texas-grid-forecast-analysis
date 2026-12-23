from datetime import date, datetime, timedelta

import duckdb
import pytest

from texas_grid import model
from texas_grid.holidays import holidays
from texas_grid.model import BASELINES

COLUMNS = ", ".join(BASELINES)


@pytest.fixture
def warehouse(built):
    with duckdb.connect(str(built.warehouse)) as connection:
        yield connection


def baselines(
    connection, day: str, cutoff_hour: int = 10, basis: str = "comparable"
) -> list[tuple]:
    return connection.execute(
        f"""SELECT utc_end, {COLUMNS} FROM evaluation_hour
        WHERE operating_day = $day AND cutoff_hour = $cutoff_hour AND basis = $basis
        ORDER BY utc_end""",
        {"day": day, "cutoff_hour": cutoff_hour, "basis": basis},
    ).fetchall()


@pytest.mark.parametrize("cutoff_hour", model.CUTOFF_HOURS)
def test_baselines_cannot_see_past_the_cutoff(warehouse, cutoff_hour):
    """Change everything after the cut-off. Nothing about the forecast for the day may move."""
    day = "2021-02-11"
    # Local midnight at the start of 10 February is 06:00 UTC.
    cutoff = datetime(2021, 2, 10, 6) + timedelta(hours=cutoff_hour)
    before = baselines(warehouse, day, cutoff_hour)
    assert len(before) == 24
    assert all(None not in row for row in before)

    warehouse.execute("UPDATE observation SET value = value * 7 WHERE ts > ?", [cutoff])
    model.build(warehouse)
    assert baselines(warehouse, day, cutoff_hour) == before

    warehouse.execute("UPDATE observation SET value = value * 7 WHERE ts = ?", [cutoff])
    model.build(warehouse)
    assert baselines(warehouse, day, cutoff_hour) != before


def test_cutoff_splits_the_day_between_yesterday_and_the_day_before(published):
    demand = dict(published.execute("SELECT utc_end, demand_total FROM hour_fact").fetchall())
    for utc_end, latest, _, last_week in baselines(published, "2021-02-11"):
        hour_ending = (utc_end - datetime(2021, 2, 11, 6)).total_seconds() / 3600
        back = 24 if hour_ending <= 10 else 48
        assert latest == demand[utc_end - timedelta(hours=back)]
        assert last_week == demand[utc_end - timedelta(hours=168)]


def test_week_before_a_clock_change_is_matched_by_the_clock(published):
    """On 14 March 2021 local 5 p.m. moved from 23:00 to 22:00 UTC. The baseline must follow the
    people, not UTC: 5 p.m. is compared with 5 p.m."""
    rows = published.execute(
        """
        SELECT h.clock_hour, e.same_hour_last_week, w.demand_total, w.utc_end
        FROM evaluation_hour AS e JOIN hour_fact AS h USING (utc_end)
        JOIN hour_fact AS w ON w.operating_day = h.operating_day - 7 AND w.clock_hour = h.clock_hour
        WHERE h.operating_day = '2021-03-15' AND e.basis = 'reported' AND e.cutoff_hour = 10
        """
    ).fetchall()
    assert len(rows) == 24
    assert all(used == expected for _, used, expected, _ in rows)


def test_autumn_day_has_a_reference_for_all_25_hours(published):
    rows = baselines(published, "2020-11-01")
    assert len(rows) == 25
    assert all(None not in row for row in rows)
    # Both 1 a.m. hours look back at the same hour of the week before.
    same_hour_last_week = [row[3] for row in rows]
    assert same_hour_last_week[1] == same_hour_last_week[2]


def test_spring_day_after_the_change_has_a_reference_for_the_hour_that_was_skipped(published):
    """2 a.m. did not exist on 14 March 2021, so 15 March falls back on 1 a.m."""
    rows = baselines(published, "2021-03-15", cutoff_hour=24)
    demand = dict(published.execute("SELECT utc_end, demand_total FROM hour_fact").fetchall())
    assert rows[2][1] == demand[datetime(2021, 3, 14, 8)]


@pytest.mark.parametrize(("day", "hours"), [("2021-03-14", 23), ("2020-11-01", 25)])
def test_local_day_has_its_true_length(published, day, hours):
    rows = published.execute(
        "SELECT hour_ending, clock_hour, fold FROM hour_fact WHERE operating_day = ? ORDER BY 1",
        [day],
    ).fetchall()
    assert [row[0] for row in rows] == list(range(1, hours + 1))
    assert sum(row[2] for row in rows) == (1 if hours == 25 else 0)
    assert (2 in {row[1] for row in rows}) == (hours == 25)


def test_a_missing_hour_is_a_row_without_a_value(warehouse):
    hour = datetime(2021, 2, 11, 18)
    warehouse.execute("DELETE FROM observation WHERE ts = ?", [hour])
    model.build(warehouse)
    assert warehouse.execute(
        "SELECT demand_total, demand_status FROM hour_fact WHERE utc_end = ?", [hour]
    ).fetchall() == [(None, "absent")]


def test_partial_zone_sum_is_not_used_as_demand(warehouse):
    hour = datetime(2024, 10, 30, 18)
    warehouse.execute(
        "UPDATE observation SET value = NULL WHERE ts = ? AND series = 'zone_FWES'", [hour]
    )
    model.build(warehouse)
    assert warehouse.execute(
        "SELECT demand_zones FROM hour_fact WHERE utc_end = ?", [hour]
    ).fetchall() == [(None,)]
    assert (
        warehouse.execute(
            "SELECT actual FROM evaluation_hour WHERE utc_end = ? AND basis = 'comparable'", [hour]
        ).fetchall()
        == [(None,)] * 3
    )


def test_series_break_is_found_where_it_starts(published):
    assert published.execute(
        "SELECT min(operating_day), max(operating_day) FROM series_break_day"
    ).fetchall() == [(date(2024, 10, 23), date(2024, 11, 10))]


def test_comparable_basis_changes_only_the_break(published):
    rows = published.execute(
        """
        SELECT e.operating_day >= '2024-10-23' AS in_break,
               bool_and(e.actual IS NOT DISTINCT FROM h.demand_total) AS is_total,
               bool_and(e.actual IS NOT DISTINCT FROM h.demand_zones) AS is_zones
        FROM evaluation_hour AS e JOIN hour_fact AS h USING (utc_end)
        WHERE e.basis = 'comparable' AND h.demand_total IS NOT NULL AND h.demand_zones IS NOT NULL
        GROUP BY in_break ORDER BY in_break
        """
    ).fetchall()
    assert rows == [(False, True, False), (True, False, True)]


def test_the_break_is_battery_charging_hour_by_hour(published):
    ((hours, correlation, apart, is_charging),) = published.execute(
        """SELECT charging_hours, charging_correlation, unexplained_mw, is_charging
        FROM series_break"""
    ).fetchall()
    assert hours > 400
    assert correlation > 0.98
    assert apart < 60
    assert is_charging


def test_charging_is_added_back_from_either_form_and_never_guessed(warehouse):
    """EIA first gave charging a column of its own and later one net column for all batteries."""
    own, net, discharging, blank = (datetime(2024, 11, 5, hour) for hour in (10, 11, 12, 13))
    set_value = "UPDATE observation SET value = ? WHERE series = ? AND ts = ?"
    for hour, storage, battery in (
        (own, -700, 300), (net, None, -900), (discharging, None, 1200), (blank, None, None)
    ):  # fmt: skip
        warehouse.execute(set_value, [storage, "gen_unknown_storage", hour])
        warehouse.execute(set_value, [battery, "gen_battery", hour])
    model.build(warehouse)
    rows = warehouse.execute(
        """SELECT charging, demand_with_charging - demand_total FROM hour_fact
        WHERE utc_end BETWEEN ? AND ? ORDER BY utc_end""",
        [own, blank],
    ).fetchall()
    assert rows == [(700, 700), (900, 900), (0, 0), (None, None)]
    # Before EIA separated it, charging was part of the total.
    assert warehouse.execute(
        """SELECT count(charging), bool_and(demand_with_charging IS NOT DISTINCT FROM demand_total)
        FROM hour_fact WHERE utc_end < '2024-10-23 06:00'"""
    ).fetchall() == [(0, True)]


def test_temperature_is_weighted_by_the_demand_each_city_stands_for(warehouse):
    """In 2020 the zones around Dallas used 36.25% of ERCOT's energy and those of Houston 28.15%."""
    dallas, houston = "USW00003927", "USW00012960"
    for day, station in (("2024-10-05", dallas), ("2024-10-06", houston)):
        warehouse.execute(
            """UPDATE observation SET value = CASE WHEN right(series, 11) = ? THEN 20 ELSE 0 END
            WHERE starts_with(series, 'tm') AND ts = ?::DATE""",
            [station, day],
        )
    model.build(warehouse)
    rows = warehouse.execute(
        "SELECT tmean FROM weather_day WHERE day BETWEEN '2024-10-05' AND '2024-10-06' ORDER BY day"
    ).fetchall()
    assert [tmean for (tmean,) in rows] == pytest.approx([20 * 0.3625, 20 * 0.2815])


def test_single_bad_days_neither_start_a_break_nor_bring_it_forward(warehouse):
    """They are a week apart, close enough to be joined to each other and to the real break."""
    for day in ("2024-10-03", "2024-10-10", "2024-10-17"):
        warehouse.execute(
            """UPDATE observation SET value = value + 2000 WHERE series = 'zone_COAS'
            AND ts > ?::TIMESTAMP + INTERVAL 5 HOUR AND ts <= ?::TIMESTAMP + INTERVAL 29 HOUR""",
            [day, day],
        )
    model.build(warehouse)
    assert warehouse.execute("SELECT min(operating_day) FROM series_break_day").fetchall() == [
        (date(2024, 10, 23),)
    ]


def test_holidays_follow_their_rules():
    days = holidays(2021)
    assert days[date(2021, 11, 25)] == "Thanksgiving"
    assert days[date(2021, 5, 31)] == "Memorial Day"
    assert days[date(2021, 9, 6)] == "Labor Day"
    assert days[date(2021, 2, 15)] == "Presidents' Day"
    assert date(2021, 6, 19) in days
    assert date(2020, 6, 19) not in holidays(2020)


def test_holiday_on_a_sunday_takes_the_monday_too():
    assert holidays(2016)[date(2016, 12, 26)] == "Christmas Day (observed)"
    assert holidays(2023)[date(2023, 1, 2)] == "New Year's Day (observed)"
    assert holidays(2021)[date(2021, 7, 5)] == "Independence Day (observed)"
    # Saturday holidays have no working day of their own to lose.
    assert date(2020, 7, 3) not in holidays(2020)
    assert date(2020, 7, 6) not in holidays(2020)
