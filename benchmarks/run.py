"""Time ingestion and the questions the application asks.

    uv run python benchmarks/run.py [--data DIR] [--download]

Needs a data directory filled by `texas-grid run`. It works on a copy, so nothing there changes.
--download also times a complete fetch from EIA and NOAA, which transfers about 100 MB.
"""

import argparse
import logging
import os
import platform
import shutil
import statistics
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, date, datetime
from pathlib import Path

import duckdb
import httpx
import uvicorn

from texas_grid import pipeline
from texas_grid.config import Paths, default_data_dir
from texas_grid.snapshots import SnapshotStore
from texas_grid.sources import Partition, catalogue
from texas_grid.web.app import create_app

REPEATS = 40
QUERIES = {
    "Accuracy, all years, with intervals": "summary",
    "Accuracy by hour of day": "accuracy?segment=clock_hour",
    "Accuracy by temperature band": "accuracy?segment=temperature_band",
    "Worst days with what coincided": "worst-days",
    "Hourly detail, two months": "hours?from=2026-06-01&to=2026-07-31",
    "Unusual events": "events",
    "Data quality, all years": "quality",
}


def _machine() -> str:
    if platform.system() == "Darwin":
        chip = subprocess.run(
            ["sysctl", "-n", "machdep.cpu.brand_string", "hw.ncpu", "hw.memsize"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.splitlines()
        return (
            f"{chip[0]}, {chip[1]} cores, {int(chip[2]) // 2**30} GB, macOS {platform.mac_ver()[0]}"
        )
    return f"{platform.machine()}, {platform.platform()}"


def _timed(action: Callable[[], object]) -> float:
    started = time.perf_counter()
    action()
    return time.perf_counter() - started


def _revise_one_value(paths: Paths, partition: Partition) -> None:
    """Stand in for EIA correcting one hour in the newest file."""
    store = SnapshotStore(paths.snapshots, paths.manifest)
    header, first, *rest = store.read(store.state(partition.key).latest).splitlines(keepends=True)
    cells = first.split(b",")
    demand = header.replace(b'"', b"").split(b",").index(b"Demand (MW)")
    cells[demand] = str(int(cells[demand]) + 1).encode()
    store.record_content(
        partition.key,
        partition.url,
        b"".join([header, b",".join(cells), *rest]),
        source_sha256="benchmark",
        source_bytes=0,
        etag=None,
        last_modified=None,
        fetched_at=datetime.now(UTC),
    )


def _ingestion(paths: Paths, partitions: list[Partition], download: bool) -> list[tuple[str, str]]:
    results = []
    if download:
        fresh = Paths(paths.root / "fresh")
        record = pipeline.run(fresh, partitions)
        fetch = next(step for step in record.steps if step.name == "fetch")
        results.append((f"Download {len(partitions)} files, 4 at a time", f"{fetch.seconds:.1f} s"))
        shutil.rmtree(fresh.root)

    rebuilds = [pipeline.run(paths, partitions, offline=True, rebuild=True) for _ in range(3)]
    load = statistics.median(
        next(step.seconds for step in record.steps if step.name == "load") for record in rebuilds
    )
    total = statistics.median(sum(step.seconds for step in record.steps) for record in rebuilds)
    with duckdb.connect(str(paths.warehouse), read_only=True) as connection:
        ((rows,),) = connection.execute("SELECT count(*) FROM observation").fetchall()
    results += [
        (
            f"Parse, check and load {rows:,} observations",
            f"{load:.1f} s ({rows / load:,.0f} per second)",
        ),
        ("Whole pipeline from stored files", f"{total:.1f} s"),
    ]

    newest = max(
        (item for item in partitions if item.key.startswith("balance")), key=lambda item: item.name
    )
    _revise_one_value(paths, newest)
    seconds = _timed(lambda: pipeline.run(paths, partitions, offline=True))
    results.append(("Whole pipeline after one file changed", f"{seconds:.1f} s"))
    seconds = _timed(lambda: pipeline.run(paths, partitions, offline=True))
    results.append(("Run with nothing new, without network", f"{seconds:.2f} s"))
    return results


@contextmanager
def _served(paths: Paths) -> Iterator[httpx.Client]:
    server = uvicorn.Server(uvicorn.Config(create_app(paths), port=0, log_level="error"))
    thread = threading.Thread(target=server.run)
    thread.start()
    while not server.started:
        time.sleep(0.01)
    port = server.servers[0].sockets[0].getsockname()[1]
    try:
        with httpx.Client(base_url=f"http://127.0.0.1:{port}") as client:
            yield client
    finally:
        server.should_exit = True
        thread.join()


def _queries(paths: Paths) -> list[tuple[str, str, str]]:
    results = []
    with _served(paths) as client:
        client.get("/api/meta")
        for label, path in QUERIES.items():
            times = [
                _timed(lambda path=path: client.get(f"/api/{path}").raise_for_status())
                for _ in range(REPEATS)
            ]
            p95 = statistics.quantiles(times, n=20)[-1]
            results.append(
                (label, f"{statistics.median(times) * 1000:.0f} ms", f"{p95 * 1000:.0f} ms")
            )
    return results


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--data", type=Path, default=default_data_dir())
    parser.add_argument("--download", action="store_true")
    arguments = parser.parse_args()
    logging.disable()
    partitions = catalogue(pipeline.today())

    with tempfile.TemporaryDirectory() as temporary:
        paths = Paths(Path(temporary) / "data")
        shutil.copytree(arguments.data, paths.root)
        ingestion = _ingestion(paths, partitions, arguments.download)
        queries = _queries(paths)

    print(f"{_machine()}. Python {platform.python_version()}, DuckDB {duckdb.__version__}.")
    load = os.getloadavg()[0]
    print(f"{date.today():%-d %B %Y}. Load average at the end: {load:.0f}.\n")
    print("| Ingestion | Time |\n| --- | --- |")
    print("\n".join(f"| {label} | {value} |" for label, value in ingestion))
    print(f"\n| Query, {REPEATS} times over HTTP | Median | 95th percentile |\n| --- | --- | --- |")
    print("\n".join(f"| {label} | {median} | {p95} |" for label, median, p95 in queries))


if __name__ == "__main__":
    main()
