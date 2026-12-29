"""The network builder in a real browser: with the mouse, with the keyboard only, and on to a trained model."""

import json
import re
import time
from pathlib import Path

import polars as pl
import pytest
from playwright.sync_api import expect
from test_ui import page, take, workbench  # noqa: F401  (the fixtures of the other walk)

import lowcodeml as lc
from lowcodeml import portable_network as pn
from lowcodeml.training import get_run

FIELDS = (Path(lc.__file__).parent / "ui" / "pages-network.js").read_text(encoding="utf-8")
FIELDS = FIELDS[FIELDS.index("const FIELDS = {") : FIELDS.index("const FIELD_HINTS")]


@pytest.fixture
def builder(page, workbench, csv, tmp_path):  # noqa: F811
    """An open project with a split, and a function that opens the builder."""
    problems = []
    page.on("console", lambda m: problems.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: problems.append(str(e)))
    p = lc.create(tmp_path / "projects" / "demo", task="classification")
    p.add(csv)
    p.roles("people", left="target", id="id", branch="ignore", day="ignore")
    p.split("people", folds=3)
    page.goto(workbench)
    page.get_by_role("link", name="demo").first.click()
    page.get_by_role("navigation").get_by_role("link", name="Model").click()
    page.get_by_role("link", name="Build a neural network").click()
    yield p
    assert not problems


def block(page, name):  # noqa: F811
    return page.locator(".net-canvas .net-box").filter(has=page.get_by_text(name, exact=True))


def kept_results(project):
    return json.loads((project.store.path / "findings.json").read_text(encoding="utf-8"))


def arrows(page):  # noqa: F811
    """Every block with what it reads, as a screen reader hears it."""
    said = page.locator(".net-canvas .net-box").evaluate_all(
        "all => all.map((n) => n.getAttribute('aria-label'))"
    )
    return {s.split(",")[0]: (re.findall(r"reads ([^.]+)", s) or [""])[0] for s in said}


def middle(box):
    return box["x"] + box["width"] / 2, box["y"] + box["height"] / 2


def drag(page, start, end):  # noqa: F811
    page.mouse.move(*start)
    page.mouse.down()
    page.mouse.move((start[0] + end[0]) / 2, (start[1] + end[1]) / 2, steps=4)
    page.mouse.move(*end, steps=4)
    page.mouse.up()


def test_a_network_is_drawn_with_the_mouse_and_trained(builder, page, torch):  # noqa: F811
    page.get_by_role("link", name="Simple", exact=True).click()
    state = page.locator(".net-state")
    expect(state).to_contain_text("Ready to train.")
    parts = page.locator(".net-list")

    # A click puts a block after the chosen one, and it can be dragged onto an arrow.
    block(page, "Dense 1").click()
    parts.get_by_role("button", name=re.compile("^Dropout")).click()
    assert arrows(page)["Dense 2"] == "Dropout 1"
    parts.get_by_role("button", name=re.compile("^Join")).scroll_into_view_if_needed()
    low, high = block(page, "Dense 2").bounding_box(), block(page, "Answer").bounding_box()
    gap = (middle(low)[0], (low["y"] + low["height"] + high["y"]) / 2)
    drag(page, middle(parts.get_by_role("button", name=re.compile("^Join")).bounding_box()), gap)
    assert arrows(page)["Answer"] == "Join 1"
    expect(state).to_contain_text("Not ready yet.")

    # An arrow is drawn from the dot below a block.
    dot = page.locator('.net-node:has-text("Columns 1") .net-out').bounding_box()
    drag(page, middle(dot), middle(block(page, "Join 1").bounding_box()))
    assert arrows(page)["Join 1"] == "Dense 2 and Columns 1"
    expect(state).to_contain_text("Ready to train.")

    # A circle is refused.
    dot = page.locator('.net-node:has-text("Dense 2") .net-out').bounding_box()
    drag(page, middle(dot), middle(block(page, "Dense 1").bounding_box()))
    expect(page.locator(".toast")).to_contain_text("circle")
    assert arrows(page)["Dense 1"] == "Columns 1"

    # A block that is moved stays there, until everything is arranged again.
    def aside():
        return block(page, "Dropout 1").bounding_box()["x"] - block(page, "Dense 1").bounding_box()["x"]

    x, y = middle(block(page, "Dropout 1").bounding_box())
    drag(page, (x, y), (x + 160, y))
    assert aside() > 60
    page.get_by_role("button", name="Arrange").click()
    assert aside() < 60
    page.get_by_role("button", name="Undo").click()
    assert aside() > 60
    page.get_by_role("button", name="Undo").click()
    assert abs(aside()) < 2

    block(page, "Dense 1").click()
    units = page.locator(".net-side").get_by_label(re.compile("^Units"))
    units.fill("16")
    units.press("Tab")
    expect(block(page, "Dense 1")).to_contain_text("16 units")

    # Another page and back: the drawing is still there.
    page.get_by_role("navigation").get_by_role("link", name="Explore").click()
    page.go_back()
    expect(block(page, "Dense 1")).to_contain_text("16 units")

    page.get_by_role("button", name="Train it").click()
    page.locator("dialog").get_by_label("Name", exact=True).fill("churn")
    page.locator("dialog").get_by_role("button", name="Save", exact=True).click()
    expect(page.get_by_text(re.compile("weights learn from"))).to_be_visible()
    page.get_by_text("Settings of the training", exact=True).click()
    page.get_by_label(re.compile("^Rounds, at most")).fill("8")
    page.get_by_role("button", name="Train", exact=True).click()
    expect(page.get_by_role("heading", name="Run 0002, PyTorch - Network churn, version 1")).to_be_visible()
    expect(page.get_by_role("figure", name="How the network learned")).to_contain_text("stopped at")
    expect(page.locator("[data-run] .net-picture")).to_contain_text("Join 1")
    run = builder.runs()[1]  # the boosted tree beside it came first
    assert run["spec"]["params"]["network"] == "churn@1" and run["spec"]["params"]["max_epochs"] == 8
    graph = builder.network("churn")
    assert ["input_1", "join_1"] in graph["edges"] and all("x" not in n for n in graph["nodes"])


