"""The report on the command line: what `ithax-ml report WHAT` does, and how it says so."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

from . import editions, methods, several
from .portable import PipelineError
from .typed import word
from .words import plural

DOES = {
    "numbers": "list the numbers of each result that a text can take in",
    "heading": "add a heading",
    "text": "add a text; {2: p} takes the number p of result 2 in",
    "remove": "remove an entry",
    "update": "work results out again after their table changed, all or these",
    "take": "put the new results in the place of the old ones",
    "keep": "keep the old results and throw the new ones away",
    "methods": "show how the results were made",
    "editions": "list the files that were saved, or with a number and --out copy one",
    "list": "list the reports of the project",
    "open": "work on another report from now on",
    "copy": "copy the report under a new title",
    "from": "make a new report from a pattern of ithax-ml saved report",
    "delete": "remove a report",
    "pack": "write a folder with which a colleague repeats every number",
}


def do(project: Any, args: argparse.Namespace) -> Any:
    """Do it, and say what happened: as text, or as it is with --json."""
    words = " ".join(args.words)
    if args.do not in ("numbers", "update", "take", "keep", "methods", "editions", "list") and not words:
        raise PipelineError(f"Say what to {args.do}: ithax-ml report {word(args.do)} …", "usage")
    found, said = _done(project, args, words)
    return found if args.json else said


def _done(project: Any, args: argparse.Namespace, words: str) -> tuple[Any, str]:
    store, what = project.store, args.do
    own = project.report()
    if what in ("heading", "text"):
        text = words.replace("\\n", "\n")
        if args.change:
            own.rewrite(args.change, text)
            return own["entries"], f"Changed {args.change}."
        more = {"level": args.level} if what == "heading" else {}
        ref = getattr(own, what)(text, after=args.after, **more)
        return own["entries"], f"Added as {ref}."
    if what == "remove":
        own.remove(words)
        return own["entries"], f"Removed {words}."
    if what == "numbers":
        found = own.numbers()
        lines = []
        for ref, numbers in found.items():
            title = next(e["title"] for e in own["entries"] if e["ref"] == ref)
            lines += [f"{ref}. {title}", *(f"     {{{ref}: {n}}}  {said}" for n, said in numbers.items())]
        return found, "\n".join(lines) or "No result has numbers yet."
    if what in ("update", "take", "keep"):
        return _settled(own, what, _places(args.words))
    if what == "methods":
        if args.length or args.leave_out is not None:
            methods.choose(store, args.length, args.leave_out)
        found = methods.methods(store)
        return found, methods.in_words(found)
    if what == "editions":
        return _editions(store, args)
    if what == "list":
        return several.reports(store), _reports(store)
    if what == "open":
        own.open(words)
        return several.reports(store), _reports(store)
    if what == "copy":
        made = own.copy(words, results=not args.empty)
        return made, f"“{made['title']}” is now the open report.\n{_reports(store)}"
    if what == "from":
        made = own.from_saved(words, dict(args.table))
        lines = [f"“{made['title']}” is now the open report, with {plural(made['kept'], 'result')}."]
        lines += [f"Left out: {one['title']}. {one['why']}" for one in made["left_out"]]
        return made, "\n".join([*lines, _reports(store)])
    if what == "delete":
        own.delete(words)
        return several.reports(store), _reports(store)
    made = own.pack(words)
    files = ", ".join(f["file"] for f in made["files"])
    lines = [
        f"Wrote {plural(made['results'], 'result')} to {made['folder']}. It holds no row of the data.",
        f"Whoever repeats it needs the same files: {files}.",
        f"Then: {made['command']}",
    ]
    if made["without_numbers"]:
        lines.append(f"Only pictures, so without a number to compare: {', '.join(made['without_numbers'])}.")
    return made, "\n".join(lines)


def _places(words: list[str]) -> list[int] | None:
    wrong = [w for w in words if not w.strip(",").isdigit()]
    if wrong:
        raise PipelineError(f"Give the numbers of results, such as 2 5, not '{wrong[0]}'.", "usage")
    return [int(w.strip(",")) for w in words] or None


def _settled(own: Any, what: str, places: list[int] | None) -> tuple[Any, str]:
    if what != "update":
        done = own.take(places) if what == "take" else own.keep_old(places)
        verb = "is the new one now" if what == "take" else "stays as it was"
        return done, "\n".join(f"{one['place']}. {one['title']} {verb}." for one in done)
    found = own.update(places)
    lines = []
    for one in found["updated"]:
        lines += [f"{one['place']}. {one['title']}", *(f"     {s}" for s in one["shown"])]
        lines += [f"     and {plural(len(one['folded']), 'more change')}"] if one["folded"] else []
        lines += [f"     {n}" for n in one["notes"]]
    lines += [f"{s['place']}. {s['why']}" for s in found["stayed"]]
    if found["updated"]:
        lines += ["", "The report is as it was. Then: ithax-ml report take, or ithax-ml report keep"]
    return found, "\n".join(lines) or "No table of the report has changed, so every result is up to date."


def _editions(store: Any, args: argparse.Namespace) -> tuple[Any, str]:
    kept = editions.editions(store)
    if args.words:
        [number] = _places(args.words[:1]) or [0]
        page = editions.page(store, number)
        if not args.out:
            return {"file": str(page)}, str(page)
        out = Path(args.out)
        if out.exists():
            raise PipelineError(f"{out} already exists. Choose another name.", "exists")
        out.write_bytes(page.read_bytes())
        return {"file": str(out)}, f"Copied edition {number} to {out}."
    lines = [
        f"{e['number']:3}  {editions.day(e['saved'])}  {e['title']}, {plural(e['results'], 'result')}"
        for e in kept
    ]
    warned = editions.warnings(store)
    return kept, "\n".join([*lines, *warned]) or "No file was saved yet. Save one with --out."


def _reports(store: Any) -> str:
    return "\n".join(
        f"{i:3}  {one['title']}, {plural(one['results'], 'result')}{' (open)' if one['open'] else ''}"
        for i, one in enumerate(several.reports(store), 1)
    )


def contents(found: dict) -> list[str]:
    """Title, summary and entries of the report, as `ithax-ml report` prints them."""
    lines = [found["title"], *filter(None, [found["summary"]])]
    results = {str(r["number"]): r for r in found["results"]}
    for entry in found["entries"]:
        ref = entry["ref"]
        if entry["is"] != "result":
            text = entry["reads"].split("\n")
            lines += [f"{ref:>3}  {text[0]}", *(f"     {t}" for t in text[1:] if t.strip())]
            lines += ["     Written before the last update."] if entry.get("outdated") else []
            continue
        one = results[ref]
        lines.append(f"{ref:>3}  {one['title']}")
        if one["changed"]:
            can = one.get("why_not") or f"Work it out again with: ithax-ml report update {word(ref)}"
            lines += [f"     {one['changed']} {can}"]
        if update := one.get("update"):
            lines += [f"     New: {said}" for said in update["shown"]]
        for about in one["about"]:
            lines += [f"     {about['figure']}. {about['alt']}"] if "figure" in about else []
            lines += [f"     {about['table']}. {about['caption']}"] if "table" in about else []
    if len(found["reports"]) > 1:
        lines += ["", f"This is one of {len(found['reports'])} reports. See them with: ithax-ml report list"]
    return lines
