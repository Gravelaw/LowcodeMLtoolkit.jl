"""Statistical tests that lead with the size of an effect, and never switch method behind your back.

Every result has: the question, the method, what is estimated, how many rows were used and why others were
not, the estimate with a 95% interval, an effect size, the exact p-value, checks, and code to repeat it.
Calculations come from SciPy and statsmodels. Every test run in a project is written to tests.jsonl.
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Sequence
from typing import Any

import numpy as np
import polars as pl
import scipy  # its parts load when they are first used

from . import codes, counted, ranks, renames, shares
from . import data as tables
from . import portable as core
from .explore import doubts, filtered
from .portable import PipelineError
from .project import Store
from .testlog import logged, record

LEVEL = 0.95


# ---- shared helpers


def _of_enough(
    store: Store,
    table: str,
    lf: pl.LazyFrame,
    columns: list[str],
    groups: Sequence[str],
    counts: Sequence[str],
) -> pl.LazyFrame:
    """The rows without the labels of a few people, counted among the complete rows: those are what a test looks at.
    A label that goes takes rows along, so another one can become small."""
    if counted.least(store) is None:
        return lf
    while small := counted.rare(store, table, lf.drop_nulls(columns), columns, groups, counts):
        lf = counted.without(lf, small)
    complete = lf.drop_nulls(columns)
    if complete.head(1).collect().height:
        counted.enough(store, table, complete, [])  # stops where it is about a few people
    return lf


def _rows(
    store: Store,
    table: str,
    columns: list[str],
    where: str | None,
    *,
    independent: bool = True,
    only: tuple[str, list[str]] | None = None,
    groups: Sequence[str] = (),
    counts: Sequence[str] = (),
    carry: Sequence[str] = (),
    factors: Sequence[str] = (),
    crossed: bool = False,
):
    """The complete rows to test, how many were left out and why. `only` keeps some labels of one column, and
    `groups` are the columns whose groups are compared, also when they hold numbers, and `counts` those of which only
    rows are counted. `carry` are columns that come along and may be blank. `factors` are those whose codes become text
    where somebody said that they are no amounts. `crossed`: the first two columns are looked
    at together."""
    lf, scope = filtered(store, table, where)
    schema = lf.collect_schema()
    unknown = [c for c in columns if c not in schema]
    if unknown:
        raise PipelineError(f"No column named {', '.join(unknown)}.", "column_missing")
    coded = codes.as_labels(lf, codes.codes_of(store, table), [f for f in factors if f in schema])
    lf, counts = lf.with_columns(pl.col(coded).cast(pl.String)), [*counts, *coded]
    if counted.least(store) is not None:
        whole = lf = lf.with_row_index(_PLACE)
        carry = [*carry, _PLACE]
    if only:
        column, labels = only
        lf = lf.filter(_label(column, schema[column]).is_in(labels))
        scope["groups"] = f"{column}: {', '.join(labels)}"
    lf = _of_enough(store, table, lf, columns, groups, counts)
    _enough_on_each_side(store, table, lf, columns, groups, crossed)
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
            known = pl.col(column).drop_nulls()
            if not lf.select(known.len() > known.n_unique()).collect().item():
                continue  # each value stands in one row here
            checks.append(
                _check("independence", False, f"Rows sharing a '{column}' may be alike. Consider clusters.")
            )
    if text := doubts(lf, columns):
        checks.append(_check("codes and spellings", False, text))
    columns = list(dict.fromkeys(columns))
    df = lf.select(
        list(dict.fromkeys([*columns, *(c for c in carry if c in schema or c == _PLACE)]))
    ).collect()
    used = df.drop_nulls(columns)
    missing = {c: int(df[c].null_count()) for c in columns if df[c].null_count()}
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
    if _PLACE in used.columns:
        blank = [df.filter(pl.col(c).is_null())[_PLACE] for c in columns]
        n["__few"] = few_gone(store, table, whole, used[_PLACE], columns, blank)
        used = used.drop(_PLACE)
    return used, n, checks, scope


_PLACE = "__place of a row"


def two_valued(lf: pl.LazyFrame, columns: Sequence[str]) -> list[str]:
    """The columns of numbers that hold only two different ones, such as 0 and 1. Their average is a share, so they
    are labels in all but their type."""
    schema = lf.collect_schema()
    numbers = [c for c in dict.fromkeys(columns) if schema[c].is_numeric() or schema[c] == pl.Boolean]
    if not numbers:
        return []
    found = lf.select(pl.col(c).drop_nulls().n_unique() for c in numbers).collect().row(0)
    return [c for c, k in zip(numbers, found, strict=True) if k == 2]


def _enough_on_each_side(store: Store, table: str, lf, columns, groups, crossed: bool) -> None:
    """An assistant gets no figure of a yes/no column, also one stored as 0 and 1, that tells of a few people: in 100
    rows an average of 0.03 is three of them. In each group enough people have either value."""
    fewest = counted.least(store)
    if fewest is None:
        return
    complete = lf.drop_nulls(columns)
    sides = [c for c in two_valued(complete, columns) if c not in groups]
    who = [c for c in counted.people(store, table) if c in lf.collect_schema()]
    cells = [[c, *groups] for c in sides]
    if crossed and set(columns[:2]) <= set(sides):
        cells.append(list(columns[:2]))
    if cells and any(
        found["n"].min() < fewest
        for found in pl.collect_all(complete.group_by(keys).agg(n=counted.size(who)) for keys in cells)
    ):
        raise not_sent(fewest)


def not_sent(fewest: int) -> PipelineError:
    return PipelineError(
        f"Fewer than {fewest} people in one of the groups have the outcome, or do not have it, so this answer is not sent. "
        "A person can see it on Explore.",
        "not_sent",
    )


def few_gone(
    store: Store,
    table: str,
    whole: pl.LazyFrame,
    kept: pl.Series,
    columns: Sequence[str] = (),
    others: Sequence[pl.Series] = (),
) -> dict | None:
    """For an assistant: whether a few people are left out of a test, all together, for a blank in one column, or for
    another reason (`others`, the places of those rows). Any number of rows or people in the answer would then tell of
    them, beside that of the whole table. If so, the whole numbers that must not be told apart from: all rows, and all
    people, and how many rows those few have."""
    who = [c for c in counted.people(store, table) if c in whole.collect_schema()]
    gone = [~pl.col(_PLACE).is_in(kept.implode()), *(pl.col(c).is_null() for c in columns)]
    gone += [pl.col(_PLACE).is_in(rows.implode()) for rows in others]
    sizes = pl.concat([whole.filter(rows).select(pl.len(), n=counted.size(who)) for rows in gone]).collect()
    few = sizes.filter(pl.col("n").is_between(1, counted.least(store) - 1))
    if few.is_empty():
        return None
    totals = whole.select(pl.len(), *(pl.col(c).n_unique().alias(c) for c in who)).collect().row(0)
    return {"totals": totals, "rows": int(few["len"].max())}


# What says how many rows, people or units there are.
_AMOUNTS = {
    "n",
    "count",
    "counts",
    "rows",
    "used",
    "supplied",
    "excluded",
    "complete",
    "df",
    "patients",
    "clusters",
    "total",
    "watched",
}
# A number of rows or people in a sentence, such as "23 of 300 rows" or "277 rows".
_OF_ROWS = re.compile(
    r"(?<![\w.,])(\d[\d,]*)(?= (?:of (?:the )?[\d,]+ )?(?:complete |different |separate )?"
    r"(?:rows?|people|subjects|patients|pairs|answers|clusters)\b)"
)


def without_amounts(store: Store, result: dict) -> dict:
    """What an assistant gets of a test. When a few people were left out, no number says how many rows or people are
    in the answer: beside those of the whole table, it would tell how many are missing."""
    marks, used = [], set()

    def take(node: Any) -> None:  # an answer can hold those of other tests
        if isinstance(node, dict):
            if mark := node.pop("__few", None):
                marks.append(mark)
                used.update(v for k in ("used", "supplied") if isinstance(v := node.get(k), int))
            for v in node.values():
                take(v)
        elif isinstance(node, list | tuple):
            for v in node:
                take(v)

    take(result)
    fewest = counted.least(store)
    if not marks or fewest is None:
        return result
    near = {v for v in used if v < max(max(m["totals"]) for m in marks)}
    for mark in marks:
        for total in mark["totals"]:
            near |= set(range(max(total - max(mark["rows"], fewest - 1), 1), total))

    whole = {t for m in marks for t in m["totals"]}

    def words(text: str) -> str:
        text = re.sub(r"; [\d,]+ rows used", "", text)
        text = _OF_ROWS.sub(lambda m: m[0] if int(m[1].replace(",", "")) in whole else "some", text)
        text = text.replace("the some ", "the ")

        def one(found: re.Match) -> str:
            if int(found[2].replace(",", "")) not in near:
                return found[0]
            return f"{found[1]}the" if found[1] else "some"

        return re.sub(r"(\bof )?(?<![\w.,])(\d[\d,]*)(?![\w%]|[.,]\d)", one, text)

    def walk(node: Any) -> Any:
        if isinstance(node, dict):
            # "rows" is a number of them, or the lines of a table.
            lines = {k for k, v in node.items() if k == "rows" and isinstance(v, list)}
            return {k: walk(v) for k, v in node.items() if k in lines or (k not in _AMOUNTS and k != "code")}
        if isinstance(node, list | tuple):
            return [walk(v) for v in node]
        return words(node) if isinstance(node, str) else node

    out = walk(result) | {k: result[k] for k in ("code",) if k in result}
    return out | ({"n": {}, "not_sent": counts_held(fewest)} if "n" in result else {})


def counts_held(fewest: int) -> str:
    return (
        f"How many rows and people are in this answer is left out: fewer than {fewest} people are not in it, and the numbers would "
        "tell how many. A person can see them on Explore."
    )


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
        raise PipelineError(
            f"'{group}' has only one value, so there is nothing to compare.{counted.left_out()}"
        )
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


def _row_checks(store: Store, table: str, columns: list[str], where: str | None) -> list[dict]:
    """What the rows of a test say about its columns: some count more than once, or a category has none."""
    return _repeated_check(store, table, columns, where) + _absent_check(store, table, columns, where)


def _absent_check(store: Store, table: str, columns: list[str], where: str | None) -> list[dict]:
    """Categories that somebody listed and no row has cannot be compared, so a test leaves them out."""
    known, said = codes.codes_of(store, table), []
    if not any(codes.listed(known.get(c)) for c in columns):
        return []
    lf, _ = filtered(store, table, where)
    for column in dict.fromkeys(columns):
        entry = known.get(column)
        if not entry or entry["kind"] in codes.NUMBERS or column not in lf.collect_schema():
            continue
        there = codes.rows_of(lf, column)
        if away := codes.without_rows(entry, there):
            some = f"{len(away)} of the {len({*there, *away})} categories of {column}"
            said.append(
                f"{some} {'has' if len(away) == 1 else 'have'} no rows here, so the test leaves {'it' if len(away) == 1 else 'them'} out."
            )
    return [_check("categories without rows", True, " ".join(said))] if said else []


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
        if not different or different >= 0.95 * rows or tables.counts_things(lf, key):
            continue
        few = f"{rows:,} rows have only {different:,} different values of {key}"
        if found["__same"] and not several:
            text = (
                f"{columns[0]} is the same in all rows with one {key}, and {few}. The test counts them as {rows:,} "
                f"separate answers, so its p-value is too small. Test a table with one row per {key} instead."
            )
            return [_check("repeated values", False, text)]
        # Few values that come back all the time, such as category_id, are labels and not things with several rows. The
        # name of a person or a player says that they are not, also when there are only a few of them.
        enough = 3 if tables.names_people(lf, key) else max(20, 0.01 * rows)
        if different >= enough and different / rows < worst[0]:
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
        "sd": float(values.std(ddof=1)) if len(values) > 1 else None,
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
        g for g, v in groups.items() if not flat(v) and abs(scipy.stats.skew(v)) > 2 and method != "rank"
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
                f"The values are strongly skewed in {' and '.join(skewed)}. {advice}"
                # Tried on made-up values: 86 to 95 of 100 ranges held the true share.
                + (" The range of omega squared is then a little too narrow." if len(groups) > 2 else "")
                + (" The range of Cohen's dz is then too narrow." if len(groups) == 1 else ""),
            )
        )
    same = [g for g, v in groups.items() if flat(v)]
    if same:
        out.append(_check("no variation", False, f"All values are identical in: {', '.join(same)}."))
    return out or [_check("shape", True, "No small or strongly skewed groups.")]


def flat(values: np.ndarray, size: float | None = None) -> bool:
    """Whether all values are the same but for the rounding of the computer. For differences, `size` is that of the
    numbers they were taken from: 0.3 - 0.2 is not quite 0.1."""
    size = float(np.abs(values).max()) if size is None else size
    return bool(np.ptp(values) <= 8 * np.finfo(float).eps * size)


def _quantile_plot(values: np.ndarray, points: int = 200) -> dict:
    (theory, actual), _ = scipy.stats.probplot((values - values.mean()) / (values.std() or 1.0))
    keep = np.unique(np.linspace(0, len(theory) - 1, min(points, len(theory))).astype(int))
    return {"expected": theory[keep].tolist(), "observed": actual[keep].tolist()}


def mean_difference(a: np.ndarray, b: np.ndarray) -> dict:
    """Welch's comparison of two means: a minus b."""
    difference = float(a.mean() - b.mean())
    if flat(a) and flat(b):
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
    if pooled == 0 or (flat(a) and flat(b)):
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


