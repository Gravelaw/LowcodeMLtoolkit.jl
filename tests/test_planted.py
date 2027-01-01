"""Every assistant tool that gives numbers of a table, tried on patients who are alone somewhere.

700 patients have a row or two. Seven more have 20 rows each. One of them is the only one in a ward, others in a month,
an arm, an age and a diagnosis, one is the only one with a value in `rare_lab`, and one is the only one with a number in
`rare_flag` in their ward. What is typical of each is a number that nobody else has. It must not leave the program,
whether or not somebody said which column names the people."""

import datetime as dt
import json
import random
import re

import polars as pl
import pytest
from test_gate import anyio_backend, ask, in_halves, server  # noqa: F401

import lowcodeml as lc
from lowcodeml import counted, data, gate, not_in_data, sent, training, weak
from lowcodeml.project import ACTOR

OWN = {
    "ward": 9310190.0,
    "month": 8420271.0,
    "arm": 7530382.0,
    "age": 6640493.0,
    "diagnosis": 5750514.0,
    "lab": 64738.0,
    "flag": 41877.0,
}
SEEN = re.compile(
    r"(?<![\d.])(?:9,?310,?1\d\d|8,?420,?2\d\d|7,?530,?3\d\d|6,?640,?4\d\d|5,?750,?5\d\d|64,?738|41,?877"
    r"|9\.31\d*e|8\.42\d*e|7\.53\d*e|6\.64\d*e|5\.75\d*e|6\.47\d*e)|Lone-ward|Rarepox|P900\d"
)


def patients() -> pl.DataFrame:
    random.seed(4)
    rows = []

    def add(name: str, **more) -> None:
        day = dt.date(2024, 1, 1) + dt.timedelta(days=random.randint(0, 200))
        rows.append(
            {
                "patient": name,
                "ward": random.choice(["North", "East", "South", "West"]),
                "arm": random.choice("AB"),
                "age": 20 + random.randint(0, 24) * 2,
                "diagnosis": random.choice(["flu", "cold", "burn"]),
                "day": day,
                "back": day + dt.timedelta(days=random.randint(5, 60)),
                "income": 1000 + random.random() * 4000,
                "weight": 50 + random.random() * 30,
                "time": random.uniform(1, 9),
                "ended": random.choice(["yes", "no"]),
                "left": random.choice(["yes", "no"]),
                "rare_lab": None,
                "rare_flag": random.random() * 90
                if more.get("ward") is None and random.random() < 0.5
                else None,
                "code": f"C{random.randint(1, 3)}",
            }
            | more
        )

    for i in range(700):
        for _ in range(random.choice([1, 2])):
            add(f"P{i:04}")
    alone = [
        {"ward": "Lone-ward", "income": OWN["ward"]},
        {"income": OWN["month"]},
        {"arm": "C", "income": OWN["arm"]},
        {"age": 97, "income": OWN["age"]},
        {"diagnosis": "Rarepox", "income": OWN["diagnosis"]},
        {"rare_lab": OWN["lab"]},
        {"ward": "Hill", "rare_flag": OWN["flag"]},
    ]
    for i, own in enumerate(alone):
        for j in range(20):
            month = {"day": dt.date(2025, 6, 1) + dt.timedelta(days=j)} if i == 1 else {}
            add(f"P900{i}", **own, **month)
    for i in range(20):  # others in the same ward, without that value
        add(f"P{i:04}", ward="Hill")
    made = pl.DataFrame(rows, infer_schema_length=None)
    some = pl.when(pl.int_range(pl.len()) % 3 > 0).then("weight")  # a sixth of it is blank
    return made.with_columns(some_lab=pl.coalesce("rare_flag", some))


