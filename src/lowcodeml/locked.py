"""Test rows that stand in another table too: a newer version of the file, a joined table, a filtered copy or a saved
query. They are found by their values and stay out there as well. Row numbers of what is found are kept, never values."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from pathlib import Path
from typing import NamedTuple

import polars as pl

from . import data as tables
from . import portable as core
from . import renames, store_files, taken
from .portable import FOLD, ROW, PipelineError
from .project import Store, digest, read_json, write_json

ENOUGH = 0.5  # of the test rows, before a file counts as a newer version
TOO_MANY = 2  # times as many rows as expected: then rows cannot be told apart by their values
KEY = "__test_row"
APART = 0.95  # of the test rows differ from each other in the columns by which they are looked for


def candidates(manifest: dict, table: str, also: dict[str, str] | None = None) -> dict[str, str]:
    """The splits whose test rows this table can hold, by the table they were made from. `also` are locks of a table
    that is just being replaced. Test rows of an earlier split count as long as another table still leaves them out."""
    known: dict[str, str] = {}
    for name in sorted(
        manifest["tables"], key=lambda name: name == table
    ):  # what the table itself had comes last
        held = manifest["tables"][name].get("locked", {}).get("from", {})
        known |= {t: f["split"] for t, f in held.items() if name == table or t in manifest["tables"]}
    known |= also or {}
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
        seen = 0 if name in unclear else now.get(name, {}).get("found", 0)
        if seen < known:
            return {"table": name, "missing": known - seen, "of": known}
    return None


def find(
    store: Store,
    meta: dict,
    rows: pl.LazyFrame,
    splits: dict[str, str],
    own: list[str] | None = None,
    locks: dict[str, str] | None = None,
) -> dict | None:
    """Which rows of an imported table are test rows of these splits. `rows` are as imported, with row numbers.

    `own` are the splits of tables with the very same rows, for a table that has test rows itself: of another table it
    leaves out what is found, and nothing is hidden or asked. `locks` are the splits in use, if others than now."""
    in_use = set((locks or tables.locks(store.manifest())).values())
    parts, facts, hidden, unclear, ask = [], {}, set(), [], []
    for name, split_id in splits.items():
        folder = store.path / "splits" / split_id
        if not (folder / "split.json").is_file() or not store_files.find(folder / "test"):
            continue
        split = read_json(folder / "split.json")
        if name not in store.manifest()["tables"] and not _readable(store, split):
            continue  # somebody removed the table, because its file cannot come back
        same = (
            split["snapshot"] == meta["id"] and split_id not in in_use
        )  # the file from before an update, once more
        if (split_id in (own or []) or same) and split["rows"]["test"]:
            here = _rows_of(store_files.scan(folder / "test"), ROW)
            parts.append(here)
            facts[name] = {"split": split_id, "found": here.len(), "of": here.len(), "related": True}
            continue
        if split["snapshot"] == meta["id"] or not split["rows"]["test"]:
            continue  # the very same rows: they are locked by their number
        files = tables.origins(meta)
        numbers, here_too = _numbers_behind(store, split), meta["source"].get("prepared", {})
        if numbers and numbers[0] in (meta["id"], here_too.get("snapshot")):
            # The split is of a table that a model got. This is the table behind it, or another one that a model got.
            place = here_too.get("number", ROW)
            if place in rows.collect_schema():
                mine = pl.col(place).cast(pl.Int64, strict=False) - (1 if here_too else 0)
                here = _rows_of(rows.filter(mine.is_in(numbers[1]().implode())), ROW)
                parts.append(here)
                facts[name] = {"split": split_id, "found": here.len(), "of": here.len(), "related": True}
                continue
        if numbers and not meta["source"].keys() & {"prepared", "after_prepared"}:
            shared = files.keys() & split["origins"].keys()
            if own is None and shared and taken.uses(store, meta, split, {split["target"]}).columns:
                ask.append(name)  # made from the table behind it, which has other values
            continue
        if "prepared" in meta["source"]:
            if all(split_id in left_out for left_out in files.values()):
                continue  # the model never got its test rows
            here, unclear_ = _of_prepared(store, meta, rows, split)
            if unclear_ and own is None:
                ask.append(name)
            if here is not None and (here.len() or files.keys() & split.get("origins", {}).keys()):
                parts.append(here)
                facts[name] = {"split": split_id, "found": here.len(), "of": here.len(), "related": True}
            continue
        related = any(split_id not in files[sha] for sha in files.keys() & split.get("origins", {}).keys())
        found = _match(store, rows, split, related)
        total, of = split["rows"]["test"] + split["rows"]["dev"] + split["excluded"], split["rows"]["test"]
        usual = of / max(total, 1)
        uses = taken.Held()
        if related:
            uses = taken.uses(store, meta, split, {v.target for v in _variants(store, split, True)})
        elif found is None and (behind := _through(store, meta, split)):
            # The table was made from one that is another file, but holds these test rows too.
            related, uses, usual = True, *behind
        if "after_prepared" in meta["source"] and uses.columns and own is None:
            ask.append(
                name
            )  # other values stand in it than in the file, so rows that are not found prove nothing
        if found is None:
            if not uses.columns:
                continue  # nothing of the target is in it
            if (found := _match_without_target(store, rows, split)) is None:
                if own is None and name not in ask:
                    ask.append(name)
                continue
        here, seen, target = found
        if uses.moved and own is None and name not in ask:
            ask.append(name)  # a window or the like put values of the target into other rows
        if related and here.len() < usual * meta["rows"]:
            here, seen = _renumbered(store, rows, split, here, seen)
        share = here.len() / max(meta["rows"], 1)
        if related and own is None and name not in ask and uses.stacked:
            # Parts below each other can hide that in one of them nothing was found.
            fewest = usual - 3 * (usual * (1 - usual) / max(meta["rows"], 1)) ** 0.5
            if (not uses.mixed and share < fewest) or _unclear_part(store, meta, name, split_id):
                ask.append(name)
        if related:
            # A filter keeps about the same share of the test rows as of the others. Far from it, values were changed.
            slack = 5 / max(meta["rows"], 1)
            if not usual / TOO_MANY - slack <= share <= max(TOO_MANY * usual, 0.5) + slack:
                if own is not None:
                    continue
                everything = hidden | {target, ROW} >= set(rows.collect_schema())
                if (target is None or len(uses.columns) > 1 or everything) and name not in ask:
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


def _through(store: Store, meta: dict, split: dict) -> tuple[taken.Held, float] | None:
    """For a table made from another file that shares rows with this split: what it takes of the target of that file,
    and which share of that file are test rows of the split."""
    shares: dict[str, float] = {}

    def there(name: str, before: dict) -> set[str] | None:
        if before["id"] == split["snapshot"]:
            return None
        rows = core.cast_table(tables.source_scan(store, name), before["types"])
        if "prepared" in before["source"]:
            here, unclear = _of_prepared(store, before, rows, split)
            if not unclear and not (here is not None and here.len()):
                return None
            shares[name] = here.len() / max(before["rows"], 1) if here is not None else 0.0
            return taken.in_prepared(before, {v.target for v in _variants(store, split, True)})
        found = _match(store, rows, split, False)
        if found is None or not found[0].len():
            return None
        shares[name] = found[0].len() / max(before["rows"], 1)
        return {found[2]}

    uses = taken.uses(store, meta, split, set(), there)
    return (uses, max(shares.values())) if uses.columns and shares else None


def remember(store: Store, sha: str, source: dict) -> None:
    """Keep what a file of ours is, so that it is known when it comes back into the project: by its checksum, because
    nothing can be written into a .csv."""
    (store.path / "locked").mkdir(exist_ok=True)
    write_json(store.path / "locked" / f"file-{sha}.json", source)


def known_file(store: Store, sha: str) -> dict | None:
    path = store.path / "locked" / f"file-{sha}.json"
    return read_json(path) if path.is_file() else None


def came_prepared(store: Store, names: Iterable[str]) -> bool:
    """Whether one of these tables is what a model got, or was made from such a table."""
    known = store.manifest()["tables"]
    metas = (tables.table_meta(store, n) for n in names if n in known)
    return any(m["source"].keys() & {"prepared", "after_prepared"} for m in metas)


def _numbers_behind(store: Store, split: dict) -> tuple[str, Callable[[], pl.Series]] | None:
    """For a split of a table that a model got: the import behind that table, and the numbers of the test rows there."""
    meta = tables.snapshot_meta(store, split["snapshot"])
    if "prepared" not in meta["source"]:
        return None
    number = meta["source"]["prepared"]["number"]
    if number not in meta["columns"]:
        return None

    def there() -> pl.Series:
        test = store_files.scan(tables.split_file(store, split["id"], "test")).select(ROW)
        here = _imported(store, split).join(test, on=ROW, how="semi")
        numbers = here.select(pl.col(number).cast(pl.Int64, strict=False) - 1)
        return numbers.collect(engine="streaming")[number]

    return meta["source"]["prepared"]["snapshot"], there


def _of_prepared(store: Store, meta: dict, rows: pl.LazyFrame, split: dict) -> tuple[pl.Series | None, bool]:
    """Which rows of a table that a model got are test rows of this split, and whether that cannot be told. Its values
    are others than in the file, but each row has the number that it has there."""
    snapshot, number = meta["source"]["prepared"]["snapshot"], meta["source"]["prepared"]["number"]
    if number not in rows.collect_schema():
        return None, True
    if snapshot == split["snapshot"]:
        test, unclear = _rows_of(store_files.scan(tables.split_file(store, split["id"], "test")), ROW), False
    else:
        try:
            before = tables.snapshot_meta(store, snapshot)
        except (OSError, PipelineError):
            return None, True
        if not _there(store, before):
            return None, True
        lf = core.cast_table(tables.source_rows(store, snapshot), before["types"])
        found = find(store, before, lf, {split["table"]: split["id"]})
        if not found:
            return None, False
        test = store_files.read(file_of(store, found["id"]))[ROW]
        unclear = any(found.get(k) for k in ("ask", "unclear", "hidden"))
    here = rows.filter((pl.col(number).cast(pl.Int64, strict=False) - 1).is_in(test.implode()))
    return _rows_of(here, ROW), unclear


def _renumbered(
    store: Store, rows: pl.LazyFrame, split: dict, here: pl.Series, seen: int
) -> tuple[pl.Series, int]:
    """Also the test rows that got another number, such as those of a second copy of the table below the first. They
    are looked for without the columns that only number the rows, when the others tell the test rows apart."""
    found, columns = [here], [c for c in rows.collect_schema() if c != ROW]
    roles = (store.manifest()["tables"].get(split["table"]) or {"roles": {}})["roles"]
    for one_of in _variants(store, split, True):
        common = [c for c in columns if c in one_of.columns]
        if len(common) < 3:
            continue
        variant = one_of.rows()
        kinds = variant.collect_schema()
        whole = [c for c in common if kinds[c].is_integer() or kinds[c] == pl.String]
        count, each = variant.select(pl.len()).collect().item(), {}
        if whole:
            each = variant.select(pl.col(whole).n_unique()).collect().row(0, named=True)
        numbers = {c for c in common if roles.get(c) == "id" or each.get(c) == count}
        rest = [c for c in common if c not in numbers]
        if not numbers or len(rest) < 2:
            continue
        one, two = _comparable(rows, variant.rename({ROW: KEY}), rest)
        if two.select(pl.struct(rest).n_unique()).collect().item() < APART * count:
            continue
        found.append(_rows_of(one.join(two, on=rest, how="semi", nulls_equal=True), ROW))
        seen = max(
            seen, two.join(one, on=rest, how="semi", nulls_equal=True).select(pl.len()).collect().item()
        )
    return pl.concat(found).unique(), seen


def _unclear_part(store: Store, meta: dict, name: str, split_id: str) -> bool:
    """Whether the test rows cannot be told in one of the tables that this one was made from."""
    for part, was in meta["source"].get("inputs", {}).items():
        if part not in store.manifest()["tables"] or part == name or was != tables.fingerprint(store, part):
            continue
        before = tables.table_meta(store, part)
        if before["id"] == meta["id"] or not _there(store, before):
            continue
        rows = core.cast_table(tables.source_scan(store, part), before["types"])
        found = find(store, before, rows, {name: split_id}) or {}
        if found.get("ask") or found.get("unclear"):
            return True
    return False


def _there(store: Store, meta: dict) -> bool:
    """Whether the imported rows of a table are still on the disk."""
    try:
        return tables.source_file(store, meta["id"]).is_file()
    except PipelineError as error:
        if error.code != "deleted":
            raise
        return False


def _match_without_target(
    store: Store, rows: pl.LazyFrame, split: dict
) -> tuple[pl.Series, int, None] | None:
    """The same for a query that gave the target another name or made something of it: by the other columns, when they
    tell the test rows apart."""
    columns = [c for c in rows.collect_schema() if c != ROW]
    here, seen = [], []
    for variant in _variants(store, split, True):
        common = [c for c in columns if c in variant.columns and c != variant.target]
        if len(common) < 2:
            continue
        one, two = _comparable(rows, variant.rows().rename({ROW: KEY}), common)
        kinds, count = two.select(pl.struct(common).n_unique(), pl.len()).collect().row(0)
        if kinds < APART * count:
            continue
        here.append(_rows_of(one.join(two, on=common, how="semi", nulls_equal=True), ROW))
        seen.append(_rows_of(two.join(one, on=common, how="semi", nulls_equal=True), KEY))
    return (pl.concat(here).unique(), pl.concat(seen).n_unique(), None) if here else None


def _match(store: Store, rows: pl.LazyFrame, split: dict, related: bool) -> tuple[pl.Series, int, str] | None:
    """Row numbers of the test rows in `rows`, how many different test rows they are, and what the target is called
    there. None if the two tables cannot hold the same rows."""
    columns = [c for c in rows.collect_schema() if c != ROW]
    here, seen, called = [], [], None
    for variant in _variants(store, split, related):
        common = [c for c in columns if c in variant.columns]
        if variant.target not in common or not _same_kind(columns, variant.columns, common, related):
            continue
        called = variant.target
        one, two = _comparable(rows, variant.rows().rename({ROW: KEY}), common)
        here.append(_rows_of(one.join(two, on=common, how="semi", nulls_equal=True), ROW))
        seen.append(_rows_of(two.join(one, on=common, how="semi", nulls_equal=True), KEY))
    return (pl.concat(here).unique(), pl.concat(seen).n_unique(), called) if called else None


class _Variant(NamedTuple):
    """The test rows as another table can hold them. They are read only when the names of the columns fit, so that a
    damaged file stops no table that has nothing to do with it."""

    columns: list[str]
    rows: Callable[[], pl.LazyFrame]
    target: str


def _variants(store: Store, split: dict, related: bool) -> list[_Variant]:
    """The test rows with the name of the target: as they were in the file, and after the cleaning. A fix can have given
    columns new names, before the split or since."""
    test = store_files.scan(tables.split_file(store, split["id"], "test")).drop(FOLD, strict=False)
    target, columns = split["target"], tables.snapshot_meta(store, split["snapshot"])["columns"]
    then = core.names_after(split["steps"], columns)

    def imported(names: dict[str, str]) -> pl.LazyFrame:
        return _imported(store, split).join(test.select(ROW), on=ROW, how="semi").rename(names)

    def in_file(names: dict[str, str], target: str) -> _Variant:
        return _Variant([names.get(c, c) for c in columns], lambda: imported(names), target)

    def cleaned(names: dict[str, str], target: str) -> _Variant:
        there = [c for c in test.collect_schema() if c != ROW]
        names = {a: b for a, b in names.items() if a in there}
        return _Variant([names.get(c, c) for c in there], lambda: test.rename(names), target)

    out = [in_file({}, {n: c for c, n in then.items()}.get(target, target))]
    if any(c != n for c, n in then.items()):
        out.append(in_file(then, target))
    if related:  # joins and queries read the cleaned rows
        out.append(cleaned({}, target))
    entry = store.manifest()["tables"].get(split["table"])
    since = {}
    if entry and entry["snapshot"] == split["snapshot"]:
        since = renames.changed(split["steps"], entry["steps"], columns)
    if since:
        out.append(in_file({c: since.get(n, n) for c, n in then.items()}, since.get(target, target)))
        if related:
            out.append(cleaned(since, since.get(target, target)))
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


def _imported(store: Store, split: dict) -> pl.LazyFrame:
    """The table of a split as it was read from its file, before any cleaning. The app never deletes the file of a split
    that is in use. When it is gone or damaged all the same, it has to come back first: without it, nobody could tell
    which rows of another table are test rows."""
    meta = tables.snapshot_meta(store, split["snapshot"])
    try:
        return core.cast_table(tables.source_rows(store, split["snapshot"]), meta["types"])
    except PipelineError as error:
        raise PipelineError(
            f"Test rows of '{split['table']}' may be in this table too, and that can only be seen with the file of "
            f"'{split['table']}'. {error} If that is not possible, remove '{split['table']}' from the project: then its "
            "test rows are no longer kept apart.",
            error.code,
        ) from error


def _readable(store: Store, split: dict) -> bool:
    try:
        return tables.checked_source(store, split["snapshot"]).is_file()
    except PipelineError:
        return False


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
    if not store_files.find(place := file_of(store, name)):
        place.parent.mkdir(exist_ok=True)
        store_files.write(store, rows.to_frame(ROW), place)
    return name


def file_of(store: Store, name: str) -> Path:
    """The place of the numbers of locked rows."""
    return store.path / "locked" / name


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
        if not _there(store, meta):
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
        found, was = (
            find(store, meta, rows, splits, own, after["locks"]),
            manifest["tables"][name].get("locked") or {},
        )
        if found and was.get("fine") and {k: v for k, v in was.items() if k != "fine"} == found:
            asked = {s for s in found["ask"] if after["locks"].get(s) != tables.locks(manifest).get(s)}
            found |= {} if asked else {"fine": True}  # a yes holds until other rows are locked
        out[name] = found
    return out
