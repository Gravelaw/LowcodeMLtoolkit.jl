"""Categories that the dictionary of a column lists and no training row has: the list, what every kind of model answers
for them, and where that is said."""

import copy
import importlib.util
import json
import shutil
import subprocess
import sys

import numpy as np
import polars as pl
import pytest

import lowcodeml as lc
from lowcodeml import codes, insight, not_in_data, scoring, watch
from lowcodeml import portable as core
from lowcodeml.portable import PipelineError
from lowcodeml.project import ACTOR, read_json

NAMES = {
    str(i): name for i, name in enumerate(["None", "Low", "Mild", "Medium", "High", "Severe", "Critical"])
}
THERE, AWAY = [1, 3, 4, 6], [0, 2, 5]
MODELS = ["linear", "lightgbm", "xgboost", "catboost", "random_forest", "svm", "neural_network"]
QUICK = {
    "neural_network": {"max_epochs": 20},
    "catboost": {"n_estimators": 30},
    "xgboost": {"n_estimators": 30},
}


def rows(n=400, seed=1):
    rng = np.random.default_rng(seed)
    grade, site = rng.choice(THERE, n), rng.choice(["north", "south", "east"], n)
    x = rng.normal(size=n)
    push = grade * 0.8 + (site == "north") * 1.0 + 0.5 * x
    return pl.DataFrame(
        {
            "id": np.arange(n),
            "grade": grade,
            "site": site,
            "x": x.round(4),
            "y": (push * 2 + rng.normal(0, 0.5, n)).round(4),
            "left": np.where(push + rng.logistic(size=n) > 3.2, "yes", "no"),
            "kind": np.array(["a", "b", "c"])[np.digitize(push + rng.normal(0, 0.7, n), [2.4, 4])],
        }
    )


def ask(grades, site="south", x=0.3):
    n = len(grades)
    return pl.DataFrame({"id": np.arange(9000, 9000 + n), "grade": grades, "site": [site] * n, "x": [x] * n})


STEPS = {"kind": "steps", "names": NAMES, "order": [*NAMES]}
SITES = {"kind": "labels", "expected": {"west": {}}}


@pytest.fixture(scope="module")
def made(tmp_path_factory):
    folder = tmp_path_factory.mktemp("away")
    rows().write_csv(folder / "t.csv")
    out = {}
    for target in ("y", "left", "kind"):
        p = lc.create(folder / target, task="regression" if target == "y" else "classification")
        p.add(folder / "t.csv", target)
        p.roles(
            target,
            id="id",
            **{target: "target"},
            **{c: "ignore" for c in out | dict.fromkeys(("y", "left", "kind")) if c != target},
        )
        p.names(target, grade=STEPS, site=SITES)
        p.split(target, folds=3)
        out[target] = p
    return out


@pytest.fixture
def of(made, tmp_path):
    """The project that predicts this column."""

    def copied(target):
        shutil.copytree(made[target].store.path, tmp_path / target)
        return lc.open(tmp_path / target)

    return copied


@pytest.fixture
def project(of):
    return of("y")


def needs(model):
    if model in ("xgboost", "catboost") and not importlib.util.find_spec(model):
        pytest.skip(f"needs {model}")
    if model == "custom_network" and not importlib.util.find_spec("torch"):
        pytest.skip("needs PyTorch")


def train(p, model, **more):
    if model == "linear" and p.store.path.name != "y":
        model = "logistic"
    return p.train(model, **({"params": QUICK[model]} | more if model in QUICK else more))


def fitted_of(p, run):
    return read_json(p.store.path / "runs" / run["id"] / "model.json")


def say(p, run, frame):
    scorer = scoring.Scorer(p.store.path / "runs" / run["id"])
    return scorer.values(scorer.frame(frame.with_row_index(core.ROW).lazy()))


# ---- the list


def test_all_seven_categories_are_shown_and_no_name_slips(project):
    found = codes.to_name(project.store, "y", "grade")
    assert [(c["code"], c["name"]) for c in found["codes"]] == [*NAMES.items()]
    assert [c["code"] for c in found["codes"] if not c["rows"]] == ["0", "2", "5"]
    assert sum(c["rows"] for c in found["codes"]) == 320  # the test rows stay unseen


