"""Categories that the dictionary of a column lists and no training row has: what a model does with them, in words, and
how well that rule does for a category whose answers are known."""

from __future__ import annotations

import copy
from typing import TYPE_CHECKING

import numpy as np
import polars as pl

from . import advice, codes, counted, store_files
from . import data as tables
from . import portable as core
from .portable import FOLD, ROW, PipelineError
from .project import ACTOR, Progress, Store, silent
from .words import plural

if TYPE_CHECKING:
    from .scoring import Scorer

FEWEST = 20  # rows of a category below which a trial says nothing
AGAIN = 20  # rows of such a category with a known outcome from which training again is worth it


def of_run(spec: dict, fitted: dict, known: dict[str, dict], missing: list[str]) -> dict:
    """What a run keeps: `{"expected": …}` or nothing. `missing` are the listed outcomes without training rows."""
    said = lines(fitted, spec, known)
    target = [
        {"code": c, "name": codes.name_of(known.get(spec["target"], {"names": {}}), c)} for c in missing
    ]
    found = ({"columns": said} if said else {}) | ({"target": target} if target else {})
    return {"expected": found} if found else {}


def lines(fitted: dict, spec: dict, known: dict[str, dict]) -> list[dict]:
    """Every listed category without training rows: how it is answered, as which trained ones, and who said so."""
    out, own = [], (spec.get("prep") or {}).get("columns", {})
    for column, rules in core.expected_of(fitted).items():
        entry = known.get(column) or {"names": {}}
        for code, rule in rules.items():
            asked = own.get(column, {}).get("expected", {}).get(code, {})
            like = [
                {"code": c, "name": codes.name_of(entry, c), "share": s}
                for c, s in rule.get("like", {}).items()
            ]
            one = {"column": column, "code": code, "name": codes.name_of(entry, code), "do": rule["do"]}
            one |= {"like": like} if like else {}
            # A reason belongs to the choice, so it is left out where a fold or a run had to take the usual rule.
            one |= {k: asked[k] for k in ("why", "by") if k in asked and asked.get("do") == rule["do"]}
            # Nobody said where the step belongs, for example when a file brought its name later.
            order = own.get(column, {}).get("order")
            one |= (
                {"no_place": True}
                if order and code not in order and one["do"] == "average" and not asked.get("do")
                else {}
            )
            out.append(one | {"words": words(one)})
    return out


def words(one: dict) -> str:
    """Such as: answered as between Mild and Severe."""
    said = core.how_answered(one["do"], [(like["name"], like["share"]) for like in one.get("like", [])])
    return f"{said}, because it has no place in the order of the steps yet" if one.get("no_place") else said


def _told(one: dict) -> str:
    """Who chose it and why, in brackets."""
    said = ": ".join(filter(None, [one.get("by"), one.get("why")]))
    return f" ({said})" if said else ""


def sentences(kept: dict | None) -> list[str]:
    """What a run says about its categories without training rows, one sentence for a column."""
    kept, out = kept or {}, []
    for column in dict.fromkeys(one["column"] for one in kept.get("columns", [])):
        mine = [one for one in kept["columns"] if one["column"] == column]
        said = "; ".join(f"{one['name']} is {one['words'].rstrip('.')}{_told(one)}" for one in mine)
        out.append(
            f"{column}: {len(mine)} {'category' if len(mine) == 1 else 'categories'} without training rows. {said}"
        )
    if target := kept.get("target"):
        out.append(
            f"Can never predict {', '.join(one['name'] for one in target)}, because no training row had it"
        )
    return out


# ---- in use


def places(fitted: dict) -> list[tuple[str, str]]:
    """Every expected category without training rows, as column and code. Its place in this list stands in the record of
    live use, so the record holds no value of a row."""
    return [(column, code) for column, rules in core.expected_of(fitted).items() for code in rules]


