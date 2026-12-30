"""Targets with three or more classes, from the split to every way of scoring."""

import json

import numpy as np
import polars as pl
import pytest
from fastapi.testclient import TestClient
from test_export import execute

import lowcodeml as lc
from lowcodeml import PipelineError
from lowcodeml import portable as core
from lowcodeml import registry as reg
from lowcodeml.project import read_json
from lowcodeml.scoring import Scorer
from lowcodeml.serve import create_app

NAMES = ["bronze", "gold", "silver"]
MODELS = ["baseline", "logistic", "lightgbm"]
SMALL = {
    "baseline": {}, "logistic": {}, "lightgbm": {"n_estimators": 20}, "xgboost": {"n_estimators": 20},
    "catboost": {"n_estimators": 30},
}  # fmt: skip


def medals(rows: int = 450, seed: int = 0) -> pl.DataFrame:
    """Bronze is common and gold is rare. Points, hours and the club all help."""
    rng = np.random.default_rng(seed)
    points, hours = rng.normal(0, 1, rows).round(3), rng.gamma(2, 5, rows).round(2)
    club = rng.choice(["north", "south", "east"], rows)
    signal = np.c_[0.8 - points, 1.5 * points - 1, 0.1 * hours - 0.6 + (club == "south")]
    medal = np.array(NAMES)[(signal + rng.gumbel(size=(rows, 3))).argmax(axis=1)]
    columns = {"id": np.arange(1, rows + 1), "points": points, "hours": hours, "club": club, "medal": medal}
    return pl.DataFrame({**columns, "team": rng.integers(0, 45, rows)})


def start(folder, frame, **roles):
    frame.write_csv(folder / "medals.csv")
    p = lc.create(folder / "games", task="classification")
    p.add(folder / "medals.csv", "medals")
    p.roles("medals", **{"medal": "target", "id": "id", "team": "ignore", **roles})
    return p


@pytest.fixture
def games(tmp_path):
    p = start(tmp_path, medals())
    p.split("medals")
    return p


@pytest.fixture
def new_rows(tmp_path):
    frame = medals(60, seed=9).drop("medal").with_columns(id=pl.int_range(1000, 1060))
    frame.write_csv(tmp_path / "new.csv")
    return tmp_path / "new.csv", frame.to_dicts()


@pytest.mark.parametrize("model", MODELS)
def test_reported_scores_follow_from_the_predictions(games, model):
    from sklearn import metrics as m

    run = games.train(model, params=SMALL[model])
    rows = games.out_of_fold(run)
    assert rows.height == run["rows"]
    found = {name: [] for name in run["summary"]}
    for fold in rows.partition_by("__fold", maintain_order=True):
        real, said = fold["actual"].to_numpy(), fold["predicted"].to_numpy()
        p = fold.select([f"medal_probability_{c}" for c in NAMES]).to_numpy()
        assert p.sum(axis=1) == pytest.approx(1)
        assert said.tolist() == [NAMES[i] for i in p.argmax(axis=1)]
        found["log_loss"].append(m.log_loss(real, p, labels=NAMES))
        found["brier"].append(np.mean(sum((p[:, i] - (real == c)) ** 2 for i, c in enumerate(NAMES))))
        found["accuracy"].append(m.accuracy_score(real, said))
        found["balanced_accuracy"].append(m.recall_score(real, said, average="macro"))
        found["f1_macro"].append(m.f1_score(real, said, average="macro"))
        for how in ("weighted", "micro"):
            found[f"f1_{how}"].append(m.f1_score(real, said, average=how))
        found["precision_macro"].append(m.precision_score(real, said, average="macro", zero_division=0))
        found["recall_macro"].append(m.recall_score(real, said, average="macro"))
        found["mcc"].append(m.matthews_corrcoef(real, said))
        found["kappa"].append(m.cohen_kappa_score(real, said))
        found["top_2_accuracy"].append(
            np.mean(
                [
                    r in np.array(NAMES)[o[:2]]
                    for r, o in zip(real, np.argsort(-p, axis=1, kind="stable"), strict=True)
                ]
            )
        )
        found["roc_auc_macro"].append(m.roc_auc_score(real, p, multi_class="ovr", labels=NAMES))
    for name, values in found.items():
        assert run["summary"][name]["mean"] == pytest.approx(np.mean(values)), name
    if model != "baseline":
        assert run["summary"]["log_loss"]["mean"] < run["baseline"]["log_loss"]["mean"]


