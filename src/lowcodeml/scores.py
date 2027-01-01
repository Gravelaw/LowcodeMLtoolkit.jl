"""Scores: which ones each task has, what they suit, and the user's own.

The calculations are in portable.py. A score of the user's own is kept in project.toml: what each mistake costs, a
formula, or the name of a function in the project's metrics.py. A run keeps the definition it was scored with.

metrics.py is code, and a project can come from someone else. So it only runs once this user has allowed
exactly that file on this computer (own_code.py).
"""

from __future__ import annotations

import ast
import contextlib
import math
import re
from collections.abc import Callable
from pathlib import Path

import numpy as np
import polars as pl

from . import data as tables
from . import own_code, store_files
from . import portable as core
from . import portable_forecast as pf
from .portable import FOLD, ROW, PipelineError
from .project import Progress, Store, digest, read_json, silent, write_json
from .typed import command
from .words import num, pct

METRICS = {
    "classification": [
        *("log_loss", "roc_auc", "pr_auc", "brier", "accuracy", "balanced_accuracy", "f1", "f2", "f05"),
        *("precision", "recall", "specificity", "mcc", "kappa"),
        *core.LIST_SCORES,
    ],
    "multiclass": [
        *("log_loss", "accuracy", "balanced_accuracy", "f1_macro", "f1_weighted", "f1_micro"),
        *("precision_macro", "recall_macro", "roc_auc_macro", "top_2_accuracy", "top_3_accuracy"),
        *("top_5_accuracy", "mcc", "kappa", "brier"),
    ],
    "regression": [
        *("rmse", "mae", "r2", "median_ae", "max_error", "mape", "rmsle"),
        *("quantile_10", "quantile_90", "poisson", "tweedie"),
        *core.LIST_SCORES,
    ],
    "survival": [
        *("concordance", "concordance_uno", "concordance_within"),
        *("auc_by_time", "brier_by_time", "brier_integrated"),
    ],
    "forecasting": ["mae", "rmse", "wape", "mase", "smape", "bias", "quantile_10", "quantile_90"],
}
DEFAULT_METRIC = {"classification": "log_loss", "regression": "rmse"}
DEFAULT_METRIC |= {"survival": "concordance", "forecasting": "mae"}
# The name of each score, and what it measures. The browser gets them from here.
NAMES: dict[str, tuple[str, str]] = {
    "log_loss": ("Log loss", "how far the predicted chances are from what happened"),
    "roc_auc": ("ROC AUC", "how often a yes is ranked above a no"),
    "pr_auc": ("PR AUC", "precision over all thresholds, useful when yes is rare"),
    "brier": ("Brier score", "average squared error of the chances"),
    "accuracy": ("Accuracy", "share of right answers"),
    "precision": ("Precision", "share of predicted yes that is right"),
    "recall": ("Recall", "share of real yes that is found"),
    "specificity": ("Specificity", "share of real no that is recognized"),
    "balanced_accuracy": ("Balanced accuracy", "share of right answers, every outcome counts the same"),
    "f1": ("F1", "balance of precision and recall"),
    "f2": ("F2", "like F1, but finding yes counts more"),
    "f05": ("F0.5", "like F1, but being right about yes counts more"),
    "mcc": (
        "MCC",
        "how well answers and reality go together: 1 is perfect, 0 is guessing. Fair when an outcome is rare",
    ),
    "kappa": ("Cohen's kappa", "right answers beyond what luck would give: 1 is perfect, 0 is luck"),
    "f1_macro": ("F1, average of classes", "balance of precision and recall, every class counts the same"),
    "f1_weighted": ("F1, weighted by rows", "balance of precision and recall, large classes count more"),
    "f1_micro": ("F1, all rows together", "every row counts the same, which is the share of right answers"),
    "precision_macro": (
        "Precision, average of classes",
        "share of right answers among those given, every class counts the same",
    ),
    "recall_macro": (
        "Recall, average of classes",
        "share of each class that is found, every class counts the same",
    ),
    "roc_auc_macro": ("ROC AUC, average of classes", "how often a row of a class is ranked above the others"),
    "top_2_accuracy": ("Right within 2 guesses", "share of rows whose class is among the 2 most likely ones"),
    "top_3_accuracy": ("Right within 3 guesses", "share of rows whose class is among the 3 most likely ones"),
    "top_5_accuracy": ("Right within 5 guesses", "share of rows whose class is among the 5 most likely ones"),
    "rmse": ("RMSE", "typical error, large errors count more"),
    "mae": ("MAE", "average error"),
    "median_ae": ("Median error", "half of the errors are smaller, so a few large ones do not matter"),
    "max_error": ("Largest error", "the worst single row"),
    "mape": ("MAPE", "average error as a share of the real value"),
    "r2": ("R²", "share of variation explained"),
    "rmsle": ("RMSLE", "typical relative error"),
    "quantile_10": ("10% level error", "how good a low estimate is that 1 in 10 values should stay below"),
    "quantile_90": ("90% level error", "how good a high estimate is that 9 in 10 values should stay below"),
    "poisson": ("Poisson error", "for counts: a miss weighs more where little is expected"),
    "tweedie": ("Tweedie error", "for amounts with many zeros and a long tail, such as claims"),
    "wape": ("Error share", "all errors as a share of all real values"),
    "mase": ("Error against usual change", "average error divided by how much the series usually changes"),
    "smape": ("sMAPE", "average error as a share of forecast and real value together"),
    "bias": ("Bias", "above 0 the forecasts are too high on average, below 0 too low. Best at 0"),
    "concordance": (
        "Concordance",
        "of two rows, how often the one where it happens first is named. 1 is perfect, 0.5 is guessing",
    ),
    "concordance_uno": (
        "Concordance (Uno)",
        "the same, corrected for rows that were watched for a shorter time",
    ),
    "concordance_within": (
        "Concordance within groups",
        "how often the right row is named, comparing only rows of the same group, averaged over the groups",
    ),
    "auc_by_time": (
        "AUC by that time",
        "how often a row where it had happened by the chosen time is ranked above one where it had not",
    ),
    "brier_by_time": ("Brier score at that time", "average squared error of the chances by the chosen time"),
    "brier_integrated": ("Brier score over time", "average squared error of the chances over the whole time"),
    "ndcg": (
        "NDCG",
        "how well the top of each list is in order: 1 is perfect, and the first places count most",
    ),
    "first_right": (
        "First right place",
        "1 divided by the place of the first right row in its list: 1 if it leads, 0.5 if it is second",
    ),
    "hit_rate": ("Hit rate", "share of the lists with a right row among the first places"),
    "silhouette": ("Silhouette", "how much closer rows are to their own group than to the next"),
    "stability": ("Stability", "how alike the answers are when learned from other rows"),
    "davies_bouldin": ("Davies-Bouldin", "how wide groups are against the distance between them"),
    "calinski_harabasz": ("Calinski-Harabasz", "how far groups lie apart against how wide they are"),
    "bic": ("BIC", "how well the groups describe the rows, with a price for every extra group"),
}
_NAMED_AFTER = re.compile(r"(Brier|Poisson|Tweedie|Cohen|Davies|Calinski)|.?[A-Z][A-Z\d²]")
_SHARES = ("mape", "smape", "wape")