def test_the_builder_works_with_the_keyboard_only(builder, page):  # noqa: F811
    page.get_by_role("link", name="With brakes", exact=True).focus()
    page.keyboard.press("Enter")
    expect(page.locator(".net-state")).to_contain_text("Ready to train.")
    # One stop for the whole drawing. Inside it the arrow keys follow the arrows.
    assert page.locator('.net-canvas .net-box[tabindex="0"]').count() == 1
    page.locator('.net-canvas .net-box[tabindex="0"]').focus()
    for name in ("Dense 1", "Normalize 1"):
        page.keyboard.press("ArrowDown")
        expect(block(page, name)).to_be_focused()

    # C begins an arrow, and Enter ends it at another block.
    page.keyboard.press("c")
    expect(page.locator(".net-hint")).to_contain_text("An arrow from Normalize 1")
    for _ in range(3):
        page.keyboard.press("ArrowDown")
    expect(block(page, "Dense 2")).to_be_focused()
    page.keyboard.press("Enter")
    assert arrows(page)["Dense 2"] == "Normalize 1"
    page.keyboard.press("Control+z")
    assert arrows(page)["Dense 2"] == "Dropout 1"
    expect(block(page, "Dense 2")).to_be_focused()

    # Enter goes to the settings, and what is typed there does not lose its place.
    page.keyboard.press("Enter")
    units = page.locator(".net-side").get_by_label(re.compile("^Units"))
    expect(units).to_be_focused()
    page.keyboard.press("Control+a")
    page.keyboard.type("5000")
    page.keyboard.press("Enter")
    expect(page.locator(".net-side [role=alert]").first).to_contain_text("whole number from 0 to 4,096")
    page.keyboard.press("Control+a")
    page.keyboard.type("48")
    page.keyboard.press("Enter")
    expect(block(page, "Dense 2")).to_contain_text("48 units")
    expect(units).to_be_focused()

    # Delete closes the gap.
    block(page, "Dense 2").focus()
    page.keyboard.press("Home")
    for _ in range(4):
        page.keyboard.press("ArrowDown")
    expect(block(page, "Dropout 1")).to_be_focused()
    page.keyboard.press("Delete")
    assert arrows(page)["Dense 2"] == "Activation 1"

    page.keyboard.press("Control+s")
    page.keyboard.type("quiet")
    page.keyboard.press("Enter")
    expect(page.get_by_role("heading", level=1)).to_have_text("quiet")
    assert [n["kind"] for n in builder.network("quiet")["nodes"]].count("dropout") == 0


