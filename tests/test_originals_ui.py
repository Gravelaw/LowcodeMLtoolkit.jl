"""Deploy: predict from new files of the original tables."""

import numpy as np
import pytest

pytest.importorskip("playwright")
from playwright.sync_api import expect
from test_originals import patients, visits
from test_ui import page, workbench  # noqa: F401

import lowcodeml as lc


def test_predicting_from_the_original_tables(page, workbench, tmp_path):  # noqa: F811
    problems = []
    page.on("pageerror", lambda e: problems.append(str(e)))
    p = lc.create(tmp_path / "projects" / "clinic", task="classification")
    people = patients(200)
    people.write_csv(tmp_path / "patients.csv")
    visits(people["id"]).write_csv(tmp_path / "visits.csv")
    p.add(tmp_path / "patients.csv")
    p.add(tmp_path / "visits.csv")
    patients(30, 5, 900).drop("ill").write_csv(tmp_path / "patients_may.csv")
    visits(np.arange(900, 930), 5).write_csv(tmp_path / "visits_may.csv")
    p.add(tmp_path / "patients_may.csv")
    p.add(tmp_path / "visits_may.csv")
    p.combine(
        "patients", "visits", save="all", on="id"
    )  # the newest table, and it has all columns of patients
    p.roles("all", ill="target", id="id")
    p.split("all")
    run = p.train("logistic")

    page.goto(workbench)
    page.evaluate("location.hash = '#/clinic/deploy'")
    page.get_by_label("Rows", exact=True).select_option(label="I have the original tables")
    expect(page.get_by_label("New rows of patients")).to_have_value("patients_may")
    expect(page.get_by_label("Rows of visits")).to_have_value("visits")
    page.get_by_label("Rows of visits").select_option("visits_may")
    page.get_by_role("button", name="Predict", exact=True).click()
    expect(page.get_by_role("heading", name="30 predictions for patients_may, visits_may")).to_be_visible()
    assert not problems

    with_rank = "SELECT p.*, rank() OVER (ORDER BY age) AS place FROM patients p"
    p.save_query(with_rank, "ranked")
    p.roles("ranked", ill="target", id="id")
    p.split("ranked")
    p.train("logistic")
    page.reload()
    expect(page.get_by_text("looks across the rows of patients")).to_be_visible()
    expect(page.get_by_label("Rows", exact=True)).not_to_contain_text("I have the original tables")
    assert run["originals"]["ready"] and not problems
