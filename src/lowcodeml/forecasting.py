"""Forecasting in a project: time windows, backtests, the final test, and the views the charts are drawn from.

The calculations of a run are in portable_forecast.py. This file connects them to the project.
"""

from __future__ import annotations

import tempfile
import time
from collections.abc import Callable
from pathlib import Path

import numpy as np
import polars as pl

from . import again, kept, own_code, renames, scores, tuning
from . import data as tables
from . import portable as core
from . import portable_forecast as pf
from .portable import FOLD, ROW, PipelineError
from .project import Store, now, read_json, write_json

MAX_WINDOWS = 5
USUAL_HORIZON = {
    **{"15 minutes": 96, "30 minutes": 48, "hour": 24, "day": 14, "weekday": 10},
    **{"week": 8, "month": 6, "quarter": 4},
}
MAX_POINTS = 600  # periods in a chart
MAX_PATTERN = 20_000  # periods in the charts of a pattern, which draw no more than the screen can show
ENOUGH = 0.5  # share of the periods that need a value before a trend or a season is worked out
LONGER = ("15 minutes", "30 minutes", "hour", "day", "week", "month", "quarter", "year")


# ---- before training: windows


def split_settings(df: pl.DataFrame, roles: dict[str, str], options: dict) -> tuple[dict, list[str]]:
    """Which periods are the test, and which windows before them are used for validation."""
    if "time" not in roles:
        raise PipelineError("A forecast needs a date. Give the date column the use 'time'.", "no_time")
    target, moment = roles["target"], df[roles["time"]]
    if moment.null_count():
        raise PipelineError(f"Time column '{roles['time']}' has missing values.", "missing_time")
    horizon, folds, combine = options["horizon"], options["folds"], options["combine"]
    if combine not in (None, *pf.COMBINE):
        raise PipelineError(f"Unknown way to combine '{combine}'. Use one of: {', '.join(pf.COMBINE)}.")
    if options["gaps"] not in ("missing", "zero"):
        raise PipelineError("gaps must be missing or zero.")
    settings = {
        "strategy": "horizon",
        **pf.period_settings(moment, options["every"]),
        "time": roles["time"],
        "group": roles.get("group"),
        "combine": combine,
        "gaps": options["gaps"],
        "seed": options["seed"],
    }
    season = pf.EVERY[settings["every"]][0] if options["season"] is None else int(options["season"])
    if not 1 <= season <= 400:
        raise PipelineError("A season has 1 to 400 periods. Use 1 for no season.")
    settings["season"] = season
    panel = pf.build_panel(df, settings, target)
    y, every = panel["y"], settings["every"]
    periods = y.shape[1]
    if horizon is None:
        horizon = max(1, min(USUAL_HORIZON.get(every, 3), periods // 6))
    horizon = int(horizon)
    if horizon < 1:
        raise PipelineError("Forecast at least one period ahead.")
    locked = 1 if options["test_size"] else 0
    room = periods // horizon - locked  # windows that fit when no history is left
    wanted = max(2 * season + 1 if season > 1 else 0, horizon, 6)
    if folds is None:
        folds = min(MAX_WINDOWS, max((periods - wanted) // horizon - locked, 2))
    if not 2 <= folds <= 50:
        raise PipelineError("Use 2 to 50 windows.")
    history = periods - horizon * (folds + locked)
    if history < max(horizon, 4):
        most = min((periods - 4) // (folds + locked), periods // (folds + locked + 1))
        raise PipelineError(
            f"{periods:,} {_periods_of(every)} are too few for {folds} windows{' and a test' if locked else ''} of "
            f"{horizon} each. "
            + (f"Forecast at most {most} ahead" if most > 0 else "Add more history")
            + (", or use fewer windows." if folds > 2 and room > 2 else "."),
            "too_few",
        )
    settings |= {"horizon": horizon, "folds": int(folds), "test_size": horizon / periods if locked else 0}
    settings["last"] = pf.last_period(panel)

    notes = pf.partial_period(df, settings) + pf.blank_values(panel, settings)
    if season > 1 and history < 2 * season:
        notes.append(
            f"The first window has {history} periods before it, less than two seasons of {season}. Models cannot "
            "learn the season well there."
        )
    first = np.where(np.isnan(y).all(axis=1), periods, np.argmax(~np.isnan(y), axis=1))
    started = np.arange(periods) >= first[:, None]
    gaps = int((np.isnan(y) & started).sum())
    if gaps and settings["gaps"] != "zero":  # else only blanks are left, and those have a note of their own
        notes.append(
            f"{gaps:,} of {int(started.sum()):,} periods have no value. They count as unknown. If no rows means "
            "nothing happened, count gaps as zero."
        )
    late = int((first >= history).sum())
    if late:
        notes.append(
            f"{late:,} of {len(first):,} series start after the first window, so it leaves them out."
        )
    ended = int(np.isnan(y[:, -max(horizon, season) :]).all(axis=1).sum())
    if ended:
        notes.append(f"{ended:,} of {len(first):,} series have no recent values and get no forecast.")
    return settings, notes


def _growth(panel: dict) -> float | None:
    """How many times higher a usual series is at its end than at its start, when that is at least twice."""
    ratios = []
    for y in panel["y"]:
        y = y[np.isfinite(y)]
        part = len(y) // 4
        if part >= 3 and (y > 0).all():
            ratios.append(float(np.median(y[-part:]) / np.median(y[:part])))
    usual = float(np.median(ratios)) if ratios else 0.0
    return usual if usual >= 2 else None


def history_plan(steps: list[dict], needed: set[str], types: dict[str, str]) -> tuple[dict, list[dict]]:
    """The raw columns and table steps that lead to a history. Filters stay, unlike when rows are scored."""
    kept: list[dict] = []
    needed, everything = set(needed), False
    for step in reversed(steps):
        reads = core.step_columns(step)
        if step["op"] == "rename":
            if everything or set(step["names"].values()) & needed:
                kept.append(step if everything else core.only_for(step, needed))
            needed = core.back_through(step, needed)
            continue
        if reads is None or (step["op"] == "dedupe" and not reads):  # may depend on any column
            needed |= set(types)
            everything = True
        elif step["op"] in core.ROW_REMOVING:
            needed |= reads
        elif step["op"] == "derive" and (everything or step["name"] in needed):
            needed = (needed - {step["name"]}) | reads
        elif (not everything and not core.changes(step) & needed) or step["op"] == "derive":
            continue
        kept.append(step if everything else core.only_for(step, needed))
        needed |= core.step_columns(kept[-1]) or set()  # filling from other rows also reads who and when
    return {c: types[c] for c in types if c in needed}, kept[::-1]


# ---- training


def _panel(store: Store, split: dict) -> dict:
    """The development periods. Periods without any row at their end still count as time that passed."""
    settings = split["settings"]
    columns = [settings["time"], split["target"], *filter(None, [settings["group"]])]
    df = pl.read_parquet(tables.split_file(store, split["id"], "dev"), columns=columns, glob=False)
    end = settings["last"] - (settings["horizon"] if settings["test_size"] else 0)
    return pf.reach(pf.build_panel(df, settings, split["target"]), end, settings)


def train(
    store: Store,
    split: dict,
    model: str,
    *,
    trials: list[dict],
    metric: str | None,
    log_target: bool,
    seed: int,
    threads: int,
    label: str,
    progress,
    plan: tuning.Plan | None = None,
    link: again.Picked | again.Earlier | None = None,
    asked: dict | None = None,
) -> dict:
    """Test one setting, each in `trials` or those of a search on every window, then learn from all development
    periods."""
    from .training import PeakMemory, _beats, _code_sha, _enough, against, environment, score_words, trained

    started, clock = now(), time.perf_counter()
    metric = metric or "mae"
    mine, notes = scores.for_training(store, metric, "forecasting", None)
    scores.check_metric(metric, "forecasting", None, mine)
    settings, target = split["settings"], split["target"]
    needed = {target, settings["time"], *filter(None, [settings["group"]])}
    inputs, steps = history_plan(split["steps"], needed, split["types"])
    spec = {
        "task": "forecasting",
        "target": target,
        "target_type": tables.types_after(split["steps"], split["types"]).get(target, "number"),
        "classes": None,
        "labels": None,
        "id": None,
        "features": [],
        "inputs": inputs,
        "steps": steps,
        "prep": {},
        "model": model,
        "log_target": log_target,
        "threshold": None,
        "metric": metric,
        "metrics": mine,
        "split": settings,
        "seed": seed,
        "threads": threads,
    }
    code = own_code.require(store.path / "steps.py").read_bytes() if split["code_sha256"] else None
    if code is not None and _code_sha(store, split["steps"]) != split["code_sha256"]:
        raise PipelineError("steps.py changed after this split was made. Create a new split.", "stale_split")
    own, score_code = scores.scorers(store, spec), scores.code_bytes(store, spec)
    progress("Loading rows", None)
    panel = _panel(store, split)
    k, enough = settings["folds"], _enough(progress)

    with PeakMemory() as memory:
        log, best, tests = [], None, {}
        several = plan or len(trials) > 1
        words = score_words(metric, spec)
        about = again.head(asked, plan, split, mine, label, {})
        keep = kept.Kept(store, getattr(progress, "trials", None), metric, words, about) if several else None
        if isinstance(link, again.Earlier):
            link.check(split, mine)

        def test(number: int, trial: dict, stage: str, share: Callable[[float], float]) -> float:
            """Test one setting on every window. Returns its loss."""
            nonlocal best
            begun = time.perf_counter()
            tested = pf.backtest(
                panel,
                trial,
                lambda done, of: progress(f"{stage}window {done} of {of}", share(done / of)),
                own,
            )
            summary = core.summarize(tested["scores"])
            if metric not in summary:
                raise PipelineError(scores.missing_words(metric, spec).replace("fold", "window"))
            mean, sd = summary[metric]["mean"], summary[metric]["sd"]
            entry = {"trial": number, "params": trial["params"], "mean": mean, "sd": sd}
            entry["folds"] = [one[metric] for one in tested["scores"]]
            entry |= {k: summary[metric][k] for k in ("size",) if k in summary[metric]}
            entry["seconds"] = round(time.perf_counter() - begun, 3)
            log.append(entry | ({"model": trial["model"]} if plan else {}))
            loss, tests[number] = core.mean_loss(metric, summary, spec), tested["scores"]
            if best is None or loss < best["loss"]:
                best = {"number": number, "spec": trial, "tested": tested, "summary": summary, "loss": loss}
            if keep:
                keep.add(entry, trial["model"], loss)
            return loss

        if plan:
            standards = {m: pf.check_forecaster(m, plan.fixed_of(m)) for m in plan.models}
            problem = None
            notes += [f"Not tried: {one['why']}" for one in plan.unfit]

            def new() -> tuning.Search:
                return tuning.Search(plan, standards, {}, seed)

            def params_of(trial: tuning.Trial) -> dict:
                return pf.check_forecaster(trial.model, standards[trial.model] | trial.params)

            search, waiting = new(), []
            if link:
                search, waiting = again.take_up(
                    new, link, lambda t: {"params": params_of(t), "prep": {}}, metric, spec, seed
                )
                most, waiting = waiting, waiting[: max(0, plan.trials - len(link.trials))]
                if len(most) > len(waiting):
                    search.forget(most[len(waiting) :])
            keep.clock = lambda: search.seconds
            if link:
                keep.head |= {} if search.exact else {"adopted": True}
                again.write_down(keep, link, search)
                old, writer, keep = link.best, keep, None
                test(
                    old["trial"],
                    {**spec, "model": old["model"], "params": old["params"]},
                    f"Testing the best trial of {link.name} again, ",
                    lambda part: None,
                )
                device = again.device_of(best["tested"]["last"])
                link.still_so(log.pop(), device, environment())
                keep = writer
                log += [{k: v for k, v in t.items() if k != "loss"} for t in link.trials]
                fresh = tests[old["trial"]]
                tests |= {
                    t["trial"]: [{metric: v} for v in t["folds"]]
                    for t in link.trials
                    if t["mean"] is not None
                }
                tests[old["trial"]] = fresh
            while found := waiting or search.round(enough):
                if not waiting:
                    keep.round(search.rounds[-1])
                waiting = []
                for place, trial in enumerate(found):
                    if best and search.time_left() <= 0:
                        search.cut(found[place:])
                        break
                    params = params_of(trial)
                    kind = pf.FORECASTERS[trial.model]["label"].partition(" (")[0]
                    of = "" if plan.minutes else f" of {plan.trials}"
                    done = trial.number

                    def share(part: float, done: int = done) -> float:
                        spent = search.seconds / 60 / plan.minutes if plan.minutes else 0.0
                        return 0.95 * min(1.0, max((done + part) / plan.trials, spent))

                    try:
                        loss = test(
                            done + 1,
                            {**spec, "model": trial.model, "params": params},
                            f"Trial {done + 1}{of}: {kind}, ",
                            share,
                        )
                    except PipelineError as error:
                        if not plan.auto and trial.standard:
                            raise
                        problem = problem or error
                        entry = {"trial": done + 1, "model": trial.model, "params": params, "mean": None}
                        log.append(entry | {"sd": None, "seconds": 0.0, "problem": str(error)})
                        keep.add(log[-1], trial.model)
                        search.tell(trial, None, problem=str(error))
                    else:
                        search.tell(trial, loss)
            path = {"rounds": search.rounds, "exact": search.exact, "seconds": round(search.seconds, 3)}
            if best is None:
                raise problem
            log.sort(key=lambda t: t["trial"])
            if link:
                old = len(link.trials)
                notes.append(f"Continues {link.name}: {old} trials from there, {search.tried - old} new.")
                notes += link.notes
            if said := search.words():
                notes.append(said)
            if failed := [t["problem"] for t in log if "problem" in t]:
                notes.append(
                    f"{len(failed)} of {len(log)} trials could not be trained. The first reason: {failed[0]}"
                )
        else:
            for number, params in enumerate(trials, 1):
                stage = f"Trial {number} of {len(trials)}, " if len(trials) > 1 else ""
                test(
                    number,
                    {**spec, "params": pf.check_forecaster(model, params)},
                    stage,
                    lambda part, number=number: (number - 1 + part) * k / (len(trials) * k + 1),
                )
                if enough() and number < len(trials):
                    notes.append(f"Ended by hand after {number} of {len(trials)} trials.")
                    break
        total, model = len(log), best["spec"]["model"]
        spec, tested, summary = best["spec"], best["tested"], best["summary"]
        progress("Explaining on the last window", None)
        explanation = _explain(panel, tested["last"])
        progress("Learning from all development periods", None)
        fitted = pf.fit_final(panel, spec, tested)
        base = pf.backtest(panel, {**spec, "model": "baseline", "params": {}, "log_target": False}, own=own)
        if spec["steps"]:
            progress("Checking that raw rows give the same history", None)
            _check_history(store, split, spec, panel, code)
        if model == "ets":
            explanation["forms"] = pf.forecast(fitted, panel)[1][:500]

    baseline = core.summarize(base["scores"])
    notes += fitted["model"]["notes"] + scores.advice(metric, spec)
    windows, count, steps = tested["predicted"].shape
    notes += pf.far_values(panel, tested["predicted"].swapaxes(0, 1).reshape(count, windows * steps))
    if total > 1:
        notes.append(f"Best of {total} trials, so its validation score is slightly optimistic.")
    if isinstance(link, again.Picked):
        notes = link.note(metric, tested["scores"]) + notes
    if model != "baseline" and not _beats(summary, baseline, metric, spec):
        said = score_words(metric, spec)
        notes.append(f"By {said}, this model is not better than repeating the last season.")
    if (growth := _growth(panel)) and not log_target and model not in ("baseline", "last_value"):
        notes.append(
            f"The level became {growth:.1f} times as high over this history. If it grows by a percentage, swings "
            "grow too and the range is too narrow: compare with a run on the logarithm (log_target)."
        )
    if fitted["range"] is None:
        notes.append("There are too few errors to give a range around the forecast. Use more windows.")
    unused = [c for c, r in store.table_entry(split["table"])["roles"].items() if r == "feature"]
    if unused:
        notes.append(
            f"Forecasts use past values and the calendar only. Not used: {', '.join(sorted(unused))}."
        )

    with store.new_folder("runs") as work:
        engine = Path(core.__file__).read_bytes()
        (work / "portable.py").write_bytes(engine)
        (work / "portable_forecast.py").write_bytes(Path(pf.__file__).read_bytes())
        if code is not None:
            (work / "steps.py").write_bytes(code)
        if score_code is not None:
            (work / "metrics.py").write_bytes(score_code)
        write_json(work / "model.json", fitted)
        oof = _window_table(panel, spec, tested)
        oof.write_parquet(work / "oof.parquet")
        write_json(
            work / "run.json",
            {
                "created": started,
                "label": label or pf.FORECASTERS[model]["label"],
                "task": "forecasting",
                "model": model,
                "metric": metric,
                "split": split["id"],
                "split_checksum": split["checksum"],
                "strategy": "horizon",
                "table": split["table"],
                "snapshot": split["snapshot"],
                "source_sha256": split["source_sha256"],
                "spec": spec,
                "summary": summary,
                "folds": tested["scores"],
                "baseline": baseline,
                "trials": log,
                "best_trial": best["number"],
                "asked": asked,
                **({"path": path} if plan else {}),
                **again.linked(link, len(log)),
                "tuning": against(search, best["number"], tests, spec, "horizon") if plan else None,
                "suggested_threshold": None,
                "explanation": explanation,
                "curves": _curves(oof, tested, base, panel),
                "rows": split["rows"]["dev"],
                "test_exposed": bool(split["evaluations"]),
                "device": fitted["model"].get(
                    "device", {"requested": "cpu", "actual": "cpu", "reason": None}
                ),
                "seconds": round(time.perf_counter() - clock, 2),
                "peak_memory_mb": round(memory.peak / 2**20),
                "environment": environment(),
                "portable_sha256": core.hashlib.sha256(engine).hexdigest(),
                "notes": notes,
            },
        )
    if keep:
        keep.done()
    again.finished(link)
    return trained(store, "model trained")


def _check_history(store: Store, split: dict, spec: dict, panel: dict, code: bytes | None) -> None:
    """Prove that raw rows lead to the history the model learned from, as they must when it is used."""
    from .training import raw_inputs

    rows = pl.read_parquet(tables.split_file(store, split["id"], "dev"), columns=[ROW], glob=False)
    problem = "they give another history"
    with tempfile.TemporaryDirectory(prefix="lowcodeml-") as folder:
        steps = Path(folder) / "steps.py"
        steps.write_bytes(code or b"")
        try:
            raw = raw_inputs(store, split, spec["inputs"], rows[ROW])
            df = core.apply_steps(raw, spec["steps"], code=steps)[0]
            again = pf.reach(
                pf.build_panel(df, spec["split"], spec["target"]), pf.last_period(panel), spec["split"]
            )
            if again["names"] == panel["names"] and np.allclose(again["y"], panel["y"], equal_nan=True):
                return
        except Exception as error:  # a python step is the user's own code
            problem = str(error)
    raise PipelineError(
        f"This model could not read new rows: {problem.rstrip('.')}. A table step must work on each row alone.",
        "not_scorable",
    )


def _window_table(panel: dict, spec: dict, tested: dict) -> pl.DataFrame:
    """Every validation forecast beside the real value. The range of a window comes from the other windows,
    so checking how often it holds is a fair test."""
    settings, errors = spec["split"], tested["errors"]
    windows, series, horizon = errors.shape
    half = np.full(errors.shape, np.nan)
    for f in range(windows):
        others = np.delete(errors, f, axis=0).reshape(-1, horizon)
        if (widths := pf.range_widths(others)) is not None:
            half[f] = np.array(widths) * tested["unit"][f]
    low, high = tested["predicted"] - half, tested["predicted"] + half
    floor = ~(panel["y"] < 0).any(axis=1)
    low[:, floor] = np.maximum(low[:, floor], 0.0)
    steps = np.arange(1, horizon + 1)
    numbers = np.array(tested["origins"])[:, None] + steps
    out = pl.DataFrame(
        {
            FOLD: np.repeat(np.arange(1, windows + 1), series * horizon),
            pf.SERIES: np.tile(np.repeat(np.array(panel["names"], dtype=object), horizon), windows).tolist(),
            pf.TIME: pf.period_dates(np.repeat(numbers, series, axis=0).ravel(), settings),
            pf.STEP: np.tile(steps, windows * series),
            "actual": tested["actual"].ravel(),
            "predicted": tested["predicted"].ravel(),
            "low": low.ravel(),
            "high": high.ravel(),
        }
    )
    return out.fill_nan(None).filter(pl.col("predicted").is_not_null())


def _curves(oof: pl.DataFrame, tested: dict, base: dict, panel: dict) -> dict:
    """Plot-ready summaries: error by distance, how often the range held, and scores per series."""

    def means(values: np.ndarray, axis: tuple[int, ...]) -> np.ndarray:
        known = np.isfinite(values)
        total = np.where(known, values, 0).sum(axis=axis)
        return np.where(known.any(axis=axis), total / np.maximum(known.sum(axis=axis), 1), np.nan)

    gap, plain = (np.abs(t["predicted"] - t["actual"]) for t in (tested, base))
    held = oof.filter(pl.col("actual").is_not_null() & pl.col("low").is_not_null()).with_columns(
        held=pl.col("actual").is_between("low", "high")
    )
    by_step = dict(held.group_by(pf.STEP).agg(pl.col("held").mean()).iter_rows())
    real, model, simple = np.isfinite(gap).sum(axis=(0, 1)), means(gap, (0, 1)), means(plain, (0, 1))
    steps = [
        {
            "step": s + 1,
            "mae": _number(model[s]),
            "baseline": _number(simple[s]),
            "held": by_step.get(s + 1),
            "rows": int(real[s]),
        }
        for s in range(gap.shape[2])
    ]
    actual = np.abs(tested["actual"])
    size, error, unit = means(actual, (0, 2)), means(gap, (0, 2)), means(np.abs(tested["errors"]), (0, 2))
    order = np.argsort(-np.nan_to_num(size), kind="stable")[:200]
    known = np.isfinite(gap).sum(axis=(0, 2))
    difference = (tested["predicted"] - tested["actual"])[np.isfinite(gap)]
    return {
        "steps": steps,
        "in_range": _number(held["held"].mean()) if held.height else None,
        "range_level": pf.LEVEL,
        "bias": _number(difference.mean()),
        "series": [
            {
                "series": panel["names"][i],
                "rows": int(known[i]),
                "mae": _number(error[i]),
                "wape": _number(error[i] / size[i]) if size[i] else None,
                "mase": _number(unit[i]),
            }
            for i in order
            if known[i]
        ],
        "series_total": len(panel["names"]),
        "level": _level(tested),
    }


def _level(tested: dict) -> dict:
    """How many real values stayed below the forecast, by step. About half when it aims for the middle."""
    real, said = tested["actual"], tested["predicted"]
    known = np.isfinite(real) & np.isfinite(said)
    below = (real <= said) & known
    rows = known.sum(axis=(0, 1))
    shares = np.divide(below.sum(axis=(0, 1)), rows, out=np.full(len(rows), np.nan), where=rows > 0)
    return {"share": _number(below.sum() / max(known.sum(), 1)), "below": [_number(v) for v in shares]}


def _number(value) -> float | None:
    return float(value) if value is not None and np.isfinite(value) else None


_GROUPS = {
    "value ": "recent values",
    "same season": "the same season earlier",
    "average": "recent average and change",
    "change": "recent average and change",
    "steps": "how far ahead",
}


def _explain(panel: dict, fitted: dict, repeats: int = 5) -> dict:
    """What a model that learns from past values relies on, on periods it was not trained on."""
    spec, model = fitted["spec"], fitted["model"]
    out: dict = {"metric": "mase", "rows": 0, "permutation": []}
    if spec["model"] not in pf.LEARNERS:
        return out
    settings, horizon = spec["split"], spec["split"]["horizon"]
    work = pf._to_log(panel, spec)
    y = work["y"]
    start = pf.window_origins(settings)[-1] - panel["first"]
    origins = np.arange(start, y.shape[1] - 1)
    series, at = (a.ravel() for a in np.meshgrid(np.arange(len(y)), origins, indexing="ij"))
    limit = max(20_000 // horizon, 1)
    rng = np.random.default_rng(spec["seed"])
    if len(series) > limit:
        chosen = np.sort(rng.choice(len(series), limit, replace=False))
        series, at = series[chosen], at[chosen]
    x, names, level, unit = pf.past_features(
        work, settings, model["lags"], series, at, model.get("calm", False)
    )
    ahead = np.pad(y, ((0, 0), (0, horizon)), constant_values=np.nan)
    real = ahead[series[:, None], at[:, None] + np.arange(1, horizon + 1)]
    usual = pf.usual_change(y[:, : start + 1], settings["season"])[series][:, None]

    def error(matrix: np.ndarray) -> float:
        made = pf._answer(fitted, matrix).reshape(real.shape) * unit[:, None] + level[:, None]
        gap = np.abs(made - real) / usual
        return float(gap[np.isfinite(gap)].mean())

    known = int((np.isfinite(real) & np.isfinite(level[:, None])).sum())
    if known >= 20:
        reference, groups = error(x), {}
        for j, name in enumerate(names):
            group = next((g for start, g in _GROUPS.items() if name.startswith(start)), "the calendar")
            groups.setdefault(group, []).append(j)
        for group, columns in groups.items():
            worse = []
            for _ in range(repeats):
                mixed = x.copy()
                mixed[:, columns] = x[rng.permutation(len(x))][:, columns]
                worse.append(error(mixed) - reference)
            row = {"feature": group, "importance": float(np.mean(worse)), "sd": float(np.std(worse))}
            out["permutation"].append(row)
        out["permutation"].sort(key=lambda r: -r["importance"])
        out["rows"] = known
    if "gain" in model:
        total = sum(model["gain"]) or 1.0
        shares = sorted(zip(model["columns"], model["gain"], strict=True), key=lambda i: -i[1])
        out["gain"] = [{"feature": n, "share": g / total} for n, g in shares]
    elif "coef" in model:
        pairs = sorted(zip(model["columns"], model["coef"], strict=True), key=lambda i: -abs(i[1]))
        out["coefficients"] = [{"term": n, "coefficient": c} for n, c in pairs[:200]]
        out["scaled"] = True
    return out


# ---- the final test


def test_forecast(store: Store, split: dict, fitted: dict, own: dict | None = None) -> dict:
    """Forecast the locked periods from the development periods, then compare. Opens the test rows."""
    settings = split["settings"]
    history = _panel(store, split)
    columns = [settings["time"], split["target"], *filter(None, [settings["group"]])]
    parts = [
        pl.read_parquet(tables.split_file(store, split["id"], p), columns=columns, glob=False)
        for p in ("dev", "test")
    ]
    whole = pf.reach(pf.build_panel(pl.concat(parts), settings, split["target"]), settings["last"], settings)
    places = [whole["names"].index(n) for n in history["names"]]
    actual = whole["y"][places][:, -settings["horizon"] :]
    predicted, _ = pf.forecast(fitted, history)
    low, high = pf.with_range(fitted, history, predicted)
    known = np.isfinite(actual) & np.isfinite(low)
    return {
        "names": history["names"],
        "actual": actual,
        "predicted": predicted,
        "low": low,
        "high": high,
        "scores": pf.forecast_metrics(
            actual, predicted, pf.usual_change(history["y"], settings["season"]), own
        ),
        "in_range": float(((actual >= low) & (actual <= high))[known].mean()) if known.any() else None,
        "new_series": len(whole["names"]) - len(history["names"]),
    }


def test_simple(store: Store, split: dict, spec: dict, own: dict | None = None) -> dict[str, float]:
    """What repeating the last season scores on the locked periods. `spec` is that of the simple guess."""
    panel = _panel(store, split)
    fitted = pf.fit_final(panel, spec, pf.backtest(panel, spec, own=own))
    return test_forecast(store, split, fitted, own)["scores"]


test_forecast.__test__ = test_simple.__test__ = False  # not pytest tests


# ---- charts


def _rows(times: pl.Series, **columns: np.ndarray) -> list[dict]:
    values = {k: pl.Series(k, np.asarray(v, dtype=float)).fill_nan(None) for k, v in columns.items()}
    return tables.json_rows(pl.DataFrame({pf.TIME: times, **values}))


def _pick(names: list[str], y: np.ndarray, wanted: str | None) -> tuple[int, list[str]]:
    """The place of the wanted series, or of the largest. Also names to choose from, largest first."""
    size = np.where(np.isnan(y), 0, np.abs(y)).sum(axis=1)
    order = [names[i] for i in np.argsort(-size, kind="stable")]
    if wanted is not None and wanted not in names:
        raise PipelineError(f"There is no series '{wanted}'.", "not_found")
    return names.index(wanted if wanted is not None else order[0]), order[:500]


def backtest_view(store: Store, run_id: str | int, series: str | None = None) -> dict:
    """One series with the forecast of every window beside what really happened. After the final evaluation
    the test window is included."""
    from .training import get_run, get_split

    run = _forecasting_run(store, run_id)
    split = get_split(store, run["split"])
    settings, panel = split["settings"], _panel(store, split)
    place, names = _pick(panel["names"], panel["y"], series)
    name, y = panel["names"][place], panel["y"][place]
    horizon, k = settings["horizon"], settings["folds"]
    shown = min(len(y), max(horizon * k + max(3 * settings["season"], 2 * horizon, 24), 60), MAX_POINTS)
    numbers = panel["first"] + np.arange(len(y))
    history = _rows(pf.period_dates(numbers[-shown:], settings), value=y[-shown:])
    oof = pl.read_parquet(store.path / "runs" / run["id"] / "oof.parquet", glob=False)
    mine = oof.filter(pl.col(pf.SERIES) == name)
    windows = [
        {"window": int(f), "points": tables.json_rows(part.drop(FOLD, pf.SERIES))}
        for (f,), part in mine.partition_by(FOLD, as_dict=True, maintain_order=True).items()
    ]
    test = None
    if any(e["run"] == run["id"] and "scores" in e for e in split["evaluations"]):
        fitted = read_json(store.path / "runs" / get_run(store, run["id"])["id"] / "model.json")
        found = test_forecast(store, split, fitted)
        at = found["names"].index(name)
        when = pf.period_dates(pf.last_period(panel) + np.arange(1, horizon + 1), settings)
        test = _rows(when, **{c: found[c][at] for c in ("actual", "predicted", "low", "high")})
    return {
        "run": run["id"],
        "series": name,
        "names": names if settings["group"] else [],
        "series_total": len(panel["names"]),
        "target": split["target"],
        "every": settings["every"],
        "history": history,
        "windows": windows,
        "test": test,
        "level": pf.LEVEL,
    }


def _forecasting_run(store: Store, run_id: str | int) -> dict:
    from .training import get_run

    run = get_run(store, run_id)
    if run["task"] != "forecasting":
        raise PipelineError(f"Run {run['id']} is not a forecast.", "usage")
    return run


def forecast_view(
    store: Store,
    source: str,
    *,
    run: str | int | None = None,
    model: str | None = None,
    series: str | None = None,
) -> dict:
    """The next periods after the end of a table, with the recent past of one series, for a chart."""
    from . import registry
    from .scoring import Scorer
    from .training import get_split

    if run is not None:
        folder = store.path / "runs" / _forecasting_run(store, run)["id"]
    elif model:
        folder = registry.resolve(store, model)
    else:
        raise PipelineError("Choose a run or a registered model.")
    scorer = Scorer(folder)
    if not scorer.forecasts:
        raise PipelineError("This model does not forecast.", "usage")
    settings = scorer.spec["split"]
    lf = tables.source_scan(store, source).rename(
        renames.for_model(store, source, core.read_inputs(scorer.spec))
    )
    out, panel, notes = pf.forecast_rows(scorer.fitted, scorer.frame(lf))
    if not panel["names"]:
        raise PipelineError("No series has recent values, so there is nothing to forecast.", "empty")
    place, names = _pick(panel["names"], panel["y"], series)
    name, y = panel["names"][place], panel["y"][place]
    last = pf.last_period(panel)
    # Looking at a chart must not be a secret look at the locked periods.
    active = store.manifest().get("active_split")
    split = get_split(store) if active else None
    if (
        split
        and split["settings"]["strategy"] == "horizon"
        and split["rows"]["test"]
        and not split["evaluations"]
        and split.get("origins", {}).keys() & tables.origins(tables.table_meta(store, source)).keys()
    ):
        locked = max(last - (split["settings"]["last"] - split["settings"]["horizon"]), 0)
        if locked:
            y = y[: max(len(y) - locked, 0)]
            notes.append(
                "The latest known values are test rows. The forecast uses them, but they are not shown before the final "
                "evaluation."
            )
    shown = min(len(y), max(4 * settings["horizon"], 3 * settings["season"], 24), MAX_POINTS)
    numbers = panel["first"] + np.arange(len(y) - shown, len(y))
    # Periods that are not shown keep their place, so that the chart has a gap there and does not close up.
    hidden = panel["first"] + np.arange(len(y), panel["y"].shape[1])
    horizon, target = settings["horizon"], scorer.spec["target"]
    part = out[place * horizon : (place + 1) * horizon]
    names_of = {
        settings["time"]: pf.TIME,
        target: "predicted",
        f"{target}_low": "low",
        f"{target}_high": "high",
    }
    part = part.select([pl.col(c).alias(n) for c, n in names_of.items() if c in part.columns])
    return {
        "series": name,
        "names": names if settings["group"] else [],
        "series_total": len(panel["names"]),
        "target": target,
        "every": settings["every"],
        "history": _rows(pf.period_dates(numbers, settings), value=y[-shown:] if shown else y[:0]),
        "not_shown": _rows(pf.period_dates(hidden, settings)),
        "forecast": tables.json_rows(part),
        "level": pf.LEVEL,
        "notes": notes,
    }


def _periods_of(every: str) -> str:
    return "steps" if every == "number" else f"periods of {_one(every)}"


def _one(every: str) -> str:
    return every if every[0].isdigit() else f"one {every}"


def _filled(moments: pl.Series, every: str) -> tuple[float, int]:
    """The share of the periods, from the first to the last, that have rows. And how many periods there are."""
    numbers = np.unique(pf.period_numbers(moments, pf.period_settings(moments, every)))
    periods = int(numbers[-1] - numbers[0]) + 1
    return len(numbers) / periods, periods


def _longer_period(moments: pl.Series, every: str) -> tuple[str, float] | None:
    """The shortest longer period in which most periods have rows, and the share that has them."""
    if every not in (*LONGER, "weekday"):
        return None
    for longer in LONGER[LONGER.index("day" if every == "weekday" else every) + 1 :]:
        share, periods = _filled(moments, longer)
        if periods < 8:
            return None
        if share >= ENOUGH:
            return longer, share
    return None


def _share(share: float) -> str:
    return "under 1%" if share < 0.01 else f"{share:.0%}"


def time_pattern(
    store: Store,
    table: str,
    value: str,
    time: str,
    *,
    group: str | None = None,
    series: str | None = None,
    every: str | None = None,
    combine: str | None = "mean",
    gaps: str = "missing",
    where: str | None = None,
) -> dict:
    """Trend, season and autocorrelation of a number over time, for all rows together or one series.

    Data that comes in bursts leaves most short periods empty. Without `every`, a longer period is then chosen. With
    it, the values are shown without a trend or a season, because those would describe the gaps.
    """
    from statsmodels.tsa.seasonal import STL
    from statsmodels.tsa.stattools import acf

    from .explore import doubts, filtered

    lf, scope = filtered(store, table, where)
    schema = lf.collect_schema()
    for column in filter(None, (value, time, group)):
        if column not in schema:
            raise PipelineError(f"No column named '{column}'.", "column_missing")
    if not schema[value].is_numeric():
        raise PipelineError(f"'{value}' is not a number, so it has no trend.")
    df = lf.select(list(dict.fromkeys(filter(None, (time, value, group))))).collect()
    names: list[str] = []
    series_total = 0
    if group:
        sizes = df.group_by(pl.col(group).cast(pl.String)).agg(pl.col(value).abs().sum().alias("n"))
        sizes = sizes.drop_nulls(group).sort(["n", group], descending=[True, False])
        names, series_total = sizes[group].head(500).to_list(), sizes.height
        if series is not None:
            df = df.filter(pl.col(group).cast(pl.String) == series)
            if not df.height:
                raise PipelineError(f"There is no series '{series}'.", "not_found")
            chosen = f"where {where}, {group} {series}" if where else f"{group} {series}"
            _, _, left_out = scope["note"].partition("; ")
            note = f"{df.height:,} of {scope['total']:,} rows{' ' if where else ', '}{chosen}"
            scope |= {"total": df.height, "note": f"{note}; {left_out}" if left_out else note}
    with_blanks = df.drop_nulls(time)
    df = with_blanks.drop_nulls(value)
    codes = doubts(df.lazy(), [value])
    if not df.height:
        raise PipelineError("There are no rows with both a date and a value.", "empty")
    period = pf.period_settings(df[time], every)
    notes, longer = [codes] if codes else [], None
    if gaps == "missing" and period["every"] != "number":
        moments = df[time]
        if isinstance(moments.dtype, pl.Datetime):  # no period is shorter, and far fewer moments are left
            moments = moments.dt.truncate("15m")
        moments = moments.unique()
        filled = _filled(moments, period["every"])[0]
        if filled < ENOUGH:
            longer = _longer_period(moments, period["every"])
        if longer and not every:
            notes.append(
                f"The rows come in bursts: only {_share(filled)} of the {_periods_of(period['every'])} have any. So each "
                f"period is {_one(longer[0])} here. You can choose another length."
            )
            period, longer = pf.period_settings(df[time], longer[0]), None
    settings = {**period, "time": time, "combine": combine, "gaps": gaps}
    panel = pf.build_panel(with_blanks, settings, value)
    raw = panel["y"][0]
    season = pf.EVERY[settings["every"]][0]
    notes += pf.partial_period(df, settings) + pf.blank_values(panel, settings)
    n = len(raw)
    if n < 8:
        raise PipelineError(f"{n} {_periods_of(settings['every'])} are too few to see a pattern.", "too_few")
    known = ~np.isnan(raw)
    share = float(known.mean())
    # Each period has one row, or its rows were put together. Then the words must say how.
    joined = df.height > int(known.sum()) and combine in _MEASURE
    measure = f"{_MEASURE[combine]} {value}" if joined else value
    times = pf.period_dates(panel["first"] + np.arange(n), settings)
    show = slice(-MAX_PATTERN, None)
    if n > MAX_PATTERN:
        notes.append(
            f"The charts show the last {MAX_PATTERN:,} of {n:,} periods. The words above use all of them."
        )
    out = {
        "value": value,
        "measure": measure,
        "time": time,
        "every": settings["every"],
        "combine": combine,
        "season": season,
        "season_name": pf.EVERY[settings["every"]][1],
        "series": series,
        "names": names,
        "series_total": series_total,
        "periods": n,
        "filled": share,
        "enough": share >= ENOUGH,
        "longer": longer[0] if longer else None,
        "scope": scope,
        "notes": notes,
    }
    if share < ENOUGH:
        sentence = (
            f"Only {_share(share)} of the {n:,} {_periods_of(settings['every'])} have a value. That is too few for a "
            "trend or a season, so only the values are shown."
        )
        if longer:
            sentence += f" With {_periods_of(longer[0])}, {_share(longer[1])} have one."
        nothing = np.full(n, np.nan)[show]
        return out | {
            "points": _rows(times[show], value=raw[show], trend=nothing, season=nothing, rest=nothing),
            "effects": [],
            "autocorrelation": [],
            "chance_limit": None,
            "strength": {"trend": None, "season": None},
            "season_p": None,
            "season_shown": False,
            "sentence": sentence,
        }
    y = raw
    if share < 1:
        notes.append(
            f"{int((~known).sum()):,} of {n:,} periods have no value. The trend and the season fill them with a straight "
            "line. The charts leave them open."
        )
        y = np.interp(np.arange(n), np.flatnonzero(known), raw[known])
    seasonal = season > 1 and n >= 2 * season + 1
    if seasonal:
        parts = STL(y, period=season, robust=True).fit()
        trend, cycle, rest = parts.trend, parts.seasonal, parts.resid
    else:
        from statsmodels.nonparametric.smoothers_lowess import lowess

        trend = lowess(y, np.arange(n), frac=0.4, return_sorted=False)
        cycle, rest = np.zeros(n), y - trend
        if season > 1:
            notes.append(f"{n:,} periods are less than two full seasons of {season}, so no season is shown.")

    def strength(part: np.ndarray) -> float:
        whole = float(np.var((part + rest)[known]))
        return max(0.0, 1 - float(np.var(rest[known])) / whole) if whole > 0 else 0.0

    places = _places(times, settings["every"], season)
    effects = [
        {"place": p, "effect": float(cycle[[i for i, q in enumerate(places) if q == p]].mean())}
        for p in sorted({p for p, there in zip(places, known, strict=True) if there}, key=_place_order)
    ]
    varies = float(np.ptp(y)) > 0
    lags = min(max(2 * season + 1, 12), n // 2, 200)
    # Only pairs of periods that both have a value count, so filled gaps cannot look like a memory.
    related = acf(raw, nlags=lags, fft=True, missing="conservative")[1:] if varies else np.zeros(0)
    found = {"trend": strength(trend), "season": strength(cycle) if seasonal else None}
    chance = _season_p(y, season) if seasonal and varies else None
    shown = seasonal and _season_shown(found, chance)
    if seasonal and not shown:  # what is left must not lose a season that nobody is shown
        cycle, rest = np.zeros(n), rest + cycle
    left = np.where(known, rest, np.nan)
    return out | {
        "points": _rows(times[show], value=raw[show], trend=trend[show], season=cycle[show], rest=left[show]),
        "effects": effects if seasonal else [],
        "autocorrelation": [
            {"lag": i, "value": float(v)} for i, v in enumerate(related, 1) if np.isfinite(v)
        ],
        "chance_limit": float(1.96 / np.sqrt(known.sum())),
        "strength": found,
        "season_p": chance,
        "season_shown": shown,
        "sentence": _sentence(measure, settings["every"], trend, found, effects if seasonal else [], chance),
    }


_MEASURE = {"mean": "average", "sum": "total", "last": "last"}
SEASON_LEVEL = 0.01
_WORDS = {
    "month": [
        "January",
        "February",
        "March",
        "April",
        "May",
        "June",
        "July",
        "August",
        "September",
        "October",
        "November",
        "December",
    ],
    "weekday": ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"],
}


def _place_order(place: str) -> tuple:
    for names in _WORDS.values():
        if place in names:
            return names.index(place), place
    return int("".join(c for c in place if c.isdigit()) or 0), place


def _places(times: pl.Series, every: str, season: int) -> list[str]:
    """The name of each period's place in the season, such as March or Monday."""
    if season == 1:
        return ["1"] * times.len()
    if every in ("day", "weekday"):
        return [_WORDS["weekday"][d - 1] for d in times.dt.weekday()]
    if every == "month":
        return [_WORDS["month"][m - 1] for m in times.dt.month()]
    if every == "quarter":
        return [f"Q{q}" for q in times.dt.quarter()]
    if every == "week":
        return [f"Week {w}" for w in times.dt.week()]
    return times.dt.strftime("%H:%M").to_list()


def _season_p(y: np.ndarray, season: int) -> float:
    """The chance of a season this regular when nothing repeats.

    The strength of a season is no proof: averages per month over three years follow noise just as well. Two
    tests share the work. One finds sharp patterns, the other smooth waves. Both allow for a level that
    wanders, which can look like a season for a while.
    """
    found = [_repeats(np.diff(y), season)]
    if len(y) >= 3 * season and season > 2:  # a wandering level can draw two waves, but rarely three
        found.append(_wave(y, season))
    return min(1.0, len(found) * min(found))


def _repeats(change: np.ndarray, season: int) -> float:
    """The QS test: do changes go together with those one and two seasons before?"""
    from scipy.stats import chi2

    d, n = change - change.mean(), len(change)
    whole = float(d @ d)
    lags = [k for k in (season, 2 * season) if n - k >= season // 2 + 2]
    if whole <= 0 or not lags:
        return 1.0
    related = [max(0.0, float(d[k:] @ d[:-k]) / whole) for k in lags]
    if related[0] == 0:
        return 1.0
    score = n * (n + 2) * sum(r**2 / (n - k) for r, k in zip(related, lags, strict=True))
    return float(chi2.sf(score, len(lags)))


def _wave(y: np.ndarray, season: int) -> float:
    """An F test for a wave of one season and its half, next to a curved trend and errors that carry over."""
    from scipy.stats import f as f_distribution

    n = len(y)
    t = np.arange(n)
    turns = [2 * np.pi * k * t / season for k in range(1, min(2, (season - 1) // 2) + 1)]
    plain = np.column_stack([np.ones(n), t / n, (t / n) ** 2])
    full = np.column_stack([plain, *(g(a) for a in turns for g in (np.cos, np.sin))])

    def left(x: np.ndarray, target: np.ndarray) -> np.ndarray:
        return target - x @ np.linalg.lstsq(x, target, rcond=None)[0]

    y = (y - y.mean()) / (y.std() or 1.0)
    rest = left(full, y)
    if rest @ rest < 1e-18 * n:  # an exact wave, or an exact trend
        return 0.0 if left(plain, y) @ left(plain, y) > 1e-9 * n else 1.0
    carry = max(0.0, float(rest[1:] @ rest[:-1] / (rest @ rest)))
    carry = min(1.0, carry + (1 + 4 * carry + full.shape[1]) / n)  # short series make it look too small
    now = [a[1:] - carry * a[:-1] for a in (plain, full, y)]
    without, within = (left(x, now[2]) for x in now[:2])
    extra, free = full.shape[1] - plain.shape[1], n - 1 - full.shape[1]
    ratio = (without @ without - within @ within) / extra / ((within @ within) / free)
    return float(f_distribution.sf(ratio, extra, free))


def _season_shown(found: dict, chance: float | None) -> bool:
    """Whether a season may be called one. The strength alone misleads: noise reaches a third of it."""
    return found["season"] >= 0.3 and chance is not None and chance < SEASON_LEVEL


def _sentence(
    value: str, every: str, trend: np.ndarray, found: dict, effects: list[dict], chance: float | None
) -> str:
    change = trend[-1] - trend[0]
    words = "rose" if change > 0 else "fell"
    out = (
        f"The trend of {value} {words} from {trend[0]:,.4g} to {trend[-1]:,.4g} over {len(trend):,} "
        f"{_periods_of(every)}."
        if found["trend"] >= 0.3
        else f"There is no clear trend in {value}."
    )
    if effects and found["season"] >= 0.3 and not _season_shown(found, chance):
        out += " The averages per season differ, but not more than chance alone can give, so no season is shown to repeat."
    elif effects and _season_shown(found, chance):
        top, bottom = (f(effects, key=lambda e: e["effect"]) for f in (max, min))
        out += (
            f" It repeats with the season: highest at {top['place']} ({top['effect']:+,.4g}), lowest at "
            f"{bottom['place']} ({bottom['effect']:+,.4g})."
        )
    elif effects:
        out += " It has no clear season."
    return out


# ---- in production


def known_rows(raw: pl.DataFrame, dev: pl.DataFrame, settings: dict) -> pl.DataFrame:
    """Input rows of the longest series, to prove that a bundle forecasts the same on another machine."""
    if group := settings["group"]:
        counts = dev[group].cast(pl.String).value_counts().sort(["count", group], descending=[True, False])
        dev = dev.filter(pl.col(group).cast(pl.String) == counts[group][0])
    rows = dev.sort(settings["time"], ROW)[ROW]
    if settings["combine"]:
        rows = rows[np.unique(np.linspace(0, len(rows) - 1, min(200, len(rows))).astype(int)).tolist()]
    return raw.filter(pl.col(ROW).is_in(rows.tail(200).to_list()))


def accuracy_check(scorer, baseline: dict, lf: pl.LazyFrame) -> dict:
    """Has the model kept its accuracy? The last periods of the new rows are forecast from the rows before
    them, and the error is compared with the errors from validation."""
    settings, spec = scorer.spec["split"], scorer.spec
    df = scorer.frame(lf)
    panel = pf.build_panel(df, settings, spec["target"])
    horizon, last = settings["horizon"], pf.last_period(panel)
    history = pf.cut(panel, last - horizon)
    base = {"kind": "forecast", "rows": df.height, "columns": [], "checked": now()}
    least = max(settings["season"], 4)
    if history["y"].shape[1] < least or not (~np.isnan(history["y"])).any():
        return {
            **base,
            "status": "too few rows",
            "message": f"{panel['y'].shape[1]} periods are too few. The check needs the last {horizon} periods and at "
            f"least {least} before them.",
        }
    predicted, _ = pf.forecast(scorer.fitted, history)
    actual = panel["y"][:, -horizon:]
    unit = pf.usual_change(history["y"], settings["season"])
    scores = pf.forecast_metrics(actual, predicted, unit)
    low, high = pf.with_range(scorer.fitted, history, predicted)
    known = np.isfinite(actual) & np.isfinite(low)
    held = float(((actual >= low) & (actual <= high))[known].mean()) if known.any() else None
    usual, worst = float(np.mean(baseline["mase"])), float(np.max(baseline["mase"]))
    status = "alert" if scores["mase"] > 1.5 * worst else "warning" if scores["mase"] > worst else "ok"
    if status == "ok" and held is not None and known.sum() >= 10 and held < 0.5:
        status = "warning"
    gap = np.abs(predicted - actual) / unit[:, None]
    per_series = [
        {"series": n, "mase": float(g[np.isfinite(g)].mean())}
        for n, g in zip(panel["names"], gap, strict=True)
        if np.isfinite(g).any()
    ]
    per_series.sort(key=lambda r: -r["mase"])
    dates = pf.period_dates(np.array([last - horizon + 1, last]), settings).cast(pl.String).to_list()
    notes = pf.partial_period(df, settings)
    if last - horizon < baseline["trained_until"]:
        notes.append("Some of these periods were already known when the model was made. Use newer rows.")
    return {
        **base,
        "status": status,
        "from": dates[0],
        "to": dates[1],
        "scores": scores,
        "usual": usual,
        "worst": worst,
        "in_range": held,
        "range_level": pf.LEVEL,
        "series": per_series[:50],
        "notes": notes,
    }
