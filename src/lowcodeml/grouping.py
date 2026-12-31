"""What one row of a grouped table stands for: each value of a column, a range of numbers, or a step of time.

Every grouping gives a row a place, which can be sorted, and every place a value for the new table. `groups.py` puts
them into its query. Limits that were found in the data are kept with the recipe, so new rows fall into the same ranges.
"""

from __future__ import annotations

import itertools
import math
import re
from decimal import ROUND_FLOOR, Decimal
from typing import Any

import duckdb

from . import in_time
from .portable import PipelineError
from .sql import quoted

RANGES, STEPS = ("width", "equal", "limits"), ("every", "weekday", "hour")
WAYS = ("each", *RANGES, *STEPS)
FITS = {
    "number": ("each", *RANGES),
    "date": ("each", *STEPS),
}  # everything else can only be taken value by value
UNITS = ("minute", "hour", "day", "week", "month", "quarter", "year")
WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
MOST_RANGES = 200
MOST_VALUES = 1_000  # values of one column that are put together
MOST_KEYS = 10
USUAL_RANGES, USUAL_PARTS, USUAL_LIMITS = 8, 4, 3
FEW = 20  # different values of a number up to here are taken one by one
USUAL_STEPS = 100  # the first unit with at most this many steps is suggested
_SECONDS = {"minute": 60, "hour": 3600, "day": 86400, "week": 604800, "month": 2629746, "quarter": 7889238}
_SECONDS["year"] = 31556952
_NUMBERS = re.compile(r"int|decimal|float|double")
_KNOWN = {
    "each": {"together"},
    "width": {"size"},
    "equal": {"parts", "limits"},
    "limits": {"limits"},
    "every": {"number", "unit", "week"},
    "weekday": {"week"},
    "hour": set(),
}
_ALWAYS = {"column", "way", "name", "blanks", "empty"}


# ---- the settings


def checked(by: Any) -> list[dict]:
    """The groupings as they were given, or why they make no sense. Which columns exist is checked later."""
    out = []
    for given in [by] if isinstance(by, str | dict) else by or []:
        one = (
            {"column": given}
            if isinstance(given, str)
            else {k: v for k, v in dict(given).items() if v is not None}
        )
        column, way = one.get("column"), one.get("way")
        if not column or not isinstance(column, str):
            raise PipelineError("Every grouping needs a column.")
        if way is None:  # what was set says which way is meant
            way = next((w for w, k in (("width", "size"), ("equal", "parts"), ("limits", "limits"),
                                       ("every", "unit"), ("each", "together")) if k in one), None)  # fmt: skip
        if way is not None and way not in WAYS:
            raise PipelineError(f"way of {column} must be one of: {', '.join(WAYS)}.")
        known = _ALWAYS | (_KNOWN[way] if way else set())
        if unknown := one.keys() - known:
            raise PipelineError(
                f"Unknown setting for {column}{f' with {way}' if way else ''}: {', '.join(sorted(unknown))}."
            )
        one |= {"way": way} if way else {}
        _check_settings(column, one)
        out.append(
            {
                k: one[k]
                for k in ("column", "way", *(k for k in one if k not in ("column", "way")))
                if k in one
            }
        )
    if len(out) > MOST_KEYS:
        raise PipelineError(f"Group by at most {MOST_KEYS} columns at once.", "too_large")
    keys = [(o["column"], "ranges" if o.get("way") in RANGES else o.get("way")) for o in out]
    if twice := next((c for c, w in keys if keys.count((c, w)) > 1), None):
        raise PipelineError(f"{twice} is grouped in the same way twice.")
    return out


