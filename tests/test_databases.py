"""Real databases. Skipped unless they are named, as CI does on Linux:

LOWCODEML_TEST_POSTGRES=postgresql://postgres:pw@127.0.0.1:5433/postgres
LOWCODEML_TEST_CLICKHOUSE=http://default:pw@127.0.0.1:8124/default

Everything these tests make lies in schemas and accounts that begin with ithax_test.
"""

from __future__ import annotations

import datetime as dt
import itertools
import json
import os
import random
import subprocess
import sys
import threading
import time
from decimal import Decimal

import polars as pl
import pytest
from conftest import until

import lowcodeml as lc
from lowcodeml import connections, data, passwords, pipelines, remote, store_files
from lowcodeml.portable import PipelineError
from lowcodeml.source_base import engine
from lowcodeml.source_helper import ClickHouse
from lowcodeml.sources import KINDS, clickhouse_rule, meant

PLACES = {"postgresql": "LOWCODEML_TEST_POSTGRES", "clickhouse": "LOWCODEML_TEST_CLICKHOUSE"}
PASSWORD = "rd 'q\"%@é/pw"  # as awkward as people make them


class Server:
    """The administrator's side of a test server."""

    def __init__(self, kind: str, address: str):
        found = connections.parse_address(address)
        self.kind, self.password = kind, found.pop("password", "")
        self.admin = {**found, "name": "admin", "encryption": "off", "keep": "ask"}
        if kind == "postgresql":
            import psycopg

            self.link = psycopg.connect(
                host=found["address"], port=found["port"], user=found["user"], password=self.password,
                dbname=found["database"], autocommit=True,
            )  # fmt: skip
        else:
            self.link = ClickHouse(self.admin, self.password, "")

    def do(self, *lines: str) -> None:
        for line in lines:
            if self.kind == "postgresql":
                self.link.execute(line)
            else:
                made, answer = self.link._send(line, 60, bare=True)
                answer.read()
                made.close()

    def ask(self, line: str) -> list:
        if self.kind == "postgresql":
            return self.link.execute(line).fetchall()
        return [tuple(r) for r in self.link.ask(line, bare=True)]

    def running(self) -> int:
        if self.kind == "postgresql":
            return self.ask(
                "select count(*) from pg_stat_activity where application_name like 'ithax-ml-%' and state = 'active' "
                "and backend_type = 'client backend'"
            )[0][0]
        return int(self.ask("select count() from system.processes where query_id like 'ithax-ml-%' and query not like "
                            "'%system.processes%'")[0][0])  # fmt: skip

    def copying(self) -> bool:
        """The slow query runs. The short questions before it are active for a moment, too, and more may follow them."""
        if self.kind == "postgresql":
            found = self.ask(
                "select count(*) from pg_stat_activity where application_name like 'ithax-ml-%' and state = 'active' "
                "and clock_timestamp() - query_start > interval '1 second'"
            )
        else:
            found = self.ask(
                "select count() from system.processes where query_id like 'ithax-ml-%' and elapsed > 1"
            )
        return int(found[0][0]) == 1

    def reader(self, **more) -> dict:
        return {**self.admin, "name": "shop", "user": "ithax_test_reader", **more}


def _server(kind: str) -> Server:
    if not (address := os.environ.get(PLACES[kind])):
        if os.environ.get("LOWCODEML_NEED_DATABASES"):
            pytest.fail(f"{PLACES[kind]} is not set.")
        pytest.skip(f"{PLACES[kind]} names no server")
    server = Server(kind, address)
    escaped = PASSWORD.replace("'", "''")
    if kind == "postgresql":
        server.do(
            "drop schema if exists ithax_test cascade",
            "create schema ithax_test",
            "drop owned by ithax_test_reader cascade" if server.ask("select 1 from pg_roles where rolname = 'ithax_test_reader'")
            else "select 1",
            "drop role if exists ithax_test_reader",
            f"create role ithax_test_reader login password '{escaped}'",
            "grant usage on schema ithax_test to ithax_test_reader",
            "revoke create on schema public from public",
        )  # fmt: skip
    else:
        escaped = PASSWORD.replace("'", "\\'")
        server.do(
            "drop database if exists ithax_test",
            "create database ithax_test",
            "drop user if exists ithax_test_reader",
            f"create user ithax_test_reader identified by '{escaped}'",
            "grant select on ithax_test.* to ithax_test_reader",
        )
    return server


@pytest.fixture(scope="module", params=list(PLACES))
def server(request) -> Server:
    return _server(request.param)


@pytest.fixture(scope="module")
def postgres() -> Server:
    return _server("postgresql")


@pytest.fixture(scope="module")
def clickhouse() -> Server:
    return _server("clickhouse")


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("ITHAX_ML_HOME", str(tmp_path / "home"))
    yield
    remote.close_all()


@pytest.fixture
def project(tmp_path):
    return lc.create(tmp_path / "project")


# ---- difficult values

