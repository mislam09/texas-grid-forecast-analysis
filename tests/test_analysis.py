from datetime import date, datetime, timedelta

import duckdb
import numpy as np
import pytest

from texas_grid import anomalies, model, quality
from texas_grid.accuracy import Scope, accuracy, compare_with_baseline, peak_accuracy, worst_days
from texas_grid.report import report
from texas_grid.trends import fit_robust

FEBRUARY = Scope(date(2021, 2, 1), date(2021, 2, 22))


@pytest.fixture
def warehouse(built):
    with duckdb.connect(str(built.warehouse)) as connection:
        yield connection


def findings(connection, check: str) -> list[tuple]:
    return connection.execute(
        """SELECT series, first_hour, last_hour, hours FROM quality_finding
        WHERE check_id = ? AND first_hour >= '2021-02-01' ORDER BY first_hour""",
        [check],
    ).fetchall()


FAULTS = {
    "gap": "UPDATE observation SET value = NULL WHERE series = 'forecast' AND {hours}",
    "imputed": "INSERT INTO observation SELECT * REPLACE ('demand_imputed' AS series) "
    "FROM observation WHERE series = 'forecast' AND {hours}",
    "balance": "UPDATE observation SET value = value + 900 "
    "WHERE series = 'interchange' AND {hours}",
    "fuel_sum": "UPDATE observation SET value = value - 900 WHERE series = 'gen_gas' AND {hours}",
    "flat": "UPDATE observation SET value = 45000 WHERE series = 'forecast' AND {hours}",
}


@pytest.mark.parametrize("check", FAULTS)
def test_check_finds_the_fault_and_its_exact_hours(warehouse, check):
    first, last = datetime(2021, 3, 8, 12), datetime(2021, 3, 8, 16)
    assert not [row for row in findings(warehouse, check) if row[1] <= last and row[2] >= first]
    warehouse.execute(FAULTS[check].format(hours=f"ts BETWEEN '{first}' AND '{last}'"))
    model.build(warehouse)
    quality.build(warehouse)
    found = [row for row in findings(warehouse, check) if row[1] <= last and row[2] >= first]
    assert [row[1:] for row in found] == [(first, last, 5)]


def test_spike_is_one_hour_and_a_steep_ramp_is_not(warehouse):
    hour = datetime(2021, 3, 8, 9)
    warehouse.execute(
        "UPDATE observation SET value = value + 6000 WHERE series = 'forecast' AND ts = ?", [hour]
    )
    # A step of 9 GW that stays is a ramp, however unlikely.
    warehouse.execute(
        """UPDATE observation SET value = value + 9000
        WHERE series = 'forecast' AND ts BETWEEN '2021-03-10 12:00' AND '2021-03-11 12:00'"""
    )
    model.build(warehouse)
    quality.build(warehouse)
    march = [row for row in findings(warehouse, "spike") if row[1] >= datetime(2021, 3, 1)]
    assert march == [("forecast", hour, hour, 1)]


def test_forecast_filed_one_hour_late_is_called_a_shift_and_not_a_miss(warehouse):
    warehouse.execute(
        """UPDATE observation AS o SET value = s.value FROM observation AS s
        WHERE o.series = 'forecast' AND s.series = 'forecast' AND s.ts = o.ts - INTERVAL 1 HOUR
          AND o.ts BETWEEN '2021-03-03 07:00' AND '2021-03-04 06:00'"""
    )
    assert findings(warehouse, "forecast_shift") == []
    model.build(warehouse)
    quality.build(warehouse)
    assert findings(warehouse, "forecast_shift") == [
        ("forecast", datetime(2021, 3, 3, 7), datetime(2021, 3, 4, 6), 24)
    ]


def test_a_gap_between_two_loaded_periods_is_reported(published):
    ((status, hours),) = published.execute(
        """SELECT severity, hours FROM quality_finding
        WHERE check_id = 'gap' AND series = 'demand' AND first_hour = '2021-02-23 07:00'"""
    ).fetchall()
    assert (status, hours) == ("fail", 144)


LAST_HOUR = datetime(2024, 11, 11, 6)
"""The sample ends with 10 November 2024 in every series."""


