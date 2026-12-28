"""Whether enough people stand behind each number of an answer, looked up in the table while the call runs.

The code that makes an answer counts people itself, and `sent` says where. This is the second look, for code that counts
one thing and says another. It reads the answer from outside to inside. A line about a group, such as `ward` = N or a
label N of the column that was asked for, is about the people of that group. A number about a column is about the people
with a value in it. And a quantile is the value of a person, unless enough people lie on both sides of it.
"""

from __future__ import annotations

import datetime
import re
from collections.abc import Callable, Iterable
from typing import Any, NamedTuple

import polars as pl

from . import codes, counted
from . import data as tables
from .explore import _key, filtered, period_name, with_parts
from .portable import PipelineError

# The names under which an answer says which column a line is about, and which group.
OF_COLUMN = ("column", "input", "feature", "term", "name", "across", "value")
OF_GROUP = ("group", "label", "name", "place", "segment", "value", "term", "first", "second", "series")
QUANTILES = {"median", "middle", "middle_before", "q1", "q3", "quartiles", "quantiles"}
_ABOUT = ("value", "column", "up", "across", "outcome")  # settings that name the column a quantile is of
_MEASURED = {*_ABOUT, "columns", "features", "factors"} - {"across"}
_BY = ("by", "split", "group", "segments", "within", "colour", "panels", "across", "visit", "arm")
MANY = 100_000
_AMOUNT = r"(-?\d[\d.]*(?:e[+-]?\d+)?)"
_FILLS = re.compile(rf"(filled with|limited to) {_AMOUNT}(?: to {_AMOUNT})?")


class Place(NamedTuple):
    """What a part of an answer is about."""

    labels: tuple[tuple[str, str], ...] = ()  # keys such as `signup:month`, and the label of each
    column: str | None = None
    unread: bool = False  # it has a label, and nobody can tell which group that is


