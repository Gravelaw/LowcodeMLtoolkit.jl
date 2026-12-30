"""A list to check: drawn fairly, read back safely, and good enough to train on."""

import json

import numpy as np
import polars as pl
import pytest
from openpyxl import Workbook, load_workbook

import lowcodeml as lc
from lowcodeml import PipelineError, data, origin, store_files
from lowcodeml.cli import main


def payments(seed=0, rows=3000, cases=0.05):
    """Payments with real cases, of which a search finds some. Nothing in the file says which."""
    rng = np.random.default_rng(seed)
    real = rng.random(rows) < cases
    table = pl.DataFrame(
        {
            "id": [f"p{i}" for i in range(rows)],
            "amount": rng.normal(0, 1, rows) + real * rng.normal(2.5, 1, rows),
            "speed": rng.normal(0, 1, rows) - real * 2,
            "city": rng.choice(["Tromsø", "Rome", "Lima"], rows),
        }
    )
    return table, dict(zip(table["id"], real.tolist(), strict=True))


def project(folder, table, **roles):
    folder.mkdir(exist_ok=True)
    table.write_csv(folder / "payments.csv")
    p = lc.create(folder / "project")
    p.add(folder / "payments.csv")
    if roles:
        p.roles("payments", **roles)
    return p


def judged(made, real, key="id"):
    """The file as a person sends it back."""
    sheet = pl.read_csv(made["path"], infer_schema=False)
    return sheet.with_columns(pl.Series("verdict", ["yes" if real[k] else "no" for k in sheet[key]]))


@pytest.fixture
def checked(tmp_path):
    table, real = payments()
    p = project(tmp_path, table, id="id")
    return p, p.find_unusual("payments", handle="40/1000"), real


def test_a_list_says_nothing_about_the_search(checked):
    p, run, _ = checked
    made = p.make_list(run, kind="csv")
    assert (made["rows"], made["others"], made["rest"]) == (120, 24, 2880)
    sheet = pl.read_csv(made["path"], infer_schema=False)
    assert (
        sheet.columns == ["id", "amount", "speed", "city", "verdict"] and sheet["verdict"].null_count() == 144
    )
    assert "Tromsø" in sheet["city"]
    scores = store_files.read(p.store.path / "runs" / run["id"] / "rows")["answer"].to_numpy()
    most = {f"p{i}" for i in np.argsort(-scores, kind="stable")[:120]}
    on_top = [i in most for i in sheet["id"]]
    assert sum(on_top) == 120 and not all(on_top[:120])  # mixed, not the flagged ones first
    kept = json.loads((p.store.path / "lists" / "0001" / "list.json").read_text("utf-8"))
    assert kept["seed"] == 42 and kept["method"] == "distance" and kept["chance"] == pytest.approx(24 / 2880)
    # The same seed draws the same rows, another one others. A name that is taken gets a number.
    again, other = p.make_list(run, kind="csv"), p.make_list(run, seed=1, rows=50, others=1.0, kind="csv")
    assert again["file"] == "payments to check 2.csv"
    assert pl.read_csv(again["path"]).equals(pl.read_csv(made["path"]))
    assert (other["rows"], other["others"]) == (50, 50)
    assert [one["list"] for one in p.lists(run)] == ["0003", "0002", "0001"]


