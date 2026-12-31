"""Where a column comes from: back to its file through fixes, combined tables and copies, and on to what uses it.

Only what the project wrote down is told. A typed query or a Python function can do anything with a column, so there the
trail ends, and the answer says so.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace

import polars as pl

from . import data as tables
from . import portable as core
from . import portable_network as networks
from . import renames, sql
from .portable import PipelineError
from .project import Store
from .report import step_told

ANSWERS = ("target", "event")  # uses of a column that hold what a model has to find out
FEW = 4
LOOKED_AT = 1000  # rows that two columns must share before all of them are compared
ENOUGH = 100  # rows from which on two columns are not equal by chance


def _said(names: list[str], word: str = "") -> str:
    names = list(dict.fromkeys(names))
    if len(names) > FEW:
        names = [*names[: FEW - 1], f"{len(names) - FEW + 1} more{word}"]
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"


def _add(into: list, more: list) -> None:
    into += [x for x in more if x not in into]


@dataclass
class _Trail:
    """What is known about one column of one table."""

    files: list[str] = field(default_factory=list)
    path: list[dict] = field(default_factory=list)  # from the file to now
    reads: set[tuple[str, str]] = field(default_factory=set)  # columns of tables that went into it
    earlier: set[tuple[str, str]] = field(
        default_factory=set
    )  # the same, but only what was known before the row
    computed: set[tuple[str, str]] = field(default_factory=set)  # what a typed query may have used for it
    chosen: set[tuple[str, str]] = field(
        default_factory=set
    )  # what chose the rows of the table that "Combine tables" took it from. Then also a blank tells about it
    told: set[tuple[str, str]] = field(
        default_factory=set
    )  # what a typed query may have used for a column that "Combine tables" added, if not only from before the row
    sources: set[tuple[str, str]] = field(
        default_factory=set
    )  # what a formula or a typed query read for this column alone, not for all columns of its table
    same: tuple[str, str] | None = (
        None  # the column that it was taken from as it is, or None if it was worked out
    )
    across: dict[tuple[str, str], set[tuple[str, str]]] = field(
        default_factory=dict
    )  # what a typed query used, with the columns that can be its date because they are from the same row
    past: dict[tuple, set[tuple[str, str]]] = field(
        default_factory=dict
    )  # by table and link that looked at earlier rows: what this column holds of them, see `past_answers.py`
    kept: set[tuple[str, str]] = field(
        default_factory=set
    )  # what a typed query took as it is for this column, by all its names
    unknown: list[str] = field(default_factory=list)  # why the trail ends
    made: str | None = None  # the last thing that gave it its values, if it did not come out of a file
    rule: str | None = None  # how "Combine tables" made it
    step: dict | None = None  # the step of time that this date names by its start, such as an hour
    by_step: bool = False  # whether it was worked out from such a date

    def copy(self) -> _Trail:
        return replace(
            self,
            files=[*self.files],
            path=[*self.path],
            reads={*self.reads},
            earlier={*self.earlier},
            computed={*self.computed},
            chosen={*self.chosen},
            told={*self.told},
            sources={*self.sources},
            across=dict(self.across),
            past=dict(self.past),
            kept={*self.kept},
            unknown=[*self.unknown],
        )

    def also(self, other: _Trail) -> None:
        _add(self.files, other.files)
        _add(self.path, other.path)
        _add(self.unknown, other.unknown)
        self.reads |= other.reads
        self.earlier |= other.earlier
        self.computed |= other.computed
        self.chosen |= other.chosen
        self.told |= other.told
        self.sources |= other.sources
        self.mix(other.across)
        self.remember(other.past)

    def remember(self, past: dict[tuple, set[tuple[str, str]]]) -> None:
        """The part of `also` that says which earlier rows this column knows."""
        for key, was in past.items():
            self.past[key] = self.past.get(key, set()) | was

    def mix(self, across: dict[tuple[str, str], set[tuple[str, str]]]) -> None:
        """The part of `also` that says which dates belong to what was used."""
        for one, dates in across.items():
            self.across[one] = self.across[one] & dates if one in self.across else dates

    def misdated(self, date: _Trail | None) -> set[tuple[str, str]]:
        """What a typed query used for this column although this date of its table is not the one of those values: a
        date that was worked out, such as the first one of each person, or one from another row."""
        if not date or not date.same:
            return {*self.computed}
        return {one for one, dates in self.across.items() if date.same not in dates}

    def then(self, table: str, words: str, kind: str) -> None:
        _add(self.path, [{"table": table, "words": words, "kind": kind}])


class Origins:
    """The origins of all columns of a project, each table worked out once. Without `dated` nothing is said about which
    dates belong to what a typed query used, which takes long with thousands of columns."""

    def __init__(self, store: Store, dated: bool = True):
        self.store, self.tables, self.dated = store, store.manifest()["tables"], dated
        self.known: dict[str, dict[str, _Trail]] = {}
        self.open: list[str] = []  # tables that are being worked out
        self.signs: dict[tuple[str, str], tuple | None] = {}
        self.equal: dict[tuple, bool] = {}

    def of(self, table: str) -> dict[str, _Trail]:
        if table not in self.known:
            self.open.append(table)
            try:
                self.known[table] = self._fixed(table, self.raw(table), self.tables[table]["steps"])
            finally:
                self.open.pop()
        return self.known[table]

    # -- one table

    def behind(self, table: str, meta: dict) -> dict[str, list[str]]:
        """By which names the tables before this one have what its columns were taken or worked out from, for the
        columns where that is not just their own name. `table` is the name that it has or gets."""
        kept = {t: tables.table_meta(self.store, t)["source"].get("behind", {}) for t in self.tables}
        out = {}
        for column, trail in self.raw(table, meta).items():
            read = trail.reads | trail.sources
            # What was before those tables can be gone, so what they say about it counts too.
            names = {c for _, c in read}.union(*(kept[t].get(c, ()) for t, c in read if t in kept))
            if names := names - {column, ""}:
                out[column] = sorted(names)
        return out

    def raw(self, table: str, meta: dict | None = None) -> dict[str, _Trail]:
        """The columns as they are before the first fix."""
        there = meta is None  # else it is being made, and may take the name of another one
        meta = meta or tables.table_meta(self.store, table)
        source, out = meta["source"], {}
        columns = list(meta["types"])
        copied, made = source.get("copied") or source.get("of_run"), source.get("made")
        if "prepared" in source:
            before, run = self._before(table, copied["table"], copied["steps"]), copied["run"]
            for column in columns:
                behind = source["found"].get(column)
                if behind is None and (before is None or column in before):  # the target as it was
                    out[column] = self._from(before, copied["table"], column)
                    out[column].then(table, f"kept beside what the model of run {run} got", "copy")
                    continue
                words = f"prepared for run {run}" + (f" from {_said(behind)}" if behind else "")
                out[column] = _Trail(made=words)
                for one in behind or []:
                    out[column].also(self._from(before, copied["table"], one))
                out[column].then(table, words, "found")
        elif copied:
            before = self._before(table, copied["table"], copied["steps"])
            words = (
                f"copied from {copied['table']}"
                if "copied" in source
                else f"kept with the answers of run {copied['run']}"
            )
            for column in columns:
                out[column] = self._from(before, copied["table"], column)
                out[column].then(table, words, "copy")
        elif made:
            rules = meta["options"].get("rules", {})
            for column in columns:
                out[column] = self._made(table, column, made.get(column), rules.get(column))
            recipe = meta["options"].get("combine") or {}
            links = recipe.get("links", [recipe] if recipe.get("how") == "columns" else [])
            chose = [self._chose(table, link, recipe.get("named") or {}) for link in links]
            for column, trail in out.items():  # which link looked at the earlier rows
                if was := trail.past.pop(None, None):
                    behind = {name for name, _ in made[column]["from"]}
                    for i, link in enumerate(links):
                        if behind & {*link["tables"]}:
                            again = link["tables"] == [recipe["base"]]  # its own rows once more
                            trail.remember({(table, i, again): was[again]})
            for link, by in zip(links, chose, strict=True):
                behind = set(link["tables"])  # and what is linked to these tables
                for _ in links:
                    behind |= {t for x in links if x.get("to") in behind for t in x["tables"]}
                for column, trail in out.items():
                    if any(source in behind for source, _ in (made.get(column) or {}).get("from", [])):
                        trail.chosen |= by
                        trail.told |= trail.computed
                    if link.get("dated"):
                        self._dated(trail, table, link, recipe.get("named") or {}, made.get(column))
            if recipe.get("how") == "groups":
                for column, by in zip(made, recipe["by"], strict=False):  # the groupings come first
                    if column in out and by.get("way") == "every":
                        out[column].step = {"unit": by["unit"], "number": by["number"]}
            for link, by in zip(links, chose, strict=True):
                if link["keep"] == "matching":  # which rows are left, the other table has decided
                    for trail in out.values():
                        trail.computed |= by
        elif "inputs" in source:
            reads = _said(list(source["inputs"])) if source["inputs"] else "no table"
            why = f"{table} was made with a typed query on {reads}, which cannot be followed column by column"
            behind = self._computed(table, meta["options"].get("sql"), list(source["inputs"]), columns)
            every = _in_all([behind[c].computed for c in columns])
            out = {
                c: replace(
                    behind[c],
                    unknown=[why],
                    made="the result of a typed query",
                    sources=behind[c].computed - every,
                )
                for c in columns
            }
        else:
            files = [f["name"] for f in source.get("files", [])] or [
                tables.named_now(self.store, table, meta["id"])["name"]
            ]
            files = files if len(files) <= FEW else [f"{source['name']} ({len(files):,} files)"]
            for column in columns:
                out[column] = _Trail(
                    [*files], [{"table": table, "words": f"{column} in {_said(files)}", "kind": "file"}]
                )
        for column, features in source.get("found", {}).items():
            if column in out and not (made or "inputs" in source or "prepared" in source):
                out[column] = self._answer(table, source, column, features)
        for column, words in source.get("judged", {}).items():
            if column in out and not (made or "inputs" in source):
                out[column] = _Trail(made=words)
                out[column].then(table, words, "found")
        for column, step in source.get("steps", {}).items():
            if column in out and not out[column].step:  # the table that says so can be gone
                out[column].step = step
        said_before = self.said_before(table) if there else None
        for column, said in (said_before or {}).get("columns", {}).items():
            if column in out:
                out[column].kept |= {tuple(one) for one in said["names"]}
                out[column].remember({tuple(p["key"]): {tuple(o) for o in p["was"]} for p in said["past"]})
        typed = "inputs" in source and not (copied or made or "prepared" in source)
        for column, trail in out.items():
            trail.reads.add((table, column))
            if not typed:
                trail.same = trail.same or (table, column)
        return out

    def said_before(self, table: str) -> dict | None:
        """What `past_answers.py` kept with a table when one that it was made from was removed."""
        gone = made_from(tables.table_meta(self.store, table)) - self.tables.keys()
        return self.tables[table].get("past") if gone else None

    def _dated(self, trail: _Trail, table: str, link: dict, named: dict, made: dict | None) -> None:
        """What a typed query used for a column that was matched by a date which is not the one of its values can come
        from after the row, whatever that date says. What has its own date belongs to the row from now on."""
        for name, column in (made or {}).get("from", []):
            before = self._before(table, name) or {} if name in link["tables"] else {}
            if column in before and before[column].computed:
                used = before[column]
                date = renames.since(self.store, name, named.get(name)).get(link["dated"], link["dated"])
                wrong = used.misdated(before.get(date))
                trail.told |= wrong
                trail.across = {k: d for k, d in trail.across.items() if k in wrong or k not in used.across}

    def _chose(self, table: str, link: dict, named: dict) -> set[tuple[str, str]]:
        """What the rows of a linked table were chosen by. A condition counts for every column, so also for the ones
        that say what belongs together, which can have new names since. `named` says what they stood for."""
        keys, out = {b for _, b in link["on"] or []} | {link.get("dated")}, set()
        for name in link["tables"]:
            before = self._before(table, name) or {}
            called = renames.since(self.store, name, named.get(name)) if before else {}
            out = out.union(*(before[c].computed for c in {called.get(k, k) for k in keys} & before.keys()))
        return out

    def _computed(
        self, table: str, query: str | None, inputs: list[str], columns: list[str]
    ) -> dict[str, _Trail]:
        """What the columns of a typed query may hold, only to keep an answer out. It is no origin to tell anybody."""
        before = {n: self._before(table, n) or {} for n in inputs}

        called: dict[str, list[_Trail]] = {}  # by name, because a table can have thousands of columns
        for trails in before.values():
            for column, trail in trails.items():
                called.setdefault(column.lower(), []).append(trail)

        def behind(names: set[str]) -> _Trail:
            out = _Trail()
            for trail in (t for name in names for t in called.get(name, ())):
                out.computed |= trail.reads | trail.computed
                out.chosen |= trail.chosen
                out.told |= trail.told
            return out

        every = {c.lower() for trails in before.values() for c in trails}
        # A name counts as a target only if no other table of the query has it for something else.
        targets = {(n, c.lower()) for n in before for c in self.target_of(n)}
        others = {c.lower() for n, trails in before.items() for c in trails if (n, c.lower()) not in targets}
        whole = {c for _, c in targets} - others
        read = sql.columns_read(query, columns, every, whole) if query else dict.fromkeys(columns, every)
        out = {column: behind(names) for column, names in read.items()}
        rows = None
        if query and self.dated:
            rows = sql.rows_behind(query, columns, {n: list(t) for n, t in before.items()})
        known = {(n, c.lower()): t for n, trails in before.items() for c, t in trails.items()}
        same = {c: known[one].same for c, (one, _) in (rows or {}).items() if one in known}
        for column, trail in out.items():
            one, uses = (rows or {}).get(column, (None, []))
            behind_it = [one] if one in known else [(n, c) for n, c, _ in uses if (n, c) in known]
            trail.kept = {x for b in behind_it for x in known[b].reads | known[b].kept}
            trail.step = known[one].step if one in known else None
            if not trail.step:
                asked = behind_it if column in (rows or {}) else known
                trail.by_step = any(known[b].step or known[b].by_step for b in asked)
            if column not in (rows or {}):
                trail.kept = {*trail.computed}  # it can hold any of them
            for used in [known[u] for u in {(n, c) for n, c, _ in uses} if u in known] or [
                t for u, t in known.items() if column not in (rows or {}) and u[1] in read[column]
            ]:
                trail.remember(used.past)
            if column not in (rows or {}):  # it can be from any row
                trail.across = {one: set() for one in trail.computed}
                continue
            trail.same = (table, column) if same.get(column) else None
            for name, its, dates in rows[column][1]:
                used = known.get((name, its), _Trail())
                for one in used.reads | used.computed:
                    was = used.across.get(one)
                    fits = {d for d in dates if same.get(d) and (was is None or same[d] in was)}
                    trail.mix({one: {(table, d) for d in fits}})
        return out

    def _answer(self, table: str, source: dict, column: str, features: list[str]) -> _Trail:
        """A group or a score that a run found."""
        run, trail = source.get("of_run"), _Trail(made=f"found by {source['name']} from {_said(features)}")
        trail.then(table, trail.made, "found")
        if run:
            before = self._before(table, run["table"], run["steps"])
            for feature in features:
                trail.also(self._from(before, run["table"], feature))
        else:
            trail.unknown.append(f"{table} does not say from which table its answers were found")
        return trail

    def _before(self, table: str, source: str, steps: list[dict] | None = None) -> dict[str, _Trail] | None:
        """The columns of the table behind another one. None: it is gone, or it has since been made from this one."""
        if source not in self.tables or source in self.open:
            return None
        if steps is None or steps == self.tables[source]["steps"]:
            return self.of(source)
        self.open.append(source)
        try:
            return self._fixed(source, self.raw(source), steps)
        finally:
            self.open.pop()

    @staticmethod
    def _from(before: dict[str, _Trail] | None, source: str, column: str) -> _Trail:
        if before is None:
            why = f"{source} is no longer in the project as it was then"
        elif column not in before:
            why = f"{source} no longer has the column {column}"
        else:
            return before[column].copy()
        return _Trail(unknown=[why], reads={(source, column)})

    def _made(self, table: str, column: str, made: dict | None, rule: str | None) -> _Trail:
        if made is None:
            return _Trail(unknown=[f"{table} does not say what {column} was made from"])
        trail, before = None, []
        for source, name in made["from"]:
            if name is None:  # a number of rows belongs to the table, not to one of its columns
                found = _Trail(self._files_of(source), reads={(source, "")})
            else:
                found = self._from(self._before(table, source), source, name)
            before.append(f"{name} of {source}" if name else source)
            trail = trail or found
            if trail is not found:
                trail.also(found)
        trail = trail or _Trail()
        if made["how"] or made.get("filled"):
            trail.rule = (
                rule
                or f"{' of '.join(h.replace('_', ' ') for h in made['how'])}{f' of {_said(before)}' if before else ''}"
            )
            trail.made = None if made.get("filled") else trail.rule
            trail.then(table, trail.rule, "combine")
        elif rule:
            trail.rule = rule
            trail.then(table, rule, "combine")
        elif before:
            trail.then(table, f"taken from {_said(before)}", "combine")
        # Tables made before "before" was told apart from "by then" say only True.
        if made.get("earlier") == "before" or (
            made.get("earlier") and "not on the day itself" in (rule or "")
        ):
            before = trail.earlier | trail.reads
            trail.past[None] = {True: before | trail.kept, False: before}
            trail.earlier, trail.reads, trail.computed = trail.earlier | trail.reads, set(), set()
            trail.kept = set()
        return trail

    def _files_of(self, table: str) -> list[str]:
        if table not in self.tables or table in self.open:
            return []
        out: list[str] = []
        for trail in self.of(table).values():
            _add(out, trail.files)
        return out

    def _fixed(self, table: str, columns: dict[str, _Trail], steps: list[dict]) -> dict[str, _Trail]:
        """What the fixes of a table do to its columns."""
        now = {c: t.copy() for c, t in columns.items()}
        for step in steps:
            if step["op"] == "python":
                why = f"{step.get('function')}() in steps.py can change every column of {table}, and cannot be followed"
                for trail in now.values():
                    _add(trail.unknown, [why])
                now["*"] = _Trail(unknown=[why])
            elif step["op"] == "rename":
                now = {step["names"].get(c, c): t for c, t in now.items()}
                for old, new in step["names"].items():
                    if new in now:
                        now[new] = now[new].copy()
                        now[new].reads.add((table, new))
                        now[new].then(table, f"rename {old} to {new}", "fix")
            elif step["op"] == "columns":
                now = {c: t for c, t in now.items() if c not in step.get("leave_out", [])}
            elif step["op"] == "derive":
                trail = _Trail(made=step["formula"], reads={(table, step["name"])})
                for column in sorted(core.formula_columns(step["formula"])):
                    trail.also(
                        now.get(column) or now.get("*") or _Trail(unknown=[f"{column} is not in {table}"])
                    )
                trail.sources |= trail.reads - {(table, step["name"])}
                read = core.formula_columns(step["formula"]) & now.keys()
                trail.by_step = any(now[c].step or now[c].by_step for c in read)
                trail.then(table, step_told(step, self.store), "fix")
                now[step["name"]] = trail
            else:
                asked = (core.step_columns(step) or set()) & set(now)
                if step["op"] == "drop_missing":  # a column as it came is blank by chance, not by its value
                    asked = {c for c in asked if now[c].made or now[c].computed}
                if step["op"] in (
                    "filter",
                    "drop_missing",
                ):  # which rows are left tells what they were chosen by
                    chose = set().union(*(now[c].reads | now[c].computed for c in asked))
                    now = {c: replace(t.copy(), computed=t.computed | chose) for c, t in now.items()}
                helpers = (core.step_columns(step) or set()) - core.changes(step)
                for column in core.changes(step) & set(now):
                    now[column] = now[column].copy()
                    for helper in sorted(helpers & set(now)):
                        now[column].reads |= now[helper].reads
                        now[column].earlier |= now[helper].earlier
                        now[column].computed |= now[helper].computed
                        now[column].chosen |= now[helper].chosen
                        now[column].told |= now[helper].told
                        now[column].mix(now[helper].across)
                        now[column].remember(now[helper].past)
                        _add(now[column].unknown, now[helper].unknown)
                    now[column].then(table, step_told(core.only_for(step, {column}), self.store), "fix")
        return now

    # -- the target

    def target_of(self, table: str) -> list[str]:
        roles = self.tables[table]["roles"] if table in self.tables else {}  # somebody removed it
        return [c for c, r in roles.items() if r in ANSWERS]

    def answers(self, table: str) -> set[tuple[str, str]]:
        """The target of this table, by all names it has had, and those of the other tables."""
        out = {(t, c) for t in self.tables for c in self.target_of(t)}
        for column in self.target_of(table):
            if trail := self.of(table).get(
                column
            ):  # only as long as it is the same column, not what it was worked out from
                out |= trail.reads if trail.made is None else set()
        return out

    def by_name(self, table: str) -> set[tuple[str, str]]:
        """The answers, and in every table the columns with a name that the target has or had: another table can have
        the same file. Only for what a query used, because a column of another table can have the name by chance."""
        mine, answers = set(self.target_of(table)), self.answers(table)
        if mine:
            called = {n: c for c, n in tables.names_now(self.store, table).items()}
            mine |= {called[c] for c in mine if c in called}
            for column in self.target_of(table):
                trail = self.of(table).get(column)
                mine |= {c for _, c in trail.reads} if trail and trail.made is None else set()
        return answers | {(t, m) for t in self.tables for m in mine}

    def rows_by(self, table: str) -> set[tuple[str, str]]:
        """What the rows of a table were chosen by: a query or a fix counts it for every column."""
        return _in_all([t.computed for c, t in self.of(table).items() if c != "*"])

    def worked_out_from(self, table: str) -> set[tuple[str, str]]:
        """What the target was worked out from, such as y for y * 2, back to the files. A model may get these columns,
        as they can be known before it. But rows that one of them chose tell the target."""
        known = self.of(table)
        out, todo = set(), set().union(*(known[c].sources for c in self.target_of(table) if c in known))
        while todo:
            name, column = one = todo.pop()
            if one not in out:
                out.add(one)
                todo |= self._behind(name, column).sources
        return out

    def _behind(self, table: str, column: str) -> _Trail:
        if table not in self.tables or table in self.open:
            return _Trail()
        return self.of(table).get(column) or _Trail()

    def says_the_same(self, table: str) -> set[tuple[str, str]]:
        """What the target was worked out from, if that is one column of one file, by all its names."""
        worked = self.worked_out_from(table)
        first = {one for one in worked if not self._behind(*one).sources}
        return worked if any(first <= self._behind(*one).reads | {one} for one in first) else set()

    def like_the_target(self, table: str, columns: set[tuple[str, str]], rows: bool = False) -> dict:
        """Those of these columns with the same values as the target, such as a file that gives it another name, each
        with the column it was compared with. `rows`: they chose rows, so also what the target was worked out from
        counts."""
        known = self.of(table)
        mine = set().union(*(known[c].reads - known[c].sources for c in self.target_of(table) if c in known))
        mine |= self.worked_out_from(table) if rows else self.says_the_same(table)
        long = {self._rows_of(t) for t, _ in mine} - {None}
        others = {o for o in columns - mine if self._rows_of(o[0]) in long}
        if not others:
            return {}
        self._look_at(mine | others)
        out = {}
        for other in sorted(others):
            for one in sorted(mine):
                if self._same_values(one, other):
                    out[other] = one
                    break
        return out

    def _rows_of(self, table: str) -> int | None:
        """None: too few to compare."""
        rows = tables.table_meta(self.store, table)["rows"] if table in self.tables else 0
        return rows if rows >= ENOUGH else None

    def _look_at(self, columns: set[tuple[str, str]]) -> None:
        """What tells quickly that two columns differ: the number of rows, the first ones, and the limits."""
        for table in {t for t, _ in columns - self.signs.keys() if t in self.tables}:
            meta = tables.table_meta(self.store, table)
            asked = [c for t, c in sorted(columns) if t == table and (t, c) not in self.signs]
            there = [c for c in asked if c in meta["types"]] if self._rows_of(table) else []
            if there:
                lf = tables.before_fixes(self.store, table)
                first = lf.select(there).head(LOOKED_AT).collect()
                broken = [c for c in there if first[c].dtype.is_float()]
                limits = _limits(lf, broken)
                self.signs |= {(table, c): (meta["rows"], first[c], limits.get(c)) for c in there}
        self.signs = dict.fromkeys(columns) | self.signs

    def _same_values(self, one: tuple[str, str], other: tuple[str, str]) -> bool:
        a, b = self.signs[one], self.signs[other]
        if a is None or b is None or a[0] != b[0]:
            return False
        if not (_in_place(a[1], b[1]) or (a[2] and a[2] == b[2])):
            return False
        if (one, other) not in self.equal:
            values = [
                tables.before_fixes(self.store, t).select(c).collect().to_series() for t, c in (one, other)
            ]
            self.equal[one, other] = _equal(*values)
        return self.equal[one, other]

    def beside(self, table: str) -> set[tuple[str, str]]:
        """What a target that was itself fetched from the time before was made from. It was known before the row, but
        another column from there knows the target."""
        known = self.of(table)
        return {
            source
            for column in self.target_of(table)
            if column in known and known[column].made is None
            for source in known[column].earlier
        }


def steps_of(store: Store, names: list[str], meta: dict | None = None) -> dict[str, dict[str, dict | None]]:
    """Per table its dates that name a step of time by its start, such as the hours of "Summarize one table", and None
    for those that were worked out from such a date. The values beside them are only known at the end of the step.
    With `meta`, the one table is being made, and its columns are those before the first fix."""
    metas = [tables.table_meta(store, t) for t in store.manifest()["tables"]]
    if not any(
        m["source"].get("steps") or any(k.get("way") == "every" for k in (m["options"].get("combine") or {}).get("by", []))
        for m in metas
    ):  # fmt: skip
        return {}
    all_ = Origins(store)
    return {
        name: {
            c: t.step
            for c, t in (all_.raw(name, meta) if meta else all_.of(name)).items()
            if t.step or t.by_step
        }
        for name in names
    }


def made_from(meta: dict) -> set[str]:
    """The tables that a table was made from directly."""
    source = meta["source"]
    copied = source.get("copied") or source.get("of_run") or {}
    out = {*source.get("inputs", {}), *([copied["table"]] if copied.get("table") else [])}
    return out | {name for m in (source.get("made") or {}).values() for name, _ in m["from"]}


def _in_all(sets: list[set]) -> set:
    return set.intersection(*sets) if sets else set()


def _limits(rows: pl.LazyFrame, columns: list[str]) -> dict[str, tuple]:
    if not columns:
        return {}
    asked = [
        f(pl.col(c)).alias(f"{i}{n}")
        for i, c in enumerate(columns)
        for n, f in (("b", pl.Expr.null_count), ("l", pl.Expr.min), ("h", pl.Expr.max))
    ]
    found = rows.select(asked).collect(engine="streaming").row(0, named=True)
    return {c: (found[f"{i}b"], found[f"{i}l"], found[f"{i}h"]) for i, c in enumerate(columns)}


def _alike_typed(one: pl.Series, other: pl.Series) -> tuple[pl.Series, pl.Series, bool]:
    numbers = one.dtype.is_numeric() and other.dtype.is_numeric()
    kind = pl.Float64 if numbers else pl.String
    return one.cast(kind, strict=False), other.cast(kind, strict=False), numbers


def _in_place(one: pl.Series, other: pl.Series) -> bool:
    one, other, _ = _alike_typed(one, other)
    return len(one) == len(other) and one.eq_missing(other).all()


def _equal(one: pl.Series, other: pl.Series) -> bool:
    """Whether two columns hold the same values. In another order, only broken numbers are sure to be the same: whole
    ones can count the rows of any table."""
    one, other, numbers = _alike_typed(one, other)
    if len(one) != len(other) or one.null_count() != other.null_count() or one.n_unique() < 2:
        return False
    if one.eq_missing(other).all():
        return True
    if not numbers or (one.drop_nulls() % 1 == 0).mean() > 0.5 or one.n_unique() < ENOUGH / 2:
        return False
    return one.sort().eq_missing(other.sort()).all()


def _sentence(column: str, trail: _Trail) -> str:
    steps = [
        p for p in trail.path if p["kind"] == "fix" and p["words"] != f"new column {column} = {trail.made}"
    ]
    what = trail.made or trail.rule
    if trail.files:
        out = f"{column}: {f'{what}. ' if what else ''}From {_said(trail.files, ' files')}"
    else:
        out = f"{column}: {what or 'nobody knows from where'}"
    if steps:
        out += f", after {_said([chr(39) + p['words'] + chr(39) for p in steps], ' fixes')}"
    if trail.unknown:
        out += f". The rest is not known: {_said(trail.unknown, ' reasons')}"
    return out + "."


def answers_of(store: Store, base: str, names: list[str]) -> tuple[dict, dict, dict, dict]:
    """For whoever combines these tables with `base`: per table its columns that hold a target, were made from one, or
    have the name of the one that `base` has, and per table its own targets. What was known before each row is no
    answer. Then what is only known by equal values, which can be chance, so it is a reason to warn and no more: per
    table its columns that a query made with such a column, each with a sentence about the two, or "" for all of them if
    it chose the rows. Last, per table its columns that a query worked out with an answer, each with the dates of that
    table that say when its values were there."""
    all_ = Origins(store)
    if not any(all_.target_of(t) for t in all_.tables):
        return {}, {}, {}, {}
    mine, answers = set(all_.target_of(base)), all_.answers(base)
    if mine:  # also by the name that the target has in its file: the other table may have the same file
        called = {n: c for c, n in tables.names_now(store, base).items()}
        mine |= {called[c] for c in mine if c in called}
    answers |= {(t, m) for t in all_.tables for m in mine} | all_.says_the_same(base)
    out, maybe, own = {}, {}, {}
    for name in names:
        if name == base:  # for its own earlier rows
            out[name] = {
                c
                for c, trail in all_.of(name).items()
                if c in all_.target_of(name) or (trail.reads | trail.computed | trail.told) & answers
            }
            continue
        known, known_as = all_.of(name), answers | all_.answers(name)
        chose = all_.rows_by(name)
        if chose & all_.worked_out_from(base):  # then each row that is there, or is not, tells the target
            out[name] = set(known)
            continue
        out[name] = {
            c
            for c, trail in known.items()
            if c in mine
            or c in all_.target_of(name)
            or (trail.reads | trail.computed | trail.chosen) & known_as
        }
        if not mine:
            continue
        own[name] = {
            c: {d for d, date in known.items() if not trail.misdated(date) & known_as}
            for c, trail in known.items()
            if trail.computed & known_as
        }
        if same := all_.like_the_target(base, chose - known_as, rows=True):
            maybe[name] = {"": _same_said(same)}
            continue
        rows = set().union(*(t.chosen for t in known.values())) - known_as
        told = set().union(*(t.computed for t in known.values())) - known_as
        rows, told = all_.like_the_target(base, rows, rows=True), all_.like_the_target(base, told)
        maybe[name] = {
            c: _same_said(
                {
                    k: v
                    for k, v in (rows | told).items()
                    if k in t.chosen & rows.keys() | t.computed & told.keys()
                }
            )
            for c, t in known.items()
            if c not in out[name] and (t.chosen & rows.keys() or t.computed & told.keys())
        }
    return out, {name: set(all_.target_of(name)) for name in names}, maybe, own


def _same_said(pairs: dict) -> str:
    (table, column), (own_table, own) = min(pairs.items())
    return f"{column} of {table} has the same values as {own} of {own_table}"


def origins(store: Store, table: str) -> dict[str, dict]:
    """In one sentence for each column of a table, where it comes from."""
    return _origins(Origins(store), table)


def _known_as(all_: Origins, table: str, columns: list[str]) -> tuple[set, set]:
    """What counts as the target if a query worked with it, and what does if it chose rows."""
    known, named = all_.of(table), all_.by_name(table)
    if not all_.target_of(table):
        return named, named
    named |= all_.says_the_same(table)
    chosen = set().union(*(known[c].chosen for c in columns if c in known))
    told = set().union(*(known[c].told for c in columns if c in known))
    told = named | all_.like_the_target(table, told - named).keys()
    return told, told | all_.worked_out_from(table) | all_.like_the_target(
        table, chosen - named, rows=True
    ).keys()


def _target_said(read: set[tuple[str, str]]) -> str | None:
    return _said([f"{c} of {t}" for t, c in sorted(read)]) if read else None


def _origins(all_: Origins, table: str) -> dict[str, dict]:
    if table not in all_.tables:
        all_.store.table_entry(table)  # says which tables there are
    answers, mine = all_.answers(table), set(all_.target_of(table))
    beside = all_.beside(table)
    named, chose = _known_as(all_, table, list(all_.of(table)))
    out = {}
    for column, trail in all_.of(table).items():
        if column == "*":
            continue
        now = (
            trail.reads & answers | trail.earlier & beside | trail.told & named
            if column not in mine
            else set()
        )
        read = sorted(now or (trail.earlier & answers if column not in mine else set()))
        out[column] = {
            "sentence": _sentence(column, trail),
            "files": trail.files,
            "path": trail.path,
            "rule": trail.rule,
            "unknown": trail.unknown,
            "reads_target": _target_said(set(read)),
            "only_earlier": bool(read) and not now,
            "rows_chosen_by": _target_said(trail.chosen & chose) if column not in mine else None,
        }
    return out


def for_inputs(
    store: Store, table: str, inputs: list[str]
) -> tuple[dict[str, str], dict[str, str], dict[str, str]]:
    """How the inputs of a model were made before they were in its table, for whoever prepares new rows, warnings
    about those that hold the answer, and those from a table whose rows a target chose, with that target. The fixes of the table itself go along with the model."""
    all_ = Origins(store)
    called = tables.names_now(store, table)
    raw = {called.get(c, c): t for c, t in all_.raw(table).items()}
    answers, beside = all_.answers(table), all_.beside(table)
    named, chose = _known_as(all_, table, inputs)
    in_file = {n: c for c, n in called.items()}
    made = {
        in_file[c]: raw[c].rule
        if raw[c].rule and not any(p["kind"] == "fix" for p in raw[c].path)
        else _sentence(c, raw[c])[len(c) + 2 : -1]
        for c in inputs
        if c in raw and (raw[c].rule or raw[c].made or any(p["kind"] == "fix" for p in raw[c].path))
    }
    now, mine, warnings = all_.of(table), all_.target_of(table), {}
    chosen = {
        c: said
        for c in inputs
        if c in now and c not in mine and (said := _target_said(now[c].chosen & chose))
    }
    for column in inputs:
        if column not in now or column in mine:
            continue
        told = now[column].told & named if column not in chosen else set()
        if read := sorted(now[column].reads & answers | now[column].earlier & beside | told):
            said = _said([f"{c} of {t}" for t, c in read])
            warnings[column] = (
                f"'{column}' was made from the target ({said}), so it can give the answer away. Give it the use Not used, "
                "or make it only from what was known by then."
            )
    return made, warnings, {c: said for c, said in chosen.items() if c not in warnings}


def chosen_by_target(columns: dict[str, str]) -> str:
    """The warning about inputs from a table whose rows a target chose."""
    names, one = _said([f"'{c}'" for c in columns]), len(columns) == 1
    return (
        f"{names} {'comes' if one else 'come'} from a table whose rows were chosen by the target "
        f"({_said(list(columns.values()))}), so {'it' if one else 'they'} can give the answer away, also by a blank. Give "
        f"{'it' if one else 'them'} the use Not used, unless {'it is' if one else 'they are'} known by then."
    )


def with_chosen(store: Store, table: str, inputs: list[str], suspects: list[dict]) -> list[dict]:
    """The inputs of a model that may give the answer away, also those that a query made with the target, or from
    rows that the target chose."""
    if table not in store.manifest()["tables"]:
        return suspects
    all_ = Origins(store)
    now, out = all_.of(table), [*suspects]
    named, chose = _known_as(all_, table, inputs)
    for column in inputs:
        if column not in now or column in {s["column"] for s in suspects}:
            continue
        if said := _target_said(now[column].chosen & chose):
            why = f"It comes from a table whose rows were chosen by the target ({said}), so also a blank can tell the answer."
        elif said := _target_said(now[column].told & named):
            why = f"It comes from a query that used the target ({said})."
        else:
            continue
        out.append({"column": column, "evidence": why})
    return out


def origin(store: Store, table: str, column: str) -> dict:
    """Where a column comes from, and what was made with it: other columns, runs and models."""
    from . import registry, training  # they use this module too

    all_ = Origins(store)
    found = _origins(all_, table)
    if column not in found:
        raise PipelineError(f"{table} has no column named '{column}'.", "column_missing")
    made = [
        {"table": other, "column": name}
        for other in all_.tables
        for name, trail in all_.of(other).items()
        if name != "*" and (table, column) in trail.reads | trail.earlier and (other, name) != (table, column)
    ]
    ours = {(table, column), *((m["table"], m["column"]) for m in made)}
    runs, by_run = [], {}
    tables = store.manifest()["tables"]
    for run in training.list_runs(store):
        spec = run["spec"]
        # A run keeps the names it learned, and a column can have a new one since.
        older = renames.older_names(store, run["table"]) if run["table"] in tables else {}
        learned = spec.get("inputs", spec.get("features", []))
        then = core.names_after(spec.get("steps", []), learned)  # inputs have the names of the file
        inputs = [c for c in learned if (run["table"], older.get(then.get(c, c), then.get(c, c))) in ours]
        target = (run["table"], older.get(spec.get("target"), spec.get("target")))
        if not inputs and target not in ours:
            continue
        graph = networks.reads(spec)["columns"] if spec.get("networks") else set()
        about = {"run": run["id"], "table": run["table"], "label": run.get("label"), "inputs": sorted(inputs)}
        about |= {"target": target in ours, "blocks": sorted(graph & set(inputs))}
        runs.append(about)
        by_run[run["id"]] = about
    models = [
        {"model": m["name"], "version": v["version"], "live": v["production"], "run": v["run"]}
        for m in registry.list_models(store)
        for v in m["versions"]
        if v["run"] in by_run
    ]
    return {"table": table, "column": column, **found[column], "made": made, "runs": runs, "models": models}
