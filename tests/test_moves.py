"""Models come and go: taken in from another project, taken out of use, put back, and their files deleted."""

import json
import tempfile
import threading
import zipfile

import pytest
from conftest import PATIENCE, people, until
from fastapi.testclient import TestClient
from test_forecasting import shops
from test_forecasting import start as start_forecast

import lowcodeml as lc
from lowcodeml import PipelineError, api, follow, insight, own_code, registry, space
from lowcodeml import portable as core
from lowcodeml.cli import main
from lowcodeml.serve import create_app

WHO = {"by": "dana", "reason": "test"}
ROWS = people(6, 9).select("id", "age", "income", "city").to_dicts()


@pytest.fixture
def other(tmp_path):
    return lc.create(tmp_path / "other", "classification")


@pytest.fixture
def churn(split):
    """Two versions, the second one live."""
    split.register(split.train("logistic"), "churn")
    split.register(split.train("lightgbm"), "churn")
    split.promote("churn", 1, waive=True, **WHO)
    split.promote("churn", 2, waive=True, **WHO)
    return split


def only(project):
    return project.models()[0]


# ---- in from another project


@pytest.mark.parametrize("kind", ["lightgbm", "neural_network"])
def test_a_model_goes_to_another_project_and_back_unchanged(split, other, tmp_path, kind):
    split.register(split.train(kind), "churn")
    there, back = (tmp_path / f"{n}.lcml" for n in ("there", "back"))
    split.package("churn@1", there)
    added = other.add_model(there)
    assert (added["model"], added["version"], added["already_here"]) == ("churn", 1, False)
    other.package("churn@1", back)
    assert core.sha256_file(there) == core.sha256_file(back)
    answers = [registry.Scorer(registry.resolve(p.store, "churn@1")).records(ROWS) for p in (split, other)]
    assert answers[0] == answers[1]
    # It is known where it came from, also once its own files are gone there.
    assert split.add_model(back) == {
        "model": "churn", "version": 1, "already_here": True,
        "note": "This model is already here as version 1.",
    }  # fmt: skip
    space.free_space(split.store, ["version:churn@1"], accept_losses=True)
    assert split.add_model(back)["version"] == 2
    version = only(split)["versions"][0]
    assert (version["version"], version["run"], version["added"]["file"]) == (2, "0001", "back.lcml")
    events = [e["event"] for e in other.store.audit_log()]
    assert events[-2:] == ["model added", "model packaged"]
    assert other.store.audit_log()[-1]["sha256"] == core.sha256_file(there)


def test_what_needs_the_project_of_the_training_is_not_known(split, other, tmp_path, csv):
    split.final_evaluation(split.train("lightgbm"))
    split.register(1, "churn", meant_for="calls", not_meant_for="prices", contact="Ada")
    split.package("churn@1", tmp_path / "m.lcml")
    # The other project has a run with the same number, which must not speak for this model.
    other.add(csv, "people")
    other.roles("people", id="ignore")
    other.add_model(tmp_path / "m.lcml")
    gates = registry.gates(other.store, "churn", 1)
    assert gates[0]["passed"]
    unknown = [g for g in gates if not g["passed"]]
    assert len(unknown) == 4
    assert all(g["known"] is False and g["waivable"] and "Not known" in g["detail"] for g in unknown)
    assert "on the test rows" in next(g["detail"] for g in unknown if g["gate"] == "final evaluation")
    with pytest.raises(PipelineError, match="4 checks failed"):
        other.promote("churn", 1, **WHO)
    assert other.promote("churn", 1, waive=True, **WHO)["production"] == 1


def test_a_run_with_the_same_number_does_not_speak_for_a_model_from_elsewhere(split, tmp_path):
    split.register(split.train("lightgbm"), "churn")
    split.package("churn@1", tmp_path / "m.lcml")
    lc.create(tmp_path / "second", "classification")
    second = lc.open(tmp_path / "second")
    second.add(tmp_path / "people.csv", "people")
    second.roles("people", id="id", left="target")
    second.split("people")
    second.train("baseline")
    second.add_model(tmp_path / "m.lcml", "leavers")
    version = only(second)["versions"][0]
    assert (only(second)["name"], version["run"], version["test"]) == ("leavers", None, None)
    with pytest.raises(PipelineError, match="trained in another project"):
        insight.importance(second.store, "leavers@1")
    # A version of one's own beside a live one from elsewhere cannot be compared with it.
    second.promote("leavers", 1, waive=True, **WHO)
    second.register(1, "leavers")
    beside = next(g for g in registry.gates(second.store, "leavers", 2) if g["gate"].startswith("not worse"))
    assert not beside["passed"]
    with TestClient(create_app(registry.resolve(second.store, "leavers"))) as client:
        assert client.get("/health").json()["model"] == "leavers"


