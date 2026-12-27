"""The report from every door: one list of results, one file, however it was asked for."""
# ruff: noqa: F811  (page is a fixture and the usual name of the written file)

import json
import re
import shutil
import subprocess
from html import escape
from html.parser import HTMLParser

import pytest
from test_ui import page  # noqa: F401

import lowcodeml as lc
from lowcodeml import report, report_page
from lowcodeml.cli import main
from lowcodeml.portable import PipelineError
from lowcodeml.words import num, pct, precision


@pytest.mark.parametrize(
    ("value", "text"),
    [
        *((None, "–"), (3, "3"), (1234567, "1,234,567"), (0.123456, "0.1235"), (999.96, "1,000")),
        *((1234.56, "1,234.6"), (123456.7, "123,457"), (0.00001234, "1.23e-5"), (2.0, "2"), (-0.5, "-0.5")),
        *((float("nan"), "–"), (1234.25, "1,234.3"), (12.5, "12.5")),
    ],
)
def test_numbers_are_written_as_in_the_browser(value, text):
    assert num(value) == text


def test_shares_and_columns_are_written_as_in_the_browser():
    assert (pct(0.0625), pct(0.5, 0), pct(None)) == ("6.3%", "50%", "–")
    assert precision([0.5, 12.25], "score")(0.5) == "0.50"
    assert precision([2024, 2025], "yr")(2024) == "2024"
    assert precision([10234], "customer_id")(10234) == "10234"
    assert precision([10234], "rows")(10234) == "10,234"


@pytest.fixture
def kept(split):
    split.add_to_report("Income by left", "compare_groups", table="people", value="income", group="left")
    split.add_to_report("Cities", "summarize", "Oslo leads", table="people", by=["city"])
    split.add_to_report("One <b>", "query", sql="SELECT city, age FROM people ORDER BY age LIMIT 20")
    return split


class Outline(HTMLParser):
    def __init__(self, page: str):
        super().__init__()
        self.tags, self.links = [], []
        self.feed(page)

    def handle_starttag(self, tag, attrs):
        self.tags.append(tag)
        self.links += [v for k, v in attrs if k in ("href", "src")]


def test_a_result_remembers_its_request(kept):
    asked = [f["request"] for f in report.findings(kept.store)]
    assert asked[0] == {
        "action": "compare_groups",
        "params": {"table": "people", "value": "income", "group": "left"},
    }
    assert asked[2]["params"]["sql"].startswith("SELECT city")
    report.keep_finding(kept.store, "old", {"title": "SQL", "query": True, "code": "SELECT 1"})
    assert report.findings(kept.store)[-1]["request"] == {"action": "query", "params": {"sql": "SELECT 1"}}
    again = kept.add_to_report("Cities", "summarize", "Oslo leads", table="people", by=["city"])
    assert again["again"]


def test_the_file_is_the_same_from_every_door(kept, tmp_path, capsys):
    out = tmp_path / "march.html"
    said = kept.report(out, title="March", summary="All is well", single_rows="keep", small_groups="keep")
    python = out.read_text("utf-8")
    assert said["file"] == str(out) and len(said["results"]) == 3
    assert main(["report", "-p", str(kept.store.path), "--out", str(tmp_path / "again.html")]) == 0
    assert (tmp_path / "again.html").read_text("utf-8") == python == report_page.write_page(kept.store)

    page = Outline(python)
    assert page.links == ["#result-1", "#result-2", "#result-3", "#how", "#data"], (
        "nothing is read from elsewhere"
    )
    assert page.tags.count("section") == 5 and page.tags.count("script") == 1
    for text in (
        escape(report.findings(kept.store)[0]["text"], quote=False),
        "One &lt;b&gt;",
        "Oslo leads",
        "All is well",
    ):
        assert text in python
    capsys.readouterr()
    assert main(["report", "-p", str(kept.store.path), "--order", "2,1,3"]) == 0
    assert re.search(r"1  Cities\n(?: {5}.*\n)+ +2  Income by left", capsys.readouterr().out)
    with pytest.raises(PipelineError, match=r"\.html"):
        kept.report(tmp_path / "march.pdf")
    with pytest.raises(PipelineError, match="every number"):
        kept.report(order=[1, 1, 2])


def test_an_edit_of_an_outdated_report_is_refused(kept):
    ids = [f["id"] for f in report.findings(kept.store)]
    report.put_in_order(kept.store, [ids[1], ids[0], ids[2]], ids)
    with pytest.raises(PipelineError, match="changed in the meantime") as error:
        report.put_in_order(kept.store, ids[::-1], ids)
    assert error.value.code == "stale"
    report.comment_on(kept.store, ids[0], "First", before="")
    with pytest.raises(PipelineError, match="First") as error:
        report.comment_on(kept.store, ids[0], "Second", before="")
    assert (error.value.code, error.value.details) == ("stale", [{"now": "First"}])
    report.save_words(kept.store, title="A", before={"title": ""})
    with pytest.raises(PipelineError, match="now says"):
        report.save_words(kept.store, title="B", before={"title": ""})
    said = report.save_words(kept.store, summary="S", before={"summary": ""})
    assert said.pop("summary_at") and said == {"title": "A", "summary": "S"}


