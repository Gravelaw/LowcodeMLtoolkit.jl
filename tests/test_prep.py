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
from lowcodeml.cli import main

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
    assert s["clip"] == [1.0, third + 1.5 * (third - first)]
    x, _ = core.apply_prep(pl.DataFrame({"a": [-7.0, 50.0, 1e9]}), [s])
    assert x[:, 0].tolist() == [1.0, 50.0, s["clip"][1]]
    mostly_zero = pl.DataFrame({"a": [0.0] * 90 + [*range(10)]})
    assert fit(mostly_zero, ["a"], {"outliers": "iqr"})[0]["clip"] is None  # or it would erase the column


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
    assert unseen == {}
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
        ({"scale": "yes"}, "true or false"),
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
    df = pl.read_parquet(store.store.path / "splits" / split / "dev.parquet")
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
