"""Oracle, through Oracle's own Python driver. It needs no program of Oracle and speaks to version 12.1 and later.

Nearly all values travel as text, see `sources.oracle_rule`: the driver itself would round long numbers and forget the
zone of a time.
"""

from __future__ import annotations

import contextlib
import json
import re
import socket
import ssl
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import duckdb

from .source_base import (
    CONNECT,
    MOST_BEHIND,
    MOST_TABLES,
    NOT_ALLOWED,
    Problem,
    engine,
    listed,
    text,
    web_problem,
)
from .sources import Rule, oracle_rule, quoted

BATCH, LONG_BATCH = 50_000, 2_000  # rows at a time; fewer when a column can hold whole documents
# The tables of Oracle itself stay out of sight.
_OURS = "in (select username from all_users where oracle_maintained = 'N')"
_SHOW_ROWS = ("TABLE", "VIEW", "MATERIALIZED VIEW", "SYNONYM")
_CHANGES = "('INSERT', 'UPDATE', 'DELETE', 'ALTER')"


class Oracle:
    kind = "oracle"

    def __init__(self, connection: dict, password: str, trusted: str):
        try:
            import oracledb
        except ImportError as error:
            raise Problem("missing_extra", "oracle") from error
        self.driver = oracledb
        oracledb.defaults.fetch_lobs = False
        self.stopped = False
        self.held = False  # whether everything is read in one transaction
        self.long = False  # whether a column of the next query can hold whole documents
        self.db: Any = None
        self.db = self._open(connection, password, trusted)
        self.version = self.db.version
        found = self.ask("select value from nls_database_parameters where parameter = 'NLS_CHARACTERSET'")
        self.utf8 = bool(found) and found[0][0] == "AL32UTF8"

    def _open(self, c: dict, password: str, trusted: str) -> Any:
        how, called = c.get("encryption", "checked"), c.get("certificate_name")
        more: dict[str, Any] = {}
        if how != "off":
            more = {"protocol": "tcps", "ssl_context": _context(how, trusted, called or c["address"])}
            more["ssl_server_dn_match"] = False  # `_Context` does it, with the right name
        try:
            socket.getaddrinfo(c["address"], c["port"])
            made = self.driver.connect(
                user=c.get("user"),
                password=password,
                host=c["address"],
                port=int(c["port"]),
                service_name=c.get("database"),
                tcp_connect_timeout=CONNECT,
                program="ithax-ml",
                **more,
            )
        except Exception as error:
            raise self._problem(error, connecting=True) from None
        made.call_timeout = 30_000
        cursor = made.cursor()
        for setting in ("numeric_characters='.,'", "comp=binary", "sort=binary"):
            cursor.execute(f"alter session set nls_{setting}")
        return made

    def _problem(self, error: Exception, connecting: bool = False) -> Problem:
        if isinstance(error, Problem):
            return error
        if self.stopped:
            return Problem("stopped")
        return oracle_problem(error, connecting)

    @contextlib.contextmanager
    def _asking(self, seconds: float):
        """One question in a transaction that may only read. It is stopped on the server when it takes too long."""
        late = threading.Event()

        def stop() -> None:
            late.set()
            with contextlib.suppress(Exception):
                self.db.cancel()

        clock = threading.Timer(seconds, stop)
        clock.daemon = True
        try:
            if not self.held:
                self.db.rollback()
            self.db.call_timeout = int((seconds + 10) * 1000)
            if not self.held:
                self.db.cursor().execute("set transaction read only")
            clock.start()
            yield
        except Exception as error:
            raise Problem("slow") if late.is_set() else self._problem(error) from None
        finally:
            clock.cancel()
            if not self.held:
                with contextlib.suppress(Exception):
                    self.db.rollback()

    def ask(self, sql: str, seconds: float = 20, **values: Any) -> list[tuple]:
        def work() -> list[tuple]:
            with self._asking(seconds):
                cursor = self.db.cursor()
                cursor.arraysize = 1000
                return list(cursor.execute(sql, values))

        return self._patiently(work)

    def _patiently(self, work: Callable[[], Any]) -> Any:
        """Oracle knows only to a few seconds when a table was changed, and refuses to read one from just before."""
        for wait in (1, 2, 3, None):
            try:
                return work()
            except Problem as problem:
                if "ORA-01466" not in str(problem) or self.stopped:
                    raise
                if self.held:
                    raise Problem("moment") from None  # this one stays too early, so another has to begin
                if wait is None:
                    raise
            time.sleep(wait)

    def stop(self) -> None:
        self.stopped = True
        if self.db is not None:
            with contextlib.suppress(Exception):
                self.db.cancel()

    # ---- looking round

    def clock(self) -> float:
        return float(
            self.ask(
                "select (cast(sys_extract_utc(systimestamp) as date) - date '1970-01-01') * 86400 from dual"
            )[0][0]
        )

    def about(self) -> dict:
        rights = {r[0] for r in self.ask("select privilege from session_privs")}
        admin = bool(rights & {"GRANT ANY PRIVILEGE", "ALTER USER", "DROP ANY TABLE", "DELETE ANY TABLE"})
        changes = []
        if not admin:
            changes = self.ask(
                f"""select distinct table_schema || '.' || table_name from all_tab_privs
                where privilege in {_CHANGES} and table_schema {_OURS}
                and (grantee in (user, 'PUBLIC') or grantee in (select role from session_roles))
                union select user || '.' || table_name from user_tables order by 1"""
            )
        me = self.ask("select user, dbtimezone from dual")[0]
        return {
            "version": f"Oracle {self.version}",
            "admin": admin,
            "changes": [r[0] for r in changes],
            "creates_in": [me[0]] if not admin and "CREATE TABLE" in rights else [],
            "owner": False,
            "zone": me[1],
        }

    def tables(self) -> list[dict]:
        found = self.ask(
            f"""select t.owner, t.table_name, c.comments, t.num_rows, t.num_rows * t.avg_row_len, 'table'
            from all_tables t left join all_tab_comments c on c.owner = t.owner and c.table_name = t.table_name
            where t.owner {_OURS} and t.nested = 'NO' and t.secondary = 'N' and t.dropped = 'NO'
              and (t.iot_type is null or t.iot_type = 'IOT')
              and not exists (select 1 from all_mviews m where m.owner = t.owner and m.mview_name = t.table_name)
            union all select v.owner, v.view_name, c.comments, null, null, 'view'
            from all_views v left join all_tab_comments c on c.owner = v.owner and c.table_name = v.view_name
            where v.owner {_OURS}
            union all select m.owner, m.mview_name, null, t.num_rows, t.num_rows * t.avg_row_len, 'view'
            from all_mviews m left join all_tables t on t.owner = m.owner and t.table_name = m.mview_name
            where m.owner {_OURS}
            order by 1, 2 fetch first {MOST_TABLES} rows only""",
            60,
        )
        number = lambda v: None if v is None else int(v)  # noqa: E731
        return [
            listed(s, n, about, number(rows), number(size), kind) for s, n, about, rows, size, kind in found
        ]

    def columns(self, table: dict) -> tuple[list[Rule], dict]:
        at = {"s": table["schema"], "t": table["name"]}
        found = self.ask(
            """select c.column_name, c.data_type, c.data_precision, c.data_scale, m.comments
            from all_tab_cols c left join all_col_comments m
              on m.owner = c.owner and m.table_name = c.table_name and m.column_name = c.column_name
            where c.owner = :s and c.table_name = :t and c.hidden_column = 'NO' order by c.column_id""",
            60,
            **at,
        )
        if not found:
            raise Problem("no_table")
        rules = [oracle_rule(n, kind, p, s, about or "", self.utf8) for n, kind, p, s, about in found]
        # The right to read can be given for a whole table only. To see a table can also come from another right.
        try:
            self.ask(
                f"select 1 from {quoted('oracle', table['schema'])}.{quoted('oracle', table['name'])} where 1 = 0"
            )
        except Problem as problem:
            if problem.code != "rights":
                raise
            for rule in rules:
                rule.target, rule.sent, rule.note = "", False, NOT_ALLOWED
        key = self.ask(
            """select k.column_name from all_constraints c join all_cons_columns k
              on k.owner = c.owner and k.constraint_name = c.constraint_name
            where c.owner = :s and c.table_name = :t and c.constraint_type = 'P' and c.status = 'ENABLED'
            order by k.position""",
            60,
            **at,
        )
        return rules, {"key": [r[0] for r in key]}

    def whose(self) -> str:
        parts = ", ".join(
            f"sys_context('userenv', '{p}')" for p in ("db_unique_name", "con_name", "server_host")
        )
        return json.dumps(self.ask(f"select {parts} from dual")[0])

    def behind(self, table: dict) -> list[list[str]] | None:
        """The tables whose rows this one shows, through views and other names. None when that can't be told: a view
        uses a function that somebody wrote or another server, or this account may not see what it is made of."""
        out, waiting = [], [(table["schema"], table["name"])]
        while waiting:
            one = waiting.pop()
            if one in out:
                continue
            out.append(one)
            at = {"s": one[0], "t": one[1]}
            kinds = {
                r[0]
                for r in self.ask(
                    "select object_type from all_objects where owner = :s and object_name = :t and object_type in "
                    "('TABLE', 'VIEW', 'MATERIALIZED VIEW', 'SYNONYM')",
                    60,
                    **at,
                )
            }
            if kinds == {"TABLE"}:
                continue
            found = self.ask(
                f"""select d.referenced_owner, d.referenced_name, d.referenced_type, d.referenced_link_name
                from all_dependencies d where d.owner = :s and d.name = :t
                and d.type in ('VIEW', 'MATERIALIZED VIEW', 'SYNONYM') and d.referenced_owner {_OURS}""",
                60,
                **at,
            )
            # A stored view names its own table as well.
            if not found or len(out) > MOST_BEHIND:
                return None
            if any(link or kind not in _SHOW_ROWS for _, _, kind, link in found):
                return None
            waiting += [(owner, name) for owner, name, _, _ in found]
        return [list(one) for one in out]

    def hold(self, tables: list[dict]) -> None:
        """From now on every question of this connection sees the rows of one moment."""
        self.db.rollback()
        self.db.cursor().execute("set transaction read only")
        self.held = True

    def estimate(self, sql: str, values: dict, table: dict) -> tuple[int | None, int | None]:
        """From the statistics of the table. The plan of a query would have to be written into a table there."""
        if " where " in sql:
            return None, None
        found = self.ask(
            "select num_rows, num_rows * avg_row_len from all_tables where owner = :s and table_name = :t",
            s=table["schema"],
            t=table["name"],
        )
        if not found or found[0][0] is None:
            return None, None
        return int(found[0][0]), int(found[0][1] or 0)

    def fetch(self, sql: str, values: dict, to: Path, seconds: float, progress) -> None:
        """In parts, because all of a large table does not fit into memory. `to` becomes a folder with a file each."""
        self._patiently(lambda: self._batches(sql, values, to, seconds, progress))

    def _batches(self, sql: str, values: dict, to: Path, seconds: float, progress) -> None:
        to.mkdir(exist_ok=True)
        arrived, part = 0, 0
        size = LONG_BATCH if self.long else BATCH
        with self._asking(seconds):
            db = engine(to)
            try:
                for rows in self.db.fetch_df_batches(sql, values or None, size=size):  # noqa: B007 (DuckDB finds it by name)
                    if self.stopped:
                        raise Problem("stopped")
                    file = to / f"{part:06}.parquet"
                    db.execute(
                        f"copy (select * from rows) to {text(str(file))} (format parquet, compression zstd)"
                    )
                    arrived, part = arrived + file.stat().st_size, part + 1
                    progress(arrived)
            finally:
                db.close()


