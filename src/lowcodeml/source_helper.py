"""The process that talks to one database. A crash or a server that hangs then cannot take the app with it.

It reads requests as JSON lines from its input and answers in the same way. The first line holds the connection and its
password, which so stand in no command line and no environment. It only reads: every connection is opened read-only and
gets only queries that the app wrote itself (`sources.py`).

The app side is `remote.py`.
"""

from __future__ import annotations

import contextlib
import http.client
import json
import os
import re
import shutil
import signal
import socket
import ssl
import tempfile
import threading
import time
import urllib.parse
import uuid
from importlib.metadata import PackageNotFoundError, distribution
from pathlib import Path
from typing import Any

import duckdb
import psutil

from . import new_rows
from .passwords import scrub
from .portable import PipelineError
from .sources import EXACT, Rule, checked, clickhouse_rule, local_conditions, postgres_rule, query

MEMORY = 1 << 30  # bytes for this whole process, because DuckDB doesn't count what drivers use
CONNECT = 8  # seconds until a server that doesn't answer counts as not there
LARGE_FILE = 2_000_000_000  # bytes that arrive before the copy stops to ask
FULL = 50_000_000  # bytes of free space below which this disk counts as full
MOST_TABLES = 20_000
MOST_BEHIND = 500  # tables behind a view, above which it counts as not known
NOT_ALLOWED = "this account may not read it"


class Problem(Exception):
    """What went wrong, by a code that `connections.words` turns into a sentence. The text comes from the server."""

    def __init__(self, code: str, text: str = ""):
        super().__init__(text)
        self.code = code


def engine(folder: Path | None = None) -> duckdb.DuckDBPyConnection:
    """A DuckDB of our own, which downloads nothing and keeps nothing."""
    config: dict[str, Any] = {
        "autoinstall_known_extensions": "false",
        "autoload_known_extensions": "false",
        "allow_persistent_secrets": "false",
        "memory_limit": "600MB",
        "threads": min(4, os.cpu_count() or 1),
    }
    if folder:
        config["temp_directory"] = str(folder)
    connection = duckdb.connect(config=config)
    connection.execute("set timezone='UTC'")
    return connection


