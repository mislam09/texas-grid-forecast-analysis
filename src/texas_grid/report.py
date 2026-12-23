"""The main findings as Markdown, computed from the published tables."""

from datetime import date, timedelta

import duckdb

from texas_grid.accuracy import Scope, accuracy, compare_with_baseline, peak_accuracy
from texas_grid.anomalies import NOTABLE_DEPARTURE_C
from texas_grid.model import BASELINES, CUTOFF_HOURS
from texas_grid.stats import Estimate
from texas_grid.warehouse import single_row


def _percent(estimate: Estimate) -> str:
    if estimate.low is None:
        return f"{estimate.value:.2%} (too short for an interval)"
    return f"{estimate.value:.2%} ({estimate.low:.2%} to {estimate.high:.2%})"


def _megawatts(estimate: Estimate) -> str:
    if estimate.low is None:
        return f"{estimate.value:+,.0f} MW (too short for an interval)"
    return f"{estimate.value:+,.0f} MW ({estimate.low:+,.0f} to {estimate.high:+,.0f})"


def _table(header: list[str], rows: list[list[str]]) -> list[str]:
    alignment = ["---", *["---:"] * (len(header) - 1)]
    return ["| " + " | ".join(cells) + " |" for cells in (header, alignment, *rows)] + [""]


def report(connection: duckdb.DuckDBPyConnection) -> str:
    first, last = single_row(connection, "SELECT first_day, last_day FROM publication")
    scope = Scope(first, last)
    sections = [
        _overall(connection, scope),
        _by_year(connection, scope),
        _by_time_of_day(connection),
        _series_break(connection),
        _load_shed(connection, scope),
        _cutoffs(connection, scope),
        _growth(connection),
        _zones(connection),
        _ramps(connection),
        _events(connection),
        _quality(connection),
    ]
    title = [
        "# Findings",
        "",
        f"ERCOT, operating days {first:%-d %B %Y} to {last:%-d %B %Y}. Ranges in brackets are 95%"
        " intervals from a block bootstrap over days.",
        "",
    ]
    return "\n".join(line for section in (title, *sections) for line in section).rstrip() + "\n"


def _overall(connection: duckdb.DuckDBPyConnection, scope: Scope) -> list[str]:
    overall = accuracy(connection, scope)
    if not overall:
        return ["No hour has both a forecast and demand.", ""]
    (total,) = overall
    lines = [
        "## Day-ahead forecast",
        "",
        f"- Weighted absolute error: {_percent(total.wape)} of demand over {total.hours:,} hours."
        f" Mean absolute error {total.mae.value:,.0f} MW.",
        f"- Bias: {_megawatts(total.bias)}. Positive means the forecast was too high.",
        "",
    ]
    rows = []
    for name, label in BASELINES.items():
        test = compare_with_baseline(connection, scope, name)
        rows.append(
            [
                label,
                f"{total.baseline_wape[name]:.2%}",
                _percent(total.skill[name]) if name in total.skill else "not defined",
                f"{test.statistic:.1f}" if test else "not defined",
            ]
        )
    return lines + _table(
        ["Baseline", "Its error", "Share of that error the forecast removes", "Diebold-Mariano"],
        rows,
    )


def _by_year(connection: duckdb.DuckDBPyConnection, scope: Scope) -> list[str]:
    peaks = {row.year: row for row in peak_accuracy(connection, scope)}
    rows = []
    for row in accuracy(connection, scope, "year"):
        peak = peaks.get(int(row.segment))
        rows.append(
            [
                str(row.segment),
                _percent(row.wape),
                _megawatts(row.bias),
                f"{row.skill['latest_same_hour'].value:.0%}",
                f"{peak.bias:+,.0f} MW" if peak else "",
                f"{peak.within_one_hour:.0%}" if peak else "",
            ]
        )
    return [
        "## By year",
        "",
        *_table(
            ["Year", "Error", "Bias", "Skill", "Bias at the daily peak", "Peak hour within 1 h"],
            rows,
        ),
    ]


def _by_time_of_day(connection: duckdb.DuckDBPyConnection) -> list[str]:
    rows = connection.execute(
        """
        SELECT year, avg(bias_mw) FILTER (clock_hour BETWEEN 2 AND 5),
               avg(bias_mw) FILTER (clock_hour BETWEEN 13 AND 16)
        FROM bias_profile GROUP BY year HAVING count(*) = 24 ORDER BY year
        """
    ).fetchall()
    return [
        "## Bias by time of day",
        "",
        *_table(
            ["Year", "02:00 to 06:00", "13:00 to 17:00"],
            [[str(year), *(f"{value:+,.0f} MW" for value in values)] for year, *values in rows],
        ),
    ]


