"""Statistical tests that lead with the size of an effect, and never switch method behind your back.

Every result has: the question, the method, what is estimated, how many rows were used and why others were
not, the estimate with a 95% interval, an effect size, the exact p-value, checks, and code to repeat it.
Calculations come from SciPy and statsmodels. Every test run in a project is written to tests.jsonl.
"""

from __future__ import annotations

import contextlib
import json
import math
import re
from collections.abc import Callable, Iterator
from contextvars import ContextVar

import numpy as np
import polars as pl
import scipy  # its parts load when they are first used

from . import data as tables
from . import portable as core
from . import ranks, renames
from .explore import doubts, filtered
from .portable import PipelineError
from .project import ACTOR, Store, file_lock, now

LEVEL = 0.95


# ---- shared helpers


def _rows(
    store: Store,
    table: str,
    columns: list[str],
    where: str | None,
    *,
    independent: bool = True,
    only: tuple[str, list[str]] | None = None,
):
    """The complete rows to test, how many were left out and why. `only` keeps some labels of one column."""
    lf, scope = filtered(store, table, where)
    schema = lf.collect_schema()
    unknown = [c for c in columns if c not in schema]
    if unknown:
        raise PipelineError(f"No column named {', '.join(unknown)}.", "column_missing")
    if only:
        column, labels = only
        lf = lf.filter(_label(column, schema[column]).is_in(labels))
        scope["groups"] = f"{column}: {', '.join(labels)}"
    roles = store.table_entry(table)["roles"]
    id_column = next((c for c, r in roles.items() if r == "id" and c in schema), None)
    checks = []
    for found, used_for in tables.found_columns(store, table).items():
        if found in columns and (again := [c for c in columns if c in used_for]):
            text = (
                f"'{found}' was worked out from {', '.join(again)}, so they go together by construction. The "
                "p-value says nothing here."
            )
            checks.append(_check("made from the same values", False, text))
    if independent:
        checks += _copied_check(store, table, columns, where)
        if id_column:
            repeats = (
                lf.select(pl.col(id_column).count() - pl.col(id_column).drop_nulls().n_unique())
                .collect()
                .item()
            )
            if repeats:
                raise PipelineError(
                    f"{repeats:,} rows repeat a value of '{id_column}', so rows are not independent. "
                    "Use a paired test, or a linear model with clusters.",
                    "dependent_rows",
                )
        for column in [c for c, r in roles.items() if r == "group" and c in schema]:
            checks.append(
                _check("independence", False, f"Rows sharing a '{column}' may be alike. Consider clusters.")
            )
    if text := doubts(lf, columns):
        checks.append(_check("codes and spellings", False, text))
    df = lf.select(list(dict.fromkeys(columns))).collect()
    used = df.drop_nulls()
    missing = {c: int(df[c].null_count()) for c in df.columns if df[c].null_count()}
    n = {
        "not_chosen": scope["total"] - df.height,  # rows of groups the user did not ask for
        "supplied": df.height,
        "used": used.height,
        "excluded": df.height - used.height,
        "missing_by_column": missing,
    }
    if n["excluded"] > 0.05 * max(df.height, 1):
        text = f"{n['excluded']:,} of {df.height:,} rows have missing values and are left out. That is fair only if they are missing at random."
        checks.append(_check("missing data", False, text))
    if used.height < 3:
        raise PipelineError(f"Only {used.height} complete rows are left, too few to test.", "empty")
    return used, n, checks, scope


def _numeric(df: pl.DataFrame, column: str) -> np.ndarray:
    if not (df[column].dtype.is_numeric() or df[column].dtype == pl.Boolean):
        raise PipelineError(f"'{column}' must be a number.")
    return df[column].cast(pl.Float64).to_numpy()


def _check(name: str, ok: bool, detail: str) -> dict:
    return {"check": name, "ok": bool(ok), "detail": detail}


def _finite(value: float) -> float | None:
    value = float(value)
    return value if math.isfinite(value) else None


def _groups(df: pl.DataFrame, value: str, group: str, only: list[str] | None) -> dict[str, np.ndarray]:
    text, numbers = df[group].cast(pl.String), _numeric(df, value)
    names = [str(g) for g in only] if only else sorted(text.unique().to_list())
    if len(names) > 20:
        raise PipelineError(f"'{group}' has {len(names)} values. Choose at most 20 groups.")
    out = {g: numbers[(text == g).to_numpy()] for g in names}
    small = [g for g, v in out.items() if len(v) < 2]
    if small:
        raise PipelineError(f"Group(s) with fewer than 2 values: {', '.join(small)}.")
    if len(out) < 2:
        raise PipelineError(f"'{group}' has only one value, so there is nothing to compare.")
    return out


def _copied_check(store: Store, table: str, columns: list[str], where: str | None) -> list[dict]:
    """One lab result that "Combine tables" wrote to every second of its product is one answer, not thousands."""
    lf, _ = filtered(store, table, where)
    there = lf.collect_schema().names()
    for link in renames.copied(store, table):
        copied = [c for c in columns if c in link["columns"]]
        if not copied:
            continue
        what = pl.struct([c for c in link["by"] if c in there] + copied)
        rows, different = (
            lf.drop_nulls(columns)
            .select(pl.len(), what.n_unique().alias("different"))
            .collect(engine="streaming")
            .row(0)
        )
        if rows and different < 0.95 * rows:
            one = len(copied) == 1
            text = (
                f"{' and '.join(copied)} {'was' if one else 'were'} copied from {link['table']} to many rows: "
                f"{rows:,} rows hold about {different:,} different results. The test counts each row as a separate "
                f"answer, so its p-value is far too small. Test {link['table']} itself, with a summary of the other "
                "table for each of its rows."
            )
            return [_check("repeated values", False, text)]
    return []


def _repeated_check(
    store: Store, table: str, columns: list[str], where: str | None, *, several: bool = False
) -> list[dict]:
    """Several rows about one order, video or person are not separate answers, and a test counts them as such. Worst is
    a number that belongs to the order and is the same in every line of it. `columns` are those of the test. With `several` tests at once it is not said which number
    is the same."""
    lf, _ = filtered(store, table, where)
    roles = store.table_entry(table)["roles"]
    # A column with the role id or group has been looked at before.
    keys = [
        c
        for c in lf.collect_schema()
        if tables.names_things(c) and c not in columns and roles.get(c) not in ("id", "group")
    ][:4]
    worst: tuple[float, list[dict]] = (1.0, [])
    for key in keys:
        seen = lf.select(key, *dict.fromkeys(columns)).drop_nulls().group_by(key)
        same = (pl.col(columns[0]).min() == pl.col(columns[0]).max()).alias("__same")
        found = (
            seen.agg(pl.len().alias("__rows"), same)
            .select(pl.len().alias("keys"), pl.col("__rows").sum().alias("rows"), pl.col("__same").all())
            .collect(engine="streaming")
            .row(0, named=True)
        )
        rows, different = found["rows"] or 0, found["keys"]
        if not different or different >= 0.95 * rows:
            continue
        few = f"{rows:,} rows have only {different:,} different values of {key}"
        if found["__same"] and not several:
            text = (
                f"{columns[0]} is the same in all rows with one {key}, and {few}. The test counts them as {rows:,} "
                f"separate answers, so its p-value is too small. Test a table with one row per {key} instead."
            )
            return [_check("repeated values", False, text)]
        # Few values that come back all the time, such as category_id, are labels and not things with several rows.
        if different >= max(20, 0.01 * rows) and different / rows < worst[0]:
            text = (
                f"{few}. Rows with the same {key} are often alike, and the test counts each of them as a separate "
                f"answer, so its p-value can be far too small. Test a table with one row per {key} instead."
            )
            worst = different / rows, [_check("repeated rows", False, text)]
    return worst[1]


