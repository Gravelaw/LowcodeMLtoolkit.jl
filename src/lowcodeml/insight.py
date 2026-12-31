"""Why a finished model gives its answers: one row, many rows (SHAP), one column, and what matters most.

Everything is computed on request from the stored model, so older runs can be explained too. A model is
named by its run (`3`) or as a registered version (`churn@2`). Locked test rows are never read.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

import numpy as np
import polars as pl
import scipy

from . import as_shown, cluster, codes, counted, not_in_data, patterns, store_files
from . import data as tables
from . import portable as core
from .portable import ROW, PipelineError
from .project import Store, read_json
from .scoring import Scorer, blank_notes, left_notes
from .training import get_model_run, get_run, get_split, raw_inputs

BACKGROUND_ROWS = 20_000  # rows behind the average that linear models are compared with
MAX_LABELS = 15
MAX_SHAP_ROWS = 5000  # for a summary; `shap_values` has no limit
MAP_ROWS, MAP_COLUMNS = 120, 20  # what still fits in a picture
CENTER = "explain.json"  # beside a model: the average row, or some typical rows, that it is compared with
# Rows that stand in for "column unknown" where SHAP values are estimated: the closest of several draws among these.
TYPICAL_ROWS, TYPICAL_DRAWS, TYPICAL_AMONG = 50, 200, 2000
OLDER_ROWS = 24  # any rows, for a run that was made before they were kept beside it
MAX_ESTIMATED = 5000  # rows whose SHAP values can be estimated in one go
QUICK_ROWS = 150  # estimated rows behind a chart
TREE_WORK = 20_000_000  # leaves times rows that exact SHAP values of trees may visit for a chart: seconds


# ---- one row


def explain_row(
    store: Store,
    run_id: str | int,
    *,
    id: str | int | None = None,
    row: int | None = None,
    table: str | None = None,
    outcome: str | None = None,
) -> dict:
    """Split one prediction into a starting point and a push up or down from each column.

    Name the row by its value in the id column, or by its number (1 is the first data row). Rows come from
    the table the run learned from, without the test rows, or from another `table` with the same columns.
    With three or more classes, `outcome` is the class to explain. The default is the predicted one.
    """
    run, scorer = _named(store, run_id)
    if run["task"] in core.PATTERN_TASKS:
        return _explain_pattern(store, run, scorer, id, row, table)
    run, scorer = _open(store, run_id)
    spec = scorer.spec
    if (id is None) == (row is None):
        raise PipelineError("Give either the id of the row or its number.", "usage")
    if id is not None and not spec["id"]:
        raise PipelineError("This run has no id column. Give the row number instead.", "usage")
    own = table in (None, run["table"])
    found = _find_own(store, run, id, row) if own else _find_other(store, scorer, table, id, row)

    why = _explain(scorer, found, _center(store, run, scorer))
    story = _story(scorer, found, why, 0, outcome)
    for part in story["contributions"]:
        if (names := run.get("codes", {}).get(part["feature"])) and part["value"] is not None:
            part["label"] = codes.name_of(names, part["value"])
    return {
        "run": run["id"],
        "table": table or run["table"],
        "row": int(found[ROW][0]) + 1,
        "id": _ids(found, spec)[0],
        **story,
        "actual": _actual(found, spec) if own else None,
        "held_out": _held_out(store, run, int(found[ROW][0]), story["outcome"]) if own else None,
        "notes": why.notes,
    }


def explain_records(
    scorer: Scorer, rows: list[dict], outcome: str | None = None, from_rows: bool = False
) -> tuple[list[dict], list[str]]:
    """Why a registered model gives these records their predictions. It needs no project, only the bundle."""
    pattern = scorer.spec["task"] in core.PATTERN_TASKS
    usual = _usual(scorer) if pattern else _check_explainable(scorer)
    if pattern and outcome is not None:
        raise PipelineError("There are no classes to choose from when looking for unusual rows.", "usage")
    frame, notes = scorer.read_records(rows)
    frame = scorer.frame(frame.lazy(), from_rows)
    core.refuse_new_labels(scorer.fitted, frame)
    notes += [] if from_rows else left_notes(scorer.left_blank(frame))
    if pattern:
        return patterns.explain_unusual(scorer.fitted, frame, usual), notes
    why = _explain(scorer, frame, _stored_center(scorer))
    ids = _ids(frame, scorer.spec)
    return [
        {"id": ids[i], **_story(scorer, frame, why, i, outcome)} for i in range(frame.height)
    ], notes + why.notes


def add_reasons(scorer: Scorer, frame: pl.DataFrame, table: pl.DataFrame, count: int) -> pl.DataFrame:
    """Predictions with the columns that pushed each of them most, such as `calls = 5 (+0.42)`.

    With three or more classes, the reasons are those for the predicted class. For unusual rows they are the
    columns that make the row stand out most, such as `calls = 90 (usual: 2)`.
    """
    if scorer.spec["task"] in core.PATTERN_TASKS:
        return table.with_columns(patterns.reason_columns(scorer.fitted, frame, _usual(scorer), count))
    _check_explainable(scorer)
    why = _explain(scorer, frame, _stored_center(scorer))
    at = np.zeros(frame.height, dtype=int)
    if core.is_multiclass(scorer.spec):
        chosen = core.chosen_class(why.predicted, scorer.spec["threshold"])
        seen = np.asarray(scorer.fitted["model"]["seen"])
        # A class that the model never saw has no reasons, so those of the most likely one are given.
        likely = why.predicted[:, seen].argmax(axis=1)
        at = np.where(np.isin(chosen, seen), np.searchsorted(seen, chosen).clip(max=len(seen) - 1), likely)
    pushes = why.pushes[np.arange(frame.height), at]
    names = scorer.spec["features"]
    words = [frame[c].cast(pl.String).fill_null("missing").to_list() for c in names]
    top = np.argsort(-np.abs(pushes), axis=1, kind="stable")[:, :count]
    sizes = np.take_along_axis(pushes, top, axis=1)
    found = {
        f"reason_{k + 1}": [
            f"{names[j]} = {words[j][i]} ({push:+.3g})" if push else None
            for i, (j, push) in enumerate(zip(top[:, k].tolist(), sizes[:, k].tolist(), strict=True))
        ]
        for k in range(top.shape[1])
    }
    return table.with_columns(pl.Series(name, texts, dtype=pl.String) for name, texts in found.items())


# ---- many rows


def explain_rows(
    store: Store,
    run_id: str | int,
    *,
    table: str | None = None,
    outcome: str | None = None,
    rows: int = 500,
) -> dict:
    """SHAP values of many rows at once: how far each column moves predictions, in which direction, and which
    rows get their prediction for the same reasons.

    The rows are a repeatable sample of the ones the run learned from, or of another `table`. With three or
    more classes, `outcome` names the class to explain.
    """
    if not 2 <= rows <= MAX_SHAP_ROWS:
        raise PipelineError(f"Use 2 to {MAX_SHAP_ROWS:,} rows. For more, use shap_values.")
    run, scorer = _open(store, run_id)
    spec = scorer.spec
    if core.is_multiclass(spec) and outcome is None:
        raise PipelineError(f"Choose the class to follow: {', '.join(spec['classes'])}.", "usage")
    at = _class_at(scorer.fitted, outcome)
    frame, total = _many(store, run, scorer, table, _affordable(scorer.fitted, rows))
    if frame.height < 2:
        raise PipelineError("At least two rows are needed.", "empty")
    why = _explain(scorer, frame, _center(store, run, scorer))
    pushes, start = why.pushes[:, at], float(why.start[at])
    size = np.average(np.abs(pushes), axis=0, weights=_weights(frame, spec))
    order = np.argsort(-size, kind="stable")
    shown = tables.json_rows(frame.select(spec["features"]))
    features = []
    for place, j in enumerate(order):
        name = spec["features"][j]
        kind, level = _levels(frame[name])
        entry = {"feature": name, "kind": kind, "average_push": float(size[j])}
        entry["direction"] = _direction(level, pushes[:, j])
        if place < MAP_COLUMNS:
            entry["values"] = [r[name] for r in shown]
            entry["pushes"] = pushes[:, j].tolist()
            entry["levels"] = None if level is None else [None if np.isnan(v) else float(v) for v in level]
        features.append(entry)
    return {
        "run": run["id"],
        "table": table or run["table"],
        "outcome": _outcome(spec, outcome),
        "scale": _scale(scorer.fitted),
        "start": start,
        "start_prediction": float(_answers(scorer.fitted, why.start)[at]),
        "rows": (frame[ROW] + 1).to_list(),
        "ids": _ids(frame, spec),
        "predictions": _chances(scorer.fitted, why, at).tolist(),
        "features": features,
        "map": _shap_map(spec, pushes, order[size[order] > 0][:MAP_COLUMNS]),
        "total": total,
        "notes": why.notes,
    }


def _explain_pattern(
    store: Store, run: dict, scorer: Scorer, id: str | int | None, row: int | None, table: str | None
) -> dict:
    """Why a row is unusual."""
    usual = _usual(scorer)
    if (id is None) == (row is None):
        raise PipelineError("Give either the id of the row or its number.", "usage")
    if id is not None and not scorer.spec["id"]:
        raise PipelineError("This run has no id column. Give the row number instead.", "usage")
    if table not in (None, run["table"]):
        found = _find_other(store, scorer, table, id, row)
        return _placed(run, table, found, patterns.explain_unusual(scorer.fitted, found, usual)[0])
    rows = patterns.learned_rows(store, run)[ROW]
    lf = raw_inputs(store, run, scorer.spec["inputs"], rows, scorer.spec["steps"]).lazy()
    found = (
        scorer.frame(lf, refuse_unread=False)
        if id is not None
        else _frame_of(scorer, lf, pl.col(ROW) == row - 1)
    )
    if id is not None:
        found = found.filter(pl.col(scorer.spec["id"]).cast(pl.String) == str(id).strip())
    found = _single(found, id, row, f" among the rows run {run['id']} learned from")
    return _placed(run, run["table"], found, patterns.explain_unusual(scorer.fitted, found, usual)[0])


def _placed(run: dict, table: str, found: pl.DataFrame, story: dict) -> dict:
    return {"run": run["id"], "table": table, "row": int(found[ROW][0]) + 1, **story}


def _usual(scorer: Scorer) -> dict:
    """The row that unusual rows are compared with. For groups, their profile is the explanation."""
    if scorer.spec["task"] == "clustering":
        raise PipelineError(
            "Only unusual rows are explained one by one. For groups, read their profile.", "usage"
        )
    return read_json(scorer.folder / CENTER)["usual"]


def _shap_map(spec: dict, pushes: np.ndarray, columns: np.ndarray) -> dict | None:
    """The clustermap of rows by columns. `rows` are places in the list of explained rows."""
    if not len(columns):
        return None
    places = np.unique(np.linspace(0, len(pushes) - 1, min(MAP_ROWS, len(pushes))).astype(int))
    values = pushes[np.ix_(places, columns)]
    found = cluster.cluster_rows(values)
    return {
        **found,
        "rows": places[found["rows"]].tolist(),
        "columns": [spec["features"][columns[j]] for j in found["columns"]],
        "values": values[np.ix_(found["rows"], found["columns"])].tolist(),
    }


def shap_values(
    store: Store,
    run_id: str | int,
    *,
    table: str | None = None,
    outcome: str | None = None,
    rows: int | None = 10_000,
) -> pl.DataFrame:
    """A table with the SHAP value of every column for many rows, for your own analysis. `rows=None`: all.

    `shap_start` plus the values of a row add up to its prediction, on the scale the model adds up on. It is
    called `shap_start_` when an input is named `start`.
    Some models only allow estimates (see `_estimate`). Those are slow, so a sample then stops at 5,000 rows.
    """
    if rows is not None and rows < 1:
        raise PipelineError("Use at least one row.")
    run, scorer = _open(store, run_id)
    spec = scorer.spec
    if core.is_multiclass(spec) and outcome is None:
        raise PipelineError(f"Choose the class to follow: {', '.join(spec['classes'])}.", "usage")
    at = _class_at(scorer.fitted, outcome)
    if rows and _estimated(scorer.fitted):
        rows = min(rows, MAX_ESTIMATED)
    frame, _ = _many(store, run, scorer, table, rows)
    why = _explain(scorer, frame, _center(store, run, scorer))
    start = "start"
    while start in spec["features"]:
        start += "_"
    return pl.DataFrame(
        {
            "row": frame[ROW] + 1,
            **({"id": frame[spec["id"]]} if spec["id"] else {}),
            "prediction": _chances(scorer.fitted, why, at),
            f"shap_{start}": np.full(frame.height, why.start[at]),
            **{f"shap_{name}": why.pushes[:, at, j] for j, name in enumerate(spec["features"])},
        }
    )


def importance(store: Store, run_id: str | int, rows: int = 2000) -> dict:
    """What a run relies on, measured in several ways side by side.

    `shuffled`: how much worse the validation score gets when the column is shuffled. `push`: how far the
    column moves a prediction on average (mean size of its SHAP values; over all classes when there are
    several). `gain`: trees only, its share of the improvement while learning. `groups` are columns that
    say much the same, shuffled together.
    """
    if rows < 1:
        raise PipelineError("Use at least one row.")
    run, scorer = _open(store, run_id)
    fitted, spec, found = scorer.fitted, scorer.spec, run["explanation"]
    frame = _sample(store, run, _affordable(fitted, rows))
    why = _explain(scorer, frame, _center(store, run, scorer))
    push = np.average(np.abs(why.pushes).mean(axis=1), axis=0, weights=_weights(frame, spec))
    shuffled = {p["feature"]: p for p in found["permutation"]}
    gain = (
        _by_feature(fitted, np.array(fitted["model"]["gain"])[None])[0] if "gain" in fitted["model"] else None
    )
    whole, groups = push.sum() or 1.0, found.get("groups")
    out = []
    for j, name in enumerate(spec["features"]):
        out.append(
            {
                "feature": name,
                "shuffled": shuffled[name]["importance"],
                "sd": shuffled[name]["sd"],
                "push": float(push[j]),
                "push_share": float(push[j] / whole),
                "gain_share": None if gain is None else float(gain[j] / (gain.sum() or 1.0)),
                "moves_with": next(
                    ([f for f in g["features"] if f != name] for g in groups or [] if name in g["features"]),
                    [],
                ),
            }
        )
    out.sort(key=lambda r: -r["push"])
    return {
        "run": run["id"],
        "metric": found["metric"],
        "scale": _scale(scorer.fitted),
        "features": out,
        "groups": groups,  # None for runs from before groups were measured
        "rows": {"shuffled": found["rows"], "push": frame.height},
    }


def _levels(column: pl.Series) -> tuple[str, np.ndarray | None]:
    """Where each value lies among the others, from 0 (lowest) to 1 (highest). None for labels."""
    if not core._is_numeric(column.dtype):
        return "label", None
    values = core._as_float(column)
    ranks = scipy.stats.rankdata(values, nan_policy="omit")
    low, high = (np.nanmin(ranks), np.nanmax(ranks)) if not np.isnan(ranks).all() else (0, 0)
    level = (ranks - low) / (high - low) if high > low else np.where(np.isnan(ranks), np.nan, 0.5)
    return "date" if column.dtype.is_temporal() else "number", level


def _direction(level: np.ndarray | None, push: np.ndarray) -> float | None:
    """Spearman's correlation between value and push: near 1, high values raise the prediction."""
    if level is None:
        return None
    keep = ~np.isnan(level)
    ranks = scipy.stats.rankdata(push[keep])
    if keep.sum() < 3 or np.ptp(level[keep]) == 0 or np.ptp(ranks) == 0:
        return None
    return float(np.corrcoef(scipy.stats.rankdata(level[keep]), ranks)[0, 1])


