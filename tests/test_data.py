"""Import, types, roles and table steps."""

import sqlite3
import sys

import numpy as np
import polars as pl
import pytest

import lowcodeml as lc
from lowcodeml import PipelineError, data, profile, store_files
from lowcodeml import portable as core


@pytest.fixture
def add(tmp_path):
    """Write a file, import it as table `t`, and return the project and the import result."""
    p = lc.create(tmp_path / "data-tests")

    def run(content: str | bytes, name: str = "t.csv", **options):
        path = tmp_path / name
        path.write_bytes(content if isinstance(content, bytes) else content.encode())
        return p, p.add(path, "t", **options)

    return run


def test_types_are_found_from_every_row(add):
    rows = "\n".join(f"{i},{i / 2},yes,2024-01-{i % 28 + 1:02d},$1,x{i % 3}" for i in range(6000))
    _, meta = add(f"a,b,c,d,e,f\n{rows}\nlate,1,no,2024-01-01,$2,x1\n")
    kinds = {"a": "category", "b": "number", "c": "boolean", "d": "date", "e": "amount_2", "f": "category"}
    assert {c: t for c, t in meta["types"].items() if c != "a"} == {
        c: t for c, t in kinds.items() if c != "a"
    }
    assert meta["types"]["a"] in ("text", "category")  # row 6001 does not fit a number
    assert any("'a' looks like integer, but 1 value(s)" in n for n in meta["notes"])


def test_the_log_names_cleaning_without_its_values(add):
    p, _ = add("who,sex\nAnna,F\nBert,\nBert,\nCara,Femle\n")
    first = [{"op": "replace", "column": "sex", "values": {"Femle": "F"}}, {"op": "dedupe", "columns": []}]
    p.steps("t", first)
    p.steps("t", first)  # nothing new
    p.steps("t", [*first, {"op": "filter", "formula": 'who != "Anna"'}])
    p.steps("t", first[:1])
    keys = ("event", "steps", "rows_before", "rows_after")
    assert [tuple(e[k] for k in keys) for e in p.store.audit_log()[2:]] == [
        ("cleaning changed", ["replace values in sex", "remove repeated rows"], 4, 3),
        ("cleaning changed", ["keep rows by a rule on who"], 3, 2),
        ("cleaning undone", ["remove repeated rows", "keep rows by a rule on who"], 2, 4),
    ]
    assert not any(value in (p.store.path / "audit.jsonl").read_text() for value in ("Femle", "Anna"))


def test_leading_zeros_stay_text(add):
    p, meta = add("zip,n\n00123,1\n04567,2\n")
    assert meta["types"]["zip"] == "category"
    assert p.frame("t")["zip"].to_list() == ["00123", "04567"]


def test_ambiguous_dates_are_not_guessed(add):
    p, meta = add("day\n01/02/2024\n03/04/2024\n")
    assert meta["types"]["day"] in ("text", "category")
    p.types("t", day="date_dmy")
    assert [str(d) for d in p.frame("t")["day"]] == ["2024-02-01", "2024-04-03"]


def test_blank_words_are_missing(add):
    p, _ = add("a,b\n1,x\nNA,-\n,n/a\n4,?\n")
    assert p.frame("t")["a"].to_list() == [1, None, None, 4]
    assert p.frame("t")["b"].to_list() == ["x", None, None, None]


def test_values_that_do_not_fit_are_listed_and_refused(add):
    p, _ = add("a\n1\noops\n3\n")
    with pytest.raises(PipelineError) as refused:
        p.types("t", a="integer")
    assert refused.value.details == [{"column": "a", "row": 2, "value": "oops", "count": 1}]
    p.types("t", accept_blanks=True, a="integer")
    assert p.frame("t")["a"].to_list() == [1, None, 3]


@pytest.mark.parametrize(
    ("raw", "options"),
    [
        ("naam;prijs\nJosé;1\nZoë;2\n".encode("cp1252"), {}),
        ("naam\tprijs\nJosé\t1\nZoë\t2\n".encode("utf-16"), {}),
        ("\ufeffnaam|prijs\nJosé|1\nZoë|2\n".encode(), {}),
        ('Report "Q1\nnaam,prijs\nJosé,1\nZoë,2\n'.encode(), {"header_row": 2}),
    ],
    ids=["cp1252 semicolon", "utf16 tab", "bom pipe", "title row"],
)
def test_encodings_and_separators(add, raw, options):
    p, _ = add(raw, **options)
    frame = p.frame("t")
    assert frame["naam"].to_list() == ["José", "Zoë"]
    assert frame["prijs"].to_list() == [1, 2]


def test_repeated_and_empty_headers_are_named(add):
    _, meta = add("a,a,\n1,2,3\n")
    assert meta["columns"] == ["a", "a (2)", "column 3"]


