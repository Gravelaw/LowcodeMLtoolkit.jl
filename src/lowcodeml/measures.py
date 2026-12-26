"""Several measures in one column, as laboratories send them: `value` is glucose in one row and sodium in the next. The
app asks, and after a yes it describes each measure by itself and compares the mixed column with nothing."""

from __future__ import annotations

import re

import polars as pl

from . import data as tables
from .portable import ROW, PipelineError
from .project import Store

MOST_MEASURES = 50
TIMES_APART = 5  # the largest median is at least this many times the smallest
SHARED = 0.5  # of the rows stand beside another measure of the same person and visit
ONE_EACH = 0.8  # of these places hold each measure once. A basket holds many things of one kind, a blood sample does not
MOST_REPEATS = 200  # results entered twice that are listed by name

_MOMENT = re.compile(r"(^|_| )(visit|week|day|month|cycle|timepoint|time|date)s?($|_| )", re.IGNORECASE)
_UNIT = re.compile(r"(^|_| )(units?|uom)($|_| )", re.IGNORECASE)
LIMIT = r"^\s*[<>]\s*=?\s*\d+(\.\d+)?\s*$"


def measures_of(store: Store, table: str) -> dict[str, str | bool]:
    """What somebody said about columns: the column that names the measure, or False for one single measure."""
    return store.table_entry(table).get("measures", {})


def mixed(store: Store, table: str) -> dict[str, str]:
    """The columns that hold several measures, each with the column that says which."""
    return {c: by for c, by in measures_of(store, table).items() if by}


def set_measures(
    store: Store, table: str, columns: dict[str, str | bool | None], revision: int | None = None
) -> dict:
    """Say which column names the measure of another: `{"value": "test"}`. False says that it is one measure, so the
    question does not come again. None takes the answer back."""
    schema = tables.scoped_scan(store, table)[0].collect_schema()
    for column, by in columns.items():
        for name in (c for c in (column, by) if isinstance(c, str)):
            if name not in schema or name == ROW:
                raise PipelineError(f"No column named '{name}'.", "column_missing")
        if by is True or by == column:
            raise PipelineError(f"Say which other column names the measure of '{column}'.", "usage")
        if by:
            _check(store, table, column, by, schema)
    before = measures_of(store, table)
    after = {c: by for c, by in {**before, **columns}.items() if by is not None}

    def change(manifest: dict) -> None:
        entry = manifest["tables"][table]
        entry.pop("measures", None)
        if after:
            entry["measures"] = after

    if after != before:
        store.update(change, revision)
        store.audit("measures in one column", table=table, columns=sorted(columns))
    return {"measures": after}


def _check(store: Store, table: str, column: str, by: str, schema: pl.Schema) -> None:
    lf, _ = tables.scoped_scan(store, table)
    if schema[column] != pl.String and not schema[column].is_numeric():
        raise PipelineError(f"'{column}' does not hold numbers.", "usage")
    count, numbers = lf.select(pl.col(by).drop_nulls().n_unique(), _number(column).count()).collect().row(0)
    if not numbers:
        raise PipelineError(f"'{column}' does not hold numbers.", "usage")
    if not 2 <= count <= MOST_MEASURES:
        raise PipelineError(
            f"'{by}' has {count:,} different values. It can name 2 to {MOST_MEASURES} measures.", "usage"
        )


def _number(column: str) -> pl.Expr:
    """The results that are numbers. `<12` is none: only somebody who knows the method can say what to do with it."""
    return pl.col(column).cast(pl.Float64, strict=False).fill_nan(None)


def _places(schema: pl.Schema, roles: dict, person: str | None, leave: set[str]) -> list[str]:
    """What tells one visit from the next: the person, and the visit or date when the table has one."""
    if not person:
        return []
    names = [c for c in schema if c not in {person, ROW, *leave} and roles.get(c) != "ignore"]
    moment = next((c for c in names if roles.get(c) == "time"), None)
    moment = moment or next((c for c in names if _MOMENT.search(c)), None)
    moment = moment or next((c for c in names if schema[c].is_temporal()), None)
    return [person, moment] if moment else [person]


def look(store: Store, table: str, facts: list[dict], person: str | None) -> list[dict]:
    """Columns that look as if they held several measures, and nobody has said yet: `{"column", "by", "example"}`."""
    lf, _ = tables.scoped_scan(store, table)
    schema, roles, said = lf.collect_schema(), store.table_entry(table)["roles"], measures_of(store, table)
    values, labels = [], []
    for f in facts:
        name = f["name"]
        if name == person or roles.get(name) in ("id", "group", "ignore", "time", "weight"):
            continue
        if f["kind"] == "number" and name not in said and f["unique"] > MOST_MEASURES:
            values.append(name)
        elif schema[name] == pl.String and 2 <= f["unique"] <= MOST_MEASURES and not _UNIT.search(name):
            labels.append(name)
    if not (person and values and labels):
        return []
    found = []
    for value in values:
        best = None
        for by in labels:
            place = _places(schema, roles, person, {value, by})
            if by in place or not (spread := _apart(lf, value, by)):
                continue
            if _beside_each_other(lf, value, by, place) and (not best or spread["count"] > best["count"]):
                best = {"column": value, "by": by, **spread}
        found += [best] if best else []
    return found


