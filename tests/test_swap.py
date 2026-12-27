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
from lowcodeml import actions, networks, registry, training, watch
from lowcodeml import portable as core
from lowcodeml.scoring import Scorer, score_file
from lowcodeml.serve import create_app
from lowcodeml.stream import FileSource, JsonlSink, run_stream

TREE = "xgboost" if importlib.util.find_spec("xgboost") else "lightgbm"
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
    "columns with new names, units and rules": ("two", {}, "cleaned"),
    "scaled by quartiles": (
        "two",
        {"prep": {"scale": "robust", "categories": "target", "interactions": 2}},
        "random",
    ),
    "scaled from 0 to 1": ("numbers", {"prep": {"scale": "minmax", "unusual": True}}, "random"),
    "not scaled": ("three", {"prep": {"scale": "off"}}, "random"),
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
    "progress": "only shown",
    "at": "survival, which networks refuse",
    "within": "survival, which networks refuse",
    "directions": "refused in words, in the last test",
    "seeds": "refused in words, in the last test",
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
    if strategy == "cleaned":  # the file keeps its names, and new rows come with those
        shop.rename("orders", {"a": "Score a", "client": "Client no", target: f"Is {target}"})
        shop.rules("orders", [{"formula": "income > 0", "level": "stop"}, {"formula": "[Score a] < 2"}])
    if strategy == "once":
        shop.roles("orders", each_id_once=True)
    shop.split(
        "orders",
        None if strategy in ("random", "weight", "once", "copies", "names", "cleaned") else strategy,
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
    seen["result"] = [part["key"] for part in shop.summary(run, add=True)["more"]]
    seen["slices"] = [s["rows"] for s in shop.slices(run, "plan")["groups"]]
    shop.largest_errors(run)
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
    for column in [c for c in ("income", "city") if c in run["spec"]["features"]]:
        shop.partial_dependence(run, column, **about)
    if "columns" in options.get("prep", {}) and not options["prep"].get("text"):
        fitted = json.loads((shop.store.path / "runs" / run["id"] / "model.json").read_text())
        assert {s["name"] for s in fitted["prep"] if s["kind"] == "pieces"} == {"city"}
    seen["out of fold"] = shop.out_of_fold(run).columns
    seen["test rows"] = shop.final_evaluation(run, "Ada")["rows"]
    assert shop.report(folder / "report.html")["results"] and "Not yet" not in shop.summary(run)["text"]
    shop.predict(run, folder / "new.csv", folder / "said.csv", reasons=2)
    seen["answers"] = pl.read_csv(folder / "said.csv").columns
    # One version in use: scored by its name, one row at a time, and watched.
    shop.register(run, "orders")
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
        with pytest.raises(core.PipelineError, match="Averaging several seeds is for LightGBM and XGBoost"):
            shop.train(model, params=params_of(model), seeds=5)
    with pytest.raises(core.PipelineError, match="custom_network"):
        shop.train("stack", params={"models": ["ridge", "custom_network"]})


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

    visits.register(old, "kinds")
    visits.promote("kinds", 1, by="Ada", reason="first")
    visits.register(new, "kinds")
    before = everywhere(visits, old, tmp_path / "old", "kinds@1")
    after = everywhere(visits, new, tmp_path / "new", "kinds@2")
    assert before.columns == ["id", "group", "group_name", "group_distance"]
    assert after.columns == ["id", "group", "group_name", "group_probability"]
    assert (before["group_name"] == after["group_name"]).mean() > 0.95
    # Nothing given: the clearest number, by the measure that fits the method.
    assert visits.find_groups("visitors", method="gaussian_mixture")["trials"][0]["bic"] is not None


@pytest.mark.parametrize("method", ["isolation_forest", "neighbours", "autoencoder"])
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
    assert new["result"]["flagged"] == old["result"]["flagged"] == 12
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
        visits.register(run, "kinds")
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
    for method in ("distance", "isolation_forest", "neighbours", "autoencoder"):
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
    made = p.make_list(p.find_unusual("visitors", handle="60/1000"))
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
