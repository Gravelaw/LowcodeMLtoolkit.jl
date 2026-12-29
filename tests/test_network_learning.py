"""How a drawn network learns, and the smaller blocks and choices: activations, widths, whole lines, factors."""

import itertools
import json

import numpy as np
import polars as pl
import pytest
from test_networks import INPUTS, chain, node, prepared, problem, trained

import lowcodeml as lc
from lowcodeml import networks, store_files, tuning
from lowcodeml import portable as core
from lowcodeml import portable_network as pn
from lowcodeml.portable import PipelineError


def lines(*nodes):
    """A network in which `nodes` work on one line per column."""
    begin = node("tokens_1", "tokens", size=8)
    return chain(begin, *nodes, node("pool_1", "pool"), node("output", "output"))


def same_everywhere(torch, graph, kind="numbers"):
    """Trains a drawing and compares its answers: by NumPy, by PyTorch, and by the exported code with its weights."""
    df, fitted = trained(graph, kind, max_epochs=3)
    model, x = fitted["model"], core.apply_prep(df, fitted["prep"])[0]
    pn.check(model, x.shape[1], 3 if kind == "three" else 1)
    ours = pn._say(model["steps"], pn._weights(model), x, False)
    weights = [{k: torch.tensor(v) for k, v in own.items()} for own in pn._weights(model)]
    theirs = pn._forward(torch, model["steps"], weights, torch.tensor(x), False)
    np.testing.assert_allclose(ours, theirs.numpy(), atol=1e-9)
    np.testing.assert_allclose(
        pn._say(model["steps"], pn._weights(model), x, True), ours, atol=1e-2, rtol=1e-3
    )
    return model, x, ours


def given(torch, graph, model, task="regression"):
    """The exported code with the weights of a trained model, for networks of plain layers."""
    inputs = [
        {"name": f"x{i}", "of": [f"x{i}"], "at": i, "label": False, "codes": []}
        for i in range(len(model["steps"][0]["reads"]["numbers"]))
    ]
    steps = pn.measure(pn.take_apart(graph), inputs, 1)
    made: dict = {}
    exec(networks.code_of(steps, inputs, task), made)
    net = made["Network"]().double().eval()
    with torch.no_grad():
        for step, own in zip(model["steps"], pn._weights(model), strict=True):
            own = {k: torch.tensor(v) for k, v in own.items()}
            part = getattr(net, step["id"].replace(".", "_"), None)
            if step["kind"] in ("dense", "output"):
                part.weight.copy_(own["weights"].T)
                part.bias.copy_(own["shift"])
            if step["kind"] == "factor":
                part.copy_(own["scale"])
            if "bend" in own:
                (part if step["kind"] == "activation" else getattr(net, f"{step['id']}_bend")).weight.copy_(
                    own["bend"]
                )
    return net


def plain_fit(graph, task="regression", rows=300, **params):
    """A network on three plain numbers, without a preparation."""
    rng = np.random.default_rng(0)
    x = rng.normal(size=(rows, 3))
    y = x[:, 0] - x[:, 1] ** 2 + rng.normal(size=rows) / 4
    y = y if task == "regression" else (y > 0.7).astype(float)
    spec = {
        "task": task, "model": "custom_network", "seed": 0, "networks": {"n@1": graph},
        "params": core.check_model("custom_network", task, {"network": "n@1", "max_epochs": 10, **params}),
    }  # fmt: skip
    state = [{"name": f"x{i}", "kind": "number", "flag": False} for i in range(3)]
    out = np.arange(rows) % 5 == 0
    return spec, x, y, lambda **k: pn.fit(spec, x, y, state, inner=lambda _: [(~out, out)], **k)


# ---------------------------------------------------------------- blocks and choices


