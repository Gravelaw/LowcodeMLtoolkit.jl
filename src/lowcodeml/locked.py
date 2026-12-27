"""Test rows that stand in another table too: a newer version of the file, a joined table, a filtered copy or a saved
query. They are found by the columns that name a row and by their values, and stay out there as well. Row numbers of what
is found are kept, never values.

A pipeline goes on when some are not found any more. Its table then has a question, `unsure` in the manifest: they may be
among its rows, so nothing learns from it until a person sets test rows aside again or says why the rows can be used."""

from __future__ import annotations

import uuid
from pathlib import Path

import polars as pl

from . import data as tables
from . import portable as core
from . import renames, taken
from .portable import FOLD, ROW, PipelineError
from .project import Store, digest, now, read_json, replace

ENOUGH = 0.5  # of the test rows, before a file counts as a newer version
TOO_MANY = 2  # times as many rows as expected: then rows cannot be told apart by their values
KEY = "__test_row"
UNSURE = "test_rows_unsure"  # the code of what a table with an open question refuses
APART = 0.95  # of the test rows differ from each other in the columns by which they are looked for


def candidates(manifest: dict, table: str, also: dict[str, str] | None = None) -> dict[str, str]:
    """The splits whose test rows this table can hold, by the table they were made from. `also` are locks of a table
    that is just being replaced."""
    before = manifest["tables"].get(table, {}).get("locked", {}).get("from", {})
    known = {name: found["split"] for name, found in before.items()} | (also or {})
    return known | {name: split for name, split in tables.locks(manifest).items() if name != table}


def lost(manifest: dict, table: str, snapshot: str, held: dict | None, of: dict[str, int]) -> dict | None:
    """The `table` whose test rows were in this one and are not all found for certain in the rows that replace it, with
    how many are `missing` `of` all. A changed row looks like a new one, so each that is missing may be among those
    that would be shown. `of` has the number of test rows by split."""
    entry = manifest["tables"].get(table)
    if not entry or entry["snapshot"] == snapshot:
        return None
    before = {**entry.get("locked", {}).get("from", {})}
    if own := tables.locks(manifest).get(table):
        before[table] = own
    now, unclear = (held or {}).get("from", {}), {*(held or {}).get("unclear", ())}
    for name, was in before.items():
        known = was["found"] if isinstance(was, dict) else of[was]
        seen = 0 if name in unclear else _accounted(now.get(name), known)
        if seen < known:
            return {"table": name, "missing": known - seen, "of": known}
    return None


def _accounted(found: dict | None, known: int) -> int:
    """Of so many `known` test rows, how many are found or are gone for certain. An id that names each row says so: a test
    row whose id did not come is not among the rows."""
    if not found or found.get("unclear"):
        return 0
    return known if found.get("by_id") else found["found"]


def doubts(manifest: dict, table: str, entry: dict) -> dict | None:
    """The test rows that were in a table and are not found among the rows of its new `entry`, by the table they were set
    aside in. What was open before stays open until they are all there again. None when nothing is in doubt."""
    before, out = manifest["tables"].get(table, {}), {}
    if before.get("snapshot") == entry["snapshot"]:
        return before.get("unsure")
    was = {
        n: {"split": f["split"], "of": f["found"]}
        for n, f in before.get("locked", {}).get("from", {}).items()
    }
    was |= before.get("unsure", {}).get("from", {})
    held = entry.get("locked", {})
    for name, known in was.items():
        seen = (
            0 if name in held.get("unclear", ()) else _accounted(held.get("from", {}).get(name), known["of"])
        )
        if seen < known["of"]:
            out[name] = {"split": known["split"], "missing": known["of"] - seen, "of": known["of"]}
    return {"since": before.get("unsure", {}).get("since") or now(), "from": out} if out else None


