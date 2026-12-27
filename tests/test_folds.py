"""Folds side by side, and importance without repeated work: faster, and the same numbers."""

import pickle
import platform
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import polars as pl
import psutil
import pytest
from conftest import GONE, PATIENCE
from test_jobs import helpers_of
from test_models import SMALL, spec_for, table
from test_prep import EVERYTHING, shop

from lowcodeml import PipelineError, folds, insight
from lowcodeml import portable as core
from lowcodeml.answers import Answers
from lowcodeml.project import read_json

QUICK = {"n_estimators": 15}


def workers(monkeypatch, count):
    monkeypatch.setattr(folds, "_workers", lambda *_: count)


def everything_but_time(project, run):
    """All that a run found, and its model as stored. Only clocks, memory and names may differ."""
    kept = {k: run[k] for k in ("summary", "folds", "baseline", "explanation", "spec", "notes", "best_trial")}
    trials = [{k: v for k, v in t.items() if k != "seconds"} for t in run["trials"] or []]
    model = read_json(project.store.path / "runs" / run["id"] / "model.json")
    return kept, trials, model, project.out_of_fold(run).to_dicts()


@pytest.mark.parametrize(
    ("model", "options"),
    [
        (
            "lightgbm",
            {
                "params": QUICK,
                "grid": {"num_leaves": [4, 8], "subsample": [0.7]},
                "prep": {"categories": "target", "pca": 2},
            },
        ),
        ("stack", {"params": {"models": ["svm", "random_forest"], "random_forest.n_estimators": 15}}),
    ],
)
def test_side_by_side_gives_the_same_as_one_after_the_other(split, monkeypatch, model, options):
    found = []
    for count in (1, 3):
        workers(monkeypatch, count)
        found.append(everything_but_time(split, split.train(model, **options)))
    assert found[0] == found[1]


@pytest.mark.parametrize("model", ["random_forest", "neural_network", "logistic"])
def test_the_number_of_threads_does_not_change_the_model(split, model):
    found = []
    for threads in (1, 2):
        run = split.train(model, params=SMALL.get(model, {}), threads=threads)
        _, _, stored, rows = everything_but_time(split, run)
        texts = [t.split("parameters:")[0] for t in stored["model"].pop("texts", [])]  # they name the threads
        stored["spec"].pop("threads")
        found.append((stored, texts, rows, run["folds"], run["explanation"]))
    assert found[0] == found[1]


@pytest.fixture
def rows(tmp_path):
    df = table().with_row_index(core.ROW)
    df = df.with_columns(pl.Series(core.FOLD, np.arange(300) % 3))
    df.write_parquet(tmp_path / "dev.parquet")
    return tmp_path / "dev.parquet", df


def one(**params):
    return {**spec_for("lightgbm", params={**QUICK, **params}), "split": {"strategy": "random", "folds": 3}}


def answers(results):
    return [r["answers"].tolist() for r in results]


def test_a_problem_in_a_worker_arrives_as_it_was(rows, monkeypatch):
    workers(monkeypatch, 2)
    path, df = rows
    df = df.with_columns(same=pl.lit("0"))
    df.write_parquet(path)
    wrong = {**one(), "target": "same"}  # fails in a worker, because the first fold of `one` runs here
    with pytest.raises(PipelineError) as here:
        core.fit_fold(df, wrong, 0)
    results = folds.run_folds(path, df, [one(), wrong], 3, 2, {}, [])
    with pytest.raises(PipelineError) as there:
        list(results)
    assert "only one class" in str(here.value)
    assert (str(there.value), there.value.code) == (str(here.value), here.value.code)
    sent = pickle.loads(pickle.dumps(PipelineError("No.", "missing", [{"column": "a"}])))
    assert (str(sent), sent.code, sent.details) == ("No.", "missing", [{"column": "a"}])


def test_a_lost_worker_costs_time_and_not_the_result(rows, monkeypatch):
    path, df = rows
    specs, took = [one(), one(num_leaves=4)], []
    workers(monkeypatch, 1)
    expected = answers(folds.run_folds(path, df, specs, 3, 2, {}, []))
    workers(monkeypatch, 2)
    results = folds.run_folds(path, df, specs, 3, 2, {}, took)
    found = [next(results), next(results)]
    helpers = helpers_of(psutil.Process())
    assert helpers
    for process in helpers:
        process.kill()
    assert answers([*found, *results]) == expected
    assert len(took) == 6


