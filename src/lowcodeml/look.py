"""A file as it would arrive, before it is added: its first rows, the types that were found, and questions where there is
doubt. The file goes through the same reading as at the import. Of a large text file only pieces are read. Nothing is
written into a project."""

from __future__ import annotations

import codecs
import contextlib
import io
import shutil
import tempfile
import zipfile
from collections.abc import Callable
from pathlib import Path

import polars as pl

from . import by_place, data, reading, types_file
from . import portable as core
from .parts import PACKED, contents
from .portable import ROW, PipelineError
from .project import Progress, silent

SHOWN = 8  # rows
MOST_QUESTIONS = 3
START, PIECE = 1 << 20, 64 << 10  # so much of the start of a text file is read, and of its middle and its end
LONGEST_LINE = 32 << 20
AT_ONCE = 1 << 20  # up to here a workbook or a JSON file is read without a job of its own
MOST_ROWS = 5_000  # of a table that is not text; enough to tell the types


def look(
    path: str | Path,
    *,
    types: dict[str, str] | None = None,
    before: Callable[[dict[str, str]], dict[str, str]] | None = None,
    folder: str | Path | None = None,
    progress: Progress = silent,
    **options,
) -> dict:
    """What a file holds, read with the settings of `data.import_table`. `types` are types chosen for some columns.

    `columns` have the type `found` and the one in use. `rows` are the first ones, with the values that do not fit
    their type as written, named in `misfits`. There, `written` is another way of writing the type that fits better.
    `rows_in_file` is a number or, unless `exact`, an estimate. `questions` have the `setting` that answers each of them and its likely answer, with which the rows are shown. Only a question
    about `types` leaves the file as it is until somebody answers. `settings` say
    for each one if it was found or chosen. `before` says which types a known table brings along, by the types found.
    `folder` is where a working copy may lie for a moment.
    """
    path, given = Path(path), {k: v for k, v in options.items() if v is not None}
    if unknown := given.keys() - set(reading.SETTINGS):
        raise PipelineError(f"Unknown setting '{min(unknown)}'. Use: {', '.join(reading.SETTINGS)}.")
    reading.check_settings(given)
    questions: list[dict] = []
    inside: list[dict] = []
    with tempfile.TemporaryDirectory(dir=folder, prefix="look-", ignore_cleanup_errors=True) as place:
        part, pieces = _part_of(path, Path(place))
        if "sheet" not in given and "sql" not in given:
            inside = contents(path, Path(place), progress) if path.is_file() else []
            if inside:  # the first one stands for all until somebody chooses
                given["sheet"] = inside[0]["name"]
        while True:
            work = Path(place) / f"try-{len(questions)}"
            work.mkdir()
            try:
                seen = _shown(path, part, pieces, work, given, types or {}, before, questions, progress)
                part_known = next((p for p in inside if p["name"] == given["sheet"]), {})
                if seen["rows_in_file"] is None:
                    seen["rows_in_file"] = part_known.get("rows")
                return {**seen, "parts": inside if len(inside) > 1 else []}
            except PipelineError as error:
                answer = reading.likely_answer(error)
                asked = {q["code"] for q in questions}
                if answer is None or error.code in asked or len(asked) > len(reading.SETTINGS):
                    raise
                questions.append(
                    {"code": error.code, "text": str(error), "setting": answer, "details": error.details}
                )
            finally:
                shutil.rmtree(work, ignore_errors=True)