def test_a_category_can_be_added_with_a_name_a_place_and_a_rule(project):
    p = project
    p.names("y", grade={**STEPS, "names": {**NAMES, "7": "Worst"}, "order": [*NAMES, "7"]})
    assert codes.to_name(p.store, "y", "grade")["codes"][-1] == {"code": "7", "rows": 0, "name": "Worst"}
    p.names(
        "y",
        site={"kind": "labels", "expected": {"west": {"do": "same", "like": "north", "why": "same owner"}}},
    )
    kept = codes.codes_of(p.store, "y")["site"]
    assert codes.listed(kept) == ["west"] and kept["expected"]["west"]["like"] == "north"
    with pytest.raises(PipelineError, match="lies between no others"):
        p.names("y", site={"kind": "labels", "expected": {"west": {"do": "between"}}})
    with pytest.raises(PipelineError):
        p.names("y", site={"kind": "labels", "expected": {"west": {"do": "same"}}})
    with pytest.raises(PipelineError, match="complete"):
        p.names("y", site={"kind": "labels", "expected": {}, "complete": True})


def test_a_dictionary_beside_typed_names_lists_each_difference(project, tmp_path):
    """Names that were typed by hand and slipped by one place: the case that this was built for."""
    p = project
    slipped = {"1": "None", "3": "Low", "4": "Mild", "6": "Medium"}
    p.names("y", grade=None)
    p.names("y", grade=slipped)
    pl.DataFrame({"column": ["grade"] * 7, "code": [*NAMES], "name": [*NAMES.values()]}).write_csv(
        tmp_path / "d.csv"
    )
    seen = codes.from_file(p.store, "y", tmp_path / "d.csv", save=False, column="grade")
    assert [(d["code"], d["before"], d["now"]) for d in seen["differs"]["grade"]] == [
        (c, slipped[c], NAMES[c]) for c in slipped
    ]
    assert seen["without_rows"] == {"grade": ["0", "2", "5"]}
    assert codes.codes_of(p.store, "y")["grade"]["names"] == slipped  # a preview keeps nothing
    # One line stays as it was typed, all others follow the dictionary.
    with pytest.raises(PipelineError):  # "Medium" would stand for two codes
        done = codes.from_file(p.store, "y", tmp_path / "d.csv", column="grade", keep={"grade": ["6"]})
        if done["left_out"]:
            raise PipelineError(done["left_out"][0]["why"])
    codes.from_file(p.store, "y", tmp_path / "d.csv", column="grade")
    assert codes.codes_of(p.store, "y")["grade"]["names"] == NAMES


def test_lists_of_two_tables_are_joined_and_one_code_with_two_names_is_told():
    a = {"kind": "steps", "names": {"0": "None", "1": "Low"}, "order": ["0", "1"], "title": ""}
    b = {"kind": "steps", "names": {"1": "Low", "2": "Mild"}, "order": ["0", "1", "2"], "title": ""}
    both, twice = codes.joined([a, b])
    assert (
        both["names"] == {"0": "None", "1": "Low", "2": "Mild"}
        and both["order"] == ["0", "1", "2"]
        and not twice
    )
    b["names"]["1"] = "Light"
    assert codes.joined([a, b]) == (None, {"1": ["Low", "Light"]})


# ---- what a model answers


def test_a_linear_model_answers_a_step_between_two_others_halfway(project):
    p, run = project, train(project, "linear")
    fitted = fitted_of(p, run)
    one, two, three, four, five, six = say(p, run, ask([1, 2, 3, 4, 5, 6]))
    assert two == pytest.approx((one + three) / 2, rel=1e-12) and five == pytest.approx(
        (four + six) / 2, rel=1e-12
    )
    # By hand: each step has a column of its own, and what stands between two of them moves by half of each.
    names, coef = core.prep_names(fitted["prep"]), fitted["model"]["coef"]
    push = {n: c for n, c in zip(names, coef, strict=True) if n.startswith("grade")}
    said = lambda step: next((c for n, c in push.items() if n.endswith(f"= {step}")), 0.0)  # noqa: E731
    assert two - one == pytest.approx((said(3) - said(1)) / 2, rel=1e-9)
    assert say(p, run, ask([0]))[0] == one  # beyond the lowest: like the nearest, and no further


