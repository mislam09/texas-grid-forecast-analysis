"""The pipeline's working database: observations, revisions, quarantine and run records."""

import logging
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from importlib import resources
from pathlib import Path
from typing import Any

import duckdb
import pyarrow as pa

from texas_grid.parse import Parsed, parse
from texas_grid.schemas import SchemaDrift
from texas_grid.snapshots import CorruptSnapshot, PartitionState, Snapshot, SnapshotStore
from texas_grid.sources import Partition

log = logging.getLogger("texas_grid")

_OBSERVATION_TYPES = pa.schema(
    [("series", pa.string()), ("ts", pa.timestamp("us")), ("value", pa.float64())]
)
_QUARANTINE_TYPES = pa.schema(
    [
        ("line", pa.int32()),
        ("reason", pa.string()),
        ("series", pa.string()),
        ("ts", pa.timestamp("us")),
        ("raw", pa.string()),
    ]
)


_DERIVED = ("observation", "revision", "quarantine", "loaded_snapshot")


WITHDRAWN_LIMIT = 72
"""A version that lacks more values of one series than this is refused. Three days of hours is an
assumption: a correction may blank some hours, and a file cut short at the source loses far more."""


class DamagedWarehouse(Exception):
    """The working database cannot be opened."""


class ShortVersion(Exception):
    """A new version of a file lacks many values that the one before had."""


def read_sql(name: str) -> str:
    return (resources.files("texas_grid") / "sql" / name).read_text()


def connect(path: Path) -> duckdb.DuckDBPyConnection:
    """Session time zone is UTC so that no conversion depends on the machine."""
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        connection = duckdb.connect(str(path))
    except duckdb.Error as error:
        raise DamagedWarehouse(
            f"{path} cannot be opened: {error}\nUnless another program is using it, delete it and"
            " run again. Everything in it is derived from the stored files."
        ) from error
    connection.execute("SET TimeZone = 'UTC'")
    connection.execute(read_sql("00_warehouse.sql"))
    return connection


def single_row(
    connection: duckdb.DuckDBPyConnection, query: str, parameters: object = None
) -> tuple[Any, ...]:
    """The only row of a query that always returns one, such as an aggregate.

    Reads the result to the end: DuckDB refuses further work while a result is half read.
    """
    (row,) = connection.execute(query, parameters).fetchall()
    return row


def clear_observations(connection: duckdb.DuckDBPyConnection) -> None:
    """Forget everything derived from the slices. Run records stay."""
    with transaction(connection):
        for table in (*_DERIVED, "drift"):
            connection.execute(f"DELETE FROM {table}")


def outdated_partitions(connection: duckdb.DuckDBPyConnection, code: str) -> set[str]:
    """Partitions with values that another version of the program parsed."""
    rows = connection.execute(
        "SELECT DISTINCT partition FROM loaded_snapshot WHERE code IS DISTINCT FROM ?", [code]
    ).fetchall()
    return {partition for (partition,) in rows}


@contextmanager
def transaction(connection: duckdb.DuckDBPyConnection) -> Iterator[None]:
    """Commit on success, roll back on any exception."""
    connection.execute("BEGIN")
    try:
        yield
    except BaseException:
        connection.execute("ROLLBACK")
        raise
    connection.execute("COMMIT")


def load_pending(
    connection: duckdb.DuckDBPyConnection, store: SnapshotStore, partition: Partition, code: str
) -> int:
    """Apply slices not yet loaded, oldest first, each in its own transaction.

    `code` identifies the version of the program. If another version loaded the partition, all its
    slices are applied again, because a parsing rule may have changed. Replaying the whole history
    gives the same revisions as having loaded each slice on the day it arrived. Returns the number
    of slices applied.

    A slice that cannot be read, fits no layout or lacks too much is passed over. If it is the
    newest, its SchemaDrift, CorruptSnapshot or ShortVersion is raised at the end, and the partition
    keeps the values of its last good slice. Slices applied again must all be readable: without one
    of them the history would differ, so CorruptSnapshot is raised before anything changes.
    """
    state = store.state(partition.key)
    if state is None:
        return 0
    (done,) = single_row(
        connection,
        "SELECT coalesce(max(sequence), 0) FROM loaded_snapshot WHERE partition = ?",
        [partition.key],
    )
    outdated = partition.key in outdated_partitions(connection, code)
    if outdated:
        _require_intact(store, state)
        done = 0
        connection.execute("DELETE FROM drift WHERE partition = ?", [partition.key])
    applied = 0
    obstacle: Exception | None = None
    for snapshot in state.snapshots:
        if snapshot.sequence <= done:
            continue
        try:
            parsed = parse(partition, store.read(snapshot))
            if not outdated and not snapshot.accepted:
                _refuse_if_short(connection, partition, parsed)
        except (SchemaDrift, CorruptSnapshot, ShortVersion) as error:
            log.warning("%s, version %d: %s", partition.key, snapshot.sequence, error)
            if not isinstance(error, CorruptSnapshot):
                _record_drift(connection, partition, snapshot, "blocked", str(error))
            obstacle = error
            continue
        with transaction(connection):
            if outdated:
                # Not before this point: if no slice fits a layout, the old values stay.
                for table in _DERIVED:
                    connection.execute(f"DELETE FROM {table} WHERE partition = ?", [partition.key])
            _apply(connection, partition, snapshot, parsed, code)
        outdated = False
        applied += 1
        obstacle = None
    if obstacle is not None:
        raise obstacle
    return applied


