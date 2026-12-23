from datetime import date

import pytest
from conftest import SAMPLE

from texas_grid.schemas import SchemaDrift, detect_layout
from texas_grid.sources import Dataset, Partition


def balance(year: int, half: int) -> Partition:
    month = 1 if half == 1 else 7
    return Partition(
        Dataset.BALANCE, f"{year}H{half}", "", date(year, month, 1), date(year, 12, 31)
    )


def header(file: str) -> list[str]:
    return (SAMPLE / file).read_text().splitlines()[0].replace('"', "").split(",")


@pytest.mark.parametrize(
    ("file", "partition", "layout"),
    [
        ("EIA930_BALANCE_2018_Jan_Jun.csv", balance(2018, 1), "balance-2015"),
        ("EIA930_BALANCE_2018_Jul_Dec.csv", balance(2018, 2), "balance-2018"),
        ("EIA930_BALANCE_2024_Jul_Dec.csv", balance(2024, 2), "balance-2024"),
    ],
)
def test_each_published_layout_is_known(file, partition, layout):
    found, unknown = detect_layout(partition, header(file))
    assert (found.name, unknown) == (layout, [])


def test_new_column_is_reported_and_does_not_stop_the_load():
    columns = [*header("EIA930_BALANCE_2024_Jul_Dec.csv"), "Net Generation (MW) from Hydrogen"]
    found, unknown = detect_layout(balance(2024, 2), columns)
    assert found.name == "balance-2024"
    assert unknown == ["Net Generation (MW) from Hydrogen"]


def test_renamed_fuel_does_not_fall_back_to_the_layout_without_fuels():
    columns = [
        name.replace("from Natural Gas", "from Gas")
        for name in header("EIA930_BALANCE_2024_Jul_Dec.csv")
    ]
    with pytest.raises(SchemaDrift, match="Net Generation \\(MW\\) from Natural Gas"):
        detect_layout(balance(2024, 2), columns)


def test_repeated_column_is_refused():
    columns = [*header("EIA930_BALANCE_2018_Jan_Jun.csv"), "Demand (MW)"]
    with pytest.raises(SchemaDrift, match="repeated columns: Demand"):
        detect_layout(balance(2018, 1), columns)
