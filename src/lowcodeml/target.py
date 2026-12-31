"""The target as numbers: what it looks like on another scale, and when learning it there may help."""

from __future__ import annotations

from typing import Any

import numpy as np
import polars as pl

from . import data as tables
from . import portable as core
from . import store_files
from .features import histogram
from .portable import PipelineError
from .project import Store

TRIED = "target.scale"  # as it is written in a grid or a search, beside `prep.name`
LONG_TAIL = 2  # skewness from which another scale is worth a try
MANY_ZEROS = 0.2  # the share of zeros from which a goal for counts or amounts fits better


def asked_scales(asked: Any, metric: str, tried: list | None = None) -> list[dict]:
    """Each scale to try, as {scale, answer}. The answer is never searched, because it says what the numbers mean."""
    base = {"scale": asked} if isinstance(asked, str) else dict(asked or {})
    core.check_target_scale(base, metric)
    answer = base.get("answer") or ("average" if metric in ("rmse", "r2") else "middle")
    out = []
    for scale in tried or [base.get("scale") or "none"]:
        core.check_target_scale({"scale": scale}, metric)
        out.append({"scale": scale, "answer": "middle" if scale == "lists" else answer})
    return out


def on_scale(spec: dict, wanted: dict | None, chosen: bool = False) -> dict:
    """The settings of a trial with its scale, where that changes anything. `chosen`: the answer was asked for."""
    spec = {k: v for k, v in spec.items() if k != "target_scale"}
    if not wanted or spec["model"] == "baseline":
        return spec
    whole = {**spec, "target_scale": wanted}
    core.check_scaled_goal(whole, chosen)
    if core.goal_of(spec)[0] == "quantile":
        whole["target_scale"] = wanted = {**wanted, "answer": "middle"}
    if wanted["scale"] == "none" and (wanted["answer"] == "middle" or not core.near_the_middle(spec)):
        return spec
    return whole


def scale_of(spec: dict) -> str:
    return (spec.get("target_scale") or {}).get("scale", "none")


def look(store: Store, split_id: str | None = None) -> dict:
    """The target of the rows to learn from, as it is and on each scale that fits, with a word on whether one may help."""
    from . import training

    split = training.get_split(store, split_id)
    if store.manifest()["task"] != "regression":
        raise PipelineError("Only a target of numbers can be learned on another scale.", "usage")
    name = split["target"]
    lf = store_files.scan(tables.split_file(store, split["id"], "dev"))
    y = lf.select(pl.col(name).cast(pl.Float64)).collect()[name].to_numpy()
    return {"target": name, "rows": len(y), "as_it_is": histogram(y), **about(y, name)}


def about(y: np.ndarray, name: str) -> dict:
    skew, zeros, scales = core.skewness(y), float((y == 0).mean()), {}
    for scale in (s for s in core.SCALES[1:] if s != "lists"):  # that one needs to know the lists
        if why := core.misfits(y, scale):
            scales[scale] = {"fits": False, "why": why}
            continue
        after = core.to_scale(y, core.learn_scale(y, scale))
        scales[scale] = {"fits": True, "skewness": core.skewness(after), "after": histogram(after)}
    middle, average = float(np.median(y)), float(y.mean())
    logged = scales["log"]
    helps = logged["fits"] and skew > LONG_TAIL and abs(logged["skewness"]) <= skew / 2
    words = None
    if helps:
        words = f"{name} has a long tail: half are under {_say(middle)}, the average is {_say(average)}."
    elif zeros >= MANY_ZEROS and y.min() >= 0:
        words = (
            f"{zeros:.0%} of the values of {name} are 0. A goal for amounts or counts (tweedie or poisson) usually does "
            "better there than another scale."
        )
    return {
        "middle": middle,
        "average": average,
        "skewness": skew,
        "zeros": zeros,
        "suggested": "log" if helps else None,
        "words": words,
        "scales": scales,
    }


def _say(value: float) -> str:
    return f"{value:,.3g}" if abs(value) < 1000 else f"{value:,.0f}"


def words(spec: dict, learned: dict | None) -> str | None:
    """What a finished model did with its target, for the notes of the run, the report and the card."""
    if not learned:
        return None
    if learned["scale"] == "lists":
        return (
            f"Learned only how {spec['target']} differs within each {' and '.join(core.as_names(spec['within']))}. The "
            "answers are as if every list were an average one: read their order, not their size."
        )
    name, shift = spec["target"], learned["shift"]
    how = {
        "none": f"Learned {name} as it is",
        "log": f"Learned the logarithm of {name}",
        "both_sides": f"Learned {name} on a scale for both sides of 0, with {_say(learned.get('unit', 1.0))} as its unit",
        "share": f"Learned {name} as a share between 0 and 1",
    }[learned["scale"]]
    if learned["answer"] == "middle":
        return f"{how}. The answers stand for the middle, so half of the real values are above, and sums come out too low."
    by = {"none": f"{shift:+,.4g}", "log": f"times {np.exp(shift):,.4g}"}.get(
        learned["scale"], "a small step"
    )
    return (
        f"{how}. The answers stand for the average, corrected by {by}, which was learned from training rows the "
        "model had not seen."
    )


def advice(y: np.ndarray, spec: dict, tried: list[dict]) -> str | None:
    """A note for a run that learned a target with a long tail as it is, if a logarithm may help."""
    if spec["log_target"] or any(t["scale"] != "none" for t in tried) or spec["model"] in ("baseline", "glm"):
        return None
    params = [spec["params"].get(k) for k in spec["params"] if k.split(".")[-1] == "objective"]
    if {core.goal_of(spec)[0], *params} & {"percentage", *core.LOG_OBJECTIVES}:
        return None
    found = about(y, spec["target"])
    if not found["suggested"]:
        return None
    return f"{found['words']} Learning its logarithm often helps: try both with target.scale=none,log."
