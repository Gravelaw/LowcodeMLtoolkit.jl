"""SQL over the tables of a project, run by DuckDB inside this process. Nothing else can be reached.

A query sees each table as the rest of the tool shows it: typed, after its steps, and without the test rows
once a split exists. Three things keep it that way:

- the query is parsed first, and only plain reading is let through (`_check`). DuckDB counts
  `WITH x AS (COPY ... TO 'file') SELECT ...` as a SELECT, so its own statement type is not enough;
- file access is switched off, except for the tables that the query names;
- settings are locked before the query runs, so it cannot switch file access back on.
"""

from __future__ import annotations

import contextlib
import json
import re
import shutil
import tempfile
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING

import duckdb
import polars as pl
import psutil

from . import data as tables
from . import portable as core
from . import renames
from .portable import PipelineError
from .project import ACTOR, Progress, Store, check_name, silent
from .sql_words import explained, unreadable

if TYPE_CHECKING:
    from .across import Live

# Lists of what is allowed, not of what is forbidden: something new in DuckDB is then refused, not let in.
_READING = {"SELECT_NODE", "SET_OPERATION_NODE", "RECURSIVE_CTE_NODE", "CTE_NODE"}
_TABLE_FUNCTIONS = {"range", "generate_series", "unnest"}
_KEPT_TYPES = {
    "boolean",
    "tinyint",
    "smallint",
    "integer",
    "bigint",
    "utinyint",
    "usmallint",
    "uinteger",
    "ubigint",
    "float",
    "double",
    "decimal",
    "varchar",
    "enum",
    "date",
    "timestamp",
    "timestamp_s",
    "timestamp_ms",
    "timestamp_ns",
    "timestamp with time zone",
}
MAX_ROWS = 1000
QUICK = 8.0  # seconds before a query that somebody waits for becomes a job
EXTRA = 2.0  # seconds to find out more about a result that is there already


# ---- for a project


def query(
    store: Store,
    sql: str,
    limit: int = 200,
    large: bool = False,
    fresh: bool = False,
    consent: bool = False,
    progress: Progress = silent,
) -> dict:
    """The first rows of a query over the tables of the project. Nothing is stored.

    It can name tables of connected databases, too, as `shop.public.orders`. Then `across.gather` fetches what is needed,
    and `large`, `fresh` and `consent` are meant for that."""
    limit = min(max(limit, 1), MAX_ROWS)
    with workspace(store) as folder:
        asked = {"large": large, "fresh": fresh, "consent": consent, "progress": progress}
        live = _live(store, sql, Path(folder), shown=limit + 1, **asked)
        if live:
            progress("Working out the result")
        result, notes, scope, names = _run(store, sql, Path(folder), limit + 1, live=live)
        df = pl.read_parquet(result, glob=False)
    more = df.height > limit
    return {
        "columns": df.columns,
        "rows": tables.json_rows(df.head(limit)),
        "more": more,
        "note": scope,
        "notes": notes + _old_notes(store, names),
        "apart": tables.rows_apart(store, names),
        **({"sources": live.sources} if live else {}),
    }


def _live(store: Store, sql: str, folder: Path, **asked) -> Live | None:
    from .across import gather

    return gather(store, sql, folder, **asked)


# Queries that a page waits for, one per project and lane: a newer one stops the one before.
_waiting: dict[str, duckdb.DuckDBPyConnection] = {}
_WAITING = threading.Lock()


