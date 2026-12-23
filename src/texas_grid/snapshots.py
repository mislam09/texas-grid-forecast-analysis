"""Content-addressed store of source slices, with a manifest that is the pipeline's memory.

A slice is the header plus the ERCOT lines of one source file, byte for byte. The database is
derived from the slices alone, so it can be rebuilt without the network, and earlier versions
of a file stay available after EIA overwrites it.
"""

import gzip
import hashlib
import json
import os
import tempfile
import threading
import zlib
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime
from pathlib import Path

MANIFEST_VERSION = 1


class DamagedManifest(Exception):
    """The manifest cannot be read, so it is not known which slices are held."""


class CorruptSnapshot(Exception):
    """A stored slice no longer matches the checksum in the manifest."""


@dataclass(frozen=True)
class Snapshot:
    sequence: int
    sha256: str
    source_sha256: str
    source_bytes: int
    lines: int
    fetched_at: str
    path: str
    accepted: bool = False
    """Load this version even if it lacks many values of the one before."""


@dataclass
class PartitionState:
    """What is known about one remote file, last known to be current at `verified_at`."""

    url: str
    etag: str | None = None
    last_modified: str | None = None
    verified_at: str | None = None
    snapshots: list[Snapshot] = field(default_factory=list)

    @property
    def latest(self) -> Snapshot | None:
        return self.snapshots[-1] if self.snapshots else None


def write_atomically(path: Path, content: bytes) -> None:
    """Replace `path` in one step so that a reader or a crash never sees half a file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


class SnapshotStore:
    """Thread-safe: downloads run in parallel and record their results here."""

    def __init__(self, root: Path, manifest: Path) -> None:
        self._root = root
        self._manifest = manifest
        self._lock = threading.Lock()
        self._partitions = self._read_manifest()

    def _read_manifest(self) -> dict[str, PartitionState]:
        if not self._manifest.exists():
            return {}
        try:
            document = json.loads(self._manifest.read_text())
            if document["version"] != MANIFEST_VERSION:
                raise ValueError(f"version {document['version']} is not supported")
            return {
                key: PartitionState(
                    **{**entry, "snapshots": [Snapshot(**item) for item in entry["snapshots"]]}
                )
                for key, entry in document["partitions"].items()
            }
        except (ValueError, KeyError, TypeError, AttributeError) as error:
            raise DamagedManifest(
                f"{self._manifest} cannot be read ({type(error).__name__}: {error}). It lists the"
                " stored versions of every file. Restore it from a copy, or move"
                f" {self._manifest.parent} away and run again to download everything."
            ) from error

    def _save(self) -> None:
        document = {
            "version": MANIFEST_VERSION,
            "partitions": {key: asdict(self._partitions[key]) for key in sorted(self._partitions)},
        }
        write_atomically(self._manifest, (json.dumps(document, indent=1) + "\n").encode())

    def keys(self) -> list[str]:
        return sorted(self._partitions)

    def state(self, key: str) -> PartitionState | None:
        return self._partitions.get(key)

    def accept(self, key: str) -> None:
        """Take the latest slice as it is, however much it lacks. A rebuild will do the same."""
        with self._lock:
            state = self._partitions[key]
            state.snapshots[-1] = replace(state.snapshots[-1], accepted=True)
            self._save()

    def record_check(self, key: str, checked_at: datetime) -> None:
        """Note that the server has nothing newer than the latest slice."""
        with self._lock:
            self._partitions[key].verified_at = checked_at.isoformat()
            self._save()

    def record_content(
        self,
        key: str,
        url: str,
        content: bytes,
        *,
        source_sha256: str,
        source_bytes: int,
        etag: str | None,
        last_modified: str | None,
        fetched_at: datetime,
    ) -> bool:
        """Store `content` if it differs from the latest slice. Return whether it did.

        A latest slice that was lost or damaged on disk is written again.
        """
        digest = hashlib.sha256(content).hexdigest()
        packed = gzip.compress(content, mtime=0)
        with self._lock:
            state = self._partitions.setdefault(key, PartitionState(url))
            changed = state.latest is None or state.latest.sha256 != digest
            if not changed and not self.is_intact(state.latest):
                write_atomically(self._root / state.latest.path, packed)
            if changed:
                sequence = len(state.snapshots) + 1
                relative = f"{key}/{sequence:04d}-{digest[:12]}.csv.gz"
                write_atomically(self._root / relative, packed)
                state.snapshots.append(
                    Snapshot(
                        sequence=sequence,
                        sha256=digest,
                        source_sha256=source_sha256,
                        source_bytes=source_bytes,
                        lines=content.count(b"\n"),
                        fetched_at=fetched_at.isoformat(),
                        path=relative,
                    )
                )
            state.url = url
            state.etag = etag
            state.last_modified = last_modified
            state.verified_at = fetched_at.isoformat()
            self._save()
        return changed

    def read(self, snapshot: Snapshot) -> bytes:
        try:
            content = gzip.decompress((self._root / snapshot.path).read_bytes())
        except (OSError, EOFError, zlib.error) as error:
            raise CorruptSnapshot(f"{snapshot.path}: {error}") from error
        if hashlib.sha256(content).hexdigest() != snapshot.sha256:
            raise CorruptSnapshot(f"{snapshot.path}: checksum does not match the manifest")
        return content

    def is_intact(self, snapshot: Snapshot) -> bool:
        try:
            self.read(snapshot)
        except CorruptSnapshot:
            return False
        return True

    def fingerprint(self) -> str:
        """Identifies the exact set of slices held, in order, and which of them were accepted."""
        digest = hashlib.sha256()
        for key in self.keys():
            for snapshot in self._partitions[key].snapshots:
                entry = f"{key}:{snapshot.sequence}:{snapshot.sha256}:{snapshot.accepted}\n"
                digest.update(entry.encode())
        return digest.hexdigest()
