"""Scores by group with their ranges, worst rows with their other columns, and weak spots."""

import numpy as np
import polars as pl
import pytest

import lowcodeml as lc
from lowcodeml import portable as core
from lowcodeml import store_files, training


def test_each_group_has_the_range_of_its_own_rows(split, monkeypatch):
    run = split.train("logistic")
    found = split.slices(run, "city")
    oof = split.out_of_fold(run).sort("__row")
    dev = store_files.read(split.store.path / "splits" / run["split"] / "dev").sort("__row")
    one = found["groups"][0]
    rows = oof.filter(dev["city"] == one["value"])

    def score(use):
        a, p = rows["actual"].to_numpy()[use], rows["predicted"].to_numpy()[use]
        return [core.score_metrics(a, p, "classification", only="log_loss")["log_loss"]]

    block = np.random.default_rng(0).permutation(rows.height) % core.BLOCKS
    by_hand = core.leave_out(score, block)[0]
    assert one["range"]["score"] == pytest.approx(one["log_loss"]) == pytest.approx(by_hand["score"])
    assert one["range"]["low"] < one["log_loss"] < one["range"]["high"]
    assert one["range"]["high"] - one["range"]["low"] == pytest.approx(
        by_hand["high"] - by_hand["low"], rel=0.5
    )
    whole = found["all"]
    assert whole["high"] - whole["low"] < one["range"]["high"] - one["range"]["low"]
    with monkeypatch.context() as other:
        other.setattr(training, "RANGED", 150)
        assert "hardly plays a role" in split.slices(run, "city")["all"]["note"]
    monkeypatch.setattr(core, "LEAST_ROWS", 200)
    small = split.slices(run, "city")["groups"][-1]["range"]
    assert small["low"] is None and "needs 200 rows" in small["note"]


def test_the_worst_rows_come_with_their_other_columns(split):
    run = split.train("logistic")
    worst = split.largest_errors(run, 5)
    table = split.frame("people")
    for one in worst:
        assert one["id"] == one["row"]  # the first data row is 1
        row = table.filter(pl.col("id") == one["id"]).row(0, named=True)
        assert one["values"] == {c: row[c] for c in one["values"]}
    ranked = [p["feature"] for p in run["explanation"]["permutation"]]
    assert list(worst[0]["values"]) == ranked and set(ranked) == set(run["spec"]["features"])


def test_groups_leave_together(tmp_path):
    """Rows of one client say the same, so ranges come from whole clients."""
    rng = np.random.default_rng(0)
    client = np.repeat(np.arange(60), 10)
    y = client % 7 + rng.normal(size=600)
    pl.DataFrame({"client": client, "x": rng.normal(size=600), "half": client % 2, "y": y}).write_csv(
        tmp_path / "t.csv"
    )
    p = lc.create(tmp_path / "p", task="regression")
    p.add(tmp_path / "t.csv")
    p.roles("t", y="target", client="group")
    p.split("t", "group", folds=3)
    run = p.train("ridge", features=["x"])
    together = p.slices(run, "half")["all"]
    truth = p.out_of_fold(run).select((pl.col("actual") - pl.col("predicted")) ** 2).to_series().to_numpy()
    alone = 2 * 1.96 * truth.std() / np.sqrt(len(truth)) / (2 * np.sqrt(truth.mean()))
    assert together["high"] - together["low"] > 1.5 * alone
