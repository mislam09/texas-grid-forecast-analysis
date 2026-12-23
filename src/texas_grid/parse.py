"""Turn a slice into observations, and set aside everything that cannot be trusted.

Nothing is dropped silently. A row or a cell that fails a check goes to quarantine with its
reason and its original text.
"""

import csv
import io
import math
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from enum import StrEnum

from texas_grid.config import CHICAGO
from texas_grid.schemas import (
    DATE_COLUMN,
    HOUR_COLUMN,
    LOCAL_COLUMN,
    UTC_COLUMN,
    ZONE_COLUMN,
    Layout,
    detect_layout,
    plausible_range,
)
from texas_grid.sources import Dataset, Partition

EIA_TIME_FORMAT = "%m/%d/%Y %I:%M:%S %p"
EIA_DATE_FORMAT = "%m/%d/%Y"
HOUR = timedelta(hours=1)


class Reason(StrEnum):
    MALFORMED_ROW = "malformed row"
    BAD_TIMESTAMP = "unreadable timestamp"
    TIMESTAMP_MISMATCH = "UTC and local time disagree"
    OUTSIDE_PARTITION = "outside the period of the file"
    DUPLICATE_IDENTICAL = "repeated row, same values"
    DUPLICATE_CONFLICT = "repeated hour, different values"
    NOT_NUMERIC = "not a number"
    OUT_OF_RANGE = "outside the plausible range"
    SOURCE_FLAG = "failed the source's own quality check"


@dataclass(frozen=True)
class Quarantined:
    line: int
    reason: Reason
    series: str | None
    ts: datetime | None
    raw: str


@dataclass
class Parsed:
    """Observations keyed by (series, ts). A blank cell is kept as None: it is a known gap.

    `ts` is the UTC end of the hour for EIA data and the calendar date for station data.
    """

    layout: str
    unknown_columns: list[str]
    values: dict[tuple[str, datetime], float | None] = field(default_factory=dict)
    quarantine: list[Quarantined] = field(default_factory=list)


@dataclass(frozen=True)
class _Row:
    line: int
    ts: datetime
    cells: dict[str, str]
    raw: str


def operating_hour(utc_end: datetime) -> tuple[date, int]:
    """Local operating day and hour number (1 to 23, 24 or 25) of the hour that ends at `utc_end`.

    The hour ending at midnight is hour 24 of the day before. Counting elapsed hours since local
    midnight gives EIA's numbering on the days when the clock changes.
    """
    start = (utc_end - HOUR).replace(tzinfo=UTC)
    day = start.astimezone(CHICAGO).date()
    midnight = datetime(day.year, day.month, day.day, tzinfo=CHICAGO)
    return day, int((start - midnight.astimezone(UTC)) / HOUR) + 1


def _eia_time(
    record: dict[str, str], partition: Partition
) -> tuple[datetime | None, Reason | None]:
    try:
        utc_end = datetime.strptime(record[UTC_COLUMN], EIA_TIME_FORMAT)
        local_end = datetime.strptime(record[LOCAL_COLUMN], EIA_TIME_FORMAT)
        stated = (
            datetime.strptime(record[DATE_COLUMN], EIA_DATE_FORMAT).date(),
            int(record[HOUR_COLUMN]),
        )
    except ValueError:
        return None, Reason.BAD_TIMESTAMP
    derived_local = utc_end.replace(tzinfo=UTC).astimezone(CHICAGO).replace(tzinfo=None)
    day, hour = operating_hour(utc_end)
    if utc_end.minute or utc_end.second or derived_local != local_end or stated != (day, hour):
        return utc_end, Reason.TIMESTAMP_MISMATCH
    if not partition.first_day <= day <= partition.last_day:
        return utc_end, Reason.OUTSIDE_PARTITION
    return utc_end, None


