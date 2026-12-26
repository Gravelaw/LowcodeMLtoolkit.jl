"""Headings and own text between the results of a report, and the numbers in a text that follow their result.

A text knows bold, lists and links, and no HTML: `**bold**`, lines that begin with "- " or "1. ", and
`[words](https://…)`. A number stands in braces, as `{west, mean of income}`. Beside the text is stored which result it
comes from (`numbers`), and it is written anew each time, so it cannot go stale.
"""

from __future__ import annotations

import difflib
import re
from collections.abc import Callable, Iterable
from html import escape
from typing import Any

from . import figures
from .portable import PipelineError
from .words import p_text

KINDS = ("heading", "text")
LEVELS = (1, 2)
LONGEST = 20_000  # letters of one text
REMOVED = "number removed"
BRACES = re.compile(r"\{([^{}\n]{1,300})\}")
_INLINE = re.compile(
    r"\*\*(?P<bold>.+?)\*\*|\[(?P<words>[^\[\]\n]+)\]\((?P<to>[^()\s]+)\)|\{(?P<name>[^{}\n]{1,300})\}"
)
_LINKS = re.compile(r"^(https?://|mailto:)", re.I)
_LIST = re.compile(r"^\s*(?:([-*•])|(\d{1,3})[.)])\s+(.*)$")
AT = re.compile(r"^(\d{1,3}):\s*(.+)$")


def is_block(entry: dict) -> bool:
    return "block" in entry


def results(entries: Iterable[dict]) -> list[dict]:
    return [e for e in entries if not is_block(e)]


# ---- which numbers a text takes in


def resolve(
    text: str, entries: list[dict], known: dict | None = None, strict: bool = True
) -> tuple[str, dict]:
    """The text with each number in braces tied to a result. A name can say which result, as `{3: p}`, by its place in
    the report. `strict` refuses a name that no result has; otherwise it stays as it was typed."""
    found = results(entries)
    names = {f["id"]: {n["name"] for n in figures.of_result(f)} for f in found}
    numbers: dict[str, dict] = {}

    def tie(match: re.Match) -> str:
        label = match[1].strip()
        if label in (known or {}):
            numbers[label] = known[label]  # it may point to a result that is gone, and then says so
            return f"{{{label}}}"
        at = AT.match(label)
        if at and 1 <= int(at[1]) <= len(found) and at[2] in names[found[int(at[1]) - 1]["id"]]:
            key, name = found[int(at[1]) - 1]["id"], at[2]
        else:
            having = [k for k, own in names.items() if label in own]
            if len(having) != 1:
                if strict:
                    raise PipelineError(_no_such(label, having, found, names), "no_number")
                return match[0]
            key, name = having[0], label
        short = name
        if numbers.get(short, {"of": key, "name": name}) != {"of": key, "name": name}:
            short = label if at else f"{name} (2)"
        numbers[short] = {"of": key, "name": name}
        return f"{{{short}}}"

    return BRACES.sub(tie, text), numbers


def _no_such(label: str, having: list[str], found: list[dict], names: dict) -> str:
    if having:
        places = [i for i, f in enumerate(found, 1) if f["id"] in having]
        return f"Several results have a number “{label}”. Say which one, such as {{{places[0]}: {label}}}."
    every = sorted({n for own in names.values() for n in own})
    near = difflib.get_close_matches(label, every, 3, 0.5) or every[:3]
    if not every:
        return f"There is no number “{label}”, because no result of the report has numbers yet."
    return f"No result has a number “{label}”. There is, for example: {'; '.join(near)}."


def check_assistant(text: str) -> None:
    """A number that an assistant types itself could be wrong and looks the same as a computed one."""
    bare = BRACES.sub(" ", re.sub(r"\]\([^()\s]+\)", "] ", text))
    bare = re.sub(r"^\s*\d{1,3}[.)]\s", "", bare, flags=re.M)
    if typed := re.search(r"(?<![\w-])\d[\d.,]*%?(?!\w)", bare):
        raise PipelineError(
            f"You typed the number {typed[0].rstrip('.,')}. Take numbers in from a result: write its name in braces, "
            "such as {2: p}. read_report lists the names.",
            "typed_number",
        )


