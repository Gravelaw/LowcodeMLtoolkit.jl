"""Numbers, captions and descriptions of a report: alike on the page, in the file and on the command line."""
# ruff: noqa: F811  (page is a fixture)

import json
import random
import re
from pathlib import Path

import pytest
from playwright.sync_api import expect
from test_charts import KINDS as DRAWINGS
from test_charts import show, strict  # noqa: F401
from test_ui import page, workbench  # noqa: F401

import lowcodeml as lc
from lowcodeml import captions, report
from lowcodeml.cli import main
from lowcodeml.words import num, precision

AXE = (Path(__file__).parent / "assets" / "axe.min.js").read_text("utf-8")
PICTURE = '<svg viewBox="0 0 9 9"><rect width="3" height="3"/></svg>'


def faults(page, where="document") -> list[str]:
    """What axe-core finds, under all its rules, once nothing moves or fades any more."""
    page.evaluate("Promise.all(document.getAnimations().map((a) => a.finished.catch(() => null)))")
    page.evaluate(AXE)
    found = page.evaluate(f"axe.run({where}, {{resultTypes: ['violations']}})")
    return [f"{v['id']}: {n['html'][:300]}" for v in found["violations"] for n in v["nodes"]]


def column(key, label=None, **more):
    return {"key": key, "label": label or key, **more}


@pytest.fixture
def kept(split):
    """One result of each kind: a picture with numbers, numbers alone, words alone, and one with parts."""
    split.add_to_report("Income by left", "compare_groups", table="people", value="income", group="left")
    split.add_to_report("By city", "summarize", table="people", by=["city"], value="income", how="mean")
    split.add_to_report("Both", "summarize", table="people", by=["city", "left"])
    split.add_to_report("Groups", "describe_groups", table="people", columns=["income", "age"], group="left")
    key = report.findings(split.store)[1]["id"]
    report.add_picture(split.store, key, PICTURE)
    return split


def test_figures_and_tables_are_counted_and_described(kept, tmp_path, capsys):
    about = [f["about"] for f in kept.report()["results"]]
    assert about[0] == [{}]
    assert about[1][0]["figure"] == "Figure 1" and about[1][0]["table"] == "Table 1"
    assert about[1][0]["caption"] == "The numbers behind Figure 1."
    assert re.fullmatch(
        r"Bar chart of mean of income by city, \d lines of numbers, 320 rows\.( .+)?", about[1][0]["alt"]
    ), about[1][0]["alt"]
    assert about[2] == [{"table": "Table 2", "caption": "Rows for each city and left."}]
    assert about[3][0]["caption"] == "The groups beside each other, one line for each column."

    out = tmp_path / "r.html"
    kept.report(out, single_rows="keep", small_groups="keep")
    text = out.read_text("utf-8")
    assert f'aria-label="{about[1][0]["alt"]}"' in text
    assert "<figcaption><b>Figure 1.</b> Bar chart of mean of income by city, 320 rows.</figcaption>" in text
    tables = re.findall(r"<table.*?</table>", text, re.S)
    assert tables and all("<caption>" in t for t in tables)
    assert main(["report", "-p", str(kept.store.path)]) == 0
    assert f"Figure 1. {about[1][0]['alt']}" in capsys.readouterr().out


def test_a_sentence_of_your_own_takes_the_place_and_goes_again(kept):
    key = report.findings(kept.store)[1]["id"]
    before = kept.report()["results"][1]["about"][0]
    report.caption_on(kept.store, key, " Oslo pays most. ")
    now = kept.report()["results"][1]["about"][0]
    assert now["about"] == "Oslo pays most." and now["caption"] == before["caption"]
    assert now["alt"].startswith("Bar chart of ") and now["alt"].endswith("Oslo pays most.")
    report.caption_on(kept.store, key, "")
    assert kept.report()["results"][1]["about"][0] == before
    with pytest.raises(lc.PipelineError, match="no longer"):
        report.caption_on(kept.store, key, "x", part=3)


def test_a_picture_without_a_sentence_gets_no_message():
    bare = {
        "title": "T",
        "kind": "Heatmap",
        "columns": [column("a"), column("b", num=True)],
        "rows": [{"a": 1}],
    }
    assert captions.describe(bare) == "Heatmap of b by a, 1 line of numbers."
    assert captions.describe({"title": "T", "image": PICTURE}) == "Chart."
    said = {**bare, "text": "Rome leads, 3.5 ahead of Oslo. It may be chance."}
    assert captions.describe(said).endswith("numbers. Rome leads, 3.5 ahead of Oslo.")


@pytest.mark.parametrize(
    ("p", "text"),
    [
        *((0.0005, "< 0.001"), (0.0012, "0.001"), (0.0312, "0.03"), (0.0496, "0.050"), (0.0532, "0.053")),
        *((0.6, "0.60"), (0.999, "> 0.99"), (None, "–")),
    ],
)
def test_p_values_of_a_paper(p, text):
    assert captions.p_paper(p) == text


def test_the_paper_style_writes_counts_ranges_and_p():
    columns = [column("name"), column("mean", "Mean", num=True), column("sd", "SD", num=True)]
    columns += [column("low", "95% from", num=True), column("high", "to", num=True), column("p", num=True)]
    heads, rows = captions.paper_table(
        columns, [{"name": "a", "mean": 12.345, "sd": 2.5, "low": 11.0, "high": 13.5, "p": 0.00001}]
    )
    assert [c["label"] for c in heads] == ["name", "Mean (SD)", "95% range", "p"]
    assert [rows[0][c["key"]] for c in heads] == ["a", "12.35 (2.5)", "11 to 13.5", "< 0.001"]
    heads, rows = captions.paper_table(
        [column("column"), column("g0", "a (48)")], [{"column": "x", "g0": "12 (25.0%)"}]
    )
    assert rows[0]["g0"] == "12 of 48 (25%)"
    assert captions.paper_text("They differ (p = 0.0312, adjusted p < 0.0001).") == (
        "They differ (P = 0.03, adjusted P < 0.001)."
    )