def _station_time(
    record: dict[str, str], partition: Partition
) -> tuple[datetime | None, Reason | None]:
    try:
        ts = datetime.strptime(record["DATE"], "%Y-%m-%d")
    except ValueError:
        return None, Reason.BAD_TIMESTAMP
    if record["STATION"] != partition.name or ts.date() < partition.first_day:
        return ts, Reason.OUTSIDE_PARTITION
    return ts, None


def _cells(record: dict[str, str], layout: Layout, partition: Partition) -> dict[str, str]:
    if partition.dataset is Dataset.SUBREGION:
        return {f"zone_{record[ZONE_COLUMN]}": record[layout.series["zone"]]}
    if partition.dataset is Dataset.WEATHER:
        return {
            f"{name}_{partition.name}": record[column] for name, column in layout.series.items()
        }
    return {name: record[column] for name, column in layout.series.items()}


def _number(text: str) -> float | None:
    """Raises ValueError for anything that is neither blank nor a finite number."""
    text = text.strip().replace(",", "")
    if not text:
        return None
    value = float(text)
    if not math.isfinite(value):
        raise ValueError(text)
    return value


def _failed_source_check(record: dict[str, str], series: str) -> bool:
    """GHCN attributes are 'measurement,quality,source'; a non-blank quality flag is a failure."""
    attributes = record[f"{series.split('_', maxsplit=1)[0].upper()}_ATTRIBUTES"].split(",")
    return len(attributes) > 1 and attributes[1].strip() != ""


def parse(partition: Partition, content: bytes) -> Parsed:
    lines = content.decode("utf-8-sig").splitlines()
    reader = csv.reader(io.StringIO("\n".join(lines)))
    header = next(reader)
    layout, unknown = detect_layout(partition, header)
    result = Parsed(layout.name, unknown)
    weather = partition.dataset is Dataset.WEATHER
    read_time = _station_time if weather else _eia_time

    groups: dict[tuple[datetime, tuple[str, ...]], list[_Row]] = defaultdict(list)
    records: dict[int, dict[str, str]] = {}
    for fields in reader:
        line = reader.line_num
        raw = lines[line - 1]
        if len(fields) != len(header):
            result.quarantine.append(Quarantined(line, Reason.MALFORMED_ROW, None, None, raw))
            continue
        record = dict(zip(header, fields, strict=True))
        ts, problem = read_time(record, partition)
        if ts is None or problem is not None:
            result.quarantine.append(
                Quarantined(line, problem or Reason.BAD_TIMESTAMP, None, ts, raw)
            )
            continue
        cells = _cells(record, layout, partition)
        records[line] = record
        groups[ts, tuple(cells)].append(_Row(line, ts, cells, raw))

    for rows in groups.values():
        kept = _resolve_duplicates(rows, result)
        if kept is not None:
            _read_cells(kept, records[kept.line] if weather else None, result)
    return result


def _resolve_duplicates(rows: list[_Row], result: Parsed) -> _Row | None:
    """Keep one of several identical rows. Trust none of several that disagree."""
    first, *others = rows
    if not others:
        return first
    agree = all(row.cells == first.cells for row in others)
    reason = Reason.DUPLICATE_IDENTICAL if agree else Reason.DUPLICATE_CONFLICT
    for row in others if agree else rows:
        result.quarantine.append(Quarantined(row.line, reason, None, row.ts, row.raw))
    return first if agree else None


def _read_cells(row: _Row, station_record: dict[str, str] | None, result: Parsed) -> None:
    for series, text in row.cells.items():
        value, problem = None, None
        try:
            value = _number(text)
        except ValueError:
            problem = Reason.NOT_NUMERIC
        if value is not None:
            if station_record is not None:
                value /= 10  # GHCN-Daily stores tenths of a degree Celsius
            low, high = plausible_range(series)
            if station_record is not None and _failed_source_check(station_record, series):
                problem = Reason.SOURCE_FLAG
            elif not low <= value <= high:
                problem = Reason.OUT_OF_RANGE
        if problem is not None:
            result.quarantine.append(Quarantined(row.line, problem, series, row.ts, text.strip()))
            value = None
        result.values[series, row.ts] = value
