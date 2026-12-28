"""A report that can be written, kept right, sent and repeated: headings, own text, updates, saved files, how it was
done, the folder to repeat it, and several reports in one project."""

import json
import re
from html import escape

import lightgbm as lgb
import polars as pl
import pytest
from conftest import people

import lowcodeml as lc
from lowcodeml import actions, blocks, editions, figures, methods, pack, renewal, report, report_page, several
from lowcodeml.cli import main
from lowcodeml.portable import PipelineError
from lowcodeml.testlog import test_log as tests_of
from lowcodeml.training import get_run


@pytest.fixture
def written(project, csv):
    """A report with a test and a table of averages."""
    project.add_to_report("Income by left", "compare_groups", table="people", value="income", group="left")
    project.add_to_report("Cities", "summarize", table="people", by=["city"], value="income", how="mean")
    return project


def other_rows(project, csv, rows=500, seed=9):
    """The table is replaced by a file with other people."""
    people(rows, seed=seed).write_csv(csv)
    project.add(csv, name="people")


def page_of(project, tmp_path, **options):
    project.report(tmp_path / "out.html", single_rows="keep", small_groups="keep", **options)
    return (tmp_path / "out.html").read_text(encoding="utf-8")


def without_day(html):
    return re.sub(r"\d{1,2} \w+ \d{4}, made with", "", html)


# ---- headings, texts and numbers


def test_a_text_is_shown_as_letters_and_numbers_come_from_the_result(written, tmp_path):
    r = written.report()
    name, said = next((n, s) for n, s in r.numbers()["1"].items() if n == "p")
    r.heading("Who <leaves>")
    letter = r.text(
        f"See <script>alert(1)</script> and {{1: {name}}}.\n\n- **one**\n- [two](https://example.org)"
    )
    html = page_of(written, tmp_path)
    assert (
        "<script>alert(1)" not in html and "&lt;script&gt;alert(1)" in html and "Who &lt;leaves&gt;" in html
    )
    assert (
        f"and {escape(said)}.</p>" in html
        and "<li><b>one</b></li>" in html
        and 'href="https://example.org"' in html
    )
    assert [e["ref"] for e in r["entries"]] == ["1", "2", "a", letter]


@pytest.mark.parametrize("link", ["javascript:alert(1)", "data:text/html,x", "file:///etc/passwd", " //x"])
def test_only_web_and_mail_addresses_become_links(link):
    assert "<a " not in blocks.html(blocks.parsed(f"[here]({link})", {}))


def test_a_number_that_no_result_has_is_refused_with_near_names(written):
    with pytest.raises(PipelineError, match=r"No result has a number “Oslo, meen”.*There is, for example"):
        written.report().text("It is {Oslo, meen}.")


def test_an_assistant_may_not_type_a_number(written):
    with pytest.raises(PipelineError, match="You typed the number 38,900"):
        report.write_block(written.store, "text", "People earn 38,900.", assistant=True)
    report.write_block(
        written.store, "text", "It is {1: p}. See [this](https://example.org/2024).", assistant=True
    )


def test_a_number_goes_when_its_result_goes(written):
    r = written.report()
    r.text("The chance is {1: p}.")
    r.remove(1)
    [text] = [e for e in report.shown(written.store) if "block" in e]
    assert text["plain"] == f"The chance is {blocks.REMOVED}." and text["gone"]


def test_two_people_do_not_overwrite_each_other(written):
    done = report.write_block(written.store, "text", "First")
    report.write_block(written.store, "text", "Second", key=done["id"], before="First")
    with pytest.raises(PipelineError) as refused:
        report.write_block(written.store, "text", "Third", key=done["id"], before="First")
    assert refused.value.code == "stale"


# ---- updates


def test_after_an_update_the_text_has_the_new_numbers(written, csv, tmp_path):
    r = written.report()
    names = r.numbers()
    city = next(n for n in names["2"] if n.startswith("Oslo"))
    r.text(f"Oslo earns {{2: {city}}}, with p {{1: p}}.")
    r.text("Nothing here follows.")
    before = page_of(written, tmp_path)
    other_rows(written, csv)
    done = r.update()
    assert [u["place"] for u in done["updated"]] == [1, 2] and not done["stayed"]
    assert all(u["shown"] for u in done["updated"])
    r.take()
    names = r.numbers()
    text, plain = [e for e in report.shown(written.store) if "block" in e]
    assert text["plain"] == f"Oslo earns {names['2'][city]}, with p {names['1']['p']}."
    assert plain["outdated"] and "outdated" not in text
    after = page_of(written, tmp_path)
    assert escape(text["plain"]) in after and after != before and "Written before the last update" in after


