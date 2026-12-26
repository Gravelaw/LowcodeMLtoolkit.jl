"""The results somebody keeps for the report, whether from the browser, the command line, Python or an assistant.

They are in `findings.json`, in the order of the report, and the title and summary are in `report.json`. A kept result
does not follow its table. So it remembers the steps and the row count of that moment, and the report can say when the
table has changed since. It also remembers what was asked (`request`), so that it can be asked again.
`report_page.py` writes the file.
"""

from __future__ import annotations

import contextlib
import inspect
import json
import re
import uuid
from collections.abc import Callable
from typing import Any

from . import data, scores, sql, training, weak
from . import portable as core
from .portable import PipelineError
from .project import Store, digest, file_lock, now, read_json, write_json
from .words import listed, num, plural

FILE = "findings.json"
KEPT = 200  # rows of a result that go along
DRAWN = 25  # bars of a drawing that the browser makes for a result from elsewhere
_NOT_THE_RESULT = ("id", "created", "comment", "changed", "said", "request")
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
            "same": "the one known value",
        }
        ways |= {"mean": "the average", "median": "the middle value", "common": "the most common value"}
        within, order = ", ".join(step.get("within", [])), core.as_names(step.get("order"))
        said = f"fill blanks in {listed} with {ways[step['how']]}"
        return (
            said
            + (f" of the same {within}" if within else "")
            + (f", by {', then '.join(order)}" if order else "")
        )
    if op == "fill":
        return f"fill blanks in {listed} with {step['value']}"
    if op == "blank":
        what = [", ".join(map(str, step["values"]))] if step.get("values") else []
        what += [f"{side} {step[side]}" for side in ("below", "above") if side in step]
        return f"make blank in {listed}: {', '.join(what)}"
    if op == "tidy":
        case = {"lower": "small letters", "upper": "large letters", "title": "first letter large"}
        return f"tidy the text in {listed}" + (f" ({case[step['case']]})" if step.get("case") in case else "")
    if op == "rename":
        pairs = [f"{a} to {b}" for a, b in step["names"].items()]
        return f"rename {', '.join(pairs[:3])}" + (f" and {len(pairs) - 3} more" if len(pairs) > 3 else "")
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
        out[name] |= file_of(data.table_meta(store, name))
        if blank := made_blank(store, name):
            out[name]["made_blank"] = blank
        if told := _told(store, name, finding):
            out[name]["came_from"] = told
    return out or None


def file_of(meta: dict) -> dict:
    """The file that a table was read from. The table can get another one later; a result keeps the one it used."""
    out = {"file": meta["source"]["name"], "sha256": meta["source"]["sha256"][:16], "read": meta["rows"]}
    return out | ({"left_out": meta["left_out_lines"]} if meta.get("left_out_lines") else {})


def file_words(was: dict) -> str:
    lines = was.get("left_out")
    return was["file"] + (f" ({plural(lines, 'line')} left out)" if lines else "")


def made_blank(store: Store, table: str) -> dict[str, int]:
    """Columns whose values were accepted as blanks at the import and still are, with how many."""
    types, compared = data.file_types(store, table), data.table_meta(store, table).get("compared", {})
    return {c: f["count"] for c, f in compared.get("misfits", {}).items() if types.get(c) == f["type"]}


def _told(store: Store, table: str, finding: dict) -> list[str]:
    """Where the columns of a result come from, for those that were not simply in the file of the table."""
    from .origin import origins

    words = set(re.findall(r"\w+", " ".join(str(finding.get(k) or "") for k in ("title", "text", "code"))))
    found = origins(store, table)
    return [
        o["sentence"] for c, o in found.items() if len(o["path"]) > 1 and set(re.findall(r"\w+", c)) <= words
    ][:10]


def _of_run(store: Store, run_id: str) -> dict:
    """A chart of a model belongs to the rows of its run, also when the table has changed before it was kept."""
    run = training.get_run(store, run_id)
    source, rows = run, run["rows"]
    if "types" not in run:
        source = read_json(store.path / "splits" / run["split"] / "split.json")
        rows = source["rows"]["dev"] + source["rows"]["test"]
    print_ = digest([source["snapshot"], source["types"], source["steps"]])
    out = {"print": print_, "steps": [step_words(s) for s in source["steps"]], "rows": rows}
    with contextlib.suppress(
        OSError, KeyError, PipelineError
    ):  # the import may have been deleted to free space
        out |= file_of(data.snapshot_meta(store, source["snapshot"]))
    return {run["table"]: out}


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
        rest["made"] = {name: was["print"] for name, was in (finding.get("made") or {}).items()}
        return _CLIP.sub("clip", json.dumps(rest, sort_keys=True, default=str))

    return plain(a) == plain(b)


