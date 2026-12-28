"""A new file is compared with the table whose layout it follows, or that it replaces. All rows are made up."""

import json

import polars as pl
import pytest
from playwright.sync_api import expect
from test_jobs import wait
from test_ui import page, workbench  # noqa: F401

import lowcodeml as lc
from lowcodeml import PipelineError, data, report
from lowcodeml import portable as core
from lowcodeml.check import check_file, draft_contract
from lowcodeml.cli import main
from lowcodeml.jobs import JobRunner

ROWS = 300


def sales(**other) -> pl.DataFrame:
    columns = {
        "id": range(ROWS),
        "wt": [50 + i % 40 for i in range(ROWS)],
        "day": [f"2024-{i % 12 + 1:02d}-{i % 28 + 1:02d}" for i in range(ROWS)],
        "state": ["paid", "open", "late"] * 100,
        "price": [f"${i}.50" for i in range(ROWS)],
    }
    return pl.DataFrame({c: v for c, v in (columns | other).items() if v is not None})


@pytest.fixture
def files(tmp_path):
    """The first file, and one with 200 weights written with a unit and all dates day first."""
    sales().write_csv(tmp_path / "sales.csv")
    kilos = [f"{50 + i % 40} kg" if i < 200 else f"{50 + i % 40}" for i in range(ROWS)]
    days = [f"{i % 28 + 1:02d}/{i % 12 + 1:02d}/2024" for i in range(ROWS)]
    sales(wt=kilos, day=days).write_csv(tmp_path / "next.csv")
    return tmp_path


@pytest.fixture
def shop(files):
    p = lc.create(files / "shop")
    p.add(files / "sales.csv")
    return p


def add(project, folder, frame, name="later", **options):
    frame.write_csv(folder / "one.csv")
    return project.add(folder / "one.csv", name, **{"like": "sales", **options})


@pytest.mark.parametrize("options", [{"name": "later", "like": "sales"}, {"name": "sales"}])
def test_values_that_do_not_fit_stop_the_import(files, shop, options):
    before = shop.store.manifest(), shop.frame("sales")
    with pytest.raises(PipelineError) as refused:
        shop.add(files / "next.csv", **options)
    assert refused.value.code == "misfits"
    assert "wt: 200 of 300" in str(refused.value) and "day: 300 of 300" in str(refused.value)
    counts = [d["column"] for d in refused.value.details]
    assert counts.count("wt") == counts.count("day") == 20
    assert refused.value.details[0]["value"] == "50 kg"
    assert refused.value.details[0]["own"] in ("text", "category")
    after = shop.store.manifest(), shop.frame("sales")
    assert before[0] == after[0] and before[1].equals(after[1])


def test_blanks_have_to_be_accepted_and_are_told_everywhere(files, shop):
    with pytest.raises(PipelineError, match="day: 300 of 300"):
        shop.add(files / "next.csv", "later", like="sales", accept_blanks=["wt"])
    made = shop.add(files / "next.csv", "later", like="sales", accept_blanks=["wt"], own_types=["day"])
    assert any("'wt': 200 of 300 values do not fit the type integer" in n for n in made["notes"])
    frame = shop.frame("later")
    assert frame["wt"].null_count() == 200 and frame["day"].null_count() == 0
    assert shop.types("later")["day"] == "date_dmy"
    kept = data.table_meta(shop.store, "later")["compared"]
    assert kept["misfits"]["wt"]["count"] == 200 and "day" not in kept["misfits"]
    assert report.made_from(shop.store, {"table": "later"})["later"]["made_blank"] == {"wt": 200}
    shop.types("later", wt="text")  # the values are back, so nothing is said about them
    assert "made_blank" not in report.made_from(shop.store, {"table": "later"})["later"]
    log = shop.store.audit_log()[-1]
    assert log["made_blank"] == {"wt": 200} and "kg" not in json.dumps(shop.store.audit_log())
    with pytest.raises(PipelineError, match="nope"):
        shop.add(files / "next.csv", "later", like="sales", accept_blanks=["nope"])


def test_true_stands_for_all_columns(files, shop):
    shop.add(files / "next.csv", "a", like="sales", accept_blanks=True)
    assert shop.frame("a")["day"].null_count() == ROWS
    shop.add(files / "next.csv", "b", like="sales", own_types=True)
    assert shop.frame("b")["day"].null_count() == 0
    assert shop.types("b")["wt"] in ("text", "category")


def test_an_unchanged_file_says_nothing(files, shop):
    shop.steps("sales", [{"op": "replace", "column": "state", "values": {"never": "x"}}])
    for options in ({"name": "again", "like": "sales"}, {"name": "sales"}):
        made = shop.add(files / "sales.csv", **options)
        assert made["notes"] == [] and made["compared"]["says"] == []
    assert "compared" not in shop.add(files / "sales.csv", "own")


