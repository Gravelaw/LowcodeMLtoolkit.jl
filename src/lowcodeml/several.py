"""Several reports in one project, which share their results, and a report as the pattern for another project.

The first report is what `report.json` always was. Others stand beside it under `others`, each with its own words and
choices and the list of its entries (`items`). A result is stored once, so an update shows in every report.
"""

from __future__ import annotations

import re
import uuid
from typing import Any

from . import blocks, report
from .portable import PipelineError
from .project import Store, file_lock, now, write_json

MOST = 50
LONGEST_NAME = 120


def _title(store: Store, words: dict) -> str:
    return (words.get("title") or "").strip() or f"{store.path.name}: findings"


def reports(store: Store) -> list[dict]:
    """Every report of the project, the first one first."""
    book, pool = report.book(store), report.pool(store)
    now_open = report.open_one(book)
    out = []
    for name in ["", *book.get("others", {})]:
        words = report.words_of(book, name)
        items = report.items_of(pool, words)
        out.append(
            {
                "id": name or "first",
                "title": _title(store, words),
                "results": len(blocks.results(items)),
                "open": name == now_open,
                "made": words.get("made_on"),
            }
        )
    return out


def which(store: Store, name: str) -> str:
    """The id of a report, from its id, its title or its number in the list."""
    known = reports(store)
    for place, one in enumerate(known, 1):
        if name in (one["id"], one["title"], str(place)):
            return "" if one["id"] == "first" else one["id"]
    titles = "; ".join(one["title"] for one in known)
    raise PipelineError(f"There is no report “{name}”. This project has: {titles}.", "not_found")


def open_report(store: Store, name: str) -> list[dict]:
    """Work on this report from now on: what is kept goes into it."""
    key = which(store, name)
    with file_lock(store.path / ".findings.lock"):
        write_json(store.path / "report.json", {**report.book(store), "open": key})
    return reports(store)


def copy(store: Store, title: str, *, results: bool = True, of: str | None = None) -> dict:
    """A new report in this project, with the entries of the open one or `of` another, or empty. It is opened."""
    title = " ".join(title.split())
    if not title or len(title) > LONGEST_NAME:
        raise PipelineError(f"Give the report a title of at most {LONGEST_NAME} letters.", "usage")
    source = which(store, of) if of is not None else None
    with file_lock(store.path / ".findings.lock"):
        book, pool = report.book(store), report.pool(store)
        if any(title.lower() == one["title"].lower() for one in reports(store)):
            raise PipelineError(f"There is a report “{title}” already. Choose another title.", "exists")
        others = book.setdefault("others", {})
        if len(others) >= MOST:
            raise PipelineError(f"A project can have {MOST} reports. Remove one first.", "usage")
        words = report.words_of(book, report.open_one(book) if source is None else source)
        items = [e["id"] for e in report.items_of(pool, words)] if results else []
        if results and any(e["id"] in items and blocks.is_block(e) for e in pool):
            # Texts are changed for each reader, so the copy has its own.
            own = {e["id"]: uuid.uuid4().hex for e in pool if e["id"] in items and blocks.is_block(e)}
            pool += [{**e, "id": own[e["id"]]} for e in pool if e["id"] in own]
            items = [own.get(i, i) for i in items]
            write_json(store.path / report.FILE, pool)
        if "items" not in book:  # from now on the first one says what it has, too
            book["items"] = [
                e["id"] for e in report.pool(store) if e["id"] not in items or not blocks.is_block(e)
            ]
        kept = {
            k: v
            for k, v in words.items()
            if k in ("style", "methods", "former", *(("holds",) if results else ()))
        }
        key = uuid.uuid4().hex[:8]
        others[key] = {**kept, "title": title, "items": items, "made_on": now()}
        book["open"] = key
        write_json(store.path / "report.json", book)
    store.audit("report copied" if results else "report made", title=title)
    return {"id": key, "title": title, "reports": reports(store)}


