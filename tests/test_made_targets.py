"""Locked test rows are also found when a step or a query made what is predicted: a file only holds the columns that it
was worked out from."""

import numpy as np
import polars as pl
import pytest

import lowcodeml
from lowcodeml import actions, data, locked, portable, store_files
from lowcodeml.portable import PipelineError

ROWS = 600


def visits(first=0, last=ROWS):
    rng, n = np.random.default_rng(5), 1000
    start = pl.Series(np.datetime64("2023-01-01") + rng.integers(0, 300, n)).cast(pl.Date)
    left = start.to_numpy() + rng.integers(1, 300, n)
    every = pl.DataFrame(
        {
            "number": np.arange(n),
            "age": rng.integers(18, 90, n),
            "weight": rng.normal(70, 12, n).round(1),
            "days": rng.integers(1, 60, n),
            "visits": rng.integers(0, 40, n),
            "joined": start,
            "left": pl.Series(left).cast(pl.Date),
        }
    )
    return every.with_columns(left=pl.when(pl.col("visits") > 15).then("left"))[first:last]


def rate(name="rate", formula="visits / days"):
    return {"op": "derive", "name": name, "formula": formula}


def add(p, tmp_path, frame, name, **more):
    frame.write_csv(tmp_path / f"{name}-file.csv")
    return p.add(tmp_path / f"{name}-file.csv", name=name, **more)


def first(tmp_path, *steps, target="rate"):
    p = lowcodeml.create(tmp_path / "p", task="regression")
    add(p, tmp_path, visits(), "first")
    p.steps("first", list(steps))
    p.roles("first", **{target: "target", "number": "id"})
    return p


def test_rows(p, split):
    return set(store_files.read(p.store.path / "splits" / split["id"] / "test")["number"].to_list())


test_rows.__test__ = False


def shown(p, table):
    asked = set(p.query(f"SELECT number FROM {table}")["number"])
    assert asked == set(data.scoped_scan(p.store, table)[0].collect()["number"])
    return asked | {r["number"] for r in data.preview(p.store, table, limit=1000, imported=True)["rows"]}


OWN = "import polars as pl\n\n\ndef own(df):\n    return df.with_columns(each=pl.col('visits') / pl.col('days'))\n"

MADE = {
    "of two columns": [rate()],
    "of one column": [rate(formula="visits * 2")],
    "of what a formula made": [rate("each", "visits / days"), rate(formula="each * 7")],
    "with new names": [
        {"op": "rename", "names": {"visits": "came"}},
        rate("part", "came / days"),
        {"op": "rename", "names": {"part": "rate"}},
    ],
    "by a function": [{"op": "python", "function": "own"}, rate(formula="each * 7")],
}


@pytest.mark.parametrize("made", MADE)
def test_a_file_with_the_same_rows(tmp_path, made):
    p = first(tmp_path, target="weight")
    (p.store.path / "steps.py").write_text(OWN)
    p.allow_code()
    p.steps("first", MADE[made])
    p.roles("first", rate="target", weight="feature")
    test = test_rows(p, p.split("first"))
    assert len(test) == 120
    add(p, tmp_path, visits().with_columns(shop=pl.lit("north")), "wider")
    assert shown(p, "wider") == set(range(ROWS)) - test
    # A newer file for the table itself is taken, and the test rows stay locked in it.
    add(p, tmp_path, visits(0, 700), "first", keep_test_rows=True)
    assert shown(p, "first") == set(range(700)) - test


def test_a_file_with_only_a_part_of_what_the_target_was_made_from(tmp_path):
    """What is there already says something about the answer. Without all of it, nothing has to be locked."""
    p = first(tmp_path, rate())
    test = test_rows(p, p.split("first"))
    add(p, tmp_path, visits().drop("days"), "part")
    assert shown(p, "part") == set(range(ROWS)) - test
    add(p, tmp_path, visits().drop("days", "visits"), "nothing")
    assert shown(p, "nothing") == set(range(ROWS))