ODD = {
    "postgresql": (
        """create table ithax_test.odd (id int primary key, whole bigint, "Free" numeric, sized numeric(8, 2), real_ real,
           double_ double precision, day date, stamp timestamp, moment timestamptz, word text, short char(6), yes boolean,
           code uuid, list int[], doc jsonb, raw bytea, "a ""b" text)""",
        [
            "(1, 9007199254740993, 1.50, 2.50, 0.1, 'NaN', '2024-02-29', '2024-02-29 23:59:59.999999', '2024-02-29 "
            "23:59:59+05:30', 'Å''s \"x\"', 'ab', true, '00000000-0000-0000-0000-000000000001', '{1,null}', "
            "'{\"a\": 1}', '\\x00ff', 'é')",
            "(2, -1, -0.0000001, -2.50, 1e30, 1e300, '1900-01-01', '1969-12-31 23:59:59', '1969-12-31 23:59:59+00', '', "
            "'ab    ', false, null, '{}', 'null', '', E'line\\nbreak')",
            "(3, null, null, null, null, null, null, null, null, null, null, null, null, null, null, null, null)",
            "(4, 0, 'NaN', 'NaN', 'infinity', '-infinity', 'infinity', '-infinity', 'infinity', 'zebra', 'zz', true, "
            "null, null, null, null, 'Z')",
            "(5, 9223372036854775807, 12345678901234.123, 999999.99, 0, 0.1, '2024-01-01', '2024-01-01', '2024-01-01 "
            "00:00+00', 'a\\b; drop table odd; --', '', false, null, null, null, null, 'tab\there')",
        ],
    ),
    "clickhouse": (
        """create table ithax_test.odd (id UInt32, whole Nullable(Int64), free Nullable(Decimal(76, 9)), sized
           Nullable(Decimal(8, 2)), real_ Nullable(Float32), double_ Nullable(Float64), day Nullable(Date32), moment
           Nullable(DateTime64(6, 'Asia/Kolkata')), second Nullable(DateTime), word Nullable(String), short FixedString(6),
           yes Nullable(Bool), code Nullable(UUID), list Array(Nullable(Int32)), kind Enum8('small' = 1, 'large' = 2),
           huge Nullable(UInt64), `a \\`b` LowCardinality(Nullable(String))) engine = MergeTree order by id""",
        [
            "(1, 9007199254740993, 1.5, 2.50, 0.1, nan, '2024-02-29', '2024-02-29 23:59:59.999999', '2024-02-29 "
            "23:59:59', 'Å\\'s \"x\"', 'ab', true, '00000000-0000-0000-0000-000000000001', [1, null], 'small', "
            "18446744073709551615, 'é')",
            "(2, -1, -0.000000001, -2.50, 1e30, 1e300, '1900-01-01', '1969-12-31 23:59:59', '1970-01-01 00:00:01', '', "
            "'ab', false, null, [], 'large', 0, 'line\\nbreak')",
            "(3, null, null, null, null, null, null, null, null, null, '', null, null, [], 'small', null, null)",
            "(4, 0, null, null, inf, -inf, '2000-01-01', '2000-01-01', '2000-01-01', 'zebra', 'zz', true, null, [], "
            "'small', 1, 'Z')",
            "(5, 9223372036854775807, 12345678901234.123, 999999.99, 0, 0.1, '2024-01-01', '2024-01-01', '2024-01-01', "
            "'a\\\\b; drop table odd; --', 'zzzzzz', false, null, [], 'large', 7, 'tab\\there')",
        ],
    ),
}


@pytest.fixture(scope="module")
def odd(server) -> Server:
    made, rows = ODD[server.kind]
    server.do(
        "drop table if exists ithax_test.odd", made, f"insert into ithax_test.odd values {', '.join(rows)}"
    )
    if server.kind == "postgresql":
        server.do("grant select on ithax_test.odd to ithax_test_reader")
    return server


def _connect(server: Server, password: str = PASSWORD, **more) -> None:
    connections.save(server.reader(**more), password)


def _copied(project, **options) -> pl.DataFrame:
    done = remote.copy_table(project.store, "shop", "ithax_test.odd", "odd", **options)
    return store_files.read(data.source_file(project.store, done["id"]), exact=True), done


def test_every_difficult_value_arrives_as_it_is(odd, project):
    _connect(odd)
    df, done = _copied(project)
    assert df["id"].to_list() == [1, 2, 3, 4, 5]
    assert df["whole"].to_list() == [9007199254740993, -1, None, 0, 9223372036854775807]
    assert df["sized"].to_list() == [Decimal("2.50"), Decimal("-2.50"), None, None, Decimal("999999.99")]
    free = [Decimal("1.5"), Decimal("-0.0000001" if odd.kind == "postgresql" else "-0.000000001"), None, None]
    assert df["Free" if odd.kind == "postgresql" else "free"].to_list() == [
        *free,
        Decimal("12345678901234.123"),
    ]
    assert [str(v) for v in df["day"]] == [
        "2024-02-29", "1900-01-01", "None", "None" if odd.kind == "postgresql" else "2000-01-01", "2024-01-01",
    ]  # fmt: skip
    assert df.schema["moment"] == pl.Datetime("us", "UTC")
    first = "2024-02-29 18:29:59+00:00" if odd.kind == "postgresql" else "2024-02-29 18:29:59.999999+00:00"
    assert str(df["moment"][0]) == first
    assert df["word"].to_list() == ['Å\'s "x"', "", None, "zebra", "a\\b; drop table odd; --"]
    assert df["short"].to_list()[:2] == ["ab", "ab"], "spaces and empty places at the end are cut"
    assert df["yes"].to_list() == [True, False, None, True, False]
    assert df['a "b' if odd.kind == "postgresql" else "a `b"].to_list() == [
        "é",
        "line\nbreak",
        None,
        "Z",
        "tab\there",
    ]
    notes = " ".join(done["notes"])
    types = data.table_types(project.store, "odd")
    if odd.kind == "postgresql":
        assert "'moment' has times with an offset" in notes
        assert df.schema["stamp"] == pl.Datetime("us"), "a time without a zone stays without one"
        assert df["raw"].to_list()[0] == "00ff"
        assert "'Free': 1 value was not a number" in notes
        assert "'day': 1 date was without an end" in notes
    else:
        assert types["moment"] == "datetime:Asia/Kolkata", "the server names the zone, so nobody is asked"
        assert "'moment' has times" not in notes and "'second' has times with an offset" in notes
        assert df["huge"].to_list()[0] == 18446744073709551615
        assert df["kind"].to_list()[0] == "small"
    # What is kept about the copy: enough to make it again, nothing about the server.
    kept = (
        json.dumps(project.store.manifest())
        + (project.store.path / "data" / done["id"] / "meta.json").read_text()
    )
    assert odd.admin["address"] not in kept and "ithax_test_reader" not in kept
    assert done["source"]["remote"]["connection"] == "shop"