@pytest.mark.parametrize("bend", [*pn.ACTIVATIONS, "softmax"])
def test_every_activation_says_the_same_in_training_answers_and_code(torch, bend):
    more = {"alpha": 1.7} if bend == "elu" else {"slope": 0.2} if bend == "leaky_relu" else {}
    middle = [node("dense_1", "dense", units=6, activation="none" if bend == "softmax" else bend, **more)]
    if bend != "none":
        middle += [node("dense_2", "dense", units=5, activation="none"), node("activation_1", "activation", kind=bend, **more)]  # fmt: skip
    graph = chain(node("input_1", "input"), *middle, node("output", "output"))
    _, x, _, fit = plain_fit(graph)
    model = fit()
    said = pn._say(model["steps"], pn._weights(model), x, False)
    weights = [{k: torch.tensor(v) for k, v in own.items()} for own in pn._weights(model)]
    np.testing.assert_allclose(
        said, pn._forward(torch, model["steps"], weights, torch.tensor(x), False), atol=1e-9
    )
    net = given(torch, graph, model)
    np.testing.assert_allclose(net(torch.tensor(x)).detach(), said, atol=1e-9)
    if bend == "prelu":
        assert pn._weights(model)[1]["bend"].item() != pn.FIRST_SLOPE  # it has learned


def test_a_layer_can_follow_the_width_of_its_block(torch):
    block = {
        "name": "Wide", "about": "",
        "nodes": [
            node("entry", "entry"),
            node("dense_1", "dense", like="block", times=2.0),
            node("dense_2", "dense", like="input", times=0.25),
            node("dense_3", "dense", like="block"),
            node("join_1", "join", how="add"),
            node("exit", "exit"),
        ],
        "edges": [*itertools.pairwise(["entry", "dense_1", "dense_2", "dense_3", "join_1", "exit"]), ["entry", "join_1"]],
    }  # fmt: skip
    own = {"id": "custom_1", "kind": "custom", "block": "w", "settings": {"repeat": 2}}
    graph = chain(node("input_1", "input"), node("dense_1", "dense", units=12), own, node("output", "output"))
    graph["blocks"] = {"w": block}
    sizes = [s["out"][0] for s in pn.inspect(graph, INPUTS)["steps"]]
    assert sizes == [2, 12, 24, 6, 12, 12, 24, 6, 12, 12, 1]
    assert pn.inspect_block(block, {}, (10,))["steps"][0]["out"] == [20]
    same_everywhere(torch, graph)

    alone = chain(node("input_1", "input"), node("dense_1", "dense", like="block"), node("output", "output"))
    said = problem(alone)
    assert "only inside a block of your own" in said["text"] and said["fix"]["setting"] == "like"
    assert (
        "dense_1.units" not in networks.ranges(graph, INPUTS, 1)
        or graph["nodes"][1]["settings"]["units"] == 12
    )


def test_whole_lines_are_hidden_while_learning(torch):
    graph = lines(node("dropout_1", "dropout", rate=0.5, hides="lines"))
    steps = pn.measure(pn.take_apart(graph), INPUTS, 1)
    v, dice = torch.ones(200, 5, 8), torch.Generator().manual_seed(0)
    hidden = _run_one(torch, {**steps[1], "from": ["start"]}, v, dice)
    kept = hidden[:, :, 0]
    assert set(kept.unique().tolist()) == {0.0, 2.0} and torch.equal(
        hidden, kept[:, :, None].expand(-1, -1, 8)
    )
    assert 0.4 < (kept == 0).float().mean() < 0.6
    same_everywhere(torch, graph)
    assert "nn.Dropout1d(0.5)" in networks.code_of(steps, INPUTS, "regression")

    rows = chain(
        node("input_1", "input"), node("dropout_1", "dropout", hides="lines"), node("output", "output")
    )
    said = problem(rows)
    assert "no whole lines" in said["text"] and said["fix"]["value"] == "numbers"


def _run_one(torch, step, v, dice):
    """What one step makes of these numbers while learning."""
    before = {"id": "start", "kind": "cut", "settings": {"length": v.shape[2]}, "from": ["x"]}
    first = {"id": "x", "kind": "input", "settings": {}, "from": [], "reads": {"numbers": list(range(v[0].numel())), "labels": []}}  # fmt: skip
    return pn._forward(torch, [first, before, step], [{}, {}, {}], v.flatten(1), True, dice)


def test_a_factor_for_each_column_is_learned(torch):
    graph = chain(
        node("input_1", "input"),
        node("factor_1", "factor"),
        node("dense_1", "dense"),
        node("output", "output"),
    )
    _, x, _, fit = plain_fit(graph)
    model = fit()
    scale = pn._weights(model)[1]["scale"]
    assert scale.shape == (3,) and (scale != 1).all()
    net = given(torch, graph, model)
    np.testing.assert_allclose(
        net(torch.tensor(x)).detach(), pn._say(model["steps"], pn._weights(model), x, False), atol=1e-9
    )
    assert "does not say how important" in pn.BLOCKS["factor"]["about"]


