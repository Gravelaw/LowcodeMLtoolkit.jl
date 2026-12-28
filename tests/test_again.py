"""Next month's file: everything that was made from the table is made again, or nothing is."""

import datetime
import inspect
import time

import numpy as np
import polars as pl
import pytest

import lowcodeml as lc
from lowcodeml import (
    actions,
    again,
    chartmaker,
    dashboards,
    data,
    figures,
    methods,
    report,
    reshape,
    several,
    space,
    sql,
    testlog,
    training,
)
from lowcodeml.cli import main
from lowcodeml.portable import PipelineError
from lowcodeml.words import p_text

FEB = 'day >= "2026-02-01" and day < "2026-03-01"'
JAN = 'day >= "2026-01-01" and day < "2026-02-01"'
MAR = 'day >= "2026-03-01" and day < "2026-04-01"'
SQL = "SELECT region, sum(amount) AS total FROM sales GROUP BY region ORDER BY region"


def month(number: int, seed: int, per_day: int = 8) -> pl.DataFrame:
    rng, rows = np.random.default_rng(seed), []
    day = datetime.date(2026, number, 1)
    while day.month == number:
        for _ in range(per_day):
            region = ["west", "east", "north"][rng.integers(3)]
            rows.append(
                {
                    "day": day,
                    "region": region,
                    "product": f"p{rng.integers(6)}",
                    "amount": round(float(rng.normal(100 + 12 * number + 25 * (region == "west"), 20)), 2),
                }
            )
        day += datetime.timedelta(days=1)
    return pl.DataFrame(rows)


@pytest.fixture
def files(tmp_path):
    first = pl.concat([month(1, 1), month(2, 2)])
    first.write_csv(tmp_path / "sales.csv")
    pl.concat([first, month(3, 3)]).write_csv(tmp_path / "march.csv")
    products = {"product": [f"p{i}" for i in range(6)], "cost": [10.0, 20.0, 30.0, 40.0, 50.0, 60.0]}
    pl.DataFrame(products).write_csv(tmp_path / "products.csv")
    return tmp_path


def project(files, name, sales="sales.csv", last=FEB, before=JAN, task="analysis"):
    """A project on one of the files, made by hand from the first step to the report."""
    p = lc.create(files / name, task=task)
    p.add(files / sales, "sales")
    p.add(files / "products.csv")
    p.steps("sales", [{"op": "derive", "name": "taxed", "formula": "amount * 1.2"}])
    p.combine("sales", "products", save="full", on="product")
    sql.save_query(p.store, SQL, "totals")
    sql.save_query(p.store, "SELECT max(total) AS most FROM totals", "most")
    p.save_copy("full", "kept")
    p.steps("kept", [{"op": "filter", "formula": last}])
    for tool, asked in (
        ("summarize", {"table": "sales", "by": ["region"], "value": "amount", "where": last}),
        ("compare_groups", {"table": "full", "value": "amount", "group": "region"}),
        ("query", {"sql": SQL}),
        (
            "explain_change",
            {"table": "sales", "value": "amount", "before": before, "after": last, "segments": ["region"]},
        ),
        ("summarize", {"table": "sales", "by": ["region"], "value": "amount", "where": JAN}),
        ("summarize", {"table": "products", "by": ["product"], "value": "cost"}),
    ):
        found = report.finding_of(p.store, tool, asked)
        report.keep_finding(p.store, None, found, name=(tool, asked))
    return p


def numbers(p):
    return [{n["name"]: n["said"] for n in figures.of_result(f, p_text)} for f in report.findings(p.store)]


def rows(p, table):
    return data.scoped_scan(p.store, table)[0].collect()


TABLES = ("sales", "full", "totals", "most", "kept")


def test_the_same_file_changes_nothing(files):
    p = project(files, "one")
    before, manifest = numbers(p), p.store.manifest()
    out = again.again(p.store, "sales", files / "sales.csv")
    assert out["same"] and out["words"] == "This is the file from before, so no number changed."
    assert not out["results"] and out["report"] is None and len(several.reports(p.store)) == 1
    assert numbers(p) == before and p.store.manifest() == manifest
    assert [line["file"] for line in again.renewals(p.store)] == ["sales.csv"]


