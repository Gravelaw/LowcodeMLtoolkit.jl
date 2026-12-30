"""portable.py is copied into exported projects, so it may not depend on this package."""

import ast
import json
import re
import subprocess
import sys
from pathlib import Path

import lightgbm as lgb
import numpy as np
import polars as pl
import pytest
import xgboost as xgb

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
        change("num_cat", "2147483647"),  # a list of this length would fill the memory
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


def test_a_lightgbm_tree_that_is_too_deep_is_refused():
    """SHAP values of a tree with 100,000 splits below each other ended the whole process."""
    x = np.random.default_rng(0).normal(size=(300, 1))
    text = lgb.train({"num_leaves": 3, "verbosity": -1}, lgb.Dataset(x, x[:, 0]), 1).model_to_string()

    def chain(splits):
        def row(name, values):
            return f"{name}=" + " ".join(map(str, values))

        names = ("split_gain", "threshold", "internal_value", "internal_weight", "internal_count")
        tree = [
            "Tree=0", f"num_leaves={splits + 1}", "num_cat=0", "is_linear=0", "shrinkage=1",
            row("split_feature", [0] * splits), row("decision_type", [2] * splits),
            row("left_child", range(-1, -splits - 1, -1)),
            row("right_child", [*range(1, splits), -splits - 1]),
            *(row(name, [1] * splits) for name in names),
            *(row(name, [1] * (splits + 1)) for name in ("leaf_value", "leaf_weight", "leaf_count")),
        ]  # fmt: skip
        block = "\n".join(tree) + "\n\n\n"
        start, end = text.index("Tree="), text.index("end of trees")
        return re.sub(r"tree_sizes=\d+", f"tree_sizes={len(block)}", text[:start]) + block + text[end:]

    model = {"kind": "lightgbm", "text": chain(1000)}
    assert core.load_booster(model, 1).predict(x[:2], pred_contrib=True).shape == (2, 2)
    with pytest.raises(core.PipelineError, match="below each other") as refused:
        core.load_booster({"kind": "lightgbm", "text": chain(1001)}, 1)
    assert refused.value.code == "integrity"


def test_a_damaged_xgboost_model_is_refused_before_xgboost_reads_it():
    rng = np.random.default_rng(0)
    x = np.c_[rng.normal(size=(500, 2)), rng.integers(0, 40, 500)].astype(float)
    kinds = ["q", "q", "c"]
    data = xgb.DMatrix(
        x,
        x[:, 0] / 9 + x[:, 2] % 3,
        feature_names=["f0", "f1", "f2"],
        feature_types=kinds,
        enable_categorical=True,
    )
    text = xgb.train({"max_depth": 3, "verbosity": 0}, data, 3).save_raw("json").decode()
    model = {"kind": "xgboost", "text": text, "feature_types": kinds}
    assert core.predict_model(model, x).shape == (500,)

    def change(*path, to):
        """The model with another value at this place. For a list of a tree, the first one that a label or split has."""
        made = json.loads(text)
        part = made["learner"]
        for step in path[:-1]:
            part = part[step]
        part[path[-1]] = to
        return json.dumps(made, separators=(",", ":"))

    trees = ("gradient_booster", "model", "trees")
    first = (*trees, 0)
    here = json.loads(text)["learner"]["gradient_booster"]["model"]["trees"][0]
    assert here["categories_nodes"][0] == 0 and here["left_children"][0] == 1
    count = len(here["left_children"])
    assert change(*first, "id", to=0) == json.dumps(json.loads(text), separators=(",", ":"))
    damaged = [
        change(*first, "left_children", 0, to=10**7),
        change(*first, "right_children", 0, to=-9),
        change(*first, "left_children", 0, to=0),
        change(*first, "right_children", 0, to=1),
        change(*first, "left_children", 0, to=-1),
        change(*first, "left_children", 0, to=1.5),
        change(*first, "left_children", 0, to=2**70),
        change(*first, "parents", 1, to=5),
        change(*first, "split_indices", 0, to=3),
        change(*first, "split_indices", 0, to=1),  # labels in a column of numbers
        change(*first, "split_type", 0, to=0),
        change(*first, "split_type", 0, to=7),
        change(*first, "split_type", count - 1, to=1),
        change(*first, "split_conditions", to=[1.0]),
        change(*first, "base_weights", 0, to="1"),
        change(*first, "categories", 0, to=2**31 - 1),
        change(*first, "categories", 0, to=-1),
        change(*first, "categories_segments", 0, to=10**8),
        change(*first, "categories_sizes", 0, to=10**8),
        change(*first, "categories_nodes", 0, to=count),
        change(*first, "tree_param", "num_nodes", to="2000000000"),
        change(*first, "tree_param", "size_leaf_vector", to="4"),
        change(*trees, to=[]),
        change("gradient_booster", "name", to="gblinear"),
        change("gradient_booster", "model", "tree_info", 0, to=9),
        change("gradient_booster", "model", "iteration_indptr", 1, to=10**6),
        change("gradient_booster", "model", "gbtree_model_param", "num_trees", to="99"),
        change("learner_model_param", "num_class", to="1000000000"),
        change("learner_model_param", "num_feature", to="1"),
        change("learner_model_param", "base_score", to="[1,2,3]"),
        change("objective", "name", to="multi:softprob"),
        change("feature_types", 2, to="q"),
        text.replace('"left_children":', '"left_children":[7],"left_children":', 1),
        " " + text,
        text[:900],
        "[" * 100_000,
        "",
    ]
    for at, bad in enumerate(damaged):
        assert bad != text
        with pytest.raises(core.PipelineError) as refused:
            core.predict_model({**model, "text": bad}, x)
        assert refused.value.code == "integrity", at


