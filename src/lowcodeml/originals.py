"""Predict from the original tables: a model of a combined table takes new files of the tables behind it (FE-19).

`remember` looks at training whether that is possible and keeps the recipe beside the model: the query, and the types
and fixes of each table, never rows. `open_originals` puts new files together for scoring. The work itself is in
`portable_sources.py`, which exports take along.
"""

from __future__ import annotations

import json
import tempfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Any

import duckdb
import polars as pl

from . import as_shown, in_time, one_row, sql
from . import data as tables
from . import portable as core
from . import portable_sources as ps
from . import store_files as stored
from .portable import ROW, PipelineError
from .project import Store, digest, read_json, write_json

FILE = "sources.json"
OWN_NAMES = "With the original tables, every column needs the name it had. Rename it in the file."
TRIED = 200  # rows of the first table that are put together whole and in two halves
PAIRS = 5  # for each column, so many times two rows with the same value, one for each half
LOOKED = 50_000  # rows of the first table in which such pairs are looked for
FORMAT = 3  # before, some queries that look across rows were offered
WITH_EARLIER = 4  # with the earlier rows of the first table, which older versions would not put together with the new ones
SAMPLE = 2000  # rows of the first table that tell how many usually find nothing in the others


# ---- at training


def remember(store: Store, snapshot: str, spec: dict, work: Path) -> dict:
    """What a run says about the tables behind its table, as {"originals": ...}, or {} when it was not combined."""
    meta = tables.snapshot_meta(store, snapshot)
    if "inputs" not in meta["source"] or not meta["options"].get("sql"):
        return {}
    try:
        recipe = _checked(store, meta, spec)
    except (PipelineError, duckdb.Error, pl.exceptions.PolarsError) as error:
        return {"originals": {"ready": False, "why": str(error)}}
    write_json(work / FILE, recipe)
    return {"originals": {"ready": True, "first": recipe["first"], "tables": about(recipe)}}


def about(recipe: dict) -> list[dict]:
    """The tables that new files are needed for, for people."""
    return [
        {
            "name": name,
            "file": t["file"],
            "imported": t["imported"],
            "columns": [c for c in t["types"] if c not in recipe["spare"].get(name, [])],
            **({"earlier": recipe["earlier"][name]["of"]} if name in recipe.get("earlier", {}) else {}),
        }
        for name, t in recipe["tables"].items()
    ]


def _checked(store: Store, meta: dict, spec: dict) -> dict:
    recipe, versions = _recipe(store, meta)
    needed = core.read_inputs(spec)
    answers = [] if spec["task"] in core.PATTERN_TASKS else core.answer_columns(spec)
    names = {now: c for c, now in core.names_after(spec["steps"], recipe["columns"]).items()}
    answers = [names[a] for a in answers if a in names]
    key = digest(
        [recipe, sorted(needed), answers, bool(spec.get("id"))]
    )  # the same table is trained on many times
    kept = store.path / "data" / meta["id"] / f"sources-{key[:16]}.json"
    if kept.is_file():
        said = read_json(kept)
        if "why" in said:
            raise PipelineError(said["why"], "sources")
        return said
    try:
        made = meta["source"].get("made", {})
        spare = _spare(recipe, made, answers)
        ignored = _ignored(recipe, meta["options"], made, set(needed))
        by_hand = "combine" not in meta["options"]
        if by_hand and meta["options"].get("reshape", {}).get("way") not in ("rows", "entries"):
            # What the app writes itself is known: `combine` and one row per column or entry look at one row at a time.
            recipe |= _read(store, recipe, versions[recipe["first"]], list(needed))
        with tempfile.TemporaryDirectory(prefix="lowcodeml-") as folder:
            found = _try(
                store, recipe, versions, needed, spare, ignored, Path(folder), by_hand, bool(spec.get("id"))
            )
    except PipelineError as error:
        write_json(kept, {"why": str(error)})
        raise
    write_json(kept, found)
    return found


