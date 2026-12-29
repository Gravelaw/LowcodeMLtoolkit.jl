"""The numbers behind decisions: small enough to ignore, how sure one group is larger, averages by shuffled groups, and
how many rows a test needs. Everything takes plain arrays and numbers; `stats.py`, `ab_tests.py` and `plans.py` put it
into words."""

from __future__ import annotations

import math
from collections.abc import Callable
from itertools import combinations, islice, product

import numpy as np
import scipy

from .ranks import CHUNK, SHUFFLES

# ---- small enough to ignore


def close_enough(estimate: float, error: float, df: float, low: float, high: float, alpha: float) -> dict:
    """Two one-sided t-tests (TOST). The p-value is below `alpha` exactly when the range, which is 90% for an `alpha` of
    5%, lies between the limits."""
    if error == 0:
        return {"p": 0.0 if low < estimate < high else 1.0, "interval": [estimate, estimate]}
    law = scipy.stats.t(df)
    reach = float(law.isf(alpha)) * error
    p = max(float(law.sf((estimate - low) / error)), float(law.cdf((estimate - high) / error)))
    return {"p": p, "interval": [float(estimate - reach), float(estimate + reach)]}


# ---- how sure that one is larger

_STEPS = 4_000
_GRID = (np.arange(_STEPS) + 0.5) / _STEPS


def share_after(count: int, total: int) -> tuple[Callable, Callable]:
    """What the rows say of a share when every share counted as equally likely before: its quantiles and its curve."""
    law = scipy.stats.beta(count + 1, total - count + 1)
    return law.ppf, law.cdf


def average_after(values: np.ndarray) -> tuple[Callable, Callable]:
    """The same for an average, when no average and no spread counted as more likely than another before."""
    law = scipy.stats.t(len(values) - 1, loc=values.mean(), scale=values.std(ddof=1) / math.sqrt(len(values)))
    return law.ppf, law.cdf


def larger(first: tuple[Callable, Callable], second: tuple[Callable, Callable], level: float) -> dict:
    """The chance that the first is larger than the second, the middle of the difference and its range."""
    spots, below = second[0](_GRID), first[1]

    def under(gap: float) -> float:
        """The chance that first minus second lies below `gap`."""
        return float(below(spots + gap).mean())

    middle = float(first[0](0.5) - second[0](0.5))
    width = float(np.ptp(first[0]([0.001, 0.999])) + np.ptp(spots[[4, -5]])) or 1e-9

    def at(share: float) -> float:
        low, high = middle - width, middle + width
        while under(low) > share:
            low -= width
        while under(high) < share:
            high += width
        return float(scipy.optimize.brentq(lambda gap: under(gap) - share, low, high, xtol=width * 1e-9))

    tail = (1 - level) / 2
    return {"chance": 1 - under(0.0), "estimate": at(0.5), "interval": [at(tail), at(1 - tail)]}


# ---- averages by shuffled groups


def _orders(sizes: list[int]) -> tuple[np.ndarray, bool]:
    """Rows of places: all ways to share the rows out among the groups if they are few, else random ones."""
    total = sum(sizes)
    ways = math.factorial(total) if total < 20 else math.inf
    if ways < math.inf:
        for n in sizes:
            ways //= math.factorial(n)
    if ways <= SHUFFLES:

        def share_out(left: tuple[int, ...], rest: list[int]):
            if len(rest) == 1:
                yield left
                return
            for chosen in combinations(left, rest[0]):
                others = tuple(i for i in left if i not in chosen)
                for more in share_out(others, rest[1:]):
                    yield (*chosen, *more)

        return np.array(list(share_out(tuple(range(total)), sizes))), True
    rng = np.random.default_rng(0)
    return rng.permuted(np.tile(np.arange(total), (SHUFFLES, 1)), axis=1), False


def _signs(n: int) -> tuple[np.ndarray, bool]:
    """Every pair may have been the other way round: all ways to turn them if they are few, else random ones."""
    if 2**n <= SHUFFLES:
        return np.array(list(islice(product((1.0, -1.0), repeat=n), 2**n))), True
    return np.random.default_rng(0).choice((1.0, -1.0), size=(SHUFFLES, n)), False