# ---- the list


def findings(store: Store) -> list[dict]:
    path = store.path / FILE
    return read_json(path) if path.is_file() else []


def shown(store: Store) -> list[dict]:
    """The kept results, each with a line when its table is not the same any more."""
    return [{**f, "changed": changed(store, f), "said": cautions_of(f)} for f in findings(store)]


def cautions_of(finding: dict) -> dict | None:
    """The cautions of a run: at most three in sight, the most serious first, and the others folded."""
    from .summary import LEVELS, MOST, of_notes

    found = finding.get("cautions") or (of_notes(finding.get("notes") or []) if finding.get("run") else [])
    if not found:
        return None
    lines = [f"{LEVELS[c['level']]}: {c['text']}" for c in found]
    return {"shown": lines[:MOST], "folded": lines[MOST:]}


def _change(store: Store, change: Callable[[list[dict]], list[dict]]) -> dict:
    with file_lock(store.path / ".findings.lock"):
        items = change(findings(store))
        write_json(store.path / FILE, items)
    return {"count": len(items)}


def keep_finding(
    store: Store, key: str | None, finding: dict, at: int | None = None, name: tuple[str, dict] | None = None
) -> dict:
    """Put a result in the report, with the state of its tables. One that is there already is not added again.
    `name`: the question, when the program has to write the title."""
    finding = {
        k: v for k, v in finding.items() if k not in ("changed", "said")
    }  # said anew each time, never stored
    # One that comes back with its date was kept before: what it was made from is not how the tables are now.
    if "created" not in finding:
        if "request" not in finding and (asked := _asked(finding)):
            finding["request"] = asked
        finding |= {"created": now(), "made": made_from(store, finding)}
    if name:
        finding["title"] = title_of(*name, finding)
    new, again = {**finding, "id": key or uuid.uuid4().hex}, False

    def change(items: list[dict]) -> list[dict]:
        nonlocal again
        if old := next((f for f in items if f["id"] == new["id"]), None):
            new.update(created=old["created"], made=old.get("made"))
            return [new if f is old else f for f in items]
        if at is not None:
            return [*items[:at], new, *items[at:]]
        again = any(same(f, new) and new.get("comment") in (None, "", f.get("comment")) for f in items)
        return items if again else [*items, new]

    return {**_change(store, change), "again": again}


def _asked(finding: dict) -> dict | None:
    """The question behind a result that does not bring it along: its SQL, or the run it is about."""
    if finding.get("query") and finding.get("code"):
        return {"action": "query", "params": {"sql": finding["code"]}}
    if finding.get("run"):
        return {"action": "run", "params": {"run": finding["run"]}}
    return None


def drop(store: Store, key: str) -> dict:
    return _change(store, lambda items: [f for f in items if f["id"] != key])


def put_in_order(store: Store, order: list[str], seen: list[str] | None = None) -> dict:
    """Give the results another order. With `seen`, the ids as they were shown, refuse if that is not how they are."""

    def change(items: list[dict]) -> list[dict]:
        ids = [f["id"] for f in items]
        if (seen is not None and seen != ids) or sorted(order) != sorted(ids):
            raise PipelineError(
                "The report was changed in the meantime. Look at it again, then move the result.", "stale"
            )
        return sorted(items, key=lambda f: order.index(f["id"]))

    return _change(store, change)


def renumber(store: Store, order: list[int]) -> dict:
    """The same with the numbers that the results have now, from 1."""
    ids = [f["id"] for f in findings(store)]
    if sorted(order) != list(range(1, len(ids) + 1)):
        raise PipelineError(f"Give every number from 1 to {len(ids)} once.", "usage")
    return put_in_order(store, [ids[n - 1] for n in order], ids)


