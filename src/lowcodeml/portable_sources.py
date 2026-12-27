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
EQUAL = (
    "The query puts rows in an order in which some have the same place, such as two visits on one day, and {} "
    "with their order in the file. Add a column to the ORDER BY that tells them apart, or keep one of them."
)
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
    "time",
}


def quoted(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def as_text(value: Path) -> str:
    return "'" + value.as_posix().replace("'", "''") + "'"


def usual_times(schema: dict) -> str:
    """What follows the star of a query so that times of day are a TIME. DuckDB cannot calculate with a TIME_NS."""
    times = [quoted(c) for c, t in schema.items() if t == pl.Time]
    return f" REPLACE ({', '.join(f'CAST({c} AS TIME) AS {c}' for c in times)})" if times else ""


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
    df = core.cast_table(lf, table["types"], exact=True).collect(engine="streaming")
    if any(step["op"] == "python" for step in table["steps"]):
        raise PipelineError(f"{name} has a fix in Python, which cannot be repeated here.", "forbidden")
    return core.steps_done(df, table["steps"], table["types"], scoring=name == recipe["first"])[0].drop(
        core.ROW
    )


def combine(recipe: dict, files: dict[str, Path], out: Path, settings: tuple[str, ...] = ()) -> None:
    """Run the query over these Parquet files, one per table. It can read them and write `out`, and nothing else. When
    the query hands on the number of each row of the first table (`row`), the result is in that order, without it."""
    row = recipe.get("row")
    with duckdb.connect(":memory:") as connection:
        for setting in (
            *settings,
            "python_enable_replacements = false",
            "autoinstall_known_extensions = false",
            "autoload_known_extensions = false",
            f"temp_directory = {as_text(out.parent / 'spill')}",
            f"allowed_paths = [{', '.join(map(as_text, [*files.values(), out]))}]",
        ):
            connection.execute(f"SET {setting}")
        if zone := recipe.get("zone"):  # a day in the query is a day there
            connection.execute(f"SET TimeZone = '{zone}'")
        for name, path in files.items():
            schema = pl.read_parquet_schema(path)
            if row and name == recipe["first"]:
                connection.execute(
                    f"CREATE VIEW {quoted(name)} AS SELECT * EXCLUDE (file_row_number){usual_times(schema)}, "
                    f"file_row_number AS {quoted(row)} FROM read_parquet({as_text(path)}, file_row_number = true)"
                )
                continue
            without = f" EXCLUDE ({core.ROW})" if core.ROW in schema else ""
            connection.execute(
                f"CREATE VIEW {quoted(name)} AS SELECT *{without}{usual_times(schema)} FROM read_parquet({as_text(path)})"
            )
        connection.execute("SET enable_external_access = false")
        connection.execute("SET lock_configuration = true")
        try:
            result = connection.sql(recipe["query"])
            values = [v for v, c in zip(plain_types(result.types), result.columns, strict=True) if c != row]
            values = zip(values, recipe["columns"], strict=True)
            if row:
                result = result.order(f"{quoted(row)} NULLS LAST")
            result.project(", ".join(f"{v} AS {quoted(c)}" for v, c in values)).write_parquet(str(out))
        except duckdb.Error as error:
            text = str(error).splitlines()[0]
            raise PipelineError(f"The tables could not be put together: {text}", "sql") from error


def differ(one: pl.DataFrame, other: pl.DataFrame) -> str | None:
    """What is not the same in two tables whose rows may lie in another order, up to the last digits."""
    if one.height != other.height:
        return "there are more or fewer rows"
    numbers = [c for c, t in one.schema.items() if t.is_float()]
    by = [c for c in one.columns if c not in numbers]
    keys = [*map(pl.col, by), *(pl.col(c).round_sig_figs(6) for c in numbers)]
    one, other = (f.sort(keys, nulls_last=True) if keys else f for f in (one, other))
    for c in one.columns:
        a, b = one[c], other[c]
        if c in numbers:
            a, b = a.fill_nan(None), b.fill_nan(None)
            both = pl.DataFrame({"a": a, "b": b}).drop_nulls()
            near = (pl.col("a") - pl.col("b")).abs() <= 1e-9 * pl.max_horizontal(1.0, pl.col("a").abs())
            same = a.is_null().equals(b.is_null()) and both.select(near.all()).item()
        else:
            same = a.equals(b, null_equal=True)
        if not same:
            return f"{c} changes"
    return None


def equal_places(recipe: dict, files: dict[str, Path], together: Path) -> str | None:
    """What changes for the model (`read`: its columns) when the rows of the other tables lie in another order: two visits at the same
    moment are both the last one, and nothing says which counts."""
    folder, read = together.parent, recipe["read"]
    now = pl.read_parquet(together, columns=read, glob=False, memory_map=False)
    for turn in ("backwards", "mixed"):
        moved = {}
        for at, (name, path) in enumerate(files.items()):
            moved[name] = path
            if name != recipe["first"]:
                df = pl.read_parquet(path, glob=False, memory_map=False)
                df = df.reverse() if turn == "backwards" else df.sample(fraction=1, shuffle=True, seed=0)
                moved[name] = folder / f"{turn}-{at}.parquet"
                df.write_parquet(moved[name])
        combine(recipe, moved, folder / f"{turn}.parquet", ("threads = 1",))
        other = pl.read_parquet(folder / f"{turn}.parquet", columns=read, glob=False, memory_map=False)
        if different := differ(now, other):
            return different
    return None


def one_row_each(recipe: dict, df: pl.DataFrame) -> None:
    """Refuse new rows of the first table in which columns repeat that named one row at training."""
    first = recipe["first"]
    for key in recipe.get("keys", []):
        if not (twice := df.select(pl.struct(key).is_duplicated()).to_series()).any():
            continue
        rows = twice.arg_true()
        same = rows.filter(df[rows].select(pl.struct(key) == pl.struct(key).first()).to_series())
        said = " and ".join(f"{n + 1:,}" for n in same.head(2))
        raise PipelineError(
            f"{first}: {', '.join(key)} must be different in every row, as at training. Rows {said} have the same.",
            "sources",
        )


def unmatched(recipe: dict, files: dict[str, Path], together: Path, rows: int) -> dict[str, int]:
    """How many of the `rows` of the first table found nothing in each of the others: those that look the same when the
    other table is empty."""
    out, folder = {}, together.parent
    for at, name in enumerate(files):
        if name == recipe["first"]:
            continue
        empty, without = folder / f"empty-{at}.parquet", folder / f"without-{at}.parquet"
        pl.read_parquet(files[name], n_rows=0, glob=False).write_parquet(empty)
        combine(recipe, {**files, name: empty}, without)
        with duckdb.connect(":memory:") as connection:
            both, alone = (f"read_parquet({as_text(p)})" for p in (together, without))
            after, left = (
                connection.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for t in (both, alone)
            )
            if not left:  # the query keeps only rows with a match
                out[name] = max(rows - after, 0)
                continue
            same = " AND ".join(
                f"a.{quoted(c)} IS NOT DISTINCT FROM b.{quoted(c)}" for c in recipe["columns"]
            )
            out[name] = connection.execute(
                f"SELECT count(*) FROM {both} a SEMI JOIN {alone} b ON {same}"
            ).fetchone()[0]
    return out


def match_words(recipe: dict, now: dict[str, int], rows: int) -> dict[str, str]:
    """A sentence for each table in which clearly more rows find nothing than at training. Refuses when none finds
    anything and that cannot be chance: the columns that connect the tables are then written in another way."""
    out, first = {}, recipe["first"]
    for name, count in now.items():
        before, of = recipe.get("unmatched", {}).get(name, (0, 0))
        if not rows or not of:
            continue
        usual, share = (before + 1) / (of + 2), count / rows
        if count >= rows and usual**rows < 0.01:
            raise PipelineError(
                f"No row of {first} finds anything in {name}. At training {1 - before / of:.0%} of them did. Look whether "
                "the columns that connect the two are written in the same way: 12 is not 0000012.",
                "sources",
            )
        chance = (usual * (1 - usual) * (1 / rows + 1 / of)) ** 0.5
        if share - usual > max(0.05, 3 * chance):
            out[name] = (
                f"{count:,} of {rows:,} rows of {first} find nothing in {name}: {share:.0%}, and at training "
                f"{before / of:.0%}."
            )
    return out


def sign_words(recipe: dict, name: str, lf: pl.LazyFrame) -> dict[str, str]:
    """Columns of one table with a currency or percent sign that they did not have at training."""
    table = recipe["tables"][name]
    learned = {c: s for c, s in table.get("signs", {}).items() if c in lf.collect_schema()}
    return core.sign_words(lf, {"inputs": table["types"], "signs": learned})


def put_together(
    recipe: dict, tables: dict[str, pl.LazyFrame | Path], folder: Path, said: dict[str, str] | None = None
) -> Path:
    """The rows for the model as a Parquet file in `folder`, from new rows of the original tables. A path is a table
    that is ready. `said` gets what is unusual about the new rows: a sentence for a column or a table."""
    files, rows = {}, 0
    for at, name in enumerate(recipe["tables"]):
        given = tables[name]
        if not isinstance(given, Path):
            path = folder / f"table-{at}.parquet"
            df = read_table(name, given, recipe)
            df.write_parquet(path)
            if name == recipe["first"]:
                rows = df.height
                one_row_each(recipe, df)
            if said is not None:
                said |= sign_words(recipe, name, given)
            given = path
        files[name] = given
    out = folder / "together.parquet"
    combine(recipe, files, out)
    if recipe.get("each") and pl.scan_parquet(out, glob=False).select(pl.len()).collect().item() != rows:
        raise PipelineError(
            f"Some rows of {recipe['first']} have no row or several after the tables are put together, so nobody could "
            "see which answer belongs to which row. Set a column that names the rows as the id, and train again.",
            "sources",
        )
    if said is not None:
        if recipe.get("orders") and (column := equal_places(recipe, files, out)):
            raise PipelineError(EQUAL.format(column), "sources")
        said |= match_words(recipe, unmatched(recipe, files, out, rows), rows)
    return out
