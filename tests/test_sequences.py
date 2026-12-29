"""Networks that read several values of the same thing in order: readings over time."""

import datetime as dt
import itertools
import json

import numpy as np
import polars as pl
import pytest

import lowcodeml as lc
from lowcodeml import PipelineError, networks, registry
from lowcodeml import portable as core
from lowcodeml import portable_network as pn
from lowcodeml.scoring import Scorer

ROWS, MOMENTS = 400, 8


def node(key, kind, **settings):
    return {"id": key, "kind": kind, "settings": settings}


def table(rows=ROWS, seed=0):
    """The last readings of machines, number 1 the latest. Whether the speed climbed says if one fails: no average and
    no single reading tells."""
    rng = np.random.default_rng(seed)
    climbs = rng.random(rows) < 0.5
    steps = np.where(climbs[:, None], 1.0, -1.0) * np.linspace(1, -1, MOMENTS) * 2
    speed = 10 + rng.normal(0, 3, (rows, 1)) + steps + rng.normal(0, 0.4, (rows, MOMENTS))
    count = rng.integers(0, MOMENTS + 1, rows)  # some have only a few readings, or none
    heat = rng.normal(size=(rows, MOMENTS))
    there = np.arange(MOMENTS) < count[:, None]
    gone = rng.random((rows, MOMENTS)) < 0.05
    columns = {"id": np.arange(rows), "age": rng.integers(1, 20, rows)}
    for m in range(MOMENTS):
        columns[f"speed_back_{m + 1}"] = pl.Series(
            np.where(there[:, m] & ~gone[:, m], speed[:, m], np.nan)
        ).fill_nan(None)
        if m < MOMENTS - 1:  # one moment has no heat
            columns[f"heat_back_{m + 1}"] = pl.Series(np.where(there[:, m], heat[:, m], np.nan)).fill_nan(
                None
            )
    return pl.DataFrame(columns).with_columns(fails=pl.Series(np.where(climbs, "yes", "no")))


def trained(graph, rows=ROWS, **params):
    df = table(rows)
    features = [c for c in df.columns if c not in ("id", "fails")]
    params = {"network": "n@1", "max_epochs": 3, "batch_size": 64, **params}
    spec = {
        "task": "classification", "target": "fails", "classes": ["no", "yes"], "labels": None, "features": features,
        "types": {}, "steps": [], "prep": {}, "model": "custom_network",
        "params": core.check_model("custom_network", "classification", params), "networks": {"n@1": graph},
        "threshold": 0.5, "log_target": False, "seed": 1, "threads": 1,
    }  # fmt: skip
    return df, json.loads(json.dumps(core.fit_pipeline(df, spec, np.arange(rows) % 5 != 0)))


def every_setting():
    learns = {"start": "he", "penalty": 3.0, "speed": 0.5}
    return {
        "nodes": [
            node("readings_1", "readings", longest=6),
            node("recurrent_1", "recurrent", memory="lstm", units=6, layers=2, direction="both", gives="every",
                 dropout=0.3, **learns),
            node("window_1", "window", units=8, window=4, gaps=2, sees="around", activation="leaky_relu", slope=0.3,
                 bias="no", **learns),
            node("attention_1", "attention", heads=2, order="learned", dropout=0.2),
            node("pool_1", "pool", how="last"),
            node("window_2", "window", units=5, activation="elu", alpha=1.7, learns="no"),
            node("attention_2", "attention", heads=1, order="waves"),
            node("pool_2", "pool", how="largest"),
            node("recurrent_2", "recurrent", units=4, learns="no"),
            node("pool_3", "pool", how="average"),
            node("pool_4", "pool", how="all"),
            node("join_1", "join"),
            node("output", "output"),
        ],
        "edges": [
            *itertools.pairwise(["readings_1", "recurrent_1", "window_1", "attention_1", "pool_1", "join_1", "output"]),
            *itertools.pairwise(["readings_1", "window_2", "attention_2", "pool_2", "join_1"]),
            *itertools.pairwise(["window_1", "recurrent_2", "join_1"]),
            *itertools.pairwise(["window_2", "pool_3", "join_1"]),
            *itertools.pairwise(["readings_1", "pool_4", "join_1"]),
        ],
    }  # fmt: skip


def test_the_example_leaves_no_setting_out():
    seen = {(n["kind"], k) for n in every_setting()["nodes"] for k in n["settings"]}
    every = {(kind, k) for kind in ("readings", "recurrent", "window") for k in pn.BLOCKS[kind]["settings"]}
    # `latest` and `columns` have a test of their own, and `part` is in test_past_network.py.
    assert every - seen == {("readings", k) for k in ("latest", "columns", "part")}


