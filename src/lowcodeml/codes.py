"""Names for codes: "Phase III" where the table holds 3. Charts and tables say the name. Sums, SQL, models and answers
use the code, so no number changes when a name is given."""

from __future__ import annotations

import re
import shutil
from collections.abc import Iterable
from pathlib import Path
from typing import Any

import polars as pl

from . import by_place
from . import data as tables
from .portable import ROW, PipelineError
from .project import Store

KINDS = {
    "steps": "Steps on a scale, in the order of the codes",
    "labels": "Labels without an order",
    "amounts": "Amounts, so the column stays a number",
}
MOST_NAMES = 200
LONGEST = 200  # letters of a name or a title

# What the columns of a file with names are called, in small letters.
_COLUMN = ("column", "variable", "field", "variable / field name", "field_name")
_CODE = ("code", "value")
_NAME = ("name", "label", "meaning")
_REDCAP = (
    ("variable / field name", "field_name"),
    ("choices, calculations, or slider labels", "select_choices_or_calculations"),
)
_REDCAP_TYPE, _REDCAP_TITLE = ("field type", "field_type"), ("field label", "field_label")


def codes_of(store: Store, table: str) -> dict[str, dict]:
    """The columns of a table that have names for their codes: `title`, `kind` and `names`, from code to name."""
    return store.table_entry(table).get("codes", {})


def kept_for(store: Store, table: str, columns: Iterable[str]) -> dict:
    """The names that a run keeps, so that its answers can be read when the table is gone: `{"codes": …}` or nothing."""
    known = codes_of(store, table) if table in store.manifest()["tables"] else {}
    found = {c: known[c] for c in dict.fromkeys(columns) if c in known}
    return {"codes": found} if found else {}


def is_label(store: Store, table: str, column: str) -> bool:
    """Whether somebody said that the numbers of this column are codes and not amounts."""
    return codes_of(store, table).get(column, {"kind": "amounts"})["kind"] != "amounts"


def name_of(entry: dict, code: Any) -> str:
    """The name of one code, or the code itself when it has none."""
    return entry["names"].get(_text(code), _text(code))


def beside(entry: dict, code: Any) -> str:
    """A code for a table, where both count: `Phase III (3)`."""
    said = entry["names"].get(_text(code))
    return f"{said} ({_text(code)})" if said is not None else _text(code)


def named(
    lf: pl.LazyFrame, codes: dict[str, dict], columns: list[str | None], *, in_order: bool = False
) -> pl.LazyFrame:
    """The rows with names in place of the codes in these columns. This is the one place that does it.

    Steps on a scale keep the order of their codes. Labels do not, unless `in_order` asks for it. A code without a
    name stands as it is. Amounts stay numbers."""
    schema, new = lf.collect_schema(), []
    for column in dict.fromkeys(columns):
        entry = codes.get(column or "")
        if not entry or column not in schema or entry["kind"] == "amounts":
            continue
        found = lf.select(pl.col(column).unique()).collect(engine="streaming")[column].drop_nulls().sort()
        places = {code: i for i, code in enumerate(entry["names"])}
        old = found.to_list()
        if not schema[column].is_numeric():  # words have the order in which they were named
            old.sort(key=lambda v: places.get(_text(v), len(places)))
        said = [name_of(entry, v) for v in old]
        given = set(entry["names"].values())
        said = [
            f"{s} ({s})" if s in given and _text(v) not in entry["names"] else s
            for v, s in zip(old, said, strict=True)
        ]
        if not old:
            continue
        kind = pl.Enum(said) if in_order or entry["kind"] == "steps" else pl.String
        new.append(pl.col(column).replace_strict(old, said, return_dtype=kind))
    return lf.with_columns(new) if new else lf


def codes_for(entry: dict | None, values: list) -> list:
    """The codes behind what a person chose in a chart. A value that is no name is a code already."""
    back = {name: code for code, name in (entry or {}).get("names", {}).items()}
    return [back.get(str(v), v) for v in values]


def say(known: dict[str, dict], column: str, values: list[str]) -> list[str]:
    """Labels of a column as they are said in an answer. The work before it is done with the codes."""
    entry = known.get(column)
    return [name_of(entry, v) for v in values] if entry else list(values)


