"""Rows that belong together: several rows of one customer, rows in the order of time, and copies.

When such rows stand on both sides of a split, a model is tested on what it has already seen. The app does not
regroup rows by itself. It asks one question at a time, and remembers the answer.
"""

import re

import numpy as np
import polars as pl

from . import data as tables
from . import portable as core
from . import store_files
from .portable import ROW
from .project import Store
from .words import listed

FEWEST_VALUES = 20  # a column with fewer different values holds labels, such as a category
FEWEST_SHARE = 0.05  # of the rows that share their value with another row
SAMPLE = 50_000  # rows that the comparison within values looks at; the rows of one value stay together
STEADY = 0.9  # of the spread of a column that lies between the values, not within them
MOST_NAMES, MOST_COLUMNS = 20, 60  # columns that are looked at when no name says what a row is about
FEWEST_MOMENTS = 10
SURELY = 10  # times as many equal rows as chance makes, or nobody is called a copy
PERHAPS = 2  # times as many, and their number is told, because the table alone cannot say what they are
ENOUGH_PAIRS = 100  # pairs of rows that are the same in some columns, to say how often they are in one more
USUAL = (
    0.02  # of the rows have a value that says nothing about one of them, when no other value is more common
)
FEW_STATES, MOST_TIMES = (
    10,
    20,
)  # states that come back three times or more; a copied row is not there so often
COPIED = 0.01  # from this share of the test rows on, copies of rows to learn from are told
_THINGS = re.compile(
    r"^(patient|subject|person|player|customer|client|user|member|student|employee|household|participant)"
    r"([ _.-]?(no|nr|num|number|name|code|key))?$",
    re.IGNORECASE,
)
_TIMES = re.compile(
    r"(^|[^a-z])(year|yr|quarter|semester|term|season|month|ym|yyyymm|week|weekday|day|date|hour|minute|second|time|"
    r"period|cycle|wave|round|epoch|tick)s?([^a-z]|$)",
    re.IGNORECASE,
)
_BIRTH = re.compile(r"birth|born|dob([^a-z]|$)", re.IGNORECASE)


def related_rows(store: Store, table: str, progress=lambda stage, share=None: None) -> dict:
    """What may put rows that belong together on both sides of a split: `questions` in the order to answer them, and
    `copies`, the number of rows that repeat another one in all but the columns `beside`. With `unsure` they may as well
    be different things with the same values. Only the first question needs
    an answer now: "Yes" is a use for the column (`use`), "No" is `set_independent`."""
    entry = store.table_entry(table)
    roles, said = entry["roles"], entry.get("independent", [])
    by_role = {r: c for c, r in roles.items()}
    lf = store_files.scan(tables.view_path(store, table))
    questions: list[dict] = []
    if "group" not in by_role and "time" not in by_role:
        progress("Looking for rows that belong together", 0.0)
        questions += _repeats(store, table, lf, roles, said)
        progress("Looking for an order in time", 0.6)
        questions += _later(store, table, lf, roles, said, [q["column"] for q in questions])
    progress("Looking for repeated rows", 0.8)
    sums = _checksums(store, table)
    out = {"table": table, "questions": questions, "independent": said}
    out["copies"] = 0 if sums is None else len(sums) - sums.n_unique()
    if out["copies"]:
        kind = equal_rows(store, table, out["copies"])
        out |= {"copies": 0} if kind is None else {"unsure": True} if kind == "unsure" else {}
    there = lf.collect_schema()
    beside = [c for c in tables.beside_rows(store, table) if c in there]
    return out | ({"beside": beside} if beside and out["copies"] else {})


def _checksums(store: Store, table: str, apart: list[str] | None = None) -> pl.Series | None:
    """One number per row, the same for rows that are copies, `apart` from more columns than those beside the rows."""
    lf = store_files.scan(tables.view_path(store, table), exact=True)  # an hour apart in autumn is no copy
    beside = [*tables.beside_rows(store, table), *(apart or [])]
    columns = [c for c in lf.collect_schema() if c != ROW and c not in beside]
    if not columns:
        return None
    return lf.select(pl.struct(columns).hash().alias("h")).collect(engine="streaming")["h"]


