"""The window that shows a file before it is added: types, questions, sheets, folders and pasted cells (IM-01, 03, 10)."""

import openpyxl
import pytest
from playwright.sync_api import expect
from test_ui import page, workbench  # noqa: F401

import lowcodeml as lc
from lowcodeml.cli import main


def book(path, sheets):
    made = openpyxl.Workbook()
    made.remove(made.active)
    for name, rows in sheets.items():
        sheet = made.create_sheet(name)
        for row in rows:
            sheet.append(row)
    made.save(path)
    return path


@pytest.fixture
def adding(page, workbench, tmp_path):  # noqa: F811
    """A project `lab` with "Add data" open."""
    problems = []
    page.on("pageerror", lambda e: problems.append(str(e)))
    page.on("console", lambda m: problems.append(m.text) if m.type == "error" else None)
    p = lc.create(tmp_path / "projects" / "lab")

    def start():
        page.goto(workbench)
        page.get_by_role("link", name="lab").first.click()
        page.get_by_role("button", name="Add data…").first.click()
        return page.get_by_role("dialog", name="Add data")

    yield p, start
    assert not problems


def test_types_are_seen_and_changed_before_the_file_is_added(page, adding, tmp_path):  # noqa: F811
    p, start = adding
    rows = [f"{71 + i:04},{'soon' if i == 2 else f'2024-01-{i + 1:02}'},{60 + i},x{i}" for i in range(20)]
    (tmp_path / "patients.csv").write_text("\n".join(["id,day,weight,note", *rows]))
    dialog = start()
    page.set_input_files("input[type=file]", tmp_path / "patients.csv")
    shown = dialog.get_by_role("region", name="First rows of patients.csv")
    expect(shown.locator("tbody tr")).to_have_count(8)
    expect(shown).to_contain_text("0071")  # the zeros stay
    expect(dialog).to_contain_text("20 rows, 4 columns")
    day = dialog.get_by_label("Type of day")
    day.focus()
    day.select_option("date")
    expect(dialog).to_contain_text(
        '1 of the 20 values of day that were read does not fit the type date, for example "soon".'
    )
    expect(shown.locator("td .bad")).to_have_text("soon")
    expect(day).to_be_focused()  # drawn again, and the keyboard stays where it was
    dialog.get_by_label("Type of weight").select_option("number")
    dialog.get_by_label("Type of note").select_option("leave_out")
    assert not p.store.manifest()["tables"]

    dialog.get_by_role("button", name="Add table").click()
    ask = dialog.get_by_role("group", name="Values that do not fit")
    ask.get_by_label("day: 1 value").select_option("blank")
    dialog.get_by_role("button", name="Add table").click()
    expect(dialog).to_have_count(0)
    assert p.types("patients") | {"note": ""} == {
        "id": "category",
        "day": "date",
        "weight": "number",
        "note": "",
    }
    assert p.frame("patients")["day"].null_count() == 1
    assert p.store.manifest()["tables"]["patients"]["roles"]["note"] == "ignore"
    assert not list((p.store.path / ".tmp").glob("upload-*"))


def test_nothing_covers_the_button_on_a_small_phone(page, adding, tmp_path):  # noqa: F811
    _, start = adding
    page.set_viewport_size({"width": 360, "height": 740})
    (tmp_path / "patients.csv").write_text(
        "id,day,weight\n" + "".join(f"{i},2024-01-02,6{i}\n" for i in range(9))
    )
    dialog = start()
    page.set_input_files("input[type=file]", tmp_path / "patients.csv")
    expect(dialog.get_by_label("Type of day")).to_be_visible()
    button = dialog.get_by_role("button", name="Add table")
    covered = button.evaluate(
        """button => { const box = button.closest("dialog"), found = [];
        for (let at = 0; at <= box.scrollHeight - box.clientHeight; at += 10) {
          box.scrollTop = at;
          const r = button.getBoundingClientRect();
          for (const x of [r.left + 4, r.left + r.width / 2, r.right - 4]) {
            const top = document.elementFromPoint(x, r.top + r.height / 2);
            if (!button.contains(top)) found.push([at, top?.outerHTML.slice(0, 80)]);
          }
        }
        return found; }"""
    )
    assert covered == []