def test_a_checked_list_becomes_a_table_with_a_target(checked, tmp_path):
    p, run, real = checked
    made = p.make_list(run, kind="csv")
    judged(made, real).write_csv(tmp_path / "back.csv", separator=";")
    found = p.read_list(1, tmp_path / "back.csv", judge="Dana")
    top, low = found["flagged"], found["others"]
    assert (top["listed"], top["checked"], low["checked"], found["unchecked"]) == (120, 120, 24, 0)
    assert found["words"].startswith(
        f"{top['real']} of 120 flagged rows were real, and {low['real']} of 24 random"
    )
    entry = p.store.table_entry(found["table"])
    assert entry["roles"] == {"id": "id", "verdict": "target", "stands_for": "weight"}
    made_table = store_files.read(data.view_path(p.store, found["table"]))
    assert not {"unusual", "unusual_score", "random"} & set(made_table.columns)  # the old score is no input
    counts = dict(made_table["stands_for"].value_counts().iter_rows())
    assert counts == {1.0: 120, 120.0: 24} and made_table["stands_for"].sum() == 3000
    kept = p.lists()[0]["checked"][0]
    assert kept["judge"] == "Dana" and kept["when"] and kept["table"] == "payments checked"
    assert "Dana" not in (p.store.path / "audit.jsonl").read_text("utf-8")
    assert "a person checked" in origin.origins(p.store, found["table"])["verdict"]["sentence"]

    # Models learn without the weights and are scored with them, unless asked.
    lc_task(p)
    p.split(found["table"], folds=3)
    plain, weighed = p.train("logistic"), p.train("logistic", learn_weight=True)
    assert plain["spec"]["weight"] == "stands_for" and plain["spec"]["learn_weight"] is False
    assert "learn_weight" not in weighed["spec"]
    assert "stands_for" not in plain["spec"]["features"]
    p.save_copy(found["table"], "copy")
    assert data.was_checked(p.store, "copy") and not data.was_checked(p.store, "payments")


def lc_task(p):
    from lowcodeml import actions

    actions.set_task(p.store, "classification")


def test_no_verdict_is_never_a_no(checked, tmp_path):
    p, run, real = checked
    made = p.make_list(run, kind="csv")
    sheet = judged(made, real)
    part = sheet.with_columns(verdict=pl.when(pl.int_range(pl.len()) < 100).then("verdict"))
    part.write_csv(tmp_path / "part.csv")
    found = p.read_list(1, tmp_path / "part.csv")
    assert found["unchecked"] == 44 and found["rows"] == 100
    table = store_files.read(data.view_path(p.store, found["table"]))
    assert table.height == 100 and table["stands_for"].sum() == pytest.approx(3000)
    assert any("44 rows have no verdict" in n for n in found["notes"])
    # Rows that are missing from the file are the same as rows without a verdict.
    sheet.head(100).write_csv(tmp_path / "cut.csv")
    same = p.read_list(1, tmp_path / "cut.csv")
    assert (same["table"], same["unchecked"]) == ("payments checked 2", 44)
    assert store_files.read(data.view_path(p.store, same["table"])).equals(table)
    # Only flagged rows: nothing is said about the others.
    scores = store_files.read(p.store.path / "lists" / "0001" / "rows")
    only = sheet.with_columns(verdict=pl.when(~scores["random"]).then("verdict"))
    only.write_csv(tmp_path / "only.csv")
    found = p.read_list(1, tmp_path / "only.csv")
    assert "nothing is known about the other rows" in found["words"] and found["share"] is None


def test_other_verdicts_and_one_kind(checked, tmp_path):
    p, run, real = checked
    made = p.make_list(run, kind="csv")
    sheet = judged(made, real)
    sheet.with_columns(verdict=pl.lit("no")).write_csv(tmp_path / "no.csv")
    found = p.read_list(1, tmp_path / "no.csv")
    assert found["table"] is None and any("rows of both kinds" in n for n in found["notes"])
    assert found["words"] == (
        "0 of 120 flagged rows were real, and 0 of 24 random ones. Up to 14% of the other rows may still be real."
    )
    before = len(p.lists()[0]["checked"])
    for verdict, said in (
        (pl.lit("maybe"), "Found: maybe"),
        (pl.lit(None, pl.String), "No row has a verdict"),
    ):
        sheet.with_columns(verdict=verdict).write_csv(tmp_path / "odd.csv")
        with pytest.raises(PipelineError, match=said):
            p.read_list(1, tmp_path / "odd.csv")
    sheet.drop("verdict").write_csv(tmp_path / "none.csv")
    with pytest.raises(PipelineError, match="no column 'verdict'"):
        p.read_list(1, tmp_path / "none.csv")
    assert len(p.lists()[0]["checked"]) == before
    # Excel writes TRUE, and somebody ticks with an x.
    words = {"yes": "TRUE", "no": " N "}
    sheet.with_columns(pl.col("verdict").replace_strict(words)).write_csv(tmp_path / "excel.csv")
    assert p.read_list(1, tmp_path / "excel.csv")["flagged"]["real"] > 0


