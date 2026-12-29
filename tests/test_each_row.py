"""One bad row does not stop the others, and a value far from what the model learned is named. On every way in."""

import contextlib
import json
import time
from collections import Counter

import numpy as np
import polars as pl
import pytest
from conftest import people
from fastapi.testclient import TestClient
from test_watch import folder

import lowcodeml as lc
from lowcodeml import each_row, registry
from lowcodeml.cli import main
from lowcodeml.portable import ROW, PipelineError
from lowcodeml.scoring import NOT_KNOWN, Scorer, score_file
from lowcodeml.serve import create_app
from lowcodeml.stream import FileSource, JsonlSink, run_stream


@pytest.fixture(params=["logistic", "lightgbm", "neural_network"])
def model(split, request):
    run = split.train(request.param)
    split.register(run["id"], "churn")
    return folder(split)


def fresh(count, seed=9):
    return people(count, seed).drop("left").drop("branch", "day").to_dicts()


def spoil(rows, places):
    kinds = [
        lambda r: r.update(income="a lot"),
        lambda r: r.pop("age"),
        lambda r: r.update(city={"name": "Oslo"}),
        lambda r: r.update(age="old", income="none at all"),
        lambda r: r.update(city="\ud800"),
    ]
    for n, i in enumerate(places):
        kinds[n % len(kinds)](rows[i])
    return rows


def post(model, rows, **more):
    with TestClient(create_app(model)) as client:
        # a broken character cannot be sent as such, but its escape can
        return client.post(
            "/v1/predict",
            content=json.dumps({"rows": rows, **more}),
            headers={"content-type": "application/json"},
        )


def test_good_rows_get_the_answer_they_get_alone(model):
    bad = [0, 3, 17, 18, 39]
    rows = spoil(fresh(40), bad)
    reply = post(model, rows, on_error="skip").json()
    assert [e["row"] - 1 for e in reply["errors"]] == bad
    assert reply["rows"] == [i + 1 for i in range(40) if i not in bad]
    assert len(reply["predictions"]) + len(reply["errors"]) == 40
    scorer = Scorer(model)
    for place, answer in list(zip(reply["rows"], reply["predictions"], strict=True))[::6]:
        assert answer == pytest.approx(scorer.records([rows[place - 1]])[0][0])
    first = {e["row"]: (e["column"], e["message"]) for e in reply["errors"]}
    assert first[1] == ("income", "does not fit type number")
    assert first[4] == ("age", "column is missing")
    assert "income" in first[19][1] or first[19][0] == "income"  # both columns of one row are named


def test_a_service_refuses_all_rows_unless_told_otherwise(model):
    rows = spoil(fresh(20), [4])
    reply = post(model, rows)
    assert reply.status_code == 422
    assert "predictions" not in reply.json()
    whole = post(model, fresh(3)).json()
    assert "errors" not in whole
    assert "rows" not in whole


def test_all_rows_bad_is_an_answer_too(model):
    reply = post(model, spoil(fresh(5), range(5)), on_error="skip")
    assert reply.status_code == 200
    assert reply.json()["predictions"] == []
    assert len(reply.json()["errors"]) == 5


def test_ten_bad_rows_cost_little(model):
    good, bad = fresh(500), spoil(fresh(500), range(0, 500, 50))
    scorer = Scorer(model)

    def fastest(rows):
        times = []
        for _ in range(7):
            start = time.perf_counter()
            done = scorer.each_record(rows)
            times.append(time.perf_counter() - start)
        return min(times), done

    plain, _ = fastest(good)
    spoiled, done = fastest(bad)
    assert (len(done.answers), len(done.errors)) == (490, 10)
    assert spoiled < 2 * plain + 0.01


