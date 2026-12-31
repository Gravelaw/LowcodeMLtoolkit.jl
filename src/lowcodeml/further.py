"""Going on from an earlier training: one trial of a run as a model of its own, and a search that goes on where it was.

Both train with everything that the earlier run was asked for, on the same rows, so their scores can be compared. A
search is asked for its old trials again in the same order, which brings it to where it was. Nothing is trained for
that, except the best trial: it has to give its old score, or old and new trials would not be comparable."""

from __future__ import annotations

import inspect
import json
import math
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import kept, tuning
from . import portable as core
from .portable import PipelineError
from .project import Store

MORE = 20  # trials, when nobody says how many
SAME = 1e-9  # a score that differs by less is the same
_OWN = {
    "store",
    "progress",
    "label",
    "beside",
    "link",
    "settings_from",
    "from_trial",
    "continue_from",
}  # not settings of a training


@dataclass
class Picked:
    """One trial of a run that is trained on its own."""

    run: str
    trial: dict
    of: int  # how many trials it was picked from
    drawings: dict | None = None
    seeds: int = 1  # how many models the run put together for its best trial

    def record(self) -> dict:
        return {"run": self.run, "trial": self.trial["trial"], "of": self.of}

    def note(self, metric: str, found: list[dict]) -> list[str]:
        """What to say about it. `found`: the scores on each fold now."""
        words = (
            f"Trial {self.trial['trial']} of run {_plain(self.run)}, picked from {self.of} trials, so its validation "
            "score is slightly optimistic."
        )
        now = core.summarize(found)[metric]["mean"]
        if self.seeds > 1 and self.trial.get("model") not in (None, *core.AVERAGED):
            words += " Only boosted trees are averaged over seeds, so this is one model."
        elif self.seeds > 1:
            return [
                words,
                f"An average of {self.seeds} models, as the run asked for. With one seed the trial scored "
                f"{self.trial['mean']:.6g}, the average scores {now:.6g}.",
            ]
        if _same(self.trial, found, metric):
            return [words]
        return [
            words,
            f"It scored {self.trial['mean']:.6g} there and {now:.6g} here: another device or version.",
        ]


@dataclass
class Earlier:
    """What a search left behind that another one goes on from."""

    name: str  # such as "run 12"
    source: dict  # such as {"run": "0012"}
    trials: list[dict]
    rounds: list[dict]
    exact: bool  # whether the rounds bring the samplers to where they were
    seconds: float
    device: str
    environment: dict
    metrics: dict  # what the user's own scores meant
    checksum: str
    changed: bool = False  # other values to try
    more: int = MORE
    drawings: dict | None = None  # of the networks, which may have been deleted since
    answers: Path | None = None  # what the trials said about the validation rows
    # Of searches that were cut off, one after the other. They go once this one is finished.
    files: list[Path] = field(default_factory=list)
    left_out: int = 0
    notes: list[str] = field(default_factory=list)

    @property
    def best(self) -> dict:
        return min((t for t in self.trials if t["mean"] is not None), key=lambda t: (t["loss"], t["trial"]))

    def record(self, trials: int) -> dict:
        return {
            **self.source,
            "trials": len(self.trials),
            "more": trials - len(self.trials),
            "left_out": self.left_out,
        }

    def check(self, split: dict, metrics: dict | None) -> None:
        if self.checksum != split["checksum"]:
            raise PipelineError(f"The rows are not those of {self.name}. Start a new search.", "usage")
        if self.metrics != (metrics or {}):
            raise PipelineError(
                f"A score of your own means something else now than in {self.name}, so old and new trials cannot be "
                "compared. Start a new search.",
                "usage",
            )

    def still_so(self, found: dict, device: str, environment: dict) -> None:
        """The best trial was trained again. Its scores have to be the old ones, unless the device is another."""
        best = self.best
        metric_folds = [{"score": v} for v in found["folds"]]
        if _same(best, metric_folds, "score"):
            return
        said = f"Trial {best['trial']} scored {best['mean']:.10g} in {self.name} and {found['mean']:.10g} now"
        if (device, environment["platform"]) != (self.device, self.environment["platform"]):
            self.notes.append(
                f"{said}, because it was trained on another device. Old and new trials differ by about as much."
            )
            return
        then, now = ({"python": e["python"], **e["packages"]} for e in (self.environment, environment))
        other = [f"{k} {then.get(k)} then, {v} now" for k, v in now.items() if then.get(k) != v]
        why = f" What changed: {'; '.join(other)}." if other else ""
        raise PipelineError(
            f"{said} with the same settings, so old and new trials cannot be compared.{why} Start a new search.",
            "usage",
        )