def _shown(
    path: Path,
    part: Path,
    pieces: list[bytes],
    work: Path,
    given: dict,
    types: dict[str, str],
    before: Callable[[dict[str, str]], dict[str, str]] | None,
    questions: list[dict],
    progress: Progress,
) -> dict:
    settings = dict(given)
    for question in questions:
        settings |= question["setting"]
    source, meta = data.read_file(part, work, {**settings, "rows": MOST_ROWS}, progress)
    progress("Working out the types")
    lf = core.scan(source, meta["dialect"])
    names = [c for c in lf.collect_schema() if c != ROW]
    size, whole = path.stat().st_size, part == path
    try:
        frame = lf.head(None if source.suffix == ".csv" else MOST_ROWS).collect()
    except pl.exceptions.PolarsError as error:
        message = f"The file could not be read: {data._first_line(error)}.{data._quotes(error)}"
        raise PipelineError(message, "unreadable") from error
    if not frame.height:
        likely = data._title_rows("The file has no data rows.", meta)
        raise likely or PipelineError("The file has no data rows.", "empty")
    if pieces:
        frame = pl.concat([frame, _more_rows(pieces, meta, work, frame)])
    doubts: list[dict] = []
    try:
        found, notes = data.infer_types(
            frame.lazy(), frame.height, prefer_comma=meta["dialect"].get("separator") == ";", doubts=doubts
        )
    except pl.exceptions.PolarsError as error:
        raise PipelineError(
            f"The file could not be read: {data._first_line(error)}.", "unreadable"
        ) from error
    if "header_row" not in settings and meta.get("header") and data._header_is_data(meta["header"], found):
        raise data._ask_names(meta["header"])
    beside: dict[str, str] = {}
    if not before and (said := types_file.read(path)):
        fitting, about = types_file.fits(said, frame.lazy(), found)
        beside = (fitting or {}).get("types", {})
        found, notes = {**found, **beside}, notes + about
    types = {**(before(found) if before else {}), **by_place.meant(types, names)}
    settled = {d["note"] for d in doubts if d["column"] in types | beside}
    notes = [n for n in notes if n not in settled]
    chosen, unused = data._chosen_types({c: t for c, t in types.items() if c in found}, found)
    used = {**found, **chosen}
    misfits = core.cast_failures(frame.lazy(), {c: t for c, t in chosen.items() if t != found[c]}, 3)
    for column, fault in misfits.items():
        way = data.ways_in(frame.lazy(), column, chosen[column], True, found[column])["best"]
        if way != chosen[column]:
            fault["written"] = way
    first = frame.head(SHOWN)
    titles, codes = (meta["source"].get(k, {}) for k in ("titles", "codes"))
    if "count" in meta:
        count, exact = meta["count"], True
    elif part.suffix.lower() in data.DATABASE_FILES:
        count, exact = (frame.height, True) if frame.height < MOST_ROWS else (None, False)
    elif source.suffix == ".parquet":
        rows = pl.scan_parquet(path, glob=False) if path.suffix.lower() == ".parquet" else lf
        count, exact = rows.select(pl.len()).collect().item(), True
    elif whole:
        count, exact = frame.height, True
    else:
        rows = lf.select(pl.len()).collect().item()
        count, exact = round(rows * size / max(part.stat().st_size, 1)), False
    how = {k: {"value": v, "how": "found"} for k, v in meta.get("found", {}).items()}
    how |= {k: {"value": v, "how": "likely"} for k, v in settings.items()}
    how |= {k: {"value": v, "how": "chosen"} for k, v in given.items()}
    return {
        "file": path.name,
        "bytes": size,
        "rows_in_file": count,
        "exact": exact,
        "columns": [
            {"name": c, "type": data.LEAVE_OUT if c in unused else used[c], "found": found[c]}
            | ({"title": titles[c]} if c in titles else {})
            | ({"names": codes[c]} if c in codes else {})
            for c in names
        ],
        "rows": _cells(first, used),
        "misfits": {c: {**f, "of": frame.height} for c, f in misfits.items()},
        "questions": [*questions, *_type_questions(doubts, types | beside, found, frame)][:MOST_QUESTIONS],
        "settings": how,
        "notes": meta["notes"] + notes,
        "warnings": [],
        "part": None if whole else "Read from the start, the middle and the end of the file.",
    }