def _range_of_mean(values: np.ndarray) -> dict:
    """The 95% range of an average, as the chart of averages has it: t times SD divided by the root of the rows."""
    n, mean = len(values), float(values.mean())
    if n < 2:
        return {"low": None, "high": None}
    reach = float(scipy.stats.t.ppf(0.975, n - 1) * values.std(ddof=1) / math.sqrt(n))
    return {"low": mean - reach, "high": mean + reach}


def _describe(values: np.ndarray) -> dict:
    return {
        "n": len(values),
        "mean": float(values.mean()),
        "sd": float(values.std(ddof=1)),
        **_range_of_mean(values),
        "median": float(np.median(values)),
    }


def _shape_checks(groups: dict[str, np.ndarray], method: str = "mean") -> list[dict]:
    out = []
    small = [f"{g} ({len(v)})" for g, v in groups.items() if len(v) < 15]
    if small:
        out.append(
            _check(
                "group size",
                False,
                f"With few values the p-value and the interval are rough: {', '.join(small)}."
                if method == "rank"
                else f"With few values the method relies on them being roughly normal: {', '.join(small)}.",
            )
        )
    skewed = [
        g for g, v in groups.items() if v.std() > 0 and abs(scipy.stats.skew(v)) > 2 and method != "rank"
    ]
    advice = "The rank test compares ranks instead of averages."
    if len(groups) > 2:
        advice = "A few large values can decide the averages. Compare typical values by rank"
        # Only amounts above zero have a logarithm.
        above = all(v.min() > 0 for v in groups.values())
        advice += ", or make a column with the logarithm." if above else "."
    if skewed:
        out.append(
            _check(
                "skew",
                False,
                f"The values are strongly skewed in {' and '.join(skewed)}. {advice}",
            )
        )
    flat = [g for g, v in groups.items() if v.std() == 0]
    if flat:
        out.append(_check("no variation", False, f"All values are identical in: {', '.join(flat)}."))
    return out or [_check("shape", True, "No small or strongly skewed groups.")]


def _quantile_plot(values: np.ndarray, points: int = 200) -> dict:
    (theory, actual), _ = scipy.stats.probplot((values - values.mean()) / (values.std() or 1.0))
    keep = np.unique(np.linspace(0, len(theory) - 1, min(points, len(theory))).astype(int))
    return {"expected": theory[keep].tolist(), "observed": actual[keep].tolist()}


def mean_difference(a: np.ndarray, b: np.ndarray) -> dict:
    """Welch's comparison of two means: a minus b."""
    difference = float(a.mean() - b.mean())
    if a.std() == 0 and b.std() == 0:
        return {
            "estimate": difference,
            "interval": [difference, difference],
            "statistic": None,
            "df": None,
            "p": None,
        }
    result = scipy.stats.ttest_ind(a, b, equal_var=False)
    interval = result.confidence_interval(LEVEL)
    return {
        "estimate": difference,
        "interval": [float(interval.low), float(interval.high)],
        "statistic": float(result.statistic),
        "df": float(result.df),
        "p": float(result.pvalue),
    }


def _hedges(a: np.ndarray, b: np.ndarray) -> dict:
    n1, n2 = len(a), len(b)
    pooled = math.sqrt(((n1 - 1) * a.var(ddof=1) + (n2 - 1) * b.var(ddof=1)) / (n1 + n2 - 2))
    if pooled == 0:
        return {"name": "Hedges' g", "value": None, "interval": None}
    g = (1 - 3 / (4 * (n1 + n2) - 9)) * (a.mean() - b.mean()) / pooled
    error = math.sqrt((n1 + n2) / (n1 * n2) + g * g / (2 * (n1 + n2)))
    return {
        "name": "Hedges' g",
        "value": float(g),
        "interval": [g - 1.96 * error, g + 1.96 * error],
        "approximate": True,
    }


def show(value: float) -> str:
    """A number for a sentence: four digits, but never 1.2e+04."""
    return f"{value:,.0f}" if abs(value) >= 1000 else f"{value:,.4g}"


def ranged(low: float, high: float, estimate: float, down: str, up: str, say: Callable = show) -> str:
    """The 95% range of 'how much less' or 'how much more', turned to the direction of the sentence. A range on both
    sides of zero says so in words, because a lone minus sign is easily read the wrong way round."""
    if low < 0 < high:
        return f"95% range: {say(-low)} {down} to {say(high)} {up}"
    first, last = (-high, -low) if estimate < 0 else (low, high)
    return f"95% range {say(first)} to {say(last)}"


def _label(name: str, dtype: pl.DataType) -> pl.Expr:
    column = pl.col(name)
    if dtype == pl.Boolean:
        return pl.when(column).then(pl.lit("yes")).when(~column).then(pl.lit("no")).alias(name)
    return column.cast(pl.String)


def words(column: pl.Series) -> pl.Series:
    """Labels as people read them: yes and no instead of true and false."""
    return column.to_frame().select(_label(column.name, column.dtype)).to_series()


def _verdict(interval: list[float] | None, smallest: float | None) -> str | None:
    """Compare the interval with the smallest effect that matters, chosen by the user beforehand."""
    if smallest is None or interval is None:
        return None
    low, high = interval
    if -smallest < low and high < smallest:
        return f"Any difference is smaller than {smallest:g}, the smallest one you said matters."
    if low >= smallest or high <= -smallest:
        return f"The difference is at least {smallest:g}, so it is large enough to matter to you."
    return f"Inconclusive: the range includes differences both smaller and larger than {smallest:g}."


def _pair_verdicts(pairs: list[dict], smallest: float | None) -> str | None:
    """The same comparison for every pair of three or more groups."""
    if smallest is None:
        return None
    for pair in pairs:
        pair["verdict"] = _verdict(pair["interval"], smallest)
    large = sum(pair["verdict"].startswith("The difference is at least") for pair in pairs)
    small = sum(pair["verdict"].startswith("Any difference is smaller") for pair in pairs)
    return (
        f"Of {len(pairs)} pairs of groups, {large} differ by at least {smallest:g}, {small} differ by less, "
        f"and {len(pairs) - large - small} are inconclusive."
    )


def _doubt(interval: list[float] | None, p: float | None, null: float = 0.0) -> str:
    """The closing sentence of a result that chance could explain."""
    if interval is not None and interval[0] <= null <= interval[1]:
        return " The range includes no difference, so this could be chance."
    return " The test does not rule out chance." if p is not None and p >= 1 - LEVEL else ""


def _p_text(p: float | None) -> str:
    return "p not defined" if p is None else "p < 0.0001" if p < 0.0001 else f"p = {p:.4f}"


def _load(store: Store, table: str, columns: list[str], where: str | None) -> str:
    """The first lines of the code that repeats a test. They read the rows that the answer used: with the fixes of
    the table, and without locked test rows."""
    lines = [
        "import lowcodeml",
        "import polars as pl",
        "from scipy import stats",
        "",
        "# Run this in the folder that holds the project. Without the app: save the table as a Parquet file and read it",
        "# with pl.read_parquet(). Such a file also holds the test rows, if some were set aside.",
        f"df = lowcodeml.open({store.path.name!r}).frame({table!r})",
    ]
    if where:
        lines += [
            "from lowcodeml.portable import filter_rows",
            "",
            f"df = filter_rows(df.lazy(), {where!r}).collect()",
        ]
    lines.append(f"df = df.select({list(dict.fromkeys(columns))!r}).drop_nulls()")
    return "\n".join(lines) + "\n"


def same_code(names: list[str]) -> str:
    """Code for what tells rows apart by one column, or by several together."""
    if len(names) == 1:
        return f"df[{names[0]!r}].cast(pl.String)"
    return f"df.select(pl.concat_str(pl.col({names!r}).cast(pl.String), separator=' | ')).to_series()"


def _as_stored(names: list[str], dtype: pl.DataType) -> list[str]:
    """The answers say yes and no where the table has true and false."""
    return [{"yes": "true", "no": "false"}.get(n, n) for n in names] if dtype == pl.Boolean else names


