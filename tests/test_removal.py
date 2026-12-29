"""Deleting a whole project: only what the app made goes, never through a link, all of it or nothing."""

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
from conftest import people
from fastapi.testclient import TestClient

import lowcodeml as lc
from lowcodeml import keep_running, record_keys, removal, schedule, versions
from lowcodeml import project as folders
from lowcodeml.api import Workspace, create_app
from lowcodeml.cli import main
from lowcodeml.portable import PipelineError
from lowcodeml.project import FileOpen, Store, write_json

SOURCES = Path(removal.__file__).parent


@pytest.fixture
def full(split):
    """A project with runs, a live model, an export and a report."""
    split.train("logistic")
    split.register(1, "churn", meant_for="tests", not_meant_for="use", contact="nobody")
    split.save_file("people", "people.csv")
    return split


def linked(link: Path, target: Path) -> None:
    if os.name == "nt":  # needs no rights, unlike a symbolic link
        subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], check=True, capture_output=True)
    else:
        link.symlink_to(target, target_is_directory=True)


def test_every_place_in_a_project_is_known():
    """A new file or folder has to be named in removal.py, else it would be left behind."""
    text = "".join(p.read_text(encoding="utf-8") for p in SOURCES.glob("*.py"))
    named = set(re.findall(r"(?:store|project|self|home)\.path / \"([^\"]+)\"", text))
    named |= {record_keys.IN_PROJECT, versions.STATES}
    named |= set(re.findall(r"new_folder\(f?\"(\w+)", text))
    own_code = {"steps.py", "metrics.py", versions.STATES}  # the last lies in the folder of a model
    assert removal._made("models", SOURCES) is False
    unknown = {
        n
        for n in named - own_code
        if n not in {*removal.FILES, *removal.FOLDERS} and not removal.LOCKS.fullmatch(n)
    }
    assert len(named) > 25
    assert unknown == set()


def test_a_project_goes_with_all_that_the_app_made(full, csv):
    folder = full.store.path
    found = removal.before_deleting(full.store)
    assert found["stays"] == [] and found["loses"] == []
    assert (found["tables"], found["runs"], found["models"], found["exports"]["files"]) == (1, 1, 1, 2)
    # the exported table, and the small file with its types
    done = full.delete("demo")
    assert not folder.exists()
    assert done["freed"] == found["bytes"] > 0
    assert (done["stays"], done["waits"]) == ([], False)
    assert csv.is_file()  # the original
    assert lc.create(folder).runs() == []  # the name is free again


def test_what_a_person_put_there_stays(full, tmp_path):
    folder = full.store.path
    mine = [
        "steps.py",
        "notes.txt",
        "data/mine.csv",
        "models/mine/weights.bin",
        "searches/mine.txt",
        "reports/mine.html",
        ".git/HEAD",
        "runs/plan.md",
    ]
    for name in mine:
        (folder / name).parent.mkdir(exist_ok=True)
        (folder / name).write_text("mine")
    with open(folder / ".gitignore", "a") as handle:
        handle.write("secret/\n")
    stays = sorted(
        [
            ".git",
            ".gitignore",
            "data/mine.csv",
            "models/mine",
            "notes.txt",
            "reports/mine.html",
            "runs/plan.md",
            "searches/mine.txt",
            "steps.py",
        ]
    )
    assert sorted(removal.before_deleting(full.store)["stays"]) == stays
    done = full.delete("demo")
    assert sorted(done["stays"]) == stays
    left = sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file())
    assert left == sorted([*mine, ".gitignore"])
    with pytest.raises(PipelineError, match="No project found"):
        lc.open(folder)


def test_the_exports_can_stay(full):
    folder = full.store.path
    done = full.delete("demo", keep_exports=True)
    assert done["stays"] == ["exports"]
    assert [p.name for p in folder.iterdir()] == ["exports"]
    assert (folder / "exports" / "people.csv").is_file()


