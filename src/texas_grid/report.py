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
        " intervals from a block bootstrap over days. They are somewhat too narrow, most of all for"
        " single years; the README says by how much.",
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


def _charging_evidence(connection: duckdb.DuckDBPyConnection, break_id: int) -> list[str]:
    """Whether the difference is, hour by hour, the energy used to charge batteries."""
    last, hours, charging, correlation, apart, is_charging = single_row(
        connection,
        """
        SELECT last_day, charging_hours, charging_mw, charging_correlation, unexplained_mw,
               is_charging
        FROM series_break WHERE break_id = ?
        """,
        [break_id],
    )
    if not is_charging:
        return ["Battery charging does not explain the difference.", ""]
    lines = [
        "The difference is battery charging. In the same files EIA lists the energy used to charge"
        f" batteries, {charging:,.0f} MW on average. Hour by hour it has a correlation of"
        f" {correlation:.3f} with the difference over {hours:,} hours, and the two are typically"
        f" {apart:,.0f} MW apart. The zones count charging as demand. The reported total does not.",
        "",
    ]
    apart_after, charging_after = single_row(
        connection,
        """
        SELECT avg(demand_zones - demand_total), avg(charging) FROM hour_fact
        WHERE operating_day > ? AND demand_zones IS NOT NULL
        """,
        [last],
    )
    if apart_after is not None and charging_after is not None:
        lines += [
            f"The difference ended because the zones changed. After {last:%-d %B %Y} the reported"
            f" total still leaves charging out, {charging_after:,.0f} MW on average, and the zones"
            f" now agree with it to {abs(apart_after):,.0f} MW.",
            "",
        ]
    return lines


