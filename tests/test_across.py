"""One question over a database and the project. With the real servers of test_databases.py, and skipped like it."""

from __future__ import annotations

import collections
import os
from pathlib import Path

import duckdb
import polars as pl
import pytest
from test_databases import PASSWORD, home  # noqa: F401
from test_databases import _server as server_of
from test_planner import Questions, alike

import lowcodeml as lc
from lowcodeml import across, connections, data, pipelines, remote, sql
from lowcodeml.portable import PipelineError
from lowcodeml.project import ACTOR

QUESTIONS = int(os.environ.get("LOWCODEML_TEST_QUESTIONS", 300))
WORDS = "[null, 'N', 'S', '', 'a''b', e'a\\n(id = 1)\\nb', 'ä', 'Nord'][1 + i % 8]"
ORDERS = """create table ithax_test.orders ({key}customer int, region text, amount numeric(12, 2), d double precision,
    ts timestamptz, "x=1 AND y" int, "Paid" boolean)"""
MADE = {
    "postgresql": [
        ORDERS.replace("{key}", "id bigint, "),
        """insert into ithax_test.orders select i % 40, case when i % 7 = 0 then null else i % 9 end,
           (array[null, 'N', 'S', '', 'a''b', e'a\\n(id = 1)\\nb', 'ä', 'Nord'])[1 + i % 8], ((i * 37) % 100) / 4.0,
           case i % 6 when 0 then 'nan'::float8 when 1 then null else i / 3.0 end,
           timestamptz '2025-03-29 22:00+00' + i * interval '5 hours', i % 3, (array[true, false, null])[1 + i % 3]
           from generate_series(0, 59) i""",
        "create table ithax_test.free (id int primary key, n numeric, r real, c char(4), u uuid, big bigint)",
        """insert into ithax_test.free select i, i / 8.0, i / 8.0, 'x' || i % 5, md5(i::text)::uuid,
           9007199254740990 + i from generate_series(1, 30) i""",
        "grant select on all tables in schema ithax_test to ithax_test_reader",
        "analyze",
    ],
    "clickhouse": [
        """create table ithax_test.events (id UInt64, customer Nullable(Int32), kind LowCardinality(Nullable(String)),
           v Float64, ts Date) engine = MergeTree order by id""",
        """insert into ithax_test.events select number % 30, if(number % 5 = 0, null, number % 11),
           ['buy', 'see', null, 'N'][1 + number % 4], number % 8, toDate('2025-03-29') + number % 9 from numbers(50)""",
    ],
}


@pytest.fixture(scope="module")
def servers():
    both = {"shop": server_of("postgresql"), "mill": server_of("clickhouse")}
    both["shop"].do(*MADE["postgresql"])
    both["mill"].do(*MADE["clickhouse"])
    return both


@pytest.fixture
def project(tmp_path, servers, home):  # noqa: F811
    for name, server in servers.items():
        connections.save({**server.reader(), "name": name}, PASSWORD)
    return lc.create(tmp_path / "project", task="classification")


def stored(project, table: str) -> pl.DataFrame:
    """The rows as they were copied, with times as the project shows them: in UTC."""
    rows = pl.read_parquet(data.source_file(project.store, project.store.table_entry(table)["snapshot"]))
    return rows.with_columns(
        pl.col(pl.Datetime("us", "UTC"), pl.Datetime("ns", "UTC")).dt.replace_time_zone(None)
    )


def ask_many(project, copied: dict, places: dict, **how) -> collections.Counter:
    """Random questions, answered twice: by DuckDB with whole copies, and with what the sources send. `copied` names the
    connection and the schema that each table of the project came from, `places` the names that questions may use."""
    whole = duckdb.connect()
    whole.execute("set timezone = 'UTC'")
    for table, (name, schema) in copied.items():
        whole.execute(
            f"attach if not exists ':memory:' as {name}; create schema if not exists {name}.{schema}"
        )
        for place, rows in (
            (f"{name}.main", stored(project, table)),
            (f"{name}.{schema}", stored(project, table)),
            ("memory.main", project.query(f"select * from {table}")),
        ):
            whole.register("rows_", rows)
            whole.execute(f"create table if not exists {place}.{table} as from rows_")
    asked, seen = Questions(int(os.environ.get("LOWCODEML_TEST_SEED", 5)), places), collections.Counter()
    for number in range(QUESTIONS):
        text = asked.one()
        if "positional" in text or "asof" in text:
            continue  # these also go by the order of rows, which a server does not promise
        with sql.workspace(project.store) as folder:
            work = Path(folder)
            (work / "whole" / "out").mkdir(parents=True)
            try:
                want = sql.write(whole, text, work / "whole" / "source.parquet", None, [])
            except duckdb.Error:
                seen["no valid question"] += 1
                continue
            live = across.gather(project.store, text, work, consent=True, fresh=number % 3 == 0, **how)
            got, *_ = sql._run(project.store, text, work, live=live)
            got, want = (pl.read_parquet(f, memory_map=False) for f in (got, want))
        assert [n.lower() for n in got.columns] == [n.lower() for n in want.columns], text
        assert alike(got.rows()) == alike(want.rows()), text
        seen["right"] += 1
        for one in live.sources if live else []:
            seen["asked again" if not one["reused"] else "kept"] += 1
            seen["with conditions"] += bool(one["sent"])
    print(dict(seen))
    assert seen["right"] > QUESTIONS / 2 and seen["kept"] and seen["with conditions"], seen
    return seen


