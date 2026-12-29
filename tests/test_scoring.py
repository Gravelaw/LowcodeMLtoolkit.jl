"""One model gives one answer, whichever way the rows arrive."""

import json

import numpy as np
import polars as pl
import pytest
from conftest import people
from fastapi.testclient import TestClient

from lowcodeml import PipelineError
from lowcodeml.actions import run_action
from lowcodeml.scoring import Scorer
from lowcodeml.serve import create_app
from lowcodeml.stream import FileSource, JsonlSink, run_stream


@pytest.fixture
def model(split):
    """A registered model folder with a derived column."""
    split.steps("people", [{"op": "derive", "name": "ratio", "formula": "income / 10"}])
    split.split("people")
    split.register(split.train("lightgbm", params={"n_estimators": 20}), "churn")
    return split.store.path / "models" / "churn" / "0001"


@pytest.fixture
def new_rows(tmp_path):
    """Rows the model never saw, without the answer, as a file and as JSON records."""
    frame = (
        people(60, seed=9)
        .drop("left")
        .with_columns(pl.col("day").cast(pl.String), id=pl.int_range(1000, 1060))
    )
    frame.write_csv(tmp_path / "new.csv")
    frame.write_parquet(tmp_path / "new.parquet")
    return tmp_path / "new.csv", frame.to_dicts()


def test_file_records_stream_and_service_agree(split, model, new_rows, tmp_path):
    path, records = new_rows
    split.predict(1, path, tmp_path / "out.csv", output="both")
    split.predict(1, tmp_path / "new.parquet", tmp_path / "out.parquet", output="both")
    expected = pl.read_csv(tmp_path / "out.csv").to_dicts()
    assert pl.read_parquet(tmp_path / "out.parquet").to_dicts() == expected

    scorer = Scorer(model)
    assert scorer.records(records)[0] == expected
    assert [scorer.records([r])[0][0] for r in records] == expected

    with TestClient(create_app(model)) as client:
        assert client.post("/v1/predict", json={"rows": records}).json()["predictions"] == expected

    (tmp_path / "in.jsonl").write_text("".join(json.dumps(r) + "\n" for r in records))
    source = FileSource(tmp_path / "in.jsonl", tmp_path / "at.json")
    run_stream(
        scorer, source, JsonlSink(tmp_path / "s.jsonl"), JsonlSink(tmp_path / "bad.jsonl"), follow=False
    )
    streamed = [json.loads(line) for line in (tmp_path / "s.jsonl").read_text().splitlines()]
    assert [{k: r[k] for k in expected[0]} for r in streamed] == expected


def test_scoring_answers_every_row(split, tmp_path, csv):
    split.steps(
        "people", [{"op": "filter", "formula": "income < 30"}, {"op": "dedupe", "columns": ["branch"]}]
    )
    split.split("people", folds=2, test_size=0)
    split.train("logistic")
    assert split.predict(1, csv, tmp_path / "out.csv")["rows"] == 400


def test_bad_values_stop_the_file_and_leave_no_output(split, tmp_path):
    split.train("logistic")
    (tmp_path / "bad.csv").write_text("id,age,income,city\n1,30,40,Rome\n2,old,40,Rome\n")
    with pytest.raises(PipelineError) as refused:
        split.predict(1, tmp_path / "bad.csv", tmp_path / "out.csv")
    assert refused.value.details[0] == {
        **{"row": 2, "column": "age", "message": "does not fit type number"},
        **{"code": "wrong_type", "expected": "decimal numbers"},
    }
    (tmp_path / "bad.csv").write_text("id,age\n1,30\n")
    with pytest.raises(PipelineError, match="Missing columns: income, city"):
        split.predict(1, tmp_path / "bad.csv", tmp_path / "out.csv")
    assert not list(tmp_path.glob("*out.csv*"))


def test_unknown_labels_are_reported(split, new_rows):
    split.train("logistic")
    row = {**new_rows[1][0], "city": "Paris"}
    assert (
        Scorer(split.store.path / "runs/0001").records([row])[1][-1].startswith("city: 1 value(s) never seen")
    )


