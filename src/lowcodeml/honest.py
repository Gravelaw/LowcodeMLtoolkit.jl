"""How good the winner of several trials really is. The best of many scores is partly luck, because the luckiest trial
wins. Here the choice is repeated many times on rows drawn with replacement, and each time the trial that wins there is
scored on the rows that were not drawn, which had no say in it. As in the search itself, a score is the average over
the folds, or part of the luck would stay in it: the luckiest trial is the luckiest one within the folds (Tsamardinos, Greasidou and Borboudakis, "Bootstrapping
the out-of-sample predictions for efficient and accurate cross-validation", 2018).

Nothing is trained for this: what each trial said about the validation rows is kept."""

from __future__ import annotations

import contextlib
import shutil
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np
import polars as pl

from . import portable as core

DRAWS, LEAST_DRAWS = 500, 100
SECONDS = 10.0
LEAST_TRIALS = 5
LEAST_UNITS = 20  # rows or groups to draw from
MANY_ROWS = 10_000  # from here on luck moves the score very little, so only the gain is judged
UNITS = 1_000  # blocks of rows then
LIMIT = 200 * 2**20  # bytes for what the trials said
APART = {"time", "horizon"}  # rows of these splits depend on each other, so they cannot be drawn one by one


def fits(spec: dict, strategy: str) -> bool:
    return strategy not in APART and spec["task"] in ("classification", "regression")


class Answers:
    """What each trial said about the validation rows, a file per trial, written at once like the trials."""

    def __init__(self, folder: Path):
        self.folder, self.bytes, self.full = folder, 0, False

    def add(self, trial: int, said: np.ndarray) -> None:
        said = said.astype(np.float32)
        if self._room(said.nbytes):
            np.save(self.folder / f"{trial}.npy", said)

    def take(self, source: Path | None, trials: list[int]) -> None:
        """The files of an earlier search that this one goes on from."""
        for path in (source / f"{t}.npy" for t in trials) if source else ():
            if path.is_file() and self._room(path.stat().st_size):
                shutil.copyfile(path, self.folder / path.name)

    def _room(self, more: int) -> bool:
        self.bytes += more
        if self.full or self.bytes > LIMIT:
            self.full = True
            shutil.rmtree(self.folder, ignore_errors=True)
            return False
        self.folder.mkdir(parents=True, exist_ok=True)
        return True

    def read(self, trials: list[int]) -> dict[int, np.ndarray] | None:
        """All of them, or None when one is missing: then nobody knows how often it would have won."""
        with contextlib.suppress(OSError, ValueError):
            return {t: np.load(self.folder / f"{t}.npy", allow_pickle=False) for t in trials}
        return None

    def move(self, run: Path) -> None:
        if self.folder.is_dir():
            shutil.move(self.folder, run)


# ---------------------------------------------------------------- scores for many draws at once


def _means(metric: str, spec: dict, real: np.ndarray, said: np.ndarray, at: float | None) -> Any:
    """A score that follows from sums over rows: numbers for every row, and what turns their averages into the score.
    None: it does not."""
    own = (spec.get("metrics") or {}).get(metric)
    if own:
        if own["kind"] != "costs":
            return None
        costs = own["costs"]
        if spec["task"] == "regression":
            gap = real - said
            return np.where(gap > 0, costs["too_low"] * gap, -costs["too_high"] * gap)[None], lambda m: m[0]
        answer = core.chosen_class(said, spec.get("threshold") if said.ndim == 2 else at)
        return core.cost_matrix(costs, spec["classes"])[real.astype(int), answer][None], lambda m: m[0]
    if spec["task"] == "regression":
        return _number_means(metric, real, said)
    if said.ndim == 2:
        return _class_means(metric, real.astype(int), said, spec.get("threshold"))
    if metric in core.LABEL_SCORES:
        yes, answer = real == 1, said >= at
        parts = np.array([answer & yes, answer & ~yes, ~answer & yes, ~answer & ~yes], dtype=np.float64)
        return parts, lambda m: core.label_scores(*m)[metric]
    if metric == "log_loss":
        own_chance = np.where(real == 1, said, 1 - said)
        return -np.log(np.clip(own_chance, 1e-7, 1))[None], lambda m: m[0]
    return (((real - said) ** 2)[None], lambda m: m[0]) if metric == "brier" else None


