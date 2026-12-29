"""One question over a database and the project. With the real servers of test_databases.py, and skipped like it."""

from __future__ import annotations

import collections
import datetime as dt
import os
import threading
from pathlib import Path

import duckdb
import polars as pl
import pytest
from test_databases import PASSWORD, PLACES, Server, home  # noqa: F401
from test_databases import _server as server_of
from test_planner import Questions, alike

import lowcodeml as lc
from lowcodeml import across, actions, connections, counted, data, pipelines, remote, sql, store_files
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
    file = data.source_file(project.store, project.store.table_entry(table)["snapshot"])
    rows = store_files.read(file, exact=True)
    return rows.with_columns(
        pl.col(pl.Datetime("us", "UTC"), pl.Datetime("ns", "UTC")).dt.replace_time_zone(None)
    )


def ask_many(project, copied: dict, places: dict, questions: int = QUESTIONS, **how) -> collections.Counter:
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
    for number in range(questions):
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
            got, want = (store_files.read(f) for f in (got, want))
        assert [n.lower() for n in got.columns] == [n.lower() for n in want.columns], text
        assert alike(got.rows()) == alike(want.rows()), text
        seen["right"] += 1
        for one in live.sources if live else []:
            seen["asked again" if not one["reused"] else "kept"] += 1
            seen["with conditions"] += bool(one["sent"])
    print(dict(seen))
    assert seen["right"] > questions / 2 and seen["kept"] and seen["with conditions"], seen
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


def test_asking_again_leaves_no_older_rows(project, servers):
    """Not for a wider question, not through a view, and not when the table was made anew with another type."""
    shop = servers["shop"]
    fill = [
        "drop table if exists ithax_test.again cascade",
        "create table ithax_test.again as select i as x, 1 as y from generate_series(1, 1000) i",
        "create view ithax_test.seen_again as select * from ithax_test.again",
        "grant select on ithax_test.again, ithax_test.seen_again to ithax_test_reader",
        "analyze ithax_test.again",
    ]
    shop.do(*fill)
    total = lambda table, where="true", **how: asked(  # noqa: E731
        project, f"select sum(y)::int n, min(x) m from shop.{table} where {where}", **how
    )["rows"][0]["n"]
    try:
        assert total("again") == total("seen_again") == 1000
        shop.do("update ithax_test.again set y = 3")
        assert total("again", "x < 6") == 5, "nobody asked anew"
        assert total("again", "x < 5", fresh=True) == 12
        assert total("again", "x < 6") == 15 and total("again") == total("seen_again") == 3000
        asked(project, "select * from shop.free")
        assert total("again", fresh=True) == 3000
        assert asked(project, "select * from shop.free")["sources"][0]["reused"], "another table stays"
        # Rows of the old type fit no question about the new one, however the table is written.
        shop.do(*fill[:1], *(line.replace("select i as x", "select 'a' || i as x") for line in fill[1:]))
        assert total("again", "x = 'a7'", fresh=True) == 1
        assert total("again", "x = 'a8'") == total("ithax_test.again", "x = 'a9'") == 1
    finally:
        shop.do(fill[0])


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


def test_a_person_says_who_the_columns_of_a_database_name(people, tmp_path):
    """Also in a table made together with one of the project, about which everything is said already."""
    store = people.store
    (tmp_path / "wards.csv").write_text("answer,ward\nyes,A\nno,B\n")
    people.add(tmp_path / "wards.csv", "wards")
    counted.answer(store, ["wards"])
    assert not counted.is_waiting(store, "wards")
    asked = "select p.id patient_id, p.age, w.ward from shop.people p join wards w using (answer)"
    sql.save_query(store, asked, "seen", consent=True)
    assert counted.waits(store, "seen")["seen"]["patient_id"]
    sql.save_query(store, "select ward, count(*) n from seen group by ward", "made")
    assert counted.is_waiting(store, "made"), "and in what is made from it"
    counted.answer(store, ["seen.patient_id"])
    assert not counted.is_waiting(store, "seen") and not counted.is_waiting(store, "made")
    sql.save_query(store, "select count(*) n from wards", "own")
    assert not counted.is_waiting(store, "own")


# ---- test rows


@pytest.fixture
def people(project, servers):
    """A project beside a table of a database with an id, of which it has no copy."""
    servers["shop"].do(
        "drop table if exists ithax_test.people",
        "create table ithax_test.people (id int primary key, age int, answer text)",
        "insert into ithax_test.people select i, 20 + i % 50, case when i % 3 = 0 then 'yes' else 'no' end "
        "from generate_series(1, 400) i",
        "grant select on ithax_test.people to ithax_test_reader",
        "analyze ithax_test.people",
    )
    return project