def test_logistic_matches_plain_scikit_learn(games):
    from sklearn.linear_model import LogisticRegression

    run = games.train("logistic", features=["points", "hours"])
    model = read_json(games.store.path / "runs/0001/model.json")["model"]
    dev = games.frame("medals")
    x = dev.select("points", "hours").to_numpy()
    plain = LogisticRegression(max_iter=1000).fit((x - x.mean(0)) / x.std(0), dev["medal"].to_numpy())
    assert np.array(model["coef"]) == pytest.approx(plain.coef_, rel=1e-3, abs=1e-4)
    terms = {(t["term"], t["class"]) for t in run["explanation"]["coefficients"]}
    assert terms == {(f, c) for f in ("points", "hours") for c in NAMES}


def test_tables_per_class_add_up(games):
    curves = games.train("logistic")["curves"]
    matrix = np.array(curves["matrix"])
    rows = games.out_of_fold(1)
    assert matrix.sum() == rows.height
    assert matrix[1, 2] == rows.filter(actual="gold", predicted="silver").height
    gold = curves["classes"][1]
    assert (gold["class"], gold["rows"]) == ("gold", (rows["actual"] == "gold").sum())
    assert gold["recall"] == pytest.approx(matrix[1, 1] / matrix[1].sum())
    assert gold["precision"] == pytest.approx(matrix[1, 1] / matrix[:, 1].sum())


def test_tuning_comparing_slices_and_the_final_score(games):
    a = games.tune("logistic", {"C": [1e-5, 1.0]}, metric="f1_macro")
    assert a["spec"]["params"]["C"] == 1.0
    row = games.compare(games.train("baseline"), a, metric="roc_auc_macro")["runs"][1]
    assert row["difference"] > 0
    groups = games.slices(a, "club")["groups"]
    rows = games.out_of_fold(a).join(games.frame("medals").select("__row", "club"), on="__row")
    for g in groups:
        here = rows.filter(club=g["value"])
        assert g["rows"] == here.height
        assert g["accuracy"] == pytest.approx((here["actual"] == here["predicted"]).mean())
    result = games.final_evaluation(a)
    assert result["rows"] == 450 - a["rows"]
    assert set(result["scores"]) == set(a["summary"])


@pytest.mark.parametrize("model", ["logistic", "lightgbm"])
def test_file_records_service_and_bundle_agree(games, new_rows, tmp_path, model):
    path, records = new_rows
    games.register(games.train(model, params=SMALL[model]), "medal")
    games.predict(1, path, tmp_path / "out.csv", output="both")
    expected = pl.read_csv(tmp_path / "out.csv")
    chances = [f"medal_probability_{c}" for c in NAMES]
    assert expected.columns == ["id", "medal", *chances]
    folder = reg.version_folder(games.store, "medal", 1)
    assert reg.verify(folder)["golden_rows"] == 20
    scorer = Scorer(folder)
    assert scorer.records(records)[0] == expected.to_dicts()
    assert [scorer.records([r])[0][0] for r in records] == expected.to_dicts()
    with TestClient(create_app(folder)) as client:
        assert client.post("/v1/predict", json={"rows": records}).json()["predictions"] == expected.to_dicts()
        assert client.get("/v1/schema").json()["classes"] == NAMES
    games.predict(1, path, tmp_path / "chances.csv", output="probability")
    assert pl.read_csv(tmp_path / "chances.csv").columns == ["id", *chances]


def test_an_example_file_may_name_one_column_per_class(games, new_rows, tmp_path):
    games.train("logistic")
    ids = pl.DataFrame({"id": [r["id"] for r in new_rows[1]]})
    for names in (["silver", "gold", "bronze"], ["medal_gold", "medal_silver", "medal_bronze"]):
        ids.with_columns(pl.lit(0.3).alias(n) for n in names).write_csv(tmp_path / "example.csv")
        options = {"output": "probability", "contract": tmp_path / "example.csv"}
        games.predict(1, new_rows[0], tmp_path / "out.csv", **options)
        games.predict(1, new_rows[0], tmp_path / "plain.csv", output="probability")
        out, plain = pl.read_csv(tmp_path / "out.csv"), pl.read_csv(tmp_path / "plain.csv")
        assert out.columns == ["id", *names]
        gold = next(n for n in names if n.endswith("gold"))
        assert out[gold].to_list() == plain["medal_probability_gold"].to_list()