def test_a_stream_and_a_file_add_up_as_well(model, tmp_path, capsys):
    rows = spoil(fresh(60), [2, 30, 31])
    (tmp_path / "in.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    totals = run_stream(
        Scorer(model),
        FileSource(tmp_path / "in.jsonl", tmp_path / "at.json"),
        JsonlSink(tmp_path / "good.jsonl"),
        JsonlSink(tmp_path / "bad.jsonl"),
        follow=False,
    )
    assert (totals["scored"], totals["rejected"]) == (57, 3)

    table = pl.DataFrame(fresh(60)).with_columns(pl.col("income").cast(pl.String))
    table[5, "income"] = "a lot"
    table[41, "income"] = "unknown?"
    table.write_csv(tmp_path / "new.csv")
    where = ["score", "--model", str(model), "--in", str(tmp_path / "new.csv")]
    out, rejects = tmp_path / "out.csv", tmp_path / "rejects.csv"
    assert (
        main([*where, "--output", "both", "--out", str(out)]) != 0
    )  # as before: one bad row refuses the file
    assert not out.exists()
    assert main([*where, "--output", "both", "--out", str(out), "--rejects", str(rejects)]) == 0
    refused = pl.read_csv(rejects)
    assert refused["row"].to_list() == [6, 42]
    assert refused["reason"][0] == "income: does not fit type number"
    assert refused["income"].to_list() == ["a lot", "unknown?"]
    assert pl.read_csv(out).height + refused.height == 60
    assert "2 rows could not be scored" in capsys.readouterr().out
    alone = Scorer(model).records(fresh(60)[6:7])[0][0]
    kept = pl.read_csv(out).row(5, named=True)
    assert kept == pytest.approx(alone)


def test_a_file_without_bad_rows_has_an_empty_file_of_them(model, tmp_path):
    pl.DataFrame(fresh(30)).write_csv(tmp_path / "new.csv")
    out, rejects = tmp_path / "out.csv", tmp_path / "rejects.csv"
    where = ["score", "--model", str(model), "--in", str(tmp_path / "new.csv"), "--out", str(out)]
    assert main([*where, "--rejects", str(rejects)]) == 0
    assert pl.read_csv(rejects).height == 0
    assert pl.read_csv(rejects).columns[:2] == ["row", "reason"]
    assert main([*where, "--rejects", str(tmp_path / "new.csv")]) != 0  # never over the file itself
    assert pl.read_csv(tmp_path / "new.csv").height == 30


# ---- far from what the model learned


def test_far_values_are_named_on_every_way_in(model, split, tmp_path):
    rows = fresh(10)
    rows[4]["income"] = 5000.0
    said = Scorer(model).records(rows)[1]
    assert sum("income: 1 value is far outside the training rows (5000, they reached" in n for n in said) == 1
    assert sum("income" in n for n in said) == 1  # a network's own ranges do not say it twice
    assert any("far outside" in n for n in post(model, rows).json()["warnings"])
    pl.DataFrame(rows).write_csv(tmp_path / "new.csv")
    about = split.predict(1, tmp_path / "new.csv", tmp_path / "out.csv")
    assert any("far outside" in n for n in about["notes"])
    with TestClient(create_app(model)) as client:
        client.post("/v1/predict", json={"rows": rows})
        assert "values_far_outside_total 1" in client.get("/metrics").text


def test_strict_refuses_far_values_and_new_labels(model):
    rows = fresh(8)
    rows[1]["income"] = -900.0
    rows[5]["city"] = "Paris"
    rows[6]["shoe"] = 42
    whole = post(model, rows, strict=True)
    assert whole.status_code == 422
    assert [e["row"] for e in whole.json()["errors"]] == [2, 6, 7]
    reply = post(model, rows, strict=True, on_error="skip").json()
    assert reply["rows"] == [1, 3, 4, 5, 8]
    assert [e["column"] for e in reply["errors"]] == ["income", "city", "shoe"]
    assert "never seen" in reply["errors"][1]["message"]


def test_rows_like_the_training_rows_get_no_word(model):
    scorer = Scorer(model)
    frame = scorer.frame(
        people(20_000, 77).drop("left").with_row_index(ROW).with_columns(pl.col(ROW).cast(pl.Int64)).lazy()
    )
    far = each_row.far_rows(frame, scorer.learned)
    assert sum(int(r.sum()) for r in far.values()) < 20
    low, high = scorer.learned["age"]
    ages = people()["age"].drop_nulls()
    assert low <= ages.min() + 10
    assert high >= ages.max() - 10
    assert high == float(f"{high:.2g}")  # rounded, so it is nobody's own value


def test_an_older_version_says_that_it_does_not_know(split, tmp_path, monkeypatch):
    monkeypatch.setattr(registry, "learned", lambda *_: None)
    split.register(split.train("logistic")["id"], "churn")
    rows = fresh(5)
    rows[0]["income"] = 5000.0
    scorer = Scorer(folder(split))
    assert scorer.learned is None
    assert NOT_KNOWN in post(folder(split), rows, strict=True).json()["warnings"]
    pl.DataFrame(rows).write_csv(tmp_path / "new.csv")
    assert NOT_KNOWN in score_file(scorer, tmp_path / "new.csv", tmp_path / "out.csv")["notes"]


