"""How strongly columns go together, and which of many links are more than chance.

One measure from 0 to 1 for numbers, labels, dates, a target and a time with an event. A list of links allows for the
number of pairs that were compared, for people with several rows and for rows in time order, and it stays empty when
nothing is there. `measure` is exact for two columns. `between` compares all pairs at once with products of
matrices, and calculates again exactly what might be listed.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

import numpy as np
import polars as pl
import scipy
import scipy.special
import scipy.stats

from . import portable as core
from .folds import at_once
from .stats import words

LIMIT = 0.1  # the smallest strength that is worth a word
CLEAR = 0.3
FALSE = 0.05  # share of the listed links that may be false
FEWEST = 30  # rows that count, below which a pair is not ranked
SMALL = 10  # rows, or people, below which a label joins another one
EXPECTED = 5
PEOPLE = 100  # that count, below which no link is looked for
LARGEST = 0.015  # share of the rows that one person may hold
CAREFUL = 0.8  # how alike the rows of a person are is only an estimate
WIDER = 1.03  # the spread of a rank correlation against that of a plain one
BENDS = 20_000  # rows that decide whether a link is curved
PARTS = 10
OUTCOMES = 20  # whole numbers with more different values than this are amounts
LABELS = 50  # a column with more is closer to a name


@dataclass
class Link:
    """What two columns have in common. `strength` keeps its sign for a line; NaN where the pair cannot be ranked."""

    strength: float
    p: float
    counts: float  # rows that count: fewer than there are when people or moments repeat
    form: str  # line, curve, groups or labels
    rows: int


NOTHING = Link(np.nan, np.nan, 0.0, "", 0)


@dataclass
class Listed:
    """Which links stand out. The low end of the range also gives their order."""

    kept: np.ndarray
    low: np.ndarray
    high: np.ndarray
    passed: int
    smallest: float | None  # the weakest link that could have been told from chance


@dataclass
class Table:
    """Columns ready to be compared: numbers as they are with NaN for blanks, labels as codes with -1."""

    columns: list[np.ndarray]
    numbers: list[bool]
    people: np.ndarray | None = None
    in_order: bool = False  # one row per moment, from the first to the last
    names: list[str] = field(default_factory=list)


# ---- building blocks


def values_of(column: pl.Series) -> tuple[np.ndarray, bool]:
    """A column as this file wants it, and whether it is a number. Dates are numbers, yes and no are labels."""
    if column.dtype.is_temporal():
        return core._as_float(column.to_physical()), True
    if core._is_numeric(column.dtype) and column.dtype != pl.Boolean:
        return core._as_float(column), True
    codes = words(column).rank("dense").cast(pl.Int64) - 1
    return codes.fill_null(-1).to_numpy(), False


def _each(look: Callable, places: Iterable[int]) -> list:
    """Several columns at a time: sorting leaves Python free for the next one. Each keeps to one core, or the threads
    of the matrix products would wait for each other."""
    from threadpoolctl import threadpool_limits

    with threadpool_limits(1), ThreadPoolExecutor(at_once()) as pool:
        return list(pool.map(look, places))


# The chances beyond a value, straight from the functions that scipy.stats ends up at. For thousands of single numbers
# its checks take most of the time.
def _f_beyond(value, first, second):
    return scipy.special.fdtrc(first, second, value)


def _t_beyond(value, free):
    return scipy.special.stdtr(free, -value)


def _chi2_beyond(value, free):
    return scipy.special.chdtrc(free, value)


def _by_chance(both: float, one: float, other: float, total: float) -> float:
    """Fisher's exact test, two-sided: the chance of a table of two by two that is as rare as this one, or rarer.
    `both` rows have both, `one` and `other` rows have each."""
    k = np.arange(max(0, one + other - total), min(one, other) + 1)
    if len(k) < 2:
        return 1.0
    log = scipy.special.gammaln
    chance = -(log(k + 1) + log(one - k + 1) + log(other - k + 1) + log(total - one - other + k + 1))
    chance = np.exp(chance - scipy.special.logsumexp(chance))
    return float(min(1.0, chance[chance <= chance[int(both - k[0])] * (1 + 1e-7)].sum()))


def ranks(values: np.ndarray) -> np.ndarray:
    """Ranks with average 0 and variance 1; equal values share theirs."""
    r = scipy.stats.rankdata(values)
    r -= r.mean()
    spread = np.sqrt((r**2).mean())
    return r / spread if spread else r


def _codes(values: np.ndarray) -> np.ndarray:
    return np.unique(values, return_inverse=True)[1]


def _dummies(codes: np.ndarray, kind: type = np.float64) -> np.ndarray:
    out = np.zeros((len(codes), codes.max() + 1), dtype=kind)
    out[np.arange(len(codes)), codes] = 1
    return out


def _held(codes: np.ndarray, people: np.ndarray | None) -> np.ndarray:
    """Rows per code, or people per code when they have several rows."""
    if people is None:
        return np.bincount(codes)
    width = people.max() + 1
    return np.bincount(np.unique(codes * width + people) // width, minlength=codes.max() + 1)


def _parts(values: np.ndarray, k: int, people: np.ndarray | None) -> np.ndarray:
    """k equal parts. Equal values stay in one part, and a small part joins its neighbour."""
    middle = scipy.stats.rankdata(values) - 0.5
    part = _codes(np.minimum((middle * k // len(values)).astype(int), k - 1))
    while part.max() > 1:
        held = _held(part, people)
        q = int(held.argmin())
        if held[q] >= SMALL:
            break
        part = np.where(part >= max(q, 1), part - 1, part)
    return part


def _joined(codes: np.ndarray, people: np.ndarray | None) -> np.ndarray:
    """Labels with few rows, or few people, become one: the two smallest, again and again."""
    codes = _codes(codes)
    while codes.max() > 0:
        held = _held(codes, people)
        if held.min() >= SMALL:
            break
        a, b = np.sort(np.argsort(held, kind="stable")[:2])
        codes = np.where(codes == b, a, codes)
        codes = np.where(codes > b, codes - 1, codes)
    return codes


def _versions(sizes: np.ndarray) -> list[tuple[np.ndarray, np.ndarray]]:
    """A label column with its own labels, then with the two smallest joined, and so on down to two labels: for each,
    which label every one belongs to, and the sizes."""
    out = [(np.arange(len(sizes)), sizes.astype(float))]
    while len(out[-1][1]) > 2:
        belongs, held = out[-1]
        a, b = np.sort(np.argsort(held, kind="stable")[:2])
        belongs = np.where(belongs == b, a, belongs)
        joined = np.delete(held, b)
        joined[a] += held[b]
        out.append((np.where(belongs > b, belongs - 1, belongs), joined))
    return out


def _centred(codes: np.ndarray) -> np.ndarray:
    d = _dummies(codes)
    share = d.mean(0)
    return (d - share) / np.sqrt(share)


def _alike(columns: np.ndarray, people: np.ndarray) -> tuple[float, float]:
    """How alike the rows of one person are, from 0 to 1, and how many rows a person has, seen from a row."""
    held = np.bincount(people).astype(float)
    sums = np.stack([np.bincount(people, c) for c in columns.T], 1)
    whole, pairs = float((columns**2).sum()), float((held * (held - 1)).sum())
    if not pairs or not whole:
        return 0.0, 1.0
    alike = (float((sums**2).sum()) - whole) / pairs * len(people) / whole
    return max(0.0, alike), float((held**2).sum()) / len(people)


def _follows(columns: np.ndarray, present: np.ndarray | None = None) -> np.ndarray:
    """How a column goes with itself 1, 2, 3 ... rows later, for the first quarter of the rows."""
    n = len(columns)

    def lagged(x: np.ndarray) -> np.ndarray:
        size = scipy.fft.next_fast_len(2 * n)
        f = scipy.fft.rfft(x, size, axis=0)
        return scipy.fft.irfft((np.abs(f) ** 2).sum(1), size)[: n // 4 + 1]

    out = lagged(columns)
    if present is not None and not present.all():
        # Blanks count as nothing, not as an average value.
        pairs = np.maximum(lagged(present[:, None].astype(float)), 1)
        out = out / pairs * np.linspace(1, 1 - (n // 4) / n, len(out)) * n
    return out[1:] / out[0] if out[0] else out[1:] * 0


def _inflation(a: np.ndarray, b: np.ndarray, n: int) -> float:
    """How many neighbouring rows tell as much as one independent row, for two columns that follow themselves."""
    weight = 1 - np.arange(1, len(a) + 1) / n

    def one(product: np.ndarray) -> float:
        return max(1.0, 1 + 2 * float(np.cumsum(weight * product).max(initial=0)))

    return max(one(a * b), one(a * a), one(b * b))


def _less_chance(share: np.ndarray | float, counts: np.ndarray | float, by_chance: np.ndarray | float):
    """The root of an explained share, less what as many groups explain by chance."""
    left = np.maximum(counts - 1 - by_chance, 1)
    return np.sqrt(np.clip(1 - (1 - share) * (counts - 1) / left, 0, 1))


def rows_per_person(people: np.ndarray) -> tuple[np.ndarray | None, int | None]:
    """The rows to use, so that at least 100 people count and none holds more than 1.5% of the rows. The second value
    is the most rows per person, if some were left out. No rows at all: people are too few to look for links."""
    held = np.bincount(people)

    def fair(most: int) -> bool:
        left = np.minimum(held[held > 0], most).astype(float)
        return left.sum() ** 2 / (left**2).sum() >= PEOPLE and left.max() / left.sum() <= LARGEST

    if fair(held.max()):
        return np.arange(len(people)), None
    if not fair(1):
        return None, None
    most, beyond = 1, int(held.max())  # the share of the largest grows with the limit, so halving finds it
    while beyond - most > 1:
        middle = (most + beyond) // 2
        most, beyond = (middle, beyond) if fair(middle) else (most, middle)
    order = np.random.default_rng(0).permutation(len(people))
    order = order[np.argsort(people[order], kind="stable")]
    starts = np.r_[0, np.cumsum(held)[:-1]]
    return np.sort(order[np.arange(len(people)) - starts[people[order]] < most]), most


# ---- two columns


def _counting(z: list[np.ndarray], n: int, people: np.ndarray | None, in_order: bool) -> float:
    """How many of n rows count for two columns."""
    counts = float(n)
    if people is not None:
        (a, held), (b, _) = _alike(z[0], people), _alike(z[1], people)
        counts = CAREFUL * n / (1 + (held - 1) * a * b)
    if in_order:
        counts = min(counts, n / _inflation(_follows(z[0]), _follows(z[1]), n))
    return counts


def _bend(values: np.ndarray, z: np.ndarray, counts: float, people: np.ndarray | None) -> tuple[float, float]:
    """The strength of a curve through equal parts of `values`, and the p-value of what a line misses."""
    k = int(np.clip(counts // 20, 3, PARTS))
    part = _parts(values, k, people)
    k = part.max() + 1
    if k < 3:
        return 0.0, 1.0
    n, size = len(z), np.bincount(part)
    share = float((np.bincount(part, z) ** 2 / size).sum() / n)
    step = part - part.mean()
    line = float((step @ z / n) ** 2 / (step @ step / n))
    limit = counts if people is None else min(counts, people.max() + 1)
    f = max(share - line, 0) / (k - 2) / max((1 - share) / max(counts - k, 1), 1e-300)
    return float(_less_chance(share, counts, k - 1)), float(_f_beyond(f, k - 2, max(limit - k, 1)))


def _numbers(a: np.ndarray, b: np.ndarray, people: np.ndarray | None, in_order: bool) -> Link:
    if np.ptp(a) == 0 or np.ptp(b) == 0:
        return NOTHING
    n, za, zb = len(a), ranks(a), ranks(b)
    counts = _counting([za[:, None], zb[:, None]], n, people, in_order)
    if counts < FEWEST:
        return NOTHING
    r = float(np.clip(za @ zb / n, -1, 1))
    free = counts if people is None else min(counts, people.max() + 1)
    straight = 2 * _t_beyond(abs(r) * np.sqrt((counts - 2) / max(1 - r * r, 1e-12)), free - 2)
    if n > BENDS:
        some = np.sort(np.random.default_rng(0).choice(n, BENDS, replace=False))
        a, b, za, zb = a[some], b[some], ranks(a[some]), ranks(b[some])
        people = None if people is None else _codes(people[some])
        less = counts * BENDS / n
    else:
        less = counts
    (s1, p1), (s2, p2) = _bend(a, zb, less, people), _bend(b, za, less, people)
    curved = 3 * min(p1, p2) < 0.001 and max(s1, s2) > abs(r) + 0.05
    p = min(1.0, 3 * min(float(straight), p1, p2))
    return Link(max(s1, s2) if curved else r, p, counts, "curve" if curved else "line", n)


def _number_label(values: np.ndarray, codes: np.ndarray, people: np.ndarray | None, in_order: bool) -> Link:
    codes = _joined(codes, people)
    if np.ptp(values) == 0 or codes.max() == 0:
        return NOTHING
    n, z = len(values), ranks(values)
    counts = _counting([_centred(codes), z[:, None]], n, people, in_order)
    fits = [v for v in _versions(np.bincount(codes)) if v[1].min() / n * counts >= EXPECTED]
    if counts < FEWEST or not fits:
        return NOTHING
    codes = fits[0][0][codes]
    size = np.bincount(codes)
    k, share = len(size), float((np.bincount(codes, z) ** 2 / size).sum() / n)
    free = counts if people is None else min(counts, people.max() + 1)
    f = share / (k - 1) / max((1 - share) / (counts - k), 1e-300)
    p = float(_f_beyond(f, k - 1, max(free - k, 1)))
    return Link(float(_less_chance(share, counts, k - 1)), p, counts, "groups", n)


def _expected(cells: np.ndarray) -> np.ndarray:
    return np.outer(cells.sum(1), cells.sum(0)) / cells.sum()


def _cell_strength(cells: np.ndarray, counts: float) -> float:
    """The best correlation after giving each label a number, less what chance gives."""
    share = cells / cells.sum()
    usual = _expected(share)
    best = float(np.linalg.svd((share - usual) / np.sqrt(usual), compute_uv=False)[0]) ** 2
    rows, columns = cells.shape
    if min(rows, columns) == 2:
        chance = max(rows, columns) - 1
    else:
        u, v = np.sqrt(rows - 1), np.sqrt(columns - 1)
        chance = (u + v) ** 2 - 1.2 * (u + v) * (1 / u + 1 / v) ** (1 / 3)
    return float(_less_chance(best, counts, chance))


def _cell_p(cells: np.ndarray, counts: float, people: int | None) -> float:
    usual = _expected(cells)
    free = (cells.shape[0] - 1) * (cells.shape[1] - 1)
    x = float(((cells - usual) ** 2 / usual).sum()) * counts / cells.sum()
    if people is None:
        return float(_chi2_beyond(x, free))
    return float(_f_beyond(x / free, free, max(min(counts, people) - 1 - free, 1)))


def _fit(first: list, second: list, counts: float) -> tuple[int, int] | None:
    """The first versions of two label columns where every expected count is 5. The side with the smaller label joins."""
    a = b = 0
    while True:
        x, y = first[a][1], second[b][1]
        small, other = x.min() / x.sum(), y.min() / y.sum()
        if small * other * counts >= EXPECTED:
            return a, b
        more, also = a + 1 < len(first), b + 1 < len(second)
        if not more and not also:
            return None
        if more and (small <= other or not also):
            a += 1
        else:
            b += 1


def _sum_cells(cells: np.ndarray, rows: np.ndarray, columns: np.ndarray) -> np.ndarray:
    out = np.zeros((rows.max() + 1, columns.max() + 1))
    np.add.at(out, (rows[:, None], columns[None, :]), cells)
    return out


def _cells(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    width = b.max() + 1
    return np.bincount(a * width + b, minlength=(a.max() + 1) * width).reshape(-1, width).astype(float)


def _two_labels(a: np.ndarray, b: np.ndarray, people: np.ndarray | None, in_order: bool) -> Link:
    a, b = _joined(a, people), _joined(b, people)
    if (
        in_order or a.max() == 0 or b.max() == 0
    ):  # in time order false links between labels remained in the trials
        return NOTHING
    counts = _counting([_centred(a), _centred(b)], len(a), people, False)
    if counts < FEWEST:
        return NOTHING
    first, second = _versions(np.bincount(a)), _versions(np.bincount(b))
    fits = _fit(first, second, counts)
    if fits is None:
        return NOTHING
    cells = _sum_cells(_cells(a, b), first[fits[0]][0], second[fits[1]][0])
    p = _cell_p(cells, counts, None if people is None else people.max() + 1)
    return Link(_cell_strength(cells, counts), p, counts, "labels", len(a))


def measure(table: Table, i: int, j: int) -> Link:
    """The link of two columns, from the rows that have both."""
    a, b = table.columns[i], table.columns[j]
    one, two = table.numbers[i], table.numbers[j]
    keep = (~np.isnan(a) if one else a >= 0) & (~np.isnan(b) if two else b >= 0)
    if keep.sum() < FEWEST:
        return NOTHING
    people = table.people
    if not keep.all():
        a, b, people = a[keep], b[keep], None if people is None else _codes(people[keep])
    if one and two:
        return _numbers(a, b, people, table.in_order)
    if one or two:
        return _number_label(a if one else b, b if one else a, people, table.in_order)
    return _two_labels(a, b, people, table.in_order)


def measure_all(table: Table, pairs: list[tuple[int, int]]) -> list[Link]:
    return _each(lambda n: measure(table, *pairs[n]), range(len(pairs)))


# ---- all pairs of columns at once


@dataclass
class Pairs:
    """Every pair that can be ranked, as arrays of the same length, and how many had too few rows that count."""

    first: np.ndarray
    second: np.ndarray
    strength: np.ndarray
    p: np.ndarray
    counts: np.ndarray
    form: np.ndarray
    too_few: int


class _Some:
    """The numbers of some rows of a table that is ready."""

    def __init__(self, ready: _Ready, rows: np.ndarray):
        self.z, self.has = ready.z[rows], ready.has[rows]
        self.squares = (self.z**2).T @ self.has


class _Ready:
    """The columns of a table that differ, each ranked or coded once. Blanks are 0 beside a column of 0 and 1."""

    def __init__(self, table: Table):
        n = len(table.columns[0]) if table.columns else 0
        self.rows, self.people, self.in_order = n, table.people, table.in_order
        self.numbers, self.labels, z, has, codes = [], [], [], [], {}
        alike, held, follows = {}, {}, {}

        def prepare(i: int) -> tuple | None:
            column, number = table.columns[i], table.numbers[i]
            present = ~np.isnan(column) if number else column >= 0
            if present.sum() < FEWEST or np.ptp(column[present]) == 0:
                return None
            own = None if self.people is None else _codes(self.people[present])
            if number:
                kept = np.zeros(n, dtype=np.float32)
                kept[present] = parts = ranks(column[present])
                parts = parts[:, None]
            else:
                joined = _joined(column[present], own)
                if joined.max() == 0:
                    return None
                kept = np.full(n, -1)
                kept[present] = joined
                parts = _centred(joined) if own is not None or self.in_order else None
            if own is not None:
                alike[i], held[i] = _alike(parts, own)
            if self.in_order:
                whole = np.zeros((n, parts.shape[1]))
                whole[present] = parts
                follows[i] = _follows(whole, present)
            return kept, present

        ready = _each(prepare, range(len(table.columns)))
        for i, found in enumerate(ready):
            if found and table.numbers[i]:
                self.numbers.append(i)
                z.append(found[0])
                has.append(found[1])
            elif found:
                self.labels.append(i)
                codes[i] = found[0]
        self.codes, self.used = codes, [*self.numbers, *self.labels]
        self.z = np.stack(z, 1) if z else np.zeros((n, 0), dtype=np.float32)
        self.has = np.stack(has, 1).astype(np.float32) if z else self.z
        whole = np.column_stack([self.has, *((codes[i] >= 0).astype(np.float32) for i in self.labels)])
        self.both = (whole.T @ whole).round().astype(float)  # rows with a value in both columns
        self.squares = (self.z**2).T @ whole  # of the ranks of a number where another column has a value
        self.counts = self.both.copy()
        if self.people is not None:
            a = np.array([alike[i] for i in self.used])
            m = np.array([held[i] for i in self.used])
            self.counts = CAREFUL * self.both / (1 + (np.maximum.outer(m, m) - 1) * np.outer(a, a))
        if self.in_order and self.used:
            self.counts = np.minimum(
                self.counts, self.both / self._inflations(np.stack([follows[i] for i in self.used], 1))
            )
        self.most = np.inf if self.people is None else self.people.max() + 1

    def _inflations(self, follows: np.ndarray) -> np.ndarray:
        weight = (1 - np.arange(1, len(follows) + 1) / self.rows)[:, None]
        out = np.empty((follows.shape[1],) * 2)
        for t in range(len(out)):
            out[t] = np.maximum(1, 1 + 2 * np.cumsum(follows * follows[:, [t]] * weight, 0).max(0, initial=0))
        own = np.diag(out)
        return np.maximum(out, np.maximum.outer(own, own))

    def explained(self, q: int, codes: np.ndarray, sample: _Some | None = None, steps: bool = False):
        """The share of each number that groups of rows explain and, with `steps`, the share of a line through the
        groups in their order. `codes` is -1 where column q has none. `sample` looks at some of the rows."""
        look = sample or self
        inside = codes >= 0
        full = inside.all()
        d = _dummies(codes if full else np.where(inside, codes, 0), np.float32)
        if not full:
            d[~inside] = 0
        size, sums = (d.T @ look.has).astype(float), (d.T @ look.z).astype(float)
        n, total = np.maximum(size.sum(0), 1), sums.sum(0)
        whole = np.maximum(look.squares[:, q] - total**2 / n, 1e-12)
        share = ((sums**2 / np.maximum(size, 1)).sum(0) - total**2 / n) / whole
        if not steps:
            return np.clip(share, 0, 1), None
        h = np.arange(len(size))[:, None]
        middle = (h * size).sum(0)
        along = (h * sums).sum(0) - middle * total / n
        apart = (h**2 * size).sum(0) - middle**2 / n
        return np.clip(share, 0, 1), np.clip(along**2 / np.maximum(apart, 1e-12) / whole, 0, 1)


def between(table: Table) -> Pairs:
    """The links of all pairs of columns. With blanks the ranks are those of a whole column, which shifts a strength by
    a few thousandths; `measure` gives the exact one."""
    ready, found, too_few = _Ready(table), [], 0
    for one, few in (_among_numbers(ready), _labels_and_numbers(ready), _among_labels(ready)):
        found += one
        too_few += few
    if not found:
        none = np.zeros(0)
        return Pairs(none.astype(int), none.astype(int), none, none, none, none.astype(str), too_few)
    parts = [np.concatenate(p) for p in zip(*found, strict=True)]
    return Pairs(parts[0], parts[1], *parts[2:], too_few)


def _among_numbers(r: _Ready) -> tuple[list, int]:
    p = len(r.numbers)
    if p < 2:
        return [], 0
    counts, n = r.counts[:p, :p], np.maximum(r.both[:p, :p], 1)
    sums = r.z.T @ r.has  # of the ranks of one column where the other has a value
    squares = (r.z**2).T @ r.has - sums**2 / n
    line = (r.z.T @ r.z - sums * sums.T / n) / np.sqrt(np.maximum(squares * squares.T, 1e-12))
    line = np.clip(line.astype(float), -1, 1)
    free = np.minimum(counts, r.most) - 2
    with np.errstate(invalid="ignore"):
        t = np.abs(line) * np.sqrt(np.maximum(counts - 2, 0) / np.maximum(1 - line**2, 1e-12))
        straight = 2 * _t_beyond(t, np.maximum(free, 1))
    some = None
    if r.rows > BENDS:
        some = np.sort(np.random.default_rng(0).choice(r.rows, BENDS, replace=False))
    less = counts * (1 if some is None else BENDS / r.rows)
    sample = None if some is None else _Some(r, some)
    wanted = np.clip(less // 20, 3, PARTS).astype(int)
    bent, bent_p = np.zeros((p, p)), np.ones((p, p))

    def bend(c: int) -> None:
        z = r.z[:, c] if some is None else r.z[some, c]
        inside = (r.has[:, c] if some is None else r.has[some, c]) > 0
        own = None if r.people is None else _codes((r.people if some is None else r.people[some])[inside])
        if inside.sum() < FEWEST:
            return
        for k in np.unique(wanted[c][counts[c] >= FEWEST]):
            part = np.full(len(z), -1)
            part[inside] = _parts(z[inside], int(k), own)
            groups = part.max() + 1
            if groups < 3:
                continue
            share, along = r.explained(c, part, sample, steps=True)
            f = np.maximum(share - along, 0) / (groups - 2)
            f /= np.maximum((1 - share) / np.maximum(less[c] - groups, 1), 1e-300)
            limit = np.maximum(np.minimum(less[c], r.most) - groups, 1)
            here = wanted[c] == k
            bent_p[c, here] = _f_beyond(f, groups - 2, limit)[here]
            bent[c, here] = _less_chance(share, less[c], groups - 1)[here]

    _each(bend, range(p))
    a, b = np.triu_indices(p, 1)
    ok = counts[a, b] >= FEWEST
    a, b = a[ok], b[ok]
    curve, best = np.maximum(bent[a, b], bent[b, a]), np.minimum(bent_p[a, b], bent_p[b, a])
    curved = (3 * best < 0.001) & (curve > np.abs(line[a, b]) + 0.05)
    names = np.array(r.numbers)
    return [
        (
            names[a],
            names[b],
            np.where(curved, curve, line[a, b]),
            np.minimum(1, 3 * np.minimum(straight[a, b], best)),
            counts[a, b],
            np.where(curved, "curve", "line"),
        )
    ], int((~ok).sum())


def _labels_and_numbers(r: _Ready) -> tuple[list, int]:
    p, names, out, few = len(r.numbers), np.array(r.numbers), [], 0
    for q, i in enumerate(r.labels if p else []):
        counts, codes = r.counts[p + q, :p], r.codes[i]
        inside = codes >= 0
        versions = _versions(np.bincount(codes[inside]))
        least = np.array([v[1].min() for v in versions]) / inside.sum()
        fits = least[:, None] * counts >= EXPECTED
        use = np.where(fits.any(0) & (counts >= FEWEST), fits.argmax(0), -1)
        few += int((use < 0).sum())
        for v in np.unique(use[use >= 0]):
            share, _ = r.explained(p + q, np.where(inside, versions[v][0][codes], -1))
            here = np.flatnonzero(use == v)
            share, k, rows = share[here], len(versions[v][1]), counts[here]
            f = share / (k - 1) / np.maximum((1 - share) / (rows - k), 1e-300)
            chance = _f_beyond(f, k - 1, np.maximum(np.minimum(rows, r.most) - k, 1))
            strength = _less_chance(share, rows, k - 1)
            out.append(
                (np.full(len(here), i), names[here], strength, chance, rows, np.full(len(here), "groups"))
            )
    return out, few


def _among_labels(r: _Ready) -> tuple[list, int]:
    out, few, p = [], 0, len(r.numbers)
    if r.in_order:
        return out, len(r.labels) * (len(r.labels) - 1) // 2
    versions = {i: _versions(np.bincount(r.codes[i][r.codes[i] >= 0])) for i in r.labels}
    for q, i in enumerate(r.labels):
        wide = r.codes[i].max() + 2
        for w, j in enumerate(r.labels[:q]):
            counts = r.counts[p + q, p + w]
            fits = _fit(versions[i], versions[j], counts) if counts >= FEWEST else None
            if fits is None:
                few += 1
                continue
            width = r.codes[j].max() + 2  # one more on each side for blanks
            cells = np.bincount((r.codes[i] + 1) * width + r.codes[j] + 1, minlength=wide * width)
            cells = cells.reshape(wide, width)[1:, 1:].astype(float)
            if any(fits):
                cells = _sum_cells(cells, versions[i][fits[0]][0], versions[j][fits[1]][0])
            cells = cells[cells.sum(1) > 0][:, cells.sum(0) > 0]
            if min(cells.shape) < 2:
                few += 1
                continue
            chance = _cell_p(cells, counts, None if r.people is None else r.most)
            strength = (
                _cell_strength(cells, counts) if chance <= FALSE else 0.0
            )  # such a pair is never listed
            out.append(([i], [j], [strength], [chance], [counts], ["labels"]))
    return out, few


# ---- columns against a target


def with_outcomes(table: Table, outcome: np.ndarray) -> list[Link]:
    """The link of every column with labels to predict, such as yes and no. Every outcome weighs the same in the
    strength, or a rare yes would look weak; the p-value uses plain counts. `outcome` holds codes, -1 for blanks."""
    return _each(lambda i: _per_column(table, i, outcome, outcome >= 0, _outcome), range(len(table.columns)))


def with_target(table: Table, target: pl.Series) -> list[Link]:
    """Every column of the table against a target: classes, a few whole numbers as classes, or a number."""
    values, number = values_of(target)
    if number and (target.dtype.is_float() or target.n_unique() > OUTCOMES):
        whole = Table([*table.columns, values], [*table.numbers, True], table.people, table.in_order)
        return _each(lambda i: measure(whole, i, len(table.columns)), range(len(table.columns)))
    if number:
        values = words(target).rank("dense").cast(pl.Int64).fill_null(0).to_numpy() - 1
    if values.max(initial=-1) >= LABELS:
        return [NOTHING] * len(table.columns)
    return with_outcomes(table, values)


def with_event(table: Table, time: np.ndarray, happened: np.ndarray) -> list[Link]:
    """The link of every column with a time until something happens. `happened` is 1 where it did and 0 where watching
    ended before. The time alone would make the date of entry look linked."""
    known = np.isfinite(time) & np.isfinite(happened)
    both = np.column_stack([time, happened])
    return _each(lambda i: _per_column(table, i, both, known, _event), range(len(table.columns)))


def _per_column(table: Table, i: int, target: np.ndarray, known: np.ndarray, how) -> Link:
    column, number = table.columns[i], table.numbers[i]
    keep = known & (~np.isnan(column) if number else column >= 0)
    if keep.sum() < FEWEST or np.ptp(column[keep]) == 0:
        return NOTHING
    people = None if table.people is None else _codes(table.people[keep])
    return how(column[keep], number, target[keep], people, table.in_order)


def _outcome(column, number: bool, outcome, people, in_order: bool) -> Link:
    rows = _held(outcome, None)
    held = rows if people is None else _held(outcome, people)
    good = (rows >= SMALL) & (held >= SMALL)
    if good.sum() < 2 or (in_order and not number):
        return NOTHING
    if not good.all():
        keep = good[outcome]
        column, outcome = column[keep], outcome[keep]
        people = None if people is None else _codes(people[keep])
    outcome = _codes(outcome)
    n, y = len(outcome), _dummies(outcome)
    size, k = y.sum(0), y.shape[1]
    even = k * k / (1 / size).sum()  # rows that count when every outcome weighs the same
    if number:
        z = ranks(column)
        if np.ptp(z) == 0:
            return NOTHING
        ratio = _counting([z[:, None], _centred(outcome)], n, people, in_order) / n
        weight = (1 / k / size)[outcome]
        values, at = np.unique(column, return_inverse=True)
        held = np.bincount(at, weight, len(values))
        ranked = (np.cumsum(held) - held / 2)[at]
        middle = weight @ ranked
        share = float(
            ((y.T @ (weight * ranked) * k - middle) ** 2).mean() / (weight @ (ranked - middle) ** 2)
        )
        plain = float(size @ (y.T @ z / size) ** 2 / n)
        counts, rows_that_count = even * ratio, n * ratio
        free = rows_that_count if people is None else min(rows_that_count, people.max() + 1)
        f = plain / (k - 1) / max((1 - plain) / max(rows_that_count - k, 1), 1e-300)
        p = float(_f_beyond(f, k - 1, max(free - k, 1)))
        strength = float(_less_chance(share, counts, k - 1)) if k > 2 else float(np.sqrt(share))
        if k == 2:  # which of the two outcomes has the higher values
            strength *= float(np.sign(ranked[outcome == 1].mean() - ranked[outcome == 0].mean()) or 1)
        return Link(strength, p, counts, "line", n) if counts >= FEWEST else NOTHING
    codes = _joined(column, people)
    if codes.max() == 0:
        return NOTHING
    ratio = _counting([_centred(codes), _centred(outcome)], n, people, False) / n
    counts, rows_that_count = even * ratio, n * ratio
    if counts < FEWEST:
        return NOTHING
    cells, whole = _cells(codes, outcome), 1.0
    version = _fit(_versions(cells.sum(1)), [(np.arange(k), size)], rows_that_count)
    if version:
        belongs = _versions(cells.sum(1))[version[0]][0]
        joined = _sum_cells(cells, belongs, np.arange(k))
        whole = _cell_p(joined, rows_that_count, None if people is None else people.max() + 1)
    # A rare label can hold most of a rare outcome. Each label against the rest finds it.
    less = np.floor(cells * ratio)
    all_of, side = less.sum(), less.sum(0)
    each = [
        _by_chance(less[a, b], less[a].sum(), side[b], all_of)
        for a in range(len(less))
        for b in range(k if k > 2 else 1)
    ]
    p = min(1.0, 2 * min(whole, min(each) * len(each)))
    return Link(_cell_strength(cells / size / k, counts), p, counts, "labels", n)


def surprise(time: np.ndarray, happened: np.ndarray) -> np.ndarray:
    """Events less the events expected for the time a row was watched, if all rows were alike."""
    order = np.argsort(time)
    moments, first = np.unique(time[order], return_index=True)
    at_risk = len(time) - first
    expected = np.cumsum(np.add.reduceat(happened[order], first) / at_risk)
    return happened - expected[np.searchsorted(moments, time)]


def _event(column, number: bool, target, people, in_order: bool) -> Link:
    time, happened = target.T
    events = float(happened.sum())
    with_it = events if people is None else len(np.unique(people[happened == 1]))
    if with_it < SMALL:
        return NOTHING
    n, signal = len(time), surprise(time, happened)

    def ratio(z: np.ndarray) -> float:
        return _counting([z, signal[:, None]], n, people, in_order) / n

    most = events if people is None else min(events, people.max() + 1)
    if number:
        z = ranks(column)
        share = ratio(z[:, None])
        u = float(z @ signal / events)
        p = float(2 * _t_beyond(abs(u) * np.sqrt(events * share), most - 1))
        strength, form = u / np.sqrt(u * u + 4), "line"
    else:
        if in_order:
            return NOTHING
        codes = _joined(column, people)
        if codes.max() == 0:
            return NOTHING
        share = ratio(_centred(codes))
        gone, expected = np.bincount(codes, happened), np.bincount(codes, happened - signal)
        fits = next((b for b, e in _versions(expected) if e.min() * share >= EXPECTED), None)
        if fits is None:
            return NOTHING
        gone, expected = np.bincount(fits, gone), np.bincount(fits, expected)
        x, k = float(((gone - expected) ** 2 / expected).sum()), len(gone)
        if people is None:
            p = float(_chi2_beyond(x * share, k - 1))
        else:
            p = float(_f_beyond(x * share / (k - 1), k - 1, max(most - k, 1)))
        u2 = max(0.0, x / events - (k - 1) / events / share)
        strength, form = float(np.sqrt(u2 / (u2 + 4))), "groups"
    counts = min(4 * events, n) * share
    return Link(strength, p, counts, form, n) if counts >= FEWEST else NOTHING


# ---- which links stand out


def listed(strength: np.ndarray, p: np.ndarray, counts: np.ndarray, compared: int | None = None) -> Listed:
    """The links to show, by the size of their strength. The false discovery rate decides which pass, and their
    ranges allow for the picking (Benjamini and Yekutieli 2005, false coverage rate)."""
    size = np.minimum(np.abs(strength), 0.9999)
    pairs = compared or len(p)
    passed = np.zeros(len(p), dtype=bool)
    if len(p):
        order = np.argsort(p)
        under = np.flatnonzero(p[order] <= FALSE * np.arange(1, len(p) + 1) / pairs)
        if len(under):
            passed[order[: under[-1] + 1]] = True
    f = int(passed.sum())

    def reach(found: int, rows: np.ndarray | float) -> np.ndarray | float:
        z = scipy.stats.norm.isf(FALSE * max(found, 1) / (2 * max(pairs, 1)))
        return WIDER * z / np.sqrt(np.maximum(rows - 3, 1))

    low = np.maximum(np.tanh(np.arctanh(size) - reach(f, counts)), 0)
    high = np.tanh(np.arctanh(size) + reach(f, counts))
    usual = float(np.median(counts)) if len(counts) else 0.0
    smallest = float(np.tanh(np.arctanh(LIMIT) + reach(1, usual))) if len(counts) else None
    return Listed(passed & (low > LIMIT), low, high, f, smallest)


def word(kept: bool, low: float) -> str:
    return "may be chance" if not kept else "clear" if low >= CLEAR else "weak"
