"""Two answers with two values each, compared inside layers such as sites (Mantel and Haenszel), so that a difference
between the layers isn't taken for one between the answers."""

from __future__ import annotations

import math

import numpy as np
import scipy

from . import codes, counted, shares, stats
from .portable import PipelineError
from .project import Store

MOST = 100  # layers


def odds_within(counts: np.ndarray, alpha: float) -> dict:
    """The common odds ratio of layers, each a table of two by two. Its range is that of Robins, Breslow and Greenland, the
    test that of Cochran, Mantel and Haenszel without a correction, and `differ_p` the test of Breslow and Day with
    Tarone's correction: whether one odds ratio fits all layers."""
    a, b, c, d = (counts[:, i, j].astype(float) for i in (0, 1) for j in (0, 1))
    n = a + b + c + d
    use = (n > 1) & (a + b > 0) & (c + d > 0) & (a + c > 0) & (b + d > 0)
    a, b, c, d, n = (v[use] for v in (a, b, c, d, n))
    if not len(n):
        return {"odds_ratio": None, "p": None, "used": use}
    r, s = a * d / n, b * c / n
    top, bottom = r.sum(), s.sum()
    expected = (a + b) * (a + c) / n
    variance = (a + b) * (c + d) * (a + c) * (b + d) / (n**2 * (n - 1))
    chi2 = float((a.sum() - expected.sum()) ** 2 / variance.sum())
    p = float(scipy.stats.chi2.sf(chi2, 1))
    out = {"statistic": chi2, "p": p, "used": use, "differ_p": None}
    if not top or not bottom:
        return out | {"odds_ratio": 0.0 if not top else math.inf, "interval": None}
    ratio = float(top / bottom)
    with_, against = (a + d) / n, (b + c) / n
    spread = (
        (with_ * r).sum() / (2 * top**2)
        + (with_ * s + against * r).sum() / (2 * top * bottom)
        + (against * s).sum() / (2 * bottom**2)
    )
    half = scipy.stats.norm.isf(alpha / 2) * math.sqrt(spread)
    middle = math.log(ratio)
    span = [math.exp(middle - half), math.exp(middle + half)]
    out |= {"odds_ratio": ratio, "interval": shares.agree(span, 1.0, p, alpha)}
    if len(n) > 1:
        out["differ_p"] = _differ(a, a + b, a + c, n, ratio)
    return out


def _differ(a, row, column, n, ratio: float) -> float:
    """Breslow and Day: how far each layer is from what the common odds ratio expects of it."""
    if abs(ratio - 1) < 1e-9:
        fitted = row * column / n
    else:
        # The count at which the odds ratio of the layer is the common one: the root of a square equation.
        k = 1 - ratio
        half = (n - row - column + ratio * (row + column)) / 2
        inner = np.sqrt(np.maximum(half**2 + k * ratio * row * column, 0))
        fitted = ratio * row * column / (half + inner)
    spread = 1 / (1 / fitted + 1 / (row - fitted) + 1 / (column - fitted) + 1 / (n - row - column + fitted))
    away = a - fitted
    score = float((away**2 / spread).sum() - away.sum() ** 2 / spread.sum())
    return float(scipy.stats.chi2.sf(max(score, 0.0), len(n) - 1))


