"""Predict from the original tables of a combination (FE-19)."""

import asyncio
import datetime as dt
import json
import os
import random
import re
import subprocess
import sys
import zipfile
from datetime import datetime, timedelta
from pathlib import Path

import duckdb
import numpy as np
import polars as pl
import pytest

import lowcodeml as lc
from lowcodeml import data, networks, one_row, originals
from lowcodeml import portable_sources as ps
from lowcodeml.cli import main
from lowcodeml.portable import PipelineError
from lowcodeml.registry import lineage


def patients(rows, seed=0, start=0):
    rng = np.random.default_rng(seed)
    age = rng.normal(50, 10, rows).round(1)
    return pl.DataFrame(
        {
            "id": np.arange(start, start + rows),
            "age": age,
            "city": rng.choice(["Oslo", "Rome", "Lima"], rows),
            "ill": np.where(age + rng.normal(0, 8, rows) > 50, "yes", "no"),
        }
    )


def visits(ids, seed=1):
    rng = np.random.default_rng(seed)
    who = rng.choice(ids, len(ids) * 4)
    return pl.DataFrame(
        {"id": who, "pain": rng.integers(0, 10, len(who)), "cost": rng.gamma(2, 30, len(who)).round(2)}
    )


@pytest.fixture
def clinic(tmp_path):
    p = lc.create(tmp_path / "work" / "clinic", task="classification")
    people = patients(300)
    people.write_csv(tmp_path / "patients.csv")
    visits(people["id"]).write_csv(tmp_path / "visits.csv")
    p.add(tmp_path / "patients.csv")
    p.add(tmp_path / "visits.csv")
    p.steps("visits", [{"op": "filter", "formula": "pain > 0"}])
    return p


def combined(p):
    """The table, with the ways that the app offers."""
    p.combine("patients", "visits", save="all", on="id")
    return ready(p)


def ready(p, table="all", **roles):
    p.roles(table, ill="target", id="id", **roles)
    p.split(table)
    return p


def new_files(folder, seed=7):
    folder.mkdir()
    people = patients(80, seed, 1000)
    people.drop("ill").write_csv(folder / "patients.csv")
    visits(people["id"], seed).write_csv(folder / "visits.csv")
    return {"patients": folder / "patients.csv", "visits": folder / "visits.csv"}


def same(one, other):
    a, b = (pl.read_csv(p).sort("id") for p in (one, other))
    assert a.columns == b.columns and a["id"].to_list() == b["id"].to_list()
    for c in a.columns:
        if a[c].dtype == pl.Float64:
            assert np.allclose(a[c], b[c], rtol=0, atol=1e-9), c
        else:
            assert a[c].to_list() == b[c].to_list(), c


@pytest.mark.parametrize("model", ["logistic", "lightgbm", "neural_network"])
def test_the_same_answers_as_the_finished_table(clinic, tmp_path, model):
    combined(clinic)
    run = clinic.train(model)
    assert run["originals"]["ready"], run["originals"]
    assert run["originals"]["first"] == "patients"
    assert [t["name"] for t in run["originals"]["tables"]] == ["patients", "visits"]
    assert "ill" not in run["originals"]["tables"][0]["columns"]
    # The rows the model learned from, by both ways.
    clinic.predict(run, "all", tmp_path / "a.csv", output="both")
    made = clinic.predict(run, {"patients": tmp_path / "patients.csv"}, tmp_path / "b.csv", output="both")
    same(tmp_path / "a.csv", tmp_path / "b.csv")
    assert "taught the model" in " ".join(made["notes"])
    assert "visits is the table in the project" in " ".join(made["notes"])
    # New ones.
    files = new_files(tmp_path / "new")
    made = clinic.predict(run, files, tmp_path / "c.csv")
    assert made["rows"] == 80 and set(made["sources"]) == {"patients", "visits"}
    assert "taught" not in " ".join(made["notes"])
    # The same by hand: put together in the project, then scored as one table.
    clinic.add(files["patients"], "patients new")
    clinic.add(files["visits"], "visits new")
    clinic.steps("visits new", clinic.store.table_entry("visits")["steps"])
    clinic.combine("patients new", "visits new", save="all new", like="all")
    clinic.predict(run, "all new", tmp_path / "d.csv")
    same(tmp_path / "c.csv", tmp_path / "d.csv")


BY_HAND = """
WITH v AS (SELECT id, avg(pain) AS pain, sum(cost)::DOUBLE AS cost FROM visits GROUP BY id)
SELECT p.*, v.pain, v.cost {more} FROM patients p LEFT JOIN v ON v.id = p.id
"""


def by_hand(p, more="", ending=""):
    p.save_query(BY_HAND.format(more=more) + ending, "all")
    return ready(p)


def test_a_query_by_hand(clinic, tmp_path):
    run = by_hand(clinic).train("logistic")
    assert run["originals"]["ready"], run["originals"]
    clinic.predict(run, "all", tmp_path / "a.csv")
    clinic.predict(
        run, {"patients": tmp_path / "patients.csv", "visits": tmp_path / "visits.csv"}, tmp_path / "b.csv"
    )
    same(tmp_path / "a.csv", tmp_path / "b.csv")


@pytest.mark.parametrize(
    ("more", "ending", "words"),
    [
        (", rank() OVER (ORDER BY p.age) AS place", "", "place is worked out from several of them"),
        (", p.age - avg(p.age) OVER () AS older", "", "older is worked out from several of them"),
        ("", "UNION ALL SELECT *, 1.0, 1.0 FROM patients", "under each other"),
        ("", "WHERE p.age > (SELECT avg(age) FROM patients)", "reads patients more than once"),
        ("", "ORDER BY p.age LIMIT 1000", "a certain number"),
        (", max(p.age) OVER (PARTITION BY p.city) AS top", "", "top is worked out"),
    ],
)
def test_a_query_that_looks_across_the_first_table_is_refused(clinic, tmp_path, more, ending, words):
    run = by_hand(clinic, more, ending).train("logistic")
    assert not run["originals"]["ready"] and words in run["originals"]["why"]
    with pytest.raises(PipelineError, match=re.escape(run["originals"]["why"][:30])):
        clinic.predict(run, {"patients": tmp_path / "patients.csv"}, tmp_path / "x.csv")


def orders(people, times):
    """Every customer comes back, but not within the first rows."""
    rng = np.random.default_rng(3)
    who = np.concatenate([rng.permutation(people) for _ in range(times)])
    price = rng.gamma(2, 30, len(who)).round(2)
    return pl.DataFrame(
        {
            "order": np.arange(len(who)),
            "customer": who,
            "price": price,
            "back": np.where(price + rng.normal(0, 20, len(who)) > 55, "yes", "no"),
        }
    )


def test_earlier_orders_of_a_customer_are_noticed_when_the_first_rows_are_all_different(tmp_path):
    p = lc.create(tmp_path / "shop", task="classification")
    orders(1200, 2).write_csv(tmp_path / "orders.csv")
    pl.DataFrame({"customer": range(1200), "since": range(1200)}).write_csv(tmp_path / "customers.csv")
    p.add(tmp_path / "orders.csv")
    p.add(tmp_path / "customers.csv")
    p.save_query(
        """SELECT o.*, c.since, count(*) OVER (PARTITION BY o.customer ORDER BY o."order") - 1 AS earlier
        FROM orders o LEFT JOIN customers c ON c.customer = o.customer""",
        "all",
    )
    p.roles("all", back="target", order="id")
    p.split("all")
    assert "earlier is worked out from several" in p.train("logistic")["originals"]["why"]
    # A trial alone notices it too, because it puts orders of the same customer in both halves.
    rows, half = originals._tried(orders(1200, 2))
    both = set(rows.filter(half)["customer"]) & set(rows.filter(~half)["customer"])
    assert len(both) >= originals.PAIRS and rows.height < 300


def test_a_fill_from_the_same_person_is_no_part_of_new_files(clinic, tmp_path):
    clinic.steps(
        "patients", [{"op": "fill", "columns": ["age"], "how": "forward", "within": ["city"], "order": "id"}]
    )
    why = combined(clinic).train("logistic")["originals"]["why"]
    assert "Blanks of age in patients were filled from other rows" in why


