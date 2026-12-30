"""Put the original tables of a model together, the way its training table was made.

A model that learned from a combined table can take new files of the tables behind it: each is read with its types and
fixes, and the query that made the training table runs over them. This file is copied into exports. It needs polars and
duckdb, and `portable.py` beside it.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from pathlib import Path

import duckdb
import polars as pl

try:
    from . import portable as core
except ImportError:  # in an export both files stand on their own
    import portable as core

PipelineError = core.PipelineError
EQUAL = (
    "The query puts rows in an order in which some have the same place, such as two visits on one day, but they differ "
    "in {}. So their order in the file would decide. Add another column to the ORDER BY that tells them apart, or keep "
    "one of them."
)
MOMENT = "rows at the same moment"  # under which `put_together` says what `moment_words` found
EARLIER = (
    "__earlier"  # the name inside a query of a table that is read once more, for the earlier rows of each row
)
TIED = "<same place>"  # as in one_row.py
MONTHS = [
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
]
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


def combine(recipe: dict, files: dict[str, Path], out: Path, only: list[str] | None = None) -> None:
    """Run the query over these Parquet files, one per table, for all its columns or `only` some. It can read them and write `out`, and nothing else. When
    the query hands on the number of each row of the first table (`row`), the result is in that order, without it."""
    row = recipe.get("row")
    with duckdb.connect(":memory:") as connection:
        for setting in (
            "python_enable_replacements = false",
            "autoinstall_known_extensions = false",
            "autoload_known_extensions = false",
            f"temp_directory = {as_text(out.parent / 'spill')}",
            f"allowed_paths = [{', '.join(map(as_text, [*files.values(), out]))}]",
        ):
            connection.execute(f"SET {setting}")
        if zone := recipe.get("zone"):  # a day in the query is a day there
            if not core.zone_of(f"{core.ZONED}{zone}"):
                raise PipelineError("The recipe of the tables names no time zone that exists.", "integrity")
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
            values = [
                (v, c) for v, c in zip(values, recipe["columns"], strict=True) if only is None or c in only
            ]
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


def equal_places(recipe: dict, files: dict[str, Path], folder: Path) -> str | None:
    """The column in which rows differ that have the same place in an order, so that the order of a file would decide
    what the model reads (`read`): two visits at the same moment are both the last one, and nothing says which counts."""
    found = None
    for query in recipe.get("ties", []):  # see `one_row.guarded`; the second one names the column
        try:
            combine({**recipe, "query": query}, files, folder / "guarded.parquet", only=recipe["read"])
        except PipelineError as error:
            parts = str(error).split(TIED)
            if len(parts) == 1:
                raise
            found = parts[1] if len(parts) > 2 else "a column that it reads"
        (folder / "guarded.parquet").unlink(missing_ok=True)
        if not found:
            break
    return found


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


def same_moment(count: int, on: list[str], other: str, dated: str, later: bool = False) -> str:
    """What to know if rows of `other` with the same match (`on`) and the same moment differ. Nothing but their order
    in the file says which one counts. `later`: both count, but one of them as the last one."""
    one = count == 1
    who = f"value{'' if one else 's'} of {' and '.join(on)}" if on else f"moment{'' if one else 's'}"
    return (
        f"{count:,} {who} {'has' if one else 'have'} several rows in {other} at the same {f'moment ({dated})' if on else dated}"
        f", and they differ. The one further down in the file counts{' as the later one' if later else ''}."
    )


def _comparable(name: str, types: tuple[str, str], loose: bool) -> str:
    """A column to match on in the form in which "Combine tables" compares it with one of the other type."""
    texts = [t == "VARCHAR" or t.startswith("ENUM") for t in types]
    dates = [t == "DATE" or t.startswith("TIMESTAMP") for t in types]
    if all(texts):
        return f"lower(trim({quoted(name)}))" if loose else quoted(name)
    if any(texts) and "BOOLEAN" not in types:
        return f"TRY_CAST({quoted(name)} AS {'TIMESTAMP' if any(dates) else 'DECIMAL(38, 6)'})"
    if all(dates):
        return f"CAST({quoted(name)} AS TIMESTAMP)"
    return (
        quoted(name)
        if types[0] == types[1] or not (any(texts) or any(dates))
        else f"CAST({quoted(name)} AS VARCHAR)"
    )


def moment_words(recipe: dict, files: dict[str, Path]) -> list[str]:
    """`same_moment` for new rows: a sentence for each table that was matched by time and has such rows."""
    out = []
    for link in recipe.get("moments", []):
        read = [f"SELECT * FROM read_parquet({as_text(files[n])})" for n in link["tables"]]
        source, base = f"({' UNION ALL BY NAME '.join(read)})", f"read_parquet({as_text(files[link['to']])})"
        with duckdb.connect(":memory:") as connection:
            here, there = (
                {c: str(t) for c, t, *_ in connection.execute(f"DESCRIBE FROM {t}").fetchall()}
                for t in (base, source)
            )
            on, dated = link["on"], link["dated"]
            taken = [c for c in there if link["columns"] is None or c in link["columns"]]
            columns = [c for c in taken if c != dated and c not in [b for _, b in on]]
            if not columns or not {dated, *(b for _, b in on)} <= there.keys():
                continue
            # A column that has come from another match is not in the file, so its table names no match here.
            asked, mine, theirs = all(a in here for a, _ in on), [], []
            for i, (a, b) in enumerate(on):
                types = here.get(a, there[b]), there[b]
                mine.append(f"{_comparable(a, types, link['loose'])} AS __k{i}")
                theirs.append(f"{_comparable(b, types, link['loose'])} AS __k{i}")
            ks = [f"__k{i}" for i in range(len(on))]
            differ = " OR ".join(
                f"count(DISTINCT {quoted(c)}) > 1"
                # Where the last value before goes on, a blank takes no place of a value. "last" skips blanks too.
                + (
                    ""
                    if c in link.get("skips", [])
                    or f"last_value({quoted(c)} IGNORE NULLS)" in recipe["query"]
                    else f" OR count({quoted(c)}) BETWEEN 1 AND count(*) - 1"
                )
                for c in columns
            )
            rows = f"SELECT {', '.join([*theirs, f'{quoted(dated)} AS __at'])}, {', '.join(map(quoted, columns))} FROM {source}"
            only = (
                f" SEMI JOIN (SELECT {', '.join(mine)} FROM {base}) USING ({', '.join(ks)})"
                if on and asked
                else ""
            )
            filled = " AND ".join(f"{k} IS NOT NULL" for k in [*ks, "__at"])
            matches = (
                f"count(DISTINCT struct_pack({', '.join(f'{k} := {k}' for k in ks)}))" if on else "count(*)"
            )
            count = connection.execute(
                f"SELECT {matches} FROM (SELECT {', '.join([*ks, '__at'])} FROM ({rows}){only} WHERE {filled} "
                f"GROUP BY {', '.join([*ks, '__at'])} HAVING count(*) > 1 AND ({differ}))"
            ).fetchone()[0]
        if count:
            names = [a for a, _ in on]
            out.append(same_moment(count, names, " and ".join(link["tables"]), dated, link["later"]))
    return out


# ---- tables that were matched by time


def _moments(files: dict[str, Path], names: list[str], column: str, open_end: bool = False) -> pl.Series:
    """When the rows of tables under each other are from, in order: seconds since 1970 beside dates, else the numbers.
    With `open_end`, a blank is an end that has not come yet."""
    found = []
    for name in names:
        values = pl.read_parquet(files[name], columns=[column], glob=False, memory_map=False)[column]
        if values.dtype.is_temporal():
            values = values.cast(pl.Datetime("us")).dt.epoch("us") / 1e6
        values = values.cast(pl.Float64)
        found.append((values.fill_null(float("inf")) if open_end else values).rename("at"))
    return pl.concat(found).drop_nulls().drop_nans().sort()


def quiet(moments: pl.Series) -> float | None:
    """The longest stretch without a row that is usual for a table: up to three that are more than five times as long as
    the next one are holes, which must not hide that a new file ends early. Of fewer than 20 stretches nobody can say
    which are usual, so there the longest one counts."""
    stretches = moments.unique().sort().diff().drop_nulls().sort(descending=True)
    between = stretches.head(4).to_list()
    holes = [
        at for at in range(1, len(between)) if between[at - 1] > 5 * between[at] and len(stretches) >= 20
    ]
    return between[holes[-1] if holes else 0] if between else None


def learn_times(times: list[dict], files: dict[str, Path]) -> list[dict]:
    """What new files are compared with: where each table began at training, and its longest usual quiet stretch."""
    out = []
    for time in times:
        there = _moments(files, time["tables"], time["dated"])
        stretch = quiet(there)
        if stretch is not None:
            out.append({**time, "quiet": stretch, "begins": there[0]})
    return out


def _when(at: float, dates: bool, zone: str | None = None) -> str:
    if not dates:
        return f"{at:,.10g}"
    moment = datetime(1970, 1, 1) + timedelta(seconds=at)
    if zone:  # what the clocks showed there
        there = pl.Series([moment]).dt.replace_time_zone("UTC").dt.convert_time_zone(zone)
        moment = there.dt.replace_time_zone(None)[0]
    clock = f", {moment:%H:%M}" if moment.hour or moment.minute or moment.second else ""
    return f"{moment.day} {MONTHS[moment.month - 1]} {moment.year}{clock}"


def with_new_rows(
    recipe: dict, files: dict[str, Path], tables: dict[str, pl.LazyFrame | Path], folder: Path
) -> dict[str, str]:
    """The new rows of a table are earlier rows for each other, so they join those that came before. A row that is there
    already counts once: the one with the same match and the same moment. Returns what to know when the two leave a gap."""
    out, first = {}, recipe["first"]
    for name, about in recipe.get("earlier", {}).items():
        before = pl.read_parquet(files[name], glob=False, memory_map=False)
        before = before.drop([core.ROW], strict=False)
        new = tables[first]
        if isinstance(new, Path):
            new = pl.read_parquet(new, glob=False, memory_map=False).drop([core.ROW], strict=False)
        else:  # with the fixes that remove rows, because such a row counted for nobody
            spare = {**recipe["spare"], name: recipe["spare"].get(first, [])}
            new = read_table(name, new, {**recipe, "spare": spare})
        fresh = new.select(before.columns).join(
            before.select(about["same"]).unique(), on=about["same"], how="anti", nulls_equal=True
        )
        path = folder / f"{files[name].stem}-and-new.parquet"
        times = [t for t in recipe.get("times", []) if t["tables"] == [name] and "quiet" in t]
        for time in times if fresh.height and before.height else ():
            begins, end = fresh[time["dated"]].min(), before[time["dated"]].max()
            if begins is None or end is None:
                continue
            gap = (begins - end).total_seconds() if time["dates"] else begins - end
            if gap > time["quiet"]:
                out[name] = (
                    f"The earlier rows of {about['of']} end on {_said(end)}, and the new ones begin on {_said(begins)}. If "
                    f"there were any in between, the figures from earlier rows are out of date. Give a file of {name} "
                    "that has them."
                )
        pl.concat([before, fresh.cast(dict(before.schema))]).write_parquet(path)
        files[name] = path
    return out


def _said(moment: object) -> str:
    if not isinstance(moment, date):
        return f"{moment:,.10g}"
    clock = f", {moment:%H:%M}" if isinstance(moment, datetime) and (moment.hour or moment.minute) else ""
    return f"{moment.day} {MONTHS[moment.month - 1]} {moment.year}{clock}"


def late_words(recipe: dict, files: dict[str, Path]) -> dict[str, str]:
    """A sentence for each table that was matched by time and does not reach from the oldest to the newest new row. Rows
    then find something, but not all that there is."""
    out: dict[str, list[str]] = {}
    for time in recipe.get("times", []):
        if time["tables"][0] in recipe.get("earlier", {}):  # `with_new_rows` speaks for them
            continue
        there = _moments(files, time["tables"], time["dated"])
        now = _moments(files, [time["to"]], time["known_by"])
        if there.is_empty() or now.is_empty():
            continue
        name, to, dates = " and ".join(time["tables"]), time["to"], time["dates"]
        kind = pl.read_parquet_schema(files[time["tables"][0]])[time["dated"]]
        zone = kind.time_zone if isinstance(kind, pl.Datetime) else None
        ends = _moments(files, time["tables"], time["until"], open_end=True) if time.get("until") else there
        end, summary = max(ends[-1], there[-1]), time["repeats"] == "summary"
        result = "their figures may be too low" if summary else "what they get may be out of date"
        if now[-1] - time["delay"] - end > time["quiet"]:
            count, rows = (
                int((now - time["delay"] > end).sum()),
                pl.scan_parquet(files[to], glob=False).select(pl.len()).collect().item(),
            )
            many = f"All {rows:,} rows" if count == rows else f"{count:,} of {rows:,} rows"
            many = f"The row of {to} is" if rows == 1 else f"{many} of {to} are"
            out.setdefault(time["tables"][0], []).append(
                f"{name} ends on {_when(end, dates, zone)}. {many} later, so {result}. Give a file of {name} that reaches up "
                "to the newest row."
            )
        # The last value needs only one earlier row. A summary needs all of them.
        if not summary or (time["rows_back"] and time["back"] is None):
            needed = now[0]
        else:
            needed = time["begins"] if time["back"] is None else now[0] - time["back"]
        needed = max(needed, time["begins"])
        if there[0] - needed > time["quiet"]:
            why = (
                f"rows from {_when(needed, dates, zone)} on are needed"
                if summary
                else f"some rows of {to} are older"
            )
            out.setdefault(time["tables"][0], []).append(
                f"{name} begins on {_when(there[0], dates, zone)}, but {why}, so {'some figures may be too low' if summary else 'they may get nothing'}."
            )
    return {name: " ".join(dict.fromkeys(words)) for name, words in out.items()}


def match_words(
    recipe: dict, now: dict[str, int], rows: int, late: dict[str, str] | None = None
) -> dict[str, str]:
    """A sentence for each table in which clearly more rows find nothing than at training. Refuses when none finds
    anything and that cannot be chance: the columns that connect the tables are then written in another way."""
    out, first = {}, recipe["first"]
    for name, count in now.items():
        before, of = recipe.get("unmatched", {}).get(name, (0, 0))
        if not rows or not of:
            continue
        usual, share = (before + 1) / (of + 2), count / rows
        if name in recipe.get("earlier", {}):
            chance = (usual * (1 - usual) * (1 / rows + 1 / of)) ** 0.5
            if share - usual > max(0.05, 3 * chance):
                out[name] = (
                    f"{count:,} of {rows:,} rows of {first} have no earlier row: {share:.0%}, and at training "
                    f"{before / of:.0%}. If they are not the first ones, the history is missing. Give a file of {name} that "
                    "has it."
                )
            continue
        if count >= rows and usual**rows < 0.01:
            if late and name in late:
                raise PipelineError(f"No row of {first} finds anything in {name}. {late[name]}", "sources")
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
    apart = with_new_rows(recipe, files, tables, folder)
    out = folder / "together.parquet"
    combine(recipe, files, out)
    if recipe.get("each") and pl.scan_parquet(out, glob=False).select(pl.len()).collect().item() != rows:
        raise PipelineError(
            f"Some rows of {recipe['first']} have no row or several after the tables are put together, so nobody could "
            "see which answer belongs to which row. Set a column that names the rows as the id, and train again.",
            "sources",
        )
    if said is not None:
        if column := equal_places(recipe, files, folder):
            raise PipelineError(EQUAL.format(column), "sources")
        if words := moment_words(recipe, files):
            said[MOMENT] = " ".join(words)
        late = late_words(recipe, files)
        for name, words in match_words(recipe, unmatched(recipe, files, out, rows), rows, late).items():
            late[name] = f"{late[name]} {words}" if name in late else words
        said |= late
        for name, words in apart.items():
            said[name] = f"{said[name]} {words}" if name in said else words
    return out