def test_excel_sheets(tmp_path):
    import openpyxl

    book = openpyxl.Workbook()
    book.active.append(["n"])
    book.active.append([1])
    other = book.create_sheet("second")
    for row in (["code", "n"], ["007", 5], ["x", 6]):
        other.append(row)
    book.save(tmp_path / "b.xlsx")
    p = lc.create(tmp_path / "p")
    p.add(tmp_path / "b.xlsx", "t", sheet="second")
    assert p.frame("t")["code"].to_list() == ["007", "x"]
    with pytest.raises(PipelineError, match="Sheets: Sheet, second"):
        p.add(tmp_path / "b.xlsx", "u", sheet="third")


def test_sqlite_query(tmp_path):
    with sqlite3.connect(tmp_path / "d.db") as db:
        db.execute("create table a (x int)")
        db.execute("create table b (x int)")
        db.executemany("insert into a values (?)", [(1,), (2,), (3,)])
    db.close()
    p = lc.create(tmp_path / "p")
    with pytest.raises(PipelineError, match="2 tables: a, b"):
        p.add(tmp_path / "d.db", "t")
    p.add(tmp_path / "d.db", "t", sql="select x * 10 as y from a where x > 1")
    assert p.frame("t")["y"].to_list() == [20, 30]


def test_partitioned_parquet(tmp_path):
    for year in (2023, 2024):
        folder = tmp_path / "lake" / f"year={year}"
        folder.mkdir(parents=True)
        pl.DataFrame({"v": [float(year), year + 0.5]}).write_parquet(folder / "part.parquet")
    p = lc.create(tmp_path / "p")
    p.add(tmp_path / "lake", "t")
    assert sorted(p.frame("t").select("year", "v").rows()) == [
        (2023, 2023.0),
        (2023, 2023.5),
        (2024, 2024.0),
        (2024, 2024.5),
    ]


@pytest.mark.parametrize(("name", "content"), [("t.csv", "a,b\n"), ("t.csv", ""), ("t.pdf", "x")])
def test_unusable_files_are_refused(add, name, content):
    with pytest.raises(PipelineError):
        add(content, name)


def test_the_imported_copy_does_not_depend_on_the_original(add, tmp_path):
    p, _ = add("a\n1\n2\n")
    (tmp_path / "t.csv").unlink()
    assert p.frame("t")["a"].to_list() == [1, 2]


def test_like_reuses_types_roles_and_steps(tmp_path, project):
    project.types("people", branch="category")
    (tmp_path / "next.csv").write_text("id,age,income,city,branch,day\n9001,,40,Rome,3,2024-05-05\n")
    project.add(tmp_path / "next.csv", "next", like="people")
    assert project.types("next")["branch"] == "category"
    assert project.types("next")["age"] == "number"  # blank here, a number in the reference table
    assert project.store.table_entry("next")["roles"]["id"] == "id"


def test_only_one_target(project):
    project.roles("people", city="target")
    assert [c for c, r in project.roles("people").items() if r == "target"] == ["city"]
    with pytest.raises(PipelineError, match="Only one"):
        project.roles("people", city="target", left="target")


def test_steps_run_in_order_and_report_rows(add):
    p, _ = add("a,b,city\n1,2,NYC\n1,2,NYC\n3,0,LA\n5,5,LA\n")
    log = p.steps(
        "t",
        [
            {"op": "dedupe"},
            {"op": "derive", "name": "ratio", "formula": "a / b"},
            {"op": "filter", "formula": "b > 0"},
            {"op": "replace", "column": "city", "values": {"NYC": "New York"}},
        ],
    )
    assert [(s["before"], s["after"]) for s in log] == [(4, 3), (3, 3), (3, 2), (2, 2)]
    frame = p.frame("t")
    assert frame["ratio"].to_list() == [0.5, 1.0]
    assert frame["city"].to_list() == ["New York", "LA"]


@pytest.mark.parametrize(
    ("formula", "expected"),
    [
        ("[Total due] * 2", [20, 40]),
        ('if_else([Total due] > 15, "big", "small")', ["small", "big"]),
        ('extract(name, "([A-Z])[.]")', ["B", None]),
        ('name in ["Ann B.", "x"]', [True, False]),
        ("-n + 2 ** 2", [3, 2]),
        ("5 < [Total due] <= 10 and not is_missing(n)", [True, False]),
        ("year(day) * 100 + month(day)", [202401, 202412]),
        ('days_between(day, day) + length(concat(name, "!"))', [7, 2]),
    ],
)
def test_formulas(add, formula, expected):
    p, _ = add("Total due,name,n,day\n10,Ann B.,1,2024-01-31\n20,Z,2,2024-12-01\n")
    p.steps("t", [{"op": "derive", "name": "out", "formula": formula}])
    assert p.frame("t")["out"].to_list() == expected


