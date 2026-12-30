"""A search that begins with the best settings of an earlier run."""

import pytest
from conftest import PATIENCE

import lowcodeml as lc
from lowcodeml.portable import PipelineError

QUICK = {"params": {"n_estimators": 15}}


@pytest.fixture
def one(csv, tmp_path):
    p = lc.create(tmp_path / "projects" / "one", task="classification")
    for name in ("people", "again"):
        p.add(csv, name)
        p.roles(name, left="target", id="id", branch="ignore", day="ignore")
        p.split(name, seed=1 if name == "again" else 42)
    return p


def test_the_best_of_another_table_comes_first_and_going_on_repeats_it(one):
    before = one.tune("lightgbm", trials=9, **QUICK)
    best = sorted((t for t in before["trials"]), key=lambda t: t["mean"])[:5]
    run = one.tune("lightgbm", trials=10, start_from=before, **QUICK)
    names = list(run["tuning"]["space"]["lightgbm"])
    tried = [{k: t["params"][k] for k in names} for t in run["trials"]]
    usual = tried[0]
    for trial in best:
        want = {k: trial["params"][k] for k in names}
        assert any(all(a[k] == pytest.approx(want[k], rel=1e-3) for k in names) for a in tried[:6]), want
    assert usual == {k: before["trials"][0]["params"][k] for k in names}
    assert run["tuning"]["asked"]["start_from"] == before["id"]
    assert any("began with the best settings of run 0001" in n for n in run["notes"])
    more = one.tune(continue_from=run, trials=4)
    assert [t["params"] for t in more["trials"][:10]] == [t["params"] for t in run["trials"]]
    assert more["trials"][9]["mean"] == run["trials"][9]["mean"]


def test_a_single_run_and_several_kinds(one):
    single = one.train("lightgbm", params={"n_estimators": 15, "num_leaves": 200, "learning_rate": 0.9})
    run = one.tune("lightgbm", trials=4, start_from=single, space={"num_leaves": {"from": 4, "to": 16}})
    assert [t["params"]["num_leaves"] for t in run["trials"][:2]] == [31, 16]  # moved to the end of the range
    several = one.tune(models=["logistic", "lightgbm"], trials=6, start_from=run)
    assert several["tuning"]["asked"]["start_from"] == run["id"]
    with pytest.raises(PipelineError, match="same kind of model"):
        one.tune("logistic", trials=4, start_from=single)


def test_saved_values_leave_the_run_out(one):
    from lowcodeml import library

    one.save_for_all("search", "few", model="lightgbm", search={"trials": 5, "start_from": "0001"})
    assert "start_from" not in library.get("search", "few")["search"]


def test_a_forecast_starts_from_another(tmp_path):
    import numpy as np
    import polars as pl

    rng, days = np.random.default_rng(0), 200
    pl.DataFrame({"day": pl.date_range(pl.date(2024, 1, 1), pl.date(2024, 1, 1) + pl.duration(days=days - 1), eager=True), "y": 10 + np.sin(np.arange(days) / 7 * 6.28) * 3 + rng.normal(size=days)}).write_csv(tmp_path / "t.csv")  # fmt: skip
    p = lc.create(tmp_path / "f", task="forecasting")
    p.add(tmp_path / "t.csv")
    p.roles("t", y="target", day="time")
    p.split("t", horizon=7, folds=2)
    first = p.tune("ridge", trials=4)
    run = p.tune("ridge", trials=5, start_from=first)
    assert any("began with the best settings" in n for n in run["notes"])


pytest.importorskip("playwright")
from playwright.sync_api import expect  # noqa: E402
from test_ui import page, take, workbench  # noqa: E402, F401


def test_on_the_page(page, workbench, one):  # noqa: F811
    one.train("lightgbm", **QUICK)
    page.goto(workbench)
    expect(page.get_by_role("link", name="one").first).to_be_visible()
    page.evaluate("location.hash = '#/one/model'")
    take(page, "Model", "LightGBM - Gradient-boosted trees")
    page.locator("select").filter(has_text="Search for good ones").select_option("search")
    page.get_by_label("Trials, at most").fill("4")
    page.get_by_text("More limits", exact=True).click()
    page.get_by_label("After the usual settings, try the best of").select_option("0001")
    page.get_by_role("button", name="Train", exact=True).click()
    expect(page.get_by_role("heading", name="Run 0002")).to_be_visible(timeout=PATIENCE * 1000)
    assert one.runs()[-1]["tuning"]["asked"]["start_from"] == "0001"
