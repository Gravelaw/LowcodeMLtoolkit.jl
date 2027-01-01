"""Rules that answers must meet, such as "at least 95% of the rows where age < 18 get the answer no".

People who know their field know some answers beforehand. A model can score well and still get those wrong. The rules
belong to a table and are checked for every run that learned from it, on the answers for left-out rows, so no locked test
row is opened. They change no answer: a run that breaks one says so, and so does the step to production.
"""

from __future__ import annotations

from typing import Any

import polars as pl

from . import data, scores, store_files, training
from . import portable as core
from .portable import ROW, PipelineError
from .project import Store
from .words import num, plural

KEYS = {"when", "answer", "min", "max", "share"}
EXAMPLES = 5
GATE = "the answers meet your rules"


def of(store: Store, table: str) -> list[dict]:
    return store.manifest()["tables"].get(table, {}).get("answer_rules", [])


def words(rule: dict) -> str:
    """A rule in one line, such as `at least 95% of the rows where age < 18 get the answer no`."""
    share, low, high = rule.get("share", 100), rule.get("min"), rule.get("max")
    who = f"the rows where {rule['when']}" if rule.get("when") else "all rows"
    if "answer" in rule:
        what = f"get the answer {rule['answer']}"
    elif low is None or high is None:
        what = f"get at most {high:g}" if low is None else f"get at least {low:g}"
    else:
        what = f"get {low:g} to {high:g}"
    many = "All of" if share == 100 else f"At least {share:g}% of"
    return f"{many} {who} {what}".replace("All of all rows", "All rows")


def short(rule: Any) -> dict:
    """A rule as it is kept, without what is the same as leaving it out."""
    if not isinstance(rule, dict):
        raise PipelineError(
            'A rule is a group of settings, such as {"when": "age < 18", "answer": "no", "share": 95}.'
        )
    if unknown := sorted(set(rule) - KEYS):
        raise PipelineError(
            f"Unknown setting in a rule: {', '.join(unknown)}. Known: {', '.join(sorted(KEYS))}."
        )
    rule = {k: v for k, v in rule.items() if v is not None and v != ""}
    limits = [rule[k] for k in ("min", "max") if k in rule]
    if ("answer" in rule) == bool(limits):
        raise PipelineError("A rule needs either an answer, or the lowest and highest number that may come.")
    for value in (*limits, rule.get("share", 100)):
        if isinstance(value, bool) or not isinstance(value, int | float) or value != value:
            raise PipelineError("min, max and share must be numbers.")
    if len(limits) == 2 and limits[0] > limits[1]:
        raise PipelineError("The lowest number is above the highest.")
    if not 0 < rule.get("share", 100) <= 100:
        raise PipelineError(
            "share is the percentage of these rows that must meet the rule, above 0 up to 100."
        )
    if not isinstance(rule.get("when", ""), str):
        raise PipelineError("when must be text: a formula such as age < 18.")
    if "answer" in rule:
        given = rule["answer"]
        if isinstance(given, bool) or not isinstance(given, str | int):
            raise PipelineError("answer must be one of the outcomes, as text.")
        rule["answer"] = str(given)
    return {k: v for k, v in rule.items() if (k, v) != ("share", 100)}


def _each(rules: list[dict], schema: pl.Schema) -> list[dict]:
    """The rules in their short form, after proving that each can be read on these columns."""
    kept: list[dict] = []
    for number, rule in enumerate(rules, 1):
        try:
            rule = short(rule)
            if rule.get("when"):
                core.check_kinds(rule["when"], schema)
                core._is_true(rule["when"], schema, "condition")
        except PipelineError as error:
            raise PipelineError(f"Rule {number}: {error}", error.code, error.details) from error
        if rule not in kept:
            kept.append(rule)
    return kept


def set_rules(store: Store, table: str, rules: list[dict], revision: int | None = None) -> dict:
    """Replace the rules that answers must meet, for all runs of a table."""
    store.table_entry(table)
    if store.manifest()["task"] in ("analysis", "forecasting", *core.PATTERN_TASKS):
        raise PipelineError("Rules for answers are for models that predict an outcome or a number.", "usage")
    before = of(store, table)
    kept = _each(rules, data.scoped_scan(store, table)[0].collect_schema())

    def change(manifest: dict) -> None:
        manifest["tables"][table].pop("answer_rules", None)
        if kept:
            manifest["tables"][table]["answer_rules"] = kept

    if kept != before:
        store.update(change, revision)
        store.audit("answer rules changed", table=table, before=len(before), after=len(kept))
    return {"table": table, "answer_rules": kept, "words": [words(r) for r in kept]}


def check(store: Store, run_id: str | int, rules: list[dict] | None = None) -> dict:
    """Whether the answers of a run for left-out rows meet the rules. Without `rules`, the saved ones are checked."""
    run = training.get_model_run(store, run_id)
    spec = run["spec"]
    if run["task"] not in ("classification", "regression"):
        raise PipelineError("Rules for answers are for models that predict an outcome or a number.", "usage")
    rows = core.widened(store_files.scan(data.split_file(store, run["split"], "dev")))
    schema = rows.collect_schema()
    asked = of(store, run["table"]) if rules is None else _each(rules, schema)
    out: dict[str, Any] = {
        "run": run["id"],
        "table": run["table"],
        "given": asked,
        "answers": [str(c) for c in spec.get("labels") or spec["classes"] or []],
        "rules": [],
    }
    if asked:
        said = _answers(store, run)
        out["rules"] = [_checked(rule, rows, schema, said, out["answers"]) for rule in asked]
    out["met"] = sum(r["state"] == "met" for r in out["rules"])
    out["sentence"] = _sentence(out)
    return out