def largest_errors(store: Store, run_id: str | int, limit: int = 10) -> list[dict]:
    """Validation rows the model got most wrong while they were held out: the first ones worth explaining. `values`
    holds what the model read there, the column it relies on most first: such a row is often a mistake in the data."""
    run = _table_run(store, run_id)
    spec = run["spec"]
    folder = store.path / "runs" / run["id"]
    oof = store_files.scan(folder / "oof")
    many = core.is_multiclass(spec)
    if core.is_survival(spec):
        # The chance by the chosen time. Rows that were lost before it cannot be judged; where something else ended it
        # by then, it is known that it did not happen.
        at = spec["times"][0]
        early = (pl.col("actual") <= at) & (pl.col("happened") == 1)
        known = early | (pl.col("actual") > at)
        if spec["event"].get("ended_by"):
            known |= pl.col("ended") > 1
        if core.no_chances(spec):  # then its place among the risks stands for the chance
            by, shown = pl.col("predicted").rank() / pl.len(), pl.col("predicted").clip(upper_bound=700).exp()
        else:
            by = shown = 1 - pl.col("chance_0")
        oof = oof.filter(known).with_columns(by.alias("__by"), predicted=shown)
        gap = pl.when(early).then(1 - pl.col("__by")).otherwise(pl.col("__by"))
    elif many:  # the further the chance of the real class is from 1, the larger the error
        columns = zip(spec["classes"], core.probability_columns(spec), strict=True)
        chance = pl.coalesce(pl.when(pl.col("actual") == c).then(pl.col(name)) for c, name in columns)
        gap = 1 - chance
    else:
        gap = (pl.col("actual") - pl.col("predicted")).abs()
    # The names start with two underscores, because the target or the id can be called "gap" or "predicted".
    worst = oof.select(ROW, gap.alias("__gap"), pl.col("predicted").alias("__predicted"))
    worst = worst.sort(["__gap", ROW], descending=[True, False]).head(limit)
    ranked = [p["feature"] for p in run["explanation"]["permutation"]]
    others = [c for c in dict.fromkeys([*ranked, *spec["features"]]) if c in spec["features"]]
    columns = [ROW, *core.answer_columns(spec), *([spec["id"]] if spec["id"] else []), *others]
    columns = list(dict.fromkeys(columns))
    worst = worst.collect()
    found = _dev(store, run).select(columns).join(worst.lazy().select(ROW), on=ROW, how="semi").collect()
    joined = worst.join(found, on=ROW, how="left")
    joined = joined.sort(["__gap", ROW], descending=[True, False])
    ids = tables.json_rows(joined.select(spec["id"])) if spec["id"] else [{}] * joined.height
    values = tables.json_rows(joined.select(others))
    return [
        {
            "row": joined[ROW][i] + 1,
            "id": ids[i].get(spec["id"]),
            "actual": _actual(joined[i], spec),
            "predicted": joined["__predicted"][i],
            **({"chance": 1 - joined["__gap"][i]} if many else {}),
            "values": values[i],
        }
        for i in range(joined.height)
    ]