def question(manifest: dict, table: str) -> dict | None:
    """What is not known about the test rows in a table, with one sentence for a person. Test rows that nobody keeps
    aside any more are no question."""
    kept, found = {*tables.locks(manifest).values()}, manifest["tables"].get(table, {}).get("unsure")
    if not found or not (of := {n: f for n, f in found["from"].items() if f["split"] in kept}):
        return None
    name, most = max(of.items(), key=lambda one: one[1]["missing"])
    n = most["missing"]
    return {
        "table": table,
        "since": found["since"],
        "missing": n,
        "of": most["of"],
        "aside_in": name,
        "splits": [f["split"] for f in of.values()],
        "says": f"{n:,} of the {most['of']:,} test rows set aside in {name} {'was' if n == 1 else 'were'} not found among the "
        f"new rows of {table}. They are gone, or a value in them changed, and then they are among these rows.",
    }


def aside(store: Store, table: str) -> dict | None:
    """How many rows of a table without test rows of its own are test rows elsewhere, for whoever sets some aside here."""
    found = tables.locks(store.manifest())
    if table in found or not (split_id := tables.lock_of(store, table)):
        return None
    held = tables.held_rows(store, table)
    split = read_json(store.path / "splits" / split_id / "split.json")
    rows = tables.test_count(store, table, split)
    return {"rows": rows, "in": list(held["from"]) if held else [split["table"]]} if rows else None


def sure(store: Store, table: str) -> None:
    """Refuse to learn from a table that may show test rows."""
    if asked := question(store.manifest(), table):
        raise PipelineError(
            f"{asked['says']} So nothing learns from {table} until a person sets test rows aside again or says why these "
            f'rows can be used. On the command line: ithax-ml split {table}, or ithax-ml accept-rows {table} "REASON".',
            UNSURE,
            [asked],
        )


def accept(store: Store, table: str, reason: str) -> dict:
    """A person says why the rows of a table can be used although test rows may be among them. That is kept in the log,
    and holds for every table with the same question."""
    if not reason.strip():
        raise PipelineError(
            "Write why these rows can be used. It is kept in the log of the project.", "usage"
        )
    asked = question(store.manifest(), table)
    if not asked:
        raise PipelineError(f"Nothing is asked about the test rows of {table}.", "not_found")

    def change(manifest: dict) -> None:
        settle(manifest, asked["splits"])
        of = tables.locks(manifest)
        for entry in manifest["tables"].values():  # whoever may learn from these rows may look at them, too
            held = entry.get("locked") or {}
            if held.get("ask") and {of.get(n) for n in held["ask"]} <= {*asked["splits"]}:
                held["fine"] = True

    store.update(change)
    reason = reason.strip()[:500]
    store.audit("rows accepted", table=table, missing=asked["missing"], of=asked["of"], reason=reason)
    return {"accepted": table, "reason": reason}


def settle(manifest: dict, splits: list[str]) -> None:
    """Close the question about the test rows of these splits, in every table."""
    for entry in manifest["tables"].values():
        if "unsure" in entry:
            left = {n: f for n, f in entry["unsure"]["from"].items() if f["split"] not in splits}
            if left:
                entry["unsure"]["from"] = left
            else:
                entry.pop("unsure")


def carried(manifest: dict, table: str, source: dict) -> dict | None:
    """The question that a new table has from the start: that of the table it replaces, and of those it is made from."""
    made_of = [*source.get("inputs", {}), *source.get("made_from", {})]
    made_of += [source["copied"]["table"]] if "copied" in source else []
    found = [f for n in (*made_of, table) if (f := manifest["tables"].get(n, {}).get("unsure"))]
    if not found:
        return None
    return {
        "since": min(f["since"] for f in found),
        "from": {n: v for f in found for n, v in f["from"].items()},
    }