REFUSED = re.compile(
    r"No group here has at least|too few to test|only one value|values for fewer than|holds? fewer than 5 people|"
    r"can be about a single person"
)
P = {"project": "demo"}
T = {**P, "table": "staff"}
ENDS = {**T, "time": "time", "event": "ended", "happened": "yes"}
MEAN = {**T, "how": "mean"}
WIDE = {"table": "staff", "way": "columns", "names": "ward", "values": ["income"], "summary": "average"}
RULES = [{"column": "age", "max": 90}, {"column": "arm", "allowed": ["A", "B"]}]
UNMATCHED = {"base": "staff", "tables": ["old"], "on": [["patient", "patient"], ["income", "income"]]}
LOOK = [
    ("profile_table", T),
    ("overview", T),
    ("overview", {**T, "understand": "income"}),
    *(
        ("about_column", {**T, "column": c})
        for c in ("rare_lab", "rare_flag", "income", "ward", "age", "day")
    ),
    ("suggest_fills", T),
    ("suggest_cleaning", T),
    ("similar_spellings", {**T, "column": "ward"}),
    ("split_column", {**T, "column": "ward", "at": [1]}),
    ("find_near_records", {**T, "compare": {"ward": "name", "age": "number"}, "together": ["ward"]}),
    ("check_rules", {**T, "rules": RULES}),
    ("set_table_rules", {**T, "rules": RULES}),
    ("check_formula", {**T, "formula": "rare_lab > 0"}),
    ("month_filters", {**T, "date_column": "day"}),
    ("preview_table_step", {**T, "step": {"op": "derive", "name": "twice", "formula": "rare_lab * 2"}}),
    (
        "preview_table_step",
        {**T, "step": {"op": "dedupe", "columns": ["ward"], "keep": "highest", "by": "income"}},
    ),
    (
        "preview_table_step",
        {
            **T,
            "step": {
                "op": "dedupe",
                "columns": ["ward"],
                "take": {"income": "highest", "rare_lab": "filled"},
            },
        },
    ),
    ("preview_table_step", {**T, "step": {"op": "columns", "leave_out": ["diagnosis"]}}),
    (
        "preview_table_step",
        {**T, "step": {"op": "blank", "columns": ["income"], "above": 5, "only_where": "rare_flag == 1"}},
    ),
    ("time_from_dates", {**T, "start": "day", "end": "back", "until": "2025-08-01", "save": False}),
    ("write_table", {**T, "file": "all.csv"}),
    ("compare_tables", {**T, "other": "old"}),
    ("look_at_file", {**P, "folder": "shared", "file": "next.csv"}),
    ("import_together", {**P, "folder": "shared", "path": "halves", "table": "halves"}),
    ("refresh_table", {**P, "table": "halves"}),
    ("profile_table", {**P, "table": "halves"}),
    ("save_unmatched", {**P, "recipe": UNMATCHED, "table": "rest"}),
    ("profile_table", {**P, "table": "rest"}),
]
GROUPED = [
    *(("averages", {**T, "value": "rare_lab", "by": by}) for by in ("left", "ward")),
    *(("averages", {**T, "value": "income", "by": by}) for by in ("age", "day:month", "diagnosis", "arm")),
    ("averages", {**T, "value": "rare_flag", "by": "ward"}),
    ("value_spread", {**T, "column": "rare_lab"}),
    ("value_spread", {**T, "column": "income"}),
    ("value_spread", {**T, "column": "rare_flag", "by": "ward"}),
    ("value_spread", {**T, "column": "rare_flag", "by": "ward", "kind": "boxes"}),
    ("summarize", {**MEAN, "by": ["left"], "value": "rare_lab"}),
    ("summarize", {**MEAN, "by": ["ward", "left"], "value": "rare_flag", "how": "median"}),
    ("summarize", {**MEAN, "by": ["ward", "arm", "age"], "value": "income"}),
    ("grouped_bars", {**MEAN, "by": "ward", "split": "arm", "value": "rare_flag"}),
    ("chart", {**T, "across": "rare_lab"}),
    ("chart", {**T, "across": "ward", "up": "rare_flag"}),
    ("chart", {**T, "across": "ward", "up": "rare_flag", "kind": "box"}),
    ("chart", {**T, "across": "income", "kind": "box"}),
    ("chart", {**T, "across": "diagnosis", "up": "income", "kind": "averages"}),
    ("stands_out", {**T, "value": "income"}),
    ("time_pattern", {**T, "time": "day", "value": "income"}),
    ("time_trend", {**T, "time": "day", "value": "income"}),
    ("time_pattern", {**T, "time": "day", "value": "rare_lab"}),
    ("time_trend", {**T, "time": "day", "value": "rare_lab"}),
    ("clustermap", {**T, "by": "ward"}),
    ("clustermap", {**T, "by": "diagnosis"}),
    ("clustermap", T),
    (
        "explain_change",
        {**MEAN, "value": "income", "before": "age < 40", "after": "age >= 40", "segments": ["ward"]},
    ),
    ("add_to_dashboard", {**T, "name": "d", "settings": {"across": "ward", "up": "rare_flag"}}),
    ("read_dashboard", {**P, "name": "d"}),
]
WARDS = ["East", "North", "South", "West", "Hill"]
TESTED = [
    ("describe_groups", {**T, "columns": ["income", "rare_lab", "rare_flag"], "group": "left"}),
    ("describe_groups", {**T, "columns": ["income", "rare_flag"], "group": "ward", "figures": "both"}),
    ("compare_groups", {**T, "value": "rare_lab", "group": "left"}),
    ("compare_groups", {**T, "value": "rare_flag", "group": "ward"}),
    ("compare_groups", {**T, "value": "income", "group": "left", "method": "rank"}),
    ("compare_groups", {**T, "value": "rare_flag", "group": "ward", "control": "South"}),
    ("compare_groups", {**T, "value": "age", "group": "left", "baseline": "rare_lab"}),
    ("compare_groups", {**T, "value": "rare_flag", "group": "ward", "baseline": "income"}),
    ("relate_columns", {**T, "first": "rare_lab", "second": "age"}),
    ("relate_columns", {**T, "first": "ward", "second": "arm"}),
    ("relate_columns", {**T, "first": "ward", "second": "arm", "exact": True}),
    ("relate_columns", {**T, "first": "rare_lab", "second": "age", "factors": ["income", "arm"]}),
    ("compare_shares", {**T, "outcome": "left", "expected": 0.5}),
    ("compare_shares", {**T, "outcome": "ward", "label": "North"}),
    ("compare_shares", {**T, "outcome": "rare_flag"}),
    ("compare_groups", {**T, "value": "rare_lab", "group": "left", "equal_within": 3}),
    ("compare_groups", {**T, "value": "income", "group": "left", "chances": True}),
    ("compare_ab", {**T, "version": "left", "outcome": "rare_lab", "control": "no"}),
    ("compare_ab", {**T, "version": "left", "outcome": "rare_flag", "control": "no"}),
    ("compare_ab", {**T, "version": "left", "outcome": "income", "control": "no", "chances": True}),
    ("compare_steps", {**T, "outcome": "rare_lab", "steps": "ward", "order": WARDS}),
    ("compare_steps", {**T, "outcome": "left", "steps": "ward", "order": WARDS}),
    ("compare_steps", {**T, "outcome": "rare_flag", "steps": "ward", "order": WARDS}),
    ("check_agreement", {**T, "columns": ["rare_lab", "age"]}),
    ("check_agreement", {**T, "columns": ["left", "rare_flag"], "kind": "labels"}),
    ("relate_columns", {**T, "first": "left", "second": "arm", "within": "ward"}),
    ("survey_estimates", {**T, "outcome": "rare_lab", "weight": "age", "by": "ward"}),
    ("survey_estimates", {**T, "outcome": "rare_flag", "weight": "age", "layers": "ward"}),
    ("survey_estimates", {**T, "outcome": "income", "weight": "age", "factors": ["rare_lab", "ward"]}),
    ("regression", {**T, "outcome": "income", "factors": ["some_lab", "ward"], "fill_blanks": True}),
    ("regression", {**T, "outcome": "ward", "factors": ["rare_lab"], "model": "ordered", "order": WARDS}),
    ("regression", {**T, "outcome": "rare_lab", "factors": ["age", "ward"], "model": "huber"}),
    ("regression", {**T, "outcome": "age", "factors": ["ward"], "model": "poisson"}),
    ("regression", {**T, "outcome": "rare_lab", "factors": ["age"]}),
    ("regression", {**T, "outcome": "income", "factors": ["rare_lab"]}),
    ("regression", {**T, "outcome": "income", "factors": ["age", "ward"]}),
    ("regression", {**T, "outcome": "rare_flag", "factors": ["ward"]}),
    ("regression", {**T, "outcome": "income", "factors": ["ward", "arm"], "averages": "ward"}),
    ("regression", {**T, "outcome": "income", "factors": ["ward", "arm"], "products": [["ward", "arm"]]}),
    ("regression", {**T, "outcome": "rare_flag", "factors": ["ward", "arm"], "averages": "arm"}),
    ("survival_curves", ENDS),
    ("survival_curves", {**ENDS, "time": "rare_lab"}),
    ("survival_curves", {**ENDS, "group": "ward"}),
    ("survival_table", {**ENDS, "group": "arm"}),
    ("survival_factors", {**ENDS, "factors": ["rare_lab"]}),
    ("survival_factors", {**ENDS, "factors": ["age", "ward"]}),
    ("test_log", P),
    *(
        ("add_to_report", {**P, "title": "", "tool": tool, "arguments": {"table": "staff", **asked}})
        for tool, asked in (
            ("describe_groups", {"columns": ["income", "rare_lab"], "group": "left"}),
            ("summarize", {"by": ["ward"], "value": "rare_flag", "how": "mean"}),
            ("chart", {"across": "rare_lab"}),
            ("chart", {"across": "ward", "up": "rare_flag", "summary": "mean"}),
        )
    ),
    ("read_report", P),
]
INCOMES = {"table": "staff", "value": "income", "by": ["ward"], "how": "mean"}
FEATURES = ["income", "rare_lab", "rare_flag", "weight", "age"]
MODELS = [
    ("find_groups", {**T, "features": FEATURES}),
    ("get_run", {**P, "run": "1"}),
    ("find_unusual", {**T, "features": FEATURES}),
    ("get_run", {**P, "run": "2"}),
    ("make_check_list", {**P, "run": "2"}),
    ("save_reshape", {**P, "shape": {**WIDE, "row": ["patient"]}, "table": "wide"}),
    ("profile_table", {**P, "table": "wide"}),
    ("find_groups", {**P, "table": "wide"}),
    ("split_data", {**T, "test_size": 0}),
    ("preview_preparation", P),
    ("train_model", {**P, "model": "logistic"}),
    ("train_model", {**P, "model": "random_forest"}),
    ("get_run", {**P, "run": "4"}),
    ("prepared_table", {**P, "run": "4"}),
    ("compare_runs", {**P, "runs": ["4", "5"]}),
    ("explain_model", {**P, "run": "4"}),
    ("try_row", {**P, "run": "4", "values": {}}),
    *(("column_effect", {**P, "run": "4", "column": c}) for c in ("rare_lab", "rare_flag", "income", "ward")),
    *(("score_by_group", {**P, "run": "4", "column": c}) for c in ("ward", "arm", "age")),
    ("find_weak_spots", {**P, "run": "4", "smallest": 10}),
    ("would_more_rows_help", {**P, "run": "4"}),
    ("check_answer_rules", {**P, "run": "4", "rules": [{"when": "age == 40", "answer": "no"}]}),
    ("set_answer_rules", {**T, "rules": [{"when": "age > 40", "answer": "no", "share": 5}]}),
    ("find_weak_spots", {**P, "run": "4", "smallest": 10, "columns": ["ward", "arm", "day", "rare_flag"]}),
    ("train_model", {**P, "model": "lightgbm", "params": {"curves": "yes", "n_estimators": 30}}),
    ("model_curves", {**P, "run": "6"}),
    ("add_to_report", {**P, "title": "", "tool": "model_curves", "arguments": {"run": "6"}}),
    ("read_report", P),
    ("score_table", {**T, "run": "4", "out": "scores.csv"}),
    ("register_model", {**P, "run": "4", "name": "leaver"}),
    ("register_model", {**P, "run": "5", "name": "leaver"}),
    ("check_model", {**P, "name": "leaver", "version": 1}),
    ("model_card", {**P, "model": "leaver@1"}),
    ("origin_of_predictions", {**P, "file": "scores.csv"}),
    ("compare_versions", {**P, "first": "leaver@1", "second": "leaver@2", "source": "old"}),
    ("draft_contract", T),
    ("add_to_report", {**P, "title": "", "tool": "summarize", "arguments": INCOMES}),
    ("look_at_new_file", {**T, "folder": "shared", "file": "next.csv"}),
    ("do_again", {**T, "folder": "shared", "file": "next.csv", "same_report": True}),
    ("describe_project", P),
]
CALLS = {"look": LOOK, "groups": GROUPED, "tests": TESTED, "models": MODELS}
# Tools with numbers of a table that are not called here, and why.
OTHERWISE = {
    "about one series, which is a person": {
        *("backtest", "forecast", "keep_forecast", "kept_forecasts", "correct_forecast", "compare_forecast"),
    },
    "they say again how many rows there are, or what the assistant chose itself": {
        *("set_columns", "name_outcomes", "save_result", "set_question", "name_groups"),
        *("compare_unusual", "add_outcomes", "try_reshape"),
    },
    "a person has to say yes first, or a model must be in use": {
        *("final_evaluation", "check_drift", "train_again"),
    },
    "it needs a column of steps with a category that no row has, and has a test of its own below": {
        "try_known_step"
    },
    "it takes one row for each patient and visit, so nobody has more rows than others": {"compare_visits"},
}