def _type_questions(
    doubts: list[dict], types: dict[str, str], found: dict[str, str], frame: pl.DataFrame
) -> list[dict]:
    """Columns that can be read in two ways, one question for all with the same doubt. The file can be added without an
    answer: the rows are shown as they would then be read. The answer is a type, so it stands under `types`."""
    out = []
    for code, words in (
        (
            "day_or_month",
            "Does the day or the month come first in {}? {} can be both, so it stays text until you say.",
        ),
        ("thousands", "Does the dot in {} separate thousands? {} is read with a decimal point."),
        ("commas", "Does the comma in {} separate thousands? {} is read with a decimal comma."),
    ):
        open_ = [d for d in doubts if d["code"] == code and d["column"] not in types]
        if not open_:
            continue
        details = []
        for one in open_:
            value = core.clean_text(one["column"])
            if code == "day_or_month":  # 03/03/2024 would show no difference
                parts = value.str.extract_groups(r"^(\d+)\D+(\d+)").struct
                value = pl.coalesce(value.filter(parts[0] != parts[1]).first(), value.drop_nulls().first())
            else:
                value = value.filter(
                    value.str.contains("," if code == "commas" else ".", literal=True)
                ).first()
            shown = frame.select(value).item()
            now = found[one["column"]]
            details.append({"column": one["column"], "value": shown, "types": one["types"], "now": now})
        names = ", ".join(d["column"] for d in details)
        kinds = " or ".join(f"{t} ({core.TYPES[t]})" for t in open_[0]["types"])
        out.append(
            {
                "code": code,
                "text": f"{words.format(names, details[0]['value'])} Choose the type {kinds}.",
                "setting": {"types": {d["column"]: d["types"][0] for d in details}},
                "details": details,
            }
        )
    return out


def _cells(first: pl.DataFrame, types: dict[str, str]) -> list[dict]:
    """The first rows as their types read them. A value that does not fit is `{"raw": …}`, as written."""
    typed = core.cast_table(first.lazy(), types, exact=True).collect().drop(ROW)
    rows = data.json_rows(typed)
    # Only a blank can be a value that did not fit, and most columns have none in so few rows.
    doubtful = {c: t for c, t in types.items() if typed[c].null_count() > first[c].null_count()}
    for column, fault in core.cast_failures(first.lazy(), doubtful, SHOWN).items():
        for one in fault["examples"]:
            rows[one["row"] - 1 - first[ROW][0]][column] = {"raw": one["value"]}
    return rows


def takes_long(path: Path) -> bool:
    """Whether the file has to be unpacked or read as a whole, so that somebody has to wait for it."""
    suffix = path.suffix.lower()
    if suffix not in data.EXCEL_FILES | data.JSON_FILES | PACKED:
        return False
    size = path.stat().st_size
    if suffix in PACKED or size > AT_ONCE:
        return True
    try:  # a workbook is a zip, and can be much larger inside
        with zipfile.ZipFile(path) as book:
            return sum(one.file_size for one in book.infolist()) > 10 * AT_ONCE
    except (OSError, zipfile.BadZipFile):
        return False


def columns_of(path: Path, settings: dict) -> list[str]:
    """The names that a file has when it is read in this way. None when it cannot be read so."""
    with tempfile.TemporaryDirectory(prefix="look-", ignore_cleanup_errors=True) as place:
        part, _ = _part_of(path, Path(place))
        work = Path(place) / "work"
        work.mkdir()
        try:
            source, meta = data.read_file(part, work, settings)
            return [c for c in core.scan(source, meta["dialect"]).collect_schema() if c != ROW]
        except (PipelineError, pl.exceptions.PolarsError):
            return []


