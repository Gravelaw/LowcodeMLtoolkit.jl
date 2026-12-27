"""Predict from the original tables: a model of a combined table takes new files of the tables behind it (FE-19).

`remember` looks at training whether that is possible and keeps the recipe beside the model: the query, and the types
and fixes of each table, never rows. `open_originals` puts new files together for scoring. The work itself is in
`portable_sources.py`, which exports take along.
"""

from __future__ import annotations

import json
import tempfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import duckdb
import polars as pl

from . import data as tables
from . import portable as core
from . import portable_sources as ps
from . import sql
from . import store_files as stored
from .portable import ROW, PipelineError
from .project import Store, digest, read_json, write_json

FILE = "sources.json"
OWN_NAMES = "With the original tables, every column needs the name it had. Rename it in the file."
TRIED = 200  # rows of the first table that are put together whole and in two halves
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
        }
        for name, t in recipe["tables"].items()
    ]


def _checked(store: Store, meta: dict, spec: dict) -> dict:
    recipe, versions = _recipe(store, meta)
    needed = core.read_inputs(spec)
    answers = [] if spec["task"] in core.PATTERN_TASKS else core.answer_columns(spec)
    names = {now: c for c, now in core.names_after(spec["steps"], recipe["columns"]).items()}
    answers = [names[a] for a in answers if a in names]
    key = digest([recipe, sorted(needed), answers])  # the same table is trained on many times
    kept = store.path / "data" / meta["id"] / f"sources-{key[:16]}.json"
    if kept.is_file():
        said = read_json(kept)
        if "why" in said:
            raise PipelineError(said["why"], "sources")
        return said
    try:
        spare = _spare(store, recipe, meta["source"].get("made", {}), answers)
        with tempfile.TemporaryDirectory(prefix="lowcodeml-") as folder:
            found = _try(store, recipe, versions, needed, spare, Path(folder))
    except PipelineError as error:
        write_json(kept, {"why": str(error)})
        raise
    write_json(kept, found)
    return found


def _recipe(store: Store, meta: dict) -> tuple[dict, dict[str, dict]]:
    """What is kept beside the model, and the import of each table that it learned from."""
    query, inputs = meta["options"]["sql"], meta["source"]["inputs"]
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
    first = first_table(query, list(parts))
    if filled := [
        c
        for s in parts[first]["steps"]
        if s["op"] == "fill" and s.get("how") and not core.reads_neighbours(s)
        for c in s["columns"]
    ]:
        raise PipelineError(
            f"Blanks of {', '.join(filled)} in {first} were filled from all of its rows, which new files do not have. "
            "Leave them blank there and let the preparation of the model fill them.",
            "sources",
        )
    recipe = {
        "format": 1,
        "query": query,
        "first": first,
        "columns": meta["columns"],
        "tables": parts,
        "spare": {},
    }
    return recipe, versions


def _types(meta: dict, entry: dict) -> dict[str, str]:
    return {**meta["types"], **{c: t for c, t in entry["types"].items() if c in meta["types"]}}


def _signs(store: Store, meta: dict, steps: list[dict]) -> dict[str, list[str]]:
    """The signs of the amounts in a table, such as €, to notice another one in a new file."""
    columns, known = core.amount_columns({"inputs": meta["types"], "steps": steps}), meta.get("signs", {})
    rest = [c for c in columns if c not in known]
    found = (
        core.signs_of(stored.scan_source(tables.source_file(store, meta["id"]), meta["dialect"]), rest)
        if rest
        else {}
    )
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


def first_table(query: str, names: list[str]) -> str:
    """The table whose rows the result has: the first one that the query reads from."""
    with duckdb.connect(":memory:") as parser:
        parsed = json.loads(
            parser.execute(
                "SELECT json_serialize_sql(?::VARCHAR, skip_null := true, skip_empty := true)", [query]
            ).fetchone()[0]
        )
    folded = {n.lower(): n for n in names}

    def look(node: dict, known: dict[str, dict]) -> str | None:
        known = {
            **known,
            **{e["key"].lower(): e["value"]["query_node"] for e in node.get("cte_map", {}).get("map", [])},
        }
        if node["type"] != "SELECT_NODE":
            raise PipelineError(
                "The query puts rows of several tables under each other. New rows of one of them can be scored as they "
                "are.",
                "sources",
            )
        part = node.get("from_table", {})
        while part.get("type") == "JOIN":
            part = part["left"]
        if part.get("type") == "SUBQUERY":
            return look(part["subquery"]["node"], known)
        name = str(part.get("table_name", "")).lower()
        if name in known:
            return look(known[name], {k: v for k, v in known.items() if k != name})
        return folded.get(name)

    if not (found := look(parsed["statements"][0]["node"], {})):
        raise PipelineError("It is not clear which table the rows of the query come from.", "sources")
    return found


def _spare(store: Store, recipe: dict, made: dict, answers: list[str]) -> dict[str, list[str]]:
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