def _sides(value: str, group: str, names: list[str]) -> str:
    """Code for the values of each group, in the order of the answer."""
    return (
        f"group, value = pl.col({group!r}).cast(pl.String), pl.col({value!r}).cast(pl.Float64)\n"
        f"groups = [df.filter(group == name).select(value).to_series().to_numpy() for name in {names!r}]\n"
    )


# ---- tests


def compare_groups(
    store: Store,
    table: str,
    value: str,
    group: str,
    *,
    groups: list[str] | None = None,
    pair: str | list[str] | None = None,
    method: str = "mean",
    permutation: bool = False,
    one_row: str | None = None,
    smallest_effect: float | None = None,
    where: str | None = None,
    family: str = "",
) -> dict:
    """Is a number different between groups? `method="rank"` compares ranks instead of means.

    `pair` links two measurements of one case: a column, or several that name the case together.

    With `permutation` the p-values and ranges of the rank test come from shuffling the names of the groups, which is
    fairer below 10 rows per group. `one_row` (first, last or average) says what stands for each person when a column
    with the role group shows that several rows belong together.
    """
    if method not in ("mean", "rank"):
        raise PipelineError("method must be mean or rank.")
    if one_row not in (None, *ONE_ROW):
        raise PipelineError("one_row must be first, last or average.")
    if (permutation or one_row) and (pair or method != "rank"):
        what = "Shuffling" if permutation else "One row for each"
        raise PipelineError(f"{what} is for the comparison by rank, between different subjects.")
    pair = core.as_names(pair)
    person = _person(store, table, (value, group), where) if method == "rank" and not pair else None
    if one_row and not person:
        raise PipelineError(
            "No column of this table has the role group, so there is nothing to take one row of."
        )
    columns = [value, group, *pair, *([person] if person else [])]
    chosen = [str(g) for g in groups] if groups else None
    only = (group, chosen) if chosen else None
    df, n, checks, scope = _rows(store, table, columns, where, independent=not pair, only=only)
    stored = df[group].dtype
    df = df.with_columns(words(df[group]))
    repeated = person is not None and df.select(person, group).is_duplicated().any()
    if repeated and one_row:
        n["rows_of_same"] = df.height
        df = df.group_by(person, group, maintain_order=True).agg(ONE_ROW[one_row](pl.col(value)))
        n["used"] = df.height
        checks = [c for c in checks if c["check"] != "independence"]
        text = f"{n['rows_of_same']:,} rows became {df.height:,}: the {one_row} of each {person}."
        checks.append(_check("one row for each", True, text))
    if person and df.select(person, group).unique()[person].is_duplicated().any():
        text = (
            f"Some values of {person} are in more than one group, so the groups are not separate. If each has two "
            f"measurements, choose {person} under 'Measured on'."
        )
        checks.append(_check("separate groups", False, text))
    data = _groups(df, value, group, chosen)
    names = list(data)
    if pair:
        if len(names) != 2:
            raise PipelineError("A paired test compares exactly two groups.")
        a, b, lost = _matched(df, value, group, pair, names)
        data = dict(zip(names, (a, b), strict=True))
        n |= {"pairs": len(a), "used": 2 * len(a), "without_partner": n["used"] - 2 * len(a)}
        detail = f"{len(a):,} complete pairs; {lost:,} without a partner are left out."
        checks.append(_check("pairs", lost == 0, detail))
        result = _paired(a, b, names, method)
        # The method works on the differences, so their shape is what matters.
        shape = _shape_checks({"differences within pairs": a - b}, method)
        if result.get("unchanged"):
            text = f"{result['unchanged']:,} pairs show no difference and are left out, as this test does."
            shape.append(_check("pairs without a difference", True, text))
        if method == "rank" and not result["typical"] and len(a) > ranks.MOST_PAIRS:
            text = f"With more than {ranks.MOST_PAIRS:,} pairs only the middle difference is given, without a range."
            shape.append(_check("range", True, text))
    else:
        shape = _shape_checks(data, method)
        if method == "rank":
            result = _by_rank(data, permutation)
            shape += _rank_checks(data, result, permutation)
        else:
            result = _two_groups(data) if len(names) == 2 else _many_groups(data)
    if smallest_effect is not None and method == "rank":
        verdict = "The smallest difference that matters is about averages, so it does not apply to ranks."
    elif "pairs" in result:
        verdict = _pair_verdicts(result["pairs"], smallest_effect)
    else:
        verdict = _verdict(result["interval"], smallest_effect)
    if not pair:
        checks += _repeated_check(store, table, [value, group], where)
    sides = _sides(value, group, _as_stored(names, stored))
    if pair:
        sides = (
            f"group, value = pl.col({group!r}).cast(pl.String), pl.col({value!r}).cast(pl.Float64)\n"
            f"names = {_as_stored(names, stored)!r}\n"
            f"wide = df.group_by({pair!r}, maintain_order=True).agg(value.filter(group == n).alias(f'side {{i}}') "
            "for i, n in enumerate(names))\n"
            "wide = wide.filter((pl.col('side 0').list.len() == 1) & (pl.col('side 1').list.len() == 1))\n"
            "a, b = (wide[f'side {i}'].list.first().to_numpy() for i in (0, 1))\n"
        )
    if any(c["detail"].startswith(f"{value} is ") for c in checks if c["check"] == "codes and spellings"):
        shape = [c for c in shape if c["check"] != "skew"]  # the code is what makes the values look skewed
    if repeated and one_row:
        how = "mean" if one_row == "average" else one_row
        sides = (
            f"df = df.group_by({person!r}, {group!r}, maintain_order=True).agg(pl.col({value!r}).{how}())\n"
            + sides
        )
    result["code"] = _load(store, table, columns, where) + "\n" + sides + result["code"]
    if repeated and not one_row:
        _without_p(
            result,
            f"{df.height:,} rows belong to only {df[person].n_unique():,} different values of {person}",
        )
        result["choose_one_row"] = person
    result |= {
        "question": f"Is {value} different between values of {group}?",
        "n": n,
        "groups": [{"group": g, **_describe(v)} for g, v in data.items()],
        "checks": checks + shape,
        "verdict": verdict,
        "scope": scope,
    }
    if all(name in ("yes", "no") or not any(c.isalpha() for c in name) for name in names):
        # 'yes' or '1' says nothing on its own: "Survived = 1" does.
        for name in names:
            result["sentence"] = result["sentence"].replace(f"'{name}'", f"{group} = {name}")
    if method == "rank":
        from .charts import boxes_of

        result["boxes"] = boxes_of(data)
    variables = {"value": value, "group": group, "groups": chosen, "pair": ", ".join(pair), "where": where}
    variables |= {"permutation": permutation, "one_row": one_row}
    return _record(store, table, result, variables, family)


ONE_ROW: dict[str, Callable[[pl.Expr], pl.Expr]] = {
    "first": lambda c: c.first(),
    "last": lambda c: c.last(),
    "average": lambda c: c.mean(),
}


def _person(store: Store, table: str, used: tuple[str, str], where: str | None) -> str | None:
    """The column that says which rows belong together, by its role."""
    schema = filtered(store, table, where)[0].collect_schema()
    roles = store.table_entry(table)["roles"]
    return next((c for c, role in roles.items() if role == "group" and c in schema and c not in used), None)


def _two_groups(data: dict[str, np.ndarray]) -> dict:
    (first, a), (second, b) = data.items()
    values = np.concatenate([a - a.mean(), b - b.mean()])
    result = mean_difference(a, b)
    span = ranged(*result["interval"], result["estimate"], "less", "more")
    return {
        "method": "Welch's t-test (does not assume equal spread)",
        "estimand": f"Mean of '{first}' minus mean of '{second}'",
        **result,
        "null_value": 0.0,
        "effect": _hedges(a, b),
        "quantile_plot": _quantile_plot(values),
        "sentence": f"'{first}' averages {show(abs(result['estimate']))} {'more' if result['estimate'] >= 0 else 'less'} than '{second}' ({span}, {_p_text(result['p'])})."
        + _doubt(result["interval"], result["p"]),
        "code": "a, b = groups\nresult = stats.ttest_ind(a, b, equal_var=False)\nprint(result, result.confidence_interval())\n",
    }