def test_random_questions_give_the_same_answers_as_copying_everything_first(project):
    """The issue's own words. The other side of the comparison is DuckDB with whole copies under the same names."""
    remote.copy_table(project.store, "shop", "ithax_test.orders", "orders")
    remote.copy_table(project.store, "mill", "ithax_test.events", "events")
    places = {
        "shop.ithax_test.orders": "orders",
        "mill.events": "events",
        "mill.ithax_test.events": "events",
        "shop.orders": "orders",
        "orders": "orders",
        "events": "events",
    }
    ask_many(project, {"orders": ("shop", "ithax_test"), "events": ("mill", "ithax_test")}, places)


# ---- what is asked, what is kept, and what is refused


def asked(project, text: str, **how) -> dict:
    return sql.query(project.store, text, **{"consent": True, **how})


def test_a_source_sends_only_what_the_question_needs(project):
    done = asked(project, "select o.region, count(*) n from shop.orders o where o.id < 10 and upper(o.region) = 'N' "
                          "group by 1")  # fmt: skip
    [one] = done["sources"]
    assert (one["connection"], one["table"], one["columns"], one["all_columns"]) == (
        "shop",
        "ithax_test.orders",
        ["id", "region"],
        8,
    )
    assert one["rows"] == 20 and one["of"] == 60 and one["sent"] == "id is below 10"
    assert one["here"] == ["(upper(o.region) = 'N')"] or "upper" in one["here"][0]
    assert "20 rows sent" in done["note"]


def test_the_same_question_twice_does_not_ask_the_server_twice(project, monkeypatch):
    first = asked(project, "select id, region from shop.orders where id < 20 order by id")
    assert not first["sources"][0]["reused"]
    remote.close_all()
    with monkeypatch.context() as m:
        m.setattr(remote, "_helper", lambda *_: pytest.fail("the server was asked"))
        again = asked(project, "select id, region from shop.orders where id < 20 order by id")
        assert again["sources"][0]["reused"] and again["rows"] == first["rows"]
        # A narrower question, and one that somebody types, are answered from the same rows.
        assert asked(project, "select count(*) n from shop.orders where id in (3, 4)")["rows"] == [{"n": 4}]
        assert sql.quick(project.store, "select region from shop.orders where id = 3")["total"] == 2
        with pytest.raises(PipelineError) as error:
            sql.quick(project.store, "select region from shop.orders where id < 30")
        assert error.value.code == "live" and "Press Run" in str(error.value)
    assert not asked(project, "select id, region from shop.orders where id < 20", fresh=True)["sources"][0][
        "reused"
    ]


def test_kept_rows_can_be_deleted_and_are_limited(project, monkeypatch):
    asked(project, "select * from shop.orders")
    [item] = [i for i in project.disk_space()["items"] if i["kind"] == "fetched"]
    assert item["safe"] and item["bytes"] > 0
    project.free_space(["fetched"])
    assert across.kept(project.store) == []
    monkeypatch.setattr(across, "MOST_KEPT", 1)
    asked(project, "select * from shop.orders")
    assert across.kept(project.store) == []


def test_a_look_at_a_table_takes_a_few_rows_only(project):
    done = asked(project, "select * from shop.orders", limit=10)
    assert done["sources"][0]["rows"] == 11 and done["more"] and len(done["rows"]) == 10
    look = sql.quick(project.store, "select * from shop.orders", limit=10)
    assert look["total"] is None and look["more"]
    assert asked(project, "select count(*) n from shop.orders")["rows"] == [{"n": 60}]


def test_a_large_table_without_a_condition_is_refused_and_says_why(project, monkeypatch):
    monkeypatch.setattr(remote, "ASK_ROWS", 30)
    with pytest.raises(PipelineError) as error:
        asked(project, "select region, count(*) from shop.orders group by 1")
    assert error.value.code == "large" and "about 60 rows" in str(error.value)
    assert "Add a condition that shop can check, such as WHERE ts" in str(error.value)
    assert "Nothing was read." in str(error.value) and across.kept(project.store) == []
    assert asked(project, "select region from shop.orders where id = 3 group by 1")["rows"]
    assert len(asked(project, "select region, count(*) from shop.orders group by 1", large=True)["rows"]) == 8


