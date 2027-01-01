"""Rows of a live model are checked by rules made from the types of the columns, with messages that a program can act on."""

import datetime as dt
import json
from decimal import Decimal

import numpy as np
import polars as pl
import pytest
from conftest import people
from fastapi.testclient import TestClient

import lowcodeml as lc
from lowcodeml import live_rows, tryrow
from lowcodeml import portable as core
from lowcodeml.insight import explain_records
from lowcodeml.portable import PipelineError
from lowcodeml.scoring import Scorer, score_file
from lowcodeml.serve import create_app
from lowcodeml.stream import FileSource, JsonlSink, run_stream


def test_what_cannot_be_read_at_all_is_named_with_a_code():
    inputs = {"2024 sales": "number", "when": "date", "x": "category"}
    good = [
        {"2024 sales": 1, "when": "2024-01-31", "x": None, "more": [1]},
        {"2024 sales": np.int64(3), "when": dt.date(2024, 1, 31), "x": Decimal("1.10")},
        {"2024 sales": float("nan"), "when": dt.datetime(2024, 1, 31), "x": True},
        {"2024 sales": "1e3", "when": "", "x": "Zoë 😀"},
    ]
    assert live_rows.problems(good, inputs) == []
    bad = [{"2024 sales": 1, "x": "a"}, {"2024 sales": {"a": 1}, "when": None, "x": "\ud800"}]
    found = live_rows.problems(bad, inputs)
    assert [(e["row"], e["column"], e["code"]) for e in found] == [
        (1, "when", "missing_column"),
        (2, "2024 sales", "not_a_value"),
        (2, "x", "broken_text"),
    ]
    assert found[1]["expected"] == core.TYPES["number"]


@pytest.fixture(scope="module", params=["logistic", "lightgbm", "neural_network", "stack"])
def careful(request, tmp_path_factory):
    """A model that refuses a new city, but not a new branch."""
    place = tmp_path_factory.mktemp("careful")
    rows = people(500).with_columns(
        city=pl.when(pl.col("id") <= 3).then(pl.lit("Bergen")).otherwise(pl.col("city")),
        branch=pl.format("b{}", "branch"),
    )
    rows.write_csv(place / "rows.csv")
    p = lc.create(place / "p", task="classification")
    p.add(place / "rows.csv")
    p.roles("rows", left="target", id="id", day="ignore")
    p.split("rows", test_size=0)
    prep = {"max_categories": 3, "columns": {"city": {"new_labels": "refuse"}}}
    params = {"models": ["logistic", "lightgbm"]} if request.param == "stack" else {}
    run = p.train(request.param, prep=prep, params=params)
    p.register(run["id"], "churn")
    sent = rows.drop("left", "day").tail(4).to_dicts()
    for row, city in zip(sent, ["Oslo", "Bergen", "Paris", None], strict=True):
        row["city"] = city
    sent[0]["branch"] = "new branch"
    return p, p.store.path / "models" / "churn" / "0001", sent


def test_a_row_with_a_new_label_is_refused_where_somebody_chose_that(careful, tmp_path):
    _, folder, sent = careful
    scorer = Scorer(folder)
    assert core.refusing(scorer.fitted) == ["city"]
    with pytest.raises(PipelineError) as refused:
        scorer.records(sent)
    told = {"row": 3, "column": "city", "message": core.NEW_LABEL, "code": "new_label"}
    assert refused.value.code == "new_label" and refused.value.details == [told]
    with pytest.raises(PipelineError, match="refuses such rows"):
        explain_records(scorer, sent)
    done = scorer.each_record(sent)  # a rare label and a blank are answered, as before
    assert done.places == [0, 1, 3] and done.errors == [told]
    assert done.answers == scorer.records([sent[i] for i in done.places])[0]

    with TestClient(create_app(folder)) as client:
        reply = client.post("/v1/predict", json={"rows": sent})
        assert reply.status_code == 422 and reply.json()["code"] == "new_label"
        assert reply.json()["errors"] == [told]
        assert client.get("/v1/schema").json()["refuses_new_labels"] == ["city"]
        columns = client.get("/openapi.json").json()["components"]["schemas"]["Row"]["properties"]
        assert "is refused" in columns["city"]["description"]
        assert "is refused" not in columns["branch"]["description"]

    pl.DataFrame(sent).write_csv(tmp_path / "in.csv")
    with pytest.raises(PipelineError, match="refuses such rows"):
        score_file(scorer, tmp_path / "in.csv", tmp_path / "out.csv")
    made = score_file(scorer, tmp_path / "in.csv", tmp_path / "out.csv", rejects=tmp_path / "bad.csv")
    assert (made["rows"], made["rejected"]) == (3, 1)
    assert pl.read_csv(tmp_path / "out.csv")["id"].to_list() == [sent[i]["id"] for i in (0, 1, 3)]
    [bad] = pl.read_csv(tmp_path / "bad.csv").to_dicts()
    assert (bad["row"], bad["city"], bad["reason"]) == (3, "Paris", f"city: {core.NEW_LABEL}")

    (tmp_path / "in.jsonl").write_text("".join(json.dumps(r) + "\n" for r in sent))
    source = FileSource(tmp_path / "in.jsonl", tmp_path / "at.json")
    out, rejects = JsonlSink(tmp_path / "s.jsonl"), JsonlSink(tmp_path / "bad.jsonl")
    totals = run_stream(scorer, source, out, rejects, follow=False)
    assert (totals["scored"], totals["rejected"]) == (3, 1)
    [line] = map(json.loads, (tmp_path / "bad.jsonl").read_text().splitlines())
    assert line["code"] == "new_label" and line["reason"] == f"city: {core.NEW_LABEL}"


