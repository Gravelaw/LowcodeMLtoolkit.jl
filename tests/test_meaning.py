"""What a column means: labels, steps in an order, yes or no, amounts, counts. Charts, models and groups follow it once a
person said it, whatever kind of model it is."""

import importlib.util
import json
import shutil

import numpy as np
import polars as pl
import pytest

import lowcodeml as lc
from lowcodeml import codes
from lowcodeml import portable as core

STEPS = ["very low", "low", "medium", "high", "very high"]
MODELS = ["linear", "lightgbm", "xgboost", "catboost", "random_forest", "svm", "neural_network"]


@pytest.fixture(scope="module")
def made(tmp_path_factory):
    """600 rows: `y` rises with five steps that the alphabet puts in another order, and jumps with regions 1 to 4."""
    rng, n, folder = np.random.default_rng(1), 600, tmp_path_factory.mktemp("meaning")
    step, region = rng.integers(0, 5, n), rng.integers(1, 5, n)
    frame = pl.DataFrame(
        {
            "level": [None if i % 23 == 0 else STEPS[k] for i, k in enumerate(step)],
            "region": region,
            "x": rng.normal(size=n),
            "y": step * 1.5 + np.array([0, 5, -3, 4, 1])[region] + rng.normal(0, 1, n),
        }
    )
    frame.write_csv(folder / "t.csv")
    p = lc.create(folder / "p", task="regression")
    p.add(folder / "t.csv", "t")
    p.roles("t", y="target")
    p.split("t")
    return p


@pytest.fixture
def project(made, tmp_path):
    shutil.copytree(made.store.path, tmp_path / "p")
    return lc.open(tmp_path / "p")


def error(run):
    return run["summary"]["rmse"]["mean"]


def say(p):
    p.names("t", level={"kind": "steps", "order": STEPS}, region={"kind": "labels"})


def needs(model):
    if model == "xgboost" and not importlib.util.find_spec("xgboost"):
        pytest.skip("needs XGBoost")


def test_names_alone_change_no_model_and_the_run_says_so(project):
    plain = project.train("linear")
    project.names("t", region={1: "North", 2: "South"})
    again = project.train("linear")
    assert error(again) == error(plain) > 2.5
    assert again["spec"]["prep"]["columns"] == {}
    assert any("region: the model reads its codes as numbers" in n for n in again["notes"])


@pytest.mark.parametrize("model", MODELS)
def test_every_kind_of_model_follows_the_meaning(project, model, tmp_path):
    needs(model)
    say(project)
    new = pl.DataFrame({"level": ["high", "strange", None], "region": [2, 9, None], "x": [0.0, 0.0, 0.0]})
    new.write_csv(tmp_path / "new.csv")
    for way in (None, {"level": "place"}):
        run = project.train(model, meanings=way)
        assert error(run) < (3 if model == "random_forest" else 1.35)
        assert run["spec"]["prep"]["columns"]["level"]["order"] == STEPS
        assert any(n.startswith("Read by what they mean: level (5 steps") for n in run["notes"])
        told = project.predict(run, tmp_path / "new.csv", out := tmp_path / f"{run['id']}.csv")
        assert any("never seen" in w for w in told["notes"])  # a new label is no error
        assert pl.read_csv(out)["y"].is_finite().all()


def test_one_run_can_leave_the_meaning_out(project):
    plain = project.train("linear")
    say(project)
    assert error(project.train("linear", meanings="off")) == error(plain)
    some = project.train("linear", meanings={"region": "number"})
    assert set(some["spec"]["prep"]["columns"]) == {"level"}
    with pytest.raises(core.PipelineError, match="give each column one of"):
        project.train("linear", meanings={"region": "colour"})
    with pytest.raises(core.PipelineError, match="is not an input"):
        project.train("linear", meanings={"y": "labels"})


