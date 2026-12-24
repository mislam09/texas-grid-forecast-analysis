from dataclasses import replace
from datetime import UTC, date, datetime, timedelta

import httpx
import pytest

from texas_grid.config import Paths
from texas_grid.download import Outcome, fetch, fetch_all
from texas_grid.snapshots import CorruptSnapshot, SnapshotStore

FILE = "EIA930_BALANCE_2024_Jul_Dec.csv"
KEY = "balance/2024H2"
LATER = "Wed, 01 Jan 2025 12:00:00 GMT"


@pytest.fixture
def paths(tmp_path) -> Paths:
    return Paths(tmp_path)


@pytest.fixture
def store(paths) -> SnapshotStore:
    return SnapshotStore(paths.snapshots, paths.manifest)


@pytest.fixture
def client():
    with httpx.Client(headers={"Accept-Encoding": "gzip"}) as client:
        yield client


@pytest.fixture
def partition(source):
    return next(item for item in source.partitions() if item.key == KEY)


def get(client, store, partition, **options):
    return fetch(client, store, partition, backoff=0.001, **options)


def test_only_our_balancing_authority_is_kept_byte_for_byte(client, store, partition, source):
    result = get(client, store, partition)
    assert (result.outcome, result.attempts) == (Outcome.CHANGED, 1)
    content = store.read(store.state(KEY).latest)
    original = source.files[FILE].splitlines(keepends=True)
    assert content == b"".join(original[:1] + [x for x in original if x.startswith(b"ERCO,")])
    assert any(line.startswith(b"CISO,") for line in original)


def test_unmodified_file_is_not_sent_again(client, store, partition):
    get(client, store, partition)
    result = get(client, store, partition, recheck=True)
    assert (result.outcome, result.bytes_received) == (Outcome.NOT_MODIFIED, 0)


def test_new_date_with_the_same_content_is_not_a_change(client, store, partition, source):
    """EIA writes all files again each morning, most of them unchanged."""
    get(client, store, partition)
    before = store.fingerprint()
    source.put(FILE, source.files[FILE], LATER)
    assert get(client, store, partition, recheck=True).outcome is Outcome.SAME_CONTENT
    assert store.fingerprint() == before
    assert get(client, store, partition, recheck=True).outcome is Outcome.NOT_MODIFIED


def test_change_in_another_authority_is_not_a_change_for_us(client, store, partition, source):
    get(client, store, partition)
    text = source.files[FILE].decode()
    line = next(line for line in text.splitlines() if line.startswith("CISO,"))
    source.edit(FILE, line + "\n", line.replace("CISO", "PJM") + "\n", LATER)
    assert get(client, store, partition, recheck=True).outcome is Outcome.SAME_CONTENT


@pytest.mark.parametrize("fault", ["cut", "cut silently", "503", "429"])
def test_transient_failure_is_retried_until_the_file_is_whole(
    client, store, partition, source, fault
):
    source.faults[FILE] = [fault, fault]
    result = get(client, store, partition)
    assert (result.outcome, result.attempts) == (Outcome.CHANGED, 3)
    assert store.state(KEY).latest.lines == 986


@pytest.mark.parametrize("fault", ["cut", "cut silently"])
def test_incomplete_file_never_replaces_a_good_one(client, store, partition, source, fault):
    get(client, store, partition)
    good = store.state(KEY).latest
    source.put(FILE, source.files[FILE], LATER)
    source.faults[FILE] = [fault] * 4
    result = get(client, store, partition, recheck=True)
    assert (result.outcome, result.attempts) == (Outcome.FAILED, 4)
    assert store.state(KEY).latest == good
    assert store.state(KEY).last_modified != LATER


def test_missing_file_fails_at_once(client, store, partition, source):
    source.faults[FILE] = ["404"]
    result = get(client, store, partition)
    assert (result.outcome, result.attempts) == (Outcome.FAILED, 1)
    assert "404" in result.error


def test_file_of_a_half_year_that_has_just_begun_may_be_missing(client, store, partition, source):
    today = datetime.now(UTC).date()
    source.faults[FILE] = ["404", "404"]
    begun = replace(partition, first_day=today - timedelta(days=2), last_day=today)
    assert get(client, store, begun).outcome is Outcome.NOT_PUBLISHED
    overdue = replace(partition, first_day=today - timedelta(days=8), last_day=today)
    assert get(client, store, overdue).outcome is Outcome.FAILED


def test_one_failure_does_not_stop_the_others(store, source):
    source.faults[FILE] = ["500"] * 4
    results = {x.partition.key: x.outcome for x in fetch_all(store, source.partitions(), backoff=0)}
    assert results.pop(KEY) is Outcome.FAILED
    assert set(results.values()) == {Outcome.CHANGED}


def test_a_station_file_that_cannot_be_decoded_does_not_stop_the_others(store, source):
    name = "USW00023023.csv"
    source.put(name, source.files[name][:-1] + b"\xe9\n", LATER)
    results = {x.partition.key: x for x in fetch_all(store, source.partitions(), backoff=0)}
    failed = results.pop("weather/USW00023023")
    assert (failed.outcome, failed.attempts) == (Outcome.FAILED, 1)
    assert "cannot be read" in failed.error
    assert {result.outcome for result in results.values()} == {Outcome.CHANGED}


def test_old_files_are_left_alone_until_a_check_is_due(client, store, source):
    partition = next(item for item in source.partitions() if item.key == "balance/2018H1")
    get(client, store, partition)
    assert get(client, store, partition).outcome is Outcome.DEFERRED
    state = store.state(partition.key)
    state.verified_at = (datetime.now(UTC) - timedelta(days=31)).isoformat()
    assert get(client, store, partition).outcome is Outcome.NOT_MODIFIED
    assert source.requests["EIA930_BALANCE_2018_Jan_Jun.csv"] == 2


def test_open_period_is_always_asked_for(client, store, partition):
    today = datetime.now(UTC).date()
    open_partition = type(partition)(
        partition.dataset, partition.name, partition.url, date(today.year, 1, 1), today
    )
    get(client, store, open_partition)
    assert get(client, store, open_partition).outcome is Outcome.NOT_MODIFIED


def test_manifest_survives_a_restart(client, store, paths, partition):
    get(client, store, partition)
    again = SnapshotStore(paths.snapshots, paths.manifest)
    assert again.state(KEY) == store.state(KEY)
    assert again.fingerprint() == store.fingerprint()


def test_damaged_slice_is_noticed(client, store, paths, partition):
    get(client, store, partition)
    snapshot = store.state(KEY).latest
    file = paths.snapshots / snapshot.path
    file.write_bytes(file.read_bytes()[:-20])
    with pytest.raises(CorruptSnapshot):
        store.read(snapshot)