def _check_settings(column: str, one: dict) -> None:
    for key in ("blanks", "empty"):
        if not isinstance(one.get(key, True), bool):
            raise PipelineError(f"{key} of {column} must be true or false.")
    if "name" in one and not str(one["name"]).strip():
        raise PipelineError(f"The new name of {column} is empty.")
    if "size" in one and not (_is_number(one["size"]) and one["size"] > 0):
        raise PipelineError(f"The width of the ranges of {column} must be a number above 0.")
    if "parts" in one and not (_is_whole(one["parts"]) and 2 <= one["parts"] <= MOST_RANGES):
        raise PipelineError(f"{column} can be cut into 2 to {MOST_RANGES} ranges.")
    if "limits" in one:
        limits = one["limits"]
        if not isinstance(limits, list | tuple) or not limits or not all(map(_is_number, limits)):
            raise PipelineError(f"The limits of {column} must be numbers, such as 18, 40, 65.")
        if len(limits) >= MOST_RANGES:
            raise PipelineError(f"{column} can have at most {MOST_RANGES} ranges.", "too_large")
        one["limits"] = sorted({_plain(x) for x in limits})
    if "number" in one and not (_is_whole(one["number"]) and 1 <= one["number"] <= 1000):
        raise PipelineError(f"The number of {column}'s steps must be a whole number from 1 to 1,000.")
    if "unit" in one:
        one["unit"] = str(one["unit"]).lower().removesuffix("s")
        if one["unit"] not in UNITS:
            raise PipelineError(f"unit of {column} must be one of: {', '.join(UNITS)}.")
        number = one.get("number", 1)
        whole = {"minute": 60, "hour": 24}.get(one["unit"])
        if whole and whole % number:
            fits = ", ".join(str(n) for n in range(1, whole) if whole % n == 0)
            of = "an hour" if one["unit"] == "minute" else "a day"
            raise PipelineError(
                f"Steps of {number} {one['unit']}s don't fill {of}, so they would start at another time in each. "
                f"Use {fits}, or a longer unit."
            )
    if one.get("week", "monday") not in ("monday", "sunday"):
        raise PipelineError("week must be monday or sunday.")
    if "together" in one:
        groups = one["together"]
        if not isinstance(groups, dict) or not all(
            isinstance(v, list | tuple) and v for v in groups.values()
        ):
            raise PipelineError(f"together of {column} must be groups of values: {{name: [value, value]}}.")
        groups = {str(n).strip(): list(dict.fromkeys(map(_text, v))) for n, v in groups.items()}
        values = [v for some in groups.values() for v in some]
        if "" in groups:
            raise PipelineError(f"A group of values of {column} has no name.")
        if twice := next((v for v in values if values.count(v) > 1), None):
            raise PipelineError(f"'{twice}' of {column} is in two groups. A value can be in one.")
        if len(values) > MOST_VALUES:
            raise PipelineError(
                f"At most {MOST_VALUES:,} values of {column} can be put together.", "too_large"
            )
        one["together"] = groups


def _is_number(x: Any) -> bool:
    return isinstance(x, int | float) and not isinstance(x, bool) and math.isfinite(x)


def _is_whole(x: Any) -> bool:
    return isinstance(x, int) and not isinstance(x, bool)


def _text(value: Any) -> str:
    return {True: "true", False: "false"}[value] if isinstance(value, bool) else str(value)


def _plain(x: float | Decimal) -> int | float:
    return int(x) if x == int(x) else float(x)


def shown(x: float) -> str:
    """A limit as it stands in a label and in SQL."""
    return format(Decimal(repr(x)), "f")


def labels(limits: list[float]) -> list[str]:
    """The names of the ranges. The first one is below all limits, and the last one has no end."""
    named = [shown(x) for x in limits]
    between = [f"{a} to under {b}" for a, b in itertools.pairwise(named)]
    return [f"under {named[0]}", *between, f"{named[-1]} or more"]


def lowest(label: str) -> float:
    """Where a range starts, to put labels in order that are from two times."""
    found = re.match(r"(under )?(-?[\d.]+)", label)
    return -math.inf if not found or found[1] else float(found[2])


_STEP = re.compile(rf"(?:every )?(\d+)? ?({'|'.join(UNITS)})s?", re.IGNORECASE)


def written(by: Any) -> list[dict]:
    """The groupings as somebody writes them in a line: a column alone, or beside "15 minutes", 18,40,65 or "weekday"."""
    pairs = by.items() if isinstance(by, dict) and "column" not in by else [
        (b, None) if isinstance(b, str) else (b.get("column"), b) for b in ([by] if isinstance(by, str | dict) else by or [])
    ]  # fmt: skip
    out = []
    for column, how in pairs:
        for one in how if isinstance(how, list) and how and not any(map(_is_number, how)) else [how]:
            out.append({"column": column} | _written(column, one))
    return out