def test_a_run_keeps_its_meaning_when_the_project_changes(project):
    say(project)
    run = project.train("lightgbm", grid={"num_leaves": [7, 15]})
    project.names("t", level=None, region=None)
    again = project.train(from_trial=(run["id"], run["best_trial"]))
    assert again["spec"]["prep"] == run["spec"]["prep"]
    assert error(again) == pytest.approx(error(run))


def test_labels_come_from_the_training_rows_of_a_fold():
    df = pl.DataFrame({"g": ["a", "b", "c", "a", "b", "c"], "k": [3, 1, 2, 3, 1, 2]})
    prep = {"columns": {"g": {"meaning": "steps", "order": ["c", "b", "a"]}, "k": {"meaning": "labels"}}}
    mask = np.array([True, True, False, True, True, False])
    for model in ("lightgbm", "linear"):
        level, label = core.fit_prep(df, ["g", "k"], prep, model, mask)
        assert {*level["levels"], level["reference"]} - {None} == {"a", "b"}
        assert {*label["levels"], label["reference"]} - {None} == {"3", "1"}
    x, _ = core.apply_prep(df, core.fit_prep(df, ["g"], prep, "lightgbm", mask))
    assert np.isnan(x[[2, 5], 0]).all() and x[1, 0] < x[0, 0]  # b is below a, and c is not known


def test_steps_can_keep_a_direction_and_labels_cannot(project):
    say(project)
    assert error(project.train("lightgbm", directions={"level": "up"})) < 1.35
    with pytest.raises(core.PipelineError, match="no higher or lower"):
        project.train("lightgbm", directions={"region": "up"})


def test_explanations_keep_the_order(project):
    say(project)
    run = project.train("linear")
    shown = project.partial_dependence(run, "level")
    assert [p["value"] for p in shown["points"]] == STEPS and shown["kind"] == "label"
    shown = project.partial_dependence(run, "region")
    assert [p["value"] for p in shown["points"]] == [1, 2, 3, 4] and shown["kind"] == "label"


def test_groups_and_unusual_rows_read_steps_as_one_number(project):
    say(project)
    for run in (project.find_groups("t", 3), project.find_unusual("t", 0.02, method="isolation_forest")):
        columns = run["spec"]["prep"]["columns"]
        assert columns["level"]["steps"] == "place" and columns["region"] == {"meaning": "labels"}


def test_charts_keep_an_order_of_words_and_codes(project):
    project.names(
        "t", level={"kind": "steps", "order": STEPS}, region={"kind": "steps", "order": [3, 1, 2, 4]}
    )
    known = codes.codes_of(project.store, "t")
    lf = codes.named(project.frame("t").lazy(), known, ["level", "region"])
    assert lf.collect()["level"].dtype.categories.to_list() == STEPS
    assert lf.collect()["region"].dtype.categories.to_list() == ["3", "1", "2", "4"]
    shown = project.names("t")["codes"]["level"]
    assert shown == {"title": "", "kind": "steps", "names": {}, "order": STEPS, "said": True}


@pytest.mark.parametrize(
    "values, kind, order",
    [
        (["High", "low", "Medium"], "steps", ["low", "Medium", "High"]),
        (["yes", "no"], "yes_no", ["no", "yes"]),
        (["Oslo", "Bergen"], "labels", None),
        (["low", "Oslo"], "labels", None),
        ([0, 1], "yes_no", None),
        ([1, 2, 3], "steps", None),
        ([3, 17, 40], "labels", None),
        ([], "labels", None),
    ],
)
def test_a_meaning_is_suggested_from_the_values(values, kind, order):
    assert codes.suggest(values) == {"kind": kind} | ({"order": order} if order else {})