def test_leaving_early_ends_the_workers(rows, monkeypatch):
    workers(monkeypatch, 2)
    path, df = rows
    results = folds.run_folds(path, df, [one()] * 4, 3, 2, {}, [])
    next(results), next(results)
    helpers = helpers_of(psutil.Process())
    assert len(helpers) >= 2
    results.close()
    assert psutil.wait_procs(helpers, timeout=GONE)[1] == []


def test_workers_start_only_when_they_pay_and_fit(monkeypatch):
    here = psutil.Process().memory_info().rss
    monkeypatch.setattr(folds, "START_SECONDS", 3.0)
    monkeypatch.setattr(folds, "free_memory", lambda: 100 * here)
    assert folds._workers(4, 0.5, 1.0, 4, here) == 1  # two seconds of work, three to start
    assert folds._workers(4, 5.0, 1.0, 4, here) == 4
    assert folds._workers(59, 0.5, 1.0, 4, here) == 4
    assert folds._workers(2, 60.0, 1.0, 8, here) == 2
    assert folds._workers(4, 60.0, 1.0, 1, here) == 1
    assert folds._workers(2, 60.0, 4.0, 4, here) == 1  # the first fold already kept every core busy
    monkeypatch.setattr(folds, "free_memory", lambda: 2.5 * here)
    assert folds._workers(4, 60.0, 1.0, 4, here) == 2
    monkeypatch.undo()
    monkeypatch.setenv(folds.MEMORY_LIMIT, str(here))
    assert folds._workers(4, 60.0, 1.0, 4, here) == 1


def test_larger_trees_later_in_a_tuning_count_too(monkeypatch):
    grid = [one(), one(num_leaves=1023), one(num_leaves=63)]
    assert folds._more_memory(grid, 150, 12_000) == (1023 - 31) * 150 * 255 * 16
    assert folds._more_memory(grid, 150, 100) < folds._more_memory(grid, 150, 1000)
    assert folds._more_memory([one(num_leaves=1023), one()], 150, 12_000) == 0
    here = psutil.Process().memory_info().rss
    monkeypatch.setattr(folds, "free_memory", lambda: 5 * here)
    assert folds._workers(9, 60.0, 1.0, 4, here) == 4
    assert folds._workers(9, 60.0, 1.0, 4, 3 * here) == 1


def test_workers_make_room_before_the_limit_is_reached(rows, monkeypatch):
    path, df = rows
    specs, looks = [one(), one(num_leaves=4)], iter([False, True])
    workers(monkeypatch, 1)
    expected = answers(folds.run_folds(path, df, specs, 3, 2, {}, []))
    workers(monkeypatch, 2)
    monkeypatch.setattr(folds, "_short_of_memory", lambda: next(looks))
    results = folds.run_folds(path, df, specs, 3, 2, {}, [])
    found = [next(results), next(results)]
    assert helpers_of(psutil.Process()) == []
    assert answers([*found, *results]) == expected


def test_workers_end_with_the_process_that_asks(rows):
    path, _ = rows
    code = f"""
import polars as pl
from lowcodeml import folds
folds._workers = lambda *_: 2
spec = {{**{one(n_estimators=3000)!r}}}
quick = {{**spec, "params": {{**spec["params"], "n_estimators": 5}}}}
results = folds.run_folds({str(path)!r}, pl.read_parquet({str(path)!r}), [quick, *[spec] * 9], 3, 2, {{}}, [])
print(len([next(results), next(results)]), flush=True)
list(results)
"""
    asking = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE)
    assert asking.stdout.readline().strip() == b"2"
    helpers = helpers_of(psutil.Process(asking.pid))
    assert len(helpers) >= 2
    for process in [psutil.Process(asking.pid), *psutil.Process(asking.pid).children()]:
        if process not in helpers:  # in a Windows venv the first one is only a launcher
            process.kill()
    asking.wait()
    assert psutil.wait_procs(helpers, timeout=GONE)[1] == []