def _one(store: Store, key: str, what: Callable[[dict], None]) -> dict:
    def change(items: list[dict]) -> list[dict]:
        found = next((f for f in items if f["id"] == key), None)
        if found is None:
            raise PipelineError("This result is no longer in the report.", "not_found")
        what(found)
        return items

    return _change(store, change)


def _check_unchanged(what: str, stored: str, before: str | None) -> None:
    if before is not None and stored != before:
        raise PipelineError(
            f"{what} was changed elsewhere in the meantime. It now says: “{stored}”. Nothing was saved over it.",
            "stale",
            [{"now": stored}],
        )


def comment_on(store: Store, key: str, comment: str, before: str | None = None) -> dict:
    """Save the comment on a result. With `before`, refuse if somebody else saved another one since."""

    def write(finding: dict) -> None:
        _check_unchanged("The comment", finding.get("comment") or "", before)
        finding["comment"] = comment

    return _one(store, key, write)


def add_picture(store: Store, key: str, image: str, part: int | None = None) -> dict:
    """The drawing that a page made for a result from outside the browser, or for one of its parts. One that is there
    stays."""

    def add(finding: dict) -> None:
        if part is not None:
            more = finding.get("more") or []
            if not 0 <= part < len(more):
                raise PipelineError("This part is no longer in the report.", "not_found")
            finding = more[part]
        if "image" not in finding:
            finding["image"] = image
            finding.setdefault("note", finding.get("draw", {}).get("note"))

    return _one(store, key, add)


def words(store: Store) -> dict:
    path = store.path / "report.json"
    return read_json(path) if path.is_file() else {}


def save_words(
    store: Store,
    title: str | None = None,
    summary: str | None = None,
    before: dict | None = None,
    assistant: bool = False,
) -> dict:
    """Save the title and the summary; what is left out stays. `before`: what the writer saw, see `comment_on`.
    What an assistant writes is marked, until a person writes something else."""
    new = {k: v for k, v in (("title", title), ("summary", summary)) if v is not None}
    with file_lock(store.path / ".findings.lock"):
        stored = words(store)
        marked = set(stored.get("by_assistant", []))
        for name, text in new.items():
            if text != stored.get(name, ""):
                _check_unchanged(f"The {name}", stored.get(name, ""), (before or {}).get(name))
                marked = marked | {name} if assistant and text else marked - {name}
        stored = {k: v for k, v in stored.items() if k != "by_assistant"} | new
        if marked:
            stored["by_assistant"] = sorted(marked)
        write_json(store.path / "report.json", stored)
    return stored


# ---- results from outside the browser


# What a report can repeat, and the action behind it.
REPORTED = {
    "query": "query",
    "summarize": "summarize",
    "explain_change": "explain_change",
    "describe_groups": "describe_groups",
    "compare_groups": "compare_groups",
    "compare_visits": "compare_visits",
    "relate_columns": "relate_columns",
    "regression": "regression",
    "survival_curves": "survival_curves",
    "survival_factors": "survival_factors",
    "compare_runs": "compare",
    "importance": "importance",
    "find_groups": "show_run",
    "summary": "summary",
    "try_row": "try_row",
    "find_weak_spots": "weak_spots",
    "score_by_group": "slices",
    "largest_errors": "largest_errors",
    "origin_of_predictions": "lineage",
    "compare_versions": "compare_versions",
}


def relate(store: Store, table: str, first: str, second: str, **options: Any) -> dict:
    """How two columns go together: numbers are correlated, labels are counted."""
    from .actions import run_action

    options = {k: v for k, v in options.items() if v is not None}
    types = data.table_types(store, table)
    numbers = all(types.get(c) in ("integer", "number", "amount", "amount_comma") for c in (first, second))
    if not numbers:
        options.pop("method", None)
    action = "relate_numbers" if numbers else "relate_categories"
    return run_action(store, action, {"table": table, "first": first, "second": second, **options})