def test_the_likeness_of_two_paths(torch):
    graph = {
        "nodes": [node("input_1", "input"), node("dense_1", "dense", units=4), node("dense_2", "dense", units=4), node("join_1", "join", how="likeness"), node("output", "output")],
        "edges": [["input_1", "dense_1"], ["input_1", "dense_2"], ["dense_1", "join_1"], ["dense_2", "join_1"], ["join_1", "output"]],
    }  # fmt: skip
    _, x, _, fit = plain_fit(graph)
    model = fit()
    said = pn._say(model["steps"], pn._weights(model), x, False)
    net = given(torch, graph, model)
    np.testing.assert_allclose(net(torch.tensor(x)).detach(), said, atol=1e-9)
    graph["edges"].append(["input_1", "join_1"])
    assert "Only two paths" in problem(graph)["text"]


def test_the_gated_block_comes_with_the_app(torch):
    block = next(b for b in networks.list_blocks() if b["name"] == "Gated block")
    graph, key = networks.with_block(
        {"nodes": [], "edges": [], "blocks": {}}, networks.get_block(block["name"])
    )
    whole = chain(
        node("input_1", "input"), {"id": "custom_1", "kind": "custom", "block": key}, node("output", "output")
    )
    same_everywhere(torch, {**whole, "blocks": graph["blocks"]}, "two")


# ---------------------------------------------------------------- how it learns


NET = chain(node("input_1", "input"), node("dense_1", "dense", units=16), node("output", "output"))


@pytest.mark.parametrize(
    "params",
    [{"warm_up": 3}, {"average_weights": "yes"}, {"optimizer": "muon"}, {"second_memory": 0.9}],
    ids=["warm_up", "average", "muon", "memory"],
)
def test_each_way_of_learning_counts_and_works(torch, params):
    _, x, y, usual = plain_fit(NET, max_epochs=30)
    _, _, _, other = plain_fit(NET, max_epochs=30, **params)
    one, two = usual(), other()
    assert one["learning"]["validation"] != two["learning"]["validation"]
    error = np.square(pn.predict(two, x) - y).mean()
    assert error < 0.6 * y.var()


def test_a_warm_up_begins_with_small_steps(torch):
    """After one round the weights have moved less, the more rounds the steps take to reach their full size."""
    begun = pn._start_weights(torch, pn.measure(pn.take_apart(NET), [*INPUTS, {**INPUTS[0], "at": 2}], 1), 0)[
        1
    ]["weights"]
    moved = []
    for rounds in (0, 2, 50):
        _, _, _, fit = plain_fit(NET, max_epochs=1, warm_up=rounds, refit="no")
        moved.append(np.abs(pn._weights(fit())[1]["weights"] - begun.numpy()).mean())
    assert moved[0] > 1.5 * moved[1] > 1.5 * moved[2] > 0


def test_averaged_weights_change_less_from_round_to_round(torch):
    jumps = []
    for average in ("no", "yes"):
        _, _, _, fit = plain_fit(
            NET, max_epochs=40, patience=40, learning_rate=0.05, batch_size=16, average_weights=average
        )
        curve = np.array(fit()["learning"]["validation"])
        jumps.append(np.abs(np.diff(curve[10:])).mean())
    assert jumps[1] < 0.5 * jumps[0]


def test_muon_moves_only_the_weights_between_layers(torch):
    values = {k: torch.nn.Parameter(torch.randn(4, 4)) for k in ("between", "other")}
    groups = [{"params": list(values.values()), "weight_decay": 0.0, "speed": 0.5}]
    params = {"learning_rate": 0.001, "optimizer": "muon"}
    adam, muon = pn._movers(torch, params, groups, {id(values["between"])})
    assert isinstance(adam, torch.optim.AdamW) and adam.param_groups[0]["params"][0] is values["other"]
    assert isinstance(muon, pn._Muon) and muon.param_groups[0]["params"][0] is values["between"]
    assert muon.param_groups[0]["speed"] == 0.5


