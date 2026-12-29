"""Delta Lake tables in a folder of this computer or of a network drive, read by DuckDB's own extension.

A Delta table is a folder with Parquet files and a list of them for each version. A list may name files by an absolute
path. Those outside of the table's folder are refused, so a table from somebody else can't bring in other files.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import threading
from datetime import UTC, datetime
from importlib.metadata import PackageNotFoundError, distribution
from pathlib import Path
from typing import Any

import duckdb

from .source_base import MOST_TABLES, Problem, engine, listed, text, watched
from .sources import Rule, delta_rule

LOG = "_delta_log"
MAIN = "main"  # what stands before the name of a table that lies in no folder between
DEEP = 3  # folders below the chosen one that are searched for tables
VERSIONS = 200  # newest versions that are offered


class Delta:
    kind = "delta"

    def __init__(self, connection: dict, password: str, trusted: str):
        self.folder = Path(connection["folder"])
        if not self.folder.is_dir():
            raise Problem("no_folder")
        try:
            place = distribution("duckdb-core-ext-delta").locate_file(".duckdb_extensions")
        except PackageNotFoundError as error:
            raise Problem("missing_extra", "delta") from error
        self.db = engine()
        self.db.execute(f"set extension_directory={text(str(place))}")
        try:
            self.db.execute("load parquet; load delta")
        except duckdb.Error as error:
            raise Problem("extra_version", str(error)) from error
        self.version = "Delta Lake"
        self.held: dict[Path, int] = {}  # the version of each table that one question reads

    def ask(self, sql: str, seconds: float = 20) -> list[tuple]:
        with self._limit(seconds):
            return self.db.execute(sql).fetchall()

    @contextlib.contextmanager
    def _limit(self, seconds: float):
        late = threading.Event()

        def stop() -> None:
            late.set()
            self.db.interrupt()

        clock = threading.Timer(seconds, stop)
        clock.daemon = True
        clock.start()
        try:
            yield
        except duckdb.Error as error:
            raise Problem("slow") if late.is_set() else delta_problem(error) from None
        finally:
            clock.cancel()

    def stop(self) -> None:
        self.db.interrupt()

    # ---- looking round

    def clock(self) -> float:
        return datetime.now(UTC).timestamp()

    def about(self) -> dict:
        nothing = {"admin": False, "changes": [], "creates_in": [], "owner": False, "zone": "UTC"}
        return {"version": self.version, **nothing}

    def tables(self) -> list[dict]:
        """The tables below the folder, or the folder itself when it is one. The folders between are the schema."""
        if (self.folder / LOG).is_dir():
            return [self._one(self.folder, MAIN)]
        out = []
        for path, folders, _ in os.walk(self.folder):
            here = Path(path)
            deep = len(here.relative_to(self.folder).parts)
            for name in sorted(folders):
                if (here / name / LOG).is_dir():
                    out.append(self._one(here / name, ".".join(here.relative_to(self.folder).parts) or MAIN))
            folders[:] = [
                f
                for f in sorted(folders)
                if deep + 1 < DEEP and not f.startswith((".", "_")) and not (here / f / LOG).is_dir()
            ]
            if len(out) >= MOST_TABLES:
                break
        return out

    def _one(self, path: Path, schema: str) -> dict:
        return listed(schema, path.name, "", None, None, "table")

    def _place(self, table: dict) -> Path:
        if (self.folder / LOG).is_dir():
            return self.folder
        schema = "" if table["schema"] == MAIN else table["schema"]
        for parts in (Path(), Path(schema), Path(*schema.split("."))) if schema else (Path(),):
            place = self.folder / parts / table["name"]
            if (place / LOG).is_dir() and _inside(place, self.folder):
                return place
        raise Problem("no_table")

    def _versions(self, place: Path) -> list[int]:
        """The versions that still have their list, newest first."""
        found = {
            int(p.name[:20])
            for p in (place / LOG).iterdir()
            if re.match(r"\d{20}\.(json|checkpoint(\..+)?\.parquet)$", p.name)
        }
        return sorted(found, reverse=True)

    def columns(self, table: dict) -> tuple[list[Rule], dict]:
        place = self._place(table)
        known = self._versions(place)
        if not known:
            raise Problem("no_table")
        version = self.held.get(place, known[0]) if table.get("version") is None else int(table["version"])
        self._closed(place, version)
        found = self.ask(f"describe select * from {_scan(place, version)}")
        facts = {"key": [], "place": str(place), "version": version, "history": self._history(place, known)}
        return [delta_rule(r[0], r[1]) for r in found], facts

    def _history(self, place: Path, known: list[int]) -> list[dict]:
        out = []
        for version in known[:VERSIONS]:
            about: dict[str, Any] = {}
            with (
                contextlib.suppress(OSError, ValueError, StopIteration),
                open(place / LOG / f"{version:020}.json", encoding="utf-8") as lines,
            ):
                about = next(c for line in lines if (c := json.loads(line).get("commitInfo")))
            time = about.get("timestamp")
            when = datetime.fromtimestamp(time / 1000, UTC).isoformat(timespec="seconds") if time else None
            out.append(
                {"version": version, "time": when, "what": str(about.get("operation") or "").lower()[:40]}
            )
        return out

    def _closed(self, place: Path, version: int) -> None:
        """Refuse a table whose list names files outside of its folder."""
        files = self.ask(
            f"select data_file from delta_list_files({text(str(place))}, version = {version})", 60
        )
        inside = os.path.realpath(place)
        for (name,) in files:
            path = _plain(name)
            if "://" in path or not _inside(Path(path), Path(inside)):
                raise Problem("outside_folder")
        for file in (place / LOG).iterdir():
            if re.match(r"\d{20}\.json$", file.name) and _names_marks(file):
                raise Problem("outside_folder")
            if re.match(r"\d{20}\.checkpoint.*\.parquet$", file.name):
                sql = f"select count(*) from read_parquet({text(str(file))}) where add.deletionVector.storageType = 'p'"
                with contextlib.suppress(duckdb.BinderException):  # a table without such marks
                    if self.db.execute(sql).fetchall()[0][0]:
                        raise Problem("outside_folder")

    def whose(self) -> str:
        return ""  # its folder says it, see `connections.places`

    def behind(self, table: dict) -> list[list[str]]:
        return [[table["schema"], table["name"]]]

    def hold(self, tables: list[dict]) -> None:
        """From now on every question of this connection sees the newest versions of this moment."""
        for place in map(self._place, tables):
            self.held[place] = max(self._versions(place), default=0)

    def estimate(self, sql: str, values: dict, table: dict) -> tuple[int | None, int | None]:
        place, version = Path(table["place"]), table["version"]
        rows = self.ask(f"select count(*) from {_scan(place, version)}", 60)[0][0]
        size = 0
        for (name,) in self.ask(
            f"select data_file from delta_list_files({text(str(place))}, version = {version})", 60
        ):
            with contextlib.suppress(OSError):
                size += os.path.getsize(_plain(name))
        if " where " in sql and rows:
            some = self.ask(f"select count(*) from ({sql})", 60)[0][0]
            return some, int(size * some / rows)
        return rows, size

    def fetch(self, sql: str, values: dict, to: Path, seconds: float, progress) -> None:
        with watched(to, progress), self._limit(seconds):
            self.db.execute(f"copy ({sql}) to {text(str(to))} (format parquet, compression zstd)")


def _plain(name: str) -> str:
    """A file as the system names it. Windows writes file:///C:/lake."""
    return re.sub(r"^/(?=[A-Za-z]:)", "", name.removeprefix("file://"))


def _scan(place: Path, version: int) -> str:
    return f"delta_scan({text(str(place))}, version = {int(version)})"


def _inside(path: Path, folder: Path) -> bool:
    return os.path.realpath(path).startswith(os.path.join(os.path.realpath(folder), ""))


def _names_marks(file: Path) -> bool:
    """Whether deleted rows are marked in a file that is named by an absolute path."""
    said = file.read_text(encoding="utf-8", errors="replace")
    return bool(re.search(r'"storageType"\s*:\s*"p"', said))


def delta_problem(error: Exception) -> Problem:
    said = str(error).split("\n\nLINE ")[0].strip()
    if isinstance(error, duckdb.InterruptException):
        return Problem("stopped")
    if isinstance(error, duckdb.OutOfMemoryException):
        return Problem("memory", said)
    if "MissingVersion" in said or "Table version" in said:
        return Problem("no_version")
    if "No space left" in said or "not enough space" in said:
        return Problem("disk")
    if re.search(r"Column .* not found|Referenced column", said):
        return Problem("no_column")
    if re.search(r"FileNotFound|No files found|No such file|cannot open file", said, re.I):
        return Problem("files_gone")
    return Problem("server", said)