def _number_means(metric: str, real: np.ndarray, said: np.ndarray) -> Any:
    gap = real - said
    if metric in ("mae", "rmse"):
        return (
            (np.abs(gap)[None], lambda m: m[0])
            if metric == "mae"
            else (gap[None] ** 2, lambda m: m[0] ** 0.5)
        )
    if metric == "r2":
        middle = real - real.mean()
        return np.array([gap**2, middle, middle**2]), lambda m: 1 - m[0] / (m[2] - m[1] ** 2)
    if metric in ("quantile_10", "quantile_90"):
        level = int(metric[-2:]) / 100
        return np.maximum(level * gap, (level - 1) * gap)[None], lambda m: m[0]
    if metric == "mape" and (real != 0).all():
        return np.abs(gap / real)[None], lambda m: m[0]
    if metric == "rmsle" and real.min() > -1:
        return (np.log1p(real) - np.log1p(np.maximum(said, 0)))[None] ** 2, lambda m: m[0] ** 0.5
    return None


def _class_means(metric: str, real: np.ndarray, said: np.ndarray, threshold: Any) -> Any:
    rows, count = np.arange(len(real)), said.shape[1]
    mine, answer = said[rows, real], core.chosen_class(said, threshold)
    if metric in ("log_loss", "brier"):
        each = -np.log(np.clip(mine, 1e-7, 1)) if metric == "log_loss" else (said**2).sum(1) - 2 * mine + 1
        return each[None], lambda m: m[0]
    if metric in ("accuracy", "f1_micro"):
        return (answer == real)[None].astype(np.float64), lambda m: m[0]
    if metric.startswith("top_"):
        above = (said > mine[:, None]).sum(1) + (
            (said == mine[:, None]) & (np.arange(count) < real[:, None])
        ).sum(1)
        return (above < int(metric.split("_")[1]))[None].astype(np.float64), lambda m: m[0]
    if metric == "roc_auc_macro" or count > 30:
        return None
    parts = np.zeros((3, count, len(real)))
    parts[0, real, rows] = answer == real
    parts[1, real, rows] = 1
    parts[2, answer, rows] = 1

    def score(m: np.ndarray) -> np.ndarray:
        right, truth, given = m.reshape(3, count, -1)

        def average(top: np.ndarray, under: np.ndarray, use: np.ndarray) -> np.ndarray:
            each = np.divide(top, under, out=np.zeros_like(top), where=under > 0)
            return (each * use).sum(0) / use.sum(0)

        some, all_right = truth + given > 0, right.sum(0)
        chance = (truth * given).sum(0)
        if metric == "balanced_accuracy":
            return average(right, truth, truth > 0)
        if metric == "f1_weighted":
            return (np.divide(2 * right, truth + given, out=np.zeros_like(right), where=some) * truth).sum(0)
        if metric == "kappa":
            return (all_right - chance) / np.where(chance < 1, 1 - chance, np.nan)
        if metric == "mcc":
            sides = (1 - (given**2).sum(0)) * (1 - (truth**2).sum(0))
            return (all_right - chance) / np.sqrt(np.where(sides > 0, sides, np.nan))
        top, under = {
            "f1_macro": (2 * right, truth + given),
            "precision_macro": (right, given),
            "recall_macro": (right, truth),
        }[metric]
        return average(top, under, some)

    return parts.reshape(3 * count, -1), score


def _ranked(real: np.ndarray, said: np.ndarray, precise: bool) -> Callable[[np.ndarray], np.ndarray]:
    """The area under the ROC curve, or the average precision, for rows that count a number of times (a line per
    draw). The rows are sorted only once."""
    order = np.argsort(-said, kind="stable")
    ends = np.flatnonzero(np.append(np.diff(said[order]) != 0, True))  # equal answers share one place
    yes = real[order] == 1

    def score(counts: np.ndarray) -> np.ndarray:
        counts = counts[:, order]
        found = np.cumsum(counts * yes, axis=1)[:, ends]
        wrong = np.cumsum(counts, axis=1)[:, ends] - found
        right = np.diff(found, axis=1, prepend=0)
        with np.errstate(divide="ignore", invalid="ignore"):
            if precise:
                both = found + wrong
                return (right * np.divide(found, both, out=np.zeros_like(both), where=both > 0)).sum(
                    1
                ) / found[:, -1]
            before = wrong - np.diff(wrong, axis=1, prepend=0) / 2
            return 1 - (right * before).sum(1) / (found[:, -1] * wrong[:, -1])

    return score


