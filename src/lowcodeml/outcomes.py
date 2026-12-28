"""The names of the outcomes: rename them, join spellings of the same one, or treat one as unknown.

The list of old and new names stays with the table and goes into the split and the model. It is applied before the rows
are split, and reads nothing but the outcome itself, so it gives nothing away.
"""

from __future__ import annotations

import re
import unicodedata

import duckdb
import polars as pl

from . import data as tables
from . import portable as core
from . import store_files
from .portable import PipelineError
from .project import Store

COMPARED = 500  # more different outcomes are no classes, and are not compared
TIMES = 10  # rows of the usual spelling for each row of a typing error


def target_of(store: Store, table: str) -> str | None:
    return next((c for c, r in store.table_entry(table)["roles"].items() if r == "target"), None)


def names_of(store: Store, table: str) -> dict[str, str]:
    """Old to new names for the present target; an empty new name stands for unknown."""
    if store.manifest()["task"] != "classification":
        return {}
    kept = store.table_entry(table).get("outcomes", {})
    return kept.get("names", {}) if kept and kept["target"] == target_of(store, table) else {}


def look(store: Store, table: str) -> dict:
    """Every outcome with its rows and its new name, and which ones may be spellings of the same."""
    target, column = _column(store, table)
    names = names_of(store, table)
    counts = dict(column.cast(pl.String).drop_nulls().value_counts(sort=True, name="__rows").iter_rows())
    after: dict[str, int] = {}
    for name, rows in counts.items():
        if new := names.get(name, name):
            after[new] = after.get(new, 0) + rows
    ordered = sorted(counts.items(), key=lambda one: (-one[1], one[0]))
    return {
        "table": table,
        "target": target,
        "blank": column.null_count(),
        "outcomes": [{"name": n, "rows": r, "becomes": names.get(n, n)} for n, r in ordered[:COMPARED]],
        "different": len(counts),
        "names": names,
        "after": dict(sorted(after.items(), key=lambda one: (-one[1], one[0]))[:COMPARED]),
        "alike": alike(after) if len(after) <= COMPARED else [],
    }


def rename(store: Store, table: str, names: dict[str, str | None], revision: int | None = None) -> dict:
    """Keep new names for outcomes: {"OSLO": "Oslo", "?": None}. None, or an empty name, treats it as unknown, so its
    rows are not used. The whole list is replaced; an empty one takes all new names back."""
    target, column = _column(store, table)
    if not isinstance(names, dict) or any(v is not None and not isinstance(v, str) for v in names.values()):
        raise PipelineError(
            'Give the outcomes as old and new names, such as {"OSLO": "Oslo"}; null means unknown.'
        )
    known = set(column.cast(pl.String).drop_nulls().unique()) | set(names_of(store, table))
    if away := [n for n in names if n not in known]:
        raise PipelineError(f"'{away[0]}' is no outcome of '{target}'.", "not_found")
    wanted = {old: (new or "").strip() for old, new in names.items()}
    wanted = {old: new for old, new in wanted.items() if new != old}
    left = core.rename_outcomes(column, wanted).drop_nulls().cast(pl.String).unique().sort()
    if len(left) < 2:
        only = f"only '{left[0]}'" if len(left) else "no outcome"
        raise PipelineError(f"Then {only} would be left. At least two outcomes must stay.", "classes")

    def change(manifest: dict) -> None:
        entry = manifest["tables"][table]
        entry.pop("outcomes", None)
        if wanted:
            entry["outcomes"] = {"target": target, "names": wanted}

    if wanted != names_of(store, table):
        store.update(change, revision)
        store.audit("outcomes renamed", table=table, target=target, names=wanted)
    return look(store, table)


def _column(store: Store, table: str) -> tuple[str, pl.Series]:
    if store.manifest()["task"] != "classification":
        raise PipelineError("Only a project that predicts an outcome or a category has names of outcomes.")
    target = target_of(store, table)
    if target is None:
        raise PipelineError("Choose the target column first: the column you want to predict.", "no_target")
    column = store_files.read(tables.view_path(store, table), [target])[target]
    if column.dtype == pl.Boolean:
        raise PipelineError(f"'{target}' holds yes and no, so there is nothing to rename or join.")
    return target, column


def alike(counts: dict[str, int]) -> list[dict]:
    """Outcomes that may be spellings of a more common one: [{from, rows, to, to_rows, kind}]. First those that differ
    only in capitals, spaces, accents or signs, then perhaps typing errors. Numbers must be equal, so "stage 1" is never
    "stage 2"."""
    if len(counts) < 2:
        return []
    ordered = sorted(counts, key=lambda n: (-counts[n], n))
    texts = [_plain(n) for n in ordered]
    lines = [
        list(range(len(ordered))),
        texts,
        [" ".join(re.findall(r"\d+|\b\w\b", t)) for t in texts],
        [counts[n] for n in ordered],
    ]
    with duckdb.connect(":memory:") as connection:
        connection.execute(
            "CREATE TABLE v AS SELECT unnest(?::INTEGER[]) i, unnest(?::VARCHAR[]) t, unnest(?::VARCHAR[]) f, "
            "unnest(?::BIGINT[]) n",
            lines,
        )
        pairs = connection.execute(
            "SELECT rare.i, usual.i, rare.t = usual.t AS same, damerau_levenshtein(rare.t, usual.t) AS far "
            "FROM v rare JOIN v usual ON usual.i < rare.i AND rare.f = usual.f AND rare.t <> '' "
            "WHERE same OR (least(length(rare.t), length(usual.t)) >= 5 AND usual.n >= rare.n * ? "
            "AND far <= CASE WHEN least(length(rare.t), length(usual.t)) >= 9 THEN 2 ELSE 1 END) "
            "ORDER BY rare.i, far, usual.i",
            [TIMES],
        ).fetchall()
    goes: dict[int, tuple[int, bool]] = {}
    for rare, usual, same, _ in pairs:
        if rare not in goes:
            goes[rare] = goes[usual][0] if usual in goes else usual, same  # to where that one goes itself
    found = [
        {
            "from": ordered[i],
            "rows": counts[ordered[i]],
            "to": ordered[to],
            "to_rows": counts[ordered[to]],
            "kind": "the same" if same else "perhaps",
        }
        for i, (to, same) in goes.items()
    ]
    return sorted(found, key=lambda f: f["kind"] == "perhaps")


def _plain(name: str) -> str:
    text = unicodedata.normalize("NFKD", name.casefold())
    text = "".join(c for c in text if not unicodedata.combining(c))
    text = re.sub(r"(?<=\d)[.,](?=\d)|(?<!\w)[-+](?=\d)", lambda m: f" {ord(m[0])} ", text)  # 1.5 is not 15
    return " ".join(re.sub(r"[^\w+#]+|_", " ", text).split())
