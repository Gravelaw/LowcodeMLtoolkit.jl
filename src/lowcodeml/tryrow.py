"""Try a row by hand: start from a typical row or one that the model learned from, change values, and see what the
model says then and why.

Nothing is kept. Typed values may describe a person, so they are in no file, no log and no record of use. Only a
result that somebody adds to the report keeps them.
"""

from __future__ import annotations

import functools
import math
from collections import Counter
from collections.abc import Iterable
from pathlib import Path
from typing import Any

import polars as pl

from . import check, each_row, insight, not_in_data, patterns
from . import data as tables
from . import portable as core
from .portable import ROW, PipelineError
from .project import Store
from .scoring import Scorer, blank_notes, reach_notes
from .training import get_split, learned, raw_inputs
from .words import num, pct

CAREFUL = "This shows what the model says, not what would happen if you changed it."
CHOICES = 200  # labels in a list; a column with more is typed
TYPICAL = "a typical row"


def _open(store: Store, reference: str | int) -> tuple[dict, Scorer]:
    run, scorer = insight._named(store, reference)
    insight._refuse_forecast(run)
    if core.says_the_same(scorer.fitted):
        raise PipelineError("This model gives every row the same answer, so there is nothing to try.")
    if scorer.learned is None:  # a run that is not registered, or a version from before this was kept
        scorer.learned = _ranges(store.path, run["id"])
    return run, scorer


@functools.lru_cache(maxsize=32)
def _ranges(folder: Path, run_id: str) -> dict | None:
    store = Store(folder)
    run, scorer = insight._named(store, run_id)
    return learned(store, run, scorer)


def _learned(store: Store, run: dict, inputs: dict[str, str], steps: Iterable[dict] = ()) -> pl.LazyFrame:
    """The input columns as they were imported, for the rows that the run learned from. Never the test rows. With
    `steps` also the columns that name a row whose value was corrected."""
    if run["task"] in core.PATTERN_TASKS:
        return raw_inputs(store, run, inputs, patterns.learned_rows(store, run)[ROW], steps).lazy()
    split = get_split(store, run["split"])
    return raw_inputs(store, split, inputs, insight._dev(store, run).select(ROW).collect()[ROW], steps).lazy()