@pytest.mark.parametrize(
    "formula", ["__import__('os')", "n.x", "[x for x in n]", "lambda: 1", "nope + 1", "sum(n)", "n +"]
)
def test_formulas_cannot_do_anything_else(add, formula):
    p, _ = add("n\n1\n2\n")
    with pytest.raises(PipelineError):
        p.steps("t", [{"op": "derive", "name": "out", "formula": formula}])
    assert p.store.table_entry("t")["steps"] == []


def test_a_formula_that_calculates_with_text_says_what_to_do(add):
    p, _ = add("channel,n\nweb,1\nshop,2\n")
    with pytest.raises(PipelineError, match=r"channel holds text\. .* number\(channel\)") as error:
        p.steps("t", [{"op": "derive", "name": "out", "formula": "channel * n"}])
    assert "dtype" not in str(error.value)


def test_a_step_may_not_use_the_target(project):
    for step in (
        {"op": "derive", "name": "x", "formula": 'if_else(left == "yes", 1, 0)'},
        {"op": "replace", "column": "left", "values": {"yes": "no"}},
    ):
        with pytest.raises(PipelineError, match="target") as refused:
            project.steps("people", [step])
        assert refused.value.code == "target_leak"


def test_python_step(add):
    p, _ = add("a\n1\n2\n")
    (p.store.path / "steps.py").write_text(
        "import polars as pl\n"
        "def twice(df):\n    return df.with_columns((pl.col('a') * 2).alias('b'))\n"
        "def shorter(df):\n    return df.head(1)\n"
    )
    p.allow_code()
    p.steps("t", [{"op": "python", "function": "twice"}])
    assert p.frame("t")["b"].to_list() == [2, 4]
    with pytest.raises(PipelineError, match="same rows"):
        p.steps("t", [{"op": "python", "function": "shorter"}])


def test_stale_revision_is_refused(project):
    from lowcodeml.data import set_roles

    before = project.store.manifest()["revision"]
    project.roles("people", city="ignore")
    with pytest.raises(PipelineError) as refused:
        set_roles(project.store, "people", {"city": "feature"}, revision=before)
    assert refused.value.code == "stale"


def test_profile_warns_about_a_column_that_gives_the_answer(tmp_path, csv):
    import conftest

    frame = conftest.people().with_columns((pl.col("left") == "yes").cast(pl.Int8).alias("closed_account"))
    frame.write_csv(csv)
    p = lc.create(tmp_path / "leak", task="classification")
    p.add(csv)
    p.roles("people", left="target", id="id")
    result = p.profile("people")
    assert [w["column"] for w in result["warnings"] if w["kind"] == "answer"] == ["closed_account"]
    assert result["target_relation"][0]["column"] == "closed_account"
    age = next(c for c in result["columns"] if c["name"] == "age")
    assert age["missing"] == frame["age"].null_count()
    assert age["mean"] == pytest.approx(frame["age"].mean())


TITLED = 'Report "Q1\nMade by Zoë\n\nid;price;city\n1;2;Oslo\n2;3;Rome\n3;4;Lima\n'


def test_title_rows_are_explained(add):
    with pytest.raises(PipelineError, match="names seem to be in row 4") as refused:
        add(TITLED)
    assert (refused.value.code, refused.value.details[0]) == ("title_rows", {"header_row": 4})
    assert refused.value.details[4] == {"row": 4, "cells": ["id", "price", "city"]}
    assert add(TITLED, header_row=4)[1]["rows"] == 3


@pytest.mark.parametrize("title", ["Report Q1;;", "Report Q1"])
def test_a_title_row_read_as_the_header_is_a_question(add, title):
    with pytest.raises(PipelineError, match="names seem to be in row 2"):
        add(f"{title}\nid;price;city\n1;2;Oslo\n2;3;Rome\n")
    # Whoever says that the first row holds the names gets them, with a note.
    notes = add(f"{title}\nid;price;city\n1;2;Oslo\n2;3;Rome\n", header_row=1, long_lines="leave_out")[1][
        "notes"
    ]
    assert any("names seem to be in row 2" in n for n in notes)


def test_a_too_long_row_is_not_blamed_on_titles(add):
    with pytest.raises(PipelineError) as refused:
        add("a,b\n1,2\n1,2,3\n4,5\n")
    assert refused.value.code == "long_lines"


def test_excel_titles_and_repeated_names(tmp_path):
    import openpyxl

    book = openpyxl.Workbook()
    for row in (["Sales January"], ["id", "Amount", "Amount", None], [1, 5, 6, "x"], [2, 7, 8, "y"]):
        book.active.append(row)
    book.save(tmp_path / "b.xlsx")
    p = lc.create(tmp_path / "p")
    with pytest.raises(PipelineError, match="names seem to be in row 2"):
        p.add(tmp_path / "b.xlsx", "t")
    assert any(
        "names seem to be in row 2" in n for n in p.add(tmp_path / "b.xlsx", "t", header_row=1)["notes"]
    )
    meta = p.add(tmp_path / "b.xlsx", "t", header_row=2)
    assert meta["columns"] == ["id", "Amount", "Amount (2)", "column 4"]
    assert any("'Amount (2)'" in n for n in meta["notes"])
    assert p.frame("t")["Amount (2)"].to_list() == [6, 8]