def test_several_problems_of_one_row_are_listed_for_programs(careful):
    _, folder, sent = careful
    scorer = Scorer(folder)
    [error] = scorer.each_record([sent[0] | {"age": "old", "income": "none at all"}]).errors
    assert (error["column"], error["code"]) == ("age", "wrong_type") and "income: does not fit" in error[
        "message"
    ]
    assert error["others"] == [
        {
            **{"column": "income", "message": "does not fit type number"},
            **{"code": "wrong_type", "expected": "decimal numbers"},
        }
    ]


def test_the_newer_types_are_described_checked_and_answered(tmp_path):
    rng = np.random.default_rng(3)
    rows = pl.DataFrame(
        {
            "price": [f"${v:.2f}" for v in rng.uniform(1, 90, 200)],
            "size": rng.integers(0, 200, 200),
            "at": [f"2024-07-{1 + i % 28:02} {i % 24:02}:30:00" for i in range(200)],
            "start": [f"{i % 24:02}:15" for i in range(200)],
            "took": rng.uniform(1, 9, 200).round(2),
            "y": rng.normal(size=200).round(3),
        }
    )
    rows.write_csv(tmp_path / "t.csv")
    p = lc.create(tmp_path / "p", task="regression")
    p.add(tmp_path / "t.csv", "t")
    p.types("t", size="uint8", at="datetime:Europe/Berlin", start="time", took="duration_h")
    assert p.types("t")["price"] == "amount_2"
    p.roles("t", y="target")
    p.split("t", test_size=0)
    p.register(p.train("ridge")["id"], "m")
    folder = p.store.path / "models" / "m" / "0001"
    with TestClient(create_app(folder)) as client:
        about = client.get("/openapi.json").json()
        columns = about["components"]["schemas"]["Row"]["properties"]
        assert (columns["size"]["type"], columns["price"]["type"]) == ("integer", "number")
        assert "format" not in columns["start"]  # "time" would ask for an offset
        assert columns["took"]["type"] == "number"
        assert "Europe/Berlin" in columns["at"]["description"]
        request = about["paths"]["/v1/predict"]["post"]["requestBody"]["content"]["application/json"]
        [row] = request["example"]["rows"]
        first = client.post("/v1/predict", json={"rows": [row]}).json()["predictions"]
        berlin = client.post("/v1/predict", json={"rows": [row | {"at": "2024-07-01T22:30:00+00:00"}]}).json()
        clocks = client.post("/v1/predict", json={"rows": [row | {"at": "2024-07-02 00:30:00"}]}).json()
        assert first and berlin["predictions"] == clocks["predictions"]
        larger = client.post("/v1/predict", json={"rows": [row | {"size": 300, "price": 1.234}]})
        assert larger.status_code == 200  # a model reads sizes and exact decimals as plain numbers
        wrong = {"size": 1.5, "price": "$1.2.3", "start": "25:00", "took": "long", "at": "soon"}
        [error] = client.post("/v1/predict", json={"rows": [row | wrong], "on_error": "skip"}).json()[
            "errors"
        ]
        assert {error["column"], *(o["column"] for o in error["others"])} == set(wrong)
        assert "times of day" in json.dumps(error)

    form = {one["name"]: one for one in tryrow.row_form(p.store, 1, row=3)["inputs"]}
    assert (form["start"]["kind"], form["start"]["value"]) == ("time", "02:15:00")
    assert (form["start"]["low"], form["start"]["high"]) == ("00:15:00", "23:15:00")
    same = tryrow.try_row(p.store, 1, {"start": "02:15"}, row=3)
    assert same["said"] == tryrow.try_row(p.store, 1, {}, row=3)["said"]


def test_a_model_without_the_choice_is_the_same_as_before(split):
    run = split.train("logistic", prep={"new_labels": "average"})
    assert "new_labels" not in run["spec"]["prep"]
    split.register(run["id"], "m")
    assert "refuses" not in json.dumps(Scorer(split.store.path / "models" / "m" / "0001").fitted)
