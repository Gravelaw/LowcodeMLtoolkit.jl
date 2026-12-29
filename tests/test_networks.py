"""Networks that the user draws: what a drawing means, own blocks, versions, and that every answer without PyTorch is the
one PyTorch gives."""

import copy
import itertools
import json
import shutil
import subprocess
import sys

import numpy as np
import polars as pl
import pytest

import lowcodeml as lc
from lowcodeml import cli, networks, registry, training
from lowcodeml import portable as core
from lowcodeml import portable_network as pn
from lowcodeml.portable import PipelineError

ROWS = 600


def node(key, kind, /, **settings):
    return {"id": key, "kind": kind, "settings": settings}


# The one for readings over time needs columns that hold some: see test_sequences.py.
READY = [t["name"] for t in networks.templates("regression") if t["name"] != "over_time"]


def chain(*nodes, more=()):
    ids = [n["id"] for n in nodes]
    return {"nodes": list(nodes), "edges": [*itertools.pairwise(ids), *more]}


def teams(rows=ROWS, seed=0):
    """Numbers, labels with blanks, and a target of each kind that depends on them."""
    rng = np.random.default_rng(seed)
    team, colour = rng.choice([f"t{i}" for i in range(12)], rows), rng.choice(["red", "blue", None], rows)
    a, b = rng.normal(size=rows), rng.normal(size=rows) * 50
    value = np.sin(2 * a) + np.array([int(t[1:]) % 3 for t in team]) + (colour == "red")
    return pl.DataFrame(
        {
            "a": a,
            "b": b,
            "team": team,
            "colour": pl.Series(colour.tolist(), dtype=pl.String),
            "amount": 100 + 20 * value,
            "won": np.where(value > 1.4, "yes", "no"),
            "size": np.digitize(value, [0.8, 1.9]).astype(str),
        }
    )


@pytest.fixture
def drawn(tmp_path):
    """A project with a split and one saved network."""
    teams().select("a", "b", "team", "colour", "won").write_csv(tmp_path / "games.csv")
    p = lc.create(tmp_path / "demo", task="classification")
    p.add(tmp_path / "games.csv")
    p.roles("games", won="target")
    p.split("games", folds=3)
    p.save_network("first", p.network("simple"))
    return p


@pytest.fixture
def anyio_backend():
    return "asyncio"


# ---------------------------------------------------------------- what a drawing means


INPUTS = [
    {"name": "a", "of": "a", "at": 0, "label": False, "codes": []},
    {"name": "b", "of": "b", "at": 1, "label": False, "codes": []},
]


def problem(graph, inputs=INPUTS):
    said = pn.inspect(graph, inputs, 1)
    assert not said["ready"]
    return said["problems"][0]


def test_every_ready_made_network_fits_a_table(drawn):
    for one in networks.templates("regression"):
        said = drawn.check_network(one["graph"])
        if one["name"] == "over_time":  # this table has no readings, and it says where they come from
            assert not said["ready"] and "Combine tables" in said["problems"][0]["text"]
            continue
        assert said["ready"], (one["name"], said["problems"])
        assert said["weights"] == sum(layer["weights"] for layer in said["layers"]) > 0


def test_sizes_and_weights_are_counted():
    graph = chain(node("input_1", "input"), node("dense_1", "dense", units=8), node("output", "output"))
    said = pn.inspect(graph, INPUTS, 3)
    assert said["weights"] == (2 * 8 + 8) + (8 * 3 + 3)
    assert [tuple(step["out"]) for step in said["steps"]] == [(2,), (8,), (3,)]


def test_what_cannot_work_is_said_with_a_way_out():
    start, dense, end = node("input_1", "input"), node("dense_1", "dense"), node("output", "output")
    assert problem({"nodes": [start], "edges": []})["fix"]["do"] == "add"
    assert "nothing coming in" in problem({"nodes": [start, end], "edges": []})["text"]
    twice = problem(chain(start, dense, end, more=[("input_1", "output")]))
    assert twice["fix"] == {"do": "join", "node": "output", "words": "Add a Join"}
    assert "circle" in problem(chain(start, dense, end, more=[("dense_1", "dense_1")]))["text"]
    lines = problem(chain(node("tokens_1", "tokens"), end))
    assert (lines["fix"]["do"], lines["fix"]["kind"]) == ("before", "pool")
    assert "One line per column" in problem(chain(start, node("attention_1", "attention"), end))["text"]
    join = chain(start, dense, node("join_1", "join", how="add"), end, more=[("input_1", "join_1")])
    assert problem(join)["fix"]["value"] == "beside"
    assert "nothing to read" in problem(chain(node("embedding_1", "embedding"), end))["text"]


@pytest.mark.parametrize(
    "setting",
    [{"units": -1}, {"units": 1.5}, {"units": "many"}, {"colour": 3}, {"slope": "steep"}, {"bias": True}],
)
def test_settings_that_make_no_sense_are_refused(setting):
    graph = chain(node("input_1", "input"), node("dense_1", "dense", **setting), node("output", "output"))
    assert problem(graph)["node"] == "dense_1"


def test_a_network_that_cannot_be_held_is_refused():
    layers = [node(f"dense_{i}", "dense", units=4096) for i in range(3)]
    said = problem(chain(node("input_1", "input"), *layers, node("output", "output")))
    assert "weights" in said["text"]


def test_attention_over_a_wide_table_is_warned_about():
    wide = [{"name": f"c{i}", "of": f"c{i}", "at": i, "label": False, "codes": []} for i in range(295)]
    graph = networks.template("attention")
    said = pn.inspect(graph, wide, 1, 900)
    assert said["ready"] and any("295 lines" in p["text"] for p in said["problems"])


# ---------------------------------------------------------------- the user's own blocks


def test_blocks_become_one_and_open_again(drawn):
    graph = networks.plain(drawn.network("careful"))
    before = drawn.check_network(graph)["weights"]
    made = networks.make_block(graph, ["dense_1", "normalize_1", "activation_1"], "Calm layer", "Dense, calm")
    assert [b["name"] for b in networks.list_blocks() if not b["built_in"]] == ["Calm layer"]
    assert drawn.check_network(made["graph"])["weights"] == before
    opened = networks.open_block(made["graph"], made["node"])
    assert opened["graph"]["blocks"] == {} and len(opened["nodes"]) == 3
    assert drawn.check_network(opened["graph"])["weights"] == before


