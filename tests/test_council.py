"""Faults that the council of 2026-12-30 found. All rows here are made up."""

import datetime as dt
import errno
import subprocess

import numpy as np
import polars as pl
import pytest
from fastapi.testclient import TestClient
from test_repairs import file

import lowcodeml as lc
from lowcodeml import (
    PipelineError,
    apart,
    chartmaker,
    charts,
    clean,
    combine,
    data,
    explore,
    formulas,
    jobs,
    project,
    refresh,
    registry,
    report_page,
    serve,
    shapes,
    space,
    stats,
    store_files,
    stream,
    survival,
    watch,
)
from lowcodeml import portable as core
from lowcodeml.cli import main


def made(tmp_path, columns, name="t", **more):
    p = lc.create(tmp_path / "p", **more)
    p.add(file(tmp_path, name, columns), name)
    return p


def rows(p, table="t"):
    return store_files.scan(data.view_path(p.store, table)).collect()


def notes(p, table="t"):
    return " ".join(data.table_meta(p.store, table)["notes"])


# ---- reading files


@pytest.mark.parametrize(
    ("name", "values", "said"),
    [
        ("region", ["NA", "EU", "APAC", "LATAM"], True),
        ("Region", ["NA", "Nord", "Süd"], True),
        ("code", ["NA", "EU", "APAC"], True),
        ("answer", ["NA", "Good", "Bad"], False),
        ("asked", ["NA", "YES", "NO"], False),
    ],
)
def test_na_among_codes_is_told(tmp_path, name, values, said):
    p = made(tmp_path, {name: values * 20, "x": range(20 * len(values))})
    assert ("NA is read as blank" in notes(p)) == said


def test_leading_zeros_in_a_newer_file_are_told(tmp_path):
    p = made(tmp_path, {"shop": [1067, 2067] * 20, "sold": range(40)})
    p.add(file(tmp_path, "next", {"shop": ["01067", "1067", "2067", "2067"], "sold": [1, 2, 3, 4]}), "t")
    assert "'shop' has values with leading zeros now" in notes(p)
    p.add(file(tmp_path, "last", {"shop": ["1067", "2067"], "sold": [1, 2]}), "t")
    assert "leading zeros" not in notes(p)


def test_commas_that_can_separate_thousands_are_asked_about(tmp_path):
    from lowcodeml import look

    def asked(*lines):
        path = tmp_path / "s.csv"
        path.write_text("\n".join(lines) + "\n")
        return [q["code"] for q in look.look(path, folder=tmp_path)["questions"]]

    assert asked("shop;sales", "a;$1,200", "b;$12,500", "c;$500") == ["commas"]
    assert asked("shop;sales", "a;1,200", "b;12,500", "c;500") == ["commas"]
    assert asked("shop;sales", "a;$1,20", "b;$12,50", "c;$500") == []
    assert asked("shop;sales;cost", "a;1,200;2,5", "b;12,500;3,5", "c;500;1") == []  # 2,5 settles it


def test_a_sign_for_inches_names_the_way_out(tmp_path):
    path = tmp_path / "pipes.csv"
    path.write_text('n,what,price\n1,a pipe,3\n2,"3" pipe,5\n3,a tap,4\n')
    with pytest.raises(PipelineError, match="quote = none"):
        lc.create(tmp_path / "p").add(path, "t")


def test_a_line_break_is_no_second_spelling(tmp_path):
    places = [f"Weg {i % 5}\nUlm" for i in range(60)]
    p = made(tmp_path, {"place": places, "x": range(60)})
    assert not [f for f in clean.suggest(p.store, "t")["found"] if f["kind"] == "spelling"]


# ---- charts and formulas


def test_a_month_without_rows_is_named_and_not_the_next_lowest(tmp_path):
    days = [
        dt.date(2024, m, 1 + i % 28)
        for m, n in ((1, 40), (2, 30), (4, 50), (5, 45), (6, 9))
        for i in range(n)
    ]
    p = made(tmp_path, {"day": days, "x": [1.0] * len(days)})
    said = chartmaker.chart(p.store, "t", kind="line", across="day:month")["result"]["sentence"]
    assert "No rows at all in Mar 2024" in said and "lowest" not in said
    said = chartmaker.chart(p.store, "t", kind="line", across="day:month", up="x", summary="mean")["result"][
        "sentence"
    ]
    assert "No rows" not in said


