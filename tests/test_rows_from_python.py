"""Rows that a script hands over in place of a file (IM-11)."""

import datetime as dt

import polars as pl
import pytest

import lowcodeml as lc
from lowcodeml.portable import PipelineError

ORIGIN = "orders of June, from the shop database"


@pytest.fixture
def project(tmp_path):
    return lc.create(tmp_path / "p", task="classification")


def orders(rows: int) -> pl.DataFrame:
    at = pl.int_range(rows, eager=True)
    return pl.DataFrame(
        {
            "id": at,
            "amount": at / 7,
            "city": pl.Series(["Rome", "Oslo", None, "Bonn"]).gather(at % 4),
            "code": (at % 90).cast(pl.String).str.zfill(3),
            "day": pl.Series([dt.date(2024, 1, 1) + dt.timedelta(days=d) for d in range(300)]).gather(
                at % 300
            ),
            "paid": at % 3 == 0,
        }
    )


def test_a_million_rows_are_the_same_table_as_from_a_parquet_file(project, tmp_path):
    frame = orders(1_000_000)
    frame.write_parquet(tmp_path / "orders.parquet")
    file = project.add(tmp_path / "orders.parquet", "file")
    here = project.add(frame, "here", origin=ORIGIN)
    assert here["types"] == file["types"] and here["rows"] == 1_000_000
    assert project.frame("here").equals(project.frame("file"))
    assert here["source"]["name"] == ORIGIN
    assert ORIGIN in str(project.origin("here", "amount"))
    assert project.add(frame, "again", origin=ORIGIN)["id"] == here["id"]  # the same rows, the same version


@pytest.mark.parametrize("kind", ["lazy", "pandas", "arrow"])
def test_other_kinds_of_tables(project, kind):
    frame = orders(50)
    rows = {"lazy": frame.lazy, "pandas": frame.to_pandas, "arrow": frame.to_arrow}[kind]()
    project.add(rows, "t")
    project.add(frame, "plain")
    assert project.frame("t").equals(project.frame("plain"))


def test_a_named_index_of_pandas_is_a_column(project):
    project.add(orders(9).to_pandas().set_index("id"), "t")
    assert project.frame("t")["id"].to_list() == list(range(9))


@pytest.mark.parametrize(
    "origin", ["postgres://ann:pw123@host/shop", "ann:secret@host", "shop, password=abc", "x token: 12"]
)
def test_words_that_look_like_a_password_are_refused(project, origin):
    with pytest.raises(PipelineError, match="password") as error:
        project.add(orders(5), "t", origin=origin)
    assert "pw123" not in str(error.value)
    assert not project.store.manifest()["tables"]


def test_ordinary_words_are_not_refused(project):
    for at, origin in enumerate(
        ("mail of ann@shop.com at 10:30", "https://example.com/orders", "Shop: June")
    ):
        assert project.add(orders(5), f"t{at}", origin=origin)["source"]["name"] == origin


def test_what_makes_no_sense(project, tmp_path):
    with pytest.raises(PipelineError, match="Give these rows a name"):
        project.add(orders(5))
    with pytest.raises(PipelineError, match="not dict"):
        project.add({"a": 1}, "t")
    orders(5).write_csv(tmp_path / "t.csv")
    with pytest.raises(PipelineError, match="Leave out origin"):
        project.add(tmp_path / "t.csv", origin="x")
    with pytest.raises(PipelineError, match="no data rows"):
        project.add(orders(5).head(0), "t")


def test_next_month_is_compared_and_the_report_says_the_origin(project, tmp_path):
    project.add(orders(400), "orders", origin="May")
    project.roles("orders", paid="target", id="id")
    done = project.add(orders(500), "orders", origin="June")
    assert done["replaced"] == 400 and project.roles("orders")
    project.split("orders")
    run = project.train("logistic")
    project.summary(run, add=True)
    project.report(tmp_path / "report.html")
    assert "June" in (tmp_path / "report.html").read_text("utf-8")
