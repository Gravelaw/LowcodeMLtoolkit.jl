"""Lists and fields inside fields at import, one row per entry, and a table turned on its side."""

import datetime as dt
import json

import polars as pl
import pytest
from test_gate import T, ask, new_home, server

import lowcodeml as lc
from lowcodeml import reshape
from lowcodeml.cli import main
from lowcodeml.portable import PipelineError

NESTED = pl.DataFrame(
    {
        "code": ["K1", "K2", "K3", "K4", "K5"],
        "tags": [["a", "b"], [], None, ["d, e", 'f"g'], [None, "a"]],
        "address": [{"city": "Oslo", "geo": {"lat": 1.5, "deep": {"x": {"y": 1}}}}] * 4 + [None],
        "orders": [
            [{"item": "pen", "n": 2}, {"item": "ink", "n": 1}],
            [],
            [{"item": "cap", "n": None}],
            None,
            [{"item": "pen", "n": 5}],
        ],
    }
)


@pytest.fixture
def p(tmp_path):
    p = lc.create(tmp_path / "project", task="analysis")
    NESTED.write_parquet(tmp_path / "nested.parquet")
    p.add(tmp_path / "nested.parquet")
    return p


def rows(p, table, *columns):
    return p.frame(table).select(columns).rows()


def test_nested_parquet_becomes_columns_and_text(p, tmp_path):
    table = p.frame("nested")
    assert table.columns[1:] == [
        "code",
        "tags",
        "address.city",
        "address.geo.lat",
        "address.geo.deep.x",  # three levels, what lies deeper stays together
        "orders",
    ]
    assert table["tags"].to_list() == ['["a","b"]', None, None, '["d, e","f\\"g"]', '[null,"a"]']
    assert table["address.city"].to_list() == ["Oslo"] * 4 + [None]
    assert json.loads(table["address.geo.deep.x"][0]) == {"y": 1}
    notes = " ".join(p.add(tmp_path / "nested.parquet", "again")["notes"])
    assert "The fields inside 'address' are columns now" in notes and "tags, orders: lists" in notes
    p.add(NESTED, "rows")
    assert p.frame("rows").equals(table)


@pytest.mark.parametrize("form", ["parquet", "duckdb"])
def test_such_a_table_stays_readable_and_new_files_fit(tmp_path, form):
    p = lc.create(tmp_path / "project", task="regression")
    big = pl.DataFrame(
        {
            "at": [{"age": 20 + i % 40, "town": ["Oslo", "Rome"][i % 2]} for i in range(200)],
            "pay": [100.0 + 3 * (i % 40) + 20 * (i % 2) for i in range(200)],
        }
    )
    big.write_parquet(tmp_path / "big.parquet")
    p.storage(form)
    p.add(tmp_path / "big.parquet")
    p.roles("big", pay="target")
    p.split("big")
    run = p.train("ridge")
    big.drop("pay").write_parquet(tmp_path / "new.parquet")
    p.predict(run, tmp_path / "new.parquet", tmp_path / "out.csv")
    made = pl.read_csv(tmp_path / "out.csv")[:, -1].to_list()
    assert made == pytest.approx(big["pay"].to_list(), abs=8)


def test_names_that_meet_and_bytes(tmp_path):
    p = lc.create(tmp_path / "project", task="analysis")
    pl.DataFrame({"a": [{"b": 1}], "a.b": [2]}).write_parquet(tmp_path / "x.parquet")
    p.add(tmp_path / "x.parquet")
    assert p.frame("x").columns[1:] == ["a.b_2", "a.b"]
    pl.DataFrame({"a": [[b"x"]]}).write_parquet(tmp_path / "y.parquet")
    with pytest.raises(PipelineError, match="raw bytes"):
        p.add(tmp_path / "y.parquet")


