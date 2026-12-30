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
from . import renames, store_files
from .portable import PipelineError
from .portable_sources import as_text as _text
from .portable_sources import plain_types, quoted, usual_times
from .project import ACTOR, Progress, Store, check_name, silent
from .sql_words import explained, two_clocks, two_units, unreadable

if TYPE_CHECKING:
    from .across import Live

# Lists of what is allowed, not of what is forbidden: something new in DuckDB is then refused, not let in.
_READING = {"SELECT_NODE", "SET_OPERATION_NODE", "RECURSIVE_CTE_NODE", "CTE_NODE"}
_TABLE_FUNCTIONS = {"range", "generate_series", "unnest"}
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
        df = _there(store, names, store_files.read(result, exact=True), live)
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
        df = _there(store, names, pl.read_parquet(result, glob=False, memory_map=False), live)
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


def zones(store: Store, names: list[str]) -> dict[str, list[str]]:
    """The time zones of the columns in these tables, the most common first, each with its columns."""
    found: dict[str, list[str]] = {}
    for name in names:
        for column, kind in tables.table_types(store, name).items():
            if zone := core.zone_of(kind):
                found.setdefault(zone, []).append(f"{name}.{column}")
    return dict(sorted(found.items(), key=lambda z: -len(z[1])))


def _alike(
    store: Store,
    names: list[str],
    connection: duckdb.DuckDBPyConnection,
    sql: str,
    units: dict | None = None,
    live: Live | None = None,
) -> list[str]:
    """Refuse a query that puts values beside each other that do not measure the same, which DuckDB does without a word:
    times with a zone and times without one, which it would read as if they were in the zone of the query, and lengths of
    time in two units. Who writes the change into the query has said what they mean.

    Returns notes about exact decimals that lose digits beside usual numbers. `units` is filled with the unit of each
    length of time in the result, by its name there."""
    known = zones(store, names)
    kinds = {n: {c: k for c, k in tables.table_types(store, n).items()} for n in names}
    lengths = {n: {c: k for c, k in t.items() if k in _UNITS} for n, t in kinds.items()}
    exact = [(n, c) for n, t in kinds.items() for c, k in t.items() if k in core.EXACT_TYPES]
    if not (known or exact or any(lengths.values())):
        return []
    with duckdb.connect(":memory:") as empty:  # DuckDB can't write down a plan that reads files
        for (name,) in connection.execute(
            "SELECT view_name FROM duckdb_views() WHERE NOT internal"
        ).fetchall():
            table = connection.table(quoted(name))
            shapes = {
                c: _UNITS.get(lengths.get(name, {}).get(c), t)
                for c, t in zip(table.columns, table.types, strict=True)
            }
            for schema, marked in (("main", True), ("plain", False)):
                empty.execute(f"CREATE SCHEMA IF NOT EXISTS {schema}")
                columns = ", ".join(
                    f"{quoted(c)} {shapes[c] if marked else t}"
                    for c, t in zip(table.columns, table.types, strict=True)
                )
                empty.execute(f"CREATE TABLE {schema}.{quoted(name)} ({columns})")
        marked = _can_run(empty, sql)
        if not marked:  # a function that takes no such number, or a mistake in the query
            empty.execute("USE plain")
        elif units is not None:
            result = empty.sql(_bare(sql))
            back = {t: k for k, t in _UNITS.items()}
            units |= {
                c: back[str(t)] for c, t in zip(result.columns, result.types, strict=True) if str(t) in back
            }
            units.setdefault("", "")  # they are known, also when there are none
        plan = json.loads(empty.execute(_PLAN, [_bare(sql)]).fetchall()[0][0])
        if plan["error"]:  # a mistake in the query, or a part of which there is no plan, such as range()
            careful = "SET disable_timestamptz_casts = true"
            if known and _can_run(empty, sql) and not _can_run(empty, sql, careful):
                raise two_clocks(sql, "", 0, _zone(known, live))
            return []
    for cast, beside in _casts(plan["plans"], _gains_a_zone) if known else ():
        if _written(sql, cast) or (beside and not any(_has_column(b) for b in beside)):  # such as now()
            continue
        refused = two_clocks(sql, _said(sql, cast), cast.get("query_location", 0), _zone(known, live))
        refused.details = [] if live else refused.details  # the query with parts has other places
        raise refused
    if marked and (pair := next(_two_units(plan["plans"]), None)):
        refused = two_units(sql, [(_said(sql, node), core.TYPES[kind]) for node, kind in pair], pair[0][0])
        refused.details = [] if live else refused.details
        raise refused
    if not any(not _written(sql, cast) for cast, _ in _casts(plan["plans"], _loses_digits)):
        return []
    lost = [c for n, c in dict.fromkeys(exact) if shortened(connection, n, c)]
    lost = [
        c for c in dict.fromkeys(lost) if "*" in sql or re.search(rf"(?i)(?<!\w){re.escape(c)}(?!\w)", sql)
    ]
    if not lost:
        return []
    many = len(lost) > 1
    return [
        f"{' and '.join(lost)} {'stand' if many else 'stands'} beside usual numbers, which hold about 15 digits, so longer "
        f"values of {'them' if many else 'it'} are rounded. To keep every digit, make the other number exact in the query, "
        "such as CAST(price AS DECIMAL(18, 2))."
    ]