def found_in(scorer: Scorer, rows: pl.DataFrame) -> dict[str, np.ndarray]:
    """Which of these rows, as they came, have such a category: by its place in `places`, written as text."""
    if scorer.forecasts or not (known := places(scorer.fitted)):
        return {}
    found = core.expected_rows(scorer.fitted, scorer.frame(rows.lazy(), from_rows=False, refuse_unread=False))
    return {str(i): found[c][code] for i, (c, code) in enumerate(known) if code in found.get(c, {})}


def in_use(scorer: Scorer, days: dict[str, dict], answers: pl.DataFrame) -> list[dict]:
    """What a model in use was asked about categories that it never learned: how often, for how many the outcome is known
    by now, and whether that is enough to train again."""
    asked: dict[str, int] = {}
    for day in days.values():
        for place, rows in day.get("expected", {}).items():
            asked[place] = asked.get(place, 0) + rows
    if not asked:
        return []
    known = answers.filter(pl.col("x").is_not_null() & pl.col("real").is_not_null())["x"].str.split(",")
    told = dict(known.explode().value_counts().iter_rows())
    said = {(one["column"], one["code"]): one for one in lines(scorer.fitted, scorer.spec, scorer.codes)}
    out = []
    for i, key in enumerate(places(scorer.fitted)):
        if rows := asked.get(str(i)):
            with_outcome = told.get(str(i), 0)
            out.append({**said[key], "rows": rows, "known": with_outcome, "again": with_outcome >= AGAIN})
    return sorted(out, key=lambda one: -one["rows"])


# ---- in words


def notes(fitted: dict, frame: pl.DataFrame, known: dict[str, dict]) -> tuple[list[str], dict[str, int]]:
    """What to say about rows with such a category, and how many each column has. An assistant hears no name."""
    counts = {
        c: sum(int(rows.sum()) for rows in found.values())
        for c, found in core.expected_rows(fitted, frame).items()
    }
    if ACTOR.get():
        told = "value(s) of categories that were expected but had no training rows. They follow a rule."
        return [f"{column}: {many:,} {told}" for column, many in counts.items()], counts
    names = {c: known[c]["names"] for c in counts if c in known}
    return core.expected_notes(fitted, frame, names) if counts else [], counts


def outcome_note(target: str, away: int, there: int) -> str:
    """Said before training and by the run. Only how many: a name was typed by a person."""
    one = away == 1
    return (
        f"{target}: {away} of {away + there} listed outcomes {'has' if one else 'have'} no training rows. This model can "
        f"never predict {'it' if one else 'them'}, and gives {'it' if one else 'them'} no chance."
    )


def missing_outcomes(entry: dict | None, target: pl.Series) -> list[str]:
    """The listed outcomes that no training row has."""
    if not entry or entry["kind"] in codes.NUMBERS:
        return []
    return codes.without_rows(entry, target.drop_nulls().unique().to_list())


def _target(store: Store, table: str) -> str | None:
    return next((c for c, r in store.table_entry(table)["roles"].items() if r == "target"), None)


def ahead(store: Store, table: str) -> list[dict]:
    """Before a training: every column with a list of which some categories have no row to learn from, or very few. Test
    rows are not looked at. `near` is the next category that has enough rows, for joining the two."""
    lf, _ = tables.scoped_scan(store, table)
    schema, target, out = lf.collect_schema(), _target(store, table), []
    for column, entry in codes.codes_of(store, table).items():
        listed = codes.listed(entry)
        if column not in schema or not listed or entry["kind"] in codes.NUMBERS:
            continue
        there = codes.rows_of(lf, column)
        every = codes.arranged(entry, pl.Series([*{*listed, *there}], dtype=pl.String).cast(schema[column]))
        order = [codes._text(v) for v in every]
        enough = [i for i, c in enumerate(order) if there.get(c, 0) >= codes.FEW_ROWS]
        away, few = [c for c in listed if not there.get(c)], []
        for i, code in enumerate(order):
            if not 0 < there.get(code, 0) < codes.FEW_ROWS:
                continue
            near = min(enough, key=lambda j: (abs(j - i), j)) if enough and entry["kind"] == "steps" else None
            beside = (
                {} if near is None else {"near": order[near], "near_name": codes.name_of(entry, order[near])}
            )
            few.append({"code": code, "name": codes.name_of(entry, code), "rows": there[code], **beside})
        if not away and not few:
            continue
        said = []
        if column == target and away:
            said.append(outcome_note(target, len(away), len(order) - len(away)))
        elif away:
            have = "has" if len(away) == 1 else "have"
            said.append(f"{column}: {len(away)} of {len(order)} categories {have} no training rows.")
        if few:
            have = "has" if len(few) == 1 else "have"
            said.append(
                f"{column}: {len(few)} of {len(order)} categories {have} fewer than {codes.FEW_ROWS} training rows."
            )
        names = [{"code": c, "name": codes.name_of(entry, c)} for c in away]
        kept = {"without": names, "few": few} if not ACTOR.get() else {}
        out.append(
            {
                "column": column,
                "target": column == target,
                "said": bool(entry.get("said")),
                "words": " ".join(said),
                **kept,
            }
        )
    return out


