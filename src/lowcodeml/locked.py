"""Test rows that stand in another table too: a newer version of the file, a joined table, a filtered copy or a saved
query. They are found by the columns that name a row and by their values, and stay out there as well. Row numbers of what
is found are kept, never values.

A pipeline goes on when some are not found any more. Its table then has a question, `unsure` in the manifest: they may be
among its rows, so nothing learns from it until a person sets test rows aside again or says why the rows can be used."""

from __future__ import annotations

import functools
import math
import operator
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import NamedTuple

import numpy as np
import polars as pl

from . import data as tables
from . import portable as core
from . import renames, store_files, taken
from .portable import FOLD, ROW, PipelineError
from .project import Store, digest, now, read_json, write_json
from .typed import command
from .words import listed

ENOUGH = 0.5  # of the test rows, before a file counts as a newer version
FEW = 0.1  # of all rows, half of the usual share: a score on fewer test rows is said to rest on few
SURE = 0.1  # of the test rows have to be there unchanged, before others are looked for by what names them
WHOLE = 1.5  # times as many rows at most, when groups with a kept test row stay whole
TOO_MANY = 2  # times as many rows as expected: then rows cannot be told apart by their values
KEY = "__test_row"
UNSURE = "test_rows_unsure"  # the code of what a table with an open question refuses
REPEATS = "repeats"  # the file of a split with the rows that repeat its test rows
SLACK = 1.25  # one month differs a little from the next: so much more than usual still counts as chance
SOME = 2_000  # test rows that are compared in every way that columns can be left out
SAMPLE = 100_000  # rows to learn from that tell how often two rows are the same by chance
APART = 0.95  # of the test rows differ from each other in the columns by which they are looked for


class Ended(NamedTuple):
    """A split that no table uses any more, because its rows were replaced or removed."""

    split: str
    table: str
    snapshot: str
    over: bool  # somebody set test rows aside anew in newer rows of the same table
    last: bool  # no later split is of the very same rows
    when: str | None = None  # since then it is over


def ended(store: Store, manifest: dict, made: dict | None = None) -> list[Ended]:
    """The splits that were in use before, the oldest first, as the log of the project tells them. Their test rows stay
    locked wherever they turn up, until somebody deletes the files of the split, or sets test rows aside anew in newer
    rows of the same table. `made` is a split that comes into the log only after this."""
    found: dict[str, dict] = {}
    for line in [*store.audit_log(), *([made] if made else [])]:
        if line["event"] == "purpose changed" and line.get("after") == "analysis":
            found.clear()  # that opens all rows
        if line["event"] != "split created":
            continue
        found.pop(line["split"], None)
        for split, before in found.items():  # the log of older versions does not say what a split ends
            if split in line["ends"] if "ends" in line else before["table"] == line["table"]:
                before |= {"over": True, "when": before.get("when") or line.get("time")}
        found[line["split"]] = {"table": line["table"], "over": False}
    of = {}
    for split in found:
        if snapshot := _snapshot(store, split):
            of[split] = snapshot
    last, in_use = {snapshot: split for split, snapshot in of.items()}, tables.locks(manifest).values()
    return [
        Ended(
            split,
            found[split]["table"],
            snapshot,
            found[split]["over"],
            last[snapshot] == split,
            found[split].get("when"),
        )
        for split, snapshot in of.items()
        if split not in in_use
    ]


def _snapshot(store: Store, split: str) -> str | None:
    """The rows that a split was made from. None when somebody deleted its files."""
    folder = store.path / "splits" / split
    if (folder / "split.json").is_file() and store_files.find(folder / "test"):
        return read_json(folder / "split.json")["snapshot"]
    return None


def candidates(
    manifest: dict, table: str, snapshot: str, past: list[Ended], also: dict[str, str] | None = None
) -> dict[str, str]:
    """The splits whose test rows this table can hold, by the table they were made from: those in use, `also` that of a
    table that is just being replaced, and those of the `past`. The very rows of a split keep its test rows even when
    newer rows have a split of their own."""
    used = {name: split for name, split in tables.locks(manifest).items() if name != table} | (also or {})
    before: dict[str, str] = {}
    for e in past:
        if e.split in used.values() or (e.over and not (e.last and e.snapshot == snapshot)):
            continue
        name, more = e.table, 1
        while name in used or name in before:
            name, more = f"earlier rows of {e.table}" + (f" ({more})" if more > 1 else ""), more + 1
        before[name] = e.split
    return before | used


def repeats(store: Store, table: str, view: Path, test: pl.Series) -> pl.DataFrame | None:
    """Rows of the import that the steps of a table left out and that repeat a test row, with the values that they would
    have after the other steps. `test` are the numbers of the test rows in the `view`. A row counts when "remove repeated
    rows" took it out because of a test row, also when it compares only some columns, or when it equals one in all
    imported values. Without the steps it would show the answer. None when there is no such row."""
    meta, steps = tables.table_meta(store, table), store.table_entry(table)["steps"]
    there = store_files.read(view, [ROW])[ROW].cast(pl.UInt32)
    if not test.len() or there.len() == meta["rows"]:
        return None
    imported = core.cast_table(tables.source_scan(store, table), meta["types"])
    out = pl.col(ROW).cast(pl.UInt32).is_in(there.implode()).not_()
    columns = [c for c in imported.collect_schema() if c != ROW]
    ours = imported.filter(pl.col(ROW).cast(pl.UInt32).is_in(test.implode())).select(columns).unique()
    found = _rows_of(imported.filter(out).join(ours, on=columns, how="semi", nulls_equal=True), ROW)

    if not found.len() and all(s["op"] != "dedupe" for s in steps):
        return None
    before, compared = tables.before_fixes(store, table).collect(engine="streaming"), []
    whole, done, code = before, 0, tables.steps_file(store)
    for at, step in enumerate(steps):
        if step["op"] == "dedupe":
            before, done = core.apply_steps(before, steps[done:at], code=code)[0], at
            by = step.get("columns") or [c for c in before.columns if c != ROW]
            compared.append((before.select(pl.col(ROW).cast(pl.UInt32), *by), by))
    for rows, by in reversed(compared):  # a row can be left out because of one that a later step left out
        held = pl.concat([test.cast(pl.UInt32), found]).unique()
        mine = rows.filter(pl.col(ROW).is_in(held.implode())).select(by).unique()
        same = rows.join(mine, on=by, how="semi", nulls_equal=True)[ROW]
        found = pl.concat([found, same.filter(~same.is_in(held.implode()) & ~same.is_in(there.implode()))])
    if not found.len():
        return None
    others = [s for s in steps if s["op"] not in core.ROW_REMOVING]
    try:
        after = core.apply_steps(whole, others, code=code)[0]
    except PipelineError:  # somebody's own code can need the rows to be left out first
        after = whole.select(ROW)
    return after.filter(pl.col(ROW).cast(pl.UInt32).is_in(found.implode()))


def repeats_of(store: Store, split: str) -> pl.Series:
    """The numbers of the rows that stay locked with the test rows of a split, because they repeat one."""
    if file := store_files.find(store.path / "splits" / split / REPEATS):
        return _rows_of(store_files.scan(file), ROW)
    return pl.Series(ROW, [], pl.UInt32)


def holds(store: Store) -> list[str]:
    """Every split whose test rows are locked somewhere, or would be when they come back."""
    manifest = store.manifest()
    return [*tables.locks(manifest).values(), *(e.split for e in ended(store, manifest) if not e.over)]


def why_open(store: Store, split: dict) -> dict | None:
    """Why the test rows of a split are no longer closed, and since when. None while they are."""
    manifest = store.manifest()
    if split["id"] in tables.locks(manifest).values() or not split["rows"]["test"]:
        return None
    if not _snapshot(store, split["id"]):
        return {"why": "their files were deleted", "since": None}
    if split["id"] in manifest.get("released", []):
        why = "the purpose of the project was changed to answering questions about data"
        when = [
            e["time"]
            for e in store.audit_log()
            if e["event"] == "purpose changed" and e.get("after") == "analysis"
        ]
        return {"why": why, "since": min((t for t in when if t >= split["created"]), default=None)}
    if past := next((e for e in ended(store, manifest) if e.split == split["id"] and e.over), None):
        return {"why": f"new ones were set aside for {split['table']} since", "since": past.when}
    return None


def open_words(opened: dict | None, score: dict | None) -> str | None:
    """What stands beside a run whose test rows are no longer closed. A score from before stays as it was."""
    if not opened:
        return None
    said = f"These test rows are no longer closed: {opened['why']}."
    if not score:
        return f"{said} A score on them can look too good. For a fair one, train again on the present rows."
    if opened["since"] and score["time"] > opened["since"]:
        return f"{said} They were open already when this run was scored, so the score can look too good."
    return f"{said} The score is from before."


