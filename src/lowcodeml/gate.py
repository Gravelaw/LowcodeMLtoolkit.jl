"""What an AI assistant may receive: every answer of the MCP server passes here on its way out.

What an assistant reads goes to the company behind its language model. So a project sends "results only" until a person
says otherwise: no rows, no names of people, no free text, and no number about fewer than a handful of rows or people.

The words of an answer are checked, not only its shape. A word gets out if it belongs to the program, if a person or the
assistant itself gave it as a name, or if it is a label that enough rows or people share. Everything else stays here. So
a new tool that forgets this file sends too little, never too much.
"""

from __future__ import annotations

import ast
import contextlib
import datetime
import functools
import itertools
import json
import re
import tomllib
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

import polars as pl
import tomli_w

from . import (
    answer_rules,
    behind,
    borders,
    by_place,
    codes,
    corrections,
    counted,
    dashboards,
    data,
    describe,
    doors,
    from_base,
    holds,
    library,
    net,
    past_rows,
    registry,
    reuse,
    rules,
    sent,
    store_files,
    testlog,
    training,
)
from . import portable as core
from .assistants import allowed, settings
from .explore import _key, filtered, period_name, with_parts
from .portable import ROW, ROW_REMOVING, PipelineError
from .project import ASSISTANT, Store
from .typed import command
from .words import listed

ALLOW = "A person can allow it in the project settings."
ROWS = f"Rows are not sent in this project. {ALLOW}"
WITHHELD = "(not sent)"
MANY = 5_000  # different labels of one column. More are no groups to compare


# ---- the words of the program