def test_the_place_in_the_whole_list_is_the_weight(project, tmp_path):
    p = project
    pl.concat([rows().filter(pl.col("grade").is_in([1, 4]))]).write_csv(tmp_path / "few.csv")
    p.add(tmp_path / "few.csv", "few")
    p.roles("few", id="id", y="target", left="ignore", kind="ignore")
    p.names("few", grade=STEPS)
    p.split("few", folds=3)
    run = p.train("linear")
    one, two, three, four = say(p, run, ask([1, 2, 3, 4]))
    assert two == pytest.approx(one * 2 / 3 + four / 3, rel=1e-12)
    assert three == pytest.approx(one / 3 + four * 2 / 3, rel=1e-12)


@pytest.mark.parametrize("model", MODELS)
@pytest.mark.parametrize("target", ["y", "left", "kind"])
def test_every_kind_of_model_answers_between_the_neighbours(of, model, target):
    needs(model)
    p = of(target)
    run = train(p, model)
    said = say(p, run, ask([0, 1, 2, 3, 4, 5, 6]))
    for away, low, high in ((2, 1, 3), (5, 4, 6)):
        ends = np.sort([said[low], said[high]], axis=0)
        assert (ends[0] - 1e-9 <= said[away]).all() and (said[away] <= ends[1] + 1e-9).all()
        if target == "left":
            odds = lambda q: np.log(q / (1 - q))  # noqa: E731
            assert odds(said[away]) == pytest.approx((odds(said[low]) + odds(said[high])) / 2, abs=1e-9)
        else:
            assert said[away] == pytest.approx((said[low] + said[high]) / 2, rel=1e-9)
    assert np.array_equal(said[0], said[1])
    alone = [say(p, run, ask([g]))[0] for g in range(7)]
    assert np.allclose(alone, said, rtol=1e-9, atol=1e-12)
    kept = {(one["code"], one["do"]) for one in run["expected"]["columns"] if one["column"] == "grade"}
    assert kept == {("0", "nearest"), ("2", "between"), ("5", "between")}
    assert any("3 of 7 categories have no training rows" in n for n in run["notes"])


def test_a_drawn_network_and_a_stack_mix_as_well(project):
    needs("custom_network")
    p = project
    drawn = p.train("custom_network", params={"rounds": 3})
    stack = (
        p.stack([train(p, "linear")["id"], train(p, "lightgbm")["id"]])
        if callable(getattr(p, "stack", None))
        else None
    )
    for run in filter(None, (drawn, stack)):
        one, two, three = say(p, run, ask([1, 2, 3]))
        assert two == pytest.approx((one + three) / 2, rel=1e-6)


def test_labels_without_an_order_count_as_the_average_or_as_the_chosen_one(project):
    p = project
    first = train(p, "linear")
    new = ask([3, 3, 3]).with_columns(site=pl.Series(["west", "never heard of", "north"]))
    said = say(p, first, new)
    assert said[0] == said[1] != said[2]
    assert [one["do"] for one in first["expected"]["columns"] if one["column"] == "site"] == ["average"]
    p.names(
        "y",
        site={
            "kind": "labels",
            "expected": {"west": {"do": "same", "like": "north", "why": "One team", "by": "Kim"}},
        },
    )
    second = train(p, "linear")
    west, _, north = say(p, second, new)
    assert west == north
    [one] = [one for one in second["expected"]["columns"] if one["column"] == "site"]
    assert one["words"] == "answered like north, as somebody chose" and (one["why"], one["by"]) == (
        "One team",
        "Kim",
    )
    assert say(p, first, new)[0] == said[0]  # another rule needs a new training