def _battery_evidence(connection: duckdb.DuckDBPyConnection, first: date, last: date) -> str:
    """How the gap relates to battery charging, which EIA reports as negative output later on."""
    (reported_from,) = single_row(
        connection, "SELECT min(operating_day) FROM hour_fact WHERE battery IS NOT NULL"
    )
    (correlation,) = single_row(
        connection,
        """
        WITH gap AS (
            SELECT clock_hour, avg(demand_zones - demand_total) AS mw FROM hour_fact
            WHERE operating_day BETWEEN $first AND $last GROUP BY clock_hour
        ),
        charging AS (
            SELECT clock_hour, avg(-least(battery, 0)) AS mw FROM hour_fact
            WHERE operating_day > $last GROUP BY clock_hour
        )
        SELECT corr(gap.mw, charging.mw) FROM gap JOIN charging USING (clock_hour)
        """,
        {"first": first, "last": last},
    )
    if reported_from is None or correlation is None:
        return ""
    return (
        f" EIA's battery column has its first value on {reported_from:%-d %B %Y}. By hour of day,"
        " the gap and the battery charging reported afterwards have a correlation of"
        f" {correlation:.2f}. Charging is therefore the likely cause. This was not confirmed with"
        " EIA or ERCOT."
    )


def _series_break(connection: duckdb.DuckDBPyConnection) -> list[str]:
    breaks = connection.execute(
        """
        SELECT min(operating_day), max(operating_day), avg(demand_zones - demand_total)
        FROM hour_fact JOIN series_break_day USING (operating_day) GROUP BY break_id ORDER BY 1
        """
    ).fetchall()
    lines = []
    for first, last, gap in breaks:
        during = {
            basis: accuracy(connection, Scope(first, last, basis=basis))
            for basis in ("reported", "comparable")
        }
        year_before = accuracy(
            connection, Scope(first - timedelta(days=365), first - timedelta(days=1))
        )
        lines += [
            "## A break in the demand series, not in the forecast",
            "",
            f"From {first:%-d %B %Y} to {last:%-d %B %Y} the reported total is on average"
            f" {gap:,.0f} MW below the sum of the eight zones."
            + _battery_evidence(connection, first, last),
            "",
        ]
        rows = [
            [label, _percent(result[0].wape), _megawatts(result[0].bias)]
            for label, result in (
                ("The year before", year_before),
                ("During, against the reported total", during["reported"]),
                ("During, against the sum of zones", during["comparable"]),
            )
            if result
        ]
        lines += _table(["Period", "Error", "Bias"], rows)
    return lines


def _load_shed(connection: duckdb.DuckDBPyConnection, scope: Scope) -> list[str]:
    first, last, hours = single_row(
        connection,
        "SELECT min(operating_day), max(operating_day), count(*) FROM hour_fact WHERE curtailed",
    )
    if not hours:
        return []
    year = (
        max(date(first.year, 1, 1), scope.first_day),
        min(date(first.year, 12, 31), scope.last_day),
    )
    without = accuracy(connection, Scope(*year))
    including = accuracy(connection, Scope(*year, include_curtailed=True))
    if not without or not including:
        return []
    return [
        "## Load shed is not forecast error",
        "",
        f"{hours} hours from {first:%-d} to {last:%-d %B %Y} are left out of every score above,"
        " because ERCOT had ordered load cut off. With them, the error for"
        f" {first.year} is {including[0].wape.value:.2%} and the bias"
        f" {including[0].bias.value:+,.0f} MW; without them {without[0].wape.value:.2%} and"
        f" {without[0].bias.value:+,.0f} MW.",
        "",
    ]


def _cutoffs(connection: duckdb.DuckDBPyConnection, scope: Scope) -> list[str]:
    names = {
        0: "Midnight at the start of the day before",
        10: "10:00 the day before",
        24: "Midnight",
    }
    rows = []
    for hour in CUTOFF_HOURS:
        result = accuracy(connection, Scope(scope.first_day, scope.last_day, cutoff_hour=hour))
        if result:
            skill = result[0].skill["latest_same_hour"]
            error = result[0].baseline_wape["latest_same_hour"]
            rows.append([names[hour], f"{error:.2%}", _percent(skill)])
    return [
        "## Effect of the assumed issue time",
        "",
        "Against the strongest baseline, the latest known value for the same clock hour.",
        "",
        *_table(["Baseline may use demand up to", "Its error", "Skill of the forecast"], rows),
    ]