def names_inside(path: Path, sheet: str | None, chosen: dict) -> set[str]:
    """Every name that a file may have for its columns: those it has when it is read in the usual way, and what stands
    in the rows down to the one that was `chosen` for the names. With a query, the names in all tables of a database."""
    found: set[str] = set()
    part = {"sheet": sheet} if sheet else {}
    with tempfile.TemporaryDirectory(prefix="look-", ignore_cleanup_errors=True) as place:
        if chosen.get("sql"):
            with contextlib.suppress(PipelineError):
                tables = contents(path, Path(place), silent)
                return found.union(*(columns_of(path, {"sheet": t["name"]}) for t in tables))
            return found
        with contextlib.suppress(PipelineError):
            found |= {c["name"] for c in look(path, folder=place, **part)["columns"]}
        last = max(chosen.get("header_row") or 1, 1) + (chosen.get("name_rows") == 2)
        start, _ = _part_of(path, Path(place))
        work = Path(place) / "above"
        work.mkdir()
        with contextlib.suppress(PipelineError, pl.exceptions.PolarsError):
            source, meta = data.read_file(start, work, {**part, "header_row": 0, "rows": MOST_ROWS})
            rows = core.scan(source, meta["dialect"]).drop(ROW, strict=False).head(last).collect()
            found |= {str(v) for row in rows.iter_rows() for v in row if v is not None}
    return found


# ---- a part of a large text file


def _part_of(path: Path, place: Path) -> tuple[Path, list[bytes]]:
    """The file itself, or for a large text file a new one with its first lines, and pieces from further down."""
    if path.suffix.lower() not in data.TEXT_FILES or not path.is_file():
        return path, []
    size = path.stat().st_size
    if size <= START + 2 * PIECE:
        return path, []
    with open(path, "rb") as handle:
        head = handle.read(START)
        wide = _in_two_bytes(head[:4])
        end = "\n".encode("utf-16-be" if wide == "be" else "utf-16-le") if wide else b"\n"
        while not (cut := _last_line(head, end, bool(wide))) and len(head) < min(LONGEST_LINE, size):
            head += handle.read(START)
        if not cut:  # very old Mac programs end lines another way
            cut = head.rfind(b"\r") + 1 or len(head)
        pieces = []
        for at in () if wide else (size // 2, size - PIECE):
            handle.seek(max(at, cut))
            pieces.append(handle.read(PIECE))
    folder = place / "part"
    folder.mkdir()
    part = folder / path.name
    part.write_bytes(head[:cut])
    return part, pieces


def _in_two_bytes(start: bytes) -> str | None:
    if start.startswith(codecs.BOM_UTF16_BE) or (len(start) == 4 and start[0] == start[2] == 0):
        return "be"
    return (
        "le"
        if start.startswith(codecs.BOM_UTF16_LE) or (len(start) == 4 and start[1] == start[3] == 0)
        else None
    )


def _last_line(head: bytes, end: bytes, wide: bool) -> int:
    at = head.rfind(end)
    while wide and at > 0 and at % 2:  # between two letters
        at = head.rfind(end, 0, at)
    return at + len(end) if at >= 0 else 0


def _more_rows(pieces: list[bytes], meta: dict, work: Path, like: pl.DataFrame) -> pl.DataFrame:
    """Rows from the middle and the end, for the types. Only whole lines with as many values as there are names."""
    found, columns = meta["found"], meta["dialect"]["columns"]
    if found["quote"] != '"' or found["escape"] or found["separator"] == " ":
        return like.clear()  # these are written anew at the import
    lines = []
    for piece in pieces:
        text = piece.decode(found["encoding"], "replace").replace("\r\n", "\n")
        for line in text.split("\n")[1:-1]:
            if line.count('"') % 2 == 0 and len(reading.cells(line, found["separator"])) == len(columns):
                lines.append(line)
    if not lines:
        return like.clear()
    rows = pl.read_csv(
        io.StringIO("\n".join(lines)),
        separator=found["separator"],
        has_header=False,
        new_columns=columns,
        infer_schema=False,
    )
    start = like.height
    return rows.select(pl.int_range(start, start + pl.len(), dtype=pl.Int64).alias(ROW), *like.columns[1:])