def test_changed_and_repeated_ids_are_refused(checked, tmp_path):
    p, run, real = checked
    sheet = judged(p.make_list(run, kind="csv"), real)
    first = pl.int_range(pl.len()) == 0
    for change, said in (
        (sheet.with_columns(id=pl.when(first).then(pl.lit("p999999")).otherwise("id")), "not on list 0001"),
        (sheet.with_columns(id=pl.when(first).then(None).otherwise("id")), "blank"),
        (pl.concat([sheet, sheet.head(1)]), "more than once"),
    ):
        change.write_csv(tmp_path / "changed.csv")
        with pytest.raises(PipelineError, match=said):
            p.read_list(1, tmp_path / "changed.csv")
    assert set(p.store.manifest()["tables"]) == {"payments"} and not p.lists()[0]["checked"]


def test_an_id_that_repeats_cannot_carry_a_verdict(tmp_path):
    table, _ = payments()
    twice = table.with_columns(id=pl.when(pl.col("id") == "p7").then(pl.lit("p8")).otherwise("id"))
    p = project(tmp_path, twice, id="id")
    with pytest.raises(PipelineError, match="'id' repeats: p8"):
        p.make_list(p.find_unusual("payments"), kind="csv")


def test_ids_that_excel_would_change(tmp_path):
    table, real = payments()
    table = table.with_columns(id=pl.col("id").str.strip_prefix("p").str.zfill(6))
    p = project(tmp_path, table, id="id")
    made = p.make_list(p.find_unusual("payments"), kind="csv")
    assert "drops zeros in front" in made["notes"][0]
    sheet = judged(made, {f"{int(k[1:]):06d}": v for k, v in real.items()})
    sheet.with_columns(pl.col("id").str.strip_chars_start("0")).write_csv(tmp_path / "excel.csv")
    with pytest.raises(PipelineError, match="Excel may have changed them"):
        p.read_list(1, tmp_path / "excel.csv")
    sheet.write_csv(tmp_path / "back.csv")
    assert p.read_list(1, tmp_path / "back.csv")["table"]


def test_without_ids_rows_have_numbers(tmp_path):
    table, real = payments()
    p = project(tmp_path, table.drop("id"))
    made = p.make_list(p.find_unusual("payments", handle="40/1000"), kind="csv")
    sheet = judged(made, {str(int(k[1:]) + 1): v for k, v in real.items()}, "row")
    assert sheet.columns[:2] == ["row", "table_checksum"] and sheet["table_checksum"].n_unique() == 1
    book = Workbook()  # as Excel saves it: numbers are numbers, and yes is a word
    book.active.append(sheet.columns)
    for line in sheet.with_columns(pl.col("row").cast(pl.Int64)).iter_rows():
        book.active.append(line)
    book.save(tmp_path / "back.xlsx")
    found = p.read_list(1, tmp_path / "back.xlsx")
    truth = np.array(list(real.values()))
    listed = store_files.read(p.store.path / "lists" / "0001" / "rows")
    assert found["flagged"]["real"] == truth[listed.filter(~pl.col("random"))["__row"].to_numpy()].sum()
    kept = store_files.read(data.view_path(p.store, found["table"]))
    assert "row" not in kept.columns and "table_checksum" not in kept.columns
    sheet.with_columns(table_checksum=pl.lit("t000000000000")).write_csv(tmp_path / "other.csv")
    with pytest.raises(PipelineError, match="another table"):
        p.read_list(1, tmp_path / "other.csv")


def test_answers_that_are_already_there_stay_off_the_list(tmp_path):
    table, real = payments()
    table = table.with_columns(
        fraud=pl.Series([1 if v and i % 2 else 0 for i, v in enumerate(real.values())])
    )
    p = project(tmp_path, table, id="id")
    made = p.make_list(p.find_unusual("payments", handle="40/1000", known="fraud=1"), kind="csv")
    sheet = judged(made, real)
    assert "fraud" not in sheet.columns and any("'fraud'" in n or "fraud" in n for n in made["notes"])
    sheet.write_csv(tmp_path / "back.csv")
    found = p.read_list(1, tmp_path / "back.csv")
    assert p.store.table_entry(found["table"])["roles"]["fraud"] == "ignore"