def give(net, steps, weights):
    """The weights of a trained network in the PyTorch module that the app writes."""
    for step, own in zip(steps, weights, strict=True):
        part = getattr(net, step["id"], None)
        if "apart" in own:
            getattr(net, step["id"] + "_apart").copy_(own["apart"])
        if step["kind"] == "recurrent":
            for i, way in enumerate(way for ways in part.ways for way in ways):
                way.weight_ih_l0.copy_(own[f"{i}_weights"].T)
                way.weight_hh_l0.copy_(own[f"{i}_keep"].T)
                way.bias_ih_l0.copy_(own[f"{i}_shift"])
                way.bias_hh_l0.zero_()
        elif step["kind"] == "window":
            wide = step["settings"]["window"]
            part.weight.copy_(own["weights"].reshape(wide, -1, own["weights"].shape[1]).permute(2, 1, 0))
            if part.bias is not None:
                part.bias.copy_(own["shift"])
        elif step["kind"] == "attention":
            part.in_proj_weight.copy_(own["ask"].T), part.in_proj_bias.copy_(own["ask_shift"])
            part.out_proj.weight.copy_(own["weights"].T), part.out_proj.bias.copy_(own["shift"])
            if "order" in own:
                getattr(net, step["id"] + "_order").copy_(own["order"])
        elif step["kind"] == "output" and own["weights"].dim() == 2:
            part.weight.copy_(own["weights"].T), part.bias.copy_(own["shift"])
        elif step["kind"] == "output":
            net.output_weights.copy_(own["weights"]), net.output_shift.copy_(own["shift"])


@pytest.mark.parametrize("members", [1, 3])
def test_training_answers_and_code_say_the_same(torch, members):
    graph = every_setting()
    graph["nodes"][-1]["settings"]["members"] = members
    df, fitted = trained(graph)
    model, x = fitted["model"], core.apply_prep(df, fitted["prep"])[0]
    pn.check(model, x.shape[1], 1)
    weights = [{k: torch.tensor(v) for k, v in one.items()} for one in pn._weights(model)]
    said = pn._say(model["steps"], pn._weights(model), x, False).reshape(-1, 1)
    many = torch.tensor(x).repeat_interleave(members, 0)
    theirs = pn._forward(torch, model["steps"], weights, many, False)
    np.testing.assert_allclose(said, theirs.numpy(), atol=1e-9)
    answers = pn.predict(model, x)
    np.testing.assert_array_equal(pn.predict(model, x[7:8]), answers[7:8])  # alone or among others

    inputs = pn.matrix_inputs(fitted["prep"])
    steps = pn.measure(pn.take_apart(graph), inputs, 1)
    made: dict = {}
    exec(networks.code_of(steps, inputs, "classification"), made)
    net = made["Network"]().double().eval()
    with torch.no_grad():
        give(net, steps, weights)
        np.testing.assert_allclose(net(torch.tensor(x)).numpy(), said, atol=1e-6)


def test_the_order_of_the_readings_is_learned(torch):
    """What no average tells, a memory and a sliding window find out. The oldest readings stand at the end."""
    memory = [node("readings_1", "readings"), node("recurrent_1", "recurrent", units=16)]
    window = [node("readings_1", "readings"), node("window_1", "window"), node("pool_1", "pool")]
    df = table()
    many = (df["speed_back_4"].is_not_null().to_numpy()) & (np.arange(ROWS) % 5 == 0)
    for blocks in (memory, window):
        nodes = [*blocks, node("output", "output")]
        ids = [n["id"] for n in nodes]
        _, fitted = trained(
            {"nodes": nodes, "edges": list(itertools.pairwise(ids))}, max_epochs=60, learning_rate=0.01
        )
        right = (core.predict_pipeline(fitted, df)[0] > 0.5) == (df["fails"] == "yes").to_numpy()
        assert right[many].mean() > 0.85


def test_which_columns_belong_together():
    names = [
        "speed_back_1",
        "speed_back_10",
        "speed_back_2",
        "sales 1",
        "sales 2",
        "q-3",
        "q-4",
        "x9",
        "age",
        "v1",
        "v2",
    ]
    assert pn.series_in(names) == {
        "speed_back": {1: "speed_back_1", 2: "speed_back_2", 10: "speed_back_10"},
        "sales": {1: "sales 1", 2: "sales 2"}, "q": {3: "q-3", 4: "q-4"}, "v": {1: "v1", 2: "v2"},
    }  # fmt: skip


def inputs_of(*names, blank=()):
    out, place = [], 0
    for name in names:
        out.append(
            {
                "name": name,
                "of": [name],
                "label": False,
                "at": place,
                "plain": True,
                "blank": place + 1 if name in blank else None,
            }
        )
        place += 1 + (name in blank)
    return out


def read(inputs, **settings):
    step = {
        "id": "r",
        "node": "r",
        "kind": "readings",
        "from": [],
        "settings": pn.settings_of(node("r", "readings", **settings)),
    }
    [seen] = pn.measure([step], inputs, 1, members=1)
    return seen["reads"]["lines"], seen["out"]


