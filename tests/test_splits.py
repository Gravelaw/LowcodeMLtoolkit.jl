"""Every row lands in exactly one place, and groups and time are respected."""

import time

import numpy as np
import polars as pl
import pytest

import lowcodeml as lc
from lowcodeml import PipelineError, pack, store_files, training
from lowcodeml import data as tables
from lowcodeml import portable as core
from lowcodeml.portable import FOLD, ROW, fold_masks


def parts(project, split):
    folder = project.store.path / "splits" / split["id"]
    return store_files.read(folder / "dev"), store_files.read(folder / "test")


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
    whole = store_files.read(tables.view_path(project.store, "gaps")).filter(pl.col("left").is_not_null())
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


def _grouped(seed, groups=60, holders=12, size=None):
    """Customers with several rows each, of whom only some have the rare outcome, in some of their rows."""
    rng = np.random.default_rng(seed)
    sizes = size if size is not None else rng.integers(2, 12, groups)
    who = np.repeat(np.arange(groups), sizes)
    yes = (who < holders) & (rng.random(len(who)) < 0.5)
    yes[np.unique(who, return_index=True)[1][:holders]] = True
    return pl.DataFrame({"who": who, "y": np.where(yes, "yes", "no")}).sample(
        fraction=1, shuffle=True, seed=1
    )


def _settings(seed=1, folds=5, test_size=0.2, **more):
    return {"strategy": "group", "group": "who", "folds": folds, "test_size": test_size, "seed": seed, **more}


def test_every_part_of_a_group_split_gets_the_rare_outcome():
    for seed in range(50):
        df = _grouped(seed)
        parts_ = core.assign_folds(df, _settings(seed, balanced=core.PLACING), "y")
        seen = df.with_columns(part=pl.Series(parts_))
        assert seen.group_by("who").agg(pl.col("part").n_unique())["part"].max() == 1
        with_yes = seen.filter(pl.col("y") == "yes")["part"].unique().sort().to_list()
        assert with_yes == [-1, 0, 1, 2, 3, 4]
        assert abs((parts_ == core.TEST).mean() - 0.2) < 0.05
        assert np.ptp(np.bincount(parts_[parts_ >= 0])) < 0.05 * df.height


def test_balanced_groups_follow_the_seed():
    df = _grouped(3)
    drawn = [core.assign_folds(df, _settings(s, balanced=core.PLACING), "y") for s in (1, 1, 2, 3)]
    assert (drawn[0] == drawn[1]).all() and (drawn[0] != drawn[2]).any() and (drawn[2] != drawn[3]).any()


def test_a_split_from_before_groups_were_balanced_is_repeated():
    df = _grouped(5).sort("who", "y")
    drawn = core.assign_folds(df, _settings(7), "y")
    assert (
        core.folds_checksum(np.arange(df.height), drawn)
        == "123411fe5439808fc40b62cf4ba3f423d925f493ce2f266a034578ce711a56aa"
    )


def test_a_split_from_before_large_groups_were_as_likely_is_repeated():
    """The first way of balancing says True."""
    df = _grouped(5).sort("who", "y")
    drawn = core.assign_folds(df, _settings(7, balanced=True), "y")
    assert (
        core.folds_checksum(np.arange(df.height), drawn)
        == "148db8a4cce14b20af131743b8b33244c65e82fcc21656ef3e0aa8399d0127c2"
    )


def test_large_groups_are_as_likely_to_be_test_rows():
    """Else the test score would be that of large groups, such as patients who come often."""
    share = {1: [], 2: []}
    for seed in range(40):
        sizes = np.random.default_rng(seed).geometric(0.4, 1000)
        df = _grouped(seed, 1000, 300, sizes)
        for way in share:
            drawn = core.assign_folds(df, _settings(seed, balanced=way), "y")
            held = df.filter(pl.Series(drawn == core.TEST))["who"].unique().to_numpy()
            share[way].append((sizes[held] >= 5).sum() / (sizes >= 5).sum())
    assert abs(np.mean(share[2]) - 0.2) < 0.01 < 0.03 < np.mean(share[1]) - 0.2