@pytest.fixture(scope="module")
def table(tmp_path_factory):
    home = tmp_path_factory.mktemp("planted")
    made = patients()
    made.write_csv(home / "staff.csv")
    made.with_columns(pl.col("weight") * 1.01).write_csv(home / "old.csv")
    return home


def test_every_tool_with_numbers_is_called():
    numbers = {t for t, ways in sent.SENT.items() if ways.get(sent.ALL) or ways.get(sent.GROUPS)}
    called = {t for calls in CALLS.values() for t, _ in calls}
    assert sorted(numbers - called - set().union(*OTHERWISE.values())) == []


@pytest.mark.anyio
@pytest.mark.parametrize("use", ["group", None])
@pytest.mark.parametrize("part", CALLS)
async def test_a_value_of_one_person_never_leaves(table, tmp_path, part, use):
    (tmp_path / "work").mkdir()
    (tmp_path / "shared").mkdir()
    p = lc.create(tmp_path / "work" / "demo", task="classification")
    p.add(table / "staff.csv", "staff")
    p.add(table / "old.csv", "old")
    for name in ("staff", "old"):
        p.roles(name, left="target", patient=use)
    rows = pl.read_csv(table / "staff.csv").with_columns(pl.col("weight") + 1)
    rows.write_csv(tmp_path / "shared" / "next.csv")
    in_halves(tmp_path / "shared", "next.csv")
    found = await ask(server(tmp_path), CALLS[part])
    for (tool, _, text), (_, asked) in zip(found, CALLS[part], strict=True):
        seen = [text[max(m.start() - 80, 0) : m.end() + 20] for m in SEEN.finditer(text)]
        assert not seen, (tool, asked, seen[:3])
    failed = [(t, x) for t, error, x in found if error and not REFUSED.search(x)]
    assert failed == [], "a tool that stops for another reason shows nothing here"


