"""Made-up rows for a rare outcome: only for learning, only from the training part of a fold, with honest chances."""

import json

import numpy as np
import polars as pl
import pytest
from test_trust import BOOSTED, project

from lowcodeml import cli, networks, portable_network, training
from lowcodeml import portable as core
from lowcodeml.portable import PipelineError


def table(rows=10_000, seed=0, start=-4.2):
    rng = np.random.default_rng(seed)
    x = rng.normal(size=(rows, 3))
    kind = rng.choice(["a", "b", "c"], rows, p=[0.6, 0.3, 0.1])
    raw = start + 1.1 * x[:, 0] + 0.7 * x[:, 1] + 0.8 * (kind == "c")
    frame = pl.DataFrame({f"x{i}": x[:, i] for i in range(3)}).with_columns(
        kind=pl.Series(kind),
        visits=pl.Series(rng.poisson(3, rows)),
        flag=pl.Series(rng.integers(0, 2, rows)),
        y=np.where(rng.random(rows) < 1 / (1 + np.exp(-raw)), "yes", "no"),
    )
    blank = pl.Series(rng.random(rows) < 0.1)
    return frame.with_columns(x2=pl.when(blank).then(None).otherwise(pl.col("x2")))


# One table of 300 rare rows moves the slope by 0.1 or more; over ten tables it was 1.0 to 1.2 for every kind.
NEW = table(40_000, 102)
REAL = (NEW["y"] == "yes").to_numpy().astype(float)


@pytest.fixture(scope="module")
def rare(tmp_path_factory):
    return project(tmp_path_factory.mktemp("rare"), table(seed=3))


def fitted_of(p, run):
    return json.loads((p.store.path / "runs" / run["id"] / "model.json").read_text())


def log_loss(chance):
    return -np.mean(REAL * np.log(chance) + (1 - REAL) * np.log(1 - chance))


def slope(chance):
    """How the log-odds must be stretched to fit: 1 when the chances are neither too bold nor too shy."""
    from sklearn.linear_model import LogisticRegression

    raw = np.log(chance / (1 - chance))[:, None]
    return LogisticRegression(C=np.inf).fit(raw, REAL).coef_[0, 0]


KINDS = ["logistic", *BOOSTED, "random_forest", "svm", "neural_network"]


@pytest.mark.parametrize("model", KINDS)
def test_chances_are_real_shares_again(rare, model):
    params = {"kernel": "linear"} if model == "svm" else {}
    run, plain = (rare.train(model, params=params, smote=how) for how in (True, None))
    chance, without = (
        np.clip(core.predict_pipeline(fitted_of(rare, r), NEW)[0], 1e-6, 1 - 1e-6) for r in (run, plain)
    )
    assert chance.mean() == pytest.approx(REAL.mean(), abs=0.005)
    assert 0.8 < slope(chance) < 1.25
    assert log_loss(chance) < 1.08 * log_loss(without)
    counts = run["made_up"]["folds"][0]
    assert counts["real"][1] + counts["made_up"][1] == counts["real"][0] and counts["made_up"][0] == 0
    assert any("Validation and test: real rows only" in n for n in run["notes"])
    assert run["threshold_rule"] == "weights" and 0 < run["spec"]["threshold"] < 0.1


@pytest.mark.parametrize("how", [{"smote": True}, {"params": {"class_weight": "balanced"}}])
def test_several_networks_in_one_drawing_give_real_shares_too(rare, how):
    if missing := portable_network.installed():
        pytest.skip(missing)
    graph = networks.template("simple")
    next(n for n in graph["nodes"] if n["kind"] == "output").setdefault("settings", {})["members"] = 4
    networks.save_network(rare.store, "four", graph)
    params = {"network": "four", "max_epochs": 15, **how.get("params", {})}
    run = rare.train("custom_network", params=params, smote=how.get("smote"))
    chance = np.clip(core.predict_pipeline(fitted_of(rare, run), NEW)[0], 1e-6, 1 - 1e-6)
    assert chance.mean() == pytest.approx(REAL.mean(), abs=0.005)
    assert 0.8 < slope(chance) < 1.25


def spec_of(**more):
    params = core.check_model("lightgbm", "classification", {})
    names = ["x0", "x1", "x2", "kind", "visits", "flag"]
    return {
        **{"task": "classification", "target": "y", "classes": ["no", "yes"], "labels": None, "seed": 0},
        **{"features": names, "model": "lightgbm", "params": params, "threads": 1},
        **{"smote": {"neighbours": 5, "share": 1.0}, "prep": core.check_prep({}, names)},
        **more,
    }


def made_from(frame, mask, groups=None, **more):
    spec = spec_of(**more)
    y = core.real_values(frame, spec, mask)
    state = core.fit_prep(frame, spec["features"], spec["prep"], spec["model"], mask, y)
    x = core.training_matrix(frame, state, mask, y)
    names = core.prep_names(state)
    x2, y2, _, made = core._with_made_up_rows(frame, spec, mask, state, x, y, None, 2, groups)
    return names, x, x2, y2, made


def test_rows_come_from_the_training_part_alone():
    frame = table(3000)
    mask = np.arange(3000) % 5 != 0
    _, x, x2, y2, made = made_from(frame, mask)
    assert np.array_equal(x2[: len(x)], x, equal_nan=True)
    assert (y2[len(x) :] == 1).all() and (y2 == 1).sum() == (y2 == 0).sum()
    assert (y2[made.parents] == 1).all() and (made.parents[:, 0] != made.parents[:, 1]).all()
    # Another value in a row that is left out changes no made-up row, and the same seed gives the same rows.
    other = frame.with_columns(x0=pl.when(pl.Series(mask)).then(pl.col("x0")).otherwise(50.0))
    np.testing.assert_array_equal(made_from(other, mask)[2], x2)
    assert not np.array_equal(made_from(frame, mask, seed=1)[2], x2)


