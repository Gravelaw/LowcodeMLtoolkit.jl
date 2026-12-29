"""Automatic search for settings and for a kind of model: what is tried, when it ends, and that it stays honest."""

import json
import time

import numpy as np
import polars as pl
import pytest
from conftest import until
from test_forecasting import shops
from test_forecasting import start as start_forecast
from test_jobs import wait
from test_leakage import split_folder

import lowcodeml as lc
from lowcodeml import PipelineError, folds, jobs, store_files, training, tuning
from lowcodeml import portable as core
from lowcodeml.cli import main

SMALL = {"n_estimators": {"from": 10, "to": 40}, "num_leaves": {"from": 3, "to": 15}}


def tried(run):
    return [(t.get("model"), t["params"], t.get("prep"), t["mean"]) for t in run["trials"]]


def test_the_usual_settings_come_first_and_the_best_trial_is_kept(split):
    run = split.tune("lightgbm", trials=12, space=SMALL)
    assert len(run["trials"]) == 12
    usual = split.train("lightgbm")
    assert run["trials"][0]["mean"] == pytest.approx(usual["summary"]["log_loss"]["mean"])
    best = min(run["trials"], key=lambda t: t["mean"])
    assert run["best_trial"] == best["trial"]
    assert run["summary"]["log_loss"]["mean"] == best["mean"]
    assert run["spec"]["params"]["num_leaves"] == best["params"]["num_leaves"]
    for t in run["trials"][1:]:
        assert 10 <= t["params"]["n_estimators"] <= 40
        assert 3 <= t["params"]["num_leaves"] <= 15
    found = run["tuning"]
    assert (found["ended"], found["auto"]) == ("trials", False)
    assert found["against"]["mean"] == pytest.approx(run["trials"][0]["mean"])
    assert "the usual settings" in found["said"]
    assert sum(w["share"] for w in found["weights"]) == pytest.approx(1)
    assert {w["setting"] for w in found["weights"]} == set(SMALL)


def test_the_winner_is_the_model_that_training_alone_gives(split):
    run = split.tune("lightgbm", trials=6, space=SMALL)
    alone = split.train("lightgbm", params=run["trials"][run["best_trial"] - 1]["params"])
    assert alone["summary"] == run["summary"]


def test_the_result_does_not_depend_on_how_many_work_on_it(split, monkeypatch):
    """Rounds have a fixed size, so one core and four choose the same settings."""
    wanted = {"trials": 14, "models": ["logistic", "lightgbm"]}
    found = []
    for count in (1, 3):
        monkeypatch.setattr(folds, "_workers", lambda *_, count=count: count)
        found.append(split.tune("auto", **wanted))
    one, three = found
    assert tried(one) == tried(three)
    other = split.tune("auto", trials=14, models=["logistic", "lightgbm"], seed=5)
    assert tried(one) != tried(other)


def test_several_kinds_start_together_and_the_weaker_ones_drop_out(split):
    kinds = ["logistic", "lightgbm", "random_forest"]
    run = split.tune(trials=20, models=kinds)
    assert [t["model"] for t in run["trials"][:3]] == kinds
    assert run["model"] == run["trials"][run["best_trial"] - 1]["model"]
    left = {k["model"]: k["left_after"] for k in run["tuning"]["kinds"]}
    assert sum(v is None for v in left.values()) == 1  # one kind gets the last trials
    assert run["tuning"]["kinds"][0]["model"] == run["model"]
    assert sum(k["trials"] for k in run["tuning"]["kinds"]) == 20


def test_the_best_kinds_are_tried_together_at_the_end(split):
    run = split.tune(trials=6, models=["logistic", "lightgbm"], stack=True)
    last = run["trials"][-1]
    assert last["model"] == "stack"
    assert set(last["params"]["models"]) == {"logistic", "lightgbm"}
    assert last["mean"] is not None
    if run["model"] == "stack":
        assert run["tuning"]["against"]["name"] in (
            "Ithax-ML - Logistic regression",
            "LightGBM - Gradient-boosted trees",
        )