def device_of(fitted: dict) -> str:
    """Where a model was trained."""
    return fitted["model"].get("device", {}).get("actual", "cpu")


def _plain(run: str) -> str:
    return str(int(run)) if run.isdigit() else run


def _same(old: dict, found: list[dict], metric: str) -> bool:
    before = old.get("folds")
    now = [one[metric] for one in found]
    if before is None:  # older runs only kept the average
        before, now = [old["mean"]], [core.summarize(found)[metric]["mean"]]
    return len(before) == len(now) and all(
        math.isclose(a, b, rel_tol=SAME, abs_tol=SAME) for a, b in zip(before, now, strict=True)
    )


def settings(function: Callable, values: dict) -> dict:
    """What a training was asked for, out of all that it was called with."""
    return {k: values[k] for k in inspect.signature(function).parameters if k not in _OWN}


def given(function: Callable, options: dict) -> dict:
    """The options that somebody set, without those that have their usual value."""
    usual = {k: p.default for k, p in inspect.signature(function).parameters.items()}
    return {
        k: v for k, v in options.items() if k not in _OWN and v not in (None, {}, [], "") and v != usual[k]
    }


def asked_of(run: dict) -> dict:
    """What a run was asked for, as options of `training.train`. Older runs did not keep it, but their settings tell."""
    if "asked" in run:
        return dict(run["asked"])
    spec = run["spec"]
    out = {
        "model": spec["model"],
        "params": spec["params"],
        "metric": run["metric"],
        "split_id": run["split"],
    }
    out |= {"log_target": spec.get("log_target", False), "seed": spec["seed"]}
    if run["task"] == "forecasting":
        return out
    rule = run.get("threshold_rule")
    out |= {
        k: spec[k]
        for k in ("prep", "features", "target_scale", "calibrate", "smote", "directions", "handle", "seeds")
        if k in spec
    }
    out["meanings"] = "off"  # what it followed is in its preparation
    out |= {
        "learn_weight": spec.get("learn_weight", True),
        "within": spec.get("within"),
        "top": spec.get("top"),
    }
    if run["task"] == "classification" and rule != "handle":
        out["threshold"] = None if rule == "weights" else rule or spec.get("threshold")
    if run["task"] == "regression":  # older runs had none
        out["range"] = spec.get("range") or "off"
    if run["task"] == "survival":
        out["at"] = spec["times"][0]
    return out