@pytest.mark.parametrize(
    ("series", "hours", "expected"),
    [
        # The forecast for a day is made before the day, so it is never the last to arrive.
        ("forecast", 24, [("gap", "fail", 24)]),
        ("forecast", 20 * 24, [("gap", "fail", 20 * 24)]),
        # Measured values arrive a day or two late.
        ("demand", 48, [("pending", "info", 48)]),
        ("demand", 20 * 24, [("gap", "fail", 20 * 24)]),
        ("zone_COAS", 48, []),
        ("zone_COAS", 20 * 24, [("gap", "warn", 20 * 24)]),
        ("net_generation", 20 * 24, [("gap", "warn", 20 * 24)]),
    ],
)
def test_a_series_that_stops_is_reported(warehouse, series, hours, expected):
    warehouse.execute(
        "UPDATE observation SET value = NULL WHERE series = ? AND ts > ?",
        [series, LAST_HOUR - timedelta(hours=hours)],
    )
    model.build(warehouse)
    quality.build(warehouse)
    found = warehouse.execute(
        """SELECT check_id, severity, hours FROM quality_finding
        WHERE check_id IN ('gap', 'pending') AND last_hour = ?""",
        [LAST_HOUR],
    ).fetchall()
    assert found == expected
    ((state,),) = warehouse.execute(
        "SELECT result FROM quality_day WHERE operating_day = '2024-11-10'"
    ).fetchall()
    assert (state == "fail") == (("gap", "fail", hours) in expected)


EXTRA_HOUR = 1
"""3 November 2024, when the clocks went back, is in every period below."""


@pytest.mark.parametrize(
    ("stations", "days", "expected"),
    [
        ("%", 0, []),
        # NOAA publishes with a delay of some weeks.
        ("%", 21, [("No temperature", "info", 21 * 24 + EXTRA_HOUR)]),
        ("%", 22, [("No temperature", "warn", 22 * 24 + EXTRA_HOUR)]),
        # Without Corpus Christi, 8% of the weight, there is still a figure for Texas.
        ("%12924", 22, [("Temperature from some stations only", "warn", 22 * 24 + EXTRA_HOUR)]),
    ],
)
def test_temperature_that_stops_is_reported(warehouse, stations, days, expected):
    warehouse.execute(
        "DELETE FROM observation WHERE series LIKE 'tm' || ? AND ts > '2024-11-10'::DATE - ?",
        [stations, days],
    )
    model.build(warehouse)
    quality.build(warehouse)
    found = warehouse.execute(
        """SELECT title, severity, hours FROM quality_finding
        WHERE check_id = 'temperature' AND last_hour = ?""",
        [LAST_HOUR],
    ).fetchall()
    assert found == expected


def test_a_cold_spell_without_temperature_data_does_not_claim_there_was_none(warehouse):
    known = "SELECT first_day, temperature_known FROM anomaly_event ORDER BY first_hour"
    assert warehouse.execute(known).fetchall() == [
        (date(2021, 2, 11), True),
        (date(2021, 2, 18), True),
    ]
    warehouse.execute(
        """DELETE FROM observation
        WHERE series LIKE 'tm%' AND ts BETWEEN '2021-02-19' AND '2021-03-01'"""
    )
    model.build(warehouse)
    quality.build(warehouse)
    anomalies.build(warehouse)
    # The second event has a temperature for its first day only.
    assert warehouse.execute(known).fetchall() == [
        (date(2021, 2, 11), True),
        (date(2021, 2, 18), False),
    ]
    days = {day.operating_day: day.temperature_known for day in worst_days(warehouse, FEBRUARY, 99)}
    assert days[date(2021, 2, 18)]
    assert not days[date(2021, 2, 19)]
    assert "temperature not available" in report_after_publishing(warehouse)


def test_accuracy_matches_a_plain_calculation(published):
    rows = published.execute(
        """SELECT demand_total, forecast FROM hour_fact
        WHERE operating_day BETWEEN '2021-02-10' AND '2021-02-14'"""
    ).fetchall()
    actual, forecast = np.array(rows, dtype=float).T
    (result,) = accuracy(published, Scope(date(2021, 2, 10), date(2021, 2, 14)))
    assert result.hours == 120
    assert result.mae.value == pytest.approx(np.abs(forecast - actual).mean())
    assert result.bias.value == pytest.approx((forecast - actual).mean())
    assert result.wape.value == pytest.approx(np.abs(forecast - actual).sum() / actual.sum())
    assert result.mape == pytest.approx((np.abs(forecast - actual) / actual).mean())


def test_segments_add_up_to_the_whole(published):
    (whole,) = accuracy(published, FEBRUARY)
    parts = accuracy(published, FEBRUARY, "clock_hour")
    assert len(parts) == 24
    assert sum(part.hours for part in parts) == whole.hours
    assert sum(part.mae.value * part.hours for part in parts) == pytest.approx(
        whole.mae.value * whole.hours
    )


def test_load_shed_is_left_out_unless_asked_for(published):
    """Between 15 and 17 February 2021 demand was cut by order. The forecast could not see that, and
    the difference says nothing about its skill."""
    (without,) = accuracy(published, FEBRUARY)
    (included,) = accuracy(
        published, Scope(FEBRUARY.first_day, FEBRUARY.last_day, include_curtailed=True)
    )
    assert included.hours - without.hours == 71
    assert included.bias.value > without.bias.value + 2000


