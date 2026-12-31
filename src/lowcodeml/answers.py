"""What a model says about the same rows when some of their input columns change."""

from __future__ import annotations

import numpy as np
import polars as pl

from . import portable as core
from . import portable_network

BLOCK_CELLS = 10_000_000  # cells of the model matrix that are answered at once


class Answers:
    """A fitted pipeline with some rows that are already prepared.

    Asking again with other values in a few columns only prepares those columns again. The answers are the ones
    `portable.predict_pipeline` gives for the changed rows; only for a neural network the last digits can differ,
    because here its many rows are multiplied in one go.
    """

    def __init__(self, fitted: dict, rows: pl.DataFrame):
        self.spec, self.model, self.rows = fitted["spec"], fitted["model"], rows
        members = fitted["model"].get("members")
        self.shares = [m["share"] for m in members] if members else None
        self.parts = [_Part(p, rows) for p in core.members_of(fitted) or [fitted]]
        self._usual = [self._said(p, p.x) for p in self.parts]
        self.usual = self._together(self._usual)
        self.fitted, self._mixes = fitted, bool(core.expected_of(fitted))
        if self._mixes and core._mixed_rows(fitted, rows) is not None:
            self.usual = core.predict_pipeline(fitted, rows)[0]

    def with_other(self, columns: list[pl.DataFrame]) -> list[np.ndarray]:
        """The answers for each of these tables, which hold new values for the same few columns."""
        if self._mixes:  # rows with a category that is answered as a mix of others go the whole way
            tables = [self.rows.with_columns(other.get_columns()) for other in columns]
            if any(core._mixed_rows(self.fitted, table) is not None for table in tables):
                return [core.predict_pipeline(self.fitted, table)[0] for table in tables]
        said = [self._changed(p, usual, columns) for p, usual in zip(self.parts, self._usual, strict=True)]
        return [self._together(list(values)) for values in zip(*said, strict=True)]

    def _changed(self, part: _Part, usual: np.ndarray, columns: list[pl.DataFrame]) -> list[np.ndarray]:
        places, entries, others, mixed = part.touched(set(columns[0].columns))
        if not places and not mixed:
            return [usual] * len(columns)
        height, out = len(part.x), []
        at_once = max(1, BLOCK_CELLS // max(part.x.size, 1))
        for i in range(0, len(columns), at_once):
            some = columns[i : i + at_once]
            block = np.concatenate([part.x] * len(some))
            for k, table in enumerate(some):
                table = table.with_columns(self.rows[c] for c in others)
                here = slice(k * height, (k + 1) * height)
                block[here, places] = core.apply_prep(table, entries)[0]
                for place, entry in mixed:
                    block[here, place] = part.component(entry, table)
            out += np.split(self._said(part, block), len(some))
        return out

    def _said(self, part: _Part, x: np.ndarray) -> np.ndarray:
        model = part.model
        if model["kind"] == "network":
            values = _network(model, x)
        elif model["kind"] == "graph":
            values = portable_network.predict(model, x, quick=True)
        else:
            values = core.predict_model(model, x)
        return core.as_answer(model, values, self.spec)

    def _together(self, values: list[np.ndarray]) -> np.ndarray:
        if self.shares is None:
            return core.decode(values[0], self.spec, self.model)
        total = 0.0
        for share, said in zip(self.shares, values, strict=True):
            total = total + share * said
        return core.decode(total, self.spec, self.model)


class _Part:
    """One model, its prepared rows, and which columns of the matrix come from which input."""

    def __init__(self, fitted: dict, rows: pl.DataFrame):
        self.model, self.prep, self.rows = fitted["model"], fitted["prep"], rows
        self.standard: dict[tuple, np.ndarray] = {}  # numbers in the form in which components add them up
        self.x = core.apply_prep(rows, self.prep)[0]
        self.places = core.matrix_columns(self.prep)
        self.used = np.ones(self.x.shape[1], dtype=bool)
        if self.model["kind"] == "random_forest" or self.model.get("of", self.model["kind"]) == "lightgbm":
            splits = [b.feature_importance("split") for b in core.load_boosters(self.model, self.x.shape[1])]
            self.used = np.sum(splits, axis=0) > 0
        elif self.model["kind"] == "steps":  # the last column of its trees is the step
            [trees] = core.load_boosters(self.model["inside"], self.x.shape[1] + 1)
            self.used = trees.feature_importance("split")[:-1] > 0

    def touched(self, columns: set[str]) -> tuple[list[int], list[dict], list[str], list[tuple[int, dict]]]:
        """Matrix columns that depend on these inputs, the entries of the preparation that make them, and the
        other inputs those need. Components stand apart, with their places. Nothing when the model never looks at
        them."""
        numbers = {s["name"]: s for s in self.prep if s["kind"] == "number"}
        reads = [_reads(s, numbers) for s in self.prep]
        hit = [
            s["kind"] not in ("empty", "dropped") and bool(r & columns)
            for s, r in zip(self.prep, reads, strict=True)
        ]
        places = [j for h, at in zip(hit, self.places, strict=True) if h for j in at]
        if not self.used[places].any():
            return [], [], [], []
        apart = [
            (at[0], s)
            for h, at, s in zip(hit, self.places, self.prep, strict=True)
            if h and s["kind"] == "component" and not any(numbers[c].get("estimate") for c in s["of"])
        ]
        away = {place for place, _ in apart}
        hit = [h and not (at and at[0] in away) for h, at in zip(hit, self.places, strict=True)]
        places = [j for j in places if j not in away]
        mixed = [_inputs(s) for h, s in zip(hit, self.prep, strict=True) if h and "of" in s]
        mixes = set().union(*mixed)
        entries = [
            s if h else {**s, "hidden": True, "flag": False}  # read for a mixture, without a place of its own
            for h, s in zip(hit, self.prep, strict=True)
            if h or (s["kind"] == "number" and s["name"] in mixes)
        ]
        needed = set().union(*(_reads(s, numbers) for s in entries)) - columns
        return places, entries, sorted(needed), apart

    def component(self, entry: dict, table: pl.DataFrame) -> np.ndarray:
        """A component when only the columns of `table` have other values. Those that stay are worked out once, or a
        table with many columns would be prepared again for each of them."""
        total, items = (
            np.zeros(table.height),
            {s["name"]: s for s in self.prep if s["kind"] == "number"},
        )
        for i, (name, weight) in enumerate(zip(entry["of"], entry["weights"], strict=True)):
            key = name, entry["centers"][i], entry["spreads"][i]
            if name in table.columns or key not in self.standard:
                rows = table if name in table.columns else self.rows
                values = (core._numbers(rows[name], items[name]) - key[1]) / key[2]
                values = np.nan_to_num(values)
                if name not in table.columns:
                    self.standard[key] = values
            else:
                values = self.standard[key]
            total += values * weight
        return total


def columns_read(fitted: dict) -> set[str]:
    """Every column that a fitted model looks at, by its preparation."""
    found: set[str] = set()
    size = (fitted.get("around") or {}).get("size")  # it learned how hard a row is from the same columns
    for part in [*(core.members_of(fitted) or [fitted]), *([size] if size else [])]:
        entries = [s for s in part.get("prep") or [] if s["kind"] not in ("dropped", "empty")]
        numbers = {s["name"]: s for s in entries if s["kind"] == "number"}
        found |= set().union(*(_reads(s, numbers) for s in entries))
    return found


def _inputs(entry: dict) -> set[str]:
    return set(entry["of"]) if "of" in entry else {entry["name"]}


def _reads(entry: dict, numbers: dict[str, dict]) -> set[str]:
    """Every column an entry looks at, also those that a blank in it is estimated from."""
    own = _inputs(entry)
    found = [numbers.get(name) for name in own] if "inner" not in entry else []
    found.append(entry.get("whole"))  # a date keeps there how its blanks are estimated
    return own.union(*({e["name"] for e in s["estimate"]["from"]} for s in found if s and s.get("estimate")))


def _network(model: dict, x: np.ndarray) -> np.ndarray:
    from threadpoolctl import threadpool_limits

    with threadpool_limits(1):  # their number would change the last digits
        for i, layer in enumerate(model["layers"]):
            x = x @ np.array(layer["weights"], np.float64) + np.array(layer["start"], np.float64)
            if i < len(model["layers"]) - 1:
                x = np.maximum(x, 0.0)
    out = core._linked(x, model["link"])
    return out if model["link"] == "softmax" else out[:, 0]
