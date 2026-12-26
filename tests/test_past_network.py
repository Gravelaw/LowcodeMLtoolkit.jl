"""Networks over the whole past: the ready-made one, and drawings with past values and what is known in advance."""

import itertools
import json

import numpy as np
import polars as pl
import pytest
from test_known_ahead import promotions

import lowcodeml as lc
from lowcodeml import networks
from lowcodeml import portable_forecast as pf
from lowcodeml import portable_network as pn
from lowcodeml.portable import PipelineError

QUICK = {"max_epochs": 4, "units": 16}


def project(folder, df=None, **split):
    (promotions(4, 200, 7) if df is None else df).write_csv(folder / "sales.csv")
    p = lc.create(folder / "p", task="forecasting")
    p.add(folder / "sales.csv")
    p.roles(
        "sales", sales="target", day="time", shop="group", promo="ahead", visitors="until_now", kind="fixed"
    )
    p.split("sales", horizon=7, folds=2, **split)
    return p


def fitted_of(p, run):
    return json.loads((p.store.path / "runs" / run["id"] / "model.json").read_text())


def test_it_learns_season_and_plan(tmp_path, torch):
    p = project(tmp_path, promotions(6, 300, 7))
    run = p.train("past_network", params={"max_epochs": 40})
    assert run["summary"]["mase"]["mean"] < 0.75 * run["baseline"]["mase"]["mean"]
    assert run["learning"]["best"] > 1
    named = {r["feature"] for r in run["explanation"]["permutation"]}
    assert {"recent values", "the calendar", "promo", "visitors", "kind"} <= named
    # Another plan gives another forecast, and an export repeats this one.
    plain = p.forecast(run, tmp_path / "sales.csv")
    assert (
        plain["sales"] - p.forecast(run, tmp_path / "sales.csv", plan={"promo": 1})["sales"]
    ).abs().max() > 1
    p.export(run, tmp_path / "exported", score_table="sales")
    from test_export import execute

    done = execute(tmp_path / "exported")
    assert done.returncode == 0, done.stdout + done.stderr
    again = pl.read_csv(tmp_path / "exported" / "predictions.csv")
    np.testing.assert_allclose(again["sales"], plain["sales"], rtol=1e-9)


def test_the_same_seed_gives_the_same_file_and_several_are_averaged(tmp_path, torch):
    p = project(tmp_path)
    one, two = (fitted_of(p, p.train("past_network", params=QUICK)) for _ in range(2))
    assert one["model"]["steps"] == two["model"]["steps"]
    both = fitted_of(p, p.train("past_network", params={**QUICK, "seeds": 2}))
    assert both["model"]["steps"] == one["model"]["steps"] and len(both["model"]["others"]) == 1
    other = {**one, "model": {**one["model"], **both["model"]["others"][0]}}
    df = pl.read_csv(tmp_path / "sales.csv", try_parse_dates=True)
    said = [pf.forecast(f, pf.build_panel(df, f["spec"]["split"], "sales"))[0] for f in (one, other, both)]
    np.testing.assert_allclose((said[0] + said[1]) / 2, said[2])


def test_later_values_change_no_forecast(tmp_path, torch):
    p = project(tmp_path)
    fitted = fitted_of(p, p.train("past_network", params=QUICK))
    settings, df = fitted["spec"]["split"], pl.read_csv(tmp_path / "sales.csv", try_parse_dates=True)
    panel = pf.build_panel(df, settings, "sales")
    end = panel["first"] + 150
    early = pf.cut(panel, end)
    changed = {**panel, "y": panel["y"].copy()}
    changed["y"][:, 151:] *= 5
    x = changed["known"]["visitors"]["x"] = panel["known"]["visitors"]["x"].copy()
    x[:, 151:] = 99_999
    np.testing.assert_array_equal(pf.forecast(fitted, early)[0], pf.forecast(fitted, pf.cut(changed, end))[0])
    # The rows it learns from hold nothing from after their start either.
    at = np.zeros(4, int) + 100
    one = pf.stretches(panel, settings, fitted["model"], np.arange(4), at)[0]
    np.testing.assert_array_equal(one, pf.stretches(early, settings, fitted["model"], np.arange(4), at)[0])


def test_the_drawing_gives_the_numbers_of_the_model(tmp_path, torch):
    p = project(tmp_path)
    ready = p.train("past_network", params={"max_epochs": 4})
    p.save_network("whole", p.network("whole_past"))
    drawn = p.train("custom_network", params={"network": "whole", "max_epochs": 4})
    assert drawn["summary"] == ready["summary"]
    assert drawn["network"]["layers"]


