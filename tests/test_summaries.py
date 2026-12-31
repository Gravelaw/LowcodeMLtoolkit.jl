"""More summaries of several rows, their order without a match by time, and those that somebody writes."""

from __future__ import annotations

import datetime as dt

import duckdb
import polars as pl
import pytest
from test_known_by_then import project, read

import lowcodeml as lc
from lowcodeml import combine, own_summary, summaries, try_summary
from lowcodeml.cli import main
from lowcodeml.portable import PipelineError

NAMES = ["heart_rate", "score", "day", "Room No", "label"]


VISITS = {
    "id": ["ann", "ann", "ann", "ann", "ben"],
    "day": [
        dt.date(2024, 1, 11),
        dt.date(2024, 1, 1),
        dt.date(2024, 1, 31),
        dt.date(2024, 1, 31),
        dt.date(2024, 2, 1),
    ],
    "pulse": [70, 60, None, 90, 50],
    "sick": [False, None, True, False, False],
    "mood": ["low", "good", "low", None, "good"],
}


@pytest.fixture
def two(tmp_path):
    """Three patients: Ann with four visits, two of them on her last day, Ben with one, Cy without."""
    return project(tmp_path, people={"id": ["ann", "ben", "cy"], "area": ["n", "s", "n"]}, visits=VISITS)


def rows(p, **asked) -> dict[str, dict]:
    found = p.combine("people", "visits", on="id", repeats="summary", **asked)["preview"]["rows"]
    return {r["id"]: r for r in found}


HAND = [  # column, measure, name of the new column, Ann's, Ben's
    ("pulse", "range", "range_pulse", 30, 0),
    ("pulse", "iqr", "iqr_pulse", 15, 0),  # 60, 70, 90: quarters at 65 and 80
    ("pulse", "percentile=90", "percentile_90_pulse", 86, 50),
    ("pulse", "filled", "filled_pulse", 3, 1),
    ("pulse", "share_blank", "share_blank_pulse", 0.25, 0),
    ("pulse", "share_above=60", "share_above_60_pulse", 2 / 3, 0),
    ("pulse", "share_below=60", "share_below_60_pulse", 0, 1),
    ("pulse", "share=70", "share_70_pulse", 1 / 3, 0),
    ("pulse", "ever=90", "ever_90_pulse", True, False),
    ("pulse", "never=90", "never_90_pulse", False, True),
    ("pulse", "first", "first_pulse", 60, 50),
    ("pulse", "last", "last_pulse", 90, 50),
    ("pulse", "change", "change_pulse", 20, None),
    ("pulse", "first_to_last", "first_to_last_pulse", 30, None),
    ("sick", "ever", "ever_sick", True, False),
    ("sick", "never", "never_sick", False, True),
    ("mood", "ever=low", "ever_low_mood", True, False),
    ("mood", "never=low", "never_low_mood", False, True),
    ("mood", "share=low", "share_low_mood", 2 / 3, 0),
    ("day", "days_between", "days_between_day", 30, 0),
]


@pytest.mark.parametrize(("column", "measure", "name", "ann", "ben"), HAND)
def test_worked_out_by_hand(two, column, measure, name, ann, ben):
    got = rows(two, measures={column: [measure]})
    for who, value in (("ann", ann), ("ben", ben), ("cy", None)):
        assert got[who][name] == (
            value if value is None or isinstance(value, bool) else pytest.approx(value)
        ), who


def test_the_order_is_asked_for_only_when_it_is_not_clear(tmp_path):
    plain = {"id": ["ann", "ann"], "a": [1.5, 2.5], "b": [3.5, 1.0]}
    p = project(tmp_path, people={"id": ["ann", "ben", "cy"]}, visits=VISITS, plain=plain)
    found = p.combine("people", "visits", on="id", repeats="summary", measures={"pulse": ["last"]})
    assert found["recipe"]["order"] == "day"
    assert found["rules"]["last_pulse"].endswith("in the order of day")
    assert any("two rows with the same day at the end: ann" in w for w in found["warnings"])
    with pytest.raises(PipelineError, match="needs to know which row came last"):
        p.combine("people", "plain", on="id", repeats="summary", measures={"a": ["last"]})
    got = p.combine("people", "plain", on="id", repeats="summary", measures={"a": ["last"]}, order="b")
    assert got["preview"]["rows"][0]["last_a"] == 1.5