class Behind:
    """The people behind the numbers of one call."""

    def __init__(
        self,
        judge: Any,
        table: str,
        asked: dict,
        more: Iterable[str] = (),
        known: Callable[[str], bool] = lambda text: True,
    ):
        self.known = known  # whether every word of a text belongs to the program or is a name
        self.store, self.table, self.asked = judge.store, table, asked
        self.least, self.people = judge.smallest, judge.about(table)["people"]
        self.lf = _rows(judge.store, table, asked.get("where") if asked.get("table") == table else None)
        self.schema = self.lf.collect_schema()
        self.coded = codes.codes_of(judge.store, table)
        noted = [b for one in counted.COUNTS.get() or () if one["table"] == table for b in one["by"]]
        asked_by = [k for b in _BY for k in _strings(asked.get(b)) if self._is_key(k)]
        self.keys = list(dict.fromkeys([*asked_by, *(b for b in noted if self._is_key(b))]))
        self.measured = {w for k, v in asked.items() if k in _MEASURED for w in _strings(v)} - {*self.keys}
        self.thin = counted.thin(judge.store, table, self.lf)
        for other in more:
            self.thin |= counted.thin(judge.store, other, _rows(judge.store, other))
        self.about = next((c for k in _ABOUT for c in _strings(asked.get(k)) if c in self.schema), None)
        self._groups: dict[tuple, dict[tuple[str, ...], int]] = {}
        self._values: dict[str, dict[str, list]] = {}
        self._read: dict[str, bool] = {}
        names = sorted(self.thin, key=len, reverse=True)
        self._says_thin = (
            re.compile(rf"(?<!\w)(?:{'|'.join(map(re.escape, names))})(?!\w)") if names else None
        )

    def _is_key(self, item: Any) -> bool:
        return isinstance(item, str) and (item in self.schema or item.rpartition(":")[0] in self.schema)

    # ---- what the table says

    def _by(self, keys: Iterable[str]) -> tuple[pl.LazyFrame, list[pl.Expr]]:
        """The rows, with names in place of codes, and what to group them by."""
        lf = with_parts(codes.named(self.lf, self.coded, list(keys)), list(keys))
        schema = lf.collect_schema()
        return lf, [_key(k, schema)[1] for k in keys]

    def _known_as(self, key: str) -> dict[str, list]:
        """The values of a key by the words in which an answer can say them."""
        if key not in self._values:
            out: dict[str, list] = {}
            try:
                lf, (by,) = self._by([key])
                found = lf.select(by.unique().alias("v")).head(MANY).collect()["v"]
                for value in found:
                    for way in _ways(key, value):
                        out.setdefault(way, []).append(value)
                if key in self.coded:  # an answer can say the code or its name
                    both = pl.concat(
                        [self.lf.select(code=key), lf.select(name=by)], how="horizontal"
                    ).unique()
                    for code, value in both.head(MANY).collect().iter_rows():
                        for way in _ways(key, code):
                            out.setdefault(way, [value])
            except (PipelineError, pl.exceptions.PolarsError):
                pass
            self._values[key] = out
        return self._values[key]

    def size(self, labels: tuple[tuple[str, str], ...], column: str | None) -> int | None:
        """How many people are in a group, with a value in the column. None: the table has no such group."""
        labels = tuple(sorted(dict(labels).items()))
        keys = tuple(k for k, _ in labels)
        column = column if column in self.schema and column not in keys else None
        if (keys, column) not in self._groups:
            lf, by = self._by(keys)
            known = pl.col(column).is_not_null() if column else None
            sizes = lf.group_by(one.alias(f"key {i}") for i, one in enumerate(by)).agg(
                n=counted.size(self.people, known)
            )
            found: dict[tuple[str, ...], int] = {}
            for *line, n in sizes.head(MANY).collect(engine="streaming").iter_rows():
                words = tuple(_ways(k, v)[0] for k, v in zip(keys, line, strict=True))
                found[words] = n
            self._groups[keys, column] = found
        found = self._groups[keys, column]
        sizes = [found.get(tuple(line)) for line in self._lines(labels)]
        return min((n for n in sizes if n is not None), default=None)

    def _lines(self, labels: tuple[tuple[str, str], ...]) -> list[list[str]]:
        lines: list[list[str]] = [[]]
        for key, said in labels:
            firsts = {_ways(key, v)[0] for v in self._known_as(key).get(said, [])}
            lines = [[*line, first] for line in lines for first in firsts]
        return lines

    def _between(self, place: Place, column: str, numbers: list[float]) -> bool:
        """Whether enough people lie on both sides of these quantiles of a column."""
        if column not in self.schema or not (
            self.schema[column].is_numeric() or self.schema[column].is_temporal()
        ):
            return True
        lf, by = self._by([k for k, _ in place.labels])
        for one, (key, said) in zip(by, place.labels, strict=True):
            lf = lf.filter(one.is_in(self._known_as(key).get(said, []), nulls_equal=True))
        return all(counted.on_both_sides(self.store, self.table, lf, column, [(None, n) for n in numbers]))

    # ---- what an answer says

    def _place(self, node: dict, outer: Place) -> Place:
        labels, column, unread = dict(outer.labels), outer.column, outer.unread
        for k in OF_COLUMN:
            if isinstance(said := node.get(k), str) and (found := self._column_in(said)):
                column = found
                break
        for k, said in node.items():
            if not self._is_key(k) or k in self.measured or not isinstance(said, str | bool | int):
                continue
            if (word := _ways(k, said)[0]) in self._known_as(k):
                labels[k] = word
        for k in OF_GROUP:
            said = node.get(k)
            if not isinstance(said, str | bool | int):
                continue
            before = dict(labels)
            for word in _ways("", said):
                key, _, label = word.rpartition(" = ")
                if key and self._is_key(key) and label in self._known_as(key):
                    labels[key] = label
                elif own := [c for c in self.keys if c not in labels and word in self._known_as(c)]:
                    labels[own[0]] = word
                    break
            if (
                labels == before
                and isinstance(said, str)
                and said != column
                and not self._is_read(said, labels)
            ):
                unread = True
        return Place(tuple(labels.items()), column, unread)

    def _is_read(self, said: str, labels: dict[str, str]) -> bool:
        """Whether a text that is no label by itself is about enough people: it names groups that have enough, or it
        is a name of the program, such as that of a test. "Rare ward" for `rare-ward` is neither."""
        if said in self.schema or said in self.keys or said in labels.values():
            return True
        if said not in self._read:
            self._read[said] = self._names_enough(said)
        return self._read[said]

    def _names_enough(self, said: str) -> bool:
        text, named = said.lower(), []
        for key in self.keys:
            for word in self._known_as(key):
                small = word.lower()
                if small and small in text and re.search(rf"(?<![\w.]){re.escape(small)}(?![\w])", text):
                    named.append((key, word))
        if named:
            sizes = [self.size((one,), None) for one in named]
            return all(n is None or n == 0 or n >= self.least for n in sizes)
        if re.search(r"\d", text) and any(self._is_amount(k) for k in self.keys):
            return False
        return self.known(said)

    def _is_amount(self, key: str) -> bool:
        kind = self.schema.get(key) or self.schema.get(key.rpartition(":")[0])
        return kind is not None and (kind.is_numeric() or kind.is_temporal())

    def _column_in(self, said: str) -> str | None:
        if said in self.schema:
            return said
        found = self._says_thin.match(said) if self._says_thin else None  # such as "rare_lab (missing)"
        return found[0] if found else None

    def is_fine(self, place: Place) -> bool:
        if place.unread or place.column in self.thin:
            return False
        if not place.labels:
            return True
        size = self.size(place.labels, None)
        if size is not None and 0 < size < self.least:
            return False
        value = place.column or self.about
        if value is None or value in dict(place.labels):
            return True
        size = self.size(place.labels, value)
        return size is None or not 0 < size < self.least

    def check(self, node: Any, counts: Callable[[tuple[str, ...]], bool]) -> tuple[Any, int]:
        """The answer without the numbers of a few people, and how many parts are gone. `counts` says for the keys that
        lead to a number whether it needs people behind it."""
        gone, held = object(), 0

        def drop() -> Any:
            nonlocal held
            held += 1
            return gone

        def beside(node: dict, path: tuple[str, ...], place: Place) -> dict:
            """Labels in one list and their numbers in another."""
            nonlocal held
            for name, texts in node.items():
                if not self.keys or not isinstance(texts, list) or len(texts) < 2:
                    continue
                own = next((c for c in self.keys if any(str(t) in self._known_as(c) for t in texts)), None)
                others = [
                    k
                    for k, v in node.items()
                    if k != name and isinstance(v, list) and len(v) == len(texts) and counts((*path, str(k)))
                ]
                if own is None or not others or not all(isinstance(t, str | bool | int) for t in texts):
                    continue
                fine = [self.is_fine(self._place({"label": t}, place)) for t in texts]
                if not all(fine):
                    held += fine.count(False)
                    cut = {k: [v for v, ok in zip(node[k], fine, strict=True) if ok] for k in (name, *others)}
                    return {**node, **cut}
            return node

        def walk(node: Any, path: tuple[str, ...], place: Place) -> Any:
            nonlocal held
            if isinstance(node, dict):
                node = beside(node, path, place)
                before, place = held, self._place(node, place)
                fine = self.is_fine(place)
                kept = {}
                for k, v in node.items():
                    here, name = place, str(k)
                    if name in self.schema and name not in self.keys:
                        here = place._replace(column=name)
                    elif own := [c for c in self.keys if name in self._known_as(c)]:  # a line under its label
                        here = place._replace(labels=(*place.labels, (own[0], name)))
                    ok = fine if here is place else self.is_fine(here)
                    if not ok and _has_number(v) and counts((*path, name)):
                        drop()
                    elif name == "did" and isinstance(v, str):
                        kept[k] = self._without_quantiles(here, v)
                        held += kept[k] != v
                    elif self._is_quantile(name) and counts((*path, name)):
                        if isinstance(v, dict):
                            kept[k] = {q: at for q, at in v.items() if self._quantile(here, at)}
                            held += len(kept[k]) < len(v)
                        elif self._quantile(here, v):
                            kept[k] = v
                        else:
                            drop()
                    elif (new := walk(v, (*path, name), here)) is not gone:
                        kept[k] = new
                if held > before:
                    for k in ("sentence", "doubt"):
                        if isinstance(kept.get(k), str) and re.search(r"\d", kept[k]):
                            del kept[k]
                return kept
            if isinstance(node, list | tuple):
                return [v for v in (walk(one, path, place) for one in node) if v is not gone]
            if isinstance(node, str) and self._says_thin and re.search(r"\d", node) and counts(path):
                return drop() if self._says_thin.search(node) else node
            return node

        found = walk(node, (), Place())
        return ({} if found is gone else found), held

    def _without_quantiles(self, place: Place, did: str) -> str:
        """What the preparation did to a column. It fills blanks with the middle value, and limits it to two others."""

        def fills(found: re.Match) -> str:
            fine = self._quantile(place, [float(n) for n in found.groups()[1:] if n])
            return found[0] if fine else f"{found[1]} a value that is not sent"

        return _FILLS.sub(fills, did)

    def _is_quantile(self, name: str) -> bool:
        if name in QUANTILES or name.startswith("median of "):
            return True
        return self.asked.get("summary") == "median" and name in ("overall", "value", "before", "change")

    def _quantile(self, place: Place, said: Any) -> bool:
        numbers = list(_numbers(said))
        column = place.column or self.about
        if not numbers or column is None or column in dict(place.labels):
            return True
        return self._between(place, column, numbers)