@pytest.mark.parametrize(
    ("content", "kind", "values"),
    [
        ("a;b\n12,74;1\n5,4;1\n0,82;1\n1.234,5;1\n", "amount_comma", [12.74, 5.4, 0.82, 1234.5]),
        ("a;b\n1,200;1\n2,300;1\n", "amount_comma", [1.2, 2.3]),
        ('a,b\n"1,200",1\n"2,300",1\n', "amount", [1200, 2300]),
        ('a,b\n"$1,200.50",1\n"(3)",1\n', "amount_2", [1200.5, -3]),
        ('a,b\n"12,34,567",1\n1,1\n', "amount", [1234567, 1]),
        ('a,b\n"1,2,3",1\n"2,3,4",1\n', "category", ["1,2,3", "2,3,4"]),
    ],
)
def test_commas_in_numbers(add, content, kind, values):
    p, meta = add(content)
    assert (meta["types"]["a"], p.frame("t")["a"].to_list()) == (kind, values)
    assert any("comma is read as the decimal mark" in n for n in meta["notes"]) == (kind == "amount_comma")


def test_huge_whole_numbers_are_kept_exactly(add, tmp_path):
    ids = ["12345678901234567890", "12345678901234567891"]
    p, meta = add("id\n" + "\n".join(ids) + "\n")
    assert p.frame("t")["id"].to_list() == ids
    assert "too large" in meta["notes"][0]
    frame = pl.DataFrame({"id": pl.Series([2**63 + 5, 2**64 - 1], dtype=pl.UInt64), "x": [1.0, float("inf")]})
    frame.write_parquet(tmp_path / "big.parquet")
    notes = p.add(tmp_path / "big.parquet", "big")["notes"]
    assert p.frame("big")["id"].to_list() == [str(2**63 + 5), str(2**64 - 1)]
    assert len(notes) == 2


def test_iso_dates_fit_every_date_type(add):
    p, meta = add("day,other\n2024-02-01,05/03/2024\n2024-02-02,2024-03-06\n")
    assert meta["types"]["day"] == "date"
    p.types("t", other="date_dmy")
    assert [str(d) for d in p.frame("t")["other"]] == ["2024-03-05", "2024-03-06"]


def test_the_same_view_built_at_the_same_time(add):
    from concurrent.futures import ThreadPoolExecutor

    p, _ = add("a,b\n" + "\n".join(f"{i},{i}" for i in range(20_000)) + "\n")
    with ThreadPoolExecutor(8) as pool:
        heights = list(pool.map(lambda _: p.frame("t").height, range(8)))
    assert heights == [20_000] * 8
    assert not list((p.store.path / ".tmp").iterdir())


# Windows does not allow a star in a file name.
@pytest.mark.parametrize("name", ["a [1].csv"] + ["a*.csv"] * (sys.platform != "win32"))
def test_an_existing_file_name_is_not_a_pattern(tmp_path, name):
    from lowcodeml.data import _copy_in

    (tmp_path / name).write_text("x\n1\n")
    options = {"header_row": 1, "separator": None, "encoding": None}
    (tmp_path / "work").mkdir()
    assert _copy_in(tmp_path / name, tmp_path / "work", options)[1]["source"]["name"] == name


def test_folders_with_brackets_work_from_import_to_prediction(tmp_path, csv):
    """Brackets are common in the names of downloads, and are also pattern characters."""
    folder = tmp_path / "work [1]"
    (folder / "parts [2]").mkdir(parents=True)
    pl.read_csv(csv).write_parquet(folder / "parts [2]" / "one.parquet")
    p = lc.create(folder / "demo", task="classification")
    p.add(folder / "parts [2]", "people")
    p.roles("people", left="target", id="id", day="ignore")
    p.profile("people")
    p.split("people")
    run = p.train("logistic")
    p.final_evaluation(run)
    p.predict(run, folder / "parts [2]" / "one.parquet", folder / "out.csv")
    assert (folder / "out.csv").is_file()


def test_a_failing_python_step_is_named(add):
    p, _ = add("a\n1\n")
    (p.store.path / "steps.py").write_text("def f(df):\n    return 1 / 0\n")
    p.allow_code()
    with pytest.raises(PipelineError, match=r"Step 1: f in steps\.py failed: ZeroDivisionError"):
        p.steps("t", [{"op": "python", "function": "f"}])


def test_dates_in_filters_and_filters_that_make_no_sense(add):
    p, _ = add("day,city,n\n2024-01-05,Oslo,1\n2024-02-05,Rome,2\n")
    p.steps("t", [{"op": "filter", "formula": 'day >= "2024-02-01" and day < date("2024-03-01")'}])
    assert p.frame("t")["n"].to_list() == [2]
    for formula in ("city", "city > 3", 'n == "old"', "col()", "col(n)", 'n in [1, "a"]', "-" * 5000 + "n"):
        with pytest.raises(PipelineError):
            p.steps("t", [{"op": "filter", "formula": formula}])


