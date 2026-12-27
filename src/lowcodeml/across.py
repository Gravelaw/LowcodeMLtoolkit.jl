"""One SQL question over tables of databases and tables of the project.

A query names a table of a connection as `shop.orders` or `shop.public.orders`. `planner.py` works out which columns and
rows each of them has to send, the helper processes of `remote.py` fetch those, and DuckDB answers the whole query over
these parts and the tables of the project. Nothing of the project is ever sent to a server, only fixed values that stand
in the query itself.

What was fetched stays in the folder `fetched` of the project, so that the same question, or one that needs less, does
not ask the server again. It is as old as its own time says, and goes when the user asks anew or the space runs out.
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import threading
import time
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path

import duckdb
import polars as pl

from . import connections, passwords, planner, remote, sources
from . import data as tables
from .portable import ROW, PipelineError, scan
from .project import (
    ACTOR,
    Progress,
    Store,
    file_lock,
    now,
    read_json,
    replace,
    silent,
    size_words,
    write_json,
)
from .sql_words import _closest, plain_name
from .training import get_split

FOLDER = "fetched"
MOST_KEPT = 5_000_000_000  # bytes of fetched rows in one project; the oldest go first
AT_ONCE = 2  # connections that are read at the same time: each helper may take 1 GB of memory
NOT_YET = "live"  # the code of a question that a database has to be asked for, when nobody pressed Run

_TYPES = {
    "integer": "BIGINT",
    "number": "DOUBLE",
    "exact": "DECIMAL(38, 6)",
    "boolean": "BOOLEAN",
    "date": "DATE",
    "datetime": "TIMESTAMP",
    "moment": "TIMESTAMP",
    "text": "VARCHAR",
}


@dataclass
class Live:
    """Tables of databases, ready for one query."""

    sql: str  # the query over the parts
    views: dict[str, str] = field(default_factory=dict)  # what each part is, as SQL
    files: list[Path] = field(default_factory=list)  # what these read
    sources: list[dict] = field(default_factory=list)  # what each table sent, for the page
    notes: list[str] = field(default_factory=list)
    origins: dict[str, list[str]] = field(default_factory=dict)
    without: list[str] = field(default_factory=list)
    plain_rows: bool = False
    cut: bool = False  # there are more rows than were fetched for a look

    def scope(self) -> str:
        versions = [f", version {s['version']}" if "version" in s else "" for s in self.sources]
        return "; ".join(
            f"{s['connection']}: {s['table']}{version}: "
            f"{s['rows']:,} rows sent, read {s['time'][:16].replace('T', ' ')} UTC"
            for s, version in zip(self.sources, versions, strict=True)
        )


@dataclass
class _Known:
    """A table of a database: where it lies, and its columns by the names they have here."""

    path: tuple[str, ...]  # as the query names it
    connection: str
    server: str
    place: dict
    columns: list[dict]
    key: list[str]
    kept: bool = False  # known from rows that were fetched before, not asked for now

    @property
    def full(self) -> str:
        return f"{self.place['schema']}.{self.place['name']}"

    def __post_init__(self) -> None:
        from .source_helper import called

        self.here = {n: c for c, n in called([c["name"] for c in self.columns if c["target"]]).items()}
        by_name = {c["name"]: c for c in self.columns}
        self.shape = planner.Table(
            {
                n: planner.Column(
                    by_name[c]["target"], tuple(size) if (size := by_name[c].get("size")) else None
                )
                for n, c in self.here.items()
            }
        )


# ---- which tables a query means


def outside(sql: str) -> list[tuple[str, ...]]:
    """The tables of databases that a query names. None when it cannot be read; whoever runs it says why."""
    if "." not in sql:
        return []
    tree = planner.read(sql)
    return [] if tree["error"] else planner.outside(tree)


def connections_in(sql: str) -> list[str]:
    """The connections that a query needs, for their passwords."""
    known = connections.load()
    return list(dict.fromkeys(n for path in outside(sql) if (n := _connection(path, known))))


def _connection(path: tuple[str, ...], known: dict) -> str | None:
    if path[0] in known:
        return path[0]
    found = [n for n in known if n.lower() == path[0].lower()]
    return found[0] if len(found) == 1 else None


def tables_of(store: Store, sql: str) -> list[dict]:
    """The tables of databases in a query as {"connection", "table"}, as far as that can be told without asking."""
    known, out = connections.load(), []
    for path in outside(sql):
        name = _connection(path, known)
        held = name and _description(store, path, name, passwords.source_of(known[name]))
        out.append({"connection": name or path[0], "table": held.full if held else ".".join(path[1:])})
    return out


def _place(connection: dict, path: tuple[str, ...]) -> dict:
    """The schema and name behind `shop.orders`. Without a schema, the usual one of the server counts first."""
    name = connection["name"]
    if len(path) == 3:
        wanted, schema = path[2], path[1]
    else:
        wanted, schema = path[1], None
    found = remote.list_tables(name)["tables"]
    usual = {
        "postgresql": "public",
        "clickhouse": connection.get("database") or "default",
        "influxdb": "iox",
        "oracle": (connection.get("user") or "").upper(),
        "delta": "main",
    }[connection["kind"]]
    if schema is None and "." in wanted and not any(t["name"].lower() == wanted.lower() for t in found):
        schema, wanted = wanted.split(".", 1)

    def fits(told: Callable[[str], str]) -> list[dict]:
        return [
            t
            for t in found
            if told(t["name"]) == told(wanted) and (schema is None or told(t["schema"]) == told(schema))
        ]

    some = fits(str) or fits(str.lower)
    first = [t for t in some if t["schema"] == usual] if schema is None else []
    if len(some := first or some) == 1:
        return {"schema": some[0]["schema"], "name": some[0]["name"]}
    shown = ".".join(path)
    if some:
        raise PipelineError(
            f"{name} has more than one table {wanted}. Write "
            f"{' or '.join(_written(name, t) for t in some[:3])}.",
            "sql",
        )
    close = _closest(wanted, [t["name"] for t in found])
    raise PipelineError(
        f"{name} has no table {shown.split('.', 1)[1]} that this account may read."
        + (f" Did you mean {name}.{close}?" if close else ""),
        "not_found",
    )


def _written(connection: str, table: dict) -> str:
    return ".".join(map(plain_name, (connection, table["schema"], table["name"])))


def _described(store: Store, path: tuple[str, ...], anew: bool) -> _Known:
    known = connections.load()
    name = _connection(path, known)
    if name is None:
        there = f" Connections: {', '.join(known)}." if known else ""
        raise PipelineError(
            f"{'.'.join(path)} is not a table of this project, and there is no connection called {path[0]}.{there}",
            "not_found",
        )
    connection = connections.get(name)
    server = passwords.source_of(connection)
    if not anew and (held := _description(store, path, name, server)):
        return held
    place = _place(connection, path)
    found = remote._helper(connection).ask("columns", 30, table=place)
    if not any(c["target"] for c in found["columns"]):
        raise PipelineError(f"No column of {'.'.join(path)} can be read by this account.", "sql")
    return _Known(path, name, server, place, found["columns"], found.get("key") or [])


# ---- what is kept


def _folder(store: Store) -> Path:
    return store.path / FOLDER


def kept(store: Store) -> list[dict]:
    """What was fetched for queries, newest first."""
    out = []
    for path in _folder(store).glob("*.json"):
        with contextlib.suppress(OSError, ValueError, KeyError):
            one = read_json(path)
            if path.with_suffix(".parquet").is_file():
                out.append({**one, "file": path.with_suffix(".parquet")})
    return sorted(out, key=lambda k: k["time"], reverse=True)


def _description(store: Store, path: tuple[str, ...], name: str, server: str) -> _Known | None:
    asked = [p.lower() for p in path[1:]]
    for one in kept(store):
        if (one["connection"], one["server"]) == (name, server) and one["asked"] == asked:
            return _Known(path, name, server, one["place"], one["table"], one["key"], kept=True)
    return None


def _order(value: str, target: str):
    return Decimal(value) if target in ("integer", "number", "exact") else value


def _implied(old: dict, new: list[dict], target: str) -> bool:
    """Whether rows that meet the conditions `new` always meet `old`."""
    for one in new:
        if one["column"] != old["column"]:
            continue
        if one == old:
            return True
        a, b, x, y = old["op"], one["op"], old.get("value"), one.get("value")
        if a == "not_blank" and b not in ("blank", "!="):
            return True
        if x is None or y is None:
            continue
        values = [_order(v, target) for v in (y if b == "in" else [y])]
        if a == "in" and b in ("in", "="):
            if {*values} <= {_order(v, target) for v in x}:
                return True
        elif a in ("<", "<=", ">", ">=") and b in ("in", "="):
            limit = _order(x, target)
            tests = {"<": limit.__gt__, "<=": limit.__ge__, ">": limit.__lt__, ">=": limit.__le__}
            if all(tests[a](v) for v in values):
                return True
        elif a[0] == b[0] and a[0] in "<>":
            limit, [value] = _order(x, target), values
            inside = value > limit if a[0] == ">" else value < limit
            if inside or (value == limit and (a == b or a.endswith("="))):
                return True
    return False


def _reusable(store: Store, table: _Known, columns: list[str], where: list[dict], limit: int | None):
    """Rows that were fetched before and hold all that is needed now."""
    targets = {c["name"]: c["target"] for c in table.columns}
    for one in kept(store):
        if (one["server"], one["place"]) != (table.server, table.place) or not {*columns} <= {
            *one["columns"]
        }:
            continue
        if one["limit"]:
            if limit and one["limit"] >= limit and one["where"] == where:
                return one
        elif all(_implied(old, where, targets[old["column"]]) for old in one["where"]):
            return one
    return None


def _take(source: Path, to: Path) -> Path:
    """The kept rows in the folder of this query, where nobody deletes them meanwhile."""
    try:
        os.link(source, to)
    except FileNotFoundError:
        raise
    except OSError:  # a disk without links
        shutil.copyfile(source, to)
    return to


def _keep(store: Store, made: Path, about: dict) -> None:
    folder = _folder(store)
    folder.mkdir(exist_ok=True)
    name = uuid.uuid4().hex
    with contextlib.suppress(OSError):  # without space, the query is still answered
        temporary = folder / f"{name}.tmp"
        try:
            _take(made, temporary)
            replace(temporary, folder / f"{name}.parquet")
            write_json(folder / f"{name}.json", about)
        finally:
            temporary.unlink(missing_ok=True)
    with file_lock(folder / ".lock"):
        same, total = set(), 0
        for one in kept(store):
            what = json.dumps(
                [one[k] for k in ("server", "place", "columns", "where", "limit")], sort_keys=True
            )
            total += one["bytes"]
            if what in same or total > MOST_KEPT:
                _forget(one["file"])
                total -= one["bytes"]
            same.add(what)


def _forget(path: Path) -> None:
    with contextlib.suppress(OSError):  # Windows keeps a file that is being read; it goes next time
        path.unlink(missing_ok=True)
        path.with_suffix(".json").unlink(missing_ok=True)


def forget(store: Store, connection: str | None = None) -> dict:
    """Delete rows that were fetched for queries. Nothing else depends on them."""
    gone = [k for k in kept(store) if connection in (None, k["connection"])]
    for one in gone:
        _forget(one["file"])
    return {"freed": sum(k["bytes"] for k in gone)}


# ---- one query


def gather(
    store: Store,
    sql: str,
    folder: Path,
    *,
    shown: int | None = None,
    large: bool = False,
    fresh: bool = False,
    consent: bool = False,
    ask: bool = True,
    again: bool = False,
    progress: Progress = silent,
) -> Live | None:
    """Fetch what a query needs from databases into `folder`. None when it names no table of a connection.

    `shown` is how many rows somebody will look at, when that is all. `large` reads tables above the usual limit, `fresh`
    asks the databases again also for rows that are here, and `consent` says that the user named these tables just now.
    Without `ask` only rows that are here are used, and anything else is the error "live". `again` runs the query of a
    table that a person kept, which an assistant may start as well.
    """
    paths = outside(sql)
    if not paths:
        return None
    if ACTOR.get() and not again:
        raise PipelineError(
            "A query can only read tables of this project here. Copy the table of the database first, with "
            "copy_database_table.",
            "forbidden",
        )
    from .sql import _check

    _check(sql)
    try:
        return _gathered(store, sql, folder, paths, shown, large, fresh, consent, ask, progress, False)
    except _Renew:
        return _gathered(store, sql, folder, paths, shown, large, fresh, consent, ask, progress, True)


class _Renew(Exception):
    """What was known of a table does not fit the query. The table may have changed since."""


def _gathered(store, sql, folder, paths, shown, large, fresh, consent, ask, progress, anew) -> Live:
    if ask:
        progress("Looking at the tables")
    known: dict[tuple[str, ...], _Known] = {}
    for path in paths:
        held = None if anew or fresh else _kept_description(store, path)
        if held is None and not ask:
            raise _not_yet(path)
        known[path] = held or _described(store, path, True)
    for name in dict.fromkeys(k.connection for k in known.values()):
        full = [k.full for k in known.values() if k.connection == name]
        if consent:
            connections.allow(store, name, full)
        connections.require(store, name, full)

    from .sql import _all_columns

    here = {n: c for n, c in _all_columns(store).items() if tuple([n]) not in known}
    tree = planner.read(sql)
    plan = planner.split(sql, {p: k.shape for p, k in known.items()}, here, tree=tree)
    of_part = {name: _of(known, part) for name, part in plan.parts.items()}
    used = _tables_used(store, plan.sql)
    work = folder / "parts"
    work.mkdir(exist_ok=True)
    apart = {
        k.path: _Apart(store, k, used, work / f"hidden{i}.parquet") for i, k in enumerate(known.values())
    }
    try:
        _names_fit(store, sql, plan, of_part, used, folder)
    except PipelineError:
        if any(k.kept for k in known.values()) and ask:
            raise _Renew from None  # maybe a column that is new there
        raise

    live = Live(plan.sql, plain_rows=plan.plain_rows)
    wanted = _wanted(plan, of_part, apart, shown)
    missing = []
    for i, one in enumerate(wanted):
        one.file = work / f"{i}.parquet"
        held = None if fresh else _reusable(store, one.table, one.columns, one.where, one.limit)
        if held:
            with contextlib.suppress(OSError):
                _take(held["file"], one.file)
                one.about = {**held["about"], "time": held["time"], "reused": True}
                one.told = held["notes"]
                one.partly, one.limit = bool(held["limit"]), held["limit"]
        if not one.about:
            missing.append(one)
    if missing and not ask:
        raise _not_yet(missing[0].table.path)
    if missing:
        _fetch(store, missing, large, progress)
    for one in wanted:
        for name in one.parts:
            live.views[name] = _view(one, plan.parts[name], apart[one.table.path])
        live.files.append(one.file)
        live.notes += [n for n in one.told if n not in live.notes]
        mine = plan.parts[one.parts[0]].limit
        full = one.partly and one.about["rows"] >= one.limit
        live.cut = live.cut or (full and bool(shown) and (mine is None or mine > shown))
        live.sources.append(_told(one, plan, apart[one.table.path]))
    for held in apart.values():
        live.files += [held.file] if held.by else []
        live.notes += [n for n in held.notes if n not in live.notes]
        live.without += [w for w in held.without if w not in live.without]
        for sha, splits in held.origins.items():
            live.origins[sha] = splits
    for table in known.values():
        if gone := [c["name"] for c in table.columns if not c["target"]]:
            live.notes.append(
                f"{'.'.join(table.path)}: {', '.join(gone[:10])} {'is' if len(gone) == 1 else 'are'} left out, because "
                "this kind of column can't be read."
            )
    return live


def _kept_description(store: Store, path: tuple[str, ...]) -> _Known | None:
    known = connections.load()
    name = _connection(path, known)
    return _description(store, path, name, passwords.source_of(known[name])) if name else None


def _not_yet(path: tuple[str, ...]) -> PipelineError:
    return PipelineError(
        f"Press Run to ask {path[0]}. Tables of a database are not read while you type.", NOT_YET
    )


def _of(known: dict[tuple[str, ...], _Known], part: planner.Part) -> _Known:
    return next(k for p, k in known.items() if ".".join(p) == part.table)


def _tables_used(store: Store, sql: str) -> list[str]:
    from .sql import _check

    names = store.manifest()["tables"]
    folded = {n.lower(): n for n in names}
    return sorted({n if n in names else folded[n.lower()] for n in _check(sql) if n.lower() in folded})


def _names_fit(store, sql, plan, of_part, used, folder) -> None:
    """Whether the query works at all, tried on empty tables before anything is fetched. A misspelled name then costs
    nothing."""
    from .sql import _bare, session
    from .sql_words import explained

    empty = {}
    for name, part in plan.parts.items():
        shape = of_part[name].shape.columns
        columns = shape if part.columns == [*shape] else {c: shape[c] for c in part.columns}
        chosen = ", ".join(f"NULL::{_type(columns[c])} AS {sources.quoted('postgresql', c)}" for c in columns)
        empty[name] = f"SELECT {chosen} WHERE false"
    room = folder / "names"
    room.mkdir(exist_ok=True)
    try:
        with session(store, used, room, live=Live(plan.sql, empty)) as (connection, _, _):
            try:
                connection.execute(f"EXPLAIN {_bare(plan.sql)}")
            except duckdb.Error as error:
                said = str(error)
                about_names = "not found" in said or "does not exist" in said or "does not have" in said
                guessed = any(c.target == "exact" for t in of_part.values() for c in t.shape.columns.values())
                if about_names or not guessed:
                    from .sql import _all_columns

                    columns = _all_columns(store) | {
                        plan.parts[n].table: [*t.shape.columns] for n, t in of_part.items()
                    }
                    raise explained(error, sql, columns) from error
    finally:
        shutil.rmtree(room, ignore_errors=True)


def _type(column: planner.Column) -> str:
    if column.target == "number" and column.size:
        return f"DECIMAL({column.size[0]}, {column.size[1]})"
    return _TYPES[column.target]


@dataclass
class _Wanted:
    """One request to a server. Several mentions of a table that need the same rows share it."""

    table: _Known
    columns: list[str]  # as they are called there
    where: list[dict]  # the same
    limit: int | None
    parts: list[str]
    spare: int = 0  # rows that may be hidden here, and are asked for on top of the limit
    file: Path | None = None
    about: dict = field(default_factory=dict)
    told: list[str] = field(default_factory=list)
    partly: bool = False


def _wanted(plan, of_part, apart, shown) -> list[_Wanted]:
    out: dict[str, _Wanted] = {}
    for name, part in plan.parts.items():
        table = of_part[name]
        hides = apart[table.path]
        there = lambda c, table=table: table.here[c]  # noqa: E731
        columns = [*map(there, part.columns)]
        columns += [c for c in hides.by if c not in columns]
        where = [{**w, "column": there(w["column"])} for w in part.where]
        limit = part.limit
        if plan.plain_rows and shown:
            limit = min(limit or shown, shown)
        spare = hides.count if limit and hides.by else 0
        same = json.dumps([table.connection, table.place, where, limit], sort_keys=True)
        if same in out:
            out[same].columns += [c for c in columns if c not in out[same].columns]
            out[same].parts.append(name)
        else:
            out[same] = _Wanted(table, columns, where, limit and limit + spare, [name], spare)
    return [*out.values()]


# ---- fetching


def _fetch(store: Store, wanted: list[_Wanted], large: bool, progress: Progress) -> None:
    """Ask all servers, those of different connections at the same time. The first that fails stops the others."""
    by: dict[str, list[_Wanted]] = {}
    for one in wanted:
        by.setdefault(one.table.connection, []).append(one)
    state: dict[str, str] = {}
    talking, over = threading.Lock(), threading.Event()

    def say(name: str, text: str) -> None:
        with talking:
            state[name] = text
            progress(". ".join(state.values()))

    # First how much there is, everywhere, so that nothing is fetched for a question that is refused.
    def each(name: str, work: Callable[[_Wanted], None]) -> None:
        for one in by[name]:
            if over.is_set():
                return
            try:
                work(one)
            except BaseException:
                over.set()
                for other in by:
                    if other != name:
                        remote.stop(other)
                raise

    def together(work: Callable[[_Wanted], None]) -> None:
        with ThreadPoolExecutor(AT_ONCE) as pool:
            jobs = [pool.submit(each, name, work) for name in by]
            failed = [e for j in jobs if (e := j.exception())]
        # When one was stopped because of another, that other one is the reason.
        failed.sort(key=lambda e: getattr(e, "code", "") == "stopped")
        if failed:
            raise failed[0]

    together(lambda one: _measure(one, large))
    free, needed = shutil.disk_usage(store.path).free, sum(2 * (w.about["bytes"] or 0) for w in wanted)
    if free < needed + 2e8:
        raise PipelineError(
            f"This needs about {size_words(int(needed + 2e8))} of free space on this disk, and there are "
            f"{size_words(free)}. Free some space, or ask for fewer rows.",
            "disk",
        )
    together(lambda one: _fetch_one(store, one, large, lambda text: say(one.table.connection, text)))


def _measure(one: _Wanted, large: bool) -> None:
    helper = remote._helper(connections.get(one.table.connection))
    asked = {"table": one.table.place, "columns": one.columns}
    whole = helper.ask("estimate", remote.ESTIMATE, **asked)
    about = helper.ask("estimate", remote.ESTIMATE, **asked, where=one.where) if one.where else whole
    one.about = {"of": whole["rows"], "expected": about["rows"], "bytes": about["bytes"] or 0}
    if one.limit:
        one.about["bytes"] = 0
        return
    rows = about["rows"]
    unknown = rows is None and not one.where
    if not large and (unknown or (rows or 0) > remote.ASK_ROWS or (about["bytes"] or 0) > remote.ASK_BYTES):
        raise _too_large(one, rows, about["bytes"])


def _too_large(one: _Wanted, rows: int | None, size: int | None) -> PipelineError:
    name, table = one.table.connection, ".".join(one.table.path)
    if rows is None:
        says = f"{name} does not say how many rows {table} has, and the query asks for all of them."
    else:
        much = f", {size_words(size)}" if size and size > 5e7 else ""
        says = f"{name} would send about {remote._about(rows)} rows of {table}{much}. That is more than a query reads unasked."
    if not one.where:
        times = [c["name"] for c in one.table.columns if c["target"] in ("date", "datetime", "moment")]
        first = (times or [c["name"] for c in one.table.columns if c["sent"] and c["target"]] or [""])[0]
        value = ">= DATE '2026-01-01'" if times else "= ..."
        says += f" Add a condition that {name} can check, such as WHERE {plain_name(first)} {value}."
    else:
        says += " Choose fewer rows with one more condition."
    details = {"connection": name, "table": one.table.full, "rows": rows, "bytes": size or 0}
    return PipelineError(f"{says} Nothing was read.", "large", [details])


def _fetch_one(store: Store, one: _Wanted, large: bool, say: Callable[[str], None]) -> None:
    helper = remote._helper(connections.get(one.table.connection))
    name, table = one.table.connection, one.table.full

    def told(news: dict) -> None:
        if "arrived" in news:
            say(f"Reading {table} from {name}: {size_words(news['arrived'])}")

    say(f"Asking {name} for {table}")
    begun, limit = time.monotonic(), one.limit
    here = {c: n for n, c in one.table.here.items()}
    while True:
        done = helper.ask(
            "fetch",
            remote.COPY,
            told,
            table=one.table.place,
            to=str(one.file),
            columns=one.columns,
            where=one.where,
            limit=limit,
            seconds=remote.COPY,
            most=None if large else remote.ASK_BYTES,
            named={c: here[c] for c in one.columns},
            sort=False,
        )
        if not limit or done["arrived"] < limit or done["rows"] >= limit:
            break
        limit = None  # some of the first rows did not meet a condition that is only checked here
    one.partly = bool(limit)
    one.told = done["notes"]
    one.about |= {
        "rows": done["arrived"],
        "bytes": one.file.stat().st_size,
        "seconds": round(time.monotonic() - begun, 1),
        "query": done["query"],
        "left": sources.in_words(done["left"]),
        "version": done["version"],
        "table_version": done.get("table_version"),
        "types": done["types"],
        "time": now(),
        "reused": False,
    }
    say(f"{name} sent {done['arrived']:,} rows of {table}")
    _keep(
        store,
        one.file,
        {
            "connection": name,
            "server": one.table.server,
            "place": one.table.place,
            "asked": [p.lower() for p in one.table.path[1:]],
            "table": one.table.columns,
            "key": one.table.key,
            "columns": one.columns,
            "where": one.where,
            "limit": limit,
            "bytes": one.about["bytes"],
            "time": one.about["time"],
            "notes": one.told,
            "about": one.about,
        },
    )


def _told(one: _Wanted, plan: planner.Plan, hides: _Apart) -> dict:
    """What the page says about one table: how much came of how much, and which conditions the server checked."""
    about, table = one.about, one.table
    kept_here = [k for name in one.parts for k in plan.parts[name].kept_here]
    return {
        "connection": table.connection,
        "kind": connections.get(table.connection)["kind"],
        "table": table.full,
        "rows": about["rows"],
        "of": about.get("of"),
        "bytes": about["bytes"],
        "columns": one.columns,
        "all_columns": len(table.columns),
        "sent": sources.in_words(one.where),
        "here": list(dict.fromkeys([*kept_here, *([about["left"]] if about.get("left") else [])])),
        "hidden": hides.count if hides.by else 0,
        "limit": one.limit if one.partly else None,
        "seconds": about["seconds"],
        "time": about["time"],
        "reused": about["reused"],
        "query": about["query"],
        **({} if about.get("table_version") is None else {"version": about["table_version"]}),
    }


def _view(one: _Wanted, part: planner.Part, hides: _Apart) -> str:
    """A part as the query reads it. Times with a zone are in UTC without it, as in a copy."""
    from .source_helper import q
    from .sql import _text

    shape = one.table.shape.columns

    def mine(column: str) -> str:
        return f"r.{q(column)}" + (" AT TIME ZONE 'UTC'" if shape[column].target == "moment" else "")

    chosen = ", ".join(f"{mine(c)} AS {q(c)}" for c in part.columns)
    text = f"SELECT {chosen} FROM read_parquet({_text(one.file)}) r"
    if hides.by:
        here = {c: n for n, c in one.table.here.items()}
        same = " AND ".join(f"h.k{i}::VARCHAR = ({mine(here[c])})::VARCHAR" for i, c in enumerate(hides.by))
        text += f" WHERE NOT EXISTS (SELECT 1 FROM read_parquet({_text(hides.file)}) h WHERE {same})"
    return text


# ---- test rows


class _Apart:
    """What of a table in a database is set aside as test rows in this project, because it was copied from there.

    With a column that names each row, exactly those rows are left out here, too. Without one they cannot be told apart.
    Then the table may be read alone, with a warning, but not joined with its copy or with what was made from it.
    """

    def __init__(self, store: Store, table: _Known, used: list[str], file: Path):
        self.by: list[str] = []  # the columns that name a row, as they are called there
        self.file, self.count = file, 0
        self.notes: list[str] = []
        self.without: list[str] = []
        self.origins: dict[str, list[str]] = {}
        with tables.locked_as_usual():
            self._find(store, table, used)

    def _find(self, store: Store, table: _Known, used: list[str]) -> None:
        behind = {n: set(tables.origins(tables.table_meta(store, n))) for n in store.manifest()["tables"]}
        copies = [n for n in behind if self._is_copy(store, n, table)]
        files = {sha for n in copies for sha in behind[n]}
        self.origins = {sha: [] for sha in files}
        # Tables made from a copy, with test rows of their own: their rows are no rows of the database.
        unclear = [n for n in tables.locks(store.manifest()) if n not in copies and files & behind[n]]
        hidden = []
        for name in copies:
            if lock := tables.lock_of(store, name):
                keys = self._keys(store, name, lock, table)
                if keys is None:
                    unclear.append(name)
                else:
                    hidden.append(keys)
                    self.without.append(f"{keys.height:,} test rows of {name}")
                    self.origins |= dict.fromkeys(behind[name], tables.splits_of(store, name))
        shown = ".".join(table.path)
        if unclear:
            why = (
                f"{shown} holds the rows that are set aside as test rows of {' and '.join(unclear[:3])}, and nothing tells "
                "them apart there"
            )
            if near := [n for n in used if files & behind[n]]:
                raise PipelineError(
                    f"{why}. Together with {near[0]} the answer could show them. Ask only {near[0]}, or only {shown}.",
                    "test_rows",
                )
            self.notes.append(f"{why}. This answer counts them.")
        if hidden:
            rows = pl.concat(hidden).unique()
            rows.write_parquet(self.file)
            self.by, self.count = list(table.key), rows.height
            self.notes.append(f"{shown}: {' and '.join(self.without)} are left out here, too.")

    @staticmethod
    def _is_copy(store: Store, name: str, table: _Known) -> bool:
        made = tables.table_meta(store, name)["source"].get("remote")
        if not made or made["table"] != table.full:
            return False
        server = connections.load().get(made["connection"])
        return made["connection"] == table.connection or (
            server is not None and passwords.source_of(server) == table.server
        )

    @staticmethod
    def _keys(store: Store, name: str, lock: str, table: _Known) -> pl.DataFrame | None:
        """What names each test row of a copy. None when nothing does, or the rows of the copy were deleted."""
        entry = store.table_entry(name)
        snapshot = entry["snapshot"]
        if tables.locks(store.manifest()).get(name) == lock:
            snapshot = get_split(store, lock)["snapshot"]
        meta = tables.snapshot_meta(store, snapshot)
        called = meta["source"]["remote"]
        there = {called.get("named", {}).get(c, c): c for c in called.get("key") or []}
        if not table.key or {*there} != {*table.key}:
            return None
        try:
            rows = scan(tables.source_file(store, snapshot), meta["dialect"])
        except PipelineError:
            return None
        locked = tables._locked_rows(tables.locked_files(store, name, lock))
        keys = [pl.col(there[c]).alias(f"k{i}") for i, c in enumerate(table.key)]
        return rows.join(locked, on=ROW, how="semi").select(keys).collect(engine="streaming")