HARMLESS = [
    "SELECT p.id, p.age, p.city, p.ill, avg(v.cost) AS cost FROM patients p LEFT JOIN visits v USING (id) GROUP BY ALL",
    "SELECT p.id, p.age, p.ill, avg(v.cost) AS cost FROM patients p LEFT JOIN visits v ON v.id = p.id GROUP BY 1, 2, p.ill",
    """WITH a AS (SELECT *, age * 2 AS twice FROM patients) SELECT a.*, v.cost FROM a LEFT JOIN visits v ON v.id = a.id
    QUALIFY row_number() OVER (PARTITION BY a.id ORDER BY v.cost DESC) = 1""",
    "SELECT p.*, (SELECT count(*) FROM visits v WHERE v.id = p.id) AS times FROM patients p",
    """SELECT p.id, any_value(p.age) AS age, first(p.ill) AS ill, nullif(max(v.cost), 0) AS cost
    FROM patients p LEFT JOIN visits v ON v.id = p.id GROUP BY p.id""",
]


@pytest.mark.parametrize("query", HARMLESS)
def test_a_total_per_row_of_the_first_table_is_no_look_across_rows(clinic, tmp_path, query):
    clinic.save_query(query, "all")
    run = ready(clinic).train("logistic")
    assert run["originals"]["ready"], run["originals"]
    files = {"patients": tmp_path / "patients.csv", "visits": tmp_path / "visits.csv"}
    clinic.predict(run, "all", tmp_path / "a.csv")
    clinic.predict(run, files, tmp_path / "b.csv")
    same(tmp_path / "a.csv", tmp_path / "b.csv")


@pytest.mark.parametrize(
    "query",
    [
        # Harmless names on the outside, other things under them.
        "WITH a AS (SELECT city AS id, age, ill FROM patients) SELECT id, max(ill) ill, sum(age) age FROM a GROUP BY id",
        "SELECT p.*, n FROM patients p JOIN (SELECT city, count(*) n FROM patients GROUP BY 1) c USING (city)",
        "SELECT p.city, any_value(p.ill) ill, avg(v.cost) cost FROM patients p JOIN visits v USING (id) GROUP BY 1",
        "SELECT p.*, row_number() OVER () AS nr, nr * 2 AS twice FROM patients p",
        "SELECT DISTINCT ON (p.age) p.* FROM patients p",
    ],
)
def test_other_ways_to_look_across_rows(query):
    needed = ["age", "cost", "n", "twice"]
    with pytest.raises(PipelineError, match=r"across the rows of patients|more than once"):
        one_row.check(query, ["patients", "visits"], needed, lambda columns: "id" in columns)


@pytest.mark.parametrize(
    "query",
    [
        "WITH a AS (SELECT * EXCLUDE (id) FROM patients) SELECT a.*, sum(cost) OVER (PARTITION BY id) AS cost "
        "FROM a JOIN visits v ON v.pain = a.age",
        "SELECT p.* EXCLUDE (id), count(v.cost) AS cost FROM patients p LEFT JOIN visits v ON v.id = p.id GROUP BY ALL",
        "WITH a AS (SELECT v.*, p.* FROM patients p JOIN visits v ON v.id = p.id) "
        "SELECT *, sum(cost) OVER (PARTITION BY id) AS n FROM a",
    ],
)
def test_the_id_of_another_table_names_no_row(query):
    with pytest.raises(PipelineError, match="across the rows of patients"):
        one_row.check(query, ["patients", "visits"], ["age", "cost", "n"], lambda columns: "id" in columns)


@pytest.mark.parametrize(
    ("column", "words"),
    [
        ("first(v.cost)", "first() without an ORDER BY"),
        ("mode(v.cost)", "mode() without an ORDER BY"),
        ("product(v.cost)", "product()"),
        ("random()", "random()"),
        ("date_diff('day', DATE '2020-01-01', today())", "today()"),
        ("date_diff('day', any_value(p.day), current_date)", "current_date"),
        ("date_trunc('day', Current_Timestamp)", "current_timestamp"),
        ("ago('1 day')", "ago()"),
        ("max(age(p.day))", "counts up to today"),
        ("count(*) FILTER (WHERE v.pain > 1) + #1", "positional reference"),
        ("(SELECT cost FROM visits LIMIT 1)", "without an ORDER BY"),
        ("(SELECT count(*) FROM visits TABLESAMPLE 10%)", "a sample"),
        ("(SELECT count(*) FROM range(3))", "table function"),
    ],
)
def test_what_is_not_known_to_be_safe_is_refused(column, words):
    query = f"SELECT p.id, {column} AS n FROM patients p LEFT JOIN visits v ON v.id = p.id GROUP BY p.id"
    with pytest.raises(PipelineError, match=re.escape(words)):
        one_row.check(query, ["patients", "visits"], ["n"], lambda columns: "id" in columns)


@pytest.mark.parametrize("join", ["RIGHT JOIN", "FULL JOIN", "NATURAL JOIN", "POSITIONAL JOIN"])
def test_joins_that_are_not_known_to_be_safe_are_refused(join):
    on = "" if join in ("NATURAL JOIN", "POSITIONAL JOIN") else "USING (id)"
    with pytest.raises(PipelineError, match="does not know"):
        one_row.check(
            f"SELECT * FROM patients {join} visits {on}", ["patients", "visits"], [], lambda c: True
        )


LATEST = [
    """SELECT p.*, v.cost FROM patients p
    LEFT JOIN (SELECT id, arg_max(cost, day) AS cost FROM visits GROUP BY id) v ON v.id = p.id""",
    "SELECT p.*, v.cost FROM patients p ASOF LEFT JOIN visits v ON v.id = p.id AND v.day <= p.day",
    """SELECT p.*, v.cost FROM patients p LEFT JOIN visits v ON v.id = p.id
    QUALIFY row_number() OVER (PARTITION BY p.id ORDER BY v.day DESC) = 1""",
    """SELECT p.*, v.cost FROM patients p
    LEFT JOIN (SELECT id, last(cost ORDER BY day) AS cost FROM visits GROUP BY id) v ON v.id = p.id""",
    "SELECT p.*, (SELECT cost FROM visits v WHERE v.id = p.id ORDER BY day DESC LIMIT 1) AS cost FROM patients p",
]


@pytest.mark.parametrize("query", LATEST)
def test_equal_moments_in_another_table_are_refused(tmp_path, query):
    people = patients(300).with_columns(day=pl.lit(9))
    times = visits(people["id"]).sort("id").with_columns(day=pl.int_range(pl.len()).over("id") % 9)
    times.write_csv(tmp_path / "visits.csv")
    people.write_csv(tmp_path / "patients.csv")
    p = lc.create(tmp_path / "clinic", task="classification")
    p.add(tmp_path / "patients.csv")
    p.add(tmp_path / "visits.csv")
    p.save_query(query, "all")
    run = ready(p).train("logistic")
    assert run["originals"]["ready"], run["originals"]
    files = {"patients": tmp_path / "patients.csv", "visits": tmp_path / "visits.csv"}
    p.predict(run, "all", tmp_path / "a.csv")
    p.predict(run, files, tmp_path / "b.csv")
    same(tmp_path / "a.csv", tmp_path / "b.csv")
    # A new file with two visits at the last moment of one person.
    last = times.sort("id", "day").tail(1)
    pl.concat([times, last.with_columns(cost=pl.col("cost") + 50)]).write_csv(files["visits"])
    with pytest.raises(PipelineError, match="differ in cost"):
        p.predict(run, files, tmp_path / "c.csv")
    # The same at training.
    p.add(files["visits"], "visits")
    p.save_query(query, "all")
    assert "differ in cost" in ready(p).train("logistic")["originals"]["why"]


def tied(tmp_path, query, visits, needed=("kind",)):
    """The guarded queries, and the column in which visits at the same place differ."""
    files = {"patients": tmp_path / "p.parquet", "visits": tmp_path / "v.parquet"}
    pl.DataFrame({"id": [1, 2], "day": [9, 9]}).write_parquet(files["patients"])
    pl.DataFrame(visits, schema=["id", "day", "kind", "cost", "nr"], orient="row").write_parquet(
        files["visits"]
    )
    recipe = {"query": query, "first": "patients", "columns": ["id", *needed], "read": [*needed]}
    ties = originals._guarded(recipe, files)
    return ties, ps.equal_places({**recipe, "ties": ties}, files, tmp_path)