# ---- code that counts one thing and says another


@pytest.fixture
def careful(table, tmp_path):
    p = lc.create(tmp_path / "p")
    p.add(table / "staff.csv", "staff")
    counted.as_it_looks(p.store)
    return p.store


def groups_by_more(lf):
    """Counts the people of each ward, and then makes groups by ward and age."""
    counted.note("staff", ["ward"])
    found = lf.group_by("ward", "age").agg(pl.col("income").mean()).sort("ward", "age").collect()
    return {"groups": [{"ward": w, "age": a, "mean": m} for w, a, m in found.iter_rows()]}


def filter_for_each_label(lf):
    """No grouping at all: a filter for each label."""
    ages = lf.select(pl.col("age").unique().sort()).collect()["age"]
    return {
        "groups": [
            {
                "label": str(a),
                "mean": lf.filter(pl.col("age") == a).select(pl.col("income").mean()).collect().item(),
            }
            for a in ages
        ]
    }


def labels_as_keys(lf):
    found = lf.group_by("age").agg(pl.col("income").mean()).collect()
    counted.note("staff", ["age"])
    return {"groups": {str(a): m for a, m in found.iter_rows()}}


def only_blanks(lf):
    """Does not see that one person has all the values."""
    counted.note("staff", [])
    return {"groups": [{"column": c, "mean": lf.select(pl.col(c).mean()).collect().item()} for c in FEATURES]}


