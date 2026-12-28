"""A model in use: every way to answer keeps the same record, and the view tells drift and lost accuracy."""

import json
from datetime import UTC, date, datetime, timedelta
from typing import ClassVar

import numpy as np
import polars as pl
import pytest
from conftest import people
from fastapi.testclient import TestClient
from test_forecasting import shops
from test_forecasting import start as start_forecast
from test_multiclass import medals
from test_multiclass import start as start_medals

import lowcodeml as lc
from lowcodeml import registry, watch
from lowcodeml.actions import run_action
from lowcodeml.cli import main
from lowcodeml.portable import PipelineError
from lowcodeml.scoring import Scorer, score_file
from lowcodeml.serve import create_app
from lowcodeml.stream import FileSource, JsonlSink, run_stream

DAY = datetime(2026, 3, 2, 12, tzinfo=UTC)  # a Monday


@pytest.fixture
def churn(split):
    """A registered model that knows people by their id."""
    split.register(split.train("logistic"), "churn")
    return split


def folder(p, name="churn"):
    return p.store.path / "models" / name / "0001"


def on_day(monkeypatch, number: int) -> None:
    monkeypatch.setattr(watch, "clock", lambda: (DAY + timedelta(days=number)).timestamp())


def newcomers(rows: int, seed: int, first: int) -> pl.DataFrame:
    return people(rows, seed).with_columns(
        pl.col("day").cast(pl.String), id=pl.int_range(first, first + rows)
    )


def use(p, tmp_path, frame: pl.DataFrame, name="churn") -> None:
    frame.write_parquet(tmp_path / "in.parquet")
    path = folder(p, name)
    with watch.recorder_for(path, None) as recorder:
        score_file(Scorer(path), tmp_path / "in.parquet", tmp_path / "out.csv", recorder=recorder)


def stored(p, name="churn") -> str:
    return "".join(f.read_text() for f in sorted((p.store.path / "live" / name / "0001").iterdir()))


