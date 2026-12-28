"""Preparation: what each part learns, that it cannot leak, and that every later stage understands it."""

import json
import subprocess
import sys

import numpy as np
import polars as pl
import pytest
from scipy import stats
from sklearn.decomposition import PCA
from sklearn.feature_extraction.text import TfidfVectorizer
from test_multiclass import medals, start

import lowcodeml as lc
from lowcodeml import portable as core
from lowcodeml import store_files
from lowcodeml.answers import _Part
from lowcodeml.cli import main
from lowcodeml.scoring import Scorer

EVERYTHING = {**core.AUTO_PREP, "categories": "target", "pca": 0.9, "columns": {"income": {"bins": 4}}}


def shop(rows: int = 600, seed: int = 0) -> pl.DataFrame:
    """Spending depends on a product of two numbers, a shop with many labels and a word in the note."""
    rng = np.random.default_rng(seed)
    age, visits = rng.normal(45, 12, rows).round(1), rng.integers(0, 30, rows)
    income = rng.lognormal(3, 1, rows).round(2)
    place = rng.integers(0, 40, rows)
    late = rng.random(rows) < 0.3
    words = np.array(
        ["parcel arrived at the door", "customer asked for a refund", "nothing special to report"]
    )
    note = [
        f"{words[i]} today, order {rng.integers(1000)}{' very late' if x else ''}"
        for i, x in zip(rng.integers(0, 3, rows), late, strict=True)
    ]
    effect = np.random.default_rng(1).normal(size=40)[place]
    signal = (age - 45) / 12 * (visits - 15) / 9 + effect + np.log(income) - 3 - 1.5 * late
    return pl.DataFrame(
        {
            "age": pl.Series(age).set(pl.Series(rng.random(rows) < 0.1), None),
            "visits": visits,
            "income": income,
            "income_eur": income * 0.9,
            "luck": rng.normal(size=rows),
            "shop": [f"s{p}" for p in place],
            "note": note,
            "same": ["x"] * rows,
            "buys": np.where(signal + rng.logistic(size=rows) * 0.5 > 0, "yes", "no"),
        }
    )  # fmt: skip


@pytest.fixture
def store(tmp_path):
    shop().write_csv(tmp_path / "shop.csv")
    p = lc.create(tmp_path / "demo", task="classification")
    p.add(tmp_path / "shop.csv")
    p.types("shop", shop="category", note="text", same="category")
    p.roles("shop", buys="target", note="feature")
    p.split("shop")
    return p


def fit(df, features, prep, y=None, model="ridge", **options):
    return core.fit_prep(
        df, features, prep, model, None, None if y is None else np.asarray(y, float), **options
    )


# ---- each part


def test_limits_pull_extreme_numbers_in():
    df = pl.DataFrame({"a": [float(v) for v in [*range(1, 100), 5000]]})
    [s] = fit(df, ["a"], {"outliers": "iqr", "scale": False})
    first, third = np.quantile(df["a"], [0.25, 0.75])
    reach = 1.5 * (third - first)
    assert s["clip"] == [first - reach, third + reach]  # new rows can lie below, although no training row did
    x, _ = core.apply_prep(pl.DataFrame({"a": [-1e9, 50.0, 1e9]}), [s])
    assert x[:, 0].tolist() == [s["clip"][0], 50.0, s["clip"][1]]
    mostly_zero = pl.DataFrame({"a": [0.0] * 90 + [*range(10)]})
    assert fit(mostly_zero, ["a"], {"outliers": "iqr"})[0]["clip"] == [
        0.0,
        9.0,
    ]  # or it would erase the column


def test_the_curve_is_yeo_johnson_and_only_for_skewed_columns():
    rng = np.random.default_rng(0)
    df = pl.DataFrame({"tail": rng.lognormal(size=500), "even": rng.normal(size=500)})
    tail, even = fit(df, ["tail", "even"], {"transform": "auto"})
    assert even["power"] is None
    power, v = tail["power"], np.linspace(-3, 9, 50)
    expected = stats.yeojohnson((v - power["shift"]) / power["unit"], power["lambda"])
    np.testing.assert_allclose(core._bend(v, power), expected, rtol=1e-12)
    x, _ = core.apply_prep(df, [tail])
    assert abs(core.skewness(x[:, 0])) < 0.2 < 1 < core.skewness(df["tail"].to_numpy())
    np.testing.assert_allclose([x.mean(), x.std()], [0, 1], atol=1e-12)


