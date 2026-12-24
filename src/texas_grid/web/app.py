"""HTTP routes. Each one answers a question about a period; none of them writes."""

from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import date, timedelta
from importlib import resources
from typing import Annotated, Any, Literal

import duckdb
from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from texas_grid import pipeline
from texas_grid.accuracy import (
    SEGMENTS,
    Scope,
    accuracy,
    compare_with_baseline,
    peak_accuracy,
    worst_days,
)
from texas_grid.config import FIRST_OPERATING_DAY, Paths
from texas_grid.model import BASELINES, CUTOFF_HOUR
from texas_grid.publish import OtherVersion
from texas_grid.web.database import NotPublished, PublishedDatabase

LONGEST_HOURLY_PERIOD = timedelta(days=62)

Row = dict[str, Any]
Basis = Literal["comparable", "reported", "with_charging"]


def rows(connection: duckdb.DuckDBPyConnection, query: str, parameters: object = None) -> list[Row]:
    result = connection.execute(query, parameters)
    names = [column[0] for column in result.description]
    return [dict(zip(names, values, strict=True)) for values in result.fetchall()]


def _database(request: Request) -> PublishedDatabase:
    return request.app.state.database


Database = Annotated[PublishedDatabase, Depends(_database)]


class Period:
    """The operating days asked for, both included. Defaults to everything published."""

    def __init__(
        self,
        database: Database,
        first: Annotated[date | None, Query(alias="from")] = None,
        last: Annotated[date | None, Query(alias="to")] = None,
    ) -> None:
        if first is None or last is None:
            with database.connection() as connection:
                (known,) = rows(connection, "SELECT first_day, last_day FROM publication")
            first = first or known["first_day"]
            last = last or known["last_day"]
        if first > last:
            raise HTTPException(422, "The period ends before it starts.")
        self.first = first
        self.last = last

    @property
    def parameters(self) -> Row:
        return {"first": self.first, "last": self.last}


def _scope(
    period: Annotated[Period, Depends()],
    basis: Basis = "comparable",
    curtailed: bool = False,
) -> Scope:
    return Scope(period.first, period.last, basis, curtailed)