def with_new(store: Store, key: str, fresh: dict[str, dict]) -> dict[str, str]:
    """Put new results into one report in the place of those that it shares with others, which keep the old ones. The
    numbers in its texts follow the new ones. Returns the new id of each."""
    ids = {old: uuid.uuid4().hex for old in fresh}
    with file_lock(store.path / ".findings.lock"):
        book, pool = report.book(store), report.pool(store)
        words = book["others"][key]
        words["items"] = [ids.get(i, i) for i in words["items"]]
        for entry in pool:
            if entry["id"] in words["items"] and entry.get("numbers"):
                entry["numbers"] = {
                    label: {**one, "of": ids.get(one["of"], one["of"])}
                    for label, one in entry["numbers"].items()
                }
        pool += [{**finding, "id": ids[old]} for old, finding in fresh.items()]
        write_json(store.path / report.FILE, pool)
        write_json(store.path / "report.json", book)
    return ids


def free_title(store: Store, wanted: str) -> str:
    """This title, or with a number behind it when a report has it already."""
    wanted, number = wanted[: LONGEST_NAME - 5], 2
    taken = {one["title"].lower() for one in reports(store)}
    title = wanted
    while title.lower() in taken:
        title, number = f"{wanted} {number}", number + 1
    return title


def delete(store: Store, name: str) -> list[dict]:
    """Remove a report. Results that no other report has go with it. The first one is emptied instead by removing its
    results, because the project always has a report."""
    key = which(store, name)
    if not key:
        raise PipelineError("The first report stays. Remove its results one by one, or copy it.", "usage")
    with file_lock(store.path / ".findings.lock"):
        book, pool = report.book(store), report.pool(store)
        gone = book["others"].pop(key)
        used = set().union(*(report.words_of(book, n).get("items", []) for n in ["", *book["others"]]))
        if book.get("open") == key:
            book["open"] = ""
        write_json(store.path / report.FILE, [e for e in pool if e["id"] in used])
        write_json(store.path / "report.json", book)
    store.audit("report removed", title=gone.get("title"))
    return reports(store)


# ---- the pattern for another project


def template(store: Store) -> dict:
    """Title, headings, texts and questions of the report, for another project. It holds no number and no row: numbers
    in texts become gaps, and values that somebody typed into a filter or a formula go along only as the question."""
    entries: list[dict] = []
    left: list[str] = []
    kept = report.entries(store)
    places = {f["id"]: i for i, f in enumerate(blocks.results(kept), 1)}
    asked = [e["id"] for e in kept if not blocks.is_block(e) and _asks_a_table(e)]
    order = {key: i for i, key in enumerate(asked, 1)}
    for entry in kept:
        if blocks.is_block(entry):
            text = _without_numbers(entry, order) if entry["block"] == "text" else entry["text"]
            entries.append(
                {"block": entry["block"], "text": text} | {k: entry[k] for k in ("level",) if k in entry}
            )
        elif entry["id"] in order:
            asks = {k: v for k, v in entry["request"].items() if k in ("action", "params")}
            pictures = ("draw" not in entry and entry.get("image")) or entry.get("more")
            entries.append(
                {"title": entry.get("title") or "Result", "asks": asks}
                | ({"pictures": True} if pictures else {})
                | ({"chart": _chart(entry["chart"])} if entry.get("chart") else {})
            )
        else:
            left.append(f"{places[entry['id']]}. {entry.get('title') or 'Result'}")
    words = report.words(store)
    out: dict[str, Any] = {
        "title": (words.get("title") or "").strip() or "Findings",
        "style": words.get("style", "plain"),
        "entries": entries,
    }
    return out | ({"left_out": left} if left else {})


def _chart(chart: Any) -> dict:
    """What a picture shows, in the names of its columns."""
    kept = {k: chart.get(k) for k in ("kind", "across", "up", "colour", "summary", "columns")}
    return {k: v for k, v in kept.items() if isinstance(v, str | list)}


def _asks_a_table(entry: dict) -> bool:
    from .renewal import repeatable

    asked = entry.get("request") or {}
    return not entry.get("run") and bool(asked) and repeatable(asked["action"])