def above_zero(smallest: float | None) -> None:
    if smallest is not None and not smallest > 0:
        raise PipelineError(
            "The smallest difference that matters is a number above 0. It counts in both directions."
        )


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


@logged
def compare_groups(
    store: Store,
    table: str,
    value: str,
    group: str,
    *,
    groups: list[str] | None = None,
    pair: str | list[str] | None = None,
    method: str | None = None,
    permutation: bool = False,
    one_row: str | None = None,
    control: str | None = None,
    baseline: str | None = None,
    smallest_effect: float | None = None,
    equal_within: float | list[float] | None = None,
    chances: bool = False,
    where: str | None = None,
    family: str = "",
) -> dict:
    """Is a number different between groups? `method="rank"` compares ranks instead of means. Left
    out, it follows what the number means: ranks for steps in an order, averages for everything else.

    `pair` links two measurements of one case: a column, or several that name the case together. With three or more
    groups the same cases are compared by rank (Friedman). `control` names the one group that all others are compared
    with (Dunnett). `baseline` is a column with the value from before, which is then held equal.

    With `permutation` the p-values and ranges come from shuffling the names of the groups, which is fairer below 10
    rows per group. `equal_within` asks another question of two groups: is the difference of the averages small enough
    to ignore? It is the largest difference that does not matter, in the unit of the column, or two limits around 0.
    `chances` answers with the chance that one average is larger instead of a p-value. `one_row` (first, last or average) says what stands for each person when a column
    with the role group shows that several rows belong together.
    """
    known = codes.codes_of(store, table)
    meant = known.get(value, {}) if known.get(value, {}).get("said") else {}
    about_averages = control or baseline or chances or equal_within is not None
    if method is None:
        method = "rank" if meant.get("kind") == "steps" and not about_averages else "mean"
    if method not in ("mean", "rank"):
        raise PipelineError("method must be mean or rank.")
    above_zero(smallest_effect)
    if one_row not in (None, *ONE_ROW):
        raise PipelineError("one_row must be first, last or average.")
    if one_row and (pair or method != "rank"):
        raise PipelineError("One row for each is for the comparison by rank, between different subjects.")
    pair = core.as_names(pair)
    if permutation and (control or baseline or (pair and method == "rank")):
        raise PipelineError(
            "Shuffling does not go with a control group, a value from before, or pairs by rank, whose p-value is exact "
            "with few rows anyway."
        )
    other = "Small enough to ignore" if equal_within is not None else "The chance that one is larger"
    if equal_within is not None or chances:
        if method != "mean" or control or baseline or permutation or (chances and equal_within is not None):
            raise PipelineError(f"{other} is asked of two averages, without other options.")
        if equal_within is not None and smallest_effect is not None:
            raise PipelineError(
                "Give the largest difference to ignore, or the smallest that matters, not both."
            )
    for name, given in (("A control group", control), ("A value from before", baseline)):
        if given and (pair or method != "mean" or (control and baseline)):
            raise PipelineError(f"{name} is for averages of different subjects, one of the two at a time.")
    person = _person(store, table, (value, group), where) if method == "rank" and not pair else None
    if one_row and not person:
        raise PipelineError(
            "No column of this table has the role group, so there is nothing to take one row of."
        )
    columns = [value, group, *pair, *([person] if person else []), *([baseline] if baseline else [])]
    if len(set(columns)) < len(columns):
        raise PipelineError(
            "Choose a different column for each: the number, the groups and what else you gave."
        )
    chosen = [str(g) for g in codes.codes_for(known.get(group), groups)] if groups else None
    only = (group, chosen) if chosen else None
    df, n, checks, scope = _rows(
        store, table, columns, where, independent=not pair, only=only, groups=[group]
    )
    places = _places(df[value], meant) if method == "rank" else None
    if places:
        df = df.with_columns(pl.col(value).cast(pl.String).replace_strict(places, return_dtype=pl.Int64))
        text = f"{value} counts by the place of its steps: {', '.join(f'{n} is {s}' for s, n in places.items())}."
        checks.append(_check("steps in an order", True, text))
    if meant.get("kind") == "labels":
        text = f"{value} holds labels without an order, so neither averages nor ranks of it mean anything. Compare shares."
        checks.append(_check("what the values mean", False, text))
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
    said = codes.say(known, group, names)
    if (equal_within is not None or chances) and len(names) != 2:
        raise PipelineError(f"{other} is asked of two groups. Name two of the {len(names)} in {group}.")
    if pair and len(names) > 2:
        if method != "rank":
            raise PipelineError(
                "The same subjects in three or more groups are compared by rank: choose 'Typical values, by rank' "
                "(method rank), or name two groups."
            )
        from . import more_groups

        wide, lost = more_groups.side_by_side(df, value, group, pair, names)
        _enough_whole(store, len(wide))
        data = dict(zip(said, wide.T, strict=True))
        n |= {"people": len(wide), "used": wide.size, "without_partner": n["used"] - wide.size}
        detail = f"{len(wide):,} have a value in every group; {lost:,} lack one and are left out."
        if few_left_out(store, lost):
            detail = "A few lack a value in one of the groups and are left out."
        checks.append(_check("complete", lost == 0, detail))
        who = "subjects" if few_left_out(store, lost) else f"{len(wide):,} subjects"
        result, shape = more_groups.over_moments(wide, said, group, who), _shape_checks(data, method)
    elif pair:
        a, b, lost = _matched(df, value, group, pair, names)
        _enough_whole(store, len(a))
        data = dict(zip(said, (a, b), strict=True))
        n |= {"pairs": len(a), "used": 2 * len(a), "without_partner": n["used"] - 2 * len(a)}
        detail = f"{len(a):,} complete pairs; {lost:,} without a partner are left out."
        if few_left_out(store, lost):
            detail = "A few without a partner are left out."
        checks.append(_check("pairs", lost == 0, detail))
        result = _decided(data, equal_within, chances, permutation, paired=True) or _paired(
            a, b, said, method
        )
        # The method works on the differences, so their shape is what matters.
        shape = _shape_checks({"differences within pairs": a - b}, method)
        if result.get("unchanged"):
            many = "A few" if few_left_out(store, result["unchanged"]) else f"{result['unchanged']:,}"
            text = f"{many} pairs show no difference and are left out, as this test does."
            shape.append(_check("pairs without a difference", True, text))
        if method == "rank" and not result["typical"] and len(a) > ranks.MOST_PAIRS:
            text = f"With more than {ranks.MOST_PAIRS:,} pairs only the middle difference is given, without a range."
            shape.append(_check("range", True, text))
    else:
        data = dict(zip(said, data.values(), strict=True))
        shape = _shape_checks(data, method)
        if method == "rank":
            result = _by_rank(data, permutation)
            shape += _rank_checks(data, result, permutation)
        elif control:
            from . import more_groups

            result = more_groups.with_control(
                data, codes.say(known, group, [_as_code(known, group, control)])[0]
            )
        elif baseline:
            from . import more_groups

            sides_of = codes.say(known, group, df[group].cast(pl.String).to_list())
            before = _numeric(df, baseline)
            result, more = more_groups.held_before(
                _numeric(df, value), before, np.array(sides_of), said, value, baseline
            )
            shape += more
        else:
            result = _decided(data, equal_within, chances, permutation, paired=False) or (
                _two_groups(data) if len(names) == 2 else _many_groups(data)
            )
    if smallest_effect is not None and method == "rank":
        verdict = "The smallest difference that matters is about averages, so it does not apply to ranks."
    elif "pairs" in result:
        verdict = _pair_verdicts(result["pairs"], smallest_effect)
    else:
        verdict = _verdict(result["interval"], smallest_effect)
    if "orders" in result:
        from . import verdicts

        shape = [c for c in shape if c["check"] != "group size"] + verdicts.order_checks(result)
        if permutation and not pair and method == "mean":
            shape += verdicts.spread_checks(data)
    if not pair:
        checks += _row_checks(store, table, [value, group], where)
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
        if len(names) > 2:
            sides = (
                f"df = df.with_columns(pl.col({group!r}).cast(pl.String))\n"
                f"wide = df.pivot({group!r}, index={pair!r}, values={value!r}).select({_as_stored(names, stored)!r})\n"
                "wide = wide.drop_nulls().cast(pl.Float64).to_numpy()\n"
            )
    if baseline:
        sides = "import numpy as np\n\n" + sides
        sides += (
            f"earlier = [df.filter(group == name)[{baseline!r}].cast(pl.Float64).to_numpy() "
            f"for name in {_as_stored(names, stored)!r}]\n"
        )
    if any(c["detail"].startswith(f"{value} is ") for c in checks if c["check"] == "codes and spellings"):
        shape = [c for c in shape if c["check"] != "skew"]  # the code is what makes the values look skewed
    if repeated and one_row:
        how = "mean" if one_row == "average" else one_row
        sides = (
            f"df = df.group_by({person!r}, {group!r}, maintain_order=True).agg(pl.col({value!r}).{how}())\n"
            + sides
        )
    if places:
        sides = (
            f"df = df.with_columns(pl.col({value!r}).cast(pl.String).replace_strict({places!r}))\n" + sides
        )
    result["code"] = _load(store, table, columns, where) + "\n" + sides + result["code"]
    if "assumptions" in result:
        checks.append(_check("what was assumed", True, result["assumptions"]))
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
    if baseline:
        for line, v in zip(result["groups"], _groups(df, baseline, group, names).values(), strict=True):
            line["before"] = float(v.mean())
    if all(name in ("yes", "no") or not any(c.isalpha() for c in name) for name in said):
        # 'yes' or '1' says nothing on its own: "Survived = 1" does.
        for name in said:
            result["sentence"] = result["sentence"].replace(f"'{name}'", f"{group} = {name}")
    if method == "rank" and not (pair and len(names) > 2):
        from .charts import boxes_of

        result["boxes"] = boxes_of(data)
    variables = {"value": value, "group": group, "groups": chosen, "pair": ", ".join(pair), "where": where}
    variables |= {"permutation": permutation, "one_row": one_row, "control": control, "baseline": baseline}
    variables |= {"equal_within": equal_within, "chances": chances}
    result = record(store, table, result, variables, family)
    return without_counts(store, result) if pair and few_left_out(store, lost) else result