@pytest.mark.parametrize("shape", [(6, 6), (12, 5), (5, 12)])
def test_muon_makes_the_steps_of_pytorch(torch, shape, monkeypatch):
    if not hasattr(torch.optim, "Muon"):
        pytest.skip("needs PyTorch 2.9 to compare with")
    # Theirs with numbers of 32 bits: with 16 it could end Python on some computers, which is why we have our own.
    monkeypatch.setattr(torch, "bfloat16", torch.float32)
    torch.manual_seed(3)
    ours, theirs = (torch.nn.Parameter(v) for v in [torch.randn(shape)] * 2)
    theirs.data = theirs.data.clone()
    one = pn._Muon(torch, [{"params": [ours], "weight_decay": 0.1}], 0.01)
    two = torch.optim.Muon([theirs], lr=0.01, weight_decay=0.1, adjust_lr_fn="match_rms_adamw")
    for _ in range(5):
        ours.grad = torch.randn(shape)
        theirs.grad = ours.grad.clone()
        one.step()
        two.step()
    np.testing.assert_allclose(ours.detach().numpy(), theirs.detach().numpy(), atol=1e-5)


@pytest.mark.parametrize("optimizer", ["adamw", "sgd", "muon"])
def test_learning_never_uses_numbers_of_16_bits(torch, optimizer):
    """On Windows, PyTorch ends the whole program with them where the processor has a matrix unit (AMX)."""
    from torch.utils._python_dispatch import TorchDispatchMode

    seen = set()

    class Look(TorchDispatchMode):
        def __torch_dispatch__(self, func, types, args=(), kwargs=None):
            out = func(*args, **(kwargs or {}))
            seen.update(
                v.dtype for v in (out if isinstance(out, (list, tuple)) else [out]) if hasattr(v, "dtype")
            )
            return out

    _, _, _, fit = plain_fit(NET, max_epochs=2, optimizer=optimizer)
    with Look():
        fit()
    assert torch.float32 in seen
    assert not seen & {torch.bfloat16, torch.float16}


@pytest.mark.parametrize("kind", ["two", "three"])
def test_softer_classes_make_it_less_sure(torch, kind):
    sure = []
    for soft in (0.0, 0.3):
        graph = chain(
            node("input_1", "input"), node("dense_1", "dense"), node("output", "output", smoothing=soft)
        )
        df, fitted = trained(graph, kind, max_epochs=40, refit="no")
        said = core.predict_pipeline(fitted, df)[0]
        sure.append(np.abs(said - 0.5).mean() if kind == "two" else said.max(1).mean())
        assert any("less sure" in n for n in fitted["model"]["notes"]) == bool(soft)
    assert sure[1] < sure[0]


@pytest.mark.parametrize("many", [False, True])
def test_the_code_softens_classes_in_the_same_way(torch, many):
    out = (3,) if many else (1,)
    [step] = [{"settings": pn.settings_of(node("output", "output", smoothing=0.2)), "out": out}]
    made: dict = {}
    exec(
        "import torch\nfrom torch import nn\n" + "\n".join(networks._loss_code(step, "classification")), made
    )
    if many:
        assert "label_smoothing=0.2" in "\n".join(networks._loss_code(step, "classification"))
    said, truth = (
        (torch.zeros(4, 3), torch.tensor([0, 1, 2, 0])) if many else (torch.ones(4, 1) * 2, torch.ones(4))
    )
    wanted = np.log(3) if many else 0.9 * np.log1p(np.exp(-2)) + 0.1 * np.log1p(np.exp(2))
    assert made["loss"](said, truth).item() == pytest.approx(wanted, rel=1e-5)


@pytest.mark.parametrize(("kind", "members"), [("two", 1), ("three", 1), ("two", 3)])
def test_it_can_begin_at_the_usual_share_of_each_class(torch, kind, members):
    """With steps of almost no size it says for every row what it said at the start."""
    graph = chain(node("input_1", "input"), node("output", "output", starts_at="share", members=members))
    df, spec = prepared(kind)
    few = {"max_epochs": 1, "learning_rate": 1e-7, "refit": "no"}
    learned = df.filter(np.arange(len(df)) % 5 != 0)[spec["target"]]
    share = np.array([(learned == c).mean() for c in spec["classes"]])
    _, fitted = trained(graph, kind, **few)
    said = core.predict_pipeline(fitted, df)[0]
    middle = said.mean(0) if kind == "three" else said.mean()
    np.testing.assert_allclose(middle, share if kind == "three" else share[1], atol=0.03)
    _, fitted = trained(graph, kind, **few, class_weight="balanced")
    weighed = pn._weights(fitted["model"])[-1]["shift"]
    assert np.abs(weighed - weighed.mean()).max() < 0.05  # every class counts the same, and so is as likely