def test_output_contract(split, new_rows, tmp_path):
    split.train("logistic")
    example = tmp_path / "example.csv"
    ids = [r["id"] for r in new_rows[1]]
    pl.DataFrame({"Answer": [0] * 60, "id": ids}).write_csv(example)
    split.predict(1, new_rows[0], tmp_path / "out.csv", contract=example)
    assert pl.read_csv(tmp_path / "out.csv").columns == ["Answer", "id"]
    pl.DataFrame({"id": [*ids[1:], 5], "Answer": [0] * 60}).write_csv(example)
    with pytest.raises(PipelineError, match="1 missing, 1 unexpected"):
        split.predict(1, new_rows[0], tmp_path / "out.csv", contract=example)


def test_run_key_does_not_redo_finished_work(split, new_rows, tmp_path):
    split.train("logistic")
    out = tmp_path / "out.csv"
    first = split.predict(1, new_rows[0], out, run_key="june")
    assert not first["unchanged"]
    assert split.predict(1, new_rows[0], out, run_key="june")["unchanged"]
    out.write_text("damaged")
    assert not split.predict(1, new_rows[0], out, run_key="june")["unchanged"]


def test_tables_with_a_title_row_or_unnamed_columns_can_be_scored(split, tmp_path):
    """The project's own copy is read with the settings found at import, not detected again."""
    import openpyxl

    book = openpyxl.Workbook()
    for row in (["id", "age", "income", "city", None], [1, 30, 40, "Rome", "x"], [2, None, 50, "Oslo", "y"]):
        book.active.append(row)
    book.save(tmp_path / "b.xlsx")
    (tmp_path / "c.csv").write_text("My report\nid;age;income;city\n1;30;40;Rome\n2;;50;Oslo\n")
    split.train("logistic")
    split.add(tmp_path / "b.xlsx", "book", like="people")
    split.add(tmp_path / "c.csv", "titled", like="people", header_row=2)
    outputs = []
    for table in ("book", "titled"):
        split.predict(1, table, tmp_path / f"{table}.csv", output="probability")
        outputs.append((tmp_path / f"{table}.csv").read_bytes())
    assert outputs[0] == outputs[1]


def test_stream_resumes_and_rejects(model, new_rows, tmp_path):
    source, out, bad = tmp_path / "in.jsonl", tmp_path / "out.jsonl", tmp_path / "bad.jsonl"
    lines = [json.dumps(r) for r in new_rows[1][:4]]
    scorer = Scorer(model)

    def go() -> dict:
        reader = FileSource(source, tmp_path / "at.json")
        return run_stream(scorer, reader, JsonlSink(out), JsonlSink(bad), follow=False)

    source.write_text(f"{lines[0]}\nnot json\n{{}}\n{lines[1]}\n{lines[2][:20]}")
    assert go() == {
        "scored": 2,
        "rejected": 2,
        "batches": 1,
        "unfinished_bytes": 20,
        "unseen_values": {},
    }  # the half line waits
    with open(source, "a") as handle:
        handle.write(f"{lines[2][20:]}\n")
    out.write_text(out.read_text() + '{"torn": ')  # as after a power cut
    assert go()["scored"] == 1
    assert go()["scored"] == 0
    assert [json.loads(x)["id"] for x in out.read_text().splitlines()] == [1000, 1001, 1002]
    reasons = [json.loads(x)["reason"] for x in bad.read_text().splitlines()]
    assert "not valid JSON" in reasons[0]
    source.write_text("{}\n")
    with pytest.raises(PipelineError):  # another file under the same name
        go()


def test_service_limits_and_key(model, new_rows):
    with TestClient(create_app(model, api_key="secret")) as client:
        assert client.get("/health").status_code == 200
        assert client.post("/v1/predict", json={"rows": new_rows[1]}).status_code == 401
        client.headers["Authorization"] = "Bearer secret"
        incomplete = client.post("/v1/predict", json={"rows": [{"age": 3}]})
        assert incomplete.status_code == 422
        told = {"row": 1, "column": "income", "message": "column is missing"}
        assert told | {"code": "missing_column", "expected": "decimal numbers"} in incomplete.json()["errors"]
        assert client.post("/v1/predict", json={"rows": new_rows[1], "strict": True}).status_code == 422
        too_many = [{"age": 1}] * 10_001
        assert client.post("/v1/predict", json={"rows": too_many}).status_code == 413
        assert client.get("/v1/schema").json()["target"] == "left"
        assert 'requests_total{status="422"} 2' in client.get("/metrics").text