@pytest.fixture
def keyed(people):
    remote.copy_table(people.store, "shop", "ithax_test.people", "people")
    return people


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
    # They stay hidden when the copy is gone, as in every other table, and when it comes back.
    actions.remove_table(keyed.store, "again")
    actions.remove_table(keyed.store, "people")
    assert {*keyed.query("select id from shop.people")["id"]} == {*seen["id"]}
    keyed.save_query("select * from shop.people", "answer")
    assert {*keyed.query("select id from answer")["id"]} == {*seen["id"]}
    remote.copy_table(keyed.store, "shop", "ithax_test.people", "back")
    assert {*keyed.query("select id from back")["id"]} == {*seen["id"]}


def test_without_an_id_a_split_copy_is_not_joined_with_its_source(project):
    remote.copy_table(project.store, "shop", "ithax_test.orders", "orders")
    project.roles("orders", region="target")
    project.split("orders")
    with pytest.raises(PipelineError) as error:
        asked(project, "select * from orders o join shop.orders s on o.id = s.id")
    assert error.value.code == "test_rows"
    assert any("nothing tells them apart" in n for n in asked(project, "select * from shop.orders")["notes"])


KEYS = {
    "timestamptz": (
        "at timestamptz primary key",
        "timestamptz '2025-01-01 00:00+00' + i * interval '1 hour'",
    ),
    "two": (
        "device text, at timestamptz, primary key (device, at)",
        "'d' || i % 7, timestamptz '2025-01-01 00:00+00' + i * interval '1 microsecond'",
    ),
    "numeric": ("n numeric primary key", "case when i % 5 = 0 then i / 1000.0 else i end"),
    "digits": ("n numeric(12, 3) primary key", "i / 8.0"),
    "date": ("day date primary key", "date '2024-01-01' + i"),
    "timestamp": ("at timestamp primary key", "timestamp '2025-01-01' + i * interval '7 seconds'"),
    "text": ('code text collate "de-x-icu" primary key', "(array['ä', 'a', 'Z', 'z '])[1 + i % 4] || i"),
    "uuid": ("code uuid primary key", "md5(i::text)::uuid"),
    "float": ("x float8 primary key", "i / 3.0"),
}


@pytest.mark.parametrize("kind", KEYS)
def test_test_rows_stay_hidden_for_every_kind_of_id(project, servers, kind):
    """The id of a copy and that of the rows that came just now can have different types."""
    columns, values = KEYS[kind]
    servers["shop"].do(
        "drop table if exists ithax_test.keys",
        f"create table ithax_test.keys (row int, answer text, {columns})",
        f"insert into ithax_test.keys select i, case when i % 3 = 0 then 'yes' else 'no' end, {values} "
        "from generate_series(1, 300) i",
        "grant select on ithax_test.keys to ithax_test_reader",
        "analyze ithax_test.keys",
    )
    remote.copy_table(project.store, "shop", "ithax_test.keys", "keys")
    project.roles("keys", answer="target")
    project.split("keys")
    seen = {*project.query("select row from keys")["row"]}
    assert 0 < len(seen) < 300
    assert {*project.query("select row from shop.keys")["row"]} == seen
    some = [*range(1, 40)]  # fewer rows can need another type
    listed = ", ".join(map(str, some))
    assert {*project.query(f"select row from shop.keys where row in ({listed})")["row"]} == seen & {*some}
    done = asked(project, "select s.row from shop.keys s left join keys k using (row) where k.row is null")
    assert done["rows"] == [] and any("left out here, too" in n for n in done["notes"])


def test_an_id_that_names_other_rows_now_hides_nothing_and_says_so(keyed, servers):
    keyed.roles("people", answer="target")
    keyed.split("people")
    servers["shop"].do("update ithax_test.people set id = id + 1000")
    done = asked(keyed, "select id from shop.people", limit=1000)
    assert len(done["rows"]) == 400 and any("nothing tells them apart" in n for n in done["notes"])
    with pytest.raises(PipelineError, match="could show them"):
        asked(keyed, "select * from shop.people s join people p using (age)")


def split_answer(project, sql: str) -> set[int]:
    """Keep an answer, set test rows aside in it, and say which people are left."""
    project.save_query(sql, "asked")
    project.roles("asked", answer="target")
    project.split("asked")
    return {*project.query("select * from asked").to_series(0)}