def test_shares_of_few_rows_show_their_counts_in_both_styles():
    columns = [column("row"), column("c0"), column("total", num=True)]
    shares = [{"row": "a", "c0": "25.0%", "total": 12}, {"row": "b", "c0": "50.0%", "total": 400}]
    counts = [{"row": "a", "c0": 3, "total": 12}, {"row": "b", "c0": 200, "total": 400}]
    plain = captions.with_counts(columns, shares, counts, paper=False)
    assert [r["c0"] for r in plain] == ["3 of 12 (25.0%)", "50.0%"]
    paper = captions.with_counts(columns, shares, counts, paper=True)
    assert [r["c0"] for r in paper] == ["3 of 12 (25%)", "200 of 400 (50%)"]


def test_the_style_is_kept_and_checked(kept, tmp_path):
    kept.report(tmp_path / "a.html", style="paper", single_rows="keep", small_groups="keep")
    assert report.words(kept.store)["style"] == "paper"
    assert " (p = " not in (text := (tmp_path / "a.html").read_text("utf-8")) and re.search(
        r"P (=|&lt;) 0\.", text
    )
    with pytest.raises(lc.PipelineError, match="plain, paper"):
        kept.report(style="fancy")


def test_a_thousand_numbers_are_written_alike_in_the_page_and_in_python(page, workbench):
    chance = random.Random(4)
    values = [chance.choice([-1, 1]) * 10 ** chance.uniform(-7, 12) for _ in range(800)]
    values += [chance.randint(-(10**12), 10**12) for _ in range(100)]
    values += [round(chance.uniform(-2000, 2000), chance.randint(0, 3)) for _ in range(100)]
    values += [0, 0.0, 1e9, 12.5, 1234.25, 99999.95, 0.0001, True, False, None, ""]
    page.goto(workbench)
    written = page.evaluate(
        "async (text) => { const c = await import('/core.js'); return JSON.parse(text).map((v) => c.num(v)); }",
        json.dumps(values),
    )
    assert [(v, num(v)) for v in values] == [(v, w) for v, w in zip(values, written, strict=True)]
    column = [2140549626, 2.0565e9 + 0.25, -3.5e9, 12.5, None]
    said = page.evaluate(
        "async (v) => { const c = await import('/core.js'); return v.map(c.precision(v, 'views')); }", column
    )
    assert said == [precision(column, "views")(v) for v in column]
    assert said[:4] == ["2,140,549,626", "2,056,500,000", "-3,500,000,000", "12.5"]


def test_a_wide_table_of_a_file_moves_without_a_mouse(page, kept, tmp_path):
    many = ", ".join(f"avg(income) AS an_average_with_a_long_name_{i}" for i in range(12))
    kept.add_to_report("Wide", "query", sql=f"SELECT city, count(*) AS n, {many} FROM people GROUP BY city")
    kept.report(tmp_path / "r.html")
    page.set_viewport_size({"width": 360, "height": 740})
    page.goto((tmp_path / "r.html").as_uri())
    assert page.locator(".wide").last.evaluate("(b) => b.scrollWidth > b.clientWidth")
    assert faults(page) == []


def test_every_drawing_says_more_than_its_title(page, strict, show):
    for name, code in DRAWINGS.items():
        show(code)
        said = page.evaluate("svg.getAttribute('aria-label')")
        assert re.fullmatch(r"[A-Z\d][\w %]+ of b by First, one, 1 line of numbers\.", said), (name, said)
        assert faults(page, '".chart-box"') == []


def test_the_page_and_its_file_have_captions_and_no_faults(page, workbench, tmp_path):
    csv = tmp_path / "staff.csv"
    csv.write_text(
        "city,pay\n" + "\n".join(f"{'Rome' if i % 3 else 'Oslo'},{i * 17 % 90}" for i in range(90))
    )
    p = lc.create(tmp_path / "projects" / "team")
    p.add(csv, name="staff")
    p.add_to_report("Pay", "summarize", table="staff", by=["city"], value="pay", how="mean")
    p.add_to_report("Rows", "summarize", table="staff", by=["city"])
    page.goto(workbench)
    page.goto(f"{page.url.split('#')[0]}#/team/report")
    expect(page.get_by_text("Figure 2.")).to_be_visible()
    expect(
        page.get_by_role("img", name="Bar chart of mean of pay by city, 2 lines of numbers, 90 rows.")
    ).to_be_visible()
    page.get_by_role("button", name="Change the caption of Figure 1").click()
    page.get_by_label("Caption of Figure 1").fill("Rome and Oslo pay alike.")
    page.get_by_role("button", name="Save the caption").click()
    expect(page.get_by_text("Figure 1. Rome and Oslo pay alike.")).to_be_visible()
    expect(page.get_by_role("button", name="Change the caption of Figure 1")).to_be_focused()
    page.get_by_label("Numbers in the file").select_option("paper")
    expect(page.get_by_text("Saved.")).to_be_visible()
    assert faults(page, '"#main"') == []
    page.get_by_role("button", name="Save as HTML").click()
    with page.expect_download() as got:
        page.get_by_role("dialog").get_by_role("button", name="Save the file").click()
    got.value.save_as(tmp_path / "r.html")
    page.goto((tmp_path / "r.html").as_uri())
    expect(page.get_by_text("Figure 1. Rome and Oslo pay alike.")).to_be_visible()
    assert faults(page) == []
