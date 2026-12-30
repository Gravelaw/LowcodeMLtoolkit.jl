"""A/B tests: did each version get its share of the visitors, is the planned number reached, and how large is the
difference? The answer comes in that order, because a fault in the first two makes the third one worthless."""

from __future__ import annotations

import numpy as np
import polars as pl
import scipy

from . import codes, counted, decide, explore, shares, stats
from .portable import PipelineError
from .project import Store
from .share_tests import _enough_of_each, _label, _points
from .testlog import logged, record
from .verdicts import WEAK, sure

UNFAIR = 0.001  # below this p-value the visitors were not shared out as planned
WEAK_SHARES = (
    "Before the rows were seen, every share from 0% to 100% counted as equally likely in both versions."
)


@logged
def compare_ab(
    store: Store,
    table: str,
    version: str,
    outcome: str,
    *,
    control: str | None = None,
    versions: list[str] | None = None,
    label: str | None = None,
    planned: int | None = None,
    control_share: float = 0.5,
    smallest_effect: float | None = None,
    chances: bool = False,
    where: str | None = None,
    family: str = "",
) -> dict:
    """Which of two versions does better? One row for each visitor.

    `control` is the version that was there before, and `versions` names the two if there are more. The outcome is a
    number, or an answer such as yes, whose share is compared (`label`). `planned` is the number of visitors per
    version that was decided beforehand: before it is reached the answer has no p-value and no verdict.
    `control_share` is the part of the visitors that the control should get. `smallest_effect` is the smallest
    difference that matters, for a share from 0 to 1. `chances` gives the chance that the new version is better
    instead of a p-value.
    """
    if version == outcome:
        raise PipelineError("Choose a different column for the version and for the outcome.")
    if planned is not None and planned < 2:
        raise PipelineError("The planned number of visitors per version must be 2 or more.")
    if not 0 < control_share < 1:
        raise PipelineError("The share of visitors that the control gets must lie between 0 and 1.")
    stats.above_zero(smallest_effect)
    known = codes.codes_of(store, table)
    schema = explore.filtered(store, table, where)[0].collect_schema()
    chosen = _shown(known, version, versions, schema) if versions else None
    if chosen and len(set(chosen)) != 2:
        raise PipelineError("Name exactly two versions to compare.")
    control = _shown(known, version, [control], schema)[0] if control is not None else None
    label = _shown(known, outcome, [label], schema)[0] if label is not None else None
    share = outcome in schema and _is_share(store, table, outcome, schema, where, label)
    df, n, checks, scope = stats._rows(
        store,
        table,
        [version, outcome],
        where,
        only=(version, chosen) if chosen else None,
        groups=[version],
        counts=[outcome] if share else [],
    )
    side = stats.words(df[version])
    names = chosen or sorted(side.unique().to_list())
    if len(names) != 2 or side.n_unique() != 2:
        raise PipelineError(
            f"{version} has {side.n_unique()} different values in these rows. An A/B test compares two: name them."
        )
    first = _control(names, control)
    names = [first, next(v for v in names if v != first)]
    said = codes.say(known, version, names)
    visitors, few = _visitors(store, table, version, outcome, names, where)
    total = sum(visitors)
    hoped = [total * control_share, total * (1 - control_share)]
    fair = float(scipy.stats.chisquare(visitors, hoped).pvalue)
    # The plan is about both together, so an uneven sharing out does not make it look early.
    early = planned is not None and n["used"] < 2 * planned
    if share:
        result = _shares(store, table, df, side, names, said, outcome, label, known, checks, chances, where)
    else:
        result = _averages(df, side, names, said, outcome, chances)
    if early:
        result |= {k: None for k in ("p", "statistic", "df", "chance") if k in result}
    stored = stats._as_stored(names, df[version].dtype)
    result |= {
        "question": f"Which version does better in {outcome}?",
        "n": n,
        "visitors": {"counts": visitors, "expected": hoped, "p": fair, "fair": fair >= UNFAIR},
        "planned": planned,
        "early": early,
        "scope": scope,
        "verdict": None
        if early or fair < UNFAIR
        else _verdict(result["interval"], smallest_effect, share, outcome),
        "sentence": _sentence(result, said, visitors, fair, planned, None if few else n["used"], early, share, outcome, chances),
        "code": stats._load(store, table, [version, outcome], where) + "\n" + _code(result, version, outcome, stored),
    }  # fmt: skip
    result.pop("__wanted", None)
    whole = "Each version got its part of the visitors."
    if fair < UNFAIR:
        whole = (
            f"'{said[0]}' got {visitors[0]:,} visitors and '{said[1]}' {visitors[1]:,}, but {hoped[0]:,.0f} and "
            f"{hoped[1]:,.0f} were planned ({stats._p_text(fair)}). Something sorts the visitors, so the two groups "
            "may differ in more than the version."
        )
    checks.append(stats._check("visitors as planned", fair >= UNFAIR, whole))
    if planned is None:
        text = "No planned number was given, so nobody can tell whether this look came too early. Looking again and again until a difference shows finds one by chance."
        checks.append(stats._check("planned number", False, text))
    elif not early:
        fewest = min((0, 1), key=lambda i: visitors[i])
        text = f"The planned {planned:,} per version are reached."
        if short := visitors[fewest] < planned:
            text = (
                f"{sum(visitors):,} of the {2 * planned:,} planned visitors are in, but only {visitors[fewest]:,} of them "
                f"saw '{said[fewest]}'. So the test finds small differences less often than planned."
            )
        checks.append(stats._check("planned number", not short, text))
    if chances:
        result["assumptions"] = WEAK_SHARES if share else WEAK
        checks.append(stats._check("what was assumed", True, result["assumptions"]))
    checks += stats._repeated_check(store, table, [outcome, version], where)
    result["checks"] = checks
    variables = {"version": version, "outcome": outcome, "control": said[0], "versions": chosen}
    variables |= {"label": label, "planned": planned, "chances": chances, "where": where}
    variables |= {"control_share": control_share if control_share != 0.5 else None}
    return record(store, table, result, variables, family)


