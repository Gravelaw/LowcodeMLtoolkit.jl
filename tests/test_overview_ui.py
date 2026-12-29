"""The first view of Explore in a browser: what stands out, where it leads, and what is kept."""

import re

import polars as pl
import pytest
from test_overview import customers

import lowcodeml as lc

pytest.importorskip("playwright")
from playwright.sync_api import expect
from test_ui import page, workbench  # noqa: F401


def opened(page, workbench, tmp_path, task="analysis", **roles):  # noqa: F811
    p = lc.create(tmp_path / "projects" / "shop", task=task)
    customers().write_parquet(tmp_path / "customers.parquet")
    p.add(tmp_path / "customers.parquet")
    if roles:
        p.roles("customers", **roles)
    page.goto(workbench)
    page.get_by_role("link", name="shop").first.click()
    page.get_by_role("navigation", name="Pages").get_by_role("link", name="Explore").click()
    return p, page.locator(".finding")


def test_what_stands_out_and_where_it_leads(page, workbench, tmp_path):  # noqa: F811
    page.set_viewport_size({"width": 1360, "height": 860})
    p, cards = opened(page, workbench, tmp_path)
    expect(cards.first).to_be_visible()
    first = cards.first.bounding_box()
    assert first["y"] + first["height"] < 844  # seen without scrolling
    questions = page.get_by_role("navigation", name="Ask a question").locator("li")
    expect(questions).to_have_count(25)
    # The search above them finds the others without scrolling.
    assert all(questions.nth(i).bounding_box()["y"] < 840 for i in range(16))

    page.get_by_label("What do you want to understand?").select_option("churned")
    link = cards.filter(has_text="with contract monthly")
    expect(link).to_contain_text("Clear.")
    expect(page.get_by_role("status").filter(has_text="Overview ready")).to_be_attached()
    expect(page.get_by_role("region", name="Columns of customers")).to_contain_text("clear, 0.4")
    link.get_by_role("link", name="See the chart").click()
    expect(page.locator(".says .lead").first).to_be_visible()
    expect(page.get_by_label("Across")).to_have_value("contract")
    expect(page.get_by_label("Colour")).to_have_value("churned")

    # The test knows where its question came from.
    page.go_back()
    link.get_by_role("button", name="More").click()
    page.get_by_role("link", name="Test whether it is real").click()
    page.get_by_role("button", name="Test", exact=True).click()
    expect(page.get_by_text("The p-value does not confirm it").first).to_be_visible()
    page.get_by_role("link", name="Overview of customers").click()
    expect(cards.first).to_be_visible()
    assert len(list((p.store.path / "overviews").glob("*.json"))) == 2


def test_a_question_is_found_by_the_name_of_its_test(page, workbench, tmp_path):  # noqa: F811
    opened(page, workbench, tmp_path)
    asked = page.get_by_role("navigation", name="Ask a question")
    search, found, says = asked.get_by_role("searchbox"), asked.locator("li"), asked.get_by_role("status")
    for typed, first, count in (
        ("t-test", "Is a difference real?", 1),  # not "Fisher's exact test"
        ("t tests", "Is a difference real?", 1),
        ("Student's t-test", "Is a difference real?", 1),
        ("Chi squared", "Do two things go together?", 1),
        ("chi2", "Do two things go together?", 1),
        ("table one", "How do the groups compare at a glance?", 1),
        ("missing data", "Where are the blanks?", 1),
        ("averages", "How do the groups compare at a glance?", 4),  # three questions and a chart
        ("kaplan", "How long until it happens?", 2),
        ("trend", "Is there a trend or a season?", None),
        ("violin", "Violin plot", 1),
        ("choropleth", "Choropleth map", 1),
        ("sample size", "How many rows do I need?", 1),
        ("A/B test", "Which version is better?", 1),
        ("dunnett", "Is a difference real?", 1),
        ("kappa", "Do raters or instruments agree?", 1),
        ("mann-kendall", "Does it rise or fall over time?", 1),
        ("pie graphs", "Pie chart", 1),
    ):
        search.fill(typed)
        expect(says).to_contain_text("found.")  # the kinds of chart are there as well
        expect(found.first).to_contain_text(first)
        if count:
            expect(found).to_have_count(count)
    search.fill("zzz")
    expect(asked).to_contain_text("No question goes by these words.")
    search.fill("radar")
    expect(asked).to_contain_text("Instead: Group clustermap.")

    # The keys: down into the list, back up, out of the search, and Enter for the first one.
    search.fill("kaplan")
    expect(says).to_contain_text("2")
    search.press("ArrowDown")
    expect(found.first.get_by_role("link")).to_be_focused()
    page.keyboard.press("ArrowUp")
    expect(search).to_be_focused()
    page.keyboard.press("Escape")
    expect(found).to_have_count(25)
    search.fill("t-test")
    expect(found).to_have_count(1)
    search.press("Enter")
    expect(page.get_by_role("button", name="Test", exact=True)).to_be_visible()