CHOICES = {
    "arg_max": "SELECT p.id, v.kind FROM patients p LEFT JOIN "
    "(SELECT id, arg_max(kind, day) AS kind FROM visits GROUP BY id) v ON v.id = p.id",
    "arg_min of a count": """WITH n AS (SELECT id, kind, count(*) AS n FROM visits GROUP BY ALL)
    SELECT p.id, arg_min(n.kind, -n.n) AS kind FROM patients p LEFT JOIN n ON n.id = p.id GROUP BY p.id""",
    "last": "SELECT p.id, last(v.kind ORDER BY v.day) AS kind FROM patients p LEFT JOIN visits v ON v.id = p.id "
    "GROUP BY p.id",
    "row_number": "SELECT p.id, v.kind FROM patients p LEFT JOIN visits v ON v.id = p.id "
    "QUALIFY row_number() OVER (PARTITION BY p.id ORDER BY v.day DESC) = 1",
    "row_number over all": """WITH l AS (SELECT * FROM visits QUALIFY row_number() OVER
    (PARTITION BY id ORDER BY day DESC) = 1) SELECT p.id, l.kind FROM patients p LEFT JOIN l ON l.id = p.id""",
    "limit": "SELECT p.id, (SELECT kind FROM visits v WHERE v.id = p.id ORDER BY day DESC LIMIT 1) AS kind FROM patients p",
    "distinct on": """SELECT p.id, l.kind FROM patients p LEFT JOIN
    (SELECT DISTINCT ON (id) * FROM visits ORDER BY id, day DESC) l ON l.id = p.id""",
    "asof": "SELECT p.id, v.kind FROM patients p ASOF LEFT JOIN visits v ON v.id = p.id AND v.day <= p.day",
    "asof using": "SELECT p.id, v.kind FROM patients p ASOF LEFT JOIN visits v USING (id, day)",
    "first_value": """SELECT p.id, v.kind FROM patients p LEFT JOIN (SELECT DISTINCT id, first_value(kind) OVER
    (PARTITION BY id ORDER BY day DESC) AS kind FROM visits) v ON v.id = p.id""",
}


@pytest.mark.parametrize("name", CHOICES)
@pytest.mark.parametrize("kinds", ["abba", "baab", "aabb", "bbab"])
def test_equal_places_are_found_in_every_order_of_the_file(tmp_path, name, kinds):
    last = [(1, 9, k, 5.0, n) for n, k in enumerate(kinds)]
    earlier = [(1, 1, "c", 5.0, 9), (2, 9, "a", 1.0, 10), (2, 8, "b", 1.0, 11)]
    if "count" in name:  # as many of a as of b
        last, earlier = [(1, n, k, 5.0, n) for n, k in enumerate("abba")], [(2, 1, "a", 1.0, 9)]
    assert tied(tmp_path, CHOICES[name], last + earlier)[1] == "kind"
    # The same kind twice at the last moment is one answer, also when a column that nobody reads differs.
    same = [(1, 9, "a", 5.0, 1), (1, 9, "a", 7.0, 2), (1, 9, "a", 5.0, 3)]
    if "count" not in name:
        assert tied(tmp_path, CHOICES[name], same + earlier)[1] is None


PICKED = [  # one row, or one value `x`, `y` per person: `{k}` is the place, `{o}` the order, `{f}` the frame
    "(SELECT id, arg_max(kind, day) AS x, max(cost) AS y FROM visits GROUP BY id)",
    "(SELECT id, first(kind ORDER BY {o}) AS x, last(cost ORDER BY {o}) AS y FROM visits GROUP BY id)",
    "(SELECT id, string_agg(kind, ',' ORDER BY {o}) AS x, any_value(cost ORDER BY {o}) AS y FROM visits GROUP BY id)",
    "(SELECT id, mode(kind ORDER BY {o}) AS x, count(*) AS y FROM visits GROUP BY id)",
    "(SELECT id, kind AS x, cost AS y FROM visits QUALIFY row_number() OVER (PARTITION BY id ORDER BY {o}) = {k})",
    """(SELECT id, x, y FROM (SELECT id, kind AS x, cost AS y, row_number() OVER (PARTITION BY id ORDER BY {o}) AS rn
    FROM visits) WHERE rn = {k})""",
    """(SELECT id, max(x) AS x, sum(y) AS y FROM (SELECT id, kind AS x, cost AS y,
    row_number() OVER (PARTITION BY id ORDER BY {o}) AS rn FROM visits) WHERE rn <= {k} GROUP BY id)""",
    """(SELECT id, max(x) AS x, sum(y * rn) AS y FROM (SELECT id, kind AS x, cost AS y,
    row_number() OVER (PARTITION BY id ORDER BY {o}) AS rn FROM visits) GROUP BY id)""",
    """(SELECT id, max(x) AS x, sum(y) AS y FROM (SELECT id, kind AS x, cost AS y,
    row_number() OVER (PARTITION BY id ORDER BY {o}) AS rn FROM visits) WHERE rn < {k} + 0 OR rn < 3 GROUP BY id)""",
    """(SELECT id, max(kind) AS x, sum(cost) AS y FROM (FROM visits
    QUALIFY row_number() OVER (PARTITION BY id ORDER BY {o}) BETWEEN {k} AND 3) GROUP BY id)""",
    "(SELECT DISTINCT ON (id) id, kind AS x, cost AS y FROM visits ORDER BY id, {o})",
    "(SELECT DISTINCT ON (id) id, kind AS x, * EXCLUDE (id, kind), cost AS y FROM visits ORDER BY 1, {o})",
    """(SELECT DISTINCT id, first_value(kind) OVER (PARTITION BY id ORDER BY {o}) AS x,
    nth_value(cost, {k}) OVER (PARTITION BY id ORDER BY {o} ROWS BETWEEN UNBOUNDED PRECEDING AND UNBOUNDED FOLLOWING) AS y
    FROM visits)""",
    """(SELECT id, max(x) AS x, max(y) AS y FROM (SELECT id, lag(kind, {k}) OVER (PARTITION BY id ORDER BY {o}) AS x,
    sum(cost) OVER (PARTITION BY id ORDER BY {o} {f}) AS y FROM visits) GROUP BY id)""",
    """(SELECT id, max(t) AS y, max(kind) AS x FROM (SELECT *, sum(cost) OVER (PARTITION BY id ORDER BY {o} {f}) AS t
    FROM visits) WHERE kind = 'b' GROUP BY id)""",
    """(SELECT id, max(p) AS x, count(*) AS y FROM (SELECT *, lead(kind) OVER (PARTITION BY id ORDER BY {o}) AS p
    FROM visits) WHERE cost > 5 GROUP BY id)""",
    """(SELECT id, kind AS x, n AS y FROM (SELECT id, kind, count(*) AS n FROM visits GROUP BY ALL)
    QUALIFY row_number() OVER (PARTITION BY id ORDER BY n DESC) = {k})""",
    """(SELECT id, max(q) AS y, max(kind) AS x FROM (SELECT id, kind, ntile(2) OVER (PARTITION BY id ORDER BY {o}) AS q
    FROM visits) WHERE q = 1 GROUP BY id)""",
    """(SELECT id, count(*) AS y, max(kind) AS x FROM (SELECT DISTINCT * EXCLUDE (nr) FROM (SELECT *,
    row_number() OVER (PARTITION BY id ORDER BY {o}) AS rn FROM visits)) GROUP BY id)""",
]
BESIDE = [  # the same without a table of its own
    "(SELECT kind FROM visits v WHERE v.id = p.id ORDER BY {o} LIMIT 1)",
    "(SELECT kind FROM visits v WHERE v.id = p.id ORDER BY {o} LIMIT 1 OFFSET {k})",
    "(SELECT sum(cost)::VARCHAR FROM (SELECT * FROM visits v WHERE v.id = p.id ORDER BY {o} LIMIT {k}))",
]
MADE = [
    "v.x AS a, v.y AS b",
    "v.x = 'b' AS a, abs(v.y - 5) AS b",
    "coalesce(v.x, 'none') || p.day AS a, greatest(v.y, 5) AS b",
    "CASE WHEN v.x IN ('a', 'c') THEN 1 ELSE 0 END AS a, 1 AS b",
    "1 AS a, v.y > 1 AS b",
]