@functools.cache
def vocabulary() -> frozenset[str]:
    """Every word that the program can write by itself: those in its texts and names, but not in its comments."""
    words: set[str] = set()
    for file in Path(__file__).parent.glob("*.py"):
        tree = ast.parse(file.read_text("utf-8"))
        notes = {
            id(node.body[0].value)
            for node in ast.walk(tree)
            if isinstance(node, ast.Module | ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef)
            and node.body
            and isinstance(node.body[0], ast.Expr)
        }
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in notes:
                words.update(_words(node.value))
            elif isinstance(node, ast.arg):  # settings go by the names of arguments
                words.add(node.arg.lower())
    words.update(f"g{i}" for i in range(describe.MOST_GROUPS))  # the columns of an overview of groups
    # Months and days are written by the calendar of Python.
    words.update(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"])
    words.update(["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"])
    return frozenset(words)


def _words(text: str) -> list[str]:
    return re.findall(r"\w+", text.lower())


_MOMENT = re.compile(r"\b\d{4}-\d\d-\d\dT\d\d:\d\d(:\d\d(\.\d+)?)?([+-]\d\d:\d\d|Z)?")
_QUARTER = re.compile(r"\bQ[1-4] \d{4}\b")
_POWER = re.compile(r"\b\d+(\.\d+)?e[+-]?\d+\b", re.I)
_HEX = re.compile(r"[0-9a-f]{12,64}")
_OF_PROGRAM = {  # keys whose value may be a checksum
    *("made_from", "made_of", "split", "id", "job", "sha256", "checksum", "input_sha256", "contract_sha256"),
}
# Under these keys stands a name of the program, also if a label in some column is spelled the same.
_FIXED = {
    *("type", "types", "kind", "state", "model", "task", "strategy", "metric", "roles", "column", "method"),
    *("table", "how", "action", "gate", "op", "status", "scale", "every", "shows", "actual", "requested"),
}


# ---- what the tables hold


class Judge:
    """What is known about the columns of a project: which labels many share, which columns are closed."""

    def __init__(self, store: Store, said: Iterable[str] = (), kept: dict | None = None):
        self.store, self.said = store, set(said)
        self._before = {} if kept is None else kept  # what an earlier call found out about the same tables
        self.rules = settings(store)
        self.smallest = self.rules["smallest"]
        self.tables = store.manifest()["tables"]
        self.closed = counted.closed(store)
        if self.rules["send"] != "rows":  # a column for each person, before somebody said so
            self.closed = self.closed.union(*(counted.columns_of_people(store, t) for t in self.tables))
        # What each table calls the columns of which an assistant hears only the place.
        self.places = counted.by_place(store)
        self.unsure = {t for t in self.tables if counted.is_unsure(store, t)}
        self._kept: dict[str, dict] = {}
        self.of_labels: set[str] = set()  # names that the app made out of a label that is not sent
        if self.rules["send"] != "rows":
            self.of_labels = self._named_by_labels()
            self.closed = self.closed | self.of_labels

    def _named_by_labels(self) -> set[str]:
        """The names of columns, in any table and before or after a step, that say a label which may not be sent, such as
        ever_Quillmab_drug. A name that a person wrote stays, whatever it says."""
        said: set[str] = set()  # the part with the label
        found: set[str] = set()
        named: set[str] = set()
        for table, entry in self.tables.items():
            meta, steps = data.table_meta(self.store, table), entry["steps"]
            now = {*data.table_types(self.store, table), *data.derived_columns(self.store, table)}
            named |= now
            for number in range(len(steps) + 1):
                named.update(core.names_after(steps[:number], meta["types"]).values())
            source = meta["source"]
            inputs, made = source.get("inputs") or {}, source.get("made") or {}
            if ((meta.get("options") or {}).get("reshape") or {}).get("way") in ("columns", "swap"):
                before = set().union(*(data.table_types(self.store, t) for t in inputs if t in self.tables))
                found |= now - self.columns(table) - before
            elif not made and any(
                t not in self.tables for t in inputs
            ):  # nobody can look the labels up any more
                found |= {c for c in now if _OF_A_LABEL.match(c)}
            for column, one in made.items():
                for how in one["how"]:
                    measure, _, label = str(how).partition("=")
                    if measure not in _BY_LABEL or not label:
                        continue
                    part = past_rows.name_of("", how, {}).strip("_")
                    if _has_part(one.get("called", column), part) and not self._may_say(one["from"], label):
                        said.add(part)
        return found | {c for c in named if any(_has_part(c, part) for part in {*said, *found})}

    def _may_say(self, source: list, label: str) -> bool:
        """Whether enough people share a label of a column that a summary was made from."""
        for table, column in source:
            if table not in self.tables or column not in data.table_types(self.store, table):
                return False
            about = self.about(table)
            if column in about["hidden"]:
                return False
            if label in about["shared"] or label.lower() in about["shared"] & {"yes", "no", "true", "false"}:
                continue
            lf, _ = data.scoped_scan(self.store, table)
            schema = lf.collect_schema()
            if column not in schema or not schema[column].is_numeric() or not _PLAIN_NUMBER.fullmatch(label):
                return False
            rows = lf.filter(pl.col(column) == float(label))
            if rows.select(self.size(table)).collect(engine="streaming").item() < self.smallest:
                return False
        return bool(source)

    def without_labels(self, shut: set[str]) -> Callable[[str], str]:
        """Takes the labels of open columns that have a closed name in them out of a text: `Low income` is none."""
        has = "|".join(rf"\b{re.escape(c)}\b" for c in sorted(shut) if re.fullmatch(r"\w.*\w|\w", c, re.S))
        state = json.dumps([self.tables, self.rules, sorted(shut)], sort_keys=True, default=str)
        labels: set[str] = set()
        for table in self.tables if has else ():
            if (key := ("with_closed", table, state)) not in self._before:
                self._before[key] = self._labels_with(table, has, shut)
            labels |= self._before[key]
        labels -= shut
        if not labels:
            return lambda text: text
        every = "|".join(map(re.escape, sorted(labels, key=len, reverse=True)))
        found = re.compile(rf"(?<!\w)(?:{every})(?!\w)")
        return lambda text: found.sub(" ", text)

    def _labels_with(self, table: str, has: str, shut: set[str]) -> set[str]:
        lf, _ = data.scoped_scan(self.store, table)
        schema = lf.collect_schema()
        out: set[str] = set()
        for column, said in codes.codes_of(self.store, table).items():
            if column not in shut:
                out.update(t for t in _strings(said) if re.search(has, t))
        for column in schema:
            if (
                column in shut
                or column == ROW
                or not isinstance(schema[column], pl.String | pl.Categorical | pl.Enum)
            ):
                continue
            values = lf.select(pl.col(column).cast(pl.String)).filter(pl.col(column).str.contains(has))
            out.update(values.unique().head(MANY).collect(engine="streaming").to_series().to_list())
        return out

    def people(self, table: str) -> list[str]:
        """The columns that people are counted by."""
        schema = data.scoped_scan(self.store, table)[0].collect_schema()
        return [c for c in counted.people(self.store, table) if c in schema]

    def size(self, table: str) -> pl.Expr:
        """How many different people there are, or rows where nobody says who they are about."""
        return counted.size(self.about(table)["people"])

    def about(self, table: str) -> dict:
        """The labels of a table that may be sent, those too rare to be sent, and the columns without labels to send."""
        if table in self._kept:
            return self._kept[table]
        state = json.dumps([self.tables, self.rules], sort_keys=True, default=str)
        if (table, state) in self._before:
            return self._kept.setdefault(table, self._before[table, state])
        roles, types = self.tables[table]["roles"], data.table_types(self.store, table)
        people = self.people(table)
        lf, _ = data.scoped_scan(self.store, table)
        schema = lf.collect_schema()
        things = counted.things(self.store, table)
        hidden = {c for c, r in roles.items() if r in ("id", "group")} | counted.who(self.store, table)
        hidden = (
            hidden | {*people} | {c for c, t in types.items() if t in core.TEXT_TYPES}
        ) - things | self.closed
        shared: set[str] = set()
        rare: set[str] = set()
        if table in self.unsure:
            hidden |= set(types)
        size = counted.size(people)
        coded = codes.codes_of(self.store, table)
        for column, kind in types.items():
            said = coded.get(column)
            named = kind in core.GROUP_TYPES or column in things
            if column in hidden or column not in schema or not (named or said):
                continue
            counts = lf.group_by(column).agg(n=size).filter(pl.col(column).is_not_null())
            counts = counts.sort("n", descending=True).head(MANY + 1).collect(engine="streaming")
            if counts.height > MANY:
                hidden.add(column)
                continue
            for value, n in counts.iter_rows():
                forms = _forms(value) if named else ()
                if said and value is not None and (name := codes.name_of(said, value)) != _text(value):
                    forms = (*forms, name)
                (shared if n >= self.smallest else rare).update(forms)
        # The labels that a formula made. Only the rare ones: a formula can also copy free text.
        for column in set(schema) & set(data.derived_columns(self.store, table)) - set(types) - self.closed:
            if schema[column] in (pl.String, pl.Boolean):
                counts = lf.group_by(column).agg(n=size).filter(pl.col("n") < self.smallest)
                for value, _ in counts.head(MANY).collect(engine="streaming").iter_rows():
                    rare.update(_forms(value) if value is not None else ())
        # Names of people made of ordinary words, such as Rose Field, read like the program's own.
        for column in people:
            if schema[column] == pl.String:
                names = lf.select(pl.col(column).unique()).head(100_000).collect(engine="streaming")
                rare.update(n for (n,) in names.iter_rows() if n and _all_known(n, ()))
        # A table that a query made could repeat a rare label until it looks common.
        meta = data.table_meta(self.store, table)
        inputs = meta["source"].get("inputs") or {}
        if inputs and table not in inputs and meta["id"] not in counted.allowed(self.store):
            first = [self.about(t) for t in inputs if t in self.tables]
            known = set().union(*(f["shared"] for f in first)) if first else set()
            unknown = {s for s in shared if s not in known and (re.search(r"\d", s) or not _all_known(s, ()))}
            shared, rare = shared - unknown, rare | unknown
        found = {"shared": shared - rare, "rare": rare, "hidden": hidden, "people": people, "types": types}
        self._kept[table] = found
        if len(self._before) > 200:
            self._before.clear()
        self._before[table, state] = found
        return found

    def few(self, table: str, where: str | None = None) -> str | None:
        """Refuse numbers about fewer rows, or people, than the smallest group."""
        people = self.about(table)["people"]
        lf, _ = filtered(self.store, table, where)
        count = lf.select(self.size(table)).collect(engine="streaming").item()
        if count >= self.smallest:
            counted.note(table)
            return None
        told = [p for p in people if p not in self.closed]
        unit = f"different {told[0]}" if told else "people" if people else "rows"
        return f"fewer than {self.smallest} {unit}"

    def blanks(self, table: str, where: str | None = None) -> tuple[int, dict[str, int]]:
        """How many rows there are, and those without a value, for the columns that only a few people left blank."""
        state = json.dumps(
            [self.tables, self.rules, self.store.manifest().get("active_split")], sort_keys=True, default=str
        )
        if (key := ("blanks", table, where, state)) not in self._before:
            lf, people = filtered(self.store, table, where)[0], self.people(table)
            schema = lf.collect_schema()
            gone = {c: counted.there(c, schema).not_() for c in schema if c != ROW}
            size = [
                counted.size([p for p in people if p != c], g).alias(f"{i} people")
                for i, (c, g) in enumerate(gone.items())
            ]
            rows = [g.sum().alias(f"{i} rows") for i, g in enumerate(gone.values())]
            found = (
                lf.select(pl.len().alias("all"), *size, *rows).collect(engine="streaming").row(0, named=True)
            )
            self._before[key] = (
                found["all"],
                {
                    c: found[f"{i} rows"]
                    for i, c in enumerate(gone)
                    if found[f"{i} rows"] and found[f"{i} people"] < self.smallest
                },
            )
        return self._before[key]

    def groups(
        self, table: str, keys: list[str], where: str | None = None, but: str | None = None
    ) -> set[tuple]:
        """The groups, by the words of their labels, that hold fewer rows or people than the smallest group."""
        lf, _ = filtered(self.store, table, where, names=list(keys))  # an answer says the names of codes
        lf = with_parts(lf, keys)
        schema = lf.collect_schema()
        items = [_key(k, schema)[1].alias(f"key {i}") for i, k in enumerate(keys)]
        if but and but in schema:
            lf = lf.filter(pl.col(but).is_not_null())
        size = self.size(table)
        found = lf.group_by(items).agg(n=size).filter(pl.col("n") < self.smallest).head(100_000)
        return {tuple(_text(v) for v in row[:-1]) for row in found.collect(engine="streaming").iter_rows()}

    def columns(self, table: str) -> set[str]:
        """The names of columns that somebody chose. SQL can turn the values of a column into names of columns."""
        meta, entry = data.table_meta(self.store, table), self.tables[table]
        found = set(data.table_types(self.store, table))
        inputs = [t for t in meta["source"].get("inputs") or {} if t in self.tables and t != table]
        if not meta["source"].get("inputs"):
            sql = (meta.get("options") or {}).get("sql") or ""  # a query on a file with a database in it
            if not re.search(r"\bpivot|\bquery(_table)?\s*\(", sql, re.I):
                return found
        before = set().union(*(self.columns(t) for t in inputs))
        written = json.dumps([meta.get("options"), entry["steps"]], ensure_ascii=False)
        found = {c for c in found if c in before or json.dumps(c, ensure_ascii=False)[1:-1] in written}
        whose = {t: counted.people(self.store, t, unknown=True) for t in inputs}
        shape = (meta.get("options") or {}).get("reshape") or {}
        if shape.get("way") in ("columns", "swap") and (
            self.unsure.intersection(inputs)
            or any(
                shape.get("names") in {*columns, *counted.who(self.store, t)} for t, columns in whose.items()
            )
        ):
            return found & before  # a column per person, such as points_Anna Smit, or nobody knows of what
        if new := found - before:  # somebody can also write a name into SQL
            said = {one for t, columns in whose.items() for one in self._texts(t, columns)}
            found -= {c for c in new if any(_says(c.replace("_", " "), one) for one in said)}
        if not shape:
            return found
        # A column per value has its label in the name, such as income_Oslo. Of a rare label it stays here.
        rare = {r for t in inputs for r in self.about(t)["rare"]}
        return {
            c
            for c in found
            if c in before or not any(r and _says(c.replace("_", " "), r.replace("_", " ")) for r in rare)
        }

    def _texts(self, table: str, columns: Iterable[str]) -> set[str]:
        """The names and codes of people in these columns, as a name of a column could say them."""
        lf, out = data.scoped_scan(self.store, table)[0], set()
        for column in columns:
            kind = lf.collect_schema().get(column)
            if kind == pl.String or (kind is not None and kind.is_integer()):
                found = lf.select(pl.col(column).drop_nulls().unique().cast(pl.String)).head(behind.MANY)
                found, fewest = found.collect()[column], 3 if kind == pl.String else 4
                out |= {one.replace("_", " ") for one in found if len(one) >= fewest}
        return out

    def names(self) -> set[str]:
        """Names that a person or the program gave: of tables, columns, files, runs, models and charts."""
        store = self.store
        names = {*self.tables, store.path.name, *self.store.path.parts}
        for table, entry in self.tables.items():
            names.update(self.columns(table))
            names.add(str(data.table_meta(store, table)["source"].get("name") or ""))
            names.update(s["name"] for s in entry["steps"] if s.get("op") == "derive" and s.get("name"))
        names.update(question["name"] for question in testlog.test_questions(store))
        for run in training.list_runs(store):
            names.update((run["id"], run["label"]))
        for model in registry.list_models(store):
            names.add(model["name"])
        for folder, keys in (("charts.json", ("name",)), ("metrics.json", ("name",))):
            names.update(_named(store.path / folder, keys))
        for folder in ("dashboards", "networks"):
            for file in (store.path / folder).rglob("*.json") if (store.path / folder).is_dir() else ():
                names.add(file.parent.name if folder == "networks" else file.stem)
                names.update(_named(file, ("name",)))
        for one in borders.borders(store):
            names.update((one["name"], one["file"], *one["names"]))
        for one in library.saved():  # kept for all projects
            names.update((one["name"], *one.get("columns", ())))
        return {n for n in names if n}.difference(self.closed, *self.places.values())


def _named(file: Path, keys: tuple[str, ...]) -> set[str]:
    """Values under these keys in a file of the project."""
    try:
        found = json.loads(file.read_text("utf-8"))
    except (OSError, ValueError):
        return set()
    out: set[str] = set()

    def look(node: Any, depth: int = 0) -> None:
        if isinstance(node, dict):
            out.update(str(node[k]) for k in keys if isinstance(node.get(k), str))
        if depth < 3 and isinstance(node, dict | list):
            for one in node.values() if isinstance(node, dict) else node:
                look(one, depth + 1)

    look(found)
    return out


def _text(value: Any) -> str:
    return next(iter(_forms(value)), "")


def _forms(value: Any) -> tuple[str, ...]:
    if isinstance(value, bool):
        return ("yes", "true") if value else ("no", "false")
    return (str(value),) if value is not None else ("blank",)


def _all_known(text: str, more: Iterable[str]) -> bool:
    known = vocabulary()
    return all(w.isdigit() or w in known or w in more for w in _words(text))


# ---- what each tool gives

# What an assistant can still do with a table of which nobody knows how many people are behind it. None of these
# answers holds more than names of columns and numbers of rows.
SHAPE_ONLY = {
    *("query", "save_query", "describe_project", "profile_table", "disk_space", "free_disk_space"),
    *(
        "remove_table",
        "set_columns",
        "rename_columns",
        "change_from_base",
        "set_table_steps",
        "save_combine",
        "save_reshape",
        "save_unmatched",
    ),
    *("list_pipelines", "make_pipeline", "refresh_pipeline"),
}

# Under these keys stands what the numbers beside them are about.
_NAMED_BY = (
    "name",
    "value",
    "group",
    "label",
    "term",
    "place",
    "segment",
    "first",
    "second",
    "column",
    "feature",
)
_NAMED_BY += ("key", "measure", "measured", "item", "title", "what", "x", "y")
LABELS = ("name", "value", "group", "label", "term", "place", "segment", "first", "second", "column")
COUNTS = ("rows", "n", "count", "total")
_OF_ONE = ("value", "column", "outcome", "first", "second", "time", "event")  # settings that hold one column
# Settings of a fix that name columns or a way of working, and answers under which a formula stands.
_OF_STEP = {
    *("op", "column", "columns", "name", "names", "how", "within", "order", "case", "saved", "keep"),
    *("match", "any_case", "type", "accents", "by", "take", "leave_out", "id", "in_file", "kind"),
}
# Tools whose answers hold nothing that somebody else typed: a proposal, or the code of what was just asked.
_OWN_ANSWER = {
    *("month_filters", "time_from_dates", "suggest_cleaning", "suggest_fills", "similar_spellings"),
    "split_column",
    *(
        "describe_groups",
        "compare_groups",
        "compare_visits",
        "compare_shares",
        "compare_ab",
        "compare_steps",
        "check_agreement",
        "survey_estimates",
        "time_trend",
        "relate_columns",
        "regression",
    ),
    *("survival_curves", "survival_table", "survival_factors"),
}
_WRITTEN = {"formula", "where", "filter", "code", "sql", "only_where", "when"}  # `when` of a rule
_TYPED = r"""'(?:[^'\\]|\\.)*'|"(?:[^"\\]|\\.)*"|(?<![\w.])\d\w*(?:\.\w+)*"""
_FILTERED = re.compile(r"(?<= rows, where ).*?(?=; groups of fewer than |$)", re.S)
_RULED = re.compile(r"(?<= of the rows where ).*?(?= get (?:the answer|at (?:least|most)|-?\d))", re.S)
_GONE_NOTE = re.compile(r"The note “.*?” stands at .*?, which is not in this chart\.", re.S)
_READING_STEPS = {"filter", "dedupe", "drop_missing", "rename"}
_GROUPING = ("by", "split", "group", "segments", "series", "within", "colour")
_SINGLE = {"examples", "examples_are", "preview", "top_rows", "first_row", "last_row"}
# What an error says about single rows of a table or a file.
_OF_ROWS = {"row", "rows", "value", "values", "cells", "line", "example", "examples"}
_DRAWN_NOW = {"chart", "value_spread", "read_dashboard"}
_BLANKS = {"missing", "blank", "blanks", "excluded"}  # how many rows have no value
_HIGHEST = re.compile(r" ?The highest bar, [^:;]*? has [\d,]+ rows?\.")  # as a person sees it, with both ends
_USED = re.compile(r"; ([\d,]+) rows used")
_OF_BLANKS = re.compile(
    r"(?<![\w.,])([\d,]*\d)(?: of [\d,]+ rows(?= (?:have|has|are|is|were))| rows(?= without a value| with a blank)"
    r"|(?= for result \d))|(?<=blank in )([\d,]*\d) of [\d,]+ rows"
)
_OF_REST = re.compile(r"(?<![\w.,])([\d,]*\d)(?: (?:of [\d,]+ )?rows\b| used(?=\)))")
_COUNTS_ROWS = re.compile(r"rows|missing|blank|used|left out")
_WITH_VALUE = {
    "rows",
    "count",
    "counts",
    "used",
    "n",
    "supplied",
    "complete",
    "looked_at",
}  # how many have one
# Tools that say in sentences what is special about a column.
_ABOUT_COLUMNS = {
    *("overview", "about_column", "relate_columns", "regression", "stands_out", "suggest_cleaning"),
    *("profile_table", "compare_tables", "look_at_new_file", "do_again", "describe_project"),
    *("chart", "value_spread", "averages", "grouped_bars", "describe_groups", "compare_groups", "try_row"),
}
# Settings that hold a column of which figures are made. A column that identifies people can only be counted.
_FIGURES_OF = {
    **dict.fromkeys(("chart",), ("up", "across", "colour", "panels")),
    **dict.fromkeys(("averages", "grouped_bars", "summarize", "time_pattern"), ("value",)),
    "compare_groups": ("value", "baseline"),
    "explain_change": ("value",),
    "value_spread": ("column",),
    **dict.fromkeys(("compare_visits", "compare_shares", "compare_ab", "compare_steps"), ("outcome",)),
    **dict.fromkeys(("survival_curves", "survival_table", "survival_factors"), ("time",)),
    "regression": ("outcome", "exposure"),
    "check_agreement": ("columns",),
    "survey_estimates": ("outcome", "weight"),
    "time_trend": ("value",),
}
# Answers with one entry for each column or input, and the key that names it.
_REPORTS = ("add_to_report", "read_report", "update_report", "save_report", "test_again")
_BY_COLUMN = {"try_row": "feature", "describe_groups": "name", **dict.fromkeys(_REPORTS, "name")}
# Values that belong to one row. Quantiles at 5% and 95% stand beside them and stay.
_ENDS = {
    *_SINGLE,
    *("min", "max", "low_end", "high_end", "points", "steps_drawn", "beyond"),
    *("shortest", "earliest", "latest", "row_numbers"),
}

# Tools that put a file into the project. What they did is said also while nobody has answered who the rows are about.
SAVES = {"import_file", "import_together", "refresh_table", "do_again", "copy_database_table"}

ROWS_OF: dict[str, str] = {
    "explain_prediction": "Why one row got its answer shows the values of that row.",
    "largest_errors": "The largest errors are single rows.",
    "backtest": "What happened in each period are values of single rows. get_run has the average error of each series.",
    "check_answer_rules": "Such a rule can be about a single person. A person can look on the Model page.",
    "suggest_names": "Names without a match are values of single rows. A person can compare them under Combine tables.",
}
# Tools whose answers hold names of files and projects, and nothing from a table.
PLAIN = {
    "list_projects",
    "list_files",
    "create_project",
    "practice_project",
    "plan_rows",  # it works with the numbers it is given, and reads no table
    "rename_project",
    "set_project_task",
    "cancel_job",
    "finish_job",
}


def refusal(what: str = "") -> PipelineError:
    return PipelineError(f"{what} {ROWS}".strip(), "not_sent")


class Gate:
    """One answer on its way out. `check` runs before the tool, `clean` after it."""

    def __init__(self, store: Store, said: set[str], kept: dict | None = None):
        self.said = said
        self.judge = Judge(store, said, kept)
        self.on = self.judge.rules["send"] != "rows"
        self.held = 0
        self._years: set[str] = set()  # the years that are groups of this answer
        self.masked = 0  # names of people that only the net found
        self._typed: dict[str, str] = {}  # formulas of a person, and how they are sent

    # ---- before

    def check(self, tool: str, asked: dict) -> None:
        """Refuse what cannot be answered without rows. The words of a refusal name no value."""
        given = asked
        tool, asked = self._meant(tool, asked)
        try:
            self._closed(asked)
        except PipelineError:
            if given is asked:
                raise
            # The assistant named a number, so the name would be news to it.
            raise PipelineError(f"There is no test {given['number']} in the log.", "missing") from None
        self._no_closed_outcome(tool, asked)
        if tool == "save_for_all_projects" and asked.get("table") in self.judge.tables:
            self._to_keep(asked)
        if tool == "use_saved_fixes":
            self._no_closed(self._saved_fixes(asked))
        if tool in OF_VALUES:
            for table in self._named_tables(asked):
                data.wait_for_yes(self.judge.store, table)
        if not self.on:
            return
        self._sure(tool, asked)
        self._no_figures(tool, asked)
        if tool == "change_from_base" and asked.get("table") in self.judge.tables:
            new = from_base.steps_for(asked["base"], asked["columns"], bool(asked.get("percent")))
            tool, asked = (
                "set_table_steps",
                {
                    "table": asked["table"],
                    "steps": [*self.judge.tables[asked["table"]]["steps"], *new],
                },
            )
        if tool == "set_table_steps":
            asked = {
                **asked,
                "steps": data.steps_meant(self.judge.store, asked.get("table"), asked.get("steps")),
            }
            self._steps(asked)
            self._marks(asked.get("table"), asked.get("steps"))
        if tool == "preview_table_step" and asked.get("table") in self.judge.tables:
            self._marks(asked["table"], [*self.judge.tables[asked["table"]]["steps"], asked.get("step")])
            self._no_codes(asked["table"], asked.get("step"))
        if tool == "use_saved_fixes" and asked.get("table") in self.judge.tables:
            self._saved_steps(asked)
        for table in (asked.get("original_tables") or {}).values() if tool in OF_VALUES else ():
            about_people = table in self.judge.tables and self.judge.about(table)["people"]
            if about_people and (few := self.judge.few(table)):
                raise PipelineError(f"No numbers about {few} are sent in this project. {ALLOW}", "not_sent")
        if tool == "time_from_dates" and not asked.get("until"):
            raise PipelineError(
                "Ask the user until when they know about the rows where it has not happened yet, and give that day, or "
                "the column with the day each row was last seen, as 'until'.",
                "until",
            )
        if tool in OF_SERIES:
            self._series(asked)
        if tool == "prepared_table" and asked.get("rows"):
            raise refusal("The first rows are values of single rows. Leave `rows` out to read the columns.")
        if tool in ROWS_OF or (
            tool == "try_row" and (asked.get("id") is not None or asked.get("row") is not None)
        ):
            raise refusal(ROWS_OF.get(tool, "A stored row cannot be the start."))
        for key in ("how", "summary"):
            if asked.get(key) in ("min", "max"):
                raise refusal("The lowest and the highest value belong to single rows. Ask for the median.")
        table = asked.get("table")
        if table not in self.judge.tables:
            if not asked.get("run"):
                return
            table = self._tables(asked)[0]
        about = self.judge.about(table)
        keys = [k for k in _GROUPING if (tool, k) != ("compare_tables", "by")]  # that one matches rows
        groups = [g for k in keys for g in _listed(asked.get(k))]
        groups += [asked["column"]] if tool in ("score_by_group", "column_effect") else []
        types = about["types"]
        for column in groups:
            bare = column if column in types else column.rpartition(":")[0]
            if bare in about["hidden"]:
                raise refusal(
                    f"Groups of '{bare}' would name single rows or people. "
                    f"{counted.way_out(self.judge.store, table, bare)}"
                )
        for column in _listed(asked.get("factors")):
            if self._is_mark(table, column, asked.get("where")):
                raise refusal(f"'{column}' marks fewer than {self.judge.smallest} rows or people.")
        if tool in OF_VALUES:
            after = asked.get("after")
            if _number(after):  # curves that begin at a moment, for the rows that got that far
                after = f"[{asked.get('time')}] > {after}"
            for where in dict.fromkeys([asked.get("where"), asked.get("before"), after]):
                if few := self.judge.few(table, where):
                    raise PipelineError(
                        f"No numbers about {few} are sent in this project. "
                        f"{counted.way_out(self.judge.store, table)}",
                        "not_sent",
                    )

    def _meant(self, tool: str, asked: dict) -> tuple[str, dict]:
        """A test that is done again has the rules of the tool that did it first."""
        if tool != "test_again":
            return tool, asked
        with contextlib.suppress(PipelineError):  # the tool itself says that there is no such test
            first = testlog.logged_test(self.judge.store, asked.get("number"))["asked"]
            return doors.ACTIONS[first["test"]], {k: v for k, v in first["settings"].items() if v is not None}
        return tool, asked

    def _sure(self, tool: str, asked: dict) -> None:
        """Refuse numbers about a table when nobody can tell how many people are behind it."""
        if tool in SHAPE_ONLY or tool in SAVES or not self.judge.unsure:
            return
        named = self._named_tables(asked)
        if not named and tool in doors.TOOLS and doors.TOOLS[tool][0] == "model":  # what is trained next
            with contextlib.suppress(PipelineError):
                named = [training.get_split(self.judge.store)["table"]]
        wrong = sorted(self.judge.unsure.intersection(named))
        if asks := self._asks(asked, wrong):
            raise PipelineError(counted.question(self.judge.store, asks), "not_sent")
        if wrong:
            before = [t for t in allowed(self.judge.store) if t not in wrong]  # the command replaces the list
            raise PipelineError(
                f"{listed(wrong)} was made in a way that does not show how many people are behind a number. "
                "Only its columns and its number of rows are sent. A person can allow it in the project "
                f"settings, or with: {command(self.judge.store, 'assistants', '--allow', *before, *wrong)}. Say that "
                "answers can then show values of one person.",
                "not_sent",
            )

    def _asks(self, asked: dict, tables: Iterable[str] | None = None) -> dict[str, dict[str, bool]]:
        """The tables behind a call of which a person has to say who their rows are about."""
        out: dict[str, dict[str, bool]] = {}
        for table in self._named_tables(asked) if tables is None else tables:
            out |= counted.waits(self.judge.store, table)
        return out

    def _no_figures(self, tool: str, asked: dict) -> None:
        """Refuse amounts of a column that identifies people: the lowest staff number is that of somebody."""
        if tool == "add_to_report" and isinstance(asked.get("arguments"), dict):
            tool, asked = str(asked.get("tool")), asked["arguments"]
        table = asked.get("table")
        if tool not in _FIGURES_OF or table not in self.judge.tables:
            return
        counts = "unique" in (asked.get("summary"), asked.get("how"))
        for key in _FIGURES_OF[tool]:
            for column in _listed(asked.get(key)):
                if column in self._people[table] and not (counts and key in ("up", "value")):
                    raise refusal(
                        f"'{column}' says who a row is about, so its values are not sent. Count them instead."
                    )

    def _no_codes(self, table: str, step: Any) -> None:
        """Refuse a look at what is worked out from a column that identifies people: `badge + 0` is a badge."""
        if not _is_step(step) or step["op"] != "derive":
            return
        for column in self._people[table]:
            if re.search(rf"(?<!\w){re.escape(column)}(?!\w)", str(step.get("formula"))):
                raise refusal(f"'{column}' says who a row is about, so nothing worked out from it is shown.")

    def _steps(self, asked: dict) -> None:
        """The columns that people are counted by keep their values."""
        table, steps = asked.get("table"), asked.get("steps")
        if table not in self.judge.tables or not isinstance(steps, list):
            return
        who, kept = counted.names_people(self.judge.store, table), self.judge.tables[table]["steps"]
        for step in steps:
            if not isinstance(step, dict) or step in kept or step.get("op") in _READING_STEPS:
                continue
            written = {*_listed(step.get("columns")), step.get("column"), step.get("name")}
            if touched := sorted(who & written):
                raise PipelineError(
                    f"People are counted by {touched[0]}, so an assistant cannot change its values. A person can do it "
                    "in the workbench.",
                    "not_sent",
                )

    def _saved_steps(self, asked: dict) -> None:
        """Saved fixes follow the same rules as steps that the assistant writes itself."""
        table, new = asked["table"], self._saved_fixes(asked)
        old = self.judge.tables[table]["steps"]
        if asked.get("instead"):
            name = reuse.found_name(str(asked.get("name")))
            old = [s for s in old if s.get("saved", {}).get("name") != name]
        self._steps({"table": table, "steps": [*old, *new]})
        self._marks(table, [*old, *new])

    def _saved_fixes(self, asked: dict) -> list[dict]:
        """The steps that saved fixes would be here. The tool itself says when there are none of that name."""
        try:
            found = library.get("fixes", str(asked.get("name")))
            return reuse.renamed(found["steps"], asked.get("columns") or {})
        except (PipelineError, TypeError):
            return []

    def _no_closed_outcome(self, tool: str, asked: dict) -> None:
        """Answers of a model are nearly the values that it learned, and its errors are the values themselves. So what is
        about a run, a model or a kept forecast towards a closed column is refused, and so is making one."""
        if not self._never:
            return
        if tool == "add_to_report" and isinstance(asked.get("arguments"), dict):
            tool, asked = str(asked.get("tool")), asked["arguments"]
        wrong = any(self._learned_closed(kind, one) for kind, one in _made_things(tool, asked))
        if tool in ("split_data", "name_outcomes"):
            wrong = wrong or self._towards_closed(str(asked.get("table")))
        elif tool in ("train_model", "preview_preparation"):
            with contextlib.suppress(PipelineError):  # the tool itself says that the split is missing
                split = training.get_split(self.judge.store)
                wrong = wrong or self._is_towards(split["table"], _answers_of(split, split.get("settings")))
        if wrong:
            raise PipelineError(
                "Its outcome, or its time, is a column that is closed to assistants. A person can do this in the workbench.",
                "closed",
            )

    @functools.cached_property
    def _never(self) -> set[str]:
        """What a person closed. `Judge.closed` has the columns that identify people as well."""
        return counted.closed(self.judge.store)

    def _is_towards(self, table: str | None, answers: set[str]) -> bool:
        shut = counted.once_called(self.judge.store, str(table), self._never)
        return bool(answers & shut or counted.spelled(answers, shut))

    def _towards_closed(self, table: str) -> bool:
        if table not in self.judge.tables:
            return False
        uses = {"target", "event"} | (
            {"time"} if self.judge.store.manifest()["task"] == "forecasting" else set()
        )
        return self._is_towards(table, {c for c, r in self.judge.tables[table]["roles"].items() if r in uses})

    def _learned_closed(self, kind: str, one: str) -> bool:
        if (kind, one) not in self._learned:
            self._learned[kind, one] = False  # also for one that does not exist: the tool says so
            with contextlib.suppress(PipelineError, OSError, KeyError, ValueError):
                self._learned[kind, one] = self._learned_from(kind, one)
        return self._learned[kind, one]

    @functools.cached_property
    def _learned(self) -> dict[tuple[str, str], bool]:
        return {}

    def _learned_from(self, kind: str, one: str) -> bool:
        store = self.judge.store
        if kind == "forecast":
            made = corrections.made_from(store, one)
            source = made["source"]
            if made.get("run") is not None and self._learned_closed("run", str(made["run"])):
                return True
            if made.get("model") and self._learned_closed("model", str(made["model"])):
                return True
            return self._is_towards(source, {made["target"], made["time"]})
        if kind == "run":
            run = training.get_run(store, one)
            table, spec = run["table"], run.get("spec") or {}
        else:
            folder = registry.resolve(store, one)
            table = json.loads((folder / "manifest.json").read_text("utf-8"))["lineage"].get("table")
            spec = json.loads((folder / "model.json").read_text("utf-8"))["spec"]
        return self._is_towards(table, _answers_of(spec, spec.get("split")))

    def _without_closed_tests(self, lines: list) -> list:
        """The list of tests without those with a closed column. A test keeps the names of its day."""
        kept = {e["number"]: e for e in testlog.entries(self.judge.store)}

        def told(line: Any) -> bool:
            test = kept.get(line.get("number")) if isinstance(line, dict) else None
            if test is None:
                return True
            shut = counted.once_called(self.judge.store, str(test["table"]), self._never)
            return not counted.spelled(_strings([test["variables"], test.get("asked")]), shut)

        return [line for line in lines if told(line)]

    def _to_keep(self, asked: dict) -> None:
        """What is saved for all projects can be read from the others, so nothing about a closed column goes there."""
        entry, which = self.judge.tables[asked["table"]], asked.get("which") or []
        steps = [s for n, s in enumerate(entry["steps"], 1) if not which or n in which]
        self._no_closed(steps if asked.get("kind") == "fixes" else entry.get("prep"))

    def _no_closed(self, content: Any) -> None:
        texts = list(_strings(content))
        if any(re.search(rf"(?<!\w){re.escape(c)}(?!\w)", t) for c in self.judge.closed for t in texts):
            raise PipelineError(
                "It uses a column that is closed to assistants. A person can do this in the workbench.",
                "closed",
            )

    def _marks(self, table: str | None, steps: Any) -> None:
        """Refuse new steps that single out a few people: a column that marks them, or a fill that copies one value to
        many rows. Totals of such a column would be the values of those people."""
        store, least = self.judge.store, self.judge.smallest
        if table not in self.judge.tables or not isinstance(steps, list) or not all(map(_is_step, steps)):
            return
        kept, names = self.judge.tables[table]["steps"], set(data.table_types(store, table))
        steps = [{k: v for k, v in s.items() if v is not None} for s in steps]
        who = counted.who(store, table)
        for number, step in enumerate(steps):
            if step in kept or step["op"] not in ("derive", "fill", "blank"):
                continue
            if step["op"] == "fill" and not step.get("how"):
                continue
            try:
                before, after = (
                    store_files.scan(data._view(store, table, steps[:n])) for n in (number, number + 1)
                )
                wrong = self._singles_out(table, step, before, after, names, who, least)
            except (PipelineError, pl.exceptions.PolarsError, OSError, KeyError, TypeError):
                return  # the tool says what is wrong with the steps
            if wrong:
                raise PipelineError(f"{wrong} {ALLOW}", "not_sent")

    def _singles_out(
        self,
        table: str,
        step: dict,
        before: pl.LazyFrame,
        after: pl.LazyFrame,
        names: set,
        who: set,
        least: int,
    ) -> str | None:
        schema = after.collect_schema()
        size = counted.size(c for c in self.judge.about(table)["people"] if c in schema)

        def people(lf: pl.LazyFrame, column: str) -> int:
            return lf.filter(pl.col(column).is_not_null()).select(size).collect(engine="streaming").item()

        few = f"has values for fewer than {least} rows or people, or for none."
        if step["op"] == "derive":
            column, formula = step["name"], str(step.get("formula"))
            if not any(re.search(rf"(?<!\w){re.escape(n)}(?!\w)", formula) for n in names):
                return None  # the same for every row, whoever is in it
            if not re.search(
                r"\d|[\"']",
                re.sub("|".join(map(re.escape, sorted(names, key=len, reverse=True))), "", formula),
            ):
                return None  # such as year(date): it takes a value of one's own to single out a row
            if people(after, column) < least:
                return f"The new column '{column}' {few}"
            parts = after.group_by(column).agg(n=size).head(3).collect(engine="streaming")
            if parts.height == 1 or (parts.height == 2 and parts["n"].min() < least):
                return f"The new column '{column}' would mark fewer than {least} rows or people, or none."
            return None
        for column in _listed(step.get("columns")):
            had = people(before, column)
            if step["op"] == "blank":
                if people(after, column) < least <= had:
                    return f"After this step '{column}' {few}"
                continue
            if had < least:
                return f"'{column}' {few} So it cannot fill others."
            if step["how"] in ("mean", "median") or not (who or schema[column] == pl.String):
                continue
            one, many = (
                lf.filter(pl.col(column).is_not_null()).group_by(column).agg(n=size) for lf in (before, after)
            )
            spread = one.filter(pl.col("n") < least).join(
                many.filter(pl.col("n") >= least), on=column, how="semi"
            )
            if spread.head(1).collect(engine="streaming").height:
                return (
                    f"This would copy a value of '{column}' that fewer than {least} rows or people have to others. "
                    "Fill within the column that says who a row is about."
                )
        return None

    def _is_mark(self, table: str, column: str, where: str | None) -> bool:
        """Whether a column has two values, one of them for a few people. As a factor it would give their average."""
        lf, _ = filtered(self.judge.store, table, where)
        if column not in lf.collect_schema():
            return False
        lf = lf.filter(pl.col(column).is_not_null())
        found = lf.group_by(column).agg(n=self.judge.size(table)).head(3).collect(engine="streaming")
        return found.height == 2 and found["n"].min() < self.judge.smallest

    def _series(self, asked: dict) -> None:
        """One series is one person where the series are people, or a few of them."""
        store = self.judge.store
        if asked.get("forecast") is not None:  # a kept one: that of its run or model
            kept = corrections.made_from(store, asked["forecast"])
            asked = {**asked, "run": kept["run"], "model": kept["model"]}
        table = next(iter(self._named_tables(asked)), None)
        if table is None:
            return
        learned = table
        if (run := asked.get("run")) is not None:
            found = training.get_run(store, run)
            learned, column = (
                found["table"],
                training.get_split(store, found["split"])["settings"].get("group"),
            )
        elif asked.get("model"):
            folder = registry.resolve(store, asked["model"])
            spec = json.loads((folder / "model.json").read_text("utf-8"))["spec"]
            column = (spec.get("split") or {}).get("group")
        else:
            return
        for one in dict.fromkeys(t for t in (learned, table) if t in self.judge.tables):
            for name in _listed(column):
                about = self.judge.about(one)
                if name in about["hidden"]:
                    raise refusal(
                        f"Each '{name}' may be one person, and so is its forecast. "
                        f"{counted.way_out(store, one, name)}"
                    )
                small = self.judge.groups(one, [name]) if name in about["types"] else set()
                chosen = asked.get("series")
                if small and (chosen is None or (str(chosen),) in small):
                    raise refusal(
                        f"Some '{name}' stand for fewer than {self.judge.smallest} people. Name another."
                    )

    def is_label(self, table: str, item: str) -> bool:
        types = self.judge.about(table)["types"]
        kind = types.get(item if item in types else item.rpartition(":")[0])
        return kind in core.GROUP_TYPES | core.TEXT_TYPES or codes.is_label(self.judge.store, table, item)

    def _closed(self, asked: Any) -> None:
        """A closed column does not exist for an assistant."""
        if not self.judge.closed:
            return
        plain = self.judge.without_labels(self.judge.closed)
        for text in _strings(asked):
            text = text if text in self.judge.closed else plain(text)
            for column in self.judge.closed:
                if re.search(rf"(?<!\w){re.escape(column)}(?!\w)", text):
                    raise PipelineError(f"No column named '{column}'.", "closed")

    def _may_name(self, names: Iterable[str]) -> list[str]:
        """Names of columns, parts or files that nobody imported yet. What is sent here is known from then on. Names
        that look like people, or like numbers of them, stay here."""
        names = [str(n) for n in names]
        people = {*counted.called_like_people(names)}
        fine = [
            n for n in names if n not in people and n not in self.judge.closed and not _LONG_NUMBER.search(n)
        ]
        self.held += len(names) - len(fine)
        self.said.update(w for n in fine for w in _words(n))
        return fine

    def plainly(self, error: PipelineError) -> PipelineError:
        """An error about a file without the values that it shows to a person. Line numbers stay."""
        self._keep_up()
        text = str(error)
        if (
            self.on and error.code == "rules"
        ):  # a rule holds a value that a person typed, and how many rows broke it
            broken = listed(list(dict.fromkeys(d["table"] for d in error.details)))
            return PipelineError(
                f"Rows of {broken} broke a rule, so nothing was replaced. The user can see them in the workbench, under "
                "Data, Pipelines.",
                error.code,
            )
        if error.code not in _OF_FILE or not (self.on or self._before_names(error)):
            return error
        if error.code == "parts_differ" and not self._places().keys().isdisjoint(named_in(error.details)):
            text = _DIFFER.sub(_parts_in_numbers(error.details), text)
        for shown, instead in _OF_FILE[error.code]:
            text = shown.sub(instead, text)
        for one in error.details:
            if isinstance(one, dict):
                self._may_name([*_listed(one.get("part")), *one.get("same_file", ())])
        return PipelineError(text, error.code)

    # ---- after

    def _look_again(self) -> None:
        """Forget what was known about the tables: a label that many shared can be that of one person now."""
        self.judge = Judge(self.judge.store, self.said, self.judge._before)
        # Rows that a person allows during a call hold from the next one. That they want none holds at once.
        self.on = self.on or self.judge.rules["send"] != "rows"
        for found in ("_people", "_names", "_never", "_learned"):
            self.__dict__.pop(found, None)

    def _keep_up(self) -> None:
        """Look again if the tables or the choices of a person changed while the work goes on."""
        store = self.judge.store
        if store.manifest()["tables"] != self.judge.tables or settings(store) != self.judge.rules:
            self._look_again()

    def clean(self, tool: str, asked: dict, result: Any) -> Any:
        if tool in PLAIN:
            return result
        own = tool in _OWN_ANSWER  # a test that is done again can be that of a person
        tool, asked = self._meant(tool, asked)
        self._look_again()  # the call may have changed the tables
        self._unnamed: set[str] = set()
        self._no_closed_outcome(tool, asked)  # work that a person started can be waited for, too
        if tool == "test_log" and self._never and isinstance(result, list):
            result = self._without_closed_tests(result)
        if tool == "draft_contract":  # as a whole, because a line less makes another contract
            result = _contract(self, asked["table"], result)
        elif self._shut():
            if tool == "look_at_file" and not self.on:
                result = {**result, "questions": [self._plain_question(q) for q in result["questions"]]}
            result = self._without_closed(result, tool)
        if not self.on:
            return result
        self.held += sum(one["left_out"] for one in counted.COUNTS.get() or ())
        result = self._without_twins(result)
        self._as_made = (
            result  # `result` loses what a person typed, and a filter without its values finds no rows
        )
        if not own:
            result = self._without_typed(result, tool)
            for typed, text in self._typed.items():  # a note can say the same filter again
                result = _replaced(result, typed, text)
        self._years = self._grouped_years(tool, asked, result)
        if answer_rules.GATE in set(_strings(result)):
            result = _without_the_verdict(result)
        self._sure(tool, asked)  # work in the background, or a table that was made meanwhile
        shape = SHAPES.get(tool)
        if tool in SAVES and (asks := self._asks(asked)):
            saved = {"saved": True, "ask_the_user": counted.question(self.judge.store, asks)}
            return (
                self._caught(self._said(self.by_place(self._shape_only(result)))) | saved | self._names_kept()
            )
        result = self._without_people(tool, result)
        if tool in SHAPE_ONLY and self.judge.unsure.intersection(_strings(asked)):
            result, shape = self._shape_only(result), _count
        result = self._lines(tool, asked, shape(self, asked, result) if shape else result)
        result = self._with_a_count(tool, asked, result)
        if tool not in _DRAWN_NOW:
            result = _without_highest(result)
        result = self._few_blanks(asked, self._looked_up(tool, asked, result))
        out = self._caught(self._said(self.by_place(result)))
        if self.held and isinstance(out, dict):
            out["not_sent"] = (
                "Some of this answer is left out: rows, names, rare labels or groups with fewer than "
                f"{self.judge.smallest}. {ALLOW}"
            )
        return out | self._names_kept() if isinstance(out, dict) else out

    def _names_kept(self) -> dict:
        """What to know about columns that are left out because of their name."""
        if not (n := len(self._unnamed)):
            return {}
        many = "1 column is" if n == 1 else f"{n} columns are"
        return {
            "names_not_sent": f"{many} left out, because the name holds a label that is not sent. The user can rename "
            f"{'it' if n == 1 else 'them'} in the workbench, and then you can use {'it' if n == 1 else 'them'}."
        }

    def _without_twins(self, node: Any) -> Any:
        """An answer without the number of test rows that are the same as a row to learn from, wherever it is said:
        after a split, beside a run or in the card of a model."""
        if isinstance(node, dict):
            return {k: self._without_twins(v) for k, v in node.items()}
        if isinstance(node, list | tuple):
            return [self._without_twins(v) for v in node]
        if not isinstance(node, str):
            return node
        said, times = _TWINS.subn(lambda m: f"{'some' if m['start'] is None else 'Some'} test rows", node)
        self.held += times
        return said

    def _places(self) -> dict[str, str]:
        """The names that nobody has confirmed, and the place of each: of tables that wait for a person's answer, and
        of files that were read just now."""
        known = set().union(*(self.judge.columns(t) for t in self.judge.tables))
        known = known.difference(*self.judge.places.values())
        at = {n: p for here in self.judge.places.values() for n, p in here.items()}
        for names in by_place.SEEN.get() or ():
            at |= {n: p for n, p in by_place.places(names).items() if n not in known}
        return at

    def by_place(self, node: Any, named: Iterable[str] = ()) -> Any:
        """An answer or an error with "column 3" where a name stands that no person has confirmed: of a table that waits
        for their answer, or of a file that was read just now. `named`: what an error says it is about, so that these
        are names also where they are ordinary words."""
        self._keep_up()
        if not self.on or not (at := self._places()):
            return node
        words, sure = vocabulary(), {*named}

        def is_word(name: str) -> bool:
            if name in sure:
                return False
            return (name.isdigit() and len(name) < 4) or (name.isalpha() and name.lower() in words)

        return by_place.told(node, at, self.judge.places, is_word)

    # ---- people

    @functools.cached_property
    def _people(self) -> dict[str, set[str]]:
        """The columns of each table that name people: what a person said, and until then what it looks like."""
        store, out = self.judge.store, {}
        for table, entry in self.judge.tables.items():
            waits = counted.is_waiting(store, table)
            found = {*(counted.names_people(store, table) if waits else counted.who(store, table))}
            for step in entry["steps"]:  # `badge + 0` is a badge too, and `badge > 100` is not
                formula = str(step.get("formula")) if step.get("op") == "derive" else ""
                if any(re.search(rf"(?<!\w){re.escape(c)}(?!\w)", formula) for c in found):
                    found.add(step["name"])
            if made := found & {s.get("name") for s in entry["steps"] if s.get("op") == "derive"}:
                schema = data.scoped_scan(store, table)[0].collect_schema()
                found -= {c for c in made if schema.get(c) == pl.Boolean}
            out[table] = found
        return out

    def _few_blanks(self, asked: dict, node: Any) -> Any:
        """The answer without the number of blanks of a few people: if a file of one person lacks a column, that is
        the number of their rows. The number of rows with a value says it too, beside that of all rows."""
        own = asked.get("table") if asked.get("table") in self.judge.tables else None
        where = asked.get("where") if isinstance(asked.get("where"), str) else None
        blanks: set[str] = set()
        amounts: set[int] = set()  # rows with a blank
        rest: set[int] = set()  # rows with a value
        for table in [own] if own else self.judge.tables:
            try:
                counts = [self.judge.blanks(table, w) for w in {where, None}]
            except PipelineError:
                if own:
                    raise
                continue  # a table that nobody may look at now is in no answer either
            for total, found in counts:
                blanks |= found.keys()
                amounts |= {*found.values()}
                rest |= {total - n for n in found.values()}
        if not blanks:
            return node
        few = f"fewer than {self.judge.smallest}" + (
            " people"
            if any(self.judge.about(t)["people"] for t in ([own] if own else self.judge.tables))
            else ""
        )
        # A call about such a column says its blanks for each group, too.
        named_here = blanks.intersection(_strings(asked))

        def is_few(value: Any) -> bool:
            return _whole(value) and value in amounts

        def is_rest(value: Any) -> bool:
            return _whole(value) and value in rest

        def text(node: str) -> str:
            node = _USED.sub(lambda n: "" if is_rest(_int(n[1])) else n[0], node)
            node = _OF_BLANKS.sub(lambda n: f"rows of {few}" if is_few(_int(n[1] or n[2])) else n[0], node)
            return _OF_REST.sub(lambda n: "the rows with a value" if is_rest(_int(n[1])) else n[0], node)

        def walk(node: Any, key: str = "") -> Any:
            if isinstance(node, list | tuple):
                kept = [
                    v for v in node if not (isinstance(v, dict) and _is_blank_line(v.get("name"), blanks))
                ]
                self.held += len(node) - len(kept)
                return [walk(v, key) for v in kept]
            if isinstance(node, str):
                return text(node)
            if not isinstance(node, dict):
                return node
            says = [node.get(k) for k in ("name", "column", "columns")]
            named = {c for one in says if isinstance(one, str | list) for c in _listed(one)}
            said = node.get("said")  # a number of a result, as the text of a report can take it in
            if isinstance(said, str) and _COUNTS_ROWS.search(str(node.get("name"))) and said[:1].isdigit():
                many = _int(re.sub(r"\D", "", said) or "0")
                if is_few(many) or is_rest(many) or (many and _of_blank(node["name"], blanks)):
                    self.held += 1
                    return {**node, "said": net.MASK}
            about, out = bool(named & blanks), {}
            for k, v in node.items():
                if (
                    (k in _BLANKS and (is_few(v) or (named_here and _whole(v) and v)))
                    or (about and k == "rows" and is_few(v))
                    or (key == "missing_by_column" and k in blanks and is_few(v))
                ):
                    out[k] = few
                elif k == "rows_after" and is_rest(v):
                    out[k] = f"without the rows of {few}"
                elif not ((about and k in ("missing_pct", "share")) or (k in _WITH_VALUE and is_rest(v))):
                    out[k] = walk(v, str(k))
                    continue
                self.held += 1
            return out

        return walk(node)

    def _grouped_years(self, tool: str, asked: dict, result: Any) -> set[str]:
        """The years by which an answer is grouped. Only these are no numbers of people there."""
        columns = {t[: -len(":year")] for t in _strings(asked) if t.endswith(":year")}
        if tool == "month_filters" and isinstance(result, dict):
            columns.add(str(result.get("date")))
        out: set[str] = set()
        for table in self._named_tables(asked) if columns else ():
            lf = data.scoped_scan(self.judge.store, table, "all")[0]
            kinds = lf.collect_schema()
            for column in columns & kinds.keys():
                if kinds[column] == pl.Date or isinstance(kinds[column], pl.Datetime):
                    found = lf.select(pl.col(column).dt.year().unique()).collect(engine="streaming")
                    out |= {str(y) for y in found[column].drop_nulls()}
        return out

    def _shared_labels(self) -> set[str]:
        """Labels that enough people share. A ward can be called like a nurse."""
        return set().union(*(self.judge.about(t)["shared"] for t in self.judge.tables))

    def _caught(self, node: Any) -> Any:
        """The last look: see `net`."""
        look = net.Net(
            self.judge.store,
            self._people,
            self.said,
            vocabulary,
            self.judge._before,
            self._shared_labels,
            years=self._years,
        )
        node = look.clean(node)
        self.masked += look.found
        self.held += look.found
        return node

    def _without_people(self, tool: str, node: Any) -> Any:
        """The answer without what it says about the numbers of people: that one stands far from the others, or goes
        with something. The code of a column that identifies people is no amount."""
        names = {c for columns in self._people.values() for c in columns}
        if not names or (tool not in _ABOUT_COLUMNS and tool not in _BY_COLUMN):
            return node
        about = re.compile(
            "|".join(rf"(?<!\w){re.escape(c)}(?!\w)" for c in sorted(names, key=len, reverse=True))
        )

        def says(text: Any) -> bool:
            return (
                tool in _ABOUT_COLUMNS
                and isinstance(text, str)
                and bool(about.search(text))
                and self._holds_number(about.sub(" ", text))
            )

        by = _BY_COLUMN.get(tool)

        def is_about(one: dict) -> bool:
            """Whether this is the line of a column of people, such as "emp_no, median (quartiles)"."""
            line = one.get(by) if by else None
            return isinstance(line, str) and any(
                line == n or line.startswith((f"{n}, ", f"{n} = ")) or f" of {n}" in f"{line} " for n in names
            )

        def walk(node: Any, key: str = "") -> Any:
            if isinstance(node, dict):
                return {k: walk(v, str(k)) for k, v in node.items()}
            if isinstance(node, list | tuple):
                kept = [
                    one
                    for one in node
                    if not (
                        isinstance(one, dict)
                        and (is_about(one) or any(says(one.get(k)) for k in ("sentence", "text")))
                    )
                ]
                self.held += len(node) - len(kept)
                return [walk(one, key) for one in kept]
            if key == "code" or not says(node):
                return node
            self.held += 1
            return " ".join(s for s in _cut(node) if not says(s))

        return walk(node)

    def _without_typed(self, node: Any, tool: str, key: str = "") -> Any:
        """The answer without the values that a person typed into a fix or a filter: `income != 9310190` names the
        income of somebody. What the assistant wrote itself is no news to it."""
        if isinstance(node, dict):
            if node.get("op") in core.STEPS and "before" not in node:
                return self._step(node)
            if key == "options" and (own := [k for k in ("dots", "legend") if k in node]):
                # Groups that a person picked for a chart, and the names that the person gave them.
                hidden = [k for k in own if not _in_words(node[k]) <= self.said]
                self.held += len(hidden)
                node = {k: v for k, v in node.items() if k not in hidden}
            return {k: self._without_typed(v, tool, str(k)) for k, v in node.items()}
        if key == "notes" and isinstance(node, list) and any(isinstance(n, dict) for n in node):
            return [n if _in_words(n) <= self.said else self._note(n) for n in node]
        if isinstance(node, list | tuple):
            out = [self._without_typed(v, tool, key) for v in node]
            for i, (old, new) in enumerate(zip(node, out, strict=True)):
                if key == "steps" and isinstance(old, dict) and "values_left_out" in new:
                    out[i] = {"step": i + 1, **new}  # so that it can be named
            return out
        if isinstance(node, str) and (
            key in _WRITTEN or (tool == "column_origin" and key in ("sentence", "words"))
        ):
            text = node if _MOMENT.fullmatch(node) else self._masked(node)
            if text != node:
                self.held += 1
                self._typed[node] = text
            return text
        if (
            isinstance(node, str) and " counts as " in node
        ):  # two spellings of a name that a person took for one
            self.held += 1
            return re.sub(r"(^|; )[^;]* counts as .*", r"\1some names count as others", node, flags=re.S)
        if isinstance(node, str) and "The note “" in node and not {*_words(node)} <= self.said:
            return _GONE_NOTE.sub("The place of a note is not in this chart.", node)
        if isinstance(node, str) and " rows, where " in node:  # the note of a chart says its filter
            return _FILTERED.sub(lambda found: self._masked(found[0]), node)
        if isinstance(node, str) and " of the rows where " in node:  # a rule that answers must meet
            return _RULED.sub(lambda found: self._masked(found[0]), node)
        return node

    def _note(self, _note: Any) -> dict:
        """A note that a person wrote on a chart can name anybody, and so can its place. Only that it is there."""
        self.held += 1
        return {"text": "…"}

    def _step(self, step: dict) -> dict:
        """The kind of a fix and its columns."""
        out: dict[str, Any] = {}
        for k, v in step.items():
            if k in ("formula", "code", "only_where"):
                out[k] = self._masked(str(v))
            elif k in _OF_STEP or isinstance(v, bool) or _in_words(v) <= self.said:
                out[k] = v
        if out != step:
            self.held += 1
            out["values_left_out"] = True
        return out

    def _masked(self, text: str) -> str:
        """A formula with a sign in place of each value that the assistant did not say."""

        def one(found: re.Match) -> str:
            typed = found["typed"]
            return found[0] if typed is None or {*_words(typed)} <= self.said else "…"

        return re.sub(rf"\[[^\]]*\]|(?P<typed>{_TYPED})|{self._names[0].pattern}", one, text)

    def without_rare(self, table: str, node: Any) -> Any:
        """The answer without sentences that say a label of a few people, such as the only one in a ward."""
        rare = {r for r in self.judge.about(table)["rare"] if len(r) > 1 and not r.isdigit()}
        # Not every word that is also a label somewhere, only where it stands as one.
        names = sorted(rare, key=len, reverse=True)[:MANY]
        if not names:
            return node
        known = re.compile(rf"(?:[\"'“‘]|= |: |, |\bis |\band )(?:{'|'.join(map(re.escape, names))})(?!\w)")

        def walk(node: Any, key: str = "") -> Any:
            if isinstance(node, dict):
                return {k: walk(v, str(k)) for k, v in node.items()}
            if isinstance(node, list | tuple):
                kept = [v for v in node if not (isinstance(v, str) and v in rare)]
                self.held += len(node) - len(kept)
                found = [walk(v, key) for v in kept]
                return [v for v in found if v != "" or v in node]
            if not isinstance(node, str) or key in _FIXED or not known.search(node):
                return node
            self.held += 1
            return " ".join(s for s in _cut(node) if not known.search(s))

        return walk(node)

    def _shape_only(self, result: Any) -> Any:
        """Columns and numbers of rows."""
        if not isinstance(result, dict):
            return None
        self.held += 1
        keep = ("table", "name", "rows", "rows_before", "rows_after", "types", "roles", "ready", "freed")
        out = {k: v for k, v in result.items() if k in keep and not _nested(v)}
        out |= {
            k: roughly(out[k]) for k in ("rows", "rows_before", "rows_after") if isinstance(out.get(k), int)
        }
        if isinstance(columns := result.get("columns"), list):
            out["columns"] = [
                {k: c[k] for k in ("name", "type", "role") if k in c} if isinstance(c, dict) else c
                for c in columns
            ]
        return out

    def _before_names(self, error: PipelineError) -> bool:
        """Whether a file was refused before anybody could tell under which names its values stand. Where a column is
        closed, its rows are not shown then."""
        return bool(self.judge.closed) and error.code in _UNNAMED

    def details(self, error: PipelineError) -> list:
        """What an error lists, without the rows and the values that it shows to a person."""
        if not self.on and not self._before_names(error):
            return error.details
        out = []
        for one in error.details:
            kept = {k: v for k, v in one.items() if k not in _OF_ROWS} if isinstance(one, dict) else one
            if kept and kept not in out:
                out.append(kept)
        return out

    def told_of_progress(self, text: str) -> str:
        """What a job says while it runs. It can name a result, and so a column that no person has confirmed."""
        return self.words(self.by_place(text))

    def words(self, text: str) -> str:
        """A message, such as an error, without the sentences that name a value."""
        self._keep_up()
        if shut := self._shut():
            plain = self.judge.without_labels(shut)
            closed = re.compile("|".join(rf"(?<!\w){re.escape(c)}(?!\w)" for c in shut))
            text = "\n".join(s for s in text.split("\n") if not closed.search(plain(s)))
        if not self.on:
            return text
        text = re.sub(
            r"Are these the names of the columns: .*\? They look", "The first row looks", text, flags=re.S
        )
        text = re.sub(
            r"(Step \d+ \(\w+\) failed): .*", r"\1.", text, flags=re.S
        )  # the engine may name a value
        # A day that the assistant did not name can be that of one row, such as the latest in a table.
        text = _DAY.sub(lambda d: d[0] if set(d[0].split("-")) <= self.said else "YYYY-MM-DD", text)
        text = _RULED.sub(lambda found: self._masked(found[0]), text)
        said = self._caught(self._sentences(_OF_ONE_ROW.sub("", self._without_twins(text))))
        return (
            said or f"This did not work. The reason names a value from a table, and it is not sent. {ALLOW}"
        )

    def _plain_question(self, one: dict) -> dict:
        error = self.plainly(PipelineError(one["text"], one["code"], one.get("details", [])))
        return {**one, "text": str(error), "details": self.details(error)}

    def _shut(self) -> set[str]:
        """The closed columns, also as a file spells them that was read for this answer and is in no project yet."""
        if not (shut := self.judge.closed):
            return shut
        return shut | counted.spelled((n for names in by_place.SEEN.get() or () for n in names), shut)

    def shuts_finding(self, finding: dict) -> bool:
        """Whether a result of the report was made with a closed column, by the name of its day too, or by a model that
        learned one."""
        if not self._never:
            return False
        asked = finding.get("arguments") if isinstance(finding.get("arguments"), dict) else {}
        if any(self._learned_closed(*one) for one in (*_made_things("", finding), *_made_things("", asked))):
            return True
        made = [t for t in finding.get("made") or {} if t in self.judge.tables]
        shut = set(self._never)
        for table in {*made, str(finding.get("table"))} & self.judge.tables.keys():
            shut |= counted.once_called(self.judge.store, table, self._never)
        return bool(counted.spelled(set(_strings(finding)), shut))

    def _without_closed(self, node: Any, tool: str = "") -> Any:
        shut = self._shut()
        closed = re.compile("|".join(rf"(?<!\w){re.escape(c)}(?!\w)" for c in shut))
        gone = object()
        self._unnamed = {
            c for c in self.judge.of_labels if any(_says(text, c) for text in _strings(node))
        } & {
            c
            for t in self.judge.tables
            for c in (*data.table_types(self.judge.store, t), *data.derived_columns(self.judge.store, t))
        }

        plain = self.judge.without_labels(shut)

        whole = node

        def names(text: str) -> bool:
            """Whether it says a closed column. A label of an open one can have the same word in it."""
            return text in shut or bool(closed.search(text) and closed.search(plain(text)))

        def each(node: list | tuple, in_row: bool) -> list:
            rows = bool(node) and all(isinstance(v, list | tuple) for v in node)
            out = [walk(v, rows, True) for v in node]
            # A row stays as long as its columns.
            return ["(left out)" if v is gone else v for v in out] if in_row else out

        def is_about(node: dict) -> bool:
            """A finding whose picture shows a closed column, or a result of a model that learned one."""
            beside = {k: v for k, v in node.items() if k not in ("text", "sentence")}
            if len(beside) < len(node) and any(names(s) for s in _strings(beside)):
                return True
            asked = node["arguments"] if isinstance(node.get("arguments"), dict) else node
            made = [(k, str(asked[k])) for k in ("run", "forecast") if isinstance(asked.get(k), str | int)]
            return any(self._learned_closed(*one) for one in made)

        def walk(node: Any, in_row: bool = False, listed: bool = False) -> Any:
            if isinstance(node, dict):
                if node is not whole and is_about(node):
                    return gone
                said = [node[k] for k in _NAMED_BY if isinstance(node.get(k), str)]
                if any(
                    names(v) if listed else v in shut for v in said
                ):  # its numbers are those of the column
                    return gone
                kept = {k: v for k, v in node.items() if not names(str(k))}
                lists = {k: each(v, False) for k, v in kept.items() if isinstance(v, list | tuple)}
                lists = _left_out_beside(kept, lists, gone)
                kept = {k: lists[k] if k in lists else walk(v) for k, v in kept.items()}
                return {k: v for k, v in kept.items() if v is not gone}
            if isinstance(node, list | tuple):
                return [v for v in each(node, in_row) if v is not gone]
            if isinstance(node, str) and names(node):
                left = [s for s in _cut(node) if not names(s)]
                return " ".join(left) if left and not in_row else gone
            return node

        rows = node.get("rows") if tool == "query" and isinstance(node, dict) else None
        found = walk({k: v for k, v in node.items() if k != "rows"} if rows is not None else node)
        if rows is not None:  # cells of open columns, whatever words they have
            found["rows"] = [["(left out)" if v in shut else v for v in row] for row in rows]
        return {} if found is gone else found

    def _lines(self, tool: str, asked: dict, node: Any) -> Any:
        """Leave out lines about groups that are too small, and enough others that they cannot be worked out."""
        parts = self._small(tool, asked)
        small = set().union(*(found for keys, found in parts.items() if len(keys) == 1))
        ends = _ENDS if tool in OF_VALUES else _SINGLE
        rare: set[str] = set()
        for table in self._tables(asked):
            rare |= self.judge.about(table)["rare"]
        least = self.judge.smallest

        def labels(line: dict) -> list[str]:
            return [
                _text(line[k])
                for k in LABELS
                if isinstance(line.get(k), str | bool | int | float) and k != "column"
            ]

        def is_small(line: dict) -> bool:
            named = labels(line)
            if any(n in rare or n.rpartition(" = ")[2] in rare for n in named):
                return True
            if any((n,) in small for n in named):
                return True
            for keys, found in parts.items():
                if all(k in line for k in keys) and tuple(_text(line[k]) for k in keys) in found:
                    return True
            counts = [
                line[k] for k in COUNTS if isinstance(line.get(k), int) and not isinstance(line[k], bool)
            ]
            counts += [line[k] for k in ("rows_before", "rows_after") if isinstance(line.get(k), int)]
            return any(0 < c < least for c in counts)

        def walk(node: Any) -> Any:
            if isinstance(node, dict):
                rows = node.get("rows")
                if node.get("metric") == "max_error":  # the largest error is that of one row
                    self.held += 1
                    node = _no_figures(node)
                if tool != "summarize" and "columns" in node and _nested(rows):  # a table, whoever made it
                    self.held += 1
                    node = {k: v for k, v in node.items() if k != "rows"}
                if "left_out_count" in node and node.get("left_out"):  # the names of the smallest groups
                    self.held += 1
                    node = {**node, "left_out": []}
                if _number(node.get("max_error")) or isinstance(node.get("max_error"), dict):
                    self.held += 1  # the largest error is that of one row
                    node = {k: v for k, v in node.items() if k != "max_error"}
                held = self.held
                node = self._grid(node, parts, least)
                kept = {k: walk(v) for k, v in node.items() if k not in ends}
                over = {k: v for k, v in node.items() if k in ends}
                if self.held > held or over:  # a sentence written before may name what is gone
                    self._sentence(kept, over, self.held > held)
                self.held += sum(k in ends and v not in (None, [], {}, 0) for k, v in node.items())
                if isinstance(node.get("watched"), list):  # how many are left at each moment
                    kept["watched"] = [
                        n if n >= least or not n else f"fewer than {least}" for n in node["watched"]
                    ]
                return self._cells(kept, least)
            if isinstance(node, str) and (short := _LARGEST.sub("", node)) != node and _MEASURED.search(node):
                self.held += 1
                return short
            if not isinstance(node, list | tuple):
                return node
            lines = [n for n in node if isinstance(n, dict)]
            if lines and len(lines) == len(node):
                gone = {i for i, line in enumerate(lines) if is_small(line)}
                sizes = [_size(line) for line in lines]
                if gone and None not in sizes:
                    gone = holds._alike([(str(i),) for i in range(len(lines))], sizes, gone)
                self.held += len(gone)
                node = [line for i, line in enumerate(lines) if i not in gone]
            return [walk(n) for n in node]

        return walk(node)

    def _sentence(self, node: dict, over: dict, lines: bool) -> None:
        """Take the sentences away that were written from lines or values that are gone."""
        for key in ("sentence", "doubt"):
            text = node.get(key)
            if not isinstance(text, str) or not re.search(r"\d", text):
                continue
            values = [v for v in _numbers(over) if abs(v) >= 10 or v != int(v)]
            said = {w for v in values for w in holds._forms(v, {}, None)}
            if lines or any(re.search(rf"(?<![\w.]){re.escape(w)}(?![\w])", text) for w in said):
                node.pop(key)
                self.held += 1

    def _grid(self, node: dict, parts: dict, least: int) -> dict:
        """Bars for two labels at once: groups, each with a list of values, one for each name under `series`."""
        groups, series = node.get("groups"), node.get("series")
        by, split = node.get("by"), node.get("split")
        found = parts.get((by, split), set()) if isinstance(by, str) and isinstance(split, str) else set()
        if (
            not found
            or not isinstance(series, list)
            or not all(isinstance(g, dict) and "values" in g for g in groups)
        ):
            return node
        cells = {(i, j): n for i, g in enumerate(groups) for j, n in enumerate(g["rows"]) if n is not None}
        small = {
            (i, j)
            for (i, j), n in cells.items()
            if 0 < n < least or (_text(groups[i]["name"]), _text(series[j])) in found
        }
        if not small:
            return node
        gone = holds.to_hide(cells, small)
        self.held += len(gone)
        blank = lambda i, items: [None if (i, j) in gone else v for j, v in enumerate(items)]  # noqa: E731
        return {
            **node,
            "groups": [
                {**g, "values": blank(i, g["values"]), "rows": blank(i, g["rows"])}
                for i, g in enumerate(groups)
            ],
        }

    def _cells(self, node: dict, least: int) -> dict:
        """Two lists side by side, the figures and the rows behind each: figures of few rows go."""
        rows, values = node.get("rows"), node.get("values")
        if not (isinstance(rows, list) and isinstance(values, list) and len(rows) == len(values)):
            return node
        if not all(isinstance(r, int) for r in rows):
            return node
        gone = {i for i, r in enumerate(rows) if 0 < r < least}
        if gone:
            gone = holds._alike([(str(i),) for i in range(len(rows))], rows, gone)
            self.held += len(gone)
        blank = lambda items: [None if i in gone else v for i, v in enumerate(items)]  # noqa: E731
        return {**node, "rows": blank(rows), "values": blank(values)}

    def _tables(self, asked: dict) -> list[str]:
        """The tables that a question is about, or all."""
        return self._named_tables(asked) or list(self.judge.tables)

    def _named_tables(self, asked: dict) -> list[str]:
        """The tables that a question names. A run stands for the table it learned from."""
        store = self.judge.store
        found = [t for t in _strings(asked) if t in self.judge.tables]
        keys = ("run", "run_id", "runs", "model", "reference", "name")
        models = [one for key in keys for one in _listed(asked.get(key))]
        if (
            first := asked.get("first")
        ) and "table" not in asked:  # two versions, or one and that in production
            models += [str(first), str(asked.get("second") or f"{str(first).partition('@')[0]}@production")]
        for named in models:
            with contextlib.suppress(PipelineError):
                found.append(training.get_run(store, named)["table"])
                continue
            with contextlib.suppress(PipelineError, OSError, KeyError):
                version = registry.resolve(store, named)
                found.append(json.loads((version / "manifest.json").read_text("utf-8"))["lineage"]["table"])
        return [t for t in dict.fromkeys(found) if t in self.judge.tables]

    def _small(self, tool: str, asked: dict) -> dict[tuple, set[tuple]]:
        """The small groups of the columns that a question groups by, of each column and of each two together."""
        table = next((t for t in self._tables(asked)), None)
        if table is None:
            return {}
        types, out = self.judge.about(table)["types"], {}
        usable = []
        keys = [g for k in (*_GROUPING, "across") for g in _listed(asked.get(k))]
        keys += (
            [asked["column"]] if tool in ("score_by_group", "column_effect") and asked.get("column") else []
        )
        for key in keys:
            bare = key if key in types else key.rpartition(":")[0]
            if bare not in types and bare not in data.derived_columns(self.judge.store, table):
                continue
            usable.append(key)
        usable = list(dict.fromkeys(usable))
        for chosen in [*((k,) for k in usable), *itertools.permutations(usable, 2)]:
            try:
                small = self.judge.groups(
                    table, list(chosen), asked.get("where"), asked.get("value") or asked.get("up")
                )
            except (PipelineError, pl.exceptions.PolarsError):
                continue
            out[chosen] = {t for one in small for t in itertools.product(*map(_ways, chosen, one))}
        return out

    # ---- every number needs a count

    def _without_numbers(self, node: Any, needs_people: Callable, path: tuple[str, ...] = ()) -> Any:
        """The answer without the numbers that need people behind them."""
        if isinstance(node, dict):
            kept = {k: self._without_numbers(v, needs_people, (*path, str(k))) for k, v in node.items()}
            return {k: v for k, v in kept.items() if v is not None}
        if isinstance(node, list | tuple):
            return [
                v for v in (self._without_numbers(one, needs_people, path) for one in node) if v is not None
            ]
        gone = (_number(node) or self._holds_number(node)) and needs_people(path)
        return None if gone else node

    def _with_a_count(self, tool: str, asked: dict, result: Any) -> Any:
        """Only the numbers of which the list in `sent` says how the people behind them are counted, and where that was
        done in this call."""
        gone, whole = object(), None

        def counted_by(path: tuple[str, ...]) -> bool:
            nonlocal whole
            way = sent.way_of(tool, path)
            if way == sent.ALL:
                if whole is None:
                    whole = self._enough_behind(asked)
                return whole
            if way == sent.GROUPS:
                return any(one["by"] for one in counted.COUNTS.get() or ())
            return way is not None

        def walk(node: Any, path: tuple[str, ...]) -> Any:
            if isinstance(node, dict):
                kept = {k: walk(v, (*path, str(k))) for k, v in node.items()}
                return {k: v for k, v in kept.items() if v is not gone}
            if isinstance(node, list | tuple):
                return [v for v in (walk(one, path) for one in node) if v is not gone]
            if isinstance(node, bool) or node is None:
                return node
            if (_number(node) or self._holds_number(node)) and not counted_by(path):
                self.held += 1
                return gone
            return node

        found = walk(result, ())
        return {} if found is gone else found

    def _looked_up(self, tool: str, asked: dict, result: Any) -> Any:
        """The second look, in the table: see `behind`."""
        tables = [t for t in self._named_tables(asked) or self._split_table() if t not in self.judge.unsure]
        if not tables:
            return result

        def needs_people(path: tuple[str, ...]) -> bool:
            return sent.way_of(tool, path) not in (sent.SETTING, None)

        try:
            found, held = behind.Behind(self.judge, tables[0], asked, tables[1:], self._known).check(
                result, needs_people
            )
        except (PipelineError, pl.exceptions.PolarsError):  # nobody can look, so no number leaves
            found, held = self._without_numbers(result, needs_people), 1
        self.held += held
        return found

    def _split_table(self) -> list[str]:
        """What is trained or tried next is about the table with the test rows."""
        with contextlib.suppress(PipelineError):
            return [t for t in [training.get_split(self.judge.store)["table"]] if t in self.judge.tables]
        return []

    def _holds_number(self, text: Any) -> bool:
        """Whether a text says a number that is no part of a name, and that the assistant did not say itself."""
        if not isinstance(text, str) or not re.search(r"\d", text):
            return False
        return any(re.search(r"\d", w) and w not in self.said for w in _words(self._names[0].sub(" ", text)))

    def _enough_behind(self, asked: dict) -> bool:
        """Whether every table that a question is about holds enough people."""
        if self._from_elsewhere(asked):
            return False  # nobody here can count the people that such a model learned from
        tables = self._named_tables(asked) or self._split_table()
        if not tables or not all(self.judge.few(t) is None for t in tables):
            return False
        # Of a question about one or two columns, only the rows that have a value in them count.
        table = asked.get("table") if asked.get("table") in tables else tables[0]
        lf, _ = filtered(self.judge.store, table, asked.get("where") if table == asked.get("table") else None)
        one = [asked[k] for k in _OF_ONE if isinstance(asked.get(k), str)]
        known = [pl.col(c).is_not_null() for c in one if c in lf.collect_schema()]
        return not known or counted.is_enough(self.judge.store, table, lf, pl.all_horizontal(known))

    def _from_elsewhere(self, asked: dict) -> bool:
        """Whether a question names a version of a model that was added from a file."""
        store = self.judge.store
        named = [str(asked[k]) for k in ("model", "first", "second") if asked.get(k) is not None]
        if asked.get("name") is not None and asked.get("version") is not None:
            named.append(f"{asked['name']}@{asked['version']}")
        for one in named:
            with contextlib.suppress(PipelineError, OSError):
                folder = registry.resolve(store, one)
                manifest = json.loads((folder / "manifest.json").read_text("utf-8"))
                if not registry.trained_here(store, folder, manifest):
                    return True
        return False

    # ---- words

    def _said(self, node: Any, key: str = "") -> Any:
        if isinstance(node, dict):
            out = {}
            for k, v in node.items():
                name = str(k)
                if self._known(name):
                    out[name] = self._said(v, name)
                else:
                    self.held += 1
            return out
        if isinstance(node, list | tuple):
            out = [self._said(v, key) for v in node]
            return [v for v in out if v != WITHHELD] if len(out) > 1 or out == [WITHHELD] else out
        if not isinstance(node, str) or not node:
            return node
        if (plain := _OF_ONE_ROW.sub("", node)) != node:
            self.held += 1
            node = plain
        if (key in _OF_PROGRAM or key in self.judge.tables) and _HEX.fullmatch(node):
            return node
        node = _AT_ONE_MOMENT.sub(r"Some \1s\2 have several rows in", node)
        said = node if self._known(node, whole=key not in _FIXED) else self._sentences(node)
        if said != node:
            self.held += 1
        return said or WITHHELD

    def _sentences(self, text: str) -> str:
        kept = [s for s in _cut(text) if self._known(s)]
        return ("\n" if "\n" in text else " ").join(kept)

    @functools.cached_property
    def _names(self) -> tuple[re.Pattern, set[str], re.Pattern | None]:
        shared: set[str] = set()
        rare: set[str] = set()
        for table in self.judge.tables:
            about = self.judge.about(table)
            shared |= about["shared"]
            rare |= about["rare"]
        phrases = sorted(self.judge.names() | shared, key=len, reverse=True)
        known = re.compile("|".join(rf"(?<!\w){re.escape(p)}(?!\w)" for p in phrases) or r"(?!)", re.I)
        # A rare label made of ordinary words, such as "single", is told by where it stands.
        plain = sorted((r for r in rare - shared if _all_known(r, self.said)), key=len, reverse=True)
        named = "|".join(map(re.escape, plain[:MANY]))
        placed = re.compile(rf"(?:(?<!expected )= |[\"'“‘])(?:{named})(?!\w)") if plain else None
        return known, set(plain), placed

    def put_together(self, column: str) -> bool:
        """Whether a new name, such as last_weight, only has names that may be said and words of the program."""

        def found(names: Iterable[str]) -> re.Pattern:
            parts = "|".join(map(re.escape, sorted(names, key=len, reverse=True)))
            return re.compile(rf"(?<![^\W_])(?:{parts or '(?!)'})(?![^\W_])", re.I)

        if found({*self.judge.closed, *self._names[1]} - self.said).search(column):
            return False
        return _all_known(found(self.judge.names()).sub(" ", column).replace("_", " "), self.said)

    def _known(self, text: str, whole: bool = False) -> bool:
        """True if every word belongs to the program, is a name, or was said by the assistant."""
        known, rare, placed = self._names
        if (whole and text in rare) or (placed and placed.search(text)):
            return False
        numbers = (
            [text] if whole and text.isdigit() and len(text) > 4 else re.findall(r"[\"'“‘](\d+)[\"'”’]", text)
        )
        if any(n not in self.said and not known.fullmatch(n) for n in numbers):  # a number that is a label
            return False
        text = known.sub(" ", _POWER.sub(" ", _QUARTER.sub(" ", _MOMENT.sub(" ", text))))
        return _all_known(text, self.said)


# Parts of a sentence that are the value of one row: the first or last day, and the value farthest out.
_OF_ONE_ROW = re.compile(
    r": its rows (?:begin|end|are)\b[^.]*|(?<=far outside the training rows) \([^)]*\)"
    r"|(?<=last day of the records), \d+ \w+ \d{4}|(?<=rows were lost) before \d+ \w+ \d{4}"
    r"|(?:(?<=\d) and up to|(?<=curves above 0) and before) \d[\d.,e+]*\b"
    r"|(?<=rows started before) \d{4}-\d\d-\d\d,"
)
_DAY = re.compile(r"\b\d{4}-\d\d-\d\d\b")


def _ways(key: str, label: str) -> set[str]:
    """How an answer can write a label: 3.0 also as 3, and the first day of a month as Sep 2024."""
    out = {label, label.removesuffix(".0")}
    period = key.rpartition(":")[2]
    with contextlib.suppress(ValueError):
        out.add(period_name(datetime.date.fromisoformat(label), period))
    return out


def _numbers(node: Any) -> Iterable[float]:
    if isinstance(node, int | float) and not isinstance(node, bool):
        yield node
    elif isinstance(node, dict | list | tuple):
        for one in node.values() if isinstance(node, dict) else node:
            yield from _numbers(one)


def _nested(rows: Any) -> bool:
    return isinstance(rows, list) and any(isinstance(r, list | tuple) for r in rows)


def _size(line: dict) -> int | None:
    if isinstance(line.get("rows_before"), int) and isinstance(line.get("rows_after"), int):
        return line["rows_before"] + line["rows_after"]
    return next((line[k] for k in COUNTS if isinstance(line.get(k), int)), None)


def _int(text: str) -> int:
    return int(text.replace(",", ""))


def _of_blank(name: str, blanks: set[str]) -> bool:
    return name.rpartition(", ")[2] in ("missing", "blank") or any(f"{c}, blank" in name for c in blanks)


def _is_blank_line(name: Any, blanks: set[str]) -> bool:
    """A line of a table that counts the blanks of a column."""
    return isinstance(name, str) and any(name.startswith(f"{c}, blank") for c in blanks)


def _without_highest(node: Any) -> Any:
    """A result that a person kept says the lowest and the highest value as the ends of a bar, or as days."""
    if isinstance(node, dict):
        return {k: _without_highest(v) for k, v in node.items()}
    if isinstance(node, list | tuple):
        kept = [
            v for v in node if not (isinstance(v, dict) and str(v.get("name")).endswith(", first to last"))
        ]
        return [_without_highest(v) for v in kept]
    return _HIGHEST.sub("", node) if isinstance(node, str) else node


def _made_things(tool: str, asked: dict) -> list[tuple[str, str]]:
    """The runs, models and kept forecasts that a question names. `model` is a kind of model where one is trained."""
    found = [
        ("run", str(r))
        for k in ("run", "run_id", "continue_from", "advice_from")
        for r in [asked.get(k)]
        if r
    ]
    runs = asked.get("runs")
    found += [("run", str(r)) for r in (runs if isinstance(runs, list | tuple) else [runs] if runs else [])]
    if asked.get("forecast"):
        found.append(("forecast", str(asked["forecast"])))
    if doors.TOOLS.get(tool, ("",))[0] != "deploy":
        return found
    found += [("model", str(asked["model"]))] if asked.get("model") else []
    if (name := asked.get("name")) and tool != "register_model":
        version = asked.get("version")
        found.append(("model", f"{name}@{version}" if version else str(name)))
    if first := asked.get("first"):  # two versions, or one and that in production
        found += [
            ("model", str(first)),
            ("model", str(asked.get("second") or f"{str(first).partition('@')[0]}@production")),
        ]
    return found


def _answers_of(spec: dict, split: dict | None) -> set[str]:
    """What a model learned to answer: its outcome, what happened, and the days that it forecasts."""
    split = split or {}
    found = {
        spec.get("target"),
        *((s.get("event") or {}).get("column") for s in (spec, split) if isinstance(s.get("event"), dict)),
    }
    if split.get("horizon"):
        found.add(split.get("time"))
    return {str(c) for c in found if c}


def _left_out_beside(node: dict, lists: dict[str, list], gone: object) -> dict[str, list]:
    """Lists that belong together, such as names and their numbers or `columns` and `rows`, without the same places."""
    for key, names in lists.items():
        out = {i for i, v in enumerate(names) if v is gone}
        if not out or not (key == "columns" or all(isinstance(v, str) for v in node[key])):
            continue

        def less(values: list, out: set[int] = out) -> list:
            return [v for i, v in enumerate(values) if i not in out]

        for other, values in lists.items():
            if other == key or not values:
                continue
            if all(isinstance(v, list) and len(v) == len(names) for v in values):
                lists[other] = values = [less(v) for v in values]
                if other == "rows":
                    continue
            if len(values) == len(names) and all(
                v is None or isinstance(v, int | float | list) for v in values
            ):
                lists[other] = less(values)
    return {k: [v for v in values if v is not gone] for k, values in lists.items()}


def _cut(text: str) -> list[str]:
    """Sentences and lines. A point inside a number or a name of a file ends nothing."""
    return [s for s in re.split(r"(?<=[.!?;])\s+|\n", text) if s.strip()]


def _listed(value: Any) -> list[str]:
    if value is True:  # such as `runs` of `do_again`, which names none
        return []
    return [value] if isinstance(value, str) else [v for v in value or [] if isinstance(v, str)]


def named_in(details: list) -> list[str]:
    """What the lines of an error are about: names of columns and parts, without the words of the program for them."""
    return [s for one in details for s in _strings([*one.values()] if isinstance(one, dict) else one)]


def _strings(node: Any) -> Iterable[str]:
    if isinstance(node, str):
        yield node
    elif isinstance(node, dict):
        for k, v in node.items():
            yield str(k)
            yield from _strings(v)
    elif isinstance(node, list | tuple):
        for v in node:
            yield from _strings(v)


def _is_step(step: Any) -> bool:
    return isinstance(step, dict) and isinstance(step.get("op"), str)


def told(asked: dict) -> set[str]:
    """The words of a call. The assistant wrote them, so they are no news to it."""
    fixes = [asked.get(k) for k in ("step", "steps") if asked.get(k)]
    return {w for text in _strings(asked) for w in _words(text)} | _in_words(fixes)


def _replaced(node: Any, old: str, new: str) -> Any:
    """The same answer with other words in every text."""
    if isinstance(node, dict):
        return {k: _replaced(v, old, new) for k, v in node.items()}
    if isinstance(node, list | tuple):
        return [_replaced(v, old, new) for v in node]
    return node.replace(old, new) if isinstance(node, str) else node


def _in_words(node: Any) -> set[str]:
    """The words and the numbers of a setting, also those that are keys."""
    return {*_words(json.dumps(node, ensure_ascii=False, default=str))}


# ---- answers that need more than leaving out lines


def _query(gate: Gate, asked: dict, result: dict) -> dict:
    gate.held += 1
    # SQL can turn a value into a number of rows, so this number is a rough one.
    total, seen, least = result.get("total"), len(result["rows"]), gate.judge.smallest
    if total is None:
        said: Any = f"more than {seen}" if seen >= least else f"fewer than {least}"
    else:
        said = (
            roughly(total) if total >= least else f"fewer than {least}"
        )  # none or one: that would answer about one row
    return {
        "columns": result["columns"],
        "rows": said,
        "next": "For totals, use summarize, describe_groups or chart on the table itself, with `where` for a part of the "
        "rows. To join tables use save_combine: a table saved from SQL sends no numbers until the user allows it.",
    }


def roughly(rows: int) -> str | int:
    """A number of rows with one digit that counts."""
    if rows < 10:
        return rows
    size = 10 ** (len(str(rows)) - 1)
    return f"about {round(rows / size) * size:,}"


def _step_counts(gate: Gate, lines: list[dict]) -> tuple[list[dict], str | None]:
    """Rows before and after each step, and what to say of the rows at the end if that is not their exact number. A
    step that takes away a few rows, or none, does not say which of the two, nor does one that leaves so few."""
    least, out = gate.judge.smallest, []
    said: str | None = None
    for line in lines:
        had, has = line.get("before"), line.get("after")
        line = line if said is None else {**line, "before": said}
        if _whole(had) and _whole(has):
            if has < least:
                said = f"fewer than {least}"
            elif line.get("op") in ROW_REMOVING:
                said = (said or f"{had:,} or a few less") if had - has < least else None
            if said is not None:
                gate.held += 1
                line = {**line, "after": said}
        out.append(line)
    return out, said


def _whole(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _described(gate: Gate, asked: dict, result: dict) -> dict:
    """The numbers of rows of every table, those of a table that a query made only roughly."""
    tables = {}
    for name, table in result["tables"].items():
        if name in gate.judge.unsure:
            gate.held += 1
            table = {k: table[k] for k in ("rows", "types", "made_from", "used_by") if k in table}
            table["rows"] = roughly(table["rows"]) if _whole(table.get("rows")) else table.get("rows")
        else:
            table = gate.without_rare(name, table)
            log, said = _step_counts(gate, table.get("log") or [])
            table = {**table, "log": log} | ({"rows": said} if said else {})
        tables[name] = table
    return _new_file(gate, asked, _few_classes(gate, asked, {**result, "tables": tables}))


def _steps_log(gate: Gate, asked: dict, result: Any) -> Any:
    lines = [
        {**s, "apart": "some rows"} if "apart" in s else s for s in _step_counts(gate, result["steps"])[0]
    ]
    return _count(gate, asked, {**result, "steps": lines})


def _tried(gate: Gate, asked: dict, result: dict) -> dict:
    """What one more step would do."""
    result = {
        k: v
        for k, v in result.items()
        if k not in ("examples", "examples_are", "become_one", "become_one_in_all")
    }
    gate.held += 1
    if "rows_after" in result:
        line = {"op": (asked.get("step") or {}).get("op")}
        line |= {"before": result["rows_before"], "after": result["rows_after"]}
        result = {**result, "rows_after": _step_counts(gate, [line])[0][0]["after"]}
    result = _profile(gate, asked, result)
    least = gate.judge.smallest
    for one in result.get("changed") or []:
        if _whole(one.get("rows")) and one["rows"] < least:
            one["rows"] = f"fewer than {least}"
    return result


def _card(gate: Gate, asked: dict, result: dict) -> dict:
    """The card of a model line by line, so that one line with a name in it does not take the others along. The largest
    error is that of one row, so it stays here."""
    lines = [line for line in result["text"].splitlines() if line.strip()]
    # Which categories no row has is a count of 0, and their names were typed by somebody.
    lines = [_AWAY.sub(r"\1", line) for line in lines if "Can never predict" not in line]
    text = [_LARGEST.sub("", line) for line in lines]
    gate.held += sum(a != b for a, b in zip(lines, text, strict=True))
    return {**result, "text": [line for line in text if re.search(r"\w", line)]}


_AWAY = re.compile(r"(\d+ categor(?:y|ies) without training rows\.) .*")
_FIGURE = r"[-+±\d.,e%]*\d[\d.,e+%]*"
_LARGEST = re.compile(
    rf"(?i)\b(?:max_error|largest error)\b[^\w\n]*(?:{_FIGURE}|\s|±|\(|\)|to\b|and\b|between\b|[|:,;])*"
)


_MEASURED = re.compile(r"(?i)\b(?:max_error|largest error)\b\W{0,3}[-+]?\d")


def _no_figures(node: Any) -> Any:
    """The same without its measured numbers, and without the sentences that repeat them."""
    if isinstance(node, dict):
        kept = {k: _no_figures(v) for k, v in node.items() if not isinstance(v, float)}
        return {
            k: v for k, v in kept.items() if not (k in _SAID and isinstance(v, str) and re.search(r"\d", v))
        }
    if isinstance(node, list | tuple):
        return [_no_figures(v) for v in node if not isinstance(v, float)]
    return node


_SAID = {"sentence", "words", "verdict", "says", "said", "note", "why", "text"}


def _unusual_beside(gate: Gate, asked: dict, result: dict) -> dict:
    """How far searches for unusual rows agree, without single rows and without numbers of a few."""
    least = gate.judge.smallest

    def about(node: Any) -> Any:
        return f"fewer than {least}" if _whole(node) and 0 < node < least else node

    gate.held += len(result.get("top") or [])
    return {k: about(v) for k, v in result.items() if k not in ("top", "runs")} | {
        "runs": [{k: v if k == "run" else about(v) for k, v in r.items()} for r in result["runs"]]
    }


def _made_again(gate: Gate, asked: dict, result: dict) -> dict:
    """What was made again. A person may have put results into the report that an assistant does not get, so the
    sentences and the lines with their old and new numbers stay here. `read_report` looks at each result by itself."""
    results = []
    for one in result.get("results") or []:
        gate.held += bool(one.get("lines") or one.get("text"))
        results.append({k: v for k, v in one.items() if k not in ("lines", "text", "was")})
    beside = [{k: t[k] for k in ("table", "results")} for t in result.get("beside") or []]
    return _new_file(gate, asked, {**result, "results": results, "beside": beside})


# How many people have two rows of the same moment, see `portable_sources.same_moment`.
_AT_ONE_MOMENT = re.compile(r"\b\d[\d,]* (value|moment)s?((?: of .{1,200}?)?) (?:has|have) several rows in")
_FEW_ROWS = re.compile(
    r"(?<='none' in )[\d,]+ rows\b|(?<=real blanks there, in )[\d,]+ rows\b|(?<=is blank in )[\d,]+ of [\d,]+ rows\b|(?<=, in )[\d,]+ rows?(?=\.$)|(?<=': )[\d,]+ of [\d,]+ values\b"
)
# With rows kept together by a person, their number can be that of the rows of one person.
_TWINS = re.compile(
    r"(?P<start>^|(?<=[.!?:] ))?\b[\d,]+ of [\d,]+ test rows(?= are the same as a row that models learn from)"
)
_LONG_NUMBER = re.compile(r"(?<!\d)(?!(?:19|20)\d\d(?!\d))\d{4,}")
# What an error about a file shows of its rows, and what stands there instead.
_OF_FILE: dict[str, list[tuple[re.Pattern, str]]] = {
    "names_or_data": [
        (re.compile(r"Are these the names of the columns: .*\? They look", re.S), "The first row looks")
    ],
    "two_rows": [
        (re.compile(r"(Do the names stand in two rows, \d+ and \d+): .*\? If so", re.S), r"\1? If so")
    ],
    **{key: [(re.compile(r" ?\bLine [\d,]+: .*", re.S), "")] for key in ("long_lines", "short_lines")},
    "encoding": [
        (re.compile(r"The file reads \".*\" as cp1252\.", re.S), "The letters can be read in two ways.")
    ],
    "misfits": [(re.compile(r"[\d,]+ of [\d,]+ values are"), "some values are")],
    **{
        key: [(re.compile(r"((?:could|can)(?: not|not) be read|valid JSON)\b.*", re.S), r"\1.")]
        for key in ("unreadable", "schema")
    },
    **{key: [] for key in ("title_rows", "parts_differ", "decimal_mark", "two_ways")},
}


_UNNAMED = {*_OF_FILE} - {"misfits", "decimal_mark", "two_ways"}  # these are about a column with its name


_DIFFER = re.compile(r"(?<=The parts are not alike\. ).*?(?= Put them together all the same)", re.S)


def _parts_in_numbers(details: list) -> Callable[[re.Match], str]:
    """How parts differ, without the names of their columns."""
    said = []
    for one in details:
        if isinstance(one, dict) and "part" in one:
            lacks, more = len(one.get("lacks", ())), len(one.get("more", ()))
            words = [f"lacks {lacks}"] if lacks else []
            words += [f"has {more} more"] if more else []
            said.append(f"{one['part']} {' and '.join(words)}")
    text = f"Compared with the columns of the others: {'; '.join(said[:3])}. A person can match them in the workbench."
    return lambda _: text


def _new_file(gate: Gate, asked: dict, result: dict) -> dict:
    """What differs from the file before. A blank or a new label can be that of one person, so its rows stay uncounted.
    A file can be about one person, too, so of the files of a table only their number is told."""

    def walk(node: Any) -> Any:
        if isinstance(node, dict):
            parts = {k for k, v in node.items() if k == "files" and isinstance(v, list | tuple)}
            gate.held += len(parts)
            return {k: len(v) if k in parts else walk(v) for k, v in node.items()}
        if isinstance(node, list | tuple):
            return [walk(v) for v in node]
        if not isinstance(node, str):
            return node
        said, times = _FEW_ROWS.subn("some rows", node)
        gate.held += times
        return said

    result = walk(result)
    if asked.get("table") in gate.judge.tables:
        result = gate.without_rare(asked["table"], result)
    return _count(gate, asked, result)


def _updated(gate: Gate, asked: dict, result: dict) -> dict:
    """A table that was read again from its file."""
    least = gate.judge.smallest
    said = re.sub(
        r"\b(\d+)(?= rows? now| before\.)",
        lambda n: f"fewer than {least}" if 0 < int(n[0]) < least else n[0],
        re.sub(r"(?<=\d),(?=\d{3})", "", result["said"]),
    )
    return _new_file(gate, asked, {**result, "said": said})


_FEW_TEXTS = re.compile(r"(?<=': )[\d,]+ texts? says? that")


def _copied(gate: Gate, asked: dict, result: dict) -> dict:
    """A table that was copied from a database. How far it reaches is the time of one row."""
    least, out = gate.judge.smallest, _new_file(gate, asked, result)
    if "notes" in out:
        out["notes"] = [_FEW_TEXTS.sub("some texts say that", n) for n in out["notes"]]
    if came := out.get("remote"):
        out["remote"] = {
            k: f"fewer than {least}" if _whole(v) and v < least else v
            for k, v in came.items()
            if k in ("way", "read", "added", "changed", "removed")
        }
    return out


def _run_told(gate: Gate, run: dict) -> dict:
    """One run of a pipeline. Its sentences hold counts of single rows, and rules with values that a person typed."""
    out = {k: run[k] for k in ("started", "who", "result", "version", "table", "pipeline") if k in run}
    if rows := run.get("rows"):
        least = gate.judge.smallest
        out["rows"] = {
            t: [f"fewer than {least}" if _whole(n) and n < least else n for n in both]
            for t, both in rows.items()
        }
    for key, says in (
        ("unmet", "Rows broke a rule, so nothing was replaced. A person can see them under Data, Pipelines."),
        ("question", "Some test rows were not found again. A person has to say what to do about them."),
        ("error", "The run did not end well. The page Data, Pipelines says why."),
    ):
        if run.get(key):
            gate.held += 1
            out[key] = says
    return out


def _pipelines(gate: Gate, asked: dict, result: dict) -> dict:
    """What a pipeline does and how it stands."""

    def one(found: dict) -> dict:
        out = {
            k: found[k]
            for k in ("name", "table", "steps", "expected", "late", "waits", "last_good")
            if k in found
        }
        out |= {"runs": [_run_told(gate, r) for r in found.get("runs", [])]}
        if found.get("last"):
            out["last"] = _run_told(gate, found["last"])
        if found.get("question"):
            out["question"] = _run_told(gate, {"question": True})["question"]
        return out

    return {"pipelines": [one(p) for p in result["pipelines"]]} if "pipelines" in result else one(result)


def _ran(gate: Gate, asked: dict, result: dict) -> dict:
    late = {"now_outdated": result["now_outdated"]} if result.get("now_outdated") else {}
    return _run_told(gate, result) | late


def _all_unknown_text(gate: Gate, result: dict) -> bool:
    """Whether the row that a file takes its names from can be one of data: every column holds text, and none has a name
    known here."""
    if not data.may_lack_names(result["file"]) or not data._all_text(
        {c["name"]: c["type"] for c in result["columns"]}
    ):
        return False
    store = gate.judge.store
    return not any(
        c["name"] in data.table_types(store, t) for c in result["columns"] for t in gate.judge.tables
    )


def _looked(gate: Gate, asked: dict, result: dict) -> dict:
    """A file that is in no project yet, so nobody has said who its rows are about: its columns, what is in doubt, and
    roughly how many rows it has."""
    questions = []
    # The row can also be a guess, below what looks like titles.
    called = ["" if re.fullmatch(r"column \d+", c["name"]) else c["name"] for c in result["columns"]]
    above = [n for n, c in zip(called, result["columns"], strict=True) if not data._all_text({n: c["type"]})]
    unsure = asked.get("header_row") is None and (
        any(q["code"] == "names_or_data" for q in result["questions"])
        or (data.may_lack_names(result["file"]) and bool(above) and data.can_be_data(called, above))
    )
    if not unsure and asked.get("header_row") is None and _all_unknown_text(gate, result):
        unsure = True
        questions.append(
            {
                "code": "names_or_data",
                "text": "Every column holds text, so nobody can tell whether the first row has the names of the columns or "
                "is one of data. Ask the user.",
                "setting": "header_row",
            }
        )
    for one in result["questions"]:
        if types := one["setting"].get("types"):  # its words show a value
            what = (
                "The day or the month first"
                if one["code"] == "day_or_month"
                else f"A {'comma' if one['code'] == 'commas' else 'dot'} for thousands or decimals"
            )
            columns = ", ".join(f"'{c}'" for c in types)
            said = f"{what}, in {columns}? Ask the user, then give the type of these columns."
            questions.append({"code": one["code"], "text": said, "setting": one["setting"]})
            continue
        asks = gate.plainly(PipelineError(one["text"], one["code"], one.get("details", [])))
        questions.append({"code": one["code"], "text": str(asks), "setting": one["setting"]})
    gate.held += 1
    out = {k: result[k] for k in ("file", "bytes", "exact") if k in result} | {"questions": questions}
    out["settings"] = {k: v for k, v in result["settings"].items() if k != "sql"}
    if _whole(rows := result["rows_in_file"]):
        out["rows"] = roughly(rows) if rows >= gate.judge.smallest else f"fewer than {gate.judge.smallest}"
    inside = {*gate._may_name(p["name"] for p in result["parts"])}
    out["parts"] = [
        {"name": p["name"]}
        | ({"rows": roughly(p["rows"])} if _whole(p["rows"]) and p["rows"] >= gate.judge.smallest else {})
        for p in result["parts"]
        if p["name"] in inside
    ]
    out["columns"] = [{k: c[k] for k in ("name", "type")} for c in result["columns"]]
    out["does_not_fit"] = [*result["misfits"]]
    return out


def _matched(gate: Gate, asked: dict, result: dict) -> dict:
    """A combination that was tried. Spellings that a person took for the same name, and texts that would become
    numbers, are values of rows."""

    def walk(node: Any) -> Any:
        if isinstance(node, dict):
            out = {k: walk(v) for k, v in node.items()}
            if isinstance(pairs := out.get("same"), dict) and not _in_words(pairs) <= gate.said:
                gate.held += 1
                out["same"] = "names that a person has matched"
            return out
        return [walk(v) for v in node] if isinstance(node, list | tuple) else node

    result = walk(result)
    if isinstance(shown := result.get("preview"), dict):  # its rows stay here, and equations need the names
        base = result["recipe"].get("base")
        there = gate.judge.columns(base) if base else set()
        result["new_columns"] = [c for c in shown.get("columns") or [] if c not in there]
        for column in result["new_columns"]:
            if gate.put_together(column):
                gate.said.update(_words(column))
    for one in result.get("mixed") or []:
        gate.held += 1
        plain = f"{one['column']} is number in some tables and text in others. See `read`."
        result = _replaced(result, one["said"], plain)
    if "mixed" in result:
        result["mixed"] = [
            {
                "column": m["column"],
                "numbers_in": m["numbers_in"],
                "text_in": [t["table"] for t in m["text_in"]],
            }
            for m in result["mixed"]
        ]
    return _count(gate, asked, result)


def _fixes(gate: Gate, asked: dict, result: dict) -> dict:
    """What saved fixes would do, without the rows that show it, or the steps of the table with them."""
    if "rows" in result:
        gate.held += 1
        result = {k: v for k, v in result.items() if k != "rows"}
        result["looked_at"] = roughly(result["looked_at"])  # the fixes before may have taken a few away
    if _whole(gone := result.get("removed")) and gone < gate.judge.smallest:
        gate.held += 1
        result = {**result, "removed": f"fewer than {gate.judge.smallest}"}  # none or a few: not told apart
    if isinstance(result.get("steps"), list):
        result = {**result, "steps": _step_counts(gate, result["steps"])[0]}
    return result


def _to_save(gate: Gate, asked: dict, result: dict) -> dict:
    """Values that were typed into fixes stay here, so the person has to look at them in the workbench."""
    if not result.get("values"):
        return result
    gate.held += 1
    out = {k: v for k, v in result.items() if k != "values"} | {"values_in_it": len(result["values"])}
    if "next" in out:
        out["next"] = (
            "It holds values that are not sent here. Ask the user to look at them in the workbench. If they may go to "
            "other projects, call again with values_seen; the user is then asked for a yes."
        )
    return out


def _few_classes(gate: Gate, asked: dict, result: Any) -> Any:
    """How many rows have each outcome in a part of a split, unless they are few."""
    least = gate.judge.smallest

    def counts(node: Any) -> Any:
        if isinstance(node, dict):
            return {k: counts(v) for k, v in node.items()}
        if isinstance(node, list | tuple):
            return [counts(v) for v in node]
        few = _whole(node) and node < least
        gate.held += few
        return f"fewer than {least}" if few else node

    def walk(node: Any) -> Any:
        if isinstance(node, dict):
            return {k: counts(v) if k in ("outcomes", "outcome_rows") else walk(v) for k, v in node.items()}
        return [walk(v) for v in node] if isinstance(node, list | tuple) else node

    return walk(result)


def _handled(gate: Gate, asked: dict, result: dict) -> dict:
    """Rows to handle at a limit. The sentence and the share say the same numbers once more."""
    held = gate.held
    out = _few_counts(gate, asked, {k: v for k, v in result.items() if k != "run"})
    if gate.held > held:
        out = {k: v for k, v in out.items() if k not in ("words", "share", "threshold")}
    return {"run": result.get("run"), **out}


def _rule_told(gate: Gate, rule: dict) -> dict:
    """A rule without the values that a person typed into its formula or its condition. A condition can pick a single
    person, so the limit beside it stays here too."""

    def told(key: str, value: Any) -> Any:
        if key in ("formula", "when") and value:
            return gate._masked(value)
        hidden = key in ("min", "max") and value is not None and rule.get("when")
        return "…" if hidden and not {*_words(str(value))} <= gate.said else value

    return {k: told(k, v) for k, v in rule.items()}


def _contract(gate: Gate, table: str, result: dict) -> dict:
    """A contract without closed columns and, in "Results only", without the values of people. It has to stay a
    contract: a list that lacks a label would refuse a good file, and a rule without its condition would hold for every
    row. So each goes whole, and the contract says so."""
    head, whole = result["contract"].split("[table]", 1)[0], tomllib.loads(result["contract"])
    closed, now = gate.judge.closed, data.names_now(gate.judge.store, table)
    people = gate._people[table] if gate.on else set()
    shared = gate.judge.about(table)["shared"] if gate.on else set()

    def is_told(labels: Iterable) -> bool:
        return not gate.on or all(
            not isinstance(v, str) or v in shared or {*_words(v)} <= gate.said for v in labels
        )

    def may_go(rule: dict, names: dict[str, str]) -> bool:
        if closed & {names.get(c, c) for c in core.rule_columns(rule)}:
            return False
        column = rule.get("column")
        return not gate.on or (
            names.get(column, column) not in people
            and is_told(rule.get("allowed", ()))
            and _rule_told(gate, rule) == rule
            and gate._known(rule.get("pattern", ""))
        )

    shut = [c for c in whole["columns"] if now.get(c, c) in closed]
    for column in shut:
        del whole["columns"][column]
    if key := [c for c in whole["table"].pop("key", []) if c not in shut]:
        whole["table"]["key"] = key
    given = whole.pop("rules", [])
    if kept := [r for r in given if may_go(r, now)]:
        whole["rules"] = kept
    gone, without = len(given) - len(kept), []
    for column, given in whole["columns"].items():
        keep = {"type", "max_missing_pct", "optional"} if now.get(column, column) in people else {*given}
        keep -= {k for k in ("labels", "allowed") if not is_told(given.get(k, ()))}
        if gate.on and not gate._known(given.get("pattern", "")):
            keep -= {"pattern"}
        gone += bool({"min", "max", "allowed", "pattern"} & ({*given} - keep))
        if "labels" in {*given} - keep:
            without.append(column)
        whole["columns"][column] = {k: v for k, v in given.items() if k in keep}
    lines, saved = [], rules.of(gate.judge.store, table)
    for line in head.splitlines():  # rules that only the project can check stand there in words
        if any(line == _as_comment(r) and not may_go(r, {}) for r in saved):
            gone += 1
        else:
            lines.append(line)
    if not any(line.startswith("#   ") for line in lines):
        lines = lines[:1]  # nothing is left of that list
    if shut:
        lines.append(f"# Columns left out, because they are closed to assistants: {len(shut)}")
    if gone:
        lines.append(f"# Rules left out, because they hold values that are not sent: {gone}")
    if without:
        lines.append(
            f"# Columns whose list of labels is left out, because it is not sent: {', '.join(without)}"
        )
    if shut or gone or without:
        lines.append(
            f"# A person gets the whole contract with: {command(gate.judge.store, 'contract', table)}"
        )
    gate.held += gone + len(without)
    return {**result, "contract": "\n".join([*lines, tomli_w.dumps(whole)])}


def _scored(gate: Gate, asked: dict, result: dict) -> dict:
    """A file with predictions. Its new columns, such as `won_place` or `reason_1`, get their names from the program."""
    names = gate.judge.names()
    for column in result.get("columns", ()):
        made = [column.removeprefix(f"{n}_") for n in names if column.startswith(f"{n}_")]
        if re.fullmatch(r"reason_\d+", column) or any(_all_known(m.replace("_", " "), ()) for m in made):
            gate.said.update(_words(column))
    return result


def _as_comment(rule: dict) -> str:
    """How a contract names a rule that a file cannot be checked with."""
    return f"#   {' '.join(core.rule_words(rule).split())}"


def _checked(gate: Gate, asked: dict, result: dict) -> dict:
    """A file against a contract. A check that a few rows break, or none, does not say which of the two."""
    least, rows = gate.judge.smallest, result.get("rows") or 0
    few, lines, said = f"fewer than {least} rows, or none", [], []
    for one in result.get("checks", []):
        name, found = one["check"], one.get("actual")
        one, people = {k: v for k, v in one.items() if k not in ("rows", "people")}, one.get("people")
        broken = None
        if (
            name.startswith("rows.")
            or name in ("columns.missing", "columns.extra")
            or "not checked" in str(found)
        ):
            pass
        elif people is not None:
            broken = people
        elif name.endswith(".missing_pct") and _number(found):
            broken = round(found * rows / 100)
        elif name == "key.unique" and _whole(found):
            broken = found
        elif name == "freshness":
            one["actual"] = "not sent: the newest day is that of one row"
        elif name.endswith(".labels"):
            one["actual"] = "no new labels" if one["status"] == "pass" else "new labels"
        elif found == "no rows" or found == one.get("expected"):
            broken = 0
        elif number := re.match(r"([\d,]+) (?:of|value)", str(found)):
            broken = int(number[1].replace(",", ""))
        if broken is not None and broken < least:
            gate.held += 1
            said.append(name)
            one = {**{k: v for k, v in one.items() if k != "status"}, "actual": few}
        lines.append(one)
    out = {**result, "checks": lines}
    if said:
        left = {one.get("status") for one in lines}
        out["status"] = "fail" if "fail" in left else f"{len(said)} checks: {few}"
    return out


def _count(gate: Gate, asked: dict, result: Any) -> Any:
    """A table that was made or changed: how many rows it has, unless they are few."""
    least = gate.judge.smallest

    def walk(node: Any, key: str = "") -> Any:
        if isinstance(node, dict):
            return {k: walk(v, k) for k, v in node.items()}
        few = isinstance(node, int) and not isinstance(node, bool) and 0 < node < least
        return f"fewer than {least}" if few and key in ("rows", "rows_after", "matched", "count") else node

    return walk(result)


def _kept(gate: Gate, asked: dict, result: Any) -> Any:
    """A combination that was saved. The exact number of groups could tell whether anybody is in a narrow range."""
    if (asked.get("recipe") or {}).get("how") == "groups" and _whole(rows := result.get("rows")):
        gate.held += 1
        result = {**result, "rows": roughly(rows) if rows >= 10 else "fewer than 10"}
    return _count(gate, asked, result)


_PROFILE = {
    *("name", "type", "count", "missing", "missing_pct", "unique", "kind", "mean", "sd", "skew", "zeros"),
    *("quantiles", "top", "other", "unfit_target", "warning", "warnings", "suspect", "note", "notes", "role"),
}


def _profile(gate: Gate, asked: dict, result: dict) -> dict:
    """Quantiles in place of the smallest and largest value, and only labels that many share."""
    about = gate.judge.about(asked["table"])

    def column(one: dict) -> dict:
        out = {k: v for k, v in one.items() if k in _PROFILE}
        gate.held += "min" in one or "max" in one
        if one.get("name", asked.get("column")) in about["hidden"] | gate._people[asked["table"]]:
            gate.held += "top" in out
            return {
                k: v for k, v in out.items() if k not in ("top", "other", "mean", "sd", "skew", "quantiles")
            }
        if "top" in out:
            shown = [
                t for t in out["top"] if set(_forms(t["value"])) & about["shared"] or _number(t["value"])
            ]
            shown = [t for t in shown if t["count"] >= gate.judge.smallest]
            rest = sum(t["count"] for t in out["top"]) - sum(t["count"] for t in shown)
            gate.held += len(out["top"]) - len(shown)
            out |= {"top": shown, "other": (out.get("other") or 0) + rest}
            if 0 < out["other"] < gate.judge.smallest:
                out["other"] = f"fewer than {gate.judge.smallest}"
        return out

    out = {**result}
    for key in ("before", "after"):
        if isinstance(out.get(key), dict):
            out[key] = column({**out[key], "name": result.get("column")})
    if "columns" in result:
        out["columns"] = [column(c) if isinstance(c, dict) else c for c in result["columns"]]
    return _count(gate, asked, out)


def _number(value: Any) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool)


def _overview(gate: Gate, asked: dict, result: dict) -> dict:
    """An overview of groups, hidden the way a report hides it."""
    result = {
        **result,
        "rows": [r for r in result["rows"] if "name" in r],
    }  # of a closed column only numbers are left
    finding = {
        "request": {"action": "describe_groups", "params": asked},
        **{
            k: v
            for k, v in (("columns", result["columns"]), ("rows", result["rows"]), ("table", asked["table"]))
        },
        "text": result.get("sentence"),
        "notes": [c["detail"] for c in result.get("checks", []) if not c["ok"]],
    }
    finding["facts"] = holds.facts(gate.judge.store, finding)
    left = holds.without(finding, {"rows": "hide", "groups": "hide"}, gate.judge.smallest)
    gate.held += "left_out" in left
    rare = gate.judge.about(asked["table"])["rare"]
    rows = [r for r in left.get("rows", []) if str(r.get("name", "")).rpartition(" = ")[2] not in rare]
    out = {k: result[k] for k in ("question", "method", "n", "groups") if k in result}
    return out | {
        "sentence": left.get("text"),
        "columns": left.get("columns"),
        "rows": rows,
        "notes": left.get("notes"),
    }


def _summary(gate: Gate, asked: dict, result: dict) -> dict:
    """A pivot table: lines of small groups go, and as many others as it takes that they cannot be worked out."""
    result = _only_how_many(gate, result)
    keys, names = result["by"], result["columns"]
    small = gate.judge.groups(asked["table"], keys, asked.get("where"), asked.get("value"))
    rare = gate.judge.about(asked["table"])["rare"]
    lines = [dict(zip(names, line, strict=True)) for line in result["rows"]]
    labels = [tuple(_text(line[k]) for k in keys) for line in lines]
    gone = {
        i
        for i, (line, label) in enumerate(zip(lines, labels, strict=True))
        if label in small or rare & set(label) or 0 < line["rows"] < gate.judge.smallest
    }
    if gone:
        gone = holds._alike(labels, [line["rows"] for line in lines], gone)
    gate.held += len(gone)
    return {**result, "rows": [line for i, line in enumerate(result["rows"]) if i not in gone]}


def _cross(gate: Gate, asked: dict, result: dict) -> dict:
    """A table of two labels: small cells go, and as many others as it takes that they cannot be worked out."""
    if "table" not in result or "counts" not in result["table"]:
        return result
    found, least = result["table"], gate.judge.smallest
    names, across = [_text(v) for v in found["rows"]], [_text(v) for v in found["columns"]]
    cells = {(i, j): n for i, line in enumerate(found["counts"]) for j, n in enumerate(line)}
    by_people = gate.judge.groups(asked["table"], [asked["first"], asked["second"]], asked.get("where"))
    small = {c for c, n in cells.items() if 0 < n < least or (names[c[0]], across[c[1]]) in by_people}
    gone = holds.to_hide(cells, small) if small else set()
    gate.held += len(gone)
    shown = {
        k: [[None if (i, j) in gone else v for j, v in enumerate(line)] for i, line in enumerate(found[k])]
        for k in ("counts", "standardized_residuals")
        if k in found
    }
    rare = gate.judge.about(asked["table"])["rare"]
    keep = [i for i, n in enumerate(names) if n not in rare]
    shown = {k: [v[i] for i in keep] for k, v in shown.items()}
    return {
        **result,
        "table": {"rows": [found["rows"][i] for i in keep], "columns": found["columns"], **shown},
    }


def _spread(gate: Gate, asked: dict, result: dict) -> dict:
    """Classes of a histogram: small ones are joined with their neighbours, and the ends are left open."""
    if "edges" not in result:
        return result
    if "groups" in result or asked.get("by"):
        result = _groups_of(gate, asked, result)
    edges, least = result["edges"], gate.judge.smallest
    lists = [result["counts"]] if "counts" in result else [g["counts"] for g in result["groups"]]
    if not lists:
        return result
    joined, waiting = [], None
    for i in range(len(edges) - 1):
        start = i if waiting is None else waiting
        sums = [sum(c[start : i + 1]) for c in lists]
        if all(s == 0 or s >= least for s in sums) and any(sums):
            joined.append((start, i + 1))
            waiting = None
        else:
            waiting = start
    if waiting is not None and joined:
        start, _ = joined.pop()
        joined.append((start, len(edges) - 1))
    if not joined:
        raise refusal("Every class of this histogram would hold only a few rows.")
    gate.held += 1
    ends = [None, *(edges[b] for _, b in joined[:-1]), None]
    out = {k: v for k, v in result.items() if k not in ("edges", "counts", "groups", "quartiles", "bins")}
    out |= {"edges": ends, "open": "The first class has no lower and the last no upper end here."}
    if "quartiles" in result:
        out["quartiles"] = result["quartiles"]
    if "counts" in result:
        return out | {"counts": [sum(lists[0][a:b]) for a, b in joined]}
    groups = [{**g, "counts": [sum(g["counts"][a:b]) for a, b in joined]} for g in result["groups"]]
    return out | {"groups": groups}


def _groups_of(gate: Gate, asked: dict, result: dict) -> dict:
    """Without the small groups, and without a sentence that could name one."""
    by = asked.get("by") or asked.get("colour")
    if not isinstance(by, str):
        return result
    small = gate.judge.groups(asked["table"], [by], asked.get("where"), asked.get("column"))
    if not small:
        return result
    gate.held += 1
    out = {k: v for k, v in result.items() if k not in ("sentence", "doubt")}
    if "groups" in out:
        out["groups"] = [
            g for g in out["groups"] if not {(_text(g.get(k)),) for k in ("name", "group")} & small
        ]
    return out


def _boxes(gate: Gate, asked: dict, result: dict) -> dict:
    """Quartiles and averages. The ends of the lines and the dots are rows."""
    if "groups" not in result or "edges" in result:
        return _spread(gate, asked, result)
    keep = ("name", "rows", "q1", "median", "q3", "mean")
    result = _groups_of(gate, asked, result)
    gate.held += 1
    return {**result, "groups": [{k: g[k] for k in keep if k in g} for g in result["groups"]]}


_CHARTS: dict[str, Callable] = {
    **dict.fromkeys(("histogram",), _spread),
    **dict.fromkeys(("box", "steps"), _boxes),
    **dict.fromkeys(
        ("bars", "line", "beside", "stacked", "share", "averages"), lambda gate, asked, result: result
    ),
}


def _only_how_many(gate: Gate, result: dict) -> dict:
    """A table or a chart without the listed categories that no row has: which they are is a count of 0."""
    if not (absent := result.get("absent")):
        return result
    gate.held += 1
    away, by = {*absent["names"]}, result.get("by")
    by = by[0] if isinstance(by, list) else by
    out = {k: v for k, v in result.items() if k != "absent"} | {"categories_without_rows": len(away)}

    def stays(line: Any) -> bool:
        label = line[0] if isinstance(line, list) else line.get(by, line.get("name"))
        return label not in away

    for part in ("rows", "groups"):
        if isinstance(result.get(part), list):
            out[part] = [line for line in result[part] if stays(line)]
    if isinstance(result.get("groups"), int) and "rows" in out:
        out["groups"] -= len(result["rows"]) - len(out["rows"])
    if "notes" in out:
        out["notes"] = [n for n in out["notes"] if not n.startswith("Without rows: ")]
    return out


def _chart(gate: Gate, asked: dict, result: dict) -> dict:
    kind, chosen = result.get("kind"), gate._as_made.get("settings") or {}
    labels = [chosen["across"]] if gate.is_label(result["table"], chosen.get("across") or "") else []
    gate.check("chart", {**chosen, "table": result.get("table"), "by": labels})
    if kind not in _CHARTS:
        raise refusal(
            f"The chart '{kind}' draws single rows or small cells. Try bars, box, histogram or averages."
        )
    asked.update(
        {k: v for k, v in chosen.items() if k in ("across", "colour", "panels", "up", "where")},
        table=result["table"],
    )
    drawn = _only_how_many(gate, result["result"])
    return {**result, "result": _drawn(gate, asked, kind, drawn)}


def _drawn(gate: Gate, asked: dict, kind: str, result: dict) -> dict:
    """What a chart shows, and each of its panels under the same rules, by the rows of that panel."""
    out = _CHARTS[kind](gate, asked, result)
    if not result.get("panels"):
        return out
    panels = []
    for one in result["panels"]:
        only = _filter(gate, asked["table"], {"column": result["panels_of"], "values": [one["name"]]})
        where = f"({asked['where']}) and ({only})" if asked.get("where") else only
        part = {k: v for k, v in asked.items() if k != "panels"} | {"where": where}
        drawn = {**one["result"], "sentence": one["sentence"]}
        try:
            seen = gate._lines("chart", part, _CHARTS[kind](gate, part, drawn))
        except PipelineError:  # every class of its histogram is too small
            gate.held += 1
            continue
        seen = gate._looked_up("chart", part, {"result": seen})["result"]
        said = {"sentence": seen["sentence"]} if "sentence" in seen else {}
        panels.append({"name": one["name"], "rows": one["rows"], **said})
    return {**out, "panels": panels}


def _rules(gate: Gate, asked: dict, result: dict) -> dict:
    """A rule that only a few rows break, or none, stays on the list without saying which of the two."""
    least = gate.judge.smallest
    if "rules" not in result:
        return result
    lf, _ = data.scoped_scan(gate.judge.store, asked["table"])
    schema, size = lf.collect_schema(), gate.judge.size(asked["table"])
    given = asked.get("rules") or rules.of(gate.judge.store, asked["table"])

    def people(rule: dict, which: int = 0) -> int:
        """How many people have a row that breaks it, or, with 1, that it looks at."""
        try:
            broken = lf.filter(core.rule_tests(rule, schema)[which])
            return broken.select(size).collect(engine="streaming").item()
        except (PipelineError, pl.exceptions.PolarsError):
            return 0

    def line(one: dict, rule: dict) -> dict:
        if rule.get("when") and isinstance(one.get("of"), int) and people(rule, 1) < least:
            one = {**one, "of": f"fewer than {least}"}
            gate.held += 1
        few = isinstance(one.get("rows"), int) and (one["rows"] < least or people(rule) < least)
        gate.held += few
        left = {k: v for k, v in one.items() if k not in ("broken", "examples")}
        return {**left, "rows": f"fewer than {least}"} if few else one

    def typed(one: dict, rule: dict) -> dict:
        """The rule in words, and why it cannot be checked, without what a person typed."""
        safe = rule if asked.get("rules") else _rule_told(gate, rule)  # its own rules are no news to it
        if safe == rule:
            return one
        gate.held += 1
        why = {"not_checked": gate._masked(one["not_checked"])} if "not_checked" in one else {}
        return {**one, "rule": core.rule_words(safe), **why}

    held = gate.held
    checked = [line(one, rule) for one, rule in zip(result["rules"], given, strict=True)]
    out = {k: v for k, v in result.items() if k != "status" or gate.held == held}
    return out | {"rules": [typed(one, rule) for one, rule in zip(checked, given, strict=True)]}


def _few_counts(gate: Gate, asked: dict, result: Any) -> Any:
    """Every number of rows below the smallest group, wherever it stands."""
    least = gate.judge.smallest

    def walk(node: Any) -> Any:
        if isinstance(node, dict):
            return {k: walk(v) for k, v in node.items()}
        if isinstance(node, list | tuple):
            return [walk(v) for v in node]
        few = isinstance(node, int) and not isinstance(node, bool) and node < least
        gate.held += few
        return f"fewer than {least}" if few else node

    return walk(result)


def _verdicts(gate: Gate, asked: dict, result: Any) -> Any:
    """What a person found on a list, unless it is about a few rows."""
    least, sides = gate.judge.smallest, ("flagged", "others")

    def one(node: Any) -> Any:
        if isinstance(node, list | tuple):
            return [one(v) for v in node]
        if not isinstance(node, dict):
            return node
        node = {k: one(v) if k == "checked" else v for k, v in node.items()}
        found = {k: v for k in sides if isinstance(v := node.get(k), dict)}
        few = [k for k, v in found.items() if min(v["real"], v["checked"] - v["real"]) < least]
        if not few:
            return node
        gate.held += len(few)
        gone = {
            k: {"listed": found[k]["listed"], "real": f"fewer than {least} real or not real"} for k in few
        }
        return {**{k: v for k, v in node.items() if k not in ("words", "share")}, **gone}

    return one(result)


def _names_few(gate: Gate, table: str, where: str | None = None) -> Callable[[Any], bool]:
    """Whether a text names a label or a month that stands for a few people."""
    small: set[str] = set()
    lf, _ = data.scoped_scan(gate.judge.store, table)
    hidden = gate.judge.about(table)["hidden"]
    for column, kind in lf.collect_schema().items():
        if column in hidden or kind == pl.List or not (kind in (pl.String, pl.Boolean) or kind.is_temporal()):
            continue
        for period in ("month", "quarter", "year") if kind.is_temporal() and kind != pl.Time else ("",):
            key = f"{column}:{period}" if period else column
            for label in _small_labels(gate, table, key, where):
                name = (
                    _ways(key, label) - {label} if period else {f"{column} is {label}", f"{column} = {label}"}
                )
                small |= name or {label}
    if not small:
        return lambda text: False
    known = re.compile(
        "|".join(rf"(?<!\w){re.escape(s)}(?!\w)" for s in sorted(small, key=len, reverse=True))
    )
    return lambda text: isinstance(text, str) and bool(known.search(text))


def _since(gate: Gate, asked: dict, result: dict) -> dict:
    """What is new, gone or changed in an overview. Which labels few people shared before is not known any more, so the
    old sentences stay out, and so do the counts of then and now, whose difference can be one person."""
    few, lines = _names_few(gate, asked["table"], result.get("where")), []
    for line in result["since"]:
        if few(line.get("now")):
            gate.held += 1
            continue
        kept = ("id", "now") if line.get("now") else ()
        lines.append({k: line[k] for k in ("kind", "columns", "status", *kept) if k in line})
    return {**{k: v for k, v in result.items() if k != "choice"}, "since": lines}


def _findings(gate: Gate, asked: dict, result: dict) -> dict:
    """An overview without the findings that name a group of a few people."""
    if isinstance(result.get("since"), list):
        return _since(gate, asked, result)
    if not isinstance(result.get("findings"), list):
        return result
    few = _names_few(gate, asked["table"], result.get("where"))
    kept = [f for f in result["findings"] if not few(f.get("sentence")) and not few(f.get("inside"))]
    gate.held += len(result["findings"]) - len(kept)
    return {**result, "findings": kept}


def _one_column(gate: Gate, asked: dict, result: dict) -> dict:
    """Sentences about a column, without those that count a few rows."""
    least = gate.judge.smallest
    names_few = _names_few(gate, asked["table"], asked.get("where"))

    def fine(text: Any) -> bool:
        if names_few(
            text if isinstance(text, str) else (text or {}).get("text") if isinstance(text, dict) else None
        ):
            gate.held += 1
            return False
        counts = (
            re.findall(r"(?<![\w.,])([\d,]+) (?:rows?|values?|people)\b", text)
            if isinstance(text, str)
            else []
        )
        few = any(0 < int(n.replace(",", "") or 0) < least for n in counts)
        gate.held += few
        return not few

    out = {k: v for k, v in result.items() if fine(v)}
    return out | {"odd": [t for t in result["odd"] if fine(t)]} if "odd" in result else out


def _small_labels(gate: Gate, table: str, column: str, where: str | None = None) -> set[str]:
    try:
        return {label for (label,) in gate.judge.groups(table, [column], where)}
    except PipelineError:  # only the other of two tables has it
        return set()


def _moved(gate: Gate, asked: dict, result: dict) -> dict:
    """The groups that moved a number, without those of a few people, and without the sentences that name one."""
    gone: set[str] = set()
    out = dict(result)
    for key in ("largest", "moved"):
        lines = result.get(key) or []
        small = {
            c: _small_labels(gate, asked["table"], c, asked.get("where"))
            for c in {x["column"] for x in lines}
        }
        kept = gate._lines("stands_out", asked, [x for x in lines if x["label"] not in small[x["column"]]])
        for column in {x["column"] for x in kept}:  # what the others add up to must not be about a few either
            same = [x for x in kept if x["column"] == column and x.get("of_rows")]
            if same and small[column]:
                least_of = min(same, key=lambda x: x["rows"])
                kept = [x for x in kept if x is not least_of]
        left = {(x["column"], x["label"]) for x in kept}
        gone |= {x["label"] for x in lines if (x["column"], x["label"]) not in left}
        gate.held += len(lines) - len(kept)
        out[key] = kept
    if gone:
        out["sentences"] = [t for t in result["sentences"] if not any(_says(t, label) for label in gone)]
        out.pop("chart", None)
    return out


_PLAIN_NUMBER = re.compile(r"-?\d+(\.\d+)?")
_BY_LABEL = ("ever", "never", "share")  # summaries with a label in their name
_OF_A_LABEL = re.compile(r"(?:ever|never|share(?!_(?:above|below|blank)_))_.+_.+")


def _has_part(name: str, part: str) -> bool:
    return bool(re.search(rf"(?<![^\W_]){re.escape(part)}(?![^\W_])", name))


def _says(text: str, label: str) -> bool:
    return bool(re.search(rf"(?<!\w){re.escape(label)}(?!\w)", text))


def _two_tables(gate: Gate, asked: dict, result: dict) -> dict:
    """What is different between two tables, without rows, the first and last date, and labels of a few people."""
    if few := gate.judge.few(result["other"]):
        raise PipelineError(f"No numbers about {few} are sent in this project. {ALLOW}", "not_sent")
    out, least = {k: v for k, v in result.items() if k != "text"}, gate.judge.smallest
    columns = []
    for one in result["columns"]:
        if one["status"] == "dates":
            one = {k: v for k, v in one.items() if k != "text"}
            gate.held += 1
        elif one.get("labels"):
            small = {
                x for t in (result["table"], result["other"]) for x in _small_labels(gate, t, one["column"])
            }
            named = codes.codes_of(gate.judge.store, result["table"]).get(one["column"])
            say = lambda x, named=named: codes.name_of(named, x["label"]) if named else x["label"]  # noqa: E731
            gone = [x for x in one["labels"] if {x["label"], say(x)} & small]
            if gone:
                gate.held += len(gone)
                one = {**one, "labels": [x for x in one["labels"] if x not in gone]}
                if any(_says(one.get("text") or "", say(x)) for x in gone):
                    one.pop("text")
        columns.append(one)
    out["columns"] = columns
    first, *more = _cut(result.get("text") or "") or [""]  # a sentence about people is gone already
    if rows := result.get("rows"):
        gate.held += 1
        counts = {k: v for k, v in rows.items() if k != "examples"}
        each = [rows[k] for k in ("new", "gone", "changed", "same", "left_out")]
        few = any(0 < n < least for n in (*each, *(c["rows"] for c in rows["columns"])))
        for key in ("new", "gone", "changed", "same", "left_out"):
            if 0 < rows[key] < least:
                counts[key] = f"fewer than {least}"
        out["rows"] = counts
        if few:
            more = []
            if 0 < rows["left_out"] < least:
                out["notes"] = []
    return out | {"text": " ".join([first, *more])}


# Of a logged test: figures of the rows, and chances, which say little about any one of them.
_FIGURES = {"estimate", "interval", "statistic", "df", "effect", "rows"}
_ADJUSTED = ("p_holm", "p_adjusted")
_FILTERS = {"where", "before", "after"}
# What a test was told that is a word of the program. All else names a column or a label.
_WAYS = {"model", "method", "kind", "weights", "one_row", "every", "combine"}


def _tests_of(gate: Gate, asked: dict, result: list) -> list:
    """The tests of tables whose people can be counted. The p-value of a test that an assistant made under the rules of
    today goes along: groups of a few people were left out of it. An adjusted one goes along only if that holds for
    each test it was adjusted for, because it can be a multiple of the p-value of another. The other figures stay
    here, because nobody counts again who is behind them. `test_again` does."""
    store = gate.judge.store
    whole = testlog.test_log(store)
    fair = {one["number"] for one in whole if _counted_as_today(gate, one)}
    known = {one["repeat_of"] or one["number"] for one in whole if one["number"] in fair}

    def beside(tests: list[dict], question: str = "") -> set[int]:
        """The tests that an adjustment counts."""
        those = [t for t in tests if t["p"] is not None and t["repeat_of"] is None]
        return {t["number"] for t in those if not question or t["family"] == question}

    kept = []
    for one in result:
        if one.get("table") in gate.judge.unsure:
            gate.held += 1
            continue
        left = {k: v for k, v in one.items() if k not in _FIGURES}
        others = {"p_holm": beside(result), "p_adjusted": beside(whole, one["family"])}
        for key in _ADJUSTED:
            if one["number"] not in fair or not known.issuperset(others[key]):
                left.pop(key)
        if one["number"] not in fair:
            left.pop("p")
        elif one["p"] is not None and "p_adjusted" not in left:
            left["note"] = f"{one['note'] or ''} " + (
                f"The adjustment counts {len(others['p_adjusted'])} tests, and some of them are not sent, so only the "
                "p-value before the adjustment is here. Say so, and that the test log of the app shows the adjusted one."
            )
            left["note"] = left["note"].strip()
        gate.held += any(one.get(k) is not None for k in one.keys() - left.keys())
        kept.append(left | {"variables": _told_to(gate, one)})
    return kept


def _counted_as_today(gate: Gate, one: dict) -> bool:
    """Whether a logged test left out the groups that would be left out now."""
    table, how = one.get("table"), one.get("counted") or {}
    if one.get("by") != ASSISTANT or table not in gate.judge.tables or table in gate.judge.unsure:
        return False
    if (how.get("smallest") or 0) < gate.judge.smallest:
        return False
    if how.get("people") != sorted(counted.people(gate.judge.store, table)):
        return False
    try:
        return gate._enough_behind({**((one.get("asked") or {}).get("settings") or {}), "table": table})
    except PipelineError:  # such as a filter on a column that is gone
        return False


def _told_to(gate: Gate, one: dict) -> dict:
    """What a logged test was asked, without the labels that only a few people share."""
    table = one["table"]
    there = table in gate.judge.tables
    shared = gate.judge.about(table)["shared"] if there else set()
    columns = gate.judge.columns(table) if there else set()

    def is_known(text: str) -> bool:
        return text in columns or text in shared or text.rpartition(":")[0] in columns

    def told(key: str, value: Any) -> Any:
        if isinstance(value, dict):
            return {k if is_known(k) else WITHHELD: told(key, v) for k, v in value.items()}
        if isinstance(value, list | tuple):
            return [told(key, v) for v in value]
        if value is None or isinstance(value, bool):
            return value
        if key in _FILTERS and isinstance(value, str):
            return gate._masked(value)
        text = _text(value)
        if is_known(text) or (key in _WAYS and _all_known(text, ())):
            return value
        for between in (", ", " x ", " = "):  # several columns, or a column and its label
            parts = text.split(between)
            if len(parts) > 1:
                return between.join(p if is_known(p) else WITHHELD for p in parts)
        gate.held += 1
        return WITHHELD

    return {k: told(k, v) for k, v in one["variables"].items()}


def _halves(gate: Gate, asked: dict, result: dict) -> dict:
    """The time by which it happened for half, and its range, are times that stand in a table. Where only a few people
    lie on one side of it, that time tells who they are, so it stays here."""
    table, time, group = asked["table"], asked["time"], asked.get("group")
    lf, _ = filtered(gate.judge.store, table, asked.get("where"), names=[group] if group else None)
    held = gate.held

    def left(at: float | None, whose: Any) -> float | None:
        if at is None:
            return None
        rows = None if whose is None else pl.col(group).cast(pl.String).is_in(_forms(whose))
        if counted.on_both_sides(gate.judge.store, table, lf, time, [(rows, at)])[0]:
            return at
        gate.held += 1
        return None

    def walk(node: Any) -> Any:
        if isinstance(node, dict):
            if "median_interval" in node:
                ends = [left(v, node.get("group")) for v in node["median_interval"]]
                node = {**node, "median": left(node["median"], node.get("group")), "median_interval": ends}
            if isinstance(node.get("usual_watch"), int | float):
                node = {**node, "usual_watch": left(node["usual_watch"], node.get("group"))}
            return {k: walk(v) for k, v in node.items()}
        return [walk(v) for v in node] if isinstance(node, list | tuple) else node

    out = walk(result)
    if gate.held > held:
        out.pop("sentence", None)
        if not group and out.get("estimate") is not None:
            one = out["curves"][0]
            out |= {
                "estimate": one["median"],
                "interval": None if None in one["median_interval"] else one["median_interval"],
            }
    return out


def _without(*keys: str) -> Callable:
    """Leave these parts out wherever they stand."""

    def shape(gate: Gate, asked: dict, result: Any) -> Any:
        def walk(node: Any) -> Any:
            if isinstance(node, dict):
                gate.held += sum(1 for k in keys if node.get(k))
                return {k: walk(v) for k, v in node.items() if k not in keys}
            return [walk(v) for v in node] if isinstance(node, list | tuple) else node

        return walk(result)

    return shape


def _in_use(gate: Gate, asked: dict, result: dict) -> dict:
    """A model in use, without what it says of a week with few rows. The program keeps the rows of a day, not whom they
    are about. So there must be as many as the smallest group would have if each person had the most rows that one has
    in the table that the model learned from."""
    tables = gate._named_tables(asked)
    if not tables:
        return _without(
            "expected_categories", "periods", "columns", "drift", "accuracy", "chances", "handled"
        )(gate, asked, result)
    most = 1
    for table in tables:
        lf, _ = data.scoped_scan(gate.judge.store, table)
        for person in gate.judge.about(table)["people"]:
            each = lf.filter(pl.col(person).is_not_null()).group_by(person).len("__rows")
            most = max(most, each.select(pl.col("__rows").max()).collect(engine="streaming").item() or 1)
    least, out, few = gate.judge.smallest * most, {**result}, False
    if away := out.pop("expected_categories", None):  # how many, and never which
        gate.held += len(away)
        rows = sum(one["rows"] for one in away)
        if rows >= least:
            out["rows_of_categories_without_training_rows"] = rows

    def enough(one: Any) -> bool:
        counts = [one[k] for k in ("rows", "known") if one.get(k) is not None]
        return all(n == 0 or n >= least for n in counts)

    if "periods" in out:
        kept = [p if enough(p) else {"from": p["from"]} for p in out["periods"]]
        few = kept != out["periods"]
        gate.held += sum(1 for a, b in zip(kept, out["periods"], strict=True) if a != b)
        out["periods"] = kept
    if few or not enough(out):  # what is said of all of them, or of the last one, would tell about those
        gone = (
            "rows",
            "known",
            "missed",
            "silent",
            "columns",
            "drift",
            "accuracy",
            "chances",
            "handled",
            "waiting",
        )
        gate.held += sum(1 for k in gone if out.get(k))
        out = {k: v for k, v in out.items() if k not in gone}
    return out


def _known_steps(gate: Gate, asked: dict, result: dict) -> dict:
    """A trial with steps that are known: how the rule did, without which steps there are."""
    kept = [one for one in result["steps"] if one["rows"] >= gate.judge.smallest]
    gate.held += len(result["steps"])
    figures = ("rows", "do", "rule", "average", "known", "better")
    return {**result, "steps": [{k: one[k] for k in figures} for one in kept]}


def _run(gate: Gate, asked: dict, result: dict) -> dict:
    """A run without the ends of its columns, without the errors of single people, and without groups of a few."""
    first = (result.get("settings") or {}).get("top")  # a setting: how many first places of a list count
    result = _without("top", "stands_out", "kinds", "preparation", "edges")(gate, asked, result)
    if isinstance(first, int):
        result["settings"]["top"] = first
        gate.held -= bool(first)
    table = result.get("table")
    if table not in gate.judge.tables:
        return result
    about = gate.judge.about(table)
    if isinstance(result.get("series"), list):
        with contextlib.suppress(PipelineError, KeyError):
            run = training.get_run(gate.judge.store, result["id"])
            column = training.get_split(gate.judge.store, run["split"])["settings"].get("group")
            if column in about["hidden"]:
                gate.held += 1
                result = {k: v for k, v in result.items() if k != "series"}
    found = result.get("result")
    if not (isinstance(found, dict) and isinstance(found.get("groups"), list) and found["groups"]):
        return result
    groups, sizes = found["groups"], [g["rows"] for g in found["groups"]]
    people = dict.fromkeys(range(len(groups)), 0)
    with contextlib.suppress(OSError, PipelineError, pl.exceptions.PolarsError):
        rows = store_files.scan(gate.judge.store.path / "runs" / result["id"] / "rows")
        lf, _ = data.scoped_scan(gate.judge.store, table)
        each = (
            rows.select(ROW, "group")
            .join(lf, on=ROW, how="left")
            .group_by("group")
            .agg(n=gate.judge.size(table))
        )
        counted_by = {str(g): n for g, n in each.collect(engine="streaming").iter_rows()}
        people = {i: counted_by.get(str(g["group"]), 0) for i, g in enumerate(groups)}
    if thin := _thin_cells(gate, result, table):
        gate.held += len(thin)
        cells = [
            {**c, "groups": [None if (c["column"], i) in thin else g for i, g in enumerate(c["groups"])]}
            for c in found["columns"]
        ]
        # What is typical of a group was read from all of its cells.
        groups = [{k: v for k, v in g.items() if k not in ("traits", "suggested")} for g in groups]
        found = {**found, "columns": cells, "groups": groups}
        result = {**{k: v for k, v in result.items() if k != "in_words"}, "result": found}
    gone = {i for i, n in people.items() if n < gate.judge.smallest}
    if not gone:
        return result
    gone = holds._alike([(str(i),) for i in range(len(groups))], sizes, gone)
    gate.held += len(gone)

    def left(node: Any) -> Any:
        if isinstance(node, dict):
            return {k: left(v) for k, v in node.items()}
        if not isinstance(node, list | tuple):
            return node
        if len(node) == len(groups):  # one entry for each group
            return [v for i, v in enumerate(node) if i not in gone]
        return [left(v) for v in node]

    columns = [
        {**c, "groups": left(c["groups"])}
        for c in found.get("columns", [])
        if len(c.get("groups", ())) == len(groups)
    ]
    kept = {k: v for k, v in found.items() if not isinstance(v, list | dict | str)}
    kept |= {
        "groups": [{k: v for k, v in g.items() if k != "suggested"} for g in left(groups)],
        "columns": columns,
    }
    return {**{k: v for k, v in result.items() if k != "in_words"}, "result": kept}


def _thin_cells(gate: Gate, result: dict, table: str) -> set[tuple[str, int]]:
    """The groups of a run in which only a few people have a value in a column: the column, and the place of the group."""
    lf, _ = data.scoped_scan(gate.judge.store, table)
    schema, found = lf.collect_schema(), result["result"]
    columns = [c["column"] for c in found.get("columns", []) if c["column"] in schema]
    blank = (
        lf.select(pl.col(c).null_count() for c in columns).collect(engine="streaming") if columns else None
    )
    columns = [c for c in columns if blank[c][0]]  # without blanks a cell holds as many people as its group
    if not columns:
        return set()
    try:
        rows = store_files.scan(gate.judge.store.path / "runs" / result["id"] / "rows")
        people = gate.judge.about(table)["people"]
        sizes = [counted.size(people, pl.col(c).is_not_null()).alias(f"n{i}") for i, c in enumerate(columns)]
        each = rows.select(ROW, "group").join(lf, on=ROW, how="left").group_by("group").agg(sizes)
        behind = {str(g): n for g, *n in each.collect(engine="streaming").iter_rows()}
    except (OSError, pl.exceptions.PolarsError):
        behind = {}
    none = [0] * len(columns)
    return {
        (column, place)
        for place, group in enumerate(found["groups"])
        for column, n in zip(columns, behind.get(str(group["group"]), none), strict=True)
        if n < gate.judge.smallest
    }


def _heat(gate: Gate, asked: dict, result: dict) -> dict:
    """Averages of groups, one line each."""
    by = result.get("by")
    if not by or "averages" not in result:
        return result
    small = set().union(*map(set, [_small_labels(gate, asked["table"], by, asked.get("where"))]))
    names, sizes = [_text(r) for r in result["rows"]], result["sizes"]
    gone = {i for i, n in enumerate(names) if n in small or sizes[i] < gate.judge.smallest}
    gone = holds._alike([(str(i),) for i in range(len(names))], sizes, gone)
    gate.held += len(gone)
    out = dict(result)
    for key in ("rows", "averages", "values", "sizes"):
        out[key] = [v for i, v in enumerate(result[key]) if i not in gone]
    return out if out["rows"] else {k: v for k, v in out.items() if k not in ("averages", "values")}


def _over_time(gate: Gate, asked: dict, result: dict) -> dict:
    """The sentence names the first and the last value of the trend: those of a person, where a period has few."""
    if "sentence" not in result:
        return result
    try:
        key = f"{result['time']}:{result['every']}"
        lf, _ = filtered(gate.judge.store, asked["table"], asked.get("where"))
        periods = lf.filter(pl.col(result["time"]).is_not_null()).with_columns(
            _key(key, lf.collect_schema())[1]
        )
        found = periods.group_by(key).agg(n=gate.judge.size(asked["table"])).sort(key)
        sizes = found.collect(engine="streaming")["n"]
        few = min(sizes[0], sizes[-1]) < gate.judge.smallest
    except (PipelineError, pl.exceptions.PolarsError, IndexError):
        few = True
    if not few:
        return result
    gate.held += 1
    return {k: v for k, v in result.items() if k != "sentence"}


def _dashboard(gate: Gate, asked: dict, result: dict) -> dict:
    """The charts of a dashboard one by one, each by its own rules."""
    for said in result.get("rows", []):
        if (found := re.match(r"([\d,]+) of", said)) and int(found[1].replace(",", "")) < gate.judge.smallest:
            raise PipelineError(f"No numbers about so few rows are sent in this project. {ALLOW}", "not_sent")
    for one in asked.get("filters") or []:
        for table in gate.judge.tables:
            about = gate.judge.about(table)
            if one.get("column") in about["hidden"]:
                raise refusal(f"A filter on '{one['column']}' would show single rows or people.")
            if one.get("column") in about["types"] and (
                few := gate.judge.few(table, _filter(gate, table, one))
            ):
                raise PipelineError(f"No numbers about {few} are sent in this project. {ALLOW}", "not_sent")
    shown = []
    for one in result["filters"]:  # an end that a person typed can be the amount of somebody
        ends = {
            k: "…" for k in ("from", "to") if one.get(k) is not None and not _in_words(one[k]) <= gate.said
        }
        if ends:
            gate.held += 1
            result = _replaced(result, dashboards.filter_said(one), dashboards.filter_said({**one, **ends}))
        shown.append({**one, **ends})
    charts = []
    for one, made in zip(result["charts"], gate._as_made["charts"], strict=True):
        if "settings" in one:
            one |= {k: made[k] for k in ("settings", "filtered")}
        try:
            one = _on_dashboard(gate, asked, one)
        except PipelineError as error:
            gate.held += 1
            charts.append({"table": one["table"], "problem": str(error)})
            continue
        numbers = one.get("numbers")
        if numbers and not any(k in numbers[0] for k in COUNTS):
            one = {k: v for k, v in one.items() if k != "numbers"}
            gate.held += 1
        charts.append(one)
    return {**result, "filters": shown, "charts": charts}


def _on_dashboard(gate: Gate, asked: dict, one: dict) -> dict:
    """A chart of a dashboard under the rules of the tool `chart`, with the filters of the dashboard."""
    table, kind = one["table"], one.pop("draws", None)
    chosen, drawn = one.pop("settings", {}), one.pop("result", {})
    if kind is None:  # nothing was drawn
        return one
    gate._sure("chart", {"table": table})
    parts = [chosen.get("where"), *(_filter(gate, table, f) for f in one.pop("filtered", []))]
    where = " and ".join(f"({p})" for p in parts if p) or None
    labels = [chosen["across"]] if gate.is_label(table, chosen.get("across") or "") else []
    request = {**chosen, "table": table, "by": labels, "where": where}
    gate.check("chart", request)
    if kind not in _CHARTS and kind != "number":
        raise refusal(f"The chart '{kind}' draws single rows or small cells.")
    request["by"] = chosen.get("across")
    before = [n for n in one["notes"] if n not in dashboards.told(drawn)["notes"]]  # about the tile
    drawn = drawn if kind == "number" else _drawn(gate, request, kind, drawn)
    drawn = gate._looked_up("chart", request, {"result": gate._lines("chart", request, drawn)})["result"]
    now = dashboards.told(drawn)
    left = {k: v for k, v in one.items() if k not in ("numbers", "panels", "sentence")}
    return {**left, **now, "notes": [*now["notes"], *before]}


def _filter(gate: Gate, table: str, one: dict) -> str | None:
    """A filter of a dashboard as a formula for this table."""
    store = gate.judge.store
    return dashboards.condition(data.scoped_scan(store, table)[0], one, codes.codes_of(store, table))


def _curves(gate: Gate, asked: dict, result: dict) -> dict:
    """The curves of a model without the columns that identify people. `insight._places` left out what few people have."""
    hidden = set().union(*(gate.judge.about(t)["hidden"] for t in gate._tables(asked)))
    return result | {
        "curves": [c for c in result["curves"] if c["column"] not in hidden],
        "other_columns": result["other_columns"]
        + [c["column"] for c in result["curves"] if c["column"] in hidden],
    }


SHAPES: dict[str, Callable[[Gate, dict, Any], Any]] = {
    "query": _query,
    "score_table": _scored,
    "profile_table": _profile,
    "preview_table_step": _tried,
    "suggest_cleaning": _count,
    "import_file": _new_file,
    "import_together": _new_file,
    "refresh_table": _updated,
    "copy_database_table": _copied,
    "list_pipelines": _pipelines,
    "make_pipeline": _pipelines,
    "refresh_pipeline": _ran,
    "look_at_file": _looked,
    "look_at_new_file": _new_file,
    "do_again": _made_again,
    "model_card": _card,
    "compare_unusual": _unusual_beside,
    "save_query": _count,
    "save_combine": _kept,
    "save_result": _count,
    "describe_project": _described,
    "set_table_steps": _steps_log,
    "use_saved_fixes": _fixes,
    "saved_things": _to_save,
    "save_for_all_projects": _to_save,
    "add_saved_file": _to_save,
    "split_data": _few_classes,
    "check_file": _checked,
    "try_combine": _matched,
    "save_reshape": _count,
    "save_unmatched": _count,
    "rows_to_handle": _handled,
    "model_curves": _curves,
    "test_log": _tests_of,
    "check_lists": _verdicts,
    "read_check_list": _verdicts,
    "check_rules": _rules,
    "set_table_rules": _rules,
    "summarize": _summary,
    "describe_groups": _overview,
    "relate_columns": _cross,
    "value_spread": _boxes,
    "chart": _chart,
    "read_dashboard": _dashboard,
    "about_column": _one_column,
    "overview": _findings,
    "stands_out": _moved,
    "compare_tables": _two_tables,
    **dict.fromkeys(("find_unusual", "find_groups", "get_run", "train_model", "name_groups"), _run),
    "try_known_step": _known_steps,
    "clustermap": _heat,
    "time_pattern": _over_time,
    "model_in_use": _in_use,
    "survival_curves": _halves,
    "survival_table": _halves,
    "time_from_dates": _without("begin", "older"),
    "forecast": _without("history", "actual"),
    "kept_forecasts": _without("happened"),
    "correct_forecast": _without("happened"),
    "compare_forecast": _without("happened"),
}
# Tools that show one series at a time.
OF_SERIES = {
    *("forecast", "backtest", "keep_forecast", "kept_forecasts", "correct_forecast", "compare_forecast"),
}
# Tools that give numbers about the values of a table, so the table and its filter must hold enough rows.
OF_VALUES = {
    *("profile_table", "summarize", "chart", "value_spread", "averages", "grouped_bars", "explain_change"),
    *("describe_groups", "compare_groups", "relate_columns", "regression", "survival_curves"),
    *("survival_factors", "clustermap", "time_pattern", "month_filters", "suggest_fills", "suggest_cleaning"),
    *("about_column", "stands_out", "compare_tables"),
    "compare_shares",
    "compare_ab",
    "compare_steps",
    *("check_agreement", "survey_estimates", "time_trend"),
    *("overview", "compare_visits", "check_rules", "similar_spellings", "survival_table", "time_from_dates"),
    *("preview_table_step", "find_groups", "find_unusual", "split_data", "forecast", "check_drift"),
}


def _without_the_verdict(node: Any) -> Any:
    """Which checks were set aside, without the one that says whether answers meet the rules of a person: see
    `mcp_server.FOR_A_PERSON`."""
    if isinstance(node, dict):
        return {
            k: [w for w in v if w != answer_rules.GATE]
            if k == "waived" and isinstance(v, list)
            else _without_the_verdict(v)
            for k, v in node.items()
        }
    return [_without_the_verdict(v) for v in node] if isinstance(node, list) else node