def test_a_formula_says_what_happens_to_blanks_in_a_condition(tmp_path):
    p = made(tmp_path, {"pay": [1.0, None, 9.0, 7.0], "x": [1, 2, 3, 4]})
    found = formulas.check_formula(p.store, "t", 'if_else(pay > 5, "high", "low")')
    assert "In 1 row a blank leaves" in found["notes"][0]
    asked = formulas.check_formula(
        p.store, "t", 'if_else(is_missing(pay > 5), None, if_else(pay > 5, "high", "low"))'
    )
    assert asked["blank"] == 1
    assert "notes" not in formulas.check_formula(p.store, "t", 'if_else(x > 2, "high", "low")')


# ---- several doors to one table, memory and work that was stopped


def test_a_fix_that_was_saved_meanwhile_is_not_lost(tmp_path, monkeypatch):
    p = made(tmp_path, {"x": range(10), "y": range(10)})
    mine, theirs = [{"op": "filter", "formula": "x > 2"}], [{"op": "filter", "formula": "y > 5"}]
    build = data._view

    def slow(store, table, steps):
        done = build(store, table, steps)
        if steps == mine:
            monkeypatch.setattr(data, "_view", build)
            data.set_steps(store, table, theirs)
        return done

    monkeypatch.setattr(data, "_view", slow)
    with pytest.raises(PipelineError, match="changed at the same moment") as found:
        data.set_steps(p.store, "t", mine)
    assert found.value.code == "stale"
    assert p.store.table_entry("t")["steps"] == theirs


def test_a_copy_does_not_take_away_what_was_saved_meanwhile(tmp_path, monkeypatch):
    p = made(tmp_path, {"x": range(10), "y": range(10)})
    p.steps("t", [{"op": "filter", "formula": "x > 2"}])
    now, copy = [{"op": "filter", "formula": "y > 5"}], data._copy_rows

    def slow(store, *more, **fits):
        done = copy(store, *more, **fits)
        data.set_steps(store, "t", now)
        return done

    monkeypatch.setattr(data, "_copy_rows", slow)
    with pytest.raises(PipelineError, match=r"The copy 'c' was made\. But 't' keeps its changes"):
        data.save_copy(p.store, "t", "c", restore=True)
    assert p.store.table_entry("t")["steps"] == now and "c" in p.store.manifest()["tables"]


def test_a_large_table_is_worked_on_in_a_process_of_its_own(tmp_path, monkeypatch):
    p = made(tmp_path, {"x": range(1000), "y": ["a", "b"] * 500})
    monkeypatch.setattr(data, "APART", True)
    monkeypatch.setattr(data, "MANY_CELLS", 1000)
    monkeypatch.setattr(core, "steps_done", None)  # not here
    p.steps("t", [{"op": "derive", "name": "z", "formula": "x * 2"}])
    assert rows(p)["z"].sum() == 999_000
    with pytest.raises(PipelineError, match="Step 1"):
        p.steps("t", [{"op": "filter", "formula": "y > 3"}])
    full = subprocess.CompletedProcess([], apart.TOO_MUCH, b"", b"")
    monkeypatch.setattr(apart.subprocess, "run", lambda *_, **__: full)
    with pytest.raises(PipelineError, match="too large for the memory") as found:
        p.steps("t", [{"op": "derive", "name": "z", "formula": "x * 3"}])
    assert found.value.code == "memory"


def test_a_damaged_working_copy_is_made_again(tmp_path):
    p = made(tmp_path, {"x": range(1000)})
    p.steps("t", [{"op": "derive", "name": "z", "formula": "x * 2"}])
    kept = data.view_path(p.store, "t")
    kept.write_bytes(kept.read_bytes()[:100])
    assert rows(p)["z"].sum() == 999_000


def test_a_job_that_was_stopped_leaves_nothing_behind(tmp_path, monkeypatch):
    from lowcodeml import jobs, project

    p = made(tmp_path, {"x": range(10)})
    (p.store.path / "jobs" / "abc").mkdir()
    project.write_json(p.store.path / "jobs" / "abc" / "status.json", {"state": "running"})
    monkeypatch.setenv(project.JOB, "abc")
    (p.store.work_folder() / "half").write_text("a copy")
    assert p.store.work_folder().name == "job-abc"
    jobs._finish(p.store, "abc", "cancelled")
    assert not (p.store.path / ".tmp" / "job-abc").exists()


