"""Would more rows help? The run learns again from an eighth, a quarter and half of its rows.

Every fold is scored on the same left-out rows each time, so the scores differ only by the rows that the model learned
from. What the last doubling brought says what the next one can bring: with ever more rows a model gains less and less
from each doubling. Small parts are drawn twice, without a row in both draws, because one draw alone can be lucky.

With a split by time the newest rows are kept, so the question becomes whether the older ones help. With a split by
group whole groups are kept. The locked test rows are never opened. The result is kept beside the runs, in `more_rows/`.
"""

from __future__ import annotations

from typing import Any

import numpy as np
import polars as pl

from . import data, scores, store_files, training
from . import portable as core
from .portable import FOLD, PipelineError
from .project import Progress, Store, now, read_json, silent, write_json
from .words import num

PARTS = (1 / 8, 1 / 4, 1 / 2)
LEAST = 30  # rows to learn from
OUTCOMES = 5  # rows of each outcome to learn from
SMALL = 0.05  # of the lead over the simple guess: a gain below it is not worth collecting rows for
HEADINGS = {
    "helps": "More rows would probably help",
    "may": "More rows may help",
    "hardly": "More rows would hardly help",
    "older_hurt": "The older rows make it worse",
    "unclear": "It is not clear whether more rows would help",
    "few": "Too few rows to tell",
}


def more_rows(
    store: Store, run_id: str | int, seed: int = 42, again: bool = False, progress: Progress = silent
) -> dict:
    """Learn from parts of the rows and compare, and keep what was found."""
    run = training.get_model_run(store, run_id)
    if run["task"] == "forecasting":
        raise PipelineError(
            "A forecast learns from the whole history of each series. To see whether a longer one helps, train it on "
            "a table with fewer years.",
            "usage",
        )
    if run["model"] == "baseline":
        raise PipelineError("The simple guess learns nothing from more rows.", "usage")
    asked = {"seed": seed}
    if not again and (old := kept(store, run["id"])) and old["asked"] == asked:
        return old
    split, spec = training.get_split(store, run["split"]), run["spec"]
    how, metric = split["settings"], run["metric"]
    df = store_files.read(data.split_file(store, run["split"], "dev"))
    masks = core.fold_masks(df[FOLD].to_numpy(), spec["split"])
    units, newest = _units(df, how)
    own = scores.scorers(store, spec, run["id"])
    actual, weight = core.real_values(df, {**spec, "log_target": False}), core.row_weights(df, spec)
    plan = [
        (part, _draws(df, masks, part, units, newest, seed, actual if spec["classes"] else None))
        for part in PARTS
    ]
    plan = [(part, draws) for part, draws in plan if draws]
    steps, work, done = [], sum(part * len(draws) for part, draws in plan), 0.0
    for part, draws in plan:
        found = []
        for draw in draws:
            here = []
            for number, (keep, (_, valid)) in enumerate(zip(draw, masks, strict=True)):
                progress(
                    f"Learning from {_share(part)} of the rows, fold {number + 1} of {len(masks)}",
                    0.98 * (done + part * number / len(masks)) / work,
                )
                rows = np.flatnonzero(keep | valid)
                said = core.fit_fold(df[rows], spec, number)["answers"]
                order = np.flatnonzero(valid)
                much = None if weight is None else weight[order]
                asks = {"own": own, "times": spec.get("times"), "weight": much}
                here.append(
                    core.score_metrics(actual[order], said, spec["task"], spec["threshold"], **asks)[metric]
                )
            found.append(here)
            done += part
        steps.append(_step(part, np.mean([k.sum() for d in draws for k in d]), np.mean(found, axis=0)))
    full = [one[metric] for one in run["folds"]]
    steps.append(_step(1.0, np.mean([t.sum() for t, _ in masks]), np.array(full)))
    out: dict[str, Any] = {
        "run": run["id"],
        "asked": asked,
        "metric": metric,
        "higher_is_better": core.higher_is_better(metric, spec),
        "kept": "newest" if newest is not None else "groups" if units is not None else "random",
        "steps": steps,
        "simple": (run["baseline"].get(metric) or {}).get("mean"),
    }
    out |= _judged(out, spec, how["strategy"])
    out["made"] = now()
    (store.path / "more_rows").mkdir(exist_ok=True)
    write_json(_file(store, run["id"]), out)
    return out


def _file(store: Store, run_id: str) -> Any:
    return store.path / "more_rows" / f"{run_id}.json"


def kept(store: Store, run_id: str | int) -> dict | None:
    """What was found for a run before, if anybody asked."""
    path = _file(store, training.get_run(store, run_id)["id"])
    return read_json(path) if path.is_file() else None


# ---- which rows


def _units(df: pl.DataFrame, how: dict) -> tuple[np.ndarray | None, np.ndarray | None]:
    """What stays together, as a number per row, and for a split by time the moments as numbers in order."""
    if how["strategy"] == "group":
        names = [how["group"]] if isinstance(how["group"], str) else list(how["group"])
        return df.select(pl.struct(names).rank("dense")).to_series().to_numpy().astype(np.int64), None
    if how["strategy"] == "time":
        return None, df[how["time"]].rank("ordinal").fill_null(0).to_numpy()
    return None, None