def test_a_survey_weight_goes_into_the_new_one(tmp_path):
    table, real = payments()
    table = table.with_columns(people=pl.Series(1 + np.arange(3000) % 3))
    p = project(tmp_path, table, id="id", people="weight")
    made = p.make_list(p.find_unusual("payments", handle="40/1000", learn_weight=False), kind="csv")
    judged(made, real).write_csv(tmp_path / "back.csv")
    found = p.read_list(1, tmp_path / "back.csv")
    kept = store_files.read(data.view_path(p.store, found["table"]))
    assert set((kept["stands_for"] / kept["people"]).round(6)) == {1.0, 120.0}
    assert p.store.table_entry(found["table"])["roles"]["people"] == "ignore"


def test_the_table_may_change_after_the_search(checked, tmp_path):
    p, run, real = checked
    made = p.make_list(run, kind="csv")
    p.steps("payments", [{"op": "derive", "name": "twice", "formula": "speed * 2"}])
    judged(made, real).write_csv(tmp_path / "back.csv")
    found = p.read_list(1, tmp_path / "back.csv")
    assert "twice" not in store_files.read(data.view_path(p.store, found["table"])).columns


def test_wrong_asks(checked, tmp_path):
    p, run, _ = checked
    groups = p.find_groups("payments", 3)
    for ask, said in (
        (lambda: p.make_list(groups), "unusual rows"),
        (lambda: p.make_list(run, 121, kind="csv"), "1 to 120 flagged"),
        (lambda: p.make_list(run, 0, kind="csv"), "1 to 120 flagged"),
        (lambda: p.make_list(run, others=0, kind="csv"), "more than 0"),
        (lambda: p.make_list(run, file="../x.csv"), "plain name"),
        (lambda: p.make_list(run, file="x.pdf"), "must end in"),
        (lambda: p.read_list(7, tmp_path / "x.csv"), "no list 0007"),
    ):
        with pytest.raises(PipelineError, match=said):
            ask()


def test_the_weighted_share_is_right_on_average(tmp_path):
    """The whole table has 5% cases. Flagged rows hold far more; the weights undo that. 200 tables of 5,000 rows, each
    with its own search, were off by 0.2 points on average; here the draws differ and the table stays."""
    table, real = payments(rows=5000)
    p = project(tmp_path, table, id="id")
    run = p.find_unusual("payments", handle="40/1000")
    off, plain = [], []
    for seed in range(40):
        made = p.make_list(run, seed=seed, kind="csv")
        judged(made, real).write_csv(tmp_path / "back.csv")
        found = p.read_list(made["list"], tmp_path / "back.csv", f"t{seed}")
        kept = store_files.read(data.view_path(p.store, f"t{seed}"), columns=["verdict", "stands_for"])
        yes = (kept["verdict"].cast(pl.String).is_in(["yes", "true"])).to_numpy()
        weighed = float(np.average(yes, weights=kept["stands_for"]))
        assert weighed == pytest.approx(found["share"])
        off.append(weighed - np.mean(list(real.values())))
        plain.append(yes.mean())
    assert abs(np.mean(off)) < 0.015 and np.mean(plain) > 0.3


def test_on_the_command_line(checked, tmp_path, capsys):
    p, _, real = checked
    at = ["--project", str(p.store.path)]
    assert main(["make-list", "1", "--rows", "100", "--file", "mine.csv", *at]) == 0
    assert "100 flagged rows and 20 random ones" in capsys.readouterr().out
    judged({"path": p.store.path / "exports" / "mine.csv"}, real).write_csv(tmp_path / "back.csv")
    assert main(["read-list", "1", str(tmp_path / "back.csv"), "--judge", "Dana", *at]) == 0
    said = capsys.readouterr().out
    assert "of 100 flagged rows were real" in said and "Made table 'payments checked'" in said
    assert main(["lists", *at]) == 0
    assert "mine.csv" in capsys.readouterr().out


