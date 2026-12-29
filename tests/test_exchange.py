"""A trained network in other programs: PyTorch code with its weights, and an ONNX file."""

import json
import os
import subprocess
import sys
from pathlib import Path

import numpy as np
import polars as pl
import pytest
from test_networks import every_setting, prepared, several, trained
from test_past_network import patches, project
from test_sequences import every_setting as every_reading
from test_sequences import trained as trained_in_order

import lowcodeml as lc
from lowcodeml import exchange, networks
from lowcodeml import portable as core
from lowcodeml import portable_network as pn
from lowcodeml.portable import PipelineError


@pytest.fixture
def onnx(torch):
    """Skips without the packages that write ONNX files, unless they have to be there."""
    if why := exchange.onnx_missing():
        if os.environ.get("LOWCODEML_NEED_TORCH"):
            pytest.fail(why)
        pytest.skip(why)


def the_same(torch, fitted):
    """The code with the weights of a trained network, against the app."""
    model, code = fitted["model"], exchange.code_for(fitted)
    x = exchange.made_up_rows(fitted)
    with torch.no_grad():
        net = exchange.module_of(torch, fitted, code)
        said = exchange.answers_of(torch, net, model)(torch.tensor(x)).numpy()
    ours = pn.predict(model, x, whole=pn.gives_range(model))
    np.testing.assert_allclose(said, ours.reshape(said.shape), rtol=1e-6, atol=1e-6 * np.abs(ours).max())
    return net


@pytest.mark.parametrize("kind", ["numbers", "two", "three"])
def test_the_code_takes_the_weights_of_every_block(torch, kind):
    for graph in (every_setting(), several(every_setting())):
        the_same(torch, trained(graph, kind, max_epochs=2)[1])


@pytest.mark.parametrize(
    "name", [n for n, t in networks.TEMPLATES.items() if t.get("needs") in (None, "both")]
)
def test_the_code_takes_the_weights_of_every_ready_made_network(torch, name):
    the_same(torch, trained(networks.template(name), "two", max_epochs=2)[1])


@pytest.mark.parametrize("members", [1, 3])
def test_the_code_takes_the_weights_of_readings_in_order(torch, members):
    graph = every_reading()
    graph["nodes"][-1]["settings"]["members"] = members
    the_same(torch, trained_in_order(graph)[1])


def test_a_network_without_a_shift_in_its_answer_keeps_where_the_target_lies(torch):
    graph = networks.template("simple")
    graph["nodes"][-1]["settings"]["bias"] = "no"
    net = the_same(torch, trained(graph, "numbers", max_epochs=2)[1])
    assert net.output.bias is not None


@pytest.mark.parametrize("loss", ["range", "poisson"])
def test_ranges_and_logarithms_come_out_as_in_the_app(torch, loss):
    graph = networks.template("eight")
    graph["nodes"][-1]["settings"]["loss"] = loss
    df, spec = prepared("numbers")
    df = df.with_columns(pl.col(spec["target"]).abs())
    params = core.check_model("custom_network", "regression", {"network": "n@1", "max_epochs": 2})
    spec |= {"labels": None, "features": ["a", "b", "team"], "prep": {}, "model": "custom_network", "params": params,
             "networks": {"n@1": graph}, "threshold": 0.5, "log_target": False, "seed": 1, "threads": 1}  # fmt: skip
    the_same(torch, core.fit_pipeline(df, spec))


@pytest.fixture
def churn(tmp_path):
    dice = np.random.default_rng(3)
    age, team = dice.normal(40, 10, 300), dice.choice(["red", "green", "blue"], 300)
    left = (age + 8 * (team == "red") + dice.normal(0, 5, 300) > 45).astype(int)
    table = pl.DataFrame({"age": age, "team": team, "left": left, "spent": np.exp(age / 20)})
    table = table.with_columns(age=pl.when(pl.int_range(300) % 17 == 0).then(None).otherwise("age"))
    table.write_csv(tmp_path / "t.csv")

    def make(task, target, **settings):
        p = lc.create(tmp_path / task, task=task)
        p.add(tmp_path / "t.csv")
        p.roles("t", **{target: "target"})
        p.split("t", folds=3)
        p.save_network("mine", networks.template("simple"))
        return p, p.train("custom_network", params={"network": "mine", "max_epochs": 5}, **settings)

    return make