def test_a_search_works_without_the_test_rows(split):
    store_files.find(split_folder(split) / "test").unlink()
    run = split.tune(trials=6, models=["logistic", "lightgbm"], stack=True)
    assert run["tuning"]["said"]


def test_preparations_are_searched_too(split):
    run = split.tune(
        "logistic",
        trials=8,
        space={"C": [0.01, 0.1, 1.0], "prep.outliers": ["keep", "iqr"], "prep.bins": [0, 4]},
    )
    assert {t["prep"]["outliers"] for t in run["trials"] if t["prep"]} == {"keep", "iqr"}
    best = run["trials"][run["best_trial"] - 1]
    for name, value in best["prep"].items():
        assert run["spec"]["prep"][name] == value
    few = split.tune("logistic", trials=30, space={"C": [0.01, 0.1]})
    assert few["tuning"]["ended"] == "all"
    assert len(few["trials"]) <= 3
    assert any("nothing new was left" in n for n in few["notes"])


def test_goals_are_never_changed(split):
    """What a model aims for is the user's decision, not a setting that wins a comparison."""
    goals = {"objective", "class_weight", "quantile", "family", "balance"}
    for space in tuning.SPACES.values():
        assert not goals & set(space)
    run = split.tune("lightgbm", trials=3, params={"class_weight": "balanced"}, space=SMALL)
    assert run["spec"]["params"]["class_weight"] == "balanced"


def test_every_usual_range_is_allowed():
    for task, models in (("regression", core.MODELS), ("classification", core.MODELS)):
        for model in tuning.AUTO[task]:
            assert model in models
            tuning.plan(model, task, {}, True, 1000)
    for model in ("ridge", "lightgbm"):
        tuning.plan(model, "forecasting", {}, True, 1000)


@pytest.mark.parametrize(
    ("model", "search", "words"),
    [
        ("lightgbm", {"trials": 1}, "whole number from 2"),
        ("lightgbm", {"trials": 500}, "to 200"),
        ("lightgbm", {"minutes": 0}, "minutes"),
        ("lightgbm", {"tries": 5}, "no setting tries"),
        ("lightgbm", {"space": {"num_leaves": {"from": 50, "to": 5}}}, "to a higher one"),
        ("lightgbm", {"space": {"num_leaves": {"from": 2.5, "to": 5}}}, "whole numbers"),
        ("lightgbm", {"space": {"leaves": [1, 2]}}, "leaves"),
        ("lightgbm", {"space": {"learning_rate": {"from": -1, "to": 0.1}}}, "learning_rate"),
        ("lightgbm", {"space": {"prep.columns": [{}]}}, "single columns"),
        ("lightgbm", {"stack": True}, "auto"),
        ("baseline", True, "nothing to search"),
        ("auto", {"space": {"C": [1, 2]}}, "say whose setting it is"),
        ("auto", {"space": {"svm.class_weight": ["none"]}}, "set once for all kinds"),
        ("auto", {"space": {"stack.combine": ["average"]}}, "not among the kinds"),
        ("auto", {"space": {"lightgbm.num_leaves": [0, 8]}}, "num_leaves"),
        ("auto", {"models": ["ridge"]}, "does not support classification"),
        ("auto", {"models": ["stack"]}, "stack"),
        ("auto", {"models": ["logistic"], "stack": True}, "at least two"),
        ("auto", {"trials": 2, "models": ["logistic", "lightgbm", "svm"]}, "at least 3 trials"),
    ],
)
def test_a_wrong_request_says_what_to_do(split, model, search, words):
    with pytest.raises(PipelineError, match=words):
        training.train(split.store, model, search=search)
    assert not split.runs()