def one_trial(store: Store, which: Any, label: str = "") -> dict:
    """The options that train one trial of a run on its own. `which` is (run, trial) or "run:trial"."""
    from .training import get_model_run

    if isinstance(which, str):
        which = which.split(":")
    if not isinstance(which, list | tuple) or len(which) != 2 or not str(which[1]).strip().isdigit():
        raise PipelineError("Name a run and one of its trials, such as 12:7.", "usage")
    run, number = get_model_run(store, which[0]), int(which[1])
    trials, name = run["trials"], f"run {_plain(run['id'])}"
    trial = next((t for t in trials if t["trial"] == number), None)
    if trial is None:
        raise PipelineError(f"There is no trial {number} in {name}. It has {len(trials)}.", "not_found")
    if trial["mean"] is None:
        why = (
            "was stopped after its first fold"
            if trial.get("first_fold") is not None
            else "was stopped, because it took too long"
            if trial.get("slow")
            else f"could not be trained. {trial.get('problem', '')}".strip()
        )
        raise PipelineError(
            f"Trial {number} of {name} {why}{'' if why.endswith('.') else '.'} Choose one with a score.",
            "usage",
        )
    asked = asked_of(run)
    out = {
        k: v for k, v in asked.items() if k not in ("model", "params", "grid", "search", "stop_weak", "seeds")
    }
    model = trial.get("model", run["model"])
    prep = dict(trial.get("prep") or {})
    if "prep" in prep:  # a grid of whole preparations
        out["prep"] = _whole(asked["grid"]["prep"], prep.pop("prep"))
    if "target.scale" in prep:
        scale, before = prep.pop("target.scale"), asked.get("target_scale")
        answer = before.get("answer") if isinstance(before, dict) else None
        out["target_scale"] = (
            {"scale": scale, "answer": answer} if answer else None if scale == "none" else scale
        )
    if prep or "prep" in out:
        before = out.get("prep") or {}
        out["prep"] = {**before, **prep}
        if "saved" in before and any(before.get(k) != v for k, v in prep.items()):
            out["prep"]["saved"] = {**before["saved"], "changed": True}
    seeds = asked.get("seeds") or 1
    if seeds > 1 and model in core.AVERAGED:
        out["seeds"] = seeds
    words = core.MODELS.get(model, {}).get("label") or model
    if run["task"] == "forecasting":
        from .portable_forecast import FORECASTERS

        words = FORECASTERS[model]["label"]
    return out | {
        "model": model,
        "params": trial["params"],
        "label": label or f"{words}, trial {number} of {name}",
        "link": Picked(run["id"], trial, len(trials), run.get("drawings"), seeds),
    }


def _whole(tried: list, words: str) -> dict:
    """The preparation of a grid that a trial names."""
    for number, one in enumerate(tried, 1):
        if one == "auto":
            if words == "auto":
                return dict(core.AUTO_PREP)
        elif words == ("{name}@{version}".format(**one["saved"]) if "saved" in one else f"settings {number}"):
            return dict(one)
    raise PipelineError(f"The preparation {words} is not among those that this run tried.", "integrity")


def go_on(
    store: Store,
    source: Any,
    trials: int | None = None,
    minutes: float | None = None,
    space: dict | None = None,
    label: str = "",
) -> dict:
    """The options that let a search go on. `source` is a run, a job that was stopped, or a file in the folder
    `searches`."""
    earlier, asked, limits, named = _left(store, str(source))
    if trials is not None and (isinstance(trials, bool) or not isinstance(trials, int) or trials < 1):
        raise PipelineError("trials says how many more to try: a whole number from 1.", "usage")
    earlier.trials = [
        t for t in earlier.trials if t.get("model") not in ("stack", "average")
    ]  # it is put together again at the end
    done = len(earlier.trials)
    if not any(t["mean"] is not None for t in earlier.trials):
        raise PipelineError(
            f"No trial of {earlier.name} was finished, so there is nothing to go on from.", "usage"
        )
    if done >= tuning.MAX_TRIALS and ("run" in earlier.source or trials):
        raise PipelineError(
            f"{earlier.name[0].upper()}{earlier.name[1:]} has {done} trials already, and the limit is {tuning.MAX_TRIALS}.",
            "usage",
        )
    rest = max(limits["trials"] - done, 0)
    as_meant = "run" not in earlier.source and trials is None and minutes is None  # end it as it was to end
    if as_meant:
        earlier.more = rest
    else:
        rest = 0 if limits.get("minutes") else rest
        earlier.more = trials or min(rest or MORE, tuning.MAX_TRIALS - done)
    if done + earlier.more > tuning.MAX_TRIALS:
        raise PipelineError(
            f"A search has at most {tuning.MAX_TRIALS} trials. {done} are done, so it can try {tuning.MAX_TRIALS - done} more.",
            "usage",
        )
    if minutes is not None and (
        isinstance(minutes, bool) or not isinstance(minutes, int | float) or minutes <= 0
    ):
        raise PipelineError("minutes must be a number above 0.", "usage")
    before = asked.get("search")
    search = dict(before) if isinstance(before, dict) else {}
    in_all = limits.get("minutes") if as_meant else minutes and minutes + earlier.seconds / 60
    search |= {"trials": done + earlier.more, "minutes": in_all}
    if space is not None:
        earlier.changed = space != search.get("space")
        search["space"] = space
    asked["search"] = {k: v for k, v in search.items() if v is not None}
    return asked | {"label": label or named, "link": earlier}