def test_a_block_can_repeat_and_be_changed_in_one_place(drawn):
    graph = chain(
        node("input_1", "input"),
        node("dense_1", "dense", units=16),
        {"id": "custom_1", "kind": "custom", "block": "Residual block", "settings": {"repeat": 2}},
        node("output", "output"),
    )
    plain = networks.plain(graph)  # a block can be named; the drawing then holds a copy of it
    twice = drawn.check_network(plain)
    assert sum("#" in layer["step"] for layer in twice["layers"]) == 10
    plain["nodes"][2]["set"] = {"dense_1.units": 4}
    assert drawn.check_network(plain)["weights"] < twice["weights"]
    opened = networks.open_block(plain, "custom_1")["graph"]
    assert drawn.check_network(opened)["weights"] == drawn.check_network(plain)["weights"]


def test_a_network_keeps_the_block_it_was_drawn_with(drawn):
    def small(units):
        return chain(node("entry", "entry"), node("dense_1", "dense", units=units), node("exit", "exit"))

    networks.save_block(small(8), "Mine")
    graph = networks.plain(
        chain(
            node("input_1", "input"),
            {"id": "custom_1", "kind": "custom", "block": "Mine"},
            node("output", "output"),
        )
    )
    weights = drawn.check_network(graph)["weights"]
    assert networks.save_block(small(32), "Mine")["version"] == 2
    assert drawn.check_network(graph)["weights"] == weights
    renewed = networks.renew_block(graph, "custom_1")
    assert renewed["version"] == 2 and drawn.check_network(renewed["graph"])["weights"] > weights
    networks.delete_block("Mine")
    assert drawn.check_network(graph)["ready"]


def test_only_what_has_one_way_in_and_out_becomes_a_block(drawn):
    graph = networks.plain(drawn.network("wide_and_deep"))
    for chosen, words in (
        (["input_1", "dense_1"], "depends on the table"),
        (["dense_1", "dense_2"], "one way"),
        (["join_1"], "one way in"),
    ):
        with pytest.raises(PipelineError, match=words):
            networks.make_block(graph, chosen, "Mine")
    with pytest.raises(PipelineError, match="comes with the app"):
        networks.make_block(graph, ["dense_1"], "residual block")


# ---------------------------------------------------------------- versions


def test_versions_stay_and_the_same_drawing_is_no_new_one(drawn):
    first = drawn.network("first")
    assert drawn.save_network("first", first)["version"] == 1
    drawn.save_network("first", drawn.network("careful"), note="calmer")
    assert drawn.network("first@1") == first != drawn.network("first")
    assert [(n["version"], n["note"]) for n in drawn.networks()["networks"]] == [(2, "calmer")]
    for bad in ("nothing", "first@9", "../first", "first@x"):
        with pytest.raises(PipelineError):
            drawn.network(bad)


def test_the_command_line_goes_from_a_ready_made_network_to_code(drawn, tmp_path, capsys):
    at = ["-p", str(drawn.store.path)]

    def run(*args, code=0):
        assert cli.main(["network", *args, *at]) == code
        return capsys.readouterr()

    run("start", "residual", "deep")
    run("show", "deep")
    shown = drawn.network("deep")
    shown["nodes"][1]["settings"]["units"] = 24
    (tmp_path / "deep.json").write_text(json.dumps(shown))
    assert "deep@2" in run("save", "deep", str(tmp_path / "deep.json"), "--note", "smaller").out
    assert "ready: True" in run("check", "deep").out
    assert "0 to 1; usually 0.01; only with activation leaky_relu" in run("list").out
    assert "class Network(nn.Module)" in run("code", "deep").out
    assert "--yes" in run("delete", "deep", code=3).err
    run("delete", "deep", "--yes")
    assert "deep" not in [n["name"] for n in drawn.networks()["networks"]]


# ---------------------------------------------------------------- learning


def prepared(kind):
    target, classes = {
        "numbers": ("amount", []),
        "two": ("won", ["no", "yes"]),
        "three": ("size", list("012")),
    }[kind]
    df = teams().with_columns(pl.int_range(ROWS).alias(core.ROW), (pl.int_range(ROWS) % 5).alias(core.FOLD))
    return df, {"target": target, "classes": classes, "task": "classification" if classes else "regression"}


@pytest.mark.parametrize("kind", ["numbers", "two", "three"])
@pytest.mark.parametrize("name", READY)
def test_it_answers_like_pytorch_without_pytorch(torch, name, kind):
    df, spec = prepared(kind)
    params = {"network": "n@1", "max_epochs": 40 if name == "eight" else 12, "batch_size": 64}
    spec |= {
        "labels": None,
        "features": ["a", "b", "team", "colour"],
        "prep": {},
        "model": "custom_network",
        "params": core.check_model("custom_network", spec["task"], params),
        "networks": {"n@1": networks.template(name)},
        "threshold": 0.5,
        "log_target": False,
        "seed": 1,
        "threads": 1,
    }
    learned = np.arange(ROWS) % 5 != 0
    fitted = json.loads(json.dumps(core.fit_pipeline(df, spec, learned)))  # it is stored as text
    model, x = fitted["model"], core.apply_prep(df, fitted["prep"])[0]
    said = core.predict_pipeline(fitted, df)[0]
    weights = pn._weights(model)
    theirs = pn._forward(
        torch,
        model["steps"],
        [{k: torch.tensor(v) for k, v in one.items()} for one in weights],
        torch.tensor(x).repeat_interleave(pn.members_of(model["steps"]), 0),
        False,
    ).numpy()
    ours = pn._say(model["steps"], weights, x, False).reshape(theirs.shape)
    np.testing.assert_allclose(ours, theirs, atol=1e-9)
    np.testing.assert_allclose(core.predict_pipeline(fitted, df[7:8])[0], said[7:8], atol=1e-12)
    actual = df[spec["target"]]
    if kind == "numbers":
        guess = np.abs(actual - actual.mean()).mean()
        assert np.abs(said - actual.to_numpy())[~learned].mean() < guess
    else:
        best = said.argmax(1) if kind == "three" else (said > 0.5).astype(int)
        right = np.array(spec["classes"])[best] == actual.to_numpy()
        assert right[~learned].mean() > actual.value_counts()["count"].max() / ROWS


def every_setting():
    """Two paths in which every setting of every kind of block differs from the usual one."""
    learns = {"penalty": 3.0, "speed": 0.5}
    return {
        "nodes": [
            node("tokens_1", "tokens", size=8, numbers="waves", waves=3, frequency=1.5, bias="no", **learns),
            node("normalize_1", "normalize", over="layer", epsilon=0.01, learned="no", speed=2.0),
            node("attention_1", "attention", heads=2, dropout=0.3, bias="no", start="glorot", **learns),
            node("pool_1", "pool", how="largest"),
            node("embedding_1", "embedding", size=3, **learns),
            node("factor_1", "factor", speed=0.5, learns="no"),
            node("dense_1", "dense", units=9, activation="leaky_relu", slope=0.3, start="he", **learns),
            node("dense_2", "dense", units=8, activation="none", bias="no", learns="no"),
            node("normalize_2", "normalize", over="batch", momentum=0.5, epsilon=0.1, speed=0.5),
            node("activation_1", "activation", kind="leaky_relu", slope=0.2),
            node("normalize_3", "normalize", over="rms", epsilon=0.02),
            node("dropout_1", "dropout", rate=0.1),
            node("join_1", "join", how="multiply"),
            node("output", "output", bias="no", start="he", **learns),
        ],
        "edges": [
            *itertools.pairwise(["tokens_1", "normalize_1", "attention_1", "pool_1", "join_1", "output"]),
            *itertools.pairwise(
                ["embedding_1", "factor_1", "dense_1", "dense_2", "normalize_2", "activation_1"]
            ),
            *itertools.pairwise(["activation_1", "normalize_3", "dropout_1", "join_1"]),
        ],
    }