def test_keeping_the_old_result_leaves_the_file_as_it_was(written, csv, tmp_path):
    other_rows(written, csv)
    before = page_of(written, tmp_path)
    r = written.report()
    r.update([2])
    assert without_day(page_of(written, tmp_path)) == without_day(before)  # preparing alone changes nothing
    r.keep_old()
    assert without_day(page_of(written, tmp_path)) == without_day(before)
    with pytest.raises(PipelineError, match="There is no update"):
        r.take()


def test_an_update_on_the_same_rows_changes_no_number(written):
    r = written.report()
    done = r.update([1, 2])
    assert [u["changed"] for u in done["updated"]] == [0, 0]
    assert done["updated"][0]["shown"] == ["No number has changed."]
    numbers = r.numbers()
    r.take()
    assert r.numbers() == numbers


def test_a_test_that_is_repeated_counts(written, csv):
    count = len(tests_of(written.store))
    other_rows(written, csv)
    written.report().update([1])
    assert len(tests_of(written.store)) == count + 1


def test_a_result_that_cannot_be_updated_says_why(written, csv):
    report.keep_finding(written.store, "old", {"title": "Old", "table": "people", "text": "x"})
    report.change_one(written.store, "old", lambda f: f.pop("request", None))
    [stayed] = written.report().update([3])["stayed"]
    assert "before the program noted what was asked" in stayed["why"]


def test_comments_and_captions_survive_an_update(written, csv):
    key = report.findings(written.store)[1]["id"]
    report.comment_on(written.store, key, "Look at Oslo")
    report.caption_on(written.store, key, "Oslo leads.")
    other_rows(written, csv)
    r = written.report()
    r.update([2])
    r.take()
    now = report.findings(written.store)[1]
    assert (now["id"], now["comment"], now["caption"], now["title"]) == (
        key,
        "Look at Oslo",
        "Oslo leads.",
        "Cities",
    )
    assert next(e for e in report.shown(written.store) if e["id"] == key)["outdated"]


def test_former_numbers_only_when_wanted(written, csv, tmp_path):
    old = written.report().numbers()["1"]["p"]
    other_rows(written, csv)
    written.report().update([1])
    written.report().take()
    assert "Numbers before the update" not in page_of(written, tmp_path)
    shown = page_of(written, tmp_path, former_numbers="show")
    assert "Numbers before the update" in shown and escape(old) in shown


def test_factors_are_compared_with_the_same_label_as_before(project, csv):
    """Another label can be the most common one by now, and then every number would mean something else."""
    project.add_to_report("Why", "regression", table="people", outcome="income", factors=["city"])
    [was] = report.findings(project.store)
    df = people(400)
    city = was["answer"]["references"]["city"]
    more = df.filter(pl.col("city") != city).head(200).with_columns(pl.col("id") + 1000)
    pl.concat([df, more]).write_csv(csv)
    project.add(csv, name="people")
    assert not project.report().update()["stayed"]
    project.report().take()
    [now] = report.findings(project.store)
    assert now["answer"]["references"] == was["answer"]["references"]


def test_differences_say_whether_chance_explains_them():
    old = [
        {"name": "a", "value": 10.0, "said": "10", "low": 8.0, "high": 12.0},
        {"name": "b", "value": 1, "said": "1"},
    ]
    new = [
        {"name": "a", "value": 11.0, "said": "11", "low": 9.0, "high": 13.0},
        {"name": "b", "value": 2, "said": "2"},
    ]
    assert [figures.in_words(d) for d in figures.differences(old, new)] == [
        "A: 11, was 10. Same within chance.",
        "B: 2, was 1.",
    ]


# ---- how it was done


def lines(found, key):
    return " ".join(line["text"] for p in found["parts"] if p["key"] == key for line in p["lines"])


def test_every_sentence_has_a_record_and_goes_with_it(split):
    run = split.train("logistic")
    split.add_to_report("Run", "summary", run=run["id"])
    split.add_to_report("Income", "compare_groups", table="people", value="income", group="left")
    found = split.report().methods()
    assert all(line["text"] and line["from"] for p in found["parts"] for line in p["lines"])
    assert f"Run {run['id']}" in lines(found, "model") and "people.csv" in lines(found, "source")
    kept = report.findings(split.store)
    report.drop(split.store, next(f["id"] for f in kept if f.get("run") or f["title"] == "Run"))
    assert not lines(split.report().methods(), "model")


