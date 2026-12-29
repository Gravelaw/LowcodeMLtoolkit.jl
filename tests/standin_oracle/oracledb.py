"""A stand-in for Oracle's driver and the server behind it, for computers without one. It takes the place of the real
driver in the helper process, because this folder comes first where that looks (PYTHONPATH). DuckDB holds the rows.

ITHAX_STANDIN_ORACLE names a folder with `about.json` (its password, port, service) and `rows.duckdb`, see `made`.
"""

from __future__ import annotations

import json
import os
import re
import time
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import duckdb
import polars as pl

VARIABLE, OWNER = "ITHAX_STANDIN_ORACLE", "ITHAX_TEST"
defaults = SimpleNamespace(fetch_lobs=True)

COLUMNS = {  # name: Oracle's type, digits, decimals, comment, type in DuckDB
    "id": ("NUMBER", 10, 0, None, "decimal(10, 0)"),
    "whole": ("NUMBER", 19, 0, None, "decimal(19, 0)"),
    "free": ("NUMBER", None, None, None, "decimal(38, 10)"),
    "sized": ("NUMBER", 8, 2, None, "decimal(8, 2)"),
    "double_": ("BINARY_DOUBLE", None, None, None, "double"),
    "stamp": ("DATE", None, None, None, "timestamp"),
    "moment": ("TIMESTAMP(6) WITH TIME ZONE", None, 6, None, "timestamptz"),
    "word": ("VARCHAR2", None, None, "What was said", "varchar"),
    "short": ("CHAR", None, None, None, "varchar"),
}
ROWS = """insert into "ITHAX_TEST"."ODD" values
(1, 9007199254740993, 12345678901234567.25, 2.50, 'nan', '2024-02-29 23:59:59', '2024-02-29 18:29:59+00', 'Å''s "x"', 'ab    '),
(2, -1, -0.0000001, -2.50, 1e300, '0044-03-15 (BC)', '1969-12-31 22:59:59+00', null, null),
(3, null, null, null, '-inf', null, null, null, null),
(4, 0, 0, 0, 0.1, '2000-01-01', '2000-01-01 00:00:00+00', 'zebra', 'zz    '),
(5, 9999999999999999999, -0.5, 999999.99, null, '9999-12-31', '9999-12-31 23:59:59+00', 'a\\b; drop table odd; --', null)"""
MACROS = [  # what Oracle calls differently
    r"""create macro number_text(n) as regexp_replace(if(n::varchar like '%.%', rtrim(rtrim(n::varchar, '0'), '.'), n::varchar),
    '^(-?)0\.', '\1.')""",
    "create macro time_text(t) as strftime(t, '%Y-%m-%d %H:%M:%S')",
    "create macro fine_time_text(t) as strftime(t, '%Y-%m-%d %H:%M:%S.%f')",
    "create macro sys_extract_utc(t) as t::timestamptz at time zone 'UTC'",
    "create macro to_date(t, form) as t::timestamp",
    "create macro to_binary_double(t) as t::double",
]
WORDS = [
    (r"""to_char\(("(?:[^"]|"")+"), 'TM9'\)""", r"number_text(\1)"),
    (r"to_char\((\S+), '[^']*:SS\.FF6'\)", r"fine_time_text(\1)"),
    (r"to_char\((\S+), '[^']*:SS'\)", r"time_text(\1)"),
    (r":(v\d+)\b", r"$\1"),
]


def made(folder: Path, password: str, port: int, service: str) -> None:
    about = {"password": password, "port": port, "service": service}
    (folder / "about.json").write_text(json.dumps(about), encoding="utf-8")
    with duckdb.connect(str(folder / "rows.duckdb")) as db:
        db.execute("set timezone = 'UTC'")
        columns = ", ".join(f'"{name}" {c[-1]}' for name, c in COLUMNS.items())
        for line in (
            f'create schema "{OWNER}"',
            *MACROS,
            f'create table "{OWNER}"."ODD" ({columns})',
            ROWS,
            f'create view "{OWNER}"."SLOW" as select max(sin(a.i * b.i * c.i))::decimal(10, 0) as "id" '
            "from range(1000000) a(i), range(1000000) b(i), range(1000000) c(i)",
        ):
            db.execute(line)


