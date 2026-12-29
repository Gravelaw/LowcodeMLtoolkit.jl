"""Names of models in projects made before 0.2.0b3, when a name did not begin with its library.

A run and a registered model keep the name they were made with, and their files never change. So the name is brought up
to date where it is read, or one list would call the same kind of model by two names. New kinds of models need no entry
here: they get their name from `portable.called`.
"""

from __future__ import annotations

import re

from . import portable as core
from .portable_forecast import FORECASTERS

_MODELS = {
    "Cox regression": "cox",
    "Linear regression": "linear",
    "Ridge regression": "ridge",
    "Regression for counts and amounts (Poisson or Tweedie)": "glm",
    "Quantile regression (the middle value, or another level)": "quantile",
    "Logistic regression": "logistic",
    "Random forest": "random_forest",
    "Support vector machine": "svm",
    "Neural network": "neural_network",
    "Network of your own (PyTorch, can use an NVIDIA GPU)": "custom_network",
    "LightGBM (gradient-boosted trees)": "lightgbm",
    "XGBoost (gradient-boosted trees, can use an NVIDIA GPU)": "xgboost",
    "Trees that let effects change (LightGBM in steps of time)": "step_trees",
}
_FORECASTERS = {
    "Exponential smoothing": "ets",
    "ARIMA (past values and errors)": "arima",
    "Related series (VAR)": "related",
    "Ridge regression on past values": "ridge",
    "Boosted trees on past values (LightGBM)": "lightgbm",
    "Boosted trees on past values (XGBoost, can use an NVIDIA GPU)": "xgboost",
    "Neural network on past values": "neural_network",
    "Neural network on the whole past (PyTorch)": "past_network",
    "Pretrained model (Chronos-3 Synth, tiny)": "pretrained",
}
_PATTERNS = {
    "Groups around a centre (k-means)": "kmeans",
    "Overlapping groups (Gaussian mixture)": "gaussian_mixture",
    "Far from the average row (Mahalanobis distance)": "distance",
    "Easy to separate from the rest (isolation forest)": "isolation_forest",
    "Unlike its neighbours (LOF)": "neighbours",
    "Hard to rebuild from a few numbers (autoencoder)": "autoencoder",
}
_TODAY = {
    old: known[key]["label"]
    for names, known in ((_MODELS, core.MODELS), (_FORECASTERS, FORECASTERS), (_PATTERNS, core.PATTERNS))
    for old, key in names.items()
}
_DRAWN = re.compile(r"Network .+, version \d+")
_TRIAL = re.compile(r", trial \d+ of ")


def network(name: str, version: str) -> str:
    """What a run of a drawn network is called."""
    return core.called("PyTorch", f"Network {name}, version {version}")


def today(label: str) -> str:
    """The name of a run or a registered model as the app gives it now. A name that a person chose stays."""
    if label in _TODAY:
        return _TODAY[label]
    if _DRAWN.fullmatch(label):
        return core.called("PyTorch", label)
    if (trial := _TRIAL.search(label)) and label[: trial.start()] in _TODAY:
        return _TODAY[label[: trial.start()]] + label[trial.start() :]
    return label