def trained(graph, kind="two", seed=1, **params):
    df, spec = prepared(kind)
    params = {"network": "n@1", "max_epochs": 6, "batch_size": 64, **params}
    spec |= {
        "labels": None, "features": ["a", "b", "team", "colour"], "prep": {}, "model": "custom_network",
        "params": core.check_model("custom_network", spec["task"], params), "networks": {"n@1": graph},
        "threshold": 0.5, "log_target": False, "seed": seed, "threads": 1,
    }  # fmt: skip
    return df, json.loads(json.dumps(core.fit_pipeline(df, spec, np.arange(ROWS) % 5 != 0)))


def test_the_example_leaves_no_setting_out():
    seen = {(n["kind"], k) for n in every_setting()["nodes"] for k in n["settings"]}
    every = {
        (kind, k)
        for kind, part in pn.BLOCKS.items()
        if part["group"] not in ("own", "inside")
        for k in part["settings"]
        if k != "columns"
    }
    never = {("attention", "learns"), ("embedding", "learns")}  # dense_2 stands for them
    never |= {("attention", "order")} | {
        (kind, k) for kind in ("readings", "recurrent", "window") for k in pn.BLOCKS[kind]["settings"]
    }  # in test_sequences.py
    never |= {(kind, k) for kind in ("per_step", "cut", "neighbours") for k in pn.BLOCKS[kind]["settings"]}
    never |= {("tokens", "ranges")}  # it takes the place of waves, see `ranged`
    never |= {("output", k) for k in [*pn._LOSS, "members"]}  # these have tests of their own
    never |= {
        ("dense", "alpha"),
        ("dense", "like"),
        ("dense", "times"),
        ("dropout", "hides"),
        ("activation", "alpha"),
    }
    never |= {
        ("output", "smoothing"),
        ("output", "starts_at"),
    }  # in test_network_learning.py, as the ones above
    assert seen == every - never


@pytest.mark.parametrize("kind", ["numbers", "two", "three"])
def test_every_setting_counts_in_training_answers_and_code(torch, kind):
    graph = every_setting()
    df, fitted = trained(graph, kind)
    model, x = fitted["model"], core.apply_prep(df, fitted["prep"])[0]
    weights = [{k: torch.tensor(v) for k, v in one.items()} for one in pn._weights(model)]
    said = pn._say(model["steps"], pn._weights(model), x, False)
    theirs = pn._forward(torch, model["steps"], weights, torch.tensor(x), False)
    np.testing.assert_allclose(said, theirs.numpy(), atol=1e-9)

    # The PyTorch code, given the same weights, says the same. It has no place for what is not learned.
    inputs = pn.matrix_inputs(fitted["prep"])
    steps = pn.measure(pn.take_apart(graph), inputs, 3 if kind == "three" else 1)
    made: dict = {}
    exec(networks.code_of(steps, inputs, "regression" if kind == "numbers" else "classification"), made)
    net = made["Network"]().double().eval()
    assert sum(p.numel() for p in net.parameters()) == model["count"] == sum(s["count"] for s in steps)
    middle = 0
    with torch.no_grad():
        for step, own in zip(steps, weights, strict=True):
            key, at = step["id"], step["kind"]
            part = getattr(net, key, None)
            if at in ("tokens", "embedding"):
                for i, table in enumerate(part):
                    table.weight.copy_(own[f"table{i}"])
            if at == "tokens":
                net.tokens_1_waves.copy_(own["waves"])
                net.tokens_1_weights.copy_(own["weights"])
            elif at in ("dense", "output"):
                part.weight.copy_(own["weights"].T)
                if part.bias is not None:
                    part.bias.copy_(own["shift"])
                elif at == "output":
                    middle = own["shift"]  # where the target lies, which is no weight of the network
            elif at == "factor":
                part.copy_(own["scale"])
            elif at == "attention":
                part.in_proj_weight.copy_(own["ask"].T)
                part.out_proj.weight.copy_(own["weights"].T)
            elif key == "normalize_2":
                part.weight.copy_(own["scale"])
                part.bias.copy_(own["shift"])
                part.running_mean.copy_(own["mean"])
                part.running_var.copy_(own["spread"])
            elif key == "normalize_3":
                part.weight.copy_(own["scale"])
        np.testing.assert_allclose((net(torch.tensor(x)) + middle).numpy(), said, atol=1e-5)
    assert net.attention_1.dropout == 0.3 and net.normalize_2.momentum == 0.5
    assert not net.dense_2.weight.requires_grad and net.dense_1.weight.requires_grad


def several(graph, members=3):
    next(n for n in graph["nodes"] if n["kind"] == "output").setdefault("settings", {})["members"] = members
    return graph


