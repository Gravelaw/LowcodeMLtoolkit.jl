"""Finished trials of a tuning, written down at once, so that a crash or a stop does not lose them.

The first line says what was asked for. Then there is one line per round of a search, before its trials start, and one
per trial, also for those that were stopped or failed, so that a search can go on where it was (see `further`). A tuning
that reaches its end keeps its trials in the run, so then the file of a command is removed."""

from __future__ import annotations

import contextlib
import json
import shutil
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .project import Store

TRIALS = "trials.jsonl"  # in the folder of a job
ANSWERS = "answers"  # in the folder of a run: what each trial of a search said about the validation rows
FOLDER = "searches"  # in a project, for tunings that were not started as a job


class Kept:
    """Writes the trials of one tuning. `words` names the score for a person, `asked` holds what is needed to go on."""

    def __init__(self, store: Store, path: Path | None, metric: str, words: str, asked: dict | None = None):
        self.own = path is None  # a job keeps its file, because it is part of the job
        self.path = path or store.path / FOLDER / f"{datetime.now(UTC):%Y%m%d-%H%M%S-%f}.jsonl"
        self.head = {"metric": metric, "words": words, **(asked or {})}
        self.answers: Any = None  # keeps what the trials said, see `honest`
        self.clock: Callable[[], float] = lambda: 0.0  # how long the tuning has been going

    def add(self, entry: dict, model: str, loss: float | None = None) -> None:
        """A trial. Without `loss` it was stopped or failed."""
        plain = {k: v for k, v in entry.items() if k != "error"}
        self._write({**plain, "model": model, "loss": loss, "after": round(self.clock(), 3)})

    def round(self, one: dict) -> None:
        """The trials that a search is about to try."""
        self._write({"round": one})

    def _write(self, line: dict) -> None:
        new = not self.path.exists()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.path, "a", encoding="utf-8") as file:
            for one in (self.head, line) if new else (line,):
                file.write(json.dumps(one, ensure_ascii=False, default=str) + "\n")

    def done(self) -> None:
        if self.own:
            remove(self.path)


def remove(path: Path) -> None:
    with contextlib.suppress(OSError):
        path.unlink(missing_ok=True)
    shutil.rmtree(answers_of(path), ignore_errors=True)


def answers_of(path: Path) -> Path:
    """The folder with what the trials in this file said."""
    return path.with_suffix(".answers")


def lines_of(path: Path) -> list[dict]:
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    found = []
    for line in lines:
        with contextlib.suppress(ValueError):  # the last line may be cut in the middle
            found.append(json.loads(line))
    return found


def read(path: Path) -> dict | None:
    """How many trials a tuning had finished and which one was best, or None when there is nothing."""
    found = lines_of(path)
    head, trials = found[0] if found else {}, [t for t in found[1:] if t.get("loss") is not None]
    if not trials:
        return None
    best = dict(min(trials, key=lambda t: t["loss"]))
    if "target.scale" in (best.get("prep") or {}):  # a setting of its own when it is used again
        best["prep"] = {k: v for k, v in best["prep"].items() if k != "target.scale"}
        if (scale := min(trials, key=lambda t: t["loss"])["prep"]["target.scale"]) != "none":
            best["target_scale"] = scale
    many = "1 trial was finished" if len(trials) == 1 else f"{len(trials)} trials were finished"
    said = f"{many} before. The best one has {head['words']} {best['mean']:.4g}."
    best = {
        k: v
        for k, v in best.items()
        if k in ("trial", "model", "params", "prep", "target_scale", "mean", "sd")
    }
    more = {"goes_on": True} if head.get("search") else {}  # only a search has an order to go on in
    return {"trials": len(trials), "metric": head["metric"], "best": best, "said": said, **more}


def unfinished(store: Store) -> list[dict]:
    """Tunings from the command line or from Python that never came to an end."""
    out = []
    for path in sorted((store.path / FOLDER).glob("*.jsonl")):
        if found := read(path):
            out.append({"file": str(path), **found})
    return out
