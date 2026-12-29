"""Columns to rows, and rows to columns, without SQL.

A file with visit_1 to visit_40 cannot be charted by visit. "rows" gives each visit a row of its own; "columns" is the
way back. Both write one DuckDB query, which is saved with the new table and can be made again from newer rows.
"""

import re
from collections import Counter
from collections.abc import Callable
from pathlib import Path

import duckdb

from . import data, renames, sql
from . import portable as core
from .portable import PipelineError
from .project import Store
from .sql import quoted

TOO_MANY = 50_000_000  # rows
MOST_COLUMNS, HIGHEST = 200, 1_000  # new columns, and as far as `most` can raise that
SHOWN = 5  # rows before and after
FEWEST = 2  # numbered columns that make a family
_NUMBERED = re.compile(r"^(.*?)(\d+)(\D*)$")
SUMMARIES = {
    "first": "first({0} ORDER BY {1}) FILTER (WHERE {2} AND {0} IS NOT NULL)",
    "average": "avg({0}) FILTER (WHERE {2})",
    "total": "sum({0}) FILTER (WHERE {2})",
    "lowest": "min({0}) FILTER (WHERE {2})",
    "highest": "max({0}) FILTER (WHERE {2})",
}
_NUMBERS_ONLY = ("average", "total")


def numbered(columns: list[str]) -> dict[str, dict[int, str]]:
    """Families of columns that differ only in their last number: {"visit": {1: "visit_1", 2: "visit_2"}}."""
    groups: dict[tuple[str, str], dict[int, str]] = {}
    for column in columns:
        if match := _NUMBERED.match(column):
            before, number, after = match.groups()
            if before.strip(" _.-") or after.strip(" _.-"):
                groups.setdefault((before, after), {}).setdefault(int(number), column)
    found: dict[str, dict[int, str]] = {}
    for (before, after), members in groups.items():
        if len(members) >= FEWEST:
            tail = after.strip(" _.-")
            name = tail if tail and tail.lower() not in {n.lower() for n in found} else ""
            name = name or f"{before}{after}".strip(" _.-")
            found[_free(name, set(found))] = dict(sorted(members.items()))
    return found


def new_in_families(
    families: dict[str, list[str]], before: set[str], columns: list[str]
) -> dict[str, list[str]]:
    """The numbered columns that belong to a family by their name and were not there before: a visit_4 after visit_1 to
    visit_3."""
    out = {}
    for name, members in families.items():
        ends = {(m[1], m[3]) for c in members if (m := _NUMBERED.match(c))}
        fresh = [c for c in columns if c not in before and c not in members]
        if more := [c for c in fresh if (m := _NUMBERED.match(c)) and (m[1], m[3]) in ends]:
            out[name] = more
    return out


def check(
    store: Store,
    table: str,
    way: str = "rows",
    *,
    families: dict[str, list[str]] | list[str] | None = None,
    counter: str | None = None,
    drop_blank: bool = False,
    row: list[str] | None = None,
    names: str | None = None,
    values: list[str] | None = None,
    summary: str | None = None,
    most: int = MOST_COLUMNS,
    named: dict | None = None,
) -> dict:
    """What the new table would be, before anything is stored: its size, five rows before and after, and the SQL.

    way="rows" makes one row per number of `families`: names of families that `found` lists, or {new name: columns}.
    `counter` names the column with the number. `drop_blank` leaves out rows where all folded values are blank.

    way="columns" makes one column per value of `names`, filled from `values`. `row` are the columns that say what one
    row is about. `summary` (first, average, total, lowest or highest) is needed when several values fall into one
    place. At most `most` new columns, 200 unless you say more, up to 1,000. `named` belongs to a saved shape and says
    which columns its names meant.
    """
    if way not in ("rows", "columns"):
        raise PipelineError('way must be "rows" or "columns".')
    entry = store.table_entry(table)
    now = _by_new_names(store, table, named, families=families, row=row, names=names, values=values)
    families, row, names, values = now.values()
    with (
        sql.workspace(store) as folder,
        sql.session(store, [table], Path(folder)) as (connection, notes, scope),
    ):
        kinds = {n: _kind(t) for n, t, *_ in connection.execute(f"DESCRIBE {quoted(table)}").fetchall()}
        rows = connection.sql(f"SELECT count(*) FROM {quoted(table)}").fetchall()[0][0]
        if way == "rows":
            plan = _to_rows(kinds, table, rows, families, counter, drop_blank, entry["roles"])
        else:
            plan = _to_columns(connection, kinds, table, row, names, values, summary, most, entry["roles"])
        out = {"way": way, "rows_before": rows, "columns_before": len(kinds), "ready": "sql" in plan, **plan}
        out["warnings"] = [*plan.get("warnings", []), *notes]
        if out["ready"]:
            if way == "columns" or drop_blank:
                out["rows"] = sql._count(connection, plan["sql"])
            if out["rows"] > TOO_MANY:
                raise PipelineError(
                    f"The result would have {out['rows']:,} rows. At most {TOO_MANY:,} are possible. Leave some "
                    "rows or columns out first.",
                    "too_large",
                )
            read = [*dict.fromkeys(plan["reads"])]
            before = f"SELECT {', '.join(map(quoted, read))} FROM {quoted(table)}"
            out["before"] = _look(connection, before, Path(folder))
            out["after"] = _look(connection, plan["sql"], Path(folder))
            out["columns_after"] = len(out["after"]["columns"])
    if apart := data.rows_apart(store, [table]):
        out["warnings"].append(apart)
    out.pop("reads", None)
    return out | {"scope": {"note": scope}}


