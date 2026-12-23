"""Settings for unusual demand; the method is in 40_expectation.sql and 41_events.sql."""

import duckdb

from texas_grid.model import CUTOFF_HOUR, run_sql
from texas_grid.warehouse import single_row, transaction

THRESHOLD = 3.0
"""Robust standard deviations from expected demand."""

MERGE_HOURS = 12
"""A cold spell pushes demand up morning and evening. Twelve hours joins the two peaks."""

MINIMUM_HOURS = 8
MINIMUM_SPREAD = 0.015
NOTABLE_DEPARTURE_C = 4.0


def build(connection: duckdb.DuckDBPyConnection) -> int:
    """Returns the number of events found."""
    with transaction(connection):
        run_sql(
            connection,
            "40_expectation.sql",
            cutoff_hour=CUTOFF_HOUR,
            minimum_spread=MINIMUM_SPREAD,
        )
        run_sql(
            connection,
            "41_events.sql",
            threshold=THRESHOLD,
            merge_hours=MERGE_HOURS,
            minimum_hours=MINIMUM_HOURS,
            notable_departure=NOTABLE_DEPARTURE_C,
        )
    return single_row(connection, "SELECT count(*) FROM anomaly_event")[0]