def _is_share(store: Store, table: str, outcome: str, schema: pl.Schema, where: str | None, label) -> bool:
    """Labels, yes and no, or only 0 and 1: then the share counts, else the average."""
    if label is not None or not schema[outcome].is_numeric():
        return True
    lf = explore.filtered(store, table, where)[0].select(pl.col(outcome).drop_nulls())
    return bool(lf.select(((pl.col(outcome) == 0) | (pl.col(outcome) == 1)).all()).collect().item())


def _shown(known: dict, column: str, names: list, schema: pl.Schema) -> list[str]:
    """The names that somebody gave, as `stats.words` writes them: codes for their meaning, yes for true."""
    out = [str(v) for v in codes.codes_for(known.get(column), [str(n) for n in names])]
    return (
        [{"true": "yes", "false": "no"}.get(v, v) for v in out] if schema.get(column) == pl.Boolean else out
    )


def _control(names: list[str], control: str | None) -> str:
    if control is not None:
        if control not in names:
            raise PipelineError(f"No version is called '{control}'. The versions are: {', '.join(names)}.")
        return control
    usual = [
        v for v in names if v.strip().lower() in ("control", "a", "old", "original", "baseline", "no", "0")
    ]
    if len(usual) != 1:
        raise PipelineError(f"Say which version was there before: {' or '.join(names)}.")
    return usual[0]