@pytest.mark.parametrize("name", ["simple", "attention", "labels"])
@pytest.mark.parametrize("kind", ["numbers", "two", "three"])
def test_several_members_say_the_same_in_training_answers_and_code(torch, kind, name):
    graph = several(networks.template(name))
    df, fitted = trained(graph, kind, max_epochs=3)
    model, x = fitted["model"], core.apply_prep(df, fitted["prep"])[0]
    pn.check(model, x.shape[1], 3 if kind == "three" else 1)
    weights = [{k: torch.tensor(v) for k, v in one.items()} for one in pn._weights(model)]
    assert all("apart" in one for one, s in zip(weights, model["steps"], strict=True) if not s["from"])
    each = pn._forward(torch, model["steps"], weights, torch.tensor(x).repeat_interleave(3, 0), False)
    said = pn.predict(model, x)
    np.testing.assert_allclose(
        pn._say(model["steps"], pn._weights(model), x, False).reshape(each.shape), each
    )
    one = core._linked(pn._together(torch, each, 3, model["link"]).numpy(), model["link"])
    np.testing.assert_allclose(one if kind == "three" else one[:, 0], said)
    np.testing.assert_array_equal(pn.predict(model, x[:1]), said[:1])  # a row alone gets the same answer

    inputs = pn.matrix_inputs(fitted["prep"])
    steps = pn.measure(pn.take_apart(graph), inputs, 3 if kind == "three" else 1)
    made: dict = {}
    exec(networks.code_of(steps, inputs, "regression" if kind == "numbers" else "classification"), made)
    net = made["Network"]().double().eval()
    assert sum(p.numel() for p in net.parameters()) == model["count"] == sum(s["count"] for s in steps)
    with torch.no_grad():
        for step, own in zip(steps, weights, strict=True):
            if "apart" in own:
                begun = getattr(net, step["id"] + "_apart")
                assert begun.shape == own["apart"].shape
                assert step["kind"] != "input" or (begun.abs() == 1).all()
                begun.copy_(own["apart"])
        last = weights[-1]
        assert (
            net.output_weights.shape == last["weights"].shape
            and net.output_shift.shape == last["shift"].shape
        )
        if name == "simple":
            net.dense_1.weight.copy_(weights[1]["weights"].T), net.dense_1.bias.copy_(weights[1]["shift"])
            net.dense_2.weight.copy_(weights[2]["weights"].T), net.dense_2.bias.copy_(weights[2]["shift"])
            net.output_weights.copy_(last["weights"]), net.output_shift.copy_(last["shift"])
            theirs = made["together"](net(torch.tensor(x))).numpy()
            np.testing.assert_allclose(theirs if kind == "three" else theirs[:, 0], said, atol=1e-6)
        truth = torch.zeros(len(x), dtype=torch.long if kind == "three" else torch.float64)
        assert made["loss"](net(torch.tensor(x)), truth).isfinite()


def test_members_differ_and_their_average_is_watched(torch):
    df, fitted = trained(several(networks.template("simple"), 4), max_epochs=20, refit="no")
    model, x = fitted["model"], core.apply_prep(df, fitted["prep"])[0]
    each = pn._say(model["steps"], pn._weights(model), x, False)[:, :, 0]
    assert (each.std(axis=1) > 0).all()
    truth = df["amount"].to_numpy()  # the average is never worse than its members are on average
    assert np.square(each.mean(axis=1) - truth).mean() < np.square(each - truth[:, None]).mean()


def test_a_stored_network_with_a_wrong_number_of_members_is_refused(torch):
    df, fitted = trained(several(networks.template("simple")), max_epochs=1)
    model, width = fitted["model"], core.apply_prep(df, fitted["prep"])[0].shape[1]
    for wrong in (1, 2, 65, "3"):
        broken = copy.deepcopy(model)
        broken["steps"][-1]["settings"]["members"] = wrong
        with pytest.raises(ValueError):
            pn.check(broken, width, 1)


def test_what_is_not_learned_stays(torch):
    ends = node("input_1", "input"), node("output", "output")
    still = node("dense_1", "dense", units=6, learns="no")
    calm = node("normalize_1", "normalize", learned="no")
    models = [
        trained(chain(ends[0], still, calm, ends[1]), max_epochs=n, refit="no")[1]["model"] for n in (1, 5)
    ]
    first, second = (dict(zip(["in", "dense", "calm", "out"], pn._weights(m), strict=True)) for m in models)
    np.testing.assert_array_equal(first["dense"]["weights"], second["dense"]["weights"])
    assert not np.array_equal(first["out"]["weights"], second["out"]["weights"])
    assert not second["dense"]["shift"].any() and not second["calm"]["shift"].any()
    assert (second["calm"]["scale"] == 1).all()


def test_a_penalty_makes_the_weights_of_one_block_smaller(torch):
    def size(penalty):
        graph = networks.template("simple")
        graph["nodes"][1]["settings"]["penalty"] = penalty
        _, fitted = trained(graph, max_epochs=15, weight_decay=1.0, learning_rate=0.01, refit="no")
        return np.square(pn._weights(fitted["model"])[1]["weights"]).mean()

    assert size(50) < 0.7 * size(0)


def test_networks_from_before_a_setting_existed_still_answer(torch):
    """A stored network names only the settings that its version knew."""
    before = {
        "tokens": ["columns", "size", "numbers"], "attention": ["heads"], "normalize": ["over"],
        "dense": ["units", "activation"], "activation": ["kind"], "embedding": ["columns", "size"], "output": [],
    }  # fmt: skip
    for name in READY:
        df, fitted = trained(networks.template(name), max_epochs=2)
        said = core.predict_pipeline(fitted, df)[0]
        for step in fitted["model"]["steps"]:
            old = before.get(step["kind"], list(step["settings"]))
            old = ["members"] if name == "eight" and step["kind"] == "output" else old  # as young as members
            step["settings"] = {k: step["settings"][k] for k in old}
        pn.check(fitted["model"], None, 1)
        np.testing.assert_array_equal(core.predict_pipeline(fitted, df)[0], said)


def begun(torch, *layers):
    graph = chain(node("input_1", "input"), *layers, node("output", "output"))
    steps = pn.measure(pn.take_apart(graph), INPUTS, 1)
    return {s["id"]: w for s, w in zip(steps, pn._start_weights(torch, steps, 3), strict=True)}


@pytest.mark.parametrize("bend", ["relu", "tanh"])
def test_an_activation_of_its_own_changes_nothing_at_the_start(torch, bend):
    one = begun(torch, node("dense_1", "dense", units=8, activation=bend))
    calm = node("dropout_1", "dropout")
    two = begun(
        torch, node("dense_1", "dense", units=8, activation="none"), calm, node("activation_1", "activation", kind=bend)
    )  # fmt: skip
    for key in ("dense_1", "output"):
        assert torch.equal(one[key]["weights"], two[key]["weights"])


def test_normalize_needs_two_rows_in_a_step(torch):
    ends = node("input_1", "input"), node("output", "output")
    with pytest.raises(PipelineError, match="at least 2 rows"):
        trained(chain(ends[0], node("normalize_1", "normalize"), ends[1]), batch_size=1, max_epochs=1)
    trained(
        chain(ends[0], node("normalize_1", "normalize", over="layer"), ends[1]), batch_size=1, max_epochs=1
    )
    lines = node("tokens_1", "tokens", size=4), node("normalize_1", "normalize"), node("pool_1", "pool")
    trained(chain(*lines, ends[1]), batch_size=1, max_epochs=1)  # one row, but several lines


def test_normalize_keeps_what_pytorch_keeps(torch):
    x = torch.tensor([[0.0, 1.0], [2.0, 5.0]])
    theirs = torch.nn.BatchNorm1d(2)
    theirs(x)
    settings = pn.settings_of({"id": "n", "kind": "normalize"})
    steps = [
        {"id": "i", "kind": "input", "settings": {}, "from": [], "reads": {"numbers": [0, 1], "labels": []}},
        {"id": "n", "kind": "normalize", "settings": settings, "from": ["i"]},
    ]
    own = {"scale": torch.ones(2), "shift": torch.zeros(2), "mean": torch.zeros(2), "spread": torch.ones(2)}
    pn._forward(torch, steps, [{}, own], x, True)
    np.testing.assert_allclose(own["mean"], theirs.running_mean)
    np.testing.assert_allclose(own["spread"], theirs.running_var)


