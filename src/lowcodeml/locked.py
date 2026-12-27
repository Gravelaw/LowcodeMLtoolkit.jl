"""Test rows that stand in another table too: a newer version of the file, a joined table, a filtered copy or a saved
query. They are found by their values and stay out there as well. Row numbers of what is found are kept, never values."""

from __future__ import annotations

import json
import re
import uuid
from pathlib import Path

import polars as pl

from . import data as tables
from . import portable as core
from . import renames
from .portable import FOLD, ROW
from .project import Store, digest, read_json, replace

ENOUGH = 0.5  # of the test rows, before a file counts as a newer version
TOO_MANY = 2  # times as many rows as expected: then rows cannot be told apart by their values
KEY = "__test_row"
APART = 0.95  # of the test rows differ from each other in the columns by which they are looked for


def candidates(manifest: dict, table: str, also: dict[str, str] | None = None) -> dict[str, str]:
    """The splits whose test rows this table can hold, by the table they were made from. `also` are locks of a table
    that is just being replaced."""
    before = manifest["tables"].get(table, {}).get("locked", {}).get("from", {})
    known = {name: found["split"] for name, found in before.items()} | (also or {})
    return known | {name: split for name, split in tables.locks(manifest).items() if name != table}


def find(
    store: Store, meta: dict, rows: pl.LazyFrame, splits: dict[str, str], own: list[str] | None = None
) -> dict | None:
    """Which rows of an imported table are test rows of these splits. `rows` are as imported, with row numbers.

    `own` are the splits of tables with the very same rows, for a table that has test rows itself: of another table it
    leaves out what is found, and nothing is hidden or asked."""
    parts, facts, hidden, unclear, ask = [], {}, set(), [], []
    for name, split_id in splits.items():
        folder = store.path / "splits" / split_id
        if not (folder / "split.json").is_file() or not (folder / "test.parquet").is_file():
            continue
        split = read_json(folder / "split.json")
        if split_id in (own or []) and split["rows"]["test"]:
            here = _rows_of(pl.scan_parquet(folder / "test.parquet", glob=False), ROW)
            parts.append(here)
            facts[name] = {"split": split_id, "found": here.len(), "of": here.len(), "related": True}
            continue
        if split["snapshot"] == meta["id"] or not split["rows"]["test"]:
            continue  # the very same rows: they are locked by their number
        files = tables.origins(meta)
        related = any(split_id not in files[sha] for sha in files.keys() & split.get("origins", {}).keys())
        found = _match(store, rows, split, related)
        total, of = split["rows"]["test"] + split["rows"]["dev"] + split["excluded"], split["rows"]["test"]
        times = _uses(store, meta, split) if related and own is None else 0
        if found is None:
            if not times:
                continue  # nothing of the target is in it
            if (found := _match_without_target(store, rows, split)) is None:
                ask.append(name)
                continue
        here, seen, target = found
        share = here.len() / max(meta["rows"], 1)
        if related:
            # A filter keeps about the same share of the test rows as of the others. Far from it, values were changed.
            usual = of / max(total, 1)
            slack = 5 / max(meta["rows"], 1)
            if not usual / TOO_MANY - slack <= share <= max(TOO_MANY * usual, 0.5) + slack:
                if own is not None:
                    continue
                if target is None or times > 1 or hidden | {target, ROW} >= set(rows.collect_schema()):
                    ask.append(name)  # what comes from the target can have another name here
                if target is None:
                    continue
                hidden.add(target)
                unclear.append(name)
        elif seen < ENOUGH * of:
            continue
        elif here.len() > TOO_MANY * of:
            if own is not None:
                continue
            unclear.append(name)
            facts[name] = {"split": split_id, "found": seen, "of": of, "unclear": True}
            continue
        parts.append(here)
        facts[name] = {"split": split_id, "found": seen, "of": of, "related": related}
    if not facts and not hidden and not ask:
        return None
    rows_ = pl.concat(parts).unique().sort() if parts else pl.Series(ROW, [], pl.UInt32)
    return {
        "id": _keep(store, rows_),
        "rows": rows_.len(),
        "from": facts,
        **({"hidden": sorted(hidden)} if hidden else {}),
        **({"unclear": unclear} if unclear else {}),
        **({"ask": ask} if ask else {}),
    }


