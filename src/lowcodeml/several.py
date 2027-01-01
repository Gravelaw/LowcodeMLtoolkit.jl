"""Several reports in one project, which share their results, and a report as the pattern for another project.

The first report is what `report.json` always was. Others stand beside it under `others`, each with its own words and
choices and the list of its entries (`items`). A result is stored once, so an update shows in every report.
"""

from __future__ import annotations

import logging
import re
import uuid
from typing import Any

import polars as pl

from . import blocks, captions, figures, report, sql
from .portable import PipelineError
from .project import Store, file_lock, now, write_json
from .words import listed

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


def template(store: Store, texts: str | list[str] | None = None) -> dict:
    """Headings, texts and questions of the report, for another project. It holds no number of a result and no row:
    digits in a text become gaps, and values that somebody typed into a filter go along only as the question.

    What somebody wrote can name people or places of this project. So `written` lists every title and text, and one that
    holds a number or a label of a table stays behind, unless `texts` asks for it by its key, or for "all"."""
    labels = _labels(store)
    written: list[dict] = []

    def takes(key: str, where: str, text: str, typed: str | None = None) -> bool:
        plain = not (re.search(r"\d", typed or text) or _names_a_label(text, labels))
        chosen = plain if texts is None else texts == "all" or key in texts
        written.append({"key": key, "where": where, "text": text, "goes": chosen})
        return chosen

    entries: list[dict] = []
    left: list[str] = []
    kept = report.entries(store)
    places = {f["id"]: i for i, f in enumerate(blocks.results(kept), 1)}
    asked = [e["id"] for e in kept if not blocks.is_block(e) and _asks_a_table(e)]
    order = {key: i for i, key in enumerate(asked, 1)}
    for place, entry in enumerate(kept, 1):
        if blocks.is_block(entry):
            text = _without_numbers(entry, order) if entry["block"] == "text" else entry["text"]
            typed = re.sub(r"\]\([^()\s]+\)", "]", blocks.BRACES.sub("", entry["text"]))
            if not takes(f"entry {place}", entry["block"].capitalize(), text, typed):
                continue
            entries.append(
                {"block": entry["block"], "text": text} | {k: entry[k] for k in ("level",) if k in entry}
            )
        elif entry["id"] in order:
            asks = {k: v for k, v in entry["request"].items() if k in ("action", "params")}
            pictures = ("draw" not in entry and entry.get("image")) or entry.get("more")
            why = _reads_others(asks)
            if why:
                left.append(f"{places[entry['id']]}. {entry.get('title') or 'Result'}")
                order.pop(entry["id"])
                order.update({k: i for i, k in enumerate(order, 1)})
                continue
            title = entry.get("title") or "Result"
            entries.append(
                {
                    "title": title if takes(f"entry {place}", "Title of a result", title) else "Result",
                    "asks": asks,
                }
                | ({"pictures": True} if pictures else {})
                | ({"chart": _chart(entry["chart"])} if entry.get("chart") else {})
            )
        else:
            left.append(f"{places[entry['id']]}. {entry.get('title') or 'Result'}")
    words = report.words(store)
    title = (words.get("title") or "").strip()
    out: dict[str, Any] = {
        "title": title if title and takes("title", "Title of the report", title) else "Findings",
        "style": words.get("style", "plain"),
        "entries": entries,
    }
    return out | {"written": written} | ({"left_out": left} if left else {})


def _labels(store: Store) -> set[str]:
    """The labels that the tables of the report hold, in small letters."""
    from . import data

    out: set[str] = set()
    tables = store.manifest()["tables"]
    for table in {e.get("table") for e in report.findings(store)} & tables.keys():
        lf, _ = data.scoped_scan(store, table)
        for column, kind in lf.collect_schema().items():
            if kind == pl.String or isinstance(kind, pl.Categorical | pl.Enum):
                values = lf.select(pl.col(column).cast(pl.String).unique()).head(100_000)
                found = values.collect(engine="streaming")[column].drop_nulls()
                out.update(v.strip().lower() for v in found if len(v.strip()) > 2)
    return out