# ---- one column


def partial_dependence(
    store: Store,
    run_id: str | int,
    column: str,
    *,
    outcome: str | None = None,
    points: int = 20,
    rows: int = 2000,
) -> dict:
    """The average prediction when every row gets the same value in `column` and keeps its other values.

    With three or more classes, `outcome` names the class whose chance is followed. For survival it is the chance
    that it has happened by the time that the run is about.
    """
    run, scorer = _open(store, run_id)
    fitted, spec = scorer.fitted, scorer.spec
    if column not in spec["features"]:
        raise PipelineError(
            f"'{column}' is not an input of run {run['id']}. Inputs: {', '.join(spec['features'])}.",
            "column_missing",
        )
    if not 2 <= points <= 100 or rows < 1:
        raise PipelineError("Use 2 to 100 points and at least one row.")
    many = core.is_multiclass(spec)
    if many and outcome is None:
        raise PipelineError(f"Choose the class to follow: {', '.join(spec['classes'])}.", "usage")
    at = fitted["model"]["seen"][_class_at(fitted, outcome)] if many else _class_at(fitted, outcome)

    def predict(frame: pl.DataFrame) -> np.ndarray:
        answers = core.predict_pipeline(fitted, frame)[0]
        if core.is_survival(spec):
            return _risk(answers) if core.no_chances(spec) else 1 - answers[:, 1]
        return answers[:, at] if many else answers

    sample = _sample(store, run, rows)
    much = _weights(sample, spec)
    present = sample[column].drop_nulls()
    careful = counted.least(store)
    if careful:  # then the values to try are none that only a few people have
        present = _shared(store, run, sample, column, careful)
    if present.is_empty():
        raise PipelineError(f"'{column}' has no values in these rows.")
    dtype = present.dtype
    meant = spec["prep"].get("columns", {}).get(column, {}) if spec.get("prep") else {}
    labels = "meaning" in meant or not (dtype.is_temporal() or dtype.is_numeric())
    kind = "label" if labels else "date" if dtype.is_temporal() else "number"
    if kind == "label":
        counts = present.value_counts(name="__rows").sort(["__rows", column], descending=[True, False])
        chosen, sizes = counts[column].head(MAX_LABELS), counts["__rows"].to_list()
        if order := meant.get("order") or (dtype.is_numeric() and [str(v) for v in sorted(chosen)]):
            places = {code: i for i, code in enumerate(order)}
            shown = [(places.get(str(v), len(places)), v, n) for v, n in zip(chosen, sizes, strict=False)]
            shown.sort(key=lambda one: one[0])
            chosen, sizes = pl.Series(column, [v for _, v, _ in shown], dtype=dtype), [n for *_, n in shown]
    else:
        chosen, sizes = present if careful else _grid(present, points), None

    def average(value: Any) -> float:
        same = sample.with_columns(pl.lit(value, dtype=dtype).alias(column))
        return float(np.average(predict(same), weights=much))

    shown = [r[column] for r in tables.json_rows(chosen.to_frame(column))]
    line = [
        {"value": s, "prediction": average(v), **({"rows": sizes[i]} if sizes else {})}
        for i, (s, v) in enumerate(zip(shown, chosen, strict=True))
    ]
    usual = predict(sample)
    names = run.get("codes", {}).get(column)
    if (
        names
        and names["kind"] not in codes.NUMBERS
        and set(chosen.to_list()) >= set(present.unique().to_list())
    ):
        line = [{**p, "label": codes.name_of(names, p["value"])} for p in line]
    return {
        "run": run["id"],
        "column": column,
        "kind": kind,
        "outcome": _outcome(spec, outcome),
        "by": spec["times"][0] if core.is_survival(spec) and not core.no_chances(spec) else None,
        "points": line,
        "missing": average(None) if sample[column].null_count() else None,
        "average": float(np.average(usual, weights=much)),
        "usual_range": np.quantile(usual, [0.1, 0.9]).tolist(),
        "rows": sample.height,
        "linked": _moves_with(run, column),
        "labels_left_out": counts.height - len(chosen) if kind == "label" else 0,
    }


CURVE_POINTS, FIELD_POINTS = 60, 6  # places at which a curve and the picture of a pair are worked out
CURVE_ROWS = 200  # other values that a column of a pair is averaged over


