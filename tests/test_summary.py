"""What a run is worth in words, its cautions, and the whole result in the report."""

import json
import re
import shutil

import numpy as np
import polars as pl
import pytest
from test_forecasting import shops, start
from test_survival import patients
from test_swap import project as orders_project

import lowcodeml as lc
from lowcodeml import data, registry, report, report_page, summary, training
from lowcodeml.cli import main
from lowcodeml.portable import PipelineError
from lowcodeml.project import read_json, write_json


def of_kind(kind, folder):
    """A small project of one kind, and a run in it."""
    if kind in ("numbers", "two", "three"):
        p = orders_project(folder, kind, "random")
        return p, p.train("ridge" if kind == "numbers" else "logistic")
    if kind == "survival":
        patients().write_csv(folder / "t.csv")
        p = lc.create(folder / "p", task="survival")
        p.add(folder / "t.csv")
        p.roles("t", days="target", progressed="event", patient="id")
        p.split("t", positive="yes")
        return p, p.train("cox")
    if kind == "forecasting":
        p = start(folder, shops())
        p.split("sales", horizon=4, folds=3)
        return p, p.train("ets")
    orders_project(folder, "numbers", "random")
    p = lc.open(folder / "shop")
    return p, p.find_groups("orders", 3) if kind == "groups" else p.find_unusual("orders", 0.05)


KINDS = {
    "numbers": r"^Not yet scored on the locked test rows\. On average a prediction of amount is [\d.]+ off, where amount "
    r"is about [\d.]+\. Always guessing the middle value is [\d.]+ off\. Each answer comes with a range that should hold 80% of the real "
    r"values\. On 288 validation rows it held \d+%\.$",
    "two": r'^Not yet scored .*When this model says "yes", it is right in \d+% of the cases\. It finds \d+% of the rows',
    "three": r"^Not yet scored .*The answer is right for \d+% of the rows\. Always the most common one would be right",
    "survival": r"^Not yet scored .*names the one where it happens first in \d+% .* of those least at risk\.$",
    "forecasting": r"^Not yet scored .*On average the forecast of sales is [\d.,]+ off\. Repeating the last year is",
    "groups": r"^3 groups in 288 rows\. Silhouette",
    "unusual": r"^\d+ rows flagged of 288 \(4",
}


@pytest.mark.parametrize("kind", KINDS)
def test_the_whole_result_is_what_was_stored(kind, tmp_path, capsys):
    p, run = of_kind(kind, tmp_path)
    for file in p.store.path.glob("splits/*/test.parquet"):
        file.unlink()  # nothing here may need them
    found = p.summary(run)
    assert re.search(KINDS[kind], found["text"], re.S), found["text"]
    parts = {m["key"]: m for m in found["more"]}
    stored = training.get_run(p.store, run["id"])
    assert [r["value"] for r in parts["scores"]["rows"]] == [
        stored["summary"][m]["mean"] for m in sorted(stored["summary"], key=lambda m: m != run["metric"])
    ]
    if kind not in ("groups", "unusual", "forecasting"):
        top = stored["explanation"]["permutation"][:5]
        assert [(r["column"], r["value"]) for r in parts["columns"]["rows"]] == [
            (t["feature"], t["importance"]) for t in top
        ]
    assert parts["needs"]["text"].startswith(next(iter(run["spec"]["inputs"])))
    assert found["saved"]["model_sha256"][:12] in found["method"]

    # The same from the command line, and the same in the report and in the file.
    assert main(["summary", run["id"], "-p", str(p.store.path), "--add", "--json"]) == 0
    said = json.loads(capsys.readouterr().out)
    assert {k: v for k, v in said.items() if k != "added"} == json.loads(json.dumps(found))
    assert report.findings(p.store)[0]["text"] == found["text"]
    assert p.summary(run, add=True)["added"] == {"count": 1, "again": True}
    page = report_page.write_page(p.store).split('id="how"')[0]  # what follows is how it was done
    assert page.count('class="part"') == len(found["more"])
    assert main(["summary", run["id"], "-p", str(p.store.path)]) == 0
    assert found["text"] in capsys.readouterr().out