def _chance(first: str, second: str, found: dict, adjusted: str = "") -> str:
    """Which group tends to have the larger values, with the range turned to the direction of the sentence."""
    chance, interval = found["estimate"], found["interval"]
    if chance < 0.5:
        first, second, chance = second, first, 1 - chance
        interval = interval and [1 - interval[1], 1 - interval[0]]
    span = f"95% range {interval[0]:.0%} to {interval[1]:.0%}, " if interval else ""
    if found["apart"]:
        p = f" ({adjusted}{_p_text(found['p'])})" if found["p"] is not None else ""
        return f"every value from '{first}' is larger than every one from '{second}'{p}"
    return (
        f"a value from '{first}' is larger than one from '{second}' {chance:.0%} of the time "
        f"({span}{adjusted}{_p_text(found['p'])})"
    )


def _by_rank(data: dict[str, np.ndarray], shuffle: bool) -> dict:
    """Two groups: Brunner-Munzel. More: Kruskal-Wallis, then Brunner-Munzel for each pair, with Bonferroni."""
    names, values = list(data), list(data.values())
    places = [(i, j) for i in range(len(names)) for j in range(i + 1, len(names))]
    if shuffle and sum(len(values[i]) + len(values[j]) for i, j in places) > ranks.MOST_SHUFFLED:
        raise PipelineError(
            "Shuffling is for small groups, and these have too many rows. Use the t distribution, which is right for "
            "groups of this size."
        )
    alpha, tests = 1 - LEVEL, len(places)
    found = [ranks.pair(values[i], values[j], alpha, tests=tests, shuffle=shuffle) for i, j in places]
    how = ", with shuffled groups" if shuffle else ""
    options = f"{alpha:.2f}, tests={tests}, shuffle={shuffle}"
    if tests == 1:
        (first, second), one = names, found[0]
        text = _chance(first, second, one)
        return {
            "method": f"Brunner-Munzel test{how}",
            "estimand": f"Chance that a random value from '{first}' is larger than one from '{second}' (ties count half)",
            **{k: one[k] for k in ("estimate", "interval", "statistic", "df", "p")},
            "null_value": 0.5,
            "effect": {
                "name": f"Chance that a value from '{first}' is larger",
                "value": one["estimate"],
                "interval": None,
            },
            "sentence": text[0].upper() + text[1:] + "." + _doubt(one["interval"], one["p"], 0.5),
            "code": "from lowcodeml import ranks\n\na, b = groups\nprint(stats.brunnermunzel(b, a))\n"
            f"print(ranks.pair(a, b, {options}))  # the p-value and the range\n",
        }
    whole = ranks.several(values, shuffle=shuffle)
    clear = whole["p"] < alpha

    def gap(k: int) -> float:
        i, j = places[k]
        return abs(float(np.median(values[i]) - np.median(values[j])))

    # Groups that do not overlap have no p-value from the t distribution, and nothing differs more clearly.
    top = min(
        range(tests),
        key=lambda k: (
            not found[k]["apart"],
            found[k]["p"] or 0.0,
            -abs(found[k]["estimate"] - 0.5),
            -gap(k),
        ),
    )
    i, j = places[top]
    return {
        "method": f"Kruskal-Wallis test, with Brunner-Munzel comparisons between pairs (Bonferroni){how}",
        "estimand": "Whether values come from the same distribution in all groups",
        "estimate": None,
        "interval": None,
        "statistic": whole["statistic"],
        "df": whole["df"],
        "p": whole["p"],
        "effect": {
            "name": "Epsilon squared (share of variation in ranks between groups)",
            "value": whole["size"],
            "interval": None,
        },
        "pairs": [
            {
                "first": names[i],
                "second": names[j],
                "chance": one["estimate"],
                "interval": one["interval"],
                "p": one["p"],
            }
            for (i, j), one in zip(places, found, strict=True)
        ],
        "sentence": f"{'The groups differ' if clear else 'No clear difference between the groups'} "
        f"({_p_text(whole['p'])}). The clearest {'difference' if clear else 'one'}: "
        f"{_chance(names[i], names[j], found[top], 'adjusted ')}. "
        f"The groups explain about {whole['size']:.1%} of the variation in ranks.",
        "code": "from itertools import combinations\n\nfrom lowcodeml import ranks\n\nprint(stats.kruskal(*groups))\n"
        + (f"print(ranks.several(groups, shuffle={shuffle}))\n" if shuffle else "")
        + "for a, b in combinations(groups, 2):  # p-values and ranges allow for all pairs\n"
        f"    print(ranks.pair(a, b, {options}))\n",
    }


def _rank_checks(data: dict[str, np.ndarray], result: dict, shuffle: bool) -> list[dict]:
    out, chances = [], [p["chance"] for p in result.get("pairs", [])] or [result["estimate"]]
    if apart := sum(c in (0.0, 1.0) for c in chances):
        which = "The groups do" if len(chances) == 1 else f"In {apart} of {len(chances)} pairs the groups do"
        lost = "a range" if shuffle else "a p-value or a range"
        text = f"{which} not overlap, so this test cannot give {lost}. Ranks cannot differ more clearly than this."
        out.append(_check("separation", False, text))
    if not shuffle and min(len(v) for v in data.values()) < ranks.FEW:
        text = f"A group has fewer than {ranks.FEW} rows. Shuffled groups give a fairer p-value then: choose them in the options."
        out.append(_check("few rows", False, text))
    if len(data) > 2:
        text = "This test compares whole distributions. Groups can differ in spread or shape and have the same middle value."
        out.append(_check("what differs", True, text))
    return out


def _without_p(result: dict, why: str) -> None:
    """Rows that belong together are not separate answers, so the figures stay and the certainty goes."""
    result["p"] = result["interval"] = None
    for pair in result.get("pairs", []):
        pair["p"] = pair["interval"] = None
    text = "There is no p-value yet"
    if "pairs" not in result:
        text = f"The chance that a value of the first group is larger is {result['estimate']:.0%}. {text}"
    result["sentence"] = f"{text}: {why}. Choose which row of each to use, in the options."


def _matched(df: pl.DataFrame, value: str, group: str, pair: list[str], names: list[str]):
    """The two values of every complete pair, and how many pair keys have only one side."""
    wide = df.with_columns(pl.col(group).cast(pl.String)).group_by(pair, maintain_order=True)
    sides = [
        wide.agg(pl.col(value).filter(pl.col(group) == g).cast(pl.Float64).alias(g)).with_columns(
            pl.col(g).list.len().alias(f"n{i}")
        )
        for i, g in enumerate(names)
    ]
    both = sides[0].join(sides[1], on=pair)
    if both.filter((pl.col("n0") > 1) | (pl.col("n1") > 1)).height:
        raise PipelineError(
            f"Some values of '{', '.join(pair)}' appear more than once in a group, so pairs are ambiguous."
        )
    matched = both.filter((pl.col("n0") == 1) & (pl.col("n1") == 1))
    lost = both.height - matched.height
    if matched.height < 3:
        raise PipelineError(f"Only {matched.height} complete pairs were found using '{', '.join(pair)}'.")
    a, b = (matched[g].list.first().to_numpy() for g in names)
    return a, b, lost


