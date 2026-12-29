"""Rows that are nearly the same: the same person or thing written down twice, with a typing error or a new address.

It only asks. Pairs are compared column by column, and each column adds evidence for or against by how often it would be
the same by chance (Fellegi and Sunter, 1969): the same rare surname says more than the same town. A person then says
which pairs are the same. The answers are kept beside the table, and two ordinary steps make a column from them that
has one value for all rows that are the same.
"""

from __future__ import annotations

import itertools
import re
import tempfile
from pathlib import Path

import duckdb
import numpy as np
import polars as pl

from . import counted, data
from . import portable as core
from .portable import ROW, PipelineError
from .project import ACTOR, Store
from .similar import plain

KINDS = ("name", "date", "code", "number")
MOST = 5_000_000  # pairs
MOST_COLUMNS, MOST_ROWS = 12, 2_000_000
BESIDE = 8  # other columns that a pair shows
ANSWERS = ("same", "different", "unsure")
SHOWN = 100
LETTERS = 4  # of a name, when nobody says how many
BY_CHANCE = 200_000  # pairs of any two rows, to see how often columns are nearly the same by chance
SAME, CLOSE, OTHER, BLANK = 2, 1, 0, -1
WORDS = {SAME: "same", CLOSE: "nearly", OTHER: "different", BLANK: "blank"}
# How often a column is different, nearly the same and the same in two rows of one person. A number is often a
# measurement, such as a weight, so another one says little.
USUAL = (0.05, 0.10, 0.85)
MEASURED = (0.50, 0.20, 0.30)
EXPECTED, SURELY_SAME = 0.02, 0.10  # pairs for each row that are the same: before looking, and at most
LIKELY, PERHAPS = 0.9, 0.5  # the chance from which a pair is called so
HIDDEN = "Test rows are set aside. A pair with one of them cannot be shown, so look for the same records before you do that."
FEW = 10  # a column with so few values tells rows apart, and finds none


def kinds_of(lf: pl.LazyFrame) -> dict[str, str]:
    """How each column is best compared. A person can say otherwise."""
    out = {}
    for column, dtype in lf.collect_schema().items():
        if column == ROW:
            continue
        if dtype in (pl.Date, pl.Datetime):
            out[column] = "date"
        elif dtype.is_numeric():
            out[column] = "code" if dtype.is_integer() and data.names_rows(column) else "number"
        elif dtype in (pl.String, pl.Boolean):
            out[column] = "name"
    texts = [c for c, k in out.items() if k == "name"]
    if texts:  # letters and digits without spaces are codes: a phone number, a postcode, A-1043
        digits = [
            (pl.col(c).cast(pl.String).str.contains(r"\d").mean().fill_null(0) > 0.8).alias(c) for c in texts
        ]
        seen = lf.select(digits).collect(engine="streaming").row(0, named=True)
        spaces = [
            (pl.col(c).cast(pl.String).str.contains(r"[a-z]{3}").mean().fill_null(0) < 0.2).alias(c)
            for c in texts
        ]
        bare = lf.select(spaces).collect(engine="streaming").row(0, named=True)
        out |= {c: "code" for c in texts if seen[c] and bare[c]}
    return out


def written(values: pl.Series, kind: str) -> pl.Series:
    """The values as they are compared. What is only written in another way is the same here."""
    if kind == "number":
        return values.cast(pl.Float64).fill_nan(None)
    if kind == "date":
        return values.cast(pl.Date).cast(pl.String)
    texts = values.cast(pl.String)
    each = texts.unique().drop_nulls()
    if kind == "code":
        made = [re.sub(r"[\W_]+", "", t).upper() for t in each]
    else:
        made = [" ".join(sorted(plain(t).split())) for t in each]
    return texts.replace_strict(each, pl.Series(made, dtype=pl.String), default=None).replace("", None)


