"""Scores are recomputed here from the out-of-fold rows, so an invented score cannot pass."""

import numpy as np
import polars as pl
import pytest

import lowcodeml as lc
from lowcodeml import PipelineError, folds, portable, training
from lowcodeml.project import read_json


@pytest.fixture
def houses(tmp_path):
    rng = np.random.default_rng(3)
    size, zone = rng.uniform(40, 200, 300), rng.choice(["a", "b"], 300)
    price = np.exp(9 + 0.01 * size + 0.3 * (zone == "b") + rng.normal(0, 0.1, 300))
    pl.DataFrame({"id": range(300), "size": size, "zone": zone, "price": price}).write_csv(tmp_path / "h.csv")
    p = lc.create(tmp_path / "houses", task="regression")
    p.add(tmp_path / "h.csv", "h")
    p.roles("h", price="target", id="id")
    p.split("h")
    return p


@pytest.mark.parametrize("model", ["logistic", "lightgbm"])
def test_reported_scores_follow_from_the_predictions(split, model):
    run = split.train(model)
    rows = split.out_of_fold(run)
    assert rows.height == 320
    losses, areas = [], []
    for fold in rows.partition_by("__fold", maintain_order=True):
        y, p = fold["actual"].to_numpy(), fold["predicted"].to_numpy()
        losses.append(-np.mean(y * np.log(p) + (1 - y) * np.log(1 - p)))
        above = p[y == 1][:, None] - p[y == 0][None, :]
        areas.append(np.mean((above > 0) + 0.5 * (above == 0)))
    assert run["summary"]["log_loss"]["mean"] == pytest.approx(np.mean(losses))
    assert run["summary"]["log_loss"]["sd"] == pytest.approx(np.std(losses, ddof=1))
    assert run["summary"]["roc_auc"]["mean"] == pytest.approx(np.mean(areas))


def test_logistic_matches_a_plain_scikit_learn_pipeline(split):
    from sklearn.linear_model import LogisticRegression

    run = split.train("logistic", features=["income"])
    fitted = read_json(split.store.path / "runs/0001/model.json")
    dev = split.frame("people")
    x = dev["income"].to_numpy()
    z = ((x - x.mean()) / x.std()).reshape(-1, 1)
    plain = LogisticRegression(max_iter=1000).fit(z, dev["left"])
    assert run["summary"]["log_loss"]["mean"] < run["baseline"]["log_loss"]["mean"]
    assert fitted["model"]["coef"] == pytest.approx(plain.coef_[0], rel=1e-3)


@pytest.mark.parametrize("model", ["linear", "ridge", "lightgbm"])
def test_regression_with_a_log_target_scores_in_original_units(houses, model):
    run = houses.train(model, log_target=True)
    rows = houses.out_of_fold(run)
    assert rows["actual"].mean() == pytest.approx(houses.frame("h")["price"].mean())
    folds = [((f["actual"] - f["predicted"]) ** 2).mean() ** 0.5 for f in rows.partition_by("__fold")]
    assert run["summary"]["rmse"]["mean"] == pytest.approx(np.mean(folds))
    assert run["summary"]["r2"]["mean"] > 0.8


def test_baseline_predicts_the_training_average(houses):
    run = houses.train("baseline")
    rows = houses.out_of_fold(run)
    first = rows.filter(pl.col("__fold") == 0)["predicted"].unique().to_list()
    assert first == pytest.approx([rows.filter(pl.col("__fold") != 0)["actual"].mean()])


def test_grid_keeps_the_best_trial(split):
    run = split.tune("logistic", {"C": [1e-6, 1.0, 10.0]})
    assert len(run["trials"]) == 3
    best = min(run["trials"], key=lambda t: t["mean"])
    assert run["best_trial"] == best["trial"]
    assert run["spec"]["params"]["C"] == best["params"]["C"]
    assert run["summary"]["log_loss"]["mean"] == best["mean"]
    assert any("slightly optimistic" in n for n in run["notes"])
    by_area = split.tune("logistic", {"C": [1e-6, 1.0]}, metric="roc_auc")
    assert by_area["summary"]["roc_auc"]["mean"] == max(t["mean"] for t in by_area["trials"])


def test_best_f1_threshold_is_the_best_one(split):
    run = split.train("logistic", threshold="best_f1")
    rows, chosen = split.out_of_fold(run), run["spec"]["threshold"]
    y, p = rows["actual"].to_numpy(), rows["predicted"].to_numpy()

    def f1(t: float) -> float:
        return 2 * np.sum((p >= t) & (y == 1)) / (np.sum(p >= t) + np.sum(y == 1))

    assert f1(chosen) == pytest.approx(max(f1(t) for t in p))


