"""The report as one HTML file, the same from the browser, the command line, Python and an assistant.

It works offline and without scripts: the font, the style and the drawings are inside it. One small script shows the
values of a drawing under the pointer; without it, the browser's own notes do.
"""

from __future__ import annotations

import base64
import functools
import re
from collections.abc import Callable, Iterable
from datetime import datetime
from html import escape
from pathlib import Path
from typing import Any
from xml.etree import ElementTree

from . import __version__, blocks, captions, data, editions, holds, methods, report, units
from .portable import PipelineError
from .project import Store, write_atomic
from .words import listed, num, p_text, plural, precision

UI = Path(__file__).parent / "ui"
MOST_ROWS = 15  # a longer table is folded

STYLE = """
:root{color-scheme:light;--ink:#0f262d;--soft:#4f666d;--line:#dbe4e5;--tint:#edf2f2;--accent:#0b6a7d;--side:#0e3038;--gold:#f2b134}
*{box-sizing:border-box}
[hidden]{display:none}
body{margin:0;background:#fff;color:var(--ink);font:16px/1.6 "Hanken Grotesk",system-ui,"Segoe UI",sans-serif;font-variant-numeric:tabular-nums}
h1,h2,h3,p,ol,dl{margin:0}
h1,h2,h3{line-height:1.25;text-wrap:balance;overflow-wrap:anywhere;break-after:avoid}
h1{max-width:24ch;font-size:clamp(28px,5vw,42px);letter-spacing:-.02em;line-height:1.1}
h2{font-size:22px;letter-spacing:-.01em}
h3{font-size:16px}
.chapter{font-size:28px}
h3.chapter{font-size:24px}
h3.result{font-size:22px;letter-spacing:-.01em}
h4.result{font-size:20px;letter-spacing:-.01em}
h4,h5{margin:0;font-size:16px;line-height:1.25;text-wrap:balance;overflow-wrap:anywhere;break-after:avoid}
p{max-width:68ch;overflow-wrap:anywhere}
header{padding:44px 0 40px;background:var(--side);color:#fff}
header>div,.body{width:min(1080px,100% - 40px);margin:0 auto}
.by{display:flex;gap:10px;align-items:center;margin-bottom:28px;color:#c6d9dc;font-size:14px}
.mark{display:flex;gap:3px;align-items:flex-end;height:18px}
.mark i{width:5px;height:18px;background:var(--gold);border-radius:1px}
.mark i:first-child{height:9px}
.mark i:last-child{height:13px}
.body{display:grid;gap:0 56px;padding:40px 0 72px}
main{min-width:0}
main>*+*{margin-top:44px;padding-top:44px;border-top:1px solid var(--line)}
main>.chapter+*{margin-top:20px;padding-top:0;border-top:0}
.words>*+*{margin-top:12px}
.words :is(ul,ol){max-width:68ch;margin-bottom:0;padding-left:24px}
.gap{color:#704700}
.lead{font-size:20px;line-height:1.5;white-space:pre-line}
nav{margin-bottom:40px;font-size:14px;line-height:1.4}
nav h2{margin-bottom:8px;font-size:14px;letter-spacing:0}
nav ol{padding:0;list-style:none}
nav .in-2{padding-left:14px}
nav .in-3{padding-left:28px}
nav a{display:block;padding:5px 0;color:var(--soft);text-decoration:none;overflow-wrap:anywhere}
a:hover{color:var(--accent);text-decoration:underline}
a:focus-visible,summary:focus-visible,.wide:focus-visible{outline:2px solid var(--accent);outline-offset:3px}
section>*+*,.part>*+*{margin-top:16px}
.part{margin-top:28px}
.changed,.care{color:#704700}
.changed{font-weight:600}
.comment{padding:14px 18px;background:var(--tint);border-radius:10px;white-space:pre-line}
.comment b{display:block;color:var(--soft);font-size:13px}
.s{color:var(--soft);font-size:14px;line-height:1.5}
.wide{overflow-x:auto}
table{border-collapse:collapse;font-size:14px;line-height:1.4}
th,td{padding:6px 20px 6px 0;border-bottom:1px solid var(--line);text-align:left;vertical-align:top}
th{color:var(--soft);font-weight:600;vertical-align:bottom}
thead th{border-bottom-color:#74898f}
.n{text-align:right;white-space:nowrap}
tr>:last-child{padding-right:0}
td.long{min-width:14em;overflow-wrap:anywhere}
summary{color:var(--accent);font-size:14px;font-weight:600;cursor:pointer}
details>:not(summary){margin-top:10px}
pre{margin:0;padding:14px 18px;background:var(--tint);border-radius:10px;font-size:13px;line-height:1.5;white-space:pre-wrap;overflow-wrap:anywhere}
figure{margin:0}
figcaption,caption{max-width:68ch;overflow-wrap:anywhere;color:var(--soft);font-size:14px;line-height:1.5;text-align:left}
figcaption{margin-top:8px}
caption{padding-bottom:6px;caption-side:top}
.kept{display:block;width:100%;max-width:680px;height:auto}
.kept,.kept text{font-family:inherit}
.kept-tip{position:fixed;max-width:300px;padding:6px 10px;background:var(--ink);border-radius:8px;color:#fff;font-size:13px;line-height:1.4;white-space:pre-line;pointer-events:none}
@media(width>=1000px){.with-list{grid-template-columns:220px minmax(0,1fr)}.with-list nav{position:sticky;top:28px;align-self:start;max-height:calc(100vh - 56px);overflow:auto}}
@page{margin:18mm 16mm}
@media print{body{font-size:10.5pt}header{padding:0 0 18px;background:none;border-bottom:2px solid var(--ink);color:var(--ink)}header>div,.body{width:100%}.by{margin-bottom:14px;color:var(--soft)}.mark i{print-color-adjust:exact;-webkit-print-color-adjust:exact}.body{display:block;padding:20px 0 0}nav{margin-bottom:24px}nav a{padding:2px 0}h1{font-size:26pt}h2{font-size:15pt}.lead{font-size:13pt}.s,summary,table,nav{font-size:9pt}main>*+*{margin-top:22px;padding-top:22px}.comment,pre{border:1px solid var(--line)}.comment,figure,tr{break-inside:avoid}thead{display:table-header-group}h2+p,h2+p+p:has(+.wide),h3+p,.care,p:has(+figure){break-after:avoid}th,td{padding-right:12px;overflow-wrap:break-word}.many :is(th,td){overflow-wrap:anywhere}.wide{overflow:visible}.kept{max-width:150mm}.kept-tip{display:none}details::details-content{content-visibility:visible;block-size:auto}}
"""
# The parts of the font, and the letters each of them has.
FONTS = {
    "latin-ext": "U+0100-02BA,U+02BD-02C5,U+02C7-02CC,U+02CE-02D7,U+02DD-02FF,U+1D00-1DBF,U+1E00-1E9F,U+1EF2-1EFF,U+2020,U+20A0-20AB,U+20AD-20C0,U+2113,U+2C60-2C7F,U+A720-A7FF",
    "latin": "U+0000-00FF,U+0131,U+0152-0153,U+02BB-02BC,U+02C6,U+02DA,U+02DC,U+0304,U+0308,U+0329,U+2000-206F,U+20AC,U+2122,U+2191,U+2193,U+2212,U+2215,U+FEFF,U+FFFD",
}


