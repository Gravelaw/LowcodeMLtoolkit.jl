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

import duckdb
import polars as pl
import psutil

from . import data as tables
from . import renames, store_files
from .portable import PipelineError
from .portable_sources import as_text as _text
from .portable_sources import plain_types, quoted
from .project import ACTOR, Store, check_name
from .sql_words import explained, unreadable

# Lists of what is allowed, not of what is forbidden: something new in DuckDB is then refused, not let in.
_READING = {"SELECT_NODE", "SET_OPERATION_NODE", "RECURSIVE_CTE_NODE", "CTE_NODE"}
_TABLE_FUNCTIONS = {"range", "generate_series", "unnest"}
MAX_ROWS = 1000
QUICK = 8.0  # seconds before a query that somebody waits for becomes a job
EXTRA = 2.0  # seconds to find out more about a result that is there already


# ---- for a project


def query(store: Store, sql: str, limit: int = 200) -> dict:
    """The first rows of a query over the tables of the project. Nothing is stored."""
    limit = min(max(limit, 1), MAX_ROWS)
    with workspace(store) as folder:
        result, notes, scope, names = _run(store, sql, Path(folder), limit + 1)
        df = store_files.read(result)
    return {
        "columns": df.columns,
        "rows": tables.json_rows(df.head(limit)),
        "more": df.height > limit,
        "note": scope,
        "notes": notes + _old_notes(store, names),
        "apart": tables.rows_apart(store, names),
    }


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
            for name, look in (("total", lambda c: _count(c, sql)), ("more", more)):
                left = until - time.monotonic()
                if look and left > 0:
                    with contextlib.suppress(duckdb.Error), within(connection, left):
                        extra[name] = look(connection)
        finally:
            with _WAITING:
                if _waiting.get(me) is connection:
                    del _waiting[me]

    with workspace(store) as folder:
        result, notes, scope, names = _run(store, sql, Path(folder), limit + 1, watched)
        df = pl.read_parquet(result, glob=False, memory_map=False)
    return {
        "columns": df.columns,
        "rows": tables.json_rows(df.head(limit)),
        "more": df.height > limit,
        "total": extra.get("total", None if df.height > limit else df.height),
        "note": scope,
        "notes": notes + _old_notes(store, names),
        "apart": tables.rows_apart(store, names),
        **extra.get("more", {}),
    }


def _old_notes(store: Store, names: list[str]) -> list[str]:
    return [note for name in names for note in tables.outdated_note(store, name)]


def _count(connection: duckdb.DuckDBPyConnection, sql: str) -> int:
    return connection.sql(_bare(sql)).count("*").fetchall()[0][0]


def frame(store: Store, sql: str) -> pl.DataFrame:
    """The whole result as a polars DataFrame."""
    with workspace(store) as folder:
        return pl.read_parquet(_run(store, sql, Path(folder))[0], glob=False, memory_map=False)