def saved(store: Store, name: str) -> dict | None:
    """The shape of a saved table, by the names that the columns of its table have today."""
    recipe = data.table_meta(store, name)["options"].get("reshape")
    if not recipe or recipe["table"] not in store.manifest()["tables"]:
        return recipe
    chosen = {k: recipe.get(k) for k in ("families", "row", "names", "values")}
    now = _by_new_names(
        store, recipe["table"], (renames.kept_by(recipe) or {}).get(recipe["table"]), **chosen
    )
    return {k: now.get(k, v) for k, v in recipe.items() if k != "named"}


def _by_new_names(store: Store, table: str, named: dict | None, *, families, row, names, values) -> dict:
    """What a shape chose before a column was renamed, by the names of today."""
    new = renames.since(store, table, named)
    if isinstance(families, dict):
        families = {n: [new.get(c, c) for c in made] for n, made in families.items()}
    return {
        "families": families,
        "row": row and [new.get(c, c) for c in row],
        "names": new.get(names, names),
        "values": values and [new.get(c, c) for c in values],
    }


def save(
    store: Store,
    name: str,
    table: str,
    accept_blanks: bool | list[str] = False,
    own_types: bool | list[str] = False,
    progress=None,
    tell: Callable[[dict], None] | None = None,
    **recipe,
) -> dict:
    """Keep the new table. Saving again under the same name makes it from the rows as they are today. `tell` gets what
    `check` found."""
    if progress:
        progress("Looking at the columns", None)
    found = check(store, table, **recipe)
    if not found["ready"]:
        raise PipelineError(found["sentence"], "not_ready")
    if tell:
        tell(found)
    if progress:
        progress("Saving the table", None)
    types, roles = {}, dict(found["roles"])
    source, was = data.table_types(store, table), store.table_entry(table)["roles"]
    for column, origin in found["came_from"].items():
        if source.get(origin) in core.WORD_TYPES or source.get(origin) in core.LENGTHS:
            types[column] = source[origin]
        if column == origin and was.get(origin) and column not in roles and was[origin] != "id":
            roles[column] = was[origin]
    if "group" in found["roles"].values():  # only one column can keep rows together
        roles = {c: r for c, r in roles.items() if r != "group" or c in found["roles"]}
    return sql.keep_result(
        store,
        found["sql"],
        name,
        label=f"{table}, {'one row' if found['way'] == 'rows' else 'one column'} per {found['per']}",
        options={"reshape": found["recipe"] | {"named": {table: renames.names_kept(store, table)}}},
        warnings=[sql.TOTALS] if found["recipe"].get("summary") else [],
        defaults={"types": types, "roles": roles},
        came_from={c: (table, o) for c, o in found["came_from"].items()},
        fits={"accept_blanks": accept_blanks, "own_types": own_types},
        made={
            c: {"from": [[table, o] for o in m["from"]], "how": m["how"]} for c, m in found["made"].items()
        },
    )


def _look(connection: duckdb.DuckDBPyConnection, query: str, folder: Path) -> dict:
    import polars as pl

    df = pl.read_parquet(
        sql.write(connection, query, folder / "look.parquet", SHOWN, []), glob=False, memory_map=False
    )
    return {"columns": df.columns, "rows": data.json_rows(df)}


# ---- columns to rows