def name_of(metric: str) -> str:
    return NAMES.get(metric, (metric,))[0]


def in_words(metric: str) -> str:
    """The name of a score inside a sentence: "log loss", but "RMSE"."""
    name = name_of(metric)
    if metric not in NAMES or len(name) < 3 or _NAMED_AFTER.match(name):
        return name
    return name[0].lower() + name[1:]


def said(metric: str, value: float | None) -> str:
    return pct(value) if metric in _SHARES else num(value)


# A model can learn for the same goal that it is judged by. `weights` and `threshold` are for yes or no and classes.
SUITS: dict[str, dict] = {
    "mae": {"objective": "absolute"},
    "median_ae": {"objective": "absolute"},
    "wape": {"objective": "absolute"},
    "mase": {"objective": "absolute"},
    "smape": {"objective": "absolute"},
    "mape": {"objective": "percentage"},
    "quantile_10": {"objective": "quantile", "quantile": 0.1},
    "quantile_90": {"objective": "quantile", "quantile": 0.9},
    "poisson": {"objective": "poisson"},
    "tweedie": {"objective": "tweedie"},
    **{m: {"class_weight": "balanced"} for m in ("balanced_accuracy", "recall_macro", "f1_macro")},
}
_WORDS = {
    "yes_no": "a target with two values",
    "classes": "a target with three or more classes",
    "numbers": "a target that is a number",
    "survival": "the time until something happens",
}
_USUAL_NAME = re.compile(r"[^\W_][\w .:%()+-]{0,39}")
_TAKEN = {"value", "rows", "rank", "id", "label", "seconds"}  # columns that stand beside scores in tables
_CODE = "metrics.py"
MOST = 30
OF_CHANCES = ("auc_by_time", "brier_by_time", "brier_integrated")  # they need more than an order of the rows


# ---- the user's own scores


