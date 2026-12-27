"""Automatic tuning: which settings to try next, for one kind of model or for several, and when to stop.

The next settings come from Optuna's tree-structured Parzen estimator. It looks at which trials did well and tries
more like them. Nothing here fits a model: `training` and `forecasting` ask for trials and tell how they did."""

from __future__ import annotations

import importlib.util
import json
import math
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from . import portable as core
from . import portable_forecast as pf
from .portable import PipelineError

MAX_TRIALS = 200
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
        "gamma": ["scale", 0.001, 0.003, 0.01, 0.03, 0.1, 0.3, 1.0],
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
    "xgboost": {**_BOOSTED, "max_depth": (2, 10, "even"), "reg_lambda": (0.01, 100.0, "log")},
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


def usual_space(model: str, task: str, params: dict | None = None) -> dict[str, Any]:
    """Where the settings of a model are looked for. For a stack, those of its members with their names in front."""
    if model != "stack":
        counted = model in ("lightgbm", "xgboost", "step_trees") and task in ("survival", "forecasting")
        return {**(_NUMBER_OF_TREES if counted else {}), **SPACES.get(model, {})}
    names = (params or {}).get("models") or []
    return {f"{n}.{k}": v for n in names for k, v in usual_space(n, task).items()}


def spaces_shown(task: str) -> dict[str, dict]:
    """The usual ranges for the pages and for assistants: {model: {setting: {from, to} or a list}}."""
    known = pf.FORECASTERS if task == "forecasting" else core.MODELS
    return {m: {k: shown(v) for k, v in usual_space(m, task).items()} for m in SPACES if m in known}


def shown(place: Any) -> Any:
    return list(place) if isinstance(place, list) else {"from": place[0], "to": place[1]}


def auto_models(task: str, rows: int) -> list[str]:
    """The kinds of models that are tried when nobody chooses them."""
    return [
        m
        for m in AUTO[task]
        if rows <= AUTO_ROWS.get(m, math.inf)
        and (m != "xgboost" or importlib.util.find_spec("xgboost") is not None)
    ]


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
    saved: dict | None = None  # the saved values to try that this came from: name, version, checksum

    @property
    def prep(self) -> list[str]:
        """The names of the preparation settings that are tried."""
        return [k.removeprefix("prep.") for k in self.space[self.models[0]] if k.startswith("prep.")]


def check_limits(search: dict, task: str, auto: bool) -> tuple[int, float | None, float | None]:
    """How long a search may go on: trials, minutes, and seconds for one trial. Refuses settings it does not know."""
    known = {"trials", "minutes", "trial_seconds", "space", "models", "stack"}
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
    return int(trials), minutes, each


