"""Forecasting in a project: time windows, backtests, the final test, and the views the charts are drawn from.

The calculations of a run are in portable_forecast.py. This file connects them to the project.
"""

from __future__ import annotations

import contextlib
import functools
import json
import math
import re
import shutil
import tempfile
import time
from collections import Counter
from collections.abc import Callable
from datetime import date
from pathlib import Path

import numpy as np
import polars as pl

from . import (
    as_shown,
    counted,
    further,
    kept,
    networks,
    originals,
    own_code,
    portable_network,
    pretrained,
    scores,
    store_files,
    tuning,
)
from . import data as tables
from . import portable as core
from . import portable_forecast as pf
from .portable import FOLD, ROW, PipelineError
from .project import Store, now, read_json, write_json
from .words import plural

MAX_WINDOWS = 10
BLOCKS = 5  # separate starts that a verdict needs
LEVELS = (0.5, 0.95)  # the share of values a range can be asked to hold
USUAL_HORIZON = {
    **{"second": 60, "10 seconds": 60, "minute": 60, "5 minutes": 144, "10 minutes": 144},
    **{"15 minutes": 96, "30 minutes": 48, "hour": 24, "day": 14, "weekday": 10},
    **{"week": 8, "month": 6, "quarter": 4},
}
MAX_POINTS = 600  # periods in a chart
MAX_PATTERN = 20_000  # periods in the charts of a pattern, which draw no more than the screen can show
GUESSED = 4  # seasons in the average of the last ones
MAX_EVENTS, MAX_AROUND = 50, 30  # names of special days, and days before and after one
WEATHER = re.compile(
    r"temp(erature|_|$)|weather|rain|precip|snow|wind|humid|sunshine|cloud|degree|solar", re.IGNORECASE
)
FAVOUR_ZERO = ("mae", "wape", "mase", "smape")  # with many zeros, the lowest of these can be a forecast of 0
ENOUGH = 0.5  # share of the periods that need a value before a trend or a season is worked out
LONGER = (*pf.WITHIN_A_DAY, "day", "week", "month", "quarter", "year")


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
    if zone := options.get("zone"):
        settings["zone"] = zone
    season, longer = read_seasons(options["season"], settings["every"])
    settings["season"] = season
    if known := options.get("known"):
        settings["known"] = known
    if levels := options.get("levels"):
        settings["levels"] = levels
    panel = pf.build_panel(df, settings, target)
    for column, where in pf.changing(panel):
        raise PipelineError(
            f"'{column}' changes over time in {where}, so it is not fixed. Say that it is known in advance or only "
            "afterwards.",
            "not_fixed",
        )
    if events := read_events(options.get("events")):
        if settings["every"] == "number":
            raise PipelineError("Holidays and events need dates, and this table counts its periods.")
        sides = {k: int(options.get(f"{k}_events") or 0) for k in ("before", "after")}
        if not all(0 <= n <= MAX_AROUND for n in sides.values()):
            raise PipelineError(f"Count 0 to {MAX_AROUND} days before and after an event.")
        settings["events"] = {"days": events, **sides}
    y, every = panel["y"], settings["every"]
    periods = y.shape[1]
    if horizon is None:
        horizon = usual_horizon(every, periods)
    horizon = int(horizon)
    if horizon < 1:
        raise PipelineError("Forecast at least one period ahead.")
    locked = 1 if options["test_size"] else 0
    room = periods // horizon - locked  # windows that fit when no history is left
    delay = int(options.get("delay") or 0)
    if not 0 <= delay <= periods:
        raise PipelineError("The delay is the number of periods that data arrives late: 0 or more.")
    # Periods known at the latest start. Every other start knows less.
    latest = periods - horizon * locked - horizon - delay
    folds, step = _starts(latest, horizon, season, folds, options.get("step"))
    if not 2 <= folds <= 50:
        raise PipelineError("Use 2 to 50 windows.")
    history = latest - step * (folds - 1)
    if history < max(horizon, 4):
        most = min((periods - 4 - delay) // (folds + locked), (periods - delay) // (folds + locked + 1))
        raise PipelineError(
            f"{periods:,} {_periods_of(every)} are too few for {folds} windows{' and a test' if locked else ''} of "
            f"{horizon} each. "
            + (f"Forecast at most {most} ahead" if most > 0 else "Add more history")
            + (", or use fewer windows." if folds > 2 and room > 2 else "."),
            "too_few",
        )
    natural = pf.longer_season(every, season)
    if options["season"] is None and natural and history >= 2 * natural[1]:
        longer = natural[1]
    if longer:
        if history < 2 * longer:
            raise PipelineError(
                f"A second season of {longer} needs two full ones, {2 * longer} periods, before the first window. Here "
                f"are {history}. Leave it out, or use fewer windows.",
                "too_few",
            )
        settings["second_season"] = longer
    settings |= {"horizon": horizon, "folds": folds, "step": step, "delay": delay}
    if levels and len(y) > pf.MOST_PARTS:
        raise PipelineError(
            f"{len(y):,} series are too many to add up. Totals work for {pf.MOST_PARTS:,} at most."
        )
    settings |= {"test_size": horizon / periods if locked else 0, "last": pf.last_period(panel)}
    settings["level"] = _range_level(options.get("level"), len(y) * _separate(settings))

    if few := _rare(panel, settings["last"] - horizon * locked):
        settings["rare"] = [few, len(y)]
    notes = pf.partial_period(df, settings) + pf.blank_values(panel, settings)
    notes += _known_warnings(df, panel, settings)
    if panel.get("twice"):
        notes.append(
            f"The clocks in {settings['zone'].replace('_', ' ')} go back in autumn, so an hour comes twice. Its "
            "values are averaged. The hour that is left out in spring stays blank."
        )
    if levels:
        notes += _adding_up(panel)
    if season > 1 and history < 2 * season:
        notes.append(
            f"The first window has {history} periods before it, less than two seasons of {season}. Models cannot "
            "learn the season well there."
        )
    if _separate(settings) < BLOCKS:
        notes.append(_too_short(settings, latest))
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


def check_levels(
    levels: str | list[str] | None, columns: list[str], roles: dict, combine: str | None
) -> list[str]:
    """The columns to show totals by, in order."""
    levels = [levels] if isinstance(levels, str) else list(levels or [])
    if not levels:
        return []
    if "group" not in roles:
        raise PipelineError(
            "Totals add up several series, and this table has one. Give the column that names the series the use "
            "'group'.",
            "no_group",
        )
    for column in levels:
        if column not in columns:
            raise PipelineError(f"There is no column '{column}' to show totals by.", "not_found")
        if used := next((r for r in ("target", "time", "group") if roles.get(r) == column), None):
            why = {
                "target": "it is what you forecast",
                "time": "it is the date",
                "group": "it names the series, which are the parts",
            }[used]
            raise PipelineError(
                f"There are no totals by '{column}': {why}. Choose a column above it, such as a region."
            )
    if len(set(levels)) < len(levels):
        raise PipelineError("A column is named twice in the totals.")
    if combine == "mean":
        raise PipelineError(
            "Averages do not add up: the average of a region is not the sum of the averages of its shops. Join the rows "
            "of a period by adding them up, or leave the totals out.",
            "averages",
        )
    return levels


def _adding_up(panel: dict) -> list[str]:
    """What to know before series are added up."""
    y, notes = panel["y"], []
    known = y[~np.isnan(y)]
    if len(known) and known.min() >= 0 and known.max() <= 1 and (known % 1 != 0).any():
        notes.append(
            "All values lie between 0 and 1, so they may be shares or rates. Those do not add up: the totals only make "
            "sense for amounts."
        )
    first, last = np.argmax(~np.isnan(y), axis=1), y.shape[1] - 1 - np.argmax(~np.isnan(y[:, ::-1]), axis=1)
    at = np.arange(y.shape[1])
    if gaps := int((np.isnan(y) & (at > first[:, None]) & (at < last[:, None])).sum()):
        notes.append(
            f"In {gaps:,} periods a series has no value. In the totals it counts with its last known one."
        )
    for column, values in panel["levels"].items():
        if blank := sum(not v for v in values):
            notes.append(f"{blank:,} series have no '{column}'. They are added up as 'blank'.")
        if len(set(values)) == len(values) > 1:
            notes.append(f"Each '{column}' has one series only, so the totals by it say nothing new.")
    return notes


def read_seasons(given: int | str | list | None, every: str) -> tuple[int, int]:
    """The periods in a season, and in a second and longer one: 24, "24, 168" or [24, 168]. 0: no second one."""
    if given is None:
        return pf.EVERY[every][0], 0
    parts = re.split(r"[\s,;]+", given.strip()) if isinstance(given, str) else given
    try:
        found = [int(p) for p in (parts if isinstance(parts, list | tuple) else [parts])]
    except ValueError:
        raise PipelineError(
            f"Write a season as a number of periods, such as 24, or 24, 168. Not '{given}'."
        ) from None
    if not 1 <= len(found) <= 2 or not 1 <= found[0] <= 400:
        raise PipelineError(
            "A season has 1 to 400 periods, and there can be a second, longer one. Use 1 for no season."
        )
    if len(found) == 1:
        return found[0], 0
    short, longer = found
    if short < 2 or longer <= short or longer % short or longer > pf.MAX_SEASON:
        raise PipelineError(
            f"The second season must hold the first one a whole number of times, such as 24 and 168. Not {short} and "
            f"{longer}."
        )
    return short, longer


def read_events(given: str | dict | list | None) -> list[list[str]]:
    """Dates with a name, from pasted lines such as "2024-12-25 Christmas", or from pairs. Sorted, each once."""
    if not given:
        return []
    if isinstance(given, str):
        pairs = [
            [*re.split(r"[\s,;]+", line.strip(), maxsplit=1), ""][:2]
            for line in given.splitlines()
            if line.strip()
        ]
    else:
        pairs = list(given.items()) if isinstance(given, dict) else [tuple(p) for p in given]
    found = set()
    for number, (day, name) in enumerate(pairs, 1):
        text, name = str(day).strip(), " ".join(str(name).strip(' \t,;"').split())
        if turned := re.fullmatch(r"(\d{1,2})\.(\d{1,2})\.(\d{4})", text):
            text = "{2}-{1:0>2}-{0:0>2}".format(*turned.groups())
        try:
            text = date.fromisoformat(text[:10]).isoformat()
        except ValueError:
            if number == 1 and isinstance(given, str) and not any(c.isdigit() for c in text):
                continue  # the names of the columns, copied along
            raise PipelineError(
                f"Line {number} of the events starts with '{text}', which is not a date. Write the date first, "
                "such as 2024-12-25 Christmas.",
                "events",
            ) from None
        if not name:
            raise PipelineError(f"Line {number} of the events has a date without a name, {text}.", "events")
        found.add((text, name))
    if len({name for _, name in found}) > MAX_EVENTS:
        raise PipelineError(
            f"The events have more than {MAX_EVENTS} different names. Give the same day the same name every year, "
            "without the year in it.",
            "events",
        )
    return [list(pair) for pair in sorted(found)]


def _weather(settings: dict) -> str:
    """Said when a column that is known in advance looks like weather."""
    found = [f"'{c}'" for c, use in settings.get("known", {}).items() if use == "ahead" and WEATHER.search(c)]
    if not found:
        return ""
    return (
        f"{' and '.join(found)} looks like weather. The table holds the weather that came, but for the days to forecast "
        "you only have a weather forecast, so the score is too good. Use old weather forecasts here, or say that it is "
        "known only afterwards."
    )


def _known_warnings(df: pl.DataFrame, panel: dict, settings: dict) -> list[str]:
    """What to think about before columns and special days are trusted."""
    notes = []
    if said := _weather(settings):
        notes.append(said)
    for column, use in settings.get("known", {}).items():
        gone = df[column].null_count() if df[column].dtype != pl.String else 0
        if use == "ahead" and gone:
            notes.append(
                f"'{column}' is blank in {gone:,} rows. A forecast needs its value for every coming period."
            )
    if events := settings.get("events"):
        end = pf.window_origins(settings)[0]
        met = pf.event_periods({**settings, "events": {**events, "before": 0, "after": 0}})
        rare = [name for name, at in met.items() if ((at >= panel["first"]) & (at <= end)).sum() == 0]
        if rare:
            some = ", ".join(rare[:5]) + (f" and {len(rare) - 5} others" if len(rare) > 5 else "")
            notes.append(
                f"No model can know what these days do, because they do not occur before the first window: {some}."
            )
    return notes


def _rare(panel: dict, until: int) -> int:
    """How many series are 0 in more than half of the periods known up to `until`, such as items that seldom sell."""
    y = panel["y"][:, : until - panel["first"] + 1]
    known = (~np.isnan(y)).sum(axis=1)
    return int(((y == 0).sum(axis=1) > known / 2).sum())


def mostly_rare(settings: dict) -> bool:
    """Whether a forecast of 0 would win by the usual scores."""
    few, of = settings.get("rare") or (0, 1)
    return few > of / 2


def _totals(actual: np.ndarray, predicted: np.ndarray, settings: dict) -> dict | None:
    """What was forecast in all and what really came, over the periods where both are known. Only for amounts: prices
    and rates do not add up."""
    both = np.isfinite(actual) & np.isfinite(predicted)
    if settings["combine"] == "mean" or not both.any() or (actual[both] < 0).any():
        return None
    return {"forecast": float(predicted[both].sum()), "real": float(actual[both].sum())}


def off_in_total(totals: dict | None) -> bool:
    """Whether the forecast adds up to under half or over twice of what really came."""
    if not totals:
        return False
    made, real = totals["forecast"], totals["real"]
    return made < real / 2 or made > 2 * real


def total_words(totals: dict) -> str:
    made, real = totals["forecast"], totals["real"]
    return f"Forecast {made:,.6g} in all, and {real:,.6g} came" + (f": {made / real:.0%}." if real else ".")


def _starts(latest: int, horizon: int, season: int, folds: int | None, step: int | None) -> tuple[int, int]:
    """How many starts to try from, and how many periods lie between them.

    A step that shares no factor with the season moves through its places, so that not every start is at midnight."""
    if step is not None and int(step) < 1:
        raise PipelineError("There is at least one period between two starts.")

    def fit(by: int, before: int) -> int:
        return (latest - before) // by + 1 if latest >= before else 0

    def least(seasons: int) -> int:
        return max(seasons * season if season > 1 else 0, horizon, 6)

    before = least(3) if fit(horizon, least(3)) >= 2 else least(2)
    if step is None:
        step = max(horizon, math.ceil(season / 10))
        while math.gcd(step, season) > 1:
            step += 1
        if fit(step, before) < min(BLOCKS, folds or BLOCKS):
            step = horizon
    if folds is None:
        folds = min(MAX_WINDOWS, max(fit(int(step), before), 2))
    return int(folds), int(step)


def _separate(settings: dict) -> int:
    """How many starts count as separate evidence."""
    return len(set(pf.window_blocks(settings)))


def _too_short(settings: dict, latest: int) -> str:
    horizon, season = settings["horizon"], settings["season"]
    room = (latest - max(3 * season if season > 1 else 0, horizon, 6)) // horizon + 1
    found = _separate(settings)
    why = f"A verdict needs {BLOCKS} separate starts, each at least {horizon} periods after the one before"
    if room >= BLOCKS:
        return f"{why}, and these windows have {found}. Use more windows, or a longer step between them."
    return (
        f"This history is too short for a verdict. {why}, and there is room for {max(room, found, 0)}. A model can "
        "still be trained, but whether it is better than a simple guess can then be chance."
    )


def _range_level(wanted: float | None, evidence: int) -> float:
    """The share of values that the range should hold. A high one needs many errors to be measured at all."""
    if wanted is None:
        return pf.LEVEL
    if not LEVELS[0] <= wanted <= LEVELS[1]:
        raise PipelineError(f"The range can hold from {LEVELS[0]:.0%} to {LEVELS[1]:.0%} of the values.")
    needed = math.ceil(round(1 / (1 - wanted), 6))
    if wanted > pf.LEVEL and evidence < needed:
        raise PipelineError(
            f"A range for {wanted:.0%} of the values needs {needed} separate starts, counted over all series. Here are "
            f"{evidence}. Use a lower share, or more windows."
        )
    return float(wanted)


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
    return {c: core.read_as(types[c]) for c in types if c in needed}, kept[::-1]


# ---- the simple guesses


def _seasons(settings: dict) -> dict[str, int]:
    """The seasons a simple guess can repeat, by name. Hours follow the day and also the week."""
    season, seconds = settings["season"], pf.EVERY[settings["every"]][2]
    if season < 2:
        return {}
    usual, name, _ = pf.EVERY[settings["every"]]
    found = {name if season == usual else "season": season}
    natural = {}
    if seconds and seconds < 86400:
        names = {"hour": 3600} if settings["every"] in pf.FINE else {}
        natural = {k: s // seconds for k, s in {**names, "day": 86400, "week": 7 * 86400}.items()}
        natural = {k: n for k, n in natural.items() if 1 < n <= pf.MAX_SEASON}
    if (longer := settings.get("second_season")) and longer not in natural.values():
        found["longer season"] = longer
    for word, length in natural.items():
        if length not in found.values():
            found.setdefault(word, length)
    return found


def simple_guesses(settings: dict, first: int) -> tuple[list[dict], list[str]]:
    """The forecasts that anybody could make without a model, and the names of those that lack the history.
    `first` is the first known period. All of them have to be possible from the earliest start."""
    known = pf.window_origins(settings)[0] - first + 1
    guesses = [{"model": "last_value", "params": {}, "label": "repeating the last value"}]
    lacking = []
    for name, length in _seasons(settings).items():
        plain = {"model": "season_average", "params": {"seasons": 1, "periods": length}}
        if length == settings["season"]:
            plain = {"model": "baseline", "params": {}}
        average = {"model": "season_average", "params": {"seasons": GUESSED, "periods": length}}
        for guess, label, needs in (
            (plain, f"repeating the last {name}", 1),
            (average, f"the average of the last {GUESSED} {name}s", 2),
        ):
            if known >= needs * length:
                guesses.append({**guess, "label": label})
            else:
                lacking.append(label)
    return guesses, lacking


def best_guess(panel: dict, spec: dict, own: dict | None = None) -> tuple[dict, dict]:
    """The simple guess with the best score over all starts, and its backtest."""
    guesses, lacking = simple_guesses(spec["split"], panel["first"])
    metric, found = spec["metric"], []
    for guess in guesses:
        tested = pf.backtest(panel, {**spec, **plain(guess)}, own=own)
        summary = core.summarize(tested["scores"])
        loss = core.mean_loss(metric, summary, spec) if metric in summary else math.inf
        found.append((loss, guess, tested, summary))
    _, best, tested, _ = min(found, key=lambda f: f[0])
    others = [{"label": g["label"], "score": s.get(metric, {}).get("mean")} for _, g, _, s in found]
    return {**best, "all": others, "too_short_for": lacking}, tested


def plain(guess: dict) -> dict:
    return {"model": guess["model"], "params": guess["params"], "log_target": False}


def guess_of(run: dict) -> dict:
    """The simple guess that a run was compared with. Runs from before there were several repeated the last season."""
    return run.get("guess") or {"model": "baseline", "params": {}, "label": "repeating the last season"}


def is_guess(run: dict) -> bool:
    """Whether a run is itself the simple guess, so that comparing the two says nothing."""
    guess, spec = guess_of(run), run["spec"]
    given = {**pf.FORECASTERS[guess["model"]]["params"], **guess["params"]}
    return run["model"] == guess["model"] and spec["params"] == given and not spec["log_target"]


# ---- is it better, or is it chance?


def _t_range(values: np.ndarray, settings: dict, level: float = 0.95) -> tuple[float, float, float] | None:
    """The average over the blocks with its t range. None for fewer than `BLOCKS` blocks."""
    from scipy.stats import t

    use, blocks = np.isfinite(values), np.array(pf.window_blocks(settings))
    kept = [b for b in np.unique(blocks) if use[blocks == b].any()]
    if (count := len(kept)) < BLOCKS:
        return None
    means = np.array([values[use & (blocks == b)].mean() for b in kept])
    # Starts closer than one forecast length share periods, also with the next block. The spread between the blocks
    # is then smaller than chance would have it. How much smaller follows from the periods they share: without this,
    # two equally good forecasts were called different twice as often as promised.
    origins, horizon = np.array(pf.window_origins(settings)), settings["horizon"]
    covers = (np.arange(origins[-1] - origins[0] + horizon) - (origins - origins[0])[:, None]) // horizon == 0
    parts = np.stack([covers[use & (blocks == b)].mean(axis=0) for b in kept])
    shared = parts @ parts.T
    seen = (np.trace(shared) / count - shared.mean()) / (count - 1)
    wider = math.sqrt(shared.mean() / seen)
    middle = float(means.mean())
    half = float(wider * t.ppf((1 + level) / 2, count - 1) * means.std(ddof=1) / math.sqrt(count))
    return middle, middle - half, middle + half


def judge(spec: dict, mine: list[dict], theirs: list[dict]) -> dict:
    """Better, unclear or worse than the simple guess, from the scores per start. None when there are too few."""
    metric, settings = spec["metric"], spec["split"]
    apart = np.array(
        [
            core.loss(metric, a[metric], spec) - core.loss(metric, b[metric], spec)
            if metric in a and metric in b
            else np.nan
            for a, b in zip(mine, theirs, strict=True)
        ]
    )
    out: dict = {"answer": None, "blocks": _separate(settings), "needed": BLOCKS}
    if (found := _t_range(apart, settings)) is None:
        return out
    middle, low, high = found
    answer = "better" if high < 0 else "worse" if low > 0 else "unclear"
    return out | {"answer": answer, "difference": middle, "low": low, "high": high}


def _deciding(tested: dict, settings: dict) -> dict | None:
    """The start that makes up more than a quarter of the whole error, and more than twice its share."""
    gaps = np.abs(tested["predicted"] - tested["actual"])
    size = np.nansum(gaps, axis=(1, 2))
    total = float(size.sum())
    if total <= 0 or len(size) < BLOCKS:
        return None
    at = int(size.argmax())
    share = float(size[at] / total)
    if share <= max(0.25, 2 / len(size)):
        return None
    first = tested["origins"][at] + pf.delay_of(settings) + 1
    return {"window": at + 1, "share": share, "from": _date(first, settings)}


def _date(period: int, settings: dict) -> str:
    said = str(pf.period_dates(np.array([period]), settings)[0])
    within_a_day = settings["every"] in pf.WITHIN_A_DAY
    return said.removesuffix(":00") if within_a_day else said.removesuffix(" 00:00:00")


def tried(run_like: dict, tested: dict, base: dict, settings: dict) -> dict:
    """From when to when it was tried, the scores per start beside the guess, and the start that decides."""
    metric, delay = run_like["metric"], pf.delay_of(settings)
    starts = [
        {"from": _date(o + delay + 1, settings), "block": b, "score": a.get(metric), "guess": g.get(metric)}
        for o, b, a, g in zip(
            tested["origins"], pf.window_blocks(settings), tested["scores"], base["scores"], strict=True
        )
    ]
    return {"starts": starts, "decides": _deciding(tested, settings)}


def zero_words(settings: dict) -> str:
    few, of = settings["rare"]
    return (
        f"{few:,} of {of:,} series are 0 in more than half of their periods."
        if of > 1
        else ("More than half of the values are 0.")
    )


def verdict_words(run: dict) -> str:
    """How sure it is that a run beats the simple guess, in a sentence or two. Nothing for runs from before."""
    found = run.get("tried")
    if not found or "answer" not in found:
        return ""
    from .training import _beats, score_words

    starts, metric = found["starts"], run["metric"]
    text = f"Tried from {len(starts)} starts between {starts[0]['from']} and {starts[-1]['from']}"
    better = _beats(run["summary"], run["baseline"], metric, run["spec"])
    way = "better" if better else "worse"
    if found["answer"] is None:
        return f"{text}. Too few separate starts for a verdict: {found['blocks']}, where {found['needed']} are needed."
    said = f"clearly {found['answer']}" if found["answer"] != "unclear" else f"{way}, but this can be chance"
    if found["answer"] == "better" and (count := len(run.get("trials") or [])) > 1:
        said = f"better, as the best of {count:,} trials, so this is less sure than for a single one"
    return f"{text}. By {score_words(metric, run['spec'])}: {said}."


# ---- training


def _columns(split: dict) -> list[str]:
    """What a forecast reads from its table."""
    settings = split["settings"]
    named = [settings["time"], split["target"], *filter(None, [settings["group"]])]
    return list(dict.fromkeys([*named, *settings.get("known", {}), *settings.get("levels", [])]))


def _panel(store: Store, split: dict) -> dict:
    """The development periods. Periods without any row at their end still count as time that passed."""
    settings = split["settings"]
    columns = _columns(split)
    df = store_files.read(tables.split_file(store, split["id"], "dev"), columns)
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
    graphs: dict[str, dict] | None = None,
    advised: dict | None = None,
    link: further.Picked | further.Earlier | None = None,
    settings_from: dict | None = None,
    asked: dict | None = None,
) -> dict:
    """Test one setting, each in `trials` or those of a search on every window, then learn from all development
    periods."""
    from . import origin
    from .training import (
        PeakMemory,
        _beats,
        _code_sha,
        _enough,
        _usual_label,
        against,
        edge_note,
        environment,
        network_of,
        score_words,
        trained,
    )

    started, clock = now(), time.perf_counter()
    metric = metric or "mae"
    mine, notes = scores.for_training(store, metric, "forecasting", None)
    scores.check_metric(metric, "forecasting", None, mine)
    settings, target = split["settings"], split["target"]
    needed = set(_columns(split))
    inputs, steps = history_plan(split["steps"], needed, split["types"])
    spec = {
        "task": "forecasting",
        "target": target,
        "target_type": core.read_as(tables.types_after(split["steps"], split["types"]).get(target, "number")),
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
        **({"networks": graphs} if graphs else {}),
    }
    if "pretrained" in {model, *(name for t in trials for name in t.get("models") or ())}:
        spec["pretrained"] = pretrained.ready()
    code = own_code.approved(store.path / "steps.py") if split["code_sha256"] else None
    if code is not None and _code_sha(store, split["steps"]) != split["code_sha256"]:
        raise PipelineError("steps.py changed after this split was made. Create a new split.", "stale_split")
    own, score_code = scores.scorers(store, spec), scores.code_bytes(store, spec)
    progress("Loading rows", None)
    panel = _panel(store, split)
    k, enough = settings["folds"], _enough(progress)
    guess, base = best_guess(panel, spec, own)
    aim = core.mean_loss(metric, core.summarize(base["scores"]), spec)

    with PeakMemory() as memory, portable_network.watched_by(progress.round):
        log, best, tests, leaders = [], None, {}, {}
        several = plan or len(trials) > 1
        words = score_words(metric, spec)
        about = further.head(asked, plan, split, mine, label, graphs or {}, link)
        keep = kept.Kept(store, getattr(progress, "trials", None), metric, words, about) if several else None
        if isinstance(link, further.Earlier):
            link.check(split, mine)

        def test(number: int, trial: dict, stage: str, share: Callable[[float], float]) -> float:
            """Test one setting on every window. Returns its loss."""
            nonlocal best
            begun, said = time.perf_counter(), []

            def tested_alone(one: dict, stage: str = stage, part: float = 1.0, before: float = 0.0) -> dict:
                """One model on every window, and its loss."""
                key = json.dumps(one["params"], sort_keys=True)
                if (had := leaders.get(one["model"])) and had["key"] == key:
                    return had
                tested = pf.backtest(
                    panel,
                    one,
                    lambda done, of: progress(
                        f"{stage}window {done} of {of}", share(before + part * done / of)
                    ),
                    own,
                    lambda window, of, done, series: _say_series(
                        lambda text, _: progress(text, share(before + part * (window + done / series) / of)),
                        f"{stage}window {window + 1} of {of}",
                        done,
                        series,
                    ),
                )
                summary = core.summarize(tested["scores"])
                if metric not in summary:
                    raise PipelineError(scores.missing_words(metric, spec).replace("fold", "window"))
                loss = core.mean_loss(metric, summary, spec)
                found = {"key": key, "tested": tested, "loss": loss}
                if "average" in (model, *(["average"] if plan and plan.stack else [])) and (
                    had is None or loss < had["loss"]
                ):
                    leaders[one["model"]] = found
                return found

            if trial["model"] == "average":
                members = pf.members_of(trial)
                each = [
                    tested_alone(one, f"{stage}{_short(one['model'])}, ", 1 / len(members), i / len(members))
                    for i, one in enumerate(members)
                ]
                trial, said = _members_worth(trial, [e["loss"] for e in each], aim, guess, metric)
                stay = set(trial["params"]["models"])
                tested = pf.average_tests(
                    [e["tested"] for e, one in zip(each, members, strict=True) if one["model"] in stay],
                    trial,
                    own,
                )
            else:
                tested = tested_alone(trial)["tested"]
            summary = core.summarize(tested["scores"])
            mean, sd = summary[metric]["mean"], summary[metric]["sd"]
            entry = {"trial": number, "params": trial["params"], "mean": mean, "sd": sd}
            entry["folds"] = [one[metric] for one in tested["scores"]]
            entry |= {k: summary[metric][k] for k in ("size",) if k in summary[metric]}
            entry["seconds"] = round(time.perf_counter() - begun, 3)
            log.append(entry | ({"model": trial["model"]} if plan else {}))
            loss, tests[number] = core.mean_loss(metric, summary, spec), tested["scores"]
            if best is None or loss < best["loss"]:
                best = {"number": number, "spec": trial, "tested": tested, "summary": summary, "loss": loss}
                best["notes"] = said
            if keep:
                keep.add(entry, trial["model"], loss)
            return loss

        if plan:
            standards = {m: pf.check_forecaster(m, plan.fixed_of(m)) for m in plan.models}
            if graphs:  # the search starts from the settings in the drawing
                standards[plan.models[0]] |= networks.drawn_settings(graphs, plan.space[plan.models[0]])
            problem = None
            notes += [f"Not tried: {one['why']}" for one in plan.unfit]
            notes += [tuning.starts_words(plan.starts)] if plan.starts else []

            def new() -> tuning.Search:
                return tuning.Search(plan, standards, {}, seed)

            def params_of(trial: tuning.Trial) -> dict:
                return pf.check_forecaster(trial.model, standards[trial.model] | trial.params)

            search, waiting = new(), []
            if link:
                search, waiting = further.take_up(
                    new, link, lambda t: {"params": params_of(t), "prep": {}}, metric, spec, seed
                )
                most, waiting = waiting, waiting[: max(0, plan.trials - len(link.trials))]
                if len(most) > len(waiting):
                    search.forget(most[len(waiting) :])
            keep.clock = lambda: search.seconds
            if link:
                keep.head |= {} if search.exact else {"adopted": True}
                further.write_down(keep, link, search)
                old, writer, keep = link.best, keep, None
                test(
                    old["trial"],
                    {**spec, "model": old["model"], "params": old["params"]},
                    f"Testing the best trial of {link.name} again, ",
                    lambda part: None,
                )
                device = further.device_of(best["tested"]["last"])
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
            settled = lambda t: pf.check_forecaster(t.model, standards[t.model] | t.params)  # noqa: E731
            if together := search.stack(
                settled, "average", {m: pf.FORECASTERS[m]["params"] for m in plan.models}
            ):
                try:
                    params = pf.check_forecaster("average", together.params)
                    stage = "The best models averaged, "
                    test(
                        together.number + 1,
                        {**spec, "model": "average", "params": params},
                        stage,
                        lambda _: 0.95,
                    )
                except PipelineError as error:
                    notes.append(str(error))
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
        if graphs:  # the run keeps the one drawing it learned with
            ref = spec["params"]["network"]
            spec = best["spec"] = {**spec, "networks": {ref: graphs[ref]}}
        notes += best["notes"]
        progress("Explaining on the last window", None)
        explanation = _explain(panel, tested["last"])
        progress("Learning from all development periods", None)
        fitted = pf.fit_final(
            panel,
            spec,
            tested,
            lambda done, of: _say_series(progress, "Learning from all development periods", done, of),
        )
        if spec["steps"]:
            progress("Checking that raw rows give the same history", None)
            _check_history(store, split, spec, panel, code)
        explanation |= _found(fitted, panel)

    known = tables.known_before(store, split["table"], target)
    read = [c for c in _columns(split) if c != target and c not in known]
    notes += [
        f"'{s['column']}': {s['evidence']}" for s in origin.with_chosen(store, split["table"], read, [])
    ]
    baseline = core.summarize(base["scores"])
    notes += fitted["model"]["notes"] + scores.advice(metric, spec)
    windows, count, steps = tested["predicted"].shape
    notes += pf.far_values(panel, tested["predicted"].swapaxes(0, 1).reshape(count, windows * steps))
    if total > 1:
        notes.append(f"Best of {total} trials, so its validation score is slightly optimistic.")
    itself = is_guess({"model": model, "spec": spec, "guess": guess})
    if settings_from:
        notes = [further.chosen_words(settings_from), *notes]
    if isinstance(link, further.Picked):
        notes = link.note(metric, tested["scores"]) + notes
    if not itself and not _beats(summary, baseline, metric, spec):
        said = score_words(metric, spec)
        notes.append(f"By {said}, this model is not better than {guess['label']}.")
    verdict = tried({"metric": metric}, tested, base, settings)
    verdict |= {} if itself else judge(spec, tested["scores"], base["scores"])
    if day := verdict["decides"]:
        notes.append(
            f"The forecast from {day['from']} makes up {day['share']:.0%} of the whole error. Look at what happened "
            "there before you compare models."
        )
    if (growth := _growth(panel)) and not log_target and model not in ("baseline", "last_value"):
        notes.append(
            f"The level became {growth:.1f} times as high over this history. If it grows by a percentage, swings "
            "grow too and the range is too narrow: compare with a run on the logarithm (log_target)."
        )
    if fitted.get("totals"):
        added = pf.total_tests(panel, settings, tested) | {"origins": tested["origins"]}
        sums = _total_table(panel, settings, added)
        if few := [pf.total_name(k, "") for k, w in fitted["totals"].items() if w is None]:
            notes.append(f"There are too few errors to give a range around the totals ({', '.join(few)}).")
    totals = _totals(tested["actual"], tested["predicted"], settings)
    if off_in_total(totals):
        notes.append(
            f"{total_words(totals)} Do not plan stock or staff with it. Choose by RMSE, or with your own costs, and aim for "
            "the average."
        )
    if mostly_rare(settings) and metric in FAVOUR_ZERO:
        notes.append(f"{zero_words(settings)} By {score_words(metric, spec)}, a forecast of 0 would do well.")
    if fitted["range"] is None:
        notes.append("There are too few errors to give a range around the forecast. Use more windows.")
    notes += _not_read(store, split, spec)

    tuned = against(search, best["number"], tests, spec, "horizon") if plan else None
    if plan and (said := edge_note(tuned, best["number"], log, model)):
        notes.append(said)

    with store.new_folder("runs") as work:
        engine = Path(core.__file__).read_bytes()
        (work / "portable.py").write_bytes(engine)
        (work / "portable_forecast.py").write_bytes(Path(pf.__file__).read_bytes())
        if any(one["model"]["kind"] == "graph" for one in pf.fitted_members(fitted)):
            shutil.copyfile(portable_network.__file__, work / "portable_network.py")
        if pretrained.used_by(fitted["model"]):
            shutil.copyfile(pretrained.engine.__file__, work / "portable_chronos.py")
        if code is not None:
            (work / "steps.py").write_bytes(code)
        if score_code is not None:
            (work / "metrics.py").write_bytes(score_code)
        write_json(work / "model.json", fitted)
        oof = _window_table(panel, spec, tested)
        store_files.write(store, oof, work / "oof")
        behind = originals.remember(store, split["snapshot"], fitted["spec"], work)
        if fitted.get("totals"):
            store_files.write(store, sums, work / "totals")
        write_json(
            work / "run.json",
            {
                **behind,
                "created": started,
                "label": label or (_usual_label(model, spec) if graphs else pf.named(spec)),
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
                "guess": guess,
                "tried": verdict,
                **({"totals": totals} if totals else {}),
                "trials": log,
                "best_trial": best["number"],
                "asked": asked,
                **({"drawings": graphs} if graphs else {}),
                **({"path": path} if plan else {}),
                **further.linked(link, len(log)),
                **({"settings_from": settings_from} if settings_from else {}),
                "tuning": tuned,
                "suggested_threshold": None,
                "explanation": explanation,
                "curves": _curves(oof, tested, base, panel, settings)
                | (_total_curves(panel, added, sums, oof) if fitted.get("totals") else {}),
                "rows": split["rows"]["dev"],
                "test_exposed": bool(split["evaluations"]),
                **({"learning": fitted["model"]["learning"]} if "learning" in fitted["model"] else {}),
                **(
                    {
                        "network": network_of(fitted),
                        "training_advice": networks.training_advice(spec, fitted["model"]),
                    }
                    if graphs
                    else {}
                ),
                **networks.because(advised, spec["params"]),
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
    further.finished(link)
    return trained(store, "model trained")


@functools.lru_cache(maxsize=8)
def _look(path: str, split_id: str, log_target: bool, whole: bool) -> dict:
    from .training import get_split

    store = Store(path)
    split = get_split(store, split_id)
    settings = split["settings"]
    spec = {"model": "custom_network", "params": pf.check_forecaster("custom_network", {}), "split": settings}
    spec |= {"seed": 0, "log_target": log_target}
    panel = pf.cut(_panel(store, split), pf.window_origins(settings)[-1])
    about = {"outputs": 1, "target": split["target"], "table": split["table"]}
    if whole:
        made = pf.learning_stretches(pf._to_log(panel, spec), spec, 100)
        inputs = [
            {"name": name, "of": [name], "label": False, "at": at, "plain": True, "blank": None}
            for at, name in enumerate(made["names"])
        ]
        return about | {
            "inputs": inputs,
            "outputs": settings["horizon"],
            "rows": made["count"],
            "ahead": True,
        }
    made = pf.learning_rows(pf._to_log(panel, spec), spec)
    return about | {
        "inputs": [
            {"name": name, "of": [name], "label": False, "at": at}
            for at, name in enumerate(pf.washed_names(made["names"], pf._learn_wash(made["x"])))
        ],
        "rows": len(made["answer"]),
    }


def look(store: Store, split: dict, log_target: bool = False, graph: dict | None = None) -> dict:
    """The columns a drawn network sees when it forecasts: those of the table that ridge and the trees learn from, or, when
    it reads the past in order, the stretches of the past. They are scaled already, so there is nothing to advise."""
    whole = pf.drawn_for_whole(graph or {})
    found = _look(str(store.path.resolve()), split["id"], log_target, whole)
    nothing = {"labels": {}, "tails": [], "bent": [], "target_tail": 0.0, "text": [], "averaged": []}
    return {**found, **nothing, "advice": []}


def _short(model: str) -> str:
    return pf.FORECASTERS[model]["label"].partition(" (")[0]


def _say_series(progress, stage: str, done: int, of: int) -> None:
    """Models that learn series by series can take minutes for one window."""
    if of >= 20 and done % max(of // 50, 1) == 0:
        progress(f"{stage}, series {done:,} of {of:,}", None)


def _members_worth(
    trial: dict, losses: list[float], aim: float, guess: dict, metric: str
) -> tuple[dict, list[str]]:
    """An average without the members that are worse than the simple guess. One weak member spoils it."""
    names = trial["params"]["models"]
    stay = [n for n, loss in zip(names, losses, strict=True) if loss <= aim]
    if len(stay) == len(names):
        return trial, []
    away = [_short(n) for n in names if n not in stay]
    why = f"{' and '.join(away)} {'is' if len(away) == 1 else 'are'} worse than {guess['label']}"
    if len(stay) < 2:
        rest = f"Train {_short(stay[0])} alone" if stay else "Use the simple guess, or try other models"
        raise PipelineError(f"There is nothing to average, because {why}. {rest}.", "nothing_to_average")
    params = {k: v for k, v in trial["params"].items() if k.partition(".")[0] in stay} | {"models": stay}
    return {**trial, "params": params}, [f"Left out of the average: {why}."]


def _found(fitted: dict, panel: dict) -> dict:
    """What the models that treat each series on its own found out about it: the form of smoothing, the orders and
    weights of ARIMA."""
    out: dict = {}
    for one in pf.fitted_members(fitted):
        spec, model = one["spec"], one["model"]
        if spec["model"] == "ets":
            out["forms"] = pf.forecast(one, panel)[1][:500]
        elif spec["model"] == "related":
            out["related"] = {k: model[k] for k in ("names", "lags", "changes", "periods")}
        elif spec["model"] == "arima":
            chosen = list(model["series"].items())[:500]
            out["orders"] = [
                {"series": name, "why": m["why"]}
                if "why" in m
                else {
                    "series": name,
                    "orders": m["orders"],
                    "season": m["season"],
                    "waves": sorted({season for season, _ in m["waves"]}),
                    "periods": m["known"],
                }
                for name, m in chosen
            ]
            out["effects"] = [
                {"series": name, **effect} for name, m in chosen for effect in _effects(m, model, spec)
            ]
    return out


def _effects(mine: dict, model: dict, spec: dict) -> list[dict]:
    """What each column known in advance does to the target, with the range that holds the true value in 95 of 100
    cases if the model is right."""
    target, out = spec["target"], []
    for w in mine.get("weights", []):
        column, _, label = w["name"].partition(" = ")
        known = model.get("known", {}).get(w["name"]) or model.get("known", {}).get(column)
        number = w["name"] in model.get("known", {}) and "middle" in known
        size = 1 / known["spread"] if number else 1.0
        middle, half = w["weight"] * size, 1.96 * w["sure"] * size
        ends = [middle, middle - half, middle + half]
        if spec["log_target"]:
            ends = [float(np.expm1(np.clip(e, -50, 50))) for e in ends]
        middle, low, high = ends
        rows = f"Each {spec['split']['every'] if spec['split']['every'] != 'number' else 'step'} with"
        if number:
            m = known["middle"]
            only_0_and_1 = abs(known["spread"] ** 2 - m * (1 - m)) < 1e-9
            who = f"{rows} {column}" if only_0_and_1 else f"Each 1 more of {column}"
        elif known and column != w["name"]:
            usual = known["labels"][0] or "blank"
            who = f"{rows} {column} = {label}, instead of {usual},"
        elif w["name"].startswith("days "):
            who = f"Each of the {w['name']}"
        else:
            who = f"Each {w['name'].removeprefix('any ')}"
        clear = low > 0 or high < 0
        far = sorted((abs(low), abs(high)))
        size_of = (
            (lambda v: f"{v:.1%}")
            if spec["log_target"]
            else (lambda v: f"{v:,.3g}" if v < 1000 else f"{v:,.0f}")
        )
        way = "raises" if middle > 0 else "lowers"
        said = (
            f"{who} {way} {target} by {size_of(abs(middle))} ({size_of(far[0])} to {size_of(far[1])})."
            if clear
            else f"{who} may change nothing: from {'-' if low < 0 else ''}{size_of(abs(low))} to {size_of(abs(high))}."
        )
        out.append({"name": w["name"], "effect": middle, "low": low, "high": high, "said": said})
    return out


def _not_read(store: Store, split: dict, spec: dict) -> list[str]:
    """Which columns a forecast leaves out: those nobody said when they are known, and those this model cannot use."""
    settings, notes = split["settings"], []
    roles = store.table_entry(split["table"])["roles"]
    if unused := sorted(c for c, r in roles.items() if r == "feature" and c not in settings.get("known", {})):
        notes.append(
            f"Not used: {', '.join(unused)}. To use {'it' if len(unused) == 1 else 'them'}, say when "
            f"{'its value is' if len(unused) == 1 else 'their values are'} known: in advance, or only afterwards."
        )
    can, kinds = pf.reads(spec), [one["model"] for one in pf.members_of(spec)]
    left = [c for c, use in settings.get("known", {}).items() if use not in can]
    left += ["the holidays and events"] if settings.get("events") and not can else []
    if "ets" in kinds and (longer := settings.get("second_season")):
        notes.append(
            f"Exponential smoothing keeps one season, of {settings['season']} periods. It does not know the one of {longer}."
        )
    if left:
        why = (
            " It learns each series alone, from its past and from what is known in advance."
            if "ahead" in can
            else ""
        )
        notes.append(f"This model does not use {', '.join(left)}.{why} Ridge, boosted trees and networks do.")
    if len(kinds) > 1 and can and (alone := [pf.SHORT[m] for m in kinds if not pf.READS.get(m)]):
        notes.append(
            f"In this average, {' and '.join(alone)} {'uses' if len(alone) == 1 else 'use'} no other column."
        )
    if "ahead" in can and (said := _weather(settings)):
        notes.append(said)
    return notes


def _check_history(store: Store, split: dict, spec: dict, panel: dict, code: bytes | None) -> None:
    """Prove that raw rows lead to the history the model learned from, as they must when it is used."""
    from .training import raw_inputs

    rows = store_files.read(tables.split_file(store, split["id"], "dev"), [ROW])
    problem = "they give another history"
    with tempfile.TemporaryDirectory(prefix="lowcodeml-") as folder:
        steps = Path(folder) / "steps.py"
        steps.write_bytes(code or b"")
        try:
            raw = raw_inputs(store, split, spec["inputs"], rows[ROW], spec["steps"])
            df = core.apply_steps(raw, spec["steps"], code=steps)[0]
            again = pf.reach(
                pf.build_panel(df, spec["split"], spec["target"]), pf.last_period(panel), spec["split"]
            )
            if _same(again, panel):
                return
        except Exception as error:  # a python step is the user's own code
            problem = str(error)
    raise PipelineError(
        f"This model could not read new rows: {problem.rstrip('.')}. A table step must work on each row alone.",
        "not_scorable",
    )


def _same(one: dict, other: dict) -> bool:
    """Whether two panels hold the same history."""
    if one["names"] != other["names"] or not np.allclose(one["y"], other["y"], equal_nan=True):
        return False
    return all(
        e["labels"] == other["known"][c]["labels"]
        and e["x"].shape == other["known"][c]["x"].shape
        and np.allclose(e["x"], other["known"][c]["x"], equal_nan=True)
        for c, e in one.get("known", {}).items()
    )


def _window_table(panel: dict, spec: dict, tested: dict) -> pl.DataFrame:
    """Every validation forecast beside the real value. The range of a window comes from the other windows,
    so checking how often it holds is a fair test."""
    return _beside(panel["names"], spec["split"], tested, ~(panel["y"] < 0).any(axis=1))


def _total_table(panel: dict, settings: dict, added: dict) -> pl.DataFrame:
    """The same for the totals. Each level learns its range from its own errors."""
    groups, out = pf.totals_of(panel), []
    floor = ~(pf.total_history(panel, settings, groups) < 0).any(axis=1)
    for level in dict.fromkeys(g[0] for g in groups):
        mine = [i for i, g in enumerate(groups) if g[0] == level]
        part = {k: v if k == "origins" else v[:, mine] for k, v in added.items()}
        names = [pf.total_name(level, groups[i][1]) for i in mine]
        out.append(_beside(names, settings, part, floor[mine]).with_columns(pl.lit(level).alias("level")))
    return pl.concat(out)


def _total_curves(panel: dict, added: dict, sums: pl.DataFrame, oof: pl.DataFrame) -> dict:
    """How good the totals are, by level with the series themselves first, and one by one."""

    def judged(rows: pl.DataFrame) -> pl.DataFrame:
        actual, ranged = pl.col("actual"), pl.col("low").is_not_null()
        return rows.filter(actual.is_not_null()).with_columns(
            gap=(pl.col("predicted") - actual).abs(),
            held=pl.when(ranged).then(actual.is_between("low", "high")),
        )

    look = [
        pl.col("gap").mean().alias("mae"),
        (pl.col("gap").sum() / pl.when(pl.col("actual").abs().sum() > 0).then(pl.col("actual").abs().sum())).alias("wape"),
        pl.col("held").mean().alias("held"),
        pl.len().alias("rows"),
    ]  # fmt: skip
    sums, parts = judged(sums), judged(oof).select(look).row(0, named=True)
    counts = Counter(level for level, _, _ in pf.totals_of(panel))
    by_level = {r["level"]: r for r in sums.group_by("level").agg(look).to_dicts()}
    levels = [{"level": None, "count": len(panel["names"]), **parts}]
    levels += [by_level[level] | {"count": n} for level, n in counts.items() if level in by_level]
    each = sums.group_by("level", pf.SERIES, maintain_order=True).agg(
        *look, pl.col("actual").sum().alias("size")
    )
    each = each.sort("size", descending=True, maintain_order=True).head(200).drop("size")
    return {
        "levels": levels,
        "totals": each.rename({pf.SERIES: "series"}).to_dicts(),
        "totals_total": sum(counts.values()),
    }


def _beside(names: list[str], settings: dict, tested: dict, floor: np.ndarray) -> pl.DataFrame:
    errors = tested["errors"]
    windows, series, horizon = errors.shape
    half, blocks = np.full(errors.shape, np.nan), np.array(pf.window_blocks(settings))
    for f in range(windows):  # windows of one block hold the same values, so they cannot judge each other
        others = errors[blocks != blocks[f]].reshape(-1, horizon)
        if (widths := pf.range_widths(others, settings.get("level", pf.LEVEL))) is not None:
            half[f] = np.array(widths) * tested["unit"][f]
    low, high = tested["predicted"] - half, tested["predicted"] + half
    low[:, floor] = np.maximum(low[:, floor], 0.0)
    steps = np.arange(1, horizon + 1)
    numbers = np.array(tested["origins"])[:, None] + pf.delay_of(settings) + steps
    out = pl.DataFrame(
        {
            FOLD: np.repeat(np.arange(1, windows + 1), series * horizon),
            pf.SERIES: np.tile(np.repeat(np.array(names, dtype=object), horizon), windows).tolist(),
            pf.TIME: pf.period_dates(np.repeat(numbers, series, axis=0).ravel(), settings),
            pf.STEP: np.tile(steps, windows * series),
            "actual": tested["actual"].ravel(),
            "predicted": tested["predicted"].ravel(),
            "low": low.ravel(),
            "high": high.ravel(),
        }
    )
    return out.fill_nan(None).filter(pl.col("predicted").is_not_null())


def _curves(oof: pl.DataFrame, tested: dict, base: dict, panel: dict, settings: dict) -> dict:
    """Plot-ready summaries: error by distance, how often the range held, and scores per series."""

    def means(values: np.ndarray, axis: tuple[int, ...]) -> np.ndarray:
        known = np.isfinite(values)
        total = np.where(known, values, 0).sum(axis=axis)
        return np.where(known.any(axis=axis), total / np.maximum(known.sum(axis=axis), 1), np.nan)

    gap, plain = (np.abs(t["predicted"] - t["actual"]) for t in (tested, base))
    held = oof.filter(pl.col("actual").is_not_null() & pl.col("low").is_not_null()).with_columns(
        held=pl.col("actual").is_between("low", "high")
    )
    level = settings.get("level", pf.LEVEL)
    shares = dict(held.group_by(FOLD).agg(pl.col("held").mean()).iter_rows())
    share = np.array([shares.get(f + 1, np.nan) for f in range(len(tested["origins"]))])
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
        "range_level": level,
        "range_right": _range_right(share, settings, level),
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


def _range_right(shares: np.ndarray, settings: dict, level: float) -> bool | None:
    """Whether the range holds about as many values as it promises. None: too few separate starts to say. A single
    share always differs from the promise, so only one that chance does not explain counts as wrong."""
    if (found := _t_range(shares, settings)) is None:
        return None
    _, low, high = found
    return bool(low - 1e-9 <= level <= high + 1e-9)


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
    "same longer": "the same season earlier",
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
    settings, horizon, whole = spec["split"], spec["split"]["horizon"], "past" in model
    work = pf._to_log(panel, spec)
    y, delay = work["y"], pf.delay_of(settings)
    start = pf.window_origins(settings)[-1] - panel["first"]
    origins = np.arange(start, y.shape[1] - 1)
    series, at = (a.ravel() for a in np.meshgrid(np.arange(len(y)), origins, indexing="ij"))
    limit = max(20_000 // (1 if whole else horizon), 1)
    limit = min(limit, 5_000) if whole else limit
    rng = np.random.default_rng(spec["seed"])
    if len(series) > limit:
        chosen = np.sort(rng.choice(len(series), limit, replace=False))
        series, at = series[chosen], at[chosen]
    if whole:
        x, names, level, unit = pf.stretches(work, settings, model, series, at)
    else:
        x, names, level, unit = pf.past_features(
            work, settings, model["lags"], series, at, model.get("calm", False), model.get("known")
        )
    named = pf.sources(model.get("known") or {}, pf.event_periods(settings))
    ahead = np.pad(y, ((0, 0), (0, pf.reach_of(settings))), constant_values=np.nan)
    real = ahead[series[:, None], at[:, None] + delay + np.arange(1, horizon + 1)]
    usual = pf.usual_change(y[:, : start + 1], settings["season"])[series][:, None]

    def error(matrix: np.ndarray) -> float:
        made = pf._answer(fitted, matrix).reshape(real.shape) * unit[:, None] + level[:, None]
        gap = np.abs(made - real) / usual
        return float(gap[np.isfinite(gap)].mean())

    known = int((np.isfinite(real) & np.isfinite(level[:, None])).sum())
    if known >= 20:
        reference, groups = error(x), {}
        for j, name in enumerate(names):
            if whole:
                group = pf.stretch_source(name, model["known"], settings)
            else:
                kind = next((g for start, g in _GROUPS.items() if name.startswith(start)), "the calendar")
                group = named.get(name, kind)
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
    history, columns = _panel(store, split), _columns(split)
    parts = [store_files.read(tables.split_file(store, split["id"], p), columns) for p in ("dev", "test")]
    whole = pf.reach(pf.build_panel(pl.concat(parts), settings, split["target"]), settings["last"], settings)
    mine = pf.some(whole, np.array([whole["names"].index(n) for n in history["names"]]))
    actual = mine["y"][:, -settings["horizon"] :]
    # What was known at the start. Columns known ahead keep their values for the test: that was the plan.
    history = pf.cut(mine, pf.last_period(history) - pf.delay_of(settings))
    predicted, _ = pf.forecast(fitted, history)
    low, high = pf.with_range(fitted, history, predicted)
    known = np.isfinite(actual) & np.isfinite(low)
    return _tested_totals(fitted, history, actual, predicted) | {
        "names": history["names"],
        "actual": actual,
        "predicted": predicted,
        "low": low,
        "high": high,
        "scores": pf.forecast_metrics(
            actual, predicted, pf.usual_change(history["y"], settings["season"]), own
        ),
        "in_range": float(((actual >= low) & (actual <= high))[known].mean()) if known.any() else None,
        "totals": _totals(actual, predicted, settings),
        "new_series": len(whole["names"]) - len(history["names"]),
    }


def _tested_totals(fitted: dict, history: dict, actual: np.ndarray, predicted: np.ndarray) -> dict:
    """The totals of the locked periods, with the error and the share in the range by level."""
    if not fitted.get("totals"):
        return {}
    settings, made = fitted["spec"]["split"], pf.total_forecast(fitted, history, predicted)
    here = {"actual": actual[None], "predicted": predicted[None], "origins": [pf.last_period(history)]}
    groups, real = made["groups"], pf.total_tests(history, settings, here)["actual"][0]
    levels = []
    for level in dict.fromkeys(g[0] for g in groups):
        mine = [i for i, g in enumerate(groups) if g[0] == level]
        a, p, low, high = (v[mine] for v in (real, made["predicted"], made["low"], made["high"]))
        known, ranged = np.isfinite(a), np.isfinite(a) & np.isfinite(low)
        size = float(np.abs(a[known]).sum())
        levels.append(
            {
                "level": level,
                "count": len(mine),
                "wape": float(np.abs(a - p)[known].sum() / size) if size else None,
                "held": float(((a >= low) & (a <= high))[ranged].mean()) if ranged.any() else None,
            }
        )
    names = [pf.total_name(level, value) for level, value, _ in groups]
    return {"levels": levels, "added": {**made, "names": names, "actual": real}}


def test_simple(store: Store, split: dict, spec: dict, own: dict | None = None) -> dict[str, float]:
    """What the simple guess scores on the locked periods. `spec` is that of the guess."""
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


def _chosen(panel: dict, settings: dict, wanted: str | None) -> tuple[str, np.ndarray, list[str], int | None]:
    """The name and the past of the wanted series or total, all names to choose from with the totals first, and the
    place among the totals if it is one."""
    groups = pf.totals_of(panel)
    names = [pf.total_name(level, value) for level, value, _ in groups]
    if wanted in names and wanted not in panel["names"]:
        at = names.index(wanted)
        past = pf.total_history(panel, settings, groups[at : at + 1])[0]
        return wanted, past, [*names[:500], *_pick(panel["names"], panel["y"], None)[1]], at
    place, parts = _pick(panel["names"], panel["y"], wanted)
    return panel["names"][place], panel["y"][place], [*names[:500], *parts], None


def backtest_view(store: Store, run_id: str | int, series: str | None = None) -> dict:
    """One series with the forecast of every window beside what really happened. After the final evaluation
    the test window is included."""
    from .training import get_run, get_split

    run = _forecasting_run(store, run_id)
    split = get_split(store, run["split"])
    settings, panel = split["settings"], _panel(store, split)
    name, y, names, total = _chosen(panel, settings, series)
    horizon, k = settings["horizon"], settings["folds"]
    span = horizon + pf.delay_of(settings) + settings.get("step", horizon) * (k - 1)
    shown = min(len(y), max(span + max(3 * settings["season"], 2 * horizon, 24), 60), MAX_POINTS)
    numbers = panel["first"] + np.arange(len(y))
    history = _rows(pf.period_dates(numbers[-shown:], settings), value=y[-shown:])
    file = "oof" if total is None else "totals"
    oof = store_files.read(store.path / "runs" / run["id"] / file)
    mine = oof.filter(pl.col(pf.SERIES) == name).drop("level", strict=False)
    windows = [
        {"window": int(f), "points": tables.json_rows(part.drop(FOLD, pf.SERIES))}
        for (f,), part in mine.partition_by(FOLD, as_dict=True, maintain_order=True).items()
    ]
    test = None
    if any(e["run"] == run["id"] and "scores" in e for e in split["evaluations"]):
        fitted = read_json(store.path / "runs" / get_run(store, run["id"])["id"] / "model.json")
        found = test_forecast(store, split, fitted)
        found = found if total is None else found["added"]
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
        "totals": len(pf.totals_of(panel)),
        "windows": windows,
        "test": test,
        "level": settings.get("level", pf.LEVEL),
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
    plan: dict | None = None,
) -> dict:
    """The next periods after the end of a table, with the recent past of one series, for a chart.

    `plan` gives columns known in advance another value for the coming periods. The answer then holds the forecast for
    both plans."""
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
    shown = as_shown.for_scorer(store, scorer, source)
    frame = scorer.frame(shown.named)
    other = None
    try:
        out, panel, notes = pf.forecast_rows(scorer.fitted, frame)
    except PipelineError as error:
        if not plan or error.code != "plan_missing":
            raise
        # The table says nothing about the coming periods, so there is only one plan: the one that was given.
        out, panel, notes = pf.forecast_rows(scorer.fitted, frame, plan)
        given = ", ".join(f"{k} = {v}" for k, v in plan.items())
        notes.append(
            f"The table has no plan for these periods. This forecast is for {given}, in all of them."
        )
    else:
        other = pf.forecast_rows(scorer.fitted, frame, plan)[0] if plan else None
    notes = [*shown.notes, *notes]
    if other is not None:
        notes.append(
            "The two plans differ by what usually went together in the past. That does not prove that the plan is the "
            "cause: a promotion may have been held on days that sell well anyway."
        )
    if not panel["names"]:
        raise PipelineError("No series has recent values, so there is nothing to forecast.", "empty")
    name, y, names, total = _chosen(panel, settings, series)
    place = panel["names"].index(name) if total is None else len(panel["names"]) + total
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
    hidden = panel["first"] + np.arange(len(y), panel["y"].shape[1] + pf.delay_of(settings))
    horizon, target = settings["horizon"], scorer.spec["target"]
    at = slice(place * horizon, (place + 1) * horizon)
    part = out[at]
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
        "level": settings.get("level", pf.LEVEL),
        "ahead": _coming(panel, scorer.spec, place) if total is None else {},
        "totals": len(pf.totals_of(panel)),
        "plan_sha256": pf.plan_checksum(panel, scorer.spec),
        **({"plan": plan, "other": other[target][at].to_list()} if other is not None else {}),
        "notes": notes,
    }


def _coming(panel: dict, spec: dict, place: int) -> dict[str, list]:
    """The plan of one series: the values of the columns known ahead, one per period to forecast."""
    out = {}
    for name, values in pf._plan(panel, spec).items():
        labels = panel["known"][name]["labels"]
        out[name] = [labels[int(v)] if labels is not None else float(v) for v in values[place]]
    return out


def usual_horizon(every: str, periods: int) -> int:
    """How far ahead a forecast looks when nobody says it, for a history of so many periods."""
    return max(1, min(USUAL_HORIZON.get(every, 3), periods // 6))


def find_period(
    store: Store, table: str, every: str | None = None, combine: str | None = None, gaps: str = "missing"
) -> dict:
    """How long one period is, before rows are set aside: `every`, or what the dates say. And the usual number of
    periods to forecast. It reads the rows that `make_split` would read."""
    by_role = {r: c for c, r in store.table_entry(table)["roles"].items()}
    if "time" not in by_role or "target" not in by_role:
        raise PipelineError("Choose the target and the date first.", "usage")
    time, target = by_role["time"], by_role["target"]
    df = store_files.read(tables.view_path(store, table), [time, target])
    known = pl.col(target).is_not_null()
    # The same rows as in `make_split`: a blank value still says that its period was there.
    df = df.filter(known | pl.col(time).is_not_null() if combine == "sum" or gaps == "zero" else known)
    if df[time].null_count():
        raise PipelineError(f"Time column '{time}' has missing values.", "missing_time")
    settings = pf.period_settings(df[time], every)
    numbers = pf.period_numbers(df.filter(known)[time], settings)
    if not len(numbers):
        raise PipelineError("There are no rows with a value to learn from.", "empty")
    periods = int(numbers.max() - numbers.min()) + 1
    return {
        "every": settings["every"],
        "periods": periods,
        "usual": usual_horizon(settings["every"], periods),
    }


# Whole lengths of time, the longest first. A month has no fixed number of days, so it is counted apart.
_LENGTHS = (("week", 7 * 86400), ("day", 86400), ("hour", 3600), ("minute", 60), ("second", 1))


def real_time(count: int, every: str) -> str:
    """What this many periods are in real time: 300 of one second are "300 seconds (5 minutes)". `realTime` in
    ui/core.js says the same."""
    if every == "number":
        return plural(count, "step")
    size, unit = (every.split(" ")[0], every.split(" ")[1].rstrip("s")) if every[0].isdigit() else (1, every)
    said = plural(count * int(size), unit)
    if every in pf.MONTHS:
        years, rest = divmod(count * pf.MONTHS[every], 12)
        parts = [(years, "year"), (rest // pf.MONTHS[every], unit)]
    elif every == "weekday":
        parts = [(count // 5, "week")] if count % 5 == 0 else []
    else:
        left = count * (pf.EVERY[every][2] or 7 * 86400)
        parts = []
        for name, length in _LENGTHS:
            if name != "week" or left % length == 0:  # 10 days stay 10 days, and 14 are 2 weeks
                parts.append((left // length, name))
                left %= length
    longer = " ".join(plural(n, name) for n, name in parts if n)
    return f"{said} ({longer})" if longer and longer != said else said


def how_far(settings: dict) -> str:
    """What the number of periods to forecast means for these dates, in words."""
    count, every = settings["horizon"], settings["every"]
    real = real_time(count, every)
    test = f" The locked test is the last {real}." if settings["test_size"] else ""
    if every == "number":
        return f"A forecast goes {real} ahead.{test}"
    return f"One period is {_one(every)}. A forecast goes {plural(count, 'period')} = {real} ahead.{test}"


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


def _shared_periods(
    store: Store, table: str, df: pl.DataFrame, settings: dict, value: str
) -> tuple[pl.DataFrame, pl.DataFrame, int | None]:
    """For an assistant only the periods with enough people, also without blanks, and how many are enough. None for a
    person, who sees every period."""
    fewest = counted.least(store)
    if fewest is None:
        return df, df.drop_nulls(value), None
    known = df.drop_nulls(value)
    known = known.with_columns(__at=pl.Series(pf.period_numbers(known[settings["time"]], settings)))
    left = counted.enough(store, table, known.lazy(), ["__at"]).drop("__at").collect()
    return left, left, fewest if left.height < known.height else 0


def _shared_length(store: Store, table: str, df: pl.DataFrame, every: str, time: str) -> str | None:
    """The shortest longer period in which most rows stand with enough others, for an assistant. None: this one."""
    if counted.least(store) is None or every not in (*LONGER, "weekday"):
        return None
    for length in dict.fromkeys([every, *LONGER[LONGER.index("day" if every == "weekday" else every) :]]):
        at = pl.Series(
            "__at", pf.period_numbers(df[time], {**pf.period_settings(df[time], length), "time": time})
        )
        with contextlib.suppress(PipelineError):
            left = counted.enough(store, table, df.lazy().with_columns(at), ["__at"])
            if left.select(pl.len()).collect().item() >= ENOUGH * df.height:
                return length if length != every else None
    return None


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
    how = {"group": group, "series": series, "every": every, "combine": combine, "gaps": gaps, "where": where}
    return pattern_of(store, table, value, time, **how)


def pattern_of(
    store: Store,
    table: str,
    value: str,
    time: str,
    *,
    group: str | None,
    series: str | None,
    every: str | None,
    combine: str | None,
    gaps: str,
    where: str | None,
    most: int | None = None,
) -> dict:
    """What `time_pattern` gives. More periods than `most` are refused before the season is looked for, which takes
    minutes with many."""
    from statsmodels.tsa.seasonal import STL
    from statsmodels.tsa.stattools import acf

    from .explore import doubts, filtered, groups_of

    lf, scope = filtered(store, table, where)
    schema = lf.collect_schema()
    for column in filter(None, (value, time, group)):
        if column not in schema:
            raise PipelineError(f"No column named '{column}'.", "column_missing")
    if not schema[value].is_numeric():
        raise PipelineError(f"'{value}' is not a number, so it has no trend.")
    lf, scope = groups_of(store, table, lf, scope, [group], value)
    who = counted.people(store, table) if counted.least(store) else []
    read = dict.fromkeys(c for c in (time, value, group, *who) if c in schema)
    df = lf.select(list(read)).collect()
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
            moments = moments.dt.truncate(f"{pf.EVERY[period['every']][2] or 900}s")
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
    if not every and (shared := _shared_length(store, table, df, period["every"], time)):
        notes.append(f"Each period is {_one(shared)} here, so that enough people are in most of them.")
        period = pf.period_settings(df[time], shared)
    settings = {**period, "time": time, "combine": combine, "gaps": gaps}
    with_blanks, df, some = _shared_periods(store, table, with_blanks, settings, value)
    panel = pf.build_panel(with_blanks, settings, value)
    raw = panel["y"][0]
    season = pf.EVERY[settings["every"]][0]
    if some is None:
        notes += pf.partial_period(df, settings)
    elif some:
        notes.append(f"{_periods_of(settings['every']).capitalize()} of fewer than {some} are left out.")
    notes += pf.blank_values(panel, settings)
    n = len(raw)
    if n < 8:
        raise PipelineError(f"{n} {_periods_of(settings['every'])} are too few to see a pattern.", "too_few")
    if most and n > most:
        raise PipelineError(
            f"There are {n:,} periods, and this looks at up to {most:,}. Choose a longer period.", "too_many"
        )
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
        "second": None,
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
    seasonal, week = season > 1 and n >= 2 * season + 1, np.zeros(n)
    longer_name, a_week = pf.longer_season(settings["every"], season) or ("", 0)
    weekly = seasonal and a_week > season and n >= 2 * a_week + 1
    if weekly:
        from statsmodels.tsa.seasonal import MSTL

        # Between every few periods a straight line is as good, and 1,440 minutes take 1 second and not 50.
        jumps = {f"{part}_jump": a_week // 36 for part in ("trend", "low_pass")} if a_week > 400 else {}
        parts = MSTL(y, periods=(season, a_week), stl_kwargs={"robust": True, **jumps}).fit()
        trend, (cycle, week), rest = parts.trend, parts.seasonal.T, parts.resid
    elif seasonal:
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

    def averages(part: np.ndarray, places: list[str]) -> list[dict]:
        return [
            {"place": p, "effect": float(part[[i for i, q in enumerate(places) if q == p]].mean())}
            for p in sorted({p for p, there in zip(places, known, strict=True) if there}, key=_place_order)
        ]

    if (
        weekly and float(np.ptp(y)) > 0
    ):  # the day repeats every week too, so it is taken out before the week is judged
        power, sure = strength(week), _season_p(y - cycle, a_week)
        if _season_shown({"season": power}, sure):
            named = averages(
                week, _places(times, {"week": "day", "day": "in a day"}.get(longer_name, "minute"), 7)
            )
            out["second"] = {
                "name": longer_name,
                "season": a_week,
                "strength": power,
                "p": sure,
                "effects": named,
            }
    if not out["second"]:
        week, rest = np.zeros(n), rest + week
    effects = averages(cycle, _places(times, settings["every"], season))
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
        "points": _rows(
            times[show], value=raw[show], trend=trend[show], season=(cycle + week)[show], rest=left[show]
        ),
        "effects": effects if seasonal else [],
        "autocorrelation": [
            {"lag": i, "value": float(v)} for i, v in enumerate(related, 1) if np.isfinite(v)
        ],
        "chance_limit": float(1.96 / np.sqrt(known.sum())),
        "strength": found,
        "season_p": chance,
        "season_shown": shown,
        "sentence": _sentence(measure, settings["every"], trend, found, effects if seasonal else [], chance)
        + _week_words(out["second"]),
    }


def _week_words(second: dict | None) -> str:
    if not second:
        return ""
    top, bottom = (f(second["effects"], key=lambda e: e["effect"]) for f in (max, min))
    at = "on" if second["name"] == "week" else "at"
    return (
        f" It also repeats with the {second['name']}: highest {at} {top['place']} ({top['effect']:+,.4g}), lowest {at} "
        f"{bottom['place']} ({bottom['effect']:+,.4g})."
    )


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
    if every in ("minute", "second", "10 seconds"):  # by the minute of the hour, or the second of the minute
        part = times.dt.minute() if every == "minute" else times.dt.second()
        return [f"{'minute' if every == 'minute' else 'second'} {n}" for n in part]
    return times.dt.strftime("%H:00" if every == "in a day" else "%H:%M").to_list()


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


def known_rows(raw: pl.DataFrame, dev: pl.DataFrame, fitted: dict) -> pl.DataFrame:
    """Input rows of the longest series, in order, to prove that a bundle forecasts the same on another machine. Related
    series are only known together, so from those it takes the last periods of all."""
    settings = fitted["spec"]["split"]
    together = [one["model"] for one in pf.fitted_members(fitted) if one["spec"]["model"] == "related"]
    if together:
        at = pf.period_numbers(dev[settings["time"]], settings)
        needed = together[0]["lags"] + pf.reach_of(settings) + 6
        rows = dev.filter(pl.Series(at > at.max() - needed))[ROW]
        return raw.filter(pl.col(ROW).is_in(rows.to_list()))
    if group := settings["group"]:
        counts = (
            dev[group]
            .cast(pl.String)
            .value_counts(name="__rows")
            .sort(["__rows", group], descending=[True, False])
        )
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
    history = pf.cut(panel, last - pf.reach_of(settings))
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
    notes = pf.partial_period(df, settings, spec["target"])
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
        "range_level": settings.get("level", pf.LEVEL),
        "series": per_series[:50],
        "notes": notes,
    }