def keepable(store: Store, table: str) -> list[dict]:
    """The tables whose test rows can be the test rows of this one too, the one with the most rows first: they are in
    it, and both predict the same column. `few` says that a score on them would rest on few rows. With `why`, they are
    in it, but keeping them would give a wrong score or far too many test rows."""
    entry, manifest = store.table_entry(table), store.manifest()
    if "target" not in entry["roles"].values() or manifest["task"] in ("forecasting", "analysis"):
        return []
    others = {name: [e["snapshot"], e["roles"], e["steps"]] for name, e in manifest["tables"].items()}
    key = digest([str(store.path), table, others, entry.get("locked"), tables.locks(manifest)])
    if key not in _offers:
        while len(_offers) >= 64:
            _offers.pop(next(iter(_offers)))
        found = _keepable(store, table, entry["roles"])
        _offers[key] = [{k: v for k, v in f.items() if k != "here"} for f in found]
    return [dict(f) for f in _offers[key]]


_offers: dict[str, list[dict]] = {}  # the rows are looked for once, not each time a page shows the table


def _keepable(store: Store, table: str, roles: dict, only: str | None = None) -> list[dict]:
    target, group = (next((c for c, r in roles.items() if r == role), None) for role in ("target", "group"))
    meta, steps = tables.table_meta(store, table), store.table_entry(table)["steps"]
    rows = core.cast_table(tables.source_scan(store, table), meta["types"])
    there = core.names_before(steps, meta["types"])  # {name now: name in the file}
    held = (store.table_entry(table).get("locked") or {}).get("from", {})
    here = [(name, f["split"], f) for name, f in held.items() if not f.get("unclear")]
    here += [("", split, {}) for split in _alike(store, table)]
    # Test rows whose table got new ones are open. Of two splits of one table, the one that it has now counts.
    manifest = store.manifest()
    over, in_use = {e.split for e in ended(store, manifest) if e.over}, tables.locks(manifest).values()
    here = sorted((h for h in here if h[1] not in over), key=lambda h: h[1] in in_use)
    out: dict[str, dict] = {}
    for name, split_id, f in here:
        split = _record(store, split_id)
        if not split or split["table"] == table or split["target"] != target or not split["rows"]["test"]:
            continue
        of, why = split["rows"]["test"], None
        if only not in (None, split["table"]):
            continue
        if not name or split["snapshot"] == meta["id"]:  # the very same rows
            mine, seen = _rows_of(store_files.scan(store.path / "splits" / split_id / "test"), ROW), of
        elif f["related"]:  # made from the same file, so no answer can have changed
            mine, seen = (
                store_files.read(
                    file_of(
                        store,
                        find(store, meta, rows, {name: split_id}, table=table, with_repeats=False)["id"],
                    )
                )[ROW],
                f["found"],
            )
        elif f["found"] < SURE * of:
            continue
        else:
            mine, seen, why = _whatever_the_answer(store, table, rows, split)
        if seen < ENOUGH * of:
            continue
        if not why:
            why = _bad_test(rows, mine, there.get(target), there.get(group), target, group)
        found = {"table": split["table"], "split": split_id, "rows": mine.len(), "of": of, "here": mine}
        found["few"] = mine.len() < FEW * meta["rows"]
        out[split["table"]] = found | ({"why": why} if why else {})
    return sorted(out.values(), key=lambda f: ("why" in f, -f["rows"]))


def kept_rows(store: Store, table: str, of: str, group: str | None) -> tuple[str, pl.Series]:
    """The split of table `of`, and which rows of this table are its test rows. `group` is the column whose groups stay whole."""
    roles = {c: r for c, r in store.table_entry(table)["roles"].items() if r != "group" or c == group}
    if not (kept := next(iter(_keepable(store, table, roles, of)), None)):
        raise PipelineError(
            f"The test rows of {of} cannot be kept here. At least half of them must be found in {table}, and both tables "
            "must predict the same column. Set new ones aside.",
            "keep",
        )
    if why := kept.get("why"):
        raise PipelineError(not_kept(of, why), "keep")
    return kept["split"], kept["here"]


def not_kept(of: str, why: str) -> str:
    return f"The test rows of {of} cannot be kept here: {why} Set new ones aside."


def _whatever_the_answer(
    store: Store, table: str, rows: pl.LazyFrame, split: dict
) -> tuple[pl.Series, int, str | None]:
    """The rows of this table that are test rows of a split, how many of those they are, and what speaks against keeping
    them. The answers are not looked at: next month's file can have other ones, and a test of only the rows whose answer
    stayed the same is far too easy."""
    entry, known, of = store.table_entry(table), store.manifest()["tables"], split["rows"]["test"]
    there = core.names_before(entry["steps"], rows.collect_schema())
    roles = {there.get(c, c): r for c, r in entry["roles"].items()}
    said = [c for c, r in entry["roles"].items() if r in ("target", "event")]
    held = in_file(entry["steps"], [c for c in rows.collect_schema() if c != ROW], said)
    ids = {c for c, r in roles.items() if r == "id"}
    ids |= {c for c, r in known.get(split["table"], {}).get("roles", {}).items() if r == "id"}
    back = {
        c: b for c, b in _before_copy(tables.table_meta(store, table)).items() if c in rows.collect_schema()
    }
    tried = [(pl.Series(ROW, [], pl.UInt32), 0, None)]
    for mine in (rows, *([rows.rename(back)] if back else [])):
        answers = {back.get(c, c) if mine is not rows else c for c in held}
        for variant in _variants(store, split, False):
            skip = answers | variant.answers | {ROW}
            common = [c for c in mine.collect_schema() if c in variant.columns and c not in skip]
            if not common:
                continue
            new, test = _comparable(mine, variant.rows().rename({ROW: KEY}), common)
            every = _comparable(mine, variant.every().rename({ROW: KEY}), common)[1]
            for c in common:  # a column that names each row finds it whatever else has changed
                if (c in ids or tables.names_things(c)) and _names_each(new, c) and _names_each(every, c):
                    here, seen = _in_both(new, test, [c])
                    if seen.len() == of:
                        return here, of, None
                    tried.append((here, seen.len(), None))
            here, seen = (n.len() if i else n for i, n in enumerate(_in_both(new, test, common)))
            alike = _in_both(every.rename({KEY: ROW}), test, common)[0].len() - of
            why = None
            if alike > (1 - APART) * of:
                why = f"without {split['target']}, they cannot be told apart from other rows."
            elif seen < of:
                why = (
                    f"{of - seen:,} of the {of:,} were not found. They are gone or changed, maybe together with "
                    f"{split['target']}, and then the score would look too good. If a column names each row, give it the "
                    "use Id."
                )
            tried.append((here, seen, why))
    return max(tried, key=lambda t: (t[1] >= ENOUGH * of and not t[2], t[1]))


def _names_each(rows: pl.LazyFrame, column: str) -> bool:
    """Whether no two rows have the same value in it, and none has a blank."""
    kinds, known, count = (
        rows.select(pl.col(column).n_unique(), pl.col(column).count().alias("known"), pl.len().alias("all"))
        .collect(engine="streaming")
        .row(0)
    )
    return kinds == known == count


def _bad_test(
    rows: pl.LazyFrame,
    here: pl.Series,
    answer: str | None,
    together: str | None,
    target: str,
    group: str | None,
) -> str | None:
    """Why these rows are no good test: some have no answer yet, or whole groups would make them far too many. Columns
    that a formula makes are looked at when the rows are set aside."""
    test = pl.col(ROW).is_in(here.implode())
    if answer and (blank := rows.filter(test).select(pl.col(answer).null_count()).collect().item()):
        return no_answer(blank, target)
    if together:
        groups = rows.filter(test).select(pl.col(together).drop_nulls().unique()).collect()[together]
        whole = rows.select((test | pl.col(together).is_in(groups.implode())).sum()).collect().item()
        return too_many(whole, here.len(), group)
    return None


def no_answer(blank: int, target: str) -> str:
    return f"{blank:,} of them {'has' if blank == 1 else 'have'} no {target} in this table."


def too_many(whole: int, kept: int, group: str) -> str | None:
    if whole <= WHOLE * kept:
        return None
    return (
        f"rows with the same {group} stay together, so {whole:,} rows would be test rows instead of {kept:,}."
    )