def test_a_grid_and_a_search_do_not_mix(split):
    with pytest.raises(PipelineError, match="does not apply"):
        split.tune("logistic", {"C": [1, 2]}, trials=5)
    with pytest.raises(PipelineError, match="not both"):
        training.train(split.store, "logistic", grid={"C": [1, 2]}, search=True)


def test_a_time_limit_ends_the_search(split):
    run = split.tune("lightgbm", trials=200, minutes=0.03)
    assert run["tuning"]["ended"] == "minutes"
    assert 1 <= len(run["trials"]) < 200
    assert any("another computer may try more or fewer" in n for n in run["notes"])


def test_settings_that_cannot_be_trained_do_not_end_the_search(split, monkeypatch):
    real = core._fit_part

    def picky(*args, **options):
        if any(isinstance(a, dict) and a.get("model") == "random_forest" for a in args):
            raise PipelineError("Forests do not grow here.", "model")
        return real(*args, **options)

    monkeypatch.setattr(core, "_fit_part", picky)
    run = split.tune(trials=8, models=["random_forest", "logistic"], threads=1)
    assert run["model"] == "logistic"
    broken = next(k for k in run["tuning"]["kinds"] if k["model"] == "random_forest")
    assert "Forests do not grow here" in broken["problem"]
    with pytest.raises(PipelineError, match="Forests do not grow here"):
        split.tune("random_forest", trials=4, threads=1)


def test_weak_trials_stop_after_a_clearly_worse_first_fold(tmp_path):
    rng = np.random.default_rng(1)
    size = rng.normal(size=13_000)
    pl.DataFrame({"size": size, "price": np.sin(3 * size) + 0.2 * rng.normal(size=13_000)}).write_csv(
        tmp_path / "homes.csv"
    )
    p = lc.create(tmp_path / "p", task="regression")
    p.add(tmp_path / "homes.csv")
    p.roles("homes", price="target")
    p.split("homes")
    space = {"num_leaves": [2, 3, 4, 8, 16], "n_estimators": [5, 20]}
    run = p.tune("lightgbm", trials=9, space=space)
    whole = p.tune("lightgbm", trials=9, space=space, stop_weak=False)
    stopped = [t for t in run["trials"] if t["mean"] is None]
    assert stopped
    assert all(t["first_fold"] > run["summary"]["rmse"]["mean"] for t in stopped)
    assert all(t["mean"] is not None for t in whole["trials"])
    assert run["summary"]["rmse"]["mean"] == pytest.approx(whole["summary"]["rmse"]["mean"], rel=0.02)


def test_a_search_can_be_ended_by_hand_with_the_best_so_far(split):
    runner = jobs.JobRunner()
    job = runner.submit(split.store, "train", {"model": "lightgbm", "search": {"trials": 200}})
    wait(split.store, job, {"running"})
    until(lambda: (jobs.get_job(split.store, job["id"]).get("stage") or "").startswith("Trial"))
    runner.finish(split.store, job["id"])
    done = wait(split.store, job)
    assert done["state"] == "succeeded", done
    run = split.runs()[-1]
    assert run["tuning"]["ended"] == "stopped"
    assert len(run["trials"]) < 200
    assert runner.finish(split.store, job["id"])["state"] == "succeeded"  # too late, and no harm


@pytest.mark.parametrize("model", ["lightgbm", "neural_network"])
def test_a_search_ended_before_its_first_trial_still_gives_one_model(split, model):
    def progress(stage, part):
        pass

    progress.enough = lambda: True
    run = training.train(split.store, model, search={"trials": 20}, progress=progress)
    assert len(run["trials"]) == 1 and run["tuning"]["ended"] == "stopped"


