"""Two tables beside each other, such as this month and last month: which columns differ by more than chance, and which
rows are new, gone or changed."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import numpy as np
import polars as pl
import scipy  # its parts load when they are first used

from . import codes, locked, samples, sql, store_files
from . import data as tables
from . import portable as core
from .links import _codes
from .portable import ROW, PipelineError
from .project import Progress, Store, check_name, silent
from .registry import _psi

SHIFT = 0.1  # below this a shift is small, however sure it is
BLANKER = 0.05  # so much more of the rows blank, or less
SURE = 0.05  # shared by all columns: one in twenty tables without a change shows one
PIECES = 10
LABELS = 30
FEWEST = 5  # rows that a part must expect in both tables
SHOWN = 20  # rows of each kind that the page shows
PAIRS = 12  # columns tried beside an id, such as a visit, before rows count as impossible to match

KINDS = {"new": "only in the new", "gone": "only in the old", "changed": "changed"}


def compare(
    store: Store, table: str, other: str, by: list[str] | None = None, *, progress: Progress = silent
) -> dict:
    """What is different in `table` since `other`. `by` names the columns that say which row is which; without it, a
    column that names the rows of both is looked for. Locked test rows of either table are in neither."""
    if table == other:
        raise PipelineError("Choose two different tables.", "usage")
    for one in (table, other):
        tables.wait_for_yes(store, one)
    progress("Reading both tables")
    scope, before = (tables.scoped_scan(store, t)[1] for t in (table, other))
    there, then = _stored(store, table).collect_schema(), _stored(store, other).collect_schema()
    shared = [c for c in there if c in then and c != ROW]
    if not shared:
        raise PipelineError(f"{table} and {other} have no column with the same name.", "usage")
    _one_clock(store, table, other, there, then)
    progress("Comparing the columns")
    columns = _columns(store, (table, there), (other, then), shared)
    progress("Matching the rows")
    rows, note = _rows(store, table, other, by)
    changed = [c["column"] for c in columns if c["status"] == "changed"]
    found = {
        "table": table,
        "other": other,
        "scopes": {table: scope["note"], other: before["note"]},
        "columns": columns,
        "changed": changed,
        "rows": rows,
        "notes": [note] if note else [],
    }
    return found | {"text": _in_words(found)}


def _stored(store: Store, table: str) -> pl.LazyFrame:
    """The rows to explore with their exact values and zones, for whatever is kept or compared value by value."""
    path, hidden, _ = tables.scoped_file(store, table)
    return store_files.scan(path, exact=True).drop(set(hidden) - {ROW})


def _one_clock(store: Store, table: str, other: str, there: pl.Schema, then: pl.Schema) -> None:
    """Refuse values that do not measure the same, see `data.same_measure`."""
    same = [
        c
        for c in there
        if c in then
        and (
            (there[c] == pl.Datetime and then[c] == pl.Datetime)
            or (there[c].is_float() and then[c].is_float())
        )
    ]
    tables.same_measure(store, (((table, c), (other, c)) for c in same))


# ---------------------------------------------------------------- columns


@dataclass
class _Two:
    """One column in both tables, with who each row belongs to, or None where every row counts by itself."""

    new: pl.Series
    old: pl.Series
    who_new: np.ndarray | None
    who_old: np.ndarray | None


def _family(kind: pl.DataType) -> str:
    if kind == pl.Boolean:
        return "yes or no"
    if kind == pl.Time:
        return "times of day"
    return "numbers" if kind.is_numeric() else "dates" if kind.is_temporal() else "text"


def _columns(store: Store, one: tuple, two: tuple, shared: list[str]) -> list[dict]:
    (table, there), (other, then) = one, two
    out = [
        {"column": c, "status": "new", "text": f"Only in {table}."}
        for c in there
        if c not in then and c != ROW
    ]
    out += [
        {"column": c, "status": "gone", "text": f"Only in {other}."}
        for c in then
        if c not in there and c != ROW
    ]
    a = samples.some_rows(store, table, shared, samples.ROWS)
    b = samples.some_rows(store, other, shared, samples.ROWS)
    people = [_people(store, t, df, shared) for t, df in ((table, a), (other, b))]
    # Repeated rows of one person count less in either table, whoever noticed it.
    person = next((p for p in people if p), None)
    who = [_codes_of(df[person]) if person else None for df in (a, b)]
    roles = store.table_entry(table)["roles"]
    counters = {*tables.row_numbers(store, table), *tables.row_numbers(store, other)}
    sure = SURE / len(shared)
    for c in shared:
        kinds = _family(there[c]), _family(then[c])
        if kinds[0] != kinds[1]:
            out.append(
                {"column": c, "status": "changed", "text": f"It holds {kinds[0]} now, {kinds[1]} before."}
            )
        elif c == person or c in counters or roles.get(c) == "id" or tables.names_rows(c):
            out.append({"column": c, "status": "names rows", "text": "It says which row is which."})
        else:
            judge = _dates if kinds[0] == "dates" else _judge
            both = _Two(a[c], b[c], *who)
            out.append({"column": c} | judge(both, sure, codes.codes_of(store, table).get(c)))
    order = ("changed", "new", "gone", "same", "dates", "names rows")
    return sorted(out, key=lambda r: (order.index(r["status"]), -(r.get("shift") or 0)))


def _people(store: Store, table: str, df: pl.DataFrame, shared: list[str]) -> str | None:
    """Who the rows belong to. Three people are enough here: an id that repeats at all is no name of a row."""
    person = tables.person_of(store, table, df.lazy())
    if person:
        return person if person in shared else None
    named = [c for c in shared if tables.names_things(c) and not df[c].dtype.is_float()]
    named = [c for c in named if not tables.counts_things(df.lazy(), c)]
    several = {c: df[c].count() / max(df[c].drop_nulls().n_unique(), 1) for c in named}
    return next((c for c, rows in several.items() if rows >= 3 and df[c].drop_nulls().n_unique() >= 3), None)


def _codes_of(column: pl.Series) -> np.ndarray:
    """A number for everybody. Rows without an id each stand for themselves."""
    who = column.cast(pl.String).rank("dense").cast(pl.Int64).fill_null(0).to_numpy().copy()
    alone = who == 0
    who[alone] = who.max(initial=0) + 1 + np.arange(alone.sum())
    return _codes(who)


def _counting(part: np.ndarray, parts: int, who: np.ndarray | None) -> float:
    """How many rows the shares of these parts rest on. Rows of one person say much the same, so ten visits of one
    person can count as little as one: the spread of the shares between people says how little."""
    n = len(part)
    if who is None or not n:
        return n
    own = _codes(who)
    people = own.max() + 1
    if people < 2:
        return 1
    sizes = np.bincount(own, minlength=people)
    share = np.bincount(part, minlength=parts) / n
    several = 0.0
    for k in range(parts):
        if share[k]:
            off = np.bincount(own, part == k, minlength=people) - share[k] * sizes
            several += (off**2).sum() / n / share[k]
    several *= people / (people - 1) / max(parts - 1, 1)
    return n / max(several, 1)


def _tenths(both: _Two, who: list[np.ndarray | None]) -> tuple[np.ndarray, np.ndarray, list[str]] | None:
    """Which part of the numbers of both tables every value is in. Fewer than ten where the rows are few."""
    a, b = (core._as_float(s.drop_nulls()) for s in (both.new, both.old))
    a, b = a[np.isfinite(a)], b[np.isfinite(b)]
    if not len(a) or not len(b):
        return None
    # Each table counts the same, or a much longer one would decide where the parts are.
    less = min(len(a), len(b), 10_000)
    pool = np.concatenate([np.quantile(x, np.linspace(0, 1, less)) for x in (a, b)])
    pieces = PIECES
    while True:
        edges = np.unique(np.quantile(pool, np.linspace(0, 1, pieces + 1)[1:-1]))
        one, two = np.searchsorted(edges, a), np.searchsorted(edges, b)
        count = min(_counting(x, len(edges) + 1, w) for x, w in zip((one, two), who, strict=True))
        fits = int(np.clip(count // FEWEST, 2, PIECES))
        if fits >= pieces:
            return one, two, []
        pieces = fits


def _labelled(both: _Two) -> tuple[np.ndarray, np.ndarray, list[str]] | None:
    """The place of every label in the list of the most frequent ones, and one place for all others."""
    a, b = (s.drop_nulls().cast(pl.String) for s in (both.new, both.old))
    if not len(a) or not len(b):
        return None
    counts = pl.concat([a.alias("v"), b.alias("v")]).value_counts(sort=True)
    names = counts.sort(["count", "v"], descending=[True, False])["v"].head(LABELS).to_list()
    places = {v: i for i, v in enumerate(names)}
    one, two = (
        x.replace_strict(places, default=len(names), return_dtype=pl.Int64).to_numpy() for x in (a, b)
    )
    return one, two, names


def _joined(one: np.ndarray, two: np.ndarray, count: float) -> tuple[np.ndarray, np.ndarray, int]:
    """Parts of which either table expects under `FEWEST` rows go together. The rows of a table count as `count`."""
    k = int(max(one.max(), two.max())) + 1
    both = np.bincount(one, minlength=k) + np.bincount(two, minlength=k)
    small = both * count / (len(one) + len(two)) < FEWEST
    if small.sum() == 1 and k > 1:  # with the next smallest one
        small[np.argmin(np.where(small, np.inf, both))] = True
    to = np.where(small, 0, np.cumsum(~small) - (~small) + small.any())
    return to[one], to[two], int(to.max()) + 1


def _by_chance(sure: float, free: int, who: list[np.ndarray | None]) -> float:
    """What chance stays under. With rows of a few people, how much they differ is itself a guess."""
    if who[0] is None:
        return float(scipy.stats.chi2.isf(sure, free))
    people = sum(len(np.unique(w)) for w in who)
    return float(scipy.stats.f.isf(sure, free, max(people - 2, 1))) * free


def _judge(both: _Two, sure: float, entry: dict | None) -> dict:
    """Whether the values, the labels or the blanks of one column moved by more than chance explains."""
    out: dict = {"status": "same", "shift": None, "limit": None}
    blank = [float(s.null_count() / max(len(s), 1)) for s in (both.new, both.old)]
    out |= {"blank": blank[0], "blank_before": blank[1]}
    said = []
    if both.new.dtype.is_numeric():
        present = [s.is_not_null() & s.cast(pl.Float64).is_finite() for s in (both.new, both.old)]
    else:
        present = [s.is_not_null() for s in (both.new, both.old)]
    who = [
        None if w is None else w[p.fill_null(False).to_numpy()]
        for w, p in zip((both.who_new, both.who_old), present, strict=True)
    ]
    found = _tenths(both, who) if both.new.dtype.is_numeric() else _labelled(both)
    if found:
        one, two, names = found
        a, b, parts = one, two, int(max(one.max(), two.max())) + 1
        if names:
            a, b, parts = _joined(a, b, min(_counting(x, parts, w) for x, w in zip((a, b), who, strict=True)))
        shares = [np.bincount(x, minlength=parts) / len(x) for x in (a, b)]
        weight = [1 / _counting(x, parts, w) for x, w in zip((a, b), who, strict=True)]
        shift = _psi(shares[1], shares[0]) if parts > 1 else 0.0
        limit = SHIFT
        if parts > 1:
            limit = max(SHIFT, _by_chance(sure, parts - 1, who) * sum(weight))
        out |= {"shift": shift, "limit": limit}
        if names:
            out["labels"], fresh = _labels(one, two, names, who, sure)
            if fresh:
                said.append(_fresh(fresh, entry))
            if shift > limit:
                said.append(_moved(out["labels"], entry))
        else:
            middle = [float(np.median(core._as_float(s.drop_nulls()))) for s in (both.new, both.old)]
            out |= {"middle": middle[0], "middle_before": middle[1]}
            if shift > limit:
                same = f"{middle[0]:.4g}" == f"{middle[1]:.4g}"
                said.append(
                    f"The median is {middle[0]:.4g} as before, but the values are spread in another way."
                    if same
                    else f"The median is {middle[0]:.4g} now, {middle[1]:.4g} before."
                )
    if gap := _blanks(both, blank, sure):
        said.insert(0, gap)
    return (
        out
        | {"text": " ".join(said) or "No more different than chance explains."}
        | ({"status": "changed"} if said else {})
    )


def _blanks(both: _Two, blank: list[float], sure: float) -> str | None:
    if abs(blank[0] - blank[1]) < BLANKER:
        return None
    sides = zip((both.new, both.old), (both.who_new, both.who_old), strict=True)
    counts = [_counting(s.is_null().cast(pl.Int64).to_numpy(), 2, w) for s, w in sides]
    share = (blank[0] * counts[0] + blank[1] * counts[1]) / sum(counts)
    error = np.sqrt(share * (1 - share) * (1 / counts[0] + 1 / counts[1]))
    who = [both.who_new, both.who_old]
    if min(counts) < FEWEST or abs(blank[0] - blank[1]) <= np.sqrt(_by_chance(sure, 1, who)) * error:
        return None
    return f"{blank[0]:.0%} is blank now, {blank[1]:.0%} before."


def _labels(one, two, names, who, sure) -> tuple[list[dict], list[tuple[str, int, bool]]]:
    """The share of each label in both tables, and labels that only one of them has although chance would have given
    some to the other."""
    k = len(names) + 1
    now, then = np.bincount(one, minlength=k), np.bincount(two, minlength=k)
    out = [
        {"label": name, "share": float(now[i] / len(one)), "before": float(then[i] / len(two))}
        for i, name in enumerate(names)
    ]
    out.sort(key=lambda r: -abs(r["share"] - r["before"]))
    fresh = []
    everyone = [len(x) if w is None else len(np.unique(w)) for x, w in zip((one, two), who, strict=True)]
    for i, name in enumerate(names):
        if bool(now[i]) == bool(then[i]):
            continue
        here = 0 if now[i] else 1
        places, own = ((one, who[0]), (two, who[1]))[here]
        having = int((places == i).sum()) if own is None else len(np.unique(own[places == i]))
        # That everybody with this label is in one table, when it does not matter which one they are in.
        if (everyone[here] / sum(everyone)) ** having < sure / len(names):
            fresh.append((name, int([now, then][here][i]), here == 0))
    return out, fresh


def _name(entry: dict | None, label: str) -> str:
    return codes.name_of(entry, label) if entry else label


def _fresh(fresh: list[tuple[str, int, bool]], entry: dict | None) -> str:
    said = []
    for words, new in (("New", True), ("Gone", False)):
        names = [_name(entry, n) for n, _, first in fresh if first == new]
        if names:
            more = f" and {len(names) - 3} more" if len(names) > 3 else ""
            said.append(f"{words}: {', '.join(names[:3])}{more}.")
    return " ".join(said)


def _moved(labels: list[dict], entry: dict | None) -> str:
    first = labels[0]
    return f"{_name(entry, first['label'])} is {first['share']:.0%} now, {first['before']:.0%} before."


def _dates(both: _Two, sure: float, entry: dict | None) -> dict:
    """Dates of a newer table are later. That is no change, but which dates it holds is good to know."""
    said = []
    for column in (both.new, both.old):
        first, last = column.min(), column.max()
        said.append("none" if first is None else f"{str(first)[:10]} to {str(last)[:10]}")
    return {"status": "dates", "text": f"{said[0]} now, {said[1]} before."}


# ---------------------------------------------------------------- rows


def _plain(there: pl.Schema, then: pl.Schema, own: pl.Schema, column: str) -> pl.Expr:
    """The same value reads the same in both tables, also when one of them holds 5 and the other 5.0, a time as text, or
    the same moment in another zone. `own` are the types of the table that is read."""
    kinds, value = (there[column], then[column]), pl.col(column).alias(column)
    if all(k.is_numeric() for k in kinds):
        return value.cast(pl.Float64)
    if kinds[0] == kinds[1]:
        return value
    if pl.Time in kinds and pl.String in kinds:
        return core.clock(column, own[column]).alias(column)
    zones = [getattr(k, "time_zone", None) for k in kinds]
    if all(zones):
        return value.dt.convert_time_zone(zones[0])
    if any(zones) and zones[0 if own is there else 1]:
        value = value.dt.replace_time_zone(None)
    return value if all(isinstance(k, pl.Datetime) for k in kinds) else value.cast(pl.String)


def _names_each(lf: pl.LazyFrame, columns: list[str]) -> bool:
    """Whether no two rows, and no row without a value, have the same values in these columns."""
    total, bare, different = (
        lf.select(
            pl.len(),
            bare=pl.any_horizontal(pl.col(c).is_null() for c in columns).sum(),
            different=pl.struct(columns).n_unique(),
        )
        .collect(engine="streaming")
        .row(0)
    )
    return not bare and different == total


def _key(store: Store, table: str, other: str, new, old, shared: list[str]) -> list[str] | None:
    """The column that names the rows of both tables, or an id together with a second column such as the visit."""
    roles = store.table_entry(table)["roles"]
    there, counters = (
        new.collect_schema(),
        {*tables.row_numbers(store, table), *tables.row_numbers(store, other)},
    )
    ids = [
        c for c in shared if c not in counters and (roles.get(c) in ("id", "group") or tables.names_things(c))
    ]
    ids.sort(key=lambda c: roles.get(c) != "id")
    for column in ids:
        if _names_each(new, [column]) and _names_each(old, [column]):
            return [column]
    beside = [c for c in shared if c not in ids and c not in counters]
    beside = [c for c in beside if not there[c].is_float() and not there[c].is_decimal()]
    for column in ids:
        for second in beside[:PAIRS]:
            if _names_each(new, [column, second]) and _names_each(old, [column, second]):
                return [column, second]
    return None


def _left_out(store: Store, table: str, key: list[str]) -> pl.LazyFrame | None:
    """The names of the rows of a table that no comparison may show: its locked test rows."""
    if not tables.lock_of(store, table):
        return None
    whole = store_files.scan(tables.view_path(store, table), exact=True)
    return whole.join(tables.scoped_scan(store, table)[0].select(ROW), on=ROW, how="anti").select(key)


@dataclass
class _Match:
    key: list[str]
    columns: list[str]  # that both have, without the key
    new: pl.LazyFrame
    old: pl.LazyFrame
    left_out: int

    @property
    def pairs(self) -> pl.LazyFrame:
        """Rows that both tables have, those of the old one under other names."""
        old = self.old.rename({c: _was(c) for c in [*self.columns, ROW]})
        return self.new.join(old, on=self.key, how="inner")

    def differs(self) -> dict[str, pl.Expr]:
        out, schema = {}, self.new.collect_schema()
        for c in self.columns:
            a, b = pl.col(c), pl.col(_was(c))
            other = a.ne_missing(b)
            if schema[c].is_float():  # the last digits differ from program to program
                near = (a - b).abs() <= 1e-9 * pl.max_horizontal(a.abs(), b.abs())
                other = other & ~near.fill_null(False)
            out[c] = other
        return out


def _was(column: str) -> str:
    return f"__was {column}"


def _match(store: Store, table: str, other: str, by: list[str] | None) -> _Match | str:
    """Both tables with their rows by name, or why that cannot be."""
    new, old = _stored(store, table), _stored(store, other)
    there, then = new.collect_schema(), old.collect_schema()
    shared = [c for c in there if c in then and c != ROW]
    if by:
        for column in by:
            if column not in shared:
                raise PipelineError(f"No column named {column} in both tables.", "column_missing")
        for name, lf in ((table, new), (other, old)):
            if not _names_each(lf, by):
                raise PipelineError(
                    f"{' and '.join(by)} is blank or the same in several rows of {name}, so it does not say which row "
                    "is which. Add a second column, such as the visit.",
                    "usage",
                )
    key = by or _key(store, table, other, new, old, shared)
    if not key:
        return (
            "No column names each row in both tables, so new, gone and changed rows cannot be counted. Say which "
            "columns do."
        )
    new = new.select(ROW, *(_plain(there, then, there, c) for c in shared))
    old = old.select(ROW, *(_plain(there, then, then, c) for c in shared))
    apart = [
        lf.select(_plain(there, then, own, c) for c in key)
        for name, own in ((table, there), (other, then))
        if (lf := _left_out(store, name, key)) is not None
    ]
    gone = 0
    if apart:
        names = pl.concat([a.collect() for a in apart]).unique()
        counts = [
            lf.join(names.lazy(), on=key, how="semi").select(pl.len()).collect().item() for lf in (new, old)
        ]
        gone = max(counts)
        new, old = (lf.join(names.lazy(), on=key, how="anti") for lf in (new, old))
    return _Match(key, [c for c in shared if c not in key], new, old, gone)


def _rows(store: Store, table: str, other: str, by: list[str] | None) -> tuple[dict | None, str | None]:
    match = _match(store, table, other, by)
    if isinstance(match, str):
        return None, match
    key, differs = match.key, match.differs()
    new = match.new.join(match.old, on=key, how="anti")
    gone = match.old.join(match.new, on=key, how="anti")
    some = pl.any_horizontal(differs.values()) if differs else pl.lit(False)
    pairs = match.pairs.select(
        *key,
        *match.columns,
        *(_was(c) for c in match.columns),
        *(e.alias(f"__is {c}") for c, e in differs.items()),
    ).with_columns(__some=some if not differs else pl.any_horizontal(f"__is {c}" for c in differs))
    both, changed, *each = (
        pairs.select(
            pl.len(), pl.col("__some").sum().alias("n"), *(pl.col(f"__is {c}").sum() for c in differs)
        )
        .collect(engine="streaming")
        .row(0)
    )
    counts = {
        "new": new.select(pl.len()).collect(engine="streaming").item(),
        "gone": gone.select(pl.len()).collect(engine="streaming").item(),
        "changed": changed or 0,
    }
    if not both:
        return None, f"No {' and '.join(key)} is in both tables, so these are different rows."
    per = sorted(((c, n) for c, n in zip(differs, each, strict=True) if n), key=lambda p: -p[1])
    result = {"by": key, **counts, "same": both - counts["changed"]}
    result["columns"] = [{"column": c, "rows": n} for c, n in per]
    result["left_out"] = match.left_out
    result["examples"] = {
        "new": tables.json_rows(new.sort(key).head(SHOWN).drop(ROW).collect()),
        "gone": tables.json_rows(gone.sort(key).head(SHOWN).drop(ROW).collect()),
        "changed": _changes(pairs.filter("__some").sort(key).head(SHOWN).collect(), key, list(differs)),
    }
    note = None
    if match.left_out:
        note = (
            f"{match.left_out:,} rows are left out, because they are locked test rows in one of the tables."
        )
    return result, note


def _changes(df: pl.DataFrame, key: list[str], columns: list[str]) -> list[dict]:
    """Every row with only what is different in it."""
    out = []
    for row in tables.json_rows(df):
        cells = [{"column": c, "now": row[c], "before": row[_was(c)]} for c in columns if row[f"__is {c}"]]
        out.append({"row": {c: row[c] for c in key}, "cells": cells})
    return out


def _in_words(found: dict) -> str:
    rows, changed = found["rows"], found["changed"]
    compared = sum(c["status"] in ("changed", "same") for c in found["columns"])
    if changed:
        more = f" and {len(changed) - 3} more" if len(changed) > 3 else ""
        said = [f"{len(changed)} of {compared} columns changed: {', '.join(changed[:3])}{more}."]
    else:
        said = ["No column changed by more than chance explains."]
    if rows:
        parts = [f"{rows['new']:,} new", f"{rows['gone']:,} gone", f"{rows['changed']:,} changed"]
        said.append(f"Rows by {' and '.join(rows['by'])}: {', '.join(parts)}, {rows['same']:,} the same.")
        if rows["columns"]:
            most = [f"{c['column']} in {c['rows']:,}" for c in rows["columns"][:3]]
            said.append(f"Most often {', '.join(most)}.")
    return " ".join(said)


def keep(store: Store, table: str, other: str, which: str, name: str, by: list[str] | None = None) -> dict:
    """The rows that are only in the new table, only in the old one, or changed, as a table. Changed rows also hold
    the values from before."""
    if which not in KINDS:
        raise PipelineError("which must be new, gone or changed.", "usage")
    name = check_name(name, "table name")
    if name in store.manifest()["tables"]:
        raise PipelineError(f"There is already a table named '{name}'. Choose another name.", "exists")
    _one_clock(store, table, other, *(_stored(store, t).collect_schema() for t in (table, other)))
    match = _match(store, table, other, by)
    if isinstance(match, str):
        raise PipelineError(match, "usage")
    source = other if which == "gone" else table
    whole = _stored(store, source)
    if which == "changed":
        differs, pairs = match.differs(), match.pairs
        pairs = pairs.filter(pl.any_horizontal(differs.values()) if differs else pl.lit(False))
        found = pairs.select(e.any().alias(c) for c, e in differs.items()).collect()
        different = [c for c in differs if found[c][0]]
        taken = {*whole.collect_schema()}
        names = {}
        for c in different:
            names[c] = f"{c} before"
            while names[c] in taken:
                names[c] += "_"
            taken.add(names[c])
        before = pairs.select(ROW, _old=pl.col(_was(ROW)))
        old = _stored(store, other).select(
            pl.col(ROW).alias("_old"), *(pl.col(c).alias(n) for c, n in names.items())
        )
        rows = whole.join(before, on=ROW, how="inner").join(old, on="_old", how="inner").drop("_old")
    else:
        one, two = (match.old, match.new) if which == "gone" else (match.new, match.old)
        rows = whole.join(one.join(two, on=match.key, how="anti").select(ROW), on=ROW, how="semi")
    kept = rows.sort(ROW).drop(ROW).collect()
    if not kept.height:
        raise PipelineError(
            f"No rows are {KINDS[which]} table.".replace(" changed table", " changed"), "empty"
        )

    def fetch(work: Path) -> tuple[Path, dict]:
        file = store_files.write(store, kept, work / "source")
        title = f"rows of {source} that are {which} compared with {table if which == 'gone' else other}"
        meta = tables.new_meta(title, store_files.rows_sha256(file), file.stat().st_size, {}, [])
        meta["source"]["origins"] = sql._origins(store, [table, other])
        if without := sql._without(store, [table, other]):
            meta["source"]["without"] = without
        if locked.came_prepared(store, [table, other]):
            meta["source"]["after_prepared"] = True
        return file, meta

    entry, types = store.table_entry(source), tables.table_types(store, source)
    labels = {
        c: t
        for c, t in types.items()
        if t in core.WORD_TYPES | core.YES_NO_TYPES | {*core.LENGTHS} and c in kept.columns
    }
    defaults = {"types": labels, "roles": {c: r for c, r in entry["roles"].items() if c in kept.columns}}
    defaults["codes"] = {c: e for c, e in entry.get("codes", {}).items() if c in kept.columns}
    made = tables.add_table(store, name, fetch, options={}, defaults=defaults)
    return {"table": name, "rows": made["rows"], "columns": len(made["columns"])}
