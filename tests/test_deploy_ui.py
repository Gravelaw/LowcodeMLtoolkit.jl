"""The page Deploy with its three parts, in a real browser: late outcomes, alerts, and rows that do not fit."""

import json
import os
import re
from datetime import UTC, datetime, timedelta

import polars as pl
import pytest

import lowcodeml as lc
from lowcodeml import watch

pytest.importorskip("playwright")
from playwright.sync_api import expect
from test_ui import page, workbench  # noqa: F401
from test_watch import newcomers, use

TODAY = datetime.now(UTC)


def picture(page, name):  # noqa: F811
    if where := os.environ.get("LOWCODEML_PICTURES"):
        page.screenshot(path=f"{where}/{name}.png", full_page=True)


@pytest.fixture
def shop(tmp_path, workbench, csv, monkeypatch):  # noqa: F811
    """A model that was asked every day for ten days, more than a month ago. Nearly every "yes" came back, and nobody
    sends a "no"."""
    p = lc.create(tmp_path / "projects" / "shop", task="classification")
    p.add(csv)
    p.roles("people", left="target", id="id", branch="ignore", day="ignore")
    p.split("people")
    p.register(p.train("logistic"), "churn")
    p.register(p.train("lightgbm", params={"n_estimators": 20}), "churn")
    p.promote("churn", 1, by="Ada", reason="first", waive=True)
    for number in range(10):
        when = TODAY - timedelta(days=50 - number)
        monkeypatch.setattr(watch, "clock", lambda when=when: when.timestamp())
        frame = newcomers(1200, number, 10_000 * (number + 1))
        use(p, tmp_path, frame)
        frame.select("id", "left").filter(pl.col("left") == "yes").write_csv(tmp_path / "truth.csv")
        p.add_outcomes("churn@1", tmp_path / "truth.csv")
    monkeypatch.undo()
    return p


def test_silence_is_asked_for_once_and_then_there_is_a_verdict(page, workbench, shop, tmp_path):  # noqa: F811
    problems = []
    page.on("pageerror", lambda e: problems.append(str(e)))
    page.goto(workbench)
    page.goto(workbench.split("#")[0] + "#/shop/deploy?tab=watch")
    main = page.locator("#main")
    expect(main.locator(".state-line")).to_contain_text(
        "Up to date", timeout=60_000
    )  # the columns are judged without outcomes
    expect(main.get_by_text("No verdict yet: ")).to_be_visible()
    expect(main.get_by_text("Did it not happen for the others, or do you not know?")).to_be_visible()
    picture(page, "watch-question")
    main.get_by_role("button", name="It did not happen (no)").click()
    expect(main.get_by_text("Where outcomes are known")).to_be_visible(timeout=60_000)
    expect(main.get_by_text("Did it not happen for the others")).to_have_count(0)
    assert shop.store.manifest()["live"]["churn"]["silence"] == "no"
    picture(page, "watch-verdict")

    # It can be changed later, for all versions of the model.
    main.get_by_text(re.compile("^How do outcomes arrive\\? For all rows")).click()
    how = main.get_by_role("combobox", name="How do outcomes arrive?")
    how.select_option(label="Only for some rows, such as those that were checked")
    expect(main.get_by_label("After this many days")).to_be_hidden()
    main.get_by_role("button", name="Save").click()
    expect(main.get_by_text("The score holds only for these rows")).to_be_visible()
    assert shop.store.manifest()["live"]["churn"]["arrive"] == "some"
    assert not problems, problems


def test_the_record_ends_when_you_say_so_and_not_before_you_agree(page, workbench, shop):  # noqa: F811
    record = shop.store.path / "live" / "churn" / "0001"

    def days():
        return {p.name for p in record.iterdir() if p.name != "verdict.json"}

    before = days()
    page.goto(workbench)
    page.goto(workbench.split("#")[0] + "#/shop/deploy?tab=watch")
    main, window = page.locator("#main"), page.get_by_role("dialog")
    main.get_by_text("How long is it kept? Always").click(timeout=60_000)
    kept = main.locator("details", has_text="How long is it kept?")
    expect(kept.get_by_label("Days", exact=True)).to_be_hidden()
    kept.get_by_label("Keep the record").select_option(label="For some days")
    kept.get_by_label("Days", exact=True).fill("45")
    picture(page, "keep-form")
    kept.get_by_role("button", name="Save").click()
    expect(window.get_by_text("It cannot be brought back.")).to_be_visible()
    picture(page, "keep-sure")
    window.get_by_role("button", name="Cancel").click()
    assert days() == before
    assert "keep" not in shop.store.manifest().get("live", {}).get("churn", {})

    kept.get_by_role("button", name="Save").click()
    window.get_by_role("button", name="Delete older days").click()
    expect(main.get_by_text("How long is it kept? For 45 days")).to_be_visible(timeout=60_000)
    assert shop.store.manifest()["live"]["churn"]["keep"] == 45
    first = (TODAY - timedelta(days=46)).date().isoformat()
    left = [p.name for p in record.iterdir() if p.name.startswith("answers")]
    assert left and all(re.search(r"\d{4}-\d\d-\d\d", n)[0] >= first for n in left)