def _recipe(store: Store, meta: dict) -> tuple[dict, dict[str, dict]]:
    """What is kept beside the model, and the import of each table that it learned from."""
    query, inputs = meta["options"]["sql"], meta["source"]["inputs"]
    if (meta["options"].get("combine") or {}).get("how") == "groups":
        base = meta["options"]["combine"]["base"]
        raise PipelineError(
            f"A row of this table was made from several rows of {base}. Summarize the new rows of {base} the same way, and "
            "predict from that table.",
            "sources",
        )
    known, parts, versions = store.manifest()["tables"], {}, {}
    for name, was in inputs.items():
        if name not in known:
            raise PipelineError(f"{name} is no longer in the project.", "sources")
        now = tables.table_meta(store, name)
        one = versions[name] = _version(store, name, was) or now
        if "inputs" in one["source"]:
            raise PipelineError(
                f"{name} is itself made from other tables. Only tables that were imported from a file can be given again.",
                "sources",
            )
        if "of_run" in one["source"]:
            raise PipelineError(f"{name} holds answers of a model, not rows of a file.", "sources")
        if one is now and tables.fingerprint(store, name) != was:
            raise PipelineError(
                f"{name} changed after the tables were put together, or its rows from that time are gone. Update the "
                "combined table and train again.",
                "sources",
            )
        steps = known[name]["steps"]
        if any(s["op"] == "python" for s in steps):
            raise PipelineError(
                f"{name} has a fix in Python, which is not repeated on new files here.", "sources"
            )
        parts[name] = {
            "types": _types(one, known[name]),
            "steps": steps,
            "file": one["source"]["name"],
            "sha256": one["source"]["sha256"],
            "imported": one.get("imported"),
            "signs": _signs(store, one, steps),
            "dialect": {k: v for k, v in one["dialect"].items() if k in ("separator", "quote")},
        }
    first = one_row.first_table(query, list(parts))
    if filled := [
        c for s in parts[first]["steps"] if s["op"] == "fill" and s.get("how") for c in s["columns"]
    ]:
        raise PipelineError(
            f"Blanks of {', '.join(filled)} in {first} were filled from other rows of it, which new files may not have. "
            "Leave them blank there and let the preparation of the model fill them.",
            "sources",
        )
    recipe = {
        "format": FORMAT,
        "query": query,
        "first": first,
        "columns": meta["columns"],
        **({"zone": meta["source"]["zone"]} if meta["source"].get("zone") else {}),
        "tables": parts,
        "spare": {},
        "moments": _moments(meta["options"].get("combine") or {}, first),
        "times": _times(meta["options"].get("combine") or {}),
    }
    return _with_earlier(recipe, versions, meta["options"].get("combine") or {})


def _links(combined: dict) -> list[dict]:
    return combined.get("links", [combined] if combined.get("how") == "columns" else [])


def _with_earlier(recipe: dict, versions: dict, combined: dict) -> tuple[dict, dict]:
    """A table that was combined with its own earlier rows gives two parts: the new rows, and those before them. The new
    rows count as earlier ones for each other too, see `ps.with_new_rows`."""
    first = recipe["first"]
    if not (own := [link for link in _links(combined) if link["tables"] == [combined["base"]]]):
        return recipe, versions
    name = f"earlier_{first}"
    while name in recipe["tables"]:
        name += "_rows"
    says = {c for link in own for c in (*(b for _, b in link["on"] or []), link["dated"])}
    tables_of = lambda found: [x | {"tables": [name]} if x["tables"] == [first] else x for x in found]  # noqa: E731
    return {
        **recipe,
        "format": WITH_EARLIER,
        "query": recipe["query"].replace(f"{ps.quoted(first)} AS {ps.quoted(ps.EARLIER)}", ps.quoted(name)),
        "tables": {**recipe["tables"], name: recipe["tables"][first]},
        "moments": tables_of(recipe["moments"]),
        "times": tables_of(recipe["times"]),
        "earlier": {name: {"of": first, "same": sorted(says)}},
    }, {**versions, name: versions[first]}


def _moments(settings: dict, first: str) -> list[dict]:
    """The matches by time in which the order of two rows of the same moment decides, see `ps.same_moment`."""
    out = []
    for link in _links(settings):
        whole = {"rows_back", "average_of"}  # these count a blank too
        side = [
            c
            for c, m in (link.get("measures") or {}).items()
            if {"last", "first", "change", "first_to_last", *whole} & {*m}
        ]
        if not link.get("dated") or (link["repeats"] == "summary" and not side):
            continue
        # None: every column that the tables have then
        columns = side if link["repeats"] == "summary" else link.get("columns")
        if columns is not None and link["repeats"] != "summary":
            columns = [*columns, *(link.get("fill") or [])]
        out.append(
            {
                "tables": link["tables"],
                "on": link["on"] or [],
                "dated": link["dated"],
                "columns": columns,
                "skips": [c for c in side if not whole & {*link["measures"][c]}],
                "to": link.get("to") or first,
                "loose": bool(link.get("loose")),
                "later": link["repeats"] == "summary",
            }
        )
    return out


