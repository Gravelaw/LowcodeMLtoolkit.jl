"""Answers of a sample speak for everybody it was drawn from: averages, shares and regressions with weights, and with the
layers and first units in which the sample was drawn. The errors are linearised (Taylor), from the spread between the first
units inside each layer."""

from __future__ import annotations

import math
from collections.abc import Sequence
from itertools import combinations

import numpy as np
import polars as pl
import scipy

from . import codes, counted, kinds, shares, standalone, stats
from . import portable as core
from .portable import PipelineError
from .project import Store
from .share_tests import _enough_of_each, _label, _points
from .testlog import logged, record

ALPHA = round(1 - stats.LEVEL, 6)
MOST_GROUPS = 20


@logged
def survey_estimates(
    store: Store,
    table: str,
    outcome: str,
    *,
    weight: str | None = None,
    layers: str | None = None,
    units: str | None = None,
    label: str | None = None,
    by: str | None = None,
    factors: Sequence[str] | None = None,
    references: dict[str, str] | None = None,
    join_single: bool = False,
    where: str | None = None,
    family: str = "",
) -> dict:
    """What a sample says about everybody it stands for: the average of a number or the share of an answer (`label`),
    for each group of `by`, or a regression on `factors`.

    `weight` says how many each row stands for. Left out, it is the column with the role weight. `layers` (strata) and
    `units` (first units drawn, such as villages or schools) are the columns by which the sample was drawn. A layer with a
    single unit shows no spread, so it is refused, unless `join_single` puts such layers together."""
    roles = store.table_entry(table)["roles"]
    weight = weight or next((c for c, r in roles.items() if r == "weight"), None)
    factors = list(factors or [])
    if not (weight or layers or units):
        raise PipelineError(
            "Name the column with the weights, or the layers or units by which the sample was drawn. Without them, use the "
            "other tests."
        )
    if by and factors:
        raise PipelineError("Choose groups to compare, or factors for a regression, not both.")
    asked = [outcome, *([by] if by else []), *factors]
    drawn = [c for c in (weight, layers, units) if c]
    if (
        len(set(asked)) < len(asked)
        or set(asked) & {c for c in (weight, units) if c}
        or len(set(drawn)) < len(drawn)
    ):
        raise PipelineError(
            "Choose a different column for the outcome, the groups or factors, the weights and the units."
        )
    known = codes.codes_of(store, table)
    from .ab_tests import _is_share, _shown

    schema = stats.filtered(store, table, where)[0].collect_schema()
    if label is not None and outcome in schema:
        label = _shown(known, outcome, [label], schema)[0]
    share = outcome in schema and _is_share(store, table, outcome, schema, where, label)
    names = list(dict.fromkeys([*asked, *drawn]))
    df, n, checks, scope = stats._rows(
        store,
        table,
        [c for c in names if c != units],
        where,
        independent=not units,
        groups=[c for c in (by,) if c],
        counts=[outcome] if share else [],
        factors=factors or [],
    )
    coded = [f for f in factors or [] if df.schema[f] == pl.String != schema[f]]
    design, more = _design(store, table, names, weight, layers, units, join_single, [by, *(factors or [])])
    checks += more
    inside = _inside(
        store, table, names, where, df.select(c for c in asked if not df.schema[c].is_numeric() or c == by)
    )
    rows = design.rows
    mask = rows["__place"].is_in(inside).to_numpy()
    if mask.sum() < 3:
        raise PipelineError(
            "Fewer than 3 complete rows have a weight above 0, too few to say anything.", "empty"
        )
    used = rows.filter(pl.Series(mask)).with_columns(pl.col(coded).cast(pl.String))
    if share:
        answers = stats.words(used[outcome])
        wanted, others = _label(store, table, outcome, answers, label, where)
        _enough_of_each(store, table, names, where, outcome, wanted, by)
        word = codes.say(known, outcome, [wanted])[0]
        if others > 1:
            checks.append(stats._check("answers", True, f"All other answers count together as not '{word}'."))
        y = (answers == wanted).to_numpy().astype(float)
    else:
        word, wanted, y = None, None, stats._numeric(used, outcome)
    if np.ptp(y) == 0:
        raise PipelineError(f"Every {outcome} is the same here, so there is nothing to estimate.")
    n = n | {"used": int(mask.sum()), "excluded": n["supplied"] - int(mask.sum())}
    if counted.least(store) is not None:
        lf = stats.filtered(store, table)[0].with_row_index(stats._PLACE)
        whole = core.filter_rows(lf, where) if where else lf
        blank = whole.drop_nulls(names).select(stats._PLACE).collect().to_series()
        unweighted = blank.filter(~blank.is_in(design.rows["__place"].implode()))
        n["__few"] = stats.few_gone(store, table, whole, used["__place"], names, [unweighted]) or n.get(
            "__few"
        )
    if factors:
        result, more = _regression(
            store,
            table,
            names,
            where,
            used,
            y,
            design,
            mask,
            factors,
            references,
            known,
            outcome,
            word,
            wanted,
        )
    else:
        result, more = _averages(used, y, design, mask, by, known, outcome, word)
    variables = {
        "outcome": outcome,
        "label": word,
        "weight": weight,
        "layers": layers,
        "units": units,
        "by": by,
        "factors": factors or None,
        "join_single": join_single or None,
        "where": where,
    }
    result |= {
        "weight": weight,
        "n": n,
        "scope": scope,
        "checks": checks + more,
        "label": word,
        "code": _code(store, table, variables, references),
    }
    return record(store, table, result, variables, family)