@pytest.mark.parametrize(
    "given, why",
    [
        ({"kind": "amounts"}, "holds words"),
        ({"kind": "steps"}, "need an order"),
        ({"kind": "steps", "order": ["low"]}, "at least two"),
        ({"kind": "steps", "order": ["low", "low"]}, "at least two"),
        ({"kind": "yes_no", "order": ["low", "high", "medium"]}, "with two values"),
        ({"kind": "colour", "names": {}}, "must be one of"),
    ],
)
def test_what_cannot_be_said(project, given, why):
    with pytest.raises(core.PipelineError, match=why):
        project.names("t", level=given)


def test_the_command_line_says_it_too(project, capsys, monkeypatch):
    from lowcodeml.cli import main

    monkeypatch.chdir(project.store.path)
    assert main(["names", "t", "level", "--order", *STEPS]) == 0
    capsys.readouterr()
    assert main(["train", "linear", "--meaning", "level=place", "--json"]) == 0
    run = json.loads(capsys.readouterr().out)
    assert run["spec"]["prep"]["columns"]["level"]["steps"] == "place"


def test_rare_labels_are_grouped_from_a_number_of_training_rows():
    df = pl.DataFrame({"g": ["a"] * 9 + ["b"] * 6 + ["c"] * 2 + ["d"]})
    for model in ("lightgbm", "ridge"):
        [entry] = core.fit_prep(df, ["g"], {"rare_from": 5}, model)
        assert entry["levels"] == ["a", "b"] and entry["other"]
        [entry] = core.fit_prep(df, ["g"], {"rare_from": 100}, model)
        assert entry["levels"] == ["a"]  # one is always left
        [entry] = core.fit_prep(df, ["g"], {}, model)
        assert entry["levels"] == ["a", "b", "c", "d"] and not entry["other"]


def test_blanks_have_a_reason_and_are_counted_apart(project):
    rows = project.frame("t").group_by("region").len()
    four = rows.filter(region=4)["len"].item()
    project.names("t", region={"kind": "steps", "names": {4: "no answer"}, "reasons": {4: "refused"}})
    assert project.frame("t")["region"].null_count() == four
    shown = codes.to_name(project.store, "t", "region")
    assert shown["codes"][-1] == {"code": "4", "name": "no answer", "rows": four, "reason": "refused"}
    assert [c["code"] for c in shown["codes"]] == ["1", "2", "3", "4"]
    steps = project.store.table_entry("t")["steps"]
    project.names(
        "t", region={"kind": "steps", "reasons": {4: "not_known"}}
    )  # another reason changes no value
    assert project.store.table_entry("t")["steps"] == steps
    assert codes.blanks(project.store, "t", "region") == {"4": {"rows": four, "reason": "not_known"}}
    project.names("t", region={"kind": "steps", "reasons": {}})
    assert project.store.table_entry("t")["steps"] == [] and project.frame("t")["region"].null_count() == 0
    with pytest.raises(core.PipelineError, match="is no reason"):
        project.names("t", region={"reasons": {4: "bored"}})


def test_a_reason_goes_when_the_meaning_goes_and_a_model_learns_only_the_blank(project):
    project.names("t", region={"kind": "labels", "reasons": {4: "refused"}})
    project.split("t")
    for model in ("linear", "lightgbm"):
        run = project.train(model)
        assert "refused" not in json.dumps(run["spec"]["prep"])
    project.names("t", region=None)
    assert project.store.table_entry("t")["steps"] == [] and project.names("t")["codes"] == {}


def test_groups_are_compared_by_what_the_values_mean(project):
    usual = project.compare_groups("t", "region", "level", groups=["low", "high"])
    assert usual["method"].startswith("Welch")
    project.names(
        "t", region={"kind": "steps", "order": [3, 1, 2, 4]}, level={"kind": "steps", "order": STEPS}
    )
    steps = project.compare_groups("t", "region", "level", groups=["low", "high"])
    assert steps["method"].startswith("Brunner-Munzel")
    assert any("1 is 3, 2 is 1, 3 is 2, 4 is 4" in c["detail"] for c in steps["checks"])
    many = project.compare_groups("t", "level", "region", groups=["1", "2", "3"])  # words have places too
    assert many["method"].startswith("Kruskal-Wallis")
    project.names("t", region={"kind": "amounts"})
    assert project.compare_groups("t", "region", "level")["method"].startswith("Welch")
    project.names("t", region={"kind": "labels"})
    assert any(
        c["check"] == "what the values mean" for c in project.compare_groups("t", "region", "level")["checks"]
    )