class _Scores:
    """The score of one trial for many draws. A draw says how often each unit counts: a row, a group or a block."""

    def __init__(
        self, metric: str, spec: dict, own: dict, real: np.ndarray, weight: np.ndarray | None, unit: Any
    ):
        self.metric, self.spec, self.own, self.real, self.weight = metric, spec, own, real, weight
        self.unit, self.units = unit, int(unit.max()) + 1
        self.much = np.ones(len(real)) if weight is None else weight
        self.total = np.bincount(unit, self.much, self.units)

    def of(self, said: np.ndarray, at: float | None) -> tuple[Callable[[np.ndarray], np.ndarray], bool]:
        """A function of the draws, and whether it takes many of them in one go."""
        said = said.astype(np.float64)
        if (found := _means(self.metric, self.spec, self.real, said, at)) is not None:
            parts, finish = found
            sums = np.stack([np.bincount(self.unit, p * self.much, self.units) for p in parts], axis=1)

            def quick(draws: np.ndarray) -> np.ndarray:
                with np.errstate(divide="ignore", invalid="ignore"):
                    return np.asarray(
                        finish((draws @ sums / (draws @ self.total)[:, None]).T), dtype=np.float64
                    )

            return quick, True
        if self.metric in ("roc_auc", "pr_auc"):
            ranked = _ranked(self.real, said, self.metric == "pr_auc")
            return lambda draws: ranked(draws[:, self.unit] * self.much), True

        def slow(draws: np.ndarray) -> np.ndarray:
            out = np.full(len(draws), np.nan)
            for i, draw in enumerate(draws):
                rows = np.repeat(np.arange(len(self.real)), draw[self.unit].astype(int))
                more = {"only": self.metric, "own": self.own}
                more["weight"] = None if self.weight is None else self.weight[rows]
                with contextlib.suppress(ValueError):  # such as rows with only one outcome
                    found = core.score_metrics(self.real[rows], said[rows], self.spec["task"], at, **more)
                    out[i] = found.get(self.metric, np.nan)
            return out

        return slow, False


class _OverFolds:
    """Averages the scores of the folds. A fold that a draw gives no score, such as one without any yes, is passed
    over, as long as another has one."""

    def __init__(self, *asked: Any):
        *asked, real, weight, unit, fold = asked
        fold = np.zeros(len(real)) if fold is None else fold
        self.parts = []
        for one in np.unique(fold):
            rows = np.flatnonzero(fold == one)
            mine, inside = np.unique(unit[rows], return_inverse=True)
            much = None if weight is None else weight[rows]
            self.parts.append((rows, mine, _Scores(*asked, real[rows], much, inside)))

    def of(self, said: np.ndarray, at: float | None) -> tuple[Callable[[np.ndarray], np.ndarray], bool]:
        made = [(mine, *scores.of(said[rows], at)) for rows, mine, scores in self.parts]

        def average(draws: np.ndarray) -> np.ndarray:
            found = np.stack([score(draws[:, mine]) for mine, score, _ in made])
            there = np.isfinite(found)
            total = np.where(there, found, 0.0).sum(axis=0)
            return np.divide(
                total, there.sum(axis=0), out=np.full(len(draws), np.nan), where=there.any(axis=0)
            )

        return average, all(quick for *_, quick in made)


# ---------------------------------------------------------------- the check


def units_of(df: pl.DataFrame, group: Any) -> np.ndarray:
    """Which rows are drawn together. Rows of one group are alike, so drawing them one by one would show too little
    luck."""
    if group is None:
        return np.arange(df.height)
    columns = [group] if isinstance(group, str) else group
    return df.select(pl.struct(columns).rank("dense")).to_series().to_numpy().astype(np.int64) - 1