def _named_by(store: Store, table: str, meta: dict) -> list[list[str]]:
    """The columns that name a row of a table, as somebody or its database said, under the names of the file."""
    manifest = store.manifest()
    entry, out = manifest["tables"].get(table, {}), []
    for pipeline in manifest.get("pipelines", {}).values():
        if how := pipeline.get("changed_only", {}).get(table):
            out.append(how["id"])
    if key := meta["source"].get("remote", {}).get("key"):
        out.append(key)
    if key := (meta["source"].get("live") or [{}])[0].get("key"):
        here = {there: c for c, there in own_names(meta).items()}
        out += [[here[c] for c in key]] if {*key} <= {*here} else []
    if entry:
        in_file = {n: c for c, n in core.names_after(entry["steps"], meta["columns"]).items()}
        said = [[c for c, r in entry["roles"].items() if r == "id"]]
        said += [
            rule["unique"] for rule in entry.get("rules", []) if rule.get("unique") and not rule.get("when")
        ]
        out += [[in_file.get(c, c) for c in columns] for columns in said if columns]
    return [list(c) for c in dict.fromkeys(tuple(c) for c in out) if {*c} <= {*meta["columns"]}]


def own_names(meta: dict) -> dict[str, str]:
    """For a copy, or a kept answer whose rows are the rows of one table of a database: what its columns are called
    there."""
    if copy := meta["source"].get("remote"):
        return {c: copy.get("named", {}).get(c, c) for c in meta["columns"]}
    asked = meta["source"].get("live") or []
    named = (asked[0].get("named") if len(asked) == 1 else None) or {}
    spelled = {c.lower(): c for c in meta["columns"]}
    return {spelled[n.lower()]: there for n, there in named.items() if n.lower() in spelled}


def _one_each(rows: pl.LazyFrame, columns: list[str]) -> bool:
    """Whether these columns are never blank and name each row once."""
    blank = pl.any_horizontal(pl.col(columns).is_null()).any()
    found = rows.select(pl.len(), pl.struct(columns).n_unique().alias("n"), blank=blank)
    count, different, empty = found.collect(engine="streaming").row(0)
    return count == different and not empty


def find(
    store: Store,
    meta: dict,
    rows: pl.LazyFrame,
    splits: dict[str, str],
    table: str,
    own: list[str] | None = None,
) -> dict | None:
    """Which rows of an imported table are test rows of these splits. `rows` are as imported, with row numbers. `table` is
    the name that it has or gets.

    `own` are the splits of tables with the very same rows, for a table that has test rows itself: of another table it
    leaves out what is found, and nothing is hidden or asked."""
    parts, facts, hidden, unclear, ask = [], {}, set(), [], []
    named_by = [c for c in _named_by(store, table, meta) if _one_each(rows, c)] if splits else []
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
        related = _related(meta, split)
        if name != table and own is None and _same_server(store, meta, split):
            if (found := _of_server(store, meta, rows, split, named_by)) is None:
                ask.append(name)
            elif found[0].len():
                parts.append(found[0])
                facts[name] = {
                    "split": split_id,
                    "found": found[1],
                    "of": split["rows"]["test"],
                    "related": True,
                }
                facts[name] |= {"by_id": True} if found[3] else {}
            continue
        found = _match(store, rows, split, related, named_by)
        total, of = split["rows"]["test"] + split["rows"]["dev"] + split["excluded"], split["rows"]["test"]
        usual = of / max(total, 1)
        times, moved = 0, False
        if related:
            times, moved = taken.uses(
                store, meta, split, {target for _, target in _variants(store, split, True)}
            )
        elif found is None and (behind := _through(store, meta, split)):
            # The table was made from one that is another file, but holds these test rows too.
            related, times, moved, usual = True, *behind
        if found is None:
            if not times:
                continue  # nothing of the target is in it
            if (found := _match_without_target(store, rows, split)) is None:
                if own is None:
                    ask.append(name)
                continue
        here, seen, target, by_id = found
        if moved and own is None:
            ask.append(name)  # a window or the like put values of the target into other rows
        share = here.len() / max(meta["rows"], 1)
        if related:
            # A filter keeps about the same share of the test rows as of the others. Far from it, values were changed.
            slack = 5 / max(meta["rows"], 1)
            if not usual / TOO_MANY - slack <= share <= max(TOO_MANY * usual, 0.5) + slack:
                if own is not None:
                    continue
                everything = hidden | {target, ROW} >= set(rows.collect_schema())
                if (target is None or times > 1 or everything) and name not in ask:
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
        if by_id:
            facts[name]["by_id"] = True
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


