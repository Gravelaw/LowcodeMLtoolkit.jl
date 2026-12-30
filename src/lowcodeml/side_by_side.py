"""Two runs side by side: what was set otherwise, their scores fold by fold, and whether they go wrong on the same rows.

Everything is read from what both runs have stored: their settings and their answers for held-out rows. Nothing is
trained and nothing is saved. Runs that were validated on different rows only show their settings.
"""

from __future__ import annotations

from typing import Any

import numpy as np

from . import portable_forecast as pf
from . import scores, store_files, training
from .portable import (
    DEFAULT_PREP,
    EXPECTED_WORDS,
    FOLD,
    MORE_PREP,
    ROW,
    PipelineError,
    higher_is_better,
    is_multiclass,
    is_survival,
    mean_loss,
    scale_of,
)
from .project import ACTOR, Store
from .report import step_told
from .words import listed, num, plural

OTHER_KIND = "Other kind of model"
# The settings of the preparation, in the words of the form (ui/prep.js).
_PREP = {
    "numeric_missing": "Fill missing numbers with",
    "label_missing": "Missing labels",
    "missing_flag": "Mark where a value was missing",
    "scale": "Scale numbers by",
    "max_categories": "Labels kept per column",
    "rare_from": "Rows from which a label stands alone",
    "new_labels": "A label that training never had",
    "outliers": "Extreme numbers",
    "transform": "Pull in long tails",
    "bins": "Put numbers in groups",
    "categories": "Labels",
    "text": "Text",
    "max_words": "Words kept per column",
    "interactions": "Products of two numbers to add",
    "select": "Columns to keep",
    "pca": "Mix numbers into components (PCA)",
    "groups": "Groups of similar rows",
    "unusual": "How unusual each row is",
    "dates": "Dates",
    "separator": "What stands between the answers",
    "fewest": "Rows an answer needs",
    "max_answers": "Answers kept",
    "piece_columns": "Columns made of the pieces",
    "piece_from": "Letters of the shortest piece",
    "piece_to": "Letters of the longest piece",
    "max_pieces": "Pieces known",
    "copies": "Columns that say the same",
    "alike": "Say the same from this share of rows on",
}
_VALUES: dict[str, dict] = {
    "numeric_missing": {
        "auto": "what suits each column",
        "median": "middle value (median)",
        "mean": "average",
        "common": "most common value",
        "estimate": "an estimate from the other columns",
        "zero": "zero",
        "keep": "nothing, they stay blank",
    },
    "new_labels": {"average": "answer it like an average row", "refuse": "refuse the row"},
    "label_missing": {"own": "count as an answer of their own", "common": "most common label"},
    "scale": {
        "standard": "average and spread",
        "robust": "middle and quartiles (robust)",
        "minmax": "lowest to highest (min-max)",
        "off": "off",
    },
    "outliers": {
        "keep": "keep as they are",
        "iqr": "limit outliers",
        "far": "limit far outliers only",
        "percentile": "limit the outer 1% on each side",
    },
    "transform": {"none": "no", "auto": "only skewed columns", "power": "every column"},
    "categories": {
        "labels": "one column per label",
        "target": "average target per label",
        "auto": "average target if over 20 labels",
    },
    "text": {
        "auto": "count words in sentences",
        "words": "always count words",
        "labels": "treat as labels",
        "answers": "several answers per cell",
        "pieces": "pieces of letters",
        "auto_answers": "what suits each column",
    },
    "dates": {"number": "one number", "parts": "also hour, weekday and month"},
    "select": {"all": "all", "auto": "only columns that help"},
    "copies": {"keep": "keep all", "drop": "keep one"},
    "bins": {0: "no"},
    "pca": {0: "no"},
    "groups": {0: "no"},
}
_SCALES = {"none": "as it is", "log": "logarithm", "both_sides": "both sides of 0", "share": "share"}