class DatabaseError(Exception):
    pass


def connect(*, user: str, password: str, host: str, port: int, service_name: str, **_: Any) -> Connection:
    folder = Path(os.environ[VARIABLE])
    about = json.loads((folder / "about.json").read_text(encoding="utf-8"))
    if port != about["port"]:
        raise DatabaseError("DPY-6005: cannot connect to database. [Errno 111] Connection refused")
    if service_name != about["service"]:
        raise DatabaseError(f'DPY-6001: Service "{service_name}" is not registered with the listener')
    if password != about["password"]:
        raise DatabaseError("ORA-01017: invalid credential or not authorized; logon denied")
    return Connection(folder)


class Connection:
    version, call_timeout = "23.0", 0

    def __init__(self, folder: Path):
        self.db = duckdb.connect(str(folder / "rows.duckdb"), read_only=True)
        self.db.execute("set timezone = 'UTC'")

    def cursor(self) -> Cursor:
        return Cursor(self)

    def cancel(self) -> None:
        self.db.interrupt()

    def rollback(self) -> None:
        pass

    def ask(self, sql: str, values: dict | None) -> duckdb.DuckDBPyConnection:
        for pattern, ours in WORDS:
            sql = re.sub(pattern, ours, sql)
        try:
            return self.db.execute(sql, values or None)
        except duckdb.InterruptException:
            raise DatabaseError("ORA-01013: user requested cancel of current operation") from None
        except duckdb.CatalogException as error:
            raise DatabaseError(f"ORA-00942: table or view does not exist: {error}") from None
        except duckdb.Error as error:
            raise DatabaseError(f"ORA-00900: {error}") from None

    def fetch_df_batches(self, sql: str, values: dict | None, size: int) -> Iterator[Any]:
        self.ask(f"create or replace temp table answer as {sql}", values)
        rows = pl.DataFrame(self.db.sql("select * from answer"))
        for start in range(0, max(rows.height, 1), size):
            yield rows.slice(start, size)


class Cursor:
    arraysize = 100

    def __init__(self, link: Connection):
        self.link = link

    def execute(self, sql: str, values: dict | None = None) -> list[tuple]:
        if sql.startswith(("alter session", "set transaction")):
            return []
        known = self.catalog(sql, values or {})
        return self.link.ask(sql, values).fetchall() if known is None else known

    def catalog(self, sql: str, given: dict) -> list[tuple] | None:
        """What the dictionary of Oracle says about the few things here. None when it is a question for the rows."""
        odd = given == {"s": OWNER, "t": "ODD"}
        for part, rows in (
            ("nls_database_parameters", [("AL32UTF8",)]),
            ("systimestamp", [(time.time(),)]),
            ("session_privs", [("CREATE SESSION",)]),
            ("all_tab_privs", []),
            ("dbtimezone", [("READER", "+00:00")]),
            (
                "all_mviews",
                [(OWNER, "ODD", "Difficult", 5, 500, "table"), (OWNER, "SLOW", None, None, None, "view")],
            ),
            ("all_constraints", [("id",)] if odd else []),
            ("sys_context", [("STANDIN", "PDB", "here")]),
            ("all_objects", [("TABLE",)] if odd else [("VIEW",)]),
            ("all_dependencies", []),
            ("select num_rows", [(5, 500)] if odd else []),
        ):
            if part in sql:
                return rows
        if "all_tab_cols" in sql:
            shown = COLUMNS if odd else {"id": COLUMNS["id"]} if given["t"] == "SLOW" else {}
            return [(name, *c[:4]) for name, c in shown.items()]
        return None
