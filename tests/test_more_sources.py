"""InfluxDB 3 and Oracle, and Delta Lake with real files. Stand-ins answer everywhere (standin_influx.py, standin_oracle).
The same tests run with real servers, and some only there. Those are skipped unless they are named, as CI does on Linux:

LOWCODEML_TEST_ORACLE=oracle://system:pw@127.0.0.1:1522/FREEPDB1
LOWCODEML_TEST_INFLUXDB=influxdb://:token@127.0.0.1:8182/ithax_test
"""

from __future__ import annotations

import contextlib
import datetime as dt
import http.client
import itertools
import json
import os
import shutil
import socket
import struct
import threading
import time
import urllib.parse
from decimal import Decimal
from pathlib import Path

import polars as pl
import pytest
from conftest import PATIENCE
from standin_influx import InfluxStandIn
from standin_oracle import oracledb
from test_across import QUESTIONS, ask_many
from test_connections import certificates
from test_databases import _by_hand, home, project  # noqa: F401

import lowcodeml as lc
from lowcodeml import across, connections, data, passwords, pipelines, remote, store_files
from lowcodeml.cli import main
from lowcodeml.portable import PipelineError
from lowcodeml.source_base import engine

NAMES = {"oracle": "LOWCODEML_TEST_ORACLE", "influxdb": "LOWCODEML_TEST_INFLUXDB"}
PASSWORD = "rd'%@é/ pw1"


def _named(kind: str) -> tuple[dict, str]:
    if not (address := os.environ.get(NAMES[kind])):
        if os.environ.get("LOWCODEML_NEED_DATABASES"):
            pytest.fail(f"{NAMES[kind]} is not set.")
        pytest.skip(f"{NAMES[kind]} names no server")
    found = connections.parse_address(address)
    return found, found.pop("password")


class Source:
    """What the tests need to know about one kind: where it is, and the table with difficult values."""

    def __init__(
        self, kind: str, connection: dict, password: str | None, place: dict, period: str | None = None
    ):
        self.kind, self.password, self.place = kind, password, place
        self.connection = {"kind": kind, "name": "shop", "keep": "ask", "encryption": "off", **connection}
        self.all = {"column": period, "from": "1700-01-01"} if period else None
        self.server: InfluxStandIn | None = None

    def connect(self, **more) -> None:
        connections.save({**self.connection, **more}, self.password)

    @property
    def table(self) -> str:
        return f"{self.place['schema']}.{self.place['name']}"


# ---- Oracle


@pytest.fixture(scope="module")
def oracle_server():
    import oracledb

    found, password = _named("oracle")
    link = oracledb.connect(
        user=found["user"],
        password=password,
        host=found["address"],
        port=found["port"],
        service_name=found["database"],
    )
    link.autocommit = True

    def do(*lines: str, missing_ok: bool = False) -> None:
        for line in lines:
            try:
                link.cursor().execute(line)
            except oracledb.DatabaseError:
                if not missing_ok:
                    raise

    do("drop user ithax_test cascade", "drop user ithax_test_reader cascade", missing_ok=True)
    do(
        f'create user ithax_test identified by "{PASSWORD}" quota unlimited on users',
        f'create user ithax_test_reader identified by "{PASSWORD}"',
        "grant create session to ithax_test_reader",
    )
    yield do, {**found, "user": "ithax_test_reader"}
    link.close()


@pytest.fixture(scope="module")
def oracle(oracle_server) -> Source:
    do, connection = oracle_server
    do(
        """create table ithax_test.odd ("id" number(10) primary key, "whole" number(19), "free" number, "sized" number(8, 2),
        "minus" number(5, -2), "real_" binary_float, "double_" binary_double, "stamp" date, "fine" timestamp(9),
        "moment" timestamp(6) with time zone, "local" timestamp with local time zone, "word" varchar2(200), "short" char(6),
        "wide" nvarchar2(20), "doc" clob, "raw_" raw(4), "blob_" blob, "wait" interval day to second, "Id" int)""",
        """insert into ithax_test.odd values (1, 9007199254740993, 12345678901234567.25, 2.50, 12345, 0.1, binary_double_nan,
        to_date('2024-02-29 23:59:59', 'YYYY-MM-DD HH24:MI:SS'), timestamp '2024-02-29 23:59:59.123456789',
        timestamp '2024-02-29 23:59:59 +05:30', timestamp '2024-02-29 23:59:59 +05:30', 'Å''s "x"', 'ab', 'é😀',
        to_clob('long ') || rpad('x', 3000, 'y'), hextoraw('00FF'), hextoraw('01'), interval '1 2:03:04' day to second, 7)""",
        """insert into ithax_test.odd ("id", "whole", "free", "sized", "double_", "stamp", "moment", "word", "short", "wide")
        values (2, -1, -0.0000001, -2.50, 1e300d, to_date('-0044-03-15', 'SYYYY-MM-DD'),
        timestamp '1969-12-31 23:59:59 Europe/Berlin', '', '      ', 'z')""",
        """insert into ithax_test.odd ("id", "double_") values (3, -binary_double_infinity)""",
        """insert into ithax_test.odd ("id", "whole", "free", "sized", "double_", "stamp", "moment", "word", "short", "wide")
        values (4, 0, 0, 0, 0.1, date '2000-01-01', timestamp '2000-01-01 00:00:00 +00:00', 'zebra', 'zz', 'Z')""",
        """insert into ithax_test.odd ("id", "whole", "free", "sized", "stamp", "moment", "word")
        values (5, 9999999999999999999, -.5, 999999.99, date '9999-12-31', timestamp '9999-12-31 23:59:59 +00:00',
        'a\\b; drop table odd; --')""",
        "grant read on ithax_test.odd to ithax_test_reader",
        "comment on column ithax_test.odd.\"word\" is 'What was said'",
    )
    return Source("oracle", connection, PASSWORD, {"schema": "ITHAX_TEST", "name": "ODD"})