def find(
    df: pl.DataFrame,
    kinds: dict[str, str],
    together: list[dict] | None = None,
    skip: set[tuple[int, int]] | None = None,
    progress=None,
) -> dict:
    """All pairs worth a look, the most alike first. `df` has a column for each of `kinds`; its rows are counted from 0.

    `together` says which rows are compared at all: those with the same value in one of these columns, or with the same
    first `letters` of it. Left out, each column that keeps the pairs few is one."""
    forms = pl.DataFrame({c: written(df[c], k) for c, k in kinds.items()})
    if progress:
        progress("Counting the pairs", None)
    chosen, counted = _together(forms, kinds, together)
    pairs = _pairs(forms, chosen)
    if progress:
        progress(f"Comparing {pairs.height:,} pairs", None)
    out = {"together": chosen, "ways": counted, "compared": pairs.height}
    if not pairs.height:
        return out | {"pairs": _table([], [], [], {}, []), "weights": {}}
    a, b = pairs["a"].to_numpy(), pairs["b"].to_numpy()
    levels = {c: _levels(forms[c], k, a, b) for c, k in kinds.items()}
    keep = ~np.logical_and.reduce([_identical(df[c], a, b) for c in df.columns])  # equal rows are another fix
    evidence, chance, weights = _weigh(
        forms, kinds, levels, a, b, [w["column"] for w in chosen if not w.get("letters")]
    )
    order = np.argsort(-evidence, kind="stable")
    order = order[keep[order]]
    if skip:
        order = np.array([i for i in order if (int(a[i]), int(b[i])) not in skip], dtype=np.int64)
    return out | {"pairs": _table(a, b, evidence, levels, order, chance), "weights": weights}


def _table(a, b, evidence, levels, order, chance=None) -> pl.DataFrame:
    if not len(order):
        kinds = {"a": pl.Int64, "b": pl.Int64, "evidence": pl.Float64, "chance": pl.Float64}
        return pl.DataFrame(schema=kinds)
    made = {"a": a[order], "b": b[order], "evidence": evidence[order], "chance": chance[order]}
    return pl.DataFrame(made | {f"is_{c}": v[order] for c, v in levels.items()})


def _identical(values: pl.Series, a: np.ndarray, b: np.ndarray) -> np.ndarray:
    codes = values.rank("dense").fill_null(0).to_numpy()
    return codes[a] == codes[b]


# ---- which pairs


def _key(forms: pl.DataFrame, way: dict) -> pl.Series:
    value = forms[way["column"]]
    return value.cast(pl.String).str.head(way["letters"]) if way.get("letters") else value