@pytest.mark.parametrize(
    ("column", "measure", "says"),
    [
        ("pulse", "percentile=100", "between 0 and 100"),
        ("pulse", "percentile", "between 0 and 100"),
        ("pulse", "share_above=much", "as a number"),
        ("pulse", "ever=much", "holds numbers"),
        ("mood", "ever", "Say what mood ever was"),
        ("sick", "ever=yes", "Leave out the label"),
    ],
)
def test_a_value_that_makes_no_sense(two, column, measure, says):
    with pytest.raises(PipelineError, match=says):
        rows(two, measures={column: [measure]})


# ---- written by somebody

ALLOWED = [
    ("max(heart_rate) - min(heart_rate)", ("heart_rate",)),
    ("avg(score) FILTER (WHERE heart_rate <= 30)", ("heart_rate", "score")),
    ('max("Room No")', ("Room No",)),
    ("MAX(Score) -- the best", ("score",)),
    ("sum(score) / count(*)", ("score",)),
    ("avg(CASE WHEN label IN ('a', 'b') THEN 1 ELSE 0 END)", ("label",)),
    ("count(DISTINCT label)", ("label",)),
]


@pytest.mark.parametrize(("text", "reads"), ALLOWED)
def test_what_an_own_summary_can_be(text, reads):
    assert own_summary.read(text, NAMES).columns == reads


REFUSED = [
    ("", "Write the summary first"),
    ("avg(heart_rat)", "There is no column heart_rat. Did you mean heart_rate?"),
    ("heart_rate + 1", "This gives one value per row. Put avg"),
    ("avg(heart_rate) + score", "score has a value in each row"),
    ("sum(avg(score))", "cannot be nested"),
    ("avg(score", "cannot be read"),
    ("maxx(score)", r"Did you mean max\(\)"),
    ("max(score), min(score)", "One summary gives one value"),
    ("count(*)", "reads no column"),
    ("avg(score) + random()", "another value each time"),
    ("max(now())", "another value each time"),
    ("date_diff('day', max(day), current_date)", "another value each time"),
    ("arg_max(score, day)", "depends on the order"),
    ("visits.score", "Write score alone"),
    ("avg(score) OVER ()", "OVER belongs to a query"),
    ("(SELECT max(x) FROM secrets)", "cannot read another table"),
    ("max(score) + (SELECT count(*) FROM read_csv('/etc/passwd'))", "cannot read another table"),
    ("max(score) FROM read_csv('/etc/passwd')", "Only one calculation"),
    ("max(score) FROM other", "Only one calculation"),
    ("max(score); DROP TABLE visits", "Only one calculation"),
    ("max(score); SELECT 1", "Only one calculation"),
    ("max(score) UNION SELECT 1", "Only one calculation"),
    ("max(read_text('/etc/passwd'))", "not available here"),
    ("max(getenv('HOME') || label)", "not available here"),
    ("max(current_setting('memory_limit') || label)", "not available here"),
    ("max(COLUMNS(*))", "only stands in count"),
    ("max(score + ?)", "cannot stand in a summary"),
    ("max(nextval('s') + score)", "another value each time"),
    ("list(score)", "depends on the order"),
    ("max([score, 1])", "not available here"),
    ("max(score[1])", "brackets"),
    ("max(TRY(score))", "cannot stand in a summary"),
    ("max(list_transform([score], x -> x))", "not available here"),
]


@pytest.mark.parametrize(("text", "says"), REFUSED)
def test_what_an_own_summary_cannot_be(text, says):
    with pytest.raises(PipelineError, match=says):
        own_summary.read(text, NAMES)


def test_the_place_of_a_mistake():
    with pytest.raises(PipelineError) as caught:
        own_summary.read("avg(score) - avg(heart_rat)", NAMES)
    [at] = caught.value.details
    assert at == {"from": 17, "to": 26, "near": "heart_rat", "instead": "heart_rate"}
    with pytest.raises(PipelineError) as caught:
        own_summary.read("avg(score) +\n avg(score))", NAMES)
    [at] = caught.value.details
    assert at["near"] == ")" and at["from"] == 24


def test_each_function_on_the_lists_exists():
    known = {n for (n,) in duckdb.sql("SELECT DISTINCT function_name FROM duckdb_functions()").fetchall()}
    parsed = {"if", "nullif", "like_escape", "not_like_escape"}  # DuckDB makes them into something else
    assert not (own_summary.TOTALS | own_summary._OF_A_ROW) - known - parsed