def test_a_forecast_is_searched_too(tmp_path):
    p = start_forecast(tmp_path, shops())
    p.split("sales", horizon=4, folds=3)
    run = p.tune(trials=8, models=["last_value", "ridge", "lightgbm"])
    assert run["tuning"]["auto"]
    assert run["model"] in ("last_value", "ridge", "lightgbm")
    scored = [t["mean"] for t in run["trials"] if t["mean"] is not None]
    assert run["trials"][run["best_trial"] - 1]["mean"] == min(scored)
    # Smoothing has no settings to try. When it leads, the search goes on with the others.
    more = p.tune(trials=8, models=["last_value", "ets", "arima", "ridge", "lightgbm"])
    assert (more["model"], len(more["trials"])) == ("ets", 8)
    one = p.tune("ridge", trials=5)
    assert one["trials"][0]["params"] == {} or "alpha" in one["spec"]["params"]
    both = p.tune(trials=6, models=["last_value", "ets", "ridge"], stack=True)
    assert both["tuning"]["asked"]["stack"]
    with pytest.raises(PipelineError, match="no preparation"):
        p.tune("ridge", trials=8, space={"prep.bins": [0, 4]})


def test_a_search_from_the_command_line(split, monkeypatch, capsys):
    monkeypatch.chdir(split.store.path)
    words = ["train", "lightgbm", "--search", "--trials", "5", "--range", "num_leaves=4..12"]
    assert main([*words, "--range", "n_estimators=10,20", "--json"]) == 0, capsys.readouterr().err
    run = split.runs()[-1]
    assert run["tuning"]["space"]["lightgbm"] == {
        "num_leaves": {"from": 4, "to": 12},
        "n_estimators": [10, 20],
    }
    assert main(["train", "auto", "--trials", "4", "--models", "logistic,lightgbm"]) == 0
    assert "usual settings" in capsys.readouterr().out
    assert split.runs()[-1]["tuning"]["auto"]


def test_the_run_can_be_stored_and_read(split):
    run = split.tune("logistic", trials=4)
    assert json.loads(json.dumps(run["tuning"])) == run["tuning"]
    assert "optuna" in run["environment"]["packages"]


def test_a_trial_that_takes_too_long_is_stopped_and_the_search_goes_on(split):
    # The usual settings are quick. One value makes a model that would take minutes.
    space = {"n_estimators": [50, 60, 70, 100_000]}
    begun = time.monotonic()
    run = split.tune("lightgbm", space=space, trials=4, trial_seconds=4)
    assert time.monotonic() - begun < 45
    slow = [t for t in run["trials"] if t.get("slow")]
    assert [t["params"]["n_estimators"] for t in slow] == [100_000]
    assert slow[0]["mean"] is None and slow[0]["seconds"] == 4 and "time for one trial" in slow[0]["problem"]
    assert sum(t["mean"] is not None for t in run["trials"]) >= 3
    assert any("were stopped, because they took longer than 4 seconds" in n for n in run["notes"])
    assert run["tuning"]["asked"]["trial_seconds"] == 4


def test_a_trial_in_the_middle_is_stopped_when_the_time_is_up(split):
    begun = time.monotonic()
    run = split.tune(
        "lightgbm", space={"n_estimators": {"from": 90_000, "to": 100_000}}, trials=30, minutes=0.12
    )
    assert time.monotonic() - begun < 7.2 + 15  # each trial alone would take minutes
    assert run["tuning"]["ended"] == "minutes" and run["tuning"]["unfinished"] >= 1
    assert any("stopped in the middle and do" in n for n in run["notes"])


def test_without_room_for_a_worker_the_limit_is_called_approximate(split, monkeypatch):
    monkeypatch.setattr(folds, "free_memory", lambda: 0.0)
    run = split.tune("logistic", space={"C": [0.1, 0.2, 0.3]}, trials=4, minutes=5)
    assert len(run["trials"]) == 4
    assert any("only approximate" in n for n in run["notes"])


def test_forecasts_have_no_limit_for_one_trial():
    with pytest.raises(PipelineError, match="no limit for one trial"):
        tuning.plan("auto", "forecasting", None, {"trial_seconds": 5}, 1000)