def _require_intact(store: SnapshotStore, state: PartitionState) -> None:
    """A damaged newest slice is fetched again. The source does not have the older ones any more."""
    for snapshot in state.snapshots:
        try:
            store.read(snapshot)
        except CorruptSnapshot as error:
            if snapshot is state.latest:
                raise
            raise CorruptSnapshot(
                f"{error}. The history cannot be derived again without this version, so the values"
                " already loaded are kept. Restore it from a copy, or run with --rebuild to go on"
                " without it"
            ) from error


def _refuse_if_short(
    connection: duckdb.DuckDBPyConnection, partition: Partition, parsed: Parsed
) -> None:
    """EIA writes its files anew every day, and one read too early can be complete in form only.

    Generation by fuel and the imputed values may go for good reasons: EIA has moved fuels between
    columns before, and an imputed value goes when the real one arrives.
    """
    held = connection.execute(
        """
        SELECT series, ts FROM observation
        WHERE partition = ? AND value IS NOT NULL
          AND NOT starts_with(series, 'gen_') AND series <> 'demand_imputed'
        """,
        [partition.key],
    ).fetchall()
    lost = Counter(series for series, ts in held if parsed.values.get((series, ts)) is None)
    for series, count in lost.most_common(1):
        if count > WITHDRAWN_LIMIT:
            raise ShortVersion(
                f"the new version lacks {count:,} values of {series} that the one before had, so"
                " the earlier values are kept. If the source really withdrew them, run again with"
                f" --accept {partition.key}"
            )


def _record_drift(
    connection: duckdb.DuckDBPyConnection,
    partition: Partition,
    snapshot: Snapshot,
    effect: str,
    detail: str,
) -> None:
    connection.execute(
        "INSERT OR REPLACE INTO drift VALUES (?, ?, ?, ?)",
        [partition.key, snapshot.sequence, effect, detail],
    )


def _apply(
    connection: duckdb.DuckDBPyConnection,
    partition: Partition,
    snapshot: Snapshot,
    parsed: Parsed,
    code: str,
) -> None:
    keys = list(parsed.values)
    incoming = pa.table(
        [
            [series for series, _ in keys],
            [ts for _, ts in keys],
            list(parsed.values.values()),
        ],
        schema=_OBSERVATION_TYPES,
    )
    connection.register("incoming", incoming)
    parameters = {
        "partition": partition.key,
        "sequence": snapshot.sequence,
        "seen_at": datetime.fromisoformat(snapshot.fetched_at).replace(tzinfo=None),
    }
    for statement in connection.extract_statements(read_sql("01_apply_snapshot.sql")):
        used = {name: parameters[name] for name in statement.named_parameters}
        connection.execute(statement, used)
    connection.unregister("incoming")

    if parsed.quarantine:
        rejected = pa.table(
            [
                [item.line for item in parsed.quarantine],
                [str(item.reason) for item in parsed.quarantine],
                [item.series for item in parsed.quarantine],
                [item.ts for item in parsed.quarantine],
                [item.raw for item in parsed.quarantine],
            ],
            schema=_QUARANTINE_TYPES,
        )
        connection.register("rejected", rejected)
        connection.execute(
            "INSERT INTO quarantine SELECT ?, ?, line, reason, series, ts, raw FROM rejected",
            [partition.key, snapshot.sequence],
        )
        connection.unregister("rejected")
    # This version may have been refused by an earlier run and accepted since.
    connection.execute(
        "DELETE FROM drift WHERE partition = ? AND sequence = ?", [partition.key, snapshot.sequence]
    )
    if parsed.unknown_columns:
        detail = f"new columns, not used: {', '.join(parsed.unknown_columns)}"
        _record_drift(connection, partition, snapshot, "loaded", detail)
    connection.execute(
        "INSERT INTO loaded_snapshot VALUES (?, ?, ?, ?, ?, ?)",
        [partition.key, snapshot.sequence, snapshot.sha256, parsed.layout, len(keys), code],
    )
