import hashlib
import shutil
from datetime import date
from pathlib import Path

import duckdb
import pytest
from conftest import run

from texas_grid import model, pipeline, schemas, warehouse
from texas_grid.config import Paths
from texas_grid.publish import TABLES

FILE = "EIA930_BALANCE_2024_Jul_Dec.csv"
ZONES = "EIA930_SUBREGION_2024_Jul_Dec.csv"
SCHEMA_CHECK = "SELECT result FROM quality_check WHERE check_id = 'schema'"
LATER = "Wed, 01 Jan 2025 12:00:00 GMT"
LATER_STILL = "Thu, 02 Jan 2025 12:00:00 GMT"


@pytest.fixture
def paths(tmp_path) -> Paths:
    return Paths(tmp_path / "data")


def contents(paths: Paths, skip: tuple[str, ...] = ()) -> dict[str, str]:
    """A digest of every published table, independent of row order."""
    digests = {}
    with duckdb.connect(str(paths.published), read_only=True) as connection:
        for table in TABLES:
            if table not in skip:
                rows = connection.execute(f"FROM {table}").fetchall()
                text = "\n".join(sorted(map(repr, rows)))
                digests[table] = hashlib.sha256(text.encode()).hexdigest()
    return digests


def query(paths: Paths, sql: str) -> list[tuple]:
    with duckdb.connect(str(paths.published), read_only=True) as connection:
        return connection.execute(sql).fetchall()


def statuses(record: pipeline.RunRecord) -> dict[str, str]:
    return {step.name: step.status for step in record.steps}


def first_demand(source) -> tuple[str, str]:
    """The line of 1 October 2024, hour 1, and the same line with 1,234 MW more demand."""
    line = next(
        line
        for line in source.files[FILE].decode().splitlines()
        if line.startswith("ERCO,10/01/2024,1,")
    )
    cells = line.split(",")
    demand = cells[6]
    cells[6] = str(int(demand) + 1234)
    return line, ",".join(cells)


def test_second_run_does_nothing(paths, source):
    first = run(paths, source)
    assert first.status == "succeeded"
    assert first.did_work
    before = paths.published.stat()
    second = run(paths, source)
    assert second.status == "succeeded"
    assert not second.did_work
    assert set(statuses(second).values()) == {"succeeded", "skipped"}
    assert statuses(second)["fetch"] == "succeeded"
    after = paths.published.stat()
    assert (after.st_ino, after.st_mtime_ns) == (before.st_ino, before.st_mtime_ns)


def test_revised_value_is_replaced_and_remembered(paths, source):
    run(paths, source)
    old, new = first_demand(source)
    source.edit(FILE, old, new, LATER)
    record = run(paths, source, recheck=True)
    assert "1 files loaded" in next(step.detail for step in record.steps if step.name == "load")
    ((series, before, after, kind),) = query(
        paths, "SELECT series, old_value, new_value, kind FROM revision"
    )
    assert (series, kind, after - before) == ("demand", "corrected", 1234)
    ((stored,),) = query(
        paths, "SELECT demand_total FROM hour_fact WHERE utc_end = '2024-10-01 06:00'"
    )
    assert stored == after


def test_withdrawn_and_filled_values_are_told_apart(paths, source):
    run(paths, source)
    old, _ = first_demand(source)
    cells = old.split(",")
    blank = ",".join([*cells[:6], "", *cells[7:]])
    source.edit(FILE, old, blank, LATER)
    run(paths, source, recheck=True)
    source.edit(FILE, blank, old, LATER_STILL)
    run(paths, source, recheck=True)
    demand = float(cells[6])
    assert query(
        paths, "SELECT sequence, old_value, new_value, kind FROM revision ORDER BY sequence"
    ) == [(2, demand, None, "withdrawn"), (3, None, demand, "filled")]


def cut_short(content: bytes, days: int) -> bytes:
    """The file without its last days, as EIA might serve it while writing it again."""
    lines = content.splitlines(keepends=True)
    ours = [line for line in lines if line.startswith(b"ERCO,")]
    dropped = set(ours[-24 * days :])
    return b"".join(line for line in lines if line not in dropped)