def check(
    said: dict[int, np.ndarray],
    limits: dict[int, float | None],
    real: np.ndarray,
    spec: dict,
    own: dict,
    unit: np.ndarray,
    best: int,
    other: int | list[int] | None,
    weight: np.ndarray | None = None,
    fold: np.ndarray | None = None,
    grouped: bool = False,
    seconds: float = SECONDS,
    seed: int = 0,
) -> dict | None:
    """How much of the best score is luck (`luck`, in the units of the score, never below 0), and between what the gain
    over `other` lies when the choice is repeated. `other` is the trial with the usual settings, or for a stack all
    trials that it was put together from. None: these rows or trials do not allow it."""
    started, metric = time.perf_counter(), spec["metric"]
    many = len(real) >= MANY_ROWS
    rng = np.random.default_rng(seed)
    _, unit = np.unique(unit, return_inverse=True)
    units = int(unit.max()) + 1
    if len(said) < LEAST_TRIALS or units < LEAST_UNITS or best not in said or (many and other is None):
        return None
    if many and units > UNITS:
        unit = (rng.permutation(units) % UNITS)[unit]
        units = UNITS
    scores = _OverFolds(metric, spec, own, real, weight, unit, fold)
    kind = "groups" if grouped else "blocks" if many and units == UNITS else "rows"
    made = {}

    def of(trial: int) -> Callable[[np.ndarray], np.ndarray]:
        if trial not in made:
            made.clear()  # one at a time, or they would need too much memory
            made[trial] = scores.of(said[trial], limits.get(trial))
        return made[trial][0]

    numbers, draws = [best, *(t for t in said if t != best)], DRAWS
    of(best)
    if many and not (made[best][1] and metric not in ("roc_auc", "pr_auc")):
        return {"units": kind, "gain": None, "why": "adds up"}
    first = 20 if made[best][1] else 1
    trial_draws = rng.multinomial(units, np.full(units, 1 / units), first).astype(np.float64)
    of(best)(trial_draws)
    before = time.perf_counter()
    scores.of(said[best], limits.get(best))[0](trial_draws)
    each = (time.perf_counter() - before) / first * (len(numbers) + 2)
    able = (seconds - (before - started)) / max(each, 1e-9)
    if able < LEAST_DRAWS:
        return None
    draws = next(
        d for d in (DRAWS, 250, LEAST_DRAWS) if able >= d
    )  # so that a second look mostly gives the same
    drawn = rng.multinomial(units, np.full(units, 1 / units), draws).astype(np.float64)
    sign = -1.0 if core.higher_is_better(metric, spec) else 1.0
    inside = np.stack([sign * of(t)(drawn) for t in numbers])
    usable = np.isfinite(inside).all(axis=0)
    picks = np.where(usable, np.argmin(np.where(np.isfinite(inside), inside, np.inf), axis=0), -1)
    away = (drawn == 0).astype(np.float64)

    def outside(choice: np.ndarray) -> np.ndarray:
        """The loss on the rows that were not drawn, for the trial that was chosen in each draw."""
        out = np.full(draws, np.nan)
        for place in np.unique(choice[choice >= 0]):
            mine = choice == place
            out[mine] = sign * of(numbers[place])(away[mine])
        return out

    won = outside(picks)
    if np.isfinite(won).sum() < LEAST_DRAWS:
        return None
    out: dict[str, Any] = {"units": kind, "draws": int(np.isfinite(won).sum()), "seed": seed, "gain": None}
    if not many:
        # The best trial on the same few rows: some scores, such as R², are lower with fewer rows, and that is no luck.
        luck = won - outside(np.where(usable, 0, -1))
        out["luck"] = max(float(np.nanmean(luck)), 0.0)
    if other is not None:
        if isinstance(other, list):  # the stack against the best single model of each draw
            singles = [numbers.index(t) for t in other]
            beside = np.where(usable, np.array(singles)[np.argmin(inside[singles], axis=0)], -1)
            won = outside(np.zeros(draws, dtype=int))
        else:
            beside = np.full(draws, numbers.index(other))
        gain = outside(beside) - won
        gain = gain[np.isfinite(gain)]
        if len(gain) >= LEAST_DRAWS:
            low, high = np.quantile(gain, [0.025, 0.975])
            out["gain"] = {"mean": float(gain.mean()), "low": float(low), "high": float(high)}
    return out


def said_of_best(found: dict | None, trials: int, best: float, words: str, better: str) -> str:
    """The note of a run that won against other trials. `words` names the score."""
    if not found or "expected" not in found:
        return f"Best of {trials:,} trials, so its validation score is slightly optimistic."
    if found["expected"] == best:
        return f"Best of {trials:,} trials: {words} {best:.4g}. Repeating the choice on other rows shows no luck in it."
    return (
        f"Best of {trials:,} trials: {words} {best:.4g}. Expect about {found['expected']:.4g} on new rows, because part of "
        f"the best score is luck ({better} is better)."
    )


def said_of_gain(found: dict, name: str, clear: bool) -> str:
    if found.get("why"):
        return (
            "With this many rows, this score cannot be checked for luck, so the difference is not called clear. Log loss, "
            "accuracy or an error can be checked."
        )
    low, high = found["gain"]["low"], found["gain"]["high"]
    if clear:
        return (
            f"Better than {name} by between {low:.2g} and {high:.2g}, with the luck of the choice taken out."
        )
    return "A difference of this size can be chance."
