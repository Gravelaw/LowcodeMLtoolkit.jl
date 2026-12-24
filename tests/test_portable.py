"""portable.py is copied into exported projects, so it may not depend on this package."""

import ast
import subprocess
import sys
from pathlib import Path

import numpy as np
import polars as pl
import pytest

from lowcodeml import portable as core

ALLOWED = {"numpy", "polars", "sklearn", "lightgbm", "xgboost", "threadpoolctl"}


def imported_modules(path: str) -> set[str]:
    found = set()
    for node in ast.walk(ast.parse(Path(path).read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            found |= {a.name.partition(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0
            found.add(node.module.partition(".")[0])
    return found


def test_only_allowed_packages_are_imported():
    assert imported_modules(core.__file__) - set(sys.stdlib_module_names) <= ALLOWED


def test_it_works_as_a_loose_file(tmp_path):
    (tmp_path / "portable.py").write_bytes(Path(core.__file__).read_bytes())
    code = "import sys, portable; sys.exit(any(m.startswith('lowcodeml') for m in sys.modules))"
    assert subprocess.run([sys.executable, "-c", code], cwd=tmp_path).returncode == 0


@pytest.mark.parametrize("model", ["logistic", "lightgbm"])
def test_a_row_gets_the_same_answer_alone_or_in_a_batch(model):
    rng = np.random.default_rng(0)
    df = pl.DataFrame(
        {"a": rng.normal(size=999), "b": rng.choice(["x", "y", None], 999), "t": rng.integers(0, 2, 999)}
    )
    spec = {
        "features": ["a", "b"], "prep": {}, "model": model, "task": "classification", "target": "t",
        "classes": ["0", "1"], "params": core.MODELS[model]["params"], "seed": 0, "threads": 2,
    }  # fmt: skip
    fitted = core.fit_pipeline(df, spec)
    batch, _ = core.predict_pipeline(fitted, df)
    single = [core.predict_pipeline(fitted, df[i])[0][0] for i in range(0, 999, 50)]
    assert single == batch[::50].tolist()


def test_unknown_and_rare_labels():
    df = pl.DataFrame({"c": ["a"] * 5 + ["b"] * 3 + ["rare"]})
    state = core.fit_prep(df, ["c"], {"max_categories": 2}, "logistic")
    x, _ = core.apply_prep(pl.DataFrame({"c": ["a", "rare", "new"]}), state)
    assert core.prep_names(state) == ["c = a", "c = b", "c = (other)"]
    assert x.tolist() == [[1, 0, 0], [0, 0, 1], [0, 0, 1]]
    _, unseen = core.apply_prep(pl.DataFrame({"c": ["a", "new"]}), core.fit_prep(df, ["c"], {}, "logistic"))
    assert unseen == {"c": 1}
