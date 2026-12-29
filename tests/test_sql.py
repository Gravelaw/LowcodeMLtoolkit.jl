"""SQL over the project's tables: right answers, no way out of the project, and locked test rows."""

import hashlib
import io
from datetime import date

import duckdb
import polars as pl
import pytest

import lowcodeml as lc
from lowcodeml import PipelineError, data, sql, store_files
from lowcodeml.cli import main


@pytest.fixture
def shop(tmp_path):
    p = lc.create(tmp_path / "shop")
    (tmp_path / "orders.csv").write_text(
        "id,customer,total,day\n1,7,$1.50,2024-01-05\n2,7,$2,2024-02-01\n3,8,$4,\n"
    )
    (tmp_path / "customers.csv").write_text("customer,Full name\n7,Ann\n8,Bo\n9,Cy\n")
    p.add(tmp_path / "orders.csv")
    p.add(tmp_path / "customers.csv")
    return p


def snapshot_files(p) -> dict:
    found = [f for folder in ("data", "splits") for f in (p.store.path / folder).rglob("*.*")]
    return {f: hashlib.sha256(f.read_bytes()).hexdigest() for f in found}


JOIN = """
SELECT c."Full name" AS who, count(*) AS n, sum(o.total) AS total, min(o.day) AS first
FROM orders o JOIN customers c USING (customer) GROUP BY ALL ORDER BY who;  -- best first
"""


def test_a_join_sees_typed_columns(shop):
    frame = shop.query(JOIN)
    assert frame.rows() == [("Ann", 2, 3.5, date(2024, 1, 5)), ("Bo", 1, 4.0, None)]


@pytest.mark.parametrize(
    "text", ["SELECT 'é;' AS x;; -- a;b", "SELECT 'é;' AS x -- no; end", "/* ; */ SELECT 'é;' AS x"]
)
def test_semicolons_and_comments(shop, text):
    assert shop.query(text)["x"].to_list() == ["é;"]


def test_steps_come_first_and_row_numbers_stay_hidden(shop):
    shop.steps(
        "orders",
        [{"op": "derive", "name": "double", "formula": "total * 2"}, {"op": "filter", "formula": "id > 1"}],
    )
    assert shop.query("FROM ORDERS").columns == ["id", "customer", "total", "day", "double"]
    assert shop.query("SELECT sum(double) s FROM orders")["s"].to_list() == [12.0]


def test_a_preview_is_cut_and_says_so(shop):
    result = sql.query(shop.store, "SELECT * FROM range(5) t(x) ORDER BY x DESC", limit=2)
    assert (result["rows"], result["more"]) == ([{"x": 4}, {"x": 3}], True)
    assert not sql.query(shop.store, "SELECT * FROM orders", limit=3)["more"]
    assert list((shop.store.path / ".tmp").iterdir()) == []


def test_every_result_type_can_be_kept(shop):
    text = """SELECT 1 AS a, 2 AS a, sum(id) AS s, [1, 2] AS l, uuid() AS u, INTERVAL 1 DAY AS i, TIME '10:00' AS t,
      1.50::DECIMAL(9, 2) AS d, now() AS w, 'x'::BLOB AS b, NULL AS z, {'k': 1} AS k FROM orders"""
    sql.query(shop.store, text)
    meta = shop.save_query(text, "odd")
    assert meta["columns"][:3] == ["a", "a (2)", "s"]
    assert (meta["types"]["s"], meta["types"]["d"], meta["types"]["w"]) == (
        "integer",
        "decimal_2",
        "datetime",
    )
    assert shop.frame("odd")["s"].to_list() == [6]


def test_a_total_too_large_is_an_error_not_a_wrong_number(shop):
    with pytest.raises(PipelineError, match="out of range"):
        shop.query("SELECT sum(9223372036854775807) FROM orders")


@pytest.mark.parametrize(
    ("text", "words"),
    [
        ("", "Write a query"),
        ("-- nothing", "Only one query"),
        ("selec 1", "syntax error"),
        ("SELECT 1; SELECT 2", "Only one query"),
        ("DROP VIEW orders", "Only one query"),
        ("PIVOT orders ON customer USING sum(total)", "values listed"),
        ("SELECT * FROM order_items", "No table named order_items. Tables: orders, customers"),
        ("SELECT nope FROM orders", "nope"),
        ("SELECT 'a'::INT", "Could not convert"),
    ],
)
def test_mistakes_are_explained(shop, text, words):
    with pytest.raises(PipelineError) as refused:
        shop.query(text)
    assert words in str(refused.value).replace("'", "") or words in str(refused.value)


