"""Makes references.json: numbers of other packages that tests/test_references.py compares with ours.

The app doesn't need these packages, so the tests read their numbers from the file. To make it again:

    uv run --no-project --python 3.12 --with shap==0.54.1 --with imbalanced-learn==0.14.2 \
        --with statsforecast==2.1.1 --with statsmodels==0.15.0 python tests/assets/references/make.py
"""

import json
from importlib.metadata import version
from pathlib import Path

import numpy as np

COLUMNS = 6


def in_pairs(x):
    """Curved, and columns work together two at a time at most."""
    return 2 * x[:, 0] + x[:, 1] * x[:, 2] + np.sin(2 * x[:, 3]) * x[:, 4] + 0.5 * x[:, 5] ** 2


def all_together(x):
    return np.tanh(x[:, 0] + x[:, 1] * x[:, 2] - 0.7 * x[:, 3]) * (1 + x[:, 4]) + np.exp(
        0.3 * x[:, 5] * x[:, 0]
    )


def reasons():
    """Exact Shapley values against 24 typical rows."""
    import shap

    rng = np.random.default_rng(4)
    typical, rows = (np.round(rng.normal(size=(n, COLUMNS)), 3) for n in (24, 30))
    out = {"typical": typical.tolist(), "rows": rows.tolist()}
    for f in (in_pairs, all_together):
        found = shap.ExactExplainer(f, shap.maskers.Independent(typical, max_samples=24))(rows)
        out[f.__name__] = {"start": float(found.base_values[0]), "values": found.values.tolist()}
    return out


def neighbours():
    """The five rows that a made-up one may lie towards, with and without columns of labels."""
    from imblearn.over_sampling import SMOTE, SMOTENC

    rng, rows, rare = np.random.default_rng(7), 240, 60
    y = (np.arange(rows) < rare).astype(int)
    numbers = np.c_[rng.normal(size=rows) + y, rng.exponential(60, rows), rng.normal(100, 15, rows) - 8 * y]
    numbers = np.round(numbers, 3)
    labels = [
        rng.choice(["a", "b", "c", "d"], rows),
        rng.choice(["low", "mid", "high"], rows, p=[0.5, 0.3, 0.2]),
    ]
    scaled = (numbers - numbers.mean(axis=0)) / numbers.std(axis=0)
    mixed = np.column_stack([scaled.astype(object), *labels])
    seen = []

    def watched(kind):
        class Watched(kind):
            def _make_samples(self, X, y_dtype, y_type, nn_data, nn_num, *more):
                seen.append(np.array(nn_num).tolist())
                return super()._make_samples(X, y_dtype, y_type, nn_data, nn_num, *more)

        return Watched

    watched(SMOTE)(k_neighbors=5, random_state=0).fit_resample(scaled, y)
    watched(SMOTENC)([3, 4], k_neighbors=5, random_state=0).fit_resample(mixed, y)
    return {
        "numbers": numbers.T.tolist(),
        "labels": [v.tolist() for v in labels],
        "rare": rare,
        "of_numbers": seen[0],
        "with_labels": seen[1],
    }


def orders():
    """The orders p, d, q, P, D, Q that AutoARIMA chooses without the last periods, and its forecast of these."""
    from statsforecast.models import AutoARIMA

    out = {}
    for name, (y, season, ahead) in series().items():
        found = AutoARIMA(season_length=season).fit(y[:-ahead])
        p, q, P, Q, _, d, D = (int(v) for v in found.model_["arma"])
        out[name] = {
            "season": season,
            "orders": [p, d, q, P, D, Q],
            "forecast": found.predict(ahead)["mean"].tolist(),
        }
    return out


def series():
    """Public series that come with statsmodels: values, season and how many periods are forecast."""
    from statsmodels import datasets

    quarters = datasets.macrodata.load_pandas().data
    air = datasets.co2.load_pandas().data["co2"].resample("MS").mean().interpolate()
    return {
        "nile": (datasets.nile.load_pandas().data["volume"].to_numpy(float), 1, 8),
        "sunspots": (datasets.sunspots.load_pandas().data["SUNACTIVITY"].to_numpy(float), 1, 8),
        **{name: (quarters[name].to_numpy(float), 1, 8) for name in ("realgdp", "unemp", "tbilrate", "infl")},
        "co2": (air.to_numpy(float)[-240:], 12, 12),
    }


if __name__ == "__main__":
    packages = ("shap", "imbalanced-learn", "statsforecast", "statsmodels", "numpy")
    made = {
        "made_with": {name: version(name) for name in packages},
        "reasons": reasons(),
        "neighbours": neighbours(),
        "orders": orders(),
    }
    Path(__file__).with_name("references.json").write_text(json.dumps(made) + "\n", encoding="utf-8")
