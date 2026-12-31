"""Rows without a match, and their partners under nearly the same name (IM-17, IM-20)."""

import random

import polars as pl
import pytest
from playwright.sync_api import expect
from test_ui import page, workbench  # noqa: F401

import lowcodeml as lc
from lowcodeml import alone, similar
from lowcodeml.cli import main
from lowcodeml.portable import PipelineError
from lowcodeml.project import ACTOR

NAMES = ["Acme Ltd."] * 5 + ["Trondhiem AS"] * 5 + ["Berg"] * 10 + ["Zugspitze"] * 9 + [None]
PAIRS = {"Acme Ltd.": "Acme Ltd", "Trondhiem AS": "Trondheim AS"}


@pytest.fixture
def shop(tmp_path):
    """30 sales, of which 10 match the list of customers."""
    p = lc.create(tmp_path / "projects" / "shop", task="classification")
    there = ["Acme Ltd", "Trondheim AS", "Berg", "Nobody GmbH"]
    pl.DataFrame({"sale": range(30), "customer": NAMES, "paid": [0, 1] * 15}).write_csv(
        tmp_path / "sales.csv"
    )
    pl.DataFrame({"customer": there, "city": ["a", "b", "c", "d"]}).write_csv(tmp_path / "customers.csv")
    for name in ("sales", "customers"):
        p.add(tmp_path / f"{name}.csv")
    return p


def test_ten_rows_match_before_and_twenty_after_two_pairs(shop):
    assert shop.combine("sales", "customers", on="customer")["left"]["matched"] == 10
    found = shop.suggest_names("sales", "customers", on="customer")
    assert {p["value"]: p["to"] for p in found["pairs"]} == PAIRS
    assert [w["value"] for w in found["without"]] == ["Zugspitze"]
    assert found["choices"][0] == "Acme Ltd"  # those without a partner come first

    after = shop.combine("sales", "customers", on="customer", same=PAIRS)
    assert after["left"]["matched"] == 20 and after["right"]["alone"] == 1
    saved = shop.combine("sales", "customers", on="customer", same=PAIRS, save="both")
    rows = shop.frame("both")
    assert rows["customer"].to_list() == NAMES  # the names stay as they are
    assert rows["city"].to_list() == ["a"] * 5 + ["b"] * 5 + ["c"] * 10 + [None] * 10
    assert saved["options"]["combine"]["same"] == {"customer": PAIRS}
    assert shop.combine("sales", "customers", like="both")["left"]["matched"] == 20


def test_names_with_quotes_capitals_and_several_columns(shop, tmp_path):
    pl.DataFrame({"who": ["O'Neil", "BERG"], "town": ["x", "x"]}).write_csv(tmp_path / "a.csv")
    pl.DataFrame({"who": ["O'Neill", "berg"], "town": ["x", "x"], "n": [1, 2]}).write_csv(tmp_path / "b.csv")
    shop.add(tmp_path / "a.csv")
    shop.add(tmp_path / "b.csv")
    both = {"on": ["who", "town"], "loose": True}
    with pytest.raises(PipelineError, match="which column"):
        shop.combine("a", "b", same={"O'Neil": "O'Neill"}, **both)
    found = shop.suggest_names("a", "b", column="who", **both)
    assert [p["to"] for p in found["pairs"]] == ["O'Neill"]
    assert shop.combine("a", "b", same={"who": {"O'Neil": "O'Neill"}}, **both)["left"]["matched"] == 2
    with pytest.raises(PipelineError, match="not matched on it"):
        shop.combine("a", "b", same={"n": {"x": "y"}}, **both)


def test_older_combinations_stay_the_same_table(shop):
    saved = shop.combine("sales", "customers", on="customer", save="both")
    assert "same" not in saved["options"]["combine"]