def test_two_tables_that_differ_in_capitals_are_both_saved(tmp_path):
    from lowcodeml import storage

    p = made(tmp_path, {"x": [1, 2]}, "Orders")
    p.add(file(tmp_path, "other", {"x": [3]}), "orders")
    names = [f["file"] for f in storage.save_tables(p.store, "csv")["files"]]
    assert len({n.lower() for n in names}) == 2


def test_long_measured_numbers_are_not_read_one_by_one(tmp_path, monkeypatch):
    asked = []
    monkeypatch.setattr(data, "_digits_lost", lambda lf, column, kind: asked.append(column) or [])
    long = np.random.default_rng(0).normal(size=50)
    made(tmp_path, {"measured": long, "account": [f"{12345678901234567 + i}.5" for i in range(50)]})
    assert asked == ["account"]


# ---- training and scoring


def study(tmp_path, columns, rows=400, **more):
    rng = np.random.default_rng(0)
    x = rng.normal(size=rows)
    ill = np.where(rng.random(rows) < 1 / (1 + np.exp(-2 * x + more.pop("rare", 0))), "yes", "no")
    p = made(tmp_path, {"x": x, **columns, "ill": ill}, task="classification")
    p.roles("t", ill="target")
    p.split("t")
    return p


def test_the_same_seed_gives_the_same_answers_with_pieces_of_words(tmp_path):
    rng = np.random.default_rng(1)
    words = ["fever", "cough", "rash", "pain"]
    texts = [" ".join(rng.permutation(words)[: 1 + i % 3]) for i in range(400)]
    p = study(tmp_path, {"signs": texts})
    column = pl.Series("signs", texts)
    first, *others = [core._piece_matrix(column, core._fit_pieces(column, {}))[0] for _ in range(4)]
    assert all(np.array_equal(first, o) for o in others)
    assert (np.abs(first).max(axis=0) == 0).any()  # columns that held nothing but noise
    runs = [p.train("random_forest", prep={"text": "pieces"})["summary"]["roc_auc"]["mean"] for _ in range(2)]
    assert runs[0] == runs[1]


@pytest.mark.parametrize("clock", [False, True])
def test_made_up_rows_have_dates_with_parts(tmp_path, clock):
    begin = np.datetime64("2024-01-01T00:00:00") + np.arange(400) * np.timedelta64(7 if clock else 24, "h")
    p = study(
        tmp_path,
        {"day": begin.astype("datetime64[us]") if clock else begin.astype("datetime64[D]")},
        rare=2.5,
    )
    assert p.train("logistic", smote=True, prep={"dates": "parts"})["summary"]


def test_whole_numbers_with_point_zero_are_read_in_new_rows(tmp_path):
    p = study(tmp_path, {"kids": np.arange(400) % 5})
    run = p.train("logistic")
    new = pl.DataFrame({"x": [0.1, 0.2, 0.3], "kids": ["3", "4", None]})
    file(tmp_path, "whole", new)
    file(tmp_path, "point", new.with_columns(kids=pl.col("kids") + ".0"))
    said = []
    for name in ("whole", "point"):
        p.predict(run, tmp_path / f"{name}.csv", tmp_path / f"{name}_out.csv")
        said.append((tmp_path / f"{name}_out.csv").read_text())
    assert said[0] == said[1]
    file(tmp_path, "half", new.with_columns(kids=pl.lit("3.5")))
    with pytest.raises(PipelineError, match="do not fit the training types"):
        p.predict(run, tmp_path / "half.csv", tmp_path / "no.csv")


# ---- statistics


def shifts(tmp_path, by):
    rng = np.random.default_rng(2)
    before = np.round(rng.normal(5, 1, 20), 2)
    who = [f"p{i}" for i in range(20)]
    return made(
        tmp_path,
        {"who": who * 2, "when": ["before"] * 20 + ["later"] * 20, "x": np.r_[before, before + by]},
    )


@pytest.mark.parametrize("by", [0.1, 1.0])
@pytest.mark.parametrize("method", ["mean", "rank"])
def test_pairs_that_all_change_by_the_same_amount(tmp_path, by, method):
    r = shifts(tmp_path, by).compare_groups("t", "x", "when", pair="who", method=method)
    assert abs(r["estimate"]) == pytest.approx(by) and r["effect"]["value"] is None
    if method == "mean":
        assert r["p"] is None and "In every pair" in r["sentence"]