WHOLE = [  # the row as one value, which reads every column
    "struct_extract(v, 'kind') AS a, 1 AS b",
    "to_json(v) AS a, 1 AS b",
    "1 AS a, length(v::VARCHAR) AS b",
]
LAST = [
    "(SELECT * FROM visits QUALIFY row_number() OVER (PARTITION BY id ORDER BY {o}) = {k})",
    "(SELECT DISTINCT ON (id) * FROM visits ORDER BY id, {o})",
]


def any_query(draw) -> str:
    places = {
        "o": draw.choice(
            ["day", "day DESC", "day DESC, cost", "day // 2, kind DESC", "cost NULLS FIRST, day, kind"]
        ),
        "k": draw.choice([1, 1, 2, 3]),
        "f": draw.choice(["", "ROWS UNBOUNDED PRECEDING", "ROWS BETWEEN 1 PRECEDING AND CURRENT ROW"]),
    }
    made, kind = draw.choice(MADE), draw.random()
    if kind < 0.12:
        limit = draw.choice(BESIDE).format(**places)
        return f"SELECT p.id, {made.replace('v.x', limit).replace('v.y', 'p.day')} FROM patients p"
    if kind < 0.3:
        on = draw.choice(["ON v.id = p.id AND v.day <= p.day", "USING (id, day)"])
        made = made.replace("v.x", "v.kind").replace("v.y", "v.cost")
        return f"SELECT p.id, {made} FROM patients p ASOF LEFT JOIN visits v {on}"
    if kind < 0.4:
        last = draw.choice(LAST).format(**places)
        return f"SELECT p.id, {draw.choice(WHOLE)} FROM patients p LEFT JOIN {last} v ON v.id = p.id"
    return f"SELECT p.id, {made} FROM patients p LEFT JOIN {draw.choice(PICKED).format(**places)} v ON v.id = p.id"


def in_all_orders(folder, seed: int, orders: int = 30) -> tuple[str, str | None, bool]:
    """A random query over random visits with ties: the query, why it is refused, and whether the order of the file
    changes what it gives."""
    draw = random.Random(seed)
    query = any_query(draw)
    days = draw.choice([3, 6, 12])
    rows = [
        (p, draw.randrange(days), draw.choice("abc"), draw.choice([1, 5, 9, None]), n)
        for p in range(4)
        for n in range(draw.randrange(5))
    ]
    visits = pl.DataFrame(
        rows, schema=["id", "day", "kind", "cost", "nr"], orient="row", infer_schema_length=None
    )
    visits = visits.cast(
        {"id": pl.Int64, "day": pl.Int64, "kind": pl.String, "cost": pl.Int64, "nr": pl.Int64}
    )
    files = {"patients": folder / "p.parquet", "visits": folder / "v.parquet"}
    pl.DataFrame({"id": range(5), "day": [2, 9, 4, 0, 5]}).write_parquet(files["patients"])
    visits.write_parquet(files["visits"])
    recipe = {"query": query, "first": "patients", "columns": ["id", "a", "b"], "read": ["a", "b"]}
    one_row.check(query, ["patients", "visits"], ["a", "b"], lambda columns: "id" in columns)
    recipe["ties"] = originals._guarded(recipe, files)
    why = ps.equal_places(recipe, files, folder)
    seen = []
    with duckdb.connect(":memory:") as tables:
        for name, path in files.items():
            tables.execute(f"CREATE TABLE {name} AS SELECT * FROM read_parquet({ps.as_text(path)})")
        for at in range(orders):
            seen.append(tables.execute(f"SELECT * FROM ({query}) ORDER BY id").fetchall())
            tables.execute(f"CREATE OR REPLACE TABLE visits AS FROM visits ORDER BY hash(id, nr, {at})")
    return query, why, any(one != seen[0] for one in seen)


def test_no_answer_depends_on_the_order_of_a_file(tmp_path):
    found = [in_all_orders(tmp_path, seed) for seed in range(40)]
    assert [query for query, why, differs in found if differs and not why] == []
    assert sum(why is None for _, why, _ in found) > 15  # and it does not simply refuse everything


@pytest.mark.parametrize("asked", ["rn < 3", "rn <= 2", "rn BETWEEN 1 AND 2"])
def test_only_ties_at_the_places_asked_for_count(tmp_path, asked):
    query = f"""SELECT p.id, v.kind FROM patients p LEFT JOIN (SELECT id, max(kind) AS kind FROM (SELECT *, row_number()
    OVER (PARTITION BY id ORDER BY day DESC) AS rn FROM visits) WHERE {asked} GROUP BY id) v ON v.id = p.id"""
    known = [(1, 9, "a", 5.0, 1), (1, 8, "b", 5.0, 2)]
    assert tied(tmp_path, query, [*known, (1, 1, "a", 5.0, 3), (1, 1, "b", 5.0, 4)])[1] is None
    assert tied(tmp_path, query, [*known, (1, 8, "c", 5.0, 3)])[1] == "kind"


def test_ranks_and_running_totals_take_equal_places_together(tmp_path):
    rows = [(1, 9, "a", 5.0, 1), (1, 9, "b", 7.0, 2), (2, 9, "a", 1.0, 3)]
    query = """SELECT p.id, v.r, v.t FROM patients p LEFT JOIN (SELECT id, rank() OVER (PARTITION BY id ORDER BY day) AS r,
    sum(cost) OVER (PARTITION BY id ORDER BY day{}) AS t FROM visits) v ON v.id = p.id"""
    assert tied(tmp_path, query.format(""), rows, ("r", "t"))[0] == []
    assert tied(tmp_path, query.format(" ROWS UNBOUNDED PRECEDING"), rows, ("r", "t"))[1] == "cost"


@pytest.mark.parametrize(
    ("query", "words"),
    [
        (
            "SELECT * FROM patients p ASOF JOIN visits v ON id = v.id AND v.day <= p.day",
            "ASOF JOIN whose conditions",
        ),
        (
            "SELECT p.*, v.n FROM patients p LEFT JOIN (SELECT id, last_value(kind) OVER (PARTITION BY id ORDER BY day) AS n "
            "FROM visits) v ON v.id = p.id",
            "ROWS BETWEEN",
        ),
        (
            "SELECT p.id, arg_max(v.kind, v.day, 2) AS n FROM patients p JOIN visits v ON v.id = p.id GROUP BY p.id",
            "several values",
        ),
    ],
)
def test_orders_that_cannot_be_looked_through_are_refused(query, words):
    with pytest.raises(PipelineError, match=words):
        one_row.check(query, ["patients", "visits"], ["n"], lambda columns: "id" in columns)


def test_not_a_number_is_a_blank_in_new_files_too(tmp_path):
    people = patients(300).with_columns(
        weight=pl.when(pl.col("id") % 7 == 0).then(float("nan")).otherwise(pl.col("age") * 2)
    )
    people.write_parquet(tmp_path / "patients.parquet")
    p = lc.create(tmp_path / "clinic", task="classification")
    p.add(tmp_path / "patients.parquet")
    run = ready(p, "patients").train("logistic")
    p.predict(run, "patients", tmp_path / "a.csv")
    p.predict(run, tmp_path / "patients.parquet", tmp_path / "b.csv")
    same(tmp_path / "a.csv", tmp_path / "b.csv")


@pytest.mark.parametrize("again", ["{}.0", "{} "])
def test_one_number_written_in_two_ways_names_no_row(tmp_path, again):
    people = patients(300)
    code = [str(n + 1000) if n < 250 else again.format(n + 750) for n in range(300)]
    people.with_columns(code=pl.Series(code)).write_csv(tmp_path / "patients.csv")
    p = lc.create(tmp_path / "clinic", task="classification")
    p.add(tmp_path / "patients.csv")
    p.save_query("SELECT *, avg(age) OVER (PARTITION BY code) AS usual FROM patients", "all")
    assert (
        "usual is worked out from several" in ready(p, code="feature").train("logistic")["originals"]["why"]
    )


def test_a_repeated_id_in_a_new_file_is_refused(clinic, tmp_path):
    clinic.save_query("SELECT p.*, count(*) OVER (PARTITION BY p.id) AS times FROM patients p", "all")
    ready(clinic)
    run = clinic.train("logistic")
    assert run["originals"]["ready"], run["originals"]
    files = {"patients": new_files(tmp_path / "new")["patients"]}
    clinic.predict(run, files, tmp_path / "a.csv")
    people = pl.read_csv(files["patients"])
    pl.concat([people, people[4:5]]).write_csv(files["patients"])
    with pytest.raises(
        PipelineError, match=r"id must be different in every row, as at training. Rows 5 and 81 have the same"
    ):
        clinic.predict(run, files, tmp_path / "a.csv")


