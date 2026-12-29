"""A table of the project as a model gets it: with the fixes that the table has itself.

A model repeats the table steps it learned with on the rows as they were imported. A table can have other fixes, or more.
Those are made here first. What both have is made once, and where the order matters too much for that, nothing is
predicted."""

from __future__ import annotations

import ast
from collections import Counter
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
from .words import listed

if TYPE_CHECKING:
    from .project import Store
    from .scoring import Scorer

AS_SHOWN = "{} was read with its own fixes, as the Data page shows it."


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
    near: bool = False  # its values depend on the rows beside it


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
    # A model takes its columns by name, also one that the table leaves out.
    wanted, own = dict.fromkeys([*inputs, *more]), [s for s in entry["steps"] if s["op"] != "columns"]
    names, source = renames.for_model(store, table, wanted, given), tables.source_scan(store, table)
    plain = Shown(source, names)

    def of_model(column: str) -> str:
        return names.get(column, column)

    theirs = _parts(steps, inputs)
    # A model keeps only the steps that it needs. Where its fixes stand is said by all steps of the table it learned from.
    full = _parts(list(learned), inputs)
    needed = _within(theirs, full)
    if needed is None:
        full, needed = theirs, dict(enumerate(range(len(theirs))))
    repeated = {p.key for p in full if p.column is not None}
    kept_rows = {p.key for p in [*theirs, *_parts(list(learned), inputs)] if p.column is None}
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
    places = _places(stay, full)
    both = [p for p in stay if id(p) in places]
    extra = [p for p in stay if id(p) not in places]
    reached = {*wanted, *(p.column for p in theirs if p.column)}  # also what the model makes by a formula
    matter = [p for p in extra if not p.column or p.column in reached]
    lost = _lost(stay, places, theirs)
    loose = _loose(stay, places, reached) | lost
    if not (matter or read or before or loose):
        return plain
    whole = _without(own, mine, stay)
    if any(p.column == "" for p in extra):  # own code can write such a column as well
        shows = {of_model(c) for c in store_files.scan(tables._view(store, table, whole)).collect_schema()}
        named = {of_model(c) for c in [*schema, *(p.column for p in mine if p.column)]}
        lost |= {p.column for p in theirs if p.column and p.column not in p.reads} & (shows - named)
        loose |= lost
    last = {p.column: p for p in stay}
    ends = {full[i].column: i for i in needed}  # where the model writes a column last
    spare = {
        c for c, p in last.items() if places.get(id(p), -1) > ends.get(c, -1) and places[id(p)] not in needed
    }
    said = _Seen(store, table, names, whole, {p.column for p in [*mine, *before]} - spare)
    early = _early(_places([*before, *stay], full), [*before, *stay], full, needed)
    ways = [whole] if before or not both else [_without(own, mine, extra), whole]
    for way in ways:
        try:
            lf, called = _made(store, table, way, names, read)
            if both or before or lost:
                copied_too = {p.key for p in before}
                made = {needed[i] for i in places.values() if i in needed}
                made |= {i for i, p in enumerate(theirs) if p.key in copied_too}
                model = _Model(inputs, steps, theirs, made, list(unread), code)
                if way is whole and early:
                    continue
                again = {*(p.column for p in both + before), *lost} if way is whole else None
                if not said.stays(lf.rename(called), model, loose, again):
                    continue
        except PipelineError:
            if way is whole and not before:
                raise
            continue
        if not (
            matter or read or (both and way is whole)
        ):  # such as a copy: its fixes are in its rows already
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
    if not both:
        gone = [p for p in extra if p.column in lost or p.column == ""]
        raise PipelineError(
            f"{table} gives {listed(sorted(lost))} other values than the model, which works {'it' if len(lost) == 1 else 'them'} "
            f"out itself: {_words(own, gone)}. The model would not see these. Undo them in {table}, or make them in the table "
            "that the model learns from and train again.",
            "twice",
        )
    said = f"{table} has fixes that the model makes itself: {_words(own, both)}. "
    if others := [p for p in matter if p.column is None or p.key not in repeated]:
        said += (
            f"It also has others: {_words(own, others)}. The model would make its own after them, and that would not give "
            f"the values that {table} shows. Undo those of the model in {table}, or make the others in the table that the "
            "model learns from and train again."
        )
    else:
        said += (
            f"The model makes them in another order or number, and that would not give the values that {table} shows. Undo "
            f"them in {table}, because the model makes them itself."
        )
    raise PipelineError(said, "twice")