def quick(
    store: Store,
    sql: str,
    limit: int = 200,
    more: Callable[[duckdb.DuckDBPyConnection], dict] | None = None,
    lane: str | None = "result",
) -> dict:
    """What `query` gives, at once and in this process, for a page that shows the result while it is made.

    A query that takes too long is stopped with the code "slow"; `query` then runs it as a job. Once the rows are
    there, `total` counts all of them and `more` may look further, as far as a short time allows. Without a `lane`,
    no other query stops this one, only the time.
    """
    limit, me = min(max(limit, 1), MAX_ROWS), f"{store.path} {lane}"
    extra: dict = {}

    @contextmanager
    def within(connection: duckdb.DuckDBPyConnection, seconds: float) -> Iterator[None]:
        timer = threading.Timer(seconds, connection.interrupt)
        timer.start()
        try:
            yield
        finally:
            timer.cancel()

    @contextmanager
    def watched(connection: duckdb.DuckDBPyConnection) -> Iterator[None]:
        with _WAITING:
            if lane and (older := _waiting.get(me)):
                older.interrupt()
            if lane:
                _waiting[me] = connection
        try:
            with within(connection, QUICK):
                yield
            until = time.monotonic() + EXTRA
            counted = None if live and live.cut else lambda c: _count(c, live.sql if live else sql)
            for name, look in (("total", counted), ("more", more)):
                left = until - time.monotonic()
                if look and left > 0:
                    with contextlib.suppress(duckdb.Error), within(connection, left):
                        extra[name] = look(connection)
        finally:
            with _WAITING:
                if _waiting.get(me) is connection:
                    del _waiting[me]

    with workspace(store) as folder:
        live = _live(store, sql, Path(folder), shown=limit + 1, ask=False)
        result, notes, scope, names = _run(store, sql, Path(folder), limit + 1, watched, live)
        df = pl.read_parquet(result, glob=False, memory_map=False)
    return {
        "columns": df.columns,
        "rows": tables.json_rows(df.head(limit)),
        "more": df.height > limit,
        "total": extra.get("total", None if df.height > limit else df.height),
        "note": scope,
        "notes": notes + _old_notes(store, names),
        "apart": tables.rows_apart(store, names),
        **({"sources": live.sources} if live else {}),
        **extra.get("more", {}),
    }


def _old_notes(store: Store, names: list[str]) -> list[str]:
    return [note for name in names for note in tables.outdated_note(store, name)]


def _count(connection: duckdb.DuckDBPyConnection, sql: str) -> int:
    return connection.sql(_bare(sql)).count("*").fetchall()[0][0]


def frame(store: Store, sql: str, large: bool = False, fresh: bool = False) -> pl.DataFrame:
    """The whole result as a polars DataFrame."""
    with workspace(store) as folder:
        live = _live(store, sql, Path(folder), large=large, fresh=fresh, consent=True)
        result = _run(store, sql, Path(folder), live=live)[0]
        return pl.read_parquet(result, glob=False, memory_map=False)


def save_query(
    store: Store,
    sql: str,
    name: str,
    like: str | None = None,
    accept_blanks: bool | list[str] = False,
    own_types: bool | list[str] = False,
    large: bool = False,
    fresh: bool = False,
    consent: bool = False,
    again: bool = False,
    progress: Progress = silent,
) -> dict:
    """Keep the result as a table of the project. It remembers the query and the exact tables it read.

    Saving again under the same name runs the query on today's tables and keeps types, roles and steps. Values that
    no longer fit those types are refused, see `data.import_table`. For tables of databases in the query see `query`;
    `again` is a query that a person kept, and that a pipeline runs once more.
    """
    fits = {"accept_blanks": accept_blanks, "own_types": own_types}
    asked = {"large": large, "fresh": fresh, "consent": consent, "again": again, "progress": progress}
    return keep_result(store, sql, name, like=like, warnings=[TOTALS], fits=fits, asked=asked)


# Added when the project makes models.
TOTALS = (
    "If the query calculates totals, averages or ranks over several rows, a later split cannot undo that: rows to "
    "learn from would then carry information from the test rows."
)