def _left(store: Store, source: str) -> tuple[Earlier, dict, dict, str]:
    """What an earlier search left, what it was asked for, its limits, and the name its user gave it."""
    from .training import get_model_run

    if source.isdigit() and len(source) < 12:
        run = get_model_run(store, source)
        name = f"run {_plain(run['id'])}"
        if not run.get("tuning"):
            raise PipelineError(f"{name[0].upper()}{name[1:]} was no search, so it cannot go on.", "usage")
        if "path" not in run:
            raise PipelineError(
                f"{name[0].upper()}{name[1:]} comes from an older version, which did not write down how a search went. Start a "
                "new one.",
                "usage",
            )
        folder = store.path / "runs" / run["id"] / kept.ANSWERS
        earlier = Earlier(
            name,
            {"run": run["id"]},
            [{**t, "model": t.get("model", run["model"])} for t in run["trials"]],
            run["path"]["rounds"],
            run["path"]["exact"],
            run["path"]["seconds"],
            run["device"]["actual"],
            run["environment"],
            run["spec"].get("metrics") or {},
            run["split_checksum"],
            drawings=run.get("drawings"),
            answers=folder if folder.is_dir() else None,
        )
        _with_losses(earlier.trials, run["metric"], run["spec"])
        asked = asked_of(run)
        if "table" not in run["tuning"] and not (asked.get("search") or {}).get("space"):
            asked["search"] = {**(asked.get("search") or {}), "space": _places(run["tuning"])}
        return earlier, asked, run["tuning"]["asked"], run.get("trained_as") or run["label"]
    path, words, file = _file_of(store, source)
    lines = kept.lines_of(path)
    head = lines[0] if lines else {}
    if not head.get("search"):
        raise PipelineError(
            "This was no search, or an older version started it. Use its best settings, or start a new one.",
            "usage",
        )
    trials = [t for t in lines[1:] if "trial" in t]
    earlier = Earlier(
        words,
        {"job": source} if file is None else {"file": path.name},
        [{k: v for k, v in t.items() if k != "after"} for t in trials],
        [one["round"] for one in lines[1:] if "round" in one],
        "adopted" not in head,
        max((t["after"] for t in trials), default=0.0),
        next((t["device"] for t in trials if "device" in t), "cpu"),
        head["environment"],
        head["metrics"],
        head["checksum"],
        answers=kept.answers_of(path) if kept.answers_of(path).is_dir() else None,
        drawings=head.get("drawings"),
        files=[
            *(store.path / kept.FOLDER / Path(n).name for n in head.get("before", [])),
            *([file] if file else []),
        ],
    )
    return earlier, dict(head["asked"]), head["limits"], head["label"]


def _places(tuned: dict) -> dict:
    """Where an earlier version of the app looked, written as somebody asks for it. The usual places changed since."""
    if not tuned["auto"]:
        [space] = tuned["space"].values()
        return space
    ways = {k: v for space in tuned["space"].values() for k, v in space.items() if k.startswith("prep.")}
    own = {f"{m}.{k}": v for m, space in tuned["space"].items() for k, v in space.items() if k not in ways}
    return {**ways, **own}