def test_ids_that_moved_to_other_rows_are_refused(tmp_path):
    table, real = payments()
    table = table.with_columns(
        day=pl.date(2026, 1, 1) + pl.duration(days=pl.int_range(pl.len()) % 90), pin=pl.lit("007")
    )
    p = project(tmp_path, table, id="id")
    sheet = judged(p.make_list(p.find_unusual("payments", handle="40/1000"), kind="csv"), real)

    def read(changed):
        changed.write_csv(tmp_path / "back.csv", separator=";")
        return p.read_list(1, tmp_path / "back.csv")

    swapped = pl.concat([sheet["id"][1:2], sheet["id"][:1], sheet["id"][2:]])
    for ids, said in ((sheet["id"].shift(1, fill_value=sheet["id"][-1]), "144 rows"), (swapped, "2 rows")):
        with pytest.raises(PipelineError, match=f"In {said} of this file .* another row of the list"):
            read(sheet.with_columns(id=ids))
    with pytest.raises(
        PipelineError, match="another row of the list"
    ):  # most rows cut away, and one id wrong
        read(sheet.with_columns(id=pl.Series([sheet["id"][5], *sheet["id"][1:]])).head(3))
    assert not p.lists()[0]["checked"]

    # Another order, fewer digits, a decimal comma, dates of another country, lost zeros and a corrected cell are fine.
    number = (
        pl.col("amount", "speed")
        .cast(pl.Float64)
        .round(2)
        .cast(pl.String)
        .str.replace(".", ",", literal=True)
    )
    shown = sheet.sort("speed").with_columns(
        number,
        day=pl.col("day").str.to_date().dt.strftime("%d/%m/%Y"),
        pin=pl.lit("7"),
        city=pl.when(pl.int_range(pl.len()) == 3).then(pl.lit("Oslo")).otherwise("city"),
    )
    whole = sheet.with_columns(pl.col("amount", "speed").cast(pl.Float64).round(0))
    plain = read(sheet)
    for good in (shown, sheet.select("verdict", "id"), whole):
        again = read(good)
        assert (again["flagged"], again["others"]) == (plain["flagged"], plain["others"])


def test_moved_row_numbers_are_refused(tmp_path):
    table, real = payments()
    p = project(tmp_path, table.drop("id"))
    made = p.make_list(p.find_unusual("payments", handle="40/1000"), kind="csv")
    sheet = judged(made, {str(int(k[1:]) + 1): v for k, v in real.items()}, "row")
    sheet.with_columns(row=pl.col("row").shift(1, fill_value=sheet["row"][-1])).write_csv(
        tmp_path / "back.csv"
    )
    with pytest.raises(PipelineError, match="another row of the list, by 'row'"):
        p.read_list(1, tmp_path / "back.csv")


def filled(made, tmp_path, say, change=lambda rows: rows, name="back.xlsx"):
    """The Excel file as a person saves it: a verdict in each row, perhaps with the rows changed."""
    book = load_workbook(made["path"])
    page = book.worksheets[0]
    head, *rows = [list(row) for row in page.iter_rows(values_only=True)]
    for row in rows:
        row[-1] = say(dict(zip(head, row, strict=True)))
    for at, row in enumerate(change(rows), 2):
        for column, value in enumerate(row, 1):
            page.cell(at, column).value = value
    book.save(tmp_path / name)
    return tmp_path / name