def test_test_rows_of_a_kept_answer_stay_hidden_in_its_source(people):
    seen = split_answer(people, "select id as person, age, answer from shop.people where age < 60")
    young = people.query("select id from shop.people where age < 60")
    assert {*young["id"]} == seen and 0 < len(seen) < 320
    assert people.query("select id from shop.people").height == 400 - (320 - len(seen))
    joined = "select * from shop.people s left join asked a on a.person = s.id where s.age < 60 and a.person is null"
    assert people.query(joined).height == 0
    # Another answer, or a copy, has them set aside from the start.
    people.save_query("select id, answer from shop.people", "again")
    assert people.query("select * from again").height == 400 - (320 - len(seen))
    remote.copy_table(people.store, "shop", "ithax_test.people", "copy")
    assert people.query("select * from copy").height == 400 - (320 - len(seen))
    assert not data.unsure(people.store, "copy") and not data.unsure(people.store, "again")


def test_an_answer_from_before_the_split_has_its_test_rows_locked_too(keyed):
    keyed.save_query("select id, answer from shop.people", "before")
    keyed.save_query("select answer as said, age from shop.people", "renamed")
    keyed.save_query("select age, count(*) n, max(answer) most from shop.people group by 1", "sums")
    keyed.roles("people", answer="target")
    keyed.split("people")
    left = keyed.query("select id from people").height
    assert left < 400 and keyed.query("select * from before").height == left
    # Nobody can tell test rows in these: a person is asked before anything is explored.
    assert data.unsure(keyed.store, "sums") and data.unsure(keyed.store, "renamed")


def test_sums_of_a_table_with_test_rows_are_not_joined_with_it(people):
    made = "select a.id, a.age, b.answer from shop.people a join shop.people b on a.id = b.id"
    split_answer(people, made)
    with pytest.raises(PipelineError, match="could show them"):
        asked(people, "select * from shop.people join asked using (id)")
    done = asked(people, "select * from shop.people", limit=1000)
    assert len(done["rows"]) == 400 and any("This answer counts them" in n for n in done["notes"])
    people.save_query("select id, answer as said from shop.people", "more")
    assert data.unsure(people.store, "more") == ["asked"]


def test_test_rows_are_known_by_every_way_to_a_table(keyed, servers):
    keyed.roles("people", answer="target")
    keyed.split("people")
    left = keyed.query("select id from people").height
    shop = servers["shop"]
    shop.do(
        "create or replace view ithax_test.seen as select id, answer from ithax_test.people",
        "create or replace view ithax_test.seen_twice as select id as number, answer from ithax_test.seen",
        "create or replace function ithax_test.told() returns setof ithax_test.people language sql as "
        "'select * from ithax_test.people'",
        "create or replace view ithax_test.hides as select id, answer from ithax_test.told()",
        "grant select on all tables in schema ithax_test to ithax_test_reader",
    )
    try:
        other = {**shop.reader(), "name": "other", "address": "localhost", "user": shop.admin["user"]}
        connections.save(other, shop.password)
        assert keyed.query("select id from other.people").height == left
        for view in ("seen", "seen_twice", "hides"):
            with pytest.raises(PipelineError, match="could show them"):
                asked(keyed, f"select * from shop.{view} v join people p using (answer)")
            done = asked(keyed, f"select * from other.{view}", limit=1000)
            assert any("This answer counts them" in n for n in done["notes"])
        # A table that has nothing to do with it needs no word.
        assert not any("test rows" in n for n in asked(keyed, "select * from shop.free")["notes"])
    finally:
        shop.do("drop function ithax_test.told() cascade", "drop view ithax_test.seen cascade")


@pytest.mark.parametrize(
    "copied, others",
    [
        ("parted", ("parted_seen", "parted_low_seen")),
        (
            "parted_lowest",
            ("parted", "parted_seen", "parted_low_seen"),
        ),  # not in the list, but it can be named
    ],
)
def test_test_rows_are_known_in_a_partition_and_in_the_whole_table(project, servers, copied, others):
    shop = servers["shop"]
    shop.do(
        "drop table if exists ithax_test.parted cascade",
        "create table ithax_test.parted (id int primary key, answer text) partition by range (id)",
        "create table ithax_test.parted_low partition of ithax_test.parted for values from (0) to (200) "
        "partition by range (id)",
        "create table ithax_test.parted_lowest partition of ithax_test.parted_low for values from (0) to (100)",
        "create table ithax_test.parted_lower partition of ithax_test.parted_low for values from (100) to (200)",
        "create table ithax_test.parted_high partition of ithax_test.parted for values from (200) to (1000)",
        "insert into ithax_test.parted select i, case when i % 3 = 0 then 'yes' else 'no' end from generate_series(1, 400) i",
        "create view ithax_test.parted_seen as select * from ithax_test.parted_lowest",
        "create view ithax_test.parted_low_seen as select * from ithax_test.parted_low",
        "grant select on all tables in schema ithax_test to ithax_test_reader",
    )
    try:
        remote.copy_table(project.store, "shop", {"schema": "ithax_test", "name": copied}, "copy")
        project.roles("copy", answer="target")
        project.split("copy")
        for other in others:
            with pytest.raises(PipelineError, match=r"All partitions of a table .* could show them"):
                asked(project, f"select * from shop.{other} join copy using (answer)")
            done = asked(project, f"select * from shop.{other}", limit=1000)
            [said] = [n for n in done["notes"] if "This answer counts them" in n]
            assert "All partitions of a table count as the same rows" in said, other
        if copied == "parted":
            left = project.query("select id from copy")["id"]
            assert {*project.query("select id from shop.parted")["id"]} == {*left}
    finally:
        shop.do("drop table ithax_test.parted cascade")