def _times(combined: dict) -> list[dict]:
    """How tables were matched by time, to notice a new file that ends before the new rows."""
    out = []
    for link in _links(combined):
        if link.get("repeats") and in_time.used(link):
            out.append(
                {
                    k: link.get(k)
                    for k in ("tables", "repeats", "known_by", "dated", "until", "back", "delay", "rows_back")
                }
                | {"to": link.get("to") or combined["base"]}
            )
    return out


def _learned_times(recipe: dict, files: dict[str, Path]) -> list[dict]:
    out = []
    for time in recipe["times"]:
        dates = pl.read_parquet_schema(files[time["to"]])[time["known_by"]].is_temporal()
        back, delay = (in_time.length(time[k], dates) for k in ("back", "delay"))
        out.append({**time, "dates": dates, "back": back, "delay": delay or 0})
    return ps.learn_times(out, files)


def _types(meta: dict, entry: dict) -> dict[str, str]:
    types = {**meta["types"], **{c: t for c, t in entry["types"].items() if c in meta["types"]}}
    return {c: core.read_as(t) for c, t in types.items()}  # a value with one more place still counts


def _signs(store: Store, meta: dict, steps: list[dict]) -> dict[str, list[str]]:
    """The signs of the amounts in a table, such as €, to notice another one in a new file."""
    columns, known = core.amount_columns({"inputs": meta["types"], "steps": steps}), meta.get("signs", {})
    rest = [c for c in columns if c not in known]
    found = core.signs_of(tables.source_rows(store, meta["id"]), rest) if rest else {}
    return {c: known.get(c, found.get(c)) for c in columns}


def _version(store: Store, name: str, was: str) -> dict | None:
    """The import that a table had when the tables were put together. A newer file with the same fixes leaves the earlier
    one in the project until somebody frees up its space."""
    entry = store.table_entry(name)
    for path in (store.path / "data").glob("*/meta.json"):
        meta = tables.snapshot_meta(store, path.parent.name)
        if digest([meta["id"], _types(meta, entry), entry["steps"]]) == was:
            tables.source_file(store, meta["id"])  # says so when its rows were deleted
            return meta
    return None


def _spare(recipe: dict, made: dict, answers: list[str]) -> dict[str, list[str]]:
    """The columns of the tables that hold the answer, by their names in the file. New rows do not have them."""
    out: dict[str, list[str]] = {}
    for answer in answers:
        pairs = made[answer]["from"] if answer in made else [[n, answer] for n in recipe["tables"]]
        for table, column in pairs:
            if part := recipe["tables"].get(table):
                old = {now: c for c, now in core.names_after(part["steps"], part["types"]).items()}
                if column in old and old[column] not in out.setdefault(table, []):
                    out[table].append(old[column])
    return {t: c for t, c in out.items() if c}


def _ignored(recipe: dict, options: dict, made: dict, needed: set[str]) -> dict[str, list[str]]:
    """Columns that new files may lack because the model never sees them: no fix, no connection between the tables and
    no formula names them, and nothing that the model reads was made from them."""
    query = recipe["query"].lower()
    if "combine" in options:
        settings = {k: v for k, v in options["combine"].items() if k not in ("measures", "named")}
        named = json.dumps(settings, ensure_ascii=False).lower()
    elif "reshape" in options or any(w in query for w in ("columns", "pivot", "natural")):
        return {}
    else:
        named = query
    used = {(t, c) for n in needed & made.keys() for t, c in made[n]["from"]}
    out = {}
    for table, part in recipe["tables"].items():
        steps = json.dumps(part["steps"], ensure_ascii=False).lower()
        others = {c.lower() for t, p in recipe["tables"].items() if t != table for c in p["types"]}
        out[table] = [
            c
            for c in part["types"]
            if c not in needed
            and (table, c) not in used
            and c.lower() not in others
            and c.lower() not in named
            and c.lower() not in steps
        ]
    return {t: c for t, c in out.items() if c}


