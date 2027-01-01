"""Another model in the place of a tree: every step before and after the training has to work as before.

A new setting of the preparation, the target or the training belongs in SETUPS: a test says which one is missing. A new
step after the training belongs in `walk`. What a network cannot do is refused in words, and belongs in the last test.
"""

import datetime as dt
import importlib.util
import inspect
import json

import numpy as np
import polars as pl
import pyreadstat
import pytest
from fastapi.testclient import TestClient
from test_export import execute

import lowcodeml as lc
from lowcodeml import actions, networks, pretrained, registry, store_files, training, watch
from lowcodeml import portable as core
from lowcodeml import portable_forecast as pf
from lowcodeml.scoring import Scorer, score_file
from lowcodeml.serve import create_app
from lowcodeml.stream import FileSource, JsonlSink, run_stream

TREE = "xgboost"


SWAPS = ["custom_network", "neural_network"]
TARGETS = {
    "numbers": ("regression", "amount"),
    "two": ("classification", "left"),
    "three": ("classification", "tier"),
}
RICH = {
    "outliers": "far", "categories": "target", "transform": "auto", "interactions": 3, "groups": 3, "unusual": True,
    "text": "words", "select": "auto", "columns": {"income": {"numeric_missing": "mean"}},
}  # fmt: skip
KEPT = {
    "name": "kept",
    "version": 2,
    "checksum": "0123456789abcdef",
}  # a saved thing that is no longer in the library
MEANT = {
    "columns": {
        "city": {"meaning": "labels"},
        "plan": {"meaning": "steps", "order": ["free", "pro"], "steps": "columns"},
    }
}
EXPECTED = {
    "city": {"meaning": "labels", "expected": {"Bern": {}, "Turin": {"do": "same", "like": "Rome"}}},
    "plan": {
        "meaning": "steps",
        "order": ["trial", "free", "basic", "pro"],
        "expected": {"trial": {}, "basic": {}},
    },
}
COSTS = {"missed": 5, "false_alarm": 1}  # of the score "Cost 5:1"
STEPS = [
    {"op": "tidy", "columns": ["city"], "case": "upper"},
    {"op": "fill", "columns": ["a"], "how": "forward", "within": ["client"], "order": "when"},
    {"op": "derive", "name": "income_a", "formula": "income * a"},
    {"op": "filter", "formula": "income > 1"},
]
# What a run with a tree can hold, by name: the target, the settings, and how the rows are split. `steps` are those of
# the table. Settings in `params` that the other model does not have are left out there.
SETUPS = {
    "usual, numbers": ("numbers", {}, "random"),
    "usual, two classes": ("two", {}, "time"),
    "usual, three classes": ("three", {}, "random"),
    "rich preparation, numbers": ("numbers", {"prep": RICH}, "group"),
    "rich preparation, two classes": ("two", {"prep": RICH, "threshold": "best", "metric": "f1"}, "group"),
    "rich preparation, three classes": ("three", {"prep": RICH}, "group"),
    "likely classes": ("three", {"range": 0.9}, "random"),
    "likely classes of two": ("two", {"range": 0.8}, "group"),
    "blanks left to the model": ("two", {"prep": {"numeric_missing": "keep"}}, "random"),
    "preparation by itself, log target": ("numbers", {"prep": "auto", "log_target": True}, "random"),
    "target on a logarithm, average": (
        "numbers",
        {"target_scale": {"scale": "log", "answer": "average"}, "prep": {"categories": "target"}},
        "group",
    ),
    "target on both sides of 0, middle": (
        "numbers",
        {"target_scale": {"scale": "both_sides", "answer": "middle"}, "metric": "mae"},
        "random",
    ),
    "blanks estimated, components": ("two", {"prep": {"numeric_missing": "estimate", "pca": 3}}, "random"),
    "numbers in groups": ("two", {"prep": {"bins": 5}}, "random"),
    "a number against its own group": (
        "numbers",
        {"prep": {"columns": {"income": {"against": "city", "against_rows": 3}}}},
        "random",
    ),
    "a number against a group that is no input": (
        "three",
        {"prep": {"select": "auto", "columns": {"income": {"against": "client"}}}},
        "random",
    ),
    "columns with new names, units and rules": ("two", {}, "cleaned"),
    "what columns mean": ("two", {"prep": {"rare_from": 5}}, "meant"),
    "steps as one number": ("three", {"meanings": {"plan": "place"}}, "meant"),
    "meanings of the run itself": ("numbers", {"prep": MEANT}, "random"),
    "categories that no row has": ("three", {"prep": {"columns": EXPECTED}}, "random"),
    "categories that no row has, numbers": ("numbers", {"prep": {"columns": EXPECTED}}, "group"),
    "steps of the run as one number": (
        "numbers",
        {"prep": {"columns": {"plan": {**MEANT["columns"]["plan"], "steps": "place"}}}},
        "random",
    ),
    "scaled by quartiles": (
        "two",
        {"prep": {"scale": "robust", "categories": "target", "interactions": 2}},
        "random",
    ),
    "scaled from 0 to 1": ("numbers", {"prep": {"scale": "minmax", "unusual": True}}, "random"),
    "not scaled": ("three", {"prep": {"scale": "off", "new_labels": "average"}}, "random"),
    "a new label is refused": ("two", {"prep": {"new_labels": "refuse"}}, "random"),
    "rare outcomes count more": ("two", {"params": {"class_weight": "balanced"}}, "random"),
    "as many as can be handled": ("two", {"handle": "300/1000"}, "random"),
    "made-up rows": ("two", {"smote": True, "prep": {"categories": "target", "groups": 3}}, "group"),
    "made-up rows, three classes": (
        "three",
        {"smote": {"neighbours": 3, "share": 0.8}, "calibrate": "yes"},
        "random",
    ),
    "names in pieces of letters": (
        "numbers",
        {"prep": {"columns": {"city": {"text": "pieces"}}}},
        "names",
    ),
    "a few numbers that sum up the row": ("two", {"prep": {"squeeze": 3, "squeeze_layers": 16, "squeeze_noise": 0.1, "squeeze_rounds": 5}}, "random"),
    "columns that say the same": ("two", {"prep": {"copies": "drop"}}, "copies"),
    "each client counts once": ("numbers", {}, "once"),
    "weights of the rows": ("two", {"params": {"class_weight": "balanced"}}, "weight"),
    "several answers in a cell, parts of dates": (
        "two",
        {"prep": {"text": "answers", "dates": "parts", "groups": 3}},
        "time",
    ),
    "answers and dates found by themselves": ("numbers", {"prep": "auto"}, "random"),
    "outcomes joined under new names": ("three", {"outcomes": {"middle": "low"}}, "random"),
    "chances corrected, three classes": (
        "three",
        {"params": {"class_weight": "balanced"}, "calibrate": "yes"},
        "random",
    ),
    "finer settings of the trees": (
        "numbers",
        {"params": {"min_split_loss": 0.1, "min_child_weight": 3, "max_leaves": 12, "reg_alpha": 0.1}},
        "random",
    ),
    "one curve per column": ("numbers", {"params": {"curves": "yes", "pairs": 2, "n_estimators": 60}}, "random"),
    "order within lists, learned from the differences": (
        "numbers",
        {"within": "client", "top": 3, "target_scale": {"scale": "lists", "answer": "middle"}},
        "group",
    ),
    "yes first within lists": ("two", {"within": ["client"], "metric": "first_right"}, "group"),
    "trees that stop by themselves": ("numbers", {"params": {"n_estimators": "auto", "max_trees": 60}}, "random"),
    "limits, powers and a number of columns": (
        "numbers",
        {
            "prep": {
                "outliers": "iqr", "transform": "power", "label_missing": "common", "numeric_missing": "common",
                "categories": "auto", "select": 8,
            }
        },
        "random",
    ),
    "limits by share, text as labels, not scaled": (
        "two",
        {
            "prep": {
                "outliers": "percentile", "numeric_missing": "zero", "missing_flag": False, "scale": False,
                "max_categories": 5, "text": "labels",
                "dates": "number", "copies": "keep",
            },
            "threshold": 0.3,
        },
        "stratified",
    ),
    "few words, a share of the variation": ("three", {"prep": {"text": "words", "max_words": 5, "pca": 0.9}}, "random"),
    "counted over a size": ("numbers", {"params": {"objective": "poisson"}}, "counted"),
    "a wider range, the same for all": ("numbers", {"range": {"share": 0.9, "width": "same"}, "prep": RICH}, "group"),
    "weights that only count in the scores": ("numbers", {"learn_weight": False}, "weight"),
    "weights of the rows, three classes": ("three", {}, "weight"),
    "costs of mistakes": (
        "two",
        {"params": {"class_weight": "costs"}, "metric": "Cost 5:1", "threshold": "best", "calibrate": "no"},
        "random",
    ),
    "steps of the table": ("numbers", {"steps": STEPS}, "random"),
    "a grid": (
        "two",
        {"grid": {"prep.groups": [0, 3]}, "stop_weak": True, "features": ["a", "income", "city", "plan", "when"]},
        "random",
    ),
    "a search": ("numbers", {"search": {"trials": 2, "space": {"prep.bins": [0, 5]}}}, "random"),
    "saved fixes and a saved preparation": (
        "two",
        {"steps": [{**s, "saved": KEPT} for s in STEPS], "prep": {"saved": KEPT, "bins": 4}},
        "random",
    ),
    "whole preparations beside each other": ("two", {"grid": {"prep": ["auto", {"saved": KEPT, "bins": 3}]}}, "random"),
    "saved values to try": (
        "numbers",
        {"search": {"saved": KEPT, "trials": 2, "space": {"prep.bins": [0, 5]}}},
        "random",
    ),
}  # fmt: skip
# Arguments of a training that do not change what the steps around it get.
NO_SETUP = {
    "store": "the project",
    "model": "what is swapped",
    "seed": "only the draw",
    "threads": "only the speed",
    "split_id": "which split",
    "label": "a name",
    "beside": "in the test of the goals below",
    "advice_from": "only the reason that is kept",
    "progress": "only shown",
    "at": "survival, which networks refuse",
    "within": "survival, which networks refuse",
    "directions": "refused in words, in the last test",
    "seeds": "refused in words, in the last test",
    "from_trial": "in test_networks.py, for a drawing that was deleted since",
    "continue_from": "in test_networks.py, for a drawing that was deleted since",
    "link": "set by the two above",
    "settings_from": "set when a run is trained again",
}
GOALS = ["absolute", "percentage", "quantile", "poisson", "tweedie"]


