"""portable.py is copied into exported projects, so it may not depend on this package."""

import ast
import re
import subprocess
import sys
from pathlib import Path

import lightgbm as lgb
import numpy as np
import polars as pl
import pytest

from lowcodeml import portable as core
from lowcodeml import portable_network, portable_sources

ALLOWED = {"numpy", "polars", "scipy", "sklearn", "lightgbm", "xgboost", "catboost", "pyod", "threadpoolctl"}


def imported_modules(path: str, neighbour: str) -> set[str]:
    """`neighbour` is the one file that is copied along, so it may also be asked for as part of the package."""
    found = set()
    for node in ast.walk(ast.parse(Path(path).read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            found |= {a.name.partition(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                assert node.module is None and [a.name for a in node.names] == [neighbour]
                continue
            found.add(node.module.partition(".")[0])
    return found


def test_only_allowed_packages_are_imported():
    standard = set(sys.stdlib_module_names)
    assert imported_modules(core.__file__, "portable_network") - standard <= ALLOWED | {"portable_network"}
    assert imported_modules(portable_network.__file__, "portable") - standard <= {
        "numpy",
        "portable",
        "threadpoolctl",
        "torch",
    }
    assert imported_modules(portable_sources.__file__, "portable") - standard == {
        "duckdb",
        "polars",
        "portable",
    }


def test_no_name_is_defined_twice():
    """In a file this long, a second function with the same name would silently replace the first."""
    names = [
        n.name for n in ast.parse(Path(core.__file__).read_text(encoding="utf-8")).body if hasattr(n, "name")
    ]
    assert len(names) == len(set(names))


def test_it_works_as_a_loose_file(tmp_path):
    (tmp_path / "portable.py").write_bytes(Path(core.__file__).read_bytes())
    code = "import sys, portable; sys.exit(any(m.startswith('lowcodeml') for m in sys.modules))"
    assert subprocess.run([sys.executable, "-c", code], cwd=tmp_path).returncode == 0


@pytest.mark.parametrize("model", ["logistic", "lightgbm", "catboost"])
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


def test_a_crafted_lightgbm_model_is_refused_before_lightgbm_reads_it():
    rng = np.random.default_rng(0)
    x = np.c_[rng.normal(size=(500, 2)), rng.integers(0, 40, 500)]
    data = lgb.Dataset(x, x[:, 0] + x[:, 2] % 3, categorical_feature=[2])
    text = lgb.train({"num_leaves": 6, "verbosity": -1}, data, 3).model_to_string()
    core.check_lightgbm_text(text, 3)

    def change(key, value):
        """Replace the last value of a list in the first tree and correct the recorded size of the tree."""
        line = next(row for row in text.split("\n") if row.startswith(f"{key}="))
        changed = re.sub(r"[^ =]+$", value, line)
        size = int(re.search(r"tree_sizes=(\d+)", text)[1])
        damaged = text.replace(f"tree_sizes={size}", f"tree_sizes={size + len(changed) - len(line)}")
        return damaged.replace(line, changed, 1)

    damaged = [
        change("left_child", "99999"),
        change("right_child", "-99999"),
        change("right_child", "0"),  # back to the first node: an endless walk
        change("split_feature", "3"),
        change("leaf_value", "1 2"),
        change("leaf_value", "0x"),  # LightGBM would end the whole process
        change("num_leaves", "7"),
        change("is_linear", "1"),
        change("shrinkage", "1\n\nleaf_value=1"),
        text.replace("tree_sizes=", "tree_sizes=1"),
        text.replace("max_feature_idx=2", "max_feature_idx=9"),
        text[:900],
        "",
    ]
    for bad in damaged:
        assert bad != text
        with pytest.raises(core.PipelineError) as refused:
            core.predict_model({"kind": "lightgbm", "text": bad}, x)
        assert refused.value.code == "integrity"
