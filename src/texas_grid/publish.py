"""Hand finished tables to the application in one step.

The application reads a separate file, so a running pipeline never blocks it and a failed one never
leaves it with half-built tables.
"""

import os
from pathlib import Path

import duckdb

TABLES = (
    "hour_fact",
    "day_fact",
    "weather_day",
    "evaluation_hour",
    "condition_hour",
    "hour_expectation",
    "anomaly_event",
    "event_candidate",
    "known_event",
    "series_break",
    "series_break_day",
    "quality_finding",
    "quality_check",
    "quality_day",
    "trend_year",
    "unexplained_day",
    "ramp_year",
    "summer_profile",
    "zone_year",
    "bias_profile",
    "revision",
    "loaded_snapshot",
    "drift",
)


class NothingToPublish(Exception):
    """No demand has been loaded, for example because EIA could not be reached on the first run."""


class OtherVersion(Exception):
    """The results were written by another version of the program, so they may lack what this one
    reads, or mean something else."""


def require_version(connection: duckdb.DuckDBPyConnection, code: str) -> None:
    """Raise OtherVersion unless the program identified by `code` wrote these results."""
    result = connection.execute("SELECT * FROM publication")
    names = [column[0] for column in result.description]
    (row,) = result.fetchall()
    # The first versions did not record it.
    if dict(zip(names, row, strict=True)).get("code") != code:
        raise OtherVersion(
            "The results were written by another version of the program."
            " Run 'texas-grid run --offline' to bring them up to date."
        )


def publish(connection: duckdb.DuckDBPyConnection, target: Path, code: str) -> str:
    """Copy the tables to a new file beside `target`, then move it into place. `code` identifies the
    version of the program."""
    if not connection.execute(
        "SELECT 1 FROM hour_fact WHERE demand_total IS NOT NULL LIMIT 1"
    ).fetchall():
        raise NothingToPublish("no demand has been loaded, so any earlier results are kept")
    temporary = target.with_name(f".{target.name}.new")
    temporary.unlink(missing_ok=True)
    try:
        location = str(temporary).replace("'", "''")
        connection.execute(f"ATTACH '{location}' AS published")
        try:
            for table in TABLES:
                connection.execute(f"CREATE TABLE published.{table} AS FROM {table}")
            connection.execute(
                """
                CREATE TABLE published.publication AS
                SELECT now() AT TIME ZONE 'UTC' AS published_at,
                       min(operating_day) AS first_day, max(operating_day) AS last_day,
                       ? AS code
                FROM hour_fact WHERE demand_total IS NOT NULL
                """,
                [code],
            )
        finally:
            connection.execute("DETACH published")
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)
    return f"{len(TABLES)} tables, {target.stat().st_size / 1e6:.1f} MB"