def _file_of(store: Store, source: str) -> tuple[Path, str, Path | None]:
    from .jobs import FINISHED, get_job, job_folder

    path = store.path / kept.FOLDER / Path(source).name
    if path.suffix == ".jsonl" and path.is_file():
        return path, "the search that was cut off", path
    job = get_job(store, source)
    if job["state"] not in FINISHED:
        raise PipelineError("This search is still going. End it first, or let it finish.", "usage")
    if job["state"] == "succeeded":
        raise PipelineError(f"This search is finished. Continue its run {job['result']['id']}.", "usage")
    return job_folder(store, source) / kept.TRIALS, "the search that was cut off", None


def _with_losses(trials: list[dict], metric: str, spec: dict) -> None:
    for trial in trials:
        trial["loss"] = loss_of(trial, metric, spec) if trial["mean"] is not None else None


def loss_of(trial: dict, metric: str, spec: dict) -> float:
    return core.mean_loss(metric, core.summarize([{metric: v} for v in trial["folds"]]), spec)


def take_up(
    new: Callable[[], tuning.Search],
    earlier: Earlier,
    made: Callable[[tuning.Trial], dict],
    metric: str,
    spec: dict,
    seed: int,
) -> tuple[tuning.Search, list[tuning.Trial]]:
    """A search that knows the earlier trials, and those that have to be trained because they were cut off. `new`
    begins a search, `made` gives the `params` and the `prep` with which a trial is trained."""
    from .training import settled

    entries = {t["trial"] - 1: t for t in earlier.trials}

    def alike(trial: tuning.Trial, entry: dict) -> bool:
        mine = made(trial)
        was = {
            "params": settled(entry["model"], spec["task"], entry["params"]),
            "prep": {k: (entry.get("prep") or {}).get(k) for k in mine["prep"]},
        }
        return trial.model == entry["model"] and _text(mine) == _text(was)

    def ended(entry: dict) -> tuple[float | None, dict]:
        if entry["mean"] is not None:
            return entry["loss"], {}
        if entry.get("first_fold") is not None:
            return None, {"first": core.loss(metric, entry["first_fold"], spec)}
        return None, {"problem": entry.get("problem"), "slow": bool(entry.get("slow"))}

    def known(trial: tuning.Trial) -> tuple[float | None, dict] | None:
        if (entry := entries.get(trial.number)) is None:
            return None
        if not alike(trial, entry):
            raise tuning.OtherPathError
        return ended(entry)

    search = new()
    if earlier.exact and not earlier.changed:
        try:
            waiting = search.replay(earlier.rounds, known)
            search.before = earlier.seconds
            return search, waiting
        except tuning.OtherPathError:
            earlier.notes.append(
                "The way of searching has changed since then, so the search learns from the old trials but does not go on "
                "exactly as it would have."
            )
            search = new()
    inside, usual = [], len(search.kinds)
    for number, entry in sorted(entries.items()):
        if number < usual:
            loss, more = ended(entry)
            search.adopt(number, entry["model"], None, loss, **more)
            inside.append(entry)
            continue
        space = search.plan.space[entry["model"]]
        values = {
            k: (entry.get("prep") or {}).get(k.removeprefix("prep."))
            if k.startswith("prep.")
            else entry["params"].get(k)
            for k in space
        }
        own = {k: v for k, v in values.items() if not k.startswith("prep.")}
        prep = {k.removeprefix("prep."): v for k, v in values.items() if k.startswith("prep.")}
        if not search.inside(entry["model"], values) or not alike(
            tuning.Trial(number, entry["model"], own, prep), entry
        ):
            continue
        loss, more = ended(entry)
        search.adopt(number, entry["model"], values, loss, **more)
        inside.append(entry)
    earlier.left_out = len(earlier.trials) - len(inside)
    earlier.trials = inside
    if earlier.left_out:
        earlier.notes.append(
            f"{earlier.left_out} earlier trials lie outside the values to try now, so they were left out."
            if earlier.left_out > 1
            else "One earlier trial lies outside the values to try now, so it was left out."
        )
    search.plan.trials = len(inside) + earlier.more
    search.after(max(entries) + 1, earlier.seconds, seed)
    if earlier.rounds:
        search.stage = earlier.rounds[-1]["stage"]
        for kind in search.kinds:
            if kind.model not in earlier.rounds[-1]["left"]:
                kind.left_after = len(kind.trials)
    return search, []