# ---- the sample


class Design:
    """The rows with a weight, and the layer and first unit of each."""

    def __init__(self, rows: pl.DataFrame, weight: np.ndarray, layer: np.ndarray, unit: np.ndarray):
        self.rows, self.weight, self.layer, self.unit = rows, weight, layer, unit

    def free(self, mask: np.ndarray) -> int:
        """Degrees of freedom: units less layers, of those that have rows in the answer."""
        return len(np.unique(self.unit[mask])) - len(np.unique(self.layer[mask]))

    def covariance(self, mask: np.ndarray, adds: np.ndarray) -> np.ndarray:
        """The covariance of totals. `adds` holds what each row of the answer adds to them. All other rows of the sample
        add nothing, but their units still count: which units have such rows is chance, too."""
        return totals_covariance(adds, self.unit[mask], self.layer, self.unit)


def totals_covariance(adds: np.ndarray, at: np.ndarray, layer: np.ndarray, unit: np.ndarray) -> np.ndarray:
    units = int(unit.max()) + 1
    sums = np.zeros((units, adds.shape[1]))
    np.add.at(sums, at, adds)
    of = np.zeros(units, dtype=int)
    of[unit] = layer
    size = np.bincount(of).astype(float)
    middle = np.zeros((len(size), adds.shape[1]))
    np.add.at(middle, of, sums)
    away = (sums - (middle / size[:, None])[of]) * np.sqrt(size / (size - 1))[of][:, None]
    return away.T @ away


def _inside(store: Store, table: str, names: list[str], where, labels: pl.DataFrame) -> pl.Series:
    """The places of the complete rows that the question is about. `labels` holds those that whoever asks may hear of."""
    lf = stats.filtered(store, table)[0].with_row_index("__place")
    if where:
        lf = core.filter_rows(lf, where)
    lf = lf.drop_nulls(names)
    for c in labels.columns:
        lf = lf.with_columns(pl.col(c).cast(labels.schema[c])).filter(
            pl.col(c).is_in(labels[c].unique().implode())
        )
    return lf.select("__place").collect().to_series()