def _names_a_label(text: str, labels: set[str]) -> bool:
    """Whether a text says a label of a table, also as part of the name of a number, as in {west, mean of pay}."""
    if any("," in name for name in blocks.BRACES.findall(text)):
        return True
    words = re.findall(r"[^\W_]+(?:[-'’][^\W_]+)*", text.lower())
    longest = min(max((len(x.split()) for x in labels), default=1), 5)
    return any(
        " ".join(words[i : i + n]) in labels for n in range(1, longest + 1) for i in range(len(words) - n + 1)
    )


def _reads_others(asks: dict) -> bool:
    """Whether a question is SQL that reads something else than one table. Its text names tables, so nobody can put
    others in their place."""
    query = asks["params"].get("sql")
    return isinstance(query, str) and len(_read_by(query)) != 1


def _read_by(query: str) -> set[str]:
    """The names of the tables in a query."""
    found: set[str] = set()

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            if node.get("type") == "BASE_TABLE":
                found.add(str(node.get("table_name")))
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(sql.syntax(query))
    return found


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
    parts = [p if p.startswith("\0") else re.sub(r"(?<![^\W\d_])\d[\d.,]*%?", "…", p) for p in parts]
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
        elif isinstance(params.get("sql"), str):
            found += _read_by(params["sql"])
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
            if key == "options" and isinstance(value, dict) and isinstance(value.get("legend"), dict):
                looks = value["legend"]  # the groups and their names, without the colours
                value = value | {"legend": [*looks, *(look.get("name") for look in looks.values())]}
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
            if "sql" in params and any(names.get(t) != t for t in _read_by(params["sql"])):
                raise PipelineError(
                    "Its SQL names the table of the other project. Write the query again with the table here.",
                    "sql",
                )
            found = renewal.ask(store, question | shows)
            key = uuid.uuid4().hex
            report.keep_finding(store, key, found)
            ids[count] = key
        except PipelineError as error:
            failed.append({"title": entry["title"], "why": _missing(store, params) or str(error)})
        except Exception as error:  # settings from a file that somebody changed can stop a tool anywhere
            logging.getLogger(__name__).warning("A question of a pattern failed: %r", error)
            failed.append({"title": entry["title"], "why": "Its settings do not work here."})
    places = {f["id"]: i for i, f in enumerate(report.findings(store), 1)}
    names_of = {f["id"]: {n["name"] for n in figures.of_result(f)} for f in report.findings(store)}
    for key, entry in texts:
        if entry["block"] != "text" or "{" not in entry["text"]:
            continue

        def place(match: re.Match) -> str:
            at = blocks.AT.match(match[1])
            now_at = places.get(ids.get(int(at[1]), "")) if at else None
            named = now_at and at[2].strip() in names_of.get(ids[int(at[1])], ())
            return f"{{{now_at}: {at[2]}}}" if named else "…"

        text = blocks.BRACES.sub(place, entry["text"])
        report.write_block(store, "text", text, key=key, strict=False)
    return {**made, "asked": count, "kept": len(ids), "left_out": failed, "reports": reports(store)}


def _missing(store: Store, params: dict) -> str | None:
    """The columns that a question names and the table here does not have, in words."""
    from . import data

    table = params.get("table")
    if table not in store.manifest()["tables"]:
        return None
    there = {*data.table_types(store, table), *data.derived_columns(store, table)}
    asked = [
        c for k, v in params.items() if k in _COLUMNS - {"table"} for c in (v if isinstance(v, list) else [v])
    ]
    gone = [
        c for c in asked if isinstance(c, str) and c and c not in there and c.rpartition(":")[0] not in there
    ]
    return f"{table} has no column {listed(list(dict.fromkeys(gone)))}." if gone else None


def _check_settings(params: dict) -> None:
    """A file can come from anywhere. What names a table or a way of working is one word, and a column is a name."""
    for key, value in params.items():
        plain = value is None or isinstance(value, str | int | float)
        names = isinstance(value, list) and all(isinstance(v, str) for v in value)
        if (key == "table" and not isinstance(value, str)) or (
            not plain and (key in _WAYS - {"figures"} or (key in _COLUMNS and not names))
        ):
            raise PipelineError(
                f"The setting '{key}' of a question in this saved report is damaged.", "usage"
            )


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
            _check_settings(asks["params"])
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
    if style not in captions.STYLES:
        raise PipelineError("The style of this saved report is not one that this app knows.", "usage")
    return {"title": str(pattern["title"])[:LONGEST_NAME], "style": style, "entries": entries}
