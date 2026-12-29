"""Exact decimals and sizes of numbers: tables, SQL and files keep them, and models see the same numbers as before."""

import numpy as np
import openpyxl
import polars as pl
import pytest

import lowcodeml as lc
from lowcodeml import data, sql, store_files
from lowcodeml import portable as core


def shop(folder, rows=300, form="decimal"):
    rng = np.random.default_rng(2)
    cents = rng.integers(1, 500_000, rows)
    frame = pl.DataFrame({"id": np.arange(rows), "cents": cents, "age": rng.integers(18, 90, rows)})
    price = pl.format("{}.{}", pl.col("cents") // 100, (pl.col("cents") % 100).cast(pl.String).str.zfill(2))
    frame = frame.select(
        "id", price.alias("price"), "age", y=pl.col("cents") / 1000 + pl.Series(rng.normal(size=rows))
    )
    if form == "money":
        frame = frame.with_columns(pl.format("€ {}", "price").alias("price"))
    frame.write_csv(folder / f"{form}.csv")
    return folder / f"{form}.csv", frame


def stored(p, table):
    return store_files.schema(data.view_path(p.store, table), exact=True)


def test_money_is_exact_in_a_new_table_and_sums_to_the_cent(tmp_path):
    p = lc.create(tmp_path / "p", task="analysis")
    (tmp_path / "t.csv").write_text(
        "a,b,c,d,e\n" + '$0.10,"€ 1.200,505",12%,0.10,"$1,200"\n' * 3 + '$0.20,"€ 3,5",7.5%,0.20,$5\n'
    )
    p.add(tmp_path / "t.csv", "t")
    assert p.types("t") == {
        "a": "amount_2",
        "b": "amount_comma_3",
        "c": "amount",
        "d": "number",
        "e": "amount_2",
    }
    assert stored(p, "t")["b"] == pl.Decimal(18, 3) and p.frame("t").schema["b"] == pl.Float64
    found = p.query("SELECT sum(a) = 0.5 AS a, sum(b) = 3605.015 AS b, sum(c) = 43.5 AS c FROM t")
    assert found.row(0) == (True, True, True)


def test_models_give_the_same_answers_for_exact_and_usual_numbers(tmp_path):
    file, _ = shop(tmp_path)
    said = []
    for kind in ("number", "decimal_2"):
        p = lc.create(tmp_path / kind, task="regression")
        p.add(file, "t")
        p.types("t", price=kind)
        p.roles("t", y="target", id="id")
        p.split("t")
        for model in ("ridge", "lightgbm", "neural_network"):
            run = p.train(model)
            assert run["spec"]["inputs"]["price"] == "number"  # an older app reads the model too
            p.predict(run, file, out := tmp_path / f"{kind}-{model}.csv")
            said.append((model, run["summary"]["rmse"]["mean"], out.read_bytes()))
        assert isinstance(stored(p, "t")["price"], pl.Decimal) == (kind == "decimal_2")
        assert isinstance(
            store_files.schema(data.split_file(p.store, run["split"], "dev"), exact=True)["price"], pl.Decimal
        ) == (kind == "decimal_2")
    assert said[:3] == said[3:]


def test_more_places_are_found_and_never_cut_off(tmp_path):
    (tmp_path / "t.csv").write_text("a\n0.10\n0.125\n1.500\n")
    p = lc.create(tmp_path / "p", task="analysis")
    p.add(tmp_path / "t.csv", "t")
    with pytest.raises(lc.PipelineError, match="1 value"):
        p.types("t", a="decimal_2")
    p.types("t", a="decimal_3")
    assert p.query("SELECT sum(a) = 1.725 AS same FROM t")["same"].item()
    for text, fits in (
        ("1e3", False),
        ("-.5", True),
        ("12345678901234567.1", False),
        ("7.", True),
        ("+3.00000", True),
    ):
        one = pl.DataFrame({"a": [text]}).select(core.cast_expr("a", "decimal_2", pl.String(), exact=True))
        assert (one["a"][0] is not None) == fits, text


def test_a_fix_with_more_places_keeps_its_value(tmp_path):
    (tmp_path / "t.csv").write_text("a,b\n$0.10,1\n$0.15,2\n,3\n$0.10,4\n")
    p = lc.create(tmp_path / "p", task="analysis")
    p.add(tmp_path / "t.csv", "t")
    p.steps("t", [{"op": "fill", "columns": ["a"], "how": "mean"}])
    assert stored(p, "t")["a"] == pl.Float64 and p.frame("t")["a"][2] == pytest.approx(0.35 / 3)
    p.steps("t", [{"op": "filter", "formula": "b > 1"}])
    assert stored(p, "t")["a"] == pl.Decimal(18, 2) and p.frame("t")["a"].to_list() == [0.15, None, 0.1]


def test_exact_numbers_match_usual_ones_and_a_result_stays_exact(tmp_path):
    file, frame = shop(tmp_path, form="money")
    p = lc.create(tmp_path / "p", task="analysis")
    p.add(file, "a")
    frame.select(price=pl.col("price").str.slice(2).cast(pl.Float64)).unique().with_columns(
        name=pl.format("n{}", pl.int_range(pl.len()))
    ).write_csv(tmp_path / "b.csv")
    p.add(tmp_path / "b.csv", "b")
    assert (p.types("a")["price"], p.types("b")["price"]) == ("amount_2", "number")
    joined = p.query("SELECT count(*) AS n FROM a JOIN b ON a.price = b.price")["n"].item()
    assert joined == 300
    p.save_query("SELECT age, sum(price) AS paid FROM a GROUP BY age", "sums")
    assert p.types("sums")["paid"] == "decimal_2"


def test_files_and_copies_keep_what_a_column_is(tmp_path):
    file, _ = shop(tmp_path, form="money")
    p = lc.create(tmp_path / "p", task="analysis")
    p.add(file, "t")
    p.types("t", age="uint8", y="float32")
    out = data.write_file(p.store, "t", tmp_path / "out.parquet")
    assert out[0] == 300
    kept = pl.read_parquet_schema(tmp_path / "out.parquet")
    assert (kept["price"], kept["age"], kept["y"]) == (pl.Decimal(18, 2), pl.UInt8, pl.Float32)
    assert p.frame("t").schema["age"] == pl.Int64
    p.save_copy("t", "copy")
    assert stored(p, "copy")["price"] == pl.Decimal(18, 2)
    p.add(tmp_path / "out.parquet", "back")
    assert p.types("back")["price"] == "decimal_2"
    with pytest.raises(lc.PipelineError, match="whole numbers from 0 to 255"):
        p.types("t", id="uint8")


def test_steps_calculate_in_the_usual_size(tmp_path):
    (tmp_path / "t.csv").write_text("a\n100\n120\n")
    p = lc.create(tmp_path / "p", task="analysis")
    p.add(tmp_path / "t.csv", "t")
    p.types("t", a="int8")
    p.steps("t", [{"op": "derive", "name": "twice", "formula": "a + a"}])
    assert p.frame("t")["twice"].to_list() == [200, 240]
    data.write_file(p.store, "t", tmp_path / "out.parquet")
    assert pl.read_parquet_schema(tmp_path / "out.parquet")["a"] == pl.Int8


def test_a_project_with_newer_types_tells_an_older_app(tmp_path):
    (tmp_path / "t.csv").write_text("a,b\n1,2\n3,4\n")
    p = lc.create(tmp_path / "p", task="analysis")
    p.add(tmp_path / "t.csv", "t")
    before = p.store.manifest()["format_version"]
    assert before in (1, 2)
    p.types("t", a="number")
    assert p.store.manifest()["format_version"] == before
    p.types("t", b="uint8")
    assert p.store.manifest()["format_version"] == 3
    assert lc.open(tmp_path / "p").types("t")["b"] == "uint8"
    (tmp_path / "money.csv").write_text("price\n$1.10\n$2.25\n")
    other = lc.create(tmp_path / "other", task="analysis")
    other.add(tmp_path / "money.csv", "money")
    assert other.types("money")["price"] == "amount_2"
    assert other.store.manifest()["format_version"] == 3


def test_two_files_and_a_file_done_again_count_equal_amounts_as_equal(tmp_path):
    (tmp_path / "old.csv").write_text("id,paid\n" + "".join(f"{i},{i}.10\n" for i in range(40)))
    (tmp_path / "three.csv").write_text("id,paid\n" + "".join(f"{i},${i}.125\n" for i in range(41)))
    (tmp_path / "new.csv").write_text("id,paid\n" + "".join(f"{i},${i}.10\n" for i in range(41)))
    p = lc.create(tmp_path / "p", task="analysis")
    p.add(tmp_path / "old.csv", "a")
    p.add(tmp_path / "new.csv", "b")
    assert (p.types("a")["paid"], p.types("b")["paid"]) == ("number", "amount_2")
    found = p.compare_tables("a", "b", by=["id"])
    assert (found["rows"]["changed"], found["rows"]["same"]) == (0, 40)
    p.save_query("SELECT sum(paid) AS total FROM b", "total")
    p.again("b", tmp_path / "three.csv")  # one more place is no reason to refuse a file
    assert (p.types("b")["paid"], p.types("total")["total"]) == ("amount_3", "decimal_3")
    assert p.frame("total")["total"].item() == 825.125
    p.again("b", tmp_path / "new.csv")
    assert p.types("b")["paid"] == "amount_3"
    assert p.frame("total")["total"].item() == 824.1


def test_answers_of_sql_are_numbers_in_a_browser_and_long_ones_stay_whole(tmp_path):
    (tmp_path / "t.csv").write_text("a\n$0.10\n$0.20\n")
    p = lc.create(tmp_path / "p", task="analysis")
    p.add(tmp_path / "t.csv", "t")
    asked = "SELECT sum(a) AS a, 12345678901234567.89::DECIMAL(20, 2) AS b FROM t"
    assert sql.query(p.store, asked)["rows"] == [{"a": 0.3, "b": "12345678901234567.89"}]


def long_numbers(folder):
    """17 digits before two places fit an exact decimal of 18 digits, and a usual number would round them."""
    (folder / "t.csv").write_text(
        "id,big,note\n1,1234567890123456.78,a\n1,1234567890123456.78,a\n2,1234567890123456.79,b\n3,,c\n"
    )
    p = lc.create(folder / "p", task="analysis")
    return p, p.add(folder / "t.csv", "t")


def test_digits_stay_through_every_step_that_leaves_them_alone(tmp_path):
    p, _ = long_numbers(tmp_path)
    p.types("t", big="decimal_2")
    steps = [
        {"op": "derive", "name": "x", "formula": "id * 2"},
        {"op": "rename", "names": {"big": "large"}},
        {"op": "filter", "formula": "id < 3"},
        {"op": "dedupe"},
    ]
    p.steps("t", steps)
    rows = p.frame("t", exact=True)
    assert [str(v) for v in rows["large"]] == ["1234567890123456.78", "1234567890123456.79"]
    assert p.types("t")["large"] == "decimal_2"
    assert str(p.query("SELECT max(large) AS m FROM t")["m"].item()) == "1234567890123456.79"


def test_a_long_decimal_beside_a_usual_number_is_named(tmp_path):
    p, _ = long_numbers(tmp_path)
    p.types("t", big="decimal_2")
    (tmp_path / "n.csv").write_text("id,big\n8,0.5\n9,2.25\n")
    p.add(tmp_path / "n.csv", "n")
    p.types("n", big="number")

    def notes(query):
        return " ".join(sql.query(p.store, query)["notes"])

    for mixed in (
        "SELECT big FROM t UNION ALL SELECT big FROM n",
        "SELECT big FROM t UNION ALL BY NAME SELECT big FROM n",
        "SELECT * FROM t JOIN n ON t.big = n.big",
    ):
        assert "big stands beside usual numbers" in notes(mixed), mixed
    for fine in (
        "SELECT big FROM t",
        "SELECT big * 2 + 1 FROM t WHERE big > 0.5",
        "SELECT big::DOUBLE FROM t",
        "SELECT big FROM t UNION ALL SELECT CAST(big AS DECIMAL(18, 2)) FROM n",
    ):
        assert "usual numbers" not in notes(fine), fine
    found = p.stack(["t", "n"])
    assert any("big is an exact decimal in t" in w for w in found["warnings"])


def test_a_step_that_rounds_changes_the_type_and_the_step_says_so(tmp_path):
    p, _ = long_numbers(tmp_path)
    p.types("t", big="decimal_2")
    p.steps("t", [{"op": "fill", "columns": ["big"], "how": "mean"}, {"op": "filter", "formula": "id > 0"}])
    assert p.frame("t", exact=True).schema["big"] == pl.Float64
    assert p.types("t")["big"] == "number"
    assert [s.get("rounded") for s in data.step_log(p.store, "t")] == [["big"], ["big"]]
    p.steps("t", [])
    assert p.types("t")["big"] == "decimal_2"


@pytest.mark.parametrize("rows", [1, 30_000])
def test_long_numbers_in_a_text_file_are_named(tmp_path, rows):
    lines = "1234567890123456.78,12345678901234567890.5,0.12345678901234567890,1.5\n" * rows
    (tmp_path / "t.csv").write_text("a,b,c,d\n" + lines)
    p = lc.create(tmp_path / "p", task="analysis")
    notes = [n for n in p.add(tmp_path / "t.csv", "t")["notes"] if "digit" in n]
    assert len(notes) == 2 and "'a'" in notes[0] and "decimal_2" in notes[0]
    assert "'b'" in notes[1] and "the type Text" in notes[1]
    p.types("t", a="decimal_2")
    assert str(p.frame("t", exact=True)["a"][0]) == "1234567890123456.78"


def test_excel_gets_long_decimals_as_text_with_a_note(tmp_path):
    p, _ = long_numbers(tmp_path)
    p.types("t", big="decimal_2")
    saved = p.save_file("t", "out.xlsx")
    assert any("big is written as text" in n for n in saved["notes"])
    sheet = openpyxl.load_workbook(saved["path"]).worksheets[0]
    assert sheet["B2"].value == "1234567890123456.78"


def test_a_step_that_makes_text_or_a_copy_of_a_long_decimal_says_so(tmp_path):
    p, _ = long_numbers(tmp_path)
    p.types("t", big="decimal_2")
    p.steps(
        "t",
        [{"op": "derive", "name": "q", "formula": "big"}, {"op": "derive", "name": "r", "formula": "id * 2"}],
    )
    assert [s.get("rounded") for s in data.step_log(p.store, "t")] == [["q"], None]
    assert p.types("t")["big"] == "decimal_2"
    p.steps("t", [{"op": "replace", "column": "big", "type": "text", "values": {"0.5": "none"}}])
    assert data.step_log(p.store, "t")[0]["rounded"] == ["big"]
    assert p.types("t")["big"] == "text"
    assert p.frame("t", exact=True).schema["big"] == pl.String
