"""Cut the test sample out of the original files. Run by hand; the result is committed.

    uv run python tests/make_sample.py

Every line is kept exactly as the source published it. Two neighbouring balancing authorities stay
in one file so that tests see what a full file looks like.
"""

import csv
import io
from datetime import date, datetime
from pathlib import Path

import httpx

from texas_grid.sources import Dataset, catalogue

SAMPLE = Path(__file__).parent / "fixtures"

WINDOWS = {
    "balance/2018H1": [(date(2018, 6, 15), date(2018, 6, 30))],
    "balance/2018H2": [(date(2018, 7, 1), date(2018, 7, 12))],
    "balance/2020H2": [(date(2020, 10, 12), date(2020, 11, 8))],
    "balance/2021H1": [
        (date(2021, 2, 1), date(2021, 2, 22)),
        (date(2021, 3, 1), date(2021, 3, 20)),
    ],
    "balance/2024H2": [(date(2024, 10, 1), date(2024, 11, 10))],
    "subregion/2024H2": [(date(2024, 10, 1), date(2024, 11, 10))],
}
NEIGHBOURS = {"balance/2024H2": ("CISO", "FLA"), "subregion/2024H2": ("CISO",)}


def _cut(text: str, key: str) -> str:
    header, *lines = text.splitlines(keepends=True)
    kept = [header]
    neighbour_lines = 0
    for line in lines:
        authority, day = line.split(",", 2)[:2]
        when = datetime.strptime(day, "%m/%d/%Y").date()
        if authority == "ERCO" and any(first <= when <= last for first, last in WINDOWS[key]):
            kept.append(line)
        elif authority in NEIGHBOURS.get(key, ()) and neighbour_lines < 48:
            kept.append(line)
            neighbour_lines += 1
    return "".join(kept)


def _cut_station(text: str) -> str:
    """Stations report many columns. A few beyond the needed ones are kept."""
    columns = ["STATION", "DATE", "NAME", "PRCP", "PRCP_ATTRIBUTES"]
    columns += ["TMAX", "TMAX_ATTRIBUTES", "TMIN", "TMIN_ATTRIBUTES"]
    output = io.StringIO()
    writer = csv.DictWriter(
        output, columns, extrasaction="ignore", quoting=csv.QUOTE_ALL, lineterminator="\n"
    )
    writer.writeheader()
    windows = [window for windows in WINDOWS.values() for window in windows]
    for row in csv.DictReader(io.StringIO(text)):
        day = date.fromisoformat(row["DATE"])
        if date(1950, 1, 1) <= day <= date(1950, 1, 3) or any(
            first <= day <= last for first, last in windows
        ):
            writer.writerow(row)
    return output.getvalue()


def main() -> None:
    SAMPLE.mkdir(exist_ok=True)
    with httpx.Client(timeout=120) as client:
        for partition in catalogue(date(2024, 12, 31)):
            if partition.dataset is Dataset.WEATHER:
                content = _cut_station(client.get(partition.url).raise_for_status().text)
            elif partition.key in WINDOWS:
                content = _cut(client.get(partition.url).raise_for_status().text, partition.key)
            else:
                continue
            name = partition.url.rsplit("/", 1)[1]
            (SAMPLE / name).write_text(content)
            print(name, content.count("\n"))


if __name__ == "__main__":
    main()