def _draws(
    df: pl.DataFrame,
    masks: list,
    part: float,
    units: np.ndarray | None,
    newest: np.ndarray | None,
    seed: int,
    outcomes: np.ndarray | None,
) -> list[list[np.ndarray]] | None:
    """The rows to learn from in each fold, for one draw or two. None when a fold would hold too few."""
    many = 1 if newest is not None else 2
    out: list[list[np.ndarray]] = [[] for _ in range(many)]
    rng = np.random.default_rng(seed)
    mark = rng.random(df.height) if units is None else rng.random(int(units.max()) + 1)[units]
    for train, _ in masks:
        for draw in range(many):
            if newest is not None:
                edge = np.quantile(newest[train], 1 - part)
                keep = train & (newest > edge)
            else:
                keep = train & (mark >= draw * part) & (mark < (draw + 1) * part)
            if keep.sum() < LEAST:
                return None
            if outcomes is not None:
                there = np.unique(outcomes[train])
                if min((outcomes[keep] == one).sum() for one in there) < OUTCOMES:
                    return None
            out[draw].append(keep)
    return out


def _step(part: float, rows: float, folds: np.ndarray) -> dict:
    return {
        "share": part,
        "rows": round(float(rows)),
        "mean": float(folds.mean()),
        "sd": float(folds.std(ddof=1)) if len(folds) > 1 else 0.0,
        "folds": [float(v) for v in folds],
    }


# ---- what it means


def _judged(found: dict, spec: dict, strategy: str) -> dict:
    """The verdict from the last doubling: `verdict`, a sentence, and how far the scores are apart."""
    steps, metric = found["steps"], found["metric"]
    if len(steps) < 2 or steps[-2]["share"] != 0.5:
        return {
            "verdict": "few",
            "sentence": f"{HEADINGS['few']}: half of them would leave under {LEAST} rows to learn from, or under "
            f"{OUTCOMES} of one outcome."
            if spec["classes"]
            else f"{HEADINGS['few']}: half of them would leave under {LEAST} rows to learn from.",
        }
    half, whole = steps[-2], steps[-1]
    apart = training._apart(
        [{metric: v} for v in whole["folds"]], [{metric: v} for v in half["folds"]], metric, spec, strategy
    )
    up = found["higher_is_better"]
    gain = lambda v: v if up else -v  # noqa: E731
    mean, simple = whole["mean"], found["simple"]
    lead = None if simple is None else gain(mean - simple)
    small = SMALL * lead if lead and lead > 0 else 0.0
    ends = sorted(gain(v) for v in apart["interval"]) if "interval" in apart else None
    better, of = (int(v) for v in apart["better_folds"].split(" of "))
    here = gain(apart["difference"])
    if ends:
        verdict = "helps" if ends[0] > 0 and here >= small else "hardly" if ends[1] < small else "unclear"
        if verdict == "unclear" and ends[1] < 0 and found["kept"] == "newest":
            verdict = "older_hurt"
        if verdict == "unclear" and better == of and here >= small > 0:
            verdict = "may"
    else:  # by time the folds build on each other, so there is no range: all of them have to agree
        verdict = (
            "helps" if better == of and here >= small > 0 else "hardly" if abs(here) < small else "unclear"
        )
        if verdict == "unclear" and better == 0 and here < -small:
            verdict = "older_hurt"
    return {
        "verdict": verdict,
        "gain": here,
        "apart": apart,
        "sentence": _said(found, verdict, apart, spec),
    }


def _said(found: dict, verdict: str, apart: dict, spec: dict) -> str:
    half, whole = found["steps"][-2:]
    words, short = training.score_words(found["metric"], spec), training.short_number
    word = words[:1].upper() + words[1:]
    which = " newest" if found["kept"] == "newest" else ""
    said = (
        f"{word} was {short(half['mean'])} with {num(half['rows'])}{which} rows to learn from, and "
        f"{short(whole['mean'])} with {num(whole['rows'])}, better in {apart['better_folds']} folds."
    )
    then = {
        "helps": "Twice as many again would bring about as much, or less.",
        "may": "It helped in every fold, but with so few folds that can still be chance.",
        "hardly": "Better columns are more likely to help than more rows of the same kind.",
        "older_hurt": "Things may have changed since. Try a table without the oldest rows.",
        "unclear": "A difference of this size can be chance.",
    }[verdict]
    return f"{HEADINGS[verdict]}. {said} {then}"


def _share(part: float) -> str:
    return {1 / 8: "an eighth", 1 / 4: "a quarter", 1 / 2: "half"}[part]


NOTE = (
    "Every step scores the same left-out rows. This speaks of more rows of the same kind, not of rows from another "
    "place or time."
)


def lines(found: dict) -> list[str]:
    """What was found, as people read it."""
    short = training.short_number
    table = [
        f"  {num(s['rows']):>10} rows  {short(s['mean']):>10} ± {short(s['sd'])}" for s in found["steps"]
    ]
    return [found["sentence"], *table, NOTE]


def finding(store: Store, run: str | int, **options: Any) -> dict:
    """The same in the form the report keeps."""
    found, run = more_rows(store, run, **options), training.get_run(store, run)
    label = scores.name_of(found["metric"])
    return {
        "title": f"Would more rows help run {run['id']}?",
        "table": run["table"],
        "run": run["id"],
        "text": found["sentence"],
        "note": NOTE,
        "columns": [
            {"key": "rows", "label": "Rows to learn from", "num": True},
            {"key": "mean", "label": label, "num": True},
            {"key": "sd", "label": "Between folds ±", "num": True},
        ],
        "rows": [{k: s[k] for k in ("rows", "mean", "sd")} for s in found["steps"]],
        "scope": f"Validation rows of split {run['split'][:8]}",
        "method": run["label"],
    }