def test_a_version_that_lacks_many_hours_is_refused_until_accepted(paths, source, tmp_path):
    whole = source.files[FILE]
    run(paths, source)
    before = contents(paths, ("drift", "quality_check"))
    source.put(FILE, cut_short(whole, days=20), LATER)
    record = run(paths, source, recheck=True)
    assert record.status == "partial"
    assert "balance/2024H2" in record.problems[0]
    assert "480" in record.problems[0]
    assert contents(paths, ("drift", "quality_check")) == before
    assert query(paths, SCHEMA_CHECK) == [("fail",)]
    # It is still refused, and still said, when nothing new arrives or the tables are rebuilt.
    assert run(paths, source).status == "partial"
    assert run(paths, source, offline=True, rebuild=True).status == "partial"
    assert contents(paths, ("drift", "quality_check")) == before

    assert run(paths, source, accept=["balance/2024H2"]).status == "succeeded"
    # The file is loaded, so nothing may say any longer that it was refused.
    assert query(paths, SCHEMA_CHECK) == [("pass",)]
    accepted = contents(paths)
    # The decision is stored with the file, so that a rebuild makes it too.
    assert run(paths, source, offline=True, rebuild=True).status == "succeeded"
    assert contents(paths) == accepted
    last_day = "SELECT max(operating_day) FROM hour_fact WHERE demand_total IS NOT NULL"
    assert query(paths, last_day) == [(date(2024, 10, 22),)]
    assert query(paths, "SELECT DISTINCT kind FROM revision") == [("withdrawn",)]

    source.put(FILE, whole, LATER_STILL)
    assert run(paths, source, recheck=True).status == "succeeded"
    assert query(paths, last_day) == [(date(2024, 11, 10),)]
    # Values that come back are on record like those that went.
    ((withdrawn, returned, same),) = query(
        paths,
        """SELECT count(*) FILTER (kind = 'withdrawn'), count(*) FILTER (kind = 'filled'),
                  count(DISTINCT coalesce(old_value, new_value) || series || ts)
        FROM revision""",
    )
    assert withdrawn == returned == same > 480
    incremental = contents(paths)
    run(paths, source, offline=True, rebuild=True)
    assert contents(paths) == incremental


def test_a_refused_version_is_passed_over_once_the_file_is_whole_again(paths, source):
    whole = source.files[FILE]
    run(paths, source)
    source.put(FILE, cut_short(whole, days=20), LATER)
    run(paths, source, recheck=True)
    source.put(FILE, whole, LATER_STILL)
    assert run(paths, source, recheck=True).status == "succeeded"
    assert query(paths, "SELECT count(*) FROM revision") == [(0,)]
    assert query(paths, SCHEMA_CHECK) == [("pass",)]


def test_two_withdrawn_days_are_a_revision(paths, source):
    whole = source.files[FILE]
    run(paths, source)
    source.put(FILE, cut_short(whole, days=2), LATER)
    assert run(paths, source, recheck=True).status == "succeeded"
    assert query(paths, "SELECT count(*) FROM revision WHERE series = 'demand'") == [(48,)]


def test_a_fuel_that_moves_to_another_column_is_a_revision(paths, source):
    """EIA has renamed and split fuels before. That is not a sign of a broken file."""
    run(paths, source)
    text = source.files[FILE].decode()
    header, *lines = text.splitlines()
    column = header.replace('"', "").split(",").index("Net Generation (MW) from Coal")
    moved = []
    for line in lines:
        cells = line.split(",")
        if cells[0] == "ERCO":
            cells[column] = ""
        moved.append(",".join(cells))
    source.put(FILE, "\n".join([header, *moved, ""]).encode(), LATER)
    assert run(paths, source, recheck=True).status == "succeeded"
    assert query(paths, "SELECT DISTINCT series, kind FROM revision") == [("gen_coal", "withdrawn")]


def test_hours_that_are_only_new_are_not_revisions(paths, source):
    whole = source.files[FILE]
    lines = whole.splitlines(keepends=True)
    source.put(FILE, b"".join(lines[:-24]), "Mon, 30 Dec 2024 12:00:00 GMT")
    run(paths, source)
    source.put(FILE, whole, LATER)
    run(paths, source, recheck=True)
    assert query(paths, "SELECT count(*) FROM revision") == [(0,)]


