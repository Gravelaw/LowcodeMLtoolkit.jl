"""One table, summarized: one row for each group of its rows. `grouping.py` says what a group is, and the summaries are
those of `combine.py`, so a figure means the same whether it is added to another table or stands in a table of its own."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import duckdb

from . import counted, in_time, own_summary
from . import data as tables
from . import portable as core
from .codes import codes_of, listed
from .combine import (
    _CODE_NAME,
    _TURNS,
    LAST,
    _defaults,
    _doubtful,
    _free,
    _is_id,
    _kind,
    _Link,
    _or,
    _order,
    _Table,
    _which,
    _with,
)
from .grouping import RANGES, Key, checked, lowest, one_row_for
from .link_notes import KNOW, LOOK, Note, one_and_many
from .portable import PipelineError
from .project import Store
from .sql import quoted

_and, _count = in_time.listed, in_time.counted
MANY = 1_000_000  # rows of a summary, from which on it is hardly one
NEARLY = 0.5  # of the rows: with more groups than that, there is little to summarize
MOST_ADDED = 20_000_000  # rows without a group behind them
SMALLEST = 5  # groups that are named as the smallest ones
_KEEP = ("measures", "order", "own")


def recipe_of(store: Store, base: str | None, by: Any, link: dict) -> dict:
    """The recipe of a summary, from what was given."""
    if link["tables"] and link["tables"] != [base]:
        raise PipelineError("Summarizing one table needs no other tables. Leave out tables.")
    if not base:
        raise PipelineError("Choose the table to summarize.")
    store.table_entry(base)
    odd = [k for k in ("to", "on", "columns", "fill", "ending", "same", *in_time.SETTINGS) if link.get(k)]
    odd = [k for k in odd if k != "age"]
    if odd or link["repeats"] not in (None, "summary") or link["keep"] != "all":
        raise PipelineError(
            f"{(odd or ['repeats' if link['repeats'] not in (None, 'summary') else 'keep'])[0]} belongs to a match of two tables. "
            "For one table, use by, measures, order and own."
        )
    out = {"how": "groups", "base": base, "tables": [], "by": checked(by), "repeats": "summary"}
    return out | {"measures": link["measures"]} | {k: link[k] for k in ("order", "own") if link.get(k)}


def by_new_names(recipe: dict, new: dict[str, str], columns: list[str]) -> dict:
    """The recipe after columns of its table got new names."""
    out = {**recipe, "by": [k | {"column": new.get(k["column"], k["column"])} for k in recipe["by"]]}
    if recipe.get("measures"):
        out["measures"] = {new.get(c, c): m for c, m in recipe["measures"].items()}
    if recipe.get("order"):
        out["order"] = new.get(recipe["order"], recipe["order"])
    if recipe.get("own"):
        out["own"] = [
            o | {"sql": own_summary.read(o["sql"], columns, rename=new).sql}
            if {*own_summary.read(o["sql"], columns).columns} & {*new}
            else o
            for o in recipe["own"]
        ]
    return out


class _Rows(_Link):
    """The rows of the table as they are summarized. It is a link of the table to itself, by the places of its rows."""

    alone = True

    def __init__(self, recipe: dict, table: _Table, other: _Table, keys: list[Key]):
        given = {
            "to": None,
            "keep": "all",
            "loose": False,
            "columns": None,
            "fill": None,
            "tables": other.names,
        }
        given |= in_time.ORIGINAL | {k: recipe[k] for k in _KEEP if k in recipe} | {"repeats": "summary"}
        given["on"] = [[k.column, k.column] for k in keys if k.way == "each"]
        super().__init__(given, table, other)
        self.by = keys
        self.names: list[str] = []  # of the groupings, in the new table

    @property
    def pairs(self) -> list:
        return self.by

    def keys(self, side: int, alias: str = "") -> list[str]:
        return [f"{alias}{quoted(f'__key {i}')}" for i in range(len(self.by))]

    def stepped(self) -> str | None:
        """The time whose steps are the groups, when there is one."""
        found = {k.column for k in self.by if k.way == "every"}
        return found.pop() if len(found) == 1 else None

    def there(self, keys: list[str]) -> str:
        return "true"  # blanks are a group, too

    def who(self) -> list[str]:
        return [key.value(k) for key, k in zip(self.by, self.keys(1), strict=True)]

    def from_other(self) -> str:
        """The rows, each with its places. Without those whose blanks were left out."""
        places = [f"{key.place()} AS {k}" for key, k in zip(self.by, self.keys(1), strict=True)]
        rows = f"SELECT *, {', '.join(places)} FROM {self.other.source}"
        without = [f"{k} IS NOT NULL" for key, k in zip(self.by, self.keys(1), strict=True) if key.spec.get("blanks") is False]  # fmt: skip
        return f"(SELECT * FROM ({rows}) WHERE {' AND '.join(without)})" if without else f"({rows})"

    def each(self) -> tuple[str, str]:
        if len(self.by) != 1:
            return "group", "groups"
        key = self.by[0]
        if key.way == "each":
            return one_and_many([[key.column, key.column]], self.base, False)
        return ("step", "steps") if key.way == "every" else ("group", "groups")

    def orders(self) -> list[str]:
        """The column whose steps are the groups says which row of a step came last."""
        found, stepped = super().orders(), [k.column for k in self.by if k.way == "every"]
        return sorted(found, key=lambda c: c not in stepped)

    def _settle_order(self, measures: dict[str, list[str]]) -> None:
        if not self.recipe.get("order") and (stepped := self.stepped()):
            self.recipe["order"] = stepped
        super()._settle_order(measures)

    def _suggest_measures(self) -> dict[str, list[str]]:
        used = {k.column for k in self.by}
        return {c: m for c, m in super()._suggest_measures().items() if c not in used}

    def _says_which(self, column: str) -> bool:
        return column in {k.column for k in self.by} or super()._says_which(column)

    def wanted(self) -> list[tuple[str, str | None, str | None]]:
        (_, *none), *rest = super().wanted()
        return [("rows", *none), *rest]

    def name_all(self) -> None:
        """Names for the groupings and the summaries that nothing else in the table has."""
        self.names, self.added = [], []
        for key in self.by:
            self.names.append(_free(key.name, {*self.names}))
        for name, column, how in self.wanted():
            taken = {*self.names, *(n for n, *_ in self.added)}
            self.added.append((_free(name, taken), column, how))

    def rules(self) -> dict[str, str]:
        base, each = self.other.label, one_row_for(self.by)
        out = {n: k.rule(base) for n, k in zip(self.names, self.by, strict=True)}
        said = super().rules()
        return out | {n: f"{said[n].removesuffix(f' {base}')} {base}, for each {each}" if said[n].endswith(f" {base}")
                      else f"{said[n]}, for each {each}" for n, *_ in self.added}  # fmt: skip


class Groups:
    """The plan of a summary: what comes out, what to know about it, and the query."""

    def __init__(self, store: Store, connection: duckdb.DuckDBPyConnection, recipe: dict):
        self.store, self.db, self.asked, self.base = store, connection, recipe, recipe["base"]
        self.root, self.table = _Table(connection, [self.base]), _Table(connection, [self.base])
        rows = connection.sql(f"SELECT * FROM {self.table.source}")
        types = dict(zip(rows.columns, rows.types, strict=True))
        zones, codes = tables.table_types(store, self.base), codes_of(store, self.base)
        roles = store.table_entry(self.base)["roles"]
        self.keys = []
        for spec in recipe["by"]:
            column = spec["column"]
            if column not in types:
                raise PipelineError(f"{self.base} has no column named '{column}'.", "column_missing")
            named = listed(codes.get(column))
            zone = core.zone_of(zones.get(column) or "")
            names = _is_id(column) or bool(_CODE_NAME.search(column)) or roles.get(column) in ("id", "group")
            self.keys.append(
                Key(connection, self.table.source, spec, types[column], zone, named or None, names)
            )
        self.link = _Rows(recipe, self.root, self.table, self.keys)
        self.facts: dict = {}
        self.fewest = counted.least(store)  # None for a person, who sees every group

    @property
    def recipe(self) -> dict:
        kept = {k: self.link.recipe[k] for k in _KEEP if self.link.recipe.get(k) is not None}
        return (
            self.asked | {"by": [k.spec for k in self.keys]} | {"measures": kept.pop("measures", None)} | kept
        )

    def compared(self) -> list[tuple]:
        return []

    # -- what comes out

    def look(self, say: Callable[[str, float | None], None]) -> dict:
        if not self.keys:
            return self._nothing_yet()
        say(f"Finding the groups in {self.base}", None)
        self._count()
        facts, link = self.facts, self.link
        link.facts = {
            "left": {"table": self.base, "rows": facts["before"], "matched": facts["before"], "blank": 0, "alone": 0,
                     "keys": facts["groups"], "matched_keys": facts["groups"], "most": 1, "usual": 1, "examples": []},
        }  # fmt: skip
        say(f"Summarizing {self.base}", None)
        link.settle(anew=False)
        link.unclear = link._try_out()
        link.name_all()
        each = one_row_for(self.keys)
        become = f"become {facts['rows']:,}, one for each {each}"
        if self.fewest:  # whether a narrow range has a row can say something about one person
            some = _count(facts["told"], "group")
            become = f"get one row for each {each}. {some} of at least {self.fewest} people or rows can be told of here"
        sentence = f"{_count(facts['before'])} of {self.base} {become}."
        noted = [(0, n) for n in (*self._notes(), *link._unfit(), *link.unclear, *self._doubts())]
        later = self._for_models()
        about = link.about() | {"sentence": sentence}
        about.pop("left", None) if self.fewest else None
        return {
            "ready": facts["rows"] > 0,
            "sentence": sentence,
            "warnings": [n for _, n in noted],
            "noted": noted,
            "rows": facts["told"] if self.fewest else facts["rows"],
            "largest": facts["before"],
            "groups": self._about(),
            "links": [about],
            "columns": list(self.table.kinds),
            "main": self.base,
            "multiplied": False,
            "came_from": self._came_from(),
            "made": self._made(),
            "rules": link.rules(),
            "later": later,
        }

    def _nothing_yet(self) -> dict:
        """The columns there are, for a choice that is still to be made."""
        sentence = (
            f"Choose what one row stands for: a column of {self.base}, ranges of a number, or steps of time."
        )
        return {"ready": False, "sentence": sentence, "warnings": [], "noted": [], "columns": list(self.table.kinds),
                "main": self.base, "links": [], "kinds": self.table.kinds}  # fmt: skip

    def _count(self) -> None:
        """The groups with their numbers of rows, and those without a row that were asked for."""
        source, keys = self.link.from_other(), self.link.keys(1)
        by = ", ".join(str(i + 1) for i in range(len(keys)))
        self.db.execute(
            f"CREATE OR REPLACE TEMP TABLE __groups AS SELECT {', '.join(keys)}, count(*) AS n FROM {source} GROUP BY {by}"
        )
        groups, before, alone, low, usual, high = self.db.execute(
            "SELECT count(*), coalesce(sum(n), 0)::BIGINT, count(*) FILTER (n = 1), coalesce(min(n), 0), "
            "coalesce(median(n), 0), coalesce(max(n), 0) FROM __groups"
        ).fetchall()[0]
        rows = self.table.count()
        self.facts = {"groups": groups, "before": rows, "used": before, "alone": alone, "smallest": low,
                      "usual": usual, "largest": high, "empty": 0}  # fmt: skip
        if self.fewest:
            self._tell_apart()
        if added := self._added("__groups"):
            size, others = 1, []
            for i, _key in enumerate(self.keys):
                query = self._places(i, "__groups")
                if query is None:
                    others.append(keys[i])
                else:
                    size *= self.db.execute(f"SELECT count(*) FROM ({query})").fetchall()[0][0]
            if others:
                size *= self.db.execute(
                    f"SELECT count(*) FROM (SELECT DISTINCT {', '.join(others)} FROM __groups)"
                ).fetchall()[0][0]
            if size > MOST_ADDED:
                raise PipelineError(
                    f"With every empty step there would be {size:,} rows. At most {MOST_ADDED:,} are possible. Choose longer "
                    "steps, or leave the empty ones out.",
                    "too_large",
                )
            self.facts["empty"] = self.db.execute(f"SELECT count(*) FROM ({added})").fetchall()[0][0]
        self.facts["rows"] = groups + self.facts["empty"]

    def _tell_apart(self) -> None:
        """Which groups an assistant may hear of: those with enough people, or rows where nobody says who the people are.
        Of the others not even that there are any."""
        who = [c for c in counted.people(self.store, self.base) if c in self.table.kinds]
        size = (
            f"least(count(*), {', '.join(f'count(DISTINCT {quoted(c)})' for c in who)})"
            if who
            else "count(*)"
        )
        names, source = self.link.keys(1), self.link.from_other()
        self.db.execute(
            f"CREATE OR REPLACE TEMP TABLE __told AS SELECT {', '.join(names)}, count(*) AS n FROM {source} "
            f"GROUP BY {', '.join(names)} HAVING {size} >= {self.fewest}"
        )
        self.facts["told"] = self.db.execute("SELECT count(*) FROM __told").fetchall()[0][0]
        for name, key in zip(names, self.keys, strict=True):
            if key.way == "equal" and key.limits:  # a limit is the value of a row
                fewest = self.db.execute(
                    f"SELECT min(n) FROM (SELECT {size} AS n FROM {source} WHERE {name} IS NOT NULL GROUP BY {name})"
                ).fetchall()[0][0]
                if fewest < self.fewest:
                    raise PipelineError(
                        f"A range of {key.column} would hold fewer than {self.fewest} people or rows. Take fewer ranges.",
                        "not_sent",
                    )

    def _places(self, i: int, groups: str) -> str | None:
        key = self.keys[i]
        return key.every_place(groups, self.link.keys(1)[i]) if key.spec.get("empty") else None

    def _added(self, groups: str) -> str | None:
        """The groups that no row belongs to: every place of the groupings that keep them, for all that is there of the
        others."""
        names = self.link.keys(1)
        full = {i: q for i in range(len(names)) if (q := self._places(i, groups))}
        if not full:
            return None
        parts = [f"({q})" for q in full.values()]
        if rest := [n for i, n in enumerate(names) if i not in full]:
            parts.insert(0, f"(SELECT DISTINCT {', '.join(rest)} FROM {groups})")
        same = " AND ".join(f"a.{n} IS NOT DISTINCT FROM g.{n}" for n in names)
        return f"SELECT {', '.join(names)} FROM (SELECT * FROM {' CROSS JOIN '.join(parts)}) a ANTI JOIN {groups} g ON {same}"

    def _about(self) -> dict:
        """The groups in numbers, and what each grouping gives. Few rows can be one person, so an assistant gets no
        example and no number of them."""
        by = []
        for i, (key, name) in enumerate(zip(self.keys, self.link.names, strict=True)):
            k = self.link.keys(1)[i]
            seen = "__told" if self.fewest else "__groups"
            rows = self.db.execute(f"SELECT {k}, sum(n)::BIGINT FROM {seen} GROUP BY 1").fetchall()
            one = {"column": key.column, "kind": key.kind, "days": key.days, "way": key.way, "name": name, "per": key.per(),
                   "says": key.says(), "listed": bool(key.listed), "different": len(rows)}  # fmt: skip
            if not self.fewest:
                found = dict(rows)
                one["blank"] = found.get(None, 0)
                if key.way in RANGES or key.way == "weekday":
                    one["ranges"] = [
                        {"label": n, "rows": found.get(at, 0)}
                        for at, n in key.labels().items()
                        if found.get(at) or not (key.way in RANGES and at in (0, len(key.limits)))
                    ]
            by.append(one)
        facts = self.facts
        if self.fewest:
            return {"by": by, "groups": facts["told"]}
        who = ", ".join(f"coalesce(CAST({v} AS VARCHAR), '(blank)')" for v in self.link.who())
        order = ", ".join(k.order(n) for k, n in zip(self.keys, self.link.keys(1), strict=True))
        few = self.db.execute(
            f"SELECT concat_ws(', ', {who}), n FROM __groups ORDER BY n, {order} LIMIT {SMALLEST}"
        ).fetchall()
        return {"by": by, **facts, "fewest": [{"group": g, "rows": n} for g, n in few]}

    # -- what to know

    def _notes(self) -> list[str]:
        out, facts, base, careful = [], self.facts, self.base, self.fewest is not None
        least = self.fewest or 1
        used = facts["used"]
        if facts["groups"] > max(NEARLY * used, 20) or facts["groups"] > MANY:
            nearly = facts["groups"] > NEARLY * used
            there = "very many" if careful else f"{facts['groups']:,}"
            text = (
                f"There are {there} groups for {_count(used)} of {base}, "
                f"{'nearly one per row' if nearly else 'which is still a large table'}."
            )
            then = "Choose fewer columns, wider ranges or longer steps to summarize more."
            out.append(
                Note(
                    f"{text} {then}",
                    "Nearly one group per row" if nearly else "Very many groups",
                    then,
                    LOOK,
                    "groups",
                )
            )
        for i, key in enumerate(self.keys):
            k, column = self.link.keys(1)[i], key.column
            blank = self.db.execute(
                f"SELECT count(*) FROM {self.table.source} WHERE ({key.place()}) IS NULL"
            ).fetchall()[0][0]  # fmt: skip
            if blank >= least:
                some = "Some rows" if careful else _count(blank)
                have, form = ("has", "It forms") if blank == 1 and not careful else ("have", "They form")
                then = (
                    f"{form} a group of their own."
                    if key.spec.get("blanks") is not False
                    else "They are left out."
                )
                then = (
                    then
                    if have == "have"
                    else then.replace("their own", "its own").replace("They are", "It is")
                )
                text = f"{some} of {base} {have} no {column}. {then}"
                out.append(Note(text, f"{some} {have} no {column}", then, KNOW, "groups"))
            if key.way == "limits":
                last = len(key.limits)
                low, high = self.db.execute(
                    f"SELECT coalesce(sum(n) FILTER ({k} = 0), 0)::BIGINT, coalesce(sum(n) FILTER ({k} = {last}), 0)::BIGINT FROM __groups"
                ).fetchall()[0]
                named, said = key.labels(), []
                for n, at in ((low, 0), (high, last)):
                    if n >= least:
                        said.append(f"{'some rows' if careful else _count(n)} in “{named[at]}”")
                if said:
                    text = f"Values of {column} outside your limits have groups of their own: {_and(said)}."
                    out.append(
                        Note(
                            text,
                            f"Some {column} are outside your limits",
                            f"They have groups of their own: {_and(said)}.",
                            KNOW,
                            "groups",
                        )
                    )
            if key.way == "equal" and len(key.limits) + 1 < key.spec["parts"]:
                text = f"{column} has {len(key.limits) + 1} ranges, not {key.spec['parts']}, because many rows share a value."
                out.append(Note(text, weight=KNOW, do="groups"))
            if (gone := getattr(key, "gone", None)) and not careful:
                text = f"{column} has no {_or([f'“{v}”' for v in gone])} any more, so nothing is put together for {'it' if len(gone) == 1 else 'them'}."
                out.append(Note(text, weight=KNOW, do="groups"))
            if key.way == "every" and not key.spec.get("empty") and careful:
                text = f"Steps of {column} without rows are not in the result. Keep empty steps to have them with blanks."
                out.append(Note(text, weight=KNOW, do="groups"))
            elif key.way == "every" and not key.spec.get("empty"):
                full = key.every_place("__groups", k)
                steps, there = (
                    self.db.execute(f"SELECT count(*) FROM ({q})").fetchall()[0][0]
                    for q in (full, f"SELECT DISTINCT {k} FROM __groups WHERE {k} IS NOT NULL")
                )
                if steps > there:
                    text = f"{steps - there:,} of {steps:,} steps of {column} have no rows, so they are not in the result."
                    then = "Keep empty steps to have them with blanks."
                    out.append(Note(f"{text} {then}", f"{steps - there:,} of {steps:,} steps of {column} have no rows", "They are not in the result.", KNOW, "groups"))  # fmt: skip
        if self.facts["empty"] and not careful:
            text = f"{_count(self.facts['empty'], 'group')} without rows {'is' if self.facts['empty'] == 1 else 'are'} in the result, with 0 rows and blanks."
            out.append(Note(text, weight=KNOW, do="groups"))
        return out

    def _doubts(self) -> list[str]:
        return _doubtful(self.store, {**self.recipe, "tables": [self.base]})

    def _for_models(self) -> list[str]:
        """What a model could learn that nobody knows at that moment. It stays with the table."""
        out = []
        if found := [k.column for k in self.keys if k.way == "equal"]:
            text = (
                f"The limits of the ranges of {_and(found)} were found from all rows that were there, also later ones. Before you "
                "train a model, own limits are safer."
            )
            out.append(
                Note(
                    text,
                    f"Limits of {_and(found)} come from all rows",
                    "For a model, own limits are safer.",
                    LOOK,
                    "groups",
                )
            )
        for key in self.keys:
            if key.way == "every":
                text = (
                    f"A row holds what happened up to the end of its {key.per() if key.spec['number'] == 1 else 'step'}, and {key.column} "
                    "names the start. A model that has to answer before the end would learn from the future."
                )
                short = (
                    f"Each row is known at the end of its {key.per() if key.spec['number'] == 1 else 'step'}"
                )
                out.append(
                    Note(
                        text,
                        short,
                        "A model that answers earlier would learn from the future.",
                        LOOK,
                        "groups",
                    )
                )
                break
        return out

    # -- where the columns come from

    def _came_from(self) -> dict[str, tuple[str, str]]:
        out = {}
        for name, key in zip(self.link.names, self.keys, strict=True):
            if (key.way == "each" and not key.spec.get("together")) or key.short:
                out[name] = (self.base, key.column)
        for name, column, how in self.link.added:
            if column and (how or "") in ("most_common", LAST, "first", "lowest", "highest"):
                out[name] = (self.base, column)
        return out

    def _made(self) -> dict[str, dict]:
        out = {
            name: {"from": [[self.base, key.column]], "how": key.how()}
            for name, key in zip(self.link.names, self.keys, strict=True)
        }
        for name, column, how in self.link.added:
            reads = self.link.reads(column, how) if column else [None]
            out[name] = {
                "from": [[self.base, c] for c in reads],
                "how": [self.link.own_name(how) or how or "rows"],
            }
        return out

    # -- the query

    def sql(self) -> str:
        """Names begin with two underscores inside, because a table can be called anything."""
        link, keys = self.link, self.link.keys(1)
        named = [
            f"{key.value(k)} AS {quoted(n)}" for key, k, n in zip(self.keys, keys, link.names, strict=True)
        ]
        chosen = [*named, *(f"v{i} AS {quoted(n)}" for i, (n, *_) in enumerate(link.added))]
        order = ", ".join(key.order(k) for key, k in zip(self.keys, keys, strict=True))
        text = f"WITH __summary AS (\n  {self._summary()}\n)"
        source = "__summary"
        if added := self._added("__summary"):
            text += f", __all AS (\n  SELECT * FROM __summary\n  UNION ALL BY NAME\n  SELECT *, 0 AS v0 FROM ({added})\n)"
            source = "__all"
        return f"{text}\nSELECT\n  " + ",\n  ".join(chosen) + f"\nFROM {source}\nORDER BY {order}"

    def _summary(self) -> str:
        link, lines = self.link, [*self.link.keys(1), "count(*) AS v0"]
        for i, (_, column, how) in enumerate(link.added):
            if column is not None:
                lines.append(f"{link.calculated(column, how)} AS v{i}")
        by = ", ".join(str(i + 1) for i in range(len(self.keys)))
        return (
            "SELECT\n    "
            + ",\n    ".join(lines)
            + f"\n  FROM {link._in_order(link.from_other())}\n  GROUP BY {by}"
        )

    def sample(self, sample: dict) -> tuple[str, str, list[str]]:
        """Rows of the result, which has all rows of the table behind it."""
        if not self.link.added:  # a finished recipe, tried on other rows
            self.link.settle(anew=False)
            self.link.name_all()
        column, wanted, notes = sample["column"], sample["values"], []
        self.db.execute(f"CREATE OR REPLACE TEMP TABLE __result AS {self.sql()}")
        result = self.db.table("__result")
        which = "0"
        if column:
            if column not in result.columns:
                raise PipelineError(f"The result has no column named '{column}'.", "column_missing")
            kind = _kind(result.types[result.columns.index(column)])
            which = _which(quoted(column), kind, wanted)
        numbered = f"SELECT row_number() OVER () AS nr, {which} AS which, * FROM __result"
        if column:
            seen = self.db.execute(f"SELECT list(DISTINCT which) FROM ({numbered})").fetchall()[0][0] or []
            if gone := [v for i, v in enumerate(wanted) if i not in seen]:
                notes.append(f"No row of the result has {_or(gone)} in {column}.")
                wanted = [v for v in wanted if v not in gone]
            numbered = f"{_TURNS} FROM ({numbered}) WHERE which IS NOT NULL"
        total = self.db.execute(f"SELECT count(*) FROM ({numbered})").fetchall()[0][0]
        rows = _count(min(total, sample["rows"]))
        extra = "nr, which, turn" if column else "nr, which"
        query = (
            f"SELECT * EXCLUDE ({extra}) FROM (SELECT * FROM ({numbered}) ORDER BY {_order(sample)} LIMIT {sample['rows']}) "
            "ORDER BY nr"
        )
        about = {
            "first": f"The first {rows} of the result.",
            "random": f"{rows[0].upper()}{rows[1:]} of the result, chosen at random.",
            "chosen": f"{rows} of the result{_with(wanted, column)}.",
        }[sample["how"]]
        return query, about, notes

    # -- what the new table knows about its columns

    def defaults(self, found: dict) -> dict:
        out = _defaults(self.store, found)
        titles = self.store.table_entry(self.base).get("titles", {})
        for name, key in zip(self.link.names, self.keys, strict=True):
            if key.way in RANGES or key.way == "weekday":
                order = [*key.labels().values()]
                if len(order) > 1:
                    out["codes"][name] = {
                        "title": titles.get(key.column, ""),
                        "kind": "steps",
                        "names": {},
                        "order": order,
                        "said": True,
                    }
            if key.way == "every" and self.store.table_entry(self.base)["roles"].get(key.column) == "time":
                out["roles"][name] = "time"
        return out


def longer_order(store: Store, table: str, defaults: dict) -> None:
    """New rows can need more ranges of the same width. In a table that was there, they get their place between those
    from before."""
    now, known, more = tables.names_now(store, table), codes_of(store, table), {}
    for column, made in tables.table_meta(store, table)["source"]["made"].items():
        name, found = now.get(column, column), defaults["codes"].get(made.get("called", column), {})
        old, new = known.get(name, {}).get("order"), found.get("order")
        if old and new and not {*new} <= {*old} and _are_ranges([*old, *new]):
            more[name] = sorted({*old, *new}, key=lowest)

    def change(manifest: dict) -> None:
        for name, order in more.items():
            manifest["tables"][table]["codes"][name]["order"] = order

    if more:
        store.update(change)


def _are_ranges(order: list[str]) -> bool:
    return all(
        " to under " in label or label.startswith("under ") or label.endswith(" or more") for label in order
    )
