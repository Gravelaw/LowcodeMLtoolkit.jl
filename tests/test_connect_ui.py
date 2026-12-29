"""The database part of "Add data" in a real browser. A stand-in answers in place of a database."""

import re

import polars as pl
import pytest
from playwright.sync_api import expect
from standin import StandIn
from test_ui import page, workbench  # noqa: F401

import lowcodeml as lc


@pytest.fixture
def shop(tmp_path, monkeypatch):
    monkeypatch.setenv("ITHAX_ML_HOME", str(tmp_path / "home"))
    made = StandIn("a secret")
    yield made
    made.close()


@pytest.fixture
def opened(shop, page, workbench, tmp_path):  # noqa: F811
    """The dialog on a new project, at its part for databases."""
    lc.create(tmp_path / "projects" / "demo")
    page.goto(workbench)
    page.get_by_role("link", name="demo").first.click()
    page.get_by_role("button", name="Add data…").first.click()
    page.get_by_role("button", name="A database").click()
    return page


def field(page, label):  # noqa: F811
    return page.locator(f'dialog label.field:has(> span:text-is("{label}")) > :nth-child(2)').first


def connect(page, shop, password="a secret"):  # noqa: F811
    page.get_by_role("button", name="Paste a connection address").click()
    page.get_by_label("Connection address").fill(f"clickhouse://reader:{password}@127.0.0.1:{shop.port}/shop")
    expect(field(page, "Address")).to_have_value("127.0.0.1")
    page.get_by_text("Encryption: on").click()
    field(page, "Encryption").select_option("off")


def press(page, name):  # noqa: F811
    page.locator("dialog").get_by_role("button", name=name, exact=True).click()


def test_from_nothing_to_a_copied_table(shop, opened, tmp_path):
    page = opened  # noqa: F811
    connect(page, shop, "wrong")
    expect(field(page, "Name here")).to_have_value("shop")
    press(page, "Test")
    expect(page.get_by_text("shop refused the password")).to_be_visible()
    secret = page.get_by_label("Password", exact=True)
    expect(secret).to_be_focused()
    expect(secret).to_have_value("")
    secret.fill("a secret")
    press(page, "Test")
    expect(page.get_by_text("Nothing found that this account could change.")).to_be_visible()
    press(page, "Save connection")
    page.get_by_role("button", name=re.compile("orders One row per order")).click()
    expect(page.get_by_text("4 of 5 columns chosen")).to_be_visible()
    expect(page.get_by_label("email")).not_to_be_checked()
    expect(page.get_by_text("About 400 rows will be copied.")).to_be_visible()
    press(page, "Show 200 rows")
    expect(page.get_by_role("region", name="Rows of orders").get_by_role("row")).to_have_count(201)
    page.locator("dialog fieldset", has_text="Which rows?").locator("select").first.select_option("between")
    field(page, "From").fill("2024-02-01")
    press(page, "Add a condition")
    page.get_by_label("Column", exact=True).select_option("state")
    page.get_by_role("textbox", name="Value", exact=True).fill("paid")
    press(page, "Copy into project")
    expect(page.get_by_role("heading", name="orders", level=1)).to_be_visible()
    rows = lc.open(tmp_path / "projects" / "demo").query(
        "select min(id) a, count(*) n, min(state) s from orders"
    )
    assert rows.row(0) == (31, 123, "paid")
    assert "a secret" not in page.content()

    # The same rows once more, after something changed there and the password, too.
    shop.changed = lambda df: df.head(100)
    shop.password = "another"
    page.get_by_role("button", name=re.compile("Database")).click()
    page.get_by_role("button", name="Get the rows of now").click()
    field(page, "Password").fill("another")
    press(page, "Go on")
    expect(page.get_by_text(re.compile("Updated orders. 23 rows now"))).to_be_visible()