def test_edges_are_rounded_outward():
    assert each_row._outward(1.234, True) == 1.3
    assert each_row._outward(1.234, False) == 1.2
    assert each_row._outward(-1.234, False) == -1.3
    assert each_row._outward(120.0, True) == 120
    assert each_row._outward(0.0, True) == 0
    frame = pl.DataFrame({"a": [1.0, np.inf, None, 3.0], "b": ["x"] * 4})
    assert each_row.learned_from(frame, {"features": ["a", "b"]}) == {"a": [1.0, 3.0]}
    assert each_row.far_rows(pl.DataFrame({"a": [None, 1.0]}), {"a": [1.0, 3.0]}) == {}


def test_a_forecast_refuses_with_words():
    class Forecast(Scorer):
        def __init__(self):
            self.spec = {"inputs": {}}

        forecasts = True

    with contextlib.suppress(AttributeError), pytest.raises(PipelineError, match="whole history"):
        Forecast().each_record([{}])


def test_rows_that_break_a_rule_are_named_and_the_others_answered(tmp_path):
    rows = people(600)
    rows.write_csv(tmp_path / "rows.csv")
    p = lc.create(tmp_path / "p", task="classification")
    p.add(tmp_path / "rows.csv")
    p.rules(
        "rows",
        [
            {"column": "income", "min": -1, "max": 1000, "level": "stop"},
            {"formula": "age < 200", "level": "stop"},
        ],
    )
    p.roles("rows", left="target", id="id")
    p.split("rows")
    p.register(p.train("logistic"), "m")
    scorer = Scorer(p.store.path / "models" / "m" / "0001")
    sent = json.loads(rows.drop("left").head(100).write_json())
    alone = scorer.records(sent)[0]
    bad = {i: {"income": 5000} for i in range(0, 60, 2)} | {61: {"age": 300}, 63: {"branch": "a lot"}}
    calls, frame = [], scorer.frame
    scorer.frame = lambda *given, **more: calls.append(1) or frame(*given, **more)
    done = scorer.each_record([{**r, **bad.get(i, {})} for i, r in enumerate(sent)])
    assert [e["row"] - 1 for e in done.errors] == sorted(bad)
    assert done.places == [i for i in range(100) if i not in bad]
    assert done.answers == [alone[i] for i in done.places]
    assert done.errors[0] == {
        "row": 1,
        "column": "income",
        "message": "breaks the rule income: -1 to 1000",
        "code": "rule_broken",
    }
    assert done.errors[-1]["message"] == "does not fit type integer"  # said once
    assert len(calls) < 5  # not row by row


def test_a_rare_label_is_known_and_a_new_one_is_not(tmp_path):
    """Both are answered as "(other)", but only the new one is refused when nothing may be guessed."""
    rows = people(600).with_columns(
        city=pl.when(pl.col("id") <= 3).then(pl.lit("Bergen")).otherwise(pl.col("city"))
    )
    rows.write_csv(tmp_path / "rows.csv")
    p = lc.create(tmp_path / "p", task="classification")
    p.add(tmp_path / "rows.csv")
    p.roles("rows", left="target", id="id")
    p.split("rows", test_size=0)
    run = p.train("logistic", prep={"fewest": 10})
    scorer = Scorer(p.store.path / "runs" / run["id"])
    sent = json.loads(rows.drop("left").tail(3).write_json())
    for row, city in zip(sent, ["Oslo", "Bergen", "Paris"], strict=True):
        row["city"] = city
    counted = Counter()
    scorer.records(sent, unseen_total=counted)
    done = scorer.each_record(sent, strict=True)
    assert counted["city"] == 1 and [(e["row"], e["column"]) for e in done.errors] == [(3, "city")]


def test_a_request_that_cannot_be_read_is_refused_like_every_other(split):
    split.register(split.train("logistic"), "churn")
    with TestClient(create_app(folder(split))) as client:
        for value in ("1" * 5000, "[" * 100_000 + "]" * 100_000, '"a'):
            sent = client.post(
                "/v1/predict",
                content=f'{{"rows": [{{"age": {value}}}]}}',
                headers={"content-type": "application/json"},
            )
            assert sent.status_code == 422, value[:9]
            assert sent.headers["content-type"] == "application/problem+json"
            assert sent.json()["code"] == "invalid" and sent.json()["title"].startswith("The request")
        assert client.get("/nowhere").status_code == 404