def say_labels(known: dict[str, dict], labels: dict[str, str]) -> dict[str, str]:
    """`{column: label}` with names for the codes."""
    return {c: say(known, c, [v])[0] for c, v in labels.items()}


def ask_labels(known: dict[str, dict], labels: dict[str, str] | None) -> dict[str, str] | None:
    """`{column: label}` as a person gives it, by name or by code, with the codes."""
    return {c: codes_for(known.get(c), [v])[0] for c, v in labels.items()} if labels else labels


def to_name(store: Store, table: str, column: str, search: str = "") -> dict:
    """What the dialog shows: every code with its rows and its name, and the other columns with the same codes."""
    lf, _ = tables.scoped_scan(store, table)
    schema, known = lf.collect_schema(), codes_of(store, table)
    _check_column(store, table, lf, column)
    sizes = lf.group_by(column).agg(rows=pl.len()).drop_nulls(column).sort(column).collect(engine="streaming")
    entry = known.get(column, {"title": "", "kind": "steps", "names": {}})
    mine = {_text(v) for v in sizes[column]}
    extra = [c for c in entry["names"] if c not in mine]  # named, and in no row now
    codes = [
        {"code": _text(v), "rows": n, "name": entry["names"].get(_text(v), "")} for v, n in sizes.iter_rows()
    ]
    codes += [{"code": c, "rows": 0, "name": entry["names"][c]} for c in extra]
    alike = []
    roles = store.table_entry(table)["roles"]
    others = [
        c
        for c, dtype in schema.items()
        if c not in (column, ROW)
        and dtype == schema[column]
        and roles.get(c) != "id"
        and not tables.names_rows(c)
    ]
    if others and 1 < len(mine) <= MOST_NAMES:
        few = lf.select(pl.col(others).drop_nulls().unique().head(len(mine) + 1).implode()).collect(
            engine="streaming"
        )
        for other in others:
            theirs = {_text(v) for v in few[other][0]}
            if len(theirs) > 1 and theirs <= mine:
                alike.append(other)
    return {
        "column": column,
        "title": entry.get("title", ""),
        "kind": entry["kind"],
        "codes": codes,
        "alike": alike,
        "kinds": KINDS,
        "named": column in known,
    }


def set_names(
    store: Store,
    table: str,
    names: dict[str, dict | None],
    *,
    revision: int | None = None,
    by: str | None = None,
) -> dict:
    """Names for the codes of columns. For each column either `{code: name}`, or `{"names": {code: name}, "title": …,
    "kind": "steps" | "labels" | "amounts"}`, or None to take its names away."""
    lf, _ = tables.scoped_scan(store, table)
    ready = {}
    for column, given in names.items():
        if given is None:
            _known(lf, column)
            ready[column] = None
            continue
        _check_column(store, table, lf, column)
        ready[column] = _entry(column, given, codes_of(store, table).get(column), lf.collect_schema()[column])
    return _keep(store, table, ready, revision, by)


def _keep(
    store: Store, table: str, ready: dict[str, dict | None], revision: int | None, by: str | None
) -> dict:
    before = codes_of(store, table)
    after = {c: e for c, e in {**before, **ready}.items() if e and e["names"]}

    def change(manifest: dict) -> None:
        entry = manifest["tables"][table]
        entry.pop("codes", None)
        if after:
            entry["codes"] = after

    if after != before:
        store.update(change, revision)
        columns = [c for c in {*before, *after} if before.get(c) != after.get(c)]
        store.audit("names for codes", table=table, columns=sorted(columns), **({"by": by} if by else {}))
    return {"codes": after}


