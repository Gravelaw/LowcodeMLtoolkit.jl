"""Would more rows help: which rows each step learns from, what the last doubling says, and every door."""

import importlib.util
import json
import os

import numpy as np
import polars as pl
import pytest

import lowcodeml as lc
from lowcodeml import more_rows, store_files, training
from lowcodeml import portable as core
from lowcodeml.portable import PipelineError


def made(folder, rows, curved=True, task="regression", seed=0, name="p"):
    rng = np.random.default_rng(seed)
    x = rng.normal(size=(rows, 5))
    y = (3 * np.sin(2 * x[:, 0]) + x[:, 1] * x[:, 2] if curved else x[:, 0]) + rng.normal(size=rows)
    df = pl.DataFrame({**{f"x{i}": x[:, i] for i in range(5)}, "y": y, "day": np.arange(rows)})
    df = df.with_columns(who=pl.Series(rng.integers(0, rows // 5, rows)))
    if task == "classification":
        df = df.with_columns(y=pl.when(pl.col("y") > 0).then(pl.lit("yes")).otherwise(pl.lit("no")))
    df.write_csv(folder / f"{name}.csv")
    p = lc.create(folder / name, task=task)
    p.add(folder / f"{name}.csv", "t")
    p.roles("t", y="target", day="ignore", who="ignore")
    return p


QUICK = {"n_estimators": 60, "learning_rate": 0.1}


def test_a_curved_answer_wants_more_rows_and_a_straight_one_does_not(tmp_path, monkeypatch):
    p = made(tmp_path, 900)
    p.split("t")
    run = p.train("lightgbm", params=QUICK)
    read, opened = store_files.read, []
    monkeypatch.setattr(
        store_files, "read", lambda path, *more: opened.append(path.stem) or read(path, *more)
    )
    found = p.more_rows(run)
    assert opened and "test" not in opened
    assert found["verdict"] == "helps" and "More rows would probably help" in found["sentence"]
    rows = [s["rows"] for s in found["steps"]]
    assert rows == sorted(rows) and rows[-1] == round(p.runs()[-1]["rows"] * 0.8) if "rows" in run else True
    assert found["steps"][-1]["mean"] == pytest.approx(run["summary"][run["metric"]]["mean"])
    opened.clear()
    assert p.more_rows(run) == found and not opened  # kept
    assert p.more_rows(run, again=True)["steps"] == found["steps"]

    plain = made(tmp_path, 3000, curved=False, name="plain")
    plain.split("t")
    found = plain.more_rows(plain.train("ridge"))
    assert found["verdict"] == "hardly" and "Better columns" in found["sentence"]


def test_groups_stay_whole_and_time_keeps_the_newest(tmp_path):
    p = made(tmp_path, 800)
    for role, column, kept in (("group", "who", "groups"), ("time", "day", "newest")):
        p.roles("t", who="ignore", day="ignore")
        p.roles("t", **{column: role})
        p.split("t", role)
        split = training.get_split(p.store)
        df = store_files.read(p.store.path / "splits" / split["id"] / "dev")
        masks = core.fold_masks(df[core.FOLD].to_numpy(), split["settings"])
        units, newest = more_rows._units(df, split["settings"])
        draws = more_rows._draws(df, masks, 0.5, units, newest, 1, None)
        for draw in draws:
            for keep, (train, _) in zip(draw, masks, strict=True):
                assert not (keep & ~train).any()
                inside, outside = df.filter(keep)[column], df.filter(train & ~keep)[column]
                assert abs(len(inside) - len(outside)) < 0.2 * train.sum()
                if role == "group":
                    assert not set(inside) & set(outside)
                else:
                    assert inside.min() > outside.max()
        if role == "group":
            assert not (draws[0][0] & draws[1][0]).any()
        assert p.more_rows(p.train("ridge"))["kept"] == kept


def test_too_few_rows_or_outcomes_and_what_is_refused(tmp_path):
    p = made(tmp_path, 60)
    p.split("t")
    found = p.more_rows(p.train("ridge"))
    assert found["verdict"] == "few" and len(found["steps"]) == 1
    json.dumps(found)
    with pytest.raises(PipelineError, match="learns nothing"):
        p.more_rows(p.train("baseline"))


def verdict_of(half, whole, simple=2.0, kept="random"):
    steps = [
        {"share": s, "rows": int(1000 * s), "mean": float(np.mean(v)), "sd": 0.1, "folds": v}
        for s, v in ((0.5, half), (1.0, whole))
    ]
    found = {"steps": steps, "metric": "rmse", "higher_is_better": False, "simple": simple, "kept": kept}
    spec = {"task": "regression", "metric": "rmse", "classes": None}
    return more_rows._judged(found, spec, "time" if kept == "newest" else "random")["verdict"]


def test_the_verdicts():
    whole = [1.00, 1.02, 0.98, 1.01, 0.99]
    up = lambda *by: [v + b for v, b in zip(whole, by, strict=True)]  # noqa: E731
    assert verdict_of(up(0.3, 0.31, 0.29, 0.3, 0.32), whole) == "helps"
    assert verdict_of(up(0.02, 0.3, 0.05, 0.4, 0.1), whole) == "may"
    assert verdict_of(up(0.01, 0.0, 0.01, 0.005, 0.0), whole) == "hardly"
    assert verdict_of(up(-0.2, 0.3, 0.1, -0.1, 0.2), whole) == "unclear"
    assert verdict_of(up(0.3, 0.31, 0.29, 0.3, 0.32), whole, kept="newest") == "helps"
    assert verdict_of(up(-0.3, -0.31, -0.29, -0.3, -0.32), whole, kept="newest") == "older_hurt"


@pytest.mark.parametrize("model", ["xgboost", "neural_network", "stack", "custom_network"])
def test_any_kind_of_model(tmp_path, model):
    if model == "custom_network" and not importlib.util.find_spec("torch"):
        pytest.skip("needs PyTorch")
    p = made(tmp_path, 500, task="classification")
    p.split("t", folds=3)
    params = {
        "xgboost": {"n_estimators": 20},
        "neural_network": {"max_epochs": 20},
        "stack": {"models": ["logistic", "xgboost"], "xgboost.n_estimators": 10},
        "custom_network": {"max_epochs": 3},
    }[model]
    if model == "custom_network":
        from lowcodeml import networks

        p.save_network("own", networks.template("eight"))
        params["network"] = "own"
    found = p.more_rows(p.train(model, params=params))
    assert found["verdict"] in more_rows.HEADINGS and found["steps"][-1]["share"] == 1


def test_every_door_tells_it(tmp_path, capsys):
    from lowcodeml.cli import main
    from lowcodeml.report import finding_of

    p = made(tmp_path, 600, curved=False)
    p.split("t")
    p.train("ridge")
    assert main(["more-rows", "--project", str(p.store.path), "1"]) == 0
    said = capsys.readouterr().out
    assert "rows to learn from" in said and "of the same kind" in said
    kept = finding_of(p.store, "would_more_rows_help", {"run": "0001"})
    assert len(kept["rows"]) == 4 and kept["request"]["action"] == "would_more_rows_help"


pytest.importorskip("playwright")
from playwright.sync_api import expect  # noqa: E402
from test_ui import page, workbench  # noqa: E402, F401


def test_on_the_page(page, workbench, tmp_path):  # noqa: F811
    from conftest import PATIENCE

    (tmp_path / "projects").mkdir(exist_ok=True)
    p = made(tmp_path / "projects", 600, name="one")
    p.split("t")
    run = p.train("lightgbm", params=QUICK)
    page.goto(workbench)
    expect(page.get_by_role("link", name="one").first).to_be_visible()
    page.evaluate(f"location.hash = '#/one/model?run={run['id']}'")
    part = page.locator("[data-does='more-rows']")
    part.get_by_role("button", name="Find out").click()
    expect(part.get_by_text("rows to learn from")).to_be_visible(timeout=PATIENCE * 1000)
    if folder := os.environ.get("ITHAX_PICTURES"):
        part.screenshot(path=f"{folder}/more_rows.png")
    page.reload()
    expect(part.get_by_text("rows to learn from")).to_be_visible(timeout=PATIENCE * 1000)