def test_the_methods_of_a_paper_name_what_nobody_recorded(written, tmp_path):
    r = written.report()
    asked = {g["key"] for p in r.methods("paper")["parts"] for g in p["gaps"]}
    assert {"collected", "level", "planned"} <= asked <= set(methods.GAPS)
    r.methods(answers={"collected": "By <phone>"})
    html = page_of(written, tmp_path)
    assert "By &lt;phone&gt;" in html and "How this was done" in html
    assert "collected" not in {g["key"] for p in r.methods()["parts"] for g in p["gaps"]}


def test_the_number_of_tests_cannot_be_left_out(written, tmp_path):
    written.report().methods(leave_out=list(methods.PARTS))
    assert "1 statistical test was run in this project" in page_of(written, tmp_path)


# ---- saved files


def test_a_saved_file_opens_after_its_table_is_gone(written, tmp_path):
    page_of(written, tmp_path)
    page_of(written, tmp_path)
    [one] = written.report().editions()  # the same file again is no second one
    actions.remove_table(written.store, "people")
    html = editions.page(written.store, one["number"]).read_text(encoding="utf-8")
    assert "Income by left" in html and one["files"][0]["file"] == "people.csv" and one["results"] == 2


def test_a_group_that_was_shown_before_is_named(written, tmp_path):
    page_of(written, tmp_path)
    written.report(smallest=20, small_groups="hide", single_rows="hide")
    few = written.query("SELECT city, count(*) n FROM people GROUP BY city")
    if few["n"].min() < 20:
        assert "showed" in " ".join(editions.warnings(written.store))


# ---- the folder to repeat it


def test_the_folder_repeats_every_number_and_refuses_another_file(written, csv, tmp_path):
    done = written.report().pack(tmp_path / "pack")
    assert done["results"] == 2 and not any(
        p.suffix in (".csv", ".parquet") for p in (tmp_path / "pack").rglob("*")
    )
    found = pack.repeat(tmp_path / "pack", csv.parent)
    assert found["ok"] and found["same"] == found["numbers"] > 5
    people(400, seed=3).write_csv(csv)
    with pytest.raises(PipelineError, match=r"people\.csv is not the file"):
        pack.repeat(tmp_path / "pack", csv.parent)


def test_an_older_random_forest_is_named_as_the_reason(tmp_path, monkeypatch):
    """Forests hardly used labels before 2026-12-27, and the version of the program is still the same."""
    booster = lgb.Booster

    def before(params=None, *given, **more):
        old = {k: v for k, v in (params or {}).items() if k not in ("min_data_per_group", "cat_smooth")}
        return booster(old or None, *given, **more)

    few = {"n_estimators": 20}
    shops = [f"shop {(7 * i) % 12}" for i in range(300)]  # with up to four labels nothing changed
    costs = [int(shop[5:]) % 5 + (i % 11) / 10 for i, shop in enumerate(shops)]
    (tmp_path / "files").mkdir()
    pl.DataFrame({"shop": shops, "cost": costs}).write_csv(tmp_path / "files" / "costs.csv")
    project = lc.create(tmp_path / "p", task="regression")
    project.add(tmp_path / "files" / "costs.csv")
    project.roles("costs", cost="target")
    project.split("costs")
    with monkeypatch.context() as then:
        then.setattr(lgb, "Booster", before)
        old = project.train("random_forest", params=few)
    engine = project.store.path / "runs" / old["id"] / "portable.py"
    engine.write_text(engine.read_text("utf-8").replace('"min_data_per_group"', '"other"'), "utf-8")
    today = project.train("random_forest", params=few, seed=7)
    for run, name in ((today, "today"), (old, "older")):
        project.add_to_report(name, "summary", run=run["id"])
        project.report().pack(tmp_path / name)
    found = pack.repeat(tmp_path / "today", tmp_path / "files")
    assert found["ok"] and not any("forest" in n for n in found["notes"])
    found = pack.repeat(tmp_path / "older", tmp_path / "files")
    [said] = [n for n in found["notes"] if "forest" in n]
    assert not found["ok"] and said.startswith(f"Run {old['id']} has a random forest.")
    assert said in pack.in_words(found)


# ---- several reports


def test_one_update_reaches_every_report(written, csv):
    r = written.report()
    r.text("Only here first")
    r.copy("For the board")
    r.rewrite("a", "Only for the board")
    other_rows(written, csv)
    r.update()
    r.take()
    board = r.numbers()
    r.open("1")
    assert r.numbers() == board and "Only here first" in [e.get("text") for e in r["entries"]]
    r.delete("For the board")
    assert len(r["reports"]) == 1 and len(r["results"]) == 2