def test_set_aside_add_to_the_report_and_update(page, workbench, tmp_path):  # noqa: F811
    p, cards = opened(page, workbench, tmp_path)
    blanks = cards.filter(has_text="note is blank")
    expect(blanks).to_be_visible()
    blanks.get_by_role("button", name=re.compile("Add to report")).click()
    expect(page.get_by_text("Added to the report.")).to_be_visible()
    blanks.get_by_role("button", name="More").click()
    page.get_by_role("button", name="Set aside").click()
    expect(blanks).to_have_count(0)
    page.get_by_role("button", name="Undo").click()
    expect(blanks).to_be_visible()

    expect(page.get_by_label("Find column")).to_have_count(0)  # nine columns are read at a glance

    # After a change the old overview stays until somebody wants a new one.
    p.steps("customers", [{"op": "filter", "formula": "fee < 1000"}])
    page.reload()
    expect(page.get_by_text("changed after this overview was made")).to_be_visible()
    page.get_by_role("button", name="Update", exact=True).click()
    expect(page.get_by_text("changed after this overview was made")).to_have_count(0)
    expect(page.get_by_role("region", name="Columns of customers")).to_be_visible()


def test_many_columns_can_be_searched(page, workbench, tmp_path):  # noqa: F811
    p = lc.create(tmp_path / "projects" / "shop", task="analysis")
    more = [pl.col("code").alias(f"copy{i}") for i in range(4)]
    customers().with_columns(more).write_parquet(tmp_path / "customers.parquet")
    p.add(tmp_path / "customers.parquet")
    page.goto(workbench)
    page.get_by_role("link", name="shop").first.click()
    page.get_by_role("navigation", name="Pages").get_by_role("link", name="Explore").click()
    # The Data page has a box of the same name, which is still there for a moment.
    expect(page.get_by_role("heading", name="Explore", level=1)).to_be_visible()
    page.get_by_label("Find column").fill("copy")
    expect(page.get_by_text("4 columns left")).to_be_visible()


def test_before_test_rows_are_set_aside(page, workbench, tmp_path):  # noqa: F811
    _, cards = opened(page, workbench, tmp_path, "classification", churned="target")
    expect(cards.first).to_be_visible()
    expect(page.get_by_text("then see what goes with churned")).to_be_visible()
    options = page.get_by_label("What do you want to understand?").locator("option").all_text_contents()
    assert options[0] == "Nothing in particular" and "churned" not in options


def test_on_a_phone(page, workbench, tmp_path):  # noqa: F811
    page.set_viewport_size({"width": 390, "height": 844})
    _, cards = opened(page, workbench, tmp_path)
    expect(cards.first).to_be_visible()
    first = cards.first.bounding_box()
    assert first["y"] + first["height"] < 844  # seen without scrolling
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.get_by_text("Ask a question").click()
    expect(page.get_by_role("link", name="Is a difference real?")).to_be_visible()