def equal_rows(store: Store, table: str, repeated: int) -> str | None:
    """What to say of so many rows that repeat another one, for cleaning, the split and the result alike: "copies", or
    "unsure" when only a person can know, or None. Without a column that numbers the rows nothing says that they are
    different things, so their number is always told."""
    lf, beside = (
        store_files.scan(tables.view_path(store, table), exact=True),
        tables.beside_rows(store, table),
    )
    times = _times_chance(lf, [c for c in lf.collect_schema() if c != ROW and c not in beside], repeated)
    if times >= SURELY:
        return "copies"
    return "unsure" if times >= PERHAPS or not beside else None


def _times_chance(lf: pl.LazyFrame, columns: list[str], repeated: int) -> float:
    """How many times as many rows are the same as chance makes, up to `SURELY`. In a survey with three questions many
    people give the same answers. 0 where so many are the same that they are kinds of rows, and no copies.

    Columns go together, such as age and year of birth, or two marks and their total. So each column counts with its
    highest chance of being the same in two rows that are the same in some columns before it. Only the different rows
    are looked at: copies would make their own values look usual."""
    rows = lf.select(pl.len()).collect(engine="streaming").item()
    if 2 * repeated > rows:  # a few kinds of rows over and over, such as sales with only product and price
        return 0.0
    # Under numbers, because a table can have a column named "len" or "count", as the counts below are.
    lf = lf.select(pl.col(c).alias(f"{i}") for i, c in enumerate(columns))
    columns = [f"{i}" for i in range(len(columns))]
    repeated = _telling(lf, columns, rows)
    if not repeated:
        return 0.0
    some = lf.select(columns).gather_every(rows // SAMPLE + 1).collect(engine="streaming").unique()

    every = max(some.height * (some.height - 1), 1)

    def pairs(by: list[str]) -> float:
        """The share of pairs of rows that are the same in these columns."""
        counts = some.group_by(by).len()["len"].cast(pl.Float64)
        return float((counts * (counts - 1)).sum()) / every

    def times(same: float) -> float:
        return repeated / max(rows * -np.expm1(-same * rows), 1e-9)

    alone = {c: pairs([c]) for c in columns}
    both, before = 1.0, []
    for c in sorted(columns, key=alone.__getitem__):  # those that tell most first, so few pairs are looked at
        chance, known = alone[c], []
        while left := [b for b in before if b not in known]:
            tried = [(pairs([*known, b, c]), pairs([*known, b]), b) for b in left]
            tried = [(same / of, b) for same, of, b in tried if of * every >= ENOUGH_PAIRS]
            if not tried or max(tried)[0] < 1.2 * chance:
                break
            chance, name = max(tried)
            known.append(name)
        both *= min(chance, 1.0)
        if times(both) >= SURELY:
            return float(SURELY)
        before.append(c)
    return float(times(both))


def _telling(lf: pl.LazyFrame, columns: list[str], rows: int) -> int:
    """How many rows repeat another one that says something about its thing. Empty forms are the same because nobody
    filled them in, and machines at rest because nothing happens. The same few states also come back many times."""
    some = lf.select(columns).gather_every(rows // SAMPLE + 1).collect(engine="streaming")
    usual = {c: some[c].drop_nulls().value_counts(sort=True).head(1) for c in columns}
    usual = {c: v[c][0] for c, v in usual.items() if len(v) and v["count"][0] >= USUAL * some.height}
    says = [
        pl.col(c).ne_missing(pl.lit(usual[c], some.schema[c])) & pl.col(c).is_not_null()
        if c in usual
        else pl.col(c).is_not_null()
        for c in columns
    ]
    each = lf.select(*columns, told=pl.sum_horizontal(says)).group_by(columns)
    kinds = each.agg(pl.len().alias("n"), pl.col("told").first()).filter(pl.col("n") > 1)
    kinds = kinds.filter(pl.col("told") > max(1, len(columns) // 5)).collect(engine="streaming")
    more = kinds["n"].cast(pl.Int64) - 1
    each = more.sum() / max(len(more), 1)
    if (each >= 3 and len(more) <= max(FEW_STATES, rows // 100)) or (
        each >= 1.3 and _nearly_all(kinds, columns)
    ):
        return 0
    return int(more.filter(more <= MOST_TIMES).sum())


def _nearly_all(kinds: pl.DataFrame, columns: list[str]) -> bool:
    """Whether half of these rows are the same as another one in all columns but one, as states are with either answer."""
    near = pl.Series([False]).new_from_index(0, kinds.height)
    for c in columns:
        rest = [o for o in columns if o != c]
        near |= kinds.select(pl.len().over(rest) > 1).to_series() if rest else near
    return near.mean() >= 0.5


def copied_tests(
    store: Store, table: str, used: pl.Series, test: np.ndarray, apart: list[str] | None = None
) -> int:
    """How many test rows are copies of a row that models learn from. `used` says which rows of the table have a target,
    and `test` which of those are test rows."""
    sums = _checksums(store, table, apart)
    if sums is None:
        return 0
    sums = sums.filter(used)
    held = pl.Series(test)
    return int(sums.filter(held).is_in(sums.filter(~held).unique().implode()).sum())


def under_new_numbers(
    store: Store, table: str, used: pl.Series, test: np.ndarray, group: str | None
) -> str | None:
    """What to say when rows were added once more under new numbers, such as another patient number. The number makes
    them different, so nothing else shows that a test row has a twin among the rows to learn from. It is the `group`
    that keeps rows together, or the Id."""
    lf = store_files.scan(tables.view_path(store, table), exact=True)
    there, beside = lf.collect_schema().names(), tables.beside_rows(store, table)
    # What is no input does not tell two rows apart for a model.
    ids = [c for c, role in store.table_entry(table)["roles"].items() if role in ("id", "group")]
    few = tables.few_values(
        store, table
    )  # labels, such as admission_type_id with 8 values, say something of a row
    ids += [c for c in there if group and tables.names_rows(c) and c not in few]
    apart = [c for c in there if c not in beside and (c == group or c in ids)]
    if not apart:
        return None
    columns = [c for c in there if c != ROW and c not in beside and c not in apart]
    tested = int(test.sum())
    if not columns or not tested or not (copied := copied_tests(store, table, used, test, apart)):
        return None
    if copied < COPIED * tested:
        return None
    # The same values again under one number, such as two visits without a change, are no copies.
    lf = lf.unique([*([group] if group else apart), *columns], keep="first", maintain_order=True)
    rows, kinds = lf.select(pl.len(), pl.struct(columns).n_unique().alias("__kinds")).collect().row(0)
    if _times_chance(lf, columns, rows - kinds) < PERHAPS:
        return None
    return (
        f"{copied:,} of {tested:,} test rows are the same as a row that models learn from, apart from {listed(apart)}. If "
        "they are the same things under new numbers, scores look too good: remove repeated rows on the Data page, "
        "compare them without these columns, and split again. If they are different things, leave them."
    )


def told_copies(warnings: list[str]) -> list[str]:
    """What the warnings of a split say of copies among its test rows."""
    return [w for w in warnings if "test rows are the same as a row that models learn from" in w]


def copied_words(copied: int, tested: int, unsure: bool) -> str:
    said = f"{copied:,} of {tested:,} test rows are the same as a row that models learn from"
    if unsure:
        return (
            f"{said}. If they are copies, scores look too good: remove repeated rows on the Data page and split again. If "
            "they are different things with the same values, such as two people with the same answers, leave them."
        )
    return (
        f"{said}, so scores can look too good. "
        "Remove repeated rows on the Data page and split again, unless different things can really have the same values."
    )


def set_independent(
    store: Store, table: str, columns: list[str], revision: int | None = None, independent: bool = True
) -> dict:
    """Remember that rows with the same value of a column, or later ones by it, have nothing to do with each other, so
    that nobody is asked again. With `independent` false that answer is taken back."""
    tables._check_columns(
        columns,
        {**tables.table_types(store, table), **dict.fromkeys(tables.derived_columns(store, table), "")},
    )
    before = store.table_entry(table).get("independent", [])
    now_ = (
        list(dict.fromkeys([*before, *columns])) if independent else [c for c in before if c not in columns]
    )
    if now_ != before:
        store.update(lambda m: m["tables"][table].update(independent=now_), revision)
        words = "rows called independent" if independent else "no longer called independent"
        store.audit(words, table=table, columns=[c for c in columns if (c in before) != independent])
    return {"independent": now_}


def still_open(store: Store, split: dict) -> str | None:
    """What is wrong with the rows a model was validated on, in a sentence, or "" when nothing is. None for a split
    that was made before anybody looked. `split` comes from `get_split`, which leaves out what was answered."""
    if "related" not in split:
        return None
    entry = store.manifest()["tables"].get(split["table"], {})
    for question in split["related"]["questions"]:
        column = question["column"]
        if entry.get("roles", {}).get(column) == question["use"]:
            return f"{column} has the use {question['use']} now, but this model was checked without it. Set test rows aside again."
        return f"Not answered: {question['question']} {question['text']}"
    return ""


def _repeats(store: Store, table: str, lf: pl.LazyFrame, roles: dict, said: list[str]) -> list[dict]:
    """One question per column whose name says what a row is about, or else the one that most of the others follow."""
    schema = lf.collect_schema()
    numbers = tables.row_numbers(store, table)
    usable = [c for c in schema if c != ROW and roles.get(c) not in ("target", "event") and c not in numbers]
    kinds = tables.table_types(store, table)
    named = [
        c
        for c in usable
        if roles.get(c) == "id"
        or (
            (tables.names_rows(c) or _THINGS.match(c))
            and roles.get(c) is None
            and kinds.get(c) not in core.LABEL_TYPES
        )
    ]
    rest = [c for c in usable if c not in named and roles.get(c) != "ignore"]
    words = [c for c in rest if schema[c] == pl.String]
    # A number can name a school as well. Its size then says nothing, which `_names` checks.
    # A fix can have made text of what the file holds as numbers.
    numbers = [
        c
        for c in rest
        if kinds.get(c) in core.WHOLE_TYPES and schema[c].is_integer() and not _TIMES.search(c)
    ]
    if (
        numbers
    ):  # years are no names either, whatever the column is called, and neither are 202401 and 20240131
        ends = lf.select(_says_when(pl.col(c)).all().alias(c) for c in numbers).collect(engine="streaming")
        numbers = [c for c, years in zip(numbers, ends.row(0), strict=True) if not years]
    counts = _partners(lf, [*named, *words[:MOST_NAMES], *([] if named else numbers[:MOST_NAMES])])
    if not counts:
        return []
    others = [c for c in usable if c not in counts and roles.get(c) != "ignore"][:MOST_COLUMNS]
    found = []
    for column, seen in counts.items():
        # A whole number that repeats may be what holds still, such as the beds of a ward.
        held = [*others, *(c for c in counts if c != column and (column in numbers or c in numbers))]
        found.append({"column": column, **seen, "steady": _steady(lf, column, held, schema)})
        if column in numbers and len(found[-1]["steady"]) >= 2:
            found[-1]["steady"] = _names(lf, column, found[-1]["steady"], schema)
    by_name = [f for f in found if f["column"] in named]
    by_name.sort(key=lambda f: (roles.get(f["column"]) != "id", -len(f["steady"]), -f["different"]))
    alike = [f for f in found if f["column"] not in named and len(f["steady"]) >= 2]
    alike.sort(key=lambda f: (f["column"] in numbers, -len(f["steady"]), -f["different"]))
    if alike and alike[0]["column"] in numbers and not by_name:
        # A class lies inside one school. Rows of a school then share more than those of a class, so the school is asked.
        around = [
            f
            for f in alike[1:]
            if f["different"] < alike[0]["different"]
            and 2 * len(f["steady"]) >= len(alike[0]["steady"])
            and _holds(lf, f["column"], alike[0]["column"], alike[0]["steady"])
        ]
        # What is known of a school, such as its size, holds its classes as well, but has no more values than schools.
        alike = [max(around, key=lambda f: f["different"])] if around else alike
    return [
        _ask(f, f["column"] in numbers)
        for f in [*by_name, *(alike[:1] if not by_name else [])]
        if f["column"] not in said
    ]


def _holds(lf: pl.LazyFrame, outer: str, inner: str, steady: list[str]) -> bool:
    """Whether all rows of one value of `inner` have the same value of `outer`, and `outer` names something itself: two
    or more of the columns that are `steady` in `inner` never change within it. Two schools can have the same size, and
    the rest then differs."""
    held = [pl.col(c).drop_nulls().n_unique().alias(c) for c in steady if c != outer]
    never = lf.group_by(outer).agg(held).drop_nulls(outer).select((pl.exclude(outer) <= 1).all())
    if len(held) < 2 or sum(never.collect(engine="streaming").row(0)) < 2:
        return False
    each = lf.select(a=inner, b=outer).drop_nulls().group_by("a").agg(pl.col("b").n_unique())
    return bool(each.select((pl.col("b") == 1).all()).collect(engine="streaming").item())


def _says_when(value: pl.Expr) -> pl.Expr:
    """Whether whole numbers are years, years with a month, or days written without dashes."""
    last, before = value % 100, value // 100 % 100
    return (
        value.is_between(1800, 2100)
        | (value.is_between(180001, 210012) & last.is_between(1, 12))
        | (value.is_between(18000101, 21001231) & before.is_between(1, 12) & last.is_between(1, 31))
    )


def _ask(found: dict, number: bool = False) -> dict:
    column, each = found["column"], found["rows"] / found["different"]
    held = found.pop("steady")
    times = f"{each:.0f} rows each" if each >= 2 else f"{found['partners']:.0%} of the rows share theirs"
    seen = f" {' and '.join(held[:2])} hardly change within one." if len(held) > 1 else ""
    return {
        **found,
        "steady": held,
        "use": "group",
        "question": f"Keep the rows of each {column} together?",
        "text": f"{column} repeats, {times}.{seen} If one {column} is on both sides, scores look too good."
        + (f" If {column} counts time, such as weeks, give it the use Time instead." if number else ""),
    }


def _partners(lf: pl.LazyFrame, columns: list[str]) -> dict[str, dict]:
    """The columns where enough rows share their value with another row."""
    if not columns:
        return {}
    rough = lf.select(pl.col(c).approx_n_unique().alias(c) for c in columns)
    rough = rough.collect(engine="streaming").row(0, named=True)
    out = {}
    for column in columns:
        if rough[column] < FEWEST_VALUES * 0.8:
            continue
        each = lf.select(pl.col(column).alias("v")).drop_nulls().group_by("v").agg(pl.len().alias("n"))
        n = pl.col("n")
        rows, different, shared = (
            each.select(n.sum(), n.len().alias("d"), n.filter(n > 1).sum().alias("s"))
            .collect(engine="streaming")
            .row(0)
        )
        if different >= FEWEST_VALUES and shared >= FEWEST_SHARE * rows:
            out[column] = {"rows": rows, "different": different, "partners": shared / rows}
    return out


def _steady(lf: pl.LazyFrame, column: str, others: list[str], schema: pl.Schema) -> list[str]:
    """The columns that hold still within one value: at least 90% of their spread lies between the values."""
    rows = lf.select(pl.len()).collect().item()
    picked = lf.select(column, *others).filter(pl.col(column).is_not_null())
    if rows > SAMPLE:  # whole values, never a part of the rows of one
        picked = picked.filter(pl.col(column).hash(7) % 1000 < max(1, 1000 * SAMPLE // rows))
    df = picked.collect(engine="streaming")
    if df.is_empty():
        return []
    codes = df[column].rank("dense").to_numpy().astype(int) - 1
    groups = int(codes.max()) + 1
    out = []
    for other in others:
        values = df[other]
        known = values.is_not_null().to_numpy()
        n, inside = int(known.sum()), codes[known]
        sizes = np.bincount(inside, minlength=groups)
        free = n - int((sizes > 0).sum())  # rows beyond the first of each value
        if free < FEWEST_VALUES:
            continue
        values = values.drop_nulls()
        if values.dtype == pl.String:
            # The chance that two rows differ: within one value, and anywhere.
            kinds = values.rank("dense").to_numpy().astype(np.int64) - 1
            total = 1 - float((np.bincount(kinds) / n) ** 2 @ np.ones(kinds.max() + 1))
            pairs = np.unique(inside.astype(np.int64) * (int(kinds.max()) + 1) + kinds, return_counts=True)
            alike = np.bincount(pairs[0] // (int(kinds.max()) + 1), pairs[1].astype(float) ** 2, groups)
            within = (
                float((sizes - np.divide(alike, sizes, where=sizes > 0, out=np.zeros(groups))).sum()) / free
            )
        else:
            # Ranks, so that a few huge values do not make up the whole spread.
            x = values.to_physical().cast(pl.Float64).rank().to_numpy()
            x = x - x.mean()
            total = float(x @ x) / max(n - 1, 1)
            sums = np.bincount(inside, x, groups)
            within = (float(x @ x) - float((sums**2 / np.maximum(sizes, 1)).sum())) / free
        if np.isfinite(total) and total > 0 and within <= (1 - STEADY) * total:
            out.append(other)
    return out


def _names(lf: pl.LazyFrame, column: str, steady: list[str], schema: pl.Schema) -> list[str]:
    """The steady columns that do not follow the size of a number. Age and year of birth go together because both are
    amounts; the size of a school has nothing to do with its number."""
    first = lf.filter(pl.col(column).is_not_null()).group_by(column).agg(pl.col(steady).drop_nulls().first())
    each = first.sort(column).collect(engine="streaming")
    out = []
    for other in steady:
        values = each[other].drop_nulls()
        if len(values) < FEWEST_VALUES:
            continue
        if schema[other] == pl.String:  # how often neighbours differ, beside any two
            shares = values.rename("v").value_counts()["count"].to_numpy() / len(values)
            near, any_ = float((values != values.shift())[1:].mean()), 1 - float(shares @ shares)
        else:
            x = values.to_physical().cast(pl.Float64).rank().to_numpy()
            near, any_ = float(np.abs(np.diff(x)).mean()), (len(x) + 1) / 3
        if near > 0.5 * any_:
            out.append(other)
    return out


def _later(
    store: Store, table: str, lf: pl.LazyFrame, roles: dict, said: list[str], things: list[str]
) -> list[dict]:
    """Whether a model will be used on later rows, when a date or a number says which rows are later. `things` are
    columns that name what a row is about: a file can be sorted by them, and that is no order in time."""
    schema = lf.collect_schema()
    usable = [c for c in schema if c != ROW and roles.get(c) in (None, "feature")]
    days = [c for c in usable if schema[c].is_temporal() and schema[c] != pl.Time and not _BIRTH.search(c)]
    if any(c in said for c in days):
        return []  # the question was about the model, whichever date it was asked with
    if days:
        many = (
            lf.select(pl.col(c).n_unique().alias(c) for c in days)
            .collect(engine="streaming")
            .row(0, named=True)
        )
        days = [c for c in days if many[c] >= FEWEST_MOMENTS]
    if days:
        return [_when(days[0], days, f"{days[0]} says when each row happened.")]
    left = {*tables.left_out(store, table), *things}
    numbers = [c for c in usable if schema[c].is_numeric() and c not in left]
    if not numbers:
        return []
    seen: dict = {}
    for i in range(0, len(numbers), 500):  # thousands of columns in one query need many gigabytes
        some = numbers[i : i + 500]
        seen |= (
            lf.select(pl.col(c).diff().alias(c) for c in some)
            .select(
                *((pl.col(c) < 0).sum().alias(f"{c} falls") for c in some),
                *((pl.col(c) > 0).sum().alias(f"{c} rises") for c in some),
                pl.len().alias("rows"),
            )
            .collect()
            .row(0, named=True)
        )
    rising = [
        c
        for c in numbers
        if seen[f"{c} rises"] >= 2 * FEWEST_MOMENTS and seen[f"{c} falls"] < 0.01 * seen["rows"]
    ]
    if any(c in said for c in rising):
        return []
    # In a file that is sorted by the number of a school, the numbers of its pupils rise too.
    sorted_by = [c for c in things if schema[c].is_numeric() and _rises(lf, c)]
    if sorted_by:
        rising = [c for c in rising if _TIMES.search(c)]
    return [_when(rising[0], rising, f"{rising[0]} rises with the rows, as time does.")] if rising else []


def _rises(lf: pl.LazyFrame, column: str) -> bool:
    step = lf.select(pl.col(column).cast(pl.Float64).diff().alias("d"))
    return bool(step.select((pl.col("d") < 0).mean() < 0.01).collect().item())


def _when(column: str, choices: list[str], seen: str) -> dict:
    return {
        "column": column,
        "choices": choices,
        "use": "time",
        "question": "Will the model be used on later rows?",
        "text": f"{seen} Then the test rows should be the last ones by {column}, or scores can look too good.",
    }


def few_copies(store: Store, table: str, marked: str | None, asked: list[str]) -> list[str]:
    """Columns that name each row, except for a few that are there twice."""
    said = []
    for column, (rows, different) in tables.repeated_names(store, table, marked).items():
        if different >= 0.9 * rows and column not in asked:
            said.append(
                f"{rows - different:,} rows repeat a value of '{column}'. A copy can end up on both sides of the split, so "
                f"scores can look too good. Remove rows with the same {column}, or give it the use Group."
            )
    return said