def text(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


# ---- PostgreSQL


class Postgres:
    kind = "postgresql"

    def __init__(self, connection: dict, password: str, trusted: str):
        self.connection, self.password = connection, password
        self.name = f"ithax-ml-{uuid.uuid4().hex[:12]}"  # how the server knows our queries, to stop only them
        self.options = [
            f"connect_timeout={CONNECT}",
            f"application_name={self.name}",
            *self._encryption(trusted),
        ]
        self.at = self._address()
        self.db = self._open(self.name)
        self.version, self.number = self.ask(
            "select current_setting('server_version') as v, current_setting('server_version_num')::int as n"
        )[0]
        # The server then notices within a moment that this process is gone, and ends what it was doing. Servers on
        # Windows can't, and end it at the time limit.
        self.watch: list[str] = []
        if self.number >= 140000:
            with contextlib.suppress(Problem):
                watch = "set client_connection_check_interval = 500"
                self.ask("select 1", before=[watch])
                self.watch = [watch]

    def _encryption(self, trusted: str) -> list[str]:
        how = self.connection.get("encryption", "checked")
        if how == "off":
            return ["sslmode=disable"]
        if how == "unchecked":
            return ["sslmode=require"]
        return ["sslmode=verify-full", f"sslrootcert='{_quote(trusted)}'"]

    def _address(self) -> dict[str, str]:
        address, called = self.connection["address"], self.connection.get("certificate_name")
        if not called or self.connection.get("encryption", "checked") != "checked":
            return {"host": address}
        try:  # a tunnel: the certificate names another computer than the one that is called
            found = socket.getaddrinfo(address, self.connection["port"], type=socket.SOCK_STREAM)[0][4][0]
        except OSError as error:
            raise Problem("unknown_host") from error
        self.options.append(f"hostaddr={found}")
        return {"host": called}

    def _open(self, name: str) -> duckdb.DuckDBPyConnection:
        try:
            place = distribution("duckdb-core-ext-postgres").locate_file(".duckdb_extensions")
        except PackageNotFoundError as error:
            raise Problem("missing_extra", "postgres") from error
        db = engine()
        db.execute(f"set extension_directory={text(str(place))}")
        try:
            db.execute("load postgres")
        except duckdb.Error as error:
            raise Problem("extra_version", str(error)) from error
        db.execute("set pg_pool_max_connections=1")
        db.execute("set pg_numeric_nan_as_null=false")
        c = self.connection
        parts = {
            **self.at,
            "user": c.get("user") or "",
            "password": self.password,
            "database": c.get("database") or "",
        }
        said = ", ".join(f"{k} {text(v)}" for k, v in parts.items() if v)
        # A secret in memory: a password in the text of `attach` would stand in error messages.
        db.execute(f"create temporary secret here (type postgres, port {int(c['port'])}, {said})")
        try:
            options = " ".join(self.options).replace(self.name, name)
            db.execute(f"attach {text(options)} as pg (type postgres, secret here, read_only)")
            db.execute("select * from postgres_query('pg', 'select 1')").fetchall()
        except duckdb.Error as error:
            raise _postgres_problem(error, connecting=True) from None
        return db

    def ask(
        self, sql: str, seconds: float = 20, before: list[str] = (), mode: str = "AUTO", db=None
    ) -> list[tuple]:
        try:
            return (
                (db or self.db).execute(f"select * from {self._call(sql, seconds, before, mode)}").fetchall()
            )
        except duckdb.Error as error:
            raise _postgres_problem(error) from None

    def _call(self, sql: str, seconds: float, before: list[str] = (), mode: str = "AUTO") -> str:
        first = [f"set statement_timeout = {int(seconds * 1000)}", *before, *getattr(self, "watch", [])]
        settings = ", ".join(text(s) for s in first)
        return (
            f"postgres_query('pg', {text(sql)}, preliminary_queries := [{settings}], query_mode := '{mode}')"
        )

    def stop(self) -> None:
        """End the work on the server through another connection. Stopping in DuckDB does not reach the server."""
        with contextlib.suppress(Exception):
            other = self._open(f"{self.name}-stop")
            sql = (
                "select count(pg_cancel_backend(pid)) from pg_stat_activity where application_name = "
                f"'{self.name}' and state = 'active' and query_start <= now()"
            )
            self.ask(sql, 5, db=other)
            other.close()
        self.db.interrupt()

    # ---- looking round

    def clock(self) -> float:
        return float(self.ask("select extract(epoch from clock_timestamp())::float8 as now")[0][0])

    def about(self) -> dict:
        roles = "'pg_write_all_data', 'pg_execute_server_program', 'pg_write_server_files'"
        # A role that is not inherited counts, too: one statement (`set role`) is enough to use its rights.
        mine = "(select oid, rolsuper, rolcreaterole from pg_roles where pg_has_role(current_user, oid, 'member')) m"
        found = self.ask(
            f"""select (select bool_or(rolsuper) from {mine}), (select bool_or(rolcreaterole) from {mine}),
            current_setting('TimeZone') as zone,
            (select string_agg(r.rolname, ', ') from pg_roles r where r.rolname in ({roles})
              and pg_has_role(current_user, r.oid, 'member')) as member,
            exists(select from pg_extension where extname = 'timescaledb') as timescale,
            (select pg_has_role(current_user, datdba, 'member') from pg_database where datname = current_database()) as owner"""
        )
        superuser, makes_roles, zone, member, timescale, owner = found[0]
        create = self.ask(
            f"""select nspname from pg_namespace n where nspname !~ '^pg_' and nspname <> 'information_schema'
            and exists(select from {mine} where has_schema_privilege(m.oid, n.oid, 'create')) order by 1 limit 20"""
        )
        # Only what a grant names. The rights of an administrator count for every table and say nothing new.
        admin = bool(superuser or makes_roles or (member and "server" in member))
        changes = []
        if not admin:
            changes = self.ask(
                f"""select n.nspname || '.' || c.relname as called from pg_class c join pg_namespace n on n.oid = c.relnamespace
                where {_PG_OURS} and c.relkind in ('r', 'p', 'v', 'm', 'f')
                and exists(select from {mine} where has_schema_privilege(m.oid, n.oid, 'usage'))
                and (pg_has_role(current_user, c.relowner, 'member') or exists(select from {mine}
                where has_table_privilege(m.oid, c.oid, 'insert, update, delete, truncate')
                or has_any_column_privilege(m.oid, c.oid, 'insert, update'))) order by 1"""
            )
        return {
            "version": f"PostgreSQL {self.version.split()[0]}" + (" with TimescaleDB" if timescale else ""),
            "admin": admin,
            "changes": [r[0] for r in changes],
            "creates_in": [] if admin else [r[0] for r in create],
            "owner": bool(owner),
            "zone": zone,
        }

    def tables(self) -> list[dict]:
        # A table in parts has no rows of its own, so the parts are added up. The parts of TimescaleDB lie in a schema
        # of its own, and are parts in the same sense.
        found = self.ask(
            f"""with recursive tree(top, part) as (
              select inhparent, inhrelid from pg_inherits
              union all select t.top, i.inhrelid from tree t join pg_inherits i on i.inhparent = t.part),
            sums as (select top, sum(greatest(c.reltuples, 0)) as n, bool_or(c.reltuples >= 0) as known,
              sum(pg_relation_size(c.oid)) as size from tree join pg_class c on c.oid = part group by top)
            select n.nspname, c.relname, c.relkind::text, obj_description(c.oid, 'pg_class') as about,
              case when c.reltuples < 0 and not coalesce(s.known, false) then null
                when c.relkind = 'p' and s.known then s.n::float8  -- analyzed itself, it counts its parts as well
                else greatest(c.reltuples, 0)::float8 + coalesce(s.n, 0)::float8 end as n,
              case when c.relkind in ('r', 'p', 'm') then (pg_relation_size(c.oid) + coalesce(s.size, 0))::bigint end as size
            from pg_class c join pg_namespace n on n.oid = c.relnamespace left join sums s on s.top = c.oid
            where {_PG_OURS} and c.relkind in ('r', 'p', 'v', 'm', 'f') and not c.relispartition
              and has_schema_privilege(n.oid, 'usage')
              and (has_table_privilege(c.oid, 'select') or has_any_column_privilege(c.oid, 'select'))
            order by 1, 2 limit {MOST_TABLES}"""
        )
        hyper = {}
        if self.ask("select exists(select from pg_extension where extname = 'timescaledb')")[0][0]:
            with contextlib.suppress(Problem):  # compressed parts report no rows of their own
                rows = self.ask(
                    """select hypertable_schema, hypertable_name, approximate_row_count(format('%I.%I',
                    hypertable_schema, hypertable_name)::regclass)::bigint as n
                    from timescaledb_information.hypertables limit 500"""
                )
                hyper = {(s, t): n for s, t, n in rows}
        kinds = {"v": "view", "m": "view", "f": "foreign table"}
        out = []
        for schema, name, kind, about, rows, size in found:
            rows = hyper.get((schema, name), rows)
            rows = None if kind == "v" or rows is None else int(rows)
            out.append(_table(schema, name, about, rows, size, kinds.get(kind, "table")))
        return out

    def columns(self, table: dict) -> tuple[list[Rule], dict]:
        place = f"{_pg_text(table['schema'])}, {_pg_text(table['name'])}"
        found = self.ask(
            f"""with recursive t as (select c.oid from pg_class c join pg_namespace n on n.oid = c.relnamespace
              where (n.nspname, c.relname) = ({place})),
            base(num, type, typmod) as (
              select a.attnum, a.atttypid, a.atttypmod from pg_attribute a, t where a.attrelid = t.oid
              union all select b.num, y.typbasetype, case when b.typmod >= 0 then b.typmod else y.typtypmod end
                from base b join pg_type y on y.oid = b.type where y.typtype = 'd')
            select a.attname, y.typname, format_type(a.atttypid, a.atttypmod) as shown, b.typmod,
              y.typtype::text as kind, y.typcategory::text as category, col_description(a.attrelid, a.attnum) as about,
              has_column_privilege(a.attrelid, a.attnum, 'select') as allowed,
              coalesce((select array_position(i.indkey::int2[], a.attnum) from pg_index i
                where i.indrelid = a.attrelid and i.indisprimary), -1) as place
            from pg_attribute a join t on a.attrelid = t.oid join base b on b.num = a.attnum
              join pg_type y on y.oid = b.type and y.typtype <> 'd'
            where a.attnum > 0 and not a.attisdropped order by a.attnum"""
        )
        if not found:
            raise Problem("no_table")
        rules, key = [], []
        for name, base, shown, modifier, kind, category, about, allowed, place_ in found:
            rule = postgres_rule(name, base, shown, modifier, kind, category, about or "")
            if not allowed:
                rule.target, rule.sent, rule.note = "", False, NOT_ALLOWED
            rules.append(rule)
            if place_ >= 0:
                key.append((place_, name))
        return rules, {"key": [n for _, n in sorted(key)]}

    def whose(self) -> str:
        """The same for every way to reach this database: another user, another address, a tunnel."""
        return self.ask(
            """select system_identifier::text || '/' || (select oid::text from pg_database
            where datname = current_database()) as id from pg_control_system()"""
        )[0][0]

    def behind(self, table: dict) -> list[list[str]] | None:
        """The tables whose rows this one shows: those of a view, through other views, and the parts of a table. For a
        partition also the whole table, which stands for all of them. None when that can't be told: the view uses a
        function that somebody wrote, or the rows lie on another server."""
        place = f"{_pg_text(table['schema'])}, {_pg_text(table['name'])}"
        found = self.ask(
            f"""with recursive t(oid) as (select c.oid from pg_class c join pg_namespace n on n.oid = c.relnamespace
              where (n.nspname, c.relname) = ({place})
              union select x.oid from t cross join lateral (select d.refobjid as oid from pg_rewrite r join pg_depend d
                on d.classid = 'pg_rewrite'::regclass and d.objid = r.oid and d.refclassid = 'pg_class'::regclass
                where r.ev_class = t.oid
                union all select inhrelid from pg_inherits i join pg_class c on c.oid = i.inhrelid
                where i.inhparent = t.oid and (not c.relispartition or c.relkind in ('f', 'p'))
                union all select inhparent from pg_inherits i join pg_class c on c.oid = i.inhrelid
                where i.inhrelid = t.oid and c.relispartition) x)
            select n.nspname, c.relname, c.relkind::text, c.relispartition, exists(select from pg_rewrite r join pg_depend d
              on d.classid = 'pg_rewrite'::regclass and d.objid = r.oid and d.refclassid = 'pg_proc'::regclass
              where r.ev_class = c.oid) as calls
            from t join pg_class c on c.oid = t.oid join pg_namespace n on n.oid = c.relnamespace
            where n.nspname !~ '^_timescaledb_internal' limit {MOST_BEHIND + 1}"""
        )
        self.parts = any(part for _, _, _, part, _ in found)
        if len(found) > MOST_BEHIND or any(kind == "f" or calls for _, _, kind, _, calls in found):
            return None
        return [[schema, name] for schema, name, *_ in found]

    def hold(self) -> None:
        """From now on every query of this connection sees the rows of one moment."""
        self.db.execute("begin")  # repeatable read, and read only, on the server too

    def estimate(self, sql: str, values: dict, table: dict) -> tuple[int | None, int | None]:
        plan = json.loads(self.ask(f"explain (format json) {sql}", 60, mode="PLAIN_QUERY_TEXT")[0][0])[0][
            "Plan"
        ]
        return int(plan["Plan Rows"]), int(plan["Plan Rows"] * plan["Plan Width"])

    def fetch(self, sql: str, values: dict, to: Path, seconds: float, progress) -> None:
        with _watched(to, progress):
            try:
                self.db.execute(
                    f"copy (select * from {self._call(sql, seconds)}) to {text(str(to))} (format parquet, compression zstd)"
                )
            except duckdb.Error as error:
                raise _postgres_problem(error) from None


_PG_OURS = "n.nspname !~ '^(pg_|_timescaledb_|timescaledb_)' and n.nspname <> 'information_schema'"


def _pg_text(value: str) -> str:
    return f"convert_from(decode('{value.encode().hex()}', 'hex'), 'UTF8')"


def _quote(path: str) -> str:
    return path.replace("\\", "\\\\").replace("'", "\\'")


_POSTGRES_WORDS = [  # the first that fits; the servers of other languages end at the last line
    (r"password authentication failed|no password supplied|SASL|SCRAM", "password"),
    (r"certificate verify failed|certificate has expired|self.signed|root certificate file", "certificate"),
    (r"server certificate for .* does not match|does not match host name", "certificate_name"),
    (r"does not support SSL|SSL was required", "no_encryption"),
    (r"no pg_hba\.conf entry", "not_let_in"),
    (r"could not translate host name|Name or service not known|nodename nor servname|No such host", "unknown_host"),
    (r"Connection refused|0x0000274D", "refused"),
    (r"timeout expired|timed out|No route to host|Network is unreachable|0x0000274C", "no_answer"),
    (r"too many (clients|connections)|remaining connection slots", "too_many"),
    (r'database ".*" does not exist', "no_database"),
    (r'role ".*" (does not exist|is not permitted)', "password"),
    (r"statement timeout", "slow"),
    (r"due to user request|INTERRUPT|Interrupted", "stopped"),
    (r"conflict with recovery", "replica"),
    (r"permission denied", "rights"),
    (r"(relation|schema) .* does not exist", "no_table"),
    (r"column .* does not exist", "no_column"),
    (r"Unsupported NUMERIC value: NaN", "nan"),
    (r"terminating connection|server closed the connection|connection.*(lost|reset|closed)|no connection to the server|"
     r"SSL (SYSCALL|connection)|EOF detected", "lost"),
    (r"ERROR:.*(No space left|not enough space)", "disk_there"),
    (r"No space left|not enough space", "disk"),
    (r"ERROR:.*out of memory", "memory_there"),
    (r"Out of Memory|out of memory", "memory"),
]  # fmt: skip


def _postgres_problem(error: Exception, connecting: bool = False) -> Problem:
    said = str(error)
    # Without the part that DuckDB adds: how it was called, and the query.
    said = re.sub(r'Unable to connect to Postgres at ".*?": ', "", said, flags=re.DOTALL).split("\n\nLINE ")[
        0
    ]
    code = next((c for pattern, c in _POSTGRES_WORDS if re.search(pattern, said, re.I)), "server")
    if code == "no_table" and connecting:
        code = "server"
    return Problem(code, said.strip())


# ---- ClickHouse


class ClickHouse:
    kind = "clickhouse"

    def __init__(self, connection: dict, password: str, trusted: str):
        self.connection, self.password, self.trusted = connection, password, trusted
        self.id = ""
        self.settings = True
        self.running: http.client.HTTPConnection | None = None
        self.stopped = False
        # The account's own setting, asked by the one request that does not bring a setting of ours.
        own = self.ask("select value from system.settings where name = 'readonly'", bare=True)
        self.readonly = own[0][0] if own else "0"
        self.settings = self.readonly != "1"  # such an account may set nothing, not even a time limit
        self.version = self.ask("select version()")[0][0]

    def _connect(self, seconds: float) -> http.client.HTTPConnection:
        c = self.connection
        host, port, how = c["address"], int(c["port"]), c.get("encryption", "checked")
        proxy = urllib.parse.urlsplit(c["proxy"]) if c.get("proxy") else None
        at = (proxy.hostname, proxy.port or 8080) if proxy else (host, port)
        if how == "off":
            made = http.client.HTTPConnection(*at, timeout=CONNECT)
        else:
            context = (
                ssl.create_default_context(cafile=self.trusted)
                if how == "checked"
                else ssl._create_unverified_context()
            )
            made = _Https(*at, timeout=CONNECT, context=context)
            made.called = c.get("certificate_name") or host
        if proxy:
            made.set_tunnel(host, port)
        try:
            made.connect()
        except Exception as error:
            raise _web_problem(error) from None
        made.sock.settimeout(seconds + 5)
        return made

    def _send(
        self,
        sql: str,
        seconds: float,
        values: dict | None = None,
        bare: bool = False,
        kills: bool = False,
        **more: Any,
    ):
        """One request. Redirects are not followed: a password goes only to the address it was typed for. One that `kills`
        is not itself what a stop is about."""
        asked = {"query_id": f"ithax-ml-{uuid.uuid4().hex}", **(values or {})}
        if c := self.connection.get("database"):
            asked["database"] = c
        if self.settings and not bare:
            asked |= {
                "max_execution_time": int(seconds),
                "cancel_http_readonly_queries_on_client_close": 1,
                **more,
            }
            if self.readonly != "2":  # with 2 it only reads as well, and may not say so again
                asked["readonly"] = 1
        made = self._connect(seconds)
        if not kills:
            self.id, self.running = asked["query_id"], made
            if self.stopped:  # it came a moment before, when there was nothing to stop
                made.close()
                raise Problem("stopped")
        try:
            made.request(
                "POST",
                "/?" + urllib.parse.urlencode(asked),
                body=sql.encode(),
                headers={
                    "X-ClickHouse-User": _header(self.connection.get("user") or "default"),
                    "X-ClickHouse-Key": _header(self.password),
                    "Content-Type": "text/plain; charset=utf-8",
                },
            )
            answer = made.getresponse()
            if answer.status != 200:
                said = answer.read(20_000).decode("utf-8", "replace")
                raise _clickhouse_problem(said, answer.status)
            return made, answer
        except Problem:
            made.close()
            raise
        except Exception as error:
            made.close()
            raise self._broken(error) from None

    def _broken(self, error: Exception) -> Problem:
        return Problem("stopped") if self.stopped else _web_problem(error, sent=True)

    def ask(
        self, sql: str, seconds: float = 20, values: dict | None = None, bare: bool = False
    ) -> list[list]:
        made, answer = self._send(f"{sql} format JSONCompact", seconds, values, bare)
        try:
            return json.loads(answer.read())["data"]
        except (OSError, http.client.HTTPException, ValueError) as error:
            raise self._broken(error) from None
        finally:
            made.close()
            self.running = None

    def stop(self) -> None:
        self.stopped = True  # first, so that no request begins after this look at what runs
        mine, running = self.id, self.running
        with contextlib.suppress(Exception):
            made, answer = self._send(
                f"kill query where query_id = '{mine}' async", 5, bare=not self.settings, kills=True
            )
            answer.read()
            made.close()
        if running and running.sock:
            with contextlib.suppress(OSError):
                running.sock.shutdown(socket.SHUT_RDWR)

    # ---- looking round

    def clock(self) -> float:
        return float(self.ask("select toUnixTimestamp(now())")[0][0])

    def about(self) -> dict:
        try:
            lines = [r[0] for r in self.ask("show grants final")]
        except Problem:
            lines = [r[0] for r in self.ask("show grants")]
        changes, admin = [], False
        for line in lines if self.readonly == "0" else []:
            found = re.match(r"GRANT (.+?) ON (.+?) TO ", line)
            if not found:
                continue
            rights = [r.strip() for r in re.split(r",(?![^(]*\))", found[1])]
            more = [r for r in rights if not _CH_READS.match(r)]
            where = found[2].replace("`", "")
            admin |= any(
                re.match(r"ALL\b|ACCESS MANAGEMENT|CREATE USER|ALTER USER|ROLE ADMIN|SYSTEM\b", r)
                for r in more
            )
            if more:
                changes.append(where)
        return {
            "version": f"ClickHouse {self.version}",
            "admin": admin,
            "changes": [] if admin else sorted(set(changes)),
            "creates_in": [],
            "owner": False,
            "zone": self.ask("select timezone()")[0][0],
        }

    def tables(self) -> list[dict]:
        found = self.ask(
            f"""select database, name, comment, total_rows, total_bytes, engine from system.tables
            where not is_temporary and lower(database) not in ('system', 'information_schema')
            and name not like '.inner%' order by database, name limit {MOST_TABLES}"""
        )
        number = lambda v: None if v is None else int(v)  # noqa: E731
        return [
            _table(s, n, about, number(rows), number(size), "view" if engine.endswith("View") else "table")
            for s, n, about, rows, size, engine in found
        ]

    def columns(self, table: dict) -> tuple[list[Rule], dict]:
        values = {"param_s": _param(table["schema"]), "param_t": _param(table["name"])}
        found = self.ask(
            """select name, type, comment, is_in_sorting_key from system.columns
            where database = {s:String} and table = {t:String} order by position""",
            values=values,
        )
        if not found:
            raise Problem("no_table")
        about = self.ask(
            "select engine, sorting_key from system.tables where database = {s:String} and name = {t:String}",
            values=values,
        )
        engine, sorting = about[0] if about else ("", "")
        rules = [clickhouse_rule(name, kind, note) for name, kind, note, _ in found]
        # These keep old versions of a row until they are merged; the sorting key then is what names a row.
        versions = bool(re.search(r"(Replacing|Collapsing|Summing|Coalescing)", engine))
        key = [c.strip().strip("`") for c in sorting.split(",")] if versions and sorting else []
        return rules, {
            "key": key if all(any(r.name == k for r in rules) for k in key) else [],
            "versions": versions,
        }

    def whose(self) -> str:
        return self.ask("select toString(serverUUID())")[0][0]

    def behind(self, table: dict) -> list[list[str]] | None:
        """The tables whose rows this one shows, through other views. None when that can't be told, such as for a view
        over a file or another server."""
        found = {
            (s, n): (engine, text)
            for s, n, engine, text in self.ask("select database, name, engine, as_select from system.tables")
        }
        out, waiting = [], [(table["schema"], table["name"])]
        while waiting:
            one = waiting.pop()
            if one in out:
                continue
            out.append(one)
            engine, sql = found.get(one, ("", ""))
            if engine.endswith("MergeTree") or engine in ("Memory", "Log", "TinyLog", "StripeLog"):
                continue
            if not sql or len(out) > MOST_BEHIND:
                return None
            # The server writes every table of a view with its database in front.
            sql = re.sub(r"'(?:[^'\\]|\\.)*'", "''", sql)
            names = [tuple(p.strip("`") for p in pair) for pair in _CH_NAMES.findall(sql)]
            waiting += [n for n in names if n in found]
            after = [tuple(p.strip("`") for p in pair) for pair in _CH_AFTER.findall(sql)]
            if len(after) < len(re.findall(r"\b(?:FROM|JOIN)\b(?!\s*\(\s*(?:SELECT|WITH)\b)", sql)) or any(
                n not in found for n in after
            ):
                return None
        return [list(one) for one in out]

    def estimate(self, sql: str, values: dict, table: dict) -> tuple[int | None, int | None]:
        at = {"param_s": _param(table["schema"]), "param_t": _param(table["name"])}
        whole = self.ask(
            "select total_rows, coalesce(total_bytes_uncompressed, total_bytes) from system.tables where database = "
            "{s:String} and name = {t:String}",
            values=at,
        )
        total, size = (int(v) if v is not None else None for v in (whole[0] if whole else (None, None)))
        rows = total
        with contextlib.suppress(Problem):  # not for every kind of table
            found = self.ask(f"explain estimate {sql}", 60, values)
            if found or total is not None:
                rows = sum(int(r[3]) for r in found)
        if rows is None:
            return None, None
        return rows, int(size * rows / total) if size and total else None

    def fetch(self, sql: str, values: dict, to: Path, seconds: float, progress) -> None:
        more = {
            "output_format_parquet_string_as_string": 1,
            "output_format_parquet_compression_method": "zstd",
        }
        made, answer = self._send(f"{sql} format Parquet", seconds, values, **more)
        arrived, last = 0, time.monotonic()
        try:
            with open(to, "wb") as handle:
                while piece := answer.read(1 << 20):
                    handle.write(piece)
                    arrived += len(piece)
                    if time.monotonic() - last > 0.3:
                        last = time.monotonic()
                        progress(arrived)
            progress(arrived)
        except (OSError, http.client.HTTPException) as error:
            if isinstance(error, OSError) and error.errno == 28:
                raise Problem("disk") from None
            raise self._broken(error) from None
        finally:
            made.close()
            self.running = None
        with open(
            to, "rb"
        ) as handle:  # the server writes the end last; a fault on the way comes as text instead
            handle.seek(max(0, arrived - 4000))
            end = handle.read()
        if end[-4:] != b"PAR1":
            if self.stopped:
                raise Problem("stopped")
            found = re.search(rb"Code: \d+\..*", end, re.DOTALL)
            raise _clickhouse_problem(found[0].decode("utf-8", "replace"), 500) if found else Problem("lost")


_CH_NAME = r"(`(?:[^`\\]|\\.)+`|\w+)\.(`(?:[^`\\]|\\.)+`|\w+)"
_CH_NAMES = re.compile(_CH_NAME)
_CH_AFTER = re.compile(rf"\b(?:FROM|JOIN)\s+{_CH_NAME}")
_CH_READS = re.compile(
    r"(SELECT|SHOW|CHECK|dictGet|displaySecrets|INTROSPECTION|addressTo|demangle|CLUSTER|KILL QUERY)\b"
)


class _Https(http.client.HTTPSConnection):
    """Checks the name `called` on the certificate, which is another one than the address behind a tunnel."""

    called = ""

    def connect(self) -> None:
        http.client.HTTPConnection.connect(self)
        self.sock = self._context.wrap_socket(self.sock, server_hostname=self.called)


def _header(value: str) -> str:
    """Text in a header: the server reads bytes as UTF-8, and Python writes them as Latin-1."""
    if "\n" in value or "\r" in value:
        raise Problem("password")
    return value.encode().decode("latin-1")


def _param(value: str) -> str:
    return value.replace("\\", "\\\\").replace("\t", "\\t").replace("\n", "\\n").replace("\r", "\\r")


_CLICKHOUSE_CODES = {
    516: "password", 192: "password", 193: "password", 194: "password", 497: "rights", 60: "no_table", 81: "no_database",
    47: "no_column", 159: "slow", 160: "slow", 241: "memory_there", 394: "stopped", 202: "too_many",
}  # fmt: skip


def _clickhouse_problem(said: str, status: int) -> Problem:
    said = re.sub(r"\s*\(version .*", "", said.strip(), flags=re.DOTALL)
    if found := re.match(r"Code: (\d+)\.", said):
        return Problem(_CLICKHOUSE_CODES.get(int(found[1]), "server"), said)
    if 300 <= status < 400:
        return Problem("redirect")
    if status in (401, 403):
        return Problem("password")
    return Problem("not_this_kind", f"HTTP {status}")


def _web_problem(error: Exception, sent: bool = False) -> Problem:
    if isinstance(error, ssl.SSLCertVerificationError):
        return Problem(
            "certificate_name" if error.verify_code in (62, 64) else "certificate", error.verify_message
        )
    if isinstance(error, ssl.SSLError):
        return Problem("lost" if sent else "no_encryption", str(error.reason or ""))
    if isinstance(error, socket.gaierror):
        return Problem("unknown_host")
    if isinstance(error, ConnectionRefusedError):
        return Problem("refused")
    if isinstance(error, TimeoutError) or "timed out" in str(error):
        return Problem("slow" if sent else "no_answer")
    if isinstance(error, http.client.BadStatusLine) and not isinstance(error, http.client.RemoteDisconnected):
        return Problem("not_this_kind")
    if isinstance(error, OSError) and error.errno in (101, 113, 10051, 10065):
        return Problem("no_answer")
    if isinstance(error, OSError) and "Tunnel connection failed" in str(error):
        return Problem("proxy")
    return Problem("lost", type(error).__name__)


# ---- what both do


def _table(schema: str, name: str, about: str | None, rows: int | None, size: int | None, kind: str) -> dict:
    return {
        "schema": schema,
        "name": name,
        "about": (about or "")[:500],
        "rows": rows,
        "bytes": size,
        "kind": kind,
    }


@contextlib.contextmanager
def _watched(path: Path, progress):
    """Tell how much of a file has arrived while DuckDB writes it."""
    done = threading.Event()

    def look() -> None:
        while not done.wait(0.3):
            with contextlib.suppress(OSError):
                progress(path.stat().st_size)

    thread = threading.Thread(target=look, daemon=True)
    thread.start()
    try:
        yield
    finally:
        done.set()
        thread.join()


def called(columns: list[str]) -> dict[str, str]:
    """What each column is called here. A server may tell `id` from `ID`; a query here can't, so the second gets a number."""
    used, out = {c.lower() for c in columns}, {}
    seen: set[str] = set()
    for column in columns:
        name, number = column, 2
        if column.lower() in seen:
            while (name := f"{column}_{number}").lower() in used:
                number += 1
        seen.add(name.lower())
        used.add(name.lower())
        out[column] = name
    return out


def finish(
    raw: Path,
    to: Path,
    columns: list[str],
    rules: dict[str, Rule],
    where: list[dict],
    key: list[str],
    named: dict[str, str],
    sort: bool = True,
) -> dict:
    """The rows that arrived, as they go into the project: true types, all conditions checked, always in one order, and
    each column under the name that `named` gives it.

    A server may send the same rows in another order each time. So they are sorted by the key, or by every column.
    Without `sort` they stay as they came, for rows that only a query reads."""
    source, notes = f"read_parquet({text(str(raw))}, binary_as_string = true)", []
    names = [*columns, *(c for c in dict.fromkeys(one["column"] for one in where) if c not in columns)]
    at = {c: f'"c{i}"' for i, c in enumerate(names)}
    with tempfile.TemporaryDirectory(dir=to.parent, prefix="sort-", ignore_cleanup_errors=True) as work:
        db = engine(Path(work))
        db.execute("set preserve_insertion_order=false")
        # ClickHouse leaves "not a number" out of the smallest and largest value that it notes in the file. DuckDB
        # would trust that note, and keep such rows for any condition that fits all others.
        db.execute("set disabled_optimizers='statistics_propagation,filter_pushdown'")
        STOPPING.append(db)
        try:
            exprs, looks = {}, []
            for column in names:
                rule, c = rules[column], at[column]
                if rule.target == EXACT:
                    looks += [
                        f"max(length(regexp_extract({c}, '^-?0*(\\d*)', 1)))",
                        f"max(length(rtrim(regexp_extract({c}, '\\.(\\d*)$', 1), '0')))",
                        f"count(*) filter ({c} is not null and not regexp_full_match({c}, '-?\\d+(\\.\\d+)?'))",
                    ]
                elif rule.target in ("date", "datetime", "moment"):
                    kind = (
                        "date"
                        if rule.target == "date"
                        else "timestamptz"
                        if rule.target == "moment"
                        else "timestamp"
                    )
                    looks += [f"count(*) filter (isinf({c}::{kind}))", "0", "0"]
                elif rule.target == "text":
                    looks += [f"count(*) filter (contains({c}, chr(65533)))", "0", "0"]
                else:
                    looks += ["0", "0", "0"]
            seen = db.execute(f"select count(*), {', '.join(looks)} from {source}").fetchall()[0]
            arrived = seen[0]
            for i, column in enumerate(names):
                rule, c = rules[column], at[column]
                one, two, three = (n or 0 for n in seen[1 + 3 * i : 4 + 3 * i])
                exprs[column] = c
                if rule.target == EXACT:
                    if one + two > 38 or (two == 0 and one > 18):
                        exprs[column] = f"nullif(nullif(nullif({c}, 'NaN'), 'Infinity'), '-Infinity')"
                        what = "whole numbers too large" if two == 0 else "numbers with too many digits"
                        notes.append(f"'{column}' has {what} to calculate with exactly. It came as text.")
                        notes[-1] += (
                            " So its order and its largest value go by the characters. Write "
                            f"{q(named[column])}::DOUBLE for a number without the last digits."
                            if column in named
                            else ""
                        )
                    else:
                        whole = two == 0
                        exprs[column] = (
                            f"try_cast({c} as {'bigint' if whole else f'decimal({max(1, one + two)}, {two})'})"
                        )
                    if three:
                        notes.append(
                            f"'{column}': {_many(three, 'value')} not a number (NaN or infinite), and now blank."
                        )
                elif rule.target in ("datetime", "moment", "date"):
                    kind = {"date": "date", "datetime": "timestamp", "moment": "timestamptz"}[rule.target]
                    if not rule.type.startswith(("DateTime64(7", "DateTime64(8", "DateTime64(9")):
                        exprs[column] = f"{c}::{kind}"
                    if one:
                        exprs[column] = f"case when isfinite({c}::{kind}) then {exprs[column]} end"
                        notes.append(
                            f"'{column}': {_many(one, 'date')} without an end (infinity) or outside of the years 1 to "
                            "9999, and now blank."
                        )
                elif rule.target == "text" and one:
                    notes.append(
                        f"'{column}': a character could not be read in {one:,} of the texts. It is shown as �."
                    )
                if rule.note and column in columns:
                    notes.append(f"'{column}': {rule.note}.")
                if rule.target == "moment" and column in columns:
                    notes.append(f"'{column}': the times are in UTC.")
            notes += [
                f"'{c}' is called '{n}' here, because its name differs from another one only in capitals."
                for c, n in named.items()
                if c != n and c in columns
            ]
            tests = local_conditions(rules, where, at)
            inner = ", ".join(f"{exprs[c]} as {at[c]}" for c in names)
            order = f"order by {', '.join(at[c] for c in _order(columns, key))}" if sort else ""
            new_rows.run(
                db,
                f"copy (select {', '.join(f'{at[c]} as {q(named[c])}' for c in columns)} from "
                f"(select {inner} from {source}) "
                f"{'where ' + ' and '.join(tests) if tests else ''} {order}) "
                f"to {text(str(to))} (format parquet, compression zstd)",
            )
            rows = db.execute(f"select count(*) from read_parquet({text(str(to))})").fetchall()[0][0]
        except duckdb.InterruptException:
            raise Problem("stopped") from None
        except duckdb.OutOfMemoryException as error:
            raise Problem("memory", str(error)) from None
        except duckdb.IOException as error:
            raise Problem("disk" if "space" in str(error) else "lost", str(error)) from None
        finally:
            STOPPING.remove(db)
            db.close()
    return {"rows": rows, "arrived": arrived, "notes": notes}


def _order(columns: list[str], key: list[str]) -> list[str]:
    first = [c for c in key if c in columns]
    return [*first, *(c for c in columns if c not in first)]


def _many(count: int, what: str) -> str:
    return f"1 {what} was" if count == 1 else f"{count:,} {what}s were"


def q(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


STOPPING: list[duckdb.DuckDBPyConnection] = []  # what else is working now, for `stop`
SOURCES = {"postgresql": Postgres, "clickhouse": ClickHouse}


class Helper:
    def __init__(self, first: dict, say):
        self.connection, self.password, self.say = first["connection"], first["password"], say
        self.trusted = _trusted(first["folder"], self.connection)
        self.source: Any = None
        self.held: Any = None  # one more connection, for a question that reads several times
        self.stopping = False
        self.over = threading.Event()  # the request that was running has ended
        self.halting: list[threading.Thread] = []
        self.files: tuple[Path, ...] = ()  # half made

    def open(self) -> Any:
        if self.source is None:
            self.source = SOURCES[self.connection["kind"]](self.connection, self.password, self.trusted)
        return self.source

    def about(self) -> dict:
        source = self.open()
        return {**source.about(), "tables": len(source.tables())}

    def tables(self) -> dict:
        return {"tables": self.open().tables()}

    def _asked(self, table: dict, columns: list[str] | None, where: list[dict]):
        found, facts = self.open().columns(table)
        rules = {r.name: r for r in found}
        usable = [n for n, r in rules.items() if r.target]
        wanted = usable if columns is None else columns
        missing = [c for c in wanted if c not in usable]
        if any(rules[c].note == NOT_ALLOWED for c in (missing or ([] if wanted else rules)) if c in rules):
            raise Problem("rights")
        if missing:
            raise Problem("no_column", ", ".join(missing))
        if not wanted:
            raise Problem("no_columns")
        return {**table, **facts}, rules, wanted, checked(rules, where)

    def columns(self, table: dict) -> dict:
        found, facts = self.open().columns(table)
        return {
            "columns": [
                {k: getattr(r, k) for k in ("name", "type", "target", "about", "note", "size", "sent")}
                for r in found
            ],
            **facts,
            **self._where_from(table),
        }

    def _where_from(self, table: dict) -> dict:
        """What the same rows are recognised by on another way to them. Not every account may know that."""
        out: dict = {"whose": None, "behind": None}
        self.source.parts = False
        for one, ask in (("whose", self.source.whose), ("behind", lambda: self.source.behind(table))):
            with contextlib.suppress(Problem):
                out[one] = ask()
        # Whether one of them is a partition: then the whole table stands for it, and for the other partitions, too.
        return {**out, "parts": getattr(self.source, "parts", False)}

    def hold(self) -> dict:
        """Begin a question that reads several times: with `held`, all of it is from this moment. Not every kind of server
        can do that. A connection of its own does it, so that no other work here is stuck in that moment."""
        self.held = None
        if hasattr(self.open(), "hold"):
            made = SOURCES[self.connection["kind"]](self.connection, self.password, self.trusted)
            made.hold()
            self.held = made
        return {"held": self.held is not None}

    def release(self) -> dict:
        self.held = None
        return {}

    @contextlib.contextmanager
    def _moment(self, held: bool):
        before = self.open()
        if held and self.held is None:
            raise Problem("lost")
        self.source = self.held if held else before
        try:
            yield
        finally:
            self.source = before

    def estimate(
        self, table: dict, columns: list[str] | None = None, where: list[dict] = (), held: bool = False
    ) -> dict:
        with self._moment(held):
            return self._estimate(table, columns, where)

    def _estimate(self, table: dict, columns: list[str] | None, where: list[dict]) -> dict:
        table, rules, wanted, where = self._asked(table, columns, where)
        sql, values, left = query(self.source.kind, table, rules, wanted, where)
        rows, size = self.source.estimate(sql, values, table)
        return {"rows": rows, "bytes": size, "exact": not left}

    def fetch(
        self,
        table: dict,
        to: str,
        columns: list[str] | None = None,
        where: list[dict] = (),
        limit: int | None = None,
        seconds: float = 1800,
        most: int | None = LARGE_FILE,
        old: str | None = None,
        ids: list[str] = (),
        clock: bool = False,
        named: dict[str, str] | None = None,
        sort: bool = True,
        held: bool = False,
        exact: bool = False,
    ) -> dict:
        """Copy the wanted rows into the file `to`, which only gets its name once it is complete. With `old`, the copy from
        before, it counts what is new, changed and gone. `ids` are names of here, and `named` says what each column is called
        here. `clock` asks for the time on the server first. Rows for one query need no `sort`. For `held` see `hold`; a
        fault ends that moment, so numbers that may be "not a number" are read as text from the start with `exact`."""
        with self._moment(held):
            return self._fetch(
                table, to, columns, where, limit, seconds, most, old, ids, clock, named, sort, held, exact
            )

    def _fetch(
        self, table, to, columns, where, limit, seconds, most, old, ids, clock, named, sort, held, exact
    ) -> dict:
        if self.stopping:
            raise Problem("stopped")
        now = self.open().clock() if clock else None
        table, rules, wanted, where = self._asked(table, columns, where)
        named = named or called(wanted)
        key = [named[c] for c in table.get("key", []) if c in named]
        key = key if len(key) == len(table.get("key", [])) else []
        sql, values, left = query(self.source.kind, table, rules, wanted, where, limit)
        target = Path(to)
        raw, made = target.with_name(f"{target.name}.raw"), target.with_name(f"{target.name}.made")
        self.files = (raw, made)
        too_much = threading.Event()

        def arrived(size: int) -> None:
            self.say({"arrived": size})
            if most and size > most and not too_much.is_set():
                too_much.set()
                self.halt()

        def as_text() -> None:
            for rule in rules.values():
                if rule.type.startswith("numeric") and rule.target == "number":
                    rule.target, rule.read = EXACT, f"{rule.read}::text"

        if exact:
            as_text()
            sql, values, left = query(self.source.kind, table, rules, wanted, where, limit)
        started = time.time()
        try:
            try:
                self.source.fetch(sql, values, raw, seconds, arrived)
            except Problem as problem:
                if too_much.is_set():
                    raise Problem("large") from None
                if problem.code == "disk_there" and shutil.disk_usage(target.parent).free < FULL:
                    raise Problem("disk") from None
                if problem.code != "nan" or held:
                    raise
                # Some number is "not a number". Read these columns as text, so that they can be counted.
                as_text()
                sql, values, left = query(self.source.kind, table, rules, wanted, where, limit)
                self.source.fetch(sql, values, raw, seconds, arrived)
            if self.stopping:
                raise Problem("stopped")
            self.say({"stage": "Checking the values"})
            done = finish(raw, made, wanted, rules, where, table.get("key", []), named, sort)
            if old and (ids or key):
                self.say({"stage": "Comparing with the copy from before"})
                with self._working(target.parent) as db:
                    done["counts"] = new_rows.counted(db, made, Path(old), list(ids or key))
            os.replace(made, target)
        finally:
            self.leave_no_files()
        return {
            **done,
            "clock": now,
            "query": sql,
            "columns": wanted,
            "key": key,
            "types": {named[c]: rules[c].type for c in wanted},
            "named": {named[c]: c for c in wanted if named[c] != c},
            "left": left,
            "started": started,
            "version": self.source.about_version()
            if hasattr(self.source, "about_version")
            else self.source.version,
        }

    def refresh(
        self,
        table: dict,
        to: str,
        old: str,
        changed: str,
        after: str,
        ids: list[str],
        columns: list[str] | None = None,
        where: list[dict] = (),
        seconds: float = 1800,
        most: int | None = LARGE_FILE,
    ) -> dict:
        """Bring the copy `old` up to date in the file `to`, with the rows that changed since `after`, see `new_rows`.
        `changed` and `ids` are names of here. Returns {"full": why} when only copying everything helps."""
        target, ids, where = Path(to), list(ids), list(where)
        now, started = self.open().clock(), time.time()
        whole, rules, wanted, _ = self._asked(table, columns, where)
        named = called(wanted)
        there = {n: c for c, n in named.items()}
        with (
            tempfile.TemporaryDirectory(dir=target.parent, ignore_cleanup_errors=True) as folder,
            self._working(target.parent) as db,
        ):
            work = Path(folder)
            was = new_rows.view(db, "old", Path(old))
            if set(was) != set(there) or not {changed, *ids} <= there.keys():
                return {"full": "the columns are others than before"}
            if rules[there[changed]].target not in (
                ("date",) if len(after) == 10 else ("datetime", "moment")
            ):
                return {"full": f"the type of {changed} changed"}
            recent = [{"column": there[changed], "op": ">=", "value": after}]

            def copy(name: str, columns: list[str], where: list[dict]) -> tuple[Path, dict]:
                got = str(work / name)
                return work / name, self.fetch(table, got, columns, where, None, seconds, most, named=named)

            path, listed = copy("ids.parquet", [there[c] for c in ids], where)  # first, see above
            new_rows.view(db, "ids", path)
            if not new_rows.names_rows(db, "ids", ids):
                return {"full": f"{' and '.join(ids)} does not name one row each"}
            path, done = copy("came.parquet", wanted, [*where, *recent])
            parts, notes, read = [path], done["notes"], done["rows"]
            came = new_rows.view(db, "came", path)
            if any(came[c] != was[c] for c in ids):
                return {"full": "the type of an id changed"}
            here = {c: q(n) for c, n in named.items()}
            fresh = " and ".join(local_conditions(rules, checked(rules, recent), here))
            count = new_rows.missing(db, ids, fresh)
            if count > new_rows.MOST_MISSING:
                return {"full": f"{count:,} rows are missing here"}
            if count:
                column, some = new_rows.batches(db, ids, [c for c in ids if rules[there[c]].sent])
                for i, values in enumerate(some):
                    one = {"column": there[column], "op": "in", "value": values}
                    path, more = copy(f"more{i}.parquet", wanted, [*where, one])
                    parts.append(path)
                    notes, read = [*notes, *more["notes"]], read + more["rows"]
                keep = " and ".join(f"m.{q(c)} = r.{q(c)}" for c in ids)
                rest = ["select * from came"]
                for i, path in enumerate(parts[1:]):
                    new_rows.view(db, f"more{i}", path)
                    rest.append(
                        f"select * from more{i} r where exists (select 1 from missing m where {keep})"
                    )
                new_rows.run(db, f"create temp table all_came as {' union all by name '.join(rest)}")
                db.execute("create or replace temp view came as select * from all_came")
                came = {r[0]: r[1] for r in db.execute("describe came").fetchall()}
            exact = [named[c] for c in wanted if rules[c].target == EXACT]
            if not new_rows.fits(db, was, came, exact):
                return {"full": "new values do not fit the types from before"}
            self.say({"stage": "Bringing old and new rows together"})
            made = work / "made.parquet"
            order = [named[c] for c in _order(wanted, whole.get("key", []))]
            if not new_rows.together(db, made, [named[c] for c in wanted], ids, order, exact):
                return {"full": "numbers have too many digits to calculate with exactly"}
            count = db.execute(f"select count(*) from read_parquet({text(str(made))})").fetchone()[0]
            counts = new_rows.counted(db, made, Path(old), ids)
            if self.stopping:
                raise Problem("stopped")
            os.replace(made, target)
        return {
            **done,
            "rows": count,
            "read": read,
            "notes": list(dict.fromkeys(notes)),
            "counts": counts,
            "clock": now,
            "started": started,
            "query": f"{listed['query']};\n{done['query']}",
        }

    @contextlib.contextmanager
    def _working(self, folder: Path):
        """A DuckDB over files here, which a stop reaches."""
        with tempfile.TemporaryDirectory(dir=folder, prefix="sort-", ignore_cleanup_errors=True) as work:
            db = engine(Path(work))
            db.execute("set preserve_insertion_order=false")
            STOPPING.append(db)
            try:
                yield db
            except duckdb.InterruptException:
                raise Problem("stopped") from None
            except duckdb.OutOfMemoryException as error:
                raise Problem("memory", str(error)) from None
            except duckdb.IOException as error:
                raise Problem("disk" if "space" in str(error) else "lost", str(error)) from None
            finally:
                STOPPING.remove(db)
                db.close()

    def leave_no_files(self) -> None:
        for path in self.files:
            path.unlink(missing_ok=True)

    def halt(self) -> threading.Thread:
        """Stop without waiting for it. Said again until the request has ended: between two queries there is nothing to
        stop on the server, and the next one would run."""

        def until_it_ends() -> None:
            self.stop()
            while not self.over.wait(0.5):
                self.stop()

        thread = threading.Thread(target=until_it_ends, daemon=True)
        self.halting.append(thread)
        thread.start()
        return thread

    def ready(self) -> None:
        """Before the next request. A stop that is still under way would hit that one, too."""
        self.over.set()
        while self.halting:
            self.halting.pop().join(10)
        self.over.clear()
        self.stopping = False
        if isinstance(self.source, ClickHouse):
            self.source.stopped = False

    def stop(self) -> None:
        self.stopping = True
        for db in list(STOPPING):
            db.interrupt()
        if (source := self.source) is not None:
            source.stop()


def _trusted(folder: str, connection: dict) -> str:
    """A file with the certificates that this system trusts, or the one that the user named. The PostgreSQL package
    can't read the store of Windows or macOS."""
    if connection.get("encryption", "checked") != "checked":
        return ""
    if named := connection.get("certificate"):
        if not Path(named).is_file():
            raise Problem("certificate_file")
        return named
    context, places = ssl.create_default_context(), ssl.get_default_verify_paths()
    # Many Linux systems have a folder with a file for each certificate, which Python only looks into while it connects.
    for file in Path(places.capath).iterdir() if places.capath else ():
        if re.fullmatch(r"[0-9a-f]{8}\.\d+", file.name):
            with contextlib.suppress(OSError):  # a link without a file, or one that is no certificate
                context.load_verify_locations(cafile=file)
    known = context.get_ca_certs(binary_form=True)
    if not known and places.cafile:
        return places.cafile
    if not known:
        raise Problem("certificate", "this system trusts no certificate")
    path = Path(folder) / "trusted.pem"
    if not path.exists():
        path.write_text("".join(ssl.DER_cert_to_PEM_cert(c) for c in known), encoding="ascii")
    return str(path)


def main() -> None:
    # Ctrl+C and the end of a container reach this process, too. It goes on until the app itself is gone, because it
    # still has to end what runs on the server.
    for told in (signal.SIGINT, signal.SIGTERM):
        signal.signal(told, signal.SIG_IGN)
    out = os.fdopen(os.dup(1), "w", encoding="utf-8", buffering=1)
    os.dup2(2, 1)  # nothing else may write between the answers
    lines = os.fdopen(os.dup(0), encoding="utf-8")
    first = json.loads(lines.readline())
    lock, arrived = threading.Lock(), threading.Condition()
    waiting: list[dict] = []
    current: list[int] = [0]
    helper: list[Helper] = []
    turn = threading.Lock()  # a stop is for the request that is running, not for the next one
    ended: set[int] = set()  # requests that were stopped, maybe before their turn came

    def say(answer: dict) -> None:
        with lock, contextlib.suppress(OSError, ValueError):
            out.write(json.dumps({"id": current[0], **answer}, default=str) + "\n")
            out.flush()

    def listen() -> None:
        for line in lines:
            asked = json.loads(line)
            if asked["do"] == "stop":
                with turn:
                    ended.add(asked["id"])
                    if helper and asked["id"] == current[0]:
                        helper[0].halt()
                continue
            with arrived:
                waiting.append(asked)
                arrived.notify()
        # The app is gone: leave nothing running on the server, and no files here.
        if helper and current[0]:
            helper[0].halt().join(2)
            with contextlib.suppress(OSError):
                helper[0].leave_no_files()
        os.chdir(tempfile.gettempdir())  # Windows keeps a folder that somebody is in
        shutil.rmtree(first["folder"], ignore_errors=True)
        os._exit(0)

    def guard() -> None:
        me = psutil.Process()
        while True:
            time.sleep(0.2)
            if me.memory_info().rss > MEMORY:
                say({"error": "memory", "text": ""})
                os._exit(3)

    threading.Thread(target=listen, daemon=True).start()
    threading.Thread(target=guard, daemon=True).start()
    while True:
        with arrived:
            while not waiting:
                arrived.wait()
            asked = waiting.pop(0)
        try:
            with turn:
                if helper:
                    helper[0].ready()
                current[0] = asked["id"]
                if asked["id"] in ended:
                    raise Problem("stopped")
                if not helper:
                    helper.append(Helper(first, say))
            answer = {"done": getattr(helper[0], asked["do"])(**asked["with"])}
        except Problem as problem:
            answer = {
                "error": problem.code,
                "text": scrub(str(problem), first["connection"], first["password"])[:2000],
            }
        except PipelineError as error:
            answer = {"error": "refused_here", "text": str(error), "code": error.code}
        except MemoryError:
            answer = {"error": "memory", "text": ""}
        except Exception as error:
            said = f"{type(error).__name__}: {error}"
            answer = {"error": "server", "text": scrub(said, first["connection"], first["password"])[:500]}
        if helper:
            helper[0].over.set()
        if answer.get("error") == "lost":  # the next request connects anew
            helper.clear()
        with turn:
            say(answer)
            current[0] = 0


if __name__ == "__main__":
    main()