def test_a_falling_plan_learns_all_its_rounds(torch):
    graph = networks.template("simple")
    _, fitted = trained(graph, schedule="falling", max_epochs=25, patience=2, learning_rate=0.05)
    learned = fitted["model"]["learning"]
    assert len(learned["validation"]) == 25 and learned["best"] == int(np.argmin(learned["validation"])) + 1
    assert not fitted["model"]["notes"]


@pytest.mark.parametrize("name", READY)
def test_the_code_builds_the_same_network(torch, drawn, name):
    said, code = drawn.check_network(name_graph := drawn.network(name)), drawn.network_code(name_graph)
    made: dict = {}
    exec(code, made)
    net = made["Network"]()
    assert sum(p.numel() for p in net.parameters()) == said["weights"]


def test_a_run_keeps_its_drawing_and_works_everywhere(torch, drawn, tmp_path):
    run = drawn.train("custom_network", params={"network": "first", "dense_1.units": 12, "max_epochs": 15})
    assert run["label"] == "PyTorch - Network first, version 1"
    assert run["network"]["name"] == "first@1"
    assert next(la for la in run["network"]["layers"] if la["node"] == "dense_1")["out"] == "12"
    assert len(run["learning"]["training"]) >= run["learning"]["best"]
    networks.delete_network(drawn.store, "first")
    row = {"a": 0.4, "b": 10.0, "team": "t2", "colour": "red"}
    answers = tmp_path / "answers.csv"
    assert drawn.predict(run["id"], "games", answers)["rows"] == ROWS
    assert pl.read_csv(answers).height == ROWS
    registry.register(drawn.store, run["id"], "winner")
    assert registry.verify(registry.resolve(drawn.store, "winner@1"))
    made = drawn.export(run["id"], score_table="games")
    assert "portable_network.py" in made["files"]
    # A computer without PyTorch: importing it there would fail.
    block = tmp_path / "none"
    (block / "torch").mkdir(parents=True)
    (block / "torch" / "__init__.py").write_text("raise ImportError('PyTorch must not be needed')")
    script = (
        "import json, sys; sys.path[:0] = [sys.argv[1], sys.argv[2]]\nimport portable\n"
        "fitted = json.load(open(sys.argv[3], encoding='utf-8'))\nimport polars as pl\n"
        "print(portable.predict_pipeline(fitted, pl.DataFrame([json.loads(sys.argv[4])]))[0][0])"
    )
    home = drawn.store.path / "runs" / run["id"]
    done = subprocess.run(
        [sys.executable, "-c", script, str(block), str(home), str(home / "model.json"), json.dumps(row)],
        capture_output=True,
        text=True,
    )
    assert done.returncode == 0, done.stderr
    assert 0 < float(done.stdout) < 1


def test_networks_and_settings_of_blocks_are_tried(torch, drawn):
    drawn.save_network("second", drawn.network("careful"))
    few = {"max_epochs": 4}
    grid = drawn.train("custom_network", params=few, grid={"network": ["first", "second"]})
    assert {t["params"]["network"] for t in grid["trials"]} == {"first@1", "second@1"}
    assert len(grid["spec"]["networks"]) == 1
    found = drawn.tune("custom_network", trials=3, params={"network": "first", **few})
    assert set(found["tuning"]["space"]["custom_network"]) >= {"learning_rate", "dense_1.units"}
    named = {"dense_1.start": ["he", "glorot"], "dense_1.penalty": {"from": 0, "to": 5}}
    rare = drawn.tune(
        "custom_network", space=named, trials=2, params={"network": "first", "dense_1.bias": "no", **few}
    )
    assert rare["spec"]["params"]["dense_1.bias"] == "no"
    assert next(la for la in rare["network"]["layers"] if la["node"] == "dense_1")["weights"] % 64 == 0
    assert all({"dense_1.start", "dense_1.penalty"} <= set(t["params"]) for t in rare["trials"])
    ranges = drawn.check_network("first")["ranges"]
    assert ranges["dense_1.units"] == {"from": 16, "to": 256}


@pytest.mark.parametrize(
    "params, words",
    [
        ({}, "Choose the network"),
        ({"network": "nothing"}, "no network called"),
        ({"network": "first", "dense_9.units": 3}, "dense_9"),
        ({"network": "first", "dense_1.units": -3}, "units|Units"),
        ({"network": "first", "optimizer": "magic"}, "optimizer"),
    ],
)
def test_wrong_settings_are_named(drawn, params, words):
    with pytest.raises(PipelineError, match=words):
        drawn.train("custom_network", params=params)


def test_without_pytorch_it_says_what_to_install(drawn, monkeypatch):
    monkeypatch.setattr(pn, "installed", lambda: "Install it with: pip install torch")
    assert drawn.networks()["pytorch"] and drawn.check_network("first")["ready"]
    with pytest.raises(PipelineError, match="pip install torch"):
        drawn.train("custom_network", params={"network": "first"})


def test_the_preparation_that_a_network_needs_is_advised(tmp_path):
    rng = np.random.default_rng(2)
    n = 400
    pl.DataFrame(
        {
            "tail": np.exp(3 * rng.normal(size=n)),
            "flat": rng.normal(size=n),
            "y": np.exp(rng.normal(size=n) * 2),
        }
    ).write_csv(tmp_path / "t.csv")
    p = lc.create(tmp_path / "demo", task="regression")
    p.add(tmp_path / "t.csv")
    p.roles("t", y="target")
    p.split("t")
    said = p.check_network(p.network("simple"))
    fix = next(q["fix"] for q in said["problems"] if q.get("fix", {}).get("do") == "prep")
    assert fix["prep"]["columns"] == {"tail": {"transform": "power"}}
    assert said["table"]["log_target"]
    calm = p.check_network(p.network("simple"), prep=fix["prep"], log_target=True)
    assert not calm["table"]["log_target"]
    assert not [q for q in calm["problems"] if q.get("fix")]