def test_a_block_of_ones_own_is_made_used_again_and_opened(builder, page):  # noqa: F811
    page.get_by_role("link", name="With brakes", exact=True).click()
    block(page, "Dense 1").click()
    for name in ("Normalize 1", "Activation 1"):
        block(page, name).click(modifiers=["Shift"])
    page.locator(".net-tools").get_by_role("button", name="Make one block…").click()
    page.locator("dialog").get_by_label("Name", exact=True).fill("Calm layer")
    page.get_by_role("button", name="Save block").click()
    expect(block(page, "Calm layer")).to_be_visible()
    assert arrows(page)["Dropout 1"] == "Calm layer"

    own = page.locator(".net-list").get_by_role("button", name=re.compile("^Calm layer"))
    own.click()
    assert list(arrows(page)).count("Calm layer") == 1 and page.locator(".net-node.of-own").count() == 2
    page.locator(".net-side").get_by_label("Times in a row").fill("3")
    page.keyboard.press("Tab")
    expect(page.locator(".net-node.again")).to_contain_text("3 times in a row")
    expect(page.locator(".net-state")).to_contain_text("Ready to train.")

    page.locator(".net-side").get_by_role("button", name="Open it here").click()
    expect(page.locator(".net-side h2")).to_have_text("9 blocks chosen")
    page.get_by_role("button", name="Undo").click()
    expect(page.locator(".net-node.of-own")).to_have_count(2)

    # It waits in the overview, and in every other project.
    page.get_by_role("link", name="All networks").click()
    expect(page.get_by_role("button", name="Delete the block Calm layer")).to_be_visible()


def test_every_setting_can_be_changed_in_the_pane(builder, page):  # noqa: F811
    page.get_by_role("link", name="Deep with shortcuts", exact=True).click()
    side = page.locator(".net-side")
    for kind, part in pn.BLOCKS.items():  # nothing that a block can do is missing, or has a raw name
        for key in part["settings"]:
            assert re.search(rf"[ {{]{key}: \"", FIELDS), (kind, key)
    block(page, "Dense 1").click()
    expect(side.get_by_label(re.compile("^Slope below zero"))).to_be_hidden()
    side.get_by_label(re.compile("^Activation")).select_option("leaky_relu")
    side.get_by_label(re.compile("^Slope below zero")).fill("0.2")
    expect(side.get_by_text("In PyTorch: negative_slope.")).to_be_visible()
    more = side.locator("summary", has_text="More settings")
    expect(side.get_by_label(re.compile("^Add a constant"))).to_be_hidden()
    more.click()
    side.get_by_label(re.compile("^Add a constant")).select_option("no")
    side.get_by_label(re.compile("^Penalty for large weights")).fill("2.5")
    page.keyboard.press("Tab")
    expect(block(page, "Dense 1")).to_contain_text(re.compile("2 changed.*Leaky ReLU"))
    expect(side).to_contain_text("2.5 × 0.01 = 0.025")
    expect(side).to_contain_text("Changed. Usual: 1")

    # Back to the usual value, and from the pane to the drawing, by keyboard.
    side.get_by_role("button", name="Use the usual value of Penalty for large weights").press("Enter")
    expect(side.get_by_label(re.compile("^Penalty for large weights"))).to_be_focused()
    expect(side.get_by_label(re.compile("^Penalty for large weights"))).to_have_value("1")
    expect(block(page, "Dense 1")).to_contain_text(re.compile("1 changed.*Leaky ReLU"))
    page.keyboard.press("Escape")
    expect(block(page, "Dense 1")).to_be_focused()

    # The same inside a block of several, for this place only. What was folded open stays so at the next block.
    block(page, "Residual block").first.click()
    side.locator("summary", has_text="Settings inside").click()
    inner = side.locator(".form", has=page.get_by_role("heading", name="Dense 2", exact=True)).last
    inner.get_by_label(re.compile("^Weights begin")).select_option("glorot")
    block(page, "Dense 1").click()
    expect(side.get_by_label(re.compile("^Add a constant"))).to_have_value("no")
    expect(page.locator(".net-state")).to_contain_text("Ready to train.")
    page.keyboard.press("Control+s")
    page.locator("dialog").get_by_label("Name", exact=True).fill("tuned")
    page.locator("dialog").get_by_role("button", name="Save", exact=True).click()
    expect(page.get_by_role("heading", level=1)).to_have_text("tuned")
    nodes = {n["id"]: n for n in builder.network("tuned")["nodes"]}
    assert nodes["dense_1"]["settings"] | {"units": 64} == {
        "units": 64, "activation": "leaky_relu", "slope": 0.2, "bias": "no", "penalty": 1,
    }  # fmt: skip
    assert [n["set"] for n in nodes.values() if n["kind"] == "custom"] == [{"dense_2.start": "glorot"}]


