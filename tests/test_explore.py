"""Explaining a change, and the filters that define its two periods."""

import datetime as dt

import numpy as np
import polars as pl
import pytest

import lowcodeml as lc
from lowcodeml import PipelineError
from lowcodeml.explore import explain_change, last_periods, scatter, summarize


def store(tmp_path, frame: pl.DataFrame):
    p = lc.create(tmp_path / "explore")
    frame.write_parquet(tmp_path / "t.parquet")
    p.add(tmp_path / "t.parquet", "t")
    return p.store


@pytest.fixture
def sales(tmp_path):
    rng = np.random.default_rng(2)
    new = rng.random(2000) < 0.6
    region = np.where(rng.random(2000) < np.where(new, 0.6, 0.3), "north", "south")
    value = np.where(region == "north", 5.0, 2.0) + new + rng.normal(size=2000)
    month = np.where(new, "new", "old")
    # A segment that exists in one period only.
    region = np.where(new & (rng.random(2000) < 0.1), "east", region)
    return store(tmp_path, pl.DataFrame({"month": month, "region": region, "value": value}))


OLD, NEW = 'month == "old"', 'month == "new"'


def test_parts_of_an_average_add_up(sales):
    r = explain_change(sales, "t", "value", OLD, NEW, ["region"])
    assert sum(s["contribution"] for s in r["segments"]) == pytest.approx(r["estimate"])
    assert OLD in r["scope"]["note"]
    assert r["before"]["rows"] + r["after"]["rows"] == r["n"]["used"] == 2000


def test_parts_of_a_total_add_up(sales):
    r = explain_change(sales, "t", "value", OLD, NEW, ["region"], how="sum")
    df = pl.read_parquet(next(sales.path.glob("data/*/*.parquet")))
    totals = dict(df.group_by("month").agg(pl.col("value").sum()).iter_rows())
    assert r["estimate"] == pytest.approx(totals["new"] - totals["old"])
    assert sum(r["parts"].values()) == pytest.approx(r["estimate"])
    assert sum(s["contribution"] for s in r["segments"]) == pytest.approx(r["estimate"])
    east = next(s for s in r["segments"] if s["value"] == "east")
    assert east["from_average"] == 0
    assert "The total of value rose" in r["sentence"]


def test_a_change_is_in_the_test_log_once(sales):
    explain_change(sales, "t", "value", OLD, NEW, ["region"])
    again = explain_change(sales, "t", "value", OLD, NEW, [], how="sum")
    log = lc.open(sales.path).test_log()
    assert (len(log), again["repeat_of"]) == (2, 1)
    assert log[0]["p"] is not None


def test_months_of_several_years_are_flagged(tmp_path):
    days = [dt.date(y, m, d) for y in (2023, 2024) for m in (1, 2) for d in (3, 9, 20, 28)]
    s = store(tmp_path, pl.DataFrame({"Order day": days, "v": [float(i) for i in range(16)]}))
    r = explain_change(s, "t", "v", "month([Order day]) == 1", "month([Order day]) == 2", [])
    assert "2 years (2023, 2024)" in r["warnings"][0]
    assert "year([Order day]) == 2024" in r["warnings"][0]
    r = explain_change(s, "t", "v", '[Order day] < "2024-01-01"', '[Order day] >= "2024-01-01"', [])
    assert not [w for w in r["warnings"] if "years" in w]


def test_last_periods_are_ready_to_use(tmp_path):
    days = [dt.date(2024, m, d) for m in (1, 2, 3, 4) for d in range(1, 29) if (m, d) < (4, 10)]
    s = store(tmp_path, pl.DataFrame({"Order day": days, "v": [float(i) for i in range(len(days))]}))
    found = last_periods(s, "t")
    assert (found["before"]["label"], found["after"]["label"]) == ("Feb 2024", "Mar 2024")
    assert [m["full"] for m in found["months"]] == [True, True, True, False]
    r = explain_change(s, "t", "v", found["before"]["formula"], found["after"]["formula"], [])
    assert (r["before"]["rows"], r["after"]["rows"]) == (28, 28)


def test_filters_are_named_and_mistakes_are_explained(sales):
    assert scatter(sales, "t", "value", "value", where="value > 5")["scope"]["note"].endswith(
        "rows, where value > 5"
    )
    for wrong in ('value > "x"', "region > 3", "region"):
        with pytest.raises(PipelineError, match="filter"):
            summarize(sales, "t", ["region"], where=wrong)
