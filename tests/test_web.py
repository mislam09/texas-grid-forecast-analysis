import json
import os
import threading
from datetime import date

import duckdb
import pytest
from conftest import as_written_by_0_1_0
from fastapi.testclient import TestClient

from texas_grid import pipeline, publish
from texas_grid.config import Paths
from texas_grid.web.app import create_app

FEBRUARY = {"from": "2021-02-01", "to": "2021-02-22"}
READS = [
    "meta", "summary", "accuracy", "worst-days", "bias-profile", "events", "unexplained-days",
    "trends", "quality",
]  # fmt: skip


@pytest.fixture
def client(built):
    with TestClient(create_app(built)) as client:
        yield client


@pytest.mark.parametrize("path", READS)
def test_every_read_works_with_and_without_a_period(client, path):
    for parameters in ({}, FEBRUARY, {"from": "2030-01-01", "to": "2030-01-02"}):
        response = client.get(f"/api/{path}", params=parameters)
        assert response.status_code == 200
        json.loads(response.text, parse_constant=lambda name: pytest.fail(f"{name} is not JSON"))


def test_short_period_has_no_interval_instead_of_one_without_width(client):
    """In the sample all days together hold enough blocks, and three weeks do not."""
    whole = client.get("/api/summary").json()
    assert whole["overall"]["wape"]["low"] < whole["overall"]["wape"]["high"]
    assert whole["tests"]["latest_same_hour"]["statistic"] < 0
    short = client.get("/api/summary", params=FEBRUARY).json()
    assert short["overall"]["wape"]["value"] > 0
    for estimate in (
        *(short["overall"][name] for name in ("mae", "wape", "bias")),
        *short["overall"]["skill"].values(),
    ):
        assert (estimate["low"], estimate["high"]) == (None, None)
    assert set(short["tests"].values()) == {None}


def test_reported_total_makes_the_forecast_look_biased_after_the_break(client):
    period = {"from": "2024-10-23", "to": "2024-11-10"}
    comparable = client.get("/api/summary", params=period).json()["overall"]
    reported = client.get("/api/summary", params={**period, "basis": "reported"}).json()["overall"]
    # The reported total leaves out several hundred megawatts, which would look like a high bias.
    assert reported["bias"]["value"] - comparable["bias"]["value"] > 300


@pytest.mark.parametrize("basis", ["comparable", "reported", "with_charging"])
def test_hours_show_the_demand_that_the_score_of_the_day_used(client, basis):
    """During the break the three definitions differ by hundreds of megawatts."""
    period = {"from": "2024-10-20", "to": "2024-11-07", "basis": basis}
    worst = client.get("/api/worst-days", params={**period, "limit": 100}).json()
    assert len(worst) == 19
    hours = client.get("/api/hours", params=period).json()
    for day in worst:
        errors = [
            hour["forecast"] - hour["demand"]
            for hour in hours
            if hour["operating_day"] == day["operating_day"] and hour["demand"] is not None
        ]
        assert sum(errors) / len(errors) == pytest.approx(day["bias"])
        assert sum(map(abs, errors)) / len(errors) == pytest.approx(day["mae"])


def test_an_hour_without_zone_data_in_the_break_says_so(client):
    """The total is known for this hour. It is not shown, because it would look like a miss."""
    period = {"from": "2024-11-06", "to": "2024-11-06"}
    hours = client.get("/api/hours", params=period).json()
    assert [hour["demand_status"] for hour in hours if hour["demand"] is None] == ["no zone data"]


def test_hours_say_where_demand_is_the_sum_of_zones(client):
    period = {"from": "2024-10-21", "to": "2024-10-25"}
    hours = client.get("/api/hours", params=period).json()
    assert {hour["operating_day"] for hour in hours if hour["from_zones"]} == {
        "2024-10-23", "2024-10-24", "2024-10-25",
    }  # fmt: skip
    assert all(hour["expected"] for hour in hours)
    reported = client.get("/api/hours", params={**period, "basis": "reported"}).json()
    # The usual level is that of the comparable series. Beside another one it would mislead.
    assert not any(hour["from_zones"] or hour["expected"] for hour in reported)