@pytest.mark.parametrize("name", ["whole_past", "straight_lines", "trend_and_rest"])
def test_every_example_answers_without_pytorch(tmp_path, torch, name):
    p = project(tmp_path)
    p.save_network("mine", p.network(name))
    said = p.check_network("mine")
    assert (
        said["ready"]
        and said["table"]["outputs"] == 7
        and not [x for x in said["problems"] if x["level"] == "error"]
    )
    run = p.train("custom_network", params={"network": "mine", "max_epochs": 3})
    model = fitted_of(p, run)["model"]
    x = np.random.default_rng(0).normal(size=(50, model["width"])).astype(np.float32)
    weights = [{k: torch.tensor(pn._unpack(v)) for k, v in s["weights"].items()} for s in model["steps"]]
    with torch.no_grad():
        there = pn._forward(torch, model["steps"], weights, torch.tensor(x, dtype=torch.float64), False)
    assert there.shape == (50, 7)
    np.testing.assert_allclose(pn.predict(model, x), there.numpy(), atol=1e-6)
    # The code that is shown builds the same network.
    space = {}
    exec(p.network_code("mine"), space)
    assert space["Network"]()(torch.tensor(x)).shape == (50, 7)


def patches(members=1):
    """Pieces of the past that look at each other, with several members."""
    bend = {"activation": "leaky_relu", "slope": 0.3} if members == 1 else {"activation": "elu", "alpha": 1.7}
    nodes = [("past", "readings", {"part": "past"}), ("weeks", "cut", {"length": 7}), ("dense_1", "dense", {"units": 16}),
             ("attention_1", "attention", {"heads": 2, "order": "learned"}), ("smooth", "neighbours", {"window": 3}),
             ("row", "pool", {"how": "all"}), ("periods", "per_step", {"size": 4, **bend, "bias": "no", "start": "he", "penalty": 3.0, "speed": 0.5}),
             ("output", "output", {"members": members})]  # fmt: skip
    ids = [n[0] for n in nodes]
    return {
        "nodes": [{"id": i, "kind": k, "settings": s} for i, k, s in nodes],
        "edges": [list(e) for e in itertools.pairwise(ids)],
    }


def test_the_example_leaves_no_setting_out():
    seen = {(n["kind"], k) for m in (1, 3) for n in patches(m)["nodes"] for k in n["settings"]}
    every = {(kind, k) for kind in ("per_step", "cut", "neighbours") for k in pn.BLOCKS[kind]["settings"]}
    assert every - seen == {("per_step", "learns")}


@pytest.mark.parametrize("members", [1, 3])
def test_pieces_of_the_past(tmp_path, torch, members):
    p = project(tmp_path)
    graph = patches(members)
    p.save_network("pieces", graph)
    run = p.train("custom_network", params={"network": "pieces", "max_epochs": 2, "lags": 28})
    model = fitted_of(p, run)["model"]
    x = np.random.default_rng(0).normal(size=(9, model["width"]))
    weights = [{k: torch.tensor(pn._unpack(v)) for k, v in s["weights"].items()} for s in model["steps"]]
    with torch.no_grad():
        there = pn._forward(
            torch, model["steps"], weights, torch.tensor(x).repeat_interleave(members, 0), False
        )
    np.testing.assert_allclose(pn.predict(model, x), there.reshape(9, members, 7).mean(1).numpy(), atol=1e-9)
    # With the usual number of past values, 24, there are no whole weeks. The builder offers one that fits.
    said = p.check_network(graph)
    assert not said["ready"] and "cannot be cut into lines of 7" in said["problems"][0]["text"]
    assert said["problems"][0]["fix"]["value"] == 6


def test_what_does_not_fit_is_said_in_words(tmp_path, torch):
    p = project(tmp_path, promotions(1, 60, 7))
    with pytest.raises(PipelineError, match="Use exponential smoothing"):
        p.train("past_network", params=QUICK)
    # A drawing for whole series in a table with one answer per row.
    pl.DataFrame({"a": range(100), "b": range(100)}).write_csv(tmp_path / "t.csv")
    q = lc.create(tmp_path / "q", task="regression")
    q.add(tmp_path / "t.csv")
    q.roles("t", b="target")
    q.split("t")
    for name in ("whole_past", "straight_lines"):
        said = q.check_network(networks.template(name))
        assert not said["ready"] and "whole series" in said["problems"][0]["text"]


def test_a_loss_for_amounts_is_refused(tmp_path, torch):
    p = project(tmp_path)
    graph = p.network("straight_lines")
    next(n for n in graph["nodes"] if n["id"] == "output")["settings"]["loss"] = "poisson"
    p.save_network("mine", graph)
    with pytest.raises(PipelineError, match="average of 0"):
        p.train("custom_network", params={"network": "mine"})
