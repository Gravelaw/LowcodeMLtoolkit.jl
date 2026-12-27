"""A table of the project as a model gets it: with the fixes that the table has itself.

A model repeats the table steps it learned with on the rows as they were imported. A table can have other fixes, or more.
Those are made here first. What both have is made once, and where the order matters too much for that, nothing is
predicted."""

from __future__ import annotations

import ast
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

import polars as pl

from . import data as tables
from . import portable as core
from . import renames, store_files
from .portable import ROW, PipelineError
from .project import digest

if TYPE_CHECKING:
    from .project import Store
    from .scoring import Scorer


@dataclass
class Shown:
    """`names` says which columns the model knows under another name, `fixes` changes with the fixes that were made here;
    without any it is None, and the rows are those of the import."""

    lf: pl.LazyFrame
    names: dict[str, str]
    notes: list[str] = field(default_factory=list)
    fixes: str | None = None

    @property
    def named(self) -> pl.LazyFrame:
        return self.lf.rename(self.names)


@dataclass
class _Part:
    """One column of one step, by the names that the model has for the columns of the file."""

    at: int
    column: str | None  # what it writes; None for a step that removes rows, "" for own Python code
    reads: set[str]
    key: str


def for_scorer(
    store: Store, scorer: Scorer, table: str, given: dict[str, str] | None = None, more: Iterable[str] = ()
) -> Shown:
    """The rows of a table for a model. `more` are columns that are read beside its inputs."""
    if not (store.table_entry(table)["steps"] or store.table_entry(table)["types"] or _copied(store, table)):
        wanted = [*core.read_inputs(scorer.spec), *more]
        return Shown(tables.source_scan(store, table), renames.for_model(store, table, wanted, given))
    code = scorer.code if scorer.needs_code else None
    how = {"learned": _learned_steps(store, scorer), "code": code, "given": given, "more": more}
    how["unread"] = scorer.spec.get("unread", ())
    return rows(store, table, core.read_inputs(scorer.spec), scorer.spec["steps"], **how)


def rows(
    store: Store,
    table: str,
    inputs: dict[str, str],
    steps: list[dict],
    *,
    learned: Iterable[dict] = (),
    code: Path | None = None,
    given: dict[str, str] | None = None,
    more: Iterable[str] = (),
    unread: Iterable[str] = (),
    answered: bool = True,
) -> Shown:
    """The rows of a table for a model with these `inputs` that makes these `steps` itself. `learned` are all steps of the
    table it learned from: one that removes rows and is among them removes none here, because each new row needs an
    answer. `answered` is False for a table that is only matched to the rows that get an answer."""
    entry, meta = store.table_entry(table), tables.table_meta(store, table)
    wanted, own = dict.fromkeys([*inputs, *more]), entry["steps"]
    names, source = renames.for_model(store, table, wanted, given), tables.source_scan(store, table)
    plain = Shown(source, names)

    def of_model(column: str) -> str:
        return names.get(column, column)

    theirs = _parts(steps, inputs)
    repeated = {p.key for p in theirs}
    left = [*theirs, *_parts(list(learned), inputs)]
    kept_rows = {p.key for p in left if p.column is None}
    mine = _parts(own, meta["columns"], of_model)
    copied = _copied(store, table)
    before = [p for p in _parts(copied, (), of_model) if p.column is not None and p.key in repeated]
    # What the user said about how numbers and dates are written counts as well. A type that was only guessed does not:
    # for the same column the model knows better.
    schema = source.collect_schema()
    read = {
        c
        for c, t in entry["types"].items()
        if c in schema and _otherwise(t, inputs.get(of_model(c)), schema[c])
    }

    stay = [p for p in mine if not (p.column is None and p.key in kept_rows)]
    extra = [p for p in stay if p.column is None or p.key not in repeated]
    matter = [p for p in extra if not p.column or p.column in wanted]
    if not (matter or read or before):
        return plain
    both = [p for p in stay if p.column is not None and p.key in repeated]
    whole = _without(own, mine, stay)
    said = _Seen(store, table, names, whole, [p.column for p in [*mine, *before]])
    ways = [whole] if before or not both else [_without(own, mine, extra), whole]
    for way in ways:
        try:
            lf, called = _made(store, table, way, names, read)
            if both or before:
                model = _Model(inputs, steps, theirs, list(unread), code)
                if not said.stays(lf.rename(called), model, both + before, way is whole):
                    continue
        except PipelineError:
            if way is whole and not before:
                raise
            continue
        if not (matter or read):  # a copy: its fixes are in its rows already
            return plain
        return Shown(lf, called, _notes(table, meta["rows"], lf, answered), digest([own, entry["types"]]))
    if before:
        source_name = meta["source"]["copied"]["table"]
        raise PipelineError(
            f"{table} is a copy of {source_name} and has fixes in its rows that the model makes itself: "
            f"{_words(copied, before)}. Made twice they give other values. Predict from {source_name} instead, or train "
            "a model on the copy.",
            "twice",
        )
    raise PipelineError(
        f"{table} has fixes that the model makes itself, and others that depend on them: {_words(own, both)}. Together "
        f"they would not give the values that {table} shows. Undo those of the model in {table}, or make the others in the "
        "table that the model learns from and train again.",
        "twice",
    )