def test_next_month_is_the_same_as_a_project_made_by_hand(files):
    p = project(files, "one")
    old, tests = numbers(p), len(testlog.test_log(p.store))
    revision = p.store.manifest()["revision"]
    out = again.again(p.store, "sales", files / "march.csv")
    by_hand = project(files, "two", "march.csv", MAR, FEB)
    assert p.store.manifest()["revision"] == revision + 1
    for table in TABLES:
        assert rows(p, table).equals(rows(by_hand, table)), table
        assert not data.outdated(p.store, table)
    # The new report has the new numbers, and the one from before keeps its own.
    assert out["report"]["title"] == "one: findings, march"
    assert numbers(p) == numbers(by_hand)
    assert [f["title"] for f in report.findings(p.store)] == [
        f["title"] for f in report.findings(by_hand.store)
    ]
    several.open_report(p.store, "first")
    assert numbers(p) == old
    assert out["tables"][0]["table"] == "sales" and {t["table"] for t in out["tables"]} == {*TABLES}
    assert [r["place"] for r in out["results"]] == [1, 2, 3, 4, 5]
    assert any("was" in line for r in out["results"] for line in r["lines"])
    assert ("Feb 2026", "Mar 2026") in {(m["was"], m["now"]) for m in out["moved"]}
    assert any(JAN in line for line in out["fixed"])
    assert len(testlog.test_log(p.store)) > tests
    [line] = again.renewals(p.store)
    assert line["file"] == "march.csv" and set(line["tables"]) == {*TABLES} and line["results"]


def test_the_same_report_keeps_words_and_shows_what_it_was(files):
    p = project(files, "one")
    first = report.findings(p.store)[0]
    report.comment_on(p.store, first["id"], "West leads.")
    out = again.again(p.store, "sales", files / "march.csv", same_report=True)
    assert out["report"] is None and len(several.reports(p.store)) == 1
    now = report.findings(p.store)[0]
    assert now["id"] == first["id"] and now["comment"] == "West leads." and now["former"]["lines"]
    assert not report.changed(p.store, now) and "Mar 2026" in str(now["title"]) + str(out["moved"])


@pytest.mark.parametrize("at", ["import", "results", "place"])
def test_a_stop_leaves_everything_as_it_was(files, monkeypatch, at):
    p = project(files, "one")
    manifest, before = p.store.manifest(), numbers(p)

    def files_of():
        return {
            str(f.relative_to(p.store.path)): f.read_bytes()
            for f in p.store.path.rglob("*")
            if f.is_file() and not any(x in f.parts for x in (".tmp", "overviews")) and "view-" not in f.name
        }

    there = files_of()

    def stop(*a, **k):
        raise KeyboardInterrupt

    where = {"import": (again, "in_order"), "results": (again, "_state"), "place": (again.Draft, "place")}[at]
    if at == "import":
        monkeypatch.setattr(again.combine, "save", stop)
    elif at == "results":
        monkeypatch.setattr(again.renewal, "ask", stop)
    else:
        monkeypatch.setattr(*where, stop)
    with pytest.raises(KeyboardInterrupt):
        again.again(p.store, "sales", files / "march.csv")
    assert p.store.manifest() == manifest and numbers(p) == before and files_of() == there


def test_a_missing_column_stops_it(files):
    p = project(files, "one")
    pl.read_csv(files / "march.csv").drop("product").write_csv(files / "short.csv")
    before = p.store.manifest()
    found = again.look(p.store, "sales", files / "short.csv")
    assert found["missing"] == ["product"]
    with pytest.raises(PipelineError, match=r"full could not be made again.*Nothing was changed"):
        again.again(p.store, "sales", files / "short.csv")
    pl.read_csv(files / "march.csv").drop("amount").write_csv(files / "short.csv")
    with pytest.raises(PipelineError, match="no column amount"):
        again.look(p.store, "sales", files / "short.csv")
    assert p.store.manifest() == before