def test_rows_that_get_lost_need_an_id(clinic):
    clinic.save_query("SELECT * FROM patients WHERE age > 45", "all")
    assert ready(clinic).train("logistic")["originals"]["ready"]
    clinic.roles("all", id="ignore")
    clinic.split("all")
    assert "Set a column that names the rows as the id" in clinic.train("logistic")["originals"]["why"]


def test_a_sample_in_a_query_can_be_split(clinic):
    clinic.save_query("SELECT * FROM patients USING SAMPLE 200 ROWS", "all")
    assert "a sample" in ready(clinic).train("logistic")["originals"]["why"]


def test_answers_stand_in_the_order_of_the_file(clinic, tmp_path):
    by_hand(clinic)
    clinic.roles("all", id="ignore")
    clinic.split("all")
    run = clinic.train("logistic")
    assert run["originals"]["ready"], run["originals"]
    out = tmp_path / "x.csv"
    clinic.predict(
        run, {"patients": tmp_path / "patients.csv", "visits": tmp_path / "visits.csv"}, out, output="both"
    )
    assert "id" not in pl.read_csv(out).columns
    one = clinic.predict  # each row alone gives the answer that stands in its place
    people = pl.read_csv(tmp_path / "patients.csv")
    for at in (0, 17, 160, 299):
        people[at : at + 1].write_csv(tmp_path / "one.csv")
        one(
            run,
            {"patients": tmp_path / "one.csv", "visits": tmp_path / "visits.csv"},
            tmp_path / "y.csv",
            output="both",
        )
        assert pl.read_csv(tmp_path / "y.csv").rows() == [pl.read_csv(out).row(at)]


@pytest.mark.parametrize("hand", [False, True])
def test_columns_that_the_model_ignores_may_be_absent(tmp_path, hand):
    p = lc.create(tmp_path / "work" / "clinic", task="classification")
    people = patients(300).with_columns(phone=pl.lit("x") + pl.col("id").cast(pl.String))
    people.write_csv(tmp_path / "patients.csv")
    visits(people["id"]).with_columns(nurse=pl.lit("Ann")).write_csv(tmp_path / "visits.csv")
    p.add(tmp_path / "patients.csv")
    p.add(tmp_path / "visits.csv")
    if hand:
        by_hand(p)
        p.roles("all", phone="ignore")
    else:
        p.combine(
            "patients", "visits", save="all", on="id", measures={"pain": ["average"], "cost": ["average"]}
        )
        ready(p, phone="ignore")
    p.split("all")
    run = p.train("logistic")
    assert run["originals"]["ready"], run["originals"]
    asked = {t["name"]: t["columns"] for t in run["originals"]["tables"]}
    assert asked == {"patients": ["id", "age", "city"], "visits": ["id", "pain", "cost"]}
    files = new_files(tmp_path / "new")
    p.predict(run, files, tmp_path / "a.csv")
    pl.read_csv(files["patients"]).drop("age").write_csv(files["patients"])
    with pytest.raises(PipelineError, match="the column age is missing"):
        p.predict(run, files, tmp_path / "a.csv")


def test_a_model_from_before_the_query_was_read_says_to_train_again(clinic, tmp_path):
    run = combined(clinic).train("logistic")
    path = next((clinic.store.path / "runs").glob("*/sources.json"))
    path.write_text(
        json.dumps({**json.loads(path.read_text(encoding="utf-8")), "format": 1}), encoding="utf-8"
    )
    with pytest.raises(PipelineError, match="Train it again"):
        clinic.predict(run, {"patients": tmp_path / "patients.csv"}, tmp_path / "x.csv")


def test_a_newer_file_in_the_project_does_not_stop_the_older_combination(clinic, tmp_path):
    combined(clinic)
    before = clinic.train("logistic")
    files = new_files(tmp_path / "june")
    clinic.add(files["patients"], "patients")  # next month's rows, with the same fixes
    clinic.add(files["visits"], "visits")
    run = clinic.train("logistic", params={"C": 0.5})
    assert run["originals"]["ready"], run["originals"]
    assert [t["imported"] for t in run["originals"]["tables"]] == [
        t["imported"] for t in before["originals"]["tables"]
    ]
    clinic.predict(run, files, tmp_path / "from_files.csv")
    clinic.predict(run, {"patients": "patients", "visits": "visits"}, tmp_path / "from_tables.csv")
    assert (tmp_path / "from_files.csv").read_bytes() == (tmp_path / "from_tables.csv").read_bytes()

    clinic.steps("visits", [])  # another fix is another table
    changed = clinic.train("logistic", params={"C": 0.2})
    assert "visits changed after the tables were put together" in changed["originals"]["why"]


def test_tables_that_cannot_be_given_again_are_named(clinic, tmp_path):
    clinic.save_query("SELECT * FROM visits", "copied")
    clinic.combine("patients", "copied", save="all", on="id")
    assert "copied is itself made from other tables" in ready(clinic).train("logistic")["originals"]["why"]

    clinic.combine("patients", "visits", save="second", on="id")
    clinic.steps("visits", [])
    run = ready(clinic, "second").train("logistic")
    assert "visits changed after the tables were put together" in run["originals"]["why"]
    plain = ready(clinic, "patients").train("logistic")
    assert "originals" not in plain
    with pytest.raises(PipelineError, match="did not learn from tables that were put together"):
        clinic.predict(plain, {"patients": tmp_path / "patients.csv"}, tmp_path / "x.csv")


def test_what_is_wrong_with_the_files_is_said(clinic, tmp_path):
    run = combined(clinic).train("logistic")
    files, out = new_files(tmp_path / "new"), tmp_path / "x.csv"
    broken = tmp_path / "broken.csv"
    pl.read_csv(files["visits"]).with_columns(pl.lit("high").alias("pain")).write_csv(broken)
    fewer = tmp_path / "fewer.csv"
    pl.read_csv(files["patients"]).drop("age").write_csv(fewer)
    for given, words in (
        ({**files, "visits": broken}, "visits: some values do not fit"),
        ({**files, "patients": fewer}, "patients: the column age is missing"),
        ({"visits": files["visits"]}, "Give the new rows of patients"),
        ({**files, "doctors": broken}, "does not know a table doctors"),
    ):
        with pytest.raises(PipelineError, match=words):
            clinic.predict(run, given, out)
    assert not out.exists()


def test_a_changed_visits_file_is_scored_again(clinic, tmp_path):
    run = combined(clinic).train("logistic")
    files, out = new_files(tmp_path / "new"), tmp_path / "x.csv"
    first = clinic.predict(run, files, out, run_key="monday")
    assert clinic.predict(run, files, out, run_key="monday")["unchanged"]
    visits(np.arange(1000, 1080), 99).write_csv(files["visits"])
    again = clinic.predict(run, files, out, run_key="monday")
    assert not again["unchanged"] and again["output_sha256"] != first["output_sha256"]
    seen = lineage(clinic.store, out)["predictions"]["sources"]
    assert seen == again["sources"] and seen["visits"]["sha256"] != first["sources"]["visits"]["sha256"]


