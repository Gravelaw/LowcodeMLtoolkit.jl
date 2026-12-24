"""Data contracts report every problem at once."""

import polars as pl
import pytest
from conftest import people

from lowcodeml.check import check_file, draft_contract


@pytest.fixture
def contract(project, tmp_path):
    path = tmp_path / "contract.toml"
    path.write_text(draft_contract(project.store, "people"))
    return path


def problems(source, contract) -> dict:
    return {c["check"]: c for c in check_file(source, contract)["checks"] if c["status"] != "pass"}


def test_the_original_file_and_a_file_without_the_target_pass(csv, contract):
    assert check_file(csv, contract)["status"] == "pass"
    pl.read_csv(csv).drop("left").write_csv(csv)
    assert check_file(csv, contract)["status"] == "pass"


def test_all_problems_are_reported_together(csv, contract):
    limits = "min = 200\nexpected = 400\nmax_drop_pct = 20"
    contract.write_text(contract.read_text().replace("min = 1", limits))
    bad = people(100).with_columns(
        pl.col("income").cast(pl.String), pl.lit(1).alias("id"), pl.lit("x").alias("new")
    )
    bad = bad.with_columns(
        pl.when(pl.int_range(100) == 4).then(pl.lit("lots")).otherwise("income").alias("income")
    )
    bad.rename({"city": "City name"}).write_csv(csv)
    found = problems(csv, contract)
    assert set(found) == {
        "columns.missing", "columns.extra", "rows.min", "rows.max_drop_pct", "income.type", "key.unique",
    }  # fmt: skip
    assert found["columns.missing"]["looks_renamed"] == {"city": "City name"}
    assert found["income.type"]["rows"] == [5]
    assert found["key.unique"]["actual"] == 99
    assert found["columns.extra"]["status"] == "warn"


def test_missing_values_over_the_limit(csv, contract):
    people().with_columns(city=pl.when(pl.int_range(400) < 40).then(None).otherwise("city")).write_csv(csv)
    assert problems(csv, contract)["city.missing_pct"]["actual"] == 10


def test_freshness(csv, contract):
    with open(contract, "a") as handle:
        handle.write('\n[freshness]\ncolumn = "day"\nmax_age = "2d"\n')
    assert "freshness" in problems(csv, contract)
    from datetime import date

    people().with_columns(day=pl.lit(date.today())).write_csv(csv)
    assert "freshness" not in problems(csv, contract)