def _growth(connection: duckdb.DuckDBPyConnection) -> list[str]:
    rows = connection.execute(
        """
        SELECT outcome, arg_min(year, year), arg_min(normal_mw, year), max(year),
               arg_max(normal_mw, year), arg_max(normal_low, year), arg_max(normal_high, year)
        FROM trend_year GROUP BY outcome ORDER BY outcome
        """
    ).fetchall()
    if not rows or rows[0][1] == rows[0][3]:
        return []
    labels = {
        "demand_low": "Lowest hour of the day",
        "demand_mean": "Daily mean",
        "demand_peak": "Highest hour of the day",
    }
    start, end = rows[0][1], rows[0][3]
    body = [
        [
            labels[outcome],
            f"{old:,.0f} MW",
            f"{new:,.0f} MW ({low:,.0f} to {high:,.0f})",
            f"{new / old - 1:+.0%}",
        ]
        for outcome, _, old, _, new, low, high in rows
    ]
    return [
        "## Growth at constant weather",
        "",
        *_table(["Demand", str(start), str(end), "Change"], body),
    ]


def _zones(connection: duckdb.DuckDBPyConnection) -> list[str]:
    rows = connection.execute(
        """
        SELECT zone, min(year), arg_min(mean_mw, year), max(year), arg_max(mean_mw, year)
        FROM zone_year GROUP BY zone ORDER BY arg_max(mean_mw, year) - arg_min(mean_mw, year) DESC
        """
    ).fetchall()
    if not rows or rows[0][1] == rows[0][3]:
        return []
    return [
        "## Mean demand by weather zone",
        "",
        "Over the part of the year that every year has. Not adjusted for weather.",
        "",
        *_table(
            ["Zone", str(rows[0][1]), str(rows[0][3]), "Change"],
            [
                [zone, f"{old:,.0f} MW", f"{new:,.0f} MW", f"{new / old - 1:+.0%}"]
                for zone, _, old, _, new in rows
            ],
        ),
    ]


def _ramps(connection: duckdb.DuckDBPyConnection) -> list[str]:
    rows = connection.execute("SELECT * EXCLUDE (days, net_ramp_max) FROM ramp_year").fetchall()
    if not rows:
        return []
    return [
        "## Largest three-hour rise of the day",
        "",
        *_table(
            [
                "Year",
                "Demand, median",
                "Demand, 95th pct",
                "Net load, median",
                "Net load, 95th pct",
                "Net load rise ends 17:00-22:00",
            ],
            [
                [str(year), *(f"{value:,.0f} MW" for value in ramps), f"{evening:.0%}"]
                for year, *ramps, evening in rows
            ],
        ),
    ]


def _event_table(connection: duckdb.DuckDBPyConnection, condition: str) -> list[str]:
    rows = connection.execute(
        f"""
        SELECT first_day, last_day, deviation_gwh, deviation_percent, anticipated_percent,
               coalesce((SELECT string_agg(kind, ', ' ORDER BY kind) FROM event_candidate AS c
                         WHERE c.event_id = e.event_id), 'none recorded')
        FROM anomaly_event AS e WHERE {condition} ORDER BY abs(deviation_gwh) DESC LIMIT 10
        """
    ).fetchall()
    return _table(
        ["Days", "Energy", "Against usual", "In the forecast", "Candidate causes"],
        [
            [
                f"{first} to {last}",
                f"{energy:+,.0f} GWh",
                f"{percent:+.0f}%",
                f"{anticipated:.0f}%" if anticipated is not None else "",
                causes,
            ]
            for first, last, energy, percent, anticipated, causes in rows
        ],
    )


def _events(connection: duckdb.DuckDBPyConnection) -> list[str]:
    high, low, cold = single_row(
        connection,
        """
        SELECT count(*) FILTER (direction = 'high'), count(*) FILTER (direction = 'low'),
               count(*) FILTER (direction = 'high' AND event_id IN (
                   SELECT event_id FROM event_candidate
                   WHERE kind = 'temperature' AND evidence LIKE '%colder%'))
        FROM anomaly_event
        """,
    )
    return [
        "## Unusual demand",
        "",
        f"{high + low} events: {high} of high demand, {cold} of them at least"
        f" {NOTABLE_DEPARTURE_C:.0f} °C colder than usual, and {low} of low demand."
        " The largest by energy:",
        "",
        *_event_table(connection, "direction = 'high'"),
        *_event_table(connection, "direction = 'low'"),
    ]


def _quality(connection: duckdb.DuckDBPyConnection) -> list[str]:
    rows = connection.execute(
        "SELECT name, result, findings, hours FROM quality_check ORDER BY findings DESC, name"
    ).fetchall()
    return [
        "## Data quality checks",
        "",
        *_table(
            ["Check", "Result", "Findings", "Hours"],
            [
                [name, result, f"{findings:,}", f"{hours:,}"]
                for name, result, findings, hours in rows
            ],
        ),
    ]