@pytest.fixture(autouse=True)
def nothing_kept():
    """How a tool counts is kept once asked. These tests change it for a tool of the same name."""
    sent.way_of.cache_clear()
    yield
    sent.way_of.cache_clear()


@pytest.mark.parametrize("way", [sent.ALL, sent.GROUPS])
@pytest.mark.parametrize("wrong", [groups_by_more, filter_for_each_label, labels_as_keys, only_blanks])
def test_a_wrong_tool_that_is_listed_gives_nobody_away(careful, monkeypatch, wrong, way):
    monkeypatch.setitem(sent.SENT, "listed", {way: "groups.**"})
    asked = {"table": "staff", "by": "age"} if wrong is not only_blanks else {"table": "staff"}
    counted.COUNTS.set([])
    who = ACTOR.set("an assistant")
    try:
        answer = wrong(data.scoped_scan(careful, "staff")[0])
        assert SEEN.search(json.dumps(answer)), "it is wrong"
        said = json.dumps(gate.Gate(careful, asked).clean("listed", asked, answer))
    finally:
        ACTOR.reset(who)
        counted.COUNTS.set(None)
    assert not SEEN.search(said), said
    if way == sent.ALL:
        assert re.search(r'"mean": \d|"\d\d": \d', said), "groups of enough people are still said"