# ---- small parts


def _tag(name: str, *inside: str | None, **attributes: str | None) -> str:
    looks = "".join(
        f' {k.rstrip("_").replace("_", "-")}="{escape(v)}"' for k, v in attributes.items() if v is not None
    )
    return f"<{name}{looks}>{''.join(filter(None, inside))}</{name}>"


def _text(name: str, text: str | None, **attributes: str | None) -> str:
    return _tag(name, escape(text, quote=False), **attributes) if text else ""


@functools.cache
def _fonts() -> str:
    """The font of the app as part of the file, so that it also looks right without the app."""
    faces = []
    for name, letters in FONTS.items():
        file = base64.b64encode((UI / "fonts" / f"hanken-grotesk-{name}.woff2").read_bytes()).decode()
        faces.append(
            f'@font-face{{font-family:"Hanken Grotesk";src:url(data:font/woff2;base64,{file}) format("woff2");'
            f"font-weight:100 900;unicode-range:{letters}}}"
        )
    return "\n".join(faces)


@functools.cache
def _script() -> str:
    """`enliven` of ui/chart-file.js, which the report page of the app uses as well."""
    whole = (UI / "chart-file.js").read_text(encoding="utf-8")
    start = whole.index("function enliven(svg)")
    function = whole[start : whole.index("\n}\n", start) + 2]
    return f'{function}\nfor (const svg of document.querySelectorAll("svg.kept")) enliven(svg);'


# ---- drawings