def _decided(
    data: dict[str, np.ndarray], limits, chances: bool, shuffle: bool, *, paired: bool
) -> dict | None:
    """The answer to another question than the usual one, if that was asked."""
    from . import verdicts

    if shuffle:
        return verdicts.shuffled(data, paired)
    if limits is not None:
        return verdicts.small_enough(*data.values(), list(data), limits, paired)
    return verdicts.how_sure(*data.values(), list(data), paired) if chances else None


def _as_code(known: dict[str, dict], column: str, label: str) -> str:
    """The code behind a label that a person or an assistant gave, by name or by code."""
    return str(codes.codes_for(known.get(column), [label])[0])


def _places(column: pl.Series, meant: dict) -> dict[str, int] | None:
    """The place of each step, 1 for the lowest, when the values themselves do not say it."""
    if meant.get("kind") != "steps" or not (meant.get("order") or column.dtype == pl.String):
        return None
    found = codes.arranged(meant, column.unique())
    placed = {*(meant.get("order") or meant["names"])}
    if away := [str(v) for v in found if str(v) not in placed]:
        raise PipelineError(
            f"{column.name} has values that nobody gave a place among its steps ({len(away):,} of them). Place them first."
        )
    return {str(v): n for n, v in enumerate(found, 1)}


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
            "Shuffling is for small groups, and these have too many rows in all. Choose the usual way. If one group has "
            "fewer than 10 rows, no way here gives it a safe p-value."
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
        rows = sum(len(v) for v in data.values()) * max(len(data) - 1, 1)  # as `_by_rank` counts them
        way = (
            "Shuffled groups give a fairer p-value then: choose them in the options."
            if rows <= ranks.MOST_SHUFFLED
            else "With so many rows in the others, no way here gives a safe p-value. Read it as a rough one."
        )
        text = f"A group has fewer than {ranks.FEW} rows. {way}"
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


def _enough_whole(store: Store, cases: int) -> None:
    """An assistant gets no answer about a few people: the groups were large enough, but few are in all of them."""
    if (least := counted.least(store)) and cases < least:
        raise PipelineError(
            f"Values for fewer than {least} subjects are complete, so the answer is not sent. A person can see it on "
            "Explore.",
            "not_sent",
        )