def test_same_seed_gives_the_same_model(split):
    split.train("lightgbm", params={"subsample": 0.7}, threads=1)
    split.train("lightgbm", params={"subsample": 0.7}, threads=2)
    one, two = (read_json(split.store.path / f"runs/{r}/model.json")["model"] for r in ("0001", "0002"))
    assert one["text"].split("parameters:")[0] == two["text"].split("parameters:")[0]


def test_comparison_is_paired_by_fold(split):
    a, b = split.train("logistic"), split.train("baseline")
    row = split.compare(a, b)["runs"][1]
    gaps = [y["log_loss"] - x["log_loss"] for x, y in zip(a["folds"], b["folds"], strict=True)]
    assert row["difference"] == pytest.approx(np.mean(gaps))
    margin = 2.776445 * np.std(gaps, ddof=1) * np.sqrt(1 / 5 + 1 / 4)  # t(0.975, 4), Nadeau-Bengio
    assert row["interval"] == pytest.approx([np.mean(gaps) - margin, np.mean(gaps) + margin], rel=1e-5)


def test_runs_on_different_splits_are_not_ranked(split):
    a = split.train("logistic")
    split.split("people", seed=7)
    result = split.compare(a, split.train("logistic"))
    assert not result["comparable"]
    assert "difference" not in result["runs"][1]


def test_final_evaluation_scores_the_untouched_rows(split):
    run = split.train("logistic", threshold=0.4)
    result = split.final_evaluation(run)
    folder = split.store.path / "splits" / run["split"]
    pl.read_parquet(folder / "test.parquet").drop("left", "__row").write_csv(folder / "rows.csv")
    split.predict(run, folder / "rows.csv", folder / "out.csv", output="both")
    truth = pl.read_parquet(folder / "test.parquet")["left"]
    out = pl.read_csv(folder / "out.csv")
    assert result["rows"] == 80
    assert result["scores"]["accuracy"] == pytest.approx(((out["left"] == "yes") == truth).mean())
    assert result["scores"]["brier"] == pytest.approx(
        ((out["left_probability"] - truth.cast(int)) ** 2).mean()
    )


def test_most_important_column_is_the_one_that_matters(houses):
    run = houses.train("lightgbm")
    assert run["explanation"]["permutation"][0]["feature"] == "size"


@pytest.mark.parametrize(
    ("model", "options"),
    [
        ("ridge", {}),
        ("logistic", {"params": {"nope": 1}}),
        ("logistic", {"metric": "rmse"}),
        ("logistic", {"features": ["left"]}),
        ("logistic", {"threshold": 2}),
        ("logistic", {"grid": {"C": 1}}),
        ("logistic", {"log_target": True}),
        ("logistic", {"prep": {"numeric_missing": "keep"}}),
    ],
)
def test_impossible_settings_are_refused(split, model, options):
    with pytest.raises(PipelineError):
        split.train(model, **options)
    assert split.runs() == []


def test_xgboost_reports_the_device_it_really_used(split):
    pytest.importorskip("xgboost")
    device = split.train("xgboost", params={"device": "auto", "n_estimators": 5})["device"]
    assert device["actual"] == "cpu" and "the CPU is faster" in device["reason"]


@pytest.mark.parametrize(("rows", "asked"), [(99, 0), (100, 1)])
def test_the_graphics_card_is_for_large_tables(monkeypatch, rows, asked):
    pytest.importorskip("xgboost")
    probes = []
    monkeypatch.setattr(portable, "CARD_ROWS", 100)
    monkeypatch.setattr(portable, "probe_cuda", lambda: probes.append(1) or "No card here.")
    x = np.random.default_rng(0).normal(size=(rows, 2))
    params = portable.check_model("xgboost", "regression", {"device": "auto", "n_estimators": 2})
    model = portable._fit_xgboost(params, {"objective": "reg:squarederror"}, x, x[:, 0], [], 0, 1)
    assert len(probes) == asked and model["device"]["actual"] == "cpu"
    assert ("No card here." if asked else "the CPU is faster") in model["notes"][0]


PYTHON = {"op": "python", "function": "f"}


def test_a_step_that_reads_the_target_is_refused(project):
    project.store.path.joinpath("steps.py").write_text(
        "import polars as pl\ndef f(df):\n    return df.with_columns(hint=pl.col('left').cast(pl.Int64))\n"
    )
    project.allow_code()
    with pytest.raises(PipelineError):  # refused when the step is saved, split or trained on
        project.steps("people", [PYTHON])
        project.split("people")
        project.train("logistic")
    assert project.runs() == []


def test_a_step_that_mixes_rows_is_refused(project):
    project.store.path.joinpath("steps.py").write_text(
        "import polars as pl\ndef f(df):\n    return df.with_columns(pl.col('income') - pl.col('income').sum())\n"
    )
    project.allow_code()
    project.steps("people", [PYTHON])
    project.split("people")
    with pytest.raises(PipelineError, match="could not score new rows") as refused:
        project.train("logistic")
    assert refused.value.code == "not_scorable"