def _to_rows(
    kinds: dict[str, str],
    table: str,
    rows: int,
    families: dict[str, list[str]] | list[str] | None,
    counter: str | None,
    drop_blank: bool,
    roles: dict[str, str],
) -> dict:
    found = numbered(list(kinds))
    listed = [{"name": n, "columns": list(m.values()), "numbers": list(m)} for n, m in found.items()]
    if not families:
        say = (
            "Choose the columns that belong in rows."
            if found
            else "No columns here differ only in a number, such as visit_1 and visit_2."
        )
        return {"found": listed, "sentence": say, "rows": rows, "recipe": {"table": table, "way": "rows"}}
    chosen = _chosen(families, found, kinds)
    folded = [c for members in chosen.values() for c in members.values()]
    kept = [c for c in kinds if c not in folded]
    counters = sorted({n for members in chosen.values() for n in members})
    warnings, person, extra = [], _person(kept, roles), []
    counter = _free(counter or "number", {*kept, *chosen})
    parts = [quoted(c) for c in kept]
    if person is None:
        extra = [_free("source_row", {*kept, *chosen, counter})]
        person = extra[0]
        parts.insert(0, f"row_number() OVER () AS {quoted(extra[0])}")
        warnings.append(f"No column says whose row it is, so {person} counts the rows of {table}.")
    inner = [*parts, f"unnest([{', '.join(map(str, counters))}]) AS {quoted(counter)}"]
    for name, members in chosen.items():
        kind = {kinds[c] for c in members.values()}
        mixed = len(kind) > 1
        if mixed:
            warnings.append(f"{name} holds {' and '.join(sorted(kind))}, so it becomes text.")
        cells = [
            f"CAST({quoted(members[n])} AS VARCHAR)"
            if mixed and n in members
            else quoted(members[n])
            if n in members
            else "NULL"
            for n in counters
        ]
        inner.append(f"unnest([{', '.join(cells)}]) AS {quoted(name)}")
        if gone := [n for n in counters if n not in members]:
            warnings.append(f"{name} has no column for {_listed(gone)}, so it is blank there.")
    text = f"SELECT {', '.join(inner)}\nFROM {quoted(table)}"
    if drop_blank:
        blank = " AND ".join(f"{quoted(n)} IS NULL" for n in chosen)
        text = f"SELECT * FROM (\n{text}\n)\nWHERE NOT ({blank})"
    size = rows * len(counters)
    new = f"{len(folded):,} columns become {len(chosen):,}"
    first = next(iter(chosen))
    return {
        "found": listed,
        "sentence": f"Each row becomes {len(counters):,}, one per {counter}. {new}.",
        "per": counter,
        "rows": size,
        "sql": text,
        "warnings": warnings,
        "roles": {person: "group"},
        "came_from": {c: c for c in kept} | {n: next(iter(m.values())) for n, m in chosen.items()},
        "made": {c: {"from": [c], "how": []} for c in kept}
        | {n: {"from": list(m.values()), "how": [f"one row per {counter}"]} for n, m in chosen.items()}
        | {counter: {"from": [], "how": ["number in the names of the columns"]}}
        | {c: {"from": [], "how": ["number of the row"]} for c in extra},
        "reads": [*([person] if not extra else []), *list(chosen[first].values())[:4], *kept[:3]],
        "recipe": {
            "table": table,
            "way": "rows",
            "families": {n: list(m.values()) for n, m in chosen.items()},
            "counter": counter,
            "drop_blank": drop_blank,
        },
    }


def _chosen(families, found: dict[str, dict[int, str]], kinds: dict[str, str]) -> dict[str, dict[int, str]]:
    """{new name: {number: column}} for what was asked for."""
    if isinstance(families, list):
        if gone := [n for n in families if n not in found]:
            raise PipelineError(
                f"No numbered columns called {', '.join(gone)}. Found: {', '.join(found) or 'none'}.",
                "column_missing",
            )
        return {n: found[n] for n in families}
    chosen: dict[str, dict[int, str]] = {}
    for name, columns in families.items():
        if gone := [c for c in columns if c not in kinds]:
            raise PipelineError(f"No column named {', '.join(gone)}.", "column_missing")
        members = {int(m[2]): c for c in columns if (m := _NUMBERED.match(c))}
        if len(members) < len(
            columns
        ):  # names without a number, or with the same one twice: counted in order
            members = dict(enumerate(columns, 1))
        if len(members) < FEWEST:
            raise PipelineError(f"{name} needs at least {FEWEST} columns.")
        chosen[name] = dict(sorted(members.items()))
    every = [c for members in chosen.values() for c in members.values()]
    if twice := [c for c, n in Counter(every).items() if n > 1]:
        raise PipelineError(f"{', '.join(twice)} can only be in one group of columns.")
    if taken := [n for n in chosen if n in kinds and n not in every]:
        raise PipelineError(
            f"There is already a column called {', '.join(taken)}. Choose another name.", "exists"
        )
    return chosen


