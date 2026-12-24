"""Command line entry point."""

import argparse
import logging
import sys
from datetime import date
from pathlib import Path

import duckdb

from texas_grid import pipeline
from texas_grid.config import FIRST_OPERATING_DAY, Paths, default_data_dir
from texas_grid.publish import OtherVersion, require_version
from texas_grid.report import report
from texas_grid.snapshots import DamagedManifest
from texas_grid.sources import catalogue
from texas_grid.warehouse import DamagedWarehouse

EXIT_FAILED = 1
EXIT_PARTIAL = 3


def _start_day(text: str) -> date:
    """Accept a year or a full date."""
    try:
        start = date(int(text), 1, 1) if text.isdigit() else date.fromisoformat(text)
    except ValueError as error:
        raise argparse.ArgumentTypeError(f"{text!r} is not a year or a date") from error
    if start > pipeline.today():
        raise argparse.ArgumentTypeError(f"{text} is in the future")
    return start


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="texas-grid", description="ERCOT demand, generation and forecast accuracy."
    )
    commands = parser.add_subparsers(dest="command", required=True)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--data",
        type=Path,
        default=default_data_dir(),
        help="data directory (default: TEXAS_GRID_DATA or ./data)",
    )

    run = commands.add_parser(
        "run", parents=[common], help="fetch new data and update the analysis"
    )
    run.add_argument(
        "--since",
        type=_start_day,
        default=FIRST_OPERATING_DAY,
        metavar="YEAR|DATE",
        help="only files that reach this date or later (default: everything, from July 2015)",
    )
    run.add_argument("--offline", action="store_true", help="use stored files, no network")
    run.add_argument(
        "--recheck", action="store_true", help="ask again for files checked in the last 30 days"
    )
    run.add_argument(
        "--rebuild", action="store_true", help="derive every table again from the stored files"
    )
    run.add_argument(
        "--accept",
        action="append",
        default=[],
        metavar="FILE",
        help="load the stored version of a file that was refused as too short, e.g. balance/2026H2",
    )

    serve = commands.add_parser("serve", parents=[common], help="start the web application")
    serve.add_argument(
        "--host", default="127.0.0.1", help="address to listen on (default: %(default)s)"
    )
    serve.add_argument("--port", type=int, default=8000, help="default: %(default)s")

    findings = commands.add_parser(
        "report", parents=[common], help="print the main findings as Markdown"
    )
    findings.add_argument("--output", type=Path, help="write to a file instead")
    return parser


_EXPECTED = (
    pipeline.AlreadyRunning,
    pipeline.StepFailed,
    pipeline.UnknownFile,
    DamagedManifest,
    DamagedWarehouse,
)


def _run(paths: Paths, arguments: argparse.Namespace) -> int:
    try:
        record = pipeline.run(
            paths,
            catalogue(pipeline.today(), arguments.since),
            recheck=arguments.recheck,
            offline=arguments.offline,
            rebuild=arguments.rebuild,
            accept=arguments.accept,
        )
    except _EXPECTED as error:
        print(f"error: {error}", file=sys.stderr)
        return EXIT_FAILED
    if record.problems:
        print(f"{len(record.problems)} files are not up to date:", file=sys.stderr)
        for problem in record.problems:
            print(f"  {problem}", file=sys.stderr)
        return EXIT_PARTIAL
    print("Updated." if record.did_work else "Already up to date.")
    return 0


def _require_published(paths: Paths) -> bool:
    if paths.published.exists():
        return True
    print(f"error: no results in {paths.root}; start with 'texas-grid run'", file=sys.stderr)
    return False


def _report(paths: Paths, arguments: argparse.Namespace) -> int:
    if not _require_published(paths):
        return EXIT_FAILED
    with duckdb.connect(str(paths.published), read_only=True) as connection:
        try:
            require_version(connection, pipeline.code_fingerprint())
        except OtherVersion as error:
            print(f"error: {error}", file=sys.stderr)
            return EXIT_FAILED
        text = report(connection)
    if arguments.output:
        arguments.output.write_text(text)
    else:
        print(text, end="")
    return 0


def _serve(paths: Paths, arguments: argparse.Namespace) -> int:
    import uvicorn  # noqa: PLC0415 - keeps the other commands quick to start

    from texas_grid.web.app import create_app  # noqa: PLC0415

    host = f"[{arguments.host}]" if ":" in arguments.host else arguments.host
    print(f"Open http://{host}:{arguments.port} (Ctrl+C stops it)", flush=True)
    uvicorn.run(create_app(paths), host=arguments.host, port=arguments.port, log_level="warning")
    return 0


def main(argv: list[str] | None = None) -> int:
    arguments = _parser().parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s", stream=sys.stderr)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    commands = {"run": _run, "report": _report, "serve": _serve}
    return commands[arguments.command](Paths(arguments.data), arguments)


if __name__ == "__main__":
    sys.exit(main())
