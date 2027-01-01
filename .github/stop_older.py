"""Stop the checks of older commits on main. newest.yml runs this after a push with code.

Nothing is stopped while a release is being prepared: its text is finished, but its tag is not set yet.
"""

import json
import os
import re
import subprocess
import tomllib


def git(*words: str) -> str:
    return subprocess.run(["git", *words], check=True, capture_output=True, encoding="utf-8").stdout.strip()


def release_waits(commit: str) -> bool:
    """Whether the changelog of this commit names its version without "(soon)", and no tag has that version."""
    version = tomllib.loads(git("show", f"{commit}:pyproject.toml"))["project"]["version"]
    finished = re.search(rf"^## {re.escape(version)}\s*$", git("show", f"{commit}:CHANGELOG.md"), re.M)
    return bool(finished) and not git("tag", "--list", f"v{version}")


def older(runs: list[dict], commit: str) -> list[dict]:
    """The runs of commits that came before this one. One that came after it stays, in whatever order they start."""
    before = set(git("rev-list", commit).splitlines()) - {git("rev-parse", commit)}
    return [run for run in runs if run["head_sha"] in before]


def main() -> None:
    if any(release_waits(commit) for commit in (os.environ["BEFORE"], "HEAD")):
        print("A release is being prepared, so all checks go on.")
        return
    place = f"repos/{os.environ['GITHUB_REPOSITORY']}/actions"
    runs = []
    for status in ("queued", "in_progress", "pending", "waiting"):
        asked = f"{place}/workflows/ci.yml/runs?branch=main&event=push&per_page=100&status={status}"
        found = subprocess.run(["gh", "api", asked], check=True, capture_output=True, encoding="utf-8").stdout
        runs += json.loads(found)["workflow_runs"]
    for run in older(runs, "HEAD"):
        # A run that ended a moment ago can't be stopped any more, and that is fine.
        done = subprocess.run(
            ["gh", "api", "-X", "POST", f"{place}/runs/{run['id']}/cancel"], capture_output=True
        )
        print(run["id"], run["head_sha"][:8], "not stopped" if done.returncode else "stopped")


if __name__ == "__main__":
    main()