def _without_numbers(entry: dict, order: dict[str, int]) -> str:
    """The numbers of results stay as names, since the same question gives them again. Digits that somebody typed are
    about the first project, so they become a gap."""

    def name(match: re.Match) -> str:
        one = (entry.get("numbers") or {}).get(match[1].strip())
        return f"\0{order[one['of']]}: {one['name']}\1" if one and one["of"] in order else "…"

    text = blocks.BRACES.sub(name, entry["text"])
    links: list[str] = []
    text = re.sub(r"\]\([^()\s]+\)", lambda m: (links.append(m[0]), "\2")[1], text)
    parts = re.split("(\0[^\1]*\1)", text)
    parts = [p if p.startswith("\0") else re.sub(r"(?<![\w])\d[\d.,]*%?(?!\w)", "…", p) for p in parts]
    text = "".join(parts).replace("\0", "{").replace("\1", "}")
    for link in links:
        text = text.replace("\2", link, 1)
    return text


def tables_of(pattern: dict) -> list[str]:
    """The names of the tables that the questions of a pattern are about."""
    found = []
    for entry in pattern["entries"]:
        params = (entry.get("asks") or {}).get("params") or {}
        if table := params.get("table"):
            found.append(table)
    return list(dict.fromkeys(found))


def in_words(pattern: dict) -> list[str]:
    """What a pattern holds, one line for each entry."""
    said = {"heading": "Heading: ", "text": "Text: "}
    return [said[e["block"]] + e["text"] if "block" in e else e["title"] for e in pattern["entries"]]


# Settings of a question that name a column or a way to count. Everything else in it was typed or picked from the rows,
# also what a later version of the app may ask.
_COLUMNS = {
    *("table", "across", "up", "colour", "columns", "panels", "also", "value", "group", "pair", "outcome"),
    *("patient", "arm", "visit_column", "baseline", "factors", "segments", "first", "second", "by", "time"),
    *("event", "within", "entry", "ended_by", "adjust", "cluster", "features"),
}
_WAYS = {
    *("kind", "summary", "method", "metric", "figures", "difference", "p_values", "one_row", "how", "limit"),
    *(
        "chart",
        "scale",
        "permutation",
        "smooth",
        "loose",
        "family",
        "prep",
        "learn_weight",
        "seed",
        "threads",
    ),
}


def typed_values(pattern: dict) -> list[dict]:
    """What the questions of a pattern hold that may come from a table: words of filters, groups that were picked, days
    and limits."""
    from .library import in_formula

    out = []
    for entry in pattern["entries"]:
        if "asks" not in entry:
            continue
        found: list = []
        for key, value in entry["asks"]["params"].items():
            # `visit` is a column for the test over several visits, and one visit for an overview.
            column = key == "visit" and entry["asks"]["action"] == "compare_visits"
            if key in _COLUMNS or key in _WAYS or column:
                continue
            found += in_formula(value) if key == "where" and value else _leaves(value)
        if found:
            out.append({"where": entry["title"], "values": list(dict.fromkeys(found))})
    return out


def _leaves(node: Any) -> list:
    if isinstance(node, dict):
        return [leaf for value in node.values() for leaf in _leaves(value)]
    if isinstance(node, list):
        return [leaf for value in node for leaf in _leaves(value)]
    return [] if node is None or isinstance(node, bool) or node == "" else [node]


def from_saved(store: Store, name: str, tables: dict[str, str] | None = None, progress=None) -> dict:
    """A new report from a pattern that is kept for all projects. The report remembers which one, and its version."""
    from . import library

    found = library.get("report", name)
    made = from_template(store, found, tables, progress)
    with file_lock(store.path / ".findings.lock"):
        book = report.book(store)
        book["others"][made["id"]]["saved"] = library.stamp(found)
        write_json(store.path / "report.json", book)
    return {**made, "from": library.stamp(found)}