def test_empty_period_has_no_result(published):
    scope = Scope(date(2019, 1, 1), date(2019, 1, 31))
    assert accuracy(published, scope) == []
    assert compare_with_baseline(published, scope, "latest_same_hour") is None
    assert peak_accuracy(published, scope) == []
    assert worst_days(published, scope, 5) == []


def test_worst_day_names_what_coincided(published):
    worst = worst_days(published, FEBRUARY, 3)
    assert worst[0].operating_day == date(2021, 2, 18)
    assert any("load shed" in item for item in worst[0].explanations)


def test_miss_in_the_reported_total_is_traced_to_the_data(published):
    """After 23 October 2024 the reported total is too low. Scoring against the zones avoids that,
    so there the data is no explanation."""
    november = Scope(date(2024, 11, 1), date(2024, 11, 7), basis="reported")
    problem = "Data: zones and reported total do not count the same load"
    assert all(problem in day.explanations for day in worst_days(published, november))
    corrected = worst_days(published, Scope(november.first_day, november.last_day))
    assert corrected
    assert not any(problem in day.explanations for day in corrected)


def test_unusual_hours_become_events_with_only_the_causes_that_coincide(published):
    events = published.execute(
        """SELECT direction, first_day, last_day, list_sort(list(DISTINCT kind)) AS kinds
        FROM anomaly_event JOIN event_candidate USING (event_id) GROUP BY ALL ORDER BY first_day"""
    ).fetchall()
    assert events == [
        # The cold came first. The load shed began on 15 February and is not offered as a cause.
        ("high", date(2021, 2, 11), date(2021, 2, 12), ["temperature"]),
        # Customers were still without power here. That does not explain high demand either.
        ("high", date(2021, 2, 18), date(2021, 2, 19), ["temperature"]),
    ]


def test_order_to_cut_demand_can_explain_only_low_demand(warehouse):
    warehouse.execute(
        """UPDATE observation SET value = value * 0.2 WHERE series = 'demand'
        AND ts BETWEEN '2021-02-16 08:00' AND '2021-02-17 08:00'"""
    )
    model.build(warehouse)
    quality.build(warehouse)
    anomalies.build(warehouse)
    events = warehouse.execute(
        """SELECT direction, curtailed_hours, EXISTS (
            FROM event_candidate AS c WHERE c.event_id = e.event_id
                AND kind = 'load shed' AND source_url IS NOT NULL)
        FROM anomaly_event AS e WHERE first_hour BETWEEN '2021-02-10' AND '2021-02-17'"""
    ).fetchall()
    assert ("low", 25, True) in events
    assert all(not shed for direction, _, shed in events if direction == "high")


def test_an_event_in_the_break_is_measured_as_the_forecast_is_scored(warehouse):
    """Zones, total and forecast all rise by 40%. Against the total the forecast looks too high."""
    warehouse.execute(
        """UPDATE observation SET value = value * 1.4
        WHERE (series IN ('demand', 'forecast') OR starts_with(series, 'zone_'))
          AND ts BETWEEN '2024-10-30 17:00' AND '2024-10-31 04:00'"""
    )
    model.build(warehouse)
    quality.build(warehouse)
    anomalies.build(warehouse)
    ((error, anticipated, scored, against_total, forecast, zones),) = warehouse.execute(
        """SELECT forecast_error_mw, anticipated_percent, avg(forecast - demand_zones),
                  avg(forecast - demand_total), sum(forecast), sum(demand_zones)
        FROM anomaly_event JOIN hour_fact ON utc_end BETWEEN first_hour AND last_hour
        WHERE direction = 'high' AND first_hour > '2024-10-23' GROUP BY ALL"""
    ).fetchall()
    assert abs(scored - against_total) > 500
    assert error == pytest.approx(scored)
    assert (anticipated > 100) == (forecast > zones)


def test_a_day_is_compared_only_with_days_that_count_the_same_load(warehouse):
    """As in December 2025: the zones stop counting battery charging and the break ends."""
    warehouse.execute(
        """UPDATE observation SET value = total.value / 8
        FROM (SELECT ts, value FROM observation WHERE series = 'demand') AS total
        WHERE total.ts = observation.ts AND starts_with(series, 'zone_')
          AND observation.ts > '2024-11-04 06:00'"""
    )
    after = "SELECT count(*) FROM hour_expectation WHERE operating_day >= '2024-11-04'"
    assert warehouse.execute(after).fetchone()[0] >= 5 * 23
    model.build(warehouse)
    anomalies.build(warehouse)
    # The five working days after the change are too few to say what is usual.
    assert warehouse.execute(after).fetchone()[0] == 0


