"""Import, types, roles and table steps."""

import sqlite3
import sys

import polars as pl
import pytest

import lowcodeml as lc
from lowcodeml import PipelineError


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
    kinds = {"a": "category", "b": "number", "c": "boolean", "d": "date", "e": "amount", "f": "category"}
    assert {c: t for c, t in meta["types"].items() if c != "a"} == {
        c: t for c, t in kinds.items() if c != "a"
    }
    assert meta["types"]["a"] in ("text", "category")  # row 6001 does not fit a number
    assert any("'a' looks like integer, but 1 value(s)" in n for n in meta["notes"])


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
    with pytest.raises(PipelineError, match="Tables: a, b"):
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
    assert (refused.value.code, refused.value.details) == ("title_rows", [{"header_row": 4}])
    assert add(TITLED, header_row=4)[1]["rows"] == 3


@pytest.mark.parametrize("title", ["Report Q1;;", "Report Q1"])
def test_a_title_row_read_as_the_header_gets_a_note(add, title):
    notes = add(f"{title}\nid;price;city\n1;2;Oslo\n2;3;Rome\n")[1]["notes"]
    assert any("names seem to be in row 2" in n for n in notes)


def test_a_too_long_row_is_not_blamed_on_titles(add):
    with pytest.raises(PipelineError) as refused:
        add("a,b\n1,2\n1,2,3\n4,5\n")
    assert refused.value.code == "unreadable"


def test_excel_titles_and_repeated_names(tmp_path):
    import openpyxl

    book = openpyxl.Workbook()
    for row in (["Sales January"], ["id", "Amount", "Amount", None], [1, 5, 6, "x"], [2, 7, 8, "y"]):
        book.active.append(row)
    book.save(tmp_path / "b.xlsx")
    p = lc.create(tmp_path / "p")
    assert any("names seem to be in row 2" in n for n in p.add(tmp_path / "b.xlsx", "t")["notes"])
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
        ('a,b\n"$1,200.50",1\n"(3)",1\n', "amount", [1200.5, -3]),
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
