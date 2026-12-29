"""A project whose changes are made ready out of sight, and put in place in one step or not at all.

Rows of tables never change in their place: a new version is a new folder, and `project.toml` names the one in use. So
all that makes tables can work on a `Draft` as it is. It reads like the project, writes its files where they belong,
and keeps the changed list of tables in memory. `place` then names the new versions in one change of the real
`project.toml`. A stop at any moment before that leaves every table as it was.
"""

from __future__ import annotations

import copy
from collections.abc import Callable, Iterable
from typing import Any

from . import data as tables
from .portable import PipelineError
from .project import Store, file_lock


class Draft(Store):
    """`start` is the manifest at the beginning, `now` the one with all changes so far. `made` holds the versions of
    tables that came up on the way: whoever throws a draft away can delete those that nothing else uses. `note` hears of them at once, in case the program is stopped."""

    sets_aside = True

    def __init__(self, store: Store, note: Callable[[set[str]], None] | None = None):
        self.start = store.manifest()
        self.now = copy.deepcopy(self.start)
        super().__init__(store.path)
        self.made: set[str] = set()
        self.note = note
        self.events: list[tuple[str, dict]] = []

    def manifest(self) -> dict:
        return copy.deepcopy(self.now)

    def update(self, change: Callable[[dict], None], revision: int | None = None) -> dict:
        with file_lock(self.path / ".lock"):  # a clean-up looks under the same lock
            manifest = self.manifest()
            if revision is not None and revision != manifest["revision"]:
                raise PipelineError("The project changed since you loaded it. Reload and try again.", "stale")
            before = {e["snapshot"] for e in manifest["tables"].values()}
            change(manifest)
            manifest["revision"] += 1
            self.made |= {e["snapshot"] for e in manifest["tables"].values()} - before
            self.now = manifest
        if self.note:
            self.note(self.made)
        return self.manifest()

    def coming(self, snapshot: str) -> None:
        if self.note:
            self.note({snapshot})

    def audit(self, event: str, **detail: Any) -> dict:
        self.events.append((event, detail))
        return {}

    def audit_log(self) -> list[dict]:
        return [*super().audit_log(), *({"event": event, **detail} for event, detail in self.events)]

    def place(
        self, store: Store, names: Iterable[str], also: Callable[[dict], None] | None = None, **detail: Any
    ) -> None:
        """Put these tables in place, all in one change, then write the log. Refused when one of them was changed, or
        its test rows were set aside, since the draft began. `also` changes more of the manifest in the same step, or
        refuses. `detail` is added to each line of the log."""
        names = list(names)

        def change(manifest: dict) -> None:
            locked, before = tables.locks(manifest), tables.locks(self.start)
            for name in names:
                if manifest["tables"].get(name) != self.start["tables"].get(name):
                    raise PipelineError(
                        f"{name} was changed while the new rows were made ready, so nothing was replaced. Update again.",
                        "changed",
                    )
                if locked.get(name) != before.get(name):
                    raise PipelineError(
                        f"Test rows of {name} were set aside while the new rows were made ready, so nothing was "
                        "replaced.",
                        "changed",
                    )
            manifest["tables"] |= {name: self.now["tables"][name] for name in names}
            if also:
                also(manifest)

        store.update(change)
        for event, more in self.events:
            store.audit(event, **more, **detail)