def _entry(column: str, given: dict, old: dict | None, dtype: pl.DataType) -> dict:
    full = isinstance(given.get("names"), dict)
    if full and (unknown := given.keys() - {"names", "title", "kind"}):
        raise PipelineError(f"Unknown setting of names: {', '.join(sorted(unknown))}.")
    old = old or {}
    kind = (given.get("kind") if full else None) or old.get("kind", "steps")
    if kind not in KINDS:
        raise PipelineError(f"kind must be one of: {', '.join(KINDS)}.")
    title = str(
        (given.get("title") if full else None) or ("" if full and "title" in given else old.get("title", ""))
    ).strip()
    names = {}
    for code, name in (given["names"] if full else given).items():
        said = " ".join(str(name if name is not None else "").split())
        if not said:
            continue
        key = _text(code).strip()
        if dtype.is_integer():
            if not re.fullmatch(r"[+-]?\d+(\.0*)?", key):
                raise PipelineError(f"'{key}' is not a code of {column}, which holds whole numbers.")
            key = str(int(key.partition(".")[0]))
        if len(said) > LONGEST:
            raise PipelineError(f"The name of {key} has more than {LONGEST} letters. Shorten it.")
        names[key] = said
    if dtype.is_integer():
        names = dict(sorted(names.items(), key=lambda item: int(item[0])))
    if len(names) > MOST_NAMES:
        raise PipelineError(f"{column} has {len(names):,} names. A column can have at most {MOST_NAMES}.")
    if len(title) > LONGEST:
        raise PipelineError(f"The title of {column} has more than {LONGEST} letters. Shorten it.")
    seen: dict[str, str] = {}
    for code, said in names.items():
        if said in seen:
            raise PipelineError(
                f"{seen[said]} and {code} of {column} are both called '{said}', so charts could not tell them apart. "
                "Give them different names, or replace one code by the other in a cleaning step."
            )
        if said in names and said != code:
            raise PipelineError(
                f"{code} of {column} is called '{said}', which is another code. Choose another name."
            )
        seen[said] = code
    return {"title": title, "kind": kind, "names": names}


def _known(lf: pl.LazyFrame, column: str) -> None:
    if column == ROW or column not in lf.collect_schema():
        raise PipelineError(f"No column named '{column}'.", "column_missing")


def _check_column(store: Store, table: str, lf: pl.LazyFrame, column: str) -> None:
    if why := _refused(store, table, lf, column):
        raise PipelineError(why)


def _refused(store: Store, table: str, lf: pl.LazyFrame, column: str) -> str | None:
    """Why this column cannot have names, or None when it can."""
    _known(lf, column)
    dtype = lf.collect_schema()[column]
    if store.table_entry(table)["roles"].get(column) == "id" or tables.names_rows(column):
        return f"{column} tells rows apart, so its values need no names."
    if dtype.is_temporal():
        return f"{column} is a date, so its values need no names."
    if dtype.is_float():
        return f"{column} holds decimals, so it is an amount and not a code."
    if dtype == pl.Boolean:
        return f"{column} holds yes and no, which say what they mean."
    many = (
        lf.select(pl.col(column).drop_nulls().unique().head(MOST_NAMES + 1).len())
        .collect(engine="streaming")
        .item()
    )
    if many > MOST_NAMES:
        return f"{column} has more than {MOST_NAMES} different values. That is too many for a list of names."
    return None


# ---- names from a file


def from_file(
    store: Store,
    table: str,
    path: str | Path,
    *,
    save: bool = True,
    revision: int | None = None,
    by: str | None = None,
) -> dict:
    """Names from a table with a column, a code and a name in each row, or from a data dictionary of REDCap.

    What does not fit comes first in the answer, under `left_out`. Without `save` nothing is kept."""
    return take(store, table, read_names(path), save=save, revision=revision, by=by)


def take(
    store: Store,
    table: str,
    found: dict[str, dict],
    *,
    save: bool = True,
    only_new: bool = False,
    revision: int | None = None,
    by: str | None = None,
) -> dict:
    """Keep the names that fit, `{column: {"names": …, "title": …}}`, and say of the others why they do not. With
    `only_new`, columns that have names already keep them."""
    lf, _ = tables.scoped_scan(store, table)
    schema, known = lf.collect_schema(), codes_of(store, table)
    ready: dict[str, dict | None] = {}
    left_out = []
    lower = {c.lower(): c for c in schema if c != ROW}
    for column, given in found.items():
        mine = column if column in schema else lower.get(column.lower())
        if only_new and mine in known:
            continue
        if mine is None:
            left_out.append({"column": column, "why": f"{table} has no column {column}."})
        elif why := _refused(store, table, lf, mine):
            left_out.append({"column": column, "why": why})
        else:
            try:
                ready[mine] = _entry(mine, given, known.get(mine), schema[mine])
            except PipelineError as error:
                left_out.append({"column": column, "why": str(error)})
    if save and ready:
        _keep(store, table, ready, revision, by)
    return {
        "left_out": left_out,
        "named": {c: len(e["names"]) for c, e in ready.items() if e},
        "codes": ready,
        "saved": save,
    }