def test_export_reproduces_the_run_without_lowcodeml(games, new_rows, tmp_path):
    games.add(new_rows[0], "new", like="medals")
    run = games.train("lightgbm", params=SMALL["lightgbm"])
    games.export(run, tmp_path / "out", score_table="new", output="both")
    done = execute(tmp_path / "out")
    assert done.returncode == 0, done.stdout + done.stderr
    assert "identical to the original" in done.stdout


def test_drift_compares_the_shares_of_the_predicted_classes(games, tmp_path):
    games.register(games.train("logistic"), "medal")

    def shift(frame) -> dict:
        frame.write_csv(tmp_path / "later.csv")
        return games.drift("medal@1", tmp_path / "later.csv")["prediction"]

    assert shift(medals(3000, 5))["psi"] < 0.1
    assert shift(medals(3000, 5).with_columns(pl.col("points") + 3))["status"] == "alert"


def test_number_labels_keep_their_order_and_type(tmp_path):
    codes = {"bronze": 2, "gold": 10, "silver": 1}
    frame = medals().with_columns(pl.col("medal").replace_strict(codes))
    p = start(tmp_path, frame)
    p.types("medals", medal="integer")
    assert p.split("medals")["classes"] == ["1", "2", "10"]
    p.train("logistic")
    p.predict(1, tmp_path / "medals.csv", tmp_path / "out.parquet")
    said = pl.read_parquet(tmp_path / "out.parquet")["medal"]
    assert said.dtype == pl.Int64
    assert (said == frame["medal"]).mean() > 0.5


@pytest.mark.parametrize("model", MODELS)
def test_a_class_that_a_fold_never_saw(tmp_path, model):
    """With a group split, all rows of a class can fall into one fold."""
    frame = medals().with_columns(medal=pl.when(team=7).then(pl.lit("wood")).otherwise("medal"))
    p = start(tmp_path, frame, team="group")
    split = p.split("medals", test_size=0)
    assert any("some folds learn from: wood" in w for w in split["warnings"])
    run = p.train(model, params=SMALL[model])
    rows = p.out_of_fold(run).filter(actual="wood")
    assert rows["medal_probability_wood"].to_list() == [0.0] * rows.height
    assert run["summary"]["log_loss"]["mean"] < 35


def test_two_of_three_classes_in_the_training_rows():
    rng = np.random.default_rng(0)
    df = pl.DataFrame({"a": rng.normal(size=300), "t": ["x", "z"] * 150})
    df = df.with_columns(pl.col("a") + 2 * (pl.col("t") == "z"))
    spec = {"features": ["a"], "prep": {}, "task": "classification", "target": "t", "seed": 0, "threads": 1}
    three = {**spec, "model": "logistic", "params": {}, "classes": ["x", "y", "z"]}
    many, _ = core.predict_pipeline(core.fit_pipeline(df, three), df)
    two, _ = core.predict_pipeline(core.fit_pipeline(df, {**three, "classes": ["x", "z"]}), df)
    assert many[:, 1].tolist() == [0.0] * 300
    assert many[:, 2] == pytest.approx(two)


def test_impossible_requests_are_refused(tmp_path, games):
    for options in ({"threshold": 0.3}, {"threshold": "best_f1"}, {"metric": "roc_auc"}):
        with pytest.raises(PipelineError):
            games.train("logistic", **options)
    with pytest.raises(PipelineError, match="own probability"):
        games.split("medals", positive="gold")
    games.roles("medals", medal="ignore", id="target")
    with pytest.raises(PipelineError, match="450 different"):
        games.split("medals")
    games.roles("medals", id="id", medal="target")
    rare = pl.when(pl.col("id") <= 3).then(pl.lit("wood")).otherwise("medal")
    (tmp_path / "rare").mkdir()
    p = start(tmp_path / "rare", medals().with_columns(medal=rare))
    with pytest.raises(PipelineError, match=r"'wood' \(3\).*filter step"):
        p.split("medals")
    p.steps("medals", [{"op": "filter", "formula": "medal != 'wood'"}])
    assert p.split("medals")["classes"] == NAMES