def test_what_somebody_chose_for_a_step_is_followed(project):
    p, steps = (
        project,
        {
            **STEPS,
            "expected": {"2": {"do": "average"}, "5": {"do": "refuse"}, "0": {"do": "same", "like": "6"}},
        },
    )
    p.names("y", grade=steps)
    run = train(p, "linear")
    said = say(p, run, ask([0, 6, 2, 1, 3]))
    assert said[0] == said[1] and not np.isclose(said[2], (said[3] + said[4]) / 2, rtol=1e-6)
    scorer = scoring.Scorer(p.store.path / "runs" / run["id"])
    with pytest.raises(PipelineError, match="expected but had no training rows") as told:
        scorer.records([{"id": 1, "grade": 5, "site": "south", "x": 0.1}])
    assert told.value.code == "expected_label"
    done = scorer.each_record([{"id": 1, "grade": g, "site": "south", "x": 0.1} for g in (5, 4)], strict=True)
    assert len(done.answers) == 1 and done.errors[0]["code"] == "expected_label"


def test_same_as_does_nothing_where_the_category_has_rows(project):
    p = project
    plain = train(p, "linear")
    p.names("y", grade={**STEPS, "expected": {"3": {"do": "same", "like": "6"}}})
    run = train(p, "linear")
    assert np.array_equal(say(p, run, ask([3])), say(p, plain, ask([3])))
    assert any("somebody said to answer like another" in n for n in run["notes"])


def test_a_rule_that_names_a_category_the_fold_lacks_falls_back():
    own = {"order": ["a", "b", "c"], "expected": {"b": {"do": "same", "like": "z"}}}
    assert core._expect(own, {"a", "c"})["b"] == {"do": "between", "like": {"a": 0.5, "c": 0.5}}
    assert core._expect({"expected": {"b": {"do": "same", "like": "z"}}}, {"a"})["b"] == {"do": "average"}
    assert core._expect({"order": ["a", "b"]}, {"a"}) == {}  # a run from before there was a rule


def test_up_to_four_such_columns_are_mixed_in_all_pairs():
    order = ["a", "b", "c"]
    state = [
        {
            "name": f"s{i}",
            "kind": "onehot",
            "expected": {"b": {"do": "between", "like": {"a": 0.5, "c": 0.5}}},
        }
        for i in range(5)
    ]
    frame = pl.DataFrame({s["name"]: ["b", "a"] for s in state})
    mixed = core.in_place_of(frame, state)
    assert mixed.frame.height == 16 and mixed.weight.sum() == pytest.approx(1) and mixed.rows.tolist() == [0]
    assert mixed.frame["s4"].unique().to_list() == ["a"] and set(mixed.frame["s3"]) == {"a", "c"} < set(order)


def test_place_as_one_number_counts_places_in_the_whole_list(project):
    p = project
    p.names("y", grade=STEPS)
    prep = {"columns": {"grade": {"steps": "place"}}}
    run = train(p, "linear", prep=prep)
    said = say(p, run, ask([1, 2, 3, 4, 6]))
    gaps = np.diff(said)
    assert gaps[0] == pytest.approx(gaps[1], rel=1e-9) and gaps[3] == pytest.approx(2 * gaps[2], rel=1e-9)


def test_a_range_reaches_from_the_lowest_to_the_highest_end(project):
    p = project
    run = train(p, "lightgbm", range=0.8)
    scorer = scoring.Scorer(p.store.path / "runs" / run["id"])
    out, _ = scorer.records(
        [{"id": i, "grade": g, "site": "south", "x": 0.3} for i, g in enumerate((1, 2, 3))]
    )
    low, high = core.range_columns(scorer.spec)
    one, two, three = out
    assert two[low] <= min(one[low], three[low]) + 1e-9 and two[high] >= max(one[high], three[high]) - 1e-9


def test_groups_take_the_nearest_step_and_unusual_rows_the_mix(project):
    p = project
    p.names("y", grade=STEPS)
    groups = p.find_groups("y", 3, features=["grade", "x", "site"])
    said = say(p, groups, ask([1, 2, 3]))
    assert np.array_equal(said[1], said[0])  # both are as near, so the lower one
    odd = p.find_unusual("y", features=["grade", "x", "site"])
    one, two, three = say(p, odd, ask([1, 2, 3]))
    assert two == pytest.approx((one + three) / 2, rel=1e-9)
    assert insight.explain_records(scoring.Scorer(p.store.path / "runs" / odd["id"]), ask([2]).to_dicts())[0]