# In the plan each unit is a kind of number of its own that nothing else in a query has.
_UNITS = {kind: f"DECIMAL(30,{11 + i})" for i, kind in enumerate(core.LENGTHS)}


def shortened(connection: duckdb.DuckDBPyConnection, table: str, column: str) -> bool:
    """Whether usual numbers cannot hold the exact decimals or the whole numbers of a column."""
    name, types = (
        quoted(column),
        dict(
            connection.execute(f"SELECT column_name, column_type FROM (DESCRIBE {quoted(table)})").fetchall()
        ),
    )
    kind = types.get(column, "")
    if kind in ("BIGINT", "UBIGINT"):
        asked = f"SELECT max(abs({name}::HUGEINT)) > {2**53} FROM {quoted(table)}"
        return bool(connection.execute(asked).fetchall()[0][0])
    if not kind.startswith("DECIMAL"):
        return False
    asked = f"SELECT bool_or(TRY_CAST({name}::DOUBLE AS {kind}) IS DISTINCT FROM {name}) FROM {quoted(table)}"
    return bool(connection.execute(asked).fetchall()[0][0])


def _can_run(connection: duckdb.DuckDBPyConnection, sql: str, setting: str = "") -> bool:
    try:
        connection.execute(f"{setting}; EXPLAIN {_bare(sql)}")
    except duckdb.Error:
        return False
    return True


_PLAN = "SELECT json_serialize_plan(?::VARCHAR, skip_null := true, skip_empty := true, optimize := false)"


def _said(sql: str, node: dict) -> str:
    """What somebody wrote for a part of a plan. A part that DuckDB added stands nowhere."""
    at, long = node.get("query_location", len(sql)), node.get("query_location_length", 0)
    return sql[at : at + long]


def _written(sql: str, cast: dict) -> bool:
    return bool(re.match(r"(?i)::|(try_)?cast\b", _said(sql, cast))) or not _has_column(cast)


def _casts(
    node, wanted: Callable[[dict, dict], bool], beside: list | None = None
) -> Iterator[tuple[dict, list]]:
    """Each place in a plan where a value gets another type that is `wanted`, with what stands beside it."""
    if isinstance(node, list):
        for item in node:
            yield from _casts(item, wanted, [x for x in node if x is not item])
    elif isinstance(node, dict):
        inner = (node.get("children") or [{}])[0]
        if node.get("type") == "OPERATOR_CAST" and wanted(
            node.get("return_type", {}), inner.get("return_type", {})
        ):
            yield node, beside or []
        for key, item in node.items():
            if key in ("left", "right"):  # the two sides of a join
                other = node.get(
                    "right" if key == "left" else "left"
                )  # none for a condition that is no comparison
                yield from _casts(item, wanted, [other] if other else None)
            elif key == "expressions":  # the columns of a result stand in a row, and nothing compares them
                for one in item:
                    yield from _casts(one, wanted)
            elif isinstance(item, dict | list):
                yield from _casts(item, wanted)


def _gains_a_zone(to: dict, before: dict) -> bool:
    """Whether a time gets a zone here, also one inside a list or a group of values, such as (id, seen) = (id, seen)."""
    if to.get("id") == _ZONED:
        return before.get("id", "").startswith("TIMESTAMP") and before["id"] != _ZONED
    pairs = zip(_types_within(to), _types_within(before), strict=False)
    return any(_gains_a_zone(a, b) for a, b in pairs)


def _types_within(kind: dict) -> list[dict]:
    more = kind.get("type_info") or {}
    return (
        [more["child_type"]] if "child_type" in more else [c["second"] for c in more.get("child_types", ())]
    )