def test_the_same_copy_twice_is_the_same_table(odd, project):
    _connect(odd)
    first = _copied(project)[1]
    second = _copied(project)[1]
    assert first["id"] == second["id"]


FILTERS = {
    "id": [2, "3"],
    "whole": [0, -1, 9007199254740993, "9007199254740992", 1.5],
    "Free": ["1.5", "0", "-0.0000001"],
    "free": ["1.5", "0", "-0.000000001"],
    "sized": ["2.5", "-2.50", "2.505"],
    "real_": ["0.1", "0"],
    "double_": ["0.1", "1e300", "0"],
    "day": ["2024-02-29", "1900-01-01"],
    "stamp": ["2024-02-29 23:59:59.999999", "2024-01-01"],
    "moment": ["2024-01-01", "2024-02-29 18:29:59", "2024-02-29T23:59:59+05:30"],
    "second": ["2000-01-01"],
    "word": ["", "zebra", "a\\b; drop table odd; --", 'Å\'s "x"', "a"],
    "short": ["ab", "ab    ", ""],
    "yes": ["yes", False],
    "code": ["00000000-0000-0000-0000-000000000001"],
    "kind": ["small", "nothing"],
    'a "b': ["line\nbreak", "Z", "tab\there", "é"],
    "a `b": ["line\nbreak", "Z", "tab\there", "é"],
    "huge": ["18446744073709551615", 1],
}


@pytest.mark.parametrize("zone", ["UTC", "Asia/Kolkata"])
def test_a_condition_chooses_the_same_rows_there_and_here(odd, project, zone):
    """Each condition on its own: what comes back equals the condition checked by DuckDB on the whole table."""
    if odd.kind == "postgresql":
        odd.do(f"alter role ithax_test_reader set timezone = '{zone}'")
    _connect(odd)
    helper = remote._helper(connections.get("shop"))
    place = {"schema": "ithax_test", "name": "odd"}
    to = project.store.path / ".tmp" / "one.parquet"
    df, _ = _copied(project)
    db = engine()
    shown = df.with_columns(pl.col(pl.Datetime("ns", "UTC")).dt.cast_time_unit("us"))  # as a project shows it
    db.register("odd", shown)
    tried = 0
    for column, values in FILTERS.items():
        if column not in df.columns:
            continue
        asked = [{"column": column, "op": o} for o in ("blank", "not_blank")]
        asked += [{"column": column, "op": "in", "value": values}]
        ops = ("=", "!=") if column == "yes" else ("=", "!=", "<", "<=", ">", ">=")
        asked += [{"column": column, "op": o, "value": v} for o, v in itertools.product(ops, values)]
        for one in asked:
            got = helper.ask("fetch", 20, table=place, to=str(to), columns=["id"], where=[one], seconds=20)
            assert got["rows"] == len(ids := pl.read_parquet(to)["id"].to_list())
            assert ids == _by_hand(db, column, one, df.schema[column]), one
            tried += 1
    assert tried > 80


def _by_hand(db, column: str, one: dict, kind) -> list[int]:
    """The same condition in the plainest way, with the value as a parameter."""
    name, op = '"' + column.replace('"', '""') + '"', one["op"]
    if op in ("blank", "not_blank"):
        test, values = f"{name} is {'not ' if op == 'not_blank' else ''}null", []
    else:
        values = [str(v) for v in (one["value"] if op == "in" else [one["value"]])]
        if kind == pl.Boolean:
            values = ["true" if v == "yes" else v.lower() for v in values]
        if isinstance(kind, pl.Datetime) and kind.time_zone:
            values = [v if "+" in v[10:] else f"{v}{' 00:00' if len(v) == 10 else ''}+00" for v in values]
        cast = {
            pl.String: "varchar",
            pl.Date: "date",
            pl.Boolean: "boolean",
            pl.Float64: "double",
            pl.Float32: "real",
        }.get(kind.base_type())
        cast = cast or (
            "timestamptz"
            if getattr(kind, "time_zone", None)
            else "timestamp"
            if kind == pl.Datetime
            else None
        )
        cast = cast or "decimal(38, 9)"
        left = f"{name}::{cast}" if cast.startswith("decimal") else name
        shown = [f"?::{cast}"] * len(values)
        test = (
            f"{left} in ({', '.join(shown)})"
            if op == "in"
            else f"{left} {'is distinct from' if op == '!=' else op} {shown[0]}"
        )
    return [r[0] for r in db.execute(f"select id from odd where {test} order by id", values).fetchall()]