def test_leakage_is_found_for_every_class(tmp_path):
    codes = pl.col("medal").replace_strict({"bronze": 3, "gold": 1, "silver": 2})
    p = start(tmp_path, medals().with_columns(code=codes, is_gold=(pl.col("medal") == "gold").cast(int)))
    p.types("medals", code="integer", is_gold="integer")
    result = p.profile("medals")
    assert {w["column"] for w in result["warnings"] if w["kind"] == "answer"} == {"code", "is_gold"}


def test_a_crafted_model_is_refused(games):
    games.train("lightgbm", params=SMALL["lightgbm"])
    model = read_json(games.store.path / "runs/0001/model.json")["model"]
    x = np.zeros((2, len(model["gain"])))
    assert core.predict_model(model, x).shape == (2, 3)
    text = model["text"]
    damaged = [
        {**model, "text": text.replace("num_class=3", "num_class=9")},
        {**model, "text": text.replace("num_class:3", "num_class:9")},
        {**model, "text": text.replace("num_tree_per_iteration=3", "num_tree_per_iteration=1")},
        {**model, "seen": [0, 1]},
    ]
    for bad in damaged:
        with pytest.raises(PipelineError) as refused:
            core.predict_model(bad, x)
        assert refused.value.code == "integrity"


def test_xgboost_gives_every_class_a_probability(games, new_rows, tmp_path):
    run = games.train("xgboost", params=SMALL["xgboost"])
    assert run["summary"]["log_loss"]["mean"] < run["baseline"]["log_loss"]["mean"]
    path, records = new_rows
    games.predict(run, path, tmp_path / "out.parquet", output="both")
    expected = pl.read_parquet(tmp_path / "out.parquet").to_dicts()
    scorer = Scorer(games.store.path / "runs/0001")
    assert [scorer.records([r])[0][0] for r in records] == expected
    assert json.dumps(expected)


def test_the_cheapest_answer_costs_less_than_the_most_likely_one(games, new_rows, tmp_path):
    games.add_metric("Mix-ups", costs={"classes": {"gold": 8}, "pairs": {"bronze": {"gold": 0.5}}})
    likely = games.train("logistic", metric="Mix-ups")
    cheap = games.train("logistic", metric="Mix-ups", threshold="cheapest")
    assert likely["spec"]["threshold"] is None and cheap["spec"]["calibrate"] == "yes"
    assert cheap["threshold_rule"] == "cheapest" and any("cost least" in n for n in cheap["notes"])
    assert cheap["summary"]["Mix-ups"]["mean"] < 0.9 * likely["summary"]["Mix-ups"]["mean"]
    assert cheap["summary"]["Mix-ups"]["mean"] < cheap["baseline"]["Mix-ups"]["mean"]
    assert cheap["summary"]["accuracy"]["mean"] < likely["summary"]["accuracy"]["mean"]
    # The answer follows from the chances and the prices, everywhere alike.
    path, records = new_rows
    games.predict(cheap, path, tmp_path / "said.csv", output="both")
    said = pl.read_csv(tmp_path / "said.csv")
    prices = np.array([[0, 0.5, 1], [8, 0, 8], [1, 1, 0]])
    chances = said.select([f"medal_probability_{n}" for n in NAMES]).to_numpy()
    assert said["medal"].to_list() == [NAMES[i] for i in (chances @ prices).argmin(axis=1)]
    assert (said["medal"] == "gold").sum() > (chances.argmax(axis=1) == 1).sum()
    row = games.explain_row(cheap, id=5)
    assert row["contributions"]
    games.register(cheap, "medals")
    found = Scorer(reg.resolve(games.store, "medals@1")).records(records[:5])[0]
    assert [r["medal"] for r in found] == said["medal"].to_list()[:5]
    assert games.final_evaluation(cheap)["scores"]["Mix-ups"] > 0
    assert games.train(from_trial=(cheap["id"], 1))["threshold_rule"] == "cheapest"


def test_the_cheapest_answer_needs_costs(games):
    with pytest.raises(PipelineError, match="what mistakes cost"):
        games.train("logistic", threshold="cheapest")