def test_two_equal_candidates_are_shown_and_none_is_proposed():
    found = similar.partners([("Marten", 3)], [("Martin", 9), ("Marton", 1), ("Berger", 2)])
    assert found[0]["to"] is None and [c["value"] for c in found[0]["candidates"]] == ["Martin", "Marton"]
    assert similar.partners([("visit 1 north", 1)], [("visit 2 north", 1)]) == []
    assert similar.partners([("Ltd. Acme", 1)], [("Acme Ltd", 1)])[0]["to"] == "Acme Ltd"


def test_a_thousand_typing_errors_find_their_names():
    dice = random.Random(3)

    def word():
        return "".join(dice.choice("abcdefghiklmnoprstuvwz") for _ in range(dice.randint(5, 9))).title()

    names = list({f"{word()} {word()}" for _ in range(5_000)})
    wrong = []
    for name in names[:1_000]:
        at = dice.randrange(len(name) - 1)
        wrong.append(name[:at] + dice.choice("aeiou") + name[at + 1 :])
    found = similar.partners([(w, 1) for w in wrong], [(n, 1) for n in names])
    right = {p["value"]: p["to"] for p in found}
    # An exchanged space makes two single words of it, which counts as another name.
    assert sum(right.get(w) == n for w, n in zip(wrong, names[:1_000], strict=True)) > 950


@pytest.mark.parametrize(
    ("column", "values"),
    [("sku", ["SKU-105", "SKU-107"]), ("customer_id", ["Anna", "Bert"]), ("part", ["A1", "B22", "C3"])],
)
def test_ids_and_codes_are_refused(shop, tmp_path, column, values):
    pl.DataFrame({column: values}).write_csv(tmp_path / "x.csv")
    pl.DataFrame({column: ["SKU-106", "Berta"], "n": [1, 2]}).write_csv(tmp_path / "y.csv")
    shop.add(tmp_path / "x.csv")
    shop.add(tmp_path / "y.csv")
    with pytest.raises(PipelineError, match="ids or codes"):
        shop.suggest_names("x", "y", on=column)


def test_the_rows_without_a_match_become_a_table(shop):
    seen = shop.unmatched("sales", "customers", on="customer")
    assert (seen["rows"], seen["of"]) == (20, 30)
    assert seen["sentence"] == "20 rows of sales find no match in customers."
    shop.unmatched("sales", "customers", on="customer", same=PAIRS, save="left_over")
    assert shop.frame("left_over")["sale"].to_list() == list(range(20, 30))  # also the one without a name
    assert shop.frame("left_over").columns == ["__row", "sale", "customer", "paid"]
    other = shop.unmatched("sales", "customers", on="customer", side="other")
    assert [r["customer"] for r in other["preview"]["rows"]] == ["Acme Ltd", "Trondheim AS", "Nobody GmbH"]
    shop.combine("left_over", "customers", on="customer")  # a table like any other
    shop.save_query("SELECT * FROM sales WHERE customer = 'Berg'", "bergs")
    with pytest.raises(PipelineError, match="Every row of bergs finds a match in customers"):
        shop.unmatched("bergs", "customers", on="customer", save="none")


def test_rows_without_a_match_at_that_time(shop, tmp_path):
    pl.DataFrame({"sku": ["a", "a", "b"], "at": ["2024-01-01", "2024-01-05", "2024-01-05"]}).write_csv(
        tmp_path / "log.csv"
    )
    pl.DataFrame({"sku": ["a"], "tested": ["2024-01-03"], "ph": [7.1]}).write_csv(tmp_path / "lab.csv")
    shop.add(tmp_path / "log.csv")
    shop.add(tmp_path / "lab.csv")
    seen = shop.unmatched("log", "lab", on="sku", repeats="latest")
    assert seen["sentence"] == "2 rows of log find no match in lab at that time."
    assert [r["at"][:10] for r in seen["preview"]["rows"]] == ["2024-01-01", "2024-01-05"]