_SHAPES = {"svg", "g", "rect", "circle", "path", "text", "title", "clipPath"}
_LOOKS = {
    *("id", "clip-path", "d", "x", "y", "cx", "cy", "r", "rx", "width", "height", "viewBox", "transform"),
    *(
        "fill",
        "stroke",
        "fill-opacity",
        "stroke-width",
        "stroke-dasharray",
        "stroke-linejoin",
        "fill-rule",
        "paint-order",
    ),
    *("text-anchor", "font-size", "font-weight", "font-family"),
}
_ELSEWHERE = re.compile(r"url\((?![\"']?#)", re.IGNORECASE)


def _elsewhere(look: str) -> bool:
    """Whether the look of a shape asks another place for something. No picture of the app writes a backslash."""
    return "\\" in look or bool(_ELSEWHERE.search(re.sub(r"/\*.*?\*/|\s", "", look)))


def drawing(markup: str | None, about: str) -> str:
    """A kept picture. Only shapes and their looks come through, never scripts or links. Like `drawn` in the app."""
    if not markup or "<!" in markup:
        return ""
    try:
        root = ElementTree.fromstring(markup)
    except ElementTree.ParseError:
        return ""

    def copy(node: ElementTree.Element, first: bool = False) -> str:
        name = node.tag.rpartition("}")[2] if isinstance(node.tag, str) else ""
        if name not in _SHAPES or (first and name != "svg"):
            return ""
        looks = {k: v for k, v in node.attrib.items() if k in _LOOKS and not _elsewhere(v)}
        if first:
            looks |= {"role": "img", "aria-label": about, "class": "kept"}
        inside = escape(node.text or "", quote=False)
        inside += "".join(copy(child) + escape(child.tail or "", quote=False) for child in node)
        said = "".join(f' {k}="{escape(v)}"' for k, v in looks.items())
        return f"<{name}{said}>{inside}</{name}>"

    return copy(root, first=True)


# ---- tables


def _shown(value: Any, words: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, int | float):
        return words(value) if words else str(value) if isinstance(value, int) else num(value)
    return str(value)


def plain_rows(part: dict) -> str:
    """The numbers of a part as lines of text, as the command line shows them."""
    lines = [[units.heading(c) for c in part["columns"]]]
    words = [_words(c, part["rows"]) for c in part["columns"]]
    lines += [
        [_shown(r.get(c["key"]), w) for c, w in zip(part["columns"], words, strict=True)]
        for r in part["rows"]
    ]
    wide = [max(map(len, column)) for column in zip(*lines, strict=True)]
    numbers = [c.get("num") for c in part["columns"]]
    return "\n".join(
        "  "
        + "  ".join(
            t.rjust(w) if n else t.ljust(w) for t, w, n in zip(line, wide, numbers, strict=True)
        ).rstrip()
        for line in lines
    )


def _words(column: dict, rows: list[dict]) -> Callable[[Any], str] | None:
    """How the numbers of a column are written: all alike, or each by its own size, for scores of different kinds."""
    if not column.get("num"):
        return None
    if column.get("each"):
        return num
    return precision([r.get(column["key"]) for r in rows], str(column.get("label") or column["key"]))


def _grid(columns: list[dict], rows: list[dict], caption: str = "") -> str:
    looks, words = {}, {}
    for c in columns:
        values, key = [r.get(c["key"]) for r in rows], c["key"]
        long = any(len(str(v)) > 40 for v in values if v is not None)
        looks[key] = "n" if c.get("num") else "long" if long else None
        words[key] = _words(c, rows)

    def line(tag: str, cells: Iterable[tuple[str, str]]) -> str:
        return _tag(
            "tr",
            *(
                _tag(tag, escape(text, quote=False), class_=looks[key], scope="col" if tag == "th" else None)
                for key, text in cells
            ),
        )

    head = line("th", ((c["key"], units.heading(c)) for c in columns))
    body = [line("td", ((k, _shown(r.get(k), words[k])) for k in looks)) for r in rows]
    table = _tag("table", caption, _tag("thead", head), _tag("tbody", *body))
    # On a narrow screen a table scrolls by itself, and without a mouse only what has the focus scrolls.
    more = {"tabindex": "0", "role": "group", "aria-label": "Table, moves sideways if it is wide"}
    return _tag("div", table, class_="wide many" if len(columns) > 8 else "wide", **more)


def _caption(name: str | None, text: str, tag: str = "caption") -> str:
    return _tag(tag, _text("b", f"{name}."), " ", escape(text, quote=False)) if name else _text(tag, text)