def finding_of(store: Store, tool: str, arguments: dict) -> dict:
    """Work a result out again, in the form the report shows. `request` says what was asked."""
    from .actions import run_action

    if tool not in REPORTED:
        raise PipelineError(f"The report can take: {', '.join(REPORTED)}. Not '{tool}'.")
    arguments = {k: v for k, v in arguments.items() if v is not None}
    if tool == "summary":
        from .summary import summary

        if not {"run"} <= set(arguments) <= {"run", "parts"}:
            raise PipelineError("summary needs a run, and can take parts.", "usage")
        return summary(store, arguments["run"], arguments.get("parts"))
    request = {"action": tool, "params": {**arguments}}
    if tool == "try_row":
        from .tryrow import finding

        if not {"run"} <= set(arguments) <= {"run", "values", "id", "row", "outcome"}:
            raise PipelineError("try_row needs a run, and can take values, id, row and outcome.", "usage")
        return {**finding(store, **arguments), "request": request}
    if tool in ("importance", "find_groups"):
        if set(arguments) != {"run"}:
            raise PipelineError(f"{tool} needs one argument for the report: run.", "usage")
        of = _importance if tool == "importance" else _groups
        return {**of(store, arguments["run"]), "request": request}
    if tool in _WRITTEN:
        make = _WRITTEN[tool]
        try:
            inspect.signature(make).bind(store, **arguments)
        except TypeError as error:
            raise PipelineError(f"{tool}: {error}.", "usage") from error
        return {**make(store, **arguments), "request": request}
    if tool == "compare_runs" and arguments.pop("detail", False):
        from .side_by_side import finding

        return {**finding(store, **arguments), "request": request}
    if tool == "compare_runs":
        params = {"run_ids" if k == "runs" else k: v for k, v in arguments.items()}
        return {**_scores(store, run_action(store, "compare", params)), "request": request}
    if tool == "relate_columns":
        try:
            result = relate(store, **arguments)
        except TypeError as error:
            raise PipelineError(f"{tool}: {error}.") from error
    else:
        result = run_action(store, REPORTED[tool], arguments)
    scope = result.get("scope")
    out: dict = {
        "table": arguments.get("table"),
        "text": " ".join(filter(None, [result.get("sentence"), result.get("verdict")])),
        "scope": scope["note"] if isinstance(scope, dict) else result.get("note"),
        "method": result.get("method"),
        "notes": [c["detail"] for c in result.get("checks", []) if not c["ok"]]
        + result.get("warnings", [])
        + result.get("notes", [])
        + ([result["doubt"]] if result.get("doubt") else []),
        "code": arguments.get("sql") or result.get("code"),
        "query": "sql" in arguments or None,
        "rows_total": result.get("groups") if tool == "summarize" else None,
        "request": request,
    }
    if tool == "describe_groups":
        out |= {"columns": result["columns"], "rows": result["rows"]}
    if tool in ("query", "summarize"):
        out |= _numbers(result["columns"], result["rows"])
    return {k: v for k, v in out.items() if v not in (None, [])}


def title_of(tool: str, asked: dict, found: dict) -> str:
    """The title that the program gives a result, from the question. An assistant's own title could claim anything."""
    if found.get("title"):
        return found["title"]
    of = f" in {asked.get('table')}"
    if tool == "query":
        return f"SQL on {listed(found.get('made') or {}) or 'no table'}"
    if tool == "summarize":
        ways = {
            "mean": "Average",
            "median": "Middle value",
            "min": "Lowest",
            "max": "Highest",
            "unique": "Different",
        }
        how = asked.get("how", "rows")
        what = "Rows" if how == "rows" else f"{ways.get(how, 'Total')} {asked.get('value')}"
        return f"{what} by {listed(asked.get('by') or [])}{of}"
    if tool == "explain_change":
        return f"What changed {asked['value']}{of}, split by {listed(asked['segments'])}"
    if tool == "describe_groups":
        return f"Overview of {asked['table']}" + (f" by {asked['group']}" if asked.get("group") else "")
    if tool == "compare_groups":
        return f"{asked['value']} by {asked['group']}{of}"
    if tool == "relate_columns":
        return f"{asked['first']} and {asked['second']}{of}"
    if tool == "regression":
        return f"{asked['outcome']} explained by {listed(asked['factors'])}{of}"
    if tool == "survival_curves":
        by = f" by {asked['group']}" if asked.get("group") else ""
        return f"Time until {asked['event']}{by}{of}"
    if tool == "survival_factors":
        return f"Time until {asked['event']}, explained by {listed(asked['factors'])}{of}"
    if tool == "compare_runs":
        return f"Scores of the runs {listed([str(r) for r in asked['runs']])}"
    if tool in ("importance", "find_groups"):
        return (
            f"What run {found['run']} relies on" if tool == "importance" else f"Groups of run {found['run']}"
        )
    return f"{tool[0].upper()}{tool[1:].replace('_', ' ')}{of if asked.get('table') else ''}"


