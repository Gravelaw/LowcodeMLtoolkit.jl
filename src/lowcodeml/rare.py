"""An outcome that few rows have: how many rows somebody can look at decides from which chance the answer is yes."""

from __future__ import annotations

import re
from typing import Any

import numpy as np

from . import portable as core
from . import scores
from .portable import PipelineError
from .project import Store

RARE = 0.05  # below this share an outcome is called rare
FEW = 20  # with fewer rows of yes, the curves jump with every row
SWINGS = 50  # and below this, so do the scores
POINTS = 200
USUAL_SHARE = 0.01


def share_of(handle: float | str) -> float:
    """The share of rows that can be handled, from 0.02, "2%" or "20/1000"."""
    said = str(handle).strip().replace(" ", "").replace(",", "")
    try:
        if found := re.fullmatch(r"([\d.]+)/([\d.]+)", said):
            share = float(found[1]) / float(found[2])
        else:
            share = float(said[:-1]) / 100 if said.endswith("%") else float(said)
    except (ValueError, ZeroDivisionError):
        share = np.nan
    if not 0 < share < 1:
        raise PipelineError(
            f"'{handle}' is not a share of the rows. Write how many you can handle out of how many, such as 20/1000."
        )
    return share


def limit_for(predicted: np.ndarray, share: float, weight: np.ndarray | None = None) -> float:
    """The chance from which the answer is yes, so that at most this share of the rows gets it. Rows with the same
    chance are handled together or not at all. With `weight`, it is a share of what the rows stand for."""
    if weight is not None:
        order = np.argsort(-predicted, kind="stable")
        down, much = predicted[order], np.cumsum(weight[order]) / weight.sum()
        ends = np.flatnonzero(np.append(down[1:] != down[:-1], True))
        fits = ends[much[ends] <= share + 1e-9]
        return float(down[fits[-1]]) if len(fits) else float(np.nextafter(down[0], np.inf))
    count = int(np.floor(share * len(predicted) + 1e-9))
    down = np.sort(predicted)[::-1]
    if 0 < count < len(down) and down[count] == down[count - 1]:
        count = int(np.searchsorted(-down, -down[count]))  # those with a higher chance
    if count == 0:  # above every chance, so nobody
        return float(np.nextafter(down[0], np.inf))
    return float(down[count - 1])


def counts(
    actual: np.ndarray, predicted: np.ndarray, threshold: float, weight: np.ndarray | None = None
) -> dict[str, Any]:
    """How many rows get yes, and how many rightly. With `weight`, the shares are of what the rows stand for."""
    said, yes = predicted >= threshold, actual == 1
    called, found = int(said.sum()), int((said & yes).sum())
    out = {
        "threshold": float(threshold),
        "rows": len(actual),
        "yes": int(yes.sum()),
        "called": called,
        "found": found,
        "false": called - found,
        "share": called / len(actual),
    }
    if weight is None:
        return out
    caught = float(weight[said & yes].sum() / max(weight[yes].sum(), 1e-300))
    return {**out, "share": float(weight[said].sum() / weight.sum()), "caught": caught, "weighted": True}