def test_another_question_under_the_same_name_and_a_broken_file_are_refused(churn, tmp_path, other, csv):
    churn.package("churn@1", tmp_path / "m.lcml")
    number = lc.create(tmp_path / "numbers", "regression")
    number.add(csv, "people")
    number.roles("people", income="target")
    number.split("people")
    number.register(number.train("ridge"), "churn")
    with pytest.raises(PipelineError, match="answers another question"):
        number.add_model(tmp_path / "m.lcml")
    assert number.add_model(tmp_path / "m.lcml", "leavers")["model"] == "leavers"
    for change, words in (("model", "missing or was changed"), ("manifest", "not a complete model")):
        broken = tmp_path / f"{change}.lcml"
        with zipfile.ZipFile(tmp_path / "m.lcml") as old, zipfile.ZipFile(broken, "w") as new:
            for name in old.namelist():
                text = old.read(name)
                if name == f"{change}.json":
                    about = json.loads(text)
                    about.pop("inputs", None)
                    text = json.dumps(about | {"extra": 1}).encode()
                new.writestr(name, text)
        with pytest.raises(PipelineError, match=words):
            other.add_model(broken)
    assert other.models() == []


def test_a_damaged_or_harmful_package_is_refused_in_words_and_leaves_nothing(
    churn, tmp_path, other, monkeypatch
):
    churn.package("churn@1", tmp_path / "m.lcml")
    (tmp_path / "unpacked").mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path / "unpacked"))
    outside = other.store.path / ".tmp" / "known.txt"
    outside.parent.mkdir(exist_ok=True)
    outside.write_text("known")
    with zipfile.ZipFile(tmp_path / "m.lcml") as old:
        parts = {name: old.read(name) for name in old.namelist()}
    about = json.loads(parts["manifest.json"])

    def naming(name):
        files = {**about["files"], name: core.sha256_file(outside)}
        return {**parts, "manifest.json": json.dumps({**about, "files": files}).encode()}

    without = {k: v for k, v in about["files"].items() if k != "golden.json"}
    cases = {
        "outside its folder: ../known": naming("../known.txt"),
        "names a file outside its folder": naming(str(outside)),
        "outside its folder: C:": naming("C:known.txt"),
        "outside its folder: ..": naming(".."),
        "unexpected file: model.pkl": {**naming("model.pkl"), "model.pkl": b"known"},
        "contains an unexpected file": {**parts, "../known.txt": b"known"},
        "not a complete": {**parts, "manifest.json": b"no JSON"},
        "is not a complete": {**parts, "manifest.json": b"[1]"},
        "This is not a complete": {**parts, "manifest.json": json.dumps({"bundle_format": 1}).encode()},
        "a complete model bundle": {
            **{k: v for k, v in parts.items() if k != "golden.json"},
            "manifest.json": json.dumps({**about, "files": without}).encode(),
        },
    }
    for number, (words, content) in enumerate(cases.items()):
        broken = tmp_path / f"{number}.lcml"
        with zipfile.ZipFile(broken, "w") as new:
            for name, data in content.items():
                new.writestr(name, data)
        with pytest.raises(PipelineError, match=words):
            other.add_model(broken)
    locked = bytearray((tmp_path / "0.lcml").read_bytes())
    for mark, place in ((b"PK\x03\x04", 6), (b"PK\x01\x02", 8)):  # says that every file has a password
        at = locked.find(mark)
        while at >= 0:
            locked[at + place] |= 1
            at = locked.find(mark, at + 4)
    (tmp_path / "locked.lcml").write_bytes(locked)
    with pytest.raises(PipelineError, match="not a complete model bundle"):
        other.add_model(tmp_path / "locked.lcml")
    assert other.add_model(tmp_path / "m.lcml")["version"] == 1
    assert list((tmp_path / "unpacked").iterdir()) == []
    assert [p.name for p in (other.store.path / "models").iterdir()] == ["churn"]


def test_a_version_holds_only_files_that_a_package_may_hold(churn):
    folder = churn.store.path / "models" / "churn" / "0001"
    assert {p.name for p in folder.iterdir()} - {"manifest.json"} <= registry.FILES