@pytest.mark.parametrize(
    ("path", "parameters", "message"),
    [
        ("summary", {"from": "2021-02-22", "to": "2021-02-01"}, "ends before it starts"),
        ("accuracy", {"segment": "year; DROP TABLE hour_fact"}, "Unknown segment"),
        ("hours", {"from": "2020-01-01", "to": "2021-01-01"}, "limited to 62 days"),
    ],
)
def test_bad_question_gets_a_reason(client, path, parameters, message):
    response = client.get(f"/api/{path}", params=parameters)
    assert response.status_code == 422
    assert message in response.json()["detail"]


@pytest.mark.parametrize(
    ("path", "parameters"),
    [
        ("summary", {"from": "last week"}),
        ("summary", {"basis": "imputed"}),
        ("worst-days", {"limit": "0"}),
    ],
)
def test_malformed_question_is_refused(client, path, parameters):
    assert client.get(f"/api/{path}", params=parameters).status_code == 422


def test_quality_for_a_period_counts_only_that_period(client):
    whole = {row["check_id"]: row for row in client.get("/api/quality").json()["checks"]}
    february = client.get("/api/quality", params=FEBRUARY).json()
    part = {row["check_id"]: row for row in february["checks"]}
    assert whole["series_break"]["hours"] > 0
    assert part["series_break"]["result"] == "pass"
    assert whole.keys() == part.keys()
    order = [("fail", "warn", "info", "pass").index(row["result"]) for row in february["checks"]]
    assert order == sorted(order)
    assert {day["operating_day"] for day in february["days"]} == {
        f"2021-02-{day:02}" for day in range(1, 23)
    }


def test_hours_not_yet_published_are_reported_in_a_period_that_ends_on_the_last_day(built):
    with duckdb.connect(str(built.published)) as connection:
        ((last,),) = connection.execute("SELECT last_day::VARCHAR FROM publication").fetchall()
        connection.execute("DELETE FROM quality_finding WHERE check_id = 'pending'")
        connection.execute(
            """
            INSERT INTO quality_finding BY NAME
            SELECT * EXCLUDE (latest) REPLACE ('pending' AS check_id, 'info' AS severity,
                              latest + INTERVAL 1 HOUR AS first_hour,
                              latest + INTERVAL 24 HOUR AS last_hour, 24 AS hours)
            FROM (FROM quality_finding LIMIT 1),
                 (SELECT max(utc_end) AS latest FROM hour_fact WHERE operating_day = ?)
            """,
            [last],
        )

    def pending(**period: str) -> tuple[int, int, int]:
        with TestClient(create_app(built)) as client:
            answer = client.get("/api/quality", params=period).json()
        (check,) = (row for row in answer["checks"] if row["check_id"] == "pending")
        listed = sum(row["check_id"] == "pending" for row in answer["findings"])
        return check["findings"], check["hours"], listed

    assert pending() == (1, 24, 1)
    assert pending(**{"from": "2021-02-01", "to": last}) == (1, 24, 1)
    assert pending(**FEBRUARY) == (0, 0, 0)


def test_refused_file_is_shown_with_its_reason_until_a_later_version_is_loaded(client, built):
    assert client.get("/api/quality").json()["files"] == []

    def publish_with(*statements: str) -> list[dict]:
        with duckdb.connect(str(built.warehouse)) as connection:
            for statement in statements:
                connection.execute(statement)
            publish.publish(connection, built.published, pipeline.code_fingerprint())
        return client.get("/api/quality").json()["files"]

    refused = publish_with("INSERT INTO drift VALUES ('balance/2024H2', 2, 'blocked', 'too short')")
    assert refused == [
        {"partition": "balance/2024H2", "sequence": 2, "effect": "blocked", "detail": "too short"}
    ]
    later = "INSERT INTO loaded_snapshot VALUES ('balance/2024H2', 3, 'x', 'balance-2024', 1, 'x')"
    assert publish_with(later) == []


