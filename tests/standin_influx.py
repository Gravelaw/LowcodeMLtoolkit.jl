"""A stand-in for InfluxDB 3, for computers without one. DuckDB answers the queries, as far as both understand the same.

Like the real server it notices when nobody waits for an answer any more, and sends nothing at all for no rows.
"""

from __future__ import annotations

import json
import select
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import duckdb

TYPES = {
    "BIGINT": "Int64", "UBIGINT": "UInt64", "DOUBLE": "Float64", "BOOLEAN": "Boolean", "VARCHAR": "Utf8",
    "TIMESTAMP_NS": "Timestamp(Nanosecond, None)",
}  # fmt: skip
TAGS = ("Room", "site", "room", "kind")
ROWS = [
    """create table iox.odd (id bigint, whole bigint, double_ double, yes boolean, huge ubigint, word varchar,
    "Room" varchar, site varchar, time timestamp_ns)""",
    """insert into iox.odd values
    (1, 9007199254740993, 1.5, true, null, 'Å''s "x"', 'a b', 'x,é', '2024-02-29 23:59:59.123456789'),
    (2, -1, -0.0, false, null, '', 'c', null, '1969-12-31 23:59:59'),
    (3, null, null, null, null, null, null, 'z', '2000-01-01'),
    (4, 0, 1e300, null, 18446744073709551615, 'zebra', 'c', 'z', '2000-01-01 00:00:00.000000001'),
    (5, 9223372036854775807, 0.1, null, null, 'a\\b; drop table odd; --', null, null, '2024-01-01')""",
    """create table iox.many as select i + 0.5::double as value, i as n, 'r' || i % 7 as room,
    make_timestamp_ns((1700000000 + i) * 1000000000) as time from range(60000) t(i)""",
    """create table iox.events as select i % 30 as id, (i % 8)::double as v, if(i % 5 > 0, i % 11, null) as customer,
    ['buy', 'see', null, 'N'][i % 4 + 1] as kind, make_timestamp_ns((1743285600 + 50000 * i) * 1000000000) as time
    from range(50) t(i)""",
    "create table iox.slow as select 1::bigint as id, '2024-01-01'::timestamp_ns as time",
]


class InfluxStandIn:
    def __init__(self, token: str, database: str):
        self.token, self.database = token, database
        self.left = threading.Event()  # somebody hung up before the answer
        self.waiting = threading.Event()
        self.closed = threading.Event()
        self.db = duckdb.connect()
        self.db.execute("create schema iox")
        for line in ROWS:
            self.db.execute(line)
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_GET(self):
                about = {
                    "x-influxdb-version": "3.0", "x-influxdb-build": "Core",
                    "cluster-uuid": f"stand-in at {outer.server.server_port}",
                }  # fmt: skip
                outer.send(self, 200, b"{}", about)

            def do_POST(self):
                outer.answer(self)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.closed.set()
        self.server.shutdown()
        self.server.server_close()

    def connection(self) -> dict:
        return {
            "kind": "influxdb", "address": "127.0.0.1", "port": self.server.server_port, "database": self.database,
        }  # fmt: skip

    def answer(self, h: BaseHTTPRequestHandler) -> None:
        asked = json.loads(h.rfile.read(int(h.headers["Content-Length"])))
        if h.headers["Authorization"].encode("latin-1").decode() != f"Bearer {self.token}":
            return self.send(h, 401, b'{"error": "the request was not authenticated"}')
        if asked["db"] != self.database:
            return self.send(h, 404, json.dumps({"error": f"database not found: {asked['db']}"}).encode())
        sql, values = asked["q"], asked["params"]
        if '"slow"' in sql and asked["format"] == "parquet":
            self.waiting.set()
            while not self.closed.is_set():
                if select.select([h.connection], [], [], 0.1)[
                    0
                ]:  # with nothing to read: the other end is gone
                    self.left.set()
                    h.close_connection = True
                    return
        try:
            if asked["format"] == "parquet":
                return self.send(h, 200, self.parquet(sql, values))
            return self.send(h, 200, json.dumps(self.rows(sql, values)).encode())
        except duckdb.Error as error:
            self.send(h, 400, json.dumps({"error": f"query error: {error}"}).encode())

    def rows(self, sql: str, values: dict) -> list[dict]:
        if "now()" in sql:
            return [{"now": time.time_ns()}]
        found = self.db.cursor().execute(sql, values or None)
        names = [d[0] for d in found.description]
        out = [dict(zip(names, row, strict=True)) for row in found.fetchall()]
        for one in out if "information_schema.columns" in sql else ():
            tag = one["column_name"] in TAGS
            one["data_type"] = "Dictionary(Int32, Utf8)" if tag else TYPES[one["data_type"]]
        return out

    def parquet(self, sql: str, values: dict) -> bytes:
        with tempfile.TemporaryDirectory() as folder:
            file = Path(folder) / "rows.parquet"
            db = self.db.cursor()
            [[rows]] = db.execute(f"copy ({sql}) to '{file.as_posix()}' (format parquet)", values).fetchall()
            return file.read_bytes() if rows else b""

    def send(self, h: BaseHTTPRequestHandler, status: int, body: bytes, more: dict | None = None) -> None:
        h.send_response(status)
        for name, value in {"Content-Length": str(len(body)), **(more or {})}.items():
            h.send_header(name, value)
        h.end_headers()
        h.wfile.write(body)