def test_an_empty_report_shares_nothing(written):
    r = written.report()
    r.copy("New", results=False)
    assert not r["results"]
    written.add_to_report("Ages", "summarize", table="people", by=["city"])
    assert len(r.open("1")) == 2 and len(written.report()["results"]) == 2


def test_a_pattern_holds_no_value_and_works_elsewhere(written, tmp_path):
    r = written.report(title="Monthly")
    r.heading("Pay")
    r.text("Oslo earned 38,900 in May, p is {1: p}.")
    assert len(r.template()["entries"]) == 3, "a text with a number goes along only if somebody says so"
    pattern = r.template("all")
    assert "38,900" not in pattern.pop("written")[-1]["text"]
    text = json.dumps(pattern)
    said = {v for own in r.numbers().values() for v in own.values() if len(v) > 4}
    assert not [v for v in said if v in text] and "38,900" not in text
    second = lc.create(tmp_path / "second")
    people(300, seed=4).write_csv(tmp_path / "staff.csv")
    second.add(tmp_path / "staff.csv", name="staff")
    with pytest.raises(PipelineError, match="no table people"):
        second.report().from_template(pattern)
    s = second.report()
    done = s.from_template(pattern, {"people": "staff"})
    assert done["asked"] == 2 and not done["left_out"]
    assert [e["is"] for e in s["entries"]] == ["result", "result", "heading", "text"]
    assert f"p is {s.numbers()['1']['p']}" in s["entries"][-1]["reads"]


def test_a_pattern_kept_for_all_projects(written, tmp_path):
    """Save, say what goes along, carry it as a file, and use it where the table has another name."""
    from lowcodeml import library, reuse

    r = written.report(title="Monthly")
    r.heading("Pay")
    r.text("p is {1: p}.")
    written.add_to_report("One city", "summarize", table="people", by=["city"], where="city == 'Oslo'")
    seen = reuse.look(written.store, "report")
    assert seen["values"] == [{"where": "One city", "values": ["Oslo"]}]
    assert seen["needs"] == {"people": "any"} and "Heading: Pay" in seen["words"]
    made = written.save_for_all("report", "monthly", note="for the board")
    assert (
        made["version"],
        written.save_for_all("report", "monthly", note="for the board")["unchanged"],
    ) == (1, True)
    file = library.as_file("report", "monthly")["text"]
    library.delete("report", "monthly")
    library.from_file(file)

    second = lc.create(tmp_path / "second")
    people(300, seed=4).write_csv(tmp_path / "staff.csv")
    second.add(tmp_path / "staff.csv", name="staff")
    done = second.report().from_saved("monthly", {"people": "staff"})
    assert (done["asked"], done["kept"], done["left_out"]) == (3, 3, []) and done["from"]["name"] == "monthly"
    assert report.book(second.store)["others"][done["id"]]["saved"] == done["from"]
    assert "Monthly" in [one["title"] for one in several.reports(second.store) if one["open"]]


def test_words_of_this_project_stay_unless_somebody_ticks_them(written, tmp_path, capsys):
    """A title or a text can name people and places. Each is shown, and those with a number or a label stay here."""
    from lowcodeml import library, reuse

    r = written.report(title="Pay of Zanzibarfield 77123")
    r.heading("Oslo and its staff")
    r.heading("Pay")
    r.text("The mean is {Oslo, mean of income} for 55123kg and 77k.")
    r.text("Read the first table first.")
    seen = reuse.look(written.store, "report")
    assert {w["text"]: w["goes"] for w in seen["written"] if w["where"] != "Title of a result"} == {
        "Pay of Zanzibarfield 77123": False,
        "Oslo and its staff": False,
        "Pay": True,
        "The mean is {2: Oslo, mean of income} for …kg and …k.": False,
        "Read the first table first.": True,
    }
    save = ["saved", "report", "monthly", "-p", str(written.store.path)]
    assert main(save) == 0
    said = capsys.readouterr().out
    assert "Stays here. Title of the report: Pay of Zanzibarfield 77123" in said and "--with-texts" in said
    kept = json.dumps(library.get("report", "monthly"), ensure_ascii=False)
    assert not any(w in kept for w in ("Zanzibar", "Oslo", "55123", "77k", "written"))
    assert main([*save, "--with-texts"]) == 0
    kept = json.dumps(library.get("report", "monthly"), ensure_ascii=False)
    assert "Zanzibarfield" in kept and "55123" not in kept and "77k" not in kept

    second = lc.create(tmp_path / "second")
    people(300, seed=4).with_columns(city=pl.lit("Paris")).write_csv(tmp_path / "staff.csv")
    second.add(tmp_path / "staff.csv", name="people")
    second.report().from_saved("monthly")
    texts = [e["text"] for e in second.report()["entries"] if e["is"] == "text"]
    assert texts[0] == "The mean is … for …kg and …k.", "a label that is not there leaves a gap"


