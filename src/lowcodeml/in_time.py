"""Rows that belong together in time: the last one known by then, the nearest, the period around a row, or a summary
of the time before it.

Either table can be recorded every second, once a week or at no fixed interval at all. Nothing here counts steps: rows
are compared by their moments, within each match. The links of `combine.py` use this, and what comes out is a piece of
their query.
"""

from __future__ import annotations

import math
import re
from typing import TYPE_CHECKING

from .link_notes import LOOK, Note
from .portable import PipelineError
from .portable_sources import same_moment
from .store_files import quoted

if TYPE_CHECKING:
    from .combine import _Link

ONE = ("latest", "nearest", "period")  # ways that give each row one row of the other table
SETTINGS = ("known_by", "dated", "until", "same_day", "back", "back_of", "delay", "age", "rows_back")
ORIGINAL = dict.fromkeys(SETTINGS) | {"same_day": False, "age": True}
MORE = ("average_of",)  # settings that are only in a recipe that uses them
USUAL_BACK = 20  # readings side by side when nobody says how many
MOST_BACK = 100
NR = '"__nr"'  # no column of a table can start with two underscores
THEN, _AT, _ONE = '"__then"', '"__at"', '"__one"'
ALMOST = (
    0.95  # from this likeness on, a column may be the target from another file, a little changed or rounded
)
MOST_COMPARED = 50_000  # moments at which a column is compared with the target
MOST_PAIRS = 100_000_000  # for what cannot be worked out in the order of time
# Of several dates, the one that says when a result was there, not when the sample was taken.
_REPORTED = re.compile(
    r"result|report|releas|avail|known|done|complet|approv|finish|receiv|valid|analy", re.I
)
_END = re.compile(
    r"(^|[^a-z])(end|ended|until|stop|stopped|finish|finished|to)([^a-z]|$)|end(date|time)?$|EN(DTC|DT|DY)$",
    re.I,
)
_SPAN = re.compile(r"\s*(\d+(?:\.\d+)?)\s*(second|minute|hour|day|week)s?\s*", re.I)
_SECONDS = {"second": 1, "minute": 60, "hour": 3600, "day": 86400, "week": 604800}
_STEPS = _SECONDS | {"month": 2629746, "quarter": 7889238, "year": 31556952}  # to compare them only
_ROUND = [n * _SECONDS[u] for u, steps in (
    ("second", (1, 2, 5, 10, 15, 30)), ("minute", (1, 2, 5, 10, 15, 30)), ("hour", (1, 2, 4, 8, 12)),
    ("day", (1, 2, 3)), ("week", (1, 2, 4, 8, 13, 26, 52)),
) for n in steps]  # fmt: skip


def listed(names: list[str]) -> str:
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"


def longest_steps(steps: dict[str, dict], made: dict[str, dict]) -> dict[str, dict | None]:
    """The dates of a table that name a step of time by its start, or None if they were worked out from one. With tables
    under each other, the longest step counts."""
    out: dict[str, dict | None] = {}
    for column, behind in made.items():
        found = [steps[t][c] for t, c in behind["from"] if c in steps.get(t, {})]
        if found:
            real = [s for s in found if s]
            out[column] = max(real, key=lambda s: s["number"] * _STEPS[s["unit"]]) if real else None
    return out


def few(names: list[str]) -> str:
    return listed(names if len(names) < 6 else [*names[:4], f"{len(names) - 4} more"])


def counted(n: int, word: str = "row") -> str:
    return f"{n:,} {word}{'' if n == 1 else 's'}"


def checked(repeats: str | None, given: dict) -> dict:
    """The settings of time as they were given, or why they make no sense. Which columns exist is checked later."""
    if unknown := given.keys() - ORIGINAL.keys() - {*MORE}:
        raise PipelineError(f"Unknown setting: {', '.join(sorted(unknown))}.")
    out = ORIGINAL | {k: v for k, v in given.items() if v is not None}
    asked = [k for k in SETTINGS if k != "age" and out[k]]
    if repeats == "each" and asked:
        raise PipelineError(f"{listed(asked)} cannot be used with repeats='each', which takes every row.")
    if out["until"] and repeats != "period":
        raise PipelineError("until is the end of a period, so it belongs to repeats='period'.")
    if repeats == "summary" and asked and not (out["known_by"] or out["dated"]):
        raise PipelineError("To summarize only the time before each row, say known_by and dated too.")
    if repeats in ("nearest", "period") and (out["delay"] or (repeats == "period" and out["back"])):
        raise PipelineError(f"repeats='{repeats}' has no {'delay' if out['delay'] else 'back'}.")
    if out["back_of"] and repeats not in (None, "latest", "nearest"):
        raise PipelineError("back_of belongs to repeats='latest' or 'nearest'.")
    if out["rows_back"] is not None:
        if repeats != "summary":
            raise PipelineError(
                "rows_back puts several rows side by side, so it belongs to repeats='summary'."
            )
        number = out["rows_back"]
        if isinstance(number, bool) or not isinstance(number, int) or not 1 <= number <= MOST_BACK:
            raise PipelineError(f"rows_back is a whole number from 1 to {MOST_BACK}. Got: {number!r}.")
    if "average_of" in out:
        number = out["average_of"]
        if repeats != "summary":
            raise PipelineError("average_of counts rows before each row, so it belongs to repeats='summary'.")
        if isinstance(number, bool) or not isinstance(number, int) or not 2 <= number <= MOST_BACK:
            raise PipelineError(f"average_of is a whole number from 2 to {MOST_BACK}. Got: {number!r}.")
    spans = [("back", out["back"]), ("delay", out["delay"]), *(out["back_of"] or {}).items()]
    for name, span in spans:
        if span is not None and (isinstance(span, bool) or not isinstance(span, str | int | float)):
            raise PipelineError(f"{name} is one length of time, such as '7 days'. Got: {span!r}.")
        if isinstance(span, str) and not _SPAN.fullmatch(span):
            raise PipelineError(
                f"'{span}' is no length of time. Write it like '30 minutes', '8 hours' or '90 days'."
            )
        if isinstance(span, int | float) and not (math.isfinite(span) and span >= 0):
            raise PipelineError(f"{name} cannot be below 0.")
    return out


def used(recipe: dict) -> bool:
    return recipe["repeats"] in ONE or bool(recipe["repeats"] == "summary" and recipe["known_by"])


def length(span: str | float | None, dates: bool) -> float | None:
    """In seconds. A bare number is in days beside dates, and in the unit of the column beside numbers."""
    if span is None:
        return None
    if isinstance(span, str):
        if not dates:
            raise PipelineError(f"'{span}' needs dates. Beside numbers, give a number in the same unit.")
        number, unit = _SPAN.fullmatch(span).groups()
        return float(number) * _SECONDS[unit.lower()]
    return span * 86400 if dates else span


def in_words(span: str | float, dates: bool) -> str:
    """90 as "90 days", and "8 hours" as it is."""
    if isinstance(span, str) or not dates:
        return span if isinstance(span, str) else f"{span:g}"
    return f"{span:g} day{'' if span == 1 else 's'}"


def rough(seconds: float) -> str:
    """How long something is, in the largest unit that fits."""
    unit = next((u for u in ("week", "day", "hour", "minute") if seconds >= 1.95 * _SECONDS[u]), "second")
    number = round(seconds / _SECONDS[unit], 1 if seconds < 10 * _SECONDS[unit] else 0)
    return f"{number:g} {unit}{'' if number == 1 else 's'}"


def rounded(seconds: float) -> str:
    """The next usual length that is not shorter, such as 8 hours."""
    return rough(next((n for n in _ROUND if n >= seconds * 0.999), seconds))


