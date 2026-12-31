"""Rows that find no match when tables are combined: see them, keep them as a table, and find their partners under
nearly the same name."""

from __future__ import annotations

import re
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import duckdb

from . import combine, data, origin, sql
from .portable import PipelineError
from .project import Progress, Store, silent
from .similar import partners
from .sql import quoted

SIDES = ("first", "other")
SPELLING = ("normal", "loose")
FAST = 40_000  # more names of both tables take longer than somebody waits for without being asked
MOST = 500_000
SECONDS = 5.0  # for FAST names on 4 cores
SHOWN = 300  # pairs, and names to pair by hand
CHOICES = 2_000  # names of the other table that a list by hand offers


def rows(
    store: Store,
    side: str = "first",
    of: str | None = None,
    name: str | None = None,
    rows: int = combine.SHOWN,
    accept_blanks: bool | list[str] = False,
    own_types: bool | list[str] = False,
    progress: Progress = silent,
    **recipe: Any,
) -> dict:
    """The rows that a combination finds no match for, with the columns that they have in their own table.

    `side` is "first" for the table that the others are added to, or "other". With several added tables, `of` names the
    one that is meant. With `name` the rows are kept as a table of that name, otherwise the answer shows the first ones."""
    if side not in SIDES:
        raise PipelineError(f"side must be one of: {', '.join(SIDES)}.")
    if not 1 <= rows <= combine.MOST_SHOWN:
        raise PipelineError(f"rows must be from 1 to {combine.MOST_SHOWN:,}.")
    with _linked(store, recipe, of, progress) as (connection, link, folder):
        table, partner = (link.table, link.other) if side == "first" else (link.other, link.table)
        query = _query(link, side)
        progress("Counting the rows without a match", None)
        count = connection.execute(f"SELECT count(*) FROM ({query})").fetchall()[0][0]
        out = {
            "table": table.label,
            "side": side,
            "rows": count,
            "of": table.count(),
            "sentence": _sentence(count, table, partner, link),
        }
        if not name:
            shown = sql.write(connection, query, Path(folder) / "alone.parquet", rows, [])
            frame = data.pl.read_parquet(shown, glob=False, memory_map=False)
            return out | {"preview": {"columns": frame.columns, "rows": data.json_rows(frame)}, "sql": query}
        if not count:
            raise PipelineError(out["sentence"], "no_rows")
        came_from = {c: (table.names[0], c) for c in table.kinds}
        found = {"came_from": came_from, "main": table.names[0], "multiplied": False}
        defaults = combine._defaults(store, found | {"recipe": {"how": "columns"}})
        made, label = table.made, f"{table.label}, rows without a match in {partner.label}"
    kept = sql.keep_result(
        store,
        query,
        name,
        label=label,
        defaults=defaults,
        came_from=came_from,
        made=made,
        fits={"accept_blanks": accept_blanks, "own_types": own_types},
    )
    return kept | {"sentence": out["sentence"]}


def save(store: Store, name: str, progress: Progress = silent, **recipe: Any) -> dict:
    """Keep the rows without a match as a table, see `rows`."""
    return rows(store, name=name, progress=progress, **recipe)


def suggest_names(
    store: Store,
    of: str | None = None,
    column: str | None = None,
    spelling: str = "normal",
    accept_time: bool = False,
    progress: Progress = silent,
    **recipe: Any,
) -> dict:
    """For names of the first table without a match: those of the other table that are nearly the same.

    Nothing is changed or chosen. `pairs` lists each name with its rows and its closest candidates. `to` is the only
    one, or None when two are as close. What somebody agrees to goes into `same` of the combination. `column` is the one
    of the first table, when rows are matched on several with text. Ids and codes are refused, because SKU-105 and
    SKU-106 are one change apart and two products."""
    if spelling not in SPELLING:
        raise PipelineError(f"spelling must be one of: {', '.join(SPELLING)}.")
    with _linked(store, recipe, of, progress) as (connection, link, _):
        at = _text_pair(link, column)
        mine, theirs = link.recipe["on"][at]
        values = [
            f"SELECT {link.keys(side)[at]} AS k, any_value({quoted(name)}) AS v, count(*) AS n FROM {source} "
            f"WHERE {quoted(name)} IS NOT NULL GROUP BY 1"
            for side, name, source in ((0, mine, link.table.source), (1, theirs, link.other.source))
        ]
        connection.execute(f"CREATE TEMP TABLE __mine AS {values[0]}")
        connection.execute(f"CREATE TEMP TABLE __theirs AS {values[1]}")
        left = connection.execute(
            "SELECT v, n FROM __mine ANTI JOIN __theirs USING (k) ORDER BY n DESC, v"
        ).fetchall()
        # Those without a partner come first: they are the likely ones for a pair by hand.
        right = connection.execute(
            "SELECT v, n, k NOT IN (SELECT k FROM __mine) AS free FROM __theirs ORDER BY free DESC, v"
        ).fetchall()
        out = {
            "table": link.table.label,
            "other": link.other.label,
            "column": [mine, theirs],
            "spelling": spelling,
            "values": len(left),
            "rows": sum(n for _, n in left),
            "pairs": [],
            "without": [],
            "more": 0,
        }
    if codes := _codes(mine, theirs, [v for v, _ in left]):
        raise PipelineError(codes, "codes")
    many = len(left) + len(right)
    if many > MOST:
        raise PipelineError(
            f"{len(left):,} names of {mine} have no match, and {out['other']} has {len(right):,} names. At most {MOST:,} can "
            "be compared.",
            "too_large",
        )
    if left and many > FAST and not accept_time:
        return out | {"asks": {"seconds": round(SECONDS * many / FAST)}}
    progress("Comparing the names", None)
    found = partners(left, [(v, n) for v, n, _ in right], spelling == "loose")
    have = {p["value"] for p in found}
    without = [{"value": v, "rows": n} for v, n in left if v not in have]
    return out | {
        "pairs": found[:SHOWN],
        "without": without[:SHOWN],
        "more": max(0, len(found) - SHOWN) + max(0, len(without) - SHOWN),
        "choices": [v for v, *_ in right[:CHOICES]],
    }


