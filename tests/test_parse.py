from datetime import date, datetime

import pytest
from conftest import SAMPLE

from texas_grid.parse import Reason, operating_hour, parse
from texas_grid.sources import Dataset, Partition


def partition(name: str, first: date, last: date, dataset: Dataset = Dataset.BALANCE) -> Partition:
    return Partition(dataset, name, "", first, last)


SPRING_2021 = partition("2021H1", date(2021, 1, 1), date(2021, 6, 30))
AUTUMN_2020 = partition("2020H2", date(2020, 7, 1), date(2020, 12, 31))
HEADER = (SAMPLE / "EIA930_BALANCE_2018_Jan_Jun.csv").read_text().splitlines()[0]


def row(utc: str, local: str, day: str, hour: int, demand: str = "40000") -> str:
    return f"ERCO,{day},{hour},{local},{utc},41000,{demand},40100,100,100,,,,,,,,,TEX"


def parse_rows(*rows: str) -> object:
    content = "\n".join([HEADER, *rows]) + "\n"
    return parse(partition("2017H1", date(2017, 1, 1), date(2017, 6, 30)), content.encode())


GOOD = row("03/01/2017 7:00:00 AM", "03/01/2017 1:00:00 AM", "03/01/2017", 1)
SEVEN = datetime(2017, 3, 1, 7)


@pytest.mark.parametrize(
    ("utc_end", "expected"),
    [
        (datetime(2017, 3, 1, 7), (date(2017, 3, 1), 1)),
        # The hour that ends at local midnight belongs to the day that is ending.
        (datetime(2017, 3, 2, 6), (date(2017, 3, 1), 24)),
        # 14 March 2021 has no 2 a.m. hour, so the hour that ends at 3 a.m. is the second.
        (datetime(2021, 3, 14, 8), (date(2021, 3, 14), 2)),
        (datetime(2021, 3, 14, 9), (date(2021, 3, 14), 3)),
        (datetime(2021, 3, 15, 5), (date(2021, 3, 14), 23)),
        # 1 November 2020 has 1 a.m. twice.
        (datetime(2020, 11, 1, 6), (date(2020, 11, 1), 1)),
        (datetime(2020, 11, 1, 7), (date(2020, 11, 1), 2)),
        (datetime(2020, 11, 1, 8), (date(2020, 11, 1), 3)),
        (datetime(2020, 11, 2, 6), (date(2020, 11, 1), 25)),
    ],
)
def test_operating_hour_follows_eia_numbering(utc_end, expected):
    assert operating_hour(utc_end) == expected


@pytest.mark.parametrize(
    ("file", "source", "day", "hours"),
    [
        ("EIA930_BALANCE_2021_Jan_Jun.csv", SPRING_2021, date(2021, 3, 14), 23),
        ("EIA930_BALANCE_2020_Jul_Dec.csv", AUTUMN_2020, date(2020, 11, 1), 25),
    ],
)
def test_real_clock_change_days_load_completely(file, source, day, hours):
    lines = (SAMPLE / file).read_bytes().splitlines(keepends=True)
    parsed = parse(source, b"".join(lines[:1] + [x for x in lines if x.startswith(b"ERCO")]))
    assert parsed.quarantine == []
    found = {ts for series, ts in parsed.values if series == "demand"}
    assert sum(operating_hour(ts)[0] == day for ts in found) == hours


def test_blank_is_a_known_gap_and_not_zero():
    parsed = parse_rows(row("03/01/2017 7:00:00 AM", "03/01/2017 1:00:00 AM", "03/01/2017", 1, ""))
    assert parsed.values["demand", SEVEN] is None
    assert parsed.values["forecast", SEVEN] == 41000
    assert parsed.quarantine == []