def test_older_models_and_projects_without_a_list_stay_as_they_are(project):
    p = project
    p.names("y", grade=None, site=None)
    run = train(p, "linear")
    fitted = fitted_of(p, run)
    assert (
        "expected" not in run
        and fitted["format"] != core.LISTED
        and "expected" not in json.dumps(fitted["prep"])
    )
    p.names("y", grade={"kind": "steps", "order": ["1", "3", "4", "6"]})
    run = train(p, "linear")
    before = copy.deepcopy(fitted_of(p, run))
    assert "expected" not in run
    for state in before["prep"]:
        state.pop("expected", None)
    assert np.array_equal(core.predict_pipeline(before, ask([1, 3]))[0], say(p, run, ask([1, 3])))


# ---- the target


def test_a_listed_outcome_without_rows_is_said_before_and_after_training(of):
    p = of("kind")
    p.names("kind", kind={"kind": "labels", "names": {"a": "Alpha", "b": "Beta", "c": "Gamma", "d": "Delta"}})
    run = train(p, "linear")
    assert run["expected"]["target"] == [{"code": "d", "name": "Delta"}]
    [note] = [n for n in run["notes"] if "never predict" in n]
    assert "Delta" not in note and "1 of 4" in note
    p.register(run, "m")
    assert "Can never predict Delta" in p.model_card("m@1")["text"]


# ---- live models, explanations and exports


def test_a_live_model_mixes_says_so_and_counts_apart(project, monkeypatch):
    from fastapi.testclient import TestClient

    from lowcodeml.serve import create_app

    p, run = project, train(project, "linear")
    p.register(run, "m")
    card = p.model_card("m@1")["text"]
    assert "Mild is answered as between Low and Medium" in card and "without training rows" in card
    folder = p.store.path / "models" / "m" / "0001"
    app = create_app(folder, watch=True)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        sent = [{"id": i, "grade": 2, "site": "south", "x": 0.3} for i in range(25)]
        said = client.post("/v1/predict", json={"rows": sent}).json()
        assert said["predictions"][0]["y"] == pytest.approx(say(p, run, ask([2]))[0])
        assert any("25 rows with Mild" in w and "between Low and Medium" in w for w in said["warnings"])
        assert not any("never seen" in w for w in said["warnings"])
        assert client.get("/v1/schema").json()["expected"]["columns"]
        why = client.post("/v1/explain", json={"rows": sent[:1]}).json()
        assert why["explanations"][0]["total"] == pytest.approx(said["predictions"][0]["y"], rel=1e-6)
        told = {"outcomes": [{"id": i, "actual": 3.0} for i in range(21)]}
        assert client.post("/v1/outcomes", json=told).json()["matched"] == 21
        assert "lowcodeml_expected_values_total 25" in client.get("/metrics").text
    [one] = watch.live_use(p.store, "m@1")["expected_categories"]
    assert (one["name"], one["rows"], one["known"], one["again"]) == ("Mild", 25, 21, True)


def test_expected_rows_are_no_new_values_in_a_drift_check(project, tmp_path):
    p, run = project, train(project, "linear")
    p.register(run, "m")
    base = pl.concat([ask([g] * 60) for g in (1, 2, 3, 4)]).with_columns(
        id=pl.int_range(240), site=pl.lit("west")
    )
    base.write_csv(tmp_path / "new.csv")
    found = {c["column"]: c for c in p.drift("m@1", tmp_path / "new.csv", min_rows=100)["columns"]}
    assert found["site"]["expected_rows"] == 240 and "new_rows" not in found["site"]
    assert found["grade"]["expected_rows"] == 60