def test_a_small_wide_table_with_many_blanks(torch, tmp_path):
    """The shape of a clinical table: few rows, hundreds of columns, a third of the cells blank."""
    rng = np.random.default_rng(4)
    n, wide = 500, 295
    values = rng.integers(0, 6, (n, wide)).astype(float)
    yes = values[:, 0] + values[:, 1] + rng.normal(size=n) > 5
    values[rng.random((n, wide)) < 0.33] = np.nan
    df = pl.DataFrame({f"q{i}": values[:, i] for i in range(wide)}).fill_nan(None)
    df.with_columns(event=pl.Series(np.where(yes, "yes", "no"))).write_csv(tmp_path / "t.csv")
    p = lc.create(tmp_path / "demo", task="classification")
    p.add(tmp_path / "t.csv")
    p.roles("t", event="target")
    p.split("t", folds=3)
    p.save_network("n", p.network("careful"))
    said = p.check_network("n")
    assert any("by heart" in q["text"] for q in said["problems"])
    run = p.train("custom_network", params={"network": "n", "max_epochs": 10})
    assert run["summary"]["roc_auc"]["mean"] > 0.5
    assert training.get_run(p.store, run["id"])["network"]["weights"] == said["weights"]


@pytest.mark.anyio
async def test_an_assistant_draws_checks_and_trains(torch, drawn):
    from test_mcp import Assistant, connect

    from lowcodeml.counted import as_it_looks
    from lowcodeml.mcp_server import Server, Workspace

    as_it_looks(drawn.store)
    client, asked = connect(Server(Workspace(drawn.store.path.parent)).mcp)
    async with client:
        call = Assistant(client, asked)
        at = {"project": "demo"}
        found = await call("network_options", **at)
        assert found["parts"]["dense"]["settings"]["units"]
        graph = next(t["graph"] for t in found["templates"] if t["name"] == "simple")
        broken = {**graph, "edges": graph["edges"][:-1]}
        assert not (await call("check_network", **at, graph=broken))["ready"]
        assert (await call("save_network", **at, name="mine", graph=graph))["version"] == 1
        run = await call(
            "train_model", **at, model="custom_network", params={"network": "mine", "max_epochs": 3}
        )
        assert run["settings"]["params"]["network"] == "mine@1"


def test_the_usual_step_size_follows_the_optimizer():
    def settings(**given):
        return core.check_model("custom_network", "regression", {"network": "n@1", **given})

    assert settings()["learning_rate"] == 0.001 and settings(optimizer="sgd")["learning_rate"] == 0.05
    # A run from before that saved its value, and repeats with it. New settings begin as it was then.
    old = settings(optimizer="sgd", learning_rate=0.001)
    assert (old["learning_rate"], old["momentum"], old["gradient_limit"]) == (0.001, 0.9, 1.0)
    with pytest.raises(core.PipelineError, match="objective"):
        core.check_model("custom_network", "classification", {"network": "n@1", "objective": "huber"})
    for wrong in ({"momentum": 1}, {"gradient_limit": -1}, {"extreme_from": 0}, {"optimizer": "adam"}):
        with pytest.raises(core.PipelineError):
            settings(**wrong)

    graph, inputs = networks.template("simple"), [{"name": "a", "of": ["a"], "label": False, "at": 0}]
    assert networks.ranges(graph, inputs, 1)["learning_rate"] == (0.0001, 0.01, "log")
    assert networks.ranges(graph, inputs, 1, "sgd")["learning_rate"] == (0.005, 0.5, "log")


def test_a_search_goes_on_without_the_drawing(torch, drawn):
    """The run keeps every drawing that it tried, so nobody has to keep the versions."""
    drawn.save_network("third", drawn.network("careful"))
    few = {"max_epochs": 3}
    grid = drawn.train("custom_network", params=few, grid={"network": ["first", "third"]})
    found = drawn.tune("custom_network", trials=3, params={"network": "third", **few})
    shutil.rmtree(drawn.store.path / "networks" / "third")
    with pytest.raises(core.PipelineError):
        drawn.network("third")
    more = drawn.tune(continue_from=found, trials=1)
    assert [t["folds"] for t in more["trials"][:3]] == [t["folds"] for t in found["trials"]]
    assert len(more["trials"]) == 4
    one = drawn.train(from_trial=(grid["id"], 2))
    assert one["trials"][0]["folds"] == pytest.approx(grid["trials"][1]["folds"], abs=1e-9)


def test_a_search_over_optimizers_gives_each_its_usual_step_size(torch, drawn):
    run = drawn.tune(
        "custom_network", trials=4, space={"optimizer": ["adamw", "sgd"]}, params={"network": "first", "max_epochs": 2}
    )  # fmt: skip
    assert {t["params"]["optimizer"] for t in run["trials"]} == {"adamw", "sgd"}
    assert run["spec"]["params"]["learning_rate"] == core.STEP_SIZES[run["spec"]["params"]["optimizer"]]


def test_an_extreme_value_moves_the_predictions_less(torch):
    def predictions(goal, wild):
        df, spec = prepared("numbers")
        if wild:
            amount = pl.when(pl.col(core.ROW) == 1).then(pl.lit(1e5)).otherwise(pl.col("amount"))
            df = df.with_columns(amount.alias("amount"))
        params = {"network": "n@1", "max_epochs": 30, "batch_size": 64, "objective": goal, "refit": "no"}
        spec |= {
            "labels": None, "features": ["a", "b", "team", "colour"], "prep": {}, "model": "custom_network",
            "params": core.check_model("custom_network", "regression", params),
            "networks": {"n@1": networks.template("simple")},
            "threshold": 0.5, "log_target": False, "seed": 1, "threads": 1,
        }  # fmt: skip
        fitted = core.fit_pipeline(df, spec, np.arange(ROWS) % 5 != 0)
        said = core.predict_pipeline(fitted, df.filter(pl.col(core.FOLD) == 0))[0]
        return np.sqrt(np.mean((said - teams()["amount"].to_numpy()[::5]) ** 2))

    assert predictions("huber", False) < 12  # about as good as usual without one
    assert predictions("huber", True) < 12 < 5 * 12 < predictions("squared", True)


def with_loss(loss, **settings):
    graph = networks.template("simple")
    return pn.with_settings(graph, {"output.loss": loss, **{f"output.{k}": v for k, v in settings.items()}})


