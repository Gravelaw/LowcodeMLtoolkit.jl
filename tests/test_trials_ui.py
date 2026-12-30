"""What a search found, on the page: two settings together, and every trial as a file."""

import csv as files
import os

import pytest

pytest.importorskip("playwright")
from playwright.sync_api import expect
from test_start_from import one  # noqa: F401
from test_ui import page, workbench  # noqa: F401


def test_two_settings_together_and_all_trials_as_a_file(page, workbench, one, tmp_path):  # noqa: F811
    run = one.tune("lightgbm", trials=12, params={"n_estimators": 15})
    page.goto(workbench)
    expect(page.get_by_role("link", name="one").first).to_be_visible()
    page.evaluate(f"location.hash = '#/one/model?run={run['id']}'")
    across, up = page.get_by_label("Setting across"), page.get_by_label("Setting upwards")
    expect(across).to_be_visible()
    assert across.input_value() != up.input_value()
    expect(page.get_by_text("Best third", exact=True).first).to_be_visible()
    if folder := os.environ.get("ITHAX_PICTURES"):
        page.get_by_role("heading", name="Two settings together").locator("..").screenshot(
            path=f"{folder}/two.png"
        )
    up.select_option(across.input_value())
    expect(page.get_by_text("Choose two different settings.")).to_be_visible()
    page.get_by_text("All 12 trials, best first").click()
    with page.expect_download() as told:
        page.get_by_role("button", name="Download as CSV").click()
    told.value.save_as(tmp_path / "trials.csv")
    rows = list(files.DictReader((tmp_path / "trials.csv").open(encoding="utf-8-sig")))
    assert len(rows) == 12 and int(rows[0]["Trial"]) == run["best_trial"]
    assert float(rows[0]["Log loss"]) == pytest.approx(run["summary"]["log_loss"]["mean"])
    assert "Leaves per tree" in rows[0]