WRITTEN = {
    "ward": ["Lone-ward (20)", "Lone-w…", "lone ward", "ward: Lone-ward", "LONE-WARD", "Lone-ward, all rows"],
    "age": ["97.00", "97 years", "over 90", "96 to 98", "ninety-seven", "9.7e1"],
}


@pytest.mark.parametrize("key", WRITTEN)
def test_a_label_that_nobody_can_read_takes_its_number_along(careful, monkeypatch, key):
    """A wrongly counted tool that writes its labels in its own way, or beside its numbers."""
    monkeypatch.setitem(sent.SENT, "listed", {sent.GROUPS: "**"})
    asked, fine = {"table": "staff", "by": key}, {"ward": "North", "age": "42"}[key]
    lone, value = WRITTEN[key], OWN[key]
    answers = [{"groups": [{"label": w, "mean": value}, {"label": fine, "mean": 2500.5}]} for w in lone]
    side = {"labels": [{"ward": "Lone-ward", "age": "97"}[key], fine], "means": [value, 2500.5]}
    for answer in [*answers, side]:
        counted.COUNTS.set([{"table": "staff", "by": [key], "left_out": False}])
        who = ACTOR.set("an assistant")
        try:
            said = json.dumps(gate.Gate(careful, asked).clean("listed", asked, answer))
        finally:
            ACTOR.reset(who)
            counted.COUNTS.set(None)
        assert not SEEN.search(said) and "2500.5" in said, (answer, said)