def _related(meta: dict, split: dict) -> bool:
    """Whether a table was made from a file of this split, and not from rows that left its test rows out."""
    own = tables.origins(meta)
    return any(split["id"] not in own[sha] for sha in own.keys() & split.get("origins", {}).keys())


def _same_server(store: Store, meta: dict, split: dict) -> bool:
    """Whether a table and the one of a split read the same table of a database, at least one of them by a question of its
    own. Two copies are compared like two versions of a file."""
    theirs = tables.snapshot_meta(store, split["snapshot"])
    if "remote" in meta["source"] and "remote" in theirs["source"]:
        return False
    mine = tables.on_servers(meta)
    return any(split["id"] not in mine[k] for k in tables.meet(mine, tables.on_servers(theirs)))


def _of_server(store: Store, meta: dict, rows: pl.LazyFrame, split: dict, named_by: list[list[str]]):
    """What `_match` says for such a table. None when a person has to say whether test rows can be seen in it."""
    if "live" in meta["source"] and not own_names(meta):
        return None  # sums, or rows of several tables: values of test rows can stand anywhere
    before = tables.snapshot_meta(store, split["snapshot"])
    mine, theirs = own_names(meta), own_names(before)
    if mine and theirs:  # the same column can have another name in each
        there = {t: c for c, t in theirs.items()}
        names = {c: there.get(mine.get(c), f"{c} ({i})") for i, c in enumerate(meta["columns"])}
        then = {n: c for c, n in core.names_after(split["steps"], before["columns"]).items()}
        target = then.get(split["target"], split["target"])
        if target in theirs and target not in names.values() and {*mine} == {*meta["columns"]}:
            return pl.Series(ROW, [], pl.UInt32), 0, "", True  # nothing of the target is in it
        rows, named_by = rows.rename(names), [[names[c] for c in by] for by in named_by]
    found = _match(store, rows, split, True, named_by)
    if found is None:
        return None
    here, seen, _, by_id = found
    of = split["rows"]["test"]
    return found if by_id or (seen >= ENOUGH * of and here.len() <= TOO_MANY * of) else None


def seen_before(store: Store, table: str, splits: list[dict]) -> dict[str, pl.Series]:
    """The rows of a table that are test rows of these splits, by split. A pipeline copies its sources each time, so no
    file says that a table holds rows of an older one."""
    meta = tables.table_meta(store, table)
    rows = core.cast_table(tables.source_scan(store, table), meta["types"])
    named_by = [c for c in _named_by(store, table, meta) if _one_each(rows, c)] if splits else []
    out = {}
    for split in splits:
        if (store.path / "splits" / split["id"] / "test.parquet").is_file() and split["rows"]["test"]:
            found = _match(store, rows, split, _related(meta, split), named_by)
            if found and found[0].len():
                out[split["id"]] = found[0]
    return out


def _through(store: Store, meta: dict, split: dict) -> tuple[int, bool, float] | None:
    """For a table made from another file that shares rows with this split: how often it takes the target of that file,
    whether it moved its values, and which share of that file are test rows of the split."""
    shares: dict[str, float] = {}

    def there(name: str, before: dict) -> set[str] | None:
        if before["id"] == split["snapshot"]:
            return None
        rows = core.cast_table(tables.source_scan(store, name), before["types"])
        found = _match(store, rows, split, False, [])
        if found is None or not found[0].len():
            return None
        shares[name] = found[0].len() / max(before["rows"], 1)
        return {found[2]}

    times, moved = taken.uses(store, meta, split, set(), there)
    return (times, moved, max(shares.values())) if times and shares else None