def curves(store: Store, run_id: str | int, *, outcome: str | None = None, rows: int = 2000) -> dict:
    """The whole model as pictures, for a run with one curve per column: what each value adds to the answer.

    Everything stands on the scale on which the parts add up. Each curve is 0 on average, so `start` and one value of
    every curve give the answer of a row. A pair that acts together has a grid of what comes on top of its two curves,
    and those are then averages over the other column."""
    run, scorer = _open(store, run_id)
    fitted, spec = scorer.fitted, scorer.spec
    if spec["params"].get("curves") != "yes":
        raise PipelineError(
            f"Run {run['id']} mixes its columns, so it has no curve per column. Train LightGBM or XGBoost with "
            "curves=yes, or look at the effect of one column.",
            "usage",
        )
    if core.is_multiclass(spec) and outcome is None:
        outcome = (spec["labels"] or spec["classes"])[0]
    at = _class_at(fitted, outcome) if core.is_multiclass(spec) else 0
    sample = _sample(store, run, rows)
    much = _weights(sample, spec)
    pairs = [list(p) for p in fitted["model"].get("pairs", [])]
    paired = {name for pair in pairs for name in pair}
    few = sample.head(1)
    if paired:
        few = sample.sample(min(CURVE_ROWS, sample.height), seed=spec["seed"])

    def total(frame: pl.DataFrame) -> np.ndarray:
        return _totals(fitted, core.predict_pipeline(fitted, frame)[0])[:, at]

    def tried(places: pl.DataFrame, others: pl.DataFrame) -> np.ndarray:
        """The average sum for each row of `places`, with every other column as in `others`."""
        rest = others.drop(places.columns).with_columns(pl.lit(0, dtype=pl.Int8).alias("__one"))
        both = places.with_columns(pl.lit(0, dtype=pl.Int8).alias("__one")).join(
            rest, on="__one", how="left", maintain_order="left_right"
        )
        return total(both.select(sample.columns)).reshape(places.height, others.height).mean(axis=1)

    found, shapes = [], {}
    silent = counted.who(store, run["table"]) if counted.least(store) else set()  # a place would be a person
    for name in spec["features"]:
        try:
            values, kind = (
                _places(store, run, sample, name, CURVE_POINTS) if name not in silent else (None, "")
            )
        except PipelineError as few_people:
            if few_people.code != "not_sent":
                raise
            silent.add(name)
        if name in silent:
            found.append(
                {"column": name, "kind": "label", "size": 0.0, "points": [], "missing": None, "left_out": 0}
            )
            continue
        others = few if name in paired else few.head(1)
        real = sample.select(name)
        known = real.unique(maintain_order=True)
        if name in paired and known.height > CURVE_POINTS:
            known = known.sample(CURVE_POINTS, seed=spec["seed"])
            real = real.join(known, on=name, how="semi", nulls_equal=True)
        height = known.with_columns(__sum=tried(known, others))
        sums = real.join(height, on=name, how="left", nulls_equal=True, maintain_order="left")[
            "__sum"
        ].to_numpy()
        share = much if much is not None and len(sums) == sample.height else None
        middle = float(np.average(sums, weights=share))
        shapes[name] = lambda one, others=others, middle=middle: tried(one, others) - middle
        names = run.get("codes", {}).get(name)
        labelled = names and names["kind"] not in codes.NUMBERS
        shown = [r[name] for r in tables.json_rows(values.to_frame(name))]
        points = [
            {"value": v, "adds": float(a), **({"label": codes.name_of(names, v)} if labelled else {})}
            for v, a in zip(shown, shapes[name](values.to_frame(name)), strict=True)
        ]
        blank = pl.DataFrame({name: [None]}, schema={name: sample.schema[name]})
        found.append(
            {
                "column": name,
                "kind": "label" if labelled else kind,
                "size": float(np.average(np.abs(sums - middle), weights=share)),
                "points": points,
                "missing": float(shapes[name](blank)[0]) if sample[name].null_count() else None,
                "left_out": max(0, sample[name].drop_nulls().n_unique() - len(points))
                if kind == "label"
                else 0,
            }
        )
    nothing = 1e-9 * max((one["size"] for one in found), default=0)
    for one in found:
        if one["size"] <= nothing:  # what is left of sums that cancel out
            one["size"] = 0.0
            one["points"] = [point | {"adds": 0.0} for point in one["points"]]
    start = float(np.average(total(sample), weights=much))
    fields = []
    for pair in [p for p in pairs if not silent & {*p}]:
        sides = [_places(store, run, sample, name, FIELD_POINTS)[0] for name in pair]
        grid = sides[0].to_frame().join(sides[1].to_frame(), how="cross", maintain_order="left_right")
        sums = tried(grid, few).reshape(len(sides[0]), len(sides[1]))
        extra = sums - sums.mean(axis=1, keepdims=True) - sums.mean(axis=0, keepdims=True) + sums.mean()
        written = [[r[n] for r in tables.json_rows(s.to_frame(n))] for n, s in zip(pair, sides, strict=True)]
        fields.append(
            {"columns": pair, "values": written, "adds": extra.tolist(), "size": float(np.abs(extra).mean())}
        )
    return {
        "run": run["id"],
        "scale": _scale(fitted),
        "outcome": _outcome(spec, outcome),
        "start": start,
        "rows": sample.height,
        "curves": sorted(found, key=lambda one: -one["size"]),
        "pairs": sorted(fields, key=lambda one: -one["size"]),
    }


def _places(store: Store, run: dict, sample: pl.DataFrame, name: str, points: int) -> tuple[pl.Series, str]:
    """Real values of a column at which a curve is worked out, in order, and what kind of values they are."""
    present, meant = (
        sample[name].drop_nulls(),
        (run["spec"].get("prep") or {}).get("columns", {}).get(name, {}),
    )
    if present.is_empty():
        return present, "label"
    if careful := counted.least(store):  # no value that only a few people have
        present = _shared(store, run, sample, name, careful)
    if "meaning" in meant or not (present.dtype.is_temporal() or present.dtype.is_numeric()):
        counts = present.value_counts(name="__rows").sort(["__rows", name], descending=[True, False])
        chosen = counts[name].head(min(points, MAX_LABELS)).to_list()
        if order := meant.get("order"):
            chosen.sort(key=lambda v: order.index(str(v)) if str(v) in order else len(order))
        return pl.Series(name, chosen, dtype=present.dtype), "label"
    kind = "date" if present.dtype.is_temporal() else "number"
    values = present.unique().sort()
    if values.len() <= points:
        return values, kind
    ordered = present.sort()
    places = np.round(np.linspace(0.01, 0.99, points) * (ordered.len() - 1)).astype(int)
    return ordered[places.tolist()].unique().sort(), kind


def _moves_with(run: dict, column: str) -> list[str]:
    """Inputs that say nearly the same as this one. They keep their values while it changes, so its curve can be flat
    although the model relies on what they share."""
    groups = (run.get("explanation") or {}).get("groups") or []
    return [c for g in groups if column in g["features"] for c in g["features"] if c != column]


def _shared(store: Store, run: dict, sample: pl.DataFrame, column: str, fewest: int) -> pl.Series:
    """The values of a column to try without telling about one person: labels that enough people have, and round steps
    through the range that numbers have without the `fewest` people at each end."""
    table = run["table"]
    rows = (
        _dev(store, run)
        .join(sample.lazy().select(ROW), on=ROW, how="semi")
        .filter(pl.col(column).is_not_null())
    )
    schema = rows.collect_schema()
    if not (schema[column].is_numeric() or schema[column].is_temporal()):
        kept = counted.enough(store, table, rows, [column])
        return kept.select(column).collect()[column]
    if schema[column].is_integer() and rows.select(pl.col(column).n_unique()).collect().item() <= 12:
        kept = counted.enough(store, table, rows, [column])
        return kept.select(pl.col(column).unique().sort()).collect()[column]
    kept = counted.enough(store, table, rows, [])
    number = pl.col(column).to_physical().cast(pl.Float64)
    low, high = -np.inf, np.inf
    for person in [p for p in counted.people(store, table) if p in schema] or [ROW]:
        each = np.sort(kept.group_by(person).agg(number.mean()).collect()[column].to_numpy())
        if len(each) < 3 * fewest:
            raise PipelineError(counted.few(store, table, 3 * fewest), "not_sent")
        low, high = max(low, each[fewest]), min(high, each[-1 - fewest])
    counted.note(table, [column])
    steps = np.linspace(low, high, 12)[1:-1] if high > low else np.array([])
    if not schema[column].is_integer() and not schema[column].is_temporal() and len(steps):
        steps = np.round(steps, max(0, 2 - int(np.floor(np.log10(high - low)))))
    values = pl.Series(column, steps, dtype=pl.Float64)
    if schema[column].is_integer() or schema[column].is_temporal():
        values = values.round().cast(pl.Int64)
    return values.cast(schema[column]).unique().sort()


