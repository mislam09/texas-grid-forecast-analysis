"""Conditional downloads that keep only the ERCOT part of each file.

EIA regenerates its historical files even when nothing in them changed: on 2026-12-23 every file
back to 2015 had a Last-Modified time from that morning. A new date is therefore weak evidence of
new content. Files for closed periods are read again only once `REVERIFY_AFTER` has passed, and
the checksum of the ERCOT slice decides whether there is work to do.

The EIA server ignores If-None-Match but honours If-Modified-Since, so both are sent.
"""

import csv
import hashlib
import io
import random
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from enum import StrEnum

import httpx

from texas_grid.config import BALANCING_AUTHORITY, FIRST_OPERATING_DAY
from texas_grid.snapshots import SnapshotStore
from texas_grid.sources import Dataset, Partition

REVERIFY_AFTER = timedelta(days=30)
RECENTLY_CLOSED = timedelta(days=60)
FIRST_PUBLICATION = timedelta(days=7)
"""How long after a half-year begins its file may still be missing without that being a fault."""

ATTEMPTS = 4
WORKERS = 4
USER_AGENT = "texas-grid-forecast-analysis/0.1"

_WEATHER_COLUMNS = ("STATION", "DATE", "TMAX", "TMAX_ATTRIBUTES", "TMIN", "TMIN_ATTRIBUTES")


class DownloadError(Exception):
    """The file could not be obtained."""


class IncompleteDownload(DownloadError):
    """The connection closed early. The server does not always announce a length, so a cut-off
    file can look like a success."""


class Outcome(StrEnum):
    CHANGED = "changed"
    SAME_CONTENT = "same content"
    NOT_MODIFIED = "not modified"
    DEFERRED = "deferred"
    NOT_PUBLISHED = "not published yet"
    FAILED = "failed"


@dataclass(frozen=True)
class FetchResult:
    partition: Partition
    outcome: Outcome
    bytes_received: int = 0
    seconds: float = 0.0
    attempts: int = 1
    error: str | None = None


def _whole_lines(chunks: Iterator[bytes]) -> Iterator[bytes]:
    pending = b""
    for chunk in chunks:
        lines = (pending + chunk).split(b"\n")
        pending = lines.pop()
        for line in lines:
            yield line + b"\n"
    if pending:
        raise IncompleteDownload("the file does not end with a line break")


def slice_eia(lines: Iterator[bytes]) -> bytes:
    """Keep the header and the lines of our balancing authority."""
    header = next(lines, None)
    if header is None:
        raise IncompleteDownload("the file is empty")
    prefixes = (f"{BALANCING_AUTHORITY},".encode(), f'"{BALANCING_AUTHORITY}",'.encode())
    kept = [header]
    last = header
    for line in lines:
        last = line
        if line.startswith(prefixes):
            kept.append(line)
    if last.count(b",") != header.count(b","):
        raise IncompleteDownload("the last line has fewer fields than the header")
    if len(kept) == 1:
        raise DownloadError(f"the file has no rows for {BALANCING_AUTHORITY}")
    return b"".join(kept)


def slice_weather(lines: Iterator[bytes]) -> bytes:
    """Keep daily extremes since the first EIA-930 day; stations report up to 100 columns."""
    try:
        return _daily_extremes(lines)
    except (UnicodeDecodeError, csv.Error) as error:
        raise DownloadError(f"the station file cannot be read: {error}") from error


def _daily_extremes(lines: Iterator[bytes]) -> bytes:
    reader = csv.DictReader(line.decode() for line in lines)
    missing = set(_WEATHER_COLUMNS) - set(reader.fieldnames or ())
    if missing:
        raise DownloadError(f"the station file lacks {', '.join(sorted(missing))}")
    output = io.StringIO()
    writer = csv.DictWriter(output, _WEATHER_COLUMNS, extrasaction="ignore", lineterminator="\n")
    writer.writeheader()
    first = FIRST_OPERATING_DAY.isoformat()
    for row in reader:
        if row["DATE"] >= first:
            writer.writerow(row)
    return output.getvalue().encode()


def _slicer(dataset: Dataset) -> Callable[[Iterator[bytes]], bytes]:
    return slice_weather if dataset is Dataset.WEATHER else slice_eia