def test_a_role_can_be_taken_away(project):
    assert project.roles("people", city="ignore")["city"] == "ignore"
    assert "city" not in project.roles("people", city=None)


def test_import_and_profile_say_how_far_they_are(project, tmp_path):
    path = tmp_path / "steps.csv"
    path.write_text("a,b\n1,x\n2,y\n")
    told = []

    def progress(stage, share=None):
        told.append((stage, share))

    project.add(path, "steps", progress=progress)
    assert told[0] == ("Copying the file into the project", 1)
    assert told[-1] == ("Working out the types from 2 rows", None)
    told.clear()
    project.profile("steps", progress=progress)
    assert told == [("Reading the table", None), ("Column 1 of 2: a", 0), ("Column 2 of 2: b", 0.5)]


def _awkward(rows: int) -> pl.LazyFrame:
    """Columns that each need a different decision, some only because of a value near the end."""
    n = range(rows)
    columns = {
        "whole": [str(i - 5) for i in n],
        "late_decimal": [str(i) for i in n[:-1]] + ["2.5"],
        "decimal": [f"{i / 7:.3f}" for i in n],
        "late_text": [f"{i / 7:.3f}" for i in n[:-1]] + ["soon"],
        "late_code": [str(i) for i in n[:-1]] + ["007"],
        "blanks": [None if i % 9 == 0 else "n/A" if i % 9 == 1 else str(i) for i in n],
        "day": [f"2024-0{1 + i % 9}-1{i % 10}" for i in n],
        "two_ways": ["2024-03-01 10:11:12" if i % 3 else "2024-03-01T10:11" for i in n],
        "zones": ["2024-03-01T10:11:12+0200" if i % 2 else "2024-03-01" for i in n],
        "few": [f"kind {i % 4}" for i in n],
        "many": [f"name {i}" for i in n],
        "huge": [str(10**20 + i) for i in n],
        "yes_no": ["yes" if i % 2 else "no" for i in n],
        "money": [f"$1,{100 + i % 800}.50" for i in n],
        "unclear": [f"0{1 + i % 9}/0{1 + i % 8}/2024" for i in n],
    }
    return pl.DataFrame({core.ROW: pl.Series(n, dtype=pl.Int64), **columns}).lazy()


def test_guessing_types_first_gives_the_same_answer(monkeypatch):
    lf, rows = _awkward(12_000), 12_000
    monkeypatch.setattr(data, "LARGE", rows + 1)
    slow = data.infer_types(lf, rows)
    monkeypatch.setattr(data, "LARGE", 0)
    assert data.infer_types(lf, rows) == slow
    assert slow[0] | {"whole": "integer", "late_decimal": "number", "late_text": "text"} == slow[0]
    assert slow[0] | {"late_code": "text", "two_ways": "datetime", "day": "date"} == slow[0]


def test_yes_or_no_and_american_dates_are_guessed_too(monkeypatch):
    rows = 12_000
    n = pl.int_range(rows)
    american = pl.format("{}/{}/{}", 1 + n % 12, 1 + n % 28, 2000 + n % 20)
    lf = pl.select(
        pl.when(n % 3 == 0).then(pl.lit("yes")).otherwise(pl.lit("no")).alias("answer"),
        american.alias("american"),
        pl.when(n == rows - 1).then(pl.lit("1/2/20")).otherwise(american).alias("late_short_year"),
        pl.when(n == rows - 1).then(pl.lit("maybe")).otherwise(pl.lit("yes")).alias("late_maybe"),
        pl.format("{}{}", 10**18 + n, n % 9).alias("too_large"),
    ).lazy().with_row_index(core.ROW)  # fmt: skip
    monkeypatch.setattr(data, "LARGE", rows + 1)
    slow = data.infer_types(lf, rows)
    monkeypatch.setattr(data, "LARGE", 0)
    assert data.infer_types(lf, rows) == slow
    assert slow[0] | {"answer": "boolean", "american": "date_mdy"} == slow[0]


@pytest.mark.parametrize("trouble", ["disk full", "file held", "little memory"])
def test_an_import_goes_on_without_the_typed_rows(tmp_path, monkeypatch, trouble):
    monkeypatch.setattr(data, "LARGE", 0)
    _awkward(12_000).select("whole", "decimal", "day").sink_csv(tmp_path / "a.csv")
    project = lc.create(tmp_path / "p")
    if trouble == "disk full":
        collect = pl.collect_all

        def full(plans, **options):
            if len(plans) > 1:
                raise pl.exceptions.ComputeError("No space left on device")
            return collect(plans, **options)

        monkeypatch.setattr(pl, "collect_all", full)
    elif trouble == "file held":  # by a virus scanner on Windows

        def held(source, target):
            raise PermissionError(13, "The file is used by another process")

        monkeypatch.setattr(store_files, "replace", held)
    else:
        monkeypatch.setattr(data, "free_memory", lambda: 1000.0)
    added = project.add(tmp_path / "a.csv", "a")
    monkeypatch.undo()
    assert added["rows"] == 12_000
    assert not list((project.store.path / "data" / added["id"]).glob("view-*"))
    assert len(project.profile("a")["columns"]) == 3


