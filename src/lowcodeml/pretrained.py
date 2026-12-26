"""The pretrained forecaster: one copy of its weights on this computer, outside the projects.

Nothing is fetched before somebody says yes. The app holds the size and the checksum of the file, and uses no other one.
A run stores the checksum. Registered versions and exports take a copy of the weights and the licence along."""

from __future__ import annotations

import os
import shutil
import tempfile
import threading
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

from . import portable_chronos as engine
from .own_code import home_folder
from .portable import PipelineError

NAME = "chronos-3-synth-tiny"
MODELS: dict[str, dict[str, Any]] = {
    NAME: {
        "label": "Chronos-3 Synth, tiny",
        "by": "Amazon",
        "licence": "Apache 2.0",
        "url": "https://huggingface.co/amazon/chronos-3-synth-tiny/resolve/main/model.safetensors",
        "page": "https://huggingface.co/amazon/chronos-3-synth-tiny",
        "bytes": 49_500_804,
        "sha256": "35d8fe88bbbe1e0e48ff32dafc9b1934daf24fb50c844c852b7d250cc10dea73",
        # From the settings file beside the weights. They are part of the app, so nobody can change them alone.
        "config": {
            "patch": 16, "width": 384, "heads": 8, "head_size": 64, "layers": 4, "small": 1e-6, "turns": 10_000.0,
            "time_scale": 8192, "usual_lines": 129, "usual_rows": 16,
            "levels": [0.001, 0.005, *(round(i / 100, 2) for i in range(1, 100)), 0.995, 0.999],
        },
    }
}  # fmt: skip
ASK = "This downloads about {size} MB from huggingface.co, once. Your data stays here. Made by {by}, licence {licence}. "
ASK += "The calculation in this app has not been compared with the official package yet."
_doing: dict[str, int] = {}
_one = threading.Lock()


def check_name(name: str) -> dict:
    if name not in MODELS:
        raise PipelineError(
            f"There is no pretrained model '{name}'. There is: {', '.join(MODELS)}.", "not_found"
        )
    return MODELS[name]


def folder(name: str = NAME) -> Path:
    return home_folder() / "pretrained" / name


def question(name: str = NAME) -> str:
    one = check_name(name)
    return ASK.format(size=round(one["bytes"] / 1e6), by=one["by"], licence=one["licence"])


def licence() -> str:
    return (Path(__file__).parent / engine.LICENCE).read_text(encoding="utf-8")


def state() -> list[dict]:
    """Each pretrained model, and whether it is on this computer."""
    out = []
    for name, one in MODELS.items():
        path = folder(name) / engine.WEIGHTS
        here = path.is_file()
        out.append(
            {
                "name": name,
                **{k: one[k] for k in ("label", "by", "licence", "bytes", "sha256", "page")},
                "here": here,
                "changed": here and path.stat().st_size != one["bytes"],
                "folder": str(folder(name)),
                "question": question(name),
                "received": _doing.get(name),
            }
        )
    return out


def ready(name: str = NAME) -> dict:
    """What a forecast has to remember about the model. Refuses when the weights are missing or changed."""
    one, place = check_name(name), folder(name)
    path = place / engine.WEIGHTS
    if not path.is_file():
        raise PipelineError(
            f"The pretrained model is not on this computer yet. {question(name)} Get it on the Model page, or with "
            f"ithax-ml models get {name} --yes.",
            "not_downloaded",
        )
    if engine.checksum(path) != one["sha256"]:
        raise PipelineError(
            f"{path} was changed, so it is not used. Remove it and get it again: ithax-ml models remove {name}.",
            "changed",
        )
    look_here()
    return {"name": name, "sha256": one["sha256"], "config": one["config"]}


def look_here(*more: Path) -> None:
    """Tell the engine where weights can be: beside a model, or in the folder of the app."""
    for place in (*more, *(folder(name) for name in MODELS)):
        if place not in engine.PLACES:
            engine.PLACES.append(place)


