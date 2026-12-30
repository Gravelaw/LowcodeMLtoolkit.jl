"""A model is called by its library and what it is, and older projects show the same names."""

import zipfile
from pathlib import Path

import pytest

import lowcodeml as lc
from lowcodeml import portable as core
from lowcodeml.model_names import today
from lowcodeml.portable_forecast import FORECASTERS

LIBRARIES = ("scikit-learn", "LightGBM", "XGBoost", "CatBoost", "PyTorch", "Chronos", "PyOD", core.OWN)
# A mix of several models, and guesses that learn nothing.
WITHOUT = {"baseline", "stack", "average", "last_value", "season_average"}


@pytest.mark.parametrize("known", [core.MODELS, FORECASTERS, core.PATTERNS])
def test_every_model_names_its_library(known):
    for key, entry in known.items():
        library, dash, kind = entry["label"].partition(" - ")
        if key in WITHOUT:
            assert not dash, key
        else:
            assert library in LIBRARIES and kind[0].isupper(), key
    names = [entry["label"].partition(" (")[0] for entry in known.values()]
    assert len(set(names)) == len(names)  # lists show them without what stands in brackets


@pytest.mark.parametrize(
    "old, new",
    [
        ("Random forest", "LightGBM - Random forest"),
        ("Unlike its neighbours (LOF)", "Ithax-ML - Unlike its neighbours (LOF)"),
        ("Network churn of may, version 2", "PyTorch - Network churn of may, version 2"),
        (
            "XGBoost (gradient-boosted trees, can use an NVIDIA GPU), trial 3 of run 0002",
            "XGBoost - Gradient-boosted trees (can use an NVIDIA GPU), trial 3 of run 0002",
        ),
        ("LightGBM - Random forest", "LightGBM - Random forest"),
        ("My random forest", "My random forest"),
        ("Average of smoothing and ARIMA", "Average of smoothing and ARIMA"),
    ],
)
def test_names_from_before(old, new):
    assert today(old) == new


def test_an_old_project_shows_the_new_names(tmp_path):
    with zipfile.ZipFile(Path(__file__).parent / "assets" / "old-project" / "project.zip") as packed:
        packed.extractall(tmp_path)
    p = lc.open(tmp_path)
    assert [r["label"] for r in p.runs()] == [
        "scikit-learn - Linear regression",
        "LightGBM - Gradient-boosted trees",
        "LightGBM - Random forest",
        "scikit-learn - Neural network",
    ]
