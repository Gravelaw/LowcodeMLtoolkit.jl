"""What people write about a run afterwards: a name, a note, tags, a star, and whether it is out of sight.

One file per run in the folder `notes/`. The folder of a run never changes, so its checksums stay. The log says that a
note changed and which parts, but not the words: they may be about a person.
"""

from __future__ import annotations

from typing import Any

from .portable import PipelineError
from .project import Store, file_lock, now, read_json, write_json

USUAL: dict[str, Any] = {"name": "", "note": "", "tags": [], "favourite": False, "hidden": False}
LONGEST = {"name": 80, "note": 2000}
TAGS, TAG = 10, 30  # how many, and how long one may be
WORDS = ("name", "note", "tags")  # what a person or an assistant wrote, as opposed to a switch


def read(store: Store, run_id: str) -> dict:
    """What is written about a run, with `revision` 0 when nothing was. `by_assistant` names the parts that are not a
    person's words."""
    path = store.path / "notes" / f"{run_id}.json"
    return USUAL | {"revision": 0, "by_assistant": []} | (read_json(path) if path.is_file() else {})


def with_note(store: Store, run: dict) -> dict:
    """A run with what was written about it in `about`. A name takes the place of its label at every door."""
    about = read(store, run["id"])
    return {**run, "label": about["name"] or run["label"], "trained_as": run["label"], "about": about}


def _checked(name: str, value: Any) -> Any:
    if name in ("favourite", "hidden"):
        if not isinstance(value, bool):
            raise PipelineError(f"'{name}' is true or false.", "usage")
        return value
    if name in LONGEST:
        if not isinstance(value, str):
            raise PipelineError(f"The {name} is text.", "usage")
        value = value.strip() if name == "note" else " ".join(value.split())
        if len(value) > LONGEST[name]:
            raise PipelineError(
                f"The {name} has {len(value):,} characters. The limit is {LONGEST[name]:,}.", "usage"
            )
        return value
    if isinstance(value, str) or not all(isinstance(t, str) for t in value):
        raise PipelineError("Tags are a list of words.", "usage")
    tags = {t.casefold(): t for t in reversed([" ".join(t.split()) for t in value]) if t}
    tags = list(reversed(tags.values()))
    if long := next((t for t in tags if len(t) > TAG), None):
        raise PipelineError(f"The tag '{long}' is too long. The limit is {TAG} characters.", "usage")
    if comma := next((t for t in tags if "," in t), None):
        raise PipelineError(f"The tag '{comma}' has a comma in it. Make it two tags.", "usage")
    if len(tags) > TAGS:
        raise PipelineError(f"A run can have {TAGS} tags, and these are {len(tags)}.", "usage")
    return tags


def _said(about: dict) -> str:
    """What is written about a run in one line, for someone whose own words were not saved."""
    parts = [
        f"the name “{about['name']}”" if about["name"] else "",
        f"the note “{about['note']}”" if about["note"] else "",
        f"the tags {', '.join(about['tags'])}" if about["tags"] else "",
    ]
    return ", ".join(filter(None, parts)) or "nothing written"


def write(
    store: Store,
    run_id: str,
    changes: dict,
    *,
    seen: int | None = None,
    assistant: bool = False,
    replace: bool = True,
) -> dict:
    """Change some parts of what is written about a run; what is left out stays.

    `seen` is the revision that the writer had in view: refused when somebody saved another one since. An `assistant`
    is named as the writer, and only takes the place of a person's words with `replace`.
    """
    from .training import get_run

    run_id = get_run(store, run_id)["id"]
    if unknown := [k for k in changes if k not in USUAL]:
        raise PipelineError(f"A note has no '{unknown[0]}'. It has: {', '.join(USUAL)}.", "usage")
    new = {k: _checked(k, v) for k, v in changes.items() if v is not None}
    with file_lock(store.path / ".notes.lock"):
        before = read(store, run_id)
        if seen is not None and seen != before["revision"]:
            raise PipelineError(
                f"This note was changed elsewhere in the meantime. It now has {_said(before)}. Nothing was saved "
                "over it.",
                "stale",
                [{"now": before}],
            )
        changed = [k for k, v in new.items() if v != before[k]]
        if not changed:
            return before
        theirs = [k for k in changed if k in WORDS and before[k] and k not in before["by_assistant"]]
        if assistant and theirs and not replace and not _only_adds(before, new, theirs):
            raise PipelineError(
                f"A person wrote the {' and the '.join(theirs)} of run {run_id}. Show them your words, and set "
                "replace to true when they want them instead.",
                "exists",
            )
        by = [k for k in before["by_assistant"] if k not in changed]
        by += [k for k in changed if assistant and k in WORDS and new[k]]
        after = {**before, **new, "by_assistant": by, "changed": now(), "revision": before["revision"] + 1}
        (store.path / "notes").mkdir(exist_ok=True)
        write_json(store.path / "notes" / f"{run_id}.json", after)
    store.audit("run note changed", run=run_id, parts=changed, by="an assistant" if assistant else "a person")
    return after


def _only_adds(before: dict, new: dict, parts: list[str]) -> bool:
    return parts == ["tags"] and set(before["tags"]) <= set(new["tags"])


def found(run: dict, words: str) -> bool:
    """Whether every word is somewhere in the number, label, model, tags or note of a run. Like `fits` in
    ui/run-notes.js."""
    about = run["about"]
    parts = [run["id"], run["label"], run["trained_as"], about["note"], *about["tags"]]
    text = "\n".join(parts).casefold()
    return all(word in text for word in words.casefold().split())


def choose(
    runs: list[dict],
    *,
    words: str = "",
    tag: str | None = None,
    favourites: bool = False,
    hidden: bool = True,
) -> list[dict]:
    """The runs with these words, this tag or a star. `hidden=False` leaves out those that were put out of sight."""
    return [
        r
        for r in runs
        if (hidden or not r["about"]["hidden"])
        and (not favourites or r["about"]["favourite"])
        and (tag is None or tag.strip().casefold() in (t.casefold() for t in r["about"]["tags"]))
        and found(r, words)
    ]


def in_words(about: dict) -> list[str]:
    """What is written about a run in lines, for the command line and the model card."""
    mark = {k: " (written by an assistant)" if k in about["by_assistant"] else "" for k in WORDS}
    lines = [f"Note{mark['note']}: {about['note']}"] if about["note"] else []
    lines += [f"Tags{mark['tags']}: {', '.join(about['tags'])}"] if about["tags"] else []
    return lines
