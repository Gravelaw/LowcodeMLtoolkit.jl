"""Is a share different? One share against the one that was expected, or the shares of the same people at two or more
moments. The numbers are in `shares.py`; shares of different people are `relate_categories` in `stats.py`."""

from __future__ import annotations

import re
from collections.abc import Sequence
from itertools import combinations, permutations

import numpy as np
import polars as pl
import scipy

from . import codes, counted, explore, shares, stats
from . import portable as core
from .portable import PipelineError
from .project import Store
from .testlog import logged, record
from .visits import _name, _order

MOST_MOMENTS, FEWEST_PEOPLE = 10, 3
_YES = ("yes", "true", "1", "y", "ja", "oui", "si", "sí")


@logged
def compare_shares(
    store: Store,
    table: str,
    outcome: str,
    *,
    label: str | None = None,
    expected: float | None = None,
    person: str | list[str] | None = None,
    moment: str | None = None,
    moments: list[str] | None = None,
    where: str | None = None,
    family: str = "",
) -> dict:
    """How large is a share, and is it different? `label` is the answer whose share is meant, such as yes.

    `expected`, from 0 to 1, is the share to compare with (exact binomial test). Or `person` and `moment` say who was
    asked and when, with one row for each person and moment: then the shares at two moments are compared (McNemar), or
    at three and more (Cochran). `moments` keeps some of them, in that order.
    """
    people = core.as_names(person)
    if moment and not people:
        raise PipelineError(
            f"Say which column names the person. Without it nobody knows whose answer changed. For different people "
            f"at each {moment}, ask 'Do two things go together?'"
        )
    if people and not moment:
        raise PipelineError("Say which column holds the moments, such as before and after.")
    if expected is not None and moment:
        raise PipelineError("Compare with an expected share, or compare moments, not both at once.")
    if expected is not None and not 0 < expected < 1:
        raise PipelineError("The expected share must lie between 0 and 1, such as 0.3 for 30%.")
    columns = [outcome, *people, *([moment] if moment else [])]
    if len(set(columns)) < len(columns):
        raise PipelineError("The answer, the person and the moment each need a column of their own.")
    known = codes.codes_of(store, table)
    chosen = [str(m) for m in codes.codes_for(known.get(moment), moments)] if moments and moment else None
    df, n, checks, scope = stats._rows(
        store,
        table,
        columns,
        where,
        independent=not moment,
        only=(moment, chosen) if chosen else None,
        groups=[moment] if moment else [],
    )
    answers = stats.words(df[outcome])
    if label is not None:
        label = str(codes.codes_for(known.get(outcome), [str(label)])[0])
        label = {"true": "yes", "false": "no"}.get(label, label) if df[outcome].dtype == pl.Boolean else label
    wanted, others = _label(store, table, outcome, answers, label, where)
    _enough_of_each(store, table, columns, where, answers.name, wanted, moment, chosen)
    said = codes.say(known, outcome, [wanted])[0]
    stored = stats._as_stored([wanted], df[outcome].dtype)[0]
    lost = 0
    df = df.select(*people, *([moment] if moment else []), __yes=answers == wanted)
    if moment:
        result, lost = _same_people(store, df, people, moment, chosen, known, outcome, said, n, checks)
        result["code"] = _paired_code(stored, people, moment, result.pop("__order"))
    else:
        checks += stats._repeated_check(store, table, [outcome], where)
        result = _one(df["__yes"], outcome, said, expected)
        result["code"] = _one_code(stored, expected)
    if others > 1:
        text = f"All other answers count together as not '{said}'."
        checks.append(stats._check("answers", True, text))
    code = stats._load(store, table, columns, where)
    result |= {
        "label": said,
        "n": n,
        "checks": checks + result.pop("more_checks"),
        "scope": scope,
        "code": f"{code}\nanswer = df[{outcome!r}].cast(pl.String)\n{result['code']}",
    }
    variables = {"outcome": outcome, "label": said, "expected": expected, "person": ", ".join(people)}
    variables |= {"moment": moment, "moments": chosen, "where": where}
    result = record(store, table, result, variables, family)
    return stats.without_counts(store, result) if stats.few_left_out(store, lost) else result