def test_a_query_cannot_reach_files_or_change_anything(shop, tmp_path):
    before = snapshot_files_after_first_use(shop)
    file, own = (tmp_path / "customers.csv").as_posix(), next(iter(before)).as_posix()
    hidden = (
        f"WITH x AS (COPY (SELECT 1 AS z) TO '{own}' (FORMAT parquet, USE_TMP_FILE false)) SELECT * FROM x"
    )
    attempts = [
        f"SELECT * FROM '{file}'",
        f"SELECT * FROM read_csv('{file}')",
        f"SELECT * FROM read_text('{file}')",
        "SELECT * FROM glob('*')",
        f"COPY orders TO '{own}'",
        hidden + ", orders",
        f"SELECT * FROM ({hidden}), orders",
        "SELECT * FROM query('{}'), orders".format(hidden.replace("'", "''")),
        "SELECT * FROM json_execute_serialized_sql('{}')",
        "SELECT * FROM checkpoint()",
        "WITH x AS (DELETE FROM orders RETURNING *) SELECT * FROM x",
        f"ATTACH '{file}.db'",
        "SET enable_external_access = true",
        "INSTALL httpfs",
        "CALL enable_logging()",
    ]
    for text in attempts:
        with pytest.raises(PipelineError):
            shop.query(text)
        with pytest.raises(PipelineError):
            shop.save_query(text, "stolen")
    assert snapshot_files(shop) == before


def snapshot_files_after_first_use(p) -> dict:
    p.query("SELECT * FROM orders, customers")
    return snapshot_files(p)


def test_python_variables_are_not_tables(shop):
    secret = pl.DataFrame({"x": [1]})
    with pytest.raises(PipelineError, match="No table named"):
        shop.query("SELECT * FROM secret")
    assert secret.height


def test_the_test_rows_stay_locked(split):
    active = split.store.manifest()["active_split"]["id"]
    folder = split.store.path / "splits" / active
    locked = set(store_files.read(folder / "test")["id"])
    seen = split.query("SELECT * FROM people")
    assert "__fold" not in seen.columns
    assert not locked & set(seen["id"])
    assert "80 test rows are left out" in sql.query(split.store, "SELECT 1 FROM people")["note"]
    for path in (store_files.find(folder / part) for part in ("test", "dev")):
        with pytest.raises(PipelineError):
            split.query(f"SELECT * FROM '{path.as_posix()}'")
    store_files.find(folder / "test").unlink()
    assert split.query("SELECT count(*) n FROM people")["n"].to_list() == [320]


def test_a_second_table_from_the_same_file_is_pointed_out(split, csv):
    assert sql.query(split.store, "FROM people")["notes"] == []
    split.save_query("SELECT * FROM people", "safe")
    assert sql.query(split.store, "FROM safe")["notes"] == []
    left_out = "made without the 80 test rows of people"
    assert left_out in sql.query(split.store, "FROM safe")["note"]
    split.save_query("SELECT city, count(*) AS n FROM safe GROUP BY ALL", "counts")
    assert left_out in sql.query(split.store, "FROM counts")["note"]  # a table made from that one says so too
    split.add(csv, "again")  # the very same rows: locked there as well
    again = sql.query(split.store, "FROM again")
    assert again["notes"] == [] and "the 80 test rows are left out" in again["note"]


def test_a_saved_query_is_a_table_with_a_memory(shop, tmp_path):
    meta = shop.save_query(JOIN, "spend")
    assert (meta["rows"], meta["source"]["name"]) == (2, "SQL on customers, orders")
    assert meta["options"] == {"sql": JOIN.strip()}
    assert data.outdated(shop.store, "spend") == []
    event = shop.store.audit_log()[-1]
    assert (event["event"], event["inputs"]) == ("table made with SQL", ["customers", "orders"])

    shop.roles("spend", who="id")
    shop.steps("orders", [{"op": "filter", "formula": "id != 2"}])
    assert data.outdated(shop.store, "spend") == ["orders"]
    assert shop.frame("spend")["total"].to_list() == [3.5, 4.0]  # nothing changes until it is saved again
    shop.save_query(JOIN, "spend")
    assert data.outdated(shop.store, "spend") == []
    assert shop.frame("spend")["total"].to_list() == [1.5, 4.0]
    assert shop.store.table_entry("spend")["roles"] == {"who": "id"}


def test_saving_does_not_replace_what_it_should_not(shop):
    with pytest.raises(PipelineError, match="imported from a file"):
        shop.save_query("SELECT 1 AS x", "orders")
    shop.save_query("SELECT * FROM orders", "copy")
    with pytest.raises(PipelineError, match="reads 'copy' itself"):
        shop.save_query("SELECT * FROM copy", "copy")
    with pytest.raises(PipelineError, match="no rows"):
        shop.save_query("SELECT * FROM orders WHERE id > 99", "none")
    assert set(shop.store.manifest()["tables"]) == {"orders", "customers", "copy"}


def test_a_model_from_a_saved_query_counts_looks_at_the_file(project, tmp_path):
    project.save_query("SELECT * EXCLUDE (day), income / age AS ratio FROM people", "wide")
    project.roles("wide", left="target", id="id", branch="ignore")
    project.split("wide")
    run = project.train("logistic")
    project.final_evaluation(run)
    exported = project.export(run, tmp_path / "out")
    assert "data/train.parquet" in exported["files"]
    # Another split of the same file reuses rows that were seen. One made without the locked rows does not.
    project.save_query("SELECT * FROM wide", "rest")
    assert len(project.split("people")["evaluations"]) == 1
    project.roles("rest", left="target", id="id", branch="ignore")
    assert project.split("rest")["evaluations"] == []