def from_template(store: Store, pattern: dict, tables: dict[str, str] | None = None, progress=None) -> dict:
    """A new report from a pattern: every question is asked again of the tables of this project. `tables` says which
    table takes the place of which, where the names differ. A question that does not fit here is named and left out."""
    from . import renewal

    pattern = check_template(pattern)
    known, names = set(store.manifest()["tables"]), {**{t: t for t in tables_of(pattern)}, **(tables or {})}
    if missing := [t for t in tables_of(pattern) if names[t] not in known]:
        raise PipelineError(
            f"This project has no table {', '.join(missing)}. Say which table takes its place. There "
            f"{'is' if len(known) == 1 else 'are'}: {', '.join(sorted(known)) or 'none yet'}.",
            "tables",
            [{"missing": missing}],
        )
    made = copy(store, free_title(store, pattern["title"]), results=False)
    if pattern.get("style"):
        report.save_words(store, style=pattern["style"])
    failed, count, ids = [], 0, {}
    texts: list[tuple[str, dict]] = []
    for entry in pattern["entries"]:
        if "block" in entry:
            done = report.write_block(
                store,
                entry["block"],
                re.sub(r"\{[^{}\n]+\}", "…", entry["text"]),
                level=entry.get("level", 1),
                strict=False,
            )
            texts.append((done["id"], entry))
            continue
        count += 1
        asked = entry["asks"]
        params = {**asked["params"]}
        if "table" in params:
            params["table"] = names[params["table"]]
        if progress:
            progress(f"Question {count}: {entry['title']}", None)
        try:
            shows = {"image": True} if entry.get("pictures") else {}
            shows |= {"chart": entry["chart"]} if "chart" in entry else {}
            question = {"title": entry["title"], "request": {"action": asked["action"], "params": params}}
            found = renewal.ask(store, question | shows)
            key = uuid.uuid4().hex
            report.keep_finding(store, key, found)
            ids[count] = key
        except PipelineError as error:
            failed.append({"title": entry["title"], "why": str(error)})
    places = {f["id"]: i for i, f in enumerate(report.findings(store), 1)}
    for key, entry in texts:
        if entry["block"] != "text" or "{" not in entry["text"]:
            continue

        def place(match: re.Match) -> str:
            at = blocks.AT.match(match[1])
            now_at = places.get(ids.get(int(at[1]), "")) if at else None
            return f"{{{now_at}: {at[2]}}}" if now_at else "…"

        text = blocks.BRACES.sub(place, entry["text"])
        report.write_block(store, "text", text, key=key, strict=False)
    return {**made, "asked": count, "kept": len(ids), "left_out": failed, "reports": reports(store)}


def check_template(pattern: dict) -> dict:
    """The pattern without anything that does not belong into one."""
    from .renewal import repeatable

    if (
        not isinstance(pattern, dict)
        or not isinstance(pattern.get("entries"), list)
        or not pattern.get("title")
    ):
        raise PipelineError("This is not a saved report.", "usage")
    entries = []
    for entry in pattern["entries"]:
        if not isinstance(entry, dict):
            raise PipelineError("This is not a saved report.", "usage")
        if entry.get("block"):
            text = blocks.check(entry["block"], str(entry.get("text", "")), entry.get("level", 1))
            entries.append(
                {"block": entry["block"], "text": text} | {k: entry[k] for k in ("level",) if k in entry}
            )
        else:
            asks = entry.get("asks") or {}
            if not isinstance(asks.get("action"), str) or not isinstance(asks.get("params"), dict):
                raise PipelineError("A result of this saved report does not say what to ask.", "usage")
            if not repeatable(asks["action"]):
                raise PipelineError("This saved report asks something that this app cannot ask.", "usage")
            title = str(entry.get("title") or "Result")[:300]
            one: dict[str, Any] = {
                "title": title,
                "asks": {"action": asks["action"], "params": asks["params"]},
            }
            one |= {"pictures": True} if entry.get("pictures") is True else {}
            one |= {"chart": _chart(entry["chart"])} if isinstance(entry.get("chart"), dict) else {}
            entries.append(one)
    style = pattern.get("style", "plain")
    return {"title": str(pattern["title"])[:LONGEST_NAME], "style": style, "entries": entries}
