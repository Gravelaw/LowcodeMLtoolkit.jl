"""Settings that drop columns or hold trees back, places to look that follow the table, and a search that knows when
nothing improves any more."""

import json

import numpy as np
import pytest
from test_forecasting import shops
from test_forecasting import start as start_forecast
from test_trust import BOOSTED

from lowcodeml import PipelineError, further, side_by_side, training, tuning
from lowcodeml import portable as core
from lowcodeml.cli import main

SMALL = {"n_estimators": {"from": 10, "to": 40}, "num_leaves": {"from": 3, "to": 15}}


def rows(n=600, columns=12, seed=0):
    rng = np.random.default_rng(seed)
    x = rng.normal(size=(n, columns))
    return (
        x,
        3 * x[:, 0] - 2 * x[:, 1] + rng.normal(size=n),
        [{"name": f"c{i}", "kind": "number"} for i in range(columns)],
    )


def fitted(name, x, y, state, task="regression", classes=1, **params):
    more = {"weight": params.pop("weight", None)}
    return core.fit_model(name, task, params, x, y, state, 1, 2, classes, **more)


# ---- a penalty that drops columns


def test_a_line_that_drops_columns_is_an_elastic_net():
    from sklearn.linear_model import ElasticNet

    x, y, state = rows()
    found = fitted("ridge", x, y, state, alpha=60.0, l1_share=0.7)
    n, spread = len(y), y.std()
    size, square = 60 / n * 0.7 * spread, 60 / n * 0.3
    same = ElasticNet(alpha=size + square, l1_ratio=size / (size + square), tol=1e-10).fit(x, y)
    assert found["coef"] == pytest.approx(same.coef_, abs=1e-3)
    gone = [i for i, c in enumerate(found["coef"]) if c == 0]
    assert 0 not in gone and 1 not in gone and len(gone) >= 8
    assert found["notes"][0].startswith(f"The penalty dropped {len(gone)} of 12 columns: ")


def test_a_share_near_zero_is_the_usual_ridge():
    x, y, state = rows()
    usual, nearly = (fitted("ridge", x, y, state, alpha=20.0, l1_share=s) for s in (0.0, 1e-7))
    assert nearly["coef"] == pytest.approx(usual["coef"], abs=1e-4)


def test_the_unit_of_the_target_does_not_change_which_columns_stay():
    x, y, state = rows()
    euros, cents = (fitted("ridge", x, y * by, state, alpha=60.0, l1_share=1.0) for by in (1, 100))
    assert np.array(cents["coef"]) == pytest.approx(100 * np.array(euros["coef"]), abs=1e-2)
    assert [c == 0 for c in cents["coef"]] == [c == 0 for c in euros["coef"]]


def test_rows_that_count_twice_are_like_rows_that_come_twice():
    x, y, state = rows(300)
    much = np.r_[np.full(100, 2.0), np.ones(200)]
    twice = np.r_[np.arange(100), np.arange(300)]
    one = fitted("ridge", x, y, state, alpha=30.0, l1_share=0.5, weight=much)
    other = fitted("ridge", x[twice], y[twice], state, alpha=30.0, l1_share=0.5)
    assert one["coef"] == pytest.approx(other["coef"], abs=1e-3)


@pytest.mark.parametrize("classes", [1, 3])
@pytest.mark.parametrize("share", [0.5, 1.0])
def test_chances_that_drop_columns_agree_with_scikit_learn(classes, share):
    from sklearn.linear_model import LogisticRegression

    x, y, state = rows()
    y = (y > 0).astype(float) if classes == 1 else np.digitize(y, [-2, 2]).astype(float)
    found = fitted("logistic", x, y, state, "classification", classes, C=0.05, l1_share=share)
    theirs = LogisticRegression(solver="saga", C=0.05, l1_ratio=share, tol=1e-8, max_iter=20_000).fit(x, y)
    mine = np.atleast_2d(found["coef"])

    def cost(weights, start):
        raw = x @ weights.T + start
        if classes == 1:
            fit = np.sum(np.logaddexp(0, raw[:, 0]) - y * raw[:, 0])
        else:
            fit = np.sum(np.log(np.exp(raw).sum(axis=1)) - raw[np.arange(len(y)), y.astype(int)])
        return 0.05 * fit + (1 - share) / 2 * np.sum(weights**2) + share * np.abs(weights).sum()

    assert cost(mine, np.atleast_1d(found["intercept"])) == pytest.approx(
        cost(theirs.coef_, theirs.intercept_), rel=1e-4
    )
    assert mine == pytest.approx(theirs.coef_, abs=0.01)
    assert (mine == 0).any(axis=0).sum() >= 5  # exactly 0, not only small


