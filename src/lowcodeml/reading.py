"""How a file is written: its separator, letters, quotes and the rows with the names. Where that is in doubt, a question
with a likely answer. The reading itself is in `data.py`, and the preview that puts the questions together in `look.py`."""

from __future__ import annotations

import csv
import io
import itertools
import re
from collections import Counter
from collections.abc import Iterable
from pathlib import Path

from .portable import PipelineError

csv.field_size_limit(2**31 - 1)  # a cell may hold a whole document

SEPARATORS = {",": "comma", ";": "semicolon", "\t": "tab", "|": "vertical bar"}
MORE_SEPARATORS = {" ": "space"}  # only when somebody says so, because every text has some
# Settings of a file, and what they are when nobody says otherwise. The ones that are not here come from the file.
SETTINGS = ("sheet", "header_row", "name_rows", "separator", "encoding", "quote", "escape", "comment")
SETTINGS += ("skip_below", "sql", "short_lines", "long_lines", "missing_codes", "catalog")
QUOTES = ('"', "'", "none")
ENCODINGS = {
    "utf-8": "UTF-8",
    "utf-16": "UTF-16",
    "cp1252": "Western European",
    "cp1250": "Central European",
    "cp1251": "Cyrillic",
    "cp932": "Japanese",
}
DATA = re.compile(r"[+-]?[\d.,]*\d[\d.,]*%?|\d{1,4}([-/.])\d{1,2}\1\d{1,4}([ T]\d{1,2}:\d{2}.*)?")
MOST_NAME_ROWS = 2


def check_settings(options: dict) -> None:
    """Refuse what no file can have, before anything is copied."""
    header_row, name_rows = options.get("header_row"), options.get("name_rows")
    if header_row is not None and header_row < 0:
        raise PipelineError("header_row counts from 1. Use 0 for a file without column names.")
    if name_rows is not None and not 1 <= name_rows <= MOST_NAME_ROWS:
        raise PipelineError(f"name_rows is 1 or {MOST_NAME_ROWS}: so many rows may hold the names together.")
    if (options.get("skip_below") or 0) < 0:
        raise PipelineError("skip_below is a number of rows, from 0.")
    for given, allowed in (("short_lines", ("keep", "leave_out")), ("long_lines", ("leave_out",))):
        if options.get(given) is not None and options[given] not in allowed:
            raise PipelineError(
                f"Unknown choice '{options[given]}' for uneven lines. Use: {' or '.join(allowed)}."
            )
    if options.get("missing_codes") not in (None, "blank", "keep"):
        raise PipelineError("missing_codes is blank or keep: what happens to codes that mean no answer.")
    if (quote := options.get("quote")) is not None and quote not in QUOTES:
        raise PipelineError(f"Unknown quote sign '{quote}'. Use: {' or '.join(QUOTES)}.")
    for name in ("separator", "comment"):
        sign = options.get(name)
        if sign is not None and (len(sign) != 1 or sign in "\r\n\"'" or sign.isalnum()):
            raise PipelineError(f"The {name} is one sign that is no letter, digit or quote.")


# ---- separators


def cells(line: str, separator: str, quote: str | None = '"') -> list[str]:
    """The values of one line. A lone quote cannot reach into the next line."""
    if quote is None:
        return next(csv.reader([line], delimiter=separator, quoting=csv.QUOTE_NONE), [])
    return next(csv.reader([line], delimiter=separator, quotechar=quote), [])


def steady(widths: list[int]) -> float:
    """The share of lines that have as many values as the first one."""
    return sum(w == widths[0] for w in widths) / len(widths) if widths else 0.0


