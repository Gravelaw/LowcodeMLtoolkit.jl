"""Rules of a table: what must be true of its values, such as `discharged >= admitted`. They change nothing."""

from __future__ import annotations

from collections import Counter

from . import codes
from . import data as tables
from . import portable as core
from .portable import PipelineError
from .project import Store

EXAMPLES = 20
words = core.rule_words


def _answers(store: Store, table: str) -> set[str]:
    """Columns that hold the answer where models learn. New rows do not have them."""
    task = store.manifest()["task"]
    if task in ("analysis", "forecasting"):
        return set()
    return {c for c, r in store.table_entry(table)["roles"].items() if r == "target" or r == "event"}


def of(store: Store, table: str) -> list[dict]:
    return store.table_entry(table).get("rules", [])


def short(rule: dict) -> dict:
    """A rule as it is kept, without what is the same as leaving it out."""
    core.check_rule({k: v for k, v in rule.items() if v is not None})
    return {k: v for k, v in rule.items() if v not in (None, [], "") and (k, v) != ("share", 0)}


def set_rules(store: Store, table: str, rules: list[dict], revision: int | None = None) -> list[dict]:
    """Replace the rules of a table, after proving that each can be checked. Returns what they find."""
    store.table_entry(table)
    schema = tables.scoped_scan(store, table)[0].collect_schema()
    kept, before = [], of(store, table)
    for number, rule in enumerate(rules, 1):
        try:
            rule = short(rule)
            if rule not in before:  # one whose column went away since may stay, and says so
                core.rule_tests(rule, schema)
                for formula in (rule.get("formula"), rule.get("when")):
                    if formula:
                        core.check_kinds(formula, schema)
                if rule.get("level") == "stop" and (held := core.rule_columns(rule) & _answers(store, table)):
                    raise PipelineError(
                        f"It uses {' and '.join(sorted(held))}, which new rows do not have, so it can only warn."
                    )
        except PipelineError as error:
            raise PipelineError(f"Rule {number}: {error}", error.code, error.details) from error
        if rule not in kept:
            kept.append(rule)

    def change(manifest: dict) -> None:
        manifest["tables"][table].pop("rules", None)
        if kept:
            manifest["tables"][table]["rules"] = kept

    if kept != before:
        store.update(change, revision)
        columns = sorted({c for r in kept for c in core.rule_columns(r)})
        store.audit("rules changed", table=table, before=len(before), after=len(kept), columns=columns)
    return check_table(store, table)["rules"]


def check_table(store: Store, table: str, rules: list[dict] | None = None) -> dict:
    """How many rows break each rule, with the first of them. Locked test rows are not looked at. Without `rules`,
    the saved ones are checked."""
    lf, scope = tables.scoped_scan(store, table, exact=True)
    asked = of(store, table) if rules is None else [short(r) for r in rules]
    found = core.check_rules(lf, asked, EXAMPLES)
    for one in found if rules is not None else []:
        if "not_checked" in one:
            raise PipelineError(one["not_checked"])
    answers = _answers(store, table)
    for one in found:
        if answers & set(one["columns"]):
            one["level"] = "warn"
    # A rule that says stop and cannot be checked must not pass in silence.
    stop = any(r["level"] == "stop" and (r["broken"] or "not_checked" in r) for r in found)
    warn = any(r["broken"] or "not_checked" in r for r in found)
    status = "fail" if stop else "warn" if warn else "pass"
    return {"table": table, "status": status, "note": scope["note"], "rules": found}


def _makers(steps: list[dict]) -> Counter:
    """How many steps give each column its values."""
    made: Counter = Counter()
    for step in steps:
        if step["op"] == "rename":
            made = Counter({step["names"].get(c, c): n for c, n in made.items()})
        made.update({step["name"]} if step["op"] == "derive" else core.changes(step))
    return made