def test_a_model_with_code_comes_in_only_with_the_flag(project, tmp_path, monkeypatch, capsys):
    project.store.path.joinpath("steps.py").write_text(
        "import polars as pl\n\ndef half(df):\n    return df.with_columns(half=pl.col('age') / 2)\n"
    )
    own_code.allow_file(project.store, "steps.py", own_code.show_file(project.store, "steps.py")["sha256"])
    project.steps("people", [{"op": "python", "function": "half"}])
    project.split("people")
    project.register(project.train("logistic"), "churn")
    project.package("churn@1", tmp_path / "m.lcml")
    monkeypatch.setenv("ITHAX_ML_HOME", str(tmp_path / "somebody else"))
    there = lc.create(tmp_path / "there", "classification")
    with pytest.raises(PipelineError, match="ithax-ml model add") as refused:
        there.add_model(tmp_path / "m.lcml")
    assert refused.value.code == "code"
    command = ["model", "add", str(tmp_path / "m.lcml"), "-p", str(there.store.path)]
    assert main(command) == 6
    assert there.models() == []
    assert main([*command, "--allow-code"]) == 0
    assert (
        there.promote("churn", 1, waive=True, **WHO)["production"] == 1
    )  # it was allowed once, so not asked again
    capsys.readouterr()


def test_the_browser_adds_a_file_but_never_with_code(churn, other, tmp_path):
    file = churn.package("churn@2", tmp_path / "m.lcml")
    app = api.create_app(api.Workspace(tmp_path), "token", 8765)
    head = {"Authorization": "Bearer token"}
    with TestClient(app, base_url="http://127.0.0.1:8765", headers=head) as client:
        home = "/api/projects/other"
        for params in ({"file": str(file)}, {"allow_code": True}):
            assert (
                client.post(f"{home}/jobs", json={"kind": "add_model", "params": params}).status_code == 403
            )
        sent = client.post(f"{home}/uploads?name=m.lcml", content=file.read_bytes())
        assert sent.status_code == 201, sent.text
        params = {"upload": sent.json()["upload"], "name": "leavers"}
        job = client.post(f"{home}/jobs", json={"kind": "add_model", "params": params}).json()["id"]
        state = until(
            lambda: (s := client.get(f"{home}/jobs/{job}").json())["state"] not in ("queued", "running") and s
        )
        assert state["state"] == "succeeded", state
        assert client.get(f"{home}/models").json()[0]["name"] == "leavers"


# ---- out of use


def test_no_service_of_the_project_answers_with_a_version_that_was_taken_out(churn, monkeypatch):
    monkeypatch.setattr(follow, "CHECK_SECONDS", 0.05)
    live = registry.resolve(churn.store, "churn")
    told, change = threading.Event(), follow.Follower._look_at_use

    def looked(self):
        before = self.withdrawn
        change(self)
        if before != self.withdrawn:
            told.set()

    monkeypatch.setattr(follow.Follower, "_look_at_use", looked)
    ask = {"rows": ROWS}
    with (
        TestClient(create_app(live, follow=True)) as follows,
        TestClient(create_app(live)) as fixed,
        TestClient(create_app(registry.resolve(churn.store, "churn@1"))) as earlier,
    ):
        assert follows.post("/v1/predict", json=ask).status_code == 200
        done = churn.withdraw("churn", by="dana", reason="It says yes to everybody")
        assert (done["version"], done["was_live"], done["back_to"]) == (2, True, 1)
        for client in (follows, fixed):
            until(lambda c=client: c.get("/health").status_code == 503)
            for path in ("predict", "explain"):
                refused = client.post(f"/v1/{path}", json=ask)
                assert refused.status_code == 503
                assert refused.json()["code"] == "withdrawn"
                assert "Version 2 of churn was taken out of use on" in refused.json()["title"]
                assert "everybody" not in refused.text  # whoever asks can be a stranger
            assert client.get("/health").json()["status"] == "withdrawn"
        assert earlier.post("/v1/predict", json=ask).status_code == 200
        assert only(churn)["production"] is None
        # Roll back brings the model back, in the service that goes along with production.
        assert churn.rollback("churn", **WHO)["production"] == 1
        until(lambda: follows.get("/health").status_code == 200)
        assert follows.post("/v1/predict", json=ask).json()["model"]["version"] == 1
        assert fixed.post("/v1/predict", json=ask).status_code == 503
        churn.put_back("churn@2", **WHO)
        until(lambda: fixed.get("/health").status_code == 200)
        assert (
            only(churn)["production"] == 1
        )  # another one took its place, so it only answers where it was fixed
    assert told.wait(PATIENCE)


def test_put_back_makes_it_live_again_and_a_stopped_version_is_no_way_back(churn):
    churn.withdraw("churn@1", **WHO)
    assert only(churn)["back_to"] is None
    with pytest.raises(PipelineError, match="no earlier production version"):
        churn.rollback("churn", **WHO)
    with pytest.raises(PipelineError, match="taken out of use"):
        churn.rollback("churn", to=1, **WHO)
    with pytest.raises(PipelineError, match="Put it back") as refused:
        churn.promote("churn", 1, waive=True, **WHO)
    assert refused.value.code == "gate"
    churn.withdraw("churn@2", **WHO)
    with pytest.raises(PipelineError, match=r"No version .* Version 2 of churn was taken out of use"):
        registry.resolve(churn.store, "churn")
    with pytest.raises(PipelineError, match="taken out of use"):
        churn.package("churn@2", churn.store.path / "x.lcml")
    with pytest.raises(PipelineError, match="nothing to do"):
        churn.withdraw("churn@2", **WHO)
    assert registry.to_serve(churn.store, "churn").name == "0002"
    assert churn.put_back("churn@2", **WHO)["production"] == 2
    assert only(churn)["live_since"]["event"] == registry.PUT_BACK
    assert "final evaluation" in only(churn)["live_since"]["waived"]
    with pytest.raises(PipelineError, match="in use already"):
        churn.put_back("churn@2", **WHO)
    assert churn.store.audit_intact()