def test_look_changes_nothing_and_lists_what_hangs_on_the_table(files):
    p = project(files, "one")
    p.save_chart("Last month", p.chart("sales", across="region", up="amount", where=FEB))
    before, there = p.store.manifest(), {f.name for f in (p.store.path / "data").iterdir()}
    found = again.look(p.store, "sales", files / "march.csv")
    assert (found["before"]["rows"], found["rows"], found["same_file"]) == (59 * 8, 90 * 8, False)
    hangs = found["hangs"]
    assert {t["table"]: t["kind"] for t in hangs["tables"]} == {
        "full": "combination",
        "totals": "SQL table",
        "most": "SQL table",
        "kept": "copy",
    }
    assert [t["table"] for t in hangs["tables"]].index("totals") < [
        t["table"] for t in hangs["tables"]
    ].index("most")
    assert hangs["charts"] == ["Last month"] and len(hangs["results"]) == 5
    assert p.store.manifest() == before and {f.name for f in (p.store.path / "data").iterdir()} == there


def test_filters_of_saved_charts_and_dashboards_move_with_the_last_month(files):
    p = project(files, "one")
    p.save_chart("Last month", p.chart("sales", across="region", up="amount", where=FEB))
    p.save_chart("January", p.chart("sales", across="region", up="amount", where=JAN))
    dashboards.add_to_dashboard(p.store, "Board", "sales", {"across": "region", "up": "amount", "where": FEB})
    out = again.again(p.store, "sales", files / "march.csv")
    where = {c["name"]: c["settings"]["where"] for c in chartmaker.saved_charts(p.store)["charts"]}
    assert where == {"Last month": MAR, "January": JAN}
    [chart] = dashboards.saved_dashboard(p.store, "Board")["charts"]
    assert chart["settings"]["where"] == MAR
    assert {m["what"] for m in out["moved"]} >= {
        "The chart Last month",
        "The dashboard Board",
        "The fix of kept",
    }


def test_test_rows_and_runs(files):
    p = lc.create(files / "model", task="regression")
    p.add(files / "sales.csv", "sales")
    p.roles("sales", amount="target", day="ignore")
    p.split("sales", seed=5)
    run = p.train("ridge")
    old = training.get_split(p.store)
    asked = {"table": "sales", "by": ["region"], "value": "amount"}
    for tool, params in (("summarize", asked), ("summary", {"run": run["id"]})):
        report.keep_finding(p.store, None, report.finding_of(p.store, tool, params), name=(tool, params))
    out = again.again(p.store, "sales", files / "march.csv")
    new = training.get_split(p.store)
    assert new["id"] != old["id"] and new["settings"] == old["settings"] and out["test_rows"] == ["sales"]
    assert not out["runs"] and [line["title"] for line in out["left"]]
    # The result stands on the rows to learn from, as before.
    assert sum(r["rows"] for r in report.findings(p.store)[0]["rows"]) == new["rows"]["dev"]
    assert len(training.list_runs(p.store)) == 1

    (files / "again").mkdir()
    pl.concat([pl.read_csv(files / "march.csv"), pl.read_csv(files / "sales.csv").head(50)]).write_csv(
        files / "april.csv"
    )
    p.train("ridge")
    out = again.again(p.store, "sales", files / "april.csv", runs=True, title="April")
    [made] = out["runs"]
    assert training.get_run(p.store, made["run"])["split"] == training.get_split(p.store)["id"]
    assert out["report"]["title"] == "April" and "not ranked" in out["words"]


def test_without_a_file_only_what_is_out_of_date(files):
    p = project(files, "one")
    p.add(files / "march.csv", "sales")
    assert data.outdated(p.store, "most") == ["totals"]
    out = again.again(p.store, "most", same_report=True)
    assert {t["table"] for t in out["tables"] if t["changed"]} == {"totals", "most"}
    out = again.again(p.store, "sales", same_report=True)
    assert not any(data.outdated(p.store, t) for t in TABLES)
    assert not any(report.changed(p.store, f) for f in report.findings(p.store))


def test_what_was_made_from_others_takes_no_file(files):
    p = project(files, "one")
    with pytest.raises(
        PipelineError,
        match=r"full was not read from a file, it is a combination.*products.*sales",
    ):
        again.again(p.store, "full", files / "march.csv")
    with data.contextlib.suppress(PipelineError), again.held(p.store.path / ".pipeline.lock", "busy"):
        with pytest.raises(PipelineError, match="being updated"):
            again.again(p.store, "sales", files / "march.csv")
        with pytest.raises(PipelineError, match="being updated"):
            space.free_space(p.store, ["x"])