def _folded(words: str, columns: list[dict], rows: list[dict], caption: str = "") -> str:
    grid = _grid(columns, rows, caption)
    return grid if len(rows) <= MOST_ROWS else _tag("details", _text("summary", words), grid)


# Sentences of the app about a picture. They say nothing where the picture is left out.
_OF_PICTURES = (
    "The part that changes least is at the bottom.",
    "The band is the 95% range of the line, not of the points.",
    "The band holds the whole curve 95% of the time.",
    "The dashed line is the figure of all rows.",
    "The straight line is at zero. Where the line through the points leaves zero, a straight line does not fit.",
)


def _note(part: dict) -> str:
    note = part.get("note") or ""
    if note and not drawing(part.get("image"), ""):
        for line in _OF_PICTURES:
            note = note.replace(line, "")
        note = re.sub(r" {2,}", " ", note).strip()
    return note


def _figure(part: dict, about: dict) -> str:
    picture = drawing(part.get("image"), about.get("alt") or "")
    return _tag("figure", picture, _caption(about["figure"], about["about"], "figcaption")) if picture else ""


def _numbers(part: dict, about: dict, paper: bool) -> str:
    if not part.get("rows") or not part.get("columns"):
        return ""
    rows = part["rows"][: report.KEPT]
    total = part.get("rows_total") or len(part["rows"])
    first = f"The first {num(len(rows))} of {num(total)} rows"
    said = first[0].lower() + first[1:] if total > len(rows) else plural(len(rows), "row")
    columns = part["columns"]
    if paper:
        columns, rows = captions.paper_table(columns, rows)
    name = about.get("table")
    table = _folded(f"{name} ({said})", columns, rows, _caption(name, about.get("caption") or ""))
    few = len(rows) <= MOST_ROWS and total > len(rows)
    return table + (_text("p", f"{first}.", class_="s") if few else "")


# ---- results


def _typed_away(finding: dict, chosen: dict) -> dict:
    """The result without the values that were typed in steps and filters, or without its SQL, if that was chosen."""
    if chosen["sql"] == "hide" and finding.get("query"):
        finding = {k: v for k, v in finding.items() if k != "code"}
    if chosen["steps"] == "hide":
        made = {
            name: {**was, "steps": [f"{plural(len(was['steps']), 'step')}"] if was.get("steps") else []}
            for name, was in (finding.get("made") or {}).items()
        }
        finding = {
            **finding,
            "made": made,
            "scope": _FILTER.sub(", with a filter", finding.get("scope") or ""),
        }
        if not finding.get("query"):
            finding.pop("code", None)  # it repeats the filter
    return finding


def source_of(finding: dict) -> str:
    """Where a result comes from: the tables as they were, the rows it used and the method."""
    made, whole = [], []
    for name, was in (finding.get("made") or {}).items():
        rows, steps = was.get("rows"), was.get("steps") or []
        counted = "" if rows is None else f" with {plural(rows, 'row')}"
        after = f"after these steps: {'; '.join(steps)}" if steps else "without cleaning steps"
        read = f" from {report.file_words(was)}" if was.get("file") else ""
        blank = "; ".join(f"{c}, {plural(n, 'value')}" for c, n in (was.get("made_blank") or {}).items())
        told = [f"Accepted as blanks at the import: {blank}"] * bool(blank) + (was.get("came_from") or [])
        made += [f"Table {name}{counted}{read}, {after}", *told]
        if rows is not None:  # "all 420 rows" says nothing new beside a table with 420 rows
            whole += [f"all {plural(rows, 'row')}", f"{name}: all {plural(rows, 'row')}"]
    scope = "; ".join(s for s in (finding.get("scope") or "").split("; ") if s and s not in whole)
    if scope.startswith(("all ", "rows ", "the ")):
        scope = scope[0].upper() + scope[1:]
    if not made and finding.get("table"):
        made = [f"Table {finding['table']}"]
    parts = [p.removesuffix(".") for p in (*made, scope, finding.get("method")) if p]
    return f"{'. '.join(parts)}." if parts else ""


_FILTER = re.compile(r", where .*?(?=; |$)")


def careful(finding: dict) -> str:
    # Results that were kept earlier name a button that a reader of the file does not have.
    notes = " ".join(finding.get("notes") or []).replace(" 'Clean this table' can repair it.", "")
    return f"Read with care: {notes}" if notes else ""