def place(how: str | None) -> int:
    """3 for the measures "rows_back 3" and "age 3" of rows side by side, 0 for all others."""
    way, _, number = (how or "").partition(" ")
    return int(number) if number and way in ("rows_back", "age") else 0


def ordered(added: list) -> bool:
    """Whether a summary asks which row came last. Then the order in the file decides between equal moments."""
    ask = ("last", "first", "change", "first_to_last", "average_of")
    return any(how in ask or place(how) for *_, how in added)


def _with_moments(added: list) -> bool:
    """Whether a summary needs the moment of each row."""
    return ordered(added) or any(how in ("slope", "days_since") for *_, how in added)


def almost_the_target(column: str, other: str, target: str, where: str, alike: float) -> str:
    return (
        f"{column} of {other} says almost the same as {target} {where} (likeness {math.floor(alike * 100) / 100:.2f} of 1). If it "
        f"was made from {target}, or is only known afterwards, leave it out: a model would learn the answer from it."
    )


def like_a_target(
    link: _Link, columns: list[str], now: str = "1", known_by: str = "1"
) -> tuple[set[str], dict[str, tuple[str, float]]]:
    """Those of these columns of the other table that say what a target of the first one says in the rows that belong
    together, and those that almost do, with the target and the likeness. A query, a fix or another file can hold the
    answer under a name of its own. `now` and `known_by` are the moments of the two sides, `l`, if they count.

    Rows with the same match and the same moment are compared as one, by their average or by all their labels."""
    found, almost = set(), {}
    if not columns or not link.targets:
        return found, almost
    names = [f"__k{i}" for i in range(len(link.pairs))]
    same = ", ".join(names)
    number = "CASE WHEN isfinite(TRY_CAST(__v AS DOUBLE)) THEN TRY_CAST(__v AS DOUBLE) END"
    sides = [
        ", ".join(f"{k} AS {n}" for k, n in zip(keys, names, strict=True)) + f", {at} AS __at"
        for keys, at in (
            (link.keys(0, "l."), now),
            (link.keys(1, "l."), known_by),
        )
    ]
    there = " AND ".join(f"{n} IS NOT NULL" for n in [*names, "__at"])
    for target in sorted(link.targets & link.left.keys()):
        # Both tables are read once, and only for moments that they share.
        theirs = f"(SELECT {sides[1]}, l.* FROM {link.from_other()} l)"
        link.db.execute(
            f"CREATE OR REPLACE TEMP TABLE __shared AS SELECT * FROM (SELECT {sides[0]}, l.{quoted(target)} AS __v FROM "
            f"{link.table.source} l WHERE __v IS NOT NULL) WHERE {there} AND ({same}, __at) IN "
            f"(SELECT ({same}, __at) FROM {theirs})"
        )
        moments = f"(SELECT DISTINCT {same}, __at FROM __shared%s)"
        some = f" USING SAMPLE reservoir({MOST_COMPARED} ROWS) REPEATABLE (1)"
        link.db.execute(
            f"CREATE OR REPLACE TEMP TABLE __theirs AS FROM {theirs} SEMI JOIN {moments % some} USING ({same}, __at)"
        )
        for column in columns:
            compare = _compared(same, number, column)
            count, numbers, straight, ranks, mine, others, both, equal, told = link.db.execute(
                compare.replace("%s", "__theirs")
            ).fetchall()[0]
            if count < 10:  # hardly ever filled, so look at all moments
                all_theirs = f"(FROM {theirs} SEMI JOIN {moments % ''} USING ({same}, __at))"
                count, numbers, straight, ranks, mine, others, both, equal, told = link.db.execute(
                    compare.replace("%s", all_theirs)
                ).fetchall()[0]
            if count < 10 or mine < 2:
                continue
            if numbers:
                alike = max((r for r in (straight, ranks) if r is not None and r == r), default=0)
                known = alike > 0.99999
            else:  # each label goes with one other label, and often enough
                alike = told if 2 * others <= count else 0
                known = equal or (mine == others == both and 2 * both <= count)
            if known:
                found.add(column)
            elif alike >= ALMOST:
                almost[column] = (target, alike)
    return found, almost


def _compared(same: str, number: str, column: str) -> str:
    each = [
        f"(SELECT {same}, __at, avg({number}) AS n, count(*) = count({number}) AS is_n, "
        f"string_agg(DISTINCT CAST(__v AS VARCHAR), chr(31) ORDER BY CAST(__v AS VARCHAR)) AS t FROM {rows} GROUP BY ALL)"
        for rows in (
            "(FROM __shared SEMI JOIN __them USING (" + same + ", __at))",
            "__them",
        )
    ]
    return (
        f"WITH __them AS (SELECT {same}, __at, {quoted(column)} AS __v FROM %s WHERE __v IS NOT NULL), "
        f"p AS (SELECT a.n AS a, b.n AS b, a.t AS s, b.t AS t, a.is_n AND b.is_n AS is_n FROM {each[0]} a "
        f"JOIN {each[1]} b USING ({same}, __at) LIMIT {MOST_COMPARED}), "
        "q AS (SELECT *, rank() OVER (ORDER BY a) AS ra, rank() OVER (ORDER BY b) AS rb FROM p) "
        "SELECT count(*), bool_and(is_n), abs(corr(a, b)), abs(corr(ra, rb)), count(DISTINCT s), count(DISTINCT t), "
        "count(DISTINCT (s, t)), bool_and(s = t), "
        # Labels: how much better the target can be told from the column than from its most common label.
        "((SELECT sum(n) FROM (SELECT max(n) AS n FROM (SELECT t, s, count(*) AS n FROM p GROUP BY t, s) GROUP BY t)) - "
        "(SELECT max(n) FROM (SELECT count(*) AS n FROM p GROUP BY s))) / "
        "nullif(count(*) - (SELECT max(n) FROM (SELECT count(*) AS n FROM p GROUP BY s)), 0) FROM q"
    )


from . import past_rows, summaries  # noqa: E402  they use the names above

_BY_PAIRS = ("most_common", *summaries.BY_PAIRS)


