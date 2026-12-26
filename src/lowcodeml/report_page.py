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

from . import __version__, captions, data, holds, report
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
.lead{font-size:20px;line-height:1.5;white-space:pre-line}
nav{margin-bottom:40px;font-size:14px;line-height:1.4}
nav h2{margin-bottom:8px;font-size:14px;letter-spacing:0}
nav ol{padding:0;list-style:none}
nav a{display:block;padding:5px 0;color:var(--soft);text-decoration:none;overflow-wrap:anywhere}
a:hover{color:var(--accent);text-decoration:underline}
a:focus-visible,summary:focus-visible{outline:2px solid var(--accent);outline-offset:3px}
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
figcaption,caption{max-width:68ch;color:var(--soft);font-size:14px;line-height:1.5;text-align:left}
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
    *("fill", "stroke", "fill-opacity", "stroke-width", "stroke-dasharray", "stroke-linejoin", "paint-order"),
    *("text-anchor", "font-size", "font-weight", "font-family"),
}
_ELSEWHERE = re.compile(r"url\((?![\"']?#)", re.IGNORECASE)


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
        looks = {k: v for k, v in node.attrib.items() if k in _LOOKS and not _ELSEWHERE.search(v)}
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
    lines = [[str(c["label"]) for c in part["columns"]]]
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

    head = line("th", ((c["key"], str(c.get("label") or c["key"])) for c in columns))
    body = [line("td", ((k, _shown(r.get(k), words[k])) for k in looks)) for r in rows]
    table = _tag("table", caption, _tag("thead", head), _tag("tbody", *body))
    return _tag("div", table, class_="wide many" if len(columns) > 8 else "wide")


def _caption(name: str | None, text: str, tag: str = "caption") -> str:
    return _tag(tag, _text("b", f"{name}."), " ", escape(text, quote=False)) if name else _text(tag, text)


def _folded(words: str, columns: list[dict], rows: list[dict], caption: str = "") -> str:
    grid = _grid(columns, rows, caption)
    return grid if len(rows) <= MOST_ROWS else _tag("details", _text("summary", words), grid)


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


def _part(part: dict, about: dict, paper: bool) -> str:
    return _tag(
        "div",
        _text("h3", part.get("title")),
        _text("p", part.get("text")),
        _figure(part, about),
        _text("p", part.get("note"), class_="s"),
        _numbers(part, about, paper),
        class_="part",
    )


def _result(finding: dict, place: int, about: list[dict], paper: bool) -> str:
    comment, code = (finding.get("comment") or "").strip(), finding.get("code")
    said = finding.get("said") or {"shown": [careful(finding)], "folded": []}
    return _tag(
        "section",
        _text("h2", finding.get("title") or "Result"),
        _text("p", finding.get("changed"), class_="changed"),
        _text("p", finding.get("text")),
        _tag("div", "<b>Comment</b>", escape(comment, quote=False), class_="comment") if comment else "",
        *(_text("p", line, class_="care") for line in said["shown"]),
        _more_notes(said["folded"]),
        _figure(finding, about[0]),
        _text("p", finding.get("note"), class_="s"),
        _numbers(finding, about[0], paper),
        *(_part(part, one, paper) for part, one in zip(finding.get("more") or [], about[1:], strict=True)),
        _text("p", finding.get("left_out"), class_="s"),
        _text("p", source_of(finding), class_="s"),
        _tag("details", "<summary>Code to repeat it</summary>", _text("pre", code)) if code else "",
        id=f"result-{place}",
    )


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


def _about_the_data(store: Store, findings: list[dict], chosen: dict, paper: bool) -> str:
    from .stats import test_log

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
                "steps": "; ".join(report.step_words(s) for s in entry["steps"]) or "none",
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
            "p_holm": say(t["p_holm"]),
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
    heads = {"name": "Table", "file": "Made from", "before": "Rows at first", "rows": "Rows after steps"}
    heads |= {"steps": "Steps", "sha256": "SHA-256 starts with"} | (
        {"used": "In the project"} if earlier else {}
    )
    tests = {"number": "Test", "table": "Table", "method": "Method", "asked": "Columns", "p": "p"}
    tests |= {"p_holm": "p, adjusted"}
    numbers = ("before", "rows", "number", "p", "p_holm")

    def columns(names: dict) -> list[dict]:
        return [{"key": k, "label": v, "num": k in numbers} for k, v in names.items()]

    return _tag(
        "section",
        "<h2>Data and tests</h2><p>The tables of the project on the day of this report"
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
    findings = [
        _typed_away(
            holds.without(
                f, ((choice if of else chosen["results"]) or {}).get(f.get("id")) or {}, chosen["smallest"]
            ),
            chosen,
        )
        for f in findings
    ]
    findings = [_styled(f, paper) for f in findings]
    abouts = captions.numbered(findings)
    summary = summary.strip()
    if summary and "summary" in marked:
        summary += " (Summary by an assistant.)"
    today, long = datetime.now().astimezone(), len(findings) > 2
    by = f"{today.day} {today:%B %Y}, made with Ithax-ML {__version__}"
    links = [(f"#result-{i}", f.get("title") or "Result") for i, f in enumerate(findings, 1)]
    links.append(("#data", "Data and tests"))
    contents = _tag(
        "nav",
        "<h2>Contents</h2>",
        _tag("ol", *(_tag("li", _text("a", text, href=place)) for place, text in links)),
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
        *(_result(f, i, about, paper) for i, (f, about) in enumerate(zip(findings, abouts, strict=True), 1)),
        _about_the_data(store, findings, chosen, paper),
    )
    body = _tag("div", contents if long else "", main, class_="body with-list" if long else "body")
    return (
        '<!doctype html>\n<html lang="en"><head><meta charset="utf-8">'
        f'<meta name="viewport" content="width=device-width">{_text("title", title)}'
        f"<style>{_fonts()}{STYLE}</style></head>"
        f"<body>{_tag('header', header)}{body}<script>{_script()}</script></body></html>"
    )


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
    write_atomic(out, write_page(store))
    return out
