"""More ways to summarize several rows: percentiles, shares, ever and never, how much is blank. And what a column is, so
that an average of codes or a total of ages is not taken for a figure.

Some carry a value of their own behind an equals sign, as in percentile=90 or share=late.
"""

from __future__ import annotations

import math
import re
from typing import TYPE_CHECKING

from .portable import PipelineError
from .store_files import quoted

if TYPE_CHECKING:
    from .combine import _Link

SHARES = ("share", "ever", "never")  # of one label, or of yes
LIMITS = ("share_above", "share_below")
WITH_VALUE = (*SHARES, *LIMITS, "percentile")
PLAIN = ("range", "iqr", "filled", "share_blank", "days_between")
MEASURES = (*PLAIN, *LIMITS, "percentile", "ever", "never")
# DuckDB looks at the rows in a window anew for these, or a window holds rows that are not of the group.
BY_PAIRS = ("share_blank",)
FITS = {
    "number": ["range", "iqr", "percentile", *LIMITS, *SHARES, "filled", "share_blank"],
    "yes/no": ["ever", "never", "filled", "share_blank"],
    "date": ["days_between", "filled", "share_blank"],
    "text": ["ever", "never", "filled", "share_blank"],
}


def plain(measure: str) -> str:
    """share for "share=late", the share of one label."""
    way, sign, _ = measure.partition("=")
    return way if sign and way in WITH_VALUE else measure


def value_of(measure: str) -> str:
    return measure.partition("=")[2]


def _number(measure: str) -> float | None:
    try:
        number = float(value_of(measure))
    except ValueError:
        return None
    return number if math.isfinite(number) else None


def check(column: str, kind: str, measure: str) -> None:
    """Whether the value behind the equals sign is there, and makes sense for this column."""
    way, value = plain(measure), value_of(measure)
    if way in SHARES:
        if bool(value) != (kind != "yes/no"):
            whose = {"share": "Say whose share of {} it is", "ever": "Say what {} ever was"}
            whose["never"] = "Say what {} never was"
            raise PipelineError(
                f"{whose[way].format(column)}, such as {way}=late."
                if kind != "yes/no"
                else f"{column} is yes or no, and {way} is that of yes. Leave out the label."
            )
        if kind == "number" and _number(measure) is None:
            raise PipelineError(f"{column} holds numbers, so {way} needs one of them, such as {way}=1.")
    elif way in LIMITS and _number(measure) is None:
        raise PipelineError(f"Say the limit for {column} as a number, such as {way}=100.")
    elif way == "percentile":
        number = _number(measure)
        if number is None or not 0 < number < 100:
            raise PipelineError(f"A percentile of {column} lies between 0 and 100, such as percentile=90.")


def name_of(column: str, measure: str) -> str | None:
    way, value = plain(measure), value_of(measure)
    if way in WITH_VALUE and value:
        return f"{way}_{value}_{column}"
    return f"{measure}_{column}" if way in MEASURES else None


def figure(link: _Link, column: str, measure: str, alias: str, over: str) -> str:
    """One of these measures over a group, or over a window."""
    value, way = f"{alias}{quoted(column)}", plain(measure)
    if way == "filled":
        return f"count({value}){over}"
    if way == "share_blank":
        return f"avg(CASE WHEN {value} IS NULL THEN 1 ELSE 0 END){over}"
    if way == "days_between":
        moment = f"CAST({value} AS TIMESTAMP)" if column not in link.other.zoned else value
        return f"(epoch(max({moment}){over}) - epoch(min({moment}){over})) / 86400"
    if way == "range":
        value = f"CAST({value} AS HUGEINT)" if column in link.other.whole else value
        return f"max({value}){over} - min({value}){over}"
    if way == "iqr":
        return f"quantile_cont({value}, 0.75){over} - quantile_cont({value}, 0.25){over}"
    if way == "percentile":
        return f"quantile_cont({value}, {_number(measure) / 100!r}){over}"
    if way in LIMITS:
        test = f"{value} {'>' if way == 'share_above' else '<'} {_number(measure)!r}"
        return f"avg(CASE WHEN {value} IS NOT NULL THEN CAST({test} AS INTEGER) END){over}"
    is_it = same(link, column, measure, value)
    return f"{'bool_or' if way == 'ever' else 'NOT bool_or'}({is_it}){over}"


def same(link: _Link, column: str, measure: str, value: str) -> str:
    """Whether a value is the label that a share, ever or never is about."""
    if not (label := value_of(measure)):
        return value
    if link.right[column] == "number":
        return f"{value} = {_number(measure)!r}"
    return f"{value} = '" + label.replace("'", "''") + "'"