def test_each_entry_gets_a_row_and_an_empty_list_keeps_its_row(p):
    assert p.reshape("nested", way="entries")["lists"] == ["tags", "orders"]
    seen = p.reshape("nested", way="entries", names="tags", counter="place")
    assert seen["rows"] == 8 and seen["roles"] == {"source_row": "group"}
    p.reshape("nested", save="tags", way="entries", names="tags", counter="place")
    assert rows(p, "tags", "code", "place", "tags") == [
        ("K1", 1, "a"),
        ("K1", 2, "b"),
        ("K2", 1, None),
        ("K3", 1, None),
        ("K4", 1, "d, e"),
        ("K4", 2, 'f"g'),
        ("K5", 1, None),
        ("K5", 2, "a"),
    ]
    p.reshape("nested", save="full", way="entries", names="tags", drop_blank=True)
    assert p.frame("full")["tags"].to_list() == ["a", "b", "d, e", 'f"g', "a"]
    p.roles("nested", code="id")
    assert p.reshape("nested", way="entries", names="tags")["roles"] == {"code": "group"}


def test_fields_inside_entries_become_columns(p):
    p.reshape("nested", save="orders", way="entries", names="orders")
    assert rows(p, "orders", "code", "orders.item", "orders.n") == [
        ("K1", "pen", 2),
        ("K1", "ink", 1),
        ("K2", None, None),
        ("K3", "cap", None),
        ("K4", None, None),
        ("K5", "pen", 5),
    ]


def test_text_that_is_no_list_stays_and_is_counted(tmp_path):
    p = lc.create(tmp_path / "project", task="analysis")
    odd = ['["a", 1, {"b": [2]}]', "plain", "[broken", ' [ "c" ] ', "", "[[1, 2], 3]"]
    p.add(pl.DataFrame({"code": range(6), "x": odd}), "odd")
    seen = p.reshape("odd", save="out", way="entries", names="x")
    found = p.frame("out")["x"].to_list()
    assert found[:6] == ["a", "1", '{"b":[2]}', "plain", "[broken", "c"] and found[-2:] == ["[1,2]", "3"]
    seen = p.reshape("odd", way="entries", names="x")
    assert any("2 rows without a list in x" in w for w in seen["warnings"])
    with pytest.raises(PipelineError, match="holds no lists"):
        p.reshape("odd", way="entries", names="code")


def test_a_list_as_columns_is_a_fix_that_new_rows_get(p):
    seen = p.split_column("nested", "tags")  # found by itself
    assert [s["formula"] for s in seen["steps"]] == ["entry(tags, 1)", "entry(tags, 2)"]
    assert seen["more"] == 0 and seen["fewer"] == 0
    p.steps("nested", seen["steps"])
    assert rows(p, "nested", "tags 1", "tags 2") == [
        ("a", "b"),
        (None, None),
        (None, None),
        ("d, e", 'f"g'),
        (None, "a"),
    ]


def test_swapping_twice_gives_the_same_cells(tmp_path):
    p = lc.create(tmp_path / "project", task="analysis")
    first = pl.DataFrame(
        {
            "code": ["K 1", "it's", '"q"'],
            "low": [1.5, None, 3.25],
            "count": [1, 2, 9007199254740991],
            "last": [None, None, 7],
        }
    )
    p.add(first, "first")
    assert p.reshape("first", way="swap")["naming"] == ["code", "count"]
    p.reshape("first", save="second", way="swap", names="code")
    assert p.frame("second").columns[1:] == ["code", "K 1", "it's", '"q"']
    assert p.frame("second")["code"].to_list() == ["low", "count", "last"]
    p.reshape("second", save="third", way="swap", names="code")
    third = p.frame("third").drop("__row")
    assert third.equals(first.with_columns(pl.col("count", "last").cast(pl.Float64)))


