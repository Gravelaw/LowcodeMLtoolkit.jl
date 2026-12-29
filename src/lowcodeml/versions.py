"""What is known about the versions of a model that did not come with them: taken out of use, or added from a file.

A version itself never changes. So this lies beside it, in one small file per model, where running services and streams
read it as well.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from .portable import PipelineError
from .project import now, read_json, write_json

STATES = "states.json"


def is_version(folder: Path) -> bool:
    """A numbered version in a project, not a file or folder that was copied elsewhere."""
    return folder.name.isdigit() and folder.parent.parent.name == "models"


def states(home: Path) -> dict[str, dict]:
    path = home / STATES
    return read_json(path) if path.is_file() else {}


def state(folder: Path) -> dict:
    return states(folder.parent).get(str(int(folder.name)), {}) if is_version(folder.resolve()) else {}


def keep(folder: Path, **changes: dict | None) -> None:
    """Change what is known about one version; None takes something away. The caller holds the lock of the model."""
    known = states(folder.parent)
    mine = {k: v for k, v in {**state(folder), **changes}.items() if v is not None}
    known.pop(str(int(folder.name)), None)
    write_json(folder.parent / STATES, {**known, **({str(int(folder.name)): mine} if mine else {})})


def deleted(folder: Path) -> bool:
    """Its files were deleted to free disk space. Its number and its model card stay."""
    return not (folder / "model.json").is_file()


def name_of(folder: Path, manifest: dict) -> str:
    """What a model is called here. One that was added from a file can have another name than in its own project."""
    folder = folder.resolve()
    return folder.parent.name if is_version(folder) else manifest["name"]


def withdrawn(folder: Path) -> str | None:
    """That a version was taken out of use and when, or None. The reason stays in the project: whoever asks a service
    can be a stranger."""
    if not (known := state(folder).get("withdrawn")):
        return None
    day = datetime.fromisoformat(known["time"])
    return (
        f"Version {int(folder.name)} of {folder.resolve().parent.name} was taken out of use on "
        f"{day.day} {day:%B %Y}."
    )


def refuse_withdrawn(folder: Path) -> None:
    if said := withdrawn(folder):
        why = state(folder)["withdrawn"]["reason"]
        raise PipelineError(
            f"{said} The reason: {why.rstrip('.')}. Use another version, or put it back.", "withdrawn"
        )


def mark(by: str, reason: str, **more: object) -> dict:
    return {"time": now(), "by": by, "reason": reason, **more}