def test_a_tested_run_says_so_beside_the_other_runs(split):
    first = split.train("logistic")
    for c in (0.01, 0.1, 1, 10, 100, 1000):
        split.train("logistic", params={"C": c})
    done = split.final_evaluation(first, "Ada")
    found = split.summary(first)
    assert "Not yet scored" not in found["text"]
    parts = {m["key"]: m for m in found["more"]}
    assert "test rows were locked away and opened once" in parts["tested"]["text"]
    assert parts["tested"]["text"].endswith("by Ada.")
    assert parts["scores"]["rows"][0]["test"] == done["scores"][first["metric"]]
    assert parts["scores"]["rows"][0]["test_simple"] == done["simple"][first["metric"]]
    assert len(parts["runs"]["rows"]) == 6 and "5 best of 6" in parts["runs"]["note"]
    assert found["saved"]["compared"] == [r["id"] for r in parts["runs"]["rows"][1:]]
    some = split.summary(first, parts=["needs"])
    assert [m["key"] for m in some["more"]] == ["needs"] and some["cautions"] == found["cautions"]
    with pytest.raises(PipelineError, match="No part named 'x'"):
        split.summary(first, parts=["x"])

    # The range of the test score is worked out by the final evaluation. Without a range, the reason stands there.
    path = split.store.path / "evaluations.json"
    entries = read_json(path)
    entries[0]["range"] = {"metric": "log_loss", "score": 0.5, "low": 0.41, "high": 0.62, "note": None}
    write_json(path, entries)
    text = {m["key"]: m for m in split.summary(first)["more"]}["scores"]["text"]
    assert text == "On the test rows, log loss is 0.5 (95% range 0.41 to 0.62)."
    entries[0]["range"] = {"metric": "log_loss", "score": 0.5, "low": None, "high": None, "note": "Too few."}
    write_json(path, entries)
    text = {m["key"]: m for m in split.summary(first)["more"]}["scores"]["text"]
    assert text == "On the test rows, log loss is 0.5. Too few."


def test_what_is_wrong_comes_first(tmp_path):
    rng = np.random.default_rng(0)
    left = rng.choice(["yes", "no"], 300)
    frame = {f"noise {i}": rng.normal(size=300) for i in range(12)} | {"left": left}
    pl.DataFrame(frame).write_csv(tmp_path / "t.csv")
    p = lc.create(tmp_path / "p", task="classification")
    p.add(tmp_path / "t.csv")
    p.roles("t", left="target")
    p.split("t")
    run = p.train("logistic", params={"C": 1000})
    found = p.summary(run)
    if summary.beats_simple(run):
        pytest.fail("noise should not help")
    assert found["text"].startswith(
        "By log loss, this model is not better than always predicting the average."
    )
    assert found["cautions"][0]["level"] == "stop"

    known = {**frame, "closed": [v if i % 50 else "yes" for i, v in enumerate(left)]}
    pl.DataFrame(known).write_csv(tmp_path / "u.csv")
    p.add(tmp_path / "u.csv")
    p.roles("u", left="target")
    p.split("u")
    leak = p.summary(p.train("logistic"))
    words = leak["text"]
    assert words.index("closed, which may give left away") < words.index("When this model says")
    data.set_known_before(p.store, "u", ["closed"])
    assert "closed" not in " ".join(c["text"] for c in p.summary(1 + 1)["cautions"])