def test_too_strong_a_penalty_is_said():
    x, y, state = rows()
    found = fitted("ridge", x, y, state, alpha=1e6, l1_share=1.0)
    assert not any(found["coef"]) and "dropped every column" in found["notes"][0]
    assert found["intercept"] == pytest.approx(y.mean())


def test_a_run_names_the_dropped_columns_and_answers(split, csv):
    run = split.train("logistic", params={"C": 0.01, "l1_share": 1.0})
    assert any(n.startswith("The penalty dropped") for n in run["notes"])
    assert run["spec"]["params"]["l1_share"] == 1.0
    for wrong in (-0.1, 1.1, "much"):
        with pytest.raises(PipelineError, match="l1_share must be a number from 0 to 1"):
            split.train("logistic", params={"l1_share": wrong})


# ---- finer settings of trees


def leaves(model):
    if model["kind"] == "xgboost":
        trees = json.loads(model["text"])["learner"]["gradient_booster"]["model"]["trees"]
        return [t["left_children"].count(-1) for t in trees]
    texts = model.get("texts") or [model["text"]]
    return [
        int(line.split("=")[1]) for t in texts for line in t.splitlines() if line.startswith("num_leaves=")
    ]


@pytest.mark.parametrize(
    ("name", "change"),
    [
        ("lightgbm", {"reg_alpha": 20.0}),
        ("lightgbm", {"min_split_gain": 20.0}),
        ("xgboost", {"reg_alpha": 20.0}),
        ("xgboost", {"min_split_loss": 20.0}),
        ("xgboost", {"min_child_weight": 60.0}),
        ("xgboost", {"max_leaves": 4}),
    ],
)
def test_each_setting_makes_smaller_trees(name, change):
    if name not in BOOSTED:
        pytest.skip("XGBoost is not here")
    x, y, state = rows()
    usual, held = (fitted(name, x, y, state, n_estimators=20, **p) for p in ({}, change))
    assert sum(leaves(held)) < 0.8 * sum(leaves(usual))
    if "max_leaves" in change:
        assert max(leaves(held)) == 4


def test_care_with_rare_labels_changes_a_model_with_labels():
    x, y, state = rows()
    x[:, 2] = np.random.default_rng(1).integers(0, 9, len(x))
    y = y + 3 * (x[:, 2] == 4)
    state[2]["kind"] = "codes"
    texts = {fitted("lightgbm", x, y, state, n_estimators=20, cat_smooth=c)["text"] for c in (10, 500)}
    assert len(texts) == 2


def test_borders_at_random_give_another_forest_that_is_read_back():
    x, y, state = rows()
    usual, other = (
        fitted("random_forest", x, y, state, n_estimators=40, extra_trees=e) for e in ("no", "yes")
    )
    assert usual["texts"] != other["texts"]
    assert other["texts"] == fitted("random_forest", x, y, state, n_estimators=40, extra_trees="yes")["texts"]
    core._BOOSTERS.clear()  # so that the text is checked and read
    said = core.predict_model({**other, "seen": [0]}, x)
    assert np.corrcoef(said, y)[0, 1] > 0.8


def test_one_leaf_is_no_tree():
    with pytest.raises(PipelineError, match="at least 2, or 0"):
        core.check_model("xgboost", "regression", {"max_leaves": 1})


# ---- where to look