def _grid(present: pl.Series, points: int) -> pl.Series:
    """Every value when there are few, otherwise real values from the 5th to the 95th percentile."""
    values = present.unique().sort()
    if values.len() <= 12:
        return values
    ordered = present.sort()
    places = np.round(np.linspace(0.05, 0.95, points) * (ordered.len() - 1)).astype(int)
    return ordered[places.tolist()].unique().sort()


# ---- shared


def _table_run(store: Store, run_id: str | int) -> dict:
    run = get_model_run(store, run_id)
    _refuse_forecast(run)
    return run


def _refuse_forecast(about: dict) -> None:
    if about["task"] == "forecasting":
        raise PipelineError(
            "A forecast comes from a whole history, not from one row. Look at its backtest and at what it relies on.",
            "usage",
        )


def _named(store: Store, reference: str | int) -> tuple[dict, Scorer]:
    """A run by its number, or a registered model such as `churn@2` together with the run it came from."""
    if str(reference).isdigit():
        run = get_run(store, reference)
        return run, Scorer(store.path / "runs" / run["id"], f"run {run['id']}")
    from . import registry

    folder = registry.resolve(store, str(reference))
    registry.verify(folder)
    scorer = Scorer(folder, str(reference))
    if not registry.trained_here(store, folder, scorer.manifest):
        raise PipelineError(
            f"{reference} was trained in another project, and this needs the rows it learned from. Do it there.",
            "usage",
        )
    return get_run(store, scorer.run), scorer


def _open(store: Store, reference: str | int) -> tuple[dict, Scorer]:
    """The same, for questions that only a model with a target can answer."""
    run, scorer = _named(store, reference)
    _table_run(store, run["id"])
    _check_explainable(scorer)
    return run, scorer


def _check_explainable(scorer: Scorer) -> None:
    _refuse_forecast(scorer.spec)
    if core.says_the_same(scorer.fitted):
        raise PipelineError("This model gives every row the same answer, so there is nothing to explain.")


def _dev(store: Store, run: dict) -> pl.LazyFrame:
    return store_files.scan(tables.split_file(store, run["split"], "dev"))


def _weights(frame: pl.DataFrame, spec: dict) -> np.ndarray | None:
    """How much each of these rows counts in an average. Rows of another table have no weights."""
    return core.row_weights(frame, spec) if spec.get("weight") in frame.columns else None


def _sample(store: Store, run: dict, rows: int, columns: list[str] | None = None) -> pl.DataFrame:
    """The same random development rows each time."""
    weight = [w] if (w := run["spec"].get("weight")) else []
    dev = _dev(store, run).select(ROW, *(columns or run["spec"]["features"]), *weight)
    numbers = dev.select(ROW).collect()[ROW]
    if numbers.len() > rows:
        rng = np.random.default_rng(run["spec"]["seed"])
        numbers = numbers[np.sort(rng.choice(numbers.len(), rows, replace=False)).tolist()]
        dev = dev.join(numbers.to_frame().lazy(), on=ROW, how="semi")
    return dev.sort(ROW).collect(engine="streaming")


def _frame_of(scorer: Scorer, lf: pl.LazyFrame, wanted: pl.Expr) -> pl.DataFrame:
    """Some rows, prepared for the model. Where blanks are filled from other rows, those are read as well."""
    if any(core.reads_neighbours(s) for s in scorer.spec["steps"]):
        return scorer.frame(lf, refuse_unread=False).filter(wanted)
    return scorer.frame(lf.filter(wanted), refuse_unread=False)


def _rows_of(store: Store, scorer: Scorer, table: str) -> pl.LazyFrame:
    """The rows of a table for the model, with the names that it learned."""
    return as_shown.for_scorer(store, scorer, table).named


def _many(
    store: Store, run: dict, scorer: Scorer, table: str | None, rows: int | None
) -> tuple[pl.DataFrame, int]:
    """A repeatable sample of the run's own rows or of another table, and how many rows there are."""
    if table in (None, run["table"]):
        names = list(dict.fromkeys([*run["spec"]["features"], *filter(None, [run["spec"]["id"]])]))
        return _sample(store, run, rows or run["rows"], names), run["rows"]
    lf = _rows_of(store, scorer, table)
    core.require_columns(lf.collect_schema(), core.read_inputs(scorer.spec))
    total = lf.select(pl.len()).collect().item()
    if rows and total > rows:
        chosen = np.random.default_rng(run["spec"]["seed"]).choice(total, rows, replace=False)
        return _frame_of(scorer, lf, pl.col(ROW).is_in(pl.Series(np.sort(chosen)).implode())), total
    return scorer.frame(lf, refuse_unread=False), total


def _find_own(store: Store, run: dict, id: str | int | None, row: int | None) -> pl.DataFrame:
    spec = run["spec"]
    where = pl.col(ROW) == row - 1 if id is None else pl.col(spec["id"]).cast(pl.String) == str(id).strip()
    return _single(
        _dev(store, run).filter(where).head(2).collect(),
        id,
        row,
        f" among the rows run {run['id']} could learn from. Locked test rows and rows without a target "
        "cannot be explained",
    )


def _find_other(store: Store, scorer: Scorer, table: str, id: str | int | None, row: int | None):
    spec, lf = scorer.spec, _rows_of(store, scorer, table)
    schema = lf.collect_schema()
    core.require_columns(schema, core.read_inputs(spec))
    key = spec["id"]
    if id is None:
        return _single(_frame_of(scorer, lf, pl.col(ROW) == row - 1), id, row, f" in '{table}'")
    if any(core.reads_neighbours(s) for s in spec["steps"]):
        pass  # as in _frame_of
    elif (first := core.names_before(spec["steps"], spec["inputs"]).get(key)) in spec["inputs"]:
        typed = core.cast_expr(first, spec["inputs"][first], schema[first])
        lf = lf.filter(typed.cast(pl.String) == str(id).strip())
    # The id can also be made by a table step.
    found = scorer.frame(lf, refuse_unread=False).filter(pl.col(key).cast(pl.String) == str(id).strip())
    return _single(found, id, row, f" in '{table}'")


def _single(found: pl.DataFrame, id: str | int | None, row: int | None, place: str) -> pl.DataFrame:
    name = f"row {row}" if id is None else f"row with id '{id}'"
    if found.is_empty():
        raise PipelineError(f"There is no {name}{place}.", "not_found")
    if found.height > 1:
        raise PipelineError(f"More than one {name}. Give the row number instead.")
    return found


def _class_at(fitted: dict, outcome: str | None) -> int:
    """Position of the class among the ones the model learned. Always 0 for two classes and for numbers."""
    spec = fitted["spec"]
    if not core.is_multiclass(spec):
        if outcome is not None:
            raise PipelineError("Naming a class only makes sense with three or more classes.", "usage")
        return 0
    if outcome not in spec["classes"]:
        raise PipelineError(f"No class named '{outcome}'. Classes: {', '.join(spec['classes'])}.", "usage")
    position, seen = spec["classes"].index(outcome), fitted["model"]["seen"]
    if position not in seen:
        raise PipelineError(f"No training row was '{outcome}', so the model always gives it a chance of 0.")
    return seen.index(position)