def create_app(paths: Paths) -> FastAPI:
    database = PublishedDatabase(paths.published, pipeline.code_fingerprint())

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        yield
        database.close()

    app = FastAPI(title="Texas Grid Forecast Analysis", lifespan=lifespan)
    app.state.database = database

    @app.exception_handler(NotPublished)
    async def not_published(_: Request, __: NotPublished) -> JSONResponse:
        return JSONResponse(
            {"detail": "There are no results yet. Run 'texas-grid run' first."}, status_code=503
        )

    @app.exception_handler(OtherVersion)
    async def other_version(_: Request, error: OtherVersion) -> JSONResponse:
        detail = f"{error} If the application was open during an update, start it again."
        return JSONResponse({"detail": detail}, status_code=503)

    @app.middleware("http")
    async def revalidate(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        """Without this, browsers may keep parts of an older version of the application."""
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-cache"
        return response

    _add_accuracy_routes(app)
    _add_exploration_routes(app)
    static = resources.files("texas_grid") / "web" / "static"
    app.mount("/", StaticFiles(directory=str(static), html=True), name="static")
    return app


def _add_accuracy_routes(app: FastAPI) -> None:
    @app.get("/api/meta")
    def meta(database: Database) -> Row:
        with database.connection() as connection:
            (publication,) = rows(
                connection, "SELECT published_at, first_day, last_day FROM publication"
            )
        return {
            **publication,
            "collection_start": FIRST_OPERATING_DAY,
            "baselines": BASELINES,
            "segments": list(SEGMENTS),
        }

    @app.get("/api/accuracy")
    def by_segment(
        database: Database, scope: Annotated[Scope, Depends(_scope)], segment: str = "all"
    ) -> list[Any]:
        if segment not in SEGMENTS:
            raise HTTPException(422, f"Unknown segment: {segment}")
        with database.connection() as connection:
            return accuracy(connection, scope, segment)

    @app.get("/api/summary")
    def summary(database: Database, scope: Annotated[Scope, Depends(_scope)]) -> Row:
        with database.connection() as connection:
            overall = accuracy(connection, scope)
            peaks = peak_accuracy(connection, scope)
            tests = {name: compare_with_baseline(connection, scope, name) for name in BASELINES}
        return {"overall": overall[0] if overall else None, "peaks": peaks, "tests": tests}

    @app.get("/api/worst-days")
    def worst(
        database: Database,
        scope: Annotated[Scope, Depends(_scope)],
        limit: Annotated[int, Query(ge=1, le=100)] = 12,
    ) -> list[Any]:
        with database.connection() as connection:
            return worst_days(connection, scope, limit)

    @app.get("/api/bias-profile")
    def bias_profile(database: Database) -> list[Row]:
        with database.connection() as connection:
            return rows(connection, "SELECT * FROM bias_profile ORDER BY year, clock_hour")

    @app.get("/api/hours")
    def hours(
        database: Database, period: Annotated[Period, Depends()], basis: Basis = "comparable"
    ) -> list[Row]:
        """Demand as the scores with this basis use it. The usual level exists for one basis."""
        if period.last - period.first > LONGEST_HOURLY_PERIOD:
            raise HTTPException(
                422, f"Hourly data is limited to {LONGEST_HOURLY_PERIOD.days} days."
            )
        with database.connection() as connection:
            return rows(
                connection,
                """
                SELECT h.utc_end, h.local_end, h.operating_day, h.hour_ending,
                       e.actual AS demand, h.forecast,
                       CASE WHEN $basis = 'comparable' THEN x.expected END AS expected,
                       $basis = 'comparable' AND b.operating_day IS NOT NULL AS from_zones,
                       CASE WHEN e.actual IS NOT NULL OR h.demand_total IS NULL THEN h.demand_status
                            WHEN from_zones THEN 'no zone data'
                            ELSE 'no charging data' END AS demand_status,
                       h.curtailed
                FROM hour_fact AS h JOIN evaluation_hour AS e USING (utc_end)
                LEFT JOIN hour_expectation AS x USING (utc_end)
                LEFT JOIN series_break_day AS b ON b.operating_day = h.operating_day
                WHERE e.basis = $basis AND e.cutoff_hour = $cutoff_hour
                  AND h.operating_day BETWEEN $first AND $last ORDER BY h.utc_end
                """,
                {**period.parameters, "basis": basis, "cutoff_hour": CUTOFF_HOUR},
            )


def _add_exploration_routes(app: FastAPI) -> None:
    @app.get("/api/events")
    def events(database: Database, period: Annotated[Period, Depends()]) -> list[Row]:
        """Measurements and candidate causes are kept in separate fields."""
        with database.connection() as connection:
            return rows(
                connection,
                """
                SELECT e.*, coalesce((
                    SELECT list({'kind': kind, 'evidence': evidence, 'source_url': source_url}
                                ORDER BY kind)
                    FROM event_candidate AS c WHERE c.event_id = e.event_id), []) AS candidates
                FROM anomaly_event AS e
                WHERE last_day >= $first AND first_day <= $last ORDER BY first_hour
                """,
                period.parameters,
            )

    @app.get("/api/unexplained-days")
    def unexplained(database: Database, period: Annotated[Period, Depends()]) -> list[Row]:
        with database.connection() as connection:
            return rows(
                connection,
                """
                SELECT * FROM unexplained_day WHERE operating_day BETWEEN $first AND $last
                ORDER BY abs(residual_mw) DESC
                """,
                period.parameters,
            )

    @app.get("/api/trends")
    def trends(database: Database) -> dict[str, list[Row]]:
        tables = ("trend_year", "ramp_year", "summer_profile", "zone_year")
        with database.connection() as connection:
            return {table: rows(connection, f"FROM {table}") for table in tables}

    @app.get("/api/quality")
    def quality(database: Database, period: Annotated[Period, Depends()]) -> dict[str, list[Row]]:
        """Results for the period. Checks on the pipeline itself have no period."""
        overlap = "operating_day BETWEEN $first AND $last"
        # Hours that are not yet published come after the last day that a period can be chosen for.
        bounds = f"""
            SELECT min(utc_end) AS first_hour,
                   CASE WHEN $last >= (SELECT last_day FROM publication) THEN 'infinity'::TIMESTAMP
                        ELSE max(utc_end) END AS last_hour
            FROM hour_fact WHERE {overlap}
        """
        with database.connection() as connection:
            return {
                "checks": rows(
                    connection,
                    f"""
                    WITH bounds AS ({bounds}),
                    inside AS (
                        SELECT check_id, count(*)::INTEGER AS findings,
                               CASE WHEN bool_or(severity = 'fail') THEN 'fail'
                                    WHEN bool_or(severity = 'warn') THEN 'warn' ELSE 'info' END
                                   AS severity,
                               sum(date_diff('hour', greatest(f.first_hour, b.first_hour),
                                             least(f.last_hour, b.last_hour)) + 1)::INTEGER AS hours
                        FROM quality_finding AS f, bounds AS b
                        WHERE f.last_hour >= b.first_hour AND f.first_hour <= b.last_hour
                        GROUP BY check_id
                    ),
                    judged AS (
                        SELECT c.check_id, c.name, c.method,
                               CASE WHEN c.check_id IN ('clock', 'leakage', 'schema')
                                         THEN c.findings
                                    ELSE coalesce(i.findings, 0) END AS findings,
                               coalesce(i.hours, 0) AS hours,
                               CASE WHEN c.check_id IN ('clock', 'leakage', 'schema')
                                         THEN c.result
                                    ELSE coalesce(i.severity, 'pass') END AS result
                        FROM quality_check AS c LEFT JOIN inside AS i USING (check_id)
                    )
                    FROM judged
                    ORDER BY list_position(['fail', 'warn', 'info', 'pass'], result), findings DESC,
                             name
                    """,
                    period.parameters,
                ),
                "findings": rows(
                    connection,
                    f"""
                    SELECT f.* FROM quality_finding AS f, ({bounds}) AS b
                    WHERE f.last_hour >= b.first_hour AND f.first_hour <= b.last_hour
                    ORDER BY list_position(['fail', 'warn', 'info'], severity), f.first_hour DESC
                    """,
                    period.parameters,
                ),
                "days": rows(
                    connection,
                    f"SELECT * FROM quality_day WHERE {overlap} ORDER BY operating_day",
                    period.parameters,
                ),
                "gap": rows(
                    connection,
                    f"""
                    SELECT operating_day, avg(demand_zones - demand_total) AS gap_mw,
                           avg(charging) AS charging_mw
                    FROM hour_fact
                    WHERE {overlap} AND demand_zones IS NOT NULL AND demand_total IS NOT NULL
                    GROUP BY operating_day ORDER BY operating_day
                    """,
                    period.parameters,
                ),
                "breaks": rows(
                    connection,
                    """
                    FROM series_break WHERE last_day >= $first AND first_day <= $last
                    ORDER BY first_day
                    """,
                    period.parameters,
                ),
                "files": rows(
                    connection,
                    """
                    SELECT partition, sequence, effect, detail FROM drift AS d
                    WHERE sequence >= (SELECT coalesce(max(sequence), 0) FROM loaded_snapshot AS l
                                       WHERE l.partition = d.partition)
                    ORDER BY effect, partition, sequence
                    """,
                ),
                "revisions": rows(
                    connection,
                    """
                    SELECT seen_at, partition, series, kind, count(*)::INTEGER AS cells,
                           min(ts) AS first_hour, max(ts) AS last_hour,
                           max(abs(new_value - old_value)) AS largest_change
                    FROM revision GROUP BY ALL ORDER BY seen_at DESC, cells DESC LIMIT 200
                    """,
                ),
            }
