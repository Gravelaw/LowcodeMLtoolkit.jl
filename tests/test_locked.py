"""Test rows stay locked in newer versions of a file, in joined tables, in copies and in saved queries."""

import numpy as np
import polars as pl
import pytest

import lowcodeml
from lowcodeml import actions, data, overview, store_files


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
    assert every[2] <= every[0] and every[3] <= every[0]
    return every[0]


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
    p.split("orders")
    r = overview.overview(p.store, "asked")
    assert not r["findings"] and not r["links"] and [q["kind"] for q in r["questions"]] == ["unsure"]
    assert overview.first_look(p.store, "asked") is None
    with pytest.raises(lowcodeml.PipelineError, match="question in the overview"):
        p.stands_out("asked")
    [answer] = r["questions"][0]["answers"]
    actions.run_action(p.store, answer["action"], {"table": "asked", **answer["params"]})
    r = overview.overview(p.store, "asked")
    assert "unsure" not in [q["kind"] for q in r["questions"]] and "Nothing is said" not in str(r["nothing"])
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