def few_left_out(store: Store, people: int) -> bool:
    """Whether so few people are left out of a test that an assistant isn't told how many."""
    fewest = counted.least(store)
    return fewest is not None and 0 < people < fewest


def without_counts(store: Store, result: dict) -> dict:
    """An answer without the numbers that say, beside those of the whole table, how many people were left out."""
    result["n"] = {}
    result["not_sent"] = counts_held(counted.least(store))
    result["scope"].pop("used", None)
    result["scope"]["note"] = re.sub(r"; [\d,]+ rows used", "", result["scope"]["note"])
    result["groups"] = [
        {k: v for k, v in g.items() if k not in ("n", "count")} for g in result.get("groups", [])
    ]
    result.pop("changes", None)
    return result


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
        raise PipelineError(f"Fewer than 3 complete pairs were found using '{', '.join(pair)}'.")
    a, b = (matched[g].list.first().to_numpy() for g in names)
    return a, b, lost


def _paired(a: np.ndarray, b: np.ndarray, names: list[str], method: str) -> dict:
    differences = a - b
    if same := flat(differences, max(float(np.abs(a).max()), float(np.abs(b).max()))):
        differences = np.full(len(a), float(np.median(differences)))
    base = {
        "effect": {"name": "Cohen's dz", "value": None, "interval": None},
        "null_value": 0.0,
        "differences": _describe(differences),  # draw this against zero, not the two group averages
    }
    if not same:
        size = float(differences.mean() / differences.std(ddof=1))
        span = shares.paired_size_range(size * math.sqrt(len(a)), len(a), 1 - LEVEL)
        base["effect"] |= {"value": size, "interval": span}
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
    mean = float(differences.mean())
    if same:
        sides = f"'{names[0]}' is {show(abs(mean))} {'higher' if mean >= 0 else 'lower'} than '{names[1]}'"
        return {
            **base,
            "method": "Paired t-test",
            "estimand": f"Mean of '{names[0]}' minus '{names[1]}' within pairs",
            "estimate": mean,
            "interval": [mean, mean],
            "statistic": None,
            "df": None,
            "p": None,
            "sentence": f"In every pair, {sides}. Without any spread there is no p-value.",
            "code": "print((a - b).min(), (a - b).max())\n",
        }
    result = scipy.stats.ttest_rel(a, b)
    interval = result.confidence_interval(LEVEL)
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
    if any(flat(v) for v in values):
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
            "interval": shares.variation_range(values, p, 1 - LEVEL),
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


@logged
def relate_categories(
    store: Store,
    table: str,
    first: str,
    second: str,
    *,
    exact: bool = False,
    within: str | None = None,
    where: str | None = None,
    family: str = "",
) -> dict:
    """Do two sets of labels go together? The chi-squared test, or with `exact` Fisher's test, which also holds when
    there are few rows. `within` names a column with layers, such as sites: two columns with two values each are then
    compared inside every layer, and joined to one odds ratio (Mantel-Haenszel)."""
    if within:
        from .layers import relate_within

        if exact:
            raise PipelineError("The exact test does not take layers. Choose one of the two.")
        result = relate_within(store, table, first, second, within, where)
        variables = {"first": first, "second": second, "within": within, "where": where}
        return record(store, table, result, variables, family)
    named = codes.only_labels(store, table, [first, second])
    try:
        df, n, checks, scope = _rows(store, table, [first, second], where, counts=[first, second])
    except PipelineError as error:
        types = filtered(store, table, where)[0].collect_schema()
        amounts = [c for c in (first, second) if types[c].is_numeric() and c not in named]
        if error.code != "empty" or not amounts:
            raise
        amount = amounts[0]
        raise PipelineError(
            f"Too few rows share a value of '{amount}' to count them, because it is a number. "
            + _BETWEEN.format(amount, second if amount == first else first),
            "empty",
        ) from error
    checks += _row_checks(store, table, [first, second], where)
    text = pl.DataFrame({"r": words(df[first]), "c": words(df[second])})
    rows, columns = sorted(text["r"].unique().to_list()), sorted(text["c"].unique().to_list())
    if min(len(rows), len(columns)) < 2:
        raise PipelineError("Each column needs at least two different values.")
    if len(rows) * len(columns) > 400:
        amounts = [c for c in (first, second) if df[c].dtype.is_numeric() and c not in named]
        if len(amounts) == 1:
            label = second if amounts[0] == first else first
            raise PipelineError(
                f"'{amounts[0]}' is a number with too many values to count. {_BETWEEN.format(amounts[0], label)}"
            )
        raise PipelineError(
            f"{len(rows)} by {len(columns)} values make too large a table. Group the labels first."
        )
    counts = dict(((r, c), k) for r, c, k in text.group_by("r", "c").len().iter_rows())
    observed = np.array([[counts.get((r, c), 0) for c in columns] for r in rows])
    known = codes.codes_of(store, table)
    rows, columns = codes.say(known, first, rows), codes.say(known, second, columns)
    chi2, _, _, expected = scipy.stats.chi2_contingency(observed, correction=False)
    total = observed.sum()
    effect = {
        "name": "Cramér's V (bias-corrected, 0 to 1)",
        "value": cramers_v(chi2, observed),
        "interval": shares.strength_range(chi2, observed, 1 - LEVEL),
    }
    sparse = float((expected < 5).mean())
    result = {
        "question": f"Do {first} and {second} go together?",
        "estimand": "Whether the share of each label is the same in every row group",
        "estimate": None,
        "interval": None,
        **label_test(observed, exact),
        "effect": effect,
    }
    if observed.shape == (2, 2):
        (a, b), (c, d) = (map(int, row) for row in observed)
        span = shares.difference(b, a + b, d, c + d, 1 - LEVEL)
        result |= {
            "estimand": f"Share of '{columns[1]}' in '{rows[0]}' minus the share in '{rows[1]}'",
            "estimate": b / (a + b) - d / (c + d),
            "interval": shares.agree(span, 0.0, result["p"], 1 - LEVEL) if exact else span,
            "null_value": 0.0,
            "effect": _odds(observed[:, ::-1], exact, result["p"]),
        }
        if not observed.all():
            text = "One combination has no rows. For the odds ratio half a row was added to each of the four."
            checks.append(_check("empty combination", True, text))
    if exact:
        text = f"{sparse:.0%} of cells expect fewer than 5 rows, which is no problem for the exact test."
        if observed.shape != (2, 2):
            text += f" Its p-value comes from {shares.SHUFFLED_TABLES:,} tables with shuffled labels."
    else:
        text = f"{sparse:.0%} of cells expect fewer than 5 rows; up to 20% is usual."
        if sparse > 0.2:
            text += " The p-value is rough then. Choose the exact test, which holds with few rows, too."
    checks.append(_check("expected counts", exact or sparse <= 0.2, text))
    call = "stats.chi2_contingency({}, correction=False)"
    if exact:
        call = "stats.fisher_exact({})" if observed.shape == (2, 2) else "shares.shuffled_tables({})"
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
        + f"\ntable = df.group_by({first!r}, {second!r}).len().pivot({second!r}, index={first!r}, values='len').fill_null(0)\n"
        + ("from lowcodeml import shares\n\n" if call.startswith("shares") else "")
        + f"print({call})\n",
    }
    variables = {"first": first, "second": second, "exact": exact, "where": where}
    return record(store, table, result, variables, family)


def _odds(observed: np.ndarray, exact: bool, p: float) -> dict:
    """The odds ratio of a table of two by two, with a range of the same kind as the test."""
    if exact and observed.all():
        value, interval = shares.exact_odds(observed, 1 - LEVEL)
    else:
        counts = observed + (0 if observed.all() else 0.5)
        value = counts[0, 0] * counts[1, 1] / (counts[0, 1] * counts[1, 0])
        reach = float(scipy.stats.norm.ppf((1 + LEVEL) / 2)) * math.sqrt((1 / counts).sum())
        interval = [value * math.exp(-reach), value * math.exp(reach)]
    interval = shares.agree(interval, 1.0, p, 1 - LEVEL)
    return {"name": "Odds ratio", "value": float(value), "interval": interval}


def label_test(observed: np.ndarray, exact: bool = False) -> dict:
    """Whether two sets of labels go together: chi-squared, or Fisher's exact test when somebody chose it."""
    if not exact:
        chi2, p, df, _ = scipy.stats.chi2_contingency(observed, correction=False)
        return {"method": "Pearson chi-squared test", "statistic": float(chi2), "df": int(df), "p": float(p)}
    if observed.shape == (2, 2):
        method, p = "Fisher's exact test", scipy.stats.fisher_exact(observed).pvalue
    else:
        method = "Fisher's exact test (Freeman-Halton), with shuffled labels"
        p = shares.shuffled_tables(observed)
    return {"method": method, "statistic": None, "df": None, "p": float(p)}


