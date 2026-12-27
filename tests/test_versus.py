"""Two tables beside each other: what is called changed, and which rows are new, gone or changed (EX-11)."""

import numpy as np
import polars as pl
import pytest

import lowcodeml as lc
from lowcodeml.data import preview
from lowcodeml.portable import PipelineError


def _add(p, folder, name, df):
    path = folder / f"{name}.parquet"
    df.write_parquet(path)
    p.add(path, name)


def _mixed(rng, n, people=None):
    """Thirty columns of every kind. With `people`, everybody has much the same in all rows."""
    who = np.arange(n) if people is None else np.sort(rng.integers(0, people, n))
    out = {"patient_id": who}
    for k in range(12):
        out[f"num{k}"] = rng.normal(size=who.max() + 1)[who] + (0.3 if people else 0) * rng.normal(size=n)
    for k in range(6):
        out[f"skew{k}"] = np.exp(2 * rng.normal(size=who.max() + 1)[who])
    for k in range(12):
        share = rng.dirichlet(np.full(2 + 3 * k, 0.7))
        out[f"lab{k}"] = [f"v{v}" for v in rng.choice(len(share), who.max() + 1, p=share)[who]]
    df = pl.DataFrame(out)
    return df.with_columns(
        pl.when(pl.Series(rng.random(n) < 0.2)).then(None).otherwise(pl.col(f"num{k}")).alias(f"num{k}")
        for k in range(3)
    )


@pytest.mark.parametrize(("rows", "people", "tries"), [(200, None, 8), (200_000, None, 1), (3000, 300, 6)])
def test_two_halves_of_one_table_are_the_same(tmp_path, rows, people, tries):
    p, changed, seen = lc.create(tmp_path / "p", task="analysis"), 0, 0
    for k in range(tries):
        rng = np.random.default_rng(k)
        df = _mixed(rng, rows, people)
        half = pl.Series(rng.permutation(df["patient_id"].max() + 1) % 2 == 0)[df["patient_id"]]
        _add(p, tmp_path, f"a{k}", df.filter(half))
        _add(p, tmp_path, f"b{k}", df.filter(~half))
        seen_now = p.compare_tables(f"a{k}", f"b{k}")
        changed += len(seen_now["changed"])
        seen += sum(c["status"] in ("changed", "same") for c in seen_now["columns"])
        assert seen_now["rows"] is None
    assert seen >= 30 * tries
    assert changed <= 0.05 * seen


@pytest.fixture
def months(tmp_path):
    rng, n = np.random.default_rng(3), 1000
    may = pl.DataFrame(
        {
            "order_id": np.arange(n),
            "price": rng.gamma(3, 10, n).round(2),
            "status": rng.choice(["open", "paid"], n),
            "region": rng.choice(["N", "S"], n),
            "old_code": rng.integers(0, 5, n),
        }
    )
    june = (
        may.drop("old_code")
        .filter(pl.col("order_id") >= 30)
        .with_columns(
            price=pl.when(pl.col("order_id") < 70).then(pl.col("price") + 1).otherwise("price"),
            status=pl.when(pl.col("order_id").is_between(60, 77)).then(pl.lit("sent")).otherwise("status"),
        )
    )
    more = june.head(400).with_columns(
        order_id=pl.col("order_id") + 5000, region=pl.lit("W"), price=pl.col("price") * 3
    )
    p = lc.create(tmp_path / "p", task="analysis")
    _add(p, tmp_path, "may", may)
    _add(p, tmp_path, "june", pl.concat([june, more]))
    return p


def test_changed_columns_and_rows(months):
    seen = months.compare_tables("june", "may")
    status = {c["column"]: c for c in seen["columns"]}
    assert status["old_code"]["status"] == "gone"
    assert status["region"]["status"] == status["price"]["status"] == "changed"
    assert "New: W." in status["region"]["text"]
    rows = seen["rows"]
    assert rows["by"] == ["order_id"]
    assert (rows["new"], rows["gone"], rows["changed"], rows["same"]) == (400, 30, 48, 922)
    assert rows["columns"] == [{"column": "price", "rows": 40}, {"column": "status", "rows": 18}]
    cells = rows["examples"]["changed"][0]
    assert cells["row"] == {"order_id": 30}
    assert [c["column"] for c in cells["cells"]] == ["price"]


def test_the_rows_can_be_kept(months):
    assert months.keep_differences("june", "may", "changed", "moved")["rows"] == 48
    moved = preview(months.store, "moved")
    assert {"price before", "status before"} <= {*moved["columns"]}
    assert "region before" not in moved["columns"]
    assert months.keep_differences("june", "may", "gone", "left")["rows"] == 30
    assert months.keep_differences("june", "may", "new", "fresh")["rows"] == 400
    with pytest.raises(PipelineError, match="already"):
        months.keep_differences("june", "may", "new", "fresh")


def test_an_id_with_a_visit_names_the_rows(tmp_path):
    p = lc.create(tmp_path / "p", task="analysis")
    df = pl.DataFrame({"patient_id": np.repeat(np.arange(50), 4), "visit": np.tile([1, 2, 3, 4], 50)})
    df = df.with_columns(score=pl.Series(np.random.default_rng(0).normal(size=200)))
    _add(p, tmp_path, "a", df)
    _add(p, tmp_path, "b", df.with_columns(score=pl.when(pl.col("visit") == 2).then(0.0).otherwise("score")))
    seen = p.compare_tables("a", "b")
    assert seen["rows"]["by"] == ["patient_id", "visit"]
    assert seen["rows"]["changed"] == 50
    with pytest.raises(PipelineError, match="several rows"):
        p.compare_tables("a", "b", by=["patient_id"])


def test_locked_test_rows_stay_out(months):
    months.store.update(lambda m: m.update(task="classification"))
    months.roles("june", status="target")
    test = months.split("june")["rows"]["test"]
    seen = months.compare_tables("june", "may")
    rows = seen["rows"]
    # 1,370 orders of june, of which some are locked. Those are no "gone" rows of may either.
    assert rows["gone"] == 30
    assert rows["new"] + rows["changed"] + rows["same"] == 1370 - test
    back = months.compare_tables("may", "june")["rows"]
    assert back["new"] == 30
    months.keep_differences("may", "june", "new", "left")
    assert preview(months.store, "left")["total"] == 30
