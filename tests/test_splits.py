"""Every row lands in exactly one place, and groups and time are respected."""

import numpy as np
import polars as pl
import pytest

from lowcodeml import PipelineError
from lowcodeml import data as tables
from lowcodeml import portable as core
from lowcodeml.portable import FOLD, ROW, fold_masks


def parts(project, split):
    folder = project.store.path / "splits" / split["id"]
    return pl.read_parquet(folder / "dev.parquet"), pl.read_parquet(folder / "test.parquet")


def test_every_row_is_used_exactly_once(project):
    split = project.split("people")
    dev, test = parts(project, split)
    whole = project.frame("people", scope="all")
    assert dev.height + test.height == whole.height
    assert dev[ROW].is_sorted() and test[ROW].is_sorted()
    assert pl.concat([dev.drop(FOLD), test]).sort(ROW).equals(whole)
    assert split["rows"] == {
        "dev": 320,
        "test": 80,
        "folds": dev[FOLD].value_counts().sort(FOLD)["count"].to_list(),
    }


def test_stratified_folds_keep_the_class_share(project):
    dev, test = parts(project, project.split("people"))
    share = project.frame("people", scope="all")["left"].mean()
    for part in [test, *dev.partition_by(FOLD)]:
        assert part["left"].mean() == pytest.approx(share, abs=0.02)


def test_same_settings_give_the_same_split_and_another_seed_does_not(project):
    first, again, other = (project.split("people", seed=s) for s in (1, 1, 2))
    assert first["id"] == again["id"]
    assert first["checksum"] != other["checksum"]


def test_groups_stay_together(project):
    project.roles("people", branch="group")
    split = project.split("people")
    assert split["settings"]["strategy"] == "group"
    dev, test = parts(project, split)
    assert dev.group_by("branch").agg(pl.col(FOLD).n_unique())[FOLD].max() == 1
    assert not set(dev["branch"]) & set(test["branch"])
    assert test.height == pytest.approx(80, abs=15)


def test_time_split_never_trains_on_the_future(project):
    project.roles("people", day="time")
    split = project.split("people")
    dev, test = parts(project, split)
    assert dev["day"].max() < test["day"].min()
    masks = fold_masks(dev[FOLD].to_numpy(), split["settings"])
    assert len(masks) == 5
    day = dev["day"].to_physical().to_numpy()
    assert all(day[train].max() < day[valid].min() for train, valid in masks)
    run = project.train("logistic")
    assert len(run["folds"]) == 5


def test_ignoring_a_group_is_warned_about(project):
    project.roles("people", branch="group")
    assert "ignores it" in project.split("people", "stratified")["warnings"][0]


def test_filtered_rows_are_not_split(project):
    project.steps("people", [{"op": "filter", "formula": "age > 0"}])
    split = project.split("people")
    kept = project.frame("people", scope="all").height
    assert split["rows"]["dev"] + split["rows"]["test"] == kept < 400


def test_missing_targets_are_counted(tmp_path, csv, project):
    frame = pl.read_csv(csv).with_columns(
        pl.when(pl.col("id") <= 10).then(None).otherwise("left").alias("left")
    )
    frame.write_csv(csv)
    project.add(csv, "gaps", like="people")
    split = project.split("gaps")
    dev, test = parts(project, split)
    assert split["excluded"] == 10
    assert dev.height + test.height == 390
    assert min(dev["id"].min(), test["id"].min()) > 10
    # Every row keeps its own values and gets the fold that was drawn for it.
    whole = pl.read_parquet(tables.view_path(project.store, "gaps")).filter(pl.col("left").is_not_null())
    drawn = core.assign_folds(whole, split["settings"], "left")
    whole = whole.with_columns(pl.Series(core.FOLD, drawn))
    assert dev.equals(whole.filter(pl.col(core.FOLD) != core.TEST))
    assert test.equals(whole.filter(pl.col(core.FOLD) == core.TEST).drop(core.FOLD))


def test_split_needs_a_usable_target(project):
    project.roles("people", income="target")
    with pytest.raises(PipelineError, match="At most 100 classes"):
        project.split("people")


def test_folds_are_balanced(project):
    dev, _ = parts(project, project.split("people", "random", folds=7))
    assert np.ptp(np.bincount(dev[FOLD].to_numpy())) <= 1


def test_group_and_time_together_are_warned_about(project):
    project.roles("people", branch="group", day="time")
    assert "'day'" in project.split("people")["warnings"][0]
    assert "'branch'" in project.split("people", "time")["warnings"][0]