def kind_of(task: str, classes: list[str] | None) -> str:
    if task == "survival":
        return "survival"
    if task != "classification":
        return "numbers"
    return "classes" if classes and len(classes) > 2 else "yes_no"


def _target(store: Store) -> tuple[str, str, list[str] | None]:
    """What the project predicts now: the task, the kind of target and its classes."""
    manifest = store.manifest()
    task, active = manifest["task"], manifest.get("active_split")
    if task == "analysis":
        raise PipelineError("Set the project task first. A score needs something to predict.", "no_task")
    if task == "survival":
        raise PipelineError(
            "Scores of your own compare an answer with the real value. For the time until something happens, some "
            "real values are not known yet, so only the scores in the list can be used.",
            "unsuitable",
        )
    classes = None
    if task == "classification":
        if not active:
            raise PipelineError("Split the data first, so that the outcomes are known.", "no_split")
        classes = read_json(store.path / "splits" / active["id"] / "split.json")["classes"]
    return task, kind_of(task, classes), classes


def _fits(own: dict, kind: str, classes: list[str] | None) -> bool:
    """Whether a score can be worked out for this kind of target. Costs name the classes they are about."""
    if own["for"] != kind:
        return False
    return own["kind"] == "python" or own.get("classes") in (None, classes)


def own_metrics(store: Store) -> dict[str, dict]:
    return store.manifest().get("metrics", {})


def list_metrics(store: Store) -> dict:
    """The user's own scores, and whether each can be used for the present target."""
    own, code = own_metrics(store), metric_code(store)
    try:
        _, kind, classes = _target(store)
    except PipelineError:
        kind, classes = None, None
    out = {}
    for name, one in own.items():
        entry = {**one, "id": digest(one), "fits": kind is not None and _fits(one, kind, classes)}
        # What the workbench needs to suggest a setting and to offer the best threshold.
        entry["aims"] = aims(name, one)
        asked = {"task": "classification", "classes": ["no", "yes"], "metrics": {name: one}}
        entry["by_threshold"] = one["for"] == "yes_no" and core.uses_threshold(name, asked)
        if one["kind"] == "python":
            entry["ready"] = code["allowed"] and one["function"] in code["functions"]
            entry["id"] = digest({**one, "sha256": code["sha256"]})
        out[name] = entry
    return {"metrics": out, "code": code}


def _number(costs: dict, key: str, standard: float | None = None) -> float:
    value = costs.get(key, standard)
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
        raise PipelineError(f"The cost '{key}' must be a number.")
    return float(value)


def check_costs(costs: dict, kind: str, classes: list[str] | None) -> dict:
    """Costs with nothing left out and nothing unknown."""

    def only(found: dict, allowed: list[str], what: str) -> None:
        if not isinstance(found, dict):
            raise PipelineError(f"{what} must be names with numbers.")
        if unknown := set(found) - set(allowed):
            raise PipelineError(
                f"{what}: {', '.join(sorted(map(str, unknown)))} is not known. Use: {', '.join(allowed)}."
            )

    if kind == "numbers":
        only(costs, ["too_low", "too_high"], "Costs")
        out = {k: _number(costs, k, 1) for k in ("too_low", "too_high")}
        if min(out.values()) < 0 or max(out.values()) <= 0:
            raise PipelineError("Costs of errors must not be below 0, and one must be above 0.")
        return out
    if kind == "yes_no":
        only(costs, ["missed", "false_alarm", "found", "cleared"], "Costs")
        out = {k: _number(costs, k, s) for k, s in (("missed", 1), ("false_alarm", 1))}
        out |= {k: _number(costs, k, 0) for k in ("found", "cleared")}
        if out["missed"] <= out["found"] or out["false_alarm"] <= out["cleared"]:
            raise PipelineError("A mistake must cost more than the right answer, or the best model is wrong.")
        return out
    only(costs, ["classes", "pairs"], "Costs")
    only(costs.get("classes", {}), classes, "Costs per class")
    only(costs.get("pairs", {}), classes, "Costs per pair")
    out = {"classes": {c: _number(costs.get("classes", {}), c, 1) for c in classes}, "pairs": {}}
    for real, said in costs.get("pairs", {}).items():
        only(said, [c for c in classes if c != real], f"Costs when it is really {real}")
        out["pairs"][real] = {c: _number(said, c) for c in said}
    prices = core.cost_matrix(out, classes)
    if prices.min() < 0 or prices.max() <= 0:
        raise PipelineError("Costs of mistakes must not be below 0, and one must be above 0.")
    return out