def side_by_side(
    store: Store, first: str | int, second: str | int | None = None, metric: str | None = None
) -> dict:
    """Two runs in detail. Without a `second` run, the best other one on the same rows."""
    one = training.get_model_run(store, first)
    other = _best_other(store, one) if second is None else training.get_model_run(store, second)
    if one["id"] == other["id"]:
        raise PipelineError("Choose two different runs.", "usage")
    if one["task"] != other["task"]:
        raise PipelineError("These runs answer different kinds of questions, so nothing can be compared.")
    metric = metric or one["metric"]
    if apart := scores.other_times(metric, [r for r in (one, other) if metric in r["summary"]]):
        found = {
            "higher_is_better": higher_is_better(metric, one["spec"]),
            "comparable": False,
            "message": apart,
        }
    else:
        found = training.compare(store, [other["id"], one["id"]], metric)
    about = [_about(r) for r in (one, other)]
    out = {
        "runs": about,
        "metric": metric,
        "metric_name": scores.name_of(metric),
        "higher_is_better": found["higher_is_better"],
        "comparable": found["comparable"],
        "message": found["message"],
        "settings": settings(store, one, other),
        "scores": [],
        "agreement": None,
    }
    if not found["comparable"]:
        out["message"] = f"{found['message']} So only their settings are shown."
        return {**out, "sentence": out["message"]}
    row = found["runs"][1]
    out |= {k: row[k] for k in ("difference", "interval", "clear", "chosen_here", "better_folds") if k in row}
    out["scores"] = _scores(one, other, metric)
    out["agreement"] = agreement(store, one, other)
    out["sentence"] = _sentence(one, other, metric, row, found["higher_is_better"])
    return out


def _about(run: dict) -> dict:
    kind = training.kind_of(run)
    return {"id": run["id"], "label": run["label"], "model": run["model"], "kind": kind}


def _best_other(store: Store, run: dict) -> dict:
    metric = run["metric"]
    others = [
        r
        for r in training.list_runs(store)
        if r["split"] == run["split"]
        and r["id"] != run["id"]
        and not r["about"]["hidden"]
        and metric in r["summary"]
        and scores.same_meaning(metric, run, r)
    ]
    if not others:
        raise PipelineError(
            f"No other run was validated on the same rows as run {run['id']}. Train another one first.",
            "usage",
        )
    return min(others, key=lambda r: mean_loss(metric, r["summary"], r["spec"]))


def beside_words(row: dict, higher: bool) -> str:
    """How a run does beside the one it is compared with, from a line of `training.compare`."""
    difference = row.get("difference")
    if not difference:
        return "the same"
    better = "better" if (difference > 0) == higher else "worse"
    if row.get("clear"):
        return f"clearly {better}"
    if row.get("chosen_here"):
        return f"{better}, but it won a search here, so it may be luck"
    return f"{better}, could be chance{' among ' + str(row['many']) + ' runs' if row.get('many') else ''}"


def _sentence(one: dict, other: dict, metric: str, row: dict, higher: bool) -> str:
    if metric not in one["summary"] or metric not in other["summary"]:
        return ""
    mine, theirs = (scores.said(metric, r["summary"][metric]["mean"]) for r in (one, other))
    said = beside_words(row, higher)
    if row.get("chosen_here"):  # either of them can have won it
        said = said.replace("it won", "one of them won")
    than = "as" if said == "the same" else "than"
    text = (
        f"By {scores.in_words(metric)}, run {one['id']} is {said.partition(',')[0]} {than} run {other['id']}"
    )
    more = said.partition(", ")[2]
    return f"{text}: {mine} against {theirs}{', which ' + more if more == 'could be chance' else ', ' + more if more else ''}."


# ---- what was set otherwise