def learned(store: Store, split: dict) -> dict | None:
    """How many test rows of other tables are among the rows that models learn from in this split. None when there are
    none, or when the table has other rows by now."""
    entry = store.manifest()["tables"].get(split["table"])
    if not entry or entry["snapshot"] != split["snapshot"]:
        return None
    dev = store_files.find(store.path / "splits" / split["id"] / "dev")
    held, there, same = entry.get("locked") or {}, {}, {}
    files = []
    for name, f in held.get("from", {}).items():
        if not f.get("unclear") and f["split"] != split["id"]:
            called = f"earlier rows of {name}" if name == split["table"] else name
            there[called], same[called] = (
                f["of"],
                {f["split"], *(_record(store, f["split"]) or {}).get("kept", [])},
            )
    if there:
        files.append(file_of(store, held.get("tests", held["id"])))
    for one in _alike(store, split["table"]):
        if one != split["id"] and (other := _record(store, one)) and other["table"] not in there:
            there[other["table"]], same[other["table"]] = other["rows"]["test"], {one, *other.get("kept", [])}
            files.append(store.path / "splits" / one / "test")
    if not there or not dev:
        return None
    rows = pl.concat([store_files.scan(f).select(pl.col(ROW).cast(pl.UInt32)) for f in files]).unique()
    mine = store_files.scan(dev).select(pl.col(ROW).cast(pl.UInt32))
    seen = mine.join(rows, on=ROW, how="semi").select(pl.len()).collect().item()
    of = _different(there, same)
    return {"tables": list(there), "rows": min(seen, of), "of": of} if seen else None


def _different(rows: dict[str, int], same: dict[str, set[str]]) -> int:
    """How many different test rows some tables have. Those that one table kept of another count once."""
    kinds: list[tuple[set[str], int]] = []
    for name, splits in same.items():
        joined = [k for k in kinds if k[0] & splits]
        kinds = [k for k in kinds if not k[0] & splits]
        kinds.append((splits.union(*(k[0] for k in joined)), max([rows[name], *(k[1] for k in joined)])))
    return sum(most for _, most in kinds)


def learned_by(store: Store, run: dict) -> dict | None:
    """The same for a run. As it was when the run was trained, once its table has other rows or is gone."""
    split, entry = _record(store, run["split"]), store.manifest()["tables"].get(run["table"])
    if split and entry and entry["snapshot"] == split["snapshot"]:
        return learned(store, split)
    return run.get("learned_from")


def learned_words(found: dict) -> str:
    whose = listed(found["tables"])
    return (
        f"This run learned from {found['rows']:,} of the {found['of']:,} test rows of {whose}. Its own score is right. "
        f"On the test rows of {whose} it would look too good."
    )


def _alike(store: Store, table: str) -> list[str]:
    """The splits in use of other tables with the very same rows."""
    locks = tables.locks(store.manifest())
    return [s for other, s in locks.items() if other != table and tables.rows_alike(store, table, other)]


def _record(store: Store, split: str) -> dict | None:
    return read_json(store.path / "splits" / split / "split.json") if _snapshot(store, split) else None


def _held_splits(held: dict | None) -> dict[str, tuple[str, int]]:
    """For each split with test rows in a table: how it is called there, and how many are found for certain."""
    unclear = {*(held or {}).get("unclear", ())}
    return {
        f["split"]: (name, 0 if name in unclear or f.get("unclear") else f["found"])
        for name, f in (held or {}).get("from", {}).items()
    }


def sure(held: dict | None) -> set[str]:
    """The splits whose test rows were found in a table for certain."""
    return {split for split, (_, rows) in _held_splits(held).items() if rows}


def lost(manifest: dict, table: str, snapshot: str, held: dict | None, of: dict[str, int]) -> list[dict]:
    """The tables whose test rows were in this one and are not all found for certain in the rows that replace it, with
    how many are `missing` `of` all. A changed row looks like a new one, so each that is missing may be among those
    that would be shown. `of` has the number of test rows by split."""
    entry = manifest["tables"].get(table)
    if not entry or entry["snapshot"] == snapshot:
        return []
    before = _held_splits(entry.get("locked"))
    if own := tables.locks(manifest).get(table):
        before[own] = (table, of[own])
    return [
        {"table": name, "missing": known - seen, "of": known}
        for split, (name, known) in before.items()
        if (seen := _accounted(held, split, known)) < known
    ]


def _accounted(held: dict | None, split: str, known: int) -> int:
    """Of so many `known` test rows of a split, how many are found or are gone for certain. An id that names each row
    says so: a test row whose id did not come is not among the rows."""
    if any(f["split"] == split and f.get("by_id") for f in (held or {}).get("from", {}).values()):
        return known
    return _held_splits(held).get(split, ("", 0))[1]


def doubts(manifest: dict, table: str, entry: dict) -> dict | None:
    """The test rows that were in a table and are not found among the rows of its new `entry`, by the table they were set
    aside in. What was open before stays open until they are all there again. None when nothing is in doubt."""
    before, out = manifest["tables"].get(table, {}), {}
    if before.get("snapshot") == entry["snapshot"]:
        return before.get("unsure")
    was = {split: (name, rows) for split, (name, rows) in _held_splits(before.get("locked")).items() if rows}
    was |= {f["split"]: (name, f["of"]) for name, f in before.get("unsure", {}).get("from", {}).items()}
    for split, (name, known) in was.items():
        if (seen := _accounted(entry.get("locked"), split, known)) < known:
            out[name] = {"split": split, "missing": known - seen, "of": known}
    return {"since": before.get("unsure", {}).get("since") or now(), "from": out} if out else None


def question(store: Store, table: str) -> dict | None:
    """What is not known about the test rows in a table, with one sentence for a person. Test rows that nobody keeps
    aside any more are no question."""
    if not (found := store.manifest()["tables"].get(table, {}).get("unsure")):
        return None
    kept = {*holds(store)}
    if not (of := {n: f for n, f in found["from"].items() if f["split"] in kept}):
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


