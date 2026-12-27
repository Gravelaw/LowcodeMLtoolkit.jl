"""The last look at an answer for an assistant: no name and no code of a person leaves with it.

Every tool counts people, and `gate`, `sent` and `behind` look at its answer. This is for what all of them missed. It
takes each piece of each text and looks it up in the columns that name people. What it finds is masked, and the record
of the assistants says so, because it is a fault of the tool.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterable
from typing import Any

import polars as pl

from . import counted, data
from .project import Store

MASK = "(not sent)"
_LONGEST = 8  # words of a name or parts of a code
_PIECE = re.compile(r"[^\W_]+")
# Days, moments, checksums and versions of a program hold numbers that are nobody's.
_NOBODYS = re.compile(
    r"\d{4}-\d\d(?:-\d\d)?(?:[T ]\d\d:\d\d(?::\d\d(?:\.\d+)?)?(?:[+-]\d\d:\d\d|Z)?)?|\b[0-9a-f]{12,64}\b"
    r"|\b(?:run|split|job|test) \d+",
    re.I,
)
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
        self, store: Store, columns: dict[str, set[str]], said: set[str], words: Callable, kept: dict
    ):
        """`columns`: for each table those that name people. `said`: the words of the assistant. `words`: those of the
        program. `kept`: what an earlier call found out about the same tables."""
        self.store, self.columns, self.said, self.words, self.kept = store, columns, said, words, kept
        self.names = {c for found in columns.values() for c in found}
        self.found = 0
        self._own: set[str] | None = None

    def _values(self) -> list[pl.Series]:
        """Everybody in the columns that name people, written as a text says them."""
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
                    found = lf.select(one.cast(pl.String).str.strip_chars().unique().alias("who"))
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
            wanted.update(text[a:b] for a, b in _spans(text))
        wanted = {w for w in wanted if _is_somebody(w)}
        if not wanted:
            return set()
        asked, there = pl.Series("who", sorted(wanted), dtype=pl.String), set()
        for values in self._values():
            there.update(asked.filter(asked.is_in(values.implode())))
        return {w for w in there - self._of_nobody() if not {*re.findall(r"\w+", w.lower())} <= self.said}

    def clean(self, node: Any) -> Any:
        """The answer with a mask in place of everybody."""
        if not self.names:
            return node
        who = self._who(_texts(node))

        def walk(node: Any, key: str = "") -> Any:
            if isinstance(node, dict):
                about = any(isinstance(node.get(k), str) and node[k] in self.names for k in _COLUMN)
                out = {}
                for k, v in node.items():
                    if (
                        key not in _COUNTED
                        and (str(k) in self.names or (about and k in _VALUES and v not in self.names))
                        and (isinstance(v, int | float) and not isinstance(v, bool))
                    ):
                        self.found += 1  # `emp_no: 1053`, whatever the number is
                        continue
                    name = self._mask(str(k), who) if isinstance(k, str) else k
                    if name != k:
                        continue
                    out[k] = walk(v, str(k))
                return out
            if isinstance(node, list | tuple):
                return [walk(v, key) for v in node]
            if not isinstance(node, str) or key in _NAMED:
                return node
            return self._mask(node, who)

        return walk(node)

    def _mask(self, text: str, who: set[str]) -> str:
        """The text without the names. The longest goes first, so that no family name stays behind."""
        if not who:
            return text
        out, end = [], 0
        for a, b in sorted(_spans(text), key=lambda at: (at[0], -at[1])):
            if a < end or (one := text[a:b]) not in who:
                continue
            if one.lower() in self.words() and (one.islower() or not _stands_apart(text, a, b)):
                continue  # "yes", or "Will" at the start of a sentence
            out += [text[end:a], MASK]
            end = b
            self.found += 1
        return "".join([*out, text[end:]])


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
