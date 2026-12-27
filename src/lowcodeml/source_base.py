"""What the helper process of every kind of database shares: its words for a fault, its own DuckDB, and requests over
the web. Nothing here knows one kind."""

from __future__ import annotations

import contextlib
import http.client
import os
import socket
import ssl
import threading
import time
import urllib.parse
from pathlib import Path
from typing import Any

import duckdb

CONNECT = 8  # seconds until a server that doesn't answer counts as not there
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


# ---- over the web


def reach(connection: dict, trusted: str, seconds: float) -> http.client.HTTPConnection:
    """An open connection to a server that answers over HTTP, with its encryption and proxy."""
    c = connection
    host, port, how = c["address"], int(c["port"]), c.get("encryption", "checked")
    proxy = urllib.parse.urlsplit(c["proxy"]) if c.get("proxy") else None
    at = (proxy.hostname, proxy.port or 8080) if proxy else (host, port)
    if how == "off":
        made = http.client.HTTPConnection(*at, timeout=CONNECT)
    else:
        made = Https(*at, timeout=CONNECT, context=encryption(how, trusted))
        made.called = c.get("certificate_name") or host
    if proxy:
        made.set_tunnel(host, port)
    try:
        made.connect()
    except Exception as error:
        raise web_problem(error) from None
    made.sock.settimeout(seconds + 5)
    return made


def encryption(how: str, trusted: str) -> ssl.SSLContext:
    return (
        ssl.create_default_context(cafile=trusted) if how == "checked" else ssl._create_unverified_context()
    )


def receive(answer: http.client.HTTPResponse, to: Path, progress) -> int:
    """Write an answer into a file and tell how much has arrived."""
    arrived, last = 0, time.monotonic()
    with open(to, "wb") as handle:
        while piece := answer.read(1 << 20):
            handle.write(piece)
            arrived += len(piece)
            if time.monotonic() - last > 0.3:
                last = time.monotonic()
                progress(arrived)
    progress(arrived)
    return arrived


class Https(http.client.HTTPSConnection):
    """Checks the name `called` on the certificate, which is another one than the address behind a tunnel."""

    called = ""

    def connect(self) -> None:
        http.client.HTTPConnection.connect(self)
        self.sock = self._context.wrap_socket(self.sock, server_hostname=self.called)


def header(value: str) -> str:
    """Text in a header: the server reads bytes as UTF-8, and Python writes them as Latin-1."""
    if "\n" in value or "\r" in value:
        raise Problem("password")
    return value.encode().decode("latin-1")


def web_problem(error: Exception, sent: bool = False) -> Problem:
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


# ---- small parts


def listed(schema: str, name: str, about: str | None, rows: int | None, size: int | None, kind: str) -> dict:
    return {
        "schema": schema,
        "name": name,
        "about": (about or "")[:500],
        "rows": rows,
        "bytes": size,
        "kind": kind,
    }


@contextlib.contextmanager
def watched(path: Path, progress):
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
