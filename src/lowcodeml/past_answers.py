"""Before a model learns: whether its inputs hold the answers of other rows, and whether the test rows keep them apart.

A column such as "ill at the visit before" holds the answer of another row. With test rows from anywhere, answers of
test rows would reach the rows to learn from. Two ways of splitting keep them apart: by the date that said which rows
came earlier, or with the whole history of each person in one part. So that date and those people are followed from the
table that was combined into copies, queries and other combined tables. Where they cannot be followed, the split is
refused.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

import polars as pl

from . import data, in_time, sql, store_files
from . import portable as core
from .portable import PipelineError

if TYPE_CHECKING:
    from .origin import Origins
    from .project import Store

Key = tuple[
    str, int, bool
]  # a combined table, which of its links looked at earlier rows, and if at its own rows
UNUSED = ("ignore", "id", "target", "event", "weight")


@dataclass
class _Link:
    """What the columns of a table say about the way in which earlier rows were found. `dates`: the date of the row.
    `who`: for each column that the rows were matched by, the columns that hold it now."""

    dates: set[str] = field(default_factory=set)
    who: list[set[str]] = field(default_factory=list)

    def called(self, now) -> _Link:
        """The same after a change of names. `now` gives the columns that hold one, or none."""
        return _Link(
            {n for c in self.dates for n in now(c)},
            [{n for c in names for n in now(c)} for names in self.who],
        )

    def both(self, other: _Link) -> _Link:
        if len(self.who) != len(other.who):
            return _Link()
        return _Link(self.dates & other.dates, [a & b for a, b in zip(self.who, other.who, strict=True)])


class _Links:
    """The links behind the columns of each table."""

    def __init__(self, origins: Origins):
        self.origins, self.store, self.known = origins, origins.store, {}
        self.lost: list[str] = []  # tables of queries that cannot be followed

    def of(self, table: str, steps: list[dict] | None = None) -> dict[Key, _Link]:
        """With `steps`, as the table was after these fixes."""
        if table not in self.origins.tables:
            return {}
        now = self.origins.tables[table]["steps"]
        if steps is not None and steps != now:
            return _after(self.raw(table), steps)
        if table not in self.known:
            self.known[table] = {}  # a table can have been made again from one that was made from it
            self.known[table] = _after(self.raw(table), now)
        return self.known[table]

    def raw(self, table: str) -> dict[Key, _Link]:
        """The links as they are before the first fix."""
        out = self._made(table)
        for link in (self.origins.said_before(table) or {}).get("links", []):
            out[tuple(link["key"])] = _Link({*link["dates"]}, [{*names} for names in link["who"]])
        return out

    def _made(self, table: str) -> dict[Key, _Link]:
        meta = data.table_meta(self.store, table)
        source, columns = meta["source"], set(meta["types"])
        if copied := source.get("copied") or source.get("of_run"):
            changed = source.get("found", {}) if "prepared" in source else {}
            kept = {c for c in columns if not changed.get(c)}
            links = self.of(copied["table"], copied["steps"])
            return {key: link.called(lambda c: {c} & kept) for key, link in links.items()}
        if source.get("made"):
            return self._combined(table, meta["options"].get("combine") or {}, source["made"])
        if "inputs" in source:
            return self._typed(table, meta["options"].get("sql"), list(source["inputs"]), list(columns))
        return {}

    def _combined(self, table: str, recipe: dict, made: dict) -> dict[Key, _Link]:
        links = recipe.get("links", [recipe] if recipe.get("how") == "columns" else [])
        plain: dict[
            tuple[str, str], set[str]
        ] = {}  # the columns that were taken as they are, by where they are from
        for column, m in made.items():
            if not m["how"] and not m.get("filled"):
                for name, was in m["from"]:
                    plain.setdefault((name, was), set()).add(column)

        def at(name: str, column: str) -> set[str]:
            return plain.get((name, column), set())

        out = {}
        for i, link in enumerate(links):
            if link.get("known_by"):
                base = link.get("to") or recipe["base"]
                out[table, i, link["tables"] == [recipe["base"]]] = _Link(
                    at(base, link["known_by"]), [at(base, a) for a, _ in link["on"] or []]
                )
        for name in dict.fromkeys(name for m in made.values() for name, _ in m["from"]):
            whole = [x for x in links if name in x["tables"] and x.get("repeats") != "summary"]
            once = (
                len(whole) + (name == recipe.get("base")) < 2 or not links
            )  # else a column can be from either row
            for key, link in self.of(name).items():
                found = link.called(lambda c, name=name, once=once: at(name, c) if once else set())
                for x in links:
                    if name in x["tables"]:  # what the rows were matched by is equal in both tables
                        base = x.get("to") or recipe["base"]
                        for a, b in x["on"] or []:
                            found.dates |= at(base, a) if b in link.dates else set()
                            for names, before in zip(found.who, link.who, strict=True):
                                names |= at(base, a) if b in before else set()
                out[key] = out[key].both(found) if key in out else found
        return out

    def _typed(
        self, table: str, query: str | None, inputs: list[str], columns: list[str]
    ) -> dict[Key, _Link]:
        before = {n: self.of(n) for n in inputs if n in self.origins.tables}
        if not query or not any(before.values()):
            return {}
        trails = {n: self.origins.of(n) for n in before}
        behind = sql.rows_behind(query, columns, {n: list(t) for n, t in trails.items()})
        if behind is None:
            self.lost.append(table)
            behind = {}
        spelled = {(n, c.lower()): c for n, t in trails.items() for c in t}
        out: dict[Key, _Link] = {}
        for column, trail in self.origins.raw(table).items():
            for key in trail.past:
                uses = [
                    (name, beside)
                    for name, was, beside in behind.get(column, (None, []))[1]
                    if (one := trails[name].get(spelled.get((name, was)))) and key in one.past
                ]
                for name, beside in uses or [(None, set())]:

                    def now(c: str, name=name, beside=beside) -> set[str]:
                        return {
                            d
                            for d in beside
                            if behind[d][0] and spelled.get(behind[d][0]) == c and behind[d][0][0] == name
                        }

                    found = before[name][key].called(now) if name and key in before[name] else _Link()
                    out[key] = out[key].both(found) if key in out else found
        return out


def _after(links: dict[Key, _Link], steps: list[dict]) -> dict[Key, _Link]:
    """The links after the fixes of a table. A column that got other values does not count any more."""
    for step in steps:
        if step["op"] == "rename":
            links = {k: x.called(lambda c, names=step["names"]: {names.get(c, c)}) for k, x in links.items()}
        elif (
            changed := {step["name"]}
            if step["op"] == "derive"
            else {*core.changes(step), *step.get("take", {})}
        ):
            links = {k: x.called(lambda c, changed=changed: {c} - changed) for k, x in links.items()}
    return links


def before_removal(store: Store, table: str) -> dict[str, dict]:
    """What the tables that were made from this one know through it about earlier rows. It is kept with them when this
    one is removed, or nobody could follow their columns any more."""
    from .origin import Origins, made_from

    origins, out = Origins(store), {}
    links = _Links(origins)
    for name in origins.tables:
        if name == table or table not in made_from(data.table_meta(store, name)):
            continue
        trails = origins.raw(name)
        every = {one for t in trails.values() for was in t.past.values() for one in was}
        if not every:
            continue
        out[name] = {
            "columns": {
                c: {
                    "names": sorted(map(list, (t.reads | t.kept | t.sources) & every)),
                    "past": [
                        {"key": list(key), "was": sorted(map(list, was))} for key, was in t.past.items()
                    ],
                }
                for c, t in trails.items()
            },
            "links": [
                {"key": list(key), "dates": sorted(x.dates), "who": [sorted(names) for names in x.who]}
                for key, x in links.raw(name).items()
            ],
        }
    return out


def check_split(
    store: Store,
    table: str,
    by_role: dict[str, str],
    strategy: str,
    inputs: Iterable[str] | None = None,
) -> None:
    """Refuse test rows whose answers would reach the rows to learn from. `inputs`: the columns that a model gets, if
    they are chosen already."""
    from .origin import Origins  # it reads runs, which are made with this

    origins = Origins(store)
    known, roles = origins.of(table), store.table_entry(table)["roles"]
    answers = [by_role[r] for r in ("target", "event") if by_role.get(r) in known]
    itself = set().union(*(known[a].reads - known[a].sources | known[a].kept for a in answers))
    alike = itself | origins.says_the_same(
        table
    )  # for another table, combine.py and the run warn about these
    used = (
        [c for c in known if roles.get(c) not in UNUSED]
        if inputs is None
        else [c for c in inputs if c in known]
    )
    found = {
        c: keys
        for c in used
        if (keys := {k for k, was in known[c].past.items() if was & (alike if k[2] else itself)})
    }
    if strategy == "horizon":
        ahead = [c for c in used if roles.get(c) == "ahead" and known[c].past]
        if ahead:
            one = len(ahead) == 1
            raise PipelineError(
                f"{in_time.few(ahead)} {'comes' if one else 'come'} from earlier rows, so nobody knows "
                f"{'it' if one else 'them'} for the whole time ahead. Give {'it' if one else 'them'} the use 'until_now' "
                "(known only afterwards).",
                "past_answers",
            )
        return
    if not found:
        return
    follow = _Links(origins)
    links = follow.of(table)
    needed = [links.get(key, _Link()) for key in sorted(set().union(*found.values()))]
    if strategy == "time" and all(by_role["time"] in link.dates for link in needed):
        return
    if strategy == "group" and all(_stays_inside(store, table, by_role["group"], link) for link in needed):
        return
    if follow.lost and not all(link.dates for link in needed):
        raise PipelineError(
            f"{in_time.few(follow.lost)} was made with a query that Ithax-ML cannot follow, on a table with earlier values "
            f"of {by_role['target']}. So any of its columns may hold them, and the answers of the test rows would reach "
            "the rows to learn from. Write the query as one plain SELECT, without WITH and without a query inside FROM, or "
            "set test rows aside in the table that it reads.",
            "past_answers",
        )
    one = len(found) == 1
    it = "it" if one else "them"
    dates = sorted(set.intersection(*(link.dates for link in needed)))
    if dates:
        way = f"Set the last rows aside instead, by {in_time.few(dates[:1])}, which says which rows came earlier (give it the use Time)"
    else:
        way = (
            f"Set the last rows aside instead, by the date that says which rows came earlier. {table} has no column that "
            "is surely this date, so take it along, or use the table that was combined"
        )
    raise PipelineError(
        f"{in_time.few(list(found))} {'holds' if one else 'hold'} earlier values of {by_role['target']}. With these test "
        f"rows, their answers would reach the rows to learn from through {it}. {way}. Or keep all rows of one person or "
        f"shop together (the use Group), or give {it} the use Not used.",
        "past_answers",
    )


def _stays_inside(store: Store, table: str, group: str, link: _Link) -> bool:
    """Whether every row found its earlier rows in its own group, so that no answer leaves it."""
    if not link.who or not all(link.who):
        return False
    if any(group in names for names in link.who):
        return True
    on = [min(names) for names in link.who]
    rows = store_files.scan(data.view_path(store, table)).select(*dict.fromkeys(on), group).drop_nulls(on)
    of_one = rows.group_by(*dict.fromkeys(on)).agg(pl.col(group).n_unique().alias("__groups"))
    return not of_one.select((pl.col("__groups") > 1).any()).collect(engine="streaming").item()
