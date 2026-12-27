"""Whether a link of two columns is the same inside the groups of a third one, and over time.

A link of all rows can turn round, or nearly vanish, once rows are compared only with others of their own group: big
hospitals treat the worst cases, so a good treatment looks bad. Every link that is shown is looked at again inside the
columns with a few labels and inside ten parts of each date. Nobody can tell from the numbers which figure is right, so
the note only says that they differ."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import polars as pl
import scipy  # its parts load when they are first used

from . import links

LINKS = 20  # so many are looked at, the strongest first
ROWS = 20_000
LABELS = 20  # a column with more is no way to split the rows
WAYS = 40  # columns to look inside of
PIECES = 10  # equal parts of a date
MOST_ROWS = 0.8  # of the rows must lie in groups that are large enough
HALF, FELL = 0.5, 0.1
OUTSIDE = 0.05  # of the rows may lie in the wrong piece of a column cut into ranges


@dataclass
class Way:
    """A column to look inside of: which group every row is in, -1 for none, and whether it is a date."""

    name: str
    group: np.ndarray
    dated: bool = False


def ways(df: pl.DataFrame, columns: list[str]) -> list[Way]:
    """Columns of `columns` with a few labels, and dates cut into ten equal parts."""
    out = []
    for column in columns:
        values = df[column]
        if values.dtype.is_temporal():
            number = values.to_physical().cast(pl.Float64).to_numpy()
            present = ~np.isnan(number)
            if present.sum() < 2 * links.FEWEST or len(np.unique(number[present])) < PIECES:
                continue
            group = np.full(len(number), -1)
            group[present] = links._parts(number[present], PIECES, None)
            out.append(Way(column, group, True))
        elif not values.dtype.is_float() and 2 <= values.drop_nulls().n_unique() <= LABELS:
            codes = values.cast(pl.String).rank("dense").cast(pl.Int64).fill_null(0).to_numpy() - 1
            out.append(Way(column, codes))
    return out[:WAYS]


@dataclass
class _Side:
    """One column of a link, as numbers whose averages can be taken: ranks, or 0 and 1 for each label but one."""

    values: np.ndarray
    present: np.ndarray


def _side(column: np.ndarray, number: bool, people: np.ndarray | None) -> _Side | None:
    present = ~np.isnan(column) if number else column >= 0
    if present.sum() < links.FEWEST:
        return None
    if number:
        kept = np.zeros((len(column), 1))
        kept[present, 0] = links.ranks(column[present])
        return _Side(kept, present)
    joined = links._joined(column[present], None if people is None else links._codes(people[present]))
    if joined.max() == 0:
        return None
    kept = np.zeros((len(column), joined.max()))
    kept[present] = links._dummies(joined)[:, 1:]
    return _Side(kept, present)


def _apart(values: np.ndarray, group: np.ndarray, weight: np.ndarray) -> np.ndarray:
    """What is left of each value without the average of its group."""
    held = np.maximum(np.bincount(group, weight), 1e-300)
    means = np.stack([np.bincount(group, weight * c) / held for c in values.T], 1)
    return values - means[group]


def _strength(a: np.ndarray, b: np.ndarray, weight: np.ndarray) -> tuple[float, bool]:
    """How strongly two sides go together (their first canonical correlation), and whether it has a sign."""
    w = np.sqrt(weight)[:, None]
    a, b = a * w, b * w
    if a.shape[1] == b.shape[1] == 1:
        both = float(np.sqrt((a**2).sum() * (b**2).sum()))
        return (float(np.clip((a * b).sum() / both, -1, 1)) if both > 1e-12 else 0.0), True

    def whitened(x: np.ndarray) -> np.ndarray:
        size, turn = np.linalg.eigh(x.T @ x)
        fine = size > 1e-9 * max(size.max(), 1e-300)
        return x @ (turn[:, fine] / np.sqrt(size[fine]))

    one, two = whitened(a), whitened(b)
    if not one.shape[1] or not two.shape[1]:
        return 0.0, False
    return float(np.clip(np.linalg.svd(one.T @ two, compute_uv=False)[0], 0, 1)), False


def _by_chance(one: int, two: int) -> float:
    if min(one, two) == 1:
        return max(one, two)
    u, v = np.sqrt(one), np.sqrt(two)
    return (u + v) ** 2 - 1.2 * (u + v) * (1 / u + 1 / v) ** (1 / 3)


def _cuts(way: Way, side: _Side) -> bool:
    """Whether the groups are one side of the link cut into pieces, such as age in bands: each holds a range of its own.
    Inside a band the age hardly differs, so a real link seems gone there. That a group and a side go together strongly
    is not enough: so they do as well where a link truly comes from the groups."""
    keep = side.present & (way.group >= 0)
    if side.values.shape[1] > 1 or keep.sum() < links.FEWEST:
        return False
    group, value = links._codes(way.group[keep]), side.values[keep, 0]
    if group.max() < 1:
        return False
    order = np.argsort([np.median(value[group == g]) for g in range(group.max() + 1)])
    place = np.argsort(order)[group]
    outside = np.zeros(len(value), dtype=bool)
    for at in range(group.max()):  # the best cut between two neighbours, and who lies on its wrong side
        pair = place >= at, place <= at + 1
        near = np.flatnonzero(pair[0] & pair[1])
        near = near[np.argsort(value[near], kind="stable")]
        upper = place[near] > at
        wrong = np.r_[0, np.cumsum(upper)] + np.r_[np.cumsum((~upper)[::-1])[::-1], 0]
        ends = np.r_[True, np.diff(value[near]) > 0, True]  # equal values stay together
        cut = np.flatnonzero(ends)[np.argmin(wrong[ends])]
        outside[near[:cut][upper[:cut]]] = outside[near[cut:][~upper[cut:]]] = True
    return bool(outside.mean() <= OUTSIDE)


@dataclass
class _Look:
    way: Way
    whole: float
    within: float
    p_turned: float  # that the other sign inside is chance
    p_less: float  # that the link is as strong inside as in all rows


def _look(way: Way, a: _Side, b: _Side, table: links.Table, weight: np.ndarray) -> _Look | None:
    keep = a.present & b.present & (way.group >= 0)
    of = keep.sum()
    if of < links.FEWEST:
        return None
    x, y, group, w = a.values[keep], b.values[keep], way.group[keep], weight[keep]
    people = None if table.people is None else links._codes(table.people[keep])

    def counting(one: np.ndarray, two: np.ndarray, who: np.ndarray | None, part: np.ndarray) -> float:
        rows = links._counting([one, two], len(one), who, table.in_order)
        return rows * part.sum() ** 2 / (part**2).sum() / len(part)

    group = links._codes(group)
    left, right = _apart(x, group, w), _apart(y, group, w)
    if not left.any() or not right.any():
        return None
    per_row = counting(left, right, people, w) / len(left)
    held = np.bincount(group)
    differs = [np.bincount(group, (part**2).sum(1)) > 1e-9 * held for part in (left, right)]
    fine = (held * per_row >= links.FEWEST) & differs[0] & differs[1]
    inside = fine[group]
    if inside.sum() < MOST_ROWS * of or fine.sum() < 2:
        return None
    if not inside.all():
        x, y, w, left, right = x[inside], y[inside], w[inside], left[inside], right[inside]
        people = None if people is None else links._codes(people[inside])
    one_group = np.zeros(len(x), dtype=int)
    top, bottom = _apart(x, one_group, w), _apart(y, one_group, w)
    many, few = counting(top, bottom, people, w), counting(left, right, people, w)
    few = max(few - fine.sum() + 1, 4)
    (whole, signed), (within, _) = _strength(top, bottom, w), _strength(left, right, w)
    turned = 1.0
    if signed and whole * within < 0:
        free = few if people is None else min(few, people.max() + 1)
        turned = 2 * float(
            links._t_beyond(
                abs(within) * np.sqrt((few - 2) / max(1 - within**2, 1e-12)), max(free - fine.sum() - 1, 1)
            )
        )
    chance = _by_chance(x.shape[1], y.shape[1])
    if not signed:
        whole = float(links._less_chance(whole**2, many, chance))
        within = float(links._less_chance(within**2, few, chance))
    less = np.arctanh(min(abs(whole), 0.9999)) - np.arctanh(min(max(within * np.sign(whole or 1), 0), 0.9999))
    error = links.WIDER * np.sqrt(1 / max(many - 3, 1) + 1 / max(few - 3, 1))
    return _Look(way, whole, within, turned, float(scipy.stats.norm.sf(less / error)))


def _passes(p: list[float]) -> np.ndarray:
    """Holm, at 5%, over all looks at one link."""
    order, out = np.argsort(p), np.zeros(len(p), dtype=bool)
    for place, i in enumerate(order):
        if p[i] > links.FALSE / (len(p) - place):
            break
        out[i] = True
    return out


def note(table: links.Table, first: int, second: int, among: list[Way], weight: np.ndarray) -> dict | None:
    """What to say beside the link of two columns of the table, if it is another one inside some groups."""
    sides = [_side(table.columns[i], table.numbers[i], table.people) for i in (first, second)]
    if None in sides:
        return None
    among = [way for way in among if not any(_cuts(way, side) for side in sides)]
    looks = [found for way in among if (found := _look(way, *sides, table, weight))]
    if not looks:
        return None
    turned, less = _passes([k.p_turned for k in looks]), _passes([k.p_less for k in looks])
    turns = [k for k, passed in zip(looks, turned, strict=True) if passed and abs(k.within) > links.LIMIT]
    gone = [
        k
        for k, passed in zip(looks, less, strict=True)
        if passed and abs(k.within) < HALF * abs(k.whole) and abs(k.whole) - abs(k.within) > FELL
    ]
    if turns:
        found, kind = max(turns, key=lambda k: abs(k.within)), "turns"
    elif gone:
        found, kind = min(gone, key=lambda k: abs(k.within)), "gone"
    else:
        return None
    by = found.way.name
    place = f"each part of {by}" if found.way.dated else f"each {by}"
    words = "It turns round inside" if kind == "turns" else "It is mostly gone inside"
    return {
        "kind": kind,
        "by": by,
        "all": round(found.whole, 4),
        "inside": round(found.within, 4),
        "text": f"{words} {place}: {abs(found.whole):.2f} in all rows, {_other(found)} there.",
    }


def _other(found: _Look) -> str:
    opposite = found.whole * found.within < 0 and abs(found.within) >= 0.05
    return f"{abs(found.within):.2f}{' the other way' if opposite else ''}"


def notes(
    df: pl.DataFrame, table: links.Table, pairs: list[tuple[int, int]], among: list[str], weight=None
) -> list[dict | None]:
    """The note of each pair of columns. Not to look inside of: the two themselves, which is left to `among`."""
    some = np.arange(df.height)
    if df.height > ROWS:
        some = np.sort(np.random.default_rng(0).choice(df.height, ROWS, replace=False))
    people = None if table.people is None else links._codes(table.people[some])
    part = links.Table([c[some] for c in table.columns], table.numbers, people, table.in_order, table.names)
    found = ways(df[some], among)
    weights = np.ones(len(some)) if weight is None else weight[some]

    def one(at: int) -> dict | None:
        i, j = pairs[at]
        own = {part.names[i], part.names[j]}
        return note(part, i, j, [w for w in found if w.name not in own], weights)

    return links._each(one, range(min(len(pairs), LINKS))) + [None] * max(len(pairs) - LINKS, 0)


def even(outcome: np.ndarray) -> np.ndarray:
    """Weights that let every outcome count the same, as in the links with a target."""
    present = outcome >= 0
    size = np.bincount(outcome[present])
    out = np.zeros(len(outcome))
    out[present] = 1 / np.maximum(size, 1)[outcome[present]]
    return out / out[present].mean() if present.any() else out + 1