def _label(
    store: Store, table: str, outcome: str, answers: pl.Series, label: str | None, where: str | None
) -> tuple[str, int]:
    """The answer whose share is meant, and how many others there are."""
    values = sorted(answers.unique().to_list())
    if counted.least(store) is not None:  # an assistant does not hear of an answer that few people gave
        lf, _ = explore.filtered(store, table, where)
        there = counted.enough(store, table, lf.drop_nulls(outcome), [outcome]).select(outcome).unique()
        values = sorted(stats.words(there.collect()[outcome]).to_list())
        if label is not None and str(label) not in values:
            raise PipelineError(_FEW.format(counted.least(store)), "not_sent")
    if label is not None:
        if str(label) not in values:
            some = ", ".join(values[:8])
            raise PipelineError(f"No row has '{label}' in {outcome}. Its values are: {some}.")
        return str(label), len(values) - 1
    if len(values) > 2:
        some = ", ".join(values[:8]) + (" and more" if len(values) > 8 else "")
        raise PipelineError(f"{outcome} has several answers ({some}). Say whose share you mean.")
    usual = stats._said_yes(store, table, outcome)
    yes = usual if usual in values else next((v for v in values if v.strip().lower() in _YES), values[-1])
    return yes, len(values) - 1


_FEW = (
    "One of the answers, or one of the changes, comes from fewer than {} people, so this share is not sent. A person can "
    "see it on Explore."
)


def _enough_of_each(
    store: Store,
    table: str,
    columns: list[str],
    where: str | None,
    outcome: str,
    wanted: str,
    moment: str | None,
    moments: list[str] | None = None,
) -> None:
    """An assistant gets no share that a few people make up, on either side. `moments` are the ones that are shown."""
    fewest = counted.least(store)
    if fewest is None:
        return
    lf = explore.filtered(store, table, where)[0].drop_nulls(columns)
    schema = lf.collect_schema()
    who = [c for c in counted.people(store, table) if c in schema]
    yes = (stats._label(outcome, schema[outcome]) == wanted).alias("__yes")
    sizes = lf.group_by(yes, *([moment] if moment else [])).agg(n=counted.size(who)).collect()
    if moments:
        sizes = sizes.filter(stats.words(sizes[moment]).is_in(moments))
    if sizes["n"].min() < fewest:
        raise PipelineError(_FEW.format(fewest), "not_sent")


def _one(yes: pl.Series, outcome: str, said: str, expected: float | None) -> dict:
    count, total = int(yes.sum()), len(yes)
    found = shares.one_share(count, total, expected, 1 - stats.LEVEL)
    low, high = found["interval"]
    text = (
        f"'{said}' makes up {found['estimate']:.1%} of {total:,} answers (95% range {low:.1%} to {high:.1%}"
    )
    more, p = [], found["p"]
    if expected is None:
        sentence = f"{text})."
    else:
        gap = found["estimate"] - expected
        way = "more than" if gap > 0 else "less than" if gap < 0 else "just"
        gone = f"{way} the expected {_percent(expected)}, {stats._p_text(p)})."
        sentence = f"{text}; {gone}" + (
            f" A true share of {_percent(expected)} fits these answers, so this could be chance."
            if p >= 1 - stats.LEVEL
            else ""
        )
        if total * min(expected, 1 - expected) < 5:
            text = "Fewer than 5 rows are expected on one side, so only a large difference could show here."
            more.append(stats._check("few rows", False, text))
    return {
        "question": f"Is the share of '{said}' in {outcome} {_percent(expected)}?"
        if expected is not None
        else f"How large is the share of '{said}' in {outcome}?",
        "method": "Exact binomial test, with Wilson's range"
        if expected is not None
        else "Share with Wilson's range, no test",
        "estimand": f"Share of '{said}' among all answers in {outcome}",
        "estimate": found["estimate"],
        "interval": found["interval"],
        "null_value": expected,
        "statistic": None,
        "df": None,
        "p": p,
        "effect": None,
        "sentence": sentence,
        "groups": [_line("all rows", count, total)],
        "more_checks": more,
    }


def _percent(share: float) -> str:
    return f"{100 * share:.4g}%"


def _line(name: str, count: int, total: int) -> dict:
    found = shares.one_share(count, total, None, 1 - stats.LEVEL)
    low, high = found["interval"]
    return {"group": name, "n": total, "count": count, "share": found["estimate"], "low": low, "high": high}


