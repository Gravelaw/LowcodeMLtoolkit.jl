"""What only people know about a model: what it is for, what it is not for, and whom to ask.

The answers are asked for when a run is registered, and those of the version before are offered again. The version
itself never changes afterwards, so an answer that is given later is kept beside the versions, in `uses.json`, with a
line in the audit log. An empty answer is a failed check before production.
"""

from __future__ import annotations

from pathlib import Path

from .portable import PipelineError
from .project import Store, file_lock, now, read_json, write_json
from .words import listed

USES = {"meant_for": "Meant for", "not_meant_for": "Not meant for", "contact": "Whom to ask"}
LONGEST = 1000
GATE = "says what it is for"


def _kept(home: Path) -> dict:
    path = home / "uses.json"
    return read_json(path) if path.is_file() else {}


def uses_of(folder: Path, manifest: dict) -> dict[str, str] | None:
    """The answers of a version. None: it was registered before they were asked for, and nobody gave them since."""
    later = _kept(folder.parent).get(str(int(folder.name))) if folder.name.isdigit() else None
    return later["uses"] if later else manifest.get("uses")


def readable(uses: object) -> bool:
    """Whether the answers in a file from elsewhere have the form of answers. Versions from before have none."""
    if uses is None:
        return True
    return isinstance(uses, dict) and all(
        isinstance(uses.get(key, ""), str) and len(uses.get(key, "")) <= LONGEST for key in USES
    )


def asked(given: dict[str, str | None], before: dict | None) -> dict[str, str]:
    """All answers: those that are given, and else those from before."""
    out = {}
    for key in USES:
        new = given.get(key)
        text = " ".join(((before or {}).get(key, "") if new is None else new).split())
        if len(text) > LONGEST:
            raise PipelineError(f"'{USES[key]}' can have {LONGEST:,} characters at most.", "usage")
        out[key] = text
    return out


def newest(home: Path) -> dict | None:
    """The answers of the newest version, to offer them for the next one."""
    versions = sorted(p.parent for p in home.glob("*/manifest.json")) if home.is_dir() else []
    return uses_of(versions[-1], read_json(versions[-1] / "manifest.json")) if versions else None


def complete(store: Store, folder: Path, manifest: dict, given: dict[str, str | None]) -> dict[str, str]:
    """Keep answers that were given after the version was made."""
    home, version = folder.parent, int(folder.name)
    with file_lock(home / ".lock"):
        uses = asked(given, uses_of(folder, manifest))
        write_json(home / "uses.json", {**_kept(home), str(version): {"uses": uses, "time": now()}})
    changed = [USES[k].lower() for k, v in given.items() if v is not None]
    store.audit("model card completed", model=home.name, version=version, answers=changed)
    return uses


def gate(uses: dict[str, str]) -> tuple[bool, str]:
    empty = [USES[k].lower() for k in USES if not uses.get(k)]
    if not empty:
        return True, f"For {uses['meant_for']}"
    return False, f"No answer in the model card yet: {listed(empty)}."


def lines(uses: dict[str, str]) -> list[str]:
    """The part of the card with the answers."""
    said = [f"- {words}: {uses.get(key) or 'not said'}" for key, words in USES.items()]
    return ["## What it is for", "", *said, ""]


def with_test(text: str, tested: dict | None) -> str:
    """The card of a version whose run was scored on the test rows after it was registered. `tested`: that evaluation."""
    if not tested or "| Final test | not done |" not in text:
        return text
    said = ", ".join(f"{k} {v:.4g}" for k, v in tested["scores"].items())
    new = [f"| Final test, after it was registered | {said} |"]
    if words := (tested.get("range") or {}).get("words"):
        new.append(f"| Final test, in words | {words} |")
    return text.replace("| Final test | not done |", "\n".join(new), 1)


def with_uses(text: str, uses: dict[str, str] | None) -> str:
    """The card of a version with the answers as they are now."""
    if uses is None:
        return text
    head, _, rest = text.partition("## What it is for\n")
    if rest:  # up to the next heading
        _, mark, rest = rest.partition("\n## ")
        return head + "\n".join(lines(uses)) + mark + rest
    head, mark, rest = text.partition("## Known limits\n")
    return head + "\n".join(lines(uses)) + "\n" + mark + rest