def test_twelve_sheets_become_one_table_in_two_clicks(page, adding, tmp_path):  # noqa: F811
    p, start = adding
    months = [f"M{i}" for i in range(1, 13)]
    sheets = {m: [["id", "Quantity" if m == "M3" else "Qty"], [i, 1], [i, 2]] for i, m in enumerate(months)}
    file = book(tmp_path / "year.xlsx", sheets)
    dialog = start()
    page.set_input_files("input[type=file]", file)
    expect(dialog.get_by_role("button", name="Add 12 tables")).to_be_visible()
    dialog.get_by_role("button", name="Show M3").click()
    expect(dialog.get_by_role("region", name="First rows of M3")).to_contain_text("Quantity")
    dialog.get_by_role("radio", name="Make one table").check()
    dialog.get_by_role("button", name="Add table").click()
    ask = dialog.get_by_role("group", name="The parts are not alike")
    expect(ask).to_contain_text("M3: has no Qty, and has Quantity, which most others lack.")
    expect(ask.get_by_label("Quantity is Qty under another name")).to_be_checked()
    assert not p.store.manifest()["tables"]
    ask.get_by_role("button", name="Make one table all the same").click()
    expect(dialog).to_have_count(0)
    assert p.frame("year").columns[1:] == ["id", "Qty", "from_file"] and p.frame("year").height == 24

    # Some of the sheets, each one a table.
    page.get_by_role("button", name="Add data…").first.click()
    page.set_input_files("input[type=file]", file)
    dialog.get_by_role("button", name="Choose none").click()
    for name in ("M1", "M2"):
        dialog.get_by_role("checkbox", name=name, exact=False).first.check()
    dialog.get_by_label("Table name for M2").fill("second")
    dialog.get_by_role("button", name="Add 2 tables").click()
    expect(page.get_by_role("dialog").get_by_role("heading", name="2 tables added")).to_be_visible()
    assert set(p.store.manifest()["tables"]) == {"year", "M1", "second"}
    assert not list((p.store.path / ".tmp").glob("upload-*"))


def test_a_pasted_table_with_the_keyboard_on_a_phone(page, adding):  # noqa: F811
    p, start = adding
    page.set_viewport_size({"width": 390, "height": 800})
    dialog = start()
    dialog.get_by_role("button", name="Paste a table…").press("Enter")
    text = "id\tname\tw\n" + "".join(f"{i}\tn{i}\t{i}.5\n" for i in range(500))
    field = dialog.get_by_label("Pasted table")
    expect(field).to_be_focused()
    page.evaluate(
        """text => { const data = new DataTransfer(); data.setData("text/plain", text);
        document.activeElement.dispatchEvent(new ClipboardEvent("paste", {clipboardData: data, bubbles: true, cancelable: true})); }""",
        text,
    )
    expect(dialog.get_by_label("Type of name")).to_be_visible()
    expect(dialog).to_contain_text("Excel copies only the digits that it shows.")
    assert dialog.evaluate("box => box.scrollWidth <= box.clientWidth")
    name = dialog.get_by_label("Table name for pasted table.tsv")
    name.fill("small")
    name.press("Enter")
    expect(dialog).to_have_count(0)
    assert p.frame("small").height == 500 and p.frame("small")["w"].sum() == sum(i + 0.5 for i in range(500))


