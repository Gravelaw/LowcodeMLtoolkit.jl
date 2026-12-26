"""A running service or stream goes along with production, without a lost answer or a lost record."""

import json
import threading

import pytest
from conftest import PATIENCE, people
from fastapi.testclient import TestClient

from lowcodeml import follow, registry
from lowcodeml.cli import main
from lowcodeml.follow import Follower
from lowcodeml.serve import create_app
from lowcodeml.stream import FileSource, JsonlSink, run_stream

WHO = {"by": "dana", "reason": "test"}
ROWS = people(6, 9).select("age", "income", "city").to_dicts()


@pytest.fixture
def churn(project, monkeypatch):
    """Two versions of a model without an id, the first one in production. Production is looked at each time."""
    monkeypatch.setattr(follow, "CHECK_SECONDS", 0)
    project.roles("people", id="ignore")
    project.split("people")
    project.register(project.train("logistic"), "churn")
    project.register(project.train("lightgbm"), "churn")
    project.promote("churn", 1, waive=True, **WHO)
    return project


def live(churn):
    return registry.resolve(churn.store, "churn")


def asked(client):
    answer = client.post("/v1/predict", json={"rows": ROWS}).json()
    return answer["model"]["version"], answer


def test_the_service_changes_with_production_and_a_fixed_version_does_not(churn, monkeypatch):
    monkeypatch.setattr(follow, "CHECK_SECONDS", 0.05)
    moved, change = threading.Event(), Follower._change_to
    monkeypatch.setattr(Follower, "_change_to", lambda self, new: (change(self, new), moved.set()))
    with (
        TestClient(create_app(live(churn), follow=True)) as follows,
        TestClient(create_app(live(churn))) as fixed,
    ):
        assert follows.get("/health").json()["follows_production"] is True
        for step, version in ((lambda: churn.promote("churn", 2, waive=True, **WHO), 2), (None, 1)):
            moved.clear()
            step() if step else churn.rollback("churn", **WHO)
            assert moved.wait(PATIENCE)
            assert asked(follows)[0] == follows.get("/health").json()["version"] == version
            assert follows.get("/v1/schema").json()["model"]["version"] == version
            assert asked(fixed)[0] == fixed.get("/health").json()["version"] == 1


def test_a_version_that_cannot_be_opened_leaves_the_old_one_answering(churn, monkeypatch, capsys):
    app = create_app(live(churn), follow=True)
    client, follower = TestClient(app), app.state.follower
    churn.promote("churn", 2, waive=True, **WHO)
    card = live(churn) / "model.json"
    kept = card.read_bytes()
    card.write_bytes(kept + b" ")
    assert not follower.look()
    assert not follower.look()  # said once, not every few seconds
    assert asked(client)[0] == 1
    assert client.get("/health").json()["could_not_open_version"] == 2
    assert capsys.readouterr().err.count("Version 2 cannot be opened") == 1
    card.write_bytes(kept)
    monkeypatch.setattr(follow, "RETRY_SECONDS", 0)
    follower._retry = 0
    assert follower.look()
    assert asked(client)[0] == 2
    assert "could_not_open_version" not in client.get("/health").json()


def test_records_and_outcomes_go_to_the_version_that_answered(churn):
    app = create_app(live(churn), follow=True, watch=True)
    follower = app.state.follower
    with TestClient(app) as client:
        first = asked(client)[1]
        with follower.use() as before:  # an answer that is still being made while production changes
            churn.promote("churn", 2, waive=True, **WHO)
            follower.look()
            assert follower.now.version == 2
            assert not before.recorder._ended
        assert before.recorder._ended
        second = asked(client)[1]
        assert (first["model"]["version"], second["model"]["version"]) == (1, 2)
        no = client.get("/v1/schema").json()["classes"][0]
        real = [{"id": i, "actual": no} for i in first["prediction_ids"] + second["prediction_ids"][:2]]
        assert client.post("/v1/outcomes", json={"outcomes": real}).json() == {
            "received": 8,
            "matched": 8,
            "unknown": 0,
        }
    one, two = (churn.live_use(f"churn@{v}") for v in (1, 2))
    assert (one["rows"], one["known"], two["rows"], two["known"]) == (6, 6, 6, 2)


def test_a_folder_for_the_record_gets_one_inside_per_further_version(churn, tmp_path):
    use = tmp_path / "use"
    follower = Follower(live(churn), follow=True, watch=use)
    churn.promote("churn", 2, waive=True, **WHO)
    assert follower.look()
    follower.close()
    assert json.loads((use / "model.json").read_text()) != json.loads((use / "0002/model.json").read_text())


def test_a_stream_goes_along_between_two_batches(churn, tmp_path):
    (tmp_path / "in.jsonl").write_text("".join(json.dumps(r) + "\n" for r in ROWS))
    follower = Follower(live(churn), follow=True)
    names = [follower.now.scorer.sha256[:16]]

    class Source(FileSource):
        def commit(self, position):
            super().commit(position)
            if len(names) == 1:
                churn.promote("churn", 2, waive=True, **WHO)
                names.append(registry.OpenBundle(live(churn)).scorer.sha256[:16])

    source = Source(tmp_path / "in.jsonl", tmp_path / "c.json")
    out = JsonlSink(tmp_path / "out.jsonl"), JsonlSink(tmp_path / "bad.jsonl")
    run_stream(follower.now.scorer, source, *out, max_rows=3, follow=False, follower=follower)
    rows = [json.loads(line) for line in (tmp_path / "out.jsonl").read_text().splitlines()]
    assert [r["model"] for r in rows] == [names[0]] * 3 + [names[1]] * 3


def test_only_a_name_without_a_version_follows(churn, monkeypatch):
    seen = {}
    monkeypatch.setattr("lowcodeml.serve.serve", lambda *a, follow, **k: seen.update({model: follow}))
    path = str(churn.store.path)
    for model in ("churn", "churn@production", "churn@1", str(live(churn))):
        assert main(["serve", "-p", path, "--model", model]) == 0
    assert list(seen.values()) == [True, True, False, False]


def test_a_version_that_needs_more_columns_is_held_back(churn):
    churn.roles("people", income="ignore")
    churn.register(churn.train("logistic"), "churn")
    churn.promote("churn", 3, waive=True, **WHO)
    gate = next(g for g in registry.gates(churn.store, "churn", 2) if "same rows" in g["gate"])
    assert not gate["passed"]
    assert gate["waivable"]
    assert "Needs income, which version 3 does not" in gate["detail"]
    churn.promote("churn", 2, waive=True, **WHO)
    assert next(g for g in registry.gates(churn.store, "churn", 3) if "same rows" in g["gate"])["passed"]
