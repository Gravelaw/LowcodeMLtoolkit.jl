"""What a report gives away: single rows and small groups stay out of the file, whichever door it leaves by."""
# ruff: noqa: F811  (page and workbench are fixtures)

import json
import random
import re

import polars as pl
import pytest
from playwright.sync_api import expect
from test_borders import borders_file
from test_ui import page, take_kind, workbench  # noqa: F401

import lowcodeml as lc
from lowcodeml import holds, report, report_page
from lowcodeml.cli import main
from lowcodeml.portable import PipelineError


def values_of(cells: dict, gone: set, wide: int, high: int, sides: tuple) -> dict:
    """Every value that each hidden cell can have, by trying all tables with the same totals."""
    order = sorted(gone)
    rows = {r: sum(cells[r, c] for c in range(wide) if (r, c) in gone) for r in range(high)}
    columns = {c: sum(cells[r, c] for r in range(high) if (r, c) in gone) for c in range(wide)}
    found = {c: set() for c in order}

    def go(i: int, rows: dict, columns: dict, so_far: list) -> None:
        if i == len(order):
            if not (sides[0] and any(rows.values())) and not (sides[1] and any(columns.values())):
                for cell, value in zip(order, so_far, strict=True):
                    found[cell].add(value)
            return
        r, c = order[i]
        most = min([rows[r]] * sides[0] + [columns[c]] * sides[1])
        for value in range(most + 1):
            go(i + 1, {**rows, r: rows[r] - value}, {**columns, c: columns[c] - value}, [*so_far, value])

    go(0, rows, columns, [])
    return found


def test_no_hidden_number_can_be_worked_out_from_the_totals():
    chance = random.Random(4)
    for turn in range(1000):
        both = turn % 2 == 0
        high, wide = (chance.randint(2, 3), chance.randint(2, 3)) if both else (1, chance.randint(2, 7))
        cells = {(r, c): chance.choice([0, 1, 2, 3, 6, 9]) for r in range(high) for c in range(wide)}
        small = {c for c, n in cells.items() if 0 < n < 5}
        sides = (True, both)
        gone = holds.to_hide(cells, small, sides)
        assert small <= gone
        told = holds.settled(cells, gone, sides)
        possible = values_of(cells, gone, wide, high, sides)
        assert told == {c for c, found in possible.items() if len(found) == 1}, (cells, gone)
        if told:  # nothing is left to hide behind, so every number of the table is gone
            assert all(cells[c] == 0 or c in gone for c in cells), (cells, gone)


@pytest.fixture
def staff(tmp_path):
    """600 people with an income that nobody else has. Three of them work in the branch island."""
    p = lc.create(tmp_path / "projects" / "staff")
    chance = random.Random(1)
    lines = ["id,branch,shift,income,age"]
    for i in range(600):
        branch = "island" if i < 3 else chance.choice(["north", "south", "west"])
        lines.append(f"{i},{branch},{chance.choice(['day', 'night'])},{income(i)},{20 + i % 40}")
    (tmp_path / "staff.csv").write_text("\n".join(lines))
    p.add(tmp_path / "staff.csv")
    return p


def income(i: int) -> str:
    if i < 3:
        return ("9123457.57", "9345671.71", "9567893.93")[i]
    return f"{1_000_000 + 3701 * i + (i * 7919 % 97) / 100:.2f}"


ASKED = [
    ("Everybody", "query", {"sql": "SELECT income, age FROM staff"}),
    (
        "Best paid",
        "query",
        {"sql": "SELECT branch, count(*) AS n, max(income) AS top FROM staff GROUP BY branch"},
    ),
    ("By branch", "summarize", {"table": "staff", "by": ["branch"], "value": "income", "how": "mean"}),
    ("Highest", "summarize", {"table": "staff", "by": ["branch"], "value": "income", "how": "max"}),
    ("Two labels", "summarize", {"table": "staff", "by": ["branch", "shift"]}),
    (
        "Overview",
        "describe_groups",
        {"table": "staff", "columns": ["income", "shift"], "group": "branch", "figures": "mean"},
    ),
    ("Test", "compare_groups", {"table": "staff", "value": "income", "group": "branch"}),
]
OF_ISLAND = ("9,345,672", "9345672", "9,345,674", "9,234,565", "9,456,783")  # its average, and its quartiles


def planted(page: str) -> list[str]:
    page = page[page.index("<body") :]
    return [
        *(
            v
            for v in map(income, range(600))
            if v in page
            or f"{float(v):,.2f}" in page
            or f"{float(v):,.1f}" in page
            or f"{float(v):,.0f}" in page
        ),
        *(v for v in OF_ISLAND if v in page),
    ]