@pytest.mark.parametrize("name", ["d.duckdb", "d.db"])
def test_duckdb_files(tmp_path, name):
    with duckdb.connect(str(tmp_path / name)) as db:
        db.execute("CREATE TABLE a AS SELECT x, DATE '2024-01-01' + x::INT AS day FROM range(3) t(x)")
    p = lc.create(tmp_path / "p")
    p.add(tmp_path / name, "whole")
    assert p.types("whole") == {"x": "integer", "day": "date"}
    with duckdb.connect(str(tmp_path / name)) as db:
        db.execute("CREATE SCHEMA s; CREATE TABLE s.b AS SELECT 1 AS y")
        db.execute(f"CREATE VIEW leak AS SELECT * FROM read_text('{(tmp_path / name).as_posix()}')")
    with pytest.raises(PipelineError, match=r"3 tables: a, leak, s\.b"):
        p.add(tmp_path / name, "t")
    p.add(tmp_path / name, "t", sql="SELECT x * 10 AS y FROM a WHERE x > 0")
    assert p.frame("t")["y"].to_list() == [10, 20]
    for text in ("SELECT * FROM leak", "DELETE FROM a", "SELECT * FROM read_text('x')"):
        with pytest.raises(PipelineError):
            p.add(tmp_path / name, "u", sql=text)


def test_a_query_at_import_is_never_ignored(tmp_path, csv):
    p = lc.create(tmp_path / "p")
    with pytest.raises(PipelineError, match="only works for SQLite and DuckDB"):
        p.add(csv, sql="SELECT 1")


def test_command_line(shop, capsys, monkeypatch):
    here = ["-p", str(shop.store.path)]
    assert main(["query", 'SELECT customer, "Full name" FROM customers', "--limit", "2", *here]) == 0
    out = capsys.readouterr().out
    assert out.splitlines()[:3] == ["customer  Full name", "       7  Ann", "       8  Bo"]
    assert "The first 2 rows" in out
    monkeypatch.setattr("sys.stdin", io.StringIO(JOIN))
    assert main(["query", "-", "--save", "spend", *here]) == 0
    assert shop.frame("spend").height == 2
    assert main(["query", "SELECT 1", "--like", "orders", *here]) == 2
    assert main(["query", "SELECT * FROM nope", *here]) == 3


def test_percent_goes_along_with_a_column_that_came_through_unchanged(tmp_path):
    p = lc.create(tmp_path / "shop")
    (tmp_path / "orders.csv").write_text("id,discount\n1,5%\n2,10%\n3,\n")
    (tmp_path / "lines.csv").write_text("id,price\n1,3.5\n1,4.5\n2,8.5\n")
    p.add(tmp_path / "orders.csv")
    p.add(tmp_path / "lines.csv")

    def said(table):
        return [n for n in data.table_meta(p.store, table)["notes"] if "'discount' is in percent" in n]

    p.combine("lines", ["orders"], save="wide")
    p.save_query("SELECT * FROM wide JOIN orders USING (id, discount)", "same")
    p.save_query("SELECT id, discount / 100 AS discount FROM orders", "share")
    assert [len(said(t)) for t in ("orders", "wide", "same", "share")] == [1, 1, 1, 0]


def test_rows_left_out_and_older_rows_are_named_beside_the_count(split, shop, tmp_path):
    assert sql.query(split.store, "FROM people")["apart"].startswith(
        "80 rows of people are left out: 80 locked"
    )
    shop.save_query("SELECT customer, total FROM orders", "spend")
    shop.save_query("SELECT sum(total) AS s FROM spend", "all_spend")
    assert sql.query(shop.store, "FROM all_spend")["notes"] == []
    (tmp_path / "orders.csv").write_text("id,customer,total,day\n1,7,$9,2024-01-05\n")
    assert shop.add(tmp_path / "orders.csv")["now_outdated"] == ["spend", "all_spend"]
    assert "'all_spend' is out of date" in sql.query(shop.store, "FROM all_spend")["notes"][0]


def test_rows_without_a_target_are_counted_with_the_test_rows(tmp_path):
    p = lc.create(tmp_path / "shop", task="regression")
    spent = [None if i % 10 == 0 else i for i in range(100)]
    pl.DataFrame({"customer": range(100), "spent": spent}).write_csv(tmp_path / "customers.csv")
    pl.DataFrame({"customer": range(100), "price": range(100)}).write_csv(tmp_path / "orders.csv")
    p.add(tmp_path / "customers.csv")
    p.add(tmp_path / "orders.csv")
    p.roles("customers", spent="target")
    test = p.split("customers")["rows"]["test"]
    words = f"{test + 10} rows of customers are left out: {test} locked test rows and 10 without a spent."
    assert sql.query(p.store, "FROM customers")["apart"] == words
    assert p.combine("orders", ["customers"], on="customer")["sentence"].endswith(words)