def test_weak_spots_are_groups_of_enough_people(table, tmp_path, monkeypatch):
    """What was found for a person is kept, and an assistant that asks later hears less of it."""
    p = lc.create(tmp_path / "p", task="classification")
    p.add(table / "staff.csv", "staff")
    counted.as_it_looks(p.store)
    p.roles("staff", left="target", patient="group")
    p.split("staff", test_size=0)
    run = p.train("logistic")["id"]

    def spot(column, value):
        return {"column": column, "value": value, "rows": 20, "sentence": f"{column} = {value}"}

    spots = [spot("ward", "Lone-ward"), spot("ward", "North"), spot("income", ""), spot("arm", "C")]
    kept = {"run": run, "asked": {"smallest": 10, "seed": 42, "columns": None}, "rows": 1213, "columns": []}
    kept |= {"weak": spots[:3], "harder": spots[3:], "sentence": "3 groups could be predicted better."}
    names = weak._Rows(p.store, training.get_model_run(p.store, run), 42).codes("income")[1]
    spots[2]["value"] = names[1]
    monkeypatch.setattr(weak, "_weak_spots", lambda *args, **options: kept)
    assert weak.weak_spots(p.store, run) == kept
    who = ACTOR.set("an assistant")
    try:
        found = weak.weak_spots(p.store, run)
    finally:
        ACTOR.reset(who)
    assert [g["value"] for g in found["weak"]] == ["North", names[1]] and found["harder"] == []
    assert found["sentence"] == "2 groups could be predicted better."


@pytest.mark.anyio
async def test_a_table_that_is_mostly_one_person_gives_no_number(tmp_path):
    """Eight patients, and one of them has 500 of the 514 rows: every average is about that one."""
    (tmp_path / "work").mkdir()
    (tmp_path / "shared").mkdir()
    random.seed(3)
    rows = [
        {"patient": f"P{max(0, i - 499) // 2}", "ward": "NS"[i % 2], "left": random.choice(["yes", "no"])}
        | {"income": 9310190.0 + random.random() if i < 500 else random.random(), "time": 1 + i % 7}
        for i in range(514)
    ]
    pl.DataFrame(rows).write_csv(tmp_path / "staff.csv")
    p = lc.create(tmp_path / "work" / "demo")
    p.add(tmp_path / "staff.csv", "staff")
    counted.as_it_looks(p.store)
    p.roles("staff", patient="group")
    calls = [
        ("profile_table", T),
        ("overview", T),
        ("about_column", {**T, "column": "income"}),
        ("averages", {**T, "value": "income", "by": "ward"}),
        ("value_spread", {**T, "column": "income"}),
        ("describe_groups", {**T, "columns": ["income"], "group": "ward", "one_row": "all"}),
        ("regression", {**T, "outcome": "income", "factors": ["time"]}),
        ("find_groups", {**T, "features": ["income", "time"]}),
        ("check_rules", {**T, "rules": [{"column": "income", "max": 90}]}),
    ]
    for tool, _, text in await ask(server(tmp_path), calls):
        assert not re.search(r"9,?310,?19|9\.31\d*e|\b500\b", text), (tool, text)


@pytest.mark.anyio
@pytest.mark.parametrize("use", ["group", None])
async def test_a_step_with_one_person_is_not_left_out_and_tried(table, tmp_path, use):
    """One ward has 20 rows, all of one patient. A model without it is wrong about them by what that patient earns."""
    (tmp_path / "work").mkdir()
    (tmp_path / "shared").mkdir()
    p = lc.create(tmp_path / "work" / "demo", task="regression")
    p.add(table / "staff.csv", "staff")
    p.roles("staff", income="target", patient=use)
    steps = ["Lone-ward", *WARDS, "Attic"]
    p.names("staff", ward={"kind": "steps", "order": steps, "names": {"Attic": "Attic"}})
    p.split("staff", folds=3)
    p.train("linear")
    for one in not_in_data.try_known(p.store, "1", "ward")["steps"]:
        assert one["code"] != "Lone-ward" or one["average"] > 9e6, "a person sees it"
    [(_, error, text)] = await ask(
        server(tmp_path), [("try_known_step", {**P, "run": "1", "column": "ward"})]
    )
    assert not SEEN.search(text), text
    if error:
        assert REFUSED.search(text), text
    else:
        steps = json.loads(text)["steps"]
        assert steps and all(one["rows"] > 20 for one in steps)
        # Nor is a step whose answer comes from that ward: it would be wrong by a share of what the patient earns.
        assert all(one["rule"] < 3e6 for one in steps), steps
