"""The results somebody keeps for the report, whether from the browser, the command line, Python or an assistant.

They are in `findings.json`, in the order of the report, and the title and summary are in `report.json`. A kept result
does not follow its table. So it remembers the steps and the row count of that moment, and the report can say when the
table has changed since. It also remembers what was asked (`request`), so that it can be asked again.
`report_page.py` writes the file.

Headings and own texts are entries of the same list (`blocks.py`). A project can have several reports. They share their
results: `items` of a report says which entries it has and in which order. As long as there is only one, it has them all.
"""

from __future__ import annotations

import contextlib
import inspect
import json
import re
import uuid
from collections.abc import Callable, Iterator
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any

from . import (
    answer_rules,
    blocks,
    captions,
    codes,
    data,
    figures,
    holds,
    more_rows,
    not_in_data,
    scores,
    sql,
    training,
    units,
    weak,
)
from . import portable as core
from .portable import PipelineError
from .project import ACTOR, Store, digest, file_lock, now, read_json, write_json
from .words import listed, num, plural

FILE = "findings.json"
KEPT = 200  # rows of a result that go along
DRAWN = 25  # bars of a drawing that the browser makes for a result from elsewhere
# What the page says anew each time and is never stored.
_SAID = ("changed", "said", "about", "parts", "unknown", "outdated", "update", "can_update")
_NOT_THE_RESULT = (
    *("id", "created", "comment", "comment_at", "request", "facts", "caption", "answer"),
    *("next", "updated", "former", "drawing", *_SAID),
)
_CLIP = re.compile(r"clip-\w+-\d+")  # a drawing gets new names for its parts every time it is made


def step_words(step: dict) -> str:
    """A table step in words, with its values. Like `describeStep` in ui/pages-clean.js."""
    return _words_of(step) + (f", only where {step['only_where']}" if step.get("only_where") else "")


def _words_of(step: dict) -> str:
    listed, op = ", ".join(step.get("columns", [])), step["op"]
    if op == "derive" and (said := step.get("watched", {})).get("start"):
        return f"new column {step['name']}: {said['unit']} from {said['start']} to {said['end']}, or until {said['until']}"
    if op == "derive":
        return f"new column {step['name']} = {step['formula']}"
    if op == "filter":
        return f"keep rows where {step['formula']}"
    if op == "replace" and step.get("alone"):
        return f"{step['column']}: one value for rows that are the same, by the answers of a person"
    if op == "replace":
        pairs = [f'"{a}" with "{b}"' for a, b in step["values"].items()]
        more = f" and {len(pairs) - 3} more" if len(pairs) > 3 else ""
        what = {"part": "the letters ", "pattern": "the pattern "}.get(step.get("match"), "")
        said = [", capitals or not" if step.get("any_case") else ""]
        said += [{"number": ", as numbers with decimals", "text": ", as text"}.get(step.get("type"), "")]
        return f"in {listed or step['column']}, replace {what}{', '.join(pairs[:3])}{more}{''.join(said)}"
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
        said = [case[step["case"]]] if step.get("case") in case else []
        said += ["without accents"] if step.get("accents") else []
        return f"tidy the text in {listed}" + (f" ({', '.join(said)})" if said else "")
    if op == "letters":
        return f"repair broken letters in {listed}"
    if op == "rename":
        pairs = [f"{a} to {b}" for a, b in step["names"].items()]
        return f"rename {', '.join(pairs[:3])}" + (f" and {len(pairs) - 3} more" if len(pairs) > 3 else "")
    if op == "drop_missing":
        return f"remove rows with a blank in {listed}"
    if op == "dedupe":
        ways = {"last": ", keep the last one", "none": ", keep none of them"}
        ways |= {k: f", keep the one with the {k} {step.get('by')}" for k in ("highest", "lowest")}
        same = f" (same {listed})" if listed else ""
        took = [f"{c} ({how})" for c, how in step.get("take", {}).items()]
        more = f", and take from the others: {', '.join(took[:5])}" if took else ""
        more += f" and {len(took) - 5} more" if len(took) > 5 else ""
        return f"remove repeated rows{same}{ways.get(step.get('keep'), '')}{more}"
    if op == "columns":
        out = step.get("leave_out", [])
        more = f" and {len(out) - 5} more" if len(out) > 5 else ""
        return f"leave out {', '.join(out[:5])}{more}" if out else "order the columns"
    if op == "cell":
        old, new = ("blank" if step.get(k) is None else step[k] for k in ("old", "new"))
        return (
            f"correct {step['column']} from {old} to {new} where {step['id']} is {step['is']}, because: "
            f"{step['reason']}"
        )
    return f"run {step.get('function')}() from steps.py"


_TYPED = re.compile(
    r"""(?P<name>col\(\s*(?:"[^"]*"|'[^']*')\s*\)|\[[^\]]*\])"""
    r"""|'(?:[^'\\]|\\.)*'|"(?:[^"\\]|\\.)*"|(?<![\w.])\d\w*(?:\.\w+)*"""
)