def _design(
    store: Store, table: str, names: list[str], weight, layers, units, join_single: bool, compared: list
) -> tuple[Design, list[dict]]:
    lf = stats.filtered(store, table)[0].with_row_index("__place")
    schema = lf.collect_schema()
    drawn = [c for c in (weight, layers, units) if c]
    if unknown := [c for c in drawn if c not in schema]:
        raise PipelineError(f"No column named {', '.join(unknown)}.", "column_missing")
    if weight and not schema[weight].is_numeric():
        raise PipelineError(f"'{weight}' is not a number, so it holds no weights.")
    whole = lf.select("__place", *names).collect()
    rows = whole.drop_nulls(drawn)
    checks = []
    if weight:
        values = stats._numeric(rows, weight)
        if (values < 0).any():
            raise PipelineError(f"{weight} has values below 0, and a weight says how many a row stands for.")
        rows = rows.filter(pl.Series(np.isfinite(values) & (values > 0)))
    if rows.is_empty():
        raise PipelineError("No row has a weight above 0.", "empty")
    w = stats._numeric(rows, weight) if weight else np.ones(rows.height)
    least = counted.least(store)
    if weight:
        size = float(w.sum())
        if np.ptp(w) == 0:
            text = f"Every weight in {weight} is the same, so averages and shares are those of the rows."
        else:
            text = f"The weights add up to {size:,.0f}. Is that about the number of people or things you want to speak of?"
        checks.append(stats._check("weights", True, text))
        if w.max() > 20 * np.median(w):
            text = "A few rows have more than 20 times the usual weight, so they decide much of the answer."
            checks.append(stats._check("a few heavy rows", False, text))
    layer = np.zeros(len(w), dtype=int)
    called = ["all"]
    if layers:
        text = rows[layers].cast(pl.String)
        called = sorted(text.unique().to_list())
        layer = text.replace_strict({v: i for i, v in enumerate(called)}, return_dtype=pl.Int64).to_numpy()
    if units:
        both = pl.DataFrame({"l": layer, "u": rows[units].cast(pl.String)})
        unit = both.select(pl.struct("l", "u").rank("dense") - 1).to_series().cast(pl.Int64).to_numpy()
        if both["u"].n_unique() < len(np.unique(unit)):
            text = f"Some values of {units} occur in several layers. They count as different units in each."
            again = both.group_by("u").agg(pl.col("l").n_unique() > 1)["l"].mean()
            asked_again = layers in compared and again >= 0.5
            if asked_again:
                text = (
                    f"Most values of {units} occur in several values of {layers}, which are compared here. Were the same {units} "
                    f"asked again in each? Then {layers} is no layer. Leave it out of the layers, or the range is far too wide."
                )
            checks.append(stats._check("units in several layers", not asked_again, text))
    else:
        unit = np.arange(len(w))
    if len(np.unique(unit)) < 2:
        raise PipelineError(
            f"There is only one first unit in {units}, so nothing shows how much units differ."
        )
    of = np.zeros(int(unit.max()) + 1, dtype=int)
    of[unit] = layer
    size = np.bincount(of, minlength=len(called))
    lone = np.flatnonzero(size == 1)
    if len(lone):
        said = (
            ""
            if least
            else ": " + ", ".join(called[i] for i in lone[:5]) + (" and more" if len(lone) > 5 else "")
        )
        what = units or "row"
        if not join_single:
            raise PipelineError(
                f"{'Some layers' if least else f'{len(lone)} layer(s)'} of {layers} have a single {what}{said}. One unit shows no spread, so the range "
                "can't be worked out. Join such layers, if they were drawn in a similar way.",
                "single_unit",
            )
        rest = np.setdiff1d(np.arange(len(size)), lone)
        to = lone[0] if len(lone) > 1 or not len(rest) else rest[np.argmin(size[rest])]
        layer = np.where(np.isin(layer, lone), to, layer)
        layer = np.unique(layer, return_inverse=True)[1]
        text = (
            f"Layers with a single {what} were joined to others{said}."
            if least
            else f"{len(lone)} layers with a single {what} were joined into one{said}."
            if len(lone) > 1
            else f"The layer with a single {what} was joined to the one with the fewest units{said}."
        )
        checks.append(stats._check("joined layers", False, text + " The ranges are rough because of that."))
    text = "The range takes units as drawn with replacement. If a large part of all units was drawn, it is a little too wide."
    checks.append(stats._check("how the sample was drawn", True, text))
    return Design(rows, w, layer, unit), checks


# ---- averages and shares