def _part(part: dict, about: dict, paper: bool, deep: int) -> str:
    return _tag(
        "div",
        _text(f"h{deep + 1}", part.get("title")),
        _text("p", part.get("text")),
        _figure(part, about),
        _text("p", _note(part), class_="s"),
        _numbers(part, about, paper),
        class_="part",
    )


def _result(finding: dict, place: int, about: list[dict], paper: bool, deep: int, former: bool) -> str:
    comment, code = (finding.get("comment") or "").strip(), finding.get("code")
    said = finding.get("said") or {"shown": [careful(finding)], "folded": []}
    return _tag(
        "section",
        _text(f"h{deep}", finding.get("title") or "Result", class_="result"),
        _text("p", finding.get("changed"), class_="changed"),
        _former(finding) if former else "",
        _text("p", finding.get("text")),
        _tag("div", "<b>Comment</b>", escape(comment, quote=False), class_="comment") if comment else "",
        _text("p", OUTDATED if comment and finding.get("outdated") else "", class_="s"),
        *(_text("p", line, class_="care") for line in said["shown"]),
        _more_notes(said["folded"]),
        _figure(finding, about[0]),
        _text("p", _note(finding), class_="s"),
        _numbers(finding, about[0], paper),
        _text("p", TO_DRAW if "drawing" in finding else "", class_="care"),
        *(
            _part(part, one, paper, deep)
            for part, one in zip(finding.get("more") or [], about[1:], strict=True)
        ),
        _text("p", finding.get("left_out"), class_="s"),
        _text("p", source_of(finding), class_="s"),
        _tag("details", "<summary>Code to repeat it</summary>", _text("pre", code)) if code else "",
        id=f"result-{place}",
    )


OUTDATED = "Written before the last update."
TO_DRAW = (
    "The picture and tables of this update are made when the Report page is opened. They are missing here."
)


def _former(finding: dict) -> str:
    """The numbers from before the last update, for a file that shows them."""
    was = finding.get("former")
    if not was or not was.get("lines"):
        return ""
    head = f"Numbers before the update{' of ' + editions.day(finding['updated']) if finding.get('updated') else ''}"
    return _tag("details", _text("summary", head), _tag("ul", *(_text("li", line) for line in was["lines"])))


def _block(block: dict, said: dict[str, str], place: int) -> str:
    """A heading or a text of the report."""
    if block["block"] == "heading":
        return _text(f"h{block.get('level', 1) + 1}", block["text"], class_="chapter", id=f"part-{place}")
    by = "Text by an assistant." if block.get("by_assistant") else ""
    old = OUTDATED if block.get("outdated") else ""
    note = _text("p", " ".join(filter(None, [by, old])), class_="s")
    return _tag("section", blocks.html(blocks.parsed(block["text"], said)), note, class_="words")


def _styled(finding: dict, paper: bool) -> dict:
    """The words of a result in the style of the report, and counts beside the shares of few rows."""
    out, more = dict(finding), [dict(p) for p in finding.get("more") or []]
    for part in more:
        keys = [c["key"] for c in part.get("columns") or []]
        if (
            part.get("rows")
            and {"row", "c0", "total"} <= set(keys)
            and len(part["rows"]) == len(finding.get("rows") or [])
        ):
            part["rows"] = captions.with_counts(part["columns"], part["rows"], finding["rows"], paper)
    if more:
        out["more"] = more
    if paper:
        for part in (out, *more):
            for key in ("text", "note", "method"):
                if part.get(key):
                    part[key] = captions.paper_text(part[key])
    return out


def _more_notes(lines: list[str]) -> str:
    if not lines:
        return ""
    items = _tag("ul", *(_text("li", line) for line in lines))
    return _tag("details", _text("summary", plural(len(lines), "more note")), items)


def _earlier_files(store: Store, findings: list[dict]) -> list[dict]:
    """Files that a result came from and that no table holds any more, because it was replaced or removed."""
    known, found = store.manifest()["tables"], {}
    now = {name: data.table_meta(store, name)["source"]["sha256"][:16] for name in known}
    for place, finding in enumerate(findings, 1):
        for name, was in (finding.get("made") or {}).items():
            if was.get("sha256") and now.get(name) != was["sha256"]:
                row = found.setdefault(
                    (name, was["sha256"], *was["steps"]), {**was, "name": name, "places": []}
                )
                row["places"].append(str(place))
    return [
        {
            "name": was["name"],
            "file": report.file_words(was),
            "before": was["read"],
            "rows": was["rows"],
            "steps": "; ".join(was["steps"]) or "none",
            "sha256": was["sha256"],
            "used": f"earlier, for result {listed(was['places'], 20)}",
        }
        for was in found.values()
    ]


