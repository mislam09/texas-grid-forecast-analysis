"""A local copy of the two data sources, with faults that can be switched on."""

import gzip
import hashlib
import shutil
import threading
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import duckdb
import pytest

from texas_grid import pipeline
from texas_grid.config import Paths
from texas_grid.download import slice_eia, slice_weather
from texas_grid.snapshots import SnapshotStore
from texas_grid.sources import Dataset, Partition, catalogue

SAMPLE = Path(__file__).parent / "fixtures"
TODAY = date(2024, 12, 31)


@dataclass
class Source:
    """Serves files the way EIA does: gzip on request, If-Modified-Since honoured, ETag ignored."""

    files: dict[str, bytes] = field(default_factory=dict)
    modified: dict[str, str] = field(default_factory=dict)
    faults: dict[str, list[str]] = field(default_factory=dict)
    """Per file, what goes wrong on the next requests: a status code, 'cut' or 'cut silently'."""
    requests: Counter[str] = field(default_factory=Counter)
    base: str = ""

    def put(self, name: str, content: bytes, modified: str) -> None:
        self.files[name] = content
        self.modified[name] = modified

    def edit(self, name: str, old: str, new: str, modified: str) -> None:
        text = self.files[name].decode()
        assert text.count(old) == 1, f"{old!r} occurs {text.count(old)} times"
        self.put(name, text.replace(old, new).encode(), modified)

    def partitions(self) -> list[Partition]:
        return [
            partition
            for partition in catalogue(TODAY, eia_base=self.base, noaa_base=self.base)
            if partition.url.rsplit("/", 1)[1] in self.files
        ]


def _handler(source: Source) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            name = self.path.lstrip("/")
            source.requests[name] += 1
            pending = source.faults.get(name, [])
            fault = pending.pop(0) if pending else None
            if fault and fault.isdigit():
                self.send_error(int(fault))
                return
            if name not in source.files:
                self.send_error(404)
                return
            if self.headers.get("If-Modified-Since") == source.modified[name]:
                self.send_response(304)
                self.end_headers()
                return
            body = source.files[name]
            self.send_response(200)
            self.send_header("Last-Modified", source.modified[name])
            self.send_header("ETag", f'"{hashlib.md5(body).hexdigest()}"')
            if fault == "cut silently":
                # No length and no compression: nothing tells the client that the end is missing.
                self.end_headers()
                self.wfile.write(body[: len(body) * 2 // 3])
                return
            body = gzip.compress(body, compresslevel=1)
            self.send_header("Content-Encoding", "gzip")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body[: len(body) // 2] if fault == "cut" else body)

        def log_message(self, *_: object) -> None:
            pass

    return Handler


@pytest.fixture
def source() -> Iterator[Source]:
    source = Source()
    for path in SAMPLE.glob("*.csv"):
        source.put(path.name, path.read_bytes(), "Tue, 31 Dec 2024 12:00:00 GMT")
    server = ThreadingHTTPServer(("127.0.0.1", 0), _handler(source))
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
    thread.start()
    source.base = f"http://127.0.0.1:{server.server_port}"
    yield source
    server.shutdown()
    thread.join()
    server.server_close()


def run(paths: Paths, source: Source, **options: object) -> pipeline.RunRecord:
    return pipeline.run(paths, source.partitions(), backoff=0.001, **options)


@pytest.fixture(scope="session")
def _built(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The sample, loaded once. Tests get their own copy or open it read-only."""
    root = tmp_path_factory.mktemp("built")
    paths = Paths(root)
    store = SnapshotStore(paths.snapshots, paths.manifest)
    partitions = [
        partition
        for partition in catalogue(TODAY)
        if (SAMPLE / partition.url.rsplit("/", 1)[1]).exists()
    ]
    for partition in partitions:
        body = (SAMPLE / partition.url.rsplit("/", 1)[1]).read_bytes()
        cut = slice_weather if partition.dataset is Dataset.WEATHER else slice_eia
        store.record_content(
            partition.key,
            partition.url,
            cut(iter(body.splitlines(keepends=True))),
            source_sha256=hashlib.sha256(body).hexdigest(),
            source_bytes=len(body),
            etag=None,
            last_modified=None,
            fetched_at=datetime(2024, 12, 31, tzinfo=UTC),
        )
    record = pipeline.run(paths, partitions, offline=True)
    assert record.status == "succeeded"
    return root


@pytest.fixture
def built(_built: Path, tmp_path: Path) -> Paths:
    """A private copy of the loaded sample."""
    shutil.copytree(_built, tmp_path / "data")
    return Paths(tmp_path / "data")


@pytest.fixture
def published(_built: Path) -> Iterator[duckdb.DuckDBPyConnection]:
    with duckdb.connect(str(Paths(_built).published), read_only=True) as connection:
        yield connection


def as_written_by_0_1_0(paths: Paths) -> None:
    """Take from the results what that version did not write yet."""
    with duckdb.connect(str(paths.published)) as connection:
        connection.execute("ALTER TABLE anomaly_event DROP COLUMN temperature_known")
        connection.execute(
            "CREATE OR REPLACE TABLE publication AS"
            " SELECT published_at, first_day, last_day FROM publication"
        )
