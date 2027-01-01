"""The last look at an answer for an assistant: no name and no code of a person leaves with it.

Every tool counts people, and `gate`, `sent` and `behind` look at its answer. This is for what all of them missed. It
takes each piece of each text and looks it up in the columns that identify people. What it finds is masked, and the record
of the assistants says so, because it is a fault of the tool.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Collection, Iterable
from typing import Any

import polars as pl

from . import counted, data
from .portable import PipelineError
from .project import Store

MASK = "(not sent)"
_LONGEST = 8  # words of a name or parts of a code
_PIECE = re.compile(r"[^\W_]+")
# Days, moments, numbers of rows and those of runs are nobody's. "2024-0417" is no day.
_NOBODYS = re.compile(
    r"(?<![\w-])\d{4}-\d\d(?:-\d\d)?(?:[T ]\d\d:\d\d(?::\d\d(?:\.\d+)?)?(?:[+-]\d\d:\d\d|Z)?)?(?!\w|-\w)"
    r"|\bQ[1-4][ -](?:19|20)\d\d\b|\b(?:19|20)\d\d[ -]?Q[1-4]\b"
    r"|\b(?:runs?|splits?|job|test|expected =) \d+(?:(?:, | and )\d+)*|\b\d[\d,]*(?= (?:rows?|people|values?|value\(s\)|columns?)\b)",
    re.I,
)
# A month as the program writes it. "Maria 1950" and "Jansen 1951" are somebody, and so can "August 1950" be.
_MONTH = re.compile(
    r"\b(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sept?(?:ember)?|oct(?:ober)?"
    r"|nov(?:ember)?|dec(?:ember)?) ((?:19|20)\d\d)\b",
    re.I,
)
_THOUSANDS = re.compile(r"(?<![\w.,-])\d{1,3}(?:,\d{3})+(?![\w]|[.,]\d)")
# Under these keys stands what the program or the assistant named: runs, files, folders and moments.
_NAMED = {
    *(
        "run",
        "runs",
        "run_id",
        "id",
        "split",
        "job",
        "sha256",
        "checksum",
        "folder",
        "path",
        "file",
        "project",
    ),
    *("made", "imported", "time", "created", "version", "made_of", "made_from"),
}
_VALUES = {"value", "label", "usual", "typical", "median", "middle", "first", "second", "name", "group"}
_COUNTED = {
    "missing_by_column",
    "missing",
    "blank",
    "unique",
    "different",
    "counts",
    "rows",
}  # by name of a column
_COLUMN = ("column", "feature", "input", "term", "name", "across")


def _is_somebody(value: str) -> bool:
    """A name, a code with a letter, or a number of at least 4 digits."""
    return len(value) > 1 and (any(c.isalpha() for c in value) or sum(c.isdigit() for c in value) >= 4)


class Net:
    def __init__(
        self,
        store: Store,
        columns: dict[str, set[str]],
        said: set[str],
        words: Callable,
        kept: dict,
        shared: Callable[[], set[str]] = set,
        years: Collection[str] = (),
    ):
        """`columns`: for each table those that name people. `said`: the words of the assistant. `words`: those of the
        program. `kept`: what an earlier call found out about the same tables. `shared`: labels of enough people.
        `years`: those that are groups of the answer, so "2021" is one of them and not the person with that number."""
        self.years = years
        self.shared = shared
        self.store, self.columns, self.said, self.words, self.kept = store, columns, said, words, kept
        self.names = {c for found in columns.values() for c in found}
        self.ends = _Ends(store, columns, said, kept, bool(years))
        self.found = 0
        self._own: set[str] | None = None

    def _values(self) -> list[pl.Series]:
        """Everybody in the columns that identify people, written as a text says them."""
        state = json.dumps(
            [self.store.manifest()["tables"], self.store.manifest().get("active_split")],
            sort_keys=True,
            default=str,
        )
        out = []
        for table, columns in self.columns.items():
            for column in sorted(columns):
                key = ("people", table, column, state)
                if key not in self.kept:
                    # Also those of the test rows: a name is a name wherever the row is.
                    lf = data.scoped_scan(self.store, table, "all")[0]
                    kind = lf.collect_schema().get(column)
                    if kind is None or not (kind.is_numeric() or counted._is_text(kind)):
                        continue
                    one = pl.col(column).drop_nulls()
                    if kind.is_float():
                        one = one.filter(one == one.round(0)).cast(pl.Int64, strict=False)
                    # "#4417" and "Smit A." without the signs around them, as a text is taken apart.
                    one = one.cast(pl.String).str.replace_all(r"^[^\p{L}\p{N}]+|[^\p{L}\p{N}]+$", "")
                    found = lf.select(one.unique().alias("who"))
                    self.kept[key] = found.collect(engine="streaming")["who"].drop_nulls()
                out.append(self.kept[key])
        return out

    def _of_nobody(self) -> set[str]:
        """Names that a person gave to tables and to the columns of files."""
        if self._own is None:
            own = {*self.store.manifest()["tables"]}
            for table in self.store.manifest()["tables"]:
                if counted.is_imported(self.store, table):
                    own |= {
                        *data.table_types(self.store, table),
                        *data.table_meta(self.store, table)["types"],
                    }
            self._own = own
        return self._own

    def _who(self, texts: Iterable[str]) -> set[str]:
        """Which pieces of these texts are somebody."""
        wanted: set[str] = set()
        for text in dict.fromkeys(texts):
            wanted.update(_plain(text[a:b]) for a, b in self._parts(text))
        wanted = {w for w in wanted if _is_somebody(w)}
        if not wanted:
            return set()
        asked, there = pl.Series("who", sorted(wanted), dtype=pl.String), set()
        for values in self._values():
            there.update(asked.filter(asked.is_in(values.implode())))
        there = {w for w in there - self._of_nobody() if not {*re.findall(r"\w+", w.lower())} <= self.said}
        self.common = there & self.shared() if there else set()  # a ward too: see `_is_label`
        return there

    def _parts(self, text: str) -> list[tuple[int, int]]:
        """The spans of a text that can be somebody. A number such as 1,031 only beside the name of their column,
        because most numbers of that form are counts."""
        found = _spans(text)
        if "," in text and any(re.search(rf"(?<!\w){re.escape(n)}(?!\w)", text) for n in self.names):
            counts = [m.span() for m in _NOBODYS.finditer(text)]
            found += [
                m.span() for m in _THOUSANDS.finditer(text) if not any(a <= m.start() < b for a, b in counts)
            ]
        return found

    def clean(self, node: Any) -> Any:
        """The answer with a mask in place of everybody, and without what only a few at an end have."""
        node = self.ends.clean(node)
        self.found += self.ends.found
        if not self.names:
            return node
        who = self._who(_texts(node))
        folder = self.store.path / "runs"
        self.runs = {one.name for one in folder.iterdir()} if who and folder.is_dir() else set()

        def walk(node: Any, key: str = "", whose: bool = False) -> Any:
            """`whose`: this stands under the name of a column of people."""
            if isinstance(node, dict):
                about = any(isinstance(node.get(k), str) and node[k] in self.names for k in _COLUMN)
                out = {}
                for k, v in node.items():
                    if about and str(k) not in _NO_VALUE and self._is_code(v):
                        self.found += 1
                        continue
                    if (
                        key not in _COUNTED
                        and (str(k) in self.names or (about and k in _VALUES and v not in self.names))
                        and (isinstance(v, int | float) and not isinstance(v, bool))
                    ):
                        self.found += 1  # `emp_no: 1053`, whatever the number is
                        continue
                    name = self._mask(k, who) if isinstance(k, str) and k not in self.runs else k
                    if name != k:
                        continue
                    out[k] = walk(v, str(k), whose or str(k) in self.names or (about and k in _VALUES))
                return out
            if isinstance(node, list | tuple):
                return [walk(v, key, whose) for v in node]
            if not isinstance(node, str) or key in _NAMED or (node in self.runs and key not in _VALUES):
                return node
            if key == "contract":  # a file in which a mask would be no value
                lines = [(one, self._mask(one, who)) for one in node.split("\n")]
                return "\n".join(one for one, masked in lines if one == masked)
            return self._mask(node, who, whose)

        return walk(node)

    def _is_code(self, number: Any) -> bool:
        """Whether a number lies among the numbers of people. The middle one is a staff number too."""
        if isinstance(number, bool) or not isinstance(number, int | float) or abs(number) < 1000:
            return False
        return any(low <= number <= high for low, high in self._codes())

    def _codes(self) -> list[tuple[float, float]]:
        out = []
        for who in self._values():
            numbers = who.cast(pl.Float64, strict=False).drop_nulls()
            if numbers.len():
                out.append((numbers.min(), numbers.max()))
        return out

    def _is_label(self, text: str, a: int, b: int, whose: bool) -> bool:
        """Whether a name that a ward has too means the ward here, and not `nurse = Paris`."""
        if whose and a == 0 and b == len(text):
            return False
        return not self._is_named(text, a)

    def _is_named(self, text: str, a: int) -> bool:
        """Whether the name of a column of people stands right before this place, as in `nurse = Paris`."""
        names = "|".join(map(re.escape, self.names))
        return bool(re.search(rf"(?<!\w)(?:{names})(?: = | == | is |_|: | )[\"'“‘]?$", text[:a]))

    def _is_time(self, text: str, a: int, b: int, one: str, who: set[str]) -> bool:
        """Whether a number is the year of a month, or one by which the answer is grouped."""
        for month in _MONTH.finditer(text):
            if month.span(2) == (a, b) and not {_plain(month[0]), _plain(month[1])} & who:
                return not self._is_named(text, month.start())
        names = "|".join(map(re.escape, self.names))
        return one in self.years and not re.search(rf"(?<!\w)(?:{names})(?!\w)", text)

    def _mask(self, text: str, who: set[str], whose: bool = False) -> str:
        """The text without the names. The longest goes first, so that no family name stays behind."""
        if not who:
            return text
        out, end = [], 0
        for a, b in sorted(self._parts(text), key=lambda at: (at[0], -at[1])):
            if a < end or (one := _plain(text[a:b])) not in who:
                continue
            if not whose and self._is_time(text, a, b, one, who):
                continue
            if one in self.common and self._is_label(text, a, b, whose):
                continue
            if one.lower() in self.words() and (one.islower() or not _stands_apart(text, a, b)):
                continue  # "yes", or "Will" at the start of a sentence
            out += [text[end:a], MASK]
            end = b
            self.found += 1
        return "".join([*out, text[end:]])


# Numbers of these are settings, or say how many there are.
_NO_VALUE = {
    *_NAMED,
    *("rows", "count", "counts", "n", "used", "total", "unique"),
    *("different", "blank", "missing", "seed", "bytes", "seconds", "trees"),
    *("p", "rows_before", "rows_after", "missing_by_column", "not_sent", "sizes", "size"),
}
# A point in a column: the number under such a key is the value of somebody, or lies between two.
_POINTS = {
    *("min", "max", "low", "high", "first", "last", "median"),
    *("middle", "q1", "q3", "start", "end", "from", "to"),
    *("middle_before", "middle_after", "typical", "usual"),
    "value",
}
_OF_PERIODS = {"formula", "where", "filter", "label", "period", "code", "before", "after"}
_POINT = re.compile(r"\d+(?:\.\d+)?%|p\d+")
_NUMBER = re.compile(r"(?<![\w.,])[-−]?\d[\d,]*(?:\.\d+)?(?:e[+-]?\d+)?(?![\w]|[.,]\d)", re.I)
_DAY = re.compile(
    r"(?<![\w-])\d{4}-\d\d-\d\d(?!\d|-)(?:[T ]\d\d:\d\d(?::\d\d(?:\.\d+)?)?(?:[+-]\d\d:\d\d|Z)?)?"
)
# Beside one of these, "low" and "high" are how sure that number is, not values of the column.
_RANGED = {"score", "strength", "estimate"}
_LONG_DAY = "{0.day} {0:%B} {0.year}"


class _Ends:
    """The one place that every number and every date of an answer passes: nobody hears the lowest and the highest
    values of a column, which are those of a few people. `counted.ends` says which ones they are."""

    def __init__(self, store: Store, people: dict[str, set[str]], said: set[str], kept: dict, by_year: bool):
        self.of_periods = _OF_PERIODS | ({"start"} if by_year else set())
        self.people = people  # their codes are no amounts, and `Net` looks for them
        self.store, self.said, self.kept, self.found = store, set(said), kept, 0

    def _of(self, table: str) -> dict:
        manifest = self.store.manifest()
        state = json.dumps(
            [manifest["tables"][table], manifest.get("active_split"), sorted(self.people.get(table, ()))],
            sort_keys=True,
            default=str,
        )
        if (key := ("ends", table, state)) not in self.kept:
            try:
                found = counted.ends(self.store, table)
            except (PipelineError, OSError):
                found = {}  # it cannot be read, so no number of it is in an answer either
            found = {c: one for c, one in found.items() if c not in self.people.get(table, ())}
            numbers = [v for _, _, far in found.values() if far.dtype.is_numeric() for v in far.to_list()]
            days = [v for _, _, far in found.values() if far.dtype.is_temporal() for v in far.to_list()]
            days = [d for d in days if hasattr(d, "year")]
            self.kept[key] = (
                {
                    float(f"{v:.{n}g}")
                    for v in numbers
                    for n in range(4, 16)
                    if _is_telling(float(f"{v:.{n}g}"))
                },
                {str(d)[:10] for d in days} | {_LONG_DAY.format(d) for d in days},
                {c: tuple(map(float, one[:2])) for c, one in found.items() if one[2].dtype.is_numeric()},
            )
        return self.kept[key]

    def clean(self, node: Any) -> Any:
        # Without a column of people a table made from others holds groups or totals. Its numbers are only sent once a
        # person allowed it, and the values of people are still those of the tables behind it.
        lost = set(counted.unsure(self.store))
        tables = [self._of(t) for t in self.store.manifest()["tables"] if t not in lost]
        self.periods = _periods(node)
        self.numbers = set().union(*(n for n, _, _ in tables))
        self.days = {
            d for _, days, _ in tables for d in days if not {*re.findall(r"\w+", d.lower())} <= self.said
        }
        self.marks: dict[str, list[tuple]] = {}
        for _, _, marks in tables:
            for c, one in marks.items():
                self.marks.setdefault(c, []).append(one)
        long = "|".join(sorted((re.escape(d) for d in self.days if " " in d), key=len, reverse=True))
        self.long = re.compile(rf"(?<!\d)(?:{long})(?!\d)") if long else None
        return self._walk(node)

    def _is_end(self, number: float) -> bool:
        return number in self.numbers and f"{number:.15g}" not in self.said

    def _walk(self, node: Any, key: str = "", column: str | None = None) -> Any:
        """`column`: what the numbers here are about, if the answer says so."""
        if isinstance(node, dict):
            column = key if key in self.marks else column
            named = [node[k] for k in _COLUMN if isinstance(node.get(k), str) and node[k] in self.marks]
            column = named[0] if named else column
            ranged = not _RANGED.isdisjoint(node)
            out = {}
            for k, v in node.items():
                about = None if ranged and k in ("low", "high") else column
                out[k] = self._walk(v, str(k), about)
                self.found += out[k] is None and v is not None
            return out
        if isinstance(node, list | tuple):
            return [self._walk(v, key, column) for v in node]
        if isinstance(node, bool) or node is None or key in _NO_VALUE:
            return node
        if isinstance(node, int | float):
            beyond = column and (key in _POINTS or _POINT.fullmatch(key)) and self._is_beyond(column, node)
            return None if beyond or self._is_end(float(node)) else node
        if not isinstance(node, str):
            return node
        return self._text(node, key)

    def _is_beyond(self, column: str, number: float) -> bool:
        """Whether a point of a column lies where only a few people are."""
        room = abs(number) * counted.ROUNDED
        return all(number + room < low or number - room > high for low, high in self.marks[column])

    def _text(self, text: str, key: str) -> str:
        apart = [m.span() for m in _NOBODYS.finditer(text)]

        def number(found: re.Match) -> str:
            if any(a <= found.start() < b for a, b in apart):
                return found[0]
            plain = found[0].replace(",", "").replace("−", "-")
            if not self._is_end(float(plain)) or plain.strip("-") in self.said:
                return found[0]
            self.found += 1
            return MASK

        def day(found: re.Match) -> str:
            # The first of a month is where the month begins, in a filter for it or in its name.
            if found[0][:10] not in self.days or (
                found[0][7:10] == "-01" and (key in self.of_periods or key in self.periods)
            ):
                return found[0]
            self.found += 1
            return MASK

        text = _NUMBER.sub(number, text) if self.numbers else text
        text = _DAY.sub(day, text) if self.days else text
        if self.long:
            text, times = self.long.subn(MASK, text)
            self.found += times
        return text


def _periods(node: Any) -> set[str]:
    """The keys under which every day is the first of a month, and more than two of them: the names of months, quarters
    or years on an axis. The first one says when the data begins, but not the day."""
    found: dict[str, set[str]] = {}

    def look(node: Any, key: str = "") -> None:
        if isinstance(node, dict):
            for k, v in node.items():
                look(v, str(k))
        elif isinstance(node, list | tuple):
            for v in node:
                look(v, key)
        elif isinstance(node, str):
            found.setdefault(key, set()).update(m[0][:10] for m in _DAY.finditer(node))

    look(node)
    return {k for k, days in found.items() if len(days) > 2 and all(d.endswith("-01") for d in days)}


def _is_telling(number: float) -> bool:
    """Whether a number says so much that it is hardly another one by chance: four digits that count, or thousands."""
    return abs(number) >= 1000 or len(f"{abs(number):.15g}".replace(".", "").strip("0")) >= 4


def _plain(text: str) -> str:
    """1,031 as 1031."""
    return text.replace(",", "") if _THOUSANDS.fullmatch(text) else text


def _stands_apart(text: str, a: int, b: int) -> bool:
    """Whether a word stands where a value stands: in quotes, or after "is" or an equals sign."""
    return (a == 0 and b == len(text)) or bool(re.search(r"(?:[\"'“‘]|= ?|\bis |_)$", text[:a]))


def _spans(text: str) -> list[tuple[int, int]]:
    """Where each run of up to eight words begins and ends. Parts of a date or of a decimal number are no words."""
    apart = [m.span() for m in _NOBODYS.finditer(text)]
    pieces = [m.span() for m in _PIECE.finditer(text)]
    pieces = [(a, b) for a, b in pieces if not any(x <= a and b <= y for x, y in apart)]
    out = []
    for i, (a, _) in enumerate(pieces):
        for _, b in pieces[i : i + _LONGEST]:
            if "\n" in text[a:b]:
                break
            if text[a:b].isdigit() and (
                re.search(r"\d[.,:]$|[.]$", text[:a]) or re.match(r"[.,:]\d|e[+-]?\d", text[b:])
            ):
                continue
            if _THOUSANDS.fullmatch(text[a:b]):
                continue  # see `_parts`
            out.append((a, b))
    return out


def _texts(node: Any, key: str = "") -> Iterable[str]:
    if isinstance(node, dict):
        for k, v in node.items():
            yield str(k)
            yield from _texts(v, str(k))
    elif isinstance(node, list | tuple):
        for v in node:
            yield from _texts(v, key)
    elif isinstance(node, str) and key not in _NAMED:
        yield node
