"""Another name for a whole project: everything in it works as before, and the old name is free."""

import os
import subprocess
import sys
from pathlib import Path

import psutil
import pytest
from fastapi.testclient import TestClient
from test_mcp import NO, YES, Assistant, anyio_backend, connect  # noqa: F401
from test_removal import full, job, linked  # noqa: F401

import lowcodeml as lc
from lowcodeml import connections, keep_running, passwords, removal, renaming, schedule
from lowcodeml.api import Workspace, create_app
from lowcodeml.cli import main
from lowcodeml.mcp_server import Server
from lowcodeml.portable import PipelineError
from lowcodeml.project import Store


@pytest.fixture
def live(full):  # noqa: F811
    full.steps("people", [{"op": "filter", "formula": "age > 0"}])
    full.split("people")
    full.train("logistic")
    full.promote("churn", 1, by="Ada", reason="test", waive=True)
    full.add_to_report("How many leave", "summarize", table="people", by=["left"])
    return full


def state(p) -> dict:
    manifest = p.store.manifest()
    return {
        "tables": manifest["tables"],
        "split": manifest.get("active_split"),
        "rows": p.frame("people").to_dicts(),
        "runs": p.runs(),
        "models": p.models(),
        "report": (p.store.path / "findings.json").read_bytes(),
        "created": manifest["created"],
    }


def client_of(home) -> TestClient:
    app = create_app(Workspace(home), "key", 8765)
    return TestClient(app, base_url="http://127.0.0.1:8765", headers={"Authorization": "Bearer key"})


def in_python(p, new):
    p.rename_project(new, accept_losses=True)


def on_the_command_line(p, new):
    assert main(["rename", new, "-p", str(p.store.path)]) != 0  # the model is live
    assert main(["rename", new, "-p", str(p.store.path), "--accept-losses"]) == 0


def on_the_page(p, new):
    client, path = client_of(p.store.path.parent), f"/api/projects/{p.store.path.name}/name"
    found = client.get(path).json()
    assert "churn is live" in found["loses"][0]
    sent = {"name": new, "created": found["created"]}
    assert client.put(path, json=sent).json()["code"] == "needed"
    assert client.put(path, json={**sent, "accept_losses": True}).status_code == 200


@pytest.mark.parametrize("way", [in_python, on_the_command_line, on_the_page])
def test_everything_stays_and_the_old_name_is_free(live, way):
    before, folder = state(live), live.store.path
    way(live, "second try")
    p = lc.open(folder.with_name("second try"))
    assert state(p) == before
    assert p.store.manifest()["name"] == "second try"
    said = p.log()[-1]
    assert (said["event"], said["before"], said["after"]) == ("project renamed", "demo", "second try")
    assert said["by"] == keep_running.user() and p.store.audit_intact()
    assert not folder.exists()
    assert p.train("logistic")["id"]
    old = str(folder).encode()
    assert not [f for f in p.store.path.glob("*.toml") if old in f.read_bytes()]
    assert removal.before_deleting(p.store)["stays"] == []  # no lock or half file is left behind
    assert lc.create(folder).runs() == []


@pytest.mark.anyio
async def test_an_assistant_renames(live):
    before, home = state(live), live.store.path.parent
    app = Server(Workspace(home))
    client, asked = connect(app.mcp, NO)
    async with client:
        call = Assistant(client, asked)
        assert "said no" in await call.refused("rename_project", project="demo", new_name="second")
        assert "churn is live" in asked[-1]
    client, asked = connect(app.mcp, YES)
    async with client:
        call = Assistant(client, asked)
        done = await call("rename_project", project="demo", new_name="second")
        assert (done["project"], done["before"]) == ("second", "demo")
        assert (await call("describe_project", project="second"))["models"][0]["name"] == "churn"
        assert "demo" not in app.known and "demo" not in app.said
        await call("create_project", name="demo")
        assert (await call("describe_project", project="demo"))["runs"] == []
        # Nothing outside needs this one, and nothing is lost, so nobody is asked.
        await call("rename_project", project="demo", new_name="third")
        assert len(asked) == 1
        assert "already" in await call.refused("rename_project", project="third", new_name="SECOND")
    p = lc.open(home / "second")
    assert state(p) == before
    assert p.log()[-1]["by"] == "Ada (asked by an assistant)"
    calls = [c for c in p.log(by="assistant") if c["tool"] == "rename_project"]
    assert calls[-1]["result"] == "done"  # written down in the new folder
    assert not (home / "demo").exists()


@pytest.mark.parametrize("name", ["", "../up", "a/b", "nul", "x" * 65, "demo"])
def test_a_name_that_cannot_be(project, name):
    with pytest.raises(PipelineError):
        project.rename_project(name)
    assert project.store.path.name == "demo" and project.frame("people").height


def test_a_name_that_is_taken(project):
    other = lc.create(project.store.path.with_name("Other"))
    for name in ("Other", "other"):
        with pytest.raises(PipelineError, match="already something called Other"):
            project.rename_project(name)
    assert other.store.manifest()["name"] == "Other"


@pytest.mark.skipif(os.name == "nt", reason="making such a link needs an administrator there")
def test_a_name_of_a_link_that_leads_nowhere(project):
    project.store.path.with_name("gone").symlink_to(project.store.path.with_name("nowhere"))
    with pytest.raises(PipelineError, match="already something called gone"):
        project.rename_project("gone")
    assert project.frame("people").height


def test_only_capital_letters_change(project):
    project.rename_project("Demo")
    assert [p.name for p in project.store.path.parent.glob("*/project.toml") if p] == ["project.toml"]
    assert "Demo" in os.listdir(project.store.path.parent)
    assert project.frame("people").height


