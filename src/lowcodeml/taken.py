"""Which columns of a table can hold something of the target of a split, through every query, copy and combination that
lies between. Only so can its test rows be kept out of a table that calls the target otherwise. In doubt a column counts
as one that does: then the rows are looked for by the other columns, or a person is asked."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field

from . import data as tables
from . import portable as core
from . import sql as queries
from .project import Store

# Where a query takes every column without naming it: SELECT *, t.*, COLUMNS(...), UNPIVOT, or FROM alone; or where it
# goes by the place of a column or gives all of them other names.
_EVERY = re.compile(
    r"\bselect\s+(?:distinct\s+|all\s+)?\*|[,.]\s*\*|\bcolumns\s*\(|\bunpivot\b|\bpivot\b"
    r"|(?:^|\(|\bunion|\ball)\s*from\b|(?<!\w)#\d"
    r"|\b(?:from|join)\s+[\w.\"]+\s+(?:as\s+)?\w+\s*\(",
    re.IGNORECASE,
)
_ROWS = re.compile(r"\b(?:where|having|qualify|on|using)\b", re.IGNORECASE)
_WINDOW = re.compile(r"\w+\s*\([^()]*\)[^(),]*\bover\s*(?:\([^()]*\)|\w+)", re.IGNORECASE)


@dataclass
class _Held:
    """What a table has of the target, by the names its columns have when a query reads them."""

    columns: set[str] = field(default_factory=set)
    every: set[str] = field(default_factory=set)  # all its columns
    changed: bool = False  # since it was read, so it can have had a column that is gone
    unknown: bool = False  # nobody can say what it was, or which column a name meant
    moved: bool = False  # values of the target can stand in other rows than their own


def _made(source: dict) -> bool:
    """Made from other tables, not read from a file."""
    return any(k in source for k in ("inputs", "copied", "of_run", "origins"))


class _Search:
    def __init__(self, store: Store, split: dict, targets: set[str], there: Callable | None):
        self.store, self.split, self.targets, self.there = store, split, targets, there
        self.known = store.manifest()["tables"]
        self.open: list[str] = []

    def before(self, meta: dict) -> dict[str, _Held]:
        """The tables that this one was made from, with what they have of the target."""
        source, files = meta["source"], tables.origins(meta)
        copied = source.get("copied") or source.get("of_run")
        made_from = {**source.get("inputs", {}), **source.get("made_from", {})}
        if copied:
            made_from.setdefault(copied["table"], None)
        out = {}
        for name, was in made_from.items():
            if name not in self.known or name in self.open:
                out[name] = _Held(unknown=True)
                continue
            there = tables.table_meta(self.store, name)
            changed = bool(was) and was != tables.fingerprint(self.store, name)
            shared = files.keys() & tables.origins(there).keys()
            if not shared:  # another table has this name now, or it never had anything of these files
                if changed or not was:
                    out[name] = _Held(unknown=True)
                continue
            if all(self.split["id"] in files[sha] for sha in shared):
                continue  # its test rows were left out when it was read
            exact = copied and copied["table"] == name
            out[name] = self.of(name, there, copied["steps"] if exact else self.known[name]["steps"])
            out[name].changed = changed
            # Made again since: a query of the same name can give the same names to other columns.
            again = _made(there["source"]) and there["imported"] >= meta["imported"]
            out[name].unknown |= changed and (
                again or any(s["op"] in ("rename", "derive", "python") for s in self.known[name]["steps"])
            )
        return out

    def of(self, name: str, meta: dict, steps: list[dict]) -> _Held:
        self.open.append(name)
        try:
            raw = self.raw(name, meta)
        finally:
            self.open.pop()
        held = after(raw, steps)
        if name == self.split["table"] or meta["id"] == self.split["snapshot"]:
            held.columns |= self.targets | after(raw, self.split["steps"]).columns
        return held

    def raw(self, name: str, meta: dict) -> _Held:
        """The same by the names in its file, before any fix."""
        columns, source = set(meta["types"]), meta["source"]
        made = _made(source)
        mine = not made and tables.origins(meta).keys() & self.split.get("origins", {}).keys()
        if meta["id"] == self.split["snapshot"] or mine:
            now = core.names_after(self.split["steps"], meta["types"])
            return _Held({c for c in columns if {c, now.get(c, c)} & self.targets}, columns)
        if not made and self.there and (found := self.there(name, meta)):
            return _Held(found, columns)
        return self.taken(meta) if made else _Held(every=columns)

    def taken(self, meta: dict) -> _Held:
        """What the recipe of a table takes from those before it."""
        columns, source = set(meta["types"]), meta["source"]
        before = self.before(meta)
        out = _Held(every=columns, moved=any(h.moved for h in before.values()))
        everything = _Held(set(columns), columns, moved=out.moved)
        if not any(h.columns or h.unknown or h.changed for h in before.values()):
            # Only the files are known, not how it was made of them, such as the rows that differ between two tables.
            told = any(k in source for k in ("inputs", "copied", "of_run"))
            return out if told else everything
        if any(h.unknown for h in before.values()):
            return everything
        if copied := source.get("copied") or source.get("of_run"):
            held = before[copied["table"]].columns
            found = source.get("found", {})
            out.columns = {c for c in columns if held & {c, *found.get(c, ())}}
        elif made := source.get("made"):
            for column in columns:
                read = made.get(column, {}).get("from")
                if read is None or any(
                    c in before[t].columns or c not in {None, *before[t].every}
                    for t, c in read
                    if t in before
                ):
                    out.columns.add(column)
        elif not (text := meta["options"].get("sql")):
            return everything
        else:
            out.columns = self.by_query(text, columns, before)
            names = set().union(*(h.columns for h in before.values()))
            out.moved |= any(_mentions(names, part) for part in _WINDOW.findall(text))
        return out

    def by_query(self, text: str, columns: set[str], before: dict[str, _Held]) -> set[str]:
        names = set().union(*(h.columns for h in before.values()))
        rest = _without_left_out(names, text)
        named = _mentions(names, rest) or _EVERY.search(rest) or _whole_row(before, rest)
        if not named and not any(h.changed for h in before.values()):
            return set()
        rows = _ROWS.search(rest)
        if rows and _mentions(names, rest[rows.start() :]):
            return columns  # which rows are there tells something too
        low = {n.lower() for n in names}
        every = low | {c.lower() for h in before.values() for c in h.every}
        read = queries.columns_read(text, sorted(columns), every)
        return {c for c in columns if c not in read or read[c] & low}


def after(held: _Held, steps: list[dict]) -> _Held:
    """What the fixes of a table make of it."""
    has, every = set(held.columns), set(held.every)
    for step in steps:
        if step["op"] == "python":
            has = set(every) if has else has
        elif step["op"] == "rename":
            has, every = ({step["names"].get(c, c) for c in names} for names in (has, every))
        elif step["op"] == "derive":
            every.add(step["name"])
            if core.formula_columns(step["formula"]) & has:
                has.add(step["name"])
            else:
                has.discard(step["name"])
        elif (core.step_columns(step) or set()) & has:
            has |= core.changes(step) & every
    return _Held(has, every, moved=held.moved)


def _mentions(names: set[str], text: str) -> bool:
    return any(re.search(rf"(?<!\w){re.escape(n)}(?!\w)", text, re.IGNORECASE) for n in names)


def _whole_row(before: dict[str, _Held], text: str) -> bool:
    """Whether a query takes a whole row as one value: `SELECT to_json(orders) FROM orders`."""
    return any(
        re.search(
            rf'(?:\bselect|\bby|,|\w\()\s*"?{re.escape(t)}"?\s*(?:,|\)|\bas\b|\bfrom\b)', text, re.IGNORECASE
        )
        for t in before
    )


def _without_left_out(names: set[str], text: str) -> str:
    """The query without the columns that it only leaves out, and their star: SELECT * EXCLUDE (churn)."""
    for name in names:
        word = re.escape(name)
        for left_out in (
            rf'\bexclude\s*\([^)]*(?<!\w)"?{word}"?(?!\w)[^)]*\)',
            rf'\bexclude\s+"?{word}"?(?!\w)',
        ):
            text = re.sub(rf"(\w+\.)?\*\s*{left_out}", " ", text, flags=re.IGNORECASE)
    return text


def uses(
    store: Store, meta: dict, split: dict, targets: set[str], there: Callable | None = None
) -> tuple[int, bool]:
    """How many columns of a table can hold something of the target of a split, taken directly or through tables
    between, and whether values of it can stand in other rows.

    `there` says for another file what its target is called, when it holds test rows of the split too."""
    source = meta["source"]
    if not any(k in source for k in ("inputs", "copied", "of_run", "origins")):
        return 0, False
    held = _Search(store, split, targets, there).taken(meta)
    return len(held.columns), held.moved