def _how(store: Store, findings: list[dict], chosen: dict, paper: bool, deep: int) -> str:
    """ "How this was done": sentences from the records, and below them the tables and tests they rest on."""
    found = methods.methods(store, findings, steps=chosen["steps"])
    parts = [
        _tag(
            "div",
            _text(f"h{deep + 1}", part["title"]),
            _text("p", " ".join(line["text"] for line in part["lines"])),
            *(_text("p", f"{gap['ask']}: please add.", class_="gap") for gap in part["gaps"]),
            class_="part",
        )
        for part in found["parts"]
    ]
    cautions = [_text("p", one, class_="care") for one in found["cautions"]]
    return _tag(
        "section",
        _text(f"h{deep}", "How this was done", class_="result"),
        *cautions,
        *parts,
        id="how",
    )


def _about_the_data(store: Store, findings: list[dict], chosen: dict, paper: bool, deep: int = 2) -> str:
    from .testlog import test_log

    say = captions.p_paper if paper else p_text
    tables, earlier = [], _earlier_files(store, findings)
    for name, entry in store.manifest()["tables"].items():
        meta, log = data.table_meta(store, name), data.step_log(store, name)
        tables.append(
            {
                "name": name,
                "file": report.file_words(report.file_of(meta)),
                "before": meta["rows"],
                "rows": log[-1]["after"] if log else meta["rows"] if log == [] else None,
                "steps": "; ".join(report.step_said(s) for s in entry["steps"]) or "none",
                "sha256": meta["source"]["sha256"][:16],
                "used": "now",
            }
        )
    tables += earlier
    if chosen["steps"] == "hide":
        for table in tables:
            count = table["steps"].count("; ") + 1
            table["steps"] = "none" if table["steps"] == "none" else plural(count, "step")
    asked = [
        {
            **{k: t[k] for k in ("number", "table", "method")},
            "asked": ", ".join(f"{k}: {v}" for k, v in t["variables"].items() if v is not None),
            "p": say(t["p"]),
            "p_adjusted": say(t["p_adjusted"]),
            "question": t["family"],
            "how": t["adjusted_by"],
        }
        for t in test_log(store)
        if t["repeat_of"] is None
    ]
    said = "No statistical test was run in this project."
    if asked:
        said = (
            f"{plural(len(asked), 'statistical test')} {'was' if len(asked) == 1 else 'were'} run in this project, "
            "including any not shown above. About 1 in 20 tests looks unusual by chance alone. The adjusted p allows "
            "for how many were run (Holm)."
        )
    if named := [t for t in asked if t["question"]]:
        said += (
            " A test that belongs to a question is adjusted together with the other tests of that question."
        )
        if milder := {t["question"]: None for t in named if t["how"] != "Holm"}:
            said += f" By the false discovery rate instead of Holm: {', '.join(milder)}."
    heads = {"name": "Table", "file": "Made from", "before": "Rows at first", "rows": "Rows after steps"}
    heads |= {"steps": "Steps", "sha256": "SHA-256 starts with"} | (
        {"used": "In the project"} if earlier else {}
    )
    tests = {"number": "Test", "table": "Table", "method": "Method", "asked": "Columns", "p": "p"}
    tests |= {"p_adjusted": "p, adjusted"} | ({"question": "Question"} if named else {})
    numbers = ("before", "rows", "number", "p", "p_adjusted")

    def columns(names: dict) -> list[dict]:
        return [{"key": k, "label": v, "num": k in numbers} for k, v in names.items()]

    return _tag(
        "section",
        f'<h{deep} class="result">Data and tests</h{deep}><p>The tables of the project on the day of this report'
        + (", and the earlier files that results came from" if earlier else "")
        + ".</p>",
        _grid(columns(heads), tables, "<caption>The tables behind this report.</caption>"),
        _text("p", said),
        _folded(
            f"All {num(len(asked))} tests",
            columns(tests),
            asked,
            "<caption>Every test that was run.</caption>",
        )
        if asked
        else "",
        _text("p", _choices(findings, chosen)),
        id="data",
    )


def _choices(findings: list[dict], chosen: dict) -> str:
    """What was chosen about single rows and small groups, for whoever gets the file."""
    count = sum(bool(f.get("left_out")) for f in findings)
    out = (
        [f"Values of single rows or small groups are left out of {plural(count, 'result')}."] if count else []
    )
    out += ["The values typed in the steps are left out."] if chosen["steps"] == "hide" else []
    out += ["The text of SQL queries is left out."] if chosen["sql"] == "hide" else []
    return " ".join(out)