@pytest.mark.parametrize("model, expected", [("ridge", 4), ("linear", 3), ("lightgbm", 1)])
def test_bins(model, expected):
    df = pl.DataFrame({"a": [*range(90), *[None] * 10]})
    [s] = fit(df, ["a"], {"bins": 3}, model=model)
    names = core.prep_names([s])
    assert len(names) == expected
    x, _ = core.apply_prep(pl.DataFrame({"a": [-5, 45, 500, None]}), [s])
    if model == "ridge":
        assert names[0].startswith("a = below") and names[-1] == "a = (missing)"
        assert x.tolist() == np.eye(4).tolist()
    if model == "lightgbm":
        assert x[:, 0].tolist() == [1, 2, 3, 0]


def test_target_averages_by_hand():
    df = pl.DataFrame({"c": ["a"] * 30 + ["b"] * 10 + ["once"]})
    y = [1] * 15 + [0] * 15 + [1] * 10 + [0]
    [s] = fit(df, ["c"], {"categories": "target", "scale": False}, y)
    overall = 25 / 41
    x, unseen = core.apply_prep(pl.DataFrame({"c": ["a", "b", "new", None]}), [s])
    single = (0 + 10 * overall) / 11  # a label seen once tells what rare labels are like
    np.testing.assert_allclose(x[:, 0], [(15 + 10 * overall) / 40, (10 + 10 * overall) / 20, single, overall])
    assert unseen == {"c": 1}  # it gets that answer, and is counted all the same
    assert core.prep_names([s]) == ["c (average)"]


def test_words_are_tf_idf():
    texts = [
        "red car red",
        "blue car",
        "red house",
        "green house car",
        "old tree",
        "old tree red",
        None,
        "sky",
    ]
    df = pl.DataFrame({"t": texts})
    [s] = fit(df, ["t"], {"text": "words"})
    assert s["words"] == ["car", "red", "house", "old", "tree"]
    present = [t for t in texts if t]
    expected = TfidfVectorizer(vocabulary=s["words"], sublinear_tf=True).fit(present).transform(present)
    x, _ = core.apply_prep(df, [s])
    np.testing.assert_allclose(np.delete(x, 6, axis=0), expected.toarray())
    assert not x[6].any()


def test_components_are_principal_components():
    rng = np.random.default_rng(0)
    base = rng.normal(size=(300, 2))
    data = base @ rng.normal(size=(2, 4)) + 0.1 * rng.normal(size=(300, 4))
    df = pl.DataFrame({f"c{i}": data[:, i] for i in range(4)})
    state = fit(df, df.columns, {"pca": 0.95})
    x, _ = core.apply_prep(df, state)
    z = (data - data.mean(axis=0)) / data.std(axis=0)
    known = PCA(2).fit(z)
    assert core.prep_names(state) == ["component 1", "component 2"]
    np.testing.assert_allclose(np.abs(x), np.abs(known.transform(z)), atol=1e-8)
    shares = [s["share"] for s in state if s["kind"] == "component"]
    np.testing.assert_allclose(shares, known.explained_variance_ratio_)


@pytest.mark.parametrize("model", ["ridge", "lightgbm"])
def test_automatic_finds_the_product_and_drops_noise(model):
    rng = np.random.default_rng(3)
    df = pl.DataFrame({name: rng.normal(size=2000) for name in ("a", "b", "c", "noise")})
    df = df.with_columns((pl.col("c") * 3 + 1).alias("copy"), pl.lit(7).alias("same"))
    y = df["a"] * df["b"] + df["c"] + rng.normal(size=2000) * 0.5
    state = {s["name"]: s for s in fit(df, df.columns, core.AUTO_PREP, y, model=model)}
    assert "a × b" in state
    assert {n for n, s in state.items() if s["kind"] == "dropped"} == {"noise", "copy", "same"}
    assert "same as c" in state["copy"]["why"]
    kept = fit(df, df.columns, {"select": 1}, y, model=model)
    assert [s["name"] for s in kept if s["kind"] != "dropped"] == ["c"]