def test_values_read_in_rounds_equal_values_read_at_once():
    """A large column tries one way of writing a date after the other; a small part tries all at once."""
    lf = _awkward(12_000)
    for kind in ("date", "datetime", "date_dmy"):
        types = dict.fromkeys(("day", "two_ways", "zones", "unclear", "few", "blanks"), kind)
        whole = core.cast_table(lf, types).collect()
        parts = [core.cast_table(lf.slice(i, 4000), types).collect() for i in range(0, 12_000, 4000)]
        assert whole.equals(pl.concat(parts))


def test_a_large_import_writes_the_typed_rows_at_once(tmp_path, monkeypatch):
    monkeypatch.setattr(data, "LARGE", 0)
    keep = ["whole", "decimal", "blanks", "day", "two_ways", "few", "many"]
    _awkward(12_000).select(keep).sink_csv(tmp_path / "a.csv")
    project = lc.create(tmp_path / "p")
    folder = project.store.path / "data" / project.add(tmp_path / "a.csv", "a")["id"]
    written = store_files.find(next(folder.glob("view-*.json")).with_suffix(""))
    assert data.view_path(project.store, "a") == written
    at_import = store_files.read(written)
    written.with_suffix(".json").unlink()
    written.unlink()
    assert store_files.read(data.view_path(project.store, "a")).equals(at_import)


def test_a_type_or_a_step_changed_later_gives_the_rows_of_a_fresh_import(tmp_path, monkeypatch):
    """Kept typed rows are used again where they fit, and only the changed columns are read from the file."""
    monkeypatch.setattr(data, "LARGE", 0)
    _awkward(12_000).select("whole", "decimal", "blanks", "day", "few").sink_csv(tmp_path / "a.csv")
    project = lc.create(tmp_path / "p")
    project.add(tmp_path / "a.csv", "a")
    store = project.store
    asked, cast = [], core.cast_table
    monkeypatch.setattr(
        core, "cast_table", lambda lf, types, **k: asked.append(sorted(types)) or cast(lf, types, **k)
    )
    steps = [{"op": "fill", "columns": ["blanks"], "value": 0}, {"op": "filter", "formula": "whole > 3"}]

    def fresh() -> pl.DataFrame:
        typed = cast(data.source_scan(store, "a"), data.table_types(store, "a")).collect()
        return core.apply_steps(typed, store.table_entry("a")["steps"])[0]

    def rows() -> pl.DataFrame:
        return store_files.read(data.view_path(store, "a"))

    project.steps("a", steps)
    assert rows().equals(fresh()) and asked == []
    project.types("a", whole="number")
    assert rows().equals(fresh()) and asked == [["whole"]]
    project.steps("a", [])
    project.types("a", few="text", day="text")
    assert rows().equals(fresh()) and asked[-1] == ["day", "few", "whole"]
    assert rows().columns == [core.ROW, "whole", "decimal", "blanks", "day", "few"]
    for copy in (store.path / "data").glob("*/view-*.json"):  # as "Free up disk space" leaves them
        copy.unlink()
    assert rows().equals(fresh()) and len(asked[-1]) == 5


@pytest.mark.parametrize("links", [True, False])
def test_an_upload_is_not_written_a_second_time(tmp_path, monkeypatch, links):
    """The upload must also survive a failed import, because the user then tries again with other settings."""
    if not links:
        monkeypatch.setattr(data.os, "link", lambda *_: (_ for _ in ()).throw(OSError("not on this drive")))
    store = lc.create(tmp_path / "p").store
    file = store.path / ".tmp" / "upload-1" / "a.csv"
    file.parent.mkdir()
    file.write_bytes("Grüße,b\n1,2\n3,4\n".encode("cp1252"))
    before = file.read_bytes()
    with pytest.raises(PipelineError):
        data.import_table(store, file, header_row=9)
    assert file.read_bytes() == before
    made = data.import_table(store, file)
    assert file.read_bytes() == before and made["source"]["sha256"] == core.sha256_file(file)
    assert made["columns"] == ["Grüße", "b"] and made["rows"] == 2