def save_query(
    store: Store,
    sql: str,
    name: str,
    like: str | None = None,
    accept_blanks: bool | list[str] = False,
    own_types: bool | list[str] = False,
) -> dict:
    """Keep the result as a table of the project. It remembers the query and the exact tables it read.

    Saving again under the same name runs the query on today's tables and keeps types, roles and steps. Values that
    no longer fit those types are refused, see `data.import_table`.
    """
    fits = {"accept_blanks": accept_blanks, "own_types": own_types}
    return keep_result(store, sql, name, like=like, warnings=[TOTALS], fits=fits)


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
) -> dict:
    """What `save_query` does, for any part of the tool that writes its own SQL.

    `options` are remembered beside the query, `warnings` only matter to projects that make models, and
    `defaults` are the types and roles of a table that is new. `came_from` names the table and column behind
    each column, where it may have a new name. `later` are notes on summaries that count later rows, and `fits` says
    what to do with values that do not fit the types from before. `made` says for every column what it was made from, for
    `origin.py`: {"from": [[table, column]], "how": ["average"]}. It is no part of what makes the table the same one.
    """
    name = check_name(name, "table name")
    known = store.manifest()["tables"]
    if name in known and "inputs" not in tables.table_meta(store, name)["source"]:
        raise PipelineError(f"'{name}' was imported from a file. Choose another name.", "exists")

    if defaults is None:
        defaults = {"types": {}, "roles": {}}

    def fetch(work: Path) -> tuple[Path, dict]:
        result, notes, _, names = _run(store, sql, work)
        if name in names:
            raise PipelineError(f"The query reads '{name}' itself. Choose another name.", "exists")
        inputs = {n: tables.fingerprint(store, n) for n in names}
        if name in known and (same := _same_rows(store, name, inputs, result)):
            result.unlink()
            result, before = work / same.name, tables.table_meta(store, name)["source"]
            shutil.copyfile(same, result)
            sha, size = before["sha256"], before["bytes"]
        else:
            sha, size = store_files.rows_sha256(result), result.stat().st_size
        meta = tables.new_meta(label or f"SQL on {', '.join(names) or 'no table'}", sha, size, {}, notes)
        meta["source"]["inputs"] = inputs
        meta["source"]["origins"] = _origins(store, names)
        if made:
            meta["source"]["made"] = made
        if without := _without(store, names):
            meta["source"]["without"] = without
        kept = store_files.scan(result).collect_schema().names()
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
    old = store_files.find(store.path / "data" / meta["id"] / "source")
    if meta["source"]["inputs"] != inputs or not old or tables.is_damaged(old, meta):
        return None
    before, after = (store_files.scan(p) for p in (old, result))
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
    was, now = (store_files.scan(p) for p in (before, after))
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
) -> tuple[Path, list[str], str, list[str]]:
    """Run a query into a Parquet file. Returns the file, notes, the rows in scope and the tables it read.

    `watched` is around the work, with the connection that does it.
    """
    known = store.manifest()["tables"]
    wanted = _check(sql, _careful(store), inside=True)
    folded = {n.lower(): n for n in known}  # SQL does not tell Sales from sales
    names = sorted({n if n in known else folded[n.lower()] for n in wanted if n.lower() in folded})
    with session(store, names, folder, sql) as (connection, notes, scope), watched(connection):
        result = write(connection, sql, folder / "source.parquet", limit, notes)
    return result, notes, scope, names


