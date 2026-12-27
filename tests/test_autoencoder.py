"""Networks that rebuild their own input: unusual rows without a target, noise, and readings over time."""

import json

import numpy as np
import polars as pl
import pytest
from fastapi.testclient import TestClient
from test_export import execute

import lowcodeml as lc
from lowcodeml import PipelineError, registry
from lowcodeml import portable as core
from lowcodeml import portable_network as pn
from lowcodeml.scoring import _check_model, check_fitted
from lowcodeml.serve import create_app

QUICK = {"max_epochs": 40, "layers": "32"}


def curved(rows=1500, odd=30, seed=0):
    """Columns that hang together in curves. In the odd rows, every value is usual and the columns do not fit."""
    rng = np.random.default_rng(seed)
    hidden = rng.uniform(-2, 2, (rows, 2))
    ways = [np.sin(2 * hidden[:, 0]), hidden[:, 0] ** 2, hidden[:, 0], np.cos(2 * hidden[:, 1]), hidden[:, 1]]
    ways += [hidden[:, 0] * hidden[:, 1]]
    x = np.column_stack(ways) + rng.normal(0, 0.05, (rows, 6))
    for j in (0, 1, 3):
        x[:odd, j] = rng.permutation(x[:, j])[:odd]
    table = pl.DataFrame({f"m{i}": x[:, i] for i in range(6)})
    return table.with_columns(
        id=pl.int_range(rows),
        side=pl.when(pl.col("m2") > 0).then(pl.lit("right")).otherwise(pl.lit("left")),
        broken=pl.when(pl.int_range(rows) < odd).then(pl.lit("yes")).otherwise(pl.lit("no")),
    )


@pytest.fixture
def plant(torch, tmp_path):
    p = lc.create(tmp_path / "plant", task="analysis")
    curved().write_parquet(tmp_path / "parts.parquet")
    p.add(tmp_path / "parts.parquet")
    p.roles("parts", id="id")
    return p


def test_rows_that_do_not_follow_the_others_are_found_beside_two_simpler_methods(plant, tmp_path):
    run = plant.find_unusual(
        "parts", method="autoencoder", params=QUICK, handle="20/1000", known="broken=yes"
    )
    known, beside = run["known"], {b["method"]: b for b in run["result"]["beside"]}
    assert set(beside) == {"distance", "isolation_forest"}
    assert known["found"] >= 15 and known["found"] > max(b["found"] for b in beside.values())
    assert any("also flagged by" in n for n in run["notes"]) and not any(
        "Prefer it" in n for n in run["notes"]
    )
    top = run["result"]["top"][0]
    assert top["reasons"][0]["column"] in {"m0", "m1", "m2", "m3", "m4", "m5", "side"}

    # One row alone, a file, a version over HTTP and the exported folder give the same answers.
    new = curved(200, 10, seed=1).drop("broken")
    new.write_csv(tmp_path / "new.csv")
    plant.predict(run, tmp_path / "new.csv", tmp_path / "said.csv", output="both", reasons=1)
    said = pl.read_csv(tmp_path / "said.csv")
    plant.register(run, "odd")
    web = TestClient(create_app(registry.resolve(plant.store, "odd@1")))
    for i, row in enumerate(new.head(3).to_dicts()):
        one = web.post("/v1/predict", json={"rows": [row]}).json()["predictions"][0]
        assert one["unusual_score"] == said["unusual_score"][i]
    plant.export(run, tmp_path / "exported", score_table="parts", output="both")
    done = execute(tmp_path / "exported")
    assert done.returncode == 0, done.stdout + done.stderr


def test_a_simpler_method_that_does_as_well_is_preferred(torch, tmp_path):
    rng = np.random.default_rng(0)
    x = rng.normal(size=(600, 2)) @ rng.normal(size=(2, 6)) + rng.normal(0, 0.3, (600, 6))
    x[:6] *= 6
    table = pl.DataFrame({f"m{i}": x[:, i] for i in range(6)}).with_columns(bad=pl.int_range(600) < 6)
    table.write_parquet(tmp_path / "t.parquet")
    p = lc.create(tmp_path / "p", task="analysis")
    p.add(tmp_path / "t.parquet")
    run = p.find_unusual("t", method="autoencoder", params=QUICK, known="bad=true")
    assert any("Prefer it here" in n for n in run["notes"])
    assert any("3 numbers through instead of 8" in n for n in run["notes"])


def test_a_drawn_network_can_do_it(plant):
    wide = {
        "nodes": [
            {"id": "a", "kind": "input"},
            {"id": "b", "kind": "dense", "settings": {"units": 30}},
            {"id": "output", "kind": "output"},
        ],
        "edges": [["a", "b"], ["b", "output"]],
    }
    plant.save_network("wide", wide)
    run = plant.find_unusual("parts", method="autoencoder", params={"network": "wide", "max_epochs": 3})
    assert run["spec"]["params"]["network"] == "wide@1" and list(run["spec"]["networks"]) == ["wide@1"]
    assert any("can copy rows" in n for n in run["notes"])
    narrow = pn.squeezed(2, [16])
    state = [{"name": f"m{i}", "kind": "number", "how": None} for i in range(8)]
    assert pn.narrowest(narrow, state) == 2
    beside = {**narrow, "nodes": [*narrow["nodes"], {"id": "j", "kind": "join"}]}
    beside["edges"] = [e for e in narrow["edges"] if e[1] != "output"]
    beside["edges"] += [["out_3", "j"], ["row", "j"], ["j", "output"]]  # a way around the middle
    assert pn.narrowest(beside, state) == 8