def told(formula: str, store: Store | None = None) -> str:
    """A formula for whoever asks. An assistant that gets results only sees a sign in place of each value that somebody
    typed: `income != 9310190` names the income of one person."""
    if not _is_careful(store):
        return formula
    return _TYPED.sub(lambda found: found[0] if found["name"] else "…", formula)


def _is_careful(store: Store | None) -> bool:
    from . import counted

    return bool(ACTOR.get()) if store is None else counted.least(store) is not None


def step_told(step: dict, store: Store | None = None) -> str:
    """A step of a table in words for whoever asks: see `told`. Without a project, such as for what is saved for all of
    them, no assistant gets the values."""
    if not _is_careful(store):
        return step_said(step)
    out = {**step, **{k: "…" for k in ("value", "below", "above") if k in step}}
    out |= {k: "…" for k in ("is", "old", "new", "reason") if k in step or step["op"] == "cell"}
    out |= {k: told(step[k], store) for k in ("formula", "only_where") if k in step}
    if step.get("values"):
        out["values"] = {"…": "…"} if isinstance(step["values"], dict) else ["…"]
    if "until" in step.get("watched", {}):
        out["watched"] = {**step["watched"], "until": "…"}
    return step_said(out)


def step_said(step: dict) -> str:
    """A step of a table in words, with the saved fixes it was copied from."""
    mark = step.get("saved")
    return step_words(step) + (f" (from {mark['name']}, version {mark['version']})" if mark else "")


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
        steps = [step_said(s) for s in store.table_entry(name)["steps"]]
        out[name] = {"print": data.fingerprint(store, name), "steps": steps, "rows": rows}
        out[name]["held"] = held_back(store, name)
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
    out = {"print": print_, "steps": [step_said(s) for s in source["steps"]], "rows": rows}
    with contextlib.suppress(
        OSError, KeyError, PipelineError
    ):  # the import may have been deleted to free space
        out |= file_of(data.snapshot_meta(store, source["snapshot"]))
    return {run["table"]: out}


def held_back(store: Store, table: str) -> str | None:
    """Changes with the test rows that this table holds back, its own or those of another. None: it shows all rows."""
    lock = data.lock_of(store, table)
    if not lock:
        return None
    name = data.locked_name(store, table, lock)
    split = read_json(store.path / "splits" / lock / "split.json")
    return name if name != lock or split["rows"]["test"] else None


def changed(store: Store, finding: dict) -> str | None:
    """One line about a result whose table is not the same any more, or older than it should be."""
    from . import pipelines

    known, now = store.manifest()["tables"], []
    for name, was in (finding.get("made") or {}).items():
        if name not in known:
            now.append(f"The table {name} is no longer in the project.")
        elif data.fingerprint(store, name) != was["print"]:
            now.append(f"The table {name} has changed since this was made.")
        elif older := data.outdated(store, name):
            verb = "has" if len(older) == 1 else "have"
            now.append(f"{' and '.join(older)} {verb} changed since the table {name} was made.")
        if name in known and (late := pipelines.late_words(store, name)):
            now.append(late)
        if finding.get("run"):
            continue
        if "held" not in was:  # kept by a version that did not write it down
            if _locked_later(store, name, finding):
                now.append(f"It includes rows of {name} that were locked as test rows later.")
        elif (held := held_back(store, name)) != was["held"]:
            now.append(
                f"It includes rows of {name} that were locked as test rows later."
                if not was["held"]
                else f"Other rows of {name} are held back as test rows now."
                if held
                else f"It lacks rows of {name} that were test rows then and are none now."
            )
    return " ".join(now) or None


def _locked_later(store: Store, table: str, finding: dict) -> bool:
    """Whether a result was kept before test rows of its table were set aside."""
    lock = data.lock_of(store, table) if finding.get("created") else None
    if not lock:
        return False
    split = read_json(store.path / "splits" / lock / "split.json")
    return bool(split["rows"]["test"]) and finding["created"] < split["created"]


def before_the_lock(store: Store, finding: dict) -> bool:
    """Whether a result may include rows that are locked as test rows now."""
    known = {} if finding.get("run") else store.manifest()["tables"]

    def includes(name: str, was: dict) -> bool:
        if "held" not in was:  # kept by a version that did not write it down
            return _locked_later(store, name, finding)
        held = held_back(store, name)
        return bool(held) and held != was["held"]

    return any(includes(name, was) for name, was in (finding.get("made") or {}).items() if name in known)


def same(a: dict, b: dict) -> bool:
    """Whether two kept results show the same, so that a second press of the button adds nothing."""

    def plain(finding: dict) -> str:
        rest = {k: v for k, v in finding.items() if k not in _NOT_THE_RESULT}
        rest["made"] = {name: was["print"] for name, was in (finding.get("made") or {}).items()}
        return _CLIP.sub("clip", json.dumps(rest, sort_keys=True, default=str))

    return plain(a) == plain(b)


