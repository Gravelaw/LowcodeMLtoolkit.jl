"""Update a table from its file (IM-07)."""

import json
import os

import polars as pl
import pytest
from playwright.sync_api import expect
from test_ui import page, workbench  # noqa: F401

import lowcodeml as lc
from lowcodeml import data, project, refresh
from lowcodeml.cli import main
from lowcodeml.portable import PipelineError

MAY = "sale,city,amount\n1,Rome,3.5\n2,Bern,4\n3,Rome,5\n"
JUNE = MAY + "4,Oslo,6\n5,Bern,7\n"


@pytest.fixture
def shop(tmp_path):
    p = lc.create(tmp_path / "projects" / "shop")
    (tmp_path / "files").mkdir()
    write(tmp_path / "files" / "sales.csv", MAY)
    p.add(tmp_path / "files" / "sales.csv")
    return p


def write(path, text, later=1):
    """A drive notes a change only so exactly, so every version gets a time of its own."""
    path.write_text(text, encoding="utf-8")
    about = path.stat()
    os.utime(path, ns=(about.st_atime_ns, about.st_mtime_ns + later * 10**9))


def snapshots(p):
    return sorted(f.name for f in (p.store.path / "data").iterdir())


def test_an_unchanged_file_makes_no_new_version(shop, tmp_path, monkeypatch):
    before, log = snapshots(shop), len(shop.store.audit_log())
    assert shop.refresh("sales") == {
        "table": "sales", "fresh": False, "now_outdated": [], "said": "Nothing new: sales.csv is as it was.",
    }  # fmt: skip
    write(tmp_path / "files" / "sales.csv", MAY, later=60)  # written once more, with the same rows
    assert not shop.refresh("sales")["fresh"]
    assert snapshots(shop) == before and len(shop.store.audit_log()) == log
    # The new time is known now, so the next look does not read the file.
    monkeypatch.setattr(refresh.core, "sha256_file", None)
    assert not shop.refresh("sales")["fresh"]


def test_new_rows_come_in_with_the_fixes_and_a_comparison(shop, tmp_path):
    data.set_steps(shop.store, "sales", [{"op": "filter", "formula": "city != 'Rome'"}])
    shop.save_query("SELECT city, sum(amount) AS total FROM sales GROUP BY city", "by_city")
    write(tmp_path / "files" / "sales.csv", JUNE)
    done = shop.refresh("sales")
    assert done["fresh"] and done["said"] == "Updated sales from sales.csv: 5 rows now, 3 before."
    assert done["now_outdated"] == ["by_city"]
    assert done["compared"]["says"] == ["'city' has a value that 'sales' did not have: \"Oslo\", in 1 row."]
    assert shop.frame("sales")["sale"].to_list() == [2, 4, 5]
    assert not shop.refresh("sales")["fresh"]


def test_a_column_can_take_the_type_of_the_new_file(shop, tmp_path):
    write(tmp_path / "files" / "sales.csv", MAY + "4,Rome,free\n")
    done = shop.refresh("sales", own_types=["amount"])
    assert done["compared"]["says"] == ["'amount' has the type category here. In 'sales' it is number."]


def test_values_that_do_not_fit_are_a_question_and_change_nothing(shop, tmp_path, monkeypatch, capsys):
    write(tmp_path / "files" / "sales.csv", JUNE + "6,Oslo,free\n")
    before = shop.store.manifest()["tables"]["sales"]
    monkeypatch.chdir(shop.store.path)
    assert main(["refresh", "sales"]) == 3
    assert "--accept-blanks" in capsys.readouterr().err
    assert shop.store.manifest()["tables"]["sales"] == before
    assert main(["refresh", "sales", "--accept-blanks", "amount"]) == 0
    assert "Updated sales from sales.csv: 6 rows now, 3 before." in capsys.readouterr().out
    assert main(["refresh", "sales"]) == 0
    assert "Nothing new" in capsys.readouterr().out


