"""Test rows stay locked in newer versions of a file, in joined tables, in copies and in saved queries."""

import json
import time

import numpy as np
import polars as pl
import pytest

import lowcodeml
from lowcodeml import actions, blanks, data, locked, overview, portable, space, store_files, summary, taken
from lowcodeml.portable import PipelineError


def orders(first=0, last=1000, seed=3):
    rng = np.random.default_rng(seed)
    n = 2000
    size, price = rng.normal(50, 9, n).round(2), rng.uniform(1, 99, n).round(2)
    every = pl.DataFrame(
        {
            "number": np.arange(n),
            "customer": rng.integers(0, 80, n),
            "size": size,
            "price": price,
            "churn": (2 * size + price + rng.normal(0, 5, n)).round(2),
        }
    )
    return every[first:last]


@pytest.fixture
def project(tmp_path):
    p = lowcodeml.create(tmp_path / "p", task="regression")
    orders().write_csv(tmp_path / "orders.csv")
    p.add(tmp_path / "orders.csv")
    people = pl.DataFrame({"customer": range(80), "region": [f"r{i % 4}" for i in range(80)]})
    people.write_csv(tmp_path / "people.csv")
    p.add(tmp_path / "people.csv")
    p.roles("orders", churn="target", number="id")
    return p


def test_rows(p, split=None):
    split = split or data.locks(p.store.manifest())["orders"]
    return set(store_files.read(p.store.path / "splits" / split / "test")["number"].to_list())


test_rows.__test__ = False


def shown(p, table):
    """What Explore, SQL, the preview and the rows as they were imported show."""
    every = [
        set(data.scoped_scan(p.store, table)[0].collect()["number"]),
        set(p.query(f"SELECT number FROM {table}")["number"]),
        {r["number"] for r in data.preview(p.store, table, limit=1000)["rows"]},
        {r["number"] for r in data.preview(p.store, table, limit=1000, imported=True)["rows"]},
    ]
    assert len(set(map(frozenset, every[:2]))) == 1
    left_out = any(s["op"] in portable.ROW_REMOVING for s in p.store.table_entry(table)["steps"])
    assert every[2] <= every[0] and (left_out or every[3] <= every[0])
    return every[0] | every[3]


def add(p, tmp_path, frame, name, **more):
    frame.write_csv(tmp_path / f"{name}-file.csv")
    return p.add(tmp_path / f"{name}-file.csv", name=name, **more)


def test_the_file_of_next_month(project, tmp_path):
    p = project
    p.split("orders")
    test = test_rows(p)
    assert len(test) == 200
    made = add(p, tmp_path, orders(0, 1300), "next")
    notes = made["notes"] if isinstance(made, dict) else data.table_meta(p.store, "next")["notes"]
    assert any("200 of its 200 test rows were found and are locked" in n for n in notes)
    assert shown(p, "next") == set(range(1300)) - test
    assert "200 test rows are left out" in data.scoped_file(p.store, "next")[2]["note"]
    assert overview.overview(p.store, "next")["scope"]["total"] == 1100

    # A join with the newer file has none of them either, and neither has a query that is saved.
    p.combine("next", ["people"], on="customer", save="mixed")
    p.save_query("SELECT * FROM next", "kept")
    for table in ("mixed", "kept"):
        assert not shown(p, table) & test


def test_a_newer_file_with_another_column(project, tmp_path):
    p = project
    p.split("orders")
    add(p, tmp_path, orders(0, 1300).with_columns(shop=pl.lit("north")), "next")
    assert shown(p, "next") == set(range(1300)) - test_rows(p)


def test_rows_with_other_values_are_counted_as_not_found(project, tmp_path):
    p = project
    p.split("orders")
    test = test_rows(p)
    changed = sorted(test)[:10]
    later = orders(0, 1300).with_columns(
        size=pl.when(pl.col("number").is_in(changed)).then(pl.col("size") + 1).otherwise(pl.col("size"))
    )
    add(p, tmp_path, later, "next")
    assert any("190 of its 200 test rows" in n for n in data.table_meta(p.store, "next")["notes"])
    assert shown(p, "next") & test == set(changed)


def test_another_table_with_the_same_columns_is_left_alone(project, tmp_path):
    p = project
    p.split("orders")
    add(p, tmp_path, orders(seed=8), "other")
    assert "locked" not in p.store.table_entry("other")
    assert len(shown(p, "other")) == 1000


def test_a_newer_file_under_the_same_name(project, tmp_path):
    p = project
    p.split("orders")
    test = test_rows(p)
    split = data.locks(p.store.manifest())["orders"]
    first = p.store.table_entry("orders")["snapshot"]
    add(p, tmp_path, orders(0, 1300), "orders")
    assert "orders" not in data.locks(p.store.manifest())
    assert shown(p, "orders") == set(range(1300)) - test
    add(p, tmp_path, orders(0, 1500), "orders")  # and the month after that
    assert shown(p, "orders") == set(range(1500)) - test
    # The first file and its split are still needed to find them, so neither is offered for deletion.
    offered = {i["id"] for i in p.disk_space()["items"]}
    assert not offered & {f"split:{split}", f"data:{first}"}

    p.split("orders", seed=1)
    new = test_rows(p)
    assert shown(p, "orders") == set(range(1500)) - new


def test_what_was_made_before_the_split(project, tmp_path):
    p = project
    p.combine("orders", ["people"], on="customer", save="joined")
    p.save_query("SELECT * FROM orders WHERE number < 700", "fewer")
    p.save_query("SELECT number, size, churn FROM orders", "narrow")
    p.save_query("SELECT customer, count(*) AS n FROM orders GROUP BY customer", "counted")
    add(p, tmp_path, orders(0, 1300), "early")
    p.split("orders")
    test = test_rows(p)
    assert shown(p, "joined") == set(range(1000)) - test
    assert shown(p, "fewer") == set(range(700)) - test
    assert shown(p, "narrow") == set(range(1000)) - test
    assert shown(p, "early") == set(range(1300)) - test
    assert len(p.query("FROM counted")) > 70
    assert "locked in orders can be among them" in data.scoped_file(p.store, "counted")[2]["note"]