def test_neither_single_rows_nor_a_small_group_leave_by_any_door(staff, tmp_path, capsys):
    for title, tool, asked in ASKED:
        staff.add_to_report(title, tool, **asked)
    marks = "".join(
        f'<circle cx="1" cy="1" r="2"><title>income: {income(i)}</title></circle>' for i in range(600)
    )
    picture = f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 9 9"><g>{marks}</g><text>{income(9)}</text></svg>'
    report.keep_finding(
        staff.store,
        "cloud",
        {
            **{"title": "Cloud", "table": "staff", "image": picture, "chart": {"kind": "scatter"}},
            "text": f"The highest is {income(1)}. They rise together.",
            "columns": [{"key": "income", "num": True}, {"key": "age", "num": True}],
            "rows": [{"income": float(income(i)), "age": 20} for i in range(500)],
        },
    )
    held = holds.holds(staff.store)
    said = "\n".join(held["said"])
    assert "8. Cloud: 600 single rows with 2 values each" in said
    assert "3. By branch: 1 group with fewer than 5 rows (island: 3)" in said
    assert len(held["undecided"]) == 8 and "safe" not in said

    out = tmp_path / "staff.html"
    with pytest.raises(PipelineError, match="--single-rows and --small-groups") as error:
        staff.report(out)
    assert error.value.code == "choose" and not out.exists()
    assert not planted(report_page.write_page(staff.store)), "undecided is left out"
    where = ["report", "-p", str(staff.store.path), "--out", str(out)]
    assert main([*where, "--single-rows", "hide", "--small-groups", "hide"]) == 0
    assert "left out" in capsys.readouterr().out
    page = out.read_text("utf-8")
    assert not planted(page)
    assert "The highest is" not in page and "They rise together." in page and page.count("<circle") == 600
    assert "left out of 8 results" in page
    assert main(where) == 0, "the saved choices count from now on"
    assert out.read_text("utf-8") == page

    staff.add_to_report("Later", "query", sql="SELECT income FROM staff WHERE age = 25")
    with pytest.raises(PipelineError, match=r"9\. Later"):
        staff.report(out)
    staff.report(out, single_rows="keep")
    assert len(planted(out.read_text("utf-8"))) == 15, "only the new one is kept"


def test_the_line_about_a_filter_hides_that_only_a_few_rows_are_left(tmp_path):
    lines = [f"{'island' if i < 3 else 'town'},{'yes' if i % 2 else 'no'},{i}" for i in range(600)]
    (tmp_path / "staff.csv").write_text("branch,left,pay\n" + "\n".join(lines))
    p = lc.create(tmp_path / "p")
    p.add(tmp_path / "staff.csv")
    few, more = ({"where": f'branch == "{b}"', "by": ["left"], "table": "staff"} for b in ("island", "town"))
    for asked in (few, more):
        p.add_to_report("By left", "summarize", value="pay", how="mean", **asked)
    first, second = (holds.without(f, {}, 5) for f in report.findings(p.store))
    assert first["scope"].startswith("fewer than 5 of 600 rows") and "3 of" not in str(first)
    assert second["scope"].startswith("597 of 600 rows")
    p.add_to_report("Overview", "describe_groups", columns=["pay"], table="staff", where='branch == "island"')
    p.add_to_report(
        "Link", "relate_columns", first="pay", second="left", table="staff", where='branch == "island"'
    )
    for found in report.findings(p.store)[2:]:
        left = str(holds.without(found, {"rows": "hide", "groups": "hide"}, 5) | {"created": "", "made": ""})
        assert not re.search(r"\b3 rows|'used': 3\b", left), left


def test_a_file_can_keep_everything(staff, tmp_path):
    staff.add_to_report("By branch", "summarize", table="staff", by=["branch"], value="income", how="mean")
    staff.report(tmp_path / "all.html", small_groups="keep")
    assert "9,345,674" in (tmp_path / "all.html").read_text("utf-8")
    assert staff.report(smallest=3)["holds"]["entries"] == [], "three rows are enough now"
    for wrong in ({"smallest": 2}, {"smallest": 21}, {"single_rows": "maybe"}):
        with pytest.raises(PipelineError):
            staff.report(**wrong)


def test_people_are_counted_where_a_column_names_them(tmp_path):
    p = lc.create(tmp_path / "projects" / "clinic")
    lines = [f"{'a' if i < 20 else f'p{i}'},{'rare' if i < 20 else 'usual'},{i}" for i in range(60)]
    (tmp_path / "visits.csv").write_text("\n".join(["patient,kind,score", *lines]))
    p.add(tmp_path / "visits.csv")
    p.roles("visits", patient="group")
    p.add_to_report("Kinds", "summarize", table="visits", by=["kind"], value="score", how="mean")
    found = holds.holds(p.store)["entries"][0]["groups"]["said"]
    assert found == "1 group with fewer than 5 different patient (rare: 1)"
    assert "hidden" in report_page.write_page(p.store)