# ---- rows to columns


def _to_columns(
    connection: duckdb.DuckDBPyConnection,
    kinds: dict[str, str],
    table: str,
    row: list[str] | None,
    names: str | None,
    values: list[str] | None,
    summary: str | None,
    most: int,
    roles: dict[str, str],
) -> dict:
    if summary is not None and summary not in SUMMARIES:
        raise PipelineError(f"summary must be one of: {', '.join(SUMMARIES)}.")
    if not 1 <= most <= HIGHEST:
        raise PipelineError(f"most must be from 1 to {HIGHEST:,}.")
    for column in [*(row or []), *([names] if names else []), *(values or [])]:
        if column not in kinds:
            raise PipelineError(f"No column named {column}.", "column_missing")
    recipe = {"table": table, "way": "columns", "row": row, "names": names, "values": values}
    recipe |= {"summary": summary, "most": most}
    rows = connection.sql(f"SELECT count(*) FROM {quoted(table)}").fetchall()[0][0]
    if not names or not values:
        guess = row or ([p] if (p := _person(list(kinds), roles)) else [])
        return {
            "sentence": "Choose the column that gives the names and at least one with the values.",
            "rows": rows,
            "recipe": recipe | {"row": guess},
        }
    person = _person([c for c in kinds if c != names and c not in values], roles)
    row = row or ([person] if person else [])
    if not row:
        raise PipelineError("Say which columns name one row of the new table, such as a patient.", "no_row")
    if clash := {*row} & {names, *values} | ({names} & {*values}):
        raise PipelineError(f"{', '.join(sorted(clash))} can only have one job.")
    if summary in _NUMBERS_ONLY and (words := [v for v in values if kinds[v] != "numbers"]):
        raise PipelineError(
            f"{', '.join(words)} is no number, so it has no {summary}. Use first, lowest or highest."
        )
    source, key = quoted(table), quoted(names)
    found = [
        v
        for (v,) in connection.sql(
            f"SELECT DISTINCT {key} FROM {source} WHERE {key} IS NOT NULL ORDER BY 1 LIMIT {HIGHEST + 1}"
        ).fetchall()
    ]
    new = len(found) * len(values)
    if new > most:
        many = f"more than {HIGHEST:,}" if len(found) > HIGHEST else f"{new:,}"
        raise PipelineError(
            f"{names} would make {many} new columns, and {most:,} are allowed. "
            + (
                f"Set most to {new:,}, or leave rows out first."
                if new <= HIGHEST
                else "Leave rows out first."
            ),
            "too_large",
        )
    if not found:
        raise PipelineError(f"{names} is blank in every row.")
    by = ", ".join(map(quoted, row))
    warnings = []
    crowded, worst = connection.sql(
        f"SELECT count(*), coalesce(max(n), 0) FROM (SELECT count(*) AS n FROM {source} WHERE {key} IS NOT NULL "
        f"GROUP BY {by}, {key} HAVING count(*) > 1)"
    ).fetchall()[0]
    if blank := connection.sql(f"SELECT count(*) FROM {source} WHERE {key} IS NULL").fetchall()[0][0]:
        warnings.append(f"{blank:,} rows with a blank {names} have no column to go to.")
    unknown = " AND ".join(f"{quoted(c)} IS NULL" for c in row)
    if blank := connection.sql(f"SELECT count(*) FROM {source} WHERE {unknown}").fetchall()[0][0]:
        one = blank == 1
        warnings.append(
            f"{blank:,} {'row has' if one else 'rows have'} no {_and(row)}. "
            f"{'It becomes a row of its own' if one else 'They become one row together'}, as if "
            f"{'it' if one else 'they'} belonged to nobody. Leave {'it' if one else 'them'} out first if you know no better."
        )
    for column in row if row[1:] else ():
        others = _and([c for c in row if c != column])
        if blank := connection.sql(
            f"SELECT count(*) FROM {source} WHERE {quoted(column)} IS NULL AND NOT ({unknown})"
        ).fetchall()[0][0]:
            warnings.append(
                f"{blank:,} {'row has' if blank == 1 else 'rows have'} no {column}. Those with the same {others} become one "
                f"row, as if they belonged together. Leave them out first if you know no better."
            )
    others = [c for c in kinds if c not in {*row, names, *values}]
    same = _same_within(connection, source, by, others)
    if lost := [c for c in others if c not in same]:
        shown = ", ".join(lost[:5]) + (f" and {len(lost) - 5:,} more" if len(lost) > 5 else "")
        warnings.append(f"Left out, because it changes within one row of the new table: {shown}.")
    recipe |= {"row": row}
    if crowded and summary is None:
        return {
            "sentence": f"In {crowded:,} places up to {worst:,} values fall together. Choose which one to take: "
            f"{', '.join(SUMMARIES)}.",
            "crowded": crowded,
            "rows": rows,
            "warnings": warnings,
            "recipe": recipe,
        }
    taken, columns, came_from = {*row, *same}, [], {c: c for c in [*row, *same]}
    made = {c: {"from": [c], "how": []} for c in came_from}
    # Where every place has one value there is no order to look at, which is much faster.
    how = SUMMARIES[summary] if summary else "any_value({0}) FILTER (WHERE {2})"
    for value in values:
        for name in found:
            column = _free(f"{value}_{_plain(name)}", taken)
            taken.add(column)
            came_from[column] = value
            made[column] = {
                "from": [value],
                "how": [*([summary] if summary else []), f"where {names} is {name}"],
            }
            is_it = f"{key} = {_literal(name)}"
            columns.append(f"{how.format(quoted(value), quoted('__at'), is_it)} AS {quoted(column)}")
    kept = [f"first({quoted(c)}) AS {quoted(c)}" for c in same]
    text = (
        f"SELECT {', '.join([*map(quoted, row), *kept, *columns])}\n"
        f'FROM (SELECT *, row_number() OVER () AS "__at" FROM {source})\n'
        f'GROUP BY {by}\nORDER BY min("__at")'
    )
    return {
        "sentence": f"One row per {_and(row)}, with {new:,} new {'column' if new == 1 else 'columns'}.",
        "per": f"value of {names}",
        "rows": rows,
        "sql": text,
        "warnings": warnings,
        "roles": {},
        "came_from": came_from,
        "made": made,
        "reads": [*row, names, *values],
        "recipe": recipe,
    }