def other_separator(lines: list[str], separator: str, quote: str | None) -> str | None:
    """A sign that may be the real separator, when `separator` leaves a doubt: it finds one column, but another sign
    stands equally often in every line; or two signs divide all lines evenly."""
    lines = [line for line in lines if line.strip()]
    if len(lines) < 2:
        return None
    wide = [len(cells(line, separator, quote)) for line in lines]
    if max(wide) > 1:
        rivals = [s for s in SEPARATORS if s != separator]
        for sign in rivals:
            widths = [len(cells(line, sign, quote)) for line in lines]
            if widths[0] > 1 and steady(widths) == 1 and steady(wide) < 1:
                return sign
            if widths[0] > 1 and steady(widths) == steady(wide) == 1 and len(lines) > 2:
                return sign
        return None
    if any(cells(line, separator, quote) != [line] for line in lines):  # one quoted value per line
        return None
    counts = [Counter(c for c in line if not c.isalnum() and c not in "\"'\r\n") for line in lines]
    even = [c for c, n in counts[0].items() if all(k[c] == n for k in counts[1:])]
    # Words of a text stand apart by one space, so only several of them in every line count.
    even = [c for c in even if c != " " or counts[0][c] > 1]
    return max(even, key=lambda c: counts[0][c], default=None)


def name_of(sign: str) -> str:
    return {**SEPARATORS, **MORE_SEPARATORS}.get(sign, sign)


def ask_separator(sign: str, now: str) -> PipelineError:
    shown = f"the {name_of(sign)}" if sign in {**SEPARATORS, **MORE_SEPARATORS} else sign
    return PipelineError(
        f"Is {shown} the separator? It stands equally often in every line. Set the separator to '{sign}', or to "
        f"'{now}' ({name_of(now)}) if not.",
        "separator",
        [{"separator": sign, "now": now}],
    )


# ---- quotes, backslashes, comments


def find_quote(lines: list[str], separator: str) -> str:
    """The sign around values that hold a separator: `"`, unless only `'` stands there."""
    if any('"' in line for line in lines):
        return '"'
    around = re.compile(
        rf"(^|{re.escape(separator)})'[^']*{re.escape(separator)}[^']*'({re.escape(separator)}|$)"
    )
    return "'" if any(around.search(line) for line in lines) else '"'


def find_escape(head: str, separator: str, quote: str) -> bool:
    """Whether `\\` before a quote says that the quote belongs to the value."""
    if quote == "none" or f"\\{quote}" not in head:
        return False

    def even(**how) -> float:
        try:
            rows = [
                r for r in csv.reader(io.StringIO(head), delimiter=separator, quotechar=quote, **how) if r
            ]
        except csv.Error:
            return 0.0
        return steady([len(r) for r in rows[:-1] or rows]) * len(rows)

    return even(escapechar="\\") > even()


def rewrite(
    path: Path, separator: str, quote: str, escape: bool, first: int, dropped: Iterable[int] = ()
) -> str:
    """Write the file again with a double quote around values, as everything after this expects. Lines keep their
    numbers. The `first` lines above the names stay as they are, and those in `dropped` become empty. Returns the separator of the new file."""
    how: dict = {"delimiter": separator, "skipinitialspace": separator == " "}
    how |= {"quoting": csv.QUOTE_NONE} if quote == "none" else {"quotechar": quote}
    if escape:
        how["escapechar"] = "\\"
    out = "\t" if separator == " " else separator
    converted = path.with_suffix(".again")
    with (
        open(path, encoding="utf-8", newline="") as reader,
        open(converted, "w", encoding="utf-8", newline="") as target,
    ):
        for _ in range(first):
            target.write(reader.readline())
        writer = csv.writer(target, delimiter=out, lineterminator="\n")
        lines = ("\n" if n in dropped else line for n, line in enumerate(reader, first + 1))
        if separator == " ":
            lines = (line.rstrip(" \r\n") + "\n" for line in lines)
        for row in csv.reader(lines, **how):
            writer.writerow(row) if row else target.write("\n")
    converted.replace(path)
    return out


def comment_lines(path: Path, sign: str) -> list[int]:
    """The lines that begin with this sign, counted from 1."""
    start = sign.encode()
    with open(path, "rb") as handle:
        return [n for n, line in enumerate(handle, 1) if line.lstrip().startswith(start)]


# ---- letters