def _learned_steps(store: Store, scorer: Scorer) -> list[dict]:
    """The steps of the table that a model learned from, also those that remove rows. A model keeps only what it needs."""
    from .registry import trained_here
    from .training import get_run, get_split

    steps = scorer.spec["steps"]
    if scorer.version and not trained_here(store, scorer.folder, scorer.manifest):
        return steps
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


def _in_file(steps: list[dict], columns: Iterable[str]) -> list[str]:
    """These columns of a file and those that the steps give another name. A model says only which ones it reads."""
    out, made = list(columns), set()
    for at, step in enumerate(steps):
        if step["op"] == "derive":
            made.add(step["name"])
        elif step["op"] == "rename":
            now = set(core.names_after(steps[:at], out).values())
            out += [c for c in step["names"] if c not in now and c not in made]
            made |= {new for old, new in step["names"].items() if old in made}
    return out


def _parts(steps: list[dict], columns: Iterable[str], of_model=lambda name: name) -> list[_Part]:
    """The steps, taken apart by column. New names are none: they are followed instead."""
    in_file, out = core.names_before(steps, _in_file(steps, columns)), []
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
        for key in ("formula", "only_where"):
            if key in same:
                same[key] = ast.dump(core._parse_formula(same[key]))
        rest = {k: v for k, v in same.items() if k not in ("column", "columns", "in_file", "kind")}
        read = {called[c] for c in reads or ()}
        if step["op"] in core.ROW_REMOVING:
            out.append(_Part(at, None, read, digest([rest, sorted(same.get("columns") or [])])))
        elif step["op"] == "python":
            out.append(_Part(at, "", read, digest(rest)))
        elif step["op"] == "derive":
            out.append(_Part(at, called[step["name"]], read, digest(rest)))
        else:
            near = core.reads_neighbours(step)
            for column in sorted(core.changes(step)):
                others = read - {called[c] for c in core.changes(step)}
                out.append(
                    _Part(at, called[column], others | {called[column]}, digest([rest, called[column]]), near)
                )
    return out


def _places(own: list[_Part], model: list[_Part]) -> dict[int, int]:
    """Which fix of the model each fix of the table is, by `id`. When the table has the same one more often, the last
    ones are those of the model, because the model makes its fixes after all others."""
    left = Counter(p.key for p in own if p.column is not None)
    free: dict[str, list[int]] = {}
    for i, part in enumerate(model):
        if left[part.key] > 0:
            left[part.key] -= 1
            free.setdefault(part.key, []).append(i)
    return {id(p): free[p.key].pop() for p in reversed(own) if p.column is not None and free.get(p.key)}


def _within(kept: list[_Part], full: list[_Part]) -> dict[int, int] | None:
    """Where each fix that a model kept stands among all fixes of the table it learned from: {there: here}. None when
    they are not among them in this order."""
    out: dict[int, int] = {}
    at = len(full)
    for i in reversed(range(len(kept))):  # of two that are the same, the last one counts
        at = next((n for n in reversed(range(at)) if full[n].key == kept[i].key), -1)
        if at < 0:
            return None
        out[at] = i
    return out


def _early(places: dict[int, int], own: list[_Part], full: list[_Part], needed: dict[int, int]) -> bool:
    """Whether a column has a fix already that the model learned with only after it had read the column for another one,
    which the table does not have."""
    there = set(places.values())
    return any(
        part.column in full[i].reads
        for part in own
        if id(part) in places
        for i in needed
        if i < places[id(part)] and i not in there
    )