def _paired(a: np.ndarray, b: np.ndarray, names: list[str], method: str) -> dict:
    differences = a - b
    base = {
        "effect": {"name": "Cohen's dz", "value": None, "interval": None},
        "null_value": 0.0,
        "differences": _describe(differences),  # draw this against zero, not the two group averages
    }
    if differences.std() > 0:
        base["effect"]["value"] = float(differences.mean() / differences.std(ddof=1))
    if method == "rank":
        found = ranks.within_pairs(differences, 1 - LEVEL)
        middle, p, span = found["estimate"], found["p"], ""
        if found["interval"]:
            span = ranged(*found["interval"], middle, "lower", "higher") + ", "
        how = "".join(f", {k}={v!r}" for k, v in found["how"].items())
        which = "is typically" if found["typical"] else "is, for the middle pair,"
        # Equal differences can put an end of the range on zero while the test finds them unusual.
        return {
            **base,
            "method": "Wilcoxon signed-rank test, with the Hodges-Lehmann difference",
            "estimand": f"Typical '{names[0]}' minus '{names[1]}' within a pair",
            "estimate": middle,
            "interval": found["interval"],
            "statistic": found["statistic"],
            "df": None,
            "p": p,
            "unchanged": found["unchanged"],
            "typical": found["typical"],
            "sentence": (
                f"Within pairs, '{names[0]}' {which} {show(abs(middle))} {'higher' if middle >= 0 else 'lower'} than "
                f"'{names[1]}' ({span}{_p_text(p)})." + _doubt(None, p)
            ),
            "code": f"from lowcodeml import ranks\n\nprint(stats.wilcoxon(a, b{how}))\n"
            f"print(ranks.within_pairs(a - b, {1 - LEVEL:.2f}))  # the typical difference and its range\n",
        }
    result = scipy.stats.ttest_rel(a, b)
    interval = result.confidence_interval(LEVEL)
    mean = float(differences.mean())
    span = ranged(float(interval.low), float(interval.high), mean, "lower", "higher")
    return {
        **base,
        "method": "Paired t-test",
        "estimand": f"Mean of '{names[0]}' minus '{names[1]}' within pairs",
        "estimate": mean,
        "interval": [float(interval.low), float(interval.high)],
        "statistic": _finite(result.statistic),
        "df": float(result.df),
        "p": _finite(result.pvalue),
        "quantile_plot": _quantile_plot(differences),
        "sentence": f"Within pairs, '{names[0]}' is {show(abs(mean))} {'higher' if mean >= 0 else 'lower'} than '{names[1]}' on average ({span}, {_p_text(_finite(result.pvalue))})."
        + _doubt([float(interval.low), float(interval.high)], _finite(result.pvalue)),
        "code": "result = stats.ttest_rel(a, b)\nprint(result, result.confidence_interval())\n",
    }


def _many_groups(data: dict[str, np.ndarray]) -> dict:
    from statsmodels.stats.oneway import anova_oneway

    values = list(data.values())
    if any(v.std() == 0 for v in values):
        raise PipelineError(
            "A group has identical values only, so Welch's ANOVA is not defined. Leave that group out."
        )
    result = anova_oneway(values, use_var="unequal")
    f, (df1, df2), p = float(result.statistic), result.df, float(result.pvalue)
    total = sum(len(v) for v in values)
    # Welch's F weighs the groups by their spread, so the share of variation needs the plain sums of squares.
    middle = float(np.concatenate(values).mean())
    between = sum(len(v) * (float(v.mean()) - middle) ** 2 for v in values)
    within = sum(float(((v - v.mean()) ** 2).sum()) for v in values)
    noise = within / (total - len(values))
    omega = max(0.0, (between - (len(values) - 1) * noise) / (between + within + noise))
    names, table = list(data), []
    for i, j, difference, reach, p_pair in _games_howell(values):
        table.append(
            {
                "first": names[i],
                "second": names[j],
                "difference": difference,
                "interval": [difference - reach, difference + reach],
                "p": p_pair,
            }
        )
    return {
        "method": "Welch's ANOVA, with Games-Howell comparisons between pairs",
        "estimand": "Whether all group means are equal",
        "estimate": None,
        "interval": None,
        "statistic": f,
        "df": [float(df1), float(df2)],
        "p": p,
        "effect": {
            "name": "Omega squared (share of variation between groups)",
            "value": omega,
            "interval": None,
        },
        "pairs": table,
        "quantile_plot": _quantile_plot(np.concatenate([v - v.mean() for v in values])),
        "sentence": _groups_sentence(table, p, omega),
        "code": "print(stats.f_oneway(*groups, equal_var=False))\nprint(stats.tukey_hsd(*groups, equal_var=False))\n",
    }


def _groups_sentence(pairs: list[dict], p: float, omega: float) -> str:
    """The pair that differs most clearly comes first: that is what somebody looks for."""
    top = min(pairs, key=lambda pair: pair["p"])
    size, clear = top["difference"], p < 1 - LEVEL
    span = ranged(*top["interval"], size, "less", "more")
    text = (
        f"{'The groups differ' if clear else 'No clear difference between the groups'} ({_p_text(p)}). The clearest "
        f"{'difference' if clear else 'one'}: '{top['first']}' averages {show(abs(size))} "
        f"{'more' if size >= 0 else 'less'} than '{top['second']}' ({span}, adjusted {_p_text(top['p'])}). "
        f"The groups explain about {omega:.1%} of the variation."
    )
    return text


def _games_howell(values: list[np.ndarray]) -> list[tuple[int, int, float, float, float]]:
    """For each pair of groups: their places, the difference, how far its interval reaches, and the p-value.

    The numbers are those of `scipy.stats.tukey_hsd(equal_var=False)`. That works each pair out twice, and each
    group against itself, and one interval takes it a fifth of a second."""
    first, second = np.triu_indices(len(values), 1)
    means = np.array([np.mean(v) for v in values])
    counts = np.array([len(v) for v in values])
    noise = np.array([np.var(v, ddof=1) for v in values]) / counts
    a, b = noise[first], noise[second]
    error = np.sqrt(a + b) / 2**0.5
    df = (a + b) ** 2 / (a**2 / (counts[first] - 1) + b**2 / (counts[second] - 1))
    differences, spread = means[first] - means[second], scipy.stats.studentized_range
    p = spread.sf(np.abs(differences) / error, len(values), df)
    reach = spread.ppf(LEVEL, len(values), df) * error
    columns = (first, second, differences, reach, p)
    return list(zip(*(c.tolist() for c in columns), strict=True))


def cramers_v(chi2: float, observed: np.ndarray) -> float | None:
    """Bias-corrected Cramér's V of a table of counts, from its chi-squared statistic."""
    total, (r, k) = observed.sum(), observed.shape
    phi = max(0.0, chi2 / total - (k - 1) * (r - 1) / (total - 1))
    size = min(k - (k - 1) ** 2 / (total - 1), r - (r - 1) ** 2 / (total - 1)) - 1
    return math.sqrt(phi / size) if size > 0 else None