def test_typed_values_and_sql_can_stay_out(staff, tmp_path):
    staff.steps("staff", [{"op": "filter", "formula": "income > 31234.5"}])
    staff.add_to_report("Shifts", "summarize", table="staff", by=["shift"], where="age > 27.125")
    staff.add_to_report(
        "Count", "query", sql="SELECT shift, count(*) AS n FROM staff WHERE age > 28.375 GROUP BY shift"
    )
    first = report_page.write_page(staff.store)
    assert all(typed in first for typed in ("31234.5", "27.125", "28.375"))
    staff.report(tmp_path / "out.html", steps="hide", sql="hide")
    page = (tmp_path / "out.html").read_text("utf-8")
    assert not [typed for typed in ("31234.5", "27.125", "28.375") if typed in page]
    assert "The values typed in the steps are left out." in page


@pytest.mark.parametrize(
    ("sql", "shape"),
    [
        ("SELECT shift, count(*) FROM staff GROUP BY shift", "lines"),
        ("SELECT upper(shift) AS s, avg(income), count(*) AS n FROM staff GROUP BY upper(shift)", "lines"),
        ("SELECT shift, avg(income) FROM staff GROUP BY shift", "rows"),
        ("SELECT income, 7 AS n FROM staff", "rows"),
        ("SELECT * FROM (SELECT shift, count(*) AS n FROM staff GROUP BY shift)", "rows"),
        ("SELECT income, count(*) OVER () AS n FROM staff", "rows"),
    ],
)
def test_a_query_counts_as_single_rows_unless_it_counts_them(staff, sql, shape):
    found = report.finding_of(staff.store, "query", {"sql": sql})
    assert holds._look(found, found)["shape"] == shape


def test_what_nobody_thought_of_counts_as_single_rows():
    new = {"columns": [{"key": "strange"}], "rows": [{"strange": 4}], "request": {"action": "new_thing"}}
    assert holds.of_result(new)["rows"]["count"] == 1
    assert holds.of_result({"image": "<svg><circle/></svg>"})["rows"]
    assert holds.of_result({"text": "Only words."}) == {"rows": None, "groups": None}
    left = holds.without(new, {}, 5)
    assert "rows" not in left and json.dumps(left).count("strange") == 0


def test_the_page_says_what_the_file_holds_before_it_is_saved(page, workbench, staff, tmp_path):
    staff.add_to_report("By branch", "summarize", table="staff", by=["branch"], value="income", how="mean")
    home = f"{workbench.split('#')[0]}#/staff"
    page.goto(workbench)
    expect(page.get_by_role("link", name="staff").first).to_be_visible()
    page.goto(f"{home}/explore?table=staff&q=chart")
    for name, choice in (("Across", "income"), ("Up", "age")):
        page.locator(f'label.field:has(> span:text-is("{name}")) > select').select_option(choice)
    take_kind(page, "scatter")
    expect(page.get_by_role("figure", name="age against income")).to_be_visible()
    expect(page.get_by_text("600 of 600 points drawn")).to_be_visible()
    page.wait_for_load_state("networkidle")  # the drawing before it had the same name
    cloud = page.locator(".chart-box").first
    cloud.get_by_role("button", name="Download").click()
    expect(cloud.get_by_text("Holds 600 single rows with 2 values each.")).to_be_visible()
    page.keyboard.press("Escape")
    cloud.get_by_role("button", name="Add to report").click()
    expect(page.get_by_text("Added to the report.")).to_be_visible()

    page.goto(f"{home}/report")
    page.get_by_role("button", name="Save as HTML").click()
    asked = page.get_by_role("dialog", name="What this file holds")
    expect(asked).to_contain_text("age against income: 600 single rows with 2 values each.")
    expect(asked).to_contain_text("By branch: 1 group with fewer than 5 rows (island: 3).")
    with page.expect_download() as saved:
        asked.get_by_role("button", name="Save the file").click()
    saved.value.save_as(tmp_path / "hidden.html")
    text = (tmp_path / "hidden.html").read_text("utf-8")
    assert not planted(text) and "hidden</td>" in text and "<svg viewBox" in text
    assert holds.holds(staff.store)["undecided"] == []

    page.get_by_role("button", name="Save as HTML").click()
    asked.get_by_label("age against income: 600 single rows").select_option("keep")
    asked.get_by_text("More choices").click()
    asked.get_by_label("Smallest group that is shown").fill("3")
    asked.get_by_label("Smallest group that is shown").press("Tab")
    expect(asked.get_by_text("By branch")).to_have_count(0)
    with page.expect_download() as saved:
        asked.get_by_role("button", name="Save the file").click()
    saved.value.save_as(tmp_path / "kept.html")
    text = (tmp_path / "kept.html").read_text("utf-8")
    assert len(planted(text)) > 500 and "9,345,674" in text


