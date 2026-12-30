"""Work on a large table in a process of its own, so that too little memory ends that process and not the app."""

from __future__ import annotations

import pickle
import subprocess
import sys

from . import data, jobs, passwords
from .portable import PipelineError
from .project import Store

TOO_MUCH = 86  # how the process ends when the work needs more memory than it may have
_SHORT = (
    "This table is too large for the memory of this computer with this change. Use fewer columns or rows."
)


def view(store: Store, table: str, steps: list[dict]) -> None:
    """Make the working copy of a table with these steps."""
    asked = pickle.dumps((store.path, table, store.table_entry(table), steps))
    done = subprocess.run(
        [sys.executable, "-P", "-m", "lowcodeml.apart"],
        input=asked,
        capture_output=True,
        env={**passwords.clean_environment(), jobs.MEMORY_LIMIT: str(jobs.most_memory())},
        check=False,
    )
    if done.returncode == 0:
        return
    if done.returncode == 1 and done.stdout:
        text, code, details = pickle.loads(done.stdout)
        raise PipelineError(text, code, details)
    raise PipelineError(_SHORT, "memory")


def _work() -> int:
    path, table, entry, steps = pickle.loads(sys.stdin.buffer.read())
    try:
        with jobs.limited(lambda _: None, TOO_MUCH):
            data._view(data._As(Store(path), table, entry), table, steps)
    except PipelineError as error:
        sys.stdout.buffer.write(pickle.dumps((str(error), error.code, error.details)))
        return 1
    except MemoryError:
        return TOO_MUCH
    return 0


if __name__ == "__main__":
    sys.exit(_work())