def test_an_alert_is_seen_without_opening_the_page(page, workbench, shop, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(watch, "clock", lambda: (TODAY - timedelta(days=1)).timestamp())
    use(shop, tmp_path, newcomers(1200, 77, 900_000).with_columns(pl.col("income") * 4))
    monkeypatch.undo()
    page.goto(workbench)
    card = page.locator("#main .cards li").filter(has=page.get_by_role("link", name="shop"))
    expect(card).to_contain_text("1 alert")
    page.get_by_role("link", name="shop", exact=True).first.click()
    menu = page.get_by_role("navigation", name="Pages")
    expect(menu.get_by_role("link", name="Deploy (1 alert)")).to_be_visible()
    menu.get_by_role("link", name="Deploy (1 alert)").click()
    page.get_by_role("link", name="Watch (1 alert)").click()
    expect(page.locator("#main .state-line b.bad")).to_have_text("Alert")
    expect(page.get_by_text("The newest rows clearly differ")).to_contain_text("income moved most")
    picture(page, "watch-alert")
    page.get_by_role("link", name="Versions").click()
    expect(page.get_by_role("button", name="Promote churn version 2")).to_be_visible()
    picture(page, "versions")


def test_rows_that_do_not_fit_stand_apart(page, workbench, shop, tmp_path):  # noqa: F811
    rows = newcomers(40, 5, 500_000).drop("left").with_columns(pl.col("income").cast(pl.String))
    rows[3, "income"] = "a lot"
    rows[4, "income"] = "7000"
    rows.write_csv(tmp_path / "new.csv")
    shop.add(tmp_path / "new.csv")
    page.goto(workbench)
    page.goto(workbench.split("#")[0] + "#/shop/deploy")
    page.get_by_role("combobox", name="Rows").select_option("new")
    page.get_by_text("Layout and file name").click()
    page.get_by_label("Leave out rows with a value that does not fit").check()
    page.get_by_role("button", name="Predict", exact=True).click()
    says = page.locator("#main .says").last
    expect(says.get_by_text("1 row could not be scored")).to_be_visible(timeout=60_000)
    expect(says.get_by_text("income: 1 value is far outside the training rows (7000")).to_be_visible()
    with page.expect_download() as got:
        says.get_by_role("button", name="Download the rows left out").click()
    refused = pl.read_csv(got.value.path())
    assert refused["row"].to_list() == [4]
    page.get_by_text("For programmers").click()
    picture(page, "use")
    with page.expect_download() as got:
        page.get_by_role("button", name="Save the description of the service (OpenAPI)").click()
    about = json.loads(got.value.path().read_text())
    assert about["components"]["schemas"]["Row"]["properties"]["income"]["type"] == "number"


def test_a_model_comes_from_a_file_and_goes_out_of_use(page, workbench, split, tmp_path):  # noqa: F811
    problems = []
    page.on("pageerror", lambda e: problems.append(str(e)))
    run = split.train("lightgbm", params={"n_estimators": 20})
    split.register(run, "churn", meant_for="calls", not_meant_for="prices", contact="Ada")
    split.package("churn@1", tmp_path / "churn.lcml")
    there = lc.create(tmp_path / "projects" / "shop", task="classification")
    page.goto(workbench)
    page.goto(workbench.split("#")[0] + "#/shop/deploy?tab=versions")
    page.get_by_role("button", name="Add a model file…").click()
    box = page.get_by_role("dialog")
    box.get_by_label("Model file (.lcml)").set_input_files(tmp_path / "churn.lcml")
    picture(page, "add-model")
    box.get_by_role("button", name="Add", exact=True).click()
    table = page.locator("#main").get_by_role("region", name="Table")
    expect(table).to_contain_text("from churn.lcml", timeout=60_000)

    # What only the other project knows is said, and somebody has to agree.
    page.get_by_role("button", name="Promote churn version 1").click()
    expect(box).to_contain_text("Not known: this model was trained in another project.")
    picture(page, "not-known")
    box.get_by_label("Your name").fill("Ada")
    box.get_by_label("Reason").fill("tested there")
    box.get_by_label("Promote although 4 checks are not known here").check()
    box.get_by_role("button", name="Promote", exact=True).click()
    expect(table).to_contain_text("1, in production")

    page.get_by_role("button", name="More for churn version 1").click()
    picture(page, "version-menu")
    page.get_by_role("button", name="Take out of use…").click()
    expect(box).to_contain_text("a copied file cannot know")
    box.get_by_label("Reason").fill("It says yes to everybody")
    picture(page, "take-out")
    box.get_by_role("button", name="Take out of use").click()
    expect(page.get_by_text("Version 1 was taken out of use on")).to_contain_text(
        "Nothing is in production since."
    )
    assert there.models()[0]["production"] is None
    picture(page, "taken-out")
    page.get_by_role("link", name="Use", exact=True).click()  # nothing to use, and no error
    expect(page.get_by_text("No model to use yet")).to_be_visible()
    page.get_by_role("link", name="Versions").click()
    page.get_by_role("button", name="Put churn version 1 back into use").click()
    expect(box).to_contain_text("It says yes to everybody")
    box.get_by_label("Reason").fill("It was the data")
    box.get_by_role("button", name="Put back").click()
    expect(table).to_contain_text("1, in production")
    assert not problems, problems


def test_what_keeps_a_model_running_is_written_for_each_system(page, workbench, shop):  # noqa: F811
    problems = []
    page.on("pageerror", lambda e: problems.append(str(e)))
    page.goto(workbench)
    page.goto(workbench.split("#")[0] + "#/shop/deploy")
    page.get_by_text("For programmers").click()
    page.get_by_role("combobox", name="Where to run it").select_option(label="Always, on this computer")
    page.get_by_role("combobox", name="System").select_option(label="Linux (systemd)")
    file = page.locator("#main pre").filter(has_text="[Service]")
    expect(file).to_contain_text("WantedBy=multi-user.target")
    expect(page.locator("#main pre").filter(has_text="enable --now")).to_be_visible()
    picture(page, "always")
    page.get_by_role("combobox", name="What").select_option(label="The stream")
    expect(file).to_contain_text("events-*.jsonl")
    page.get_by_role("combobox", name="System").select_option(label="Windows, as a scheduled task")
    page.get_by_label("User it runs as").fill("dana")
    page.get_by_label("Start it with the computer").uncheck()
    expect(page.locator("#main pre").filter(has_text='/RU "dana" /RP *')).to_be_visible()
    expect(page.locator("#main pre").filter(has_text="<BootTrigger>")).to_have_count(0)
    with page.expect_download() as got:
        page.get_by_role("button", name="Save the file").click()
    assert got.value.suggested_filename == "ithax-ml-churn-stream.xml"
    page.get_by_role("combobox", name="Where to run it").select_option(label="On a schedule")
    expect(page.get_by_role("button", name="Save the file")).to_be_hidden()
    expect(page.get_by_text("Scores a file once per key")).to_be_visible()
    assert not problems, problems


def test_a_live_model_learns_from_the_collected_outcomes(page, workbench, shop, tmp_path):  # noqa: F811
    asked = [newcomers(1200, number, 10_000 * (number + 1)) for number in range(10)]
    pl.concat(asked).drop("left").write_csv(tmp_path / "asked.csv")
    shop.add(tmp_path / "asked.csv")
    page.goto(workbench)
    page.goto(workbench.split("#")[0] + "#/shop/deploy?tab=watch")
    main = page.locator("#main")
    main.get_by_text(re.compile("^Train again with .* collected outcomes")).click()
    picture(page, "train-again")
    main.get_by_role("button", name="Train again").click()
    expect(main.get_by_text(re.compile("^churn@3 learned from"))).to_be_visible(timeout=60_000)
    expect(main.get_by_text(re.compile("^Every known outcome is yes, and for "))).to_be_visible()
    picture(page, "trained-again")
    main.get_by_role("link", name="Compare it with the live version").click()
    expect(main.get_by_role("button", name="Compare churn version 3 with the live version")).to_be_visible()