def likely_letters(raw: bytes) -> str:
    """Which old way of writing letters fits a file that is not UTF-8. `cp1252`, unless another one is clearly right."""
    try:
        text = raw.decode("cp932")
    except UnicodeDecodeError:
        pass
    else:
        wide = sum("\u3040" <= c <= "\u30ff" or "\u4e00" <= c <= "\u9fff" for c in text)
        if wide and wide * 2 >= 0.9 * sum(b >= 0x80 for b in raw):
            return "cp932"
    high = [b >= 0xC0 for b in raw]
    if any(high):
        # In Cyrillic whole words are made of these letters. In Latin ones they stand between plain ones.
        joined = sum(a and b for a, b in itertools.pairwise(high)) / sum(high)
        if joined > 0.6:
            return "cp1251"
    # Signs that Western texts never have inside a word, and Polish, Czech or Hungarian ones often do.
    inside = re.findall(
        rb"(?<=[A-Za-z])[\xb3\xb9\xbf\xbe\x9c\x9f\x9e](?=[A-Za-z])|(?<=[A-Za-z]{2})[\xb3\xb9]\b", raw
    )
    return "cp1250" if len(inside) > 0 else "cp1252"


def ask_letters(raw: bytes, likely: str) -> PipelineError:
    shown = [{"encoding": e, "reads": words_in(raw, e)} for e in dict.fromkeys([likely, "cp1252"])]
    return PipelineError(
        f'Are these letters {ENCODINGS[likely]}? The file reads "{shown[0]["reads"]}" as {likely} and '
        f'"{shown[1]["reads"]}" as cp1252. Set the encoding to the one that looks right.',
        "encoding",
        shown,
    )


def words_in(raw: bytes, encoding: str) -> str:
    """The first words of a file that hold more than plain letters."""
    text = raw.decode(encoding, "replace")
    found = (w for w in re.findall(r"[^\W\d_]+", text) if not w.isascii())
    return ", ".join(list(dict.fromkeys(found))[:3])


# ---- the rows with the names


def looks_like_data(value: object) -> bool:
    return bool(DATA.fullmatch(str(value or "").strip()))


def two_name_rows(rows: list[list], at: int) -> bool:
    """Whether the names stand in row `at` and the one below it together, such as 2023 over Q1. `at` counts from 0.

    The upper row has gaps, because its cells reach over several columns. The lower one repeats itself or has gaps where
    the upper one is filled. Below both, a column holds numbers or dates.
    """
    if len(rows) < at + 4:
        return False
    upper, lower, *below = ([str(v or "").strip() for v in row] for row in rows[at : at + 12])
    if len(upper) != len(lower) or len(upper) < 3 or any(map(looks_like_data, lower)):
        return False
    over, under = list(filter(None, upper)), list(filter(None, lower))
    reaches = len(over) < len(upper) or len(set(over)) < len(over)
    not_alone = len(set(under)) < len(under) or any(u and not v for u, v in zip(upper, lower, strict=True))
    if len(over) < 2 or not under or not reaches or not not_alone:
        return False
    return any(
        len(filled) > 1 and all(map(looks_like_data, filled))
        for i, name in enumerate(lower)
        if name and (filled := [row[i] for row in below if i < len(row) and row[i]])
    )


def joined_names(rows: Iterable[list]) -> list[str]:
    """One name per column from two rows. A cell of the upper one counts for the empty ones to its right, too."""
    upper, *rest = rows
    if not rest:
        return [str(v or "") for v in upper]
    lower, reach, out = rest[0], "", []
    for i in range(max(len(upper), len(lower))):
        above, name = (str(r[i] or "").strip() if i < len(r) else "" for r in (upper, lower))
        reach = above or reach
        out.append(" ".join(filter(None, (reach if name else above, name))))
    return out


def likely_answer(error: PipelineError) -> dict | None:
    """The settings that answer a question about a file in the way that seems right. None: it is no question."""
    asked = error.details[0] if error.details and isinstance(error.details[0], dict) else {}
    if error.code in ("title_rows", "two_rows"):
        return {k: asked[k] for k in ("header_row", "name_rows") if k in asked}
    if error.code == "names_or_data":
        return {"header_row": 0}
    if error.code in ("separator", "encoding") and error.code in asked:
        return {error.code: asked[error.code]}
    if error.code in ("short_lines", "long_lines"):
        return {error.code: "leave_out"}
    return None