def test_service_on_a_public_address_needs_a_key(model):
    from lowcodeml.serve import serve

    with pytest.raises(PipelineError, match="API key is required"):
        serve(model, "0.0.0.0")


def test_predictions_use_the_words_of_the_training_file(split, new_rows, tmp_path):
    """yes/no is read as a boolean, but the answer must be yes or no again, not true or false."""
    assert split.split("people", positive="yes")["classes"] == ["false", "true"]
    split.train("logistic")
    split.predict(1, new_rows[0], tmp_path / "out.csv", output="both")
    out = pl.read_csv(tmp_path / "out.csv")
    assert set(out["left"]) == {"yes", "no"}
    assert ((out["left"] == "yes") == (out["left_probability"] >= 0.5)).all()


def test_whole_labels_stored_as_decimals_are_known(tmp_path, project, csv):
    project.types("people", branch="category")
    project.roles("people", branch="feature")
    project.split("people")
    project.train("logistic")
    rows = pl.read_csv(csv).drop("left").with_columns(pl.col("day").str.to_date())
    rows.write_parquet(tmp_path / "whole.parquet")
    rows.with_columns(pl.col("branch").cast(pl.Float64)).write_parquet(tmp_path / "decimal.parquet")
    outputs = []
    for name in ("whole", "decimal"):
        done = project.predict(1, tmp_path / f"{name}.parquet", tmp_path / f"{name}.csv")
        assert done["notes"] == []
        outputs.append(done["output_sha256"])
    assert outputs[0] == outputs[1]
    rows.with_columns(pl.lit("Mars").alias("city")).write_csv(tmp_path / "mars.csv")
    notes = project.predict(1, tmp_path / "mars.csv", tmp_path / "out.csv")["notes"]
    assert "That is every value" in notes[0]


def test_the_input_is_never_overwritten(split, new_rows, tmp_path):
    split.train("logistic")
    before = new_rows[0].read_bytes()
    with pytest.raises(PipelineError, match="also the input"):
        split.predict(1, new_rows[0], tmp_path / "sub" / ".." / "new.csv")
    assert new_rows[0].read_bytes() == before


def test_an_output_open_in_another_program(split, new_rows, tmp_path, monkeypatch):
    split.train("logistic")

    def locked(*_):
        raise PermissionError

    monkeypatch.setattr("lowcodeml.scoring.replace", locked)
    with pytest.raises(PipelineError, match="Close it in other programs") as refused:
        split.predict(1, new_rows[0], tmp_path / "out.csv")
    assert refused.value.code == "file_open"
    assert not list(tmp_path.glob("*out.csv*"))


def test_predictions_record_the_run_and_version(split, model, new_rows, tmp_path):
    from lowcodeml.scoring import score_file

    done = score_file(Scorer(model), new_rows[0], tmp_path / "out.csv")
    assert (done["model_name"], done["model_version"], done["run_id"]) == ("churn", 1, "0001")
    done = split.predict(1, new_rows[0], tmp_path / "out.csv")
    assert (done["model_name"], done["model_version"], done["run_id"]) == (None, None, "0001")


def test_strange_records_do_not_stop_the_stream(model, new_rows, tmp_path):
    good = json.dumps(new_rows[1][0])
    half = json.dumps({**new_rows[1][1], "city": "\ud83d"})
    deep = '{"id": ' + "[" * 100_000 + "]" * 100_000 + "}"
    (tmp_path / "in.jsonl").write_text(f"{half}\n{deep}\n{good}\n{good}")
    source, bad = FileSource(tmp_path / "in.jsonl", tmp_path / "at.json"), tmp_path / "bad.jsonl"
    totals = run_stream(Scorer(model), source, JsonlSink(tmp_path / "o.jsonl"), JsonlSink(bad), follow=False)
    assert (totals["scored"], totals["rejected"], totals["unfinished_bytes"]) == (1, 2, len(good))
    assert "nested too deeply" in bad.read_text()


def test_service_answers_strange_requests(model, new_rows):
    with TestClient(create_app(model), raise_server_exceptions=False) as client:
        send = {"content-type": "application/json"}
        row = {**new_rows[1][0], "city": "\ud83d", "\ud83d": 1}
        for body in (json.dumps({"rows": [row]}), json.dumps({"rows": ["\ud83d"]})):
            answer = client.post("/v1/predict", content=body, headers=send)
            assert answer.status_code == 422
            assert answer.json()["errors"]
        client.app.state.follower.now.scorer.records = None  # any unexpected crash
        assert client.post("/v1/predict", json={"rows": new_rows[1]}).status_code == 500
        assert 'requests_total{status="500"} 1' in client.get("/metrics").text