def test_what_else_is_different_is_named(files, shop):
    fixes = [
        {"op": "replace", "column": "state", "values": {"open": "Open"}},
        {"op": "derive", "name": "half", "formula": "wt / 2"},
    ]
    shop.steps("sales", fixes)
    new = sales(
        state=["paid", "cancelled", "late"] * 100,
        price=[f"€{i}.50" for i in range(ROWS)],
        wt=[None if i < 7 else 60 for i in range(ROWS)],
        shop=["x"] * ROWS,
    )
    made = add(shop, files, new)
    found = made["compared"]
    assert found["labels"] == {"state": {"count": 1, "rows": 100, "labels": ["cancelled"]}}
    assert found["signs"] == {"price": {"before": ["$"], "now": ["€"]}}
    assert found["blanks"] == {"wt": {"count": 7, "of": ROWS}}
    assert found["new"] == ["shop"] and found["missing"] == []
    assert found["idle"] == ['in state, replace "open" with "Open"']
    first = [n.split(" ")[0] for n in made["notes"][:3]]
    assert first == ["'price'", "'wt'", "'state'"]  # the most serious first
    assert shop.frame("later")["price"].sum() == sum(i + 0.5 for i in range(ROWS))


def test_a_label_that_only_locked_rows_have_counts_as_new(tmp_path):
    p = lc.create(tmp_path / "p", task="regression")
    n = 200
    day = pl.Series(range(n)).cast(pl.Int32).cast(pl.Date)
    city = ["Oslo" if i < 160 else "Rome" for i in range(n)]
    frame = pl.DataFrame({"day": day, "city": city, "y": [i % 7 for i in range(n)]})
    frame.write_csv(tmp_path / "a.csv")
    p.add(tmp_path / "a.csv")
    p.roles("a", y="target", day="time")
    p.split("a", "time", test_size=0.2)
    made = p.add(tmp_path / "a.csv", "b", like="a")
    assert made["compared"]["labels"]["city"]["labels"] == ["Rome"]


def test_a_new_label_among_many_is_named(tmp_path):
    p = lc.create(tmp_path / "p")
    (tmp_path / "a.csv").write_text("town\n" + "".join(f"town {i % 150}\n" for i in range(1500)))
    p.add(tmp_path / "a.csv")
    p.types("a", town="category")
    (tmp_path / "b.csv").write_text("town\n" + "".join(f"town {i % 151}\n" for i in range(1510)))
    new = p.add(tmp_path / "b.csv", "b", like="a")["compared"]["labels"]["town"]
    assert (new["count"], new["labels"]) == (1, ["town 150"])


def test_rows_to_score_have_no_target_and_new_ids(project, tmp_path):
    from conftest import people

    people(40, seed=3).with_columns(pl.col("id") + 5000).drop("left").write_csv(tmp_path / "new.csv")
    said = project.add(tmp_path / "new.csv", "new", like="people")["compared"]["says"]
    assert said == ["Columns of 'people' that are missing here: left."]


def test_a_table_without_its_rows_is_not_compared(files, shop):
    for file in (shop.store.path / "data" / shop.store.table_entry("sales")["snapshot"]).iterdir():
        if file.name != "meta.json":
            file.unlink()
    said = add(shop, files, sales(state=["new"] * ROWS))["compared"]["says"]
    assert len(said) == 1 and "were not compared" in said[0]


def test_a_table_from_before_this_existed_can_be_compared(files, shop):
    path = shop.store.path / "data" / shop.store.table_entry("sales")["snapshot"] / "meta.json"
    meta = json.loads(path.read_text())
    del meta["signs"]
    path.write_text(json.dumps(meta))
    found = add(lc.Project(shop.store.path), files, sales(price=[f"€{i}" for i in range(ROWS)]))
    assert found["compared"]["signs"]["price"] == {"before": ["$"], "now": ["€"]}


def test_a_large_file_with_other_types_gives_the_same_cells(tmp_path):
    n = data.LARGE + 5
    frame = pl.DataFrame(
        {"a": range(n), "b": [f"x{i % 9}" for i in range(n)], "c": [i / 4 for i in range(n)]}
    )
    frame.write_csv(tmp_path / "big.csv")
    p = lc.create(tmp_path / "p")
    p.add(tmp_path / "big.csv", "one")
    p.types("one", a="category")
    p.add(tmp_path / "big.csv", "two", like="one")
    assert p.frame("two").equals(p.frame("one"))
    assert p.frame("two")["a"].dtype == pl.String


