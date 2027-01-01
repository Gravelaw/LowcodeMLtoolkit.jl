"""Ithax-ML: from a data file to an answer or a model, on your own machine.

import lowcodeml as lc

p = lc.create("titanic", task="classification")
p.add("train.csv")
p.roles("train", Survived="target", PassengerId="id")
p.split("train")
run = p.train("lightgbm")
"""

from __future__ import annotations

from importlib.metadata import version
from pathlib import Path
from typing import TYPE_CHECKING, Any

from . import extras, own_code, portable, store_files
from .portable import PipelineError
from .project import Store, check_name
from .words import plural

if TYPE_CHECKING:
    import polars as pl

    from .writer import Report

__version__ = version("ithax-ml")
portable.how_to_install = extras.how_to_install
portable.read_code = own_code.approved  # here, so that it holds in every process that runs a step
__all__ = ["PipelineError", "Project", "create", "databases", "open", "practice"]


class Pipeline:
    """All that leads to a finished table, run again as a whole. See `Project.pipeline`."""

    def __init__(self, store: Any, name: str):
        self.store, self.name = store, name

    def refresh(self, *, large: bool = False, everything: bool = False, anyway: str | None = None) -> dict:
        """Copy the sources again and make the tables behind them again. All are replaced at once, or none. `anyway` is
        your reason for using rows that broke a rule in the last run. `everything` copies all rows, also where only what
        changed is copied otherwise."""
        from . import pipelines

        return pipelines.refresh(self.store, self.name, large=large, everything=everything, anyway=anyway)

    def status(self) -> dict:
        from . import pipelines

        return pipelines.status(self.store, self.name)

    def history(self, limit: int = 50) -> list[dict]:
        from . import pipelines

        return pipelines.history(self.store, self.name, limit)

    def back(self, version: int | None = None) -> dict:
        """Use an earlier version again, without a number the one before."""
        from . import pipelines

        return pipelines.back(self.store, self.name, version)