def test_a_packed_model_and_the_command(clinic, tmp_path, monkeypatch, capsys):
    run = combined(clinic).train("logistic")
    clinic.register(run, "ill")
    pack = tmp_path / "ill.lcml"
    project = str(clinic.store.path)
    assert main(["model", "package", "ill@1", "--out", str(pack), "-p", project]) == 0
    with zipfile.ZipFile(pack) as archive:
        kept = archive.read("sources.json").decode()
    assert "GROUP BY" in kept and "Tromsø" not in kept and "Oslo" not in kept
    files = new_files(tmp_path / "new")
    clinic.predict(run, files, tmp_path / "a.csv")
    away = tmp_path / "away"
    away.mkdir()
    monkeypatch.chdir(away)
    tables = [a for n, f in files.items() for a in ("--table", f"{n}={f}")]
    assert main(["score", "--model", str(pack), *tables, "--out", "b.csv"]) == 0
    same(tmp_path / "a.csv", away / "b.csv")
    # The first table with --in, and the visits of the project.
    line = ["score", "--run", run["id"], "--in", str(files["patients"]), "-p", project, "--out", "c.csv"]
    assert main([*line, "--table", f"visits={files['visits']}"]) == 0
    same(tmp_path / "a.csv", away / "c.csv")
    capsys.readouterr()

    inbox = tmp_path / "inbox"
    for day in ("monday", "tuesday"):
        new_files(inbox / day) if inbox.is_dir() else (inbox.mkdir(), new_files(inbox / day))
    (inbox / "tuesday" / "visits.csv").unlink()  # still to come
    asked = ["score", "--model", str(pack), "--inbox", str(inbox), "--out", "results", "--once"]
    asked += ["--settle", "0"]
    assert main(asked) == 0
    assert [p.name for p in (away / "results").glob("*.csv")] == ["monday.csv"]
    same(tmp_path / "a.csv", away / "results" / "monday.csv")
    before = (away / "results" / "monday.csv").stat().st_mtime_ns
    visits(np.arange(1000, 1080), 7).write_csv(inbox / "tuesday" / "visits.csv")
    assert main(asked) == 0
    assert (away / "results" / "tuesday.csv").is_file()
    assert (away / "results" / "monday.csv").stat().st_mtime_ns == before
    capsys.readouterr()

    # A folder that cannot be read is named, and the ones after it are scored.
    (inbox / "broken").mkdir()
    (inbox / "broken" / "patients.parquet").write_text("id,age\n1,2\n")
    (inbox / "broken" / "visits.csv").write_bytes((inbox / "monday" / "visits.csv").read_bytes())
    new_files(inbox / "double")
    (inbox / "double" / "patients.txt").write_bytes((inbox / "double" / "patients.csv").read_bytes())
    assert main([*asked, "--output", "probability"]) == 3
    told = capsys.readouterr().err
    assert "patients.parquet is not a Parquet file" in told and "patients.csv and patients.txt" in told
    assert "Traceback" not in told
    # Something else was asked for, so the earlier files do not count.
    assert pl.read_csv(away / "results" / "monday.csv")["ill"].dtype == pl.Float64
    line = ["score", "--model", str(pack), "--in", str(inbox / "broken" / "patients.parquet")]
    assert main([*line, "--table", f"visits={files['visits']}", "--out", "d.csv"]) == 3
    assert "is not a Parquet file" in capsys.readouterr().err


DAY = 86400


@pytest.fixture(scope="module")
def cards(tmp_path_factory):
    """Payments of 60 cards over 60 days, and the ones from 27 February on as new rows."""
    folder, rng = tmp_path_factory.mktemp("cards"), random.Random(1)
    start, rows = datetime(2025, 1, 1), []
    for card in range(60):
        for day in range(60):
            busy = rng.random() < 0.05
            for _ in range(rng.randint(5, 9) if busy else rng.randint(0, 2)):
                moment = start + timedelta(days=day, seconds=rng.randrange(DAY))
                fraud = "yes" if busy and rng.random() < 0.7 else "no"
                rows.append((card, moment, round(rng.uniform(5, 50), 2), fraud))
    rows.sort(key=lambda r: r[1])
    full = pl.DataFrame(rows, schema=["card", "moment", "amount", "fraud"], orient="row").with_row_index(
        "payment"
    )
    new = pl.col("moment") >= datetime(2025, 2, 27)
    full.write_csv(folder / "full.csv")
    full.filter(~new).write_csv(folder / "hist.csv")
    full.filter(new).drop("fraud").write_csv(folder / "new.csv")
    full.filter(new).write_csv(folder / "only new.csv")
    return folder


def by_time(folder, where, **settings):
    p = lc.create(where, task="classification")
    p.add(folder / "hist.csv", "payments")
    p.add(folder / "hist.csv", "earlier")
    p.combine("payments", "earlier", save="ready", on="card", known_by="moment", dated="moment", **settings)
    p.roles("ready", payment="id", fraud="target", moment="time", card="ignore")
    p.split("ready", strategy="time", folds=3)
    run = p.train("logistic")
    assert run["originals"]["ready"], run["originals"]
    return p, run


SUMMARY = {"repeats": "summary", "measures": {"amount": ["total", "average"]}}


@pytest.mark.parametrize(
    ("settings", "begins"),
    [
        (SUMMARY | {"back": "1 days"}, "rows from 26 February 2025, 0"),
        (SUMMARY | {"back": "7 days"}, "rows from 20 February 2025, 0"),
        (SUMMARY | {"back": "30 days"}, "rows from 28 January 2025, 0"),
        (SUMMARY, "rows from 1 January 2025, 0"),
        ({"repeats": "latest"}, None),
    ],
)
def test_a_table_that_ends_before_the_new_rows_is_named(cards, tmp_path, settings, begins):
    p, run = by_time(cards, tmp_path / "p", **settings)

    def said(**files) -> str:
        given = {"payments": cards / "new.csv"} | {k: cards / f"{v}.csv" for k, v in files.items()}
        return " ".join(p.predict(run, given, tmp_path / "out.csv")["notes"])

    count = pl.read_csv(cards / "new.csv").height
    for notes in (said(), said(earlier="hist")):
        assert "earlier ends on 26 February 2025, 23:" in notes
        assert f"All {count} rows of payments are later" in notes and "earlier begins" not in notes
    notes = said(earlier="only new")
    assert "earlier ends" not in notes
    assert begins in notes if begins else "earlier begins" not in notes
    notes = said(earlier="full")
    assert "earlier ends" not in notes and "earlier begins" not in notes


def test_every_way_to_predict_says_that_a_table_ends_too_early(cards, tmp_path, capsys):
    p, run = by_time(cards, tmp_path / "p", **SUMMARY, back="7 days")
    out = p.export(run, tmp_path / "exported")
    folder = Path(out["path"] if isinstance(out, dict) else out)
    given = [f"payments={cards / 'new.csv'}", f"earlier={cards / 'hist.csv'}"]
    done = subprocess.run(
        [sys.executable, "predict.py", *given], cwd=folder, capture_output=True, text=True, encoding="utf-8"
    )
    assert done.returncode == 0, done.stderr
    assert "earlier ends on 26 February 2025" in done.stdout

    p.register(run, "fraud")
    line = ["score", "--project", str(p.store.path), "--model", "fraud@1", "--in", str(cards / "new.csv")]
    line += ["--table", f"earlier={cards / 'hist.csv'}", "--out", str(tmp_path / "b.csv")]
    capsys.readouterr()
    assert main(line) == 0
    told = capsys.readouterr()
    assert "earlier ends on 26 February 2025" in told.out + told.err

    # A model from before says that it cannot tell.
    path = p.store.path / "runs" / run["id"] / "sources.json"
    recipe = json.loads(path.read_text(encoding="utf-8"))
    del recipe["times"]
    path.write_text(json.dumps(recipe), encoding="utf-8")
    files = {"payments": cards / "new.csv", "earlier": cards / "hist.csv"}
    assert "trained before the app could notice" in " ".join(
        p.predict(run, files, tmp_path / "a.csv")["notes"]
    )


def test_the_nearest_row_a_period_and_numbers_that_count_up(tmp_path):
    rng = np.random.default_rng(2)
    at = np.arange(400)
    people = pl.DataFrame({"nr": at, "step": at * 10, "ill": rng.choice(["yes", "no"], 400)})
    people.write_csv(tmp_path / "people.csv")
    people.with_columns(pl.col("step") + 4000).drop("ill").write_csv(tmp_path / "new.csv")
    other = pl.DataFrame({"begin": at * 10, "end": at * 10 + 9, "heat": rng.normal(0, 1, 400).round(2)})
    other.write_csv(tmp_path / "heat.csv")
    for settings in ({"repeats": "nearest"}, {"repeats": "period", "until": "end"}):
        p = lc.create(tmp_path / settings["repeats"], task="classification")
        p.add(tmp_path / "people.csv")
        p.add(tmp_path / "heat.csv")
        p.combine("people", "heat", save="ready", on=[], known_by="step", dated="begin", **settings)
        p.roles("ready", nr="id", ill="target")
        p.split("ready")
        run = p.train("logistic")
        assert run["originals"]["ready"], run["originals"]
        notes = " ".join(p.predict(run, {"people": tmp_path / "people.csv"}, tmp_path / "a.csv")["notes"])
        assert "heat ends" not in notes and "heat begins" not in notes
        if settings["repeats"] == "nearest":
            notes = " ".join(p.predict(run, {"people": tmp_path / "new.csv"}, tmp_path / "a.csv")["notes"])
            assert (
                "heat ends on 3,990. All 400 rows of people are later, so what they get may be out of date"
                in notes
            )
        else:  # nothing covers any of the new rows, and that is why
            with pytest.raises(
                PipelineError, match=r"No row of people finds anything in heat\. heat ends on 3,999"
            ):
                p.predict(run, {"people": tmp_path / "new.csv"}, tmp_path / "a.csv")


