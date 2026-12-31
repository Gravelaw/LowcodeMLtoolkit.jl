"""An own summary while it is written: what is wrong with it, what it gives, and its value for a few groups beside the
rows that went in. Nothing is saved."""

from __future__ import annotations

import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import duckdb
import polars as pl

from . import combine, data, in_time, origin, own_summary, sql
from .groups import Groups
from .link_notes import one_and_many
from .portable import PipelineError
from .project import ACTOR, Store
from .sql import quoted
from .summaries import blank_words

GROUPS = 5
ROWS = 6  # of one group
SECONDS = 10.0


def check(
    store: Store, text: str, of: str | None = None, groups: int = 0, blank: bool = False, **recipe: Any
) -> dict:
    """What is wrong with an own summary, as `wrong` and `at`, or the kind of value that it gives.

    `of` names the added table, when there are several. With `groups` it is also worked out for that many groups: one
    with a single row and one with blanks, if there are any, then the next ones. With `blank` only those whose
    result is blank. An expression without a summary says `each_row`: it can become a new column of the result."""
    if not isinstance(groups, int) or not 0 <= groups <= 50:
        raise PipelineError("groups must be from 0 to 50.")
    if ACTOR.get():  # the rows of a few people are for a person to look at
        groups = 0
    with _link(store, recipe, of) as (connection, link):
        try:
            own = own_summary.read(text, [*link.other.kinds])
            source = link.from_other()
            kind, endless = own_summary.gives(connection.sql, own, source)
        except (PipelineError, duckdb.Error) as error:
            return _wrong(error)
        out: dict = {"kind": kind, "reads": [*own.columns], "sql": own.sql}
        if groups:
            try:
                with _stopped(connection):
                    out |= _groups(link, text, endless, own, groups, blank)
            except duckdb.InterruptException as error:
                raise PipelineError(
                    f"This took longer than {SECONDS:.0f} seconds and was stopped. Make the summary simpler.",
                    "slow",
                ) from error
            except duckdb.Error as error:
                return _wrong(error)
        return out


def _wrong(error: Exception) -> dict:
    if isinstance(error, duckdb.Error):
        error = sql.explained(error, careful=bool(ACTOR.get()))
    said = str(error).removeprefix("SQL: ")
    code, at = getattr(error, "code", ""), None
    if error.details and "from" in error.details[0]:
        at = error.details[0]
    return {"wrong": said, "at": at} | ({"each_row": True} if code == "each_row" else {})


@contextmanager
def _link(store: Store, recipe: dict, of: str | None) -> Iterator[tuple[duckdb.DuckDBPyConnection, Any]]:
    """The link that is meant, without counting anything. The columns to match on can still be missing."""
    how, by = recipe.pop("how", None), recipe.pop("by", None)
    given = {k: recipe.pop(k) for k in ("base", "alike", "links") if k in recipe}
    for other in ("sample", "named", "equations", "own", "measures"):
        recipe.pop(other, None)
    if how == "groups":
        asked = combine._recipe(
            store, given.get("base"), how, combine._link(store, **recipe), None, None, by=by
        )
        with (
            sql.workspace(store) as folder,
            sql.session(store, [asked["base"]], Path(folder)) as (connection, *_),
        ):
            yield connection, Groups(store, connection, asked).link
        return
    if given.get("links"):
        given["links"] = [
            {k: v for k, v in link.items() if k not in ("own", "measures")} for link in given["links"]
        ]
    asked = combine._recipe(
        store,
        given.get("base"),
        "columns",
        combine._link(store, **recipe),
        given.get("alike"),
        given.get("links"),
    )
    with (
        sql.workspace(store) as folder,
        sql.session(store, combine._names(asked), Path(folder)) as (connection, *_),
    ):
        if not given.get("links") and not given.get("alike"):
            asked = combine._apart(connection, asked)
        specs = asked.get("links", [asked])
        at = [i for i, s in enumerate(specs) if of is None or of in s["tables"]]
        if len(at) != 1:
            names = ", ".join(s["tables"][0] for s in specs)
            raise PipelineError(f"Say which added table is meant with `of`: {names}.", "usage")
        plan = combine._Columns(
            connection,
            asked,
            set(store.manifest()["tables"]),
            steps=origin.steps_of(store, combine._names(asked)),
        )
        plan.attach(suggest=specs[at[0]]["on"] is None)
        link = plan.found.get(at[0])
        yield (
            connection,
            link or combine._Link({**plan.specs[at[0]], "on": None}, plan.root, plan.others[at[0]]),
        )