def _bars(label: str, value: str, what: str) -> dict:
    """What the browser should draw: a bar per row, because nothing else here can draw."""
    return {"label": label, "value": value, "note": f"The bars show {what}."}


def _numbers(names: list[str], rows: list[dict]) -> dict:
    """The columns and rows of a result, and what a drawing of it would show: one bar per label."""
    rows = rows[:KEPT]
    number = {
        n: all(isinstance(r[n], int | float | None) for r in rows) and any(r[n] is not None for r in rows)
        for n in names
    }
    out: dict = {"columns": [{"key": n, "label": n, "num": number[n]} for n in names], "rows": rows}
    label = next((n for n in names if not number[n]), None)
    values = [n for n in names if number[n] and not data.names_rows(n)]
    if label and values and 2 <= len(rows) <= DRAWN and len({str(r[label]) for r in rows}) == len(rows):
        out["draw"] = _bars(label, values[-1], f"{values[-1]} for each {label}")
    return out


def _scores(store: Store, result: dict) -> dict:
    """Runs side by side. The words for the difference are those of `compare`."""
    runs = [training.get_run(store, r["run"]) for r in result["runs"]]
    rows, lines = [], []
    for row, run in zip(result["runs"], runs, strict=True):
        score = row["score"] or {}
        rows.append(
            {"run": f"{row['run']}, {row['label']}", "mean": score.get("mean"), "sd": score.get("sd")}
            | {"simple": run["baseline"].get(result["metric"]) if run.get("baseline") else None}
        )
        if "difference" in row:
            clear = "clear" if row.get("clear") else "within noise"
            lines.append(f"Run {row['run']} against run {result['reference']}: the difference is {clear}.")
    name = scores.name_of(result["metric"])
    columns = [
        {"key": "run", "label": "Run", "num": False},
        {"key": "mean", "label": name, "num": True},
        {"key": "sd", "label": "Spread between folds", "num": True},
        {"key": "simple", "label": "Simple guess", "num": True},
    ]
    columns = [c for c in columns if any(r[c["key"]] is not None for r in rows)]
    return {
        "table": runs[0]["table"],
        "run": runs[0]["id"],
        "text": " ".join(lines),
        "scope": "Validation rows, averaged over the folds",
        "notes": [result["message"]] if result["message"] else [],
        "columns": columns,
        "rows": rows,
        "draw": _bars("run", "mean", f"{name} of each run"),
    }


def _importance(store: Store, run_id: str | int) -> dict:
    from .insight import importance

    run, found = training.get_run(store, run_id), importance(store, run_id)
    trees = any(f["gain_share"] is not None for f in found["features"])
    names = {"feature": "Column", "shuffled": "When shuffled", "push_share": "Average push"}
    names |= {"gain_share": "Gain in trees"} if trees else {}
    return {
        "table": run["table"],
        "run": run["id"],
        "text": f"When shuffled: how much worse {scores.name_of(found['metric'])} gets on validation rows. "
        f"Average push{' and gain are shares' if trees else ' is the share'} of the total.",
        "notes": run["notes"],
        "method": run["label"],
        "columns": [{"key": k, "label": v, "num": k != "feature"} for k, v in names.items()],
        "rows": [{k: f[k] for k in names} for f in found["features"]],
        "draw": _bars("feature", "shuffled", "how much worse the score gets when a column is shuffled"),
    }


def _group_scores(store: Store, run: str | int, column: str) -> dict:
    found, of = training.slices(store, run, column), training.get_run(store, run)
    name = scores.name_of(found["metric"])
    rows = [
        {"group": g["value"], "rows": g["rows"], **{k: g["range"].get(k) for k in ("score", "low", "high")}}
        for g in found["groups"]
    ]
    whole = found["all"]
    heads = {"group": found["column"], "rows": "Rows", "score": name, "low": "From", "high": "To"}
    return {
        "title": f"{name} by {found['column']}, run {of['id']}",
        "table": of["table"],
        "run": of["id"],
        "text": f"{name} in each group, with its 95% range. For all rows it is {num(whole['score'])}. Groups whose ranges "
        "overlap may differ by chance only.",
        "scope": f"Validation rows of split {of['split'][:8]}",
        "method": of["label"],
        "columns": [{"key": k, "label": v, "num": k != "group"} for k, v in heads.items()],
        "rows": rows,
    }