def test_two_tables_whose_names_differ_in_capitals(project, servers):
    servers["shop"].do(
        'create table if not exists ithax_test."Case" as select 1 as upper',
        'create table if not exists ithax_test."case" as select 2 as lower',
        "grant select on all tables in schema ithax_test to ithax_test_reader",
    )
    try:
        for _ in range(2):
            assert project.query('select * from shop."case"').to_dicts() == [{"lower": 2}]
            assert project.query('select * from shop."Case"').to_dicts() == [{"upper": 1}]
        both = project.query('select a.*, b.* from shop."case" a, shop."Case" b')
        assert both.to_dicts() == [{"lower": 2, "upper": 1}]
        with pytest.raises(PipelineError, match="more than one table"):
            project.query('select * from shop."CASE"')
    finally:
        servers["shop"].do('drop table ithax_test."Case"', 'drop table ithax_test."case"')


def test_all_that_one_question_reads_is_from_one_moment(project, servers):
    """Rows change their mark all the time. Counted by two mentions of the table, there are always as many of them."""
    servers["shop"].do(
        "drop table if exists ithax_test.marks",
        "create table ithax_test.marks as select i, 'a' as mark, 1.5::numeric(5, 2) as x from generate_series(1, 5000) i",
        "grant select on ithax_test.marks to ithax_test_reader",
        "analyze ithax_test.marks",
    )
    over, turn = threading.Event(), Server("postgresql", os.environ[PLACES["postgresql"]])

    def change() -> None:
        while not over.is_set():
            turn.do(
                "update ithax_test.marks set mark = case mark when 'a' then 'b' else 'a' end where i % 2 = 0"
            )

    thread = threading.Thread(target=change)
    thread.start()
    sql = (
        "select (select count(*) from shop.marks where mark = 'a') + (select count(*) from shop.marks where mark = 'b') "
        "+ (select count(*) from shop.marks where i < 0) as n"
    )
    try:
        for _ in range(15):
            done = asked(project, sql, fresh=True)
            assert done["rows"] == [{"n": 5000}] and not any(
                "one after the other" in n for n in done["notes"]
            )
        # A number that needs another reading begins the moment again.
        turn.do("update ithax_test.marks set x = 'nan' where i = 7")
        sql = sql.replace("count(*)", "count(x)")
        assert asked(project, sql, fresh=True)["rows"] == [{"n": 4999}]
    finally:
        over.set()
        thread.join()
    kept = asked(project, sql)
    assert all(s["reused"] for s in kept["sources"])


def test_a_server_without_one_moment_says_so(project):
    sql = "select (select count(*) from mill.events) + (select count(*) from mill.events where id > 3) as n"
    assert any("one after the other" in n for n in asked(project, sql)["notes"])
    assert not any("one after" in n for n in asked(project, "select count(*) from mill.events")["notes"])