def test_scores_importance_and_groups_can_be_added(split):
    split.train("logistic")
    split.train("logistic", params={"C": 0.1})
    split.add_to_report("Scores", "compare_runs", runs=["0001", "0002"])
    split.add_to_report("Why", "importance", run="0001")
    groups = split.find_groups("people", 2)
    split.add_to_report("Alike", "find_groups", run=groups["id"])
    scores, why, alike = report.findings(split.store)
    run = split.runs()[0]
    metric = next(iter(split.compare("0001", "0002")["runs"][0]["score"]))
    assert metric == "mean" and scores["rows"][0]["mean"] in [v["mean"] for v in run["summary"].values()]
    assert why["draw"]["value"] == "shuffled" and len(alike["rows"]) == 2
    assert all(f.get("image") is None for f in (scores, why, alike))
    page = report_page.write_page(split.store)
    assert num(scores["rows"][0]["mean"])[:4] in page
    with pytest.raises(PipelineError, match="did not look for groups"):
        split.add_to_report("No", "find_groups", run="0001")


def test_only_shapes_of_a_drawing_get_into_the_file():
    bad = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 9 9" onload="x()"><script>x()</script>'
        '<a href="http://evil">no</a><rect fill="url(http://evil)" width="3"/><text>a &lt; b</text></svg>'
    )
    svg = report_page.drawing(bad, 'Say "hi"')
    assert svg == (
        '<svg viewBox="0 0 9 9" role="img" aria-label="Say &quot;hi&quot;" class="kept">'
        '<rect width="3"></rect><text>a &lt; b</text></svg>'
    )
    for wrong in (None, "no xml", "<g/>", '<!DOCTYPE svg [<!ENTITY a "b">]><svg>&a;</svg>'):
        assert report_page.drawing(wrong, "x") == ""


def test_the_picture_of_a_page_is_kept_once(kept):
    key = report.findings(kept.store)[1]["id"]
    for image in ("<svg>1</svg>", "<svg>2</svg>"):
        report.add_picture(kept.store, key, image)
    found = report.findings(kept.store)[1]
    assert found["image"] == "<svg>1</svg>" and found["note"].startswith("The bars show rows")
    assert json.dumps(found)


def test_each_result_names_the_file_it_came_from(tmp_path):
    p = lc.create(tmp_path / "p")
    for name, more in (("t.csv", 0), ("t2.csv", 100)):
        (tmp_path / name).write_text("city,age\n" + "\n".join(f"{'AB'[i % 2]},{i + more}" for i in range(30)))
    p.add(tmp_path / "t.csv", name="t")
    p.add_to_report("Ages", "summarize", table="t", by=["city"], value="age", how="mean")
    old = p.store.path / "findings.json"
    p.add(tmp_path / "t2.csv", name="t")
    page = report_page.write_page(p.store)
    made = json.loads(old.read_text("utf-8"))[0]["made"]["t"]
    assert "Table t with 30 rows from t.csv, without cleaning steps" in page
    data = page[page.index('id="data"') :]
    assert made["sha256"] in data and data.index("t2.csv") < data.index("t.csv")
    assert "earlier, for result 1" in data and ">now<" in data
    p.add_to_report("Ages now", "summarize", table="t", by=["city"], value="age", how="mean")
    assert "Table t with 30 rows from t2.csv" in report_page.write_page(p.store)


def test_folded_tables_and_code_are_printed(tmp_path, page):
    p = lc.create(tmp_path / "p")
    (tmp_path / "t.csv").write_text("name,age\n" + "\n".join(f"person{i},{i}" for i in range(84)))
    p.add(tmp_path / "t.csv")
    p.add_to_report("All", "query", sql="SELECT name, age FROM t ORDER BY age")
    p.report(tmp_path / "r.html", single_rows="keep")
    page.goto((tmp_path / "r.html").as_uri())
    last, code = page.get_by_text("person83"), page.locator("pre")
    seen = "e => e.checkVisibility()"
    assert not last.evaluate(seen) and not code.evaluate(seen), "folded on the screen"
    page.emulate_media(media="print")
    assert last.evaluate(seen) and code.evaluate(seen)
    if shutil.which("pdftotext"):
        page.pdf(path=tmp_path / "r.pdf")
        read = ["pdftotext", str(tmp_path / "r.pdf"), "-"]
        text = subprocess.run(read, capture_output=True, text=True, check=True).stdout
        assert "person83" in text and "ORDER BY age" in text