def test_sql_in_a_pattern_reads_the_chosen_table_or_nothing(written, tmp_path):
    written.add_to_report("One", "query", sql="SELECT city, avg(income) AS a FROM people GROUP BY 1")
    written.save_query("SELECT * FROM people", "more")
    written.add_to_report("Two", "query", sql="SELECT count(*) AS n FROM people JOIN more USING (id)")
    pattern = written.report().template()
    assert [one.split(". ")[1] for one in pattern["left_out"]] == ["Two"]
    second = lc.create(tmp_path / "second")
    for name in ("people", "staff"):
        people(300, seed=4).write_csv(tmp_path / f"{name}.csv")
        second.add(tmp_path / f"{name}.csv", name=name)
    done = second.report().from_template(pattern, {"people": "staff"})
    assert [one["title"] for one in done["left_out"]] == ["One"] and "SQL" in done["left_out"][0]["why"]
    assert not second.report().from_template(pattern)["left_out"]


def test_a_question_that_stops_the_program_is_left_out(written, monkeypatch):
    from lowcodeml import renewal

    def breaks(*_):
        raise TypeError("unhashable type")

    pattern = written.report().template()
    monkeypatch.setattr(renewal, "ask", breaks)
    done = written.report().from_template(pattern)
    assert done["kept"] == 0 and {one["why"] for one in done["left_out"]} == {
        "Its settings do not work here."
    }


def test_a_report_with_nothing_for_others_is_not_kept(tmp_path, csv):
    p = lc.create(tmp_path / "empty")
    with pytest.raises(PipelineError, match="nothing in this report"):
        p.save_for_all("report", "nothing")


def test_a_question_that_does_not_fit_is_named(written, tmp_path):
    written.save_for_all("report", "monthly")
    second = lc.create(tmp_path / "second")
    (tmp_path / "people.csv").write_text("a,b\n" + "".join(f"{i},{i % 3}\n" for i in range(60)))
    second.add(tmp_path / "people.csv", name="people")
    done = second.report().from_saved("monthly")
    assert done["kept"] == 0 and len(done["left_out"]) == done["asked"] == 2
    assert all("people has no column" in one["why"] for one in done["left_out"])


@pytest.mark.parametrize(
    "wrong",
    [
        {},
        {"title": "x"},
        {"title": "x", "entries": [{"asks": {}}]},
        {"title": "x", "entries": [3]},
        {"title": "x", "entries": [{"asks": {"action": "delete_saved", "params": {}}}]},
        {"title": "x", "entries": [{"asks": {"action": "summarize", "params": {"table": ["a"]}}}]},
        {
            "title": "x",
            "entries": [{"asks": {"action": "summarize", "params": {"table": "a", "how": ["mean"]}}}],
        },
        {"title": "x", "entries": [{"asks": {"action": "summarize", "params": {"table": "a", "by": [{}]}}}]},
        {"title": "x", "style": "loud", "entries": []},
    ],
)
def test_a_damaged_pattern_is_refused(wrong):
    with pytest.raises(PipelineError):
        several.check_template(wrong)


# ---- for a document


def test_a_result_for_word_has_the_table_with_lines_only(written):
    key = report.findings(written.store)[1]["id"]
    found = report_page.for_word(written.store, key)
    assert found["html"].count("<table") == 1 and "<th" in found["html"] and "class=" not in found["html"]
    rows = [line.split("\t") for line in found["text"].split("\n") if "\t" in line]
    finding = report.findings(written.store)[1]
    assert len(rows) == len(finding["rows"]) + 1 and len(rows[0]) == len(finding["columns"])


# ---- the command line