def from_upload(store: Store, table: str, upload: str, save: bool = False) -> dict:
    """`from_file` for a file that the browser sent. Without `save` it only shows what fits."""
    if not re.fullmatch(r"[0-9a-f]{32}", upload):
        raise PipelineError("The uploaded file is gone. Add it again.", "not_found")
    files = list((store.path / ".tmp" / f"upload-{upload}").glob("*"))
    if not files:
        raise PipelineError("The uploaded file is gone. Add it again.", "not_found")
    done = from_file(store, table, files[0], save=save)
    if save:
        shutil.rmtree(files[0].parent, ignore_errors=True)
    return done


def read_names(path: str | Path) -> dict[str, dict]:
    """The names that a file gives, by column. They are not compared with a table yet."""
    path = Path(path)
    if not path.is_file():
        raise PipelineError(f"There is no file {path}.", "file_missing")
    try:
        if path.suffix.lower() in tables.EXCEL_FILES:
            df = pl.read_excel(path, infer_schema_length=0)
        else:
            tab = path.suffix.lower() in (".tsv", ".txt")
            df = pl.read_csv(path, infer_schema=False, separator="\t" if tab else ",", encoding="utf8-lossy")
    except pl.exceptions.PolarsError as error:
        raise PipelineError(f"{path.name} cannot be read as a table with names.") from error
    by_place.note(df.columns)
    heads = {c.strip().strip("\ufeff").lower(): c for c in df.columns}

    def head(wanted: tuple[str, ...]) -> str | None:
        return next((heads[w] for w in wanted if w in heads), None)

    out: dict[str, dict] = {}
    if (field := head(_REDCAP[0])) and (choices := head(_REDCAP[1])):
        kind, title = head(_REDCAP_TYPE), head(_REDCAP_TITLE)
        for row in df.iter_rows(named=True):
            names = _choices(
                row[field], (row[kind] or "").strip().lower() if kind else "", row[choices] or ""
            )
            if names:
                said = re.sub(r"<[^>]*>", "", (row[title] or "") if title else "").strip()[:LONGEST]
                out[row[field].strip()] = {"names": names, "title": said}
        return out
    column, code, name = head(_COLUMN), head(_CODE), head(_NAME)
    if not (column and code and name):
        raise PipelineError(
            f"{path.name} needs the columns column, code and name, or it must be a data dictionary of REDCap. "
            f"It has {', '.join(df.columns[:8])}."
        )
    for c, k, n in df.select(column, code, name).iter_rows():
        if c and k is not None and n:
            names = out.setdefault(c.strip(), {"names": {}})["names"]
            if names.setdefault(k.strip(), n.strip()) != n.strip():
                raise PipelineError(f"{path.name} gives two names for {k.strip()} of {c.strip()}.")
    return out


def _choices(field: str | None, kind: str, text: str) -> dict[str, str]:
    """`0, No | 1, Yes` as REDCap writes it. Other kinds of field keep a formula or the ends of a slider there."""
    if not field or kind not in ("", "radio", "dropdown", "yesno", "truefalse"):
        return {}
    if kind in ("yesno", "truefalse"):
        return {"0": "No", "1": "Yes"} if kind == "yesno" else {"0": "False", "1": "True"}
    parts = [p.partition(",") for p in text.split("|")]
    return {
        code.strip(): name.strip() for code, comma, name in parts if comma and code.strip() and name.strip()
    }


def _text(code: Any) -> str:
    return str(int(code)) if isinstance(code, float) and code.is_integer() else str(code)