def test_values_are_flat_whatever_their_size():
    assert stats.flat(np.full(10, 0.1) + 0.2 - 0.2)
    assert not stats.flat(1e15 + np.arange(5.0))
    assert not stats.flat(1.7e9 + np.arange(5) / 1000)
    a = np.array([5.01, 7.33, 1e6])
    assert stats.flat((a + 0.1) - a, 1e6) and not stats.flat(np.array([0.0, 1e-300]))


def test_groups_without_spread_have_no_p_value_whatever_the_rounding(tmp_path):
    p = made(tmp_path, {"g": ["a"] * 10 + ["b"] * 10, "x": [0.1] * 10 + [0.3] * 10})
    r = p.compare_groups("t", "x", "g")
    assert r["p"] is None and r["effect"]["value"] is None


def test_an_uneven_test_of_two_versions_says_which_one_is_short(tmp_path):
    rng = np.random.default_rng(0)
    n = [6175, 1525]
    bought = np.r_[rng.random(n[0]) < 0.1, rng.random(n[1]) < 0.12]
    df = {"version": ["old"] * n[0] + ["new"] * n[1], "bought": np.where(bought, "yes", "no")}
    r = made(tmp_path, df).compare_ab(
        "t", "version", "bought", control="old", planned=3841, control_share=0.8
    )
    [check] = [c for c in r["checks"] if c["check"] == "planned number"]
    assert not check["ok"] and "only 1,525 of them saw 'new'" in check["detail"]


def test_a_first_table_leaves_out_only_the_column_without_spread(tmp_path):
    rng = np.random.default_rng(0)
    arm = np.repeat(["a", "b", "c"], 30)
    births = np.where(arm == "c", 0, rng.integers(0, 4, 90))
    p = made(tmp_path, {"arm": arm, "births": births, "age": rng.normal(50, 9, 90)})
    r = p.describe_groups("t", ["births", "age"], group="arm", figures="mean", p_values=True)
    assert "births: too few rows" in str(r["checks"])


# ---- models in use

SAID = {"meant_for": "planning", "not_meant_for": "single people", "contact": "Ada"}
WHO = {"by": "dana", "reason": "test"}


def live(tmp_path, versions=2):
    p = study(tmp_path, {"id": [f"r{i}" for i in range(400)]})
    p.roles("t", id="id", ill="target")
    p.split("t")
    for i in range(versions):
        run = p.train("logistic", params={"C": 0.5 + i})
        p.register(run, "m", **SAID)
    return p


def test_rollback_works_without_the_files_of_the_first_version(tmp_path):
    p = live(tmp_path, 3)
    for n in (3, 2):
        registry.promote(p.store, "m", n, waive=True, **WHO)
    space.free_space(p.store, ["version:m@1"], accept_losses=True)
    assert registry.rollback(p.store, "m", **WHO)["production"] == 3


def test_outcomes_reach_the_version_before(tmp_path):
    p = live(tmp_path)
    rows = pl.DataFrame({"id": [f"n{i}" for i in range(80)], "x": np.linspace(-2, 2, 80)})
    for n, part in ((1, rows[:40]), (2, rows[40:])):
        registry.promote(p.store, "m", n, waive=True, **WHO)
        path = file(tmp_path, f"new{n}", part)
        assert (
            main(
                [
                    "score",
                    "-p",
                    str(p.store.path),
                    "--model",
                    "m",
                    "--in",
                    str(path),
                    "--out",
                    str(tmp_path / f"out{n}.csv"),
                    "--watch",
                ]
            )
            == 0
        )
    truth = file(
        tmp_path,
        "truth",
        rows.select("id", ill=pl.lit("yes")).vstack(pl.DataFrame({"id": ["z"], "ill": ["no"]})),
    )
    found = watch.add_outcomes(p.store, "m", str(truth))
    assert (found["added"], found["not_answered"]) == (80, 1)
    assert watch.add_outcomes(p.store, "m@2", str(truth))["added"] == 40


def test_a_local_service_answers_only_to_this_computer(tmp_path):
    p = live(tmp_path, 1)
    folder = registry.resolve(p.store, "m@1")

    def asked(host, **more):
        client = TestClient(serve.create_app(folder, local=True), base_url=f"http://{host}")
        return client.post("/v1/predict", **more).status_code

    good = {"json": {"rows": [{"id": "a", "x": 1.0}]}}
    assert [asked(h, **good) for h in ("localhost:8080", "127.0.0.1", "[::1]:8080", "other.example")] == [
        200
    ] * 3 + [403]
    parts = {
        "content": iter([b'{"rows": []}']),
        "headers": {"Content-Length": "5", "Transfer-Encoding": "chunked"},
    }
    assert asked("localhost", **parts) == 413