class InTime:
    """When the rows of a link belong together."""

    def __init__(self, link: _Link):
        self.link, self.recipe = link, link.recipe
        self.how = self.recipe["repeats"]
        recipe, mine, theirs = self.recipe, *self.moments(link)
        ends = [c for c in theirs if _END.search(c)]
        if self.how == "period":
            # A period starts at its other date.
            theirs = [c for c in link.other.dates if c in theirs and c not in ends and c != recipe["until"]]
        for key, found, side in (
            ("known_by", mine, link.table),
            ("dated", theirs, link.other),
            ("until", ends, link.other),
        ):
            if key == "until" and self.how != "period":
                continue
            if recipe[key] is None:
                if not found:
                    what = "end of the period" if key == "until" else "date that says when"
                    raise PipelineError(
                        f"{side.label} has no {what}. Choose the column with {key}. If it is a date written as text, give "
                        "it the type date on the Data page first.",
                        "column_missing",
                    )
                recipe[key] = found[0]
            elif recipe[key] not in side.kinds:
                raise PipelineError(f"{side.label} has no column named '{recipe[key]}'.", "column_missing")
        columns = [(link.table, recipe["known_by"]), (link.other, recipe["dated"])]
        if self.how == "period":
            columns.append((link.other, recipe["until"]))
        kinds = {side.kinds[c] for side, c in columns}
        if len(kinds) > 1 or not kinds <= {"date", "number"}:
            said = listed([f"{c} is {side.kinds[c]}" for side, c in columns])
            raise PipelineError(
                f"{said}. To say what came first, all have to be dates, or numbers that count up."
            )
        self.dates = kinds == {"date"}
        self.zoned = all(c in side.zoned for side, c in columns)
        self.day_here, self.day_there = (self.dates and side.only_days(c) for side, c in columns[:2])
        # A period says itself when it starts and ends.
        self.step = link.other.steps.get(recipe["dated"]) if self.dates and self.how != "period" else None
        short = bool(self.step) and self.step["unit"] in ("minute", "hour")
        self.day_there = self.day_there and not short  # such a step has a time, also if all began at midnight
        self.by_day = (
            self.day_here
            or self.day_there
            or (self.dates and self.how == "period" and link.other.only_days(recipe["until"]))
        )
        if (
            self.how == "nearest" and short
        ):  # a date stands for its first moment, or the hours after it would be near
            self.by_day = False
        if self.how in ("nearest", "period") or (self.how == "latest" and not self.by_day):
            recipe["same_day"] = False
        if self.step and not short:  # nobody knows a day before it is over
            recipe["same_day"] = False
        self.almost: dict[
            str, tuple[str, float]
        ] = {}  # columns close to a target at the same moments, and how close
        self.told = False  # the same moment was asked for, but the rows themselves would give the answer
        self.held: list[str] = []  # answers that would have counted for their own moment
        self.back, self.delay = length(recipe["back"], self.dates), length(recipe["delay"], self.dates) or 0
        if self.how == "summary" and self.back == 0:
            raise PipelineError("The time before each row has to be longer than 0.")
        if self.how == "summary" and self.back is not None and self.back <= self.delay:
            back, delay = (in_words(recipe[k], self.dates) for k in ("back", "delay"))
            raise PipelineError(
                f"A row counts {delay} after {recipe['dated']}, so nothing from the {back} before {recipe['known_by']} could "
                "be known. Look back longer, or give a shorter delay."
            )
        if self.by_day and self.back is not None and self.back % 86400:
            raise PipelineError(
                "Only days can be compared here, because a date has no time. Give back in whole days."
            )
        self.own_back = {c: length(v, self.dates) for c, v in (recipe["back_of"] or {}).items()}
        if gone := [c for c in self.own_back if c not in link.right]:
            raise PipelineError(f"{link.other.label} has no column named '{gone[0]}'.", "column_missing")
        self.facts: dict = {}
        self.gappy: set[str] = set()  # columns with blanks. There, the last value before goes on
        if self.how == "latest":
            rest = [c for c in link.right if c not in self.not_added()]
            if rest:
                ask = ", ".join(f"count({quoted(c)}) < count(*)" for c in rest)
                blank = link.db.execute(f"SELECT {ask} FROM {link.from_other()}").fetchall()[0]
                self.gappy = {c for c, is_blank in zip(rest, blank, strict=True) if is_blank}

    def settle(self) -> None:
        """A row never gets the answer of its own moment, whatever was asked for."""
        if self.how == "summary" and self.recipe["same_day"]:
            asked = [c for c in self.recipe["measures"] or {} if c not in self.link.answers]
            self.link.other.answers |= self.in_disguise(asked)
            self.held = [c for c in self.recipe["measures"] or {} if c in self.link.answers]
            self.told = self.chosen
            self.recipe["same_day"] = not (self.held or self.chosen)
            if self.held or self.chosen:
                self.almost = {}
        elif self.how in ONE and not self._all_earlier():
            asked = [c for c in self.link.taken() if c not in self.link.answers]
            self.link.other.answers |= self.in_disguise(asked)
        self.facts["almost"] = [
            almost_the_target(
                column,
                self.link.other.label,
                target,
                f"at the same {'day' if self.by_day else 'moment'}",
                alike,
            )
            for column, (target, alike) in self.almost.items()
        ]

    def in_disguise(self, columns: list[str]) -> set[str]:
        """Those of these columns that say what the target says at the same moment, whatever they are called. Those that
        almost do are kept in `almost`."""
        self.almost = {}
        if self.delay or (self.step and not self.by_day):
            return set()
        found, self.almost = like_a_target(
            self.link, columns, self._now("l"), self._known(f"l.{quoted(self.recipe['dated'])}")
        )
        return found

    @property
    def chosen(self) -> bool:
        """Whether the other table has its rows because of what the target says, such as a query with a condition on it.
        Then even its dates count as made from the target, and that a row is there at all gives the answer away."""
        return self.recipe["dated"] in self.link.answers

    def _alone(self) -> bool:
        """Whether no row of the same moment may be found."""
        return self.how in ONE and self.chosen and not self._all_earlier()

    def waits(self) -> bool:
        """Whether rows of the same moment are left out because the target chose which there are."""
        return self.chosen and (self._alone() or self.told)

    @property
    def strict(self) -> bool:
        """Whether moments are compared and the same one does not count."""
        return self.how == "summary" and not (
            self.by_day or self.recipe["same_day"] or self.delay or self.step
        )

    def _whole(self) -> bool:
        """Whether the row that lies exactly `back` away counts, because the one of the same moment does not."""
        return self.strict or (self.by_day and not self.recipe["same_day"])

    def earlier(self, column: str | None) -> bool:
        """Whether a new column made from this one holds only what came before the moment of the row."""
        if self.how == "summary" and not self.recipe["same_day"]:
            return True
        return self._all_earlier() or (self.how == "latest" and column in self.apart())

    def _all_earlier(self) -> bool:
        """Whether no row can find one of its own moment."""
        if self.how not in ("latest", "summary"):
            return False
        if self.by_day:
            return self.delay >= 86400 or not self.recipe["same_day"]
        return self.delay > 0 or bool(self.step)  # a step has ended before the moment from which it counts

    @staticmethod
    def moments(link: _Link) -> tuple[list[str], list[str]]:
        """The dates of both tables that can say when, the likeliest first."""
        taken = {c for pair in link.recipe["on"] or [] for c in pair}
        mine = sorted((c for c in link.table.dates if c not in taken), key=link.table.dates.get)
        theirs = [c for c in link.other.dates if c not in taken]
        return mine, sorted(theirs, key=lambda c: (not _REPORTED.search(c), bool(_END.search(c))))

    def not_added(self) -> set[str]:
        """Columns that only say what belongs together."""
        return {b for _, b in self.recipe["on"]} | {self.recipe["dated"], self.recipe["until"]}

    # -- pieces of the query. `first` and `joined` are the names of the two sides

    def _clock(self, value: str) -> str:
        """What a clock there showed, which says the day. In autumn it shows an hour twice."""
        return f"CAST({value} AS TIMESTAMP)" if self.dates else value

    def _moment(self, value: str) -> str:
        """What can be put in order, and how far apart two are."""
        return f"timezone('UTC', {value})" if self.zoned else self._clock(value)

    def _in_order(self, value: str) -> str:
        """The moment of a row of the other table, still in a form of which `_then` can tell the day."""
        return value if self.recipe["dated"] in self.link.other.zoned else self._clock(value)

    def _ended(self, value: str) -> str:
        """A date that names a step of time by its start stands for the end of it: before that, nobody knew the values.
        Where days are compared, that is the last moment in it, so a day counts like its last row. The nearest one has no
        rule on the day itself, so there a whole day is dated by the day on which it was known, the next one."""
        if not self.step:
            return value
        number, unit = self.step["number"], self.step["unit"]
        span = f"INTERVAL '{number} {unit}s'"
        if unit == "hour" and number > 1 and self.recipe["dated"] in self.link.other.zoned:
            # These steps go by the clock, so one has an hour more in the night when the clocks go back.
            end = f"CAST(CAST({value} AS TIMESTAMP) + {span} AS TIMESTAMPTZ)"
        else:
            end = f"({value} + {span})"
        return f"({end} - INTERVAL 1 MICROSECOND)" if self.by_day and self.how != "nearest" else end

    def _span(self, seconds: float) -> str:
        return f"to_microseconds({round(seconds * 1e6)})" if self.dates else repr(seconds)

    def _now(self, first: str) -> str:
        now = f"{first}.{quoted(self.recipe['known_by'])}"
        if not self.by_day:
            return self._moment(now)
        return self._clock(now) if self.day_here else f"date_trunc('day', {self._clock(now)})"

    def _then(self, value: str) -> str:
        """The moment of the other table, as a day if days are compared."""
        value = self._ended(value)
        if not self.by_day:
            return self._moment(value)
        return (
            self._clock(value)
            if self.day_there and not self.step
            else f"date_trunc('day', {self._clock(value)})"
        )

    def _known(self, value: str) -> str:
        """The moment from which a row of the other table counts."""
        if self.how in ("nearest", "period"):
            return self._then(value)
        later = f" + {self._span(self.delay)}" if self.delay else ""
        if not self.by_day:
            return self._moment(self._ended(value)) + later
        known = self._clock(self._ended(value)) + later
        if (
            self.delay % 86400 and not self.day_there
        ):  # hours pass while the clock is changed, and days are counted
            known = self._clock(f"{self._ended(self._in_order(value))}{later}")
        return f"date_trunc('day', {known})" + ("" if self.recipe["same_day"] else " + INTERVAL 1 DAY")

    def candidates(self, source: str) -> str:
        """The rows of the other table that can be found, one for each moment."""
        keys, dated = self.link.keys(1), quoted(self.recipe["dated"])
        then = self._then(dated)
        lines = [f"{k} AS key{i}" for i, k in enumerate(keys, 1)]
        lines += [f"{self._known(dated)} AS known", f"{then} AS dated"]
        if self.how == "period":
            lines.append(f"{self._then_end()} AS until")
        carried = False
        for i, c in enumerate(self.link.taken()):
            if c in self.gappy:
                carried = True
                lines.append(f"last_value({quoted(c)} IGNORE NULLS) OVER earlier AS v{i}")
                lines.append(
                    f"last_value(CASE WHEN {quoted(c)} IS NOT NULL THEN {then} END IGNORE NULLS) OVER earlier AS d{i}"
                )
            else:
                lines.append(f"{quoted(c)} AS v{i}")
        by, order = ", ".join(keys), self._in_order(dated)
        there = " AND ".join(f"{k} IS NOT NULL" for k in [*keys, dated])
        window = f"\n  WINDOW earlier AS (PARTITION BY {by} ORDER BY {order}, {NR} ROWS UNBOUNDED PRECEDING)"
        return (
            "SELECT\n    "
            + ",\n    ".join(lines)
            + f"\n  FROM {source}\n  WHERE {there}{window if carried else ''}\n"
            f"  QUALIFY row_number() OVER (PARTITION BY {by}, {self._known(dated)} ORDER BY {order} DESC, {NR} DESC) = 1"
        )

    def _then_end(self) -> str:
        until = quoted(self.recipe["until"])
        return f"date_trunc('day', {self._clock(until)})" if self.by_day else self._moment(until)

    @staticmethod
    def _after(joined: str) -> str:
        return f'{joined[:-1]}_after"'

    def join(self, first: str, joined: str) -> str:
        """Neither a row without a match nor one without a date is lost here."""
        same = " AND ".join(f"{a} = %s.key{i}" for i, a in enumerate(self.link.keys(0, f"{first}."), 1))
        now, wanted = self._now(first), [(joined, ">=")]
        if self.apart():
            wanted.append((self._other_moment(joined), ">"))
        if self.how == "nearest":
            wanted += [(self._after(name), than.replace(">", "<")) for name, than in wanted]
        return "\n".join(
            f"ASOF LEFT JOIN {joined}{'' if name == joined else f' AS {name}'} ON {same.replace('%s', name)} "
            f"AND {now} {than} {name}.known"
            for name, than in wanted
        )

    def apart(self) -> set[str]:
        """Columns that hold the answer of the first table. A value of the same moment would tell a model what it has to
        find out, so theirs come from a row of another moment."""
        link = self.link
        if self.how not in ONE or self._all_earlier():
            return set()
        # Blanks of the answer itself may be filled from the same moment: that is the answer, and no hint at it.
        fills = {link.fills[c] for c in self.recipe["fill"] or [] if c not in link.targets}
        if self._alone():
            whole = {link.fills[c] for c in self.recipe["fill"] or []} - fills
            return set(link.taken()) - whole
        return link.answers & (fills | {c for _, c, _ in link.added})

    @staticmethod
    def _other_moment(joined: str) -> str:
        return f'{joined[:-1]}_apart"'

    def _found(self, joined: str) -> str:
        """Where to see whether a row has found one."""
        return self._other_moment(joined) if self._alone() else joined

    def _one(self, name: str, first: str, joined: str) -> str:
        """A value of the row that was found. Of two that are equally near, the earlier one."""
        if self.how != "nearest":
            return f"{joined}.{name}"
        after, now = self._after(joined), self._now(first)
        nearer = f"{now} - {joined}.dated <= {after}.dated - {now}"
        return f"CASE WHEN {after}.known IS NULL OR {nearer} THEN {joined}.{name} ELSE {after}.{name} END"

    def _near(self, dated: str, first: str, back: float | None) -> str | None:
        """Whether a moment is not too long ago, or not too far away."""
        now = self._now(first)
        if self.how == "period":
            until = self._one("until", first, "%s").replace("%s", dated)
            return f"({until} IS NULL OR {now} <= {until})"
        if back is None:
            return None
        near = f"{now} <= {dated} + {self._span(back)}"
        return f"{near} AND {now} >= {dated} - {self._span(back)}" if self.how == "nearest" else near

    def _limit(self, column: str | None) -> float | None:
        return self.own_back.get(column, self.back)

    def reached(self, first: str, joined: str) -> str:
        """Whether a row has found one."""
        joined = self._found(joined)
        limits = [self.back, *(self._limit(c) for c in self.own_back)]
        back = None if None in limits else max(limits)
        dated = joined if self.how == "period" else f"({self._one('dated', first, joined)})"
        near = self._near(dated, first, back)
        return f"{self._one('known', first, joined)} IS NOT NULL" + (f" AND {near}" if near else "")

    def value(self, column: str | None, first: str, joined: str) -> str:
        """What a row gets in one new column. No column: how old the found row is."""
        if column in self.apart():
            joined = self._other_moment(joined)
        own = self._one("dated", first, joined)
        if column is None:
            now = self._now(first)
            value = f"{now} - ({own})"
            if self.dates:
                unit, parts = ("day", "") if self.by_day else ("millisecond", " / 3600000.0")
                value = f"date_diff('{unit}', {own}, {now}){parts}"
        else:
            i = self.link.taken().index(column)
            value = self._one(f"v{i}", first, joined)
            own = f"{joined}.d{i}" if column in self.gappy else own
        near = self._near(joined if self.how == "period" else f"({own})", first, self._limit(column))
        return f"CASE WHEN {near} THEN {value} END" if near else value

    def age_name(self) -> str:
        unit = "days" if self.by_day else "hours" if self.dates else self.recipe["known_by"]
        return f"{unit}_since_{self.link.other.ending}"

    def parts(self, name: str) -> list[str]:
        """The pieces that `join` needs, for a query outside of the finished one. No table can have a name that starts
        with two underscores, so names inside a query do."""
        source = f'"{name}_of"'
        return [f"{source} AS ({self.link.other.numbered()})", f'"{name}" AS ({self.candidates(source)})']

    def rows_found(self, source: str) -> str:
        """The numbers of the rows of `source` that find something."""
        first = f'"__first" AS (SELECT row_number() OVER () AS {NR}, * FROM {source})'
        if self.how == "summary":
            before = self.before('"__first"', self.link.from_other(), added=[])
            return f"WITH {first}, __found AS ({before}) SELECT nr FROM __found"
        one, joined = '"__first"', '"__found"'
        parts = ", ".join([first, *self.parts("__found")])
        return f"WITH {parts} SELECT {NR} AS nr FROM {one} {self.join(one, joined)} WHERE {self.reached(one, joined)}"

    # -- a summary of the time before each row

    def _bucket(self, moment: str) -> str:
        """Rows that are at most `back` apart are in the same stretch of time, or in the next one. So only a few rows
        have to be compared, however long the log is."""
        if self.back is None:
            return "0"
        value = f"epoch_us({moment}) / {self.back * 1e6!r}" if self.dates else f"({moment}) / {self.back!r}"
        return f"CAST(floor({value}) AS BIGINT)"

    def before(self, first: str, source: str, added: list | None = None) -> str:
        """One line for each row of the first table that has something in the time before it."""
        added = self.link.added if added is None else added
        # DuckDB counts the most common value anew for each row, unless it may choose between equal ones by chance.
        if (reach := self._reach()) is None or any(
            how in _BY_PAIRS or (how or "").startswith("own ") for *_, how in added
        ):
            return self._before_by_pairs(first, source, added)
        return self._before_in_order(first, source, added, reach)

    def _reach(self) -> float | None:
        """How long after it counts for the first time a row of the other table still counts, in seconds. It is the
        same for all rows, or else None."""
        if self.back is None:
            return math.inf
        if not self.dates:
            return None
        if not self.by_day:
            waits, short = self.delay, 0 if self.strict else 1e-6
        elif self.day_there or not self.delay % 86400:
            waits = self.delay // 86400 * 86400 + (0 if self.recipe["same_day"] else 86400)
            # Eight hours are the moments after 6:00 up to 14:00. Without the day itself, 90 days are the 90 before it.
            short = 1e-6 if self.recipe["same_day"] else 0
        else:
            return None
        return self.back - waits - short if self.back > waits else None

    def _before_in_order(self, first: str, source: str, added: list, reach: float) -> str:
        """The rows of both tables in the order of their moments, so each row looks back at what came before it. This
        takes no longer if a match has a million rows, where comparing all pairs would never end."""
        link, now, known = self.link, self._now(first), self._known(quoted(self.recipe["dated"]))
        mine, theirs = link.keys(0, f"{first}."), link.keys(1)
        names = [f"key{i}" for i in range(1, len(mine) + 1)]
        used = {c: None for _, c, _ in added if c is not None}
        if any(place(how) for *_, how in added):
            used[self.recipe["dated"]] = None
        order = [f"{self._in_order(quoted(self.recipe['dated']))} AS {THEN}"] if _with_moments(added) else []
        order += [NR] if ordered(added) else []
        # Strictly before is the same as a microsecond later and not after. A window that ends with the row itself takes
        # a third less time than one that ends before it.
        later = self.strict and self.dates
        counts = f"{known} + to_microseconds(1)" if later else known
        rows = ", ".join([
            *(f"{k} AS {n}" for k, n in zip(theirs, names, strict=True)), f"{counts} AS {_AT}", f"1 AS {_ONE}",
            *(f"{quoted(c)} AS {quoted(c)}" for c in used), *order,
        ])  # fmt: skip
        asking = [f"{k} AS {n}" for k, n in zip(mine, names, strict=True)]
        asking += [f"{now} AS {_AT}", f"{first}.{NR} AS nr"]
        lines = [
            f"{f'count({_ONE}) OVER earlier' if column is None else link.calculated(column, measure, over=' OVER earlier')} AS v{i}"
            for i, (_, column, measure) in enumerate(added)
            if not place(measure)
        ]
        lines += [line.replace(" AS latest", " OVER earlier AS latest") for line in self._latest(added)]
        far = "UNBOUNDED" if reach == math.inf else f"to_microseconds({round(reach * 1e6) - later})"
        there = [" AND ".join(f"{x} IS NOT NULL" for x in side) for side in ([*theirs, known], [*mine, now])]
        order_by = _AT  # the current row has all rows of its moment with it
        if self.strict and not self.dates:  # of the same number, the rows that ask come first
            order_by = f"{_AT}, nr IS NULL"
        return (
            "SELECT * EXCLUDE (found) FROM (SELECT\n    " + ",\n    ".join(["nr", f"count({_ONE}) OVER earlier AS found", *lines])
            + f"\n  FROM (SELECT {rows} FROM {source} WHERE {there[0]}\n    UNION ALL BY NAME SELECT {', '.join(asking)} "
            f"FROM {first} WHERE {there[1]})\n  WINDOW earlier AS (PARTITION BY {', '.join(names)} ORDER BY {order_by} "
            f"RANGE BETWEEN {far} PRECEDING AND CURRENT ROW))\n  WHERE nr IS NOT NULL AND found > 0"
        )  # fmt: skip

    def _before_by_pairs(self, first: str, source: str, added: list) -> str:
        link, dated = self.link, quoted(self.recipe["dated"])
        keys = " AND ".join(
            f"{a} = {b}" for a, b in zip(link.keys(0, f"{first}."), link.keys(1, "o."), strict=True)
        )
        now, then = self._now(first), self._then(f"o.{dated}")
        more = "" if self.back is None else f", unnest([0, 1]) AS {quoted('__s')}"
        more += f", {self._in_order(dated)} AS {THEN}" if _with_moments(added) else ""
        when = [keys, f"{now} {'>' if self.strict else '>='} {self._known(f'o.{dated}')}"]
        if self.back is not None:
            when.append(f"{self._bucket(now)} = {self._bucket(then)} + o.{quoted('__s')}")
            apart = "<=" if self._whole() else "<"
            when.append(f"{now} {apart} {then} + {self._span(self.back)}")
        lines = [f"{first}.{NR} AS nr"]
        for i, (_, column, measure) in enumerate(added):
            if not place(measure):
                value = "count(*)" if column is None else link.calculated(column, measure, "o.")
                lines.append(f"{value} AS v{i}")
        lines += self._latest(added, "o.")
        return (
            "SELECT\n    " + ",\n    ".join(lines) + f"\n  FROM {first}\n  JOIN (SELECT *{more} FROM {source}) o\n    ON "
            + "\n    AND ".join(when) + f"\n  GROUP BY {first}.{NR}"
        )  # fmt: skip

    def unused(self) -> int:
        """How many rows of the other table have a match, but count for none of its rows."""
        link, dated = self.link, quoted(self.recipe["dated"])
        names = [f"k{i}" for i in range(len(link.pairs))]
        mine = ", ".join(f"{k} AS {n}" for k, n in zip(link.keys(0, "l."), names, strict=True))
        theirs = ", ".join(f"{k} AS {n}" for k, n in zip(link.keys(1), names, strict=True))
        near = ""
        if self.back is not None:  # the first row that could count it is the nearest one, so no other can
            apart = "<=" if self._whole() else "<"
            near = f" AND l.now {apart} r.then + {self._span(self.back)}"
        same = " AND ".join(f"r.{n} = l.{n}" for n in names)
        return link.db.execute(
            f"WITH __l AS (SELECT DISTINCT {mine}, {self._now('l')} AS now FROM {link.table.source} l WHERE now IS NOT NULL), "
            f"__r AS (SELECT {theirs}, {self._known(dated)} AS known, {self._then(dated)} AS then "
            f"FROM {link.from_other()} WHERE {dated} IS NOT NULL) "
            f"SELECT count(*) FROM (SELECT * FROM __r SEMI JOIN __l USING ({', '.join(names)})) r "
            f"ASOF LEFT JOIN __l l ON {same} AND l.now {'>' if self.strict else '>='} r.known "
            f"WHERE NOT coalesce(l.now IS NOT NULL{near}, false)"
        ).fetchall()[0][0]

    def pairs(self) -> int:
        """How many pairs of rows a summary compares, counted without making them."""
        link, dated = self.link, quoted(self.recipe["dated"])
        ks = ", ".join(f"k{i}" for i in range(len(link.pairs)))
        sides = [
            f"(SELECT {', '.join(f'{k} AS k{i}' for i, k in enumerate(keys))}, {self._bucket(moment)} AS b, count(*) AS n "
            f"FROM {source} l GROUP BY ALL)"
            for keys, moment, source in (
                (link.keys(0, "l."), self._now("l"), link.table.source),
                (link.keys(1, "l."), self._then(f"l.{dated}"), link.from_other()),
            )
        ]
        times = "1" if self.back is None else "2"
        return link.db.execute(
            f"SELECT coalesce(sum(l.n::HUGEINT * r.n), 0)::HUGEINT * {times} FROM {sides[0]} l JOIN {sides[1]} r USING ({ks}, b)"
        ).fetchall()[0][0]

    # -- the facts

    def gaps(self, table, column: str, keys: list[str], only: str | None = None) -> dict | None:
        """How far apart the moments of one match usually are. Nothing says that they come regularly."""
        moment = self._clock(quoted(column)) if self.by_day else self._moment(quoted(column))
        value = f"epoch({moment})" if self.dates else moment
        where = " AND ".join(
            f"{x} IS NOT NULL" for x in [*keys, quoted(column), *([quoted(only)] if only else [])]
        )
        source = table.source if table is self.link.table else self.link.from_other()
        usual, long, n = self.link.db.execute(
            f"SELECT median(gap), quantile_cont(gap, 0.9), count(gap) FROM (SELECT m - lag(m) OVER (PARTITION BY "
            f"{', '.join(f'k{i}' for i in range(len(keys)))} ORDER BY m) AS gap FROM (SELECT DISTINCT "
            f"{', '.join(f'{k} AS k{i}' for i, k in enumerate(keys))}, {value} AS m FROM {source} WHERE {where}))"
        ).fetchall()[0]
        if not n:
            return None
        out = {"usual": float(usual), "long": float(long)}
        if self.dates:
            out |= {
                "words": [rough(usual), rough(long)],
                "suggest": rounded(max(long, 86400 if self.by_day else 0)),
            }
        else:
            out |= {"words": [f"{usual:g}", f"{long:g}"], "suggest": math.ceil(long)}
        return out

    def suggest_back(self) -> None:
        """For a summary: the usual time between two rows of the first table."""
        if found := self.gaps(self.link.table, self.recipe["known_by"], self.link.keys(0)):
            self.recipe["back"] = self._usual(found)
            self.back = length(self.recipe["back"], self.dates)

    def _usual(self, gaps: dict) -> str | int:
        return (
            rounded(max(gaps["usual"], 86400 if self.by_day else 1))
            if self.dates
            else max(1, math.ceil(gaps["usual"]))
        )

    def look(self) -> None:
        """What each row gets, or why it gets nothing."""
        link, db = self.link, self.link.db
        left, key = link.facts["left"], link.keys(0, "l.")
        blank = " OR ".join(f"{k} IS NULL" for k in key)
        same = " AND ".join(f"{k} = n.k{i}" for i, k in enumerate(key))
        none = f"l.{quoted(self.recipe['known_by'])} IS NULL"
        case = f"CASE WHEN {blank} THEN 'blank' WHEN n.n IS NULL THEN 'alone' WHEN {none} THEN 'undated' "
        if self.how == "summary":
            common = [c for c, m in (self.recipe["measures"] or {}).items() if "most_common" in m]
            if (common or self._reach() is None) and (pairs := self.pairs()) > MOST_PAIRS:
                instead = (
                    f" The last value of {few(common)} needs no such comparison."
                    if self._reach() is not None
                    else ""
                )
                raise PipelineError(
                    f"This would compare {pairs:,} pairs of rows. Choose a shorter time before each row, or match on one "
                    f"more column.{instead}",
                    "too_large",
                )
            self.facts["unused"] = 0 if link.other.again else self.unused()
            numbered = f"SELECT row_number() OVER () AS {NR}, * FROM {link.table.source}"
            source = f"WITH __l AS ({numbered}), __b AS ({self.before('__l', link.from_other(), added=[])})"
            case += "WHEN b.nr IS NULL THEN 'early' ELSE 'matched' END"
            gaps = self.gaps(link.table, self.recipe["known_by"], link.keys(0))
            self.facts["gaps"] = gaps and gaps | {"suggest": self._usual(gaps)}
            joins, more = f"LEFT JOIN __b b ON b.nr = l.{NR}", "NULL, NULL"
            if k := self.recipe.get("average_of"):
                rows = f"({self.before('__l', link.from_other(), added=[('n', None, None)])})"
                self.facts["fewer"] = db.execute(
                    f"WITH __l AS ({numbered}) SELECT count(*) FROM {rows} WHERE v0 < {k}"
                ).fetchall()[0][0]
        else:
            found = '"__a"'
            source = f"WITH __l AS (SELECT * FROM {link.table.source}), {', '.join(self.parts('__a'))}"
            case += (
                f"WHEN {self._one('known', 'l', self._found(found))} IS NULL THEN 'early' WHEN {self.reached('l', found)} "
                "THEN 'matched' ELSE 'old' END"
            )
            joins, dated = self.join("l", found), self._one("dated", "l", self._found(found))
            gaps = self.gaps(link.other, self.recipe["dated"], link.keys(1))
            self.facts["gaps"] = gaps
            long = gaps and length(gaps["suggest"], self.dates)
            old = f"count(*) FILTER ({self._now('l')} > ({dated}) + {self._span(long)})" if long else "NULL"
            more = f"{old}, count(*) FILTER ({self._now('l')} < ({dated}))"
        counts = {
            what: rest
            for what, *rest in db.execute(
                f"{source} SELECT {case} AS what, count(*), {more} FROM __l l {joins} LEFT JOIN {link.counts()} n ON {same} "
                "GROUP BY what"
            ).fetchall()
        }
        left["shared"] = left["matched"]
        for what in ("matched", "early", "old", "undated", "alone", "blank"):
            left[what] = counts.get(what, [0])[0]
        _, self.facts["older"], self.facts["ahead"] = counts.get("matched", [0, 0, 0])
        self.facts["ties"] = self._ties()
        lost = f"count(*) - count({quoted(self.recipe['dated'])})"
        self.facts["undated"] = db.execute(f"SELECT {lost} FROM {link.from_other()}").fetchall()[0][0]
        if self.how in ("latest", "summary"):
            right = link.facts["right"]
            right["undated"], right["early"] = self._not_used()
            right["matched"] -= right["undated"] + right["early"]
        if self.how == "period":
            self.facts["overlaps"] = self._overlaps()
        if self.how == "latest":
            self.facts["gaps_of"] = {
                c: gaps
                for c in [c for c in link.taken() if c in self.gappy][:30]
                if (gaps := self.gaps(link.other, self.recipe["dated"], link.keys(1), c))
            }

    def _not_used(self) -> tuple[int, int]:
        """Rows of the other table whose match is there, but without a date, or never at the right time: they were
        known after the last row that could use them, or were too old for the next one."""
        link, dated = self.link, f"r.{quoted(self.recipe['dated'])}"
        limits = (
            [self.back, *(self._limit(c) for c in self.own_back)] if self.how == "latest" else [self.back]
        )
        there, here = link.keys(1, "r."), link.keys(0, "l.")
        ks = [f"k{i}" for i in range(len(here))]
        rows, moments = (
            f"SELECT {', '.join(f'{k} AS {n}' for k, n in zip(keys, ks, strict=True))}, {more} FROM {source}"
            for keys, more, source in (
                (
                    there,
                    f"{self._known(dated)} AS known, {self._then(dated)} AS dated",
                    f"{link.from_other()} r",
                ),
                (here, f"{self._now('l')} AS now", f"{link.table.source} l"),
            )
        )
        late = "l.now IS NULL"
        if None not in limits:
            apart = ">" if self.how == "latest" or self._whole() else ">="
            late += f" OR l.now {apart} r.dated + {self._span(max(limits))}"
        same = " AND ".join(f"r.{k} = l.{k}" for k in ks)
        return self.link.db.execute(
            f"WITH __r AS ({rows}), __l AS ({moments}) SELECT count(*) FILTER (r.known IS NULL), "
            f"count(*) FILTER (r.known IS NOT NULL AND ({late})) "
            f"FROM (FROM __r SEMI JOIN (SELECT DISTINCT {', '.join(ks)} FROM __l) USING ({', '.join(ks)})) r "
            f"ASOF LEFT JOIN (FROM __l WHERE now IS NOT NULL) l ON {same} AND r.known {'<' if self.strict or self._alone() else '<='} l.now"
        ).fetchall()[0]

    def _ties(self) -> str | None:
        """What to know if one match has several rows at the same moment and they differ: only their order decides."""
        link, columns = self.link, self.link.taken()
        if self.how == "summary":
            columns = list(dict.fromkeys(w[1] for w in link.wanted() if w[1] and ordered([w])))
        columns = [c for c in columns if c != self.recipe["dated"]]
        if not columns:
            return None
        keys, dated = link.keys(1), self._in_order(quoted(self.recipe["dated"]))
        ks = [f"k{i}" for i in range(len(keys))]
        lines = [f"{k} AS {n}" for k, n in zip(keys, ks, strict=True)] + [f"{dated} AS __at"]
        lines += [f"{quoted(c)} AS v{i}" for i, c in enumerate(columns)]
        # Where the last value before goes on, a blank takes no place of a value. "last" skips blanks too.
        skips = self.gappy
        if self.how == "summary":
            whole = [b for _, b, how in link.wanted() if place(how) or how == "average_of"]
            skips = {c for c in columns if c not in whole}
        differ = " OR ".join(
            f"count(DISTINCT v{i}) > 1"
            + ("" if c in skips else f" OR count(v{i}) BETWEEN 1 AND count(*) - 1")
            for i, c in enumerate(columns)
        )
        same, mine = ", ".join(ks), [f"{k} AS {n}" for k, n in zip(link.keys(0, "l."), ks, strict=True)]
        moments, matches = (
            link.db.execute(  # hardly any row has another beside it, so only those are compared
                f"WITH __t AS (SELECT {', '.join(lines)} FROM {link.from_other()}), "
                f"__few AS (SELECT {same}, __at FROM __t WHERE __at IS NOT NULL GROUP BY ALL HAVING count(*) > 1) "
                f"SELECT count(*), count(DISTINCT struct_pack({', '.join(f'{k} := {k}' for k in ks)})) FROM (SELECT {same} FROM "
                f"(FROM __t SEMI JOIN __few USING ({same}, __at)) SEMI JOIN (SELECT {', '.join(mine)} FROM "
                f"{link.table.source} l) USING ({same}) GROUP BY {same}, __at HAVING {differ})"
            ).fetchall()[0]
        )
        if not moments:
            return None
        on = [a for a, _ in self.recipe["on"] or []]
        return same_moment(
            matches if on else moments, on, link.other.label, self.recipe["dated"], self.how == "summary"
        )

    def _overlaps(self) -> int:
        by, dated = ", ".join(self.link.keys(1)), quoted(self.recipe["dated"])
        until = f"coalesce({self._then_end()}, {'TIMESTAMP ' if self.dates else ''}'infinity')"
        there = " AND ".join(f"{k} IS NOT NULL" for k in [*self.link.keys(1), dated])
        return self.link.db.execute(
            f"SELECT count(*) FROM (SELECT {self._then(dated)} < max({until}) OVER (PARTITION BY {by} ORDER BY "
            f"{self._then(dated)} ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING) AS early FROM {self.link.from_other()} "
            f"WHERE {there}) WHERE early"
        ).fetchall()[0][0]

    # -- in words

    def _latest(self, added: list, alias: str = "") -> list[str]:
        """The latest rows before each row, the last one first. A blank keeps its place, so that every new column shows
        the same row at the same place."""
        if not (columns := {c for _, c, how in added if place(how)}):
            return []
        kept = ", ".join(
            f"{quoted(c)} := {alias}{quoted(c)}" for c in sorted(columns | {self.recipe["dated"]})
        )
        order = f"struct_pack(at := {alias}{THEN}, nr := {alias}{NR})"
        there = f" FILTER ({alias}{THEN} IS NOT NULL)"
        return [f"arg_max(struct_pack({kept}), {order}, {self.recipe['rows_back']}){there} AS latest"]

    def beside(self, column: str, how: str, first: str, joined: str) -> str:
        """One of the latest rows: what it holds in a column, or how long before the row it was."""
        value = f"{joined}.latest[{place(how)}].{quoted(column)}"
        if not how.startswith("age"):
            return value
        now, then = self._now(first), self._then(value)
        if not self.dates:
            return f"{now} - {then}"
        unit, parts = ("day", "") if self.by_day else ("millisecond", " / 3600000.0")
        return f"date_diff('{unit}', {then}, {now}){parts}"

    def since(self, first: str, last: str) -> str:
        """The days from a moment to the row. With times, a part of a day counts too."""
        now, then = self._now(first), self._then(last)
        if not self.dates:
            return f"{now} - {then}"
        unit, parts = ("day", "") if self.by_day else ("millisecond", " / 86400000.0")
        return f"date_diff('{unit}', {then}, {now}){parts}"

    def rule(self) -> str:
        """Which row of the other table counts, for somebody who has to prepare new rows in the same way."""
        recipe, known_by = self.recipe, self.recipe["known_by"]
        back = None if recipe["back"] is None else in_words(recipe["back"], self.dates)
        after = (
            f", {in_words(recipe['delay'], self.dates)} after {recipe['dated']}" if recipe["delay"] else ""
        )
        if self.by_day and self.how in ("latest", "summary"):
            after += f", {'also on' if recipe['same_day'] else 'not on'} the day itself"
        elif self.how == "summary" and not self.delay and not self.step:
            after += f", {'also at' if recipe['same_day'] else 'not at'} the moment itself"
        if self.step:
            after = f", each from the end of its {self._step_said()}{after}"
        return {
            "latest": f"the last one by {recipe['dated']} that was known at {known_by}{after}",
            "nearest": f"the one whose {recipe['dated']} is nearest to {known_by}",
            "period": f"the one with {known_by} between {recipe['dated']} and {recipe['until']}",
            "summary": f"by {recipe['dated']}, "
            + (f"in the {back} before {known_by}" if back else f"up to {known_by}")
            + after,
        }[self.how] + (
            f", at most {back} {'away' if self.how == 'nearest' else 'old'}"
            if back and self.how != "summary"
            else ""
        )

    def _step_said(self) -> str:
        number, unit = self.step["number"], self.step["unit"]
        return unit if number == 1 else f"{number} {unit}s"

    def _counts_from_the_end(self) -> str:
        """What to know about a table whose dates name steps of time, such as the average of each hour."""
        dated, said = self.recipe["dated"], self._step_said()
        such = {
            "hour": "The row of 09:00 counts from 10:00",
            "day": "The row of a day counts from the next day",
        }
        return (
            f"{dated} names the start of {'an' if said == 'hour' else 'each' if self.step['number'] > 1 else 'a'} {said}, and the "
            f"values were known at its end. So a row of {self.link.other.label} counts from there. "
            f"{such.get(said, 'It counts as soon as the next one begins')}."
        )

    def _same(self) -> str:
        return f" with the same {listed([a for a, _ in self.recipe['on']])}" if self.recipe["on"] else ""

    def sentence(self) -> str:
        left, recipe, other = self.link.facts["left"], self.recipe, self.link.other.label
        key = listed([a for a, _ in recipe["on"]]) if recipe["on"] else None
        within = in_words(recipe["back"], self.dates) if recipe["back"] is not None else None
        gets = {
            "latest": f"the last row of {other}{self._same()} that was known by then",
            "nearest": f"the row of {other}{self._same()} that is nearest in time",
            "period": f"the row of {other}{self._same()} whose period they fall into",
            "summary": f"a summary of the rows of {other}{self._same()} "
            + (f"in the {within} before" if within else "known by then"),
        }[self.how]
        everybody = left["matched"] == left["rows"]
        who = "All" if everybody else f"{left['matched']:,} of the"
        out = f"{who} {counted(left['rows'])} of {self.link.base} get {gets}."
        first = f"first one of their {key}" if key else "first one"
        why = [
            (left["early"], {
                "summary": f"have nothing in {other} in that time", "nearest": "have none near them",
            }.get(self.how, f"come before the {first}")),
            (left["old"], "fall between two periods" if self.how == "period" else
             f"have only one that is more than {within or 'the limit'} {'away' if self.how == 'nearest' else 'old'}"),
            (left["alone"], f"have a {key} that is not in {other}"),
            (left["blank"], f"have no {key}"),
            (left["undated"], f"have no {recipe['known_by']}"),
        ]  # fmt: skip
        if why := [f"{n:,} {text}" for n, text in why if n]:
            out += (
                f" {'These stay blank' if recipe['keep'] == 'all' else 'These are left out'}: {listed(why)}."
            )
        right = self.link.facts["right"]
        if n := right.get("early"):
            out += (
                f" {n:,} of the {counted(right['rows'])} of {other} {'is' if n == 1 else 'are'} not used, because "
                f"{'it comes' if n == 1 else 'they come'} after{f', or more than {within} before,' if within else ''} the "
                f"rows of {self.link.base}{self._same()}."
            )
        return out

    def later(self) -> str | None:
        """Why a model must not learn from this, if it has to answer at the moment of each row."""
        out = []
        if self.how == "nearest" and self.facts["ahead"]:
            out.append(
                f"{counted(self.facts['ahead'])} of {self.link.base} get a value of {self.link.other.label} from after "
                "their own time, because it is the nearest."
            )
        out += self.facts.get("almost", [])
        return " ".join(out) or None

    def notes(self) -> list[str]:
        recipe, facts, other = self.recipe, self.facts, self.link.other.label
        dated, known_by, out = recipe["dated"], recipe["known_by"], past_rows.notes(self.link)
        others = [c for c in self.moments(self.link)[1] if c not in (dated, recipe["until"])]
        told = bool(_REPORTED.search(dated))  # the name says that the value was there by then
        if self.link.other.again:
            pass  # its rows count from their own date
        elif self.step:
            text = self._counts_from_the_end()
            short = f"Its rows count from the end of their {self._step_said()}"
            out.append(Note(text, short, text.rpartition(". ")[2], LOOK))
        elif dated in self.link.other.steps and self.how != "period":
            out.append(
                f"{dated} was worked out from a date that names the start of a step of time. A row of {other} counts from "
                f"{dated}, so make sure that its values were known then, or say how much later."
            )
        elif self.how in ("latest", "summary") and others and not told:
            out.append(
                f"A row of {other} counts from {dated}. It also has {few(others)}. Choose the date on which the value was "
                "there, not the one on which a sample was taken."
            )
        elif self.how == "latest" and not told and not recipe["delay"] and self.dates:
            out.append(
                f"A row of {other} counts from {dated}. If that is when a sample was taken and the result came later, say "
                "how much later. Otherwise rows get a value that nobody knew yet."
            )
        if self.waits():
            if not self.link.picked:  # `told_by_rows` says it otherwise
                out.append(
                    f"Which rows {other} has depends on what the project wants to find out. So no row of the same "
                    f"{'day' if self.by_day else 'moment'} counts."
                )
        elif apart := [
            c for c in self.link.taken() if c in self.apart() and c not in self.link.wrongly_dated()
        ]:  # for those, `told_whenever` says that no date keeps the answer out
            one = len(apart) == 1
            out.append(
                f"{few(apart)} {'is' if one else 'are'} what the project wants to find out, or can be made from it. So a value of "
                f"the same {'day' if self.by_day else 'moment'} is not used. {'It comes' if one else 'They come'} from "
                f"{'an earlier row' if self.how == 'latest' else 'a row of another moment'} instead."
            )
        if self.how == "period":
            out.append(
                f"Every row of a period gets the same values. If some of them were only known at {recipe['until']}, a model "
                "that has to answer earlier cannot use them."
            )
            if facts["overlaps"]:
                out.append(
                    f"{counted(facts['overlaps'], 'period')} of {other} {'starts' if facts['overlaps'] == 1 else 'start'} "
                    "before an earlier one has ended. There, only the one that started last counts."
                )
        if self.held:
            one = len(self.held) == 1
            out.append(
                f"{few(self.held)} {'is' if one else 'are'} what the project wants to find out, or can be made from it. So the "
                f"same {'day' if self.by_day else 'moment'} does not count here, whatever is ticked."
            )
        if self.by_day and self.how in ("latest", "summary"):
            days = list(
                dict.fromkeys(c for c, day in ((known_by, self.day_here), (dated, self.day_there)) if day)
            )
            then = (
                "A row counts from the start of its own day, also where it came later that day."
                if recipe["same_day"]
                else "The same day is the same moment, so a row counts from the day after."
            )
            out.append(
                f"{listed(days)} {'has' if len(days) == 1 else 'have'} no time of day, so days are compared. {then}"
            )
        if facts.get("ties"):
            out.append(facts["ties"])
        if facts["undated"]:
            out.append(f"{counted(facts['undated'])} of {other} have no {dated}, so they are left out.")
        if facts.get("unused") and not self.link.other.again:  # the last row of everybody has none after it
            why = "after" if recipe["back"] is None else "after, or too long before,"
            one = facts["unused"] == 1
            out.append(
                f"{counted(facts['unused'])} of {other} {'comes' if one else 'come'} {why} every {known_by} that "
                f"{'it matches' if one else 'they match'}, so {'it counts' if one else 'they count'} for no row of "
                f"{self.link.base}."
            )
        if carried := [c for c in self.link.taken() if c in self.gappy]:
            out.append(
                f"{few(carried)} {'has' if len(carried) == 1 else 'have'} blanks in {other}. There, the last value before goes on."
            )
        gaps = facts.get("gaps")
        if self.how == "latest" and gaps and facts["older"] and recipe["back"] is None:
            usual, long = gaps["words"]
            most = in_words(gaps["suggest"], self.dates)
            text = (
                f"Rows of {other} usually come {usual} apart, and 9 of 10 within {long}. {counted(facts['older'])} of "
                f"{self.link.base} would get one that is older than {most}. You can set how old a value may be."
            )
            short = f"{counted(facts['older'])} would get an old value"
            out.append(Note(text, short, f"It is older than {most}.", LOOK, "old"))
        return out