def test_one_hole_in_the_past_does_not_silence_the_note(tmp_path):
    def at(days):
        return pl.Series([float(d * DAY) for d in days])

    daily = [d for d in range(400) if d % 7 < 5]
    assert ps.quiet(at(daily)) == 3 * DAY
    assert ps.quiet(at([d for d in daily if not 100 < d < 160])) == 3 * DAY
    assert ps.quiet(at([d for d in daily if not (100 < d < 160 or 200 < d < 230)])) == 3 * DAY
    assert ps.quiet(at([0, 31, 59, 90, 120, 151] * 3)) == 31 * DAY  # many rows on one day are one moment
    assert ps.quiet(at([5])) is None

    # Of a few stretches nobody can say which are usual.
    assert ps.quiet(at([0, 40, 60, 62, 63])) == 40 * DAY

    # Monthly results that arrive on time are enough for daily rows. When two months are missing, they are not.
    months = [datetime(2024 + m // 12, m % 12 + 1, 1) for m in range(14)]
    days = [datetime(2025, 2, 3) + timedelta(days=d) for d in range(24)]
    files = {"days": tmp_path / "d.parquet", "results": tmp_path / "r.parquet"}
    pl.DataFrame({"day": days}).write_parquet(files["days"])
    pl.DataFrame({"day": months}).write_parquet(files["results"])
    time = {
        "tables": ["results"],
        "to": "days",
        "known_by": "day",
        "dated": "day",
        "until": None,
        "rows_back": None,
    }
    time |= {"repeats": "summary", "dates": True, "back": 90 * DAY, "delay": 0}
    recipe = {"times": ps.learn_times([time], files)}
    assert ps.late_words(recipe, files) == {}
    pl.DataFrame({"day": months[:-2]}).write_parquet(files["results"])
    said = ps.late_words(recipe, files)["results"]
    assert said.startswith("results ends on 1 December 2024. All 24 rows of days are later")
    # The last value needs one earlier row, not all of them. Rows without a date are no later rows.
    pl.DataFrame({"day": [*days, *[None] * 6]}).write_parquet(files["days"])
    said = ps.late_words(recipe, files)["results"]
    assert "24 of 30 rows of days are later" in said
    recipe["times"][0]["repeats"] = "latest"
    pl.DataFrame({"day": [datetime(2025, 1, d) for d in range(1, 30)]}).write_parquet(files["results"])
    recipe["times"][0]["quiet"] = float(DAY)
    assert "begins" not in ps.late_words(recipe, files).get("results", "")
    recipe["times"][0]["repeats"] = "summary"
    assert "results begins on 1 January 2025" in ps.late_words(recipe, files)["results"]


def test_ids_that_match_nothing_are_noticed(clinic, tmp_path):
    run = combined(clinic).train("logistic")
    clinic.register(run, "ill")
    recipe = json.loads((clinic.store.path / "runs" / run["id"] / "sources.json").read_text())
    missed, of = recipe["unmatched"]["visits"]
    people, seen = pl.read_csv(tmp_path / "patients.csv"), pl.read_csv(tmp_path / "visits.csv")
    kept = set(seen.filter(pl.col("pain") > 0)["id"])
    assert (missed, of) == (sum(i not in kept for i in people["id"]), 300)

    files = new_files(tmp_path / "new")
    assert not [n for n in clinic.predict(run, files, tmp_path / "a.csv")["notes"] if "find nothing" in n]
    visited = pl.read_csv(files["visits"])
    visited.filter(pl.col("id") < 1040).write_csv(files["visits"])
    notes = clinic.predict(run, files, tmp_path / "a.csv")["notes"]
    assert any("of 80 rows of patients find nothing in visits" in n for n in notes), notes
    checked = clinic.drift("ill@1", files, min_rows=50)
    assert any(c["column"] == "visits" and c["status"] == "alert" for c in checked["columns"])

    visited.with_columns(pl.col("id") + 1_000_000).write_csv(files["visits"])
    with pytest.raises(PipelineError, match="No row of patients finds anything in visits"):
        clinic.predict(run, files, tmp_path / "b.csv")
    # One new person without a visit is nothing strange when some had none before.
    pl.read_csv(files["patients"]).head(1).write_csv(files["patients"])
    recipe["unmatched"]["visits"] = [90, 300]
    from lowcodeml import portable_sources as ps

    assert ps.match_words(recipe, {"visits": 1}, 1) == {}


def test_another_currency_in_an_original_table_is_said(tmp_path):
    p = lc.create(tmp_path / "work" / "clinic", task="classification")
    people = patients(300).with_columns(income=pl.format("€{}", pl.int_range(300, 600)))
    people.write_csv(tmp_path / "patients.csv")
    visits(people["id"]).write_csv(tmp_path / "visits.csv")
    p.add(tmp_path / "patients.csv")
    p.add(tmp_path / "visits.csv")
    run = combined(p).train("logistic")
    p.register(run, "ill")
    assert not any("€" in n for n in p.predict(run, {"patients": "patients"}, tmp_path / "a.csv")["notes"])
    people.with_columns(pl.col("income").str.replace("€", "$", literal=True)).write_csv(tmp_path / "us.csv")
    files = {"patients": tmp_path / "us.csv", "visits": tmp_path / "visits.csv"}
    said = "income has values with $; the model learned from only €"
    assert any(said in n for n in p.predict(run, files, tmp_path / "b.csv")["notes"])
    row = next(c for c in p.drift("ill@1", files, min_rows=50)["columns"] if c["column"] == "income")
    assert row["status"] == "alert" and said in row["note"]
    p.export(run, tmp_path / "out")
    line = [sys.executable, "predict.py", *(f"{n}={f}" for n, f in files.items())]
    windows = {**os.environ, "PYTHONIOENCODING": "cp1252"}  # what Windows uses when nobody says otherwise
    done = subprocess.run(
        line, cwd=tmp_path / "out", capture_output=True, text=True, encoding="utf-8", env=windows
    )
    assert done.returncode == 0 and said in done.stdout, done.stdout + done.stderr


def test_an_export_predicts_on_its_own(clinic, tmp_path):
    run = combined(clinic).train("logistic")
    made = clinic.export(run, tmp_path / "out")
    assert {"sources.sql", "predict.py", "portable_sources.py", "model.json"} <= set(made["files"])
    assert "duckdb==" in (tmp_path / "out" / "pyproject.toml").read_text()
    files = new_files(tmp_path / "new")
    clinic.predict(run, files, tmp_path / "a.csv", output="both")
    # Without lowcodeml: any import of it fails.
    (tmp_path / "out" / "lowcodeml.py").write_text("raise ImportError")
    line = [sys.executable, "predict.py", *(f"{n}={f}" for n, f in files.items())]
    done = subprocess.run(line, cwd=tmp_path / "out", capture_output=True, text=True)
    assert done.returncode == 0, done.stdout + done.stderr
    same(tmp_path / "a.csv", tmp_path / "out" / "new-predictions.csv")


def test_groups_from_the_original_tables(clinic, tmp_path):
    clinic.combine("patients", "visits", save="all", on="id")
    q = lc.create(tmp_path / "groups", task="analysis")
    q.add(tmp_path / "patients.csv")
    q.add(tmp_path / "visits.csv")
    q.combine("patients", "visits", save="all", on="id")
    q.roles("all", id="id")
    run = q.find_groups("all", groups=3)
    assert run["originals"]["ready"], run["originals"]
    q.predict(run, "all", tmp_path / "a.csv", output="both")
    q.predict(run, {"patients": tmp_path / "patients.csv"}, tmp_path / "b.csv", output="both")
    same(tmp_path / "a.csv", tmp_path / "b.csv")

    q.steps("patients", [{"op": "fill", "columns": ["age"], "how": "mean"}])
    q.combine("patients", "visits", save="all", on="id")
    why = q.find_groups("all", groups=3)["originals"]["why"]
    assert "Blanks of age in patients were filled from other rows" in why


def test_a_recipe_from_somebody_else_reaches_no_files(clinic, tmp_path):
    run = combined(clinic).train("logistic")
    folder = clinic.store.path / "runs" / run["id"]
    recipe = json.loads((folder / "sources.json").read_text())
    for query, words in (
        ("SELECT * FROM read_csv('/etc/passwd')", "not available here"),
        ("COPY (SELECT 1) TO 'x.csv'", "Only one query"),
        ("SELECT * FROM '/etc/passwd'", "could not be put together"),
    ):
        (folder / "sources.json").write_text(json.dumps({**recipe, "query": query}))
        with pytest.raises(PipelineError, match=words):
            clinic.predict(run, {"patients": tmp_path / "patients.csv"}, tmp_path / "x.csv")
    for zone in ("Nowhere/Town", 5):
        (folder / "sources.json").write_text(json.dumps({**recipe, "zone": zone}))
        with pytest.raises(PipelineError, match="no time zone that exists"):
            clinic.predict(run, {"patients": tmp_path / "patients.csv"}, tmp_path / "x.csv")


def test_drift_and_an_assistant(clinic, tmp_path):
    from test_mcp import Assistant, connect

    from lowcodeml.api import Workspace
    from lowcodeml.counted import as_it_looks
    from lowcodeml.mcp_server import Server

    run = combined(clinic).train("logistic")
    clinic.register(run, "ill")
    files = new_files(tmp_path / "new")
    seen = clinic.drift("ill@1", files, min_rows=50)
    assert seen["rows"] == 80 and {"age", "city"} <= {c["column"] for c in seen["columns"]}
    pack = clinic.store.path / "models" / "ill" / "0001"
    line = [a for n, f in files.items() for a in ("--table", f"{n}={f}")]
    assert main(["drift", "--model", str(pack), *line, "--min-rows", "50"]) in (0, 5)
    clinic.add(files["patients"], "patients new")
    clinic.add(files["visits"], "visits new")
    clinic.predict(run, files, tmp_path / "a.csv", with_ids=True)
    as_it_looks(clinic.store)

    async def ask():
        client, asked = connect(Server(Workspace(tmp_path / "work", [])).mcp)
        async with client:
            tables = {"patients": "patients new", "visits": "visits new"}
            call = Assistant(client, asked)
            said = await call(
                "score_table", project="clinic", out="x.csv", run=run["id"], original_tables=tables
            )
            assert said["rows"] == 80
            await call("check_drift", project="clinic", model="ill@1", original_tables=tables)

    asyncio.run(ask())
    same(tmp_path / "a.csv", clinic.store.path / "exports" / "x.csv")


def test_a_drawn_network_in_place_of_the_trees(clinic, tmp_path, torch):
    """Every step around the model stays the same, also away from the app."""
    combined(clinic).save_network("own", networks.template("simple"))
    run = clinic.train("custom_network", params={"network": "own", "max_epochs": 3})
    files = new_files(tmp_path / "new")
    clinic.predict(run, files, tmp_path / "a.csv", output="both")
    clinic.export(run, tmp_path / "out")
    line = [sys.executable, "predict.py", *(f"{n}={f}" for n, f in files.items())]
    done = subprocess.run(line, cwd=tmp_path / "out", capture_output=True, text=True)
    assert done.returncode == 0, done.stdout + done.stderr
    same(tmp_path / "a.csv", tmp_path / "out" / "new-predictions.csv")


def test_a_forecast_from_the_original_tables(tmp_path):
    p = lc.create(tmp_path / "sales", task="forecasting")
    days = pl.date_range(pl.date(2024, 1, 1), pl.date(2024, 6, 30), eager=True)
    sold = (
        50
        + 10 * np.sin(np.arange(len(days)) / 7 * 2 * np.pi)
        + np.random.default_rng(0).normal(0, 1, len(days))
    )
    pl.DataFrame({"day": days, "shop": "a", "sold": sold.round(2)}).write_csv(tmp_path / "sales.csv")
    pl.DataFrame({"shop": ["a"], "size": [120]}).write_csv(tmp_path / "shops.csv")
    p.add(tmp_path / "sales.csv")
    p.add(tmp_path / "shops.csv")
    p.combine("sales", "shops", save="all", on="shop")
    p.roles("all", sold="target", day="time", shop="group")
    p.split("all", horizon=7)
    run = p.train("last_value")
    assert run["originals"]["ready"], run["originals"]
    p.predict(run, "all", tmp_path / "a.csv")
    p.predict(run, {"sales": tmp_path / "sales.csv"}, tmp_path / "b.csv")
    a, b = pl.read_csv(tmp_path / "a.csv"), pl.read_csv(tmp_path / "b.csv")
    assert a.equals(b) and a.height == 7


def test_several_rows_at_the_same_moment_are_said(tmp_path):
    rng = np.random.default_rng(2)
    base = dt.datetime(2026, 1, 1)
    n = 200
    people = pl.DataFrame(
        {"row": range(n), "who": range(n), "at": [base + dt.timedelta(days=9)] * n, "y": rng.normal(size=n)}
    )
    lab = pl.DataFrame({"who": range(n), "seen": [base] * n, "x": rng.normal(size=n)})
    people.write_csv(tmp_path / "people.csv")
    lab.write_csv(tmp_path / "lab.csv")
    p = lc.create(tmp_path / "p", task="regression")
    p.add(tmp_path / "people.csv")
    p.add(tmp_path / "lab.csv")
    p.combine("people", "lab", on="who", known_by="at", dated="seen", repeats="latest", save="t")
    p.roles("t", y="target", row="id", who="ignore", at="ignore")
    p.split("t")
    run = p.train("linear")
    assert run["originals"]["ready"], run["originals"]
    more = lab.head(3).with_columns(pl.col("x") + 1)
    pl.concat([lab, more, lab[5:9]]).write_csv(tmp_path / "again.csv")
    folder = p.store.path / "runs" / run["id"]
    with originals.rows_of(
        p.store, folder, {"people": tmp_path / "people.csv", "lab": tmp_path / "again.csv"}
    ) as (_, said):
        found = [w for w in said["notes"] if "at the same moment" in w]
        assert len(found) == 1 and found[0].startswith("3 values of who have several rows in lab"), found
        assert not said["unusual"]
    with originals.rows_of(
        p.store, folder, {"people": tmp_path / "people.csv", "lab": tmp_path / "lab.csv"}
    ) as (_, said):
        assert not any("at the same moment" in w for w in said["notes"])


@pytest.mark.parametrize("way", ["capitals", "zeros"])
def test_the_same_moment_is_counted_as_the_match_compares(tmp_path, way):
    base, n = dt.datetime(2026, 1, 1), 60
    mine = [f"p{i}" for i in range(n)] if way == "capitals" else list(range(n))
    theirs = [f"P{i}" for i in range(n)] if way == "capitals" else [f"{i:05}" for i in range(n)]
    again = [f"p{i} " for i in range(4)] if way == "capitals" else [str(i) for i in range(4)]
    lc_people = pl.DataFrame({"who": mine, "at": [base + dt.timedelta(days=9)] * n})
    lab = pl.DataFrame(
        {"who": theirs + again, "seen": [base] * (n + 4), "x": [float(i) for i in range(n + 4)]}
    )
    p = lc.create(tmp_path / "p", task="regression")
    for name, table in (("people", lc_people), ("lab", lab)):
        table.write_parquet(tmp_path / f"{name}.parquet")
        p.add(tmp_path / f"{name}.parquet")
    way = {"on": "who", "known_by": "at", "dated": "seen", "repeats": "latest", "loose": way == "capitals"}
    found = p.combine("people", "lab", **way)
    p.combine("people", "lab", save="t", **way)
    said = [w for w in found["warnings"] if "at the same moment" in w]
    assert said and said[0].startswith("4 values of who")
    recipe, _ = originals._recipe(p.store, data.table_meta(p.store, "t"))
    assert ps.moment_words(recipe, {t: tmp_path / f"{t}.parquet" for t in ("people", "lab")}) == said