def for_model(store: Store, table: str, all_steps: list[dict], inputs: dict, steps: list[dict]) -> dict:
    """The rules that new rows can be checked with, one row at a time, and the others with the reason. Both go into
    the model, so that every door that scores answers alike."""
    rules = of(store, table)
    if not rules:
        return {}
    schema = tables.scoped_scan(store, table)[0].collect_schema()
    makers, kept = _makers(all_steps), _makers(steps)
    there = {*core.names_after(steps, inputs).values(), *kept}
    there = {c for c in there if makers[c] == kept[c]}  # a fix the model does not need is not made again
    checked, left = [], []
    for rule in rules:
        columns, why = core.rule_columns(rule), None
        if rule.get("unique"):
            why = "it compares rows with each other"
        elif held := columns & _answers(store, table):
            why = f"new rows have no {' and '.join(sorted(held))}"
        elif absent := columns - there:
            why = f"the model does not use {' and '.join(sorted(absent))}"
        else:
            try:
                core.rule_tests(rule, schema)
            except PipelineError as error:
                why = str(error)
        if why:
            left.append({"rule": core.rule_words(rule), "why": why})
        else:
            checked.append(rule)
    return {k: v for k, v in (("rules", checked), ("rules_not_checked", left)) if v}


def learned_signs(store: Store, table: str, inputs: dict, steps: list[dict]) -> dict:
    """The signs of the amounts that a model learns from, so that € in place of $ is not taken for the same."""
    columns = core.amount_columns({"inputs": inputs, "steps": steps})
    if not columns:
        return {}
    known = tables.table_meta(store, table).get("signs", {})
    rest = [c for c in columns if c not in known]
    return {"signs": {c: known[c] for c in columns if c in known} | (
        core.signs_of(tables.source_scan(store, table), rest) if rest else {}
    )}  # fmt: skip


def touched(store: Store, table: str) -> set[str] | None:
    """Columns whose values, or whose rows, the fixes change, so that the file itself looks different. None when a
    step in Python may change anything."""
    out: set[str] = set()
    for step in store.table_entry(table)["steps"]:
        if step["op"] == "python":
            return None
        if step["op"] == "rename":  # it changes no value
            out = {step["names"].get(c, c) for c in out}
            continue
        out |= {step["name"]} if step["op"] == "derive" else core.changes(step)
        if step["op"] in core.ROW_REMOVING:
            out |= core.step_columns(step) or {c for r in of(store, table) for c in r.get("unique") or []}
    return out


def for_contract(
    store: Store, table: str, types: dict[str, str]
) -> tuple[dict[str, dict], list[dict], list[str]]:
    """The rules for a file as it arrives: settings per column, whole rules, and those only the project can check.
    `types` have the names of the file, and so have the rules that come out."""
    fixed, answers = touched(store, table), _answers(store, table)
    in_file = {n: c for c, n in tables.names_now(store, table).items()}
    columns: dict[str, dict] = {}
    whole, left = [], []
    for rule in of(store, table):
        reads = core.rule_columns(rule)
        if fixed is None or reads & fixed or not {in_file.get(c) for c in reads} <= set(types):
            left.append(core.rule_words(rule))
            continue
        held, rule = reads & answers, core.rename_rule(rule, in_file)
        plain = rule.get("level") == "stop" and not rule.get("share") and not rule.get("when")
        settings = {k: rule[k] for k in ("min", "max", "allowed", "pattern") if k in rule}
        if plain and settings and not held and not set(settings) & set(columns.get(rule["column"], {})):
            columns.setdefault(rule["column"], {}).update(settings)
        else:
            whole.append({**rule, "level": "warn" if held else rule.get("level", "warn")})
    return columns, whole, left


def labels(store: Store, table: str) -> dict[str, list[str]]:
    """The labels of each category as the file had them, to name new ones in the next file."""
    lf, _ = tables._as_imported(store, table)
    types = {c: t for c, t in tables.file_types(store, table).items() if t in core.LABEL_TYPES}
    raw = tables.table_meta(store, table)["types"]
    types = {c: t for c, t in types.items() if raw.get(c) in core.WORD_TYPES}
    known = core.describe_columns(lf, types)
    listed = {
        c: codes.listed(e) for c, e in codes.codes_of(store, table).items() if e["kind"] not in codes.NUMBERS
    }
    return {
        c: sorted(
            {*k["labels"], *listed.get(c, [])}
        )  # a category that no row has yet is no surprise in the next file
        for c, k in known.items()
        if 0 < len(k["labels"]) <= core.NAMED_LABELS
    }