@pytest.mark.parametrize("test_size", [0, 0.2])
def test_groups_of_any_size_fill_every_part(test_size):
    """One huge group, exactly as many groups as parts, and training rows that are split once more."""
    for sizes in ([500, 3, 2, 2, 2, 1], [5] * 6, [40, 30, 20, 10, 5, 5, 1, 1]):
        df = _grouped(1, len(sizes), 3, np.array(sizes))
        drawn = core.assign_folds(df, _settings(4, test_size=test_size, balanced=core.PLACING), "y")
        assert set(drawn.tolist()) == set(range(-1 if test_size else 0, 5))
        assert (drawn == core.TEST).mean() < 0.3


def test_many_small_groups_are_placed_fast_and_evenly():
    df = _grouped(2, 200_000, 4_000, np.full(200_000, 2))
    begin = time.perf_counter()
    drawn = core.assign_folds(df, _settings(balanced=core.PLACING), "y")
    assert time.perf_counter() - begin < 5
    counts = (
        df.with_columns(part=pl.Series(drawn)).filter(pl.col("y") == "yes")["part"].value_counts()["count"]
    )
    assert drawn.max() == 4 and counts.max() < 1.4 * counts.min()


def test_an_outcome_of_few_groups_is_kept_for_learning():
    df = _grouped(1).with_columns(y=pl.when(pl.col("who") == 3).then(pl.lit("odd")).otherwise("y"))
    for seed in range(20):
        drawn = core.assign_folds(df, _settings(seed, balanced=core.PLACING), "y")
        assert "odd" not in df.filter(pl.Series(drawn == core.TEST))["y"].to_list()


@pytest.fixture
def customers(tmp_path):
    def make(df, **roles):
        df.write_csv(tmp_path / "c.csv")
        p = lc.create(tmp_path / f"p{len(list(tmp_path.iterdir()))}", task="classification")
        p.add(tmp_path / "c.csv", "c")
        p.roles("c", y="target", **roles)
        return p

    return make


def test_the_split_keeps_the_outcomes_of_each_part(customers):
    df = _grouped(4)
    split = customers(df, who="group").split("c")
    assert split["settings"]["balanced"] == core.PLACING and not split["warnings"]
    table = np.array([split["outcome_rows"]["test"], *split["outcome_rows"]["folds"]])
    assert table.sum() == df.height and table[:, 1].sum() == (df["y"] == "yes").sum() and table.min() > 0


def test_an_older_split_is_repeated_in_its_own_way_and_says_so(customers):
    """The same settings give the same rows, whichever way was usual then: evenly by size, True, or today's."""
    p = customers(_grouped(4), who="group")
    drawn = {}
    for way in (False, True, None):
        split = p.split("c", balanced=way)
        drawn[way] = split["checksum"]
        assert any("the largest groups of 'who' too often" in w for w in split["warnings"]) is (way is True)
        again = p.split("c", **training.split_options(split))
        assert (again["id"], again["checksum"]) == (split["id"], split["checksum"])
    assert len(set(drawn.values())) == 3
    # A report pack from before large groups were as likely does not say how its groups were placed.
    pack._set_aside(p.store, {"table": "c", "settings": {"strategy": "group"}})
    assert training.get_split(p.store)["checksum"] == drawn[True]
    assert "balanced" not in training.split_options(customers(_grouped(4)).split("c"))


@pytest.mark.parametrize(
    ("groups", "folds", "share"), [(8, 5, 0.2), (30, 5, 0.2), (200, 2, 0.1), (200, 10, 0.4)]
)
def test_the_largest_group_is_a_test_group_as_often_as_the_share_says(groups, folds, share):
    held = []
    for seed in range(200):
        sizes = np.random.default_rng(seed).integers(5, 40, groups)
        df = _grouped(seed, groups, groups // 2, sizes)
        settings = _settings(seed, folds, share, balanced=core.PLACING)
        drawn = core.assign_folds(df, settings, "y")
        held.append((drawn[df["who"].to_numpy() == sizes.argmax()] == core.TEST).all())
    assert abs(np.mean(held) - share) < 0.09


def test_parts_without_an_outcome_are_named_or_refused(customers):
    df = _grouped(4, holders=2)
    said = customers(df, who="group").split("c")["warnings"]
    assert any("Use fewer folds" in w for w in said) and any("in the test rows" in w for w in said)
    late = pl.DataFrame(
        {"day": range(100), "x": [i % 7 for i in range(100)], "y": ["no"] * 90 + ["yes"] * 10}
    )
    with pytest.raises(PipelineError, match="hold no 'yes'"):
        customers(late, day="time").split("c")