class Project:
    """Everything the command line and the browser can do, as plain Python calls."""

    def __init__(self, path: str | Path = "."):
        self.store = Store(path)

    def __repr__(self) -> str:
        manifest = self.store.manifest()
        return f"Project({manifest['name']!r}, task={manifest['task']!r}, tables={list(manifest['tables'])})"

    # ---- data

    def look(
        self,
        path: str | Path,
        name: str | None = None,
        *,
        parts: bool | list[str] | None = None,
        as_one: bool = False,
        **options: Any,
    ) -> dict:
        """A file as it would arrive: names, types, the first rows, and questions where something is in doubt, each with
        the setting that answers it. Nothing is added. Takes the options of `add` that say how to read a file. `tables`
        has the names that `add` would give with this `name`, `parts` and `as_one`, and a warning says why it would
        refuse them."""
        from .data import table_meta
        from .look import look

        seen = look(
            path, folder=self.store.path / ".tmp" if (self.store.path / ".tmp").is_dir() else None, **options
        )
        try:
            asked = {"parts": parts, "as_one": as_one, "sheet": options.get("sheet")}
            names, taken = self._names(path, name, **asked), []
        except PipelineError as error:
            if error.code != "exists":
                raise
            names, taken = [], [str(error)]
        for one in names:
            if one in self.store.manifest()["tables"]:
                taken.append(
                    f"Adding it replaces {plural(table_meta(self.store, one)['rows'], 'row')} of '{one}'."
                )
        return {**seen, "tables": names, "warnings": [*seen["warnings"], *taken]}

    def _names(
        self,
        path: str | Path,
        name: str | None = None,
        *,
        parts: bool | list[str] | None = None,
        as_one: bool = False,
        sheet: str | None = None,
    ) -> list[str]:
        """The names of the tables that `add` would make of a file. Refuses what `add` would refuse."""
        from . import parts as several
        from .data import free_name, table_name

        path = Path(path)
        path = path if path.name else path.resolve()  # "." has no name to call a table by
        if parts is not None and not as_one:
            chosen = several.parts_of([path], parts if isinstance(parts, list) else None)
            return several.free_names(self.store, chosen, name)
        if name:
            return [check_name(name, "table name")]
        source = path.name or path.resolve().name
        return [free_name(self.store, table_name(path), source, path, sheet=sheet, together=as_one)]

    def add(
        self,
        path: str | Path | list[str | Path] | Any,
        name: str | None = None,
        *,
        origin: str | None = None,
        parts: bool | list[str] | None = None,
        as_one: bool = False,
        files: str | None = None,
        **options: Any,
    ) -> dict | list[dict]:
        """Import a file. Options: like, sheet, header_row, separator, encoding, sql for a database file, types such as
        {"id": "text", "note": "leave_out"}, and more, see `data.import_table`. Where something is in doubt nothing is
        imported, and the error names the setting that answers it.

        `sheet` is one sheet of a workbook, table of a database or file in a zip. `parts` takes several of them, or all
        with True, each as a table. With `as_one` they become one table, whose column `from_file` (`source_column`) names
        the part of each row; then `path` can also be a folder, or a list of files. `files` is a pattern such as "*.csv"
        for a folder. Parts that differ are refused until differ="keep", or `same` such as {"Quantity": "Qty"}.

        Rows that your script made or fetched go in as they are: a Polars, pandas or Arrow table instead of a path, with
        a name, and `origin` in your words, such as "orders of June, from the shop database". A password does not belong
        there.

        With like="sales", or under the name of a table there is, the file is compared with that table. Values that
        do not fit its types are refused until accept_blanks=["weight"] makes them blank or own_types=["weight"] takes
        the type of the new file. True stands for all columns.

        A table of a database is named by its connection: p.add("shop:public.orders", since={"column": "day",
        "last": 24, "unit": "months"}). Options then: columns (names, or "all"), where, since, large, see
        `remote.copy_table`. `lowcodeml.databases()` lists the connections of this computer.
        """
        from . import parts as several
        from . import places
        from .data import add_rows, import_table

        if isinstance(path, str) and ":" in path:
            from . import remote

            if found := remote.named(path):
                return remote.copy_table(self.store, *found, name, **options)
        paths_ = isinstance(path, (str, Path)) or (
            isinstance(path, list) and all(isinstance(p, (str, Path)) for p in path)
        )
        if not paths_:
            if not name:
                raise PipelineError('Give these rows a name: p.add(rows, "orders").', "usage")
            if parts is not None or as_one or files:
                raise PipelineError("parts, as_one and files are for files.", "usage")
            return add_rows(self.store, path, name, origin=origin, **options)
        if origin is not None:
            raise PipelineError("A file has its own name as origin. Leave out origin.", "usage")
        if not as_one and parts is None:
            if isinstance(path, list):
                raise PipelineError(
                    "Add files one by one, or as_one=True to make one table of them.", "usage"
                )
            return import_table(self.store, path, name, **options)
        paths = [Path(p) for p in path] if isinstance(path, list) else [Path(path)]
        if len(paths) == 1 and paths[0].is_dir():
            paths = several.files_in(paths[0], files)
        first = Path(path[0] if isinstance(path, list) else path)
        named = parts if isinstance(parts, list) else None
        chosen = several.parts_of(paths, named)
        if as_one:
            [name] = self._names(first, name, as_one=True)
            if first.is_dir():
                place = places.of_folder(first, paths, files, named)
            elif named:
                place = places.of_files(self.store, [{"path": p.path, "sheet": p.name} for p in chosen])
            else:
                place = places.of_files(self.store, [{"path": p} for p in paths])
            return several.import_together(
                self.store,
                chosen,
                name,
                source=first.name or first.resolve().name,
                place=place,
                **options,
            )
        return several.import_each(
            self.store, chosen, several.free_names(self.store, chosen, name), **options
        )

    def refresh(self, table: str, **options: Any) -> dict:
        """Read the file or the folder of a table once more. `fresh` says whether anything was new, and `said` what. Then
        the table is replaced, as `add` does under its name. Options: accept_blanks and own_types, as for `add`."""
        from .refresh import refresh

        return refresh(self.store, table, **options)

    def update(self, table: str, **options: Any) -> dict:
        """Copy a table of a database once more, with the rows it has now. Options: large, accept_blanks, own_types."""
        from .remote import update

        return update(self.store, table, **options)

    def keep_updated(self, table: str, name: str | None = None, **settings: Any) -> Pipeline:
        """Make a pipeline that ends in this table. Settings: keep (versions), least (percent of the last rows that have
        to come), expected ("1 day"), once ({table: columns that name a row}), answers (a registered model), and
        changed_only ({table: {"changed": "updated_at", "id": "id"}}) to copy only what changed."""
        from . import pipelines

        pipelines.save(self.store, name or table, table, **settings)
        return Pipeline(self.store, name or table)

    def pipeline(self, name: str) -> Pipeline:
        """A pipeline by its name, or by the table that it ends in."""
        from . import pipelines

        return Pipeline(self.store, pipelines.find(self.store, name))

    def query(self, sql: str, large: bool = False, fresh: bool = False) -> pl.DataFrame:
        """Run SQL (DuckDB) over the tables of this project. After a split the test rows are left out.

        Tables of a connected database can stand beside them as `shop.orders` or `shop.public.orders`. Only the columns
        and rows that the query needs are fetched, and kept for the next question; `fresh` asks the database again. More
        than 10 million rows or 2 GB of one table are refused, unless `large` is set."""
        from .sql import frame

        return frame(self.store, sql, large, fresh)

    def save_query(self, sql: str, name: str, like: str | None = None, **options: Any) -> dict:
        """Keep the result of a query as a table. `like` reuses types, roles and steps of another table.
        Options: accept_blanks and own_types, as for `add`, and large and fresh, as for `query`."""
        from .sql import save_query

        return save_query(self.store, sql, name, like, consent=True, **options)

    def combine(
        self,
        base: str,
        tables: str | list[str],
        save: str | None = None,
        on: Any = None,
        like: str | None = None,
        **options: Any,
    ) -> dict:
        """Add columns of other tables to the rows of `base`. Shows what would match, or keeps it with `save`.

        `on` is a column, a list of columns, or {column of base: column of the other}. Left out, it is suggested.
        Options: keep ("all", "matching"), repeats ("summary", "each"), measures, columns, loose, fill (columns that
        both have, whose blanks are filled), and alike=True for tables of one kind whose columns differ. Tables of different kinds each get their own link; `links`
        sets those one by one, see `combine.check`.

        measures={"hb": ["average", "last", "percentile=90"], "result": ["share=late"]} says how several rows become one;
        order names the date or number that puts them in order. own={"swing": "max(hb) - min(hb)"} adds summaries of your
        own in DuckDB SQL, see `try_summary`. equations={"bmi": "weight / height ** 2"} adds new columns, worked out for
        each row of the result as in `check_formula`. Both are kept with the table, so an update works them out again.

        `same` pairs names that are spelled differently: same={"Acme Ltd.": "Acme Ltd"}, the name in `base` and the one
        in the other table. `suggest_names` finds such pairs, and `unmatched` shows the rows without a match.

        In time: repeats="latest" (the last one known by then), "nearest" or "period", with known_by, dated, until,
        back="8 hours", back_of={column: length}, delay and same_day. With repeats="summary", known_by and dated it
        summarizes only the time before each row, and rows_back=20 puts the last 20 rows before it side by side. on=[] matches
        by time alone.

        `base` itself as the only table gives each row figures from its earlier rows, such as the visits before of the
        same patient: p.combine("visits", "visits", on="patient", known_by="seen", measures={"hb": ["last", "change",
        "average_of"], "seen": ["days_since"]}, average_of=3). Never from itself or a row of the same moment. Earlier values
        of the target need a delay, the time after which they are known.

        `like` takes all settings from a saved combination, for new tables of the same kind: base and tables stand
        for those that it was made from, in the same order. Without `save`, sample chooses the rows of the preview:
        {"rows": 500}, {"rows": 500, "how": "random"} or {"column": "name", "values": ["Ann", "Bo"]}.
        """
        from . import combine

        others = [tables] if isinstance(tables, str) else tables
        if like:
            sample = {k: options.pop(k) for k in ("sample",) if k in options}
            if on is not None or options:
                raise PipelineError(
                    "With like, the settings come from the saved table. Leave out the others."
                )
            recipe = combine.again(self.store, like, base, others)
            return (
                combine.save(self.store, save, **recipe, **sample)
                if save
                else combine.check(self.store, **recipe, **sample)
            )
        for key, text in (("own", "sql"), ("equations", "formula")):
            if isinstance(options.get(key), dict):
                options[key] = [{"name": n, text: t} for n, t in options[key].items()]
        recipe = {"base": base, "tables": others, "on": combine.pairs(on), **options}
        return combine.save(self.store, save, **recipe) if save else combine.check(self.store, **recipe)

    def try_summary(
        self,
        base: str,
        tables: str | list[str] | None,
        sql: str,
        on: Any = None,
        groups: int = 5,
        **options: Any,
    ) -> dict:
        """What a summary of your own gives for a few groups, beside the rows that went in, or `wrong` with what to change:
        p.try_summary("patients", "visits", "max(hb) - min(hb)", on="patient"). Nothing is saved. With several
        `tables`, `of` names the one that is meant. For one table that is summarized, say by what:
        p.try_summary("log", None, "max(speed) - min(speed)", by={"time": "hour"})."""
        from . import combine, grouping, try_summary

        if by := options.pop("by", None):
            recipe = {"how": "groups", "base": base, "by": grouping.written(by), **options}
            return try_summary.check(self.store, sql, groups=groups, **recipe)
        others = [tables] if isinstance(tables, str) else tables or []
        recipe = {"base": base, "tables": others, "on": combine.pairs(on), **options}
        return try_summary.check(self.store, sql, groups=groups, **recipe)

    def unmatched(
        self,
        base: str,
        tables: str | list[str],
        save: str | None = None,
        on: Any = None,
        side: str = "first",
        **options: Any,
    ) -> dict:
        """The rows that `combine` with the same settings finds no match for, of `base` or with side="other" of the
        added table. Shows them, or keeps them as a table with `save`. With several added tables, `of` names one."""
        from . import alone, combine

        others = [tables] if isinstance(tables, str) else tables
        recipe = {"base": base, "tables": others, "on": combine.pairs(on), **options}
        return alone.rows(self.store, side, name=save, **recipe)

    def suggest_names(self, base: str, tables: str | list[str], on: Any = None, **options: Any) -> dict:
        """Names of `base` without a match, each with those of the other table that are nearly the same. Nothing is
        changed. Give the pairs that are right to `combine` as same={"Acme Ltd.": "Acme Ltd"}. Options: spelling
        ("normal" or "loose"), column, of, and those of `combine`."""
        from . import alone, combine

        others = [tables] if isinstance(tables, str) else tables
        return alone.suggest_names(
            self.store, **{"base": base, "tables": others, "on": combine.pairs(on), **options}
        )

    def stack(self, tables: list[str], save: str | None = None, **options: Any) -> dict:
        """Put tables with the same columns under each other. Shows the result, or keeps it with `save`.

        A column with another name in one table gets that of the others with rename={"feb": {"Quantity": "Qty"}}. One
        that is numbers here and text there is read with read={"amount": "number"}, or kept with "text".
        Without `save`, sample chooses the rows of the preview, as for `combine`.
        """
        from . import combine

        recipe = {"how": "rows", "tables": tables, **options}
        return combine.save(self.store, save, **recipe) if save else combine.check(self.store, **recipe)

    def group_by(
        self, table: str, by: Any = None, save: str | None = None, like: str | None = None, **options: Any
    ) -> dict:
        """One row for each group of the rows of `table`. Shows the result, or keeps it with `save`.

        `by` is a column, a list, or {column: how}: p.group_by("log", {"machine": "each", "time": "15 minutes",
        "temperature": [20, 40, 60]}, measures={"speed": ["average", "last"]}). A length of time such as "hour" or
        "2 weeks" makes steps, a list of numbers is limits, and "weekday" or "hour of the day" are those. With more to say, give
        a dictionary, see `grouping.py`: {"way": "width", "size": 10}, {"way": "equal", "parts": 4},
        {"unit": "hour", "empty": True} (steps without rows, too), {"together": {"south": ["a", "b"]}}, {"blanks": False}.

        measures, order, own, equations and sample are those of `combine`. `like` takes everything from a saved summary, for a new table of
        the same kind."""
        from . import combine, grouping

        if like:
            if by is not None or options.keys() - {"sample"}:
                raise PipelineError(
                    "With like, the settings come from the saved table. Leave out the others."
                )
            recipe = combine.again(self.store, like, table, []) | options
        else:
            for key, text in (("own", "sql"), ("equations", "formula")):
                if isinstance(options.get(key), dict):
                    options[key] = [{"name": n, text: t} for n, t in options[key].items()]
            recipe = {"how": "groups", "base": table, "by": grouping.written(by), **options}
        return combine.save(self.store, save, **recipe) if save else combine.check(self.store, **recipe)

    def reshape(self, table: str, save: str | None = None, **options: Any) -> dict:
        """Columns to rows, or back. `p.reshape("t")` lists numbered columns such as visit_1 to visit_40;
        `families=["visit"]` gives each of them a row. `way="columns"` with `names` and `values` makes one column
        per value again, `way="swap"` turns the table on its side and `way="entries"` gives each entry of the lists in the
        column `names` a row. With `save` the result is kept as a table, else five rows of it are shown."""
        from . import reshape

        return (
            reshape.save(self.store, save, table, **options)
            if save
            else reshape.check(self.store, table, **options)
        )

    def types(self, table: str, accept_blanks: bool = False, **types: str) -> dict:
        """The type of each column. With `types`, such as price="amount", change them first."""
        from .data import set_types, table_types

        set_types(self.store, table, types, accept_blanks=accept_blanks)
        return table_types(self.store, table)

    def roles(self, table: str, *, each_id_once: bool | None = None, **roles: str | None) -> dict:
        """Say what columns are for. None takes a role away. With `each_id_once`, every ID of the group column
        counts once in models and scores, however many rows it has."""
        from .data import set_counts_once, set_roles

        set_roles(self.store, table, roles)
        if each_id_once is not None:
            set_counts_once(self.store, table, each_id_once)
        return self.store.table_entry(table)["roles"]

    def count_over(self, table: str, over: str | None) -> dict:
        """Predict a count for each one of a time or size, such as `p.count_over("visits", "days")` where each row covers
        other days. Rows that cover more count more. None goes back to the count itself."""
        from .data import set_counted_over

        return set_counted_over(self.store, table, over)

    def names(
        self, table: str, file: str | Path | None = None, *, keep: Any = None, **columns: dict | None
    ) -> dict:
        """Names for the codes of columns: `names("trial", phase={2: "Phase II", 3: "Phase III"})`, or from a `file`
        with column, code and name, or a data dictionary of REDCap. None takes the names of a column away. Charts and
        tables say the names, and every number stays as it is. Without anything it answers the names that there are.

        The list can hold categories that no row has: a name for such a code adds it, and so does
        `phase={"expected": {5: {"do": "same", "like": 4, "why": "same dose", "by": "Kim"}}}`, which says what new models do
        with it: between, average, refuse or same. `{"complete": True}` calls every other value a mistake. `keep` says
        which names from before stay although the file has others: {"phase": ["2"]}, or True for all."""
        from . import codes

        out = codes.from_file(self.store, table, file, keep=keep) if file else {}
        if columns:
            done = codes.set_names(self.store, table, columns)
            if notes := [*dict.fromkeys([*out.get("notes", ()), *done.get("notes", ())])]:
                out["notes"] = notes
        return out | {"codes": codes.codes_of(self.store, table)}

    def measures(self, table: str, **columns: str | bool | None) -> dict:
        """Say that a column holds something else for each label of another: `measures("lab", value="test")`. Then each
        test is described by itself. False says that it is one measure, None takes the answer back. Without columns it
        answers what was said, and the facts of each measure with the results that were entered twice."""
        from . import measures

        if columns:
            measures.set_measures(self.store, table, columns)
        return measures.facts(self.store, table)

    def related_rows(self, table: str) -> dict:
        """Rows that may belong together, such as several of one customer, as questions to answer before `split`.
        "Yes" is a role, such as `p.roles("visits", customer_id="group")`; "no" is `independent`."""
        from .related import related_rows

        return related_rows(self.store, table)

    def independent(self, table: str, columns: list[str], independent: bool = True) -> list[str]:
        """Say that rows with the same value of these columns, or later ones by them, have nothing to do with each
        other. The question does not come again."""
        from .related import set_independent

        return set_independent(self.store, table, columns, independent=independent)["independent"]

    def steps(self, table: str, steps: list[dict]) -> list[dict]:
        """Set the table steps. Returns the row count before and after each one."""
        from .data import set_steps

        return set_steps(self.store, table, steps)

    def rename(
        self, table: str, names: dict[str, str] | None = None, tidy: bool = False, save: bool = True
    ) -> dict:
        """Give columns new names, such as {"Income": "income"}. `tidy` turns all other names into small letters
        without spaces and signs. Uses, types, rules and later steps follow. The answer names what does not, such as
        saved queries. With save=False nothing changes."""
        from .renames import plan, rename

        return (rename if save else plan)(self.store, table, names, tidy)

    def change(
        self, table: str, base: str, columns: list[str], percent: bool = False, **options: Any
    ) -> dict:
        """How much each of `columns` differs from `base`, such as every later visit from the first one: one new column
        for each, as hb_v2_change, which are ordinary steps. In percent, a base of 0 gives a blank. Options: save=False
        only shows them, many=True allows more than 200."""
        from .from_base import change_columns

        return change_columns(self.store, table, base, columns, percent, **{"save": True, **options})

    def rules(self, table: str, rules: list[dict]) -> list[dict]:
        """Set the rules of a table and return what they find. A rule has one of these: `column` with `min`, `max`,
        `allowed` or `pattern`; `unique` with columns; or a `formula` that must be true, such as "end >= start".
        `when` is a formula for the rows it is about, `level` is "warn" or "stop", and `share` the percentage of
        rows that may break it. The rows stay as they are."""
        from .rules import set_rules

        return set_rules(self.store, table, rules)

    def check(self, table: str, contract: str | Path | None = None, **options: Any) -> dict:
        """How many rows of a table break each of its rules, with the first of them. With `contract`, the first
        argument is a file, which is checked against that data contract; `options` say how to read it."""
        if contract is not None:
            from .check import check_file

            return check_file(table, contract, options)
        from .rules import check_table

        return check_table(self.store, table, **options)

    def save_copy(self, table: str, name: str, *, restore: bool = False) -> dict:
        """Keep a table as it is now under a new name. `restore` takes the steps and changed types off the
        first one, so that it is as it was imported."""
        from .data import save_copy

        return save_copy(self.store, table, name, restore)

    def save_file(self, table: str, name: str) -> dict:
        """Write a table as it is now to a .xlsx, .csv, .parquet or .duckdb file in the exports folder of the project."""
        from .data import save_file

        return save_file(self.store, table, name)

    def suggest_cleaning(self, table: str) -> dict:
        """What may need cleaning, with a ready step for each finding. Nothing is changed."""
        from .clean import suggest

        return suggest(self.store, table)

    def similar_spellings(self, table: str, column: str, **options: Any) -> dict:
        """Values that may be spellings of the same: `alike` (normal, strict, loose), `times` (10). Nothing is changed.
        Pass the pairs of `replace` that are right to a `replace` step."""
        from .similar import similar

        return similar(self.store, table, column, **options)

    def near_records(self, table: str, compare: Any = None, **options: Any) -> dict:
        """Pairs of rows that may be the same person or thing, the most alike first. `compare` are the columns to look
        at, `together` says which rows are compared at all, `id` names each row. Nothing is changed."""
        from .near import near

        return near(self.store, table, compare, **options)

    def same_records(self, table: str, id: str, same: list, different: list = (), **options: Any) -> dict:
        """Keep which rows are the same, as pairs of IDs, such as [["P7", "P31"]]. The table gets a column
        `same_record` with one value for each of them and the use Group. Merge them with a `dedupe` step."""
        from .near import answer

        return answer(self.store, table, id, same, different, **options)

    def split_column(self, table: str, column: str, mark: str | None = None, **options: Any) -> dict:
        """The steps that split a column of text, and how many rows have more or fewer parts. Nothing is changed. At a
        `mark`, by a `pattern` or `at` places counted in letters; `into` is a number of columns or their names. Pass
        `steps` to `p.steps` together with those that should stay."""
        from .texts import split_column

        return split_column(self.store, table, column, mark, **options)

    def overview(self, table: str, understand: str | None = None, where: str | None = None) -> dict:
        """What is in a table: at most eight findings, how sure each one is and where it leads, and the facts of every
        column. `understand` names the column whose links come first. With `where`, such as 'region == "West"', only those
        rows are looked at."""
        from .overview import overview

        return overview(self.store, table, understand, where)

    def overview_since(
        self, table: str, understand: str | None = None, where: str | None = None, against: str | None = None
    ) -> dict | None:
        """Which findings of the overview are new, gone, changed or the same within chance since the overview from
        before the table changed, for example with next month's file. None when there is none from before. `choice` lists
        the earlier ones, and `against` takes one by its `made_of`."""
        from .overview_again import since

        return since(self.store, table, understand, where, against)

    def about(self, table: str, column: str, second: str | None = None, where: str | None = None) -> dict:
        """One column: its blanks, odd values, the five columns that go with it most and its last months. With `second`:
        how strongly the two go together, and whether that may be chance."""
        from .about import about

        return about(self.store, table, column, second, where)

    def stands_out(self, table: str, value: str | None = None, **options: Any) -> dict:
        """What stands out for a number: the group that moved it, its change against an equal earlier time, and its
        largest groups. Without `value` the number of rows. Options: how ("sum" or "mean"), months (1, 3, 6 or 12),
        against ("before" or "year"), where."""
        from .standout import stands_out

        return stands_out(self.store, table, value, **options)

    def blanks(self, table: str) -> dict:
        """Which columns are blank in the same rows, how often, and what goes with it, such as a visit at which
        nothing was measured."""
        from .blanks import patterns

        return patterns(self.store, table)

    def compare_tables(self, table: str, other: str, by: list[str] | None = None) -> dict:
        """What is different in `table` since `other`, such as last month: new, gone and changed columns, and the rows
        that are new, gone or changed when a column names them. `by` says which columns do."""
        from .versus import compare

        return compare(self.store, table, other, by)

    def keep_differences(
        self, table: str, other: str, which: str, name: str, by: list[str] | None = None
    ) -> dict:
        """Keep the rows that are "new", "gone" or "changed" as a table called `name`."""
        from .versus import keep

        return keep(self.store, table, other, which, name, by)

    def may_explore(self, table: str) -> dict:
        """Say that a table may be explored, though it can show test rows of the table that it was made from."""
        from .data import set_fine

        return set_fine(self.store, table)

    def set_aside(
        self,
        table: str,
        finding: str,
        understand: str | None = None,
        aside: bool = True,
        where: str | None = None,
    ) -> dict:
        """Leave a finding, by its id, out of the overview of a table. `aside=False` takes that back."""
        from .overview import set_aside

        return set_aside(self.store, table, finding, understand, aside, where)

    def find_values(self, table: str, values: list) -> dict:
        """Which columns hold any of these values, such as 99, and whether it lies outside all their other values."""
        from .clean import find_values

        return find_values(self.store, table, values)

    def suggest_fills(self, table: str) -> dict:
        """How a model should fill the blanks of each column, and why. Nothing is changed."""
        from .clean import suggest_fills

        return suggest_fills(self.store, table)

    def check_formula(self, table: str, formula: str, *, filters: bool = False) -> dict:
        """What a formula gives: its kind, the columns it reads and a few results, or `wrong` with what to change.
        With `filters` it must be true or false. Nothing is saved."""
        from .formulas import check_formula

        return check_formula(self.store, table, formula, filters)

    def origin(self, table: str, column: str | None = None) -> dict:
        """Where a column comes from, in one sentence: file, fixes, combined tables. With it come the columns made from
        it, and the runs and models that use it. Without a column: the sentence for each column of the table."""
        from . import origin

        return origin.origin(self.store, table, column) if column else origin.origins(self.store, table)

    def preview_step(self, table: str, step: dict, more: list[dict] | None = None) -> dict:
        """What one more table step would change, or a new column with `more` new columns. Nothing is saved."""
        from .clean import preview_step

        return preview_step(self.store, table, step, more=more)

    def prep(self, table: str, prep: dict | str | None) -> dict:
        """Keep preparation settings with a table, for every new run that brings none of its own: "auto",
        settings by name, the name of a saved one, or None for the standard ones."""
        from .data import set_prep

        return set_prep(self.store, table, prep)

    def saved(self, kind: str | None = None, table: str | None = None) -> list[dict]:
        """What you keep for all projects on this computer: "fixes" (with new columns), "preparation", "search" (values
        to try), "block", "report" (a pattern) and "summary" (in SQL, for `own` of `combine`). With a table, `missing` names the columns it lacks."""
        from .reuse import listed

        return listed(kind, self.store, table)

    def save_for_all(self, kind: str, name: str, note: str = "", **what: Any) -> dict:
        """Keep something of this project for all projects. A name that is there gets a new version.

        - `save_for_all("fixes", "bills", table="orders", which=[1, 3])`: all fixes, or those with these numbers
        - `save_for_all("preparation", "customers", table="orders")`: the one of the table, or `prep=...`
        - `save_for_all("search", "wide", model="lightgbm", search={...}, params={...})`
        - `save_for_all("summary", "swing", table="visits", sql="max(hb) - min(hb)")`
        - `save_for_all("report", "monthly")`: headings, texts and questions of the open report, without its numbers

        Use them with `use_fixes`, `prep`, `train(prep="customers@3", search="wide")` or `report().from_saved(name)`."""
        from .reuse import save

        return save(self.store, kind, name, note, **what)

    def match_fixes(self, table: str, name: str) -> dict:
        """The columns that saved fixes need, each with the ones of this table that it could be."""
        from .reuse import matches

        return matches(self.store, table, name)

    def use_fixes(self, table: str, name: str, columns: dict[str, str] | None = None, **options: Any) -> dict:
        """Put a copy of saved fixes behind those of a table. `columns` says what a column is called here:
        `{"Total due": "amount"}`. Options: `save=False` only shows a few rows; `instead=True` replaces the ones that
        came from these saved fixes before."""
        from .reuse import use_fixes

        return use_fixes(self.store, table, name, columns, **options)

    def frame(self, table: str, scope: str = "auto", exact: bool = False) -> pl.DataFrame:
        """The typed table as a polars DataFrame. After a split the test rows are left out.

        All of it can be calculated with, as in the charts and models: decimals are Float64, moments are what the clocks
        in their zone showed, and times of day are hours. With `exact` they keep their own types: pl.Decimal,
        pl.Datetime with a zone and pl.Time."""
        from .data import scoped_scan

        return scoped_scan(self.store, table, scope, exact=exact)[0].collect()

    def save_tables(self, kind: str = "parquet") -> dict:
        """Write every table to a file of its own, in a new folder of the exports: "parquet", "csv" or "duckdb"."""
        from .storage import save_tables

        return save_tables(self.store, kind)

    def storage(self, form: str | None = None, *, convert: bool = False) -> dict:
        """How the project keeps its tables. Choose "duckdb" or "parquet" for what is stored from now on, and with
        `convert` also move the tables that are stored already."""
        from . import storage

        if convert:
            return storage.convert_storage(self.store, form=form)
        return storage.set_storage(self.store, form) if form else storage.storage(self.store)

    def assistants(
        self,
        send: str | None = None,
        never: list[str] | None = None,
        keep_days: int | None = None,
        allow: list[str] | None = None,
        things: list[str] | None = None,
        people: list[str] | None = None,
    ) -> dict:
        """What AI assistants may receive from this project, what they did, and how to connect one. `send` is
        "results" or "rows"; columns in `never` do not exist for them. `allow` names tables that do
        not show how many people are behind them, and whose numbers may be sent. `people` says which columns name
        people, each as "table.column", or "table" if none does; until then no number about an imported table is sent.
        `things` names columns that stand for things, such as shops. Both add to what was said before."""
        from . import assistants

        if any(v is not None for v in (send, never, keep_days, allow, things, people)):
            assistants.choose(self.store, send, never, keep_days, allow, things, people)
        return assistants.overview(self.store, self.store.path)

    def log(self, by: str | None = None) -> list[dict]:
        """The main events of the project, the oldest first. `by="assistant"`: every call that an AI assistant
        made, also those that were refused. `said` tells each one in words, as on the page."""
        from . import assistants, log_words

        if by not in (None, "assistant"):
            raise PipelineError('by must be "assistant", or left out.', "usage")
        return assistants.log(self.store) if by else log_words.log(self.store)

    def delete(self, name: str, *, keep_exports: bool = False, accept_losses: bool = False) -> dict:
        """Delete the whole project for good. `name` is the name of its folder, to say that you mean this one. Files that
        Ithax-ML did not make stay, and the folder with them. While a model of it is live, or something else needs the
        project, that is refused until you `accept_losses`. `keep_exports` leaves the exports folder."""
        from .removal import delete_project

        return delete_project(self.store, name, keep_exports=keep_exports, accept_losses=accept_losses)

    def rename_project(self, name: str, *, accept_losses: bool = False) -> dict:
        """Give the project another name, and its folder too. Everything in it stays, and this object goes on with the
        new folder. While something outside needs the old name, such as a daily update or a live model, that is refused
        until you `accept_losses`."""
        from .renaming import rename_project

        return rename_project(self.store, name, accept_losses=accept_losses)

    def tables(self) -> list[dict]:
        """The tables with their size, what they were made from and what uses them."""
        from .lineage import tables

        return tables(self.store)

    def remove_table(self, table: str, accept_losses: bool = False) -> dict:
        """Take a table out of the project. One that is in use needs `accept_losses`; the error says what uses it. Its
        files stay until `free_space`."""
        from .lineage import remove

        return remove(self.store, table, accept_losses)

    def disk_space(self) -> dict:
        """What the project takes up, and what no table uses any more."""
        from .space import disk_space

        return disk_space(self.store)

    def free_space(self, items: list[str], accept_losses: bool = False) -> dict:
        """Delete items of `disk_space()` for good, by their id."""
        from .space import free_space

        return free_space(self.store, items, accept_losses)

    def profile(self, table: str, **options: Any) -> dict:
        """Describe every column, and warn about columns that give the answer away. Options: columns, scoring_table."""
        from .profile import profile

        return profile(self.store, table, **options)

    # ---- questions

    def summarize(self, table: str, by: str | list[str], **options: Any) -> dict:
        """One row per group, with the number of rows behind each figure. Options: value, how, where, limit."""
        from .explore import summarize

        return summarize(self.store, table, [by] if isinstance(by, str) else by, **options)

    def histogram(self, table: str, column: str, **options: Any) -> dict:
        """How the values of a number are spread. Options: by, bars, where."""
        from .charts import histogram

        return histogram(self.store, table, column, **options)

    def boxes(self, table: str, column: str, by: str | None = None, **options: Any) -> dict:
        """The middle half, the middle value and the unusual values of a number, per group. Options: steps, where."""
        from .charts import boxes

        return boxes(self.store, table, column, by, **options)

    def grouped_bars(self, table: str, by: str, split: str, **options: Any) -> dict:
        """One figure per pair of two labels. Options: how, value, form (beside, stacked, share), where."""
        from .charts import grouped_bars

        return grouped_bars(self.store, table, by, split, **options)

    def averages(self, table: str, value: str, by: str, **options: Any) -> dict:
        """The average of a number per group or period, with its range. Options: shows (range, spread), where."""
        from .charts import averages

        return averages(self.store, table, value, by, **options)

    def density(self, table: str, x: str, y: str, **options: Any) -> dict:
        """How many rows lie where, for two numbers. Options: form (squares, hexagons), where, within."""
        from .charts import density

        return density(self.store, table, x, y, **options)

    def chart(
        self,
        table: str,
        across: str | None = None,
        up: str | None = None,
        colour: str | None = None,
        **more: Any,
    ) -> dict:
        """The chart that fits these columns. Options: summary, kind, also, panels, where, columns, options, notes (see the guide)."""
        from .chartmaker import chart, with_unused

        return with_unused(chart(self.store, table, across, up, colour, **more))

    def add_borders(self, file: str | Path, name: str | None = None) -> dict:
        """Keep a GeoJSON file with borders in the project, for charts of the kind map."""
        from .borders import add_borders

        return add_borders(self.store, file, name)

    def borders(self) -> list[dict]:
        """The borders in this project, with the columns of names in each."""
        from .borders import borders

        return borders(self.store)

    def remove_borders(self, name: str) -> dict:
        from .borders import remove_borders

        return remove_borders(self.store, name)

    def find_kind(self, text: str) -> list[dict]:
        """Kinds of chart by their name here, in Plotly, in Seaborn or in Altair."""
        from .chartkinds import find_kind

        return find_kind(text)

    def saved_charts(self) -> list[dict]:
        """The charts saved in the project."""
        from .chartmaker import saved_charts

        return saved_charts(self.store)["charts"]

    def save_chart(self, name: str, chart: dict) -> dict:
        """Save what `chart()` returned under a name. Its settings are saved, not its numbers."""
        from .chartmaker import save_chart

        return save_chart(self.store, name, chart["table"], chart["settings"])

    def open_chart(self, name: str) -> dict:
        """A saved chart, drawn from its table as it is now."""
        from .chartmaker import open_chart, with_unused

        return with_unused(open_chart(self.store, name))

    def delete_chart(self, name: str) -> dict:
        """Delete a saved chart. The tables stay as they are."""
        from .chartmaker import delete_chart

        return delete_chart(self.store, name)

    def dashboards(self) -> list[dict]:
        """The dashboards of the project."""
        from .dashboards import dashboards

        return dashboards(self.store)

    def dashboard(self, name: str, filters: list[dict] | None = None) -> dict:
        """All charts of a dashboard, from the tables as they are now. `filters`, such as {"column": "city",
        "values": ["Rome"]} or {"column": "age", "from": 18, "to": 65}, replace the saved ones for this once."""
        from .dashboards import dashboard

        return dashboard(self.store, name, filters)

    def save_dashboard(
        self, name: str, charts: list[dict] | None = None, filters: list[dict] | None = None
    ) -> dict:
        """Make a dashboard, or change it. `charts` are what `chart()` or `one_number()` returned, in their order; add
        "width": "full" for a wide one. What is left out stays as it is."""
        from .dashboards import save_dashboard

        keys = ("id", "table", "settings", "width")
        chosen = None if charts is None else [{k: c[k] for k in keys if k in c} for c in charts]
        return save_dashboard(self.store, name, chosen, filters)

    def add_to_dashboard(self, name: str, chart: dict, *, width: str = "half") -> dict:
        """Put a chart at the end of a dashboard. A name that is new makes a new dashboard."""
        from .dashboards import add_to_dashboard

        return add_to_dashboard(self.store, name, chart["table"], chart["settings"], width=width)

    def one_number(
        self, table: str, up: str | None = None, summary: str | None = None, **options: Any
    ) -> dict:
        """One figure for a dashboard. With `across="ordered:month"` the last complete month beside the one before.
        Without `up` rows are counted. Options: across, where."""
        from .dashboards import one_number

        return one_number(self.store, table, up, summary, **options)

    def delete_dashboard(self, name: str) -> dict:
        """Delete a dashboard. Its charts stay saved."""
        from .dashboards import delete_dashboard

        return delete_dashboard(self.store, name)

    def explain_change(
        self, table: str, value: str, before: str, after: str, segments: list[str], **options
    ) -> dict:
        """Why an average or total changed between two sets of rows, given as filters. Options: how, where, family."""
        from .explore import explain_change

        return explain_change(self.store, table, value, before, after, segments, **options)

    def clustermap(self, table: str, columns: list[str] | None = None, **options: Any) -> dict:
        """Which columns move together, or with `by`, how groups differ. Options: by, method, where."""
        from .cluster import clustermap

        return clustermap(self.store, table, columns, **options)

    def last_periods(self, table: str, date_column: str | None = None) -> dict:
        """Ready-made before and after filters for the last two full months."""
        from .explore import last_periods

        return last_periods(self.store, table, date_column)

    def describe_groups(
        self, table: str, columns: list[str] | None = None, group: str | None = None, **options: Any
    ) -> dict:
        """The first table of a study: one row per column, one figure per group. Options: figures ("median", "mean"
        or "both"), difference, p_values, one_row, visit_column, visit, where, family."""
        from .describe import describe_groups

        return describe_groups(self.store, table, columns, group, **options)

    def compare_groups(self, table: str, value: str, group: str, **options: Any) -> dict:
        """Whether a number differs between groups. Options: groups, pair, method, permutation, one_row,
        smallest_effect, where, family."""
        from .stats import compare_groups

        return compare_groups(self.store, table, value, group, **options)

    def compare_visits(
        self, table: str, outcome: str, patient: str, arm: str, visit: str, **options: Any
    ) -> dict:
        """Do two arms differ at each of several visits? A mixed model for one row per patient and visit. Options:
        main_visit, reference, baseline, factors, where, family."""
        from .visits import compare_visits

        return compare_visits(self.store, table, outcome, patient, arm, visit, **options)

    def compare_ab(self, table: str, version: str, outcome: str, **options: Any) -> dict:
        """An A/B test: which of two versions does better in a number or an answer? It first looks at the shares of the
        visitors and at the planned number. Options: control, versions, label, planned (per version), control_share,
        smallest_effect, chances, where, family."""
        from .ab_tests import compare_ab

        return compare_ab(self.store, table, version, outcome, **options)

    @staticmethod
    def plan_rows(kind: str = "average", **options: Any) -> dict:
        """How many rows per group does a test need (`smallest`), or what can so many show (`rows`)? `kind` is average
        (with `spread`), share or time (with `base`). Other options: power and alpha."""
        from .plans import plan_rows

        return plan_rows(kind=kind, **options)

    def compare_shares(self, table: str, outcome: str, **options: Any) -> dict:
        """How large is a share, and is it different? With `expected` (0.3 for 30%) it is compared with that share, and
        with `person` and `moment` the answers of the same people at two or more moments are compared. Options: label,
        expected, person, moment, moments, where, family."""
        from .share_tests import compare_shares

        return compare_shares(self.store, table, outcome, **options)

    def compare_steps(self, table: str, outcome: str, steps: str, **options: Any) -> dict:
        """Does the outcome rise or fall with the steps of a column, such as doses? A number is compared by ranks
        (Jonckheere-Terpstra), and an answer such as yes by its share (Cochran-Armitage). Options: label, order (the steps,
        the lowest first, needed for words), where, family."""
        from .trends import compare_steps

        return compare_steps(self.store, table, outcome, steps, **options)

    def survey_estimates(self, table: str, outcome: str, **options: Any) -> dict:
        """What a sample says about everybody it stands for: an average, or the share of an answer. Options: weight (how
        many each row stands for), layers and units (how the sample was drawn), label, by (groups to compare) or factors (a
        regression), references, join_single, where, family."""
        from .surveys import survey_estimates

        return survey_estimates(self.store, table, outcome, **options)

    def check_agreement(self, table: str, columns: list[str], **options: Any) -> dict:
        """Do raters or instruments, one column each, agree? Labels get kappa (Cohen for two, Fleiss for more) and two
        columns of numbers the limits of Bland and Altman. Options: kind ("labels" or "numbers"), weights ("linear" or
        "squared", for labels in an order), order (the lowest first), where, family."""
        from .agreement import check_agreement

        return check_agreement(self.store, table, columns, **options)

    def time_trend(self, table: str, value: str, time: str, **options: Any) -> dict:
        """Does a number rise or fall over time, more than chance gives (Mann-Kendall, with Sen's slope)? Options: every,
        combine, gaps, group and series, as in time_pattern, where, family."""
        from .over_time import time_trend

        return time_trend(self.store, table, value, time, **options)

    def relate(self, table: str, first: str, second: str, **options: Any) -> dict:
        """Test two columns together: a correlation for numbers, a chi-squared test for labels. Options: method and
        factors (held equal) for numbers, exact or within (layers, such as sites) for labels, where, family."""
        from . import codes, stats

        schema = self.frame(table).schema
        numbers = [schema[c].is_numeric() for c in (first, second) if c in schema]
        both = numbers == [True, True] and not codes.only_labels(self.store, table, [first, second])
        wrong = [k for k in (["exact", "within"] if both else ["method", "factors"]) if options.pop(k, None)]
        if wrong and both:
            text = f"The {'exact test is' if wrong[0] == 'exact' else 'layers are'} for labels, and these are two numbers. Leave it out, or set their type to category."
            raise PipelineError(text)
        if wrong:
            text = "A correlation needs two numbers. To hold columns equal for labels, use a regression."
            raise PipelineError(text)
        test = stats.relate_numbers if both else stats.relate_categories
        return test(self.store, table, first, second, **options)

    def regression(self, table: str, outcome: str, factors: list[str], **options: Any) -> dict:
        """What goes with an outcome, the other factors held equal? Options: cluster, references, products, averages,
        weights, where, family, and model: "poisson" or "negative_binomial" for counts (exposure: what a count is out of),
        "ordered" for 3 to 10 steps (order: the lowest first), "huber" to let far rows count less. alike=True lets the
        rows of a cluster resemble each other in the calculation (GEE)."""
        from .stats import regression

        return regression(self.store, table, outcome, factors, **options)

    def watched(self, table: str, start: str, end: str, until: str | None = None, **options: Any) -> dict:
        """How long each row was watched and whether it had happened by then, from dates. `end` is blank where it has
        not happened yet, and `until` says until when you know about those rows: a date, or the column with the day each
        was last seen. Options: unit (days, hours, months, years), entry, from_start, visits, save."""
        from .watched import watched

        return watched(self.store, table, start, end, until, **options)

    def survival_curves(self, table: str, time: str, event: str, **options: Any) -> dict:
        """How long until it happens: curves with ranges, and a test with `group`. `time` is how long each row was
        watched, `event` whether it had happened. Options: happened, group, groups, within, at, entry, after,
        where."""
        from .survival import survival_curves

        return survival_curves(self.store, table, time, event, **options)

    def survival_table(self, table: str, time: str, event: str, group: str, **options: Any) -> dict:
        """The table that papers show: a row per group with events, time watched, half by, the share by up to three
        `moments`, and hazard ratios, alone and with the columns of `adjust` held equal. Options: happened, groups,
        within, entry, ended_by, where."""
        from .survival import survival_table

        return survival_table(self.store, table, time, event, group, **options)

    def survival_factors(self, table: str, time: str, event: str, factors: list[str], **options: Any) -> dict:
        """Hazard ratios from a Cox model: how much sooner it happens with each factor, the others held equal.
        Options: happened, within, references, entry, where."""
        from .survival import survival_factors

        return survival_factors(self.store, table, time, event, factors, **options)

    def time_pattern(self, table: str, value: str, time: str, **options: Any) -> dict:
        """Trend, season and autocorrelation. Options: group, series, every, combine, gaps, where."""
        from .forecasting import time_pattern

        return time_pattern(self.store, table, value, time, **options)

    def find_groups(self, table: str, groups: int | None = None, **options: Any) -> dict:
        """Put similar rows together. Options: method, metric, features, prep, seed. The result scores like a run."""
        from .patterns import find_groups

        return find_groups(self.store, table, groups, **options)

    def name_groups(
        self, run: Any, names: dict | None = None, notes: dict | None = None, **options: Any
    ) -> dict:
        """Name the groups of a run, such as {2: "big spenders"}. An empty name takes it away. `offered=True` takes the
        names of the groups found before that these resemble."""
        from .patterns import name_groups

        return name_groups(self.store, _run_id(run), names, notes, **options)

    def find_unusual(self, table: str, share: float | None = None, **options: Any) -> dict:
        """Flag the most unusual rows, with reasons. `handle="20/1000"` says how many you can check, `known="fraud=1"`
        checks the result against known cases. Options: rest_checked, method, params, features, prep, seed."""
        from .patterns import find_unusual

        return find_unusual(self.store, table, share, **options)

    def compare_unusual(self, *runs: Any) -> dict:
        """Two or three searches for unusual rows side by side: what they agree on, and each row's place in all."""
        from .patterns import compare_unusual

        return compare_unusual(self.store, [_run_id(r) for r in runs])

    def save_result(self, run: dict | str | int, name: str) -> dict:
        """Keep the rows with their group or score as a new table."""
        from .patterns import save_result

        return save_result(self.store, _run_id(run), name)

    def make_list(self, run: dict | str | int, rows: int | None = None, **options: Any) -> dict:
        """A file with flagged rows and random others, for a person to write a verdict on. Options: others, seed, file, and
        kind: xlsx for Excel, the usual one, or csv for other programs."""
        from .checklist import make_list

        return make_list(self.store, _run_id(run), rows, **options)

    def lists(self, run: dict | str | int | None = None) -> list[dict]:
        """The lists that were made to be checked, and what was found on them."""
        from .checklist import lists

        return lists(self.store, None if run is None else _run_id(run))

    def read_list(self, number: str | int, path: str | Path, name: str | None = None, **options: Any) -> dict:
        """Take a checked list back: what was found, and a new table with the verdict as target. Options: judge, options."""
        from .checklist import read_list

        return read_list(self.store, number, str(path), name, **options)

    def test_log(self, family: str | None = None) -> list[dict]:
        """Every test so far, with p-values that allow for how many there were. `family` names one question."""
        from .testlog import test_log

        return test_log(self.store, family)

    def test_again(self, number: int) -> dict:
        """Do a test of the log again with the same settings. `earlier` in the answer compares the two."""
        from .testlog import test_again

        return test_again(self.store, number)

    def test_questions(self) -> list[dict]:
        """The questions that tests were given with `family`, and how the p-values of each are adjusted."""
        from .testlog import test_questions

        return test_questions(self.store)

    def set_question(self, name: str, closed: bool | None = None, adjustment: str | None = None) -> dict:
        """Close the list of tests of a question, or open it again. A closed list may have adjustment="fdr", the
        false discovery rate, instead of "holm"."""
        from .testlog import set_question

        return set_question(self.store, name, closed, adjustment)

    # ---- models

    def split(self, table: str, strategy: str | None = None, **options: Any) -> dict:
        """Set test rows aside. Forecasting projects: horizon, every, combine, gaps, season,
        step, delay, level, and events with before_events and after_events. `events` are holidays and other special days:
        {"2024-12-25": "Christmas"}, pairs, or lines of text. `levels`, such as ["region", "shop"], also shows totals by
        these columns and of all series. `keep` names another table with the same rows, such as an older version of the
        file, whose test rows are the test rows here too."""
        from .training import make_split

        return make_split(self.store, table, strategy, **options)

    def accept_rows(self, table: str, reason: str) -> dict:
        """Let models learn from a table although a pipeline did not find all of its old test rows again. `reason` says why
        that is all right, and is kept in the log of the project."""
        from .locked import accept

        return accept(self.store, table, reason)

    def preview_prep(self, model: str, prep: dict | str | None = "auto", **options: Any) -> dict:
        """What preparation settings would do to each column. Nothing is trained or stored."""
        from .features import preview

        return preview(self.store, model, prep, **options)

    def prepared(self, run: dict | str | int, member: str | None = None) -> pl.DataFrame:
        """The rows as the model got them, after the preparation: row number, fold, target and all columns. Never test
        rows. `member` names one model of a stack. Own folds from this table give scores that are too good."""
        from .prepared import prepared_table

        return prepared_table(self.store, _run_id(run), member)[0]

    def save_prepared(self, run: dict | str | int, out: str | Path, member: str | None = None) -> dict:
        """The same as a .csv or .parquet file."""
        from .prepared import save_prepared

        return save_prepared(self.store, _run_id(run), out, member)

    def suggest_prep(self) -> list[dict]:
        """What the usual preparation would miss: cells with several answers, and the parts of dates. Each one says
        which settings of `prep` help."""
        from .features import suggest

        return suggest(self.store)["suggested"]

    def outcomes(self, table: str, names: dict[str, str | None] | None = None) -> dict:
        """The outcomes of a table with their rows, and which ones may be the same. `names` renames or joins them before
        the split: {"OSLO": "Oslo", "?": None}. None treats one as unknown; {} takes all new names back."""
        from .outcomes import look, rename

        return look(self.store, table) if names is None else rename(self.store, table, names)

    def look_at_target(self, split: str | None = None) -> dict:
        """The target of the training rows as it is and on other scales, and whether one of them may help."""
        from .target import look

        return look(self.store, split)

    def train(self, model: str | None = None, *, from_trial: Any = None, **options: Any) -> dict:
        """Train on the folds and score on validation rows. `from_trial=(12, 7)` trains trial 7 of run 12 as a model of
        its own, with everything else as it was there. Options: params, grid, prep, features, metric, log_target, target_scale,
        threshold, handle, calibrate, learn_weight, smote, directions, seeds, range, seed, label, and for survival projects `at` (the time that chances are about) and `within`."""
        from .training import train

        return train(self.store, model, from_trial=from_trial, **options)

    def tune(
        self,
        model: str | None = None,
        grid: dict[str, list] | None = None,
        *,
        continue_from: Any = None,
        trials: int | None = None,
        minutes: float | None = None,
        trial_seconds: float | None = None,
        no_better: int | None = None,
        together: int | None = None,
        prefer: str | None = None,
        start_from: dict | str | int | None = None,
        space: dict[str, Any] | None = None,
        models: list[str] | None = None,
        stack: bool = False,
        **options: Any,
    ) -> dict:
        """Find good settings. With `grid`, try every combination of the values in it.

        Without a grid, a search picks the values and learns from each trial. `trials` and `minutes` limit it, and
        a trial whose folds together take longer than `trial_seconds` is stopped. After `minutes` the model is ready;
        only the first trial and the last training are never cut short. `no_better=30` ends the search after 30 trials
        without a better one. `start_from=12` tries the best settings of run 12 first, which can be about another table.
        `space` says which settings to try, as in `{"num_leaves": {"from": 8, "to": 128}, "prep.groups": [0, 4]}`.
        The model "auto" searches over several kinds of models: those in `models`, or all that suit the table.
        `stack` also tries the best ones together. With one kind of model `together=5` also tries its five best trials
        together, each with a learned share. `prefer="fast"` takes the fastest trial that is about as good as the best
        one: within one standard error of it, in less than half the time. `usual_space` shows where each setting is looked for.

        `continue_from=12` goes on with the search of run 12, or with one that was cut off, by the name of its file in
        the folder `searches`. Then `trials` and `minutes` say how much more, and `space` may try other values.
        """
        from .training import train

        wanted = {
            "trials": trials,
            "minutes": minutes,
            "trial_seconds": trial_seconds,
            "no_better": no_better,
            "start_from": None if start_from is None else _run_id(start_from),
            "space": space,
            "models": models,
            "stack": stack or None,
            "together": together,
            "prefer": prefer,
        }
        wanted = {k: v for k, v in wanted.items() if v is not None}
        if continue_from is not None:
            return train(
                self.store, model, grid=grid, search=wanted, continue_from=_run_id(continue_from), **options
            )
        model = model or "auto"
        if grid is None:
            return train(self.store, model, search=wanted, **options)
        if wanted:
            raise PipelineError(
                f"A grid tries every combination, so {', '.join(wanted)} does not apply.", "usage"
            )
        return train(self.store, model, grid=grid, **options)

    def networks(self) -> dict:
        """The networks of this project, ready-made ones to start from, and the blocks there are."""
        from .networks import options

        return options(self.store)

    def network(self, name: str) -> dict:
        """The drawing of a saved network, as name or name@version, or of a ready-made one, such as "simple"."""
        from .networks import TEMPLATES, get_network, list_networks, template

        if name in TEMPLATES and name not in {n["name"] for n in list_networks(self.store)}:
            return template(name)
        return get_network(self.store, name)["graph"]

    def save_network(self, name: str, graph: dict, note: str = "") -> dict:
        """Keep a network: `{"nodes": [{"id": "dense_1", "kind": "dense", "settings": {"units": 64}}, …],
        "edges": [["input_1", "dense_1"], …]}`. Saving again makes the next version. Train it with
        `train("custom_network", params={"network": name})`."""
        from .networks import save_network

        return save_network(self.store, name, graph, note)

    def check_network(self, network: str | dict, **options: Any) -> dict:
        """The size of every layer and what to change before training. Nothing is trained."""
        from .networks import check_network

        which = {"network": network} if isinstance(network, str) else {"graph": network}
        return check_network(self.store, **which, **options)

    def network_code(self, network: str | dict) -> str:
        """A network as PyTorch code."""
        from .networks import network_code

        which = {"network": network} if isinstance(network, str) else {"graph": network}
        return network_code(self.store, **which)

    def usual_space(self, model: str) -> dict:
        """The settings that a search tries for a model, and between which values. They follow the size of the table."""
        from .training import get_split, table_of
        from .tuning import ANY, spaces_shown

        manifest = self.store.manifest()
        table = table_of(self.store, get_split(self.store)) if manifest.get("active_split") else ANY
        return spaces_shown(manifest["task"], table).get(model, {})

    def metrics(self) -> dict:
        """Your own scores, by name."""
        from .scores import own_metrics

        return own_metrics(self.store)

    def add_metric(self, name: str, *, allow_code: bool = False, **definition: Any) -> dict:
        """Make a score to choose and compare models by, and work it out for the runs there are.

        Give one of: `costs`, such as {"missed": 5, "false_alarm": 1}; `formula`, such as
        "mean(abs(actual - predicted))"; `function`, the name of a function in the project's metrics.py. With
        the last two, `better` is "lower" or "higher". `uses="chances"` gives a function chances instead of
        answers. `allow_code` says that you have read metrics.py and let it run on this computer.
        """
        from .scores import add_metric, metric_code

        allow = metric_code(self.store)["sha256"] if allow_code else None
        return add_metric(self.store, name, allow=allow, **definition)

    def allow_code(self, file: str = "steps.py") -> dict:
        """Let your own Python file run on this computer: steps.py or metrics.py. Read it first. A change to the
        file asks again."""
        from .own_code import allow_file, show_file

        return allow_file(self.store, file, show_file(self.store, file)["sha256"])

    def remove_metric(self, name: str) -> dict:
        """Take a score of your own off the list. Runs scored with it keep their numbers."""
        from .scores import remove_metric

        return remove_metric(self.store, name)

    def runs(
        self, words: str = "", *, tag: str | None = None, favourites: bool = False, hidden: bool = True
    ) -> list[dict]:
        """All training runs, or those with these `words` in their name, tags or note, with a `tag`, or with a star.
        `hidden=False` leaves out the ones that were put out of sight."""
        from .notes import choose
        from .training import list_runs

        return choose(list_runs(self.store), words=words, tag=tag, favourites=favourites, hidden=hidden)

    def note(
        self,
        run: dict | str | int,
        note: str | None = None,
        *,
        name: str | None = None,
        tags: list[str] | None = None,
        favourite: bool | None = None,
        hidden: bool | None = None,
    ) -> dict:
        """Write something about a run, or read what is written when you give nothing else. What you leave out stays;
        an empty text or list removes it. `name` takes the place of the label. The run itself never changes.

        p.note(3, "Without the postcode.", tags=["idea"], favourite=True)"""
        from .notes import write

        new = {"note": note, "name": name, "tags": tags, "favourite": favourite, "hidden": hidden}
        return write(self.store, _run_id(run), new)

    def beside(self, run: dict | str | int, metric: str | None = None) -> dict:
        """How a run does against those it was trained beside, see `beside` of `train`."""
        from .beside import show

        return show(self.store, _run_id(run), metric)

    def compare(
        self, *runs: dict | str | int, metric: str | None = None, matters: float | None = None
    ) -> dict:
        """Compare runs fold by fold: the difference, its range, and whether it could be chance. With several runs,
        "clear" counts how many there are. `matters`: the smallest difference that is worth something."""
        from .training import compare

        return compare(self.store, [_run_id(r) for r in runs], metric, matters)

    def side_by_side(
        self, first: dict | str | int, second: dict | str | int | None = None, metric: str | None = None
    ) -> dict:
        """Two runs in detail: what was set otherwise, the scores in each fold, and on how many validation rows both,
        one or none was right. Without a `second` run, the best other one on the same rows."""
        from .side_by_side import side_by_side

        return side_by_side(self.store, _run_id(first), None if second is None else _run_id(second), metric)

    def weak_spots(
        self,
        run: dict | str | int,
        smallest: int = 50,
        columns: list[str] | None = None,
        seed: int = 42,
        again: bool = False,
    ) -> dict:
        """The groups of rows for which the answers of a run could be put right, at most five. Finding none does not
        mean that there is none. The result is kept, and worked out anew only with other settings or `again`."""
        from .weak import weak_spots

        return weak_spots(self.store, _run_id(run), smallest, columns, seed, again)

    def try_known_step(self, run: dict | str | int, column: str) -> dict:
        """How well the rule for categories without training rows does: steps of `column` that are known are left out one
        after the other, and the run is trained again without them. Beside it stand the average effect and the run itself.
        Test rows are never used, and nothing changes."""
        from .not_in_data import try_known

        return try_known(self.store, _run_id(run), column)

    def more_rows(self, run: dict | str | int, seed: int = 42, again: bool = False) -> dict:
        """Would more rows help? The run learns again from an eighth, a quarter and half of its rows, and `sentence`
        says what the last doubling brought. The test rows stay locked. The result is kept."""
        from .more_rows import more_rows

        return more_rows(self.store, _run_id(run), seed, again)

    def answer_rules(self, table: str, rules: list[dict]) -> dict:
        """Set the rules that answers must meet, for all runs of a table. A rule says which rows it is about with
        `when`, a formula such as "age < 18"; what they must get, `answer` for an outcome, `min` and `max` for a
        number; and `share`, the percentage of these rows that must meet it (100 without it)."""
        from .answer_rules import set_rules

        return set_rules(self.store, table, rules)

    def check_answers(self, run: dict | str | int, rules: list[dict] | None = None) -> dict:
        """Whether the answers of a run for left-out rows meet the rules of its table, or the ones given here."""
        from .answer_rules import check

        return check(self.store, _run_id(run), rules)

    def slices(self, run: dict | str | int, column: str) -> dict:
        """The scores for each value of a column, and a 95% range of the run's own score."""
        from .training import slices

        return slices(self.store, _run_id(run), column)

    def explain_row(self, run: dict | str | int, **which: Any) -> dict:
        """Why one row got its prediction (SHAP). Name the row with `id` or `row`; `table` for new rows.

        Here and below, `run` can also be a registered model, such as "churn@2".
        """
        from .insight import explain_row

        return explain_row(self.store, _run_id(run), **which)

    def try_row(self, run: dict | str | int, values: dict[str, Any] | None = None, **which: Any) -> dict:
        """What a model says about a row with other values, beside its first answer.

        The start is a typical row, or one it learned from by `id` or `row`. None is a blank. Nothing is kept.

        p.try_row(3, {"calls": 5}, id=12)["said"]  # 'Chance of "yes": was 63%, now 41%.'
        """
        from .tryrow import try_row

        return try_row(self.store, _run_id(run), values, **which)

    def backtest(self, run: dict | str | int, series: str | None = None) -> dict:
        """What a forecasting run said for each window of one series, beside what really happened."""
        from .forecasting import backtest_view

        return backtest_view(self.store, _run_id(run), series)

    def forecast(
        self, run: dict | str | int, source: str | Path, plan: dict[str, Any] | None = None
    ) -> pl.DataFrame:
        """The next periods after the end of a table or file, with a range around each value.

        Columns known in advance need rows for these periods, with a blank target. `plan` tries another value for all of
        them, such as {"promo": 1}."""
        import tempfile

        import polars as pl

        with tempfile.TemporaryDirectory(prefix="lowcodeml-") as folder:
            out = Path(folder) / "forecast.parquet"
            self.predict(run, source, out, plan=plan)
            return pl.read_parquet(out)

    def keep_forecast(self, run: dict | str | int, source: str | Path) -> dict:
        """Make a forecast and keep it, so that it can be corrected by hand and later compared with what happened. `run` is
        a run, or a registered model such as "demand@1"."""
        from . import corrections

        model = run if isinstance(run, str) and not run.isdigit() else None
        return corrections.keep(self.store, str(source), run=None if model else _run_id(run), model=model)

    def kept_forecasts(self, run: str | None = None, model: str | None = None) -> dict:
        """The kept forecasts, and how their corrections did."""
        from . import corrections

        return corrections.kept(self.store, run, model)

    def kept_forecast(self, forecast: dict | str | int, series: str | None = None) -> dict:
        """One kept forecast: the periods of a series with your numbers, and both errors where it is known what happened."""
        from . import corrections

        return corrections.view(self.store, _kept_id(forecast), series)

    def correct_forecast(
        self, forecast: dict | str | int, changes: list[dict] | str | Path, by: str, reason: str = ""
    ) -> dict:
        """Put your numbers beside a kept forecast, which itself never changes: [{"time": "2024-05-01", "series": "Oslo",
        "value": 120, "reason": "a fair"}]. None takes one back. Or name the file of `write_forecast`, filled in."""
        from . import corrections

        if isinstance(changes, str | Path):
            return corrections.read(self.store, _kept_id(forecast), str(changes), by, reason)
        return corrections.correct(self.store, _kept_id(forecast), changes, by, reason)

    def write_forecast(self, forecast: dict | str | int, out: str | Path | None = None) -> dict:
        """Write a kept forecast as a CSV file with a column for your numbers."""
        from . import corrections

        return corrections.write(self.store, _kept_id(forecast), out)

    def compare_forecast(self, forecast: dict | str | int, source: str | Path) -> dict:
        """Compare a kept forecast and its corrections with a table or file that holds what happened."""
        from . import corrections

        return corrections.compare(self.store, _kept_id(forecast), str(source))

    def delete_forecast(self, forecast: dict | str | int) -> dict:
        """Delete a kept forecast and its corrections."""
        from . import corrections

        return corrections.delete(self.store, _kept_id(forecast))

    def explain_rows(self, run: dict | str | int, **options: Any) -> dict:
        """SHAP values of many rows, summarized. Options: table, outcome, rows."""
        from .insight import explain_rows

        return explain_rows(self.store, _run_id(run), **options)

    def shap_values(self, run: dict | str | int, **options: Any) -> pl.DataFrame:
        """SHAP values as a table, one column per input. Options: table, outcome, rows."""
        from .insight import shap_values

        return shap_values(self.store, _run_id(run), **options)

    def importance(self, run: dict | str | int) -> dict:
        """What the model relies on: shuffling, average push and gain side by side."""
        from .insight import importance

        return importance(self.store, _run_id(run))

    def limit(
        self, run: dict | str | int, handle: float | str | None = None, threshold: float | None = None
    ) -> dict:
        """How many rows would get yes, and how many of them rightly, when you can handle so many: "20/1000" or 0.02.
        Counted on validation rows. Train with `handle` to use the limit."""
        from .rare import limit

        return limit(self.store, _run_id(run), handle, threshold)

    def largest_errors(self, run: dict | str | int, limit: int = 10) -> list[dict]:
        """The validation rows the run got most wrong, with what the model read there."""
        from .insight import largest_errors

        return largest_errors(self.store, _run_id(run), limit)

    def curves(self, run: dict | str | int, outcome: str | None = None) -> dict:
        """The whole model as pictures, for a run trained with `curves="yes"`: what each value of each column adds to
        the answer, on the scale on which the parts add up. `pairs` has what two columns add only together."""
        from .insight import curves

        return curves(self.store, _run_id(run), outcome=outcome)

    def partial_dependence(self, run: dict | str | int, column: str, **options: Any) -> dict:
        """The average prediction as one column changes and the others stay the same."""
        from .insight import partial_dependence

        return partial_dependence(self.store, _run_id(run), column, **options)

    def out_of_fold(self, run: dict | str | int) -> pl.DataFrame:
        """Row number, fold, actual value and out-of-fold prediction, for your own diagnostics."""
        from .training import get_run

        return store_files.read(self.store.path / "runs" / get_run(self.store, _run_id(run))["id"] / "oof")

    def final_evaluation(self, run: dict | str | int, by: str = "") -> dict:
        """Score a run on the locked test rows. This is recorded, with your name in `by`."""
        from .training import final_evaluation

        return final_evaluation(self.store, _run_id(run), by)

    def predict(
        self,
        run: dict | str | int,
        source: str | Path | dict[str, str | Path],
        out: str | Path,
        **options: Any,
    ) -> dict:
        """Score a file or an imported table with a run or a registered model, such as "churn@2". Options: output ("range" adds the range around a predicted
        number), contract, reasons, run_key, plan, rejects, and rename for columns that the model knows under another name: {"Income": "income"}. A run that learned from
        tables that were put together also takes new files of those tables: {"patients": "new.csv", "visits":
        "visits.csv"}. A table that is left out is the one in the project. For a model of the time until something happens also since, the column with how
        long each row has been there, and ahead."""
        from .export import note_scoring, score_originals, score_table_file
        from .registry import resolve
        from .scoring import Scorer, score_file
        from .training import get_run, learned, rows_known_to

        if isinstance(run, str) and "@" in run:
            scorer = Scorer(resolve(self.store, run), run)
        else:
            found = get_run(self.store, _run_id(run))
            scorer = Scorer(self.store.path / "runs" / found["id"], f"run {found['id']}")
            scorer.learned = learned(self.store, found, scorer)
        if isinstance(source, dict):
            result = score_originals(self.store, scorer, source, out, **options)
            source = ", ".join(Path(s).name for s in source.values() if s)
        elif str(source) in self.store.manifest()["tables"]:
            result = score_table_file(self.store, scorer, str(source), Path(out), **options)
        else:
            known = lambda sha: rows_known_to(self.store, scorer.run, sha, model=scorer.sha256)  # noqa: E731
            result = score_file(scorer, source, out, **{"known_rows": known, **options})
        note_scoring(self.store, scorer, Path(source).name, result)
        return result

    def export(self, run: dict | str | int, out: str | Path | None = None, **options: Any) -> dict:
        """Write a standalone Python project. Options: score_table, output, contract, since, ahead."""
        from .export import export_run

        return export_run(self.store, _run_id(run), out, **options)

    # ---- the report

    def summary(
        self, run: dict | str | int, *, add: bool = False, parts: list[str] | None = None, comment: str = ""
    ) -> dict:
        """The whole result of a run: the verdict in words, cautions, how it was tested, scores beside the simple
        guess, other runs, the columns it relies on and those that new rows need. The test rows stay closed.

        `add` puts it in the report. `parts` chooses some of `lowcodeml.summary.PARTS`; cautions always go along."""
        from .report import keep_finding
        from .summary import summary

        found = summary(self.store, _run_id(run), parts)
        if add:
            found["added"] = keep_finding(self.store, None, {**found, "comment": comment})
        return found

    def add_to_report(self, title: str, tool: str, comment: str = "", **arguments: Any) -> dict:
        """Work a result out and keep it for the report. `tool` is one of `lowcodeml.report.REPORTED`, for example:
        add_to_report("Who leaves", "compare_groups", table="people", value="income", group="left"), or `chart` or
        `forecast`, which the report page draws. An empty title leaves the one that says what was asked."""
        from .report import finding_of, keep_finding

        found = finding_of(self.store, tool, arguments)
        return keep_finding(
            self.store, None, {**found, "title": title or found.get("title", ""), "comment": comment}
        )

    def report(
        self,
        out: str | Path | None = None,
        *,
        title: str | None = None,
        summary: str | None = None,
        order: list[int | str] | None = None,
        single_rows: str | None = None,
        small_groups: str | None = None,
        smallest: int | None = None,
        steps: str | None = None,
        sql: str | None = None,
        style: str | None = None,
        former_numbers: str | None = None,
    ) -> Report:
        """What is in the report. With `out`, write it as one HTML file, the same as from the workbench. The answer
        also has ways to write in it, such as `p.report().text("...")`, and to update it: see `lowcodeml.writer`.

        `holds` in the answer says which single rows and small groups the file would give away. `single_rows` and
        `small_groups` are "hide" or "keep", for results without a choice so far; the choice is saved. A group is
        small with fewer than `smallest` rows, 5 if not chosen. `steps="hide"` leaves out the values typed in table
        steps, and `sql="hide"` the text of queries. `style="paper"` writes numbers as journals do, such as "12 of 48 (25%)".

        `title` and `summary` are saved with the project. `order` lists the numbers of the results as they are now,
        in the order they should get, such as [2, 1, 3]. Headings and texts are called a, b, c.
        `former_numbers="show"` lists the numbers from before an update in the file.
        """
        from . import holds
        from . import report as kept
        from .report_page import save_page
        from .writer import Report

        said = (title, summary, style, former_numbers)
        if any(v is not None for v in said):
            kept.save_words(self.store, title, summary, style=style, former=former_numbers)
        if order is not None:
            kept.renumber(self.store, order)
        chosen = {
            "rows": single_rows,
            "groups": small_groups,
            "smallest": smallest,
            "steps": steps,
            "sql": sql,
        }
        if any(v is not None for v in chosen.values()):
            holds.choose(self.store, **chosen)
        return Report(self.store, save_page(self.store, out) if out is not None else None)

    # ---- operations

    def register(
        self,
        run: dict | str | int,
        name: str,
        *,
        meant_for: str | None = None,
        not_meant_for: str | None = None,
        contact: str | None = None,
    ) -> dict:
        """Package a run as the next version of a model. The three answers go into its card, and an empty one is a
        failed check before production. Left out, they are those of the version before."""
        from .registry import register

        return register(self.store, _run_id(run), name, meant_for, not_meant_for, contact)

    def model_card(self, model: str, **answers: str) -> dict:
        """The card of a version such as "churn@2", as `text` and `uses`. Give `meant_for`, `not_meant_for` or `contact`
        to complete it."""
        from .registry import model_card

        return model_card(self.store, model, **answers)

    def lineage(self, file: str | Path) -> dict:
        """Trace a prediction file back to its model, run, test rows and training data."""
        from .registry import lineage

        return lineage(self.store, file)

    def models(self) -> list[dict]:
        """The registered models and their versions."""
        from .registry import list_models

        return list_models(self.store)

    def renew(
        self,
        model: str,
        source: str | Path,
        *,
        key: str | None = None,
        actual: str | None = None,
        options: dict | None = None,
        save: str | None = None,
        by: str = "",
        asked_on: str | None = None,
    ) -> dict:
        """Train a registered model again with the rows whose outcome is known by now, and register the next version. It
        does not go live. `source` is a table or a file with the ids and the inputs. An outcome comes from the
        column `actual` of the source, or from the record of use. When the same id was asked about on several days,
        `asked_on` is the column with the day of each row, or one day for all, such as "2025-01-31"."""
        from .collected import train_again

        return train_again(self.store, model, str(source), key, actual, options, save, by, asked_on=asked_on)

    def again(self, table: str, file: str | Path | None = None, **asked: Any) -> dict:
        """Put a new file in the place of the one of a table, and make everything again that was made from it: tables,
        charts and results of the report, which go into a new report beside the old one. Without a file, only what is
        out of date is made again.

        Options: runs=True trains the models again too, or runs=[3, 5] only these; same_report=True replaces the old
        results; title names the new report; results_too=False leaves the report alone; options says how to read the
        file; accept_blanks and own_types are those of `add`. After a refusal, accept_repeats=True lets a combination
        repeat rows, and new_columns="fold" or "leave" says what becomes of a new visit_4."""
        from .again import again

        return again(self.store, table, file, **asked)

    def look_again(self, table: str, file: str | Path | None = None, **asked: Any) -> dict:
        """What differs in a new file for a table, and what `again` would make again. Nothing is changed."""
        from .again import look

        return look(self.store, table, file, **asked)

    def renewals(self, table: str | None = None) -> list[dict]:
        """What was made again so far with which file, the latest first."""
        from .again import renewals

        return renewals(self.store, table)

    def compare_versions(
        self,
        first: str,
        second: str | None = None,
        source: str | None = None,
        *,
        key: str | None = None,
        actual: str | None = None,
        options: dict | None = None,
        by: str = "",
    ) -> dict:
        """Whether a version such as "churn@3" is better than another one, by default the one in production, on rows that
        neither learned from. `source` is a table or a file with outcomes; without it the locked test rows of the first
        version are opened for both, which is recorded."""
        from .against import compare_versions

        return compare_versions(self.store, first, second, source, key, actual, options, by)

    def promote(self, name: str, version: int, *, by: str, reason: str, **options: Any) -> dict:
        """Make a version the one in use. A failed check stops it, unless `waive=True`, or a list with its name. With `expected`, only when that
        version is in production at that moment (0: none)."""
        from .registry import promote

        return promote(self.store, name, version, by=by, reason=reason, **options)

    def rollback(self, name: str, *, by: str, reason: str, **options: Any) -> dict:
        """Go back to the version in use before, or to the version `to`."""
        from .registry import rollback

        return rollback(self.store, name, by=by, reason=reason, **options)

    def package(self, model: str, out: str | Path) -> Path:
        """Write a version, such as "churn@3", as one .lcml file for another project or computer."""
        from .registry import package

        return package(self.store, model, out)

    def add_model(self, file: str | Path, name: str | None = None, *, allow_code: bool = False) -> dict:
        """Take in a .lcml file as the next version of its name, or of `name`. It does not go live."""
        from .registry import add_model

        return add_model(self.store, file, name, allow_code=allow_code)

    def withdraw(self, model: str, *, by: str, reason: str, expected: int | None = None) -> dict:
        """Take a version out of use. Services and streams that use this project folder stop answering with it. With
        `expected`, only when that version is in production at that moment (0: none)."""
        from .registry import withdraw

        return withdraw(self.store, model, by=by, reason=reason, expected=expected)

    def put_back(self, model: str, *, by: str, reason: str) -> dict:
        """Put a version back into use. It is live again if it was, and nothing took its place."""
        from .registry import put_back

        return put_back(self.store, model, by=by, reason=reason)

    def drift(self, model: str, source: str | Path | dict[str, str | Path], **options: Any) -> dict:
        """Compare new rows with the rows a registered model was trained on. `source` as in `predict`."""
        from .actions import drift_check

        source = source if isinstance(source, dict) else str(source)
        return drift_check(self.store, model=model, source=source, **options)

    def live_use(self, model: str, **options: Any) -> dict:
        """How a model that is watched did in use, over time. Options: every, min_rows, warn, alert."""
        from .watch import live_use

        return live_use(self.store, model, **options)

    def add_outcomes(self, model: str, source: str | Path, **options: Any) -> dict:
        """What really happened to rows a watched model answered. Options: key, actual, time, options, and
        asked_on: the day of the question, or the column with it, for ids that were asked about on several days. For
        the time until something happens, `actual` is the event column and `time` the one with how long it took."""
        from .watch import add_outcomes

        return add_outcomes(self.store, model, str(source), **options)

    def outcomes_arrive(self, model: str, **options: Any) -> dict:
        """Say how outcomes of a model arrive, which decides when its accuracy gets a verdict. `arrive` is "all" (for
        every row, sooner or later), "random" (rows picked at random) or "some". `silence` is what it means when nothing
        was heard `after` so many days: "ask", "no" (it did not happen) or "unknown". For the time until something
        happens, say instead until which day the outcomes are `complete`, such as "2025-01-31", and, where the app asks,
        the `unit` of the time."""
        from .watch import set_arrival

        return set_arrival(self.store, model, **options)

    def keep_live_use(self, model: str, days: int | None) -> dict:
        """How many days the record of a model is kept, for all its versions; None is always. Older days are deleted
        now and with every new day, and cannot be brought back."""
        from .watch import set_keep

        return set_keep(self.store, model, days)

    def collect_live_use(self, model: str, folder: str | Path) -> dict:
        """Bring the record of a model that was used on another computer into the project."""
        from .watch import collect

        return collect(self.store, model, folder)


def _kept_id(forecast: dict | str | int) -> str | int:
    return forecast["forecast"] if isinstance(forecast, dict) else forecast


def _run_id(run: dict | str | int) -> str | int:
    return run["id"] if isinstance(run, dict) else run


def create(path: str | Path, task: str = "analysis", name: str | None = None) -> Project:
    """Start a project in a new folder. Task: analysis, classification, regression, survival or
    forecasting. Without a name it is called like the folder, with _ for signs that a name can't have."""
    Store.create(path, task, name)
    return Project(path)


def databases() -> list[dict]:
    """The connections to databases that this computer knows, by name and kind. Add one with `ithax-ml connect add`."""
    from .connections import names

    return names()


def practice(path: str | Path = "practice") -> Project:
    """A project with made-up customers and orders, to try things with. If it is there already, it is opened."""
    from .made_up import start

    return Project(start(path)[0].path)


def open(path: str | Path = ".") -> Project:
    return Project(path)