def keep_result(
    store: Store,
    sql: str,
    name: str,
    *,
    like: str | None = None,
    label: str = "",
    options: dict | None = None,
    warnings: list[str] | None = None,
    defaults: dict | None = None,
    came_from: dict[str, tuple[str, str]] | None = None,
    later: list[str] | None = None,
    fits: dict | None = None,
    made: dict[str, dict] | None = None,
    asked: dict | None = None,
) -> dict:
    """What `save_query` does, for any part of the tool that writes its own SQL.

    `options` are remembered beside the query, `warnings` only matter to projects that make models, and
    `defaults` are the types and roles of a table that is new. `came_from` names the table and column behind
    each column, where it may have a new name. `later` are notes on summaries that count later rows, and `fits` says
    what to do with values that do not fit the types from before. `made` says for every column what it was made from, for
    `origin.py`: {"from": [[table, column]], "how": ["average"]}. It is no part of what makes the table the same one.
    `asked` says how tables of databases may be read, see `across.gather`; without it, a query can't name any.
    """
    name = check_name(name, "table name")
    known = store.manifest()["tables"]
    if name in known and "inputs" not in tables.table_meta(store, name)["source"]:
        raise PipelineError(f"'{name}' was imported from a file. Choose another name.", "exists")

    if defaults is None:
        defaults = {"types": {}, "roles": {}}

    def fetch(work: Path) -> tuple[Path, dict]:
        live = _live(store, sql, work, **asked) if asked else None
        result, notes, _, names = _run(store, sql, work, live=live)
        if name in names:
            raise PipelineError(f"The query reads '{name}' itself. Choose another name.", "exists")
        inputs = {n: tables.fingerprint(store, n) for n in names}
        if name in known and (same := _same_rows(store, name, inputs, result)):
            shutil.copyfile(same, result)
        sha, size = core.sha256_file(result), result.stat().st_size
        read = [*names, *(f"{s['connection']}: {s['table']}" for s in live.sources)] if live else names
        meta = tables.new_meta(label or f"SQL on {', '.join(read) or 'no table'}", sha, size, {}, notes)
        meta["source"]["inputs"] = inputs
        meta["source"]["origins"] = _origins(store, names)
        if live:
            meta["source"]["live"] = [{**s, **k} for s, k in zip(live.sources, live.known_as, strict=True)]
            for file, splits in live.origins.items():
                held = meta["source"]["origins"]
                held[file] = sorted({*held[file]} & {*splits}) if file in held else sorted(splits)
        if made:
            meta["source"]["made"] = made
        if without := list(dict.fromkeys([*_without(store, names), *(live.without if live else [])])):
            meta["source"]["without"] = without
        kept = pl.scan_parquet(result, glob=False).collect_schema().names()
        meta["notes"] += _percent_notes(store, names, result, kept, came_from)
        if came_from is None:
            defaults["codes"] = _codes(store, names, result, kept)
            said = [store.table_entry(n).get("titles", {}) for n in names]
            same = {c: {t[c] for t in said if c in t} for c in kept}
            defaults["titles"] = {c: t.pop() for c, t in same.items() if len(t) == 1}
        if mine := _still_found(store, names, kept, came_from or {}):
            meta["source"]["found"] = mine
        if made_up := _guessed(store, names, kept, came_from or {}):
            meta["source"]["guessed"] = made_up
        if store.manifest()["task"] != "analysis" and names:
            meta["notes"] += warnings or []
        meta["notes"] += later or []  # also without models: the project can get another purpose
        return result, meta

    options, names = dict(options or {}), {}
    kind, unsure = next((k for k in ("combine", "reshape") if k in options), None), []
    if kind and made:
        if name in store.manifest()["tables"]:
            meta = tables.table_meta(store, name)
            if was := meta["options"].get(kind):
                unsure = renames.unsure(store, was, meta["source"].get("made") or {})
        stored, names = renames.pass_on(store, name, kind, made, options)
        if stored:
            chosen = ", ".join(f"{quoted(c)} AS {quoted(stored[c])}" for c in made)
            sql = f"SELECT {chosen}\nFROM (\n{_bare(sql).strip()}\n)"
            made = {stored[c]: m | ({"called": c} if stored[c] != c else {}) for c, m in made.items()}
            came_from = {stored[c]: o for c, o in (came_from or {}).items()}
            defaults = defaults and {k: {stored[c]: v for c, v in d.items()} for k, d in defaults.items()}
            if "rules" in options:
                options["rules"] = {stored.get(c, c): r for c, r in options["rules"].items()}
            if "copied" in options:
                options["copied"] = [
                    link | {k: [stored.get(c, c) for c in link[k]] for k in ("by", "columns")}
                    for link in options["copied"]
                ]
    options = {"sql": sql.strip(), **options}
    with tables.made_again(name):
        result = tables.add_table(
            store, name, fetch, like=like, options=options, defaults=defaults, **(fits or {})
        )
    if kind and "named" in options[kind]:
        tables.keep_named(store, name, kind, options[kind]["named"])
    if names:
        tables.set_steps(store, name, [*store.table_entry(name)["steps"], {"op": "rename", "names": names}])
        said = ", ".join(f"{a} is now {b}" for a, b in names.items())
        result["notes"] = [*result.get("notes", []), f"New names from the tables behind it: {said}."]
    if unsure:
        result["notes"] = [
            *result.get("notes", []),
            f"{', '.join(unsure)}: this name belonged to another column before, and this table was saved when the app did "
            "not note which one was meant. The column that has the name today was used. Check that it is the right one.",
        ]
    return result