def test_a_period_counts_both_days(odd, project):
    _connect(odd)
    df, _ = _copied(
        project, since={"column": "moment", "from": "2024-01-01", "to": "2024-02-29"}, columns=["id"]
    )
    # The first of January in India began on the last of December in UTC.
    assert df["id"].to_list() == ([1, 5] if odd.kind == "postgresql" else [1])
    assert df.columns == ["id"], "the column that chose the rows stays there"
    with pytest.raises(PipelineError, match="no rows like this"):
        _copied(project, where=[{"column": "id", "op": ">", "value": 99}])


# ---- rights


def test_the_test_finds_the_one_table_that_could_be_changed(server):
    kind = server.kind
    engine_ = "" if kind == "postgresql" else " engine = MergeTree order by a"
    server.do(
        "drop table if exists ithax_test.open_one", f"create table ithax_test.open_one (a int){engine_}"
    )
    if kind == "postgresql":
        server.do("grant select on ithax_test.open_one to ithax_test_reader")
    said = remote.test(server.reader(), PASSWORD)
    assert "Nothing found that this account could change." in said["says"] and not said["warns"]
    assert "safe" not in json.dumps(said).lower()
    server.do("grant insert on ithax_test.open_one to ithax_test_reader")
    said = remote.test(server.reader(), PASSWORD)
    server.do("revoke insert on ithax_test.open_one from ithax_test_reader")
    assert (
        said["changes"] == ["ithax_test.open_one"]
        and "could change 1 table: ithax_test.open_one" in said["warns"][0]
    )
    said = remote.test({**server.admin, "name": "shop"}, server.password)
    assert said["admin"] and "can do anything on the server" in said["warns"][0]


def test_a_right_through_a_role_that_is_not_inherited_counts(postgres):
    postgres.do(
        "drop role if exists ithax_test_writer",
        "create role ithax_test_writer",
        "create table ithax_test.through (a int)",
        "grant insert on ithax_test.through to ithax_test_writer",
        "alter role ithax_test_reader noinherit",
        "grant ithax_test_writer to ithax_test_reader with inherit false",
    )
    try:
        assert remote.test(postgres.reader(), PASSWORD)["changes"] == ["ithax_test.through"]
    finally:
        postgres.do("drop owned by ithax_test_writer", "drop role ithax_test_writer")
        postgres.do("alter role ithax_test_reader inherit")


def test_dates_beyond_the_calendar_and_rights_that_are_gone(postgres, project):
    postgres.do(
        "create table ithax_test.far (id int primary key, day date, stamp timestamp, moment timestamptz)",
        "insert into ithax_test.far values (1, '5874897-12-31', '294276-12-31', '294276-12-31 00:00+00'), "
        "(2, '0044-03-15 BC', '0044-03-15 BC', '0044-03-15 00:00+00 BC'), (3, '9999-12-31', '0001-01-01', '2024-01-01 00:00+00')",
        "grant select on ithax_test.far to ithax_test_reader",
    )
    _connect(postgres)
    done = remote.copy_table(project.store, "shop", "ithax_test.far", "far")
    seen = store_files.read(data.view_path(project.store, "far"))
    assert [str(v) for v in seen["day"]] == ["None", "None", "9999-12-31"]
    assert [str(v)[:10] for v in seen["stamp"]] == ["None", "None", "0001-01-01"]
    assert seen["moment"].null_count() == 2
    assert any("'day': 2 dates were without an end (infinity) or outside" in n for n in done["notes"])

    postgres.do("revoke select on ithax_test.far from ithax_test_reader")
    for ask in (
        lambda: remote.update(project.store, "far"),
        lambda: remote.preview("shop", "ithax_test.far"),
    ):
        with pytest.raises(PipelineError, match="may not read this"):
            ask()


def test_reading_only_holds_for_an_administrator_too(postgres):
    """The connection itself refuses to write, whatever the account may do."""
    from lowcodeml.source_base import Problem
    from lowcodeml.source_helper import Postgres

    postgres.do("drop table if exists ithax_test.kept", "create table ithax_test.kept as select 1 as a")
    source = Postgres(postgres.admin, postgres.password, "")
    for sql in (
        "delete from ithax_test.kept returning a",
        "insert into ithax_test.kept values (2) returning a",
    ):
        with pytest.raises(Problem, match="read-only"):
            source.ask(sql)
    postgres.do(
        "create or replace function ithax_test.wipe() returns int language sql as 'delete from ithax_test.kept returning a'"
    )
    with pytest.raises(Problem, match="read-only"):
        source.ask("select ithax_test.wipe() as x")
    assert postgres.ask("select count(*) from ithax_test.kept") == [(1,)]


