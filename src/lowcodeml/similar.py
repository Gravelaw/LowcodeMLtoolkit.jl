"""Different spellings of the same thing: "Trondheim", "TRONDHEIM" and "Trondhiem".

Nothing here changes a value. Every group is a question, because "hyperthyroidism" and "hypothyroidism" are two changes
apart and not the same.
"""

import re
import unicodedata
from collections import Counter
from itertools import combinations

import duckdb
import polars as pl

from . import data
from .portable import PipelineError
from .project import Store

ALIKE = ("normal", "strict", "loose")
TIMES = 10  # rows of the common spelling for each row of the rare one
FAST = 20_000  # more different values take longer than somebody waits for without being asked
MOST = 50_000
SECONDS = 3.0  # for FAST values on 4 cores
SHOWN = 300  # groups
START = 10  # letters at the beginning or end of a text by which close ones are found
# Letters that are no letter with an accent to Unicode.
_LETTERS = str.maketrans(
    {"ø": "o", "ł": "l", "ß": "ss", "æ": "ae", "œ": "oe", "đ": "d", "ð": "d", "þ": "th", "ı": "i"}
)


def plain(value: str) -> str:
    """Small letters without accents and punctuation. Signs inside and before numbers count: 1.5 is not 15."""
    text = unicodedata.normalize("NFKD", value.lower().translate(_LETTERS))
    text = "".join(c for c in text if not unicodedata.combining(c))
    text = re.sub(r"(?<=\d)[.,/:](?=\d)|(?<![\w])[-+](?=\d)", lambda m: f"\0{ord(m[0])}\0", text)
    text = re.sub(r"['’`.]", "", text)
    text = re.sub(r"[^\w\0]+|_", " ", text)
    return " ".join(re.sub("\0(\\d+)\0", lambda m: chr(int(m[1])), text).split())


def same_column(one: str, two: str) -> bool:
    """Whether two names of columns may mean the same: Qty and Quantity, unit_price and "Unit price", Amont and Amount.
    A question, never an answer."""
    a, b = (plain(re.sub(r"(?<=[a-z])(?=[A-Z])", " ", name.replace("_", " "))) for name in (one, two))
    if not a or not b or _fixed(a) != _fixed(b):
        return False
    if sorted(a.split()) == sorted(b.split()) or a.replace(" ", "") == b.replace(" ", ""):
        return True
    short, long = sorted((a.replace(" ", ""), b.replace(" ", "")), key=len)
    if len(short) >= 5 and changes_between(short, long) <= (2 if len(short) >= 9 else 1):
        return True
    letters = iter(long)
    return len(short) >= 3 and short[0] == long[0] and all(c in letters for c in short)


def changes_between(one: str, two: str) -> int:
    with duckdb.connect(":memory:") as connection:
        return connection.execute("SELECT damerau_levenshtein(?, ?)", [one, two]).fetchone()[0]


def _fixed(text: str) -> str:
    """What has to be equal: numbers in their order, and single letters. "visit 1" is never "visit 2"."""
    return " ".join(re.findall(r"[-+]?\d+(?:[.,/:]\d+)*|(?<!\w)[^\W\d_](?!\w)", text))


