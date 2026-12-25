"""The project folder: numbered folders and the log keep every result, also under load or after a crash."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from lowcodeml.project import Store


@pytest.fixture
def store(tmp_path):
    return Store.create(tmp_path / "demo")


def test_no_finished_folder_is_lost_when_many_finish_together(store):
    def build(number: int) -> None:
        with Store(store.path).new_folder("runs") as work:
            (work / "n.txt").write_text(str(number))

    with ThreadPoolExecutor(8) as pool:
        list(pool.map(build, range(200)))
    folders = sorted((store.path / "runs").iterdir())
    assert [f.name for f in folders] == [f"{i:04d}" for i in range(1, 201)]
    assert {(f / "n.txt").read_text() for f in folders} == {str(i) for i in range(200)}


def test_the_log_survives_line_separators_and_a_torn_last_line(store):
    store.audit("note", text="fix\u2028release\u0085")
    path = store.path / "audit.jsonl"
    with open(path, "a") as handle:
        handle.write('{"time": "2026')
    assert store.audit_log()[-1]["text"] == "fix\u2028release\u0085"
    assert store.audit_intact()
    store.audit("next")
    assert [e["event"] for e in store.audit_log()] == ["project created", "note", "next"]
    assert store.audit_intact()


def test_a_project_opens_while_windows_holds_its_file(store, monkeypatch):
    """While another request saves project.toml, Windows refuses to read it for a moment."""
    real, refused = Path.read_text, []

    def busy(path, *args, **kwargs):
        if path.name == "project.toml" and len(refused) < 2:
            refused.append(path)
            raise PermissionError(13, "Permission denied")
        return real(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", busy)
    assert Store(store.path).manifest()["name"] == "demo" and len(refused) == 2