def _learned_steps(store: Store, scorer: Scorer) -> list[dict]:
    """The steps of the table that a model learned from, also those that remove rows. A model keeps only what it needs."""
    from .training import get_run, get_split

    steps = scorer.spec["steps"]
    try:
        run = get_run(store, scorer.run)
        there = run["steps"] if run["task"] in core.PATTERN_TASKS else get_split(store, run["split"])["steps"]
    except (PipelineError, KeyError, TypeError):
        return steps  # it was made in another project
    known = {p.key for p in _parts(there, run["spec"]["inputs"])}
    return there if {p.key for p in _parts(steps, scorer.spec["inputs"])} <= known else steps


def _copied(store: Store, table: str, seen: frozenset[str] = frozenset()) -> list[dict]:
    """The fixes that are in the rows of a copy already, also those of the copy it was made from."""
    copied = tables.table_meta(store, table)["source"].get("copied")
    if not copied:
        return []
    first, seen = copied["table"], seen | {table}
    there = first not in seen and first in store.manifest()["tables"]
    return [*(_copied(store, first, seen) if there else []), *copied["steps"]]


def _otherwise(kind: str, learned: str | None, dtype: pl.DataType) -> bool:
    if dtype != pl.String or learned is None or kind == learned:
        return False
    return any(kind in family and learned in family for family in (core.NUMERIC_TYPES, core.DATE_TYPES))


def _parts(steps: list[dict], columns: Iterable[str], of_model=lambda name: name) -> list[_Part]:
    """The steps, taken apart by column. New names are none: they are followed instead."""
    in_file, out = core.names_before(steps, columns), []
    for at, step in enumerate(steps):

        def name(
            column: str, later: list[dict] = steps[at:] if step["op"] == "rename" else steps[at + 1 :]
        ) -> str:
            for one in later:
                if one["op"] == "rename":
                    column = one["names"].get(column, column)
            return of_model(in_file.get(column, column))

        if step["op"] == "rename":
            continue
        reads = core.step_columns(step)
        called = {
            c: name(c) for c in {*(reads or ()), *core.changes(step), *filter(None, [step.get("name")])}
        }
        same = core.rename_step(step, called)
        if "formula" in same:
            same["formula"] = ast.dump(core._parse_formula(same["formula"]))
        rest = {k: v for k, v in same.items() if k not in ("column", "columns")}
        read = {called[c] for c in reads or ()}
        if step["op"] in core.ROW_REMOVING:
            out.append(_Part(at, None, read, digest([rest, sorted(same.get("columns") or [])])))
        elif step["op"] == "python":
            out.append(_Part(at, "", read, digest(rest)))
        elif step["op"] == "derive":
            out.append(_Part(at, called[step["name"]], read, digest(rest)))
        else:
            for column in sorted(core.changes(step)):
                others = read - {called[c] for c in core.changes(step)}
                out.append(
                    _Part(at, called[column], others | {called[column]}, digest([rest, called[column]]))
                )
    return out


def _without(steps: list[dict], parts: list[_Part], keep: list[_Part]) -> list[dict]:
    """The steps with only the parts to `keep`. New names stay."""
    kept, out = {id(p) for p in keep}, []
    for at, step in enumerate(steps):
        here = [p for p in parts if p.at == at]
        left = [p for p in here if id(p) in kept]
        if len(left) == len(here):
            out.append(step)
        elif left:  # some columns of a step that changes values; `_parts` has them in this order
            columns = [c for c, p in zip(sorted(core.changes(step)), here, strict=True) if id(p) in kept]
            out.append({**step, "columns": columns})
    return out