def test_nothing_moves_while_something_runs(project):
    me = psutil.Process()
    job(project.store, state="queued", owner=me.pid, owner_started=me.create_time())
    with pytest.raises(PipelineError, match=r"Train a forest.*Nothing was renamed"):
        project.rename_project("second")
    assert project.store.path.name == "demo" and project.store.path.is_dir()


def test_what_starts_in_between_brings_the_name_back(project, monkeypatch):
    real, me = renaming._move, psutil.Process()

    def with_a_job(source, target):
        real(source, target)
        if target.name == "second":
            job(Store(target), state="queued", owner=me.pid, owner_started=me.create_time())

    monkeypatch.setattr(renaming, "_move", with_a_job)
    with pytest.raises(PipelineError, match="still running"):
        project.rename_project("second")
    assert project.store.path.name == "demo" and project.frame("people").height
    assert project.store.manifest()["name"] == "demo"


def test_a_rename_that_was_cut_off_goes_on(project, monkeypatch):
    project.save_file("people", "people.csv")
    project.add(project.store.path / "exports" / "people.csv", "again")
    folder = project.store.path
    monkeypatch.setattr(Store, "update", lambda *_: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        project.rename_project("second")
    monkeypatch.undo()
    p = lc.open(folder.with_name("second"))  # it opens
    assert p.frame("people").height
    p.rename_project("second")
    assert p.store.manifest()["name"] == "second"
    assert "second" in p.store.manifest()["tables"]["again"]["place"]["path"]


def test_a_table_from_a_file_inside_is_still_updated(project):
    project.save_file("people", "people.csv")
    project.add(project.store.path / "exports" / "people.csv", "again")
    project.rename_project("second")
    assert Path(project.store.manifest()["tables"]["again"]["place"]["path"]).is_file()
    project.refresh("again")


def test_a_copy_does_not_take_the_places_of_the_first(project):
    import shutil

    project.save_file("people", "people.csv")
    project.add(project.store.path / "exports" / "people.csv", "again")
    twin = project.store.path.with_name("twin")
    shutil.copytree(project.store.path, twin)
    copy = lc.open(twin)
    copy.rename_project("twin")
    assert copy.store.manifest()["name"] == "twin"
    assert "demo" in copy.store.manifest()["tables"]["again"]["place"]["path"]


def test_another_project_that_reads_from_this_one_is_named(project):
    project.save_file("people", "people.csv")
    other = lc.create(project.store.path.with_name("other"))
    other.add(project.store.path / "exports" / "people.csv", "taken")
    with pytest.raises(PipelineError, match="The table taken of the project other"):
        project.rename_project("second")
    project.rename_project("second", accept_losses=True)


def test_the_yes_for_a_database_goes_along(project, monkeypatch, tmp_path):
    monkeypatch.setenv("ITHAX_ML_HOME", str(tmp_path / "own"))
    monkeypatch.setattr(connections, "get", lambda name: {"name": name})
    monkeypatch.setattr(passwords, "source_of", lambda _: "server")
    connections.allow(project.store, "shop", ["public.orders"])
    project.rename_project("second")
    connections.require(project.store, "shop", ["public.orders"])
    lc.create(project.store.path.with_name("demo"))
    assert len(connections._allowed()) == 1


def test_a_schedule_ends_and_its_command_is_given(project, monkeypatch, capsys):
    plan = {"name": "orders", "at": "06:30", "off": "take it away"}
    gone = []
    monkeypatch.setattr(removal, "_schedules", lambda _: [plan])
    monkeypatch.setattr(schedule, "remove", gone.append)
    folder = str(project.store.path)
    assert main(["rename", "second", "-p", folder]) != 0
    assert "updated every day" in capsys.readouterr().err and gone == []
    assert main(["rename", "second", "-p", folder, "--accept-losses"]) == 0
    said = capsys.readouterr().out
    assert gone == [plan]
    assert 'ithax-ml pipeline schedule "orders" --at 06:30 --create -p' in said and "second" in said


def test_a_link_and_the_folder_of_the_app_are_left_alone(project, tmp_path, capsys):
    home = tmp_path / "links"
    home.mkdir()
    linked(home / "short", project.store.path)
    assert main(["rename", "second", "-p", str(home / "short")]) != 0
    assert "is a link to" in capsys.readouterr().err
    for place, name in ((home, "short"), (project.store.path, "demo")):
        client = (
            client_of(place)
            if place != home
            else TestClient(
                create_app(Workspace(home, [project.store.path.parent]), "key", 8765),
                base_url="http://127.0.0.1:8765",
                headers={"Authorization": "Bearer key"},
            )
        )
        assert client.get(f"/api/projects/{name}/name").status_code in (403, 422)
    assert project.store.path.is_dir()


def test_an_app_that_was_started_in_the_folder_is_named(project):
    command = [sys.executable, "-P", "-m", "lowcodeml.cli", "ui", str(project.store.path), "--no-browser"]
    other = subprocess.Popen([*command, "--port", "18765"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    try:
        with pytest.raises(PipelineError, match="was started in this folder"):
            project.rename_project("second")
    finally:
        other.kill()
        other.communicate()
    project.rename_project("second")


def test_a_file_that_another_program_holds_open(project):
    hold = "import sys; f = open(sys.argv[1]); print('open', flush=True); sys.stdin.read()"
    other = subprocess.Popen(
        [sys.executable, "-c", hold, str(project.store.path / "project.toml")],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
    )  # fmt: skip
    try:
        assert other.stdout.readline() == "open\n"
        if os.name == "nt":
            with pytest.raises(PipelineError, match=r"Nothing was renamed\. The folder .* is in use"):
                project.rename_project("second")
            assert project.store.path.name == "demo"
    finally:
        other.communicate()
    project.rename_project("second")
    assert project.frame("people").height