def test_a_wrong_name_is_told_before_anything_is_fetched(project):
    for text, said in (
        ("select regoin from shop.orders", 'Did you mean "region"'),
        ("select * from shop.oders", "Did you mean shop.orders"),
        ("select * from shp.orders", "no connection called shp"),
        ("select nofunction(id) from shop.orders", "no function"),
        ("select o.id from shop.orders o join mill.events e on o.id = e.nothing", "nothing"),
    ):
        with pytest.raises(PipelineError, match=said):
            asked(project, text)
    assert across.kept(project.store) == []


def test_a_column_that_is_new_on_the_server_is_found(project, servers):
    asked(project, "select * from shop.free")
    servers["shop"].do("alter table ithax_test.free add column extra int default 7")
    try:
        assert asked(project, "select max(extra) x from shop.free")["rows"] == [{"x": 7}]
    finally:
        servers["shop"].do("alter table ithax_test.free drop column extra")


def test_values_arrive_as_in_a_copy(project):
    remote.copy_table(project.store, "shop", "ithax_test.free", "free")
    text = "select * exclude (n), n::double n from {} order by id"
    assert project.query(text.format("shop.free")).equals(project.query(text.format("free")))
    exact = "select id from {} where big = 9007199254740993"
    assert project.query(exact.format("shop.free")).equals(project.query(exact.format("free")))


def test_a_project_asks_before_it_reads_and_assistants_copy_instead(project):
    with pytest.raises(PipelineError) as error:
        sql.query(project.store, "select * from shop.orders")
    assert error.value.code == "connection_consent"
    connections.consent(project.store, error.value.details)
    assert sql.query(project.store, "select * from shop.orders")["rows"]
    actor = ACTOR.set("an assistant")
    try:
        with pytest.raises(PipelineError, match="copy_database_table"):
            sql.query(project.store, "select * from shop.orders", consent=True)
    finally:
        ACTOR.reset(actor)


# ---- test rows


@pytest.fixture
def keyed(project, servers):
    servers["shop"].do(
        "drop table if exists ithax_test.people",
        "create table ithax_test.people (id int primary key, age int, answer text)",
        "insert into ithax_test.people select i, 20 + i % 50, case when i % 3 = 0 then 'yes' else 'no' end "
        "from generate_series(1, 400) i",
        "grant select on ithax_test.people to ithax_test_reader",
        "analyze ithax_test.people",
    )
    remote.copy_table(project.store, "shop", "ithax_test.people", "people")
    return project


def test_test_rows_of_a_copy_stay_hidden_in_its_own_source(keyed):
    keyed.roles("people", answer="target")
    keyed.split("people")
    seen = keyed.query("select id from people")
    assert 0 < seen.height < 400
    live = keyed.query("select id from shop.people")
    assert {*live["id"]} == {*seen["id"]}
    assert (
        keyed.query("select count(*) n from people p right join shop.people s using (id) where p.id is null")[
            "n"
        ].item()
        == 0
    )
    done = asked(keyed, "select * from shop.people", limit=1000)
    assert len(done["rows"]) == seen.height and any("left out here, too" in n for n in done["notes"])
    assert len(asked(keyed, "select * from shop.people", limit=100)["rows"]) == 100
    # A row that is new there is no test row.
    kept = keyed.save_query("select * from shop.people", "again")
    assert kept["rows"] == seen.height


def test_without_an_id_a_split_copy_is_not_joined_with_its_source(project):
    remote.copy_table(project.store, "shop", "ithax_test.orders", "orders")
    project.roles("orders", region="target")
    project.split("orders")
    with pytest.raises(PipelineError) as error:
        asked(project, "select * from orders o join shop.orders s on o.id = s.id")
    assert error.value.code == "test_rows"
    assert any("nothing tells them apart" in n for n in asked(project, "select * from shop.orders")["notes"])


# ---- tables that a question made


def test_a_kept_answer_is_made_again_by_a_pipeline(project, servers):
    project.query("select 1")
    made = project.save_query(
        "select e.kind, count(*) n, sum(o.amount) total from shop.orders o join mill.events e using (customer) group by 1",
        "per_kind",
    )
    meta = data.table_meta(project.store, "per_kind")
    assert made["rows"] == 4 and {s["connection"] for s in meta["source"]["live"]} == {"shop", "mill"}
    before = project.query("select sum(n)::bigint n from per_kind")["n"].item()
    pipelines.save(project.store, "per_kind", "per_kind")
    assert set(pipelines.connections_of(project.store, "per_kind")) == {"shop", "mill"}
    servers["mill"].do("insert into ithax_test.events values (99, 1, 'buy', 1, '2025-05-01')")
    try:
        done = pipelines.refresh(project.store, "per_kind")
        assert done["result"] == "done", done
        assert project.query("select sum(n)::bigint n from per_kind")["n"].item() > before
    finally:
        servers["mill"].do("alter table ithax_test.events delete where id = 99 settings mutations_sync = 1")
    assert any("with the rows of then" in w for w in pipelines.in_words(project.store, "per_kind"))