def test_a_start_at_the_share_means_nothing_for_a_number(torch):
    graph = chain(node("input_1", "input"), node("output", "output", starts_at="share", smoothing=0.2))
    _, fitted = trained(graph, "numbers", max_epochs=2)
    assert not any("less sure" in n for n in fitted["model"]["notes"])


# ---------------------------------------------------------------- what goes on inside


def test_units_that_always_give_0_are_counted_and_said(torch):
    graph = chain(node("input_1", "input"), node("dense_1", "dense", units=8), node("output", "output"))
    spec, x, _, fit = plain_fit(graph)
    model = fit()
    model["steps"][1]["weights"]["shift"] = pn._pack(np.array([-1e6] * 6 + [1.0] * 2))
    inputs = [{"name": f"x{i}", "at": i} for i in range(3)]
    said = pn._inside(model, x, inputs, 0)
    assert said["rows"] == 300 and said["looks"] == []
    assert said["idle"] == [{"step": "dense_1", "node": "dense_1", "kind": "dense", "idle": 6, "units": 8}]

    model["inside"] = said
    advice = networks.training_advice(spec, model)
    assert advice["case"] == "idle" and advice["said"].startswith("6 of 8 units of Dense 1 always give 0")
    assert advice["change"] == {"learning_rate": 0.0003}
    spec["params"]["learning_rate"] = 0.0002
    advice = networks.training_advice(spec, model)
    assert advice["change"] == {"dense_1.activation": "leaky_relu"} and advice["now"] == {
        "dense_1.activation": "relu"
    }
    # It can be done: the change is a setting that this network has.
    spec["params"] |= advice["change"]
    assert "inside" in fit()


def test_what_attention_looks_at(torch):
    """One square for each head, whose lines add up to 1, with the names of the columns."""
    graph = networks.template("attention")
    df, fitted = trained(graph, "two", max_epochs=3)
    model = fitted["model"]
    x = core.apply_prep(df, fitted["prep"])[0]
    looks = model["inside"]["looks"]
    names = {i["name"] for i in pn.matrix_inputs(fitted["prep"])}
    assert [one["node"] for one in looks] == ["custom_1"] * 2 and set(looks[0]["lines"]) == names == set(
        looks[1]["lines"]
    )
    heads = np.array(looks[0]["heads"])
    assert heads.shape == (4, len(names), len(names))
    np.testing.assert_allclose(heads.sum(-1), 1, atol=1e-3)

    # As PyTorch counts it, from the same numbers.
    one = next(i for i, s in enumerate(model["steps"]) if s["kind"] == "attention")
    weights = [{k: torch.tensor(v) for k, v in own.items()} for own in pn._weights(model)]
    learned = x[np.arange(len(x)) % 5 != 0]
    before = pn._forward(torch, model["steps"][:one], weights[:one], torch.tensor(learned), False)
    size, own = before.shape[-1], weights[one]
    theirs = torch.nn.MultiheadAttention(size, 4, batch_first=True).double()
    with torch.no_grad():
        theirs.in_proj_weight.copy_(own["ask"].T)
        theirs.in_proj_bias.copy_(own["ask_shift"])
        near = theirs(before, before, before, average_attn_weights=False)[1].mean(0)
    np.testing.assert_allclose(heads, near.numpy(), atol=1e-4)


def test_what_goes_on_inside_does_not_change_the_answers(torch):
    df, fitted = trained(networks.template("attention"), "two", max_epochs=2)
    x = core.apply_prep(df, fitted["prep"])[0]
    old = {k: v for k, v in fitted["model"].items() if k != "inside"}  # a run from before this existed
    np.testing.assert_array_equal(pn.predict(old, x), pn.predict(fitted["model"], x))
    assert networks.training_advice(fitted["spec"], old) is not None