def _averages(used, y, design: Design, mask, by, known, outcome: str, word: str | None):
    w = design.weight[mask]
    if by:
        text = stats.words(used[by])
        names = sorted(text.unique().to_list(), key=float if used[by].dtype.is_numeric() else str)
        if len(names) < 2:
            raise PipelineError(f"{by} has only one value here, so there is nothing to compare.")
        if len(names) > MOST_GROUPS:
            raise PipelineError(
                f"{by} has {len(names)} values, and this compares up to {MOST_GROUPS} groups."
            )
        at = text.replace_strict({v: i for i, v in enumerate(names)}, return_dtype=pl.Int64).to_numpy()
        said = codes.say(known, by, names)
    else:
        at, said = np.zeros(len(y), dtype=int), ["All rows"]
    member = (at[:, None] == np.arange(len(said))).astype(float)
    size = w @ member
    middle = (w * y) @ member / size
    adds = w[:, None] * member * (y[:, None] - middle) / size
    spread = design.covariance(mask, adds)
    free = design.free(mask)
    if free < 1:
        raise PipelineError(
            "Too few first units have rows here, so nothing shows how much units differ.", "too_few"
        )
    groups = []
    for i, name in enumerate(said):
        own = member[:, i] > 0
        inside = np.zeros(len(mask), dtype=bool)
        inside[np.flatnonzero(mask)[own]] = True
        own_free = max(design.free(inside), 1)
        value, error = float(middle[i]), math.sqrt(spread[i, i])
        rows = int(own.sum())
        alone = float((w[own] * (y[own] - value) ** 2).sum() / size[i]) / max(rows - 1, 1)
        half = scipy.stats.t.isf(ALPHA / 2, own_free) * error
        if word is None:
            span = [value - half, value + half]
        elif 0 < value < 1:
            reach = min(half / (value * (1 - value)), 50)
            span = [float(scipy.special.expit(scipy.special.logit(value) + d * reach)) for d in (-1, 1)]
        else:  # nobody or everybody: as an exact range for as many rows as the weights are worth
            worth = min(size[i] ** 2 / float((w[own] ** 2).sum()), len(np.unique(design.unit[inside])))
            edge = (ALPHA / 2) ** (1 / max(worth, 1))
            span = [0.0, 1 - edge] if value == 0 else [edge, 1.0]
        groups.append(
            {
                "group": name,
                "n": rows,
                "estimate": value,
                "low": span[0],
                "high": span[1],
                "plain": float(y[own].mean()),
                "design_effect": error**2 / alone if alone > 0 else None,
            }
        )
    what = f"share of '{word}'" if word else f"average {outcome}"
    checks = []
    if free < 10:
        text = f"The ranges rest on {free} degrees of freedom (first units less layers), so they are wide and rough."
        checks.append(stats._check("first units", False, text))
    if min(g["n"] for g in groups) < 10:
        checks.append(
            stats._check("rows per group", False, "A group has fewer than 10 rows, so its figure is rough.")
        )
    say = (lambda v: f"{v:.1%}") if word else stats.show
    out = {
        "groups": groups,
        "statistic": None,
        "df": free,
        "effect": None,
        "null_value": 0.0,
        "method": f"{'Shares' if word else 'Averages'} of a survey, with weights and linearised errors",
    }
    if len(groups) == 1:
        one = groups[0]
        gap = (
            f" Without weights it would be {say(one['plain'])}."
            if abs(one["plain"] - one["estimate"]) > 1e-12
            else ""
        )
        return out | {
            "question": f"What is the {what} among all that the sample stands for?",
            "estimand": f"The {what} among all that the sample stands for",
            "estimate": one["estimate"],
            "interval": [one["low"], one["high"]],
            "null_value": None,
            "p": None,
            "sentence": f"Among all that the sample stands for, the {what} is about {say(one['estimate'])} (95% range "
            f"{say(one['low'])} to {say(one['high'])}).{gap}",
        }, checks
    q = len(groups) - 1
    apart = free - q  # each group's own figure uses one up
    if apart < 1:
        raise PipelineError(
            "There are too few first units to compare groups: the range rests on units, not on rows.",
            "too_few",
        )
    pairs = []
    tests = len(groups) * (len(groups) - 1) // 2
    for i, j in combinations(range(len(groups)), 2):
        gap = float(middle[i] - middle[j])
        error = math.sqrt(max(spread[i, i] + spread[j, j] - 2 * spread[i, j], 0.0))
        half = scipy.stats.t.isf(ALPHA / 2 / tests, apart) * error
        p = min(1.0, tests * float(2 * scipy.stats.t.sf(abs(gap) / error, apart))) if error else None
        pairs.append(
            {
                "first": said[i],
                "second": said[j],
                "estimate": gap,
                "interval": shares.agree([gap - half, gap + half], 0.0, p, ALPHA),
                "p": p,
                "statistic": gap / error if error else None,
            }
        )
    out |= {"question": f"Does the {what} differ by {by}, among all that the sample stands for?"}
    if len(groups) == 2:
        one = pairs[0]
        gap, p = one["estimate"], one["p"]
        name = _points if word else stats.show
        size_ = f"{name(abs(gap))}{' points' if word else ''} {'more' if gap >= 0 else 'less'}"
        return out | {
            "estimand": f"The {what} in '{said[0]}' minus that in '{said[1]}', among all that the sample stands for",
            "estimate": gap,
            "interval": one["interval"],
            "statistic": one["statistic"],
            "df": apart,
            "p": p,
            "sentence": f"Among all that the sample stands for, the {what} is {say(middle[0])} for '{said[0]}' and {say(middle[1])} "
            f"for '{said[1]}': {size_} ({stats.ranged(*one['interval'], gap, 'less', 'more', name)}, {stats._p_text(p)})."
            + stats._doubt(one["interval"], p),
        }, checks
    against = np.column_stack([np.eye(q), -np.ones(q)])
    away = against @ middle
    inner = against @ spread @ against.T
    p = f = None
    if np.linalg.matrix_rank(inner) == q:
        f = float(away @ np.linalg.solve(inner, away)) / q
        p = float(scipy.stats.f.sf(f, q, apart))
    else:
        text = "There are too few first units for one test of all groups together. The pairs are compared one by one."
        checks.append(stats._check("one test for all groups", False, text))
    clear = [t for t in pairs if t["p"] is not None and t["p"] < ALPHA]
    high, low = int(np.argmax(middle)), int(np.argmin(middle))
    sentence = (
        f"Among all that the sample stands for, the {what} goes from {say(middle[low])} for '{said[low]}' to {say(middle[high])} for "
        f"'{said[high]}' ({stats._p_text(p)} for all {len(groups)} groups together). "
        + (
            f"{len(clear)} of {len(pairs)} pairs differ clearly, allowing for how many there are."
            if clear
            else "No pair differs clearly, allowing for how many there are."
        )
    )
    return out | {
        "estimand": f"Whether the {what} is the same in all groups, among all that the sample stands for",
        "estimate": None,
        "interval": None,
        "statistic": f,
        "df": [q, apart] if f is not None else None,
        "p": p,
        "pairs": pairs,
        "sentence": sentence,
    }, checks