@functools.lru_cache(maxsize=8)
def _about(folder: Path, run_id: str) -> tuple[pl.DataFrame, dict[str, dict]]:
    """The typical row, and what the values of each input were. Runs and their rows never change, so this is worked
    out once."""
    store = Store(folder)
    run, scorer = insight._named(store, run_id)
    inputs = core.read_inputs(scorer.spec)
    rows = _learned(store, run, inputs).collect()
    typical, about = {ROW: pl.Series([0], dtype=pl.Int64)}, {}
    for name in inputs:
        there = rows[name].drop_nulls()
        entry: dict = {"kind": _kind(there.dtype), "had_blanks": there.len() < rows.height}
        usual = None
        if there.len() and entry["kind"] in ("label", "yes or no"):
            # The first of equally common ones by name, so that the row is the same every time.
            counts = there.value_counts(name="__rows").sort(["__rows", name], descending=[True, False])
            usual = counts[name][0]
            entry["labels"] = counts[name].to_list() if counts.height <= CHOICES else None
        elif there.len():
            usual = there.sort()[(there.len() - 1) // 2]
            entry["low"], entry["high"] = there.min(), there.max()
            if isinstance(usual, float):  # nobody has to read fifteen digits
                usual = min(max(float(f"{usual:.6g}"), entry["low"]), entry["high"])
        if name == scorer.spec.get("id"):
            usual = None  # nobody's
        typical[name] = pl.Series([usual], dtype=rows.schema[name])
        about[name] = entry
    return pl.DataFrame(typical), about


def _kind(dtype: pl.DataType) -> str:
    if dtype.is_numeric():
        return "whole number" if dtype.is_integer() else "number"
    if dtype.is_temporal():
        return "date" if dtype == pl.Date else "time"
    return "yes or no" if dtype == pl.Boolean else "label"


def _start(store: Store, run: dict, scorer: Scorer, id: str | int | None, row: int | None):
    typical, about = _about(store.path, run["id"])
    if id is None and row is None:
        return TYPICAL, typical, about
    if id is not None and row is not None:
        raise PipelineError("Give either the id of the row or its number.", "usage")
    if id is not None and not scorer.spec["id"]:
        raise PipelineError("This run has no id column. Give the row number instead.", "usage")
    name = f"row {row}" if id is None else f"{scorer.spec['id']} {str(id).strip()}"
    return name, _own_row(store.path, run["id"], id, row), about


@functools.lru_cache(maxsize=32)
def _own_row(folder: Path, run_id: str, id: str | int | None, row: int | None) -> pl.DataFrame:
    """One of the rows that the run learned from, as it was imported. Kept in memory while somebody types."""
    store = Store(folder)
    run, scorer = insight._named(store, run_id)
    key = scorer.spec["id"]
    where = pl.col(ROW) == row - 1 if id is None else pl.col(key).cast(pl.String) == str(id).strip()
    rows, place = (
        _learned(store, run, core.read_inputs(scorer.spec), scorer.spec["steps"]),
        f" among the rows run {run['id']} learned from. Locked test rows and rows without a target cannot be the start",
    )
    if id is not None and key not in core.read_inputs(scorer.spec):  # the id is made by a table step
        numbers = scorer.frame(rows).filter(where).select(ROW)
        found = rows.join(numbers.lazy(), on=ROW, how="semi").head(2).collect()
    else:
        found = rows.filter(where).head(2).collect()
    return insight._single(found, id, row, place)


def row_form(store: Store, model: str | int, id: str | int | None = None, row: int | None = None) -> dict:
    """The inputs of a run or a registered model with the values to start from: a typical row, or one of the rows
    that it learned from by its id or number. The columns that matter most come first."""
    run, scorer = _open(store, model)
    start, frame, about = _start(store, run, scorer, id, row)
    types = core.read_inputs(scorer.spec)
    values = tables.json_rows(core.as_clocks(frame.drop(ROW), types))[0]
    relied = [p["feature"] for p in (run.get("explanation") or {}).get("permutation") or []]
    names = sorted(about, key=lambda n: relied.index(n) if n in relied else len(relied))
    inputs = []
    for name in (n for n in names if n != scorer.spec.get("id") or n in scorer.spec["features"]):
        entry = about[name]
        ends = pl.DataFrame({k: [entry[k]] for k in ("low", "high") if k in entry})
        clock = types.get(name) in core.CLOCK_TYPES
        ends = tables.json_rows(
            core.as_clocks(ends, dict.fromkeys(ends.columns, types[name])) if clock else ends
        )
        labels = entry.get("labels", [])  # None: too many for a list
        inputs.append(
            {
                "name": name,
                "kind": "time" if clock else entry["kind"],
                "value": values[name],
                "had_blanks": entry["had_blanks"],
                **(ends[0] if ends else {}),
                **({} if labels is None else {"labels": sorted(labels, key=str)}),
            }
        )
    many = core.is_multiclass(scorer.spec)
    return {
        "run": run["id"],
        "start": start,
        "id": scorer.spec.get("id"),
        "inputs": inputs,
        "classes": scorer.spec["classes"] if many else [],
    }


def _changed(frame: pl.DataFrame, values: dict, inputs: dict[str, str], scorer: Scorer) -> pl.DataFrame:
    """The row with other values, read the way a file with this row would be. An empty value is a blank."""
    if unknown := [c for c in values if c not in inputs]:
        close = check.similar_names(unknown[0], list(inputs))
        more = f" Do you mean {close[0]}?" if close else f" It has: {', '.join(inputs)}."
        raise PipelineError(f"This model has no input '{unknown[0]}'.{more}", "usage")
    for name, value in values.items():
        if value is None or (isinstance(value, str) and not value.strip()):
            typed = pl.Series(name, [None], dtype=frame.schema[name])
        elif (
            frame.schema[name].is_numeric() and isinstance(value, int | float) and not isinstance(value, bool)
        ):
            typed = pl.Series(name, [value], dtype=pl.Float64)
        else:
            blank = dict.fromkeys(inputs) | {name: value}
            typed = scorer.read_records([blank])[0][name]
        alone = frame.select(ROW).with_columns(typed)
        read = core.cast_table(alone.lazy(), {name: inputs[name]}).collect()[name]
        if value is not None and str(value).strip() and read.null_count():
            wanted = core.TYPES[inputs[name]]
            raise PipelineError(
                f"What was typed for {name} cannot be read. It holds {wanted}.", "type_mismatch"
            )
        frame = frame.with_columns(read.cast(frame.schema[name]))
    return frame


def _answer(scorer: Scorer, frame: pl.DataFrame) -> tuple[dict, list[str]]:
    """What a file of predictions would say for this row, and what the model does not know about it."""
    spec, unseen = scorer.spec, Counter()
    result, _ = scorer.table(frame, "both", unseen)
    blanks = {c.removesuffix(", blank"): n for c, n in unseen.items() if c.endswith(", blank")}
    labels = [c for c in unseen if c in frame.columns and c not in blanks]
    notes = [
        f"{c}: this label was never seen in training, so the model treats it as unknown." for c in labels
    ]
    row = tables.json_rows(result.drop(scorer.spec["id"] or [], strict=False))[0]
    endless, far = core.answers_out_of_reach(scorer.fitted, result)
    learned = scorer.learned or {}
    notes += each_row.far_words(frame, learned, each_row.far_rows(frame, learned))
    notes += blank_notes(blanks, 1) + reach_notes(spec["target"], endless, far, scorer.fitted.get("largest"))
    return row, not_in_data.notes(scorer.fitted, frame, scorer.codes)[0] + notes


def _number(scorer: Scorer, answer: dict, outcome: str | None) -> float | None:
    """The one number of an answer that a change is followed by."""
    spec, values = scorer.spec, list(answer.values())
    if core.is_multiclass(spec):
        return values[1 + spec["classes"].index(outcome)]
    if spec["task"] == "classification":
        return values[1]
    return (
        None
        if spec["task"] == "clustering"
        else next((v for v in values if isinstance(v, int | float)), None)
    )


def in_ten(share: float) -> str:
    """Such as: 8 in 10."""
    tenths = share * 10
    return f"{tenths:.0f} in 10" if abs(tenths - round(tenths)) < 1e-9 else f"{share * 100:.0f} in 100"


def _in_words(
    run: dict, was: float | None, now: float | None, before: dict, after: dict, outcome: str | None
):
    """Such as: Chance of "yes": was 63%, now 41%."""
    task, target = run["task"], run["spec"].get("target")
    first, last = next(iter(before.values())), next(iter(after.values()))
    if task == "clustering":
        return f"Group {last}, as before." if first == last else f"Was group {first}, now group {last}."
    say = {"classification": pct, "survival": lambda v: f"{num(v, 3)} times the usual risk"}.get(task, num)
    what = {
        "classification": f'Chance of "{outcome}"',
        "survival": "Risk",
        "anomaly": "How unusual",
    }.get(task, f"Predicted {target}")
    around = run.get("range")
    if around and task != "classification" and now is not None and len(after) == 3:
        ends = list(after.values())[1:]
        said = f"{num(now)}, between {num(ends[0])} and {num(ends[1])} ({in_ten(around['share'])})"
        return f"{what}: {said}." if was is None or was == now else f"{what}: was {num(was)}, now {said}."
    if now is None or was is None:
        return f"{what}: " + ("no number, it is too large to write." if now is None else f"{say(now)}.")
    if was == now:
        said = f"{what}: {say(now)}."
    elif say(was) == say(now):
        said = f"{what}: {say(now)}, about the same as before."
    else:
        said = f"{what}: was {say(was)}, now {say(now)}."
    if task == "classification" and first != last:
        said += f" The answer changes from {first} to {last}."
    if task == "classification" and around and (likely := after.get(f"{target}_likely")):
        said += f" Likely classes ({in_ten(around['share'])}): {likely}."
    if task == "anomaly":
        limit = run["spec"]["threshold"]
        said += (
            f" Rows are flagged from {num(limit)}."
            if (was >= limit) == (now >= limit)
            else (
                f" That is {'above' if now >= limit else 'below'} the limit of {num(limit)}, so it is "
                f"{'now' if now >= limit else 'no longer'} flagged."
            )
        )
    return said


def try_row(
    store: Store,
    model: str | int,
    values: dict[str, Any] | None = None,
    *,
    id: str | int | None = None,
    row: int | None = None,
    outcome: str | None = None,
) -> dict:
    """What a run or a registered model says about a row with these `values`, beside its answer before the change.

    The other values come from a typical row, or from the row with this `id` or number among those it learned from.
    With three or more classes, `outcome` is the class to follow; the default is the one it predicts at first.
    """
    run, scorer = _open(store, model)
    spec = scorer.spec
    start, frame, _ = _start(store, run, scorer, id, row)
    after = _changed(frame, values or {}, core.read_inputs(spec), scorer)
    changed = [c for c in values or {} if not after[c].equals(frame[c], null_equal=True)]
    old, new = (scorer.frame(f.lazy()) for f in (frame, after))
    was, _ = _answer(scorer, old)
    now, notes = _answer(scorer, new)
    if core.is_multiclass(spec):
        outcome = outcome if outcome is not None else str(next(iter(was.values())))
        insight._class_at(scorer.fitted, outcome)  # says so when there is no such class
    elif outcome is not None:
        raise PipelineError("Naming a class only makes sense with three or more classes.", "usage")
    numbers = [_number(scorer, a, outcome) for a in (was, now)]
    name = outcome if core.is_multiclass(spec) else insight._names(spec)[1] if spec.get("classes") else None
    if any(core.reads_neighbours(s) for s in spec["steps"]):
        notes.append(
            "Some blanks are filled from other rows of the table. A row that is tried by hand stands alone."
        )
    endable = numbers[1] is not None or run["task"] == "clustering"
    reasons, scale = _reasons(store, run, scorer, new, outcome) if endable else (None, None)
    if reasons is None:
        notes.append("No reasons: the answer is outside of all learned values.")
    inputs = core.read_inputs(spec)
    row_now = tables.json_rows(core.as_clocks(after.select([*inputs]), inputs))[0]
    return {
        "run": run["id"],
        "label": run["label"],
        "table": run["table"],
        "start": start,
        "values": row_now,
        "changed": changed,
        "outcome": name,
        "was": {"answer": was, "number": numbers[0]},
        "now": {"answer": now, "number": numbers[1]},
        "said": _in_words(run, *numbers, was, now, name),
        "careful": CAREFUL,
        "reasons": reasons or [],
        "scale": scale,
        "notes": notes,
    }


def _reasons(store: Store, run: dict, scorer: Scorer, frame: pl.DataFrame, outcome: str | None):
    """How much each column pushes this answer, or None when no number can say it. Groups have none."""
    if run["task"] == "clustering":
        return [], None
    if run["task"] == "anomaly":
        why = patterns.explain_unusual(scorer.fitted, frame, insight._usual(scorer))[0]["reasons"]
        return [
            {"feature": r["column"], "value": r["value"], "contribution": r["contribution"]} for r in why
        ], "score"
    why = insight._explain(scorer, frame, insight._center(store, run, scorer))
    story = insight._story(scorer, frame, why, 0, outcome)
    found = story["contributions"]
    return (found if all(math.isfinite(c["contribution"]) for c in found) else None), story["scale"]


def finding(store: Store, run: str | int, **asked: Any) -> dict:
    """A tried row for the report. This is the one place where typed values are kept, because somebody asked for it."""
    tried = try_row(store, run, **asked)
    pushed = {r["feature"]: r["contribution"] for r in tried["reasons"]}
    changed = set(tried["changed"])
    rows = [
        {
            "column": c,
            "value": "blank" if v is None else v,
            "changed": "changed" if c in changed else "",
            "push": pushed.get(c),
        }
        for c, v in sorted(
            tried["values"].items(), key=lambda p: (p[0] not in changed, -abs(pushed.get(p[0]) or 0))
        )
    ]
    return {
        "title": f"A row tried by hand, run {tried['run']}",
        "table": tried["table"],
        "run": tried["run"],
        "text": f"{tried['said']} {tried['careful']}",
        "scope": f"Starting from {tried['start']}",
        "method": tried["label"],
        "notes": tried["notes"],
        "columns": [
            {"key": "column", "label": "Column", "num": False},
            {"key": "value", "label": "Value", "num": False},
            {"key": "changed", "label": "", "num": False},
            {"key": "push", "label": "Push", "num": True},
        ],
        "rows": rows,
    }