def _same_rows(store: Store, name: str, inputs: dict[str, str], result: Path) -> Path | None:
    """The stored rows of this table, when the new result only differs from them in the last digits.

    Threads add decimals in another order each time, so an average differs after about 15 digits. That is the same
    table: a new one would throw away the test rows that were set aside, and show them."""
    meta = tables.table_meta(store, name)
    old = store.path / "data" / meta["id"] / meta["file"]
    if meta["source"]["inputs"] != inputs or not old.is_file():
        return None
    before, after = (pl.scan_parquet(p, glob=False) for p in (old, result))
    schema = after.collect_schema()
    if before.collect_schema() != schema:
        return None
    counts = [f.select(pl.len()).collect(engine="streaming").item() for f in (before, after)]
    if counts[0] != counts[1]:
        return None
    both = pl.concat([before, after.rename({c: f"__new {c}" for c in schema})], how="horizontal")
    checks = []
    for column, kind in schema.items():
        a, b = pl.col(column), pl.col(f"__new {column}")
        same = a.eq_missing(b)
        if kind.is_float():
            same = same | ((a - b).abs() <= 1e-9 * pl.max_horizontal(a.abs(), b.abs())).fill_null(False)
        checks.append(same.all().alias(column))
    return old if all(both.select(checks).collect(engine="streaming").row(0)) else None


def _percent_notes(
    store: Store,
    names: list[str],
    result: Path,
    kept: list[str],
    came_from: dict[str, tuple[str, str]] | None,
) -> list[str]:
    """What the import said about columns in percent, for those that came through unchanged. Without `came_from`, a
    column of the same name counts as unchanged when it holds no value that the table has not."""
    out = {}
    for table in names:
        for note in tables.table_meta(store, table)["notes"]:
            if not (found := re.match(r"'(.+)' is in percent:", note)):
                continue
            old = tables.names_now(store, table).get(found[1], found[1])
            for column in kept:
                if came_from is not None:
                    same = came_from.get(column) == (table, old)
                else:
                    same = column == old and _no_new_values(tables.scoped_file(store, table)[0], result, old)
                if same:
                    out.setdefault(column, note.replace(f"'{found[1]}'", f"'{column}'", 1))
    return list(out.values())


def _codes(store: Store, names: list[str], result: Path, kept: list[str]) -> dict[str, dict]:
    """The names for codes of columns that came through unchanged. Two tables that name a column differently say
    nothing about it."""
    out: dict[str, dict] = {}
    for table in names:
        for column, entry in store.table_entry(table).get("codes", {}).items():
            if column in kept and _no_new_values(tables.scoped_file(store, table)[0], result, column, False):
                out[column] = entry if out.get(column, entry) == entry else {}
    return {c: e for c, e in out.items() if e}


def _no_new_values(before: Path, after: Path, column: str, numbers: bool = True) -> bool:
    was, now = (pl.scan_parquet(p, glob=False) for p in (before, after))
    if column not in was.collect_schema() or (numbers and not now.collect_schema()[column].is_numeric()):
        return False
    kind = pl.Float64 if now.collect_schema()[column].is_numeric() else pl.String
    was, now = (f.select(pl.col(column).cast(kind)).drop_nulls().unique() for f in (was, now))
    return now.join(was, on=column, how="anti").select(pl.len()).collect(engine="streaming").item() == 0


def _still_found(
    store: Store, names: list[str], kept: list[str], came_from: dict[str, tuple[str, str]]
) -> dict[str, list[str]]:
    """Groups and scores among the kept columns, with the columns that each was worked out from."""
    out = {}
    for table in names:
        found = tables.found_columns(store, table)
        for column in kept:
            source, name = came_from.get(column, (table, column))
            if source == table and name in found:
                made = found[name]
                out[column] = sorted({*made, *(c for c, (_, old) in came_from.items() if old in made)})
    return out


def _guessed(
    store: Store, names: list[str], kept: list[str], came_from: dict[str, tuple[str, str]]
) -> dict[str, str]:
    """Kept columns whose blanks were filled from all rows of the table they come from, and with what."""
    out = {}
    for table in names:
        filled = tables.guessed(store, table, steps=True)
        for column in kept:
            source, name = came_from.get(column, (table, column))
            if source == table and name in filled:
                out[column] = filled[name]
    return out


def workspace(store: Store) -> tempfile.TemporaryDirectory:
    (store.path / ".tmp").mkdir(exist_ok=True)
    return tempfile.TemporaryDirectory(dir=store.path / ".tmp", ignore_cleanup_errors=True)


