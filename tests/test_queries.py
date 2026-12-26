"""Choices and SQL are two ways to see one query: each recipe is written, run, and read back unchanged."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

import polars as pl
import pytest

import lowcodeml as lc
from lowcodeml import PipelineError, queries, sql
from lowcodeml.actions import run_action


@pytest.fixture
def clinic(tmp_path):
    p = lc.create(tmp_path / "clinic")
    pl.DataFrame(
        {
            "id": [1, 2, 3, 4],
            "city": ["Rome", "Oslo", None, "Rome"],
            "Age x": [30.5, 41.0, None, 60.0],
            "order": [3, 1, 2, 3],
            "ok": [True, False, True, None],
            "seen": [datetime(2024, 1, 5, 9), datetime(2024, 2, 1, 23, 30), None, datetime(2024, 2, 1)],
        }
    ).write_parquet(tmp_path / "patients.parquet")
    pl.DataFrame(
        {
            "id": [1, 1, 2, 9],
            "city": ["a", "b", "c", "d"],
            "heart rate": [60, 70, 80, 90],
            "on": pl.Series(["2024-01-05", "2024-01-20", "2024-02-02", None]).str.to_date(),
        }
    ).write_parquet(tmp_path / "ecg.parquet")
    p.add(tmp_path / "patients.parquet", "patients")
    p.add(tmp_path / "ecg.parquet", "ECG 2024")
    return p


def col(name, table="patients"):
    return [table, name]


def where(column, how, *values, table="patients"):
    return {"column": [table, column], "is": how, "values": list(values)}


LINK = {"table": "ECG 2024", "to": "patients", "on": [["id", "id"]], "keep": "all"}
RECIPES = [
    ({}, 4),
    ({"columns": [col("city"), col("Age x"), col("order")], "limit": 2}, 2),
    ({"columns": [col("city")], "distinct": True}, 3),
    ({"filters": [where("city", "not", "Rome")]}, 2),  # the blank city is no Rome either
    ({"filters": [where("city", "in", "Rome", "Oslo"), where("Age x", "least", "41")]}, 2),
    ({"filters": [where("city", "none", "Rome")]}, 2),
    ({"filters": [where("city", "is", "Oslo"), where("city", "blank")], "match": "any"}, 2),
    ({"filters": [where("city", "none", "Rome"), where("city", "filled")]}, 1),
    ({"filters": [where("city", "contains", "o'm"), where("city", "starts", "r"), where("city", "ends", "e")], "match": "any"}, 2),
    ({"filters": [where("Age x", "between", "30", "50.5"), where("ok", "is", "yes")]}, 1),
    ({"filters": [where("seen", "is", "2024-02-01")]}, 2),  # also at half past eleven
    ({"filters": [where("seen", "most", "2024-02-01"), where("seen", "more", "2024-01-05")]}, 2),
    ({"sort": [{"column": col("order"), "down": True}, {"column": col("Age x"), "down": False}]}, 4),
    ({"show": "groups", "groups": [{"column": col("city")}], "measures": [{"how": "rows"}], "sort": [{"result": 1, "down": True}, {"result": 0, "down": False}]}, 3),
    ({"show": "groups", "groups": [{"column": col("seen"), "per": "month"}, {"column": col("ok")}], "measures": [{"how": "average", "column": col("ok")}, {"how": "different", "column": col("city")}, {"how": "spread", "column": col("Age x"), "name": "Spread of age"}], "having": []}, 4),
    ({"show": "groups", "groups": [{"column": col("city")}], "measures": [{"how": "rows"}, {"how": "total", "column": col("order")}], "having": [{"measure": 1, "is": "between", "values": ["2", "9"]}, {"measure": 0, "is": "more", "values": ["1"]}]}, 1),
    ({"show": "groups", "measures": [{"how": "highest", "column": col("Age x")}, {"how": "most_common", "column": col("city")}]}, 1),
    ({"joins": [LINK]}, 5),
    ({"joins": [LINK | {"keep": "matching"}], "columns": [col("city"), col("city", "ECG 2024")], "filters": [where("heart rate", "less", "80", table="ECG 2024")]}, 2),
    ({"joins": [LINK], "show": "groups", "groups": [{"column": col("on", "ECG 2024"), "per": "week"}], "measures": [{"how": "average", "column": col("heart rate", "ECG 2024")}, {"how": "median", "column": col("order")}], "sort": [{"result": 0, "down": False}]}, 4),
]  # fmt: skip


@pytest.mark.parametrize(("recipe", "rows"), RECIPES)
def test_choices_are_written_run_and_read_back(clinic, recipe, rows):
    recipe = {"table": "patients", **recipe}
    text = queries.write_query(clinic.store, recipe)["sql"]
    found = queries.try_query(clinic.store, text, recipe)
    assert (len(found["rows"]), found["total"]) == (rows, rows)
    back = queries.read_query(clinic.store, text)
    assert "recipe" in back, back
    assert queries.write_query(clinic.store, back["recipe"])["sql"] == text
    for key in ("columns", "filters", "limit", "joins"):
        assert back["recipe"][key] == recipe.get(key, [] if key in ("filters", "joins") else None)


def test_the_sql_is_the_one_a_person_would_write(clinic):
    recipe = {
        "table": "patients",
        "show": "groups",
        "groups": [{"column": col("city")}],
        "measures": [{"how": "rows"}, {"how": "average", "column": col("Age x")}],
        "filters": [where("order", "more", "1"), where("city", "is", "O'Hare")],
        "sort": [{"result": 1, "down": True}],
        "limit": 10,
    }
    assert queries.write_query(clinic.store, recipe)["sql"] == (
        'SELECT\n  city,\n  count(*) AS number_of_rows,\n  avg("Age x") AS "average_Age x"\nFROM patients\n'
        "WHERE \"order\" > 1\n  AND city = 'O''Hare'\nGROUP BY city\nORDER BY number_of_rows DESC\nLIMIT 10"
    )


@pytest.mark.parametrize(
    "text",
    [
        "from PATIENTS",
        "select CITY, count(*) as people from patients p group by p.city order by people desc, p.city",
        "select city, count(*) from patients group by 1 order by count(*) desc, city limit 5;",
        'select p.city, e."heart rate" from patients as p join "ECG 2024" e on e.id = p.id where e."on" >= \'2024-01-10\' order by p.city, e."heart rate"',
        'select "Age x" as age from patients order by age',
    ],
)
def test_sql_by_hand_is_read_if_the_choices_can_show_it(clinic, text):
    recipe = queries.read_query(clinic.store, text)["recipe"]
    # Each query says the whole order: rows that tie may come in any order.
    assert clinic.query(queries.write_query(clinic.store, recipe)["sql"]).rows() == clinic.query(text).rows()


@pytest.mark.parametrize(
    ("text", "why"),
    [
        ("WITH a AS (SELECT 1) SELECT * FROM a", "WITH"),
        ("SELECT id FROM patients UNION SELECT id FROM patients", "UNION"),
        ("SELECT id FROM patients WHERE id IN (SELECT id FROM patients)", "inside the query"),
        ("SELECT id, lag(id) OVER (ORDER BY id) FROM patients", "OVER"),
        ("SELECT CASE WHEN id > 1 THEN 1 END FROM patients", "CASE"),
        ("SELECT id + 1 FROM patients", "parts"),
        (
            "SELECT id FROM patients WHERE city <> 'Rome'",
            "parts",
        ),  # that leaves blanks out, the choice does not
        ("SELECT id FROM patients WHERE id > 1 AND (city = 'Rome' OR id = 3)", "parts"),
        ("SELECT id FROM patients LIMIT 5 OFFSET 2", "OFFSET"),
        ("SELECT avg(id) FILTER (id > 1) FROM patients", "parts"),
        ("SELECT id FROM patients -- all of them", "comment"),
        ("SELECT a.id FROM patients a JOIN patients b ON a.id = b.id", "twice"),
        ("SELECT city FROM patients ORDER BY city NULLS FIRST", "parts"),
        ("SELECT * FROM patients USING SAMPLE 10", "parts"),
        ('SELECT patients.city FROM patients, "ECG 2024"', "links tables"),
        ("SELECT * FROM nothing", "not there"),
        ("SELECT count(id) FROM patients", "parts"),
        ("SELECT id, id AS x, max(city) FROM patients GROUP BY ALL", "parts"),
        ("SELECT * EXCLUDE (id) FROM patients", "parts"),
        ("SELECT 1", ""),
    ],
)
def test_nothing_is_lost_when_the_choices_cannot_show_a_query(clinic, text, why):
    assert why in queries.read_query(clinic.store, text)["beyond"]


@pytest.mark.parametrize(
    ("recipe", "words"),
    [
        ({"columns": []}, "at least one column"),
        ({"filters": [where("Age x", "more", "1; DROP")]}, "not a number"),
        ({"filters": [where("seen", "more", "31/12/2024")]}, "not a date"),
        ({"filters": [where("city", "is", "")]}, "needs a value"),
        ({"filters": [where("city", "more", "a")]}, "does not work with text"),
        ({"filters": [where("nope", "is", "a")]}, "no column named"),
        ({"show": "groups"}, "group by or to summarize"),
        ({"show": "groups", "measures": [{"how": "average", "column": col("city")}]}, "has no average"),
        ({"joins": [LINK | {"on": []}]}, "which columns link"),
        ({"joins": [LINK | {"on": [["id", "city"]]}]}, "Combine tables"),
        ({"limit": 0}, "1 or more"),
    ],
)
def test_unfinished_choices_say_what_is_missing(clinic, recipe, words):
    found = queries.write_query(clinic.store, {"table": "patients", **recipe})
    assert words in found["problem"]
    assert found["kinds"]["patients"]["seen"] == "datetime"  # the page needs them to go on


def test_links_are_suggested_and_counted(clinic):
    link = queries.suggest_link(clinic.store, "ECG 2024", ["patients"])
    assert link == {"to": "patients", "on": [["id", "id"]]}
    recipe = {"table": "patients", "joins": [LINK]}
    text = queries.write_query(clinic.store, recipe)["sql"]
    fit = {"table": "ECG 2024", "to": "patients", "rows": 4, "matched": 2, "most": 2, "most_back": 1}
    assert queries.try_query(clinic.store, text, recipe)["links"] == [fit]
    back = {"table": "ECG 2024", "joins": [{"table": "patients", "to": "ECG 2024", "on": [["id", "id"]]}]}
    text = queries.write_query(clinic.store, back)["sql"]
    assert queries.try_query(clinic.store, text, back)["links"][0]["most_back"] == 2


def test_values_to_choose_from(clinic):
    found = queries.column_values(clinic.store, "patients", "city")
    assert found == {"values": [{"value": "Rome", "rows": 2}, {"value": "Oslo", "rows": 1}], "more": False}


def test_queries_are_kept_by_name(clinic):
    act = lambda _action, **params: run_action(clinic.store, _action, params)  # noqa: E731
    assert act("queries") == {"saved": {}, "recent": []}
    act("keep_query", text=" SELECT 1 ", name="One")
    with pytest.raises(PipelineError, match="already"):
        act("keep_query", text="SELECT 2", name="One")
    assert act("keep_query", text="SELECT 2", name="One", replace=True)["saved"]["One"]["sql"] == "SELECT 2"
    for i in [*range(30), 5]:
        act("remember_query", text=f"SELECT {i}")
    recent = [r["sql"] for r in act("queries")["recent"]]
    assert (recent[:2], len(recent), len(set(recent))) == (["SELECT 5", "SELECT 29"], 20, 20)
    dropped = act("drop_query", name="One")
    assert (dropped["saved"], dropped["recent"][0]["sql"]) == ({}, "SELECT 2")  # the text is not lost


def test_a_query_that_takes_too_long_can_become_a_job(clinic, monkeypatch):
    monkeypatch.setattr(sql, "QUICK", 0.3)
    with pytest.raises(PipelineError) as slow:
        sql.quick(clinic.store, "SELECT sum(a.range * b.range) FROM range(100000000) a, range(100000) b")
    assert slow.value.code == "slow"
    assert not sql._waiting


def test_the_builder_does_not_see_locked_test_rows(split):
    text = queries.write_query(split.store, {"table": "people"})
    assert "__fold" not in text["kinds"]["people"]
    assert queries.try_query(split.store, text["sql"])["total"] == 320
    values = queries.column_values(split.store, "people", "city")["values"]
    assert sum(v["rows"] for v in values) == 320


@pytest.mark.parametrize(
    ("text", "words", "near", "instead"),
    [
        ("SELECT ctiy FROM patients", 'Did you mean "city"', "ctiy", "city"),
        ("SELECT *\nFROM patientsidcity", "Did you mean patients", "patientsidcity", "patients"),
        ("SELECT city, count(*) FROM patients", "Add it to GROUP BY", "city", "max(city)"),
        ('SELECT id FROM patients WHERE city = "Rome"', "single quotes", '"Rome"', "'Rome'"),
        ('SELECT "heart rate" FROM patients', "ECG 2024 has it", "heart rate", None),
        ("SELECT id FORM patients", "Did you mean FROM", "FORM", "FROM"),
        ("SELECT id FROM patients WHERE (id = 1", "bracket is never closed", "1", None),
        ("SELECT id FROM patients WHERE", "Something is missing after", "WHERE", None),
        ("SELECT id FROM patients WHERE city > 3", "Text is compared with a whole number", None, None),
        ("SELECT id FROM patients WHERE count(*) > 3", "HAVING", "WHERE", None),
        ("SELECT avg(city) FROM patients", "does not work with text", "avg", None),
        ("SELECT averag(id) FROM patients", "no function averag", "averag", "avg"),
        ('SELECT id FROM patients p JOIN "ECG 2024" e ON p.id = e.id', "p.id or e.id", "id", "p.id"),
    ],
)
def test_mistakes_point_at_the_place(clinic, text, words, near, instead):
    with pytest.raises(PipelineError) as refused:
        clinic.query(text)
    assert words in str(refused.value)
    place = refused.value.details[0] if near else {}
    assert (place.get("near"), place.get("instead")) == (near, instead)
    if near:
        line = text.split("\n")[place["line"] - 1]
        assert line[place["column"] - 1 :].startswith(near)


def test_the_values_of_several_columns_can_be_asked_at_once(tmp_path):
    """A form asks for all its lists together. Each new one stopped the one before, whose list stayed empty."""
    rows = 300_000
    names = [f"c{i}" for i in range(6)]
    p = lc.create(tmp_path / "many")
    table = pl.DataFrame({n: pl.int_range(rows, eager=True) % (i + 2) for i, n in enumerate(names)})
    table.write_parquet(tmp_path / "many.parquet")
    p.add(tmp_path / "many.parquet")
    with ThreadPoolExecutor(len(names)) as pool:
        for _ in range(3):
            found = list(pool.map(lambda n: queries.column_values(p.store, "many", n)["values"], names))
            assert [len(f) for f in found] == [2, 3, 4, 5, 6, 7]
