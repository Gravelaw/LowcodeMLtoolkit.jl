"""Repeated visits: do two arms differ at each visit? A mixed model for repeated measures (MMRM).

Each visit has its own spread and each pair of visits its own correlation. The model is fitted by restricted likelihood
(REML), and the degrees of freedom follow Satterthwaite's method.
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Callable
from typing import NamedTuple

import numpy as np
import polars as pl
import scipy

from . import codes, counted, stats, testlog
from .explore import doubts, filtered
from .portable import PipelineError
from .project import Store

MOST_VISITS, FEWEST_PATIENTS = 10, 10
VISIT = "__visit"
CLOSE = 1e-4  # largest slope of the scaled likelihood that counts as its top


class Fit(NamedTuple):
    estimate: np.ndarray
    covariance: np.ndarray  # of the estimates
    visits: np.ndarray  # covariance between the visits
    log_likelihood: float
    freedom: Callable[[np.ndarray], float]


# ---- the calculation


def fit(x: np.ndarray, y: np.ndarray, patient: np.ndarray, visit: np.ndarray, visits: int) -> Fit | None:
    """Fit y = x b + error by REML. `patient` and `visit` are numbers from 0. None if the search finds no top."""
    scale = float(y.std()) or 1.0
    size = x.shape[1]
    blocks, pattern, seen, people = _blocks(np.column_stack([x, y / scale]), patient, visit, visits)
    lower = np.tril_indices(visits)
    total = len(y)

    def factor(theta: np.ndarray) -> np.ndarray:
        root = np.zeros((visits, visits))
        root[lower] = theta
        root[np.diag_indices(visits)] = np.exp(np.diag(root))
        return root

    def look(theta: np.ndarray) -> tuple[float, np.ndarray, np.ndarray, np.ndarray]:
        """Minus twice the log-likelihood, its slope, the covariance of the estimates, and the estimates."""
        root = factor(theta)
        sigma = root @ root.T
        # A visit that a patient missed gets a 1 of its own, so that all patterns are inverted at once.
        padded = sigma * seen[:, :, None] * seen[:, None, :]
        padded[:, np.arange(visits), np.arange(visits)] += ~seen
        inverse = np.linalg.inv(padded) * seen[:, :, None] * seen[:, None, :]
        weighted = inverse[pattern] @ blocks
        cross = np.tensordot(blocks, weighted, axes=((0, 1), (0, 1)))
        spread = np.linalg.inv(cross[:size, :size])
        estimate = spread @ cross[:size, size]
        value = (
            float(people @ np.linalg.slogdet(padded)[1])
            + float(np.linalg.slogdet(cross[:size, :size])[1])
            + float(cross[size, size] - cross[:size, size] @ estimate)
        )
        left = weighted[:, :, size] - weighted[:, :, :size] @ estimate
        explained = np.einsum(
            "tja,ab,tkb->jk", weighted[:, :, :size], spread, weighted[:, :, :size], optimize=True
        )
        by_sigma = np.tensordot(people, inverse, axes=1) - left.T @ left - explained
        slope = 2 * by_sigma @ root
        slope[np.diag_indices(visits)] *= np.diag(root)
        return value, slope[lower], spread, estimate

    theta = _start(x, y / scale, patient, visit, visits)[lower]
    try:
        found = scipy.optimize.minimize(
            lambda t: look(t)[:2],
            theta,
            jac=True,
            method="BFGS",
            options={"gtol": CLOSE / 10, "maxiter": 1000},
        )
        theta = found.x
        curve, turns = _curvature(look, theta)
        for _ in range(5):  # a few exact steps, because the search stops when rounding hides the last ones
            slope = look(theta)[1]
            if np.abs(slope).max() < CLOSE / 100:
                break
            theta = theta - np.linalg.solve(curve, slope)
            curve, turns = _curvature(look, theta)
        value, slope, spread, estimate = look(theta)
        if np.abs(slope).max() > CLOSE or np.linalg.eigvalsh(curve).min() <= 0:
            return None
        uncertain = 2 * np.linalg.inv(curve)
    except np.linalg.LinAlgError:
        return None

    def freedom(contrast: np.ndarray) -> float:
        variance = contrast @ spread @ contrast
        change = turns @ contrast @ contrast
        return float(2 * variance**2 / (change @ uncertain @ change))

    root = factor(theta)
    likelihood = -0.5 * (value + (total - size) * math.log(2 * math.pi)) - (total - size) * math.log(scale)
    return Fit(estimate * scale, spread * scale**2, root @ root.T * scale**2, likelihood, freedom)


def _blocks(z: np.ndarray, patient: np.ndarray, visit: np.ndarray, visits: int):
    """One block of visits by columns for each patient. Patients seen at the same visits enter the likelihood only
    through their sums of products, so many of them are replaced by a few blocks with the same sums."""
    count = int(patient.max()) + 1
    seen = np.zeros((count, visits), bool)
    seen[patient, visit] = True
    patterns, which, people = np.unique(seen, axis=0, return_inverse=True, return_counts=True)
    which = which.ravel()
    blocks, pattern = [], []
    order = np.argsort(which[patient], kind="stable")
    ends = np.cumsum(np.bincount(which[patient], minlength=len(patterns)))
    for k, rows in enumerate(np.split(order, ends[:-1])):
        inside, place = np.unique(patient[rows], return_inverse=True)
        block = np.zeros((len(inside), visits, z.shape[1]))
        block[place, visit[rows]] = z[rows]
        if len(inside) > visits * z.shape[1]:
            block = np.linalg.qr(block.reshape(len(inside), -1), mode="r").reshape(-1, visits, z.shape[1])
        blocks.append(block)
        pattern.append(np.full(len(block), k))
    return np.concatenate(blocks), np.concatenate(pattern), patterns, people.astype(float)


def _start(x, y, patient, visit, visits: int) -> np.ndarray:
    """The spread and correlation of what a plain regression leaves over, drawn towards no correlation."""
    left = y - x @ np.linalg.lstsq(x, y, rcond=None)[0]
    grid, seen = (np.zeros((int(patient.max()) + 1, visits)) for _ in range(2))
    grid[patient, visit], seen[patient, visit] = left, 1
    raw = grid.T @ grid / np.maximum(seen.T @ seen, 1)
    alone = np.diag(np.maximum(np.diag(raw), 1e-6))
    for share in (0.9, 0.5, 0.0):
        mixed = share * raw + (1 - share) * alone
        if np.linalg.eigvalsh(mixed).min() > 1e-8:
            break
    root = np.linalg.cholesky(mixed)
    root[np.diag_indices(visits)] = np.log(np.diag(root))
    return root


def _curvature(look: Callable, theta: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """How the slope and the covariance of the estimates change with each parameter, by small steps both ways."""
    slopes, turns = [], []
    for i in range(len(theta)):
        step = np.zeros_like(theta)
        step[i] = 1e-4 * max(1.0, abs(theta[i]))
        up, down = look(theta + step), look(theta - step)
        slopes.append((up[1] - down[1]) / (2 * step[i]))
        turns.append((up[2] - down[2]) / (2 * step[i]))
    curve = np.array(slopes)
    return (curve + curve.T) / 2, np.array(turns)


# ---- the question


@testlog.logged
def compare_visits(
    store: Store,
    table: str,
    outcome: str,
    patient: str,
    arm: str,
    visit: str,
    *,
    main_visit: str | None = None,
    reference: str | None = None,
    baseline: str | None = None,
    factors: list[str] | None = None,
    where: str | None = None,
    family: str = "",
) -> dict:
    """Do two arms differ at each of several visits? One row per patient and visit. Patients who miss a visit stay in.

    `main_visit` (the last one if left out) is the visit whose p-value counts and is logged. `reference` is the arm
    that the other is compared with, `baseline` the outcome before the treatment, `factors` what else to hold equal.
    """
    known = codes.codes_of(store, table)
    if main_visit is not None:
        main_visit = codes.codes_for(known.get(visit), [main_visit])[0]
    if reference is not None:
        reference = codes.codes_for(known.get(arm), [reference])[0]
    lf, scope = filtered(store, table, where)
    schema = lf.collect_schema()
    named = [outcome, patient, arm, visit]
    others = [*([baseline] if baseline else []), *(factors or [])]
    if unknown := [c for c in [*named, *others] if c not in schema]:
        raise PipelineError(f"No column named {', '.join(unknown)}.", "column_missing")
    if len(set([*named, *others])) < len(named) + len(others):
        raise PipelineError(
            "Each of outcome, patient, arm, visit, baseline and factors needs a column of its own."
        )
    for column in [outcome, *([baseline] if baseline else [])]:
        if not schema[column].is_numeric():
            raise PipelineError(f"'{column}' must be a number.")
    checks = []
    lf = counted.labels(store, table, lf, others, [arm, visit])
    if text := doubts(lf, [outcome, *others]):
        checks.append(stats._check("codes and spellings", False, text))
    df = lf.select(*named, *others).drop_nulls([patient, arm, visit]).collect()
    df = df.with_columns(
        stats.words(df[arm]).alias(arm), pl.col(outcome).cast(pl.Float64).fill_nan(None).alias(outcome)
    )
    df, arms, visits = _design(df, patient, arm, visit)
    used = df.drop_nulls()
    count = used[patient].n_unique()
    lost = {c: int(df[c].null_count()) for c in df.columns if df[c].null_count()}
    n = {
        "not_chosen": 0,
        "supplied": scope["total"],
        "used": used.height,
        "excluded": scope["total"] - used.height,
        "missing_by_column": lost,
        "patients": count,
    }
    visits = [v for v in visits if v in set(used[VISIT])]
    if main_visit is not None and str(main_visit) not in visits:
        raise PipelineError(f"No visit is called {main_visit}. The visits are {', '.join(visits)}.")
    main = str(main_visit) if main_visit is not None else visits[-1]
    if reference is not None and str(reference) not in arms:
        raise PipelineError(f"'{arm}' has no label '{reference}' in these rows.")
    base = (
        str(reference)
        if reference is not None
        else codes.compared_with(codes.codes_of(store, table).get(arm), arms) or stats.usual_reference(arms)
    )
    treated = next(a for a in arms if a != base)
    _enough(used, patient, arm, visits, (treated, base))

    who = used[patient].rank("dense").to_numpy().astype(int) - 1
    when = used[VISIT].replace_strict({v: i for i, v in enumerate(visits)}).to_numpy()
    active = (used[arm] == treated).to_numpy()
    size = len(visits)
    x = np.zeros((used.height, 2 * size))
    x[np.arange(used.height), when] = 1
    x[np.arange(used.height), size + when] = active
    held = {}
    if others:
        _, more, held = stats.factor_matrix(used, others, None, known)
        x = np.column_stack([x, more - more.mean(0)])  # so that the averages are those of an average patient
    if np.linalg.matrix_rank(x) < x.shape[1]:
        raise PipelineError(
            "Some factors repeat each other exactly, so their effects cannot be separated. Remove one.",
            "collinear",
        )
    y = used[outcome].to_numpy()
    if y.std() == 0:
        raise PipelineError(f"{outcome} has the same value in all rows, so there is nothing to compare.")
    spread = np.where(more_sd := x.std(0), more_sd, 1.0)  # columns of a like size keep the search steady
    found = fit(x / spread, y, who, when, size)
    if found is None:
        raise PipelineError(
            "The model did not settle on one answer. That happens with few patients for many visits. Choose fewer "
            "visits with a filter. No simpler model is used in its place, because its ranges could be wrong.",
            "not_converged",
        )

    def read(contrast: np.ndarray) -> dict:
        scaled = contrast / spread
        value, error = float(scaled @ found.estimate), math.sqrt(scaled @ found.covariance @ scaled)
        df_ = found.freedom(scaled)
        margin = scipy.stats.t.ppf((1 + stats.LEVEL) / 2, df_) * error
        return {
            "estimate": value,
            "se": error,
            "interval": [value - margin, value + margin],
            "statistic": value / error,
            "df": df_,
            "p": float(2 * scipy.stats.t.sf(abs(value / error), df_)),
        }

    unit = np.eye(x.shape[1])
    arm_said = dict(zip((treated, base), codes.say(known, arm, [treated, base]), strict=True))
    visit_said = dict(zip(visits, codes.say(known, visit, visits), strict=True))
    seen = {(a, v): k for a, v, k in used.group_by(arm, VISIT).agg(pl.len().alias("__rows")).iter_rows()}
    rows, averages = [], []
    for i, name in enumerate(visits):
        rows.append(
            {
                "visit": visit_said[name],
                **read(unit[size + i]),
                "patients": [seen[a, name] for a in (treated, base)],
            }
        )
        for a, contrast in ((treated, unit[i] + unit[size + i]), (base, unit[i])):
            one = read(contrast)
            averages.append(
                {"visit": visit_said[name], "arm": arm_said[a], "patients": seen[a, name]}
                | {k: one[k] for k in ("estimate", "se", "interval")}
            )
    at = rows[visits.index(main)]
    deviation = math.sqrt(found.visits[visits.index(main), visits.index(main)])
    checks += _look(df, used, patient, baseline, count * size)
    if n["excluded"]:
        text = f"{n['excluded']:,} of {scope['total']:,} rows have missing values and are left out."
        checks.append(stats._check("missing data", n["excluded"] <= 0.05 * scope["total"], text))
    more_or_less = "more" if at["estimate"] >= 0 else "less"
    result = {
        "question": f"Do '{arm_said[treated]}' and '{arm_said[base]}' differ in {outcome} over the visits?",
        "method": "Mixed model for repeated measures: each visit with its own spread, each pair of visits with its own "
        "correlation (REML, Satterthwaite's degrees of freedom)",
        "estimand": f"Mean {outcome} of '{arm_said[treated]}' minus '{arm_said[base]}' at {visit} = {visit_said[main]}, also for patients who missed it"
        + (f", with {', '.join(others)} held equal" if others else ""),
        **{k: at[k] for k in ("estimate", "interval", "statistic", "df", "p")},
        "null_value": 0.0,
        "effect": {
            "name": "Difference in standard deviations",
            "value": at["estimate"] / deviation,
            "interval": None,
        },
        "sentence": f"At {visit} = {visit_said[main]}, {outcome} averages {stats.show(abs(at['estimate']))} {more_or_less} with "
        f"'{arm_said[treated]}' than with '{arm_said[base]}' ({stats.ranged(*at['interval'], at['estimate'], 'less', 'more')}, "
        f"{stats._p_text(at['p'])}). {count:,} patients, {used.height:,} measurements."
        + stats._doubt(at["interval"], at["p"]),
        "visits": rows,
        "averages": averages,
        "averages_note": _held(others, held),
        "arms": list(arm_said.values()),
        "main_visit": visit_said[main],
        "references": codes.say_labels(known, held),
        "visit_covariance": found.visits.tolist(),
        # The restricted likelihood depends on the units of the columns, so the scaling is taken back.
        "log_likelihood": found.log_likelihood - float(np.log(spread).sum()),
        "n": n,
        "scope": scope,
        "checks": checks,
        "code": _code(store, table, outcome, patient, arm, visit, base, visits, others, bool(held), where),
    }
    variables = {"outcome": outcome, "patient": patient, "arm": arm, "visit": visit, "main_visit": main}
    variables |= {"reference": base, "baseline": baseline, "factors": factors or None, "where": where}
    return testlog.record(store, table, result, variables, family)


def _held(others: list[str], labels: dict) -> str:
    """What the averages of the arms stand for."""
    if not others:
        return ""
    text = "Other factors are held at their average in this table."
    if labels:
        text += (
            " R's emmeans weighs each label the same, so its averages can differ; the differences between the arms "
            "do not."
        )
    return text


def _name(value) -> str:
    return f"{value:g}" if isinstance(value, float) else str(value)


def _order(value) -> tuple:
    """Visit 2 before visit 10, whether the visits are numbers, dates or words."""
    if not isinstance(value, str):
        return (0, value)
    return (
        1,
        [
            (0, float(part)) if i % 2 else (1, part.lower())
            for i, part in enumerate(re.split(r"(\d+)", value))
        ],
    )


def _design(
    df: pl.DataFrame, patient: str, arm: str, visit: str
) -> tuple[pl.DataFrame, list[str], list[str]]:
    """The rows with the visits as words, the labels of the arms with the more common one first, and the visits in
    their order. Refuses what the model cannot take."""
    people = df.select(patient, arm).unique()
    arms = (
        people[arm].value_counts(name="__rows").sort(["__rows", arm], descending=[True, False])[arm].to_list()
    )
    if len(arms) != 2:
        some = ", ".join(arms[:6]) + (" and more" if len(arms) > 6 else "")
        raise PipelineError(
            f"'{arm}' has {len(arms)} labels here ({some}), and this compares exactly two arms. Filter the rows."
        )
    several = int(people[patient].is_duplicated().sum()) // 2
    if several:
        raise PipelineError(f"{several:,} values of {patient} are in both arms. Each patient belongs to one.")
    twice = df.select(patient, visit).is_duplicated()
    if twice.any():
        first = df.filter(twice).row(0, named=True)
        raise PipelineError(
            f"Some patients have more than one row for a visit, such as {patient} = {first[patient]} at {visit} = "
            f"{first[visit]}. Keep one row for each patient and visit.",
            "dependent_rows",
        )
    values = sorted(df[visit].unique().to_list(), key=_order)
    if not 2 <= len(values) <= MOST_VISITS:
        advice = (
            "For one visit, ask 'Is a difference real?'"
            if len(values) < 2
            else "Choose some of them with a filter."
        )
        raise PipelineError(
            f"'{visit}' has {len(values):,} values. This takes 2 to {MOST_VISITS} visits. {advice}"
        )
    names = {v: _name(v) for v in values}
    df = df.with_columns(pl.col(visit).replace_strict(names, return_dtype=pl.String).alias(VISIT))
    return df, arms, list(names.values())


def _enough(used: pl.DataFrame, patient: str, arm: str, visits: list[str], arms: tuple[str, str]) -> None:
    for name in arms:
        rows = used.filter(pl.col(arm) == name)
        if (count := rows[patient].n_unique()) < FEWEST_PATIENTS:
            raise PipelineError(
                f"'{name}' has {count} patients with complete rows. At least {FEWEST_PATIENTS} in each arm are needed.",
                "empty",
            )
        if empty := [v for v in visits if v not in set(rows[VISIT])]:
            raise PipelineError(
                f"Nobody in '{name}' has a value at {', '.join(empty)}. Leave that visit out."
            )
    if len(visits) < 2:
        raise PipelineError("Only one visit is left. Ask 'Is a difference real?' instead.")
    seen = {v: set(used.filter(pl.col(VISIT) == v)[patient]) for v in visits}
    for i, one in enumerate(visits):
        for other in visits[i + 1 :]:
            if len(seen[one] & seen[other]) < 2:
                raise PipelineError(
                    f"Hardly anybody was seen both at {one} and at {other}, so nothing says how the two go together. "
                    "Leave one of them out."
                )


def _look(
    df: pl.DataFrame, used: pl.DataFrame, patient: str, baseline: str | None, expected: int
) -> list[dict]:
    checks = []
    if missed := expected - used.height:
        text = (
            f"{missed:,} of {expected:,} visits are missing. The patients stay in, and their other visits stand in for "
            "the gaps. That is fair only if the values that were seen explain why a visit is missing."
        )
        checks.append(stats._check("missed visits", missed <= 0.05 * expected, text))
    if baseline and (
        moves := int((used.group_by(patient).agg(pl.col(baseline).n_unique())[baseline] > 1).sum())
    ):
        text = f"{baseline} changes between the visits of {moves:,} patients. A baseline is one value per patient."
        checks.append(stats._check("baseline", False, text))
    return checks


def _code(store, table, outcome, patient, arm, visit, base, visits, others, labels, where) -> str:
    """The same model in R, where the package mmrm fits it."""
    names = [outcome, patient, arm, visit, *others]
    q = lambda c: c if re.fullmatch(r"[A-Za-z][A-Za-z0-9_.]*", c) else f"`{c}`"  # noqa: E731
    right = " + ".join([*map(q, others), f"{q(arm)} * {q(visit)}", f"us({q(visit)} | {q(patient)})"])
    listed = ", ".join(json.dumps(v, ensure_ascii=False) for v in visits)
    weights = ', weights = "proportional"' if labels else ""  # each label by its share of the rows, as here
    lines = [
        "# In Python, in the folder that holds the project: write the rows to a file.",
        "import lowcodeml",
        "",
        f"df = lowcodeml.open({store.path.name!r}).frame({table!r})",
    ]
    if where:
        lines += [
            "from lowcodeml.portable import filter_rows",
            f"df = filter_rows(df.lazy(), {where!r}).collect()",
        ]
    lines += [
        f"df.select({names!r}).write_csv('visits.csv')",
        "",
        "# In R:",
        "library(mmrm)",
        'd <- read.csv("visits.csv", check.names = FALSE)',
        f"d[[{json.dumps(patient)}]] <- factor(d[[{json.dumps(patient)}]])",
        f"d[[{json.dumps(arm)}]] <- relevel(factor(d[[{json.dumps(arm)}]]), ref = {json.dumps(base, ensure_ascii=False)})",
        f"d[[{json.dumps(visit)}]] <- factor(d[[{json.dumps(visit)}]], levels = c({listed}))",
        f"fit <- mmrm({q(outcome)} ~ {right}, data = d)",
        f"emmeans::emmeans(fit, trt.vs.ctrl ~ {q(arm)} | {q(visit)}{weights})",
    ]
    return "\n".join(lines) + "\n"


__all__ = ["compare_visits", "fit"]
