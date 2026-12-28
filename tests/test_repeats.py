"""Rows that a step left out because they repeat a test row stay locked with it, though they are no test rows."""

import numpy as np
import polars as pl
import pytest

import lowcodeml as lc
from lowcodeml import actions, locked, storage, store_files, training
from lowcodeml import data as tables
from lowcodeml.portable import ROW
from lowcodeml.project import read_json, write_json

DEDUPE = {"op": "dedupe"}


def people(rows=300, again=100, seed=0):
    rng = np.random.default_rng(seed)
    x = rng.normal(size=(rows, 3)).round(4)
    y = np.where(x[:, 0] + rng.normal(size=rows) > 0, "yes", "no")
    df = pl.DataFrame({"a": x[:, 0], "b": x[:, 1], "c": x[:, 2], "y": y})
    return pl.concat([df, df.head(again)])


def project(tmp_path, df, steps=(DEDUPE,), split=True, **roles):
    df.write_csv(tmp_path / "t.csv")
    p = lc.create(tmp_path / "p", task="classification")
    p.add(tmp_path / "t.csv", "t")
    p.roles("t", **({"y": "target"} | roles))
    if steps:
        p.steps("t", list(steps))
    if split:
        p.split("t")
    return p


def split_of(p, name="t"):
    return training.get_split(p.store, tables.locks(p.store.manifest())[name])


def held_rows(p):
    """The locked test rows with their values."""
    return store_files.read(tables.split_file(p.store, split_of(p)["id"], "test"))


def values(df, columns=("a", "b", "c")):
    return set(df.select(columns).rows())


def seen(p, name="t"):
    return values(p.frame(name))


def test_undoing_a_step_shows_no_copy_of_a_test_row(tmp_path):
    p = project(tmp_path, people())
    held = values(held_rows(p))
    twins = sum(row in held for row in people().tail(100).select("a", "b", "c").rows())
    assert len(held) == 60 and twins == 23
    p.steps("t", [])
    assert not held & seen(p) and p.frame("t").height == 400 - 60 - 23
    note = tables.scoped_file(p.store, "t")[2]["note"]
    assert "the 60 test rows and 23 rows that repeat them are left out" in note
    assert p.query("SELECT count(*) AS n FROM t")["n"][0] == 317
    said = tables.rows_apart(p.store, ["t"])
    assert said == "83 rows of t are left out: 60 locked test rows and 23 that repeat a test row."
    assert tables._as_imported(p.store, "t")[1]["total"] == 317


def test_another_step_beside_it_counts_only_what_it_would_show(tmp_path):
    p = project(tmp_path, people())
    p.steps("t", [DEDUPE, {"op": "filter", "formula": "a > -99"}])
    assert p.frame("t").height == 240
    assert "the 60 test rows are left out" in tables.scoped_file(p.store, "t")[2]["note"]
    lf, _ = tables.rows_at(p.store, "t", 0)  # what the window for a step shows
    assert lf.collect().height == 317


def visits(people=200, each=4, seed=1):
    rng = np.random.default_rng(seed)
    n = people * each
    x = rng.normal(size=n).round(5)
    y = np.where(rng.random(people).repeat(each) > 0.5, "yes", "no")
    who = [f"p{i}" for i in range(people) for _ in range(each)]
    return pl.DataFrame({"person": who, "x": x, "z": rng.normal(size=n).round(5), "y": y})


def test_other_rows_of_a_locked_person_come_back_with_nobody(tmp_path):
    p = project(tmp_path, visits(), [{"op": "dedupe", "columns": ["person"]}])
    held = set(held_rows(p)["person"])
    split = split_of(p)
    assert len(held) == split["rows"]["test"] == 40 and split["repeats"] == 120
    assert any(
        w.startswith("120 rows that your steps left out repeat one of the 40 test rows")
        for w in split["warnings"]
    )
    p.steps("t", [])
    assert not held & set(p.frame("t")["person"]) and p.frame("t").height == 640