def test_locked_test_rows_are_neither_read_nor_kept(shop):
    shop.roles("sales", paid="target")
    shop.split("sales", test_size=0.5)
    found = shop.suggest_names("sales", "customers", on="customer")
    assert sum(p["rows"] for p in found["pairs"]) + sum(w["rows"] for w in found["without"]) < 19
    kept = shop.unmatched("sales", "customers", on="customer", save="left_over")
    assert kept["rows"] < 20


def test_very_many_names_ask_first(shop, monkeypatch):
    monkeypatch.setattr(alone, "FAST", 3)
    assert shop.suggest_names("sales", "customers", on="customer")["asks"]["seconds"] >= 1
    assert shop.suggest_names("sales", "customers", on="customer", accept_time=True)["pairs"]


def test_the_command_line(shop, capsys):
    lab = ["combine", "-p", str(shop.store.path), "sales", "customers", "--on", "customer"]
    main([*lab, "--suggest-names"])
    said = capsys.readouterr().out
    assert "Trondhiem AS (5 rows) is perhaps Trondheim AS" in said
    main([*lab, "--same", "Acme Ltd.=Acme Ltd", "--unmatched", "first"])
    assert "15 rows of sales find no match" in capsys.readouterr().out
    main([*lab, "--unmatched", "other", "--save", "customers_left"])
    assert shop.frame("customers_left").height == 3


def test_two_ticks_on_the_page(page, workbench, shop):  # noqa: F811
    page.goto(workbench)
    page.goto(f"{workbench.split('#')[0]}#/shop/data?view=combine&table=sales")
    page.get_by_label("Column of sales, match 1").select_option("customer")
    main_ = page.locator("main")
    expect(main_).to_contain_text("10 of the 30 rows of sales find a match")
    page.get_by_role("button", name="Details of customers").click()
    page.get_by_role("button", name="Look for nearly the same names…").click()
    dialog = page.get_by_role("dialog", name="Nearly the same names")
    acme = dialog.get_by_label("Acme Ltd. (5 rows) is perhaps Acme Ltd")
    expect(acme).not_to_be_checked()
    acme.check()
    dialog.get_by_label("Trondhiem AS (5 rows) is perhaps Trondheim AS").check()
    dialog.get_by_text("Pair 1 other name by hand").click()
    dialog.get_by_label("Zugspitze (9 rows)").fill("Nobody GmbH")
    dialog.get_by_label("Zugspitze (9 rows)").press("Tab")
    dialog.get_by_role("button", name="Match 3 names").click()
    expect(main_).to_contain_text("29 of the 30 rows of sales find a match")
    page.get_by_text("3 names matched by hand").click()
    page.get_by_role("button", name="Remove Zugspitze").click()
    expect(main_).to_contain_text("20 of the 30 rows of sales find a match")

    page.get_by_role("button", name="Rows of sales without a match…").click()
    dialog = page.get_by_role("dialog", name="Rows of sales without a match")
    expect(dialog).to_contain_text("10 rows of sales find no match in customers.")
    dialog.get_by_role("button", name="Keep as a table").click()
    expect(dialog).to_have_count(0)
    assert shop.frame("sales_without_match").height == 10


def test_a_name_that_no_table_has_is_told(shop):
    found = shop.combine("sales", "customers", on="customer", same={**PAIRS, "Zugspitze": "No such"})
    said = [w for w in found["warnings"] if "No such" in w]
    assert said == [
        "customer of customers has no 'No such'. Names that should count as this one find no match."
    ]
    assert not any(
        "has no '" in w for w in shop.combine("sales", "customers", on="customer", same=PAIRS)["warnings"]
    )
    token = ACTOR.set("assistant")  # who is in a table is not for an assistant
    try:
        found = shop.combine("sales", "customers", on="customer", same={"Zugspitze": "No such"})
        assert not any("No such" in w for w in found["warnings"])
    finally:
        ACTOR.reset(token)