def _loses_digits(to: dict, before: dict) -> bool:
    if to.get("id") in ("DOUBLE", "FLOAT"):
        return before.get("id") == "DECIMAL" and before["type_info"].get("width") == 18
    return any(_loses_digits(a, b) for a, b in zip(_types_within(to), _types_within(before), strict=False))


def _two_units(node) -> Iterator[list[tuple[dict, str]]]:
    """Lengths of time in two units that are compared, added or put under each other."""
    if isinstance(node, list):
        for item in node:
            yield from _two_units(item)
        return
    if not isinstance(node, dict):
        return
    beside = []
    if node.get("type") in ("LOGICAL_UNION", "LOGICAL_EXCEPT", "LOGICAL_INTERSECT"):
        beside = [*zip(*(c.get("expressions", ()) for c in node.get("children", ())), strict=False)]
    elif "left" in node and "right" in node:
        beside = [(node["left"], node["right"])]
    elif "return_type" in node and (node.get("qname") or {}).get("path", [""])[-1] not in (
        "*",
        "/",
        "//",
        "%",
    ):
        beside = [node.get("children") or ()]
    for parts in beside:
        found = {kind: part for part in parts if (kind := _unit(part))}
        if len(found) > 1:
            yield [(part, kind) for kind, part in found.items()]
    for item in node.values():
        yield from _two_units(item)


def _unit(node) -> str | None:
    while isinstance(node, dict) and node.get("type") == "OPERATOR_CAST":
        node = (node.get("children") or [None])[0]
    kind = node.get("return_type", {}) if isinstance(node, dict) else {}
    more = kind.get("type_info") or {}
    said = f"{kind.get('id')}({more.get('width')},{more.get('scale')})"
    return next((k for k, t in _UNITS.items() if t == said), None)


_ZONED = "TIMESTAMP WITH TIME ZONE"


def _has_column(node) -> bool:
    if isinstance(node, list):
        return any(map(_has_column, node))
    return isinstance(node, dict) and (
        node.get("type") in ("BOUND_REF", "BOUND_COLUMN_REF") or any(map(_has_column, node.values()))
    )


def _zone(known: dict[str, list[str]], live: Live | None) -> str | None:
    """The zone in which a query reads days and hours. With tables of databases it is UTC: their times come in it, and
    the conditions that a server gets are worked out in it."""
    return "UTC" if live else next(iter(known), None)


def _there(store: Store, names: list[str], df: pl.DataFrame, live: Live | None = None) -> pl.DataFrame:
    """Moments of a result in the zone of its query. A written result always has them in UTC."""
    zone = _zone(zones(store, names), live)
    moments = [c for c, t in df.schema.items() if zone and isinstance(t, pl.Datetime) and t.time_zone]
    return df.with_columns(pl.col(moments).dt.convert_time_zone(zone)) if moments else df


def _count(connection: duckdb.DuckDBPyConnection, sql: str) -> int:
    return connection.sql(_bare(sql)).count("*").fetchall()[0][0]


def frame(store: Store, sql: str, large: bool = False, fresh: bool = False) -> pl.DataFrame:
    """The whole result as a polars DataFrame."""
    with workspace(store) as folder:
        live = _live(store, sql, Path(folder), large=large, fresh=fresh, consent=True)
        result, _, _, names = _run(store, sql, Path(folder), live=live)
        return _there(store, names, pl.read_parquet(result, glob=False, memory_map=False), live)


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
        units: dict[str, str] = {}
        result, notes, _, names = _run(store, sql, work, live=live, units=units)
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
        read = [*names, *(f"{s['connection']}: {s['table']}" for s in live.sources)] if live else names
        meta = tables.new_meta(label or f"SQL on {', '.join(read) or 'no table'}", sha, size, {}, notes)
        meta["source"]["inputs"] = inputs
        meta["source"]["origins"] = _origins(store, names)
        if live:
            meta["source"]["live"] = [{**s, **k} for s, k in zip(live.sources, live.known_as, strict=True)]
            for file, splits in live.origins.items():
                held = meta["source"]["origins"]
                held[file] = sorted({*held[file]} & {*splits}) if file in held else sorted(splits)
        if (zoned := zones(store, names)) and (zone := _zone(zoned, live)):
            meta["source"]["zone"] = zone
        if made:
            meta["source"]["made"] = made
        if without := list(dict.fromkeys([*_without(store, names), *(live.without if live else [])])):
            meta["source"]["without"] = without
        kept = store_files.scan(result).collect_schema().names()
        meta["notes"] += _percent_notes(store, names, result, kept, came_from)
        if came_from is None:
            defaults["codes"] = _codes(store, names, result, kept)
            said = [store.table_entry(n).get("titles", {}) for n in names]
            same = {c: {t[c] for t in said if c in t} for c in kept}
            defaults["titles"] = {c: t.pop() for c, t in same.items() if len(t) == 1}
            known_units = (
                {c: k for c, k in units.items() if c in kept}
                if units
                else _lengths(store, names, result, kept)
            )
            defaults["types"] = known_units | defaults["types"]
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


