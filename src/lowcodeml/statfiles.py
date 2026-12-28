"""Files from SAS, SPSS and Stata, with what they say about their columns: a text for each one, names for codes, and codes
that mean "no answer"."""

from __future__ import annotations

import datetime as dt
import math
from collections import Counter
from pathlib import Path
from typing import Any

import polars as pl

from .portable import PipelineError
from .project import Progress

PROGRAMS = {
    ".sav": "SPSS",
    ".zsav": "SPSS",
    ".por": "SPSS",
    ".sas7bdat": "SAS",
    ".xpt": "SAS",
    ".dta": "Stata",
}
READERS = {".zsav": "sav", ".xpt": "xport"}
CATALOG = ".sas7bcat"  # where SAS keeps names for codes, beside the file with the rows
AT_ONCE = 1_000_000  # rows
LONGEST = 200  # letters of a text for a column
KEEP, BLANK = "keep", "blank"
# Formats that the reader would pass on as bare numbers: months, quarters and weeks, and minutes with seconds.
DATES = ["MOYR", "QYR", "WKYR", "MONYY", "YYMON", "YYQ", "MMYY", "YYMM"]
LENGTHS = ("DTIME", "MTIME", "MMSS")  # formats for how long something took, never for a time of day
DAY = 86_400  # seconds


def read(
    source: Path, name: str, target: Path, options: dict, catalog: Path | None, progress: Progress
) -> dict:
    """Write the rows into `target`. The answer has `notes`, `count` (rows of the whole file, where it says so), `titles`
    ({column: text}) and `codes` ({column: {code: name}}).

    Codes that the file marks as missing become blanks, unless `missing_codes` is "keep"."""
    import pyreadstat

    suffix, folder = Path(name).suffix.lower(), target.parent
    reader = getattr(pyreadstat, f"read_{READERS.get(suffix, suffix[1:])}")
    more: dict[str, Any] = {
        "output_format": "polars",
        "extra_date_formats": DATES,
        "extra_time_formats": list(LENGTHS),
    }
    if options.get("encoding"):
        more["encoding"] = options["encoding"]
    if suffix != ".por" and suffix != ".xpt":
        more["user_missing"] = True
    if catalog is not None:
        if suffix != ".sas7bdat":
            raise PipelineError(f"Only a .sas7bdat file has its names in a {CATALOG} file.", "usage")
        more["catalog_file"] = str(catalog)
    wanted, keep = options.get("rows"), options.get("missing_codes") == KEEP
    marked: dict[str, Counter] = {}
    timed: set[str] = set()
    pieces: list[Path] = []
    meta, total, done = None, None, 0
    while meta is None or (wanted is None and done == len(pieces) * AT_ONCE and done != total):
        try:
            frame, found = reader(str(source), row_limit=wanted or AT_ONCE, row_offset=done, **more)
            if clocks := _times(frame):  # as times they would lose whole days: 26:30 would be 2:30
                plain = {**more, "usecols": clocks, "disable_datetime_conversion": True}
                seconds, _ = reader(str(source), row_limit=wanted or AT_ONCE, row_offset=done, **plain)
                frame = frame.with_columns(seconds.select(clocks))
                timed |= {*clocks}
        except (pyreadstat.ReadstatError, pyreadstat.PyreadstatError, UnicodeDecodeError) as error:
            if catalog is not None:
                _check_catalog(catalog)
            hint = " Set the encoding, such as cp1252." if "encoding" in str(error).lower() else ""
            raise PipelineError(
                f"{name} is no {PROGRAMS[suffix]} file that can be read: {error}.{hint}", "unreadable"
            ) from error
        except (pl.exceptions.PolarsError, OverflowError) as error:
            raise PipelineError(
                f"{name} has a date that lies beyond the year 9999. Correct it in {PROGRAMS[suffix]} and save the "
                "file again.",
                "unreadable",
            ) from error
        if meta is None:
            meta, total = found, _all_rows(reader, source, more)
        frame = frame.with_columns(_without_letters(frame, marked))
        if meta.missing_ranges and not keep:
            frame = _blank(frame, meta.missing_ranges, marked)
        text = [c for c, t in frame.schema.items() if t == pl.String]
        frame = frame.with_columns(pl.col(text).replace("", None)) if text else frame
        piece = folder / f"piece-{len(pieces)}.parquet"
        frame.write_parquet(piece)
        pieces.append(piece)
        done += frame.height
        progress("Reading the file", min(done / total, 1) if total else None)
    lf = pl.concat([pl.scan_parquet(p, glob=False) for p in pieces], how="vertical_relaxed")
    spans, lf = _spans(lf, sorted(timed), meta.original_variable_types)
    lf.with_columns(pl.col(c).cast(pl.Int64) for c in _whole(lf)).sink_parquet(target)
    for piece in pieces:
        piece.unlink()
    names = {c: _names(n, marked.get(c)) for c, n in meta.variable_value_labels.items()}
    columns = set(lf.collect_schema())
    return {
        "count": total if wanted and total is not None else done if done != wanted else None,
        "titles": {
            c: " ".join(t.split())[:LONGEST]
            for c, t in meta.column_names_to_labels.items()
            if t and t.strip() and t.strip() != c
        },
        "codes": {c: n for c, n in names.items() if n and c in columns},
        "notes": _said(meta, marked, keep) + spans,
    }


