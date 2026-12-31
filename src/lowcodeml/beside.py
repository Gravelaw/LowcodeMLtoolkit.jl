"""Runs that are trained and shown beside another one, so that a change is judged on the same rows and folds."""

from __future__ import annotations

from typing import Any

from . import further, networks, portable_network, training
from . import portable as core
from .portable import PipelineError
from .project import Progress, Store

TREE = "tree"
WEIGHTS = "weights"  # the same model with weights per outcome instead of made-up rows


def check(beside: Any, model: str) -> list[str]:
    """`tree`: a boosted tree with its usual settings. `weights`: the same model with weights per outcome instead of
    made-up rows. Others are the numbers of runs, or saved networks."""
    beside = [beside] if isinstance(beside, str | int) else beside or []
    if not isinstance(beside, list | tuple) or any(
        isinstance(b, bool) or not isinstance(b, str | int) for b in beside
    ):
        raise PipelineError(
            'beside must be a list such as ["tree", "0003", "churn@1"]: a boosted tree with its usual settings, a '
            "run, or a saved network.",
            "usage",
        )
    names = list(dict.fromkeys(str(b) for b in beside))
    drawn = [n for n in names if n not in (TREE, WEIGHTS) and not n.isdigit()]
    if drawn and model != "custom_network":
        raise PipelineError(
            f"'{drawn[0]}' is neither tree nor the number of a run. Networks can only stand beside a custom_network.",
            "usage",
        )
    return names


def _aim(store: Store, model: str, task: str, params: dict) -> dict:
    """The settings that make the tree aim for the same as the run it stands beside, where it can."""
    if task != "regression":
        return {}
    drawn = networks.chosen(store, params, None)[2] if model == "custom_network" else {}
    goal, level = core.goal_of({"model": model, "task": task, "params": params, "networks": drawn})
    goal = "absolute" if goal == "range" else goal  # both are right in the middle
    own = {"objective": goal} if goal in core.OBJECTIVES else {}
    return {**own, "quantile": level} if goal == "quantile" else own


def train(
    store: Store, model: str, wanted: list[str], split: dict, params: dict, options: dict, progress: Progress
):
    """The runs for `wanted`: [{as, run}]. One that was trained in the same way on the same rows is not trained again.

    `params` are those of the run that they stand beside, and `options` what else it is trained with."""
    asked, found, task = [], [], store.manifest()["task"]
    for name in wanted:  # everything is looked at first, so that a mistake costs no training
        if name == TREE:
            own = _aim(store, model, task, params)
            own |= {"class_weight": params["class_weight"]} if "class_weight" in params else {}
            how = {**options, "directions": None} if own.get("objective") in core.LEVEL_GOALS else options
            asked.append((TREE, "lightgbm", core.check_model("lightgbm", task, own), how, None))
        elif name == WEIGHTS:
            if "class_weight" not in core.model_settings(model, task):
                raise PipelineError(
                    f"{core.MODELS[model]['label']}: this model cannot weigh outcomes, so there is nothing to compare with."
                )
            own = core.check_model(model, task, {**params, "class_weight": "balanced"})
            asked.append((WEIGHTS, model, own, {**options, "smote": None}, None))
        elif name.isdigit():
            run = training.get_model_run(store, name)
            spec = run["spec"]
            if run["split"] == split["id"]:
                asked.append(("run", None, None, None, run["id"]))
                continue
            same = {k: spec[k] for k in ("prep", "features", "log_target", "seed")}
            own = core.check_model(run["model"], task, spec["params"])
            same["calibrate"] = spec.get("calibrate", "no" if task == "classification" else "auto")
            same |= {"learn_weight": spec.get("learn_weight", True), "smote": spec.get("smote")}
            same |= {"directions": spec.get("directions"), "seeds": spec.get("seeds", 1)}
            plain = (
                {"scale": "none", "answer": "middle"}
                if task == "regression" and not spec["log_target"]
                else None
            )
            same["target_scale"] = spec.get("target_scale") or plain
            same |= {"range": range_of(run), "settings_from": further.chosen_in(run)}
            asked.append(("run", run["model"], own, {**options, **same}, None))
        else:  # as it was drawn: a changed setting of a block is part of what is compared
            plain = {k: v for k, v in params.items() if "." not in k and k != "network"}
            whole, _, _ = networks.chosen(store, {**plain, "network": name}, None)
            whole = core.check_model("custom_network", task, whole)
            asked.append(("network", "custom_network", whole, {**options, "seeds": 1}, None))
    runs = training.list_runs(store) if any(run is None for *_, run in asked) else []
    for kind, model, own, how, run in asked:
        if run is None:
            same = [r for r in runs if _same(r, split, model, own, how)]
            if same:
                run = same[-1]["id"]
            else:

                def say(stage: str, share: float | None = None) -> None:
                    progress(f"First, to compare with: {stage[:1].lower()}{stage[1:]}", share)

                made = training.train(
                    store, model, params=own, split_id=split["id"], progress=say, **{"meanings": "off", **how}
                )
                runs.append(made)
                run = made["id"]
        if run not in [f["run"] for f in found]:
            found.append({"as": kind, "run": run})
    return found