def test_a_gpu_is_not_shared_by_workers():
    assert folds._on_gpu({"params": {"device": "cuda"}})
    assert folds._on_gpu({"params": {"models": ["xgboost"], "xgboost.device": "auto"}})
    assert not folds._on_gpu({"params": {"device": "cpu", "n_estimators": 5}})


@pytest.mark.parametrize("classes", [1, 2, 4])
def test_logistic_regression_in_blocks_is_that_of_scikit_learn(classes):
    from sklearn.linear_model import LogisticRegression

    rng, wide = np.random.default_rng(0), 400
    x = rng.normal(size=(12_000, wide))  # more than one group of blocks
    goal = x[:, : max(2, classes)] * 2 + rng.gumbel(size=(len(x), max(2, classes)))
    y = goal.argmax(axis=1)
    found = [core._fit_logistic(x, y, classes, 0.5, 1000, threads) for threads in (1, 3)]
    assert all(np.array_equal(a, b) for a, b in zip(*found, strict=True))
    weights, start, settled = found[0]
    plain = LogisticRegression(C=0.5, max_iter=1000).fit(x, y)
    assert settled
    np.testing.assert_allclose(weights[-len(plain.coef_) :], plain.coef_, atol=1e-6)
    np.testing.assert_allclose(start[-len(plain.coef_) :], plain.intercept_, atol=1e-5)
    assert not core._fit_logistic(x, y, classes, 0.5, 2, 1)[2]


@pytest.mark.parametrize("model", ["random_forest", "lightgbm"])
def test_many_threads_may_ask_one_model(model):
    """The server answers predictions and explanations at the same time, from the same loaded model."""
    fitted = core.fit_pipeline(table(300), spec_for(model, params={"n_estimators": 70}))
    x = core.apply_prep(table(200, seed=1), fitted["prep"])[0]
    questions = [
        lambda: core.predict_model(fitted["model"], x),
        lambda: insight._contributions(fitted, x, None),
    ] * 4
    expected = [ask() for ask in questions]
    with ThreadPoolExecutor(8) as threads:
        for _ in range(25):
            found = [threads.submit(ask) for ask in questions]
            assert all(np.array_equal(f.result(), e) for f, e in zip(found, expected, strict=True))


# ---- importance


@pytest.mark.parametrize(
    ("model", "classes"),
    [
        ("logistic", 2),
        ("lightgbm", 2),
        ("lightgbm", 3),
        ("random_forest", 3),
        ("svm", 2),
        ("neural_network", 3),
        ("stack", 2),
    ],
)
def test_changed_columns_are_answered_as_the_whole_pipeline_does(model, classes):
    df, new = table(300, classes), table(80, classes, seed=1)
    fitted = core.fit_pipeline(df, spec_for(model, classes=classes))
    same_as_the_pipeline(fitted, new, [["a"], ["city"], ["a", "b"]])


@pytest.mark.parametrize("model", ["logistic", "lightgbm"])
def test_mixtures_of_columns_are_prepared_again(model):
    df = shop()
    spec = {
        "features": df.columns[:-1], "prep": EVERYTHING, "model": model, "task": "classification", "target": "buys",
        "classes": ["no", "yes"], "params": core.MODELS[model]["params"], "seed": 0, "threads": 1,
    }  # fmt: skip
    fitted = core.fit_pipeline(df, spec)
    kinds = {s["kind"] for s in fitted["prep"]}
    assert {"product", "component", "target", "words", "bins"} <= kinds
    same_as_the_pipeline(fitted, df.head(150), [[c] for c in spec["features"]] + [["age", "shop"]])


def same_as_the_pipeline(fitted, new, choices):
    answers = Answers(fitted, new)
    # A network multiplies all its rows in one go here, so its last digits may differ.
    near = 1e-14 if fitted["spec"]["model"] in ("neural_network", "stack") else 0
    np.testing.assert_allclose(answers.usual, core.predict_pipeline(fitted, new)[0], rtol=near)
    rng = np.random.default_rng(0)
    for columns in choices:
        others = [new.select(columns)[rng.permutation(new.height)] for _ in range(3)]
        for table_, found in zip(others, answers.with_other(others), strict=True):
            expected = core.predict_pipeline(fitted, new.with_columns(table_.get_columns()))[0]
            np.testing.assert_allclose(found, expected, rtol=near, err_msg=str(columns))