@pytest.mark.parametrize("own", [1, 2])
def test_a_clickhouse_account_with_its_own_reading_mode_works_too(clickhouse, project, own):
    """With 1 it may set nothing, not even a time limit. With 2 it may set all but this mode itself."""
    clickhouse.do(
        "drop user if exists ithax_test_strict",
        f"create user ithax_test_strict identified by 'x1y2z3' settings readonly = {own}",
        "grant select on ithax_test.* to ithax_test_strict",
        "drop table if exists ithax_test.few",
        "create table ithax_test.few (a Int32, b String) engine = MergeTree order by a",
        "insert into ithax_test.few values (1, 'x')",
    )
    connections.save(clickhouse.reader(user="ithax_test_strict"), "x1y2z3")
    assert not remote.test("shop")["warns"]
    assert remote.copy_table(project.store, "shop", "ithax_test.few")["rows"] == 1


def test_old_versions_of_a_row_stay_there(clickhouse, project):
    clickhouse.do(
        "drop table if exists ithax_test.versions",
        "create table ithax_test.versions (a Int32, b String, v Int32) engine = ReplacingMergeTree(v) order by a",
        "insert into ithax_test.versions values (1, 'old', 1), (2, 'two', 1)",
        "insert into ithax_test.versions values (1, 'new', 2)",
    )
    _connect(clickhouse)
    remote.copy_table(project.store, "shop", "ithax_test.versions", "versions")
    assert project.query("select a, b from versions order by a").rows() == [(1, "new"), (2, "two")]


# ---- stopping


SLOW = {
    "postgresql": "create or replace view ithax_test.slow as select i as a, pg_sleep(60)::text as b from generate_series(1, 9) i",
    # A query that ClickHouse works out in one thread, such as a cross join, goes on when nobody waits for it any more. The
    # server looks for that only in the others. A stop ends both.
    "clickhouse": "create or replace view ithax_test.slow as select number as a, number + 1 as b "
    "from numbers(1000000000000) where sipHash64(number) = 1",
}


@pytest.fixture
def slow(server) -> Server:
    server.do(SLOW[server.kind])
    if server.kind == "postgresql":
        server.do("grant select on ithax_test.slow to ithax_test_reader")
    _connect(server)
    return server


@pytest.mark.parametrize("early", [None, "asking", "between"], ids=["copying", "asking", "between"])
def test_stop_reaches_the_server(slow, project, monkeypatch, early):
    """Also when the stop comes while the copy still asks how much there is, or between two of its questions."""
    found = {}
    if early == "between":
        estimate = remote.estimate

        def then_stopped(*args):
            about = estimate(*args)
            remote.stop("shop")
            return about

        monkeypatch.setattr(remote, "estimate", then_stopped)
    if early == "asking":
        ask = remote._Helper.ask

        def stopped(self, do, *args, **more):
            if do == "estimate":
                threading.Timer(0.01, self.stop).start()
            return ask(self, do, *args, **more)

        monkeypatch.setattr(remote._Helper, "ask", stopped)

    def copy() -> None:
        try:
            remote.copy_table(project.store, "shop", "ithax_test.slow", large=True)
        except PipelineError as error:
            found["code"] = error.code

    thread = threading.Thread(target=copy)
    thread.start()
    if not early:
        until(slow.copying)
        remote.stop("shop")
    began = time.monotonic()
    until(lambda: slow.running() == 0)
    assert early or time.monotonic() - began < 3
    thread.join(20)
    assert found["code"] == "stopped"
    assert not project.store.manifest()["tables"]
    assert not list((project.store.path / ".tmp").iterdir())
    assert remote.list_tables("shop")["tables"], "the connection can be used again"


def test_a_killed_app_leaves_nothing_running(slow, project):
    """The job is killed together with its helper. The server notices by itself."""
    code = (
        "import sys, json; from lowcodeml import remote, passwords; from lowcodeml.project import Store\n"
        "passwords.given(json.loads(sys.stdin.readline()))\n"
        "remote.copy_table(Store(sys.argv[1]), 'shop', 'ithax_test.slow', large=True)"
    )
    process = subprocess.Popen(
        [sys.executable, "-c", code, str(project.store.path)], stdin=subprocess.PIPE, text=True
    )
    process.stdin.write(json.dumps(passwords.for_job(["shop"], connections.load())) + "\n")
    process.stdin.flush()
    until(slow.copying)
    from lowcodeml.folds import kill_tree

    kill_tree(process.pid)
    process.wait()
    until(lambda: slow.running() == 0)


def test_a_crashed_helper_leaves_the_app_running(slow, project):
    thread_error = {}

    def copy() -> None:
        try:
            remote.copy_table(project.store, "shop", "ithax_test.slow", large=True)
        except PipelineError as error:
            thread_error["said"] = str(error)

    thread = threading.Thread(target=copy)
    thread.start()
    until(slow.copying)
    remote._helpers["shop"].process.kill()
    thread.join(20)
    assert "ended without a word" in thread_error["said"]
    assert not list((project.store.path / ".tmp").iterdir())
    until(lambda: slow.running() == 0)
    assert remote.list_tables("shop")["tables"]


def test_a_preview_has_a_time_limit(slow, monkeypatch):
    monkeypatch.setattr(remote, "PREVIEW", 1)
    began = time.monotonic()
    with pytest.raises(PipelineError, match="took too long"):
        remote.preview("shop", "ithax_test.slow")
    assert time.monotonic() - began < 10
    until(lambda: slow.running() == 0)


