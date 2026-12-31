"""What is wrong with single rows that are to be scored: values that do not fit, and values far outside of what the
model learned from. So one bad row does not stop the others, and a strange one does not pass without a word."""

from __future__ import annotations

import math
from typing import NamedTuple

import numpy as np
import polars as pl

from . import portable as core
from .portable import ROW

Learned = dict[str, list[float]]  # the lowest and highest number of each column, rounded outward


class Each(NamedTuple):
    """Rows that were scored one by one: every row has either an answer or an error."""

    answers: list[dict]
    places: list[int]  # which of the rows that were sent have an answer, from 0
    errors: list[dict]  # for the others: `row` from 1, `column`, `message` and `code`
    notes: list[str]


def in_one(row: int, found: list[dict]) -> dict:
    """One error per row: the first column with a problem, and the others in its message. For programs, `others` has
    them once more, each with its own code."""
    first, *others = found
    more = "".join(f"; {o['column']}: {o['message']}" if o["column"] else f"; {o['message']}" for o in others)
    return {"row": row, **first, "message": first["message"] + more, **({"others": others} if others else {})}


def misfits(lf: pl.LazyFrame, types: dict[str, str]) -> dict[int, list[dict]]:
    """The values that do not fit their type, by the number of their row."""
    schema = lf.collect_schema()
    bad = {
        c: core._had_value(c, schema[c]) & core.cast_expr(c, k, schema[c]).is_null()
        for c, k in types.items()
        if k not in core.WORD_TYPES
    }
    if not bad:
        return {}
    marks = {f"{i}": e for i, e in enumerate(bad.values())}
    found = lf.select(ROW, **marks).filter(pl.any_horizontal(*marks)).collect(engine="streaming").sort(ROW)
    said = {
        c: {
            **{"column": c, "message": f"does not fit type {types[c]}"},
            **{"code": "wrong_type", "expected": core.TYPES[types[c]]},
        }
        for c in bad
    }
    return {row: [said[c] for c, m in zip(bad, marks, strict=True) if m] for row, *marks in found.iter_rows()}


# ---- far from what the model learned


def _outward(value: float, up: bool) -> float:
    """Rounded to two digits, away from the other values, so that no single value of a row is kept."""
    if value == 0 or not math.isfinite(value):
        return value
    step = 10.0 ** (math.floor(math.log10(abs(value))) - 1)
    rounded = (math.ceil if up else math.floor)(round(value / step, 9)) * step
    return float(f"{rounded:.2g}")


def learned_from(frame: pl.DataFrame, spec: dict) -> Learned:
    """Between which numbers each column lay in these rows, which have been through the table steps."""
    names = [
        c
        for c in spec["features"]
        if c in frame.columns and c != spec.get("id") and frame.schema[c].is_numeric()
    ]
    out: Learned = {}
    for name in names:
        values = core._as_float(frame[name].drop_nulls())
        if len(values := values[np.isfinite(values)]):
            out[name] = [_outward(float(values.min()), False), _outward(float(values.max()), True)]
    return out


def far_rows(frame: pl.DataFrame, learned: Learned) -> dict[str, np.ndarray]:
    """By column, which rows lie more than half of the learned width beyond the learned values."""
    out = {}
    for name, (low, high) in learned.items():
        if name not in frame.columns or not frame.schema[name].is_numeric():
            continue
        room = (high - low) / 2
        value = pl.col(name).cast(pl.Float64)
        far = frame.select(((value < low - room) | (value > high + room)) & value.is_not_nan()).to_series()
        if far.any():
            out[name] = far.fill_null(False).to_numpy()
    return out


def far_words(frame: pl.DataFrame, learned: Learned, far: dict[str, np.ndarray]) -> list[str]:
    notes = []
    for name, rows in far.items():
        values, (low, high) = core._as_float(frame[name].filter(pl.Series(rows))), learned[name]
        value = values[np.argmax(np.maximum(low - values, values - high))]  # the one that lies farthest out
        side = f"they reached {high:.6g}" if value > high else f"they started at {low:.6g}"
        count = f"{len(values):,} values are" if len(values) > 1 else "1 value is"
        such = "such as " if len(values) > 1 else ""
        notes.append(f"{name}: {count} far outside the training rows ({such}{value:.6g}, {side}).")
    return notes


def strange(fitted: dict, frame: pl.DataFrame, learned: Learned | None) -> dict[int, list[dict]]:
    """For whoever wants no guesses: per place in the frame, what the model has not learned."""
    out: dict[int, list[dict]] = {}
    away = core.expected_rows(fitted, frame)
    found = [
        (core.rows_with_new_labels(fitted, frame), {}, "new_label"),
        (
            {c: np.logical_or.reduce([*rows.values()]) for c, rows in away.items()},
            dict.fromkeys(away, core.EXPECTED_LABEL),
            "expected_label",
        ),
    ]
    if learned:
        words = {
            c: f"lies far outside the training rows ({a:.6g} to {b:.6g})" for c, (a, b) in learned.items()
        }
        found.append((far_rows(frame, learned), words, "far_outside"))
    for columns, words, code in found:
        for name, rows in columns.items():
            told = {"column": name, "message": words.get(name, core.NEW_LABEL), "code": code}
            for place in np.flatnonzero(rows):
                out.setdefault(int(place), []).append(told)
    return out