def test_a_made_up_row_lies_between_its_two_rows():
    frame = table(3000)
    names, x, x2, _, made = made_from(frame, None)
    new, first, second = x2[len(x) :], x[made.parents[:, 0]], x[made.parents[:, 1]]
    for name in ("x0", "x1", "visits"):
        j = names.index(name)
        low, high = np.minimum(first[:, j], second[:, j]), np.maximum(first[:, j], second[:, j])
        assert (new[:, j] >= low - 1e-6).all() and (new[:, j] <= high + 1e-6).all()
    visits, flag, x2_at = (names.index(n) for n in ("visits", "flag", "x2"))
    assert (new[:, visits] == np.round(new[:, visits])).all()
    assert set(np.unique(new[:, flag])) <= {0, 1}
    np.testing.assert_array_equal(np.isnan(new[:, x2_at]), np.isnan(first[:, x2_at]))


def test_the_average_target_of_a_label_is_that_of_the_first_row():
    frame = table(3000).with_columns(
        kind=pl.Series(np.random.default_rng(0).integers(0, 300, 3000)).cast(pl.String)
    )
    prep = core.check_prep({"categories": "target"}, spec_of()["features"])
    names, x, x2, _, made = made_from(frame, None, prep=prep)
    j = next(i for i, n in enumerate(names) if n.startswith("kind"))
    np.testing.assert_array_equal(x2[len(x) :, j], x[made.parents[:, 0], j])


def test_neighbours_belong_to_other_people():
    frame = table(3000).with_columns(who=pl.Series(np.arange(3000) // 12))
    *_, made = made_from(frame, None, groups=frame["who"])
    who = frame["who"].to_numpy()[made.parents]
    assert (who[:, 0] != who[:, 1]).all()


def test_the_unit_of_a_column_does_not_decide_who_is_near():
    frame = table(3000)
    prep = core.check_prep({"scale": "off"}, spec_of()["features"])
    same = [
        made_from(f, None, prep=prep)[4].parents for f in (frame, frame.with_columns(pl.col("x2") * 1000))
    ]
    np.testing.assert_array_equal(*same)


def test_inner_checks_use_real_rows_and_no_child_of_them():
    made = made_from(table(3000), None)[4]
    check = np.arange(made.n) % 5 == 0
    learn, within = made.take(~check)
    born = learn[learn >= made.n] - made.n
    assert not check[learn[learn < made.n]].any() and not check[made.parents[born]].any()
    ratio = (made.codes[learn] == 1).sum() / (made.codes[learn] == 0).sum()
    assert ratio == pytest.approx(1, abs=0.01)
    again, _ = within.take(np.arange(within.n) % 5 != 1)
    assert again.max() < len(learn)
    assert all((c < made.n).all() for _, c in made.split([(~check, check)]))


@pytest.mark.parametrize(
    ("model", "options", "words"),
    [
        ("lightgbm", {"params": {"class_weight": "balanced"}}, "not both"),
        ("lightgbm", {"grid": {"class_weight": ["none", "balanced"]}}, "not both"),
        ("stack", {}, "stack"),
        ("baseline", {}, "average"),
        ("lightgbm", {"smote": {"neighbours": 0}}, "1 to 50"),
        ("lightgbm", {"smote": {"share": 2}}, "at most 1"),
        ("lightgbm", {"smote": {"copies": 2}}, "smote must be"),
    ],
)
def test_what_does_not_fit_is_refused(rare, model, options, words):
    with pytest.raises(PipelineError, match=words):
        rare.train(model, **{"smote": True, **options})


def test_too_few_rows_of_the_outcome_are_named(tmp_path):
    p = project(tmp_path, table(600, start=-6.5))
    with pytest.raises(PipelineError, match="at least 6 training rows"):
        p.train("lightgbm", smote=True)


def test_weights_stand_beside_on_the_same_folds(rare):
    run = rare.train("logistic", smote=True, beside=["weights"])
    other = training.get_model_run(rare.store, run["beside"][0]["run"])
    assert run["beside"][0]["as"] == "weights" and other["split"] == run["split"]
    assert other["spec"]["params"]["class_weight"] == "balanced" and "smote" not in other["spec"]
    assert rare.train("logistic", smote=True, beside=["weights"])["beside"] == run["beside"]


def test_from_the_command_line(rare, capsys):
    where = ["--project", str(rare.store.path), "--json"]
    assert cli.main(["train", "logistic", "--smote", "50%", "--neighbours", "3", *where]) == 0
    run = json.loads(capsys.readouterr().out)
    assert run["spec"]["smote"] == {"neighbours": 3, "share": 0.5}
    counts = run["made_up"]["final"]
    assert counts["real"][1] + counts["made_up"][1] == counts["real"][0] // 2


def test_several_outcomes(tmp_path):
    frame = table(6000, start=-3)
    frame = frame.with_columns(y=pl.when(pl.col("x1") > 1.3).then(pl.lit("other")).otherwise(pl.col("y")))
    p = project(tmp_path, frame)
    run = p.train("lightgbm", smote=True, calibrate="yes")
    chance = core.predict_pipeline(fitted_of(p, run), frame)[0]
    share = [(frame["y"] == c).mean() for c in run["spec"]["classes"]]
    np.testing.assert_allclose(chance.mean(axis=0), share, atol=0.02)


def test_a_whole_number_may_come_with_a_decimal_point():
    """Some assistants send every number so."""
    assert core.check_smote({"neighbours": 5.0, "share": 1}) == {"neighbours": 5, "share": 1.0}
    with pytest.raises(PipelineError, match="whole number"):
        core.check_smote({"neighbours": 5.5})