def test_hours_that_were_listed_without_a_value_are_not_revisions(paths, source):
    """EIA lists the newest day with its forecast before it has the measurements."""
    whole = source.files[FILE]
    lines = whole.decode().splitlines(keepends=True)
    blank = [",".join([*(cells := line.split(","))[:6], "", *cells[7:]]) for line in lines[-24:]]
    source.put(FILE, "".join([*lines[:-24], *blank]).encode(), "Mon, 30 Dec 2024 12:00:00 GMT")
    run(paths, source)
    listed = "FROM hour_fact WHERE demand_total IS NULL AND forecast IS NOT NULL"
    ((before,),) = query(paths, f"SELECT count(*) {listed}")
    source.put(FILE, whole, LATER)
    run(paths, source, recheck=True)
    ((after,),) = query(paths, f"SELECT count(*) {listed}")
    assert before - after == 24
    assert query(paths, "SELECT count(*) FROM revision") == [(0,)]


def test_rebuild_and_fresh_start_give_the_same_tables(paths, source, tmp_path):
    run(paths, source)
    old, new = first_demand(source)
    source.edit(FILE, old, new, LATER)
    run(paths, source, recheck=True)
    incremental = contents(paths)

    record = run(paths, source, offline=True, rebuild=True)
    assert set(statuses(record).values()) == {"succeeded"}
    assert contents(paths) == incremental

    fresh = Paths(tmp_path / "fresh")
    run(fresh, source)
    history = ("revision", "loaded_snapshot")
    assert contents(fresh, history) == {
        table: digest for table, digest in incremental.items() if table not in history
    }


@pytest.fixture
def stricter_parser(monkeypatch):
    """What an upgrade does: a parsing rule changes, and with it the fingerprint of the code."""

    def upgrade():
        monkeypatch.setitem(schemas.PLAUSIBLE_RANGE_MW, "interchange", (-500, 500))
        monkeypatch.setattr(pipeline, "code_fingerprint", lambda: "after the upgrade")

    return upgrade


REJECTED = "SELECT count(*) FROM quarantine WHERE series = 'interchange'"


def warehouse_query(paths: Paths, sql: str) -> list[tuple]:
    with duckdb.connect(str(paths.warehouse), read_only=True) as connection:
        return connection.execute(sql).fetchall()


def test_a_changed_parsing_rule_reaches_files_already_loaded(paths, source, stricter_parser):
    run(paths, source)
    old, new = first_demand(source)
    source.edit(FILE, old, new, LATER)
    run(paths, source, recheck=True)
    assert warehouse_query(paths, REJECTED) == [(0,)]

    stricter_parser()
    record = run(paths, source, offline=True)
    assert "12 files loaded" in next(step.detail for step in record.steps if step.name == "load")
    assert warehouse_query(paths, REJECTED)[0][0] > 0
    ordinary = contents(paths)
    run(paths, source, offline=True, rebuild=True)
    assert contents(paths) == ordinary
    assert not run(paths, source, offline=True).did_work


def test_an_upgrade_also_reaches_files_outside_the_chosen_period(paths, source, stricter_parser):
    run(paths, source)
    stricter_parser()
    recent = [item for item in source.partitions() if item.first_day.year == 2024]
    pipeline.run(paths, recent, offline=True)
    ordinary = contents(paths)
    run(paths, source, offline=True, rebuild=True)
    assert contents(paths) == ordinary


def test_an_upgrade_keeps_the_values_of_a_file_it_cannot_read_again(paths, source, stricter_parser):
    run(paths, source)
    (slice_,) = (paths.snapshots / "balance" / "2024H2").iterdir()
    slice_.unlink()
    stricter_parser()
    record = run(paths, source, offline=True)
    assert record.status == "partial"
    assert "balance/2024H2" in record.problems[0]
    assert query(paths, "SELECT max(operating_day) FROM hour_fact WHERE demand_total > 0") == [
        (date(2024, 11, 10),)
    ]


def test_a_file_repaired_after_an_upgrade_reaches_the_results(paths, source, stricter_parser):
    """The version of the file is the same as before. Only the rules that parsed it differ."""
    run(paths, source)
    (slice_,) = (paths.snapshots / "balance" / "2024H2").iterdir()
    good = slice_.read_bytes()
    slice_.write_bytes(good[:100])
    stricter_parser()
    assert run(paths, source, offline=True).status == "partial"

    slice_.write_bytes(good)
    assert run(paths, source, offline=True).status == "succeeded"
    ordinary = contents(paths)
    run(paths, source, offline=True, rebuild=True)
    assert contents(paths) == ordinary


def stored_version(paths: Paths, number: int) -> Path:
    (file,) = (paths.snapshots / "balance" / "2024H2").glob(f"{number:04d}-*")
    return file


