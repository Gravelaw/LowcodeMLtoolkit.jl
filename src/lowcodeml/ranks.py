"""The numbers of the rank tests: a p-value and a range that come from the same source, so they cannot disagree.

`stats.py` puts them into words. Everything here takes plain arrays and gives plain numbers.
"""

from __future__ import annotations

import math
from itertools import combinations, islice

import numpy as np
import scipy  # its parts load when they are first used

SHUFFLES = 9_999
FEW = 10  # shuffling is worth its time when a group has fewer rows than this
MOST_SHUFFLED = 5_000  # rows of all pairs of groups together: about 6 seconds
MOST_PAIRS = 5_000  # above this only the middle difference: the averages of all pairs would not fit in memory
CHUNK = 1_000


def _placements(a: np.ndarray, b: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """For each value the share of the other group that lies below it. Rows are separate samples."""
    n, m = a.shape[-1], b.shape[-1]
    ranks = scipy.stats.rankdata(np.concatenate([a, b], axis=-1), axis=-1)
    inside_a, inside_b = scipy.stats.rankdata(a, axis=-1), scipy.stats.rankdata(b, axis=-1)
    return (ranks[..., :n] - inside_a) / m, (ranks[..., n:] - inside_b) / n


def _studentized(a: np.ndarray, b: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """The chance that a value of `a` is larger, its error, and how many errors it is away from one half."""
    below_a, below_b = _placements(a, b)
    chance = below_a.mean(axis=-1)
    error = np.sqrt(below_a.var(axis=-1, ddof=1) / a.shape[-1] + below_b.var(axis=-1, ddof=1) / b.shape[-1])
    with np.errstate(divide="ignore", invalid="ignore"):
        away = np.where(chance == 0.5, 0.0, (chance - 0.5) / error)
    return chance, error, away


def _shuffled(a: np.ndarray, b: np.ndarray) -> tuple[np.ndarray, bool]:
    """How far from one half the chance lies when the names of the groups mean nothing. All ways to divide the rows if
    they are few, else random ones."""
    pooled, n = np.concatenate([a, b]), len(a)
    ways, places = math.comb(len(pooled), n), np.arange(len(pooled))
    every, found = ways <= SHUFFLES, []
    rng, chosen = np.random.default_rng(0), combinations(range(len(pooled)), n)
    for start in range(0, ways if every else SHUFFLES, CHUNK):
        count = min(CHUNK, (ways if every else SHUFFLES) - start)
        if every:
            first = np.array(list(islice(chosen, count)))
            rest = np.ones((count, len(pooled)), dtype=bool)
            np.put_along_axis(rest, first, False, axis=1)
            order = np.hstack([first, np.nonzero(rest)[1].reshape(count, -1)])
        else:
            order = rng.permuted(np.tile(places, (count, 1)), axis=1)
        rows = pooled[order]
        found.append(np.abs(_studentized(rows[:, :n], rows[:, n:])[2]))
    return np.concatenate(found), every


def pair(a: np.ndarray, b: np.ndarray, alpha: float, *, tests: int = 1, shuffle: bool = False) -> dict:
    """The Brunner-Munzel test of two groups. With several `tests`, both the p-value and the range allow for all of
    them (Bonferroni). `apart` says that the groups do not overlap, so there is no error to work a range out from."""
    chance, error, away = (float(x) for x in _studentized(a, b))
    apart = error == 0 and chance != 0.5
    flat = error == 0 and not apart  # the same values everywhere
    out = {"estimate": chance, "statistic": None if apart else away, "df": None, "apart": apart}
    if shuffle:
        others, every = _shuffled(a, b)
        # Equal arrangements can differ in the last digits.
        others, seen = np.round(others, 9), round(abs(away), 9)
        if not every:  # the table as it is counts as one of the arrangements
            others = np.append(others, seen)
        p = min(1.0, float((others >= seen).mean()) * tests)
        # The largest distance that would not be called unusual. Beyond it the p-value is below alpha, by definition.
        levels, counts = np.unique(others, return_counts=True)
        share = np.cumsum(counts[::-1])[::-1] / len(others)
        limit = float(levels[share * tests >= alpha].max())
    elif apart or flat:
        p, limit = None if apart else 1.0, 0.0
    else:
        part_a, part_b = (x.var(ddof=1) / len(x) for x in _placements(a, b))
        out["df"] = float((part_a + part_b) ** 2 / (part_a**2 / (len(a) - 1) + part_b**2 / (len(b) - 1)))
        p = min(1.0, 2 * float(scipy.stats.t.sf(abs(away), out["df"])) * tests)
        limit = float(scipy.stats.t.isf(alpha / tests / 2, out["df"]))
    if apart or flat:
        interval = None
    else:
        interval = [max(0.0, chance - limit * error), min(1.0, chance + limit * error)]
        if p >= alpha:  # an end that falls on one half must not miss it by a last digit
            interval = [min(interval[0], 0.5), max(interval[1], 0.5)]
    return out | {"p": p, "interval": interval}


def several(groups: list[np.ndarray], *, shuffle: bool = False) -> dict:
    """The Kruskal-Wallis test, and epsilon squared: the share of the variation in ranks that lies between groups."""
    pooled = np.concatenate(groups)
    if (pooled == pooled[0]).all():
        return {"statistic": 0.0, "df": len(groups) - 1, "p": 1.0, "size": 0.0}
    result = scipy.stats.kruskal(*groups)
    h, p = float(result.statistic), float(result.pvalue)
    if shuffle:
        ranks, starts = scipy.stats.rankdata(pooled), np.cumsum([0, *(len(g) for g in groups)])

        def between(rows: np.ndarray) -> np.ndarray:
            """What decides H when the ranks only change places."""
            sums = np.add.reduceat(rows, starts[:-1], axis=1)
            return np.round((sums**2 / np.diff(starts)).sum(axis=1), 6)

        rng, seen, count = np.random.default_rng(0), between(ranks[None])[0], 1
        for i in range(0, SHUFFLES, CHUNK):
            rows = np.tile(ranks, (min(CHUNK, SHUFFLES - i), 1))
            count += int((between(rng.permuted(rows, axis=1)) >= seen).sum())
        p = count / (SHUFFLES + 1)
    return {"statistic": h, "df": len(groups) - 1, "p": p, "size": h / (len(pooled) - 1)}


def _signed_rank_limit(n: int, alpha: float) -> int:
    """The largest signed-rank sum of `n` pairs that is still unusual, or -1 when none is. Exact, up to 50 pairs."""
    ways = np.zeros(n * (n + 1) // 2 + 1)
    ways[0] = 1
    for rank in range(1, n + 1):
        ways[rank:] += ways[:-rank].copy()
    unusual = np.flatnonzero(2 * np.cumsum(ways) / 2.0**n < alpha)
    return int(unusual[-1]) if len(unusual) else -1


def within_pairs(differences: np.ndarray, alpha: float) -> dict:
    """The Wilcoxon signed-rank test, with the typical difference (Hodges-Lehmann) and its range.

    Pairs without a difference are left out, as the test does and as R does. The range has all differences that the
    test would not call unusual; it comes from the averages of every two pairs.
    """
    changed = differences[differences != 0]
    n, ties = len(changed), len(np.unique(np.abs(changed))) < len(changed)
    out = {"unchanged": len(differences) - n, "interval": None, "typical": False, "how": {}}
    if not n:
        return out | {"estimate": 0.0, "statistic": 0.0, "p": 1.0}
    exact = n <= 50 and not ties
    # Without the exact distribution the normal curve stands in, with a correction for whole ranks.
    how = {"method": "exact"} if exact else {"method": "approx", "correction": True}
    result = scipy.stats.wilcoxon(changed, **how)
    out |= {"statistic": float(result.statistic), "p": float(result.pvalue), "how": how}
    if n > MOST_PAIRS:
        return out | {"estimate": float(np.median(differences))}
    first, second = np.triu_indices(n)
    middles = (changed[first] + changed[second]) / 2
    middles.sort()
    if exact:
        limit = _signed_rank_limit(n, alpha)
    else:
        spread = math.sqrt((scipy.stats.rankdata(np.abs(changed)) ** 2).sum() / 4)
        reach = 0.5 + float(scipy.stats.norm.isf(alpha / 2)) * spread
        limit = math.floor(len(middles) / 2 - reach)
    if limit >= 0:
        out["interval"] = [float(middles[limit]), float(middles[-1 - limit])]
    return out | {"estimate": float(np.median(middles)), "typical": True}


def in_rows(values: np.ndarray, alpha: float) -> dict:
    """The Friedman test: rows are people, columns the moments or conditions at which each was measured. Kendall's W says
    how much the people agree on the order, from 0 to 1. The pairs are Wilcoxon signed-rank tests, and both p-values and
    ranges allow for all of them (Bonferroni)."""
    n, k = values.shape
    ranks = scipy.stats.rankdata(values, axis=1)
    spread = n * k * (k + 1) ** 2 / 4
    noise = (ranks**2).sum() - spread  # smaller with ties
    between = (ranks.sum(axis=0) ** 2).sum() / n - spread
    statistic = float((k - 1) * n * between / noise) if noise > 1e-12 else 0.0
    pairs = []
    for i, j in combinations(range(k), 2):
        found = within_pairs(values[:, i] - values[:, j], alpha / math.comb(k, 2))
        p = min(1.0, found["p"] * math.comb(k, 2))
        pairs.append({"places": (i, j), "estimate": found["estimate"], "interval": found["interval"], "p": p})
    return {
        "statistic": statistic,
        "df": k - 1,
        "p": float(scipy.stats.chi2.sf(statistic, k - 1)),
        "agreement": statistic / (n * (k - 1)),
        "pairs": pairs,
    }