def test_fewer_rows_are_explained_when_there_is_little_time(split):
    run = split.train("lightgbm", params={"n_estimators": 20})
    folder = split.store.path / "splits" / run["split"]
    df = store_files.read(folder / "dev")
    fitted = json.loads((split.store.path / "runs" / run["id"] / "model.json").read_text())
    df = pl.concat([df] * (1 + 40_000 // df.height))
    truth = core.real_values(df, fitted["spec"])
    many, few = (training.explain(df, fitted, truth, "log_loss", seconds=s) for s in (None, 0.0))
    assert many["rows"] > few["rows"] == training.EXPLAIN_LEAST
    assert {p["feature"] for p in few["permutation"]} == {p["feature"] for p in many["permutation"]}


def test_each_kind_can_have_settings_of_its_own(split):
    plain = split.tune(trials=8, models=["logistic", "lightgbm"])
    same = split.tune(trials=8, models=["logistic", "lightgbm"], params={})
    assert tried(plain) == tried(same)
    run = split.tune(
        trials=12,
        models=["logistic", "lightgbm", "neural_network"],
        space={"lightgbm.num_leaves": {"from": 3, "to": 9}},
        params={"class_weight": "balanced", "lightgbm.learning_rate": 0.1, "logistic.C": 0.5},
    )
    assert {t["model"] for t in run["trials"]} == {"logistic", "lightgbm"}
    assert any("Neural network knows no weights per outcome" in n for n in run["notes"])
    assert run["tuning"]["unfit"][0]["model"] == "neural_network"
    for t in run["trials"]:
        assert t["params"]["class_weight"] == "balanced"
        if t["model"] == "lightgbm":
            assert t["params"]["learning_rate"] == 0.1
            assert t["params"]["max_depth"] == -1  # naming one setting to try means only that one
        else:
            assert t["params"]["C"] == 0.5
    leaves = [t["params"]["num_leaves"] for t in run["trials"] if t["model"] == "lightgbm"]
    assert len(set(leaves)) > 2 and all(3 <= n <= 9 for n in leaves[1:])
    assert run["tuning"]["space"]["logistic"] == {}
    more = split.tune(continue_from=run, trials=2)
    assert more["trials"][-1]["params"]["class_weight"] == "balanced"


def test_the_goal_is_asked_once_for_all_kinds():
    plan = tuning.plan(
        "auto",
        "regression",
        {"objective": "quantile", "quantile": 0.9},
        {"models": ["ridge", "quantile", "lightgbm"]},
        500,
    )
    assert plan.models == ["quantile", "lightgbm"]
    assert plan.fixed_of("lightgbm") == {"objective": "quantile", "quantile": 0.9}
    assert plan.fixed_of("quantile") == {"quantile": 0.9}
    assert plan.unfit == [
        {
            "model": "ridge",
            "why": "scikit-learn - Ridge regression has no goal to choose, so it cannot aim for quantile.",
        }
    ]
    refused = [
        ({"class_weight": "balanced"}, {"stack": True}, "cannot aim for class_weight"),
        ({"lightgbm.class_weight": "balanced"}, {}, "set once"),
        ({"C": 1.0}, {}, "say whose"),
        ({"svm.C": 1.0}, {}, "not among"),
        ({"lightgbm.num_leaves": 9}, {"space": {"lightgbm.num_leaves": [4, 8]}}, "has a value"),
        ({"lightgbm.num_leaves": 0}, {}, "num_leaves"),
    ]
    for params, search, words in refused:
        with pytest.raises(PipelineError, match=words):
            tuning.plan("auto", "classification", params, {"models": ["logistic", "lightgbm"], **search}, 500)
    with pytest.raises(PipelineError, match="None of these kinds"):
        tuning.plan("auto", "regression", {"objective": "absolute"}, {"models": ["ridge"]}, 500)