def test_a_link_is_taken_away_and_what_it_leads_to_stays(full, tmp_path):
    folder, outside = full.store.path, tmp_path / "elsewhere"
    outside.mkdir()
    (outside / "0123456789abcdef").mkdir()
    (outside / "0123456789abcdef" / "rows.csv").write_text("precious")
    linked(folder / "overviews", outside)  # in the place of a folder of the app
    linked(folder / "data" / "0123456789abcdef", outside)  # inside one, with a name like the app's
    linked(folder / "exports" / "deeper", outside)
    linked(folder / "models" / "mine", outside)  # with a name that a person gave, so it is not the app's
    size = removal.before_deleting(full.store)["bytes"]
    done = full.delete("demo")
    assert (outside / "0123456789abcdef" / "rows.csv").read_text() == "precious"
    assert done["stays"] == ["models/mine"]
    assert not (folder / "overviews").exists() and done["freed"] <= size


def test_the_name_has_to_be_right(project):
    with pytest.raises(PipelineError, match="give its name: demo"):
        project.delete("other")
    with pytest.raises(PipelineError, match="another project now"):
        removal.delete_project(project.store, "demo", created="2020-01-01T00:00:00Z")
    assert project.frame("people").height


def test_a_live_model_and_a_file_that_another_project_reads_are_named(full, tmp_path):
    full.promote("churn", 1, by="Ada", reason="test", waive=True)
    other = lc.create(tmp_path / "other")
    other.add(full.store.path / "exports" / "people.csv", name="copy")
    [live, table] = removal.before_deleting(full.store)["loses"]
    assert "churn is live" in live
    assert "copy of the project other" in table
    with pytest.raises(PipelineError, match="still in use") as refused:
        full.delete("demo")
    assert refused.value.code == "needed"
    full.delete("demo", accept_losses=True)
    assert other.frame("copy").height == 400


@pytest.mark.skipif(os.name == "nt", reason="Windows does not delete files in use")
def test_what_runs_with_a_live_model_goes_on_until_it_is_stopped(full):
    from lowcodeml.follow import Follower

    full.promote("churn", 1, by="Ada", reason="test", waive=True)
    rows = full.frame("people").head(5)
    running = Follower(full.store.path / "models" / "churn" / "0001", follow=True, watch=True)
    full.delete("demo", accept_losses=True)
    assert not running.look()
    with running.use() as now:
        assert now.scorer.records(rows.to_dicts())
    running.close()
    assert not full.store.path.exists()


def test_what_a_live_model_left_goes_too(full):
    """Its record of use with the secret for the ids, and what is known about a version that was taken out of use."""
    full.promote("churn", 1, by="Ada", reason="test", waive=True)
    record_keys.of(full.store.path / "live" / "churn" / "0001")
    versions.keep(
        full.store.path / "models" / "churn" / "0001", withdrawn={"time": "2026-01-01T00:00:00+00:00"}
    )
    assert (full.store.path / record_keys.IN_PROJECT).is_file()
    assert (full.store.path / "models" / "churn" / versions.STATES).is_file()
    assert full.delete("demo", accept_losses=True)["stays"] == []
    assert not full.store.path.exists()


def test_nothing_goes_while_a_model_answers(full):
    full.promote("churn", 1, by="Ada", reason="test", waive=True)
    folder = full.store.path
    order = [sys.executable, "-m", "lowcodeml.cli", "serve", "--model", "churn", "--port", "0", "--watch"]
    running = subprocess.Popen(order, cwd=folder, stderr=subprocess.PIPE, text=True)
    try:
        assert "Serving on" in running.stderr.readline()
        [way] = removal.before_deleting(full.store)["in_the_way"]
        assert "churn answers over HTTP at the moment" in way["text"] and way["commands"] == ""
        with pytest.raises(PipelineError, match="Stop it first"):
            full.delete("demo", accept_losses=True)
        assert lc.create(folder.parent / "other").store.path.is_dir()
        assert keep_running.of_project(folder.parent / "other", []) == []
    finally:
        running.terminate()
        running.communicate()
    full.delete("demo", accept_losses=True)
    assert not (folder / "project.toml").exists()