def _many(key: pl.Series) -> int:
    sizes = key.drop_nulls().value_counts(name="__n")["__n"].cast(pl.Int64)
    return int((sizes * (sizes - 1) // 2).sum())


def _together(
    forms: pl.DataFrame, kinds: dict[str, str], asked: list[dict] | None
) -> tuple[list[dict], list[dict]]:
    ways = [{"column": c} for c in kinds] + [
        {"column": c, "letters": LETTERS} for c, k in kinds.items() if k == "name"
    ]
    if asked:
        for way in asked:
            if way["column"] not in kinds:
                raise PipelineError(f"{way['column']} is not among the columns to compare.", "column_missing")
            if way.get("letters") is not None and (
                kinds[way["column"]] not in ("name", "code") or not 1 <= way["letters"] <= 20
            ):
                raise PipelineError("letters goes with a name or a code, and is from 1 to 20.")
        ways = asked
    counted = [w | {"pairs": _many(_key(forms, w))} for w in ways]
    if asked:
        if (total := sum(w["pairs"] for w in counted)) > MOST:
            worst = max(counted, key=lambda w: w["pairs"])
            raise PipelineError(
                f"This would compare up to {total:,} pairs, and at most {MOST:,} are possible. Most come from "
                f"{worst['column']}: choose a column with more different values, or more letters.",
                "too_large",
                [{"column": w["column"], "pairs": w["pairs"]} for w in counted],
            )
        return asked, counted
    chosen, total = [], 0
    for way in sorted(counted, key=lambda w: w["pairs"]):
        if forms[way["column"]].n_unique() > FEW and total + way["pairs"] <= MOST:
            chosen.append({k: v for k, v in way.items() if k != "pairs"})
            total += way["pairs"]
    if not chosen:  # a short table, or one whose columns have few values
        for way in sorted(counted, key=lambda w: w["pairs"]):
            if total + way["pairs"] <= MOST:
                chosen.append({k: v for k, v in way.items() if k != "pairs"})
                total += way["pairs"]
    if not chosen:
        raise PipelineError(
            f"Every column here would compare more than {MOST:,} pairs. Compare a column with more different values, "
            "such as a date of birth or a phone number.",
            "too_large",
        )
    return chosen, counted


def _pairs(forms: pl.DataFrame, ways: list[dict]) -> pl.DataFrame:
    found = []
    for way in ways:
        rows = pl.DataFrame({"key": _key(forms, way)}).with_row_index("a").drop_nulls().lazy()
        alone = rows.group_by("key").agg(pl.len().alias("n")).filter(pl.col("n") > 1).select("key")
        rows = rows.join(alone, on="key", how="semi")
        both = rows.join(rows.rename({"a": "b"}), on="key").filter(pl.col("a") < pl.col("b"))
        found.append(both.select(pl.col("a", "b").cast(pl.Int64)))
    return pl.concat(found).unique().sort("a", "b").collect(engine="streaming")


# ---- how alike a column is


def _levels(form: pl.Series, kind: str, a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """For each pair: the same, nearly the same, different, or blank in one of the two."""
    if kind == "number":
        values = form.to_numpy()
        one, two = values[a], values[b]
        apart, size = np.abs(one - two), np.maximum(np.abs(one), np.abs(two))
        found = np.where(apart == 0, SAME, np.where(apart <= 0.02 * size, CLOSE, OTHER))
        return np.where(np.isnan(one) | np.isnan(two), BLANK, found).astype(np.int8)
    values = form.unique().drop_nulls().sort()
    codes = form.replace_strict(values, pl.Series(range(len(values)), dtype=pl.Int64), default=-1).to_numpy()
    one, two = codes[a], codes[b]
    out = np.full(len(a), OTHER, dtype=np.int8)
    out[one == two] = SAME
    out[(one < 0) | (two < 0)] = BLANK
    rest = np.flatnonzero(out == OTHER)
    if not len(rest):
        return out
    low, high = np.minimum(one[rest], two[rest]), np.maximum(one[rest], two[rest])
    each, back = np.unique(low * len(values) + high, return_inverse=True)
    near = _near(values, kind, each // len(values), each % len(values))
    out[rest[near[back]]] = CLOSE
    return out


# `m` marks which letters a text has: so many changes can only add and take away twice as many. That is quick to see and
# spares most comparisons.
_CHANGED = (
    "abs(o.n - w.n) <= {0} AND bit_count(xor(o.m, w.m)) <= 2 * {0} AND damerau_levenshtein(o.t, w.t) <= {0}"
)
_REST = "array_to_string(list_filter({0}.w, lambda x: NOT list_contains({1}.w, x)), ' ')"
_WORDS = (
    "(SELECT damerau_levenshtein(r.a, r.b) <= CASE WHEN least(length(r.a), length(r.b)) >= 9 THEN 2 "
    "WHEN least(length(r.a), length(r.b)) >= 4 THEN 1 ELSE 0 END "
    f"FROM (SELECT {_REST.format('o', 'w')} AS a, {_REST.format('w', 'o')} AS b) r)"
)
_NEARLY = {
    # One change from 4 letters on and two from 9 in the words that differ, because relatives share the other words. Or
    # all words of the one are in the other: Anna and Anna Maria.
    "name": f"(abs(o.n - w.n) <= 2 AND bit_count(xor(o.m, w.m)) <= 4 AND {_WORDS}) "
    "OR (len(o.w) < len(w.w) AND list_has_all(w.w, o.w)) OR (len(w.w) < len(o.w) AND list_has_all(o.w, w.w))",
    "code": f"least(o.n, w.n) >= 4 AND {_CHANGED.format(1)}",
    # One digit, two digits next to each other, or day and month swapped.
    "date": f"({_CHANGED.format(1)}) OR (o.t[1:4] = w.t[1:4] AND o.t[6:7] = w.t[9:10] AND o.t[9:10] = w.t[6:7])",
}


def _letters(text: str) -> int:
    marks = 0
    for letter in text:
        marks |= 1 << ord(letter) % 62
    return marks


def _near(values: pl.Series, kind: str, one: np.ndarray, two: np.ndarray) -> np.ndarray:
    """Which of these pairs of different values are nearly the same."""
    texts = values.cast(pl.String)
    made = pl.DataFrame({"t": texts, "m": pl.Series([_letters(t) for t in texts], dtype=pl.Int64)})
    made = made.with_columns(n=pl.col("t").str.len_chars().cast(pl.Int64), w=pl.col("t").str.split(" "))
    with tempfile.TemporaryDirectory(prefix="ithax-ml-") as folder, duckdb.connect(":memory:") as connection:
        texts, pairs = (Path(folder) / n for n in ("texts.parquet", "pairs.parquet"))
        made.with_row_index("i").write_parquet(texts)
        pl.DataFrame({"x": one, "y": two}).with_row_index("n").write_parquet(pairs)
        connection.execute("CREATE TABLE v AS FROM read_parquet(?)", [str(texts)])
        found = connection.execute(
            "SELECT p.n FROM read_parquet(?) p JOIN v o ON o.i = p.x JOIN v w ON w.i = p.y "
            f"WHERE {_NEARLY[kind]}",
            [str(pairs)],
        ).fetchnumpy()["n"]
    out = np.zeros(len(one), dtype=bool)
    out[np.asarray(found, dtype=np.int64)] = True
    return out


# ---- what it all says together


def _weigh(
    forms: pl.DataFrame,
    kinds: dict[str, str],
    levels: dict[str, np.ndarray],
    a: np.ndarray,
    b: np.ndarray,
    whole: list[str],
) -> tuple[np.ndarray, np.ndarray, dict]:
    """The evidence of each pair in bits, the chance that both are the same, and what each column adds at most. `whole`
    are the columns of which all equal pairs are here."""
    rows = forms.height
    picks = np.random.default_rng(0)
    x, y = picks.integers(0, rows, BY_CHANCE), picks.integers(0, rows, BY_CHANCE)
    x, y = x[x != y], y[x != y]
    usual = {c: MEASURED if k == "number" else USUAL for c, k in kinds.items()}
    unlike, told = {}, {}  # how likely this is for two different ones: rare values say more
    for column, kind in kinds.items():
        by_chance, level = _levels(forms[column], kind, x, y), levels[column]
        known = max((by_chance != BLANK).sum(), 1)
        same, close = (float(((by_chance == k).sum() + 0.5) / (known + 1)) for k in (SAME, CLOSE))
        value = forms[column]
        each = value.to_frame("v").select(pl.len().over("v")).to_series().to_numpy()
        # How often another row has this value by chance: without the two rows themselves, or a small table finds nothing.
        share = np.maximum(each - 2.0, 0.5) / max(value.len() - value.null_count(), 1)
        other = max(1 - close - same, 0.01)
        unlike[column] = np.where(level == SAME, share[a], np.where(level == CLOSE, close, other))
        told[column] = float(np.log2(usual[column][SAME] / np.median(share)))
    # People at one address share the town and often the telephone. What comes along with another column adds little.
    order = sorted(kinds, key=lambda c: -told[c])
    evidence = np.zeros(len(a))
    for at, column in enumerate(order):
        level, by_chance = levels[column], unlike[column]
        for before in order[:at]:
            if before not in whole:
                continue
            equal = levels[before] == SAME
            known = (equal & (level != BLANK)).sum()
            for k in (SAME, CLOSE):
                both, spare = equal & (level == k), SURELY_SAME * rows  # so many can be what we look for
                along = max(both.sum() - spare * usual[column][k], 0) / max(known - spare, 1)
                by_chance = np.where(both, np.maximum(by_chance, min(along, usual[column][k])), by_chance)
        there = level != BLANK
        evidence[there] += np.log2(np.array(usual[column])[level[there]] / by_chance[there])
    # Among all pairs of rows, not only among those compared: these were chosen because they are the same somewhere.
    odds = np.log2(EXPECTED * 2 / max(rows - 1, 1))
    return evidence, 1 / (1 + np.exp2(-np.clip(evidence + odds, -500, 500))), told


# ---- a table of the project


def near(
    store: Store,
    table: str,
    compare: list[str] | dict[str, str] | None = None,
    together: list[str | dict] | None = None,
    id: str | None = None,
    shown: int = SHOWN,
    progress=None,
) -> dict:
    """Pairs of rows that may be the same person or thing, the most alike first, without those that somebody has judged.

    `compare` are the columns to look at, or how: {"name": "name", "born": "date"}, each as name, date, code or number.
    `together` says which rows are compared at all: those that are the same in one of these columns, or in the first
    letters of it: ["born", {"column": "name", "letters": 4}]. `id` names each row, for the answers. An assistant gets
    numbers only, no pair: whether two people are one is a question for a person."""
    if not 1 <= shown <= 1_000:
        raise PipelineError("shown must be from 1 to 1,000.")
    lf, scope = data.scoped_scan(store, table)
    schema, entry = lf.collect_schema(), store.table_entry(table)
    names = [c for c in schema if c != ROW]
    before = entry.get("near") or {}
    own = before.get("name")
    guess = {c: k for c, k in kinds_of(lf).items() if c != own}
    rows = lf.select(pl.len()).collect().item()
    if rows > MOST_ROWS:
        raise PipelineError(
            f"{table} has {rows:,} rows, and at most {MOST_ROWS:,} are compared.", "too_large"
        )
    naming = _naming(lf, [c for c in names if c != own], rows, entry["roles"])
    if id is not None and id not in names:
        raise PipelineError(f"No column named {id}.", "column_missing")
    id = id or (before.get("id") if before.get("id") in naming else None) or next(iter(naming), None)
    if id is not None and id not in naming:
        raise PipelineError(
            f"{id} is blank or the same in several rows, so it cannot name each row.", "twice"
        )
    kinds = _asked(compare, guess, {id, own}, entry["roles"], lf)
    ways = [w if isinstance(w, dict) else {"column": w} for w in together or []]
    exact = data.scoped_scan(store, table, exact=True)[0].select(names).collect(engine="streaming")
    df = core.widened(exact)
    ids = df[id].to_list() if id else []
    answers = {k: before.get(k, []) for k in ANSWERS} if before.get("id") == id else {}
    at = {_text(v): i for i, v in enumerate(ids)}
    known = {k: [p for p in each if {*map(_text, p)} <= at.keys()] for k, each in answers.items()}
    judged = {tuple(sorted(at[_text(v)] for v in p)) for each in known.values() for p in each}
    # Who is the same as a third one needs no question. Large groups are rare, and asked about again.
    together_now: dict[str, list[int]] = {}
    for one, to in groups_of(known["same"] if known else []).items():
        together_now.setdefault(to, []).append(at[one])
    judged |= {p for g in together_now.values() for p in itertools.combinations(sorted(g[:50]), 2)}
    all_ = df.select(c for c in names if c not in (id, own) or c in kinds)
    found = find(all_, kinds, ways, judged, progress)
    pairs, others = found.pop("pairs"), [c for c in names if c not in (id, own)]
    likely = int((pairs["chance"] >= LIKELY).sum())
    perhaps = int((pairs["chance"] >= PERHAPS).sum()) - likely
    out = {
        "table": table,
        "columns": guess,
        "naming": naming,
        "id": id,
        "compare": kinds,
        **found,
        "likely": likely,
        "perhaps": perhaps,
        "left": pairs.height,
        "answered": {k: len(v) for k, v in answers.items()},
        "name": own or "same_record",
        "note": scope["note"],
        "others": others,
        "equal": _equal(exact.select(others)) if id else 0,
        "hidden": data.lock_of(store, table) is not None,
    }
    if (few := counted.least(store)) is not None:
        out |= {k: "a few" for k in ("likely", "perhaps", "compared", "equal") if 0 < out[k] < few}
        return {k: v for k, v in out.items() if k not in ("weights", "ways", "left", "answered", "others")}
    more = [c for c in names if c not in {*kinds, id, own}][:BESIDE]
    top = pairs.head(shown)
    types = data.table_types(store, table)
    beside = [
        data.json_rows(core.as_clocks(df[top[side]].select([*kinds, *more]), types)) for side in ("a", "b")
    ]
    out["judged"] = [{"ids": list(p), "answer": k} for k in ANSWERS for p in answers.get(k, [])]
    out["pairs"] = [
        {
            "ids": [ids[r["a"]], ids[r["b"]]] if id else None,
            "alike": "very" if r["chance"] >= LIKELY else "perhaps" if r["chance"] >= PERHAPS else "little",
            "evidence": round(r["evidence"], 1),
            "values": [
                {
                    "column": c,
                    "values": [one[c], two[c]],
                    **({"is": WORDS[r[f"is_{c}"]]} if c in kinds else {}),
                }
                for c in [*kinds, *more]
            ],
        }
        for r, one, two in zip(top.iter_rows(named=True), *beside, strict=True)
    ]
    return out


def _equal(df: pl.DataFrame) -> int:
    """How many rows are there already, in all columns but the ID. "Remove repeated rows" takes them away."""
    return df.height - df.n_unique() if df.width else 0


def judged_in(entry: dict, steps: list[dict]) -> list:
    """What these steps make of the answers of a person: an assistant may not change it unasked."""
    if not (name := (entry.get("near") or {}).get("name")):
        return []
    out = []
    for at, step in enumerate(steps):
        if not isinstance(step, dict):
            continue
        writes = {step.get("name")} if step.get("op") == "derive" else core.changes(step)
        if _before(steps[at + 1 :], name) in writes:
            out.append(step)
    return out


def _text(value) -> str:
    return str(value)


def _naming(lf: pl.LazyFrame, names: list[str], rows: int, roles: dict[str, str]) -> list[str]:
    """The columns that are different in every row, first the one with the use Id."""
    schema = lf.collect_schema()
    can = [c for c in names if schema[c] == pl.String or schema[c].is_integer()]
    if not can or rows < 2:
        return []
    every = lf.select(
        ((pl.col(c).n_unique() == pl.len()) & (pl.col(c).null_count() == 0)).alias(c) for c in can
    )
    seen = every.collect(engine="streaming").row(0, named=True)
    found = [c for c in can if seen[c]]
    return sorted(found, key=lambda c: (roles.get(c) != "id", not data.names_rows(c)))


def _asked(
    compare, guess: dict[str, str], away: set[str | None], roles: dict[str, str], lf: pl.LazyFrame
) -> dict[str, str]:
    if compare:
        kinds = compare if isinstance(compare, dict) else {c: guess.get(c, "name") for c in compare}
        schema = lf.collect_schema()
        for column, kind in kinds.items():
            if column not in schema or column == ROW:
                raise PipelineError(f"No column named {column}.", "column_missing")
            if kind not in KINDS:
                raise PipelineError(f"{column} can be compared as {', '.join(KINDS)}. Got: {kind!r}.")
            if kind == "date" and not schema[column].is_temporal():
                raise PipelineError(f"{column} holds no dates. Change its type first.")
            if kind == "number" and not schema[column].is_numeric():
                raise PipelineError(f"{column} holds no numbers. Change its type first.")
        if len(kinds) > MOST_COLUMNS:
            raise PipelineError(f"Compare at most {MOST_COLUMNS} columns.")
        return dict(kinds)
    # What is about the row and not about the person, such as the answer to predict, says little.
    kept = [c for c in guess if c not in away and roles.get(c) not in ("target", "weight", "event", "ignore")]
    if not kept:
        raise PipelineError("No column here can be compared.")
    kept.sort(key=lambda c: guess[c] == "number")
    several = (
        lf.select(pl.col(c).n_unique().alias(c) for c in kept).collect(engine="streaming").row(0, named=True)
    )
    kept = [c for c in kept if several[c] > 1][:MOST_COLUMNS]
    return {c: guess[c] for c in guess if c in kept}


# ---- the answers


def groups_of(pairs: list[list]) -> dict[str, str]:
    """For each row that is the same as others: the one that is named first among them. As text."""
    parent: dict[str, str] = {}

    def top(one: str) -> str:
        while parent[one] != one:
            parent[one] = parent[parent[one]]
            one = parent[one]
        return one

    first: dict[str, int] = {}
    for a, b in pairs:
        for one in (_text(a), _text(b)):
            parent.setdefault(one, one)
            first.setdefault(one, len(first))
        low, high = sorted((top(_text(a)), top(_text(b))), key=first.__getitem__)
        parent[high] = low
    return {one: top(one) for one in parent}


def answer(
    store: Store,
    table: str,
    id: str,
    same: list[list] = (),
    different: list[list] = (),
    unsure: list[list] = (),
    forget: list[list] = (),
    name: str | None = None,
    keep_together: bool = True,
    revision: int | None = None,
) -> dict:
    """Keep what a person said about pairs, each by its two IDs, and make the column that has one value for rows that are
    the same. Later answers join the earlier ones and win over them; those in `forget` are taken back. With `keep_together` the new column gets the use
    Group, so that no pair is on both sides of a split."""
    if ACTOR.get():
        raise PipelineError(
            "Only a person can say which rows are the same, on the page 'Clean this table'.", "people"
        )
    entry, now = store.table_entry(table), data.names_now(store, table)
    before = entry.get("near") or {}
    if before and before["id"] != id and any(before[k] for k in ANSWERS):
        raise PipelineError(
            f"Your earlier answers name the rows by {before['id']}. Choose that column again.", "usage"
        )
    lf, _ = data.scoped_scan(store, table)
    schema = lf.collect_schema()
    if id not in schema or id == ROW:
        raise PipelineError(f"No column named {id}.", "column_missing")
    name = name or before.get("name") or _free("same_record", schema)
    kept = {k: {_pair(p): list(p) for p in before.get(k, [])} for k in ANSWERS}
    for kind, pairs in zip(ANSWERS, (same, different, unsure), strict=True):
        for pair in pairs:
            if len(pair) != 2 or _text(pair[0]) == _text(pair[1]):
                raise PipelineError("Each answer needs the IDs of two rows.")
            for others in kept.values():
                others.pop(_pair(pair), None)
            kept[kind][_pair(pair)] = list(pair)
    for pair in forget:
        for each in kept.values():
            each.pop(_pair(pair), None)
    there = {_text(v) for v in lf.select(id).collect()[id]}
    said = {_text(v) for pairs in (same, different, unsure) for p in pairs for v in p}
    if gone := sorted(said - there):
        raise PipelineError(f"No row that you can see has {id} = {gone[0]}.", "absent")
    groups = groups_of(list(kept["same"].values()))
    for a, b in kept["different"].values():
        if groups.get(_text(a), 0) == groups.get(_text(b), 1):
            raise PipelineError(
                f"You said that {a} and {b} are different, but both are the same as {groups[_text(a)]}. Change one of "
                "these answers first.",
                "answers_differ",
                [{"ids": [a, b], "same_as": groups[_text(a)]}],
            )
    answers = {"id": id, "name": name, **{k: list(v.values()) for k, v in kept.items()}}
    steps = _steps(entry["steps"], before.get("name"), answers, groups, now)
    if steps != entry["steps"]:
        data.set_steps(store, table, steps, revision)

    def change(manifest: dict) -> None:
        manifest["tables"][table]["near"] = answers

    store.update(change)
    roles, use = store.table_entry(table)["roles"], None
    if groups and keep_together and roles.get(name) != "group":
        if other := next((c for c, r in roles.items() if r == "group"), None):
            use = f"{other} keeps the use Group. Only one column can have it."
        else:
            data.set_roles(store, table, {name: "group"})
    store.audit("same rows judged", table=table, **{k: len(v) for k, v in kept.items()})
    return {
        "table": table,
        "name": name if groups else None,
        "answered": {k: len(v) for k, v in kept.items()},
        "groups": len(set(groups.values())),
        "rows": len(groups),
        "group": store.table_entry(table)["roles"].get(name) == "group",
        "note": use or "",
    }


def _pair(pair: list) -> tuple[str, str]:
    return tuple(sorted(map(_text, pair)))


def _free(wanted: str, taken) -> str:
    name, number = wanted, 2
    while name in taken:
        name, number = f"{wanted}_{number}", number + 1
    return name


def _before(steps: list[dict], name: str) -> str:
    """How a column was called before these steps gave it another name."""
    for step in reversed(steps):
        if step["op"] == "rename":
            name = next((old for old, new in step["names"].items() if new == name), name)
    return name


def _steps(
    steps: list[dict], was: str | None, answers: dict, groups: dict[str, str], names: dict
) -> list[dict]:
    """The table steps with the two that make the column: a copy of the ID, in which rows that are the same get the ID of
    the first of them. Both stay where they were, with the names that the columns had there."""
    name, id = answers["name"], answers["id"]
    values = {one: to for one, to in groups.items() if one != to}
    for at, step in enumerate(steps):
        if was and step["op"] == "derive" and step["name"] == _before(steps[at:], was):
            name, id = step["name"], _before(steps[at:], id)
            rest = steps[at + 1 :]
            ours = next(
                (i for i, s in enumerate(rest) if s["op"] == "replace" and s.get("column") == name), None
            )
            rest = [s for i, s in enumerate(rest) if i != ours]
            break
    else:
        at, rest = len(steps), []
        if groups and name in names.values():
            raise PipelineError(f"There is already a column {name}. Choose another name.", "exists")
    made = [
        {"op": "derive", "name": name, "formula": core.written(id)},
        {"op": "replace", "column": name, "values": values, "type": "text", "alone": True},
    ]
    return [*steps[:at], *(made if groups else []), *rest]