def test_from_the_command_line_and_python(files, capsys):
    p = project(files, "typed")
    folder = ["-p", str(p.store.path)]
    before = p.look_again("sales")
    assert before["file"] is None and before["hangs"]["tables"]
    with pytest.raises(PipelineError, match="need a file"):
        p.look_again("sales", options={"sheet": "x"})
    capsys.readouterr()
    assert main(["again", "sales", str(files / "march.csv"), "--look", *folder]) == 0
    said = capsys.readouterr().out
    assert "720 rows" in said and "Made from sales:" in said and not p.renewals()
    assert main(["again", "sales", str(files / "march.csv"), "--title", "March", *folder]) == 0
    said = capsys.readouterr().out
    assert "“March”" in said and "filter moved" in said and "warning" in said
    assert p.renewals("sales")[0]["file"] == "march.csv"
    assert main(["again", "sales", *folder]) == 0
    assert "up to date" in capsys.readouterr().out


# ---- what must not happen without a word


def people(rows=60, each=1, last=2):
    """`each` rows per person, on days until the end of the month `last`."""
    days = [datetime.date(2026, 1, 1) + datetime.timedelta(days=i) for i in range(28 * last)]
    rng = np.random.default_rng(last)
    return pl.DataFrame(
        {
            "person": [i for i in range(rows) for _ in range(each)],
            "day": [days[i % len(days)] for i in range(rows * each)],
            "cents": rng.integers(100, 200, rows * each),
        }
    )


def test_a_join_that_begins_to_repeat_rows_asks_first(tmp_path):
    p = lc.create(tmp_path / "p", task="analysis")
    people().write_csv(tmp_path / "t.csv")
    pl.DataFrame({"person": range(60), "budget": [100] * 60}).write_csv(tmp_path / "budget.csv")
    p.add(tmp_path / "t.csv")
    p.add(tmp_path / "budget.csv")
    p.combine("budget", "t", save="joined", on="person")
    sql.save_query(p.store, "SELECT sum(budget) AS total FROM joined", "money")
    people(each=2).write_csv(tmp_path / "twice.csv")
    manifest = p.store.manifest()
    with pytest.raises(
        PipelineError, match=r"none was repeated.*accept_repeats.*Nothing was changed"
    ) as error:
        p.again("t", tmp_path / "twice.csv")
    assert error.value.code == "repeats" and p.store.manifest() == manifest

    # The same after the file came in by "Add data": the rows from before still say what was so.
    p.add(tmp_path / "twice.csv", "t")
    with pytest.raises(PipelineError, match="none was repeated"):
        p.again("t")
    out = p.again("t", accept_repeats=True)
    [joined] = [t for t in out["tables"] if t["table"] == "joined"]
    assert joined["rows"] == 120 and any("are repeated" in s for s in joined["says"])
    people(each=2, last=3).write_csv(tmp_path / "next.csv")
    out = p.again("t", tmp_path / "next.csv")  # known by now, so nothing is asked
    assert not any("are repeated" in s for t in out["tables"] for s in t["says"])


def test_a_join_that_repeats_much_more_asks_too(tmp_path):
    p = lc.create(tmp_path / "p", task="analysis")
    pl.concat([people(), people().head(1)]).write_csv(tmp_path / "t.csv")  # one person is there twice
    pl.DataFrame({"person": range(60), "budget": [100] * 60}).write_csv(tmp_path / "budget.csv")
    p.add(tmp_path / "t.csv")
    p.add(tmp_path / "budget.csv")
    p.combine("budget", "t", save="joined", on="person", repeats="each")
    pl.concat([people(last=3), people(last=3).head(3)]).write_csv(tmp_path / "next.csv")
    out = p.again("t", tmp_path / "next.csv")  # a little more is no question, but it is said
    [joined] = [t for t in out["tables"] if t["table"] == "joined"]
    note = "1.05 rows per match now, 1.02 before: totals of the first table count these rows more than once."
    assert note in joined["says"]
    out = p.again("t", tmp_path / "next.csv", same_report=True)  # as often as before: nothing to say
    assert not any("rows per match" in s for t in out["tables"] for s in t["says"])
    people(each=2).write_csv(tmp_path / "twice.csv")
    manifest = p.store.manifest()
    with pytest.raises(PipelineError, match=r"2 rows per match now, 1\.05 before.*accept_repeats") as error:
        p.again("t", tmp_path / "twice.csv")
    assert error.value.code == "repeats" and p.store.manifest() == manifest
    out = p.again("t", tmp_path / "twice.csv", accept_repeats=True)
    [joined] = [t for t in out["tables"] if t["table"] == "joined"]
    assert joined["rows"] == 120 and any("2 rows per match now" in s for s in joined["says"])