@pytest.fixture
def oracle_standin(tmp_path_factory, monkeypatch) -> Source:
    folder = tmp_path_factory.mktemp("oracle")
    oracledb.made(folder, PASSWORD, 1521, "PDB")
    monkeypatch.setenv(oracledb.VARIABLE, str(folder))
    before = [os.environ["PYTHONPATH"]] if os.environ.get("PYTHONPATH") else []
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join([str(Path(oracledb.__file__).parent), *before]))
    place = {"address": "127.0.0.1", "port": 1521, "database": "PDB", "user": "reader"}
    return Source("oracle", place, PASSWORD, {"schema": "ITHAX_TEST", "name": "ODD"})


# ---- InfluxDB


@pytest.fixture(scope="module")
def influx_server() -> Source:
    found, token = _named("influxdb")

    def send(path: str, body: str, method: str = "POST") -> int:
        link = http.client.HTTPConnection(found["address"], found["port"], timeout=30)
        link.request(
            method,
            path,
            body.encode(),
            {"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        )
        answer = link.getresponse()
        said = answer.read()
        link.close()
        assert answer.status < 300 or method == "DELETE", said
        return answer.status

    db = urllib.parse.quote(found["database"])
    send(f"/api/v3/configure/database?db={db}&hard_delete_at=now", "", "DELETE")
    send("/api/v3/configure/database", json.dumps({"db": found["database"]}))
    lines = [
        r'odd,Room=a\ b,site=x\,é id=1i,whole=9007199254740993i,double_=1.5,yes=true,word="Å\'s \"x\"" 1709251199123456789',
        'odd,Room=c id=2i,whole=-1i,double_=-0.0,yes=false,word="" -1000000000',
        "odd,site=z id=3i 946684800000000000",
        'odd,Room=c,site=z id=4i,whole=0i,double_=1e300,huge=18446744073709551615u,word="zebra" 946684800000000001',
        'odd id=5i,whole=9223372036854775807i,double_=0.1,word="a\\\\b; drop table odd; --" 1704067200000000000',
    ]
    send(f"/api/v3/write_lp?db={db}&precision=nanosecond", "\n".join(lines).replace("\\'", "'"))
    many = "\n".join(f"many,room=r{i % 7} value={i}.5,n={i}i {1_700_000_000 + i}" for i in range(60_000))
    send(f"/api/v3/write_lp?db={db}&precision=second", many)
    events = []
    for i in range(50):
        kind = ["kind=buy", "kind=see", None, "kind=N"][i % 4]
        fields = [f"id={i % 30}i", f"v={i % 8}", *([f"customer={i % 11}i"] if i % 5 else [])]
        events.append(
            f"{','.join(filter(None, ['events', kind]))} {','.join(fields)} {1743285600 + 50_000 * i}"
        )
    send(f"/api/v3/write_lp?db={db}&precision=second", "\n".join(events))
    return Source("influxdb", found, token, {"schema": "iox", "name": "odd"}, "time")


@pytest.fixture(scope="module")
def influx_standin():
    made = InfluxStandIn(PASSWORD, "ithax_test")
    source = Source("influxdb", made.connection(), PASSWORD, {"schema": "iox", "name": "odd"}, "time")
    source.server = made
    yield source
    made.close()


@pytest.fixture(params=["influx_server", "influx_standin"])
def influx(request) -> Source:
    return request.getfixturevalue(request.param)


# ---- Delta Lake


def _odd_rows() -> pl.DataFrame:
    utc = dt.UTC
    return pl.DataFrame(
        {
            "id": [1, 2, 3, 4, 5],
            "whole": [9007199254740993, -1, None, 0, 9223372036854775807],
            "sized": [Decimal("2.50"), Decimal("-2.50"), None, Decimal("0"), Decimal("999999.99")],
            "real_": [0.1, 1e30, None, 1.0, 2.0],
            "double_": [float("nan"), 1e300, float("-inf"), 0.1, None],
            "day": [
                dt.date(2024, 2, 29),
                dt.date(1900, 1, 1),
                None,
                dt.date(2000, 1, 1),
                dt.date(9999, 12, 31),
            ],
            "moment": [
                dt.datetime(2024, 2, 29, 18, 29, 59, 999999, utc),
                dt.datetime(1969, 12, 31, 23, 59, 59, 0, utc),
                None,
                dt.datetime(2000, 1, 1, tzinfo=utc),
                dt.datetime(2024, 1, 1, tzinfo=utc),
            ],
            "yes": [True, False, None, True, False],
            "word": ['Å\'s "x"', "", None, "zebra", "a\\b; drop table odd; --"],
            'a "b': ["é😀", "line\nbreak", None, "Z", "tab\there"],
            "list": [[1, None], [], None, [2], [3]],
        },
        schema_overrides={"sized": pl.Decimal(8, 2), "real_": pl.Float32, "moment": pl.Datetime("us", "UTC")},
    )


@pytest.fixture
def lake(tmp_path) -> Path:
    folder = tmp_path / "la'ke é"
    (folder / "north" / "days").mkdir(parents=True)
    _odd_rows().head(2).write_delta(folder / "odd")
    _odd_rows().slice(2).write_delta(folder / "odd", mode="append")
    pl.DataFrame({"day": ["a/b", "c=d", None], "n": [1, 2, 3]}).write_delta(
        folder / "north" / "days" / "parts", delta_write_options={"partition_by": ["day"]}
    )
    return folder


@pytest.fixture
def delta(lake) -> Source:
    return Source("delta", {"folder": str(lake)}, None, {"schema": "main", "name": "odd"})


@pytest.fixture(params=["oracle", "oracle_standin", "influx_server", "influx_standin", "delta"])
def source(request) -> Source:
    return request.getfixturevalue(request.param)


def _copied(project, source, name="odd", **options) -> tuple[pl.DataFrame, dict]:  # noqa: F811
    if source.all and "since" not in options and "where" not in options:
        options["since"] = source.all
    done = remote.copy_table(
        project.store, "shop", {**source.place, **options.pop("place", {})}, name, **options
    )
    df = store_files.read(data.source_file(project.store, done["id"]), exact=True)
    return df.sort("id") if "id" in df.columns else df, done


def _notes(project, name="odd") -> str:  # noqa: F811
    return " ".join(data.table_meta(project.store, name)["source"]["remote"]["notes"])


# ---- difficult values


def test_oracle_every_difficult_value(oracle, project):  # noqa: F811
    oracle.connect()
    df, _ = _copied(project, oracle)
    assert df["id"].to_list() == [1, 2, 3, 4, 5]
    assert df.schema["whole"] == pl.Decimal(19, 0)
    assert [None if v is None else int(v) for v in df["whole"]] == [
        9007199254740993,
        -1,
        None,
        0,
        9999999999999999999,
    ]
    assert df["free"].to_list() == [
        Decimal("12345678901234567.25"), Decimal("-0.0000001"), None, Decimal(0), Decimal("-0.5"),
    ]  # fmt: skip
    assert df["sized"].to_list() == [
        Decimal("2.50"),
        Decimal("-2.50"),
        None,
        Decimal(0),
        Decimal("999999.99"),
    ]
    assert df["minus"].to_list() == [12300, None, None, None, None]
    assert df["double_"].fill_nan(None).to_list() == [None, 1e300, float("-inf"), 0.1, None]
    assert df["stamp"].to_list() == [
        dt.datetime(2024, 2, 29, 23, 59, 59), None, None, dt.datetime(2000, 1, 1), dt.datetime(9999, 12, 31),
    ]  # fmt: skip
    assert df["fine"][0] == dt.datetime(2024, 2, 29, 23, 59, 59, 123456)
    zoned = dt.datetime(2024, 2, 29, 18, 29, 59, tzinfo=dt.UTC)
    assert df.schema["moment"] == df.schema["local"] == pl.Datetime("us", "UTC")
    assert df["moment"].to_list()[:2] == [zoned, dt.datetime(1969, 12, 31, 22, 59, 59, tzinfo=dt.UTC)]
    assert df["local"][0] == zoned
    assert df["word"].to_list() == ['Å\'s "x"', None, None, "zebra", "a\\b; drop table odd; --"]
    assert df["short"].to_list() == ["ab", None, None, "zz", None]
    assert df["wide"][0] == "é😀"
    assert df["doc"][0] == "long x" + "y" * 2999
    assert df["raw_"][0] == "00ff"
    assert df["wait"][0] == "1 days 02:03:04.000000"
    assert "blob_" not in df.columns and "Id_2" in df.columns
    notes = _notes(project)
    assert "'stamp': 1 date was" in notes and "'moment' has times with an offset" in notes
    assert "'fine': times with 9 digits" in notes and "empty text as a blank" in notes
    found = {c["name"]: c for c in remote.list_columns("shop", oracle.table)["columns"]}
    assert not found["blob_"]["usable"] and found["word"]["about"] == "What was said"
    assert remote.list_columns("shop", oracle.table)["key"] == ["id"]


def test_oracle_lengths_of_time_become_numbers(oracle_server, oracle, project):  # noqa: F811
    do, _ = oracle_server
    do("drop table ithax_test.waits", missing_ok=True)
    do(
        """create table ithax_test.waits ("id" int, "took" interval day(4) to second(2), "since" interval year to month)""",
        "insert into ithax_test.waits values (1, interval '0 01:30:00' day to second, interval '2-3' year to month)",
        "insert into ithax_test.waits values (2, interval '-1 12:00:00' day to second, null)",
        "insert into ithax_test.waits values (3, interval '1000 00:00:30.5' day(4) to second, null)",
        "insert into ithax_test.waits values (4, interval '-0 00:00:06' day to second, null)",
        "grant read on ithax_test.waits to ithax_test_reader",
    )
    oracle.connect()
    df, _ = _copied(project, oracle, "waits", place={"name": "WAITS"})
    assert df["took"].to_list() == [
        "0 days 01:30:00.00", "-1 days -12:00:00.00", "1000 days 00:00:30.50", "-0 days -00:00:06.00",
    ]  # fmt: skip
    assert project.types("waits")["took"] == "duration_h" and project.types("waits")["since"] in (
        "text",
        "category",
    )
    hours = [1.5, -36, 24000 + 30.5 / 3600, -6 / 3600]
    assert project.frame("waits")["took"].to_list() == pytest.approx(hours)


def test_oracle_numbers_with_too_many_digits(oracle_server, oracle, project):  # noqa: F811
    do, _ = oracle_server
    do("drop table ithax_test.thirds", missing_ok=True)
    do(
        "create table ithax_test.thirds (id int, third number, long_ number, big number)",
        "insert into ithax_test.thirds values (1, 1/3, 1/3, 1e125)",
        "insert into ithax_test.thirds values (2, 1e-130, 9007199254740993, 1)",
        "grant read on ithax_test.thirds to ithax_test_reader",
    )
    oracle.connect()
    df, _ = _copied(project, oracle, "thirds", place={"name": "THIRDS"})
    assert df["THIRD"].to_list() == [pytest.approx(1 / 3), 1e-130]
    assert df["LONG_"].to_list() == ["0." + "3" * 40, "9007199254740993"]  # rounding would change the second
    assert df["BIG"].to_list() == [1e125, 1.0]
    assert "rounded to about 16" in _notes(project, "thirds") and "It came as text" in _notes(
        project, "thirds"
    )


def test_influx_every_difficult_value(influx, project):  # noqa: F811
    influx.connect()
    df, _ = _copied(project, influx)
    assert df["id"].to_list() == [1, 2, 3, 4, 5]
    assert df["whole"].to_list() == [9007199254740993, -1, None, 0, 9223372036854775807]
    assert df.schema["time"] == pl.Datetime("ns", "UTC")
    assert df["time"].dt.epoch("ns").to_list() == [
        1709251199123456789, -1000000000, 946684800000000000, 946684800000000001, 1704067200000000000,
    ]  # fmt: skip
    assert df["double_"].to_list() == [1.5, 0.0, None, 1e300, 0.1]
    assert df["yes"].to_list() == [True, False, None, None, None]
    assert df["Room"].to_list() == ["a b", "c", None, "c", None] and df["site"].to_list()[:2] == ["x,é", None]
    assert df["word"].to_list() == ['Å\'s "x"', "", None, "zebra", "a\\b; drop table odd; --"]
    assert df["huge"].to_list()[3] == "18446744073709551615"
    assert "has times with an offset" in _notes(project)
    listed = remote.list_columns("shop", influx.table)["columns"]
    assert [c["name"] for c in listed[:3]] == ["time", "Room", "site"] and listed[1]["type"] == "tag"


def test_delta_every_difficult_value(delta, project):  # noqa: F811
    delta.connect()
    df, _ = _copied(project, delta)
    want = _odd_rows()
    for column in ("id", "whole", "sized", "real_", "day", "yes", "word", 'a "b'):
        assert df[column].to_list() == want[column].to_list(), column
    assert df["moment"].to_list() == want["moment"].to_list() and df.schema["moment"] == pl.Datetime(
        "us", "UTC"
    )
    assert df["double_"].fill_nan(None).to_list() == [None, 1e300, float("-inf"), 0.1, None]
    assert df["list"].to_list() == ["[1,null]", "[]", None, "[2]", "[3]"]
    parts, _ = _copied(project, delta, "parts", place={"schema": "north.days", "name": "parts"})
    assert {*parts.rows()} == {("a/b", 1), ("c=d", 2), (None, 3)}


# ---- which rows

FILTERS = {
    "id": [3, 1],
    "whole": [9007199254740993, 9007199254740992, 0, "0.5"],
    "free": ["-0.5", 0, "12345678901234567.25"],
    "sized": ["2.5", 0, "2.505"],
    "double_": ["0.1", 1, "1e300"],
    "day": ["2024-02-29", "2000-01-01"],
    "stamp": ["2024-02-29 23:59:59", "2000-01-01", "2024-02-29 23:59:59.5"],
    "moment": ["2024-01-01", "2024-02-29 18:29:59", "2024-02-29T23:59:59+05:30"],
    "local": ["2024-02-29 18:29:59"],
    "time": ["2000-01-01", "2024-02-29 23:59:59.123456", "1970-01-01"],
    "word": ["", "zebra", "a\\b; drop table odd; --", 'Å\'s "x"', "a", "x" * 1500],
    "short": ["ab", "ab    ", ""],
    "wide": ["é😀", "z", "Z", "\uffff"],
    "doc": ["long", ""],
    "Room": ["c", "a b", ""],
    "yes": ["yes", False],
    'a "b': ["line\nbreak", "Z", "tab\there", "é"],
}


def test_a_condition_chooses_the_same_rows_there_and_here(source, project):  # noqa: F811
    """Each condition on its own: what comes back equals the condition checked by DuckDB on the whole table."""
    source.connect()
    helper = remote._helper(connections.get("shop"))
    to, tried = project.store.path / ".tmp" / "one.parquet", 0
    df, _ = _copied(project, source)
    db = engine()
    shown = df.with_columns(pl.col(pl.Datetime("ns", "UTC")).dt.cast_time_unit("us"))  # as a project shows it
    db.register("odd", shown)
    for column, values in FILTERS.items():
        if column not in df.columns:
            continue
        asked = [{"column": column, "op": o} for o in ("blank", "not_blank")]
        asked += [{"column": column, "op": "in", "value": values}]
        ops = ("=", "!=") if column == "yes" else ("=", "!=", "<", "<=", ">", ">=")
        asked += [{"column": column, "op": o, "value": v} for o, v in itertools.product(ops, values)]
        for one in asked:
            got = helper.ask(
                "fetch", 20, table=source.place, to=str(to), columns=["id"], where=[one], seconds=20
            )
            assert got["rows"] == len(ids := pl.read_parquet(to)["id"].to_list())
            assert sorted(ids) == _by_hand(db, column, one, df.schema[column]), one
            tried += 1
    assert tried > 80


def test_only_the_rows_that_a_condition_wants_travel(source, project):  # noqa: F811
    source.connect()
    helper = remote._helper(connections.get("shop"))
    to = str(project.store.path / ".tmp" / "one.parquet")
    (project.store.path / ".tmp").mkdir(exist_ok=True)
    for one in ({"column": "whole", "op": ">", "value": 0}, {"column": "word", "op": "=", "value": "zebra"}):
        got = helper.ask("fetch", 20, table=source.place, to=to, columns=["id"], where=[one], seconds=20)
        assert got["arrived"] == got["rows"] and not got["left"]
    got = helper.ask("fetch", 20, table=source.place, to=to, columns=["id"], limit=2, seconds=20)
    assert got["rows"] == 2


# ---- one query over all of them


def test_one_query_over_the_source_and_the_project(source, project, tmp_path):  # noqa: F811
    source.connect()
    pl.DataFrame({"id": [1, 2, 4], "called": ["one", "two", "four"]}).write_csv(tmp_path / "names.csv")
    project.add(str(tmp_path / "names.csv"), "names")
    when = " and o.time > timestamp '1900-01-01'" if source.all else ""
    sql = f"select n.called, o.word from shop.odd o join names n on n.id = o.id where o.whole >= 0{when} order by 1"
    assert project.query(sql).rows() == [("four", "zebra"), ("one", 'Å\'s "x"')]
    project.save_query(sql, "joined")
    [sent] = data.table_meta(project.store, "joined")["source"]["live"]
    assert (sent["rows"], len(sent["columns"])) == (3, 3 if source.all else 2) or sent["rows"] == 3


WORDS = [None, "N", "S", "", "a'b", "a\n(id = 1)\nb", "ä", "Nord"]
START = dt.datetime(2025, 3, 29, 22, tzinfo=dt.UTC)


def _orders() -> pl.DataFrame:
    return pl.DataFrame(
        [
            {
                "id": i % 40,
                "customer": None if i % 7 == 0 else i % 9,
                "region": WORDS[i % 8],
                "amount": Decimal(i * 37 % 100) / 4,
                "d": [float("nan"), None, *[i / 3] * 4][i % 6],
                "ts": START + i * dt.timedelta(hours=5),
                "x=1 AND y": i % 3,
                "Paid": [True, False, None][i % 3],
            }
            for i in range(60)
        ],
        schema_overrides={"amount": pl.Decimal(12, 2), "ts": pl.Datetime("us", "UTC")},
    )


@pytest.fixture
def orders_lake(tmp_path) -> dict:
    folder = tmp_path / "lake"
    folder.mkdir()
    for i in range(4):  # several files, so that some of them can be left out
        _orders().slice(15 * i, 15).write_delta(folder / "orders", mode="append")
    return {"kind": "delta", "folder": str(folder)}


def test_random_questions_over_oracle_and_delta(oracle_server, orders_lake, project):  # noqa: F811
    do, oracle = oracle_server
    do("drop table ithax_test.orders", "drop table ithax_test.events", missing_ok=True)
    do(
        """create table ithax_test.orders ("id" number(18), "customer" number(9), "region" varchar2(20), "amount" number(12, 2),
        "d" binary_double, "ts" timestamp with time zone, "x=1 AND y" int, "Paid" boolean)""",
        """insert into ithax_test.orders select mod(i, 40), case when mod(i, 7) = 0 then null else mod(i, 9) end,
        case mod(i, 8) when 1 then 'N' when 2 then 'S' when 4 then 'a''b' when 5 then 'a' || chr(10) || '(id = 1)' || chr(10) || 'b'
        when 6 then 'ä' when 7 then 'Nord' end, mod(i * 37, 100) / 4, case mod(i, 6) when 0 then binary_double_nan
        when 1 then null else to_binary_double(i) / 3 end, timestamp '2025-03-29 22:00:00 +00:00' + numtodsinterval(i * 5, 'HOUR'),
        mod(i, 3), case mod(i, 3) when 0 then true when 1 then false end from (select level - 1 i from dual connect by level < 61)""",
        """create table ithax_test.events ("id" number(18), "customer" number(9), "kind" varchar2(9), "v" binary_double, "ts" date)""",
        """insert into ithax_test.events select mod(i, 30), case when mod(i, 5) = 0 then null else mod(i, 11) end,
        case mod(i, 4) when 0 then 'buy' when 1 then 'see' when 3 then 'N' end, mod(i, 8), date '2025-03-29' + mod(i, 9)
        from (select level - 1 i from dual connect by level < 51)""",
        "grant read on ithax_test.orders to ithax_test_reader",
        "grant read on ithax_test.events to ithax_test_reader",
        "begin dbms_stats.gather_schema_stats('ITHAX_TEST'); end;",
    )
    connections.save({**oracle, "name": "shop", "encryption": "off", "keep": "ask"}, PASSWORD)
    connections.save({**orders_lake, "name": "mill"})
    remote.copy_table(project.store, "shop", "ITHAX_TEST.EVENTS", "events")
    remote.copy_table(project.store, "mill", "orders", "orders")
    copied = {"events": ("shop", "ithax_test"), "orders": ("mill", "main")}
    places = {
        "shop.ithax_test.events": "events",
        "shop.events": "events",
        "mill.orders": "orders",
        "events": "events",
    }
    ask_many(project, copied, places)
    remote.copy_table(project.store, "shop", "ITHAX_TEST.ORDERS", "orders")
    copied["orders"] = ("shop", "ithax_test")
    ask_many(project, copied, {"shop.orders": "orders", "shop.events": "events", "orders": "orders"})


def test_random_questions_over_influx_and_delta(influx, orders_lake, project):  # noqa: F811
    influx.connect(name="shop")
    connections.save({**orders_lake, "name": "mill"})
    remote.copy_table(project.store, "shop", "iox.events", "events", since={**influx.all})
    remote.copy_table(project.store, "mill", "orders", "orders")
    copied = {"events": ("shop", "iox"), "orders": ("mill", "main")}
    places = {
        "shop.iox.events": "events",
        "shop.events": "events",
        "mill.orders": "orders",
        "orders": "orders",
    }
    ask_many(project, copied, places, questions=QUESTIONS // 4 if influx.server else QUESTIONS, large=True)


def test_a_pipeline_brings_it_up_to_date(source, project):  # noqa: F811
    source.connect()
    df, _ = _copied(project, source)
    pipelines.save(project.store, "nightly", "odd")
    done = pipelines.refresh(project.store, "nightly")
    assert done["result"] in ("done", "nothing new"), done
    assert project.query("select count(*) n from odd").item() == df.height


# ---- InfluxDB: a range of time


def test_influx_wants_a_period(influx, project):  # noqa: F811
    influx.connect()
    with pytest.raises(PipelineError, match="Choose a period by time first") as error:
        remote.copy_table(project.store, "shop", "iox.many", "many")
    assert error.value.code == "period"
    with pytest.raises(PipelineError, match="Choose a period"):
        remote.estimate("shop", "iox.many")
    with pytest.raises(PipelineError, match=r"does not say how many rows.*WHERE \"time\" >=") as error:
        project.query("select count(*) from shop.many")
    assert error.value.code == "large"
    since = {"column": "time", "from": "2023-11-15", "to": "2023-11-15"}
    df, done = _copied(project, influx, "many", place={"name": "many"}, since=since)
    first, last = df["time"].min(), df["time"].max()
    assert first == dt.datetime(2023, 11, 15, tzinfo=dt.UTC) and last.date() == first.date()
    assert done["rows"] == df.height == 1_700_000_000 + 60_000 - int(first.timestamp())
    assert project.query("select count(*) n from shop.many", large=True).item() == 60_000


# ---- Delta Lake: versions, and files that are elsewhere


def test_delta_versions(delta, lake, project):  # noqa: F811
    delta.connect()
    found = remote.list_columns("shop", delta.table)
    assert [h["version"] for h in found["history"]] == [1, 0] and found["version"] == 1
    assert found["history"][0]["time"].startswith("20") and "place" not in found
    old, _ = _copied(project, delta, "old", version=0)
    assert old["id"].to_list() == [1, 2]
    new, _ = _copied(project, delta, "new")
    assert new.height == 5
    kept = data.table_meta(project.store, "new")["source"]["remote"]
    assert (
        kept["table_version"] == 1
        and "version" not in data.table_meta(project.store, "new")["options"]["remote"]["table"]
    )
    assert data.table_meta(project.store, "old")["options"]["remote"]["table"]["version"] == 0
    from deltalake import DeltaTable

    DeltaTable(lake / "odd").delete("id = 3")
    assert remote.update(project.store, "old")["rows"] == 2  # it stays at its version
    assert remote.update(project.store, "new")["rows"] == 4  # and this one goes on
    with pytest.raises(PipelineError, match="version of the table is no longer there"):
        _copied(project, delta, "none", version=99)
    with pytest.raises(PipelineError, match="A version is a number"):
        _copied(project, delta, "none", version="x")


def _rewrite(table: Path, change) -> None:
    file = max((table / "_delta_log").glob("*.json"))
    lines = [json.loads(line) for line in file.read_text("utf-8").splitlines()]
    file.write_text("\n".join(json.dumps(change(one)) for one in lines), encoding="utf-8")


@pytest.mark.parametrize("way", ["absolute", "up", "marks"])
def test_delta_files_outside_of_the_table_are_refused(delta, lake, tmp_path, project, way):  # noqa: F811
    secret = tmp_path / "secret.parquet"
    pl.DataFrame({"id": [99]}).write_parquet(secret)
    pl.DataFrame({"id": [1]}).write_delta(lake / "bad")
    pl.DataFrame({"id": [2]}).write_delta(lake / "bad", mode="append")
    named = {"absolute": secret.as_uri(), "up": "../../secret.parquet"}

    def change(one: dict) -> dict:
        if "add" in one and way in named:
            one["add"] |= {"path": named[way], "size": secret.stat().st_size, "stats": None}
        elif "add" in one:
            marks = {
                "storageType": "p",
                "pathOrInlineDv": secret.as_uri(),
                "offset": 1,
                "sizeInBytes": 1,
                "cardinality": 1,
            }
            one["add"]["deletionVector"] = marks
        return one

    _rewrite(lake / "bad", change)
    delta.connect()
    with pytest.raises(PipelineError, match=r"outside of its own folder|answered"):
        _copied(project, delta, "bad", place={"name": "bad"})
    assert not (project.store.path / "data" / "bad").exists()


def test_delta_rows_that_are_only_marked_as_deleted(delta, lake, project):  # noqa: F811
    """Databricks and Spark leave the file as it is and write down which of its rows are gone."""
    pl.DataFrame({"id": [1, 2, 3, 4]}).write_delta(lake / "marked")
    gone = [1, 3]  # by position, in the format of Roaring bitmaps
    bitmap = struct.pack("<iiHHI", 12346, 1, 0, len(gone) - 1, 16) + struct.pack(f"<{len(gone)}H", *gone)
    marks = struct.pack("<iqi", 1681511377, 1, 0) + bitmap
    digits = "0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ.-:+=^!/*?&<>()[]{}@%$#"
    words = struct.unpack(f">{len(marks) // 4}I", marks)
    inline = "".join(digits[word // 85**i % 85] for word in words for i in (4, 3, 2, 1, 0))

    def change(one: dict) -> dict:
        if "add" in one:
            one["add"]["deletionVector"] = {
                "storageType": "i", "pathOrInlineDv": inline, "sizeInBytes": len(marks), "cardinality": len(gone),
            }  # fmt: skip
        if "protocol" in one:
            features = ["deletionVectors"]
            one["protocol"] = {"minReaderVersion": 3, "minWriterVersion": 7} | dict.fromkeys(
                ("readerFeatures", "writerFeatures"), features
            )
        if "metaData" in one:
            one["metaData"]["configuration"] = {"delta.enableDeletionVectors": "true"}
        return one

    _rewrite(lake / "marked", change)
    delta.connect()
    assert _copied(project, delta, "marked", place={"name": "marked"})[0]["id"].to_list() == [1, 3]


def test_delta_a_folder_that_is_one_table(lake, project):  # noqa: F811
    connections.save({"kind": "delta", "name": "one", "folder": str(lake / "odd")})
    assert [t["name"] for t in remote.list_tables("one")["tables"]] == ["odd"]
    assert remote.copy_table(project.store, "one", "odd")["rows"] == 5
    with pytest.raises(PipelineError, match="There is no folder"):
        connections.save({"kind": "delta", "name": "two", "folder": str(lake / "nothing")})
    shutil.rmtree(lake)
    with pytest.raises(PipelineError, match="is not there"):
        remote.close_all()
        remote.list_tables("one")


# ---- one question


def test_influx_times_mean_the_same_live_and_in_a_copy(influx, project):  # noqa: F811
    """The server keeps billionths of a second, a copy shows millionths."""
    influx.connect()
    _copied(project, influx)
    alike = lambda where: [  # noqa: E731
        project.query(f"select id from {t} where time > '1900-01-01' and {where} order by id")["id"].to_list()
        for t in ("odd", "shop.odd")
    ]
    found = 0
    for op in ("=", "<>", "<", "<=", ">", ">="):
        for value in (
            "2024-02-29 23:59:59.123456",
            "2024-02-29 23:59:59.123457",
            "2000-01-01",
            "1969-12-31 23:59:59",
        ):
            copy, live = alike(f"time {op} timestamp '{value}'")
            assert copy == live, (op, value)
            found += len(live)
    assert found > 20
    for where in (
        "time in (timestamp '2024-02-29 23:59:59.123456', timestamp '2000-01-01')",
        "time between timestamp '2000-01-01' and timestamp '2024-02-29 23:59:59.123456'",
        "time > now() - interval '30 years'",
        "time <= timestamptz '2024-02-29 23:59:59.123456+00'",
        "time::timestamptz > now() - interval '30 years'",
        "time - interval '1 day' < timestamp '2000-01-01'",
    ):
        copy, live = alike(where)
        assert copy == live and live, where
    joined = "select count(*) n from odd join shop.odd s on s.time = odd.time and s.id = odd.id where s.time > '1900-01-01'"
    assert project.query(joined)["n"].item() == 5
    # So many rows are enough only when all conditions mean the same there.
    some = project.query("select id from shop.odd where time > timestamp '2000-01-01' limit 2")
    assert some.height == 2 and {*some["id"]} <= {1, 5}


def test_delta_can_be_read_while_somebody_writes(delta, lake, project):  # noqa: F811
    delta.connect()
    log = lake / "odd" / "_delta_log"
    (log / f"{2:020}.json#1").write_text("{")
    (log / f"{2:020}.json.tmp").write_text("{")
    (log / f"{3:020}.checkpoint.parquet#1").write_text("")
    assert project.query("select id from shop.odd").height == 5
    assert [h["version"] for h in remote.list_columns("shop", "main.odd")["history"]] == [1, 0]


def test_delta_one_question_reads_one_version(delta, lake, project, monkeypatch):  # noqa: F811
    delta.connect()
    fetch, calls = across._fetch_one, []

    def slowly(*args, **more):
        fetch(*args, **more)
        calls.append(1)
        if len(calls) == 1:  # between the first and the second reading
            _odd_rows().head(1).write_delta(lake / "odd", mode="append")

    monkeypatch.setattr(across, "_fetch_one", slowly)
    sql = (
        "select (select count(*) from shop.odd where id < 3) + (select count(*) from shop.odd where id > 0) n"
    )
    assert project.query(sql, fresh=True)["n"].item() == 7 and len(calls) == 2
    assert project.query(sql, fresh=True)["n"].item() == 9


def test_oracle_one_question_reads_one_moment(oracle_server, oracle, project, monkeypatch):  # noqa: F811
    do, _ = oracle_server
    do("drop table ithax_test.marks", missing_ok=True)
    do(
        "create table ithax_test.marks (id int primary key, mark varchar2(1))",
        "insert into ithax_test.marks select level, 'a' from dual connect by level <= 100",
        "grant read on ithax_test.marks to ithax_test_reader",
    )
    oracle.connect()
    fetch, calls = across._fetch_one, []

    def slowly(*args, **more):
        fetch(*args, **more)
        calls.append(1)
        do("update ithax_test.marks set mark = case mark when 'a' then 'b' else 'a' end")

    monkeypatch.setattr(across, "_fetch_one", slowly)
    sql = "select (select count(*) from shop.marks where mark = 'a') + (select count(*) from shop.marks where mark = 'b') n"
    for _ in range(3):
        assert project.query(sql, fresh=True)["n"].item() == 100
    assert len(calls) >= 6


def test_oracle_test_rows_are_known_by_every_way_to_a_table(oracle_server, oracle, project):  # noqa: F811
    do, _ = oracle_server
    do("drop table ithax_test.visits cascade constraints", missing_ok=True)
    do(
        "create table ithax_test.visits (seen_at timestamp(6) with local time zone primary key, id int, answer varchar2(3))",
        "insert into ithax_test.visits select timestamp '2025-01-01 00:00:00 +00:00' + numtodsinterval(level, 'HOUR'), "
        "level, case mod(level, 3) when 0 then 'yes' else 'no' end from dual connect by level <= 200",
        "create or replace view ithax_test.shown as select id, answer from ithax_test.visits",
        "create or replace synonym ithax_test.other_name for ithax_test.shown",
        "create or replace view ithax_test.shown_twice as select id from ithax_test.other_name",
        "create or replace function ithax_test.same(x int) return int is begin return x; end;",
        "create or replace view ithax_test.worked_out as select ithax_test.same(id) id from ithax_test.visits",
        *(
            f"grant read on ithax_test.{t} to ithax_test_reader"
            for t in ("visits", "shown", "shown_twice", "worked_out")
        ),
    )
    do("begin dbms_stats.gather_table_stats('ITHAX_TEST', 'VISITS'); end;")
    oracle.connect()
    remote.copy_table(project.store, "shop", {"schema": "ITHAX_TEST", "name": "VISITS"}, "visits", large=True)
    project.store.update(lambda m: m.update(task="classification"))
    project.roles("visits", ANSWER="target")
    project.split("visits")
    left = project.query("select id from visits")
    assert 0 < left.height < 200
    assert {*project.query("select id from shop.visits")["ID"]} == {*left["ID"]}
    connections.save({**oracle.connection, "name": "other", "address": "localhost"}, oracle.password)
    assert project.query("select id from other.visits").height == left.height
    for view in ("shown", "shown_twice", "worked_out"):
        with pytest.raises(PipelineError, match="could show them"):
            project.query(f"select * from shop.{view} join visits using (id)", large=True)


# ---- connecting


def test_the_test_of_a_connection(source):
    done = remote.test(source.connection, source.password)
    assert done["tables"] >= 1
    if source.kind == "influxdb":
        assert done["admin"] and "InfluxDB 3 Core has no others" in done["warns"][0]
    else:
        assert not done["admin"] and "Nothing found" in done["says"]


def test_oracle_an_account_that_may_change_a_table(oracle_server, oracle):
    do, _ = oracle_server
    do("grant update on ithax_test.odd to ithax_test_reader")
    try:
        assert remote.test(oracle.connection, PASSWORD)["changes"] == ["ITHAX_TEST.ODD"]
    finally:
        do("revoke update on ithax_test.odd from ithax_test_reader")
        do("grant read on ithax_test.odd to ithax_test_reader")


@pytest.mark.parametrize("kind", ["oracle", "oracle_standin", "influx_server", "influx_standin"])
def test_what_goes_wrong_is_said_in_words(kind, request, project):  # noqa: F811
    source = request.getfixturevalue(kind)
    secret = "wrong-secret-9f2"

    def said(password=source.password, **more) -> str:
        with pytest.raises(PipelineError) as error:
            remote.test({**source.connection, **more}, password)
        assert secret not in str(error.value) and source.password not in str(error.value)
        return str(error.value)

    assert "refused the" in said(secret)
    assert "no database of this name" in said(database="nothing_here")
    assert "nothing answers on the port" in said(port=1)
    source.connect()
    with pytest.raises(PipelineError, match="no such table"):
        remote.list_columns("shop", {"schema": source.place["schema"], "name": "nothing"})


@contextlib.contextmanager
def _encrypted(folder: Path, port: int):
    """An encrypted way to the server, as a load balancer gives it. The test servers themselves speak without."""
    context = certificates(folder)
    ear = socket.create_server(("127.0.0.1", 0))

    def pump(one: socket.socket, other: socket.socket) -> None:
        with contextlib.suppress(OSError):
            while said := one.recv(65536):
                other.sendall(said)
        for end in (one, other):
            with contextlib.suppress(OSError):
                end.shutdown(socket.SHUT_RDWR)

    def serve() -> None:
        with contextlib.suppress(OSError):
            while True:
                near, _ = ear.accept()
                try:
                    near = context.wrap_socket(near, server_side=True)
                except OSError:
                    continue
                far = socket.create_connection(("127.0.0.1", port))
                for pair in ((near, far), (far, near)):
                    threading.Thread(target=pump, args=pair, daemon=True).start()

    threading.Thread(target=serve, daemon=True).start()
    try:
        yield ear.getsockname()[1]
    finally:
        ear.close()


@pytest.mark.parametrize("kind", ["oracle", "influx_server", "influx_standin"])
def test_the_server_has_to_prove_who_it_is(kind, request, tmp_path, project):  # noqa: F811
    source = request.getfixturevalue(kind)
    with _encrypted(tmp_path, source.connection["port"]) as port:
        ours = {**source.connection, "address": "127.0.0.1", "port": port, "encryption": "checked"}
        with pytest.raises(PipelineError, match="certificate is not known"):
            remote.test(ours, source.password)
        ours = connections.from_page(ours | {"certificate_text": (tmp_path / "ca.pem").read_text()})
        with pytest.raises(PipelineError, match="another address"):
            remote.test(ours, source.password)
        ours["certificate_name"] = "db.test"
        assert remote.test(ours, source.password)["tables"] >= 1
        connections.save(ours, source.password)
        assert _copied(project, source)[0].height == 5
        assert remote.test({**source.connection, "port": port, "encryption": "unchecked"}, source.password)[
            "tables"
        ]
    with pytest.raises(PipelineError):  # an answer without encryption is no answer
        remote.test({**ours, "port": source.connection["port"]}, source.password)


def test_oracle_stops_on_the_server(oracle_server, oracle, project):  # noqa: F811
    do, _ = oracle_server
    do(
        "create or replace view ithax_test.slow as select a.object_id as id from all_objects a, all_objects b, all_objects c "
        "where a.object_name || b.object_name = c.object_name",
        "grant read on ithax_test.slow to ithax_test_reader",
    )
    oracle.connect()
    failed: list[PipelineError] = []

    def work() -> None:
        try:
            remote.copy_table(project.store, "shop", "ITHAX_TEST.SLOW", "slow")
        except PipelineError as error:
            failed.append(error)

    thread = threading.Thread(target=work)
    thread.start()
    time.sleep(3)
    begun = time.monotonic()
    remote.stop("shop")
    thread.join(30)
    assert failed and failed[0].code == "stopped" and time.monotonic() - begun < 15
    assert remote.list_columns("shop", oracle.table)["columns"]  # and the next question is answered


@pytest.mark.parametrize("kind", ["oracle_standin", "influx_standin"])
def test_a_stop_reaches_the_stand_ins(kind, request, project):  # noqa: F811
    source = request.getfixturevalue(kind)
    source.connect()
    failed: list[PipelineError] = []
    more = {"since": source.all} if source.all else {}

    def work() -> None:
        try:
            place = {"schema": source.place["schema"], "name": "slow" if source.all else "SLOW"}
            remote.copy_table(project.store, "shop", place, "slow", large=True, **more)
        except PipelineError as error:
            failed.append(error)

    thread = threading.Thread(target=work)
    thread.start()
    if source.all:
        assert source.server.waiting.wait(PATIENCE)
    else:
        time.sleep(1.5)  # any moment will do: a stop holds for whatever comes next
    remote.stop("shop")
    thread.join(PATIENCE)
    assert failed and failed[0].code == "stopped"
    assert not source.all or source.server.left.wait(PATIENCE)
    assert remote.list_columns("shop", source.table)["columns"]


def test_no_secret_is_written_anywhere(source, project, tmp_path):  # noqa: F811
    if source.password is None:
        pytest.skip("a folder has no password")
    source.connect()
    _copied(project, source)
    for path in tmp_path.rglob("*"):
        if path.is_file():
            assert source.password.encode() not in path.read_bytes(), path


def test_words_for_each_kind():
    for kind in ("oracle", "influxdb", "delta"):
        assert "only" in connections.message(kind)
    found = connections.parse_address("oracle://reader:pw@db.example.org/sales")
    assert (found["kind"], found["port"], found["database"]) == ("oracle", 2484, "sales")
    with pytest.raises(PipelineError, match="name of the service"):
        connections.checked({"kind": "oracle", "name": "a", "address": "db.example.org", "user": "u"})
    with pytest.raises(PipelineError, match="can't be reached through a web proxy"):
        connections.checked(
            {
                "kind": "oracle",
                "name": "a",
                "address": "db",
                "user": "u",
                "database": "d",
                "proxy": "http://p:1",
            }
        )
    assert passwords.find({"kind": "delta", "name": "lake", "folder": "/x"})[0] == ""


def test_delta_on_the_command_line(lake, tmp_path, capsys, monkeypatch):
    folder = str(tmp_path / "project")
    monkeypatch.setattr("getpass.getpass", lambda *_: pytest.fail("a folder has no password"))
    assert main(["connect", "add", "lake", "--folder", str(lake)]) == 0
    assert "Connected. 2 tables." in capsys.readouterr().out
    assert main(["connect", "list"]) == 0 and str(lake) in capsys.readouterr().out
    assert main(["connect", "columns", "lake:main.odd"]) == 0
    assert "  version 1, 20" in capsys.readouterr().out
    assert main(["create", folder]) == 0
    assert main(["add", "-p", folder, "lake:main.odd", "--name", "old", "--version", "0"]) == 0
    demo = lc.open(folder)
    assert demo.query("select count(*) n from old").item() == 2
    assert demo.add("lake:north.days.parts", "parts", version=0)["rows"] == 3
    capsys.readouterr()
    assert main(["query", "-p", folder, "select count(*) n from lake.odd"]) == 0
    assert "lake: main.odd, version 1: 5 rows sent" in capsys.readouterr().out
    assert main(["connect", "password", "lake"]) != 0 and "needs no password" in capsys.readouterr().err