# ---- the file


def usual_title(store: Store) -> str:
    return f"{store.path.name}: findings"


def write_page(
    store: Store, of: tuple[str, str, list[dict]] | None = None, choice: dict | None = None
) -> str:
    """The whole report as HTML, from the kept results and the saved words, or `of` another title, summary and
    results. Single rows and small groups are left out unless somebody chose to keep them; `choice` has that for `of`,
    by the id of the result."""
    said = report.words(store)
    marked, chosen, paper = [], holds.settings_of(said), said.get("style") == "paper"
    if of:
        title, summary, findings = of
    else:
        words, findings = report.words(store), report.shown(store)
        title, summary = words.get("title") or usual_title(store), words.get("summary") or ""
        marked = words.get("by_assistant", [])
    items = findings
    kept = {
        f["id"] if not of else i: _styled(
            _typed_away(
                holds.without(
                    f,
                    ((choice if of else chosen["results"]) or {}).get(f.get("id")) or {},
                    chosen["smallest"],
                ),
                chosen,
            ),
            paper,
        )
        for i, f in enumerate(items)
        if not blocks.is_block(f)
    }
    items = [f if blocks.is_block(f) else kept[i if of else f["id"]] for i, f in enumerate(items)]
    findings, abouts = list(kept.values()), captions.numbered(items)
    summary = summary.strip()
    if summary and "summary" in marked:
        summary += " (Summary by an assistant.)"
    today, long = datetime.now().astimezone(), len(items) > 2
    by = f"{today.day} {today:%B %Y}, made with Ithax-ML {__version__}"
    links, body_of, deep, place = [], [], 2, 0
    for at, (item, about) in enumerate(zip(items, abouts, strict=True), 1):
        if blocks.is_block(item):
            body_of.append(
                _block(item, blocks.fill(item, findings, captions.p_paper if paper else p_text), at)
            )
            if item["block"] == "heading":
                deep = item.get("level", 1) + 2
                links.append((f"#part-{at}", item["text"], item.get("level", 1)))
            continue
        place += 1
        body_of.append(_result(item, place, about, paper, deep, said.get("former") == "show"))
        links.append((f"#result-{place}", item.get("title") or "Result", deep - 1))
    body_of += [] if of else [_how(store, findings, chosen, paper, 2)]
    links += [] if of else [("#how", "How this was done", 1)]
    links.append(("#data", "Data and tests", 1))
    contents = _tag(
        "nav",
        "<h2>Contents</h2>",
        _tag(
            "ol",
            *(
                _tag("li", _text("a", text, href=to), class_=f"in-{level}" if level > 1 else None)
                for to, text, level in links
            ),
        ),
        aria_label="Contents",
    )
    header = _tag(
        "div",
        '<div class="by"><span class="mark" aria-hidden="true"><i></i><i></i><i></i></span>',
        escape(by, quote=False),
        "</div>",
        _text("h1", title),
        _text("p", "Title by an assistant." if "title" in marked else "", class_="by"),
    )
    main = _tag(
        "main",
        _text("p", summary, class_="lead"),
        _text("p", OUTDATED if not of and summary and report.summary_outdated(store) else "", class_="s"),
        *body_of,
        _about_the_data(store, findings, chosen, paper),
    )
    body = _tag("div", contents if long else "", main, class_="body with-list" if long else "body")
    return (
        '<!doctype html>\n<html lang="en"><head><meta charset="utf-8">'
        # The file asks nobody for anything, whatever was kept in it.
        "<meta http-equiv=\"Content-Security-Policy\" content=\"default-src 'none'; style-src 'unsafe-inline'; "
        "script-src 'unsafe-inline'; font-src data:; img-src data:; base-uri 'none'; form-action 'none'\">"
        f'<meta name="viewport" content="width=device-width">{_text("title", title)}'
        f"<style>{_fonts()}{STYLE}</style></head>"
        f"<body>{_tag('header', header)}{body}<script>{_script()}</script></body></html>"
    )


# ---- one result for a document

_LINE = "1px solid #000"