def _written(column: str, how: Any) -> dict:
    if how is None:
        return {}
    if isinstance(how, dict):
        return how
    if isinstance(how, list | tuple):
        return {"way": "limits", "limits": list(how)}
    text = str(how).strip()
    if text == "hour of the day":
        return {"way": "hour"}
    if text in ("each", "weekday", "width", "equal", "every", "limits"):
        return {"way": text}
    if found := re.fullmatch(r"(equal|width)[ :](\d+(?:\.\d+)?)", text):
        return (
            {"way": "equal", "parts": int(float(found[2]))}
            if found[1] == "equal"
            else {"way": "width", "size": _plain(float(found[2]))}
        )
    if found := _STEP.fullmatch(text):
        return {"way": "every", "number": int(found[1] or 1), "unit": found[2].lower()}
    try:
        return {"way": "limits", "limits": [float(x) for x in text.split(",")]}
    except ValueError:
        raise PipelineError(
            f"'{text}' says no way to group {column}. Use each, weekday, 'hour of the day', a length of time such as '15 "
            "minutes', limits such as 18,40,65, 'width 10' or 'equal 4'."
        ) from None


# ---- one grouping, looked at in the data


class Key:
    """One grouping of a table. `place` is the SQL for a row, and `value` that for the new table."""

    def __init__(self, db: duckdb.DuckDBPyConnection, source: str, spec: dict, kind: Any, zone: str | None,
                 listed: list | None, names: bool = False):  # fmt: skip
        self.db, self.source, self.spec, self.column = db, source, dict(spec), spec["column"]
        self.type, self.zone, self.listed = kind, zone, listed
        self.names = names  # its numbers say who or which, such as a shop, and are no amounts
        self.kind = kind_of(kind)
        self.zoned = kind.id == "timestamp with time zone"
        self.whole = "int" in kind.id
        self.limits: list[float] = []
        self.notes: list[str] = []
        fits = FITS.get(self.kind, ("each",))
        way = self.spec.get("way")
        if way and way not in fits:
            holds = {"date": "dates", "yes/no": "yes or no"}.get(self.kind, f"{self.kind}s")
            raise PipelineError(
                f"{self.column} holds {holds}, so it can't be grouped by {way}. Use: {', '.join(fits)}.",
                "way",
            )
        self.days = self.kind == "date" and (kind.id == "date" or self._only_days())
        if not way:
            self._suggest()
        getattr(self, f"_settle_{self.way}")()

    @property
    def way(self) -> str:
        return self.spec["way"]

    @property
    def name(self) -> str:
        """What the new column is called, if nothing else has that name."""
        of = {"weekday": "weekday_of_", "hour": "hour_of_"}.get(self.way, "")
        return self.spec.get("name") or f"{of}{self.column}"

    def _ask(self, text: str) -> tuple:
        return self.db.execute(f"SELECT {text} FROM {self.source}").fetchall()[0]

    # -- what is suggested

    def _only_days(self) -> bool:
        x = self._clock("")
        return self._ask(f"bool_and({x} = date_trunc('day', {x}))")[0] is not False

    def _suggest(self) -> None:
        self.spec["way"] = "each"
        if self.kind == "number":
            different = self._ask(f"approx_count_distinct({quoted(self.column)})")[0]
            self.spec["way"] = "each" if different <= FEW or self.listed or self.names else "width"
        elif self.kind == "date":
            self.spec["way"] = "every"

    def _settle_each(self) -> None:
        if groups := self.spec.get("together"):
            named = [f"({_words(v)})" for some in groups.values() for v in some]
            gone = self.db.execute(
                f"SELECT v FROM (VALUES {', '.join(named)}) AS g(v) ANTI JOIN (SELECT DISTINCT CAST({quoted(self.column)} "
                f"AS VARCHAR) AS v FROM {self.source}) USING (v) ORDER BY v"
            ).fetchall()
            self.gone = [v for (v,) in gone]

    def _finite(self) -> str:
        x = quoted(self.column)
        return f"{x} IS NOT NULL" + (f" AND isfinite({x})" if self.type.id in ("float", "double") else "")

    def _ends(self) -> tuple[Decimal, Decimal] | None:
        x = quoted(self.column)
        low, high = self._ask(f"min({x}) FILTER ({self._finite()}), max({x}) FILTER ({self._finite()})")
        return None if low is None else (Decimal(str(low)), Decimal(str(high)))

    def _nice(self, ranges: int) -> Decimal:
        """A round width that gives about so many ranges."""
        ends = self._ends()
        span = ends[1] - ends[0] if ends else Decimal(0)
        if not span:
            return Decimal(1)
        rough = span / ranges
        ten = Decimal(10) ** (rough.adjusted())
        nice = next(ten * n for n in (1, 2, 5, 10) if ten * n >= rough)
        return max(nice, Decimal(1)) if self.whole else nice

    def _settle_width(self) -> None:
        size = self.spec.setdefault("size", _plain(self._nice(USUAL_RANGES)))
        size, ends = Decimal(repr(size)), self._ends()
        if not ends:
            self.limits = [0]
            return
        first = int((ends[0] / size).to_integral_value(ROUND_FLOOR))
        last = int((ends[1] / size).to_integral_value(ROUND_FLOOR)) + 1
        if last - first > MOST_RANGES:
            raise PipelineError(
                f"A width of {shown(self.spec['size'])} gives {last - first:,} ranges of {self.column}. At most {MOST_RANGES} "
                f"are possible. Use {shown(_plain(self._nice(MOST_RANGES // 2)))} or more.",
                "too_large",
            )
        self.limits = [_plain(size * n) for n in range(first, last + 1)]

    def _settle_equal(self) -> None:
        parts = self.spec.setdefault(
            "parts", len(self.spec["limits"]) + 1 if "limits" in self.spec else USUAL_PARTS
        )
        if "limits" not in self.spec:  # found once, then they stay
            self.spec["limits"] = self._equal(parts)
        self.limits = self.spec["limits"]

    def _equal(self, parts: int) -> list[float]:
        """Limits with about the same number of rows between them. Of all numbers that part the rows in the same way it
        is the shortest one."""
        x = quoted(self.column)
        rows = self._ask(f"count(*) FILTER ({self._finite()})")[0]
        starts = sorted({rows * n // parts for n in range(1, parts)} - {0})
        if starts:
            some = f"SELECT {x} AS v, row_number() OVER (ORDER BY {x}) - 1 AS place FROM {self.source} WHERE {self._finite()}"
            found = self.db.execute(
                f"WITH placed AS ({some}), firsts AS (SELECT DISTINCT v FROM placed WHERE place IN ({', '.join(map(str, starts))})) "
                "SELECT v, (SELECT max(o.v) FROM placed o WHERE o.v < firsts.v) FROM firsts ORDER BY v"
            ).fetchall()
        else:
            found = []
        limits = [
            _plain(_between(Decimal(str(before)), Decimal(str(v))))
            for v, before in found
            if before is not None
        ]
        if not limits:
            raise PipelineError(
                f"{self.column} has too few different values for ranges with equal numbers of rows. Take each value.",
                "way",
            )
        return limits

    def _settle_limits(self) -> None:
        if "limits" not in self.spec:
            size, ends = self._nice(USUAL_LIMITS), self._ends() or (Decimal(0), Decimal(0))
            first = (ends[0] / size).to_integral_value(ROUND_FLOOR) + 1
            found = [first * size + n * size for n in range(USUAL_LIMITS + 1)]
            self.spec["limits"] = [_plain(x) for x in found if x <= ends[1]] or [_plain(ends[0])]
        self.limits = self.spec["limits"]

    def _settle_every(self) -> None:
        if "unit" not in self.spec:
            x = self._clock("")
            seconds = self._ask(f"epoch(max({x}) - min({x}))")[0] if self.type.id != "date" else (
                self._ask(f"(max({x}) - min({x})) * 86400")[0]
            )  # fmt: skip
            units = [u for u in UNITS if u != "quarter" and not (self.days and u in ("minute", "hour"))]
            self.spec["unit"] = next(
                (u for u in units if (seconds or 0) / _SECONDS[u] <= USUAL_STEPS), "year"
            )
        self.spec.setdefault("number", 1)
        if self.spec["unit"] == "week":
            self.spec.setdefault("week", "monday")
        else:
            self.spec.pop("week", None)
        if self.days and self.spec["unit"] in ("minute", "hour"):
            raise PipelineError(f"{self.column} holds days without a time. Use days or a longer unit.", "way")

    def _settle_weekday(self) -> None:
        self.spec.setdefault("week", "monday")

    def _settle_hour(self) -> None:
        if self.days:
            raise PipelineError(
                f"{self.column} holds days without a time, so it has no hour of the day.", "way"
            )

    # -- the query

    def _clock(self, alias: str) -> str:
        """The moment as the clocks showed it."""
        x = f"{alias}{quoted(self.column)}"
        if self.zoned:
            return f"timezone({_words(self.zone or 'UTC')}, {x})"
        return x if self.type.id == "date" else f"CAST({x} AS TIMESTAMP)"

    @property
    def short(self) -> bool:
        """Whether the steps are shorter than a day."""
        return self.way == "every" and self.spec["unit"] in ("minute", "hour")

    def _bucket(self, x: str) -> str:
        """The start of the step that a clock time falls into."""
        number, unit = self.spec["number"], self.spec["unit"]
        if unit == "week":
            first = "2000-01-03" if self.spec["week"] == "monday" else "2000-01-02"
        else:
            first = "2000-01-01"
        if self.short:
            return f"time_bucket(INTERVAL '{number} {unit}s', {x}, TIMESTAMP '{first}')"
        return f"time_bucket(INTERVAL '{number} {unit}s', CAST({x} AS DATE), DATE '{first}')"

    @property
    def _by_moment(self) -> bool:
        """Steps up to an hour are told apart also in the night when the clocks go back, where one hour comes twice."""
        return self.zoned and self.short and (self.spec["unit"] == "minute" or self.spec["number"] == 1)

    def place(self, alias: str = "") -> str:
        x, way = f"{alias}{quoted(self.column)}", self.way
        if way == "each":
            if not self.spec.get("together"):
                return x
            text = f"CAST({x} AS VARCHAR)"
            which = " ".join(
                f"WHEN {text} IN ({', '.join(map(_words, some))}) THEN {_words(name)}"
                for name, some in self.spec["together"].items()
            )
            return f"CASE {which} ELSE {text} END"
        if way in RANGES:
            blank = f"{x} IS NULL" + (f" OR isnan({x})" if self.type.id in ("float", "double") else "")
            steps = " ".join(f"WHEN {x} < {shown(v)} THEN {i}" for i, v in enumerate(self.limits))
            return f"CASE WHEN {blank} THEN NULL {steps} ELSE {len(self.limits)} END"
        clock = self._clock(alias)
        if way == "weekday":
            return f"isodow({clock})" if self.spec["week"] == "monday" else f"dayofweek({clock}) + 1"
        if way == "hour":
            return f"hour({clock})"
        start = self._bucket(clock)
        if self._by_moment:
            return f"make_timestamptz(epoch_us({start}) - (epoch_us({clock}) - epoch_us({x})))"
        return f"timezone({_words(self.zone or 'UTC')}, {start})" if self.zoned and self.short else start

    def value(self, place: str) -> str:
        """What stands in the new table for a place."""
        if self.way in RANGES or self.way == "weekday":
            named = self.labels()
            which = " ".join(f"WHEN {i} THEN {_words(n)}" for i, n in named.items())
            return f"CASE {place} {which} END"
        return place

    def labels(self) -> dict[int, str]:
        if self.way == "weekday":
            days = WEEKDAYS if self.spec["week"] == "monday" else (WEEKDAYS[-1], *WEEKDAYS[:-1])
            return dict(enumerate(days, 1))
        return dict(enumerate(labels(self.limits)))

    def order(self, place: str) -> str:
        """What to sort by. Labels keep the order that somebody gave them, and blanks come last."""
        if self.way == "each" and self.listed:
            at = f"list_position([{', '.join(map(_words, self.listed))}], CAST({place} AS VARCHAR))"
            return f"{at} NULLS LAST, {place} NULLS LAST"
        return f"{place} NULLS LAST"

    def every_place(self, groups: str, name: str) -> str | None:
        """A query for all places there could be, as `name`, also those without a row. None if nobody can say."""
        if self.way in RANGES:
            # The open ends have no rows unless something fell out of the limits.
            inner = [i for i in range(1, len(self.limits))]
            ends = f" UNION SELECT DISTINCT {name} FROM {groups} WHERE {name} IS NOT NULL"
            return (
                f"SELECT unnest({inner}) AS {name}" if inner else f"SELECT 0 AS {name} WHERE false"
            ) + ends
        if self.way == "weekday":
            return f"SELECT unnest(range(1, 8)) AS {name}"
        if self.way == "hour":
            return f"SELECT unnest(range(0, 24)) AS {name}"
        if self.way == "each":
            if not self.listed:
                return None
            kind = "VARCHAR" if self.spec.get("together") else str(self.type)
            groups_ = self.spec.get("together") or {}
            known = {v: n for n, some in groups_.items() for v in some}
            all_ = ", ".join(_words(v) for v in dict.fromkeys(known.get(v, v) for v in self.listed))
            return (
                f"SELECT CAST(v AS {kind}) AS {name} FROM (SELECT unnest([{all_}]) AS v) UNION SELECT DISTINCT {name} FROM "
                f"{groups} WHERE {name} IS NOT NULL"
            )
        step = f"INTERVAL '{self.spec['number']} {self.spec['unit']}s'"
        low, high = f"min({name})", f"max({name})"
        if self.zoned and self.short and not self._by_moment:
            zone = _words(self.zone or "UTC")
            low, high = (self._bucket(f"timezone({zone}, {v})") for v in (low, high))
            return f"SELECT DISTINCT timezone({zone}, unnest(generate_series({low}, {high}, {step}))) AS {name} FROM {groups}"
        series = f"unnest(generate_series({low}, {high}, {step}))"
        return f"SELECT {series if self.short else f'CAST({series} AS DATE)'} AS {name} FROM {groups}"

    # -- in words

    def per(self) -> str:
        """What one row is for, such as machine, hour or range of temperature."""
        if self.way in RANGES:
            return f"range of {self.column}"
        if self.way == "every":
            number, unit = self.spec["number"], self.spec["unit"]
            return unit if number == 1 else f"{number} {unit}s"
        return {"weekday": "weekday", "hour": "hour of the day"}.get(self.way, self.column)

    def how(self) -> list[str]:
        """How the new column was made, for `origin.py`. None for a value as it is."""
        if self.way == "each":
            return ["values put together"] if self.spec.get("together") else []
        if self.way in RANGES:
            return ["range"]
        return ["step of time"] if self.way == "every" else [self.per()]

    def rule(self, base: str) -> str:
        """How to make the column again. Without labels, which are values of rows."""
        of = f"{self.column} of {base}"
        if self.way == "each":
            return f"{of}, some values put together" if self.spec.get("together") else of
        if self.way in RANGES:
            return (
                f"the range of {of}: {', '.join(labels(self.limits)[1:-1][:4]) or labels(self.limits)[0]}"
                + (" and so on" if len(self.limits) > 5 else "")
            )
        return f"{self.per()} of {of}. {self.says()}"

    def says(self) -> str:
        """What a person has to know to read the new column."""
        if self.way in RANGES:
            named = labels(self.limits)
            example = named[1] if len(named) > 2 else named[0]
            lower = example.split(" ")[0] if len(named) > 2 else shown(self.limits[0])
            return f"A value of exactly {lower} belongs to {example if len(named) > 2 else named[1]}."
        if self.way == "each":
            return ""
        where = (
            f"By the clock in {self.zone or 'UTC'}."
            if self.zoned
            else "By the times as they stand in the table."
        )
        if self.way == "weekday" or self.way == "hour":
            return where if not self.days else ""
        number, unit = self.spec["number"], self.spec["unit"]
        out = [
            f"Each step is named by its start{'' if self.days and not self.zoned else f', {where[0].lower()}{where[1:-1]}'}."
        ]
        if unit == "week":
            out.append(f"Weeks begin on {self.spec['week'].capitalize()}.")
        if (
            number > 1
            and not self.short
            and not (unit in ("month", "quarter") and (12 if unit == "month" else 4) % number == 0)
        ):
            first = "in the first week of" if unit == "week" else "from 1 January"
            out.append(f"Steps of {number} {unit}s are counted {first} 2000.")
        return " ".join(out)


def _between(before: Decimal, value: Decimal) -> Decimal:
    """The shortest number above `before` and up to `value`."""
    for digits in range(value.adjusted() if value else 0, -40, -1):
        ten = Decimal(1).scaleb(digits)
        if (found := (value / ten).to_integral_value(ROUND_FLOOR) * ten) > before:
            return found
    return value


def kind_of(kind: Any) -> str:
    """What a column can be grouped as, by its type in DuckDB."""
    name = kind.id
    if name == "boolean":
        return "yes/no"
    if name.startswith(("date", "timestamp")):
        return "date"
    return "number" if _NUMBERS.search(name) else "text"


def _words(text: str) -> str:
    return "'" + str(text).replace("'", "''") + "'"


def one_row_for(keys: list[Key]) -> str:
    return in_time.listed([k.per() for k in keys])