def relate_categories(
    store: Store, table: str, first: str, second: str, *, where: str | None = None, family: str = ""
) -> dict:
    """Do two sets of labels go together?"""
    df, n, checks, scope = _rows(store, table, [first, second], where)
    checks += _repeated_check(store, table, [first, second], where)
    text = pl.DataFrame({"r": words(df[first]), "c": words(df[second])})
    rows, columns = sorted(text["r"].unique().to_list()), sorted(text["c"].unique().to_list())
    if min(len(rows), len(columns)) < 2:
        raise PipelineError("Each column needs at least two different values.")
    if len(rows) * len(columns) > 400:
        raise PipelineError(
            f"{len(rows)} by {len(columns)} values make too large a table. Group the labels first."
        )
    counts = dict(((r, c), k) for r, c, k in text.group_by("r", "c").len().iter_rows())
    observed = np.array([[counts.get((r, c), 0) for c in columns] for r in rows])
    chi2, _, _, expected = scipy.stats.chi2_contingency(observed, correction=False)
    total = observed.sum()
    effect = {
        "name": "Cramér's V (bias-corrected, 0 to 1)",
        "value": cramers_v(chi2, observed),
        "interval": None,
    }
    sparse = float((expected < 5).mean())
    result = {
        "question": f"Do {first} and {second} go together?",
        "estimand": "Whether the share of each label is the same in every row group",
        "estimate": None,
        "interval": None,
        **label_test(observed),
        "effect": effect,
    }
    if observed.shape == (2, 2):
        from statsmodels.stats.contingency_tables import Table2x2
        from statsmodels.stats.proportion import confint_proportions_2indep

        (a, b), (c, d) = observed
        difference = float(b / (a + b) - d / (c + d))
        low, high = confint_proportions_2indep(b, a + b, d, c + d, method="newcomb", compare="diff")
        result |= {
            "estimand": f"Share of '{columns[1]}' in '{rows[0]}' minus the share in '{rows[1]}'",
            "estimate": difference,
            "interval": [float(low), float(high)],
            "null_value": 0.0,
        }
        if (observed > 0).all():
            odds = Table2x2(observed[:, ::-1])
            low, high = odds.oddsratio_confint()
            result["effect"] = {
                "name": "Odds ratio",
                "value": float(odds.oddsratio),
                "interval": [float(low), float(high)],
            }
    fisher = result["method"].startswith("Fisher")
    advice = "so Fisher's exact test was used" if fisher else "up to 20% is usual"
    detail = f"{sparse:.0%} of cells expect fewer than 5 rows{',' if fisher else ';'} {advice}."
    checks.append(_check("expected counts", fisher or sparse <= 0.2, detail))
    call = "fisher_exact({})" if fisher else "chi2_contingency({}, correction=False)"
    call = call.format(f"table.drop({first!r}).to_numpy()")
    residual = (observed - expected) / np.sqrt(
        expected * (1 - expected.sum(1, keepdims=True) / total) * (1 - expected.sum(0, keepdims=True) / total)
    )
    result |= {
        "n": n,
        "checks": checks,
        "scope": scope,
        "table": {
            "rows": rows,
            "columns": columns,
            "counts": observed.tolist(),
            "standardized_residuals": np.round(residual, 2).tolist(),
        },
        "sentence": _category_sentence(result, rows, columns),
        "code": _load(store, table, [first, second], where)
        + f"\ntable = df.group_by({first!r}, {second!r}).len().pivot({second!r}, index={first!r}, values='len').fill_null(0)\nprint(stats.{call})\n",
    }
    return _record(store, table, result, {"first": first, "second": second, "where": where}, family)


def label_test(observed: np.ndarray) -> dict:
    """Whether two sets of labels go together: chi-squared, or Fisher's exact test for a 2 by 2 table with a cell that
    expects fewer than 5 rows."""
    chi2, p, df, expected = scipy.stats.chi2_contingency(observed, correction=False)
    if observed.shape == (2, 2) and (expected < 5).any():
        p = scipy.stats.fisher_exact(observed).pvalue
        return {"method": "Fisher's exact test", "statistic": None, "df": None, "p": float(p)}
    return {"method": "Pearson chi-squared test", "statistic": float(chi2), "df": int(df), "p": float(p)}


def _category_sentence(result: dict, rows: list[str], columns: list[str]) -> str:
    if result["estimate"] is not None:
        span = ranged(*result["interval"], result["estimate"], "less", "more", lambda v: f"{100 * v:.1f}")
        text = f"'{columns[1]}' is {abs(100 * result['estimate']):.1f} points {'more' if result['estimate'] >= 0 else 'less'} common in '{rows[0]}' than in '{rows[1]}' ({span}, {_p_text(result['p'])})."
        return text + _doubt(result["interval"], result["p"])
    value = result["effect"]["value"]
    if value is None:
        return f"The strength cannot be measured on so few rows ({_p_text(result['p'])})."
    text = f"The association is {value:.2f} on a scale from 0 to 1 ({_p_text(result['p'])})."
    return text + _doubt(None, result["p"])


def relate_numbers(
    store: Store,
    table: str,
    first: str,
    second: str,
    *,
    method: str = "pearson",
    where: str | None = None,
    family: str = "",
) -> dict:
    """Do two numbers move together? pearson: straight line; spearman and kendall: any steady rise or fall."""
    df, n, checks, scope = _rows(store, table, [first, second], where)
    checks += _repeated_check(store, table, [first, second], where)
    a, b = _numeric(df, first), _numeric(df, second)
    if a.std() == 0 or b.std() == 0:
        raise PipelineError("One of the columns never changes, so a correlation is not defined.")
    if method not in ("pearson", "spearman", "kendall"):
        raise PipelineError("method must be pearson, spearman or kendall.")
    result = {
        "pearson": scipy.stats.pearsonr,
        "spearman": scipy.stats.spearmanr,
        "kendall": scipy.stats.kendalltau,
    }[method](a, b)
    r, p, count = float(result.statistic), float(result.pvalue), len(a)
    interval = None
    if count > 4 and abs(r) < 1:
        spread = {
            "pearson": 1 / (count - 3),
            "spearman": (1 + r * r / 2) / (count - 3),
            "kendall": 0.437 / (count - 4),
        }[method]
        middle, margin = math.atanh(r), 1.959964 * math.sqrt(spread)
        interval = [math.tanh(middle - margin), math.tanh(middle + margin)]
    if method == "pearson":
        gap = abs(float(scipy.stats.spearmanr(a, b).statistic)) - abs(r)
        checks.append(
            _check(
                "straight line",
                gap < 0.1,
                "Ranks and values agree."
                if gap < 0.1
                else "Ranks agree much better than values: the relation is curved or has outliers. Look at the plot.",
            )
        )
    shown = f"95% range {interval[0]:.2f} to {interval[1]:.2f}, " if interval else ""
    if interval[0] <= 0 <= interval[1] if interval else p >= 1 - LEVEL:
        doubt = "the range includes zero" if interval else "the test does not rule out chance"
        sentence = f"No clear link: the correlation is {r:.2f} ({shown}{_p_text(p)}), and {doubt}."
    else:
        direction = "rise together" if r > 0 else "move in opposite directions"
        sentence = (
            f"They {direction}: {r:.2f} ({shown}{_p_text(p)}). This does not show that one causes the other."
        )
    out = {
        "question": f"Do {first} and {second} move together?",
        "method": {
            "pearson": "Pearson correlation",
            "spearman": "Spearman rank correlation",
            "kendall": "Kendall's tau-b",
        }[method],
        "estimand": "Correlation, from -1 to 1",
        "estimate": r,
        "interval": interval,
        "null_value": 0.0,
        "statistic": None,
        "df": count - 2 if method == "pearson" else None,
        "p": p,
        "effect": {"name": "Shared variation (r squared)", "value": r * r, "interval": None}
        if method == "pearson"
        else None,
        "n": n,
        "checks": checks,
        "scope": scope,
        "sentence": sentence,
        "code": _load(store, table, [first, second], where)
        + f"\nprint(stats.{ {'pearson': 'pearsonr', 'spearman': 'spearmanr', 'kendall': 'kendalltau'}[method] }(df[{first!r}].cast(pl.Float64), df[{second!r}].cast(pl.Float64)))\n",
    }
    return _record(store, table, out, {"first": first, "second": second, "where": where}, family)


def factor_matrix(
    df: pl.DataFrame, factors: list[str], references: dict[str, str] | None = None
) -> tuple[list[str], np.ndarray, dict[str, str]]:
    """The factors as columns of numbers: one for a number, and one for each label except the one that the others are
    compared with. Also the names of the columns, and those labels."""
    given = dict(references or {})
    if unknown := [f for f in given if f not in factors]:
        raise PipelineError(
            f"'{unknown[0]}' is not a factor here, so nothing can be compared with its labels."
        )
    terms, matrix, compared = [], [], {}
    for f in factors:
        column = df[f]
        if core._is_numeric(column.dtype):
            if f in given:
                raise PipelineError(f"'{f}' is a number, so it has no label to compare with.")
            terms.append(f)
            matrix.append(core._as_float(column))
            continue
        levels = (
            column.cast(pl.String)
            .value_counts(sort=True)
            .sort(["count", f], descending=[True, False])[f]
            .to_list()
        )
        if len(levels) > 30:
            raise PipelineError(f"'{f}' has {len(levels)} labels; use at most 30.")
        if len(levels) < 2:
            raise PipelineError(
                f"'{f}' has the same value in all of these rows, so it cannot make a difference."
            )
        base = given.get(f) or usual_reference(levels)
        if base not in levels:
            raise PipelineError(f"'{f}' has no label '{base}' in these rows.")
        compared[f] = base
        for level in [v for v in levels if v != base]:
            terms.append(f"{f} = {level}")
            matrix.append((column.cast(pl.String) == level).cast(pl.Float64).to_numpy())
    return terms, np.column_stack(matrix), compared