@pytest.mark.parametrize(
    ("loss", "own"),
    [("squared", {}), ("huber", {"extreme_from": 0.5}), ("absolute", {}), ("percentage", {}), ("quantile", {"level": 0.8}),
     ("poisson", {}), ("tweedie", {}), ("cross_entropy", {}), ("focal", {"focus": 1.5})],
)  # fmt: skip
def test_the_loss_in_the_drawing_is_what_the_network_learns_and_the_code_says(torch, loss, own):
    task = "classification" if loss in pn.LOSSES["classification"] else "regression"
    rng = np.random.default_rng(0)
    x = rng.normal(size=(400, 1))
    y = np.exp(x[:, 0] + rng.normal(size=400) / 2) if task == "regression" else (x[:, 0] > 1).astype(float)
    spec = {
        "task": task, "model": "custom_network", "seed": 0, "networks": {"n@1": with_loss(loss, **own)},
        "params": core.check_model("custom_network", task, {"network": "n@1", "max_epochs": 40, "refit": "no"}),
    }  # fmt: skip
    state = [{"name": "a", "kind": "number", "flag": False}]
    left_out = np.arange(400) % 5 == 0
    model = pn.fit(spec, x, y, state, inner=lambda k: [(~left_out, left_out)])
    assert model["loss"] == {"loss": loss, **own} == pn.loss_of(spec)
    curve = model["learning"]
    assert curve["validation"][curve["best"] - 1] < 0.95 * curve["validation"][0]

    # The code gives the same loss for the same scores, up to a constant and a scale.
    steps = [{"id": "output", "kind": "output", "settings": model["steps"][-1]["settings"], "out": (1,)}]
    made = {}
    exec("import torch\nfrom torch import nn\n" + "\n".join(networks._loss_code(steps[0], task)), made)
    said = pn._say(model["steps"], pn._weights(model), x, False)[left_out]
    ours = made["loss"](torch.tensor(said), torch.tensor(y[left_out])).item()
    scale = {"squared": pn._begins(loss, y)[1] ** 2} if task == "regression" else {}
    if loss in ("cross_entropy", "focal", "squared"):
        best = curve["validation"][curve["best"] - 1] * scale.get(loss, 1)
        assert ours == pytest.approx(best, rel=1e-4)
    # A step up or down for all rows makes the loss larger: this is what the network has learned to get right.
    scores, truth = (
        pn._say(model["steps"], pn._weights(model), x, False)[~left_out],
        torch.tensor(y[~left_out]),
    )
    least = made["loss"](torch.tensor(scores), truth).item()
    assert all(made["loss"](torch.tensor(scores + by), truth).item() > least for by in (-0.5, 0.5))


def test_a_loss_has_to_suit_the_target(torch):
    inputs = [{"name": "a", "of": ["a"], "label": False, "at": 0}]
    said = pn.inspect(with_loss("focal"), inputs, 1, 100, "regression")
    assert not said["ready"] and "for classes" in said["problems"][0]["text"]
    assert said["problems"][0]["fix"]["value"] == "auto"
    assert pn.inspect(with_loss("auto"), inputs, 1, 100, "regression")["ready"]
    assert not pn.inspect(with_loss("huber"), inputs, 1, 100, "classification")["ready"]


def tried(rows, noise, columns, **params):
    """The advice after a training on a made-up table with `columns` that mean nothing."""
    rng = np.random.default_rng(0)
    x = rng.normal(size=(rows, 4 + columns))
    y = np.sin(2 * x[:, 0]) + 0.7 * x[:, 1] * x[:, 2] + x[:, 3] / 2 + noise * rng.normal(size=rows)
    df = pl.DataFrame({f"x{i}": x[:, i] for i in range(x.shape[1])} | {"y": y}).with_columns(
        pl.int_range(rows).alias(core.ROW), (pl.int_range(rows) % 5).alias(core.FOLD)
    )
    spec = {
        "target": "y", "classes": [], "task": "regression", "labels": None, "prep": {}, "model": "custom_network",
        "features": [c for c in df.columns if c.startswith("x")], "networks": {"n@1": networks.template("simple")},
        "params": core.check_model("custom_network", "regression", {"network": "n@1", **params}),
        "threshold": 0.5, "log_target": False, "seed": 1, "threads": 1,
    }  # fmt: skip
    model = core.fit_pipeline(df, spec, np.arange(rows) % 5 != 0)["model"]
    return networks.training_advice(spec, model), model