def test_a_new_visit_is_asked_about(tmp_path):
    def visits(count):
        return pl.DataFrame({"person": range(80), **{f"visit_{i}": [i] * 80 for i in range(1, count + 1)}})

    for answer, size in (("fold", 320), ("leave", 240)):
        p = lc.create(tmp_path / answer, task="analysis")
        visits(3).write_csv(tmp_path / "wide.csv")
        p.add(tmp_path / "wide.csv")
        reshape.save(p.store, "long", "wide", way="rows", families=["visit"])
        visits(4).write_csv(tmp_path / "wider.csv")
        with pytest.raises(
            PipelineError, match=r"visit_4.*was not there before.*Nothing was changed"
        ) as error:
            p.again("wide", tmp_path / "wider.csv")
        assert error.value.code == "new_columns"
        out = p.again("wide", tmp_path / "wider.csv", new_columns=answer)
        assert out["tables"][-1]["rows"] == size
        assert ("visit_4" in rows(p, "long").columns) == (answer == "leave")
        visits(4).with_columns(pl.col("visit_1") + 1).write_csv(tmp_path / "wider.csv")
        assert p.again("wide", tmp_path / "wider.csv")["tables"][-1]["rows"] == size  # settled


@pytest.mark.parametrize(
    "text, found",
    [
        ("day >= '2026-02-01' AND day < '2026-03-01'", ["2026-02-01", "2026-03-01"]),
        ("month(day) == 2", ["month(day) == 2"]),
        ("month(CAST(day AS DATE)) = 2", ["month(CAST(day AS DATE)) = 2"]),
        ("extract(month FROM day) IN (1, 2)", ["extract(month FROM day) IN (1, 2)"]),
        ("date_part('year', day) = 2026", ["date_part('year', day) = 2026"]),
        ("2 = month(day)", ["2 = month(day)"]),
        ("strftime(day, '%Y-%m') = '2026-02'", ["2026-02"]),
        ("month(day) == month(other)", []),
        ("SELECT month(day) AS month, sum(x) FROM t GROUP BY month", []),
        ("strftime(day,'%m')='02'", ["strftime(day,'%m')='02'"]),
        ("strftime(day, '%a') = 'Mon'", []),
        ("day >= make_date(2026, 2, 1)", ["make_date(2026, 2, 1)"]),
        ("make_date(year(day), 2, 1)", []),
        ("monthname(day) = 'February'", ["monthname(day) = 'February'"]),
        ("'February' = monthname(day)", ["'February' = monthname(day)"]),
        ("monthname(day) NOT IN ('May', 'June')", ["monthname(day) NOT IN ('May', 'June')"]),
        ("datepart('month', day) = 2", ["datepart('month', day) = 2"]),
        ("weekofyear(day) BETWEEN 5 AND 8", ["weekofyear(day) BETWEEN 5 AND 8"]),
        ("day >= '2026/02/01'", ["2026/02/01"]),
        ("phone = '555-1234'", []),
    ],
)
def test_dates_that_stay_are_found(text, found):
    assert again._dates(text) == found


def test_fixed_dates_in_tables_are_named(files):
    p = project(files, "one")
    text = "SELECT * FROM sales WHERE day >= '2026-02-01' AND day < '2026-03-01'"
    sql.save_query(p.store, text, "february")
    p.save_copy("sales", "second")
    p.steps("second", [{"op": "filter", "formula": "month(day) == 2"}])
    looked = p.look_again("sales", files / "march.csv")
    fixed = {t["table"]: t["fixed"] for t in looked["hangs"]["tables"]}
    assert "2026-02-01" in fixed["february"][0] and "month(day) == 2" in fixed["second"][0]
    out = p.again("sales", files / "march.csv")
    said = " ".join(out["fixed"])
    assert "february has a fixed date in its SQL: 2026-02-01 and 2026-03-01" in said
    assert "The fix of second keeps the rows where month(day) == 2" in said