def regression(
    store: Store,
    table: str,
    outcome: str,
    factors: list[str],
    *,
    cluster: str | list[str] | None = None,
    references: dict[str, str] | None = None,
    where: str | None = None,
    family: str = "",
) -> dict:
    """Effect of each factor with the others held equal. Yes/no outcomes use logistic regression.

    Every label is compared with one label of its factor. `references` names it, {factor: label}. Otherwise it is
    placebo, control, none or no, if there is one, and the most common label if not. Rows that share their value in
    `cluster`, a column or several together, may be alike.
    """
    import statsmodels.api as sm

    if not factors or outcome in factors:
        raise PipelineError("Choose at least one factor, different from the outcome.")
    cluster = core.as_names(cluster)
    names = [outcome, *factors, *cluster]
    df, n, checks, scope = _rows(store, table, names, where, independent=not cluster)
    checks += _code_checks(df, factors)
    if not cluster:
        checks += _repeated_check(store, table, [outcome, *factors], where)
    stored = df.schema
    if stored[outcome] == pl.Boolean:
        df = df.with_columns(words(df[outcome]))
    values = sorted(df[outcome].cast(pl.String).unique().to_list())
    yes_no = len(values) == 2
    y = (
        (df[outcome].cast(pl.String) == values[1]).cast(pl.Float64).to_numpy()
        if yes_no
        else _numeric(df, outcome)
    )
    terms, x, compared = factor_matrix(df, factors, references)
    terms, x = ["(intercept)", *terms], np.column_stack([np.ones(df.height), x])
    rank = np.linalg.matrix_rank(x)
    if rank < x.shape[1]:
        raise PipelineError(
            "Some factors repeat each other exactly, so their effects cannot be separated. Remove one.",
            "collinear",
        )
    if len(y) <= x.shape[1] + 1:
        raise PipelineError(f"{len(y)} rows are too few for {x.shape[1]} terms.")
    covariance = (
        {
            "cov_type": "cluster",
            "cov_kwds": {"groups": np.unique(core.alike(df, cluster).to_numpy(), return_inverse=True)[1]},
        }
        if cluster
        else {}
    )
    if cluster:
        count = core.alike(df, cluster).n_unique()
        checks.append(
            _check("clusters", count >= 30, f"{count} clusters; below about 30 the intervals are too narrow.")
        )
    if yes_no:
        fit, extra = _logistic(sm, y, x, terms, covariance, values, checks)
    else:
        fit = sm.OLS(y, x).fit(**(covariance or {"cov_type": "HC3"}), use_t=True)
        extra = _linear_extras(fit, x, terms, checks)
    bounds, table_rows = fit.conf_int(), []
    for i, term in enumerate(terms):
        row = {
            "term": term,
            "estimate": float(fit.params[i]),
            "se": float(fit.bse[i]),
            "interval": bounds[i].tolist(),
            "p": _finite(fit.pvalues[i]),
        }
        if yes_no:
            row |= {"odds_ratio": float(np.exp(fit.params[i])), "odds_interval": np.exp(bounds[i]).tolist()}
        table_rows.append(row)
    answer = _as_stored(values[1:], stored[outcome])[0] if yes_no else None
    spread = "clustered" if cluster else "maximum likelihood" if yes_no else "robust (HC3)"
    result = {
        "question": f"How does each factor go with {outcome}, holding the others equal?",
        "method": f"{'Logistic' if yes_no else 'Linear'} regression, {spread} standard errors",
        "estimand": f"Change in the log-odds of '{values[1]}'"
        if yes_no
        else f"Change in the mean of {outcome} per unit of each factor",
        "estimate": None,
        "interval": None,
        "p": None,
        "terms": table_rows,
        "references": compared,
        "n": n,
        "scope": scope,
        "checks": checks,
        "sentence": "Each row shows one factor with the others held equal."
        + (f" Compared with: {', '.join(f'{f} = {v}' for f, v in compared.items())}." if compared else "")
        + " These are associations, not proof of cause.",
        "code": _regression_code(store, table, stored, outcome, factors, cluster, where, compared, answer),
        **extra,
    }
    return _record(
        store,
        table,
        result,
        {"outcome": outcome, "factors": factors, "cluster": ", ".join(cluster), "where": where},
        family,
    )


_REFERENCES = ("placebo", "control", "none", "no")


def usual_reference(levels: list[str]) -> str:
    """What the others are compared with, when nobody chose. `levels` has the most common one first."""
    plain = {level.strip().lower(): level for level in reversed(levels)}
    return next((plain[name] for name in _REFERENCES if name in plain), levels[0])


_CODES = re.compile(r"(cd|code|type|cat|group)$", re.IGNORECASE)


def _code_checks(df: pl.DataFrame, factors: list[str]) -> list[dict]:
    """A code such as RACE_CD, 1 to 6, is easily taken for an amount."""
    out = []
    for f in factors:
        if df[f].dtype.is_integer() and _CODES.search(f) and 3 <= df[f].n_unique() <= 12:
            low, high = df[f].min(), df[f].max()
            text = (
                f"{f} is used as an amount, so the step from {low} to {high} counts as {high - low} times the step of "
                f"one. If its numbers are only labels, set its type to category on the Data page."
            )
            out.append(_check("a code used as a number", False, text))
    return out


def _linear_extras(fit, x: np.ndarray, terms: list[str], checks: list[dict]) -> dict:
    from statsmodels.stats.outliers_influence import variance_inflation_factor

    if x.shape[1] > 2:
        inflation = {t: float(variance_inflation_factor(x, i)) for i, t in enumerate(terms) if i}
        worst = max(inflation, key=inflation.get)
        checks.append(
            _check(
                "overlap between factors",
                inflation[worst] < 10,
                f"Largest variance inflation: {inflation[worst]:.1f} ({worst}).",
            )
        )
    influence = fit.get_influence().cooks_distance[0]
    top = int(np.nanargmax(influence))
    checks.append(
        _check("influential rows", influence[top] < 1, f"Largest Cook's distance: {influence[top]:.2g}.")
    )
    keep = np.unique(np.linspace(0, len(fit.resid) - 1, min(1000, len(fit.resid))).astype(int))
    return {
        "r_squared": float(fit.rsquared),
        "adjusted_r_squared": float(fit.rsquared_adj),
        "df": float(fit.df_resid),
        "residuals": {"predicted": fit.fittedvalues[keep].tolist(), "residual": fit.resid[keep].tolist()},
        "quantile_plot": _quantile_plot(np.asarray(fit.resid)),
    }


def _logistic(sm, y, x, terms, covariance, values, checks):
    import warnings

    from statsmodels.tools.sm_exceptions import PerfectSeparationError, PerfectSeparationWarning

    message = "A factor separates the two outcomes perfectly, so its effect cannot be estimated. Remove or regroup it."
    # Newton's method overflows on badly scaled columns, so fit on scaled ones and scale back.
    scale = np.where(x.std(axis=0) > 0, x.std(axis=0), 1.0)
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", PerfectSeparationWarning)
            start = sm.Logit(y, x / scale).fit(disp=0, maxiter=200).params / scale
            fit = sm.Logit(y, x).fit(start_params=start, disp=0, maxiter=200, **covariance)
    except (PerfectSeparationError, PerfectSeparationWarning, np.linalg.LinAlgError) as error:
        raise PipelineError(message, "separation") from error
    if not np.isfinite(fit.bse).all() or np.abs(fit.params[1:] * scale[1:]).max(initial=0) > 15:
        raise PipelineError(message, "separation")
    events = int(min(y.sum(), len(y) - y.sum()))
    per_term = events / max(x.shape[1] - 1, 1)
    checks.append(
        _check(
            "events per factor",
            per_term >= 10,
            f"{per_term:.0f} of the rarer outcome per term; 10 or more is usual.",
        )
    )
    margins = fit.get_margeff().margeff
    effects = [
        {"term": t, "average_change_in_probability": float(m)}
        for t, m in zip(terms[1:], margins, strict=True)
    ]
    return fit, {"positive": values[1], "pseudo_r_squared": float(fit.prsquared), "marginal_effects": effects}