@pytest.mark.parametrize("model", ["lightgbm", "logistic", "stack"])
def test_a_large_table_answered_in_parts_gets_the_same_answers(monkeypatch, model):
    params = {"models": ["lightgbm", "logistic"]} if model == "stack" else {}
    df, spec = table(), spec_for(model, params=params)
    mask = np.arange(df.height) >= 170  # leaves out the whole first part
    fitted = core.fit_pipeline(df, spec)
    whole, unseen = core.predict_pipeline(fitted, df, mask)
    monkeypatch.setattr(core, "LARGE_CELLS", 2000)
    parts, new = core.predict_pipeline(fitted, df, mask)
    assert parts.tolist() == whole.tolist()
    assert new == unseen


def lossy_columns():
    """Values that lie close together, in a place or a company where 32 bits cannot tell them apart."""
    rng = np.random.default_rng(0)
    one_far = lambda values, far: np.where(np.arange(len(values)) == 7, far, values)  # noqa: E731
    seconds = np.datetime64("2024-09-01T00:00:00") + rng.integers(0, 120 * 86_400, 3000)
    return {
        "game": 2024090100 + np.arange(3000),
        "when": pl.Series(np.repeat(seconds[::3], 3) + np.tile([0, 5, 9], 1000).astype("m8[ms]") * 1000),
        "unix": one_far(1_725_000_000 + np.arange(3000), 0),
        "amount": one_far(5_000_000 + np.arange(3000) / 100, 9e9),
        "place": one_far(52.37 + np.arange(3000) * 1e-7, 0.0),
    }


@pytest.mark.parametrize("model", ["lightgbm", "xgboost"])
@pytest.mark.parametrize("name", lossy_columns())
def test_trees_tell_long_numbers_apart_also_in_32_bits(monkeypatch, name, model):
    df = pl.DataFrame({name: lossy_columns()[name]})
    state = core.fit_prep(df, [name], {}, model, None, None)
    monkeypatch.setattr(core, "LARGE_CELLS", 100)
    x = core.training_matrix(df, state, None, None)
    alone = core.apply_prep(df[5:6], state)[0]
    assert alone.dtype == np.float64 and x.dtype.type(alone[0, 0]) == x[5, 0]
    assert len(np.unique(x.astype(np.float32))) >= 0.95 * df[name].n_unique()


def test_a_large_table_is_learned_from_in_32_bits_when_nothing_is_lost(monkeypatch):
    monkeypatch.setattr(core, "LARGE_CELLS", 100)
    spread = np.random.default_rng(0).normal(size=3000)
    df = pl.DataFrame({"yards": spread, "short": np.arange(3000)} | lossy_columns())
    for name, kind in (("yards", np.float32), ("short", np.float32), ("game", np.float64)):
        state = core.fit_prep(df, [name], {}, "lightgbm", None, None)
        assert state[0]["center"] == (0 if kind == np.float32 else np.median(df[name]))
        assert core.training_matrix(df, [{**state[0], "center": 0.0}], None, None).dtype == kind


def fake_card(monkeypatch, fits_on_the_card):
    """Let the first fits run "on the card" and note what each fit was asked for."""
    asked, real = [], folds._fit

    def fit(df, spec, number, state, took, forgive=False):
        asked.append(spec["params"]["device"])
        found = real(
            df, {**spec, "params": {**spec["params"], "device": "cpu"}}, number, state, took, forgive
        )
        there = len(asked) <= fits_on_the_card and asked[-1] != "cpu"
        found["fitted"]["model"]["device"] = {"actual": "cuda" if there else "cpu"}
        return found

    monkeypatch.setattr(folds, "_fit", fit)
    return asked