def _visitors(store: Store, table: str, version: str, outcome: str, names: list[str], where: str | None):
    """Everybody who saw a version, also those of whom no outcome is known, and whether the latter are too few people to
    speak of. An assistant then gets nothing that says how many they are."""
    lf, _ = explore.filtered(store, table, where)
    side, unknown = stats._label(version, lf.collect_schema()[version]), pl.col(outcome).is_null()
    who = [c for c in counted.people(store, table) if c in lf.collect_schema()]
    found = lf.group_by(side.alias("side")).agg(
        rows=pl.len(), known=(~unknown).sum(), people=counted.size(who, unknown)
    )
    rows = {row["side"]: row for row in found.collect().iter_rows(named=True) if row["side"] in names}
    fewest = counted.least(store)
    few = fewest is not None and any(
        row["rows"] > row["known"] and row["people"] < fewest for row in rows.values()
    )
    return [int(rows[v]["known" if few else "rows"]) for v in names], few


def _shares(store, table, df, side, names, said, outcome, label, known, checks, chances, where) -> dict:
    answers = stats.words(df[outcome])
    wanted, others = _label(store, table, outcome, answers, label, where)
    word = codes.say(known, outcome, [wanted])[0]
    if others > 1:
        checks.append(stats._check("answers", True, f"All other answers count together as not '{word}'."))
    yes = (answers == wanted).to_numpy()
    counts = [(int(yes[mine].sum()), int(mine.sum())) for mine in ((side == v).to_numpy() for v in names)]
    _enough_of_each(store, table, [side.name, outcome], where, outcome, wanted, side.name, names)
    (x0, n0), (x1, n1) = counts
    result = {
        "kind": "share",
        "label": word,
        "estimand": f"Share of '{word}' in '{said[1]}' minus the share in '{said[0]}'",
        "null_value": 0.0,
        "groups": [
            {"group": g, "n": k, "count": x, "share": x / k, "interval": shares.one_share(x, k, None, 1 - stats.LEVEL)["interval"]}
            for g, (x, k) in zip(said, counts, strict=True)
        ],
        "effect": None,
        "__wanted": stats._as_stored([wanted], df[outcome].dtype)[0],
    }  # fmt: skip
    if chances:
        found = decide.larger(decide.share_after(x1, n1), decide.share_after(x0, n0), stats.LEVEL)
        return result | found | {"method": "Bayes' rule with weak assumptions, for two shares", "p": None, "statistic": None, "df": None}  # fmt: skip
    table_ = np.array([[x0, n0 - x0], [x1, n1 - x1]])
    if not table_.sum(axis=0).all():
        raise PipelineError(f"Every row has the same answer in {outcome}, so there is nothing to compare.")
    chi2, p, df_, expected = scipy.stats.chi2_contingency(table_, correction=False)
    if expected.min() < 5:
        text = "Fewer than 5 rows are expected in one of the four combinations, so the p-value is rough. Wait for more visitors, or use the exact test under 'Do two things go together?'."
        checks.append(stats._check("expected counts", False, text))
    return result | {
        "method": "Chi-squared test of two shares, with Mee's score range",
        "estimate": x1 / n1 - x0 / n0,
        "interval": [float(v) for v in shares.difference(x1, n1, x0, n0, 1 - stats.LEVEL)],
        "statistic": float(chi2),
        "df": int(df_),
        "p": float(p),
    }


def _averages(df, side, names, said, outcome, chances) -> dict:
    numbers = stats._numeric(df, outcome)
    old, new = (numbers[(side == v).to_numpy()] for v in names)
    if min(len(old), len(new)) < 2 or stats.flat(old) or stats.flat(new):
        raise PipelineError(f"Each version needs at least two different values of {outcome}.")
    result = {
        "kind": "average",
        "estimand": f"Mean of {outcome} in '{said[1]}' minus the mean in '{said[0]}'",
        "null_value": 0.0,
        "groups": [{"group": g, **stats._describe(v)} for g, v in zip(said, (old, new), strict=True)],
        "effect": None if chances else stats._hedges(new, old),
    }
    if chances:
        found = decide.larger(decide.average_after(new), decide.average_after(old), stats.LEVEL)
        return result | found | {"method": "Bayes' rule with weak assumptions, for two averages", "p": None, "statistic": None, "df": None}  # fmt: skip
    return result | {
        "method": "Welch's t-test (does not assume equal spread)",
        **stats.mean_difference(new, old),
    }