def test_every_way_to_answer_keeps_the_same_record(churn, tmp_path):
    frame = newcomers(60, 9, 1000).drop("left")
    rows, path = frame.to_dicts(), folder(churn)
    frame.write_csv(tmp_path / "new.csv")
    (tmp_path / "in.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    bundle = registry.OpenBundle(path)

    with TestClient(create_app(path, watch=tmp_path / "http")) as client:
        assert "prediction_ids" not in client.post("/v1/predict", json={"rows": rows[:20]}).json()
        client.post("/v1/predict", json={"rows": rows[20:]})
    with watch.recorder_for(path, tmp_path / "file", bundle) as recorder:
        score_file(bundle.scorer, tmp_path / "new.csv", tmp_path / "out.csv", recorder=recorder)
    with watch.recorder_for(path, tmp_path / "stream", bundle) as recorder:
        source = FileSource(tmp_path / "in.jsonl", tmp_path / "at.json")
        sinks = JsonlSink(tmp_path / "s.jsonl"), JsonlSink(tmp_path / "bad.jsonl")
        run_stream(bundle.scorer, source, *sinks, max_rows=7, follow=False, recorder=recorder)

    days = [watch._days(tmp_path / way) for way in ("http", "file", "stream")]
    assert days[0] == days[1] == days[2]
    (total,) = days[0].values()
    assert total["rows"] == 60
    assert total["columns"]["age"]["missing"] == frame["age"].null_count()
    assert "id" not in total["columns"]
    answers = [watch._lines(tmp_path / way, "answers").select("k", "a") for way in ("http", "file", "stream")]
    for other in answers[1:]:
        assert answers[0]["a"].equals(other["a"])
        # Each folder has a secret of its own, so the same id is another key in each.
        assert other["k"].n_unique() == 60 and not set(answers[0]["k"]) & set(other["k"])
    expected = bundle.scorer.records(rows)[0]
    assert [float(a) for a in answers[0]["a"]] == [r["left_probability"] for r in expected]


def test_the_counts_match_a_drift_check(churn, tmp_path):
    frame = newcomers(1500, 5, 1000).with_columns(pl.col("income") * 1.5, city=pl.lit("Quito"))
    use(churn, tmp_path, frame)
    live, check = churn.live_use("churn@1"), churn.drift("churn@1", tmp_path / "in.parquet")
    assert live["drift"]["status"] == check["status"] == "alert"
    assert live["periods"][0]["shift"]["(prediction)"] == check["prediction"]["psi"]
    for column in check["columns"]:
        found = next(c for c in live["columns"] if c["column"] == column["column"])
        assert (found["psi"], found["status"]) == (column["psi"], column["status"])
        assert found["missing_now"] == column["missing_now"]
    assert next(c for c in live["columns"] if c["column"] == "city")["new_rows"] == 1500
    assert "Quito" not in stored(churn)  # values of new rows are never written
    assert '"1000"' not in stored(churn)


def test_drift_and_accuracy_over_time(churn, tmp_path, monkeypatch):
    """Two good days, then the world changes: the shift shows at once, the lost accuracy with the outcomes."""
    truth = []
    for day in range(4):
        on_day(monkeypatch, day)
        frame = newcomers(1200, 20 + day, 10_000 * (day + 1))
        if day >= 2:
            frame = frame.with_columns(
                pl.col("income") + 40, left=pl.Series(np.random.default_rng(day).choice(["yes", "no"], 1200))
            )
        truth.append(frame.select("id", "left"))
        use(churn, tmp_path, frame)
    before = churn.live_use("churn@1")
    assert before["every"] == "day"
    assert [p["from"] for p in before["periods"]] == ["2026-03-02", "2026-03-03", "2026-03-04", "2026-03-05"]
    assert [p["status"] for p in before["periods"]] == ["ok", "ok", "alert", "alert"]
    assert before["columns"][1]["column"] == "income"
    assert before["accuracy"] is None
    assert before["known"] == 0

    outcomes = pl.concat([*truth, pl.DataFrame({"id": [5], "left": ["yes"]})])
    outcomes.write_csv(tmp_path / "truth.csv")
    assert churn.add_outcomes("churn@1", tmp_path / "truth.csv") == {
        "added": 4800,
        "not_answered": 1,
        "model": "churn@1",
    }
    after = churn.live_use("churn@1")
    assert [p["known"] for p in after["periods"]] == [1200] * 4
    assert [p["worse"] for p in after["periods"]] == [False, False, True, True]
    assert after["accuracy"]["status"] == "alert"
    first = after["periods"][0]
    assert first["low"] < after["expected"] < first["high"]
    assert first["average_real"] == pytest.approx((truth[0]["left"] == "yes").mean())
    assert churn.live_use("churn@1", every="week")["periods"][0]["rows"] == 4800
    assert churn.store.audit_log()[-1]["event"] == "outcomes added"
    # A corrected outcome replaces the first one.
    truth[0].head(100).with_columns(left=pl.lit("no")).write_csv(tmp_path / "fixed.csv")
    churn.add_outcomes("churn@1", tmp_path / "fixed.csv")
    assert churn.live_use("churn@1")["periods"][0]["average_real"] < first["average_real"]


def test_the_range_of_a_score_is_honest():
    """The range should hold the score of the whole population about 19 times in 20."""
    rng = np.random.default_rng(1)

    class Fake:
        spec, forecasts = {"task": "classification", "classes": ["a", "b"], "threshold": 0.5}, False
        fitted: ClassVar[dict] = {}

    def sample(n):
        chance = rng.uniform(size=n)
        return pl.DataFrame({"a": chance, "real": (rng.uniform(size=n) < chance).astype(float)})

    usual, held = watch._accuracy(Fake, sample(20_000), "roc_auc", None)["score"], 0
    for _ in range(200):
        found = watch._accuracy(Fake, sample(300), "roc_auc", None)
        held += found["low"] <= usual <= found["high"]
    assert 180 <= held <= 198


def test_outcomes_that_do_not_fit(churn, tmp_path):
    truth = newcomers(50, 3, 1000)
    truth.write_csv(tmp_path / "truth.csv")
    with pytest.raises(PipelineError, match="No answers"):
        churn.add_outcomes("churn@1", tmp_path / "truth.csv")
    use(churn, tmp_path, truth)
    truth.with_columns(id=pl.col("id") + 5000).write_csv(tmp_path / "others.csv")
    with pytest.raises(PipelineError, match="None of these rows"):
        churn.add_outcomes("churn@1", tmp_path / "others.csv")
    truth.with_columns(left=pl.lit("maybe")).write_csv(tmp_path / "odd.csv")
    with pytest.raises(PipelineError, match="such as maybe"):
        churn.add_outcomes("churn@1", tmp_path / "odd.csv")
    with pytest.raises(PipelineError, match="no column 'who'"):
        churn.add_outcomes("churn@1", tmp_path / "truth.csv", key="who")
    renamed = truth.select(who="id", happened=pl.col("left").str.to_uppercase())
    renamed.write_csv(tmp_path / "renamed.csv")
    found = churn.add_outcomes("churn@1", tmp_path / "renamed.csv", key="who", actual="happened")
    assert found["added"] == 50


def test_the_service_takes_outcomes_and_gives_ids_when_the_model_has_none(project, tmp_path):
    project.roles("people", id="ignore")
    project.split("people")
    project.register(project.train("logistic"), "churn")
    rows = newcomers(40, 9, 1000)
    asked = rows.select("age", "income", "city").to_dicts()
    with TestClient(create_app(folder(project), watch=True)) as client:
        ids = client.post("/v1/predict", json={"rows": asked}).json()["prediction_ids"]
        assert len(set(ids)) == 40
        real = [{"id": i, "actual": a} for i, a in zip(ids, rows["left"], strict=True)]
        assert client.post("/v1/outcomes", json={"outcomes": real}).json() == {
            "received": 40,
            "matched": 40,
            "unknown": 0,
        }
        some = [real[0], {"id": "never asked", "actual": "no"}]
        assert client.post("/v1/outcomes", json={"outcomes": some}).json() == {
            "received": 2,
            "matched": 1,
            "unknown": 1,
        }
        assert client.post("/v1/outcomes", json={"outcomes": [{"id": "x", "actual": 7}]}).status_code == 422
        assert "lowcodeml_watch_errors_total 0" in client.get("/metrics").text
    live = project.live_use("churn@1")
    assert (live["rows"], live["known"]) == (40, 40)
    assert live["drift"] is None  # 40 rows say nothing about drift
    assert live["accuracy"]["known"] == 40
    with TestClient(create_app(folder(project))) as client:
        assert "--watch" in client.post("/v1/outcomes", json={"outcomes": real}).json()["title"]


def test_a_full_disk_does_not_stop_the_answers(churn, monkeypatch, capsys):
    def full(*_):
        raise OSError("No space left on device")

    monkeypatch.setattr(watch, "write_json", full)
    (churn.store.path / "live" / "churn" / "0001").mkdir(parents=True)
    (churn.store.path / "live" / "churn" / "0001" / "model.json").write_text(
        json.dumps({"model": "churn", "sha256": Scorer(folder(churn)).sha256})
    )
    app = create_app(folder(churn), watch=True)
    with TestClient(app) as client:
        assert (
            client.post("/v1/predict", json={"rows": newcomers(5, 1, 1).drop("left").to_dicts()}).status_code
            == 200
        )
    assert "No space left" in capsys.readouterr().err


def test_three_classes(tmp_path):
    p = start_medals(tmp_path, medals())
    p.split("medals")
    p.register(p.train("logistic", metric="log_loss"), "medal")
    frame = medals(400, seed=9).with_columns(id=pl.int_range(1000, 1400))
    use(p, tmp_path, frame, "medal")
    p.add_outcomes("medal@1", tmp_path / "in.parquet")
    live = p.live_use("medal@1")
    assert live["metric"] == "accuracy"  # single answers are not enough for log loss
    said = pl.read_csv(tmp_path / "out.csv")["medal"]
    assert live["accuracy"]["score"] == pytest.approx((said == frame["medal"]).mean())
    assert live["accuracy"]["status"] == "ok"


def test_numbers_and_groups(tmp_path):
    p = lc.create(tmp_path / "money", task="regression")
    frame = people(400).with_columns(owed=pl.col("income") * 2 + 5)
    frame.write_csv(tmp_path / "people.csv")
    p.add(tmp_path / "people.csv")
    p.roles("people", owed="target", id="id", day="ignore", left="ignore")
    p.split("people")
    p.register(p.train("ridge", metric="mae"), "owed")
    use(p, tmp_path, frame.with_columns(pl.col("day").cast(pl.String)), "owed")
    p.add_outcomes("owed@1", tmp_path / "in.parquet")
    live = p.live_use("owed@1", min_rows=100)
    said = pl.read_csv(tmp_path / "out.csv")["owed"]
    assert live["metric"] == "mae"
    assert live["accuracy"]["score"] == pytest.approx((said - frame["owed"]).abs().mean())

    p.register(p.find_groups("people", 3, features=["age", "income", "city"]), "kinds")
    use(p, tmp_path, frame.with_columns(pl.col("day").cast(pl.String)), "kinds")
    live = p.live_use("kinds@1", min_rows=100)
    assert live["drift"]["status"] == "ok"
    assert live["metric"] is None
    with pytest.raises(PipelineError, match="no real outcome"):
        p.add_outcomes("kinds@1", tmp_path / "in.parquet")


def test_a_forecast_meets_what_happened(tmp_path):
    everything = shops()
    known = everything.filter(pl.col("month") < date(2023, 9, 1))
    p = start_forecast(tmp_path, known)
    p.split("sales", horizon=4, folds=3)
    p.register(p.train("baseline"), "demand")
    use(p, tmp_path, known.with_columns(pl.col("month").cast(pl.String)), "demand")
    waiting = p.live_use("demand@1")
    assert [q["from"] for q in waiting["periods"]] == [f"2023-{m}-01" for m in ("09", "10", "11", "12")]
    assert waiting["drift"] is None
    everything.write_csv(tmp_path / "later.csv")
    assert p.add_outcomes("demand@1", tmp_path / "later.csv")["added"] == 12
    live = p.live_use("demand@1")
    assert live["metric"] == "wape"
    assert live["known"] == 12
    real = everything.filter(pl.col("month") == date(2023, 9, 1))["sales"].mean()
    assert live["periods"][0]["average_real"] == pytest.approx(real)
    assert 0 < live["periods"][0]["score"] < 0.3
    assert live["accuracy"] is None  # three shops a month are too few for a verdict


def test_a_record_from_another_computer(churn, tmp_path):
    lcml = registry.package(churn.store, "churn@1", tmp_path / "churn.lcml")
    rows = newcomers(30, 9, 1000).to_dicts()
    with pytest.raises(PipelineError, match="--watch FOLDER"):
        create_app(lcml, watch=True)
    with TestClient(create_app(lcml, watch=tmp_path / "far")) as client:
        client.post("/v1/predict", json={"rows": rows})
    for _ in range(2):  # a second time adds nothing
        churn.collect_live_use("churn@1", tmp_path / "far")
        assert churn.live_use("churn@1")["rows"] == 30
    churn.register(churn.train("logistic", params={"C": 0.01}), "churn")
    with pytest.raises(PipelineError, match="another model"):
        churn.collect_live_use("churn@2", tmp_path / "far")


def test_command_line_and_app_actions(churn, tmp_path, capsys):
    p, at = churn, ["-p", str(churn.store.path)]
    frame = newcomers(1300, 8, 1000)
    frame.with_columns(pl.col("income") * 3).write_csv(tmp_path / "new.csv")
    assert main(["live", *at, "--model", "churn@1"]) == 0
    assert "--watch" in capsys.readouterr().out
    files = ["--in", str(tmp_path / "new.csv"), "--out", str(tmp_path / "out.csv")]
    assert main(["score", *at, "--model", "churn@1", *files, "--watch"]) == 0
    assert main(["live", *at, "--model", "churn@1", "--outcomes", str(tmp_path / "new.csv")]) == 5
    shown = capsys.readouterr()
    assert "Drift ALERT" in shown.out
    assert "income" in shown.out
    assert "1,300 outcomes matched" in shown.err
    with pytest.raises(PipelineError, match="registered model"):
        run_action(p.store, "score", {"source": "people", "run": "0001", "live": True})
    p.add(tmp_path / "new.csv")
    run_action(p.store, "score", {"source": "new", "model": "churn@1", "name": "again.csv", "live": True})
    assert run_action(p.store, "live_use", {"model": "churn@1"})["rows"] == 2600


def test_the_record_can_be_deleted_to_free_space(churn, tmp_path):
    use(churn, tmp_path, newcomers(30, 9, 1000))
    (item,) = [i for i in churn.disk_space()["items"] if i["kind"] == "live"]
    assert item["id"] == "live:churn@1"
    assert not item["safe"]
    with pytest.raises(PipelineError, match="still needed"):
        churn.free_space([item["id"]])
    churn.free_space([item["id"]], accept_losses=True)
    assert churn.live_use("churn@1")["periods"] == []
    use(churn, tmp_path, newcomers(30, 9, 1000))
    assert churn.live_use("churn@1")["rows"] == 30


def test_a_torn_line_is_left_out(churn, tmp_path):
    use(churn, tmp_path, newcomers(30, 9, 1000))
    (file,) = (churn.store.path / "live" / "churn" / "0001").glob("answers-*")
    file.write_bytes(file.read_bytes()[:-5])
    assert watch._lines(file.parent, "answers").height == 29


def test_one_bad_row_does_not_slow_the_whole_batch(churn, tmp_path, monkeypatch):
    rows = newcomers(64, 9, 1000).drop("left").to_dicts()
    rows[37]["income"] = "a lot"
    (tmp_path / "in.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    calls, scorer = [], Scorer(folder(churn))
    read = scorer.read_records
    monkeypatch.setattr(scorer, "read_records", lambda part: calls.append(len(part)) or read(part))
    source = FileSource(tmp_path / "in.jsonl", tmp_path / "at.json")
    with watch.recorder_for(folder(churn)) as recorder:
        sinks = JsonlSink(tmp_path / "s.jsonl"), JsonlSink(tmp_path / "bad.jsonl")
        totals = run_stream(scorer, source, *sinks, follow=False, recorder=recorder)
    assert (totals["scored"], totals["rejected"]) == (63, 1)
    assert calls == [64]  # the bad row is found and taken out, and the rest is scored at once
    ids = [json.loads(line)["id"] for line in (tmp_path / "s.jsonl").read_text().splitlines()]
    assert ids == [r["id"] for i, r in enumerate(rows) if i != 37]
    assert churn.live_use("churn@1")["rows"] == 63  # nothing counts twice
