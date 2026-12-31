"""The best trials of one kind of model put together, and the fastest trial that is about as good as the best one."""

import pytest
from test_export import execute
from test_multiclass import medals, start

from lowcodeml import PipelineError, tuning
from lowcodeml import registry as reg
from lowcodeml.scoring import Scorer

FEW = {"max_depth": {"from": 2, "to": 6}, "learning_rate": {"from": 0.02, "to": 0.3}}
QUICK = {"n_estimators": 20}


@pytest.fixture
def games(tmp_path):
    p = start(tmp_path, medals(700))
    p.split("medals", folds=3)
    return p


@pytest.mark.parametrize(
    "model, params, space",
    [
        ("xgboost", QUICK, FEW),
        ("neural_network", {"max_epochs": 15}, {"alpha": {"from": 1e-5, "to": 1.0}}),
    ],
)
def test_the_best_trials_together_answer_everywhere(games, tmp_path, model, params, space):
    run = games.tune(model, trials=6, params=params, space=space, together=3)
    mix = run["trials"][-1]
    assert mix["model"] == "stack" and mix["params"]["models"] == [model, f"{model}:2", f"{model}:3"]
    best = sorted((t for t in run["trials"][:-1] if t["mean"] is not None), key=lambda t: t["mean"])[:3]
    names = mix["params"]["models"]
    for name, trial in zip(names, best, strict=True):  # each member has the settings of its own trial
        for setting in space:
            assert mix["params"][f"{name}.{setting}"] == trial["params"][setting]
    assert run["tuning"]["asked"]["together"] == 3 and not run["tuning"]["asked"]["stack"]
    # Trained by its own settings, it goes through all that comes after a model.
    again = games.train("stack", params=mix["params"])
    assert [m["model"] for m in again["members"]] == names
    assert len({m["label"] for m in again["members"]}) == 3
    assert sum(m["share"] for m in again["members"]) == pytest.approx(1)
    if run["model"] == "stack":
        assert again["summary"] == run["summary"]
    games.register(again, "mix")
    row = {"id": 1, "points": 0.9, "hours": 5.0, "club": "east"}
    assert Scorer(reg.resolve(games.store, "mix@1")).records([row], output="both")[0][0]["medal"]
    games.export(again, tmp_path / "out")
    done = execute(tmp_path / "out")
    assert done.returncode == 0, done.stdout + done.stderr


def test_the_fast_trial_takes_the_place_of_the_best(games, monkeypatch):
    real, best = tuning.quicker, games.tune("xgboost", trials=4, params=QUICK, space=FEW)
    fast = 2 if best["best_trial"] != 2 else 3

    def slow(run):
        times = [{**t, "sd": 9.0, "seconds": 0.1 if t["trial"] == fast else 5.0} for t in run["trials"]]
        return real({**run, "trials": times})

    monkeypatch.setattr(tuning, "quicker", slow)
    run = games.tune("xgboost", trials=4, params=QUICK, space=FEW, prefer="fast")
    assert run["best_trial"] == fast and run["tuning"]["instead"]["best"] == best["best_trial"]
    assert run["spec"]["params"] == run["trials"][fast - 1]["params"]
    assert run["summary"][run["metric"]]["mean"] == run["trials"][fast - 1]["mean"]
    assert run["tuning"]["said"].startswith(f"Trial {fast} is the model: it is 50 times as fast")
    assert any(n.startswith("Chosen from 4 trials") for n in run["notes"])
    alone = games.train(from_trial=(best["id"], fast))
    assert alone["summary"] == run["summary"]  # the same model as that trial on its own


def test_nothing_faster_is_said(games):
    run = games.tune("logistic", trials=3, prefer="fast", space={"C": {"from": 0.9, "to": 1.1}})
    assert "instead" in run["tuning"] or any("Score and speed" in n for n in run["notes"])


@pytest.mark.parametrize(
    "asked, words",
    [
        ({"together": 1}, "2 to 10"),
        ({"prefer": "cheap"}, "prefer must be"),
        ({"together": 3, "params": {"class_weight": "balanced"}}, "cannot be put together"),
    ],
)
def test_wishes_that_cannot_be_met_are_refused(games, asked, words):
    with pytest.raises(PipelineError, match=words):
        games.tune("lightgbm", trials=3, **asked)
    with pytest.raises(PipelineError, match="stack"):
        games.tune("auto", trials=8, together=3)


def test_two_of_a_kind_need_a_number(games):
    with pytest.raises(PipelineError, match="xgboost:2"):
        games.train("stack", params={"models": ["xgboost", "xgboost"]})