def test_facts_match_numpy_and_are_kept(tmp_path):
    rng = np.random.default_rng(3)
    for values, bars in (
        (rng.normal(size=999), 20),
        (rng.integers(0, 5, 400), np.arange(-0.5, 5)),
        (np.r_[rng.integers(0, 5, 400), -9.0], np.arange(-9.5, 5)),  # no bar holds two answers
        (np.r_[0, 9999, rng.integers(0, 9999, 400)], np.arange(-0.5, 10_000, 500)),
        (np.array([2.0]), 1),
        (np.full(9, 3), 1),
    ):
        found, x = profile.describe(pl.Series(values)), values.astype(float)
        counts, edges = np.histogram(x, bins=bars)
        assert found["histogram"] == {"edges": edges.tolist(), "counts": counts.tolist()}
        assert found["unique"] == len(np.unique(x)) and found["mean"] == x.mean()
        assert list(found["quantiles"].values()) == np.quantile(x, profile.QUANTILES).tolist()
    labels = pl.Series([f"v{i % 40}" for i in range(4000)] + ["v7", None])
    found = profile.describe(labels)
    assert (found["unique"], found["longest"], found["top"][0]) == (40, 3, {"value": "v7", "count": 101})
    assert [t["value"] for t in found["top"][1:4]] == ["v0", "v1", "v10"]

    (tmp_path / "a.csv").write_text("x,y\n1,a\n2,b\n")
    project = lc.create(tmp_path / "p")
    project.add(tmp_path / "a.csv", "a")
    first = project.profile("a")
    calls = []
    original, profile.describe = profile.describe, lambda c: calls.append(c.name) or original(c)
    try:
        assert project.profile("a") == first and not calls
        project.types("a", x="category")  # other rows, so other facts
        assert project.profile("a")["columns"][0]["kind"] == "category" and set(calls) == {"x", "y"}
    finally:
        profile.describe = original


def test_damaged_facts_are_measured_again(project):
    first = project.profile("people")
    (kept,) = project.store.path.glob("data/*/*.facts")
    for damaged in ("{", "[]", '{"version": 1}'):
        kept.write_text(damaged)
        assert project.profile("people") == first


def test_profile_guesses_the_target_and_asks_about_codes(tmp_path):
    n = 300
    rows = pl.DataFrame(
        {
            "patient_id": range(n),
            "region": [i % 5 + 1 for i in range(n)],
            "sex": [i % 2 + 1 for i in range(n)],
            "weight": [i * 7 % 250 for i in range(n)],
            "same": [1] * n,
            "response": ["yes" if i % 3 else "no" for i in range(n)],
            "visits": [i % 4 for i in range(n)],
        }
    )
    rows.write_csv(tmp_path / "t.csv")
    project = lc.create(tmp_path / "p", task="classification")
    project.add(tmp_path / "t.csv")
    found = project.profile("t")
    assert [t["column"] for t in found["likely_targets"]] == ["response", "visits"]
    assert found["maybe_codes"] == ["region", "visits"]  # not two values, not an amount, not one value
    unfit = {c["name"]: c["unfit_target"] for c in found["columns"] if "unfit_target" in c}
    assert set(unfit) == {"patient_id", "weight", "same"} and "At most 100" in unfit["weight"]

    # What the profile calls impossible is what the split refuses.
    for column in unfit:
        project.roles("t", **{column: "target"})
        with pytest.raises(lc.PipelineError):
            project.split("t")
    project.roles("t", visits="target")
    project.split("t")
    project.types("t", region="category")
    assert project.profile("t")["maybe_codes"] == []


def test_a_number_that_gives_away_a_yes_or_no_is_found(tmp_path):
    """A rank correlation with two outcomes never reaches 0.95, even when one limit splits them."""
    rng, n = np.random.default_rng(1), 1000
    sick = rng.random(n) < 0.3
    columns = {
        "after": np.where(sick, 5.0, 1.0) + rng.normal(0, 0.5, n),  # measured after the outcome
        "lower": np.where(sick, 1.0, 5.0) + rng.normal(0, 0.5, n),
        "status": np.where(sick, 2, rng.choice([1, 3], n)),  # a code in the middle
        "strong": np.where(sick, 2.0, 0.0) + rng.normal(0, 1, n),  # right for 92% of pairs: a good input
        **{f"noise_{i}": rng.normal(size=n) for i in range(40)},
    }
    for name, outcome in (("words", np.where(sick, "yes", "no")), ("codes", np.where(sick, 2, 1))):
        pl.DataFrame({"outcome": outcome, **columns}).write_csv(tmp_path / f"{name}.csv")
        project = lc.create(tmp_path / f"p_{name}", task="classification")
        project.add(tmp_path / f"{name}.csv")
        project.roles(name, outcome="target")
        found = {
            w["column"]: w["evidence"] for w in project.profile(name)["warnings"] if w["kind"] == "answer"
        }
        assert set(found) == {"after", "lower", "status"}
        assert "tells the two outcomes apart" in found["after"]