@pytest.mark.parametrize(
    "model, target",
    [("linear", "y"), ("linear", "left"), ("lightgbm", "kind"), ("svm", "y"), ("random_forest", "left")],
)
def test_the_reasons_of_a_mixed_answer(of, model, target):
    p = of(target)
    run = train(p, model)
    scorer = scoring.Scorer(p.store.path / "runs" / run["id"])
    asked = [{"id": g, "grade": g, "site": "south", "x": 0.3} for g in (1, 2, 3)]
    outcome = "b" if target == "kind" else None
    (one, two, three), notes = insight.explain_records(scorer, asked, outcome)
    parts = [{c["feature"]: c["contribution"] for c in e["contributions"]} for e in (one, two, three)]
    if model in ("linear", "svm"):
        middle = (parts[0]["grade"] + parts[2]["grade"]) / 2
        assert parts[1]["grade"] == pytest.approx(middle, abs=1e-6)
        assert two["total"] == pytest.approx((one["total"] + three["total"]) / 2, abs=1e-6)
    else:
        assert parts[1] == pytest.approx(parts[0]) and any("nearer category" in n for n in notes)
    assert any("between Low and Medium" in n for n in notes)


def test_trying_a_row_and_the_importance_of_columns_follow_the_rule(project):
    p, run = project, train(project, "linear")
    said = p.try_row(run, {"grade": 2, "site": "south", "x": 0.3})
    assert any("between Low and Medium" in n for n in said["notes"])
    assert p.partial_dependence(run, "grade")


def test_an_export_answers_the_same_and_needs_no_project(project, tmp_path):
    p, run = project, train(project, "linear")
    ask([0, 1, 2, 3, 5]).write_csv(tmp_path / "new.csv")
    p.add(tmp_path / "new.csv", "new")
    p.export(run, tmp_path / "out", score_table="new")
    done = subprocess.run(
        [sys.executable, "run.py"], cwd=tmp_path / "out", capture_output=True, text=True, encoding="utf-8"
    )
    assert done.returncode == 0, done.stderr + done.stdout
    assert "1 row with Mild" in done.stdout and "between Low and Medium" in done.stdout
    assert read_json(tmp_path / "out" / "category-names.json")["grade"] == NAMES


def test_rows_that_are_refused_go_into_their_own_file(project, tmp_path):
    p = project
    p.names("y", site={"kind": "labels", "expected": {"west": {"do": "refuse"}}})
    run = train(p, "linear")
    ask([1, 2]).with_columns(site=pl.Series(["west", "south"])).write_csv(tmp_path / "new.csv")
    done = p.predict(run, tmp_path / "new.csv", tmp_path / "out.csv", rejects=tmp_path / "no.csv")
    assert done["rows"] == 1 and "no training rows" in (tmp_path / "no.csv").read_text(encoding="utf-8")


def test_assistants_hear_no_name_with_the_note(project):
    p, run = project, train(project, "linear")
    scorer = scoring.Scorer(p.store.path / "runs" / run["id"])
    token = ACTOR.set("an assistant")
    try:
        _, notes = scorer.records([{"id": 1, "grade": 2, "site": "south", "x": 0.1}])
    finally:
        ACTOR.reset(token)
    [note] = [n for n in notes if n.startswith("grade")]
    assert not any(name in note for name in NAMES.values()) and "expected" in note


# ---- try it on a known step


def test_the_rule_is_tried_on_steps_that_are_known(project, of):
    p, run = project, train(project, "linear")
    before = p.store.manifest()
    found = not_in_data.try_known(p.store, run["id"], "grade")
    assert [one["name"] for one in found["steps"]] == ["Low", "Medium", "High", "Critical"]
    middle = found["steps"][1]
    assert (
        middle["better"] == "rule"
        and middle["rule"] < middle["average"]
        and middle["like"] == ["Low", "High"]
    )
    assert "closer than the average effect" in found["words"] and p.store.manifest() == before
    with pytest.raises(PipelineError, match="no rule for steps"):
        not_in_data.try_known(p.store, run["id"], "site")
    p = of("kind")
    assert len(not_in_data.try_known(p.store, train(p, "lightgbm")["id"], "grade")["steps"]) == 4