def told(column: str, how: str) -> str | None:
    """The beginning of the rule of a column, up to the rows that it comes from."""
    way, value = plain(how), value_of(how)
    if way not in MEASURES:
        return None
    return {
        "range": f"highest minus lowest {column} in",
        "iqr": f"range of the middle half of {column} in",
        "filled": f"number of rows with a value of {column} in",
        "share_blank": f"share of blanks of {column} in",
        "days_between": f"days between the first and the last {column} in",
        "percentile": f"percentile {value} of {column} in",
        "share_above": f"share of {column} above {value} in",
        "share_below": f"share of {column} below {value} in",
        "ever": f"whether {column} was ever {value or 'yes'} in",
        "never": f"whether {column} was never {value or 'yes'} in",
    }[way]


# ---- what a column is

_AMOUNT = (
    r"price|amount|cost|dose|dosage|qty|quantity|sales|revenue|paid|payment|turnover|profit|units?|volume|consumption|usage"
    r"|minutes|hours|duration|number_of|n_of|count|counts|total|points|goals|yards"
)
_RATES = r"conversion|churn|error|tax|interest|success|response|bounce|growth|click|open|return|occupancy|unemployment"
_SAYS = (  # by the words in the name, the first that fits
    ("age", r"age|ages|age_\w+"),
    ("temperature", r"temp|temperature|temp_\w+|celsius|fahrenheit"),
    ("year", r"year|yr|birth_?year"),
    ("place", r"lat|latitude|lon|lng|long|longitude"),
    ("share", rf"share|ratio|percent|percentage|pct|proportion|(?<![a-z]_)rate|(?:{_RATES})_rate"),
    ("amount", _AMOUNT),
)
_NAMED = [(what, re.compile(rf"(?:^|_)(?:{words})(?:_|$)")) for what, words in _SAYS]
WORDS = {
    "amount": "Amount",
    "age": "Age",
    "temperature": "Temperature",
    "year": "Year",
    "place": "Place on a map",
    "share": "Share",
    "number": "Number",
    "code": "Code",
    "id": "ID",
    "label": "Label",
    "yes/no": "Yes or no",
    "date": "Date",
    "order": "Order",
}
_MEANS = {  # what does not say anything, and why
    "code": (
        {
            *("average", "total", "median", "spread", "range", "iqr", "percentile", *LIMITS),
            *("lowest", "highest", "slope", "change", "first_to_last", "average_of"),
        },
        "{} may hold codes, such as 1 = left and 2 = right. A calculation with codes means nothing.",
    ),
    "id": (
        {
            *("average", "total", "median", "spread", "range", "iqr", "percentile", *LIMITS),
            *("lowest", "highest", "slope", "change", "first_to_last", "average_of"),
        },
        "{} names things. A calculation with such numbers means nothing.",
    ),
    "age": ({"total"}, "{} looks like an age. A total of ages mostly says how many rows there are."),
    "temperature": (
        {"total"},
        "{} looks like a temperature. A total of those mostly says how many rows there are.",
    ),
    "year": ({"total"}, "{} looks like a year. A total of years means nothing."),
    "place": ({"total"}, "{} looks like a place on a map. A total of those means nothing."),
    "share": ({"total"}, "{} looks like a share or a rate. Those cannot be added up."),
}


AS_CHOSEN = {  # what a function of DuckDB is called here
    "avg": "average",
    "mean": "average",
    "sum": "total",
    "median": "median",
    "min": "lowest",
    "max": "highest",
    "quantile_cont": "percentile",
    "quantile_disc": "percentile",
    "stddev": "spread",
    "stddev_samp": "spread",
    "stddev_pop": "spread",
}


def by_name(column: str) -> str:
    """What a number is, as far as its name says so. A heart rate is no share, and a tax rate is one."""
    name = re.sub(r"(?<=[a-z0-9])(?=[A-Z])|[^A-Za-z0-9]+", "_", column).lower()
    return next((what for what, words in _NAMED if words.search(name)), "number")


def doubt(what: str, column: str, measure: str) -> str | None:
    """Why a summary is not suggested for a column, in a sentence. It can still be chosen."""
    some, why = _MEANS.get(what, ((), ""))
    return why.format(column) if plain(measure) in some else None


def doubts(what: str, column: str) -> dict[str, str]:
    some, why = _MEANS.get(what, ((), ""))
    return {m: why.format(column) for m in sorted(some)}


def blank_words(blank: int, alone: int, name: str = "", made_up: bool = True) -> str:
    """get a blank, because they have one row. `alone` of them have one with all values, and `made_up` says that a person wrote it."""
    out = f"get{'s' if blank == 1 else ''} a blank{f' in {name}' if name else ''}"
    if alone == blank:
        return f"{out}, because {'it has' if blank == 1 else 'they have'} one row"
    other = "because a value is missing or something is divided by zero" if made_up else ""
    if not alone:
        return f"{out}, {other}" if other else out
    return f"{out}, {alone:,} of them because of one row alone{f' and the others {other}' if other else ''}"
