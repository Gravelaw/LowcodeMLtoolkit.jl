"""Several runs beside one: "clear" holds for all of them together, and a difference can be too small to matter."""

import os

import numpy as np
import pytest

import lowcodeml as lc
from lowcodeml import training
from lowcodeml.portable import PipelineError

SPEC = {"task": "regression", "metric": "rmse", "classes": None}


def rows_of(gaps, spread, rng):
    base = 1 + 0.1 * rng.normal(size=5)
    first = [{"rmse": v} for v in base]
    out = []
    for gap in gaps:
        mine = [{"rmse": v} for v in base + gap + spread * rng.normal(size=5)]
        out.append(training._apart(mine, first, "rmse", SPEC, "random"))
    return out


def test_runs_that_differ_by_chance_are_rarely_called_clear():
    rng, alone, together = np.random.default_rng(3), 0, 0
    for _ in range(400):
        rows = rows_of([0.0] * 10, 0.05, rng)
        alone += any(r["clear"] for r in rows)
        training._among_many(rows)
        together += any(r["clear"] for r in rows)
        for r in rows:
            assert r["p_among"] >= r["p"]
            assert ("many" in r) <= (not r["clear"])
    # The correction of the folds is careful by itself, so 5% is an upper end.
    assert alone > 2 * together and together / 400 < 0.05


def test_two_runs_alone_and_a_large_gap_stay_clear():
    rng = np.random.default_rng(0)
    rows = rows_of([0.02], 0.005, rng)
    before = dict(rows[0])
    training._among_many(rows)
    assert rows[0] == before
    rows = rows_of([1.0, 0.0, 0.0], 0.01, rng)
    training._among_many(rows)
    assert rows[0]["clear"] and "many" not in rows[0]


@pytest.fixture
def three(csv, tmp_path):
    p = lc.create(tmp_path / "projects" / "one", task="classification")
    p.add(csv)
    p.roles("people", left="target", id="id", branch="ignore", day="ignore")
    p.split("people")
    for c in (1.0, 0.98, 0.0001):
        p.train("logistic", params={"C": c})
    return p


def test_every_door_tells_what_is_too_small(three, capsys):
    from lowcodeml.cli import main
    from lowcodeml.report import finding_of

    found = three.compare(1, 2, 3, matters=0.01)
    assert found["matters"] == 0.01
    assert found["runs"][1]["small"] and "small" not in found["runs"][2]
    assert "small" not in three.compare(1, 2)["runs"][1]
    with pytest.raises(PipelineError, match="above 0"):
        three.compare(1, 2, matters=0)
    path = str(three.store.path)
    assert main(["compare", "--project", path, "1", "2", "3", "--matters", "0.01"]) == 0
    assert "too small to matter" in capsys.readouterr().out
    kept = finding_of(three.store, "compare_runs", {"runs": ["1", "2"], "matters": 0.01})
    assert "too small to matter" in kept["text"]


pytest.importorskip("playwright")
from playwright.sync_api import expect  # noqa: E402
from test_ui import page, workbench  # noqa: E402, F401


def test_on_the_page(page, workbench, three):  # noqa: F811
    page.goto(workbench)
    expect(page.get_by_role("link", name="one").first).to_be_visible()
    page.evaluate("location.hash = '#/one/model?against=0001'")
    box = page.get_by_label("Smallest difference that matters")
    box.fill("0.01")
    box.press("Enter")
    expect(page.get_by_text("too close to matter").first).to_be_visible()
    expect(box).to_have_value("0.01")
    if folder := os.environ.get("ITHAX_PICTURES"):
        page.screenshot(path=f"{folder}/many.png")