def test_advice_is_followed_with_one_click(builder, page):  # noqa: F811
    page.get_by_role("link", name="Simple", exact=True).click()
    expect(page.locator(".net-state")).to_contain_text("Ready to train.")
    block(page, "Answer").click()
    page.keyboard.press("Delete")
    page.get_by_role("button", name="Add it").click()
    expect(page.locator(".net-state")).to_contain_text("Ready to train.")
    assert arrows(page)["Answer"] == "Dense 2"
    # The three parts fit beside each other, and nothing is wider than the screen.
    for width in (1360, 1000, 390):
        page.set_viewport_size({"width": width, "height": 800})
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def test_the_settings_of_blocks_are_searched_from_the_model_page(builder, page, torch):  # noqa: F811
    builder.save_network("small", builder.network("simple"))
    page.get_by_role("navigation").get_by_role("link", name="Model").click()
    # A choice opened before the new page is there would be shut by it.
    expect(page.get_by_role("heading", name="Model", level=1)).to_be_focused()
    take(page, "Model", "Network of your own")
    expect(page.get_by_text(re.compile("weights learn from"))).to_be_visible()
    page.get_by_text("Settings of its blocks", exact=True).click()
    for name in ("units", "activation"):  # all of them can be set by hand too
        expect(page.get_by_label(re.compile(f"^Dense 1: {name}"))).to_be_visible()
    expect(page.get_by_label(re.compile("^Dense 1: slope"))).to_have_count(0)
    page.locator('label.field:has(> span:text-is("Settings")) select').select_option("search")
    page.get_by_label("Trials, at most").fill("2")
    page.get_by_text("Where to look", exact=True).click()
    page.get_by_label("Dense 1: units: from").fill("4")
    page.get_by_label("Dense 1: units: to").fill("8")
    # Any other setting can be searched too, of a block and of the training.
    more = page.get_by_label(re.compile("^Search another setting"))
    more.select_option(label="Dense 1: activation")
    page.get_by_label("Dense 1: activation: values to try").fill("relu, gelu")
    more.select_option("warm_up")
    page.get_by_label("Rounds of small steps first, 0 for none: to").fill("3")
    page.get_by_role("button", name="Train", exact=True).click()
    expect(page.get_by_role("heading", name="Run 0002")).to_be_visible()
    expect(page.get_by_role("heading", name="What the search found in 2 trials")).to_be_visible()
    run = builder.runs()[1]  # the boosted tree beside it came first
    assert run["tuning"]["space"]["custom_network"]["dense_1.units"] == {"from": 4, "to": 8}
    assert run["tuning"]["space"]["custom_network"]["dense_1.activation"] == ["relu", "gelu"]
    assert run["tuning"]["space"]["custom_network"]["warm_up"] == {"from": 0, "to": 3}


def test_the_run_page_says_what_to_try_next_and_fills_it_in(builder, page):  # noqa: F811
    builder.save_network("small", builder.network("simple"))
    params = {"network": "small", "max_epochs": 6, "optimizer": "sgd", "learning_rate": 5.0}
    advice = builder.train("custom_network", params=params)["training_advice"]
    assert advice["change"] == {"learning_rate": 0.05}
    page.reload()
    page.get_by_role("navigation").get_by_role("link", name="Model").click()
    page.get_by_role("link", name="0001", exact=True).click()
    # The Model page showed this run already. A part opened before the new page is there would be shut by it.
    expect(page.get_by_role("heading", name="Model", level=1)).to_be_focused()
    net = page.locator("[data-run]")
    expect(net.get_by_text("the steps are too large")).to_be_visible()
    page.get_by_text("Step size and gradient", exact=True).click()
    expect(page.get_by_role("figure", name="Length of the gradient")).to_be_visible()
    expect(net.get_by_text("were shortened")).to_be_visible()

    learned = net.locator(".chart-box", has=page.get_by_role("figure", name="How the network learned"))
    learned.get_by_role("button", name="Add to report").click()
    expect(page.get_by_text("Added to the report")).to_be_visible()
    kept = kept_results(builder)[-1]["text"]
    assert "the steps are too large" in kept and "Try size of a step 0.05 instead of 5." in kept

    page.get_by_role("button", name="Try size of a step 0.05 instead of 5").click()
    form = page.locator(".panel")
    step = form.get_by_label(re.compile("^Size of a step"))
    expect(step).to_have_value("0.05")
    # Training like this keeps the reason with the new run.
    form.get_by_role("button", name="Train", exact=True).click()
    expect(page.get_by_text("This run follows what run 0001 said: “The error jumps")).to_be_visible()
    expect(page.get_by_text("It used size of a step 0.05 instead of 5.")).to_be_visible()
    [last] = [r["id"] for r in builder.runs() if r["model"] == "custom_network" and r["id"] != "0001"]
    assert get_run(builder.store, last)["because"]["run"] == "0001"
    page.go_back()
    page.go_back()
    page.get_by_role("button", name="Try size of a step 0.05 instead of 5").click()
    page.get_by_role("button", name="Put the old value back").click()
    expect(step).to_have_value("5")

    # The usual size follows the way of learning, a chosen one stays.
    way = form.get_by_label(re.compile("^Way of learning"))
    form.get_by_text("Settings of the training", exact=True).click()
    way.select_option("adamw")
    expect(step).to_have_value("5")
    expect(form.get_by_label(re.compile("^Share of the last step"))).to_be_hidden()
    step.fill("0.001")
    way.select_option("sgd")
    expect(step).to_have_value("0.05")
    expect(form.get_by_label(re.compile("^Share of the last step"))).to_have_value("0.9")