def test_the_last_week_moves(files):
    week = 'day >= "2026-02-23" and day < "2026-03-02"'  # until Sunday, and the file ends on Saturday
    early = 'day >= "2026-02-09" and day < "2026-02-16"'
    p = project(files, "one", last=week, before=early)
    out = p.again("sales", files / "march.csv", same_report=True)
    # 30 and 31 March are the begin of a week, so the last whole one begins on the 23rd.
    assert {(m["was"], m["now"]) for m in out["moved"]} == {
        ("the week from 2026-02-23", "the week from 2026-03-23"),
        ("the week from 2026-02-09", "the week from 2026-03-09"),
    }
    assert rows(p, "kept")["day"].min() == datetime.date(2026, 3, 23)


def test_filters_move_when_the_rows_came_first(files, monkeypatch):
    """By "Add data", or by a stop between the new tables and the report."""
    want = numbers(project(files, "hand", "march.csv", MAR, FEB))
    p = project(files, "added")
    p.add(files / "march.csv", "sales")
    out = p.again("sales", same_report=True)
    assert out["moved"] and numbers(p) == want
    assert not p.again("sales", same_report=True)["moved"]  # once is enough

    p = project(files, "stopped")

    def stop(*a, **k):
        raise KeyboardInterrupt

    with monkeypatch.context() as m:
        m.setattr(again.testlog, "log_waiting", stop)
        with pytest.raises(KeyboardInterrupt):
            p.again("sales", files / "march.csv", same_report=True)
    assert rows(p, "kept")["day"].min() == datetime.date(2026, 3, 1)
    out = p.again("sales", files / "march.csv", same_report=True)
    assert out["same"] and "no number changed" not in out["words"] and out["results"]
    assert numbers(p) == want and not any("2026-03-01" in f for f in out["fixed"])


def test_another_unit_is_named(tmp_path):
    p = lc.create(tmp_path / "p", task="analysis")
    people().write_csv(tmp_path / "t.csv")
    p.add(tmp_path / "t.csv")
    people(last=3).write_csv(tmp_path / "same.csv")
    people(last=3).with_columns(pl.col("cents") * 100).write_csv(tmp_path / "other.csv")
    assert p.look_again("t", tmp_path / "same.csv")["units"] == []
    [said] = p.look_again("t", tmp_path / "other.csv")["units"]
    assert "usual cents" in said and "times as large" in said
    assert said in p.again("t", tmp_path / "other.csv")["tables"][0]["says"]


def test_survival_keeps_the_time_it_was_asked_about(tmp_path):
    def rows_of(seed):
        rng = np.random.default_rng(seed)
        x = rng.normal(size=300)
        time = np.ceil(rng.exponential(100 * seed * np.exp(-0.5 * x))) + 1
        return pl.DataFrame({"id": range(300), "x": x, "time": time, "died": rng.random(300) < 0.7})

    p = lc.create(tmp_path / "p", task="survival")
    rows_of(1).write_csv(tmp_path / "one.csv")
    rows_of(3).write_csv(tmp_path / "two.csv")
    p.add(tmp_path / "one.csv", "t")
    p.roles("t", id="id", time="target", died="event")
    p.split("t")
    chosen, found = p.train("cox", at=30), p.train("cox")
    out = p.again("t", tmp_path / "two.csv", runs=True)
    new = {r["like"]: training.get_run(p.store, r["run"]) for r in out["runs"]}
    notes = {r["like"]: r["note"] for r in out["runs"]}
    assert new[chosen["id"]]["spec"]["times"][0] == 30 and new[chosen["id"]]["at"] == 30
    assert notes[chosen["id"]] is None and "nobody chose one" in notes[found["id"]]
    assert new[found["id"]]["spec"]["times"][0] != found["spec"]["times"][0]