def _in_errors(gap: np.ndarray, error: np.ndarray) -> np.ndarray:
    """How many errors a difference is away from nothing. Without any spread it is no distance or an endless one."""
    with np.errstate(divide="ignore", invalid="ignore"):
        away = np.abs(gap) / error
    return np.where(np.abs(gap) < 1e-12, 0.0, np.where(error == 0, np.inf, away))


def _share_beyond(others: np.ndarray, seen: float, every: bool) -> float:
    """The p-value: how often another order is as far away as the real one, which counts as one of them."""
    beyond = int((others >= seen - 1e-9 * max(1.0, abs(seen) if math.isfinite(seen) else 1.0)).sum())
    return beyond / len(others) if every else (beyond + 1) / (len(others) + 1)


def _range(p_at: Callable[[float], float], estimate: float, step: float, alpha: float) -> list[float] | None:
    """All differences that the same shuffling would not call unusual. None if there are too few orders for that."""
    ends = []
    for side in (-1, 1):
        inside, far = 0.0, step
        for _ in range(60):
            if p_at(estimate + side * far) < alpha:
                break
            inside, far = far, far * 2
        else:
            return None
        for _ in range(30):
            middle = (inside + far) / 2
            inside, far = (inside, middle) if p_at(estimate + side * middle) < alpha else (middle, far)
        ends.append(estimate + side * inside)
    return ends


def shuffled_pair(a: np.ndarray, b: np.ndarray, alpha: float, *, tests: int = 1) -> dict:
    """The averages of two groups, by how far apart they are when the names of the groups are shuffled. The distance is
    counted in errors (Welch), so a different spread of the groups does not disturb it."""
    orders, every = _orders([len(a), len(b)])
    n, m, estimate = len(a), len(b), float(a.mean() - b.mean())
    firsts = np.zeros(orders.shape, dtype=bool)
    np.put_along_axis(firsts, orders[:, :n], True, axis=1)
    firsts = firsts.astype(float)

    def p_at(gap: float) -> float:
        pooled = np.concatenate([a - gap, b])
        pooled = pooled - pooled.mean()
        sums, squares = firsts @ pooled, firsts @ pooled**2
        rest, rest_squares = pooled.sum() - sums, (pooled**2).sum() - squares
        noise = (squares - sums**2 / n) / (n - 1) / n + (rest_squares - rest**2 / m) / (m - 1) / m
        noise[noise < 1e-15 * (pooled**2).sum()] = 0.0
        own = np.var(pooled[:n], ddof=1) / n + np.var(pooled[n:], ddof=1) / m
        away = _in_errors(sums / n - rest / m, np.sqrt(noise))
        seen = _in_errors(np.array(pooled[:n].mean() - pooled[n:].mean()), np.array(math.sqrt(own)))
        return min(1.0, _share_beyond(away, float(seen), every) * tests)

    error = math.sqrt(a.var(ddof=1) / n + b.var(ddof=1) / m)
    interval = _range(p_at, estimate, error or 1.0, alpha) if error else None
    statistic = estimate / error if error else None
    return {
        "estimate": estimate,
        "statistic": statistic,
        "p": p_at(0.0),
        "interval": interval,
        "every": every,
        "orders": len(orders),
    }


def turned_pairs(differences: np.ndarray, alpha: float) -> dict:
    """The average difference within pairs, by how large it gets when pairs are turned round at random."""
    signs, every = _signs(len(differences))
    estimate, n = float(differences.mean()), len(differences)

    def p_at(gap: float) -> float:
        moved = differences - gap
        return _share_beyond(np.abs(signs @ moved) / n, abs(float(moved.mean())), every)

    error = float(differences.std(ddof=1)) / math.sqrt(n)
    interval = _range(p_at, estimate, error, alpha) if error else None
    return {
        "estimate": estimate,
        "statistic": estimate / error if error else None,
        "p": p_at(0.0),
        "interval": interval,
        "every": every,
        "orders": len(signs),
    }