def test_own_summaries_in_a_table(two):
    own = [
        {"name": "pulse range", "sql": "max(pulse) - min(pulse)"},
        {"name": "odd", "sql": "avg(pulse / nullif(pulse - 50, 0))"},
        {"name": "worst", "sql": "sum(pulse) / (count(pulse) - 1)"},
        {"name": "last_day", "sql": "max(day)"},
    ]
    found = two.combine("people", "visits", on="id", repeats="summary", measures={}, own=own)
    got = {r["id"]: r for r in found["preview"]["rows"]}
    assert (
        got["ann"]["pulse range"] == 30
        and got["ben"]["pulse range"] == 0
        and got["cy"]["pulse range"] is None
    )
    assert got["ann"]["odd"] == pytest.approx((70 / 20 + 60 / 10 + 90 / 40) / 3) and got["ben"]["odd"] is None
    assert got["ann"]["worst"] == 110 and got["ben"]["worst"] is None  # 50 / 0 is a blank, not endless
    assert str(got["ann"]["last_day"]).startswith("2024-01-31")
    assert found["recipe"]["own"][0]["by"] == "person"
    assert any(
        w.startswith("1 of 2") and "gets a blank in worst, because it has one row." in w
        for w in found["warnings"]
    )


def test_an_own_summary_with_a_mistake_is_named(two):
    for text, says in (
        ("max(plse)", "Your summary mine: There is no column plse"),
        ("sum(mood)", "Your summary mine of visits"),
    ):
        with pytest.raises(PipelineError, match=says):
            rows(two, own=[{"name": "mine", "sql": text}])
    with pytest.raises(PipelineError, match="Two own summaries are called"):
        rows(two, own=[{"name": "a", "sql": "max(pulse)"}, {"name": "A", "sql": "max(pulse)"}])
    with pytest.raises(PipelineError, match="no column can hold"):
        rows(two, own=[{"name": "mine", "sql": "max(day::TIMESTAMP) - min(day::TIMESTAMP)"}])
    with pytest.raises(PipelineError, match="needs repeats"):
        two.combine("people", "visits", on="id", repeats="each", own=[{"name": "mine", "sql": "max(pulse)"}])


def test_saved_with_the_table(two, tmp_path):
    """The recipe holds them, so the table can be made again when its rows change."""
    p, own = two, [{"name": "reach", "sql": "max(pulse) - min(pulse)"}]
    p.combine("people", "visits", on="id", measures={"pulse": ["last", "range"]}, own=own, save="all")
    before = read(p, "all")
    assert before["reach"].to_list() == before["range_pulse"].to_list() == [30, 0, None]
    more = pl.DataFrame(VISITS).vstack(pl.DataFrame({"id": ["cy", "cy"], "day": [dt.date(2024, 3, 1), dt.date(2024, 3, 2)],
        "pulse": [51, 55], "sick": [True, True], "mood": ["low", "low"]}))  # fmt: skip
    more.write_parquet(tmp_path / "later.parquet")
    p.add(tmp_path / "later.parquet", name="later")
    p.combine("people", "later", like="all", save="now")
    assert read(p, "now")["reach"].to_list() == [30, 0, 4] and read(p, "now")["last_pulse"].to_list() == [
        90,
        50,
        55,
    ]


def test_what_a_column_is(two):
    assert summaries.by_name("patientAge") == "age" and summaries.by_name("average") == "number"
    assert summaries.by_name("units_sold") == "amount" and summaries.by_name("body temp") == "temperature"
    assert (
        "age" in summaries.doubt("age", "age", "total") and summaries.doubt("age", "age", "average") is None
    )


# ---- new columns of the result