def test_a_python_step_keeps_the_steps_before_it(project, csv, tmp_path):
    project.store.path.joinpath("steps.py").write_text(
        "import polars as pl\ndef f(df):\n    return df.with_columns(pl.col('income') + pl.col('extra'))\n"
    )
    project.allow_code()
    project.steps("people", [{"op": "derive", "name": "extra", "formula": "branch * 2"}, PYTHON])
    project.split("people")
    run = project.train("logistic", features=["income", "city"])
    assert project.predict(run, csv, tmp_path / "out.csv")["rows"] == 400


def test_a_threshold_does_not_make_noise_look_good(project):
    project.split("people")
    run = project.train("logistic", features=["branch"], metric="f1", threshold="best_f1")
    assert run["baseline"]["f1"]["mean"] > 0.4
    assert any("threshold was chosen on the validation rows" in n for n in run["notes"])


def test_the_baseline_ignores_a_log_target(houses):
    plain, logged = houses.train("ridge"), houses.train("ridge", log_target=True)
    assert plain["baseline"] == logged["baseline"]


GRID = {"num_leaves": [2, 3, 4, 6, 8], "learning_rate": [0.02, 0.3]}


@pytest.mark.parametrize("workers", [1, 3])
def test_weak_trials_stop_after_their_first_fold(split, monkeypatch, workers):
    monkeypatch.setattr(training, "SMALL_TABLE", 100)
    monkeypatch.setattr(folds, "_workers", lambda *_: workers)
    params, said = {"n_estimators": 15}, []
    every = split.tune("lightgbm", GRID, params=params)
    some = split.tune("lightgbm", GRID, params=params, stop_weak=True, progress=lambda *a: said.append(a[1]))
    first = [t["first_fold"] for t in some["trials"]]
    going = [t for t in some["trials"] if t["mean"] is not None]
    assert len(some["trials"]) == 10 and len(going) == 4
    assert max(t["first_fold"] for t in going) <= min(
        t["first_fold"] for t in some["trials"] if t not in going
    )
    for trial in going:  # what goes on is scored as if nothing had been stopped
        whole = every["trials"][trial["trial"] - 1]
        assert (trial["mean"], trial["sd"], trial["params"]) == (whole["mean"], whole["sd"], whole["params"])
    assert some["best_trial"] == min(going, key=lambda t: t["mean"])["trial"]
    assert some["folds"][0]["log_loss"] == pytest.approx(first[some["best_trial"] - 1], abs=1e-15)
    assert any(n.startswith("Stopped 6 of 10 trials") for n in some["notes"])
    shares = [s for s in said if s is not None]
    assert shares == sorted(shares) and shares[-1] <= 1


def test_a_small_table_or_a_short_grid_stops_no_trial(split, monkeypatch):
    params = {"n_estimators": 5}
    run = split.tune("lightgbm", GRID, params=params, stop_weak=True)
    assert all(t["mean"] is not None for t in run["trials"])
    assert any("fewer than 10,000 rows" in n for n in run["notes"])
    monkeypatch.setattr(training, "SMALL_TABLE", 100)
    run = split.tune("lightgbm", {"num_leaves": [2, 3]}, params=params, stop_weak=True)
    assert any("at least 4 trials" in n for n in run["notes"])


def test_the_verdict_names_its_score_and_tells_bold_chances_from_no_use(tmp_path):
    """Many columns and few rows: the order is useful, the chances are far too bold."""
    rng = np.random.default_rng(1)
    noise = rng.normal(size=(300, 60))
    yes = 2 * noise[:, 0] + rng.logistic(size=300) > 0
    frame = pl.DataFrame({f"x{i}": noise[:, i] for i in range(60)} | {"yes": yes})
    frame.write_csv(tmp_path / "wide.csv")
    p = lc.create(tmp_path / "wide", task="classification")
    p.add(tmp_path / "wide.csv")
    p.roles("wide", yes="target")
    p.split("wide")
    run = p.train("logistic", params={"C": 1000.0})
    assert run["summary"]["roc_auc"]["mean"] > 0.6
    said = next(n for n in run["notes"] if n.startswith("By log loss, this model is not better"))
    assert "chances are too bold" in said
    assert "freedom to fit" in said
    # The advice starts from the run's own settings, and trying it helps.
    assert training.calmer(run["spec"]) == {"C": [1.0, 10.0, 100.0]}
    better = p.tune("logistic", training.calmer({"model": "logistic", "params": {"C": 1.0}}))
    assert better["summary"]["log_loss"]["mean"] < run["baseline"]["log_loss"]["mean"]