def _example(kind: str, classes: list[str] | None) -> tuple[np.ndarray, np.ndarray]:
    """A few made-up answers, to find mistakes in a formula or function before a model is trained for it."""
    rng = np.random.default_rng(0)
    if kind == "yes_no":
        real = np.tile([0.0, 1.0], 20)
        return real, np.clip(0.3 + 0.4 * real + rng.uniform(-0.29, 0.29, 40), 0, 1)
    if kind == "numbers":
        real = np.arange(1.0, 41.0)
        return real, real * rng.uniform(0.8, 1.2, 40)
    k = len(classes)
    real = np.tile(np.arange(k), 5).astype(float)
    chance = rng.uniform(0.1, 1, (len(real), k))
    chance[np.arange(len(real)), real.astype(int)] += 1
    return real, chance / chance.sum(axis=1, keepdims=True)


def _define(
    store: Store,
    costs: dict | None = None,
    formula: str | None = None,
    function: str | None = None,
    better: str = "lower",
    uses: str = "answers",
) -> dict:
    """A checked definition, tried on a few made-up answers."""
    task, kind, classes = _target(store)
    if [costs, formula, function].count(None) != 2:
        raise PipelineError("Give either costs, a formula or a Python function.")
    if better not in ("lower", "higher"):
        raise PipelineError("better must be lower or higher.")
    if costs is not None:
        own = {"kind": "costs", "for": kind, "better": "lower", "costs": check_costs(costs, kind, classes)}
        return own | ({"classes": classes} if classes else {})
    if formula is not None:
        own = {"kind": "formula", "for": kind, "better": better, "formula": formula.strip()}
        if name := core.one_value(own["formula"]):
            whole = {"max": "largest", "min": "smallest"}[name]
            raise PipelineError(
                f"{name}(...) compares several values of one row, and here it has only one. For the {whole} value over all "
                f"rows, write {whole}(...)."
            )
        used = core.formula_columns(own["formula"])
        if not used & {"actual", "predicted", "chance", "certainty"}:
            raise PipelineError(
                "The formula must use the answers of the model, such as abs(actual - predicted)."
            )
    else:
        if uses not in ("answers", "chances"):
            raise PipelineError("uses must be answers or chances.")
        code = metric_code(store)
        if not code["exists"]:
            raise PipelineError(
                f"There is no metrics.py in {store.path}. Write the function there.", "not_found"
            )
        if function not in code["functions"]:
            found = ", ".join(code["functions"]) or "none"
            raise PipelineError(f"metrics.py has no function '{function}'. Functions: {found}.")
        own = {"kind": "python", "for": kind, "better": better, "function": function, "uses": uses}
    spec = {"task": task, "classes": classes, "metric": "it", "metrics": {"it": with_code(store, own)}}
    score = core.own_scores(spec, lambda sha: _allowed_code(store, sha))["it"]
    if score(*_example(kind, classes), 0.5) is None:
        raise PipelineError(
            "This gives no usable number. Is something divided by 0, or a logarithm of 0 taken?"
        )
    return own


def with_code(store: Store, own: dict) -> dict:
    """What a run remembers: for Python, also which file it was."""
    return {**own, "sha256": metric_code(store)["sha256"]} if own["kind"] == "python" else own


def add_metric(
    store: Store,
    name: str,
    costs: dict | None = None,
    formula: str | None = None,
    function: str | None = None,
    better: str = "lower",
    uses: str = "answers",
    allow: str | None = None,
    progress: Progress = silent,
) -> dict:
    """Keep a score of the user's own, and work it out for the runs there are.

    `costs`: what mistakes cost. Two classes: missed, false_alarm, and if right answers cost or earn something
    found and cleared. Three or more: classes, the cost of missing each, and pairs, {real: {said: cost}}. Numbers
    and forecasts: too_low and too_high, per unit. `formula` uses actual and predicted; `function` is in metrics.py.
    `allow` is the checksum of the metrics.py that the user has read and allows to run here.
    """
    name = name.strip()
    if not _USUAL_NAME.fullmatch(name):
        raise PipelineError(
            f"'{name}' is not a usable name. Start with a letter or digit, and use at most 40 letters, digits, spaces "
            "and . : % ( ) + -"
        )
    if name.lower() in _TAKEN | {m for all_ in METRICS.values() for m in all_} | {"silhouette", "stability"}:
        raise PipelineError(f"'{name}' is already the name of something else. Choose another one.", "exists")
    if allow:
        allow_code(store, allow)
    own = _define(store, costs, formula, function, better, uses)
    for run in _model_runs(store):
        old = run["spec"].get("metrics", {}).get(name)
        if old and {**old, "sha256": None} != {**own, "sha256": None}:
            raise PipelineError(
                f"Run {run['id']} was scored with another '{name}'. Choose a new name, so that scores with one name "
                "always mean the same.",
                "exists",
            )

    def change(manifest: dict) -> None:
        mine = manifest.setdefault("metrics", {})
        if name not in mine and len(mine) >= MOST:
            raise PipelineError(f"A project can hold {MOST} scores of your own. Remove one first.")
        mine[name] = own

    store.update(change)
    store.audit("score added", name=name, kind=own["kind"])
    scored = score_runs(store, progress=progress)
    return {"name": name, **own, "runs": scored["runs"]}