def test_equations_come_with_the_table(two, tmp_path):
    p = two
    asked = {"on": "id", "measures": {"pulse": ["highest", "lowest"]}}
    equations = [
        {"name": "ratio", "formula": "highest_pulse / (highest_pulse - lowest_pulse)"},
        {"name": "double", "formula": "ratio * 2"},
    ]
    found = p.combine("people", "visits", **asked, equations=equations)
    assert [e["kind"] for e in found["equations"]] == ["a number", "a number"]
    assert found["preview"]["rows"][0]["double"] == 6 and found["preview"]["rows"][1]["ratio"] is None
    saved = p.combine("people", "visits", **asked, equations=equations, save="all")
    assert any(n.startswith("ratio is blank in 2 of 3 rows") for n in saved["notes"])
    assert read(p, "all")["double"].to_list() == [6, None, None]
    # Another formula takes the place of the first, and a fix that somebody made stays.
    p.steps(
        "all",
        [*p.store.table_entry("all")["steps"], {"op": "derive", "name": "mine", "formula": "double + 1"}],
    )
    equations[0]["formula"] = "highest_pulse - lowest_pulse"
    p.combine("people", "visits", **asked, equations=equations, save="all")
    assert read(p, "all")["mine"].to_list() == [61, 1, None]
    # Without a word about them they stay, as in a pipeline. The same settings for other tables bring them along.
    p.combine("people", "visits", **asked, save="all")
    assert read(p, "all")["mine"].to_list() == [61, 1, None]
    p.combine("people", "visits", like="all", save="second")
    assert read(p, "second")["double"].to_list() == [60, 0, None]
    # An event in the log names them, without a value of the data.
    event = next(e for e in p.log() if e.get("table") == "all" and "equations" in e)
    assert event["equations"][1] == "double from ratio"


def test_an_equation_follows_a_new_name_of_a_column_behind_it(two):
    """The table keeps the name that it stored and gives it the new one in a step. An update works before and after."""
    p = two
    equations = [{"name": "twice", "formula": "average_pulse * 2"}, {"name": "more", "formula": "twice + 1"}]
    p.combine("people", "visits", on="id", measures={"pulse": ["average"]}, equations=equations, save="all")
    was = read(p, "all")["more"].to_list()
    for new in ("beat", "rate"):
        old = "pulse" if new == "beat" else "beat"
        p.steps("visits", [*p.store.table_entry("visits")["steps"], {"op": "rename", "names": {old: new}}])
        recipe = combine.saved(p.store, "all")
        assert recipe["equations"][0]["formula"] == f"average_{new} * 2"
        for _ in range(2):
            combine.save(p.store, "all", **{k: v for k, v in recipe.items() if k != "named"})
            assert read(p, "all")["more"].to_list() == was
            recipe = combine.saved(p.store, "all")
        assert f"average_{new}" in read(p, "all").columns


@pytest.mark.parametrize(
    ("equations", "says"),
    [
        ([("a", "highest_puls + 1")], "Did you mean highest_pulse"),
        ([("a", "a + 1")], "cannot use itself"),
        ([("a", "b + 1"), ("b", "highest_pulse + 1")], "b comes after a"),
        ([("area", "highest_pulse + 1")], "a column called area already"),
        ([("a", "highest_pulse +")], ""),
    ],
)
def test_an_equation_with_a_mistake(two, equations, says):
    asked = {"on": "id", "measures": {"pulse": ["highest"]}}
    asked["equations"] = [{"name": n, "formula": f} for n, f in equations]
    wrong = two.combine("people", "visits", **asked)["equations"][0][
        "wrong"
    ]  # and the rest is there to look at
    assert says in wrong
    with pytest.raises(PipelineError, match="The new column"):
        two.combine("people", "visits", **asked, save="all")
    assert "all" not in two.store.manifest()["tables"]


def test_the_log_says_who_wrote_a_summary_without_its_labels(two):
    own = [{"name": "bad days", "sql": "count(*) FILTER (WHERE mood = 'low')"}]
    two.combine("people", "visits", on="id", measures={"mood": ["share=low"]}, own=own, save="all")
    [event] = [e for e in two.log() if e["event"] == "tables combined"]
    assert event["summaries"] == ["share of mood"] and event["duckdb"] == duckdb.__version__
    assert event["own"] == [{"name": "bad days", "sql": "count(*) FILTER (WHERE mood = '…')", "by": "person"}]


def test_a_missing_value_is_not_blamed_on_the_one_row(tmp_path):
    """The highest minus the lowest of one row is 0, so only the missing value explains the blank."""
    p = lc.create(tmp_path / "p")
    pl.DataFrame({"id": ["a", "b", "c"]}).write_csv(tmp_path / "people.csv")
    pl.DataFrame({"id": ["a", "a", "b", "c"], "pulse": [50, 60, 70, None]}).write_csv(tmp_path / "visits.csv")
    for name in ("people", "visits"):
        p.add(tmp_path / f"{name}.csv")
    own = [{"name": "swing", "sql": "max(pulse) - min(pulse)"}, {"name": "sd", "sql": "stddev(pulse)"}]
    said = p.combine("people", "visits", on="id", repeats="summary", measures={}, own=own)["warnings"]
    swing, sd = (next(w for w in said if f"blank in {n}" in w) for n in ("swing", "sd"))
    assert "gets a blank in swing, because a value is missing" in swing and "one row" not in swing
    assert "2 of 3" in sd and "1 of them because of one row alone" in sd
    assert "because a value is missing" in tried(p, "max(pulse) - min(pulse)", groups=3)["note"]


