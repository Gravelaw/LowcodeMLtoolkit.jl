"""The model that a running service or stream answers with. Started for production, it goes along when somebody
promotes another version or rolls back. Started for a fixed version or a packaged file, it never changes. A version that
is taken out of use stops answering, also where it was fixed; only a copied file cannot know."""

from __future__ import annotations

import contextlib
import sys
import threading
import time
from collections.abc import Iterator
from pathlib import Path

from . import versions
from .portable import PipelineError
from .project import read_json
from .registry import OpenBundle
from .scoring import Scorer
from .watch import live_folder, recorder_for

CHECK_SECONDS = 2.0  # how often production is looked at
RETRY_SECONDS = 60.0  # how long a version that could not be opened is left alone


class InUse:
    """One version, open and checked, with the record of its use."""

    def __init__(
        self,
        path: Path,
        allow_code: bool,
        watch: str | Path | bool,
        follows: bool,
        asked: tuple = (None, None),
    ):
        self.path, self.bundle = path, OpenBundle(path, allow_code=allow_code)
        self.manifest, self.scorer = self.bundle.manifest, self.bundle.scorer.ask(*asked)
        self.version = self.scorer.version
        self.names = {"name": self.scorer.name, "version": self.version}
        self.names |= {"run": self.manifest["run"], "sha256": self.scorer.sha256}
        self.recorder = None
        if watch:
            where = None if watch is True else Path(watch)
            if where and follows and _holds_another(where, self.scorer):
                where /= (
                    path.name
                )  # a folder holds the record of one version, so the next one gets its own inside
            self.recorder = recorder_for(path, where, self.bundle)
        self.users, self.ended = 0, False


def _holds_another(folder: Path, scorer: Scorer) -> bool:
    mark = folder / "model.json"
    return mark.is_file() and read_json(mark)["sha256"] != scorer.sha256


class Follower:
    """`use()` gives the version to answer with. A version that is replaced stays open until its last answer is given.
    When the new one cannot be opened, the old one goes on, and `waiting` is the version that production has."""

    def __init__(
        self,
        path: str | Path,
        *,
        follow: bool = False,
        allow_code: bool = False,
        watch: str | Path | bool = False,
        since: str | None = None,
        ahead: float | None = None,
    ):
        self.path, self.follows = Path(path), follow
        self._options = (allow_code, watch, follow, (since, ahead))
        self._now = InUse(self.path, *self._options)
        self.waiting: int | None = None
        self._pointer = self.path.parent / "production.json"
        self._seen: tuple | None = None
        self._looked = self._retry = float("-inf")
        self._lock, self._looking = threading.Lock(), threading.Lock()
        self._end, self._thread = threading.Event(), None
        self._earlier: dict[Path, Scorer] = {}
        self._closing: list[threading.Thread] = []
        self._in_project = self.path.is_dir() and versions.is_version(self.path.resolve())
        self.withdrawn = versions.withdrawn(self.path) if self._in_project else None  # what to say, or None

    @property
    def now(self) -> InUse:
        return self._now

    @contextlib.contextmanager
    def use(self, *, to_answer: bool = True) -> Iterator[InUse]:
        """`to_answer` is refused for a version that was taken out of use. Its record still takes outcomes."""
        if to_answer and self.withdrawn:
            raise PipelineError(self.withdrawn, "withdrawn")
        with self._lock:
            mine = self._now
            mine.users += 1
        try:
            yield mine
        finally:
            with self._lock:
                mine.users -= 1
                last = mine.ended and not mine.users
            if (
                last and mine.recorder
            ):  # writing the rest of the record can take long, and the last answer waits
                closing = threading.Thread(target=mine.recorder.close)
                self._closing.append(closing)
                closing.start()

    def look(self) -> bool:
        """Go along with production, at most every few seconds. True when another version answers from now on."""
        if not self._in_project:
            return False
        with self._looking:
            if time.monotonic() - self._looked < CHECK_SECONDS:
                return False
            self._looked = time.monotonic()
            self._look_at_use()
            if not self.follows:
                return False
            try:
                found = self._pointer.stat()
                mark = (found.st_mtime_ns, found.st_size, found.st_ino)
                if mark == self._seen and (self.waiting is None or self._looked < self._retry):
                    return False
                version = read_json(self._pointer)["production"]
            except (OSError, ValueError, KeyError):
                return False  # for example a network drive that is away: look again later
            self._seen = mark
            if version is None or version == self._now.version:
                self.waiting = None
                return False
            try:
                new = InUse(self._pointer.parent / f"{version:04d}", *self._options)
            except Exception as error:  # whatever is wrong with the new version, the old one still answers
                if self.waiting != version:
                    _say(
                        f"Version {version} cannot be opened, so version {self._now.version} goes on: {error}"
                    )
                self.waiting, self._retry = version, self._looked + RETRY_SECONDS
                return False
            self._change_to(new)
            return True

    def _look_at_use(self) -> None:
        """Whether the version that answers was taken out of use, or put back."""
        try:
            said = versions.withdrawn(self._now.path)
        except (OSError, ValueError, KeyError):
            return  # a network drive that is away changes nothing
        if said != self.withdrawn:
            _say(f"{said} No more answers." if said else f"Version {self._now.version} answers again.")
            self.withdrawn = said

    def _change_to(self, new: InUse) -> None:
        with self._lock:
            old, self._now, self.waiting, self.withdrawn = self._now, new, None, None
            old.ended = True
            idle = not old.users
        if idle and old.recorder:
            old.recorder.close()
        _say(f"{new.names['name']} now answers with version {new.version}, no longer with {old.version}.")

    def start(self) -> None:
        """Look at the project in the background, so that no answer waits while a version is opened."""
        if self._in_project and self._thread is None:
            self._thread = threading.Thread(target=self._run, daemon=True)
            self._thread.start()

    def _run(self) -> None:
        while not self._end.wait(CHECK_SECONDS):
            self.look()

    def close(self) -> None:
        self._end.set()
        if self._thread:
            self._thread.join()
        with self._lock:
            self._now.ended = True
            idle = not self._now.users
        if idle and self._now.recorder:
            self._now.recorder.close()
        for one in self._closing:
            one.join()

    def earlier(self) -> list[tuple[Path, Scorer]]:
        """Other versions with a record of their use: an outcome can belong to an answer from before the change."""
        if not self.follows or self._options[1] is not True:
            return []
        now = self._now
        for folder in sorted(self.path.parent.glob("[0-9]*")):
            watched = folder != now.path and (live_folder(folder) / "model.json").is_file()
            if watched and folder not in self._earlier:
                with contextlib.suppress(
                    PipelineError
                ):  # its files were changed: `live --outcomes` says more
                    self._earlier[folder] = Scorer(folder, now.names["name"], allow_code=self._options[0])
        return [(live_folder(f), scorer) for f, scorer in self._earlier.items() if f != now.path]


def _say(words: str) -> None:
    print(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {words}", file=sys.stderr, flush=True)