def remove_metric(store: Store, name: str) -> dict:
    """Take a score off the list. Runs that were scored with it keep their numbers."""

    def change(manifest: dict) -> None:
        if name not in manifest.get("metrics", {}):
            raise PipelineError(f"No score named '{name}'.", "not_found")
        del manifest["metrics"][name]

    store.update(change)
    store.audit("score removed", name=name)
    return {"removed": name}


def for_training(store: Store, metric: str, task: str, classes: list[str] | None) -> tuple[dict, list[str]]:
    """The user's own scores that a new run gets, and notes on those it does not get."""
    kind, out, notes = kind_of(task, classes), {}, []
    for name, own in own_metrics(store).items():
        if not _fits(own, kind, classes):
            if name == metric:
                raise PipelineError(
                    f"The score '{name}' is for {_WORDS[own['for']]}"
                    + (f" with the classes {', '.join(own['classes'])}" if own.get("classes") else "")
                    + ", so it does not fit this target. Make a new one."
                )
            continue
        if own["kind"] == "python":
            code = metric_code(store)
            if not (code["allowed"] and own["function"] in code["functions"]):
                if name == metric:
                    _refuse_code(code)
                    raise PipelineError(f"metrics.py has no function '{own['function']}' any more.")
                notes.append(f"The score '{name}' was left out: metrics.py is not allowed to run here yet.")
                continue
            own = with_code(store, own)
        out[name] = own
    return out, notes


def check_metric(metric: str, task: str, classes: list[str] | None, own: dict) -> None:
    allowed = METRICS["multiclass" if classes and len(classes) > 2 else task]
    if metric not in own and metric not in allowed:
        raise PipelineError(
            f"Unknown metric '{metric}' for {_WORDS[kind_of(task, classes)]}. Use one of: "
            f"{', '.join([*allowed, *own])}."
        )
    for n in (2, 3, 5):
        if metric == f"top_{n}_accuracy" and len(classes) <= n:
            raise PipelineError(f"With {len(classes)} classes the right one is always among the first {n}.")


def check_target(metric: str, actual: np.ndarray) -> None:
    """Refuse a score that this target cannot have, before time is spent on training."""
    problem = None
    if metric == "mape" and (actual == 0).any():
        problem = "it divides by the real value, and some are 0. Use mae or median_ae"
    elif metric in ("poisson", "tweedie") and actual.min() < 0:
        problem = "it is for counts and amounts, and some real values are below 0. Use rmse or mae"
    elif metric == "rmsle" and actual.min() <= -1:
        problem = "it takes a logarithm, and some real values are -1 or lower. Use rmse or mae"
    if problem:
        raise PipelineError(f"{metric} does not suit this target: {problem}.", "unsuitable")


def missing_words(metric: str, spec: dict) -> str:
    """Why a score has no value on some fold."""
    if metric in ("poisson", "tweedie"):
        return (
            f"{metric} does not suit this model: it gave answers of 0 or less, which counts and amounts cannot have. "
            f"Use the model glm, or lightgbm with objective={metric}."
        )
    if metric in spec.get("metrics", {}):
        return (
            f"'{metric}' has no value on some fold. Is something divided by 0, or a logarithm of 0 taken? Change "
            "the score, or use fewer folds."
        )
    return f"{metric} cannot be computed on every fold. Use fewer folds or another metric."


def aims(metric: str, own: dict | None) -> dict:
    """The setting that makes a model learn for this score."""
    if own is None:
        return SUITS.get(metric, {})
    if own["kind"] != "costs":
        return {}
    if own["for"] == "numbers":
        low, high = own["costs"]["too_low"], own["costs"]["too_high"]
        return {"objective": "quantile", "quantile": min(max(round(low / (low + high), 3), 0.001), 0.999)}
    return {"class_weight": "costs"} if own["for"] == "classes" else {}