@pytest.mark.skipif(os.name == "nt", reason="systemd is of Linux")
@pytest.mark.parametrize("kind", keep_running.JOBS)
def test_a_model_that_starts_with_the_computer_is_in_the_way(full, tmp_path, monkeypatch, kind):
    full.promote("churn", 1, by="Ada", reason="test", waive=True)
    odd = tmp_path / "R&D 100% $HOME"
    full.store.path.rename(odd)
    project, units = lc.open(odd), tmp_path / "units"
    units.mkdir()
    monkeypatch.setattr(keep_running, "UNITS", units)
    made = keep_running.text_for(project.store, "churn", kind, "systemd")
    (units / made["file"]).write_text(made["text"])
    (units / "other.service").write_text("[Service]\nExecStart=/usr/bin/other serve\n")
    [way] = removal.before_deleting(project.store)["in_the_way"]
    assert made["name"] in way["text"] and f"sudo systemctl disable --now {made['name']}" in way["commands"]
    with pytest.raises(PipelineError, match="starts it by itself") as refused:
        project.delete(odd.name, accept_losses=True)
    assert "sudo rm" in str(refused.value) and (odd / "project.toml").is_file()
    (units / made["file"]).unlink()
    project.delete(odd.name, accept_losses=True)
    assert not odd.exists()


@pytest.mark.parametrize("system", ["task", "winsw"])
def test_a_command_for_windows_is_read_again(full, system):
    """The words that Windows gets lead back to the project."""
    import xml.etree.ElementTree as xml

    full.promote("churn", 1, by="Ada", reason="test", waive=True)
    made = keep_running.text_for(full.store, "churn", "stream", system, source="C:\\my rows\\events-*.jsonl")
    texts = {e.tag.rpartition("}")[2].lower(): e.text for e in xml.fromstring(made["text"]).iter()}
    order = [texts.get("command") or texts["executable"], *keep_running._words(texts["arguments"])]
    assert "C:\\my rows\\events-*.jsonl" in order
    assert keep_running._use(order, "/", full.store.path) == {"job": "stream", "model": "churn"}


@pytest.mark.skipif(
    os.name != "nt" or not os.environ.get("GITHUB_ACTIONS"),
    reason="it changes the computer, as administrator",
)
def test_a_task_of_windows_is_found_and_its_commands_take_it_away(full, tmp_path):
    full.promote("churn", 1, by="Ada", reason="test", waive=True)
    made = keep_running.text_for(full.store, "churn", system="task")
    (tmp_path / made["file"]).write_text(made["text"], encoding="utf-8")
    create = made["commands"].splitlines()[0]
    subprocess.run(create, cwd=tmp_path, check=True, shell=True, capture_output=True)
    try:
        [way] = removal.before_deleting(full.store)["in_the_way"]
        assert made["name"] in way["text"]
        with pytest.raises(PipelineError, match="starts it by itself"):
            full.delete("demo", accept_losses=True)
        done = subprocess.run(
            way["commands"].splitlines()[1] + " /F",  # its question did not take an answer from a pipe
            text=True,
            shell=True,
            capture_output=True,
            check=False,
        )
        assert done.returncode == 0, done.stderr
    finally:
        subprocess.run(
            f'schtasks /Delete /F /TN "{made["name"]}"', shell=True, capture_output=True, check=False
        )
    assert removal.before_deleting(full.store)["in_the_way"] == []


def test_a_computer_that_cannot_say_is_told(full, monkeypatch):
    monkeypatch.setattr(keep_running, "installed", lambda: None)
    assert "could not say" in " ".join(removal.before_deleting(full.store)["loses"])
    with pytest.raises(PipelineError, match="still in use"):
        full.delete("demo")


def job(store: Store, **status) -> None:
    folder = store.path / "jobs" / "0123456789ab"
    folder.mkdir()
    write_json(folder / "request.json", {"kind": "train", "title": "Train a forest", "created": "2026-01-01"})
    write_json(folder / "status.json", {"stage": "", "share": None, **status})