def _series_break(connection: duckdb.DuckDBPyConnection) -> list[str]:
    first_day, last_day = single_row(connection, "SELECT first_day, last_day FROM publication")
    breaks = connection.execute(
        "SELECT break_id, first_day, last_day, gap_mw FROM series_break ORDER BY first_day"
    ).fetchall()
    lines = []
    for break_id, first, last, gap in breaks:
        lines += [
            "## A break in the demand series, not in the forecast",
            "",
            f"From {first:%-d %B %Y} to {last:%-d %B %Y} the reported total is on average"
            f" {gap:,.0f} MW below the sum of the eight zones.",
            "",
            *_charging_evidence(connection, break_id),
            "The error of the forecast shows which of the two it is meant to predict:",
            "",
        ]
        year_before = Scope(first - timedelta(days=365), first - timedelta(days=1))
        after = last + timedelta(days=1)
        rows = []
        bias = {}
        for period, demand, scope in (
            ("The year before", "reported total", year_before),
            ("During the break", "reported total", Scope(first, last, "reported")),
            ("During the break", "sum of zones", Scope(first, last)),
            ("Since then", "reported total", Scope(after, last_day)),
            ("Since then", "with charging added", Scope(after, last_day, "with_charging")),
        ):
            # With `--since` only a part of the year before may be loaded.
            result = accuracy(connection, scope) if scope.first_day >= first_day else None
            if result:
                bias[period, demand] = abs(result[0].bias.value)
                rows.append([period, demand, _percent(result[0].wape), _megawatts(result[0].bias)])
        lines += _table(["Period", "Against", "Error", "Bias"], rows)
        if (
            ("Since then", "with charging added") in bias
            and bias["During the break", "sum of zones"]
            < bias["During the break", "reported total"]
            and bias["Since then", "reported total"] < bias["Since then", "with charging added"]
        ):
            lines += [
                "During the break the forecast is close to demand with charging, and since then to"
                " demand without it. The forecast changed together with the zones.",
                "",
            ]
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
        WITH counted AS (FROM trend_year WHERE charging_counted),
        bounds AS (SELECT min(year) AS first_year, max(year) AS last_year FROM counted)
        SELECT b.first_year, b.last_year, o.measure, o.normal_mw, n.normal_mw, n.normal_low,
               n.normal_high, w.normal_mw
        FROM bounds AS b JOIN counted AS o ON o.year = b.first_year
        JOIN counted AS n ON n.year = b.last_year AND n.measure = o.measure
        LEFT JOIN trend_year AS w
            ON w.year = b.last_year AND w.measure = o.measure AND NOT w.charging_counted
        ORDER BY list_position(['low', 'mean', 'peak'], o.measure)
        """
    ).fetchall()
    if not rows or rows[0][0] == rows[0][1]:
        return []
    labels = {
        "low": "Lowest hour of the day",
        "mean": "Daily mean",
        "peak": "Highest hour of the day",
    }
    start, end = rows[0][:2]
    body = [
        [
            labels[measure],
            f"{old:,.0f} MW",
            f"{new:,.0f} MW ({low:,.0f} to {high:,.0f})",
            f"{new / old - 1:+.0%}",
            f"{without:,.0f} MW" if without else "",
            f"{without / old - 1:+.0%}" if without else "",
        ]
        for _, _, measure, old, new, low, high, without in rows
    ]
    return [
        "## Growth at constant weather",
        "",
        "Battery charging counts as demand in every year. The last two columns leave it out in"
        f" {end}, when EIA gives it separately.",
        "",
        *_table(
            ["Demand", str(start), str(end), "Change", f"{end} without charging", "Change"], body
        ),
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
    (changed,) = single_row(
        connection,
        """
        SELECT max(last_day) + 1 FROM series_break
        WHERE is_charging AND last_day < (SELECT last_day FROM publication)
        """,
    )
    return [
        "## Mean demand by weather zone",
        "",
        "Over the part of the year that every year has. Not adjusted for weather."
        + (f" From {changed:%-d %B %Y} the zones leave battery charging out." if changed else ""),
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
    rows = connection.execute(
        """
        SELECT c.year, c.demand_ramp_median, c.net_ramp_median, c.net_ramp_p95, c.evening_share,
               w.demand_ramp_median, w.net_ramp_median, w.evening_share
        FROM ramp_year AS c
        LEFT JOIN ramp_year AS w ON w.year = c.year AND NOT w.charging_counted
        WHERE c.charging_counted ORDER BY c.year
        """
    ).fetchall()
    if not rows:
        return []

    def megawatts(value: float | None) -> str:
        return "" if value is None else f"{value:,.0f} MW"

    def share(value: float | None) -> str:
        return "" if value is None else f"{value:.0%}"

    return [
        "## Largest three-hour rise of the day",
        "",
        "Net load is demand minus wind and solar. Medians over the days of a year. The last three"
        " columns leave battery charging out of demand, for the years in which EIA gives it.",
        "",
        *_table(
            [
                "Year",
                "Demand",
                "Net load",
                "Net load, 95th pct",
                "Net load rise ends 18:00-22:00",
                "Demand, no charging",
                "Net load, no charging",
                "Ends 18:00-22:00",
            ],
            [
                [
                    str(year),
                    *map(megawatts, (demand, net, net_p95)),
                    share(evening),
                    *map(megawatts, (demand_without, net_without)),
                    share(evening_without),
                ]
                for (
                    year,
                    demand,
                    net,
                    net_p95,
                    evening,
                    demand_without,
                    net_without,
                    evening_without,
                ) in rows
            ],
        ),
    ]


def _event_table(connection: duckdb.DuckDBPyConnection, condition: str) -> list[str]:
    rows = connection.execute(
        f"""
        SELECT first_day, last_day, deviation_gwh, deviation_percent, anticipated_percent,
               coalesce(nullif(concat_ws(', ',
                   (SELECT string_agg(kind, ', ' ORDER BY kind) FROM event_candidate AS c
                    WHERE c.event_id = e.event_id),
                   CASE WHEN NOT temperature_known THEN 'temperature not available' END), ''),
                   'none recorded') || CASE WHEN provisional THEN ' (may still change)' ELSE '' END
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
    high, low, provisional, cold = single_row(
        connection,
        """
        SELECT count(*) FILTER (direction = 'high'), count(*) FILTER (direction = 'low'),
               count(*) FILTER (provisional),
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
        + (
            f" {provisional} ended in the last five weeks and may still change, because the days"
            " after count in what is usual."
            if provisional
            else ""
        )
        + " The largest by energy:",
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