def test_the_time_from_dates(tmp_path):
    p = lowcodeml.create(tmp_path / "p", task="survival")
    add(p, tmp_path, visits(), "first")
    p.watched("first", "joined", "left", "2024-12-31")
    test = test_rows(p, p.split("first"))
    add(p, tmp_path, visits().with_columns(shop=pl.lit("north")), "wider")
    assert test and shown(p, "wider") == set(range(ROWS)) - test


COPIES = {
    "copy": lambda p: p.save_copy("first", "second"),
    "query": lambda p: p.save_query("SELECT * FROM first", "second"),
    "query that makes it": lambda p: p.save_query(
        "SELECT * EXCLUDE (rate), visits / days AS rate FROM first", "second"
    ),
    "query of a query": lambda p: (
        p.save_query("SELECT * FROM first", "between"),
        p.save_query("SELECT number, age, weight, days, visits, rate FROM between", "second"),
        actions.remove_table(p.store, "between"),
    ),
}


@pytest.mark.parametrize("how", COPIES)
def test_the_table_behind_a_copy(tmp_path, how):
    """The first table has the target only through its step. The test rows of a copy are locked there all the same."""
    p = first(tmp_path, rate())
    COPIES[how](p)
    p.roles("second", rate="target", number="id")
    test = test_rows(p, p.split("second"))
    assert test and shown(p, "first") == set(range(ROWS)) - test
    add(p, tmp_path, visits().with_columns(shop=pl.lit("north")), "wider")
    assert not shown(p, "wider") & test
    # Also when the table behind it is gone, and its file comes back.
    actions.remove_table(p.store, "first")
    p.add(tmp_path / "first-file.csv", name="again")
    assert shown(p, "again") == set(range(ROWS)) - test


def test_rows_that_a_query_no_longer_tells_apart(tmp_path):
    """With the target and an age alone nobody can say which rows of the first table they are, so a person is asked."""
    p = first(tmp_path, rate())
    p.save_query("SELECT age, rate FROM first", "second")
    p.roles("second", rate="target")
    p.split("second")
    held = p.store.table_entry("first")["locked"]
    assert held.get("ask") == ["second"] or held.get("unclear") == ["second"]


def test_the_test_rows_can_be_kept(tmp_path):
    p = first(tmp_path, rate())
    test = test_rows(p, p.split("first"))
    add(p, tmp_path, visits(0, 700).with_columns(visits=pl.col("visits") + (pl.col("number") < 40)), "next")
    p.steps("next", [rate()])
    p.roles("next", rate="target", number="id")
    assert [o["table"] for o in locked.keepable(p.store, "next")] == ["first"]
    assert test_rows(p, p.split("next", keep="first")) == test  # also those with another answer now


def test_a_file_without_what_is_predicted(tmp_path):
    p = first(tmp_path, target="weight")
    add(p, tmp_path, visits().drop("weight"), "first")
    with pytest.raises(PipelineError, match="no longer has the column weight"):
        p.split("first")


@pytest.mark.parametrize(
    "steps, found",
    [
        ([rate()], {"visits", "days"}),
        ([rate(), rate(formula="rate + age")], {"visits", "days", "age"}),
        ([rate(), {"op": "rename", "names": {"rate": "b", "age": "rate"}}], {"age"}),
        ([rate("age", "days * 2"), rate(formula="age + 1")], {"days"}),
        ([{"op": "python", "function": "own"}], {"age", "days", "visits"}),
        ([{"op": "python", "function": "own"}, rate()], {"visits", "days"}),
        ([], {"rate"}),
    ],
)
def test_the_columns_of_the_file_behind_a_column(steps, found):
    assert locked.in_file(steps, ["age", "days", "visits"], ["rate"]) == found


def test_every_kind_of_step_is_followed():
    """`locked.in_file` follows the steps that make a column or give one a new name. A new kind of step belongs in this
    list if it does neither. Otherwise `in_file` has to follow it, or test rows are shown in other files."""
    others = {
        "filter",
        "replace",
        "fill",
        "blank",
        "tidy",
        "letters",
        "drop_missing",
        "dedupe",
        "cell",
        "columns",
    }
    assert {"derive", "rename", "python"} | others == portable.STEPS