def test_nothing_goes_while_something_runs(project):
    import psutil

    me = psutil.Process()
    job(project.store, state="queued", owner=me.pid, owner_started=me.create_time())
    with pytest.raises(PipelineError, match="Train a forest"):
        project.delete("demo")
    assert project.frame("people").height
    write_json(
        project.store.path / "jobs" / "0123456789ab" / "status.json",
        {"state": "running", "stage": "", "share": None, "pid": me.pid, "process_started": 1.0},
    )  # its program is gone, and the number belongs to another one now
    project.delete("demo")


def test_all_comes_back_when_a_file_is_in_use(full, monkeypatch):
    real, count = removal.replace, 0

    def blocked(source, target):
        nonlocal count
        count += 1
        if source.name == "runs":
            raise FileOpen("model.txt")
        real(source, target)

    before = {p.relative_to(full.store.path) for p in full.store.path.rglob("*")}
    monkeypatch.setattr(removal, "replace", blocked)
    with pytest.raises(PipelineError, match="Nothing was deleted, because another program"):
        full.delete("demo")
    assert count > 3
    assert {p.relative_to(full.store.path) for p in full.store.path.rglob("*")} == before
    monkeypatch.undo()
    full.delete("demo")


@pytest.mark.skipif(os.name != "nt", reason="other systems let go of a file that is open")
def test_a_file_that_another_program_holds_open_stops_all_of_it(full):
    file = full.store.path / "runs" / "0001" / "model.json"
    hold = "import sys; f = open(sys.argv[1]); print('open', flush=True); sys.stdin.read()"
    other = subprocess.Popen(
        [sys.executable, "-c", hold, str(file)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
    )
    try:
        assert other.stdout.readline() == "open\n"
        before = {p.relative_to(full.store.path) for p in full.store.path.rglob("*")}
        with pytest.raises(PipelineError, match="Nothing was deleted, because another program"):
            full.delete("demo")
        assert {p.relative_to(full.store.path) for p in full.store.path.rglob("*")} == before
    finally:
        other.communicate()
    full.delete("demo")
    assert not (full.store.path / "project.toml").exists()


def cut_off(p, keep_exports=False) -> Path:
    """The state after a crash in the middle: project.toml is out of sight, and little else."""
    folder = p.store.path
    trash = folder / ".deleted-01234567"
    trash.mkdir()
    write_json(trash / "about.json", {"keep_exports": keep_exports})
    os.replace(folder / "project.toml", trash / "00000000")
    (folder / ".lock").write_bytes(folders._HERE)  # its holder was killed
    return folder


@pytest.mark.parametrize("old", ['{"keep_exports": false}', '{"keep_exports": true}', None])
def test_an_older_deletion_does_not_decide_over_the_exports(full, old):
    """It was cut off before anything had moved, so the project still opened and somebody deleted it again."""
    before = full.store.path / ".deleted-00000000"
    before.mkdir()
    if old:
        (before / "about.json").write_text(old)
    folder = cut_off(full, keep_exports=True)
    assert removal.finish(folder)
    assert (folder / "exports" / "people.csv").is_file()


def test_an_older_deletion_goes_with_the_next(full):
    before = full.store.path / ".deleted-00000000"
    before.mkdir()
    write_json(before / "about.json", {"keep_exports": True})
    assert full.delete("demo")["stays"] == []
    assert not full.store.path.exists()


@pytest.mark.parametrize("keep", [False, True])
def test_a_deletion_that_was_cut_off_goes_on_at_the_next_start(full, keep):
    folder = cut_off(full, keep)
    with pytest.raises(PipelineError, match="No project found"):
        lc.open(folder)
    create_app(Workspace(folder.parent), "key", 1)
    assert folder.exists() == keep
    assert not keep or [p.name for p in folder.iterdir()] == ["exports"]


def test_a_new_project_takes_the_name_of_one_that_was_cut_off(full):
    assert lc.create(cut_off(full)).store.manifest()["tables"] == {}


def test_a_folder_without_a_deletion_is_left_alone(tmp_path):
    (tmp_path / "data").mkdir()
    (tmp_path / "audit.jsonl").touch()
    assert not removal.finish(tmp_path)
    assert (tmp_path / "audit.jsonl").exists()


def test_a_schedule_goes_with_the_project(project, monkeypatch):
    project.keep_updated("people", name="nightly")
    taken = []
    monkeypatch.setattr(
        schedule, "standing", lambda *_: {"exists": True, "at": "07:30", "system": "cron", "last": None}
    )
    monkeypatch.setattr(schedule, "remove", taken.append)
    [said] = removal.before_deleting(project.store)["loses"]
    assert "nightly is updated every day" in said
    done = project.delete("demo", accept_losses=True)
    assert done["schedules"] == [{"pipeline": "nightly", "removed": True}]
    assert taken[0]["at"] == "07:30" and taken[0]["system"] == "cron"


def test_a_schedule_that_stays_is_told(project, monkeypatch):
    project.keep_updated("people", name="nightly")
    monkeypatch.setattr(
        schedule, "standing", lambda *_: {"exists": True, "at": "07:30", "system": "cron", "last": None}
    )

    def refuse(_):
        raise PipelineError("no", "schedule")

    monkeypatch.setattr(schedule, "remove", refuse)
    [told] = project.delete("demo", accept_losses=True)["schedules"]
    assert not told["removed"] and "crontab" in told["off"]


# ---- the page and the command line


@pytest.fixture
def client(tmp_path):
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    app = create_app(Workspace(home), "key", 8765)
    with TestClient(app, base_url="http://127.0.0.1:8765", headers={"Authorization": "Bearer key"}) as client:
        yield client


def test_over_the_page(client, tmp_path):
    client.post("/api/projects", json={"name": "a", "task": "analysis"})
    client.post("/api/projects", json={"name": "b", "task": "analysis"})
    found = client.get("/api/projects/a/deletion").json()
    path = "/api/projects/a/deletion"
    assert client.post(path, json={"name": "b", "created": found["created"]}).status_code == 422
    assert client.post(path, json={"name": "a", "created": "earlier"}).status_code == 409
    assert client.post(path, json={"name": "a", "created": found["created"]}).status_code == 200
    assert [p["id"] for p in client.get("/api/app").json()["projects"]] == ["b"]
    assert client.get(path).status_code == 404


def test_the_folder_that_the_app_works_in_stays(tmp_path):
    p = lc.create(tmp_path / "home")
    lc.create(tmp_path / "home" / "inner")
    app = create_app(Workspace(p.store.path), "key", 8765)
    client = TestClient(app, base_url="http://127.0.0.1:8765", headers={"Authorization": "Bearer key"})
    created = p.store.manifest()["created"]
    done = client.post("/api/projects/home/deletion", json={"name": "home", "created": created})
    assert done.json()["stays"] == ["inner"]
    assert [q["id"] for q in client.get("/api/app").json()["projects"]] == ["inner"]
    lc.open(tmp_path / "home" / "inner").delete("inner")
    assert p.store.path.is_dir()


def test_on_the_command_line(project, capsys, monkeypatch):
    folder = str(project.store.path)
    assert main(["delete", "-p", folder]) != 0  # nobody is there to type the name
    assert "typed in a terminal" in capsys.readouterr().err
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True, raising=False)
    monkeypatch.setattr(sys.stdin, "readline", lambda: "\n", raising=False)
    assert main(["delete", "-p", folder]) == 0
    told = capsys.readouterr()
    assert "Nothing was deleted" in told.out and "1 table" in told.err and "cannot be undone" in told.err
    assert main(["delete", "-p", folder, "--name", "demo", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["deleted"] == "demo"
    assert not Path(folder).exists()


def test_the_same_file_can_be_added_to_a_new_project_of_the_same_name(project, csv):
    project.delete("demo")
    again = lc.create(project.store.path)
    people(50, seed=3).write_csv(csv)
    again.add(csv)
    assert again.frame("people").height == 50