def _run(
    store: Store,
    sql: str,
    folder: Path,
    limit: int | None = None,
    watched: Callable[
        [duckdb.DuckDBPyConnection], contextlib.AbstractContextManager
    ] = contextlib.nullcontext,
    live: Live | None = None,
) -> tuple[Path, list[str], str, list[str]]:
    """Run a query into a Parquet file. Returns the file, notes, the rows in scope and the tables it read.

    `watched` is around the work, with the connection that does it. `live` are the tables of databases in it.
    """
    known = store.manifest()["tables"]
    asked, sql = sql, live.sql if live else sql
    wanted = _check(sql, _careful(store))
    folded = {n.lower(): n for n in known}  # SQL does not tell Sales from sales
    names = sorted({n if n in known else folded[n.lower()] for n in wanted if n.lower() in folded})
    with session(store, names, folder, asked, live) as (connection, notes, scope), watched(connection):
        result = write(connection, sql, folder / "source.parquet", limit, notes)
    if live:
        notes = [*live.notes, *notes]
        scope = "; ".join(filter(None, (scope, live.scope())))
    return result, notes, scope, names


@contextmanager
def session(
    store: Store, names: list[str], folder: Path, sql: str = "", live: Live | None = None
) -> Iterator[tuple[duckdb.DuckDBPyConnection, list[str], str]]:
    """A locked connection that sees only these tables, with notes about them and the rows in scope.

    `sql` is the query that somebody wrote, so that a mistake can be pointed out in it. `live` are parts of
    tables of databases, which it can read beside them."""
    if len({n.lower() for n in names}) < len(names):
        raise PipelineError(
            f"SQL cannot tell these tables apart: {', '.join(names)}. Import one under another name."
        )
    notes, scopes, views, closed = [], [], {}, _closed(store)
    for name in names:
        if ACTOR.get():
            tables.wait_for_yes(store, name)
        path, hidden, scope = tables.scoped_file(store, name)
        columns = [*pl.scan_parquet(path, glob=False).collect_schema()]
        views[name] = (path, [*hidden, *(c for c in columns if c in closed and c not in hidden)])
        scopes.append(f"{name}: {scope['note']}")
        columns = [c.lower() for c in columns]
        if len(set(columns)) < len(columns):
            notes.append(
                f"'{name}' has column names that differ only in capitals. SQL adds _1 to the second one."
            )
    notes += _test_row_notes(store, names)
    files = [*(path for path, _ in views.values()), *(live.files if live else [])]
    with _connect(folder, files) as connection:
        for name, (path, hidden) in views.items():
            columns = ", ".join(map(quoted, hidden))
            connection.execute(
                f"CREATE VIEW {quoted(name)} AS SELECT * EXCLUDE ({columns}) FROM read_parquet({_text(path)})"
            )
        if live:
            connection.execute("SET timezone = 'UTC'")  # as the times of copies
            for name, text in live.views.items():
                connection.execute(f"CREATE VIEW {quoted(name)} AS {text}")
        _lock(connection)
        try:
            yield connection, notes, "; ".join(scopes)
        except duckdb.PermissionException as error:
            raise PipelineError(
                "SQL can only read the tables of this project. Import the file first, then query it.",
                "forbidden",
            ) from error
        except duckdb.Error as error:
            careful = _careful(store)
            raise explained(error, sql, _all_columns(store) if sql else None, careful) from error


def _careful(store: Store) -> bool:
    """Whether an AI assistant asks, in a project that sends it no values."""
    from .assistants import settings

    return bool(ACTOR.get()) and settings(store)["send"] != "rows"


def _closed(store: Store) -> set[str]:
    """Columns that do not exist for whoever asks: those that an AI assistant must never receive."""
    if not ACTOR.get():
        return set()
    from .counted import closed

    return closed(store)


def _all_columns(store: Store) -> dict[str, list[str]]:
    """The columns of every table by name, without opening their rows."""
    closed = _closed(store)
    return {
        name: [
            c
            for c in [*tables.table_types(store, name), *tables.derived_columns(store, name)]
            if c not in closed
        ]
        for name in store.manifest()["tables"]
    }