# ---- how good is the rule?


def try_known(store: Store, run_id: str | int, column: str, progress: Progress = silent) -> dict:
    """Leave out one trained step after the other, train again without it in every fold, and compare what the rule answers
    for its rows with what is real. Beside it: the average effect, and the run itself, which knew the step. Test rows are
    never opened, and nothing changes."""
    from . import training  # which reads this file

    run = training.get_model_run(store, run_id)
    spec = run["spec"]
    own = (spec.get("prep") or {}).get("columns", {}).get(column, {})
    if run["task"] not in ("classification", "regression"):
        raise PipelineError("This trial needs a model that predicts a number or an outcome.", "usage")
    if column not in spec["features"]:
        raise PipelineError(
            f"Run {run['id']} has no input {column}.{advice.near([column], spec['features'])}",
            "column_missing",
        )
    if "expected" not in own or "order" not in own:
        raise PipelineError(
            f"Run {run['id']} has no rule for steps of {column}. Say on the Data page that it holds steps in an order, "
            "and train again.",
            "usage",
        )
    if run["model"] == "baseline":
        raise PipelineError("The average uses no columns, so there is nothing to try.", "usage")
    df = store_files.read(tables.split_file(store, run["split"], "dev"))
    labels = df[column].cast(pl.String)
    counts = dict(labels.drop_nulls().value_counts().iter_rows())
    steps = [c for c in own["order"] if c in counts]
    rows = df.lazy().filter(pl.col(column).is_not_null())
    kept = counted.enough(store, run["table"], rows, [column])
    few = counted.rare(store, run["table"], rows, [], counts=[column])
    lone = {*few[column].cast(pl.String)} if few else set()
    enough = set(kept.select(pl.col(column).cast(pl.String).unique()).collect()[column])
    ready = [c for c in steps if counts[c] >= FEWEST and c in enough]
    if len(steps) < 3 or not ready:
        raise PipelineError(
            f"This trial needs three steps with training rows, and one of them with {FEWEST} rows or more.",
            "usage",
        )
    # The usual rule is tried. What somebody chose for single categories says nothing about the steps that are known.
    rules = {c: r for c, r in own["expected"].items() if c not in counts}
    columns = {**spec["prep"]["columns"], column: {**own, "expected": rules}}
    spec = {**spec, "prep": {**spec["prep"], "columns": columns}}
    oof = store_files.scan(store.path / "runs" / run["id"] / "oof").collect()
    masks, names, out = (
        core.fold_masks(df[FOLD].to_numpy(), spec["split"]),
        run.get("codes", {}).get(column),
        [],
    )
    for number, step in enumerate(ready):
        here, parts = (labels == step).fill_null(False).to_numpy(), []
        for fold, (train, valid) in enumerate(masks):
            progress(
                f"Leaving out step {number + 1} of {len(ready)}", (number + fold / len(masks)) / len(ready)
            )
            asked, learned = valid & here, train & ~here
            if not asked.any() or not learned.any():
                continue
            fitted = core.fit_pipeline(df, spec, learned)
            rule = next(
                (r[column][step] for r in [core.expected_of(fitted)] if step in r.get(column, {})), None
            )
            if rule is None:  # the column was not worth keeping, so no answer depends on it
                rule = {"do": "average"}
            if lone.intersection(rule.get("like", ())):
                parts = []  # the answer would tell of the few people of a neighbour
                break
            ruled = core.predict_pipeline(fitted, df, asked)[0]
            plain = core.predict_pipeline(_on_average(fitted, column, step), df, asked)[0]
            knew = _said_by_run(oof, df.filter(pl.Series(asked))[ROW], spec)
            real = core.real_values(df, spec, asked)
            parts.append([_loss(real, said, spec) for said in (ruled, plain, knew)])
        if parts:
            out.append(_judged(step, names, np.concatenate(parts, axis=1), rule, run["task"]))
    better = [s for s in out if s["better"] == "rule"]
    worse = [s for s in out if s["better"] == "average"]
    return {
        "run": run["id"],
        "column": column,
        "metric": "log_loss" if run["task"] == "classification" else "rmse",
        "steps": out,
        "fewest": FEWEST,
        "left_out": len(steps) - len(out),
        "words": _verdict(len(better), len(worse), len(out)),
    }