# ---- the password is nowhere


def test_a_failure_never_shows_the_password_the_user_or_the_address(server, tmp_path, monkeypatch):
    _connect(server)
    told = []
    failures = [
        lambda: remote.test(server.reader(), PASSWORD + "x"),
        lambda: remote.test(server.reader(user="nobody'); --"), PASSWORD),
        lambda: remote.test(server.reader(port=1), PASSWORD),
        lambda: remote.test(server.reader(encryption="checked"), PASSWORD),
        lambda: remote.test(server.reader(encryption="unchecked"), PASSWORD),
        lambda: remote.test(server.reader(database="no such"), PASSWORD),
        lambda: remote.test(server.reader(address="nothing.invalid", encryption="checked"), PASSWORD),
        lambda: remote.list_columns("shop", "ithax_test.nothing"),
        lambda: remote.preview("shop", "ithax_test.nothing"),
        lambda: remote.estimate("shop", "ithax_test.nothing"),
    ]
    for failure in failures:
        with pytest.raises(PipelineError) as error:
            failure()
        told.append(str(error.value) + json.dumps(error.value.details, ensure_ascii=False))
    spelled = passwords.scrub(PASSWORD, server.reader(), PASSWORD)
    assert spelled == "[password]"
    for text in told:
        assert passwords.scrub(text, {}, PASSWORD) == text, text
        assert "ithax_test_reader" not in text and server.admin["address"] not in text, text
    for path in tmp_path.rglob("*"):
        if path.is_file():
            content = path.read_bytes().decode("utf-8", "replace")
            assert passwords.scrub(content, {}, PASSWORD) == content, path
    import psutil

    for process in psutil.process_iter(["cmdline"]):
        line = " ".join(process.info["cmdline"] or [])
        assert "source_helper" not in line or PASSWORD not in line


# ---- looking round


def test_looking_round_reads_no_rows(postgres):
    postgres.do(
        "drop table if exists ithax_test.watched",
        "create table ithax_test.watched (id int primary key, email text, name text)",
        "insert into ithax_test.watched select i, 'x', 'y' from generate_series(1, 5000) i",
        "comment on table ithax_test.watched is 'Every customer'",
        "comment on column ithax_test.watched.name is 'What they are called'",
        "analyze ithax_test.watched",
        "grant select on ithax_test.watched to ithax_test_reader",
    )
    _connect(postgres)
    count = "select seq_scan + coalesce(idx_scan, 0) from pg_stat_user_tables where relname = 'watched'"
    postgres.do("select pg_stat_force_next_flush()")
    before = postgres.ask(count)
    found = next(t for t in remote.list_tables("shop")["tables"] if t["name"] == "watched")
    assert (found["rows"], found["about"]) == (5000, "Every customer")
    columns = remote.list_columns("shop", "ithax_test.watched")
    assert columns["key"] == ["id"]
    assert [c["personal"] for c in columns["columns"]] == [False, True, False]
    assert columns["columns"][2]["about"] == "What they are called"
    about = remote.estimate("shop", "ithax_test.watched", None, [{"column": "id", "op": "<=", "value": 100}])
    assert 50 < about["rows"] < 200 and not about["large"]
    remote.close_all()  # the server counts the use of a table when a connection ends
    time.sleep(0.5)
    assert postgres.ask(count) == before


def test_one_changeable_table_is_found_among_thousands(postgres):
    postgres.do(
        "drop schema if exists ithax_many cascade",
        "create schema ithax_many",
        "do $$ begin for i in 1..5000 loop execute format('create table ithax_many.t%s (a int)', i); "
        "if i % 500 = 0 then commit; end if; end loop; end $$",
        "grant usage on schema ithax_many to ithax_test_reader",
        "grant select on all tables in schema ithax_many to ithax_test_reader",
        "grant delete on ithax_many.t3777 to ithax_test_reader",
    )
    try:
        started = time.monotonic()
        said = remote.test(postgres.reader(), PASSWORD)
        assert said["changes"] == ["ithax_many.t3777"]
        _connect(postgres)
        assert sum(t["schema"] == "ithax_many" for t in remote.list_tables("shop")["tables"]) == 5000
        assert time.monotonic() - started < 30
    finally:
        remote.close_all()
        names = [f"ithax_many.t{i}" for i in range(1, 5001)]
        postgres.do(*(f"drop table {', '.join(names[i : i + 500])}" for i in range(0, 5000, 500)))
        postgres.do("drop schema ithax_many cascade")


def test_a_table_in_parts_counts_all_of_them(postgres):
    postgres.do(
        "drop table if exists ithax_test.parts",
        "create table ithax_test.parts (id int, day date) partition by range (day)",
        "create table ithax_test.parts_1 partition of ithax_test.parts for values from ('2024-01-01') to ('2025-01-01')",
        "create table ithax_test.parts_2 partition of ithax_test.parts for values from ('2025-01-01') to ('2026-01-01')",
        "insert into ithax_test.parts select i, '2024-06-01'::date + i from generate_series(1, 500) i",
        "analyze ithax_test.parts",
        "grant select on ithax_test.parts to ithax_test_reader",
    )
    _connect(postgres)
    found = {t["name"]: t["rows"] for t in remote.list_tables("shop")["tables"]}
    assert found["parts"] == 500 and "parts_1" not in found