@pytest.mark.parametrize(
    "prep, words",
    [
        ({"bin": 3}, "Unknown preparation setting: bin"),
        ({"bins": 1}, "bins must be 0, or 2 to 20"),
        ({"pca": 1.5}, "pca must be"),
        ({"select": "some"}, "select must be"),
        ({"scale": "yes"}, "standard, robust, minmax, off"),
        ({"columns": {"nope": {}}}, "not an input"),
        ({"columns": {"age": {"pca": 2}}}, "for 'age'"),
        ("best", '"auto"'),
    ],
)
def test_wrong_settings_are_refused_in_words(store, prep, words):
    with pytest.raises(core.PipelineError, match=words):
        store.train("logistic", prep=prep)


def test_a_model_from_before_these_settings_still_predicts():
    old = {"name": "a", "kind": "number", "fill": 2.0, "flag": True, "center": 1.0, "spread": 2.0}
    x, _ = core.apply_prep(pl.DataFrame({"a": [5.0, None]}), [old])
    assert x.tolist() == [[2.0, 0.0], [0.5, 1.0]]


# ---- no leaks


def test_a_row_never_sees_its_own_answer():
    """Labels that say nothing: their plain averages follow the target, the ones for training must not."""
    rng = np.random.default_rng(0)
    df = pl.DataFrame({"c": rng.integers(0, 300, 1500).astype(str)})
    y = rng.normal(size=1500)
    state = fit(df, ["c"], {"categories": "target"}, y)
    plain, honest = core.apply_prep(df, state)[0], core.training_matrix(df, state, None, y)
    assert np.corrcoef(plain[:, 0], y)[0, 1] > 0.3
    assert abs(np.corrcoef(honest[:, 0], y)[0, 1]) < 0.1


def test_rows_of_one_group_do_not_tell_on_each_other():
    """Each group has one answer and one label, so any row of the group would give the answer away."""
    rng = np.random.default_rng(0)
    group = np.repeat(np.arange(200), 10)
    y = rng.normal(size=200)[group]
    df = pl.DataFrame({"c": group.astype(str)})
    state = fit(df, ["c"], {"categories": "target"}, y)
    alone = core.training_matrix(df, state, None, y)
    together = core.training_matrix(df, state, None, y, groups=df["c"])
    assert np.corrcoef(alone[:, 0], y)[0, 1] > 0.9
    assert abs(np.corrcoef(together[:, 0], y)[0, 1]) < 0.2


@pytest.mark.parametrize("model", ["logistic", "lightgbm"])
def test_validation_rows_change_nothing_that_is_learned(store, model):
    spec = store.train(model, prep=EVERYTHING)["spec"]
    split = store.store.manifest()["active_split"]["id"]
    df = store_files.read(store.store.path / "splits" / split / "dev")
    train, valid = core.fold_masks(df[core.FOLD].to_numpy(), spec["split"])[0]
    outside = pl.Series(valid)
    ruined = df.with_columns(
        *(pl.when(outside).then(10**6).otherwise(c).alias(c) for c in ("age", "visits", "income", "luck")),
        *(pl.when(outside).then(pl.lit("late")).otherwise(c).alias(c) for c in ("shop", "note", "same")),
        pl.when(outside).then(False).otherwise("buys").alias("buys"),
    )
    assert core.fit_pipeline(ruined, spec, train) == core.fit_pipeline(df, spec, train)


# ---- the stages before and after


@pytest.mark.parametrize("model", ["logistic", "lightgbm"])
def test_a_row_gets_the_same_answer_alone_or_in_a_batch(model):
    df = shop()
    spec = {
        "features": df.columns[:-1], "prep": EVERYTHING, "model": model, "task": "classification", "target": "buys",
        "classes": ["no", "yes"], "params": core.MODELS[model]["params"], "seed": 0, "threads": 2,
    }  # fmt: skip
    fitted = json.loads(json.dumps(core.fit_pipeline(df, spec)))
    kinds = {s["kind"] for s in fitted["prep"]}
    assert {"number", "bins", "target", "words", "component", "product", "dropped"} <= kinds
    batch, _ = core.predict_pipeline(fitted, df)
    assert [core.predict_pipeline(fitted, df[i])[0][0] for i in range(0, 600, 40)] == batch[::40].tolist()