def test_a_row_that_a_filter_left_out_and_that_equals_a_test_row(tmp_path):
    """The fill takes the value from the row above, so of two equal rows the filter can leave out one."""
    df = people(300, 0)
    first, second = (
        pl.concat(
            [df.head(1).with_columns(g=pl.lit(g)), df.tail(299).with_columns(g=pl.lit(None, pl.String))]
        )
        for g in ("old", "new")
    )
    steps = [{"op": "fill", "columns": ["g"], "how": "forward"}, {"op": "filter", "formula": "g == 'new'"}]
    p = project(tmp_path, pl.concat([first, second]), steps)
    held = values(held_rows(p))
    assert split_of(p)["repeats"] in (
        len(held),
        len(held) - 1,
    )  # the first row says "old" in one and "new" in the other
    p.steps("t", [])
    assert len(held & seen(p)) == len(held) - split_of(p)["repeats"]


def test_a_filter_that_leaves_out_other_rows_holds_nothing_back(tmp_path):
    p = project(tmp_path, people(300, 0), [{"op": "filter", "formula": "a > 0"}])
    test = split_of(p)["rows"]["test"]
    p.steps("t", [])
    assert "repeats" not in split_of(p) and p.frame("t").height == 300 - test


def test_a_row_that_somebodys_own_order_of_steps_left_out(tmp_path):
    """The first step takes out a row because of one that the second step takes out because of a test row."""
    df = visits(100, 4).with_columns(room=pl.col("person"), z=pl.Series([i // 2 for i in range(400)]))
    p = project(tmp_path, df, [{"op": "dedupe", "columns": ["z"]}, {"op": "dedupe", "columns": ["person"]}])
    held = set(held_rows(p)["person"])
    p.steps("t", [])
    assert not held & set(p.frame("t")["person"]) and split_of(p)["repeats"] == 3 * len(held)


def test_they_are_found_in_a_newer_file_and_are_no_test_rows(tmp_path):
    p = project(tmp_path, visits(), [{"op": "dedupe", "columns": ["person"]}])
    held = held_rows(p)
    pl.concat([visits(), visits(50, 4, 9).with_columns(person="new " + pl.col("person"))]).write_csv(
        tmp_path / "next.csv"
    )
    p.add(tmp_path / "next.csv", "next")
    entry = p.store.table_entry("next")["locked"]
    assert entry["from"]["t"]["found"] == entry["rows"] == 40 and entry["repeats"] == 120
    assert (
        not values(held, ["person"]) & values(p.frame("next"), ["person"]) and p.frame("next").height == 840
    )
    assert (
        "the 40 test rows and 120 rows that repeat them are left out"
        in tables.scoped_file(p.store, "next")[2]["note"]
    )
    p.add(tmp_path / "next.csv", "t")  # and when it takes the place of the table
    p.steps("t", [])
    assert not values(held, ["person"]) & values(p.frame("t"), ["person"])


def test_rows_that_cannot_be_told_apart_are_locked_as_often_as_they_were(tmp_path):
    rng = np.random.default_rng(3)
    df = pl.DataFrame(
        {"a": rng.integers(0, 12, 600), "b": rng.integers(0, 6, 600), "y": rng.choice(["yes", "no"], 600)}
    )
    p = project(tmp_path, df)
    split = split_of(p)
    held = values(held_rows(p), ["a", "b", "y"])
    p.steps("t", [])
    assert not held & values(p.frame("t"), ["a", "b", "y"])
    df.write_csv(tmp_path / "t.csv")
    pl.concat([df, df.head(20)]).write_csv(tmp_path / "next.csv")
    p.add(tmp_path / "next.csv", "t")
    entry = p.store.table_entry("t")["locked"]
    assert entry["rows"] + entry["repeats"] >= split["rows"]["test"] + split["repeats"]


@pytest.mark.parametrize("how", ["copy", "query", "join"])
def test_they_are_found_in_what_was_made_before(tmp_path, how):
    p = project(tmp_path, visits(), steps=(), split=False)
    if how == "copy":
        p.save_query("SELECT * FROM t", "made")
    elif how == "query":
        p.save_query("SELECT person, x, z, y FROM t WHERE x > -1", "made")
    else:
        pl.DataFrame({"person": [f"p{i}" for i in range(200)], "size": range(200)}).write_csv(
            tmp_path / "s.csv"
        )
        p.add(tmp_path / "s.csv", "s")
        p.save_query("SELECT t.*, s.size FROM t JOIN s USING (person)", "made")
    p.steps("t", [{"op": "dedupe", "columns": ["person"]}])
    p.split("t")
    held = values(held_rows(p), ["person"])
    assert not held & values(p.frame("made"), ["person"])


def test_keeping_the_test_rows_keeps_no_more_than_those(tmp_path):
    p = project(tmp_path, visits(), [{"op": "dedupe", "columns": ["person"]}])
    visits().write_csv(tmp_path / "again.csv")
    p.add(tmp_path / "again.csv", "again")
    p.roles("again", y="target")
    p.steps("again", [{"op": "dedupe", "columns": ["person"]}])
    split = p.split("again", keep="t")
    assert split["rows"]["test"] == 40 and split["repeats"] == 120


def test_the_table_goes_and_comes_back(tmp_path):
    p = project(tmp_path, visits(), [{"op": "dedupe", "columns": ["person"]}])
    held = values(held_rows(p), ["person"])
    actions.run_action(p.store, "remove_table", {"table": "t"})
    p.add(tmp_path / "t.csv", "back")
    assert not held & values(p.frame("back"), ["person"]) and p.frame("back").height == 640


def test_a_split_from_before_keeps_what_it_has_until_it_is_made_again(tmp_path):
    p = project(tmp_path, people())
    split = tables.locks(p.store.manifest())["t"]
    folder = p.store.path / "splits" / split
    store_files.find(folder / locked.REPEATS).unlink()
    write_json(
        folder / "split.json", {k: v for k, v in read_json(folder / "split.json").items() if k != "repeats"}
    )
    p.steps("t", [])
    assert p.frame("t").height == 340
    p.steps("t", [DEDUPE])
    assert p.split("t")["id"] == split
    p.steps("t", [])
    assert p.frame("t").height == 317


def test_a_new_split_opens_them(tmp_path):
    p = project(tmp_path, people())
    p.steps("t", [])
    split = p.split("t")
    assert split.get("repeats") is None and p.frame("t").height == 400 - split["rows"]["test"]


def test_nothing_is_kept_when_no_step_left_a_row_out(tmp_path):
    p = project(tmp_path, people(300, 0), steps=[{"op": "derive", "name": "d", "formula": "a * 2"}])
    split = split_of(p)
    assert "repeats" not in split and not store_files.find(
        p.store.path / "splits" / split["id"] / locked.REPEATS
    )
    assert ROW in store_files.schema(tables.split_file(p.store, split["id"], "test"))


@pytest.mark.parametrize("form", ["parquet", "duckdb"])
def test_moving_a_project_to_another_form_takes_them_along(tmp_path, form):
    p = project(tmp_path, people())
    storage.set_storage(p.store, form)
    storage.convert_storage(p.store)
    file = store_files.find(p.store.path / "splits" / split_of(p)["id"] / locked.REPEATS)
    assert file.suffix == store_files.FORMS[form]
    p.steps("t", [])
    assert p.frame("t").height == 317


def test_two_tables_can_have_the_very_same_split(tmp_path):
    """The same file twice, split with the same settings: a new split of one does not end that of the other."""
    p = project(tmp_path, people(300, 0), steps=())
    p.add(tmp_path / "t.csv", "twin")
    p.roles("twin", y="target")
    held = values(held_rows(p))
    assert p.split("twin")["id"] == split_of(p)["id"]
    p.split("t", seed=7)
    actions.run_action(p.store, "remove_table", {"table": "twin"})
    p.add(tmp_path / "t.csv", "more")
    assert not held & seen(p, "more")


def test_a_table_made_before_with_more_rows_than_the_split_saw(tmp_path):
    """Its share of test rows is far smaller than in the split, because a step left out most rows there."""
    p = project(tmp_path, visits(100, 8), steps=(), split=False)
    p.save_query("SELECT * FROM t WHERE x > -0.5", "made")
    p.roles("made", y="target")
    p.steps("t", [{"op": "dedupe", "columns": ["person"]}])
    p.split("made")
    p.split("t")
    held = values(held_rows(p), ["person"])
    assert not p.store.table_entry("made")["locked"].get("maybe")
    assert not values(held_rows(p), ["x", "z"]) & values(p.frame("made"), ["x", "z"])
    assert not held & values(p.frame("made"), ["person"])
