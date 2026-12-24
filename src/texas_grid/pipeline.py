"""The pipeline: a few steps with explicit dependencies, run in order in one process.

A step is skipped when neither its inputs nor its code changed since it last succeeded. Each run
and step leaves a record in the warehouse.
"""

import fcntl
import hashlib
import logging
import time
import uuid
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from functools import cache
from graphlib import TopologicalSorter
from importlib import resources

import duckdb

from texas_grid import anomalies, model, publish, quality, trends, warehouse
from texas_grid.config import Paths
from texas_grid.download import FetchResult, Outcome, fetch_all
from texas_grid.schemas import SchemaDrift
from texas_grid.snapshots import CorruptSnapshot, SnapshotStore
from texas_grid.sources import Partition, catalogue

log = logging.getLogger("texas_grid")


class AlreadyRunning(Exception):
    """Another process holds the lock on this data directory."""


class UnknownFile(Exception):
    """No version of this file is stored."""


class StepFailed(Exception):
    """A step raised. The cause is chained."""


@dataclass
class Context:
    paths: Paths
    store: SnapshotStore
    connection: duckdb.DuckDBPyConnection
    partitions: list[Partition]
    recheck: bool = False
    offline: bool = False
    backoff: float = 2.0
    problems: list[str] = field(default_factory=list)
    """Partitions that could not be brought up to date. The run continues without them."""


@dataclass(frozen=True)
class Step:
    """`fingerprint` describes what the step reads. None means the step always runs."""

    name: str
    run: Callable[[Context], str]
    after: tuple[str, ...] = ()
    fingerprint: Callable[[Context], str] | None = None


@dataclass(frozen=True)
class StepRecord:
    name: str
    status: str
    seconds: float
    detail: str


@dataclass(frozen=True)
class RunRecord:
    run_id: str
    status: str
    steps: list[StepRecord]
    problems: list[str]

    @property
    def did_work(self) -> bool:
        return any(step.status == "succeeded" and step.name != "fetch" for step in self.steps)


@cache
def code_fingerprint() -> str:
    """Hash of the package's code, SQL and reference data. Any edit reruns the analysis."""
    digest = hashlib.sha256()
    root = resources.files("texas_grid")
    for folder, suffixes in ((root, ".py"), (root / "sql", ".sql"), (root / "reference", ".csv")):
        for file in sorted(folder.iterdir(), key=lambda item: item.name):
            if file.name.endswith(suffixes):
                digest.update(file.name.encode() + file.read_bytes())
    return digest.hexdigest()


def _data_fingerprint(context: Context) -> str:
    """What has been loaded and by which version of the program, and what was refused, because the
    quality step reports that too."""
    digest = hashlib.sha256(code_fingerprint().encode())
    for query in (
        "SELECT partition, sequence, sha256, code FROM loaded_snapshot ORDER BY ALL",
        "SELECT partition, sequence, effect FROM drift ORDER BY ALL",
    ):
        for row in context.connection.execute(query).fetchall():
            digest.update(repr(row).encode())
    return digest.hexdigest()


def _fetch(context: Context) -> str:
    if context.offline:
        return "offline: using stored files"

    def report(result: FetchResult) -> None:
        if result.outcome is Outcome.FAILED:
            log.warning("%s: %s", result.partition.key, result.error)
        elif result.outcome is Outcome.CHANGED:
            log.info("%s: %.1f MB", result.partition.key, result.bytes_received / 1e6)

    results = fetch_all(
        context.store,
        context.partitions,
        recheck=context.recheck,
        backoff=context.backoff,
        on_result=report,
    )
    counts = {outcome: 0 for outcome in Outcome}
    for result in results:
        counts[result.outcome] += 1
        if result.outcome is Outcome.FAILED:
            context.problems.append(f"{result.partition.key}: {result.error}")
    if counts[Outcome.FAILED] == len(results) and not context.store.keys():
        raise ConnectionError(f"no file could be fetched; first error: {results[0].error}")
    return ", ".join(f"{count} {outcome}" for outcome, count in counts.items() if count)


def _load(context: Context) -> str:
    """Files outside the chosen period are loaded again too if this program is newer than their
    values. Otherwise the tables would mix two sets of parsing rules."""
    code = code_fingerprint()
    outdated = warehouse.outdated_partitions(context.connection, code)
    chosen = {partition.key for partition in context.partitions}
    others = [item for item in catalogue(today()) if item.key in outdated - chosen]
    applied = 0
    for partition in (*others, *context.partitions):
        try:
            applied += warehouse.load_pending(context.connection, context.store, partition, code)
        except (SchemaDrift, CorruptSnapshot, warehouse.ShortVersion) as obstacle:
            context.problems.append(f"{partition.key}: {obstacle}")
    (revised,) = warehouse.single_row(context.connection, "SELECT count(*) FROM revision")
    return f"{applied} files loaded, {revised} revised values on record"


def _load_fingerprint(context: Context) -> str:
    wanted = ",".join(partition.key for partition in context.partitions)
    text = f"{code_fingerprint()}{context.store.fingerprint()}{wanted}"
    return hashlib.sha256(text.encode()).hexdigest()