def similar(
    store: Store,
    table: str,
    column: str,
    alike: str = "normal",
    times: float = TIMES,
    accept_time: bool = False,
    progress=None,
) -> dict:
    """Groups of values that may be spellings of one: the most common one, and what could be replaced with it.

    First those that differ only in capitals, spaces, accents, punctuation or the order of words. Then perhaps typing
    errors: one change from 5 letters on and two from 9, where two swapped letters are one change. The common spelling
    has at least `times` as many rows. `alike` "strict" leaves typing errors out, "loose" allows one change more.
    """
    if alike not in ALIKE:
        raise PipelineError(f"alike must be one of: {', '.join(ALIKE)}.")
    if not 1 <= times <= 100:
        raise PipelineError("times must be from 1 to 100.")
    lf, scope = data.scoped_scan(store, table)
    schema = lf.collect_schema()
    if column not in schema:
        raise PipelineError(f"No column named {column}.", "column_missing")
    if schema[column] != pl.String:
        raise PipelineError(f"{column} holds no text, so nothing in it is spelled.")
    counts = (
        lf.select(pl.col(column).alias("value")).drop_nulls().group_by("value").agg(pl.len().alias("rows"))
    )
    counts = counts.sort(["rows", "value"], descending=[True, False]).collect(engine="streaming")
    out = {"table": table, "column": column, "values": counts.height, "note": scope["note"], "groups": []}
    out |= {"alike": alike, "times": times}
    if counts.height > MOST:
        raise PipelineError(
            f"{column} has {counts.height:,} different values, and at most {MOST:,} can be compared.",
            "too_large",
        )
    if counts.height > FAST and alike != "strict" and not accept_time:
        seconds = max(1, round(SECONDS * counts.height / FAST))
        return out | {"asks": {"seconds": seconds}}
    if progress:
        progress("Comparing the spellings", None)
    texts = [plain(v) for v in counts["value"]]
    spelled: dict[str, list[tuple[str, int]]] = {}
    shown: dict[str, str] = {}
    for (value, rows), text in zip(counts.iter_rows(), texts, strict=True):
        fixed = _fixed(text)
        # Words may stand in another order, numbers may not. "C", "C+" and "C++" are three things.
        key = value if len(text) < 2 else "".join(sorted(text.split())) + "\0" + fixed
        spelled.setdefault(key, []).append((value, rows))
        shown.setdefault(key, text)
    total = {k: sum(n for _, n in v) for k, v in spelled.items()}
    groups = [
        _group("the same", values[0][0], values[0][1], [(v, n, 0) for v, n in values[1:]])
        for values in spelled.values()
        if len(values) > 1
    ]
    if alike != "strict":
        groups += _errors(spelled, shown, total, times, more=alike == "loose")
    return out | {"groups": groups[:SHOWN], "more": max(0, len(groups) - SHOWN)}


def partners(alone: list[tuple[str, int]], others: list[tuple[str, int]], more: bool = False) -> list[dict]:
    """For names without an equal in another table: those there that are nearly the same, the closest first.

    `alone` and `others` hold names with their number of rows. Only the closest ones count. When two are as close, both
    are candidates and `to` is empty, because nobody can say which one it is."""
    keys = [
        ["".join(sorted(plain(v).split())) + "\0" + _fixed(plain(v)) for v, _ in side]
        for side in (alone, others)
    ]
    equal: dict[str, list[int]] = {}
    for i, key in enumerate(keys[1]):
        equal.setdefault(key, []).append(i)
    near: dict[int, list[tuple[int, int]]] = {}
    left = []
    for i, key in enumerate(keys[0]):
        if key.strip("\0") and key in equal:
            near[i] = [(o, 0) for o in equal[key]]
        else:
            left.append(i)
    texts = [plain(alone[i][0]) for i in left]
    for i, o, distance in _close(texts, [plain(v) for v, _ in others], 1 if more else 0):
        found = near.setdefault(left[i], [])
        if not found or found[0][1] == distance:
            found.append((o, distance))
    out = []
    for i, found in sorted(near.items(), key=lambda item: (-alone[item[0]][1], alone[item[0]][0])):
        found.sort(key=lambda one: (-others[one[0]][1], others[one[0]][0]))
        candidates = [{"value": others[o][0], "rows": others[o][1], "changes": d} for o, d in found]
        to = candidates[0]["value"] if len(candidates) == 1 else None
        out.append({"value": alone[i][0], "rows": alone[i][1], "to": to, "candidates": candidates})
    return out


def _close(texts: list[str], others: list[str], extra: int) -> list[tuple[int, int, int]]:
    """Pairs of texts that are a typing error apart, the closest first: one change from 5 letters on, two from 9."""
    ours, theirs = ([i for i, t in enumerate(side) if len(t) >= 5] for side in (texts, others))
    if not ours or not theirs:
        return []
    both = [texts[i] for i in ours] + [others[i] for i in theirs]
    places = [*ours, *theirs]
    with duckdb.connect(":memory:") as connection:
        connection.execute(
            "CREATE TABLE v AS SELECT unnest(?::INTEGER[]) i, unnest(?::VARCHAR[]) t, unnest(?::VARCHAR[]) f, "
            "unnest(?::BOOLEAN[]) mine",
            [
                list(range(len(both))),
                both,
                [_fixed(t) for t in both],
                [n < len(ours) for n in range(len(both))],
            ],
        )
        pairs = "v one JOIN v two ON one.mine AND NOT two.mine"
        if parts := _pieces(both, 2 + extra):
            connection.execute(
                "CREATE TABLE p AS SELECT unnest(?::INTEGER[]) i, unnest(?::BIGINT[]) piece",
                [
                    [i for i, those in enumerate(parts) for _ in those],
                    [piece for those in parts for piece in those],
                ],
            )
            pairs = (
                f"(SELECT DISTINCT a.i AS x, b.i AS y FROM p a JOIN p b ON a.piece = b.piece AND a.i < {len(ours)} "
                f"AND b.i >= {len(ours)}) AS near JOIN v one ON one.i = near.x JOIN v two ON two.i = near.y"
            )
        found = connection.execute(
            f"SELECT one.i, two.i, damerau_levenshtein(one.t, two.t) AS d FROM {pairs} WHERE one.f = two.f "
            "AND abs(length(one.t) - length(two.t)) <= ? "
            "AND d <= CASE WHEN least(length(one.t), length(two.t)) >= 9 THEN 2 ELSE 1 END + ? ORDER BY 1, d, 2",
            [2 + extra, extra],
        ).fetchall()
    return [(places[a], places[b], d) for a, b, d in found]