# ---- tried while it is written


def tried(p, text, **asked):
    return try_summary.check(p.store, text, base="people", tables=["visits"], on=[["id", "id"]], **asked)


def test_tried_on_a_few_groups(two):
    found = tried(two, "stddev(pulse)", groups=5)
    assert found["kind"] == "number" and found["reads"] == ["pulse"] and found["columns"] == ["pulse"]
    ben, ann = found["groups"]  # the one with a single row comes first
    assert (ben["who"], ben["value"], ben["count"], ben["rows"]) == ("ben", None, 1, [{"pulse": 50}])
    assert ann["value"] == pytest.approx(15.275, abs=1e-3) and ann["holes"] == 1 and len(ann["rows"]) == 4
    assert found["note"] == "1 of 2 values of id gets a blank, because it has one row."
    assert [g["who"] for g in tried(two, "stddev(pulse)", groups=5, blank=True)["groups"]] == ["ben"]


def test_an_expression_for_each_row_can_become_an_equation(two):
    assert tried(two, "pulse * 2")["each_row"] and "wrong" in tried(two, "pulse * 2")
    assert tried(two, "max(puls)")["at"] == {"from": 4, "to": 8, "near": "puls", "instead": "pulse"}
    assert "sum" in tried(two, "sum(mood)")["wrong"]


def test_a_doubtful_own_summary_says_why(tmp_path):
    p = project(
        tmp_path, people={"id": [1, 2]}, visits={"id": [1, 1, 2], "age": [30, 31, 40], "side": [1, 2, 1]}
    )
    found = p.combine("people", "visits", on="id", repeats="summary", measures={"age": ["average"]},
                      own=[{"name": "ages", "sql": "sum(age)"}])  # fmt: skip
    assert any("Your summary ages has sum of age. age looks like an age" in w for w in found["warnings"])


def test_saved_for_all_projects(two, tmp_path):
    two.save_for_all("summary", "reach", table="visits", sql="max(pulse) - min(pulse)")
    [one] = two.saved("summary", table="visits")
    assert (
        one["words"] == ["(max(pulse) - min(pulse))"]
        and one["needs"] == {"pulse": "number"}
        and not one["missing"]
    )
    with pytest.raises(PipelineError, match="not available here"):
        two.save_for_all("summary", "bad", table="visits", sql="max(getenv(mood))")


# ---- the other doors


def test_in_python_and_on_the_command_line(two, capsys):
    found = two.try_summary("people", "visits", "max(pulse) - min(pulse)", on="id")
    assert {g["who"]: g["value"] for g in found["groups"]} == {"ann": 30, "ben": 0}
    wanted = {"measures": {"pulse": ["last", "share_above=60"]}, "order": "day"}
    written = {"own": {"reach": "max(pulse) - min(pulse)"}, "equations": {"twice": "reach * 2"}}
    two.combine("people", "visits", "here", on="id", **wanted, **written)
    there = [
        "combine",
        "-p",
        str(two.store.path),
        "people",
        "visits",
        "--on",
        "id",
        "--order",
        "day",
        "--measure",
    ]
    there += [
        "pulse=last,share_above=60",
        "--own",
        "reach=max(pulse) - min(pulse)",
        "--equation",
        "twice=reach * 2",
    ]
    assert main([*there]) == 0
    assert "twice is blank in 1 of these 3 rows" in capsys.readouterr().out
    assert main([*there, "--save", "there"]) == 0
    here, there = (two.frame(t) for t in ("here", "there"))
    assert here.equals(there) and here["twice"].to_list() == [60, 0, None]
    save = ["saved", "summary", "-p", str(two.store.path), "reach", "visits", "max(pulse) - min(pulse)"]
    assert main(save) == 0 and "reach" in capsys.readouterr().out
    assert main(["saved", "show", "summary", "reach"]) == 0
    assert "max(pulse) - min(pulse)" in capsys.readouterr().out