def test_the_latest_reading_comes_last():
    inputs = inputs_of("a_1", "a_2", "a_3", "b_2", "b_3", "c", blank=["a_2"])  # places 0, 1 (and 2), 3, 4, 5
    assert read(inputs) == ([[3, 5], [1, 4], [0, None]], [3, 3])  # a says when it is blank
    assert read(inputs, latest="last") == ([[0, None], [1, 4], [3, 5]], [3, 3])
    assert read(inputs, longest=2) == ([[1, 4], [0, None]], [2, 3])
    assert read(inputs, columns=["b_2", "b_3"]) == ([[5], [4]], [2, 1])
    with pytest.raises(PipelineError, match="hold the same thing several times"), pn.plainly():
        read(inputs, columns=["a_1", "c"])
    with pytest.raises(PipelineError, match="not among the inputs"), pn.plainly():
        read(inputs, columns=["a_1", "zz"])


def test_a_memory_needs_lines():
    graph = {"nodes": [node("input_1", "input"), node("recurrent_1", "recurrent"), node("output", "output")],
             "edges": [["input_1", "recurrent_1"], ["recurrent_1", "output"]]}  # fmt: skip
    seen = pn.inspect(graph, inputs_of("a_1", "a_2"))
    assert not seen["ready"] and "Start with Readings over time" in seen["problems"][0]["text"]


def machines(folder, name, seed):
    """Checks of machines, and a log of their heat at uneven times. It climbs before a fault."""
    rng, start = np.random.default_rng(seed), dt.datetime(2026, 1, 1)
    checks, log = [], []
    for i in range(240):
        at, fault = start + dt.timedelta(hours=100 * i), rng.random() < 0.5
        checks.append((1000 * seed + i, f"m{i}", at, "yes" if fault else "no"))
        back = np.sort(rng.uniform(1, 40, rng.integers(0, 9)))
        log += [
            (f"m{i}", at - dt.timedelta(hours=float(h)), 20 + (-h if fault else h) / 10 + rng.normal(0, 0.2))
            for h in back
        ]
        log.append((f"m{i}", at + dt.timedelta(hours=1), 999.0))  # after the check, so nobody may see it
    pl.DataFrame(checks, schema=["check", "machine", "at", "fault"], orient="row").write_parquet(
        folder / f"checks{name}.parquet"
    )
    pl.DataFrame(log, schema=["machine", "read_at", "heat"], orient="row").write_parquet(
        folder / f"log{name}.parquet"
    )


def test_from_a_log_to_answers_for_new_rows(torch, tmp_path):
    for name, seed in (("", 0), ("_new", 1)):
        machines(tmp_path, name, seed)
    p = lc.create(tmp_path / "plant", task="classification")
    for name in ("checks", "log", "checks_new", "log_new"):
        p.add(tmp_path / f"{name}.parquet")
    p.combine("checks", "log", known_by="at", rows_back=6, save="t")
    assert p.query("SELECT max(heat_back_1) FROM t").item() < 30
    p.roles("t", fault="target", check="id", machine="ignore", at="ignore")
    p.split("t", folds=3)
    assert networks.recommended(p.store)["name"] == "over_time"
    p.save_network("order", p.network("over_time"))
    said = p.check_network("order")
    assert (
        said["ready"] and next(x for x in said["layers"] if x["kind"] == "readings")["out"] == "6 lines of 4"
    )
    assert not any("No block reads" in x["text"] for x in said["problems"])
    fix = next(
        x
        for x in p.check_network("order", prep={"missing_flag": False})["problems"]
        if "does not mark blanks" in x["text"]
    )
    assert fix["fix"]["prep"] == {"missing_flag": True}

    run = p.train("custom_network", params={"network": "order", "max_epochs": 30, "learning_rate": 0.01})
    assert run["summary"]["roc_auc"]["mean"] > 0.75
    row = p.explain_row(run, id=5)
    assert {"heat_back_1", "hours_since_log_back_6"} <= {c["feature"] for c in row["contributions"]}
    p.combine("checks_new", "log_new", like="t", save="new")
    p.query("SELECT * FROM new").write_csv(tmp_path / "new.csv")
    p.predict(run, tmp_path / "new.csv", tmp_path / "said.csv", output="both")
    said = pl.read_csv(tmp_path / "said.csv")
    p.register(run, "plant")
    scorer = Scorer(registry.resolve(p.store, "plant@1"), "plant@1")
    records = pl.read_csv(tmp_path / "new.csv").head(3).to_dicts()
    one = [scorer.records([r])[0][0] for r in records]  # one at a time, as over HTTP
    chance = next(c for c, kind in said.schema.items() if kind == pl.Float64)
    assert [r[chance] for r in one] == pytest.approx(said[chance].head(3).to_list(), abs=1e-6)
    p.export(run, tmp_path / "exported", score_table="t")