@pytest.mark.parametrize("kind", ["swap", "blank"])
def test_noise_hides_values_only_while_it_learns(torch, kind):
    rows = torch.arange(4000.0).reshape(1000, 4) + 1
    at, dice = torch.arange(0, 1000, 2), torch.Generator().manual_seed(0)
    shown = pn._noisy(torch, rows, at, {"noise": 0.3, "noise_kind": kind}, dice)
    hidden = shown != rows[at]
    assert 0.25 < float(hidden.float().mean()) < 0.35
    if kind == "blank":
        assert bool((shown[hidden] == 0).all())
    else:  # from the same column of another row
        assert bool(((shown - 1) % 4 == torch.arange(4)).all())
    assert pn._noisy(torch, rows, at, {"noise": 0, "noise_kind": kind}, dice) is not None


def test_histories_that_run_another_way_are_found(torch, tmp_path):
    rng = np.random.default_rng(0)
    rows, moments = 900, 10
    start = rng.uniform(0, 6, (rows, 1))
    speed = np.sin(start + np.arange(moments) * 0.7) + rng.normal(0, 0.05, (rows, moments))
    speed[:15] = rng.permuted(speed[:15], axis=1)  # the same values in another order
    table = pl.DataFrame({f"speed_back_{k + 1}": speed[:, k] for k in range(moments)})
    table = table.with_columns(odd=pl.int_range(rows) < 15)
    table.write_parquet(tmp_path / "t.parquet")
    p = lc.create(tmp_path / "p", task="analysis")
    p.add(tmp_path / "t.parquet")
    run = p.find_unusual("t", method="autoencoder", params=QUICK, handle="17/1000", known="odd=true")
    steps = json.loads((p.store.path / "runs" / run["id"] / "model.json").read_text())["model"]["network"]
    assert "recurrent" in {s["kind"] for s in steps["steps"]}
    assert run["known"]["found"] >= 10


def test_numbered_columns_are_readings_only_when_somebody_says_so(torch):
    rows = np.random.default_rng(0).normal(size=(60, 4))
    kinds = {}
    for stem in ("V", "speed_back_"):
        table = pl.DataFrame({f"{stem}{i + 1}": rows[:, i] for i in range(4)})
        for way in ("auto", "yes", "no"):
            spec = {
                "task": "anomaly", "model": "autoencoder", "features": table.columns, "share": 0.1, "seed": 1,
                "threads": 1, "params": {"max_epochs": 1, "over_time": way}, "prep": core.check_prep({}),
            }  # fmt: skip
            steps = core.fit_patterns(table, spec)["model"]["network"]["steps"]
            kinds[stem, way] = any(s["kind"] == "recurrent" for s in steps)
    named = {**spec, "features": ["age", "size"], "params": {"over_time": "yes"}}
    with pytest.raises(PipelineError, match="end in a number"):
        core.fit_patterns(pl.DataFrame({"age": rows[:, 0], "size": rows[:, 1]}), named)
    assert kinds == {(stem, way): way == "yes" or (way == "auto" and stem != "V") for stem, way in kinds}


def test_wrong_settings_are_named(plant):
    for params, words in (
        ({"over_time": "maybe"}, "auto, yes, no"),
        ({"layers": "64, x"}, "one to six whole numbers"),
        ({"middle": 0}, "middle must be"),
        ({"noise": 0.95}, "noise must be"),
        ({"noise_kind": "salt"}, "swap, blank"),
        ({"network": "none"}, "none"),
    ):
        with pytest.raises(PipelineError, match=words):
            plant.find_unusual("parts", method="autoencoder", params=params)


def test_a_damaged_network_is_refused(plant):
    run = plant.find_unusual("parts", method="autoencoder", params={"max_epochs": 2, "layers": "8"})
    fitted = json.loads((plant.store.path / "runs" / run["id"] / "model.json").read_text())
    width = len(core.prep_names(fitted["prep"]))
    _check_model(fitted["model"], width)
    fitted["model"]["usual"] = fitted["model"]["usual"][1:]
    with pytest.raises(ValueError):
        _check_model(fitted["model"], width)


def halves(rows=300, seed=0):
    """A target that hangs on what many columns have in common, and few rows to learn it from."""
    rng = np.random.default_rng(seed)
    hidden = rng.normal(size=(rows, 3))
    x = np.tanh(hidden @ rng.normal(size=(3, 12))) + rng.normal(0, 0.2, (rows, 12))
    table = pl.DataFrame({f"c{i}": x[:, i] for i in range(12)})
    return table.with_columns(
        town=pl.Series(np.where(hidden[:, 0] > 0, "Rome", "Lima")),
        y=pl.Series(np.sin(2 * hidden[:, 0]) + hidden[:, 1] * hidden[:, 2]),
    )


