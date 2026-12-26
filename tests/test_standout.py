"""What stands out for a number (EX-08)."""

import datetime

import numpy as np
import polars as pl
import pytest

import lowcodeml as lc
from lowcodeml import standout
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


def shops(seed, customers=150, heavy="spread", moved=None):
    """Orders of customers who buy very unequally often. Every label is a fact of the customer."""
    rng = np.random.default_rng(seed)
    often = (
        np.exp(rng.normal(size=customers))
        if heavy == "spread"
        else np.where(np.arange(customers) < 5, 60, 1.0)
    )
    who = rng.choice(customers, 6000, p=often / often.sum())
    late = rng.random(6000) < 0.5
    usual, since = rng.normal(100, 30, customers), rng.normal(0, 10, (customers, 2))
    facts = {f"c{i}": rng.integers(0, 3 + i, customers)[who].astype(str) for i in range(8)}
    price = usual[who] + since[who, late.astype(int)] + rng.normal(0, 30, 6000)
    if moved:
        price += 45 * (late & (facts["c0"] == moved))
    return price, late, who, facts


def moves(price, late, who, facts):
    """The groups that are named, by the rule of the page."""
    p = {
        (c, label): standout._by_chance(price, late, labels == label, who, "mean")
        for c, labels in facts.items()
        for label in np.unique(labels)
    }
    return {group for group, chance in p.items() if chance < standout.SURE / len(p)}


@pytest.mark.parametrize("heavy", ["spread", "a few"])
def test_an_average_of_unequal_customers_names_few_groups_by_chance(heavy):
    named = sum(bool(moves(*shops(seed, heavy=heavy))) for seed in range(100))
    assert named <= 7  # one in twenty is the aim


def test_an_average_of_unequal_customers_still_finds_what_moved():
    found = [moves(*shops(seed, moved="1")) for seed in range(20)]
    assert sum(("c0", "1") in groups for groups in found) >= 17


def test_two_customers_are_no_group():
    price, late, who, _ = shops(0)
    assert standout._by_chance(price + 500 * (late & (who < 4)), late, who < 4, who, "mean") == 1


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