def few_expected(observed: np.ndarray) -> bool:
    """Whether more than a fifth of the cells expect fewer than 5 rows, so that chi-squared is rough."""
    return float((scipy.stats.contingency.expected_freq(observed) < 5).mean()) > 0.2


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


@logged
def relate_numbers(
    store: Store,
    table: str,
    first: str,
    second: str,
    *,
    method: str = "pearson",
    factors: list[str] | None = None,
    where: str | None = None,
    family: str = "",
) -> dict:
    """Do two numbers move together? pearson: straight line; spearman and kendall: any steady rise or fall.

    With `factors` held equal (a partial correlation), the question is whether what they leave unexplained of the two
    numbers moves together.
    """
    if method not in ("pearson", "spearman", "kendall"):
        raise PipelineError("method must be pearson, spearman or kendall.")
    factors = list(dict.fromkeys(factors or []))
    if factors and method != "pearson":
        raise PipelineError(
            "With others held equal, choose Pearson. Ranks keep a part of what the others explain, so they find links "
            "that are not there. If a few very large values trouble you, make columns with the logarithms first."
        )
    if len(factors) > MOST_HELD:
        raise PipelineError(f"Hold at most {MOST_HELD} columns equal.")
    if {first, second} & set(factors):
        raise PipelineError("A column cannot be compared and held equal at the same time.")
    if named := codes.only_labels(store, table, [first, second]):
        other = second if named[0] == first else first
        raise PipelineError(
            f"'{named[0]}' and '{other}' hold codes for labels, not amounts. Compare them as two sets of labels."
            if len(set(named)) == 2
            else f"'{named[0]}' holds codes for labels, not amounts, so nothing rises or falls with it. {_BETWEEN.format(other, named[0])}"
        )
    df, n, checks, scope = _rows(
        store, table, [first, second, *factors], where, factors=factors, crossed=True
    )
    checks += _code_checks(df, factors)
    checks += _row_checks(store, table, [first, second, *factors], where)
    a, b = _numeric(df, first), _numeric(df, second)
    if flat(a) or flat(b):
        raise PipelineError("One of the columns never changes, so a correlation is not defined.")
    held, stored = 0, filtered(store, table, where)[0].collect_schema()
    coded = [f for f in factors if df[f].dtype == pl.String and stored[f].is_numeric()]
    if factors:
        a, b, held = _left_over(df, a, b, factors, codes.codes_of(store, table))
        others = "Other columns that matter may be missing, so this is not proof of a direct link."
        checks.append(_check("held equal", True, others))
    result = {
        "pearson": scipy.stats.pearsonr,
        "spearman": scipy.stats.spearmanr,
        "kendall": scipy.stats.kendalltau,
    }[method](a, b)
    r, p, count = float(result.statistic), float(result.pvalue), len(a) - held
    if factors:  # each column held equal costs a degree of freedom
        t = r * math.sqrt((count - 2) / max(1 - r * r, 1e-300))
        p = float(2 * scipy.stats.t.sf(abs(t), count - 2))
    interval = None
    if count > 4 and abs(r) < 1:
        spread = {
            "pearson": 1 / (count - 3),
            "spearman": (1 + r * r / 2) / (count - 3),
            "kendall": 0.437 / (count - 4),
        }[method]
        middle, margin = math.atanh(r), 1.959964 * math.sqrt(spread)
        interval = [math.tanh(middle - margin), math.tanh(middle + margin)]
        if method != "pearson":  # their p-values come from another formula than their ranges
            interval = shares.agree(interval, 0.0, p, 1 - LEVEL)
    if method == "pearson" and not factors:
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
    equal = f" with {', '.join(factors)} held equal" if factors else ""
    shown = f"95% range {interval[0]:.2f} to {interval[1]:.2f}, " if interval else ""
    if interval[0] <= 0 <= interval[1] if interval else p >= 1 - LEVEL:
        doubt = "the range includes zero" if interval else "the test does not rule out chance"
        sentence = f"No clear link{equal}: the correlation is {r:.2f} ({shown}{_p_text(p)}), and {doubt}."
    else:
        direction = "rise together" if r > 0 else "move in opposite directions"
        sentence = f"They {direction}{equal}: {r:.2f} ({shown}{_p_text(p)}). This does not show that one causes the other."
    drawn = np.arange(len(a))
    if len(a) > DRAWN_POINTS:
        drawn = np.sort(np.random.default_rng(0).choice(len(a), DRAWN_POINTS, replace=False))
    whole = {"pearson": "pearsonr", "spearman": "spearmanr", "kendall": "kendalltau"}[method]
    out = {
        "question": f"Do {first} and {second} move together{equal}?",
        "method": {
            "pearson": "Pearson correlation",
            "spearman": "Spearman rank correlation",
            "kendall": "Kendall's tau-b",
        }[method]
        + (f", partial: what {', '.join(factors)} leave unexplained of each" if factors else ""),
        "estimand": "Correlation, from -1 to 1",
        "estimate": r,
        "interval": interval,
        "null_value": 0.0,
        "statistic": None,
        "df": count - 2 if method == "pearson" else None,
        "p": p,
        "effect": {
            "name": "Shared variation (r squared)",
            "value": r * r,
            "interval": _squared(interval) if interval else None,
        }
        if method == "pearson"
        else None,
        "n": n,
        "checks": checks,
        "scope": scope,
        "sentence": sentence,
        "code": _load(store, table, [first, second, *factors], where)
        + (
            _partial_code(first, second, factors, held, coded)
            if factors
            else f"\nprint(stats.{whole}(df[{first!r}].cast(pl.Float64), df[{second!r}].cast(pl.Float64)))\n"
        ),
        # For the picture: some rows of a large table, always the same ones.
        "points": {"x": a[drawn].tolist(), "y": b[drawn].tolist(), "of": len(a)},
    }
    variables = {"first": first, "second": second, "factors": factors, "where": where}
    return record(store, table, out, variables, family)


MOST_HELD = 10  # columns held equal
_BETWEEN = "Ask 'Is a difference real?' to compare '{}' between the groups of '{}'."
DRAWN_POINTS = 2_000


def _squared(interval: list[float]) -> list[float]:
    low, high = sorted(v * v for v in interval)
    return [0.0 if interval[0] <= 0 <= interval[1] else low, high]


def _left_over(
    df: pl.DataFrame, a: np.ndarray, b: np.ndarray, factors: list[str], known: dict
) -> tuple[np.ndarray, np.ndarray, int]:
    """What the factors leave unexplained of two numbers, and how many terms the factors take."""
    _, x, _ = factor_matrix(df, factors, None, known)
    x = np.column_stack([np.ones(len(a)), x - x.mean(0)])
    held = int(np.linalg.matrix_rank(x)) - 1
    if len(a) < held + 10:
        raise PipelineError(
            f"{len(a)} rows are too few to hold {', '.join(factors)} equal. It takes at least {held + 10}."
        )
    left = []
    for v in (a, b):
        rest = v - x @ np.linalg.lstsq(x, v, rcond=None)[0]
        if rest.std() < 1e-9 * v.std():
            raise PipelineError(
                "The columns held equal explain one of the two numbers completely, so nothing is left to compare. "
                "Remove one of them.",
                "collinear",
            )
        left.append(rest)
    return left[0], left[1], held


def _partial_code(first: str, second: str, factors: list[str], held: int, coded: list[str]) -> str:
    """`coded` are the factors with codes that stand for labels."""
    text = f"df = df.with_columns(pl.col({coded!r}).cast(pl.String))  # codes, not amounts\n" if coded else ""
    return (
        f"\nimport numpy as np\n\n{text}x = df.select({factors!r}).to_dummies("
        f"[c for c in {factors!r} if not df[c].dtype.is_numeric()], drop_first=True)\n"
        "x = np.column_stack([np.ones(df.height), *(c.cast(pl.Float64).to_numpy() for c in x)])\n"
        f"y = df.select(pl.col({[first, second]!r}).cast(pl.Float64)).to_numpy()\n"
        "left = y - x @ np.linalg.lstsq(x, y, rcond=None)[0]\n"
        "r = np.corrcoef(left.T)[0, 1]\n"
        f"df_left = len(y) - 2 - {held}\n"
        "print(r, 'p', 2 * stats.t.sf(abs(r) * (df_left / (1 - r**2)) ** 0.5, df_left))\n"
    )