def test_the_old_value_comes_back_while_the_page_is_still_changing(builder, page):  # noqa: F811
    builder.save_network("small", builder.network("simple"))
    params = {"network": "small", "max_epochs": 6, "optimizer": "sgd", "learning_rate": 5.0}
    assert builder.train("custom_network", params=params)["training_advice"]["change"] == {
        "learning_rate": 0.05
    }
    page.goto(page.url.split("#")[0] + "#/demo/model?run=0001")
    page.reload()
    page.get_by_role("button", name="Try size of a step 0.05 instead of 5").click()
    step = page.locator(".panel").get_by_label(re.compile("^Size of a step"))
    expect(step).to_have_value("0.05")
    # The address has gone back already, and the page before is still there because its answer takes a while.
    page.route("**/runs/**", lambda route: (time.sleep(1.5), route.continue_()))
    page.evaluate("history.back()")
    page.wait_for_function("!location.hash.includes('advised')")
    page.get_by_role("button", name="Put the old value back").click()
    expect(step).to_have_value("5")


def test_a_network_is_compared_with_a_tree_and_the_version_before(builder, page):  # noqa: F811
    graph = builder.network("simple")
    builder.save_network("small", graph)
    next(n for n in graph["nodes"] if n["id"] == "dense_1")["settings"]["units"] = 8
    builder.save_network("small", graph)
    page.reload()
    page.get_by_role("link", name="Train it").click()
    form = page.locator(".panel")
    beside = form.get_by_role("group", name="Compare with")
    expect(beside.get_by_label("A boosted tree with its usual settings")).to_be_checked()
    expect(beside.get_by_label("Version 1, the one before, as it was drawn")).to_be_checked()
    form.get_by_text("Settings of the training", exact=True).click()
    form.get_by_label(re.compile("^Rounds, at most")).fill("4")
    page.get_by_role("button", name="Train", exact=True).click()
    expect(page.get_by_role("heading", name="Run 0003, PyTorch - Network small, version 2")).to_be_visible()
    found = page.get_by_role("region", name="Compared with the runs beside it")
    expect(found.get_by_role("row")).to_have_count(3)
    expect(found).to_contain_text("another kind of model")
    expect(found).to_contain_text("Dense 1: units 8 instead of 64")
    page.locator("[data-run] .row", has_text="Is it better?").get_by_role(
        "button", name="Add to report"
    ).click()
    expect(page.get_by_text("Added to the report")).to_be_visible()
    kept = kept_results(builder)[-1]
    assert kept["title"] == "Compared with the runs beside it, run 0003" and len(kept["rows"]) == 2
    assert "Dense 1: units 8 instead of 64" in str(kept["rows"])
    # The next change is compared with this run.
    expect(beside.get_by_label("Run 0003, which these settings come from")).to_be_checked()
    expect(beside.get_by_label("Version 1, the one before, as it was drawn")).not_to_be_checked()


