"""Finished trials of a tuning, written down at once, so that a crash or a stop does not lose them.

One line per trial. A tuning that reaches its end keeps its trials in the run, so then the file of a command is removed."""

from __future__ import annotations

import contextlib
import json
from datetime import UTC, datetime
from pathlib import Path

from .project import Store

TRIALS = "trials.jsonl"  # in the folder of a job
FOLDER = "searches"  # in a project, for tunings that were not started as a job


class Kept:
    """Writes the trials of one tuning. `words` names the score for a person."""

    def __init__(self, store: Store, path: Path | None, metric: str, words: str):
        self.own = path is None  # a job keeps its file, because it is part of the job
        self.path = path or store.path / FOLDER / f"{datetime.now(UTC):%Y%m%d-%H%M%S-%f}.jsonl"
        self.head = {"metric": metric, "words": words}

    def add(self, entry: dict, model: str, loss: float) -> None:
        line = {"trial": entry["trial"], "model": model, "params": entry["params"], "prep": entry.get("prep")}
        if "target.scale" in (line["prep"] or {}):  # a setting of its own when it is used again
            line["prep"] = {k: v for k, v in line["prep"].items() if k != "target.scale"}
            if (scale := entry["prep"]["target.scale"]) != "none":
                line["target_scale"] = scale
        line |= {"mean": entry["mean"], "sd": entry["sd"], "loss": loss}
        new = not self.path.exists()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.path, "a", encoding="utf-8") as file:
            for one in (self.head, line) if new else (line,):
                file.write(json.dumps(one, ensure_ascii=False, default=str) + "\n")

    def done(self) -> None:
        if self.own:
            with contextlib.suppress(OSError):
                self.path.unlink(missing_ok=True)


def read(path: Path) -> dict | None:
    """How many trials a tuning had finished and which one was best, or None when there is nothing."""
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None
    found = []
    for line in lines:
        with contextlib.suppress(ValueError):  # the last line may be cut in the middle
            found.append(json.loads(line))
    if len(found) < 2:
        return None
    head, trials = found[0], found[1:]
    best = min(trials, key=lambda t: t["loss"])
    many = "1 trial was finished" if len(trials) == 1 else f"{len(trials)} trials were finished"
    said = f"{many} before. The best one has {head['words']} {best['mean']:.4g}."
    best = {k: v for k, v in best.items() if k != "loss"}
    return {"trials": len(trials), "metric": head["metric"], "best": best, "said": said}


def unfinished(store: Store) -> list[dict]:
    """Tunings from the command line or from Python that never came to an end."""
    out = []
    for path in sorted((store.path / FOLDER).glob("*.jsonl")):
        if found := read(path):
            out.append({"file": str(path), **found})
    return out