def test_the_places_follow_the_table():
    def place(model, setting, rows=None, columns=None, **params):
        return tuning.usual_space(model, "classification", params, tuning.Table(rows, columns)).get(setting)

    assert place("lightgbm", "num_leaves") == place("lightgbm", "num_leaves", 50_000) == (4, 256, "log")
    assert place("lightgbm", "num_leaves", 100) == (4, 50, "log")
    assert place("lightgbm", "num_leaves", 50_000, max_depth=4) == (4, 16, "log")
    assert place("lightgbm", "num_leaves", 50_000, max_depth=2) is None
    assert place("lightgbm", "min_child_samples", 200_000)[1] == 1000
    assert place("random_forest", "colsample_bynode", 5000, 100)[0] == 0.1
    assert place("random_forest", "colsample_bynode", 5000, 101)[0] == 0.03
    assert (place("svm", "C", 1999)[1], place("svm", "C", 2000)[1]) == (1000, 100)
    assert place("svm", "gamma") == (0.0005, 10.0, "log")
    assert place("svm", "gamma", kernel="linear") is None
    # Measured: for yes or no, trying it made the found models worse.
    assert place("xgboost", "min_child_weight") is None
    for goal, tried in {"squared": True, "absolute": True, "poisson": False}.items():
        assert (
            "min_child_weight" in tuning.usual_space("xgboost", "regression", {"objective": goal})
        ) is tried


def test_the_members_of_a_stack_follow_the_table_too():
    params = core.check_model(
        "stack", "classification", {"models": ["svm", "lightgbm"], "svm.kernel": "linear"}
    )
    space = tuning.usual_space("stack", "classification", params, tuning.Table(100, 5))
    assert "svm.gamma" not in space and space["lightgbm.num_leaves"][1] == 50


def test_a_straight_border_is_not_tried_twice_for_its_reach():
    space = {"kernel": ["linear"], "gamma": [0.01, 0.1, 1.0]}
    plan = tuning.plan("svm", "classification", {}, {"trials": 30, "space": space}, 500)
    search = tuning.Search(plan, {"svm": core.check_model("svm", "classification", {})}, {}, 1)
    seen = []
    while found := search.round():
        for t in found:
            search.tell(t, 1.0 - t.number / 100)
            seen.append(t.params)
    assert len(seen) == 2 and search.ended == "all"  # the usual curved one, and one straight one


def test_a_forecast_also_tries_how_far_back_to_look(tmp_path):
    p = start_forecast(tmp_path, shops())
    p.split("sales", horizon=4, folds=3, step=4)
    season = training.get_split(p.store)["settings"]["season"]
    assert p.usual_space("ridge")["lags"] == [0, season, 2 * season]
    run = p.tune("ridge", trials=8)
    assert {t["params"]["lags"] for t in run["trials"]} > {0}
    assert run["tuning"]["table"] == {"season": season}


def test_pages_and_python_name_the_places_that_a_search_uses(split):
    run = split.tune("lightgbm", trials=2)
    assert run["tuning"]["space"]["lightgbm"] == split.usual_space("lightgbm")
    assert run["tuning"]["table"]["rows"] == training.get_split(split.store)["rows"]["dev"]


# ---- when to end


def searched(loss, no_better=None, trials=60, models=None):
    how = {"trials": trials, **({"no_better": no_better} if no_better else {})}
    plan = tuning.plan(
        "auto" if models else "ridge", "regression", {}, how | ({"models": models} if models else {}), 500
    )
    search = tuning.Search(plan, {m: core.check_model(m, "regression", {}) for m in plan.models}, {}, 1)
    while found := search.round():
        for t in found:
            search.tell(t, loss(t))
    return search


def test_a_search_ends_when_nothing_gets_better():
    search = searched(lambda t: 1.0 if t.number == 5 else 2.0, no_better=20)
    assert (search.ended, search.tried) == ("no_better", 32)  # 6 and 20, and then to the end of the round
    assert "the last 26 brought nothing better" in search.words()
    assert searched(lambda t: 1.0 if t.number == 5 else 2.0).tried == 60
    assert searched(lambda t: 1 / (t.number + 1), no_better=20).tried == 60