def _worst_rows(store: Store, run: str | int, limit: int = 10) -> dict:
    from .insight import largest_errors

    of, found = training.get_run(store, run), largest_errors(store, run, limit)
    shown = list(found[0]["values"])[:8] if found else []
    keys = [f"in_{i}" for i in range(len(shown))]  # a column may be called "row" or "predicted"
    rows = [
        {
            "row": e["row"] if e["id"] is None else e["id"],
            "actual": e["actual"],
            "predicted": e["predicted"],
            **{k: e["values"][c] for k, c in zip(keys, shown, strict=True)},
        }
        for e in found
    ]
    heads = {"row": of["spec"]["id"] or "Row", "actual": "Really", "predicted": "Predicted"}
    heads |= dict(zip(keys, shown, strict=True))
    number = {k: all(isinstance(r[k], int | float | None) for r in rows) for k in heads}
    return {
        "title": f"Largest errors of run {of['id']}",
        "table": of["table"],
        "run": of["id"],
        "text": "The rows that the model got most wrong while they were held out. Such a row is often a mistake in the data.",
        "scope": f"Validation rows of split {of['split'][:8]}",
        "method": of["label"],
        "columns": [{"key": k, "label": v, "num": number[k]} for k, v in heads.items()],
        "rows": rows,
    }


def _versions(store: Store, first: str, second: str | None = None) -> dict:
    from .against import finding

    return finding(store, first, second)


def _origin(store: Store, file: str) -> dict:
    from .registry import origin

    return origin(store, file)


_WRITTEN = {
    "score_by_group": _group_scores,
    "largest_errors": _worst_rows,
    "find_weak_spots": weak.finding,
    "origin_of_predictions": _origin,
    "compare_versions": _versions,
}


def _groups(store: Store, run_id: str | int) -> dict:
    from .patterns import called, returns

    run = training.get_run(store, run_id)
    if run["task"] != "clustering":
        raise PipelineError(f"Run {run['id']} did not look for groups.")
    groups = run["result"]["groups"]
    told = any("comes_back" in g for g in groups)  # older runs do not know it
    return {
        "table": run["table"],
        "run": run["id"],
        "text": groups_words(run),
        "scope": run["scope"],
        "method": run["label"],
        "notes": run["notes"],
        "columns": [
            {"key": "group", "label": "Group", "num": False},
            {"key": "rows", "label": "Rows", "num": True},
            {"key": "share", "label": "Share of rows (%)", "num": True},
            *([{"key": "back", "label": "Comes back", "num": False}] if told else []),
            {"key": "traits", "label": "What stands out", "num": False},
        ],
        "rows": [
            {"group": called(g), "rows": g["rows"], "share": round(100 * g["share"], 1)}
            | ({"back": returns(g) if "comes_back" in g else ""} if told else {})
            | {"traits": "; ".join(g["traits"]) or "Close to the average row"}
            for g in groups
        ],
        "draw": _bars("group", "rows", "the rows of each group"),
    }


def groups_words(run: dict) -> str:
    """What was found and how clear it is. The page of the groups says the same."""
    summary, result = run["summary"], run["result"]
    cloud = result.get("one_cloud_silhouette")
    text = (
        f"{plural(len(result['groups']), 'group')} in {num(run['rows'])} rows. "
        f"Silhouette {num(summary['silhouette']['mean'], 2)}: how much closer rows are to their own group than to the "
        f"next, from -1 to 1. Shuffled data reaches {num(result['shuffled_silhouette'], 2)}"
    )
    text += "" if cloud is None else f", one cloud without any groups {num(cloud, 2)}"
    return text + (
        f". Stability {num(summary['stability']['mean'], 2)}: how alike the groups are when learned from other rows; "
        "1 is identical, 0 is chance."
    )