def test_a_missing_or_full_graphics_card_is_asked_for_once(rows, monkeypatch):
    pytest.importorskip("xgboost")
    path, df = rows
    params = core.check_model("xgboost", "classification", {**QUICK, "device": "auto"})
    spec = {**one(), "model": "xgboost", "params": params}
    for good, expected in (
        (0, ["auto", *["cpu"] * 5]),
        (2, ["auto"] * 3 + ["cpu"] * 3),
        (9, ["auto"] * 6),
    ):
        with monkeypatch.context() as patch:
            workers(patch, 1)
            asked = fake_card(patch, good)
            list(folds.run_folds(path, df, [spec, spec], 3, 4, {}, []))
        assert asked == expected


def test_boosted_trees_leave_a_core_to_other_programs(monkeypatch):
    for cores, threads in ((1, 1), (2, 2), (4, 3), (8, 7)):
        monkeypatch.setattr(folds, "usable_cores", lambda cores=cores: cores)
        assert folds.fitting_threads("lightgbm") == threads
        assert folds.fitting_threads("random_forest") == cores


def test_workers_load_only_what_they_need():
    code = """
import sys
from lowcodeml import folds
folds._load_lightgbm()
print("pandas" in sys.modules, "lightgbm" in sys.modules)
import sklearn.metrics, lightgbm
"""
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=PATIENCE)
    assert done.returncode == 0, done.stderr
    if platform.machine().lower() in ("x86_64", "amd64"):
        assert done.stdout.split() == ["False", "True"]


def test_a_later_preparation_with_more_columns_counts_too():
    def trial(**prep):
        return {
            "model": "logistic",
            "params": {},
            "features": ["a", "b"],
            "prep": {**core.DEFAULT_PREP, **prep},
        }

    types = pl.Schema({"a": pl.Float64, "b": pl.String})
    plain, wide = trial(text="labels"), trial(text="labels", bins=10, groups=8)
    assert folds._more_memory([plain, wide], 5, 1000, types) == 3 * 8 * 1000 * (9 + 8)
    assert folds._more_memory([wide, plain], 22, 1000, types) == 0


def test_two_fits_never_share_the_graphics_card(split, monkeypatch):
    """The card has one worker, and the others go on beside it. The card is simulated: its fits run on the processor."""
    start = folds._Helper
    going, most, on_card = [], [], []

    class Watched(start):
        def ask(self, what):
            (spec, _), gpu = what, folds._on_gpu(what[0])
            plain = {**spec, "params": {k: v for k, v in spec["params"].items() if k != "device"}}
            if gpu:
                on_card.append(self)
                going.append(1)
                most.append(len(going))
            try:
                found, seconds = super().ask((plain, what[1]))
            finally:
                if gpu:
                    going.pop()
            return {**found, "device": "cuda" if gpu else "cpu"}, seconds

    fit = folds._fit

    def here(df, spec, *more):
        found = fit(df, {**spec, "params": {k: v for k, v in spec["params"].items() if k != "device"}}, *more)
        found["fitted"]["model"]["device"] = {"actual": "cuda" if folds._on_gpu(spec) else "cpu"}
        return found

    wanted = {"trials": 14, "models": ["logistic", "xgboost"]}
    pytest.importorskip("xgboost")
    monkeypatch.setattr(folds, "_workers", lambda *_: 3)
    alone = split.tune(**wanted)
    monkeypatch.setattr(folds, "_Helper", Watched)
    monkeypatch.setattr(folds, "_fit", here)
    run = split.tune(**wanted, params={"xgboost.device": "auto"})
    assert len(set(on_card)) == 1 and max(most) == 1
    for one, other in zip(alone["trials"], run["trials"], strict=True):
        assert one["folds"] == other["folds"]
        assert other.get("device") == ("cuda" if other["model"] == "xgboost" else None)


def test_a_background_step_loads_only_what_it_needs():
    """Every step is its own process, so what is loaded at its start makes each click slower."""
    code = "import sys, lowcodeml.jobs, lowcodeml.actions; print(*sys.modules)"
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=PATIENCE)
    assert done.returncode == 0, done.stderr
    heavy = {
        "scipy.stats",
        "scipy.special",
        "scipy.linalg",
        "scipy.optimize",
        "sklearn",
        "lightgbm",
        "pandas",
    }
    assert heavy & set(done.stdout.split()) == set()
