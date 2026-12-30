"""Automatic tuning: which settings to try next, for one kind of model or for several, and when to stop.

The next settings come from Optuna's tree-structured Parzen estimator. It looks at which trials did well and tries
more like them. Nothing here fits a model: `training` and `forecasting` ask for trials and tell how they did."""

from __future__ import annotations

import json
import math
import time
import warnings
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from . import portable as core
from . import portable_forecast as pf
from .portable import PipelineError

MAX_TRIALS = 200
FEW_WAYS = 10_000  # so many combinations can be gone through one by one
USUAL_TRIALS = 40  # for one kind of model
USUAL_TRIALS_AUTO = 60  # for several kinds
# Trials that are chosen together. If it depended on the computer, another one would find other settings.
ROUND = 8
STACK_OF = 3  # kinds of models that go into the stack at the end
ENOUGH_TO_WEIGH = 10  # finished trials from which it can be said which settings mattered

_BOOSTED = {
    "learning_rate": (0.005, 0.2, "log"),
    "subsample": (0.5, 1.0, "even"),
    "colsample_bytree": (0.3, 1.0, "even"),
}
# Where each setting is looked for: lowest, highest, and whether steps are even or grow with the value. A list holds
# choices. What a model aims for (objective, class_weight, quantile) is the user's decision and is never tried.
SPACES: dict[str, dict[str, Any]] = {
    "ridge": {"alpha": (0.001, 10_000.0, "log")},
    "glm": {"alpha": (1e-5, 10.0, "log")},
    "quantile": {"alpha": (1e-6, 1.0, "log")},
    "logistic": {"C": (0.0001, 100.0, "log")},
    "random_forest": {
        "min_child_samples": (1, 50, "log"),
        "colsample_bynode": (0.1, 1.0, "even"),
        "subsample": (0.4, 0.95, "even"),
    },
    "svm": {
        "C": (0.01, 100.0, "log"),
        "gamma": (0.0005, 10.0, "log"),  # the usual "scale" is about 1 / columns
    },
    "neural_network": {
        "layers": (1, 4, "even"),
        "units": (16, 256, "log"),
        "alpha": (1e-6, 0.1, "log"),
        "learning_rate": (0.0001, 0.01, "log"),
    },
    "past_network": {
        "units": (32, 512, "log"),
        "dropout": (0.0, 0.5, "even"),
        "learning_rate": (0.0001, 0.01, "log"),
    },
    "cox": {"alpha": (0.01, 10_000.0, "log")},
    # The ranges for its blocks follow from the drawing, see `networks.ranges`.
    "custom_network": {"learning_rate": (0.0001, 0.01, "log"), "weight_decay": (1e-6, 0.3, "log")},
    "lightgbm": {
        **_BOOSTED,
        "num_leaves": (4, 256, "log"),
        "min_child_samples": (2, 100, "log"),
        "reg_lambda": (0.001, 10.0, "log"),
    },
    "step_trees": {
        **_BOOSTED,
        "steps": (6, 24, "even"),
        "num_leaves": (3, 32, "log"),
        "min_child_samples": (5, 200, "log"),
        "reg_lambda": (0.001, 10.0, "log"),
    },
    "xgboost": {
        **_BOOSTED,
        "max_depth": (2, 10, "even"),
        "min_child_weight": (1.0, 30.0, "log"),
        "reg_lambda": (0.01, 100.0, "log"),
    },
    # Its trees are full, so each level more doubles the time and the size of the model.
    "catboost": {**_BOOSTED, "max_depth": (3, 9, "even"), "reg_lambda": (0.1, 100.0, "log")},
}
# Boosted trees stop by themselves, see `portable._trees`. Where they do not, their number is tried too.
_NUMBER_OF_TREES = {"n_estimators": (50, 1000, "log")}
AUTO = {
    "regression": ["ridge", "random_forest", "lightgbm", "xgboost", "svm", "neural_network"],
    "classification": ["logistic", "random_forest", "lightgbm", "xgboost", "svm", "neural_network"],
    "survival": ["cox", "lightgbm", "xgboost", "step_trees"],
    "forecasting": ["last_value", "ets", "arima", "ridge", "lightgbm", "xgboost", "neural_network"],
}
AUTO_ROWS = {
    "svm": 5_000,
    "neural_network": 100_000,
    "arima": 5_000,
    "step_trees": 50_000,
}  # with more rows these take too long to be tried unasked


@dataclass(frozen=True)
class Table:
    """What the usual places follow. Without it they are those of a table of middling size."""

    rows: int | None = None  # to learn from
    columns: int | None = None  # that the model may use
    season: int | None = None  # periods, of a forecast


ANY = Table()
FEW_ROWS, MANY_ROWS, WIDE = 2_000, 100_000, 100  # rows and columns from which other places are worth a try


def table_of(split: dict, columns: int | None = None) -> Table:
    """The table of a split. `columns`: how many inputs a model gets, when that is known."""
    settings = split["settings"]
    if settings["strategy"] == "horizon":
        return Table(season=settings["season"])
    return Table(split["rows"]["dev"], columns)


def usual_space(model: str, task: str, params: dict | None = None, table: Table = ANY) -> dict[str, Any]:
    """Where the settings of a model are looked for. For a stack, those of its members with their names in front.
    `params` holds those that have a value: they can leave others nothing to do, or less room."""
    params = params or {}
    if model != "stack":
        counted = model in (*core.BOOSTED, "step_trees") and task in ("survival", "forecasting")
        space = {**(_NUMBER_OF_TREES if counted else {}), **SPACES.get(model, {})}
        if not (task in ("regression", "forecasting") and params.get("objective") in (None, *AS_ROWS)):
            space.pop("min_child_weight", None)
        return _fitting(model, space, params, table)
    names = params.get("models") or []
    kind = core.kind_of
    own = {n: {k.partition(".")[2]: v for k, v in params.items() if k.startswith(f"{n}.")} for n in names}
    return {f"{n}.{k}": v for n in names for k, v in usual_space(kind(n), task, own[n], table).items()}


# With these goals each row weighs the same. With others, such as yes or no, rows with a clear answer weigh next to
# nothing: a limit on the weight then stops good splits, and trying it made the found models worse.
AS_ROWS = ("squared", "absolute", "quantile")


