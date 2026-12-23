"""Build the analysis tables from observations. The logic is in the SQL files."""

from importlib import resources

import duckdb

from texas_grid.holidays import holidays
from texas_grid.sources import STATIONS
from texas_grid.warehouse import read_sql, single_row, transaction

BREAK_LIMIT_MW = 150
"""Mean daily gap between reported total and zone sum that counts as systematic. Outside the
2024-2025 break the mean gap is under 50 MW in every year."""

CLOSE_MATCH = 0.95
"""Hourly correlation from which battery charging is taken to be what makes up such a gap."""

WEIGHT_YEAR = 2020
"""First full year of demand by zone."""

CUTOFF_HOUR = 10
CUTOFF_HOURS = (0, CUTOFF_HOUR, 24)
EVALUATED = (
    *(("comparable", hour) for hour in CUTOFF_HOURS),
    ("reported", CUTOFF_HOUR),
    ("with_charging", CUTOFF_HOUR),
)
"""How demand is measured, and what the baselines may know; see 30_baselines.sql."""

BASELINES = {
    "latest_same_hour": "Latest known same hour",
    "last_week_scaled": "Last week, scaled to recent demand",
    "same_hour_last_week": "Same hour last week",
}
"""Reference forecasts, strongest first."""


def run_sql(connection: duckdb.DuckDBPyConnection, name: str, **parameters: object) -> None:
    for statement in connection.extract_statements(read_sql(name)):
        used = {key: parameters[key] for key in statement.named_parameters}
        connection.execute(statement, used)


def _load_reference(connection: duckdb.DuckDBPyConnection) -> None:
    connection.execute("CREATE OR REPLACE TABLE holiday (day DATE PRIMARY KEY, name VARCHAR)")
    first, last = single_row(connection, "SELECT year(min(ts)), year(max(ts)) FROM observation")
    if first is None:
        raise LookupError("there are no observations to model; fetch data first")
    connection.executemany(
        "INSERT INTO holiday VALUES (?, ?)",
        [item for year in range(first, last + 1) for item in holidays(year).items()],
    )
    connection.execute(
        "CREATE OR REPLACE TABLE station_zone (station VARCHAR, city VARCHAR, zone VARCHAR)"
    )
    connection.executemany(
        "INSERT INTO station_zone VALUES (?, ?, ?)",
        [(station.id, station.city, zone) for station in STATIONS for zone in station.zones],
    )
    events = resources.files("texas_grid") / "reference" / "known_events.csv"
    with resources.as_file(events) as path:
        connection.execute(
            """CREATE OR REPLACE TABLE known_event AS
            SELECT * FROM read_csv(?, header = true, types =
            {'utc_start': 'TIMESTAMP', 'utc_end': 'TIMESTAMP', 'demand_curtailed': 'BOOLEAN'})""",
            [str(path)],
        )


def build(connection: duckdb.DuckDBPyConnection) -> int:
    """Rebuild every analysis table in one transaction. Returns the number of hours modelled."""
    with transaction(connection):
        _load_reference(connection)
        run_sql(connection, "10_hours.sql")
        run_sql(connection, "15_series_break.sql", limit_mw=BREAK_LIMIT_MW, close_match=CLOSE_MATCH)
        run_sql(connection, "20_days.sql", weight_year=WEIGHT_YEAR)
        run_sql(connection, "29_evaluation_table.sql")
        for basis, cutoff_hour in EVALUATED:
            run_sql(connection, "30_baselines.sql", basis=basis, cutoff_hour=cutoff_hour)
        run_sql(connection, "31_conditions.sql")
    return single_row(connection, "SELECT count(*) FROM hour_fact")[0]