def _text(value: Any) -> str:
    return json.dumps(value, sort_keys=True, default=str)


def write_down(keep: kept.Kept, earlier: Earlier, search: tuning.Search) -> None:
    """Copy the earlier trials to the new file, so that this search can be continued as well."""
    if keep.answers:
        keep.answers.take(earlier.answers, [t["trial"] for t in earlier.trials])
    for entry in earlier.trials:
        keep.add(entry, entry["model"], entry["loss"])
    for one in search.rounds:
        keep.round(one)


def head(
    asked: dict,
    plan: tuning.Plan | None,
    split: dict,
    metrics: dict | None,
    label: str,
    drawings: dict,
    link: Picked | Earlier | None = None,
) -> dict | None:
    """What the file of trials says first, so that a search that was cut off can go on. A grid has no order to go on in."""
    if plan is None:
        return None
    from .training import environment

    out = {
        "search": True,
        "asked": asked,
        "label": label,
        "limits": {"trials": plan.trials, "minutes": plan.minutes},
    }
    out |= {"checksum": split["checksum"], "metrics": metrics or {}, "environment": environment()}
    if isinstance(link, Earlier) and link.files:
        out["before"] = [file.name for file in link.files]
    return out | ({"drawings": drawings} if drawings else {})


def chosen_in(run: dict) -> dict | None:
    """The search that the settings of a run came out of, as its run and the number of trials. None: there was none."""
    trials = [t for t in run.get("trials") or [] if t.get("mean") is not None]
    if len(trials) > 1:
        return {"run": run["id"], "of": len(trials)}
    came = run.get("picked") or run.get("settings_from")
    return came and {k: came[k] for k in ("run", "of", "elsewhere") if k in came}


def chosen_words(came: dict) -> str:
    there = " in the project that the report came from" if came.get("elsewhere") else ""
    return (
        f"Its settings were chosen among the {came['of']:,} trials of run {_plain(came['run'])}{there}, so its validation "
        "score can be slightly optimistic."
    )


def linked(link: Picked | Earlier | None, trials: int) -> dict:
    """What a run keeps about the one it comes from."""
    if link is None:
        return {}
    return {"picked": link.record()} if isinstance(link, Picked) else {"continues": link.record(trials)}


def finished(link: Picked | Earlier | None) -> None:
    """The run holds all trials now, so the files of the searches that were cut off can go."""
    if isinstance(link, Earlier):
        for file in link.files:
            kept.remove(file)


def options_of(
    store: Store, function: Callable, options: dict, from_trial: Any, continue_from: Any, label: str
) -> dict:
    """What `train` has to do instead of what its options say. Everything else than the limits of a search comes from
    the earlier run, so nothing else may be given."""
    if from_trial is not None and continue_from is not None:
        raise PipelineError("Use either from_trial or continue_from, not both.", "usage")
    allowed = set() if from_trial is not None else {"search"}
    if model := options.get("model"):
        options = {**options, "model": model}
    if more := sorted(set(given(function, options)) - allowed):
        what = "A trial is trained" if from_trial is not None else "A search goes on"
        raise PipelineError(
            f"{what} with the settings of its run, so {', '.join(more)} cannot be given.", "usage"
        )
    if from_trial is not None:
        return one_trial(store, from_trial, label)
    search = options.get("search") or {}
    search = {} if search is True else search
    if unknown := set(search) - {"trials", "minutes", "space"}:
        raise PipelineError(f"A search that goes on keeps its {', '.join(sorted(unknown))}.", "usage")
    return go_on(store, continue_from, **search, label=label)