def may_learn(store: Store, table: str) -> None:
    """Refuse to learn from a table that may show test rows."""
    if asked := question(store, table):
        raise PipelineError(
            f"{asked['says']} So nothing learns from {table} until a person sets test rows aside again or says why these "
            f'rows can be used. On the command line: {command(None, "split", table)}, or {command(None, "accept-rows", table)} "REASON".',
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
    asked = question(store, table)
    if not asked:
        raise PipelineError(f"Nothing is asked about the test rows of {table}.", "not_found")
    store.update(
        lambda manifest: (_may_explore(manifest, asked["splits"]), settle(manifest, asked["splits"]))
    )
    reason = reason.strip()[:500]
    store.audit("rows accepted", table=table, missing=asked["missing"], of=asked["of"], reason=reason)
    return {"accepted": table, "reason": reason}


def _may_explore(manifest: dict, splits: list[str]) -> None:
    """Rows that a model may learn from may be looked at, too, so nobody is asked a second time."""
    for entry in manifest["tables"].values():
        answered = {n for n, f in entry.get("unsure", {}).get("from", {}).items() if f["split"] in splits}
        if (asks := entry.get("locked", {}).get("ask")) and {*asks} <= answered:
            entry["locked"]["fine"] = True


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


def _ids(store: Store, table: str, meta: dict, rows: pl.LazyFrame) -> list[list[str]]:
    return [c for c in _named_by(store, table, meta) if _one_each(rows, c)]


def find(
    store: Store,
    meta: dict,
    rows: pl.LazyFrame,
    splits: dict[str, str],
    own: list[str] | None = None,
    locks: dict[str, str] | None = None,
    before: Iterable[str] = (),
    table: str = "",
    with_repeats: bool = True,
) -> dict | None:
    """Which rows of an imported table are test rows of these splits. `rows` are as imported, with row numbers.

    `own` are the splits of tables with the very same rows, for a table that has test rows itself: of another table it
    leaves out what is found, and nothing is hidden or asked. `locks` are the splits in use, if others than now.
    `before` are the splits whose test rows were locked in this table until now, or in the one that it replaces: then
    a newer file may hold them for sure. `table` is the name that it has or gets. The rows that repeat a test row are
    locked too, unless `with_repeats` is False, but they are not counted as test rows."""
    named_by = _ids(store, table, meta, rows) if splits else []
    in_use = set((tables.locks(store.manifest()) if locks is None else locks).values())
    parts, facts, hidden, unclear, ask, maybe = [], {}, set(), [], [], []
    more: list[pl.Series] = []  # rows that repeat a test row

    def doubt(name: str) -> None:
        """Its test rows can be here, and nobody can tell which they are."""
        if name not in (asks := ask if own is None else maybe):
            asks.append(name)

    def nearly(name: str, split: dict) -> None:
        """The rows may have come back with one column changed. Then it is said, and nothing is locked."""
        if near := _nearly(store, rows, split):
            facts[name] = {"split": split["id"], "unclear": True, "nearly": near[0]}
            facts[name] |= {"found": near[1], "of": split["rows"]["test"]}
            maybe.append(name)

    back = {c: b for c, b in _before_copy(meta).items() if c in rows.collect_schema()}
    for name, split_id in splits.items():
        folder = store.path / "splits" / split_id
        if not _snapshot(store, split_id):
            continue
        split = read_json(folder / "split.json")
        if split["table"] not in store.manifest()["tables"] and not _readable(store, split):
            # Somebody removed the table, because its file cannot come back. So nobody can tell the rows.
            if _could_hold(store, rows, split):
                doubt(name)
            continue
        same = (
            split["snapshot"] == meta["id"] and split_id not in in_use
        )  # the file from before an update, once more
        if (split_id in (own or []) or same) and split["rows"]["test"]:
            here = _rows_of(store_files.scan(folder / "test"), ROW)
            parts.append(here)
            facts[name] = {"split": split_id, "found": here.len(), "of": here.len(), "related": True}
            facts[name] |= {"ended": True, "same": True} if same else {}
            more.append(repeats_of(store, split_id))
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
                here = _rows_of(rows.filter(mine.is_in(numbers[1]("test").implode())), ROW)
                parts.append(here)
                more.append(_rows_of(rows.filter(mine.is_in(numbers[1](REPEATS).implode())), ROW))
                facts[name] = {"split": split_id, "found": here.len(), "of": here.len(), "related": True}
                continue
        if numbers and not meta["source"].keys() & {"prepared", "after_prepared"}:
            shared = files.keys() & split["origins"].keys()
            if shared and taken.uses(store, meta, split, {split["target"]}).columns:
                doubt(name)  # made from the table behind it, which has other values
            continue
        if "prepared" in meta["source"]:
            if all(split_id in left_out for left_out in files.values()):
                continue  # the model never got its test rows
            here, unclear_ = _of_prepared(store, meta, rows, split)
            if unclear_:
                doubt(name)
            if with_repeats and here is not None:
                more.append(_of_prepared(store, meta, rows, split, with_repeats=True)[0])
            if here is not None and (here.len() or files.keys() & split.get("origins", {}).keys()):
                parts.append(here)
                facts[name] = {"split": split_id, "found": here.len(), "of": here.len(), "related": True}
            continue
        if name != table and own is None and _same_server(store, meta, split):
            if (told := _of_server(store, meta, rows, split, named_by)) is None:
                doubt(name)
            elif (found := told[0]).here.len():
                parts.append(found.here)
                more.append(told[1])
                facts[name] = {
                    "split": split_id,
                    "found": found.seen,
                    "of": split["rows"]["test"],
                    "related": True,
                }
                facts[name] |= {"by_id": True} if found.by_id else {}
                facts[name] |= {} if split_id in in_use else {"ended": True}
            continue
        related = _related(meta, split)
        copies, unknown = _in_copied_columns(store, meta, rows, split, name)
        if copies is not None:
            parts.append(copies)
            facts[name] = {"split": split_id, "found": copies.len(), "of": copies.len(), "related": True}
        if unknown:
            doubt(name)
        found = _match(store, rows, split, related, named_by)
        if back and not related and not (found and found.seen):
            found = (
                _match(
                    store,
                    rows.rename(back),
                    split,
                    related,
                    [[back.get(c, c) for c in ids] for ids in named_by],
                )
                or found
            )
            found = found and found._replace(
                target=found.target and {{b: c for c, b in back.items()}.get(t, t) for t in found.target}
            )
        total, of = split["rows"]["test"] + split["rows"]["dev"] + split["excluded"], split["rows"]["test"]
        usual = of / max(total, 1)
        # The other table can also hold the rows that the steps left out before the split.
        least = min(usual, of / max(tables.snapshot_meta(store, split["snapshot"])["rows"], 1))
        uses = taken.Held()
        if related:
            uses = taken.uses(store, meta, split, _targets(store, split))
        elif not (found and found.alike) and (behind := _through(store, meta, split)):
            # The table was made from one that is another file, but holds these test rows too.
            found, related, uses, usual = None, True, *behind
            least = usual
        if "after_prepared" in meta["source"] and uses.columns:
            doubt(name)  # other values stand in it than in the file, so rows that are not found prove nothing
        if found is None:
            if not uses.columns:  # nothing of the target is in it
                if not related:
                    nearly(name, split)
                continue
            if (found := _match_without_target(store, rows, split)) is None:
                doubt(name)
                continue
        here, seen, target, apart, *_ = found
        if uses.moved:
            doubt(name)  # a window or the like put values of the target into other rows
        if related and here.len() < usual * meta["rows"]:
            here, seen = _renumbered(store, rows, split, here, seen)
        share = here.len() / max(meta["rows"], 1)
        if related and uses.stacked:
            # Parts below each other can hide that in one of them nothing was found.
            fewest = least - 3 * (least * (1 - least) / max(meta["rows"], 1)) ** 0.5
            if (not uses.mixed and share < fewest) or _unclear_part(store, meta, name, split_id):
                doubt(name)
        if related and not (found.clear and seen >= APART * of and here.len() * APART <= of):
            # A filter keeps about the same share of the test rows as of the others. Far from it, values were changed.
            slack = 5 / max(meta["rows"], 1)
            if not least / TOO_MANY - slack <= share <= max(TOO_MANY * usual, 0.5) + slack:
                if own is not None:
                    doubt(name)
                    continue
                everything = hidden | {*(target or ()), ROW} >= set(rows.collect_schema())
                if target is None or uses.columns - target or everything:
                    doubt(name)  # what comes from the target can have another name here
                if target is None:
                    continue
                hidden |= target
                unclear.append(name)
        elif related:
            pass  # all of them are found, and nothing else looks like them
        elif not seen:
            nearly(name, split)
            continue
        elif split_id in before and (again := _all_still_there(store, rows, split)) is not None:
            here, seen = again, of  # rows that say the same can stand for each other
        elif found.by_chance(meta["rows"]):
            if own is not None:
                continue
            unclear.append(name)
            facts[name] = {"split": split_id, "found": seen, "of": of, "unclear": True, "chance": True}
            continue
        elif here.len() > TOO_MANY * (of + split.get(REPEATS, 0)) or (seen < ENOUGH * of and not apart):
            if own is not None:
                doubt(name)
                continue
            unclear.append(name)
            facts[name] = {"split": split_id, "found": seen, "of": of, "unclear": True}
            continue
        if with_repeats and split.get(REPEATS):
            more += [here, _repeats_here(store, rows, split, related, back)]
            here = here.sort().head(
                max(seen, 1)
            )  # the rest repeats them, and of equal rows any can be the test row
        parts.append(here)
        facts[name] = {"split": split_id, "found": seen, "of": of, "related": related}
        facts[name] |= {} if split_id in in_use else {"ended": True}
        facts[name] |= {"by_id": True} if found.by_id else {}
    if not (facts or hidden or ask or maybe):
        return None
    rows_ = pl.concat(parts).unique().sort() if parts else pl.Series(ROW, [], pl.UInt32)
    every = pl.concat([rows_, *more]).unique().sort() if with_repeats else rows_
    return {
        "id": _keep(store, every),
        "rows": rows_.len(),
        "from": facts,
        **(
            {REPEATS: every.len() - rows_.len(), "tests": _keep(store, rows_)}
            if every.len() > rows_.len()
            else {}
        ),
        **({"hidden": sorted(hidden)} if hidden else {}),
        **({"unclear": unclear} if unclear else {}),
        **({"ask": ask} if ask else {}),
        **({"maybe": maybe} if maybe else {}),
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


def _of_server(
    store: Store, meta: dict, rows: pl.LazyFrame, split: dict, named_by: list[list[str]]
) -> tuple[_Found, pl.Series] | None:
    """What `_match` says for such a table, and which rows repeat a test row. None when a person has to say whether test
    rows can be seen in it."""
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
            none = pl.Series(ROW, [], pl.UInt32)
            return _Found(none, 0, None, True, by_id=True), none  # nothing of the target is in it
        rows, named_by = rows.rename(names), [[names[c] for c in by] for by in named_by]
    found = _match(store, rows, split, True, named_by)
    if found is None:
        return None
    of = split["rows"]["test"]
    if not found.by_id and (found.seen < ENOUGH * of or found.here.len() > TOO_MANY * of):
        return None
    return found, _repeats_here(store, rows, split, True, {})


def seen_before(store: Store, table: str, splits: list[dict]) -> dict[str, pl.Series]:
    """The rows of a table that are test rows of these splits, by split. A pipeline copies its sources each time, so no
    file says that a table holds rows of an older one."""
    meta = tables.table_meta(store, table)
    rows = core.cast_table(tables.source_scan(store, table), meta["types"])
    named_by = _ids(store, table, meta, rows) if splits else []
    out = {}
    for split in splits:
        if store_files.find(store.path / "splits" / split["id"] / "test") and split["rows"]["test"]:
            found = _match(store, rows, split, _related(meta, split), named_by)
            if found and found.here.len() and not found.by_chance(meta["rows"]):
                out[split["id"]] = found.here
    return out


def _in_copied_columns(
    store: Store, meta: dict, rows: pl.LazyFrame, split: dict, name: str
) -> tuple[pl.Series | None, bool]:
    """In which rows a combined table shows a test row in the columns that it copied from one of several tables, such
    as the other sales of the same shop. And whether that cannot be told for one of them."""
    known, of = store.manifest()["tables"], {}
    sides = _sides(store, meta)
    for column, place in sides.columns.items():
        if place and column in meta["types"]:
            of.setdefault(place[0], {})[place[1]] = column
    if len(sides.tables) < 2:
        return None, False
    found, unknown, files = [], False, tables.origins(meta)
    if "made" not in meta["source"]:  # a query can give an answer another name, or calculate with it
        answers = taken.uses(store, meta, split, _targets(store, split)).columns
        text = meta["options"].get("sql")
        named = taken.new_names(text) if text else set()
        unknown = any(c not in sides.columns or named is None or c.lower() in named for c in answers)
    for table, columns in of.items():
        if table not in known or not _there(store, before := tables.table_meta(store, table)):
            continue
        theirs = tables.origins(before)
        if all(split["id"] in files.get(sha, ()) for sha in theirs) or all(
            split["id"] in s for s in theirs.values()
        ):
            continue  # its test rows were left out
        steps, imported = known[table]["steps"], tables.source_scan(store, table)
        imported = core.cast_table(imported, before["types"])
        if theirs.keys() & split.get("origins", {}).keys():
            targets = _targets(store, split)
            held = taken.of_table(store, split, targets, table).columns
            if before["id"] == split["snapshot"]:
                here = _rows_of(store_files.scan(store.path / "splits" / split["id"] / "test"), ROW)
                here = pl.concat([here, repeats_of(store, split["id"])])
            else:
                said = find(store, before, imported, {name: split["id"]}, table=table) or {}
                unknown |= bool(held & columns.keys() and (said.get("ask") or said.get("unclear")))
                here = (
                    store_files.read(file_of(store, said["id"]))[ROW]
                    if said
                    else pl.Series(ROW, [], pl.UInt32)
                )
        else:
            match = _match(store, imported, split, False, _ids(store, table, before, imported))
            if match is None or match.by_chance(before["rows"]):
                continue
            here = match.here
            now_ = core.names_after(steps, before["types"])
            held = {now_.get(t, t) for t in match.target}
        if not here.len() or not held & columns.keys():
            continue
        shown = store_files.scan(tables.view_path(store, table)).filter(pl.col(ROW).is_in(here.implode()))
        shown = shown.select(pl.col(ROW).alias(KEY), *(pl.col(c).alias(n) for c, n in columns.items()))
        one, two = _comparable(rows, shown, list(columns.values()))
        if not _tell_apart(two, list(columns.values())):
            unknown = True
            continue
        found.append(_rows_of(one.join(two, on=list(columns.values()), how="semi", nulls_equal=True), ROW))
        changed = sides.inputs.get(table) != tables.fingerprint(store, table)
        unknown |= changed and not found[-1].len()
    return (pl.concat(found).unique() if found and any(f.len() for f in found) else None), unknown


class _Sides(NamedTuple):
    """From which column of which table each column of a combined table was copied. None for what was worked out."""

    columns: dict[str, list[str] | None]
    tables: list[str]  # all that were combined, also those of which no column is left
    inputs: dict[str, str]  # as those tables were then


def _sides(store: Store, meta: dict, seen: frozenset[str] = frozenset()) -> _Sides:
    """The same for a copy of a combined table and for a query of one, by the names of the columns. Without tables for
    one that has nothing to do with a combined one."""
    source, known = meta["source"], store.manifest()["tables"]
    if "sides" in source:
        return _Sides(**source["sides"])
    if made := source.get("made"):
        copied = {c: m["from"][0] for c, m in made.items() if not m["how"] and len(m["from"]) == 1}
        columns = {c: copied[c] if c in copied and copied[c][1] else None for c in made}
        return _Sides(columns, sorted({c[0] for c in columns.values() if c}), source.get("inputs", {}))
    copied, columns, names, inputs = source.get("copied"), {}, set(), {}
    for table in [copied["table"]] if copied else source.get("inputs", {}):
        if table in seen or table not in known or meta["options"].get("combine"):
            continue
        theirs = tables.table_meta(store, table)
        behind = _sides(store, theirs, seen | {table})
        now = core.names_after(copied["steps"] if copied else known[table]["steps"], theirs["types"])
        here = {now.get(c, c): place for c, place in behind.columns.items()}
        columns = {**columns, **here, **dict.fromkeys(here.keys() & columns.keys())}
        names, inputs = names | {*behind.tables}, inputs | behind.inputs
    return _Sides({c: place for c, place in columns.items() if c in meta["types"]}, sorted(names), inputs)


def sides(store: Store, meta: dict) -> dict | None:
    """What is kept with a copy or a query of a combined table, for when that table is gone or another one."""
    if not meta["source"].keys() & {"copied", "inputs"} or "made" in meta["source"]:
        return None
    found = _sides(store, meta)
    return found._asdict() if len(found.tables) > 1 else None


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
            return taken.in_prepared(before, _targets(store, split))
        found = _match(store, rows, split, False, _ids(store, name, before, rows))
        if found is None or not found.here.len() or found.by_chance(before["rows"]):
            return None
        shares[name] = found.here.len() / max(before["rows"], 1)
        return found.target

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


def _numbers_behind(store: Store, split: dict) -> tuple[str, Callable[[str], pl.Series]] | None:
    """For a split of a table that a model got: the import behind that table, and what gives the numbers there of the
    test rows, or of those that repeat them."""
    meta = tables.snapshot_meta(store, split["snapshot"])
    if "prepared" not in meta["source"]:
        return None
    number = meta["source"]["prepared"]["number"]
    if number not in meta["columns"]:
        return None

    def there(part: str) -> pl.Series:
        here = _imported(store, split).join(_part(store, split, part).select(ROW), on=ROW, how="semi")
        numbers = here.select(pl.col(number).cast(pl.Int64, strict=False) - 1)
        return numbers.collect(engine="streaming")[number]

    return meta["source"]["prepared"]["snapshot"], there


def _of_prepared(
    store: Store, meta: dict, rows: pl.LazyFrame, split: dict, with_repeats: bool = False
) -> tuple[pl.Series | None, bool]:
    """Which rows of a table that a model got are test rows of this split, and whether that cannot be told. Its values
    are others than in the file, but each row has the number that it has there."""
    snapshot, number = meta["source"]["prepared"]["snapshot"], meta["source"]["prepared"]["number"]
    if number not in rows.collect_schema():
        return None, True
    if snapshot == split["snapshot"]:
        test, unclear = _rows_of(store_files.scan(tables.split_file(store, split["id"], "test")), ROW), False
        if with_repeats:
            test = pl.concat([test, repeats_of(store, split["id"])])
    else:
        try:
            before = tables.snapshot_meta(store, snapshot)
        except (OSError, PipelineError):
            return None, True
        if not _there(store, before):
            return None, True
        lf = core.cast_table(tables.source_rows(store, snapshot), before["types"])
        found = find(store, before, lf, {split["table"]: split["id"]}, with_repeats=with_repeats)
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
        found = find(store, before, rows, {name: split_id}, table=part) or {}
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


class _Found(NamedTuple):
    here: pl.Series  # numbers of the test rows in the table
    seen: int  # how many different test rows they are
    target: set[str] | None  # the columns there that hold the target, or what it is worked out from
    apart: bool  # whether the values tell the test rows apart, so that a few of them prove as much as all
    alike: bool = True  # whether the table has the columns of the file, and not only some of them
    chance: float = 0.0  # share of the rows to learn from that have the values of a test row
    of: int = 1  # so many rows to learn from were looked at
    usual: float = 0.0  # rows that would be found if only numbers that start again in each file were the same
    clear: bool = False  # whether the test rows differ from each other in the columns that both have
    by_id: bool = False  # whether an id that names each row was there to find them by

    def by_chance(self, rows: int) -> bool:
        """Whether a table of so many rows holds no more of these values than any other rows of the same kind would,
        within three standard errors. Then nobody can tell if test rows are among them."""
        if self.usual and self.here.len() <= SLACK * self.usual + 3 * self.usual**0.5:
            return True
        spread = (self.chance * (1 - self.chance) * (rows + rows**2 / self.of)) ** 0.5
        return self.chance > 0 and self.here.len() <= self.chance * rows + 3 * spread


def _match_without_target(store: Store, rows: pl.LazyFrame, split: dict) -> _Found | None:
    """The same for a query that gave the target another name or made something of it: by the other columns, when they
    tell the test rows apart."""
    columns = [c for c in rows.collect_schema() if c != ROW]
    here, seen = [], []
    for variant in _variants(store, split, True):
        common = [c for c in columns if c in variant.columns and c not in variant.targets]
        if len(common) < 2:
            continue
        one, two = _comparable(rows, variant.rows().rename({ROW: KEY}), common)
        if not _tell_apart(two, common):
            continue
        here.append(_rows_of(one.join(two, on=common, how="semi", nulls_equal=True), ROW))
        seen.append(_rows_of(two.join(one, on=common, how="semi", nulls_equal=True), KEY))
    return (
        _Found(pl.concat(here).unique(), pl.concat(seen).n_unique(), None, True, clear=True) if here else None
    )


def _tell_apart(test: pl.LazyFrame, columns: list[str]) -> bool:
    kinds, count = test.select(pl.struct(columns).n_unique(), pl.len()).collect().row(0)
    return kinds >= APART * count


def _match(
    store: Store, rows: pl.LazyFrame, split: dict, related: bool, named_by: list[list[str]]
) -> _Found | None:
    """The test rows in `rows`. None if the two tables cannot hold the same rows. A row with the same id as a test row is
    that row, also when a value in it was corrected. `named_by` are ids that name each of `rows` once."""
    columns = [c for c in rows.collect_schema() if c != ROW]
    here, seen, called, apart, fits, chance, of = [], [], set(), True, False, 0.0, 1
    distinct, usual, by_id = True, 0.0, False
    for variant in _variants(store, split, related):
        common = [c for c in columns if c in variant.columns]
        if not variant.targets & {*common}:
            continue
        alike = _same_kind(columns, variant.columns, common, related)
        if not alike and len(common) < 3:
            continue
        one, two = _comparable(rows, variant.rows().rename({ROW: KEY}), common)
        told = _tell_apart(two, common)
        clear, distinct = related or told, distinct and told
        if not alike and not clear:
            continue  # few columns in common that hold the same values in many rows
        apart, called, fits = apart and clear, called | variant.targets & {*common}, fits or alike
        if ids := next((c for c in named_by if {*c} <= {*common} and _one_each(variant.every(), c)), None):
            mine, theirs = _in_both(one, two, ids)  # so no other values can make two rows the same by chance
            here.append(mine)
            seen.append(theirs)
            by_id = True
            continue
        mine, theirs = _in_both(one, two, common)
        if theirs.len() < split["rows"]["test"] and (cut := _cut_numbers(store, split, two, common)):
            # Up to version 0.1 the numbers of a workbook lost what is behind the ninth decimal.
            a, b = _in_both(one.with_columns(cut), two.with_columns(cut), common)
            mine, theirs, cut = (a, b, cut) if b.len() > theirs.len() else (mine, theirs, [])
        else:
            cut = []
        if not related and mine.len():
            others, two = _comparable(variant.others(), variant.rows().rename({ROW: KEY}), common)
            same, count = _share_of(others.with_columns(cut), two.with_columns(cut), common)
            chance, of = max((chance, of), (same, count))
            whole = [c for c in common if rows.collect_schema()[c].is_integer()]
            usual = max(usual, _by_numbers(one, two, others, common, whole))
        here.append(mine)
        seen.append(theirs)
    if not called:
        return None
    return _Found(
        pl.concat(here).unique(),
        pl.concat(seen).n_unique(),
        called,
        apart,
        fits,
        chance,
        of,
        usual,
        distinct,
        by_id,
    )


def _repeats_here(
    store: Store, rows: pl.LazyFrame, split: dict, related: bool, back: dict[str, str]
) -> pl.Series:
    """The rows of a table that are the same as one that repeats a test row of this split, for a table in which the test
    rows themselves were found. In a newer file such rows come back, because no step has left them out yet."""
    found = [pl.Series(ROW, [], pl.UInt32)]
    if not split.get(REPEATS):
        return found[0]
    for mine in (rows, *([rows.rename(back)] if back else [])):
        columns = [c for c in mine.collect_schema() if c != ROW]
        for variant in _variants(store, split, related, REPEATS):
            common = [c for c in columns if c in variant.columns]
            if not _same_kind(columns, variant.columns, common, related) and len(common) < 3:
                continue
            one, two = _comparable(mine, variant.rows().rename({ROW: KEY}), common)
            if not related or _tell_apart(two.unique(common), common):
                found.append(_in_both(one, two, common)[0])
    return pl.concat(found).unique()


def _share_of(others: pl.LazyFrame, test: pl.LazyFrame, columns: list[str]) -> tuple[float, int]:
    """Which share of the rows to learn from has the same values as a test row, and of how many."""
    every = others.collect(engine="streaming")
    same = every.lazy().join(test, on=columns, how="semi", nulls_equal=True).select(pl.len()).collect().item()
    return same / max(every.height, 1), max(every.height, 1)


def _all_still_there(store: Store, rows: pl.LazyFrame, split: dict) -> pl.Series | None:
    """Rows with the values of the test rows, as many of each kind as there were, when the file of a split is in this
    table as a whole: every row as often as before. For tables whose rows cannot be told apart. None if it is not."""
    columns = rows.collect_schema().names()
    for variant in _variants(store, split, False):
        by = variant.columns
        if not {*by} <= {*columns}:
            continue
        new, old = _comparable(rows, variant.every().rename({ROW: KEY}), by)
        test = _comparable(rows, variant.rows().rename({ROW: KEY}), by)[1]
        now = new.group_by(by).agg(pl.len().alias("__now"))
        then = old.group_by(by).agg(pl.len().alias("__then"))
        fewer = then.join(now, on=by, how="left", nulls_equal=True).filter(
            pl.col("__now").fill_null(0) < pl.col("__then")
        )
        if fewer.select(pl.len()).collect(engine="streaming").item():
            continue
        # Those that repeat a test row are as many rows more.
        again = [
            _comparable(rows, v.rows().rename({ROW: KEY}), by)[1]
            for v in _variants(store, split, False, REPEATS)
            if v.columns == by
        ][:1]
        wanted = pl.concat([test, *again]).group_by(by).agg(pl.len().alias("__wanted"))
        each = new.with_columns(pl.col(ROW).rank("ordinal").over(by).alias("__nr"))
        each = each.join(wanted, on=by, nulls_equal=True).filter(pl.col("__nr") <= pl.col("__wanted"))
        return _rows_of(each, ROW)
    return None


def _nearly(store: Store, rows: pl.LazyFrame, split: dict) -> tuple[str, int] | None:
    """The one column in which rows of this table differ from test rows that they are otherwise equal to, and how many
    test rows that are. It can have other values, or be gone or called otherwise. Another value of the target is no
    such change: then the answer of the test row is not in this table."""
    columns = [c for c in rows.collect_schema() if c != ROW]
    for variant in _variants(store, split, False):
        common = [c for c in columns if c in variant.columns]
        gone = [c for c in variant.columns if c not in common]
        if len(gone) > 1 or (gone and len(common) == len(columns)) or len(common) < (2 if gone else 3):
            continue
        new, test = _comparable(rows, variant.rows().rename({ROW: KEY}), common)
        some = test.collect(engine="streaming")
        some = some.sample(min(some.height, SOME), seed=0)
        without = {}
        for out in gone or [c for c in common if c not in variant.targets] or common:
            each = [pl.col(c).hash(seed=i) for i, c in enumerate(common) if c != out]
            without[out] = functools.reduce(operator.add, each)
        kinds = some.select(e.alias(c) for c, e in without.items())
        told = {c: e for c, e in without.items() if kinds[c].n_unique() >= APART * some.height}
        if not told:
            continue
        found = new.select(e.filter(e.is_in(kinds[c].implode())).implode().alias(c) for c, e in told.items())
        for out, there in found.collect(engine="streaming").to_dict(as_series=False).items():
            count = len({*there[0]})
            if count < ENOUGH * some.height:
                continue
            left = [c for c in common if c != out]
            others, two = _comparable(variant.others(), variant.rows().rename({ROW: KEY}), left)
            whole = [c for c in left if rows.collect_schema()[c].is_integer()]
            here, _ = _in_both(new, two, left)
            usual = _by_numbers(new.select(ROW, *left), two, others, left, whole)
            match = _Found(here, count, None, True, True, *_share_of(others, two, left), usual)
            if not match.by_chance(new.select(pl.len()).collect().item()):
                return out, round(count / some.height * split["rows"]["test"])
    return None


def _by_numbers(
    new: pl.LazyFrame, test: pl.LazyFrame, others: pl.LazyFrame, columns: list[str], whole: list[str]
) -> float:
    """How many rows would match a test row if the two tables had nothing in common but one column that says the same in
    every file, such as numbers that start again at 1, the days of a month or the names of the shops. Rows with the same
    number are then as alike as any two rows of the first table. The most that any such column gives."""
    mine, rest = (t.select(columns).collect(engine="streaming") for t in (test, others))
    mine, rest = mine.sample(min(len(mine), SOME), seed=0), rest.sample(min(len(rest), 10 * SOME), seed=0)
    # Each column has a seed of its own, so that yes and no is not the same as no and yes in the sum.
    a, b = (
        np.column_stack([t[c].hash(seed=i).to_numpy() for i, c in enumerate(columns)]) for t in (mine, rest)
    )
    place = {c: i for i, c in enumerate(columns)}

    def alike(by: list[str]) -> float:
        """How often two rows of the first table say the same in all other columns."""
        at = [place[c] for c in by]
        one, two = (
            h.sum(axis=1) - h[:, at].sum(axis=1) for h in (a, b)
        )  # sums of hashes, so that each is quick
        (kinds, times), (others_, more) = (np.unique(h, return_counts=True) for h in (one, two))
        _, left, right = np.intersect1d(kinds, others_, assume_unique=True, return_indices=True)
        return float(times[left] @ more[right]) / max(len(one) * len(two), 1)

    ways = {(c,) for c in columns if len(columns) > 1}
    if len(whole) > 1:
        ways |= {tuple(by) for c in whole if 1 < len(by := _go_together(new, mine, c, whole)) < len(columns)}
    most, count = 0.0, new.select(pl.len()).collect().item()
    for way in ways:
        if not (share := alike(list(way))):
            continue
        by = list(way)
        times = test.group_by(by).agg(pl.len().cast(pl.Float64).alias("__times"))
        here = new.group_by(by).agg(pl.len().cast(pl.Float64).alias("__rows"))
        pairs = here.join(times, on=by, nulls_equal=True).select((pl.col("__times") * pl.col("__rows")).sum())
        expected = pairs.collect(engine="streaming").item() * share
        most = max(most, count * -math.expm1(-expected / max(count, 1)))
    return most


def _go_together(new: pl.LazyFrame, test: pl.DataFrame, column: str, whole: list[str]) -> list[str]:
    """The columns of whole numbers that agree wherever this one does, such as two that both count the rows."""
    if test[column].n_unique() < test.height / 2:
        return [column]
    both = new.select(whole).join(
        test.lazy().select(whole), on=column, nulls_equal=True, suffix=" of the test"
    )
    rest = [c for c in whole if c != column]
    same = both.select(pl.col(c).eq_missing(pl.col(f"{c} of the test")).mean() for c in rest)
    return [column, *(c for c, v in zip(rest, same.collect().row(0), strict=True) if (v or 0) > 0.98)]


def _in_both(one: pl.LazyFrame, two: pl.LazyFrame, columns: list[str]) -> tuple[pl.Series, pl.Series]:
    return (
        _rows_of(one.join(two, on=columns, how="semi", nulls_equal=True), ROW),
        _rows_of(two.join(one, on=columns, how="semi", nulls_equal=True), KEY),
    )


def _cut_numbers(store: Store, split: dict, test: pl.LazyFrame, columns: list[str]) -> list[pl.Expr]:
    """The columns of a workbook whose numbers have to be compared as older versions of the app read them."""
    source = tables.snapshot_meta(store, split["snapshot"])["source"]
    names = [source["name"], *(f["file"] for f in source.get("files", []))]
    if not any(Path(name).suffix.lower() in tables.EXCEL_FILES for name in names):
        return []
    kinds = test.collect_schema()
    return [pl.col(c).round(9) for c in columns if kinds[c].is_float()]


def _could_hold(store: Store, rows: pl.LazyFrame, split: dict) -> bool:
    """Whether the columns of a table are those of a split whose rows cannot be read any more."""
    columns = [c for c in rows.collect_schema() if c != ROW]
    return any(
        v.targets & {*columns}
        and _same_kind(columns, v.columns, [c for c in columns if c in v.columns], False)
        for v in _variants(store, split, False)
    )


class _Variant(NamedTuple):
    """The test rows as another table can hold them. They are read only when the names of the columns fit, so that a
    damaged file stops no table that has nothing to do with it."""

    columns: list[str]
    rows: Callable[[], pl.LazyFrame]
    targets: set[str]  # the target, or in a file the columns that a step works it out from
    answers: set[str]  # those, and in survival also what says whether it happened
    others: Callable[[], pl.LazyFrame]  # some rows to learn from, in the same form
    every: Callable[[], pl.LazyFrame]  # all rows of the file


def _before_copy(meta: dict) -> dict[str, str]:
    """The names that the columns of a copy had before the fixes of its table gave them new ones: {name now: name then}.
    A newer file comes with those."""
    steps = (meta["source"].get("copied") or {}).get("steps") or []
    named = [old for step in steps if step["op"] == "rename" for old in step["names"]]
    before, columns = core.names_before(steps, [*meta["columns"], *named]), meta["columns"]
    return {c: before[c] for c in columns if before.get(c, c) not in columns}


def in_file(steps: list[dict], columns: Iterable[str], answers: Iterable[str]) -> set[str]:
    """The columns of a file that these columns of the cleaned table come from. A formula takes its values from several,
    and what somebody's own code makes can come from any."""
    columns = list(columns)
    of, own_code = {c: {c} for c in columns}, False
    for step in steps:
        if step["op"] == "rename":
            of = {step["names"].get(c, c): found for c, found in of.items()}
        elif step["op"] == "derive":
            read = core.formula_columns(step["formula"])
            whole = {*columns} if own_code and read - of.keys() else set()
            of[step["name"]] = whole.union(*(of.get(c, ()) for c in read))
        own_code |= step["op"] == "python"
    return set().union(*(of.get(a) or ({*columns} if own_code else {a}) for a in answers))


def behind(store: Store, meta: dict, table: str) -> dict[str, list[str]]:
    """What the columns of a table that was made from others are called there, or were worked out from. It is kept with
    the table, for when the others are gone or have changed."""
    from .origin import Origins  # it reads runs, which need this module

    source = meta["source"]
    if "behind" in source or not source.keys() & {"inputs", "copied", "of_run"}:
        return source.get("behind", {})
    return Origins(store, dated=False).behind(table, meta)


def steps(store: Store, meta: dict, table: str) -> dict[str, dict]:
    """The dates of a table made from others that name a step of time by its start. Kept for the same reason."""
    from .origin import steps_of

    source = meta["source"]
    if "steps" in source or not source.keys() & {"inputs", "copied", "of_run"}:
        return source.get("steps", {})
    return {c: step for c, step in steps_of(store, [table], meta).get(table, {}).items() if step}


def _targets(store: Store, split: dict) -> set[str]:
    """Every name under which a table can hold the target of a split, or what it is worked out from."""
    return set().union(*(v.targets for v in _variants(store, split, True)))


def _part(store: Store, split: dict, part: str) -> pl.LazyFrame:
    """The test rows of a split, or those that repeat them."""
    if part == REPEATS and not split.get(REPEATS):
        return _part(store, split, "test").head(0)
    return store_files.scan(tables.split_file(store, split["id"], part)).drop(FOLD, strict=False)


def _variants(store: Store, split: dict, related: bool, part: str = "test") -> list[_Variant]:
    """The test rows with the name of the target: as they were in the file, and after the cleaning. A fix can have given
    columns new names, before the split or since. The same for the `part` with the rows that repeat them."""
    test = _part(store, split, part)
    meta = tables.snapshot_meta(store, split["snapshot"])
    columns, before = meta["columns"], behind(store, meta, split["table"])
    # A file holds the count itself, not what it is for one of what it was counted over.
    held = split["counted"]["count"] if split.get("counted") else split["target"]
    happened = [split["event"]["column"]] if split.get("event") else []
    targets, answers = (in_file(split["steps"], columns, a) for a in ([held], [held, *happened]))
    targets, answers = (a.union(*(before.get(c, ()) for c in a)) for a in (targets, answers))
    then = core.names_after(split["steps"], columns)

    dev = store_files.scan(tables.split_file(store, split["id"], "dev"))
    some = dev.select(ROW).filter(pl.col(ROW).hash(seed=0) % max(split["rows"]["dev"] // SAMPLE, 1) == 0)

    def imported(names: dict[str, str], part: pl.LazyFrame) -> pl.LazyFrame:
        return _imported(store, split).join(part.select(ROW), on=ROW, how="semi").rename(names)

    def imported_as(names: dict[str, str]) -> _Variant:
        there = [names.get(c, c) for c in columns]
        return _Variant(
            there,
            lambda: imported(names, test),
            {names.get(c, c) for c in targets},
            {names.get(c, c) for c in answers},
            lambda: imported(names, some),
            lambda: _imported(store, split).rename(names),
        )

    def cleaned(names: dict[str, str]) -> _Variant:
        there = [c for c in test.collect_schema() if c != ROW]
        names = {a: b for a, b in names.items() if a in there}
        others = dev.select(ROW, *there)
        return _Variant(
            [names.get(c, c) for c in there],
            lambda: test.rename(names),
            {names.get(c, c) for c in [split["target"], *(then[c] for c in targets if c in then)]},
            {names.get(c, c) for c in [split["target"], *happened, *(then[c] for c in answers if c in then)]},
            lambda: others.rename(names),
            lambda: pl.concat([others, test.select(ROW, *there)]).rename(names),
        )

    out = [imported_as({})]
    if any(c != n for c, n in then.items()):
        out.append(imported_as(then))
    if back := _before_copy(meta):
        out.append(imported_as(back))
    if related:  # joins and queries read the cleaned rows
        out.append(cleaned({}))
    entry = store.manifest()["tables"].get(split["table"])
    since = {}
    if entry and entry["snapshot"] == split["snapshot"]:
        since = renames.changed(split["steps"], entry["steps"], columns)
    if since:
        out.append(imported_as({c: since.get(n, n) for c, n in then.items()}))
        if related:
            out.append(cleaned(since))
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
    """The same columns in the same types: 5 in one file is 5.0 in the next, when that has a 5.5 further down, and a day
    in a workbook is midnight in a text file. A time of day is a number of hours, and was text in tables from before."""
    a, b = one.collect_schema(), two.collect_schema()
    text = pl.String | pl.Categorical | pl.Enum

    def hours(column: str, dtype: pl.DataType) -> pl.Expr:
        if not isinstance(dtype, text):
            return pl.col(column).cast(pl.String)
        value = pl.col(column).cast(pl.String)
        return pl.coalesce(core.cast_expr(column, "time", pl.String()).cast(pl.String), value)

    def plain(column: str, dtype: pl.DataType) -> pl.Expr:
        if a[column].is_numeric() and b[column].is_numeric():
            return pl.col(column).cast(pl.Float64)
        if a[column].is_numeric() != b[column].is_numeric():
            return hours(column, dtype)
        if {a[column].base_type(), b[column].base_type()} == {pl.Date, pl.Datetime}:
            return pl.col(column).cast(pl.Datetime("us"))
        return pl.col(column) if a[column] == b[column] else pl.col(column).cast(pl.String)

    return one.select(ROW, *(plain(c, a[c]) for c in columns)), two.select(
        KEY, *(plain(c, b[c]) for c in columns)
    )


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
    said, chance = [], []
    for source, f in (found or {}).get("from", {}).items():
        whose = "the table that it replaces" if source == name else source
        if f.get("nearly"):
            if source != name:  # for the table that it replaces it is said that they were not found
                said.append(
                    f"{f['found']:,} of the {f['of']:,} test rows of {whose} may be in this table with a change in "
                    f"{f['nearly']}. Nobody can tell whether they are the same rows, so none are locked here."
                )
        elif f.get("chance"):
            chance.append(whose)
        elif f.get("unclear"):
            said.append(
                f"This looks like a newer version of {whose}, but its test rows cannot be told apart from others with "
                "the same values, so none are locked here. Set test rows aside again for this table."
            )
        elif f.get("ended") and f["found"]:
            said.append(
                f"Test rows of {whose} from before are in this table too: {f['found']:,}. They stay locked until you set test rows aside again. Rows with "
                "changed values are only recognised by an id."
            )
        elif not f["related"]:
            looks = "looks like a newer version of" if f["found"] >= ENOUGH * f["of"] else "has rows of"
            verbs = ("was", "is") if f["found"] == 1 else ("were", "are")
            said.append(
                f"This {looks} {whose}. {f['found']:,} of its {f['of']:,} test rows {verbs[0]} found and {verbs[1]} "
                "locked. Rows with changed values are only recognised by an id."
            )
    if chance:
        said.append(
            f"Some rows have the same values as test rows of {listed(chance)}, but not more than chance gives with so few "
            "different values. Nobody can tell whether test rows are among them, so none are locked here."
        )
    return said


NOT_FOUND = "Test rows can be in sight now:"


def not_found(missing: list[dict]) -> list[str]:
    """What a person reads when test rows are missing in rows that were put in place by hand."""
    return [
        f"{NOT_FOUND} {m['missing']:,} of the {m['of']:,} test rows of {m['table']} were not found in the new rows. They "
        "are gone, or a value in them changed. Set test rows aside again before you explore or train."
        for m in missing
    ]


def _all_held(store: Store, after: dict, past: list[Ended], names: Iterable[str]) -> dict[str, dict | None]:
    """Which test rows of others are locked in these tables when the project has the tables and splits of `after`."""
    manifest, out = store.manifest(), {}
    for name in names:
        meta = tables.table_meta(store, name)
        if not _there(store, meta):
            continue
        rows = core.cast_table(tables.source_scan(store, name), meta["types"])
        splits, own = candidates(after, name, meta["id"], past), None
        if name in after["locks"]:
            own = [
                s
                for other, s in splits.items()
                if other != name  # an earlier table can have had the name of this one, with other rows
                and other in after["locks"]
                and other in manifest["tables"]
                and tables.rows_alike(store, name, other)
            ]
        was = manifest["tables"][name].get("locked") or {}
        found = find(store, meta, rows, splits, own, after["locks"], sure(was), name)
        if found and was.get("fine") and {k: v for k, v in was.items() if k != "fine"} == found:
            asked = {s for s in found["ask"] if after["locks"].get(s) != tables.locks(manifest).get(s)}
            found |= {} if asked else {"fine": True}  # a yes holds until other rows are locked
        out[name] = found
    return out


def for_others(store: Store, table: str, split_id: str) -> tuple[dict[str, dict | None], list[str]]:
    """After a split of `table`: which test rows of others are locked now in every table, and the earlier splits that
    it ends. One with test rows of its own leaves out those of the others too, so that no split opens what another one
    locked."""
    manifest = store.manifest()
    entry, past = manifest["tables"][table], ended(store, manifest)
    held = entry.get("locked") or {}
    names = {*held.get("from", {}), *held.get("ask", [])}
    here = {s for name, s in candidates(manifest, table, entry["snapshot"], past).items() if name in names}
    ends = {e.split for e in past if e.table == table and e.split in here}
    ends |= {tables.locks(manifest).get(table)} - {None, split_id}
    # Two tables with the same rows can have the very same split. It goes on for the other one.
    ends -= {s for name, s in tables.locks(manifest).items() if name != table}
    after = {**manifest, "locks": {**tables.locks(manifest), table: split_id}}
    after["active_split"] = {"id": split_id, "table": table}
    line = {"event": "split created", "split": split_id, "table": table, "ends": sorted(ends)}
    return _all_held(store, after, ended(store, after, line), manifest["tables"]), sorted(ends)


def without(store: Store, table: str) -> dict[str, dict | None]:
    """Which test rows stay locked in other tables with the very same rows, when `table` is removed or gets new rows."""
    manifest = store.manifest()
    if table not in tables.locks(manifest):
        return {}
    after = {**manifest, "tables": {n: e for n, e in manifest["tables"].items() if n != table}}
    after["locks"] = {n: s for n, s in tables.locks(manifest).items() if n != table}
    if after.get("active_split", {}).get("table") == table:
        del after["active_split"]
    alike = [n for n in after["tables"] if tables.rows_alike(store, n, table)]
    return _all_held(store, after, ended(store, after), alike)


def lock(manifest: dict, held: dict[str, dict | None]) -> None:
    for name, found in held.items():
        if entry := manifest["tables"].get(name):
            entry.pop("locked", None)
            if found:
                entry["locked"] = found