def _on_average(fitted: dict, column: str, step: str) -> dict:
    """The same model, asked as if somebody had chosen the average effect for this step."""
    fitted = copy.deepcopy(fitted)
    for part in [fitted, *fitted["model"].get("members", [])]:
        for state in part.get("prep") or []:
            if state["name"] == column and step in state.get("expected", {}):
                state["expected"][step] = {"do": "average"}
    return fitted


def _said_by_run(oof: pl.DataFrame, rows: pl.Series, spec: dict) -> np.ndarray:
    found = pl.DataFrame({ROW: rows}).join(oof, on=ROW, how="left", maintain_order="left")
    wanted = core.probability_columns(spec) if core.is_multiclass(spec) else ["predicted"]
    values = found.select(wanted).to_numpy().astype(np.float64)
    return values if core.is_multiclass(spec) else values[:, 0]


def _loss(real: np.ndarray, said: np.ndarray, spec: dict) -> np.ndarray:
    """What each row adds to the error: its squared error, or minus the logarithm of the chance given to what happened."""
    if spec["task"] == "regression":
        return (real - said) ** 2
    given = (
        said[np.arange(len(real)), real.astype(int)]
        if said.ndim == 2
        else np.where(real == 1, said, 1 - said)
    )
    return -np.log(np.clip(given, 1e-15, 1))


def _judged(step: str, names: dict | None, loss: np.ndarray, rule: dict, task: str) -> dict:
    ruled, average, knew = (float(np.nanmean(row)) for row in loss)
    gap = loss[0] - loss[1]
    away = 2 * float(gap.std(ddof=1)) / np.sqrt(len(gap)) if len(gap) > 1 else np.inf
    better = "rule" if gap.mean() < -away else "average" if gap.mean() > away else None
    size = np.sqrt if task == "regression" else float
    say = lambda code: codes.name_of(names, code) if names else code  # noqa: E731
    return {
        "code": step,
        "name": say(step),
        "rows": loss.shape[1],
        "do": rule["do"],
        "like": [say(c) for c in rule.get("like", {})],
        "rule": float(size(ruled)),
        "average": float(size(average)),
        "known": float(size(knew)),
        "better": better,  # None: the difference could be chance
    }


def _verdict(better: int, worse: int, tried: int) -> str:
    if not tried:
        return "No step could be tried."
    chance = tried - better - worse
    said = [f"The rule was closer than the average effect for {better} of {plural(tried, 'step')}"]
    said += [f"further away for {worse}"] if worse else []
    said += [f"and for {chance} the difference could be chance"] if chance else []
    more = (
        " The order may say little about the target here. Consider the average effect."
        if worse > better
        else ""
    )
    return ", ".join(said) + "." + more