def relate_within(store: Store, table: str, first: str, second: str, within: str, where: str | None) -> dict:
    """The answer about two columns with two values each, compared inside each layer of `within`."""
    if within in (first, second):
        raise PipelineError("Choose a third column for the layers, such as the site.")
    df, n, checks, scope = stats._rows(
        store, table, [first, second, within], where, groups=[within], counts=[first, second, within]
    )
    if not stats._enough_together(store, table, [first, second, within], where):
        raise PipelineError(
            f"A layer holds fewer than {counted.least(store)} people with one of the answers, so the answer is not sent. "
            "A person can see it on Explore.",
            "not_sent",
        )
    checks += stats._repeated_check(store, table, [first, second, within], where)
    text = [stats.words(df[c]).alias(name) for c, name in ((first, "r"), (second, "c"), (within, "w"))]
    rows, columns, names = (sorted(t.unique().to_list()) for t in text)
    if len(rows) != 2 or len(columns) != 2:
        which, many = (first, rows) if len(rows) != 2 else (second, columns)
        raise PipelineError(
            f"Inside layers both columns need two values each, and {which} has {len(many)}. Choose rows, or group its labels first."
        )
    if len(names) < 2:
        raise PipelineError(f"{within} has only one value here, so there are no layers.")
    if len(names) > MOST:
        raise PipelineError(f"{within} has {len(names)} values, and this is for up to {MOST} layers.")
    if df[within].dtype.is_numeric():
        names.sort(key=float)
    spots = [
        t.replace_strict({v: i for i, v in enumerate(of)}).to_numpy()
        for t, of in zip(text, (rows, columns, names), strict=True)
    ]
    counts = np.zeros((len(names), 2, 2), dtype=int)
    np.add.at(counts, (spots[2], spots[0], spots[1]), 1)
    counts = counts[:, :, ::-1]  # the odds are those of the second label, as in the answer without layers
    found = odds_within(counts, 1 - stats.LEVEL)
    if found["p"] is None:
        raise PipelineError(
            f"In every layer of {within} all rows have the same {first} or the same {second}, so nothing can be compared."
        )
    known = codes.codes_of(store, table)
    said = [codes.say(known, c, v) for c, v in ((first, rows), (second, columns), (within, names))]
    ratio, span, p, differ = found["odds_ratio"], found.get("interval"), found["p"], found["differ_p"]
    used = found["used"]
    whole = stats._odds(counts.sum(axis=0), False, None)["value"]
    layers = []
    for i, one in enumerate(counts):
        odds = stats._odds(one, False, None) if used[i] else {"value": None, "interval": None}
        layers.append(
            {
                "layer": said[2][i],
                "n": int(one.sum()),
                "shares": [float(row[0] / row.sum()) if row.sum() else None for row in one],
                "odds_ratio": odds["value"],
                "interval": odds["interval"],
            }
        )
    if out := int((~used).sum()):
        text_ = (
            f"{out} of {len(names)} layers have only one value of {first} or of {second}, so they say nothing about the link and "
            "count for nothing."
        )
        checks.append(stats._check("layers without a comparison", False, text_))
    if differ is not None:
        text_ = (
            f"The layers differ in their odds ratios ({stats._p_text(differ)}, Breslow-Day), so one number for all hides that. "
            "Read the layers one by one."
            if differ < 1 - stats.LEVEL
            else f"One odds ratio fits all layers well enough ({stats._p_text(differ)}, Breslow-Day)."
        )
        checks.append(stats._check("the same in every layer", differ >= 1 - stats.LEVEL, text_))
    with np.errstate(divide="ignore", invalid="ignore"):
        least = _fewest(counts[used])
    if least < 5:
        text_ = (
            "Added over all layers, fewer than 5 rows are expected in a combination, so the p-value is rough."
        )
        checks.append(stats._check("expected counts", False, text_))
    if span is not None and (abs(math.log(whole) - math.log(ratio)) > 0.2):
        text_ = f"Without the layers the odds ratio would be {whole:.3g}. The layers differ in {first} and in {second}, which mixes the two up."
        checks.append(stats._check("layers matter", True, text_))
    a, b = said[0]
    yes = said[1][1]
    if span is None:
        opening = f"Inside the layers of {within}, no row of '{a if ratio == 0 else b}' has {second} '{yes}' where the other group could be compared, so there is no odds ratio"
        sentence = f"{opening} ({stats._p_text(p)})."
    else:
        clear = p < 1 - stats.LEVEL
        sentence = (
            f"Inside the same {within}, the odds of '{yes}' are {ratio:.3g} times as high for '{a}' as for '{b}' "
            f"(95% range {span[0]:.3g} to {span[1]:.3g}, {stats._p_text(p)})."
            + ("" if clear else " The range includes 1, so this could be chance.")
        )
    if differ is not None and differ < 1 - stats.LEVEL:
        sentence += (
            f" But this differs between the layers ({stats._p_text(differ)}), so look at each of them."
        )
    return {
        "question": f"Do {first} and {second} go together inside the same {within}?",
        "method": "Cochran-Mantel-Haenszel test, without a correction for continuity",
        "estimand": f"Odds of '{yes}' in '{a}' over the odds in '{b}', inside the same {within}",
        "estimate": ratio if span is not None else None,
        "interval": span,
        "null_value": 1.0,
        "statistic": found["statistic"],
        "df": 1,
        "p": p,
        "effect": None,
        "layers": layers,
        "layers_differ_p": differ,
        "without_layers": whole,
        "of": {"rows": [a, b], "label": yes},
        "n": n,
        "checks": checks,
        "scope": scope,
        "sentence": sentence,
        "code": _code(store, table, first, second, within, where, rows, columns, df),
    }


def _fewest(counts: np.ndarray) -> float:
    """The smallest number of rows that chance would put into a combination, added over the layers (Mantel and Fleiss)."""
    n = counts.sum(axis=(1, 2))
    row, column = counts.sum(axis=2), counts.sum(axis=1)
    return float((row[:, :, None] * column[:, None, :] / n[:, None, None]).sum(axis=0).min())


def _code(store, table, first, second, within, where, rows, columns, df) -> str:
    is_first = stats._as_stored([rows[0]], df[first].dtype)[0]
    is_yes = stats._as_stored([columns[1]], df[second].dtype)[0]
    return (
        stats._load(store, table, [first, second, within], where)
        + "\nimport numpy as np\nfrom statsmodels.stats.contingency_tables import StratifiedTable\n\n"
        + f"one = (df[{first!r}].cast(pl.String) == {is_first!r}).to_numpy()\n"
        + f"yes = (df[{second!r}].cast(pl.String) == {is_yes!r}).to_numpy()\n"
        + f"layer = df[{within!r}].cast(pl.String).to_numpy()\n"
        + "tables = [\n"
        + "    np.array([[np.sum((one == a) & (yes == b) & (layer == name)) for b in (True, False)] for a in (True, False)])\n"
        + "    for name in np.unique(layer)\n]\n"
        + "tables = [t for t in tables if t.sum(0).all() and t.sum(1).all()]  # the others say nothing\n"
        + "print(StratifiedTable(tables).summary())\n"
    )


__all__ = ["odds_within", "relate_within"]