def settings(store: Store, one: dict, other: dict) -> list[dict]:
    """Every setting of both runs in words: {setting, column, first, second, same}. The settings of two kinds of model
    say nothing beside each other, so there one line names both."""
    a, b = one["spec"], other["spec"]
    out: list[dict] = []

    def add(name: str, mine: Any, theirs: Any, said: Any = str, **more: Any) -> None:
        out.append(
            {"setting": name, "first": said(mine), "second": said(theirs), "same": mine == theirs} | more
        )

    if one["split"] != other["split"]:
        _rows(store, one, other, add)
    add("Model", training.kind_of(one), training.kind_of(other))
    lacks, more = (
        [c for c in x if c not in y]
        for x, y in ((b["features"], a["features"]), (a["features"], b["features"]))
    )
    names = listed if lacks or more else (lambda c: plural(len(c), "column"))
    if lacks or more:
        out.append(
            {
                "setting": "Inputs",
                "first": f"with {names(more, 20)}" if more else "without these",
                "second": f"with {names(lacks, 20)}" if lacks else "without these",
                "same": False,
            }
        )
    else:
        add("Inputs", a["features"], b["features"], names)
    if one["model"] == other["model"]:
        mine, theirs = (training.settled(r["model"], r["task"], r["spec"]["params"]) for r in (one, other))
        for key in dict.fromkeys([*mine, *theirs]):
            if key != "network":
                add(key, mine.get(key), theirs.get(key), _value, param=key)
    else:
        out.append(
            {"setting": "Settings of the model", "first": OTHER_KIND, "second": OTHER_KIND, "same": False}
        )
    if "prep" in a and "prep" in b:
        _preparation(a["prep"], b["prep"], add)
    _learning(one, other, add)
    return out


def _value(value: Any) -> str:
    if value is None:
        return "–"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, list | tuple):
        return ", ".join(map(str, value))
    return num(value) if isinstance(value, float) else str(value)


_MEANT = {
    "meaning": "What it means",
    "order": "Order of the steps",
    "steps": "Steps go in as",
    "expected": "Categories without rows",
}


def _expected(rules: dict | None) -> str:
    """The categories somebody listed though no row has them, and what a model does with each."""
    if not rules:
        return "none listed"
    if ACTOR.get():
        return f"{len(rules):,} listed"
    return "; ".join(
        f"{code}: {EXPECTED_WORDS[rule.get('do')]}{' ' + rule['like'] if rule.get('like') else ''}"
        for code, rule in rules.items()
    )


def _preparation(mine: dict, theirs: dict, add: Any) -> None:
    usual = {**DEFAULT_PREP, **MORE_PREP}

    def of(prep: dict, key: str, column: str | None = None) -> Any:
        own = prep.get("columns", {}).get(column, {}) if column else {}
        value = own.get(key, prep.get(key, usual.get(key)))
        return scale_of({"scale": value}) if key == "scale" else value

    def words(key: str) -> Any:
        known = _VALUES.get(key, {})
        return lambda v: known.get(v) if not isinstance(v, (bool, list, dict)) and v in known else _value(v)

    for key, name in _PREP.items():
        if key in mine or key in theirs:
            add(name, of(mine, key), of(theirs, key), words(key))
    own = [(c, k) for p in (mine, theirs) for c, s in p.get("columns", {}).items() for k in s]
    for column, key in dict.fromkeys(own):
        values = of(mine, key, column), of(theirs, key, column)
        said = _expected if key == "expected" else words(key)
        add(f"{_PREP.get(key, _MEANT.get(key, key))}: {column}", *values, said, column=column)


def _learning(one: dict, other: dict, add: Any) -> None:
    """What stands beside the model and the preparation: the target, the chances, the weights and the seeds."""
    a, b = one["spec"], other["spec"]

    def scale(spec: dict) -> str:
        if spec.get("log_target"):
            return "logarithm of 1 + the value"
        own = spec.get("target_scale") or {}
        said = _SCALES.get(own.get("scale", "none"), "as it is")
        return said + (f", answering with the {own['answer']}" if own.get("answer") else "")

    if is_survival(a):
        add("Chances for the time", a["times"][0], b["times"][0], _value)
    if one["task"] == "regression":
        add("Learn the target as", scale(a), scale(b))
        if a.get("range") or b.get("range"):
            add("Range around an answer", a.get("range"), b.get("range"), _around)
    if one["task"] == "classification":
        ways = {"auto": "automatic", "yes": "always", "no": "never"}
        add("Correct the chances", *(ways[s.get("calibrate", "no")] for s in (a, b)))
        if not is_multiclass(a):
            add("Yes from a chance of", *(round(s["threshold"], 6) for s in (a, b)), lambda v: f"{v:.1%}")
        if any(s.get("smote") for s in (a, b)):
            add("Made-up rows (SMOTE)", a.get("smote"), b.get("smote"), _made_up)
    if a.get("weight") != b.get("weight"):
        add("Weight of each row", *(s.get("weight") or "none" for s in (a, b)))
    if a.get("weight") or b.get("weight"):
        add("Learned with the weights", *(s.get("learn_weight", True) for s in (a, b)), _value)
    if a.get("directions") or b.get("directions"):
        add("One direction per column", *(s.get("directions") or {} for s in (a, b)), _ways)
    if a.get("seeds", 1) != 1 or b.get("seeds", 1) != 1:
        add("Models averaged", a.get("seeds", 1), b.get("seeds", 1))
    add("Seed", a["seed"], b["seed"])