def welch_statistic(rows: list[np.ndarray]) -> np.ndarray:
    """Welch's F of several groups. Each entry holds one group, with a row for each order."""
    n = np.array([g.shape[1] for g in rows], dtype=float)
    means = np.stack([g.mean(axis=1) for g in rows])
    with np.errstate(divide="ignore", invalid="ignore"):
        w = n[:, None] / np.stack([g.var(axis=1, ddof=1) for g in rows])
        centre = (w * means).sum(axis=0) / w.sum(axis=0)
        k = len(rows)
        between = (w * (means - centre) ** 2).sum(axis=0) / (k - 1)
        uneven = ((1 - w / w.sum(axis=0)) ** 2 / (n[:, None] - 1)).sum(axis=0)
        found = between / (1 + 2 * (k - 2) / (k**2 - 1) * uneven)
    return np.nan_to_num(found, nan=np.inf)


def shuffled_several(groups: list[np.ndarray]) -> dict:
    """Whether the averages of three or more groups are further apart than after shuffling the names of the groups."""
    orders, every = _orders([len(g) for g in groups])
    pooled, ends = np.concatenate(groups), np.cumsum([len(g) for g in groups])[:-1]
    seen = float(welch_statistic([g[None] for g in groups])[0])
    others = np.concatenate(
        [
            welch_statistic(np.split(pooled[orders[i : i + CHUNK]], ends, axis=1))
            for i in range(0, len(orders), CHUNK)
        ]
    )
    return {
        "statistic": seen if math.isfinite(seen) else None,
        "p": _share_beyond(others, seen, every),
        "every": every,
        "orders": len(orders),
    }


# ---- how many rows

MOST_ROWS = 10_000_000


def average_power(rows: float, size: float, alpha: float) -> float:
    """The chance to find a difference of `size` standard deviations with `rows` in each of two groups."""
    df, shift = 2 * rows - 2, abs(size) * math.sqrt(rows / 2)
    limit = scipy.stats.t.isf(alpha / 2, df)
    if df > 2_000:  # the bell curve is the same by then, and quicker
        return float(scipy.stats.norm.sf(limit - shift))
    return float(scipy.stats.nct.sf(limit, df, shift))


def share_power(rows: float, base: float, other: float, alpha: float) -> float:
    """The chance that a chi-squared test tells two shares apart."""
    middle = (base + other) / 2
    plain, own = (
        math.sqrt(2 * middle * (1 - middle)),
        math.sqrt(base * (1 - base) + other * (1 - other)),
    )
    limit = scipy.stats.norm.isf(alpha / 2) * plain
    return float(scipy.stats.norm.cdf((abs(base - other) * math.sqrt(rows) - limit) / own))


def event_power(rows: float, base: float, other: float, alpha: float) -> float:
    """The chance that a log-rank test tells two groups apart, in which `base` and `other` are the shares to whom it
    happens while they are watched (Schoenfeld)."""
    ratio = math.log(math.log1p(-other) / math.log1p(-base))
    events = rows * (base + other)
    return float(scipy.stats.norm.cdf(abs(ratio) * math.sqrt(events) / 2 - scipy.stats.norm.isf(alpha / 2)))


def rows_for(power_at: Callable[[float], float], power: float) -> int | None:
    """The fewest rows per group with that power, or None above ten million."""
    low, high = 2, 4
    if power_at(low) >= power:
        return low
    while power_at(high) < power:
        low, high = high, high * 2
        if high > MOST_ROWS:
            return None
    while high - low > 1:
        middle = (low + high) // 2
        low, high = (low, middle) if power_at(middle) >= power else (middle, high)
    return high


def size_for(power_of: Callable[[float], float], power: float, most: float) -> float | None:
    """The smallest difference that is found with that power, up to `most`."""
    if power_of(most) < power:
        return None
    return float(scipy.optimize.brentq(lambda size: power_of(size) - power, most * 1e-9, most, xtol=1e-12))