def factor_matrix(
    df: pl.DataFrame,
    factors: list[str],
    references: dict[str, str] | None = None,
    known: dict[str, dict] | None = None,
) -> tuple[list[str], np.ndarray, dict[str, str]]:
    """The factors as columns of numbers: one for a number, and one for each label except the one that the others are
    compared with. Also the names of the columns, and those labels. `known` are the names for codes, which the terms say."""
    given = dict(codes.ask_labels(known or {}, references) or {})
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
        levels = _levels(column)
        if len(levels) > 30:
            raise PipelineError(f"'{f}' has {len(levels)} labels; use at most 30.")
        if len(levels) < 2:
            raise PipelineError(
                f"'{f}' has the same value in all of these rows, so it cannot make a difference."
            )
        base = given.get(f) or codes.compared_with((known or {}).get(f), levels) or usual_reference(levels)
        if base not in levels:
            raise PipelineError(f"'{f}' has no label '{base}' in these rows.")
        compared[f] = base
        for level in [v for v in levels if v != base]:
            terms.append(f"{f} = {codes.say(known or {}, f, [level])[0]}")
            matrix.append((column.cast(pl.String) == level).cast(pl.Float64).to_numpy())
    return terms, np.column_stack(matrix), compared


def _levels(column: pl.Series) -> list[str]:
    """The labels of a factor, the most common first."""
    counts = column.cast(pl.String).value_counts(name="__rows")
    return counts.sort(["__rows", column.name], descending=[True, False])[column.name].to_list()


def one_or_more(df: pl.DataFrame, outcome: str) -> list[str]:
    """The values of an outcome as text, or words where there is only one."""
    values = sorted(df[outcome].cast(pl.String).unique().to_list())
    if len(values) < 2:
        raise PipelineError(f"{outcome} has the same value in all of these rows, so nothing can go with it.")
    return values


@logged
def regression(
    store: Store,
    table: str,
    outcome: str,
    factors: list[str],
    *,
    cluster: str | list[str] | None = None,
    references: dict[str, str] | None = None,
    products: list[list[str]] | None = None,
    averages: str | None = None,
    weights: str = "equal",
    model: str | None = None,
    exposure: str | None = None,
    order: list[str] | None = None,
    alike: bool = False,
    fill_blanks: bool = False,
    where: str | None = None,
    family: str = "",
) -> dict:
    """Effect of each factor with the others held equal. Yes/no outcomes use logistic regression.

    Every label is compared with one label of its factor. `references` names it, {factor: label}. Otherwise it is
    the one that was chosen for the column, or placebo, control, none or no, if there is one, and the most common label if not. Rows that share their value in
    `cluster`, a column or several together, may be alike.

    `products`, pairs of factors, let the effect of one depend on the other. `averages` names a factor with labels:
    the answer then has the average outcome of each label with the others held equal, and every pair of them (Tukey).
    With `weights="equal"` each label of the other factors counts the same, with "data" as often as it is in the rows.

    `model` asks for another kind: "poisson" or "negative_binomial" for counts, with `exposure` for the time or the
    number of people behind each count, "ordered" for 3 to 10 steps (`order` names them, the lowest first), or "huber",
    in which rows far from the line count less. `alike` lets the rows of a cluster resemble each other in the
    calculation itself (GEE), and not only in its errors.

    `fill_blanks` keeps rows whose factors have blanks: they are filled 20 times from the other columns, and the ranges
    allow for how much the fills differ (multiple imputation).
    """
    import statsmodels.api as sm

    from . import kinds, standalone

    if not factors or outcome in factors:
        raise PipelineError("Choose at least one factor, different from the outcome.")
    products = _products(products, factors)
    if fill_blanks:
        if cluster or products or averages or model or exposure or order or alike:
            raise PipelineError(
                "Blanks are filled for a plain regression only: without rows that are alike, products, averages or another kind "
                "of outcome."
            )
        from . import fills

        result, _ = fills.regression(store, table, outcome, factors, references, where)
        variables = {"outcome": outcome, "factors": factors, "fill_blanks": True, "where": where}
        return record(store, table, result, variables, family)
    if weights not in ("equal", "data"):
        raise PipelineError("weights must be equal or data.")
    if averages and averages not in factors:
        raise PipelineError(f"'{averages}' is not one of the factors, so it has no averages here.")
    cluster = core.as_names(cluster)
    kinds.allowed(model, exposure, order, alike, cluster, averages, [outcome, *factors])
    names = [outcome, *factors, *cluster, *([exposure] if exposure else [])]
    known = codes.codes_of(store, table)
    ids = kinds.id_column(store, table) if model == "huber" else None
    df, n, checks, scope = _rows(
        store, table, names, where, independent=not cluster, carry=[ids] if ids else [], factors=factors
    )
    checks += _code_checks(df, factors)
    if not cluster:
        checks += _row_checks(store, table, [outcome, *factors], where)
    apart = standalone.leave_out(store, df, factors, references, known, cluster, products)
    df, checks = apart.df, checks + apart.checks
    n |= {"used": df.height, "excluded": n["excluded"] + apart.rows}
    if apart.rows and counted.least(store) is not None:
        n["__few"] = {"totals": [n["supplied"] + n["not_chosen"]], "rows": n["excluded"] + n["not_chosen"]}
    stored = df.schema
    if stored[outcome] == pl.Boolean:
        df = df.with_columns(words(df[outcome]))
    values = one_or_more(df, outcome)
    yes_no = len(values) == 2 and model is None
    if yes_no and values[0] == _said_yes(store, table, outcome):
        values.reverse()
    y = (
        (df[outcome].cast(pl.String) == values[1]).cast(pl.Float64).to_numpy()
        if yes_no
        else kinds.outcome_of(store, table, df, outcome, model, order, known, where)
    )
    terms, x, compared = factor_matrix(df, factors, references, known)
    terms, x = ["(intercept)", *terms], np.column_stack([np.ones(df.height), x])
    rank = np.linalg.matrix_rank(x)
    if rank < x.shape[1]:
        raise PipelineError(
            "Some factors repeat each other exactly, so their effects cannot be separated. Remove one.",
            "collinear",
        )
    design = None
    if products or averages:
        design, terms, more = _design(store, table, df, factors, x, terms, compared, products, known, where)
        checks += more
        x = design.x[:, design.kept]
        if averages and design.mains[averages] is None:
            raise PipelineError(
                f"'{averages}' is a number, so it has no groups to give an average of. If its numbers are labels, set its "
                "type to category on the Data page."
            )
    if len(y) <= x.shape[1] + 1:
        raise PipelineError(f"{len(y)} rows are too few for {x.shape[1]} terms.")
    if yes_no or len(values) == 2 or model in kinds.COUNTS:
        kinds.enough_of_each(
            store, table, names, where, outcome, values[1] if len(values) == 2 else None, factors, products
        )
    if yes_no:
        _every_group_has_both(
            df,
            factors,
            y,
            codes.say(known, outcome, values),
            compared,
            known,
            counted.least(store) is None,
            products,
        )
    sides = np.unique(core.alike(df, cluster).to_numpy(), return_inverse=True)[1] if cluster else None
    covariance = {"cov_type": "cluster", "cov_kwds": {"groups": sides}} if cluster else {}
    if cluster and not alike:
        count = int(sides.max()) + 1
        checks.append(
            _check("clusters", count >= 30, f"{count} clusters; below about 30 the intervals are too narrow.")
        )
    other = None
    if model or alike:
        other = kinds.fitted(store, table, df, y, x, terms, sides, outcome, factors, model, exposure, alike, yes_no, products, known)  # fmt: skip
        fit, extra = other.fit, other.extra
        terms = other.terms
        checks += other.checks
    elif yes_no:
        fit, extra = _logistic(sm, y, x, terms, covariance, values, checks)
    else:
        fit = sm.OLS(y, x).fit(**(covariance or {"cov_type": "HC3"}), use_t=True)
        extra = _linear_extras(fit, x, terms, checks)
        checks += kinds.looks_like_counts(y, np.asarray(fit.fittedvalues), outcome)
    bounds, table_rows = fit.conf_int(), []
    for i, term in enumerate(terms):
        row = {
            "term": term,
            "estimate": float(fit.params[i]),
            "se": float(fit.bse[i]),
            "interval": bounds[i].tolist(),
            "p": _finite(fit.pvalues[i]),
        }
        if ratio := "odds" if yes_no else other and other.ratio:
            with np.errstate(over="ignore"):
                # Both names are written out: an assistant only hears names that stand in the program's texts.
                names = {"odds": ("odds_ratio", "odds_interval"), "rate": ("rate_ratio", "rate_interval")}[
                    ratio
                ]
                row |= dict(
                    zip(names, (float(np.exp(fit.params[i])), np.exp(bounds[i]).tolist()), strict=True)
                )
        if other and other.beside:
            row["usual"] = other.beside[i]
        table_rows.append(row)
    if averages:
        middles, pairs, more = _adjusted_averages(
            design, averages, fit, "odds" if yes_no else other and other.ratio, weights, known
        )
        checks += more
    answer = _as_stored(values[1:], stored[outcome])[0] if yes_no else None
    spread = "clustered" if cluster else "maximum likelihood" if yes_no else "robust (HC3)"
    result = {
        "question": f"How does each factor go with {outcome}, holding the others equal?",
        "method": other.method
        if other
        else f"{'Logistic' if yes_no else 'Linear'} regression, {spread} standard errors",
        "estimand": f"Change in the log-odds of '{codes.say(known, outcome, values)[1]}'"
        if yes_no
        else other.estimand
        if other
        else f"Change in the mean of {outcome} per unit of each factor",
        "estimate": None,
        "interval": None,
        "p": None,
        "terms": table_rows,
        "references": codes.say_labels(known, compared),
        "n": n,
        "scope": scope,
        "checks": checks,
        "sentence": ("" if not averages else _average_words(middles, averages, outcome, yes_no and values[1]))
        + (other.sentence if other else "")
        + "Each row shows one factor with the others held equal."
        + (
            f" Compared with: {', '.join(f'{f} = {v}' for f, v in codes.say_labels(known, compared).items())}."
            if compared
            else ""
        )
        + " These are associations, not proof of cause.",
        "code": _regression_code(
            store,
            table,
            stored,
            outcome,
            factors,
            cluster,
            where,
            compared,
            answer,
            products,
            averages,
            weights,
            model=model,
            exposure=exposure,
            steps=other.steps if other else None,
            alike=alike,
            left_out=apart.code,
        ),
        **(
            {"averages": middles, "pairs": pairs, "average_of": averages, "weights": weights}
            if averages
            else {}
        ),
        **({"products": products} if products else {}),
        **extra,
    }
    return record(
        store,
        table,
        result,
        {
            "outcome": outcome,
            "factors": factors,
            "products": [" x ".join(p) for p in products] or None,
            "averages": averages,
            "weights": weights if averages and weights != "equal" else None,
            "cluster": ", ".join(cluster),
            "model": model,
            "exposure": exposure,
            "order": order,
            "alike": alike or None,
            "where": where,
        },
        family,
    )