def curve(
    actual: np.ndarray, predicted: np.ndarray, threshold: float, weight: np.ndarray | None = None
) -> dict[str, list]:
    """What would be handled and found at up to 200 limits, closest together where few rows are handled. The limit of
    the run is one of them."""
    order = np.argsort(-predicted, kind="stable")
    down, found = predicted[order], np.cumsum(actual[order] == 1)
    ends = np.flatnonzero(np.append(down[1:] != down[:-1], True))  # the last row of each chance
    if len(ends) > POINTS - 1:
        near = np.geomspace(1, len(ends), POINTS // 2) - 1
        even = np.linspace(0, len(ends) - 1, POINTS - 1 - POINTS // 2)
        ends = ends[np.unique(np.concatenate([near, even]).round().astype(int))]
    if used := int((predicted >= threshold).sum()):
        ends = np.unique(np.append(ends, used - 1))
    out = {"threshold": down[ends].tolist(), "called": (ends + 1).tolist(), "found": found[ends].tolist()}
    if weight is None:
        return out
    much, right = weight[order], weight[order] * (actual[order] == 1)
    called, caught = np.cumsum(much)[ends], np.cumsum(right)[ends]
    out |= {"handled": (called / much.sum()).tolist(), "caught": (caught / right.sum()).tolist()}
    return {**out, "right": (caught / called).tolist()}


def rare_words(rows: dict[str, int]) -> str | None:
    """What to know about an outcome that few rows have, from the rows of each outcome. None: no one is rare."""
    total = sum(rows.values())
    label = min(rows, key=rows.get)
    if not 0 < rows[label] < RARE * total:
        return None
    common = max(rows, key=rows.get)
    return (
        f"'{label}' is rare: {rows[label]:,} of {total:,} rows to learn from ({rows[label] / total:.1%}). Always "
        f"saying '{common}' is right for {rows[common] / total:.1%}, so accuracy says little."
    )


def words(at: dict[str, Any], label: str) -> str:
    return (
        f"You would handle {at['called']:,} of {at['rows']:,} rows, find {at['found']:,} of the {at['yes']:,} with "
        f"{label}, and {at['false']:,} would be false alarms."
        + (
            f" By weight, that is {at['share']:.1%} of all and {at['caught']:.1%} of {label}."
            if "weighted" in at
            else ""
        )
    )


def limit(
    store: Store, run_id: str | int, handle: float | str | None = None, threshold: float | None = None
) -> dict:
    """What a limit would do on the validation rows of a run: how many rows get yes, and how many of those are right.

    `handle` says how many rows can be looked at, `threshold` names the chance itself. Left out, it is the share that
    was chosen in the training, or 1%. The run does not change: train again to use another limit."""
    from .training import get_model_run

    run = get_model_run(store, run_id)
    spec = run["spec"]
    if spec["task"] != "classification" or core.is_multiclass(spec):
        raise PipelineError("Only models that answer yes or no have a limit.", "usage")
    if handle is not None and threshold is not None:
        raise PipelineError("Give either the rows you can handle or the chance, not both.", "usage")
    if threshold is not None and not 0 < threshold < 1:
        raise PipelineError("The chance must be between 0 and 1.")
    actual, predicted, _, weight = scores.held_out(store, run)
    share = None
    if threshold is None:
        share = share_of(handle if handle is not None else spec.get("handle") or USUAL_SHARE)
        if share * len(actual) < 1:
            raise PipelineError(f"That is less than one of the {len(actual):,} validation rows.")
        threshold = limit_for(predicted, share, weight)
    out = {"run": run["id"], "asked": share, **counts(actual, predicted, threshold, weight)}
    notes = ["Counted on validation rows, which the model had not seen."]
    if out["yes"] < FEW:
        notes.append(f"Only {out['yes']} of them have the outcome, so these numbers are rough.")
    return {**out, "words": words(out, yes_label(spec)), "notes": notes}


def yes_label(spec: dict) -> str:
    return f'"{(spec.get("labels") or spec["classes"])[1]}"'


def all_the_same(run: dict) -> tuple[bool, str] | None:
    """Whether a model gives nearly all rows the same answer, with the reason. None: there is no yes and no, or
    only the order within lists counts."""
    if run.get("metric") in core.LIST_SCORES or not (found := (run.get("curves") or {}).get("confusion")):
        return None
    called = found["true_positive"] + found["false_positive"]
    yes = found["true_positive"] + found["false_negative"]
    rows = called + found["true_negative"] + found["false_negative"]
    label = yes_label(run["spec"])
    said = f"{called:,} of {rows:,} validation rows are answered with {label}, and {yes:,} really are."
    wanted = run.get("threshold_rule") == "handle"
    if much := run["curves"].get("confusion_by_weight"):  # a sample can hold far more of one outcome
        called, rows = much["true_positive"] + much["false_positive"], 1
        yes = much["true_positive"] + much["false_negative"]
    same = called > 0.99 * rows or (called < yes / 4 and not wanted) or not called
    return same, said + (" Choose from which chance the answer is yes, and train again." if same else "")