@pytest.mark.parametrize("kind", ["csv", "parquet"])
@pytest.mark.parametrize("damage", ["cut", "empty", "another", "deleted"])
@pytest.mark.parametrize(("name", "more"), [("orders", {}), ("next", {}), ("next", {"like": "orders"})])
def test_a_missing_or_damaged_original_comes_back_before_a_newer_file(tmp_path, kind, damage, name, more):
    """Without the original nobody can tell which rows of the newer file are test rows, so they would be shown."""

    def write(rows, called):
        rows.write_csv(tmp_path / called) if kind == "csv" else rows.write_parquet(tmp_path / called)
        return tmp_path / called

    p = lowcodeml.create(tmp_path / "p", task="regression")
    first = write(orders(), f"orders.{kind}")
    p.add(first, "orders")
    p.roles("orders", churn="target", number="id")
    p.split("orders")
    test = test_rows(p)
    stored = data.source_file(p.store, data.table_meta(p.store, "orders")["id"])
    whole = stored.read_bytes()
    other = write(orders(seed=8), f"other.{kind}").read_bytes()
    if damage == "deleted":  # by hand: the app keeps the file of a table with test rows
        stored.unlink()
        said = rf"deleted.*Import orders\.{kind} again"
    else:
        stored.write_bytes({"cut": whole[: len(whole) // 2], "empty": b"", "another": other}[damage])
        said = rf"copy of orders\.{kind} is damaged.*Import orders\.{kind} again"
    newer = write(orders(0, 1300), f"newer.{kind}")
    p.add(
        write(pl.DataFrame({"pet": ["cat", "dog"] * 20, "age": range(40)}), f"pets.{kind}"), "pets"
    )  # others go on
    before = p.store.manifest()
    with pytest.raises(PipelineError, match=said):
        p.add(newer, name, **more)
    assert p.store.manifest() == before
    p.add(first, "orders")
    assert stored.read_bytes() == whole and test_rows(p) == test
    p.add(newer, name, **more)
    assert shown(p, name) == set(range(1300)) - test


@pytest.mark.parametrize("damage", ["cut", "deleted"])
@pytest.mark.parametrize("made", ["query", "copy"])
def test_a_result_that_cannot_be_made_again_has_a_way_out(project, tmp_path, made, damage):
    """The table behind it was updated, so making it again gives another table."""
    p = project
    if made == "query":
        p.save_query("SELECT * FROM orders", "result")
    else:
        p.save_copy("orders", "result")
    p.roles("result", churn="target", number="id")
    p.split("result")
    add(p, tmp_path, orders(0, 1100), "orders")
    file = data.source_file(p.store, data.table_meta(p.store, "result")["id"])
    whole = file.read_bytes()
    file.unlink()
    if damage == "cut":
        file.write_bytes(whole[: len(whole) // 2])
    pets = pl.DataFrame({"pet": ["cat", "dog"] * 20, "age": range(40), "weight": range(40)})
    add(p, tmp_path, pets, "pets")  # nothing to do with it
    for name in ("next", "orders"):
        with pytest.raises(
            PipelineError, match=r"Test rows of 'result' may be in.*remove 'result' from the project"
        ):
            add(p, tmp_path, orders(0, 1300), name)
    actions.run_action(p.store, "remove_table", {"table": "result"})
    for name in ("next", "orders"):
        add(p, tmp_path, orders(0, 1300), name)
        assert len(shown(p, name)) == 1300


def test_the_old_file_of_an_updated_table_does_not_show_its_test_rows(project, tmp_path):
    p = project
    p.split("orders")
    test = test_rows(p)
    add(p, tmp_path, orders(0, 1300), "orders")
    assert shown(p, "orders") == set(range(1300)) - test
    p.add(tmp_path / "orders.csv", "old")
    assert shown(p, "old") == set(range(1000)) - test
    add(p, tmp_path, orders(0, 1200), "between")
    assert shown(p, "between") == set(range(1200)) - test


def test_a_split_of_the_joined_table_locks_its_parent(project):
    p = project
    p.combine("orders", ["people"], on="customer", save="joined")
    p.roles("joined", churn="target", number="id")
    p.split("joined")
    split = data.locks(p.store.manifest())["joined"]
    assert shown(p, "orders") == set(range(1000)) - test_rows(p, split)
    assert len(p.query("FROM people")) == 80  # it has no target, so nothing is given away


def test_a_joined_table_that_is_made_again_keeps_its_test_rows(project, tmp_path):
    p = project
    p.combine("orders", ["people"], on="customer", save="joined")
    p.roles("joined", churn="target", number="id")
    p.split("joined")
    split = data.locks(p.store.manifest())["joined"]
    test = test_rows(p, split)
    p.combine("orders", ["people"], on="customer", save="joined")
    assert data.locks(p.store.manifest())["joined"] == split

    add(p, tmp_path, orders(0, 1300), "orders")
    assert shown(p, "orders") == set(range(1300)) - test
    p.combine("orders", ["people"], on="customer", save="joined")
    assert data.table_meta(p.store, "joined")["rows"] == 1300
    assert shown(p, "joined") == set(range(1300)) - test
    p.combine("orders", ["people"], on="customer", save="twin")  # another name gets none of them
    assert data.table_meta(p.store, "twin")["rows"] == 1100


def test_cleaned_values_are_found_too(project):
    p = project
    p.steps("orders", [{"op": "blank", "columns": ["size"], "above": 60}])
    p.save_copy("orders", "clean")
    p.save_query("SELECT * FROM orders WHERE number < 900", "part")
    p.split("orders")
    for table in ("clean", "part"):
        assert not shown(p, table) & test_rows(p)


def test_the_target_is_hidden_when_rows_cannot_be_told_apart(project):
    p = project
    p.save_query("SELECT number, size * 2 AS size, churn FROM orders", "doubled")
    p.split("orders")
    seen = p.query("FROM doubled")
    assert "churn" not in seen.columns and len(seen) == 1000
    assert "churn is hidden" in data.scoped_file(p.store, "doubled")[2]["note"]
    result = overview.overview(p.store, "doubled")
    assert "churn" not in [c["name"] for c in result["columns"]]
    assert "churn" not in data.preview(p.store, "doubled")["rows"][0]
    # Made again, it comes without the test rows and with the target.
    p.save_query("SELECT number, size * 2 AS size, churn FROM orders", "doubled")
    assert "churn" in p.query("FROM doubled").columns
    assert not shown(p, "doubled") & test_rows(p)


def test_the_purpose_to_explore_opens_them(project, tmp_path):
    p = project
    p.split("orders")
    add(p, tmp_path, orders(0, 1300), "next")
    actions.set_task(p.store, "analysis")
    assert len(shown(p, "next")) == 1300


def test_a_new_split_moves_the_lock(project, tmp_path):
    p = project
    p.split("orders")
    first = test_rows(p)
    add(p, tmp_path, orders(0, 1300), "next")
    p.split("orders", seed=9)
    second = test_rows(p)
    assert first != second
    assert shown(p, "next") == set(range(1300)) - second
    assert shown(p, "orders") == set(range(1000)) - second


def test_renamed_columns_are_found_too(project, tmp_path):
    p = project
    p.rename("orders", {"churn": "gone", "size": "Size of it"})
    p.save_query('SELECT number, price, "Size of it", gone FROM orders', "asked")
    p.split("orders")
    assert not shown(p, "asked") & test_rows(p)
    # The next file can have the names of the first one, or the new ones already.
    add(p, tmp_path, orders(last=1200), "february")
    add(p, tmp_path, orders(last=1200).rename({"churn": "gone", "size": "Size of it"}), "march")
    for table in ("february", "march"):
        assert not shown(p, table) & test_rows(p) and len(shown(p, table)) == 1000


def test_a_name_that_came_after_the_split(project, tmp_path):
    p = project
    p.split("orders")
    p.rename("orders", {"churn": "gone"})
    add(p, tmp_path, orders(last=1100).rename({"churn": "gone"}), "april")
    assert not shown(p, "april") & test_rows(p)
    p.save_query("SELECT number, price, gone FROM orders", "asked")
    p.split("orders")
    held = p.store.table_entry("asked").get("locked")
    assert held is None or not shown(p, "asked") & test_rows(p)
    add(p, tmp_path, orders(last=1200).rename({"churn": "gone"}), "march")
    assert not shown(p, "march") & test_rows(p)


def test_a_hidden_target_stays_hidden_under_a_new_name(project):
    p = project
    p.save_query("SELECT number, size * 2 AS size, churn FROM orders", "doubled")
    p.split("orders")
    p.rename("doubled", {"churn": "gone"})
    assert not {"churn", "gone"} & set(p.query("FROM doubled").columns)
    for imported in (False, True):
        first = data.preview(p.store, "doubled", imported=imported)["rows"][0]
        assert not {"churn", "gone"} & set(first)
    p.steps("doubled", [*p.store.table_entry("doubled")["steps"], {"op": "filter", "formula": "size > 0"}])
    for at in (0, 1, 2):
        rows, _ = data.rows_at(p.store, "doubled", at)
        assert not {"churn", "gone"} & set(rows.collect_schema())


def test_rows_before_a_fix_come_without_test_rows(project, tmp_path):
    p = project
    p.split("orders")
    add(p, tmp_path, orders(last=1200), "february")
    p.steps("february", [{"op": "filter", "formula": "size > 0"}])
    rows, _ = data.rows_at(p.store, "february", 0)
    assert not set(rows.collect()["number"]) & test_rows(p)


@pytest.mark.parametrize(
    "query",
    [
        "SELECT number, churn AS money, size, price FROM orders",
        "SELECT number, size, price, churn * 2 AS money FROM orders WHERE price > 5",
        "SELECT number, size, price, column4 AS money FROM (FROM orders) AS t(number, customer, size, price, column4)",
        "UNPIVOT (SELECT number, customer, size, churn FROM orders) ON size, churn INTO NAME what VALUE amount",
    ],
)
def test_the_target_under_another_name(project, query):
    p = project
    p.save_query(query, "asked")
    if "UNPIVOT" not in query:
        p.save_query("SELECT number, size, price, money AS cash FROM asked", "second")
    p.split("orders")
    test = test_rows(p)
    assert not shown(p, "asked") & test and shown(p, "asked")
    if "UNPIVOT" not in query:
        assert not shown(p, "second") & test and shown(p, "second")


@pytest.mark.parametrize(
    "query",
    [
        "SELECT churn FROM orders",
        "SELECT churn AS money FROM orders",
        "SELECT churn * 2 AS money, size + 1 AS size FROM orders",
        "SELECT customer, avg(churn) AS money, avg(size) AS size FROM orders GROUP BY customer",
        "SELECT number, size * 2 AS size, churn, churn / 2 AS half FROM orders",
        "SELECT size + 1 AS a, value FROM (UNPIVOT orders ON price, churn INTO NAME what VALUE value)",
    ],
)
def test_no_findings_before_somebody_says_it_is_fine(project, query):
    p = project
    p.save_query(query, "asked")
    column = p.frame("asked").columns[-1]
    p.add_to_dashboard("board", {"table": "asked", "settings": {"across": column}})
    p.split("orders")
    r = overview.overview(p.store, "asked")
    assert not r["findings"] and not r["links"] and [q["kind"] for q in r["questions"]] == ["unsure"]
    assert overview.first_look(p.store, "asked") is None
    for ask in (
        lambda: p.stands_out("asked"),
        lambda: p.histogram("asked", column),
        lambda: p.chart("asked", across=column),
        lambda: p.summarize("asked", by=[column]),
        lambda: p.about("asked", column),
        lambda: p.compare_tables("asked", "orders"),
        lambda: p.find_groups("asked"),
    ):
        with pytest.raises(lowcodeml.PipelineError, match="can show test rows of orders") as said:
            ask()
        assert said.value.code == "unsure" and said.value.details == [{"table": "asked", "of": ["orders"]}]
    assert "can show test rows" in p.dashboard("board")["charts"][0]["problem"]
    assert "can be among them" in " ".join(p.save_file("asked", "asked.csv")["notes"])
    [answer] = r["questions"][0]["answers"]
    actions.run_action(p.store, answer["action"], {"table": "asked", **answer["params"]})
    r = overview.overview(p.store, "asked")
    assert "unsure" not in [q["kind"] for q in r["questions"]] and "Nothing is said" not in str(r["nothing"])
    assert "locked in orders can be among them" in p.histogram("asked", column)["scope"]["note"]
    assert "problem" not in p.dashboard("board")["charts"][0]
    p.roles("people", customer="target")
    p.split("people")  # another table: the answer holds
    assert not data.unsure(p.store, "asked")
    p.split("orders", seed=5)  # other rows are locked now, so it asks again
    assert data.unsure(p.store, "asked") == ["orders"]


def test_a_query_without_the_target_is_not_asked_about(project):
    p = project
    p.save_query(
        "SELECT customer, count(*) AS n, avg(price * size) AS spent FROM orders GROUP BY customer", "one"
    )
    p.save_query("SELECT * EXCLUDE (churn, customer) FROM orders", "two")
    p.save_query("SELECT size, price FROM orders", "three")
    p.split("orders")
    for table in ("one", "two", "three", "people"):
        assert not data.unsure(p.store, table) and "locked" not in p.store.table_entry(table)


def test_a_table_made_again_is_not_asked_about(project):
    p = project
    p.save_query("SELECT churn AS money FROM orders", "asked")
    p.split("orders")
    assert data.unsure(p.store, "asked")
    p.save_query("SELECT churn AS money FROM orders", "asked")
    assert not data.unsure(p.store, "asked") and len(p.query("FROM asked")) == 800


def test_a_split_of_the_newer_file_opens_nothing(project, tmp_path):
    p = project
    p.split("orders")
    first = test_rows(p)
    add(p, tmp_path, orders(0, 1300), "next")
    p.roles("next", churn="target", number="id")
    p.split("next", seed=2)
    split = data.locks(p.store.manifest())["next"]
    second = test_rows(p, split)
    assert first - second  # so the split by itself would show some of them
    both = first | second
    assert shown(p, "next") == set(range(1300)) - both
    assert shown(p, "orders") == set(range(1000)) - both
    note = data.scoped_file(p.store, "next")[2]["note"]
    assert f"the {len(both):,} test rows are left out, also those of orders" in note
    p.steps("next", [{"op": "filter", "formula": "size > 0"}])
    assert shown(p, "next") == set(range(1300)) - both
    p.save_query("SELECT * FROM next", "kept")
    assert not shown(p, "kept") & both


def test_a_split_of_a_copy_opens_nothing(project):
    p = project
    p.save_copy("orders", "copy")
    p.split("orders")
    p.roles("copy", churn="target", number="id")
    p.split("copy", seed=4)
    both = test_rows(p) | test_rows(p, data.locks(p.store.manifest())["copy"])
    assert len(both) > 200
    assert shown(p, "copy") == shown(p, "orders") == set(range(1000)) - both


def test_moving_the_project_to_the_other_storage_opens_nothing(project, tmp_path):
    p = project
    p.split("orders")
    test = test_rows(p)
    add(p, tmp_path, orders(0, 1300), "next")
    for form in ("duckdb", "parquet"):
        told = p.storage(form, convert=True)
        assert (told["other_form"], told["failed"]) == (0, [])
        assert {f.suffix for f in (p.store.path / "locked").iterdir()} == {store_files.FORMS[form]}
        assert shown(p, "next") == set(range(1300)) - test
        # A file that comes after the move is compared with the moved test rows.
        add(p, tmp_path, orders(0, 1200), f"later {form}")
        assert set(data.scoped_scan(p.store, f"later {form}")[0].collect()["number"]) == (
            set(range(1200)) - test
        )


def _renamed_copy(p):
    p.save_copy("orders", "copy")
    p.steps("copy", [{"op": "rename", "names": {"churn": "cash"}}])
    p.save_query("SELECT number, size, price, cash FROM copy", "asked")


def _renamed_join(p):
    p.combine("orders", "people", save="joined", on=["customer"])
    p.steps("joined", [{"op": "rename", "names": {"churn": "cash"}}])
    p.save_query("SELECT number, size, price, cash FROM joined", "asked")


def _query_on(first, second="SELECT number, size, price, money FROM q1"):
    def make(p):
        p.save_query(first, "q1")
        p.save_query(second, "asked")

    return make


def _made_by_a_fix(p):
    p.roles("orders", churn="feature")
    p.steps("orders", [{"op": "derive", "name": "money", "formula": "churn * 2"}])
    p.save_query("SELECT number, size, price, money FROM orders", "asked")
    p.steps("orders", [])  # a split refuses it
    p.roles("orders", churn="target")


def _renamed_since(p):
    p.steps("orders", [{"op": "rename", "names": {"churn": "cash"}}])
    p.save_query("SELECT number, size, price, cash FROM orders", "asked")
    p.steps("orders", [])


def _another_table_under_its_name(p):
    p.save_query("SELECT *, churn AS money FROM orders", "q1")
    p.save_query("SELECT number, size, price, money FROM q1", "asked")
    p.save_query("SELECT number, size AS money, price FROM orders", "q1")


def _another_table_with_its_names(p):
    p.save_query("SELECT number, size, price, churn AS money FROM orders", "q1")
    p.save_query("SELECT number, size, price, money FROM q1", "asked")
    p.save_query("SELECT number, size, price, size * 2 AS money FROM orders", "q1")


CHAINS = {
    "kept and renamed": _query_on("SELECT *, churn AS money FROM orders"),
    "kept and doubled": _query_on("SELECT *, churn * 2 AS money FROM orders"),
    "under the name of another": _query_on(
        "SELECT number, size, price, customer, churn AS region FROM orders",
        "SELECT number, size, price, region FROM q1",
    ),
    "inside a WITH": _query_on(
        "SELECT * FROM orders",
        "WITH a AS (SELECT number, size, price, churn AS money FROM q1) SELECT * FROM a",
    ),
    "the whole row": _query_on(
        "SELECT * FROM orders", "SELECT number, size, price, to_json(q1)::VARCHAR AS money FROM q1"
    ),
    "the whole row by a short name": _query_on(
        "SELECT * FROM orders", "SELECT o.number, o.size, o.price, to_json(o)::VARCHAR AS money FROM q1 AS o"
    ),
    "rows chosen by it": _query_on(
        "SELECT number, size, price FROM orders WHERE churn > 100", "SELECT number, size, price FROM q1"
    ),
    "a renamed copy": _renamed_copy,
    "a renamed join": _renamed_join,
    "made by a fix": _made_by_a_fix,
    "a name that is gone": _renamed_since,
    "another table under its name": _another_table_under_its_name,
    "another table with its names": _another_table_with_its_names,
}


@pytest.mark.parametrize("how", CHAINS)
@pytest.mark.parametrize("second", [False, True])
def test_the_target_is_followed_through_every_table_between(project, tmp_path, how, second):
    """Also when the split is of a newer file that holds the same rows."""
    p = project
    CHAINS[how](p)
    p.split("orders")
    test = test_rows(p)
    if second:
        add(p, tmp_path, orders(0, 1300), "next")
        p.roles("next", churn="target", number="id")
        p.split("next", seed=2)
        test |= test_rows(p, data.locks(p.store.manifest())["next"])
    assert shown(p, "asked") and not shown(p, "asked") & test


def test_the_second_split_asks_where_rows_cannot_be_told(project, tmp_path):
    p = project
    p.save_query("SELECT churn AS money FROM orders", "asked")
    p.save_query("SELECT number, price FROM orders", "clean")
    add(p, tmp_path, orders(0, 1300), "next")
    p.roles("next", churn="target", number="id")
    p.split("next", seed=2)
    assert data.unsure(p.store, "asked") == ["next"]
    assert not data.unsure(p.store, "clean") and len(shown(p, "clean")) == 1000


def test_a_value_moved_to_another_row_is_asked_about(project):
    p = project
    p.save_query("SELECT *, lead(churn) OVER (ORDER BY number) AS later FROM orders", "q1")
    p.save_query("SELECT number, size, price, later FROM q1", "q2")
    p.save_query("SELECT *, row_number() OVER (ORDER BY number) AS place FROM orders", "fine")
    p.split("orders")
    assert data.unsure(p.store, "q1") == data.unsure(p.store, "q2") == ["orders"]
    assert not data.unsure(p.store, "fine")


@pytest.mark.parametrize(
    ("query", "asks"),
    [
        (
            "SELECT number, size, price, lead(round(churn, 1)) OVER (ORDER BY number) AS later FROM orders",
            True,
        ),
        (
            "SELECT number, size, price, lag(churn) OVER w AS l FROM orders WINDOW w AS (ORDER BY number)",
            True,
        ),
        ("SELECT number, size, price, lead(o) OVER (ORDER BY number) AS later FROM orders o", True),
        (
            "SELECT number, size, price, lead(m) OVER (ORDER BY number) AS later "
            "FROM (SELECT *, churn * 2 AS m FROM orders)",
            True,
        ),
        ("SELECT a.number, a.size, b.churn FROM orders a JOIN orders b ON b.number = a.number + 1", True),
        ("SELECT a.number, a.size, b.churn FROM orders a ASOF JOIN orders b ON b.number > a.number", True),
        ("SELECT a.number, a.size, b.churn FROM orders a JOIN orders b USING (customer)", True),
        (
            "SELECT number, size, (SELECT max(churn) FROM orders b WHERE b.number = a.number + 1) AS m FROM orders a",
            True,
        ),
        (
            "WITH c AS (SELECT number + 1 AS number, churn FROM orders) "
            "SELECT a.number, a.size, c.churn FROM orders a JOIN c USING (number)",
            True,
        ),
        ("SELECT a.number, a.size, b.price, b.churn FROM orders a JOIN orders b USING (number)", False),
        (
            "SELECT a.number, a.size, b.price, b.churn FROM orders a JOIN orders b ON a.number = b.number",
            False,
        ),
        ("SELECT * FROM orders WHERE size < 5 UNION ALL SELECT * FROM orders WHERE size >= 5", False),
        ("WITH a AS (SELECT * FROM orders) SELECT * FROM a", False),
        ("SELECT *, row_number() OVER (ORDER BY number) AS place FROM orders", False),
        ("SELECT o.*, p.region FROM orders o JOIN people p USING (customer)", False),
        ("SELECT a.number, b.size AS next FROM orders a JOIN orders b ON b.number = a.number + 1", False),
    ],
)
def test_the_target_beside_the_values_of_another_row(project, query, asks):
    p = project
    p.roles("orders", number="id")
    p.save_query(query, "asked")
    p.split("orders")
    assert bool(data.unsure(p.store, "asked")) == asks


PLAIN = "SELECT number, customer, size, price, churn FROM orders"


@pytest.mark.parametrize(
    ("second", "locked", "asks"),
    [
        ("SELECT number + 5000 AS number, customer, size, price, churn FROM orders", 400, False),
        ("SELECT number + 5000 AS number, customer, size + 1 AS size, price, churn FROM orders", 200, True),
        (PLAIN, 400, False),
        (PLAIN + " WHERE price < 50", None, False),
    ],
)
@pytest.mark.parametrize("how", ["stack", "with others", "one query", "a query on it"])
def test_a_table_below_a_copy_of_itself(project, tmp_path, second, locked, asks, how):
    p = project
    if how == "one query":
        p.save_query(f"{PLAIN} UNION ALL {second}", "doubled")
    else:
        p.save_query(second, "moved")
        others = orders(0, 1000).with_columns(pl.col("number") + 9000, pl.col("size") * 3 + 1)
        if how == "with others":
            add(p, tmp_path, others, "others")
        p.stack(["orders", "moved", *(["others"] if how == "with others" else [])], save="doubled")
    if how == "a query on it":
        p.save_query("SELECT *, price * 2 AS twice FROM doubled", "last")
    p.split("orders")
    table = "last" if how == "a query on it" else "doubled"
    assert bool(data.unsure(p.store, table)) == asks
    test, left = test_rows(p), shown(p, table)
    assert not left & test
    if not asks:
        assert not left & {n + 5000 for n in test}
        if locked:
            assert p.store.table_entry(table)["locked"]["rows"] == locked


def test_blanks_and_earlier_overviews_do_not_show_locked_rows(project):
    p = project
    p.save_query("SELECT churn * 2 AS money, size FROM orders", "asked")
    p.save_query("SELECT customer, avg(price) AS paid FROM orders GROUP BY customer", "other")
    for table in ("asked", "other"):
        overview.overview(p.store, table)
    p.split("orders")
    assert overview.kept_overview(p.store, "asked", old=True) is None
    assert overview.kept_overview(p.store, "other", old=True)
    with pytest.raises(lowcodeml.PipelineError, match="can show test rows"):
        blanks.patterns(p.store, "asked")
    p.may_explore("asked")
    assert "can be among them" in blanks.patterns(p.store, "asked")["scope"]


def test_columns_beside_the_target_are_not_asked_about(project):
    p = project
    p.save_query("SELECT *, churn AS money FROM orders", "q1")
    p.save_query("SELECT customer, count(*) AS n, avg(price) AS paid FROM q1 GROUP BY customer", "q2")
    p.save_query("SELECT price FROM q1", "q3")
    p.split("orders")
    assert not data.unsure(p.store, "q2") and not data.unsure(p.store, "q3")


def test_an_assistant_waits_for_the_answer_of_a_person(project, tmp_path):
    """Also in a project that sends it rows."""
    p = project
    p.assistants(send="rows")
    p.save_query("SELECT churn AS money FROM orders", "asked")
    p.split("orders")
    from lowcodeml.gate import Gate
    from lowcodeml.project import ACTOR

    for tool in ("profile_table", "chart", "overview"):
        with pytest.raises(lowcodeml.PipelineError, match="can show test rows"):
            Gate(p.store, set()).check(tool, {"table": "asked"})
    token = ACTOR.set("an assistant")
    try:
        with pytest.raises(lowcodeml.PipelineError, match="can show test rows"):
            p.query("SELECT * FROM asked")
    finally:
        ACTOR.reset(token)
    assert len(p.query("SELECT * FROM asked")) == 1000
    p.may_explore("asked")
    Gate(p.store, set()).check("chart", {"table": "asked"})


def prepared_again(p, tmp_path, kind="csv", name="got", **settings):
    """The table that a model got, written to a file and added to the project like any other."""
    run = p.train("linear", **settings)
    p.save_prepared(run, tmp_path / f"{name}.{kind}")
    p.add(tmp_path / f"{name}.{kind}", name=name)
    return run


def numbers(p, table):
    """The rows of orders that Explore, SQL and the preview show in a table with their row numbers."""
    every = [
        set(data.scoped_scan(p.store, table)[0].collect()["row number"]),
        set(p.query(f'SELECT "row number" FROM {table}')["row number"]),
        {r["row number"] for r in data.preview(p.store, table, limit=1000)["rows"]},
    ]
    assert every[0] == every[1] >= every[2]
    return {n - 1 for n in every[0]}


@pytest.mark.parametrize("kind", ["csv", "parquet"])
def test_a_prepared_table_that_comes_back_keeps_its_origin(project, tmp_path, kind):
    project.split("orders", seed=1)
    first = test_rows(project)
    prepared_again(project, tmp_path, kind)
    if kind == "parquet":  # and it stays as it was given
        kept = data.source_file(project.store, data.table_meta(project.store, "got")["id"])
        assert kept.read_bytes() == (tmp_path / "got.parquet").read_bytes()
    assert numbers(project, "got") == set(range(1000)) - first
    assert data.lock_of(project.store, "got") is None  # the model never got these test rows
    assert not data.can_show(project.store, "got")
    project.split("orders", seed=2)
    second = test_rows(project)
    assert second - first and numbers(project, "got") == set(range(1000)) - first - second
    assert not data.unsure(project.store, "got") and not data.can_show(project.store, "got")
    assert "Test rows of orders stay locked" in " ".join(data.table_meta(project.store, "got")["notes"])


def test_a_prepared_table_that_comes_back_after_the_split(project, tmp_path):
    project.split("orders", seed=1)
    run = project.train("linear")
    first = test_rows(project)
    project.save_prepared(run, tmp_path / "late.csv")
    project.split("orders", seed=2)
    project.add(tmp_path / "late.csv", name="late")
    assert numbers(project, "late") == set(range(1000)) - first - test_rows(project)


def test_a_prepared_table_and_the_file_of_next_month(project, tmp_path):
    project.split("orders", seed=1)
    first = test_rows(project)
    prepared_again(project, tmp_path)
    orders(0, 1300).write_csv(tmp_path / "orders.csv")
    project.add(tmp_path / "orders.csv")
    project.split("orders", seed=2)
    second = test_rows(project)
    assert second - first and numbers(project, "got") == set(range(1000)) - first - second


def test_what_is_made_from_a_prepared_table_is_asked_about(project, tmp_path):
    project.split("orders", seed=1)
    prepared_again(project, tmp_path)
    project.save_query("SELECT * FROM got", "all_of_it")
    project.save_query("SELECT size FROM got", "no_target")
    data.save_copy(project.store, "got", "copy")
    project.split("orders", seed=2)
    assert data.unsure(project.store, "all_of_it") == data.unsure(project.store, "copy") == ["orders"]
    assert not data.unsure(project.store, "no_target")
    project.save_query("SELECT * FROM got", "later")  # made without the new test rows
    assert not data.unsure(project.store, "later")
    assert not numbers(project, "later") & test_rows(project)


def test_a_changed_file_of_a_prepared_table_is_a_stranger(project, tmp_path):
    project.split("orders", seed=1)
    run = project.train("linear")
    made = project.save_prepared(run, tmp_path / "got.csv")
    assert "A file that was changed" in " ".join(made["notes"])
    pl.read_csv(tmp_path / "got.csv").head(500).write_csv(tmp_path / "part.csv")
    project.add(tmp_path / "part.csv", name="part")
    assert "prepared" not in data.table_meta(project.store, "part")["source"]


def test_a_prepared_column_says_what_it_was_made_from(project, tmp_path):
    project.split("orders", seed=1)
    run = prepared_again(project, tmp_path)
    found = project.origin("got")
    assert f"prepared for run {run['id']} from size" in str(found["size"])
    assert "orders.csv" in str(found["churn"])


@pytest.mark.parametrize("update", [False, True])
def test_values_that_a_tree_got_unchanged_are_no_proof(tmp_path, update):
    """Trees get numbers as they are, but with blanks filled in, so a copy of their table has most test rows and not
    all of them. A person is asked, also when the file behind it was updated."""
    p = lowcodeml.create(tmp_path / "p", task="regression")
    towns = pl.Series("town", [f"t{i % 40}" for i in range(2000)])
    frame = orders(0, 2000).with_columns(towns, size=pl.when(pl.col("number") % 3 > 0).then("size"))
    frame[:1000].write_csv(tmp_path / "orders.csv")
    p.add(tmp_path / "orders.csv")
    p.roles("orders", churn="target", number="id")
    p.split("orders", seed=1)
    prep = {"numeric_missing": "median", "categories": "target"}
    p.save_prepared(p.train("random_forest", prep=prep, params={"n_estimators": 10}), tmp_path / "got.csv")
    p.add(tmp_path / "got.csv", name="got")
    found = data.table_meta(p.store, "got")["source"]["found"]
    assert found["price"] == ["price"] and "churn" in next(v for c, v in found.items() if "town" in v)
    p.save_query("SELECT * FROM got", "all_of_it")
    p.save_query('SELECT price, "town (average)" FROM got', "encoded")
    if update:
        frame[:1300].write_csv(tmp_path / "orders.csv")
        p.add(tmp_path / "orders.csv")
    p.split("orders", seed=2)
    assert not numbers(p, "got") & test_rows(p)
    assert data.unsure(p.store, "all_of_it") == data.unsure(p.store, "encoded") == ["orders"]


def test_groups_found_without_a_target(tmp_path):
    p = lowcodeml.create(tmp_path / "p", task="regression")
    orders().write_csv(tmp_path / "orders.csv")
    p.add(tmp_path / "orders.csv")
    p.roles("orders", number="id")
    p.save_prepared(p.find_groups("orders", 3), tmp_path / "got.csv")
    p.add(tmp_path / "got.csv", name="got")
    assert len(numbers(p, "got")) == 1000
    p.roles("orders", churn="target", number="id")
    p.split("orders", seed=2)
    assert numbers(p, "got") == set(range(1000)) - test_rows(p)


@pytest.mark.parametrize("model", ["linear", "random_forest"])
def test_a_split_of_the_prepared_table_locks_the_table_behind_it(project, tmp_path, model):
    p = project
    p.combine("orders", ["people"], on="customer", save="joined")
    p.split("orders", seed=1)
    first = test_rows(p)
    run = p.train(model, **({"params": {"n_estimators": 10}} if model == "random_forest" else {}))
    for name, kind in (("got", "csv"), ("other", "parquet")):
        p.save_prepared(run, tmp_path / f"{name}.{kind}")
        p.add(tmp_path / f"{name}.{kind}", name=name)
    p.roles("got", churn="target", **{"row number": "id", "fold": "ignore"})
    split = p.split("got", seed=2)["id"]
    test = store_files.read(p.store.path / "splits" / split / "test")["row number"]
    second = {n - 1 for n in test}
    assert second and not second & first
    assert numbers(p, "got") == numbers(p, "other") == set(range(1000)) - first - second
    assert "churn" in data.scoped_scan(p.store, "orders")[0].collect_schema()
    assert shown(p, "orders") == set(range(1000)) - first - second
    assert "got" in data.unsure(p.store, "joined")


def test_a_changed_file_in_place_of_a_prepared_table_is_named(project, tmp_path):
    project.split("orders", seed=1)
    prepared_again(project, tmp_path)
    assert not any("isn't recognised" in n for n in data.table_meta(project.store, "got")["notes"])
    pl.read_csv(tmp_path / "got.csv").head(500).write_csv(tmp_path / "part.csv")
    made = project.add(tmp_path / "part.csv", name="got")
    assert any("isn't recognised" in n and "orders" in n and "no longer hidden" in n for n in made["notes"])
    again = project.add(tmp_path / "got.csv", name="got")  # the right file brings the origin back
    assert "prepared" in data.table_meta(project.store, "got")["source"]
    assert not any("isn't recognised" in n for n in again["notes"])


def test_that_a_changed_prepared_table_shows_test_rows_is_said_before_and_on_update(project, tmp_path):
    """The preview says it before the file is added, and an update from the changed file says it in its answer."""
    project.split("orders", seed=1)
    prepared_again(project, tmp_path)
    file = tmp_path / "got.csv"
    look = lambda: actions.look_at_file(project.store, str(file), like="got")["warnings"]  # noqa: E731
    assert look() == [], "the right file"
    pl.read_csv(file).head(500).write_csv(file)
    [said] = look()
    assert "Test rows of orders in it would not be hidden" in said
    done = project.refresh("got")
    assert "500 rows now" in done["said"] and "Test rows of orders in it are no longer hidden" in done["said"]


def digits(first=0, last=300, cut=False):
    """Rows with very small numbers. `cut` as versions before December 2026 read them from a workbook."""
    rng = np.random.default_rng(4)
    dose = rng.uniform(1e-7, 9e-7, 400)
    frame = pl.DataFrame(
        {
            "number": np.arange(400),
            "dose": np.round(dose, 9) if cut else dose,
            "size": rng.normal(50, 9, 400).round(2),
            "churn": rng.normal(20, 5, 400).round(2),
        }
    )
    return frame[first:last]


def test_a_workbook_read_by_an_older_version(tmp_path, monkeypatch):
    p = lowcodeml.create(tmp_path / "p", task="regression")
    digits().write_excel(tmp_path / "january.xlsx")
    with monkeypatch.context() as patched:
        patched.setattr(data, "_all_digits", lambda book, sheet, skip, cells: cells)
        p.add(tmp_path / "january.xlsx", name="orders")
    assert (
        data.source_scan(p.store, "orders").collect()["dose"].cast(float).to_list()
        == digits(cut=True)["dose"].to_list()
    )
    p.roles("orders", churn="target", number="id")
    p.split("orders")
    test = test_rows(p)
    digits(last=301).write_excel(tmp_path / "february.xlsx")
    made = p.add(tmp_path / "february.xlsx", name="orders")
    assert any("60 of its 60 test rows were found" in n for n in made["notes"])
    assert shown(p, "orders") == set(range(301)) - test


def test_the_first_file_comes_back_after_another(project, tmp_path):
    p = project
    p.split("orders")
    test = test_rows(p)
    gone = min(test)
    made = add(p, tmp_path, orders().filter(pl.col("number") != gone), "orders")
    assert any("199 of its 200 test rows were found" in n for n in made["notes"])
    assert shown(p, "orders") == set(range(1000)) - test
    made = p.add(tmp_path / "orders.csv", name="orders")
    assert any("from before are in this table too: 200." in n for n in made["notes"])
    assert shown(p, "orders") == set(range(1000)) - test


@pytest.mark.parametrize("again", [False, True])
def test_every_changed_file_of_a_prepared_table_is_named(project, tmp_path, again):
    project.split("orders", seed=1)
    prepared_again(project, tmp_path)
    whole = pl.read_csv(tmp_path / "got.csv")
    for rows in (500, 490, 480):
        whole.head(rows).write_csv(tmp_path / "part.csv")
        assert actions.look_at_file(project.store, str(tmp_path / "part.csv"), like="got")["warnings"]
        if again and rows < 500:
            said = project.again("got", tmp_path / "part.csv")
            assert "Test rows of orders in it are no longer hidden" in str(said)
        else:
            made = project.add(tmp_path / "part.csv", name="got")
            assert any("Test rows of orders in it are no longer hidden" in n for n in made["notes"])


def test_a_second_copy_keeps_the_test_rows_of_a_table_that_goes(project, tmp_path):
    """The same file, a copy and a changed file, when the table with the split gets other rows or is removed."""
    p = project
    p.add(tmp_path / "orders.csv", name="twin")
    p.save_copy("orders", "copy")
    p.split("orders")
    test = test_rows(p)
    add(p, tmp_path, orders(seed=8), "orders")
    for name in ("twin", "copy"):
        assert shown(p, name) == set(range(1000)) - test
    actions.remove_table(p.store, "orders")
    for name in ("twin", "copy"):
        assert shown(p, name) == set(range(1000)) - test
    made = add(p, tmp_path, orders(0, 1200), "later")
    assert any("Test rows of orders from before are in this table too: 200." in n for n in made["notes"])
    assert shown(p, "later") == set(range(1200)) - test
    p.roles("later", churn="target", number="id")
    p.split("later", seed=5)  # of another table: it opens nothing
    assert not (shown(p, "later") | shown(p, "twin")) & test


def test_a_part_of_the_rows(project, tmp_path):
    p = project
    p.split("orders")
    test = test_rows(p)
    made = add(p, tmp_path, orders(0, 300), "few")
    found = len(test & set(range(300)))
    assert any(f"{found} of its 200 test rows" in n for n in made["notes"])
    assert shown(p, "few") == set(range(300)) - test
    # One column with another name and a new one: three columns still tell the rows apart.
    other = orders(0, 700).rename({"customer": "buyer"}).with_columns(shop=pl.lit("north"))
    add(p, tmp_path, other, "wide")
    assert shown(p, "wide") == set(range(700)) - test


def test_missing_test_rows_are_named_when_a_file_is_added_by_hand(project, tmp_path):
    p = project
    p.roles("orders", number=None)
    p.split("orders")
    changed = orders().with_columns(size=pl.col("size") + 1)
    made = add(p, tmp_path, changed, "orders")
    [said] = [n for n in made["notes"] if n.startswith(locked.NOT_FOUND)]
    assert "200 of the 200 test rows of orders" in said


def test_an_id_finds_test_rows_with_another_value(project, tmp_path):
    p = project
    p.split("orders")
    test = test_rows(p)
    changed = orders().with_columns(size=pl.col("size") + 1)
    made = add(p, tmp_path, changed, "orders")
    assert not [n for n in made["notes"] if n.startswith(locked.NOT_FOUND)]
    assert any("200 of its 200 test rows were found" in n for n in made["notes"])
    assert shown(p, "orders") == set(range(1000)) - test


def test_new_test_rows_of_a_newer_file_end_the_old_ones(project, tmp_path):
    """Else each month would take another fifth of the rows away."""
    p = project
    p.split("orders")
    for month, last in enumerate((1200, 1400, 1600)):
        add(p, tmp_path, orders(0, last), "orders")
        p.split("orders", seed=month)
        assert shown(p, "orders") == set(range(last)) - test_rows(p)
    p.save_query("SELECT * FROM orders", "kept")
    assert shown(p, "kept") == shown(p, "orders")
    # The very first rows have their own test rows all the same.
    p.add(tmp_path / "orders.csv", name="first")
    first = next(e for e in p.store.audit_log() if e["event"] == "split created")["split"]
    assert not shown(p, "first") & (test_rows(p, first) | test_rows(p))


def repeating(p, table, test):
    """The numbers of the rows that a step left out because of a test row, as the step says it: by the customer."""
    steps = p.store.table_entry(table)["steps"]
    if not (by := [s["columns"][0] for s in steps if s["op"] == "dedupe"]):
        return set()
    every = data.before_fixes(p.store, table).collect()
    customer = portable.names_before(steps, every.columns).get(by[0], by[0])
    whose = every.filter(pl.col("number").is_in(list(test)))[customer]
    left = set(every.filter(pl.col(customer).is_in(whose.implode()))["number"].to_list())
    return left - set(store_files.read(data.view_path(p.store, table))["number"].to_list())


def with_goal(p, table):
    """Predict what a formula makes of two columns, which is all that a file holds of it."""
    if "goal" not in p.frame(table).columns:
        made = {"op": "derive", "name": "goal", "formula": "churn / price"}
        p.steps(table, [*p.store.table_entry(table)["steps"], made])
    p.roles(table, goal="target", number="id", churn="ignore", price="ignore")


@pytest.mark.parametrize("seed", range(8))
@pytest.mark.parametrize("what", ["files", "files and steps", "files and a formula"])
def test_files_in_any_order(tmp_path, seed, what):
    """Files are added, updated, renamed, removed and put back, and tables get test rows of their own. No row that was
    a test row comes into sight, until its table gets new ones. Nor does one that a step left out because of it."""
    rng, steps, formula = (
        np.random.default_rng(seed),
        what == "files and steps",
        what == "files and a formula",
    )
    p = lowcodeml.create(tmp_path / "p", task="regression")
    every, names, test, done = orders(0, 600), ["a", "b", "c"], set(), []
    every.write_csv(tmp_path / "first.csv")
    p.add(tmp_path / "first.csv", name="a")
    if formula:
        with_goal(p, "a")
    else:
        p.roles("a", churn="target", number="id")
    p.split("a", seed=seed)
    test = test_rows(p, data.locks(p.store.manifest())["a"])
    live, repeats = {data.locks(p.store.manifest())["a"]: ("a", test)}, {}
    files = [tmp_path / "first.csv"]
    for turn in range(14):
        there, name = list(p.store.manifest()["tables"]), str(rng.choice(names))
        do = str(
            rng.choice(
                ["new", "back", "back", "update", "remove", "copy", "query", "rename", "split", "split"]
                + ["once", "once", "again"] * steps
            )
        )
        if do in ("new", "update"):
            first, last = sorted(rng.choice(np.arange(0, 1300, 50), 2, replace=False))
            frame = orders(int(first), int(last))
            frame = frame.filter(pl.Series(rng.random(len(frame)) > rng.choice([0, 0.02, 0.4])))
            frame = frame.sample(fraction=1.0, shuffle=bool(rng.integers(2)), seed=turn)
            frame = frame.rename({"customer": "buyer"} if rng.random() < 0.2 else {})
            kind = str(rng.choice(["csv", "parquet", "xlsx"]))
            files.append(tmp_path / f"file{turn}.{kind}")
            {"csv": frame.write_csv, "parquet": frame.write_parquet, "xlsx": frame.write_excel}[kind](
                files[-1]
            )
        try:
            if do in ("new", "back"):
                file = files[-1] if do == "new" else files[rng.integers(len(files))]
                p.add(file, name=name)
            elif do == "remove" and len(there) > 1:
                actions.remove_table(p.store, str(rng.choice(there)))
            elif do == "update" and name in there:
                p.add(files[-1], name=name, keep_test_rows=True)
            elif do == "split" and name in there:
                roles = p.store.table_entry(name)["roles"]
                if formula and roles.get("goal") != "target":
                    with_goal(p, name)
                elif "target" not in roles.values():
                    p.roles(name, churn="target", number="id")
                offers = locked.keepable(p.store, name)
                kept = offers[0] if offers and rng.random() < 0.5 else None
                made = p.split(name, seed=turn, keep=kept and kept["table"])
                new = made["id"]
                if kept:
                    assert test_rows(p, new) <= live[kept["split"]][1]
                    assert steps or len(test_rows(p, new)) >= kept["rows"]
                line = [e for e in p.store.audit_log() if e["event"] == "split created"][-1]
                assert all(live[s][0] == name for s in line["ends"] if s in live)
                live = {s: v for s, v in live.items() if s not in line["ends"]} | {
                    new: (name, test_rows(p, new))
                }
                test = set().union(*(v[1] for v in live.values()))
                repeats = {s: r for s, r in repeats.items() if s in live}
                repeats[new] = repeating(p, name, test_rows(p, new))
                assert made.get("repeats", 0) == len(repeats[new])
                dev = set(store_files.read(data.split_file(p.store, new, "dev"))["number"].to_list())
                others = set().union(*(v[1] for s, v in live.items() if s != new))
                learned = locked.learned(p.store, made)
                assert (learned["rows"] if learned else 0) == len(dev & others), (done, name)
            elif do in ("once", "again") and name in there:
                kept = [s for s in p.store.table_entry(name)["steps"] if s["op"] != "dedupe"]
                here = p.frame(name).columns
                by = "customer" if "customer" in here else "buyer"
                p.steps(name, [*kept, {"op": "dedupe", "columns": [by]}] if do == "once" else kept)
            elif do == "rename" and name in there and not formula:
                p.rename(name, {str(rng.choice(["size", "churn", "price"])): f"new{turn}"})
            elif there and name not in there:
                source = str(rng.choice(there))
                p.save_copy(source, name) if do == "copy" else p.save_query(f"SELECT * FROM {source}", name)
        except PipelineError as error:
            assert error.code in ("empty", "column_missing", "test_rows", "too_few", "invalid"), error
        done.append((do, name))
        for table in p.store.manifest()["tables"]:
            # Where no test row is found, nothing tells that the others are from the same file.
            others = set().union(*(repeats.get(s, ()) for s in data.splits_of(p.store, table)))
            seen = shown(p, table) & (test | others)
            assert not seen, (done, table, len(seen))


def test_another_table_under_the_name_of_a_removed_one(project):
    """Its rows are not locked by the numbers that test rows had in the first one."""
    p = project
    p.split("orders")
    test = test_rows(p)
    p.save_query("SELECT * FROM orders", "rest")
    actions.remove_table(p.store, "orders")
    p.save_query("SELECT * FROM rest", "orders")
    p.roles("orders", churn="target", number="id")
    made = p.split("orders")
    assert not p.store.table_entry("orders").get("locked")
    assert shown(p, "orders") == set(range(1000)) - test - test_rows(p, made["id"])


def test_a_project_of_an_older_version(project, tmp_path):
    """Its log does not say which splits a new one ended: those of the same table."""
    p = project
    p.split("orders", seed=1)
    p.split("orders", seed=2)
    test = test_rows(p)
    log = p.store.path / "audit.jsonl"
    lines = [json.loads(line) for line in log.read_text().splitlines()]
    for line in lines:
        line.pop("ends", None)
    log.write_text("".join(json.dumps(line) + "\n" for line in lines))
    actions.remove_table(p.store, "orders")
    past = locked.ended(p.store, p.store.manifest())
    assert [e.over for e in past] == [True, False]
    add(p, tmp_path, orders(0, 1200), "later")
    assert shown(p, "later") == set(range(1200)) - test


def test_deleted_files_and_another_purpose_end_the_lock(project, tmp_path):
    p = project
    p.split("orders")
    actions.remove_table(p.store, "orders")
    [item] = [i for i in space.disk_space(p.store)["items"] if i["kind"] == "table"]
    assert "nobody knows then which were test rows" in item["about"]
    space.free_space(p.store, [item["id"]])
    p.add(tmp_path / "orders.csv")
    assert len(shown(p, "orders")) == 1000

    p.roles("orders", churn="target", number="id")
    p.split("orders")
    actions.remove_table(p.store, "orders")
    actions.set_task(p.store, "analysis")
    actions.set_task(p.store, "regression")
    p.add(tmp_path / "orders.csv")
    assert len(shown(p, "orders")) == 1000


def test_a_score_says_when_its_test_rows_are_open(project, tmp_path):
    p = project

    def said(run):
        return next(m for m in summary.summary(p.store, run)["more"] if m["key"] == "tested")["text"]

    def scored(seed):
        p.split("orders", seed=seed)
        run = p.train("ridge")["id"]
        p.final_evaluation(run)
        assert "no longer closed" not in said(run)
        return run

    first = scored(1)
    second = scored(2)
    assert "no longer closed: new ones were set aside for orders since" in said(first)
    add(p, tmp_path, orders(0, 1200), "orders")
    assert "no longer closed" not in said(second)  # they stay locked in the newer rows
    actions.set_task(p.store, "analysis")
    assert "the purpose of the project was changed" in said(second)
    actions.set_task(p.store, "regression")
    assert "the purpose of the project was changed" in said(second)


def test_a_run_that_is_scored_after_its_test_rows_were_opened(project):
    p = project
    p.split("orders", seed=1)
    run = p.train("ridge")["id"]
    p.split("orders", seed=2)

    def said():
        return next(m for m in summary.summary(p.store, run)["more"] if m["key"] == "tested")["text"]

    assert "have not been opened" not in said()
    assert "no longer closed: new ones were set aside for orders" in said()
    assert "A score on them can look too good" in said()
    time.sleep(1.1)  # the log counts in seconds
    p.final_evaluation(run)
    assert "They were open already when this run was scored" in said()
    assert "from before" not in said()


def test_test_rows_of_a_table_made_from_this_one(project):
    """Most rows were left out of it by a fix, so few of the rows here are test rows of the other."""
    p = project
    p.steps("orders", [{"op": "filter", "formula": "size > 56"}])
    p.save_query("SELECT * FROM orders", "large")
    p.steps("orders", [])
    p.roles("large", churn="target", number="id")
    made = p.split("large")
    p.split("orders", seed=3)
    test = test_rows(p, made["id"])
    assert 30 < len(test) < 80
    assert not shown(p, "orders") & test


def test_the_columns_that_a_combination_copied(project, tmp_path):
    """Beside a row stand the other rows of the same customer, test rows among them."""
    p = project
    p.save_query("SELECT * FROM orders", "same")
    p.combine("orders", "same", on="customer", repeats="each", save="own")
    more = orders(0, 1200).rename({"price": "amount"})
    more.write_csv(tmp_path / "more.csv")
    p.add(tmp_path / "more.csv")
    p.combine("orders", "more", on="customer", repeats="each", save="other")
    p.split("orders")
    test = test_rows(p)
    for name, copied in (("own", "number_same"), ("other", "number_more")):
        rows = data.scoped_scan(p.store, name)[0].select("number", copied).collect()
        assert rows.height > 1000
        assert not {*rows["number"]} & test and not {*rows[copied]} & test, name


@pytest.mark.parametrize(
    ("text", "names"),
    [
        ("SELECT a, b AS b, c d, e: f + 1 FROM t AS u", {"d", "e"}),
        ('SELECT "A B" AS "C D", t.x AS X FROM t', {"c d"}),
        ("SELECT * EXCLUDE (a) REPLACE (b + 1 AS b) RENAME (c AS d) FROM t", {"b", "d"}),
        ("WITH w(x, y) AS (SELECT a, b FROM t) SELECT * FROM w", {"x", "y"}),
        ("SELECT * FROM (SELECT a FROM t) AS s(z)", {"z"}),
        ("SELECT a, b FROM t UNION ALL SELECT a, b FROM u", set()),
        ("SELECT * FROM t WHERE a > 1 UNION SELECT * FROM t WHERE b > 1", set()),
        ("SELECT a, b FROM t UNION ALL BY NAME SELECT b, a FROM t", set()),
        ("SELECT a, b FROM t UNION ALL SELECT b, a FROM t", None),
        ("SELECT * FROM t UNION ALL SELECT * FROM u", None),
        ("SELECT COLUMNS('a(.*)') AS 'b\\1' FROM t", None),
        ("PIVOT t ON a USING sum(b)", None),
    ],
)
def test_the_names_that_a_query_gives(text, names):
    assert taken.new_names(text) == names


@pytest.mark.parametrize("gone", [False, True])
def test_a_query_or_copy_of_a_joined_table(project, tmp_path, gone):
    """The test rows that were copied beside other rows come along, also when the joined table is there no more."""
    p = project
    p.save_query("SELECT * FROM orders", "same")
    p.combine("orders", "same", on="customer", repeats="each", save="own")
    more = orders(0, 1200).rename({"price": "amount"})
    more.write_csv(tmp_path / "more.csv")
    p.add(tmp_path / "more.csv")
    p.combine("orders", "more", on="customer", repeats="each", save="other")
    for name, copied in (("own", "number_same"), ("other", "number_more")):
        p.save_copy(name, f"{name} copy")
        p.save_query(f"SELECT * FROM {name} WHERE size > 50 ORDER BY {copied}", f"{name} part")
        p.save_query(f'SELECT * FROM "{name} copy"', f"{name} twice")
    p.save_query("SELECT number, size, churn FROM own", "half")
    p.save_query("SELECT number_same AS who, churn_same AS answer, size FROM own", "renamed")
    swapped = "SELECT number, number_same, churn_same AS churn, churn AS churn_same FROM own"
    p.save_query(swapped, "swapped")
    p.save_query(swapped.replace(" AS ", " "), "without as")
    p.save_query("SELECT * REPLACE (churn_same AS churn, churn AS churn_same) FROM own", "replaced")
    turned = "SELECT number, churn, number_same, churn_same FROM own WHERE size > 50 UNION ALL "
    turned += "SELECT number_same, churn_same, number, churn FROM own WHERE size <= 50"
    p.save_query(turned, "turned")
    if gone:
        actions.remove_table(p.store, "own")
        actions.remove_table(p.store, "other")
    p.split("orders")
    test = test_rows(p)
    for name, copied in (("own", "number_same"), ("other", "number_more")):
        for kind in ("copy", "part", "twice"):
            rows = data.scoped_scan(p.store, f"{name} {kind}")[0].select("number", copied).collect()
            assert rows.height > 1000
            assert not {*rows["number"]} & test and not {*rows[copied]} & test, (name, kind)
            assert "ask" not in p.store.table_entry(f"{name} {kind}")["locked"], (name, kind)
    # Only what a query took of one side counts. An answer with a new name cannot be followed, so a person is asked.
    assert not shown(p, "half") & test and "ask" not in p.store.table_entry("half")["locked"]
    for name in ("renamed", "swapped", "without as", "replaced", "turned"):
        assert p.store.table_entry(name)["locked"]["ask"] == ["orders"], name


@pytest.mark.parametrize("change", ["target", "blank", "size"])
def test_a_new_name_and_one_column_changed(project, tmp_path, change):
    """Nobody can tell whether these are the same rows. That is said, whatever came first."""

    def changed(frame):
        if change == "target":
            return frame.rename({"churn": "answer"})
        if change == "blank":
            return frame.with_columns(price=pl.lit(None, pl.Float64))
        return frame.with_columns(pl.col("size") + 1)

    p = project
    add(p, tmp_path, changed(orders()), "before")
    p.split("orders")
    add(p, tmp_path, changed(orders(0, 1100)), "after")
    [note] = [n for n in data.table_meta(p.store, "after")["notes"] if "test rows" in n]
    column = {"target": "churn", "blank": "price", "size": "size"}[change]
    assert f"200 of the 200 test rows of orders may be in this table with a change in {column}." in note
    for name in ("before", "after"):
        assert (
            "Test rows that are locked in orders can be among them"
            in data.scoped_file(p.store, name)[2]["note"]
        )


def _months(kind, month, rows=1000):
    """Rows that have nothing to do with those of another month, but numbers that start again."""
    rng = np.random.default_rng(month)

    def yes(share=0.5):
        return (rng.random(rows) < share).astype(int)

    if kind == "hours":
        days = {"day": np.repeat(np.arange(1, 43), 24)[:rows], "hour": np.tile(np.arange(24), 42)[:rows]}
        return pl.DataFrame({**days, "open": yes(), "y": yes(0.4)})
    first = {"id": np.arange(1, rows + 1)}
    if kind == "two numbers":
        return pl.DataFrame({"row": np.arange(rows), **first, "a": yes(), "b": yes(), "y": yes()})
    return pl.DataFrame(
        {**first, "plan": rng.choice([*"abc"], rows), "area": rng.choice([*"nesw"], rows), "y": yes()}
    )


@pytest.mark.parametrize("kind", ["hours", "two numbers", "groups"])
def test_numbers_that_start_again_lock_nothing(tmp_path, kind):
    p = lowcodeml.create(tmp_path / "p", task="classification")
    for month in range(5):
        add(p, tmp_path, _months(kind, month), f"m{month}")
        p.roles(f"m{month}", y="target")
        p.split(f"m{month}", seed=month)
        assert not (p.store.table_entry(f"m{month}").get("locked") or {}).get("rows")
    # A newer file with half of the first month in it is still known.
    column = "day" if kind == "hours" else "id"
    later = _months(kind, 9, 300).with_columns(pl.col(column) + 5000)
    add(p, tmp_path, pl.concat([_months(kind, 0)[:500], later]), "newer")
    found = p.store.table_entry("newer")["locked"]["from"]["m0"]
    assert not found.get("unclear") and 70 < found["found"] < 130


def test_an_update_of_a_table_with_few_different_values(tmp_path):
    """Rows that say the same can stand for each other, so nothing is lost while all are still there."""
    p = lowcodeml.create(tmp_path / "p", task="classification")

    def answers(rows, seed):
        rng = np.random.default_rng(seed)
        return pl.DataFrame({c: rng.integers(0, 2, rows) for c in ("a", "b", "c", "d", "y")})

    first, again = answers(1000, 1), answers(300, 2)
    add(p, tmp_path, first, "answers")
    p.roles("answers", y="target")
    made = p.split("answers")
    test = store_files.read(data.split_file(p.store, made["id"], "test")).drop("__row")
    add(p, tmp_path, pl.concat([first, again]), "answers", keep_test_rows=True)
    seen = data.scoped_scan(p.store, "answers")[0].drop("__row").collect()
    assert seen.height == 1100
    left = pl.concat([seen.cast(pl.Int64), test.cast(pl.Int64)]).sort(pl.all())
    assert left.equals(pl.concat([first, again]).cast(pl.Int64).sort(pl.all()))
    # They stay locked when another table gets test rows, and in the update after that.
    add(p, tmp_path, orders(), "orders")
    p.roles("orders", churn="feature", customer="target")
    actions.set_task(p.store, "regression")
    p.split("orders")
    assert data.scoped_scan(p.store, "answers")[0].collect().height == 1100
    more = pl.concat([first, again, answers(200, 3)])
    add(p, tmp_path, more, "answers", keep_test_rows=True)
    assert data.scoped_scan(p.store, "answers")[0].collect().height == 1300
    # A changed row is still refused.
    changed = more.with_columns(
        pl.when(pl.int_range(pl.len()) < 40).then(1 - pl.col("a")).otherwise("a").alias("a")
    )
    with pytest.raises(PipelineError, match="were not found in the new rows"):
        add(p, tmp_path, changed[:1000], "answers", keep_test_rows=True)


def test_a_copy_with_new_names_and_a_newer_file_with_the_old_ones(project, tmp_path):
    p = project
    p.rename("orders", {"churn": "left", "size": "area"})
    p.save_copy("orders", "copy")
    p.roles("copy", left="target", number="id")
    p.split("copy")
    test = test_rows(p, data.locks(p.store.manifest())["copy"])
    add(p, tmp_path, orders(0, 1200), "newer")
    assert len(test) == 200 and shown(p, "newer") == set(range(1200)) - test
    assert shown(p, "orders") == set(range(1000)) - test
    # And the other way round, when the newer file gets test rows and the copy is there already.
    p.roles("newer", churn="target", number="id")
    p.split("newer", seed=4)
    assert not shown(p, "copy") & (test | test_rows(p, data.locks(p.store.manifest())["newer"]))


def test_the_same_file_in_three_tables(project, tmp_path):
    """Two of them have test rows of their own: the third leaves out both, also when the first of them goes."""
    p = project
    for name in ("second", "third"):
        p.add(tmp_path / "orders.csv", name=name)
    p.roles("second", churn="target", number="id")
    p.split("orders", seed=1)
    p.split("second", seed=2)
    both = test_rows(p) | test_rows(p, data.locks(p.store.manifest())["second"])
    assert shown(p, "third") == set(range(1000)) - both
    assert f"the {len(both)} test rows are left out" in data.scoped_file(p.store, "third")[2]["note"]
    actions.remove_table(p.store, "orders")
    assert shown(p, "third") == shown(p, "second") == set(range(1000)) - both


def months(kind, month, n=1000):
    """Rows of other people each month, with few different values."""
    rng = np.random.default_rng(100 + month)
    if kind == "answers":
        columns = {f"q{i}": rng.integers(0, 2, n) for i in range(10)}
    elif kind == "people":
        columns = {
            "age": rng.integers(18, 90, n),
            "sex": rng.choice(["f", "m"], n),
            "plan": rng.choice(["a", "b"], n),
        }
    else:
        columns = {
            "age": rng.integers(18, 90, n),
            "bmi": rng.normal(26, 4, n).round(1),
            "sex": rng.choice(["f", "m"], n),
        }
    return pl.DataFrame(columns | {"left": rng.choice(["yes", "no"], n)})


@pytest.mark.parametrize("remove", [False, True])
@pytest.mark.parametrize("kind", ["answers", "people", "bodies"])
def test_other_people_with_the_same_few_values_are_not_locked(tmp_path, kind, remove):
    p = lowcodeml.create(tmp_path / "p", task="classification")
    for month in range(5):
        name = f"m{month}"
        notes = add(p, tmp_path, months(kind, month), name)["notes"]
        assert len(p.query(f"SELECT * FROM {name}")) == 1000
        assert sum("than chance gives" in n for n in notes) == (month > 0)
        p.roles(name, left="target")
        split = p.split(name, seed=month)
        assert len(p.query(f"SELECT * FROM {name}")) == 1000 - split["rows"]["test"]
        if remove:
            actions.remove_table(p.store, name)


@pytest.mark.parametrize("kind", ["answers", "bodies"])
def test_a_newer_file_with_few_values_is_still_known(tmp_path, kind):
    """Its test rows are far more than chance gives."""
    p = lowcodeml.create(tmp_path / "p", task="classification")
    add(p, tmp_path, months(kind, 0), "first")
    p.roles("first", left="target")
    split = p.split("first")
    test = store_files.read(p.store.path / "splits" / split["id"] / "test").drop(data.ROW, "left")
    made = add(p, tmp_path, pl.concat([months(kind, 0), months(kind, 1, 200)]), "next")
    assert any("newer version of first" in n for n in made["notes"])
    assert p.query('SELECT * EXCLUDE ("left") FROM next').height <= 1200 - len(test)


def test_rows_with_a_clock_are_found_again_since_it_is_a_time(tmp_path, monkeypatch):
    """Before 0.2.0b2 a clock column was text. The same rows in a newer file have it as a time of day."""
    draw = np.random.default_rng(1)
    rows = [
        f"{1 + i % 28:02}/03/2024,{h:02}:{m:02}:07,{y:.3f}"
        for i, (h, m, y) in enumerate(
            zip(draw.integers(0, 24, 300), draw.integers(0, 60, 300), draw.random(300), strict=True)
        )
    ]
    (tmp_path / "old.csv").write_text("\n".join(["day,clock,y", *rows]))
    (tmp_path / "new.csv").write_text(
        "\n".join(["day,clock,y", *rows[:200], *(f"0{i}/04/2024,0{i}:10:00,{i}" for i in range(1, 9))])
    )
    p = lowcodeml.create(tmp_path / "p", task="regression")
    with monkeypatch.context() as before:
        before.setitem(data._FORMS, "time", "^never$")
        p.add(tmp_path / "old.csv", "old")
    assert p.types("old")["clock"] in ("text", "category")
    p.roles("old", y="target")
    p.split("old", test_size=0.2)
    notes = p.add(tmp_path / "new.csv", "new")["notes"]
    assert p.types("new")["clock"] == "time"
    assert any("test rows were found and are locked" in n for n in notes), notes
