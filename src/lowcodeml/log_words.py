"""The audit log in words, for the page and the command line. The stored lines are chained by check sums and keep the
words they were written with, so only what is shown follows the pages. Lines of older versions are read here too."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from typing import Any

from .project import Store, size_words
from .words import num, plural

ASSISTANTS = "choice for assistants changed"
TAKEN_OVER = "choices of another project taken over"
# Events whose stored name is not what the pages say. The others only get a capital letter.
TITLES = {
    ASSISTANTS: "Assistant settings changed",
    TAKEN_OVER: "Assistant settings taken over from another project",
    "code allowed": "Own code allowed",
    "counted as it is": "Counts used as they are",
    "counted over": "Counts set in relation to another column",
    "how long the record of use is kept": "Time to keep the record of use changed",
    "how outcomes arrive": "How outcomes arrive changed",
    "known before the outcome": "Columns marked as known before the outcome",
    "live use collected": "Record of live use read in",
    "may show test rows": "Table allowed for exploring, although it may show test rows",
    "meaning of outcomes": "Meaning of the outcomes changed",
    "measures in one column": "Units within one column changed",
    "names for codes": "Names for codes changed",
    "no longer called independent": "Rows no longer marked as independent",
    "no longer known before the outcome": "Columns no longer marked as known before the outcome",
    "record of use forgotten": "Old record of use deleted",
    "rows accepted": "Missing test rows accepted",
    "rows called independent": "Rows marked as independent",
    "rows scored": "Predictions made",
    "same rows judged": "Nearly the same records compared",
    "split created": "Test rows set aside",
    "storage chosen": "Form of stored tables changed",
    "tables converted": "Stored tables converted",
    "test question": "Question with several tests changed",
}
TASKS = {
    "analysis": "Answer questions about data",
    "classification": "Predict an outcome or a category",
    "regression": "Predict a number",
    "forecasting": "Forecast the next days, weeks or months",
    "survival": "Predict how long until something happens",
}
SEND = {"results": "Results only", "rows": "Results and rows"}
FORMS = {"duckdb": "DuckDB files", "parquet": "Parquet files", "csv": "CSV files"}
# What each detail is called. Without an entry, a detail keeps its stored name.
LABELS = {
    "added": "New rows",
    "after": "After",
    "again": "Together with",
    "against": "Compared with version",
    "answered": "Answered",
    "answers": "Answers",
    "arrive": "Arrive",
    "before": "Before",
    "by": "By",
    "bytes": "Size",
    "changed_only": "Only what changed",
    "changes": "Corrections",
    "checksum": "Check sum",
    "column": "Column",
    "columns": "Columns",
    "complete": "Complete",
    "copy_of": "Copy of",
    "corrections": "Corrections",
    "count": "Counts",
    "days": "Days",
    "deleted": "Deleted",
    "different": "Different",
    "duckdb": "DuckDB version",
    "edition": "Edition",
    "ended_by": "Ended by",
    "ends": "Replaces split",
    "equations": "Equations",
    "expected": "Expected",
    "failed": "Not converted",
    "file": "File",
    "files": "Files",
    "folder": "Folder",
    "forecast": "Forecast",
    "form": "Form",
    "format": "Format",
    "happened": "Happened",
    "inputs": "Made from",
    "keep": "Versions kept",
    "kind": "Kind",
    "least": "Stops below, % of the rows of last time",
    "like": "Same settings as",
    "list": "List",
    "made_blank": "Turned into blanks",
    "missing": "Missing test rows",
    "model": "Model",
    "name": "Name",
    "names": "Names",
    "network": "Network",
    "never": "Never sent",
    "number": "Number",
    "numbers": "Numbers changed",
    "of": "Of",
    "older_than_days": "Older than, in days",
    "open": "Still open",
    "others": "Others for comparison",
    "over": "In relation to",
    "own": "Own summaries",
    "parts": "Parts",
    "passed_over": "Saved although doubtful",
    "pipeline": "Pipeline",
    "question": "Question",
    "real": "Found to be real",
    "reason": "Reason",
    "result": "Result",
    "results": "Results",
    "roles": "Uses",
    "run": "Run",
    "runs": "Runs",
    "same": "The same",
    "settle": "Seconds a file has to rest",
    "sha256": "Check sum",
    "silence": "No answer means",
    "source": "From",
    "split": "Split",
    "splits": "Splits",
    "steps": "Steps",
    "summaries": "Summaries",
    "table": "Table",
    "tables": "Tables",
    "taken_back": "Taken back",
    "target": "Target",
    "task": "Purpose",
    "test_rows": "Test rows",
    "tests": "Tests",
    "title": "Title",
    "undone": "Undone",
    "unit": "Unit",
    "unsure": "Not sure",
    "values": "Values",
    "verdict": "Result",
    "version": "Version",
    "waived": "Checks set aside",
    "what": "Change",
    "who": "Started by",
}
SUMS = ("sha256", "checksum")  # long, and only looked at to compare
SHORT = 12


def read(store: Store) -> Iterator[dict]:
    """Every line of the log in words, the oldest first: `title`, and `detail` as a list of parts. A part has a text
    and mostly a label. That of a check sum is cut, with all of it in `whole`."""
    before: dict[str, Any] = {"send": "results", "keep": None}
    for entry in store.audit_log():
        if entry["event"] == ASSISTANTS:
            detail, before = _assistants(before, entry)
        else:
            detail = _parts(entry)
            if entry["event"] == TAKEN_OVER:
                before["never"] = [*(before.get("never") or []), *entry.get("never", [])]
        title = TITLES.get(entry["event"], entry["event"][:1].upper() + entry["event"][1:])
        yield {"time": entry.get("time"), "table": entry.get("table"), "title": title, "detail": detail}


def log(store: Store) -> list[dict]:
    """The stored lines, each with `said`: the same in words."""
    return [{**entry, "said": line(one)} for entry, one in zip(store.audit_log(), read(store), strict=True)]


def line(one: dict) -> str:
    """A line of `read` as one text, with nothing cut."""
    parts = [_text({**p, "text": p.get("whole", p["text"])}) for p in one["detail"]]
    return f"{one['title']}. {'; '.join(parts)}" if parts else one["title"]


def _text(part: dict) -> str:
    return f"{part['label']}: {part['text']}" if part.get("label") else part["text"]


# ---- what each event says


def _part(label: str | None, text: str, **more: Any) -> dict:
    return {"label": label, "text": text, **more}


def _parts(entry: dict) -> list[dict]:
    event, out = entry["event"], []
    left = {
        k: v
        for k, v in entry.items()
        if k not in ("time", "event", "previous") and v is not None and v not in ("", [], {})
    }
    by = left.pop("by", None)
    was = left.pop("rows_before", None)
    for key, value in left.items():
        if special := _SPECIAL.get((event, key)):
            label, text = special(value)
            out.append(_part(label, text))
        elif key in SUMS:
            whole = str(value)
            cut = {"whole": whole} if len(whole) > SHORT else {}
            out.append(_part(LABELS[key], f"{whole[:SHORT]}…" if cut else whole, **cut))
        elif key in ("rows", "rows_after") and isinstance(value, int):
            text = plural(value, "row")
            out.append(_part(None, text if was in (None, value) else f"{text}, {num(was)} before"))
        else:
            out.append(_part(LABELS.get(key, key.replace("_", " ").capitalize()), _value(value)))
    return [*out, _part(LABELS["by"], str(by))] if by else out


def _value(value: Any) -> str:
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, int | float):
        return num(value)
    if isinstance(value, dict):
        return ", ".join(f"{k}: {_value(v)}" for k, v in value.items())
    if isinstance(value, list | tuple):
        return ", ".join(map(_value, value))
    return str(value)


def _moved(rows: Any) -> tuple[None, str] | tuple[str, str]:
    """The rows of a pipeline run: for each table how many there were and are."""
    if not isinstance(rows, dict):
        return None, plural(rows, "row")
    return "Rows", ", ".join(
        f"{t} {num(n[1])} ({num(n[0])} before)" if isinstance(n, list) and len(n) == 2 else f"{t} {_value(n)}"
        for t, n in rows.items()
    )


def _as(label: str, words: dict[str, str] | None = None) -> Callable[[Any], tuple[str, str]]:
    return lambda value: (label, (words or {}).get(value) or _value(value))


_SPECIAL: dict[tuple[str, str], Callable[[Any], tuple[str | None, str]]] = {
    ("project created", "task"): _as("Purpose", TASKS),
    ("purpose changed", "before"): _as("Before", TASKS),
    ("purpose changed", "after"): _as("Now", TASKS),
    ("project renamed", "after"): _as("Now"),
    ("storage chosen", "before"): _as("Before", FORMS),
    ("storage chosen", "after"): _as("Now", FORMS),
    ("tables converted", "form"): _as("Now", FORMS),
    ("tables written to files", "kind"): _as("Form", FORMS),
    ("rules changed", "before"): _as("Rules before"),
    ("rules changed", "after"): _as("Rules now"),
    ("answer rules changed", "before"): _as("Rules before"),
    ("answer rules changed", "after"): _as("Rules now"),
    ("versions compared", "test_rows"): _as("On the test rows"),
    ("test rows opened", "number"): _as("Times opened"),
    ("how outcomes arrive", "after"): _as("Days to wait"),
    ("disk space freed", "bytes"): lambda size: ("Freed", size_words(size)),
    ("record of use forgotten", "bytes"): lambda size: ("Freed", size_words(size)),
    ("record of use forgotten", "days"): _as("Days deleted"),
    ("how long the record of use is kept", "days"): _as("Days"),
    ("pipeline run", "rows"): _moved,
}


# ---- the settings for assistants


def _assistants(before: dict, entry: dict) -> tuple[list[dict], dict]:
    """What changed since the line before: each line holds the whole state, so two of them look alike."""
    now = {**before, **{k: v for k, v in entry.items() if k in _STATE}}
    out = []
    if now["send"] != before["send"]:
        out.append(_part("May receive", SEND.get(now["send"], str(now["send"]))))

    def came(key: str) -> list[str]:
        return [c for c in now.get(key) or [] if c not in (before.get(key) or [])]

    def went(key: str) -> list[str]:
        return [c for c in before.get(key) or [] if c not in (now.get(key) or [])]

    people, things = came("people"), came("things")
    no_more = [c for c in things if c in (before.get("people") or [])]
    lists = {
        "Identify people": people,
        "No longer identify people": no_more,
        "Do not identify people": [c for c in things if c not in no_more],
        "Never sent": came("never"),
        "May be sent again": went("never"),
        "Numbers may be sent of": came("allowed"),
        "Numbers no longer sent of": went("allowed"),
    }
    out += [_part(label, ", ".join(names)) for label, names in lists.items() if names]
    if now["keep"] != (before["keep"] or _KEPT):
        out.append(_part("List of what assistants did is kept for", plural(now["keep"], "day")))
    if not out:  # saved as it was, which confirms it
        out.append(_part("May receive", f"{SEND.get(now['send'], str(now['send']))}, as before"))
    return [*out, _part(LABELS["by"], str(entry["by"]))] if entry.get("by") else out, now


_STATE = ("send", "keep", "never", "allowed", "things", "people")
_KEPT = 90  # days, until somebody chooses others