def test_automatic_is_better_here_and_says_what_it_did(store):
    basic, auto = store.train("logistic"), store.train("logistic", prep="auto")
    assert auto["summary"]["log_loss"]["mean"] < basic["summary"]["log_loss"]["mean"] - 0.02
    did = {c["column"]: c for c in auto["preparation"]["columns"]}
    assert did["income"]["kept"] and not did["income_eur"]["kept"] and not did["same"]["kept"]
    assert did["income"]["folds"] == 5
    assert [n["column"] for n in auto["preparation"]["numbers"]] == ["income"]
    assert auto["preparation"]["labels"][0]["column"] == "shop"
    assert "late" in {w["word"] for w in auto["preparation"]["words"][0]["words"]}
    assert "age × visits" in {p["name"] for p in auto["preparation"]["products"]}
    seen = store.preview_prep("logistic")
    assert [c["did"] for c in seen["columns"]] == [c["did"] for c in auto["preparation"]["columns"]]


@pytest.mark.parametrize("model", ["logistic", "lightgbm"])
def test_explanations_name_input_columns_and_add_up(store, model):
    run = store.train(model, prep=EVERYTHING)
    why = store.explain_row(run, row=store.out_of_fold(run)["__row"][0] + 1)
    assert {c["feature"] for c in why["contributions"]} == set(run["spec"]["features"])
    assert why["start"] + sum(c["contribution"] for c in why["contributions"]) == pytest.approx(why["total"])
    dropped = {c["column"] for c in run["preparation"]["columns"] if not c["kept"]}
    assert dropped and all(c["contribution"] == 0 for c in why["contributions"] if c["feature"] in dropped)


def test_registered_and_exported_models_repeat_it(store, tmp_path):
    run = store.train("logistic", prep=EVERYTHING)
    store.register(run, "shop")
    shop(50, seed=5).drop("buys").write_csv(tmp_path / "new.csv")
    store.add(tmp_path / "new.csv", "new")
    store.predict(run, "new", tmp_path / "out.csv", output="both")
    assert pl.read_csv(tmp_path / "out.csv").height == 50
    out = store.export(run, tmp_path / "export", score_table="new")["path"]
    assert "lightgbm==" in (tmp_path / "export" / "pyproject.toml").read_text()  # it ranks the columns
    done = subprocess.run([sys.executable, "run.py"], cwd=out, capture_output=True, text=True)
    assert done.returncode == 0, done.stdout + done.stderr


def test_three_classes_and_a_logged_number(tmp_path):
    games = start(tmp_path, medals())
    games.split("medals")
    run = games.train("logistic", prep={**core.AUTO_PREP, "categories": "target"})
    labels = run["preparation"]["labels"]
    assert labels and len(labels[0]["outcomes"]) == 3
    assert sum(labels[0]["labels"][0]["averages"]) == pytest.approx(1)

    df = shop().drop("buys", "note")
    df.write_csv(tmp_path / "s.csv")
    sales = lc.create(tmp_path / "sales", task="regression")
    sales.add(tmp_path / "s.csv", "s")
    sales.roles("s", income="target", income_eur="ignore")
    sales.split("s")
    run = sales.train("ridge", prep={"categories": "target", "bins": 4}, log_target=True)
    average = run["preparation"]["labels"][0]["labels"][0]["averages"][0]
    assert df["income"].min() < average < df["income"].max()  # in units of the target, not of the logarithm