def _in_points(value: float) -> str:
    said = _points(value)
    return f"{said} point{'' if said in ('1', '1.0') else 's'}"


def _size(value: float, share: bool) -> str:
    return _in_points(value) if share else stats.show(value)


def _sentence(result, said, visitors, fair, planned, used, early, share, outcome, chances) -> str:
    old, new = said
    estimate, (low, high) = result["estimate"], result["interval"]
    what = f"the share of '{result['label']}'" if share else f"the average {outcome}"
    figures = [f"{g['share']:.1%}" if share else stats.show(g["mean"]) for g in result["groups"]]
    out = ""
    if fair < UNFAIR:
        out = "First find out why the visitors were not shared out as planned: until then, do not rely on the difference. "
    if early:
        there = f"the planned {2 * planned:,} visitors are not in yet"
        if used is not None:
            there = f"{used:,} of the planned {2 * planned:,} visitors are in"
        gap = stats.ranged(low, high, estimate, "less", "more", _points if share else stats.show)
        return (
            f"{out}Too early to decide: {there}. So far {what} is "
            f"{figures[1]} with '{new}' and {figures[0]} with '{old}' ({gap}), which can still turn round."
        )
    if chances:
        chance = result["chance"]
        best, sureness = (new, chance) if chance >= 0.5 else (old, 1 - chance)
        return (
            f"{out}The chance that {what} is higher with '{best}' is {sure(sureness)}. "
            f"It is {figures[1]} with '{new}' and {figures[0]} with '{old}': '{new}' has {_size(abs(estimate), share)} "
            f"{'more' if estimate >= 0 else 'less'} "
            f"({stats.ranged(low, high, estimate, 'less', 'more', _points if share else stats.show).replace('95% range', '95% chance for')})."
        )
    span = stats.ranged(low, high, estimate, "less", "more", _points if share else stats.show)
    return (
        f"{out}{what[0].upper()}{what[1:]} is {figures[1]} with '{new}' and {figures[0]} with '{old}': "
        f"{_size(abs(estimate), share)} {'more' if estimate >= 0 else 'less'} with '{new}' ({span}, "
        f"{stats._p_text(result['p'])})." + stats._doubt(result["interval"], result["p"])
    )


def _verdict(interval, smallest: float | None, share: bool, outcome: str) -> str | None:
    said = stats._verdict(interval, smallest)
    if said and share:
        said = said.replace(f"{smallest:g}", _in_points(smallest))
    return said


def _code(result: dict, version: str, outcome: str, stored: list[str]) -> str:
    out = f"version, outcome = df[{version!r}].cast(pl.String), df[{outcome!r}]\n"
    if result["kind"] == "average":
        out += f"old, new = (outcome.filter(version == v).to_numpy() for v in {stored!r})\n"
        if "chance" in result:
            return (
                out
                + "from lowcodeml import decide\n\nprint(decide.larger(decide.average_after(new), decide.average_after(old), 0.95))\n"
            )
        return (
            out
            + "found = stats.ttest_ind(new, old, equal_var=False)\nprint(found, found.confidence_interval())\n"
        )
    out += (
        f"yes = outcome.cast(pl.String) == {result['__wanted']!r}\n"
        f"counts = [(int(yes.filter(version == v).sum()), int((version == v).sum())) for v in {stored!r}]\n"
        "(x0, n0), (x1, n1) = counts\n"
    )
    if "chance" in result:
        return (
            out
            + "from lowcodeml import decide\n\nprint(decide.larger(decide.share_after(x1, n1), decide.share_after(x0, n0), 0.95))\n"
        )
    return out + (
        "from lowcodeml import shares\n\nprint(stats.chi2_contingency([[x0, n0 - x0], [x1, n1 - x1]], correction=False))\n"
        "print(shares.difference(x1, n1, x0, n0, 0.05))\n"
    )