def test_a_large_copy_is_a_question(odd, project, monkeypatch):
    _connect(odd)
    monkeypatch.setattr(remote, "ASK_ROWS", 0)
    if odd.kind == "postgresql":
        odd.do("analyze ithax_test.odd")
    with pytest.raises(PipelineError) as error:
        _copied(project)
    assert error.value.code == "large"
    assert _copied(project, large=True)[0].height == 5


def test_every_type_of_clickhouse_can_be_read_or_says_why(clickhouse, project):
    """All types that the server itself knows, one column each."""
    kinds = ["Array(String)", "Map(String, Int32)", "Tuple(a Int32, b String)", "IPv4", "IPv6", "Int128", "UInt256",
             "DateTime64(9, 'UTC')", "DateTime('Europe/Oslo')", "Date", "LowCardinality(Nullable(String))", "UUID",
             "Decimal(38, 10)", "Nullable(Float32)"]  # fmt: skip
    columns = ", ".join(f"c{i} {k}" for i, k in enumerate(kinds))
    clickhouse.do(
        "drop table if exists ithax_test.kinds",
        f"create table ithax_test.kinds ({columns}) engine = MergeTree order by tuple()",
        "insert into ithax_test.kinds (c0) values (['x'])",
    )
    _connect(clickhouse)
    done = remote.copy_table(project.store, "shop", "ithax_test.kinds", "kinds")
    assert done["rows"] == 1 and len(done["columns"]) == len(kinds)
    assert clickhouse_rule("x", "AggregateFunction(sum, Int32)").target == ""
    assert KINDS["clickhouse"]["extra"] is None


# ---- only what changed

NIGHTS = {
    "postgresql": "create table ithax_test.nights (shop text, id bigint, amount numeric, word text, updated timestamptz, "
    "primary key (shop, id))",
    "clickhouse": "create table ithax_test.nights (shop String, id Int64, amount Nullable(Decimal(76, 4)), word "
    "Nullable(String), updated Nullable(DateTime64(3, 'UTC'))) engine = ReplacingMergeTree order by (shop, id)",
}


class Shop:
    """A table that lives: rows come, change, go, turn up days late, and are corrected without a word."""

    def __init__(self, server: Server, seed: int):
        self.server, self.chance = server, random.Random(seed)
        self.rows: dict[tuple, tuple] = {}
        self.late: list[tuple[int, tuple, tuple]] = []  # the night on which they show, key and values
        self.silent: set[tuple] = set()  # changed without their time, or with one from long ago
        self.next = 1
        server.do("drop table if exists ithax_test.nights", NIGHTS[server.kind])
        if server.kind == "postgresql":
            server.do("grant select on ithax_test.nights to ithax_test_reader")

    def write(self, rows: dict[tuple, tuple]) -> None:
        if not rows:
            return
        words = [
            f"('{s}', {i}, {a}, {'null' if w is None else repr(w)}, '{t:%Y-%m-%d %H:%M:%S}')"
            for (s, i), (a, w, t) in rows.items()
        ]
        more = " on conflict (shop, id) do update set amount = excluded.amount, word = excluded.word, updated = excluded.updated"
        self.server.do(
            f"insert into ithax_test.nights (shop, id, amount, word, updated) values {', '.join(words)}"
            + (more if self.server.kind == "postgresql" else "")
        )
        self.rows |= rows

    def remove(self, keys: list[tuple]) -> None:
        if keys:
            listed = ", ".join(f"('{s}', {i})" for s, i in keys)
            self.server.do(f"delete from ithax_test.nights where (shop, id) in ({listed})")
            for key in keys:
                self.rows.pop(key, None)

    def night(self, number: int, events: int) -> None:
        chance = self.chance
        day = dt.datetime(2026, 1, 1) + dt.timedelta(days=number)
        write, gone, known = {}, [], list(self.rows)
        for _ in range(events):
            time_ = day + dt.timedelta(seconds=chance.randrange(86400))
            values = (chance.choice([1, 2.5, 7.125]), chance.choice(["a", "b", "é", None]), time_)
            what = chance.random()
            if what < 0.65 or not known:
                key, self.next = (chance.choice("xyz"), self.next), self.next + 1
                if chance.random() < 0.02:
                    self.late.append((number + chance.randint(1, 4), key, values))
                else:
                    write[key] = values
                continue
            key = chance.choice(known)
            if key not in self.rows or key in gone:
                continue
            if what < 0.85:
                write[key] = values
                self.silent.discard(key)
            elif what < 0.98:
                gone.append(key)
            else:
                write[key] = (values[0] + 100, values[1], write.get(key, self.rows[key])[2])
                self.silent.add(key)
        write |= {k: v for night, k, v in self.late if night == number}
        self.write({k: v for k, v in write.items() if k not in gone})
        self.remove(gone)


def _here(project) -> dict[tuple, tuple]:
    found = data.source_scan(project.store, "nights").collect()
    out = {
        (r["shop"], r["id"]): (float(r["amount"]), r["word"], r["updated"])
        for r in found.iter_rows(named=True)
    }
    assert len(out) == found.height
    return {k: (a, w, t.replace(tzinfo=None)) for k, (a, w, t) in out.items()}