@pytest.mark.parametrize("goal", [*core._XGB_GOALS, "binary", "multiclass"])
def test_every_xgboost_model_that_is_trained_here_can_be_read(goal):
    rng = np.random.default_rng(1)
    x = np.c_[rng.normal(size=(400, 2)), rng.integers(0, 9, 400)].astype(float)
    x[rng.random(x.shape) < 0.05] = np.nan
    classes = 4 if goal == "multiclass" else 1
    y = rng.integers(0, classes if classes > 1 else 2, 400) + (goal in core._XGB_GOALS) * 0.5
    settings = {"objective": core._XGB_GOALS.get(goal, "binary:logistic"), "verbosity": 0}
    settings |= {"num_class": 4, "objective": "multi:softprob"} if classes > 1 else {}
    settings |= {"quantile_alpha": 0.3} if goal == "quantile" else {}
    names, kinds = ["f0", "f1", "f2"], ["q", "q", "c"]
    data = xgb.DMatrix(x, y, feature_names=names, feature_types=kinds, enable_categorical=True)
    text = xgb.train(settings, data, 12).save_raw("json").decode()
    core.check_xgboost_text(text, kinds, classes)
    with pytest.raises(core.PipelineError):
        core.check_xgboost_text(text, kinds, classes + 1)


def test_an_xgboost_tree_that_is_too_deep_is_refused():
    def chain(splits):
        count = 2 * splits + 1
        left, right, above = [-1] * count, [-1] * count, [2**31 - 1] * count
        for i in range(splits):
            left[2 * i], right[2 * i] = 2 * i + 1, 2 * i + 2
            above[2 * i + 1] = above[2 * i + 2] = 2 * i
        made = json.loads(text)
        tree = made["learner"]["gradient_booster"]["model"]["trees"][0]
        tree |= {"left_children": left, "right_children": right, "parents": above}
        tree |= {k: [0] * count for k in ("split_indices", "split_type", "default_left")}
        tree |= {
            k: [1.0] * count for k in ("split_conditions", "base_weights", "loss_changes", "sum_hessian")
        }
        tree["tree_param"]["num_nodes"] = str(count)
        return {"kind": "xgboost", "text": json.dumps(made, separators=(",", ":")), "feature_types": ["q"]}

    x = np.random.default_rng(0).normal(size=(300, 1))
    data = xgb.DMatrix(x, x[:, 0], feature_names=["f0"], feature_types=["q"])
    text = xgb.train({"verbosity": 0}, data, 1).save_raw("json").decode()
    fine = chain(1000)
    pushes = core.load_booster(fine, 1).predict(core.xgb_matrix(fine, x[:2]), pred_contribs=True)
    assert pushes.shape == (2, 2)
    with pytest.raises(core.PipelineError, match="below each other"):
        core.load_booster(chain(1001), 1)
