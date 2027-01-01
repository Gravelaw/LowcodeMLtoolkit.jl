"""Which checks on main a newer commit stops: .github/stop_older.py."""

import importlib.util
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parent.parent / ".github" / "stop_older.py"


@pytest.fixture
def made(tmp_path, monkeypatch):
    found = importlib.util.spec_from_file_location("stop_older", SCRIPT)
    script = importlib.util.module_from_spec(found)
    found.loader.exec_module(script)
    monkeypatch.chdir(tmp_path)
    subprocess.run(["git", "init", "-q"], check=True)

    def commit(version: str, heading: str) -> str:
        Path("pyproject.toml").write_text(f'[project]\nversion = "{version}"\n', encoding="utf-8")
        Path("CHANGELOG.md").write_text(f"# Changelog\n\n## {heading}\n\nText.\n", encoding="utf-8")
        script.git("add", ".")
        who = ("-c", "user.name=Test", "-c", "user.email=test@example.com", "-c", "commit.gpgsign=false")
        script.git(*who, "commit", "-q", "--allow-empty", "-m", "One")
        return script.git("rev-parse", "HEAD")

    return script, commit


def test_only_runs_of_commits_before_are_stopped(made):
    script, commit = made
    first, second, third = (commit("1.0b2", "1.0b2 (soon)") for _ in range(3))
    runs = [{"id": i, "head_sha": sha} for i, sha in enumerate([first, second, third, "0" * 40])]
    assert [run["id"] for run in script.older(runs, second)] == [0]
    assert [run["id"] for run in script.older(runs, "HEAD")] == [0, 1]


def test_a_release_without_its_tag_keeps_all_checks(made):
    script, commit = made
    assert not script.release_waits(commit("1.0b2", "1.0b2 (soon)"))
    ready = commit("1.0b2", "1.0b2")
    assert script.release_waits(ready)
    script.git("tag", "v1.0b2")
    assert not script.release_waits(ready)