def _match_without_target(
    store: Store, rows: pl.LazyFrame, split: dict
) -> tuple[pl.Series, int, None, bool] | None:
    """The same for a query that gave the target another name or made something of it: by the other columns, when they
    tell the test rows apart."""
    columns = [c for c in rows.collect_schema() if c != ROW]
    here, seen = [], []
    for whole, target in _variants(store, split, True):
        variant = _only_test(store, split, whole)
        common = [c for c in columns if c in variant.collect_schema() and c != target]
        if len(common) < 2:
            continue
        one, two = _comparable(rows, variant.rename({ROW: KEY}), common)
        kinds, count = two.select(pl.struct(common).n_unique(), pl.len()).collect().row(0)
        if kinds < APART * count:
            continue
        here.append(_rows_of(one.join(two, on=common, how="semi", nulls_equal=True), ROW))
        seen.append(_rows_of(two.join(one, on=common, how="semi", nulls_equal=True), KEY))
    return (pl.concat(here).unique(), pl.concat(seen).n_unique(), None, False) if here else None


def _match(
    store: Store, rows: pl.LazyFrame, split: dict, related: bool, named_by: list[list[str]]
) -> tuple[pl.Series, int, str, bool] | None:
    """Row numbers of the test rows in `rows`, how many different test rows they are, what the target is called there, and
    whether an id was there to find them by. None if the two tables cannot hold the same rows. A row with the same id as a test row is that row, also when
    a value in it was corrected. `named_by` are ids that name each of `rows` once."""
    columns = [c for c in rows.collect_schema() if c != ROW]
    here, seen, called, by_id = [], [], None, False
    for whole, target in _variants(store, split, related):
        variant = _only_test(store, split, whole)
        theirs = [c for c in variant.collect_schema() if c != ROW]
        common = [c for c in columns if c in theirs]
        if target not in common or not _same_kind(columns, theirs, common, related):
            continue
        called = target
        one, two = _comparable(rows, variant.rename({ROW: KEY}), common)
        ids = next((c for c in named_by if {*c} <= {*common} and _one_each(whole, c)), None)
        by_id = by_id or ids is not None
        for by in (common, ids) if ids and ids != common else (common,):
            here.append(_rows_of(one.join(two, on=by, how="semi", nulls_equal=True), ROW))
            seen.append(_rows_of(two.join(one, on=by, how="semi", nulls_equal=True), KEY))
    return (pl.concat(here).unique(), pl.concat(seen).n_unique(), called, by_id) if called else None


def _variants(store: Store, split: dict, related: bool) -> list[tuple[pl.LazyFrame, str]]:
    """The rows of a split as another table can hold them, each with the name of the target: as they were in the file, and
    after the cleaning. A fix can have given columns new names, before the split or since."""
    test, target = (
        pl.concat(
            pl.scan_parquet(store.path / "splits" / split["id"] / f"{part}.parquet", glob=False).drop(
                FOLD, strict=False
            )
            for part in ("dev", "test")
        ),
        split["target"],
    )
    columns = tables.snapshot_meta(store, split["snapshot"])["columns"]
    then = core.names_after(split["steps"], columns)
    out = []
    if (imported := _imported(store, split)) is not None:
        rows = imported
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


def _only_test(store: Store, split: dict, rows: pl.LazyFrame) -> pl.LazyFrame:
    test = pl.scan_parquet(store.path / "splits" / split["id"] / "test.parquet", glob=False)
    return rows.join(test.select(ROW), on=ROW, how="semi")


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
                "and are locked. Rows with changed values are only recognised by an id."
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
        found, was = find(store, meta, rows, splits, name, own), manifest["tables"][name].get("locked") or {}
        if found and was.get("fine") and {k: v for k, v in was.items() if k != "fine"} == found:
            asked = {s for s in found["ask"] if after["locks"].get(s) != tables.locks(manifest).get(s)}
            found |= {} if asked else {"fine": True}  # a yes holds until other rows are locked
        out[name] = found
    return out