def _same_within(
    connection: duckdb.DuckDBPyConnection, source: str, by: str, columns: list[str]
) -> list[str]:
    """The columns with one value, or only blanks, in all rows of each group."""
    if not columns:
        return []
    each = ", ".join(
        f"count(DISTINCT {quoted(c)}) + CAST(count({quoted(c)}) BETWEEN 1 AND count(*) - 1 AS INTEGER) AS c{i}"
        for i, c in enumerate(columns)
    )
    worst = ", ".join(f"max(c{i})" for i in range(len(columns)))
    seen = connection.sql(f"SELECT {worst} FROM (SELECT {each} FROM {source} GROUP BY {by})").fetchall()[0]
    return [c for c, n in zip(columns, seen, strict=True) if (n or 0) <= 1]


# ---- helpers


def _person(columns: list[str], roles: dict[str, str]) -> str | None:
    """The column that says whose row it is."""
    for role in ("group", "id"):
        if one := next((c for c in columns if roles.get(c) == role), None):
            return one
    return next((c for c in columns if data.names_rows(c) and roles.get(c) is None), None)


def _kind(dtype: str) -> str:
    kind = str(dtype).upper()
    if kind.startswith(("DATE", "TIME")):
        return "dates"
    if kind == "BOOLEAN":
        return "yes and no"
    return "text" if kind.startswith(("VARCHAR", "ENUM")) else "numbers"


def _literal(value) -> str:
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, int | float):
        return repr(value)
    return "'" + str(value).replace("'", "''") + "'"


def _plain(value) -> str:
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip().lower() if isinstance(value, bool) else str(value).strip()


def _free(wanted: str, taken: set[str]) -> str:
    """The name, with a number behind it when there is one like it. SQL does not tell Visit from visit."""
    small, name, i = {t.lower() for t in taken}, wanted, 2
    while name.lower() in small:
        name, i = f"{wanted}_{i}", i + 1
    return name


def _listed(numbers: list[int]) -> str:
    return ", ".join(map(str, numbers[:5])) + (f" and {len(numbers) - 5:,} more" if len(numbers) > 5 else "")


def _and(words: list[str]) -> str:
    return " and ".join(filter(None, [", ".join(words[:-1]), words[-1]]))