@pytest.mark.parametrize(
    "task, target, settings",
    [("classification", "left", {"calibrate": "yes"}), ("regression", "spent", {"target_scale": "log"})],
)
def test_the_folder_answers_for_new_rows_like_the_app(torch, churn, tmp_path, task, target, settings):
    p, run = churn(task, target, **settings)
    made = p.export(run, format="pytorch")
    folder = Path(made["path"])
    assert folder.name == f"run-{run['id']}-pytorch"
    assert {"network.py", "weights.npz", "check.py", "answers.py", "learn.py", "README.md"} <= set(
        made["files"]
    )

    def python(*args):
        done = subprocess.run(
            [sys.executable, *map(str, args)], cwd=folder, capture_output=True, text=True, encoding="utf-8"
        )
        assert done.returncode == 0, done.stderr
        return done.stdout

    assert "largest difference" in python("check.py")
    rows = tmp_path / "new.csv"
    old = pl.read_csv(tmp_path / "t.csv").drop(target).head(40)
    strange = old.head(2).with_columns(age=pl.Series([None, 30.0]), team=pl.Series(["never seen", None]))
    old.vstack(strange).write_csv(rows)
    python("answers.py", rows, folder / "answers.csv")
    p.predict(run, rows, tmp_path / "ours.csv", output="both")
    theirs, ours = pl.read_csv(folder / "answers.csv"), pl.read_csv(tmp_path / "ours.csv")
    assert theirs.columns == ours.columns and theirs.height == 42
    for column in ours.columns:
        np.testing.assert_allclose(theirs[column], ours[column], rtol=1e-6)
    # And it goes on learning.
    assert "Before" in python("learn.py", tmp_path / "t.csv")
    python("answers.py", rows, folder / "later.csv", folder / "weights-new.npz")


def test_a_forecast_gives_its_network(torch, tmp_path):
    p = project(tmp_path)
    p.save_network("pieces", patches(3))
    run = p.train("custom_network", params={"network": "pieces", "max_epochs": 2, "lags": 28})
    made = p.export(run, format="pytorch")
    assert "network.py" in made["files"] and "answers.py" not in made["files"]


def test_an_onnx_file_answers_like_the_app(onnx, churn):
    import onnxruntime

    p, run = churn("classification", "left", calibrate="yes")
    made = p.export(run, format="onnx")
    folder = Path(made["path"])
    assert set(made["files"]) == {"network.onnx", "network.json", "README.md"}
    about = json.loads((folder / "network.json").read_text(encoding="utf-8"))
    assert about["output"]["means"] == "the chance of 1" and "corrects the chances" in about["after"][0]
    assert about["columns"][0]["name"] == "age"
    fitted = json.loads((p.store.path / "runs" / run["id"] / "model.json").read_text(encoding="utf-8"))
    x = exchange.made_up_rows(fitted)
    reader = onnxruntime.InferenceSession(folder / "network.onnx", providers=["CPUExecutionProvider"])
    for rows in (x, x[:7]):
        [said] = reader.run(None, {"columns": rows.astype(np.float32)})
        np.testing.assert_allclose(said[:, 0], pn.predict(fitted["model"], rows), atol=1e-5)


@pytest.mark.parametrize("what", ["every setting", "readings", "forecast"])
def test_every_block_fits_into_an_onnx_file(onnx, tmp_path, what):
    if what == "forecast":
        p = project(tmp_path)
        p.save_network("pieces", patches(3))
        run = p.train("custom_network", params={"network": "pieces", "max_epochs": 1, "lags": 28})
        made = p.export(run, format="onnx")
        assert "network.onnx" in made["files"]
        return
    fitted = (
        trained(every_setting(), "three", max_epochs=1)[1]
        if what == "every setting"
        else trained_in_order(every_reading())[1]
    )
    folder = tmp_path / "runs" / "0001"
    folder.mkdir(parents=True)
    (folder / "model.json").write_text(json.dumps(fitted), encoding="utf-8")

    class Store:
        path = tmp_path

    # It compares its answers with those of the app before it keeps the file.
    assert "network.onnx" in exchange.write_onnx(Store, {"id": "0001", "label": "x"}, tmp_path / "out")


def test_what_is_no_network_stays_a_project(churn, torch):
    p, _ = churn("classification", "left")
    run = p.train("logistic")
    with pytest.raises(PipelineError, match="not a drawn network"):
        p.export(run, format="onnx")
    with pytest.raises(PipelineError, match="format must be one of"):
        p.export(run, format="pdf")
