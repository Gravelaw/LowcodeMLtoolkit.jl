"""An outcome that few rows have: how many rows somebody can handle decides from which chance the answer is yes."""

import json

import numpy as np
import polars as pl
import pytest
from conftest import people
from sklearn.metrics import average_precision_score
from test_trust import project, rare
from test_watch import use

from lowcodeml import portable as core
from lowcodeml import rare as handling
from lowcodeml import registry as reg
from lowcodeml import training
from lowcodeml.cli import main
from lowcodeml.portable import PipelineError


@pytest.fixture(scope="module")
def cases(tmp_path_factory):
    """About 1 row in 60 is a yes."""
    return project(tmp_path_factory.mktemp("cases"), rare(4000, 1, start=-5.2), test_size=0)


@pytest.fixture(scope="module")
def planned(cases):
    return cases.train("logistic", handle="20/1000")


def test_the_share_can_be_written_in_three_ways():
    assert [handling.share_of(x) for x in ("20/1000", "2%", 0.02, "20 / 1,000")] == [0.02] * 4
    for wrong in ("20", "0", "many", "5/0", "-1%", 1, "nan"):
        with pytest.raises(PipelineError, match="not a share"):
            handling.share_of(wrong)


def test_the_limit_never_asks_for_more_and_keeps_equal_chances_together():
    chances = np.array([0.9, 0.8, 0.8, 0.8, 0.5, 0.1, 0.1, 0.1, 0.1, 0.1])
    called = [int((chances >= handling.limit_for(chances, k / 10)).sum()) for k in range(1, 10)]
    assert called == [1, 1, 1, 4, 5, 5, 5, 5, 5]
    assert (np.full(9, 0.3) >= handling.limit_for(np.full(9, 0.3), 0.5)).sum() == 0  # all or none


def test_a_run_answers_yes_for_as_many_as_can_be_handled(cases, planned):
    assert planned["threshold_rule"] == "handle" and planned["spec"]["handle"] == 0.02
    at, right = planned["handled"], planned["curves"]["confusion"]
    assert at["called"] == 80 and at["rows"] == 4000
    assert (at["found"], at["false"]) == (right["true_positive"], right["false_positive"])
    assert at["yes"] == right["true_positive"] + right["false_negative"]
    assert sum(right.values()) == 4000
    assert any(n.startswith("You would handle 80 of 4,000 rows") for n in planned["notes"])
    usual = cases.train("logistic")
    assert "handle" not in usual["spec"]
    assert planned["summary"]["recall"]["mean"] > usual["summary"]["recall"]["mean"]


def test_about_as_many_new_rows_are_called(tmp_path):
    p = project(tmp_path, rare(12_000, 3, start=-5.2), test_size=0)
    run = p.train("logistic", handle="50/1000")
    folder, new = p.store.path / "runs" / run["id"], rare(20_000, 77, start=-5.2)
    chances, _ = core.predict_pipeline(json.loads((folder / "model.json").read_text()), new)
    assert (chances >= run["spec"]["threshold"]).mean() == pytest.approx(0.05, rel=0.15)


def test_the_curves_agree_with_the_scores(cases, planned):
    curve = {k: np.array(v) for k, v in planned["curves"]["handle"].items()}
    yes = planned["handled"]["yes"]
    assert len(curve["called"]) <= handling.POINTS
    assert planned["handled"]["called"] in curve["called"]  # the limit of the run is one of the points
    assert curve["called"][-1] == 4000 and curve["found"][-1] == yes
    held = cases.out_of_fold(planned)
    found = handling.curve(
        (held["actual"] == held["actual"].max()).to_numpy().astype(int), held["predicted"].to_numpy(), 2.0
    )
    down = np.argsort(-held["predicted"].to_numpy(), kind="stable")
    right = np.cumsum((held["actual"] == held["actual"].max()).to_numpy()[down])
    assert [right[c - 1] for c in found["called"]] == found["found"]


def test_the_area_under_few_points_is_the_score(tmp_path):
    p = project(tmp_path, rare(1000, 4), test_size=0)
    run = p.train("logistic")
    held = p.out_of_fold(run)
    line = run["curves"]["handle"]
    called, found = np.array(line["called"]), np.array(line["found"])
    area = np.sum(np.diff(found, prepend=0) / found[-1] * found / called)
    actual = (held["actual"].cast(pl.String).is_in(["1", "1.0", "yes"])).to_numpy()
    assert area == pytest.approx(average_precision_score(actual, held["predicted"].to_numpy()), abs=0.001)


def test_another_limit_is_tried_without_training(cases, planned, capsys):
    runs = len(cases.runs())
    at = cases.limit(planned)
    assert {k: at[k] for k in planned["handled"]} == planned["handled"] and at["asked"] == 0.02
    more = cases.limit(planned, handle="100/1000")
    assert more["called"] == 400 and more["found"] > at["found"]
    same = cases.limit(planned, threshold=more["threshold"])
    assert (same["called"], same["found"]) == (400, more["found"])
    assert main(["limit", planned["id"], "-p", str(cases.store.path), "--handle", "10%"]) == 0
    assert "You would handle 400 of 4,000 rows" in capsys.readouterr().out
    assert len(cases.runs()) == runs
    with pytest.raises(PipelineError, match="less than one"):
        cases.limit(planned, handle="1/10000")
    with pytest.raises(PipelineError, match="not both"):
        cases.limit(planned, handle="1%", threshold=0.5)


def test_what_does_not_fit_is_refused(cases, tmp_path):
    with pytest.raises(PipelineError, match="not both"):
        cases.train("logistic", handle="1%", threshold="best")
    with pytest.raises(PipelineError, match="how many rows"):
        cases.train("logistic", threshold="handle")
    three = rare(600, 2).with_columns(y=pl.Series(["a", "b", "c"] * 200))
    p = project(tmp_path, three)
    with pytest.raises(PipelineError):
        p.train("logistic", handle="1%")
    with pytest.raises(PipelineError, match="yes or no"):
        p.limit(p.train("logistic"))


def test_a_rare_outcome_is_named_before_the_training(cases, tmp_path):
    (said,) = [w for w in training.get_split(cases.store)["warnings"] if "is rare" in w]
    assert said.startswith("'yes' is rare: ") and "accuracy says little" in said
    (tmp_path / "common").mkdir()
    common = project(tmp_path / "common", rare(600, 2, start=-1))
    assert not any("is rare" in w for w in training.get_split(common.store)["warnings"])


def test_a_model_that_says_the_same_to_all_is_not_promoted(cases, planned):
    for run in (cases.train("logistic", threshold=0.99), planned):
        cases.register(run, "calls")
    passed = [
        next(g["passed"] for g in reg.gates(cases.store, "calls", v) if g["gate"].startswith("the answers"))
        for v in (1, 2)
    ]
    assert passed == [False, True]


def test_live_use_counts_yes_against_the_plan(split, tmp_path):
    p = split
    p.register(p.train("logistic", handle="200/1000"), "calls")
    new = people(500, 9).with_columns(pl.col("day").cast(pl.String), id=pl.int_range(9000, 9500))
    use(p, tmp_path, new, "calls")
    out = p.live_use("calls@1")["handled"]
    answers = pl.read_csv(tmp_path / "out.csv")
    assert out["rows"] == 500 and out["planned"] == 0.2
    assert out["yes"] == (answers["left"] == "yes").sum() > 0
    assert "you planned 200" in out["words"]
