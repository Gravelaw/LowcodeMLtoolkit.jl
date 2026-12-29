"""The numbers behind comparisons with one control group (Dunnett), and averages of groups with the other factors held
equal. `stats.py` and `more_groups.py` put them into words. Everything here takes plain arrays and gives plain numbers."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from itertools import combinations

import numpy as np
import scipy  # its parts load when they are first used


def _all_inside(reach: float, share: np.ndarray, df: float) -> float:
    """The chance that no comparison lies more than `reach` errors from zero when nothing differs.

    All comparisons use the same control, so they go up and down together. `share` is the part of the variance of each
    that comes from the control. Given the control and the spread, the comparisons are separate, so two integrals are
    enough, whatever the number of groups."""
    z, dz = _NODES[0] * 8.5, _NODES[1] * 8.5 * scipy.stats.norm.pdf(_NODES[0] * 8.5)
    u, du = (_NODES[0] + 1) / 2, _NODES[1] / 2
    spread = np.sqrt(scipy.stats.chi2.ppf(u, df) / df) if math.isfinite(df) else np.ones(1)
    weight = du if math.isfinite(df) else np.ones(1)
    pull, rest = np.sqrt(share), np.sqrt(1 - share)
    middle, half = z[:, None, None] * pull, reach * spread[None, :, None]
    cdf = scipy.stats.norm.cdf
    inside = (cdf((middle + half) / rest) - cdf((middle - half) / rest)).prod(axis=2)
    return float(dz @ inside @ weight)


_NODES = np.polynomial.legendre.leggauss(96)


def against(
    groups: list[np.ndarray], control: np.ndarray, alpha: float, *, equal: bool = False
) -> list[dict]:
    """Each group minus the control, with p-values and ranges that allow for all of these comparisons together.

    The groups may differ in spread: every comparison then has its own error and degrees of freedom (Hasler and
    Hothorn, 2008). `equal` takes one common spread instead, as Dunnett did in 1955."""
    noise = np.array([g.var(ddof=1) for g in groups])
    n, own, m = np.array([len(g) for g in groups]), float(control.var(ddof=1)), len(control)
    if equal:
        df = np.full(len(groups), float(n.sum() + m - len(groups) - 1))
        common = (((n - 1) * noise).sum() + (m - 1) * own) / df[0]
        noise, own = np.full(len(groups), common), common
    part, base = noise / n, own / m
    error = np.sqrt(part + base)
    if not equal:
        df = (part + base) ** 2 / (part**2 / (n - 1) + base**2 / (m - 1))
    share, out = base / (part + base), []
    for i, group in enumerate(groups):
        gap = float(group.mean() - control.mean())
        p = 1 - _all_inside(abs(gap) / error[i], share, df[i])
        reach = (
            scipy.optimize.brentq(lambda t, i=i: _all_inside(t, share, df[i]) - (1 - alpha), 0.1, 200)
            * error[i]
        )
        out.append(
            {
                "estimate": gap,
                "interval": [gap - float(reach), gap + float(reach)],
                "statistic": gap / float(error[i]),
                "df": float(df[i]),
                "p": min(1.0, max(p, 0.0)),
            }
        )
    return out


# ---- averages with the others held equal


@dataclass
class Design:
    """The columns of a model: one for each number, one for each label but the one that others are compared with, and
    the products of two factors. `mains` says for each factor its labels without the reference, or None for a number."""

    mains: dict[str, list[str] | None]
    references: dict[str, str]
    x: np.ndarray  # one, the factors, then the products
    products: list[tuple[str, str]] = field(default_factory=list)

    def __post_init__(self) -> None:
        starts = np.cumsum([1, *(self._width(f) for f in self.mains)])
        self.places = {
            f: slice(int(a), int(a) + self._width(f)) for f, a in zip(self.mains, starts, strict=False)
        }
        for a, b in self.products:
            both = self.x[:, self.places[a], None] * self.x[:, None, self.places[b]]
            self.x = np.column_stack([self.x, both.reshape(len(self.x), -1)])
        self.kept = _separate(self.x)  # columns that do not repeat the ones before them
        self.blind = _null_space(self.x)

    def _width(self, f: str) -> int:
        labels = self.mains[f]
        return 1 if labels is None else len(labels)

    def levels(self, f: str) -> list[str]:
        """All labels of a factor, the one that the others are compared with first."""
        return [self.references[f], *(self.mains[f] or [])]

    def row(self, fixed: dict[str, str], weights: str) -> np.ndarray:
        """The model's columns for some labels, averaged over the labels of all other factors: each label counts the
        same (`equal`), or as often as it is in the rows (`data`). Numbers stand at their average."""
        part = {}
        for f, labels in self.mains.items():
            if f in fixed:
                part[f] = np.array([float(v == fixed[f]) for v in labels or []])
            elif labels is None or weights == "data":
                part[f] = self.x[:, self.places[f]].mean(axis=0)
            else:
                part[f] = np.full(len(labels), 1 / (len(labels) + 1))
        out, at = [np.ones(1), *part.values()], 1 + sum(len(v) for v in part.values())
        for a, b in self.products:
            width = self._width(a) * self._width(b)
            loose = not {a, b} & set(fixed) and self.mains[a] is not None and self.mains[b] is not None
            # As often as both are together in the rows, which is not the product of how often each is there.
            together = loose and weights == "data"
            out.append(
                self.x[:, at : at + width].mean(axis=0) if together else np.outer(part[a], part[b]).ravel()
            )
            at += width
        return np.concatenate(out)

    def known(self, row: np.ndarray) -> bool:
        """Whether the rows say anything about this combination of columns."""
        return not self.blind.size or float(np.abs(row @ self.blind).max()) < 1e-8 * max(
            1.0, np.abs(row).max()
        )


def _separate(x: np.ndarray) -> np.ndarray:
    """The columns that add something to the ones before them."""
    size = np.where((norm := np.linalg.norm(x, axis=0)) > 0, norm, 1.0)
    kept: list[int] = []
    basis = np.zeros((len(x), 0))
    for j in range(x.shape[1]):
        rest = x[:, j] / size[j]
        for _ in range(2):  # twice, against rounding
            rest = rest - basis @ (basis.T @ rest)
        if (length := np.linalg.norm(rest)) > 1e-7:
            kept.append(j)
            basis = np.column_stack([basis, rest / length])
    return np.array(kept)


def _null_space(x: np.ndarray) -> np.ndarray:
    size = np.where((norm := np.linalg.norm(x, axis=0)) > 0, norm, 1.0)
    # The triangle of a QR has the same null space as all rows, and never takes a matrix of rows by rows.
    return scipy.linalg.null_space(np.linalg.qr(x / size, mode="r"), rcond=1e-9) / size[:, None]


def averages(
    design: Design,
    factor: str,
    params: np.ndarray,
    covariance: np.ndarray,
    df: float,
    alpha: float,
    *,
    weights: str = "equal",
    within: dict[str, str] | None = None,
) -> tuple[list[dict], list[dict]]:
    """The average of each label of a factor with the others held equal, and all pairs of them (Tukey and Kramer).

    `params` and `covariance` belong to `design.kept`. An average that needs a combination without rows is None."""
    labels = design.levels(factor)
    rows = [design.row({**(within or {}), factor: label}, weights) for label in labels]
    there = [design.known(r) for r in rows]
    used = [r[design.kept] for r in rows]
    reach = float(scipy.stats.t.isf(alpha / 2, df))
    out, pairs = [], []
    for label, r, known in zip(labels, used, there, strict=True):
        middle, error = float(r @ params), math.sqrt(max(float(r @ covariance @ r), 0.0))
        span = [middle - reach * error, middle + reach * error]
        out.append(
            {"group": label, "estimate": middle if known else None, "interval": span if known else None}
        )
    count, spread = sum(there), scipy.stats.studentized_range
    limit = float(spread.ppf(1 - alpha, count, df)) / math.sqrt(2) if count > 1 else math.nan
    for i, j in combinations(range(len(labels)), 2):
        if not (there[i] and there[j]):
            continue
        r = used[i] - used[j]
        gap, error = float(r @ params), math.sqrt(max(float(r @ covariance @ r), 0.0))
        if error <= 1e-10 * max(1.0, float(np.abs(params).max())):
            continue  # rows that are all alike show no spread, so there is no error to compare the difference with
        p = float(spread.sf(abs(gap) / error * math.sqrt(2), count, df))
        pairs.append(
            {
                "first": labels[i],
                "second": labels[j],
                "difference": gap,
                "interval": [gap - limit * error, gap + limit * error],
                "p": min(1.0, max(0.0, p)),
            }
        )
    return out, pairs