def plan(
    model: str, task: str, params: dict | None, search: Any, rows: int, usual: dict[str, Any] | None = None
) -> Plan:
    """Check a request such as {"trials": 40, "minutes": 10, "space": {"num_leaves": {"from": 8, "to": 128}}}.
    `usual` replaces the usual ranges, for a network whose settings follow from its drawing."""
    search = {} if search in (None, True) else search
    if not isinstance(search, dict):
        raise PipelineError(
            'search must be settings by name, such as {"trials": 40, "minutes": 10}.', "usage"
        )
    auto, params = model == "auto", dict(params or {})
    trials, minutes, each = check_limits(search, task, auto)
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
        usual = usual_space(model, task, checked) if usual is None else usual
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
        return Plan([model], trials, minutes, each, {model: space | ways}, params, False, False)

    if params or own:
        raise PipelineError(
            "With the model auto, the settings are chosen for you. Name one model to set or limit its settings.",
            "usage",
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
    if search.get("stack") and len(names) < 2:
        raise PipelineError("Putting models together needs at least two kinds of them.", "usage")
    if trials < len(names):
        raise PipelineError(
            f"Trying {len(names)} kinds of models takes at least {len(names)} trials.", "usage"
        )
    space = {m: usual_space(m, task) | ways for m in names}
    return Plan(names, trials, minutes, each, space, {}, bool(search.get("stack")), True)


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
        self.plan, self.standards, self.prep = plan, standards, prep
        self.began, self.count, self.ended = time.monotonic(), 0, "trials"
        self.unfinished = 0  # trials that were running when the time was up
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
            self.kinds.append(_Kind(model, space, study, places))

    # ---- asking

    def round(self, enough: Callable[[], bool] | None = None) -> list[Trial]:
        """The next trials, or none when the search is over."""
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
        room = min(ROUND, self.plan.trials - self.count)
        if self.plan.minutes and room > 0:
            left, each = self.time_left(), self.seconds / self.count
            room = min(room, int(left / each))
            if room < 1:
                self.ended = "minutes"
                return []
        if room < 1:
            return []
        self._drop()
        found = self._more([k for k in self.kinds if k.left_after is None], room)
        if not found:
            self.ended = "all"
        return found

    @property
    def seconds(self) -> float:
        return max(time.monotonic() - self.began, 1e-6)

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

    def never(self) -> list[_Kind]:
        """The kinds that the time limit left no room for."""
        return [kind for kind in self.kinds if not kind.trials]

    @property
    def share(self) -> float:
        """How much of what was allowed has been used, from 0 to 1."""
        used = self.count / self.plan.trials
        return min(1.0, max(used, self.seconds / (self.plan.minutes * 60) if self.plan.minutes else 0.0))

    def left(self) -> int:
        """About how many trials are still to come."""
        left = self.plan.trials - self.count
        if self.plan.minutes and self.count:
            left = min(left, int(self.time_left() / (self.seconds / self.count)))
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

        for _ in range(50):
            asked = kind.study.ask(kind.places)
            values = {name: _tidy(name, asked.params[name], kind.space[name]) for name in kind.space}
            key = self._key(kind, values)
            if key not in kind.seen:
                kind.seen.add(key)
                own = {k: v for k, v in values.items() if not k.startswith("prep.")}
                prep = {k.removeprefix("prep."): v for k, v in values.items() if k.startswith("prep.")}
                return self._add(kind, Trial(self.count, kind.model, own, prep, asked=asked))
            kind.study.tell(asked, state=optuna.trial.TrialState.FAIL)  # these were tried before
        kind.empty = True
        return None

    def _key(self, kind: _Kind, values: dict) -> str:
        """Tells trials apart by what they really use."""
        usual = {**self.standards[kind.model], **{f"prep.{k}": v for k, v in self.prep.items()}}
        return json.dumps({k: _alike(values.get(k, usual.get(k))) for k in kind.space}, sort_keys=True)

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
        """The best trial of each of the best kinds, which can be put together."""
        return [k.best for k in self.ranked() if k.best][:STACK_OF]

    def stack(
        self, params: Callable[[Trial], dict], name: str = "stack", settings: dict[str, dict] | None = None
    ) -> Trial | None:
        """The leading trials put together. `params` gives all settings of a trial, `settings` those a member can have."""
        leading = self.leading()
        if not self.plan.stack or self.ended == "stopped" or len(leading) < 2:
            return None
        both: dict[str, Any] = {"models": [t.model for t in leading]}
        for t in leading:  # what a model aims for is not a setting of a member
            own = settings[t.model] if settings else core.MODELS[t.model]["params"]
            both |= {f"{t.model}.{k}": v for k, v in params(t).items() if k in own}
        return Trial(self.count, name, both, leading[0].prep)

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
                "stack": self.plan.stack,
            },
            "stays": {k: v for k, v in self.plan.fixed.items() if k != "network"},
            "ended": self.ended,
            "unfinished": self.unfinished,
            "space": {m: {k: shown(v) for k, v in s.items()} for m, s in self.plan.space.items()},
            "kinds": kinds,
            "weights": self.weights(winner) if winner in self.plan.models else [],
        }

    def words(self) -> str | None:
        """Why the search ended, for the notes of a run. Nothing to say when it did all trials it was asked for."""
        return {
            "minutes": f"The search ended after {self.count} trial{'' if self.count == 1 else 's'}, because the time was up. "
            + (
                f"{self.unfinished} more {'was' if self.unfinished == 1 else 'were'} stopped in the middle and "
                f"{'does' if self.unfinished == 1 else 'do'} not count. "
                if self.unfinished
                else ""
            )
            + "With a time limit, another computer may try more or fewer.",
            "all": f"The search ended after {self.count} trials: nothing new was left to try.",
            "stopped": f"The search was ended by hand after {self.count} trials.",
        }.get(self.ended)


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
