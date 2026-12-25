"""Why a finished model gives its answers: one row at a time (SHAP), and one column at a time.

Everything is computed on request from the stored model, so older runs can be explained too. Locked test
rows are never read.
"""

from __future__ import annotations

from typing import Any

import numpy as np
import polars as pl

from . import data as tables
from . import patterns
from . import portable as core
from .portable import ROW, PipelineError
from .project import Store
from .scoring import Scorer
from .training import get_model_run, get_run, raw_inputs

BACKGROUND_ROWS = 20_000  # rows behind the average that linear models are compared with
MAX_LABELS = 15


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
    if (known := get_run(store, run_id))["task"] in core.PATTERN_TASKS:
        return _explain_pattern(store, known, id, row, table)
    run, scorer = _open(store, run_id)
    fitted, spec = scorer.fitted, scorer.spec
    if (id is None) == (row is None):
        raise PipelineError("Give either the id of the row or its number.", "usage")
    if id is not None and not spec["id"]:
        raise PipelineError("This run has no id column. Give the row number instead.", "usage")
    own = table in (None, run["table"])
    found = _find_own(store, run, id, row) if own else _find_other(store, scorer, table, id, row)

    x, unseen = core.apply_prep(found, fitted["prep"])
    predicted = core.predict_pipeline(fitted, found)[0]
    many = core.is_multiclass(spec)
    predicted = predicted[0] if many else predicted
    if many and outcome is None:
        outcome = spec["classes"][int(predicted.argmax())]
    at = _class_at(fitted, outcome)
    every = _contributions(store, run, fitted, x)
    parts_of, start = every[at, :-1], float(every[at, -1])
    prediction = float(predicted[fitted["model"]["seen"][at] if many else 0])
    if not np.isclose(_answers(spec, every.sum(axis=1))[at], prediction, rtol=1e-3, atol=1e-6):
        raise PipelineError(
            "The parts do not add up to the prediction. The model file is damaged.", "integrity"
        )

    values = tables.json_rows(found.select(spec["features"]))[0]
    parts, place = [], 0
    for state in fitted["prep"]:  # a column can become several matrix columns; their pushes add up
        width = len(core.prep_names([state]))
        name = state["name"]
        push = float(parts_of[place : place + width].sum())
        parts.append({"feature": name, "value": values[name], "contribution": push})
        place += width
    parts.sort(key=lambda p: -abs(p["contribution"]))
    return {
        "run": run["id"],
        "table": table or run["table"],
        "row": int(found[ROW][0]) + 1,
        "id": tables.json_rows(found.select(spec["id"]))[0][spec["id"]] if spec["id"] else None,
        "outcome": outcome if many else _names(spec)[1] if spec["classes"] else None,
        "scale": _scale(spec),
        "start": start,
        "total": start + float(parts_of.sum()),
        "start_prediction": float(_answers(spec, every[:, -1])[at]),
        "prediction": prediction,
        "actual": _actual(found, spec) if own else None,
        "held_out": _held_out(store, run, int(found[ROW][0]), outcome) if own else None,
        "contributions": parts,
        "notes": [f"{c}: this label was never seen in training." for c in unseen],
    }


def _explain_pattern(
    store: Store, run: dict, id: str | int | None, row: int | None, table: str | None
) -> dict:
    """Why a row is unusual. For groups, the profile of the group is the explanation."""
    if run["task"] == "clustering":
        raise PipelineError(
            "Only unusual rows are explained one by one. For groups, read their profile.", "usage"
        )
    scorer = Scorer(store.path / "runs" / run["id"], f"run {run['id']}")
    if (id is None) == (row is None):
        raise PipelineError("Give either the id of the row or its number.", "usage")
    if id is not None and not scorer.spec["id"]:
        raise PipelineError("This run has no id column. Give the row number instead.", "usage")
    if table not in (None, run["table"]):
        return patterns.explain_unusual(run, scorer.fitted, _find_other(store, scorer, table, id, row), table)
    rows = patterns.learned_rows(store, run)[ROW]
    if id is None:
        rows = rows.filter(rows == row - 1)
    found = scorer.frame(raw_inputs(store, run, scorer.spec["inputs"], rows).lazy())
    if id is not None:
        found = found.filter(pl.col(scorer.spec["id"]).cast(pl.String) == str(id).strip())
    found = _single(found, id, row, f" among the rows run {run['id']} learned from")
    return patterns.explain_unusual(run, scorer.fitted, found, run["table"])