def _origins(store: Store, names: list[str]) -> dict[str, list[str]]:
    """The imported files behind these tables, each with the splits whose test rows were left out."""
    found: dict[str, set[str]] = {}
    for name in names:
        locks = set(tables.splits_of(store, name))
        for sha, left_out in tables.origins(tables.table_meta(store, name)).items():
            splits = set(left_out) | locks
            found[sha] = found[sha] & splits if sha in found else splits
    return {sha: sorted(splits) for sha, splits in found.items()}


def _without(store: Store, names: list[str]) -> list[str]:
    """The test rows that a table made from these does not hold, in words. Its totals would otherwise pass for
    totals of everything."""
    from .training import get_split

    found = []
    for name in names:
        found += tables.table_meta(store, name)["source"].get("without", [])
        if (lock := tables.lock_of(store, name)) and (
            test := tables.test_count(store, name, get_split(store, lock))
        ):
            found.append(f"{test:,} test rows of {name}")
    return list(dict.fromkeys(found))


def _test_row_notes(store: Store, names: list[str]) -> list[str]:
    """The lock covers a table and those with the very same rows. Say so when another one comes from the same file."""
    return [
        f"'{name}' shares a source file with '{other}', so it can show rows that are locked there as test rows."
        for name in names
        if not tables.lock_of(store, name)
        for other in tables.shares_locked(store, name)
    ]


# ---- DuckDB files


def _inside(connection: duckdb.DuckDBPyConnection) -> list[tuple[str, tuple[str, str], int | None, int]]:
    """The tables and views of a DuckDB file: name, place, rows if known, and number of columns."""
    found = connection.execute(
        "SELECT schema_name, table_name, estimated_size, column_count FROM duckdb_tables() WHERE NOT internal "
        "UNION ALL SELECT schema_name, view_name, NULL, column_count FROM duckdb_views() WHERE NOT internal "
        "ORDER BY 1, 2"
    ).fetchall()
    return [(t if s == "main" else f"{s}.{t}", (s, t), rows, columns) for s, t, rows, columns in found]


def tables_inside(source: Path, work: Path) -> list[dict]:
    """What a DuckDB file holds, without reading any rows."""
    try:
        with _connect(work, [], source) as connection:
            _lock(connection)
            return [{"name": n, "rows": rows, "columns": c} for n, _, rows, c in _inside(connection)]
    except duckdb.Error as error:
        raise explained(error, "") from error


def copy_duckdb(
    source: Path, work: Path, sql: str | None, table: str | None = None, limit: int | None = None
) -> tuple[Path, list[str]]:
    """Read one query or table from a DuckDB file, which is opened for reading only. Without either, its only table."""
    from .parts import several

    if sql:
        _check(sql)
    notes: list[str] = []
    try:
        with _connect(work, [], source) as connection:
            _lock(connection)
            if not sql:
                found = _inside(connection)
                places = {name: place for name, place, _, _ in found}
                if not found:
                    raise PipelineError("The database holds no tables.", "empty")
                if table is None and len(found) > 1:
                    raise several([{"name": n, "rows": r, "columns": c} for n, _, r, c in found], "tables")
                if table is not None and table not in places:
                    raise PipelineError(
                        f"No table named '{table}'. Tables: {', '.join(places)}.", "not_found"
                    )
                sql = f"SELECT * FROM {'.'.join(map(quoted, places[table or found[0][0]]))}"
            return write(connection, sql, work / "source.parquet", limit, notes), notes
    except duckdb.Error as error:
        raise explained(error, sql or "") from error


# ---- one query


def _connect(folder: Path, readable: list[Path], database: Path | None = None) -> duckdb.DuckDBPyConnection:
    connection = duckdb.connect(str(database or ":memory:"), read_only=database is not None)
    output = folder / "out"
    output.mkdir()
    # Beyond this DuckDB continues on disk. Background jobs are stopped at 75% of the memory.
    memory = int(psutil.virtual_memory().total * 0.5 / 2**20)
    for setting in (
        "python_enable_replacements = false",  # otherwise a query could read variables of this program
        "autoinstall_known_extensions = false",
        "autoload_known_extensions = false",
        f"memory_limit = '{memory}MiB'",
        f"temp_directory = {_text(folder / 'spill')}",
        f"allowed_paths = [{', '.join(map(_text, readable))}]",
        f"allowed_directories = [{_text(output)}]",
    ):
        connection.execute(f"SET {setting}")
    return connection


def _lock(connection: duckdb.DuckDBPyConnection) -> None:
    connection.execute("SET enable_external_access = false")
    connection.execute("SET lock_configuration = true")