@contextmanager
def _linked(
    store: Store, recipe: dict, of: str | None, progress: Progress
) -> Iterator[tuple[duckdb.DuckDBPyConnection, Any, str]]:
    """One link of a combination, worked out."""
    if recipe.get("how") == "rows":
        raise PipelineError("Tables under each other match no rows. Add columns instead.")
    if recipe.get("how") == "groups":
        raise PipelineError("One table that is summarized matches no other rows. Add columns instead.")
    given = {k: recipe.pop(k) for k in ("base", "how", "alike", "links") if k in recipe}
    recipe.pop("sample", None)
    recipe.pop("equations", None)
    recipe.pop("by", None)
    named = recipe.pop("named", None)
    own = combine._link(store, **recipe)
    asked = combine._by_new_names(
        store,
        combine._recipe(store, given.get("base"), "columns", own, given.get("alike"), given.get("links")),
        named,
    )
    with (
        sql.workspace(store) as folder,
        sql.session(store, combine._names(asked), Path(folder)) as (connection, *_),
    ):
        if not given.get("links") and not given.get("alike"):
            asked = combine._apart(connection, asked)
        plan = combine._Columns(
            connection,
            asked,
            set(store.manifest()["tables"]),
            steps=origin.steps_of(store, combine._names(asked)),
        )
        plan.look(progress)
        links = plan.found
        if of is not None:
            links = {i: x for i, x in links.items() if of in x.other.names}
        if not links:
            raise PipelineError(
                f"{of or 'The other table'} is not linked. Choose the columns to match on first.", "no_match"
            )
        if len(links) > 1:
            names = ", ".join(x.other.names[0] for x in links.values())
            raise PipelineError(f"Say which added table is meant with `of`: {names}.", "usage")
        yield connection, next(iter(links.values())), folder


def _query(link: Any, side: str) -> str:
    """The rows in the order of their table. Those with nothing to match on have no match either."""
    nr = combine._NR
    own, other = (link.table, link.other) if side == "first" else (link.other, link.table)
    numbered = f"SELECT row_number() OVER () AS {nr}, * FROM {own.source}"
    if side == "first" and link.time:
        test = f"{nr} NOT IN ({link.time.rows_found(own.source)})"
    elif not link.recipe["on"]:
        raise PipelineError("The tables are matched by time alone, so every row can be the partner of many.")
    else:
        a, b = (0, 1) if side == "first" else (1, 0)
        same = " AND ".join(
            f"{x} = {y}" for x, y in zip(link.keys(a, "own."), link.keys(b, "other."), strict=True)
        )
        source = link.from_other() if side == "first" else other.source
        test = f"NOT EXISTS (SELECT 1 FROM {source} AS other WHERE {same})"
    return f"SELECT own.* EXCLUDE ({nr})\nFROM ({numbered}) AS own\nWHERE {test}\nORDER BY own.{nr}"


def _sentence(count: int, table: Any, partner: Any, link: Any) -> str:
    if not count:
        return f"Every row of {table.label} finds a match in {partner.label}."
    when = " at that time" if link.time and table is link.table else ""
    return f"{combine._count(count)} of {table.label} find{'s' * (count == 1)} no match in {partner.label}{when}."


def _text_pair(link: Any, column: str | None) -> int:
    texts = [i for i, (a, b) in enumerate(link.recipe["on"]) if link.left[a] == link.right[b] == "text"]
    if column is not None:
        texts = [i for i in texts if link.recipe["on"][i][0] == column]
    if not texts:
        what = f"{column} is" if column else "The columns to match on are"
        raise PipelineError(f"{what} not text in both tables, so no names can be compared.", "no_names")
    if len(texts) > 1:
        names = ", ".join(link.recipe["on"][i][0] for i in texts)
        raise PipelineError(f"Say with `column` which names to compare: {names}.", "usage")
    return texts[0]


def _codes(mine: str, theirs: str, values: list[str]) -> str | None:
    """Why names of this column must not be compared letter by letter."""
    looks = [
        v for v in values if re.search(r"\d", v) and not re.search(r"[^\W\d_]{3,}.*\s|\s.*[^\W\d_]{3,}", v)
    ]
    if combine._is_id(mine) or combine._is_id(theirs) or 2 * len(looks) > len(values):
        such = f", such as {looks[0]}" if looks else ""
        return (
            f"{mine} holds ids or codes{such}. Two of them that are one letter apart are two things, so no pairs are "
            "proposed. Pair them by hand if you know better."
        )
    return None