def _check_catalog(catalog: Path) -> None:
    import pyreadstat

    try:
        pyreadstat.read_sas7bcat(str(catalog))
    except (pyreadstat.ReadstatError, pyreadstat.PyreadstatError, UnicodeDecodeError) as error:
        raise PipelineError(
            f"{catalog.name} is no SAS catalog that can be read: {error}. The rows can be read without it, but then codes "
            "have no names.",
            "unreadable",
        ) from error


def _all_rows(reader, source: Path, more: dict) -> int | None:
    """How many rows the file says it has, or None. A .xpt file says nothing: its reader counts the rows it has read."""
    if reader.__name__ == "read_xport":
        return None
    try:
        return reader(str(source), metadataonly=True, **more)[1].number_rows
    except Exception:  # only for the number beside the preview
        return None


def _times(frame: pl.DataFrame) -> list[str]:
    """The columns that were read as times of day. One with letters for blanks holds both."""
    return [
        c
        for c, t in frame.schema.items()
        if t == pl.Time or (t == pl.Object and any(isinstance(v, dt.time) for v in frame[c].to_list()))
    ]


def _spans(lf: pl.LazyFrame, timed: list[str], formats: dict[str, str]) -> tuple[list[str], pl.LazyFrame]:
    """Seconds become times of day, or hours where they are lengths of time: by their format, or because one of them is
    a day or longer. Excel files do the same."""
    if not timed:
        return [], lf
    within = [pl.col(c).is_between(0, DAY, closed="left").all().alias(c) for c in timed]
    fits = lf.select(within).collect(engine="streaming").row(0, named=True)
    lengths = [c for c in timed if not fits[c] or formats.get(c, "").upper().startswith(LENGTHS)]
    out = lf.with_columns(
        (pl.col(c) / 3600).round(6)
        if c in lengths
        else (pl.col(c) * 1e9).round().cast(pl.Int64).cast(pl.Time)
        for c in timed
    )
    note = (
        f"{', '.join(lengths)}: lengths of time, read as a number of hours. 26:30 in the file is 26.5 here."
    )
    return [note] if lengths else [], out


def _without_letters(frame: pl.DataFrame, marked: dict[str, Counter]) -> list[pl.Series]:
    """SAS and Stata can write a letter in place of a number, to say why it is missing. Such a cell is a blank."""
    out = []
    for column, dtype in frame.schema.items():
        if dtype != pl.Object:
            continue
        values = frame[column].to_list()
        letters = Counter(v for v in values if isinstance(v, str))
        marked[column] = marked.get(column, Counter()) + letters
        out.append(pl.Series(column, [None if isinstance(v, str) else v for v in values], strict=False))
    return out


def _blank(frame: pl.DataFrame, ranges: dict[str, list], marked: dict[str, Counter]) -> pl.DataFrame:
    """SPSS names codes, or a range of them, that mean "no answer"."""
    for column, given in ranges.items():
        if column not in frame.columns:
            continue
        value, dtype = pl.col(column), frame.schema[column]
        if dtype.is_numeric():
            tests = [value.is_between(r["lo"], r["hi"]) for r in given if not isinstance(r["lo"], str)]
        elif dtype == pl.String:
            tests = [value.str.strip_chars_end() == str(r["lo"]).rstrip() for r in given]
        else:
            continue
        if not tests:
            continue
        hit = pl.any_horizontal(tests).fill_null(False)
        counts = frame.filter(hit)[column].value_counts(name="__rows")
        marked[column] = marked.get(column, Counter()) + Counter({_code(v): n for v, n in counts.iter_rows()})
        frame = frame.with_columns(pl.when(~hit).then(value).alias(column))
    return frame


def _whole(lf: pl.LazyFrame) -> list[str]:
    """Columns of decimals that hold only whole numbers, because these programs know no others."""
    decimals = [c for c, t in lf.collect_schema().items() if t.is_float()]
    if not decimals:
        return []
    checks = [((pl.col(c) % 1 == 0) & (pl.col(c).abs() < 2**53)).all().alias(c) for c in decimals]
    checks += [pl.col(c).count().alias(f"{i}|n") for i, c in enumerate(decimals)]
    found = lf.select(checks).collect(engine="streaming").row(0, named=True)
    return [c for i, c in enumerate(decimals) if found[c] and found[f"{i}|n"]]


def _code(value: Any) -> str:
    if isinstance(value, float):
        return str(int(value)) if math.isfinite(value) and value.is_integer() else str(value)
    return str(value).rstrip()


def _names(given: dict, gone: Counter | None) -> dict[str, str]:
    """Names by code, without the codes that became blanks."""
    named = {_code(code): " ".join(str(name).split()) for code, name in given.items()}
    return {c: n for c, n in named.items() if n and c not in (gone or ())}


def _said(meta, marked: dict[str, Counter], keep: bool) -> list[str]:
    notes = []
    for column, codes in marked.items():
        if not codes:
            continue
        labels = {_code(k): v for k, v in meta.variable_value_labels.get(column, {}).items()}
        some = [f"{c} = {labels[c]}" if c in labels else c for c, _ in codes.most_common(3)]
        more = ", …" if len(codes) > 3 else ""
        n = sum(codes.values())
        notes.append(f"{column}: {n:,} answer{'s' * (n != 1)} marked as missing ({', '.join(some)}{more}).")
    if keep and meta.missing_ranges:
        kept = ", ".join(list(meta.missing_ranges)[:5])
        notes.append(f"Codes that the file marks as missing were kept as numbers: {kept}.")
    return notes