MOST_PRODUCTS = 5


def _products(products: list[list[str]] | None, factors: list[str]) -> list[list[str]]:
    out: list[list[str]] = []
    for one in products or []:
        if len(one) != 2 or one[0] == one[1]:
            raise PipelineError("A product takes two different factors, such as arm and sex.")
        if missing := [f for f in one if f not in factors]:
            raise PipelineError(f"'{missing[0]}' is in a product, so choose it as a factor, too.")
        if not any(set(one) == set(other) for other in out):
            out.append(list(one))
    if len(out) > MOST_PRODUCTS:
        raise PipelineError(f"Use at most {MOST_PRODUCTS} products. Each makes the others harder to read.")
    return out


def _design(
    store: Store,
    table: str,
    df: pl.DataFrame,
    factors: list[str],
    x: np.ndarray,
    terms: list[str],
    compared: dict[str, str],
    products: list[list[str]],
    known: dict[str, dict],
    where: str | None,
) -> tuple:
    """The columns of a regression with products, the names of those that the rows can tell apart, and checks."""
    from . import adjusted

    mains: dict[str, list[str] | None] = {
        f: [v for v in _levels(df[f]) if v != compared[f]] if f in compared else None for f in factors
    }
    design = adjusted.Design(mains, compared, x, [(a, b) for a, b in products])
    names, checks = list(terms), []
    for a, b in products:
        names += [f"{one} x {two}" for one in terms[design.places[a]] for two in terms[design.places[b]]]
        both = [f for f in (a, b) if mains[f] is not None]
        if len(both) == 2:
            pairs = df.group_by(both).len()
            if not _enough_together(store, table, both, where):
                raise PipelineError(
                    f"Some combinations of {a} and {b} hold fewer than {counted.least(store)} people, so their product "
                    "is not sent. A person can see it on Explore.",
                    "not_sent",
                )
            if empty := len(design.levels(a)) * len(design.levels(b)) - pairs.height:
                text = (
                    f"{empty} combination(s) of {a} and {b} have no rows, so nothing can be said about them."
                )
                checks.append(_check("empty combinations", False, text))
            if (few := int(pairs["len"].min())) < 5:
                text = f"A combination of {a} and {b} has only {few} row(s), so its numbers are rough."
                checks.append(_check("rows per combination", False, text))
        for f, other in ((a, b), (b, a)):
            at = (
                f"{other} = {codes.say(known, other, [compared[other]])[0]}"
                if other in compared
                else f"{other} = 0"
            )
            checks.append(_check(f"how to read {f}", True, f"The row of {f} alone holds where {at}."))
    return design, [names[i] for i in design.kept], checks


def _enough_together(store: Store, table: str, both: list[str], where: str | None) -> bool:
    """Whether every combination of two factors holds enough people for whoever asks."""
    if counted.least(store) is None:
        return True
    lf = filtered(store, table, where)[0].drop_nulls(both)
    try:
        kept = counted.enough(store, table, lf, both)
    except PipelineError:  # no combination has enough, or what is left would tell about those that have not
        return False
    return lf.select(pl.len()).collect().item() == kept.select(pl.len()).collect().item()


def _adjusted_averages(
    design, factor: str, fit, ratio: str | None, weights: str, known: dict[str, dict]
) -> tuple:
    """The averages of a factor's labels, and their pairs. `ratio` is odds for a chance and rate for counts. In a product with another factor that has labels, once for
    each of those, because one average over them would hide what the product is for."""
    from . import adjusted, families

    partner = next(
        (
            b if a == factor else a
            for a, b in design.products
            if factor in (a, b) and design.mains[b if a == factor else a] is not None
        ),
        None,
    )
    back = {"odds": scipy.special.expit, "rate": np.exp, None: float}[ratio]
    # With clusters, their number counts and not that of the rows, as in the table of the regression.
    few = getattr(fit, "df_resid_inference", None)
    plain = ratio == "odds" and not isinstance(fit, families.Fit)
    df = float(few) if few is not None else math.inf if plain else float(fit.df_resid)
    middles, pairs, checks = [], [], []
    for level in design.levels(partner) if partner else [None]:
        within = {partner: level} if partner else {}
        some, both = adjusted.averages(
            design, factor, fit.params, fit.cov_params(), df, 1 - LEVEL, weights=weights, within=within
        )
        place = f"{partner} = {codes.say(known, partner, [level])[0]}" if partner else None
        for one in some:
            one["group"] = codes.say(known, factor, [one["group"]])[0]
            if ratio and one["estimate"] is not None:  # from log-odds to chances, or to counts
                one["estimate"] = float(back(one["estimate"]))
                one["interval"] = [float(back(v)) for v in one["interval"]]
            middles.append(one | {"within": place})
        for one in both:
            one |= {k: codes.say(known, factor, [one[k]])[0] for k in ("first", "second")}
            if ratio:
                one[f"{ratio}_ratio"] = math.exp(one.pop("difference"))
                one["interval"] = [math.exp(v) for v in one["interval"]]
            pairs.append(one | {"within": place})
    others = [f for f, labels in design.mains.items() if labels is not None and f not in (factor, partner)]
    if gone := sum(one["estimate"] is None for one in middles):
        text = f"{gone} average(s) are missing, because they need a combination with too few rows."
        checks.append(_check("averages without rows", False, text))
    if others:
        how = "counts the same" if weights == "equal" else "counts as often as it is in the rows"
        checks.append(_check("averages", True, f"In the averages each label of {', '.join(others)} {how}."))
    return middles, pairs, checks


def _average_words(middles: list[dict], factor: str, outcome: str, yes: str | None) -> str:
    there = [one for one in middles if one["estimate"] is not None]
    if len(there) < 2:
        return ""
    high, low = (pick(there, key=lambda one: one["estimate"]) for pick in (max, min))

    def said(one: dict) -> str:
        value = f"{one['estimate']:.1%}" if yes else show(one["estimate"])
        return f"{value} for {factor} = {one['group']}" + (f" where {one['within']}" if one["within"] else "")

    what = f"the chance of '{yes}'" if yes else f"the average {outcome}"
    return f"With the others held equal, {what} runs from {said(low)} to {said(high)}. "


_REFERENCES = ("placebo", "control", "none", "no")


def usual_reference(levels: list[str]) -> str:
    """What the others are compared with, when nobody chose. `levels` has the most common one first."""
    plain = {level.strip().lower(): level for level in reversed(levels)}
    return next((plain[name] for name in _REFERENCES if name in plain), levels[0])


_CODES = re.compile(r"(cd|code|type|cat|group|year|month|week|weekday|day|hour|quarter)$", re.IGNORECASE)