def test_exit_codes(shop, tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(shop.store.path)
    lock = shop.store.path / f".refresh-{project.digest('sales')}.lock"
    with project.held(lock, "busy"):
        assert main(["refresh", "sales"]) == 8
    (tmp_path / "files" / "sales.csv").unlink()
    assert main(["refresh", "sales"]) == 9
    assert "is not in" in capsys.readouterr().err
    shop.save_query("SELECT * FROM sales", "copy")
    assert main(["refresh", "copy"]) == 2
    shop.add(pl.DataFrame({"a": [1, 2]}), "mine")
    assert main(["refresh", "mine"]) == 3


def test_a_file_that_changes_while_it_is_copied_is_refused(shop, tmp_path, monkeypatch):
    path, copy = tmp_path / "files" / "sales.csv", data._copy
    write(path, JUNE)

    def slow(source, *rest):
        found = copy(source, *rest)
        write(path, JUNE + "6,Oslo,8\n", later=5)
        return found

    monkeypatch.setattr(data, "_copy", slow)
    before = snapshots(shop)
    for act in (lambda: shop.refresh("sales"), lambda: shop.add(path, "other")):
        with pytest.raises(PipelineError, match="still being written"):
            act()
    assert snapshots(shop) == before


def test_a_folder_names_its_new_file(shop, tmp_path):
    folder = tmp_path / "files" / "months"
    folder.mkdir()
    for name, rows in (("april", "1,a\n2,b\n"), ("may", "3,c\n")):
        write(folder / f"{name}.csv", f"id,what\n{rows}")
    (folder / "notes.txt").write_text("no data")
    shop.add(folder, "months", as_one=True, files="*.csv", source_column="month")
    assert not shop.refresh("months")["fresh"]
    write(folder / "june.csv", "id,what\n4,d\n5,e\n")
    done = shop.refresh("months")
    assert done["new_files"] == ["june.csv"] and done["changed_files"] == done["gone_files"] == []
    assert done["said"] == "Updated months from months: 5 rows now, 3 before. New: june.csv."
    assert sorted(set(shop.frame("months")["month"])) == ["april.csv", "june.csv", "may.csv"]
    write(folder / "may.csv", "id,what\n3,changed\n")
    (folder / "april.csv").unlink()
    done = shop.refresh("months")
    assert (done["changed_files"], done["gone_files"]) == (["may.csv"], ["april.csv"])
    assert not shop.refresh("months")["fresh"]
    write(folder / "july.csv", "id,other\n6,f\n")
    with pytest.raises(PipelineError, match="july") as caught:
        shop.refresh("months")
    assert caught.value.code == "parts_differ"


def test_several_files_and_sheets(shop, tmp_path):
    import openpyxl

    def book(more=()):
        found = openpyxl.Workbook()
        found.remove(found.active)
        for name, rows in (("a", [1, 2]), ("b", [3, *more]), ("notes", [9])):
            sheet = found.create_sheet(name)
            for row in ["id", *rows]:
                sheet.append([row, "x" if row != "id" else "what"])
        found.save(tmp_path / "book.xlsx")

    book()
    shop.add(tmp_path / "book.xlsx", "both", parts=["a", "b"], as_one=True)
    shop.add(tmp_path / "book.xlsx", parts=["a"], name="one")
    book([4])
    os.utime(tmp_path / "book.xlsx", ns=(1, 10**18))
    assert shop.refresh("both")["rows"] == 4
    alone = next(t for t in shop.store.manifest()["tables"] if t.startswith("one"))
    done = shop.refresh(alone)  # its sheet is as it was, but the file is another one
    assert done["rows"] == 2


def test_the_way_of_reading_stays(shop, tmp_path):
    text = "Report of May\n\nid;what\n1;a\n2;b\n"
    write(tmp_path / "odd.csv", text)
    shop.add(tmp_path / "odd.csv", header_row=3, types={"what": "category"})
    write(tmp_path / "odd.csv", text + "3;c\n")
    done = shop.refresh("odd")
    assert done["rows"] == 3 and done["columns"] == ["id", "what"]
    assert data.table_types(shop.store, "odd")["what"] == "category"


def test_the_place_is_only_in_the_project_file(shop, tmp_path):
    path = str(tmp_path / "files" / "sales.csv")
    assert shop.store.table_entry("sales")["place"]["path"] == path
    folder = str(tmp_path / "files")
    written = {folder.encode(), json.dumps(folder).strip('"').encode()}  # Windows: C:\\files in project.toml
    found = [
        f.relative_to(shop.store.path).as_posix()
        for f in shop.store.path.rglob("*")
        if f.is_file() and any(w in f.read_bytes() for w in written)
    ]
    assert found == ["project.toml"]


def test_rows_from_elsewhere_have_no_place(shop, tmp_path):
    folder = shop.store.path / ".tmp" / "upload-abc"
    folder.mkdir(parents=True)
    (folder / "sent.csv").write_text(MAY)
    shop.add(folder / "sent.csv")
    assert "place" not in shop.store.table_entry("sent")
    with pytest.raises(PipelineError, match="sent by a browser") as caught:
        shop.refresh("sent")
    assert caught.value.code == "no_place"
    shop.add(pl.DataFrame({"sale": [1], "city": ["Rome"], "amount": [2.0]}), "sales")
    assert "place" not in shop.store.table_entry("sales")  # the rows are no longer those of the file


def test_test_rows_have_to_be_found_again(tmp_path):
    p = lc.create(tmp_path / "p", task="classification")
    rows = [f"{i},{i * 7 % 50},{'yes' if i * 7 % 50 > 25 else 'no'}" for i in range(200)]
    head = "id,x,bought\n"
    write(tmp_path / "a.csv", head + "\n".join(rows) + "\n")
    p.add(tmp_path / "a.csv", "people")
    data.set_roles(p.store, "people", {"bought": "target"})
    p.split("people")
    more = [*rows, *(f"{i},{i * 3 % 50},no" for i in range(200, 220))]
    write(tmp_path / "a.csv", head + "\n".join(more) + "\n")
    done = p.refresh("people")
    assert done["fresh"] and p.store.table_entry("people")["locked"]["from"]["people"]
    # In every second row a value changed. A changed test row cannot be told from a new one.
    half = [
        f"{r.split(',')[0]},{int(r.split(',')[1]) + i % 2 * 100},{r.split(',')[2]}"
        for i, r in enumerate(more)
    ]
    write(tmp_path / "a.csv", head + "\n".join(half) + "\n")
    with pytest.raises(PipelineError, match=r"\d+ of the \d+ test rows of people were not found"):
        p.refresh("people")
    # Every row says something else now: none of the test rows is there.
    other = [f"{i + 1000},{i * 7 % 50 + 100},{'yes' if i % 2 else 'no'}" for i in range(200)]
    write(tmp_path / "a.csv", head + "\n".join(other) + "\n")
    before = p.store.table_entry("people")
    with pytest.raises(PipelineError, match="test rows of people were not found") as caught:
        p.refresh("people")
    assert caught.value.code == "test_rows" and p.store.table_entry("people") == before
    # A column with another name is the reason that people can do something about, so it is named.
    write(tmp_path / "a.csv", "id,amount,bought\n" + "\n".join(more) + "\n")
    with pytest.raises(
        PipelineError, match=r"no longer has the column x, but it has amount, which people"
    ) as caught:
        p.refresh("people")
    assert "give it the old one in the file" in str(caught.value) and "They are gone" not in str(caught.value)
    assert caught.value.code == "test_rows" and p.store.table_entry("people") == before


def test_update_on_the_page(page, workbench, shop, tmp_path):  # noqa: F811
    folder = shop.store.path.parent  # the folder of the projects is an approved one
    write(folder / "sales.csv", MAY)
    shop.add(folder / "sales.csv", "near")
    page.goto(workbench)
    home = workbench.split("#")[0]
    page.goto(f"{home}#/shop/data?table=near")
    page.get_by_role("button", name="File").first.click()
    step = page.get_by_role("group", name="File")
    expect(step).to_contain_text(str(folder / "sales.csv"))
    step.get_by_role("button", name="Update near from its file").click()
    expect(step).to_contain_text("Nothing new: sales.csv is as it was.")
    write(folder / "sales.csv", JUNE + "6,Oslo,free\n")
    step.get_by_role("button", name="Update near from its file").click()
    ask = page.get_by_role("dialog", name="The new rows do not fit near")
    ask.get_by_role("button", name="Go on").click()
    expect(page.locator("main")).to_contain_text("Compared with near")
    # A table from a folder that is not approved stays as it is.
    page.goto(f"{home}#/shop/data?table=sales")
    expect(
        page.get_by_role("heading", name="sales", level=1)
    ).to_be_visible()  # not the page of near any more
    page.get_by_role("button", name="File").first.click()
    step = page.get_by_role("group", name="File")
    step.get_by_role("button", name="Update sales from its file").click()
    expect(step).to_contain_text("outside the folders")
    step.get_by_role("button", name="Take another file…").click()
    dialog = page.get_by_role("dialog", name="Add data")
    dialog.locator("input[type=file]").set_input_files(tmp_path / "files" / "sales.csv")
    expect(dialog.get_by_label("Table name for sales.csv")).to_have_value("sales")
    expect(dialog).to_contain_text("Replaces the 3 rows of sales")


def test_a_full_disk_at_the_second_of_three_tables(tmp_path, capsys, monkeypatch):
    """The message is about that table alone: the one before it is updated and stays so."""
    made = lc.create(tmp_path / "three")
    for name in "abc":
        write(tmp_path / f"{name}.csv", MAY)
        made.add(tmp_path / f"{name}.csv")
        write(tmp_path / f"{name}.csv", JUNE)
    one = refresh.refresh

    def full(store, name, **more):
        if name == "b":
            raise project.no_room(store.path, OSError(28, "No space left on device"))
        return one(store, name, **more)

    monkeypatch.setattr(refresh, "refresh", full)
    capsys.readouterr()
    assert main(["refresh", "a", "b", "c", "-p", str(made.store.path)]) != 0
    said = capsys.readouterr().err
    assert "error: b: There is not enough free space on this disk, so this step changed nothing." in said
    assert "Already done, and it stays: Updated a from a.csv: 5 rows now, 3 before. Not started: c." in said
    assert [made.query(f"select count(*) n from {t}").item() for t in "abc"] == [5, 3, 3]


def test_the_page_says_when_test_rows_would_show(page, workbench, tmp_path):  # noqa: F811
    """A changed file in place of the table that a model got: said in the preview, and in the answer of an update."""
    p = lc.create(tmp_path / "projects" / "shop", task="regression")
    rows = pl.DataFrame({"size": range(400), "price": [i * 7 % 90 for i in range(400)]})
    rows.write_csv(tmp_path / "orders.csv")
    p.add(tmp_path / "orders.csv", "orders")
    p.roles("orders", price="target")
    p.split("orders", seed=1)
    file = tmp_path / "projects" / "got.csv"
    p.save_prepared(p.train("linear"), file)
    p.add(file, "got")
    write(file, "\n".join(file.read_text("utf-8").splitlines()[:300]) + "\n")
    page.goto(workbench)
    page.goto(f"{workbench.split('#')[0]}#/shop/data?table=got")
    page.get_by_role("button", name="File").first.click()
    group = page.get_by_role("group", name="File")
    group.get_by_role("button", name="Take another file…").click()
    dialog = page.get_by_role("dialog", name="Add data")
    dialog.locator("input[type=file]").set_input_files(file)
    expect(dialog).to_contain_text("Test rows of orders in it would not be hidden")
    dialog.get_by_role("button", name="Close").click()
    expect(page.locator("body")).to_contain_text("Press Close again")
    dialog.get_by_role("button", name="Close").click()
    group.get_by_role("button", name="Update got from its file").click()
    expect(page.locator("body")).to_contain_text("Test rows of orders in it are no longer hidden")