def test_files_are_not_scored_and_a_stream_stops_where_it_was(churn, tmp_path, capsys):
    source, out = tmp_path / "in.jsonl", tmp_path / "out.jsonl"
    lines = [json.dumps(r) + "\n" for r in ROWS]
    source.write_text("".join(lines[:3]))
    home = str(churn.store.path)
    stream = ["stream", "-p", home, "--model", "churn", "--in", str(source), "--out", str(out), "--once"]
    assert main(stream) == 0
    churn.withdraw("churn", **WHO)
    with open(source, "a") as handle:
        handle.write("".join(lines[3:]))
    assert main(stream) == 3
    assert "keeps its position" in capsys.readouterr().err
    assert (
        main(["score", "-p", home, "--model", "churn@2", "--in", str(source), "--out", str(out) + "2"]) == 3
    )
    assert "taken out of use" in capsys.readouterr().err
    churn.rollback("churn", **WHO)
    assert main(stream) == 0
    offsets = [json.loads(line)["offset"] for line in out.read_text().splitlines()]
    assert len(offsets) == len(set(offsets)) == len(ROWS)
    capsys.readouterr()


# ---- files deleted


def test_a_version_that_is_not_live_can_be_deleted_and_its_number_stays(churn):
    offered = {i["id"]: i for i in space.disk_space(churn.store)["items"] if i["kind"] == "version"}
    assert set(offered) == {"version:churn@1"}
    assert not offered["version:churn@1"]["safe"]
    with pytest.raises(PipelineError, match="still needed"):
        space.free_space(churn.store, ["version:churn@1"])
    space.free_space(churn.store, ["version:churn@1"], accept_losses=True)
    assert [v["version"] for v in only(churn)["versions"]] == [2]
    assert only(churn)["back_to"] is None
    with pytest.raises(PipelineError, match="were deleted"):
        registry.resolve(churn.store, "churn@1")
    churn.withdraw("churn@2", **WHO)
    space.free_space(churn.store, ["version:churn@2"], accept_losses=True)
    assert churn.models() == []
    assert churn.register(1, "churn")["version"] == 3


def test_a_forecast_from_elsewhere_says_what_is_not_known(tmp_path):
    p = start_forecast(tmp_path, shops())
    p.split("sales", horizon=4, folds=3)
    p.register(p.train("baseline"), "sales")
    p.package("sales@1", tmp_path / "sales.lcml")
    far = lc.create(tmp_path / "far", "forecasting")
    far.add_model(tmp_path / "sales.lcml")
    gates = {g["gate"]: g for g in registry.gates(far.store, "sales", 1)}
    assert gates["intact"]["passed"]
    assert not gates["better than the simple guess"]["known"]


def test_what_needs_the_training_rows_does_not_take_those_of_another_run(churn, other, csv, tmp_path):
    """Run 1 and split 1 are there too, in the project that the model moves to, and they are not its own."""
    churn.package("churn@2", tmp_path / "m.lcml")
    other.add(csv, "people")
    other.roles("people", left="target", id="id")
    other.split("people")
    other.register(other.train("logistic"), "churn", meant_for="calls", not_meant_for="prices", contact="Ada")
    other.promote("churn", 1, waive=True, **WHO)
    assert other.add_model(tmp_path / "m.lcml")["version"] == 2
    assert other.model_card("churn@2")["run"] is None
    with pytest.raises(PipelineError, match="not made in this project"):
        other.renew("churn@2", csv)
    with pytest.raises(PipelineError, match="no test rows in this project"):
        other.compare_versions("churn@2")
    gate = {g["gate"]: g for g in registry.gates(other.store, "churn", 2)}["not worse than production"]
    assert gate["known"] is False
    found = other.compare_versions("churn@2", source=str(csv), actual="left")
    assert found["verdict"] == "unknown" and "made in another project" in found["words"]
    other.promote("churn", 2, waive=True, **WHO)
    gate = {g["gate"]: g for g in registry.gates(other.store, "churn", 1)}["not worse than production"]
    assert not gate["passed"] and "version 2, in production, was trained in another project" in gate["detail"]
