"""A stand-in for a ClickHouse server, for computers without one: it knows a few tables and answers what the app asks.

It checks the password and ignores conditions, as a server may that sends too many rows. The app has to check them again.
"""

from __future__ import annotations

import datetime as dt
import io
import json
import re
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import polars as pl

DAYS = [dt.date(2024, 1, 1) + dt.timedelta(days=i) for i in range(400)]
TABLES = {
    ("shop", "orders"): (
        "One row per order",
        {"id": "Int64", "day": "Date", "amount": "Float64", "state": "String", "email": "String"},
        pl.DataFrame(
            {
                "id": range(400),
                "day": DAYS,
                "amount": [i % 9 + 0.5 for i in range(400)],
                "state": [("open", "paid", "sent")[i % 3] for i in range(400)],
                "email": [f"p{i}@example.org" for i in range(400)],
            }
        ),
    ),
    ("shop", "customers"): (
        "Who buys",
        {"id": "Int64", "name": "String"},
        pl.DataFrame({"id": range(50), "name": [f"c{i}" for i in range(50)]}),
    ),
    ("shop", "events"): (
        "What happened, with the time of its last change",
        {"id": "Int64", "place": "String", "value": "Float64", "updated": "DateTime64(3, 'UTC')"},
        pl.DataFrame(
            {
                "id": range(100),
                "place": [("north", "south")[i % 2] for i in range(100)],
                "value": [i / 4 for i in range(100)],
                "updated": [dt.datetime(2025, 1, 1) + dt.timedelta(hours=i) for i in range(100)],
            },
            schema_overrides={"updated": pl.Datetime("ms", "UTC")},
        ),
    ),
    ("ops", "slow"): ("Never ends", {"a": "Int64"}, pl.DataFrame({"a": [1]})),
}


class StandIn:
    def __init__(self, password: str = "pw", grants: str = "GRANT SELECT ON *.* TO reader", context=None):
        self.password, self.grants, self.asked = password, grants, []
        self.readonly = "1"  # the account's own setting
        self.said: str | None = None  # an error that every query gets
        self.changed = lambda df: df  # what became of the rows since
        self.moved: str | None = None  # sends everybody to this address
        self.ended = threading.Event()
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_POST(self):
                outer.answer(self)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        if context:
            self.server.socket = context.wrap_socket(self.server.socket, server_side=True)
        self.port = self.server.server_port
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.ended.set()
        self.server.shutdown()
        self.server.server_close()

    def connection(self, **more) -> dict:
        return {
            "name": "shop", "kind": "clickhouse", "address": "127.0.0.1", "port": self.port, "database": None,
            "user": "reader", "encryption": "off", "keep": "ask", **more,
        }  # fmt: skip

    def answer(self, h: BaseHTTPRequestHandler) -> None:
        sql = h.rfile.read(int(h.headers["Content-Length"])).decode()
        given = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(h.path).query))
        if self.moved:
            h.send_response(302)
            h.send_header("Location", self.moved)
            h.send_header("Content-Length", "0")
            h.end_headers()
            return
        self.asked.append(sql)
        password = h.headers["X-ClickHouse-Key"].encode("latin-1").decode()
        if password != self.password:
            said = (
                f"Code: 516. DB::Exception: reader: Authentication failed: password {password} is incorrect"
            )
            return self.send(h, 403, said.encode())
        if self.said:
            return self.send(h, 500, self.said.encode())
        barred = {"1": ("readonly", "max_execution_time"), "2": ("readonly",)}.get(self.readonly, ())
        if any(name in given for name in barred):
            said = "Code: 164. DB::Exception: Cannot modify 'readonly' setting in readonly mode. (READONLY)"
            return self.send(h, 500, said.encode())
        if sql.startswith("kill"):
            self.ended.set()
        if "`slow`" in sql and "format Parquet" in sql:
            self.ended.wait(60)
            return self.send(h, 500, b"Code: 394. DB::Exception: Query was cancelled")
        if sql.endswith("format Parquet"):
            table = next(t for (s, n), t in TABLES.items() if f"`{s}`.`{n}`" in sql)
            wanted = re.findall(r"`([^`]+)`[^`]*? as `(c\d+)`", sql.split(" from ")[0])
            out = io.BytesIO()
            limit = re.search(r" limit (\d+)", sql)
            df = self.changed(table[2]).select(pl.col(c).alias(a) for c, a in wanted)
            df.head(int(limit[1]) if limit else df.height).write_parquet(out)
            return self.send(h, 200, out.getvalue())
        rows = self.rows(sql, given)
        if rows is None:
            return self.send(h, 500, b"Code: 48. DB::Exception: Not implemented")
        return self.send(h, 200, json.dumps({"data": rows}).encode())

    def rows(self, sql: str, given: dict) -> list | None:
        if "system.settings" in sql:
            return [[self.readonly]]
        if "toUnixTimestamp" in sql:
            return [[str(int(time.time()))]]
        if "version()" in sql:
            return [["26.1"]]
        if "timezone()" in sql:
            return [["UTC"]]
        if sql.startswith("show grants"):
            return [[line] for line in self.grants.splitlines()]
        table = TABLES.get((given.get("param_s"), given.get("param_t")))
        if "system.columns" in sql:
            return [[n, t, "", 0] for n, t in table[1].items()] if table else []
        if "total_rows, coalesce" in sql:
            return [[str(table[2].height), str(table[2].height * 40)]] if table else []
        if "engine, sorting_key" in sql:
            return [["MergeTree", "id"]]
        if "serverUUID" in sql:
            return [[f"server at {self.port}"]]
        if "as_select" in sql:
            return [[s, n, "MergeTree", ""] for s, n in TABLES]
        if "from system.tables" in sql:
            return [
                [s, n, about, str(df.height), str(df.height * 40), "MergeTree"]
                for (s, n), (about, _, df) in TABLES.items()
            ]
        return None

    def send(self, h: BaseHTTPRequestHandler, status: int, body: bytes) -> None:
        h.send_response(status)
        h.send_header("Content-Length", str(len(body)))
        h.end_headers()
        h.wfile.write(body)