def _same_people(
    store: Store,
    df: pl.DataFrame,
    people: list[str],
    moment: str,
    chosen: list[str] | None,
    known: dict,
    outcome: str,
    said: str,
    n: dict,
    checks: list[dict],
) -> tuple[dict, int]:
    """The answers of everybody who answered at all moments, side by side, and how many people missed one."""
    values = sorted(df[moment].unique().to_list(), key=_in_time)
    names = [_name(v) for v in values]
    if chosen:
        names = [c for c in chosen if c in names]
        values = [next(v for v in values if _name(v) == c) for c in names]
    if not 2 <= len(names) <= MOST_MOMENTS:
        advice = "Name the ones to compare." if len(names) > 2 else "Compare with an expected share instead."
        raise PipelineError(
            f"'{moment}' has {len(names)} value(s) here. This takes 2 to {MOST_MOMENTS} moments. {advice}"
        )
    if df.select(*people, moment).is_duplicated().any():
        raise PipelineError(
            f"Some values of {', '.join(people)} have more than one row for the same {moment}. Keep one row for each "
            "person and moment.",
            "dependent_rows",
        )
    places = {v: i for i, v in enumerate(values)}
    wide = df.with_columns(__at=pl.col(moment).replace_strict(places, return_dtype=pl.Int64))
    grid = wide.group_by(people, maintain_order=True).agg(
        pl.col("__yes").filter(pl.col("__at") == i).first().alias(f"m{i}") for i in range(len(names))
    )
    whole = grid.drop_nulls([f"m{i}" for i in range(len(names))])
    lost = grid.height - whole.height
    if whole.height < FEWEST_PEOPLE:
        raise PipelineError(
            f"Only {whole.height} of {grid.height:,} people answered at every {moment}. At least {FEWEST_PEOPLE} are "
            "needed.",
            "empty",
        )
    n |= {
        "people": whole.height,
        "without_partner": n["used"] - whole.height * len(names),
        "used": whole.height * len(names),
    }
    text = f"{whole.height:,} people answered at every {moment}."
    few = stats.few_left_out(store, lost)
    if lost:
        text = "" if few else f"{text} "
        gone = "A few people" if few else f"{lost:,}"
        text += f"{gone} missed one and are left out, which is fair only if they are like the others."
    checks.append(stats._check("people", lost <= 0.05 * grid.height, text))
    yes = whole.select(f"m{i}" for i in range(len(names))).to_numpy().astype(int)
    fewest = counted.least(store)
    if fewest is not None:  # who changed, and which way, can be worked out from a difference and its p-value
        turned = [int((yes[:, i] > yes[:, j]).sum()) for i, j in permutations(range(len(names)), 2)]
        if any(0 < one < fewest for one in turned):
            raise PipelineError(_FEW.format(fewest), "not_sent")
    shown = codes.say(known, moment, names)
    who = "people" if few else f"{len(yes):,} people"
    pairs = list(combinations(range(len(names)), 2))
    found = [
        shares.twice(
            int(((yes[:, j] == 1) & (yes[:, i] == 0)).sum()),
            int(((yes[:, i] == 1) & (yes[:, j] == 0)).sum()),
            len(yes),
            1 - stats.LEVEL,
            tests=len(pairs),
        )
        for i, j in pairs
    ]
    result = {
        "question": f"Does the share of '{said}' in {outcome} change with {moment}?",
        "groups": [_line(name, int(yes[:, i].sum()), len(yes)) for i, name in enumerate(shown)],
        "statistic": None,
        "df": None,
        "effect": None,
        "null_value": 0.0,
        "more_checks": [],
        "__order": pl.Series(values).cast(pl.String).to_list(),
    }
    if len(names) == 2:
        return result | _two_moments(yes, found[0], moment, shown, said, who), lost
    return result | _several_moments(yes, found, pairs, moment, shown, said, who), lost


_FIRST = re.compile(r"^(before|pre|baseline|start|screening|first|vorher|avant|antes)", re.IGNORECASE)
_LAST = re.compile(r"^(after|post|end|follow|last|final|nachher|apr[eè]s|despu[eé]s)", re.IGNORECASE)


def _in_time(value) -> tuple:
    """Before comes before after, also where the alphabet says otherwise."""
    text = value if isinstance(value, str) else ""
    return (bool(_LAST.match(text)) - bool(_FIRST.match(text)), _order(value))


def _points(value: float) -> str:
    return f"{100 * value:.1f}"


def _two_moments(yes: np.ndarray, found: dict, moment: str, names: list[str], said: str, who: str) -> dict:
    gained = int(((yes[:, 1] == 1) & (yes[:, 0] == 0)).sum())
    lost = int(((yes[:, 0] == 1) & (yes[:, 1] == 0)).sum())
    gap, p = found["estimate"], found["p"]
    span = stats.ranged(*found["interval"], gap, "less", "more", _points)
    way = "more" if gap >= 0 else "less"
    sentence = (
        f"With the same {who}, '{said}' is {_points(abs(gap))} points {way} common at {moment} = "
        f"{names[1]} than at {names[0]} ({span}, {stats._p_text(p)})." + stats._doubt(found["interval"], p)
    )
    if not gained + lost:
        sentence = f"None of the {who} changed their answer between {names[0]} and {names[1]}."
    few = gained + lost < shares.FEW_CHANGED
    text = "Only people who changed their answer tell something here. "
    text += "There are few of them, so only a large difference could show." if few else "There are enough."
    return {
        "method": "McNemar's test for the same people twice, "
        + ("exact because fewer than 25 changed" if found["exact"] else "without a correction")
        + ", with Tango's range",
        "estimand": f"Share of '{said}' at {names[1]} minus the share at {names[0]}, in the same people",
        "estimate": gap,
        "interval": found["interval"],
        "statistic": found["statistic"],
        "df": None if found["exact"] else 1,
        "p": p,
        "changes": {"gained": gained, "lost": lost, "same": len(yes) - gained - lost},
        "sentence": sentence,
        "more_checks": [stats._check("people who changed", not few, text)],
    }