def test_forecasts_and_groups_are_made_again(files, tmp_path):
    days = [datetime.date(2025, 1, 1) + datetime.timedelta(days=i) for i in range(260)]
    level = 50 + 10 * np.sin(np.arange(260) * 2 * np.pi / 7) + np.random.default_rng(0).normal(size=260)
    table = pl.DataFrame({"day": days, "sold": level})
    p = lc.create(tmp_path / "ahead", task="forecasting")
    table.head(200).write_csv(tmp_path / "a.csv")
    table.write_csv(tmp_path / "b.csv")
    p.add(tmp_path / "a.csv", "t")
    p.roles("t", day="time", sold="target")
    p.split("t", horizon=7)
    run = p.train("ridge")
    out = p.again("t", tmp_path / "b.csv", runs=True)
    assert not out["runs_failed"]
    new = training.get_run(p.store, out["runs"][0]["run"])
    assert new["spec"]["params"] == run["spec"]["params"] and new["rows"] > run["rows"]

    p = project(files, "groups")
    p.find_groups("sales", 3, features=["amount"])
    p.find_groups("sales", features=["amount"])
    p.find_unusual("sales", 0.02, features=["amount"])
    out = p.again("sales", files / "march.csv", runs=True)
    assert not out["runs_failed"] and len(out["runs"]) == 3
    made = [training.get_run(p.store, r["run"]) for r in out["runs"]]
    assert all(r["rows"] == rows(p, "sales").height for r in made)
    assert sorted(bool(r.get("chosen_by")) for r in made) == [False, False, True]
    assert len(p.look_again("sales")["hangs"]["runs"]) == 3  # those of the old rows are not offered again


def test_a_table_that_comes_without_new_test_rows_says_so(tmp_path):
    p = lc.create(tmp_path / "p", task="regression")
    people(rows=200).write_csv(tmp_path / "t.csv")
    p.add(tmp_path / "t.csv")
    p.roles("t", cents="target")
    p.save_query("SELECT person, cents * 2 AS twice FROM t", "doubled")
    people(rows=150, last=3).write_csv(tmp_path / "beside.csv")
    p.add(tmp_path / "beside.csv", "beside")
    p.split("t")
    people(rows=200, last=3).write_csv(tmp_path / "next.csv")
    out = p.again("t", tmp_path / "next.csv")
    [doubled] = [t for t in out["tables"] if t["table"] == "doubled"]
    assert doubled["rows"] < 200 and any("is made without the" in s for s in doubled["says"])
    out = p.again("t", tmp_path / "t.csv")
    assert not any("is made without" in s for t in out["tables"] for s in t["says"])
    # A table that was not made again holds back the new test rows that are in it, and no old ones.
    p.again("t", tmp_path / "next.csv")
    beside = p.store.manifest()["tables"]["beside"].get("locked")
    data_locks = data.locks(p.store.manifest())
    assert beside["from"]["t"]["split"] == data_locks["t"]


def test_a_forecast_keeps_every_setting_of_its_test_rows(tmp_path):
    """The run made again has the scores of one made by hand with the same settings."""
    days = [datetime.date(2025, 1, 1) + datetime.timedelta(days=i) for i in range(260)]
    rng, parts = np.random.default_rng(0), []
    for shop, area in (("a", "west"), ("b", "west"), ("c", "east")):
        sold = 50 + 10 * np.sin(np.arange(260) * 2 * np.pi / 7) + rng.normal(size=260)
        parts.append(pl.DataFrame({"day": days, "shop": shop, "area": area, "sold": sold}))
    whole = pl.concat(parts)
    whole.filter(pl.col("day") < days[240]).write_csv(tmp_path / "a.csv")
    whole.write_csv(tmp_path / "b.csv")
    asked = {"horizon": 4, "folds": 3, "delay": 2, "step": 5, "level": 0.6, "season": 7}
    asked |= {
        "events": {"2025-08-30": "Fair", "2025-05-01": "May Day"},
        "before_events": 1,
        "after_events": 2,
    }
    asked |= {"every": "day", "gaps": "zero", "combine": "sum", "levels": ["area"], "seed": 3}

    def ready(name, file):
        p = lc.create(tmp_path / name, task="forecasting")
        p.add(tmp_path / file, "t")
        p.roles("t", day="time", sold="target", shop="group", area="fixed")
        p.split("t", **asked)
        return p, p.train("ridge")

    p, _ = ready("again", "a.csv")
    out = p.again("t", tmp_path / "b.csv", runs=True)
    assert not out["runs_failed"]
    new = training.get_run(p.store, out["runs"][0]["run"])
    q, by_hand = ready("hand", "b.csv")
    settings = [training.get_split(s.store, r["split"])["settings"] for s, r in ((p, new), (q, by_hand))]
    assert settings[0] == settings[1] and settings[0]["delay"] == 2 and settings[0]["levels"]
    assert new["summary"] == by_hand["summary"]