def test_with_the_keyboard_alone(shop, opened, tmp_path):
    """A connection that is there: from the menu to the table without a mouse and without typing."""
    page = opened  # noqa: F811
    connect(page, shop)
    press(page, "Save connection")
    expect(page.get_by_role("button", name=re.compile("orders One row"))).to_be_visible()
    page.keyboard.press("Escape")
    expect(page.locator("dialog")).to_have_count(0)

    def reach(name):
        for _ in range(60):
            if page.evaluate("document.activeElement.textContent").strip().startswith(name):
                return page.keyboard.press("Enter")
            page.keyboard.press("Tab")
        raise AssertionError(f"{name} was not reached with Tab")

    page.get_by_role("button", name="Add data…").first.focus()
    page.keyboard.press("Enter")
    reach("A database")
    expect(page.get_by_role("button", name=re.compile("^shop"))).to_be_visible()
    reach("shop")
    expect(page.get_by_role("button", name=re.compile("orders One row"))).to_be_visible()
    reach("orders")
    expect(page.get_by_text("About 400 rows will be copied.")).to_be_visible()
    reach("Copy into project")
    expect(page.get_by_role("heading", name="orders", level=1)).to_be_visible()


def test_a_slow_table_can_be_stopped(shop, opened):
    page = opened  # noqa: F811
    connect(page, shop)
    press(page, "Save connection")
    page.get_by_role("button", name=re.compile("slow Never ends")).click()
    press(page, "Show 200 rows")
    press(page, "Cancel")
    expect(page.get_by_text("Stopped.")).to_be_visible()
    assert any(q.startswith("kill") for q in shop.asked)


def test_an_account_that_can_do_everything_needs_a_second_yes(shop, opened):
    page = opened  # noqa: F811
    shop.readonly, shop.grants = "0", "GRANT ALL ON *.* TO reader WITH GRANT OPTION"
    connect(page, shop)
    press(page, "Save connection")
    expect(page.get_by_text("This account can do anything on the server.")).to_be_visible()
    press(page, "Use this account all the same")
    expect(page.get_by_role("button", name=re.compile("orders One row"))).to_be_visible()
    page.get_by_role("button", name="More", exact=True).click()
    press(page, "Remove connection…")
    press(page, "Remove connection")
    expect(page.get_by_text("New connection")).to_be_visible()


def test_a_folder_with_delta_tables_and_an_older_version(page, workbench, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setenv("ITHAX_ML_HOME", str(tmp_path / "home"))
    lake = tmp_path / "projects" / "my lake"
    lake.mkdir(parents=True)
    pl.DataFrame({"id": [1, 2], "city": ["Pune", "Bonn"]}).write_delta(lake / "trips")
    pl.DataFrame({"id": [3], "city": ["Oslo"]}).write_delta(lake / "trips", mode="append")
    lc.create(tmp_path / "projects" / "demo")
    page.goto(workbench)
    page.get_by_role("link", name="demo").first.click()
    page.get_by_role("button", name="Add data…").first.click()
    page.get_by_role("button", name="A database").click()
    kind = field(page, "Kind")
    kind.select_option("influxdb")
    expect(page.get_by_text("name of the database and a token.")).to_be_visible()
    expect(page.get_by_label("Token", exact=True)).to_be_visible()
    expect(field(page, "User")).to_be_hidden()
    expect(field(page, "Port")).to_have_value("8181")
    kind.select_option("oracle")
    expect(field(page, "Service name")).to_be_visible()
    expect(field(page, "Port")).to_have_value("2484")
    kind.select_option("delta")
    for label in ("Address", "Service name", "User"):
        expect(field(page, label)).to_be_hidden()
    expect(page.get_by_label("Password", exact=True)).to_be_hidden()
    expect(page.get_by_text("Where to keep the")).to_be_hidden()
    # Only folders that the app may read, and it says so at the field.
    field(page, "Folder").fill("/etc")
    press(page, "Test")
    expect(page.get_by_text("The app may only read these folders here")).to_be_visible()
    expect(field(page, "Folder")).to_be_focused()
    field(page, "Folder").fill(str(lake))
    expect(field(page, "Name here")).to_have_value("my lake")
    press(page, "Save connection")
    page.get_by_role("button", name=re.compile("^trips")).click()
    version = field(page, "Version")
    expect(version.locator("option")).to_have_count(3)
    expect(page.get_by_text("About 3 rows will be copied.")).to_be_visible()
    version.select_option("0")
    expect(page.get_by_text("About 2 rows will be copied.")).to_be_visible()
    page.locator("dialog").screenshot(path=str(tmp_path / "delta.png"))
    press(page, "Copy into project")
    expect(page.get_by_role("heading", name="trips", level=1)).to_be_visible()
    demo = lc.open(tmp_path / "projects" / "demo")
    assert demo.query("select count(*) n from trips").item() == 2