def orders(seed, rows=360):
    """Made-up orders with blanks, dates, many labels, a sentence and three targets."""
    rng = np.random.default_rng(seed)
    a, income = rng.normal(size=rows), np.exp(rng.normal(3, 1, rows))
    plan = rng.choice(["free", "pro", ""], rows)
    value = np.sin(2 * a) + (plan == "pro") + np.log(income) / 2 + rng.normal(0, 0.3, rows)
    texts = [
        "slow delivery and broken box",
        "great quality would buy again",
        "late but works fine",
        "never again",
    ]
    first = dt.date(2025, 1, 1)
    return pl.DataFrame(
        {
            "id": np.arange(rows) + 1000 * seed,
            "when": [first + dt.timedelta(days=int(i)) for i in np.arange(rows) * 300 // rows],
            "client": rng.integers(0, 60, rows).astype(str),
            "a": pl.Series([None if hide else v for hide, v in zip(rng.random(rows) < 0.1, a.tolist(), strict=True)]),
            "income": income,
            "seen": [dt.datetime(2025, 1, 1) + dt.timedelta(hours=int(i)) for i in rng.integers(0, 9000, rows)],
            "tags": pl.Series([("; ".join(rng.permutation(["new", "gift", "bulk"])[: 1 + i % 3])) if i % 9 else None for i in range(rows)]),
            "city": rng.choice([f"c{i}" for i in range(25)], rows),
            "plan": pl.Series([p or None for p in plan.tolist()]),
            "note": rng.choice(texts, rows),
            "amount": np.exp(value).round(3) + 0.01,
            "left": np.where(value > 2.2, "yes", "no"),
            "tier": np.where(value > 2.6, "high", np.where(value > 1.6, "middle", "low")),
        }
    )  # fmt: skip


def with_readings(rows, many=5):
    """The same orders with the last readings of two sensors, 1 the latest. Some orders have only a few."""
    rng = np.random.default_rng(3)
    there = np.arange(many) < rng.integers(0, many + 1, len(rows))[:, None]
    readings = {(name, k): rng.normal(size=len(rows)) for name in ("heat", "speed") for k in range(many)}
    return rows.with_columns(
        pl.Series(f"{name}_back_{k + 1}", np.where(there[:, k], values, np.nan)).fill_nan(None)
        for (name, k), values in readings.items()
    )


def project(folder, kind, strategy, steps=None, arrive=None, network="simple"):
    task, target = TARGETS[kind]
    others = [t for _, t in TARGETS.values() if t != target]
    more = with_readings if network == "over_time" else lambda rows: rows
    known, fresh = more(orders(0)), more(orders(1, 80))
    if strategy == "copies":  # new rows come without them
        known = known.with_columns(place="p" + pl.col("city"), cents=pl.col("income") * 100)
    if strategy == "names":
        known, fresh = (
            f.with_columns(city="town " + pl.col("city") + (pl.col("client").cast(int) % 12).cast(str))
            for f in (known, fresh)
        )
    known.drop(others).write_csv(folder / "orders.csv")
    fresh = fresh.drop(others)
    fresh.write_csv(folder / "happened.csv")
    fresh.drop(target).write_csv(folder / "new.csv")
    shop = lc.create(folder / "shop", task=task)
    (arrive or lc.Project.add)(shop, folder / "orders.csv")
    role = {
        "group": {"client": "group"},
        "once": {"client": "group"},
        "time": {"when": "time"},
        "weight": {"income": "weight"},
    }.get(strategy, {})
    shop.roles("orders", **{target: "target", "id": "id"}, **role)
    if strategy == "cleaned":
        steps = [
            *(steps or []),
            {"op": "derive", "name": "pounds", "formula": "in_unit(concat(income, ' kg'), 'lb')"},
        ]
    if steps:
        shop.steps("orders", steps)
    if strategy == "meant":
        order = {"kind": "steps", "order": ["free", "pro"]}
        shop.names("orders", plan=order, city={"kind": "labels"})
    if strategy == "cleaned":  # the file keeps its names, and new rows come with those
        shop.rename("orders", {"a": "Score a", "client": "Client no", target: f"Is {target}"})
        shop.rules("orders", [{"formula": "income > 0", "level": "stop"}, {"formula": "[Score a] < 2"}])
    if strategy == "once":
        shop.roles("orders", each_id_once=True)
    if strategy == "counted":
        shop.count_over("orders", "income")
    shop.split(
        "orders",
        None
        if strategy in ("random", "counted", "weight", "once", "copies", "names", "cleaned", "meant")
        else strategy,
        folds=3,
    )
    if "custom_network" in SWAPS:
        shop.save_network("own", networks.template(network))
    if kind == "two":
        shop.add_metric("Cost 5:1", costs=COSTS)
    return shop


def with_codes(shop, path):
    """From a survey program: 1 and 2 in place of the plans, with their names beside them."""
    codes = {"free": 1.0, "pro": 2.0}
    for file in (path, path.with_name("happened.csv"), path.with_name("new.csv")):
        rows = pl.read_csv(file, schema_overrides={"client": pl.String})
        rows.with_columns(
            plan=pl.col("plan").replace_strict(codes, default=None, return_dtype=int)
        ).write_csv(file)
    rows = pl.read_csv(path, schema_overrides={"client": pl.String}, try_parse_dates=True)
    names = {"plan": {number: name for name, number in codes.items()}}
    pyreadstat.write_sav(rows, str(path.with_suffix(".sav")), variable_value_labels=names)
    shop.add(path.with_suffix(".sav"))


def of_two_files(shop, path):
    """One table of a folder, where the second file calls a column by another name."""
    lines, months = path.read_text().splitlines(keepends=True), path.with_name("months")
    months.mkdir()
    (months / "a.csv").write_text("".join(lines[:200]))
    (months / "b.csv").write_text("".join([lines[0].replace("income", "earned"), *lines[200:]]))
    shop.add(months, "orders", as_one=True, same={"earned": "income"})


def from_python(shop, path):
    shop.add(pl.read_csv(path, try_parse_dates=True), "orders", origin="orders of the shop database")


def with_the_rest_of_the_row(shop, path):
    """Half of the columns are in another table, which was matched and saved."""
    rows = pl.read_csv(path, schema_overrides={"client": pl.String})
    there = ["income", "city", "plan"]
    rows.select("id", *there).reverse().write_csv(path.with_name("rest.csv"))
    rows.drop(there).write_csv(path.with_name("first.csv"))
    shop.add(path.with_name("first.csv"))
    shop.add(path.with_name("rest.csv"))
    shop.combine("first", "rest", on="id", save="orders")


def updated(shop, path):
    """The file grew after it was added."""
    whole = path.read_text()
    path.write_text("".join(whole.splitlines(keepends=True)[:300]))
    shop.add(path)
    path.write_text(whole)
    assert shop.refresh("orders")["fresh"]


ARRIVALS = [with_codes, of_two_files, from_python, with_the_rest_of_the_row, updated]


def params_of(model, params=None):
    """The same settings with another model: what it aims for stays, and the rest is as usual."""
    quick = {"custom_network": {"network": "own", "max_epochs": 6}, TREE: {"n_estimators": 20}}
    return {**quick.get(model, {}), **(params or {})}


def missing_from(setups):
    """Settings of the preparation, the target and the training that no setup tries."""
    options = [options for _, options, _ in setups.values()]
    preps = [core.AUTO_PREP if o.get("prep") == "auto" else o.get("prep", {}) for o in options]
    preps += [own for prep in preps for own in prep.get("columns", {}).values()]
    tried = {(name, str(prep[name])) for prep in preps for name in prep}
    usual = {(name, str(value)) for name, value in core.DEFAULT_PREP.items()}
    missing = [f"prep.{name}" for name in core.DEFAULT_PREP if name not in {n for n, _ in tried - usual}]
    missing += [
        f"prep.{name}={choice}"
        for name, choices in core.PREP_CHOICES.items()
        for choice in choices
        if (name, choice) not in tried | usual
    ]
    missing += [
        f"prep.columns.{name}" for name in ("against", "against_rows") if name not in {n for n, _ in tried}
    ]
    names = {name for o in options for name in o}
    missing += [
        name for name in inspect.signature(training.train).parameters if name not in names | set(NO_SETUP)
    ]
    weights = {o.get("params", {}).get("class_weight", "none") for o in options}
    missing += [f"class_weight={way}" for way in core.CLASS_WEIGHTS if way not in weights]
    missing += [
        f"calibrate={way}" for way in ("yes", "no") if way not in {o.get("calibrate") for o in options}
    ]
    split = {(kind, "weight" if strategy == "weight" else "") for kind, _, strategy in setups.values()}
    missing += [
        f"{kind}, {way or 'no weights'}"
        for kind in TARGETS
        for way in ("", "weight")
        if (kind, way) not in split
    ]
    strategies = {strategy for _, _, strategy in setups.values()}
    return missing + [f"split={way}" for way in core.STRATEGIES if way not in strategies]


def test_every_setting_is_tried_with_another_model():
    assert not missing_from(SETUPS), "Put these in SETUPS, or say in NO_SETUP why they need no trial."
    few = {name: setup for name, setup in SETUPS.items() if name.startswith("usual")}
    assert {"prep.pca", "prep.outliers=iqr", "log_target", "class_weight=costs", "split=group"} <= set(
        missing_from(few)
    )
    assert set(NO_SETUP) < set(inspect.signature(training.train).parameters)


def walk(shop, run, folder, model, options):
    """Every step after a training. Gives what is compared between models."""
    about = {"outcome": "high"} if core.is_multiclass(run["spec"]) else {}
    seen = {}
    assert shop.preview_prep(model, options.get("prep"))
    shop.note(run, "Tried in place of the tree.", tags=["swap"], favourite=True)
    simple = shop.train("ridge" if run["task"] == "regression" else "logistic")
    shop.compare(run, simple)
    beside = shop.side_by_side(run, simple)
    assert beside["comparable"] and sum(
        beside["agreement"][k] for k in ("both_right", "both_wrong", "only_first", "only_second")
    )
    assert set(run.get("simple_guess", {}).values()) <= {"middle", "best", "answer"}
    seen["looked at for weak spots"] = shop.weak_spots(run)["columns"]
    seen["result"] = [part["key"] for part in shop.summary(run, add=True)["more"]]
    slices = shop.slices(run, "plan")["groups"]
    assert all(
        s["range"]["low"] <= s["range"]["score"] <= s["range"]["high"]
        for s in slices
        if s["range"]["low"] is not None
    )
    seen["slices"] = [s["rows"] for s in slices]
    seen["worst rows"] = {frozenset(e["values"]) for e in shop.largest_errors(run)}
    seen["report"] = report_of(shop, run)
    row = shop.explain_row(run, id=5, **about)
    seen["explained"] = {c["feature"] for c in row["contributions"]}
    number = (
        "income" if "income" in run["spec"]["features"] else "a"
    )  # where the income is the weight of a row
    tried = shop.try_row(run, {number: 1e3, "city": None}, id=5, **about)
    assert tried["now"]["number"] is not None and any(
        f"{number}: 1 value is far outside" in n for n in tried["notes"]
    )
    seen["tried"] = sorted(tried["values"]), sorted(tried["was"]["answer"])
    shop.explain_rows(run, **about)
    shop.shap_values(run, **about)
    shop.importance(run)
    assert (
        shop.prepared(run).height
        == store_files.read(shop.store.path / "splits" / run["split"] / "dev").height
    )
    for column in [c for c in ("income", "city") if c in run["spec"]["features"]]:
        shop.partial_dependence(run, column, **about)
    prep = options.get("prep") if isinstance(options.get("prep"), dict) else {}  # or "auto"
    own = prep.get("columns", {})
    fitted = json.loads((shop.store.path / "runs" / run["id"] / "model.json").read_text())
    compared = {name: s["against"] for name, s in own.items() if "against" in s}
    assert {s["of"][0]: s["of"][1] for s in fitted["prep"] if s["kind"] == "against"} == compared
    if own.get("city", {}).get("text") == "pieces" and not prep.get("text"):
        assert {s["name"] for s in fitted["prep"] if s["kind"] == "pieces"} == {"city"}
    seen["out of fold"] = shop.out_of_fold(run).columns
    seen["test rows"] = shop.final_evaluation(run, "Ada")["rows"]
    assert shop.report(folder / "report.html")["results"] and "Not yet" not in shop.summary(run)["text"]
    shop.predict(run, folder / "new.csv", folder / "said.csv", reasons=2)
    seen["answers"] = pl.read_csv(folder / "said.csv").columns
    # One version in use: scored by its name, one row at a time, and watched.
    shop.register(run, "orders", meant_for="planning", not_meant_for="prices", contact="Ada")
    assert "Meant for: planning" in shop.model_card("orders@1")["text"]
    assert shop.lineage(folder / "said.csv")["run"]["id"] == run["id"]
    version = registry.resolve(shop.store, "orders@1")
    scorer = Scorer(version, "orders@1")
    with watch.recorder_for(version, None) as recorder:
        score_file(scorer, folder / "new.csv", folder / "again.csv", reasons=2, recorder=recorder)
    assert pl.read_csv(folder / "again.csv").equals(pl.read_csv(folder / "said.csv"))
    seen["outcomes"] = shop.add_outcomes("orders@1", folder / "happened.csv")["added"]
    assert shop.live_use("orders@1", min_rows=50)["accuracy"]
    shop.drift("orders@1", folder / "new.csv", min_rows=50)
    records = pl.read_csv(folder / "new.csv", schema_overrides={"client": pl.String}).head(3).to_dicts()
    assert len(scorer.records(records)[0]) == 3
    records = [{c: r[c] for c in core.read_inputs(run["spec"])} for r in records]
    done = scorer.each_record(
        [records[0], {**records[1], "a": "a lot"}, {**records[2], "a": 1e6}], strict=True
    )
    assert done.places == [0], done.errors
    assert [e["row"] for e in done.errors] == [2, 3]
    assert not scorer.each_record(records).errors
    about = create_app(version).openapi()
    seen["described"] = [about["components"]["schemas"][k]["required"] for k in ("Row", "Answer")]
    sent = about["paths"]["/v1/predict"]["post"]["requestBody"]["content"]["application/json"]["example"]
    assert len(scorer.records(sent["rows"])[0]) == 1
    if run["task"] == "classification" and not core.is_multiclass(run["spec"]):
        assert shop.outcomes_arrive("orders", silence="no", after=20)["silence"] == "no"
    assert shop.live_use("orders@1", min_rows=50)["arrival"]["arrive"] == "all"
    shop.export(run, folder / "exported", score_table="orders")
    # The version moves to another project, where it answers the same, and then goes out of use there and back again.
    shop.package("orders@1", folder / "orders.lcml")
    other = lc.create(folder / "other", task=run["task"])
    assert other.add_model(folder / "orders.lcml")["version"] == 1
    moved = Scorer(registry.resolve(other.store, "orders@1"), "orders@1")
    score_file(moved, folder / "new.csv", folder / "moved.csv", reasons=2)
    assert pl.read_csv(folder / "moved.csv").equals(pl.read_csv(folder / "said.csv"))
    other.withdraw("orders@1", by="Ada", reason="only a try")
    with pytest.raises(core.PipelineError, match="out of use"):
        other.package("orders@1", folder / "refused.lcml")
    with TestClient(create_app(registry.resolve(other.store, "orders@1"))) as client:
        assert client.post("/v1/predict", json=sent).status_code == 503
    other.put_back("orders@1", by="Ada", reason="it was fine")
    with TestClient(create_app(registry.resolve(other.store, "orders@1"))) as client:
        assert client.post("/v1/predict", json=sent).status_code == 200
    assert shop.keep_live_use("orders", 30)["keep"] == 30
    assert shop.live_use("orders@1", min_rows=50)["accuracy"]
    # The month after: learned again with the outcomes of use, beside the version before, and all of it with a new file.
    newer = shop.renew("orders@1", folder / "new.csv")
    seen["learned again"] = newer["added"]
    learned = training.get_run(shop.store, newer["run"])
    assert learned["threshold_rule"] == run["threshold_rule"] and learned["metric"] == run["metric"]
    if not run["threshold_rule"]:
        assert learned["spec"]["threshold"] == run["spec"]["threshold"]
    seen["beside the one before"] = shop.compare_versions(newer["model"], "orders@1")["rows"]
    known = pl.read_csv(folder / "orders.csv", infer_schema=False)
    first = (
        pl.read_csv(folder / "first.csv", n_rows=0).columns
        if "first" in shop.store.manifest()["tables"]
        else known.columns
    )
    pl.concat([known, known.head(40).with_columns(id="9" + pl.col("id"))]).select(first).write_csv(
        folder / "next.csv"
    )  # a combination is made again from the new file of its first table
    again = shop.again(
        "orders" if len(first) == known.width else "first", folder / "next.csv", runs=[run["id"]]
    )
    assert not again["runs_failed"] and len(again["runs"]) == 1, again["runs_failed"]
    titles = [r["title"].replace(run["label"], "the model") for r in again["results"]]
    seen["made again"] = again["tables"][0]["rows"], titles
    return seen


def report_of(shop, run):
    """The report with this run: its numbers in a text, how it was done, and trained again on the same rows."""
    page = shop.report()
    numbers = page.numbers()
    place, name = next((place, name) for place in numbers for name in numbers[place])
    page.text(f"The first number is {{{place}: {name}}}.")
    said = page.methods()
    assert any(run["id"] in str(part) for part in said["parts"])
    again = page.update([1])
    assert not again["stayed"] and [r["changed"] for r in again["updated"]] == [0], again
    page.keep_old()
    # Not the numbers themselves: a score for amounts has none where a model says less than 0.
    return [part["title"] for part in said["parts"]]


@pytest.mark.parametrize("setup", SETUPS)
def test_a_network_in_the_place_of_a_tree_keeps_every_step_working(torch, tmp_path, setup):
    kind, options, strategy = SETUPS[setup]
    options = dict(options)
    steps, task = options.pop("steps", None), TARGETS[kind][0]
    walked, swaps = {}, SWAPS
    if "class_weight" in options.get("params", {}):
        swaps = SWAPS[:1]  # the other one has no such setting
    for model in [TREE, *swaps]:
        folder = tmp_path / model
        folder.mkdir()
        shop = project(folder, kind, strategy, steps)
        asked = {k: v for k, v in options.items() if k != "outcomes"}
        if "outcomes" in options:
            shop.outcomes("orders", options["outcomes"])
            shop.split("orders", folds=3)
        known = core.model_settings(model, task)
        params = {name: value for name, value in options.get("params", {}).items() if name in known}
        run = shop.train(model, **{**asked, "params": params_of(model, params)})
        for name in (
            "prep",
            "log_target",
            "target_scale",
            "metric",
            "features",
        ):  # what was set stays as it was set
            assert (
                name not in options or name == "prep" or run["spec"].get(name, run.get(name)) == options[name]
            )
        walked[model] = walk(shop, run, folder, model, options)
    for model in swaps:
        assert walked[model] == walked[TREE]


@pytest.mark.parametrize("arrive", ARRIVALS)
def test_however_the_rows_came_in_a_network_takes_the_place_of_a_tree(torch, tmp_path, arrive):
    walked = {}
    for model in [TREE, *SWAPS]:
        folder = tmp_path / model
        folder.mkdir()
        shop = project(folder, "two", "random", arrive=arrive)
        walked[model] = walk(shop, shop.train(model, params=params_of(model)), folder, model, {})
    assert all(walked[model] == walked[TREE] for model in SWAPS)


def test_a_network_that_reads_a_log_keeps_every_step_working(torch, tmp_path):
    walked = {}
    for model in (TREE, "custom_network"):
        folder = tmp_path / model
        folder.mkdir()
        shop = project(folder, "two", "random", network="over_time")
        walked[model] = walk(shop, shop.train(model, params=params_of(model)), folder, model, {})
    assert walked[TREE] == walked["custom_network"]


LEARNS = {
    "eight": {"warm_up": 2, "average_weights": "yes", "optimizer": "muon", "output.smoothing": 0.1, "output.starts_at": "share"},
    "ranges": {"second_memory": 0.95},
}  # fmt: skip


@pytest.mark.parametrize("way", LEARNS)
def test_the_ways_of_learning_keep_every_step_working(torch, tmp_path, way):
    walked = {}
    for model in (TREE, "custom_network"):
        folder = tmp_path / model
        folder.mkdir()
        shop = project(folder, "two", "random", network="eight")
        if way == "ranges":
            graph = networks.template("eight")
            graph["nodes"][0] = {"id": "input_1", "kind": "tokens", "settings": {"numbers": "ranges"}}
            graph["nodes"].insert(1, {"id": "row", "kind": "pool", "settings": {"how": "all"}})
            graph["edges"] = [["input_1", "row"], ["row", "dense_1"], *graph["edges"][1:]]
            shop.save_network("own", graph)
        own = LEARNS[way] if model == "custom_network" else {}
        walked[model] = walk(shop, shop.train(model, params=params_of(model, own)), folder, model, {})
    assert walked[TREE] == walked["custom_network"]


def test_a_range_keeps_every_step_working(torch, tmp_path):
    shop = project(tmp_path, "numbers", "random")
    graph = networks.template("eight")
    graph["nodes"][-1]["settings"]["loss"] = "range"
    shop.save_network("own", graph)
    run = shop.train("custom_network", params=params_of("custom_network"))
    walk(shop, run, tmp_path, "custom_network", {})
    shop.predict(run, tmp_path / "new.csv", tmp_path / "said.csv", output="range")
    said = pl.read_csv(tmp_path / "said.csv")
    assert (said["amount_low"] <= said["amount"]).all() and (said["amount"] <= said["amount_high"]).all()


@pytest.mark.parametrize("goal", GOALS)
def test_what_a_tree_aims_for_carries_over_to_a_drawn_network(torch, tmp_path, goal):
    assert set(GOALS) == set(core.OBJECTIVES) - {"squared"}
    shop = project(tmp_path, "numbers", "random")
    own = {"objective": goal, "quantile": 0.8}
    tree = shop.train(TREE, params=params_of(TREE, own))
    run = shop.train("custom_network", params=params_of("custom_network", own), beside=["tree"])
    assert run["network"]["loss"]["loss"] == goal
    beside = training.get_run(shop.store, run["beside"][0]["run"])
    assert beside["spec"]["params"]["objective"] == goal
    assert (tree["curves"].get("level") is None) == (run["curves"].get("level") is None)
    row = shop.explain_row(run, id=5)
    assert (row.get("scale") == "log") == (goal in core.LOG_OBJECTIVES)
    if goal in core.LOG_OBJECTIVES:
        assert shop.out_of_fold(run)["predicted"].min() > 0
        assert np.exp(row["total"]) == pytest.approx(row["prediction"])


def test_what_a_drawn_network_cannot_do_is_said_in_words(torch, tmp_path):
    shop = project(tmp_path, "numbers", "random")
    for goal in ("percentage", *core.LOG_OBJECTIVES):  # as for the trees
        with pytest.raises(core.PipelineError, match="already works with ratios"):
            shop.train(
                "custom_network", params=params_of("custom_network", {"output.loss": goal}), log_target=True
            )
    for model in SWAPS:  # the form keeps the directions, and uses them again with a tree
        with pytest.raises(core.PipelineError, match="cannot keep a direction"):
            shop.train(model, params=params_of(model), directions={"income": "up"})
        with pytest.raises(
            core.PipelineError, match="Averaging several seeds is for LightGBM, XGBoost and CatBoost"
        ):
            shop.train(model, params=params_of(model), seeds=5)
    with pytest.raises(core.PipelineError, match="custom_network"):
        shop.train("stack", params={"models": ["ridge", "custom_network"]})


def sold(shops=2, days=140, plan=7):
    """Made-up daily sales of shops with a promotion. The last days are a plan."""
    rng, t = np.random.default_rng(0), np.arange(days + plan)
    parts = []
    for i in range(shops):
        promo = (rng.random(len(t)) < 0.15).astype(int)
        value = (
            100 * (i + 1) * (1 + 0.2 * np.sin(2 * np.pi * t / 7) + 0.4 * promo) * rng.normal(1, 0.05, len(t))
        )
        day = [dt.date(2024, 1, 1) + dt.timedelta(days=int(d)) for d in t]
        known = [round(v, 1) if d < days else None for d, v in enumerate(value.tolist())]
        parts.append(
            pl.DataFrame({"day": day, "shop": f"s{i}", "area": "Coast", "promo": promo, "sales": known})
        )
    return pl.concat(parts)  # fmt: skip


def walk_forecast(shop, model, folder):
    """Every step around a forecast. Gives what must not depend on the model."""
    params = {"n_estimators": 20} if "n_estimators" in pf.FORECASTERS[model]["params"] else {}
    if model == "custom_network":
        shop.save_network("mine", shop.network("simple"))
        params = {"network": "mine", "max_epochs": 5}
    run = shop.train(model, params=params)
    shop.note(run, "Tried in place of another.", favourite=True)
    shop.compare(run, shop.train("last_value"))
    seen = {"result": shop.summary(run, add=True)["text"] != ""}
    seen["out of fold"] = shop.out_of_fold(run).columns
    seen["test rows"] = shop.final_evaluation(run, "Ada")["rows"]
    said = shop.forecast(run, folder / "sold.csv")
    seen["answers"] = said.columns, said.height, said["sales"].null_count()
    shop.register(run, "demand")
    shop.predict(run, folder / "sold.csv", folder / "said.csv")
    shop.drift("demand@1", folder / "sold.csv")
    shop.export(run, folder / "exported", score_table="sold")
    assert shop.report(folder / "report.html")["results"]
    return seen


def test_every_forecaster_keeps_the_steps_around_it_working(tmp_path, torch, made_up_weights):
    """Season, holidays, a column known ahead, ranges and totals: set once, whatever model comes next."""
    walked = {}
    pretrained.add_file(made_up_weights)
    for model in pf.FORECASTERS:
        folder = tmp_path / model
        folder.mkdir()
        sold(days=200).write_csv(folder / "sold.csv")  # long enough for a network over the whole past
        shop = lc.create(folder / "shop", task="forecasting")
        shop.add(folder / "sold.csv")
        shop.roles("sold", sales="target", day="time", shop="group", promo="ahead")
        shop.split("sold", horizon=7, folds=3, events={"2024-03-31": "Easter"}, levels=["area"])
        walked[model] = walk_forecast(shop, model, folder)
    assert all(seen == walked["baseline"] for seen in walked.values())


def test_every_model_of_time_keeps_the_steps_around_it_working(tmp_path):
    """Dates become the time and the event once; the curve, the split and rows under way do not mind the model."""
    rng, first = np.random.default_rng(0), dt.date(2015, 1, 1)
    start, size = rng.integers(0, 3000, 500), rng.normal(size=500).round(2)
    end = start + 1500 * rng.weibull(2, 500) * np.exp(-0.3 * size)
    day = lambda d: str(first + dt.timedelta(days=int(d)))  # noqa: E731
    rows = {
        "built": [day(d) for d in start],
        "failed": [day(d) if d < 3650 else None for d in end],
        "size": size,
    }
    pl.DataFrame(rows, strict=False).write_csv(tmp_path / "parts.csv")
    pl.DataFrame({"built": ["2020-01-01"] * 3, "size": [0.1] * 3, "age": [0.5, 3, 5]}).write_csv(
        tmp_path / "now.csv"
    )
    shop = lc.create(tmp_path / "wear", task="survival")
    shop.add(tmp_path / "parts.csv")
    shop.watched("parts", "built", "failed", day(3650), unit="years")
    shop.split("parts")
    walked = {}
    for model in core.SURVIVAL_MODELS:
        folder = tmp_path / model
        run = shop.train(model, at=2)
        shop.compare(run, shop.train("cox", at=2))
        seen = {
            "result": shop.summary(run, add=True)["text"] != "",
            "test rows": shop.final_evaluation(run)["rows"],
        }
        for name, options in (("start", {"output": "both"}), ("under way", {"since": "age", "ahead": 2})):
            shop.predict(run, tmp_path / "now.csv", folder / "said.csv", **options)
            seen[name] = pl.read_csv(folder / "said.csv").columns
        shop.register(run, model)
        shop.drift(f"{model}@1", tmp_path / "now.csv", min_rows=1)
        shop.export(run, folder / "exported", score_table="parts")
        with TestClient(
            create_app(registry.resolve(shop.store, f"{model}@1"), watch=folder / "use")
        ) as client:
            rows = [{"built": "2020-01-01", "size": s} for s in (0.1, -1)]
            said = client.post("/v1/predict", json={"rows": rows})
            ids = said.json()["prediction_ids"]
            told = [{"id": i, "actual": True, "after": 1.5} for i in ids]
            seen["matched"] = client.post("/v1/outcomes", json={"outcomes": told}).json()["matched"]
        shop.collect_live_use(f"{model}@1", folder / "use")
        shop.outcomes_arrive(model, complete=str(dt.date.today() - dt.timedelta(days=1)))
        live = shop.live_use(f"{model}@1")
        seen["in use"] = [live["known"], live["chances"]["unit"], live["waiting"]["why"]]
        walked[model] = seen
    assert walked["cox"]["matched"] == 2 and walked["cox"]["in use"] == [2, "years", "still"]
    assert shop.report(tmp_path / "report.html")["results"]
    assert walked["cox"]["under way"] == ["has_failed_within_2"]
    assert all(seen == walked["cox"] for seen in walked.values())


@pytest.mark.parametrize("model", ["custom_network", "neural_network"])
def test_where_there_is_no_network_yet_it_is_said_in_words(tmp_path, model):
    shop, lasts = lc.create(tmp_path / "p", task="survival"), np.arange(1, 201)
    pl.DataFrame({"days": lasts, "over": ["yes", "no"] * 100, "x": lasts % 7}).write_csv(tmp_path / "t.csv")
    shop.add(tmp_path / "t.csv")
    shop.roles("t", days="target", over="event")
    shop.split("t")
    with pytest.raises(core.PipelineError) as said:
        shop.train(model)
    assert "lightgbm" in str(said.value)


# ---- without a target: another method for groups or unusual rows


def visitors(seed=0, rows=2400):
    """Three clear kinds of visitors, a few of them far too expensive, and what somebody found out about those."""
    rng = np.random.default_rng(seed)
    kind = rng.choice(3, rows, p=[0.5, 0.3, 0.2])
    spend = np.array([20, 60, 120])[kind] + rng.normal(0, 6, rows)
    spend[:12] = rng.uniform(700, 900, 12)
    return pl.DataFrame(
        {
            "id": np.arange(rows) + 10_000 * seed,
            "spend": spend,
            "visits": np.array([2, 12, 5])[kind] + rng.normal(0, 1, rows),
            "city": np.where(rng.random(rows) < 0.8, np.array(["Oslo", "Rome", "Lima"])[kind], "Paris"),
            "fraud": np.where(np.arange(rows) < 12, "yes", "no"),
        }
    )


@pytest.fixture
def visits(tmp_path):
    visitors().write_csv(tmp_path / "visitors.csv")
    visitors(1, 300).drop("fraud").write_csv(tmp_path / "new.csv")
    p = lc.create(tmp_path / "visits")
    p.add(tmp_path / "visitors.csv")
    p.roles("visitors", id="id")
    return p


def everywhere(p, run, folder, version):
    """The answers in a file, after checking that HTTP, a stream and an export say the same."""
    folder.mkdir()
    p.predict(run, folder.parent / "new.csv", folder / "said.csv", output="both")
    said = pl.read_csv(folder / "said.csv")
    rows = pl.read_csv(folder.parent / "new.csv").head(20).to_dicts()
    place = registry.resolve(p.store, version)
    client = TestClient(create_app(place))
    first = said.drop("id").head(20).to_dicts()
    over_http = [client.post("/v1/predict", json={"rows": [r]}).json()["predictions"][0] for r in rows]
    (folder / "in.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    run_stream(
        registry.OpenBundle(place).scorer, FileSource(folder / "in.jsonl", folder / "at.json"),
        JsonlSink(folder / "out.jsonl"), JsonlSink(folder / "bad.jsonl"), follow=False,
    )  # fmt: skip
    streamed = [json.loads(line) for line in (folder / "out.jsonl").read_text().splitlines()]
    for given in (over_http, streamed):
        assert [{k: row[k] for k in first[0]} for row in given] == first
    p.export(run, folder / "exported", score_table="visitors", output="both")
    done = execute(folder / "exported")
    assert done.returncode == 0, done.stdout + done.stderr
    assert pl.read_csv(folder / "exported" / "predictions.csv").columns == said.columns
    return said


def test_another_method_for_groups(visits, tmp_path):
    kept = {"features": ["spend", "visits", "city"], "prep": {"numeric_missing": "mean"}}
    old = visits.find_groups("visitors", 3, **kept)
    visits.name_groups(old, {1: "one", 2: "two", 3: "three"})
    new = visits.find_groups("visitors", 3, method="gaussian_mixture", **kept)
    for setting in ("features", "prep"):
        assert new["spec"][setting] == old["spec"][setting]
    assert len(new["result"]["groups"]) == 3
    # Numbers get a new meaning, so names are offered and never taken by themselves.
    assert {g["offered"]["name"] for g in new["result"]["groups"]} == {"one", "two", "three"}
    assert not any(g.get("name") for g in new["result"]["groups"])
    visits.name_groups(new, offered=True)

    visits.register(old, "kinds", meant_for="planning", not_meant_for="prices", contact="Ada")
    visits.promote("kinds", 1, by="Ada", reason="first")
    visits.register(new, "kinds")
    before = everywhere(visits, old, tmp_path / "old", "kinds@1")
    after = everywhere(visits, new, tmp_path / "new", "kinds@2")
    assert before.columns == ["id", "group", "group_name", "group_distance"]
    assert after.columns == ["id", "group", "group_name", "group_probability"]
    assert (before["group_name"] == after["group_name"]).mean() > 0.95
    # Nothing given: the clearest number, by the measure that fits the method.
    assert visits.find_groups("visitors", method="gaussian_mixture")["trials"][0]["bic"] is not None


@pytest.mark.parametrize(
    "method", ["isolation_forest", "neighbours", "autoencoder", "ecod", "hbos", "gmm", "mcd"]
)
def test_another_method_for_unusual_rows(visits, tmp_path, method, request):
    if method == "autoencoder":
        request.getfixturevalue("torch")
    kept = {"handle": "12/2400", "known": "fraud=yes", "features": ["spend", "visits", "city"]}
    old = visits.find_unusual("visitors", **kept)
    new = visits.find_unusual("visitors", method=method, **kept)
    for setting in ("features", "prep"):
        assert new["spec"][setting] == old["spec"][setting]
    assert new["handle"] == old["handle"] and new["known"]["known"] == old["known"]["known"] == 12
    # Another scale of the score, so the limit is learned again. The number of rows to check stays.
    assert new["result"]["threshold"] != old["result"]["threshold"]
    assert old["result"]["flagged"] == 12
    # Bars of a histogram give many rows the same score, and equal scores fall on the same side of the limit.
    assert new["result"]["flagged"] == 12 or (method == "hbos" and 12 < new["result"]["flagged"] < 24)
    assert visits.compare_unusual(old, new)["flagged_by_any"] >= 12

    visits.register(old, "odd")
    visits.promote("odd", 1, by="Ada", reason="first", waive=True)
    visits.register(new, "odd")
    before = everywhere(visits, old, tmp_path / "old", "odd@1")
    assert before.columns == everywhere(visits, new, tmp_path / "new", "odd@2").columns


def test_a_new_version_without_a_target(visits, tmp_path):
    """Called in the same way, but nobody finds out by accident that the answers mean something else."""
    old, new = (visits.find_groups("visitors", 3, seed=seed, features=["spend", "visits"]) for seed in (1, 2))
    for run in (old, new):
        visits.register(run, "kinds", meant_for="planning", not_meant_for="prices", contact="Ada")
    asked = [
        TestClient(create_app(registry.resolve(visits.store, f"kinds@{v}"))).get("/v1/schema") for v in (1, 2)
    ]
    assert asked[0].json()["inputs"] == asked[1].json()["inputs"]
    visits.promote("kinds", 1, by="Ada", reason="first")
    with pytest.raises(core.PipelineError, match="same meaning as production"):
        visits.promote("kinds", 2, by="Ada", reason="newer")
    assert visits.promote("kinds", 2, by="Ada", reason="told everybody", waive=True)["waived"] == [
        "same meaning as production"
    ]
    # The rows it learned from are its own beginning.
    assert visits.drift("kinds@2", "visitors", min_rows=100)["prediction"]["psi"] == pytest.approx(0)


def test_from_patterns_to_a_target(visits, tmp_path):
    """Groups and unusualness become inputs that are learned in every fold, and the known cases the target."""
    visits.find_groups("visitors", 3)
    visits.find_unusual("visitors", known="fraud=yes", rest_checked=True)
    actions.set_task(visits.store, "classification")
    visits.roles("visitors", fraud="target")
    visits.split("visitors", folds=3)
    run = visits.train("logistic", prep={"groups": 3, "unusual": True})
    assert "fraud" not in run["spec"]["features"] and run["summary"]
    # From now on, the locked test rows stay out of a search for patterns too.
    assert visits.find_unusual("visitors")["rows"] < 2400
    visits.register(run, "fraud")
    scorer = Scorer(registry.resolve(visits.store, "fraud@1"), "fraud@1")
    score_file(scorer, tmp_path / "new.csv", tmp_path / "said.csv")
    assert pl.read_csv(tmp_path / "said.csv").height == 300


def test_weights_stop_a_method_that_cannot_count_by_them(visits):
    visits.steps(
        "visitors", [{"op": "derive", "name": "people", "formula": "visits * 0 + 1 + (spend > 100)"}]
    )
    visits.roles("visitors", people="weight")
    assert visits.find_groups("visitors", 3)["spec"]["weight"] == "people"
    with pytest.raises(core.PipelineError, match="Groups with k-means can"):
        visits.find_groups("visitors", 3, method="gaussian_mixture")
    for method in ("distance", "isolation_forest", "neighbours", "autoencoder", "ecod", "hbos", "gmm", "mcd"):
        with pytest.raises(core.PipelineError, match="Groups with k-means can"):
            visits.find_unusual("visitors", method=method)
    assert "weight" not in visits.find_unusual("visitors", learn_weight=False)["spec"]


def test_a_checked_list_trains_every_model(tmp_path):
    """From flagged rows to a target: every model takes the same table, learns without the weights and is scored
    with them, and its answers come out at every door."""
    rng = np.random.default_rng(5)
    real = rng.random(3000) < 0.06
    table = pl.DataFrame(
        {
            "id": np.arange(3000),
            "amount": rng.normal(0, 1, 3000) + 3 * real,
            "speed": rng.normal(0, 1, 3000) - 2 * real,
            "city": rng.choice(["Oslo", "Rome"], 3000),
        }
    )
    table.write_csv(tmp_path / "visitors.csv")
    table.head(200).write_csv(tmp_path / "new.csv")
    p = lc.create(tmp_path / "project")
    p.add(tmp_path / "visitors.csv")
    p.roles("visitors", id="id")
    made = p.make_list(p.find_unusual("visitors", handle="60/1000"), kind="csv")
    sheet = pl.read_csv(made["path"])
    sheet.with_columns(verdict=pl.Series(["yes" if real[i] else "no" for i in sheet["id"]])).write_csv(
        tmp_path / "back.csv"
    )
    checked = p.read_list(1, tmp_path / "back.csv", "checked")
    actions.set_task(p.store, "classification")
    p.save_network("own", networks.template("simple"))
    p.split(checked["table"], folds=3)
    swaps = SWAPS if importlib.util.find_spec("torch") else SWAPS[1:]
    for number, model in enumerate(["logistic", "lightgbm", *swaps], 1):
        run = p.train(model, params=params_of(model))
        assert run["spec"]["weight"] == "stands_for" and run["spec"]["learn_weight"] is False, model
        assert run["spec"]["features"] == ["amount", "speed", "city"], model
        p.register(run, f"real{number}")
        scorer = Scorer(registry.resolve(p.store, f"real{number}@1"), f"real{number}@1")
        score_file(scorer, tmp_path / "new.csv", tmp_path / f"said{number}.csv")
        assert pl.read_csv(tmp_path / f"said{number}.csv").height == 200, model
        assert p.drift(f"real{number}@1", tmp_path / "new.csv", min_rows=100)["columns"], model