@pytest.mark.parametrize(
    ("bad", "reason"),
    [
        (row("not a time", "03/01/2017 1:00:00 AM", "03/01/2017", 1), Reason.BAD_TIMESTAMP),
        # Central Standard Time is six hours behind, so 1 a.m. cannot end at 06:00 UTC.
        (
            row("03/01/2017 6:00:00 AM", "03/01/2017 1:00:00 AM", "03/01/2017", 1),
            Reason.TIMESTAMP_MISMATCH,
        ),
        (
            row("03/01/2017 7:00:00 AM", "03/01/2017 1:00:00 AM", "03/01/2017", 2),
            Reason.TIMESTAMP_MISMATCH,
        ),
        (
            row("07/01/2017 6:00:00 AM", "07/01/2017 1:00:00 AM", "07/01/2017", 1),
            Reason.OUTSIDE_PARTITION,
        ),
        ("ERCO,03/01/2017,1,03/01/2017 1:00", Reason.MALFORMED_ROW),
    ],
)
def test_bad_rows_are_set_aside_with_their_text(bad, reason):
    good = row("03/01/2017 8:00:00 AM", "03/01/2017 2:00:00 AM", "03/01/2017", 2)
    parsed = parse_rows(bad, good)
    assert [(item.reason, item.line, item.raw) for item in parsed.quarantine] == [(reason, 2, bad)]
    assert {ts for _, ts in parsed.values} == {datetime(2017, 3, 1, 8)}


def test_spring_label_that_does_not_exist_is_rejected():
    """2 a.m. on the day the clock goes forward: EIA warns that these days are often misreported."""
    parsed = parse_rows(row("03/12/2017 8:00:00 AM", "03/12/2017 2:00:00 AM", "03/12/2017", 2))
    assert [item.reason for item in parsed.quarantine] == [Reason.TIMESTAMP_MISMATCH]


def test_identical_repeat_is_kept_once():
    parsed = parse_rows(GOOD, GOOD, GOOD)
    assert parsed.values["demand", SEVEN] == 40000
    assert [(item.reason, item.line) for item in parsed.quarantine] == [
        (Reason.DUPLICATE_IDENTICAL, 3),
        (Reason.DUPLICATE_IDENTICAL, 4),
    ]


def test_conflicting_repeat_leaves_a_gap_instead_of_a_guess():
    parsed = parse_rows(GOOD, GOOD.replace("40000", "45000"))
    assert parsed.values == {}
    assert [item.reason for item in parsed.quarantine] == [Reason.DUPLICATE_CONFLICT] * 2


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        ("n/a", Reason.NOT_NUMERIC),
        ("nan", Reason.NOT_NUMERIC),
        ("inf", Reason.NOT_NUMERIC),
        ("0", Reason.OUT_OF_RANGE),
        ("-40000", Reason.OUT_OF_RANGE),
        ("4000000", Reason.OUT_OF_RANGE),
    ],
)
def test_a_bad_cell_does_not_cost_the_rest_of_the_row(text, reason):
    parsed = parse_rows(
        row("03/01/2017 7:00:00 AM", "03/01/2017 1:00:00 AM", "03/01/2017", 1, text)
    )
    (item,) = parsed.quarantine
    assert (item.reason, item.series, item.ts, item.raw) == (reason, "demand", SEVEN, text)
    assert parsed.values["demand", SEVEN] is None
    assert parsed.values["forecast", SEVEN] == 41000


STATION = partition("USW00012960", date(2015, 7, 1), date(2024, 12, 31), Dataset.WEATHER)
STATION_HEADER = "STATION,DATE,TMAX,TMAX_ATTRIBUTES,TMIN,TMIN_ATTRIBUTES"


def test_station_values_are_tenths_of_a_degree():
    content = f'{STATION_HEADER}\nUSW00012960,2020-01-02,"  189",",,W","  -56",",,W"\n'
    parsed = parse(STATION, content.encode())
    day = datetime(2020, 1, 2)
    assert parsed.values == {("tmax_USW00012960", day): 18.9, ("tmin_USW00012960", day): -5.6}


def test_station_value_that_failed_noaa_quality_control_is_not_used():
    content = f'{STATION_HEADER}\nUSW00012960,2020-01-02,"  189",",I,W","  106",",,W"\n'
    parsed = parse(STATION, content.encode())
    assert [item.reason for item in parsed.quarantine] == [Reason.SOURCE_FLAG]
    assert parsed.values["tmax_USW00012960", datetime(2020, 1, 2)] is None
    assert parsed.values["tmin_USW00012960", datetime(2020, 1, 2)] == 10.6