# ---------------------------------------------------------------- a range instead of one number


def ranged(share=0.8, **output):
    return chain(node("input_1", "input"), node("dense_1", "dense", units=32), node("output", "output", loss="range", share=share, **output))  # fmt: skip


def spread_out(rows=3000):
    """The higher `a`, the more the target varies: a range has to be wider there."""
    rng = np.random.default_rng(3)
    a = rng.uniform(0, 1, rows)
    return pl.DataFrame({"a": a, "y": 10 + 5 * a + rng.normal(size=rows) * (0.2 + 2 * a)})


@pytest.mark.parametrize("members", [1, 3])
def test_a_range_is_learned_at_once_and_holds_about_its_share(torch, members):
    df = spread_out()
    folds = pl.Series(core.FOLD, np.arange(len(df)) % 3)
    df = df.with_columns(pl.int_range(len(df)).alias(core.ROW), folds)
    spec = {
        "target": "y", "classes": [], "task": "regression", "labels": None, "features": ["a"], "prep": {}, "model": "custom_network",
        "params": core.check_model("custom_network", "regression", {"network": "n@1", "max_epochs": 60}),
        "networks": {"n@1": ranged(members=members)}, "threshold": 0.5, "log_target": False, "seed": 0, "threads": 1,
    }  # fmt: skip
    learn = np.arange(len(df)) % 3 != 0
    fitted = json.loads(json.dumps(core.fit_pipeline(df, spec, learn)))
    pn.check(fitted["model"], 1, 1)
    middle, ends = core.predict_pipeline(fitted, df)[0], core.range_of(fitted, df)
    assert (ends[:, 0] <= middle).all() and (middle <= ends[:, 1]).all()
    held = core.held_in(df["y"].to_numpy()[~learn], ends[~learn], middle[~learn])
    assert 0.74 < held["held"] < 0.86 and held["held"] + held["below"] + held["above"] == pytest.approx(1)
    assert len(held["parts"]) == 5 and all(0.65 < p["held"] < 0.95 for p in held["parts"])
    wide = ends[:, 1] - ends[:, 0]
    a = df["a"].to_numpy()
    assert wide[a > 0.8].mean() > 2 * wide[a < 0.2].mean()
    # The table of predictions has the middle under the name of the target, as every other model, and both ends beside.
    spec = core.with_own_range({**fitted["spec"], "id": None})
    assert spec["range"]["width"] == core.LEARNED
    around, _ = core.learn_range(df, spec, np.zeros(df.height))
    table, _ = core.predictions_table({**fitted, "spec": spec, "around": around}, df, "range")
    assert table.columns == ["y", "y_low", "y_high"] and table["y"].to_list() == pytest.approx(
        middle.tolist()
    )


def test_the_code_learns_the_same_range(torch):
    step = {"settings": pn.settings_of(node("output", "output", loss="range", share=0.5)), "out": (3,)}
    made: dict = {}
    exec("import torch\nfrom torch import nn\n" + "\n".join(networks._loss_code(step, "regression")), made)
    said, truth = torch.tensor([[1.0, 2.0, 3.0]]), torch.tensor([5.0])
    assert made["loss"](said, truth).item() == pytest.approx((0.25 * 4 + 0.5 * 3 + 0.75 * 2) / 3)


def test_another_goal_takes_the_place_of_a_range(torch):
    """With a goal chosen for the run, the network has one answer again."""
    _, fitted = trained(ranged(), "numbers", max_epochs=2, objective="absolute")
    assert fitted["model"]["steps"][-1]["out"] == [1] and not pn.gives_range(fitted["model"])