def syntax(sql: str) -> dict:
    """The query as DuckDB reads it: a tree. With `error` if it cannot be read."""
    with duckdb.connect(":memory:") as parser:
        return json.loads(parser.execute("SELECT json_serialize_sql(?::VARCHAR)", [sql]).fetchall()[0][0])


def _check(sql: str, careful: bool = False) -> set[str]:
    """Refuse everything but one reading query. Returns the table names in it, also names it defines itself. With
    `careful` it may not write values into the text of an error either."""
    if not sql.strip():
        raise PipelineError("Write a query first, such as SELECT * FROM my_table.")
    parsed = syntax(sql)
    only = "Only one query that reads rows can run here: SELECT, or WITH followed by SELECT."
    if parsed["error"]:
        if parsed.get("error_type") == "parser":
            raise unreadable(sql, parsed["error_message"], int(parsed.get("position", 0)))
        hint = " A PIVOT needs its values listed: PIVOT t ON month IN ('jan', 'feb') USING sum(x)."
        raise PipelineError(only + (hint if "pivot" in sql.lower() else ""), "sql")
    if len(parsed["statements"]) != 1:
        raise PipelineError(only, "sql")
    names: set[str] = set()

    def walk(node) -> None:
        if isinstance(node, list):
            for item in node:
                walk(item)
        elif isinstance(node, dict):
            kind = node.get("type")
            if isinstance(kind, str) and kind.endswith("_NODE") and kind not in _READING:
                raise PipelineError(only, "sql")
            if kind == "TABLE_FUNCTION":
                function = node["function"]["function_name"].lower()
                if function not in _TABLE_FUNCTIONS:
                    raise PipelineError(
                        f"{function}() is not available here. SQL reads the tables of this project; "
                        "import a file first, then query it.",
                        "forbidden",
                    )
            if careful and str(node.get("function_name")).lower() == "error":
                raise PipelineError("error() is not available here.", "forbidden")
            if kind == "BASE_TABLE" and not is_elsewhere(node):
                names.add(node["table_name"])
            for item in node.values():
                walk(item)

    walk(parsed["statements"])
    return names


def is_elsewhere(node: dict) -> bool:
    """Whether a mention of a table means one of a database, such as shop.orders."""
    from .planner import OWN

    places = [p.lower() for p in (node.get("catalog_name"), node.get("schema_name")) if p]
    return bool(places) and places[0] not in OWN


