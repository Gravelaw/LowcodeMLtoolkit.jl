"""The pipeline itself: from a data file to predictions.

RULE: import nothing from lowcodeml here. This file is stored with every run and copied unchanged into
every exported project, which is why the app and the exported script cannot give different answers.
Only the standard library, numpy, polars, scipy, scikit-learn, lightgbm, xgboost and catboost are allowed.

Two kinds of step, never mixed:
  table steps  (derive, filter, replace, fill, blank, tidy, letters, drop_missing, dedupe, python) run before the split and learn nothing from data
  preparation  (impute, limit, bend, encode, select, combine, scale) learns from training rows only
"""

from __future__ import annotations

import ast
import base64
import bisect
import contextlib
import difflib
import hashlib
import importlib.util
import inspect
import itertools
import json
import keyword
import math
import os
import re
import sys
import tempfile
import threading
import unicodedata
import warnings
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from functools import lru_cache, partial
from pathlib import Path
from types import ModuleType
from typing import Any, Literal, NamedTuple

import numpy as np
import polars as pl

FORMAT = 1
MEANT = (
    3  # the format of a model that follows what its columns mean, or reads types that older apps do not know
)
LISTED = (
    4  # the format of a model with an answer for categories that only the dictionary knew when it was trained
)
CORRECTED = 2  # the format of a model with a step that older apps do not know: they would give wrong answers
ROW = "__row"
FOLD = "__fold"
TEST = -1  # fold number of rows set aside for the final evaluation

NULL_TOKENS = ["", "na", "n/a", "nan", "null", "none", "#n/a", "-", "?"]
# Every way to write them in small and capital letters: looking a value up is faster than changing its case.
_NULL_SPELLINGS = sorted(
    {"".join(s) for token in NULL_TOKENS for s in itertools.product(*({c, c.upper()} for c in token))}
)
_BLANKS = pl.lit(
    pl.Series(_NULL_SPELLINGS)
).implode()  # made once: a wide table asks for it thousands of times
YES, NO = ("true", "t", "yes", "y", "1"), ("false", "f", "no", "n", "0")  # how files write a boolean column


class Type(NamedTuple):
    """What the app knows of a column type. Its family says what can be done with it, the rest what it is called in the
    libraries and how a file writes it. Types of one family are stored in the same way: the first one is `called` what
    people choose, and the others only differ in how a file writes them, such as in the `example`."""

    words: str
    family: str
    polars: pl.DataType
    duckdb: str
    written: str = ""
    called: str = ""
    example: str = ""
    read_as: str = ""  # the type that models and tests see in its place


ZONED = "datetime:"  # and the name of a time zone behind it, such as datetime:Europe/Berlin


@lru_cache(maxsize=1000)
def zone_of(kind: str) -> str | None:
    """The time zone in the name of a type, if there is such a zone. Polars has a list of its own, also on Windows."""
    zone = kind.removeprefix(ZONED) if isinstance(kind, str) and kind.startswith(ZONED) else None
    if not zone or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_+/-]*", zone):
        return None
    try:
        pl.select(pl.lit(0).cast(pl.Datetime("us", "UTC")).dt.convert_time_zone(zone))
    except pl.exceptions.PolarsError:
        return None
    return zone


def no_zone(kind: str) -> bool:
    """Whether a type is a date and time of which nobody said where it was."""
    return kind == ZONED[:-1]


class _Named(dict):
    """What is known by the name of a type. The types with a time zone are not listed, because there are hundreds."""

    def __init__(self, known: dict, make: Callable[[str], Any]):
        super().__init__(known)
        self.make = make

    def __contains__(self, kind: object) -> bool:
        return super().__contains__(kind) or zone_of(kind) is not None

    def __missing__(self, kind: str) -> Any:
        if zone := zone_of(kind):
            return self.make(zone)
        raise KeyError(kind)


class _Kinds(frozenset):
    """Some types. One with a time zone is in it when `datetime` is."""

    def __contains__(self, kind: object) -> bool:
        return super().__contains__(kind) or (super().__contains__("datetime") and zone_of(kind) is not None)


def _in_zone(zone: str) -> Type:
    return Type(
        f"date and time in {zone}",
        *("moment", pl.Datetime("us", zone), "TIMESTAMP WITH TIME ZONE"),
        called=f"Date and time in {zone}",
    )


# The one list of types. Code that asks what a type can do asks the sets below it, so a new type needs one line here.
REGISTER: dict[str, Type] = {
    "integer": Type("whole numbers", "whole", pl.Int64(), "BIGINT", called="Whole number"),
    "number": Type(
        "decimal numbers", "decimal", pl.Float64(), "DOUBLE", called="Decimal number", example="1200.50"
    ),
    "amount": Type(
        "numbers written with symbols, such as $1,200.50 or 12%",
        "decimal",
        pl.Float64(),
        "DOUBLE",
        "symbols",
        example="$1,200.50 or 12%",
    ),
    "amount_comma": Type(
        "numbers with a decimal comma, such as 1.200,50 or € 12,5",
        "decimal",
        pl.Float64(),
        "DOUBLE",
        "decimal comma",
        example="€ 1.200,50 or 12,5",
    ),
    "boolean": Type("yes or no", "yes or no", pl.Boolean(), "BOOLEAN", called="True or false"),
    "date": Type(
        "dates written year first, or with month names",
        "date",
        pl.Date(),
        "DATE",
        called="Date",
        example="2024-12-31 or 31 Dec 2024",
    ),
    "date_dmy": Type(
        "dates written day first, 31/12/2024", "date", pl.Date(), "DATE", "day first", example="31/12/2024"
    ),
    "date_mdy": Type(
        "dates written month first, 12/31/2024",
        "date",
        pl.Date(),
        "DATE",
        "month first",
        example="12/31/2024",
    ),
    "datetime": Type(
        "date and time; time zones are converted to UTC",
        "moment",
        pl.Datetime("us"),
        "TIMESTAMP",
        called="Date and time",
    ),
    "category": Type("labels with a limited set of values", "label", pl.String(), "VARCHAR", called="Label"),
    "text": Type(
        "free text or codes, kept exactly as written", "text", pl.String(), "VARCHAR", called="Text"
    ),
}
# Exact decimals, by the number of places. Ten times 0.10 is 1.00 in them, and 0.9999999999999999 in Float64. The digits
# leave room for sixteen before the point with two places, and fit a whole number of 64 bits, which is fast.
PLACES, DIGITS = range(1, 10), 18
for _places in PLACES:
    _exact = pl.Decimal(DIGITS, _places)
    for _name, _new in (("number", "decimal"), ("amount", "amount"), ("amount_comma", "amount_comma")):
        _like = REGISTER[_name]
        REGISTER[f"{_new}_{_places}"] = Type(
            f"{_like.words}, exact to {_places} place{'s' if _places > 1 else ''}",
            *("exact", _exact, f"DECIMAL({DIGITS},{_places})", _like.written),
            called="" if _like.written else f"Exact decimal, {_places} place{'s' if _places > 1 else ''}",
            example=_like.example,
            read_as=_name,
        )
# Smaller numbers, as other programs keep them. The app calculates in Int64 and Float64, because 100 + 100 is -56 in
# Int8. The size says which values fit, and what a written file holds.
for _dtype, _sql in (
    *((pl.Int8(), "TINYINT"), (pl.Int16(), "SMALLINT"), (pl.Int32(), "INTEGER")),
    *((pl.UInt8(), "UTINYINT"), (pl.UInt16(), "USMALLINT"), (pl.UInt32(), "UINTEGER")),
):
    _low, _high = pl.select(_dtype.min().alias("low"), _dtype.max().alias("high")).row(0)
    REGISTER[str(_dtype).lower()] = Type(
        f"whole numbers from {_low:,} to {_high:,}",
        *("whole", _dtype, _sql),
        called=f"Whole number, {_low:,} to {_high:,}",
        read_as="integer",
    )
REGISTER["float32"] = Type(
    "decimal numbers with about 7 digits",
    *("decimal", pl.Float32(), "FLOAT"),
    called="Decimal number, about 7 digits",
    read_as="number",
)
SIZES = frozenset(n for n, t in REGISTER.items() if t.read_as and t.family != "exact")
REGISTER["time"] = Type(
    "times of day, such as 16:55",
    *("clock", pl.Time(), "TIME"),
    called="Time of day",
    example="16:55",
)
# How long something took. The name says in what the app counts: the rows hold that number, and a written file has a
# Duration, which DuckDB would read as a whole number without a word about its unit.
LENGTHS = {
    "duration_s": 1e6,
    "duration_min": 6e7,
    "duration_h": 3.6e9,
    "duration_days": 8.64e10,
}  # microseconds
for _name, _unit in zip(LENGTHS, ("seconds", "minutes", "hours", "days"), strict=True):
    REGISTER[_name] = Type(
        f"lengths of time, in {_unit}",
        *("length", pl.Duration("us"), "DOUBLE"),
        called=f"Length of time in {_unit}",
        example="36:15",
    )
REGISTER = _Named(REGISTER, _in_zone)
TYPES = _Named({name: t.words for name, t in REGISTER.items()}, lambda zone: _in_zone(zone).words)


FIRST_TYPES = frozenset(
    {
        *("integer", "number", "amount", "amount_comma", "boolean"),
        *("date", "date_dmy", "date_mdy", "datetime", "category", "text"),
    }
)  # the ones that every version of the app knows


def names_of_types() -> str:
    """All names in one line, the exact decimals with 2 places standing for the others."""
    return ", ".join(n for n, t in REGISTER.items() if t.family != "exact" or n.endswith("_2")) + (
        f" (exact with {PLACES[0]} to {PLACES[-1]} places), datetime:Europe/Berlin (or another time zone)"
    )


def read_as(kind: str) -> str:
    """The type in which models and tests read a column of this one."""
    return REGISTER[kind].read_as or kind if kind in REGISTER else kind


def types_of(*families: str) -> frozenset[str]:
    return _Kinds(name for name, t in REGISTER.items() if t.family in families)


def ways_of(kind: str) -> list[str]:
    """The types that are stored like this one. The first is what people choose, the others are ways to write it."""
    own = REGISTER[kind]
    if own.family == "length" or zone_of(kind):
        return [kind]
    return [name for name, t in REGISTER.items() if (t.family, t.polars) == (own.family, own.polars)]


def native(kind: str) -> str:
    """The name of a type in Polars."""
    dtype = REGISTER[kind].polars
    if zone := zone_of(kind):
        return f'Datetime("us", "{zone}")'
    return f"Decimal({dtype.precision}, {dtype.scale})" if kind in EXACT_TYPES else type(dtype).__name__


WHOLE_TYPES = types_of("whole")
EXACT_TYPES = types_of("exact")
CLOCK_TYPES = types_of("clock")
NUMERIC_TYPES = types_of("whole", "decimal", "exact", "clock", "length")  # calculated with as numbers
SIGNED_TYPES = frozenset(
    n for n in NUMERIC_TYPES if REGISTER[n].written
)  # may have a currency or percent sign
COMMA_TYPES = frozenset(n for n in SIGNED_TYPES if REGISTER[n].written == "decimal comma")
YES_NO_TYPES = types_of("yes or no")
MOMENT_TYPES = types_of("moment")  # with a time of day
DATE_TYPES = types_of("date", "moment")
LABEL_TYPES = types_of("label")
TEXT_TYPES = types_of("text")
WORD_TYPES = types_of("label", "text")  # kept as they were written
GROUP_TYPES = types_of("label", "yes or no")  # their values make groups


class PipelineError(ValueError):
    """A problem the user can fix. `details` holds rows or columns that explain it."""

    def __init__(self, message: str, code: str = "invalid", details: list[dict] | None = None):
        super().__init__(message)
        self.code = code
        self.details = details or []


# ---------------------------------------------------------------- reading and types


def sha256_file(path: str | Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while chunk := handle.read(8 << 20):
            digest.update(chunk)
    return digest.hexdigest()


DEEP = (
    3  # so many levels of fields inside a field become columns of their own, what lies deeper stays together
)


def opened(lf: pl.LazyFrame) -> tuple[pl.LazyFrame, dict[str, list[str]]]:
    """Fields inside a field as columns of their own, such as `address.city`. Lists become text such as ["a", "b"], and an
    empty list a blank. Also says which columns were made from which."""
    schema = lf.collect_schema()
    if not any(kind.is_nested() for kind in schema.values()):
        return lf, {}
    taken, out, made = {n.lower() for n, kind in schema.items() if not kind.is_nested()}, [], {}

    def take(value: pl.Expr, kind: pl.DataType, name: str, level: int) -> None:
        if isinstance(kind, pl.Struct) and kind.fields and level < DEEP:
            for one in kind.fields:
                take(value.struct.field(one.name), one.dtype, f"{name}.{one.name}", level + 1)
            return
        wanted, number = name, 2
        while name.lower() in taken:
            name, number = f"{wanted}_{number}", number + 1
        taken.add(name.lower())
        made[column].append(name)
        if kind.is_nested():
            value = value.arr.to_list() if isinstance(kind, pl.Array) else value
            text = pl.struct(value.alias("v")).struct.json_encode().str.slice(5).str.head(-1)
            value = pl.when(~text.is_in(["null", "[]", "{}"])).then(text)
        out.append(value.alias(name))

    for column, kind in schema.items():
        if not kind.is_nested():
            out.append(pl.col(column))
            continue
        if _holds_bytes(kind):
            raise PipelineError(f"Column '{column}' holds raw bytes, which is not supported.", "unsupported")
        made[column] = []
        take(pl.col(column), kind, column, 0)
    return lf.select(out), made


def _holds_bytes(kind: pl.DataType) -> bool:
    if isinstance(kind, pl.Struct):
        return any(_holds_bytes(one.dtype) for one in kind.fields)
    return _holds_bytes(kind.inner) if kind.is_nested() else kind == pl.Binary


def own_numbers(lf: pl.LazyFrame) -> tuple[pl.LazyFrame, str]:
    """A table with row numbers of its own, under the name that a file of text would get for them, and that name."""
    here, names = f"x{ROW}", lf.collect_schema().names()
    while here in names:
        here = f"x{here}"
    return lf.rename({ROW: here}), here


def scan(path: str | Path, dialect: dict | None = None) -> pl.LazyFrame:
    """Lazily read a CSV (every column as text) or Parquet file and number its rows from 0."""
    path = Path(path)
    if path.suffix.lower() == ".parquet":
        lf, _ = opened(pl.scan_parquet(path, glob=False))
        if ROW in lf.collect_schema():
            lf, _ = own_numbers(lf)
        return lf.with_row_index(ROW).with_columns(pl.col(ROW).cast(pl.Int64))
    dialect = dialect or {}
    return pl.scan_csv(
        path,
        separator=dialect.get("separator", ","),
        quote_char=dialect.get("quote", '"'),
        skip_lines=dialect.get("skip_rows", 0),  # plain lines: a title row may hold a lone quote
        has_header=dialect.get("header", True),
        infer_schema=False,
        row_index_name=ROW,
        new_columns=dialect.get("columns"),
        glob=False,
    ).with_columns(pl.col(ROW).cast(pl.Int64))


def clean_text(name: str) -> pl.Expr:
    value = pl.col(name).cast(pl.String).str.strip_chars()
    return pl.when(value.is_in(_BLANKS)).then(None).otherwise(value)


def _first_fit(value: pl.Expr, attempts: list[Callable[[pl.Expr], pl.Expr]], dtype: Any) -> pl.Expr:
    """What the first attempt that can read a value makes of it. Each attempt only sees the values that the
    earlier ones could not read, so a column written in one way is read once."""

    def read(column: pl.Series) -> pl.Series:
        rest, places = column.alias("v").to_frame(), None
        if column.len() <= 10_000:  # too few to win back the cost of asking more than twice
            first = rest.select(attempts[0](pl.col("v")).alias("v"))["v"]
            if first.null_count() == column.null_count():
                return first
            return rest.select(pl.coalesce(attempt(pl.col("v")) for attempt in attempts).alias("v"))["v"]
        out = pl.Series("v", [], dtype=dtype)
        for number, attempt in enumerate(attempts):
            found = rest.select(attempt(pl.col("v")).alias("v"))["v"]
            out = found if places is None else out.scatter(places, found)
            failed = (found.is_null() & rest["v"].is_not_null()).arg_true()
            if not failed.len() or number == len(attempts) - 1:
                break
            places = failed if places is None else places.gather(failed)
            rest = rest[failed]
        return out

    return value.map_batches(read, return_dtype=dtype, is_elementwise=True)


def _plain_number(value: pl.Expr, comma: bool) -> pl.Expr:
    """Text such as "$1,200.50" or "1.200,50" as "1200.50". Separators in odd places do not fit: null."""
    value = value.str.replace_all(r"[$€£¥₹%\s]", "").str.replace(r"^\((.*)\)$", "-$1")
    if comma:
        fits = value.str.contains(r"^[+-]?(\d{1,3}(\.\d{3})+|\d+)(,\d+)?$")
        plain = value.str.replace_all(".", "", literal=True).str.replace(",", ".", literal=True)
    else:  # groups of two are Indian: 12,34,567
        fits = ~value.str.contains(",", literal=True) | value.str.contains(
            r"^[+-]?\d{1,3}(,\d{2,3})*,\d{3}(\.\d+)?$"
        )
        plain = value.str.replace_all(",", "", literal=True)
    return pl.when(fits).then(plain)


SHORT_YEARS = ("%d/%m/%y", "%d-%m-%y", "%d.%m.%y")  # day first
DATE_FORMS = {
    "": ["%Y-%m-%d", "%Y/%m/%d", "%d %b %Y", "%d %B %Y", "%b %d, %Y", "%d-%b-%Y"],
    "day first": ["%d/%m/%Y", "%d-%m-%Y", "%d.%m.%Y", "%Y-%m-%d", *SHORT_YEARS],
    "month first": ["%m/%d/%Y", "%m-%d-%Y", "%Y-%m-%d", "%m/%d/%y", "%m-%d-%y"],
}


def _parse_dates(value: pl.Expr, formats: list[str]) -> pl.Expr:
    """Dates in one of these forms. `%Y` alone would also read the year 24 as the year 0024, so years need four
    digits, or `%y`: 00 to 69 are this century, 70 to 99 the last one."""

    def as_date(form: str, v: pl.Expr) -> pl.Expr:
        long = v if "%y" in form else pl.when(v.str.contains(r"(^|\D)\d{4}(\D|$)")).then(v)
        return long.str.to_date(form, strict=False)

    return _first_fit(value, [partial(as_date, f) for f in formats], pl.Date)


def there(value: pl.Expr, zone: str, which: Literal["earliest", "latest"] = "earliest") -> pl.Expr:
    """What the clocks in a zone showed, as moments. An hour that came twice in autumn counts as the first one, and a
    time that was left out in spring is no moment."""
    return value.dt.replace_time_zone(zone, ambiguous=which, non_existent="null")


def came_twice(name: str, zone: str, dtype: pl.DataType) -> pl.Expr:
    """Whether a time without an offset lies in the hour that came twice in autumn, so that nobody can tell which it was."""
    if dtype == pl.String:
        first, second = (_parse_moments(clean_text(name), zone, w) for w in ("earliest", "latest"))
    elif isinstance(dtype, pl.Datetime) and not dtype.time_zone:
        first, second = (there(pl.col(name).cast(pl.Datetime("us")), zone, w) for w in ("earliest", "latest"))
    else:
        return pl.lit(False)
    return (first != second).fill_null(False)


def _parse_moments(
    value: pl.Expr, zone: str | None = None, which: Literal["earliest", "latest"] = "earliest"
) -> pl.Expr:
    """Without an offset such as +02:00 a time is what the clocks showed, in the `zone` if there is one."""

    def read(form: str, v: pl.Expr) -> pl.Expr:
        return v.str.to_datetime(form, strict=False, time_unit="us")

    def plain(form: str, v: pl.Expr) -> pl.Expr:
        return there(read(form, v), zone, which) if zone else read(form, v)

    def zoned(form: str, v: pl.Expr) -> pl.Expr:
        moment = read(form, v.str.replace(r"Z$", "+0000"))
        return (
            moment.dt.convert_time_zone(zone)
            if zone
            else moment.dt.convert_time_zone("UTC").dt.replace_time_zone(None)
        )

    forms = ["%Y-%m-%dT%H:%M:%S%.f", "%Y-%m-%d %H:%M:%S%.f", "%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M"]
    forms += ["%Y/%m/%d %H:%M:%S%.f", "%Y/%m/%d %H:%M"]  # the year comes first, so day and month are clear
    attempts = [partial(plain, f) for f in forms]
    attempts += [partial(zoned, f) for f in ("%Y-%m-%dT%H:%M:%S%.f%z", "%Y-%m-%d %H:%M:%S%.f%z")]
    attempts += [partial(plain, f) for f in ("%Y-%m-%d", "%Y/%m/%d")]
    return _first_fit(value, attempts, pl.Datetime("us", zone))


def _exact(name: str, kind: str, dtype: pl.DataType) -> pl.Expr:
    """A column as an exact decimal. A value with more places or digits than that becomes null: Polars alone would cut
    the places off without a word."""
    to, source = REGISTER[kind].polars, pl.col(name)
    if isinstance(dtype, pl.Decimal) or dtype.is_integer():
        small = source.cast(to, strict=False)
        return pl.when(small.cast(dtype, strict=False) == source).then(small)
    if dtype.is_float():
        source = source.cast(pl.Float64)
        near = source.round(to.scale)
        fits = (near == source) & (source.abs() < 10.0 ** (15 - to.scale))  # Float64 keeps fifteen digits
        return pl.when(fits).then(near.cast(to, strict=False))
    value = clean_text(name)
    if REGISTER[kind].written:
        value = _plain_number(value, comma=kind in COMMA_TYPES)
    fits = value.str.contains(rf"^[+-]?(\d+(\.\d{{0,{to.scale}}}0*)?|\.\d{{1,{to.scale}}}0*)$")
    return pl.when(fits).then(value.str.replace(rf"(\.\d{{{to.scale}}})0+$", "$1").cast(to, strict=False))


def as_kept(df: pl.DataFrame, types: dict[str, str], before: pl.DataFrame | None = None) -> pl.DataFrame:
    """Rows after the table steps, which calculate in Float64, with their exact types again: decimals, moments in a zone
    and times of day. `before` has the exact rows under the names of today. What a step left alone comes from there, so
    no digit is lost, and an hour that came twice in autumn stays the one it was.

    A column that got more places than its type has, such as an average in place of a blank, stays as it is: rounding
    would change it."""
    was = None
    if before is not None and ROW in df.columns and ROW in before.columns:
        was = before
        if not before[ROW].equals(df[ROW]):
            was = df.select(ROW).join(before, on=ROW, how="left", maintain_order="left")
    for column, kind in types.items():
        dtype = df.schema.get(column)
        if (zone := zone_of(kind)) and dtype == pl.Datetime("us"):
            made = there(pl.col(column), zone)
        elif kind in CLOCK_TYPES and dtype == pl.Float64:
            made = clock(column, dtype)
            made = pl.when(hours_of(made) == pl.col(column)).then(made)
        elif kind in EXACT_TYPES and dtype is not None and dtype.is_float():
            made = _exact(column, kind, dtype)
        else:
            continue
        source = df.select(column)
        if was is not None and was.schema.get(column) == REGISTER[kind].polars:
            source = source.with_columns(
                was[column].alias("was"), widened(was.select(column))[column].alias("then")
            )
            made = pl.when(pl.col("then") == pl.col(column)).then("was").otherwise(made)
        found = source.select(made.alias(column))[column]
        if found.null_count() == df[column].null_count():
            df = df.with_columns(found)
    return df


def steps_done(
    df: pl.DataFrame, steps: list[dict], types: dict[str, str], **options: Any
) -> tuple[pl.DataFrame, list]:
    """`apply_steps` for rows with exact types. The steps calculate with usual numbers and with what the clocks showed, and
    each value that they leave alone stays as exact as it was. Rows count as repeated only when their exact values are the
    same. `rounded` in the log names the columns that hold about 15 digits after a step, `texts` those of them that became
    text."""
    if not any(_is_exact(t) for t in df.schema.values()):
        return apply_steps(df, steps, **options)
    log: list[dict] = []
    for number, step in enumerate(steps, 1):
        shorter: list[str] = []
        if step.get("op") == "dedupe":
            df, done = apply_steps(df, [step], first=number, **options)
        else:
            now = names_after([step], types) if step.get("op") == "rename" else {c: c for c in types}
            types = {now[c]: t for c, t in types.items()}
            exact = [c for c, t in df.schema.items() if _is_exact(t)]
            before = df.select(
                pl.col(c).alias(now.get(c, c)) for c in dict.fromkeys([ROW, *exact]) if c in df.columns
            )
            df, done = apply_steps(widened(df), [step], first=number, **options)
            df = as_kept(df, types, before)
            if step.get("op") == "derive":
                read = [c for c in step_columns(step) if c in before.columns and c in exact]
                shorter = [c for c in read if _loses_digits(before[c])]
        usual = [
            c
            for c, t in types.items()
            if t in EXACT_TYPES and c in df.columns and not isinstance(df.schema[c], pl.Decimal)
        ]
        if usual or shorter:
            done[-1]["rounded"] = [*usual, *([step["name"]] if shorter and step["name"] not in usual else [])]
        if texts := [c for c in usual if df.schema[c] == pl.String]:
            done[-1]["texts"] = texts
        log += done
    return df, log


def _loses_digits(values: pl.Series) -> bool:
    """Whether usual numbers, which hold about 15 digits, cannot hold these exact decimals."""
    if not isinstance(values.dtype, pl.Decimal):
        return False
    return not values.cast(pl.Float64).cast(values.dtype, strict=False).equals(values)


def _is_exact(dtype: pl.DataType) -> bool:
    return isinstance(dtype, pl.Decimal) or dtype == pl.Time or bool(getattr(dtype, "time_zone", None))


def widened(lf: Any, clocks: bool = True) -> Any:
    """Rows to calculate with: exact decimals as Float64, which is the number that reading the text gives, moments as
    the clocks in their zone show them, so that a day is a day there, and times of day in hours. `clocks=False`
    leaves times of day as they are, for people to read."""
    change = []
    for column, dtype in lf.lazy().collect_schema().items():
        if isinstance(dtype, pl.Decimal):
            change.append(pl.col(column).cast(pl.Float64))
        elif isinstance(dtype, pl.Datetime) and dtype.time_zone:
            change.append(pl.col(column).dt.replace_time_zone(None))
        elif dtype == pl.Time and clocks:
            change.append(hours_of(pl.col(column)))
    return lf.with_columns(change) if change else lf


def in_size(lf: pl.LazyFrame, types: dict[str, str], lengths: bool = True) -> pl.LazyFrame:
    """Rows on their way into a file, with whole and decimal numbers in the size that was chosen for them. A step may
    have made a value that is too large: then the column keeps the usual size. Without `lengths`, how long something
    took stays a number, for files that know no lengths of time."""
    schema = lf.collect_schema()
    small = {
        c: REGISTER[t].polars
        for c, t in types.items()
        if t in SIZES and c in schema and schema[c].is_numeric()
    }
    long = [
        c for c, t in types.items() if lengths and t in LENGTHS and c in schema and schema[c].is_numeric()
    ]
    whole = {c: to for c, to in small.items() if to.is_integer()}
    if whole:
        fits = lf.select((pl.col(c).cast(to, strict=False) == pl.col(c)).all() for c, to in whole.items())
        good = fits.collect(engine="streaming").row(0, named=True)
        small = {c: to for c, to in small.items() if good.get(c, True)}
    return lf.with_columns(
        *(pl.col(c).cast(to) for c, to in small.items()),
        *((pl.col(c) * LENGTHS[types[c]]).round().cast(pl.Int64).cast(pl.Duration("us")) for c in long),
    )


def _in_the_zone(name: str, zone: str, dtype: pl.DataType) -> pl.Expr:
    source = pl.col(name)
    if dtype == pl.Date or (isinstance(dtype, pl.Datetime) and not dtype.time_zone):
        return there(source.cast(pl.Datetime("us")), zone)
    if isinstance(dtype, pl.Datetime):
        return source.dt.convert_time_zone(zone).dt.cast_time_unit("us")
    return _parse_moments(clean_text(name), zone)


def clock(name: str, dtype: pl.DataType) -> pl.Expr:
    """A time of day, from text such as 16:55, 16:55:52 or 4:55 PM, or from a number of hours."""
    source = pl.col(name)
    if dtype == pl.Time:
        return source
    if isinstance(dtype, pl.Datetime):
        return (source.dt.replace_time_zone(None) if dtype.time_zone else source).dt.time()
    if dtype.is_numeric():
        hours = source.cast(pl.Float64)
        whole = (hours * 3.6e9).round().cast(pl.Int64, strict=False)
        return (
            pl.when(hours.is_between(0, 24, closed="left") & (whole < 86_400_000_000))
            .then(whole * 1000)
            .cast(pl.Time)
        )
    value = clean_text(name).str.to_uppercase()
    return pl.coalesce(value.str.to_time(form, strict=False) for form in (*TIMES, "%H:%M:%S%.f"))


def as_clocks(df: pl.DataFrame, types: dict[str, str]) -> pl.DataFrame:
    """Times of day as a clock shows them, for people and for rows in JSON, in place of the hours that are calculated
    with."""
    hours = [
        c for c, k in types.items() if k in CLOCK_TYPES and c in df.columns and df.schema[c].is_numeric()
    ]
    return df.with_columns(clock(c, df.schema[c]).alias(c) for c in hours) if hours else df


def hours_of(clock: pl.Expr) -> pl.Expr:
    """A time of day in hours. Polars divides a column by multiplying with 1 / number, but a single value by a true
    division, and the two differ in the last digit for a third of all minutes. Written as a multiplication, one value is
    the same as in its column."""
    return clock.cast(pl.Int64) * (1 / 3.6e12)


def _length(name: str, unit: float, dtype: pl.DataType) -> pl.Expr:
    """How long something took, as a number of these units: from 36:15, 1:30:05 or 2 days 01:30:00, or a number as it is."""
    source = pl.col(name)
    if isinstance(dtype, pl.Duration):
        return source.dt.total_microseconds() * (1 / unit)
    if dtype.is_numeric():
        value = source.cast(pl.Float64, strict=False)
        return pl.when(value.is_finite()).then(value)
    value = clean_text(name)
    days = value.str.extract(r"^(-?\d+) days?(?: |$)").cast(pl.Float64, strict=False) * 86400e6 * (1 / unit)
    clocks = value.str.replace(r"^-?\d+ days?(?: |$)", "")
    parts = clocks.str.extract_groups(r"^([+-]?)(\d+):([0-5]\d)(?::([0-5]\d(?:\.\d+)?))?$")
    hours, minutes, seconds = (parts.struct.field(str(i)).cast(pl.Float64, strict=False) for i in (2, 3, 4))
    clock = (hours * 3600 + minutes * 60 + seconds.fill_null(0)) * 1e6 * (1 / unit)
    sign = pl.when(parts.struct.field("1") == "-").then(-1.0).otherwise(1.0)
    number = value.cast(pl.Float64, strict=False)
    whole = pl.when(clocks == "").then(days).otherwise(days + clock * sign)
    return pl.coalesce(
        whole, pl.when(days.is_null()).then(clock * sign), pl.when(number.is_finite()).then(number)
    )


def cast_expr(name: str, kind: str, dtype: pl.DataType, *, exact: bool = False) -> pl.Expr:
    """Turn a source column into `kind`. Values that do not fit become null; `cast_failures` counts them. Exact
    decimals come as Float64 to calculate with, unless `exact` asks for them as they are kept."""
    if kind not in TYPES:
        raise PipelineError(f"Unknown type '{kind}' for column '{name}'. Use one of: {names_of_types()}.")
    if kind in EXACT_TYPES:
        value = _exact(name, kind, dtype)
        return (value if exact else value.cast(pl.Float64)).alias(name)
    if zone := zone_of(kind):
        value = _in_the_zone(name, zone, dtype)
        return (value if exact else value.dt.replace_time_zone(None)).alias(name)
    if kind in CLOCK_TYPES:
        value = clock(name, dtype)
        return (value if exact else hours_of(value)).alias(name)
    if kind in LENGTHS:
        return _length(name, LENGTHS[kind], dtype).alias(name)
    if kind in SIZES:
        value, to = cast_expr(name, read_as(kind), dtype), REGISTER[kind].polars
        return pl.when(value.cast(to, strict=False).is_finite()).then(value).alias(name)
    source = pl.col(name)
    if dtype.is_numeric() and kind in NUMERIC_TYPES:
        if kind in WHOLE_TYPES:
            whole = source.cast(pl.Int64, strict=False)
            return pl.when(whole == source).then(whole).otherwise(None).alias(name)
        out = source.cast(pl.Float64, strict=False)
        return pl.when(out.is_finite()).then(out).otherwise(None).alias(name)
    if dtype == pl.Boolean and kind in YES_NO_TYPES:
        return source
    if dtype == pl.Date and kind in DATE_TYPES:
        return (source.cast(pl.Datetime("us")) if kind in MOMENT_TYPES else source).alias(name)
    if isinstance(dtype, pl.Datetime) and kind in DATE_TYPES:
        stamp = source
        if dtype.time_zone:
            stamp = stamp.dt.convert_time_zone("UTC").dt.replace_time_zone(None)
        stamp = stamp.dt.cast_time_unit("us")
        return (stamp if kind in MOMENT_TYPES else stamp.dt.date()).alias(name)

    value = clean_text(name)
    if dtype.is_float():  # labels 1, 2, 3 become 1.0, 2.0, 3.0 in files where a blank forced decimals
        whole = (source == source.floor()) & (source.abs() < 2**53)
        value = pl.when(whole).then(source.cast(pl.Int64, strict=False).cast(pl.String)).otherwise(value)
    if kind in WHOLE_TYPES:
        out = value.cast(pl.Int64, strict=False)
    elif kind in NUMERIC_TYPES:
        if kind in SIGNED_TYPES:
            value = _plain_number(value, comma=kind in COMMA_TYPES)
        out = value.cast(pl.Float64, strict=False)
        out = pl.when(out.is_finite()).then(out).otherwise(None)
    elif kind in YES_NO_TYPES:
        lower = value.str.to_lowercase()
        out = pl.when(lower.is_in(YES)).then(True).when(lower.is_in(NO)).then(False).otherwise(None)
    elif kind in MOMENT_TYPES:
        out = _parse_moments(value)
    elif kind in DATE_TYPES:
        out = _parse_dates(value, DATE_FORMS[REGISTER[kind].written])
    else:
        out = value
    return out.alias(name)


def _had_value(name: str, dtype: pl.DataType) -> pl.Expr:
    if dtype == pl.String:
        return clean_text(name).is_not_null()
    there = pl.col(name).is_not_null()
    return (
        there & pl.col(name).is_not_nan() if dtype.is_float() else there
    )  # not a number is a blank, as in a text file


def require_columns(schema: pl.Schema, types: dict[str, str]) -> None:
    missing = [c for c in types if c not in schema]
    if missing:
        text = f"Missing column{'s' if len(missing) > 1 else ''}: {', '.join(missing)}."
        spare = [c for c in schema if c not in types and c != ROW]
        close = [c for m in missing for c in difflib.get_close_matches(m, spare, 3, 0.5)]
        close += [c for c in spare for m in missing if m.lower() in c.lower() or c.lower() in m.lower()]
        if shown := list(dict.fromkeys([*close, *spare]))[:5]:
            more = f" and {len(spare) - len(shown)} more" if len(spare) > len(shown) else ""
            text += f" Not used by the model: {', '.join(shown)}{more}."
            text += " If one of them is the same under another name, rename it." if close else ""
        raise PipelineError(
            text,
            "column_missing",
            [{"column": c, "message": "column is missing"} for c in missing],
        )


def read_inputs(spec: dict) -> dict[str, str]:
    """The columns that new rows must have. Those left out because another one says the same are not among them."""
    return {c: kind for c, kind in spec["inputs"].items() if c not in spec.get("unread", ())}


def with_unread(lf: pl.LazyFrame, spec: dict) -> pl.LazyFrame:
    """The other columns, blank in any case, so that they cannot matter."""
    if not (unread := spec.get("unread")):
        return lf
    lf = lf.with_columns(pl.lit(None, pl.String).alias(c) for c in unread)
    return lf.with_columns(cast_expr(c, spec["inputs"][c], pl.String()) for c in unread)


def cast_table(lf: pl.LazyFrame, types: dict[str, str], *, exact: bool = False) -> pl.LazyFrame:
    schema = lf.collect_schema()
    require_columns(schema, types)
    return lf.select([pl.col(ROW), *(cast_expr(c, k, schema[c], exact=exact) for c, k in types.items())])


def names_of_rows(steps: Iterable[dict]) -> dict[str, str]:
    """The columns that say which row a corrected value belongs to, by their names in the file, with their types."""
    return {s["in_file"]: s["kind"] for s in steps if s["op"] == "cell" and s.get("in_file")}


def may_come(spec: dict, schema: pl.Schema) -> dict[str, pl.Expr]:
    """Of those, the ones that new rows have. They can have them but need not."""
    said = names_of_rows(spec["steps"])
    return {c: cast_expr(c, k, schema[c]) for c, k in said.items() if c in schema and c not in spec["inputs"]}


def cast_failures(lf: pl.LazyFrame, types: dict[str, str], limit: int = 20) -> dict[str, dict]:
    """Values that were present but do not fit the chosen type, with row numbers (1 = first data row)."""
    schema = lf.collect_schema()
    checks = {
        c: _had_value(c, schema[c]) & cast_expr(c, k, schema[c]).is_null()
        for c, k in types.items()
        if k not in WORD_TYPES
    }
    if not checks:
        return {}
    counts = (
        lf.select([e.sum().alias(c) for c, e in checks.items()])
        .collect(engine="streaming")
        .row(0, named=True)
    )
    report = {}
    for column, count in counts.items():
        if count:
            sample = (
                lf.filter(checks[column])
                .select(pl.col(ROW) + 1, pl.col(column).cast(pl.String))
                .head(limit)
                .collect()
            )
            report[column] = {
                "count": int(count),
                "examples": [{"row": r, "value": v} for r, v in sample.iter_rows()],
            }
    return report


NAMED_LABELS = 200  # above this, new labels of a column are only counted
SIGNS = "$€£¥₹%"
SIGNS_SAID = "__signs"


def signs_in(column: str) -> dict[str, pl.Expr]:
    """Whether a text column has each of the signs that say what an amount is in."""
    value = clean_text(column)
    return {m: value.str.contains(m, literal=True).any() for m in SIGNS}


def signs_of(lf: pl.LazyFrame, columns: list[str]) -> dict[str, list[str]]:
    """The signs that each of these columns has. Numbers that are stored as numbers have none."""
    schema = lf.collect_schema()
    texts = [c for c in columns if schema[c] == pl.String]
    found: dict[str, list[str]] = {c: [] for c in columns}
    if texts:
        ask = [e.alias(f"{i}|{m}") for i, c in enumerate(texts) for m, e in signs_in(c).items()]
        seen = lf.select(ask).collect(engine="streaming").row(0, named=True)
        found |= {c: [m for m in SIGNS if seen[f"{i}|{m}"]] for i, c in enumerate(texts)}
    return found


def amount_columns(spec: dict) -> list[str]:
    """The inputs that are read as amounts, by their type or by `amount(price)` in a step. Their sign is lost then."""
    inputs = read_inputs(spec)
    found = {c for c, kind in inputs.items() if kind in SIGNED_TYPES}
    for at, step in enumerate(spec["steps"]):
        if step["op"] == "derive":
            before = names_before(spec["steps"][:at], inputs)
            calls = [ast.unparse(n) for n in _reader_calls(step["formula"]) if n.func.id == "amount"]
            read = {c for call in calls for c in formula_columns(call)}
            found |= {before[c] for c in read if c in before}
    return [c for c in inputs if c in found]


def sign_words(lf: pl.LazyFrame, spec: dict) -> dict[str, str]:
    """Inputs with a currency or percent sign that training did not have, each with a sentence. Nothing is converted, so
    € would be taken for $."""
    learned = {c: s for c, s in spec.get("signs", {}).items() if c in read_inputs(spec)}
    out = {}
    for column, now in signs_of(lf, list(learned)).items() if learned else ():
        if new := [s for s in now if s not in learned[column]]:
            before = f"only {' and '.join(learned[column])}" if learned[column] else "no sign"
            out[column] = (
                f"{column} has values with {' and '.join(new)}; the model learned from {before}. They are read as plain "
                "numbers all the same."
            )
    return out


def describe_columns(typed: pl.LazyFrame, types: dict[str, str]) -> dict[str, dict]:
    """What a later file can be compared with: the labels of each category and the share of blanks per column."""
    columns = [c for c in typed.collect_schema() if c in types]
    if not columns:
        return {}
    labels = [c for c in columns if types[c] in LABEL_TYPES]
    ask = [pl.len().alias("rows"), *(pl.col(c).null_count().alias(f"{i}") for i, c in enumerate(columns))]
    ask += [pl.col(c).drop_nulls().unique().implode().alias(f"{c}|labels") for c in labels]
    seen = typed.select(ask).collect(engine="streaming").row(0, named=True)
    known = {c: {"blanks": seen[f"{i}"] / max(seen["rows"], 1)} for i, c in enumerate(columns)}
    for column in labels:
        known[column]["labels"] = seen[f"{column}|labels"]
    return known


def compare(
    lf: pl.LazyFrame,
    types: dict[str, str],
    known: dict[str, dict],
    *,
    typed: pl.LazyFrame | None = None,
    signs: dict[str, list[str]] | None = None,
    sure: Iterable[str] = (),
) -> dict:
    """What is different in new rows, for whoever reads them: an import, a contract, scoring.

    `types` are the expected types. `known` says per column what was there before: `labels`, `blanks` (a share) and
    `signs`, each only where it is to be compared. What somebody has worked out already need not be read again:
    `typed` are the same rows in these types, `signs` those of the new rows, and columns that are `sure` do fit.
    Returns `misfits`: values that do not fit the type; `labels`: new ones; `blanks` in a column that had none, or
    in every row of one that had values; and `signs`, such as € where there was $.
    """
    schema = lf.collect_schema()
    types = {c: t for c, t in types.items() if c in schema}
    doubt = {c: t for c, t in types.items() if c not in set(sure)}
    found: dict = {"misfits": cast_failures(lf, doubt), "labels": {}, "blanks": {}, "signs": {}}
    known = {c: k for c, k in known.items() if c in types}
    signed = [c for c, k in known.items() if "signs" in k]
    now = {**signs_of(lf, [c for c in signed if c not in (signs or {})]), **(signs or {})}
    for column in signed:
        if set(now[column]) - set(before := known[column]["signs"]):
            found["signs"][column] = {"before": before, "now": now[column]}
    typed = cast_table(lf, types) if typed is None else typed
    if counted := [c for c, k in known.items() if "blanks" in k]:
        ask = [pl.len(), *(pl.col(c).null_count().alias(f"{i}") for i, c in enumerate(counted))]
        rows, *blank = typed.select(ask).collect(engine="streaming").row(0)
        for column, count in zip(counted, blank, strict=True):
            count -= found["misfits"].get(column, {}).get("count", 0)
            before = known[column]["blanks"]
            if count and (not before or (count == rows and before < 1)):
                found["blanks"][column] = {"count": count, "of": rows}
    for column in [c for c, k in known.items() if "labels" in k]:
        counts = typed.select(pl.col(column).cast(pl.String)).drop_nulls().group_by(column).len("__rows")
        fresh = counts.filter(~pl.col(column).is_in(known[column]["labels"] or [""]))
        fresh = fresh.sort(["__rows", column], descending=[True, False]).collect(engine="streaming")
        if fresh.height:
            few = max(fresh.height, len(known[column]["labels"])) <= NAMED_LABELS
            found["labels"][column] = {
                "count": fresh.height,
                "rows": int(fresh["__rows"].sum()),
                "labels": fresh[column].head(20).to_list() if few else [],
            }
    return found


# ---------------------------------------------------------------- table steps

_BINARY = {
    ast.Add: lambda a, b: a + b,
    ast.Sub: lambda a, b: a - b,
    ast.Mult: lambda a, b: a * b,
    ast.Div: lambda a, b: a / b,
    ast.FloorDiv: lambda a, b: a // b,
    ast.Mod: lambda a, b: a % b,
    ast.Pow: lambda a, b: a**b,
}
_COMPARE = {
    ast.Eq: lambda a, b: a == b,
    ast.NotEq: lambda a, b: a != b,
    ast.Lt: lambda a, b: a < b,
    ast.LtE: lambda a, b: a <= b,
    ast.Gt: lambda a, b: a > b,
    ast.GtE: lambda a, b: a >= b,
}


def _text(value: pl.Expr) -> pl.Expr:
    return value.cast(pl.String)


def _date(text: str) -> pl.Expr:
    """`date("2024-02-01")`, or with a time: `date("2024-02-01 08:30")`."""
    try:
        moment = datetime.fromisoformat(text)
    except (TypeError, ValueError):
        raise PipelineError(f"Write dates as year-month-day, for example 2024-02-01, not {text!r}.") from None
    return pl.lit(moment.replace(tzinfo=None) if len(text) > 10 else moment.date())


_DATE_WORDS = {"yyyy": "%Y", "yy": "%y", "mmmm": "%B", "mmm": "%b", "mm": "%m", "dd": "%d"}
_TIME_WORDS = {"hh": "%H", "mi": "%M", "ss": "%S", "am": "%p", "pm": "%p"}
TIMES = ("%H:%M:%S", "%H:%M", "%I:%M:%S %p", "%I:%M %p")


def _read_date(value: pl.Expr, form: str) -> pl.Expr:
    """`read_date(day, "yy.dd.mm")`: text in a form that no column type covers. With hh, mi and ss also a time,
    and with am behind them one of 12 hours: `read_date(day, "mm/dd/yyyy hh:mi am")`."""
    words = {**_DATE_WORDS, **_TIME_WORDS}
    pattern = re.sub(r"yyyy|yy|mmmm|mmm|mm|dd|hh|mi|ss|am|pm", lambda m: words[m[0]], form.lower())
    if "%p" in pattern:
        pattern = pattern.replace("%H", "%I")
    if not {"%Y", "%y"} & set(re.findall("%[A-Za-z]", pattern)):
        raise PipelineError(
            f"'{form}' has no year. Write the form with yyyy or yy, mm, dd, and hh, mi, ss for a time."
        )
    if "%d" not in pattern:  # a month: its first day
        value, pattern = pl.concat_str([_text(value).str.strip_chars(), pl.lit(" 01")]), pattern + " %d"
    text = _text(value).str.strip_chars()
    if "%H" in pattern or "%I" in pattern:
        return text.str.to_datetime(pattern, strict=False, time_unit="us")
    return text.str.to_date(pattern, strict=False)


def _with_time(day: pl.Expr, time: pl.Expr) -> pl.Expr:
    """`with_time(day, time)`: a date and a time of day such as 16:55:52 or 4:55 PM, as one moment."""
    clock = _text(time).str.strip_chars().str.to_uppercase()
    hours = clock.cast(pl.Float64, strict=False)  # a column with the type of its own
    of_day = pl.when(hours.is_between(0, 24, closed="left")).then(
        (hours * 3.6e6).round().cast(pl.Int64) * 1_000_000
    )
    read = pl.coalesce(*(clock.str.to_time(form, strict=False) for form in TIMES), of_day.cast(pl.Time))
    return day.cast(pl.Date).dt.combine(read, time_unit="us")


def _from_unix(value: pl.Expr) -> pl.Expr:
    """`from_unix(created)`: seconds or milliseconds since 1970, which computers use for moments, in UTC."""
    number = value.cast(pl.Float64)
    seconds = pl.when(number.abs() < 1e11).then(number).otherwise(number / 1000)
    return (seconds * 1e6).round(0).cast(pl.Int64, strict=False).cast(pl.Datetime("us"))


# What one of each unit is in the first unit of its kind, and for temperatures also where it begins. Stone is left out,
# because people write "11 st 4", and gallons are not the same everywhere.
UNITS: dict[str, dict[str, tuple[float, float]]] = {
    "weight": {
        "kg": (1, 0),
        "g": (0.001, 0),
        "mg": (1e-6, 0),
        "µg": (1e-9, 0),
        "t": (1000, 0),
        "lb": (0.45359237, 0),
        "oz": (0.028349523125, 0),
    },
    "length": {
        "m": (1, 0),
        "km": (1000, 0),
        "cm": (0.01, 0),
        "mm": (0.001, 0),
        "in": (0.0254, 0),
        "ft": (0.3048, 0),
        "yd": (0.9144, 0),
        "mi": (1609.344, 0),
    },
    "volume": {"l": (1, 0), "dl": (0.1, 0), "cl": (0.01, 0), "ml": (0.001, 0), "µl": (1e-6, 0)},
    "time": {
        "s": (1, 0),
        "ms": (0.001, 0),
        "min": (60, 0),
        "h": (3600, 0),
        "days": (86400, 0),
        "weeks": (604800, 0),
    },
    "temperature": {"°C": (1, 0), "°F": (5 / 9, -160 / 9), "K": (1, -273.15)},
    "pressure": {
        "kPa": (1, 0),
        "hPa": (0.1, 0),
        "bar": (100, 0),
        "mmHg": (0.133322387415, 0),
        "psi": (6.894757293168, 0),
    },
    "energy": {
        "kWh": (1, 0),
        "Wh": (0.001, 0),
        "MWh": (1000, 0),
        "kJ": (1 / 3600, 0),
        "MJ": (1 / 3.6, 0),
        "kcal": (4.184 / 3600, 0),
    },
}
# Other ways to write a unit. Capitals never matter.
_ALSO = {
    "kg": "kgs kilo kilos kilogram kilograms",
    "g": "gr gram grams",
    "mg": "milligram milligrams",
    "µg": "μg ug mcg microgram micrograms",
    "t": "tonne tonnes",
    "lb": "lbs pound pounds",
    "oz": "ounce ounces",
    "m": "meter meters metre metres",
    "km": "kilometer kilometers kilometre kilometres",
    "cm": "centimeter centimeters centimetre centimetres",
    "mm": "millimeter millimeters millimetre millimetres",
    "in": "inch inches",
    "ft": "foot feet",
    "yd": "yard yards",
    "mi": "mile miles",
    "l": "liter liters litre litres",
    "ml": "milliliter milliliters millilitre millilitres",
    "µl": "μl ul",
    "s": "sec secs second seconds",
    "min": "mins minute minutes",
    "h": "hr hrs hour hours",
    "days": "day d",
    "weeks": "week wk wks",
    "°C": "c celsius",
    "°F": "f fahrenheit",
    "K": "kelvin",
}
UNIT_NAMES = {
    word.lower(): unit
    for kind in UNITS.values()
    for unit in kind
    for word in (unit, *_ALSO.get(unit, "").split())
}
_WITH_UNIT = r"^\s*([+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?|[+-]?\.\d+)\s*([^\d\s.,+-][^\d\s,]*?)?\.?\s*$"


def with_unit(value: pl.Expr) -> tuple[pl.Expr, pl.Expr]:
    """The number and the unit of text such as "52 kg". The unit is as in UNITS, "" without one and null when nobody
    knows it."""
    parts = _text(value).str.extract_groups(_WITH_UNIT).struct
    number = parts.field("1").str.replace_all(",", "", literal=True).cast(pl.Float64, strict=False)
    unit = parts.field("2").fill_null("").str.to_lowercase()
    return number, unit.replace_strict({**UNIT_NAMES, "": ""}, default=None, return_dtype=pl.String)


def _in_unit(value: pl.Expr, unit: str, plain: str | None = None) -> pl.Expr:
    """`in_unit(weight, "kg")`: 52 kg as 52 and 10 lb as 4.536. A number without a unit stays blank, unless a third
    value says what it is in: `in_unit(weight, "kg", "kg")`."""
    wanted, bare = (UNIT_NAMES.get(str(u).strip().lower()) if u else None for u in (unit, plain))
    kind = next((k for k in UNITS.values() if wanted in k), None)
    if kind is None or (plain and bare not in kind):
        odd = unit if kind is None else plain
        known = "; ".join(f"{name}: {', '.join(units)}" for name, units in UNITS.items())
        raise PipelineError(f"{odd!r} is no unit that goes here. Use units of one kind. {known}.")
    size, start = kind[wanted]
    number, written = with_unit(value)
    if bare:
        written = written.replace("", bare)
    factor = {u: s / size for u, (s, _) in kind.items()}
    offset = {u: (b - start) / size for u, (_, b) in kind.items()}
    # A number without a unit has none of these, so it stays blank.
    return number * written.replace_strict(
        factor, default=None, return_dtype=pl.Float64
    ) + written.replace_strict(offset, default=None, return_dtype=pl.Float64)


def _amount(value: pl.Expr) -> pl.Expr:
    """`amount(price)`: $1,200.50 as 1200.5, whatever the currency."""
    return _plain_number(_text(value), comma=False).cast(pl.Float64, strict=False)


# Every function works on one row at a time, so none of them can leak information between rows.
def _months_between(a: pl.Expr, b: pl.Expr) -> pl.Expr:
    """Full months from one date to another, below 0 when the second is earlier. A month is full on the same day of the
    month, or on the first of the next one where that day does not exist: 31 January to 1 March is one month."""
    a, b = a.cast(pl.Date), b.cast(pl.Date)
    first, last = pl.min_horizontal(a, b), pl.max_horizontal(a, b)
    months = (last.dt.year() - first.dt.year()) * 12 + last.dt.month().cast(pl.Int32) - first.dt.month()
    full = months - (last.dt.day() < first.dt.day()).cast(pl.Int32)
    # The lowest and highest skip a blank; the answer must not.
    return pl.when(a.is_not_null() & b.is_not_null()).then(pl.when(a > b).then(-full).otherwise(full))


def _years_between(a: pl.Expr, b: pl.Expr) -> pl.Expr:
    """Full years, as people count an age. Somebody born on 29 February is a year older on 1 March."""
    months = _months_between(a, b)
    return months.sign() * (months.abs() // 12)


def _wave(value: pl.Expr, period: float) -> pl.Expr:
    if isinstance(period, bool) or not isinstance(period, int | float) or not period > 0:
        raise PipelineError("wave needs a period above 0, such as wave(month(day), 12).")
    return (value * (2 * math.pi / period)).sin()


def _text_or_blank(text: pl.Expr) -> pl.Expr:
    return pl.when(text != "").then(text)


def _between_parts(mark: Any) -> str:
    if not isinstance(mark, str) or not mark:
        raise PipelineError('A mark is text in quotes, such as ", " or "-".')
    return mark


def _from_one(n: Any) -> int:
    if isinstance(n, bool) or not isinstance(n, int) or n < 1:
        raise PipelineError("Count parts and letters from 1.")
    return n


def _readable_pattern(pattern: Any) -> str:
    check_replace({"values": {_between_parts(pattern): ""}, "match": "pattern"})
    return pattern


def _nth_part(parts: pl.Expr, n: Any) -> pl.Expr:
    return _text_or_blank(parts.list.get(_from_one(n) - 1, null_on_oob=True))


def _cut_out(a: pl.Expr, first: Any, last: Any = None) -> pl.Expr:
    """The letters from one place to another, both counted from 1 and both included."""
    first = _from_one(first)
    if last is not None and _from_one(last) < first:
        raise PipelineError("The last letter comes before the first one.")
    return _text_or_blank(_text(a).str.slice(first - 1, None if last is None else last - first + 1))


def _from_inside(a: pl.Expr, before: str = "", after: str = "") -> pl.Expr:
    """What stands between two marks: after the first `before`, up to the next `after`. Without one of them, from the
    beginning or to the end."""
    if not isinstance(before, str) or not isinstance(after, str) or not before + after:
        raise PipelineError('inside needs the marks as text, such as inside(name, "(", ")").')
    start = _literal(before) if before else "^"
    return _text_or_blank(
        _text(a).str.extract(f"(?s){start}(.*{'?' if after else ''}){_literal(after) or '$'}", 1)
    )


def _number_in(a: pl.Expr, n: Any = 1, decimal: str = ".") -> pl.Expr:
    """The n-th number in a text. A minus counts where it does not stand between two values, as in 5-10."""
    if decimal not in (".", ","):
        raise PipelineError('The sign before decimals is "." or ",".')
    sign, between = _literal(decimal), "," if decimal == "." else r"\."
    text = _text(a).str.replace_all("\u2212", "-", literal=True).str.replace_all(r"([\w)])-", "${1} ")
    found = text.str.extract_all(
        rf"-?(?:\d{{1,3}}(?:{between}\d{{3}})+(?:{sign}\d+)?\b|\d+(?:{sign}\d+)?|{sign}\d+)"
    )
    one = found.list.get(_from_one(n) - 1, null_on_oob=True)
    bare = one.str.replace_all("," if decimal == "." else ".", "", literal=True)
    return bare.str.replace(decimal, ".", literal=True).cast(pl.Float64, strict=False)


def _join(mark: str, one: pl.Expr, *more: pl.Expr) -> pl.Expr:
    texts = [_text(c) for c in (one, *more)]
    joined = pl.concat_str(texts, separator=str(mark), ignore_nulls=True)
    return pl.when(_filled(tuple(texts)) > 0).then(joined)


def _join_all(mark: str, one: pl.Expr, *more: pl.Expr) -> pl.Expr:
    """Like join, but a blank between two values keeps its place: "a,,c"."""
    texts = [_text(c) for c in (one, *more)]
    later = [_filled(tuple(texts[i:])) > 0 for i in range(len(texts))]  # whether anything is still to come
    parts = [
        pl.when(more).then(pl.lit(str(mark) if i else "") + t.fill_null("")).otherwise(pl.lit(""))
        for i, (t, more) in enumerate(zip(texts, later, strict=True))
    ]
    return pl.when(later[0]).then(pl.concat_str(parts))


def _filled(columns: tuple[pl.Expr, ...]) -> pl.Expr:
    return pl.sum_horizontal(c.is_not_null().cast(pl.Int64) for c in columns)


def _distance_km(lat1: Any, lon1: Any, lat2: Any, lon2: Any) -> pl.Expr:
    """The shortest way over the surface between two places in degrees. A place that is none has no distance."""
    given = [pl.lit(v) if isinstance(v, int | float) else v for v in (lat1, lon1, lat2, lon2)]
    given = [v.cast(pl.Float64) for v in given]
    fits = pl.all_horizontal(v.abs() <= most for v, most in zip(given, (90, 180, 90, 180), strict=True))
    a, b, c, d = (v.radians() for v in given)
    half = ((c - a) / 2).sin() ** 2 + a.cos() * c.cos() * ((d - b) / 2).sin() ** 2
    return pl.when(fits).then(half.clip(0, 1).sqrt().arcsin() * 2 * EARTH_KM)


EARTH_KM = 6371.0088  # the mean radius


FUNCTIONS = {
    "log": lambda a: a.log(),
    "log1p": lambda a: a.log1p(),
    "exp": lambda a: a.exp(),
    "sqrt": lambda a: a.sqrt(),
    "abs": lambda a: a.abs(),
    "round": lambda a, digits=0: a.round(digits),
    "min": lambda *a: pl.min_horizontal(*a),
    "max": lambda *a: pl.max_horizontal(*a),
    "lower": lambda a: _text(a).str.to_lowercase(),
    "upper": lambda a: _text(a).str.to_uppercase(),
    "strip": lambda a: _text(a).str.strip_chars(),
    "length": lambda a: _text(a).str.len_chars(),
    "contains": lambda a, part: _text(a).str.contains(part, literal=True),
    "extract": lambda a, pattern: _text(a).str.extract(pattern, 1),
    "replace": lambda a, old, new: _text(a).str.replace_all(old, new, literal=True),
    "concat": lambda *a: pl.concat_str([_text(x) for x in a]),
    # Over several columns of one row. Blanks do not count, as in min and max; without any value the answer is blank.
    "total": lambda *a: pl.when(_filled(a) > 0).then(pl.sum_horizontal(*a)),
    "average": lambda *a: pl.mean_horizontal(*a),
    "filled": lambda *a: _filled(a),
    "date": _date,
    "read_date": _read_date,
    "with_time": _with_time,
    "from_unix": _from_unix,
    "in_unit": _in_unit,
    "amount": _amount,
    "year": lambda a: a.dt.year(),
    "month": lambda a: a.dt.month(),
    "day": lambda a: a.dt.day(),
    "weekday": lambda a: a.dt.weekday(),
    "hour": lambda a: a.dt.hour(),
    "quarter": lambda a: a.dt.quarter(),
    "week": lambda a: a.dt.week(),
    "day_of_year": lambda a: a.dt.ordinal_day(),
    "start_of_month": lambda a: a.cast(pl.Date).dt.month_start(),
    "months_between": _months_between,
    "years_between": _years_between,
    "wave": _wave,
    "floor": lambda a: a.floor(),
    "ceil": lambda a: a.ceil(),
    "starts_with": lambda a, part: _text(a).str.starts_with(part),
    "ends_with": lambda a, part: _text(a).str.ends_with(part),
    "words": lambda a: _text(a).str.extract_all(r"\S+").list.len(),
    "days_between": lambda a, b: (b.cast(pl.Date) - a.cast(pl.Date)).dt.total_days(),
    "hours_between": lambda a, b: (
        (b.cast(pl.Datetime("us")) - a.cast(pl.Datetime("us"))).dt.total_microseconds() / 3.6e9
    ),
    "distance_km": _distance_km,
    "is_missing": lambda a: a.is_null(),
    "if_missing": lambda a, b: pl.coalesce(a, b),
    "if_else": lambda test, yes, no: pl.when(test).then(yes).otherwise(no),
    "number": lambda a: a.cast(pl.Float64, strict=False),
    "text": _text,
    "whole": lambda a: a.round(0).cast(pl.Int64, strict=False),
    "part": lambda a, mark, n: _nth_part(_text(a).str.split(_between_parts(mark)), n),
    "part_by": lambda a, pattern, n: _nth_part(
        _text(a).str.split(_readable_pattern(pattern), literal=False), n
    ),
    "entry": lambda a, n: _text(a).str.json_path_match(f"$[{_from_one(n) - 1}]"),
    "rest": lambda a, mark, n: _text_or_blank(
        _text(a).str.split(_between_parts(mark)).list.slice(_from_one(n) - 1).list.join(_between_parts(mark))
    ),
    "cut": _cut_out,
    "inside": _from_inside,
    "number_in": _number_in,
    "join": _join,
    "join_all": _join_all,
}
_PLAIN_ARGUMENTS = {"date": {0}, "round": {1}, "contains": {1}, "extract": {1}, "replace": {1, 2}}
_PLAIN_ARGUMENTS |= {name: {1, 2} for name in ("part", "part_by", "rest", "cut", "inside", "number_in")}
_PLAIN_ARGUMENTS |= {"join": {0}, "join_all": {0}, "entry": {1}}
_PLAIN_ARGUMENTS["read_date"] = {1}
_PLAIN_ARGUMENTS["in_unit"] = {1, 2}
# These give a blank for text they cannot read. While scoring, that is an error and not a missing value.
READERS = ("in_unit", "amount", "read_date", "with_time", "from_unix")
_PLAIN_ARGUMENTS |= {"quantile": {1}, "wave": {1}, "starts_with": {1}, "ends_with": {1}}


# What people know from SQL and spreadsheets for a whole column.
_OVER_ROWS = {
    "sum",
    "mean",
    "avg",
    "average",
    "median",
    "count",
    "std",
    "stddev",
    "rank",
    "lag",
    "lead",
    "countif",
}
_OVER_ROWS |= {"sumif", "first", "last", "row_number"}

# Text in quotes is left alone; [Column name] becomes col("Column name"); a list after `in` stays a list.
_BRACKETS = re.compile(
    r"""("(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|\bin\s*\[[^\]]*\])|\[([^\[\]]+)\]""",
)


def _plain(formula: str) -> str:
    plain = formula.strip()
    if plain.startswith("=") and not plain.startswith("=="):  # as in a spreadsheet
        plain = plain[1:].lstrip()
    return plain


def _source(formula: str) -> str:
    return _BRACKETS.sub(lambda m: m.group(1) or f"col({m.group(2)!r})", _plain(formula))


class _TrueFalse(ast.NodeTransformer):
    """true and false as SQL and spreadsheets write them. A column with such a name needs brackets: [true]."""

    def visit_Name(self, node: ast.Name) -> ast.expr:
        value = {"true": True, "false": False}.get(node.id.lower())
        return node if value is None else ast.copy_location(ast.Constant(value, kind=node.id), node)


def _parse_formula(formula: str) -> ast.expr:
    plain, source = _plain(formula), _source(formula)
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")  # a pattern such as "\." is fine here
            return _TrueFalse().visit(ast.parse(source, mode="eval").body)
    except (SyntaxError, ValueError, RecursionError, MemoryError) as error:
        # A single = outside quotes. In a comparison it has to be two.
        bare = re.sub(r"\"[^\"]*\"|'[^']*'", '""', plain)
        hint = " Use == to compare, such as age == 30." if re.search(r"(?<![=!<>])=(?!=)", bare) else ""
        if re.search(r"\bif\s*\(", bare, re.IGNORECASE):  # as in a spreadsheet
            hint += ' Use if_else for a choice, such as if_else(age < 30, "young", "older").'
        raise PipelineError(f"Cannot read the formula: {formula[:200]}.{hint}") from error


def formula_columns(formula: str) -> set[str]:
    """Names of the columns a formula reads."""
    found, nodes = set(), list(ast.walk(_parse_formula(formula)))
    called = {id(n.func) for n in nodes if isinstance(n, ast.Call)}  # `round` may also be a column
    for node in nodes:
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "col":
            if len(node.args) != 1 or not isinstance(node.args[0], ast.Constant):
                raise PipelineError('col(...) takes one column name in quotes, such as col("Total due").')
            found.add(str(node.args[0].value))
        elif isinstance(node, ast.Name) and id(node) not in called:
            found.add(node.id)
    return found


def written(name: str) -> str:
    """A column as a formula names it."""
    words = {*FUNCTIONS, *keyword.kwlist, "col"}
    if re.fullmatch(r"[^\W\d]\w*", name) and name not in words and name.lower() not in ("true", "false"):
        return name
    return f"col({name!r})" if re.search(r"[\[\]\"'\\]", name) else f"[{name}]"


# What stands in a formula: col("Name"), text in quotes, the start of a list after `in`, [Name], a number, a word.
_IN_FORMULA = re.compile(
    r"""\bcol\(\s*(?P<col>"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*')\s*\)|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'"""
    r"""|\bin\s*\[|\[(?P<bracket>[^\[\]]+)\]|\d[\w.]*|(?P<word>[^\W\d]\w*)(?P<call>\s*\()?"""
)


def rename_in_formula(formula: str, names: dict[str, str]) -> str:
    """The same formula after its columns got other names. The rest stays as it was written."""
    if not names.keys() & formula_columns(formula):
        return formula

    def new(found: re.Match) -> str:
        said = found["bracket"] or (None if found["call"] else found["word"])
        name = ast.literal_eval(found["col"]) if found["col"] else said
        return written(names[name]) if name in names else found[0]

    return _IN_FORMULA.sub(new, formula)


def _text_in(formula: str, schema: pl.Schema) -> str:
    """Which columns of a formula hold text, and how to calculate with them. Empty when none does."""
    names = sorted(c for c in formula_columns(formula) if schema.get(c) == pl.String)
    if not names:
        return ""
    first = names[0] if names[0].isidentifier() else f'col("{names[0]}")'
    held = f"{' and '.join(names)} {'holds' if len(names) == 1 else 'hold'} text."
    return f"{held} To read text as a number, write number({first})."


def compile_formula(formula: str, schema: pl.Schema, functions: dict[str, Callable] = FUNCTIONS) -> pl.Expr:
    """Compile a formula such as `if_else(age < 18, "child", "adult")` or `[Total due] / items`.

    Text next to a date column is read as a date, so `day >= "2024-02-01"` works as it does in SQL."""

    def is_date(node: ast.expr) -> bool:
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "col":
            node = (
                ast.Name(str(node.args[0].value))
                if len(node.args) == 1 and isinstance(node.args[0], ast.Constant)
                else node
            )
        return isinstance(node, ast.Name) and node.id in schema and schema[node.id].is_temporal()

    def side(node: ast.expr, other: ast.expr) -> pl.Expr:
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and is_date(other):
            return _date(node.value)
        return walk(node)

    def literal(value: Any) -> pl.Expr:
        return pl.lit(value)

    def walk(node: ast.expr) -> pl.Expr:
        if isinstance(node, ast.Constant) and isinstance(node.value, str | int | float | bool | None):
            if isinstance(node.value, bool) and node.kind in schema:
                return column(node.kind)  # models from before true and false were words; see `check_written`
            return literal(node.value)
        if isinstance(node, ast.Name):
            return column(node.id)
        if isinstance(node, ast.BinOp) and type(node.op) in _BINARY:
            return _BINARY[type(node.op)](walk(node.left), walk(node.right))
        if isinstance(node, ast.UnaryOp):
            inner = walk(node.operand)
            if isinstance(node.op, ast.USub):
                return -inner
            if isinstance(node.op, ast.Not):
                return ~inner
        if isinstance(node, ast.BoolOp):
            parts = [walk(v) for v in node.values]
            return pl.all_horizontal(parts) if isinstance(node.op, ast.And) else pl.any_horizontal(parts)
        if isinstance(node, ast.IfExp):
            return pl.when(walk(node.test)).then(walk(node.body)).otherwise(walk(node.orelse))
        if isinstance(node, ast.Compare):
            return compare(node)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and not node.keywords:
            return call(node)
        raise PipelineError(f"The formula uses something that is not supported: {ast.unparse(node)}")

    def compare(node: ast.Compare) -> pl.Expr:
        parts, left = [], node.left
        for op, right in zip(node.ops, node.comparators, strict=True):
            if isinstance(op, ast.In | ast.NotIn) and isinstance(right, ast.List | ast.Tuple):
                tests = [walk(left) == side(item, left) for item in right.elts]
                test = pl.any_horizontal(tests) if tests else pl.lit(False)
                parts.append(~test if isinstance(op, ast.NotIn) else test)
            elif type(op) in _COMPARE:
                parts.append(_COMPARE[type(op)](side(left, right), side(right, left)))
            else:
                raise PipelineError(f"Comparison not supported: {ast.unparse(node)}")
            left = right
        return parts[0] if len(parts) == 1 else pl.all_horizontal(parts)

    def call(node: ast.Call) -> pl.Expr:
        name = node.func.id
        if name == "col" and len(node.args) == 1 and isinstance(node.args[0], ast.Constant):
            return column(str(node.args[0].value))
        if name not in functions:
            if functions is FUNCTIONS and name in _OVER_ROWS:
                raise PipelineError(
                    f"A formula sees one row at a time, so {name}(...) over a whole column does not work here. Use "
                    "Combine tables to summarize the rows of a person, shop or day."
                )
            raise PipelineError(f"Unknown function '{name}'. Available: {', '.join(sorted(functions))}.")
        plain = _PLAIN_ARGUMENTS.get(name, set())
        try:
            args = [ast.literal_eval(a) if i in plain else walk(a) for i, a in enumerate(node.args)]
            return functions[name](*args)
        except PipelineError:
            raise
        except (TypeError, ValueError) as error:
            raise PipelineError(f"Wrong arguments for {name}(...) in: {formula}") from error

    def column(name: str) -> pl.Expr:
        if name not in schema:
            raise PipelineError(f"The formula refers to '{name}', which is not a column.")
        return pl.col(name)

    try:
        return walk(_parse_formula(formula))
    except PipelineError:
        raise
    except (IndexError, TypeError, ValueError, OverflowError, RecursionError) as error:
        raise PipelineError(f"Cannot read the formula: {formula[:200]}") from error


_DATE_PARTS = (
    "year", "month", "day", "weekday", "hour", "quarter", "week", "day_of_year", "start_of_month", "days_between",
    "months_between", "years_between",
)  # fmt: skip

_ON_NUMBERS = (
    "whole",
    "log",
    "log1p",
    "exp",
    "sqrt",
    "abs",
    "round",
    "floor",
    "ceil",
    "wave",
    "total",
    "average",
    "distance_km",
)
_DATES = ("a day", "a moment")


def one_value(formula: str) -> str | None:
    """min or max of a single value, which people write for the smallest or largest of a whole column."""
    for node in ast.walk(_parse_formula(formula)):
        if (
            isinstance(node, ast.Call)
            and len(node.args) == 1
            and getattr(node.func, "id", "") in ("min", "max")
        ):
            return node.func.id
    return None


def check_written(formula: str, rows: pl.DataFrame) -> None:
    """Refuse a new formula that would give something else than it says, judged by some rows."""
    if name := one_value(formula):
        raise PipelineError(
            f"{name}(...) compares several values of one row, such as {name}(a, b), and here it has only one. Use "
            "Combine tables for the smallest or largest value of a person, shop or day."
        )
    for node in ast.walk(_parse_formula(formula)):
        if isinstance(node, ast.Constant) and isinstance(node.value, bool) and node.kind in rows.columns:
            raise PipelineError(
                f"The table has a column called {node.kind}. Write [{node.kind}] for the column."
            )
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)):
            continue
        name = node.func.id
        given = {"text": node.args[:1], "read_date": node.args[:1], "concat": node.args}.get(name, [])
        given = node.args[1:] if name in ("join", "join_all") else given
        for part in given:
            try:
                values = rows.select(v=compile_formula(ast.unparse(part), rows.schema))["v"].drop_nulls()
            except (PipelineError, pl.exceptions.PolarsError):
                return  # it has a message of its own
            if values.dtype.is_float() and len(values) and (values == values.round(0)).all():
                said = re.sub(r"\bcol\('([^'\"\[\]\\]+)'\)", r"[\1]", ast.unparse(part))
                raise PipelineError(
                    f"{name}(...) would write 5 as '5.0', because {said} can have decimals. Write whole({said}) there, "
                    "which gives '5'."
                )


def check_kinds(formula: str, schema: pl.Schema) -> None:
    """Say in one sentence what does not go together, such as a date and a number. Without this the library would answer
    in its own words, or give a result that means nothing."""

    def kind(node: ast.expr) -> str | None:
        text = ast.unparse(node)
        try:
            dtype = (
                pl.LazyFrame(schema=schema).select(compile_formula(text, schema)).collect_schema().dtypes()[0]
            )
        except (PipelineError, pl.exceptions.PolarsError):
            return None  # it has a message of its own
        if dtype == pl.Boolean:
            return "true or false"
        if dtype.is_numeric():
            return "a number"
        if dtype.is_temporal():
            return "a length of time" if dtype == pl.Duration else "a day" if dtype == pl.Date else "a moment"
        return "text" if dtype == pl.String else None

    def said(node: ast.expr) -> str:  # a name with spaces as people write it
        return re.sub(r"\bcol\('([^'\"\[\]\\]+)'\)", r"[\1]", ast.unparse(node))

    def a_test(node: ast.expr, who: str) -> None:
        if (found := kind(node)) not in (None, "true or false"):
            example = f"{said(node)} > 0" if found == "a number" else f"not is_missing({said(node)})"
            raise PipelineError(
                f"{who} needs something that is true or false, and {said(node)} is {found}. Write a test, such as "
                f"{example}."
            )

    def a_number(node: ast.expr, who: str) -> None:
        if (found := kind(node)) not in (None, "a number", "true or false"):
            more = f" To read text as a number, write number({said(node)})." if found == "text" else ""
            raise PipelineError(f"{who} works on numbers, and {said(node)} is {found}.{more}")

    def alike(nodes: list[ast.expr]) -> None:
        known = {kind(n): n for n in nodes}
        day = next((known[k] for k in _DATES if k in known), None)
        if day is not None and "a number" in known:
            raise PipelineError(
                f"{said(day)} is a date and {said(known['a number'])} is a number, so they do not go together."
            )

    def call(name: str, given: list[ast.expr]) -> None:
        if name in ("min", "max", "total", "average", "filled", "concat") and not given:
            raise PipelineError(f"{name}() needs at least one column, such as {name}(a, b).")
        if name in ("join", "join_all") and len(given) < 2:
            raise PipelineError(f'{name} needs a mark and at least one column, such as {name}(" ", a, b).')
        if name == "distance_km" and len(given) != 4:
            raise PipelineError("distance_km needs two places: distance_km(lat1, lon1, lat2, lon2).")
        if name == "if_else" and given:
            a_test(given[0], "if_else")
        if name in ("if_else", "if_missing", "min", "max"):
            alike(given[1:] if name == "if_else" else given)
        for node in given:
            found = kind(node)
            if name in _ON_NUMBERS:
                a_number(node, name)
            if name in _DATE_PARTS and found in ("a number", "true or false", "text"):
                fixed = isinstance(node, ast.Constant) and found == "text"
                more = f" Write date({said(node)})." if fixed else ""
                if found == "text" and not fixed:
                    more = f' Read the text as a date first, such as read_date({said(node)}, "dd.mm.yyyy").'
                raise PipelineError(f"{name} needs a date, and {said(node)} is {found}.{more}")
            if name == "hour" and found == "a day":
                raise PipelineError(f"{said(node)} is a day without a time, so it has no hour.")

    def look(node: ast.AST) -> None:
        for child in ast.iter_child_nodes(node):
            look(child)
        if isinstance(node, ast.BinOp):
            sides = [kind(node.left), kind(node.right)]
            dates = [s in _DATES for s in sides]
            if all(dates):
                raise PipelineError(
                    f"{said(node)} works on two dates. For the days from one to the other, write "
                    f"days_between({said(node.right)}, {said(node.left)})."
                )
            if any(dates) and None not in sides:
                day, other = (node.left, sides[1]) if dates[0] else (node.right, sides[0])
                raise PipelineError(
                    f"{said(day)} is a date, and {other} cannot be calculated with it. For the days between two dates, "
                    f"write days_between(a, b)."
                )
        elif isinstance(node, ast.UnaryOp):
            if isinstance(node.op, ast.Not):
                a_test(node.operand, "not")
            else:
                a_number(node.operand, "A minus")
        elif isinstance(node, ast.Compare):
            alike([node.left, *node.comparators])
        elif isinstance(node, ast.BoolOp):
            for part in node.values:
                a_test(part, "and" if isinstance(node.op, ast.And) else "or")
        elif isinstance(node, ast.IfExp):
            a_test(node.test, "if")
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            call(node.func.id, node.args)

    try:
        look(_parse_formula(formula))
    except RecursionError as error:
        raise PipelineError(f"Cannot read the formula: {formula[:200]}") from error


def _reader_calls(formula: str) -> list[ast.Call]:
    calls = (n for n in ast.walk(_parse_formula(formula)) if isinstance(n, ast.Call))
    return [n for n in calls if isinstance(n.func, ast.Name) and n.func.id in READERS]


def reads_numbers(formula: str) -> bool:
    """Whether a formula reads numbers from text, such as `in_unit(weight, "kg")`."""
    return any(n.func.id in ("in_unit", "amount") for n in _reader_calls(formula))


def _refuse_unread(df: pl.DataFrame, step: dict) -> None:
    """Stop when a value of new rows could not be read, such as "52 stone" as kilograms. As a blank, the model would
    answer as if nobody had weighed. Where the formula still found an answer another way, nothing is wrong."""
    unread = pl.lit(False)
    columns: set[str] = set()
    for node in _reader_calls(step["formula"]):
        plain = _PLAIN_ARGUMENTS.get(node.func.id, set())
        given = [ast.unparse(a) for i, a in enumerate(node.args) if i not in plain]
        columns |= {c for text in given for c in formula_columns(text)}
        there = [compile_formula(text, df.schema).cast(pl.String).str.strip_chars() for text in given]
        failed = compile_formula(ast.unparse(node), df.schema).is_null()
        unread = unread | (failed & pl.all_horizontal((t != "").fill_null(False) for t in there))
    if not columns:
        return
    wrong = df.with_row_index("__at").filter(unread & pl.col("__made").is_null())
    if wrong.is_empty():
        return
    names = sorted(columns)
    rows = wrong[ROW] + 1 if ROW in wrong.columns else wrong["__at"].cast(pl.Int64) + 1
    shown = [" and ".join(str(v) for v in line) for line in wrong.select(names).head(20).iter_rows()]
    message = f"cannot be read by the fix that makes {step['name']}"
    details = [
        {"row": r, "column": ", ".join(names), "message": message, "code": "unreadable", "value": v}
        for r, v in zip(rows.head(20).to_list(), shown, strict=True)
    ]
    raise PipelineError(
        f"{', '.join(names)}: {wrong.height:,} {'value' if wrong.height == 1 else 'values'} {message}, such as "
        f"{shown[0]!r} in row {details[0]['row']:,}. Correct them, or leave them blank if they are not known.",
        "type_mismatch",
        details,
    )


def _is_true(formula: str, schema: pl.Schema, what: str) -> pl.Expr:
    """A formula that is true or false for each row, or a plain refusal."""
    test = compile_formula(formula, schema)
    try:
        kind = pl.DataFrame(schema=schema).select(test.alias("test")).schema["test"]
    except pl.exceptions.PolarsError as error:
        check_kinds(formula, schema)  # it may know better
        raise PipelineError(
            f"This {what} mixes types that cannot be compared: {formula}. Text needs quotes, numbers do not. "
            f"{_text_in(formula, schema)}".strip()
        ) from error
    if kind != pl.Boolean:
        raise PipelineError(f"A {what} must be true or false for each row, such as age > 30. Got: {formula}")
    return test


def filter_rows(lf: pl.LazyFrame, formula: str) -> pl.LazyFrame:
    """Rows where a formula is true. A formula that cannot work on this table is refused here, in words."""
    return lf.filter(_is_true(formula, lf.collect_schema(), "filter"))


STEPS = {
    *("derive", "filter", "replace", "fill", "blank", "tidy", "letters", "drop_missing", "dedupe", "rename"),
    *("python", "columns", "cell"),
}
VALUE_STEPS = {"fill", "blank", "tidy", "letters"}  # change values in `columns`
FOR_SOME_ROWS = {*VALUE_STEPS, "replace"}  # these can have `only_where`, a formula that says for which rows
KEEPS = ("first", "last", "highest", "lowest", "none")  # which of several repeated rows `dedupe` keeps
TAKES = (
    "filled",
    "highest",
    "lowest",
    "average",
    "total",
)  # what the row that stays can take from the others
ADDED = ("average", "total")
# Ways for `fill` to take values from other rows, in place of a fixed `value`. Those of NEIGHBOURS need rows that belong
# together, in some order; the others are worked out from all rows, so where models learn they belong to the
# preparation.
NEIGHBOURS = {"forward", "backward", "between", "same"}
NEEDS_WITHIN = (
    "how='same' takes the one known value of a patient or product. Say in `within` which column names them."
)
FILL_WAYS = {*NEIGHBOURS, "mean", "median", "common"}
_PLACE = "__place"
ROW_REMOVING = {
    "filter",
    "drop_missing",
    "dedupe",
}  # applied to training data only: scoring must answer every row


def as_names(given: str | list[str] | None) -> list[str]:
    """Columns that were given as one name, as a list or not at all."""
    return [given] if isinstance(given, str) and given else list(given or [])


def alike(df: pl.DataFrame, names: list[str]) -> pl.Series:
    """One text for each row, the same for rows that share their value in every one of these columns."""
    parts = [pl.col(n).cast(pl.String).fill_null("") for n in names]
    return df.select(pl.concat_str(parts, separator="\x1f")).to_series()


def step_columns(step: dict) -> set[str] | None:
    """Columns a step reads, or None when that cannot be known (python steps)."""
    op = step["op"]
    if op in ("derive", "filter"):
        return formula_columns(step["formula"])
    where = formula_columns(step["only_where"]) if step.get("only_where") else set()
    if op == "replace":
        return {*(step.get("columns") or [step["column"]]), *where}
    if op == "rename":
        return set(step["names"])
    if op == "fill" and step.get("how"):
        return {*step["columns"], *step.get("within", []), *as_names(step.get("order")), *where}
    if op == "columns":  # it reads no value, and a later file may lack one of them
        return set()
    if op == "cell":
        return {step["id"], step["column"]}
    if op == "python":
        return None
    return {*step.get("columns", []), *as_names(step.get("by")), *step.get("take", {}), *where}


def reads_neighbours(step: dict) -> bool:
    """Whether the values of a row depend on the other rows that come with it, also when new rows are scored."""
    return step["op"] == "fill" and step.get("how") in NEIGHBOURS


def changes(step: dict) -> set[str]:
    """Columns that already exist and get other values from a step."""
    if step["op"] not in VALUE_STEPS and step["op"] not in ("replace", "cell"):
        return set()
    return set(step.get("columns") or [step["column"]])


def only_for(step: dict, needed: set[str]) -> dict:
    """The part of a value step that concerns these columns, so that others need not be there. For new names, `needed`
    are the columns after the step."""
    if step["op"] == "rename":
        return {**step, "names": {a: b for a, b in step["names"].items() if b in needed}}
    if step["op"] not in VALUE_STEPS and not (step["op"] == "replace" and step.get("columns")):
        return step
    return {**step, "columns": [c for c in step["columns"] if c in needed]}


def back_through(step: dict, names: set[str]) -> set[str]:
    """How these columns were called before a step."""
    old = {b: a for a, b in step["names"].items()} if step["op"] == "rename" else {}
    return {old.get(c, c) for c in names}


def names_after(steps: list[dict], columns: Iterable[str]) -> dict[str, str]:
    """What the columns of a file are called after the table steps: {name in the file: name now}."""
    now = {c: c for c in columns}
    for step in steps:
        if step["op"] == "rename":
            now = {c: step["names"].get(n, n) for c, n in now.items()}
    return now


def names_before(steps: list[dict], columns: Iterable[str]) -> dict[str, str]:
    """The other way round: {name now: name in the file}."""
    return {n: c for c, n in names_after(steps, columns).items()}


def rename_step(step: dict, names: dict[str, str]) -> dict:
    """The same step after the columns it uses got other names."""
    out, op = dict(step), step["op"]
    if op in ("derive", "filter"):
        out["formula"] = rename_in_formula(step["formula"], names)
    if op == "rename":
        out["names"] = {names.get(a, a): b for a, b in step["names"].items() if names.get(a, a) != b}
    if op == "derive" or step.get("column"):
        key = "name" if op == "derive" else "column"
        out[key] = names.get(step[key], step[key])
    for key in ("id", "by"):
        if step.get(key):
            out[key] = names.get(step[key], step[key])
    if step.get("take"):
        out["take"] = {names.get(c, c): how for c, how in step["take"].items()}
    if step.get("only_where"):
        out["only_where"] = rename_in_formula(step["only_where"], names)
    for key in ("columns", "within", "leave_out"):
        if step.get(key):
            out[key] = [names.get(c, c) for c in step[key]]
    if given := step.get("order"):  # one column, or several
        out["order"] = names.get(given, given) if isinstance(given, str) else [names.get(c, c) for c in given]
    out |= {
        k: names.get(step[k], step[k]) for k in ("counts", "per", "weighs", "by") if k in step
    }  # what a count is divided by
    if given := step.get("watched"):  # the answers about dates, see watched.py
        dates = ("start", "end", "until", "entry")
        out["watched"] = {k: names.get(v, v) if k in dates else v for k, v in given.items()}
    return out


def columns_after(steps: list[dict], columns: Iterable[str]) -> list[str]:
    """The names of the columns that are there after the steps, in their order. Own code can do anything, so what it
    adds or takes away is not known here."""
    there = list(columns)
    for step in steps:
        if step["op"] == "rename":
            there = [step["names"].get(c, c) for c in there]
        elif step["op"] == "derive" and step["name"] not in there:
            there.append(step["name"])
        elif step["op"] == "columns":
            there = in_order(there, step)
    return there


def in_order(columns: Iterable[str], step: dict) -> list[str]:
    """The columns after a `columns` step. It names them, so a later file can have others: a new one goes to the end,
    and one that is missing is passed over."""
    there, out = list(columns), set(step.get("leave_out", []))
    first = [c for c in step.get("order", []) if c in there]
    return [c for c in dict.fromkeys([*first, *there]) if c not in out]


def ranked(df: pl.DataFrame, by: str) -> pl.Expr:
    """The values of a column that can say which row comes first. What is not a number counts as a blank."""
    if by not in df.columns:
        raise PipelineError(f"No column named {by}.", "column_missing")
    if not (_is_numeric(df.schema[by]) or df.schema[by].is_temporal()):
        raise PipelineError(f"'{by}' holds text. The highest or lowest value needs numbers or dates.")
    return pl.col(by).fill_nan(None) if df.schema[by].is_float() else pl.col(by)


def _without_repeats(df: pl.DataFrame, step: dict) -> pl.DataFrame:
    """One row of those that are the same in some columns, or in all. Where several are as high, the first stays."""
    subset, keep = step.get("columns") or [c for c in df.columns if c != ROW], step.get("keep", "first")
    if step.get("take"):
        return _merged(df, step, subset)
    if keep not in ("highest", "lowest"):
        return df.unique(subset=subset, keep=keep, maintain_order=True)
    high = ranked(df, step["by"]).alias("__high")
    rows = df.lazy().select(*subset, high).with_row_index(_PLACE)
    rows = rows.sort("__high", _PLACE, descending=[keep == "highest", False], nulls_last=True)
    places = rows.unique(subset=subset, keep="first", maintain_order=True).select(_PLACE).collect()
    return df[places[_PLACE].sort()]


def _merged(df: pl.DataFrame, step: dict, subset: list[str]) -> pl.DataFrame:
    """The row that stays, with values of the others: `take` says for a column how."""
    if gone := [c for c in step["take"] if c not in df.columns]:
        raise PipelineError(f"No column named {', '.join(gone)}.", "column_missing")
    left = _without_repeats(df, {k: v for k, v in step.items() if k != "take"})
    first = (~pl.col(ROW).is_in(left[ROW].implode())).alias("__after")
    rows, made = df.with_row_index(_PLACE).with_columns(first).sort("__after", _PLACE), []
    for column, how in step["take"].items():
        value, dtype = pl.col(column), df.schema[column]
        if dtype.is_float():
            value = value.fill_nan(None)
        if how != "filled" and not (dtype.is_numeric() or (dtype.is_temporal() and how not in ADDED)):
            raise PipelineError(f"'{column}' cannot give the {how} value: it holds no numbers.")
        if how == "average" and dtype.is_integer():
            raise PipelineError(
                f"'{column}' holds whole numbers, and an average has decimals. Change its type to number first."
            )
        ways = {"filled": value.drop_nulls().first(), "highest": value.max(), "lowest": value.min()}
        ways |= {"average": value.mean()} if how == "average" else {}
        if how == "average" and isinstance(dtype, pl.Decimal):  # it has more places than the column
            dtype = pl.Float64()
        # A total of blanks alone is a blank, and no 0.
        ways |= {"total": pl.when(value.count() > 0).then(value.sum())} if how == "total" else {}
        made.append(ways[how].cast(dtype).alias(column))
    found = rows.lazy().group_by(subset, maintain_order=True).agg(pl.col(ROW).first(), *made).collect()
    return left.with_columns(pl.col(ROW).replace_strict(found[ROW], found[c]).alias(c) for c in step["take"])


def _exactly(value: Any, dtype: pl.DataType, column: str) -> pl.Expr:
    """Like `_typed`, also for whole numbers of so many digits that a browser gets them as text, and for times of day,
    which steps see in hours."""
    if dtype.is_integer() and isinstance(value, str) and re.fullmatch(r"-?\d+", value):
        value = int(value)
    if dtype.is_float() and is_clock(value):
        value = pl.select(pl.lit(value).alias("at")).select(hours_of(clock("at", pl.String())))
        value = value.item()
    return _typed(value, dtype, column)


def is_clock(value: Any) -> bool:
    """Whether somebody wrote a time of day, such as 16:55."""
    return isinstance(value, str) and re.match(r"\s*\d{1,2}:\d{2}", value) is not None


def cell_at(df: pl.DataFrame, step: dict) -> tuple[pl.Expr, str | None]:
    """The one row that a `cell` step means, and why nothing changes otherwise: "absent" or "twice" for the row,
    "changed" when it holds another value than the one that was corrected."""
    name, column = step["id"], step["column"]
    here = (pl.col(name) == _exactly(step["is"], df.schema[name], name)).fill_null(False)
    old = step.get("old")
    value = pl.col(column)
    if df.schema[column].is_float():
        value = value.fill_nan(None)
    fits = value.is_null() if old is None else value == _exactly(old, df.schema[column], column)
    rows, same = df.select(here.sum().alias("rows"), (here & fits.fill_null(False)).sum().alias("same")).row(
        0
    )
    return here, "absent" if not rows else "twice" if rows > 1 else None if same else "changed"


def _corrected(df: pl.DataFrame, step: dict) -> tuple[pl.DataFrame, str | None]:
    """One value of one row, found by its name and by the value it had. Anything in doubt changes nothing."""
    here, why = cell_at(df, step)
    if why:
        return df, why
    dtype, new = df.schema[step["column"]], step.get("new")
    new = pl.lit(None, dtype) if new is None else _exactly(new, dtype, step["column"]).cast(dtype)
    return df.with_columns(
        pl.when(here).then(new).otherwise(pl.col(step["column"])).alias(step["column"])
    ), None


def _for_some_rows(before: pl.DataFrame, after: pl.DataFrame, step: dict) -> pl.DataFrame:
    """The new values only where the condition holds. Where nobody can say, because a value is blank, all stays."""
    where = before.select(_is_true(step["only_where"], before.schema, "condition").alias("where"))["where"]
    for name in changes(step):
        old, new = before[name], after[name]
        if old.dtype != new.dtype and not (old.dtype.is_numeric() and new.dtype.is_numeric()):
            raise PipelineError(
                f"This makes another type of '{name}', which only the whole column can have. Leave out the condition."
            )
        after = after.with_columns(pl.when(where.fill_null(False)).then(new).otherwise(old).alias(name))
    return after


def _rename(df: pl.DataFrame, names: dict[str, str]) -> pl.DataFrame:
    """A column that is not there is passed over: new rows have no target, and a later file may have the new name."""
    there = {a: b for a, b in names.items() if a in df.columns}
    if taken := sorted({b for b in there.values() if b in df.columns and b not in there}):
        raise PipelineError(
            f"There is already a column {' and '.join(taken)}. Choose another name.", "exists"
        )
    return df.rename(there)


def _typed(value: Any, dtype: pl.DataType, column: str) -> pl.Expr:
    """A value the user typed, as a value of the column."""
    if dtype.is_temporal():
        return _date(str(value)).cast(dtype)
    try:
        if dtype == pl.Boolean:
            return pl.lit({"true": True, "yes": True, "false": False, "no": False}[str(value).lower()])
        if dtype.is_integer() and float(value) == int(float(value)):
            return pl.lit(value if isinstance(value, int) else int(float(value)), dtype=dtype)
        if dtype.is_float() and np.isfinite(float(value)):
            return pl.lit(float(value), dtype=dtype)
        if dtype == pl.String:
            return pl.lit(str(value))
    except (KeyError, TypeError, ValueError, OverflowError):
        pass
    kind = "whole numbers" if dtype.is_integer() else "numbers" if dtype.is_float() else "yes or no"
    raise PipelineError(f"'{value}' does not fit in '{column}', which holds {kind}.")


MATCHES = ("whole", "part", "pattern")  # what `replace` looks for: a whole value, letters in it, or a pattern
BECOMES = ("keep", "number", "text")  # what a column that holds no text is after `replace`


def check_replace(step: dict) -> None:
    """Refuse a `replace` step that says something it cannot do."""
    values, match = step["values"], step.get("match", "whole")
    if not isinstance(values, dict):
        raise PipelineError('values must say what becomes what, such as {"N.Y.": "New York"}.')
    if match not in MATCHES:
        raise PipelineError(f"match must be one of: {', '.join(MATCHES)}. Got: {match!r}.")
    if step.get("type") not in (None, *BECOMES):
        raise PipelineError(f"type must be one of: {', '.join(BECOMES)}. Got: {step['type']!r}.")
    if step.get("alone") and (
        match != "whole" or step.get("any_case") or step.get("type") != "text" or not step.get("column")
    ):
        raise PipelineError('alone goes with whole values of one column that become text: "type": "text".')
    if match != "whole" and "" in values:
        raise PipelineError(
            "Say which letters to replace. Nothing at all is found between every two letters."
        )
    if match == "pattern":
        for pattern, new in values.items():
            try:
                pl.select(pl.lit("a").str.contains(pattern))  # a single sign is no pattern to `replace_all`
                pl.select(pl.lit("a").str.replace_all(pattern, _numbered(new)))
            except pl.exceptions.PolarsError as error:
                said = (re.findall(r"error: (.+)", str(error)) or ["It breaks the rules of patterns"])[
                    -1
                ].rstrip(".")
                raise PipelineError(
                    f"This pattern cannot be read: {pattern}. {said[:1].upper()}{said[1:]}. To find these very signs, "
                    "replace a part of the text instead of a pattern.",
                    "pattern",
                ) from error
    if step.get("any_case") and match == "whole":
        meant: dict[str, Any] = {}
        for old, new in values.items():
            if meant.setdefault(old.lower(), new) != new:
                raise PipelineError(
                    f"'{old}' is there twice with different new values, when capitals make no difference."
                )


def _literal(text: str) -> str:
    """A pattern that finds these very signs."""
    return re.sub(r"([\\.+*?()|\[\]{}^$#&~-])", r"\\\1", text)


def _numbered(new: Any) -> str:
    """`$1` for the first group of a pattern, also right before a letter: `$1st`."""
    return re.sub(r"\$(\d+)", r"${\1}", "" if new is None else str(new))


def _by_name(text: pl.Expr, values: dict[str, str]) -> pl.Expr:
    """New values for names of rows. A blank name, or one that several rows have, says of none which row it is, so each
    of these gets a value that no other row has."""
    place = pl.format("row {}", pl.col(ROW))
    several = pl.when(text.is_null()).then(place).otherwise(pl.format("{} ({})", text, place))
    return pl.when(names_one(text)).then(text.replace(list(values), list(values.values()))).otherwise(several)


def names_one(name: pl.Expr) -> pl.Expr:
    """Whether a value names its row and no other."""
    return name.is_not_null() & (pl.len().over(name) == 1)


def _replaced(step: dict, name: str, dtype: pl.DataType) -> pl.Expr:
    """What `replace` makes of one column. Without `type` every column becomes text, as in steps saved before there was
    a choice."""
    check_replace(step)
    column, values, match = pl.col(name), step["values"], step.get("match", "whole")
    loose, becomes = bool(step.get("any_case")), step.get("type")
    if step.get("alone"):
        return _by_name(column.cast(pl.String), values).alias(name)
    if match != "whole":  # one line after the other
        if dtype != pl.String:
            raise PipelineError(f"'{name}' does not hold text, so only whole values can be replaced in it.")
        text = column
        for old, new in values.items():
            if match == "part" and not loose:
                text = text.str.replace_all(old, "" if new is None else str(new), literal=True)
            else:
                new = (
                    str("" if new is None else new).replace("$", "$$") if match == "part" else _numbered(new)
                )
                old = _literal(old) if match == "part" else old
                text = text.str.replace_all(f"(?i){old}" if loose else old, new)
        return pl.when((text != "") | (column == "")).then(text).alias(name)  # nothing left: a blank
    if becomes in (None, "text") or dtype == pl.String:
        text = column.cast(pl.String)
        if not loose:
            return text.replace(list(values), list(values.values()))
        small = {old.lower(): new for old, new in values.items()}
        new = pl.Series([None if v is None else str(v) for v in small.values()], dtype=pl.String)
        return text.str.to_lowercase().replace_strict(list(small), new, default=text).alias(name)
    if becomes == "number":
        if not dtype.is_numeric():
            raise PipelineError(f"'{name}' does not hold numbers, so it cannot stay a number.")
        dtype = pl.Float64()
    old = pl.select(_exactly(v, dtype, name).alias(f"{i}") for i, v in enumerate(values)).row(0)
    try:
        new = pl.select(
            (pl.lit(None, dtype) if v in (None, "") else _exactly(v, dtype, name)).alias(f"{i}")
            for i, v in enumerate(values.values())
        ).row(0)
    except PipelineError as error:
        decimals = 'numbers with decimals ("type": "number") or ' if dtype.is_integer() else ""
        raise PipelineError(
            f'{error} Say what the column should become: {decimals}text ("type": "text").', "type_changes"
        ) from error
    return column.cast(dtype).replace(pl.Series(old, dtype=dtype), pl.Series(new, dtype=dtype)).alias(name)


# Letters that are no letter with an accent to Unicode.
_NO_ACCENT = {"ø": "o", "ł": "l", "ß": "ss", "æ": "ae", "œ": "oe", "đ": "d", "ð": "d", "þ": "th", "ı": "i"}
_NO_ACCENT |= {"Ø": "O", "Ł": "L", "ẞ": "SS", "Æ": "Ae", "Œ": "Oe", "Đ": "D", "Ð": "D", "Þ": "Th"}


def _without_accents(column: pl.Expr) -> pl.Expr:
    """São as Sao. Only Latin and Greek letters: elsewhere such a mark makes another letter."""
    bare = column.str.normalize("NFD").str.replace_all(r"([\p{Latin}\p{Greek}])\p{Mn}+", "${1}")
    return bare.str.normalize("NFC").str.replace_many(list(_NO_ACCENT), list(_NO_ACCENT.values()))


# Text that was saved as UTF-8 and read as if every byte were a letter of Windows-1252 or Latin-1: "SÃ£o" for "São".
# Windows-1252 has no letter for five bytes; programs then leave the bare sign that Latin-1 has there.
_AS_BYTES = {chr(b): b for b in range(256)}
_AS_BYTES |= {bytes([b]).decode("cp1252"): b for b in range(128, 160) if b not in (129, 141, 143, 144, 157)}
BROKEN = (
    "[\u00c2-\u00f4][" + "".join(sorted(re.escape(c) for c, b in _AS_BYTES.items() if 128 <= b < 192)) + "]"
)


def mended(text: str) -> str:
    """Text with its letters put right if it was read in the wrong encoding, once or twice. Everything else, and what
    cannot be put right without a loss, comes back as it is."""
    once = _undone(text)
    best = text if once is None else _undone(once) or once
    # Where a bare sign is left, something was lost before.
    return text if any(_unlikely(c) or "\x80" <= c <= "\x9f" for c in best) else best


def _undone(text: str) -> str | None:
    if text.isascii() or _RIGHT.search(text):
        return None
    try:
        better = bytes(_AS_BYTES[c] for c in text).decode("utf-8")
    except (KeyError, UnicodeDecodeError):
        return None
    if any(_unlikely(c) for c in better if c not in _AS_BYTES) or _TWO_SCRIPTS.search(better):
        return None
    return better


# What can just as well be right stays. A word in capitals can end in such a letter before a sign: NESCAFÉ™, IRMÃ… or
# “BLÄ“. And a small letter does not come after two capitals: IRMÃ and a fixed space, not IRMà.
_RIGHT = re.compile(
    r"[A-ZÀ-ÖØ-Þ][À-ÖØ-Þ][^\w\x80-\x9f](?!\w)|(?<![a-zß-ÿ])[ÄÅ][“”„](?!\w)|[A-ZÀ-ÖØ-Þ]{2}Ã[\xa0-\xbf]"
)
_TWO_SCRIPTS = re.compile(r"[A-Za-zÀ-ɏ][Ͱ-λν-᳿]|[Ͱ-λν-᳿][A-Za-zÀ-ɏ]")
_USUAL = set("ƏƠơƯưǍǎǏǐǑǒǓǔǦǧȘșȚțə") | {
    chr(c) for c in (*range(0x300, 0x305), *range(0x306, 0x30D), 0x323, 0x327, 0x328)
}


def _unlikely(c: str) -> bool:
    """A sign that names and words hardly ever hold. Where one comes out, the text was right before."""
    code = ord(c)
    rare = 0x180 <= code < 0x370 or 0x700 <= code < 0x900
    return (rare and c not in _USUAL) or unicodedata.category(c) in ("Cn", "Co", "Cs")


def all_mended(values: pl.Series) -> pl.Series:
    """Each different text once, and only those that hold such a pair of letters."""
    odd = values.filter(values.str.contains(BROKEN).fill_null(False)).unique()
    right = {old: new for old in odd if (new := mended(old)) != old}
    return values.replace(list(right), list(right.values())) if right else values


def _new_values(step: dict, name: str, dtype: pl.DataType) -> pl.Expr:
    """What `fill`, `blank`, `tidy` or `letters` makes of one column."""
    column, op = pl.col(name), step["op"]
    if op == "fill":
        return pl.coalesce(column, _exactly(step["value"], dtype, name)).alias(name)
    if op == "tidy":
        if dtype != pl.String:
            raise PipelineError(f"'{name}' does not hold text, so there is nothing to tidy.")
        text = _without_accents(column) if step.get("accents") else column
        text = text.str.replace_all(r"\s+", " ").str.strip_chars()
        cases = {"lower": "to_lowercase", "upper": "to_uppercase", "title": "to_titlecase"}
        if case := step.get("case"):
            if case not in cases:
                raise PipelineError(f"case must be one of: {', '.join(cases)}. Got: {case!r}.")
            text = getattr(text.str, cases[case])()
        return pl.when(text != "").then(text).alias(name)
    if op == "letters":
        if dtype != pl.String:
            raise PipelineError(f"'{name}' does not hold text, so no letter in it can be broken.")
        return column.map_batches(all_mended, return_dtype=pl.String).alias(name)
    tests = [column == _exactly(v, dtype, name) for v in step.get("values", [])]
    if (step.get("below") is not None or step.get("above") is not None) and dtype in (pl.String, pl.Boolean):
        raise PipelineError(f"'{name}' does not hold numbers or dates, so it has no lowest or highest value.")
    # A limit may have decimals where the column has none.
    limit = pl.Float64() if dtype.is_integer() else dtype
    if step.get("below") is not None:
        tests.append(column < _exactly(step["below"], limit, name))
    if step.get("above") is not None:
        tests.append(column > _exactly(step["above"], limit, name))
    return pl.when(pl.any_horizontal(tests)).then(None).otherwise(column).alias(name)


def _fill_from_rows(df: pl.DataFrame, step: dict) -> pl.DataFrame:
    """Fill blanks from other rows: the last or next known value, a straight line between the two, or the average, middle
    or most common value. `within` keeps rows apart, such as those of different patients. `order` says which row
    comes first, the lowest number or the earliest date: one column, or several, where each next one decides between
    rows that are the same in those before it. Rows that are the same in all of them, or without `order`, stay in the
    order of the table. A row whose `within` or `order` is blank has no place among the others, so it stays as it is."""
    how, within, order = step["how"], step.get("within") or [], as_names(step.get("order"))
    if how == "same" and not within:
        raise PipelineError(NEEDS_WITHIN)
    if absent := [c for c in [*step["columns"], *within, *order] if c not in df.columns]:
        raise PipelineError(f"No column named {', '.join(absent)}.", "column_missing")
    for name in order:
        if not (_is_numeric(df.schema[name]) or df.schema[name].is_temporal()):
            raise PipelineError(f"'{name}' holds text. The order needs a column with dates or numbers.")
    for name in step["columns"]:
        if how in ("mean", "median", "between") and not df.schema[name].is_numeric():
            raise PipelineError(f"'{name}' does not hold numbers. Use forward, backward or common for it.")
    placed = pl.all_horizontal(pl.col(c).is_not_null() for c in [*within, *(order or [_PLACE])])
    keep_apart = [*(pl.col(c) for c in within), placed.alias("__placed")]
    by = [pl.col(c) for c in order or [_PLACE]]
    # A straight line needs one number for how far apart rows are. With several columns every step counts the same.
    along = by[0].fill_null(strategy="zero") if len(by) == 1 else pl.struct(by).rank("dense").over(keep_apart)

    def filled(name: str) -> pl.Expr:
        column = pl.col(name)
        if how in ("mean", "median"):
            new = getattr(column, how)().over(keep_apart)
        elif (
            how == "same"
        ):  # a fact about them all, such as a birth date; where they disagree nobody knows which is right
            known = column.drop_nulls()
            new = pl.when(known.n_unique().over(keep_apart) == 1).then(known.first().over(keep_apart))
        elif how == "common":  # the first of several that are as common, so the answer never varies
            new = column.drop_nulls().mode().min().over(keep_apart)
        elif how == "between":
            new = column.cast(pl.Float64).interpolate_by(along)
            new = new.over(keep_apart)
        else:
            new = getattr(column, f"{how}_fill")().over(keep_apart, order_by=[*by, pl.col(_PLACE)])
        return pl.when(column.is_null() & placed).then(new).otherwise(column).alias(name)

    return df.with_row_index(_PLACE).with_columns(filled(c) for c in step["columns"]).drop(_PLACE)


def apply_steps(
    df: pl.DataFrame,
    steps: list[dict],
    *,
    scoring: bool = False,
    code: Path | Code | None = None,
    from_rows: bool = True,
    refuse_unread: bool = False,
    first: int = 1,
):
    """Run table steps in order, `first` being the number of the first one. Returns the table and a before/after row count for each step.

    Without `from_rows`, blanks of rows to score are not filled from the rows around them: an answer must not depend
    on which rows were sent together. With `refuse_unread`, a value that a formula cannot read is an error."""
    log = []
    for number, step in enumerate(steps, first):
        before, op, whole = df.height, step.get("op"), df
        try:
            if op not in STEPS:
                raise PipelineError(f"Unknown step '{op}'. Use one of: {', '.join(sorted(STEPS))}.")
            if scoring and op in ROW_REMOVING:
                log.append({"step": number, "op": op, "before": before, "after": before, "skipped": True})
                continue
            if op == "derive":
                before_it = df
                df = df.with_columns(compile_formula(step["formula"], df.schema).alias(step["name"]))
                if refuse_unread:
                    _refuse_unread(before_it.with_columns(df[step["name"]].alias("__made")), step)
                if df.schema[step["name"]].is_float():  # 1 / 0 has no answer, so it is a blank
                    made = pl.col(step["name"])
                    df = df.with_columns(pl.when(made.is_finite()).then(made).alias(step["name"]))
            elif op == "filter":
                df = filter_rows(df.lazy(), step["formula"]).collect()
            elif op == "replace":
                changed = step.get("columns") or [step["column"]]
                if absent := [c for c in changed if c not in df.columns]:
                    raise PipelineError(f"No column named {', '.join(absent)}.", "column_missing")
                apart = 0
                if step.get("alone"):
                    apart = df.select((~names_one(pl.col(changed[0]))).sum()).item()
                df = df.with_columns([_replaced(step, c, df.schema[c]) for c in changed])
                if apart:
                    log.append({"step": number, "op": op, "before": before, "after": before, "apart": apart})
                    continue
            elif op == "fill" and step.get("how"):
                if step["how"] not in FILL_WAYS:
                    raise PipelineError(f"how must be one of: {', '.join(sorted(FILL_WAYS))}.")
                # An average of the rows to score is not the one the model knows. Its preparation fills these blanks.
                if not scoring or (from_rows and step["how"] in NEIGHBOURS):
                    df = _fill_from_rows(df, step)
            elif op in VALUE_STEPS:
                absent = [c for c in step["columns"] if c not in df.columns]
                if absent:
                    raise PipelineError(f"No column named {', '.join(absent)}.", "column_missing")
                df = df.with_columns([_new_values(step, c, df.schema[c]) for c in step["columns"]])
            elif op == "drop_missing":
                df = df.drop_nulls(step["columns"])
            elif op == "rename":
                absent = [c for c in step["names"] if c not in df.columns]
                df = _rename(df, step["names"])
                if absent:
                    log.append(
                        {"step": number, "op": op, "before": before, "after": before, "absent": absent}
                    )
                    continue
            elif op == "dedupe":
                df = _without_repeats(df, step)
            elif op == "columns":
                there = df.columns
                df = df.select(ROW, *in_order([c for c in there if c != ROW], step))
                if absent := [
                    c for c in [*step.get("order", []), *step.get("leave_out", [])] if c not in there
                ]:
                    log.append(
                        {"step": number, "op": op, "before": before, "after": before, "absent": absent}
                    )
                    continue
            elif op == "cell":
                if not scoring and (
                    absent := [c for c in (step["id"], step["column"]) if c not in df.columns]
                ):
                    raise PipelineError(f"No column named {', '.join(absent)}.", "column_missing")
                # New rows need not say who they are. Then none of them can be the one that was corrected.
                df, why = _corrected(df, step) if step["id"] in df.columns else (df, "absent")
                if why:
                    log.append({"step": number, "op": op, "before": before, "after": before, "not_done": why})
                    continue
            else:
                df = _python_step(df, step, code)
            if step.get("only_where") and op in FOR_SOME_ROWS:
                df = _for_some_rows(whole, df, step)
        except PipelineError as error:
            raise PipelineError(f"Step {number}: {error}", error.code, error.details) from error
        except (pl.exceptions.PolarsError, KeyError) as error:
            if op == "derive":
                try:
                    check_kinds(step["formula"], df.schema)
                except PipelineError as better:
                    raise PipelineError(f"Step {number}: {better}") from error
                if text := _text_in(step["formula"], df.schema):
                    raise PipelineError(
                        f"Step {number}: this formula calculates with text. {text}"
                    ) from error
                raise PipelineError(
                    f"Step {number}: this formula puts together what does not fit: {step['formula'][:200]}. Check that "
                    "each function gets what it works on, such as a number, text or a date."
                ) from error
            raise PipelineError(f"Step {number} ({op}) failed: {error}") from error
        log.append({"step": number, "op": op, "before": before, "after": df.height})
    return df, log


read_code: Callable[[Path], bytes] = Path.read_bytes  # the app sets one that refuses code nobody allowed


class Code(NamedTuple):
    """A Python file as it was read once, so that what runs is what was checked."""

    file: Path
    source: bytes


def _python_step(df: pl.DataFrame, step: dict, code: Path | Code | None) -> pl.DataFrame:
    if code is None or not (isinstance(code, Code) or Path(code).is_file()):
        raise PipelineError("this step needs steps.py in the project folder.")
    try:
        file, source = code if isinstance(code, Code) else (Path(code), read_code(Path(code)))
        module = _load_module("project_steps", file, source)
        function = getattr(module, step["function"], None)
        if function is None:
            raise PipelineError(f"steps.py has no function '{step['function']}'.")
        out = function(df)
    except (PipelineError, MemoryError):
        raise
    except Exception as error:  # any mistake in the user's own code
        raise PipelineError(
            f"{step['function']} in steps.py failed: {type(error).__name__}: {error}"
        ) from error
    if not isinstance(out, pl.DataFrame) or ROW not in out.columns or not out[ROW].equals(df[ROW]):
        raise PipelineError(
            f"{step['function']} must return a DataFrame with the same rows in the same order."
        )
    return out


def _load_module(name: str, code: Path, source: bytes) -> ModuleType:
    """Run exactly this text. Python's own import would also trust a compiled copy in __pycache__, which can hold
    another program, and would follow a line that names another encoding than the one the user was shown."""
    try:
        text = source.decode("utf-8-sig")
    except UnicodeDecodeError as error:
        raise PipelineError(f"{code.name} is not saved as UTF-8 text. Save it as UTF-8.") from error
    module = ModuleType(name)
    module.__file__ = str(code)
    exec(compile(text, str(code), "exec", dont_inherit=True), module.__dict__)
    return module


# ---------------------------------------------------------------- splitting

STRATEGIES = {
    "random": "rows are shuffled",
    "stratified": "each fold has the same share of each class",
    "group": "all rows of a group stay together",
    "time": "validation rows always come after the rows trained on",
}


def shown_twice(when: pl.Series, zone: str) -> pl.Series:
    """Which of these times the clocks of a zone showed twice, because they were put back."""
    first, last = (
        when.dt.replace_time_zone(zone, ambiguous=a, non_existent="null") for a in ("earliest", "latest")
    )
    return (first != last).fill_null(False)


def _one_hour(when: pl.Series, zone: str) -> pl.Series:
    """Rows hold what the clocks showed, which does not say what came first in the hour that they showed twice. So all
    of that hour counts as one moment, and no cut can fall into it."""
    rows = pl.DataFrame({"at": when, "twice": shown_twice(when, zone)})
    begins = pl.col("at").min().over("twice", pl.col("at").dt.date())
    return rows.select(pl.when("twice").then(begins).otherwise("at").alias("at"))["at"]


def assign_folds(
    df: pl.DataFrame, split: dict, target: str, test: pl.Series | list[int] | None = None
) -> np.ndarray:
    """Give each row a fold number, or TEST. Depends only on the data, the settings and the seed. `test` are the numbers
    of the test rows, when those of another table were kept."""
    if test is not None:
        held = df[ROW].is_in(pl.Series(test, dtype=df[ROW].dtype).implode()).to_numpy()
        folds = np.full(df.height, TEST, dtype=np.int16)
        folds[~held] = assign_folds(df.filter(pl.Series(~held)), {**split, "test_size": 0}, target)
        return folds
    strategy, k, seed = split["strategy"], int(split["folds"]), int(split["seed"])
    share, n = float(split["test_size"]), df.height
    if strategy not in STRATEGIES:
        raise PipelineError(f"Unknown split strategy '{strategy}'. Use one of: {', '.join(STRATEGIES)}.")
    if not 2 <= k <= 50 or not 0 <= share < 0.9:
        raise PipelineError("Use 2 to 50 folds and a test share from 0 up to 0.9.")
    if n < 2 * k:
        raise PipelineError(f"{n} rows are too few for {k} folds.")
    rng = np.random.default_rng(seed)
    folds = np.empty(n, dtype=np.int16)
    if strategy == "random":
        order = rng.permutation(n)
        n_test = round(n * share)
        folds[order[:n_test]] = TEST
        folds[order[n_test:]] = np.arange(n - n_test) % k
    elif strategy == "stratified":
        labels = df[target].cast(pl.String).to_numpy()
        offset = 0
        sizes = sorted(df[target].cast(pl.String).value_counts(name="__rows").iter_rows())
        rare = [f"'{label}' ({size})" for label, size in sizes if size - round(size * share) < k]
        if rare:
            raise PipelineError(
                f"Too few rows for {k} folds in {len(rare)} class(es): {', '.join(rare[:10])}. Use fewer folds, "
                "join rare outcomes with others (their names can be changed), or leave them out with a filter step."
            )
        for label, _ in sizes:
            rows = rng.permutation(np.flatnonzero(labels == label))
            n_test = round(len(rows) * share)
            folds[rows[:n_test]] = TEST
            folds[rows[n_test:]] = (np.arange(len(rows) - n_test) + offset) % k
            offset += len(rows) - n_test
    elif strategy == "group":
        groups = df[split["group"]]
        if groups.null_count():
            raise PipelineError(f"Group column '{split['group']}' has missing values.")
        names, codes = np.unique(groups.cast(pl.String).to_numpy(), return_inverse=True)
        if len(names) < k + (1 if share else 0):
            raise PipelineError(f"{len(names)} groups are too few for {k} folds and a test set.")
        # Splits made before 2026-12-27 have groups of an even size, whatever they hold.
        if split.get("balanced"):
            labels = df[target].cast(pl.String)
            # True is the first way, in which large groups went to the test rows too often.
            way = int(split["balanced"])
            return _balanced_groups(codes, labels, k, share, rng, bool(split.get("once")), way)[codes]
        # Where each ID counts once, the shares are shares of the IDs and not of their rows.
        sizes = np.ones(len(names), dtype=int) if split.get("once") else np.bincount(codes)
        whole = int(sizes.sum())
        order = rng.permutation(len(names))
        place, taken = np.empty(len(names), dtype=np.int16), 0
        rest, held = [], 0  # at least one group has to stay for each fold
        for g in order:
            if share and taken + sizes[g] / 2 <= whole * share and len(order) - held > k:
                place[g], taken, held = TEST, taken + sizes[g], held + 1
            else:
                rest.append(g)
        if share and taken == 0:  # every group is larger than the requested share: hold out the smallest
            smallest = min(rest, key=lambda g: (sizes[g], g))
            place[smallest] = TEST
            rest.remove(smallest)
        load = np.zeros(k)
        for g in sorted(
            rest, key=lambda g: -sizes[g]
        ):  # largest first keeps folds even; ties keep the shuffle
            place[g] = int(np.argmin(load))
            load[place[g]] += sizes[g]
        folds = place[codes]
    else:
        when = df[split["time"]]
        if when.null_count():
            raise PipelineError(f"Time column '{split['time']}' has missing values.")
        if split.get("zone"):
            when = _one_hour(when, split["zone"])
        _, codes = np.unique(when.to_physical().to_numpy(), return_inverse=True)
        end = np.cumsum(np.bincount(codes)) / n  # share of rows up to and including each moment
        block = np.minimum((end - 1e-12) / (1 - share) * (k + 1), k + 1).astype(int)
        place = (
            np.where(end <= 1 - share + 1e-12, np.minimum(block, k), TEST) if share else np.minimum(block, k)
        )
        folds = place.astype(np.int16)[codes]  # fold 0 is training-only history; 1..k are validated in turn
        if len(set(folds.tolist()) - {TEST}) < k + 1 or (share and not (folds == TEST).any()):
            raise PipelineError(f"'{split['time']}' has too few distinct moments for {k} folds.")
    return folds


ONE_BY_ONE = (
    5_000  # groups that are placed with a look at all parts; the smaller ones after them are dealt out
)


PLACING = 2  # how `_balanced_groups` places groups in new splits; older ones say True, which is 1


def _balanced_groups(
    codes: np.ndarray,
    labels: pl.Series,
    k: int,
    share: float,
    rng: np.random.Generator,
    once: bool = False,
    way: int = PLACING,
) -> np.ndarray:
    """The part of each group: a fold number, or TEST. Every part gets its share of the rows and of each outcome, as
    near as whole groups allow; with `once`, its share of the groups. An outcome that only one or two groups hold is
    kept for learning. Groups of any size are as likely to be test rows, or scores would be those of large groups."""
    names, outcome = np.unique(labels.to_numpy(), return_inverse=True)
    groups = int(codes.max()) + 1
    held = np.bincount(codes * len(names) + outcome, minlength=groups * len(names)).reshape(groups, -1)
    if once:
        held = held / held.sum(axis=1, keepdims=True)
    held = np.column_stack([held.sum(axis=1), held]).astype(float)
    held /= held.sum(axis=0)  # a rare outcome counts as much as a common one
    rare = (held[:, (held > 0).sum(axis=0) < 3] > 0).any(axis=1)
    # Large and one-sided groups come first, while every part still has room. Among alike ones chance decides.
    weight = (held**2).sum(axis=1)
    order = rng.permutation(groups)
    order = order[np.argsort(-np.floor(np.log2(weight[order]) / 2), kind="stable")]
    goal = np.full(k + 1, (1 - share) / k)
    goal[k] = share  # the last part holds the test rows
    have, place = np.zeros((k + 1, held.shape[1])), np.empty(groups, dtype=np.int16)
    empty, first = k, order[:ONE_BY_ONE]
    for i, g in enumerate(first):
        x = held[g]
        if way == 1:  # how much further from its share each part would be with this group
            cost = (x * (x + 2 * (have - goal[:, None]))).sum(axis=1)
        else:  # how full each part is for its share. Chance decides between parts that are less than this group apart.
            much = rng.random(k + 1)[:, None] * x
            cost = (x * (have + much)).sum(axis=1) / np.maximum(goal, 1e-12)
        full = have[k, 0] + x[0] > 1.25 * share
        if not share or full or rare[g] or groups - i <= empty:
            cost[k] = np.inf
        part = int(np.argmin(cost))
        empty -= part < k and not have[part, 0]
        have[part] += x
        place[g] = part
    if groups > ONE_BY_ONE:
        rest = order[ONE_BY_ONE:]
        rest = rest[np.lexsort(held[rest].T)]  # groups with the same outcomes next to each other
        steps = (np.arange(len(rest)) * 0.6180339887498949 + rng.random()) % 1  # even over every stretch
        place[rest] = np.minimum(np.searchsorted(np.cumsum(goal), steps, side="right"), k if share else k - 1)
    if share and not (place == k).any():  # every group is larger than the share: hold out the smallest
        alone = np.bincount(place, minlength=k)[place] < 2
        place[np.lexsort((np.arange(groups), held[:, 0], rare, alone))[0]] = k
    return np.where(place == k, TEST, place).astype(np.int16)


def folds_checksum(rows: np.ndarray, folds: np.ndarray) -> str:
    return hashlib.sha256(rows.astype("<i8").tobytes() + folds.astype("<i2").tobytes()).hexdigest()


def fold_masks(folds: np.ndarray, split: dict) -> list[tuple[np.ndarray, np.ndarray]]:
    """(training rows, validation rows) for each fold. Test rows are in neither."""
    k = int(split["folds"])
    if split["strategy"] == "time":
        return [((folds >= 0) & (folds < f), folds == f) for f in range(1, k + 1)]
    return [((folds >= 0) & (folds != f), folds == f) for f in range(k)]


# ---------------------------------------------------------------- preparation (learned from training rows)

DEFAULT_PREP = {
    # median | mean | common | zero | estimate (from the other columns) | auto | keep (trees only)
    "numeric_missing": "median",
    "label_missing": "own",  # own: a blank is an answer of its own | common: the most common label
    "missing_flag": True,  # add a 0/1 column where training values were missing
    # standard | robust (middle and quartiles) | minmax (lowest to highest) | off. Trees ignore this, SVMs and neural
    # networks need it. True and False, from before there was a choice, mean standard and off.
    "scale": "standard",
    "max_categories": 50,  # rarer labels are grouped as "(other)"
    "outliers": "keep",  # keep | iqr | far | percentile: pull extreme numbers in to a limit
    "transform": "none",  # none | auto (skewed columns only) | power; trees ignore this
    "bins": 0,  # 2 to 20: replace each number by the group it falls in
    "categories": "labels",  # labels | target | auto (target when there are more than 20 labels)
    "text": "auto",  # auto (words when a column holds sentences) | words | labels
    "max_words": 200,  # words kept per text column
    "interactions": 0,  # up to 50: add the most telling products of two numbers
    "select": "all",  # all | auto (drop what does not help) | a number: keep that many columns
    "pca": 0,  # below 1: share of the variation to keep; 1 or more: number of components
    "groups": 0,  # 2 to 50: put similar rows in this many groups and tell the model which one a row is in
    "unusual": False,  # add how far each row is from the average row
    "columns": {},  # other settings for one column, such as {"income": {"transform": "power"}}
}
# Settings that only stand in a preparation that uses them, so that older ones stay as they are.
MORE_PREP = {
    "dates": "number",  # number | parts (also the hour, weekday and month, as far as the training rows differ in them)
    "rare_from": 1,  # a label stands alone when at least this many training rows have it; rarer ones share "(other)"
    "separator": "",  # what stands between several answers in one cell; empty: found in the training rows
    "new_labels": "average",  # average | refuse: what a row with a label that training never had gets, once the model is used
    "fewest": 2,  # an answer gets a column when at least this many training rows have it
    "max_answers": 50,  # and it is among the most common ones
    "piece_columns": 30,  # text=pieces: into how many columns the pieces of a text are reduced
    "piece_from": 3,  # letters of the shortest piece
    "piece_to": 4,  # and of the longest
    "max_pieces": 5000,  # the most common pieces to know
    "copies": "keep",  # keep | drop: of columns that say the same, such as a country and its code, keep one
    "alike": 0.98,  # columns say the same from this correlation on, or when so many rows agree
    "squeeze": 0,  # up to 100: add this many columns, the narrow middle of a network that rebuilds each row
    "squeeze_layers": "64, 32",  # its layers before the middle
    "squeeze_noise": 0.2,  # share of the values hidden while it learns
    "squeeze_rounds": 50,
}
# What "do it for me" means. Every part decides per column, from the training rows.
AUTO_PREP = {
    "numeric_missing": "auto",
    "outliers": "far",
    "transform": "auto",
    "categories": "auto",
    "text": "auto_answers",
    "dates": "parts",
    "interactions": 5,
    "select": "auto",
}
PREP_CHOICES = {
    "numeric_missing": ("median", "mean", "common", "zero", "estimate", "auto", "keep"),
    "label_missing": ("own", "common"),
    "outliers": ("keep", "iqr", "far", "percentile"),
    "transform": ("none", "auto", "power"),
    "scale": ("standard", "robust", "minmax", "off"),
    "categories": ("labels", "target", "auto"),
    # auto_answers: as auto, and answers when many cells clearly hold several of them
    "text": ("auto", "words", "labels", "answers", "auto_answers", "pieces"),
    "dates": ("number", "parts"),
    "copies": ("keep", "drop"),
    "new_labels": ("average", "refuse"),
    "meaning": ("labels", "steps"),
    "steps": ("columns", "place"),
}
PREP_LIMITS = {
    "max_categories": (1, 10_000),
    "max_words": (1, 5000),
    "interactions": (0, 50),
    "rare_from": (1, 100_000),
    "fewest": (1, 1000),
    "max_answers": (1, 1000),
    "piece_columns": (1, 100),
    "piece_from": (1, 8),
    "piece_to": (1, 8),
    "max_pieces": (10, 20_000),
    "squeeze": (0, 100),
    "squeeze_rounds": (1, 10_000),
    "against_rows": (0, 10_000),
}
# What a model does with a category that somebody listed and no training row has. Without a word: a step goes between its
# neighbours, a label counts as the average.
EXPECTED = ("between", "average", "refuse", "same")
EXPECTED_WORDS = {
    None: "the usual rule",
    "between": "between the steps beside it",
    "average": "the average effect",
    "refuse": "refuse such rows",
    "same": "the same as",
}
COLUMN_PREP = (
    "numeric_missing",
    "label_missing",
    "outliers",
    "transform",
    "scale",
    "bins",
    "categories",
    "text",
    "meaning",  # labels | steps: what the values stand for, also when they are written as numbers
    "order",  # the steps from the lowest to the highest
    "expected",  # categories of the dictionary: {label: {} or one of `EXPECTED`}. Those without training rows get an answer
    "steps",  # columns (one for each step) | place (1, 2, 3 as one number). Trees split along the order in any case
    *(name for name in MORE_PREP if name not in ("copies", "alike") and not name.startswith("squeeze")),
    "against",  # another column: also how far the value is from the average of the rows with the same label there
    "against_rows",  # so many rows of the overall average are mixed into that of a group
    "only_groups",  # set by the app: this column is read for `against` alone and is no input of its own
)
SEPARATORS = (";", "|", "\n", ",")  # the first that fits is taken
SEVERAL = (
    0.1  # share of the filled cells that hold a separator before a column counts as one with several answers
)
FEW_ANSWERS = 100  # with more different answers, they are more likely words or names
PARTS = {
    "hour": 24,
    "weekday": 7,
    "month": 12,
}  # the parts of a date, and after how many steps each begins again
FAR_OUT = (
    10  # quartile distances beyond the quartiles; a value further out can decide the scale of all others
)
OTHER, MISSING = "(other)", "(missing)"
MOST_RARE = 50_000  # labels under "(other)" that a model can tell from new ones
NETWORKS = {"neural_network", "custom_network"}  # where trees keep a blank, these get its place in a column
TREES = {
    "random_forest",
    "lightgbm",
    "xgboost",
    "catboost",
    "step_trees",
}  # they read labels as codes and need no scaling
MANY_LABELS = 20
SMOOTHING = 10  # a label needs this many rows before its own average counts as much as the overall one
SEEN_ROWS = 200_000  # values that tell whether 32 bits are enough; LightGBM makes its steps from as many
MOST_GROUPS = 50_000  # groups whose own average is kept
MANY_TEXTS = 100  # different texts, before pieces of letters can tell more than the labels themselves
MANY_COLUMNS = 300  # columns with labels that are compared with each other, at most
LEARN_ROWS = 20_000  # rows used to choose columns, products and components
FILL_ROWS = 5_000  # rows from which one column learns to be estimated from the others
FILL_FROM = 10  # and the most columns it is estimated from
FILL_GAIN = 0.1  # an estimate must miss by this much less than the average, or it is not worth it


def check_prep(prep: dict, features: list[str] | None = None) -> dict:
    """All preparation settings, with defaults filled in. Refuses unknown names and values."""

    def check(settings: dict, allowed: Any, where: str = "") -> dict:
        if "scale" in settings:
            settings = {**settings, "scale": scale_of(settings)}
        unknown = set(settings) - set(allowed)
        if unknown:
            raise PipelineError(
                f"Unknown preparation setting{where}: {', '.join(sorted(unknown))}. Use: {', '.join(allowed)}."
            )
        for name, value in settings.items():
            number = isinstance(value, int | float) and not isinstance(value, bool)
            whole = number and float(value).is_integer()
            if name in PREP_CHOICES:
                right, words = value in PREP_CHOICES[name], ", ".join(PREP_CHOICES[name])
            elif name in PREP_LIMITS:
                low, high = PREP_LIMITS[name]
                right, words = whole and low <= value <= high, f"a whole number from {low} to {high}"
            elif name == "bins":
                right, words = whole and (value == 0 or 2 <= value <= 20), "0, or 2 to 20"
            elif name == "groups":
                right = whole and (value == 0 or 2 <= value <= MAX_GROUPS)
                words = f"0, or 2 to {MAX_GROUPS}"
            elif name == "select":
                right = value in ("all", "auto") or (whole and value >= 1)
                words = "all, auto or a number of columns to keep"
            elif name == "pca":
                right = number and (0 <= value < 1 or (whole and value <= 100))
                words = "a share below 1, such as 0.9, or a number of components up to 100"
            elif name == "alike":
                right, words = number and 0.8 <= value <= 1, "a share from 0.8 to 1"
            elif name == "squeeze_noise":
                right, words = number and 0 <= value <= 0.9, "a share from 0 to 0.9"
            elif name == "squeeze_layers":
                settings = {**settings, name: ", ".join(str(n) for n in layer_sizes(value))}
                continue
            elif name == "columns":
                right, words = isinstance(value, dict), "settings per column"
            elif name == "against":
                right = isinstance(value, str) and value and f" for '{value}'" != where
                words = "the name of another column"
            elif name == "order":
                right = isinstance(value, list) and 2 <= len(value) == len({str(v) for v in value})
                words = "a list of at least two different steps"
                settings = {**settings, name: [str(v) for v in value]} if right else settings
            elif name == "expected":
                settings = {**settings, name: check_expected(value, where)}
                continue
            elif name == "separator":
                right, words = isinstance(value, str) and len(value) <= 10, "up to 10 signs, or empty"
            else:
                right, words = isinstance(value, bool), "true or false"
            if not right:
                raise PipelineError(f"Preparation setting {name}{where} must be {words}. Got: {value!r}.")
        shortest, longest = (settings.get(k, MORE_PREP[k]) for k in ("piece_from", "piece_to"))
        if shortest > longest:
            raise PipelineError(
                f"The shortest piece{where} has {shortest} letters and the longest {longest}. Swap piece_from and "
                "piece_to."
            )
        if (settings.get("meaning") == "steps") != ("order" in settings):
            raise PipelineError(
                f"Steps{where} need meaning=steps and an order, the steps from the lowest to the highest."
            )
        if "expected" in settings and "meaning" not in settings:
            raise PipelineError(f"Expected categories{where} need a meaning: labels or steps.")
        if settings.get("text") == "answers" and settings.get("categories") == "target":
            raise PipelineError(
                f"A cell with several answers{where} cannot also be replaced by one average. Use either text=answers or "
                "categories=target."
            )
        return settings

    prep, single = check(prep, {**DEFAULT_PREP, **MORE_PREP}), {}
    prep = {k: v for k, v in prep.items() if k not in MORE_PREP or v != MORE_PREP[k]}
    for column, own in prep.get("columns", {}).items():
        if features is not None and column not in features:
            if own == {"only_groups": True}:  # from the settings of a run, which `read_groups` adds anew
                continue
            raise PipelineError(
                f"There are preparation settings for '{column}', which is not an input.", "column_missing"
            )
        if not isinstance(own, dict):
            raise PipelineError(f"Preparation settings for '{column}' must be names with values.")
        single[column] = check(own, COLUMN_PREP, f" for '{column}'")
    return {**DEFAULT_PREP, **prep, "columns": single}


def check_expected(value: Any, where: str) -> dict:
    """The listed categories of a column, each with what a model does while it has no training rows."""
    if not isinstance(value, dict) or not all(isinstance(rule, dict) for rule in value.values()):
        raise PipelineError(f"Preparation setting expected{where} must give each category its settings.")
    out = {}
    for label, rule in value.items():
        label, rule = str(label), {k: v for k, v in rule.items() if v not in (None, "")}
        if unknown := set(rule) - {"do", "like", "why", "by"}:
            raise PipelineError(f"Unknown setting of the category {label}: {', '.join(sorted(unknown))}.")
        if rule and rule.get("do") not in EXPECTED:
            raise PipelineError(
                f"What to do with the category {label} must be one of: {', '.join(EXPECTED)}."
            )
        if (rule.get("do") == "same") != ("like" in rule) or str(rule.get("like")) == label:
            raise PipelineError(f"The category {label} needs do=same with another category in like.")
        out[label] = {k: str(v) for k, v in rule.items()}
    return out


def scale_of(prep: dict) -> str:
    """How numbers are scaled. Runs from before there was a choice hold true or false."""
    how = prep["scale"]
    return how if not isinstance(how, bool) else "standard" if how else "off"


def _unit(values: np.ndarray, how: str) -> tuple[Any, Any]:
    """The center and the size of one step, per column: (value - center) / size is what a model sees."""
    low = values.min(axis=0) if how == "minmax" else 0
    if how == "off":
        center, size = np.zeros(values.shape[1:]), np.ones(values.shape[1:])
    elif how == "minmax":
        center, size = low, values.max(axis=0) - low
    elif how == "robust":
        lower, center, upper = np.quantile(values, [0.25, 0.5, 0.75], axis=0)
        size = np.where(upper > lower, upper - lower, values.std(axis=0))
    else:
        center, size = values.mean(axis=0), values.std(axis=0)
    size = np.where(size > 0, size, 1.0)
    return (center, size) if values.ndim > 1 else (float(center), float(size))


def _as_float(column: pl.Series) -> np.ndarray:
    if column.dtype == pl.Date:
        column = column.to_physical()
    elif isinstance(column.dtype, pl.Datetime):
        column = column.dt.epoch("s") / 86400
    return column.cast(pl.Float64).to_numpy()


def _from_float(values: pl.Series, dtype: pl.DataType) -> pl.Series:
    """The way back from `_as_float`, to the second."""
    if isinstance(dtype, pl.Datetime):
        return ((values * 86400).round().cast(pl.Int64) * 1_000_000).cast(pl.Datetime("us")).cast(dtype)
    return values.round().cast(pl.Int64).cast(dtype)


def _is_numeric(dtype: pl.DataType) -> bool:
    return dtype.is_numeric() or dtype == pl.Boolean or dtype.is_temporal()


def skewness(values: np.ndarray) -> float:
    spread = float(np.std(values))
    if spread == 0:
        return 0.0
    away = (values - np.mean(values)) / spread
    return float(np.mean(away * away * away))  # many times faster than a power


def _limits(values: np.ndarray, how: str) -> list[float] | None:
    """The lowest and highest value to allow. They also hold for new rows, so they are kept when no training value
    lies outside."""
    if how == "keep":
        return None
    if how == "percentile":
        low, high = np.quantile(values, [0.01, 0.99])
    else:
        first, third = np.quantile(values, [0.25, 0.75])
        reach = (1.5 if how == "iqr" else 3.0) * (third - first)
        low, high = first - reach, third + reach
        if first == third:  # half of the values are the same, so this rule would flatten all others
            low, high = values.min(), values.max()
    return [float(low), float(high)]


def _bend(values: np.ndarray, power: dict) -> np.ndarray:
    """Yeo-Johnson: a smooth curve that pulls in a long tail. It keeps the order of the values."""
    v, lam = (values - power["shift"]) / power["unit"], power["lambda"]
    out, up = np.empty_like(v), ~(v < 0)
    out[up] = np.log1p(v[up]) if abs(lam) < 1e-8 else ((v[up] + 1) ** lam - 1) / lam
    down, rest = v[~up], 2 - lam
    out[~up] = -np.log1p(-down) if abs(rest) < 1e-8 else -((1 - down) ** rest - 1) / rest
    return out


def _fit_power(values: np.ndarray, how: str, rng: np.random.Generator) -> dict | None:
    if how == "none":
        return None
    skew = abs(skewness(values))
    if how == "auto" and skew <= 1:
        return None
    from sklearn.preprocessing import PowerTransformer

    if len(values) > 100_000:
        values = rng.choice(values, 100_000, replace=False)
    shift = float(values.min())
    unit = float(np.median(values)) - shift or float(np.std(values))
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        fitted = PowerTransformer(standardize=False).fit(((values - shift) / unit)[:, None])
    power = {"shift": shift, "unit": unit, "lambda": float(np.clip(fitted.lambdas_[0], -3, 3))}
    better = abs(skewness(_bend(values, power))) < skew
    return power if better else None


def _unbend(values: np.ndarray, power: dict) -> np.ndarray:
    """The way back from `_bend`."""
    lam, rest = power["lambda"], 2 - power["lambda"]
    out, up = np.empty_like(values), ~(values < 0)
    out[up] = np.expm1(values[up]) if abs(lam) < 1e-8 else (values[up] * lam + 1) ** (1 / lam) - 1
    down = values[~up]
    out[~up] = -np.expm1(-down) if abs(rest) < 1e-8 else 1 - (1 - rest * down) ** (1 / rest)
    return out * power["unit"] + power["shift"]


def _numbers(column: pl.Series, s: dict, read: Any = None) -> np.ndarray:
    """A number column with limits, fill value and curve applied, before scaling. `read(name)` gives another
    column of the same rows, for blanks that are estimated from those."""
    values = np.array(_as_float(column), dtype=np.float64)
    if s.get("clip"):
        values = np.clip(values, *s["clip"])
    if s["fill"] is not None:
        blank = column.is_null().to_numpy()
        values[blank] = s["fill"]
        if s.get("estimate") and blank.any():
            values[blank] = _estimate(s["estimate"], read, np.flatnonzero(blank))
    return _bend(values, s["power"]) if s.get("power") else values


def _estimate(e: dict, read: Any, at: np.ndarray) -> np.ndarray:
    """The likely values of a column in the rows `at`, from other columns. A blank there says nothing."""
    out = np.full(len(at), e["base"], dtype=np.float64)
    for source in e["from"]:
        column = read(source["name"])[at]
        if "levels" in source:
            out += np.array([0.0, 0.0, *source["weights"]])[_label_codes(column, source["levels"])]
        else:
            away = (np.array(_as_float(column), dtype=np.float64) - source["center"]) / source["spread"]
            out += np.where(column.is_null().to_numpy(), 0.0, away) * source["weight"]
    return np.clip(out, e["low"], e["high"])


def plan_fills(df: pl.DataFrame, features: list[str], wanted: dict[str, str], tree: bool) -> dict[str, dict]:
    """How to fill the blanks of number columns, learned from `df`, which must hold training rows only.

    `wanted` maps a column to "auto" or "estimate". For each, the known values of one row in five are hidden and
    guessed, by the average, the middle value and an estimate from the other columns. The answer holds `how`, the
    typical miss of each way, and what the estimate is made of.
    """
    rng = np.random.default_rng(0)
    if df.height > FILL_ROWS:
        df = df[np.sort(rng.choice(df.height, FILL_ROWS, replace=False))]
    hidden = rng.random(df.height) < 0.2
    # One matrix for all columns: numbers in units of their spread and a column per common label; blanks are 0.
    parts, places, known = [], [], []
    for name in features if wanted else []:
        column = df[name]
        there = column.is_not_null().to_numpy()
        if there.sum() < 10:
            continue
        if _is_numeric(column.dtype):
            values = np.array(_as_float(column), dtype=np.float64)
            center, spread = float(values[there].mean()), float(values[there].std())
            if not spread > 0 or not np.isfinite(spread):
                continue
            parts.append(np.where(there, (values - center) / spread, 0.0)[:, None])
            places.append({"name": name, "center": center, "spread": spread})
        else:
            counts = column.drop_nulls().cast(pl.String).value_counts(name="__rows")
            levels = counts.filter(pl.col("__rows") >= 10).sort(["__rows", name], descending=[True, False])
            if not 1 < levels.height <= MANY_LABELS:
                continue
            code = _label_codes(column, levels[name].to_list())
            parts.append((code[:, None] == np.arange(2, levels.height + 2)).astype(np.float64))
            places.append({"name": name, "levels": levels[name].to_list()})
        known.append(there)
    owner = np.repeat(np.arange(len(parts)), [p.shape[1] for p in parts]) if parts else np.zeros(0, int)
    z = np.column_stack(parts) if parts else np.zeros((df.height, 0))
    squares, known_in = z * z, np.array(known, dtype=np.float64).reshape(len(parts), df.height)

    def learn(name: str, y: np.ndarray, rows: np.ndarray, blank: np.ndarray) -> dict | None:
        """A ridge regression on the few columns that go best with this one."""
        count = int(rows.sum())
        middle, spread = float(y[rows].mean()), float(y[rows].std())
        if count < 40 or not spread > 0:
            return None
        weight = rows.astype(np.float64)
        mean = weight @ z / count
        apart = np.sqrt(np.maximum(weight @ squares / count - mean**2, 1e-12))
        away = np.where(rows, (y - middle) / spread, 0.0)
        link = np.abs(away @ z / count) / apart
        best = np.zeros(len(places))
        np.maximum.at(best, owner, link)
        # A column that is blank in the same rows has nothing to say there.
        usable = known_in @ blank.astype(np.float64) >= 0.5 * max(int(blank.sum()), 1)
        for i, place in enumerate(places):
            if place["name"] == name or not usable[i]:
                best[i] = 0.0
        chosen = [
            int(i) for i in np.argsort(-best, kind="stable")[:FILL_FROM] if best[i] > 3 / math.sqrt(count)
        ]
        if not chosen:
            return None
        cols = np.flatnonzero(np.isin(owner, chosen))
        a = z[np.ix_(rows, cols)]
        mean = a.mean(axis=0)
        a = a - mean
        gram = a.T @ a
        gram[np.diag_indices_from(gram)] += 0.01 * count
        w = np.linalg.solve(gram, a.T @ (y[rows] - middle))
        found = [
            {
                "name": places[i]["name"],
                "levels": places[i]["levels"],
                "weights": w[owner[cols] == i].tolist(),
            }
            if "levels" in places[i]
            else {**places[i], "weight": float(w[owner[cols] == i][0])}
            for i in chosen
        ]
        low, high = float(y[rows].min()), float(y[rows].max())
        return {"base": middle - float(mean @ w), "from": found, "low": low, "high": high}

    out = {}
    for name, how in wanted.items():
        column = df[name]
        there = column.is_not_null().to_numpy()
        y, count = np.nan_to_num(np.array(_as_float(column), dtype=np.float64)), int(there.sum())
        plan: dict = {"how": "median", "estimate": None, "miss": {}, "why": "few", "known": count}
        out[name] = plan
        if how == "auto" and tree:
            plan.update(how="keep", why="tree")
            continue
        if count == 0:
            continue
        guess = learn(name, y, there, ~there)
        train, check = there & ~hidden, there & hidden
        if check.sum() >= 10 and train.sum() >= 40:
            truth = y[check]

            def miss(values: Any, truth: np.ndarray = truth) -> float:
                return float(np.sqrt(np.mean((truth - values) ** 2)))

            plan["miss"] = {"mean": miss(y[train].mean()), "median": miss(np.median(y[train]))}
            if tried := learn(name, y, train, ~there):
                plan["miss"]["estimate"] = miss(_estimate(tried, df.__getitem__, np.flatnonzero(check)))
        better = plan["miss"].get("estimate", math.inf) <= (1 - FILL_GAIN) * plan["miss"].get("mean", 0.0)
        if how == "estimate":
            plan.update(
                how="estimate" if guess else "median", estimate=guess, why="asked" if guess else "alone"
            )
        elif count < 0.5 * df.height:
            plan["why"] = "mostly blank"
        elif column.dtype == pl.Boolean or len(np.unique(y[there])) <= 2:
            plan.update(how="common", why="yes/no")
        elif better and guess:
            plan.update(how="estimate", estimate=guess, why="estimate")
        elif count >= 50:
            skewed = abs(skewness(y[there])) > 1
            plan.update(how="median" if skewed else "mean", why="skewed" if skewed else "even")
    return out


def _label_codes(column: pl.Series, levels: list[str]) -> np.ndarray:
    """0 for a label that is not in `levels`, 1 for missing, then 2, 3, ... in the order of `levels`."""
    codes = pl.Series(range(2, len(levels) + 2), dtype=pl.Int32)
    text = column.cast(pl.String)
    code = text.replace_strict(pl.Series(levels, dtype=pl.String), codes, default=0, return_dtype=pl.Int32)
    return np.where(text.is_null().to_numpy(), 1, code.fill_null(0).to_numpy())


def _mark(label: str) -> str:
    """Tells a label from others without holding it: a label that is rare can be the name of a person."""
    return hashlib.sha256(label.encode()).hexdigest()[:10]


def _expect(own: dict, present: set[str]) -> dict[str, dict]:
    """The listed categories that no training row has, and how each is answered. `like` says as which trained ones, with
    their shares: a step between two others is a mix of both, by its place in the order."""
    if "expected" not in own:  # a run from before there was a rule, or a column without a list
        return {}
    order, rules = own.get("order") or [], own["expected"]
    trained = [i for i, v in enumerate(order) if v in present]

    def settle(label: str) -> dict:
        rule = rules.get(label) or {}
        do = rule.get("do") or ("between" if label in order else "average")
        if do == "same":
            if rule["like"] in present:
                return {"do": "same", "like": {rule["like"]: 1.0}}
            do = "between" if label in order else "average"  # the named one has no training rows in this fold
        if do != "between" or label not in order or not trained:
            return {"do": "average" if do == "between" else do}
        at = order.index(label)
        below, above = [i for i in trained if i < at], [i for i in trained if i > at]
        if not below or not above:
            return {"do": "nearest", "like": {order[above[0] if above else below[-1]]: 1.0}}
        low, high = below[-1], above[0]
        share = (at - low) / (high - low)
        return {"do": "between", "like": {order[low]: 1 - share, order[high]: share}}

    listed = dict.fromkeys([*order, *rules])
    return {label: settle(label) for label in listed if label not in present}


def _rare(labels: pl.Series, own: dict) -> dict:
    """What a new row needs to tell a label that is counted under "(other)" from one that training never had."""
    most = math.inf if own.get("new_labels") == "refuse" else MOST_RARE
    return {"rare": sorted(map(_mark, labels))} if 0 < len(labels) <= most else {}


def _new_labels(column: pl.Series, code: np.ndarray, s: dict) -> int:
    """How many values have a label that training never had, also when it is answered as "(other)". Categories that were
    expected are told apart, see `expected_rows`."""
    strange = code == 0
    if s.get("expected") and strange.any():
        strange &= ~column.cast(pl.String).is_in([*s["expected"]]).fill_null(False).to_numpy()
    if not s["other"]:
        return int(strange.sum())
    if "rare" not in s or not strange.any():
        return 0
    rare, total = s["rare"], 0
    counts = column.filter(pl.Series(strange)).cast(pl.String).rename("label").value_counts(name="rows")
    for label, rows in counts.iter_rows():
        mark = _mark(label)
        place = bisect.bisect_left(rare, mark)
        total += rows if place == len(rare) or rare[place] != mark else 0
    return total


def _bin_codes(column: pl.Series, s: dict) -> np.ndarray:
    """1 for missing, then 2, 3, ... from the lowest bin to the highest. A value on an edge goes up."""
    values = _as_float(column)
    return np.where(
        column.is_null().to_numpy(), 1, np.searchsorted(np.array(s["edges"]), values, side="right") + 2
    )


def around_last_argument(text: str, function: str) -> tuple[str, str, str] | None:
    """A formula cut in three: what comes before the last argument of its only call of `function`, that argument, and
    the rest."""
    source = _source(text)
    calls = [n for n in ast.walk(_parse_formula(text)) if isinstance(n, ast.Call) and n.args]
    calls = [n for n in calls if isinstance(n.func, ast.Name) and n.func.id == function]
    if len(calls) != 1 or "\n" in source:
        return None
    last, whole = calls[0].args[-1], source.encode()
    cuts = (
        whole[: last.col_offset],
        whole[last.col_offset : last.end_col_offset],
        whole[last.end_col_offset :],
    )
    return tuple(c.decode() for c in cuts)


def bin_labels(edges: list[float]) -> list[str]:
    e = [f"{v:.6g}" for v in edges]
    return [f"below {e[0]}", *(f"{a} to {b}" for a, b in itertools.pairwise(e)), f"{e[-1]} or more"]


def _word_counter(**options: Any):
    """Words of two letters or more. Bare numbers, such as order numbers, are not words."""
    from sklearn.feature_extraction.text import CountVectorizer

    return CountVectorizer(lowercase=True, token_pattern=r"(?u)\b(?!\d+\b)\w\w+\b", **options)


def _fit_words(column: pl.Series, limit: int) -> dict | None:
    """The words used in at least two rows and at most half of them, the common ones first."""
    texts = column.drop_nulls().cast(pl.String).to_list()
    counter = _word_counter(binary=True)
    try:
        used = np.asarray(counter.fit_transform(texts).sum(axis=0)).ravel()
    except ValueError:  # no words at all
        return None
    order = [
        (-int(used[i]), word)
        for word, i in counter.vocabulary_.items()
        if 2 <= used[i] <= max(len(texts) / 2, 2)
    ]
    order = sorted(order)[:limit]
    if not order:
        return None
    weight = [math.log((1 + len(texts)) / (1 - n)) + 1 for n, _ in order]
    return {
        "kind": "words",
        "words": [w for _, w in order],
        "idf": weight,
        "share": [-n / len(texts) for n, _ in order],
    }


def _piece_counter(s: dict, **options: Any):
    from sklearn.feature_extraction.text import CountVectorizer

    return CountVectorizer(lowercase=True, analyzer="char_wb", ngram_range=tuple(s["letters"]), **options)


def compared_with(prep: dict, features: Iterable[str]) -> dict[str, str]:
    """The number columns that are compared with their own group, and the column that names the group."""
    own = prep.get("columns") or {}
    return {c: s["against"] for c, s in own.items() if c in features and s.get("against")}


def read_groups(preps: list[dict], features: list[str]) -> tuple[list[dict], list[str]]:
    """The settings and the inputs with the columns that only say which rows belong together. A model needs them for
    every new row, so they are inputs, but they get no column of their own."""
    extra = [g for p in preps for g in compared_with(p, features).values() if g not in features]
    extra = list(dict.fromkeys(extra))
    marks = {g: {"only_groups": True} for g in extra}
    if not extra and not any("only_groups" in s for p in preps for s in p["columns"].values()):
        return preps, features
    plain = [
        {c: {k: v for k, v in s.items() if k != "only_groups"} for c, s in p["columns"].items()}
        for p in preps
    ]
    return [{**p, "columns": {**c, **marks}} for p, c in zip(preps, plain, strict=True)], [*features, *extra]


def check_compared(schema: Any, features: list[str], prep: dict) -> None:
    for column, group in compared_with(prep, features).items():
        if group not in schema:
            raise PipelineError(
                f"'{column}' is to be compared with others of the same '{group}', but there is no such column.",
                "column_missing",
            )
        if not schema[column].is_numeric():
            raise PipelineError(
                f"'{column}' holds no numbers, so it has no average to be compared with. Leave its setting against out."
            )
        if (prep.get("columns") or {}).get(column, {}).get("meaning"):
            raise PipelineError(
                f"The values of '{column}' stand for labels or steps, so they have no average to be compared with. "
                "Leave its setting against out, or say that it holds amounts."
            )


def _group_averages(column: pl.Series, groups: pl.Series, smoothing: float, own: dict) -> dict:
    """The average of a number in each group, drawn to the average of all as if so many rows more had that one."""
    values, name = _as_float(column), groups.name
    known = np.isfinite(values) & groups.is_not_null().to_numpy()
    counts = (
        groups.filter(pl.Series(known))
        .cast(pl.String)
        .value_counts(name="__rows")
        .sort(["__rows", name], descending=[True, False])[name]
    )
    levels, every = counts.head(MOST_GROUPS).to_list(), values[np.isfinite(values)]
    overall = float(every.mean()) if len(every) else 0.0
    code = _label_codes(groups, levels)[known]
    rows = np.bincount(code, minlength=len(levels) + 2)
    total = np.bincount(code, weights=values[known], minlength=len(levels) + 2)
    average = (total + smoothing * overall) / np.maximum(rows + smoothing, 1e-300)
    average[:2] = overall  # a group that training never had, one of too many, and rows without a group
    more = {"other": counts.len() > len(levels), **_rare(counts[len(levels) :], own)}
    return {
        "levels": levels,
        "values": average.tolist(),
        "rows": rows[2:].tolist(),
        "overall": overall,
        **more,
    }


def _away(s: dict, column: pl.Series, code: np.ndarray) -> np.ndarray:
    """How far each value is from the average of its group. A blank is as far as it can be told: nothing."""
    values = np.array(_as_float(column), dtype=np.float64) - np.array(s["values"])[code]
    values[column.is_null().to_numpy()] = np.nan if s["keep"] else 0.0
    return values


def _fit_away(
    column: pl.Series, groups: pl.Series, own: dict, group_own: dict, tree: bool, keep: bool
) -> dict:
    smoothing = own.get("against_rows", SMOOTHING)
    s = {
        "name": f"{column.name} compared within {groups.name}",
        "kind": "against",
        "of": [column.name, groups.name],
        "smoothing": smoothing,
        "keep": keep,  # blanks stay blank, for trees that place them
        **_group_averages(column, groups, smoothing, group_own),
    }
    if group_own.get("only_groups") and group_own.get("new_labels") == "refuse":  # else its own entry refuses
        s["refuses"] = True
    away = _away(s, column, _label_codes(groups, s["levels"]))
    s["center"], s["spread"] = _unit(away[~np.isnan(away)], "off" if tree else scale_of(own))
    return s


def check_pieces(df: pl.DataFrame, features: list[str], prep: dict) -> None:
    """Refuse pieces of letters for a column where they cannot tell more than its labels."""
    for name, own in (prep.get("columns") or {}).items():
        if own.get("text") != "pieces" or name not in features:
            continue
        if df[name].dtype != pl.String:
            raise PipelineError(f"'{name}' holds no text, so it has no pieces of letters.")
        if (count := df[name].drop_nulls().n_unique()) < MANY_TEXTS:
            raise PipelineError(
                f"'{name}' has only {count} different texts, and pieces of letters help from {MANY_TEXTS} on. Use "
                "text=labels. If some are typing errors of others, join the spellings on the Clean page first."
            )


def _fit_pieces(column: pl.Series, own: dict) -> dict | None:
    """Pieces of words, such as "ber" and "berl" in "Berlin", so that texts written almost alike get almost the same
    numbers. TF-IDF of the most common pieces, reduced to few columns by a truncated SVD.

    A piece that only one row has says nothing about others and could give away a name, so it is not kept."""
    from sklearn.decomposition import TruncatedSVD

    known = {**MORE_PREP, **own}
    s = {"kind": "pieces", "letters": [int(known["piece_from"]), int(known["piece_to"])]}
    texts = column.drop_nulls().cast(pl.String)
    texts = texts.gather(some_rows(texts.len(), LEARN_ROWS, 0))
    counter = _piece_counter(s)
    try:
        counts = counter.fit_transform(texts.to_list())
    except ValueError:  # only signs that are no letters
        return None
    often, rows = (
        np.asarray(counts.sum(axis=0)).ravel(),
        np.bincount(counts.indices, minlength=counts.shape[1]),
    )
    order = sorted((-int(often[i]), piece, i) for piece, i in counter.vocabulary_.items() if rows[i] > 1)
    order = order[: int(known["max_pieces"])]
    if len(order) < 3:
        return None
    s["pieces"] = [piece for _, piece, _ in order]
    s["idf"] = [math.log((1 + len(texts)) / (1 + rows[i])) + 1 for _, _, i in order]
    s["share"] = [float(rows[i]) / len(texts) for _, _, i in order[:50]]  # to show the most common ones
    weighed = _weigh_pieces(texts, s)
    width = min(int(known["piece_columns"]), min(weighed.shape) - 1)
    if width < 1:
        return None
    reduced = TruncatedSVD(width, algorithm="arpack", random_state=0).fit(weighed)
    # Texts of few different words fill fewer columns than asked for. The rest is noise of the computer, which differs
    # each time, and trees would split on it.
    size, parts = reduced.singular_values_, np.round(reduced.components_, 6)
    parts[size < 1e-6 * size.max()] = 0.0
    s["matrix"] = _pack(parts.T.astype(np.float32))
    s["columns"], s["told"] = width, float(reduced.explained_variance_ratio_.sum())
    # One unit for all, that of the strongest: the later ones hold less, and must not be blown up.
    spread = _piece_matrix(texts, {**s, "unit": 1.0, "missing": False})[0].std(axis=0).max()
    return {**s, "unit": float(spread) or 1.0, "missing": column.null_count() > 0}


def _weigh_pieces(texts: pl.Series, s: dict):
    """How often each piece is in a text, more for rare pieces, scaled to the length of the text."""
    counts = _piece_counter(s, vocabulary={w: i for i, w in enumerate(s["pieces"])}).transform(
        texts.to_list()
    )
    counts = counts.tocsr().astype(np.float64)
    counts.data *= np.array(s["idf"])[counts.indices]
    rows = np.repeat(np.arange(counts.shape[0]), np.diff(counts.indptr))
    length = np.sqrt(np.bincount(rows, counts.data**2, minlength=counts.shape[0]))
    counts.data /= length[rows]
    return counts


def _piece_matrix(column: pl.Series, s: dict) -> tuple[np.ndarray, int]:
    """The columns, and how many rows hold a text without any known piece. Each different text is worked out once."""
    written = column.cast(pl.String).fill_null("")
    different = written.unique()
    weighed = _weigh_pieces(different, s)
    found = np.asarray(weighed @ _unpack(s["matrix"])) / s["unit"]
    at = written.replace_strict(different, np.arange(different.len()), return_dtype=pl.Int64).to_numpy()
    out = np.zeros((column.len(), s["columns"] + s["missing"]))
    out[:, : s["columns"]] = found[at]
    blank = column.is_null().to_numpy()
    if s["missing"]:
        out[:, -1] = blank
    strange = np.diff(weighed.indptr)[at] == 0
    return out, int((strange & ~blank).sum())


def _pack(value: np.ndarray) -> dict:
    """Numbers of 32 bits as text without any loss. A list of digits would be three times as long."""
    data = base64.b64encode(np.ascontiguousarray(value, dtype="<f4").tobytes()).decode()
    return {"shape": list(value.shape), "data": data}


def _unpack(packed: dict) -> np.ndarray:
    data = base64.b64decode(packed["data"], validate=True)
    return np.frombuffer(data, dtype="<f4").reshape(packed["shape"]).astype(np.float64)


def _cells(column: pl.Series, separator: str) -> pl.Series:
    """The different answers in each cell, in the order of the alphabet. None for a blank."""
    one = pl.element().str.strip_chars()
    split = column.cast(pl.String).str.split(separator)
    return split.list.eval(one.filter(one != "")).list.unique().list.sort()


def find_separator(column: pl.Series, sure: bool = True) -> str | None:
    """What stands between several answers in one cell. When it has to be `sure`, enough cells hold it, there are few
    different answers, and most of them also occur beside others: "Oslo, Norway" is one answer, a place."""
    texts = column.drop_nulls().cast(pl.String)
    shares = {s: float(texts.str.contains(s, literal=True).mean() or 0) for s in SEPARATORS}
    if not sure:
        found = find_separator(column)
        return found or max(shares, key=lambda s: shares[s])  # the first one when no cell holds any
    for separator, share in shares.items():
        if share < SEVERAL:
            continue
        cells = _cells(texts, separator).value_counts(name="rows")
        cells = cells.rename({cells.columns[0]: "cell"}).with_row_index("at")
        single = cells.explode("cell")["cell"].drop_nulls().n_unique()
        if not 2 <= single <= FEW_ANSWERS:
            continue
        # Each different cell is another company that an answer keeps.
        several = cells.filter(pl.col("cell").list.len() > 1).explode("cell")
        company = several.group_by("cell").agg(pl.col("at").n_unique())["at"]
        if (company > 1).sum() * 2 >= single:
            return separator
    return None


def _fit_answers(column: pl.Series, own: dict, separator: str) -> dict | None:
    """A column of 0 and 1 for each common answer, for cells that hold several."""
    known, texts = {**MORE_PREP, **own}, column.drop_nulls()
    counts = (
        _cells(texts, separator).explode().drop_nulls().alias("answer").value_counts(name="rows")
        .sort(["rows", "answer"], descending=[True, False])
    )  # fmt: skip
    kept = counts.filter(pl.col("rows") >= int(known["fewest"])).head(int(known["max_answers"]))
    if not kept.height:
        return None
    rest = counts.filter(~pl.col("answer").is_in(kept["answer"].to_list()))["answer"].to_list()
    return {
        "kind": "answers",
        "separator": separator,
        "answers": kept["answer"].to_list(),
        "share": (kept["rows"] / max(texts.len(), 1)).to_list(),
        "other": bool(rest),
        "rest": sorted(rest)
        if len(rest) <= 10 * FEW_ANSWERS
        else None,  # so that a new one can be told from these
        "missing": column.null_count() > 0,
    }


def _answer_matrix(column: pl.Series, s: dict) -> tuple[np.ndarray, int]:
    """The columns of 0 and 1, and how many rows hold an answer that training never met."""
    out = np.zeros((column.len(), len(s["answers"]) + s["other"] + s["missing"]))
    blank = column.is_null()
    long = pl.DataFrame({"at": np.arange(column.len()), "answer": _cells(column, s["separator"])})
    long = long.explode("answer").drop_nulls("answer")
    place = long["answer"].replace_strict(
        s["answers"], np.arange(len(s["answers"])), default=-1, return_dtype=pl.Int64
    )
    rows, place = long["at"].to_numpy(), place.to_numpy()
    out[rows[place >= 0], place[place >= 0]] = 1
    if s["other"]:
        out[rows[place < 0], len(s["answers"])] = 1
    if s["missing"]:
        out[:, -1] = blank.to_numpy()
    if s["rest"] is None:
        return out, 0
    new = long.filter(pl.Series(place < 0) & ~long["answer"].is_in(s["rest"]))
    return out, new["at"].n_unique()


def _date_part(column: pl.Series, part: str) -> np.ndarray:
    """0 for midnight, 1 for Monday, 1 for January. NaN for a blank."""
    found = {"hour": column.dt.hour, "weekday": column.dt.weekday, "month": column.dt.month}[part]()
    return found.cast(pl.Float64).to_numpy()


def _part_columns(values: np.ndarray, part: str, circle: bool) -> np.ndarray:
    """A part as one number, or as a place on a circle, where December is beside January."""
    if not circle:
        return values[:, None]
    turn = 2 * np.pi * values / PARTS[part]
    return np.column_stack([np.sin(turn), np.cos(turn)])


def _fit_date(column: pl.Series, whole: dict, own: dict, tree: bool, later: bool) -> dict:
    """The parts of a date beside the date itself. `later` leaves the date itself out: the rows that count come after
    those of the training, where a number that only grows says nothing."""
    known = column.drop_nulls()
    parts = [p for p in PARTS if p != "hour" or isinstance(column.dtype, pl.Datetime)]
    if known.dt.truncate("1mo").n_unique() < 12:
        parts.remove("month")  # it would only say which part of the table a row is from
    out, scale = [], "off" if tree else scale_of(own)
    for part in parts:
        values = _date_part(known, part)
        if len(np.unique(values)) < 2:
            continue
        found = _part_columns(values, part, not tree)
        center, spread = _unit(found, scale)
        out.append(
            {
                "part": part,
                "means": found.mean(axis=0).tolist(),
                "center": center.tolist(),
                "spread": spread.tolist(),
            }
        )
    if not out:
        return whole
    return {
        "name": column.name,
        "kind": "date",
        "whole": whole,
        "itself": not later,
        "circle": not tree,
        "periods": out,
        "missing": column.null_count() > 0,
        "range": [float(v) for v in (_as_float(known).min(), _as_float(known).max())],
    }


def dates_out_of_range(fitted: dict, df: pl.DataFrame) -> dict[str, int]:
    """Dates before the first or after the last one of the training rows, by column, where the model uses the date
    itself."""
    parts = members_of(fitted) or [fitted]
    out = {}
    for s in [s for p in parts for s in p.get("prep") or [] if s["kind"] == "date" and s["itself"]]:
        if s["name"] in df.columns:
            days = _as_float(df[s["name"]].drop_nulls())
            if count := int(((days < s["range"][0]) | (days > s["range"][1])).sum()):
                out[s["name"]] = count
    return out


def _word_matrix(column: pl.Series, s: dict) -> np.ndarray:
    """TF-IDF: how often a word is used in this row, more for rare words, scaled to the length of the text."""
    counter = _word_counter(vocabulary={w: i for i, w in enumerate(s["words"])})
    counts = counter.transform(column.cast(pl.String).fill_null("").to_list()).tocsr().astype(np.float64)
    counts.data = (1 + np.log(counts.data)) * np.array(s["idf"])[counts.indices]
    rows = np.repeat(np.arange(counts.shape[0]), np.diff(counts.indptr))
    length = np.sqrt(np.bincount(rows, counts.data**2, minlength=counts.shape[0]))
    counts.data /= length[rows]
    return counts.toarray()


def _is_prose(column: pl.Series, max_categories: int) -> bool:
    text = column.cast(pl.String)
    return text.n_unique() > max_categories and (text.str.count_matches(r"\S+").mean() or 0) >= 3


def _averages(
    codes: np.ndarray, y: np.ndarray, levels: int, classes: int, weight: np.ndarray | None = None
) -> np.ndarray:
    """Average target per label, one column per class. Labels with few rows are drawn to the overall average."""
    size = levels + 2
    rows = np.bincount(codes, weight, minlength=size)[:, None]
    if classes > 1:
        flat = codes.astype(np.int64) * classes + y.astype(np.int64)
        total = np.bincount(flat, weight, minlength=size * classes).reshape(size, classes).astype(float)
    else:
        total = np.bincount(codes, weights=y if weight is None else y * weight, minlength=size)[:, None]
    overall = total.sum(axis=0) / max(len(codes) if weight is None else weight.sum(), 1)
    return (total + SMOOTHING * overall) / (rows + SMOOTHING)


def _honest_averages(
    codes: np.ndarray,
    y: np.ndarray,
    part: np.ndarray,
    levels: int,
    classes: int,
    weight: np.ndarray | None = None,
) -> np.ndarray:
    """Average target per label for each row, taken over the rows of the other parts only."""
    out = np.empty((len(codes), classes))
    for p in np.unique(part):
        here = part == p
        rest = ~here if not here.all() else here
        much = None if weight is None else weight[rest]
        out[here] = _averages(codes[rest], y[rest], levels, classes, much)[codes[here]]
    return out


def fit_prep(
    df: pl.DataFrame,
    features: list[str],
    prep: dict,
    model: str,
    mask: np.ndarray | None = None,
    y: np.ndarray | None = None,
    *,
    classes: int = 1,
    outcomes: list[str] | None = None,
    seed: int = 0,
    threads: int = 1,
    needed: dict | None = None,
    weight: np.ndarray | None = None,
    later: bool = False,
    directed: tuple[str, ...] = (),
) -> list[dict]:
    """Learn the preparation: one entry per column, then entries for products and components.

    `mask` selects the training rows. `y` is the target of those rows as numbers; it is only needed for
    target averages, products and choosing columns. With `classes` above 1 it holds class numbers.
    `needed` says what a drawn network reads (see `portable_network.reads`), so that choosing columns leaves it that.
    `weight` says how much each training row counts in averages of the target and in choosing columns.
    `later` says that the model is judged on rows after those of the training: a split by time.
    `directed` names the columns that may push the answer only one way. They are never left out as copies.
    """
    prep = check_prep(prep)
    tree = model in TREES
    keep_rows = None if mask is None else pl.Series(mask)
    rng = np.random.default_rng(seed)
    state = []

    def need_target(what: str) -> np.ndarray:
        if y is None:
            raise PipelineError(f"{what} needs a target column.", "no_target")
        return y

    def rows_of(name: str) -> pl.Series:
        return df[name] if keep_rows is None else df[name].filter(keep_rows)

    def own_of(name: str) -> dict:
        return {**prep, **prep["columns"].get(name, {})}

    def number(name: str) -> dict:
        column = rows_of(name)
        if column.null_count() == column.len():
            return {"name": name, "kind": "empty"}
        return _fit_number(column, own_of(name), tree, model, rng, fills.get(name), rows_of)

    said = {name for name in features if own_of(name).get("meaning")}  # labels, also when written as numbers
    numbers = [name for name in features if _is_numeric(df.schema[name]) and name not in said]
    ways = {name: own_of(name)["numeric_missing"] for name in numbers}
    wanted = {c: how for c, how in ways.items() if how in ("auto", "estimate") and rows_of(c).null_count()}
    fills = {}
    if wanted:  # only then are other columns needed, and a sample of the training rows is enough
        some = np.arange(df.height) if mask is None else np.flatnonzero(mask)
        if len(some) > FILL_ROWS:
            some = np.sort(np.random.default_rng(seed).choice(some, FILL_ROWS, replace=False))
        own = [c for c in features if not own_of(c).get("only_groups")]
        fills = plan_fills(df[some].select(own), own, wanted, tree)
    # A curve is learned from a random sample, so then the columns must keep their turn.
    curves = {prep["transform"], *(own.get("transform", "none") for own in prep["columns"].values())}
    if threads > 1 and df.height > 100_000 and curves == {"none"}:
        with ThreadPoolExecutor(threads) as pool:
            found = pool.map(number, numbers)
    else:
        found = map(number, numbers)
    learned = dict(zip(numbers, found, strict=True))
    away = [
        _fit_away(
            rows_of(c), rows_of(g), own_of(c), own_of(g), tree, tree and learned[c].get("fill", 0) is None
        )
        for c, g in compared_with(prep, features).items()
        if learned[c]["kind"] != "empty"
    ]
    for name in features:
        if own_of(name).get("only_groups"):
            state.append({"name": name, "kind": "dropped", "why": "it only says which rows are compared"})
            continue
        if name in learned:
            own, entry = own_of(name), learned[name]
            if own.get("dates") == "parts" and isinstance(df.schema[name], pl.Date | pl.Datetime):
                entry = (
                    entry if entry["kind"] == "empty" else _fit_date(rows_of(name), entry, own, tree, later)
                )
            state.append(entry)
            continue
        own, column = {**prep, **prep["columns"].get(name, {})}, rows_of(name)
        if column.null_count() == column.len():
            state.append({"name": name, "kind": "empty"})
        else:
            found = separator = None
            if name in said:
                own, column = {**own, "text": "labels"}, column.cast(pl.String)
            if own["text"] == "answers":
                separator = own.get("separator") or find_separator(column, sure=False)
            elif own["text"] == "auto_answers":  # never at a comma by itself
                separator = find_separator(column)
                separator = None if separator == "," else separator
            if separator and (found := _fit_answers(column, own, separator)):
                state.append({"name": name, **found})
                continue
            single = prep["columns"].get(name, {}).get("text") == "pieces"
            wanted = own["text"] == "pieces" and (single or column.n_unique() >= MANY_TEXTS)
            if wanted and (found := _fit_pieces(column, own)):
                state.append({"name": name, **found})
                continue
            words = own["text"] == "words" or (
                own["text"] in ("auto", "auto_answers", "pieces") and _is_prose(column, own["max_categories"])
            )
            found = _fit_words(column, int(own["max_words"])) if words else None
            if found:
                state.append({"name": name, **found})
                continue
            counts = (
                column.drop_nulls()
                .cast(pl.String)
                .value_counts(name="__rows")
                .sort(["__rows", name], descending=[True, False])
            )
            common = {}
            if own["label_missing"] == "common":  # also without blanks here: a new row can have one
                common = {"common": counts[name][0]}
                column = column.cast(pl.String).fill_null(common["common"])
            if own.get("order"):
                state.append({"name": name, **common, **_fit_order(column, own, counts[name], tree, model)})
                continue
            if own["categories"] == "target" or (own["categories"] == "auto" and counts.height > MANY_LABELS):
                target = need_target("Replacing labels by the average target")
                levels = counts.filter(pl.col("__rows") > 1)[name].head(10_000).to_list()
                average = _averages(_label_codes(column, levels), target, len(levels), classes, weight)
                seen = average[_label_codes(column, levels)]
                center, spread = _unit(seen, "off" if tree else scale_of(own))
                state.append(
                    {
                        "name": name,
                        "kind": "target",
                        **common,
                        "levels": levels,
                        "values": average.tolist(),
                        "outcomes": outcomes if classes > 1 else None,
                        "other": counts.height > len(levels),
                        **_rare(counts.filter(~pl.col(name).is_in(levels))[name], own),
                        "center": center.tolist(),
                        "spread": spread.tolist(),
                    }
                )
                continue
            cap = min(int(own["max_categories"]), 250 if tree else 10_000)
            alone = int((counts["__rows"] >= own.get("rare_from", 1)).sum())
            cap = min(cap, max(alone, 1))
            levels = counts[name].head(cap).to_list()
            coded = tree or model == "custom_network"
            state.append(
                {
                    "name": name,
                    "kind": "codes" if coded else "onehot",
                    **common,
                    "levels": levels[1:] if model == "linear" else levels,
                    "reference": levels[0] if model == "linear" else None,
                    "other": counts.height > cap,
                    **_rare(counts[name][cap:], own),
                    "missing": column.null_count() > 0,
                }
            )
            if not coded and model not in PATTERNS:  # a value the model never met counts as the average row
                entry = state[-1]
                known = levels if model != "linear" else [*levels[1:], levels[0]]
                code = _label_codes(column, known)
                places = [*range(2, len(entry["levels"]) + 2), *([0] if entry["other"] else [])]
                places += [1] if entry["missing"] else []
                entry["shares"] = [float(np.mean(code == place)) for place in places]

    for s in state:  # a blank in a new row is a guess when the model has never met one
        told = s["how"] is not None if s["kind"] == "number" else s.get("missing", False)
        s["had_blanks"] = bool(told or (s["kind"] != "number" and rows_of(s["name"]).null_count()))
        if "levels" in s and own_of(s["name"]).get("new_labels") == "refuse":
            s["refuses"] = True
    listed = {c: own_of(c) for c in features if "expected" in own_of(c)}
    listed = {
        c: _expect(own, {*rows_of(c).drop_nulls().cast(pl.String).unique()}) for c, own in listed.items()
    }
    for s in state + away:
        if found := listed.get(s["of"][1] if s["kind"] == "against" else s["name"]):
            s["expected"] = found
    same = prep.get("copies") == "drop"
    if (
        prep["select"] == "all"
        and not same
        and not any(prep.get(k) for k in ("interactions", "pca", "groups", "unusual", "squeeze"))
    ):
        return state + away
    # The rest looks at several columns at once. A sample of the training rows is enough for that.
    from threadpoolctl import threadpool_limits

    rows = np.arange(df.height) if mask is None else np.flatnonzero(mask)
    if len(rows) > LEARN_ROWS:
        chosen = np.sort(rng.choice(len(rows), LEARN_ROWS, replace=False))
        rows, y = rows[chosen], None if y is None else y[chosen]
        weight = None if weight is None else weight[chosen]
    sample = df[rows]
    choose, extra = prep["select"], []
    before = [dict(s) for s in state]

    def compete(protected: set[str]) -> None:
        _select(
            sample, state, need_target("Choosing columns"), classes, choose, seed, threads, protected, weight
        )
        _give_back(state, before, needed or {})

    with threadpool_limits(1):
        if choose != "all":
            _drop_constants(sample, state)
        if choose != "all" or same:
            _drop_copies(sample, state, prep.get("alike", MORE_PREP["alike"]), same, directed)
        if choose == "all":  # a column that a block of a drawn network names is kept in any case
            _give_back(state, before, {"columns": (needed or {}).get("columns", ())})
        if choose not in ("all", "auto"):
            compete(set())
        numbers = [s for s in state if s["kind"] == "number"]
        if prep["interactions"] and numbers:
            target = need_target("Choosing products")
            scale = "off" if tree else scale_of(prep)
            extra += _fit_products(sample, numbers, target, classes, int(prep["interactions"]), scale)
        if choose == "auto":  # a column that matters only together with another one must survive this
            compete({name for s in extra for name in s["of"]})
        if prep["pca"]:
            extra += _fit_components(sample, [s for s in state if s["kind"] == "number"], prep["pca"])
        if prep["groups"] or prep["unusual"] or prep.get("squeeze"):
            extra += _fit_whole_rows(sample, state, prep, model, seed)
    return state + away + extra


def _fit_order(column: pl.Series, own: dict, seen: pl.Series, tree: bool, model: str) -> dict:
    """Labels with an order. Only steps that training rows have are known, so a new one is told like any new label.
    `seen` are the labels of the training rows, the most common first."""
    present = set(seen)
    levels, beside = (
        [v for v in own["order"] if v in present],
        [v for v in seen if v not in set(own["order"])],
    )
    about = {"other": bool(beside), **_rare(pl.Series(beside, dtype=pl.String), own)}
    code = _label_codes(column, levels)
    if tree and levels:
        return {"kind": "codes", "ordered": True, "levels": levels, "reference": None, **about} | {
            "missing": column.null_count() > 0
        }
    if own.get("steps") == "place" and levels:
        places = np.arange(1.0, len(levels) + 1)
        if "expected" in own:  # counted in the whole list, so a step without rows leaves its gap
            places = np.array([own["order"].index(v) + 1.0 for v in levels])
        middle = float(places[code[code > 1] - 2].mean())  # what is no step says nothing about the place
        values = np.array([middle, middle, *places])[:, None]
        center, spread = _unit(values[code], scale_of(own))
        return {
            "kind": "target",
            "place": True,
            "levels": levels,
            "values": values.tolist(),
            "outcomes": None,
        } | {
            **about,
            "center": center.tolist(),
            "spread": spread.tolist(),
            "missing": column.null_count() > 0,
        }
    coded = model == "custom_network"
    first = next((v for v in seen if v in set(levels)), None) if model == "linear" else None
    entry = {
        "kind": "codes" if coded else "onehot",
        "levels": [v for v in levels if v != first],
        "reference": first,
        "in_order": True,
        **about,
        "missing": column.null_count() > 0,
    }
    if not coded and model not in PATTERNS:  # a value the model never met counts as the average row
        code = _label_codes(column, [*entry["levels"], *([first] if first else [])])
        places = [*range(2, len(entry["levels"]) + 2), *([0] if entry["other"] else [])]
        places += [1] if entry["missing"] else []
        entry["shares"] = [float(np.mean(code == place)) for place in places]
    return entry


def _give_back(state: list[dict], before: list[dict], needed: dict) -> None:
    """Take back columns that a drawn network cannot do without: those that a block names, and at least one with
    labels or numbers where a block reads only these. Else the training would stop with nothing to read."""
    kinds = {
        "labels": {"codes"},
        "numbers": {"number", "bins", "target", "words", "answers", "pieces", "date"},
    }
    wanted = {s["name"] for s in state if s["name"] in needed.get("columns", ())}
    for family, own in kinds.items():
        if needed.get(family) and not any(s["kind"] in own for s in state):
            lost = [
                (s.get("gain", -1.0), s["name"])
                for s, b in zip(state, before, strict=True)
                if b["kind"] in own
            ]
            wanted |= {max(lost, key=lambda pair: pair[0])[1]} if lost else set()
    for s, b in zip(state, before, strict=True):
        if s["kind"] == "dropped" and s["name"] in wanted:
            scores = {k: s[k] for k in ("gain", "noise") if k in s}
            s.clear()
            s.update({**b, **scores, "held": True})


def _fit_whole_rows(sample: pl.DataFrame, state: list[dict], prep: dict, model: str, seed: int) -> list[dict]:
    """What only a whole row can tell: which group of similar rows it is in, how unusual it is, and a few numbers from
    which a network can rebuild it.

    Both are learned from the training rows alone and never see the target. They have a preparation of their
    own, in which every column counts alike, so they mean the same for every kind of model."""
    used = [s["name"] for s in state if s["kind"] not in ("empty", "dropped", "words", "answers", "pieces")]
    own = {"text": "labels", "max_categories": 20}
    inner, width = [], 0
    for entry in fit_prep(sample, used, own, "kmeans"):
        size = len(prep_names([entry]))
        if width + size <= WIDE:  # the size of the distance grows with the square of the columns
            inner.append(entry)
            width += size
    x = apply_prep(sample, inner)[0]
    alive = np.ptp(x, axis=0) > 0 if x.size else np.zeros(0, dtype=bool)
    if not alive.any():
        return []
    # What each column adds, so that the push of a group can be shared among the columns that make it.
    places = matrix_columns(inner)
    base = {"of": [s["name"] for s in inner], "inner": inner}
    out: list[dict] = []
    different = len(np.unique(x, axis=0)) if prep["groups"] else 0
    if different >= 2:
        count = min(int(prep["groups"]), different)
        found = _fit_pattern("kmeans", {"groups": count}, x, seed, 1)
        centers, group = np.array(found["centers"]), group_numbers(predict_patterns(found, x))
        size = np.bincount(group, minlength=count + 1)[1:] / len(x)
        apart = (size[:, None] * (centers - x.mean(axis=0)) ** 2).sum(axis=0)
        first = 1 if model == "linear" else 0  # without a penalty, one group must be the reference
        out.append(
            {"name": "(group)", "kind": "group", **base, "model": found, "skip": first}
            | {"sizes": size.tolist(), "parts": _parts(apart, places)}
        )
    if prep["unusual"]:
        found = _fit_pattern("distance", {}, x, seed, 1)
        score = predict_patterns(found, x)
        center, spread = _unit(score, "off" if model in TREES else scale_of(prep))
        out.append(
            {"name": "(unusual)", "kind": "unusual", **base, "model": found}
            | {"center": center, "spread": spread}
            | {"parts": _parts(alive.astype(float), places), "most": float(score.max())}
        )
    if prep.get("squeeze"):
        out.append(_fit_squeezed(x, inner, prep, "off" if model in TREES else scale_of(prep), seed) | base)
    return out


def _fit_squeezed(x: np.ndarray, inner: list[dict], prep: dict, scale: str, seed: int) -> dict:
    """A network learns to give each row back through a few numbers. These numbers become columns."""
    engine, whole = network_engine(), {**MORE_PREP, **prep}
    count = min(int(whole["squeeze"]), max(1, x.shape[1] // 2))  # with as many as came in, it could copy
    params = {
        **PATTERNS["autoencoder"]["params"],
        "noise": whole["squeeze_noise"],
        "max_epochs": int(whole["squeeze_rounds"]),
    }
    graph = engine.squeezed(count, layer_sizes(whole["squeeze_layers"]))
    learned = engine.rebuild({"seed": seed, "threads": 1, "params": params}, x, inner, graph)
    wrong, spread = np.square(engine.predict(learned, x) - x).mean(axis=0), x.var(axis=0)
    entry = {"name": "(squeezed)", "kind": "squeezed", "layers": engine.front(learned, "middle")}
    found = _squeezed(entry, x)
    center, size = _unit(found, scale)
    # What each input adds: how far the numbers move when it is always at its average.
    moves = []
    for j in range(x.shape[1]):
        still = x.copy()
        still[:, j] = x[:, j].mean()
        moves.append(float((np.square(_squeezed(entry, still) - found) / size**2).mean()))
    told = np.where(spread > 0, 1 - wrong / np.where(spread > 0, spread, 1.0), 1.0)
    return {
        **entry,
        "columns": count,
        "center": center.tolist(),
        "spread": size.tolist(),
        "told": told.tolist(),
        "parts": _parts(np.array(moves), matrix_columns(inner)),
    }


def _squeezed(entry: dict, x: np.ndarray) -> np.ndarray:
    """The narrow middle for each row. Every row is multiplied on its own, so it gets the same numbers alone or in a
    batch."""
    x, last = np.asarray(x, dtype=np.float64), len(entry["layers"]) - 1
    layers = [(np.array(one["weights"]), np.array(one["shift"])) for one in entry["layers"]]

    def through(v: np.ndarray) -> np.ndarray:
        for i, (weights, shift) in enumerate(layers):
            v = (v[:, None, :] @ weights)[:, 0] + shift
            v = v if i == last else np.maximum(v, 0.0)
        return v

    return np.concatenate([through(x[i : i + BLOCK]) for i in range(0, max(len(x), 1), BLOCK)])


def needs_torch(spec: dict) -> bool:
    """Whether learning this again takes PyTorch and the file that knows networks. Answering never does."""
    squeezes = (spec.get("prep") or {}).get("squeeze", 0)
    models = {spec.get("model"), *((spec.get("params") or {}).get("models") or ())}  # those of an average too
    return bool(squeezes) or bool(models & {"custom_network", "past_network", "autoencoder"})


def _parts(weights: np.ndarray, places: list[range]) -> list[float]:
    """The share of each input in what its matrix columns add. The shares add up to 1."""
    total = np.array([weights[list(at)].sum() for at in places], dtype=np.float64)
    return (total / total.sum() if total.sum() > 0 else np.full(len(total), 1 / len(total))).tolist()


def _fit_number(
    column: pl.Series,
    own: dict,
    tree: bool,
    model: str,
    rng: np.random.Generator,
    plan: dict | None,
    read: Any,
) -> dict:
    name, values, had_missing = column.name, _as_float(column.drop_nulls()), column.null_count() > 0
    how = plan["how"] if plan else own["numeric_missing"]
    if (
        how == "keep" and model in NETWORKS
    ):  # so a tree can be swapped for a network with the same preparation
        how, own = "median", {**own, "missing_flag": True}
    if how in ("auto", "estimate") and not plan:  # nothing is blank here, but a new row may have a blank
        how = "keep" if tree and how == "auto" else "median"
    estimate = plan["estimate"] if plan else None
    # Limits and curves make no sense for dates, yes/no and columns with only two values.
    plain = column.dtype.is_numeric() and (len(np.unique(values[:1000])) > 2 or len(np.unique(values)) > 2)
    if plain and own["bins"]:
        edges = np.unique(np.quantile(values, np.linspace(0, 1, int(own["bins"]) + 1)[1:-1]))
        edges = edges[edges > values.min()]
        if len(edges):
            first = 1 if model == "linear" else 0  # without a penalty, one group must be the reference
            return {
                "name": name,
                "kind": "bins",
                "edges": edges.tolist(),
                "ordinal": tree,
                "skip": first,
                "missing": had_missing,
            }
    if how == "keep" and not tree:
        raise PipelineError("Only tree models can keep missing values. Fill them with median, mean or zero.")
    clip = _limits(values, own["outliers"]) if plain else None
    if clip:
        values = np.clip(values, *clip)
    ways = {"mean": np.mean, "zero": lambda v: 0.0, "common": _most_common}
    fill = ways.get(how, np.median)(values)
    power = _fit_power(values, own["transform"], rng) if plain and not tree else None
    full = values if not had_missing else np.append(values, np.full(column.null_count(), fill))
    if estimate:
        blank = column.is_null().to_numpy()
        full[len(values) :] = _estimate(estimate, read, np.flatnonzero(blank))
    if power:
        full = _bend(full, power)
    scale = "off" if tree else scale_of(own)
    if model in PATTERNS and column.dtype == pl.Boolean:  # stays 0/1 like labels, or it would outweigh them
        scale = "off"
    center, spread = _unit(full, scale)
    if tree and _blurred(full):  # XGBoost and large tables use 32 bits, which are finest near 0
        center = float(np.median(full[np.isfinite(full)]))
    return {
        "name": name,
        "kind": "number",
        "clip": clip,
        "how": how if had_missing else None,
        "fill": None if how == "keep" and had_missing else float(fill),
        "estimate": estimate,
        "power": power,
        "flag": bool(own["missing_flag"]) and had_missing and how != "keep",
        "center": center,
        "spread": spread,
        "plain": plain,
        **({"scale": scale} if scale in ("robust", "minmax") else {}),
        **({"alone": far} if plain and (far := _far_out(full, scale)) else {}),
    }


def _far_out(values: np.ndarray, scale: str) -> int:
    """How many values decide the scale of all others because they are so far out: one is enough for the lowest or
    highest, and for the spread they must make up more than half of it. The quartiles do not move."""
    if scale not in ("standard", "minmax"):
        return 0
    lower, upper = np.quantile(values, [0.25, 0.75])
    reach = FAR_OUT * (upper - lower)
    far = (values > upper + reach) | (values < lower - reach)
    if not reach or not far.any():
        return 0
    away = (values - values.mean()) ** 2
    return int(far.sum()) if scale == "minmax" or away[far].sum() > away.sum() / 2 else 0


def _most_common(values: np.ndarray) -> float:
    found, counts = np.unique(values, return_counts=True)
    return float(found[np.argmax(counts)])


def _drop(s: dict, why: str) -> None:
    """Turn the entry of a column into a note on why it is not used."""
    score = {k: s[k] for k in ("gain", "noise") if k in s}
    name = s["name"]
    s.clear()
    s.update({"name": name, "kind": "dropped", "why": why, **score})


def _drop_constants(sample: pl.DataFrame, state: list[dict]) -> None:
    for s in state:
        if s["kind"] not in ("empty", "words", "answers", "pieces") and sample[s["name"]].n_unique() < 2:
            _drop(s, "every value is the same")


def _drop_copies(
    sample: pl.DataFrame, state: list[dict], limit: float, asked: bool, directed: Iterable[str] = ()
) -> None:
    """Drop numbers that say almost the same as an earlier number. When it was `asked` for, also columns with labels
    that say the same in other words, and of two columns the one with fewer blanks stays. The columns in `directed`
    may push the answer only one way. They always stay, because their copies promise nothing."""
    numbers = []
    turns = sorted(state, key=lambda s: sample[s["name"]].null_count()) if asked else state
    turns = sorted(turns, key=lambda s: s["name"] not in directed)
    for s in turns:
        column = sample[s["name"]]
        if s["kind"] in ("number", "bins") and column.n_unique() > 1 and column.null_count() < column.len():
            values = np.array(_as_float(column), dtype=np.float64)
            missing = column.is_null().to_numpy()
            values[missing] = values[~missing].mean()
            numbers.append((s, values))
    if asked:
        _drop_same_labels(sample, [s for s in turns if s["kind"] in ("codes", "onehot", "target")], limit)
    if len(numbers) < 2:
        return
    with np.errstate(all="ignore"):
        alike = np.abs(np.nan_to_num(np.corrcoef(np.array([v for _, v in numbers]))))
    kept: list[int] = []
    for i, (s, _) in enumerate(numbers):
        twin = next((j for j in kept if alike[i, j] > limit or alike[i, j] == limit == 1), None)
        if twin is None or s["name"] in directed:
            kept.append(i)
        else:
            name = numbers[twin][0]["name"]
            _drop(s, f"almost the same as {name} (correlation {alike[i, twin]:.3f})")
            s |= {"twin": name, "alike": float(alike[i, twin])} if asked else {}


def _drop_same_labels(sample: pl.DataFrame, labels: list[dict], limit: float) -> None:
    """Of columns with labels that can be translated into each other, such as a country and its code, keep the first."""
    kept: list[tuple[str, np.ndarray, float]] = []
    few = 1000  # rows for a first look: with fewer rows two columns look more alike, never less
    for s in labels[:MANY_COLUMNS]:
        column = sample[s["name"]].cast(pl.String)
        codes = column.rank("dense").fill_null(0).to_numpy().astype(np.int64)
        known = np.bincount(codes)[1:]
        if not len(known) or len(known) > known.sum() / 2:
            continue  # nearly every row has its own label, so any two such columns would seem alike
        most, blank = known.max() / len(codes), column.null_count() / len(codes)
        for name, other, usual in kept:
            if abs(most - usual) > 1 - limit + blank:  # the most common label has no partner of its size
                continue
            if len(codes) > 2 * few and _same_labels(codes[:few], other[:few], limit - 0.05) is None:
                continue
            if share := _same_labels(codes, other, limit):
                said = "100%" if share == 1 else f"{min(share, 0.9999):.1%}"
                _drop(s, f"says the same as {name} in {said} of the rows")
                s |= {"twin": name, "alike": share}
                break
        else:
            kept.append((s["name"], codes, most))


def _same_labels(a: np.ndarray, b: np.ndarray, limit: float) -> float | None:
    """The share of rows that are right when each label of one column is translated into its most common partner in the
    other, in the direction that is worse. None when the columns do not say the same. Code 0 is a blank."""
    both = (a > 0) & (b > 0)
    if both.sum() < max(len(a) / 2, 2) or both.sum() < limit * (a > 0).sum():
        return None  # `b` stays, so it has to know what `a` knows
    a, b = a[both], b[both]
    pairs, rows = np.unique(a * (b.max() + 1) + b, return_counts=True)
    first, second = np.divmod(pairs, b.max() + 1)
    share = 1.0
    for one, other in ((first, b), (second, a)):
        best = np.zeros(one.max() + 1, dtype=np.int64)
        np.maximum.at(best, one, rows)
        right, common = int(best.sum()), int(np.bincount(other).max())
        # Two columns that are nearly always the same word agree by chance. The other rows have to agree too.
        if right < limit * len(a) or right - common < 0.8 * (len(a) - common) or common == len(a):
            return None
        share = min(share, right / len(a))
    return share


def _select(
    sample: pl.DataFrame,
    state: list[dict],
    y: np.ndarray,
    classes: int,
    keep: Any,
    seed: int,
    threads: int,
    protected: set[str],
    weight: np.ndarray | None = None,
) -> None:
    """Mark columns that do not help as dropped.

    Each column competes with a shuffled copy of itself in five small tree models, each on another part of the
    training rows. A column that does not beat its copy is noise as far as these rows can tell. Trees see
    curves and combinations, so this is fairer than a correlation. Columns of words or of several answers are always
    kept.
    """
    lgb = lightgbm()

    n, part = sample.height, np.random.default_rng([seed, 7]).permutation(sample.height) % 5
    items: list[dict] = []
    columns: list[np.ndarray] = []
    owner: list[int] = []  # which item each column belongs to
    labels: list[int] = []  # columns that hold label numbers instead of amounts
    for s in state:
        if s["kind"] in ("empty", "words", "answers", "pieces", "dropped"):
            continue
        column = sample[s["name"]]
        if s["kind"] in ("number", "bins"):
            values = np.array(_as_float(column), dtype=np.float64)
            values[column.is_null().to_numpy()] = np.nan
            values = values[:, None]
        elif s["kind"] == "date":
            whole = np.array(_as_float(column), dtype=np.float64)
            whole[column.is_null().to_numpy()] = np.nan
            found = [_date_part(column, p["part"]) for p in s["periods"]]
            values = np.column_stack([whole, *found] if s["itself"] else found)
        else:
            levels = s["levels"] if s.get("reference") is None else [*s["levels"], s["reference"]]
            code = _label_codes(column, levels)
            if len(levels) > 10:  # with many labels a tree fits noise, and the shuffled copy looks as good
                values = _honest_averages(code, y, part, len(levels), classes, weight)
            else:
                values = code.astype(np.float64)[:, None]
                labels.append(len(owner))
        owner += [len(items)] * values.shape[1]
        columns.append(values)
        items.append(s)
    if not items:
        return
    x, p, place_of, count = np.hstack(columns), len(items), np.array(owner), len(owner)
    places = [np.flatnonzero(place_of == i) for i in range(p)]
    several, yes_no = classes > 1, set(np.unique(y)) <= {0.0, 1.0}
    settings = {
        "objective": "multiclass" if several else "binary" if yes_no else "regression",
        **({"num_class": classes} if several else {}),
        "num_leaves": 15,
        "learning_rate": 0.1,
        "feature_fraction_bynode": 0.7,
        "min_data_in_leaf": max(5, min(20, n // 50)),
        "num_threads": threads,
        "deterministic": True,
        "force_col_wise": True,
        "verbosity": -1,
    }
    rounds, tries = max(10, 50 // classes), 5
    gain, noise, wins = np.zeros(p), np.zeros(p), np.zeros(p, dtype=int)
    for attempt in range(tries):
        rng = np.random.default_rng([seed, attempt])
        part = np.sort(rng.choice(n, max(2, int(n * 0.6)), replace=False))
        shuffled = np.empty((len(part), count))
        for of in places:  # the columns of one input are shuffled together
            shuffled[:, of] = x[np.ix_(rng.permutation(part), of)]
        data = lgb.Dataset(
            np.hstack([x[part], shuffled]),
            y[part],
            weight=None if weight is None else weight[part],
            categorical_feature=[*labels, *(i + count for i in labels)] or "auto",
            params={"verbosity": -1},
        )
        found = lgb.train({**settings, "seed": seed + attempt}, data, rounds).feature_importance("gain")
        found = found / (found.sum() or 1.0)
        real, copy = (np.bincount(place_of, f, minlength=p) for f in (found[:count], found[count:]))
        gain, noise = gain + real / tries, noise + copy / tries
        wins += real > copy
    order = np.argsort(-gain, kind="stable")
    place = {int(i): rank for rank, i in enumerate(order)}
    for i, s in enumerate(items):
        s["gain"], s["noise"] = float(gain[i]), float(noise[i])
        if keep == "auto":
            clear = wins[i] >= tries - 1 and gain[i] > 1.2 * noise[i]
            if place[i] > 0 and not clear and s["name"] not in protected:
                _drop(s, "no better than a shuffled copy of itself")
        elif place[i] >= int(keep):
            _drop(s, f"not among the {int(keep)} most useful columns")


def _standard(sample: pl.DataFrame, items: list[dict]) -> tuple[np.ndarray, list[float], list[float]]:
    values = np.column_stack([_numbers(sample[s["name"]], s, sample.__getitem__) for s in items])
    center, spread = np.nanmean(values, axis=0), np.nanstd(values, axis=0)
    spread = np.where(spread > 0, spread, 1.0)
    return np.nan_to_num((values - center) / spread), center.tolist(), spread.tolist()


def _fit_products(
    sample: pl.DataFrame, numbers: list[dict], y: np.ndarray, classes: int, limit: int, scale: str
) -> list[dict]:
    """The products and squares that go best with what straight lines through the numbers leave unexplained."""
    z, center, spread = _standard(sample, numbers)
    goals = np.column_stack([y == c for c in range(classes)]).astype(float) if classes > 1 else y[:, None]
    basis, _ = np.linalg.qr(np.column_stack([np.ones(len(z)), z]))

    def rest(m: np.ndarray) -> np.ndarray:
        """What the columns themselves cannot explain, scaled to length 1."""
        left = m - basis @ (basis.T @ m)
        size = np.linalg.norm(left, axis=0)
        size[size < 1e-6 * (np.linalg.norm(m, axis=0) + 1e-12)] = np.inf
        return left / size

    left = rest(goals)
    # With many columns, only the ones that go best with the target by themselves or squared are paired.
    direct = np.abs(z.T @ (goals - goals.mean(axis=0)) / (np.linalg.norm(goals, axis=0) + 1e-12)).max(axis=1)
    squared = np.abs(rest(z**2).T @ left).max(axis=1) * math.sqrt(len(z))
    top = sorted(np.argsort(-np.maximum(direct, squared), kind="stable")[:15].tolist())
    pairs = [(a, b) for i, a in enumerate(top) for b in top[i:] if a != b or numbers[a].get("plain")]
    strength = (
        np.abs(rest(np.column_stack([z[:, a] * z[:, b] for a, b in pairs])).T @ left).max(axis=1)
        if pairs
        else []
    )
    out = []
    for i in np.argsort(-np.asarray(strength), kind="stable")[:limit]:
        if strength[i] < 3.5 / math.sqrt(len(z)):  # what chance alone reaches with this many pairs
            break
        a, b = pairs[i]
        names = [numbers[a]["name"], numbers[b]["name"]]
        product = z[:, a] * z[:, b]
        middle, size = _unit(product, scale)
        out.append(
            {
                "name": f"{names[0]} squared" if a == b else f"{names[0]} × {names[1]}",
                "kind": "product",
                "of": names,
                "centers": [center[a], center[b]],
                "spreads": [spread[a], spread[b]],
                "strength": float(strength[i]),
                "center": middle,
                "spread": size,
            }
        )
    return out


def _fit_components(sample: pl.DataFrame, numbers: list[dict], amount: float) -> list[dict]:
    """PCA: replace the numbers by fewer, unrelated mixtures of them."""
    items = [s for s in numbers if s.get("plain")]
    if len(items) < 2:
        return []
    z, center, spread = _standard(sample, items)
    values, vectors = np.linalg.eigh(z.T @ z / len(z))
    values, vectors = np.maximum(values[::-1], 0), vectors[:, ::-1]
    share = values / values.sum() if values.sum() > 0 else np.full(len(values), 1 / len(values))
    count = int(np.searchsorted(np.cumsum(share), amount - 1e-9) + 1) if amount < 1 else int(amount)
    count = min(count, len(items))
    weights = vectors[:, :count].T
    weights = weights * np.sign(weights[np.arange(count), np.abs(weights).argmax(axis=1)])[:, None]
    for s in items:
        s["hidden"] = True  # the components take the place of the column itself
    return [
        {
            "name": f"component {i + 1}",
            "kind": "component",
            "of": [s["name"] for s in items],
            "centers": center,
            "spreads": spread,
            "weights": weights[i].tolist(),
            "share": float(share[i]),
        }
        for i in range(count)
    ]


def prep_names(state: list[dict]) -> list[str]:
    """Name of each matrix column, in order."""
    names = []
    for s in state:
        kind, name = s["kind"], s["name"]
        if kind in ("number", "codes", "product", "component", "against"):
            if not s.get("hidden"):
                names.append(name)
            if s.get("flag"):
                names.append(f"{name} is missing")
        elif kind == "onehot":
            extra = ([OTHER] if s["other"] else []) + ([MISSING] if s["missing"] else [])
            names += [f"{name} = {level}" for level in [*s["levels"], *extra]]
        elif kind == "bins":
            groups = [*bin_labels(s["edges"])[s["skip"] :], *([MISSING] if s["missing"] else [])]
            names += [f"{name} (group)"] if s["ordinal"] else [f"{name} = {g}" for g in groups]
        elif kind == "target":
            names += (
                [f"{name} (place)"]
                if s.get("place")
                else (
                    [f"{name} (share of {o})" for o in s["outcomes"]]
                    if s["outcomes"]
                    else [f"{name} (average)"]
                )
            )
        elif kind == "words":
            names += [f"{name} has {w}" for w in s["words"]]
        elif kind == "pieces":
            names += [f"{name} (pieces {i + 1})" for i in range(s["columns"])]
            names += [f"{name} is missing"] if s["missing"] else []
        elif kind == "answers":
            names += [f"{name} has {w}" for w in [*s["answers"], *([OTHER] if s["other"] else [])]]
            names += [f"{name} is missing"] if s["missing"] else []
        elif kind == "date":
            names += prep_names([{**s["whole"], "hidden": not s["itself"]}])
            for p in s["periods"]:
                ways = [" (circle, 1 of 2)", " (circle, 2 of 2)"] if s["circle"] else [""]
                names += [f"{name}: {p['part']}{way}" for way in ways]
        elif kind == "group":
            names += [f"in group {i + 1}" for i in range(s["skip"], len(s["model"]["centers"]))]
        elif kind == "unusual":
            names.append("how unusual the row is")
        elif kind == "squeezed":
            names += [f"squeezed {i + 1}" for i in range(s["columns"])]
    return names


def apply_prep(df: pl.DataFrame, state: list[dict], mask: np.ndarray | None = None, dtype: type = np.float64):
    """Build the model matrix. Also returns how many values had a label never seen in training.

    Use `training_matrix` for the rows the preparation was learned from.
    """
    keep_rows = None if mask is None else pl.Series(mask)
    n = df.height if mask is None else int(mask.sum())
    width = len(prep_names(state))
    x = np.zeros((n, width), dtype=dtype, order="F")
    items, unseen, j = {s["name"]: s for s in state if s["kind"] == "number"}, {}, 0

    def read(name: str) -> pl.Series:
        return df[name] if keep_rows is None else df[name].filter(keep_rows)

    def standard(s: dict, i: int) -> np.ndarray:
        name = s["of"][i]
        return (_numbers(read(name), items[name], read) - s["centers"][i]) / s["spreads"][i]

    for s in state:
        kind = s["kind"]
        if kind in ("empty", "dropped"):
            continue
        if kind == "product":
            x[:, j] = (standard(s, 0) * standard(s, 1) - s["center"]) / s["spread"]
            j += 1
            continue
        if kind == "component":  # one column at a time, so a row gets the same value alone or in a batch
            total = np.zeros(n)
            for i, weight in enumerate(s["weights"]):
                total += np.nan_to_num(standard(s, i)) * weight
            x[:, j] = total
            j += 1
            continue
        if kind in ("group", "unusual", "squeezed"):
            rows = df.select(s["of"]) if keep_rows is None else df.select(s["of"]).filter(keep_rows)
            if kind == "squeezed":
                found = _squeezed(s, apply_prep(rows, s["inner"])[0])
                x[:, j : j + s["columns"]] = (found - np.array(s["center"])) / np.array(s["spread"])
                j += s["columns"]
                continue
            found = predict_patterns(s["model"], apply_prep(rows, s["inner"])[0])
            if kind == "unusual":
                if "most" in s:  # beyond what training has seen, more unusual means nothing to the model
                    found = np.minimum(found, s["most"])
                x[:, j] = (found - s["center"]) / s["spread"]
                j += 1
                continue
            own = group_numbers(found)
            for i in range(s["skip"], len(s["model"]["centers"])):
                x[:, j] = own == i + 1
                j += 1
            continue
        if kind == "against":
            column, groups = (read(name) for name in s["of"])
            code = _label_codes(groups, s["levels"])
            x[:, j] = (_away(s, column, code) - s["center"]) / s["spread"]
            j += 1
            if new := _new_labels(groups, code, s):
                unseen[groups.name] = new
            continue
        column = read(s["name"])
        if kind == "number":
            if not s.get("hidden"):
                x[:, j] = (_numbers(column, s, read) - s["center"]) / s["spread"]
                j += 1
            if s["flag"]:
                x[:, j] = column.is_null().to_numpy()
                j += 1
            continue
        if kind == "words":
            size = len(s["words"])
            x[:, j : j + size] = _word_matrix(column, s)
            j += size
            continue
        if kind in ("answers", "pieces"):
            found, new = (_answer_matrix if kind == "answers" else _piece_matrix)(column, s)
            x[:, j : j + found.shape[1]] = found
            j += found.shape[1]
            if new:
                unseen[s["name"]] = new
            continue
        if kind == "date":
            whole, blank = s["whole"], column.is_null().to_numpy()
            if s["itself"]:
                x[:, j] = (_numbers(column, whole, read) - whole["center"]) / whole["spread"]
                j += 1
            if whole["flag"]:
                x[:, j] = blank
                j += 1
            for p in s["periods"]:
                found = _part_columns(_date_part(column, p["part"]), p["part"], s["circle"])
                found = np.where(blank[:, None], np.array(p["means"]), found)
                x[:, j : j + found.shape[1]] = (found - np.array(p["center"])) / np.array(p["spread"])
                j += found.shape[1]
            continue
        if kind == "bins":
            code = _bin_codes(column, s)
            if s["ordinal"]:
                x[:, j] = code - 1
                j += 1
                continue
            for i in range(s["skip"], len(s["edges"]) + 1):
                x[:, j] = code == i + 2
                j += 1
            if s["missing"]:
                x[:, j] = code == 1
                j += 1
            continue
        known = s["levels"] if s.get("reference") is None else [*s["levels"], s["reference"]]
        if s.get("common") is not None:
            column = column.cast(pl.String).fill_null(s["common"])
        code = _label_codes(column, known)
        if surprises := _new_labels(column, code, s):
            unseen[s["name"]] = surprises
        if kind == "target":
            values = np.array(s["values"])[code]
            for i, (center, spread) in enumerate(zip(s["center"], s["spread"], strict=True)):
                x[:, j] = (values[:, i] - center) / spread
                j += 1
            continue
        if kind == "codes":
            x[:, j] = np.where(code > 1, code, np.nan) if s.get("ordered") else code
            j += 1
            continue
        for i in range(len(s["levels"])):
            x[:, j + i] = code == i + 2
        j += len(s["levels"])
        for present, value in ((s["other"], 0), (s["missing"], 1)):
            if present:
                x[:, j] = code == value
                j += 1
        if "shares" in s:
            strange = (code == 0) & (not s["other"]) | (code == 1) & (not s["missing"])
            if strange.any():
                x[strange, j - len(s["shares"]) : j] = s["shares"]
    return x, unseen


def rows_with_new_labels(fitted: dict, df: pl.DataFrame, refused: bool = False) -> dict[str, np.ndarray]:
    """By column, which rows have a label that was never in training. The counts come from the preparation itself; this
    says where they are. `refused`: only of columns for which somebody chose to refuse such rows."""
    out: dict[str, np.ndarray] = {}
    for state in (s for part in members_of(fitted) or [fitted] for s in part.get("prep") or []):
        if "levels" not in state or state["kind"] in ("empty", "dropped"):
            continue
        if refused and not state.get("refuses"):
            continue
        if state.get("other") and "rare" not in state:  # an older model, which did not keep its rare labels
            continue
        name = state["of"][1] if state["kind"] == "against" else state["name"]
        known = [*state["levels"], *([] if state.get("reference") is None else [state["reference"]])]
        column = df[name]
        if state.get("common") is not None:
            column = column.cast(pl.String).fill_null(state["common"])
        new = _label_codes(column, known) == 0
        if state.get("expected") and new.any():
            new &= ~column.cast(pl.String).is_in([*state["expected"]]).fill_null(False).to_numpy()
        if state.get("other") and new.any():
            texts = column.cast(pl.String).to_list()
            rare = set(state["rare"])
            new = np.array([bool(n) and _mark(t) not in rare for n, t in zip(new, texts, strict=True)])
        if new.any():
            out[name] = out.get(name, False) | new
    return out


def expected_of(fitted: dict) -> dict[str, dict[str, dict]]:
    """By column, the categories that the dictionary knows and no training row had, with how each is answered."""
    parts = members_of(fitted) or [fitted]
    states = [s for part in parts for s in part.get("prep") or [] if s.get("expected")]
    return {s["name"]: s["expected"] for s in states if s["kind"] != "against"}


def expected_rows(fitted: dict, df: pl.DataFrame) -> dict[str, dict[str, np.ndarray]]:
    """By column and category, which rows have one that was expected but had no training rows."""
    out: dict[str, dict[str, np.ndarray]] = {}
    for name, rules in expected_of(fitted).items():
        texts = df[name].cast(pl.String)
        for label in rules:
            rows = (texts == label).fill_null(False).to_numpy()
            if rows.any():
                out.setdefault(name, {})[label] = rows
    return out


class Mixed(NamedTuple):
    """Rows with a category that no training row had, written again with the trained ones that stand for it. The answer to
    `rows[i]` is the mean of those of the `frame` where `back` is i, by `weight`."""

    frame: pl.DataFrame
    rows: np.ndarray
    back: np.ndarray
    weight: np.ndarray

    def mean(self, values: np.ndarray) -> np.ndarray:
        weight = self.weight.reshape(-1, *[1] * (values.ndim - 1))
        out = np.zeros((len(self.rows), *values.shape[1:]))
        np.add.at(out, self.back, weight * values)
        return out

    def ends(self, low: np.ndarray, high: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """From the lowest of the lower ends to the highest of the upper ones, for each of the rows."""
        lowest, highest = np.full(len(self.rows), np.inf), np.full(len(self.rows), -np.inf)
        np.minimum.at(lowest, self.back, low)
        np.maximum.at(highest, self.back, high)
        return lowest, highest

    def put(self, into: np.ndarray, values: np.ndarray, means: np.ndarray) -> np.ndarray:
        """All answers with those of the mixed rows. A row that one trained row stands for gets that very answer."""
        alone = self.weight == 1
        means[self.back[alone]] = values[alone]
        out = np.array(into)
        out[self.rows] = means
        return out


MOST_MIXED = 4  # columns of a row whose neighbours are mixed in all pairs. From the fifth on the nearest step stands in


def in_place_of(df: pl.DataFrame, state: list[dict], most: int = MOST_MIXED) -> Mixed | None:
    """The rows that need trained categories in the place of expected ones, or None when there are none. With `most` 0 no
    row is mixed: the nearest trained step stands in, the lower one when both are as near."""
    ways, codes = {}, []
    for s in state:
        found = {label: rule["like"] for label, rule in s.get("expected", {}).items() if "like" in rule}
        if not found or s["kind"] == "against" or s["name"] in ways:
            continue
        code = _label_codes(df[s["name"]], [*found]) - 2
        if (code >= 0).any():
            ways[s["name"]] = [[*like.items()] for like in found.values()]
            codes.append(np.maximum(code, -1))
    if not ways:
        return None
    codes = np.column_stack(codes)
    rows = np.flatnonzero((codes >= 0).any(axis=1))
    patterns, which = np.unique(codes[rows], axis=0, return_inverse=True)
    which, backs, weights = which.ravel(), [], []
    labels: dict[str, list[np.ndarray]] = {c: [] for c in ways}
    for number, pattern in enumerate(patterns):
        here, left, choices = np.flatnonzero(which == number), most, []
        for c, k in zip(ways, pattern, strict=True):
            likes = ways[c][k] if k >= 0 else [(None, 1.0)]
            if len(likes) > 1:
                likes = likes if left > 0 else [(max(likes, key=lambda one: round(one[1], 9))[0], 1.0)]
                left -= 1
            choices.append(likes)
        for together in itertools.product(*choices):
            backs.append(here)
            weights.append(np.full(len(here), math.prod(share for _, share in together)))
            for c, (label, _) in zip(ways, together, strict=True):
                labels[c].append(np.full(len(here), label, dtype=object))
    back = np.concatenate(backs)
    frame = df[rows[back]]
    new = {
        c: pl.Series(c, np.concatenate(v).tolist(), dtype=pl.String).cast(df.schema[c])
        for c, v in labels.items()
    }
    frame = frame.with_columns(value.fill_null(frame[c]) for c, value in new.items())
    return Mixed(frame, rows, back, np.concatenate(weights))


def refusing(fitted: dict) -> list[str]:
    """The columns for which somebody chose to refuse rows with a new label."""
    states = [s for part in members_of(fitted) or [fitted] for s in part.get("prep") or []]
    return list(dict.fromkeys(s["name"] for s in states if s.get("refuses")))


NEW_LABEL = "has a label that was never seen in training"
EXPECTED_LABEL = "has a category that was expected but had no training rows"


def how_answered(do: str, like: list[tuple[str, float]]) -> str:
    """How a category without training rows is answered, such as: answered as between Mild and Severe."""
    if do == "between":
        (first, much), (second, less) = like
        nearer = "" if abs(much - less) < 1e-9 else f", nearer to {first if much > less else second}"
        return f"answered as between {first} and {second}{nearer}"
    if do == "nearest":
        return (
            f"answered like {like[0][0]}, the nearest step with training rows. Nothing was learned beyond it"
        )
    if do == "same":
        return f"answered like {like[0][0]}, as somebody chose"
    return "refused" if do == "refuse" else "answered with the average effect"


def expected_notes(
    fitted: dict, df: pl.DataFrame, names: dict[str, dict[str, str]] | None = None
) -> list[str]:
    """What to say about rows with a category that was expected but had no training rows. `names` holds, by column, what
    the codes are called."""
    rules, out, mixes = expected_of(fitted), [], 0
    for column, found in expected_rows(fitted, df).items():
        called, two = (names or {}).get(column, {}), False
        for code, rows in found.items():
            rule, many = rules[column][code], int(rows.sum())
            like = [(called.get(c, c), share) for c, share in rule.get("like", {}).items()]
            two |= len(like) == 2
            out.append(
                f"{column}: {many:,} row{'' if many == 1 else 's'} with {called.get(code, code)}, which had no training "
                f"rows, {'was' if many == 1 else 'were'} {how_answered(rule['do'], like)}."
            )
        mixes += two
    if mixes > MOST_MIXED and fitted["spec"]["task"] != "clustering":
        out.append(
            f"In rows with more than {MOST_MIXED} such columns, the nearest step stands in from the {MOST_MIXED + 1}th on."
        )
    if mixes and fitted["spec"]["task"] == "clustering":
        out.append("Groups cannot be mixed, so such a row belongs to the group of the nearest step.")
    return out


def refused_expected(fitted: dict, df: pl.DataFrame) -> dict[str, np.ndarray]:
    """By column, which rows have an expected category without training rows that somebody chose to refuse."""
    rules, out = expected_of(fitted), {}
    for column, found in expected_rows(fitted, df).items():
        for label, rows in found.items():
            if rules[column][label]["do"] == "refuse":
                out[column] = out.get(column, False) | rows
    return out


def refuse_new_labels(fitted: dict, df: pl.DataFrame) -> None:
    """Stop when rows have a new label, or an expected category without training rows, and somebody chose to refuse it.
    Else such a label counts as the average, and a note says so."""
    new, expected = rows_with_new_labels(fitted, df, refused=True), refused_expected(fitted, df)
    if not new and not expected:
        return
    row = (df[ROW] if ROW in df.columns else pl.Series(range(df.height), dtype=pl.Int64)) + 1
    details, told = [], []
    kinds = (
        (new, NEW_LABEL, "new_label", "a label that was never seen in training"),
        (expected, EXPECTED_LABEL, "expected_label", "a category that was expected but had no training rows"),
    )
    for found, message, code, words in kinds:
        details += [
            {"row": r, "column": c, "message": message, "code": code}
            for c, rows in found.items()
            for r in row.filter(pl.Series(rows)).to_list()
        ]
        if found:
            told.append(f"{words} ({'; '.join(f'{c}: {int(rows.sum()):,}' for c, rows in found.items())})")
    raise PipelineError(
        f"Some rows have {' or '.join(told)}. This model refuses such rows.",
        "new_label" if new else "expected_label",
        sorted(details, key=lambda one: one["row"]),
    )


def new_blanks(fitted: dict, df: pl.DataFrame) -> dict[str, int]:
    """Blanks in columns that had none in training, by column. The model answers all the same, but it has never
    learned what a blank there means. A model from before this was kept says nothing."""
    parts = members_of(fitted) or [fitted]
    states = [s for p in parts for s in p.get("prep") or [] if s["kind"] not in ("empty", "dropped")]
    full = dict.fromkeys(s["name"] for s in states if s.get("had_blanks") is False)
    return {c: n for c in full if c in df.columns and (n := df[c].null_count())}


def _blurred(values: np.ndarray) -> bool:
    """Whether 32 bits would give the same number to values that differ. Looks at some of the values."""
    if len(values) > SEEN_ROWS:
        values = values[np.random.default_rng(0).integers(0, len(values), SEEN_ROWS)]
    values = values[np.isfinite(values)]
    with np.errstate(over="ignore"):
        short = values.astype(np.float32)
    return not np.array_equal(short, values) and len(np.unique(short)) < 0.95 * len(np.unique(values))


def _learning_type(df: pl.DataFrame, state: list[dict], mask: np.ndarray | None) -> type:
    """Large tables are learned from in half the memory, if no column loses what tells its values apart."""
    width = max(1, len(prep_names(state)))
    rows = df.height if mask is None else int(mask.sum())
    if rows * width <= LARGE_CELLS:
        return np.float64
    some = np.random.default_rng(0).integers(0, rows, min(SEEN_ROWS, LARGE_CELLS // 5 // width))
    x, _ = apply_prep(df[some if mask is None else np.flatnonzero(mask)[some]], state)
    return np.float64 if any(_blurred(x[:, j]) for j in range(x.shape[1])) else np.float32


def _matrices(df: pl.DataFrame, state: list[dict], mask: np.ndarray | None):
    """What `apply_prep` gives, for some rows at a time: a large table needs little memory then."""
    rows = max(1, LARGE_CELLS // 5 // max(1, len(prep_names(state))))
    if df.height <= rows or (mask is not None and not mask.any()):
        yield apply_prep(df, state, mask)
        return
    for i in range(0, df.height, rows):
        some = None if mask is None else mask[i : i + rows]
        if some is None or some.any():
            yield apply_prep(df.slice(i, rows), state, some)


def _in_turn(df: pl.DataFrame, state: list[dict], mask: np.ndarray | None, answer: Any):
    """The answers to all rows, and how many labels of each column were new."""
    found, unseen = [], {}
    for x, new in _matrices(df, state, mask):
        found.append(answer(x))
        for name, count in new.items():
            unseen[name] = unseen.get(name, 0) + count
    return np.concatenate(found), unseen


def training_matrix(
    df: pl.DataFrame,
    state: list[dict],
    mask: np.ndarray | None,
    y: np.ndarray | None,
    *,
    classes: int = 1,
    groups: pl.Series | None = None,
    seed: int = 0,
    weight: np.ndarray | None = None,
) -> np.ndarray:
    """The model matrix for the rows the preparation was learned from.

    An average target per label contains the answer of the row itself, and a model would learn to trust it far
    too much. So here each row gets the average over other rows: the training rows are cut in five, and each
    part uses the averages of the other four. `groups` (for these rows) keeps a group in one part.
    """
    x, _ = apply_prep(df, state, mask, _learning_type(df, state, mask))
    averaged = [s["kind"] == "target" and not s.get("place") for s in state]
    if not any(averaged):
        return x
    rng, n, j = np.random.default_rng([seed, 5]), x.shape[0], 0
    if groups is None:
        part = rng.permutation(n) % 5
    else:
        names, code = np.unique(groups.cast(pl.String).fill_null("").to_numpy(), return_inverse=True)
        part = (rng.permutation(len(names)) % 5)[code]
    keep_rows = None if mask is None else pl.Series(mask)
    for s, own in zip(state, averaged, strict=True):
        width = len(prep_names([s]))
        if own:
            column = df[s["name"]] if keep_rows is None else df[s["name"]].filter(keep_rows)
            if s.get("common") is not None:
                column = column.cast(pl.String).fill_null(s["common"])
            code = _label_codes(column, s["levels"])
            values = _honest_averages(code, y, part, len(s["levels"]), classes, weight)
            x[:, j : j + width] = (values - np.array(s["center"])) / np.array(s["spread"])
        j += width
    return x


# ---------------------------------------------------------------- models

OWN = "Ithax-ML"  # stands where a library would, for models that the app calculates with code of its own


def called(library: str, kind: str) -> str:
    """The name of a model wherever a person reads it: the library that learns it, then what it is.

    A mix of several models and the simple guesses have no library in front."""
    return f"{library} - {kind}"


# What a model tries to get right while it learns. The settings under "also" exist for one task only.
_GOAL = {"objective": "squared", "quantile": 0.5}
STEP_SIZES = {"adamw": 0.001, "sgd": 0.05, "muon": 0.001}  # the usual learning_rate of each optimizer
OBJECTIVES = ["squared", "absolute", "percentage", "quantile", "poisson", "tweedie"]
LOG_OBJECTIVES = ("poisson", "tweedie")  # the model adds up on a logarithm, so its answers are above 0
TWEEDIE_POWER = 1.5  # between counts (1) and amounts without zeros (2)
_FAIR = {"class_weight": "none"}
USUAL_TREES = 200
# "auto": trees are added until the error on left-out training rows has not fallen for `patience` rounds.
_GROW = {"n_estimators": "auto", "max_trees": 2000, "patience": 50}
CLASS_WEIGHTS = ["none", "balanced", "costs"]
# With "yes" no tree looks at two columns, so the answer is a sum of one curve per column, which can be read. `pairs`
# says how many pairs of columns may act together all the same.
_CURVES: dict[str, Any] = {"curves": "no", "pairs": 0}
MODELS: dict[str, dict] = {
    "baseline": {
        "label": "Baseline (always predicts the average)",
        "tasks": ["regression", "classification", "survival"],
        "params": {},
    },
    "cox": {
        "label": called(OWN, "Cox regression"),
        "tasks": ["survival"],
        "params": {"alpha": 1.0},
    },
    "linear": {"label": called("scikit-learn", "Linear regression"), "tasks": ["regression"], "params": {}},
    "ridge": {
        "label": called("scikit-learn", "Ridge regression"),
        "tasks": ["regression"],
        "params": {"alpha": 1.0, "l1_share": 0.0},  # above 0 the penalty drops columns, see `_fit_dropping`
    },
    "glm": {
        "label": called("scikit-learn", "Regression for counts and amounts (Poisson or Tweedie)"),
        "tasks": ["regression"],
        "params": {"family": "poisson", "alpha": 0.001},
        "choices": {"family": ["poisson", "tweedie"]},
    },
    "quantile": {
        "label": called(OWN, "Quantile regression (the middle value, or another level)"),
        "tasks": ["regression"],
        "params": {"quantile": 0.5, "alpha": 0.0001},
    },
    "logistic": {
        "label": called(OWN, "Logistic regression"),
        "tasks": ["classification"],
        "params": {"C": 1.0, "max_iter": 1000, "l1_share": 0.0},
        "also": {"classification": _FAIR},
        "choices": {"class_weight": CLASS_WEIGHTS},
    },
    "random_forest": {
        "label": called("LightGBM", "Random forest"),
        "tasks": ["regression", "classification"],
        "params": {
            "n_estimators": 300,
            "max_depth": -1,
            "min_child_samples": 3,
            "colsample_bynode": 0.4,  # share of the columns that each split may choose from
            "subsample": 0.632,  # share of the rows that each tree sees
            "extra_trees": "no",  # one border at random per column, and the best of these: calmer and faster
        },
        "also": {"classification": _FAIR},
        "choices": {"class_weight": CLASS_WEIGHTS, "extra_trees": ["no", "yes"]},
    },
    "svm": {
        "label": called("scikit-learn", "Support vector machine"),
        "tasks": ["regression", "classification"],
        "params": {"kernel": "rbf", "C": 1.0, "gamma": "scale"},
        "also": {"classification": _FAIR},
        "choices": {"kernel": ["rbf", "linear"], "class_weight": CLASS_WEIGHTS},
    },
    "neural_network": {
        "label": called("scikit-learn", "Neural network"),
        "tasks": ["regression", "classification"],
        "params": {"layers": 2, "units": 64, "alpha": 0.001, "learning_rate": 0.001, "max_epochs": 200},
    },
    "custom_network": {
        "label": called("PyTorch", "Network of your own (can use an NVIDIA GPU)"),
        "tasks": ["regression", "classification"],
        # `network` names a drawing. A setting of one of its blocks has the block in front: "dense_1.units".
        "params": {
            "network": "",
            "learning_rate": 0.001,
            "weight_decay": 0.01,
            "batch_size": 0,  # 0: from the number of rows
            "max_epochs": 200,
            "patience": 15,
            "optimizer": "adamw",
            "momentum": 0.9,  # of SGD alone
            "gradient_limit": 1.0,  # 0: none
            "schedule": "careful",
            "warm_up": 0,  # rounds until the steps have their full size
            "average_weights": "no",  # answers with the average of the weights over about the last round
            "second_memory": 0.999,  # of AdamW alone: how long it remembers the size of past gradients
            "refit": "auto",
            "device": "cpu",
            "rebuild_first": 0,  # rounds of learning to give the rows back, before the target is looked at
            "noise": 0.2,  # share of the values hidden meanwhile
            "noise_kind": "swap",
        },
        # "drawn": the loss in the Answer block of the drawing. Another one stands above it, for this run alone.
        "also": {
            "regression": {**_GOAL, "objective": "drawn", "extreme_from": 1.0},
            "classification": _FAIR,
        },
        # Usual values that follow another setting.
        "usual": {"learning_rate": {"optimizer": STEP_SIZES}},
        "choices": {
            "optimizer": ["adamw", "sgd", "muon"],
            "schedule": ["careful", "steady", "falling"],
            "average_weights": ["no", "yes"],
            "refit": ["auto", "yes", "no"],
            "device": ["cpu", "auto", "cuda"],
            "noise_kind": ["swap", "blank"],
            "objective": ["drawn", "squared", "huber", *OBJECTIVES[1:]],
            "class_weight": CLASS_WEIGHTS,
        },
    },
    "lightgbm": {
        "label": called("LightGBM", "Gradient-boosted trees"),
        "tasks": ["regression", "classification", "survival"],
        "params": {
            **_GROW,
            "learning_rate": 0.05,
            "num_leaves": 31,
            "max_depth": -1,
            "min_child_samples": 20,
            "subsample": 1.0,
            "colsample_bytree": 1.0,
            "reg_lambda": 0.0,
            "reg_alpha": 0.0,
            "min_split_gain": 0.0,
            "cat_smooth": 10.0,
            **_CURVES,
        },
        "also": {
            "regression": _GOAL,
            "classification": _FAIR,
            "survival": {
                "n_estimators": USUAL_TREES,
                "learning_rate": 0.02,
                "num_leaves": 8,
            },  # rows that were not watched to the end say less
        },
        "not_for": {"survival": ["max_trees", "patience"]},
        "choices": {"objective": OBJECTIVES, "class_weight": CLASS_WEIGHTS, "curves": ["no", "yes"]},
        # A tree that sees one column bends its curve too finely with many leaves: worse on 6 of 6 tables.
        "usual": {"num_leaves": {"curves": {"yes": 4}}},
    },
    "xgboost": {
        "label": called("XGBoost", "Gradient-boosted trees (can use an NVIDIA GPU)"),
        "tasks": ["regression", "classification", "survival"],
        "params": {
            **_GROW,
            "learning_rate": 0.05,
            "max_depth": 6,
            "subsample": 1.0,
            "colsample_bytree": 1.0,
            "reg_lambda": 1.0,
            "reg_alpha": 0.0,
            "min_child_weight": 1.0,
            "min_split_loss": 0.0,
            "max_leaves": 0,  # 0: as many as the depth allows
            "device": "cpu",
            **_CURVES,
        },
        "also": {
            "regression": _GOAL,
            "classification": _FAIR,
            "survival": {
                "n_estimators": USUAL_TREES,
                "learning_rate": 0.03,
                "max_depth": 2,
            },  # as for LightGBM
        },
        "not_for": {"survival": ["max_trees", "patience"]},
        "choices": {
            "device": ["cpu", "auto", "cuda"],
            "objective": OBJECTIVES,
            "class_weight": CLASS_WEIGHTS,
            "curves": ["no", "yes"],
        },
        "usual": {"max_depth": {"curves": {"yes": 2}}},  # as for LightGBM
    },
    "catboost": {
        "label": called("CatBoost", "Gradient-boosted trees"),
        # Not for survival: on made-up rows its Cox trees stayed well behind those of LightGBM.
        "tasks": ["regression", "classification"],
        "params": {
            **_GROW,
            "learning_rate": 0.05,
            "max_depth": 6,
            "subsample": 0.8,
            "colsample_bytree": 1.0,
            "reg_lambda": 3.0,
        },
        "also": {"regression": _GOAL, "classification": _FAIR},
        "choices": {"objective": OBJECTIVES, "class_weight": CLASS_WEIGHTS},
        "extra": "catboost",  # the optional part of the app that it belongs to
    },
    "step_trees": {
        "label": called("LightGBM", "Trees that let effects change (in steps of time)"),
        "tasks": ["survival"],
        "params": {
            "steps": 12,
            "n_estimators": USUAL_TREES,
            "learning_rate": 0.02,
            "num_leaves": 8,
            "max_depth": -1,
            "min_child_samples": 20,
            "subsample": 1.0,
            "colsample_bytree": 1.0,
            "reg_lambda": 0.0,
        },
    },
    "stack": {
        "label": "Stack of several models",
        "tasks": ["regression", "classification", "survival"],
        # Settings of a member are written with its name in front, such as "lightgbm.max_depth".
        "params": {
            "models": ["ridge", "logistic", "cox", "random_forest", "lightgbm"],
            "combine": "weighted",
        },
        "choices": {"combine": ["weighted", "average"]},
    },
}
_TREE_LIMITS = {
    "n_estimators": (1, 100_000),
    "max_trees": (50, 20_000),
    "patience": (5, 1000),
    "learning_rate": (1e-6, 1),
    "subsample": (0.01, 1),
    "colsample_bytree": (0.001, 1),
    "reg_lambda": (0, 1e9),
    "reg_alpha": (0, 1e9),
    "quantile": (0.001, 0.999),
}
_WHOLE = {  # settings that count something
    *("warm_up", "rebuild_first", "gaps", "length", "longest", "members", "window"),  # of networks
    *(
        "n_estimators",
        "max_iter",
        "num_leaves",
        "max_leaves",
        "max_depth",
        "min_child_samples",
        "layers",
        "units",
    ),
    *(
        "max_trees",
        "max_epochs",
        "patience",
        "batch_size",
        "heads",
        "repeat",
        "size",
        "waves",
        "ranges",
        "steps",
    ),
}
_LIMITS = {  # lowest and highest value for each setting
    "ridge": {"alpha": (0, 1e12), "l1_share": (0, 1)},
    "cox": {"alpha": (0, 1e12)},
    "glm": {"alpha": (0, 1e12)},
    "quantile": {"quantile": (0.001, 0.999), "alpha": (0, 1e12)},
    "logistic": {"C": (1e-9, 1e9), "max_iter": (1, 1_000_000), "l1_share": (0, 1)},
    "lightgbm": {
        **_TREE_LIMITS,
        "num_leaves": (2, 131_072),
        "max_depth": (-1, 1000),
        "min_child_samples": (1, 1_000_000),
        "min_split_gain": (0, 1e9),
        "cat_smooth": (0, 1e9),
        "pairs": (0, 20),
    },
    "step_trees": {
        **_TREE_LIMITS,
        "steps": (5, 40),
        "num_leaves": (2, 131_072),
        "max_depth": (-1, 1000),
        "min_child_samples": (1, 1_000_000),
    },
    "xgboost": {
        **_TREE_LIMITS,
        "max_depth": (1, 100),
        "min_child_weight": (0, 1e9),
        "min_split_loss": (0, 1e9),
        "max_leaves": (0, 131_072),
        "pairs": (0, 20),
    },
    "catboost": {**_TREE_LIMITS, "max_depth": (1, 16)},  # every tree is full: 65,536 leaves at 16
    "random_forest": {
        "n_estimators": (1, 10_000),
        "max_depth": (-1, 1000),
        "min_child_samples": (1, 1_000_000),
        "colsample_bynode": (0.001, 1),
        "subsample": (0.01, 0.999),
    },
    "svm": {"C": (1e-9, 1e9)},
    "neural_network": {
        "layers": (1, 10),
        "units": (1, 4096),
        "alpha": (0, 1e6),
        "learning_rate": (1e-7, 1),
        "max_epochs": (1, 10_000),
        "quantile": (0.001, 0.999),  # when it forecasts
    },
    "past_network": {
        "units": (16, 512),
        "dropout": (0, 0.9),
        "learning_rate": (1e-7, 1),
        "max_epochs": (1, 10_000),
        "quantile": (0.001, 0.999),
        "seeds": (1, 5),
    },
    "pretrained": {"quantile": (0.001, 0.999)},
    "custom_network": {
        "learning_rate": (1e-7, 10),
        "weight_decay": (0, 100),
        "batch_size": (0, 1_000_000),
        "max_epochs": (1, 10_000),
        "patience": (1, 10_000),
        "momentum": (0, 0.99),
        "gradient_limit": (0, 100),
        "warm_up": (0, 1000),
        "second_memory": (0.5, 0.99999),
        "rebuild_first": (0, 10_000),
        "noise": (0, 0.9),
        "extreme_from": (0.1, 10),
        "quantile": (0.001, 0.999),
    },
}
ALONE = ("baseline", "stack", "custom_network")  # these cannot be part of a stack
SVM_ROWS = 20_000  # the time of a curved SVM grows with the square of the rows, or faster
CARD_ROWS = 100_000  # with fewer rows to learn from, a graphics card is slower than the processor
LARGE_CELLS = 50_000_000  # a matrix with more is learned from in 32 bits, if its values allow it
KEPT_CELLS = 20_000_000  # largest matrix that waits in memory for the next member of a stack
WEIGHT_ROWS = 200_000  # rows that decide the shares in a stack


def model_settings(name: str, task: str) -> dict:
    """Every setting of a model for this task, with its standard value."""
    entry = MODELS[name]
    away = entry.get("not_for", {}).get(task, ())
    return {
        k: v for k, v in {**entry["params"], **entry.get("also", {}).get(task, {})}.items() if k not in away
    }


def check_model(name: str, task: str, params: dict) -> dict:
    """Fill in defaults and reject unknown models, tasks and settings."""
    if name not in MODELS:
        fitting = ", ".join(m for m in MODELS if task in MODELS[m]["tasks"])
        raise PipelineError(f"Model '{name}' is not available. Use one of: {fitting}.")
    entry = MODELS[name]
    if task not in entry["tasks"]:
        fitting = ", ".join(m for m in MODELS if task in MODELS[m]["tasks"])
        raise PipelineError(f"{entry['label']} does not support {task}. Use one of: {fitting}.")
    if name == "stack":
        return _check_stack(task, params)
    standard = model_settings(name, task)
    unknown = set(params) - set(standard)
    if name == "custom_network":
        unknown = {k for k in unknown if "." not in k}  # those of a block are checked against the drawing
        if not isinstance(params.get("network", ""), str):
            raise PipelineError("network must be the name of a saved network.")
    if unknown:
        allowed = ", ".join(standard) or "none"
        raise PipelineError(
            f"{entry['label']} has no setting {', '.join(sorted(unknown))}. Settings: {allowed}."
        )
    follow = [k for k in entry.get("usual", {}) if k not in params]
    params = {**standard, **params}
    for key in follow:  # an unknown choice is refused below
        for other, values in entry["usual"][key].items():
            params[key] = values.get(params[other], params[key])
    for key, allowed in entry.get("choices", {}).items():
        if key in params and params[key] not in allowed:
            raise PipelineError(f"{key} must be one of: {', '.join(allowed)}.")
    check_limits(name, entry["label"], params)
    if name == "svm" and params["gamma"] != "scale":
        gamma = params["gamma"]
        if not isinstance(gamma, int | float) or isinstance(gamma, bool) or not 0 < gamma < math.inf:
            raise PipelineError('gamma must be a number above 0, or "scale" to follow the data.')
    return params


def check_limits(name: str, label: str, params: dict) -> None:
    """Refuse settings that the library behind a model would refuse, or misread."""
    for key, (low, high) in _LIMITS.get(name, {}).items():
        if key not in params:  # a setting of another task
            continue
        value, whole = params[key], key in _WHOLE
        by_itself = key == "n_estimators" and "patience" in params
        if by_itself and value == "auto":
            continue
        number = isinstance(value, int | float) and not isinstance(value, bool)
        if not number or not low <= value <= high or (whole and value != int(value)):
            kind = "whole number" if whole else "number"
            words = ', or "auto" to stop in time' if by_itself else ""
            raise PipelineError(f"{label}: {key} must be a {kind} from {low:,g} to {high:,g}{words}.")
    if params.get("pairs") and params.get("curves") != "yes":
        raise PipelineError(f"{label}: pairs only works together with curves=yes.")
    if params.get("max_leaves") == 1:
        raise PipelineError(f"{label}: max_leaves must be at least 2, or 0 for no limit.")


def kind_of(member: str) -> str:
    """The kind of model of a member of a stack. Several of one kind are told apart by a number: xgboost, xgboost:2."""
    return member.partition(":")[0]


def member_label(member: str) -> str:
    label, number = MODELS[kind_of(member)]["label"], member.partition(":")[2]
    name, more, rest = label.partition(" (")
    return f"{name}, {number}{more}{rest}" if number else label


def _can_join(member: str) -> bool:
    kind, numbered, number = member.partition(":")
    return (
        kind in MODELS and kind not in ALONE and (not numbered or (number.isdecimal() and int(number) >= 2))
    )


def _check_stack(task: str, params: dict) -> dict:
    """The members, how they are combined, and every setting of every member."""
    standard = MODELS["stack"]["params"]
    names = params.get("models") or [m for m in standard["models"] if task in MODELS[m]["tasks"]]
    names = re.split(r"[+,\s]+", names.strip()) if isinstance(names, str) else list(names)
    wrong = [str(n) for n in names if not _can_join(str(n))]
    if wrong:
        fitting = [m for m in MODELS if m not in ALONE and task in MODELS[m]["tasks"]]
        raise PipelineError(f"A stack cannot use {', '.join(wrong)}. Choose from: {', '.join(fitting)}.")
    if len(set(names)) < 2 or len(set(names)) < len(names):
        raise PipelineError(
            f"Choose at least two different models for a stack. Two of one kind need a number: {names[0]}, {names[0]}:2."
        )
    out = {"models": names, "combine": params.get("combine", standard["combine"])}
    if out["combine"] not in MODELS["stack"]["choices"]["combine"]:
        raise PipelineError("combine must be one of: weighted, average.")
    own: dict[str, dict] = {n: {} for n in names}
    for key, value in params.items():
        if key in standard:
            continue
        member, dot, setting = key.partition(".")
        if not dot or member not in own:
            raise PipelineError(
                f"A stack has no setting '{key}'. Write the model in front, such as {names[0]}.setting, and "
                f"use only models in the stack: {', '.join(names)}."
            )
        if (
            setting in MODELS[kind_of(member)].get("also", {}).get(task, {})
            and setting not in MODELS[kind_of(member)]["params"]
        ):
            raise PipelineError(
                f"'{key}' does not work in a stack: the shares only add up right when every model aims for the "
                "plain average or the real chances. Train that model on its own."
            )
        own[member][setting] = value
    for n in names:
        kind = kind_of(n)
        out |= {
            f"{n}.{k}": v for k, v in check_model(kind, task, own[n]).items() if k in MODELS[kind]["params"]
        }
    return out


def goal_of(spec: dict) -> tuple[str | None, float | None]:
    """What a model for numbers aims for, and the level when that is a quantile."""
    if spec["model"] == "custom_network" and spec.get("networks"):
        aim = network_engine().loss_of(spec)
        return aim["loss"], aim.get("level")
    params = spec["params"]
    other = {"glm": params.get("family"), "quantile": "quantile"}.get(spec["model"])
    return params.get("objective", other), params.get("quantile")


def adds_on_log(fitted: dict) -> bool:
    """Whether the parts of the model add up to the logarithm of its answer."""
    model, params = fitted["model"], fitted["spec"]["params"]
    boosted = model["kind"] in BOOSTED
    return model.get("link") == "log" or (boosted and params.get("objective") in LOG_OBJECTIVES)


def _check_goal(goal: str, y: np.ndarray) -> None:
    if goal in LOG_OBJECTIVES and (y.min() < 0 or y.max() <= 0):
        raise PipelineError(
            f"The {goal} objective is for counts and amounts: the target must not be below 0, and not always 0."
        )
    if goal == "percentage" and (y == 0).any():
        raise PipelineError(
            "The percentage objective needs a target that is never 0, because errors are divided by it. "
            "Use the absolute objective."
        )


def once_each(group: str) -> pl.Expr:
    """A weight of 1 divided by the rows of the same ID, so that every ID counts once. A row without one stands
    alone."""
    alone = pl.col(group).is_null()
    return pl.when(alone).then(1.0).otherwise(1.0 / pl.len().over(group))


def row_weights(df: pl.DataFrame, spec: dict, mask: np.ndarray | None = None) -> np.ndarray | None:
    """How many cases each row stands for, as a survey weight says, 1 on average. None: all count the same.

    Only proportions matter, so weights of 1 and 20 are the same as 0.1 and 2, down to the last digit."""
    if not (name := spec.get("weight")):
        return None
    if name not in df.columns:
        raise PipelineError(f"The column with the weights, '{name}', is missing.", "column_missing")
    weight = df[name].cast(pl.Float64).to_numpy()
    weight = weight if mask is None else weight[mask]
    if not len(weight) or weight.min() == weight.max():
        return None
    weight = weight / weight.max()
    return weight / weight.mean()


def learned_weights(df: pl.DataFrame, spec: dict, mask: np.ndarray | None = None) -> np.ndarray | None:
    """The weights that a model learns and is corrected with. A run can also use them only in its scores."""
    return row_weights(df, spec, mask) if spec.get("learn_weight", True) else None


def with_counts(lf: pl.LazyFrame, spec: dict) -> pl.LazyFrame:
    """For a model of a count for one day or one square metre: the number for one of them, and what each row counts,
    where a file holds the columns to work them out."""
    if not (per := spec.get("counted")):
        return lf
    schema = lf.collect_schema()
    in_file = names_before(spec["steps"], schema)  # a file can have the names it always had
    at = {k: c if c in schema else in_file.get(c) for k, c in per.items()}
    number = lambda c: cast_expr(c, "number", schema[c]) if c in schema else None  # noqa: E731
    size, count = number(at["over"]), number(at["count"])
    made = {}
    if size is not None:
        size = pl.when(size > 0).then(size)
        if count is not None and spec["target"] not in schema:
            made[spec["target"]] = count / size
        if at.get("weight") in schema and spec["weight"] not in schema:
            made[spec["weight"]] = number(at["weight"]) * size
    return lf.with_columns(**made) if made else lf


def counts_by(spec: dict) -> list[str]:
    """The columns that a file needs to say how much each row counts."""
    per = spec.get("counted") or {}
    return [c for c in (per.get("weight"), per.get("over")) if c] or [
        c for c in (spec.get("once") or spec.get("weight"),) if c
    ]


def weights_of(lf: pl.LazyFrame, spec: dict) -> pl.Series | None:
    """The weights in a table to be scored, 1 on average, when it has that column. A weight that says nothing counts
    as an average one: here the rows are only counted, for drift and accuracy."""
    name, once = spec.get("weight"), spec.get("once")
    lf = with_counts(lf, spec)
    schema = lf.collect_schema()
    if once and once not in schema:
        once = names_before(spec["steps"], schema).get(once)
    if once and once in schema:
        lf, schema = lf.select(once_each(once).alias(name)), {name: pl.Float64()}
    if name not in schema:  # a file can have the name it always had
        name = names_before(spec["steps"], schema).get(name)
    if not name or name not in schema:
        return None
    found = lf.select(cast_expr(name, "number", schema[name])).collect().to_series().cast(pl.Float64)
    found = found.set(~(found.is_finite() & (found > 0)).fill_null(False), None)
    if found.null_count() == found.len():
        return None
    return (found / found.mean()).fill_null(1.0).alias(WEIGHT)


def effective_rows(weight: np.ndarray) -> float:
    """How many rows of equal weight would tell about as much (Kish)."""
    return float(weight.sum() ** 2 / (weight**2).sum())


def _mean(values: np.ndarray, weight: np.ndarray | None) -> float:
    return float(np.mean(values)) if weight is None else float(weight @ values / weight.sum())


def weighted_level(values: np.ndarray, weight: np.ndarray, level: float) -> float:
    """The value with a share `level` of the weight below it. Between two values it is their middle."""
    order = np.argsort(values, kind="stable")
    values, share = values[order], np.cumsum(weight[order])
    share = share / share[-1]
    at = min(int(np.searchsorted(share, level - 1e-12)), len(values) - 1)
    if abs(share[at] - level) < 1e-12 and at + 1 < len(values):
        return float((values[at] + values[at + 1]) / 2)
    return float(values[at])


def sample_weights(
    spec: dict, y: np.ndarray, seen: np.ndarray | None = None, rows: np.ndarray | None = None
) -> np.ndarray | None:
    """How much each training row counts for its outcome, 1 on average, or None when all count the same.

    `balanced`: every class counts the same in total. `costs`: a row counts as much as it costs to get it wrong,
    by the costs that the model is chosen by. `seen` holds the place of each class number in `classes`.
    `rows` holds the weight of each row by itself, see `row_weights`; it is not part of the result."""
    how = spec["params"].get("class_weight", "none")
    if how == "none" or spec["task"] != "classification":
        return None
    codes = y.astype(int)
    if how == "balanced":
        counts = np.bincount(codes, rows)
        worth = np.divide(1.0, counts, out=np.zeros(len(counts)), where=counts > 0)
    else:
        own = spec.get("metrics", {}).get(spec.get("metric")) or {}
        if own.get("kind") != "costs":
            raise PipelineError("class_weight=costs needs a score of your own with costs to choose by.")
        costs = cost_matrix(own["costs"], spec["classes"])
        places = np.arange(len(costs)) if seen is None else seen.astype(int)
        others = len(costs) - 1
        worth = (costs.sum(axis=1) - np.diag(costs)) / others - np.diag(costs)
        worth = worth[places]
        if (worth <= 0).any():
            raise PipelineError(
                "class_weight=costs needs mistakes that cost more than right answers, for every outcome."
            )
    weight = worth[codes]
    return weight / weight.mean()


def uneven(spec: dict) -> bool:
    """Whether a model learns from other shares of the outcomes than there are, by weights or by made-up rows."""
    return spec["params"].get("class_weight", "none") != "none" or bool(spec.get("smote"))


# ---- one curve per column

_BORDERS = 8  # parts of a column in which two columns are looked at together
_PAIR_ROWS = 50_000
_FIELD_ROWS = 10
_PAIR_COLUMNS = 30  # those that matter most by themselves


def _own_columns(state: list[dict]) -> dict[str, list[int]]:
    """The matrix columns that each input became. Refused when one of them is made from several inputs."""
    out: dict[str, list[int]] = {}
    place = 0
    for s in state:
        width = len(prep_names([s]))
        if s["kind"] in ("product", "component", "group", "unusual", "squeezed", "against"):
            how = {
                "product": "multiplies columns",
                "component": "mixes columns into components",
                "group": "adds the group of a row",
                "unusual": "adds how unusual a row is",
                "squeezed": "squeezes columns into a few numbers",
                "against": f"compares {s['of'][0]} with others of its group",
            }[s["kind"]]
            raise PipelineError(
                f"With one curve per column, no column can be made from several, and the preparation {how}. Leave that "
                "out, or set curves to no."
            )
        if width:
            out.setdefault((s.get("of") or [s["name"]])[0], []).extend(range(place, place + width))
        place += width
    return out


def _by_borders(x: np.ndarray) -> np.ndarray:
    """The matrix columns of one input as a few parts, numbered from 0. Blanks are a part of their own."""
    column = x[:, 0]
    if x.shape[1] > 1 and np.isin(x, (0, 1)).all():  # a column of its own for each label
        column = np.where(x.any(axis=1), x.argmax(axis=1), -1.0)
    blank = np.isnan(column)
    there = column[~blank]
    if not len(there):
        return np.zeros(len(column), dtype=np.int64)
    values = np.unique(there)
    if len(values) > _BORDERS:
        values = np.unique(np.quantile(there, np.arange(1, _BORDERS) / _BORDERS))
        part = np.searchsorted(values, column, side="right")
    else:
        part = np.searchsorted(values, column)
    return np.where(blank, _BORDERS, part).astype(np.int64)


def _about_pairs(pairs: list, asked: int) -> list[str]:
    if not asked:
        return []
    if not pairs:
        return ["No two columns clearly act together, so every column has only its own curve."]
    named = ", ".join(f"{a} and {b}" for a, b in pairs)
    return [f"Besides the curve of each column, these pairs act together: {named}."]


def _pairs_of(
    x: np.ndarray,
    y: np.ndarray,
    state: list[dict],
    own: dict[str, list[int]],
    most: int,
    goal: str,
    classes: int,
    classify: bool,
    seed: int,
    threads: int,
) -> list[list[str]]:
    """The pairs of inputs that act together, see `_acting_together`. What single curves get wrong is measured on rows
    that they did not learn from, because a model hides its own errors. Small, calm trees are enough for that."""
    calm = {"n_estimators": 150, "learning_rate": 0.1, "num_leaves": 4, "curves": "yes"}
    calm["min_child_samples"] = max(20, len(x) // 200)
    some = np.sort(some_rows(len(x), _PAIR_ROWS, seed))
    x, y = x[some], y[some]
    if not classify:
        calm["objective"] = goal if goal in LOG_OBJECTIVES else "squared"
    part = np.random.default_rng([seed, 15]).permutation(len(x)) % 3
    said = np.zeros((len(x), classes) if classes > 1 else len(x))
    gain = np.zeros(x.shape[1])
    for k in range(3):
        learn = part != k
        if classify and len(np.unique(y[learn])) < max(2, classes):
            return []
        task = "classification" if classify else "regression"
        first = fit_model("lightgbm", task, calm, x[learn], y[learn], state, seed, threads, classes)
        said[~learn] = predict_model({**first, "seen": [*range(classes)]}, x[~learn])
        gain += first["gain"]
    left = (np.eye(classes)[y.astype(int)] if classes > 1 else y) - said
    if classify:
        heavy = np.maximum(said * (1 - said), 0.01)
    elif goal in LOG_OBJECTIVES:  # the curves add up on a logarithm, and larger answers vary more
        power = 1 if goal == "poisson" else TWEEDIE_POWER
        said = np.maximum(said, 1e-9)
        heavy = np.mean(left**2 / said**power) * said ** (2 - power)
        left = left * said ** (1 - power)
    else:
        heavy = np.full(len(x), left.var())
    return _acting_together(x, left, heavy, own, gain.tolist(), most)


def _acting_together(
    x: np.ndarray,
    left: np.ndarray,
    heavy: np.ndarray,
    own: dict[str, list[int]],
    gain: list,
    most: int,
) -> list[list[str]]:
    """Up to `most` pairs of inputs that say more together than each by itself, the strongest first.

    `left` is what a model with one curve per column gets wrong, and `heavy` how much that varies by chance in each row.
    Both inputs are cut into parts, and the errors in each field of that grid are compared
    with what a row and a column of the grid explain. Only pairs count that would hardly come by chance among as many as
    were tried."""
    from scipy.stats import chi2

    left, heavy = left.reshape(len(x), -1), heavy.reshape(len(x), -1)
    names = sorted(own, key=lambda n: -sum(gain[i] for i in own[n]))[:_PAIR_COLUMNS]
    parts = {n: _by_borders(x[:, own[n]]) for n in names}
    size, found = _BORDERS + 1, []
    tried = max(1, len(names) * (len(names) - 1) // 2 * left.shape[1])
    for i, a in enumerate(names):
        for b in names[i + 1 :]:
            field = parts[a] * size + parts[b]
            rows = np.bincount(field, minlength=size * size).reshape(size, size)
            full = rows >= _FIELD_ROWS  # one odd row would speak for its whole field
            free = full.sum() - full.any(axis=0).sum() - full.any(axis=1).sum() + 1
            if free < 1:
                continue
            best = 0.0
            for k in range(left.shape[1]):
                weight = np.bincount(field, heavy[:, k], size * size).reshape(size, size) * full
                total = np.bincount(field, left[:, k], size * size).reshape(size, size)
                there = weight > 0
                mean = np.divide(total, weight, out=np.zeros_like(total), where=there)
                for _ in range(10):  # take away what each of the two explains alone
                    for axis in (0, 1):
                        many = weight.sum(axis=axis, keepdims=True)
                        wrong = (mean * weight).sum(axis=axis, keepdims=True)
                        mean = mean - np.divide(wrong, many, out=np.zeros_like(many), where=many > 0)
                strength = float((weight * mean**2).sum())
                if chi2.sf(strength, free) * tried < 0.01:
                    best = max(best, strength - free)
            if best:
                found.append((-best, *sorted((a, b), key=list(own).index)))
    return [[a, b] for _, a, b in sorted(found)[:most]]


# ---- one direction per column

DIRECTIONS = {"up": 1, "down": -1}
LEVEL_GOALS = (
    "absolute",
    "percentage",
    "quantile",
)  # LightGBM and XGBoost before 3.4 keep no direction with these
DIRECTED = ("lightgbm", "xgboost", "catboost", "random_forest")


def xgboost_keeps_levels() -> bool:
    """Whether this XGBoost keeps a direction for the goals of `LEVEL_GOALS`. Before 3.4 it set the answers of the
    leaves anew after each tree and forgot the direction."""
    return tuple(int(n) for n in xgboost().__version__.split(".")[:2]) >= (3, 4)


def _no_direction(who: str) -> str:
    return (
        f"{who} cannot keep a direction per column while it aims for the middle, for small errors in percent or for a "
        "level. CatBoost can, and XGBoost 3.4 with Python 3.12 or newer. Or aim for the average."
    )


def check_directions(
    directions: Any, features: list[str], model: str, task: str, classes: int
) -> dict[str, str]:
    """The columns that may push the answer only up or only down, or a plain reason why that is not possible."""
    if not directions:
        return {}
    if not isinstance(directions, dict) or any(
        way not in ("up", "down", "any") for way in directions.values()
    ):
        raise PipelineError(
            'directions must name columns with "up", "down" or "any", such as {"price": "down"}.'
        )
    asked = {name: way for name, way in directions.items() if way != "any"}
    if not asked:
        return {}
    if away := [name for name in asked if name not in features]:
        raise PipelineError(
            f"A direction needs a column that the model learns from, and {away[0]} is not one."
        )
    if model not in DIRECTED:
        raise PipelineError(
            f"{MODELS[model]['label'] if model in MODELS else 'A search over kinds of models'}: this cannot keep a "
            "direction per column. Use LightGBM, XGBoost, CatBoost or a random forest, or leave the directions out."
        )
    if task == "survival":
        raise PipelineError(
            "Directions do not work for the time until something happens yet. Leave them out."
        )
    if task == "classification" and classes > 2:
        raise PipelineError(
            "With three or more outcomes a column has no single direction: more of one is less of another. Leave the "
            "directions out."
        )
    return asked


def _ways(spec: dict, state: list[dict]) -> list[int] | None:
    """The direction of each matrix column: 1 only up, -1 only down, 0 any."""
    if not (asked := spec.get("directions")):
        return None
    out: list[int] = []
    for s in state:
        width = len(prep_names([s]))
        name = s["name"]
        inside = [
            n
            for n in s.get("of") or []
            if n in asked and s["kind"] in ("product", "component", "group", "unusual", "squeezed")
        ]
        if s["kind"] == "against":  # it rises with the number, and the group has no direction
            inside, name = [n for n in s["of"][1:] if n in asked], s["of"][0]
        plain = s["kind"] in ("number", "against") or s.get("ordered")
        if inside or (name in asked and width and not plain):
            how = {
                "bins": "is put in groups",
                "product": "is part of a product",
                "component": "is mixed into components",
                "group": "helps to find the group of a row",
                "unusual": "helps to say how unusual a row is",
                "squeezed": "is squeezed into a few numbers",
                "against": "says which rows are compared",
            }.get(s["kind"], "holds labels")
            raise PipelineError(
                f"{(inside or [name])[0]} {how}, so it cannot keep one direction. Change the preparation, or leave its "
                "direction out."
            )
        out += [0] * width
        if name in asked and width:
            out[-width] = DIRECTIONS[asked[name]]
    return out


def _about_ways(spec: dict, state: list[dict], ways: list[int] | None) -> list[str]:
    """What somebody who set directions has to know about this model."""
    asked, out = spec.get("directions") or {}, []
    for s in state:
        guessed = (
            s.get("estimate") or (s.get("whole") or {}).get("estimate") or {}
        )  # a date has it in `whole`
        read = [e["name"] for e in guessed.get("from", []) if e["name"] in asked]
        if read and s["name"] not in read:
            one = " and ".join(read[:3])
            out.append(
                f"Blanks in {s['name']} are estimated from {one}. In rows where {s['name']} is blank, the answer can "
                f"still move against the direction of {one}. Fill these blanks in another way to rule that out."
            )
    if any(ways or ()) and spec["model"] == "random_forest":
        out.append(
            "With a direction, each split of a forest chooses from all columns, so colsample_bynode has no effect. "
            "Boosted trees usually lose less by a direction."
        )
    return out


def undoes_weights(spec: dict) -> bool:
    """Whether outcomes count differently while the model learns and its chances are real shares again afterwards."""
    return (
        spec["task"] == "classification"
        and not is_multiclass(spec)
        and uneven(spec)
        and spec.get("calibrate", "no") != "no"
        and spec["model"] != "stack"
    )


def weighted_limit(spec: dict, y: np.ndarray, rows: np.ndarray | None = None) -> float:
    """The chance from which the answer is yes when the outcomes count as much as the user said.

    With weights a and b for no and yes, both answers are equally good at a chance of a / (a + b). For the uncorrected
    chances of the weighted model that was 50%, so correcting them leaves the answers about as they were."""
    if not undoes_weights(spec) or len(np.unique(y)) < 2:
        return 0.5
    if spec.get("smote"):
        no, yes = smote_shares(spec, y, rows)
    else:
        weight = sample_weights(spec, y, None, rows)
        no, yes = weight[np.argmax(y == 0)], weight[np.argmax(y == 1)]
    return float(np.clip(no / (no + yes), 1e-6, 1 - 1e-6))


def member_params(params: dict, member: str) -> dict:
    """The settings of one member of a stack, without the name in front."""
    return {k.partition(".")[2]: v for k, v in params.items() if k.startswith(f"{member}.")}


def reads_like(name: str) -> str:
    """Models with the same word here get the same columns from one preparation."""
    if name in TREES:
        return "tree"
    return name if name in ("baseline", "linear", "stack", "custom_network") else "other"


def checks_itself(name: str, params: dict | None = None) -> bool:
    """Whether a model splits its training rows again while it learns. Without `params`, whether it may."""
    if name in BOOSTED:
        return params is None or params.get("n_estimators", "auto") == "auto"
    return name in ("svm", "neural_network", "custom_network", "stack", STEP_TREES)


def says_the_same(fitted: dict) -> bool:
    """Whether every row gets the same answer, because no column has any values to learn from."""
    parts = members_of(fitted) or [fitted]
    return fitted["spec"]["model"] == "baseline" or not any(prep_names(p["prep"]) for p in parts)


def packages(spec: dict) -> list[str]:
    """Extra packages that a run needs, besides those that every run needs."""
    names = [kind_of(n) for n in spec["params"]["models"]] if spec["model"] == "stack" else [spec["model"]]
    needed = {
        {"random_forest": "lightgbm", STEP_TREES: "lightgbm"}.get(n, n) for n in names
    }  # a drawn network answers without PyTorch
    if (spec.get("range") or {}).get(
        "width"
    ) == "row":  # the size of an error is learned by a small LightGBM model
        needed.add("lightgbm")
    return sorted(needed & set(BOOSTED))


def fit_model(
    name: str,
    task: str,
    params: dict,
    x: np.ndarray,
    y: np.ndarray,
    state: list[dict],
    seed: int,
    threads: int,
    classes: int = 1,
    inner: Any = None,
    weight: np.ndarray | None = None,
    fair: bool = False,
    rows: np.ndarray | None = None,
    odds: tuple[np.ndarray, int] | None = None,
    ways: list[int] | None = None,
):
    """Fit one model and return it as plain JSON data. Nothing is pickled.

    `classes` above 1 means: `y` holds class numbers from 0, and the model gives a probability for each.
    `weight` says how much each row counts, for its outcome and by itself (`rows`), see `sample_weights`. With `fair`,
    chances are learned with `rows` alone.
    `odds` holds how much more each outcome counts while the model learns, and how many of the rows are real; those
    come first, and only they say when to stop.
    `ways` holds the direction in which each column may push the answer, see `check_directions`.
    `inner(k)` splits these training rows again, for models that must check themselves while they learn.
    """
    from threadpoolctl import threadpool_limits

    params = check_model(name, task, params)
    classify = task == "classification"
    if classes > 1 and (name == "baseline" or x.shape[1] == 0):
        total = len(y) if rows is None else rows.sum()
        shares = (np.bincount(y.astype(int), rows, minlength=classes) / total).tolist()
        coef = [[0.0] * x.shape[1] for _ in shares]
        return {"kind": "linear", "link": "identity", "coef": coef, "intercept": shares, "notes": []}
    survival = task == "survival"  # then `y` is the table that `real_values` gives
    if name == "baseline" or x.shape[1] == 0:
        mean = 0.0 if survival else _mean(y, rows)
        return {
            "kind": "linear",
            "link": "identity",
            "coef": [0.0] * x.shape[1],
            "intercept": mean,
            "notes": [],
        }
    if name == "cox":
        with threadpool_limits(1):
            return _fit_cox(params, x.astype(np.float64, copy=False), y)
    dropping = float(params.get("l1_share", 0)) if name in ("ridge", "logistic") else 0.0
    if name == "ridge" and dropping and float(params["alpha"]):
        with threadpool_limits(1):
            coef, start, settled = _fit_dropping(x, y, float(params["alpha"]), dropping, weight)
        notes = [] if settled else ["Did not fully converge. Raise alpha."]
        notes += _about_dropped(coef[None], prep_names(state))
        return {
            "kind": "linear",
            "link": "identity",
            "coef": coef.tolist(),
            "intercept": start,
            "notes": notes,
        }
    if name in ("linear", "ridge"):
        from sklearn.linear_model import LinearRegression, Ridge

        estimator = LinearRegression() if name == "linear" else Ridge(alpha=float(params["alpha"]))
        with threadpool_limits(1):  # their number would change the last digits
            estimator.fit(x, y, weight)
        coef, start = (
            np.ravel(estimator.coef_).astype(float).tolist(),
            float(np.ravel(estimator.intercept_)[0]),
        )
        return {"kind": "linear", "link": "identity", "coef": coef, "intercept": start, "notes": []}
    if name in ("glm", "quantile"):
        with threadpool_limits(1):
            return (_fit_glm if name == "glm" else _fit_quantile)(
                params, x.astype(np.float64, copy=False), y, weight
            )
    if name == "logistic":
        weights, starts, settled = _fit_logistic(
            x, y, max(1, classes), float(params["C"]), int(params["max_iter"]), threads, weight, dropping
        )
        many = classes > 1
        return {
            "kind": "linear",
            "link": "softmax" if many else "logit",
            "coef": (weights if many else weights[0]).tolist(),
            "intercept": starts.tolist() if many else float(starts[0]),
            "notes": ([] if settled else ["Did not fully converge. Raise max_iter."])
            + (_about_dropped(weights, prep_names(state)) if dropping else []),
        }

    if name in ("svm", "neural_network"):
        fit = (
            partial(_fit_svm, fair=fair, rows=rows, odds=odds)
            if name == "svm"
            else partial(_fit_network, rows=rows, odds=odds)
        )
        with threadpool_limits(1):
            return fit(params, classify, x.astype(np.float64, copy=False), y, seed, classes, inner, weight)
    names = prep_names(state)
    categorical = [names.index(s["name"]) for s in state if s["kind"] == "codes" and not s.get("ordered")]
    several = {"num_class": classes} if classes > 1 else {}
    if name == "random_forest":
        uneven = rows is not None
        return _fit_random_forest(
            params, classify, x, y, categorical, seed, threads, classes, weight, uneven, ways
        )
    goal = "squared" if classify or survival else params["objective"]
    if not classify and not survival:
        _check_goal(goal, y)
    if goal == "percentage":  # absolute errors, each divided by the real value
        weight = 1 / np.abs(y) if weight is None else weight / np.abs(y)
        weight /= weight.mean()
    together: list[list[int]] | None = None
    curved: dict[str, Any] = {}
    if params.get("curves") == "yes":
        own = _own_columns(state)
        pairs = []
        if params["pairs"]:
            if survival:
                raise PipelineError("For the time until something happens, pairs must be 0.")
            goal = "squared" if classify else params["objective"]
            pairs = _pairs_of(x, y, state, own, int(params["pairs"]), goal, classes, classify, seed, threads)
        together = [*own.values(), *(own[a] + own[b] for a, b in pairs)]
        curved = {"pairs": pairs, "notes": _about_pairs(pairs, int(params["pairs"]))}
    if name == "lightgbm":
        lgb = lightgbm()

        if ways and goal in LEVEL_GOALS:
            raise PipelineError(_no_direction("LightGBM"))

        settings = {
            "objective": _cox_goal(y)
            if survival
            else "multiclass"
            if several
            else "binary"
            if classify
            else _LGB_GOALS[goal],
            **several,
            **({"alpha": float(params["quantile"])} if goal == "quantile" else {}),
            **({"tweedie_variance_power": TWEEDIE_POWER} if goal == "tweedie" else {}),
            "learning_rate": float(params["learning_rate"]),
            "num_leaves": int(params["num_leaves"]),
            "max_depth": int(params["max_depth"]),
            "min_child_samples": int(params["min_child_samples"]),
            # A leaf of rows that are already sure has almost no weight, so its answer explodes. With a rare outcome
            # LightGBM's own limit of 0.001 lets that happen in every tree. 1 is what XGBoost uses.
            **({"min_sum_hessian_in_leaf": 1.0} if classify else {}),
            "subsample": float(params["subsample"]),
            "subsample_freq": 1 if float(params["subsample"]) < 1 else 0,
            "colsample_bytree": float(params["colsample_bytree"]),
            "reg_lambda": float(params["reg_lambda"]),
            "reg_alpha": float(params["reg_alpha"]),
            "min_split_gain": float(params["min_split_gain"]),
            "cat_smooth": float(params["cat_smooth"]),
            **({"monotone_constraints": ways} if ways else {}),
            **({"interaction_constraints": together} if together else {}),
            "seed": seed,
            "num_threads": threads,
            "deterministic": True,
            "force_col_wise": True,
            "verbosity": -1,
        }
        y = y[:, 0] if survival else y

        def table(rows: Any = slice(None), like: Any = None) -> Any:
            options = {"categorical_feature": categorical or "auto", "params": {"verbosity": -1}}
            much = None if weight is None else weight[rows]
            return lgb.Dataset(x[rows], y[rows], weight=much, reference=like, **options)

        def grow(learn: np.ndarray, check: np.ndarray, growth: _Growth) -> None:
            data = table(learn)
            left_out = table(check, data)
            real = learn if odds is None else _real_rows(learn, len(y), odds[1])
            much = {k: None if rows is None else rows[at] for k, at in (("learn", real), ("check", check))}

            def fairly(said: np.ndarray, of: Any) -> tuple[str, float, bool]:
                which, at = ("check", check) if of is left_out else ("learn", real)
                return "loss", _real_loss(said[: len(y[at])], y[at], odds[0], much[which]), False

            def after(env: Any) -> None:
                errors = {name: value for name, _, value, _ in env.evaluation_result_list}
                if growth.enough(errors["learn"], errors["check"]):
                    raise lgb.callback.EarlyStopException(env.iteration, env.evaluation_result_list)

            lgb.train(
                settings if odds is None else {**settings, "metric": "None"},
                data,
                num_boost_round=growth.most,
                feval=None if odds is None else fairly,
                valid_sets=[data, left_out],
                valid_names=["learn", "check"],
                callbacks=[after],
                keep_training_booster=True,
            )

        trees, grown = _trees(params, y if classify else None, inner, grow)
        text, booster = _train_booster(settings, table(), trees)
        _keep_boosters(((text,), x.shape[1], classes, "lightgbm"), [booster])
        gain = booster.feature_importance("gain").astype(float).tolist()
        return {"kind": "lightgbm", "text": text, "gain": gain, "notes": [], **grown, **curved}
    if name == "catboost":
        return _fit_catboost(
            params, task, goal, x, y, categorical, seed, threads, classes, weight, inner, rows, odds, ways
        )
    aim = "multi:softprob" if several else "binary:logistic" if classify else _XGB_GOALS[goal]
    more = {"quantile_alpha": float(params["quantile"])} if goal == "quantile" else {}
    more |= {"tweedie_variance_power": TWEEDIE_POWER} if goal == "tweedie" else {}
    settings = {"objective": aim, **several, **more}
    if ways:
        if goal in LEVEL_GOALS and not xgboost_keeps_levels():
            raise PipelineError(_no_direction(f"XGBoost {xgboost().__version__}"))
        settings["monotone_constraints"] = f"({','.join(map(str, ways))})"
    if together:
        settings["interaction_constraints"] = json.dumps(together)
    if survival:  # it learns from our own slopes, so that both kinds of trees learn for the same goal
        settings["base_score"] = 0.0
        made = _fit_xgboost(params, settings, x, y[:, 0], categorical, seed, threads, goal=_cox_goal(y))
        return made | curved | {"notes": made["notes"] + curved.get("notes", [])}
    made = _fit_xgboost(
        params, settings, x, y, categorical, seed, threads, weight, None, inner, classify, rows, odds
    )
    return made | curved | {"notes": made["notes"] + curved.get("notes", [])}


MOST_SEEDS = 20
BOOSTED = ("lightgbm", "xgboost", "catboost")  # each tree corrects the ones before it
AVERAGED = BOOSTED  # a forest is an average already


def check_seeds(seeds: Any, name: str, task: str) -> int:
    """How many models with other seeds are averaged: 1 for a single one."""
    if isinstance(seeds, bool) or not isinstance(seeds, int) or not 1 <= seeds <= MOST_SEEDS:
        raise PipelineError(f"seeds must be a whole number from 1 to {MOST_SEEDS}. Got: {seeds!r}.")
    if seeds > 1 and (name not in AVERAGED or task not in ("regression", "classification")):
        why = {
            "random_forest": "A random forest is an average of many trees already.",
            "stack": "A stack averages different kinds of models already.",
            "survival": "Models of the time until something happens cannot be averaged yet.",
            "forecasting": "Forecasts cannot be averaged yet.",
        }
        reason = (
            why.get(name) or why.get(task) or f"{MODELS[name]['label']} does not depend on luck in this way."
        )
        raise PipelineError(
            f"{reason} Averaging several seeds is for LightGBM, XGBoost and CatBoost. Leave seeds out."
        )
    return seeds


def _fit_seeds(count: int, trees: list | None, *settings: Any, inner: Any = None, **more: Any) -> dict:
    """Fit a boosted model, or several with the seeds that follow, whose answers are averaged on the scale on which
    trees add up. `trees` says how many trees each of them has, when that is known."""
    name, task, params, x, y, state, seed, threads, classes = settings
    models: list[dict] = []
    some = x[some_rows(len(x), 1000, 0)]
    for i in range(count):
        own = params if trees is None else {**params, "n_estimators": trees[i]}
        split = None if inner is None else partial(inner, seed=seed + i)
        if count == 1:
            return fit_model(name, task, own, x, y, state, seed, threads, classes, inner, **more)
        models.append(fit_model(name, task, own, x, y, state, seed + i, threads, classes, split, **more))
        if models[0]["kind"] not in AVERAGED:  # without any column there is only an average
            return models[0]
        if i == 1 and params["n_estimators"] != "auto":
            first, second = (predict_model({**m, "seen": [*range(classes)]}, some) for m in models)
            if np.array_equal(first, second):  # the others would be the same too
                models[0]["notes"].append(
                    f"All {count} models are the same, because each tree gets all rows and all columns, so only one was "
                    "kept. To average, set subsample and colsample_bytree to 0.8."
                )
                return models[0]
    goal = params.get("objective") if task == "regression" else None
    link = "softmax" if classes > 1 else "logit" if task == "classification" else "log"
    whole = {
        "kind": "seeds",
        "of": models[0]["kind"],
        "link": link if task == "classification" or goal in LOG_OBJECTIVES else "identity",
        "seeds": list(range(seed, seed + count)),
        "gain": np.mean([m["gain"] for m in models], axis=0).tolist(),
        **{k: models[0][k] for k in ("learning", "device", "feature_types") if k in models[0]},
        "notes": list(dict.fromkeys(n for m in models for n in m["notes"])),
        "models": [{"text": m["text"]} for m in models],
    }
    if "pairs" in models[0]:
        whole["pairs"] = list(map(list, dict.fromkeys(tuple(p) for m in models for p in m["pairs"])))
    if "learning" in whole:
        whole["learning"] = {**whole["learning"], "first_of": count}
    if all("trees" in m for m in models):
        whole["each"] = [m["trees"] for m in models]
        whole["trees"] = int(np.median(whole["each"]))
    return whole


class _CardStoppedError(Exception):
    """The graphics card gave up in the middle of a training."""


class _NothingToLearnError(Exception):
    """No column has different values in the rows that a model learns from, or all these rows have the same answer."""


def _real_loss(
    chances: np.ndarray, y: np.ndarray, worth: np.ndarray, rows: np.ndarray | None = None
) -> float:
    """The log loss after dividing out how much more often or strongly each outcome was seen (`worth`). It says when to
    stop: the plain chances of such a model fit real rows worse and worse although it still learns to tell them apart."""
    if chances.ndim == 1:
        chances = np.column_stack([1 - chances, chances])
    chances = np.maximum(chances, 1e-15) / worth
    right = chances[np.arange(len(y)), y.astype(int)] / chances.sum(axis=1)
    return -_mean(np.log(np.maximum(right, 1e-15)), rows)


class _Growth:
    """Follows a boosted model while trees are added, and says when more do not help any more."""

    def __init__(self, params: dict):
        self.most, self.patience = int(params["max_trees"]), int(params["patience"])
        self.training: list[float] = []
        self.validation: list[float] = []
        self.best, self.least = 0, math.inf

    def enough(self, learned: float, left_out: float) -> bool:
        """After each round: the error on the rows it learns from, and on those left out."""
        self.training.append(float(learned))
        self.validation.append(float(left_out))
        # Several threads add up in another order, which moves the last digits. Those must not decide.
        if left_out < self.least - 1e-9 * abs(self.least) or not self.best:
            self.best, self.least = len(self.validation), left_out
        return len(self.validation) - self.best >= self.patience

    def curve(self) -> dict:
        ended = "patience" if len(self.validation) - self.best >= self.patience else "most"
        return {
            **{"training": self.training, "validation": self.validation, "best": self.best},
            **{"error": "tree_loss", "unit": "trees", "ended": ended},
        }


def _trees(params: dict, outcomes: np.ndarray | None, inner: Any, grow: Callable) -> tuple[int, dict]:
    """How many trees to grow from all training rows, and what the model keeps about that choice.

    With "auto", the trees first grow with a part of the training rows left out, which follows the split: whole
    groups, or the latest rows. The scored rows never take part. `grow(learn, check, growth)` adds the trees."""
    if params["n_estimators"] != "auto":
        return int(params["n_estimators"]), {}

    def usual(why: str) -> tuple[int, dict]:
        return USUAL_TREES, {
            "trees": USUAL_TREES,
            "notes": [f"Used {USUAL_TREES} trees, the usual number, because {why}."],
        }

    few = "there are too few rows, groups or moments to leave some out and see when to stop"
    if inner is None:
        return usual(few)
    try:
        learn, check = inner(5)[-1]
    except PipelineError as error:
        if error.code != "too_few_rows":
            raise
        return usual(few)
    if outcomes is not None:
        every = len(np.unique(outcomes))
        if any(len(np.unique(outcomes[rows])) < every for rows in (learn, check)):
            return usual("an outcome is too rare to be both among the rows left out and among the others")
    growth = _Growth(params)
    try:
        grow(learn, check, growth)
    except _NothingToLearnError:
        return usual("without the rows left out, no column has different values")
    notes = []
    if growth.curve()["ended"] == "most" and growth.best > 0.95 * growth.most:
        notes = [f"The error was still falling at {growth.most:,} trees. Raise max_trees or learning_rate."]
    return growth.best, {"trees": growth.best, "learning": growth.curve(), "notes": notes}


_LGB_GOALS = {
    **{"squared": "regression", "absolute": "regression_l1", "percentage": "regression_l1"},
    **{"quantile": "quantile", "poisson": "poisson", "tweedie": "tweedie"},
}
_XGB_GOALS = {
    **{"squared": "reg:squarederror", "absolute": "reg:absoluteerror", "percentage": "reg:absoluteerror"},
    **{"quantile": "reg:quantileerror", "poisson": "count:poisson", "tweedie": "reg:tweedie"},
}


_CAT_GOALS = {
    **{"squared": "RMSE", "absolute": "MAE", "percentage": "MAE"},
    **{"poisson": "Poisson", "tweedie": f"Tweedie:variance_power={TWEEDIE_POWER}"},
}


def _fit_glm(params: dict, x: np.ndarray, y: np.ndarray, weight: np.ndarray | None = None) -> dict:
    """Effects that multiply: the model adds up to the logarithm of the expected count or amount."""
    from sklearn.linear_model import PoissonRegressor, TweedieRegressor

    _check_goal(params["family"], y)
    options = {"alpha": float(params["alpha"]), "max_iter": 1000}
    if params["family"] == "poisson":
        estimator = PoissonRegressor(**options)
    else:
        estimator = TweedieRegressor(power=TWEEDIE_POWER, link="log", **options)
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        estimator.fit(x, y, weight)
    slow = any("converge" in str(w.message) for w in caught)
    return {
        "kind": "linear",
        "link": "log",
        "coef": estimator.coef_.astype(float).tolist(),
        "intercept": float(estimator.intercept_),
        "notes": ["Did not fully converge. Raise alpha, or scale the numbers."] if slow else [],
    }


def _fit_quantile(params: dict, x: np.ndarray, y: np.ndarray, weight: np.ndarray | None = None) -> dict:
    """A straight line with a chosen share of the real values below it.

    The error of a quantile has a corner at 0, which this search cannot take. So the corner is rounded off, less
    in each round. The usual way, linear programming, took 43 s for 20,000 rows by 30 columns; this takes
    under a second."""
    from scipy.optimize import minimize

    level, penalty = float(params["quantile"]), float(params["alpha"])
    center, spread = _middle(y)
    middle, wide = x.mean(axis=0), x.std(axis=0)
    wide[wide == 0] = 1.0
    z, target = (x - middle) / wide, (y - center) / spread
    begin = np.quantile(target, level) if weight is None else weighted_level(target, weight, level)
    flat = np.append(np.zeros(x.shape[1]), begin)
    ridge = (
        penalty / wide**2
    )  # on the weights for the columns as they come in, whatever the unit of the target

    def error(flat: np.ndarray, corner: float) -> tuple[float, np.ndarray]:
        gap = target - z @ flat[:-1] - flat[-1]
        near = np.abs(gap) < corner
        size = np.where(near, gap * gap / (2 * corner) + corner / 2, np.abs(gap))
        loss = 0.5 * size + (level - 0.5) * gap
        slope = 0.5 * np.where(near, gap / corner, np.sign(gap)) + (level - 0.5)
        if weight is not None:
            loss, slope = loss * weight, slope * weight
        down = np.append(-(slope @ z), -slope.sum()) / len(gap)
        down[:-1] += ridge * flat[:-1]
        return float(loss.mean() + 0.5 * np.sum(ridge * flat[:-1] ** 2)), down

    for corner in (0.3, 0.1, 0.03, 0.01, 0.003, 0.001):
        options = {"maxiter": 2000, "maxfun": 4000, "gtol": 1e-7, "ftol": 1e-12}
        found = minimize(error, flat, args=(corner,), method="L-BFGS-B", jac=True, options=options)
        flat = found.x
    weights = flat[:-1] * spread / wide
    start = float(flat[-1] * spread + center - weights @ middle)
    return {
        "kind": "linear",
        "link": "identity",
        "coef": weights.tolist(),
        "intercept": start,
        "notes": [],
    }


def _fit_logistic(
    x: np.ndarray,
    y: np.ndarray,
    classes: int,
    strength: float,
    max_iter: int,
    threads: int,
    weight: np.ndarray | None = None,
    dropping: float = 0.0,
) -> tuple[np.ndarray, np.ndarray, bool]:
    """Weights and start of each class, and whether the search settled. `dropping` is the share of the penalty that
    counts the size of a weight and not its square, which leaves weights at exactly 0.

    The same sum and the same search as `LogisticRegression` of scikit-learn. The difference is how a large table
    is read: in blocks that fit the processor's cache, once for each step and not twice, and without a second
    copy of it. The blocks do not depend on the number of threads, so neither do the results.
    """
    from scipy.optimize import minimize
    from threadpoolctl import threadpool_limits

    rows, columns = x.shape
    sides = classes if classes > 2 else 1  # with two classes, only the second against the first
    block = max(256, 200_000 // (columns + 1))
    group = 16 * block  # what one thread takes at a time
    real, penalty = y.astype(np.int64), 1 / (strength * rows)

    def one_group(first: int, weights: np.ndarray, start: np.ndarray) -> tuple[float, np.ndarray, np.ndarray]:
        loss, slope, slope_start = 0.0, np.zeros_like(weights), np.zeros_like(start)
        for i in range(first, min(first + group, rows), block):
            part, truth = x[i : i + block].astype(np.float64), real[i : i + block]
            raw = part @ weights + start
            much = None if weight is None else weight[i : i + block]
            if sides == 1:
                far = np.exp(-np.abs(raw))
                if much is None:
                    loss += float(np.sum(np.maximum(raw, 0) + np.log1p(far)) - raw[:, 0] @ truth)
                else:
                    loss += float(much @ (np.maximum(raw, 0) + np.log1p(far) - raw * truth[:, None])[:, 0])
                off = np.where(raw > 0, 1.0, far) / (1 + far)
                off[:, 0] -= truth
            else:
                top = raw.max(axis=1, keepdims=True)
                off = np.exp(raw - top)
                total = off.sum(axis=1, keepdims=True)
                own = np.arange(len(truth)), truth
                if much is None:
                    loss += float(np.sum(top + np.log(total)) - np.sum(raw[own]))
                else:
                    loss += float(much @ ((top + np.log(total))[:, 0] - raw[own]))
                off /= total
                off[own] -= 1
            if much is not None:
                off *= much[:, None]
            slope += part.T @ off
            slope_start += off.sum(axis=0)
        return loss, slope, slope_start

    def loss_and_slope(flat: np.ndarray) -> tuple[float, np.ndarray]:
        both = flat.reshape(columns + 1, sides)
        weights, start = both[:-1], both[-1]
        firsts = range(0, rows, group)
        loss, slope = 0.0, np.zeros_like(both)
        for some, of_weights, of_start in spread(lambda i: one_group(i, weights, start), firsts):
            loss += some
            slope[:-1] += of_weights
            slope[-1] += of_start
        slope /= rows
        squared = penalty * (1 - dropping)
        slope[:-1] += squared * weights
        return loss / rows + 0.5 * squared * float(np.sum(weights * weights)), slope.ravel()

    # Each weight is written as what it is above 0 minus what it is below. The size of a weight is then their sum,
    # which has a slope everywhere, and the search may stop at 0.
    size, inner = columns * sides, penalty * dropping

    def in_halves(both: np.ndarray) -> tuple[float, np.ndarray]:
        above, below, start = both[:size], both[size : 2 * size], both[2 * size :]
        loss, slope = loss_and_slope(np.concatenate([above - below, start]))
        total = loss + inner * float(above.sum() + below.sum())
        return total, np.concatenate([slope[:size] + inner, inner - slope[:size], slope[size:]])

    options = {"maxiter": max_iter, "maxls": 50, "gtol": 1e-4, "ftol": 64 * np.finfo(float).eps}
    with threadpool_limits(1), ThreadPoolExecutor(threads) as pool:
        spread = pool.map if threads > 1 and rows > group else map
        if dropping:
            ends = [(0, None)] * (2 * size) + [(None, None)] * sides
            options |= {"gtol": min(1e-4, inner / 100)}
            found = minimize(
                in_halves,
                np.zeros(2 * size + sides),
                method="L-BFGS-B",
                jac=True,
                bounds=ends,
                options=options,
            )
            flat = np.concatenate([found.x[:size] - found.x[size : 2 * size], found.x[2 * size :]])
        else:
            flat = np.zeros((columns + 1) * sides)
            found = minimize(loss_and_slope, flat, method="L-BFGS-B", jac=True, options=options)
            flat = found.x
    both = flat.reshape(columns + 1, sides)
    weights, start = both[:-1].T, both[-1]
    if sides > 1:
        start = start - start.mean()  # the same number for every class changes nothing
    elif classes == 2:
        weights, start = np.vstack([0 * weights, weights]), np.append(0.0, start)
    return weights, start, found.status == 0


def _fit_dropping(
    x: np.ndarray, y: np.ndarray, alpha: float, dropping: float, weight: np.ndarray | None = None
) -> tuple[np.ndarray, float, bool]:
    """A straight line whose penalty drops columns (elastic net; lasso when `dropping` is 1). With 0 it would be the
    ridge regression with the same alpha. The part that drops columns grows with the spread of the target, so that
    prices in cents and in euros keep the same columns."""
    from sklearn.exceptions import ConvergenceWarning
    from sklearn.linear_model import ElasticNet

    total = float(len(y)) if weight is None else float(weight.sum())
    spread = math.sqrt(_mean((y - _mean(y, weight)) ** 2, weight)) or 1.0
    size, square = alpha / total * dropping * spread, alpha / total * (1 - dropping)
    line = ElasticNet(alpha=size + square, l1_ratio=size / (size + square), max_iter=10_000)
    with warnings.catch_warnings(record=True) as said:
        warnings.simplefilter("always")
        line.fit(x.astype(np.float64, copy=False), y.astype(np.float64, copy=False), weight)
    settled = not any(issubclass(one.category, ConvergenceWarning) for one in said)
    return line.coef_.astype(float), float(line.intercept_), settled


def _about_dropped(weights: np.ndarray, names: list[str]) -> list[str]:
    """Which columns the penalty left without any weight. `weights` has a row for each class."""
    gone = [name for name, used in zip(names, (weights != 0).any(axis=0), strict=True) if not used]
    if not gone:
        return ["The penalty dropped no column. A stronger one would."]
    if len(gone) == len(names):
        return ["The penalty dropped every column, so all rows get the same answer. Use a weaker one."]
    few = ", ".join(gone[:5]) + (f" and {len(gone) - 5} more" if len(gone) > 5 else "")
    return [f"The penalty dropped {len(gone)} of {len(names)} columns: {few}."]


def _class_weights(estimator: Any) -> tuple[np.ndarray, np.ndarray]:
    weights, start = estimator.coef_.astype(float), estimator.intercept_.astype(float)
    if len(weights) == 1:  # scikit-learn keeps one row for two classes: the second against the first
        return np.vstack([0 * weights, weights]), np.append(0.0, start)
    return weights, start


FOREST_PARTS = 8  # groups of trees that can grow side by side. Another number gives other forests.


def _fit_random_forest(
    params, classify, x, y, categorical, seed, threads, classes, weight=None, uneven=False, ways=None
):
    """A random forest grown by LightGBM. Each tree sees its own rows, each split its own columns.

    One tree on many threads mostly waits. So the trees grow in a fixed number of groups with one thread each,
    as many at a time as there are threads. The groups, and with them the forest, are the same on every computer.

    For a chance, the trees average zeros and ones: the share of each leaf, as in a classic forest. With
    three or more classes, each class gets a forest.
    """
    lgb = lightgbm()

    leaf = int(params["min_child_samples"])
    settings = {
        "objective": "regression",
        "boosting": "rf",
        "bagging_fraction": float(params["subsample"]),
        "bagging_freq": 1,
        # A split may not go against a direction. If it saw only some columns, many would find nothing they may use.
        "feature_fraction_bynode": 1.0 if any(ways or ()) else float(params["colsample_bynode"]),
        "max_depth": int(params["max_depth"]),
        "num_leaves": max(2, min(1023, len(y) // leaf)),
        "min_child_samples": leaf,
        # Where a survey asked few people, a leaf of five rows can be five people out of a hundred thousand. So a leaf
        # must also stand for as many cases as five average rows.
        **({"min_sum_hessian_in_leaf": float(leaf)} if uneven else {}),
        # LightGBM is careful with labels, because boosting comes back to a column a hundred times: it wants 100 rows on
        # a side. In a forest each tree is on its own, and in a small table it would hardly ever use the labels.
        "cat_l2": 0.0,
        "min_data_per_group": leaf,
        "cat_smooth": 2.0,  # still a little, against labels that a few rows have
        **({"extra_trees": True} if params["extra_trees"] == "yes" else {}),
        **({"monotone_constraints": ways} if ways else {}),
        "num_threads": 1,
        "deterministic": True,
        "force_col_wise": True,
        "histogram_pool_size": 256,  # megabytes for each group of trees that grows at the same time
        "verbosity": -1,
    }
    trees, texts, boosters, gain = int(params["n_estimators"]), [], [], np.zeros(x.shape[1])
    targets = [(y == c).astype(np.float64) for c in range(classes)] if classes > 1 else [y]
    # LightGBM gives a tree without a split the value 0. The target is centred, so that 0 is the average.
    centers = [float(t.mean() if weight is None else np.average(t, weights=weight)) for t in targets]
    data = lgb.Dataset(
        x,
        targets[0],
        weight=weight,
        categorical_feature=categorical or "auto",
        params={"verbosity": -1, "min_data_in_leaf": leaf, "num_threads": threads},
        free_raw_data=False,
    ).construct()
    data.params.pop("num_threads")  # it would go before the one of the trees
    counts = [len(part) for part in np.array_split(np.arange(trees), FOREST_PARTS) if len(part)]
    seeds = np.random.SeedSequence(seed).generate_state(len(counts)) >> 1

    def grow(count: int, own: int) -> str:
        booster = lgb.Booster({**settings, "seed": int(own)}, data)
        for _ in range(count):
            booster.update()
        return booster.model_to_string()

    with ThreadPoolExecutor(min(threads, len(counts))) as pool:
        for target, center in zip(targets, centers, strict=True):
            data.set_label(target - center)
            text = _one_forest(list(pool.map(grow, counts, seeds)))
            booster = lgb.Booster(model_str=text)
            texts.append(text)
            boosters.append(booster)
            gain += booster.feature_importance("gain")
    _keep_boosters((tuple(texts), x.shape[1], classes, "random_forest"), boosters)
    return {
        "kind": "random_forest",
        "texts": texts,
        "trees": trees,
        "center": centers,
        "prior": centers if classify else None,
        "gain": gain.tolist(),
        "notes": [],
    }


def _one_forest(texts: list[str]) -> str:
    """One LightGBM model with the trees of all these, which were grown from the same table."""
    trees: list[str] = []
    for text in texts:
        at = text.index("\nTree=") + 1
        for size in re.search(r"^tree_sizes=(.*)$", text[:at], re.M)[1].split():
            _, rest = text[at : at + int(size)].split("\n", 1)
            trees.append(f"Tree={len(trees)}\n{rest}")
            at += int(size)
    first = texts[0]
    header = first[: first.index("\nTree=") + 1]
    sizes = " ".join(str(len(tree)) for tree in trees)
    header = re.sub(r"^tree_sizes=.*$", f"tree_sizes={sizes}", header, flags=re.M)
    settings = first[first.index("\nparameters:") :]
    return f"{header}{''.join(trees)}end of trees\n{settings}"


def _middle(y: np.ndarray) -> tuple[float, float]:
    return float(np.mean(y)), float(np.std(y)) or 1.0


def _fit_svm(params, classify, x, y, seed, classes, inner, weight=None, fair=False, rows=None, odds=None):
    """A support vector machine: one score per class, or one for two classes and for numbers.

    An SVM gives no chances, so scores become chances with a logistic curve (Platt). The curve is learned
    from rows that the SVM had not seen, because its scores are too sure on its own training rows. With `fair`,
    each of them counts by its own weight there (`rows`), so the chances are real shares although the outcomes were
    weighted.
    """
    from sklearn.linear_model import LogisticRegression
    from sklearn.svm import SVC, SVR, LinearSVC, LinearSVR

    curved, cost = params["kernel"] == "rbf", float(params["C"])
    if curved and len(y) > SVM_ROWS:
        raise PipelineError(
            f"An SVM with the rbf kernel is too slow for {len(y):,} training rows; the limit is {SVM_ROWS:,}. "
            "Use the linear kernel, or another model.",
            "too_large",
        )
    wide = float(x.var()) * x.shape[1]
    gamma = float(params["gamma"]) if params["gamma"] != "scale" else 1 / wide if wide > 0 else 1.0
    center, spread = (0.0, 1.0) if classify else _middle(y)
    targets = [(y == c).astype(float) for c in range(classes)] if classes > 1 else [(y - center) / spread]
    slow = False

    def fit(rows: Any, target: np.ndarray) -> Any:
        nonlocal slow
        if curved:
            kind = SVC if classify else SVR
            machine = kind(C=cost, gamma=gamma, cache_size=500)
        elif classify:
            machine = LinearSVC(C=cost, dual=False, max_iter=5000)
        else:
            machine = LinearSVR(
                C=cost, epsilon=0.1, dual=False, loss="squared_epsilon_insensitive", max_iter=5000
            )
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            machine.fit(x[rows], target[rows], None if weight is None else weight[rows])
        slow |= any("converge" in str(w.message) for w in caught)
        return machine

    machines = [fit(slice(None), t) for t in targets]
    if curved:
        used = np.unique(np.concatenate([m.support_ for m in machines]))
        weights = np.zeros((len(machines), len(used)))
        for row, m in zip(weights, machines, strict=True):
            row[np.searchsorted(used, m.support_)] = m.dual_coef_[0]
    else:
        weights = np.array([np.ravel(m.coef_) for m in machines])
    start = np.array([float(np.ravel(m.intercept_)[0]) for m in machines])
    link = "identity"
    if not classify:
        weights, start = weights * spread, start * spread + center
    else:
        scores, truth, much, counted = [], [], [], rows if fair else weight
        if (
            odds is not None and not fair
        ):  # chances as the machine learned them, also when its rows were made up
            counted = odds[0][y.astype(int)] * (1.0 if rows is None else rows)
        for learn, check in inner(3):
            if all(len(np.unique(t[learn])) == 2 for t in targets):
                scores.append(np.column_stack([fit(learn, t).decision_function(x[check]) for t in targets]))
                truth.append(y[check])
                much.append(None if counted is None else counted[check])
        if not truth or len(np.unique(np.concatenate(truth))) < 2:
            raise PipelineError(
                "There are too few rows of some class to turn the scores of the SVM into chances. "
                "Use another model, or fewer folds.",
                "too_few_rows",
            )
        much = None if counted is None else np.concatenate(much)
        curve = LogisticRegression(max_iter=1000).fit(np.vstack(scores), np.concatenate(truth), much)
        if classes == 1:
            slope, shift, link = curve.coef_, curve.intercept_, "logit"
        else:
            slope, shift, link = np.zeros((classes, classes)), np.zeros(classes), "softmax"
            found, (some, other) = curve.classes_.astype(int), _class_weights(curve)
            slope[found], shift[:] = some, other.min() - 10  # a class never checked stays very unlikely
            shift[found] = other
        start, weights = slope @ start + shift, slope @ weights
    model = {"kind": "kernel", "link": link, "notes": []} if curved else {"kind": "linear", "link": link}
    if curved:
        model |= {"gamma": gamma, "vectors": x[used].tolist()}
    model |= {"notes": ["Did not fully converge. Lower C, or scale the numbers."] if slow else []}
    if classes == 1:
        return {**model, "coef": weights[0].tolist(), "intercept": float(start[0])}
    return {**model, "coef": weights.tolist(), "intercept": start.tolist()}


def _fit_network(params, classify, x, y, seed, classes, inner, weight=None, rows=None, odds=None):
    """A neural network for tables (a multilayer perceptron).

    It first learns with some training rows left out, and watches the error on those. The number of rounds
    with the lowest error is then used to learn from all training rows. The left-out rows follow the
    split: whole groups, or the latest rows.
    """
    from sklearn.neural_network import MLPClassifier, MLPRegressor

    center, spread = (0.0, 1.0) if classify else _middle(y)
    target = y.astype(int) if classify else (y - center) / spread
    labels = np.arange(max(classes, 2))
    rounds, patience = int(params["max_epochs"]), 15

    own = rows

    def start(rows: int) -> Any:
        return (MLPClassifier if classify else MLPRegressor)(
            hidden_layer_sizes=(int(params["units"]),) * int(params["layers"]),
            alpha=float(params["alpha"]),
            learning_rate_init=float(params["learning_rate"]),
            batch_size=min(rows, max(32, min(1024, rows // 50))),
            random_state=np.random.RandomState(seed % 2**32),
        )

    def step(net: Any, rows: Any) -> None:
        more = {"classes": labels} if classify else {}
        if weight is not None:
            more["sample_weight"] = weight[rows]
        net.partial_fit(x[rows], target[rows], **more)

    def error(net: Any, rows: np.ndarray) -> float:
        if odds is not None:
            much = None if own is None else own[rows]
            return _real_loss(net.predict_proba(x[rows]), y[rows], odds[0], much)
        much = None if weight is None else weight[rows]
        if not classify:
            return _mean((net.predict(x[rows]) - target[rows]) ** 2, much)
        chance = net.predict_proba(x[rows])[np.arange(len(target[rows])), target[rows]]
        return -_mean(np.log(np.clip(chance, 1e-15, 1.0)), much)

    learn, check = inner(5)[-1]
    real = learn if odds is None else _real_rows(learn, len(y), odds[1])
    net, curve = start(len(target[learn])), {"training": [], "validation": []}
    for done in range(1, rounds + 1):
        step(net, learn)
        curve["training"].append(error(net, real))
        curve["validation"].append(error(net, check))
        if done - 1 - int(np.argmin(curve["validation"])) >= patience:
            break
    best = int(np.argmin(curve["validation"])) + 1
    curve |= {"best": best, "error": "log_loss" if classify else "squared_error"}
    net = start(len(y))
    for _ in range(best):
        step(net, slice(None))
    layers = [
        {"weights": w.copy(), "start": b.copy()} for w, b in zip(net.coefs_, net.intercepts_, strict=True)
    ]
    if not classify:
        layers[-1] = {
            "weights": layers[-1]["weights"] * spread,
            "start": layers[-1]["start"] * spread + center,
        }
    if not all(np.isfinite(part).all() for layer in layers for part in layer.values()):
        raise PipelineError("The neural network did not settle. Lower learning_rate, or scale the numbers.")
    link = "softmax" if classes > 1 else "logit" if classify else "identity"
    if classes == 2:  # two of the classes were seen: one output, the second against the first
        weights, begin = layers[-1]["weights"], layers[-1]["start"]
        layers[-1] = {"weights": np.hstack([0 * weights, weights]), "start": np.append(0.0, begin)}
    return {
        "kind": "network",
        "link": link,
        "layers": [{k: v.tolist() for k, v in layer.items()} for layer in layers],
        "learning": curve,
        "notes": ["The error was still falling at the last round. Raise max_epochs."]
        if best == rounds
        else [],
    }


def probe_cuda() -> str | None:
    """None when a tiny real fit ran on the GPU, otherwise the reason it did not.

    XGBoost trains on the CPU with only a warning when CUDA is requested but absent, so the device is read
    back from the fitted booster instead of trusting the request.
    """
    try:
        xgb = xgboost()
    except PipelineError as error:
        return str(error)
    if not xgb.build_info().get("USE_CUDA"):
        return "This XGBoost build has no CUDA support."
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            data = xgb.DMatrix(np.arange(20.0).reshape(10, 2), np.arange(10.0))
            booster = xgb.train({"device": "cuda", "verbosity": 0}, data, 1)
    except xgb.core.XGBoostError as error:
        return f"GPU test fit failed: {str(error).splitlines()[0][:200]}"
    return None if _xgb_device(booster).startswith("cuda") else "No usable NVIDIA GPU was found."


def _xgb_device(booster: Any) -> str:
    return json.loads(booster.save_config())["learner"]["generic_param"]["device"]


def _fit_xgboost(
    params,
    objective,
    x,
    y,
    categorical,
    seed,
    threads,
    weight=None,
    goal=None,
    inner=None,
    classify=False,
    own=None,
    odds=None,
):
    xgb = xgboost()
    requested, reason = str(params["device"]), None
    if requested not in ("cpu", "auto", "cuda"):
        raise PipelineError("device must be cpu, auto or cuda.")
    if requested == "auto" and len(x) < CARD_ROWS:
        reason = f"With fewer than {CARD_ROWS:,} rows to learn from, the CPU is faster."
    elif requested != "cpu":
        reason = probe_cuda()
        if reason and requested == "cuda":
            raise PipelineError(f"GPU training was required but is not possible. {reason}", "gpu_unavailable")
    device = "cpu" if requested == "cpu" or reason else "cuda"
    settings = {
        **objective,
        "eta": float(params["learning_rate"]),
        "max_depth": int(params["max_depth"]),
        "subsample": float(params["subsample"]),
        "colsample_bytree": float(params["colsample_bytree"]),
        "lambda": float(params["reg_lambda"]),
        "alpha": float(params["reg_alpha"]),
        "min_child_weight": float(params["min_child_weight"]),
        "gamma": float(params["min_split_loss"]),
        "max_leaves": int(params["max_leaves"]),
        "tree_method": "hist",
        "device": device,
        "seed": seed,
        "nthread": threads,
        "verbosity": 0,
    }
    kinds = ["c" if i in categorical else "q" for i in range(x.shape[1])]
    names = [f"f{i}" for i in range(x.shape[1])]
    options = {"feature_names": names, "feature_types": kinds, "enable_categorical": True}

    def table(rows: Any = slice(None)) -> Any:
        much = None if weight is None else weight[rows]
        return xgb.DMatrix(x[rows], y[rows], weight=much, nthread=threads, **options)

    def train(data: Any, rounds: int, **more: Any) -> Any:
        nonlocal reason
        try:
            return xgb.train(
                {**settings, "device": device if reason is None else "cpu"}, data, rounds, obj=goal, **more
            )
        except xgb.core.XGBoostError as error:
            said = str(error).splitlines()[0][:200]
            if device == "cpu" or reason is not None or requested == "cuda":
                raise PipelineError(f"XGBoost: {said}", "training") from error
            reason = f"The GPU stopped: {said}"  # often too little memory
            raise _CardStoppedError from error

    def grow(learn: np.ndarray, check: np.ndarray, growth: _Growth) -> None:
        class Watch(xgb.callback.TrainingCallback):
            def after_iteration(self, model: Any, epoch: int, evals_log: dict) -> bool:
                errors = {name: list(found.values())[-1][-1] for name, found in evals_log.items()}
                return growth.enough(errors["learn"], errors["check"])

        data, left_out = table(learn), table(check)
        sets: list = [(data, "learn"), (left_out, "check")]
        how: dict[str, Any] = {}
        if odds is not None:
            real = _real_rows(learn, len(y), odds[1])

            def fairly(said: np.ndarray, of: Any) -> tuple[str, float]:
                at = check if of is left_out else real
                return "loss", _real_loss(
                    said[: len(y[at])], y[at], odds[0], None if own is None else own[at]
                )

            how["custom_metric"] = fairly
        train(data, growth.most, evals=sets, verbose_eval=False, callbacks=[Watch()], **how)

    def whole() -> tuple[Any, dict]:
        rounds, grown = _trees(params, y if classify else None, inner, grow)
        return train(table(), rounds), grown

    try:
        booster, grown = whole()
    except _CardStoppedError:  # once more from the start, on the processor
        booster, grown = whole()
    actual = _xgb_device(booster)
    if device == "cuda" and reason is None and not actual.startswith("cuda"):
        reason = "XGBoost did not use it for this fit."
        if requested == "cuda":
            raise PipelineError(f"GPU training was required but did not happen. {reason}", "gpu_unavailable")
    score = booster.get_score(importance_type="total_gain")
    return {
        "kind": "xgboost",
        "text": booster.save_raw("json").decode(),
        "gain": [float(score.get(n, 0.0)) for n in names],
        "feature_types": kinds,
        "device": {"requested": requested, "actual": actual, "reason": reason},
        **grown,
        "notes": grown.get("notes", [])
        + ([f"Trained on the CPU instead of the GPU. {reason}"] if reason else []),
    }


def _fit_catboost(
    params: dict,
    task: str,
    goal: str,
    x: np.ndarray,
    y: np.ndarray,
    categorical: list[int],
    seed: int,
    threads: int,
    classes: int = 1,
    weight: np.ndarray | None = None,
    inner: Any = None,
    rows: np.ndarray | None = None,
    odds: tuple[np.ndarray, int] | None = None,
    ways: list[int] | None = None,
) -> dict:
    """Trees of CatBoost. It turns a label into the average outcome of the rows that came before in a random order, so
    a label with many different values tells no row its own answer.

    `goal` is squared for outcomes. The rest is as in `fit_model`."""
    cat = catboost()
    classify, leaves = task == "classification", {}
    kinds = ["c" if i in categorical else "q" for i in range(x.shape[1])]
    share, level = float(params["subsample"]), 0.0
    if classify:
        aim = "MultiClass" if classes > 1 else "Logloss"
    elif goal == "quantile":
        aim = f"Quantile:alpha={float(params['quantile'])}"
    else:
        aim = _CAT_GOALS[goal]
        # On made-up tables CatBoost's own ways to set the leaves were clearly worse for these two goals.
        if goal == "percentage":
            leaves = {"leaf_estimation_method": "Gradient"}
        if goal == "poisson":
            leaves = {"leaf_estimation_method": "Newton", "leaf_estimation_iterations": 1}
        if goal in LOG_OBJECTIVES:  # these begin at 1, which is far away from an answer in the millions
            middle = _mean(y, weight)
            y, level = y / middle, math.log(middle)
    settings = {
        "loss_function": aim,
        **({"classes_count": classes} if classes > 1 else {}),
        **({"boost_from_average": True} if aim == "Logloss" else {}),
        **leaves,
        "learning_rate": float(params["learning_rate"]),
        "depth": int(params["max_depth"]),
        "bootstrap_type": "Bernoulli" if share < 1 else "No",
        **({"subsample": share} if share < 1 else {}),
        "rsm": float(params["colsample_bytree"]),
        "l2_leaf_reg": float(params["reg_lambda"]),
        **({"monotone_constraints": [ways[i] for i in _cat_order(kinds)]} if ways else {}),
        "random_seed": seed,
        "thread_count": threads,
        "logging_level": "Silent",
        "allow_writing_files": False,
    }

    def table(at: Any = slice(None), much: np.ndarray | None = weight) -> Any:
        return cat_table(kinds, x[at], y[at], None if much is None else much[at], threads)

    def train(at: Any, rounds: int, **more: Any) -> Any:
        some, truth = x[at], y[at]
        if not np.any(some != some[:1]) or np.all(truth == truth[0]):
            raise _NothingToLearnError
        extra, booster = more.pop("extra", {}), None
        try:
            with warnings.catch_warnings():
                warnings.filterwarnings("ignore", "Failed to import numba")  # our own score works without it
                booster = cat.CatBoost({**settings, "iterations": rounds, **extra}).fit(table(at), **more)
        except cat.CatBoostError as error:
            said = str(error).splitlines()[0].partition(": ")[2] or str(error)
            if "constant or ignored" in said:
                raise _NothingToLearnError from error
            raise PipelineError(f"CatBoost: {said[:200]}", "training") from error
        return booster

    def grow(learn: np.ndarray, check: np.ndarray, growth: _Growth) -> None:
        class Watch:
            def after_iteration(self, info: Any) -> bool:
                last = [list(info.metrics[of].values())[-1][-1] for of in sets]
                return not growth.enough(*last)

        if odds is None:
            sets = ("learn", "validation")
            train(learn, growth.most, eval_set=table(check), callbacks=[Watch()], use_best_model=False)
            return

        class Fairly:
            """The loss on real rows, see `_real_loss`. CatBoost asks it for whole tables, in any order of rows."""

            def is_max_optimal(self) -> bool:
                return False

            def get_final_error(self, error: float, weight: float) -> float:
                return error / (weight or 1.0)

            def evaluate(self, answers: Any, truth: Any, weight: Any) -> tuple[float, float]:
                raw = np.column_stack([np.asarray(one) for one in answers])
                chances = _linked(raw, "softmax") if classes > 1 else _linked(raw, "logit")[:, 0]
                much = np.ones(len(raw)) if weight is None else np.asarray(weight, dtype=np.float64)
                total = float(much.sum())
                return _real_loss(chances, np.asarray(truth), odds[0], much) * total, total

        real, sets = _real_rows(learn, len(y), odds[1]), ("validation_0", "validation_1")
        both = [table(at, rows) for at in (real, check)]
        extra = {"eval_metric": Fairly()}
        train(learn, growth.most, eval_set=both, callbacks=[Watch()], use_best_model=False, extra=extra)

    try:
        trees, grown = _trees(params, y if classify else None, inner, grow)
        booster = train(slice(None), trees)
    except _NothingToLearnError:  # as without any column
        nothing, real = np.empty((len(x), 0)), y * math.exp(level)
        plain = fit_model("baseline", task, {}, nothing, real, [], seed, threads, classes, rows=rows)
        zeros = [0.0] * x.shape[1]
        plain["coef"] = [zeros for _ in range(classes)] if classes > 1 else zeros
        return {
            **plain,
            "notes": ["Every row gets the same answer: there is nothing here to tell rows apart."],
        }
    with tempfile.TemporaryDirectory(prefix="ithax-") as place:
        path = Path(place) / "model.json"
        booster.save_model(str(path), format="json", pool=table())
        model = json.loads(path.read_text(encoding="utf-8"))
    kept = {part: model[part] for part in _CAT_PARTS if part in model}  # without times and names of folders
    if words := kept["features_info"].get(
        "cat_features_hash"
    ):  # with several threads their order is left to chance
        words.sort(key=lambda one: (one["hash"], one["value"]))
    if level:
        kept["scale_and_bias"][1][0] += level
    text = json.dumps(kept, sort_keys=True, separators=(",", ":"))
    booster = _read_catboost(text, classes)  # it answers as stored
    _keep_boosters(((text,), x.shape[1], classes, "catboost"), [booster])
    gain = np.zeros(x.shape[1])
    gain[_cat_order(kinds)] = booster.get_feature_importance(type="PredictionValuesChange")
    return {
        "kind": "catboost",
        "link": "softmax"
        if classes > 1
        else "logit"
        if classify
        else "log"
        if goal in LOG_OBJECTIVES
        else "identity",
        "text": text,
        "gain": gain.tolist(),
        "feature_types": kinds,
        **grown,
        "notes": grown.get("notes", []),
    }


def _cat_order(kinds: list[str]) -> list[int]:
    """The places of the columns as CatBoost counts them: numbers first, then labels."""
    return [i for kind in "qc" for i, own in enumerate(kinds) if own == kind]


def cat_table(
    kinds: list[str], x: np.ndarray, y: Any = None, weight: Any = None, threads: int | None = None
) -> Any:
    """Rows in the form that CatBoost reads. `kinds` says which columns hold the codes of labels."""
    cat, rows = catboost(), len(x)
    numbers, labels = ([i for i, own in enumerate(kinds) if own == kind] for kind in "qc")
    with np.errstate(over="ignore"):
        plain = np.ascontiguousarray(x[:, numbers], dtype=np.float32) if numbers else None
    coded = None
    if labels:
        codes = x[:, labels].astype(np.int64)
        names = np.array([str(i).encode() for i in range(int(codes.max(initial=0)) + 1)], dtype=object)
        coded = names[codes].reshape(rows, len(labels))
    data = cat.FeaturesData(num_feature_data=plain, cat_feature_data=coded)
    return cat.Pool(data, label=y, weight=weight, thread_count=threads or asking_threads())


# Read and checked models, by their text. Those that were trained here are put in directly: the check is for text
# that comes from a file.
_BOOSTERS: dict[tuple, list[Any]] = {}
_FOREST_TURN = threading.Lock()
_LGB_HEADER = {
    *("version", "num_class", "num_tree_per_iteration", "label_index", "max_feature_idx", "objective"),
    *("feature_names", "monotone_constraints", "feature_infos", "tree_sizes"),
}
_LGB_NODES = {  # one value per split
    *("split_feature", "split_gain", "threshold", "decision_type", "left_child", "right_child"),
    *("internal_value", "internal_weight", "internal_count"),
}
_LGB_LEAVES = {"leaf_value", "leaf_weight", "leaf_count"}  # one value per leaf
_DEEPEST = 1000  # splits below each other, also the highest `max_depth` that can be set here
_LGB_OTHER = {"Tree", "num_leaves", "num_cat", "cat_boundaries", "cat_threshold", "is_linear", "shrinkage"}


def _lgb_fields(block: str, allowed: set[str]) -> dict[str, str]:
    fields: dict[str, str] = {}
    for line in block.rstrip("\n").split("\n"):  # LightGBM stops at an empty line, so none may be inside
        key, equals, value = line.partition("=")
        if not equals or key not in allowed or key in fields:
            raise ValueError(f"unexpected line {line[:40]!r}")
        fields[key] = value
    return fields


_NUMBER = r"-?(?:[0-9]+(?:\.[0-9]+)?(?:e[-+]?[0-9]{1,3})?|inf|nan)"


def _lgb_numbers(text: str, count: int) -> np.ndarray:
    if not re.fullmatch(rf"{_NUMBER}( {_NUMBER})*", text) or text.count(" ") != count - 1:
        raise ValueError("a list has the wrong length or a value that is not a number")
    return np.array(text.split(" "), dtype=np.float64)


def _lgb_whole(text: str) -> np.ndarray:
    if not re.fullmatch(r"(-?[0-9]{1,18}( -?[0-9]{1,18})*)?", text):
        raise ValueError("a whole number is not valid")
    return np.array(text.split(), dtype=np.int64)


def _lgb_tree(block: str, number: int, features: int) -> None:
    tree = _lgb_fields(block, _LGB_NODES | _LGB_LEAVES | _LGB_OTHER)
    leaves, cats = (int(_lgb_whole(tree[k])[0]) for k in ("num_leaves", "num_cat"))
    if tree["Tree"] != str(number) or tree.get("is_linear", "0") != "0" or not 0 <= cats < leaves:
        raise ValueError("a tree has an unknown form")
    _lgb_numbers(tree["shrinkage"], 1)
    if leaves == 1:  # no split: LightGBM reads only the value of the leaf
        _lgb_numbers(tree["leaf_value"], 1)
        return
    for keys, count in ((_LGB_NODES, leaves - 1), (_LGB_LEAVES, leaves)):
        for key in keys:
            _lgb_numbers(tree[key], count)
    children = np.concatenate([_lgb_whole(tree["left_child"]), _lgb_whole(tree["right_child"])])
    # Every node below the first has exactly one parent, so following the children always ends at a leaf.
    if not np.array_equal(np.sort(children), np.r_[-leaves:0, 1 : leaves - 1]):
        raise ValueError("a split points to a node that does not exist")
    # For SHAP values LightGBM calls itself once per level, so a very deep tree would end the whole process.
    if leaves - 1 > _DEEPEST:
        below, level = children.reshape(2, -1), np.zeros(1, dtype=np.int64)
        for _ in range(_DEEPEST):
            level = below[:, level].ravel()
            level = level[level > 0]
        if len(level):
            raise ValueError(f"a tree has more than {_DEEPEST} splits below each other")
    used, kinds = _lgb_whole(tree["split_feature"]), _lgb_whole(tree["decision_type"])
    if used.min() < 0 or used.max() >= features or kinds.min() < 0 or kinds.max() > 15:
        raise ValueError("a split uses a column that does not exist")
    limits = _lgb_numbers(tree["threshold"], leaves - 1)[(kinds & 1) == 1]
    if not np.isin(limits, np.arange(cats)).all():
        raise ValueError("a split uses labels that do not exist")
    if cats:
        bounds, words = _lgb_whole(tree["cat_boundaries"]), _lgb_whole(tree["cat_threshold"])
        whole = len(bounds) == cats + 1 and bounds[0] == 0 and bounds[-1] == len(words)
        if not whole or (np.diff(bounds) < 1).any() or words.min() < 0 or words.max() >= 2**32:
            raise ValueError("a list of labels is not valid")


def check_lightgbm_text(text: str, features: int, classes: int = 1, forest: bool = False) -> None:
    """Refuse a damaged or crafted model before LightGBM reads it.

    LightGBM (up to 4.7.0, CVE-2026-92786) believes the positions written in a model file, so a crafted
    file can make it touch memory outside its lists. The walk over `tree_sizes` below is the one LightGBM
    does itself, so both read the same trees.
    """
    try:
        if not text.isascii() or "\0" in text or "\r" in text:
            raise ValueError("unexpected characters")
        at = text.index("\nTree=") + 1
        kind, _, lines = text[:at].partition("\n")
        if forest:  # this line without a value tells LightGBM to average the trees
            before, average, after = lines.partition("\naverage_output\n")
            if not average:
                raise ValueError("this is not a forest")
            lines = f"{before}\n{after}"
        header = _lgb_fields(lines, _LGB_HEADER)
        fits = all(header[k] == str(classes) for k in ("num_class", "num_tree_per_iteration"))
        names = header["feature_names"].split(" ")
        if kind != "tree" or not fits or header["max_feature_idx"] != str(features - 1):
            raise ValueError("the header does not fit this pipeline")
        column = rf"none|\[{_NUMBER}:{_NUMBER}\]|-?[0-9]+(?::-?[0-9]+)*"
        infos = header["feature_infos"].split(" ")
        if len(names) != features or len(infos) != features:
            raise ValueError("the header does not fit this pipeline")
        if not all(re.fullmatch(column, info) for info in infos):
            raise ValueError("a column range is not valid")
        objectives = {"binary sigmoid:1", *_LGB_GOALS.values()}
        if classes > 1:
            objectives = {f"multiclass num_class:{classes}"}
        # Trees for survival learn from our own slopes, and then LightGBM writes no objective.
        if "objective" in header and header["objective"] not in objectives:
            raise ValueError("unknown objective")
        sizes = _lgb_whole(header["tree_sizes"]).tolist()
        if len(sizes) % classes:
            raise ValueError("some classes have fewer trees than others")
        for number, size in enumerate(sizes):
            block = text[at : at + size]
            if size < 1 or not block.startswith("Tree=") or not block.endswith("\n"):
                raise ValueError("the trees are not where the header says")
            _lgb_tree(block, number, features)
            at += size
        if not text.startswith("end of trees\n", at) or "Tree=" in text[at:]:
            raise ValueError("the trees are not where the header says")
    except (ValueError, KeyError, IndexError, OverflowError) as error:
        raise PipelineError(f"The LightGBM model is damaged or was changed: {error}.", "integrity") from error


def lightgbm() -> Any:
    """The LightGBM package. It comes with the app, but it needs a file of the system that a new computer may lack."""
    try:
        import lightgbm
    except OSError as error:
        raise PipelineError(_no_openmp("Boosted trees and forests need"), "usage") from error
    return lightgbm


_XGB_LISTS = {  # one value per node
    *("left_children", "right_children", "parents", "split_indices", "split_type", "default_left"),
    *("split_conditions", "base_weights", "loss_changes", "sum_hessian"),
}
_XGB_LABELS = ("categories_nodes", "categories_segments", "categories_sizes", "categories")


def _xgb_list(values: Any, count: int | None, kinds: str = "i") -> np.ndarray:
    found = np.asarray(values)
    if not isinstance(values, list) or found.ndim != 1 or (values and found.dtype.kind not in kinds):
        raise ValueError("a list has a value of the wrong kind")
    if count is not None and len(found) != count:
        raise ValueError("a list has the wrong length")
    return found if values else np.zeros(0, dtype=np.int64)


def _xgb_tree(tree: dict, number: int, kinds: np.ndarray) -> int:
    """Refuse a tree that points to something that is not there. Gives the bytes that its labels take in XGBoost."""
    about, count = tree["tree_param"], len(tree["left_children"])
    if set(tree) != {"id", "tree_param", *_XGB_LISTS, *_XGB_LABELS} or tree["id"] != number or not count:
        raise ValueError("a tree has an unknown form")
    fits = about["num_nodes"] == str(count) and about["num_feature"] == str(len(kinds))
    if not fits or about["num_deleted"] != "0" or about["size_leaf_vector"] not in ("0", "1"):
        raise ValueError("a tree has an unknown form")
    numbers = {"split_conditions", "base_weights", "loss_changes", "sum_hessian"}
    lists = {k: _xgb_list(tree[k], count, "if" if k in numbers else "i") for k in _XGB_LISTS}
    left, right = lists["left_children"], lists["right_children"]
    splits = np.flatnonzero(left != -1)
    children = np.concatenate([left[splits], right[splits]])
    # Every node below the first has exactly one parent, so following the children always ends at a leaf.
    if (right[left == -1] != -1).any() or not np.array_equal(np.sort(children), np.arange(1, count)):
        raise ValueError("a split points to a node that does not exist")
    if (lists["parents"][children] != np.concatenate([splits, splits])).any():
        raise ValueError("a node has another parent than the split above it")
    level = np.zeros(1, dtype=np.int64)
    for _ in range(_DEEPEST + 1):
        level = level[left[level] != -1]
        level = np.concatenate([left[level], right[level]])
        if not len(level):
            break
    else:
        raise ValueError(f"a tree has more than {_DEEPEST} splits below each other")
    used = lists["split_indices"][splits]
    if (used < 0).any() or (used >= len(kinds)).any():
        raise ValueError("a split uses a column that does not exist")
    by_label = np.flatnonzero(lists["split_type"])
    nodes, starts, sizes, labels = (_xgb_list(tree[k], None) for k in _XGB_LABELS)
    asks = np.isin(by_label, splits).all() and (kinds[lists["split_indices"][by_label]] == "c").all()
    if not asks or (lists["split_type"][by_label] != 1).any() or not np.array_equal(nodes, by_label):
        raise ValueError("a split uses labels that do not exist")
    ends = np.cumsum(sizes)
    whole = len(starts) == len(sizes) == len(nodes) and (sizes > 0).all() and (sizes <= len(labels)).all()
    if not whole or not np.array_equal(starts, ends - sizes) or len(labels) != (ends[-1] if len(ends) else 0):
        raise ValueError("a list of labels is not valid")
    if (labels < 0).any() or (labels >= 2**24).any():
        raise ValueError("a list of labels is not valid")
    return int(np.maximum.reduceat(labels, starts).sum()) // 8 if len(starts) else 0


def check_xgboost_text(text: str, kinds: list[str], classes: int = 1) -> None:
    """Refuse a damaged or crafted model before XGBoost reads it.

    XGBoost (seen up to 3.5.0) believes the positions in a model file, too: a changed one made Python stop at once, or
    never answer."""

    def once(pairs: list[tuple[str, Any]]) -> dict:  # of two parts with one name, XGBoost may take the other
        if len(found := dict(pairs)) != len(pairs):
            raise ValueError("a part is there twice")
        return found

    try:
        if not text.isascii() or not text.startswith('{"learner":'):  # else XGBoost expects another form
            raise ValueError("unknown form")
        model = json.loads(text, object_pairs_hook=once)
        learner, version = model["learner"], _xgb_list(model["version"], 3)
        booster, about, goal = (learner[k] for k in ("gradient_booster", "learner_model_param", "objective"))
        if set(model) != {"learner", "version"} or not 3 <= version[0] < 100 or booster["name"] != "gbtree":
            raise ValueError("unknown form")
        columns, each = len(kinds), "0" if classes == 1 else str(classes)
        if (
            not set(kinds) <= {"q", "c"}
            or learner["feature_types"] != kinds
            or learner["feature_names"] != [f"f{i}" for i in range(columns)]
        ):
            raise ValueError("the columns do not fit this pipeline")
        if (about["num_feature"], about["num_class"], about["num_target"]) != (str(columns), each, "1"):
            raise ValueError("the answers do not fit this pipeline")
        start = re.fullmatch(r"\[(.*)\]|([^\[\],]*)", about["base_score"])
        if not start or len((start[1] or "").split(",")) not in (1, classes):
            raise ValueError("the answers do not fit this pipeline")
        goals = {"multi:softprob"} if classes > 1 else {"binary:logistic", *_XGB_GOALS.values()}
        if goal["name"] not in goals:
            raise ValueError("unknown objective")
        if classes > 1 and goal["softmax_multiclass_param"] != {"num_class": each}:
            raise ValueError("the answers do not fit this pipeline")
        if goal["name"] == "reg:quantileerror" and "," in goal["quantile_loss_param"]["quantile_alpha"]:
            raise ValueError("the answers do not fit this pipeline")
        forest = booster["model"]
        trees, held = forest["trees"], forest["gbtree_model_param"]
        if held != {"num_parallel_tree": "1", "num_trees": str(len(trees))} or len(trees) % classes:
            raise ValueError("some classes have fewer trees than others")
        turns, of = _xgb_list(forest["iteration_indptr"], None), _xgb_list(forest["tree_info"], len(trees))
        if not np.array_equal(turns, np.arange(0, len(trees) + 1, classes)):
            raise ValueError("the trees are not where the header says")
        if not np.array_equal(of, np.arange(len(trees)) % classes):
            raise ValueError("the trees are not where the header says")
        if any((forest.get("cats") or {}).values()):  # names of labels, which the app keeps itself
            raise ValueError("unknown parts")
        wanted = np.array(kinds)
        if sum(_xgb_tree(tree, number, wanted) for number, tree in enumerate(trees)) > 2**30:
            raise ValueError("a list of labels is not valid")
    except (
        ValueError,
        KeyError,
        IndexError,
        TypeError,
        AttributeError,
        OverflowError,
        RecursionError,
    ) as error:
        raise PipelineError(f"The XGBoost model is damaged or was changed: {error}.", "integrity") from error


_CAT_PARTS = ("ctr_data", "features_info", "oblivious_trees", "scale_and_bias")


def _cat_places(info: dict, tables: dict, numbers: int, labels: int, classes: int) -> list[tuple]:
    """Every question that a tree may ask, in the order in which CatBoost numbers them."""

    def need(right: bool, what: str) -> None:
        if not right:
            raise ValueError(what)

    def whole(value: Any, most: int, least: int = 0) -> bool:
        return isinstance(value, int) and not isinstance(value, bool) and least <= value < most

    def rising(values: Any) -> bool:
        fine = isinstance(values, list) and all(type(v) in (int, float) and math.isfinite(v) for v in values)
        return fine and all(a < b for a, b in itertools.pairwise(values))

    need(
        set(info) <= {"float_features", "categorical_features", "ctrs", "cat_features_hash"}, "unknown parts"
    )
    places: list[tuple] = []
    plain, coded = info.get("float_features") or [], info.get("categorical_features") or []
    need(len(plain) == numbers and len(coded) == labels, "the columns do not fit this pipeline")
    for i, one in enumerate(plain):
        fits = one["feature_index"] == i and one["flat_feature_index"] == i
        need(fits and rising(one.get("borders") or []), "a column of numbers is not valid")
        need(one.get("nan_value_treatment", "AsIs") in ("AsIs", "AsFalse", "AsTrue"), "a blank is not valid")
        places += [("FloatFeature", i, border) for border in one.get("borders") or []]
    for i, one in enumerate(coded):
        fits = one["feature_index"] == i and one["flat_feature_index"] == numbers + i
        need(
            fits and all(whole(v, 2**32, -(2**31)) for v in (one.get("values") or [])), "a label is not valid"
        )
        places += [("OneHotFeature", i, value) for value in (one.get("values") or [])]
    for one in info.get("cat_features_hash") or []:
        need(whole(one["hash"], 2**32) and isinstance(one["value"], str), "a label is not valid")
    for one in info.get("ctrs") or []:
        kind, table = one["ctr_type"], tables[one["identifier"]]
        named = json.loads(one["identifier"])
        need(named == {"identifier": one["elements"], "type": kind}, "a table of labels has another name")
        need(
            kind in ("Borders", "Buckets", "Counter", "FeatureFreq"), "a table of labels has an unknown kind"
        )
        need(bool(one["elements"]), "a table of labels has no column")
        for part in one["elements"]:
            what, at = part["combination_element"], part.get("cat_feature_index")
            if what == "float_feature":
                at = part["float_feature_index"]
                need(
                    whole(at, numbers) and part["border"] in plain[at]["borders"],
                    "a combination is not valid",
                )
            elif what == "cat_feature_exact_value":
                need(
                    whole(at, labels) and part["value"] in coded[at].get("values", []),
                    "a combination is not valid",
                )
            else:
                need(what == "cat_feature_value" and whole(at, labels), "a combination is not valid")
        stride, cells = table["hash_stride"], table["hash_map"]
        counts = kind in ("Counter", "FeatureFreq")
        need(stride == (2 if counts else max(2, classes) + 1), "a table of labels has the wrong width")
        need(len(cells) > 0 and len(cells) % stride == 0, "a table of labels has the wrong length")
        need(whole(table["counter_denominator"], 2**31), "a table of labels is not valid")
        for j, cell in enumerate(cells):
            if j % stride:
                need(whole(cell, 2**31), "a count is not valid")
            else:
                need(isinstance(cell, str) and re.fullmatch("[0-9]{1,20}", cell), "a label is not valid")
                need(int(cell) < 2**64, "a label is not valid")
        most = 1 if counts else stride - 1 if kind == "Buckets" else stride - 2
        need(whole(one["target_border_idx"], most), "a table of labels is not valid")
        _finite_list([one[k] for k in ("prior_numerator", "prior_denomerator", "scale", "shift")])
        need(rising(one["borders"]), "a table of labels is not valid")
        places += [("OnlineCtr", one["target_border_idx"], border) for border in one["borders"]]
    return places


def _finite_list(values: Any) -> None:
    if not isinstance(values, list) or not all(type(v) in (int, float) and math.isfinite(v) for v in values):
        raise ValueError("a value is not a number")


def check_catboost_text(text: str, kinds: list[str], classes: int = 1) -> None:
    """Refuse a damaged or crafted model before CatBoost reads it.

    CatBoost 1.2.10 believes the positions in a model file: with a few changed bytes, most of its own files made Python
    stop at once. In the readable form everything that points to something else can be checked."""
    names = {"FloatFeature": "float_feature_index", "OneHotFeature": "cat_feature_index"}
    try:
        model = json.loads(text)
        if not {"features_info", "oblivious_trees", "scale_and_bias"} <= set(model) <= set(_CAT_PARTS):
            raise ValueError("unknown parts")
        labels, tables = kinds.count("c"), model.get("ctr_data") or {}
        places = _cat_places(model["features_info"], tables, len(kinds) - labels, labels, classes)
        if set(tables) != {one["identifier"] for one in model["features_info"].get("ctrs") or []}:
            raise ValueError("a table of labels is not used")
        scale, start = model["scale_and_bias"]
        _finite_list([scale, *start])
        if scale != 1 or len(start) != classes or not model["oblivious_trees"]:
            raise ValueError("the answers do not fit this pipeline")
        for tree in model["oblivious_trees"]:
            splits = tree["splits"] or []
            if set(tree) != {"leaf_values", "leaf_weights", "splits"} or len(splits) > 16:
                raise ValueError("a tree has an unknown form")
            for split in splits:
                at, kind = split["split_index"], split["split_type"]
                if type(at) is not int or not 0 <= at < len(places):
                    raise ValueError("a split does not exist")
                which = split["ctr_target_border_idx"] if kind == "OnlineCtr" else split[names[kind]]
                if (kind, which, split["value" if kind == "OneHotFeature" else "border"]) != places[at]:
                    raise ValueError("a split does not fit its column")
            for key, count in (("leaf_values", classes), ("leaf_weights", 1)):
                _finite_list(tree[key])
                if len(tree[key]) != count * 2 ** len(splits):
                    raise ValueError("a tree has the wrong number of leaves")
    except (ValueError, KeyError, IndexError, TypeError, AttributeError, RecursionError) as error:
        raise PipelineError(f"The CatBoost model is damaged or was changed: {error}.", "integrity") from error


def _read_catboost(text: str, classes: int = 1) -> Any:
    """CatBoost reads this form only from a file."""
    cat = catboost()
    with tempfile.TemporaryDirectory(prefix="ithax-") as place:
        path = Path(place) / "model.json"
        goal = "MultiClass" if classes > 1 else "RMSE"
        kind = {"flat_params": {"loss_function": goal}, "loss_function": {"type": goal, "params": {}}}
        about = (
            f'{{"model_info":{{"params":{json.dumps(kind)}}},'  # without it CatBoost prints that it guesses
        )
        path.write_text(about + text.removeprefix("{"), encoding="utf-8")
        booster = cat.CatBoost()
        try:
            booster.load_model(str(path), format="json")
        except cat.CatBoostError as error:
            raise PipelineError("The CatBoost model is damaged.", "integrity") from error
    return booster


def ask_catboost(booster: Any, table: Any) -> np.ndarray:
    """The sum of the trees for each row, before it becomes a chance or an amount."""
    said = booster.predict(table, prediction_type="RawFormulaVal", thread_count=asking_threads())
    return np.asarray(said, dtype=np.float64)


def cat_pushes(booster: Any, model: dict, x: np.ndarray) -> np.ndarray:
    """SHAP values of each row in the order of the matrix columns, with the starting point last."""
    kinds, table = model["feature_types"], cat_rows(model, x)
    said = booster.get_feature_importance(table, type="ShapValues", thread_count=asking_threads())
    out = np.empty_like(said)
    out[..., [*_cat_order(kinds), len(kinds)]] = said
    return out


def _no_openmp(who: str) -> str:
    fix = {
        "darwin": "Run: brew install libomp",
        "win32": "Install the Visual C++ Redistributable from Microsoft: https://aka.ms/vs/17/release/vc_redist.x64.exe",
    }.get(sys.platform, "Install libgomp, such as with: sudo apt install libgomp1")
    return f"{who} OpenMP, which this computer does not have. {fix}. Then start the app again."


def _with_pip(package: str, extra: str | None = None, again: bool = False) -> str:
    return f"Install it with: pip install {package}"


how_to_install = _with_pip  # in an export. The app puts its own way here: extras.py


def xgboost() -> Any:
    """The XGBoost package. It comes with the app, but an export may lack it, or a Mac the library it needs."""
    try:
        import xgboost
    except ModuleNotFoundError as error:
        if error.name != "xgboost":
            raise
        text = f"This model needs XGBoost, which is not installed. {how_to_install('xgboost')}"
        raise PipelineError(text, "usage") from error
    except ValueError as error:  # its own error, when a library of the system is missing
        if type(error).__name__ != "XGBoostError":
            raise
        raise PipelineError(_no_openmp("XGBoost needs"), "usage") from error
    return xgboost


def catboost() -> Any:
    """The CatBoost package, an optional part of the app."""
    try:
        import catboost
    except ModuleNotFoundError as error:
        if error.name != "catboost":
            raise
        raise PipelineError(_no_catboost(), "missing_package") from error
    return catboost


def _no_catboost() -> str:
    return f"This model needs CatBoost, which is not installed. {how_to_install('catboost', 'catboost')}"


def missing_part(model: str) -> str | None:
    """What to do before this kind of model can be trained here, or None. Does not load the package, which is slow."""
    if model != "catboost" or sys.modules.get("catboost"):
        return None
    try:
        there = importlib.util.find_spec("catboost") is not None
    except ValueError:
        there = False
    return None if there else _no_catboost()


def load_boosters(model: dict, features: int) -> list[Any]:
    """The LightGBM, XGBoost or CatBoost models inside a model, read once and then kept. A forest and an average of several seeds
    have several."""
    classes, forest = len(model.get("seen", [0])), model["kind"] == "random_forest"
    several, kind = model["kind"] == "seeds", model.get("of", model["kind"])
    texts = model["texts"] if forest else [m["text"] for m in model["models"]] if several else [model["text"]]
    if not several and len(texts) != (classes if forest else 1):
        raise PipelineError("The forest does not fit the classes of this pipeline.", "integrity")
    key = (tuple(texts), features, classes, kind)
    loaded = _BOOSTERS.get(key)
    if loaded is None:
        if kind == "xgboost":
            xgb = xgboost()  # says what is missing before it looks at the text
            if len(model["feature_types"]) != features:
                raise PipelineError("The XGBoost model does not fit this pipeline.", "integrity")
            for text in texts:
                check_xgboost_text(text, model["feature_types"], classes)
            try:
                loaded = [xgb.Booster(model_file=bytearray(text.encode())) for text in texts]
            except xgb.core.XGBoostError as error:
                raise PipelineError("The XGBoost model is damaged.", "integrity") from error
            for booster in loaded:
                booster.set_param({"device": "cpu"})
        elif kind == "catboost":
            catboost()  # says what is missing before it looks at the text
            if len(model["feature_types"]) != features:
                raise PipelineError("The CatBoost model does not fit this pipeline.", "integrity")
            for text in texts:
                check_catboost_text(text, model["feature_types"], classes)
            loaded = [_read_catboost(text, classes) for text in texts]
        else:
            lgb = lightgbm()

            for text in texts:
                check_lightgbm_text(text, features, 1 if forest else classes, forest)
            loaded = [lgb.Booster(model_str=text) for text in texts]
        _keep_boosters(key, loaded)
    return loaded


def _keep_boosters(key: tuple, boosters: list[Any]) -> None:
    if len(_BOOSTERS) > 16:
        _BOOSTERS.clear()
    _BOOSTERS[key] = boosters


def _train_booster(settings: dict, data: Any, rounds: int) -> tuple[str, Any]:
    """The text of a new LightGBM model, and the model as read back from it, so that it answers as stored."""
    lgb = lightgbm()

    # Without `keep_training_booster`, LightGBM writes and reads the text once more by itself.
    text = lgb.train(settings, data, num_boost_round=rounds, keep_training_booster=True).model_to_string()
    return text, lgb.Booster(model_str=text)


def load_booster(model: dict, features: int) -> Any:
    return load_boosters(model, features)[0]


def xgb_matrix(model: dict, x: np.ndarray) -> Any:
    xgb = xgboost()

    names = [f"f{i}" for i in range(x.shape[1])]
    return xgb.DMatrix(x, feature_names=names, feature_types=model["feature_types"], enable_categorical=True)


def cat_rows(model: dict, x: np.ndarray) -> Any:
    return cat_table(model["feature_types"], x)


def _weighted(x: np.ndarray, weights: np.ndarray, start: np.ndarray) -> np.ndarray:
    """`x @ weights + start`, summed column by column: BLAS results depend on the batch size."""
    total = np.tile(start, (x.shape[0], 1))
    step = np.empty_like(total)
    for j, row in enumerate(weights):
        total += np.multiply(x[:, j, None], row, out=step)
    return total


def _linked(scores: np.ndarray, link: str) -> np.ndarray:
    if link == "logit":
        with np.errstate(over="ignore"):
            return 1.0 / (1.0 + np.exp(-scores))
    if link == "log":
        return np.exp(np.minimum(scores, 700))
    if link == "softmax":
        scores = np.exp(scores - scores.max(axis=1, keepdims=True))
        return scores / scores.sum(axis=1, keepdims=True)
    return scores


def _in_parts(x: np.ndarray, rows: int, answer: Any) -> np.ndarray:
    """Work through a large matrix in pieces that fit into the fast memory of a processor."""
    rows = max(1, rows)
    return np.concatenate([answer(x[i : i + rows]) for i in range(0, max(len(x), 1), rows)])


def _predict_kernel(model: dict, x: np.ndarray) -> np.ndarray:
    vectors = np.array(model["vectors"], dtype=np.float64, order="F")
    weights, start = np.atleast_2d(np.array(model["coef"])), np.atleast_1d(model["intercept"])

    def scores(part: np.ndarray) -> np.ndarray:
        part = part.astype(np.float64)
        near = np.zeros((len(part), len(vectors)))
        gap = np.empty_like(near)
        for j in range(vectors.shape[1]):
            np.subtract(part[:, j, None], vectors[:, j], out=gap)
            gap *= gap
            near += gap
        near = np.exp(-model["gamma"] * near)
        return np.column_stack([(near * w).sum(axis=1) + b for w, b in zip(weights, start, strict=True)])

    out = _linked(_in_parts(x, 40_000 // max(len(vectors), 1), scores), model["link"])
    return out if model["link"] == "softmax" else out[:, 0]


def _predict_network(model: dict, x: np.ndarray) -> np.ndarray:
    layers = [(np.array(v["weights"], np.float64), np.array(v["start"], np.float64)) for v in model["layers"]]

    def scores(part: np.ndarray) -> np.ndarray:
        for weights, start in layers[:-1]:
            part = np.maximum(_weighted(part, weights, start), 0.0)
        return _weighted(part, *layers[-1])

    out = _linked(_in_parts(x, 1024, scores), model["link"])
    return out if model["link"] == "softmax" else out[:, 0]


def _predict_forest(model: dict, x: np.ndarray) -> np.ndarray:
    boosters = load_boosters(model, x.shape[1])
    centers = model.get("center", [0.0] * len(boosters))  # older forests have the average inside the trees
    raw = [_average_tree(b, x) + c for b, c in zip(boosters, centers, strict=True)]
    if model["prior"] is None:
        return raw[0]
    # The average counts as one more tree. Without it a forest can call something impossible that is only
    # rare, and one such row ruins the log loss.
    shares = np.clip(np.column_stack(raw), 0.0, 1.0)
    shares = (shares * model["trees"] + np.array(model["prior"])) / (model["trees"] + 1)
    return shares / shares.sum(axis=1, keepdims=True) if len(raw) > 1 else shares[:, 0]


def _average_tree(forest: Any, x: np.ndarray, at_once: int = 32) -> np.ndarray:
    """All rows go through a few trees, then through the next few: so few trees stay in the processor's cache."""
    trees, total = forest.num_trees(), np.zeros(len(x))
    for i in range(0, trees, at_once):
        some = {"start_iteration": i, "num_iteration": min(at_once, trees - i)}
        total += ask_forest(forest, x, raw_score=True, **some)
    return total / trees


def ask_forest(forest: Any, x: np.ndarray, **what: Any) -> np.ndarray:
    """LightGBM notes inside the model which trees it was asked for, so two threads must not ask at once."""
    with _FOREST_TURN:
        return forest.predict(x, num_threads=asking_threads(), **what)


def asking_threads() -> int:
    """All threads but one: LightGBM's threads wait for the last of them, which may share its core."""
    if (given := os.environ.get("OMP_NUM_THREADS", "")).isdigit():
        return max(1, int(given))
    found = len(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else os.cpu_count() or 1
    return found - 1 if found > 2 else found


def network_engine() -> ModuleType:
    """The file that knows networks of the user's own. Only runs that need it have it."""
    if __package__:
        from . import portable_network
    else:
        import portable_network
    return portable_network


def matrix_columns(state: list[dict]) -> list[range]:
    """The places in the matrix that belong to each entry of the preparation."""
    ends = np.cumsum([0, *(len(prep_names([s])) for s in state)]).tolist()
    return [range(a, b) for a, b in itertools.pairwise(ends)]


def _predict_seeds(model: dict, x: np.ndarray) -> np.ndarray:
    total: Any = 0.0
    boosters = load_boosters(model, x.shape[1])
    of = model["of"]
    table = {"xgboost": xgb_matrix, "catboost": cat_rows}[of](model, x) if of != "lightgbm" else None
    for booster in boosters:
        if of == "catboost":
            said = ask_catboost(booster, table)
        elif table is None:
            said = booster.predict(x, num_threads=asking_threads(), raw_score=True)
        else:
            said = booster.predict(table, output_margin=True)
        total = total + np.asarray(said, dtype=np.float64)
    return _linked(total / len(boosters), model["link"])


def predict_model(model: dict, x: np.ndarray) -> np.ndarray:
    """Predictions for a matrix: one number per row, or one probability per class seen in training.

    A row gets the same answer alone or in a batch of millions.
    """
    kind = model["kind"]
    if kind == "linear":
        many = len(model.get("seen", [0])) > 1
        weights = np.array(model["coef"], dtype=np.float64)
        start = np.atleast_1d(np.array(model["intercept"], dtype=np.float64))
        out = _linked(_weighted(x, weights.T if many else weights[:, None], start), model["link"])
        return out if many else out[:, 0]
    if kind == "kernel":
        return _predict_kernel(model, x)
    if kind == "network":
        return _predict_network(model, x)
    if kind == "graph":
        return network_engine().predict(model, x)
    if kind == "random_forest":
        return _predict_forest(model, x)
    if kind == "seeds":
        return _predict_seeds(model, x)
    if kind == "steps":
        return _predict_steps(model, x)
    booster = load_booster(model, x.shape[1])
    if kind == "lightgbm":
        return np.asarray(booster.predict(x, num_threads=asking_threads()), dtype=np.float64)
    if kind == "catboost":
        return _linked(ask_catboost(booster, cat_rows(model, x)), model["link"])
    return booster.predict(xgb_matrix(model, x)).astype(np.float64)


# ---------------------------------------------------------------- time until something happens

# Some rows were only watched for a while, and it had not happened when the watching stopped. Leaving them out, or
# taking that moment for the real one, makes the time look shorter than it is. So a real value has three numbers here:
# how long the row was watched, 1 if it happened then and 0 if not, and the number of the row's group for the score
# within groups (or no number).
#
# An answer has several numbers too. First the risk: the logarithm of how many times as fast it happens as for the
# average training row. Then the chance that it has not happened yet at each of `spec["times"]`. The first of these
# times is the one the user asked about, the others are spread over the time that was watched.
SURVIVAL_MODELS = ("baseline", "cox", "lightgbm", "xgboost", "step_trees", "stack")
CURVE_STEPS = 1000  # moments kept for the curve of a model
_LEAST_WATCHED = 0.05  # scores over time stop where a smaller share of the rows is still being watched


def is_survival(spec: dict) -> bool:
    return spec["task"] == "survival"


def answer_columns(spec: dict) -> list[str]:
    """The columns that hold the real answer: the target, for survival also the event, and the groups or lists whose
    rows are compared with each other."""
    if not is_survival(spec):
        return list(dict.fromkeys([spec["target"], *as_names(spec.get("within"))]))
    return list(dict.fromkeys([spec["target"], spec["event"]["column"], *as_names(spec.get("within"))]))


def happened(column: pl.Series, event: dict) -> np.ndarray:
    """1 where the column says that it happened, 0 for every other value."""
    return (column.cast(pl.String) == event["value"]).cast(pl.Float64).to_numpy()


def outcome_numbers(column: pl.Series, event: dict) -> np.ndarray:
    """1 where it happened, 2 and more for each other thing that ended it for good, 0 where it is still open."""
    named = {event["value"]: 1, **{v: i for i, v in enumerate(event.get("ended_by") or [], 2)}}
    return column.cast(pl.String).replace_strict(named, default=0, return_dtype=pl.Int64).to_numpy()


FIRST_ROWS = 5  # the places at the top of a list that its scores look at


class InLists(np.ndarray):
    """Real values whose rows are compared within lists, such as the products of one search. `lists` numbers the list of
    each row and stays right when rows are chosen; `top` is how many places at the top count. Whatever is worked out from
    the values is a plain array again."""

    lists: np.ndarray | None = None
    top: int = FIRST_ROWS

    def __array_finalize__(self, source: Any) -> None:
        self.lists, self.top = None, getattr(source, "top", FIRST_ROWS)

    def __array_wrap__(self, out: Any, context: Any = None, return_scalar: bool = False) -> Any:
        plain = np.asarray(out)
        return plain[()] if return_scalar or plain.ndim == 0 else plain

    def __getitem__(self, rows: Any) -> Any:
        out = super().__getitem__(rows)
        if isinstance(out, InLists) and self.lists is not None:
            out.lists = self.lists[rows]
        return out

    def __reduce__(self) -> tuple:
        return in_lists, (np.asarray(self), self.lists, self.top)


def in_lists(values: np.ndarray, lists: np.ndarray | None, top: int | None = None) -> np.ndarray:
    """These values with the list that each row belongs to."""
    out = np.asarray(values).view(InLists)
    out.lists, out.top = lists, top or FIRST_ROWS
    return out


def list_numbers(rows: pl.DataFrame, spec: dict) -> np.ndarray:
    """A number for each row that says to which list it belongs. A row that names none is a list of its own."""
    names = as_names(spec["within"])
    lists = np.unique(alike(rows, names).to_numpy(), return_inverse=True)[1]
    alone = np.flatnonzero(rows.select(pl.all_horizontal(pl.col(names).is_null())).to_series().to_numpy())
    if len(alone):
        lists[alone] = lists.max() + 1 + np.arange(len(alone))
    return np.unique(lists, return_inverse=True)[1]


def _apart_from_lists(y: np.ndarray, lists: np.ndarray, weight: np.ndarray | None) -> np.ndarray:
    """Every value as if its list were an average one, so that only the differences within a list are left."""
    much = np.ones(len(y)) if weight is None else weight
    held = np.bincount(lists, much)
    usual = np.bincount(lists, much * y) / np.where(held > 0, held, 1.0)
    return y - usual[lists] + np.average(y, weights=much)


def places_in_lists(values: np.ndarray, lists: np.ndarray) -> np.ndarray:
    """The place of each row in its list, 1 for the highest value. Rows with the same value stand in an order that is
    drawn, always the same way, so a model that says the same for all rows does as well as chance."""
    drawn = np.random.default_rng(0).permutation(len(values))
    order = np.lexsort((drawn, -np.asarray(values), lists))
    count = np.bincount(lists)
    start = np.cumsum(count) - count
    out = np.empty(len(values), dtype=np.int64)
    out[order] = np.arange(len(values)) - start[lists[order]] + 1
    return out


def real_values(df: pl.DataFrame, spec: dict, mask: np.ndarray | None = None) -> np.ndarray:
    """The target of the chosen rows as numbers, see `encode_target`; for survival a table with a column for the
    time, for whether it happened and for the groups. Rows that are compared within lists know theirs, see `InLists`."""
    rows = df if mask is None else df.filter(pl.Series(mask))
    if not is_survival(spec):
        values = encode_target(rows[spec["target"]], spec)
        if not spec.get("within"):
            return values
        lists = list_numbers(rows, spec)
        if (spec.get("scaled") or {}).get("scale") == "lists":
            values = _apart_from_lists(values, lists, row_weights(rows, spec))
        return in_lists(values, lists, spec.get("top"))
    within = np.full(rows.height, np.nan)
    if spec.get("within"):
        names = alike(rows, as_names(spec["within"]))
        within = np.unique(names.to_numpy(), return_inverse=True)[1].astype(np.float64)
    time = rows[spec["target"]].cast(pl.Float64).to_numpy()
    event = rows[spec["event"]["column"]]
    out = [time, happened(event, spec["event"]), within]
    if spec["event"].get("ended_by"):  # a fourth column, only where something else can end it
        out.append(outcome_numbers(event, spec["event"]).astype(np.float64))
    return np.column_stack(out)


def no_chances(spec: dict) -> bool:
    """Whether a survival model says only who comes first, because something else ends too many rows before that."""
    return bool((spec.get("event") or {}).get("risk_only"))


class _AtRisk:
    """The sums over everyone still being watched at each moment that it happened. Rows with the same moment share it
    in the way of Efron, as R's coxph does."""

    def __init__(self, time: np.ndarray, event: np.ndarray):
        self.event = event == 1
        self.moments = np.unique(time[self.event])
        self.last = np.searchsorted(self.moments, time, side="right")  # moments up to the end of each row
        self.own = self.last[self.event] - 1
        count = np.bincount(self.own, minlength=len(self.moments))
        order = np.argsort(self.own, kind="stable")
        place = np.empty(len(order))
        place[order] = np.arange(len(order)) - np.repeat(np.cumsum(count) - count, count)
        self.part = place / count[self.own]

    def _denominators(self, weight: np.ndarray) -> np.ndarray:
        watched = np.bincount(self.last, weight, minlength=len(self.moments) + 1)
        watched = np.cumsum(watched[::-1])[::-1][1:]
        ended = np.bincount(self.own, weight[self.event], minlength=len(self.moments))
        return watched[self.own] - self.part * ended[self.own]

    def _per_moment(self, values: np.ndarray) -> np.ndarray:
        return np.bincount(self.own, values, minlength=len(self.moments))

    def _up_to(self, values: np.ndarray) -> np.ndarray:
        """For each row, the sum of these values over all moments that it was watched."""
        return np.append(0.0, np.cumsum(self._per_moment(values)))[self.last]

    def loss(self, risk: np.ndarray) -> tuple[float, np.ndarray, np.ndarray]:
        """The negative partial log-likelihood of Cox, and its slope and bend for each row."""
        risk = risk - risk.max()
        weight = np.exp(risk)
        under = 1 / self._denominators(weight)
        slope, bend = weight * self._up_to(under), self._up_to(under**2)
        shared, twice = self.part * under, self.part * (2 - self.part) * under**2
        mine = weight[self.event]
        slope[self.event] -= mine * self._per_moment(shared)[self.own]
        bend[self.event] -= self._per_moment(twice)[self.own]
        bend = slope - weight**2 * bend
        slope[self.event] -= 1
        return float(-risk[self.event].sum() - np.log(under).sum()), slope, bend

    def hazard(self, risk: np.ndarray) -> np.ndarray:
        """How much hazard an average row has gathered at each moment, when the rows have these risks."""
        return np.cumsum(self._per_moment(1 / self._denominators(np.exp(risk))))


def learning_signal(real: np.ndarray) -> np.ndarray:
    """One number per row that says if it happened sooner (above 0) or later than usual, given how long the row was
    watched. The preparation uses it for target averages and to choose columns."""
    if not real[:, 1].any():
        return np.zeros(len(real))
    risks = _AtRisk(real[:, 0], real[:, 1])
    return -risks.loss(np.zeros(len(real)))[1]


def _cox_goal(real: np.ndarray) -> Callable:
    """What boosted trees need to learn for Cox's likelihood: slope and bend at the present answers."""
    risks = _AtRisk(real[:, 0], real[:, 1])

    def goal(answers: np.ndarray, _: Any) -> tuple[np.ndarray, np.ndarray]:
        _, slope, bend = risks.loss(np.asarray(answers, dtype=np.float64).ravel())
        return slope, np.maximum(bend, 1e-12)

    return goal


def _fit_cox(params: dict, x: np.ndarray, real: np.ndarray) -> dict:
    """Cox regression with a penalty on large weights. With alpha 0 it is the plain one."""
    from scipy.optimize import minimize

    risks, alpha = _AtRisk(real[:, 0], real[:, 1]), float(params["alpha"])
    spread = x.std(axis=0)
    spread = np.where(spread > 0, spread, 1.0)
    center, events = x.mean(axis=0), max(1.0, real[:, 1].sum())

    def error(flat: np.ndarray) -> tuple[float, np.ndarray]:
        weights = flat / spread
        value, slope, _ = risks.loss(x @ weights - center @ weights)
        value += alpha / 2 * float(weights @ weights)
        return value / events, (x.T @ slope + alpha * weights) / spread / events

    options = {"maxiter": 5000, "maxfun": 20_000, "ftol": 1e-15, "gtol": 1e-9}
    found = minimize(error, np.zeros(x.shape[1]), jac=True, method="L-BFGS-B", options=options)
    weights, notes = found.x / spread, []
    if alpha == 0 and np.abs(found.x).max(initial=0) > 10:
        notes.append(
            "Some weights grew without end: a column tells almost alone who comes first. Use an alpha above 0."
        )
    start = float(-center @ weights)
    return {
        "kind": "linear",
        "link": "identity",
        "coef": weights.tolist(),
        "intercept": start,
        "notes": notes,
    }


def _checked_risk(name: str, x: np.ndarray, real: np.ndarray, learn: Any, inner: Any) -> np.ndarray:
    """The risk of each training row, from models that did not see it. No number for rows that no part checks."""
    risk = np.full(len(x), np.nan)
    for rows, check in inner(5 if name == "cox" else 3):  # trees take longer
        if real[rows, 1].any():
            other = learn(x[rows], real[rows])
            risk[check] = predict_model(other, x[check]) - predict_model(other, x[rows]).mean()
    return risk


def _settle(model: dict, x: np.ndarray, real: np.ndarray, checked: np.ndarray | None) -> None:
    """Give a fitted model its curve: how the chance falls over time for the average row.

    A model looks better on the rows it learned from than it is, and its chances would be too bold. How well the
    `checked` risks hold up, from models that did not see the row, decides how far the final ones may differ from
    the average (`slope`), and they give the curve. Without them the model is taken at its word."""
    raw = predict_model(model, x)
    center, slope = float(raw.mean()), 1.0
    if checked is not None and real[np.isfinite(checked), 1].any():
        rows = np.isfinite(checked)
        slope = _slope(checked[rows], real[rows])
        risk, real = slope * checked[rows], real[rows]
    else:
        risk = raw - center
    risks = _AtRisk(real[:, 0], real[:, 1])
    hazard, moments = risks.hazard(risk), risks.moments
    if len(moments) > CURVE_STEPS:
        keep = np.unique(np.linspace(0, len(moments) - 1, CURVE_STEPS).astype(int))
        hazard, moments = hazard[keep], moments[keep]
    if model["kind"] == "linear":  # the weights can take it in, so they mean what they say
        model["coef"] = (slope * np.array(model["coef"])).tolist()
        model["intercept"] = float(slope * (model["intercept"] - center))
        center, slope = 0.0, 1.0
    model["curve"] = {"center": center, "slope": slope, "times": moments.tolist(), "hazard": hazard.tolist()}


def _share_for_all(model: dict, real: np.ndarray) -> None:
    """The curve of the baseline where something else can end it: the share for which it really happened."""
    moments, shares = shares_of(real[:, 0], real[:, 3])
    if len(moments) > CURVE_STEPS:
        keep = np.unique(np.linspace(0, len(moments) - 1, CURVE_STEPS).astype(int))
        moments, shares = moments[keep], shares[:, keep]
    gathered = -np.log(np.maximum(1 - shares[0], _LEAST_HAZARD))
    model["curve"] |= {"times": moments.tolist(), "hazard": np.maximum.accumulate(gathered).tolist()}


def _slope(risk: np.ndarray, real: np.ndarray) -> float:
    """What honest answers have to be multiplied with to fit best."""
    from scipy.optimize import minimize_scalar

    if np.ptp(risk) == 0:
        return 1.0
    risks, size = _AtRisk(real[:, 0], real[:, 1]), float(risk.std())
    found = minimize_scalar(
        lambda s: risks.loss(s * risk)[0], bounds=(0.01, max(3.0, 3.0 / size)), method="bounded"
    )
    return float(found.x)


def _over_time(curve: dict, raw: np.ndarray, times: list[float]) -> np.ndarray:
    """The answer for each row: its risk, and the chance that it has not happened yet at each of these times."""
    risk = curve["slope"] * (raw - curve["center"])
    place = np.searchsorted(np.array(curve["times"], dtype=np.float64), times, side="right")
    gathered = np.append(0.0, curve["hazard"])[place]
    return np.column_stack([risk, np.exp(-gathered * np.exp(np.minimum(risk, 700))[:, None])])


# ---- effects that change over time
#
# The other models multiply one curve by a risk, so no row can start safer than another and end worse. Here the time is
# cut into steps, and trees learn the chance that it happens in a step for the rows still being watched, with the step
# as one more column. The chances of the steps together make the curve of a row.
STEP_TREES = "step_trees"
MOST_STEPS_ROWS, MOST_STEPS_CELLS = 20_000_000, 400_000_000
FEW_EVENTS = 100  # below it one curve times a risk is the better choice
_LEAST_HAZARD = 1e-12  # the least hazard, so that its logarithm stays a number


def _time_steps(real: np.ndarray, steps: int) -> tuple[np.ndarray, np.ndarray]:
    """The moments at which something ended, and how far along the steps each lies: 2.5 is the middle of the third
    step. The steps end where equal shares of the ends lie, and within one the hazard of all rows is the clock."""
    ends = real[:, 3] > 0 if real.shape[1] > 3 else real[:, 1] == 1
    moments = np.unique(real[ends, 0])
    limits = np.quantile(real[ends, 0], np.linspace(0, 1, steps + 1)[1:], method="inverted_cdf")
    last = np.unique(np.searchsorted(moments, limits))  # the last moment of each step
    gathered = _AtRisk(real[:, 0], ends.astype(np.float64)).hazard(np.zeros(len(real)))
    high = gathered[last]
    low = np.append(0.0, high[:-1])
    step = np.searchsorted(last, np.arange(len(moments)))
    place = step + (gathered - low[step]) / (high - low)[step]
    place[last] = np.arange(1, len(last) + 1)
    if len(moments) > CURVE_STEPS:
        some = np.linspace(0, len(moments) - 1, CURVE_STEPS).astype(int)
        keep = np.unique(np.concatenate([some, last]))
        moments, place = moments[keep], place[keep]
    return moments, place


def _place_at(curve: dict, times: Any) -> np.ndarray:
    """How far along the steps these times are."""
    at = np.searchsorted(np.array(curve["times"], dtype=np.float64), times, side="right")
    return np.append(0.0, curve["hazard"])[at]


def _in_steps(real: np.ndarray, moments: np.ndarray, place: np.ndarray) -> tuple[np.ndarray, ...]:
    """One line per row and step for as long as the row was watched: the number of the row, the step, what happened in
    it, and the part of the step that was watched. A line in which something ended counts whole. Then between which two
    places in the step it ended, or twice how far it was watched where nothing did."""
    codes = (real[:, 3] if real.shape[1] > 3 else real[:, 1]).astype(int)
    far = np.append(0.0, place)[np.searchsorted(moments, real[:, 0], side="right")]
    # A moment that was left out of a long curve belongs to the next one that was kept.
    at = np.minimum(np.searchsorted(moments, real[:, 0]), len(place) - 1)
    after, before = place[at], np.append(0.0, place)[at]
    count = np.ceil(np.where(codes > 0, after, far)).astype(int)
    who = np.repeat(np.arange(len(real)), count)
    step = np.arange(len(who)) - np.repeat(np.cumsum(count) - count, count)
    last = step == count[who] - 1
    what = np.where(last, codes[who], 0)
    part = np.where(last & (what == 0), far[who] - step, 1.0)
    low = np.where(what > 0, np.maximum(before[who] - step, 0.0), part)
    high = np.where(what > 0, after[who] - step, part)
    return who, step, what, part, low, high


def _fit_step_curve(
    logs: np.ndarray, codes: np.ndarray, step: np.ndarray, low: np.ndarray, high: np.ndarray, steps: int
) -> tuple[float, np.ndarray]:
    """One slope, and a shift for each step and outcome, under which these lines are most likely. The shifts of single
    steps are held together a little, because a step can have few events.

    It counts where in the step something ended. The chance of the whole step alone would be too low where many rows
    were lost to view within it, as in the last one."""
    from scipy.optimize import minimize

    count = logs.shape[1]
    logs = logs - logs.mean(axis=1, keepdims=True)
    ended, total = np.flatnonzero(codes > 0), high.sum()
    mine, wide = codes[ended] - 1, (high - low)[ended]

    def error(flat: np.ndarray) -> tuple[float, np.ndarray]:
        own = flat[count:].reshape(steps, count - 1)
        raw = flat[0] * logs
        raw[:, 1:] += flat[1:count] + own[step]
        top = raw.max(axis=1, keepdims=True)
        chance = np.exp(raw - top)
        whole = chance.sum(axis=1, keepdims=True)
        hazard = top[:, 0] + np.log(whole[:, 0]) - raw[:, 0]  # of the whole step, for anything at all
        some = raw[ended, 1:]
        some = some - some.max(axis=1, keepdims=True)
        which = np.exp(some)
        sums = which.sum(axis=1, keepdims=True)
        gone = np.maximum(hazard[ended] * wide, 1e-300)
        loss = float(low @ hazard) - float(np.log(-np.expm1(-gone)).sum()) + float((own**2).sum()) / 2
        loss += float((np.log(sums[:, 0]) - some[np.arange(len(ended)), mine]).sum())
        pace = low.copy()  # what one more of the hazard costs
        pace[ended] -= wide / np.expm1(np.minimum(gone, 700))
        off = chance / whole
        off[:, 0] -= 1
        off *= pace[:, None]
        off[ended, 1:] += which / sums
        off[ended, codes[ended]] -= 1
        slopes = np.column_stack([np.bincount(step, off[:, k], steps) for k in range(1, count)])
        pull = [[np.sum(off * logs)], slopes.sum(axis=0), (slopes + own).ravel()]
        return loss / total, np.concatenate(pull) / total

    start = np.append(1.0, np.zeros((steps + 1) * (count - 1)))
    bounds = [(0.0, None)] + [(-30.0, 30.0)] * (len(start) - 1)
    options = {"maxiter": 2000, "ftol": 1e-13, "gtol": 1e-8}
    found = minimize(error, start, jac=True, method="L-BFGS-B", bounds=bounds, options=options).x
    if not np.isfinite(found).all():
        return 1.0, np.zeros((steps, count - 1))
    return float(found[0]), found[1:count] + found[count:].reshape(steps, count - 1)


def _fit_steps(
    params: dict,
    x: np.ndarray,
    real: np.ndarray,
    state: list[dict],
    seed: int,
    threads: int,
    inner: Any,
    at: float,
) -> dict:
    """Trees that learn the chance of each step, corrected on rows that they had not seen. `at` is the moment that the
    risk is about."""
    notes, wanted = [], int(params["steps"])
    own = check_model("lightgbm", "classification", {k: v for k, v in params.items() if k != "steps"})
    steps, most = wanted, min(MOST_STEPS_ROWS, MOST_STEPS_CELLS // (x.shape[1] + 1))
    while True:
        moments, place = _time_steps(real, steps)
        who, step, what, part, low, high = _in_steps(real, moments, place)
        if len(who) <= most or steps <= 5:
            break
        steps = max(5, min(steps - 1, int(steps * most / len(who))))
    if steps < wanted:
        notes.append(
            f"Used {steps} steps and not {wanted}: more would need too much memory with this many rows."
        )
    steps = round(place[-1])
    outcomes = int(what.max()) if real.shape[1] < 4 else max(1, int(real[:, 3].max()))
    seen = np.unique(what)  # an outcome can be missing from the training rows
    if len(seen) < 2:
        raise PipelineError("Everything happened at the same moment, so there are no steps to learn from.")
    y = np.searchsorted(seen, what).astype(np.float64)
    if (happened_ := int(real[:, 1].sum())) < FEW_EVENTS:
        notes.append(
            f"It happened to only {happened_} training rows. Below {FEW_EVENTS}, effects that change are hard to tell from "
            "chance, and Cox regression is usually the better choice."
        )
    lines = np.empty((len(who), x.shape[1] + 1), dtype=np.float32)
    for first in range(0, len(who), 1_000_000):  # not a second table of this size at once
        some = slice(first, first + 1_000_000)
        lines[some, :-1] = x[who[some]]
    lines[:, -1] = step
    columns = [*state, {"kind": "number", "name": "step of time"}]
    classes = len(seen) if len(seen) > 2 else 1

    def learn(rows: Any) -> dict:
        settings = (own, lines[rows], y[rows], columns, seed, threads)
        name = ("lightgbm", "classification")
        model = fit_model(*name, *settings, classes, weight=part[rows], rows=part[rows])
        return {**model, "seen": list(range(classes))} if classes > 1 else model

    inside = learn(slice(None))
    model = {"kind": "steps", "inside": inside, "steps": steps, "outcomes": outcomes, "notes": notes}
    model["codes"] = seen.tolist()
    slope, shifts = 1.0, np.zeros((steps, len(seen) - 1))
    held = np.full((len(who), *((classes,) if classes > 1 else ())), np.nan)
    try:
        for rows, check in inner(3):
            here, there = rows[who], check[who]  # all lines of a row go together
            if len(np.unique(y[here])) == len(seen):
                held[there] = predict_model(learn(here), lines[there])
        known = ~np.isnan(held if held.ndim == 1 else held[:, 0])
        if known.any():
            logs = _log_chances({}, held[known])
            lines = y[known].astype(int), step[known], low[known], high[known]
            slope, shifts = _fit_step_curve(logs, *lines, steps)
    except PipelineError as error:
        if error.code != "too_few_rows":
            raise
        notes.append("There were too few rows to check how bold the chances are.")
    if not slope:
        notes.append(
            "On rows it had not seen, higher chances did not go with more events. So every row now gets the same curve. "
            "Try other inputs or another model."
        )
    model |= {
        "slope": slope,
        "shifts": shifts.tolist(),
        "trees": inside.get("trees", int(own["n_estimators"])),
    }
    model["curve"] = {"center": 0.0, "slope": 1.0, "times": moments.tolist(), "hazard": place.tolist()}
    if "gain" in inside:
        model["gain"] = inside["gain"][:-1]
    risk = np.concatenate(
        [
            _risk_in_steps(model, predict_model(model, x[i : i + 100_000]), at)
            for i in range(0, len(x), 100_000)
        ]
    )
    model["curve"]["center"] = float(risk.mean())
    return model


def _predict_steps(model: dict, x: np.ndarray) -> np.ndarray:
    """For each row the hazard of every step, and behind them the share of it that is the outcome itself. The same
    number twice as many columns as steps."""
    steps, codes = model["steps"], model["codes"]
    shifts, out = np.array(model["shifts"], dtype=np.float64), np.empty((len(x), 2 * steps))
    lines = np.empty((len(x), x.shape[1] + 1), dtype=np.float32)
    lines[:, :-1] = x
    for s in range(steps):
        lines[:, -1] = s
        logs = _log_chances({}, predict_model(model["inside"], lines))
        raw = model["slope"] * (logs - logs.mean(axis=1, keepdims=True))
        raw[:, 1:] += shifts[s]
        over = raw[:, 1:] - raw[:, :1]  # the logarithm of each outcome's chance over that of nothing
        top = over.max(axis=1, keepdims=True)
        each = np.exp(over - top)
        out[:, s] = np.logaddexp(0.0, top[:, 0] + np.log(each.sum(axis=1)))
        mine = codes.index(1) - 1
        out[:, steps + s] = each[:, mine] / each.sum(axis=1)
    return out


def _left_in_steps(model: dict, values: np.ndarray, place: np.ndarray) -> np.ndarray:
    """The chance that it has not happened yet, for each row and each place along the steps. Where something else can end
    it, those rows never have it happen."""
    steps = model["steps"]
    hazard, mine = values[:, :steps], values[:, steps:]
    watched = np.clip(np.asarray(place)[:, None] - np.arange(steps), 0.0, 1.0)  # places by steps
    if model["outcomes"] == 1:
        return np.exp(-hazard @ watched.T)
    before = np.exp(-(np.cumsum(hazard, axis=1) - hazard))
    ended = np.stack([(before * mine * -np.expm1(-hazard * part)).sum(axis=1) for part in watched], axis=1)
    return 1.0 - ended


def _risk_in_steps(model: dict, values: np.ndarray, at: float) -> np.ndarray:
    """The logarithm of the hazard that has gathered by this moment."""
    place = _place_at(model["curve"], [at])
    left = _left_in_steps(model, values, place if place[0] > 0 else np.ones(1))[:, 0]
    return np.log(np.maximum(-np.log(np.maximum(left, 1e-300)), _LEAST_HAZARD))


def _steps_over_time(model: dict, values: np.ndarray, times: list[float]) -> np.ndarray:
    risk = _risk_in_steps(model, values, times[0]) - model["curve"]["center"]
    return np.column_stack([risk, _left_in_steps(model, values, _place_at(model["curve"], times))])


def watched_share(time: np.ndarray, event: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Kaplan-Meier: moments at which `event` is 1, and the share for which it had not happened right after each."""
    moments, place = np.unique(time, return_inverse=True)
    ends, seen = np.bincount(place), np.bincount(place, event)
    left = len(time) - np.append(0, np.cumsum(ends)[:-1])
    share = np.cumprod(1 - seen / left)
    keep = seen > 0
    return moments[keep], share[keep]


def shares_of(time: np.ndarray, codes: np.ndarray, count: int | None = None) -> tuple[np.ndarray, np.ndarray]:
    """Aalen-Johansen: the moments at which something ended, and the share of rows that each of the outcomes 1, 2, ...
    had ended right after each. Code 0 is a row that was only watched until then."""
    count = count or int(codes.max(initial=1))
    moments, place = np.unique(time, return_inverse=True)
    left = len(time) - np.append(0, np.cumsum(np.bincount(place))[:-1])
    each = np.stack([np.bincount(place, codes == k, len(moments)) for k in range(1, count + 1)])
    ended = each.sum(axis=0)
    before = np.append(1.0, np.cumprod(1 - ended / left)[:-1])  # nothing had happened yet just before
    keep = ended > 0
    return moments[keep], np.cumsum(before * each / left, axis=1)[:, keep]


def _still_watched(time: np.ndarray, event: np.ndarray) -> Callable:
    """The share of rows whose watching has not stopped for other reasons, just before (or at) each moment. Rows that
    stand for the ones that were lost get their weight from it."""
    moments, place = np.unique(time, return_inverse=True)
    ends, seen = np.bincount(place), np.bincount(place, event)
    left = len(time) - np.append(0, np.cumsum(ends)[:-1]) - seen  # it happens first, then the watching stops
    lost = np.divide(ends - seen, left, out=np.zeros(len(ends)), where=left > 0)
    share = np.append(1.0, np.cumprod(1 - lost))
    return lambda at, side="left": share[np.searchsorted(moments, at, side=side)]


def _count_below(codes: np.ndarray, upto: np.ndarray, limits: np.ndarray) -> np.ndarray:
    """For each question, how many of the first `upto` codes are below `limits`. It looks at one bit after the other,
    so a million rows take a second and not a day."""
    found, low, high = np.zeros(len(upto), dtype=np.int64), np.zeros(len(upto), dtype=np.int64), upto.copy()
    for bit in reversed(range(int(max(codes.max(initial=0), limits.max(initial=0))).bit_length())):
        one = (codes >> bit) & 1
        zeros = np.append(0, np.cumsum(1 - one))
        above = (limits >> bit) & 1 == 1
        a, b = zeros[low], zeros[high]
        found += np.where(above, b - a, 0)
        low, high = np.where(above, zeros[-1] + low - a, a), np.where(above, zeros[-1] + high - b, b)
        codes = np.concatenate([codes[one == 0], codes[one == 1]])
    return found


def concordance(
    time: np.ndarray, event: np.ndarray, risk: np.ndarray, weight: np.ndarray | None = None
) -> float | None:
    """Of all pairs in which it is known who came first, the share where that row also had the higher risk. Equal risks
    count half (Harrell). `weight` counts each row that it happened to. None: there is no such pair."""
    order = np.lexsort((event, -time))  # the longest first; at the same time, those still being watched
    t, e, codes = (
        time[order],
        event[order] == 1,
        np.unique(risk[order], return_inverse=True)[1].astype(np.int64),
    )
    first = np.searchsorted(-t, -t, side="left")  # start of the rows with the same time
    waiting = np.append(0, np.cumsum(~e))
    end = np.searchsorted(-t, -t, side="right")
    later = (first + waiting[end] - waiting[first])[e]
    below = _count_below(codes, later, codes[e])
    equal = _count_below(codes, later, codes[e] + 1) - below
    count = np.ones(len(later)) if weight is None else weight[order][e]
    pairs = float((count * later).sum())
    return float((count * (below + equal / 2)).sum() / pairs) if pairs else None


def happened_by(actual: np.ndarray, chance: np.ndarray, at: float) -> dict[str, float]:
    """How well the chances for one moment separate and fit: the AUC and the Brier score. Rows that were lost before it
    are not judged; similar rows that were watched for longer count for them. Where something else ended it by then, it
    is known that it did not happen."""
    time, event = actual[:, 0], actual[:, 1]
    if np.isnan(chance).any():
        return {}
    ended = np.maximum(event, actual[:, 3] > 0) if actual.shape[1] > 3 else event
    share = _still_watched(time, ended)
    yes, no = (time <= at) & (event == 1), time > at
    otherwise = (time <= at) & (ended == 1) & (event != 1)
    if not no.any() or share(at, "right") <= 0:
        return {}
    weight = 1 / share(time[yes])
    said = chance[yes]
    out = {"brier": float(((1 - said) ** 2 * weight).sum() + (chance[no] ** 2).sum() / share(at, "right"))}
    if otherwise.any():
        out["brier"] += float((chance[otherwise] ** 2 / share(time[otherwise])).sum())
    out["brier"] /= len(time)
    if yes.any():
        others = np.sort(chance[no])
        rank = np.searchsorted(others, said, side="left") + np.searchsorted(others, said, side="right")
        if otherwise.any():
            order = np.argsort(chance[otherwise])
            others, much = chance[otherwise][order], (1 / share(time[otherwise]))[order]
            gathered = np.append(0.0, np.cumsum(much)) * share(at, "right")
            rank = rank + sum(
                gathered[np.searchsorted(others, said, side=side)] for side in ("left", "right")
            )
            out["auc"] = float((weight * rank).sum() / 2 / (no.sum() + gathered[-1]) / weight.sum())
        else:
            out["auc"] = float((weight * rank).sum() / 2 / len(others) / weight.sum())
    return out


def scores_over_time(actual: np.ndarray, predicted: np.ndarray, times: list[float]) -> list[dict]:
    """`happened_by` for the spread of times, as far as enough rows were watched."""
    out = []
    for i, at in enumerate(times[1:], 2):
        if (actual[:, 0] > at).mean() >= _LEAST_WATCHED and (
            found := happened_by(actual, 1 - predicted[:, i], at)
        ):
            out.append({"time": float(at), **found})
    return out


def _score_times(actual: np.ndarray, predicted: np.ndarray, times: list[float], only: str | None) -> dict:
    time, event, risk = actual[:, 0], actual[:, 1], predicted[:, 0]
    out: dict[str, float | None] = {}
    if only in (None, "concordance"):
        out["concordance"] = concordance(time, event, risk)
    if only in (None, "concordance_uno"):
        early = np.where(time < times[-1], event, 0.0)  # late pairs rest on few rows, so they are left out
        weight = 1 / np.maximum(_still_watched(time, event)(time), 1e-12) ** 2
        out["concordance_uno"] = concordance(time, early, risk, weight)
    if only in (None, "concordance_within") and np.isfinite(actual[:, 2]).all():
        parts = [np.flatnonzero(actual[:, 2] == g) for g in np.unique(actual[:, 2])]
        found = [concordance(time[p], event[p], risk[p]) for p in parts]
        found = [c for c in found if c is not None]
        out["concordance_within"] = float(np.mean(found)) if found else None
    if only in (None, "auc_by_time", "brier_by_time"):
        at = happened_by(actual, 1 - predicted[:, 1], times[0])
        out |= {f"{name}_by_time": value for name, value in at.items()}
    if only in (None, "brier_integrated"):
        steps = scores_over_time(actual, predicted, times)
        if len(steps) > 1:
            at, brier = (np.array([s[k] for s in steps]) for k in ("time", "brier"))
            out["brier_integrated"] = float(np.trapezoid(brier, at) / (at[-1] - at[0]))
        elif steps:
            out["brier_integrated"] = steps[0]["brier"]
    return {name: value for name, value in out.items() if value is not None}


def chances_at(
    fitted: dict, df: pl.DataFrame, times: list[float], mask: np.ndarray | None = None
) -> np.ndarray:
    """The chance that it has not happened yet at each of these times, one row per row."""
    return _answer(fitted, {**fitted["spec"], "times": list(times)}, df, mask)[0][:, 1:]


def usual_time(fitted: dict, df: pl.DataFrame) -> np.ndarray:
    """The time by which it has happened with a chance of one half. No number where the chance stays below that for as
    long as anyone was watched."""
    parts = members_of(fitted) or [fitted]
    moments = np.unique(np.concatenate([p["model"]["curve"]["times"] for p in parts]))
    if len(moments) > 200:
        moments = moments[np.unique(np.linspace(0, len(moments) - 1, 200).astype(int))]
    out = []
    for i in range(0, max(df.height, 1), 20_000):
        gone = chances_at(fitted, df[i : i + 20_000], moments.tolist()) <= 0.5
        out.append(np.where(gone.any(axis=1), moments[gone.argmax(axis=1)], np.nan))
    return np.concatenate(out)


def ask_under_way(fitted: dict, since: str, ahead: float | None = None) -> dict:
    """The same model, asked about rows that have been there for a while: `since` is the column with the time so far, and
    the answer is the chance that it happens within the next `ahead`. Usually that is the time of the model."""
    spec = fitted["spec"]
    if not is_survival(spec):
        raise PipelineError(
            "Only a model of the time until something happens can be asked about rows already under way.",
            "usage",
        )
    if no_chances(spec):
        raise PipelineError(
            "This model gives a risk but no chances, because something else ends many rows first.", "usage"
        )
    ahead = float(spec["times"][0] if ahead is None else ahead)
    if not np.isfinite(ahead) or ahead <= 0:
        raise PipelineError("How far ahead must be a time above 0.", "usage")
    if since in (spec["target"], spec["event"]["column"]):
        raise PipelineError(
            f"'{since}' is what the model learned from. Choose the column with the time each new row has been there."
        )
    if (kind := spec["inputs"].get(since)) and kind not in NUMERIC_TYPES - SIGNED_TYPES:
        raise PipelineError(f"'{since}' is not a number, so it cannot say how long a row has been there.")
    if ahead > longest_watched(fitted):
        raise PipelineError(
            f"Nothing is known about {ahead:g}: no training row was watched longer than {longest_watched(fitted):g}.",
            "usage",
        )
    inputs = {**spec["inputs"], since: kind or "number"}
    asked = {**spec, "inputs": inputs, "under_way": {"since": since, "ahead": ahead}}
    if since in spec.get("unread", ()):  # the model does not read it, but the question does
        asked["unread"] = [c for c in spec["unread"] if c != since]
    return {**fitted, "spec": asked}


def longest_watched(fitted: dict) -> float:
    """The longest time that a training row was watched. Models from before this was kept know the last event."""
    kept = fitted["spec"].get("longest")
    return kept or max(p["model"]["curve"]["times"][-1] for p in members_of(fitted) or [fitted])


def _whatever_ends_it(model: dict) -> dict | None:
    """The same model, asked when anything at all happens. None where only the outcome itself can end a row."""
    if model["kind"] == "stack":
        members = [_whatever_ends_it(m["model"]) for m in model["members"]]
        if not any(members):
            return None
        return {
            **model,
            "members": [
                {**m, "model": other or m["model"]}
                for m, other in zip(model["members"], members, strict=True)
            ],
        }
    return {**model, "outcomes": 1} if model["kind"] == "steps" and model["outcomes"] > 1 else None


def _chance_from_here(fitted: dict, df: pl.DataFrame) -> np.ndarray:
    """The chance that it happens within the next while, for rows to which nothing has happened so far: neither the
    outcome nor anything else that ends a row. No number where the time so far is unknown, or where nobody was watched
    that long."""
    asked = fitted["spec"]["under_way"]
    since = df[asked["since"]].cast(pl.Float64).fill_null(np.nan).to_numpy()
    until, known = since + asked["ahead"], np.zeros(df.height, bool)
    np.logical_and(since >= 0, until <= longest_watched(fitted), out=known)
    parts = members_of(fitted) or [fitted]  # between these moments the curves are flat
    moments = np.unique(np.concatenate([p["model"]["curve"]["times"] for p in parts]))
    anything, out = _whatever_ends_it(fitted["model"]), np.full(df.height, np.nan)
    for i in range(0, df.height, 5_000):
        rows = np.flatnonzero(known[i : i + 5_000])
        if not len(rows):
            continue
        some, each, first = df[i : i + 5_000][rows], np.arange(len(rows)), np.ones(len(rows))
        still = np.column_stack([first, chances_at(fitted, some, moments.tolist())])
        begun = np.searchsorted(moments, since[i + rows], side="right") * (since[i + rows] > 0)
        now, then = still[each, begun], still[each, np.searchsorted(moments, until[i + rows], side="right")]
        here = now  # the chance to have got this far
        if anything:
            left = chances_at({**fitted, "model": anything}, some, moments.tolist())
            here = np.column_stack([first, left])[each, begun]
        out[i + rows] = np.where(here > 0, (now - then) / np.where(here > 0, here, 1.0), np.nan)
    return out


def survival_columns(spec: dict) -> dict[str, str]:
    """Names of the columns with predictions: the risk, the chance by the chosen time and the usual time."""
    target = spec["target"]
    if no_chances(spec):
        return {"risk": f"{target}_risk"}
    if asked := spec.get("under_way"):  # the usual time is counted from the start, so it says nothing here
        return {"risk": f"{target}_risk", "chance": f"{spec['event']['column']}_within_{asked['ahead']:.12g}"}
    by = f"{spec['event']['column']}_by_{spec['times'][0]:.12g}"
    return {"risk": f"{target}_risk", "chance": by, "median": f"{target}_median"}


def _survival_table(fitted: dict, df: pl.DataFrame, values: np.ndarray, output: str) -> list[pl.Series]:
    names, out = survival_columns(fitted["spec"]), []
    if fitted["spec"].get("under_way"):
        chance = pl.Series(names["chance"], _chance_from_here(fitted, df)).fill_nan(None)
        risk = pl.Series(names["risk"], np.exp(np.minimum(values[:, 0], 700)))
        return [chance, risk] if output == "both" else [chance]
    if output in ("label", "both") or "chance" not in names:
        out.append(pl.Series(names["risk"], np.exp(np.minimum(values[:, 0], 700))))
    if "chance" not in names:
        return out
    if output in ("probability", "both"):
        out.append(pl.Series(names["chance"], 1 - values[:, 1]))
    if output == "both":
        out.append(pl.Series(names["median"], usual_time(fitted, df)).fill_nan(None))
    return out


# ---------------------------------------------------------------- whole pipeline


def rename_outcomes(column: pl.Series, names: dict[str, str] | None) -> pl.Series:
    """The outcomes under their new names, each looked up once. An empty name stands for unknown, so it becomes a blank.
    Whole numbers stay numbers as long as every new name is one."""
    if not names:
        return column
    out = column.cast(pl.String).replace(names)
    out = out.set(out == "", None).alias(column.name)
    if column.dtype.is_integer():
        with contextlib.suppress(pl.exceptions.PolarsError):
            numbers = out.cast(column.dtype)
            if (numbers.cast(pl.String) == out).all():
                return numbers
    return out


def is_multiclass(spec: dict) -> bool:
    return len(spec.get("classes") or []) > 2


def encode_target(column: pl.Series, spec: dict) -> np.ndarray:
    """Target as numbers: 0/1 for two classes, the position in `classes` for more, or the (optionally
    logged) value for regression."""
    if is_multiclass(spec):
        names = pl.Series(spec["classes"], dtype=pl.String)
        numbers = pl.Series(range(len(names)), dtype=pl.Float64)
        return column.cast(pl.String).replace_strict(names, numbers).to_numpy()
    if spec["task"] == "classification":
        return (column.cast(pl.String) == spec["classes"][1]).cast(pl.Float64).to_numpy()
    y = column.cast(pl.Float64).to_numpy()
    if spec.get("log_target"):
        if y.min() <= -1:
            raise PipelineError("A log target needs values above -1.")
        return np.log1p(y)
    return to_scale(y, spec["scaled"]) if spec.get("scaled") else y


def decode(values: np.ndarray, spec: dict, model: dict | None = None) -> np.ndarray:
    """The answers of a model in the units of the target. `model` holds the scale it learned on, if it has one."""
    if spec["task"] != "regression":
        return values
    if target := (model or {}).get("target"):
        return from_scale(values + target["shift"], target)
    if not spec.get("log_target"):
        return values
    with np.errstate(over="ignore"):  # an answer without end is left blank later, and counted
        return np.expm1(values)


# ---- a target on another scale

SCALES = ["none", "log", "both_sides", "share", "lists"]
SCALE_WORDS = {
    "none": "as it is",
    "log": "logarithm",
    "both_sides": "both sides of 0",
    "share": "share between 0 and 1",
    "lists": "differences within each list",
}
ANSWERS = ["average", "middle"]
FEW_TO_CORRECT = 100  # rows below which the average of the real values is itself a guess


def check_target_scale(asked: Any, metric: str = "rmse") -> dict | None:
    """The scale a target is learned on and what the answers stand for, or nothing when it is learned as it is."""
    if not asked:
        return None
    asked = {"scale": asked} if isinstance(asked, str) else asked
    if not isinstance(asked, dict) or set(asked) - {"scale", "answer"}:
        raise PipelineError(
            'target_scale is a scale such as "log", or settings such as {"scale": "log", "answer": "average"}.'
        )
    usual = "average" if metric in ("rmse", "r2") else "middle"
    scale, answer = asked.get("scale") or "none", asked.get("answer") or usual
    if scale not in SCALES:
        raise PipelineError(f"The scale of the target must be one of: {', '.join(SCALES)}.")
    if answer not in ANSWERS:
        raise PipelineError(f"The answer must be one of: {', '.join(ANSWERS)}.")
    if scale == "none" and (answer == "middle" or not asked.get("answer")):
        return None
    if scale == "lists":  # only the order counts, so there is no sum to put right
        answer = "middle"
    return {"scale": scale, "answer": answer}


def check_scaled_goal(spec: dict, chosen: bool = True) -> None:
    """Refuse a goal that already works with ratios, and the average of a model that aims for a level.

    `chosen` says that somebody asked for the average, so it is not quietly left out."""
    wanted = spec.get("target_scale")
    if not wanted:
        return
    params = spec["params"]
    parts = (
        [{**spec, "model": kind_of(m), "params": member_params(params, m)} for m in params["models"]]
        if spec["model"] == "stack"
        else [spec]
    )
    for goal, _ in map(goal_of, parts):
        if goal in ("percentage", *LOG_OBJECTIVES) and wanted["scale"] != "none":
            raise PipelineError(
                f"{goal} already works with ratios. Learn the target as it is, or choose another objective."
            )
        if goal == "quantile" and wanted["answer"] == "average" and chosen:
            raise PipelineError(
                "A model for a level (quantile) answers with that level, not with the average. Use answer=middle."
            )


def near_the_middle(spec: dict) -> bool:
    """Whether a model answers with something near the middle of the values, and not with their average."""
    if spec["model"] == "stack":
        params = spec["params"]
        return any(
            near_the_middle({**spec, "model": kind_of(m), "params": member_params(params, m)})
            for m in params["models"]
        )
    return spec["model"] == "svm" or goal_of(spec)[0] in ("absolute", "huber")


def misfits(y: np.ndarray, scale: str) -> str | None:
    """Why these values do not fit a scale, with what fits instead."""

    def some(count: int, one: str, many: str) -> str:
        return f"1 value {one}" if count == 1 else f"{count:,} values {many}"

    zeros, below = int((y == 0).sum()), int((y < 0).sum())
    if scale == "log" and (zeros or below):
        said = [*([some(zeros, "is 0", "are 0")] if zeros else [])]
        said += [some(below, "is below 0", "are below 0")] if below else []
        return (
            f"The logarithm needs values above 0, but {' and '.join(said)}. Use both sides of 0 (both_sides)."
        )
    if scale == "share" and (out := int(((y <= 0) | (y >= 1)).sum())):
        return (
            f"A share must lie between 0 and 1, but {some(out, 'does', 'do')} not. Learn the target as it is, or "
            "divide percentages by 100."
        )
    return None


def learn_scale(y: np.ndarray, scale: str) -> dict:
    """What a scale needs to know about the values learned from: their usual size, and whether any is below 0."""
    if why := misfits(y, scale):
        raise PipelineError(why)
    out: dict[str, Any] = {"scale": scale}
    if scale == "both_sides":
        sizes = np.abs(y[y != 0])
        out["unit"] = float(np.median(sizes)) if len(sizes) else 1.0
        out["least"] = 0.0 if y.min() >= 0 else None
    return out


def to_scale(y: np.ndarray, target: dict) -> np.ndarray:
    scale = target["scale"]
    with np.errstate(divide="ignore", invalid="ignore"):
        if scale == "log":
            return np.log(y)
        if scale == "both_sides":
            return np.arcsinh(y / target["unit"])
        return np.log(y / (1 - y)) if scale == "share" else y


def from_scale(values: np.ndarray, target: dict) -> np.ndarray:
    scale = target["scale"]
    with np.errstate(over="ignore"):  # an answer without end is left blank later, and counted
        if scale == "log":
            return np.exp(values)
        if scale == "both_sides":
            out = target["unit"] * np.sinh(values)
            return out if target["least"] is None else np.maximum(out, target["least"])
        return 1 / (1 + np.exp(-values)) if scale == "share" else values


def _fit_on_scale(df: pl.DataFrame, spec: dict, mask: np.ndarray | None, state: list[dict] | None) -> dict:
    """Learn the target on another scale, and make the answers average what the real values average.

    A model that is right in the middle of the logarithms is too low on average, because the errors above weigh more.
    So one number is added on the learned scale. It comes from rows of the training part that the model had not seen:
    on its own training rows a tree looks better than it is. The rows a run is scored on never take part."""
    wanted = spec["target_scale"]
    y = np.asarray(real_values(df, spec, mask))
    target = learn_scale(y, wanted["scale"])
    inner = {**spec, "scaled": target}
    held: list[tuple] = []
    if wanted["scale"] == "none" and not near_the_middle(spec):
        return _fit_part(df, inner, mask, state)
    if spec["model"] == "stack":
        part = _fit_stack(df, inner, mask, real_values(df, inner, mask), held)
    else:
        part = _fit_part(df, inner, mask, state)
    model = part["model"]
    model["target"] = {**target, "answer": "middle", "shift": 0.0}
    goal = goal_of(spec)[0] if spec["model"] != "stack" else None
    if wanted["answer"] != "average" or goal in ("quantile", "range"):
        return part
    model["target"]["answer"] = "average"
    if not held:
        held = _held_answers(df, inner, mask, model)
    if not held:
        model["notes"].append(
            "There were too few rows to check the average of the answers, so they stay near the middle and their sum is "
            "probably too low."
        )
        return part
    said, learned, weight = (np.concatenate(some) for some in zip(*held, strict=True))
    real = from_scale(learned, target)
    # An answer far beyond anything learned would decide the correction of all others.
    far = to_scale(y, target)
    said = (
        np.clip(said, far.min() - np.log(10), far.max() + np.log(10)) if target["scale"] != "none" else said
    )
    model["target"] |= {"shift": _shift(said, real, weight, target), "rows": len(real)}
    top = np.sort(np.abs(real))[::-1]
    if len(real) < FEW_TO_CORRECT or top[: max(1, len(top) // 100)].sum() > top.sum() / 2:
        why = "few rows" if len(real) < FEW_TO_CORRECT else "a few very large values"
        model["notes"].append(
            f"The correction is uncertain. The average of the answers was set by {why}, so check sums on new rows."
        )
    return part


def _held_answers(df: pl.DataFrame, spec: dict, mask: np.ndarray | None, model: dict) -> list[tuple]:
    """What models like this one say about training rows they had not seen, the real values, and what each row counts."""
    places = np.arange(df.height) if mask is None else np.flatnonzero(mask)
    if "trees" in model and "patience" in spec["params"]:  # they stay as many as the model has
        spec = {**spec, "params": {**spec["params"], "n_estimators": model["trees"]}}
    y, rows, out = real_values(df, spec, mask), learned_weights(df, spec, mask), []
    try:
        whole = inner_folds(df, spec, mask, 5)
    except PipelineError as error:
        if error.code != "too_few_rows":
            raise
        return []
    for learn, check in whole if len(y) < ONE_CHECK_ROWS else whole[-1:]:
        here, there = (np.isin(np.arange(df.height), places[some]) for some in (learn, check))
        try:
            said = _answer(_fit_part(df, spec, here), spec, df, there)[0]
        except PipelineError as error:
            if error.code != "too_few_rows":
                raise
            continue
        out.append((said, y[check], np.ones(len(said)) if rows is None else rows[check]))
    return out


def _shift(said: np.ndarray, real: np.ndarray, weight: np.ndarray, target: dict) -> float:
    """The number that gives the answers the average of the real values."""
    share = weight / weight.sum()
    wanted = float(share @ real)
    if target["scale"] == "none":
        return wanted - float(share @ said)
    if target["scale"] == "log":
        top = float(said.max())
        return float(np.log(wanted) - np.log(share @ np.exp(said - top)) - top)
    from scipy.optimize import brentq

    def off(shift: float) -> float:
        return float(share @ from_scale(said + shift, target)) - wanted

    reach = 1.0
    while off(-reach) > 0 or off(reach) < 0:
        reach *= 2
        if reach > 64:  # all values are the same, or as good as
            return 0.0
    return float(brentq(off, -reach, reach, xtol=1e-12))


def _split_again(
    df: pl.DataFrame, spec: dict, mask: np.ndarray | None, k: int, seed: int | None = None
) -> list:
    """`inner_folds`, with another seed for each of several models."""
    return inner_folds(df, spec if seed is None else {**spec, "seed": seed}, mask, k)


def inner_folds(df: pl.DataFrame, spec: dict, mask: np.ndarray | None, k: int) -> list:
    """Split the training rows again, in the way of the main split: groups stay whole, time goes forward."""
    split = {"strategy": "random", **spec.get("split", {}), "test_size": 0, "seed": spec["seed"]}
    alike = (
        spec["event"]["column"] if is_survival(spec) else spec["target"]
    )  # what a stratified split keeps even
    wanted = {alike, *(split[r] for r in ("group", "time") if r in split)}
    rows = df.select(sorted(wanted))
    rows = rows if mask is None else rows.filter(pl.Series(mask))
    ways = [split["strategy"], *(["random"] if split["strategy"] == "stratified" else [])]
    for strategy in ways:  # a class can be too rare to be in every part
        for folds in range(k, 1, -1):
            again = {**split, "strategy": strategy, "folds": folds}
            try:
                return fold_masks(assign_folds(rows, again, alike), again)
            except PipelineError:
                continue
    raise PipelineError(
        f"{MODELS[spec['model']]['label']}: this model splits its training rows again to check itself, and "
        "there are too few rows, groups or moments for that. Use a simpler model, or fewer folds.",
        "too_few_rows",
    )


def _fit_part(
    df: pl.DataFrame,
    spec: dict,
    mask: np.ndarray | None,
    state: list[dict] | None = None,
    made: dict | None = None,
    checked: Any = None,
) -> dict:
    """Preparation and model, learned from the training rows.

    `made` holds the prepared rows of these same training rows, for the next model that prepares them alike.
    `checked` is for survival in a stack: the risks that `_settle` needs, or False when only the order of the rows
    matters."""
    if spec.get("target_scale") and "scaled" not in spec and spec["model"] != "baseline":
        return _fit_on_scale(df, spec, mask, state)
    y = real = np.asarray(real_values(df, spec, mask))
    if is_survival(spec):
        if not y[:, 1].any():
            raise PipelineError(
                "It did not happen to any of the training rows, so there is nothing to learn. Use fewer folds."
            )
        y = learning_signal(real)
    if spec["task"] == "classification" and len(np.unique(y)) < 2:
        raise PipelineError("The training rows contain only one class.")
    if spec["model"] == "stack":
        return _fit_stack(df, spec, mask, real)
    classes, seen, outcomes = 1, None, None
    if is_multiclass(spec):
        # A group or time split can keep a class out of the training rows. The model learns the others.
        seen, y = np.unique(y, return_inverse=True)
        classes, outcomes = len(seen), [spec["classes"][int(c)] for c in seen]
    rows = learned_weights(df, spec, mask)
    alike = reads_like(spec["model"])
    state, x = (made or {}).get(alike, (state, None))
    if state is None:
        prep = {} if spec["model"] == "baseline" else spec["prep"]
        options = {"classes": classes, "outcomes": outcomes, "seed": spec["seed"], "threads": spec["threads"]}
        options["weight"] = rows
        if spec["model"] == "custom_network":
            options["needed"] = network_engine().reads(spec)
        options["directed"] = tuple(spec.get("directions") or ())
        options["later"] = (spec.get("split") or {}).get("strategy") == "time"
        state = fit_prep(df, spec["features"], prep, spec["model"], mask, y, **options)
    groups = (spec.get("split") or {}).get("group")
    groups = df[groups] if groups in df.columns else None
    if groups is not None and mask is not None:
        groups = groups.filter(pl.Series(mask))
    if x is None:
        x = training_matrix(
            df, state, mask, y, classes=classes, groups=groups, seed=spec["seed"], weight=rows
        )
    if made is not None and x.size <= KEPT_CELLS:
        made[alike] = state, x

    inner = partial(_split_again, df, spec, mask)

    if is_survival(spec):
        if spec["model"] == STEP_TREES and x.shape[1]:
            return {
                "prep": state,
                "model": _fit_steps(
                    spec["params"], x, real, state, spec["seed"], spec["threads"], inner, spec["times"][0]
                ),
            }

        def learn(some: np.ndarray, truth: np.ndarray) -> dict:
            return fit_model(
                *(
                    spec["model"],
                    "survival",
                    spec["params"],
                    some,
                    truth,
                    state,
                    spec["seed"],
                    spec["threads"],
                )
            )

        model = learn(x, real)
        # A Cox model with at least 10 events per column is not too bold, and the plain one stays as in the textbooks.
        plenty = not spec["params"].get("alpha", 1) or real[:, 1].sum() >= 10 * x.shape[1]
        sure = spec["model"] == "baseline" or not x.shape[1] or (spec["model"] == "cox" and plenty)
        if checked is None and not sure:
            try:
                checked = _checked_risk(spec["model"], x, real, learn, inner)
            except PipelineError:
                model["notes"].append("There were too few rows to check how bold the chances are.")
        _settle(model, x, real, checked if isinstance(checked, np.ndarray) else None)
        if spec["model"] == "baseline" and real.shape[1] > 3 and (real[:, 3] > 1).any():
            _share_for_all(model, real)
        return {"prep": state, "model": model}
    made = None
    if spec.get("smote") and spec["model"] != "baseline" and x.shape[1]:
        x, y, rows, made = _with_made_up_rows(df, spec, mask, state, x, y, rows, max(2, classes), groups)
        plain = inner

        def inner(k: int, seed: int | None = None) -> list:
            return made.split(plain(k, seed=seed))

    settings = (spec["model"], spec["task"], spec["params"], x, y, state, spec["seed"], spec["threads"])
    ways = _ways(spec, state)
    outcome = sample_weights(spec, y, seen, rows)
    weight, odds = _both(outcome, rows), _odds(outcome, y, made)
    if spec["model"] == "custom_network" and x.shape[1]:
        model = network_engine().fit(spec, x, y, state, classes, inner, weight, rows, odds)
    else:
        more = {
            "weight": weight,
            "fair": corrects(spec, classes, y, rows),
            "rows": rows,
            "odds": odds,
            "ways": ways,
        }
        model = _fit_seeds(spec.get("seeds", 1), None, *settings, classes, inner=inner, **more)
    if spec["task"] == "classification":
        _correct_chances(df, spec, mask, model, settings, classes, inner, outcome, rows, made)
    model.setdefault("notes", []).extend(_about_ways(spec, state, ways))
    if seen is not None:
        model["seen"] = seen.astype(int).tolist()
    if (
        spec["model"] in ("svm", "neural_network", "custom_network")
        and scale_of({**DEFAULT_PREP, **spec["prep"]}) == "off"
    ):
        model["notes"].append("The numbers were not scaled. This kind of model usually needs scaling.")
    if alone := {s["name"]: s["alone"] for s in state if s.get("alone")}:
        few = "One value decides" if max(alone.values()) == 1 else "A few extreme values decide"
        model.setdefault("notes", []).append(
            f"{few} the scale of {', '.join(list(alone)[:5])}. Set limits for extreme numbers."
        )
    return {"prep": state, "model": model}


# ---- made-up rows for a rare outcome (SMOTE)

SMOTE = {"neighbours": 5, "share": 1.0}  # rows of a rare outcome, compared with those of the most common one
MOST_MADE = 2_000_000
PARENT_ROWS = 20_000  # rows of an outcome among which neighbours are looked for


def check_smote(smote: Any) -> dict | None:
    """The settings for made-up rows, or nothing when there shall be none."""
    if smote in (None, False):
        return None
    asked = {} if smote is True else smote
    if not isinstance(asked, dict) or set(asked) - set(SMOTE):
        raise PipelineError("smote must be true, or settings such as {'neighbours': 5, 'share': 1.0}.")
    out = {**SMOTE, **asked}
    near, share = out["neighbours"], out["share"]
    if isinstance(near, float) and near.is_integer():  # some programs send every number with a decimal point
        near = int(near)
    if isinstance(near, bool) or not isinstance(near, int) or not 1 <= near <= 50:
        raise PipelineError("neighbours must be a whole number from 1 to 50.")
    if isinstance(share, bool) or not isinstance(share, int | float) or not 0 < share <= 1:
        raise PipelineError(
            "share must be above 0 and at most 1: the rows of a rare outcome, compared with those of the most common one."
        )
    return {"neighbours": near, "share": float(share)}


def smote_counts(spec: dict, codes: np.ndarray, count: int) -> tuple[np.ndarray, np.ndarray]:
    """Real and made-up rows of each outcome, for these training rows."""
    real = np.bincount(codes.astype(int), minlength=count)
    return real, np.where(real > 0, np.maximum(int(spec["smote"]["share"] * real.max()) - real, 0), 0)


def smote_shares(spec: dict, codes: np.ndarray, rows: np.ndarray | None = None) -> np.ndarray:
    """How many times as often each outcome is seen while the model learns. A made-up row counts as much as an
    average one of its outcome, so weights of the rows do not change this."""
    real, made = smote_counts(spec, codes, 2)
    return (real + made) / np.maximum(real, 1)


def _real_rows(learn: np.ndarray, n: int, real: int) -> np.ndarray:
    """The rows of `learn` that were not made up, as numbers of rows."""
    at = np.arange(n)[learn]
    return at[at < real]


class _MadeUp:
    """Which rows behind the real ones were made up, and from which two. Rows that are left out to check a model take
    their made-up rows with them."""

    def __init__(self, n: int, parents: np.ndarray, codes: np.ndarray, spec: dict, count: int):
        self.n, self.parents, self.codes, self.spec, self.count = n, parents, codes, spec, count
        real, made = smote_counts(spec, codes[:n], count)
        self.worth = (real + made) / np.maximum(real, 1)

    def take(self, learn: np.ndarray) -> tuple[np.ndarray, _MadeUp]:
        """The rows to learn from, when only these real ones may be known: as numbers of rows, the real ones first."""
        real = np.flatnonzero(learn)
        place = np.full(self.n, -1)
        place[real] = np.arange(len(real))
        whole = (place[self.parents] >= 0).all(axis=1)
        _, need = smote_counts(self.spec, self.codes[real], self.count)
        chosen = [np.zeros(0, dtype=int)]
        for c in np.flatnonzero(need):
            own = np.flatnonzero(whole & (self.codes[self.n :] == c))
            if len(own):  # some are used twice where too few have both parents here, so that the shares stay
                chosen.append(np.resize(own, need[c]))
        made = np.concatenate(chosen)
        within = _MadeUp(
            len(real),
            place[self.parents[made]],
            self.codes[np.r_[real, self.n + made]],
            self.spec,
            self.count,
        )
        return np.r_[real, self.n + made], within

    def split(self, folds: list) -> list:
        return [(self.take(learn)[0], np.flatnonzero(check)) for learn, check in folds]


def _split_made_up(made: _MadeUp, again: Callable, k: int, seed: int | None = None) -> list:
    return made.split(again(k, seed=seed))


def _with_made_up_rows(
    df: pl.DataFrame,
    spec: dict,
    mask: np.ndarray | None,
    state: list[dict],
    x: np.ndarray,
    y: np.ndarray,
    rows: np.ndarray | None,
    count: int,
    groups: pl.Series | None = None,
) -> tuple[np.ndarray, np.ndarray, np.ndarray | None, _MadeUp]:
    """The training rows with made-up ones behind them (SMOTE-NC): each lies between a real row of a rare outcome and
    one of its nearest neighbours with the same outcome.

    The rows are made from the columns as they are read, so every kind of model gets them in its own form. Labels, and
    columns of 0 and 1, are the most frequent among the neighbours. A blank stays blank where the first of the two rows
    has one. Texts and the average target of a label come from that row too; the average was worked out without its own
    answer (`training_matrix`). With `groups`, the two rows belong to different ones."""
    codes, near = y.astype(int), spec["smote"]["neighbours"]
    real, need = smote_counts(spec, codes, count)
    for c in np.flatnonzero(need):
        there = real[c] if groups is None else groups.filter(pl.Series(codes == c)).n_unique()
        if there <= near:
            what = "rows" if groups is None else "groups"
            raise PipelineError(
                f"Made-up rows need at least {near + 1} training {what} of every rare outcome in each fold; one has only "
                f"{there}. Use fewer neighbours or folds, or weights per outcome instead.",
                "too_few_rows",
            )
    if need.sum() > MOST_MADE:
        raise PipelineError(
            f"That would make up {need.sum():,} rows; {MOST_MADE:,} is the limit. Choose a lower share.",
            "too_large",
        )
    whole = df if mask is None else df.filter(pl.Series(mask))
    kinds: dict[str, str] = {}

    def walk(states: list[dict]) -> None:
        for s in states:
            if s["kind"] in ("group", "unusual"):
                walk(s["inner"])
            elif s["kind"] in ("number", "bins", "onehot", "codes", "target", "date"):
                kinds.setdefault(s["name"], s["kind"])

    walk(state)
    numbers: dict[str, np.ndarray] = {}
    labels: dict[str, tuple] = {}
    for name, kind in kinds.items():
        column = whole[name]
        blank = column.is_null().to_numpy()
        if kind in ("number", "bins", "date"):
            values = np.array(_as_float(column), dtype=np.float64)
            values[blank] = np.nan
            if not np.isin(values[np.isfinite(values)], (0.0, 1.0)).all():
                numbers[name] = values
                continue
        text = column.cast(pl.String).fill_null("").to_numpy().astype(str)
        _, first, code = np.unique(text, return_index=True, return_inverse=True)
        if blank.any():  # a blank is no label
            first, code = np.append(first, np.argmax(blank)), np.where(blank, len(first), code)
        labels[name] = first, code, len(first) - 1 if blank.any() else -1
    people = (
        None if groups is None else np.unique(groups.cast(pl.String).fill_null(""), return_inverse=True)[1]
    )
    first, other, shown = _pairs(numbers, labels, codes, need, near, spec["seed"], people)
    rng, columns = np.random.default_rng([spec["seed"], 35]), {}
    gap = rng.random(len(first))
    for name in dict.fromkeys([*kinds, *(c for c in spec["features"] if c in whole.columns)]):
        if name in numbers:
            v = numbers[name]
            new = v[first] + gap * (v[other] - v[first])
            new = np.where(np.isfinite(new), new, v[first])  # stays blank where the first row is blank
            known = v[np.isfinite(v)]
            columns[name] = np.round(new) if (known == np.floor(known)).all() else new
            columns[name] = pl.Series(name, columns[name]).fill_nan(None)
            if whole[name].dtype.is_temporal():  # the preparation asks a date for its weekday
                columns[name] = _from_float(columns[name], whole[name].dtype)
        elif kinds.get(name, "target") != "target":
            columns[name] = whole[name][labels[name][0][shown[name]]]
        else:
            columns[name] = whole[name][first]
    more = apply_prep(pl.DataFrame(columns), state, None, x.dtype.type)[0]
    j = 0
    for s in state:
        width = len(prep_names([s]))
        if s["kind"] == "target":
            more[:, j : j + width] = x[first, j : j + width]
        j += width
    codes = np.r_[codes, codes[first]]
    made = _MadeUp(len(y), np.column_stack([first, other]), codes, spec, count)
    if rows is not None:
        rows = np.r_[rows, (rows[first] + rows[other]) / 2]
        rows = rows / rows.mean()
    return np.asfortranarray(np.vstack([x, more])), np.r_[y, y[first]], rows, made


def _pairs(
    numbers: dict[str, np.ndarray],
    labels: dict[str, tuple],
    codes: np.ndarray,
    need: np.ndarray,
    near: int,
    seed: int,
    people: np.ndarray | None,
) -> tuple[np.ndarray, np.ndarray, dict[str, np.ndarray]]:
    """For each new row: the real row it starts from, the neighbour it moves to, and the most frequent label among the
    neighbours for each column of labels. Numbers are compared in units of their spread, whatever the model is given.
    With `people`, the neighbours of a row belong to others."""
    from scipy import sparse
    from sklearn.neighbors import NearestNeighbors
    from threadpoolctl import threadpool_limits

    z = np.zeros((len(codes), len(numbers)))
    for i, v in enumerate(numbers.values()):
        known = np.isfinite(v)
        if known.any() and (spread := v[known].std()) > 0:
            z[known, i] = (v[known] - v[known].mean()) / spread
    owner = np.arange(len(codes)) if people is None else people
    firsts, others = [np.zeros(0, dtype=int)], [np.zeros(0, dtype=int)]
    shown: dict[str, list] = {name: [np.zeros(0, dtype=int)] for name in labels}
    for c in np.flatnonzero(need):
        rng, own = np.random.default_rng([seed, 34, int(c)]), np.flatnonzero(codes == c)
        # A different label is as far away as the middle spread of the numbers (SMOTE-NC).
        apart = float(np.median(z[own].std(axis=0))) if numbers else 1.0
        parts = [sparse.csr_matrix(z[own])]
        for _, code, _ in labels.values():
            cells = (np.full(len(own), (apart or 1.0) / math.sqrt(2)), (np.arange(len(own)), code[own]))
            parts.append(sparse.csr_matrix(cells, shape=(len(own), int(code.max()) + 1)))
        space = sparse.hstack(parts).tocsr()
        space = space.toarray() if space.shape[1] <= 500 else space
        some = some_rows(len(own), PARENT_ROWS, seed)
        start = rng.integers(0, len(own), need[c])
        asked, back = np.unique(start, return_inverse=True)
        found = np.full((len(asked), near), -1)
        left, wide = np.arange(len(asked)), min(near + 1, len(some))
        with threadpool_limits(1):  # with more threads, equal distances could come in another order
            search = NearestNeighbors().fit(space[some])
            while len(left):  # further out for rows whose nearest ones are their own
                close = some[search.kneighbors(space[asked[left]], wide, return_distance=False)]
                foreign = owner[own[close]] != owner[own[asked[left]]][:, None]
                done = (foreign.sum(axis=1) >= near) | (wide == len(some))
                order = np.argsort(~foreign[done], axis=1, kind="stable")[:, :near]
                rank = np.arange(near) % np.maximum(foreign[done].sum(axis=1), 1)[:, None]
                found[left[done]] = np.take_along_axis(
                    close[done], np.take_along_axis(order, rank[:, : order.shape[1]], axis=1), axis=1
                )
                left, wide = left[~done], min(4 * wide, len(some))
        firsts.append(own[start])
        others.append(own[found[back, rng.integers(0, near, need[c])]])
        for name, (_, code, blank) in labels.items():
            seen, mine = code[own][found], code[own][asked]
            often = (
                (seen[:, :, None] == seen[:, None, :]).sum(axis=2).argmax(axis=1)
            )  # nearest first when even
            label = seen[np.arange(len(asked)), often]
            shown[name].append(np.where((mine == blank) | (label == blank), mine, label)[back])
    return np.concatenate(firsts), np.concatenate(others), {k: np.concatenate(v) for k, v in shown.items()}


def _odds(outcome: np.ndarray | None, y: np.ndarray, made: _MadeUp | None) -> tuple[np.ndarray, int] | None:
    """How much more each outcome counts while a model learns, by weights or by made-up rows, and how many rows are
    real."""
    if made:
        return made.worth, made.n
    if outcome is None:
        return None
    codes = y.astype(int)
    return np.array([outcome[np.argmax(codes == c)] for c in range(max(2, codes.max() + 1))]), len(y)


def _both(outcome: np.ndarray | None, rows: np.ndarray | None) -> np.ndarray | None:
    """The weight of a row for its outcome times the one it has by itself, 1 on average."""
    if outcome is None or rows is None:
        return rows if outcome is None else outcome
    return outcome * rows / (outcome * rows).mean()


WEIGHT = "__weight"  # what each row counts, beside rows that were scored
CALIBRATE = ["auto", "yes", "no"]
CURVE_ROWS = 20  # of each outcome, at least, to learn how chances are corrected
ONE_CHECK_ROWS = 100_000  # from here on, a fifth of the rows is enough for that


LOOSE = ("lightgbm", "xgboost", "catboost", "random_forest", "neural_network", "custom_network")
TIED = 1.1


def corrects(
    spec: dict, classes: int, codes: np.ndarray | None = None, rows: np.ndarray | None = None
) -> bool:
    """Whether the chances of a model are made real shares again.

    With three or more outcomes the most likely one is the answer, and corrected chances would undo the weights there.
    So that is only done when somebody asks for it. Runs from before this existed have no such setting.

    `rows` are the weights that rows have by themselves, and `codes` the outcomes. When rows of one outcome weigh more
    than those of another, trees and networks hold on to them too loosely: a weight of 20 is one row for them, and not
    20 different ones. With weights of 1 and 20, the chances of a forest came out up to 17 points too high."""
    wanted = spec.get("calibrate", "no")
    if wanted != "auto" or uneven(spec):
        return wanted == "yes" or (wanted == "auto" and classes == 1)
    return spec["model"] in LOOSE and _tied(codes, rows)


def _tied(codes: np.ndarray | None, rows: np.ndarray | None) -> bool:
    """Whether the rows of one outcome weigh more on average than those of another."""
    if codes is None or rows is None:
        return False
    count = np.bincount(codes.astype(int))
    each = np.bincount(codes.astype(int), rows)[count > 0] / count[count > 0]
    return bool(each.max() > TIED * each.min())


def _correct_chances(
    df: pl.DataFrame,
    spec: dict,
    mask: np.ndarray | None,
    model: dict,
    settings: tuple,
    classes: int,
    inner: Callable[[int], list],
    weight: np.ndarray | None,
    rows: np.ndarray | None = None,
    made: _MadeUp | None = None,
) -> None:
    """Make chances real shares again, after outcomes counted more or less while the model learned.

    A weighted logistic regression only has the wrong start value, so the weights are divided out. For the others a
    curve on the log-odds is learned, from rows of the training part that the model had not seen, each counting the
    same or by its own weight (`rows`), which stays in the chances: they are shares of what the rows stand for. The rows a run is scored on never take part, and made-up rows
    (`made`) are learned from but never used for the curve."""
    name, _, params, x, y, state, seed, threads = settings
    if name == "baseline" or not x.shape[1]:
        return
    warning = (
        "Some outcomes counted more, or were filled up with made-up rows, while the model learned, so its chances are not real shares: those of a rare outcome are "
        "too high. Use them to rank and to decide, not as probabilities."
    )
    if not corrects(spec, classes, y, rows):
        if weight is not None or made:
            more = " calibrate=yes corrects them, and then the weights hardly change which outcome is the answer."
            model["notes"].append(warning + (more if spec.get("calibrate") == "auto" else ""))
        return
    if name == "svm":  # it has learned such a curve already
        if weight is not None or made:
            model["notes"].append(_CORRECTED)
        return
    places = np.arange(df.height) if mask is None else np.flatnonzero(mask)
    codes, count = y[: len(places)].astype(int), max(2, classes)
    if name == "logistic" and weight is not None:
        worth = np.log([weight[np.argmax(codes == c)] for c in range(count)])
        if classes > 1:
            starts = np.array(model["intercept"]) - worth
            model["intercept"] = (starts - starts.mean()).tolist()
        else:
            model["intercept"] -= float(worth[1] - worth[0])
        model["chances"] = {"way": "odds", "shifts": (worth[0] - worth).tolist()}
        model["notes"].append(_CORRECTED)
        return

    found = np.full((len(codes), *((classes,) if classes > 1 else ())), np.nan)
    trees = model.get("each") or ([model["trees"]] if "trees" in model and "patience" in params else None)
    try:
        whole = inner_folds(df, spec, mask, 5)
        for learn, check in whole if len(codes) < ONE_CHECK_ROWS else whole[-1:]:
            if len(np.unique(codes[learn])) < count:
                continue
            some = np.zeros(df.height, dtype=bool)
            some[places[learn]] = True
            again = partial(_split_again, df, spec, some)
            if made:
                learn, within = made.take(learn)
                again = partial(_split_made_up, within, again)
            much = _both(weight, rows)
            much = None if much is None else much[learn] / much[learn].mean()
            own = None if rows is None else rows[learn] / rows[learn].mean()
            odds = _odds(None if weight is None else weight[learn], y[learn], within if made else None)
            if name == "custom_network":
                part = network_engine().fit(spec, x[learn], y[learn], state, classes, again, much, own, odds)
            else:
                part = _fit_seeds(
                    spec.get("seeds", 1),
                    trees,
                    name,
                    "classification",
                    params,
                    x[learn],
                    y[learn],
                    state,
                    seed,
                    threads,
                    classes,
                    inner=again,
                    weight=much,
                    rows=own,
                    odds=odds,
                    ways=_ways(spec, state),
                )
            if classes > 1:  # how many outcomes the answers have
                part["seen"] = list(range(classes))
            found[check] = predict_model(part, x[: len(codes)][check])
    except PipelineError as error:
        if error.code != "too_few_rows":
            raise
    seen = ~np.isnan(found if found.ndim == 1 else found[:, 0])
    # A forest gives chances of exactly 0 and 1. Half a row more of each outcome keeps their logarithm within reach.
    rows = None if rows is None else rows[: len(codes)]
    curve: dict[str, Any] = {"way": "curve", "rows": int(seen.sum())}
    if model["kind"] == "random_forest":
        curve["soften"] = len(y)
    if np.bincount(codes[seen], minlength=count).min() < CURVE_ROWS:
        few = f"a curve needs {CURVE_ROWS} held-out training rows of every outcome"
        if weight is None and not made:
            model["notes"].append(f"The chances were not corrected: {few}.")
            return
        worth = np.log(made.worth if made else [weight[np.argmax(codes == c)] for c in range(count)])
        model["chances"] = {
            **curve,
            "way": "odds",
            "rows": 0,
            "slope": 1.0,
            "shifts": (worth[0] - worth).tolist(),
        }
        model["notes"].append(
            f"{_CORRECTED} This was done with {'the known shares' if made else 'the weights'} alone and is rougher, because "
            f"{few}."
        )
        return
    curve |= _fit_curve(_log_chances(curve, found[seen]), codes[seen], None if rows is None else rows[seen])
    if not curve["slope"]:
        model["notes"].append(
            "On rows it had not seen, higher chances did not go with more of that outcome. So every row now gets the "
            "average chance. Try other inputs or another model."
        )
    elif weight is not None or made:
        model["notes"].append(_CORRECTED + (_OFF if name in LOOSE else ""))
    elif _tied(codes, rows):
        model["notes"].append(_TIED + (_OFF if name in LOOSE else ""))
    model["chances"] = curve


_OFF = " The average chance can still be one or two percentage points off, above all with few rows."
_TIED = (
    "The rows of one outcome weigh more than those of another, and this kind of model follows such weights only in "
    "part. Its chances were corrected afterwards, on training rows it had not seen."
)
_CORRECTED = (
    "Some outcomes counted more, or were filled up with made-up rows, while the model learned. Its chances were corrected afterwards, so they are real "
    "shares again. A rare outcome then seldom reaches 50%."
)


def _log_chances(curve: dict, values: np.ndarray) -> np.ndarray:
    """The logarithm of each outcome's chance, one column per outcome."""
    if "soften" in curve:
        count = 2 if values.ndim == 1 else values.shape[1]
        values = (values * curve["soften"] + 1 / count) / (curve["soften"] + 1)
    if values.ndim == 1:
        values = np.column_stack([1 - values, values])
    return np.log(np.maximum(values, 1e-16))


def _fit_curve(logs: np.ndarray, codes: np.ndarray, weight: np.ndarray | None = None) -> dict:
    """One slope for all outcomes and a shift for each, with the lowest log loss on these rows."""
    from scipy.optimize import minimize

    count, rows = logs.shape[1], np.arange(len(codes))
    logs = logs - logs.mean(axis=1, keepdims=True)
    much = None if weight is None else weight / weight.mean()
    shares = np.bincount(codes, much, minlength=count) / len(codes)

    def error(flat: np.ndarray) -> tuple[float, np.ndarray]:
        raw = flat[0] * logs + np.append(0.0, flat[1:])
        top = raw.max(axis=1, keepdims=True)
        chance = np.exp(raw - top)
        total = chance.sum(axis=1, keepdims=True)
        loss = _mean(top[:, 0] + np.log(total[:, 0]) - raw[rows, codes], much)
        off = chance / total
        off[rows, codes] -= 1
        if much is not None:
            off *= much[:, None]
        return loss, np.append(np.sum(off * logs), off[:, 1:].sum(axis=0)) / len(codes)

    plain = np.append(1.0, np.zeros(count - 1))
    found = minimize(error, plain, jac=True, method="BFGS", options={"gtol": 1e-8, "maxiter": 500})
    slope, shifts, after = float(found.x[0]), np.append(0.0, found.x[1:]), float(found.fun)
    if not np.isfinite(found.x).all() or slope <= 0:
        slope, shifts = 0.0, np.log(shares) - np.log(shares[0])
        after = error(np.append(slope, shifts[1:]))[0]
    return {"slope": slope, "shifts": shifts.tolist(), "before": error(plain)[0], "after": after}


def corrected(model: dict, values: np.ndarray) -> np.ndarray:
    """The answers of a model with their correction, if it has one."""
    curve = model.get("chances") or {}
    if "slope" not in curve:
        return values
    raw = curve["slope"] * _log_chances(curve, values) + np.array(curve["shifts"])
    return _linked(raw[:, 1] - raw[:, 0], "logit") if values.ndim == 1 else _linked(raw, "softmax")


def _fit_stack(
    df: pl.DataFrame, spec: dict, mask: np.ndarray | None, y: np.ndarray, held: list | None = None
) -> dict:
    """Several models whose answers are added up, each with a share of the say.

    The shares are learned from training rows that the members had not seen. Every member is then fitted
    again on all training rows. `held` collects what the stack says about training rows its members had not seen.
    """
    params = check_model("stack", spec["task"], spec["params"])
    subs = [{**spec, "model": kind_of(n), "params": member_params(params, n)} for n in params["models"]]
    notes, shares = [], np.full(len(subs), 1 / len(subs))
    if any(sub["model"] == STEP_TREES for sub in subs):
        notes.append(
            "A stack gives each model its share by who comes first over the whole time. Effects that change over time get "
            "little of it, so compare the trees that let them change alone as well."
        )
    risks = np.full((len(y), len(subs)), np.nan) if is_survival(spec) else None
    if params["combine"] == "weighted" or risks is not None:
        places = np.arange(df.height) if mask is None else np.flatnonzero(mask)
        answers, used, much = [], [], []
        rows = learned_weights(df, spec, mask)
        for learn, check in inner_folds(df, spec, mask, 5):
            if spec["task"] == "classification" and len(np.unique(y[learn])) < 2:
                continue
            if risks is not None and not y[learn, 1].any():
                continue
            here, there = (np.isin(np.arange(df.height), places[rows]) for rows in (learn, check))
            made, seen = {}, {}
            try:
                parts = [
                    _answer(_fit_part(df, sub, here, None, made, False), sub, df, there, seen)[0]
                    for sub in subs
                ]
            except PipelineError as error:
                if error.code != "too_few_rows":
                    raise
                continue  # with a time split the first parts are small, too small for a careful member
            if risks is not None:
                risks[check] = np.column_stack([p[:, 0] for p in parts])
                continue
            answers.append(np.stack(parts, axis=1))  # rows by members, and by classes when there are many
            used.append(y[check])
            much.append(None if rows is None else rows[check])
        if risks is not None:
            seen = np.isfinite(risks).all(axis=1)
            if seen.any() and params["combine"] == "weighted" and y[seen, 1].any():
                risks *= [_slope(risk, y[seen]) for risk in risks[seen].T]
                shares = _shares_of_risk(risks[seen], y[seen])
        elif used:
            shares = _shares(
                np.concatenate(answers),
                np.concatenate(used),
                spec,
                None if rows is None else np.concatenate(much),
            )
            if held is not None:
                ones = [np.ones(len(real)) for real in used] if rows is None else much
                held += [(said @ shares, real, w) for said, real, w in zip(answers, used, ones, strict=True)]
        else:
            notes.append("There were too few rows to learn the shares, so every model counts the same.")
    members, made = [], {}
    for i, (sub, share) in enumerate(zip(subs, shares, strict=True)):
        name = params["models"][i]
        part = _fit_part(df, sub, mask, None, made, None if risks is None else risks[:, i])
        members.append({"name": name, "share": float(share), **part})
        label = member_label(name)
        notes += [f"{label}: {n}" for n in part["model"]["notes"]]
    model = {"kind": "stack", "members": members, "notes": notes}
    for member in members:
        if "device" in member["model"]:
            model["device"] = member["model"]["device"]
    if is_multiclass(spec):
        model["seen"] = np.unique(y).astype(int).tolist()
    return {"prep": [], "model": model}


def _shares(answers: np.ndarray, y: np.ndarray, spec: dict, weight: np.ndarray | None = None) -> np.ndarray:
    """Shares of at least 0 that add up to 1 and give the lowest log loss, or the lowest squared error."""
    if len(y) > WEIGHT_ROWS:
        rows = np.random.default_rng(spec["seed"]).choice(len(y), WEIGHT_ROWS, replace=False)
        answers, y = answers[rows], y[rows]
        weight = None if weight is None else weight[rows]
    count = answers.shape[1]
    if spec["task"] == "regression":
        from sklearn.linear_model import LinearRegression

        # Least squares without negative weights. One heavy extra row makes them add up to 1.
        heavy = 1e3 * max(1.0, float(np.abs(answers - y[:, None]).max())) * np.sqrt(len(y))
        gaps = answers - y[:, None]
        gaps = gaps if weight is None else gaps * np.sqrt(weight)[:, None]
        rows = np.vstack([gaps, np.full(count, heavy)])
        fitted = LinearRegression(positive=True, fit_intercept=False).fit(rows, np.r_[0 * y, heavy])
        found = np.maximum(fitted.coef_, 0)
        return found / found.sum() if found.sum() > 0 else np.full(count, 1 / count)
    if answers.ndim == 3:
        chance = answers[np.arange(len(y)), :, y.astype(int)]
    else:
        chance = np.where(y[:, None] == 1, answers, 1 - answers)
    chance = np.maximum(chance, 1e-15)
    shares = np.full(count, 1 / count)
    for _ in range(
        2000
    ):  # expectation-maximization; the log loss falls in every round and has one lowest point
        part = chance / (chance @ shares)[:, None]
        better = shares * (part.mean(axis=0) if weight is None else weight @ part / weight.sum())
        done = np.abs(better - shares).max() < 1e-7
        shares = better
        if done:
            break
    return shares / shares.sum()


def _shares_of_risk(risk: np.ndarray, real: np.ndarray) -> np.ndarray:
    """Shares that put the rows in the most likely order, by Cox's likelihood."""
    from scipy.optimize import minimize

    risks, count = _AtRisk(real[:, 0], real[:, 1]), risk.shape[1]

    def error(shares: np.ndarray) -> tuple[float, np.ndarray]:
        value, slope, _ = risks.loss(risk @ shares)
        return value / len(real), risk.T @ slope / len(real)

    whole = {"type": "eq", "fun": lambda s: s.sum() - 1, "jac": np.ones_like}
    start = np.full(count, 1 / count)
    found = minimize(error, start, jac=True, method="SLSQP", bounds=[(0, 1)] * count, constraints=whole)
    shares = np.clip(found.x, 0, 1)
    return shares / shares.sum() if np.isfinite(shares).all() and shares.sum() > 0 else start


def fit_pipeline(
    df: pl.DataFrame, spec: dict, mask: np.ndarray | None = None, state: list[dict] | None = None
) -> dict:
    """Fit preparation and model on the training rows. `spec` is a plain dict, stored with the run.

    `state` is a preparation already learned from the same rows with the same settings, to save time.
    """
    if spec["task"] in PATTERN_TASKS:
        return fit_patterns(df, spec, mask)
    part = _fit_part(df, spec, mask, state)
    fitted = with_format({"spec": spec, **part})
    if spec["task"] == "regression":  # to notice an answer far beyond anything learned
        real = np.abs(decode(real_values(df, spec, mask), spec))
        fitted |= {"largest": float(real.max()), "usual": float(np.median(real))}
    return fitted


# ---------------------------------------------------------------- a range around a predicted number

RANGE_ROWS = 50_000  # validation rows that ranges are learned from, at most
LEAST_RANGE_ROWS, LEAST_RANGE_GROUPS = 50, 20
LEAST_SIZE = 0.2  # of the usual error: no row is so easy that its range has no width
WIDTHS = ["row", "same"]
LEARNED = "learned"  # the width that a network gives itself, when it learns both ends of the range
OUTPUTS = ("label", "probability", "both", "range")
_SIZE_PARAMS = {"n_estimators": 60, "learning_rate": 0.05, "num_leaves": 7, "min_child_samples": 20}


def check_range(asked: Any = 0.8, width: str = "row") -> dict | None:
    """How many of the real values a range should hold, and whether hard rows get a wider one. None: no range."""
    if asked is None or asked is False or asked in ("off", "none", 0):
        return None
    if isinstance(asked, dict):
        return check_range(**{"asked" if k == "share" else k: v for k, v in asked.items()})
    try:
        share = float(str(asked).strip().removesuffix("%"))
    except ValueError:
        share = math.nan
    share = share / 100 if share > 1 else share
    if isinstance(asked, bool) or not 0.5 <= share <= 0.99:
        raise PipelineError(
            "A range should hold 50 to 99 percent of the real values, such as 0.8 or 80. For none, use off.",
            "usage",
        )
    width = "row" if width == LEARNED else width  # taken over from such a network, for another model
    if width not in WIDTHS:
        raise PipelineError('The width of a range is "row" (wider for hard rows) or "same".', "usage")
    return {"share": round(share, 4), "width": width}


def _error_size(spec: dict) -> dict:
    """The settings of a small model that learns how large the error of a row is."""
    away = (
        "weight",
        "once",
        "learn_weight",
        "directions",
        "networks",
        "seeds",
        "smote",
        "target_scale",
        "scaled",
    )
    return {
        **{k: v for k, v in spec.items() if k not in away},
        "model": "lightgbm",
        "params": check_model("lightgbm", "regression", _SIZE_PARAMS),
        "log_target": False,
    }


def _level_for(ratio: np.ndarray, share: float, weight: np.ndarray | None) -> float:
    """The width that holds this share of new values: a little more than of the known ones, because they are few."""
    if weight is None:
        return float(np.sort(ratio)[min(math.ceil((len(ratio) + 1) * share), len(ratio)) - 1])
    known = effective_rows(weight)
    return weighted_level(ratio, weight, min(share * (known + 1) / known, 1.0))


FEW_OF_A_CLASS = 30  # validation rows below which a class shares the limit of all rows


def _learn_likely(df: pl.DataFrame, spec: dict, gaps: np.ndarray) -> tuple[dict | None, str | None]:
    """For each class the smallest chance with which it still counts as likely, so that the likely classes hold the real
    one as often as was asked: 9 of 10 rows of each class, and not only on average. `gaps`: how much of the chance did
    not go to the real class, for rows that the model had not seen."""
    known, fold, why = _range_rows(df, spec, gaps, "No likely classes are given: that needs")
    if why:
        return None, why
    share, gaps, some = spec["range"]["share"], gaps[known], df[known]
    real, weight = real_values(some, spec).astype(int), row_weights(some, spec)

    def limits(use: np.ndarray) -> np.ndarray:
        much = lambda rows: None if weight is None else weight[rows]  # noqa: E731
        whole, out = _level_for(gaps[use], share, much(use)), []
        for number in range(len(spec["classes"])):
            own = use[real[use] == number]
            out.append(_level_for(gaps[own], share, much(own)) if len(own) >= FEW_OF_A_CLASS else whole)
        return np.array(out)

    level, fold, held = limits(np.arange(len(known))), fold[known], np.zeros(len(known), dtype=bool)
    out = {**spec["range"], "rows": len(known), "least": (1 - level).tolist()}
    if len(numbers := np.unique(fold)) > 1:
        for number in numbers:  # judged by limits from other folds
            here = fold == number
            held[here] = gaps[here] <= limits(np.flatnonzero(~here))[real[here]]
        out["inside"] = _mean(held.astype(np.float64), weight)
    few = [str(c) for i, c in enumerate(spec["classes"]) if (real == i).sum() < FEW_OF_A_CLASS]
    return out | ({"few": few} if few else {}), None


def likely_classes(values: np.ndarray, found: dict, threshold: Any = None) -> np.ndarray:
    """Which classes are likely for each row, a column per class. The answer itself always is."""
    chances = values if values.ndim == 2 else np.column_stack([1 - values, values])
    out = chances >= np.asarray(found["least"]) - 1e-12
    out[np.arange(len(out)), chosen_class(values, threshold)] = True
    return out


def likely_column(spec: dict) -> str:
    return f"{spec['target']}_likely"


def _range_rows(
    df: pl.DataFrame, spec: dict, gaps: np.ndarray, needs: str
) -> tuple[np.ndarray, np.ndarray, str | None]:
    """The validation rows that a range is learned from and the fold of each row, or why there are too few."""
    split, strategy = spec["split"], spec["split"]["strategy"]
    fold = np.full(df.height, -1)
    masks = [valid for _, valid in fold_masks(df[FOLD].to_numpy(), split)]
    for number, valid in enumerate(masks):
        if strategy != "time" or number >= len(masks) - 2:  # the latest errors say most about those to come
            fold[valid] = number
    known, why = np.flatnonzero((fold >= 0) & np.isfinite(gaps)), None
    if (
        strategy == "group"
        and (count := alike(df[known], as_names(split["group"])).n_unique()) < LEAST_RANGE_GROUPS
    ):
        why = f"{needs} {LEAST_RANGE_GROUPS} groups in the validation rows, and there are {count}."
    elif len(known) < LEAST_RANGE_ROWS:
        why = f"{needs} {LEAST_RANGE_ROWS} validation rows, and there are {len(known)}."
    if len(known) > RANGE_ROWS:
        known = np.sort(np.random.default_rng([spec["seed"], 25]).choice(known, RANGE_ROWS, replace=False))
    return known, fold, why


def learn_range(df: pl.DataFrame, spec: dict, gaps: np.ndarray) -> tuple[dict | None, str | None]:
    """What a fitted model needs to give ranges, or why it cannot. `gaps`: how far each validation row was off, on the
    scale that the model learned on. Rows that a model learned from would make every range too narrow."""
    if not (wanted := spec.get("range")):
        return None, None
    if spec["task"] == "classification":
        return _learn_likely(df, spec, gaps)
    if goal_of(spec)[0] == "quantile":
        return (
            None,
            "This model answers with a level, which is one end of a range already, so there is no range around it.",
        )
    if wanted["width"] == LEARNED:
        return {**wanted, "rows": int(np.isfinite(gaps).sum())}, None
    known, fold, why = _range_rows(df, spec, gaps, "No range is given: it needs")
    if why:
        return None, why
    far, fold, some = np.abs(gaps[known]), fold[known], df[known]
    weight = row_weights(some, spec)
    usual = _mean(far, weight)
    out: dict[str, Any] = {**wanted, "rows": len(known), "least": LEAST_SIZE * usual if usual > 0 else 1.0}
    size, numbers = np.ones(len(known)), np.unique(fold)
    if spec["model"] == "baseline" or not usual or len(numbers) < 2:
        out["width"] = "same"
    if out["width"] == "row":
        small, some = _error_size(spec), some.with_columns(pl.Series(spec["target"], far))
        try:
            for number in numbers:  # the size of an error is judged by a model that has not seen it, too
                here = fold == number
                said = _answer(_fit_part(some, small, ~here), small, some, here)[0]
                size[here] = np.maximum(said, out["least"])
            out["size"] = _fit_part(some, small, None)
        except PipelineError as error:
            if error.code != "too_few_rows":
                raise
            out["width"], size = "same", np.ones(len(known))
    ratio, inside = far / size, np.zeros(len(known), dtype=bool)
    out["level"] = _level_for(ratio, wanted["share"], weight)
    if len(numbers) > 1:
        for number in numbers:
            here = fold == number
            rest = None if weight is None else weight[~here]
            inside[here] = ratio[here] <= _level_for(ratio[~here], wanted["share"], rest)
        out["inside"] = _mean(inside.astype(np.float64), weight)
    return out, None


def range_ends(
    fitted: dict, df: pl.DataFrame, said: np.ndarray, values: np.ndarray
) -> tuple[np.ndarray, np.ndarray]:
    """Between which numbers the real value of each row probably lies. `said` is the answer on the scale that the model
    learned on, `values` in the units of the target. Both ends are turned back without the correction of the average,
    because half of the values stay half of the values on every scale, and an average does not."""
    found, spec = fitted["around"], fitted["spec"]
    if found["width"] == LEARNED:
        return tuple(range_of(fitted, df).T)
    if (mixed := _mixed_rows(fitted, df)) is not None:
        low, high = _ends_around(fitted, df, said, values)
        others = _said(fitted, spec, mixed.frame)[0]
        ends = _ends_around(fitted, mixed.frame, others, decode(others, spec, fitted["model"]))
        low[mixed.rows], high[mixed.rows] = mixed.ends(*ends)
        return np.minimum(low, values), np.maximum(high, values)
    return _ends_around(fitted, df, said, values)


def _ends_around(
    fitted: dict, df: pl.DataFrame, said: np.ndarray, values: np.ndarray
) -> tuple[np.ndarray, np.ndarray]:
    found, spec = fitted["around"], fitted["spec"]
    size = np.ones(len(said))
    if found["width"] == "row":
        size = np.maximum(_answer(found["size"], _error_size(spec), df)[0], found["least"])
    ends = [said - found["level"] * size, said + found["level"] * size]
    target = fitted["model"].get("target")
    low, high = (from_scale(e, target) if target else decode(e, spec) for e in ends)
    return np.minimum(low, values), np.maximum(high, values)


def with_own_range(spec: dict) -> dict:
    """The settings of a trial, with the range that its network learns by itself in place of the usual one."""
    if spec["model"] != "custom_network" or goal_of(spec)[0] != "range":
        return spec
    return {**spec, "range": {"share": network_engine().loss_of(spec)["share"], "width": LEARNED}}


def range_columns(spec: dict) -> list[str]:
    return [f"{spec['target']}_low", f"{spec['target']}_high"]


def format_of(fitted: dict) -> int:
    """The format of a fitted model. An app from before a step it needs must refuse it, not leave the step out."""
    parts = members_of(fitted) or [fitted]
    states = [s for p in parts for s in p.get("prep") or []]
    if any(s.get("expected") for s in states):
        return LISTED
    if any(s.get("ordered") or s.get("in_order") or s.get("refuses") or s.get("place") for s in states):
        return MEANT
    if any(t not in FIRST_TYPES for t in fitted["spec"].get("inputs", {}).values()):
        return MEANT
    fresh = any(s["kind"] in ("answers", "date", "pieces", "against") for s in states)
    fresh = fresh or "around" in fitted
    fresh = fresh or any(p["model"].get("kind") == "catboost" for p in parts)
    fresh = fresh or no_chances(fitted["spec"]) or any(p["model"].get("kind") == "steps" for p in parts)
    return CORRECTED if fresh or needs_correction(fitted["model"]) else FORMAT


def with_format(fitted: dict) -> dict:
    return {"format": format_of(fitted), **fitted}


def needs_correction(model: dict) -> bool:
    """Whether the answers of a model are wrong without a step that older apps do not know."""
    return (
        "slope" in (model.get("chances") or {})
        or bool(model.get("target"))
        or model.get("kind") in ("seeds", "steps")
    )


def _answer(
    part: dict, spec: dict, df: pl.DataFrame, mask: np.ndarray | None = None, made: dict | None = None
):
    """What a fitted model says, before a log target is turned back. Also reports unseen labels.

    `made` holds the prepared rows of these same rows, for the next model with the very same preparation."""
    values, unseen = _said(part, spec, df, mask, made)
    if (mixed := _mixed_rows(part, df, mask)) is not None:
        others = _said(part, spec, mixed.frame)[0]
        values = mixed.put(values, others, mix_answers(mixed, others, part["model"], spec))
    return values, unseen


def _mixed_rows(part: dict, df: pl.DataFrame, mask: np.ndarray | None = None, **options: Any) -> Mixed | None:
    """See `in_place_of`. The members of a stack learned from the same rows, so the same rules hold for each."""
    parts = [part, *part["model"].get("members", [])]
    if not (states := [s for p in parts for s in p.get("prep") or [] if "expected" in s]):
        return None
    return in_place_of(df if mask is None else df.filter(pl.Series(mask)), states, **options)


def _said(part: dict, spec: dict, df: pl.DataFrame, mask: np.ndarray | None = None, made: dict | None = None):
    """The answers with every category as it stands, so an expected one counts as the average."""
    model = part["model"]
    if model["kind"] == "stack":
        total, unseen = 0.0, {}
        for member in model["members"]:
            values, new = _said(member, spec, df, mask)
            total, unseen = total + member["share"] * values, unseen | new
        return total, unseen
    prep = part["prep"]
    if made is not None and df.height * len(prep_names(prep)) <= KEPT_CELLS:
        if id(prep) not in made:
            made[id(prep)] = prep, *apply_prep(df, prep, mask)  # with the preparation, so its id stays taken
        _, x, unseen = made[id(prep)]
        values = predict_model(model, x)
    else:
        values, unseen = _in_turn(df, prep, mask, lambda x: predict_model(model, x))
    return as_answer(model, values, spec), unseen


def mix_answers(mixed: Mixed, values: np.ndarray, model: dict, spec: dict) -> np.ndarray:
    """The mean of answers on the scale on which the parts of a model add up. So it lies between them for every kind of
    model, and a linear one gives a step halfway between two others the effect halfway between theirs.

    Chances of three or more outcomes and curves over time are mixed as they are: their logarithms could end outside."""
    if is_survival(spec) or is_multiclass(spec) or spec["task"] not in ("classification", "regression"):
        return mixed.mean(values)
    if spec["task"] == "classification":
        chance = np.clip(values, 1e-300, 1 - 1e-16)
        return 1 / (1 + np.exp(-mixed.mean(np.log(chance) - np.log1p(-chance))))
    if model.get("link") == "log" or (
        model["kind"] in BOOSTED and spec["params"].get("objective") in LOG_OBJECTIVES
    ):
        return np.exp(mixed.mean(np.log(np.maximum(values, 1e-300))))
    return mixed.mean(values)


def as_answer(model: dict, values: np.ndarray, spec: dict) -> np.ndarray:
    """What one model gives, in the form that its task needs: a column per class, or the chances over time."""
    if is_survival(spec):
        over = (
            partial(_steps_over_time, model)
            if model["kind"] == "steps"
            else partial(_over_time, model["curve"])
        )
        said = over(values, spec["times"])
        if no_chances(spec):
            said[:, 1:] = np.nan
        return said
    if spec["task"] == "classification":
        values = corrected(model, values)
    if is_multiclass(spec):
        out = np.zeros((len(values), len(spec["classes"])))
        out[:, model["seen"]] = values
        return out
    return values


def answer_width(spec: dict) -> tuple[int, ...]:
    """The shape of the answer for one row: one number, or several."""
    if is_survival(spec):
        return (1 + len(spec["times"]),)
    return (len(spec["classes"]),) if is_multiclass(spec) else ()


def predict_pipeline(fitted: dict, df: pl.DataFrame, mask: np.ndarray | None = None):
    """Predicted probability of the positive class, or predicted value. Also reports unseen labels.

    With three or more classes: a table with one probability per class, in the order of `classes`.
    For survival: the risk, then the chance that it has not happened yet at each of `times`.
    Without a target: how well each row fits each group, or how unusual each row is.
    """
    if fitted["spec"]["task"] in PATTERN_TASKS:
        ask = lambda x: predict_patterns(fitted["model"], x)  # noqa: E731
        values, unseen = _in_turn(df, fitted["prep"], mask, ask)
        # A group cannot be mixed from two others, so there the nearest step stands in.
        most = 0 if fitted["spec"]["task"] == "clustering" else MOST_MIXED
        if (mixed := _mixed_rows(fitted, df, mask, most=most)) is not None:
            others = _in_turn(mixed.frame, fitted["prep"], None, ask)[0]
            values = mixed.put(values, others, mixed.mean(others))
        return values, unseen
    values, unseen = _answer(fitted, fitted["spec"], df, mask)
    return decode(values, fitted["spec"], fitted["model"]), unseen


def range_of(fitted: dict, df: pl.DataFrame, mask: np.ndarray | None = None) -> np.ndarray | None:
    """The low and the high end for each row, from a network that learned a range. None for every other model."""
    model, spec = fitted["model"], fitted["spec"]
    if model["kind"] != "graph" or not network_engine().gives_range(model):
        return None
    ends = lambda x: network_engine().predict(model, x, whole=True)[:, [0, 2]]  # noqa: E731
    said = np.sort(decode(_in_turn(df, fitted["prep"], mask, ends)[0], spec, model), axis=1)
    if (mixed := _mixed_rows(fitted, df, mask)) is not None:
        said[mixed.rows] = np.column_stack(mixed.ends(*range_of(fitted, mixed.frame).T))
    return said


def held_in(
    actual: np.ndarray, ends: np.ndarray, middle: np.ndarray, weight: np.ndarray | None = None
) -> dict:
    """How many rows a range really held, all together and from the lowest fifth of the predictions to the highest."""
    held = (actual >= ends[:, 0]) & (actual <= ends[:, 1])
    much = np.ones(len(held)) if weight is None else weight
    share = lambda at: float(np.average(held[at], weights=much[at])) if much[at].sum() > 0 else None  # noqa: E731
    order = np.argsort(middle, kind="stable")
    parts = [at for at in np.array_split(order, 5) if len(at)] if len(order) >= 50 else []
    return {
        "held": share(np.arange(len(held))),
        "below": float(np.average(actual < ends[:, 0], weights=much)),
        "above": float(np.average(actual > ends[:, 1], weights=much)),
        "width": float(np.median(ends[:, 1] - ends[:, 0])),
        "rows": len(held),
        "parts": [
            {
                "from": float(middle[at].min()),
                "to": float(middle[at].max()),
                "held": share(at),
                "rows": len(at),
            }
            for at in parts
        ],
    }


def members_of(fitted: dict) -> list[dict]:
    """The members of a stack as pipelines of their own."""
    whole = fitted["model"]
    scale = {"target": whole["target"]} if whole.get("target") else {}  # one for all of them
    if whole.get("kind") == "average":  # of forecasters, which have no preparation
        return []
    return [{**fitted, "prep": m["prep"], "model": {**m["model"], **scale}} for m in whole.get("members", [])]


def confusion_matrix(
    actual: np.ndarray, predicted: np.ndarray, classes: int, weight: np.ndarray | None = None
) -> np.ndarray:
    """Rows are the real classes, columns the predicted ones. With `weight`, the cases that the rows stand for."""
    pairs = actual.astype(np.int64) * classes + predicted
    return np.bincount(pairs, weight, minlength=classes**2).reshape(classes, classes)


def label_scores(tp: Any, fp: Any, fn: Any, tn: Any) -> dict[str, Any]:
    """Every score that follows from the four counts of right and wrong answers. Also takes arrays of counts."""

    def share(part: Any, whole: Any) -> Any:
        whole = np.asarray(whole, dtype=np.float64)
        return np.divide(part, whole, out=np.zeros(whole.shape), where=whole > 0)

    rows = tp + fp + fn + tn
    recall, specificity = share(tp, tp + fn), share(tn, tn + fp)
    both = (tp + fn > 0) & (tn + fp > 0)  # with one real outcome, only that one can be right
    sides = np.sqrt((tp + fp) * 1.0 * (tp + fn)) * np.sqrt((tn + fp) * 1.0 * (tn + fn))
    by_chance = share((tp + fp) * 1.0 * (tp + fn) + (tn + fn) * 1.0 * (tn + fp), rows * 1.0 * rows)
    accuracy = share(tp + tn, rows)
    return {
        "accuracy": accuracy,
        "balanced_accuracy": np.where(both, (recall + specificity) / 2, recall + specificity),
        "precision": share(tp, tp + fp),
        "recall": recall,
        "specificity": specificity,
        "f1": share(2 * tp, 2 * tp + fp + fn),
        "f2": share(5 * tp, 5 * tp + 4 * fn + fp),  # finding yes counts more
        "f05": share(1.25 * tp, 1.25 * tp + 0.25 * fn + fp),  # being right about yes counts more
        "mcc": share(tp * 1.0 * tn - fp * 1.0 * fn, sides),
        "kappa": share(accuracy - by_chance, 1 - by_chance),
    }


def _score_classes(
    actual: np.ndarray,
    predicted: np.ndarray,
    only: str | None = None,
    weight: np.ndarray | None = None,
    threshold: Any = None,
) -> dict[str, float]:
    """Scores for three or more classes. Macro: every class counts the same, however rare it is. Weighted: every
    class counts by its real rows. Micro: every row counts the same."""
    from sklearn.metrics import roc_auc_score

    rows, k = predicted.shape
    matrix = confusion_matrix(actual, chosen_class(predicted, threshold), k, weight)
    right, real, said = (
        v.astype(np.float64) for v in (np.diag(matrix), matrix.sum(axis=1), matrix.sum(axis=0))
    )
    own = predicted[np.arange(rows), actual.astype(int)]  # probability given to what really happened
    here, used = real > 0, real + said > 0
    rows = rows if weight is None else float(weight.sum())
    accuracy = float(right.sum() / rows)
    f1 = 2 * right / np.where(used, real + said, 1)
    by_chance = float(real @ said) / rows**2
    sides = (rows**2 - said @ said) * (rows**2 - real @ real)
    out = {
        "log_loss": -_mean(np.log(np.clip(own, 1e-15, 1.0)), weight),
        "brier": _mean((predicted**2).sum(axis=1) - 2 * own + 1, weight),
        "accuracy": accuracy,
        "balanced_accuracy": float(np.mean(right[here] / real[here])),
        "f1_macro": float(np.mean(f1[used])),
        "f1_weighted": float(f1 @ real / rows),
        "f1_micro": accuracy,  # the same thing when every row has one class
        "precision_macro": float(np.mean((right / np.where(said > 0, said, 1))[used])),
        "recall_macro": float(np.mean((right / np.where(real > 0, real, 1))[used])),
        "mcc": float((right.sum() * rows - real @ said) / np.sqrt(sides)) if sides > 0 else 0.0,
        "kappa": (accuracy - by_chance) / (1 - by_chance) if by_chance < 1 else 0.0,
    }
    if only in out:
        return out
    above = (predicted > own[:, None]).sum(axis=1)
    # Of classes with the same chance, the first ones count as higher, as when the answer is chosen.
    level = predicted == own[:, None]
    above += (level & (np.arange(k) < actual.astype(int)[:, None])).sum(axis=1)
    out |= {f"top_{n}_accuracy": _mean(above < n, weight) for n in (2, 3, 5) if n < k}
    mixed = np.flatnonzero(here & (real < rows))
    if len(mixed) and only in (None, "roc_auc_macro"):
        each = [roc_auc_score(actual == c, predicted[:, c], sample_weight=weight) for c in mixed]
        out["roc_auc_macro"] = float(np.mean(each))
    return out


def quantile_error(
    actual: np.ndarray, predicted: np.ndarray, level: float, weight: np.ndarray | None = None
) -> float:
    """The error of a level that a share `level` of the real values should stay below (pinball loss)."""
    gap = actual - predicted
    return _mean(np.maximum(level * gap, (level - 1) * gap), weight)


def _count_errors(
    actual: np.ndarray, predicted: np.ndarray, weight: np.ndarray | None = None
) -> dict[str, float]:
    """Scores for counts and amounts. They exist only when nothing real is below 0 and every answer is above it."""
    if actual.min() < 0 or predicted.min() <= 0:
        return {}
    logs = np.log(np.divide(actual, predicted, out=np.ones(len(actual)), where=actual > 0))
    p = TWEEDIE_POWER
    tweedie = (
        actual ** (2 - p) / ((1 - p) * (2 - p))
        - actual * predicted ** (1 - p) / (1 - p)
        + predicted ** (2 - p) / (2 - p)
    )
    return {
        "poisson": 2 * _mean(actual * logs - actual + predicted, weight),
        "tweedie": 2 * _mean(tweedie, weight),
    }


def _score_numbers(
    actual: np.ndarray, predicted: np.ndarray, only: str | None = None, weight: np.ndarray | None = None
) -> dict[str, float]:
    gap = actual - predicted
    size = np.abs(gap)
    out = {"rmse": float(np.sqrt(_mean(gap**2, weight))), "mae": _mean(size, weight)}
    if only in out:
        return out
    middle = float(np.median(size)) if weight is None else weighted_level(size, weight, 0.5)
    out |= {"median_ae": middle, "max_error": float(size.max())}
    out |= {f"quantile_{q}": quantile_error(actual, predicted, q / 100, weight) for q in (10, 90)}
    if len(actual) > 1 and np.ptp(actual) > 0:
        much = 1.0 if weight is None else weight
        spread = (actual - _mean(actual, weight)) ** 2
        out["r2"] = float(1 - np.sum(gap**2 * much) / np.sum(spread * much))
    if (actual != 0).all():
        out["mape"] = _mean(size / np.abs(actual), weight)
    if actual.min() > -1:
        gap = np.log1p(actual) - np.log1p(np.maximum(predicted, 0))
        out["rmsle"] = float(np.sqrt(_mean(gap**2, weight)))
    return out | _count_errors(actual, predicted, weight)


LIST_SCORES = ("ndcg", "first_right", "hit_rate")


def _score_lists(
    actual: np.ndarray, predicted: np.ndarray, lists: np.ndarray, top: int, weight: np.ndarray | None = None
) -> dict[str, float]:
    """How well the rows of each list are put in order, averaged over the lists. The best rows of a list are those with
    the highest real value: for yes and no, every yes. A list whose rows are all the same says nothing and is left out."""
    if not len(actual):
        return {}
    lists = np.unique(lists, return_inverse=True)[1]
    count = lists.max() + 1
    most, least = np.full(count, -np.inf), np.full(count, np.inf)
    np.maximum.at(most, lists, actual)
    np.minimum.at(least, lists, actual)
    known = most > least
    if not known.any():
        return {}
    said, ideal = places_in_lists(predicted, lists), places_in_lists(actual, lists)
    worth = actual - least[lists]

    def gained(places: np.ndarray) -> np.ndarray:
        return np.bincount(
            lists, np.where(places <= top, worth / np.log2(places + 1.0), 0.0), minlength=count
        )

    first = np.full(count, np.inf)
    best = actual == most[lists]
    np.minimum.at(first, lists[best], said[best])
    # A list counts as much as its rows do on average.
    much = None if weight is None else (np.bincount(lists, weight) / np.bincount(lists))[known]
    return {
        "ndcg": _mean(gained(said)[known] / gained(ideal)[known], much),
        "first_right": _mean(1 / first[known], much),
        "hit_rate": _mean((first[known] <= top).astype(float), much),
    }


def score_metrics(
    actual: np.ndarray,
    predicted: np.ndarray,
    task: str,
    threshold: float = 0.5,
    only: str | None = None,
    own: dict[str, Callable] | None = None,
    times: list[float] | None = None,
    weight: np.ndarray | None = None,
) -> dict[str, float]:
    """`actual` is 0/1 for two classes, a class number for more, and the original value for regression. For survival
    it is the table that `real_values` gives, and `times` are those of the answers.

    With `only`, scores that take long are left out when they are not the one asked for. A score that these rows
    do not allow is left out too. `own` holds the user's own scores, see `own_scores`.
    With `weight`, each row counts as many cases as it stands for, see `row_weights`."""
    own = own or {}
    lists, top = getattr(actual, "lists", None), getattr(actual, "top", FIRST_ROWS)
    actual = np.asarray(actual)
    if only in LIST_SCORES:
        return {} if lists is None else {only: _score_lists(actual, predicted, lists, top, weight).get(only)}
    if only in own:
        value = own[only](actual, predicted, threshold, weight)
        return {} if value is None else {only: value}
    if task == "survival":
        out = _score_times(actual, predicted, times, only)
    elif predicted.ndim == 2:
        out = _score_classes(actual, predicted, only, weight, threshold)
    elif task == "regression":
        out = _score_numbers(actual, predicted, only, weight)
    else:
        out = _score_yes_no(actual, predicted, threshold, only, weight)
    if only is None:
        if lists is not None:
            out |= _score_lists(actual, predicted, lists, top, weight)
        found = {name: score(actual, predicted, threshold, weight) for name, score in own.items()}
        out |= {name: value for name, value in found.items() if value is not None}
    return out


def _score_yes_no(
    actual: np.ndarray,
    predicted: np.ndarray,
    threshold: float,
    only: str | None,
    weight: np.ndarray | None = None,
) -> dict:
    from sklearn import metrics as m

    if only in ("roc_auc", "pr_auc"):
        rank = m.roc_auc_score if only == "roc_auc" else m.average_precision_score
        return {only: float(rank(actual, predicted, sample_weight=weight))}
    out = {}
    if only is None or only in LABEL_SCORES:
        said, real = predicted >= threshold, actual == 1
        yes, found = int(real.sum()), int((said & real).sum())
        counts = (found, int(said.sum()) - found, yes - found)
        counts = [np.int64(c) for c in (*counts, len(actual) - sum(counts))]
        if weight is not None:
            counts = [
                weight[b & a].sum() for a, b in ((said, real), (said, ~real), (~said, real), (~said, ~real))
            ]
        scores = label_scores(*counts)
        out = {k: float(v) for k, v in scores.items()}
        if only:
            return out
    chance = np.clip(predicted, 1e-15, 1 - 1e-15)
    out["log_loss"] = float(m.log_loss(actual, chance, labels=[0, 1], sample_weight=weight))
    out["brier"] = _mean((actual - predicted) ** 2, weight)
    if only is None and 0 < actual.mean() < 1:
        out["roc_auc"] = float(m.roc_auc_score(actual, predicted, sample_weight=weight))
        out["pr_auc"] = float(m.average_precision_score(actual, predicted, sample_weight=weight))
    return out


BLOCKS = 20


def leave_out(score: Callable[[np.ndarray], list[float | None]], block: np.ndarray) -> list[dict]:
    """How far scores can be off by chance: a 95% range for each, from leaving out one block of rows after the other
    (jackknife). `score` gives one or more numbers for the places of some rows, `block` the block of every row.

    A score that these rows do not allow is None, and one whose range cannot be found has no `low` and `high`."""
    from scipy.stats import t

    whole = score(np.arange(len(block)))
    parts = [score(np.flatnonzero(block != b)) for b in np.unique(block)]
    out = []
    for i, value in enumerate(whole):
        left = np.array([p[i] for p in parts if p[i] is not None], dtype=float)
        found: dict[str, Any] = {"score": value}
        if value is not None and len(left) > 1 and np.isfinite(left).all():
            spread = np.sqrt((len(left) - 1) / len(left) * np.sum((left - left.mean()) ** 2))
            spread = float(t.ppf(0.975, len(left) - 1) * spread)
            found |= {"low": value - spread, "high": value + spread}
        out.append(found)
    return out


FEW_CASES = 10


def _share_behind(
    metric: str, spec: dict, actual: np.ndarray, said: np.ndarray
) -> tuple[np.ndarray, np.ndarray] | None:
    """For a score that is a share of rows: which rows it looks at, and which of them count as right."""
    if spec["task"] != "classification" or metric in (spec.get("metrics") or {}):
        return None
    every = np.ones(len(actual), dtype=bool)
    if said.ndim == 2:
        if metric in ("accuracy", "f1_micro"):
            return every, chosen_class(said, spec["threshold"]) == actual
        if found := re.fullmatch(r"top_(\d)_accuracy", metric):
            own = said[np.arange(len(said)), actual.astype(int)][:, None]
            before = np.arange(said.shape[1]) < actual.astype(int)[:, None]
            return every, ((said > own) | ((said == own) & before)).sum(axis=1) < int(found[1])
        return None
    yes, real = said >= spec["threshold"], actual == 1
    return {
        "accuracy": (every, yes == real),
        "precision": (yes, real),
        "recall": (real, yes),
        "specificity": (~real, ~yes),
    }.get(metric)


def checked_range(
    found: dict,
    metric: str,
    spec: dict,
    actual: np.ndarray,
    said: np.ndarray,
    weight: np.ndarray | None = None,
    kind: str = "rows",
) -> tuple[dict, str]:
    """The range from `leave_out`, repaired where leaving rows out says too little, and a note about it.

    Without a single wrong answer all blocks give the same score, and its range would have no width. A share with few
    right or few wrong rows gets Wilson's range. If rows belong together (`kind`), that one can be too narrow as well,
    so the wider side of both counts. Any other score without width has no range."""
    if "low" not in found:
        return found, ""
    value = found["score"]
    if behind := _share_behind(metric, spec, actual, said):
        at, right = np.flatnonzero(behind[0]), behind[1]
        if not len(at):
            return {"score": value}, "No row counts for this score, so no range is known."
        much = None if weight is None else weight[at]
        share, rows = _mean(right[at], much), len(at) if much is None else effective_rows(much)
        few, side = min((share * rows, "right"), ((1 - share) * rows, "wrong"))
        if round(few, 6) >= FEW_CASES:
            return found, ""
        z = 1.959963984540054
        middle = (share + z * z / (2 * rows)) / (1 + z * z / rows)
        half = z / (1 + z * z / rows) * np.sqrt(share * (1 - share) / rows + z * z / (4 * rows * rows))
        low, high = min(float(middle - half), value), max(float(middle + half), value)
        count = int((right[at] if side == "right" else ~right[at]).sum())
        note = f"Of the {len(at):,} rows behind this score, only {count:,} {'is' if count == 1 else 'are'} {side}"
        note = note.replace("only 0 are", "none is")
        if kind == "rows":
            return {
                **found,
                "low": low,
                "high": high,
                "few": True,
            }, f"{note}, so the range is that for small numbers."
        low, high = min(low, found["low"]), max(high, found["high"])
        return {**found, "low": low, "high": high, "few": True}, f"{note}, so the real range can be wider."
    if found["high"] - found["low"] <= 1e-12 * max(1.0, abs(value)):
        return {"score": value}, "Every part of these rows gives the same score, so no range is known."
    return found, ""


def test_blocks(
    df: pl.DataFrame,
    split: dict,
    weight: np.ndarray | None = None,
    metric: str | None = None,
    real: np.ndarray | None = None,
) -> tuple[str, np.ndarray | None]:
    """The blocks of rows to leave out for a range, by how the rows were split: whole groups, neighbouring moments or
    random rows. Rows that belong together must leave together, or the range is far too narrow. None: too few.
    A score within lists is an average over the lists that the `real` values know, so whole lists leave."""
    if metric in LIST_SCORES and getattr(real, "lists", None) is not None:
        return "lists", list_blocks(real.lists)
    rng = np.random.default_rng(0)
    if split["strategy"] == "group":
        columns = [split["group"]] if isinstance(split["group"], str) else split["group"]
        codes = df.select(pl.struct(columns).rank("dense")).to_series().to_numpy() - 1
        count = int(codes.max()) + 1 if len(codes) else 0
        return "groups", rng.permutation(count)[codes] % BLOCKS if count >= BLOCKS else None
    if (df.height if weight is None else effective_rows(weight)) < LEAST_ROWS:
        return "moments" if split["strategy"] == "time" else "rows", None
    if split["strategy"] == "time":
        place = np.empty(df.height, dtype=np.int64)
        place[df[split["time"]].arg_sort().to_numpy()] = np.arange(df.height)
        return "moments", place * BLOCKS // df.height
    return "rows", rng.permutation(df.height) % BLOCKS


def list_blocks(lists: np.ndarray) -> np.ndarray | None:
    """The block of each row, where the rows of a list stay together. None: too few lists."""
    codes = np.unique(lists, return_inverse=True)[1]
    count = int(codes.max()) + 1 if len(codes) else 0
    return np.random.default_rng(0).permutation(count)[codes] % BLOCKS if count >= BLOCKS else None


test_blocks.__test__ = False  # not a pytest test
LEAST_ROWS = 30
NO_RANGE = {"median_ae", "max_error"}  # leaving rows out says nothing about how far these can be off
# With two classes, these look at yes or no, not at the chance. So they depend on the threshold.
LABEL_SCORES = {
    *("accuracy", "balanced_accuracy", "precision", "recall", "specificity"),
    *("f1", "f2", "f05", "mcc", "kappa"),
}
HIGHER_IS_BETTER = {
    *("ndcg", "first_right", "hit_rate"),
    *LABEL_SCORES,
    *("roc_auc", "pr_auc", "r2", "roc_auc_macro", "f1_macro", "f1_weighted", "f1_micro"),
    *("precision_macro", "recall_macro", "top_2_accuracy", "top_3_accuracy", "top_5_accuracy"),
    *("silhouette", "stability", "calinski_harabasz"),
    *("concordance", "concordance_uno", "concordance_within", "auc_by_time"),
}


def higher_is_better(metric: str, spec: dict | None = None) -> bool:
    own = ((spec or {}).get("metrics") or {}).get(metric)
    return own["better"] == "higher" if own else metric in HIGHER_IS_BETTER


def loss(metric: str, value: float, spec: dict | None = None) -> float:
    """The score as something where less is better, so that every score can be ranked alike. A bias can be above or
    below 0, and both are wrong."""
    if metric == "bias":
        return abs(value)
    return -value if higher_is_better(metric, spec) else value


def mean_loss(metric: str, summary: dict[str, dict[str, float]], spec: dict | None = None) -> float:
    """The loss of a score over all folds, from `summarize`."""
    found = summary[metric]
    return loss(metric, found.get("size", found["mean"]), spec)


# ---- the user's own scores

# Besides these, a formula for a score can use every function for a single row.
WHOLE_FUNCTIONS = {
    "mean": lambda a: a.mean(),
    "sum": lambda a: a.sum(),
    "median": lambda a: a.median(),
    "largest": lambda a: a.max(),
    "smallest": lambda a: a.min(),
    "quantile": lambda a, level: a.quantile(level, "linear"),
    "count": lambda a: a.len(),
}
_ROW_FUNCTIONS = (
    "log",
    "log1p",
    "exp",
    "sqrt",
    "abs",
    "round",
    "min",
    "max",
    "if_else",
    "is_missing",
    "number",
)
SCORE_FUNCTIONS = {**{name: FUNCTIONS[name] for name in _ROW_FUNCTIONS}, **WHOLE_FUNCTIONS}


def score_frame(
    actual: np.ndarray, predicted: np.ndarray, spec: dict, threshold: float | None
) -> pl.DataFrame:
    """The columns that a formula for a score can use."""
    if predicted.ndim == 2:
        names, real = np.array(spec["classes"], dtype=object), actual.astype(int)
        return pl.DataFrame(
            {
                "actual": pl.Series(names[real], dtype=pl.String),
                "predicted": pl.Series(names[chosen_class(predicted, threshold)], dtype=pl.String),
                "chance": predicted[np.arange(len(real)), real],
                "certainty": predicted.max(axis=1),
            }
        )
    if spec["task"] == "classification":
        said = (predicted >= threshold).astype(np.float64)
        return pl.DataFrame({"actual": actual.astype(np.float64), "predicted": said, "chance": predicted})
    return pl.DataFrame({"actual": actual.astype(np.float64), "predicted": predicted})


def _weighted_functions() -> dict[str, Callable]:
    """The functions over all rows, with each row counting as many cases as it stands for."""
    much = pl.col("__weight")

    def level(a: Any, at: Any = 0.5) -> pl.Expr:
        def find(parts: list[pl.Series]) -> pl.Series:
            value, weight, share = (p.cast(pl.Float64).to_numpy() for p in parts)
            kept = np.isfinite(value)
            found = weighted_level(value[kept], weight[kept], float(share[0])) if kept.any() else None
            return pl.Series([found], dtype=pl.Float64)

        at = at if isinstance(at, pl.Expr) else pl.lit(at)
        return pl.map_batches([a, much, at], find, return_dtype=pl.Float64, returns_scalar=True)

    return {
        "mean": lambda a: (a * much).sum() / (a.is_not_null() * much).sum(),
        "sum": lambda a: (a * much).sum(),
        "median": level,
        "quantile": level,
        "count": lambda a: (a.is_not_null() * much).sum(),
    }


def formula_score(formula: str, frame: pl.DataFrame, weight: np.ndarray | None = None) -> float | None:
    """The value of a formula over all rows. A formula about single rows is averaged. None: it has no value here."""
    functions = SCORE_FUNCTIONS if weight is None else {**SCORE_FUNCTIONS, **_weighted_functions()}
    test = compile_formula(formula, frame.schema, functions)
    frame = frame if weight is None else frame.with_columns(__weight=weight)
    try:
        found = frame.select(test.cast(pl.Float64, strict=True).alias("score"))["score"]
    except pl.exceptions.PolarsError as error:
        raise PipelineError(
            f"This formula does not give a number: {formula}. Text needs quotes, numbers do not."
        ) from error
    if found.null_count():
        return None
    value = found.mean() if weight is None or len(found) == 1 else _mean(found.to_numpy(), weight)
    return float(value) if value is not None and math.isfinite(value) else None


def chosen_class(values: np.ndarray, threshold: Any = None) -> np.ndarray:
    """The number of the class that is the answer. For three or more it is the most likely one or, where the limit holds
    `prices` (see `cost_matrix`), the one whose mistakes are expected to cost least."""
    if values.ndim == 1:
        return (values >= threshold).astype(int)
    if isinstance(threshold, dict):
        return (values @ np.asarray(threshold["prices"])).argmin(axis=1)
    return values.argmax(axis=1)


def cost_matrix(costs: dict, classes: list[str]) -> np.ndarray:
    """What each answer costs: a line per real class, a column per answer."""
    if len(classes) == 2:
        right = float(costs.get("cleared", 0)), float(costs.get("found", 0))
        return np.array([[right[0], float(costs["false_alarm"])], [float(costs["missed"]), right[1]]])
    out = np.ones((len(classes), len(classes)))
    for i, real in enumerate(classes):
        out[i] = float(costs.get("classes", {}).get(real, 1))
        out[i, i] = 0.0
        for j, said in enumerate(classes):
            if (pair := costs.get("pairs", {}).get(real, {}).get(said)) is not None:
                out[i, j] = float(pair)
    return out


def _cost_score(
    costs: dict,
    spec: dict,
    actual: np.ndarray,
    predicted: np.ndarray,
    threshold: float,
    weight: np.ndarray | None = None,
) -> float:
    """The average cost of a row."""
    if spec["task"] != "classification":
        gap = actual - predicted
        too_low, too_high = float(costs["too_low"]), float(costs["too_high"])
        return _mean(np.where(gap > 0, too_low * gap, -too_high * gap), weight)
    said = chosen_class(predicted, threshold)
    prices = cost_matrix(costs, spec["classes"])
    total = len(actual) if weight is None else weight.sum()
    return float((confusion_matrix(actual, said, len(prices), weight) * prices).sum() / total)


def _load_scores(code: Path | None, sha256: str) -> Any:
    """The user's metrics.py as a module. It must be the very file that the settings speak of."""
    if code is None or not Path(code).is_file():
        raise PipelineError("The Python score needs metrics.py, which is not there.", "not_found")
    source = read_code(Path(code))
    if hashlib.sha256(source).hexdigest() != sha256:
        raise PipelineError("metrics.py is not the file that this score was made with.", "integrity")
    return _load_module("project_metrics", Path(code), source)


def _python_score(own: dict, spec: dict, code: Any, name: str) -> Callable:
    """A function in metrics.py, called with the real values and the answers of the model. When rows stand for
    different numbers of cases, it also gets `weight`, and it must have an argument of that name."""
    function: Callable | None = None

    def score(
        actual: np.ndarray, predicted: np.ndarray, threshold: float, weight: np.ndarray | None = None
    ) -> float | None:
        nonlocal function
        try:
            if function is None:
                path = code(own["sha256"]) if code else Path(__file__).with_name("metrics.py")
                function = getattr(_load_scores(path, own["sha256"]), own["function"])
            if own["uses"] == "answers" and spec["task"] == "classification":
                if predicted.ndim == 2:
                    names = np.array(spec["classes"])
                    actual, predicted = names[actual.astype(int)], names[chosen_class(predicted, threshold)]
                else:
                    actual, predicted = actual.astype(int), (predicted >= threshold).astype(int)
            more = {}
            if weight is not None:
                if "weight" not in inspect.signature(function).parameters:
                    raise PipelineError(
                        f"The rows have weights, and {own['function']} in metrics.py does not take them. Give it an "
                        "argument `weight`, or choose by another score.",
                        "own_score",
                    )
                more = {"weight": weight.copy()}
            value = float(function(actual.copy(), predicted.copy(), **more))
        except (PipelineError, MemoryError):
            raise
        except Exception as error:  # any mistake in the user's own code
            raise PipelineError(
                f"{own['function']} in metrics.py failed: {type(error).__name__}: {error}", "own_score"
            ) from error
        return value if math.isfinite(value) else None

    return score


def own_scores(spec: dict, code: Callable[[str], Path | None] | None = None) -> dict[str, Callable]:
    """The user's own scores in these settings, each as a function of (actual, predicted, threshold, weight).

    `code` finds the metrics.py with a given checksum. Without it, the file beside this one is used, as in an
    export. A score that fails is left out, unless the model is chosen by it."""

    def guarded(name: str, score: Callable) -> Callable:
        def careful(
            actual: np.ndarray, predicted: np.ndarray, threshold: float, weight: np.ndarray | None = None
        ) -> float | None:
            try:
                return score(actual, predicted, threshold, weight)
            except PipelineError:
                if name == spec.get("metric"):
                    raise
                return None

        return careful

    out = {}
    for name, own in (spec.get("metrics") or {}).items():
        if own["kind"] == "costs":
            score = partial(_cost_score, own["costs"], spec)
        elif own["kind"] == "formula":

            def score(actual, predicted, threshold, weight=None, formula=own["formula"]):
                return formula_score(formula, score_frame(actual, predicted, spec, threshold), weight)

        else:
            score = _python_score(own, spec, code, name)
        out[name] = guarded(name, score)
    return out


def uses_threshold(metric: str, spec: dict) -> bool:
    """Whether a score depends on where yes begins."""
    if spec["task"] != "classification" or is_multiclass(spec):
        return False
    own = (spec.get("metrics") or {}).get(metric)
    if own is None:
        return metric in LABEL_SCORES
    if own["kind"] == "formula":
        return "predicted" in formula_columns(own["formula"])
    return own["kind"] == "costs" or own["uses"] == "answers"


def scores_by_threshold(
    actual: np.ndarray,
    predicted: np.ndarray,
    metric: str,
    spec: dict,
    own: dict,
    at: np.ndarray | None = None,
    weight: np.ndarray | None = None,
) -> tuple[np.ndarray, np.ndarray]:
    """A score for many thresholds: those in `at`, or every one that could make a difference."""
    mine = (spec.get("metrics") or {}).get(metric)
    if mine and mine["kind"] != "costs":  # slow: each threshold goes through all rows
        rows = np.arange(len(actual))
        if len(rows) > 50_000:
            rows = np.random.default_rng(0).choice(rows, 50_000, replace=False)
        real, said = actual[rows], predicted[rows]
        if at is None:
            at = np.unique(np.quantile(said, np.linspace(0, 1, 100)))
            at = np.append(at, (at[-1] + 1) / 2)
        much = None if weight is None else weight[rows]
        found = [own[metric](real, said, t, much) for t in at]
        return at, np.array([np.nan if v is None else v for v in found])
    order = np.argsort(-predicted, kind="stable")
    chance, real = predicted[order], actual[order]
    if at is None:
        last = np.flatnonzero(np.append(chance[1:] != chance[:-1], True))  # equal chances get the same answer
        at, said = np.append((chance[0] + 1) / 2, chance[last]), np.append(0, last + 1)
    else:
        said = np.searchsorted(-chance, -np.asarray(at), side="right")
    if weight is None:
        found = np.append(0, np.cumsum(real))[said]
        yes, rows = float(real.sum()), len(real)
    else:
        much = weight[order]
        found, said = (np.append(0.0, np.cumsum(v))[said] for v in (real * much, much))
        yes, rows = float(real @ much), float(much.sum())
    tp, fp, fn, tn = found, said - found, yes - found, rows - said - yes + found
    if mine:
        prices = cost_matrix(mine["costs"], spec["classes"])
        total = tn * prices[0, 0] + fp * prices[0, 1] + fn * prices[1, 0] + tp * prices[1, 1]
        return at, total / rows
    return at, label_scores(tp, fp, fn, tn)[metric]


def best_threshold(
    actual: np.ndarray,
    predicted: np.ndarray,
    metric: str,
    spec: dict,
    own: dict,
    weight: np.ndarray | None = None,
) -> float:
    """The chance from which the answer should be yes, to get the best score on these rows."""
    at, scores = scores_by_threshold(actual, predicted, metric, spec, own, None, weight)
    usable = np.clip(at, 1e-6, 1 - 1e-6)
    if (usable != at).any():  # with a chance of exactly 1, "never yes" is out of reach: judge what is left
        at, scores = scores_by_threshold(actual, predicted, metric, spec, own, np.unique(usable), weight)
    losses = np.array([loss(metric, v, spec) for v in scores])
    if np.isnan(losses).all():
        raise PipelineError(f"{metric} has no value at any threshold.")
    return float(at[int(np.nanargmin(losses))])


def fit_fold(df: pl.DataFrame, spec: dict, number: int, state: list[dict] | None = None) -> dict:
    """Fit one fold and answer its validation rows. `state` is a preparation learned from the same rows before.

    For a stack, `members` holds the share of each member and what it says alone."""
    train, valid = fold_masks(df[FOLD].to_numpy(), spec["split"])[number]
    fitted = fit_pipeline(df, spec, train, state)
    members, answers, made = [], None, {}
    for member in fitted["model"].get("members", []):
        values = _answer(member, spec, df, valid, made)[0]
        answers = (0.0 if answers is None else answers) + member["share"] * values
        members.append((member["share"], decode(values, spec, fitted["model"])))
    if answers is None or _mixed_rows(fitted, df, valid) is not None:  # a stack is mixed as a whole
        answers = _answer(fitted, spec, df, valid)[0]
    gaps = None
    if spec.get("range") and spec["task"] == "classification":
        real, said = real_values(df, spec, valid), decode(answers, spec, fitted["model"])
        gaps = 1 - said[np.arange(len(real)), real.astype(int)] if said.ndim == 2 else np.abs(real - said)
    elif spec.get("range"):  # on the scale that this fold learned on
        scaled = {"scaled": target} if (target := fitted["model"].get("target")) else {}
        gaps = real_values(df, {**spec, **scaled}, valid) - answers
    return {
        **({} if gaps is None else {"gaps": gaps}),
        "fitted": fitted,
        "prep": fitted["prep"],
        "answers": decode(answers, spec, fitted["model"]),
        "ends": range_of(fitted, df, valid),
        "members": members,
    }


def cross_validate(
    df: pl.DataFrame,
    spec: dict,
    on_fold=None,
    learned: dict | None = None,
    on_member=None,
    results=None,
    own: dict | None = None,
    ends: dict | None = None,
    gaps: np.ndarray | None = None,
):
    """Fit and score every fold. Returns fold metrics, out-of-fold predictions and the last fold's fit.

    `learned` collects the preparation of each fold. Pass it again to try other model settings faster.
    For a stack, `on_member(fold, number, rows, share, predictions)` also gets what each member said.
    `results` gives what `fit_fold` found for each fold, when the folds are computed elsewhere.
    `own` holds the user's own scores, see `own_scores`. Without it they are read from the settings.
    `ends` gets the low and the high end of each validation row under "rows", if the model gives a range.
    `gaps`, a number per row, gets how far the answers were off, see `learn_range`.
    """
    learned = {} if learned is None else learned
    own = own_scores(spec) if own is None else own
    masks = fold_masks(df[FOLD].to_numpy(), spec["split"])
    actual = real_values(df, {**spec, "log_target": False})
    oof = np.full((df.height, *answer_width(spec)), np.nan)
    weight = row_weights(df, spec)
    scores, found = [], {}
    for number, (_, valid) in enumerate(masks):
        found = next(results) if results else fit_fold(df, spec, number, learned.get(number))
        learned[number] = found["prep"]
        oof[valid] = found["answers"]
        if ends is not None and found.get("ends") is not None:
            ends.setdefault("rows", np.full((df.height, 2), np.nan))[valid] = found["ends"]
        if gaps is not None and "gaps" in found:
            gaps[valid] = found["gaps"]
        much = None if weight is None else weight[valid]
        asked = {"own": own, "times": spec.get("times"), "weight": much}
        scores.append(score_metrics(actual[valid], oof[valid], spec["task"], spec["threshold"], **asked))
        if on_member:
            for i, (share, predicted) in enumerate(found["members"]):
                on_member(number, i, valid, share, predicted)
        if on_fold:
            on_fold(number + 1, len(masks))
    return scores, oof, actual, found["fitted"]


def predicted_labels(values: np.ndarray, spec: dict) -> pl.Series:
    """The answer for each row: the most likely or cheapest class, or for two classes the one the threshold gives."""
    names = np.array(spec.get("labels") or spec["classes"])
    chosen = chosen_class(values, spec["threshold"])
    return pl.Series(spec["target"], names[chosen], dtype=pl.String)


def probability_columns(spec: dict) -> list[str]:
    """Column names for the probabilities of three or more classes."""
    return [f"{spec['target']}_probability_{c}" for c in spec["classes"]]


def predictions_table(fitted: dict, df: pl.DataFrame, output: str = "label", refuse: bool = True):
    """Prediction table for rows that already went through the table steps, in input order.

    For a predicted number, `range` and `both` add the two ends of its range. Without one, `range` is refused.
    Without `refuse`, rows with new labels get an answer also where the model refuses them."""
    spec, ends = fitted["spec"], ()
    if refuse:
        refuse_new_labels(fitted, df)
    if output == "range" or (output == "both" and "around" in fitted):
        if "around" not in fitted:
            raise PipelineError(
                "This model gives no likely classes. Train it again with a range, such as 90%."
                if spec["task"] == "classification"
                else "This model gives no range around its answers. Train it again with a range.",
                "usage",
            )
        said, unseen = _answer(fitted, spec, df)
        values = decode(said, spec, fitted["model"])
        ends = range_ends(fitted, df, said, values) if spec["task"] == "regression" else ()
    else:
        values, unseen = predict_pipeline(fitted, df)
    target, columns = spec["target"], []
    if spec.get("id"):
        columns.append(df[spec["id"]])
    if spec["task"] in PATTERN_TASKS:
        columns += _pattern_columns(values, spec, output)
    elif is_survival(spec):
        columns += _survival_table(fitted, df, values, output)
    elif spec["task"] == "classification":
        label = predicted_labels(values, spec)
        if spec["target_type"] in WHOLE_TYPES:
            label = label.cast(pl.Int64)
        if output in ("label", "both", "range"):
            columns.append(label)
        if output in ("probability", "both") and is_multiclass(spec):
            names = probability_columns(spec)
            columns += [pl.Series(name, values[:, i]) for i, name in enumerate(names)]
        elif output in ("probability", "both"):
            columns.append(pl.Series(target if output == "probability" else f"{target}_probability", values))
        if output in ("both", "range") and "around" in fitted:
            names = np.array(spec.get("labels") or spec["classes"], dtype=object)
            likely = likely_classes(values, fitted["around"], spec["threshold"])
            columns.append(
                pl.Series(likely_column(spec), [", ".join(names[row]) for row in likely], dtype=pl.String)
            )
    else:
        # A number without end is no answer. It stays blank, and whoever writes the table says so.
        for name, some in zip([target, *range_columns(spec)], (values, *ends), strict=False):
            columns.append(pl.Series(name, np.where(np.isfinite(some), some, np.nan)).fill_nan(None))
    if spec.get("within") and not is_survival(spec):
        columns += _place_columns(df, spec, values)
    return pl.DataFrame(columns), unseen


def _place_columns(df: pl.DataFrame, spec: dict, values: np.ndarray) -> list[pl.Series]:
    """The list of each row and its place in there, 1 for the row that should come first."""
    names = [c for c in as_names(spec["within"]) if c != spec.get("id")]
    known = np.isfinite(values)
    place = places_in_lists(np.where(known, values, -np.inf), list_numbers(df, spec)) if df.height else []
    place = pl.Series(f"{spec['target']}_place", place, dtype=pl.Int64)
    return [
        *(df[c] for c in names),
        pl.select(pl.when(pl.Series(known)).then(place).alias(place.name)).to_series(),
    ]


def beyond_the_scale(fitted: dict, df: pl.DataFrame) -> dict[str, int]:
    """How many values lie outside of the lowest and highest in training, for columns scaled from 0 to 1."""
    found: dict[str, int] = {}
    for part in members_of(fitted) if fitted["model"].get("kind") == "stack" else [fitted]:
        for s in part.get("prep") or []:
            if s["kind"] == "number" and s.get("scale") == "minmax" and s["name"] not in found:
                seen = _numbers(df[s["name"]].drop_nulls(), {**s, "estimate": None})
                place = (seen - s["center"]) / s["spread"]
                found[s["name"]] = int(((place < -1e-9) | (place > 1 + 1e-9)).sum())
    return {name: count for name, count in found.items() if count}


def answers_out_of_reach(fitted: dict, table: pl.DataFrame) -> tuple[int, int]:
    """In a table of predicted numbers: how many are blank because they had no end, and how many are more than ten
    times the largest value the model learned from. Models from before this was kept only know the first."""
    target, most = fitted["spec"]["target"], fitted.get("largest")
    if fitted["spec"]["task"] != "regression" or target not in table.columns:
        return 0, 0
    return table[target].null_count(), int((table[target].abs() > 10 * most).sum()) if most else 0


def load_for_scoring(
    path: str | Path, dialect: dict | None, spec: dict, code: Path | None = None
) -> pl.DataFrame:
    """Read new rows exactly as training rows were read. Bad values stop the run; they never become blanks."""
    return prepare_for_scoring(scan(path, dialect), spec, code)


# ---- rules: what must be true of the values

RULE_KEYS = {"column", "min", "max", "allowed", "pattern", "unique", "formula", "when", "level", "share"}


def rule_columns(rule: dict) -> set[str]:
    """Every column that a rule reads."""
    names = {rule["column"]} if rule.get("column") else set()
    for key in ("formula", "when"):
        if rule.get(key):
            names |= formula_columns(rule[key])
    return names | set(rule.get("unique") or [])


def rename_rule(rule: dict, names: dict[str, str]) -> dict:
    """The same rule after its columns got other names."""
    out = dict(rule)
    if rule.get("column"):
        out["column"] = names.get(rule["column"], rule["column"])
    if rule.get("unique"):
        out["unique"] = [names.get(c, c) for c in rule["unique"]]
    for key in ("formula", "when"):
        if rule.get(key):
            out[key] = rename_in_formula(rule[key], names)
    return out


def rule_words(rule: dict) -> str:
    """A rule in one line, such as `age: 0 to 120` or `end >= start, only when kind == "stay"`."""
    if rule.get("formula"):
        text = rule["formula"]
    elif rule.get("unique"):
        text = f"{' + '.join(rule['unique'])}: not repeated"
    elif rule.get("allowed") is not None:
        shown, more = rule["allowed"][:6], len(rule["allowed"]) - 6
        text = (
            f"{rule['column']}: one of {', '.join(map(str, shown))}{f' and {more} more' if more > 0 else ''}"
        )
    elif rule.get("pattern"):
        text = f"{rule['column']}: written as {rule['pattern']}"
    else:
        low, high = rule.get("min"), rule.get("max")
        limits = (
            f"at most {high}" if low is None else f"at least {low}" if high is None else f"{low} to {high}"
        )
        text = f"{rule.get('column')}: {limits}"
    return f"{text}, only when {rule['when']}" if rule.get("when") else text


def check_rule(rule: dict) -> None:
    """Refuse a rule that is not complete, or that says two things at once."""
    if not isinstance(rule, dict):
        raise PipelineError('A rule is a group of settings, such as {"column": "age", "min": 0}.')
    if unknown := sorted(set(rule) - RULE_KEYS):
        raise PipelineError(
            f"Unknown setting in a rule: {', '.join(unknown)}. Known: {', '.join(sorted(RULE_KEYS))}."
        )
    limits = rule.get("min") is not None or rule.get("max") is not None
    kinds = [limits, *(bool(rule.get(k)) for k in ("allowed", "pattern", "unique", "formula"))]
    if sum(kinds) != 1:
        raise PipelineError(
            "A rule needs exactly one of these: min and max, allowed, pattern, unique or formula. Write two rules for "
            "two of them."
        )
    if (limits or rule.get("allowed") or rule.get("pattern")) and not isinstance(rule.get("column"), str):
        raise PipelineError("A rule with limits, allowed labels or a pattern needs a column.")
    for key in ("allowed", "unique"):
        if rule.get(key) and not isinstance(rule[key], list):
            raise PipelineError(f"{key} must be a list.")
    for key in ("pattern", "formula", "when"):
        if rule.get(key) and not isinstance(rule[key], str):
            raise PipelineError(f"{key} must be text.")
    if rule.get("level", "warn") not in ("warn", "stop"):
        raise PipelineError(f"level must be warn or stop. Got: {rule['level']!r}.")
    share = rule.get("share", 0)
    if isinstance(share, bool) or not isinstance(share, int | float) or not 0 <= share <= 100:
        raise PipelineError("share is the percentage of rows that may break the rule, from 0 to 100.")


def rule_tests(rule: dict, schema: pl.Schema) -> tuple[pl.Expr, pl.Expr]:
    """Which rows break a rule, and which rows it looks at. A blank in a column that is compared breaks no rule."""
    check_rule(rule)
    if absent := sorted(rule_columns(rule) - set(schema)):
        raise PipelineError(f"No column named {', '.join(absent)}.", "column_missing")
    looked = (
        _is_true(rule["when"], schema, "condition").fill_null(False) if rule.get("when") else pl.lit(True)
    )
    if rule.get("formula"):
        fits = _is_true(rule["formula"], schema, "rule")
    elif rule.get("unique"):
        names = [_EXACT + c if _EXACT + c in schema else c for c in rule["unique"]]
        # Each value may stand once among the rows that count; blanks are not compared.
        there = pl.all_horizontal(pl.col(c).is_not_null() for c in names) & looked
        fits = ~there | (pl.struct([there.alias("__there"), *names]).is_first_distinct())
    else:
        name, dtype = rule["column"], schema[rule["column"]]
        column = pl.col(name)
        if rule.get("allowed"):
            tests = (
                [column == _typed(v, dtype, name) for v in rule["allowed"]] if dtype != pl.String else None
            )
            fits = pl.any_horizontal(tests) if tests else column.is_in([str(v) for v in rule["allowed"]])
        elif rule.get("pattern"):
            if dtype != pl.String:
                raise PipelineError(
                    f"'{name}' does not hold text, so a pattern does not fit it. Use limits instead."
                )
            fits = column.str.contains(f"^(?:{rule['pattern']})$")
            try:
                pl.DataFrame({name: ["a"]}).select(fits)
            except pl.exceptions.PolarsError as error:
                raise PipelineError(f"This pattern cannot be read: {rule['pattern']}") from error
        else:
            if dtype in (pl.String, pl.Boolean):
                raise PipelineError(
                    f"'{name}' does not hold numbers or dates, so it has no lowest or highest value."
                )
            kind = pl.Float64() if dtype.is_integer() else dtype  # a limit may have decimals
            low, high = rule.get("min"), rule.get("max")
            ends = [column >= _typed(low, kind, name)] if low is not None else []
            ends += [column <= _typed(high, kind, name)] if high is not None else []
            fits = pl.all_horizontal(ends)
    return (~fits).fill_null(False) & looked, looked


_EXACT = "__exact "


def _with_exact(lf: pl.LazyFrame, repeated: set[str]) -> pl.LazyFrame:
    """Rows to calculate with, and beside them the exact values of the columns that a rule looks for repeats in. Two rows
    an hour apart, in the night in which the clocks went back, are not the same."""
    keep = [c for c, t in lf.collect_schema().items() if c in repeated and _is_exact(t)]
    return widened(lf.with_columns(pl.col(c).to_physical().alias(_EXACT + c) for c in keep))


def check_rules(lf: pl.LazyFrame, rules: list[dict], examples: int = 20) -> list[dict]:
    """How many rows break each rule, counted in one pass, with the first of them. A rule that cannot be checked on
    these columns says why. `broken` is true when more rows break it than its share allows."""
    lf = _with_exact(lf, {c for r in rules for c in r.get("unique") or ()})
    schema, found, tests = lf.collect_schema(), [], {}
    for number, rule in enumerate(rules):
        one = {"rule": rule_words(rule), "level": rule.get("level", "warn"), "share": rule.get("share", 0)}
        found.append(one | {"columns": sorted(rule_columns(rule))})
        try:
            tests[number] = rule_tests(rule, schema)
        except PipelineError as error:
            found[-1] |= {"not_checked": str(error), "broken": False}
    if not tests:
        return found
    ask = [e.sum().alias(f"{k}{n}") for n, pair in tests.items() for k, e in zip("bl", pair, strict=True)]
    counts = lf.select(pl.len().alias("rows"), *ask).collect(engine="streaming").row(0, named=True)
    first = {}
    for number, (bad, _) in tests.items():
        one, rows = found[number], int(counts[f"b{number}"] or 0)
        of = int(counts[f"l{number}"] or 0) if rules[number].get("when") else counts["rows"]
        one |= {"rows": rows, "of": of, "broken": rows > 0 and 100 * rows > one["share"] * of, "examples": []}
        if rows and examples:
            names = [
                pl.col(c).cast(pl.String) if schema[c].is_temporal() else pl.col(c)
                for c in one["columns"]
                if c != ROW
            ]
            place = pl.col(ROW) + 1 if ROW in schema else pl.int_range(1, pl.len() + 1)
            first[number] = lf.select(place.alias("__at"), bad.alias("__bad"), *names)
            first[number] = first[number].filter("__bad").drop("__bad").head(examples)
    for number, rows in zip(first, pl.collect_all(list(first.values())), strict=True):
        found[number]["examples"] = [
            {"row": at, "values": dict(zip(rows.columns[1:], values, strict=True))}
            for at, *values in rows.iter_rows()
        ]
    return found


def refuse_broken(df: pl.DataFrame, spec: dict, together: bool) -> None:
    """Stop when new rows break a rule that says so. Rows that are answered one by one have no share that may break
    it, so there a rule with a share only warns."""
    rules = [
        r for r in spec.get("rules", []) if r.get("level") == "stop" and (together or not r.get("share"))
    ]
    bad = [r for r in check_rules(df.lazy(), rules) if r["broken"]] if rules else []
    if not bad:
        return
    details = [
        {
            "row": e["row"],
            "column": ", ".join(r["columns"]),
            "message": f"breaks the rule {r['rule']}",
            "code": "rule_broken",
            "value": ", ".join("blank" if v is None else str(v) for v in e["values"].values()),
        }
        for r in bad
        for e in r["examples"]
    ]
    told = "; ".join(f"{r['rule']} ({r['rows']:,} of {r['of']:,} rows)" for r in bad)
    raise PipelineError(f"Some rows break a rule of this model: {told}.", "rule_broken", details[:20])


def rule_notes(spec: dict, df: pl.DataFrame) -> list[str]:
    """Said beside predictions when amounts have another sign, or rows break a rule that only warns."""
    signs = [df[SIGNS_SAID][0]] if SIGNS_SAID in df.columns and df.height else []
    return signs + [
        f"{r['rows']:,} of {r['of']:,} rows break the rule {r['rule']}."
        if df.height > 1
        else f"Breaks the rule {r['rule']}."
        for r in (check_rules(df.lazy(), spec["rules"], 0) if spec.get("rules") else [])
        if r.get("rows") and (r["broken"] or r["level"] == "stop")
    ]


def _with_names(lf: pl.LazyFrame, spec: dict) -> pl.LazyFrame:
    """The inputs in their types, and beside them what may say which row this is."""
    if not (more := may_come(spec, lf.collect_schema())):
        return cast_table(lf, spec["inputs"])
    typed = cast_table(lf.select(ROW, *spec["inputs"]), spec["inputs"])
    return pl.concat([typed, lf.select(e.alias(c) for c, e in more.items())], how="horizontal")


def without_point_zero(lf: pl.LazyFrame, types: dict[str, str]) -> pl.LazyFrame:
    """New rows in which 3.0 is written as 3 in each column of whole numbers. pandas adds the .0 to a whole column as
    soon as one of its cells is blank."""
    schema = lf.collect_schema()
    texts = [c for c, k in types.items() if k in WHOLE_TYPES and schema.get(c) == pl.String]
    return lf.with_columns(pl.col(c).str.replace(r"^(\s*[+-]?\d+)\.0+(\s*)$", "${1}${2}") for c in texts)


def typed_inputs(lf: pl.LazyFrame, spec: dict) -> pl.LazyFrame:
    """New rows in the types of the inputs, before any step, as the record of a live model keeps them."""
    types = read_inputs(spec)
    return cast_table(without_point_zero(lf, types), types)


def prepare_for_scoring(
    lf: pl.LazyFrame,
    spec: dict,
    code: Path | Code | None = None,
    from_rows: bool = True,
    refuse_unread: bool = True,
) -> pl.DataFrame:
    """Typed rows after the table steps. `from_rows` and `refuse_unread` are explained at `apply_steps`."""
    lf = without_point_zero(with_unread(lf, spec), spec["inputs"])
    schema, inputs = lf.collect_schema(), spec["inputs"]
    require_columns(schema, inputs)
    # One pass gives the typed rows and how many values there were. A second look is only needed for the message.
    checked = [c for c, k in inputs.items() if k not in WORD_TYPES]
    present = lf.select(_had_value(c, schema[c]).sum().alias(c) for c in checked)
    df, *counts = pl.collect_all([_with_names(lf, spec), *([present] if checked else [])], engine="streaming")
    if any(df[c].count() != n for table in counts for c, n in table.row(0, named=True).items()):
        failures = cast_failures(lf, inputs)
        details = [
            {
                **{"row": e["row"], "column": c, "message": f"does not fit type {inputs[c]}"},
                **{"code": "wrong_type", "expected": TYPES[inputs[c]]},
            }
            for c, f in failures.items()
            for e in f["examples"]
        ]
        summary = "; ".join(f"{c}: {f['count']}" for c, f in failures.items())
        raise PipelineError(
            f"Some values do not fit the training types ({summary}).", "type_mismatch", details
        )
    how = {"from_rows": from_rows, "refuse_unread": refuse_unread}
    df = apply_steps(df, spec["steps"], scoring=True, code=code, **how)[0]
    if refuse_unread:
        refuse_broken(df, spec, from_rows)
    if said := sign_words(lf, spec):  # for `rule_notes`, which sees no more than these rows
        df = df.with_columns(pl.lit(" ".join(said.values())).alias(SIGNS_SAID))
    return df


def write_csv(df: pl.DataFrame, path: str | Path) -> str:
    """Write bytes that are identical on every platform and return their SHA-256."""
    data = df.write_csv(line_terminator="\n").encode()
    Path(path).write_bytes(data)
    return hashlib.sha256(data).hexdigest()


def training_table(
    lf: pl.LazyFrame,
    types: dict,
    steps: list,
    target: str | None,
    code: Path | Code | None = None,
    event: str | None = None,
    outcomes: dict[str, str] | None = None,
):
    """Typed rows after the table steps, without rows whose target (or `event`, for survival) is missing. `outcomes`
    are new names for the values of the target."""
    df, log = steps_done(cast_table(lf, types, exact=True).collect(), steps, types, code=code)
    df = widened(df)
    if outcomes:
        df = df.with_columns(rename_outcomes(df[target], outcomes))
    if target:
        before = df.height
        df = df.filter(pl.all_horizontal(pl.col(c).is_not_null() for c in (target, event) if c))
        if df.height < before:
            log.append(
                {"step": len(log) + 1, "op": "target is missing", "before": before, "after": df.height}
            )
    return df, log


def summarize(scores: list[dict[str, float]]) -> dict[str, dict[str, float]]:
    """Mean and standard deviation of each metric over the folds that have it. A bias also gets its average `size`,
    because one of +40 and one of -40 are not a bias of 0."""
    out = {}
    for name in dict.fromkeys(k for s in scores for k in s):
        values = [s[name] for s in scores if name in s and math.isfinite(s[name])]
        if len(values) == len(scores):
            out[name] = {
                "mean": float(np.mean(values)),
                "sd": float(np.std(values, ddof=1)) if len(values) > 1 else 0.0,
            }
            if name == "bias":
                out[name]["size"] = float(np.mean(np.abs(values)))
    return out


# ---------------------------------------------------------------- patterns: no target to predict

PATTERN_TASKS = {"clustering": "groups of similar rows", "anomaly": "unusual rows"}
PATTERNS: dict[str, dict] = {
    "kmeans": {
        "label": called("scikit-learn", "Groups around a centre (k-means)"),
        "task": "clustering",
        "params": {"groups": None},
        "measure": "group_distance",
    },
    "gaussian_mixture": {
        "label": called("scikit-learn", "Overlapping groups (Gaussian mixture)"),
        "task": "clustering",
        "params": {"groups": None},
        "measure": "group_probability",
    },
    "distance": {
        "label": called("scikit-learn", "Far from the average row (Mahalanobis distance)"),
        "task": "anomaly",
        "params": {},
        "measure": "score",
    },
    "isolation_forest": {
        "label": called("scikit-learn", "Easy to separate from the rest (isolation forest)"),
        "task": "anomaly",
        "params": {"trees": 200, "rows_per_tree": 256},
        "measure": "score",
    },
    "neighbours": {
        "label": called(OWN, "Unlike its neighbours (LOF)"),
        "task": "anomaly",
        "params": {"neighbours": 50},
        "measure": "score",
    },
    "autoencoder": {
        "label": called("PyTorch", "Hard to rebuild from a few numbers (autoencoder)"),
        "task": "anomaly",
        "params": {
            "network": "",  # a drawing of one's own, in place of the two settings below
            "middle": 8,
            "layers": "64, 32",
            "over_time": "auto",  # numbered columns are readings in order; auto: those that combining tables made
            "noise": 0.2,
            "noise_kind": "swap",
            "learning_rate": 0.001,
            "weight_decay": 0.0,
            "batch_size": 0,  # 0: from the number of rows
            "max_epochs": 100,
            "patience": 10,
        },
        "choices": {"noise_kind": ["swap", "blank"], "over_time": ["auto", "yes", "no"]},
        "measure": "score",
    },
    "ecod": {
        "label": called("PyOD", "Extreme in its columns (ECOD)"),
        "task": "anomaly",
        "params": {},
        "measure": "score",
        "needs": "pyod",
    },
    "hbos": {
        "label": called("PyOD", "Rare values, added up (HBOS)"),
        "task": "anomaly",
        "params": {"bins": 10},
        "measure": "score",
        "needs": "pyod",
    },
    "gmm": {
        "label": called("PyOD", "Fits no kind of usual row (Gaussian mixture)"),
        "task": "anomaly",
        "params": {"kinds": None},
        "measure": "score",
        "needs": "pyod",
    },
    "mcd": {
        "label": called("PyOD", "Far from the most alike half (MCD)"),
        "task": "anomaly",
        "params": {},
        "measure": "score",
        "needs": "pyod",
    },
}
MAX_GROUPS = 50
FIT_ROWS = 200_000  # groups and distances are learned from at most this many rows; every row gets an answer
REBUILD_ROWS = 50_000  # and an autoencoder from at most these
CHECK_ROWS = 5_000  # the silhouette compares every pair of rows
CHECK_ROWS_ANOMALY = 50_000
SMALL = 20_000  # up to this many rows, groups are learned again 20 times instead of 5
WIDE = 300  # matrix columns; the size of these models grows with the square of it
BLOCK = 65_536
NEAR_ROWS = 2_000  # fewest rows for comparing a row with its neighbours
NEAR_BLOCK = 8_192
AVERAGES, ROWS_PER_AVERAGE, FEWEST_AVERAGED = 2_000, 20, 10
MCD_ROWS, KINDS_ROWS = 20_000, 50_000  # these two get slow on more, and hardly better
MOST_KINDS, SMALLEST_KIND = 6, 0.05  # tried when nobody says how many; a smaller kind is what is looked for
TAIL_STEPS = 400
TRIED_ROWS = 20_000


def check_pattern(name: str, task: str, params: dict) -> dict:
    """Fill in defaults and reject unknown methods and settings."""
    allowed = [k for k, m in PATTERNS.items() if m["task"] == task]
    if name not in allowed:
        raise PipelineError(
            f"Method '{name}' does not find {PATTERN_TASKS[task]}. Use one of: {', '.join(allowed)}."
        )
    defaults = PATTERNS[name]["params"]
    if unknown := set(params) - set(defaults):
        raise PipelineError(
            f"{PATTERNS[name]['label']} has no setting {', '.join(sorted(unknown))}. "
            f"Settings: {', '.join(defaults) or 'none'}."
        )
    params = {**defaults, **params}
    limits = {"groups": (2, MAX_GROUPS), "trees": (10, 2000), "rows_per_tree": (16, 65_536)}
    limits |= {"neighbours": (10, 200), "middle": (1, 512), "batch_size": (0, 1_000_000)}
    limits |= {"max_epochs": (1, 10_000), "patience": (1, 10_000), "bins": (3, 200), "kinds": (1, 20)}
    shares = {"noise": (0, 0.9), "learning_rate": (1e-7, 1), "weight_decay": (0, 100)}
    for key, value in params.items():
        if key == "layers":
            params[key] = ", ".join(str(n) for n in layer_sizes(value))
            continue
        if key == "network":
            if not isinstance(value, str):
                raise PipelineError("network must be the name of a drawn network, or empty.")
            continue
        if allowed := PATTERNS[name].get("choices", {}).get(key):
            if value not in allowed:
                raise PipelineError(f"{key} must be one of: {', '.join(allowed)}.")
            continue
        if key in shares:
            low, high = shares[key]
            if isinstance(value, bool) or not isinstance(value, int | float) or not low <= value <= high:
                raise PipelineError(f"{key} must be a number from {low} to {high}.")
            continue
        low, high = limits[key]
        if key in ("groups", "kinds") and value is None:  # chosen from the data
            continue
        if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
            raise PipelineError(f"{key} must be a whole number from {low:,} to {high:,}.")
    return params


def layer_sizes(value: Any) -> list[int]:
    """The layers before the narrow middle: "64, 32" or 64 becomes [64, 32] or [64]."""
    parts = str(value).replace(",", " ").split()
    if not 1 <= len(parts) <= 6 or not all(p.isdecimal() and 1 <= int(p) <= 4096 for p in parts):
        raise PipelineError("layers must be one to six whole numbers from 1 to 4,096, such as 64, 32.")
    return [int(p) for p in parts]


def some_rows(n: int, limit: int, seed: int) -> np.ndarray:
    """At most `limit` row positions, in order. The same ones each time for one seed."""
    if n <= limit:
        return np.arange(n)
    return np.sort(np.random.default_rng(seed).choice(n, limit, replace=False))


def fit_patterns(df: pl.DataFrame, spec: dict, mask: np.ndarray | None = None) -> dict:
    """Learn preparation and groups, or what a usual row looks like. No target is involved."""
    state = fit_prep(df, spec["features"], spec["prep"], spec["model"], mask)
    x, _ = apply_prep(df, state, mask, _learning_type(df, state, mask))
    if x.shape[1] == 0 or not np.any(np.ptp(x, axis=0) > 0):
        raise PipelineError("Every row has the same values in these columns, so there is nothing to find.")
    params = check_pattern(spec["model"], spec["task"], spec["params"])
    if spec["model"] == "neighbours" and mask is None and len(x) < NEAR_ROWS:
        raise PipelineError(
            f"{len(x):,} rows are too few to compare each with its neighbours. At least {NEAR_ROWS:,} are needed. "
            "Use the distance from the average row instead."
        )
    if spec["model"] == "mcd" and mask is None and len(x) < 5 * x.shape[1]:
        raise PipelineError(
            f"{len(x):,} rows are too few for {x.shape[1]:,} columns after encoding: this method needs 5 for each. "
            "Compare by fewer columns, or use the distance from the average row."
        )
    if spec["model"] in ("gaussian_mixture", "distance", "neighbours", "gmm", "mcd") and x.shape[1] > WIDE:
        raise PipelineError(
            f"These inputs become {x.shape[1]:,} columns after encoding; this method takes at most {WIDE}. "
            "Leave out columns with many labels, or use k-means or an isolation forest."
        )
    weight = row_weights(df, spec, mask)
    if weight is not None and spec["model"] != "kmeans":
        raise PipelineError(
            f"{PATTERNS[spec['model']]['label']} cannot use weights. Groups with k-means can."
        )
    if spec["model"] == "autoencoder":
        model = _fit_rebuilder({**spec, "params": params}, x, state)
    else:
        model = _fit_pattern(spec["model"], params, x, spec["seed"], spec["threads"], weight)
    if spec["model"] == "gmm":
        params = {**params, "kinds": len(model["weights"])}
    if spec["task"] == "clustering":
        return with_format({"spec": {**spec, "params": params}, "prep": state, "model": model})
    if spec["share"] is None:  # only the order of the rows is asked for
        return with_format({"spec": {**spec, "params": params}, "prep": state, "model": model})
    share = float(spec["share"])
    if not 0 < share < 0.5:
        raise PipelineError("The share of unusual rows must be above 0 and below 0.5.")
    scores = predict_patterns(model, x)
    count = min(max(1, round(len(scores) * share)), len(scores))
    threshold = float(np.partition(scores, len(scores) - count)[len(scores) - count])
    spec = {**spec, "params": params, "threshold": threshold}
    return with_format({"spec": spec, "prep": state, "model": model})


def _fit_pattern(
    name: str, params: dict, x: np.ndarray, seed: int, threads: int, weight: np.ndarray | None = None
) -> dict:
    """`weight` says how many cases each row stands for. Only k-means can use it."""
    import sklearn.cluster  # noqa: F401  a library loaded later would not follow the limit on threads
    from threadpoolctl import threadpool_limits

    with threadpool_limits(threads), warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        if name == "isolation_forest":
            return _fit_forest(params, x, seed)
        some = some_rows(len(x), FIT_ROWS, seed)
        rows, weight = x[some].astype(np.float64), None if weight is None else weight[some]
        if name == "distance":
            from sklearn.covariance import LedoitWolf

            found = LedoitWolf().fit(rows)
            whiten = np.linalg.inv(np.linalg.cholesky(found.covariance_)).T
            return {
                "kind": "distance",
                "center": found.location_.tolist(),
                "whiten": whiten.tolist(),
                "notes": [],
            }
        if name == "neighbours":
            return _fit_neighbours(params, rows, seed)
        if PATTERNS[name].get("needs") == "pyod":
            return _fit_pyod(name, params, rows, seed, caught)
        k = params["groups"]
        if k is None:
            raise PipelineError("Choose the number of groups.")
        different = len(np.unique(rows, axis=0)) if len(rows) <= 100_000 else k
        if different < k:
            raise PipelineError(f"There are only {different} different rows, too few for {k} groups.")
        if name == "kmeans":
            from sklearn.cluster import KMeans

            found = KMeans(k, n_init=10, random_state=seed).fit(rows, sample_weight=weight)
            order = np.argsort(
                -np.bincount(found.labels_, weight, minlength=k), kind="stable"
            )  # group 1 is the largest
            return {"kind": "centers", "centers": found.cluster_centers_[order].tolist(), "notes": []}
        from sklearn.mixture import GaussianMixture

        # The added variance keeps a group from closing in on a yes/no column that never varies inside it.
        found = GaussianMixture(k, reg_covar=0.01, n_init=3, max_iter=300, random_state=seed).fit(rows)
        order = np.argsort(-np.bincount(found.predict(rows), minlength=k), kind="stable")
        late = any("converge" in str(w.message) for w in caught)
        return {
            "kind": "mixture",
            "weights": found.weights_[order].tolist(),
            "centers": found.means_[order].tolist(),
            "whiten": found.precisions_cholesky_[order].tolist(),
            "bic": float(found.bic(rows)),
            "notes": ["The groups did not fully settle. Try fewer groups."] if late else [],
        }


def _fit_rebuilder(spec: dict, x: np.ndarray, state: list[dict]) -> dict:
    """A network that squeezes each row through a few numbers and gives it back. What usual rows have in common gets
    through; a row that does not follow it comes back wrong."""
    engine, params, notes = network_engine(), spec["params"], []
    rows = x[some_rows(len(x), REBUILD_ROWS, spec["seed"])]
    if graph := (spec.get("networks") or {}).get(params["network"]):
        narrow = engine.narrowest(graph, state)
        if narrow is not None and narrow >= x.shape[1]:
            notes.append(
                f"The narrowest place of this network lets {narrow} numbers through, and a row has {x.shape[1]}. It "
                "can copy rows and may miss unusual ones. Add a smaller layer in the middle."
            )
    else:
        middle = min(params["middle"], max(1, x.shape[1] // 2))
        if middle < params["middle"]:
            notes.append(
                f"The middle lets {middle} numbers through instead of {params['middle']}, because a row has only "
                f"{x.shape[1]} after the preparation. A wider one could copy each row."
            )
        names, way = [s["name"] for s in state if s["kind"] == "number"], params.get("over_time", "auto")
        # Names such as V1, V2 and V3 say nothing about time.
        if way == "auto":
            names = [n for n in names if re.search(r"_back_\d+$", n)]
        series = {} if way == "no" else engine.series_in(names)
        if way == "yes" and not series:
            raise PipelineError(
                "No columns are readings in order. Their names have to end in a number, such as speed_1 and speed_2."
            )
        graph = engine.squeezed(middle, layer_sizes(params["layers"]), bool(series))
    learned = engine.rebuild(spec, rows, state, graph)
    wrong = np.square(engine.predict(learned, rows) - rows)
    usual, spread = wrong.mean(axis=0, dtype=np.float64), rows.var(axis=0, dtype=np.float64)
    told = np.where(spread > 0, 1 - usual / np.where(spread > 0, spread, 1.0), 1.0)
    usual = np.where(spread > 0, np.maximum(usual, 1e-4 * spread), 1.0)
    return {
        "kind": "rebuilt",
        "network": learned,
        "usual": usual.tolist(),
        "told": told.tolist(),  # share of the differences between rows that comes back, for each column
        "notes": notes,
    }


def _path_length(rows: np.ndarray) -> np.ndarray:
    """Average number of splits needed to separate one of `rows` random rows."""
    rows = np.asarray(rows, dtype=np.float64)
    many = np.maximum(rows, 3)
    usual = 2 * (np.log(many - 1) + np.euler_gamma) - 2 * (many - 1) / many
    return np.where(rows <= 1, 0.0, np.where(rows <= 2, 1.0, usual))


def _fit_forest(params: dict, x: np.ndarray, seed: int) -> dict:
    from sklearn.ensemble import IsolationForest

    size = min(params["rows_per_tree"], len(x))
    forest = IsolationForest(n_estimators=params["trees"], max_samples=size, random_state=seed).fit(x)
    trees, steps = [], 0
    for estimator in forest.estimators_:
        tree = estimator.tree_
        leaf, own = tree.children_left < 0, np.arange(tree.node_count)
        depth = np.zeros(tree.node_count)
        for node in np.flatnonzero(~leaf):  # parents come before their children
            depth[[tree.children_left[node], tree.children_right[node]]] = depth[node] + 1
        steps = max(steps, int(depth.max()))
        trees.append(
            {  # a leaf points to itself, so a row can take the same number of steps in every tree
                "feature": np.where(leaf, 0, tree.feature).tolist(),
                "threshold": np.where(leaf, 0.0, tree.threshold).tolist(),
                "left": np.where(leaf, own, tree.children_left).tolist(),
                "right": np.where(leaf, own, tree.children_right).tolist(),
                "length": (depth + _path_length(tree.n_node_samples)).tolist(),
            }
        )
    return {"kind": "forest", "trees": trees, "steps": steps, "usual": float(_path_length(size)), "notes": []}


def _fit_neighbours(params: dict, x: np.ndarray, seed: int) -> dict:
    """The local outlier factor (LOF) against averages of small groups of rows, so that no real row is kept.

    Averages of few rows are dropped: a lone odd row must not make its surroundings normal."""
    from sklearn.cluster import MiniBatchKMeans

    count = max(1, min(AVERAGES, len(x) // ROWS_PER_AVERAGE))
    found = MiniBatchKMeans(count, random_state=seed, n_init=1, batch_size=NEAR_BLOCK).fit(x).labels_
    rows = np.bincount(found, minlength=count)
    sums = np.column_stack([np.bincount(found, column, minlength=count) for column in x.T])
    kept = rows >= FEWEST_AVERAGED
    centers, rows = sums[kept] / rows[kept, None], rows[kept]
    if len(centers) < FEWEST_AVERAGED:
        raise PipelineError(
            "Too many rows are the same to compare each with its neighbours. Use the distance instead."
        )
    k = min(params["neighbours"], len(centers) - 1)
    if len(centers) < 500:
        k = min(k, max(3, len(centers) // 10))
    away, near = _nearest(centers, centers, k + 1)
    others = near != np.arange(len(centers))[:, None]
    others[others.all(axis=1), -1] = False  # equal averages can push one out of its own list
    away, near = away[others].reshape(-1, k), near[others].reshape(-1, k)
    reach = away[:, -1]
    return {
        "kind": "neighbours",
        "centers": centers.tolist(),
        "rows": rows.tolist(),
        "neighbours": k,
        "reach": reach.tolist(),
        "density": (1 / (np.maximum(away, reach[near]).mean(axis=1) + 1e-10)).tolist(),
        "notes": [
            f"The model keeps {len(centers):,} averages of at least {rows.min():,} rows each, and no single row. That "
            "lowers the risk that a person is recognized, but guarantees nothing."
        ],
    }


def pyod_missing() -> str | None:
    """None when PyOD is there, otherwise what to do. Only learning needs it."""
    import importlib.util

    if importlib.util.find_spec("pyod") and importlib.util.find_spec("numba"):
        return None
    return f"This method needs PyOD, which is not installed. {how_to_install('pyod', 'pyod')}"


def _fit_pyod(name: str, params: dict, x: np.ndarray, seed: int, caught: list) -> dict:
    """Learn with PyOD, and keep only the numbers that answer for a row: no row, and nothing that needs PyOD again."""
    if why := pyod_missing():
        raise PipelineError(why, "missing_package")
    if name == "ecod":
        from pyod.models.ecod import ECOD, skew

        found, n = ECOD(), len(x)
        found.fit(x)
        left, right = (np.rint(np.exp(-u) * n).astype(np.int64) for u in (found.U_l, found.U_r))
        columns = [
            {
                "below": _tail(x[:, j], left[:, j]),
                "above": _tail(-x[:, j], right[:, j]),
                "both": bool(lean == 0),  # the same shape on both sides: both count
            }
            for j, lean in enumerate(skew(x))
        ]
        return {"kind": "tails", "rows": n, "fewest": FEWEST_AVERAGED, "columns": columns, "notes": []}
    if name == "hbos":
        from pyod.models.hbos import HBOS

        found = HBOS(n_bins=params["bins"]).fit(x)
        return {
            "kind": "bins",
            "edges": found.bin_edges_.T.tolist(),
            "scores": (-np.log2(found.hist_ + found.alpha)).T.tolist(),
            "margin": found.tol,
            "notes": [],
        }
    if name == "gmm":
        return _fit_kinds(params["kinds"], x[some_rows(len(x), KINDS_ROWS, seed)], seed, caught)
    from pyod.models.mcd import MCD
    from scipy.linalg import eigh, rq

    found = MCD(random_state=seed).fit(x[some_rows(len(x), MCD_ROWS, seed)])
    # The distance is a sum of squares over an upper triangle, as for the plain distance.
    sizes, ways = eigh(found.precision_)
    whiten = np.triu(rq(ways * np.sqrt(np.maximum(sizes, 0)))[0])
    notes = []
    if any("Determinant" in str(w.message) for w in caught):
        notes.append(
            "Which half of the rows is the most alike was not clear here, so another seed can give another answer. "
            "Compare with a second method."
        )
    return {"kind": "distance", "center": found.location_.tolist(), "whiten": whiten.tolist(), "notes": notes}


def _tail(values: np.ndarray, rows: np.ndarray) -> dict:
    """How many rows lie at or below a value, at up to `TAIL_STEPS` values, dense at the end. `rows` is the exact number
    for each row. The outermost rows stay unnamed: none of the values has fewer than `FEWEST_AVERAGED` rows behind it."""
    order = np.argsort(values, kind="stable")
    values, rows = values[order], rows[order]
    first = min(FEWEST_AVERAGED, len(values))
    places = np.unique(np.geomspace(first, len(values), TAIL_STEPS).round().astype(np.int64)) - 1
    if len(different := np.flatnonzero(np.diff(values, append=np.inf))) <= TAIL_STEPS:
        places = different[rows[different] >= first]
    kept, at = np.unique(values[places], return_index=True)
    return {"values": kept.tolist(), "rows": rows[places][at].tolist()}


def _tail_score(tail: dict, values: np.ndarray, rows: int, fewest: int) -> np.ndarray:
    """How rare it is to lie so far out: minus the logarithm of the share of rows at least as far."""
    count = np.array([min(fewest, rows), *tail["rows"]], dtype=np.float64)
    return -np.log(count / rows)[np.searchsorted(np.array(tail["values"]), values, side="right")]


def _tail_scores(model: dict, x: np.ndarray) -> np.ndarray:
    """ECOD: for each column how rare a value is on its rarer side. Added up."""
    total = np.zeros(len(x))
    for j, column in enumerate(model["columns"]):
        low = _tail_score(column["below"], x[:, j], model["rows"], model["fewest"])
        high = _tail_score(column["above"], -x[:, j], model["rows"], model["fewest"])
        total += low + high if column["both"] else np.maximum(low, high)
    return total


def _bin_scores(model: dict, x: np.ndarray) -> np.ndarray:
    """HBOS: for each column, how thinly the bar of the histogram is filled that a value falls in. Added up."""
    total = np.zeros(len(x))
    for j, (edges, scores) in enumerate(zip(model["edges"], model["scores"], strict=True)):
        edges, values = np.array(edges), x[:, j]
        near = edges[0] - model["margin"] * (edges[1] - edges[0])
        far = edges[-1] + model["margin"] * (edges[-1] - edges[-2])
        at = np.clip(np.searchsorted(edges, values, side="left") - 1, 0, len(scores) - 1)
        total += np.where((values < near) | (values > far), max(scores), np.array(scores)[at])
    return total


def _fit_kinds(kinds: int | None, x: np.ndarray, seed: int, caught: list) -> dict:
    """A Gaussian mixture: each kind of usual row has its own middle, spread and links between columns."""
    from pyod.models.gmm import GMM

    def fit(k: int, rows: np.ndarray) -> Any:
        if len(rows) < 10 * k:
            return None
        return GMM(k, reg_covar=0.01, random_state=seed).fit(rows).detector_

    tried = []
    if kinds is None:
        few = x[some_rows(len(x), TRIED_ROWS, seed)]
        for k in range(1, MOST_KINDS + 1):
            if found := fit(k, few):
                tried.append(
                    {"kinds": k, "bic": float(found.bic(few)), "smallest": float(found.weights_.min())}
                )
        fair = [t for t in tried if t["smallest"] >= SMALLEST_KIND]
        if not fair:
            raise PipelineError("There are too few rows to look for kinds of usual rows.")
        kinds = min(fair, key=lambda t: t["bic"])["kinds"]
    found = fit(kinds, x)
    if found is None:
        raise PipelineError(f"{len(x):,} rows are too few for {kinds} kinds of usual rows. Use fewer.")
    order = np.argsort(-found.weights_, kind="stable")
    late = any("converge" in str(w.message) for w in caught)
    return {
        "kind": "density",
        "weights": found.weights_[order].tolist(),
        "centers": found.means_[order].tolist(),
        "whiten": found.precisions_cholesky_[order].tolist(),
        "tried": tried,
        "notes": ["The kinds of usual rows did not fully settle. Try fewer."] if late else [],
    }


def _nearest(x: np.ndarray, centers: np.ndarray, k: int) -> tuple[np.ndarray, np.ndarray]:
    """Distance to and number of the `k` nearest centres, nearest first.

    A fast product finds the candidates, a few more than needed. Their distance is then added up column by column,
    because the last digits of a product depend on the batch size."""
    rough = np.sum(x * x, axis=1)[:, None] + np.sum(centers * centers, axis=1) - 2 * (x @ centers.T)
    some = min(k + 16, len(centers))
    near = np.sort(np.argpartition(rough, some - 1, axis=1)[:, :some], axis=1)
    away = np.zeros(near.shape)
    for j in range(centers.shape[1]):
        away += (x[:, j, None] - centers[:, j][near]) ** 2
    order = np.argsort(away, axis=1, kind="stable")[:, :k]
    return np.sqrt(np.take_along_axis(away, order, axis=1)), np.take_along_axis(near, order, axis=1)


def _neighbour_scores(model: dict, x: np.ndarray) -> np.ndarray:
    """How much thinner it is around a row than around its neighbours. About 1 is usual."""
    centers, reach, density = (np.array(model[k], dtype=np.float64) for k in ("centers", "reach", "density"))
    scores = np.empty(len(x))
    for i in range(0, len(x), NEAR_BLOCK):
        away, near = _nearest(x[i : i + NEAR_BLOCK], centers, model["neighbours"])
        spread = np.maximum(away, reach[near]).mean(axis=1) + 1e-10
        scores[i : i + NEAR_BLOCK] = density[near].mean(axis=1) * spread
    return scores


def predict_patterns(model: dict, x: np.ndarray) -> np.ndarray:
    """For groups: a table with one number per group, the highest where the row belongs. That is the
    probability of the group, or minus the distance to its centre. For unusual rows: a score, higher is
    more unusual. A row gets the same answer alone or in a batch of millions."""
    parts = [_predict_block(model, x[i : i + BLOCK]) for i in range(0, max(len(x), 1), BLOCK)]
    return np.concatenate(parts)


def _predict_block(model: dict, x: np.ndarray) -> np.ndarray:
    if model["kind"] == "forest":
        return _forest_scores(model, x)
    if model["kind"] == "rebuilt":  # each column counts by how well it is usually rebuilt
        wrong = np.square(network_engine().predict(model["network"], x) - x) / np.array(model["usual"])
        total = np.zeros(len(x))
        for column in wrong.T:
            total += column
        return np.sqrt(total / x.shape[1])
    x = x.astype(np.float64)
    if model["kind"] == "neighbours":
        return _neighbour_scores(model, x)
    if model["kind"] == "distance":
        return np.sqrt(_squares(x, model["center"], model["whiten"]))
    if model["kind"] == "centers":
        return -np.sqrt(np.column_stack([_squares(x, c, None) for c in model["centers"]]))
    if model["kind"] == "tails":
        return _tail_scores(model, x)
    if model["kind"] == "bins":
        return _bin_scores(model, x)
    logs = _kind_chances(model, x)
    if model["kind"] == "density":
        top = logs.max(axis=1)
        return -(top + np.log(np.exp(logs - top[:, None]).sum(axis=1)))
    odds = np.exp(logs - logs.max(axis=1, keepdims=True))
    return odds / odds.sum(axis=1, keepdims=True)


def _kind_chances(model: dict, x: np.ndarray) -> np.ndarray:
    """Logarithm of how likely a row is under each part of a mixture."""
    logs = []
    for weight, center, whiten in zip(model["weights"], model["centers"], model["whiten"], strict=True):
        spread = float(np.sum(np.log(np.diag(whiten)))) - 0.5 * len(center) * math.log(2 * math.pi)
        logs.append(math.log(max(weight, 1e-300)) + spread - 0.5 * _squares(x, center, whiten))
    return np.column_stack(logs)


def _squares(x: np.ndarray, center: list, whiten: list | None) -> np.ndarray:
    """Squared distance to a centre. Column by column, because matrix products depend on the batch size."""
    total = np.zeros(len(x))
    if whiten is None:
        for j, middle in enumerate(center):
            total += (x[:, j] - middle) ** 2
        return total
    for j in range(len(center)):  # `whiten` is upper triangular
        part = np.zeros(len(x))
        for i in range(j + 1):
            if whiten[i][j]:
                part += (x[:, i] - center[i]) * whiten[i][j]
        total += part**2
    return total


def _forest_scores(model: dict, x: np.ndarray) -> np.ndarray:
    x, rows, total = x.astype(np.float32), np.arange(len(x)), np.zeros(len(x))
    if not 0 <= model["steps"] <= 64:
        raise PipelineError("The model file is damaged.", "integrity")
    try:
        for tree in model["trees"]:
            feature, threshold = np.array(tree["feature"]), np.array(tree["threshold"])
            left, right, node = (
                np.array(tree["left"]),
                np.array(tree["right"]),
                np.zeros(len(x), dtype=np.int64),
            )
            for _ in range(model["steps"]):
                node = np.where(x[rows, feature[node]] <= threshold[node], left[node], right[node])
            total += np.array(tree["length"])[node]
    except IndexError as error:
        raise PipelineError("The model file is damaged.", "integrity") from error
    return 2.0 ** (-total / (len(model["trees"]) * max(model["usual"], 1e-12)))


def group_numbers(values: np.ndarray) -> np.ndarray:
    """The group of each row, counted from 1."""
    return values.argmax(axis=1) + 1


def _pattern_columns(values: np.ndarray, spec: dict, output: str) -> list[pl.Series]:
    """`label`: the group with its name if it has one, or yes/no. `probability`: the number behind it."""
    name, measure = spec["target"], PATTERNS[spec["model"]]["measure"]
    if spec["task"] == "clustering":
        answer, number = group_numbers(values), np.abs(values.max(axis=1))
    else:
        answer, number = values >= spec["threshold"], values
        measure = f"{name}_{measure}"
    label, behind = [pl.Series(name, answer)], [pl.Series(measure, number)]
    if names := spec.get("group_names"):
        known = np.array([names.get(str(g + 1)) or f"Group {g + 1}" for g in range(values.shape[1])])
        label.append(pl.Series(f"{name}_name", known[answer - 1], dtype=pl.String))
    return {"label": label, "probability": behind, "both": label + behind}[output]


def group_scores(x: np.ndarray, groups: np.ndarray) -> dict[str, float]:
    """How clear groups are. `silhouette`: how much closer rows are to their own group than to the next one, from
    -1 to 1. `davies_bouldin`: how wide groups are against the distance between them; lower is better.
    `calinski_harabasz`: the spread between groups against the spread inside them."""
    from sklearn.metrics import calinski_harabasz_score, davies_bouldin_score, silhouette_score

    if not 1 < len(np.unique(groups)) < len(groups):  # one group, or a group for every row
        return {"silhouette": 0.0}
    return {
        "silhouette": float(silhouette_score(x, groups)),
        "davies_bouldin": float(davies_bouldin_score(x, groups)),
        "calinski_harabasz": float(calinski_harabasz_score(x, groups)),
    }


def _came_back(first: np.ndarray, second: np.ndarray, before: int, after: int) -> list[float | None]:
    """For each group of `first`, the best overlap with any group of `second`."""
    pairs = np.bincount((first - 1) * after + second - 1, minlength=before * after).reshape(before, after)
    own = pairs.sum(axis=1)
    best = (pairs / np.maximum(own[:, None] + pairs.sum(axis=0) - pairs, 1)).max(axis=1)
    return [float(b) if rows else None for b, rows in zip(best, own, strict=True)]


def rounds_for(task: str, rows: int) -> int:
    """How often an answer is learned again. One group needs more rounds than all of them together."""
    return 20 if task == "clustering" and rows <= SMALL else 5


def check_patterns(
    df: pl.DataFrame, spec: dict, fitted: dict, on_round=None, returned: list[list] | None = None
) -> list[dict]:
    """How much the answer depends on which rows were seen: learn again from random halves of the rows.

    `stability` compares both answers for the same rows. For groups it is the adjusted Rand index: 1 is the
    same grouping, 0 is chance. For unusual rows it is the rows that both flag, out of all that either flags.
    `group_scores` says how clear the groups are.

    `returned` collects, for each round, how much of every group came back: the rows in both the group and the
    new group most like it, out of all rows in either (Jaccard). None where no row of the group was looked at.
    """
    from sklearn.metrics import adjusted_rand_score

    groups, seed, n = spec["task"] == "clustering", spec["seed"], df.height
    looked = some_rows(n, CHECK_ROWS_ANOMALY, seed)
    few = some_rows(n, CHECK_ROWS, seed) if groups else looked
    looked = np.union1d(looked, few)  # a small group would hardly be seen among the few
    few, sample = np.searchsorted(looked, few), df[looked]
    usual, _ = predict_pipeline(fitted, sample)
    x = apply_prep(sample[few], fitted["prep"])[0] if groups else None
    rounds, repeats = [], rounds_for(spec["task"], n)
    for number in range(repeats):
        rng = np.random.default_rng([seed, number])
        half = np.zeros(n, dtype=bool)
        half[rng.choice(n, min(n // 2, FIT_ROWS), replace=False)] = True
        other = fit_patterns(df, {**spec, "seed": seed + number + 1, "share": None}, half)
        again, _ = predict_pipeline(other, sample)
        if groups:
            first, second = group_numbers(usual), group_numbers(again)
            if returned is not None:
                returned.append(_came_back(first, second, usual.shape[1], again.shape[1]))
            scores = {"stability": float(adjusted_rand_score(first[few], second[few]))}
            scores |= group_scores(x, second[few])
        else:
            count = max(1, round(len(usual) * spec["share"]))
            first, second = (set(np.argsort(-v, kind="stable")[:count].tolist()) for v in (usual, again))
            scores = {"stability": len(first & second) / len(first | second)}
        rounds.append(scores)
        if on_round:
            on_round(number + 1, repeats)
    return rounds