def largest_errors(store: Store, run_id: str | int, limit: int = 10) -> list[dict]:
    """Validation rows the model got most wrong while they were held out: the first ones worth explaining."""
    run = get_model_run(store, run_id)
    spec = run["spec"]
    folder = store.path / "runs" / run["id"]
    oof = pl.scan_parquet(folder / "oof.parquet", glob=False)
    many = core.is_multiclass(spec)
    if many:  # the further the chance of the real class is from 1, the larger the error
        columns = zip(spec["classes"], core.probability_columns(spec), strict=True)
        chance = pl.coalesce(pl.when(pl.col("actual") == c).then(pl.col(name)) for c, name in columns)
        gap = 1 - chance
    else:
        gap = (pl.col("actual") - pl.col("predicted")).abs()
    worst = oof.with_columns(gap.alias("gap")).sort(["gap", ROW], descending=[True, False]).head(limit)
    columns = [ROW, spec["target"], *([spec["id"]] if spec["id"] else [])]
    joined = worst.collect().join(_dev(store, run).select(columns).collect(), on=ROW, how="left")
    joined = joined.sort(["gap", ROW], descending=[True, False])
    ids = tables.json_rows(joined.select(spec["id"])) if spec["id"] else [{}] * joined.height
    return [
        {
            "row": joined[ROW][i] + 1,
            "id": ids[i].get(spec["id"]),
            "actual": _actual(joined[i], spec),
            "predicted": joined["predicted"][i],
            **({"chance": 1 - joined["gap"][i]} if many else {}),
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

    With three or more classes, `outcome` names the class whose chance is followed.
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
        return answers[:, at] if many else answers

    sample = _sample(store, run, rows)
    present = sample[column].drop_nulls()
    if present.is_empty():
        raise PipelineError(f"'{column}' has no values in these rows.")
    dtype = present.dtype
    kind = "date" if dtype.is_temporal() else "number" if dtype.is_numeric() else "label"
    if kind == "label":
        counts = present.value_counts(name="rows").sort(["rows", column], descending=[True, False])
        chosen, counted = counts[column].head(MAX_LABELS), counts["rows"].to_list()
    else:
        chosen, counted = _grid(present, points), None

    def average(value: Any) -> float:
        same = sample.with_columns(pl.lit(value, dtype=dtype).alias(column))
        return float(predict(same).mean())

    shown = [r[column] for r in tables.json_rows(chosen.to_frame(column))]
    line = [
        {"value": s, "prediction": average(v), **({"rows": counted[i]} if counted else {})}
        for i, (s, v) in enumerate(zip(shown, chosen, strict=True))
    ]
    usual = predict(sample)
    return {
        "run": run["id"],
        "column": column,
        "kind": kind,
        "outcome": outcome if many else _names(spec)[1] if spec["classes"] else None,
        "points": line,
        "missing": average(None) if sample[column].null_count() else None,
        "average": float(usual.mean()),
        "usual_range": np.quantile(usual, [0.1, 0.9]).tolist(),
        "rows": sample.height,
        "labels_left_out": counts.height - len(chosen) if kind == "label" else 0,
    }


def _grid(present: pl.Series, points: int) -> pl.Series:
    """Every value when there are few, otherwise real values from the 5th to the 95th percentile."""
    values = present.unique().sort()
    if values.len() <= 12:
        return values
    ordered = present.sort()
    places = np.round(np.linspace(0.05, 0.95, points) * (ordered.len() - 1)).astype(int)
    return ordered[places.tolist()].unique().sort()


# ---- shared


def _open(store: Store, run_id: str | int) -> tuple[dict, Scorer]:
    run = get_model_run(store, run_id)
    scorer = Scorer(store.path / "runs" / run["id"], f"run {run['id']}")
    if run["model"] == "baseline" or not core.prep_names(scorer.fitted["prep"]):
        raise PipelineError("This model gives every row the same answer, so there is nothing to explain.")
    return run, scorer


def _dev(store: Store, run: dict) -> pl.LazyFrame:
    return pl.scan_parquet(store.path / "splits" / run["split"] / "dev.parquet", glob=False)


def _sample(store: Store, run: dict, rows: int) -> pl.DataFrame:
    """The same random development rows each time."""
    dev = _dev(store, run).select(ROW, *run["spec"]["features"])
    numbers = dev.select(ROW).collect()[ROW]
    if numbers.len() > rows:
        rng = np.random.default_rng(run["spec"]["seed"])
        numbers = numbers[np.sort(rng.choice(numbers.len(), rows, replace=False)).tolist()]
        dev = dev.join(numbers.to_frame().lazy(), on=ROW, how="semi")
    return dev.sort(ROW).collect(engine="streaming")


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
    spec, lf = scorer.spec, tables.source_scan(store, table)
    schema = lf.collect_schema()
    core.require_columns(schema, spec["inputs"])
    key = spec["id"]
    if id is None:
        lf = lf.filter(pl.col(ROW) == row - 1)
    elif key in spec["inputs"]:
        typed = core.cast_expr(key, spec["inputs"][key], schema[key])
        lf = lf.filter(typed.cast(pl.String) == str(id).strip())
    found = scorer.frame(lf)
    if id is not None:  # the id can also be made by a table step
        found = found.filter(pl.col(key).cast(pl.String) == str(id).strip())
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


def _contributions(store: Store, run: dict, fitted: dict, x: np.ndarray) -> np.ndarray:
    """SHAP values of one row: a line per class, a value per matrix column, and the starting point last.

    They are on the scale the model adds up on: log-odds for two classes, the (logged) target for numbers.
    Three or more classes have a score each, measured from the average of all classes, because only the
    differences between scores decide the chances. Trees use the values their library computes
    (path-dependent TreeSHAP). For a linear model a value is the weight times the distance from the
    average row.
    """
    model = fitted["model"]
    if model["kind"] == "linear":
        usual = core.apply_prep(_sample(store, run, BACKGROUND_ROWS), fitted["prep"])[0]
        center, weights = usual.mean(axis=0, dtype=np.float64), np.atleast_2d(model["coef"])
        start = np.atleast_1d(model["intercept"]) + weights @ center
        out = np.column_stack([weights * (x[0] - center), start])
    else:
        booster = core.load_booster(model, x.shape[1])
        if model["kind"] == "lightgbm":
            raw = booster.predict(x, pred_contrib=True)
        else:
            raw = booster.predict(core.xgb_matrix(model, x), pred_contribs=True)
        out = np.asarray(raw, dtype=np.float64).reshape(-1, x.shape[1] + 1)
    return out - out.mean(axis=0) if len(out) > 1 else out


def _answers(spec: dict, totals: np.ndarray) -> np.ndarray:
    """From the scale the model adds up on to chances or values of the target."""
    if core.is_multiclass(spec):
        shares = np.exp(totals - totals.max())
        return shares / shares.sum()
    return 1 / (1 + np.exp(-totals)) if spec["classes"] else core.decode(totals, spec)


def _scale(spec: dict) -> str:
    if spec["classes"]:
        return "score" if core.is_multiclass(spec) else "log-odds"
    return "log" if spec["log_target"] else "target"


def _names(spec: dict) -> list[str]:
    return spec["labels"] or spec["classes"]


def _actual(rows: pl.DataFrame, spec: dict) -> str | float:
    """The real outcome of the first row, spelled as in the file."""
    value = rows[spec["target"]].cast(pl.String if spec["classes"] else pl.Float64)[0]
    return _names(spec)[spec["classes"].index(value)] if spec["classes"] else value


def _held_out(store: Store, run: dict, row: int, outcome: str | None) -> float | None:
    """What the model said about this row while the row was not used for training."""
    oof = pl.scan_parquet(store.path / "runs" / run["id"] / "oof.parquet", glob=False)
    spec = run["spec"]
    many = core.is_multiclass(spec)
    column = core.probability_columns(spec)[spec["classes"].index(outcome)] if many else "predicted"
    found = oof.filter(pl.col(ROW) == row).select(column).collect()
    return found.item() if found.height else None