def test_from_the_command_line(store, capsys, monkeypatch):
    monkeypatch.chdir(store.store.path)
    assert main(["prepare", "logistic", "--auto-prep", "--prep", "income:bins=4"]) == 0
    out = capsys.readouterr().out
    assert "put in 4 groups" in out and "every value is the same" in out
    assert main(["train", "logistic", "--prep", "income:transform=power", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["spec"]["prep"]["columns"] == {
        "income": {"transform": "power"}
    }


def test_groups_and_unusual_rows_take_the_settings_that_need_no_target(store):
    settings = {"outliers": "far", "transform": "auto", "columns": {"visits": {"bins": 4}}}
    found = store.find_unusual("shop", prep=settings, features=["age", "income", "visits"])
    assert found["spec"]["prep"]["columns"] == {"visits": {"bins": 4}}
    for wrong in ({"pca": 2}, {"select": "auto"}, {"columns": {"shop": {"categories": "target"}}}):
        with pytest.raises(core.PipelineError, match="only works when a model learns a target"):
            store.find_groups("shop", prep=wrong)


def people(rows=2000):
    """Weight follows height and sex, cost has a long tail, and nothing says anything about luck."""
    rng = np.random.default_rng(3)
    sex = rng.choice(["F", "M"], rows)
    height = 168 + 12 * (sex == "M") + rng.normal(0, 7, rows)
    full = pl.DataFrame(
        {
            "sex": sex,
            "height": height,
            "weight": 0.9 * (height - 100) + rng.normal(0, 4, rows),
            "cost": rng.lognormal(1, 1.2, rows),
            "luck": rng.normal(size=rows),
            "smokes": rng.random(rows) < 0.3,
            "scan": rng.normal(size=rows),
        }
    )
    share = {"sex": 0.05, "weight": 0.25, "cost": 0.2, "luck": 0.2, "smokes": 0.2, "scan": 0.8}
    holes = [pl.when(pl.Series(rng.random(rows) >= s)).then(pl.col(c)).alias(c) for c, s in share.items()]
    return full, full.with_columns(holes)


def test_each_column_gets_the_way_of_filling_that_suits_it():
    full, df = people()
    wanted = dict.fromkeys(["weight", "cost", "luck", "smokes", "scan"], "auto")
    plans = core.plan_fills(df, df.columns, wanted, tree=False)
    assert {c: p["how"] for c, p in plans.items()} == {
        "weight": "estimate",
        "cost": "median",
        "luck": "mean",
        "smokes": "common",
        "scan": "median",
    }
    assert plans["scan"]["why"] == "mostly blank"
    assert {s["name"] for s in plans["weight"]["estimate"]["from"]} == {"height", "sex"}
    # The error that is told is the error on the values that were really missing.
    state = core.fit_prep(df, df.columns, {"numeric_missing": "auto"}, "ridge")
    weight = next(s for s in state if s["name"] == "weight")
    filled = core._numbers(df["weight"], weight, df.__getitem__)
    blank = df["weight"].is_null().to_numpy()
    wrong = np.sqrt(np.mean((filled - full["weight"].to_numpy())[blank] ** 2))
    assert wrong == pytest.approx(plans["weight"]["miss"]["estimate"], rel=0.15)
    assert wrong < 0.6 * plans["weight"]["miss"]["mean"]
    assert all(p["how"] == "keep" for p in core.plan_fills(df, df.columns, wanted, tree=True).values())


@pytest.mark.parametrize(
    "prep",
    [
        {"numeric_missing": "auto", "label_missing": "common"},
        {"numeric_missing": "estimate", "interactions": 3, "pca": 2, "scale": False},
    ],
)
def test_estimated_values_are_the_same_alone_and_from_training_rows_only(prep):
    _, df = people(600)
    y = df["height"].to_numpy()
    mask = np.arange(600) < 400
    state = core.fit_prep(df, df.columns, prep, "ridge", mask, y[mask])
    changed = df.with_columns(pl.when(pl.Series(mask)).then("weight").otherwise(9999.0).alias("weight"))
    assert core.fit_prep(changed, df.columns, prep, "ridge", mask, y[mask]) == state
    x, _ = core.apply_prep(df, state)
    assert np.isfinite(x).all()
    assert np.array_equal(np.vstack([core.apply_prep(df[i], state)[0] for i in range(50)]), x[:50])
    assert np.array_equal(core.apply_prep(df, state, mask)[0], x[mask])
    if "label_missing" in prep:
        assert not any("sex = (missing)" in n for n in core.prep_names(state))


def test_an_estimate_follows_when_its_source_changes():
    _, df = people(600)
    y = df["height"].to_numpy()
    for extra in ({}, {"interactions": 3, "pca": 2}):
        prep = core.fit_prep(df, df.columns, {"numeric_missing": "estimate", **extra}, "ridge", None, y)
        x, _ = core.apply_prep(df, prep)
        part = _Part.__new__(_Part)
        part.prep, part.x, part.places = prep, x, core.matrix_columns(prep)
        part.used = np.ones(x.shape[1], dtype=bool)
        other = df.select(pl.col("height") + 10)
        places, entries, others, apart = part.touched({"height"})
        assert not apart  # estimated values change with all others, so they are prepared together
        table = other.with_columns(df[c] for c in others)
        again = x.copy()
        again[:, places] = core.apply_prep(table, entries)[0]
        assert np.array_equal(again, core.apply_prep(df.with_columns(other["height"]), prep)[0])


# ---- how numbers are scaled


def uneven(rows=400, seed=0):
    """Blanks, one constant column, one where more than half is the same, and a long tail."""
    rng = np.random.default_rng(seed)
    a = np.where(rng.random(rows) < 0.1, np.nan, rng.normal(50, 9, rows))
    tail = np.exp(rng.normal(0, 1, rows))
    return pl.DataFrame(
        {"a": pl.Series(a).fill_nan(None), "same": 3.0, "mostly": np.where(rng.random(rows) < 0.8, 1.0, tail), "tail": tail}
    )  # fmt: skip


@pytest.mark.parametrize("how", ["standard", "robust", "minmax", "off"])
def test_scaling_agrees_with_scikit_learn(how):
    from sklearn.preprocessing import MinMaxScaler, RobustScaler, StandardScaler

    df = uneven()
    state = fit(df, df.columns, {"scale": how, "missing_flag": False}, model="svm")
    x, _ = core.apply_prep(df, state)
    filled = df.with_columns(pl.col("a").fill_null(pl.col("a").median())).to_numpy()
    theirs = {"standard": StandardScaler, "robust": RobustScaler, "minmax": MinMaxScaler}
    wanted = filled if how == "off" else theirs[how]().fit_transform(filled)
    if how == "robust":  # their quartiles are equal here, so scikit-learn leaves the size as it is
        assert np.ptp(np.quantile(filled[:, 2], [0.25, 0.75])) == 0
        wanted[:, 2] /= filled[:, 2].std()
    assert x == pytest.approx(wanted, abs=1e-9)


def test_true_and_false_mean_what_they_did():
    df = uneven()
    for old, new in ((True, "standard"), (False, "off")):
        assert core.check_prep({"scale": old})["scale"] == new
        assert fit(df, df.columns, {"scale": old}) == fit(df, df.columns, {"scale": new})
        # Old runs hold the words themselves, and an exported script gives them to the engine as they are.
        kept = {**core.DEFAULT_PREP, "scale": old}
        assert core.fit_prep(df, df.columns, kept, "ridge") == fit(df, df.columns, {"scale": new})


def test_one_column_can_be_scaled_in_another_way():
    df = uneven()
    prep = {"scale": "minmax", "columns": {"tail": {"scale": "robust"}, "a": {"scale": False}}}
    by_name = {s["name"]: s for s in fit(df, df.columns, prep)}
    assert by_name["mostly"]["scale"] == "minmax" and by_name["tail"]["scale"] == "robust"
    assert (by_name["a"]["center"], by_name["a"]["spread"]) == (0.0, 1.0)


def test_a_value_that_decides_the_scale_is_named(tmp_path):
    rng = np.random.default_rng(0)
    amount = np.append(rng.normal(10, 2, 299), 5000.0)
    df = pl.DataFrame({"amount": amount, "calm": rng.normal(size=300), "y": rng.normal(size=300)})
    df.write_csv(tmp_path / "t.csv")
    p = lc.create(tmp_path / "p", task="regression")
    p.add(tmp_path / "t.csv")
    p.roles("t", y="target")
    p.split("t", folds=2, test_size=0)
    run = p.train("ridge", prep={"scale": "minmax"})
    said = " ".join(run["notes"])
    assert "One value decides the scale of amount." in said and run["explanation"]["scaled"] == "minmax"
    assert "One value decides the scale of amount." in " ".join(p.train("ridge")["notes"])
    for calm in ({"scale": "robust"}, {"outliers": "far"}, {"scale": "minmax", "outliers": "far"}):
        assert "decides the scale" not in " ".join(p.train("ridge", prep=calm)["notes"])
    assert "decides the scale" not in " ".join(p.train("lightgbm", prep={"scale": "minmax"})["notes"])
    # A later value outside is not cut, and it is counted. A file and single records get the same answers.
    pl.DataFrame({"amount": [9.0, 6000.0], "calm": [0.0, 0.5]}).write_csv(tmp_path / "new.csv")
    done = p.predict(run, tmp_path / "new.csv", tmp_path / "said.csv")
    assert any("amount: 1 value(s) lie outside of the lowest to highest" in n for n in done["notes"])
    scorer = Scorer(p.store.path / "runs" / run["id"], "run")
    records = scorer.records([{"amount": 9.0, "calm": 0.0}, {"amount": 6000.0, "calm": 0.5}])[0]
    assert [r["y"] for r in records] == pytest.approx(pl.read_csv(tmp_path / "said.csv")["y"].to_list())