def _said_yes(store: Store, table: str, outcome: str) -> str | None:
    """The answer that the models of a table give the chance of, so that a regression speaks of the same one."""
    from .training import get_split

    try:
        split = get_split(store)
    except PipelineError:
        return None
    mine = split["table"] == table and split["target"] == outcome and len(split["classes"] or []) == 2
    return split["classes"][1] if mine else None


def labels_and_pairs(df: pl.DataFrame, factors: list[str], products, known: dict):
    """Each factor with labels, then each product of two of them: its name, the label of every row, and a function that
    says such a label in words."""
    named = [f for f in factors if not core._is_numeric(df[f].dtype) or df[f].dtype == pl.Boolean]
    for f in named:
        yield f, df[f].cast(pl.String), lambda v, f=f: f"{f} = {codes.say(known, f, [v])[0]}"
    for a, b in products or ():
        if a in named and b in named:
            both = df.select(pl.concat_str(pl.col(a, b).cast(pl.String), separator="\x1f")).to_series()

            def say(v: str, a=a, b=b) -> str:
                one, two = v.split("\x1f")
                return f"{a} = {codes.say(known, a, [one])[0]} and {b} = {codes.say(known, b, [two])[0]}"

            yield f"{a} with {b}", both, say


def _every_group_has_both(
    df: pl.DataFrame,
    factors: list[str],
    y: np.ndarray,
    said: list[str],
    compared: dict[str, str],
    known: dict | None,
    named: bool,
    products: Sequence[list[str]] = (),
) -> None:
    """In a group with one outcome only, the odds are 0 or endless. The calculation then stops anywhere, and gives a
    number such as 0.000000000006 with a range from 0 to infinity. An assistant isn't told which group it is (`named`),
    because that says the outcome of everybody in it."""
    for f, label_of, say in labels_and_pairs(df, factors, products, known or {}):
        seen = pl.DataFrame({"label": label_of, "y": y}).group_by("label")
        seen = seen.agg(pl.col("y").sum().alias("yes"), pl.len().alias("rows")).sort("rows", "label")
        alone = seen.filter((pl.col("yes") == 0) | (pl.col("yes") == pl.col("rows")))
        if alone.is_empty():
            continue
        if not named:
            raise PipelineError(
                f"A group of {f} has only one outcome, so there is no odds ratio for it. A person can see on Explore "
                "which one it is. Join it with another label, or leave its rows out.",
                "separation",
            )
        label, yes, rows = alone.row(0)
        others = f" The same goes for {alone.height - 1} more." if alone.height > 1 else ""
        base = " All others are compared with it." if compared.get(f) == label else ""
        raise PipelineError(
            f"{'All' if yes else 'None'} of the {rows:,} row(s) with {say(label)} "
            f"{'have' if yes else 'has'} the outcome '{said[1]}', so there is no odds ratio for this group.{base}{others} "
            "Join it with another label, or leave its rows out.",
            "separation",
        )


def _code_checks(df: pl.DataFrame, factors: list[str]) -> list[dict]:
    """A code such as RACE_CD, 1 to 6, is easily taken for an amount."""
    out = []
    for f in factors:
        if df[f].dtype.is_integer() and _CODES.search(f) and 3 <= df[f].n_unique() <= 12:
            low, high = df[f].min(), df[f].max()
            text = (
                f"{f} is used as an amount, so the step from {low} to {high} counts as {high - low} times the step of "
                f"one. If its numbers are only labels, say so on the Data page under What {f} means."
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
        "df": float(few if (few := getattr(fit, "df_resid_inference", None)) is not None else fit.df_resid),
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
            fit = sm.Logit(y, x).fit(
                start_params=start, disp=0, maxiter=200, use_t=bool(covariance), **covariance
            )
    except (PerfectSeparationError, PerfectSeparationWarning, np.linalg.LinAlgError) as error:
        raise PipelineError(message, "separation") from error
    if not fit.mle_retvals.get("converged", True):
        raise PipelineError(
            "The calculation found no end, mostly because one group or one range of a number has a single outcome. "
            "Remove a factor or join its rare labels.",
            "separation",
        )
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
    products: Sequence[list[str]] = (),
    averages: str | None = None,
    weights: str = "equal",
    *,
    model: str | None = None,
    exposure: str | None = None,
    steps: list[str] | None = None,
    alike: bool = False,
    left_out: Sequence[str] = (),
) -> str:
    """`answer` is the one whose chance is modelled, when the outcome has two."""

    def quoted(name: str) -> str:
        return f"Q({name!r})"

    lines = list(left_out)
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
    of = dict(zip(factors, terms, strict=True))
    terms += [f"{of[a]}:{of[b]}" for a, b in products]
    left = quoted(outcome)
    if answer is not None:
        word = f"pl.col({outcome!r}).cast(pl.String)"
        lines.append(f"df = df.with_columns(({word} == {answer!r}).cast(pl.Int8).alias({outcome!r}))")
    fit = "fit()" if answer is not None else 'fit(cov_type="HC3", use_t=True)'
    if cluster:
        lines.append(f"clusters = {same_code(cluster)}.rank('dense').to_numpy()")
        fit = 'fit(cov_type="cluster", cov_kwds={"groups": clusters}, use_t=True)'
    if steps:
        places = {name: i for i, name in enumerate(steps)}
        lines.append(
            f"df = df.with_columns(pl.col({outcome!r}).cast(pl.String).replace_strict({places!r}, return_dtype=pl.Int64))"
        )
    more = [exposure] if exposure else []
    names = list(dict.fromkeys([outcome, *factors, *more]))
    head = _load(store, table, list(dict.fromkeys([outcome, *factors, *cluster, *more])), where)
    if model or alike:
        from . import kinds

        return (
            head.replace(
                "from scipy import stats\n",
                "import pandas as pd\nimport patsy\n\nfrom lowcodeml import families\n",
            )
            + "\n".join([*lines, f"data = pd.DataFrame(df.select({names!r}).to_dict(as_series=False))", ""])
            + kinds.code(
                f"{left} ~ " + " + ".join(terms), model, exposure, bool(cluster), alike, answer is not None
            )
            + (
                _averages_code(
                    averages,
                    factors,
                    references,
                    weights,
                    answer,
                    products,
                    own=True,
                    counts=model in ("poisson", "negative_binomial"),
                )
                if averages
                else ""
            )
        )
    head = head.replace(
        "from scipy import stats\n", "import pandas as pd\nimport statsmodels.formula.api as smf\n"
    )
    return (
        head
        + "\n".join([*lines, f"data = pd.DataFrame(df.select({names!r}).to_dict(as_series=False))", ""])
        + f"formula = {f'{left} ~ ' + ' + '.join(terms)!r}\n"
        + f"model = smf.{'ols' if answer is None else 'logit'}(formula, data).{fit}\nprint(model.summary())\n"
        + (_averages_code(averages, factors, references, weights, answer, products) if averages else "")
    )


def _averages_code(
    factor: str,
    factors: list[str],
    references: dict[str, str],
    weights: str,
    answer: str | None,
    products: Sequence[list[str]],
    own: bool = False,
    counts: bool = False,
) -> str:
    """The averages again, from what the model says of made-up rows with every combination."""
    labels = [f for f in factors if f in references]
    numbers = [f for f in factors if f not in references]
    with_it = [f for pair in products if factor in pair for f in pair if f != factor and f in references]
    by = [*with_it[:1], factor]
    out = "\n# The averages with the others held equal\nfrom itertools import product\n\n"
    out += f"labels = {labels!r}\n"
    if weights == "equal":
        out += "rows = pd.DataFrame(product(*(data[c].unique() for c in labels)), columns=labels)\n"
    else:
        out += f"rows = pd.concat([data[labels].assign(**{{{factor!r}: g}}) for g in data[{factor!r}].unique()])\n"
    if with_it:
        out += f"rows = rows.merge(data[{by!r}].drop_duplicates())  # only combinations that some row has\n"
    if numbers:
        out += f"for c in {numbers!r}:\n    rows[c] = data[c].mean()\n"
    if own:
        out += "rows['average'] = np.asarray(patsy.dmatrix(x.design_info, rows)) @ fit.params\n"
    else:
        out += f"rows['average'] = model.predict(rows{', which=' + repr('linear') if answer is not None else ''})\n"
    turn = "np.exp(means)" if counts else "1 / (1 + np.exp(-means))" if answer is not None else "means"
    out = ("import numpy as np\n" if answer is not None or own else "") + out
    return out + f"means = rows.groupby({by!r})['average'].mean()\nprint({turn})\n"


__all__ = [
    "compare_groups",
    "factor_matrix",
    "label_test",
    "mean_difference",
    "regression",
    "relate_categories",
    "relate_numbers",
]