def test_whole_numbers_that_a_usual_number_cannot_hold_are_told_when_tables_meet(tmp_path):
    big = 9_007_199_254_740_992
    p = made(tmp_path, {"key": [big + i for i in range(40)], "x": range(40)}, "left")
    p.add(file(tmp_path, "right", {"key": [f"{i}.5" for i in range(40)], "y": range(40)}), "right")
    found = combine.check(p.store, ["right"], base="left", on=[["key", "key"]])
    assert "more than 15 digits" in " ".join(found["warnings"])


def test_a_stream_does_not_cut_into_a_file_of_others(tmp_path):
    path = tmp_path / "keep.csv"
    path.write_text("a,b\n1,2\n3,4")
    with pytest.raises(PipelineError, match="is no file of scored rows"):
        stream.JsonlSink(path)
    assert path.read_text().endswith("3,4")
    path.write_text('{"a": 1}\n{"a": ')
    stream.JsonlSink(path)
    assert path.read_text() == '{"a": 1}\n'


def test_a_full_disk_and_a_closed_folder_are_said_in_words(tmp_path, monkeypatch, capsys):
    p = made(tmp_path, {"x": range(10)})

    def full(*_, **__):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr("lowcodeml.cli.run", full)
    assert main(["runs", "-p", str(p.store.path)]) == 9
    assert "The disk is full" in capsys.readouterr().err
    monkeypatch.setattr(project.os, "open", lambda *_, **__: (_ for _ in ()).throw(PermissionError(13, "no")))
    monkeypatch.setattr(project, "may_write", lambda _: False)
    with pytest.raises(PipelineError, match="cannot be written"), project.file_lock(tmp_path / "x.lock"):
        pass


def test_contour_lines_stay_with_the_rows_when_one_value_is_far_away(tmp_path):
    draw = np.random.default_rng(0)
    money = np.exp(draw.normal(3, 0.6, 1234))
    p = made(tmp_path, {"money": [*money, 90_000.0], "age": draw.normal(40, 9, 1235)})
    found = shapes.contours(p.store, "t", "money", "age")
    assert found["top"][0] < 40
    assert found["x_ends"][1] < 300
    outside = 1235 - found["used"]
    assert outside
    assert f"{outside} rows with far lower or higher values lie outside" in found["notes"][0]


def test_contour_lines_are_refused_where_they_would_mislead(tmp_path):
    draw = np.random.default_rng(0)
    far = [*draw.normal(10, 1, 900), *(10.0 ** draw.uniform(6, 9, 100))]
    p = made(tmp_path, {"money": far, "age": draw.normal(40, 9, 1000)})
    with pytest.raises(PipelineError, match="2D histogram"):
        shapes.contours(p.store, "t", "money", "age")


def test_a_heading_says_that_small_groups_were_passed_over(tmp_path):
    shop = ["a"] * 10 + ["b"] * 10 + ["tiny"] * 2
    money = [*np.linspace(1, 3, 10), *np.linspace(5, 9, 10), 900.0, 990.0]
    p = made(tmp_path, {"shop": shop, "money": money})
    said = charts.boxes(p.store, "t", "money", by="shop")["sentence"]
    assert said.startswith("Among groups with at least 5 rows: ")


@pytest.mark.parametrize(
    "look",
    [
        r"\75 rl(https://example.org/x)",
        "url(https://example.org/x)",
        "u/**/rl(//example.org)",
        "url( //example.org/x)",
    ],
)
def test_a_kept_picture_asks_no_other_place(look):
    kept = report_page.drawing(
        f'<svg xmlns="http://www.w3.org/2000/svg"><rect width="1" fill="{look}"/><rect fill="url(#a)"/></svg>',
        "x",
    )
    assert "example" not in kept
    assert 'fill="url(#a)"' in kept


def test_a_sentence_about_a_picture_goes_with_the_picture():
    note = "All 40 rows. The part that changes least is at the bottom. Two are blank."
    assert report_page._note({"note": note}) == "All 40 rows. Two are blank."
    picture = '<svg xmlns="http://www.w3.org/2000/svg"><rect width="1"/></svg>'
    assert report_page._note({"note": note, "image": picture}) == note