def test_the_command_line_writes_updates_and_copies(written, csv, tmp_path, capsys):
    at = str(written.store.path)

    def run(*args):
        code = main(["report", *args, "-p", at])
        return code, capsys.readouterr().out

    assert run("heading", "Pay")[0] == 0 and run("text", "It is {1: p}.")[0] == 0
    assert "Income by left" in run()[1] and "p" in run("numbers")[1]
    other_rows(written, csv)
    capsys.readouterr()
    assert "was" in run("update")[1]
    assert run("take")[0] == 0 and run("copy", "Second")[0] == 0 and "Second" in run("list")[1]
    assert run("open", "nothing like it")[0] != 0
    assert run("pack", str(tmp_path / "p"))[0] == 0
    assert main(["repeat", str(tmp_path / "p"), "--files", str(csv.parent)]) == 0


def test_an_update_of_a_run_trains_it_again(split, csv):
    run = split.train("logistic")
    split.add_to_report("Run", "summary", run=run["id"])
    other_rows(split, csv)
    r = split.report()
    [stayed] = r.update()["stayed"]
    assert "Set test rows aside again" in stayed["why"]
    split.split("people", test_size=0.25, folds=3)
    done = r.update()
    assert not done["stayed"], done
    r.take()
    [now] = report.findings(split.store)
    assert now["run"] != run["id"] and renewal.why_not(split.store, now) is None


def test_a_forecast_is_described_updated_and_repeated(tmp_path):
    def file(months):
        rows = [
            {"month": f"{2019 + m // 12}-{m % 12 + 1:02d}-01", "sales": 100.0 + 2 * m + 10 * (m % 12)}
            for m in range(months)
        ]
        pl.DataFrame(rows).write_csv(tmp_path / "sales.csv")
        return tmp_path / "sales.csv"

    p = lc.create(tmp_path / "p", task="forecasting")
    p.add(file(60))
    p.roles("sales", month="time", sales="target")
    p.split("sales", horizon=4, folds=3)
    run = p.train("ridge", log_target=True)
    p.add_to_report("Sales", "summary", run=run["id"])
    r = p.report()
    said = r.methods("paper")
    model = lines(said, "model")
    assert "forecasts sales from its own past values and the calendar" in model
    assert "learned the logarithm of sales" in model and "0 columns" not in methods.in_words(said)
    assert "The last 4 periods of sales, 4 of 60 rows of sales, were locked away on" in lines(said, "aside")
    assert "blanks in numbers" not in lines(said, "blanks") and "seed 42)" not in lines(said, "aside")

    r.pack(tmp_path / "pack")
    found = pack.repeat(tmp_path / "pack", tmp_path)
    assert found["ok"] and found["same"] == found["numbers"] > 3

    p.add(file(72), name="sales")
    p.split("sales", horizon=4, folds=3)
    done = r.update()
    assert len(done["updated"]) == 1 and not done["stayed"], done
    r.take()
    [now] = report.findings(p.store)
    again = p.runs()[-1]
    assert now["run"] == again["id"] != run["id"]
    before = len(p.runs())
    renewal.training_again(p.store, get_run(p.store, run["id"]))
    assert len(p.runs()) == before  # it is there already


def test_two_columns_tested_together_are_updated_and_repeated(project, csv, tmp_path):
    project.add_to_report("Income and age", "relate_columns", table="people", first="income", second="age")
    project.add_to_report("City and left", "relate_columns", table="people", first="city", second="left")
    r = project.report()
    said = lines(r.methods("paper"), "tests")
    assert (
        "Pearson chi-squared test" in said.split("no direction")[1]
        and "The other p-values are two-sided" in said
    )
    r.pack(tmp_path / "pack")
    assert pack.repeat(tmp_path / "pack", csv.parent)["ok"]
    done = r.update([1, 2])
    assert [u["changed"] for u in done["updated"]] == [0, 0]


def test_the_methods_name_weights_made_up_rows_and_corrected_chances(split):
    one = split.train("lightgbm", smote=True, calibrate="yes")
    two = split.train("logistic", params={"class_weight": "balanced"})
    for run in (one, two):
        split.add_to_report("Run", "summary", run=run["id"])
    found = split.report().methods()
    model = lines(found, "model")
    assert "(SMOTE)" in model and "Rarer outcomes counted more" in model
    assert model.count("Its chances were corrected afterwards") == 2
    assert f"For runs {one['id']} and {two['id']}, blanks" in lines(found, "blanks")


def test_the_methods_say_how_a_named_question_was_adjusted(project):
    for value in ("income", "age"):
        project.compare_groups("people", value, "left", family="money")
    project.set_question("money", closed=True, adjustment="fdr")
    said = lines(project.report().methods(), "tests")
    assert "by the false discovery rate." in said and "each named question" in said