def _ways(key: str, value: Any) -> list[str]:
    """How an answer can write a label, first the usual way: 3.0 also as 3, the first day of a month as Sep 2024."""
    if value is None:
        return ["blank", "(missing)", "None"]
    if isinstance(value, bool):
        return ["yes", "true", "True"] if value else ["no", "false", "False"]
    out = [str(value).removesuffix(".0"), str(value)]
    if isinstance(value, datetime.date):
        out.append(period_name(value, key.rpartition(":")[2]))
    return out


def _rows(store: Any, table: str, where: str | None = None) -> pl.LazyFrame:
    return filtered(store, table, where)[0] if where else tables.scoped_scan(store, table)[0]


def _has_number(node: Any) -> bool:
    if isinstance(node, str):
        return bool(re.search(r"\d", node))
    if isinstance(node, dict):
        return any(map(_has_number, node.values()))
    if isinstance(node, list | tuple):
        return any(map(_has_number, node))
    return isinstance(node, int | float) and not isinstance(node, bool)


def _numbers(node: Any) -> Iterable[float]:
    if isinstance(node, dict | list | tuple):
        for one in node.values() if isinstance(node, dict) else node:
            yield from _numbers(one)
    elif isinstance(node, int | float) and not isinstance(node, bool):
        yield float(node)


def _strings(node: Any) -> Iterable[str]:
    if isinstance(node, str):
        yield node
    elif isinstance(node, dict):
        for value in node.values():
            yield from _strings(value)
    elif isinstance(node, list | tuple):
        for value in node:
            yield from _strings(value)