def advice(metric: str, spec: dict) -> list[str]:
    """Notes for a model that learns for something else than what it is judged by."""
    aim = aims(metric, spec.get("metrics", {}).get(metric))
    if spec["model"] == "baseline" or "objective" not in aim or spec["task"] == "classification":
        return []
    params, level = spec["params"], aim.get("quantile")
    has, at = core.goal_of(spec)
    if level is None or (has == "quantile" and abs(at - level) < 0.005):
        return []
    how = f"objective=quantile and quantile={level:g}"
    can = "objective" in params
    ways = f"Set {how}" if can else f"Use lightgbm with {how}"
    ways += (
        "." if can or spec["task"] == "forecasting" else f", or the model quantile with quantile={level:g}."
    )
    return [
        f"This model aims for {'the ' + format(100 * at, 'g') + '% level' if has == 'quantile' else 'the middle' if has == 'absolute' else 'the average'}, "
        f"but '{metric}' is lowest for the {100 * level:g}% level. {ways}"
    ]


# ---- code from metrics.py


def metric_code(store: Store, text: bool = False) -> dict:
    """The project's metrics.py: its functions, and whether it may run here. Reading it runs nothing."""
    path = store.path / _CODE
    out = {"path": str(path), "exists": path.is_file(), "sha256": None, "allowed": False, "functions": {}}
    if not out["exists"]:
        return out
    source = path.read_bytes()
    out["sha256"] = core.hashlib.sha256(source).hexdigest()
    out["allowed"] = out["sha256"] in own_code.allowed()
    try:
        for node in ast.parse(source).body:
            if isinstance(node, ast.FunctionDef) and not node.name.startswith("_"):
                out["functions"][node.name] = (ast.get_docstring(node) or "").partition("\n")[0]
    except (SyntaxError, ValueError) as error:
        out["problem"] = f"metrics.py cannot be read: {error}"
    if text:
        out["text"] = source.decode("utf-8", errors="replace")
    return out


def allow_code(store: Store, sha256: str) -> dict:
    """Let exactly this metrics.py run on this computer. Any change to it asks again."""
    code = metric_code(store)
    if not code["exists"] or code["sha256"] != sha256:
        raise PipelineError("metrics.py changed since you looked at it. Read it again first.", "stale")
    own_code.allow(store, Path(code["path"]), sha256)
    return metric_code(store)


def _refuse_code(code: dict) -> None:
    if not code["exists"]:
        raise PipelineError(f"The Python score needs {code['path']}, which is not there.", "not_found")
    if not code["allowed"]:
        raise PipelineError(
            "metrics.py in this project is Python code that has not been allowed on this computer, or it changed "
            "since. Read the file, then allow it: on the Model page under 'Your scores', or with: "
            + command(None, "metric", "allow", "-p", Path(code["path"]).parent),
            "code",
        )


def _allowed_code(store: Store, sha256: str, folder: Path | None = None) -> Path:
    """The metrics.py with this checksum, from the project or the folder of a run. Refused until it is allowed."""
    if sha256 not in own_code.allowed():
        _refuse_code({**metric_code(store), "allowed": False})
    for path in (store.path / _CODE, folder and folder / _CODE):
        if path and path.is_file() and core.sha256_file(path) == sha256:
            return path
    raise PipelineError("The metrics.py that this score was made with is gone.", "not_found")


def scorers(store: Store, spec: dict, run: str | None = None) -> dict[str, Callable]:
    """The user's own scores in these settings as functions, with code only where it is allowed."""
    folder = store.path / "runs" / run if run else None
    return core.own_scores(spec, lambda sha: _allowed_code(store, sha, folder))


def code_bytes(store: Store, spec: dict) -> bytes | None:
    """The metrics.py that a new run keeps next to its settings, when one of its scores needs it."""
    used = {m["sha256"] for m in spec["metrics"].values() if m["kind"] == "python"}
    if not used:
        return None
    source = own_code.approved(_allowed_code(store, sha256 := used.pop()))
    if core.hashlib.sha256(source).hexdigest() != sha256:
        raise PipelineError("metrics.py changed just now. Try again.", "stale")
    return source


def check_code(store: Store, spec: dict, run: str) -> None:
    """Refuse now, not half way, when the chosen score needs code that may not run."""
    own = (spec.get("metrics") or {}).get(spec.get("metric"))
    if own and own["kind"] == "python":
        _allowed_code(store, own["sha256"], store.path / "runs" / run)


# ---- scores for runs that did not have them yet


def _model_runs(store: Store) -> list[dict]:
    from .training import list_runs

    return [r for r in list_runs(store) if r["task"] not in core.PATTERN_TASKS]


def _later_file(store: Store, run_id: str) -> Path:
    return store.path / "scores" / f"{run_id}.json"