@pytest.mark.parametrize("damaged", [1, 2, 3])
def test_an_upgrade_keeps_revisions_while_a_stored_version_is_damaged(
    paths, source, stricter_parser, damaged
):
    run(paths, source)
    old, new = first_demand(source)
    source.edit(FILE, old, new, LATER)
    run(paths, source, recheck=True)
    source.edit(FILE, new, old, LATER_STILL)
    run(paths, source, recheck=True)
    revisions = query(paths, "FROM revision ORDER BY sequence")
    assert len(revisions) == 2

    file = stored_version(paths, damaged)
    good = file.read_bytes()
    file.write_bytes(good[:100])
    stricter_parser()
    for _ in range(2):
        record = run(paths, source, offline=True)
        assert record.status == "partial"
        assert file.name in record.problems[0]
        assert query(paths, "FROM revision ORDER BY sequence") == revisions

    file.write_bytes(good)
    assert run(paths, source, offline=True).status == "succeeded"
    assert query(paths, "FROM revision ORDER BY sequence") == revisions
    ordinary = contents(paths)
    run(paths, source, offline=True, rebuild=True)
    assert contents(paths) == ordinary


def test_an_upgrade_does_not_load_a_refused_version_when_the_one_before_is_damaged(
    paths, source, stricter_parser
):
    run(paths, source)
    source.put(FILE, cut_short(source.files[FILE], days=20), LATER)
    assert run(paths, source, recheck=True).status == "partial"
    file = stored_version(paths, 1)
    good = file.read_bytes()
    file.write_bytes(good[:100])
    stricter_parser()
    last_day = "SELECT max(operating_day) FROM hour_fact WHERE demand_total IS NOT NULL"
    for content in (good[:100], good):
        file.write_bytes(content)
        assert run(paths, source, offline=True).status == "partial"
        assert query(paths, last_day) == [(date(2024, 11, 10),)]
        assert query(paths, SCHEMA_CHECK) == [("fail",)]


def test_a_rebuild_goes_on_without_an_older_version_that_is_lost(paths, source, stricter_parser):
    run(paths, source)
    old, new = first_demand(source)
    source.edit(FILE, old, new, LATER)
    run(paths, source, recheck=True)
    stored_version(paths, 1).unlink()
    stricter_parser()
    record = run(paths, source, offline=True)
    assert record.status == "partial"
    assert "--rebuild" in record.problems[0]
    assert run(paths, source, offline=True, rebuild=True).status == "succeeded"
    assert query(paths, "SELECT count(*) FROM revision") == [(0,)]
    assert not run(paths, source, offline=True).did_work


def test_every_source_file_of_the_package_counts_as_code(tmp_path, monkeypatch):
    """Including the parser, the layouts and the SQL that applies a file to the tables."""
    root = shutil.copytree(Path(pipeline.__file__).parent, tmp_path / "texas_grid")
    monkeypatch.setattr(pipeline.resources, "files", lambda _: root)
    seen = {pipeline.code_fingerprint.__wrapped__()}
    for name in (
        "schemas.py",
        "parse.py",
        "sql/01_apply_snapshot.sql",
        "reference/known_events.csv",
    ):
        with (root / name).open("a") as file:
            file.write("\n")
        seen.add(pipeline.code_fingerprint.__wrapped__())
    assert len(seen) == 5


def test_interrupted_load_changes_nothing_visible_and_resumes(paths, source, monkeypatch):
    apply = warehouse._apply
    loaded = []

    def fail_on_third(connection, partition, *arguments):
        apply(connection, partition, *arguments)
        loaded.append(partition.key)
        if len(loaded) == 3:
            raise KeyboardInterrupt

    monkeypatch.setattr(warehouse, "_apply", fail_on_third)
    with pytest.raises(KeyboardInterrupt):
        run(paths, source)
    assert not paths.published.exists()
    monkeypatch.setattr(warehouse, "_apply", apply)

    record = run(paths, source)
    # The third file was rolled back with its transaction, so two of eleven are not repeated.
    assert "9 files loaded" in next(step.detail for step in record.steps if step.name == "load")
    with duckdb.connect(str(paths.warehouse), read_only=True) as connection:
        runs = connection.execute("SELECT status FROM pipeline_run ORDER BY started_at").fetchall()
    assert runs == [("failed",), ("succeeded",)]