def test_an_excel_list_keeps_ids_and_offers_yes_and_no(tmp_path):
    table, real = payments()
    ids = [f"{i:07d}" if i % 2 else f"12345678901234{i:05d}" for i in range(table.height)]
    answers = dict(zip(ids, real.values(), strict=True))
    table = table.with_columns(
        pl.Series("id", ids),
        day=pl.date(2026, 1, 1) + pl.duration(days=pl.int_range(pl.len()) % 90),
        at=pl.datetime(2026, 1, 1, 8) + pl.duration(minutes=pl.int_range(pl.len())),
        paid=pl.int_range(pl.len()) % 3 == 0,
    )
    p = project(tmp_path, table)
    p.types("payments", id="text")
    p.roles("payments", id="id")
    run = p.find_unusual("payments", handle="40/1000")
    plain, made = p.make_list(run, kind="csv"), p.make_list(run, kind="xlsx")
    assert made["file"] == "payments to check.xlsx" and plain["file"] == "payments to check.csv"
    assert any("Excel changes some ids" in n for n in plain["notes"]) and not made["notes"]

    book = load_workbook(made["path"])
    page, about = book.worksheets
    head, *rows = page.iter_rows(values_only=True)
    assert head[0] == "id" and head[-1] == "verdict" and {row[-1] for row in rows} == {None}
    assert [row[0] for row in rows] == pl.read_csv(plain["path"], infer_schema=False)["id"].to_list()
    (offered,) = page.data_validations.dataValidation
    last = page.cell(1, len(head)).column_letter
    assert (str(offered.sqref), offered.formula1) == (f"{last}2:{last}{len(rows) + 1}", '"yes,no"')
    assert page.auto_filter.ref == f"A1:{last}{len(rows) + 1}"
    said = " ".join(str(v) for row in about.iter_rows(values_only=True) for v in row).lower()
    assert "yes or no" in said and not any(word in said for word in ("flag", "random", "score"))

    # Sorted by a heading, every row stays whole. The verdicts are the same as from a CSV file.
    back = filled(
        made, tmp_path, lambda row: "yes" if answers[row["id"]] else "no",
        lambda rows: sorted(rows, key=lambda row: row[1]),
    )  # fmt: skip
    judged(plain, answers).write_csv(tmp_path / "back.csv")
    one, other = p.read_list(plain["list"], tmp_path / "back.csv"), p.read_list(made["list"], back)
    assert one["words"] == other["words"] and one["share"] == other["share"]


def test_verdicts_in_an_excel_file(checked, tmp_path):
    """TRUE and 1 are a yes too, blank is nothing, and ids that moved by one row are refused."""
    p, run, real = checked
    made = p.make_list(run, kind="xlsx")
    expected = sum(real[row] for row in pl.read_excel(made["path"])["id"])
    ways = [("Yes", "No"), (True, False), (1, 0)]
    for n, (yes, no) in enumerate(ways):
        back = filled(made, tmp_path, lambda row, yes=yes, no=no: yes if real[row["id"]] else no)
        found = p.read_list(made["list"], back, f"t{n}")
        assert found["flagged"]["real"] + found["others"]["real"] == expected and not found["unchecked"]
    with pytest.raises(PipelineError, match="No row has a verdict yet"):
        p.read_list(made["list"], made["path"])

    def moved(rows):
        return [[a[0], *b[1:]] for a, b in zip(rows[1:] + rows[:1], rows, strict=True)]

    back = filled(made, tmp_path, lambda row: "yes" if real[row["id"]] else "no", moved)
    with pytest.raises(PipelineError, match="belong to another row of the list"):
        p.read_list(made["list"], back)


def test_an_excel_list_without_ids(tmp_path):
    table, _ = payments()
    p = project(tmp_path, table.drop("id"))
    made = p.make_list(p.find_unusual("payments", handle="40/1000"), kind="xlsx")
    back = filled(made, tmp_path, lambda row: "yes" if row["amount"] > 2 else "no")
    assert p.read_list(1, back)["unchecked"] == 0


def test_the_kind_of_a_list(checked, tmp_path, capsys):
    p, run, _ = checked
    for options, words in (
        ({"kind": "parquet"}, "written as xlsx or csv"),
        ({"kind": "xlsx", "file": "mine.csv"}, "does not end in .xlsx"),
        ({"file": "mine.parquet"}, "must end in .xlsx or .csv"),
    ):
        with pytest.raises(PipelineError, match=words):
            p.make_list(run, **options)
    assert p.make_list(run, file="mine.xlsx")["path"].endswith("mine.xlsx")
    assert main(["make-list", "1", "--kind", "xlsx", "--project", str(p.store.path)]) == 0
    assert "payments to check.xlsx" in capsys.readouterr().out


def test_a_list_that_cannot_be_written_is_not_kept(tmp_path):
    table, _ = payments()
    table = table.with_columns(note=pl.lit("x" * 33_000))
    p = project(tmp_path, table, id="id", note="ignore")
    run = p.find_unusual("payments", handle="40/1000")
    with pytest.raises(PipelineError, match="longer text"):
        p.make_list(run, kind="xlsx")
    assert p.lists() == [] and not list((p.store.path / "exports").glob("*"))
    assert p.make_list(run, kind="csv")["list"] == "0001"
