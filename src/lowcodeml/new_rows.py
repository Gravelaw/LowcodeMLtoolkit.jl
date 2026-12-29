"""Copying only what changed: which rows a refresh asks for, and how they come together with the copy from before.

The time of change alone is not enough. Rows can appear late, and a deleted row tells nobody. So a refresh looks back a
little, and also reads the list of all ids: a row that is on neither list any more goes, and one that the copy lacks is
fetched by its id. So is a row of these days that is listed and did not come: its time went back. Once in a while
everything is copied again, for values that changed without their time.

A row goes only if it is neither in the list of ids, which is read first, nor among the rows that came after it. So a row
that is entered between the two questions stays.

`source_helper.py` runs this in its own process. Every query here is DuckDB, over files on this computer.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import duckdb
import polars as pl

from . import store_files as files

BACK = 1  # days to look back
FULL = 7  # days after which everything is copied again
MOST_MISSING = 20_000  # rows fetched by their id. With more, copying everything is quicker
AT_ONCE = 1_000  # ids in one query
NO_ZONE = timedelta(hours=12)  # how far a time without a zone may be behind UTC


# ---- how far a copy reaches


def until(rows: Path, column: str, clock: float) -> str | None:
    """The newest time of change in a copy, but never past the server's own clock: one row dated 2099 would otherwise
    hide every change until then."""
    kind = files.schema(rows, exact=True)[column]
    if not kind.is_temporal():  # the server made something else of it
        return None
    newest = files.scan(rows, exact=True).select(pl.col(column).max()).collect().item()
    if newest is None:
        return None
    now = datetime.fromtimestamp(clock, UTC)
    if kind == pl.Date:
        return min(newest, (now - NO_ZONE).date()).isoformat()
    if kind.time_zone:
        return min(newest.astimezone(UTC), now).replace(tzinfo=None).isoformat(sep=" ")
    return min(newest, (now - NO_ZONE).replace(tzinfo=None)).isoformat(sep=" ")


def after(reached: str, back: int) -> str:
    """From when on changed rows are asked for."""
    if len(reached) == 10:
        return (date.fromisoformat(reached) - timedelta(days=back)).isoformat()
    return (datetime.fromisoformat(reached) - timedelta(days=back)).isoformat(sep=" ")


# ---- bringing rows together


def _q(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def run(db: duckdb.DuckDBPyConnection, sql: str) -> duckdb.DuckDBPyConnection:
    """Do heavy work. Each thread holds rows of its own, so with long texts fewer threads fit where more do not."""
    threads = db.execute("select current_setting('threads')::int").fetchone()[0]
    while True:
        try:
            return db.execute(sql)
        except duckdb.OutOfMemoryException:
            if threads == 1:
                raise
            threads = 1 if threads < 4 else 2
            db.execute(f"set threads={threads}")


def view(db: duckdb.DuckDBPyConnection, name: str, path: Path) -> dict[str, str]:
    """A stored file as a view. Returns the types of its columns."""
    db.execute(f"create or replace temp view {name} as {files.query_of(db, path)}")
    return {row[0]: row[1] for row in db.execute(f"describe {name}").fetchall()}


def _same(ids: list[str], one: str, two: str) -> str:
    return " and ".join(f"{one}.{_q(c)} = {two}.{_q(c)}" for c in ids)


def names_rows(db: duckdb.DuckDBPyConnection, name: str, ids: list[str]) -> bool:
    """Whether these columns name one row each, without blanks."""
    blank = " or ".join(f"{_q(c)} is null" for c in ids)
    found = run(
        db,
        f"select count(*), count(distinct ({', '.join(map(_q, ids))},)), count(*) filter ({blank}) from {name}",
    ).fetchone()
    return found[0] == found[1] and not found[2]


def missing(db: duckdb.DuckDBPyConnection, ids: list[str], fresh: str) -> int:
    """Note the ids that the server has, and that neither the old copy nor the rows that came have. How many are there?

    An old row for which `fresh` holds had to come. When it did not, it has an older time now, so it counts as missing."""
    run(
        db,
        f"create or replace temp table missing as select * from ids i where not exists "
        f"(select 1 from (select * from old where not coalesce({fresh}, false)) o where "
        f"{_same(ids, 'o', 'i')}) and not exists (select 1 from came c where {_same(ids, 'c', 'i')})",
    )
    return db.execute("select count(*) from missing").fetchone()[0]


def batches(db: duckdb.DuckDBPyConnection, ids: list[str], sent: list[str]) -> tuple[str, list[list[str]]]:
    """The column that tells the missing rows apart best, and its values as text, in parts."""
    choice = sent or ids
    counts = db.execute(f"select {', '.join(f'count(distinct {_q(c)})' for c in choice)} from missing")
    column = max(zip(counts.fetchone(), choice, strict=True))[1]
    found = [r[0] for r in db.execute(f"select distinct {_q(column)}::varchar from missing").fetchall()]
    return column, [found[i : i + AT_ONCE] for i in range(0, len(found), AT_ONCE)]


def _digits(kind: str) -> int | None:
    """Decimals of an exact number, None for any other type."""
    if kind == "BIGINT":
        return 0
    return int(kind[:-1].split(",")[1]) if kind.startswith("DECIMAL(") else None


def fits(db: duckdb.DuckDBPyConnection, was: dict[str, str], came: dict[str, str], exact: list[str]) -> bool:
    """Give old and new rows the same types, as the views `old_` and `came_`. False when a value would not survive that.

    `exact` are columns that got the narrowest type for all their values. New values may need a wider one."""
    types = dict(was)
    for c in exact:
        if (was[c] == "VARCHAR") != (came[c] == "VARCHAR"):
            return False  # with too many digits for a number they stay as the server wrote them
        if (one := _digits(was[c])) is not None and (two := _digits(came[c])) is not None and (one or two):
            types[c] = f"DECIMAL(38,{max(one, two)})"
    for name, has in (("old", was), ("came", came)):
        cast = {c: _q(c) if has[c] == t else f"try_cast({_q(c)} as {t})" for c, t in types.items()}
        tests = [
            f"count(*) filter (try_cast({cast[c]} as {has[c]}) is distinct from {_q(c)})"
            for c, t in types.items()
            if has[c] != t
        ]
        if tests and any(db.execute(f"select {', '.join(tests)} from {name}").fetchone()):
            return False
        listed = ", ".join(f"{e} as {_q(c)}" for c, e in cast.items())
        db.execute(f"create temp view {name}_ as select {listed} from {name}")
    return True


def together(
    db: duckdb.DuckDBPyConnection,
    to: Path,
    columns: list[str],
    ids: list[str],
    order: list[str],
    exact: list[str],
) -> bool:
    """Write the copy as it is now: the rows of `came_`, and those of `old_` that are still there and did not come anew.
    False when numbers have too many digits for that."""
    names = ", ".join(map(_q, columns))
    stays = (
        f"exists (select 1 from ids i where {_same(ids, 'i', 'old_')}) and not exists "
        f"(select 1 from came c where {_same(ids, 'c', 'old_')})"
    )
    db.execute(
        f"create temp view now_ as select {names} from old_ where {stays} union all select {names} from came_"
    )
    kinds = {r[0]: r[1] for r in db.execute("describe now_").fetchall()}
    narrow = [c for c in exact if (_digits(kinds[c]) or 0) > 0]
    chosen = {c: _q(c) for c in columns}
    if narrow:  # the type that a copy of everything would give them
        looks = ", ".join(
            f"max(length(regexp_extract({_q(c)}::varchar, '^-?0*(\\d*)', 1))), "
            f"max(length(rtrim(regexp_extract({_q(c)}::varchar, '\\.(\\d*)$', 1), '0')))"
            for c in narrow
        )
        seen = [n or 0 for n in db.execute(f"select {looks} from now_").fetchone()]
        for c, one, two in zip(narrow, seen[::2], seen[1::2], strict=True):
            if one + two > 38 or (two == 0 and one > 18):
                return False
            chosen[c] = f"{_q(c)}::{f'decimal({max(1, one + two)}, {two})' if two else 'bigint'} as {_q(c)}"
    run(
        db,
        f"copy (select * from (select {', '.join(chosen.values())} from now_) order by "
        f"{', '.join(map(_q, order))}) to {files.text(to)} (format parquet, compression zstd)",
    )
    return True


def counted(db: duckdb.DuckDBPyConnection, rows: Path, old: Path, ids: list[str]) -> dict[str, int] | None:
    """How many rows are new, changed and gone against the copy from before. None when the ids do not tell."""
    was, now = view(db, "before_", old), view(db, "after_", rows)
    if (
        not {*ids} <= was.keys() & now.keys()
        or not names_rows(db, "after_", ids)
        or not names_rows(db, "before_", ids)
    ):
        return None
    differ = " or ".join(
        f"b.{_q(c)} is distinct from {f'a.{_q(c)}' if now[c] == was[c] else f'try_cast(a.{_q(c)} as {was[c]})'}"
        for c in was
        if c in now and c not in ids
    )
    same = _same(ids, "a", "b")
    if any(was[c] != now[c] for c in ids):
        same = " and ".join(f"a.{_q(c)}::varchar = b.{_q(c)}::varchar" for c in ids)
    both, changed = run(
        db,
        f"select count(*), count(*) filter ({differ or 'false'}) from after_ a join before_ b on {same}",
    ).fetchone()
    a, b = (db.execute(f"select count(*) from {t}").fetchone()[0] for t in ("after_", "before_"))
    return {"added": a - both, "changed": changed, "removed": b - both}