def _made(
    store: Store, table: str, steps: list[dict], names: dict[str, str], read: set[str]
) -> tuple[pl.LazyFrame, dict[str, str]]:
    """The imported rows with the columns that these steps change, all under the names of the file, and what the model
    calls them. The other columns stay as they were written."""
    source = tables.source_scan(store, table)
    schema = source.collect_schema()
    view = store_files.scan(tables._view(store, table, steps))
    now = core.names_after(steps, [c for c in schema if c != ROW])
    there = [c for c in view.collect_schema() if c != ROW]
    made = [c for c in there if c not in now.values()]
    changed = {c for c, n in now.items() if n in there and c in read}
    for step, place in ((s, i) for i, s in enumerate(steps)):
        back = core.names_before(steps[:place], now)
        if step["op"] == "python":
            changed = {c for c, n in now.items() if n in there}
            break
        written = {step["name"]} if step["op"] == "derive" else core.changes(step)
        changed |= {back[c] for c in written if c in back}
    # A formula can use a name that a column of the file had before it got another one. Then the formula has it.
    called = {c: now[c] if c in made else c for c in now}
    names = (
        {called[c]: n for c, n in names.items() if called.get(c, c) != n}
        if any(called[c] != c for c in now)
        else dict(names)
    )
    fresh = view.select(
        pl.col(ROW).cast(schema[ROW]), *made, *(pl.col(now[c]).alias(called[c]) for c in now if c in changed)
    )
    plain = source.select(ROW, *(pl.col(c).alias(called[c]) for c in now if c not in changed))
    return plain.join(fresh, on=ROW, how="inner", maintain_order="left"), names


@dataclass
class _Model:
    inputs: dict[str, str]
    steps: list[dict]
    parts: list[_Part]
    unread: list[str]
    code: Path | None


class _Seen:
    """What a table shows in the columns that its own fixes write, to see that a model reads the same."""

    def __init__(
        self, store: Store, table: str, names: dict, steps: list[dict], written: Iterable[str | None]
    ):
        self.how = store, table, steps, names, set()
        self.written = {c for c in written if c}

    def stays(self, lf: pl.LazyFrame, model: _Model, both: list[_Part], twice: bool) -> bool:
        """Whether the model reads what the table shows. `twice`: it makes fixes again that are in `lf` already."""
        inputs, shared, open_ = model.inputs, {p.key for p in both}, set()
        for part in model.parts:  # what the model makes of a column beyond the fixes of the table may differ
            if part.column == "":
                return not twice
            if part.key not in shared or part.reads & open_:
                open_.add(part.column)
        if twice and {p.column for p in both} & open_:
            return False
        shown, called = _made(*self.how)
        shown = shown.rename(called)
        there, schema = lf.collect_schema(), shown.collect_schema()
        if any(c not in there for c in inputs):
            return True  # the refusal that follows names the missing columns
        types = {**inputs, **dict.fromkeys(model.unread, "text")}
        raw = core.cast_table(
            core.with_unread(lf, {"inputs": types, "unread": model.unread}), types
        ).collect()
        read = core.apply_steps(raw, model.steps, scoring=True, code=model.code)[0]
        after = core.names_after(model.steps, inputs)
        pairs = {
            c: after.get(c, c)
            for c in self.written - open_
            if c in schema and after.get(c, c) in read.columns
        }
        kinds = {c: inputs[c] for c in pairs if c in inputs}
        there = shown.select(
            ROW, *(core.cast_expr(c, kinds[c], schema[c]) if c in kinds else c for c in pairs)
        )
        there = there.collect()
        if not there[ROW].equals(read[ROW]):
            return False
        return all(_alike(there[a], read[b]) for a, b in pairs.items())


def _alike(one: pl.Series, two: pl.Series) -> bool:
    if one.dtype.is_numeric() and two.dtype.is_numeric():
        one, two = (s.cast(pl.Float64).fill_nan(None).rename("") for s in (one, two))
        near = (one - two).abs() <= 1e-9 * one.abs() + 1e-12
        return bool((near | (one.is_null() & two.is_null())).fill_null(False).all())
    one, two = (s.cast(pl.String).rename("") for s in (one, two))
    return one.equals(two)


def _notes(table: str, count: int, lf: pl.LazyFrame, answered: bool) -> list[str]:
    said = f"{table} was read with its own fixes, as the Data page shows it."
    if not answered:
        return [said]
    left = count - lf.select(pl.len()).collect().item()
    if left == count:
        raise PipelineError(
            f"The fixes of {table} leave out all of its rows, so none is left to predict.", "empty"
        )
    more = f" The {left:,} row(s) that they leave out have no answer." if left else ""
    return [said + more]


def _words(steps: list[dict], parts: list[_Part]) -> str:
    from .report import step_said

    said: dict[int, Any] = {p.at: step_said(steps[p.at]) for p in parts}
    return "; ".join(dict.fromkeys(said.values()))
