"""Put the original tables of a model together, the way its training table was made.

A model that learned from a combined table can take new files of the tables behind it: each is read with its types and
fixes, and the query that made the training table runs over them. This file is copied into exports. It needs polars and
duckdb, and `portable.py` beside it.
"""

from __future__ import annotations

from pathlib import Path

import duckdb
import polars as pl

try:
    from . import portable as core
except ImportError:  # in an export both files stand on their own
    import portable as core

PipelineError = core.PipelineError
KEPT_TYPES = {
    "boolean",
    "tinyint",
    "smallint",
    "integer",
    "bigint",
    "utinyint",
    "usmallint",
    "uinteger",
    "ubigint",
    "float",
    "double",
    "decimal",
    "varchar",
    "enum",
    "date",
    "timestamp",
    "timestamp_s",
    "timestamp_ms",
    "timestamp_ns",
    "timestamp with time zone",
}


def quoted(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def as_text(value: Path) -> str:
    return "'" + value.as_posix().replace("'", "''") + "'"


def plain_types(types: list) -> list[str]:
    """Per column of a query, by its place: the value in a type that the rest of the tool can hold."""
    out = []
    for place, kind in enumerate(types, 1):
        value = f"#{place}"
        if kind.id in ("hugeint", "uhugeint"):  # every sum of whole numbers; too large a total is an error
            value = f"CAST({value} AS BIGINT)"
        elif kind.id not in KEPT_TYPES:
            value = f"CAST({value} AS VARCHAR)"
        out.append(value)
    return out


def read_table(name: str, lf: pl.LazyFrame, recipe: dict) -> pl.DataFrame:
    """New rows of one of the tables, with the types and fixes that it had. Fixes that remove rows are left out for
    the first table, because each of its rows needs an answer."""
    table, spare = recipe["tables"][name], recipe["spare"].get(name, [])
    schema = lf.collect_schema()
    if missing := [c for c in table["types"] if c not in schema and c not in spare]:
        raise PipelineError(f"{name}: the column {', '.join(missing)} is missing.", "column_missing")
    lf = lf.with_columns(pl.lit(None, pl.String).alias(c) for c in spare if c not in schema)
    if failures := core.cast_failures(lf, table["types"]):
        said = "; ".join(f"{c}: {f['count']} do not fit {table['types'][c]}" for c, f in failures.items())
        raise PipelineError(
            f"{name}: some values do not fit the types from training ({said}).", "type_mismatch"
        )
    df = core.cast_table(lf, table["types"]).collect(engine="streaming")
    if any(step["op"] == "python" for step in table["steps"]):
        raise PipelineError(f"{name} has a fix in Python, which cannot be repeated here.", "forbidden")
    return core.apply_steps(df, table["steps"], scoring=name == recipe["first"])[0].drop(core.ROW)


def combine(recipe: dict, files: dict[str, Path], out: Path) -> None:
    """Run the query over these Parquet files, one per table. It can read them and write `out`, and nothing else."""
    with duckdb.connect(":memory:") as connection:
        for setting in (
            "python_enable_replacements = false",
            "autoinstall_known_extensions = false",
            "autoload_known_extensions = false",
            f"temp_directory = {as_text(out.parent / 'spill')}",
            f"allowed_paths = [{', '.join(map(as_text, [*files.values(), out]))}]",
        ):
            connection.execute(f"SET {setting}")
        for name, path in files.items():
            connection.execute(
                f"CREATE VIEW {quoted(name)} AS SELECT * EXCLUDE ({core.ROW}) FROM read_parquet({as_text(path)})"
                if core.ROW in pl.read_parquet_schema(path)
                else f"CREATE VIEW {quoted(name)} AS SELECT * FROM read_parquet({as_text(path)})"
            )
        connection.execute("SET enable_external_access = false")
        connection.execute("SET lock_configuration = true")
        try:
            result = connection.sql(recipe["query"])
            values = zip(plain_types(result.types), recipe["columns"], strict=True)
            result.project(", ".join(f"{v} AS {quoted(c)}" for v, c in values)).write_parquet(str(out))
        except duckdb.Error as error:
            text = str(error).splitlines()[0]
            raise PipelineError(f"The tables could not be put together: {text}", "sql") from error


def put_together(recipe: dict, tables: dict[str, pl.LazyFrame | Path], folder: Path) -> Path:
    """The rows for the model as a Parquet file in `folder`, from new rows of the original tables. A path is a table
    that is ready."""
    files = {}
    for at, name in enumerate(recipe["tables"]):
        given = tables[name]
        if not isinstance(given, Path):
            path = folder / f"table-{at}.parquet"
            read_table(name, given, recipe).write_parquet(path)
            given = path
        files[name] = given
    out = folder / "together.parquet"
    combine(recipe, files, out)
    return out
