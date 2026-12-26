"""What the server adds to a result that somebody keeps for the report: which rows it was made from.

A kept result does not follow its table. So it remembers the steps and the row count of that moment, and the report
can say when the table has changed since.
"""

from __future__ import annotations

import contextlib
import json
import re

from . import data, sql, training
from .portable import PipelineError
from .project import Store, digest, read_json

_NOT_THE_RESULT = ("id", "created", "comment", "changed")
_CLIP = re.compile(r"clip-\w+-\d+")  # a drawing gets new names for its parts every time it is made


def step_words(step: dict) -> str:
    """A table step in words, with its values. Like `describeStep` in ui/pages-clean.js."""
    listed, op = ", ".join(step.get("columns", [])), step["op"]
    if op == "derive":
        return f"new column {step['name']} = {step['formula']}"
    if op == "filter":
        return f"keep rows where {step['formula']}"
    if op == "replace":
        pairs = [f'"{a}" with "{b}"' for a, b in step["values"].items()]
        more = f" and {len(pairs) - 3} more" if len(pairs) > 3 else ""
        return f"in {listed or step['column']}, replace {', '.join(pairs[:3])}{more}"
    if op == "fill" and step.get("how"):
        ways = {
            "forward": "the last known value",
            "backward": "the next known value",
            "between": "a straight line",
        }
        ways |= {"mean": "the average", "median": "the middle value", "common": "the most common value"}
        within, order = ", ".join(step.get("within", [])), step.get("order")
        said = f"fill blanks in {listed} with {ways[step['how']]}"
        return said + (f" of the same {within}" if within else "") + (f", by {order}" if order else "")
    if op == "fill":
        return f"fill blanks in {listed} with {step['value']}"
    if op == "blank":
        what = [", ".join(map(str, step["values"]))] if step.get("values") else []
        what += [f"{side} {step[side]}" for side in ("below", "above") if side in step]
        return f"make blank in {listed}: {', '.join(what)}"
    if op == "tidy":
        case = {"lower": "small letters", "upper": "large letters", "title": "first letter large"}
        return f"tidy the text in {listed}" + (f" ({case[step['case']]})" if step.get("case") in case else "")
    if op == "drop_missing":
        return f"remove rows with a blank in {listed}"
    if op == "dedupe":
        return "remove repeated rows" + (f" (same {listed})" if listed else "")
    return f"run {step.get('function')}() from steps.py"


def made_from(store: Store, finding: dict) -> dict | None:
    """The tables behind a result as they are now: a fingerprint, the steps in words and the number of rows."""
    if finding.get("run"):
        return _of_run(store, finding["run"])
    known = store.manifest()["tables"]
    names = [finding["table"]] if finding.get("table") in known else []
    if finding.get("query"):
        folded = {n.lower(): n for n in known}  # SQL does not tell Sales from sales
        with contextlib.suppress(PipelineError):
            names = sorted({folded[n.lower()] for n in sql._check(finding["code"]) if n.lower() in folded})
    out = {}
    for name in names:
        log = data.step_log(store, name)
        rows = data.table_meta(store, name)["rows"] if log == [] else log[-1]["after"] if log else None
        steps = [step_words(s) for s in store.table_entry(name)["steps"]]
        out[name] = {"print": data.fingerprint(store, name), "steps": steps, "rows": rows}
        if blank := made_blank(store, name):
            out[name]["made_blank"] = blank
    return out or None


def made_blank(store: Store, table: str) -> dict[str, int]:
    """Columns whose values were accepted as blanks at the import and still are, with how many."""
    types, compared = data.table_types(store, table), data.table_meta(store, table).get("compared", {})
    return {c: f["count"] for c, f in compared.get("misfits", {}).items() if types.get(c) == f["type"]}


def _of_run(store: Store, run_id: str) -> dict:
    """A chart of a model belongs to the rows of its run, also when the table has changed before it was kept."""
    run = training.get_run(store, run_id)
    source, rows = run, run["rows"]
    if "types" not in run:
        source = read_json(store.path / "splits" / run["split"] / "split.json")
        rows = source["rows"]["dev"] + source["rows"]["test"]
    print_ = digest([source["snapshot"], source["types"], source["steps"]])
    return {run["table"]: {"print": print_, "steps": [step_words(s) for s in source["steps"]], "rows": rows}}


def changed(store: Store, finding: dict) -> str | None:
    """One line about a result whose table is not the same any more."""
    known, now = store.manifest()["tables"], []
    for name, was in (finding.get("made") or {}).items():
        if name not in known:
            now.append(f"The table {name} is no longer in the project.")
        elif data.fingerprint(store, name) != was["print"]:
            now.append(f"The table {name} has changed since this was made.")
        elif older := data.outdated(store, name):
            verb = "has" if len(older) == 1 else "have"
            now.append(f"{' and '.join(older)} {verb} changed since the table {name} was made.")
        if not finding.get("run") and _before_the_lock(store, name, finding):
            now.append(f"It includes rows of {name} that were locked as test rows later.")
    return " ".join(now) or None


def _before_the_lock(store: Store, table: str, finding: dict) -> bool:
    """Whether a result was kept before test rows of its table were set aside."""
    lock = data.lock_of(store, table) if finding.get("created") else None
    if not lock:
        return False
    split = read_json(store.path / "splits" / lock / "split.json")
    return bool(split["rows"]["test"]) and finding["created"] < split["created"]


def same(a: dict, b: dict) -> bool:
    """Whether two kept results show the same, so that a second press of the button adds nothing."""

    def plain(finding: dict) -> str:
        rest = {k: v for k, v in finding.items() if k not in _NOT_THE_RESULT}
        return _CLIP.sub("clip", json.dumps(rest, sort_keys=True, default=str))

    return plain(a) == plain(b)