def test_before_the_first_run_the_reader_is_told_what_to_do(tmp_path):
    with TestClient(create_app(Paths(tmp_path))) as client:
        response = client.get("/api/meta")
        assert response.status_code == 503
        assert "texas-grid run" in response.json()["detail"]
        assert client.get("/").status_code == 200


@pytest.mark.parametrize("path", READS)
def test_results_of_an_earlier_version_are_not_shown(built, path):
    current = built.published.read_bytes()
    as_written_by_0_1_0(built)
    with TestClient(create_app(built)) as client:
        for _ in range(2):
            response = client.get(f"/api/{path}")
            assert response.status_code == 503
            assert "texas-grid run --offline" in response.json()["detail"]
        # A run while the application is open is enough.
        built.published.with_name("new").write_bytes(current)
        os.replace(built.published.with_name("new"), built.published)
        assert client.get(f"/api/{path}").status_code == 200


def test_results_of_a_later_version_are_not_shown(built, monkeypatch):
    monkeypatch.setattr(pipeline, "code_fingerprint", lambda: "the version that is running")
    with TestClient(create_app(built)) as client:
        assert client.get("/api/events").status_code == 503


def test_new_results_appear_without_a_restart(client, built):
    before = client.get("/api/meta").json()
    with duckdb.connect(str(built.warehouse)) as connection:
        connection.execute("DELETE FROM hour_fact WHERE operating_day > '2024-10-31'")
        publish.publish(connection, built.published, pipeline.code_fingerprint())
    after = client.get("/api/meta").json()
    assert (before["last_day"], after["last_day"]) == ("2024-11-10", "2024-10-31")


def test_requests_survive_results_being_replaced_under_them(client, built):
    expected = client.get("/api/summary", params=FEBRUARY).json()
    failures = []

    def read():
        for _ in range(40):
            response = client.get("/api/summary", params=FEBRUARY)
            if response.status_code != 200 or response.json() != expected:
                failures.append(response.text)

    readers = [threading.Thread(target=read) for _ in range(3)]
    for reader in readers:
        reader.start()
    copy = built.root / "copy"
    for _ in range(10):
        copy.write_bytes(built.published.read_bytes())
        os.replace(copy, built.published)
    for reader in readers:
        reader.join()
    assert failures == []


def test_failed_publish_leaves_the_old_results_and_no_debris(built, monkeypatch):
    before = built.published.read_bytes()
    monkeypatch.setattr(publish, "TABLES", (*publish.TABLES, "no_such_table"))
    with (
        duckdb.connect(str(built.warehouse)) as connection,
        pytest.raises(duckdb.CatalogException),
    ):
        publish.publish(connection, built.published, pipeline.code_fingerprint())
    assert built.published.read_bytes() == before
    assert not [path for path in built.root.iterdir() if path.name.endswith(".new")]


def test_event_facts_and_possible_causes_are_separate_fields(client):
    events = client.get("/api/events", params=FEBRUARY).json()
    assert [event["first_day"] for event in events] == ["2021-02-11", "2021-02-18"]
    storm = events[1]
    (candidate,) = storm["candidates"]
    assert candidate["kind"] == "temperature"
    assert "colder than usual" in candidate["evidence"]
    assert "cause" not in storm


def test_hours_of_the_long_day_can_be_told_apart(client):
    hours = client.get("/api/hours", params={"from": "2020-11-01", "to": "2020-11-01"}).json()
    assert len(hours) == 25
    assert len({hour["utc_end"] for hour in hours}) == 25
    assert len({hour["local_end"] for hour in hours}) == 24
    assert date.fromisoformat(hours[0]["operating_day"]) == date(2020, 11, 1)


def test_browser_checks_for_a_newer_version_of_each_script(client):
    first = client.get("/main.js")
    assert first.headers["Cache-Control"] == "no-cache"
    again = client.get("/main.js", headers={"If-None-Match": first.headers["ETag"]})
    assert again.status_code == 304