@pytest.mark.parametrize("seed", range(int(os.environ.get("ITHAX_ML_TEST_RUNS", 1))))
def test_nights_of_changes_leave_no_row_missing_and_none_too_many(server, project, seed):
    """As in the trial of the integration sheet. The full size was run by hand: ITHAX_ML_TEST_RUNS=100."""
    shop, (nights, events) = (
        Shop(server, seed),
        (30, 1000) if "ITHAX_ML_TEST_RUNS" in os.environ else (9, 200),
    )
    shop.night(0, events)
    _connect(server)
    project.add("shop:ithax_test.nights", "nights")
    way = {"changed": "updated", "id": ["shop", "id"]}
    pipelines.save(project.store, "nights", "nights", least=0, changed_only={"nights": way})
    pipelines.refresh(project.store, "nights")
    for number in range(1, nights):
        shop.night(number, events)
        everything = number % 7 == 0
        pipelines.refresh(project.store, "nights", everything=everything)
        line = pipelines.history(project.store, "nights")[0]["copied"]["nights"]
        assert line["way"] == ("all" if everything else "changed"), line
        here = _here(project)
        assert here.keys() == shop.rows.keys()
        if everything:
            shop.silent.clear()
        old = {k for k in here if here[k] != shop.rows[k]}
        assert old <= shop.silent, [(k, here[k], shop.rows[k]) for k in old - shop.silent][:3]


def test_rows_that_change_while_they_are_asked_for(server, project):
    shop = Shop(server, 1)
    shop.night(0, 3000)
    _connect(server)
    project.add("shop:ithax_test.nights", "nights")
    way = {"changed": "updated", "id": ["shop", "id"]}
    pipelines.save(project.store, "nights", "nights", least=0, changed_only={"nights": way})
    pipelines.refresh(project.store, "nights")
    other, done = Server(server.kind, os.environ[PLACES[server.kind]]), threading.Event()
    shop.server, chance, ever = other, random.Random(5), set(shop.rows)

    def busy() -> None:
        time_ = dt.datetime(2026, 1, 1, 23)
        while not done.is_set():
            new, shop.next = ("w", shop.next), shop.next + 1
            ever.add(new)
            shop.write({new: (1, "new", time_), chance.choice(list(shop.rows)): (9, "changed", time_)})
            shop.remove([chance.choice(list(shop.rows))])

    thread = threading.Thread(target=busy)
    thread.start()
    try:
        for _ in range(int(os.environ.get("ITHAX_ML_TEST_RUNS", 5))):
            before = set(shop.rows)
            pipelines.refresh(project.store, "nights")
            assert pipelines.history(project.store, "nights")[0]["copied"]["nights"]["way"] == "changed"
            here = set(_here(project))
            assert here <= ever
            assert before & set(shop.rows) <= here  # there before, and there after
    finally:
        done.set()
        thread.join()
    pipelines.refresh(project.store, "nights")
    assert _here(project) == shop.rows


def test_a_time_of_day_and_a_length_of_time_keep_their_type(postgres, project):
    postgres.do(
        "drop table if exists ithax_test.shifts",
        "create table ithax_test.shifts (id int primary key, start time, late time, took interval, term interval)",
        "insert into ithax_test.shifts values (1, '08:30', '24:00', '1 day 02:30:00', '1 mon'), "
        "(2, '16:05:07.25', '07:00', '-00:30', '2 days'), (3, null, null, null, null)",
        "grant select on ithax_test.shifts to ithax_test_reader",
    )
    _connect(postgres)
    done = remote.copy_table(project.store, "shop", "ithax_test.shifts", "shifts")
    types = data.table_types(project.store, "shifts")
    assert (types["start"], types["took"]) == ("time", "duration_h")
    assert {types["late"], types["term"]} <= {"text", "category"}
    rows = project.frame("shifts", exact=True)
    assert [str(v) for v in rows["start"]] == ["08:30:00", "16:05:07.250000", "None"]
    assert rows["took"].to_list() == [26.5, -0.5, None]
    notes = " ".join(done["notes"])
    assert "24:00:00, which no clock shows" in notes and "months or years" in notes
    assert "'took'" not in notes and "written as text" not in notes
    postgres.do("update ithax_test.shifts set took = '3 days' where id = 1")
    remote.update(project.store, "shifts")
    assert project.frame("shifts")["took"].to_list() == [72.0, -0.5, None]


def test_the_zone_that_a_server_names_is_kept():
    said = {
        "a": "DateTime('Europe/Berlin')",
        "b": "Nullable(DateTime64(3, 'Asia/Tokyo'))",
        "c": "DateTime",
        "d": "DateTime64(6)",
        "e": "Array(DateTime('Europe/Berlin'))",
    }
    assert meant("clickhouse", said) == {"a": "Europe/Berlin", "b": "Asia/Tokyo"}
    said = {
        "a": "time without time zone",
        "b": "time(3) without time zone",
        "c": "time with time zone",
        "d": "interval",
        "e": "interval day to second",
        "f": "interval[]",
    }
    lengths = {"a": "INTERVAL DAY(2) TO SECOND(6)", "b": "INTERVAL YEAR(2) TO MONTH", "c": "TIMESTAMP(6)"}
    assert meant("oracle", lengths) == {"a": "length"}
    assert meant("postgresql", said) == dict(a="clock", b="clock", d="length", e="length")