def _match_without_target(
    store: Store, rows: pl.LazyFrame, split: dict
) -> tuple[pl.Series, int, None] | None:
    """The same for a query that gave the target another name or made something of it: by the other columns, when they
    tell the test rows apart."""
    columns = [c for c in rows.collect_schema() if c != ROW]
    here, seen = [], []
    for variant, target in _variants(store, split, True):
        common = [c for c in columns if c in variant.collect_schema() and c != target]
        if len(common) < 2:
            continue
        one, two = _comparable(rows, variant.rename({ROW: KEY}), common)
        kinds, count = two.select(pl.struct(common).n_unique(), pl.len()).collect().row(0)
        if kinds < APART * count:
            continue
        here.append(_rows_of(one.join(two, on=common, how="semi", nulls_equal=True), ROW))
        seen.append(_rows_of(two.join(one, on=common, how="semi", nulls_equal=True), KEY))
    return (pl.concat(here).unique(), pl.concat(seen).n_unique(), None) if here else None


def _uses(store: Store, meta: dict, split: dict) -> int:
    """How often the recipe of a table takes the target of a split, directly or through a table between. 0 when nothing
    of the target can be in it. In doubt it counts as taken."""
    names = {target for _, target in _variants(store, split, True)}
    known, source, options = store.manifest()["tables"], meta["source"], meta["options"]
    made_from = {**source.get("inputs", {}), **source.get("made_from", {})}
    copied = source.get("copied")
    if copied:
        made_from.setdefault(copied["table"], None)
    for name, was in made_from.items():
        if name not in known:
            return 2
        there = tables.table_meta(store, name)
        if not tables.origins(there).keys() & split.get("origins", {}).keys():
            continue
        steps = known[name]["steps"]
        if was and was != tables.fingerprint(store, name) and any(s["op"] == "rename" for s in steps):
            return 2  # the query can have asked for a name from before
        between = name != split["table"] and there["id"] != split["snapshot"]
        has_it = names & {*tables.table_types(store, name), *there["columns"]}
        if between and not has_it and _uses(store, there, split):
            return 2
    recipe = json.dumps([options, copied], ensure_ascii=False, default=str)
    sql = "" if options.keys() & {"combine", "reshape"} else options.get("sql") or ""
    for name in names:  # a column that is only left out is not taken
        word = re.escape(name)
        for left_out in (
            rf'\bexclude\s*\([^)]*(?<!\w)"?{word}"?(?!\w)[^)]*\)',
            rf'\bexclude\s+"?{word}"?(?!\w)',
        ):
            sql = re.sub(rf"(\w+\.)?\*\s*{left_out}", " ", sql, flags=re.IGNORECASE)
    if sql:
        recipe = sql
    times = sum(len(re.findall(rf"(?<!\w){re.escape(n)}(?!\w)", recipe, re.IGNORECASE)) for n in names)
    return times + len(_EVERY.findall(sql))


# Where a query takes every column without naming it: SELECT *, t.*, COLUMNS(...), UNPIVOT, or FROM alone.
_EVERY = re.compile(
    r"\bselect\s+(?:distinct\s+|all\s+)?\*|[,.]\s*\*|\bcolumns\s*\(|\bunpivot\b|\bpivot\b"
    r"|(?:^|\(|\bunion|\ball)\s*from\b",
    re.IGNORECASE,
)


def _match(store: Store, rows: pl.LazyFrame, split: dict, related: bool) -> tuple[pl.Series, int, str] | None:
    """Row numbers of the test rows in `rows`, how many different test rows they are, and what the target is called
    there. None if the two tables cannot hold the same rows."""
    columns = [c for c in rows.collect_schema() if c != ROW]
    here, seen, called = [], [], None
    for variant, target in _variants(store, split, related):
        theirs = [c for c in variant.collect_schema() if c != ROW]
        common = [c for c in columns if c in theirs]
        if target not in common or not _same_kind(columns, theirs, common, related):
            continue
        called = target
        one, two = _comparable(rows, variant.rename({ROW: KEY}), common)
        here.append(_rows_of(one.join(two, on=common, how="semi", nulls_equal=True), ROW))
        seen.append(_rows_of(two.join(one, on=common, how="semi", nulls_equal=True), KEY))
    return (pl.concat(here).unique(), pl.concat(seen).n_unique(), called) if called else None


