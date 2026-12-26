"""Shared small projects. Data is made here, so the tests need no network."""

import importlib.util
import os

import numpy as np
import polars as pl
import pytest

import lowcodeml as lc


def people(rows: int = 400, seed: int = 0) -> pl.DataFrame:
    """A yes/no target that depends on age, income and city, with some missing ages."""
    rng = np.random.default_rng(seed)
    age, income = rng.normal(45, 12, rows).round(1), rng.gamma(3, 15, rows).round(2)
    city = rng.choice(["Oslo", "Rome", "Lima"], rows)
    signal = 0.06 * (age - 45) + 0.03 * (income - 45) + (city == "Rome")
    left = signal + rng.logistic(size=rows) > 0.3
    ages = (
        pl.Series(age)
        .to_frame("a")
        .select(pl.when(pl.Series(rng.random(rows) < 0.1)).then(None).otherwise("a"))
    )
    return pl.DataFrame(
        {
            "id": np.arange(1, rows + 1),
            "age": ages.to_series(),
            "income": income,
            "city": city,
            "branch": rng.integers(0, 40, rows),
            "day": pl.Series(np.datetime64("2024-01-01") + rng.integers(0, 365, rows)).cast(pl.Date),
            "left": np.where(left, "yes", "no"),
        }
    )


@pytest.fixture(autouse=True)
def user_folder(tmp_path_factory, monkeypatch):
    """Which code this user allowed to run is kept in their home folder, so tests get one of their own."""
    folder = tmp_path_factory.mktemp("home")
    monkeypatch.setenv("ITHAX_ML_HOME", str(folder))
    return folder


@pytest.fixture
def torch():
    """PyTorch, which only training a drawn network needs. CI sets LOWCODEML_NEED_TORCH, so there nothing is skipped."""
    if importlib.util.find_spec("torch") is None and not os.environ.get("LOWCODEML_NEED_TORCH"):
        pytest.skip("PyTorch is not installed")
    import torch

    return torch


@pytest.fixture
def how_many():
    """How many people there are. A lead on the test rows is only clear with more of them."""
    return 400


@pytest.fixture
def csv(tmp_path, how_many):
    path = tmp_path / "people.csv"
    people(how_many).write_csv(path)
    return path


@pytest.fixture
def project(tmp_path, csv):
    p = lc.create(tmp_path / "demo", task="classification")
    p.add(csv)
    p.roles("people", left="target", id="id", branch="ignore", day="ignore")
    return p


@pytest.fixture
def split(project):
    project.split("people")
    return project