def test_learning_the_rows_first_changes_where_the_training_begins(torch, tmp_path):
    halves().write_parquet(tmp_path / "t.parquet")
    p = lc.create(tmp_path / "p", task="regression")
    p.add(tmp_path / "t.parquet")
    p.roles("t", y="target")
    p.split("t", folds=3)
    for name in ("simple", "attention"):
        p.save_network(name, p.network(name))
        params = {"network": name, "max_epochs": 8}
        if name == "simple":
            params["output.members"] = 3
        plain = p.train("custom_network", params=params)
        first = p.train("custom_network", params={**params, "rebuild_first": 15, "noise_kind": "blank"})
        again = p.train("custom_network", params={**params, "rebuild_first": 15, "noise_kind": "blank"})
        assert first["summary"] == again["summary"] != plain["summary"]
    p.predict(first, tmp_path / "t.parquet", tmp_path / "said.csv")
    for wrong in ({"rebuild_first": -1}, {"noise": 1}, {"noise_kind": "salt"}):
        with pytest.raises(PipelineError):
            core.check_model("custom_network", "regression", {"network": "simple", **wrong})


def test_the_target_is_not_looked_at_and_frozen_blocks_stay(torch):
    graph = {
        "nodes": [
            {"id": "a", "kind": "input"},
            {"id": "b", "kind": "dense", "settings": {"units": 6, "learns": "no"}},
            {"id": "c", "kind": "dense", "settings": {"units": 6}},
            {"id": "output", "kind": "output"},
        ],
        "edges": [["a", "b"], ["b", "c"], ["c", "output"]],
    }
    state = [{"name": f"m{i}", "kind": "number", "how": None} for i in range(4)]
    steps = pn.measure(pn.take_apart(graph), pn.matrix_inputs(state), 1)
    rows = torch.randn(200, 4, generator=torch.Generator().manual_seed(0))
    weights = pn._start_weights(torch, steps, 1)
    before = [{k: v.clone() for k, v in own.items()} for own in weights]
    weights[2] = {k: v.requires_grad_(True) for k, v in weights[2].items()}
    weights[3] = {k: v.requires_grad_(True) for k, v in weights[3].items()}
    spec = {"params": {"learning_rate": 0.01, "optimizer": "adamw"}, "seed": 1}
    told = []
    parts = {0: [*weights[2].values(), *weights[3].values()]}
    pn._rebuild_first(torch, spec, steps, weights, parts, rows, 32, 5, lambda *said: told.append(said))
    same = [all(torch.equal(v, b[k]) for k, v in own.items()) for own, b in zip(weights, before, strict=True)]
    assert same == [True, True, False, True]
    assert [t[:3] for t in told] == [("rebuilding", i, 5) for i in range(1, 6)] and told[-1][3] < told[0][3]


def test_the_middle_becomes_columns_of_the_preparation(torch, tmp_path):
    halves(500).write_parquet(tmp_path / "t.parquet")
    p = lc.create(tmp_path / "p", task="regression")
    p.add(tmp_path / "t.parquet")
    p.roles("t", y="target")
    p.split("t", folds=3)
    prep = {"squeeze": 4, "squeeze_layers": 16, "squeeze_rounds": 20}
    shown = p.preview_prep("ridge", prep)["squeezed"]
    assert shown["columns"] == 4 and {c["column"] for c in shown["inputs"]} == set(halves().columns) - {"y"}
    assert sum(c["share"] for c in shown["inputs"]) == pytest.approx(1)
    run = p.train("ridge", prep=prep)
    folder = p.store.path / "runs" / run["id"]
    fitted = json.loads((folder / "model.json").read_text())
    assert (folder / "portable_network.py").is_file() and run["spec"]["prep"]["squeeze_layers"] == "16"
    names = core.prep_names(fitted["prep"])
    assert [n for n in names if n.startswith("squeezed")] == [f"squeezed {i}" for i in range(1, 5)]
    rows = halves(50, seed=3)
    whole, _ = core.apply_prep(rows, fitted["prep"])
    for i in (0, 17, 49):  # a row gets the same numbers alone
        np.testing.assert_array_equal(core.apply_prep(rows[i], fitted["prep"])[0][0], whole[i])
    assert np.abs(whole[:, -4:].mean(axis=0)).max() < 1 and 0.3 < whole[:, -4:].std() < 3
    row = p.explain_row(run, row=5)
    assert {c["feature"] for c in row["contributions"]} == set(run["spec"]["features"])
    p.export(run, tmp_path / "exported", score_table="t")
    done = execute(tmp_path / "exported")
    assert done.returncode == 0, done.stdout + done.stderr
    fitted["prep"][-1]["layers"][0]["shift"].pop()
    with pytest.raises(PipelineError, match="damaged"):
        check_fitted(fitted)
    for wrong in (
        {"squeeze": 101},
        {"squeeze_layers": ""},
        {"squeeze_noise": 1},
        {"columns": {"c0": {"squeeze": 2}}},
    ):
        with pytest.raises(PipelineError):
            core.check_prep(wrong)