def with_later(store: Store, run: dict) -> dict:
    """A run with the scores that were worked out after it was trained. The run's own files never change."""
    path = _later_file(store, run["id"])
    if not path.is_file():
        return run
    run["folds"] = [dict(f) for f in run["folds"]]
    for name, later in read_json(path).items():
        if not any(name in f for f in run["folds"]) or later["definition"]:
            for fold, value in zip(run["folds"], later["folds"], strict=True):
                fold.pop(name, None)
                if value is not None:
                    fold[name] = value
        run["summary"] = {k: v for k, v in run["summary"].items() if k != name}
        run["summary"] |= {k: v for k, v in core.summarize(run["folds"]).items() if k == name}
        if later["baseline"]:
            run["baseline"] = {**run["baseline"], name: later["baseline"]}
        if later.get("guess"):
            run["simple_guess"] = {**run.get("simple_guess", {}), name: later["guess"]}
        if later["definition"]:
            mine = {**(run["spec"].get("metrics") or {}), name: later["definition"]}
            run["spec"] = {**run["spec"], "metrics": mine}
    return run


def same_meaning(metric: str, *runs: dict) -> bool:
    """Whether a score was worked out in one way for all these runs."""
    if other_times(metric, list(runs)):
        return False
    return len({digest((r["spec"].get("metrics") or {}).get(metric)) for r in runs}) == 1


# Scores of survival models that are about the chosen time.
BY_TIME = ("auc_by_time", "brier_by_time")


def _other_lists(metric: str, runs: list[dict]) -> str | None:
    """The same for scores within lists: other lists, or another number of first places."""
    seen = {r["id"]: (core.as_names(r["spec"].get("within")), r["spec"].get("top")) for r in runs}
    if len({digest(v) for v in seen.values()}) < 2:
        return None
    each = ", ".join(
        f"run {k} has the first {top} within {' and '.join(names)}" if names else f"run {k} has no lists"
        for k, (names, top) in seen.items()
    )
    return (
        f"{name_of(metric)} looks at the first places of each list, and these runs differ there: {each}. Train one of "
        "them again with the same lists, or compare them by another score."
    )


def other_times(metric: str, runs: list[dict]) -> str | None:
    """Why these runs cannot be compared by a score that is about one time, when each has another."""
    if metric in core.LIST_SCORES:
        return _other_lists(metric, runs)
    if metric not in BY_TIME:
        return None
    times = {r["id"]: r["spec"]["times"][0] for r in runs}
    if len(set(times.values())) < 2:
        return None
    each = ", ".join(f"run {k} for {num(v)}" for k, v in times.items())
    return (
        f"{name_of(metric)} is about one time, and these runs were scored for different ones: {each}. The later or "
        "earlier time alone changes it. Compare them by the concordance, or train one of them again for the same time."
    )


def from_oof(oof: pl.DataFrame, spec: dict) -> tuple[np.ndarray, np.ndarray]:
    """The real values and the answers in a table of validation rows, in the form that the scores need."""
    if core.is_survival(spec):
        chances = [f"chance_{i}" for i in range(len(spec["times"]))]
        real, said = ["actual", "happened", "within"], ["predicted", *chances]
        real += ["ended"] if spec["event"].get("ended_by") else []
        return oof.select(real).to_numpy(), oof.select(said).to_numpy()
    if core.is_multiclass(spec):
        chances = oof.select(core.probability_columns(spec)).to_numpy()
        return core.encode_target(oof["actual"], spec), chances
    actual = oof["actual"].to_numpy()
    if spec.get("within") and "within" in oof.columns:
        actual = core.in_lists(actual, oof["within"].to_numpy(), spec.get("top"))
    return actual, oof["predicted"].to_numpy()


def held_out(store: Store, run: dict) -> tuple[np.ndarray, np.ndarray, list[np.ndarray], np.ndarray | None]:
    """The real values of the validation rows, what the run said while they were held out, the rows of each fold, and
    how much each row counts, see `portable.row_weights`."""
    oof = store_files.read(store.path / "runs" / run["id"] / "oof")
    oof = oof.filter(pl.col("actual").is_not_null())
    actual, predicted = from_oof(oof, run["spec"])
    fold = oof[FOLD].to_numpy()
    weight = core.row_weights(oof, {"weight": "weight" if run["spec"].get("weight") else None})
    return actual, predicted, [np.flatnonzero(fold == f) for f in np.unique(fold)], weight


