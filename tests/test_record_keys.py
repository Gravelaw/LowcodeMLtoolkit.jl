"""The record of live use does not tell whose rows it holds, and older days can be deleted."""

import hashlib
import json
import os
import shutil
from datetime import UTC, datetime, timedelta

import polars as pl
import pytest
from fastapi.testclient import TestClient
from test_watch import newcomers, use

from lowcodeml import PipelineError, alerts, record_keys, registry, watch
from lowcodeml.cli import main
from lowcodeml.serve import create_app

WHO = {"by": "dana", "reason": "test"}


@pytest.fixture(params=["lightgbm", "neural_network"])
def churn(split, request):
    split.register(split.train(request.param), "churn")
    split.promote("churn", 1, waive=True, **WHO)
    return split


def live(project):
    return project.store.path / "live" / "churn" / "0001"


def keys(folder):
    return {json.loads(x)["k"] for p in folder.glob("[ao]*.jsonl") for x in p.read_text().splitlines()}


def test_a_list_of_all_ids_does_not_give_the_owner_of_a_line(churn, tmp_path):
    rows = newcomers(50, 3, 1000)
    use(churn, tmp_path, rows)
    found = keys(live(churn))
    assert len(found) == 50
    ids = [str(i) for i in range(5000)]
    for length in (16, 24, 32, 64):  # what anybody could work out
        assert not found & {hashlib.sha256(i.encode()).hexdigest()[:length] for i in ids}
    assert not [p for p in (churn.store.path / "live").rglob("*") if "secret" in p.name]
    with_secret = record_keys.sealed(record_keys.plain(pl.Series(ids)), record_keys.of(live(churn))[0])
    assert found <= set(with_secret)
    rows.select("id", "left").write_csv(tmp_path / "truth.csv")
    assert churn.add_outcomes("churn", tmp_path / "truth.csv")["added"] == 50


def test_a_record_from_before_there_was_a_secret_gets_one(churn, tmp_path):
    rows = newcomers(60, 3, 1000)
    use(churn, tmp_path, rows.head(40))
    [answers] = live(churn).glob("answers-*")
    lines = [json.loads(x) for x in answers.read_text().splitlines()]
    plain = record_keys.plain(rows["id"].head(40).cast(pl.String))
    answers.write_text("".join(json.dumps({**x, "k": k}) + "\n" for x, k in zip(lines, plain, strict=True)))
    mark = json.loads((live(churn) / "model.json").read_text())
    (live(churn) / "model.json").write_text(json.dumps({k: v for k, v in mark.items() if k != "sealed"}))
    rows.head(30).select("id", "left").write_csv(tmp_path / "truth.csv")
    assert churn.add_outcomes("churn", tmp_path / "truth.csv")["added"] == 30  # read with its secret
    use(churn, tmp_path, rows.tail(20))  # the old file could still be written to by an old service
    assert min(map(len, keys(live(churn)))) == record_keys.PLAIN
    os.utime(answers, (0, 0))
    use(churn, tmp_path, rows.tail(20))
    assert {len(k) for k in keys(live(churn))} == {24}
    seen = churn.live_use("churn")
    assert (seen["known"], len(watch._lines(live(churn), "answers"))) == (30, 60)


def test_a_record_from_another_computer_needs_its_secret(churn, tmp_path):
    lcml = churn.package("churn@1", tmp_path / "churn.lcml")
    rows, far = newcomers(80, 3, 1000), tmp_path / "far"
    with TestClient(create_app(lcml, watch=far)) as client:
        sent = {"rows": rows.head(50).drop("left").to_dicts()}
        assert client.post("/v1/predict", json=sent).status_code == 200
        told = [{"id": i, "actual": a} for i, a in rows.head(60).select("id", "left").rows()]
        said = client.post("/v1/outcomes", json={"outcomes": told}).json()
        assert (said["received"], said["matched"], said["unknown"]) == (60, 50, 10)
    use(churn, tmp_path, rows.tail(30))
    brought = tmp_path / "brought"
    shutil.copytree(far, brought / "far")
    with pytest.raises(PipelineError, match=r"far\.secret\.json"):
        churn.collect_live_use("churn", brought / "far")
    shutil.copyfile(tmp_path / "far.secret.json", brought / "far.secret.json")
    churn.collect_live_use("churn", brought / "far")
    assert churn.live_use("churn")["known"] == 50
    rows.select("id", "left").write_csv(tmp_path / "truth.csv")
    assert churn.add_outcomes("churn", tmp_path / "truth.csv") == {
        "added": 80,
        "not_answered": 0,
        "model": "churn",
    }
    assert churn.live_use("churn")["known"] == 80