# ---- the list


# The report that a command or a request names, for as long as it runs. Otherwise the one that was opened last.
_CHOSEN: ContextVar[str | None] = ContextVar("report", default=None)


@contextlib.contextmanager
def using(store: Store, name: str | None) -> Iterator[None]:
    """Work on this report, by its id or its title, and leave the open one as it is."""
    from .several import which

    before = _CHOSEN.set(which(store, name) if name is not None else _CHOSEN.get())
    try:
        yield
    finally:
        _CHOSEN.reset(before)


def book(store: Store) -> dict:
    path = store.path / "report.json"
    return read_json(path) if path.is_file() else {}


def open_one(known: dict) -> str:
    chosen = _CHOSEN.get()
    now = known.get("open", "") if chosen is None else chosen
    return now if now in (known.get("others") or {}) else ""


def words(store: Store) -> dict:
    """What is chosen and written about the report itself: title, summary, style, and what the file may hold."""
    known = book(store)
    return words_of(known, open_one(known))


def words_of(known: dict, name: str) -> dict:
    return known["others"][name] if name else {k: v for k, v in known.items() if k not in ("others", "open")}


def write_words(store: Store, new: dict) -> None:
    """Put this in the place of `words`. Only while holding the lock of the results."""
    known = book(store)
    if name := open_one(known):
        known["others"][name] = new
    else:
        known = {**new, **{k: known[k] for k in ("others", "open") if k in known}}
    write_json(store.path / "report.json", known)


def pool(store: Store) -> list[dict]:
    path = store.path / FILE
    return read_json(path) if path.is_file() else []


def items_of(kept: list[dict], said: dict) -> list[dict]:
    if "items" not in said:
        return kept
    by_id = {e["id"]: e for e in kept}
    return [by_id[i] for i in said["items"] if i in by_id]


def entries(store: Store) -> list[dict]:
    """Results, headings and texts of the report, in order."""
    return items_of(pool(store), words(store))


def findings(store: Store) -> list[dict]:
    """The results of the report without its headings and texts."""
    return blocks.results(entries(store))


def shown(store: Store) -> list[dict]:
    """The entries of the report. Results come with a line when their table is not the same any more, and texts with
    their numbers filled in."""
    from . import renewal

    kept, out = entries(store), []
    updated = max((f["updated"] for f in kept if f.get("updated")), default="")
    abouts = captions.numbered(kept)
    for f, about in zip(kept, abouts, strict=True):
        if blocks.is_block(f):
            out.append(_shown_block(f, kept, updated))
            continue
        line, reason = changed(store, f), None
        if line:
            reason = renewal.why_not(store, f)
        out.append(
            {**f, "changed": line, "said": cautions_of(f), "about": about}
            | ({"can_update": reason is None, "why_not": reason} if line else {})
            | ({"update": renewal.beside(f)} if f.get("next") else {})
            | (
                {"outdated": True}
                if f.get("comment") and _older(f.get("comment_at"), f.get("updated"))
                else {}
            )
        )
    return out


def _moment() -> str:
    """Finer than `now`, because a text can be written in the same second as an update is taken."""
    return datetime.now(UTC).isoformat()


def summary_outdated(store: Store) -> bool:
    """Whether results changed after the summary was written."""
    said, taken = words(store), [f["updated"] for f in findings(store) if f.get("updated")]
    return bool(said.get("summary") and taken) and _older(said.get("summary_at"), max(taken))


def _older(written: str | None, updated: str | None) -> bool:
    return bool(updated) and (written or "") < (updated or "")


def _shown_block(block: dict, kept: list[dict], updated: str) -> dict:
    said = blocks.fill(block, kept)
    out = {**block, "plain": blocks.plain(block["text"], said)}
    if block["block"] == "text":
        out["parts"] = blocks.parsed(block["text"], said)
        out["gone"] = sorted(label for label, one in said.items() if one == blocks.REMOVED)
        if not block.get("numbers") and _older(block["written"], updated):
            out["outdated"] = True
    return out


def cautions_of(finding: dict) -> dict | None:
    """The cautions of a run: at most three in sight, the most serious first, and the others folded."""
    from .summary import LEVELS, MOST, of_notes

    found = finding.get("cautions") or (of_notes(finding.get("notes") or []) if finding.get("run") else [])
    if not found:
        return None
    lines = [f"{LEVELS[c['level']]}: {c['text']}" for c in found]
    return {"shown": lines[:MOST], "folded": lines[MOST:]}