# ---- regression


def weighted_fit(
    y: np.ndarray, x: np.ndarray, w: np.ndarray, logistic: bool
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """The coefficients, the inverse of the information and what the model expects of each row."""
    root = np.sqrt(w)[:, None]
    if not logistic:
        inner = np.linalg.inv((x * root).T @ (x * root))
        found = inner @ (x.T @ (w * y))
        return found, inner, x @ found
    scale = np.where(x.std(axis=0) > 0, x.std(axis=0), 1.0)
    z, found = x / scale, np.zeros(x.shape[1])
    separated = "A factor separates the two outcomes perfectly, so its effect cannot be estimated. Remove or regroup it."
    w = w / w.mean()
    for _ in range(100):
        fitted = scipy.special.expit(z @ found)
        inner = (z * (w * fitted * (1 - fitted))[:, None]).T @ z
        try:
            step = np.linalg.solve(inner, z.T @ (w * (y - fitted)))
        except np.linalg.LinAlgError as error:
            raise PipelineError(separated, "separation") from error
        found = found + step * min(1.0, 5 / max(np.abs(step).max(), 1e-300))
        if np.abs(found[1:]).max(initial=0) > 15 or not np.isfinite(found).all():
            raise PipelineError(separated, "separation")
        if np.abs(step).max() < 1e-10:
            break
    return found / scale, np.linalg.inv(inner) / np.outer(scale, scale), fitted


def _regression(
    store,
    table,
    names,
    where,
    used,
    y,
    design: Design,
    mask,
    factors,
    references,
    known,
    outcome: str,
    word,
    wanted,
):
    terms, x, compared = stats.factor_matrix(used, factors, references, known)
    terms, x = ["(intercept)", *terms], np.column_stack([np.ones(len(y)), x])
    if np.linalg.matrix_rank(x) < x.shape[1]:
        raise PipelineError(
            "Some factors repeat each other exactly, so their effects cannot be separated. Remove one.",
            "collinear",
        )
    free = design.free(mask) + 1 - x.shape[1]
    if free < 1:
        raise PipelineError(
            f"There are too few first units for {x.shape[1] - 1} terms: the range rests on units, not on rows. Use fewer factors.",
            "too_few",
        )
    if word is not None:
        kinds.enough_of_each(store, table, names, where, outcome, wanted, factors)
        stats._every_group_has_both(
            used, factors, y, [f"not {word}", word], compared, known, counted.least(store) is None
        )
    # Units as they are in the answer, from 0 on.
    own = np.unique(design.unit[mask], return_inverse=True)[1]
    standalone.refuse(
        store,
        used,
        x,
        own if len(own) > own.max() + 1 else None,
        factors,
        known,
        "first unit" if len(own) > own.max() + 1 else None,
    )
    w = design.weight[mask]
    w = w / w.mean()
    found, inner, fitted = weighted_fit(y, x, w, word is not None)
    adds = (x * (w * (y - fitted))[:, None]) @ inner
    spread = design.covariance(mask, adds)
    t = scipy.stats.t.isf(ALPHA / 2, free)
    rows = []
    for i, term in enumerate(terms):
        value, error = float(found[i]), math.sqrt(spread[i, i])
        span = [value - t * error, value + t * error]
        row = {
            "term": term,
            "estimate": value,
            "se": error,
            "interval": span,
            "p": float(2 * scipy.stats.t.sf(abs(value) / error, free)) if error else None,
        }
        if word is not None:
            with np.errstate(over="ignore"):
                row |= {"odds_ratio": float(np.exp(value)), "odds_interval": np.exp(span).tolist()}
        rows.append(row)
    checks = stats._code_checks(used, factors)
    if free < 10:
        text = f"The ranges rest on {free} degrees of freedom (first units less layers and terms), so they are wide and rough."
        checks.append(stats._check("first units", False, text))
    if word is not None:
        events = int(min(y.sum(), len(y) - y.sum())) / max(x.shape[1] - 1, 1)
        text = f"{events:.0f} of the rarer outcome per term; 10 or more is usual."
        checks.append(stats._check("events per factor", events >= 10, text))
    said = codes.say_labels(known, compared)
    base = f" Compared with: {', '.join(f'{f} = {v}' for f, v in said.items())}." if said else ""
    return {
        "question": f"How does each factor go with {outcome} among all that the sample stands for?",
        "method": f"{'Logistic' if word is not None else 'Linear'} regression of a survey, with weights and linearised errors",
        "estimand": f"Change in the log-odds of '{word}'"
        if word is not None
        else f"Change in the mean of {outcome} per unit of each factor",
        "estimate": None,
        "interval": None,
        "statistic": None,
        "df": free,
        "p": None,
        "effect": None,
        "terms": rows,
        "references": said,
        "sentence": "Each row shows one factor with the others held equal, among all that the sample stands for."
        + base
        + " These are associations, not proof of cause.",
    }, checks


def _code(store: Store, table: str, variables: dict, references) -> str:
    asked = {k: v for k, v in variables.items() if v is not None and k != "outcome"}
    if references:
        asked["references"] = references
    said = "".join(f", {k}={v!r}" for k, v in asked.items())
    return (
        "import lowcodeml\n\n# Run this in the folder that holds the project. The same in R: the package survey, with svydesign(),\n"
        "# svymean() and svyglm().\n"
        f"project = lowcodeml.open({store.path.name!r})\n"
        f"answer = project.survey_estimates({table!r}, {variables['outcome']!r}{said})\nprint(answer['sentence'])\n"
    )


__all__ = ["survey_estimates", "totals_covariance", "weighted_fit"]