def check(kind: str, text: str, level: int = 1) -> str:
    if kind not in KINDS:
        raise PipelineError(f"A block is one of: {', '.join(KINDS)}.", "usage")
    if level not in LEVELS:
        raise PipelineError("A heading has level 1 or 2.", "usage")
    text = text.replace("\r\n", "\n").strip() if kind == "text" else " ".join(text.split())
    if not text:
        raise PipelineError(f"Write the {kind} first.", "usage")
    if len(text) > LONGEST:
        raise PipelineError(f"A text can have {LONGEST:,} letters. This one has {len(text):,}.", "usage")
    return text


# ---- writing it


def fill(entry: dict, entries: Iterable[dict], say_p: Callable = p_text) -> dict[str, str]:
    """What stands in place of each number of a text, by the name in the braces."""
    numbers = entry.get("numbers") or {}
    by_id = {e["id"]: e for e in entries if e.get("id")}
    out: dict[str, str] = {}
    of: dict[str, dict[str, str]] = {}
    for label, one in numbers.items():
        if one["of"] not in by_id:
            out[label] = REMOVED
            continue
        if one["of"] not in of:
            of[one["of"]] = {n["name"]: n["said"] for n in figures.of_result(by_id[one["of"]], say_p)}
        left_out = by_id[one["of"]].get("left_out")
        out[label] = of[one["of"]].get(one["name"], "left out" if left_out else REMOVED)
    return out


def _inline(text: str, said: dict[str, str]) -> list[Any]:
    out: list[Any] = []
    end = 0
    for match in _INLINE.finditer(text):
        out.append(text[end : match.start()])
        end = match.end()
        if match["bold"] is not None:
            out.append({"bold": _inline(match["bold"], said)})
        elif match["words"] is not None:
            out.append({"link": match["words"], "to": match["to"]} if _LINKS.match(match["to"]) else match[0])
        else:
            name = match["name"].strip()
            out.append({"number": said[name], "name": name} if name in said else match[0])
    return [p for p in [*out, text[end:]] if p != ""]


def parsed(text: str, said: dict[str, str]) -> list[dict]:
    """The text as paragraphs and lists: `{"p": […]}`, `{"ul": [[…]]}` or `{"ol": [[…]]}`. The page and the file are
    both made from this, so that they cannot differ and nothing typed becomes HTML."""
    out: list[dict] = []
    fresh = True
    for line in text.split("\n"):
        if not line.strip():
            fresh = True
            continue
        if item := _LIST.match(line):
            kind = "ul" if item[1] else "ol"
            if fresh or not out or kind not in out[-1]:
                out.append({kind: []})
            out[-1][kind].append(_inline(item[3], said))
        elif fresh or "p" not in out[-1]:
            out.append({"p": _inline(line, said)})
        else:
            out[-1]["p"] += ["\n", *_inline(line, said)]
        fresh = False
    return out


def _html(parts: list[Any]) -> str:
    out = []
    for part in parts:
        if isinstance(part, str):
            out.append("<br>" if part == "\n" else escape(part, quote=False))
        elif "bold" in part:
            out.append(f"<b>{_html(part['bold'])}</b>")
        elif "link" in part:
            out.append(
                f'<a href="{escape(part["to"])}" rel="noreferrer">{escape(part["link"], quote=False)}</a>'
            )
        else:
            out.append(escape(part["number"], quote=False))
    return "".join(out)


def html(lines: list[dict]) -> str:
    out = []
    for line in lines:
        [(tag, inside)] = line.items()
        body = _html(inside) if tag == "p" else "".join(f"<li>{_html(one)}</li>" for one in inside)
        out.append(f"<{tag}>{body}</{tag}>")
    return "".join(out)


def plain(text: str, said: dict[str, str]) -> str:
    """The text as one line for a terminal or a title, with its numbers."""
    text = BRACES.sub(lambda m: said.get(m[1].strip(), m[0]), text)
    return re.sub(r"\*\*(.+?)\*\*", r"\1", text)