def test_the_run_shows_where_numbers_were_cut(builder, page):  # noqa: F811
    graph = builder.network("attention")
    next(n for n in graph["nodes"] if n["kind"] == "tokens")["settings"] |= {"numbers": "ranges", "ranges": 5}
    builder.save_network("cut", graph)
    builder.train("custom_network", params={"network": "cut", "max_epochs": 2})
    page.reload()
    page.get_by_role("navigation").get_by_role("link", name="Model").click()
    # The page shows the only run by itself. Choosing it once more would draw the page anew, and close what is open.
    expect(page.get_by_role("figure", name="How the network learned")).to_be_visible()
    page.get_by_text(re.compile("^Ranges of the numbers")).click()
    found = page.get_by_role("region", name="Ranges of the numbers")
    expect(found.get_by_role("row", name=re.compile("^age"))).to_contain_text("5")
    assert found.locator(".net-cuts").first.locator("line").count() == 6


def test_the_run_shows_what_attention_looks_at_and_what_stands_still(builder, page):  # noqa: F811
    builder.save_network("looks", builder.network("attention"))
    run = builder.train("custom_network", params={"network": "looks", "max_epochs": 2})
    # A run whose units have died, which training alone does not make for sure.
    place = builder.store.path / "runs" / run["id"] / "run.json"
    told = json.loads(place.read_text(encoding="utf-8"))
    told["network"]["inside"]["idle"] = [
        {"step": "custom_1#2.dense_1", "node": "custom_1", "kind": "dense", "idle": 30, "units": 32}
    ]
    place.write_text(json.dumps(told), encoding="utf-8")
    page.reload()
    page.get_by_role("navigation").get_by_role("link", name="Model").click()
    expect(page.get_by_text("round 2: 30 of 32 units always give 0")).to_be_visible()
    expect(page.locator(".net-picture .net-mark")).to_have_count(1)
    page.get_by_text("What Attention looks at", exact=True).click()
    chart = page.locator(".chart-box", has=page.get_by_role("figure", name="Which lines look at which"))
    expect(chart).to_contain_text("Average of all heads")
    expect(chart).to_contain_text("no proof that a column causes the outcome")
    page.get_by_label(re.compile("^Head")).select_option("2")
    expect(chart).to_contain_text("Head 3")


def test_the_network_as_a_list(builder, page):  # noqa: F811
    """Everything that the drawing says and does, without the drawing: at 400% zoom or with a screen reader."""
    page.get_by_role("link", name="Short and long way", exact=True).click()
    page.get_by_role("button", name="As a list").click()
    expect(page.locator(".net-canvas")).to_be_hidden()
    lines = page.get_by_role("list", name="The blocks in order")
    names = [n.get_by_role("button").inner_text() for n in lines.get_by_role("listitem").all()]
    assert names[0].startswith("Columns") and names[-1] == "Answer"
    join = lines.get_by_role("listitem").filter(has=page.get_by_role("button", name="Join 1"))
    expect(join).to_contain_text("Reads Dense 2 and")
    expect(join).to_contain_text("Gives on")

    lines.get_by_role("button", name="Dropout 1").press("Enter")
    expect(page.locator(".net-side").get_by_role("heading", name="Dropout 1")).to_be_visible()
    lines.get_by_role("button", name="Dropout 1").press("Delete")
    expect(lines.get_by_role("button", name="Dropout 1")).to_have_count(0)
    page.locator(".net-list").get_by_role("button", name=re.compile("^Factor")).click()
    expect(lines.get_by_role("button", name="Factor per column 1")).to_be_focused()

    page.get_by_role("button", name="As a drawing").click()
    expect(block(page, "Factor per column 1")).to_be_visible()

    # In a window as narrow as one at 400% zoom, it begins as a list, and nothing has to be moved sideways.
    page.set_viewport_size({"width": 340, "height": 700})
    page.reload()
    expect(page.get_by_role("button", name="As a drawing")).to_be_visible()
    wide = page.locator(".net-builder").evaluate("e => [e.scrollWidth, e.clientWidth]")
    assert wide[0] <= wide[1] + 1