def _same(run: dict, split: dict, model: str, params: dict, how: dict) -> bool:
    """Whether training would give this run again."""
    spec = run["spec"]
    if run["split"] != split["id"] or run["model"] != model or len(run["trials"]) > 1:
        return False
    rule = run["threshold_rule"] or (0.5 if spec["threshold"] is None else spec["threshold"])
    asked = how["threshold"]
    if how.get("handle") is not None:
        asked = "handle"
    elif asked is None:
        asked = "weights" if core.undoes_weights(spec) else 0.5
    return (
        training.settled(model, run["task"], spec["params"]) == training.settled(model, run["task"], params)
        and sorted(spec["features"]) == sorted(how["features"])
        and all(spec[k] == how[k] for k in ("prep", "log_target", "seed"))
        and ("calibrate" not in spec or spec["calibrate"] == how["calibrate"])
        and run["metric"] == how["metric"]
        and rule == asked
        and spec.get("learn_weight", True) == how.get("learn_weight", True)
        and spec.get("handle") == how.get("handle")
        and spec.get("smote") == how.get("smote")
        and (spec.get("directions") or {}) == (how.get("directions") or {})
        and spec.get("seeds", 1) == how.get("seeds", 1)
        and _scale(spec, spec) == _scale(spec, how)
        and ("settings_from" not in how or further.chosen_in(run) == how["settings_from"])
        and ("range" not in how or run["task"] != "regression" or _ranges(spec, how))
        and _same_times(run, how)
        and spec.get("top") == how.get("top")
    )


def range_of(run: dict) -> dict | str | None:
    """The range around its answers that a run was trained with, as `training.train` takes it. Runs from before there
    were ranges get the usual one."""
    return run["spec"].get("range") or ("off" if run["task"] == "regression" and "asked" in run else None)


def _ranges(spec: dict, how: dict) -> bool:
    return spec.get("range") == core.check_range(0.8 if how["range"] is None else how["range"])


def _same_times(run: dict, how: dict) -> bool:
    """Whether rows are compared within the same groups or lists, and the chances of a survival model are about the
    time that is asked for."""
    if core.as_names(run["spec"].get("within")) != core.as_names(how.get("within")):
        return False
    if not core.is_survival(run["spec"]):
        return True
    if how.get("at") is None:
        return run.get("at") is None
    return run["spec"]["times"][0] == how["at"]


def _scale(spec: dict, how: dict) -> tuple[str, str]:
    """The scale of the target and what the answers stand for, where that makes a difference for this model."""
    said = how.get("target_scale") or {"scale": "none", "answer": "middle"}
    matters = said["scale"] != "none" or core.near_the_middle(spec)
    return said["scale"], said["answer"] if matters else "middle"


def show(store: Store, run_id: str | int, metric: str | None = None) -> dict:
    """How a run does against those that stand beside it, fold by fold. Runs that were deleted are left out."""
    run, out = training.get_model_run(store, run_id), []
    metric = metric or run["metric"]
    for link in run.get("beside") or []:
        try:
            other = training.get_model_run(store, link["run"])
            before, now = training.compare(store, [other["id"], run["id"]], metric)["runs"]
        except PipelineError:
            continue
        both = run["model"] == other["model"] == "custom_network"
        out.append(
            {
                **{k: v for k, v in now.items() if k not in ("run", "label", "params", "features", "score")},
                **{"as": link["as"], "run": other["id"], "label": other["label"]},
                "score": now["score"],
                "their_score": before["score"],
                "their_seconds": before["seconds"],
                "drawing": _drawing(run["spec"], other["spec"]) if both else None,
            }
        )
    return {"run": run["id"], "metric": metric, "beside": out}


def _drawing(mine: dict, other: dict) -> dict:
    """What differs between two drawings: settings of blocks, blocks, and arrows."""
    now, before = portable_network.graph_of(mine), portable_network.graph_of(other)
    a, b = portable_network.tunable(now), portable_network.tunable(before)
    ids = [{n["id"]: n["kind"] for n in g["nodes"]} for g in (now, before)]
    arrows = [sorted(map(tuple, g["edges"])) for g in (now, before)]
    return {
        "settings": [
            {"setting": k, "now": a[k]["value"], "before": b[k]["value"]}
            for k in a
            if k in b and a[k]["value"] != b[k]["value"]
        ],
        "new": [k for k in ids[0] if ids[0][k] != ids[1].get(k)],
        "gone": [k for k in ids[1] if ids[1][k] != ids[0].get(k)],
        "arrows": arrows[0] != arrows[1],
        "before": before,
    }