def test_a_ready_period_has_its_name():
    assert explore._ready('[day] >= "2025-11-01" and [day] < "2025-12-01"')[0] == "Nov 2025"
    assert explore._ready('[day] >= "2025-11-02" and [day] < "2025-12-01"')[0] is None


def test_groups_that_never_came_that_far_are_told_apart():
    curves = [{"median": None}, {"median": 74.0}]
    said = survival._halves(curves, ["Lisbon", "Oslo"])
    assert said == "It has happened for half of the rows by 74 for Oslo. For Lisbon it had not by the end."


def test_dates_in_several_ways_and_codes_that_look_like_numbers_are_told(tmp_path):
    p = made(
        tmp_path,
        {
            "when": ["25/04/2024", "04/26/2024", "2024-01-05"] * 10,
            "chapter": ["3.1", "3.10", "3.2"] * 10,
            "plate": ["1E5", "2E7", "3E4"] * 10,
            "price": ["3.10", "3.20", "4.00"] * 10,
        },
    )
    notes = " ".join(data.table_meta(p.store, "t")["notes"])
    assert "'when' looks like dates that are written in several ways" in notes
    assert "'chapter' is read as numbers, so 3.1 and 3.10 are the same" in notes
    assert "'plate' is read as numbers, so 1E5 and 100000 are the same" in notes
    assert "'price'" not in notes


def test_a_version_names_the_file_of_its_own_table(tmp_path):
    p = made(tmp_path, {"a": [1, 2, 3]}, "first")
    (tmp_path / "second.csv").write_bytes((tmp_path / "first.csv").read_bytes())
    p.add(tmp_path / "second.csv", "second")
    snapshot = data.table_meta(p.store, "second")["id"]
    assert data.named_now(p.store, "second", snapshot)["name"] == "second.csv"
    assert data.named_now(p.store, "first", snapshot)["name"] == "first.csv"


def test_a_project_cannot_make_the_app_read_a_hidden_file(tmp_path):
    p = made(tmp_path, {"a": [1, 2, 3]})
    hidden = tmp_path / ".keys"
    hidden.mkdir()
    (hidden / "words.csv").write_text("a\n7\n")
    p.store.update(lambda m: m["tables"]["t"]["place"].update(path=str(hidden / "words.csv")))
    with pytest.raises(PipelineError, match="hidden file or folder"):
        refresh.refresh(p.store, "t")


def test_text_columns_that_are_not_added_are_named(tmp_path):
    p = lc.create(tmp_path / "p")
    p.add(file(tmp_path, "sales", {"id": [*range(20)], "pay": [*range(20)]}), "sales")
    who = {
        "id": [*range(20), 3],
        "name": [f"n{i}" for i in range(21)],
        "rebate": [i * 1.5 for i in range(21)],
    }
    p.add(file(tmp_path, "customers", who), "customers")
    said = " ".join(combine.check(p.store, ["customers"], base="sales", on=[["id", "id"]])["warnings"])
    assert "The new numbers mix them. Not added: name." in said


def test_a_list_of_jobs_is_read_once(tmp_path, monkeypatch):
    p = made(tmp_path, {"a": [1, 2, 3]})
    for i in range(3):
        folder = p.store.path / "jobs" / f"{i:032x}"
        folder.mkdir(parents=True)
        (folder / "request.json").write_text(
            f'{{"kind": "sql", "created": "2026-01-0{i + 1}", "params": {{}}}}'
        )
        (folder / "status.json").write_text('{"state": "succeeded", "result": {"rows": []}}')
    first = jobs.list_jobs(p.store)
    monkeypatch.setattr(jobs, "get_job", None)
    assert jobs.list_jobs(p.store) == first
    assert len(first) == 3


def test_half_a_sign_in_a_request_is_refused_in_words(tmp_path):
    p = made(tmp_path, {"a": [1.0, 2.0] * 30, "b": [0, 1] * 30}, task="classification")
    p.roles("t", b="target")
    p.split("t", folds=3)
    p.register(p.train("logistic")["id"], "m")
    folder = registry.resolve(p.store, "m@1")
    with TestClient(
        serve.create_app(folder, watch=tmp_path / "use"), raise_server_exceptions=False
    ) as client:
        body = b'{"outcomes": [{"id": "\\ud800", "actual": 1}]}'
        sent = client.post("/v1/outcomes", content=body, headers={"content-type": "application/json"})
    assert sent.status_code == 422, sent.text
