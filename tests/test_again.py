"""Next month's file: everything that was made from the table is made again, or nothing is."""

import datetime

import numpy as np
import polars as pl
import pytest

import lowcodeml as lc
from lowcodeml import (
    again,
    chartmaker,
    dashboards,
    data,
    figures,
    report,
    several,
    space,
    sql,
    stats,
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
    old, tests = numbers(p), len(stats.test_log(p.store))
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
    assert len(stats.test_log(p.store)) > tests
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