class _Context(ssl.SSLContext):
    """Checks the name `called` on the certificate, which is another one than the address behind a tunnel.

    The driver only checks the address, or else switches the check of the name off. So `strict` keeps it on here."""

    called, strict = "", False

    @property
    def check_hostname(self) -> bool:
        return super().check_hostname

    @check_hostname.setter
    def check_hostname(self, wanted: bool) -> None:
        if wanted or not self.strict:
            ssl.SSLContext.check_hostname.__set__(self, wanted)

    def wrap_socket(self, sock, *args: Any, **more: Any):
        return super().wrap_socket(sock, *args, **{**more, "server_hostname": self.called})


def _context(how: str, trusted: str, called: str) -> ssl.SSLContext:
    made = _Context(ssl.PROTOCOL_TLS_CLIENT)
    made.called = called
    if how == "checked":
        made.load_verify_locations(cafile=trusted)
        made.check_hostname = made.strict = True
    else:
        made.check_hostname, made.verify_mode = False, ssl.CERT_NONE
    return made


_WORDS = [  # the first that fits
    (r"ORA-0?1017|ORA-28000|ORA-28001|DPY-4001|ORA-0?1005", "password"),
    (r"DPY-3001|DPY-3015|ORA-12660|ORA-12650", "own_encryption"),
    (r"ORA-12514|ORA-12505|DPY-6001|DPY-6003|ORA-0?1109|ORA-0?1033", "no_database"),
    (r"ORA-0?1045|DPY-6000|ORA-12506", "not_let_in"),
    (r"ORA-0?1013|DPY-4024|ORA-0?1012", "stopped"),
    (r"ORA-0?1555|ORA-0?8176", "replica"),
    (r"ORA-0?1031|ORA-419\d\d", "rights"),
    (r"ORA-0?942\b|ORA-0?4043", "no_table"),
    (r"ORA-0?904\b", "no_column"),
    (r"ORA-0?0018|ORA-0?0020|ORA-125(16|19|20)", "too_many"),
    (r"ORA-0?165[0-9]|ORA-0?1536", "disk_there"),
    (r"ORA-0?4030|ORA-0?4031|ORA-0?4036", "memory_there"),
    (r"CERTIFICATE_VERIFY_FAILED.*(mismatch|not valid for)", "certificate_name"),
    (r"CERTIFICATE_VERIFY_FAILED", "certificate"),
    (r"\[SSL|SSLError|WRONG_VERSION_NUMBER", "no_encryption"),
    (r"Connection refused|10061", "refused"),
    (r"timed out|No route to host|unreachable|DPY-6005.*timeout", "no_answer"),
    (r"DPY-4011|DPY-1001|DPY-6005|ORA-0?3113|ORA-0?3114|ORA-0?0028|Connection reset", "lost"),
]


def oracle_problem(error: Exception, connecting: bool = False) -> Problem:
    if isinstance(error, duckdb.IOException):
        return Problem("disk" if "space" in str(error) else "lost", str(error))
    if isinstance(error, duckdb.OutOfMemoryException):
        return Problem("memory", str(error))
    if isinstance(error, OSError):
        return web_problem(error, sent=not connecting)
    # Without the address of a help page, and without a number for each try to connect.
    said = re.sub(r"\s*Help: \S+|\s*\(CONNECTION_ID=\S*\)", "", str(error)).strip()
    code = next((c for pattern, c in _WORDS if re.search(pattern, said, re.I | re.S)), "server")
    return Problem("lost" if code == "stopped" and connecting else code, said)
