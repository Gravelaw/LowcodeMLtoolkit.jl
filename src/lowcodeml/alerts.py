"""Bad news about models in use, so that somebody hears of it who did not open the page.

The workbench shows how many models have an alert. On a schedule, `ithax-ml live --on-alert COMMAND` starts a command of
the user's own once per alert and gives it the verdict. The app itself sends nothing anywhere.
"""

from __future__ import annotations

import contextlib
import json
import os
import shlex
import subprocess
from datetime import UTC, datetime
from pathlib import Path

from . import registry, watch
from .portable import PipelineError
from .project import Store, now, read_json, write_json

WAIT_SECONDS = 30  # for the user's command
TOLD, KNOWN = "told.json", "verdict.json"  # beside the record: what was told, and the last verdict


def found_in(live: dict, quiet_days: int | None = None) -> list[dict]:
    """The alerts in a view of live use, each with its kind and what to say."""
    out = []
    if live["drift"] and live["drift"]["status"] == "alert":
        moved = [c["column"] for c in live["columns"] if c["status"] == "alert"]
        column = next((c for c in moved if c != "(prediction)"), None)
        named = f" {column} moved most." if column else " The answers moved." if moved else ""
        text = f"The rows since {live['drift']['from']} clearly differ from the training rows.{named}"
        out.append({"kind": "drift", "text": text})
    if live["accuracy"] and live["accuracy"]["status"] == "alert":
        text = "The model has been worse than in validation for two periods in a row."
        if live.get("chances"):
            text = f"The chances of the model are off. {live['chances']['words']}"
        out.append({"kind": "accuracy", "text": text})
    if quiet_days is not None and live["quiet_days"] >= quiet_days:
        last = f"since {live['last_day']}" if live["last_day"] else "while it was watched"
        out.append({"kind": "quiet", "text": f"Nobody has asked the model {last}."})
    return out


def _fine_again(live: dict, quiet_days: int | None) -> set[str]:
    """The kinds of alert that are over. A period without a verdict does not end an alert."""
    fine = {k for k in ("drift", "accuracy") if live[k] and live[k]["status"] == "ok"}
    if quiet_days is not None and live["quiet_days"] < quiet_days:
        fine.add("quiet")
    return fine


def tell(store: Store, live: dict, command: str, quiet_days: int | None = None) -> dict:
    """Start the command for alerts that it was not told yet. An alert counts as told only after the command ended
    well, so a command that fails is started again the next time. After an "ok" the same alert is news again."""
    folder = watch.live_folder(registry.resolve(store, live["model"]))
    path = folder / TOLD
    before = read_json(path)["kinds"] if path.is_file() else {}
    told = {k: v for k, v in before.items() if k not in _fine_again(live, quiet_days)}
    fresh = [a for a in found_in(live, quiet_days) if a["kind"] not in told]
    problem = None
    if fresh:
        problem = run_command(command, {"project": store.manifest()["name"], "alerts": fresh, **live})
        if problem is None:
            told |= {a["kind"]: now() for a in fresh}
    if told != before:
        folder.mkdir(parents=True, exist_ok=True)
        write_json(path, {"kinds": told})
    return {"told": [a["kind"] for a in fresh] if problem is None else [], "problem": problem}


def run_command(command: str, message: dict) -> str | None:
    """Start a command without a shell, with the message as JSON on its standard input. Returns what went wrong."""
    try:
        # Windows splits a command by itself.
        parts = command.strip() if os.name == "nt" else shlex.split(command)
    except ValueError as error:
        raise PipelineError(f"The command cannot be read: {error}.", "usage") from error
    if not parts:
        raise PipelineError("The command is empty.", "usage")
    sent = json.dumps(message, ensure_ascii=False, default=str).encode()
    try:
        done = subprocess.run(parts, input=sent, timeout=WAIT_SECONDS, check=False)
    except subprocess.TimeoutExpired:
        return f"it did not end within {WAIT_SECONDS} seconds"
    except OSError as error:
        return f"it cannot be started ({error.strerror or error})"
    return f"it ended with code {done.returncode}" if done.returncode else None


# ---- for the menu and the list of projects


def current(store: Store) -> list[dict]:
    """The models with an alert now. For each, the version in production counts, or the newest one that was watched."""
    watch.forget_old(store)
    out = []
    for model in registry.list_models(store):
        versions = [model["production"]] if model["production"] else [v["version"] for v in model["versions"]]
        watched = [v for v in versions if _marks(_folder(store, model["name"], v))]
        if watched and (alerts := _alerts(store, model["name"], watched[-1])):
            out.append({"model": model["name"], "version": watched[-1], "alerts": alerts})
    return out


def _folder(store: Store, name: str, version: int) -> Path:
    return watch.live_folder(store.path / "models" / name / f"{version:04d}")


def _marks(folder: Path) -> list:
    """What the verdict depends on: the files of the record, by name, size and time."""
    if not folder.is_dir():
        return []
    files = [p for p in sorted(folder.iterdir()) if watch.FILES.fullmatch(p.name)]
    return [[p.name, (s := p.stat()).st_size, s.st_mtime_ns] for p in files]


def _alerts(store: Store, name: str, version: int) -> list[dict]:
    """Worked out once per state of the record and day, because a long record takes seconds to read."""
    folder = _folder(store, name, version)
    today = datetime.fromtimestamp(watch.clock(), UTC).date().isoformat()
    mark = [today, watch.arrival(store, name), _marks(folder)]
    path = folder / KNOWN
    try:
        kept = read_json(path)
        if kept["of"] == mark:
            return kept["alerts"]
    except (OSError, ValueError, KeyError):
        pass  # not worked out yet
    found = found_in(watch.live_use(store, f"{name}@{version}"))
    with contextlib.suppress(OSError):  # a full disk: it is worked out again next time
        write_json(path, {"of": mark, "alerts": found})
    return found