def _variants(store: Store, split: dict, related: bool) -> list[tuple[pl.LazyFrame, str]]:
    """The test rows as another table can hold them, each with the name of the target: as they were in the file, and
    after the cleaning. A fix can have given columns new names, before the split or since."""
    test = pl.scan_parquet(store.path / "splits" / split["id"] / "test.parquet", glob=False)
    test, target = test.drop(FOLD, strict=False), split["target"]
    columns = tables.snapshot_meta(store, split["snapshot"])["columns"]
    then = core.names_after(split["steps"], columns)
    out = []
    if (imported := _imported(store, split)) is not None:
        rows = imported.join(test.select(ROW), on=ROW, how="semi")
        out.append((rows, {n: c for c, n in then.items()}.get(target, target)))
        if any(c != n for c, n in then.items()):
            out.append((rows.rename(then), target))
    if related:  # joins and queries read the cleaned rows
        out.append((test, target))
    entry = store.manifest()["tables"].get(split["table"])
    since = {}
    if entry and entry["snapshot"] == split["snapshot"]:
        since = renames.changed(split["steps"], entry["steps"], columns)
    if since:
        in_file = {c: since.get(n, n) for c, n in then.items()}
        if imported is not None:
            out.append((rows.rename(in_file), since.get(target, target)))
        if related:
            there = test.collect_schema()
            names = {a: b for a, b in since.items() if a in there}
            out.append((test.rename(names), since.get(target, target)))
    return out


def _same_kind(ours: list[str], theirs: list[str], common: list[str], related: bool) -> bool:
    """Whether two tables have enough columns in common to look for the same rows. A newer file can have a column more
    or fewer, and the split may be of a table to which others were joined."""
    if related:
        return len(common) >= 2
    fewer = min(len(ours), len(theirs))
    return len(common) == fewer and (fewer >= 3 or len(ours) == len(theirs))


def _rows_of(lf: pl.LazyFrame, column: str) -> pl.Series:
    return lf.select(pl.col(column).cast(pl.UInt32).alias(ROW)).collect(engine="streaming")[ROW]


def _imported(store: Store, split: dict) -> pl.LazyFrame | None:
    """The table of a split as it was read from its file, before any cleaning. None when the file was deleted."""
    meta = tables.snapshot_meta(store, split["snapshot"])
    path = store.path / "data" / split["snapshot"] / meta["file"]
    return core.cast_table(core.scan(path, meta["dialect"]), meta["types"]) if path.is_file() else None


def _comparable(
    one: pl.LazyFrame, two: pl.LazyFrame, columns: list[str]
) -> tuple[pl.LazyFrame, pl.LazyFrame]:
    """The same columns in the same types: 5 in one file is 5.0 in the next, when that has a 5.5 further down."""
    a, b = one.collect_schema(), two.collect_schema()

    def plain(column: str) -> pl.Expr:
        if a[column].is_numeric() and b[column].is_numeric():
            return pl.col(column).cast(pl.Float64)
        return pl.col(column) if a[column] == b[column] else pl.col(column).cast(pl.String)

    each = [plain(c) for c in columns]
    return one.select(ROW, *each), two.select(KEY, *each)


def _keep(store: Store, rows: pl.Series) -> str:
    name = digest([rows.len(), *map(int, rows)])
    path = file_of(store, name)
    if not path.exists():
        path.parent.mkdir(exist_ok=True)
        temporary = path.with_name(f"{uuid.uuid4().hex}.tmp")
        rows.to_frame(ROW).write_parquet(temporary)
        replace(temporary, path)
    return name


def file_of(store: Store, name: str) -> Path:
    return store.path / "locked" / f"{name}.parquet"


def words(name: str, found: dict | None) -> list[str]:
    """What a person reads about it when a table comes in."""
    said = []
    for source, f in (found or {}).get("from", {}).items():
        whose = "the table that it replaces" if source == name else source
        if f.get("unclear"):
            said.append(
                f"This looks like a newer version of {whose}, but its test rows cannot be told apart from others with "
                "the same values, so none are locked here. Set test rows aside again for this table."
            )
        elif not f["related"]:
            said.append(
                f"This looks like a newer version of {whose}. {f['found']:,} of its {f['of']:,} test rows were found "
                "and are locked. Rows with changed values are not recognised."
            )
    return said


def for_others(store: Store, table: str, split_id: str) -> dict[str, dict | None]:
    """After a split of `table`: which test rows of others are locked now in every table. One with test rows of its own
    leaves out those of the others too, so that no split opens what another one locked."""
    manifest = store.manifest()
    after = {**manifest, "locks": {**tables.locks(manifest), table: split_id}}
    after["active_split"] = {"id": split_id, "table": table}
    out = {}
    for name in manifest["tables"]:
        meta = tables.table_meta(store, name)
        if not (store.path / "data" / meta["id"] / meta["file"]).is_file():
            continue
        rows = core.cast_table(tables.source_scan(store, name), meta["types"])
        splits, own = candidates(after, name), None
        if name in after["locks"]:
            splits.pop(name, None)
            own = [
                s
                for other, s in splits.items()
                if other in manifest["tables"] and tables.rows_alike(store, name, other)
            ]
        out[name] = find(store, meta, rows, splits, own)
    return out
