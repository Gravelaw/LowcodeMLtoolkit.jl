"""InfluxDB 3 over HTTP. Its answers come as Parquet, so nothing more has to be installed."""

from __future__ import annotations

import contextlib
import http.client
import json
import re
import socket
import threading
from pathlib import Path
from typing import Any

from .source_base import Problem, header, listed, reach, receive, web_problem
from .sources import Rule, influx_rule


class Influx:
    kind = "influxdb"

    def __init__(self, connection: dict, password: str, trusted: str):
        self.connection, self.token, self.trusted = connection, password, trusted
        self.running: http.client.HTTPConnection | None = None
        self.stopped = False
        self.version = self.build = self.cluster = ""
        self.ask("select 1 as one")
        with contextlib.suppress(Problem, OSError, http.client.HTTPException):  # only the ping tells it
            made = reach(connection, trusted, 5)
            made.request("GET", "/ping", headers={"Authorization": f"Bearer {header(password)}"})
            told = made.getresponse().headers
            self.version, self.build = (
                told.get("x-influxdb-version") or "",
                told.get("x-influxdb-build") or "",
            )
            self.cluster = told.get("cluster-uuid") or ""
            made.close()

    def _send(self, sql: str, seconds: float, values: dict | None, form: str):
        """One request. Redirects are not followed: a token goes only to the address it was typed for."""
        asked = {"db": self.connection["database"], "q": sql, "format": form, "params": values or {}}
        made = reach(self.connection, self.trusted, seconds)
        self.running = made
        late = threading.Timer(seconds, lambda: _hang_up(made))
        late.daemon = True
        late.start()
        try:
            made.request(
                "POST",
                "/api/v3/query_sql",
                body=json.dumps(asked).encode(),
                headers={
                    "Authorization": f"Bearer {header(self.token)}",
                    "Content-Type": "application/json",
                },
            )
            answer = made.getresponse()
            if answer.status != 200:
                raise influx_problem(answer.read(20_000).decode("utf-8", "replace"), answer.status)
            return made, answer, late
        except Exception as error:
            made.close()
            ended = late.finished.is_set()
            late.cancel()
            raise self._broken(error, ended) from None

    def _broken(self, error: Exception, late: bool = False) -> Problem:
        if self.stopped:
            return Problem("stopped")
        if late:
            return Problem("slow")
        return error if isinstance(error, Problem) else web_problem(error, sent=True)

    def ask(self, sql: str, seconds: float = 20, **values: Any) -> list[dict]:
        made, answer, late = self._send(sql, seconds, values, "json")
        try:
            return json.loads(answer.read())
        except (OSError, http.client.HTTPException, ValueError, AttributeError) as error:
            raise self._broken(error, late.finished.is_set()) from None
        finally:
            late.cancel()
            made.close()
            self.running = None

    def stop(self) -> None:
        """The server ends a query when nobody waits for its answer any more."""
        self.stopped = True
        if self.running:
            _hang_up(self.running)

    # ---- looking round

    def clock(self) -> float:
        return int(self.ask("select cast(now() as bigint) as now")[0]["now"]) / 1e9

    def about(self) -> dict:
        return {
            "version": f"InfluxDB {self.version}".strip(),
            # Core knows only tokens that can do anything, and no edition tells a token what it may do.
            "admin": self.build == "Core",
            "token": True,
            "unknown_rights": self.build != "Core",
            "changes": [],
            "creates_in": [],
            "owner": False,
            "zone": "UTC",
        }

    def tables(self) -> list[dict]:
        found = self.ask(
            "select table_schema, table_name from information_schema.tables where table_schema = 'iox' order by 2"
        )
        return [listed(t["table_schema"], t["table_name"], "", None, None, "table") for t in found]

    def columns(self, table: dict) -> tuple[list[Rule], dict]:
        found = self.ask(
            "select column_name, data_type from information_schema.columns where table_schema = $s and "
            "table_name = $t order by ordinal_position",
            s=table["schema"],
            t=table["name"],
        )
        if not found:
            raise Problem("no_table")
        rules = [influx_rule(c["column_name"], c["data_type"]) for c in found]
        # Time first, then the tags, then what was measured. The server only knows the alphabet.
        rules.sort(key=lambda r: (r.type[:9] != "Timestamp", r.type != "tag"))
        # Its tags and its time name a row. A tag can be missing, and a blank names nothing, so no key is promised.
        return rules, {"key": []}

    def whose(self) -> str:
        if not self.cluster:
            raise Problem("server")
        return f"{self.cluster}/{self.connection['database']}"

    def behind(self, table: dict) -> list[list[str]]:
        return [[table["schema"], table["name"]]]  # there are no views

    def estimate(self, sql: str, values: dict, table: dict) -> tuple[int | None, int | None]:
        return None, None  # it tells nobody before it has counted

    def fetch(self, sql: str, values: dict, to: Path, seconds: float, progress) -> None:
        made, answer, late = self._send(sql, seconds, values, "parquet")
        arrived = 0
        try:
            arrived = receive(answer, to, progress)
        except (OSError, http.client.HTTPException, AttributeError, ValueError) as error:
            if isinstance(error, OSError) and error.errno == 28:
                raise Problem("disk") from None
            raise self._broken(error, late.finished.is_set()) from None
        finally:
            late.cancel()
            made.close()
            self.running = None
        if not arrived and answer.headers.get("Content-Length") == "0":
            return  # no row, and then it sends no table either
        with open(to, "rb") as handle:  # the end is written last, so an answer that broke off has none
            handle.seek(max(0, arrived - 4))
            if handle.read() != b"PAR1":
                raise self._broken(Problem("lost"))


def _hang_up(made: http.client.HTTPConnection) -> None:
    with contextlib.suppress(OSError, AttributeError):
        made.sock.shutdown(socket.SHUT_RDWR)


def influx_problem(said: str, status: int) -> Problem:
    with contextlib.suppress(ValueError, TypeError, AttributeError):
        said = json.loads(said)["error"]
    said = str(said).strip()
    if 300 <= status < 400:
        return Problem("redirect")
    if status == 401:
        return Problem("password")
    if status == 403:
        return Problem("rights")
    if "database not found" in said:
        return Problem("no_database")
    if re.search(r"file limit|parquet files", said, re.I):
        return Problem("shorter")
    if re.search(r"table .* not found", said):
        return Problem("no_table")
    if "No field named" in said:
        return Problem("no_column")
    if re.search(r"Resources exhausted|memory", said, re.I):
        return Problem("memory_there")
    if status == 404 and not said.startswith(("Error", "query error")):
        return Problem("not_this_kind", f"HTTP {status}")
    return Problem("server", said)