def test_twelve_notes_show_three(split):
    run = split.train("logistic")
    data.set_known_before(
        split.store, "people", run["relies"]
    )  # that question is answered, so only notes are left
    path = split.store.path / "runs" / run["id"] / "run.json"
    stored = read_json(path)
    stored["notes"] = [f"'c{i}' was left out: it only names the rows." for i in range(9)]
    stored["notes"] += [
        "Something new that nobody weighed.",
        "Did not fully converge. Raise max_iter.",
        "By log loss, this model is not better than always predicting the average.",
    ]
    write_json(path, stored)
    found = split.summary(run, add=True)
    levels = [c["level"] for c in found["cautions"]]
    assert levels[:3] == ["stop", "care", "care"] and levels.count("know") == 9
    said = report.shown(split.store)[0]["said"]
    assert len(said["shown"]) == 3 and len(said["folded"]) == len(levels) - 3
    page = report_page.write_page(split.store).split('id="how"')[0]
    assert page.count('class="care"') == 3 and f"{len(levels) - 3} more notes" in page
    # A chart of the run that was kept follows the same rule.
    report.keep_finding(split.store, "chart", {"title": "A", "run": run["id"], "notes": stored["notes"]})
    assert len(report.shown(split.store)[1]["said"]["shown"]) == 3


def test_every_note_that_the_app_makes_has_a_weight():
    """Notes that only say what was done are good to know. All others are read with care."""
    know = [
        "'x' was left out: it only names the rows, and new rows have other names. Give it the role 'feature' to use it.",
        "Best of 12 trials, so its validation score is slightly optimistic.",
        "Used the preparation saved for 'people'.",
        "The search ended after 40 trials, because the time was up. With a time limit, another computer may try more.",
        "Forecasts use past values and the calendar only. Not used: x.",
    ]
    care = [
        "Did not fully converge. Raise max_iter.",
        "Only in the test rows, so no model can learn it: a.",
        "a, b: found by a search over these rows, test rows included if the search came before the split.",
    ]
    assert {c["level"] for c in summary.of_notes(know)} == {"know"}
    assert {c["level"] for c in summary.of_notes(care)} == {"care"}


def test_the_model_card_says_what_the_page_says(split):
    run = split.train("logistic")
    split.register(run, "churn")
    card = (registry.resolve(split.store, "churn@1") / "CARD.md").read_text("utf-8")
    assert summary.in_plain_words(run) in card
    for caution in summary.cautions(split.store, run):
        assert f"{summary.LEVELS[caution['level']]}: {caution['text']}" in card


def test_a_run_whose_rows_were_deleted_still_has_its_result(split):
    run = split.train("logistic")
    before = split.summary(run)
    for file in split.store.path.glob("splits/*/*.parquet"):
        file.unlink()
    shutil.rmtree(split.store.path / "runs" / run["id"] / "nothing", ignore_errors=True)
    assert split.summary(run) == before


def test_the_inputs_it_relies_on_are_asked_about_once(tmp_path):
    """Likes come with the views. No limit on strength finds that, so the run asks (DP-10)."""
    rng = np.random.default_rng(1)
    fame = rng.normal(size=400)
    frame = {
        "views": np.exp(fame + rng.normal(0, 0.4, 400)).round(3),
        "likes": (fame + rng.normal(0, 0.5, 400)).round(3),
        "comments": (fame + rng.normal(0, 0.7, 400)).round(3),
        "length": rng.normal(size=400).round(3),
    }
    pl.DataFrame(frame).write_csv(tmp_path / "videos.csv")
    p = lc.create(tmp_path / "p", task="regression")
    p.add(tmp_path / "videos.csv")
    p.roles("videos", views="target")
    p.split("videos")
    run = p.train("ridge")
    assert run["relies"][:2] == ["likes", "comments"]
    assert any("It relies most on likes" in c["text"] for c in p.summary(run)["cautions"])
    p.final_evaluation(run)
    p.register(run, "views")

    def answer():
        checks = {c["gate"]: c for c in registry.gates(p.store, "views", 1)}
        return checks["does not know the answer beforehand"]

    assert answer()["passed"] and answer()["detail"].startswith("Not answered: likes, comments")
    data.set_known_before(p.store, "videos", [c for c in run["relies"] if c != "likes"])
    assert summary.relies(p.store, training.get_run(p.store, run["id"])) == ["likes"]
    p.roles("videos", likes="ignore")
    p.split("videos")
    again = p.train("ridge")
    assert "comments" not in again.get("relies", []) and "likes" not in again.get("relies", [])
    assert "relies" not in p.train("baseline")