def test_older_days_are_deleted_when_somebody_says_so(churn, tmp_path, monkeypatch, capsys):
    today = datetime.now(UTC)
    rows = newcomers(90, 3, 1000)
    for number, ago in enumerate((400, 100, 5)):
        moment = (today - timedelta(days=ago)).timestamp()
        monkeypatch.setattr(watch, "clock", lambda moment=moment: moment)
        part = rows.slice(30 * number, 30)
        use(churn, tmp_path, part)
        part.select("id", "left").write_csv(tmp_path / "truth.csv")
        churn.add_outcomes("churn", tmp_path / "truth.csv")
    monkeypatch.setattr(watch, "clock", today.timestamp)
    assert churn.live_use("churn")["keep"] is None
    home = ["live", "-p", str(churn.store.path), "--model", "churn"]
    main([*home, "--forget", "365"])
    assert "1 older days were deleted" in capsys.readouterr().err
    seen = churn.live_use("churn")
    assert (seen["rows"], seen["known"]) == (60, 60)
    assert churn.keep_live_use("churn", 50)["deleted_days"] == 1
    churn.outcomes_arrive("churn", silence="no")  # says nothing about how long
    assert churn.live_use("churn")["keep"] == 50
    # With a new day the oldest one goes by itself.
    monkeypatch.setattr(watch, "clock", (today + timedelta(days=60)).timestamp)
    use(churn, tmp_path, rows.head(30))
    assert churn.live_use("churn")["rows"] == 30
    assert churn.keep_live_use("churn", None)["keep"] is None
    assert churn.live_use("churn")["keep"] is None
    for wrong in (0, True, 1.5):
        with pytest.raises(PipelineError, match="whole number"):
            churn.keep_live_use("churn", wrong)
    assert registry.resolve(churn.store, "churn")


def test_the_end_date_holds_for_versions_that_nobody_asks_any_more(churn, tmp_path, monkeypatch):
    rows, today = newcomers(60, 3, 1000), datetime.now(UTC)
    use(churn, tmp_path, rows)
    rows.select("id", "left").write_csv(tmp_path / "truth.csv")
    churn.add_outcomes("churn@1", tmp_path / "truth.csv")
    churn.register(churn.train("logistic"), "churn")
    churn.keep_live_use("churn", 30)
    old = live(churn)

    def kept():
        return [p.name for p in old.iterdir() if watch.FILES.fullmatch(p.name)]

    before = {p: p.read_bytes() for p in old.iterdir()}
    openers = {
        "another version answers": lambda: watch.recorder_for(
            registry.resolve(churn.store, "churn@2"), None
        ).close(),
        "the record of another version": lambda: churn.live_use("churn@2"),
        "the menu": lambda: alerts.current(churn.store),
        "disk space": lambda: watch.records(churn.store),
    }
    for number, (who, opens) in enumerate(openers.items()):
        monkeypatch.setattr(watch, "clock", (today + timedelta(days=10)).timestamp)
        opens()
        assert len(kept()) == 3, who
        monkeypatch.setattr(watch, "clock", (today + timedelta(days=50 + number)).timestamp)
        opens()
        assert kept() == [], who
        for path, data in before.items():
            path.write_bytes(data)


def test_other_users_of_the_computer_cannot_read_the_secret(churn, tmp_path):
    use(churn, tmp_path, newcomers(5, 3, 1000))
    if os.name != "nt":
        assert (churn.store.path / "live-secrets.json").stat().st_mode & 0o007 == 0