def _around(asked: dict | None) -> str:
    if not asked:
        return "none"
    return f"{asked['share']:.0%} of the real values, " + (
        {"row": "wider for hard rows", "same": "the same width for every row"}.get(
            asked["width"], "both ends learned by the network"
        )
    )


def _made_up(smote: dict | None) -> str:
    return f"{smote['share']:.0%} as many, {plural(smote['neighbours'], 'neighbour')}" if smote else "no"


def _ways(directions: dict) -> str:
    return ", ".join(f"{c} only {way}" for c, way in directions.items()) or "none"


def _rows(store: Store, one: dict, other: dict, add: Any) -> None:
    """Why two runs were validated on different rows: another table or import, other steps, or another way to split."""
    a, b = (training.get_split(store, r["split"]) for r in (one, other))
    add("Table", a["table"], b["table"])
    if a["table"] == b["table"]:
        add("Import", a["snapshot"], b["snapshot"], lambda s: s[:12])
    mine, theirs = a["steps"], b["steps"]
    if mine != theirs:
        add(
            "Steps of the table",
            *(
                "; ".join(step_told({**one, "saved": None}, store) for one in s) or "none"
                for s in (mine, theirs)
            ),
        )
    add("Target", a["target"], b["target"])
    names = {
        "strategy": "Way to split",
        "folds": "Folds",
        "test_size": "Share of test rows",
        "keep": "Test rows kept from",
        "seed": "Seed of the split",
    }
    for key, name in names.items():
        add(name, a["settings"].get(key), b["settings"].get(key), _value)


# ---- scores


def _scores(one: dict, other: dict, metric: str) -> list[dict]:
    """Every score that both runs have, the asked one first, with its value in each fold."""
    both = [m for m in one["summary"] if m in other["summary"] and scores.same_meaning(m, one, other)]
    out = []
    for name in sorted(both, key=lambda m: m != metric):
        sides = [
            {**run["summary"][name], "folds": [f.get(name) for f in run["folds"]]} for run in (one, other)
        ]
        out.append(
            {
                "metric": name,
                "name": scores.name_of(name),
                "higher_is_better": higher_is_better(name, one["spec"]),
                "first": sides[0],
                "second": sides[1],
            }
        )
    return out


# ---- errors in common