def _lengths(store: Store, names: list[str], result: Path, kept: list[str]) -> dict[str, str]:
    """The units of lengths of time that came through unchanged. The rows themselves hold only numbers."""
    out: dict[str, str | None] = {}
    for table in names:
        for column, kind in tables.table_types(store, table).items():
            if column not in kept or (column in out and out[column] == kind):
                continue
            if column in out or (
                kind in core.LENGTHS
                and not _no_new_values(tables.scoped_file(store, table)[0], result, column)
            ):  # another table has it in another unit, or as something else
                out[column] = None
            else:
                out[column] = kind
    return {c: k for c, k in out.items() if k in core.LENGTHS}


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
    return tempfile.TemporaryDirectory(dir=store.work_folder(), ignore_cleanup_errors=True)


def _run(
    store: Store,
    sql: str,
    folder: Path,
    limit: int | None = None,
    watched: Callable[
        [duckdb.DuckDBPyConnection], contextlib.AbstractContextManager
    ] = contextlib.nullcontext,
    live: Live | None = None,
    units: dict[str, str] | None = None,
) -> tuple[Path, list[str], str, list[str]]:
    """Run a query into a Parquet file. Returns the file, notes, the rows in scope and the tables it read.

    `watched` is around the work, with the connection that does it. `live` are the tables of databases in it, and
    `units` is filled as `_alike` says.
    """
    known = store.manifest()["tables"]
    asked, sql = sql, live.sql if live else sql
    wanted = _check(sql, _careful(store), inside=True)
    folded = {n.lower(): n for n in known}  # SQL does not tell Sales from sales
    names = sorted({n if n in known else folded[n.lower()] for n in wanted if n.lower() in folded})
    with session(store, names, folder, asked, live) as (connection, notes, scope), watched(connection):
        notes += _alike(store, names, connection, sql, units, live)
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
    notes, scopes, views, times, closed = [], [], {}, {}, _closed(store)
    for name in names:
        if ACTOR.get():
            tables.wait_for_yes(store, name)
        path, hidden, scope = tables.scoped_file(store, name)
        schema = store_files.scan(path, exact=True).collect_schema()
        columns = [*schema]
        times[name] = usual_times({c: t for c, t in schema.items() if c not in hidden and c not in closed})
        views[name] = (path, [*hidden, *(c for c in columns if c in closed and c not in hidden)])
        scopes.append(f"{name}: {scope['note']}")
        columns = [c.lower() for c in columns]
        if len(set(columns)) < len(columns):
            notes.append(
                f"'{name}' has column names that differ only in capitals. SQL adds _1 to the second one."
            )
    notes += _test_row_notes(store, names)
    known = zones(store, names)
    zone = _zone(known, live)
    if others := [z for z in known if z != zone]:
        why = ", because a database is read as well" if live else ""
        notes.append(
            f"Days and hours are those in {zone}{why}. For those of another zone write, for example, "
            f"timezone('{others[0]}', {quoted(known[others[0]][0].rpartition('.')[2])})."
        )
    files = [*(path for path, _ in views.values()), *(live.files if live else [])]
    with _connect(folder, files) as connection:
        if zone:
            connection.execute(f"SET TimeZone = '{zone}'")
        for name, (path, hidden) in views.items():
            rows = store_files.query_of(connection, path, hidden)
            rows = f"SELECT *{times[name]} FROM ({rows})" if times[name] else rows
            connection.execute(f"CREATE VIEW {quoted(name)} AS {rows}")
        if live:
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
            if kind == "BASE_TABLE" and (inside or not is_elsewhere(node)):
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


def is_elsewhere(node: dict) -> bool:
    """Whether a mention of a table means one of a database, such as shop.orders."""
    from .planner import OWN

    places = [p.lower() for p in (node.get("catalog_name"), node.get("schema_name")) if p]
    return bool(places) and places[0] not in OWN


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