def _read(store: Store, recipe: dict, meta: dict, needed: list[str]) -> dict:
    """Refuse a query that may look across the rows of the first table, by reading it. Returns what has to be looked at
    in new files: the columns that name one row (`keys`), and whether rows are put in an order (`orders`)."""
    part = recipe["tables"][recipe["first"]]
    changed = {c for s in part["steps"] for c in core.changes(s)}
    names = core.names_after(part["steps"], part["types"]).items()
    kept = {now.lower(): c for c, now in names if now not in changed and c not in changed}
    today = dict(names)
    lf, keys = tables.source_rows(store, meta["id"]), []

    def alone(columns: list[str]) -> bool:
        found = sorted({kept[c] for c in columns if c in kept})
        if not found:
            return False
        read = core.cast_table(
            lf, {c: part["types"][c] for c in found}
        )  # "1300 " and "1300.0" can be one number
        if not read.select(pl.struct(found).n_unique() == pl.len()).collect().item():
            return False
        if (key := [today[c] for c in found]) not in keys:
            keys.append(key)
        return True

    orders = one_row.check(recipe["query"], list(recipe["tables"]), needed, alone)
    return {"keys": keys, "orders": orders, "read": needed}


def _try(
    store: Store,
    recipe: dict,
    versions: dict[str, dict],
    needed: dict,
    spare: dict[str, list[str]],
    ignored: dict[str, list[str]],
    folder: Path,
    by_hand: bool,
    has_id: bool,
) -> dict:
    """Refuse a query that gives a row another answer when other rows come with it, by trying it."""
    first, wanted = recipe["first"], list(needed)

    def imported(name: str) -> pl.LazyFrame:
        return tables.source_rows(store, versions[name]["id"])

    named = {n: e["of"] for n, e in recipe.get("earlier", {}).items()}
    current = {
        n for n, meta in versions.items() if meta["id"] == store.table_entry(named.get(n, n))["snapshot"]
    }
    rows, half = _tried(imported(first).head(LOOKED).collect().drop(ROW))
    ready: dict[str, Any] = {}
    for at, name in enumerate(n for n in recipe["tables"] if n != first):
        if name not in current:
            ready[name] = imported(name)
            continue
        ready[name] = folder / f"ready-{at}.parquet"  # the project may keep its rows in another form
        stored.scan(tables.view_path(store, named.get(name, name)), exact=True).sink_parquet(ready[name])

    def result(some: pl.DataFrame, recipe: dict = recipe, blank: dict | None = None) -> pl.DataFrame:
        given = {**ready, first: some.with_row_index(ROW).with_columns(pl.col(ROW).cast(pl.Int64)).lazy()}
        for table, columns in (blank or {}).items():
            lf = given[first] if table == first else imported(table)
            given[table] = lf.drop(columns)
        with tempfile.TemporaryDirectory(prefix="lowcodeml-") as folder:
            path = ps.put_together(recipe, given, Path(folder))
            return pl.read_parquet(path, columns=wanted, glob=False, memory_map=False)

    whole = result(rows)
    if by_hand and not has_id:
        if whole.height != rows.height:
            raise PipelineError(
                f"Some rows of {first} have no row or several after the tables are put together. Set a column that "
                "names the rows as the id, so that everybody sees which answer belongs to which row, and train again.",
                "sources",
            )
        recipe = {**recipe, "each": True}
    if by_hand:
        recipe = _in_order(recipe, lambda other: not ps.differ(whole, result(rows, other)), has_id)
    if rows.height > 1:
        halves = pl.concat([result(rows.filter(half)), result(rows.filter(~half))])
        if different := ps.differ(whole, halves):
            raise PipelineError(
                f"The query looks across the rows of {first}: {different} when other rows come with it. So new files "
                "must be put together first, all at once.",
                "sources",
            )
    # How many rows usually find nothing in another table, from rows of the whole table.
    some = imported(first).gather_every(max(1, versions[first]["rows"] // SAMPLE)).collect().drop(ROW)
    given = {**ready, first: some.with_row_index(ROW).with_columns(pl.col(ROW).cast(pl.Int64)).lazy()}
    with tempfile.TemporaryDirectory(prefix="lowcodeml-") as folder:
        files, work = {}, Path(folder)
        for at, (name, rows_of_it) in enumerate(given.items()):
            files[name] = rows_of_it
            if not isinstance(rows_of_it, Path):
                files[name] = work / f"table-{at}.parquet"
                ps.read_table(name, rows_of_it, recipe).write_parquet(files[name])
        ps.with_new_rows(recipe, files, given, work)
        ps.combine(recipe, files, work / "together.parquet")
        recipe = {**recipe, "times": _learned_times(recipe, files)}
        missed = ps.unmatched(recipe, files, work / "together.parquet", some.height)
        if recipe.get("orders"):
            many = imported(first).head(LOOKED)
            ps.read_table(first, many, recipe).write_parquet(files[first])
            recipe = {**recipe, "ties": _guarded(recipe, files)}
            if column := ps.equal_places(recipe, files, work):
                raise PipelineError(ps.EQUAL.format(column), "sources")
    recipe = {**recipe, "unmatched": {n: [count, some.height] for n, count in missed.items()}}
    both = {t: list(dict.fromkeys([*spare.get(t, []), *ignored.get(t, [])])) for t in recipe["tables"]}
    for absent in ({t: c for t, c in both.items() if c}, spare):
        if absent:
            less = {**recipe, "spare": absent}
            with suppress(PipelineError):
                if not ps.differ(whole, result(rows, less, blank=absent)):
                    return less
    return recipe


def _guarded(recipe: dict, files: dict[str, Path]) -> list[str]:
    with duckdb.connect(":memory:") as empty:
        for name, path in files.items():
            number = (
                f", 0::BIGINT AS {ps.quoted(recipe['row'])}"
                if name == recipe["first"] and "row" in recipe
                else ""
            )
            left_out = f" EXCLUDE ({ROW})" if ROW in pl.read_parquet_schema(path) else ""
            empty.execute(
                f"CREATE TABLE {ps.quoted(name)} AS SELECT *{left_out}{number} FROM read_parquet({ps.as_text(path)}) LIMIT 0"
            )

        def works(query: str) -> bool:
            try:
                empty.sql(query)
            except duckdb.Error:
                return False
            return True

        columns = [c for path in files.values() for c in pl.read_parquet_schema(path) if c != ROW]
        return one_row.guarded(recipe["query"], recipe["read"], columns, works)


def _in_order(recipe: dict, same: Callable[[dict], bool], has_id: bool) -> dict:
    """The recipe with a query that hands on the number of each row, so that every answer stands where its row was.
    `same` tells whether a recipe gives the same rows as this one."""
    if written := one_row.numbered(recipe["query"], list(recipe["tables"]), recipe["columns"]):
        out = {**recipe, "query": written[0], "row": written[1]}
        with suppress(PipelineError):
            if same(out):
                return out
    if has_id:
        return recipe
    raise PipelineError(
        "The query gives its rows in an order of its own, so nobody could see which answer belongs to which row. Set a "
        "column that names the rows as the id, and train again.",
        "sources",
    )


def _tried(df: pl.DataFrame) -> tuple[pl.DataFrame, pl.Series]:
    """Rows to put together whole and in two halves, and which are in the first half: the first ones of the table, and
    for each column some that have the same value in both halves, such as two orders of one customer."""
    half = {at: at % 2 == 0 for at in range(min(TRIED, df.height))}
    for column in df.columns:
        places = (
            df.select(pl.col(column).alias("value"), pl.int_range(pl.len()).alias("at"))
            .drop_nulls("value")
            .group_by("value", maintain_order=True)
            .agg(pl.col("at").head(2))
            .filter(pl.col("at").list.len() == 2)["at"]
        )
        found = sum(
            half.get(a, 0) + half.get(b, 0) == 1 for a, b in places.head(TRIED) if {a, b} <= half.keys()
        )
        for a, b in places:
            if found >= PAIRS:
                break
            if a not in half or b not in half:
                if a not in half:
                    half[a] = not half[b] if b in half else True
                half.setdefault(b, not half[a])
                found += 1
    order = sorted(half)
    return df[order], pl.Series([half[at] for at in order], dtype=pl.Boolean)


# ---- scoring


def recipe_of(folder: Path) -> dict:
    """The recipe beside a model. One from another person's bundle is checked like any query that somebody writes."""
    path = folder / FILE
    if not path.is_file():
        run = read_json(folder / "run.json") if (folder / "run.json").is_file() else {}
        why = (run.get("originals") or {}).get("why")
        raise PipelineError(
            f"This model cannot take the original tables: {why}"
            if why
            else "This model did not learn from tables that were put together, or it is from before this was possible. "
            "Give one file with all columns.",
            "sources",
        )
    recipe = read_json(path)
    if recipe.get("format") in (1, 2) or (recipe.get("orders") and "ties" not in recipe):
        raise PipelineError(
            "This model was trained before the app could tell which queries look across rows, so its answers from "
            "the original tables could be wrong. Train it again, or give one file with all columns.",
            "sources",
        )
    if recipe.get("format") not in (FORMAT, WITH_EARLIER) or recipe["first"] not in recipe["tables"]:
        raise PipelineError(
            "The recipe of the tables is from an incompatible version of Ithax-ML.", "integrity"
        )
    for query in (recipe["query"], *recipe.get("ties", [])):
        sql._check(query)
    return recipe


@contextmanager
def rows_of(
    store: Store | None, folder: Path, given: dict[str, str | Path], options: dict | None = None
) -> Iterator[tuple[pl.LazyFrame, dict]]:
    """The rows for a model, put together from new rows of the original tables, and what is said about them."""
    with tempfile.TemporaryDirectory(prefix="lowcodeml-") as work:
        yield open_originals(store, folder, given, options)(Path(work))


def _by_time(query: str) -> bool:
    """Whether Combine tables wrote this query and matched rows by time."""
    return '"__nr"' in query and any(w in query for w in (" AS known", '"__at"', ") o\n    ON "))


def open_originals(
    store: Store | None, folder: Path, given: dict[str, str | Path], options: dict | None = None
) -> Callable[[Path], tuple[pl.LazyFrame, dict]]:
    """How `score_file` gets its rows from the original tables. `given` names a file or a table of the project for each;
    one that is left out is the table of that name in the project, except for the first."""
    recipe = recipe_of(folder)
    known = store.manifest()["tables"] if store else {}
    if strange := [n for n in given if n not in recipe["tables"]]:
        raise PipelineError(
            f"This model does not know a table {', '.join(strange)}. It learned from {', '.join(recipe['tables'])}.",
            "usage",
        )
    given = {n: str(given[n]) if given.get(n) else None for n in recipe["tables"]}
    # The earlier rows of a table are those that the project has of it.
    own = {n: recipe["earlier"][n]["of"] if n in recipe.get("earlier", {}) else n for n in recipe["tables"]}
    for name in recipe["tables"]:
        if not given[name] and (name == recipe["first"] or own[name] not in known):
            raise PipelineError(f"Give the new rows of {name}: a file, or a table of the project.", "usage")

    def rows(work: Path) -> tuple[pl.LazyFrame, dict]:
        from .scoring import open_source

        found, sources, notes = {}, {}, []
        for at, (name, source) in enumerate(given.items()):
            table = source or own[name]
            if table in known:
                meta = tables.table_meta(store, table)
                part = recipe["tables"][name]
                shown = as_shown.rows(
                    store, table, part["types"], part["steps"], answered=name == recipe["first"]
                )
                found[name], origin = shown.lf, meta["source"]
                if shown.names:
                    found[name] = shown.named
                notes += shown.notes
                if shown.fixes:
                    origin = {**origin, "fixes": shown.fixes}
                if not source:
                    day = str(meta.get("imported") or "")[:10]
                    what = f"{name} is" if name == table else f"The earlier rows are those of {table},"
                    notes.append(f"{what} the table in the project{f', imported {day}' if day else ''}.")
            else:
                (work / f"in-{at}").mkdir()
                found[name], origin = open_source(Path(table), work / f"in-{at}", options or {})
            sources[name] = {k: origin[k] for k in ("name", "sha256", "fixes") if k in origin}
        unusual: dict[str, str] = {}
        together = ps.put_together(recipe, found, work, unusual)
        if words := unusual.pop(ps.MOMENT, None):  # nothing that differs from the training, so no drift
            notes.append(words)
        notes += unusual.values()
        if "times" not in recipe and _by_time(recipe["query"]):
            notes.append(
                "This model was trained before the app could notice that a table ends before the new rows. Look yourself "
                "whether each table reaches up to them, or train it again."
            )
        first = recipe["first"]
        before = found[first].select(pl.len()).collect().item()
        after = pl.scan_parquet(together, glob=False).select(pl.len()).collect().item()
        if before != after:
            more = "no row or several" if after > before else "no row"
            notes.append(
                f"{first} has {before:,} rows and the predictions have {after:,}: some have {more} after the tables "
                "are put together."
            )
        said = {
            "name": ", ".join(s["name"] for s in sources.values()),
            "sha256": digest(sources, 64) if len(sources) > 1 else sources[first]["sha256"],
            "sources": sources,
            "notes": notes,
            "unusual": unusual,
            "learned": sources[first]["sha256"] == recipe["tables"][first]["sha256"],
        }
        return core.scan(together), said

    return rows