def _try(
    store: Store,
    recipe: dict,
    versions: dict[str, dict],
    needed: dict,
    spare: dict[str, list[str]],
    folder: Path,
) -> dict:
    """Refuse a query that gives a row another answer when other rows come with it, by trying it."""
    first, wanted = recipe["first"], list(needed)

    def imported(name: str) -> pl.LazyFrame:
        return stored.scan_source(tables.source_file(store, versions[name]["id"]), versions[name]["dialect"])

    current = {n for n, meta in versions.items() if meta["id"] == store.table_entry(n)["snapshot"]}
    rows = imported(first).head(TRIED).collect().drop(ROW)
    ready: dict[str, Any] = {}
    for at, name in enumerate(n for n in recipe["tables"] if n != first):
        if name not in current:
            ready[name] = imported(name)
            continue
        ready[name] = folder / f"ready-{at}.parquet"  # the project may keep its rows in another form
        stored.scan(tables.view_path(store, name)).sink_parquet(ready[name])

    def result(some: pl.DataFrame, recipe: dict = recipe, blank: bool = False) -> pl.DataFrame:
        given = {**ready, first: some.with_row_index(ROW).with_columns(pl.col(ROW).cast(pl.Int64)).lazy()}
        if blank:
            for table, columns in spare.items():
                lf = given[first] if table == first else imported(table)
                given[table] = lf.drop(columns)
        with tempfile.TemporaryDirectory(prefix="lowcodeml-") as folder:
            path = ps.put_together(recipe, given, Path(folder))
            return pl.read_parquet(path, columns=wanted, glob=False, memory_map=False)

    whole = result(rows)
    if rows.height > 1:
        halves = pl.concat([result(rows.gather_every(2)), result(rows.gather_every(2, 1))])
        if different := _differ(whole, halves):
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
        ps.combine(recipe, files, work / "together.parquet")
        missed = ps.unmatched(recipe, files, work / "together.parquet", some.height)
    recipe = {**recipe, "unmatched": {n: [count, some.height] for n, count in missed.items()}}
    if spare:
        less = {**recipe, "spare": spare}
        try:
            same = not _differ(whole, result(rows, less, blank=True))
        except PipelineError:
            same = False
        if same:
            return less
    return recipe


def _differ(one: pl.DataFrame, other: pl.DataFrame) -> str | None:
    """What is not the same in two tables whose rows may lie in another order, up to the last digits."""
    if one.height != other.height:
        return "there are more or fewer rows"
    numbers = [c for c, t in one.schema.items() if t.is_float()]
    by = [c for c in one.columns if c not in numbers]
    keys = [*map(pl.col, by), *(pl.col(c).round_sig_figs(6) for c in numbers)]
    one, other = (f.sort(keys, nulls_last=True) if keys else f for f in (one, other))
    for c in one.columns:
        a, b = one[c], other[c]
        if c in numbers:
            a, b = a.fill_nan(None), b.fill_nan(None)
            both = pl.DataFrame({"a": a, "b": b}).drop_nulls()
            near = (pl.col("a") - pl.col("b")).abs() <= 1e-9 * pl.max_horizontal(1.0, pl.col("a").abs())
            same = a.is_null().equals(b.is_null()) and both.select(near.all()).item()
        else:
            same = a.equals(b, null_equal=True)
        if not same:
            return f"{c} changes"
    return None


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
    if recipe.get("format") != 1 or recipe["first"] not in recipe["tables"]:
        raise PipelineError(
            "The recipe of the tables is from an incompatible version of Ithax-ML.", "integrity"
        )
    sql._check(recipe["query"])
    return recipe


@contextmanager
def rows_of(
    store: Store | None, folder: Path, given: dict[str, str | Path], options: dict | None = None
) -> Iterator[tuple[pl.LazyFrame, dict]]:
    """The rows for a model, put together from new rows of the original tables, and what is said about them."""
    with tempfile.TemporaryDirectory(prefix="lowcodeml-") as work:
        yield open_originals(store, folder, given, options)(Path(work))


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
    for name in recipe["tables"]:
        if not given[name] and (name == recipe["first"] or name not in known):
            raise PipelineError(f"Give the new rows of {name}: a file, or a table of the project.", "usage")

    def rows(work: Path) -> tuple[pl.LazyFrame, dict]:
        from .scoring import open_source

        found, sources, notes = {}, {}, []
        for at, (name, source) in enumerate(given.items()):
            table = source or name
            if table in known:
                meta = tables.table_meta(store, table)
                found[name], origin = tables.source_scan(store, table), meta["source"]
                if not source:
                    day = str(meta.get("imported") or "")[:10]
                    notes.append(f"{name} is the table in the project{f', imported {day}' if day else ''}.")
            else:
                (work / f"in-{at}").mkdir()
                found[name], origin = open_source(Path(table), work / f"in-{at}", options or {})
            sources[name] = {"name": origin["name"], "sha256": origin["sha256"]}
        unusual: dict[str, str] = {}
        together = ps.put_together(recipe, found, work, unusual)
        notes += unusual.values()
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