def test_failed_analysis_keeps_the_last_results_and_is_retried(paths, source, monkeypatch):
    run(paths, source)
    before = contents(paths)
    old, new = first_demand(source)
    source.edit(FILE, old, new, LATER)

    def broken(_):
        raise RuntimeError("no")

    with monkeypatch.context() as patch:
        patch.setattr(model, "build", broken)
        with pytest.raises(pipeline.StepFailed, match="model"):
            run(paths, source, recheck=True)
    assert contents(paths) == before
    record = run(paths, source)
    assert statuses(record)["load"] == "skipped"
    assert statuses(record)["model"] == "succeeded"
    assert contents(paths) != before


def test_drift_in_one_file_keeps_its_old_values_and_updates_the_rest(paths, source):
    run(paths, source)
    old, new = first_demand(source)
    source.edit(FILE, old, new, LATER)
    source.edit(ZONES, '"Sub-Region"', '"Zone"', LATER)
    record = run(paths, source, recheck=True)
    assert record.status == "partial"
    assert statuses(record)["load"] == "partial"
    assert "missing: Sub-Region" in record.problems[0]
    assert query(paths, "SELECT count(*) FROM revision") == [(1,)]
    assert query(paths, "SELECT count(demand_zones) > 900 FROM hour_fact") == [(True,)]
    assert query(paths, SCHEMA_CHECK) == [("fail",)]
    # Nothing new arrives, and the problem is still reported.
    assert run(paths, source).status == "partial"


def test_drift_without_any_other_change_still_reaches_the_quality_page(paths, source):
    run(paths, source)
    source.edit(ZONES, '"Sub-Region"', '"Zone"', LATER)
    assert run(paths, source, recheck=True).status == "partial"
    assert query(paths, SCHEMA_CHECK) == [("fail",)]


def test_a_broken_version_is_passed_over_once_the_source_has_repaired_it(paths, source):
    run(paths, source)
    source.edit(ZONES, '"Sub-Region"', '"Zone"', LATER)
    run(paths, source, recheck=True)
    repaired = source.files[ZONES].replace(b'"Zone"', b'"Sub-Region"')
    line = next(line for line in repaired.splitlines() if line.startswith(b"ERCO,"))
    source.put(ZONES, repaired.replace(line + b"\n", b"", 1), LATER_STILL)
    assert run(paths, source, recheck=True).status == "succeeded"
    assert query(paths, "SELECT kind, count(*) FROM revision GROUP BY kind") == [("withdrawn", 1)]
    assert query(paths, SCHEMA_CHECK) == [("pass",)]


def test_a_slice_lost_from_disk_is_fetched_again(paths, source):
    run(paths, source)
    before = contents(paths)
    (slice_,) = (paths.snapshots / "balance" / "2024H2").iterdir()
    slice_.unlink()
    # Offline there is nothing to rebuild from, and the reader is told which file is missing.
    record = run(paths, source, offline=True, rebuild=True)
    assert record.status == "partial"
    assert "balance/2024H2" in record.problems[0]
    run(paths, source)
    assert run(paths, source, offline=True, rebuild=True).status == "succeeded"
    assert contents(paths) == before


def test_unreachable_source_still_reports_and_keeps_results(paths, source):
    run(paths, source)
    before = contents(paths)
    source.faults = {name: ["503"] * 4 for name in source.files}
    record = run(paths, source, recheck=True)
    assert record.status == "partial"
    assert len(record.problems) == len(source.files)
    assert contents(paths) == before


def test_nothing_to_start_from_is_an_error(paths, source):
    source.faults = {name: ["503"] * 4 for name in source.files}
    with pytest.raises(pipeline.StepFailed, match="no file could be fetched"):
        run(paths, source)


def test_weather_alone_is_not_a_result(paths, source):
    eia = [name for name in source.files if name.startswith("EIA930")]
    source.faults = {name: ["503"] * 4 for name in eia}
    with pytest.raises(pipeline.StepFailed, match="no demand"):
        run(paths, source)
    assert not paths.published.exists()
    source.faults = {}
    assert run(paths, source).status == "succeeded"


def test_two_runs_cannot_share_a_data_directory(paths, source):
    with pipeline._exclusive(paths), pytest.raises(pipeline.AlreadyRunning):
        run(paths, source)


def test_steps_run_after_what_they_depend_on():
    order = [step.name for step in pipeline._ordered(pipeline.STEPS)]
    for step in pipeline.STEPS:
        assert all(order.index(name) < order.index(step.name) for name in step.after)