def test_a_large_table_answers_from_some_rows_first(page, workbench, tmp_path):  # noqa: F811
    """The first findings come from 20,000 rows. The exact ones take their places, and what is new waits for a click."""
    p = lc.create(tmp_path / "projects" / "large", task="analysis")
    pl.concat([customers()] * 10).with_columns(
        customer_id=pl.int_range(0, 40_000), fee=pl.col("fee") + pl.int_range(0, 40_000) / 1e6
    ).write_parquet(tmp_path / "customers.parquet")
    p.add(tmp_path / "customers.parquet")
    release = []
    # The job is held back until the first look has been read.
    page.route(
        "**/jobs",
        lambda route: release.append(route) if route.request.method == "POST" else route.continue_(),
    )
    page.goto(workbench)
    page.get_by_role("link", name="large").first.click()
    page.get_by_role("navigation", name="Pages").get_by_role("link", name="Explore").click()
    page.get_by_label("What do you want to understand?").select_option("churned")
    first = page.locator(".finding")
    expect(first.first).to_be_visible()
    expect(page.get_by_text("From 20,000 of 40,000 rows. The exact numbers follow.")).to_be_visible()
    expect(first.first).to_contain_text("from a sample")
    order = first.locator("h3").all_inner_texts()
    first.first.get_by_role("link").first.focus()
    for route in release:
        route.continue_()
    page.unroute("**/jobs")
    final = page.get_by_role("button", name="Show the final order")
    expect(final).to_be_visible()
    expect(page.get_by_text("Now from all rows, with")).to_be_visible()
    assert len(first.all()) <= len(order)
    assert page.evaluate("document.activeElement.closest('.finding') !== null")  # the keyboard stays
    final.click()
    expect(page.locator(".finding").filter(has_text="blank in")).to_be_visible()
    expect(final).to_have_count(0)


def test_a_question_stands_over_the_findings(page, workbench, tmp_path):  # noqa: F811
    p = lc.create(tmp_path / "projects" / "shop", task="analysis")
    several = customers().with_columns(customer_id=pl.int_range(0, 4000) % 800)
    several.write_parquet(tmp_path / "customers.parquet")
    p.add(tmp_path / "customers.parquet")
    page.goto(workbench)
    page.get_by_role("link", name="shop").first.click()
    page.get_by_role("navigation", name="Pages").get_by_role("link", name="Explore").click()
    question = page.get_by_role("group", name="A question")
    expect(question).to_contain_text("belong together?")
    question.get_by_role("button", name="Yes, keep them together").click()
    expect(question).to_have_count(0)
    expect(page.locator(".finding").first).to_be_visible()
    assert p.store.table_entry("customers")["roles"]["customer_id"] == "group"


def test_beside_another_table(page, workbench, tmp_path):  # noqa: F811
    p, cards = opened(page, workbench, tmp_path)
    expect(cards.first).to_be_visible()
    old = customers()
    new = old.filter(pl.col("customer_id") > 50).with_columns(
        fee=pl.when(pl.col("customer_id") < 90).then(pl.col("fee") + 1).otherwise("fee")
    )
    new.write_parquet(tmp_path / "later.parquet")
    p.add(tmp_path / "later.parquet", "later")
    page.reload()
    page.get_by_label("Compare with").select_option("later")
    expect(page.get_by_role("heading", name="Compared with later")).to_be_visible()
    expect(page.get_by_text("Rows by customer_id: 51 new, 0 gone, 39 changed").first).to_be_visible()
    page.get_by_text("Changed rows (39)").click()
    page.get_by_role("button", name="Keep these rows as a table: Changed rows").click()
    page.get_by_role("dialog").get_by_label("Table name").fill("moved")
    page.get_by_role("dialog").get_by_role("button", name="Keep", exact=True).click()
    expect(page.get_by_text("Table moved has 39 rows.")).to_be_visible()
    page.get_by_role("button", name="Stop comparing").click()
    expect(page.get_by_role("heading", name="Compared with later")).to_have_count(0)


