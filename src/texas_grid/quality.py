"""Settings for the data quality checks; the checks are in 50_quality.sql."""

import duckdb

from texas_grid.model import run_sql
from texas_grid.warehouse import single_row, transaction

TOLERANCE_MW = 500
"""Under 1% of average demand. Rounding and revisions stay far below it."""

SPIKE_MW = 2_500
"""The sharpest real peaks, on winter mornings, stand up to 1,950 MW above both neighbours in demand
and generation alike (2015-2026)."""

DELAY_HOURS = 96
"""How late measured values may be. On 23 December 2026 demand ended 24 hours and the zones 48 hours
before the forecast."""

TEMPERATURE_DELAY_DAYS = 21
"""How late temperatures may be. On 23 December 2026 all five stations ended on 6 December, 15 days
before demand."""


def build(connection: duckdb.DuckDBPyConnection) -> tuple[int, int]:
    """Returns the number of findings and of failed checks."""
    with transaction(connection):
        run_sql(
            connection,
            "50_quality.sql",
            tolerance_mw=TOLERANCE_MW,
            spike_mw=SPIKE_MW,
            delay_hours=DELAY_HOURS,
            temperature_delay_days=TEMPERATURE_DELAY_DAYS,
        )
    (findings,) = single_row(connection, "SELECT count(*) FROM quality_finding")
    (failed,) = single_row(connection, "SELECT count(*) FROM quality_check WHERE result = 'fail'")
    return findings, failed