def _regression_code(
    store: Store,
    table: str,
    schema: pl.Schema,
    outcome: str,
    factors: list[str],
    cluster: list[str],
    where: str | None,
    references: dict[str, str],
    answer: str | None,
) -> str:
    """`answer` is the one whose chance is modelled, when the outcome has two."""

    def quoted(name: str) -> str:
        return f"Q({name!r})"

    lines = []
    for c in factors:
        if schema[c].is_temporal():  # the app counts in days
            lines.append(f"df = df.with_columns(pl.col({c!r}).cast(pl.Datetime('us')).dt.epoch('s') / 86400)")
        elif schema[c] == pl.Boolean:
            lines.append(f"df = df.with_columns(pl.col({c!r}).cast(pl.Float64))")
        elif c in references:
            lines.append(f"df = df.with_columns(pl.col({c!r}).cast(pl.String))")
    terms = [
        f"C({quoted(f)}, Treatment(reference={references[f]!r}))" if f in references else quoted(f)
        for f in factors
    ]
    left = quoted(outcome)
    if answer is not None:
        word = f"pl.col({outcome!r}).cast(pl.String)"
        lines.append(f"df = df.with_columns(({word} == {answer!r}).cast(pl.Int8).alias({outcome!r}))")
    fit = "fit()" if answer is not None else 'fit(cov_type="HC3", use_t=True)'
    if cluster:
        lines.append(f"clusters = {same_code(cluster)}.rank('dense').to_numpy()")
        fit = f'fit(cov_type="cluster", cov_kwds={{"groups": clusters}}, use_t={answer is None})'
    names = list(dict.fromkeys([outcome, *factors]))
    head = _load(store, table, [outcome, *factors, *cluster], where)
    head = head.replace(
        "from scipy import stats\n", "import pandas as pd\nimport statsmodels.formula.api as smf\n"
    )
    return (
        head
        + "\n".join([*lines, f"data = pd.DataFrame(df.select({names!r}).to_dict(as_series=False))", ""])
        + f"formula = {f'{left} ~ ' + ' + '.join(terms)!r}\n"
        + f"model = smf.{'ols' if answer is None else 'logit'}(formula, data).{fit}\nprint(model.summary())\n"
    )


# ---- the record of every test


# Tests of results that are made ready beside the project, for as long as they are not in it.
_WAITING: ContextVar[list[dict] | None] = ContextVar("tests_waiting", default=None)


@contextlib.contextmanager
def tests_waiting() -> Iterator[list[dict]]:
    """Keep the tests that are run now out of the log. `log_waiting` writes them when their results are in place."""
    waiting: list[dict] = []
    before = _WAITING.set(waiting)
    try:
        yield waiting
    finally:
        _WAITING.reset(before)


def log_waiting(store: Store, waiting: list[dict]) -> None:
    with file_lock(store.path / ".tests.lock"):
        earlier = _entries(store)
        last = earlier[-1]["number"] if earlier else 0
        for number, entry in enumerate(waiting, last + 1):
            _write_entry(store, {**entry, "number": number})


def _write_entry(store: Store, entry: dict) -> None:
    path = store.path / "tests.jsonl"
    torn = path.exists() and not path.read_bytes().endswith(b"\n")
    with open(path, "a", encoding="utf-8", newline="\n") as handle:
        handle.write(("\n" if torn else "") + json.dumps(entry, ensure_ascii=False) + "\n")


def _entries(store: Store) -> list[dict]:
    """The log, with exact repeats of an earlier test marked. A line cut off by a crash is skipped."""
    path, entries, seen = store.path / "tests.jsonl", [], {}
    lines = path.read_text(encoding="utf-8").split("\n") if path.exists() else []
    for line in [*lines, *(json.dumps(e, ensure_ascii=False) for e in _WAITING.get() or [])]:
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        same = [entry[k] for k in ("table", "method", "variables", "family", "p", "estimate", "rows")]
        first = seen.setdefault(json.dumps(same, sort_keys=True), entry["number"])
        entry["repeat_of"] = first if first != entry["number"] else None
        entries.append(entry)
    return entries


def _record(store: Store, table: str, result: dict, variables: dict, family: str) -> dict:
    """Add the test to tests.jsonl, so a report can say how many tests were run."""
    n, scope = result["n"], result["scope"]
    if "groups" in scope:
        scope["note"] += f"; only {scope['groups']}"
    scope |= {"table": table, "used": n["used"]}
    if n["used"] != scope["total"]:
        scope["note"] += f"; {n['used']:,} rows used"
    roles = store.table_entry(table)["roles"] if table in store.manifest()["tables"] else {}
    if weight := next((c for c, r in roles.items() if r == "weight"), None):
        text = f"Each row counts once here. The weights in {weight} are only used by models, so this tells about the rows of the table and not about what they stand for."
        result["checks"].append(_check("weights not used", False, text))
    waiting = _WAITING.get()
    with file_lock(store.path / ".tests.lock"):
        earlier = _entries(store)
        entry = {
            "number": earlier[-1]["number"] + 1 if earlier else 1,
            "time": now(),
            "table": table,
            "method": result["method"],
            "variables": {k: v for k, v in variables.items() if v},
            "family": family,
            "p": result["p"],
            "estimate": result["estimate"],
            "interval": result["interval"],
            "rows": n["used"],
        }
        if actor := ACTOR.get():
            entry["by"] = actor
        if "terms" in result:
            entry["factor_p_values"] = sum(t["term"] != "(intercept)" for t in result["terms"])
        if waiting is None:
            _write_entry(store, entry)
        else:
            waiting.append(entry)
        log = _entries(store)
    result["number"], result["repeat_of"] = entry["number"], log[-1]["repeat_of"]
    from . import overview  # it uses this file

    asked = [variables.get(k) for k in ("first", "second", "value", "group") if variables.get(k)]
    if len(asked) == 2 and (seen := overview.same_rows(store, table, *asked)):
        result["checks"].append(_check("same rows", False, seen))
    different = sum(e["repeat_of"] is None and e["p"] is not None for e in log)
    if different >= 5 and result["p"] is not None:
        text = f"{different} different tests were run in this project. Expect about 1 in 20 to look unusual by chance; see the test log for adjusted p-values."
        result["checks"].append(_check("many tests", False, text))
    return result


def test_log(store: Store, family: str | None = None) -> list[dict]:
    """Every test run so far, with Holm-adjusted p-values within the chosen family (or all tests).

    An exact repeat counts once. Regressions hold one p-value per factor and are not adjusted; their
    `note` says so.
    """
    from statsmodels.stats.multitest import multipletests

    entries = [e for e in _entries(store) if family is None or e["family"] == family]
    tested = [e for e in entries if e["p"] is not None and e["repeat_of"] is None]
    adjusted = multipletests([e["p"] for e in tested], method="holm")[1] if tested else []
    holm = {e["number"]: float(p) for e, p in zip(tested, adjusted, strict=True)}
    for entry in entries:
        entry["p_holm"] = holm.get(entry["repeat_of"] or entry["number"])
        entry["note"] = None
        if entry["repeat_of"]:
            entry["note"] = f"The same test as number {entry['repeat_of']}, so it counts once."
        elif "factor_p_values" in entry:
            count = entry["factor_p_values"]
            entry["note"] = f"{count} factor p-value(s), which are not part of the adjustment."
        elif entry["p"] is None:
            entry["note"] = "No p-value, because the values do not vary."
    return entries


test_log.__test__ = False  # not a pytest test


__all__ = [
    "compare_groups",
    "factor_matrix",
    "label_test",
    "mean_difference",
    "regression",
    "relate_categories",
    "relate_numbers",
    "test_log",
]