def test_only_some_rows_and_what_could_be_predicted(page, workbench, tmp_path):  # noqa: F811
    _, cards = opened(page, workbench, tmp_path)
    expect(page.get_by_role("heading", name="What could you predict?")).to_be_visible()
    box = page.get_by_label("Only rows where")
    box.fill('region == "N"')
    box.press("Enter")
    expect(cards.filter(has_text='where region == "N"').first).to_be_visible()
    page.get_by_role("link", name="See what goes with churned").click()
    expect(page.get_by_label("What do you want to understand?")).to_have_value("churned")


def test_what_stands_out_for_a_number(page, workbench, tmp_path):  # noqa: F811
    from test_standout import sales

    p = lc.create(tmp_path / "projects" / "shop", task="analysis")
    sales().write_parquet(tmp_path / "sales.parquet")
    p.add(tmp_path / "sales.parquet")
    page.goto(workbench)
    page.get_by_role("link", name="shop").first.click()
    page.get_by_role("navigation", name="Pages").get_by_role("link", name="Explore").click()
    page.get_by_role("link", name="What stands out for this number?").click()
    lead = page.locator(".says .lead").first
    expect(lead).to_contain_text("Where region is West, the total of sales fell by")
    page.get_by_role("combobox", name="Number", exact=True).select_option("")
    page.get_by_role("button", name="Show", exact=True).click()
    expect(lead).to_contain_text("the number of rows fell by")


def test_a_column_and_a_pair_below_their_chart(page, workbench, tmp_path):  # noqa: F811
    opened(page, workbench, tmp_path)
    page.get_by_role("region", name="Columns of customers").get_by_role("link", name="contract").click()
    about = page.locator("section").filter(has=page.get_by_role("heading", name="About contract"))
    expect(about).to_contain_text("Goes with")
    about.get_by_role("link", name="churned").click()
    pair = page.locator("section").filter(has=page.get_by_role("heading", name="go together?"))
    expect(pair).to_contain_text("Clear.")
    page.get_by_label("Colour").select_option("region")
    expect(page.locator("section").filter(has_text="May be chance.")).to_be_visible()


def test_the_record_of_tests(page, workbench, tmp_path):  # noqa: F811
    p, _ = opened(page, workbench, tmp_path)
    p.compare_groups("customers", "fee", "region", method="rank", groups=["N", "S"], family="fees")
    p.relate("customers", "contract", "churned", where="fee > 20", family="fees")
    p.regression("customers", "fee", ["contract", "region"], references={"region": "S"})
    page.goto(page.url.split("?")[0] + "?table=customers&q=groups")
    page.get_by_text("3 tests run in this project").click()
    fees = page.get_by_role("group", name="fees")
    fees.get_by_label("This list is closed").check()
    expect(fees.get_by_label("Adjusted by").locator("option")).to_have_count(2)
    fees.get_by_label("Adjusted by").select_option("fdr")
    expect(fees.get_by_text("needs a closed list")).to_have_count(0)
    for number, lead in ((1, "is larger than one from"), (2, "The association is"), (3, "Compared with")):
        if number > 1:  # the answer opened on a page of its own, with the record folded
            page.get_by_text("3 tests run in this project").click()
        page.get_by_role("button", name=f"Do test {number} again").click()
        expect(page.locator(".lead").first).to_contain_text(lead)
        expect(page.get_by_text(f"Test {number} asked the same and gave the same numbers.")).to_be_visible()
    settings = [e["asked"]["settings"] for e in p.test_log()]
    assert settings[:3] == settings[3:]
    assert {q["adjustment"] for q in p.test_questions()} == {"fdr"}
    # A closed list takes no new test, and the form says so.
    page.goto(page.url.split("?")[0] + "?table=customers&q=groups")
    # The page of the last answer has the same words, until the new question is there.
    expect(page.locator(".lead")).to_have_count(0)
    page.locator(".panel").first.get_by_text("Options", exact=True).click()
    page.get_by_role("combobox", name="Belongs to question").fill("fees")
    page.get_by_role("button", name="Test", exact=True).click()
    expect(page.get_by_text("The list of tests of the question 'fees' is closed")).to_be_visible()


