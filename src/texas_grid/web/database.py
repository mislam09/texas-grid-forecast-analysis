"""Read access to the published file, which the pipeline replaces while the application runs."""

import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import duckdb

from texas_grid.publish import require_version


class NotPublished(Exception):
    """The pipeline has not produced results yet."""


class PublishedDatabase:
    """One connection, reopened when the file is replaced. `code` identifies the version of the
    program; results of another version are refused with OtherVersion.

    Requests take turns. DuckDB shares one instance per path within a process, so the old file has
    to be closed before the new one can be opened, and that must not happen under a running query.
    """

    def __init__(self, path: Path, code: str) -> None:
        self._path = path
        self._code = code
        self._lock = threading.Lock()
        self._connection: duckdb.DuckDBPyConnection | None = None
        self._version: tuple[int, int] | None = None

    @contextmanager
    def connection(self) -> Iterator[duckdb.DuckDBPyConnection]:
        with self._lock:
            yield self._current()

    def _current(self) -> duckdb.DuckDBPyConnection:
        try:
            status = self._path.stat()
        except FileNotFoundError as error:
            raise NotPublished(f"no results at {self._path}") from error
        version = (status.st_ino, status.st_mtime_ns)
        if self._connection is None or version != self._version:
            self._close()
            self._connection = duckdb.connect(str(self._path), read_only=True)
            try:
                require_version(self._connection, self._code)
            except BaseException:
                self._close()
                raise
            self._version = version
        return self._connection

    def _close(self) -> None:
        if self._connection is not None:
            self._connection.close()
            self._connection = None

    def close(self) -> None:
        with self._lock:
            self._close()