def test_a_folder_becomes_one_table(page, adding, tmp_path):  # noqa: F811
    p, start = adding
    folder = tmp_path / "projects" / "sales"
    folder.mkdir()
    for i in (1, 2, 10):
        (folder / f"week{i}.csv").write_text(f"id,w\n{i},{i / 2}\n")
    (folder / "codes.json").write_text('[{"a": 1}]')
    dialog = start()
    dialog.get_by_role("button", name="projects").click()
    dialog.get_by_role("button", name="sales 4 data files").click()
    dialog.get_by_role("button", name="Use this folder as one table").click()
    expect(dialog).to_contain_text("Shown below: week1.csv")
    expect(dialog.get_by_label("Type of w")).to_be_visible()
    dialog.get_by_role("button", name="Add table").click()
    expect(dialog).to_have_count(0)
    assert p.frame("sales")["from_file"].to_list() == ["week1.csv", "week2.csv", "week10.csv"]


def test_one_answer_holds_for_all_files_with_the_same_question(page, adding, tmp_path):  # noqa: F811
    p, start = adding
    files = [tmp_path / f"{name}.csv" for name in ("north", "south")]
    for at, file in enumerate(files):
        file.write_text("Report\n" * (at + 1) + "id,w\n1,2\n2,3\n")
    dialog = start()
    page.set_input_files("input[type=file]", files)
    expect(dialog).to_contain_text("This file has a question.")
    dialog.get_by_role("button", name="The first answer for all 2 files").click()
    expect(dialog.locator(".notice.warn")).to_have_count(0)
    expect(dialog).not_to_contain_text("This file has a question.")
    dialog.get_by_role("radio", name="Make one table").check()
    dialog.get_by_label("Table name", exact=True).fill("both")
    dialog.get_by_role("button", name="Add table").click()
    expect(dialog).to_have_count(0)
    assert p.frame("both").columns[1:] == ["id", "w", "from_file"] and p.frame("both").height == 4


def test_the_command_line_looks_and_takes_sheets(tmp_path, capsys):
    p = lc.create(tmp_path / "p")
    file = book(tmp_path / "b.xlsx", {"a": [["id"], [1]], "b": [["id"], [2]]})
    main(["add", "-p", str(p.store.path), str(file), "--look"])
    assert "id" in capsys.readouterr().out and not p.store.manifest()["tables"]
    main(["add", "-p", str(p.store.path), str(file), "--all-sheets"])
    main(["add", "-p", str(p.store.path), str(file), "--all-sheets", "--as-one", "--name", "both"])
    assert set(p.store.manifest()["tables"]) == {"a", "b", "both"} and p.frame("both").height == 2


def test_a_doubt_is_an_open_question_on_the_page(page, workbench, tmp_path):  # noqa: F811
    p = lc.create(tmp_path / "projects" / "visits")
    rows = "".join(f"0{i}/03/2024;04/0{i}/2024;1.00{i}\n" for i in range(1, 8))
    (tmp_path / "t.csv").write_text("day;due;price\n" + rows, encoding="utf-8")
    page.goto(workbench)
    page.get_by_role("link", name="visits").first.click()
    page.get_by_role("button", name="Add data…").first.click()
    dialog = page.get_by_role("dialog")
    page.set_input_files("input[type=file]", [tmp_path / "t.csv"])
    days = dialog.get_by_role("group", name="Does the day or the month come first in day, due?")
    thousands = dialog.get_by_role("group", name="Does the dot in price separate thousands?")
    expect(days).to_contain_text("01/03/2024 can be both.")
    expect(thousands).to_contain_text("1.001 is read with a decimal point now.")
    dialog.get_by_text("3 notes").click()
    expect(dialog).to_contain_text("such as 31/12/2024")
    expect(dialog).not_to_contain_text("date_dmy")
    days.get_by_role("button", name="Day first").click()
    expect(days).to_have_count(0)
    expect(dialog.get_by_label("Type of day")).to_have_value("date")
    expect(dialog.get_by_label("How day is written")).to_have_value("date_dmy")
    thousands.get_by_role("button", name="Yes, thousands").click()
    expect(thousands).to_have_count(0)
    expect(dialog.get_by_label("How price is written")).to_have_value("amount_comma")
    expect(dialog.get_by_text("note", exact=False).filter(has_text="1 note")).to_have_count(0)
    dialog.get_by_role("button", name="Add table").click()
    expect(dialog.get_by_role("button", name="Add table")).to_have_count(0)
    assert p.frame("t")["price"].to_list()[:2] == [1001.0, 1002.0]
    assert [str(d) for d in p.frame("t")["due"].to_list()[:2]] == ["2024-01-04", "2024-02-04"]