def test_what_goes_with_the_blanks(page, workbench, tmp_path):  # noqa: F811
    from test_blanks import visits

    p = lc.create(tmp_path / "projects" / "study", task="analysis")
    visits(40).write_parquet(tmp_path / "labs.parquet")
    p.add(tmp_path / "labs.parquet")
    page.goto(workbench)
    page.get_by_role("link", name="study").first.click()
    page.get_by_role("navigation", name="Pages").get_by_role("link", name="Explore").click()
    page.get_by_role("link", name="Where are the blanks?").click()
    clues = page.get_by_role("region", name="What the blanks go with")
    expect(clues.get_by_role("listitem")).to_have_count(2)
    expect(clues).to_contain_text("only filled where visit is 1, 2 or 3.")
    expect(clues).to_contain_text("only filled where visit is 1 or 5.")


def test_one_question_before_a_table_with_test_rows_is_explored(page, workbench, tmp_path):  # noqa: F811
    """The same answer counts for every part of Explore."""
    p = lc.create(tmp_path / "projects" / "shop", task="classification")
    customers().write_parquet(tmp_path / "customers.parquet")
    p.add(tmp_path / "customers.parquet")
    p.roles("customers", churned="target")
    p.save_query("SELECT fee * 2 AS twice, churned AS gone FROM customers", "asked")
    p.split("customers")
    page.goto(workbench)
    page.get_by_role("link", name="shop").first.click()
    page.get_by_role("navigation", name="Pages").get_by_role("link", name="Explore").click()
    expect(page.locator(".finding").first).to_be_visible()
    page.goto(page.url.split("?")[0] + "?table=asked&q=chart&across=twice")
    question = page.get_by_role("dialog", name="May asked be explored with test rows of customers?")
    expect(question).to_have_count(1)
    question.get_by_role("button", name="Not now").click()
    expect(page.get_by_text("asked can show test rows of customers").first).to_be_visible()
    # A "not now" holds for the whole visit: another chart only gives the reason.
    page.evaluate("location.hash = location.hash.replace('across=twice', 'across=gone')")
    expect(page.get_by_label("Across")).to_have_value("gone")
    expect(page.get_by_text("asked can show test rows of customers").first).to_be_visible()
    expect(question).to_have_count(0)
    page.reload()
    question.get_by_role("button", name="Yes, explore it").click()
    expect(page.locator("svg.chart, .chart svg").first).to_be_visible()
    expect(page.get_by_text("Test rows that are locked in customers can be among them").first).to_be_visible()
    from lowcodeml import data

    assert not data.unsure(p.store, "asked")


def test_the_overview_next_month(page, workbench, tmp_path):  # noqa: F811
    p, cards = opened(page, workbench, tmp_path)
    expect(cards.first).to_be_visible()
    since = page.get_by_role("region", name="Since the last overview")
    expect(since).to_have_count(0)
    customers(seed=2).with_columns(region=pl.lit("N")).write_parquet(tmp_path / "customers.parquet")
    p.add(tmp_path / "customers.parquet")
    page.reload()
    page.get_by_role("button", name="Update").click()
    expect(since).to_contain_text("customers has 4,000 rows, 4,000 at the last overview.")
    expect(since.get_by_text("The same within chance (")).to_be_visible()
    page.set_viewport_size({"width": 360, "height": 740})
    assert page.evaluate("document.documentElement.scrollWidth - innerWidth") <= 0
    since.get_by_role("button", name="Add what is different to the report").click()
    expect(page.get_by_text("Added to the report.")).to_be_visible()
    if where := __import__("os").environ.get("LOWCODEML_PICTURES"):
        since.scroll_into_view_if_needed()
        page.screenshot(path=f"{where}/overview-since-narrow.png")
        page.set_viewport_size({"width": 1360, "height": 900})
        since.scroll_into_view_if_needed()
        page.screenshot(path=f"{where}/overview-since.png")