def agreement(store: Store, one: dict, other: dict) -> dict | None:
    """On how many validation rows both, one or none of two runs were right while the rows were held out.

    An outcome is right or wrong. A number is right when it is at most as far off as half of all answers of both runs.
    """
    keys = [FOLD, pf.SERIES, pf.TIME, pf.STEP] if one["task"] == "forecasting" else [ROW]
    sides = [store_files.read(store.path / "runs" / r["id"] / "oof").sort(keys) for r in (one, other)]
    if not sides[0].select(keys).equals(sides[1].select(keys)):
        rows = [s.join(o.select(keys), on=keys, how="semi").sort(keys) for s, o in (sides, sides[::-1])]
        sides = rows
    known = sides[0]["actual"].is_not_null()
    close = None
    if is_survival(one["spec"]):
        at = one["spec"]["times"][0]
        if other["spec"]["times"][0] != at:
            return None
        early = (sides[0]["actual"] <= at) & (sides[0]["happened"] == 1)
        known = early | (sides[0]["actual"] > at)
        right = [((1 - s["chance_0"] >= 0.5) == early).to_numpy() for s in sides]
        rule = f"Right: the chance that it has happened by {num(at)} is on the right side of 50%."
    elif one["task"] == "classification":
        if is_multiclass(one["spec"]):
            right = [(s["actual"] == s["predicted"]).to_numpy() for s in sides]
        else:
            right = [
                ((s["predicted"] >= r["spec"]["threshold"]) == (s["actual"] == 1)).to_numpy()
                for s, r in zip(sides, (one, other), strict=True)
            ]
        rule = "Right: the answer is what happened."
    else:
        off = [(s["actual"] - s["predicted"]).abs().fill_null(np.inf).to_numpy() for s in sides]
        kept = known.to_numpy()
        if not kept.any():
            return None
        close = float(np.median(np.concatenate([o[kept] for o in off])))
        right = [o <= close for o in off]
        rule = f"Right: at most {num(close)} off, which half of all answers of both runs are."
    use = known.to_numpy()
    first, second = (np.asarray(r)[use] for r in right)
    counts = {
        "both_right": int((first & second).sum()),
        "both_wrong": int((~first & ~second).sum()),
        "only_first": int((first & ~second).sum()),
        "only_second": int((~first & second).sum()),
    }
    left = int((~use).sum())
    return {
        "rows": int(use.sum()),
        "not_judged": left,
        **counts,
        "close": close,
        "rule": rule + (f" {plural(left, 'row')} cannot be judged." if left else ""),
        "sentence": (
            f"Right in both {counts['both_right']:,}, wrong in both {counts['both_wrong']:,}, only run {one['id']} "
            f"right {counts['only_first']:,}, only run {other['id']} right {counts['only_second']:,}."
        ),
    }


# ---- for the report


def finding(store: Store, runs: list[str | int], metric: str | None = None) -> dict:
    """Two runs side by side, in the form the report keeps."""
    if len(runs) > 2:
        raise PipelineError(
            "Two runs can stand side by side in detail. For more, leave the detail out.", "usage"
        )
    found = side_by_side(store, runs[0], runs[1] if len(runs) > 1 else None, metric)
    ids = [f"Run {r['id']}" for r in found["runs"]]
    sides = [
        {"key": k, "label": label, "num": False} for k, label in zip(("first", "second"), ids, strict=True)
    ]
    differ = [{k: s[k] for k in ("setting", "first", "second")} for s in found["settings"] if not s["same"]]
    more = [
        {
            "key": "settings",
            "title": "What differs",
            "columns": [{"key": "setting", "label": "Setting", "num": False}, *sides],
            "rows": differ,
        }
    ]
    if found["agreement"]:
        same = found["agreement"]
        rows = [
            {"which": words, "rows": same[key]}
            for key, words in (
                ("both_right", "Both right"),
                ("both_wrong", "Both wrong"),
                ("only_first", f"Only {ids[0][0].lower()}{ids[0][1:]} right"),
                ("only_second", f"Only {ids[1][0].lower()}{ids[1][1:]} right"),
            )
        ]
        more.append(
            {
                "key": "agreement",
                "title": "Errors in common",
                "text": same["sentence"],
                "note": same["rule"],
                "columns": [
                    {"key": "which", "label": "Validation rows", "num": False},
                    {"key": "rows", "label": "Rows", "num": True},
                ],
                "rows": rows,
            }
        )
    first = training.get_run(store, found["runs"][0]["id"])
    out = {
        "title": f"Runs {found['runs'][0]['id']} and {found['runs'][1]['id']} side by side",
        "table": first["table"],
        "run": first["id"],
        "text": found["sentence"],
        "scope": f"Validation rows of split {first['split'][:8]}",
        "method": " and ".join(r["label"] for r in found["runs"]),
        "more": more,
    }
    if found["scores"]:
        out |= {
            "columns": [
                {"key": "score", "label": "Score", "num": False},
                *({**s, "num": True, "each": True} for s in sides),
            ],
            "rows": [
                {"score": s["name"], "first": s["first"]["mean"], "second": s["second"]["mean"]}
                for s in found["scores"]
            ],
        }
    return out
