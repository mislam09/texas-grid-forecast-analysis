from datetime import date

import pytest
from conftest import as_written_by_0_1_0

from texas_grid import cli, pipeline
from texas_grid.sources import catalogue


def call(paths, command: str, *arguments: str) -> int:
    return cli.main([command, "--data", str(paths.root), *arguments])


@pytest.fixture
def local_source(source, monkeypatch):
    monkeypatch.setattr(cli, "catalogue", lambda *_: source.partitions())
    return source


def test_exit_codes_tell_a_scheduler_what_happened(tmp_path, local_source, monkeypatch, capsys):
    paths = cli.Paths(tmp_path / "data")
    original = pipeline.run
    monkeypatch.setattr(pipeline, "run", lambda *a, **k: original(*a, **k, backoff=0.001))
    assert call(paths, "report") == cli.EXIT_FAILED
    assert "texas-grid run" in capsys.readouterr().err

    assert call(paths, "run") == 0
    assert capsys.readouterr().out == "Updated.\n"
    assert call(paths, "run") == 0
    assert capsys.readouterr().out == "Already up to date.\n"

    name = "EIA930_BALANCE_2024_Jul_Dec.csv"
    local_source.faults[name] = ["503"] * 4
    assert call(paths, "run", "--recheck") == cli.EXIT_PARTIAL
    assert "balance/2024H2" in capsys.readouterr().err

    with pipeline._exclusive(paths):
        assert call(paths, "run") == cli.EXIT_FAILED

    target = tmp_path / "findings.md"
    assert call(paths, "report", "--output", str(target)) == 0
    assert target.read_text().startswith("# Findings")


def test_report_asks_for_a_run_after_an_upgrade(tmp_path, local_source, monkeypatch, capsys):
    paths = cli.Paths(tmp_path / "data")
    target = tmp_path / "findings.md"
    assert call(paths, "run") == 0
    as_written_by_0_1_0(paths)
    assert call(paths, "report", "--output", str(target)) == cli.EXIT_FAILED
    assert "texas-grid run --offline" in capsys.readouterr().err
    assert not target.exists()

    monkeypatch.setattr(pipeline, "code_fingerprint", lambda: "after the upgrade")
    assert call(paths, "run", "--offline") == 0
    assert call(paths, "report", "--output", str(target)) == 0
    monkeypatch.setattr(pipeline, "code_fingerprint", lambda: "after the next upgrade")
    assert call(paths, "report") == cli.EXIT_FAILED


@pytest.mark.parametrize(
    ("arguments", "address"),
    [([], "http://127.0.0.1:8000"), (["--host", "::1", "--port", "81"], "http://[::1]:81")],
)
def test_serve_says_where_to_open_the_application(
    tmp_path, monkeypatch, capsys, arguments, address
):
    monkeypatch.setattr("uvicorn.run", lambda *_, **__: None)
    assert call(cli.Paths(tmp_path), "serve", *arguments) == 0
    assert f"Open {address} " in capsys.readouterr().out


@pytest.mark.parametrize("since", ["20244", "yesterday", "2024-13-01", "2999"])
def test_bad_start_is_refused_before_anything_is_fetched(tmp_path, since):
    with pytest.raises(SystemExit):
        cli.main(["run", "--data", str(tmp_path / "data"), "--since", since])
    assert not (tmp_path / "data").exists()


def test_since_leaves_out_only_files_that_end_earlier():
    names = [item.key for item in catalogue(date(2026, 12, 23), date(2025, 7, 1))]
    assert [name for name in names if name.startswith("balance")] == [
        "balance/2025H2",
        "balance/2026H1",
        "balance/2026H2",
    ]
    assert sum(name.startswith("weather") for name in names) == 5


@pytest.mark.parametrize(
    ("file", "content"),
    [
        ("manifest.json", "{"),
        ("manifest.json", "[]"),
        ("manifest.json", '{"version": 99, "partitions": {}}'),
        ("manifest.json", '{"version": 1, "partitions": {"balance/2024H2": {}}}'),
        ("warehouse.duckdb", "not a database, but long enough to be looked at" * 100),
    ],
)
def test_damaged_file_is_named_with_what_to_do(tmp_path, capsys, file, content):
    paths = cli.Paths(tmp_path / "data")
    paths.root.mkdir()
    (paths.root / file).write_text(content)
    assert call(paths, "run", "--offline") == cli.EXIT_FAILED
    message = capsys.readouterr().err
    assert message.startswith("error: ")
    assert str(paths.root / file) in message
    assert "run again" in message


def test_accepting_a_file_that_is_not_stored_lists_those_that_are(tmp_path, local_source, capsys):
    paths = cli.Paths(tmp_path / "data")
    assert call(paths, "run") == 0
    assert call(paths, "run", "--accept", "balance/2024h2") == cli.EXIT_FAILED
    assert "balance/2024H2" in capsys.readouterr().err