def _change(store: Store, change: Callable[[list[dict]], list[dict]]) -> dict:
    """Change the entries of the report. A result that another report has too is changed there as well, and stays there
    when it is removed here."""
    with file_lock(store.path / ".findings.lock"):
        stored, known = pool(store), book(store)
        said = words(store)
        before = items_of(stored, said)
        had = {e["id"] for e in before}
        items = change(list(before))
        if known.get("others") or "items" in said:
            here = open_one(known)
            elsewhere = {
                i
                for name in ["", *known.get("others", {})]
                if name != here
                for i in words_of(known, name).get("items", [])
            }
            new = {e["id"]: e for e in items}
            stored = [
                new.pop(e["id"], e)
                for e in stored
                if e["id"] in new or e["id"] in elsewhere or e["id"] not in had
            ]
            stored += new.values()
            write_words(store, {**said, "items": [e["id"] for e in items]})
            write_json(store.path / FILE, stored)
        else:
            write_json(store.path / FILE, items)
    return {"count": len(blocks.results(items))}


def keep_finding(
    store: Store, key: str | None, finding: dict, at: int | None = None, name: tuple[str, dict] | None = None
) -> dict:
    """Put a result in the report, with the state of its tables. One that is there already is not added again.
    `name`: the question, when the program has to write the title."""
    finding = {k: v for k, v in finding.items() if k not in (*_SAID, "why_not", "plain", "gone")}
    if blocks.is_block(finding):  # one that was removed comes back
        return _put_back(store, {**finding, "id": key or finding["id"]}, at)
    finding = only_shown(finding)
    # One that comes back with its date was kept before: what it was made from is not how the tables are now.
    if "created" not in finding:
        if "request" not in finding and (asked := _asked(finding)):
            finding["request"] = asked
        if found := holds.facts(store, finding):
            finding["facts"] = found
        finding = units.mark(store, finding)
        if "answer" in finding and not (answer := figures.main_of(finding["answer"])):
            finding.pop("answer")
        elif "answer" in finding:
            finding["answer"] = answer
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


def _put_back(store: Store, entry: dict, at: int | None) -> dict:
    def change(items: list[dict]) -> list[dict]:
        rest = [e for e in items if e["id"] != entry["id"]]
        place = len(rest) if at is None else at
        return [*rest[:place], entry, *rest[place:]]

    return {**_change(store, change), "again": False}


def write_block(
    store: Store,
    kind: str,
    text: str,
    *,
    level: int = 1,
    key: str | None = None,
    at: int | None = None,
    before: str | None = None,
    assistant: bool = False,
    strict: bool = True,
) -> dict:
    """Add a heading or a text to the report, or with `key` change one. `at`: its place, from 0. Numbers of results
    stand in braces, see `blocks.py`. With `before`, refuse if somebody else saved another text since."""
    text = blocks.check(kind, text, level)
    made: dict = {}

    def change(items: list[dict]) -> list[dict]:
        old = next((e for e in items if e["id"] == key), None) if key else None
        if key and (old is None or old.get("block") != kind):
            raise PipelineError(f"This {kind} is no longer in the report.", "not_found")
        if old:
            _check_unchanged(f"The {kind}", old["text"], before)
        said, numbers = (
            blocks.resolve(text, items, (old or {}).get("numbers"), strict) if kind == "text" else (text, {})
        )
        if assistant:
            blocks.check_assistant(said)
        made.update(id=key or uuid.uuid4().hex, block=kind, text=said, written=_moment())
        made.update({"level": level} if kind == "heading" else {"numbers": numbers})
        if assistant or (old and old.get("by_assistant") and old["text"] == said):
            made["by_assistant"] = True
        if old:
            return [made if e is old else e for e in items]
        place = len(items) if at is None else max(0, min(at, len(items)))
        return [*items[:place], made, *items[place:]]

    return {**_change(store, change), "id": made["id"], "text": made["text"]}


def only_shown(finding: dict) -> dict:
    """Without what the page keeps in its rows beside the columns that it shows, such as every point of a drawing."""
    out = {**finding, **({"more": [only_shown(p) for p in finding["more"]]} if finding.get("more") else {})}
    if out.get("columns") and out.get("rows"):
        keys = {c["key"] for c in out["columns"]}
        out["rows"] = [{k: v for k, v in row.items() if k in keys} for row in out["rows"]]
    return out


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


def refs(items: list[dict]) -> list[str]:
    """What each entry is called outside the browser: results are 1, 2, 3, and headings and texts a, b, c."""
    out, count, blocks_ = [], 0, 0
    for entry in items:
        if blocks.is_block(entry):
            blocks_ += 1
            letters, n = "", blocks_
            while n:
                n, rest = divmod(n - 1, 26)
                letters = chr(97 + rest) + letters
            out.append(letters)
        else:
            count += 1
            out.append(str(count))
    return out


def at_ref(store: Store, ref: str | int) -> dict:
    """The entry with this number or letter."""
    items = entries(store)
    for name, entry in zip(refs(items), items, strict=True):
        if name == str(ref).strip().lower():
            return entry
    raise PipelineError(
        f"The report has no entry {ref}. It has: {', '.join(refs(items)) or 'none'}.", "not_found"
    )