def test_text_and_numbers_are_a_question(tmp_path):
    p = lc.create(tmp_path / "project", task="analysis")
    first = pl.DataFrame({"code": ["a", "b"], "town": ["Oslo", None], "age": [30, 41]}).with_columns(
        day=pl.lit(dt.date(2024, 5, 1))
    )
    p.add(first, "first")
    asked = p.reshape("first", way="swap", names="code")
    assert not asked["ready"] and asked["mixed"] == {"text": ["town"], "numbers": ["age"], "dates": ["day"]}
    with pytest.raises(PipelineError, match="Make all of them text"):
        p.reshape("first", save="second", way="swap", names="code")
    p.reshape("first", save="second", way="swap", names="code", as_text=True)
    p.reshape("second", save="third", way="swap", names="code")
    assert p.frame("third").drop("__row").equals(first)
    only = p.reshape("first", way="swap", names="code", values=["age"])
    assert only["ready"] and only["rows"] == 1
    long = pl.DataFrame({"code": ["a", "b"], "n": [2**60, 1], "x": [0.5, 1.5]})
    p.add(long, "long")
    assert p.reshape("long", way="swap", names="code")["mixed"] == {"long numbers": ["n"]}


def test_a_swap_that_would_be_wrong_is_refused(tmp_path):
    p = lc.create(tmp_path / "project", task="classification")
    table = pl.DataFrame(
        {
            "code": [f"c{i}" for i in range(100)],
            "same": ["x", "X"] * 50,
            "gap": [None, *map(str, range(99))],
            "left": ["yes", "no"] * 50,
        }
    )
    p.add(table, "t")
    for names, words in (("same", "more than once"), ("gap", "is blank in 1 rows"), ("nope", "No column")):
        with pytest.raises(PipelineError, match=words):
            p.reshape("t", way="swap", names=names)
    p.add(pl.DataFrame({"n": range(1001)}), "many")
    with pytest.raises(PipelineError, match="At most 1,000"):
        p.reshape("many", way="swap", names="n")
    p.add(pl.DataFrame({"code": ["a", "b"], "none": [1, 2]}), "bare")
    with pytest.raises(PipelineError, match="'none' as a value means a blank"):
        p.reshape("bare", way="swap", names="code")
    p.roles("t", left="target")
    p.split("t")
    with pytest.raises(PipelineError, match="Test rows of t are set aside"):
        p.reshape("t", way="swap", names="code")


def test_an_updated_table_is_made_again_in_the_same_way(p, tmp_path):
    p.reshape("nested", save="tags", way="entries", names="tags")
    NESTED.head(1).write_parquet(tmp_path / "nested.parquet")
    p.add(tmp_path / "nested.parquet", "nested")
    p.rename("nested", {"tags": "labels"})
    recipe = {k: v for k, v in reshape.saved(p.store, "tags").items() if k != "table"}
    p.reshape("nested", save="tags", **recipe)
    assert recipe["names"] == "labels"
    assert len(p.frame("tags")) == 2


@pytest.mark.anyio
async def test_an_assistant_does_not_turn_people_into_columns(tmp_path):
    new_home(tmp_path)
    shape = {"table": "staff", "way": "swap", "names": "patient"}
    [(_, error, text)] = await ask(
        server(tmp_path), [("try_reshape", {"project": T["project"], "shape": shape})]
    )
    assert error and "Only a person can do this" in text


def test_the_command_line(p, capsys, monkeypatch):
    monkeypatch.chdir(p.store.path)
    assert main(["reshape", "nested", "--entries", "tags", "--counter", "place"]) == 0
    assert "Each entry of tags gets a row" in capsys.readouterr().out
    assert main(["reshape", "nested", "--swap", "code"]) == 0
    assert "Make all of them text" in capsys.readouterr().out
    assert main(["reshape", "nested", "--swap", "code", "--as-text", "--save", "side"]) == 0
    assert p.frame("side").columns[1:] == ["code", "K1", "K2", "K3", "K4", "K5"]
    assert main(["reshape", "nested", "--swap", "code", "--entries", "tags"]) == 2