def test_no_setting_of_test_rows_can_get_lost(tmp_path):
    """A setting that `split_options` does not know stops it, and none that `make_split` takes is left out."""
    how = {"strategy": "horizon", "horizon": 4, "season": 7, "second_season": 365, "level": 0.5, "last": 9}
    how["events"] = {"days": [["2025-05-01", "May Day"]], "before": 1, "after": 2}
    options = training.split_options({"settings": how, "classes": None})
    assert options["season"] == [7, 365] and options["events"] == [["2025-05-01", "May Day"]]
    assert (options["before_events"], options["after_events"], options["level"]) == (1, 2, 0.5)
    with pytest.raises(PipelineError, match="lunar"):
        training.split_options({"settings": how | {"lunar": True}, "classes": None})
    taken = inspect.signature(training.make_split).parameters.keys()
    assert not taken & training._FROM_THE_TABLE


def test_a_table_beside_that_loses_rows_is_named(tmp_path, capsys):
    p = lc.create(tmp_path / "p", task="regression")
    people(rows=200).write_csv(tmp_path / "t.csv")
    p.add(tmp_path / "t.csv")
    p.roles("t", cents="target")
    people(rows=150, last=3).write_csv(tmp_path / "beside.csv")
    p.add(tmp_path / "beside.csv", "beside")
    p.split("t")
    p.add_to_report("Cents by day", "summarize", table="beside", by=["day"], value="cents")
    before = data.scoped_file(p.store, "beside")[2]["total"]
    people(rows=200, last=3).write_csv(tmp_path / "next.csv")
    time.sleep(1.1)  # moments are kept in whole seconds
    assert main(["again", "t", str(tmp_path / "next.csv"), "-p", str(p.store.path)]) == 0
    shown = capsys.readouterr().out
    now_ = data.scoped_file(p.store, "beside")[2]["total"]
    assert before == 149 and now_ < before  # one row is the same as a test row of t
    assert f"beside: It shows {now_} rows now, before {before}" in shown and "Cents by day" in shown
    [result] = [f for f in report.findings(p.store) if f["title"] == "Cents by day"]
    assert "Other rows of beside are held back" in report.changed(p.store, result)
    assert p.again("t")["beside"] == []


def test_a_result_is_marked_when_other_rows_are_held_back(tmp_path):
    """Not when t gets a file of others: the same rows stay test rows beside it. Also when nothing is held back any
    more, and when an earlier file brings back its test rows of then."""
    p = lc.create(tmp_path / "p", task="regression")
    whole = people(rows=1200)
    for name, ids in {"t": (0, 700), "other": (900, 1200), "more": (0, 900)}.items():
        whole.filter(pl.col("person").is_between(*ids, closed="left")).write_csv(tmp_path / f"{name}.csv")
    p.add(tmp_path / "t.csv")
    p.add(tmp_path / "t.csv", "beside")
    p.roles("t", cents="target")
    p.split("t")

    def keep(title):
        p.add_to_report(title, "summarize", table="beside", by=["day"], value="cents")
        one = next(f for f in report.findings(p.store) if f["title"] == title)
        assert report.changed(p.store, one) is None
        return one

    first = keep("First")
    out = p.again("t", tmp_path / "other.csv")
    assert report.changed(p.store, first) is None and out["beside"] == []
    p.again("t", tmp_path / "more.csv")
    second = keep("Second")
    p.again("t", tmp_path / "t.csv")
    assert "held back" in report.changed(p.store, second) and report.changed(p.store, first) is None
    assert report.before_the_lock(p.store, second) and not report.before_the_lock(p.store, first)
    p.add_to_report("On t itself", "summarize", table="t", by=["day"], value="cents")
    assert "Charts and tests did not use them." in str(methods.methods(p.store))
    # The split of these rows is older than the result, and still not the one it was made with.
    p.again("t", tmp_path / "more.csv", results_too=False)
    assert "may have used some of these" in str(methods.methods(p.store))
    p.again("t", tmp_path / "t.csv")
    old = {
        **first,
        "made": {k: {a: b for a, b in v.items() if a != "held"} for k, v in first["made"].items()},
    }
    assert report.changed(p.store, old) is None  # kept before it was written down: by the time alone
    actions.set_task(p.store, "analysis")
    assert "none now" in report.changed(p.store, first)
