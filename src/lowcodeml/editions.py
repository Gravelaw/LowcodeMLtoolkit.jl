"""The files of the report that were saved, so that anybody can see later what was sent.

Each is a page of `reports/` with a small record beside it: when, from which files, and what was left out. An edition is
never changed. It holds its own style and pictures, so it opens after its tables are gone.
"""

from __future__ import annotations

import hashlib
import re
from datetime import datetime
from pathlib import Path

from . import data, holds, report
from .portable import PipelineError
from .project import Store, file_lock, now, read_json, write_atomic, write_json
from .words import listed, plural

FOLDER = "reports"
_DAY = re.compile(r"\d{1,2} \w+ \d{4}, made with Ithax-ML [\w.+-]+")


def _files(store: Store) -> list[Path]:
    return sorted((store.path / FOLDER).glob("[0-9]*.json"))


def editions(store: Store) -> list[dict]:
    """The saved files, the newest first."""
    out = []
    for file in reversed(_files(store)):
        kept = {k: v for k, v in read_json(file).items() if k != "shows"}
        page = file.with_suffix(".html")
        out.append({**kept, "bytes": page.stat().st_size if page.is_file() else None})
    return out


def _checksum(html: str) -> str:
    """Of the page without its day, so that the same file on another day is the same edition."""
    return hashlib.sha256(_DAY.sub("", html, count=1).encode()).hexdigest()


def keep(store: Store, html: str) -> dict:
    """Put a page that was just written among the editions. The same page as the last one is not kept twice."""
    folder = store.path / FOLDER
    folder.mkdir(exist_ok=True)
    said, found = report.words(store), report.findings(store)
    which = report.open_one(report.book(store))
    with file_lock(folder / ".lock"):
        before = [read_json(f) for f in _files(store)]
        same = _checksum(html)
        last = next((e for e in reversed(before) if e["report"] == which), None)
        if last and last["sha256"] == same and (folder / f"{last['number']:04d}.html").is_file():
            return {**last, "again": True}
        number = max((e["number"] for e in before), default=0) + 1
        record = {
            "number": number,
            "report": which,
            "title": said.get("title") or f"{store.path.name}: findings",
            "saved": now(),
            "results": len(found),
            "sha256": same,
            "files": _sources(store, found),
            "holds": holds.settings_of(said),
            "shows": groups_shown(store),
        }
        write_atomic(folder / f"{number:04d}.html", html)
        write_json(folder / f"{number:04d}.json", record)
    store.audit("report saved", edition=number, sha256=same[:16])
    return record


def _sources(store: Store, findings: list[dict]) -> list[dict]:
    """The files behind the results, with their checksums."""
    known = store.manifest()["tables"]
    out = {}
    for finding in findings:
        for table, was in (finding.get("made") or {}).items():
            if was.get("file"):
                full = data.table_meta(store, table)["source"]["sha256"] if table in known else was["sha256"]
                same = full if full.startswith(was["sha256"]) else was["sha256"]
                out[was["file"], was["sha256"]] = {"file": was["file"], "sha256": same}
    return list(out.values())


def groups_shown(store: Store) -> dict[str, list[str]]:
    """The groups that each result shows, after what was chosen."""
    chosen, out = holds.settings_of(report.words(store)), {}
    for finding in report.findings(store):
        left = holds.without(finding, chosen["results"].get(finding["id"]) or {}, chosen["smallest"])
        if names := holds.group_names(left):
            out[finding["id"]] = names
    return out


def warnings(store: Store) -> list[str]:
    """Groups that an earlier edition showed and that the next one would hide. Who has both files can compare them."""
    shown = groups_shown(store)
    out = []
    for finding in report.findings(store):
        now_there = set(shown.get(finding["id"], []))
        every = set(holds.group_names(finding))
        for file in reversed(_files(store)):
            record = read_json(file)
            if lost := (set(record.get("shows", {}).get(finding["id"], [])) & every) - now_there:
                verb = "is" if len(lost) == 1 else "are"
                out.append(
                    f"Edition {record['number']} of {day(record['saved'])} showed {listed(sorted(lost), 3)} in "
                    f"“{finding.get('title') or 'Result'}”, which {verb} hidden now. Whoever has it can still read "
                    f"{'it' if len(lost) == 1 else 'them'} there."
                )
                break
    return out


def day(moment: str) -> str:
    when = datetime.fromisoformat(moment).astimezone()
    return f"{when.day} {when:%B %Y}"


def page(store: Store, number: int) -> Path:
    """The file of an edition."""
    file = store.path / FOLDER / f"{number:04d}.html"
    if not file.is_file():
        there = [e["number"] for e in editions(store)]
        have = f"There {'is' if len(there) == 1 else 'are'} {plural(len(there), 'edition')}"
        raise PipelineError(f"There is no edition {number}. {have}.", "not_found")
    return file