def columns_read(
    sql: str, columns: list[str], known: set[str], targets: set[str] = frozenset()
) -> dict[str, set[str]]:
    """For the columns of a query, the names of the columns that they were computed from, in small letters. `known`
    are those of the tables that it reads. If the query is more than one plain SELECT, each column counts as computed
    from everything that is named anywhere in it: under the name of one column can be the values of another.

    What chooses the rows counts for every column, because a blank then tells as much as a value. Only that one of the
    `targets` has a value at all says nothing about it."""
    with duckdb.connect(":memory:") as parser:
        parsed = json.loads(parser.execute("SELECT json_serialize_sql(?::VARCHAR)", [sql]).fetchall()[0][0])
    if parsed["error"] or len(parsed["statements"]) != 1:
        return dict.fromkeys(columns, known)
    query = parsed["statements"][0]["node"]

    def found(node) -> list[dict]:
        nodes = node if isinstance(node, list) else list(node.values()) if isinstance(node, dict) else []
        own = [node] if isinstance(node, dict) and "type" in node else []
        return own + [f for item in nodes for f in found(item)]

    parts = found(query)
    counts = [n for n in parts if n.get("function_name") in ("count", "count_star")]
    rows = {id(star) for n in counts for star in found(n["arguments"]) if star.get("class") == "STAR"}
    # A join can also find its rows by the values of a column, so its conditions tell something about all columns.
    joins = {str(c).lower() for n in parts for c in n.get("using_columns") or []} & known
    new = {n["alias"].lower() for n in parts if n.get("class") and n.get("alias")}
    anything = joins
    for part in parts:
        kind, called = part.get("class"), [n.lower() for n in part.get("column_names") or []]
        if (
            (kind in ("STAR", "POSITIONAL_REFERENCE") and id(part) not in rows)
            or part.get("column_name_alias")
            or part.get("ref_type") == "NATURAL"
        ):
            anything = known
        elif kind == "COLUMN_REF":  # a name that nobody gave can be a whole row
            anything = anything | ({*called} & known if {*called} & {*known, *new} else known)
    everything = dict.fromkeys(columns, anything)
    hard = {"SUBQUERY", "TABLE_FUNCTION", "PIVOT", "EXPRESSION_LIST", "SHOW_REF"}
    if (
        query["type"] != "SELECT_NODE"
        or query["cte_map"]["map"]
        or any(
            n["type"] in hard or n.get("column_name_alias") or n.get("ref_type") == "NATURAL" for n in parts
        )
    ):
        return everything

    def names(node) -> set[str] | None:
        """None: something in it cannot be told."""
        out: set[str] = set()
        for part in found(node):
            kind = part.get("class")
            if kind in ("STAR", "POSITIONAL_REFERENCE", "LAMBDA") and id(part) not in rows:
                return None
            if kind == "COLUMN_REF":
                name = next(
                    (n.lower() for n in part["column_names"][::-1] if n.lower() in {*known, *said}), None
                )
                if name is None:
                    return None
                out |= said.get(name, set()) | ({name} & known)
        return out

    said: dict[str, set[str]] = {}  # new names, which a later column of the same query can use
    every, plain = False, {}
    for item in query["select_list"]:
        if item["class"] == "STAR":
            if item.get("columns") or item.get("replace_list") or item.get("rename_list") or item.get("expr"):
                return everything
            every = True
            continue
        name = (item["alias"] or (item["column_names"][-1] if item["class"] == "COLUMN_REF" else "")).lower()
        read = names(item)
        if read is None or not name:
            continue
        said[name] = plain[name] = read | said.get(name, set())

    def told(condition: dict | None) -> list:
        """The parts of a condition, without those that only ask for rows with a target."""
        if condition and condition["type"] == "CONJUNCTION_AND":
            return [c for child in condition["children"] for c in told(child)]
        if condition and condition["type"] == "OPERATOR_IS_NOT_NULL":
            column = condition["children"][0]
            if column.get("class") == "COLUMN_REF" and column["column_names"][-1].lower() in targets - {
                *said
            }:
                return []
        return [condition]

    rest = {k: v for k, v in query.items() if k not in ("select_list", "modifiers", "where_clause")}
    chosen = [rest, told(query["where_clause"])]
    # An order chooses rows only together with a limit, or with one row for each value.
    if any(m["type"].startswith("LIMIT") or m.get("distinct_on_targets") for m in query["modifiers"]):
        orders = [o["expression"] for m in query["modifiers"] for o in m.get("orders") or []]
        if any(o["class"] == "CONSTANT" for o in orders):  # the number of a column
            return everything
        chosen.append(query["modifiers"])
    matched = names(chosen)
    if matched is None:
        return everything
    matched |= joins
    out = {}
    for column in columns:
        name = column.lower()
        if name in plain:
            out[column] = matched | plain[name] | ({name} if every and name in known else set())
        elif every and name in known:
            out[column] = matched | {name}
        else:
            out[column] = anything
    return out


def write(
    connection: duckdb.DuckDBPyConnection, sql: str, target: Path, limit: int | None, notes: list[str]
) -> Path:
    """Write the result as Parquet, in types that the rest of the tool can hold."""
    result = connection.sql(_bare(sql))
    names = tables.column_names(result.columns, notes)
    columns = []
    for position, (name, kind) in enumerate(zip(names, result.types, strict=True), 1):
        value = f"#{position}"
        if kind.id in ("hugeint", "uhugeint"):  # every sum of whole numbers; too large a total is an error
            value = f"CAST({value} AS BIGINT)"
        elif kind.id not in _KEPT_TYPES:
            value = f"CAST({value} AS VARCHAR)"
        columns.append(f"{value} AS {quoted(name)}")
    result = result.project(", ".join(columns))
    if limit is not None:
        result = result.limit(limit)
    written = target.parent / "out" / target.name
    result.write_parquet(str(written))
    written.replace(target)
    return target


def _bare(sql: str) -> str:
    """The one statement without its closing semicolon and what follows, because DuckDB puts it inside another."""
    text = sql.encode()
    ends = (at for at, _ in duckdb.tokenize(sql) if text[at : at + 1] == b";")
    return text[: next(ends, len(text))].decode() + "\n"


def quoted(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _text(value: Path) -> str:
    return "'" + value.as_posix().replace("'", "''") + "'"