KINDS_TO_KEEP = [
    {"across": "branch", "up": "income", "kind": kind}
    for kind in ("box", "steps", "violin", "ridges", "strip", "swarm", "averages", "lollipop")
] + [
    {"across": "income", "kind": "curve"},
    {"across": "income", "kind": "cumulative"},
    {"across": "income", "up": "age", "kind": "contours"},
    {"across": "income", "up": "age", "kind": "trend"},
    {"across": "branch", "colour": "shift", "up": "income", "summary": "mean", "kind": "gaps"},
    {"across": "branch", "up": "income", "summary": "sum", "kind": "treemap"},
    {"across": "branch", "up": "income", "summary": "mean", "kind": "map"},
    {"across": "branch", "up": "income", "summary": "sum", "kind": "pie"},
    {"across": "branch", "kind": "donut"},
    {"across": "shift", "up": "income", "summary": "mean", "kind": "bars", "panels": "branch"},
    {"across": "shift", "up": "income", "kind": "box", "panels": "branch"},
]


def test_no_kind_of_chart_gives_away_what_is_left_out(page, workbench, staff, tmp_path):
    staff.add_borders(borders_file(tmp_path, places=["north", "south", "west", "island"]))
    page.goto(workbench)
    expect(page.get_by_role("link", name="staff").first).to_be_visible()
    for i, asked in enumerate(KINDS_TO_KEEP):
        saved = staff.save_chart(f"c{i}", {"table": "staff", "settings": asked})
        page.goto(f"{workbench.split('#')[0]}#/staff/explore?table=staff&chart={saved['id']}")
        page.reload()  # so that the drawing before it cannot be taken for this one
        chart = page.locator(".chart-box").first
        expect(chart.get_by_role("application")).to_be_visible(timeout=60_000)
        if asked["across"] != "branch" or "up" in asked:  # the first drawing without a saved chart
            expect(page.get_by_role("application", name=re.compile("income"))).to_be_visible(timeout=60_000)
        chart.get_by_role("button", name="Add to report").click()
        expect(page.get_by_text("Added to the report.")).to_be_visible()
        assert len(report.findings(staff.store)) == i + 1
    kept = report.findings(staff.store)
    assert [f["chart"]["kind"] for f in kept] == [a["kind"] for a in KINDS_TO_KEEP]
    held = {e["id"]: e for e in holds.holds(staff.store)["entries"]}
    for f in kept:
        kind = f["chart"]["kind"]
        found = held.get(f["id"], {})
        if kind in ("strip", "swarm", "box", "steps", "trend"):
            assert found["rows"], kind
        if f["chart"].get("across") == "branch" or f["chart"].get("panels"):
            assert found["groups"] or kind == "treemap", kind
    holds.choose(staff.store, rows="hide", groups="hide")
    for f in kept:
        left = holds.without(f, {"rows": "hide", "groups": "hide"}, 5)
        told = planted("<body" + json.dumps(left))
        # The middle value of an odd number of rows is the value of one of them. Nothing else may be.
        assert len(told) <= 9, (f["chart"], told)
        assert not {*map(income, range(3)), *OF_ISLAND} & set(told), (f["chart"], told)


def test_a_column_that_one_person_has_a_value_in_is_held_back(tmp_path):
    """The rows are many, and still 64,738 is what one patient has."""
    rows = [
        {
            "patient": f"P{i // 2}",
            "left": "yn"[i % 4 // 2],
            "age": 20 + i % 50,
            "lab": 64738.0 if i < 2 else None,
        }
        for i in range(400)
    ]
    pl.DataFrame(rows, infer_schema_length=None).write_csv(tmp_path / "staff.csv")
    p = lc.create(tmp_path / "p")
    p.add(tmp_path / "staff.csv", "staff")
    p.roles("staff", patient="group")
    p.add_to_report("", "describe_groups", table="staff", columns=["age", "lab"], one_row="all")
    [entry] = holds.holds(p.store)["entries"]
    assert "lab in all rows: 1" in entry["groups"]["said"]
    [kept] = report.findings(p.store)
    text = json.dumps(holds.without(kept, {"rows": "hide", "groups": "hide"}, 5))
    assert "64,738" not in text and "64738" not in text
    assert "45" in text or "44" in text, "what enough people have stays"