@contextmanager
def _stopped(connection: duckdb.DuckDBPyConnection) -> Iterator[None]:
    timer = threading.Timer(SECONDS, connection.interrupt)
    timer.start()
    try:
        yield
    finally:
        timer.cancel()


def _groups(link: Any, text: str, endless: bool, own: own_summary.Own, groups: int, blank: bool) -> dict:
    if not link.pairs:
        what = "what one row stands for" if link.alone else "the columns to match on"
        raise PipelineError(f"Choose {what} first. That says which rows belong together.", "no_match")
    db, source = link.db, link.from_other()
    value = f"CASE WHEN isfinite({own.sql}) THEN {own.sql} END" if endless else own.sql
    keys = link.keys(1)
    there = link.there(keys)
    names = [f"k{i}" for i in range(len(keys))]
    holes = " OR ".join(f"{quoted(c)} IS NULL" for c in own.columns)
    shown = ", ".join(f"any_value({v}) AS s{i}" for i, v in enumerate(link.who()))
    db.execute(
        f"CREATE OR REPLACE TEMP TABLE __tried AS SELECT {', '.join(f'{k} AS {n}' for k, n in zip(keys, names, strict=True))}, "
        f"{shown}, count(*) AS n, count(*) FILTER ({holes}) AS holes, {value} AS v FROM {source} WHERE {there} "
        f"GROUP BY {', '.join(keys)}"
    )
    total, empty, alone = db.execute(
        "SELECT count(*), count(*) FILTER (v IS NULL), count(*) FILTER (v IS NULL AND n = 1 AND holes = 0) FROM __tried"
    ).fetchall()[0]
    way = "CASE WHEN n = 1 THEN 1 WHEN holes > 0 THEN 2 ELSE 3 END"
    order = ", ".join(names)
    db.execute(
        f"CREATE OR REPLACE TEMP TABLE __chosen AS SELECT *, row_number() OVER (ORDER BY place > 1, CASE WHEN place > 1 THEN -way ELSE way END, {order}) AS __at "
        f"FROM (SELECT *, {way} AS way, row_number() OVER (PARTITION BY {way} ORDER BY {order}) AS place FROM __tried"
        f"{' WHERE v IS NULL' if blank else ''}) QUALIFY __at <= {groups}"
    )
    when = link.recipe.get("order") or link.recipe["dated"] or link.stepped()
    columns = list(dict.fromkeys([*([when] if when else []), *own.columns]))
    same = " AND ".join(f"o.{n} IS NOT DISTINCT FROM c.{n}" for n in names)
    asked = ", ".join(f"{k} AS {n}" for k, n in zip(keys, names, strict=True))
    first = f"o.{quoted(when)}, " if when else ""
    went_in = _rows(
        db,
        f"SELECT c.__at, {', '.join(f'o.{quoted(c)}' for c in columns)} FROM (SELECT *, {asked}, row_number() OVER () AS "
        f"{in_time.NR} FROM {source}) o JOIN __chosen c ON {same} "
        f"QUALIFY row_number() OVER (PARTITION BY c.__at ORDER BY {first}o.{in_time.NR}) <= {ROWS} "
        f"ORDER BY c.__at, {first}o.{in_time.NR}",
    )
    who = [f"s{i}" for i in range(len(keys))]
    out = []
    for found in _rows(db, f"SELECT {', '.join(who)}, v, n, holes, __at FROM __chosen ORDER BY __at"):
        beside = [{k: v for k, v in r.items() if k != "__at"} for r in went_in if r["__at"] == found["__at"]]
        named = " / ".join("(blank)" if found[w] is None else str(found[w]) for w in who)
        out.append(
            {"who": named, "value": found["v"], "count": found["n"], "holes": found["holes"], "rows": beside}
        )
    one, several = link.each() if link.alone else one_and_many(link.recipe["on"], link.base, True)
    return {
        "groups": out,
        "columns": columns,
        "one": one,
        "several": several,
        "total": total,
        "blank": empty,
        "alone": alone,
        **({"note": f"{empty:,} of {total:,} {several} {blank_words(empty, alone)}."} if empty else {}),
        **({"all_rows": True} if link.time else {}),  # the table will only count those before each moment
    }


def _rows(db: duckdb.DuckDBPyConnection, query: str) -> list[dict]:
    found = db.execute(query)
    names = [d[0] for d in found.description]
    rows = found.fetchall()
    return data.json_rows(pl.DataFrame(rows, names, orient="row", infer_schema_length=None)) if rows else []