def _several_moments(
    yes: np.ndarray,
    found: list[dict],
    pairs: Sequence[tuple[int, int]],
    moment: str,
    names: list[str],
    said: str,
    who: str,
) -> dict:
    """Cochran's Q over all moments, then McNemar's test for each pair, with Bonferroni."""
    k = yes.shape[1]
    of_person, of_moment = yes.sum(1), yes.sum(0)
    moving = int((of_person * (k - of_person)).sum())  # zero when nobody changed an answer
    q = (k - 1) * float(k * (of_moment**2).sum() - of_moment.sum() ** 2) / moving if moving else 0.0
    p = float(scipy.stats.chi2.sf(q, k - 1))
    lines = [
        {"first": names[j], "second": names[i], **{key: one[key] for key in ("estimate", "interval", "p")}}
        for (i, j), one in zip(pairs, found, strict=True)
    ]
    top = min(lines, key=lambda one: (-abs(one["estimate"]), one["p"]))
    span = stats.ranged(*top["interval"], top["estimate"], "less", "more", _points)
    way = "more" if top["estimate"] >= 0 else "less"
    if p < 1 - stats.LEVEL:
        opening = f"The share of '{said}' differs with {moment} in the same {who}"
    else:
        opening = f"No clear change of the share of '{said}' with {moment} in the same {who}"
    sentence = (
        f"{opening} ({stats._p_text(p)}). The largest gap: {_points(abs(top['estimate']))} points {way} at "
        f"{top['first']} than at {top['second']} ({span}, adjusted {stats._p_text(top['p'])})."
    )
    if not moving:
        sentence = f"None of the {who} changed their answer with {moment}."
    changed = int(((of_person > 0) & (of_person < k)).sum())
    more = []
    if changed * k < 24:  # Tate and Brown, 1970: below this the chi-squared curve is rough
        text = "Few people changed their answer, so the p-value of all moments together is rough."
        more.append(stats._check("people who changed", False, text))
    return {
        "method": "Cochran's Q test for the same people at several moments, then McNemar's test for each pair "
        "(Bonferroni), with Tango's ranges",
        "estimand": f"Whether the share of '{said}' is the same at every {moment}",
        "estimate": None,
        "interval": None,
        "statistic": q,
        "df": k - 1,
        "p": p,
        "pairs": lines,
        "sentence": sentence,
        "more_checks": more,
    }


# ---- code to repeat it


def _one_code(wanted: str, expected: float | None) -> str:
    test = "" if expected is None else f", {expected!r}"
    shown = "" if expected is None else "result.pvalue, "
    return (
        f"result = stats.binomtest((answer == {wanted!r}).sum(), len(df){test})\n"
        f"print({shown}result.statistic, result.proportion_ci(method='wilson'))\n"
    )


def _paired_code(wanted: str, people: list[str], moment: str, names: list[str]) -> str:
    out = (
        f"df = df.with_columns(yes=answer == {wanted!r}, at=pl.col({moment!r}).cast(pl.String))\n"
        f"wide = df.pivot('at', index={people!r}, values='yes').select({names!r}).drop_nulls().to_numpy().astype(int)\n"
    )
    if len(names) > 2:
        return (
            f"from statsmodels.stats.contingency_tables import cochrans_q\n\n{out}print(cochrans_q(wide))\n"
        )
    return (
        f"from statsmodels.stats.contingency_tables import mcnemar\n\n{out}"
        "both = [[((wide[:, 0] == i) & (wide[:, 1] == j)).sum() for j in (1, 0)] for i in (1, 0)]\n"
        f"changed = both[0][1] + both[1][0]\nprint(mcnemar(both, exact=changed < {shares.FEW_CHANGED}, correction=False))\n"
        "from lowcodeml import shares\n\n"
        "print(shares.twice(both[1][0], both[0][1], len(wide), 0.05))  # the difference and its range\n"
    )