def _is_due(partition: Partition, verified_at: str | None, now: datetime, today: date) -> bool:
    """Open and recently closed files are always read when the server has a newer copy."""
    if partition.last_day + RECENTLY_CLOSED >= today or verified_at is None:
        return True
    return now - datetime.fromisoformat(verified_at) >= REVERIFY_AFTER


def fetch_once(
    client: httpx.Client,
    store: SnapshotStore,
    partition: Partition,
    *,
    recheck: bool,
    now: datetime,
) -> tuple[Outcome, int]:
    state = store.state(partition.key)
    headers = {}
    if state and state.latest and store.is_intact(state.latest):
        if not recheck and not _is_due(partition, state.verified_at, now, now.date()):
            return Outcome.DEFERRED, 0
        if state.etag:
            headers["If-None-Match"] = state.etag
        if state.last_modified:
            headers["If-Modified-Since"] = state.last_modified

    digest = hashlib.sha256()
    size = 0

    def measured(chunks: Iterator[bytes]) -> Iterator[bytes]:
        nonlocal size
        for chunk in chunks:
            digest.update(chunk)
            size += len(chunk)
            yield chunk

    with client.stream("GET", partition.url, headers=headers) as response:
        if response.status_code == httpx.codes.NOT_MODIFIED:
            store.record_check(partition.key, now)
            return Outcome.NOT_MODIFIED, 0
        is_new = state is None and now.date() - partition.first_day <= FIRST_PUBLICATION
        if response.status_code == httpx.codes.NOT_FOUND and is_new:
            return Outcome.NOT_PUBLISHED, 0
        response.raise_for_status()
        content = _slicer(partition.dataset)(_whole_lines(measured(response.iter_bytes())))
        announced = response.headers.get("Content-Length")
        received = response.num_bytes_downloaded
        if announced is not None and int(announced) != received:
            raise IncompleteDownload(f"received {received} of {announced} bytes")

    changed = store.record_content(
        partition.key,
        partition.url,
        content,
        source_sha256=digest.hexdigest(),
        source_bytes=size,
        etag=response.headers.get("ETag"),
        last_modified=response.headers.get("Last-Modified"),
        fetched_at=now,
    )
    return (Outcome.CHANGED if changed else Outcome.SAME_CONTENT), received


def _is_transient(error: Exception) -> bool:
    if isinstance(error, httpx.HTTPStatusError):
        return error.response.status_code in (408, 425, 429) or error.response.is_server_error
    return isinstance(error, httpx.TransportError | httpx.DecodingError | IncompleteDownload)


def fetch(
    client: httpx.Client,
    store: SnapshotStore,
    partition: Partition,
    *,
    recheck: bool = False,
    backoff: float = 2.0,
) -> FetchResult:
    """Fetch one partition, retrying transient failures with exponential backoff and jitter."""
    started = time.monotonic()
    for attempt in range(1, ATTEMPTS + 1):
        try:
            outcome, received = fetch_once(
                client, store, partition, recheck=recheck, now=datetime.now(UTC)
            )
        except (httpx.HTTPError, DownloadError) as error:
            if attempt < ATTEMPTS and _is_transient(error):
                time.sleep(backoff * 2 ** (attempt - 1) * random.uniform(0.75, 1.25))
                continue
            message = f"{type(error).__name__}: {error}"
            elapsed = time.monotonic() - started
            return FetchResult(partition, Outcome.FAILED, 0, elapsed, attempt, message)
        return FetchResult(partition, outcome, received, time.monotonic() - started, attempt)
    raise AssertionError("unreachable: the last attempt always returns")


def fetch_all(
    store: SnapshotStore,
    partitions: list[Partition],
    *,
    recheck: bool = False,
    backoff: float = 2.0,
    on_result: Callable[[FetchResult], None] = lambda _: None,
) -> list[FetchResult]:
    """Fetch in parallel. One failure does not stop the others."""
    timeout = httpx.Timeout(30.0, read=60.0)
    headers = {"User-Agent": USER_AGENT, "Accept-Encoding": "gzip"}
    results = []
    with (
        httpx.Client(timeout=timeout, headers=headers, follow_redirects=True) as client,
        ThreadPoolExecutor(WORKERS) as pool,
    ):
        for result in pool.map(
            lambda partition: fetch(client, store, partition, recheck=recheck, backoff=backoff),
            partitions,
        ):
            on_result(result)
            results.append(result)
    return results