def test_an_event_keeps_its_name_when_an_earlier_one_appears(warehouse):
    names = "SELECT event_id FROM anomaly_event ORDER BY first_hour"
    before = [name for (name,) in warehouse.execute(names).fetchall()]
    assert before[0].startswith("high-2021-02-1")
    warehouse.execute(
        """UPDATE observation SET value = value * 1.6 WHERE series = 'demand'
        AND ts BETWEEN '2020-10-28 12:00' AND '2020-10-28 22:00'"""
    )
    model.build(warehouse)
    quality.build(warehouse)
    anomalies.build(warehouse)
    after = [name for (name,) in warehouse.execute(names).fetchall()]
    assert after == ["high-2020-10-28T12", *before]
    # The causes hang on the same names.
    causes = warehouse.execute("SELECT DISTINCT event_id FROM event_candidate").fetchall()
    assert set(before) <= {name for (name,) in causes} <= set(after)


def test_seven_unusual_hours_are_not_an_event(warehouse):
    """Eight hours are the minimum, and two short spells within twelve hours count together."""

    def low_events() -> list[tuple]:
        model.build(warehouse)
        quality.build(warehouse)
        anomalies.build(warehouse)
        return warehouse.execute(
            """SELECT unusual_hours FROM anomaly_event WHERE direction = 'low'
            AND first_hour BETWEEN '2021-03-10' AND '2021-03-13'"""
        ).fetchall()

    cut = "UPDATE observation SET value = value * 0.6 WHERE series = 'demand' AND ts BETWEEN {}"
    assert low_events() == []
    warehouse.execute(cut.format("'2021-03-10 12:00' AND '2021-03-10 18:00'"))
    assert low_events() == []
    warehouse.execute(cut.format("'2021-03-11 02:00' AND '2021-03-11 04:00'"))
    assert low_events() == [(10,)]


def test_an_event_is_provisional_while_the_weeks_after_it_are_unknown(warehouse):
    flags = "SELECT provisional FROM anomaly_event"
    assert warehouse.execute(flags).fetchall() == [(False,), (False,)]
    assert "may still change" not in report_after_publishing(warehouse)
    warehouse.execute(
        "DELETE FROM observation WHERE series NOT LIKE 'tm%' AND ts > '2021-03-08 06:00'"
    )
    model.build(warehouse)
    quality.build(warehouse)
    anomalies.build(warehouse)
    assert set(warehouse.execute(flags).fetchall()) == {(True,)}
    assert "may still change" in report_after_publishing(warehouse)


def test_one_disaster_does_not_bend_the_temperature_curve():
    generator = np.random.default_rng(3)
    temperature = generator.uniform(0, 15, 365)
    features = np.column_stack([np.ones(365), temperature])
    outcome = 40_000 + 1_500 * temperature + generator.normal(0, 400, 365)
    hottest = np.argsort(temperature)[-8:]
    outcome[hottest] -= 25_000
    coefficients, weights = fit_robust(features, outcome)
    plain = np.linalg.lstsq(features, outcome, rcond=None)[0]
    assert coefficients[1] == pytest.approx(1_500, abs=25)
    assert abs(plain[1] - 1_500) > 100
    assert weights[hottest].max() < 0.1


def test_report_names_battery_charging_only_when_it_matches(warehouse):
    assert "The difference is battery charging." in report_after_publishing(warehouse)
    warehouse.execute(
        "UPDATE observation SET value = -500 WHERE series = 'gen_unknown_storage' AND value < 0"
    )
    assert "does not explain the difference" in report_after_publishing(warehouse)


def test_report_leaves_out_the_year_before_the_break_when_only_part_of_it_is_loaded(warehouse):
    assert "| The year before |" in report_after_publishing(warehouse)
    warehouse.execute("UPDATE publication SET first_day = '2024-01-01'")
    text = report(warehouse)
    assert "| During the break |" in text
    assert "The year before" not in text


def report_after_publishing(warehouse) -> str:
    model.build(warehouse)
    quality.build(warehouse)
    warehouse.execute(
        """CREATE OR REPLACE TEMP TABLE publication AS
        SELECT min(operating_day) AS first_day, max(operating_day) AS last_day FROM hour_fact"""
    )
    return report(warehouse)


def test_report_works_without_a_complete_year(published):
    text = report(published)
    assert "operating days 15 June 2018 to 10 November 2024" in text
    assert "None" not in text
    assert "nan" not in text
    # One year, or none, is not a trend.
    assert "constant weather" not in text