STEPS = (
    Step("fetch", _fetch),
    Step("load", _load, ("fetch",), _load_fingerprint),
    Step(
        "model",
        lambda context: f"{model.build(context.connection)} hours",
        ("load",),
        _data_fingerprint,
    ),
    Step(
        "quality",
        lambda context: "{} findings, {} checks failed".format(*quality.build(context.connection)),
        ("model",),
        _data_fingerprint,
    ),
    Step(
        "anomalies",
        lambda context: f"{anomalies.build(context.connection)} events",
        ("model", "quality"),
        _data_fingerprint,
    ),
    Step(
        "trends",
        lambda context: "{} years fitted, {} unexplained days".format(
            *trends.build(context.connection)
        ),
        ("model",),
        _data_fingerprint,
    ),
    Step(
        "publish",
        lambda context: publish.publish(
            context.connection, context.paths.published, code_fingerprint()
        ),
        ("quality", "anomalies", "trends"),
        lambda context: f"{_data_fingerprint(context)}:{context.paths.published.exists()}",
    ),
)


def _ordered(steps: tuple[Step, ...]) -> Iterator[Step]:
    by_name = {step.name: step for step in steps}
    for name in TopologicalSorter({step.name: step.after for step in steps}).static_order():
        yield by_name[name]


@contextmanager
def _exclusive(paths: Paths) -> Iterator[None]:
    """One pipeline per data directory. The lock ends with the process, even after a crash."""
    paths.root.mkdir(parents=True, exist_ok=True)
    with paths.lock.open("w") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise AlreadyRunning(f"another run is using {paths.root}") from error
        yield


def _last_fingerprint(connection: duckdb.DuckDBPyConnection, step: str) -> str | None:
    rows = connection.execute(
        """
        SELECT s.fingerprint FROM pipeline_step AS s JOIN pipeline_run AS r USING (run_id)
        WHERE s.step = ? AND s.status = 'succeeded' ORDER BY r.started_at DESC LIMIT 1
        """,
        [step],
    ).fetchall()
    return rows[0][0] if rows else None


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def run(
    paths: Paths,
    partitions: list[Partition],
    *,
    recheck: bool = False,
    offline: bool = False,
    rebuild: bool = False,
    accept: Iterable[str] = (),
    backoff: float = 2.0,
    steps: tuple[Step, ...] = STEPS,
) -> RunRecord:
    """Bring everything up to date.

    The status is 'partial' when some files could not be fetched or loaded: the rest is published,
    and those files keep their previous values. `rebuild` derives all tables again from the stored
    files. `accept` names files whose latest stored version is loaded even if it lacks many values.
    """
    with _exclusive(paths):
        store = SnapshotStore(paths.snapshots, paths.manifest)
        for key in accept:
            if store.state(key) is None:
                known = ", ".join(store.keys()) or "none"
                raise UnknownFile(f"there is no stored file {key}; stored files: {known}")
            store.accept(key)
        connection = warehouse.connect(paths.warehouse)
        try:
            connection.execute(
                "UPDATE pipeline_run SET status = 'failed', ended_at = started_at"
                " WHERE status = 'running'"
            )
            if rebuild:
                warehouse.clear_observations(connection)
                connection.execute("UPDATE pipeline_step SET fingerprint = NULL")
            context = Context(
                paths,
                store,
                connection,
                partitions,
                recheck,
                offline,
                backoff,
            )
            return _run_steps(context, steps)
        finally:
            connection.close()


def _run_steps(context: Context, steps: tuple[Step, ...]) -> RunRecord:
    connection = context.connection
    run_id = f"{_now():%Y%m%dT%H%M%S}-{uuid.uuid4().hex[:6]}"
    connection.execute("INSERT INTO pipeline_run VALUES (?, ?, NULL, 'running')", [run_id, _now()])
    records: list[StepRecord] = []
    status = "failed"
    try:
        for step in _ordered(steps):
            records.append(_run_step(context, run_id, step))
        status = "partial" if context.problems else "succeeded"
    finally:
        connection.execute(
            "UPDATE pipeline_run SET ended_at = ?, status = ? WHERE run_id = ?",
            [_now(), status, run_id],
        )
    return RunRecord(run_id, status, records, context.problems)


def _run_step(context: Context, run_id: str, step: Step) -> StepRecord:
    fingerprint = step.fingerprint(context) if step.fingerprint else None
    started = time.monotonic()
    if fingerprint and fingerprint == _last_fingerprint(context.connection, step.name):
        record = StepRecord(step.name, "skipped", 0.0, "nothing changed")
        failure = None
    else:
        problems = len(context.problems)
        try:
            detail, status, failure = step.run(context), "succeeded", None
            if len(context.problems) > problems:
                status, fingerprint = "partial", None
            elif step.fingerprint:
                # Taken again because a step may depend on its own output still being there.
                fingerprint = step.fingerprint(context)
        except Exception as error:
            detail, status, failure = f"{type(error).__name__}: {error}", "failed", error
        record = StepRecord(step.name, status, time.monotonic() - started, detail)
    log.info("%-9s %-9s %6.2f s  %s", record.name, record.status, record.seconds, record.detail)
    context.connection.execute(
        "INSERT INTO pipeline_step VALUES (?, ?, ?, ?, ?, ?)",
        [run_id, record.name, record.status, fingerprint, record.seconds, record.detail],
    )
    if failure is not None:
        raise StepFailed(f"{step.name}: {failure}") from failure
    return record


def today() -> date:
    return datetime.now(UTC).date()