def _fitting(model: str, space: dict, params: dict, table: Table) -> dict:
    """The places for this table: a setting that would change nothing there is not worth a trial."""
    rows, columns = table.rows, table.columns

    def to(name: str, most: float) -> None:
        if name in space:
            low, _, steps = space[name]
            space[name] = (low, type(low)(max(most, low + 1)), steps)

    if model == "lightgbm":
        if rows and rows > MANY_ROWS:
            to("min_child_samples", 1000)
        if rows:
            to("num_leaves", min(space["num_leaves"][1], rows // 2))
        depth = params.get("max_depth", -1)
        if _number(depth) and 0 < depth < 17:  # a tree cannot have more leaves than its depth allows
            to("num_leaves", min(space["num_leaves"][1], 2 ** int(depth)))
            if depth <= 2:  # nearly nothing to choose
                del space["num_leaves"]
    if params.get("curves") == "yes":  # a tree of one column needs few leaves
        to("num_leaves", min(space["num_leaves"][1], 16) if "num_leaves" in space else 16)
        to("max_depth", 4)
    if model == "random_forest" and columns and columns > WIDE:
        space["colsample_bynode"] = (0.03, *space["colsample_bynode"][1:])
    if model == "svm":
        if rows and rows < FEW_ROWS:
            to("C", 1000)
        if params.get("kernel") == "linear":  # a straight border has no reach
            del space["gamma"]
    if table.season and model in PAST and params.get("lags") is None:
        seasons = [table.season, 2 * table.season] if table.season > 1 else [3, 12]
        if some := [n for n in seasons if n <= MOST_LAGS]:
            space["lags"] = [0, *some]
    return space


PAST = (
    "ridge",
    "lightgbm",
    "xgboost",
    "catboost",
    "neural_network",
)  # learn from a chosen number of past values
MOST_LAGS = 400  # as in `portable_forecast.check_forecaster`


def spaces_shown(task: str, table: Table = ANY) -> dict[str, dict]:
    """The usual ranges for the pages and for assistants: {model: {setting: {from, to} or a list}}."""
    known = pf.FORECASTERS if task == "forecasting" else core.MODELS
    return {
        m: {k: shown(v) for k, v in usual_space(m, task, None, table).items()} for m in SPACES if m in known
    }


def shown(place: Any) -> Any:
    return list(place) if isinstance(place, list) else {"from": place[0], "to": place[1]}


def auto_models(task: str, rows: int) -> list[str]:
    """The kinds of models that are tried when nobody chooses them."""
    return [m for m in AUTO[task] if rows <= AUTO_ROWS.get(m, math.inf)]


@dataclass
class Plan:
    """What was asked for, checked."""

    models: list[str]
    trials: int
    minutes: float | None
    trial_seconds: float | None  # what all folds of one trial may take together
    space: dict[str, dict]  # per model, with settings of the preparation as "prep.name"
    fixed: dict  # settings of the model that stay
    stack: bool
    auto: bool
    own: dict[str, dict] = field(default_factory=dict)  # with several kinds: what stays for each of them
    unfit: list[dict] = field(
        default_factory=list
    )  # kinds that cannot aim for what was asked, with the reason
    together: int = (
        0  # so many of the best trials of the one kind are also tried as an average with learned shares
    )
    prefer: str = "score"  # "fast": the fastest trial that is about as good as the best one
    no_better: int | None = None  # end after this many trials without a better one
    table: Table = ANY
    saved: dict | None = None  # the saved values to try that this came from: name, version, checksum
    starts: dict | None = (
        None  # good settings of an earlier run, tried first: {"run", "trials": {model: [values]}}
    )

    def fixed_of(self, model: str) -> dict:
        return self.own.get(model, self.fixed)

    @property
    def prep(self) -> list[str]:
        """The names of the preparation settings that are tried."""
        return [k.removeprefix("prep.") for k in self.space[self.models[0]] if k.startswith("prep.")]


STARTS = 5  # settings of an earlier run that are tried first, for each kind of model


def starts_of(run: dict, plan: Plan, standards: dict[str, dict]) -> dict:
    """The best settings of an earlier run, as far as this search tries them, for `plan.starts`. A setting that the
    earlier run did not have stays as usual. A value outside of a range moves to its end. `run` can also be what this
    gave before, for a search that goes on or is repeated."""
    if "trials" in run and isinstance(run["trials"], dict):
        found = {m: [v for v in some if isinstance(v, dict)] for m, some in run["trials"].items()}
        name = run["run"]
    else:
        done = [t for t in run["trials"] if t.get("mean") is not None]
        up, name = core.higher_is_better(run["metric"], run["spec"]), run["id"]
        found = {}
        for trial in sorted(done, key=lambda t: -t["mean"] if up else abs(t["mean"])):
            had = {**trial["params"], **{f"prep.{k}": v for k, v in (trial.get("prep") or {}).items()}}
            found.setdefault(trial.get("model", run["model"]), []).append(had)
    out: dict[str, list[dict]] = {}
    for model in plan.models:
        some: list[dict] = []
        for had in found.get(model, []):
            values = _inside(plan.space[model], {**standards[model], **had})
            if values and values not in some and len(some) < STARTS:
                some.append(values)
        if some:
            out[model] = some
    if not out:
        raise PipelineError(
            f"Run {name} has no settings that this search tries. Start from a run with the same kind of model.",
            "usage",
        )
    return {"run": name, "trials": out}


def _inside(space: dict[str, Any], had: dict) -> dict:
    """These settings as values that the search can try."""
    values = {}
    for name, place in space.items():
        value = had.get(name)
        if isinstance(place, list):
            if same := [v for v in place if _alike(v) == _alike(value)]:
                values[name] = same[0]
        elif _number(value):
            values[name] = type(place[0])(min(max(value, place[0]), place[1]))
    return values


def starts_words(starts: dict) -> str:
    """For the notes of a run."""
    many = sum(len(v) for v in starts["trials"].values())
    return (
        f"The search began with the best settings of run {starts['run']}: {many} trial{'' if many == 1 else 's'} after the "
        "usual ones."
    )


FEWEST_WITHOUT = 5  # trials without a better one that a search has to bear


def check_limits(search: dict, task: str, auto: bool) -> tuple[int, float | None, float | None, int | None]:
    """How long a search may go on: trials, minutes, seconds for one trial, and trials without a better one. Refuses
    settings it does not know."""
    known = {"trials", "minutes", "trial_seconds", "no_better", "space", "models", "stack", "start_from"}
    known |= {"together", "prefer"}
    if unknown := set(search) - known:
        raise PipelineError(
            f"A search has no setting {', '.join(sorted(unknown))}. Use: {', '.join(sorted(known))}.", "usage"
        )
    minutes = search.get("minutes")
    if minutes is not None and (not _number(minutes) or not 0 < minutes <= 7 * 24 * 60):
        raise PipelineError("minutes must be a number above 0, at most one week.", "usage")
    each = search.get("trial_seconds")
    if each is not None and (not _number(each) or not 1 <= each <= 7 * 24 * 3600):
        raise PipelineError("trial_seconds must be a number of at least 1.", "usage")
    if each is not None and task == "forecasting":
        raise PipelineError(
            "Forecasts are trained one after the other and cannot be stopped in the middle, so there is no limit for "
            "one trial. Use minutes: no new trial starts after them.",
            "usage",
        )
    trials = search.get("trials")
    if trials is None:
        trials = MAX_TRIALS if minutes else USUAL_TRIALS_AUTO if auto else USUAL_TRIALS
    if not _number(trials) or trials != int(trials) or not 2 <= trials <= MAX_TRIALS:
        raise PipelineError(f"trials must be a whole number from 2 to {MAX_TRIALS}.", "usage")
    idle = search.get("no_better")
    if idle is not None and (
        not _number(idle) or idle != int(idle) or not FEWEST_WITHOUT <= idle <= MAX_TRIALS
    ):
        raise PipelineError(
            f"no_better must be a whole number from {FEWEST_WITHOUT} to {MAX_TRIALS}: after so many trials without a "
            "better one the search ends.",
            "usage",
        )
    return int(trials), minutes, each, None if idle is None else int(idle)


def check_wishes(search: dict, model: str, task: str, params: dict) -> tuple[int, str]:
    """How many trials of one kind are put together at the end, and what counts besides the score."""
    prefer = search.get("prefer") or "score"
    if prefer not in PREFER:
        raise PipelineError(f"prefer must be one of: {', '.join(PREFER)}.", "usage")
    if prefer == "fast" and task == "forecasting":
        raise PipelineError(
            "The fastest good trial is not chosen by itself for forecasts yet. The list of trials shows the seconds.",
            "usage",
        )
    many = search.get("together") or 0
    if not many:
        return 0, prefer
    if not _number(many) or many != int(many) or not 2 <= many <= MOST_TOGETHER:
        raise PipelineError(f"together must be a whole number from 2 to {MOST_TOGETHER}.", "usage")
    if model == "auto" or task == "forecasting" or model in core.ALONE:
        raise PipelineError(
            "Putting the best trials together (together) is for a search over one kind of model. "
            + ("With several kinds use stack." if model == "auto" else "Leave it out here."),
            "usage",
        )
    if aims := {
        k: v for k, v in params.items() if k in AIMS and v not in ("squared", "none") and k != "quantile"
    }:
        raise PipelineError(
            f"Trials that aim for {' and '.join(f'{k} {v}' for k, v in aims.items())} cannot be put together, because "
            "the shares only add up right for the plain average or the real chances. Leave together out.",
            "usage",
        )
    return int(many), prefer


def plan(
    model: str,
    task: str,
    params: dict | None,
    search: Any,
    rows: int,
    usual: dict[str, Any] | None = None,
    table: Table = ANY,
) -> Plan:
    """Check a request such as {"trials": 40, "minutes": 10, "space": {"num_leaves": {"from": 8, "to": 128}}}.
    `usual` replaces the usual ranges, for a network whose settings follow from its drawing. Otherwise they follow the
    `table`."""
    search = {} if search in (None, True) else search
    if not isinstance(search, dict):
        raise PipelineError(
            'search must be settings by name, such as {"trials": 40, "minutes": 10}.', "usage"
        )
    auto, params = model == "auto", dict(params or {})
    trials, minutes, each, idle = check_limits(search, task, auto)
    together, prefer = check_wishes(search, model, task, params)
    wanted = dict(search.get("space") or {})
    # The scale of the target is tried like a setting of the preparation: every model learns from it.
    wanted = {f"prep.{k}" if k == "target.scale" else k: v for k, v in wanted.items()}
    ways = {k: v for k, v in wanted.items() if k.startswith("prep.")}
    for name, values in ways.items():
        if name == "prep.columns":
            raise PipelineError("Settings for single columns cannot be tried in a search.", "usage")
        if not isinstance(values, list) or not values:
            raise PipelineError(f"{name} needs a list of values to try.", "usage")
    own = {k: v for k, v in wanted.items() if k not in ways}
    if task == "forecasting" and ways:
        raise PipelineError("Forecasts have no preparation to try.", "usage")

    if not auto:
        if search.get("models") or search.get("stack"):
            raise PipelineError('Choosing models and a stack at the end need the model "auto".', "usage")
        checked = _checked(model, task, params)["params"]
        given = checked if model == "stack" else params
        usual = usual_space(model, task, given, table) if usual is None else usual
        # Naming the settings to try means only those. Otherwise all usual ones that were not given a value.
        chosen = own if "space" in search else {k: v for k, v in usual.items() if k not in params}
        space = {k: _place(model, k, v, usual.get(k)) for k, v in chosen.items()}
        if model == "pretrained" or (not space and not ways):
            raise PipelineError(
                "There is nothing to search for the pretrained model: it learned nothing from your data."
                if model == "pretrained"
                else f"There is nothing to search for {model}: it has no settings to try, or all have a value.",
                "usage",
            )
        for name, place in space.items():  # every choice and both ends of every range must be allowed
            for value in place if isinstance(place, list) else place[:2]:
                _checked(model, task, params | {name: value})
        if together and (aim := next((k for k in AIMS if k in space), None)):
            raise PipelineError(
                f"Trials with another {aim} cannot be put together. Leave together out.", "usage"
            )
        return Plan(
            [model],
            trials,
            minutes,
            each,
            {model: space | ways},
            params,
            bool(together),
            False,
            together=together,
            prefer=prefer,
            no_better=idle,
            table=table,
        )

    names = search.get("models") or auto_models(task, rows)
    allowed = pf.FORECASTERS if task == "forecasting" else core.MODELS
    names = list(dict.fromkeys(names)) if isinstance(names, list) else [names]
    for name in names:
        alone = pf.ALONE if task == "forecasting" else core.ALONE
        if name in alone or name not in allowed:
            fitting = [m for m in allowed if m not in alone]
            raise PipelineError(f"Cannot try '{name}'. Choose from: {', '.join(fitting)}.", "usage")
        _checked(name, task, {})
    aims, set_, limits = _by_kind(params, own, names, task)
    if aims and search.get("stack"):
        raise PipelineError(
            f"A stack cannot aim for {' and '.join(f'{k} {v}' for k, v in aims.items())}, because its models are put "
            "together by their chances and averages. Leave the stack out.",
            "usage",
        )
    unfit = [{"model": m, "why": why} for m in names if (why := _cannot(m, task, aims))]
    names = [m for m in names if m not in {one["model"] for one in unfit}]
    if not names:
        raise PipelineError(f"None of these kinds of models can do that. {unfit[0]['why']}", "usage")
    if search.get("stack") and len(names) < 2:
        raise PipelineError("Putting models together needs at least two kinds of them.", "usage")
    if trials < len(names):
        raise PipelineError(
            f"Trying {len(names)} kinds of models takes at least {len(names)} trials.", "usage"
        )
    space = {}
    for name in names:
        known, stays = _settings(name, task), {**aims, **set_.get(name, {})}
        set_[name] = {k: v for k, v in stays.items() if k in known or k not in aims}
        usual = usual_space(name, task, set_[name], table)
        # As with one model: naming the settings of a kind to try means only those.
        chosen = limits.get(name) or {k: v for k, v in usual.items() if k not in set_[name]}
        if both := [k for k in chosen if k in set_[name]]:
            raise PipelineError(f"{name}.{both[0]} has a value, so it cannot be tried too.", "usage")
        _checked(name, task, set_[name])
        space[name] = {k: _place(name, k, v, usual.get(k)) for k, v in chosen.items()} | ways
        for key in limits.get(name, ()):  # what is usual is allowed
            place = space[name][key]
            for value in place if isinstance(place, list) else place[:2]:
                _checked(name, task, set_[name] | {key: value})
    fixed = {m: v for m, v in set_.items() if v}
    more = {"own": fixed, "unfit": unfit, "no_better": idle, "table": table, "prefer": prefer}
    return Plan(names, trials, minutes, each, space, {}, bool(search.get("stack")), True, **more)


# What a model aims for. It is asked once for all kinds, because models with other goals cannot be compared.
AIMS = ("objective", "quantile", "class_weight")


def _settings(model: str, task: str) -> dict:
    """The settings that a kind of model has, with their usual values."""
    return _checked(model, task, {})["params"]


def _by_kind(params: dict, space: dict, names: list[str], task: str) -> tuple[dict, dict, dict]:
    """The settings for all kinds, and those that stay and those to try for each kind, written as `kind.setting`."""
    aims: dict = {}
    parts: tuple[dict, dict] = ({}, {})
    for out, given in zip(parts, (params, space), strict=True):
        for name, value in given.items():
            kind, dot, setting = name.partition(".")
            if not dot:
                if out is parts[0] and name in AIMS:
                    aims[name] = value
                    continue
                able = [n for n in names if name in _settings(n, task)]
                if not able:
                    raise PipelineError(
                        f"None of the kinds of models to try has a setting {name}: {', '.join(names)}.",
                        "usage",
                    )
                raise PipelineError(
                    f"With several kinds of models, say whose setting it is, such as {able[0]}.{name}. Only what they "
                    f"aim for is set for all: {', '.join(AIMS)}.",
                    "usage",
                )
            if setting in AIMS:
                raise PipelineError(
                    f"What the models aim for is set once for all kinds: {setting}, not {name}.", "usage"
                )
            if kind not in names:
                raise PipelineError(
                    f"{kind} is not among the kinds of models to try: {', '.join(names)}.", "usage"
                )
            out.setdefault(kind, {})[setting] = value
    return aims, *parts


def _cannot(model: str, task: str, aims: dict) -> str | None:
    """Why a kind of model cannot aim for this, or None. The usual aim is no reason to leave one out."""
    known = _settings(model, task)
    names = pf.FORECASTERS if task == "forecasting" else core.MODELS
    label = names[model]["label"].partition(" (")[0]
    if (goal := aims.get("objective", "squared")) != "squared" and "objective" not in known and goal != model:
        return f"{label} has no goal to choose, so it cannot aim for {goal}."
    if (much := aims.get("class_weight", "none")) != "none" and "class_weight" not in known:
        return f"{label} knows no weights per outcome ({much})."
    return None


def _number(value: Any) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool) and math.isfinite(value)


def _checked(model: str, task: str, params: dict) -> dict:
    if task == "forecasting":
        return {"params": pf.check_forecaster(model, params)}
    return {"params": core.check_model(model, task, params)}


def _place(model: str, name: str, wanted: Any, usual: Any) -> Any:
    """One range or list of choices. `wanted` comes from the user, `usual` from `SPACES`."""
    if isinstance(wanted, tuple):
        return wanted
    if isinstance(wanted, list):
        if not wanted:
            raise PipelineError(f"{name} needs values to try.", "usage")
        return list(dict.fromkeys(wanted))
    if not isinstance(wanted, dict) or set(wanted) != {"from", "to"}:
        raise PipelineError(
            f'{name} must be a list of values, or a range such as {{"from": 1, "to": 10}}.', "usage"
        )
    low, high = wanted["from"], wanted["to"]
    if not _number(low) or not _number(high) or low >= high:
        raise PipelineError(f"The range of {name} must go from a number to a higher one.", "usage")
    steps = usual[2] if isinstance(usual, tuple) else "log" if low > 0 and high / low >= 100 else "even"
    if _whole(name) and (low != int(low) or high != int(high)):
        raise PipelineError(f"{name} counts something, so its range needs whole numbers.", "usage")
    return (low, high, "even" if low <= 0 else steps)


def _whole(name: str) -> bool:
    return name.rpartition(".")[2] in {*core._WHOLE, "lags"}


@dataclass
class Trial:
    """One try. `loss` is None until it is finished, and stays so when it was stopped or failed."""

    number: int  # from 0, over all kinds
    model: str
    params: dict  # settings of the model that differ from the fixed ones
    prep: dict
    standard: bool = False
    asked: Any = None  # Optuna's own trial
    loss: float | None = None
    problem: str | None = None


@dataclass
class _Kind:
    model: str
    space: dict[str, Any]
    study: Any
    places: dict[str, Any]
    trials: list[Trial] = field(default_factory=list)
    seen: set[str] = field(default_factory=set)
    empty: bool = False  # nothing new is left to try
    left_after: int | None = None  # how many trials it had when others were ahead
    starts: list[dict] = field(
        default_factory=list
    )  # good settings of an earlier run that are still to be tried

    @property
    def best(self) -> Trial | None:
        done = [t for t in self.trials if t.loss is not None]
        return min(done, key=lambda t: t.loss) if done else None


class Search:
    """Gives trials in rounds, learns how they did and knows when it is over.

    With several kinds of models, all start with their standard settings. After each stage only the better half of
    the kinds goes on, so most of the time goes into the ones that suit the data."""

    def __init__(self, plan: Plan, standards: dict[str, dict], prep: dict, seed: int):
        import optuna

        optuna.logging.set_verbosity(optuna.logging.WARNING)
        self.plan, self.standards, self.prep, self.seed = plan, standards, prep, seed
        self.began, self.count, self.ended = time.monotonic(), 0, "trials"
        self.unfinished = 0  # trials that were running when the time was up
        self.before = 0.0  # seconds that an earlier search took, when this one goes on from it
        self.rounds: list[dict] = []  # which trials were asked for together, and the kinds that were still in
        self.gaps = 0  # numbers of earlier trials that were left out
        self.taken = 0  # trials that came from an earlier search
        self.exact = True  # whether the rounds bring every sampler to where it is
        self.aside = 0.0  # seconds of the time limit that are kept for what comes after the trials
        self.stages = math.ceil(math.log2(len(plan.models))) + 1
        self.stage = 0
        self.kinds = []
        for at, model in enumerate(plan.models):
            sampler = optuna.samplers.TPESampler(
                seed=(seed + at) % 2**32, multivariate=True, constant_liar=True
            )
            space = plan.space[model]
            places = {name: _distribution(name, place) for name, place in space.items()}
            study = optuna.create_study(sampler=sampler, direction="minimize")
            starts = list(((plan.starts or {}).get("trials") or {}).get(model, []))
            self.kinds.append(_Kind(model, space, study, places, starts=starts))

    # ---- asking

    def round(self, enough: Callable[[], bool] | None = None) -> list[Trial]:
        """The next trials, or none when the search is over. They come in rounds, so it can only end between two."""
        found = self._next(enough)
        if found:
            self._note(found)
        return found

    def _note(self, trials: list[Trial]) -> None:
        left = [k.model for k in self.kinds if k.left_after is None]
        self.rounds.append({"trials": [t.number for t in trials], "left": left, "stage": self.stage})

    def _next(self, enough: Callable[[], bool] | None = None) -> list[Trial]:
        stop = bool(enough and enough())
        if stop and self.count:
            self.ended = "stopped"
            return []
        if not self.count:  # the standard settings of every kind come first, so there is something to beat
            first = [self._standard(kind) for kind in self.kinds]
            if (
                len(first) > 1 or self.plan.minutes or self.plan.trial_seconds or stop
            ):  # there has to be one model to keep
                return first
            return first + self._more(self.kinds, min(ROUND, self.plan.trials) - 1)
        room = min(ROUND, self.plan.trials - self.tried)
        if self.plan.minutes and room > 0:
            left, each = self.time_left(), self.seconds / self.tried
            room = min(room, int(left / each))
            if room < 1:
                self.ended = "minutes"
                return []
        if room < 1:
            return []
        if self.plan.no_better and self.idle >= self.plan.no_better:
            self.ended = "no_better"
            return []
        self._drop()
        found = self._more([k for k in self.kinds if k.left_after is None], room)
        if not found:
            self.ended = "all"
        return found

    @property
    def idle(self) -> int:
        """How many trials came after the best one. Going on from an earlier search begins to count again."""
        best = min((k.best for k in self.kinds if k.best), key=lambda t: (t.loss, t.number), default=None)
        return self.count - max(self.taken, best.number + 1 if best else 0)

    @property
    def tried(self) -> int:
        return self.count - self.gaps

    @property
    def seconds(self) -> float:
        return self.before + max(time.monotonic() - self.began, 1e-6)

    def time_left(self) -> float:
        """Seconds until the trials have to end. Endless without a time limit."""
        return self.plan.minutes * 60 - self.aside - self.seconds if self.plan.minutes else math.inf

    def cut(self, trials: list[Trial]) -> None:
        """The time was up before these were finished. They are the latest ones, and count as never asked for."""
        for kind in self.kinds:
            kind.trials = [t for t in kind.trials if all(t is not gone for gone in trials)]
        self.count -= len(trials)
        self.unfinished = len(trials)
        self.ended = "minutes"

    def forget(self, trials: list[Trial]) -> None:
        """Trials that nobody has room for now. Going on once more would ask for them again."""
        self.cut(trials)
        self.unfinished, self.ended = 0, "trials"

    def never(self) -> list[_Kind]:
        """The kinds that the time limit left no room for."""
        return [kind for kind in self.kinds if not kind.trials]

    @property
    def share(self) -> float:
        """How much of what was allowed has been used, from 0 to 1."""
        used = self.tried / self.plan.trials
        return min(1.0, max(used, self.seconds / (self.plan.minutes * 60) if self.plan.minutes else 0.0))

    def left(self) -> int:
        """About how many trials are still to come."""
        left = self.plan.trials - self.tried
        if self.plan.minutes and self.tried:
            left = min(left, int(self.time_left() / (self.seconds / self.tried)))
        return max(0, left)

    def _more(self, kinds: list[_Kind], room: int) -> list[Trial]:
        """New trials. The kind with the fewest so far comes first, so they stay even."""
        out: list[Trial] = []
        while len(out) < room:
            able = [k for k in kinds if not k.empty]
            if not able:
                break
            kind = min(able, key=lambda k: len(k.trials))
            if (trial := self._ask(kind)) is not None:
                out.append(trial)
        return out

    def _standard(self, kind: _Kind) -> Trial:
        trial = Trial(self.count, kind.model, {}, {}, standard=True)
        kind.empty = not kind.space
        kind.seen.add(self._key(kind, {}))
        return self._add(kind, trial)

    def _add(self, kind: _Kind, trial: Trial) -> Trial:
        self.count += 1
        kind.trials.append(trial)
        return trial

    def _ask(self, kind: _Kind) -> Trial | None:
        import optuna

        for _ in range(50 + len(kind.starts)):
            if kind.starts:
                first = kind.starts.pop(0)
                kind.study.enqueue_trial({k: _place_of(v, kind.space[k]) for k, v in first.items()})
            asked = kind.study.ask(kind.places)
            if (trial := self._take(kind, asked)) is not None:
                return trial
            kind.study.tell(asked, state=optuna.trial.TrialState.FAIL)  # these were tried before
        if (left := self._untried(kind)) is None:
            kind.empty = True
            return None
        kind.study.enqueue_trial(left)
        return self._take(kind, kind.study.ask(kind.places))

    def _take(self, kind: _Kind, asked: Any) -> Trial | None:
        """The trial for what the sampler named, or None when it was tried before."""
        values = {name: _tidy(name, asked.params[name], kind.space[name]) for name in kind.space}
        key = self._key(kind, values)
        if key in kind.seen:
            return None
        kind.seen.add(key)
        own = {k: v for k, v in values.items() if not k.startswith("prep.")}
        prep = {k.removeprefix("prep."): v for k, v in values.items() if k.startswith("prep.")}
        return self._add(kind, Trial(self.count, kind.model, own, prep, asked=asked))

    def _untried(self, kind: _Kind) -> dict | None:
        """Values that were not tried yet, drawn at random, as Optuna counts them. The sampler likes a few places so much
        that it names them again and again, long before everything was tried. None when everything was."""
        rng = np.random.default_rng([self.seed, self.plan.models.index(kind.model), len(kind.seen)])
        places = kind.places

        def new(at: dict) -> bool:
            return self._key(kind, {k: _tidy(k, v, kind.space[k]) for k, v in at.items()}) not in kind.seen

        sizes = [_count(place) for place in places.values()]
        if (many := math.prod(sizes)) <= FEW_WAYS:
            for place in rng.permutation(int(many)):
                at, rest = {}, int(place)
                for (name, one), size in zip(places.items(), sizes, strict=True):
                    rest, step = divmod(rest, int(size))
                    at[name] = step if isinstance(kind.space[name], list) else one.low + step
                if new(at):
                    return at
            return None
        for _ in range(1000):
            at = {name: _drawn(one, rng) for name, one in places.items()}
            if new(at):
                return at
        return None

    def _key(self, kind: _Kind, values: dict) -> str:
        """Tells trials apart by what they really use."""
        usual = {**self.standards[kind.model], **{f"prep.{k}": v for k, v in self.prep.items()}}
        used = {k: _alike(values.get(k, usual.get(k))) for k in kind.space}
        if kind.model == "svm" and values.get("kernel", usual.get("kernel")) == "linear":
            used.pop("gamma", None)  # a straight border does not read it, so another value is no other trial
        return json.dumps(used, sort_keys=True)

    def _drop(self) -> None:
        """Leave the weaker kinds behind when a stage is over. One without settings to try takes no place: when it leads,
        the search goes on with the others."""
        stage = min(self.stages - 1, int(self.share * self.stages))
        if stage <= self.stage:
            return
        self.stage = stage
        stay = math.ceil(len(self.kinds) / 2**stage)
        for kind in [k for k in self.ranked() if not k.empty][stay:]:
            if kind.left_after is None:
                kind.left_after = len(kind.trials)

    def ranked(self) -> list[_Kind]:
        """Kinds from the best to the worst. One without a finished trial comes last."""
        return sorted(self.kinds, key=lambda k: k.best.loss if k.best else math.inf)

    def largest(self) -> list[Trial]:
        """Trials at the far end of every range, which need the most memory. They are never run."""
        out = []
        for kind in self.kinds:
            own = {k: v for k, v in kind.space.items() if not k.startswith("prep.")}
            top = {k: v[1] for k, v in own.items() if not isinstance(v, list)}
            out.append(Trial(-1, kind.model, top, {}))
            for name in self.plan.prep:
                out += [Trial(-1, kind.model, top, {name: v}) for v in kind.space[f"prep.{name}"]]
        return out

    def leading(self) -> list[Trial]:
        """The best trial of each of the best kinds, which can be put together. With one kind its best trials that
        prepare the columns alike, because a stack has one preparation for all."""
        if self.plan.together:
            [kind] = self.kinds
            done = sorted((t for t in kind.trials if t.loss is not None), key=lambda t: (t.loss, t.number))
            return [t for t in done if t.prep == done[0].prep][: self.plan.together]
        return [k.best for k in self.ranked() if k.best][:STACK_OF]

    def stack(
        self, params: Callable[[Trial], dict], name: str = "stack", settings: dict[str, dict] | None = None
    ) -> Trial | None:
        """The leading trials put together. `params` gives all settings of a trial, `settings` those a member can have."""
        leading = self.leading()
        if not self.plan.stack or self.ended == "stopped" or len(leading) < 2:
            return None
        names = [
            t.model if i == 1 or not self.plan.together else f"{t.model}:{i}"
            for i, t in enumerate(leading, 1)
        ]
        both: dict[str, Any] = {"models": names}
        for name_, t in zip(
            names, leading, strict=True
        ):  # what a model aims for is not a setting of a member
            own = settings[t.model] if settings else core.MODELS[t.model]["params"]
            both |= {f"{name_}.{k}": v for k, v in params(t).items() if k in own}
        return Trial(self.count, name, both, leading[0].prep)

    # ---- going on from an earlier search

    def replay(
        self, rounds: list[dict], known: Callable[[Trial], tuple[float | None, dict] | None]
    ) -> list[Trial]:
        """Ask for the trials of an earlier search again, in the same order, which brings the samplers to where they
        were. `known` gives the loss of a trial and how else it ended, or None when it has no result. The answer holds
        the trials without one. What depended on the clock is read from `rounds`, not worked out again."""
        waiting = []
        for n, one in enumerate(rounds):
            self.stage = one["stage"]
            for kind in self.kinds:
                if kind.model not in one["left"] and kind.left_after is None:
                    kind.left_after = len(kind.trials)
            first = [] if n else [self._standard(kind) for kind in self.kinds]
            still = [k for k in self.kinds if k.left_after is None]
            trials = first + self._more(still, len(one["trials"]) - len(first))
            if [t.number for t in trials] != one["trials"]:
                raise OtherPathError
            self._note(trials)
            for trial in trials:
                if (found := known(trial)) is None:
                    waiting.append(trial)
                else:
                    self.tell(trial, found[0], **found[1])
        self.taken = self.count
        return waiting

    def adopt(self, number: int, model: str, values: dict | None, loss: float | None, **ended: Any) -> Trial:
        """Take in a trial of an earlier search as a known result. Without `values` it had the usual settings."""
        import optuna

        self.exact, self.count = False, number
        kind = next(k for k in self.kinds if k.model == model)
        kind.starts = []  # they were tried in the search that this one goes on from
        if values is None:
            trial = self._standard(kind)
            self.tell(trial, loss, **ended)
            return trial
        kind.seen.add(self._key(kind, values))
        own = {k: v for k, v in values.items() if not k.startswith("prep.")}
        prep = {k.removeprefix("prep."): v for k, v in values.items() if k.startswith("prep.")}
        trial = self._add(kind, Trial(number, model, own, prep, loss=loss, problem=ended.get("problem")))
        at = {name: _place_of(value, kind.space[name]) for name, value in values.items()}
        states, first = optuna.trial.TrialState, ended.get("first")
        state = (
            states.COMPLETE
            if loss is not None
            else states.FAIL
            if first is None and not ended.get("slow")
            else states.PRUNED
        )
        kind.study.add_trial(
            optuna.trial.create_trial(
                state=state,
                value=loss,
                params=at,
                distributions=kind.places,
                intermediate_values={} if first is None else {0: first},
            )
        )
        return trial

    def inside(self, model: str, values: dict) -> bool:
        """Whether an earlier trial has values that this search may try too."""
        space = next(k for k in self.kinds if k.model == model).space
        return all(
            name in values and _place_of(values[name], place) is not None for name, place in space.items()
        )

    def after(self, count: int, seconds: float, seed: int) -> None:
        """Begin to ask after `count` trials that were taken in. The samplers must not repeat their first draws."""
        import optuna

        self.count = self.taken = count
        self.before = seconds
        self.gaps = count - sum(len(kind.trials) for kind in self.kinds)
        for at, kind in enumerate(self.kinds):
            kind.study.sampler = optuna.samplers.TPESampler(
                seed=(seed + at + 1000 * count) % 2**32, multivariate=True, constant_liar=True
            )

    # ---- learning

    def tell(
        self,
        trial: Trial,
        loss: float | None,
        first: float | None = None,
        problem: str | None = None,
        slow: bool = False,
    ):
        """How a trial did. Without `loss` it was stopped, after scoring `first` on one fold or because it was too
        `slow`, or it failed."""
        import optuna

        kind = next(k for k in self.kinds if k.model == trial.model)
        trial.loss, trial.problem = loss, problem
        if trial.standard:
            if loss is not None and kind.space:
                kind.study.add_trial(self._as_told(kind, loss))
        elif loss is not None:
            kind.study.tell(trial.asked, loss)
        elif first is not None:
            trial.asked.report(first, 0)
            kind.study.tell(trial.asked, state=optuna.trial.TrialState.PRUNED)
        elif slow:  # without any score it ranks last, so the search looks elsewhere
            kind.study.tell(trial.asked, state=optuna.trial.TrialState.PRUNED)
        else:
            kind.study.tell(trial.asked, state=optuna.trial.TrialState.FAIL)

    def _as_told(self, kind: _Kind, loss: float) -> Any:
        """The standard settings as a trial of the study, moved to the edge of a range that they lie outside of."""
        import optuna

        usual = {**self.standards[kind.model], **{f"prep.{k}": v for k, v in self.prep.items()}}
        if kind.model == "svm" and usual.get("gamma") == "scale":
            usual["gamma"] = 1 / max(1, self.plan.table.columns or 10)  # what it comes to for scaled columns
        at = {}
        for name, place in kind.space.items():
            value = usual[name]
            if isinstance(place, list):
                same = [i for i, v in enumerate(place) if _alike(v) == _alike(value)]
                if not same:
                    continue
                at[name] = same[0]
            elif _number(value):
                at[name] = type(place[0])(min(max(value, place[0]), place[1]))
        return optuna.trial.create_trial(
            value=loss, params=at, distributions={name: kind.places[name] for name in at}
        )

    # ---- afterwards

    def weights(self, model: str) -> list[dict]:
        """How much each setting mattered for one kind, as shares that add up to 1. Empty with too few trials."""
        import optuna

        kind = next(k for k in self.kinds if k.model == model)
        done = [t for t in kind.trials if t.loss is not None]
        if len(done) < ENOUGH_TO_WEIGH or len(kind.space) < 2 or len({t.loss for t in done}) < 3:
            return []
        try:
            with (
                warnings.catch_warnings()
            ):  # a trial with a usual value outside the range, such as "scale", lacks it
                warnings.filterwarnings("ignore", message="Some regimes", category=UserWarning)
                found = optuna.importance.get_param_importances(
                    kind.study, evaluator=optuna.importance.PedAnovaImportanceEvaluator()
                )
        except (ValueError, RuntimeError):  # too little varied to tell
            return []
        if not np.isfinite(list(found.values())).all() or sum(found.values()) <= 0:
            return []
        return [{"setting": name, "share": float(share)} for name, share in found.items()]

    def record(self, winner: str) -> dict:
        """What is kept with the run."""
        own = self.plan.models[0] if self.plan.together else winner  # its trials put together are a stack
        kinds = [
            {
                "model": k.model,
                "trials": len(k.trials),
                "best_trial": k.best.number + 1 if k.best else None,
                "left_after": k.left_after,
                "problem": next((t.problem for t in k.trials if t.problem), None),
            }
            for k in self.ranked()
        ]
        return {
            "auto": self.plan.auto,
            **({"saved": self.plan.saved} if self.plan.saved else {}),
            "asked": {
                "trials": self.plan.trials,
                "minutes": self.plan.minutes,
                "trial_seconds": self.plan.trial_seconds,
                "stack": self.plan.stack and not self.plan.together,
                **({"together": self.plan.together} if self.plan.together else {}),
                **({"prefer": self.plan.prefer} if self.plan.prefer != "score" else {}),
                **({"no_better": self.plan.no_better} if self.plan.no_better else {}),
                **({"start_from": self.plan.starts["run"]} if self.plan.starts else {}),
            },
            "table": {k: v for k, v in vars(self.plan.table).items() if v is not None},
            "stays": {k: v for k, v in self.plan.fixed.items() if k != "network"},
            "ended": self.ended,
            "unfinished": self.unfinished,
            "space": {m: {k: shown(v) for k, v in s.items()} for m, s in self.plan.space.items()},
            **({"fixed": self.plan.own} if self.plan.own else {}),
            **({"unfit": self.plan.unfit} if self.plan.unfit else {}),
            "kinds": kinds,
            "weights": self.weights(own) if own in self.plan.models else [],
        }

    def words(self) -> str | None:
        """Why the search ended, for the notes of a run. Nothing to say when it did all trials it was asked for."""
        return {
            "minutes": f"The search ended after {self.tried} trial{'' if self.tried == 1 else 's'}, because the time was up. "
            + (
                f"{self.unfinished} more {'was' if self.unfinished == 1 else 'were'} stopped in the middle and "
                f"{'does' if self.unfinished == 1 else 'do'} not count. "
                if self.unfinished
                else ""
            )
            + "With a time limit, another computer may try more or fewer.",
            "no_better": f"The search ended after {self.tried} trials: the last {self.idle} brought nothing better.",
            "all": f"The search ended after {self.tried} trials: nothing new was left to try.",
            "stopped": f"The search was ended by hand after {self.tried} trials.",
        }.get(self.ended)


class OtherPathError(Exception):
    """The samplers propose other trials than they did, most likely because Optuna has another version."""


def _place_of(value: Any, place: Any) -> Any:
    """Where a value lies in a range or a list, as Optuna counts it. None when it lies outside."""
    if isinstance(place, list):
        return next((i for i, v in enumerate(place) if _alike(v) == _alike(value)), None)
    if not _number(value) or not place[0] <= value <= place[1]:
        return None
    return type(place[0])(value)


def at_edges(run: dict) -> list[dict]:
    """The settings whose best value lies within 3% of an end of the range that was tried, counted in the steps of the
    search: the best place may lie further out. An end that nothing can go beyond does not count."""
    hunt, best = run.get("tuning"), run.get("best_trial")
    winner = next((t for t in run.get("trials") or [] if t.get("trial") == best), None)
    if not hunt or winner is None:
        return []
    model = winner.get("model", run["model"])
    given, out = {**winner["params"], **{f"prep.{k}": v for k, v in (winner.get("prep") or {}).items()}}, []
    for name, place in hunt["space"].get(model, {}).items():
        value = given.get(name)
        if isinstance(place, list) or not _number(value) or not place["from"] <= value <= place["to"]:
            continue
        low, high = place["from"], place["to"]
        flat = math.log if low > 0 and high / low >= 20 else float
        at = (flat(value) - flat(low)) / (flat(high) - flat(low))
        end = "lowest" if at < 0.03 else "highest" if at > 0.97 else None
        if end is None or (
            (limit := _furthest(model, name))
            and limit[end == "highest"] == place["from" if end == "lowest" else "to"]
        ):
            continue
        out.append({"setting": name, "value": value, "end": end, **place})
    return out


def _furthest(model: str, name: str) -> tuple[float, float] | None:
    """The lowest and the highest value that a setting can have at all."""
    owner, dot, setting = name.rpartition(".")
    return core._LIMITS.get(owner if dot and owner in core._LIMITS else model, {}).get(setting)


def edge_words(edges: list[dict]) -> str | None:
    if not edges:
        return None
    each = [
        f"{e['setting']} {e['value']:.4g} ({e['end']} tried: {e['from' if e['end'] == 'lowest' else 'to']:g})"
        for e in edges
    ]
    return f"The best value lies at the edge of what was tried: {', '.join(each)}. A wider range may find a better one."


MOST_TOGETHER = 10
PREFER = ("score", "fast")


def quicker(run: dict) -> dict | None:
    """The fastest trial that is about as good as the best one: within one standard error of it over the folds, and in
    less than half the time. None when there is none, or with too few folds to tell."""
    folds, trials = len(run.get("folds") or []), run.get("trials") or []
    best = next(
        (t for t in trials if t.get("trial") == run.get("best_trial")), None
    )  # numbers of groups have none
    if folds < 3 or best is None or best.get("sd") is None or run.get("averaged"):
        return None
    if ((run.get("tuning") or {}).get("asked") or {}).get(
        "prefer"
    ) == "fast":  # that one is already the model
        return None

    def loss(t: dict) -> float:
        return core.loss(run["metric"], t.get("size", t["mean"]), run["spec"])

    most = loss(best) + best["sd"] / math.sqrt(folds)
    good = [
        t for t in trials if t is not best and t["mean"] is not None and loss(t) <= most and t["seconds"] > 0
    ]
    fast = min(good, key=lambda t: t["seconds"], default=None)
    if fast is None or fast["seconds"] >= best["seconds"] / 2:
        return None
    times = best["seconds"] / fast["seconds"]
    many = f"{times:.0f}" if times >= 3 else f"{times:.1f}"
    return {
        "trial": fast["trial"],
        "times": times,
        "said": f"Trial {fast['trial']} is about as good and {many} times as fast.",
    }


def over_time(plan: Plan, seconds: float) -> str | None:
    """What to say when everything took longer than the limit."""
    if not plan.minutes or seconds <= plan.minutes * 66:  # a tenth more is what anybody would expect
        return None
    return (
        f"All in all this took {seconds / 60:.1f} minutes, longer than the limit of {plan.minutes:g}. One model has to "
        "be finished and then trained on all rows, however long that takes."
    )


def _distribution(name: str, place: Any) -> Any:
    from optuna.distributions import CategoricalDistribution, FloatDistribution, IntDistribution

    if isinstance(place, list):  # by position, because Optuna only takes plain values
        return CategoricalDistribution(tuple(range(len(place))))
    low, high, steps = place
    if _whole(name):
        return IntDistribution(int(low), int(high), log=steps == "log")
    return FloatDistribution(float(low), float(high), log=steps == "log")


def _count(place: Any) -> float:
    """How many values Optuna can name there."""
    from optuna.distributions import CategoricalDistribution, IntDistribution

    if isinstance(place, CategoricalDistribution):
        return len(place.choices)
    return place.high - place.low + 1 if isinstance(place, IntDistribution) else math.inf


def _drawn(place: Any, rng: np.random.Generator) -> Any:
    """A value at random, spread as the sampler spreads its first ones."""
    from optuna.distributions import CategoricalDistribution, IntDistribution

    if isinstance(place, CategoricalDistribution):
        return int(rng.integers(len(place.choices)))
    low, high = (math.log(place.low), math.log(place.high)) if place.log else (place.low, place.high)
    value = rng.uniform(low, high)
    value = min(max(math.exp(value) if place.log else value, place.low), place.high)
    return round(value) if isinstance(place, IntDistribution) else float(value)


def _tidy(name: str, value: Any, place: Any) -> Any:
    """A value that a person can read, such as 0.0347 instead of 0.034718293."""
    if isinstance(place, list):
        return place[value]
    if _whole(name):
        return int(value)
    return min(max(float(f"{value:.3g}"), float(place[0])), float(place[1]))


def _alike(value: Any) -> Any:
    """1 and 1.0 are one setting, but 1 and true are not."""
    return float(value) if _number(value) else value