METER = "\n".join(
    [
        "TxnDate,TxnTime,Used,Paid",
        *(
            f"{1 + i // 24:02}/03/2024,{i % 24:02}:05:{i % 60:02},{10 + i % 24},{i}.125"
            for i in range(24 * 28)
        ),
    ]
)


def test_a_date_and_a_clock_become_one_column_at_the_import(page, adding, tmp_path):  # noqa: F811
    p, start = adding
    (tmp_path / "meter.csv").write_text(METER, "utf-8")
    dialog = start()
    page.set_input_files("input[type=file]", tmp_path / "meter.csv")
    clock = dialog.get_by_label("Type of TxnTime")
    expect(clock).to_have_value("time")
    shown = dialog.get_by_role("region", name="First rows of meter.csv")
    expect(shown).to_contain_text("01:05:01")
    clock.select_option("datetime")
    expect(dialog).to_contain_text("of TxnTime that were read do not fit the type date and time")
    dialog.get_by_label("Also make one column of TxnDate and TxnTime").check()
    expect(clock).to_have_value("time")  # it has to stay a time of day for that
    dialog.get_by_label("Type of Paid").select_option("decimal_2")  # and the places come from the values
    expect(dialog.get_by_label("How Paid is written")).to_have_value("decimal_3")
    page.screenshot(path=tmp_path / "preview.png")
    dialog.get_by_role("button", name="Add table").click()
    expect(dialog).to_have_count(0)
    assert [s["formula"] for s in p.store.table_entry("meter")["steps"]] == ["with_time(TxnDate, TxnTime)"]
    assert str(p.frame("meter")["TxnDate_with_time"][25]) == "2024-03-02 01:05:25"
    assert p.types("meter")["Paid"] == "decimal_3"


def test_the_list_names_a_type_and_the_file_says_how_it_is_written(page, adding, tmp_path):  # noqa: F811
    _, start = adding
    rows = [f"{'soon' if i == 2 else f'{i + 13}/01/2024'},{i}" for i in range(15)]
    (tmp_path / "t.csv").write_text("\n".join(["day,n", *rows]), "utf-8")
    dialog = start()
    page.set_input_files("input[type=file]", tmp_path / "t.csv")
    dialog.get_by_label("Type of day").select_option("date")
    expect(dialog.get_by_label("How day is written")).to_have_value("date_dmy")
    expect(dialog).to_contain_text("1 of the 15 values of day that were read does not fit")
    dialog.get_by_label("How day is written").select_option("date_mdy")
    expect(dialog).to_contain_text("15 of the 15 values of day that were read do not fit")


def test_types_beside_a_file_are_in_the_preview(page, adding, tmp_path):  # noqa: F811
    p, start = adding
    (tmp_path / "shops.csv").write_text("zip,start\n1234,8:00\n1,9:30\n")
    (tmp_path / "shops.csv.types.json").write_text('{"format": 1, "types": {"zip": "text"}}')
    dialog = start()
    page.set_input_files("input[type=file]", [tmp_path / "shops.csv", tmp_path / "shops.csv.types.json"])
    expect(dialog.get_by_label("Type of zip")).to_have_value("text")
    dialog.get_by_role("button", name="Add table").click()
    expect(dialog).to_have_count(0)
    assert p.types("shops") == {"zip": "text", "start": "time"}