def test_the_limit_is_kept_with_the_run_and_counts_again_when_it_goes_on(split):
    run = split.tune("lightgbm", trials=60, no_better=5, space=SMALL)
    assert run["tuning"]["ended"] == "no_better" and len(run["trials"]) < 60
    assert run["tuning"]["asked"]["no_better"] == 5
    more = split.tune(continue_from=run["id"], trials=8)
    assert len(more["trials"]) == len(run["trials"]) + 8
    for wrong in (4, 201, 7.5, True):
        with pytest.raises(PipelineError, match="no_better must be a whole number from 5 to 200"):
            split.tune("lightgbm", no_better=wrong)


def test_the_limit_on_the_command_line(split, monkeypatch, capsys):
    monkeypatch.chdir(split.store.path)
    words = "train lightgbm --search --trials 40 --no-better 5 --range num_leaves=3..15 --json"
    assert main(words.split()) == 0
    assert json.loads(capsys.readouterr().out)["tuning"]["asked"]["no_better"] == 5


# ---- the best value at the edge


def hunted(value, place, name="alpha", model="ridge"):
    trials = [{"trial": 1, "model": model, "params": {name: value}, "prep": {}, "mean": 1.0}]
    return {"tuning": {"space": {model: {name: place}}}, "best_trial": 1, "trials": trials, "model": model}


def test_a_best_value_at_the_edge_is_said():
    wide = {"from": 0.001, "to": 1000}
    [found] = tuning.at_edges(hunted(950, wide))
    assert (found["setting"], found["end"]) == ("alpha", "highest")
    assert "alpha 950 (highest tried: 1000)" in tuning.edge_words([found])
    assert tuning.at_edges(hunted(0.0011, wide))[0]["end"] == "lowest"
    assert not tuning.at_edges(hunted(10, wide)) and not tuning.at_edges(hunted(10, [1, 10]))
    share = {"from": 0.5, "to": 1.0}  # there is nothing above all rows
    assert not tuning.at_edges(hunted(1.0, share, "subsample", "lightgbm"))
    assert tuning.at_edges(hunted(0.5, share, "subsample", "lightgbm"))
    assert tuning.edge_words([]) is None


def test_the_run_says_it_everywhere(split):
    run = split.tune(
        "lightgbm", trials=4, space={"num_leaves": {"from": 30, "to": 32}}, params={"n_estimators": 5}
    )
    edges = run["tuning"]["edges"]
    assert bool(edges) == any(n.startswith("The best value lies at the edge") for n in run["notes"])
    assert edges == tuning.at_edges(run)


# ---- runs from before


def as_before(project, run):
    """Turn a run into one of the version before these settings."""
    path = project.store.path / "runs" / run["id"] / "run.json"
    old = json.loads(path.read_text("utf-8"))
    new = {"reg_alpha", "min_split_gain", "cat_smooth", "l1_share", "extra_trees"}
    for params in (old["spec"]["params"], *(t["params"] for t in old["trials"])):
        for name in new & set(params):
            del params[name]
    if old.get("tuning"):
        del old["tuning"]["table"], old["tuning"]["edges"]
    path.write_text(json.dumps(old), "utf-8")


def test_an_older_run_with_the_same_settings_is_the_same(split):
    first, second = (split.train("lightgbm", params={"n_estimators": n}) for n in (20, 21))
    as_before(split, first)
    found = side_by_side.side_by_side(split.store, first["id"], second["id"])["settings"]
    assert [s["setting"] for s in found if not s["same"]] == ["n_estimators"]


def test_an_older_search_goes_on_where_it_looked(split, monkeypatch):
    whole = split.tune("lightgbm", trials=16, params={"n_estimators": 15})
    run = split.tune("lightgbm", trials=8, params={"n_estimators": 15})
    as_before(split, run)
    more = split.tune(continue_from=run["id"], trials=8)
    assert not any("way of searching has changed" in n for n in more["notes"])
    assert [t["mean"] for t in more["trials"]] == [t["mean"] for t in whole["trials"]]


def test_the_places_of_an_older_search_over_several_kinds():
    places = {
        "ridge": {"alpha": {"from": 1, "to": 5}, "prep.outliers": ["keep"]},
        "baseline": {"prep.outliers": ["keep"]},
    }
    assert further._places({"auto": True, "space": places}) == {
        "prep.outliers": ["keep"],
        "ridge.alpha": {"from": 1, "to": 5},
    }