def _score_all(
    spec: dict, actual: np.ndarray, predicted: np.ndarray, own: dict, weight: np.ndarray | None = None
) -> dict:
    if spec["task"] == "forecasting":
        found = pf.forecast_metrics(actual[:, None], predicted[:, None], np.ones(len(actual)), own)
        return {k: v for k, v in found.items() if k != "mase"}  # that one needs the history of each series
    asked = {"own": own, "times": spec.get("times"), "weight": weight}
    return core.score_metrics(actual, predicted, spec["task"], spec["threshold"], **asked)


def score_runs(store: Store, run_ids: list[str | int] | None = None, progress: Progress = silent) -> dict:
    """Give earlier runs the scores they lack, from their kept predictions. Nothing is trained again."""
    from .training import _guesses, get_run

    done, runs = [], [get_run(store, r) for r in run_ids] if run_ids else _model_runs(store)
    for number, run in enumerate(runs):
        progress(f"Scoring run {run['id']}", number / len(runs))
        spec = run["spec"]
        wanted, _ = for_training(store, "", spec["task"], spec["classes"])
        had = spec.get("metrics") or {}
        new = {n: d for n, d in wanted.items() if had.get(n) != d or n not in run["summary"]}
        names = METRICS["multiclass" if core.is_multiclass(spec) else spec["task"]]
        lacks = [m for m in names if m not in run["folds"][0] and m not in run["summary"]]
        lacks = [m for m in lacks if not m.startswith("top_") or int(m[4]) < len(spec["classes"])]
        if not new and not (lacks and "metrics" not in spec):  # runs from before these scores existed
            continue
        path = store.path / "runs" / run["id"] / "oof"
        if not store_files.find(path):
            continue
        asked = {**spec, "metrics": new, "metric": None}
        own = scorers(store, asked, run["id"])
        actual, predicted, folds, weight = held_out(store, run)
        if len(folds) != len(run["folds"]):
            continue
        scores = [
            _score_all(asked, actual[r], predicted[r], own, None if weight is None else weight[r])
            for r in folds
        ]
        base = _simple_scores(store, run, asked, own)
        guesses = _guesses(asked, base)
        later = {
            name: {
                "definition": new.get(name),
                "folds": [f.get(name) for f in scores],
                "baseline": base.get(name),
                "guess": guesses.get(name),
            }
            for name in [*new, *lacks]
            if any(name in f for f in scores)
        }
        if not later:
            continue
        target = _later_file(store, run["id"])
        target.parent.mkdir(exist_ok=True)
        write_json(target, {**(read_json(target) if target.is_file() else {}), **later})
        done.append(run["id"])
    return {"runs": done}


def _simple_scores(store: Store, run: dict, spec: dict, own: dict) -> dict:
    """The same scores for the simplest answer: the average, or an earlier season."""
    from . import forecasting, training

    with contextlib.suppress(PipelineError, OSError):  # the rows can be deleted; then there is only the run
        split = training.get_split(store, run["split"])
        if spec["task"] == "forecasting":
            plain = {**spec, **forecasting.plain(forecasting.guess_of(run))}
            return core.summarize(pf.backtest(forecasting._panel(store, split), plain, own=own)["scores"])
        path = tables.split_file(store, split["id"], "dev")
        wanted = [ROW, FOLD, *core.answer_columns(spec), *training._weight_column(spec)]
        df = store_files.read(path, wanted)
        rule = training.chooser(
            run.get("threshold_rule"), run["metric"], run["spec"], scorers(store, run["spec"], run["id"])
        )
        if run.get("threshold_rule") == "weights":
            spec = {**spec, "threshold": 0.5}
        return core.summarize(training._baseline_scores(df, spec, rule, own))
    return {}


def try_metric(
    store: Store, run_id: str | int, costs: dict | None = None, formula: str | None = None
) -> dict:
    """What a score would say about a run, before it is kept."""
    from .training import get_model_run

    run = get_model_run(store, run_id)
    own = _define(store, costs, formula)
    spec = {**run["spec"], "metrics": {"it": own}, "metric": "it"}
    if not _fits(own, kind_of(spec["task"], spec["classes"]), spec["classes"]):
        raise PipelineError(f"Run {run['id']} predicts something else.")
    scores = core.own_scores(spec)
    actual, predicted, _, weight = held_out(store, run)
    out = {"run": run["id"], "label": run["label"], "rows": len(actual), "threshold": spec["threshold"]}
    out["score"] = scores["it"](actual, predicted, spec["threshold"], weight)
    if out["score"] is None:
        raise PipelineError(missing_words("it", spec).replace("'it'", "This score"))
    if core.uses_threshold("it", spec) and own["kind"] == "costs":
        at = core.best_threshold(actual, predicted, "it", spec, scores, weight)
        out["best"] = {"threshold": at, "score": scores["it"](actual, predicted, at, weight)}
    return out