def test_the_loss_is_chosen_in_the_answer_and_seen_on_the_drawing_and_the_run(builder, page, torch):  # noqa: F811
    page.get_by_role("link", name="Simple", exact=True).click()
    answer = block(page, "Answer")
    expect(answer).to_contain_text("learns by cross-entropy")
    answer.click()
    side = page.locator(".net-side")
    loss = side.get_by_label("Loss, what it learns to get right")
    # Only what suits classes is offered, and what belongs to one loss alone comes with it.
    assert loss.locator("option").evaluate_all("all => all.map((o) => o.value)") == [
        "auto",
        "cross_entropy",
        "focal",
    ]
    expect(side.get_by_label("Focus on the hard rows")).to_be_hidden()
    loss.select_option("focal")
    expect(answer).to_contain_text("learns by focal loss")
    side.get_by_label("Focus on the hard rows").fill("1.5")
    side.get_by_label("Members, networks that learn side by side").fill("3")
    page.keyboard.press("Tab")
    expect(answer).to_contain_text("3 members, focal loss")
    expect(page.locator(".net-state")).to_contain_text("Ready to train.")
    page.get_by_role("button", name="Save", exact=True).click()
    dialog = page.get_by_role("dialog")
    dialog.get_by_label("Name").fill("rare")
    dialog.get_by_role("button", name="Save").click()
    expect(dialog).to_be_hidden()
    run = builder.train("custom_network", params={"network": "rare", "max_epochs": 3})
    assert run["network"]["loss"] == {"loss": "focal", "focus": 1.5}
    page.goto(page.url.split("/model")[0] + f"/model?run={run['id']}")
    expect(page.get_by_text("It learned with this loss: focal loss with a focus of 1.5.")).to_be_visible()
    expect(page.get_by_text("Its answer is the average of 3 members.")).to_be_visible()


def test_what_a_model_aims_for_stays_when_a_network_takes_its_place(page, workbench, csv, tmp_path):  # noqa: F811
    p = lc.create(tmp_path / "projects" / "demo", task="regression")
    p.add(csv)
    p.roles("people", income="target", id="id")
    p.split("people", folds=3)
    p.save_network("own", p.network("simple"))
    page.goto(workbench)
    page.get_by_role("link", name="demo").first.click()
    page.get_by_role("navigation").get_by_role("link", name="Model").click()
    take(page, "Model", re.compile("^LightGBM - Gradient-boosted trees"))
    aim = page.get_by_label("What to aim for")
    aim.select_option("quantile")
    page.get_by_label("Level (0.9: 9 in 10 stay below)").fill("0.8")
    take(page, "Model", re.compile("^PyTorch - Network of your own"))
    expect(aim).to_have_value("quantile")
    expect(page.get_by_label("Level (0.9: 9 in 10 stay below)")).to_have_value("0.8")
    aim.select_option("drawn")
    take(page, "Model", re.compile("^LightGBM - Gradient-boosted trees"))
    expect(aim).to_have_value("squared")


def test_the_pane_works_at_twice_the_size(builder, page):  # noqa: F811
    page.set_viewport_size({"width": 640, "height": 400})  # what a window of 1280 by 800 shows at 200%
    page.get_by_role("link", name="Simple", exact=True).click()
    block(page, "Dense 1").click()
    side = page.locator(".net-side")
    side.locator("summary", has_text="More settings").click()
    fields = side.locator("input:visible, select:visible")
    assert fields.count() >= 7
    for one in fields.all():
        one.focus()
        box = one.bounding_box()
        assert box["x"] >= 0 and box["x"] + box["width"] <= 640 and 0 <= box["y"] <= 400
    assert page.evaluate("document.documentElement.scrollWidth") <= 640


def test_readings_over_time_are_set_in_words(page, workbench, tmp_path):  # noqa: F811
    problems = []
    page.on("console", lambda m: problems.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: problems.append(str(e)))
    rows = [
        {
            "left": "yes" if i % 3 else "no",
            "age": i % 7,
            **{f"heat_back_{k}": (i * k) % 11 for k in range(1, 7)},
        }
        for i in range(90)
    ]
    pl.DataFrame(rows).write_csv(tmp_path / "wide.csv")
    p = lc.create(tmp_path / "projects" / "demo", task="classification")
    p.add(tmp_path / "wide.csv")
    p.roles("wide", left="target")
    p.split("wide", folds=3)
    page.goto(workbench)
    page.get_by_role("link", name="demo").first.click()
    page.get_by_role("navigation").get_by_role("link", name="Model").click()
    page.get_by_role("link", name="Build a neural network").click()
    page.get_by_role("link", name="Readings over time").click()
    readings, memory = block(page, "Readings over time 1"), block(page, "Memory 1")
    expect(readings).to_contain_text("the oldest first")
    expect(memory).to_contain_text("GRU, 64 units")
    expect(page.locator(".net-canvas")).to_contain_text("6 lines of 1")
    readings.click()
    expect(page.get_by_label("The latest reading is")).to_have_value("first")
    page.get_by_role("spinbutton", name="Longest series").fill("4")
    page.get_by_role("spinbutton", name="Longest series").press("Enter")
    expect(page.locator(".net-canvas")).to_contain_text("4 lines of 1")
    memory.click()
    expect(page.get_by_label("Share of looks to ignore")).to_be_hidden()  # only between several layers
    page.get_by_role("combobox", name="Kind of memory").select_option(label="LSTM")
    page.get_by_role("combobox", name="Reads", exact=True).select_option(label="Both ways")
    page.get_by_role("combobox", name="Gives on").select_option(label="What it knows at every line")
    expect(memory).to_contain_text("LSTM, 64 units")
    expect(page.get_by_text("Changed. Usual: GRU, the usual one")).to_be_visible()
    assert not problems