def for_word(store: Store, key: str) -> dict:
    """A result as it is pasted into Word or LibreOffice: the sentence, a place for each picture, and the tables with
    horizontal lines only and their notes below. `text` is the same for places that take only text. Single rows and
    small groups are left out as in the file."""
    said, items = report.words(store), report.shown(store)
    chosen, paper = holds.settings_of(said), said.get("style") == "paper"
    abouts = dict(zip((e["id"] for e in items), captions.numbered(items), strict=True))
    finding = next((e for e in items if e["id"] == key and not blocks.is_block(e)), None)
    if finding is None:
        raise PipelineError("This result is no longer in the report.", "not_found")
    left = holds.without(finding, chosen["results"].get(key) or {}, chosen["smallest"])
    finding = _styled(_typed_away(left, chosen), paper)
    excluded = ((finding.get("answer") or {}).get("n") or {}).get("excluded")
    html, text, pictures = [], [], []

    def add(words: str | None, tag: str = "p", look: str | None = None) -> None:
        if words:
            html.append(_text(tag, words, style=look))
            text.append(words)

    add(finding.get("text"))
    for i, (part, about) in enumerate(zip([finding, *(finding.get("more") or [])], abouts[key], strict=True)):
        if i:
            add(part.get("title"), "h4")
            add(part.get("text"))
        if picture := drawing(part.get("image"), about.get("alt") or ""):
            html.append(f'<p data-picture="{len(pictures)}"></p>')
            pictures.append({"svg": picture, "alt": about.get("alt") or ""})
            add(f"{about['figure']}. {about['about']}")
        if part.get("rows") and part.get("columns"):
            columns, rows = part["columns"], part["rows"][: report.KEPT]
            if paper:
                columns, rows = captions.paper_table(columns, rows)
            add(f"{about['table']}. {about.get('caption') or ''}".strip())
            blank = excluded if not i else None
            grid = _for_word(columns, rows, blank)
            html.append(grid[0])
            text.append(grid[1])
        add(_note(part), look="font-size:9pt")
    said_of = finding.get("said") or {"shown": [careful(finding)], "folded": []}
    for line in [*said_of["shown"], finding.get("left_out"), source_of(finding)]:
        add(line, look="font-size:9pt")
    return {"html": "".join(html), "text": "\n\n".join(text), "pictures": pictures}


def _for_word(columns: list[dict], rows: list[dict], blank: int | None) -> tuple[str, str]:
    """A table with its looks on every cell, because a document has no style sheet of ours, and the same as lines."""
    words = {c["key"]: _words(c, rows) for c in columns}
    lines = [[units.heading(c) for c in columns]]
    lines += [[_shown(r.get(c["key"]), words[c["key"]]) for c in columns] for r in rows]
    if blank:  # a reader must see how many rows the numbers do not speak about
        lines.append([f"Left out, a blank: {plural(blank, 'row')}", *[""] * (len(columns) - 1)])
    last, out = len(lines) - 1, []
    for at, line in enumerate(lines):
        tag, cells = "th" if at == 0 else "td", []
        for column, cell in zip(columns, line, strict=True):
            look = f"padding:2pt 8pt 2pt 0;text-align:{'right' if column.get('num') else 'left'}"
            look += f";border-top:{_LINE};border-bottom:{_LINE}" if at == 0 else ""
            look += f";border-bottom:{_LINE}" if at == last else ""
            cells.append(_tag(tag, _text("p", cell, style="margin:0"), style=look))
        out.append(_tag("tr", *cells))
    grid = _tag(
        "table", _tag("thead", out[0]), _tag("tbody", *out[1:]), style="border-collapse:collapse", border="0"
    )
    return grid, "\n".join("\t".join(line) for line in lines)


def save_page(store: Store, out: str | Path) -> Path:
    out = Path(out)
    if out.suffix.lower() not in (".html", ".htm"):
        raise PipelineError("Write the report to a .html file.", "usage")
    if not report.findings(store):
        raise PipelineError("The report is empty. Add a result first.", "usage")
    if not out.parent.is_dir():
        raise PipelineError(f"There is no folder {out.parent}.", "not_found")
    found = holds.holds(store)
    if found["undecided"]:
        open_ = [e for e in found["entries"] if e["id"] in found["undecided"]]
        what = [
            w
            for k, w in (("rows", "--single-rows"), ("groups", "--small-groups"))
            if any(k in e["choice"] and not e["choice"][k] for e in open_)
        ]
        raise PipelineError(
            "Choose first what the file may hold. "
            + " ".join(holds.in_words(open_, found["smallest"]))
            + f" Say hide or keep with {' and '.join(what)}, or choose on the Report page.",
            "choose",
            open_,
        )
    html = write_page(store)
    editions.keep(store, html)
    write_atomic(out, html)
    return out