def test_a_saved_query_and_a_combination_ask_too(files, shop):
    shop.save_query("select id, wt from sales", "light")
    shop.add(files / "next.csv", "sales", accept_blanks=["day"], own_types=["wt"])
    with pytest.raises(PipelineError) as refused:
        shop.save_query("select id, wt from sales", "light")
    assert refused.value.code == "misfits"
    made = shop.save_query("select id, wt from sales", "light", accept_blanks=["wt"])
    assert made["compared"]["misfits"]["wt"]["count"] == 200


def test_compare_by_itself():
    old = pl.LazyFrame({core.ROW: [0, 1], "a": ["x", "y"], "n": ["1", "2"]})
    types = {"a": "category", "n": "integer"}
    known = core.describe_columns(core.cast_table(old, types), types)
    assert known == {"a": {"blanks": 0, "labels": known["a"]["labels"]}, "n": {"blanks": 0}}
    new = pl.LazyFrame({core.ROW: [0, 1, 2], "a": ["x", "z", None], "n": ["1", "one", ""]})
    found = core.compare(new, types, known)
    assert found["misfits"]["n"]["count"] == 1
    assert found["blanks"] == {"a": {"count": 1, "of": 3}, "n": {"count": 1, "of": 3}}
    assert found["labels"]["a"]["labels"] == ["z"]


# ---- replacing, and the contract


def test_the_command_line_says_what_is_replaced_and_asks(files, shop, capsys):
    folder = str(shop.store.path)
    short = sales().head(29)
    short.write_csv(files / "short.csv")
    at = ["--project", folder]
    assert main(["add", str(files / "next.csv"), "--name", "sales", *at]) == 3
    said = capsys.readouterr().err
    assert "--accept-blanks" in said and "own_types" not in said
    options = ["--accept-blanks", "wt", "--own-type", "day"]
    assert main(["add", str(files / "next.csv"), "--name", "n", "--like", "sales", *options, *at]) == 0
    assert "200 of 300 values" in capsys.readouterr().out
    assert main(["add", str(files / "short.csv"), "--name", "sales", *at]) == 0
    assert "sales: 29 rows, 5 columns (replaces the 300 rows that were there)" in capsys.readouterr().out
    assert shop.store.audit_log()[-1]["rows_before"] == 300


def test_a_file_that_was_cut_off_fails_the_drafted_contract(files, shop):
    contract = files / "contract.toml"
    contract.write_text(draft_contract(shop.store, "sales"))
    sales().head(29).write_csv(files / "short.csv")
    sales().head(290).write_csv(files / "nearly.csv")
    cut = check_file(files / "short.csv", contract)
    assert cut["status"] == "fail"
    assert [c["check"] for c in cut["checks"] if c["status"] == "fail"] == ["rows.max_drop_pct"]
    assert check_file(files / "nearly.csv", contract)["status"] == "pass"


def test_a_job_hands_the_examples_to_the_browser(files, shop):
    runner = JobRunner()
    job = runner.submit(shop.store, "import", {"path": str(files / "next.csv"), "name": "sales"}, None)
    done = wait(shop.store, job)
    assert done["error"]["code"] == "misfits" and len(done["error"]["details"]) == 40


# ---- the page


def test_the_page_asks_about_values_that_do_not_fit(page, workbench, files):  # noqa: F811
    page.goto(workbench)
    page.get_by_role("button", name="New project…").click()
    page.get_by_label("Name").fill("shop")
    page.get_by_role("button", name="Create project").click()
    page.get_by_role("button", name="Add data…").first.click()
    dialog = page.get_by_role("dialog", name="Add data")
    dialog.get_by_label("Choose files", exact=True).set_input_files(files / "sales.csv")
    dialog.get_by_role("button", name="Add table", exact=True).click()
    expect(page.get_by_role("heading", name="sales")).to_be_visible()
    page.get_by_role("button", name="Add data…").first.click()
    dialog.get_by_label("Choose files", exact=True).set_input_files(files / "next.csv")
    dialog.get_by_label("Types and uses").select_option("sales")
    dialog.get_by_role("button", name="Add table", exact=True).click()
    ask = dialog.get_by_role("group", name="Values that do not fit")
    expect(ask).to_contain_text("50 kg")
    ask.get_by_label("wt: 200 values").select_option("blank")
    dialog.get_by_role("button", name="Add table", exact=True).click()
    expect(dialog).to_have_count(0)
    expect(page.get_by_role("heading", name="Compared with sales")).to_be_visible()
    expect(page.get_by_text("'wt': 200 of 300 values do not fit")).to_be_visible()
    expect(page.locator("#toasts")).not_to_contain_text("wt")