@dataclass
class Explained:
    """SHAP values on the scale the model adds up on: log-odds, scores per class, the target or its logarithm, the
    logarithm of the risk for survival, or for a random forest with two classes the chance itself.

    `pushes` has a row per case, a line per class the model learned (one line without classes), and a value
    per input column. `start` has one value per class.
    """

    pushes: np.ndarray
    start: np.ndarray
    predicted: np.ndarray
    notes: list[str]


def _explain(scorer: Scorer, frame: pl.DataFrame, center: dict) -> Explained:
    """The reasons for every row. One with a category that was answered as a mix of others gets the mix of their reasons,
    where those add up to its answer, and else the reasons of the nearer one."""
    fitted = scorer.fitted
    said = not_in_data.notes(fitted, frame, scorer.codes)[0]
    if _estimated(fitted):  # those are made from the answers themselves, so a mix is in them already
        why = _estimate(fitted, frame, center)
        why.notes[:0] = said
        return why
    mixed = core._mixed_rows(fitted, frame)
    if mixed is None:
        why = _exactly(scorer, frame, center)
        why.notes[:0] = said
        return why
    alone = np.setdiff1d(np.arange(frame.height), mixed.rows)
    parts = _exactly(scorer, mixed.frame, center)
    pushes = np.zeros((frame.height, *parts.pushes.shape[1:]))
    notes = [n for n in parts.notes if len(mixed.rows)]
    if len(alone):
        others = _exactly(scorer, frame[alone], center)
        pushes[alone], notes = others.pushes, list(dict.fromkeys([*others.notes, *notes]))
    predicted = core.predict_pipeline(fitted, frame)[0]
    pushes[mixed.rows] = mixed.mean(parts.pushes)
    adds = _answers(fitted, parts.start + pushes[mixed.rows].sum(axis=2))
    fits = np.isclose(adds, _to_compare(fitted, predicted[mixed.rows]), rtol=1e-3, atol=1e-6).all(axis=1)
    if not fits.all():
        order = np.lexsort((-mixed.weight, mixed.back))
        first = order[np.unique(mixed.back[order], return_index=True)[1]]  # the nearer step of each row
        pushes[mixed.rows[~fits]] = parts.pushes[first[~fits]]
        said.append(
            "The reasons of a mixed answer are those of the nearer category here. They add up to its answer, not to the "
            "mixed one."
        )
    return Explained(pushes, parts.start, predicted, [*said, *notes])


def _to_compare(fitted: dict, predicted: np.ndarray) -> np.ndarray:
    """Predictions in the form of `_answers`: rows by classes."""
    if core.is_survival(fitted["spec"]):
        return _risk(predicted)[:, None]
    return predicted[:, fitted["model"]["seen"]] if core.is_multiclass(fitted["spec"]) else predicted[:, None]