@contextmanager
def session(
    store: Store, names: list[str], folder: Path, sql: str = ""
) -> Iterator[tuple[duckdb.DuckDBPyConnection, list[str], str]]:
    """A locked connection that sees only these tables, with notes about them and the rows in scope.

    `sql` is the query that somebody wrote, so that a mistake can be pointed out in it."""
    if len({n.lower() for n in names}) < len(names):
        raise PipelineError(
            f"SQL cannot tell these tables apart: {', '.join(names)}. Import one under another name."
        )
    notes, scopes, views, closed = [], [], {}, _closed(store)
    for name in names:
        if ACTOR.get():
            tables.wait_for_yes(store, name)
        path, hidden, scope = tables.scoped_file(store, name)
        columns = [*store_files.scan(path).collect_schema()]
        views[name] = (path, [*hidden, *(c for c in columns if c in closed and c not in hidden)])
        scopes.append(f"{name}: {scope['note']}")
        columns = [c.lower() for c in columns]
        if len(set(columns)) < len(columns):
            notes.append(
                f"'{name}' has column names that differ only in capitals. SQL adds _1 to the second one."
            )
    notes += _test_row_notes(store, names)
    with _connect(folder, [path for path, _ in views.values()]) as connection:
        for name, (path, hidden) in views.items():
            rows = store_files.query_of(connection, path, hidden)
            connection.execute(f"CREATE VIEW {quoted(name)} AS {rows}")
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
    if log := store_files.change_log(source):
        raise PipelineError(
            f"Another program has changes to this database that are not in it yet, in {log.name}. Close the program that "
            "uses it first, then add the file again.",
            "file_open",
        )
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
    # Not afterwards: opening a file can already ask for an extension, and DuckDB would fetch it from the internet.
    offline = {"autoinstall_known_extensions": False, "autoload_known_extensions": False}
    connection = duckdb.connect(str(database or ":memory:"), read_only=database is not None, config=offline)
    output = folder / "out"
    output.mkdir()
    # Beyond this DuckDB continues on disk. Background jobs are stopped at 75% of the memory.
    memory = int(psutil.virtual_memory().total * 0.5 / 2**20)
    for setting in (
        "python_enable_replacements = false",  # otherwise a query could read variables of this program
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


def _check(sql: str, careful: bool = False, inside: bool = False) -> set[str]:
    """Refuse everything but one reading query. Returns the table names in it, also names it defines itself. With
    `careful` it may not write values into the text of an error either.

    `inside` a project, tables have one name. With a database in front, a query could reach the file behind a table and
    see its hidden columns."""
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
            if kind == "BASE_TABLE":
                place = [node.get("catalog_name") or "memory", node.get("schema_name") or "main"]
                if inside and [p.lower() for p in place] != ["memory", "main"]:
                    raise PipelineError(
                        f"Write the name of a table alone, without '{node.get('catalog_name') or node['schema_name']}.' "
                        "in front. SQL reads the tables of this project.",
                        "forbidden",
                    )
                names.add(node["table_name"])
            for item in node.values():
                walk(item)

    walk(parsed["statements"])
    return names


def _tree(sql: str) -> dict:
    """`syntax`, with `b.to_json()` as `to_json(b)`: what stands before a function is read by it."""

    def turned(node):
        if isinstance(node, list):
            return [turned(n) for n in node]
        if not isinstance(node, dict):
            return node
        node = {k: turned(v) for k, v in node.items()}
        before = [n for n in (node.get("catalog"), node.get("schema")) if n]
        if node.get("class") == "FUNCTION" and before and before[-1].lower() not in ("main", "pg_catalog"):
            ref = {"class": "COLUMN_REF", "type": "COLUMN_REF", "alias": "", "column_names": before}
            node["arguments"] = [{"name": "", "expression": ref}, *node["arguments"]]
        return node

    return turned(syntax(sql))


def columns_read(
    sql: str, columns: list[str], known: set[str], targets: set[str] = frozenset()
) -> dict[str, set[str]]:
    """For the columns of a query, the names of the columns that they were computed from, in small letters. `known`
    are those of the tables that it reads. If the query is more than one plain SELECT, each column counts as computed
    from everything that is named anywhere in it: under the name of one column can be the values of another.

    What chooses the rows counts for every column, because a blank then tells as much as a value. Only that one of the
    `targets` has a value at all says nothing about it."""
    parsed = _tree(sql)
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
    called = {(n["alias"] or n["table_name"]).lower() for n in parts if n["type"] == "BASE_TABLE"} - known
    for part in counts:  # count(b) reads no value of b
        if not part["distinct"]:
            args = [a["expression"] for a in part["arguments"]]
            rows |= {
                id(a) for a in args if a["class"] == "COLUMN_REF" and a["column_names"][-1].lower() in called
            }
    for part in parts:
        if part.get("subquery_type") == "EXISTS":  # what it selects does not matter
            rows |= {id(n) for n in found(part["subquery"]["node"].get("select_list"))}
        if part.get("class") == "LAMBDA":  # its own names are no columns
            own = {
                n["column_names"][-1].lower() for n in found(part["lhs"]) if n.get("class") == "COLUMN_REF"
            }
            rows |= {
                id(n)
                for n in found(part)
                if n.get("class") == "COLUMN_REF" and n["column_names"][0].lower() in own
            }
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
        elif kind == "COLUMN_REF" and id(part) not in rows:  # a name that nobody gave can be a whole row
            anything = anything | ({*called} & known if {*called} & {*known, *new} else known)
    everything = dict.fromkeys(columns, anything)
    hard = {"SUBQUERY", "TABLE_FUNCTION", "PIVOT", "EXPRESSION_LIST", "SHOW_REF"}
    if (
        query["type"] != "SELECT_NODE"
        or query["cte_map"]["map"]
        or any(
            not isinstance(n["type"], str)
            or n["type"] in hard
            or n.get("column_name_alias")
            or n.get("ref_type") == "NATURAL"
            for n in parts
        )
    ):
        return everything

    def names(node) -> set[str] | None:
        """None: something in it cannot be told."""
        out: set[str] = set()
        for part in found(node):
            kind = part.get("class")
            if kind in ("STAR", "POSITIONAL_REFERENCE") and id(part) not in rows:
                return None
            if kind == "COLUMN_REF" and id(part) not in rows:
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


def rows_behind(
    sql: str, columns: list[str], tables: dict[str, list[str]]
) -> dict[str, tuple[tuple[str, str] | None, list[tuple[str, str, set[str]]]]] | None:
    """For the columns of a query that is one plain SELECT, from which rows of its `tables` the values come. First the
    table and column that it was taken from as it is, also as another type, or None. Then each column that it was made
    from, with its table and those columns of the result that belong to the same row, so that one of them can be its
    date. For a total, those are the columns of GROUP BY. A window has none. None: the query is more than that."""
    parsed = _tree(sql)
    with duckdb.connect(":memory:") as parser:
        totals = {
            n
            for (n,) in parser.execute(
                "SELECT DISTINCT function_name FROM duckdb_functions() WHERE function_type = 'aggregate'"
            ).fetchall()
        }
    if parsed["error"] or len(parsed["statements"]) != 1:
        return None
    query = parsed["statements"][0]["node"]
    if query["type"] != "SELECT_NODE" or query["cte_map"]["map"]:
        return None
    named = {n.lower(): n for n in tables}
    has = {n: {c.lower() for c in tables[n]} for n in tables}
    of: dict[
        str, str
    ] = {}  # the table behind each name that the query uses for one. A table can be there twice
    equal: list[set[tuple[str, str]]] = []  # columns that hold the same in each row, as a join asked for it

    def found(ref: dict) -> list[tuple[str, str]]:
        """The columns that a name stands for: several only if a join made them one."""
        *before, name = (n.lower() for n in ref["column_names"])
        among = [a for a in before[-1:] if a in of] if before else list(of)
        return [(a, name) for a in among if name in has[of[a]]]

    def same(*refs: tuple[str, str]) -> None:
        touched = [e for e in equal if e & {*refs}]
        equal[:] = [e for e in equal if e not in touched] + [{*refs}.union(*touched)]

    def asked(condition: dict | None) -> None:
        if condition and condition["type"] == "CONJUNCTION_AND":
            for child in condition["children"]:
                asked(child)
        elif condition and condition["type"] == "COMPARE_EQUAL":
            sides = [plain(condition[k]) for k in ("left", "right")]
            if all(sides):
                same(*sides)

    def join(part: dict) -> bool:
        if part["type"] == "BASE_TABLE" and part["table_name"].lower() in named:
            of[(part["alias"] or part["table_name"]).lower()] = named[part["table_name"].lower()]
            return True
        if part["type"] != "JOIN" or not (join(part["left"]) and join(part["right"])):
            return False
        for column in part["using_columns"]:
            same(*[(a, column.lower()) for a in of if column.lower() in has[of[a]]])
        return True

    def plain(item: dict) -> tuple[str, str] | None:
        """The column that a value is, also as another type or as its day."""
        while item["class"] == "CAST" or (
            item["class"] == "FUNCTION"
            and item["function_name"].lower() == "date_trunc"
            and "'day'" in json.dumps(item["arguments"][0]).lower().replace('"', "'")
        ):
            item = item["child"] if item["class"] == "CAST" else item["arguments"][1].get("expression")
        if item["class"] != "COLUMN_REF":
            return None
        if refs := found(item):
            return refs[0]
        return said[item["column_names"][-1].lower()][0] if item["column_names"][-1].lower() in said else None

    def among(name: str, before: list[str], inner: tuple) -> list | None:
        """The columns that a name inside of a subquery or a list expression stands for. None: it is from outside."""
        for scope in reversed(inner):
            if isinstance(scope, set):  # the names that a list expression gives to its items
                if (before or [name])[0] in scope:
                    return []
                continue
            tables = [scope[a] for a in (before[-1:] if before else scope) if a in scope]
            if hits := [(("", t), name, "window") for t in tables if name in has[t]]:
                return hits[:1]
            if not before and name in scope:
                return [(("", scope[name]), c, "window") for c in sorted(has[scope[name]])]
        return None

    def bases(part) -> dict[str, str]:
        """The tables of a FROM, by the names that they have in it."""
        if part["type"] == "JOIN":
            return bases(part["left"]) | bases(part["right"])
        table = named.get(part.get("table_name", "").lower()) if part["type"] == "BASE_TABLE" else None
        return {(part["alias"] or part["table_name"]).lower(): table} if table else {}

    def read(node, how: str = "row", inner: tuple = ()) -> list[tuple[str | tuple, str, str]]:
        """The columns in an expression, each with whether a value of its own row, a total or a window reads it. A
        subquery can read any row, like a window. Its tables come as ("", table). A name that cannot be placed is left
        out: the origin of such a column says that it cannot be followed."""
        if isinstance(node, list):
            return [r for n in node for r in read(n, how, inner)]
        if not isinstance(node, dict):
            return []
        kind = node.get("class")
        if kind == "COLUMN_REF":
            *before, name = (n.lower() for n in node["column_names"])
            if (hits := among(name, before, inner)) is not None:
                return hits
            if refs := found(node):
                return [(*r, how) for r in refs[:1]]
            if name in of:  # a whole row, so every column
                return [(name, c, how) for c in sorted(has[of[name]])]
            return [(a, c, max(h, how, key=order.index)) for a, c, h in said.get(name, (None, []))[1]]
        if kind in ("STAR", "POSITIONAL_REFERENCE"):
            tables = next((s for s in reversed(inner) if isinstance(s, dict)), None)
            asked_for = [node["relation_name"].lower()] if node.get("relation_name") else tables or of
            if tables is not None:
                return [
                    (("", tables[a]), c, "window")
                    for a in asked_for
                    if a in tables
                    for c in sorted(has[tables[a]])
                ]
            return [(a, c, how) for a in asked_for if a in of for c in sorted(has[of[a]])]
        if kind == "LAMBDA":
            own = {n[-1].lower() for n in refs_in(node["lhs"])}
            return read(node["expr"], how, (*inner, own))
        if kind == "SUBQUERY" and node["subquery_type"] == "EXISTS":  # what it selects does not matter
            select = {**node["subquery"]["node"], "select_list": []}
            node = {**node, "subquery": {**node["subquery"], "node": select}}
        if node.get("type") == "SELECT_NODE":
            inner = (*inner, bases(node["from_table"]))
        if (
            kind == "FUNCTION"
            and node["function_name"].lower() in ("count", "count_star")
            and not node["distinct"]
        ):
            rows = {*of}.union(*(s for s in inner if isinstance(s, dict)))
            args = [a["expression"] for a in node["arguments"]]
            args = [  # count(*) and count(b) read no value
                a
                for a in args
                if a["class"] != "STAR"
                and not (
                    a["class"] == "COLUMN_REF" and a["column_names"][-1].lower() in rows and not found(a)
                )
            ]
            node = {**node, "arguments": args}
        if kind == "WINDOW":
            how = "window"
        elif kind == "FUNCTION" and node["function_name"].lower() in totals:
            how = max("total", how, key=order.index)
        return [r for n in node.values() for r in read(n, how, inner)]

    def refs_in(node) -> list[list[str]]:
        nodes = node if isinstance(node, list) else list(node.values()) if isinstance(node, dict) else []
        own = [node["column_names"]] if isinstance(node, dict) and node.get("class") == "COLUMN_REF" else []
        return own + [f for n in nodes for f in refs_in(n)]

    order, said = ["row", "total", "window"], {}
    if not join(query["from_table"]):
        return None
    conditions = [query["where_clause"]]
    parts = [query["from_table"]]
    while parts:
        if (part := parts.pop())["type"] == "JOIN":
            conditions.append(part["condition"])
            parts += [part["left"], part["right"]]
    for condition in conditions:
        asked(condition)
    out: dict[str, tuple] = {}
    stars = []
    for item in query["select_list"]:
        if item["class"] == "STAR":
            stars += [item["relation_name"].lower()] if item["relation_name"] else list(of)
            continue
        name = (item["alias"] or (item["column_names"][-1] if item["class"] == "COLUMN_REF" else "")).lower()
        if name:
            said[name] = out[name] = (plain(item), read(item))
    for column in (c.lower() for c in columns):
        if column not in out and (one := next(((a, column) for a in stars if column in has[of[a]]), None)):
            out[column] = (one, [(*one, "row")])
    keys = []
    for key in query["group_expressions"]:
        if key["class"] == "CONSTANT":  # the number of a column
            place = str((key.get("literal") or {}).get("text") or (key.get("value") or {}).get("value"))
            key = query["select_list"][int(place) - 1] if place.isdigit() else key
        keys.append(plain(key))
    if query["aggregate_handling"] == "FORCE_AGGREGATES":  # GROUP BY ALL
        keys = [one for one, uses in out.values() if one and all(how == "row" for *_, how in uses)]

    def alike(one: tuple[str, str]) -> set[tuple[str, str]]:
        return next((e for e in equal if one in e), {one})

    def beside(table: str, how: str) -> set[str]:
        """The columns of the result that a value of this table has beside it, in its own row or in all of a total."""
        return {
            c
            for c, (one, _) in out.items()
            if one
            and how != "window"
            and any(a == table for a, _ in alike(one))
            and (how == "row" or alike(one) & {k for k in keys if k})
        }

    written = {c.lower(): c for c in columns}
    return {
        c: (
            one and (of[one[0]], one[1]),
            [
                (
                    a[1] if isinstance(a, tuple) else of[a],
                    n,
                    {written[x] for x in beside(a, how) if x in written},
                )
                for a, n, how in uses
            ],
        )
        for x, c in written.items()
        for one, uses in [out.get(x, (None, None))]
        if uses is not None
    }


def write(
    connection: duckdb.DuckDBPyConnection, sql: str, target: Path, limit: int | None, notes: list[str]
) -> Path:
    """Write the result as Parquet, in types that the rest of the tool can hold."""
    result = connection.sql(_bare(sql))
    names = tables.column_names(result.columns, notes)
    values = zip(plain_types(result.types), names, strict=True)
    result = result.project(", ".join(f"{value} AS {quoted(name)}" for value, name in values))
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