def _apart(lf: pl.LazyFrame, value: str, by: str) -> dict | None:
    """Whether the labels of `by` have numbers of another size, with the two that are furthest apart."""
    each = (
        lf.group_by(by)
        .agg(
            _number(value).count().alias("rows"),
            _number(value).quantile(0.25, "linear").alias("low"),
            _number(value).median().alias("middle"),
            _number(value).quantile(0.75, "linear").alias("high"),
        )
        .drop_nulls()
        .sort("middle", by)
        .collect(engine="streaming")
    )
    if each.height < 2:
        return None
    size = each["middle"].abs()
    if each["low"].max() <= each["high"].min() or not size.min() or size.max() < TIMES_APART * size.min():
        return None
    first, last = each.row(0, named=True), each.row(-1, named=True)
    return {
        "count": each.height,
        "example": [{"label": r[by], "median": r["middle"]} for r in (first, last)],
    }


def _beside_each_other(lf: pl.LazyFrame, value: str, by: str, place: list[str]) -> bool:
    """Whether most rows stand beside another measure of the same person and visit, and most measures stand there once."""
    lf = lf.drop_nulls([value, by, *place])
    each = lf.group_by([*place, by]).agg(pl.len().alias("rows"))
    seen = each.group_by(place).agg(
        pl.col("rows").sum(), pl.len().alias("kinds"), (pl.col("rows") == 1).sum().alias("once")
    )
    row = seen.select(
        pl.col("rows").sum(),
        pl.col("rows").filter(pl.col("kinds") > 1).sum().alias("beside"),
        pl.col("kinds").sum(),
        pl.col("once").sum(),
    )
    rows, beside, kinds, once = row.collect(engine="streaming").row(0)
    return bool(rows) and beside >= SHARED * rows and once >= ONE_EACH * kinds


def describe(store: Store, table: str, person: str | None) -> list[dict]:
    """The facts of each measure by itself, the results that were entered twice, and tests with several units."""
    lf, _ = tables.scoped_scan(store, table)
    schema, roles, out = lf.collect_schema(), store.table_entry(table)["roles"], []
    for column, by in mixed(store, table).items():
        if column not in schema or by not in schema:
            continue
        place = _places(schema, roles, person, {column, by})
        unit = next((c for c in schema if _UNIT.search(c) and schema[c] == pl.String and c != by), None)
        number, text = _number(column), pl.col(column).cast(pl.String)
        each = lf.group_by(by).agg(
            pl.col(column).count().alias("rows"),
            number.min().alias("min"),
            number.quantile(0.25, "linear").alias("low"),
            number.median().alias("median"),
            number.quantile(0.75, "linear").alias("high"),
            number.max().alias("max"),
            text.str.contains(LIMIT).sum().alias("beyond"),
            *([pl.col(unit).drop_nulls().unique().sort().alias("units")] if unit else []),
        )
        parts = each.drop_nulls(by).sort(by).collect(engine="streaming").rename({by: "label"})
        out.append(
            {
                "column": column,
                "by": by,
                "unit": unit,
                "parts": parts.with_columns(pl.col("label").cast(pl.String)).to_dicts(),
                **_twice(lf, column, by, place),
            }
        )
    return out


def facts(store: Store, table: str) -> dict:
    """What was said, and what each measure looks like."""
    lf, _ = tables.scoped_scan(store, table)
    person = tables.person_of(store, table, lf)
    return {"measures": measures_of(store, table), "facts": describe(store, table, person)}


def _twice(lf: pl.LazyFrame, column: str, by: str, place: list[str]) -> dict:
    """Different results of one measure for one person at one visit. Without a visit or date, several are no mistake."""
    if len(place) < 2:
        return {"place": place, "repeats": [], "repeated": 0}
    each = (
        lf.drop_nulls([column, by, *place])
        .group_by([*place, by])
        .agg(pl.col(column).n_unique().alias("results"))
        .filter(pl.col("results") > 1)
        .sort([*place, by])
        .collect(engine="streaming")
    )
    repeats = [
        {
            "where": {c: str(row[c]) for c in place},
            "label": str(row[by]),
            "results": row["results"],
            "text": f"{', '.join(f'{c} {row[c]}' for c in place)}, {row[by]}: {row['results']} different results.",
        }
        for row in each.head(MOST_REPEATS).iter_rows(named=True)
    ]
    return {"place": place, "repeats": repeats, "repeated": each.height}


def warning(store: Store, table: str, columns: list[str]) -> list[str]:
    """What a run says when it uses a mixed column as if it were one measure."""
    if table not in store.manifest()["tables"]:
        return []
    return [
        f"'{c}' holds something else for each {by}, and this model takes it as one column. Give each {by} a column of "
        "its own first."
        for c, by in mixed(store, table).items()
        if c in columns
    ]