def test_a_regression_compares_labels_with_the_chosen_one(project):
    before = project.regression("t", "y", ["region"])
    assert [t["term"] for t in before["terms"]] == ["(intercept)", "region"]
    project.names("t", region={"kind": "labels", "names": {1: "North", 2: "South"}, "compared": "North"})
    after = project.regression("t", "y", ["region"])
    assert after["references"] == {"region": "North"}
    found = {t["term"]: t["estimate"] for t in after["terms"]}
    assert found["region = South"] == pytest.approx(-8, abs=0.7) and set(found) == {
        "(intercept)", "region = South", "region = 3", "region = 4",
    }  # fmt: skip
    assert after["r_squared"] > before["r_squared"] + 0.3
    assert project.names("t", region={"compared": ""})["codes"]["region"]["kind"] == "labels"
    assert project.regression("t", "y", ["region"])["references"] == {"region": "South"}


def test_answers_lean_around_the_chosen_middle(project):
    from lowcodeml import amounts

    project.names("t", level={"kind": "steps", "order": STEPS, "middle": "low"})
    assert amounts.lean(project.store, "t", "region", "level")["middle"] == "low"
    few = amounts.lean(project.store, "t", "region", "level", where="level != 'very low'")
    assert few["middle"] != "low"
    for wrong, why in (("very high", "each side"), ("huge", "no value")):
        with pytest.raises(lc.PipelineError, match=why):
            project.names("t", level={"middle": wrong})


def test_a_misspelled_step_is_refused_and_a_step_to_come_is_noted(project):
    wrong = [*STEPS[:-1], "very hihg"]
    with pytest.raises(
        lc.PipelineError, match="No row has 'very hihg' in level, and the order leaves out 'very high'"
    ):
        project.names("t", level={"kind": "steps", "order": wrong})
    said = project.names("t", level={"kind": "steps", "order": [*STEPS, "extreme"]})
    assert said["notes"] == ["No row has 'extreme' in level yet."]
    said = project.names("t", level={"kind": "steps", "order": STEPS[:-1]})
    assert "leaves out 'very high'" in said["notes"][0]
    named = {v: v.title() for v in wrong}
    with pytest.raises(
        lc.PipelineError, match="No row has 'very hihg' in level"
    ):  # when the names give the order, too
        project.names("t", level={"kind": "steps", "names": named})


def test_naming_steps_again_in_another_order_turns_nothing_round(project):
    project.names("t", level={"kind": "steps", "names": {v: v.title() for v in STEPS}})
    kept = project.names("t", level={v: v.upper() for v in reversed(STEPS)})["codes"]["level"]
    assert kept["order"] == STEPS
    lines = [f"level,{v},Level {v}" for v in reversed(STEPS)]
    file = project.store.path.parent / "names.csv"
    file.write_text("\n".join(["column,code,name", *lines]))
    assert project.names("t", file)["codes"]["level"]["order"] == STEPS


def test_an_older_app_refuses_a_model_that_follows_a_meaning(project):
    def form(run):
        return json.loads((project.store.path / "runs" / run["id"] / "model.json").read_text())["format"]

    assert form(project.train("lightgbm")) < core.MEANT
    project.names("t", level={"kind": "steps", "order": STEPS})
    assert form(project.train("lightgbm")) == core.MEANT
    assert form(project.train("neural_network")) == core.MEANT
    project.names("t", level=None)
    assert form(project.train("linear", prep={"new_labels": "refuse"})) == core.MEANT