def test_times_with_billionths_of_a_second(project, servers):
    """A copy shows millionths. What a condition means there, it means for the rows on the server, too."""
    servers["mill"].do(
        "drop table if exists ithax_test.fine",
        "create table ithax_test.fine (id Int32, t Nullable(DateTime64(9, 'UTC'))) engine = MergeTree order by id",
        "insert into ithax_test.fine select number, if(number = 7, null, toDateTime64('2025-01-01 00:00:00', 9, 'UTC') + "
        "toIntervalNanosecond(number * 400)) from numbers(40)",
        "insert into ithax_test.fine select 100 + number, toDateTime64('1969-12-31 23:59:59', 9, 'UTC') + "
        "toIntervalNanosecond(999990000 + number * 700) from numbers(20)",
    )
    remote.copy_table(project.store, "mill", "ithax_test.fine", "fine")
    for time in ("2025-01-01 00:00:00.000005", "1969-12-31 23:59:59.999995", "1970-01-01 00:00:00"):
        for op in ("=", "<>", "<", "<=", ">", ">="):
            here, there = (
                project.query(f"select id from {t} where t {op} timestamp '{time}' order by id")[
                    "id"
                ].to_list()
                for t in ("fine", "mill.fine")
            )
            assert here == there and here, (op, time)
    # The copy knows its zone, and what comes with a question is in UTC. Writing that is enough.
    both = "select count(*) n from fine f join mill.fine m on f.t = {} and f.id = m.id"
    with pytest.raises(PipelineError, match=r"timezone\('UTC', m\.t\)"):
        project.query(both.format("m.t"))
    joined = project.query(both.format("timezone('UTC', m.t)"))
    assert joined["n"].item() == 59


def test_two_connections_to_one_server_say_that_they_are_two_moments(project, servers):
    shop = servers["shop"]
    connections.save({**shop.reader(), "name": "other", "address": "localhost"}, PASSWORD)
    done = asked(project, "select count(*) n from shop.free a, other.free b")
    assert any("other and shop lead to the same server" in n for n in done["notes"])
    done = asked(project, "select count(*) n from shop.free a, mill.events b")
    assert not any("the same server" in n for n in done["notes"])


def test_conditions_on_columns_with_rules_of_their_own(project, servers):
    servers["shop"].do(
        "drop table if exists ithax_test.odd",
        """create table ithax_test.odd (code text primary key, word text collate "de-x-icu", price money, o oid)""",
        "insert into ithax_test.odd select 'k' || i, (array['ä', 'a', 'b'])[1 + i % 3], (i / 4.0)::numeric::money, "
        "4294940000 + i from generate_series(1, 20000) i",
        "grant select on ithax_test.odd to ithax_test_reader",
        "analyze ithax_test.odd",
    )
    n = lambda where: project.query(f"select count(*) n from shop.odd where {where}")["n"].item()  # noqa: E731
    assert n("word = 'ä'") == 6666 and n("word in ('a', 'b')") == 13334
    assert n("price > 2.5") == 19990 and n("price = 0.25") == 1
    assert n("o > -1") == 20000
    assert n("code = 'k77'") == 1
    [sent] = asked(project, "select * from shop.odd where code = 'k78'")["sources"]
    plan = servers["shop"].ask(f"explain {sent['query']}")
    assert any("Index" in str(line) for line in plan), plan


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


# ---- time zones


def zoned(project, tmp_path) -> None:
    pl.DataFrame({"id": [1, 2], "seen": ["2025-03-30 00:30:00", "2025-07-01 12:00:00"]}).write_csv(
        tmp_path / "visits.csv"
    )
    project.add(tmp_path / "visits.csv", "visits")
    project.types("visits", seen="datetime:Europe/Berlin")


def test_beside_a_table_with_a_zone_a_question_is_read_in_utc(project, tmp_path):
    """A server gets its conditions worked out in UTC, so the rest of the question is read in UTC, too."""
    zoned(project, tmp_path)
    alone = asked(project, "select count(*) n from shop.orders where ts < timestamptz '2025-04-01 12:00:00'")
    beside = asked(
        project,
        "select count(*) n, (select min(hour(seen)) from visits) h from shop.orders "
        "where ts < timestamptz '2025-04-01 12:00:00'",
    )
    assert beside["rows"][0]["n"] == alone["rows"][0]["n"]
    assert beside["rows"][0]["h"] == 10  # noon in Berlin
    assert any("Days and hours are those in UTC, because a database is read" in n for n in beside["notes"])


def test_times_with_and_without_a_zone_are_refused_before_a_server_sends_rows(project, tmp_path, monkeypatch):
    zoned(project, tmp_path)
    text = "select count(*) n from shop.orders o join visits v on {} < v.seen"
    with monkeypatch.context() as patch:
        patch.setattr(across, "_fetch", lambda *_: pytest.fail("asked a server"))
        with pytest.raises(PipelineError, match=r"timezone\('UTC', o\.ts\)"):
            asked(project, text.format("o.ts"))
    right = asked(project, text.format("timezone('UTC', o.ts)"))["rows"][0]["n"]
    there = project.query("select ts from shop.orders")["ts"]
    moments = [dt.datetime(2025, 3, 29, 23, 30), dt.datetime(2025, 7, 1, 10)]
    assert right == sum((there < m).sum() for m in moments) > 0