@pytest.mark.parametrize(
    ("rows", "noise", "columns", "params", "case", "change"),
    [
        (2000, 0.3, 2, {}, None, {}),
        (2000, 0.3, 2, {"optimizer": "sgd"}, None, {}),
        (2000, 0.3, 2, {"schedule": "falling", "max_epochs": 30}, None, {}),
        (2000, 0.3, 2, {"learning_rate": 0.3}, "steps", {"learning_rate": 0.001}),
        (2000, 0.3, 2, {"max_epochs": 6}, "rounds", {"max_epochs": 12}),
        (1000, 0.5, 20, {}, "heart", {"weight_decay": 1.0}),
    ],
)
def test_the_training_gives_one_piece_of_advice(torch, rows, noise, columns, params, case, change):
    advice, model = tried(rows, noise, columns, **params)
    assert (advice["case"], advice["change"]) == (case, change)
    assert advice["now"].keys() == change.keys()
    curve = model["learning"]
    assert len(curve["step_size"]) == len(curve["gradient"]) == len(curve["training"])
    assert curve["batch_size"] == max(32, int(rows * 0.8) // 50) and 0 <= curve["limited"] <= 1


def test_runs_without_the_newer_curves_get_no_advice():
    spec = {"params": core.check_model("custom_network", "regression", {"network": "n@1"})}
    old = {"learning": {"training": [1.0], "validation": [1.0], "best": 1}}
    assert networks.training_advice(spec, old) is None


def test_the_limit_on_the_gradient_can_be_taken_off(torch):
    _, free = tried(400, 0.3, 0, max_epochs=3, gradient_limit=0)
    _, tight = tried(400, 0.3, 0, max_epochs=3, gradient_limit=0.01)
    assert free["learning"]["limited"] == 0 and tight["learning"]["limited"] == 1


def test_a_network_is_trained_beside_a_tree_and_the_version_before(torch, drawn):
    graph = drawn.network("first")
    next(n for n in graph["nodes"] if n["id"] == "dense_1")["settings"]["units"] = 16
    graph["nodes"].append(node("dropout_9", "dropout"))
    graph["edges"] = [e for e in graph["edges"] if e != ["dense_2", "output"]]
    graph["edges"] += [["dense_2", "dropout_9"], ["dropout_9", "output"]]
    drawn.save_network("first", graph)
    few = {"network": "first", "max_epochs": 3}
    run = drawn.train("custom_network", params=few, beside=["tree", "first@1"])
    tree, before = (training.get_run(drawn.store, link["run"]) for link in run["beside"])
    assert tree["model"] == "lightgbm" and tree["spec"]["params"]["n_estimators"] == "auto"
    assert before["spec"]["params"]["network"] == "first@1" and before["spec"]["params"]["max_epochs"] == 3
    for other in (tree, before):  # the same rows, folds, inputs and preparation
        assert other["split_checksum"] == run["split_checksum"]
        assert all(other["spec"][k] == run["spec"][k] for k in ("features", "prep", "seed", "metric"))

    shown = drawn.beside(run)["beside"]
    assert [s["as"] for s in shown] == ["tree", "network"] and shown[0]["drawing"] is None
    changes = shown[1]["drawing"]
    assert changes["settings"] == [{"setting": "dense_1.units", "now": 16, "before": 64}]
    assert changes["new"] == ["dropout_9"] and changes["gone"] == []

    # What was trained in the same way is not trained again. A run can be named by its number.
    count = len(drawn.runs())
    again = drawn.train("custom_network", params=few, beside=["tree", run["id"]])
    assert len(drawn.runs()) == count + 1 and again["beside"][0]["run"] == tree["id"]
    same = drawn.beside(again)["beside"][1]
    assert same["difference"] == 0 and "clear" not in same and not same["drawing"]["settings"]

    for wrong in (["first@9"], ["0099"], [True]):
        with pytest.raises(core.PipelineError):
            drawn.train("custom_network", params=few, beside=wrong)
    with pytest.raises(core.PipelineError, match="neither tree"):
        drawn.train("logistic", beside=["first@1"])
    assert len(drawn.runs()) == count + 1


def test_a_run_from_an_older_split_is_trained_again_on_the_present_rows(drawn):
    old = drawn.train("logistic", params={"C": 0.5})
    drawn.split("games", folds=4)
    run = drawn.train("logistic", beside=[old["id"]])
    [link] = run["beside"]
    again = training.get_run(drawn.store, link["run"])
    assert again["id"] != old["id"] and again["split"] == run["split"] and again["spec"]["params"]["C"] == 0.5


def test_the_winner_of_a_search_is_never_clearly_better(drawn, monkeypatch):
    plain, won = drawn.train("logistic"), drawn.tune("logistic", grid={"C": [0.1, 1.0]})
    gap = {"difference": -1.0, "better_folds": "3 of 3", "interval": [-1.1, -0.9], "clear": True}
    monkeypatch.setattr(training, "_apart", lambda *_: dict(gap))
    ahead = training.compare(drawn.store, [plain["id"], won["id"]], "log_loss")["runs"][1]
    assert ahead["clear"] is False and ahead["chosen_here"]
    behind = training.compare(drawn.store, [won["id"], plain["id"]], "log_loss")["runs"][1]
    assert behind["clear"] is True


def test_ranges_are_cut_and_filled_as_by_hand(torch):
    # Two ranges, 0 to 2 and 2 to 10. The second column has one value only, the third two of them.
    x = np.array([[0.0, 5, 0], [1, 5, 0], [2, 5, 0], [6, 5, 1], [10, 5, 1]])
    edges = pn._edges(x, 2)
    assert edges.tolist() == [[0, 2, 10], [5, 5, 5], [0, 1, 1]]
    step = {
        "id": "t", "kind": "tokens", "from": [], "reads": {"numbers": [0, 1, 2], "labels": []},
        "settings": {"numbers": "ranges", "ranges": 2, "size": 2},
    }  # fmt: skip
    own = {"edges": edges, "weights": np.tile(np.eye(2), (3, 1, 1)), "shift": np.zeros((3, 2))}
    new = np.array([[1.0, 5, 0], [6, 7, 1], [-2, 1, 0.5], [14, 5, 3]])
    wanted = [
        [[0.5, 0], [0, 0], [0, 0]],
        [[1, 0.5], [0, 0], [1, 0]],
        [[-1, 0], [0, 0], [0.5, 0]],  # the first range goes on below, and the last one above
        [[1, 1.5], [0, 0], [3, 0]],
    ]
    np.testing.assert_allclose(pn._say([step], [own], new, False), wanted)
    theirs = {k: torch.tensor(np.asarray(v, dtype=np.float64)) for k, v in own.items()}
    np.testing.assert_allclose(pn._forward(torch, [step], [theirs], torch.tensor(new), False), wanted)
    exec(networks._RANGES_CODE, made := {"torch": torch})
    cuts = made["cut"](torch.tensor(x), 2)
    np.testing.assert_allclose(cuts, edges)
    np.testing.assert_allclose(made["ranges"](torch.tensor(new), cuts), wanted)


def ranged(**settings):
    return chain(
        node("tokens_1", "tokens", size=8, numbers="ranges", ranges=6, **settings),
        node("pool_1", "pool", how="all"),
        node("dense_1", "dense", units=16),
        node("output", "output"),
    )


@pytest.mark.parametrize("refit", ["yes", "no"])
def test_ranges_come_from_the_rows_that_are_learned_from(torch, refit):
    df, fitted = trained(ranged(), refit=refit)
    model, mask = fitted["model"], np.arange(ROWS) % 5 != 0
    x = core.apply_prep(df, fitted["prep"], mask)[0]
    step = model["steps"][0]
    numbers = x[:, step["reads"]["numbers"]]
    edges = pn._unpack(step["weights"]["edges"])
    whole = pn._edges(numbers.astype(np.float32), 6)
    assert (np.abs(edges - whole).max() < 1e-6) == (refit == "yes")
    assert edges[:, 0].min() >= whole[:, 0].min() and edges[:, -1].max() <= whole[:, -1].max()
    # The answers are those of PyTorch, and the ranges are no learned weights.
    weights = [{k: torch.tensor(v) for k, v in one.items()} for one in pn._weights(model)]
    theirs = pn._forward(torch, model["steps"], weights, torch.tensor(x), False)
    np.testing.assert_allclose(pn._say(model["steps"], pn._weights(model), x, False), theirs, atol=1e-9)
    learned = sum(v.size for own in pn._weights(model) for k, v in own.items() if k != "edges")
    assert model["count"] == learned
    pn.check(model, x.shape[1], 1)
    broken = json.loads(json.dumps(model))
    broken["steps"][0]["weights"]["edges"] = pn._pack(edges[:, ::-1].astype(np.float32))
    with pytest.raises(ValueError, match="not in order"):
        pn.check(broken, x.shape[1], 1)


def test_ranges_are_shown_in_the_units_of_the_column(torch, drawn, tmp_path):
    drawn.save_network("cut", ranged())
    run = drawn.train("custom_network", params={"network": "cut", "max_epochs": 3})
    b = teams()["b"]
    edges = run["network"]["ranges"]["b"]
    assert (
        len(edges) == 7 and edges == sorted(edges) and b.min() <= edges[0] < -50 < 50 < edges[-1] <= b.max()
    )
    inside = b.filter(b.is_between(edges[2], edges[3])).len() / ROWS
    assert 0.12 < inside < 0.21
    far = teams()[:3].with_columns(pl.Series("b", [0.0, b.max() + 1.0, None]))
    far.write_csv(tmp_path / "far.csv")
    notes = drawn.predict(run["id"], tmp_path / "far.csv", tmp_path / "out.csv")["notes"]
    assert [n for n in notes if n.startswith("b: 1 value(s) lie outside")]
    code = drawn.network_code("cut")
    exec(code, made := {})
    assert sum(p.numel() for p in made["Network"]().parameters()) == run["network"]["weights"]