@pytest.mark.parametrize("kind", ["logistic", "lightgbm", "catboost"])
def test_service_explains_its_predictions(split, new_rows, kind):
    run = split.train(kind)
    split.register(run, "why")
    folder = split.store.path / "models" / "why" / "0001"
    rows = new_rows[1][:3]
    with TestClient(create_app(folder)) as client:
        said = client.post("/v1/explain", json={"rows": rows}).json()["explanations"]
        predicted = client.post("/v1/predict", json={"rows": rows}).json()["predictions"]
        for why, row, answer in zip(said, rows, predicted, strict=True):
            assert why["prediction"] == pytest.approx(answer["left_probability"])
            total = why["start"] + sum(c["contribution"] for c in why["contributions"])
            assert 1 / (1 + np.exp(-total)) == pytest.approx(why["prediction"], abs=1e-4)
            assert why["id"] == row["id"]
        refused = client.post("/v1/explain", json={"rows": rows, "outcome": "yes"})
        assert refused.status_code == 422 and "three or more classes" in refused.json()["title"]
        assert client.post("/v1/explain", json={"rows": rows * 400}).status_code == 413


def test_a_linear_model_registered_earlier_says_what_to_do(split, new_rows):
    split.train("logistic")
    split.register(1, "old")
    folder = split.store.path / "models" / "old" / "0001"
    (folder / "explain.json").unlink()
    manifest = json.loads((folder / "manifest.json").read_text("utf-8"))
    del manifest["files"]["explain.json"]
    (folder / "manifest.json").write_text(json.dumps(manifest), "utf-8")
    with TestClient(create_app(folder)) as client:
        assert client.post("/v1/predict", json={"rows": new_rows[1][:1]}).status_code == 200
        answer = client.post("/v1/explain", json={"rows": new_rows[1][:1]})
    assert answer.status_code == 422 and "register its run again" in answer.json()["title"]


@pytest.mark.parametrize("kind", ["logistic", "lightgbm", "catboost"])
def test_reasons_beside_the_predictions(split, new_rows, tmp_path, kind):
    run, out = split.train(kind), tmp_path / "out.csv"
    done = split.predict(run, new_rows[0], out, reasons=2, run_key="a")
    assert done["columns"] == ["id", "left", "reason_1", "reason_2"] and done["reasons"] == 2
    split.add(new_rows[0], "fresh")
    first = split.explain_row(run, row=1, table="fresh")["contributions"][0]
    said = pl.read_csv(out)["reason_1"][0]
    assert said.startswith(f"{first['feature']} = ") and said.endswith(f"({first['contribution']:+.3g})")
    assert split.predict(run, new_rows[0], out, reasons=2, run_key="a")["unchanged"]
    plain = split.predict(run, new_rows[0], out, run_key="a")  # another request, so not the old answer
    assert not plain["unchanged"] and plain["columns"] == ["id", "left"]
    with pytest.raises(PipelineError, match="fixed layout"):
        split.predict(run, new_rows[0], tmp_path / "o.csv", reasons=1, contract=out)


def test_predictions_on_known_rows_say_so_and_name_their_rows(project, tmp_path):
    """Without an id role, each prediction still stands beside the column that names its row."""
    project.roles("people", id=None)
    project.split("people")
    project.train("logistic")
    done = run_action(project.store, "score", {"source": "people", "run": "1", "name": "people-run-0001.csv"})
    assert (done["columns"][0], done["replaced"], len(done["first"])) == ("id", False, 20)
    assert done["first"][0]["id"] == "1"  # as it stands in the file
    assert done["notes"][0].startswith("320 of these rows taught the model")
    again = run_action(
        project.store, "score", {"source": "people", "run": "1", "name": "people-run-0001.csv"}
    )
    assert again["replaced"]


def test_the_service_says_which_version_answers(model, new_rows):
    with TestClient(create_app(model)) as client:
        assert client.get("/health").json()["version"] == 1
        answer = client.post("/v1/predict", json={"rows": new_rows[1][:1]}).json()
    assert (answer["model"]["version"], answer["model"]["run"]) == (1, "0001")