def renumber(store: Store, order: list[int | str]) -> dict:
    """The same with the numbers and letters that the entries have now, such as [a, 2, 1]."""
    items = entries(store)
    by_ref = dict(zip(refs(items), (e["id"] for e in items), strict=True))
    wanted = [str(n).strip().lower() for n in order]
    if sorted(wanted) != sorted(by_ref):
        letters = any(not r.isdigit() for r in by_ref)
        each = ", ".join(by_ref) if letters else f"every number from 1 to {len(by_ref)}"
        raise PipelineError(f"Give {each} once{' each' if letters else ''}.", "usage")
    return put_in_order(store, [by_ref[n] for n in wanted], list(by_ref.values()))


def change_one(store: Store, key: str, what: Callable[[dict], None]) -> dict:
    def change(items: list[dict]) -> list[dict]:
        found = next((f for f in items if f["id"] == key), None)
        if found is None:
            raise PipelineError("This result is no longer in the report.", "not_found")
        what(found)
        return items

    return _change(store, change)


def count_again(store: Store) -> None:
    """Count the groups of the results again, after a person said what a column stands for. A result whose table is not
    the same any more keeps its counts until it is updated."""

    def change(items: list[dict]) -> list[dict]:
        for f in blocks.results(items):
            if f.get("facts") and f.get("made") == made_from(store, f):
                f["facts"] = holds.facts(store, f) or {}
        return items

    if any(f.get("facts") for f in findings(store)):
        _change(store, change)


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
        finding |= {"comment": comment, "comment_at": _moment()}

    return change_one(store, key, write)


def caption_on(store: Store, key: str, caption: str, part: int | None = None) -> dict:
    """Put another sentence in the place of the program's caption. An empty one brings the program's back."""

    def write(finding: dict) -> None:
        if part is not None:
            more = finding.get("more") or []
            if not 0 <= part < len(more):
                raise PipelineError("This part is no longer in the report.", "not_found")
            finding = more[part]
        finding.pop("caption", None)
        if caption.strip():
            finding["caption"] = caption.strip()

    return change_one(store, key, write)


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

    return change_one(store, key, add)


def save_words(
    store: Store,
    title: str | None = None,
    summary: str | None = None,
    before: dict | None = None,
    assistant: bool = False,
    style: str | None = None,
    former: str | None = None,
) -> dict:
    """Save the title and the summary; what is left out stays. `before`: what the writer saw, see `comment_on`.
    What an assistant writes is marked, until a person writes something else. `style`: "plain", or "paper" for the
    way that journals write counts, ranges and p-values. `former`: "show" to list the numbers from before an update in
    the file, or "hide"."""
    if former not in (None, "show", "hide"):
        raise PipelineError("former must be show or hide.", "usage")
    if style is not None and style not in captions.STYLES:
        raise PipelineError(f"style must be one of: {', '.join(captions.STYLES)}.", "usage")
    new = {k: v for k, v in (("title", title), ("summary", summary)) if v is not None}
    with file_lock(store.path / ".findings.lock"):
        stored = words(store)
        marked = set(stored.get("by_assistant", []))
        for name, text in new.items():
            if text != stored.get(name, ""):
                _check_unchanged(f"The {name}", stored.get(name, ""), (before or {}).get(name))
                marked = marked | {name} if assistant and text else marked - {name}
        stored = {k: v for k, v in stored.items() if k != "by_assistant"} | new
        if style is not None:
            stored["style"] = style
        if former is not None:
            stored["former"] = former
        if marked:
            stored["by_assistant"] = sorted(marked)
        if summary is not None:
            stored["summary_at"] = _moment()
        write_words(store, stored)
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
    "compare_shares": "compare_shares",
    "compare_ab": "compare_ab",
    "compare_steps": "compare_steps",
    "check_agreement": "check_agreement",
    "survey_estimates": "survey_estimates",
    "time_trend": "time_trend",
    "relate_columns": "relate_columns",
    "regression": "regression",
    "survival_curves": "survival_curves",
    "survival_factors": "survival_factors",
    "survival_table": "survival_table",
    "compare_runs": "compare",
    "importance": "importance",
    "find_groups": "show_run",
    "summary": "summary",
    "try_row": "try_row",
    "find_weak_spots": "weak_spots",
    "would_more_rows_help": "more_rows",
    "model_curves": "model_curves",
    "check_answer_rules": "check_answer_rules",
    "score_by_group": "slices",
    "largest_errors": "largest_errors",
    "origin_of_predictions": "lineage",
    "compare_versions": "compare_versions",
}
_PARTS = ("hour", "day", "weekday", "week", "month", "quarter", "year")
# Pictures that the report page draws from the answer, when somebody opens it.
PICTURES = {"chart": "chart", "forecast": "forecast_view"}