def _answers(store: Store, run: dict) -> pl.DataFrame:
    """The answer for each left-out row, as people get it."""
    oof, spec = store_files.read(store.path / "runs" / run["id"] / "oof"), run["spec"]
    _, said = scores.from_oof(oof, spec)
    answer = core.predicted_labels(said, spec) if spec["classes"] else pl.Series(said, dtype=pl.Float64)
    return pl.DataFrame({ROW: oof[ROW], "__answer": answer})


def _checked(rule: dict, rows: pl.LazyFrame, schema: pl.Schema, said: pl.DataFrame, known: list[str]) -> dict:
    needed = rule.get("share", 100)
    out = {"rule": words(rule), "needed": needed}

    def unknown(why: str) -> dict:
        return {**out, "state": "unknown", "why": why}

    if known and "answer" not in rule:
        return unknown("This model answers with an outcome, not with a number.")
    if not known and "answer" in rule:
        return unknown("This model answers with a number, not with an outcome.")
    if known and rule["answer"] not in known:
        return unknown(f"The model has no answer {rule['answer']}. It knows {', '.join(known[:6])}.")
    names: list[str] = []
    if rule.get("when"):
        names = sorted(core.formula_columns(rule["when"]))
        try:
            rows = rows.filter(core._is_true(rule["when"], schema, "condition"))
        except PipelineError as error:
            return unknown(str(error))
    # The answers get a name that no column has: a column may well be called "answer".
    meant = rows.select(ROW, pl.struct(names or [ROW]).alias("__values")).join(said.lazy(), on=ROW)
    answer = pl.col("__answer")
    if known:
        fits = answer == rule["answer"]
    else:
        fits = pl.all_horizontal(
            answer.is_finite(),
            answer >= rule["min"] if "min" in rule else pl.lit(True),
            answer <= rule["max"] if "max" in rule else pl.lit(True),
        )
    found = meant.with_columns(fits.fill_null(False).alias("__fits")).collect()
    if not found.height:
        return unknown("None of the left-out rows is meant by it.")
    good = int(found["__fits"].sum())
    wrong = found.filter(~pl.col("__fits")).sort(ROW).head(EXAMPLES)
    return {
        **out,
        "state": "met" if 100 * good >= needed * found.height else "broken",
        "rows": found.height,
        "fit": good,
        "share": 100 * good / found.height,
        "examples": [
            {"row": row + 1, "answer": answer, "values": values if names else {}}
            for row, values, answer in wrong.select(ROW, "__values", "__answer").iter_rows()
        ],
    }


def _sentence(found: dict) -> str:
    states = [r["state"] for r in found["rules"]]
    if not states:
        return "No rules are set for the answers of this table."
    broken, unknown = states.count("broken"), states.count("unknown")
    said = f"The answers meet {found['met']} of {plural(len(states), 'rule')}."
    if broken == unknown == 0:
        said = f"The answers meet {'the rule' if len(states) == 1 else f'all {len(states)} rules'}."
    return said + (f" {unknown} could not be checked." if unknown else "")


def gate(store: Store, run: dict) -> tuple[str, bool, str] | None:
    """For the step to production. None when the table has no rules for answers."""
    if run["task"] not in ("classification", "regression") or not of(store, run["table"]):
        return None
    found = check(store, run["id"])
    open_ = [r for r in found["rules"] if r["state"] != "met"]
    return GATE, not open_, " ".join([found["sentence"], *(f"Not met: {r['rule']}." for r in open_[:3])])


def line(one: dict) -> str:
    if one["state"] == "unknown":
        return f"{one['rule']}: not checked. {one['why'].rstrip('.')}"
    return f"{one['rule']}: {one['share']:.3g}%, {num(one['fit'])} of {num(one['rows'])}"


def lines(found: dict) -> list[str]:
    """What was found, as people read it."""
    names = {"met": "met", "broken": "BROKEN", "unknown": "unknown"}
    return [found["sentence"], *(f"  {names[r['state']]:8} {line(r)}" for r in found["rules"])]


def finding(store: Store, run: str | int, rules: list[dict] | None = None) -> dict:
    """The same in the form the report keeps."""
    found, run = check(store, run, rules), training.get_run(store, run)
    names = {"met": "Met", "broken": "Broken", "unknown": "Not checked"}
    return {
        "title": f"Rules that the answers of run {run['id']} must meet",
        "table": run["table"],
        "run": run["id"],
        "text": found["sentence"],
        "columns": [
            {"key": "rule", "label": "Rule", "num": False},
            {"key": "state", "label": "Result", "num": False},
            {"key": "rows", "label": "Rows", "num": True},
            {"key": "share", "label": "Meet it (%)", "num": True},
            {"key": "needed", "label": "Needed (%)", "num": True},
        ],
        "rows": [
            {**{k: r.get(k) for k in ("rule", "rows", "share", "needed")}, "state": names[r["state"]]}
            for r in found["rules"]
        ],
        "scope": f"Validation rows of split {run['split'][:8]}",
        "method": run["label"],
    }