def _exactly(scorer: Scorer, frame: pl.DataFrame, center: dict) -> Explained:
    fitted = scorer.fitted
    x, unseen = core.apply_prep(frame, fitted["prep"])
    predicted = core.predict_pipeline(fitted, frame)[0]
    classes = len(fitted["model"].get("seen", [0]))
    step = max(1, 5_000_000 // (classes * (x.shape[1] + 1)))
    parts = [
        _contributions(fitted, x[i : i + step], center["average_row"]) for i in range(0, max(len(x), 1), step)
    ]
    start = parts[0][0, :, -1] if len(x) else np.zeros(classes)
    pushes = np.concatenate([_by_feature(fitted, p[:, :, :-1]) for p in parts])
    said = _to_compare(fitted, predicted)
    if not np.allclose(_answers(fitted, start + pushes.sum(axis=2)), said, rtol=1e-3, atol=1e-6):
        raise PipelineError(
            "The parts do not add up to the prediction. The model file is damaged.", "integrity"
        )
    return Explained(pushes, start, predicted, _unseen_notes(fitted, unseen, frame))


def _unseen_notes(fitted: dict, unseen: dict, frame: pl.DataFrame) -> list[str]:
    what = "this label was" if frame.height == 1 else "some labels were"
    notes = [f"{c}: {what} never seen in training." for c in unseen]
    return notes + blank_notes(core.new_blanks(fitted, frame), frame.height)


def _estimated(fitted: dict) -> bool:
    """Whether SHAP values are estimated: this kind of model has no quick exact way to work them out."""
    kind = fitted["model"]["kind"]
    if kind == "random_forest" and "slope" in (fitted["model"].get("chances") or {}):
        return True  # its parts add up to the chance before the correction, not to the one after
    return kind in ("kernel", "network", "graph", "stack", "steps") or (
        kind == "random_forest" and core.is_multiclass(fitted["spec"])
    )


def _affordable(fitted: dict, rows: int) -> int:
    """How many rows a chart can explain in a few seconds. Large forests visit every leaf for every row."""
    model = fitted["model"]
    if _estimated(fitted):
        return min(rows, QUICK_ROWS)
    texts = model.get("texts") or [m["text"] for m in model.get("models", [])] or [model.get("text", "")]
    if model.get("of", model["kind"]) == "xgboost":
        leaves = sum((int(n) + 1) // 2 for t in texts for n in re.findall(r'"num_nodes":"(\d+)"', t))
    elif model.get("of", model["kind"]) == "catboost":
        leaves = sum(len(tree["leaf_weights"]) for t in texts for tree in json.loads(t)["oblivious_trees"])
    else:
        leaves = sum(int(n) for t in texts for n in re.findall(r"^num_leaves=(\d+)$", t, re.MULTILINE))
    return min(rows, max(50, TREE_WORK // max(leaves, 1)))


def _totals(fitted: dict, predicted: np.ndarray) -> np.ndarray:
    """From predictions to the scale on which the parts add up: rows by classes. The reverse of `_answers`."""
    spec = fitted["spec"]
    if core.is_survival(spec):
        return predicted[:, :1]
    if core.is_multiclass(spec):
        scores = np.log(np.clip(predicted[:, fitted["model"]["seen"]], 1e-12, None))
        return scores - scores.mean(axis=1, keepdims=True)
    if spec["classes"]:
        chance = np.clip(predicted, 1e-12, 1 - 1e-12)
        return np.log(chance / (1 - chance))[:, None]
    if core.adds_on_log(fitted):
        return np.log(np.maximum(predicted, 1e-300))[:, None]
    if target := fitted["model"].get("target"):
        return core.to_scale(predicted, target)[:, None]
    return (np.log1p(predicted) if spec["log_target"] else predicted)[:, None]


def _estimate(fitted: dict, frame: pl.DataFrame, center: dict) -> Explained:
    """SHAP values of any model, from its predictions alone.

    A column that is "not known yet" takes its value from a typical row. The columns of the explained row
    then come in one by one, in a random order and in the reverse order, and each gets the change it
    causes. The parts of a row add up exactly. How they are shared out is an average over random orders.
    """
    n, names = frame.height, fitted["spec"]["features"]
    if n > MAX_ESTIMATED:
        raise PipelineError(
            f"Reasons for this kind of model are estimated row by row, which is slow. Ask for at most "
            f"{MAX_ESTIMATED:,} rows at a time, not {n:,}."
        )
    typical = {c: pl.Series(c, v, strict=False).cast(frame.schema[c]) for c, v in center["rows"].items()}
    typical = pl.DataFrame(typical)
    m, d = typical.height, len(names)
    pool = pl.concat([frame.select(names), typical.select(names)])
    rng = np.random.default_rng(0)
    # One order per typical row, whatever the number of rows, so a row gets the same reasons in any batch.
    ranks = np.array([np.argsort(rng.permutation(d)) for _ in range(m)])
    ranks = np.concatenate([ranks, d - 1 - ranks])  # an order and its reverse cancel much of the noise
    behind = np.tile(np.arange(m), 2)  # the typical row of each order

    predicted, unseen = core.predict_pipeline(fitted, frame)
    ends, begins = _totals(fitted, predicted), _totals(fitted, core.predict_pipeline(fitted, typical)[0])
    classes, orders = ends.shape[1], len(ranks)
    pushes = np.zeros((n, classes, d))
    known = np.arange(1, d)[:, None, None] > ranks  # steps by orders by columns
    step = max(1, 200_000 // max(1, (d - 1) * orders))
    for first in range(0, n, step):
        rows = np.arange(first, min(first + step, n))
        shape = (len(rows), d - 1, orders)
        mine, others = np.broadcast_to(rows[:, None, None], shape), np.broadcast_to(n + behind, shape)
        values = np.empty((len(rows), d + 1, orders, classes))
        values[:, 0], values[:, d] = begins[behind], ends[rows, None]
        if d > 1:
            mixed = pl.DataFrame(
                [pool[c][np.where(known[None, ..., j], mine, others).ravel()] for j, c in enumerate(names)]
            )
            answers = core.predict_pipeline(fitted, mixed)[0]
            values[:, 1:d] = _totals(fitted, answers).reshape(*shape, classes)
        change = np.diff(values, axis=1)  # what the column that came in at each step did
        for j in range(d):
            own = np.take_along_axis(change, ranks[None, None, :, j, None], axis=1)[:, 0]
            pushes[rows, :, j] = own.mean(axis=1)
    notes = [
        f"Estimated from {m} typical rows in {orders} orders. The parts add up; small ones can be noise."
    ]
    if fitted["model"]["kind"] == "steps":
        at = fitted["spec"]["times"][0]
        notes.append(
            f"Effects can change over time in this model. These are about what gathers until {at:g}."
        )
    return Explained(pushes, begins.mean(axis=0), predicted, [*_unseen_notes(fitted, unseen, frame), *notes])


def _by_feature(fitted: dict, values: np.ndarray) -> np.ndarray:
    """Values per matrix column, added up per input column along the last axis.

    An input can become several matrix columns. A product or a component is made from several inputs, so its
    value is shared: equally for a product, by squared weight (these add up to 1) for a component, and for a
    group of rows by how much each input sets the groups apart.
    """
    features = fitted["spec"]["features"]
    out, place = np.zeros((*values.shape[:-1], len(features))), 0
    for state in fitted["prep"]:
        width = len(core.prep_names([state]))
        total = values[..., place : place + width].sum(axis=-1)
        place += width
        if state["kind"] == "component":
            shares = np.array(state["weights"]) ** 2
        else:
            shares = np.array(state.get("parts") or np.ones(len(state.get("of", [None]))))
        for name, share in zip(state.get("of", [state["name"]]), shares / shares.sum(), strict=True):
            out[..., features.index(name)] += total * share
    return out


def _contributions(fitted: dict, x: np.ndarray, center: list[float] | None) -> np.ndarray:
    """SHAP values per row, class and matrix column, with the starting point last.

    Three or more classes have a score each, measured from the average of all classes, because only the
    differences between scores decide the chances. Trees use the values their library computes
    (path-dependent TreeSHAP). For a linear model a value is the weight times the distance from the
    average row.
    """
    model = fitted["model"]
    if (
        model["kind"] == "random_forest"
    ):  # the trees are averaged, and the overall average counts as one more tree
        [booster], trees = core.load_boosters(model, x.shape[1]), model["trees"]
        raw = np.asarray(core.ask_forest(booster, x, pred_contrib=True), dtype=np.float64)
        raw[:, -1] += trees * model.get("center", [0.0])[0] + (model["prior"][0] if model["prior"] else 0.0)
        raw /= trees + bool(model["prior"])
        raw[:, -1] += (model.get("target") or {}).get("shift", 0.0)
        return raw[:, None, :]
    if model["kind"] == "linear":
        center = np.array(center)
        weights = np.atleast_2d(np.array(model["coef"]))
        start = np.atleast_1d(model["intercept"]) + weights @ center
        out = np.concatenate(
            [weights * (x - center)[:, None, :], np.tile(start[:, None], (len(x), 1, 1))], axis=2
        )
    else:
        boosters = core.load_boosters(model, x.shape[1])
        if model.get("of", model["kind"]) == "lightgbm":
            found = [b.predict(x, pred_contrib=True, num_threads=core.asking_threads()) for b in boosters]
        elif model.get("of", model["kind"]) == "catboost":
            found = [core.cat_pushes(b, model, x) for b in boosters]
        else:
            table = core.xgb_matrix(model, x)
            found = [b.predict(table, pred_contribs=True) for b in boosters]
        raw = sum(np.asarray(one, dtype=np.float64) for one in found) / len(found)
        out = np.asarray(raw, dtype=np.float64).reshape(len(x), -1, x.shape[1] + 1)
        if "curve" in model:
            out[:, :, -1] -= model["curve"]["center"]
            out *= model["curve"]["slope"]
    if "slope" in (chances := model.get("chances") or {}):  # a straight line on the scale the parts add up on
        shifts = np.array(chances["shifts"])
        out = chances["slope"] * out
        out[:, :, -1] += shifts if out.shape[1] > 1 else shifts[1] - shifts[0]
    if target := model.get("target"):
        out[:, :, -1] += target["shift"]
    return out - out.mean(axis=1, keepdims=True) if out.shape[1] > 1 else out


def background(store: Store, split_id: str, fitted: dict, older: bool = False) -> dict:
    """What an explanation needs beside the model: the average row for a linear model, some typical rows where
    SHAP values are estimated. Trees carry their own starting point. `older`: as it was before the typical rows were
    chosen with care, so that the reasons of an old run stay the same."""
    run = {"split": split_id, "spec": fitted["spec"]}
    if fitted["model"]["kind"] == "linear":
        matrix = core.apply_prep(_sample(store, run, BACKGROUND_ROWS), fitted["prep"])[0]
        return {"average_row": matrix.mean(axis=0, dtype=np.float64).tolist()}
    if _estimated(fitted):
        rows = _sample(store, run, OLDER_ROWS) if older else _typical(store, run, fitted)
        rows = rows.select(fitted["spec"]["features"])
        numbers = [c.to_physical() if c.dtype.is_temporal() else c for c in rows]
        return {"average_row": None, "rows": {c.name: c.to_list() for c in numbers}}
    return {"average_row": None}


def _typical(store: Store, run: dict, fitted: dict) -> pl.DataFrame:
    """Real training rows that together are like all of them.

    Each column that is "not known yet" takes its value from these rows, so a lopsided handful moves every reason. Of
    many random draws, the one counts whose averages, spreads, labels, blanks and answers lie closest to those of all
    rows. In each draw, a group of the split has its share of the rows, to within one, and so has a row with a large
    weight, which can then stand here more than once."""
    features, group = fitted["spec"]["features"], get_split(store, run["split"])["settings"].get("group")
    more = [group] if group and group in _dev(store, run).collect_schema() else []
    rows = _sample(store, run, TYPICAL_AMONG, list(dict.fromkeys([*features, *more])))
    weight = _weights(rows, fitted["spec"])
    if weight is None and rows.height <= TYPICAL_ROWS:
        return rows
    share = np.full(rows.height, 1 / rows.height) if weight is None else weight / weight.sum()
    owner = np.zeros(rows.height, dtype=int)
    if more:
        owner = np.unique(rows[group].cast(pl.String).fill_null("").to_numpy(), return_inverse=True)[1]
    answers = _totals(fitted, core.predict_pipeline(fitted, rows.select(features))[0])
    parts = [_facts(rows[name], share) / np.sqrt(len(features)) for name in features]
    parts.append(_scaled(answers, share))
    rng = np.random.default_rng([run["spec"]["seed"], 58])
    best, nearest = None, np.inf
    for _ in range(TYPICAL_DRAWS):
        # All rows stand in line, group after group, each as long as its share. Every fiftieth part of the line, the
        # row that stands there is taken.
        line = np.lexsort((rng.random(rows.height), rng.permutation(owner.max() + 1)[owner]))
        ends = np.cumsum(share[line])
        at = (rng.random() + np.arange(TYPICAL_ROWS)) / TYPICAL_ROWS
        chosen = line[np.searchsorted(ends / ends[-1], at, side="right")]
        gap = sum(float((part[chosen].mean(axis=0) ** 2).mean()) for part in parts)
        if (gap := round(gap, 9)) < nearest:  # further digits depend on the computer
            best, nearest = chosen, gap
    return rows[np.sort(best).tolist()]


def _scaled(values: np.ndarray, share: np.ndarray) -> np.ndarray:
    """Columns with the average 0 and the spread 1 over all rows. A column with one value says nothing."""
    values = values - share @ values
    spread = np.sqrt(share @ values**2)
    return values / np.where(spread > 1e-12, spread, np.inf)


def _facts(column: pl.Series, share: np.ndarray) -> np.ndarray:
    """What makes some values of a column like all of them, as numbers whose average is 0 over all rows."""
    blank = column.is_null().to_numpy()
    if core._is_numeric(column.dtype) or column.dtype.is_temporal():
        value = np.array(core._as_float(column), dtype=np.float64)
        blank = blank | ~np.isfinite(value)
        known = share * ~blank
        value[blank] = known @ np.where(blank, 0.0, value) / known.sum() if known.any() else 0.0
        value = _scaled(value[:, None], share)
        return np.hstack([value, _scaled(value**2, share), _scaled(blank[:, None].astype(float), share)])
    text = column.cast(pl.String).fill_null("")
    length = text.str.len_chars().to_numpy().astype(float)
    common = (
        text.filter(pl.Series(~blank)).value_counts().sort(["count", text.name], descending=[True, False])
    )
    signs = [text.to_numpy() == label for label in common[text.name].head(MAX_LABELS)]
    return _scaled(np.column_stack([length, blank, *signs]).astype(float), share)


def _center(store: Store, run: dict, scorer: Scorer) -> dict:
    if (scorer.folder / CENTER).is_file():
        return _stored_center(scorer)
    return background(store, run["split"], scorer.fitted, older=True)  # a run from before it was kept


def _stored_center(scorer: Scorer) -> dict:
    if scorer.fitted["model"]["kind"] != "linear" and not _estimated(scorer.fitted):
        return {"average_row": None}
    path = scorer.folder / CENTER
    if not path.is_file():
        raise PipelineError(
            "This model is from before models carried what an explanation needs. Train it again, or "
            "register its run again and use the new version.",
            "not_explainable",
        )
    return read_json(path)


def _story(scorer: Scorer, frame: pl.DataFrame, why: Explained, i: int, outcome: str | None) -> dict:
    """One row: where it starts, each column's push, and where it ends."""
    fitted, spec = scorer.fitted, scorer.spec
    if core.is_multiclass(spec) and outcome is None:
        outcome = spec["classes"][int(core.chosen_class(why.predicted[i : i + 1], spec["threshold"])[0])]
    at = _class_at(fitted, outcome)
    pushes, start = why.pushes[i, at], float(why.start[at])
    values = tables.json_rows(frame[i].select(spec["features"]))[0]
    parts = [
        {"feature": name, "value": values[name], "contribution": float(push)}
        for name, push in zip(spec["features"], pushes, strict=True)
    ]
    parts.sort(key=lambda p: -abs(p["contribution"]))
    curve = {}
    if core.is_survival(spec) and not core.no_chances(spec):
        times, share = spec["times"], why.predicted[i, 1:].tolist()
        curve = {"curve": {"at": times[0], "chance": 1 - share[0], "times": times[1:], "share": share[1:]}}
    return {
        **curve,
        "outcome": _outcome(spec, outcome),
        "scale": _scale(scorer.fitted),
        "start": start,
        "total": start + float(pushes.sum()),
        "start_prediction": float(_answers(scorer.fitted, why.start)[at]),
        "prediction": float(_chances(fitted, why, at)[i]),
        "contributions": parts,
    }


def _risk(predicted: np.ndarray) -> np.ndarray:
    """For survival: how many times as fast it happens as for the average row."""
    return np.exp(np.minimum(predicted[:, 0], 700))


def _chances(fitted: dict, why: Explained, at: int) -> np.ndarray:
    """The predictions of the explained class, or simply the predictions."""
    if core.is_survival(fitted["spec"]):
        return _risk(why.predicted)
    return why.predicted[:, fitted["model"]["seen"][at]] if why.predicted.ndim > 1 else why.predicted


def _outcome(spec: dict, outcome: str | None) -> str | None:
    return outcome if core.is_multiclass(spec) else _names(spec)[1] if spec["classes"] else None


def _ids(frame: pl.DataFrame, spec: dict) -> list:
    key = spec["id"]
    return [r[key] for r in tables.json_rows(frame.select(key))] if key else [None] * frame.height


def _answers(fitted: dict, totals: np.ndarray) -> np.ndarray:
    """From the scale the model adds up on to chances or values of the target."""
    spec = fitted["spec"]
    if _scale(fitted) == "chance":
        return totals
    if core.is_multiclass(spec):
        shares = np.exp(totals - totals.max(axis=-1, keepdims=True))
        return shares / shares.sum(axis=-1, keepdims=True)
    if spec["classes"]:
        return 1 / (1 + np.exp(-totals))
    if _scale(fitted) == "risk":
        return np.exp(np.minimum(totals, 700))
    if target := fitted["model"].get("target"):  # its correction is part of where every row starts
        return core.from_scale(totals, target)
    return np.exp(totals) if core.adds_on_log(fitted) else core.decode(totals, spec)


def _scale(fitted: dict) -> str:
    spec = fitted["spec"]
    if spec["classes"]:
        forest = fitted["model"]["kind"] == "random_forest"
        if forest and not core.is_multiclass(spec) and not _estimated(fitted):
            return "chance"
        return "score" if core.is_multiclass(spec) else "log-odds"
    if core.is_survival(spec):
        return "risk"
    learned = (fitted["model"].get("target") or {}).get("scale")
    if learned in ("both_sides", "share"):
        return learned
    return "log" if learned == "log" or spec["log_target"] or core.adds_on_log(fitted) else "target"


def _names(spec: dict) -> list[str]:
    return spec["labels"] or spec["classes"]


def _actual(rows: pl.DataFrame, spec: dict) -> str | float:
    """The real outcome of the first row, spelled as in the file."""
    if core.is_survival(spec):
        time, happened = core.real_values(rows[:1], {**spec, "within": None})[0, :2]
        return f"{'after' if happened else 'not yet at'} {time:.12g}"
    value = rows[spec["target"]].cast(pl.String if spec["classes"] else pl.Float64)[0]
    return _names(spec)[spec["classes"].index(value)] if spec["classes"] else value


def _held_out(store: Store, run: dict, row: int, outcome: str | None) -> float | None:
    """What the model said about this row while the row was not used for training."""
    oof = store_files.scan(store.path / "runs" / run["id"] / "oof")
    spec = run["spec"]
    many = core.is_multiclass(spec)
    column = core.probability_columns(spec)[spec["classes"].index(outcome)] if many else "predicted"
    found = oof.filter(pl.col(ROW) == row).select(column).collect()
    if core.is_survival(spec) and found.height:
        return float(np.exp(min(found.item(), 700)))
    return found.item() if found.height else None