def _take(name: str, write: Callable[[Any], None]) -> dict:
    """Write the file out of sight, check it, and only then put it in its place."""
    one, home = check_name(name), folder(name)
    home.mkdir(parents=True, exist_ok=True)
    handle, work = tempfile.mkstemp(dir=home, suffix=".part")
    try:
        with os.fdopen(handle, "wb") as out:
            write(out)
        found = engine.checksum(Path(work))
        if found != one["sha256"]:
            raise PipelineError(
                f"This is not the file of {one['label']}. Its checksum is {found[:12]}…, and it should be "
                f"{one['sha256'][:12]}… Nothing was kept.",
                "changed",
            )
        os.replace(work, home / engine.WEIGHTS)
    finally:
        Path(work).unlink(missing_ok=True)
    (home / engine.LICENCE).write_text(licence(), encoding="utf-8")
    return next(s for s in state() if s["name"] == name)


def get(
    name: str = NAME, yes: bool = False, progress: Callable[[str, float | None], None] | None = None
) -> dict:
    """Download a pretrained model once. `yes` says that somebody agreed; without it nothing leaves this computer."""
    one = check_name(name)
    if not yes:
        raise PipelineError(f"{question(name)} Say yes to go on.", "confirm")
    if not _one.acquire(blocking=False):
        raise PipelineError("It is being downloaded already.", "locked")

    def fetch(out: Any) -> None:
        with urllib.request.urlopen(urllib.request.Request(one["url"]), timeout=60) as answer:
            while part := answer.read(1 << 20):
                _doing[name] += len(part)
                if _doing[name] > one["bytes"]:
                    raise PipelineError("The file is larger than it should be. Nothing was kept.", "changed")
                out.write(part)
                if progress:
                    progress("Downloading the pretrained model", _doing[name] / one["bytes"])

    _doing[name] = 0
    try:
        return _take(name, fetch)
    except OSError as error:
        raise PipelineError(
            f"The download did not work: {getattr(error, 'reason', error)}. You can also get model.safetensors from "
            f"{one['page']} on another computer, and take that file here.",
            "offline",
        ) from error
    finally:
        _doing.pop(name, None)
        _one.release()


def add_file(path: str | Path, name: str = NAME) -> dict:
    """Use a file that somebody downloaded in another way. Only the very same file is taken."""
    source = Path(path)
    if source.is_dir():
        source = source / "model.safetensors"
    if not source.is_file():
        raise PipelineError(f"There is no file {source}.", "not_found")
    with open(source, "rb") as handle:
        return take(name, handle)


def take(name: str, handle: Any) -> dict:
    """The same with a file that is open already."""
    return _take(name, lambda out: shutil.copyfileobj(handle, out))


def remove(name: str = NAME) -> dict:
    """Delete the weights from this computer. Registered versions and exports keep their copy, runs need it again."""
    check_name(name)
    if folder(name).is_dir():
        shutil.rmtree(folder(name))
    engine._read.pop(MODELS[name]["sha256"], None)
    return {"removed": name}


def used_by(model: dict) -> dict | None:
    """The pretrained part of a fitted model, also inside an average."""
    parts = [model, *(m["model"] for m in model.get("members") or [] if isinstance(m.get("model"), dict))]
    return next((p for p in parts if p.get("kind") == "pretrained"), None)


def pack(model: dict, target: Path) -> list[str]:
    """Copy the weights and the licence beside a model that leaves the project. Returns the names of the files."""
    if not (part := used_by(model)):
        return []
    look_here()
    path = engine.find(part["sha256"])
    if path is None:
        ready(part["name"])
        raise PipelineError("The weights of this model are not on this computer.", "not_downloaded")
    shutil.copyfile(path, target / engine.WEIGHTS)
    (target / engine.LICENCE).write_text(licence(), encoding="utf-8")
    return [engine.WEIGHTS, engine.LICENCE]