def test_a_network_is_exported_for_other_programs(builder, page, tmp_path):  # noqa: F811
    # Only the ready-made one that suits this table is marked, and it stands first.
    page.get_by_role("navigation").get_by_role("link", name="Model").click()
    page.goto(page.url.split("?")[0] + "?view=network")
    cards = page.locator(".cards > li", has_text="Recommended here")
    expect(cards).to_have_count(1)
    expect(cards.get_by_role("link", name="Eight at once")).to_be_visible()

    builder.save_network("small", builder.network("simple"))
    builder.train("custom_network", params={"network": "small", "max_epochs": 2})
    page.reload()
    page.get_by_role("navigation").get_by_role("link", name="Model").click()
    page.get_by_role("link", name="0001", exact=True).click()
    expect(page.get_by_role("heading", name="Model", level=1)).to_be_focused()
    page.get_by_role("button", name="More", exact=True).first.click()
    page.get_by_role("button", name="Export…").click()
    window = page.get_by_role("dialog")
    expect(window.get_by_label("It reproduces")).to_be_visible()
    for way, name in (("pytorch", "network.py"), ("onnx", "network.onnx")):
        window.get_by_label(re.compile("^As")).select_option(way)
        expect(window.get_by_label("It reproduces")).to_be_hidden()
        window.get_by_role("button", name="Export", exact=True).click()
        expect(window.get_by_text(f"run-0001-{way}")).to_be_visible()
        assert (builder.store.path / "exports" / f"run-0001-{way}" / name).is_file()


def test_the_run_shows_what_its_range_held(page, workbench, tmp_path):  # noqa: F811
    problems = []
    page.on("pageerror", lambda e: problems.append(str(e)))
    rows = [{"a": i % 50, "b": i % 7, "y": 3 * (i % 50) + (i * 37) % 11} for i in range(240)]
    pl.DataFrame(rows).write_csv(tmp_path / "t.csv")
    p = lc.create(tmp_path / "projects" / "demo", task="regression")
    p.add(tmp_path / "t.csv")
    p.roles("t", y="target")
    p.split("t", folds=3)
    graph = p.network("simple")
    graph["nodes"][-1]["settings"]["loss"] = "range"
    p.save_network("wide", graph)
    p.train("custom_network", params={"network": "wide", "max_epochs": 3})
    page.goto(workbench)
    page.get_by_role("link", name="demo").first.click()
    page.get_by_role("navigation").get_by_role("link", name="Model").click()
    page.get_by_role("link", name="0001", exact=True).click()
    expect(page.get_by_role("heading", name="Does the range hold what it should?")).to_be_visible()
    expect(
        page.get_by_text(re.compile("The range should hold 80% of the real values, and held"))
    ).to_be_visible()
    assert not problems


def test_where_pytorch_is_missing_it_is_said_before_the_start(builder, page):  # noqa: F811
    """On the forms that train a network without a drawing, too."""

    page.set_default_timeout(20_000)

    def without(route):
        said = route.fetch()
        info = said.json()
        info["networks"]["missing"] = info["prep"]["no_network"] = "This needs PyTorch. Run: install it"
        route.fulfill(response=said, json=info)

    page.route("**/api/app", without)
    page.goto(page.url.split("#")[0] + "#/demo/explore?table=people&q=unusual")
    page.reload()
    notice = page.locator(".notice", has_text="Run: install it")
    page.get_by_role("combobox", name="Method", exact=True).select_option("distance")
    expect(notice).to_be_hidden()
    page.get_by_role("combobox", name="Method", exact=True).select_option("autoencoder")
    expect(notice).to_be_visible()
    page.get_by_role("navigation").get_by_role("link", name="Model").click()
    page.get_by_text("Preparation", exact=True).click()
    expect(notice).to_be_hidden()
    page.get_by_label("Columns to add that sum up the row (autoencoder)").fill("2")
    expect(notice).to_be_visible()