def relate(store: Store, table: str, first: str, second: str, **options: Any) -> dict:
    """How two columns go together: numbers are correlated, labels are counted."""
    from .actions import run_action

    options = {k: v for k, v in options.items() if v is not None}
    types = data.table_types(store, table)
    numbers = all(types.get(c) in data.core.NUMERIC_TYPES for c in (first, second))
    numbers = numbers and not codes.only_labels(store, table, [first, second])
    for option in ("exact", "within") if numbers else ("method", "factors"):
        if options.pop(option, None) and option != "method":
            kind = "two numbers" if option == "factors" else "labels"
            raise PipelineError(f"{option} is for {kind}, and these columns are something else.", "usage")
    action = "relate_numbers" if numbers else "relate_categories"
    return run_action(store, action, {"table": table, "first": first, "second": second, **options})


def finding_of(store: Store, tool: str, arguments: dict) -> dict:
    """Work a result out again, in the form the report shows. `request` says what was asked."""
    from .actions import run_action

    if tool not in (*REPORTED, *PICTURES):
        raise PipelineError(f"The report can take: {', '.join([*REPORTED, *PICTURES])}. Not '{tool}'.")
    arguments = {k: v for k, v in arguments.items() if v is not None}
    if tool in PICTURES:
        from .advice import near

        make = _chart if tool == "chart" else _forecast
        inputs = [name for name in inspect.signature(make).parameters if name != "store"]
        if unknown := [k for k in arguments if k not in inputs]:
            raise PipelineError(
                f"{tool} has no input {listed(unknown)}.{near(unknown, inputs)} Inputs: {', '.join(inputs)}.",
                "usage",
            )
        if tool == "forecast" and "table" not in arguments:
            raise PipelineError("A forecast needs a table with the history, and a run or a model.", "usage")
        return make(store, **arguments)
    if tool == "summary":
        from .summary import summary

        if not {"run"} <= set(arguments) <= {"run", "parts"}:
            raise PipelineError("summary needs a run, and can take parts.", "usage")
        found = summary(store, arguments["run"], arguments.get("parts"))
        return {**found, "request": found.get("request") or {"action": tool, "params": arguments}}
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
    return finding_from(tool, arguments, result)


def finding_from(tool: str, arguments: dict, result: dict) -> dict:
    """An answer about a table in the form the report shows."""
    request = {"action": tool, "params": arguments}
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
        "answer": figures.main_of(result) if tool not in ("query", "summarize", "describe_groups") else None,
        "request": request,
    }
    if tool == "describe_groups":
        out |= {"columns": result["columns"], "rows": result["rows"]}
    if tool in ("query", "summarize"):
        out |= _numbers(result["columns"], result["rows"], result.get("measure"))
    return {k: v for k, v in out.items() if v not in (None, [], {})}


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
        held = f", with {asked['baseline']} held equal" if asked.get("baseline") else ""
        return f"{asked['value']} by {asked['group']}{held}{of}"
    if tool == "compare_ab":
        return f"{asked['outcome']} by {asked['version']}{of}"
    if tool == "compare_steps":
        return f"{asked['outcome']} from step to step of {asked['steps']}{of}"
    if tool == "check_agreement":
        return f"Agreement of {listed(asked['columns'])}{of}"
    if tool == "time_trend":
        return f"Trend of {asked['value']}{of}"
    if tool == "survey_estimates":
        split = f" by {asked['by']}" if asked.get("by") else ""
        split = f" explained by {listed(asked['factors'])}" if asked.get("factors") else split
        return f"{asked['outcome']}{split}{of}, with weights"
    if tool == "compare_shares":
        return f"Share of {asked['outcome']}" + (f" by {asked['moment']}" if asked.get("moment") else "") + of
    if tool == "relate_columns":
        inside = f", inside each {asked['within']}" if asked.get("within") else ""
        return f"{asked['first']} and {asked['second']}{inside}{of}"
    if tool == "regression":
        return f"{asked['outcome']} explained by {listed(asked['factors'])}{of}"
    if tool == "survival_curves":
        by = f" by {asked['group']}" if asked.get("group") else ""
        return f"Time until {asked['event']}{by}{of}"
    if tool == "survival_table":
        return f"Time until {asked['event']} by {asked['group']}{of}"
    if tool == "survival_factors":
        return f"Time until {asked['event']}, explained by {listed(asked['factors'])}{of}"
    if tool == "compare_runs":
        return f"Scores of the runs {listed([str(r) for r in asked['runs']])}"
    if tool in ("importance", "find_groups"):
        return (
            f"What run {found['run']} relies on" if tool == "importance" else f"Groups of run {found['run']}"
        )
    return f"{tool[0].upper()}{tool[1:].replace('_', ' ')}{of if asked.get('table') else ''}"