def _lost(own: list[_Part], places: dict[int, int], model: list[_Part]) -> set[str]:
    """The columns that the model works out by a formula, whatever stood there before, and to which the table then gives
    values of its own."""
    first = {p.column: p for p in reversed(model) if p.column}
    out: set[str] = set()
    for part in own:
        if not part.column or part.column not in first or part.column in first[part.column].reads:
            continue
        if id(part) not in places:
            out.add(part.column)
        elif part.column not in part.reads:  # the formula of the model comes later in the table as well
            out.discard(part.column)
    return out


def _loose(own: list[_Part], places: dict[int, int], wanted: Iterable[str]) -> set[str | None]:
    """The columns that can get other values than the table shows, because the model makes its fixes in its own order and
    after all others. None stands for the choice of rows, "" for anything that own code writes."""
    needed, there = set(wanted), []
    for part in reversed(own):  # a column that the model never sees cannot go wrong
        if id(part) in places or not part.column or part.column in needed:
            needed |= part.reads
            there.insert(0, part)
    out: set[str | None] = set()
    for i, late in enumerate(there):
        if late.reads & out:
            out.add(late.column)
        for early in there[:i]:
            if id(early) not in places or places[id(early)] < places.get(id(late), -1):
                continue  # these two stay in their order
            if "" in (early.column, late.column):
                out.add("")
            if late.column == early.column or early.column in late.reads or (early.near and not late.column):
                out.add(late.column)
            if late.column in early.reads or (early.near and late.column is None):
                out.add(early.column)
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
    made: set[int]  # those of its parts that the table has as well
    unread: list[str]
    code: Path | None


class _Seen:
    """What a table shows in the columns that its own fixes write, to see that a model reads the same."""

    def __init__(
        self, store: Store, table: str, names: dict, steps: list[dict], written: Iterable[str | None]
    ):
        self.how = store, table, steps, names, set()
        self.written = {c for c in written if c}

    def stays(self, lf: pl.LazyFrame, model: _Model, loose: set, again: set | None) -> bool:
        """Whether the model reads what the table shows. `loose` are the columns that depend on the order. `again` are
        those with fixes that are in `lf` already and that the model makes a second time."""
        inputs, open_ = model.inputs, set()
        unsure = loose if again is None else again
        for i, part in enumerate(
            model.parts
        ):  # beyond the fixes of the table a column may differ from what it shows
            if part.column == "":
                return not unsure
            if i not in model.made or part.reads & open_:
                open_.add(part.column)
        if unsure & {*open_, ""}:
            return False
        often = Counter(p.column for p in model.parts)
        if any(often[c] > 1 for p in model.parts if p.column in open_ for c in p.reads & unsure):
            return False  # a fix between two others reads what the table does not show
        shown, called = _made(*self.how)
        shown = shown.rename(called)
        there, schema = lf.collect_schema(), shown.collect_schema()
        if any(c not in there for c in inputs):
            return True  # the refusal that follows names the missing columns
        types = {**inputs, **dict.fromkeys(model.unread, "text")}
        named = {c: k for c, k in core.names_of_rows(model.steps).items() if c in lf.collect_schema()}
        raw = core.cast_table(
            core.with_unread(lf, {"inputs": types, "unread": model.unread}), {**named, **types}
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


def said_of(store: Store, table: str) -> dict[str, str]:
    """`read`, a sentence for results that have no notes, when a table came with fixes of its own."""
    if table not in store.manifest()["tables"]:
        return {}
    entry = store.table_entry(table)
    return {"read": AS_SHOWN.format(table)} if entry["steps"] or entry["types"] else {}


def _notes(table: str, count: int, lf: pl.LazyFrame, answered: bool) -> list[str]:
    said = AS_SHOWN.format(table)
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
