"""Tables under each other whose columns have other names, or hold numbers in one table and text in another (IM-19)."""

import random

import duckdb
import polars as pl
import pytest
from playwright.sync_api import expect
from test_ui import page, workbench  # noqa: F401

import lowcodeml as lc
from lowcodeml import combine
from lowcodeml import portable as core
from lowcodeml.cli import main
from lowcodeml.portable import PipelineError

SAID = {"rename": {"feb": {"Quantity": "Qty"}}, "read": {"amount": "number"}}


@pytest.fixture
def months(tmp_path):
    p = lc.create(tmp_path / "projects" / "shop")
    (tmp_path / "jan.csv").write_text("day,Qty,amount\n1,3,1.5\n2,4,2\n")
    (tmp_path / "feb.csv").write_text('day,Quantity,amount\n1,5,"3,5"\n2,6,unknown\n')
    for name in ("jan", "feb"):
        p.add(tmp_path / f"{name}.csv")
    return p


def test_one_column_of_numbers_with_one_blank_that_is_counted(months):
    asked = months.stack(["jan", "feb"])
    assert "Only in feb: Quantity. Only in jan: Qty. Are they the same?" in asked["warnings"]
    assert asked["mixed"][0]["column"] == "amount"
    assert "1 of its 2 texts is no number." in asked["mixed"][0]["said"]

    found = months.stack(["jan", "feb"], **SAID)
    assert not found["perhaps"] and not found["mixed"] and not found["partly"]
    assert found["warnings"] == ["1 value of amount in feb is no number and becomes a blank: unknown."]
    made = months.stack(["jan", "feb"], save="year", **SAID)
    year = months.frame("year")
    assert year.columns == ["__row", "day", "Qty", "amount", "from_table"]
    assert year["Qty"].to_list() == [3, 4, 5, 6] and year["amount"].to_list() == [1.5, 2.0, 3.5, None]
    assert made["options"]["combine"]["read"] == {"amount": {"feb": "amount_comma"}}
    sample = months.stack(["jan", "feb"], sample={"column": "Qty", "values": [5]}, **SAID)["preview"]
    assert [r["amount"] for r in sample["rows"]] == [3.5]
    # The way of a column still leads to both files.
    assert made["source"]["made"]["Qty"]["from"] == [["jan", "Qty"], ["feb", "Quantity"]]


def test_text_stays_text_when_somebody_says_so(months):
    found = months.stack(["jan", "feb"], read={"amount": "text"}, save="year")
    assert found["types"]["amount"] in ("category", "text")
    assert months.frame("year")["amount"].to_list()[2:] == ["3,5", "unknown"]
    assert "amount" not in " ".join(months.stack(["jan", "feb"], read={"amount": "text"})["warnings"])


def test_a_combination_without_such_choices_is_the_same_as_before(months):
    made = months.stack(["jan", "feb"], save="year")
    assert not {"rename", "read"} & made["options"]["combine"].keys()
    assert made["options"]["sql"].endswith('FROM "feb"')


def test_choices_that_do_not_fit(months):
    for wrong, words in (
        ({"rename": {"mar": {"a": "b"}}}, "not one of these tables"),
        ({"rename": {"feb": {"Qty": "x"}}}, "feb has no column named 'Qty'"),
        ({"rename": {"feb": {"Quantity": "day"}}}, "two columns named 'day'"),
        ({"read": {"gone": "number"}}, "No table has a column"),
        ({"read": {"amount": "date"}}, "must be number or text"),
    ):
        with pytest.raises(PipelineError, match=words):
            months.stack(["jan", "feb"], **wrong)
    with pytest.raises(PipelineError, match="under each other"):
        months.combine("jan", "feb", read={"amount": "number"})


@pytest.mark.parametrize("way", combine._WRITTEN)
def test_sql_reads_numbers_as_the_types_do(way):
    dice = random.Random(0)
    texts = [
        "1.5",
        "3,5",
        "1.200,50",
        "$1,200.50",
        "(5)",
        "12 %",
        "1,200",
        "12,34,567",
        "1e3",
        "+4",
        ".5",
        "5.",
    ]
    texts += ["€ 12,5", "1\u00a0200,5", "--4", "nan", "inf", "1_0", "0x10", " 7 "]
    texts += [
        "".join(dice.choice("0123456789.,-$ e") for _ in range(dice.randint(1, 7))) for _ in range(5_000)
    ]
    frame = pl.DataFrame({"x": texts})
    typed = frame.lazy().select(core.cast_expr("x", way, pl.String())).collect()["x"].to_list()
    with duckdb.connect() as connection:
        rows = connection.execute(f"SELECT {combine._number('x', way)} FROM frame").fetchall()
    assert [x for (x,) in rows] == typed


def test_the_command_line(months, capsys):
    lab = ["combine", "-p", str(months.store.path), "jan", "feb"]
    main([*lab, "--stack"])
    assert "Are they the same?" in capsys.readouterr().out
    main([*lab, "--stack", "--rename", "feb.Quantity=Qty", "--read", "amount=number", "--save", "year"])
    assert months.frame("year")["Qty"].to_list() == [3, 4, 5, 6]


def test_two_clicks_on_the_page(page, workbench, months):  # noqa: F811
    page.goto(workbench)
    page.goto(f"{workbench.split('#')[0]}#/shop/data?view=combine&how=rows&under=jan,feb")
    shown = page.locator("main")
    page.get_by_role("button", name="Yes, call it Qty").click()
    page.get_by_role("button", name="Read as numbers").click()
    expect(shown).to_contain_text("1 value of amount in feb is no number and becomes a blank: unknown.")
    expect(shown).to_contain_text("The result has 4 rows and 4 columns.")
    page.get_by_text("2 choices about columns").click()
    page.get_by_role("button", name="Undo: Quantity of feb is Qty").click()
    page.get_by_text("Columns that are not in every table").click()
    page.get_by_label("Quantity is the same as").select_option("Qty")
    expect(shown).to_contain_text("The result has 4 rows and 4 columns.")
    page.get_by_role("button", name="Save as a new table").click()
    expect(page.get_by_role("heading", name="jan_all")).to_be_visible()
    assert months.frame("jan_all")["Qty"].to_list() == [3, 4, 5, 6]