def _group(kind: str, to: str, rows: int, others: list[tuple[str, int, int]]) -> dict:
    values = [{"value": v, "rows": n} | ({"changes": c} if c else {}) for v, n, c in others]
    step = {v["value"]: to for v in values}
    return {"kind": kind, "to": to, "rows": rows, "values": values, "replace": step}


def _errors(spelled: dict, shown: dict, total: dict, times: float, more: bool) -> list[dict]:
    """A rare spelling belongs to the common one that it is closest to. The common ones are settled first, so no value
    is replaced with one that goes itself."""
    keys = sorted((k for k in spelled if len(shown[k]) >= 5), key=lambda k: (-total[k], k))
    texts, extra = [shown[k] for k in keys], 1 if more else 0
    if not texts:
        return []
    with duckdb.connect(":memory:") as connection:
        connection.execute(
            "CREATE TABLE v AS SELECT unnest(?::INTEGER[]) i, unnest(?::VARCHAR[]) t, unnest(?::BIGINT[]) n, "
            "unnest(?::VARCHAR[]) f",
            [list(range(len(keys))), texts, [total[k] for k in keys], [_fixed(t) for t in texts]],
        )
        near_ones = "v rare JOIN v common ON true"
        if parts := _pieces(texts, 2 + extra):
            places = [i for i, those in enumerate(parts) for _ in those]
            connection.execute(
                "CREATE TABLE p AS SELECT unnest(?::INTEGER[]) i, unnest(?::BIGINT[]) piece",
                [places, [piece for those in parts for piece in those]],
            )
            near_ones = (
                "(SELECT DISTINCT a.i AS x, b.i AS y FROM p a JOIN p b ON a.piece = b.piece AND a.i <> b.i) AS one "
                "JOIN v rare ON rare.i = one.x JOIN v common ON common.i = one.y"
            )
        pairs = connection.execute(
            f"SELECT rare.i, common.i, damerau_levenshtein(rare.t, common.t) AS d FROM {near_ones} "
            "WHERE rare.i <> common.i AND rare.f = common.f AND common.n >= rare.n * ? "
            "AND abs(length(rare.t) - length(common.t)) <= ? "
            "AND d <= CASE WHEN least(length(rare.t), length(common.t)) >= 9 THEN 2 ELSE 1 END + ? "
            "ORDER BY rare.i, d, common.i",
            [times, 2 + extra, extra],
        ).fetchall()
    near: dict[int, list[tuple[int, int]]] = {}
    for rare, common, distance in pairs:
        near.setdefault(rare, []).append((common, distance))
    gone: set[int] = set()
    joined: dict[int, list[tuple[str, int, int]]] = {}
    for rare in sorted(near):  # the most common first
        if best := next(((c, d) for c, d in near[rare] if c not in gone), None):
            if rare in joined:  # others already go to this one, so it stays
                continue
            gone.add(rare)
            joined.setdefault(best[0], []).extend((v, n, best[1]) for v, n in spelled[keys[rare]])
    return [_group("perhaps", spelled[keys[c]][0][0], total[keys[c]], v) for c, v in sorted(joined.items())]


def _pieces(texts: list[str], changes: int) -> list[set[int]] | None:
    """What is left of the beginning, or the end, of each text without up to so many of its letters. Two texts that
    are that close have one of these in common, so only those need to be compared. None when that would not save
    work, for example because all texts begin alike."""
    best, least = None, len(texts) ** 2 / 4
    for end in (False, True):
        parts, found = [], Counter()
        for text in texts:
            piece = text[-START:] if end else text[:START]
            sizes = range(max(0, len(piece) - changes), len(piece) + 1)
            some = {hash(kept) for size in sizes for kept in combinations(piece, size)}
            parts.append(some)
            found.update(some)
        work = sum(n * n for n in found.values() if n > 1)
        if work < least:
            best, least = parts, work
    return best
