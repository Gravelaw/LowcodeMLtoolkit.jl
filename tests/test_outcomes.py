"""New names for outcomes: joined spellings, unknown ones, and later files that still use the old names."""

import json
import subprocess
import sys

import numpy as np
import polars as pl
import pytest
from test_trust import project

from lowcodeml import cli, outcomes, watch
from lowcodeml.portable import PipelineError
from lowcodeml.scoring import Scorer

SPELLED = ["Oslo", "OSLO", "Trondheim", "Trondhiem", "Bergen", "bergen "]
JOIN = {"OSLO": "Oslo", "Trondhiem": "Trondheim", "bergen": "Bergen"}


def cities(rows=900, seed=0):
    rng = np.random.default_rng(seed)
    city = rng.choice(3, rows)
    rare = rng.random(rows) < 0.06
    x = rng.normal(size=rows) + city
    return pl.DataFrame(
        {"id": np.arange(rows), "x": x, "z": rng.normal(size=rows), "y": [SPELLED[2 * c + r] for c, r in zip(city, rare, strict=True)]}
    )  # fmt: skip


def start(folder, frame=None, **options):
    return project(folder, cities() if frame is None else frame, uses={"id": "id"}, **options)


def test_six_spellings_of_three_cities_give_three_outcomes(tmp_path):
    p = start(tmp_path)
    seen = p.outcomes("t")
    assert {(a["from"], a["to"], a["kind"]) for a in seen["alike"]} == {
        ("OSLO", "Oslo", "the same"),
        ("bergen", "Bergen", "the same"),
        ("Trondhiem", "Trondheim", "perhaps"),
    }
    before = p.split("t")
    assert len(before["classes"]) == 6
    after = p.outcomes("t", JOIN)
    assert len(after["after"]) == 3 and sum(after["after"].values()) == 900 and not after["alike"]
    with pytest.raises(PipelineError, match="Create a new split"):
        p.train("logistic")
    split = p.split("t")
    assert split["classes"] == ["Bergen", "Oslo", "Trondheim"] and split["id"] != before["id"]
    run = p.train("logistic")
    assert run["spec"]["outcomes"] == JOIN and run["spec"]["classes"] == split["classes"]
    assert set(p.out_of_fold(run)["actual"]) == set(split["classes"])
    assert p.explain_row(run, row=2)["actual"] in split["classes"]
    assert p.largest_errors(run)
    p.final_evaluation(run, "Ada")


def test_a_later_file_uses_old_names_and_one_new_outcome_is_named(tmp_path):
    p = start(tmp_path)
    p.outcomes("t", {**JOIN, "Oslo": "Oslo"})
    p.split("t")
    run = p.train("logistic")
    scorer = Scorer(p.store.path / "runs" / run["id"], "city")
    later = cities(100, 7).with_columns(y=pl.when(pl.col("id") == 5).then(pl.lit("Molde")).otherwise("y"))
    strange = {}
    lines = watch.outcomes_of(scorer, later.lazy(), strange=strange)
    assert lines.height == 99 and strange == {"Molde": 1}
    assert "Molde (1)" in watch.strange_words(strange)
    want = [run["spec"]["classes"].index({"o": "Oslo", "t": "Trondheim", "b": "Bergen"}[y[0].lower()]) for y in later["y"].to_list() if y != "Molde"]  # fmt: skip
    assert sorted(float(a) for a in lines["a"]) == sorted(map(float, want))
    with pytest.raises(PipelineError, match="Molde"):
        watch.outcomes_of(scorer, later.filter(pl.col("y") == "Molde").lazy(), strange={})


def test_an_unknown_outcome_is_a_blank_in_training_and_later(tmp_path):
    frame = cities().with_columns(y=pl.when(pl.col("id") % 10 == 0).then(pl.lit("unsure")).otherwise("y"))
    p = start(tmp_path, frame)
    p.outcomes("t", {**JOIN, "unsure": None})
    split = p.split("t")
    assert len(split["classes"]) == 3 and split["excluded"] == 90
    run = p.train("logistic")
    scorer = Scorer(p.store.path / "runs" / run["id"], "city")
    strange = {}
    lines = watch.outcomes_of(scorer, frame.head(100).lazy(), strange=strange)
    assert lines.height == 90 and not strange


def test_whole_numbers_stay_numbers_or_get_names(tmp_path):
    frame = cities().with_columns(y=pl.Series(np.arange(900) % 12))
    p = start(tmp_path, frame)
    p.types("t", {"y": "integer"})
    p.outcomes("t", {"11": "10"})
    split = p.split("t")
    assert split["classes"] == [str(i) for i in range(11)]
    p.outcomes("t", {str(i): "low" if i < 6 else "high" for i in range(12)})
    split = p.split("t", positive="high")
    assert split["classes"] == ["low", "high"]
    run = p.train("logistic")
    assert run["spec"]["target_type"] == "category"


def test_what_cannot_be_is_refused_and_a_list_can_be_taken_back(tmp_path):
    p = start(tmp_path)
    with pytest.raises(PipelineError, match="At least two outcomes must stay"):
        p.outcomes("t", {n.strip(): "Oslo" for n in SPELLED})
    with pytest.raises(PipelineError, match="is no outcome of"):
        p.outcomes("t", {"Rome": "Oslo"})
    split = p.split("t")
    p.outcomes("t", JOIN)
    assert p.outcomes("t", {})["names"] == {}
    assert p.train("logistic")["split"] == split["id"]  # the first split fits again
    p.roles("t", y="ignore", x="target")
    assert outcomes.names_of(p.store, "t") == {}


def test_numbers_and_different_words_are_never_joined():
    said = outcomes.alike(
        {"stage 1": 500, "stage 2": 20, "1.5": 90, "15": 100, "hot": 400, "hat": 3, "C": 9, "C++": 80}
    )
    assert said == []
    said = outcomes.alike({"São Paulo": 90, "Sao Paulo": 5, "sao-paulo": 2})
    assert {(a["from"], a["to"]) for a in said} == {("Sao Paulo", "São Paulo"), ("sao-paulo", "São Paulo")}


def test_the_command_line_and_the_exported_run_know_the_names(tmp_path, capsys):
    p = start(tmp_path)
    where = ["--project", str(p.store.path)]
    assert cli.main(["outcomes", "t", *where]) == 0
    assert "OSLO" in capsys.readouterr().out
    line = [
        "outcomes",
        "t",
        "--name",
        "OSLO=Oslo",
        "--name",
        "Trondhiem=Trondheim",
        "--unknown",
        "bergen",
        *where,
    ]
    assert cli.main(line) == 0
    assert "Models will learn 3 outcomes" in capsys.readouterr().out
    p.split("t")
    p.export(p.train("logistic"), tmp_path / "out")
    done = subprocess.run([sys.executable, "run.py"], cwd=tmp_path / "out", capture_output=True, text=True)
    assert done.returncode == 0, done.stdout + done.stderr
    plan = json.loads((tmp_path / "out" / "pipeline.json").read_text())
    assert plan["spec"]["outcomes"]["bergen"] == ""
