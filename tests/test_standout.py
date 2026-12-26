"""What stands out for a number (EX-08)."""

import datetime

import numpy as np
import polars as pl
import pytest

import lowcodeml as lc
from lowcodeml.portable import PipelineError


def sales(seed=0, rows=12_000, halves="West", customers=None):
    """Two years of orders. In the last three full months one region sells half as much."""
    rng = np.random.default_rng(seed)
    first = datetime.date(2023, 1, 1)
    df = pl.DataFrame(
        {
            "day": [first + datetime.timedelta(int(d)) for d in rng.integers(0, 740, rows)],
            "region": rng.choice(["North", "South", "West", "East"], rows, p=[0.3, 0.3, 0.2, 0.2]),
            "product": rng.choice(["a", "b"], rows, p=[0.95, 0.05]),
            "channel": rng.choice([f"c{i}" for i in range(8)], rows),
            "sales": rng.gamma(4, 25, rows).round(2),
        }
    )
    if customers:
        df = df.with_columns(customer_id=pl.Series(rng.integers(0, customers, rows)))
    if halves:
        late = (pl.col("region") == halves) & (pl.col("day") >= datetime.date(2024, 10, 1))
        df = df.filter(~late | pl.Series(rng.random(df.height) < 0.5))
    return df


def project(tmp_path, df):
    df.write_parquet(tmp_path / "sales.parquet")
    p = lc.create(tmp_path / "p")
    p.add(tmp_path / "sales.parquet")
    return p


@pytest.mark.parametrize("seed", range(3))
def test_the_region_that_halved_comes_first(tmp_path, seed):
    p = project(tmp_path, sales(seed))
    seen = p.stands_out("sales", "sales")
    first = seen["sentences"][0]
    assert first.startswith("Where region is West, the total of sales fell by ")
    assert "Oct 2024 to Dec 2024, compared with Jul 2024 to Sep 2024" in first  # January is not over
    assert seen["months"] == 3 and seen["spans"] == [1, 3, 6, 12]
    rows = p.stands_out("sales")
    assert "Where region is West, the number of rows fell by " in rows["sentences"][0]
    year = p.stands_out("sales", "sales", against="year")
    assert "compared with Oct 2023 to Dec 2023" in year["sentences"][0]
    drawn = p.chart("sales", **seen["chart"])
    assert drawn["kind"] == "line" and "West" in drawn["settings"]["where"]


def test_without_a_change_no_group_is_named(tmp_path):
    named = 0
    for seed in range(20):
        folder = tmp_path / str(seed)
        folder.mkdir()
        p = project(folder, sales(seed, 3000, halves=None, customers=150))
        for how in ("sum", "mean"):
            named += bool(p.stands_out("sales", "sales", how=how)["moved"])
    assert named <= 6  # one in twenty is the aim


def test_an_average_that_moved_in_one_group(tmp_path):
    df = sales(1, halves=None)
    late = (pl.col("region") == "East") & (pl.col("day") >= datetime.date(2024, 10, 1))
    p = project(tmp_path, df.with_columns(sales=pl.when(late).then(pl.col("sales") * 1.5).otherwise("sales")))
    first = p.stands_out("sales", "sales", how="mean")["sentences"][0]
    assert first.startswith("Where region is East, the average of sales rose by ")


def test_few_rows_make_no_headline(tmp_path):
    p = project(tmp_path, sales(rows=150))
    seen = p.stands_out("sales", "sales", months=1)
    assert not seen["moved"] and seen["change"] is None
    assert "fewer than 30 rows" in seen["sentences"][0]
    with pytest.raises(PipelineError, match="not a number"):
        p.stands_out("sales", "region")


def test_without_a_date_the_largest_groups_are_left(tmp_path):
    p = project(tmp_path, sales().drop("day"))
    seen = p.stands_out("sales", "sales")
    assert seen["period"] is None and seen["chart"] is None
    assert seen["sentences"][0].startswith("product = a makes up 95% of the total of sales")