def test_a_run_says_how_many_rows_its_range_held(torch, tmp_path):
    spread_out(900).write_csv(tmp_path / "t.csv")
    p = lc.create(tmp_path / "demo", task="regression")
    p.add(tmp_path / "t.csv")
    p.roles("t", y="target")
    p.split("t", folds=3)
    p.save_network("wide", ranged(share=0.6))
    run = p.train("custom_network", params={"network": "wide", "max_epochs": 30})
    held = run["held_range"]
    assert run["spec"]["range"] == {"share": 0.6, "width": "learned"}  # and not the usual 80% of other models
    assert run["range"] == {"share": 0.6, "width": "learned", "rows": 720, "inside": held["held"]}
    assert held["share"] == 0.6 and held["rows"] == 720 and 0.4 < held["held"] < 0.8
    oof = store_files.read(p.store.path / "runs" / run["id"] / "oof")
    assert ((oof["actual"] >= oof["low"]) & (oof["actual"] <= oof["high"])).mean() == pytest.approx(
        held["held"]
    )
    tested = p.final_evaluation(run)
    assert tested["held_range"]["rows"] == 180
    said = p.train("custom_network", params={"network": "wide", "max_epochs": 1, "learning_rate": 1e-6})
    if abs(said["held_range"]["held"] - 0.6) > 0.05:
        assert any("The range should hold 60%" in n for n in said["notes"])
    tried = p.try_row(run["id"], {"a": 0.5})
    assert "(6 in 10)" in tried["said"] and set(tried["now"]["answer"]) == {"y", "y_low", "y_high"}


@pytest.mark.parametrize("name", ["simple", "careful", "residual", "wide_and_deep", "attention"])
def test_every_place_to_look_is_one_the_network_can_take(torch, tmp_path, name):
    spread_out(200).with_columns(kind=pl.Series(["a", "b"] * 100)).write_csv(tmp_path / "t.csv")
    p = lc.create(tmp_path / "demo", task="regression")
    p.add(tmp_path / "t.csv")
    p.roles("t", y="target")
    p.split("t", folds=3)
    p.save_network("mine", networks.template(name))
    said = p.check_network("mine", places=True)
    more, standard = said["other_ranges"], core.MODELS["custom_network"]["params"]
    assert more and not set(more) & set(said["ranges"])
    assert set(more) <= {*said["settings"], *standard}
    for key, place in more.items():
        for value in place if isinstance(place, list) else place.values():
            params, _, graphs = networks.chosen(p.store, {"network": "mine", key: value}, None)
            networks.check_trial(params, graphs, "regression")
            if key in standard:
                core.check_model("custom_network", "regression", params)
    usual = networks.look(p.store, None, None, False)
    [graph] = graphs.values()
    ranges = networks.ranges(graph, usual["inputs"], usual["outputs"])
    plan = tuning.plan(
        "custom_network", "regression", {"network": "mine"}, {"trials": 9, "space": more}, 160, ranges
    )
    assert set(plan.space["custom_network"]) == set(more)


def test_one_ready_made_network_is_recommended(torch, tmp_path):
    p = lc.create(tmp_path / "demo", task="regression")
    assert networks.recommended(p.store)["name"] == "eight"  # also before there is a table
    spread_out(200).write_csv(tmp_path / "t.csv")
    p.add(tmp_path / "t.csv")
    p.roles("t", y="target")
    p.split("t", folds=3)
    found = p.networks()
    assert found["recommended"]["name"] == "eight" and found["recommended"]["why"]
    assert found["recommended"]["name"] in {t["name"] for t in found["templates"]}
    ahead = lc.create(tmp_path / "ahead", task="forecasting")
    assert networks.recommended(ahead.store)["name"] == "whole_past"


def test_the_reason_stays_with_the_run_that_follows_it(torch, tmp_path):
    spread_out(300).write_csv(tmp_path / "t.csv")
    p = lc.create(tmp_path / "demo", task="regression")
    p.add(tmp_path / "t.csv")
    p.roles("t", y="target")
    p.split("t", folds=3)
    p.save_network("small", networks.template("simple"))
    params = {"network": "small", "max_epochs": 6, "optimizer": "sgd", "learning_rate": 5.0}
    first = p.train("custom_network", params=params)
    advice = first["training_advice"]
    after = p.train("custom_network", params=params | advice["change"], advice_from=first["id"])
    assert after["because"] == {"run": first["id"], **{k: advice[k] for k in ("said", "change", "now")}}
    # A run that does something else does not say that it followed the advice.
    other = p.train("custom_network", params=params | {"learning_rate": 0.2}, advice_from=first["id"])
    assert "because" not in other
    with pytest.raises(PipelineError, match="not say what to try"):
        plain = p.train("ridge")
        p.train("custom_network", params=params, advice_from=plain["id"])