def _chart(
    store: Store,
    table: str | None = None,
    across: str | None = None,
    up: str | None = None,
    colour: str | None = None,
    summary: str | None = None,
    kind: str | None = None,
    also: str | None = None,
    panels: str | None = None,
    options: dict | None = None,
    notes: list | None = None,
    where: str | None = None,
    saved: str | None = None,
) -> dict:
    """A chart, or a saved one. Its numbers are there at once, and the page makes the picture."""
    from .actions import run_action
    from .chartmaker import open_chart

    asked: dict = {
        "across": across,
        "up": up,
        "colour": colour,
        "summary": summary,
        "kind": kind,
        "also": also,
    }
    asked |= {"panels": panels, "options": options, "notes": notes, "where": where}
    if saved:
        if table or any(v is not None for v in asked.values()):
            raise PipelineError(
                "A saved chart has its own settings, so give no others beside saved.", "usage"
            )
        found = open_chart(store, saved)
        asked = {k: v for k, v in found["settings"].items() if k != "rules"}
    else:
        if not table:
            raise PipelineError("Name a table, or a saved chart.", "usage")
        found = run_action(store, "chart", {"table": table, **asked})
    result, settings = found["result"], found["settings"]
    scope = result.get("scope")
    out = {
        "title": saved or _chart_title(found),
        "table": found["table"],
        "text": result.get("sentence") or "",
        "scope": scope["note"] if isinstance(scope, dict) else None,
        "notes": [result["doubt"]] if result.get("doubt") else [],
        "chart": settings,
        "drawing": found,
        "request": {
            "action": "chart",
            "params": {"table": found["table"], **{k: v for k, v in asked.items() if v is not None}},
        },
    }
    if "measure" in result and result.get("rows") and isinstance(result["columns"][0], str):
        out |= _numbers(result["columns"], result["rows"])
        out.pop("draw", None)
    return {k: v for k, v in out.items() if v not in (None, [])}


def _chart_title(found: dict) -> str:
    settings, result = found["settings"], found["result"]
    names = [_part_words(c) for c in (settings.get("across"), settings.get("colour")) if c]
    if "measure" in result:
        asked = {
            "how": settings.get("summary") or "rows",
            "value": settings.get("up"),
            "table": found["table"],
        }
        return title_of("summarize", {**asked, "by": names}, {})
    up = settings.get("up")
    return f"{up + ' by ' if up else ''}{listed(names) or found['title']} in {found['table']}"


def _part_words(column: str) -> str:
    """A part of a date in words: "month of signup"."""
    name, _, part = column.rpartition(":")
    return f"{part} of {name}" if name and part in _PARTS else column


def _forecast(
    store: Store,
    table: str,
    run: str | int | None = None,
    model: str | None = None,
    series: str | None = None,
    plan: dict | None = None,
) -> dict:
    """The periods after the end of a table, as the Deploy page keeps them."""
    from .forecasting import forecast_view, real_time

    asked = {"source": table, "run": run, "model": model, "series": series, "plan": plan}
    found = forecast_view(store, table, run=run, model=model, series=series, plan=plan)
    rows = [{**r, **({"other": o} if plan else {})} for r, o in _beside(found)]
    heads = {
        "time": "Period",
        "predicted": "Forecast",
        "low": "Low",
        "high": "High",
        "other": "With the other plan",
    }
    whose = f", {found['series']}" if found["names"] else ""
    of = training.get_run(store, run) if run is not None else None  # what was found out about it goes along
    return {
        "title": f"Forecast of {found['target']}{whose}",
        "table": table,
        "text": f"The next {real_time(len(rows), found['every'])}.",
        "notes": list(dict.fromkeys([*((of or {}).get("notes") or []), *found["notes"]])),
        "method": f"Forecast by run {of['id']}" if of else f"Forecast by {model}",
        "columns": [{"key": k, "label": v, "num": k != "time"} for k, v in heads.items() if k in rows[0]],
        "rows": rows,
        "drawing": found,
        "request": {"action": "forecast_view", "params": {k: v for k, v in asked.items() if v is not None}},
    }


def _beside(found: dict) -> list[tuple[dict, Any]]:
    """Each period of a forecast with what another plan says of it."""
    rows = found["forecast"]
    return list(zip(rows, found.get("other") or [None] * len(rows), strict=True))


def _bars(label: str, value: str, what: str) -> dict:
    """What the browser should draw: a bar per row, because nothing else here can draw."""
    return {"label": label, "value": value, "note": f"The bars show {what}."}


def _numbers(names: list[str], rows: list[dict], measure: str | None = None) -> dict:
    """The columns and rows of a result, and what a drawing of it would show: one bar per label, for `measure` or else
    the last number."""
    rows = rows[:KEPT]
    number = {
        n: all(isinstance(r[n], int | float | None) and not isinstance(r[n], bool) for r in rows)
        and any(r[n] is not None for r in rows)
        for n in names
    }
    out: dict = {"columns": [{"key": n, "label": n, "num": number[n]} for n in names], "rows": rows}
    label = next((n for n in names if not number[n]), None)
    values = [n for n in names if number[n] and not data.names_rows(n)]
    if label and values and 2 <= len(rows) <= DRAWN and len({str(r[label]) for r in rows}) == len(rows):
        value = measure if measure in values else values[-1]
        out["draw"] = _bars(label, value, f"{value} for each {label}")
    return out


