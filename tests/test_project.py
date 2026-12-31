"""The project folder: numbered folders and the log keep every result, also under load or after a crash."""

import os
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path, PurePosixPath

import pytest

import lowcodeml as lc
from lowcodeml import project
from lowcodeml.actions import run_action
from lowcodeml.draft import Draft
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


def test_a_kept_text_never_hides_a_change(store):
    """Two saves of the same length within a moment look the same on drives with a coarse clock."""
    path = store.path / "project.toml"
    first = store.manifest()
    first["tables"]["mine"] = {}
    assert store.manifest()["tables"] == {}  # what one caller does to its copy, no other sees
    text = path.read_text(encoding="utf-8")
    same = path.stat()
    path.write_text(text.replace("analysis", "analysiz"), encoding="utf-8")
    os.utime(path, ns=(same.st_atime_ns, same.st_mtime_ns))
    assert store.manifest()["task"] == "analysiz"
    old = time.time() - 60
    os.utime(path, (old, old))
    assert store.manifest()["task"] == "analysiz"
    store.update(lambda m: m.update(task="regression"))
    assert Store(store.path).manifest()["task"] == "regression"


def test_a_windows_drive_under_linux_is_noticed(tmp_path, monkeypatch):
    mounts = tmp_path / "mounts"
    mounts.write_text(
        "/dev/sdc / ext4 rw 0 0\nC:\\134 /mnt/c 9p rw 0 0\nD: /mnt/my\\040disk drvfs rw 0 0\n",
        encoding="utf-8",
    )

    def slow(folder: str) -> bool:
        return project.slow_drive(PurePosixPath(folder), mounts)

    monkeypatch.setattr(project, "Path", PurePosixPath)
    monkeypatch.setattr(project.platform, "release", lambda: "5.15.167.4-microsoft-standard-WSL2")
    assert slow("/mnt/c/Users/me/projects") and slow("/mnt/my disk/work")
    assert not slow("/home/me/projects") and not slow("/mnt/cd")
    monkeypatch.setattr(project.platform, "release", lambda: "6.8.0-generic")
    assert not slow("/mnt/c/Users/me/projects")


def test_the_log_has_trainings_predictions_and_a_new_purpose(split, csv, tmp_path):
    split.train("logistic")
    split.predict(1, csv, tmp_path / "out.csv")
    run_action(split.store, "task", {"task": "analysis"})
    events = {e["event"]: e for e in split.store.audit_log()}
    assert events["model trained"]["run"] == "0001" and events["model trained"]["model"] == "logistic"
    assert (events["rows scored"]["model"], events["rows scored"]["rows"]) == ("run 0001", 400)
    assert events["purpose changed"]["before"] == "classification"


def test_what_is_read_of_a_project_can_be_changed_without_changing_the_project(tmp_path):
    (tmp_path / "t.csv").write_text("a,b\n1,x\n2,y\n")
    p = lc.create(tmp_path / "p")
    p.add(tmp_path / "t.csv", "t")
    p.roles("t", a="id")
    for store in (p.store, draft := Draft(p.store)):
        store.table_entry("t")["roles"]["b"] = "target"
        store.manifest()["tables"].clear()
        assert store.table_entry("t")["roles"] == store.manifest()["tables"]["t"]["roles"] == {"a": "id"}
    draft.update(lambda manifest: manifest["tables"]["t"]["roles"].update(b="target"))
    assert draft.table_entry("t")["roles"] == {"a": "id", "b": "target"}
    assert p.store.table_entry("t")["roles"] == {"a": "id"}