def test_strong_real_measurements_are_not_called_the_answer(tmp_path):
    """Breast cancer: the best single measurement is right for 97.5% of pairs. Also with rare outcomes."""
    from sklearn.datasets import load_breast_cancer

    real = load_breast_cancer()
    rng, n = np.random.default_rng(2), 1100
    rare = {f"n{i}": rng.normal(size=n) for i in range(200)}
    tables = {
        "cancer": {"outcome": real.target, **{f"m{i}": real.data[:, i] for i in range(30)}},
        "rare": {"outcome": (np.arange(n) % 100 == 0).astype(int), **rare},
    }
    for name, columns in tables.items():
        pl.DataFrame(columns).write_csv(tmp_path / f"{name}.csv")
        project = lc.create(tmp_path / f"p_{name}", task="classification")
        project.add(tmp_path / f"{name}.csv")
        project.roles(name, outcome="target")
        assert [w for w in project.profile(name)["warnings"] if w["kind"] == "answer"] == []


def test_all_rows_are_sorted_not_only_those_on_the_page(tmp_path, monkeypatch):
    rows = range(500)
    pl.DataFrame(
        {
            "place": rows,
            "spent": [None if i % 50 == 0 else (i * 37) % 500 for i in rows],
            "name": [["bo", "Ann", "Cy"][i % 3] for i in rows],
        }
    ).write_csv(tmp_path / "t.csv")
    p = lc.create(tmp_path / "p", task="regression")
    p.add(tmp_path / "t.csv")
    wanted = p.frame("t").sort("spent", "place", descending=[True, False], nulls_last=True)
    for most in (data.TOP_ROWS, 0):  # the quick way for the first rows, and the one for rows far down
        monkeypatch.setattr(data, "TOP_ROWS", most)
        shown = [
            data.preview(p.store, "t", at, 100, sort="spent", down=True)["rows"] for at in range(0, 500, 100)
        ]
        assert [r["place"] for page in shown for r in page] == wanted["place"].to_list()
        names = data.preview(p.store, "t", 0, 200, sort="name")["rows"]
        assert [r["name"] for r in names[165:169]] == ["Ann", "Ann", "bo", "bo"]  # capitals do not count
        assert [r["place"] for r in names[:3]] == [1, 4, 7]  # the same value: the order of the table
    p.roles("t", spent="target")
    p.steps("t", [{"op": "drop_missing", "columns": ["spent"]}])
    p.split("t")
    locked = store_files.read(data.split_file(p.store, p.store.manifest()["active_split"]["id"], "test"))
    for imported in (False, True):
        seen = data.preview(p.store, "t", 0, 1000, imported, "spent", True)["rows"]
        assert seen and not {r["place"] for r in seen} & set(locked["place"])
    with pytest.raises(PipelineError, match="No column named nope"):
        data.preview(p.store, "t", sort="nope")


def test_the_number_of_different_ids_is_an_amount():
    names = ("game_id", "different_game_id", "most_common_game_id", "different_playId", "playId")
    assert [data.names_rows(n) for n in names] == [True, False, True, False, True]


def test_the_page_asks_where_the_names_are_before_it_imports(add, tmp_path):
    (tmp_path / "t.csv").write_text("Report Q1;;\n;;\nmade by;Zoë;\nid;price;city\n1;2;Oslo\n2;3;Rome\n")
    p = lc.create(tmp_path / "asks")
    with pytest.raises(PipelineError, match=r"^The column names seem to be in row 4") as asked:
        p.add(tmp_path / "t.csv")
    assert asked.value.details[0] == {"header_row": 4} and not p.store.manifest()["tables"]
    assert [d["row"] for d in asked.value.details[1:]] == [1, 2, 3, 4, 5, 6]
    assert asked.value.details[3]["cells"] == ["made by", "Zoë", ""]
    p.add(tmp_path / "t.csv", header_row=4)
    assert p.frame("t").columns[1:] == ["id", "price", "city"]
    # For somebody who insists on the first row the hint comes before all other notes.
    assert "names seem to be in row 4" in p.add(tmp_path / "t.csv", "u", header_row=1)["notes"][0]


def test_names_far_down_are_among_the_rows_shown():
    rows = [["Report"]] * 20 + [["id", "price"]] + [["1", "2"]] * 5
    shown = data._first_rows(rows, 21)
    assert [r["row"] for r in shown] == list(range(16, 24)) and shown[5]["cells"] == ["id", "price"]
    # The first of these rows is row 11 of a sheet that was read from there.
    assert [r["row"] for r in data._first_rows(rows[10:], 21, 11)] == list(range(16, 24))


def test_a_file_that_is_there_already_is_not_stored_again(tmp_path, monkeypatch):
    """A name for the same rows needs no second copy, and in the form of DuckDB writing one takes the longest."""
    pl.DataFrame({"a": [1, 2]}).write_parquet(tmp_path / "a.parquet")
    p = lc.create(tmp_path / "p")
    first = p.add(tmp_path / "a.parquet", "one")
    monkeypatch.setattr(store_files, "take", lambda *_: pytest.fail("stored again"))
    assert p.add(tmp_path / "a.parquet", "two")["id"] == first["id"]
    assert p.query("select sum(a) from two").item() == 3