def _scores(store: Store, result: dict) -> dict:
    """Runs side by side. The words for the difference are those of `compare`."""
    runs = [training.get_run(store, r["run"]) for r in result["runs"]]
    rows, lines = [], []
    for row, run in zip(result["runs"], runs, strict=True):
        score = row["score"] or {}
        simple = (run.get("baseline") or {}).get(result["metric"])
        rows.append(
            {"run": f"{row['run']}, {row['label']}", "mean": score.get("mean"), "sd": score.get("sd")}
            | {"expected": row.get("expected")}
            | {"simple": simple.get("mean") if isinstance(simple, dict) else simple}
        )
        if "difference" in row:
            clear = "clear" if row.get("clear") else "within noise"
            clear += ", and too small to matter" if row.get("small") else ""
            lines.append(f"Run {row['run']} against run {result['reference']}: the difference is {clear}.")
    name = scores.name_of(result["metric"])
    columns = [
        {"key": "run", "label": "Run", "num": False},
        {"key": "mean", "label": name, "num": True},
        {"key": "sd", "label": "Spread between folds", "num": True},
        {"key": "expected", "label": "Without the luck of the best trial", "num": True},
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
        "notes": run["notes"] + not_in_data.sentences(run.get("expected")),
        "method": run["label"],
        "columns": [{"key": k, "label": v, "num": k != "feature"} for k, v in names.items()],
        "rows": [{k: f[k] for k in names} for f in found["features"]],
        "draw": _bars("feature", "shuffled", "how much worse the score gets when a column is shuffled"),
    }


_ADD_UP = {  # the scale on which the parts of a model add up
    "log-odds": "log-odds",
    "score": "score of the class",
    "log": "logarithm of the target",
    "both_sides": "rescaled target",
    "share": "log-odds",
}


def _curves(store: Store, run: str | int, outcome: str | None = None) -> dict:
    """A model with one curve per column in a table: how far each moves the answer, and between which values."""
    from .insight import curves

    of, found = training.get_run(store, run), curves(store, run, outcome=outcome)
    unit = _ADD_UP.get(found["scale"], of["spec"]["target"])

    def place(point: dict) -> str:
        value = point.get("label", point["value"])
        return num(value) if isinstance(value, float) else str(value)

    rows, silent = [], []
    for one in found["curves"]:
        if not one["points"] or not one["size"]:
            silent.append(one["column"])
            continue
        low, high = (f(one["points"], key=lambda p: p["adds"]) for f in (min, max))
        rows.append(
            {
                "column": one["column"],
                "size": one["size"],
                "lowest_at": place(low),
                "lowest": low["adds"],
                "highest_at": place(high),
                "highest": high["adds"],
            }
        )
    rows += [{"column": " and ".join(p["columns"]), "size": p["size"]} for p in found["pairs"]]
    heads = {
        "column": "Column",
        "size": "Moves the answer by",
        "lowest_at": "Lowest at",
        "lowest": "Adds there",
        "highest_at": "Highest at",
        "highest": "Adds there",
    }
    texts = ("column", "lowest_at", "highest_at")
    whose = f" for {found['outcome']}" if found["outcome"] is not None else ""
    return {
        "title": f"The curve of each column, run {of['id']}",
        "table": of["table"],
        "run": of["id"],
        "text": f"This is the whole model. Every answer{whose} starts at {num(found['start'])} ({unit}), and each column adds "
        "what its curve says for the value of the row. The curves say how the model answers, not what would happen if "
        "somebody changed a value.",
        "notes": [f"No curve is shown for {listed(silent)}."] if silent else [],
        "method": of["label"],
        "columns": [{"key": k, "label": v, "num": k not in texts} for k, v in heads.items()],
        "rows": rows,
        "draw": _bars("column", "size", f"how far a column moves the answer on average ({unit})"),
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
    "would_more_rows_help": more_rows.finding,
    "model_curves": _curves,
    "check_answer_rules": answer_rules.finding,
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
    weighed = run["spec"].get("weight")
    return {
        "table": run["table"],
        "run": run["id"],
        "text": groups_words(run),
        "scope": run["scope"],
        "method": run["label"],
        "notes": run["notes"] + not_in_data.sentences(run.get("expected")),
        "columns": [
            {"key": "group", "label": "Group", "num": False},
            {"key": "rows", "label": "Rows", "num": True},
            {"key": "share", "label": f"Share {'by weight' if weighed else 'of rows'} (%)", "num": True},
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
