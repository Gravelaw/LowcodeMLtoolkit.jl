"""Rows a test needs, differences small enough to ignore, chances, shuffled averages and A/B tests.

The figures come from R (`power.t.test`, `power.prop.test`), SciPy and the exact formula for two shares of Evan Miller.
"""

import json

import numpy as np
import polars as pl
import pytest
import scipy.stats as sps
from scipy.special import betaln

import lowcodeml as lc
from lowcodeml import PipelineError, cli, counted, decide


def made(tmp_path, frame: pl.DataFrame, name: str = "rows"):
    p = lc.create(tmp_path / f"p_{name}", task="analysis")
    frame.write_parquet(tmp_path / f"{name}.parquet")
    p.add(tmp_path / f"{name}.parquet", name)
    return p


@pytest.fixture
def two(tmp_path):
    rng = np.random.default_rng(8)
    a, b = rng.normal(50, 10, 60), rng.normal(51, 14, 45)
    frame = pl.DataFrame({"arm": ["a"] * 60 + ["b"] * 45, "value": np.r_[a, b]})
    return made(tmp_path, frame), a, b


def ran(code: str, folder, monkeypatch, capsys) -> str:
    monkeypatch.chdir(folder)
    capsys.readouterr()
    exec(compile(code, "answer", "exec"), {})
    return capsys.readouterr().out


# ---- rows


def test_rows_agree_with_r():
    plan = lc.Project.plan_rows
    assert plan("average", smallest=1, spread=1)["rows"] == 17  # 16.71477
    assert plan("share", base=0.5, smallest=0.25, power=0.9)["rows"] == 77  # 76.65294
    assert plan("share", base=0.1, smallest=0.02)["rows"] == 3841
    assert decide.average_power(20, 1, 0.05) == pytest.approx(0.8689528, abs=1e-6)


@pytest.mark.parametrize(
    "asked",
    [{"kind": "average", "spread": 12.0}, {"kind": "share", "base": 0.3}, {"kind": "time", "base": 0.4}],
)
def test_what_the_rows_show_is_the_plan_turned_round(asked):
    shown = lc.Project.plan_rows(rows=400, **asked)
    again = lc.Project.plan_rows(smallest=shown["smallest"], **asked)
    assert abs(again["rows"] - 400) <= 1
    assert shown["curve"][-1]["chance"] > 0.8 > shown["curve"][0]["chance"]


@pytest.mark.parametrize(
    "asked",
    [
        {"kind": "average", "smallest": 1.0},
        {"kind": "average", "spread": 1.0},
        {"kind": "average", "spread": 1.0, "smallest": 1.0, "rows": 20},
        {"kind": "average", "spread": 1.0, "smallest": 0.0},
        {"kind": "share", "base": 0.9, "smallest": 0.2},
        {"kind": "share", "base": 10, "smallest": 0.2},
    ],
)
def test_a_plan_that_makes_no_sense_is_refused(asked):
    with pytest.raises(PipelineError):
        lc.Project.plan_rows(**asked)


def test_the_planned_rows_find_it_as_often_as_said():
    rows = lc.Project.plan_rows("average", smallest=5, spread=10)["rows"]
    rng = np.random.default_rng(1)
    a, b = rng.normal(0, 10, (4000, rows)), rng.normal(5, 10, (4000, rows))
    assert (sps.ttest_ind(a, b, axis=1).pvalue < 0.05).mean() == pytest.approx(0.8, abs=0.02)


# ---- small enough to ignore


def test_small_enough_is_two_one_sided_tests(two, tmp_path, monkeypatch, capsys):
    p, a, b = two
    found = p.compare_groups("rows", "value", "arm", equal_within=6)
    above = sps.ttest_ind(a + 6, b, equal_var=False, alternative="greater").pvalue
    below = sps.ttest_ind(a - 6, b, equal_var=False, alternative="less").pvalue
    assert found["p"] == pytest.approx(max(above, below), abs=1e-9)
    usual = sps.ttest_ind(a, b, equal_var=False).confidence_interval(0.90)
    assert found["interval"] == pytest.approx([usual.low, usual.high])
    assert found["small_enough"] == (found["p"] < 0.05) == (usual.low > -6 and usual.high < 6)
    assert "90% range" in found["sentence"]
    assert f"{found['p']:.6f}"[:7] in ran(found["code"], tmp_path, monkeypatch, capsys)


def test_not_different_is_never_called_equal(two):
    p, *_ = two
    usual = p.compare_groups("rows", "value", "arm")
    assert usual["p"] > 0.05 and "equal" not in usual["sentence"] and "small enough" not in usual["sentence"]
    strict = p.compare_groups("rows", "value", "arm", equal_within=0.5)
    assert not strict["small_enough"] and strict["sentence"].startswith("It is not shown")


@pytest.mark.parametrize("limits", [0, -3, [2, 5], [1, 2, 3], float("nan")])
def test_limits_have_to_lie_around_nothing(two, limits):
    with pytest.raises(PipelineError):
        two[0].compare_groups("rows", "value", "arm", equal_within=limits)


def test_a_difference_at_the_limit_passes_in_five_percent():
    rng = np.random.default_rng(5)
    a, b = rng.normal(5, 10, (20_000, 100)), rng.normal(0, 10, (20_000, 100))
    gaps, errors = a.mean(1) - b.mean(1), ((a.var(1, ddof=1) + b.var(1, ddof=1)) / 100) ** 0.5
    found = [decide.close_enough(g, e, 198, -5, 5, 0.05)["p"] for g, e in zip(gaps, errors, strict=True)]
    assert 0.04 <= np.mean(np.array(found) < 0.05) <= 0.06


# ---- chances


def miller(a1, b1, a2, b2):
    """The chance that the second share is larger, for Beta(a1, b1) and Beta(a2, b2)."""
    i = np.arange(a2)
    return np.exp(betaln(a1 + i, b1 + b2) - np.log(b2 + i) - betaln(1 + i, b2) - betaln(a1, b1)).sum()


def test_the_chance_of_two_shares_is_exact():
    found = decide.larger(decide.share_after(60, 500), decide.share_after(40, 480), 0.95)
    assert found["chance"] == pytest.approx(miller(41, 441, 61, 441), abs=1e-4)
    assert found["chance"] == pytest.approx(0.9706244, abs=1e-4)


def test_how_sure_has_no_p_value(two):
    p, a, b = two
    found = p.compare_groups("rows", "value", "arm", chances=True)
    rng = np.random.default_rng(0)
    draw = [v.mean() + v.std(ddof=1) / len(v) ** 0.5 * rng.standard_t(len(v) - 1, 1_000_000) for v in (a, b)]
    assert found["chance"] == pytest.approx((draw[0] > draw[1]).mean(), abs=0.002)
    assert found["p"] is None and found["assumptions"]
    assert "p " not in found["sentence"].replace("p.", "") and "proves" not in found["sentence"]


def test_only_one_answer_at_a_time(two):
    with pytest.raises(PipelineError):
        two[0].compare_groups("rows", "value", "arm", equal_within=2, chances=True)


# ---- shuffled averages


def test_shuffled_averages_agree_with_scipy(tmp_path):
    a, b = np.array([12.1, 9.8, 14.0, 11.2, 13.3]), np.array([8.9, 10.1, 9.0, 11.0, 7.7, 9.5])
    p = made(tmp_path, pl.DataFrame({"g": ["a"] * 5 + ["b"] * 6, "v": np.r_[a, b]}))
    found = p.compare_groups("rows", "v", "g", permutation=True)

    def size(x, y, axis):
        return np.abs(sps.ttest_ind(x, y, equal_var=False, axis=axis).statistic)

    exact = sps.permutation_test((a, b), size, alternative="greater", n_resamples=np.inf, vectorized=True)
    assert found["p"] == pytest.approx(exact.pvalue, abs=1e-9)  # 462 orders, all of them


def test_shuffling_gives_few_false_alarms():
    rng = np.random.default_rng(2)
    hits = [
        decide.shuffled_pair(rng.exponential(1, 6), rng.exponential(1, 6), 0.05)["p"] < 0.05
        for _ in range(400)
    ]
    assert np.mean(hits) <= 0.075  # an exact test can stay below 5%, never far above


# ---- A/B tests


def shop(tmp_path, old=(100, 1000), new=(160, 1000)):
    rows = [("old", i < old[0]) for i in range(old[1])] + [("new", i < new[0]) for i in range(new[1])]
    spent = np.random.default_rng(1).normal(50, 10, len(rows))
    frame = pl.DataFrame(rows, schema=["version", "bought"], orient="row").with_columns(
        spent=pl.Series(spent)
    )
    return made(tmp_path, frame, "visits")


def test_two_versions_as_a_share(tmp_path, monkeypatch, capsys):
    p = shop(tmp_path)
    found = p.compare_ab("visits", "version", "bought", planned=1000, smallest_effect=0.02)
    assert found["estimate"] == pytest.approx(0.06)
    expected = sps.chi2_contingency([[100, 900], [160, 840]], correction=False).pvalue
    assert found["p"] == pytest.approx(expected)
    assert not found["early"] and found["visitors"]["fair"] and found["verdict"]
    assert "with 'new' and 10.0% with 'old'" in found["sentence"]
    assert str(expected)[:6] in ran(found["code"], tmp_path, monkeypatch, capsys)


def test_too_early_gives_no_verdict(tmp_path):
    found = shop(tmp_path).compare_ab("visits", "version", "bought", planned=1500, smallest_effect=0.02)
    assert found["early"] and found["p"] is None and found["verdict"] is None
    assert found["sentence"].startswith("Too early to decide: 2,000 of the planned 3,000")


def test_no_chance_is_told_too_early_either(tmp_path):
    found = shop(tmp_path).compare_ab("visits", "version", "bought", planned=1500, chances=True)
    assert found["chance"] is None and "chance that" not in found["sentence"]


def test_visitors_not_shared_out_as_planned_come_first(tmp_path):
    found = shop(tmp_path, new=(200, 1250)).compare_ab(
        "visits", "version", "bought", planned=1000, smallest_effect=0.01
    )
    assert found["visitors"]["p"] == pytest.approx(sps.chisquare([1000, 1250]).pvalue)
    assert not found["visitors"]["fair"] and found["verdict"] is None
    assert found["sentence"].startswith("First find out why")
    assert next(c for c in found["checks"] if c["check"] == "visitors as planned")["ok"] is False


def test_the_planned_share_may_be_uneven(tmp_path):
    p = shop(tmp_path, old=(30, 250), new=(100, 750))
    assert not p.compare_ab("visits", "version", "bought")["visitors"]["fair"]
    assert p.compare_ab("visits", "version", "bought", control_share=0.25)["visitors"]["fair"]


def test_two_versions_as_an_average_and_the_log(tmp_path):
    p = shop(tmp_path)
    found = p.compare_ab("visits", "version", "spent", planned=900)
    v = pl.read_parquet(tmp_path / "visits.parquet")
    by = [v.filter(pl.col("version") == g)["spent"].to_numpy() for g in ("new", "old")]
    assert found["p"] == pytest.approx(sps.ttest_ind(*by, equal_var=False).pvalue)
    (kept,) = p.test_log()
    assert kept["asked"]["test"] == "compare_ab" and kept["variables"]["control"] == "old"
    assert p.test_again(kept["number"])["earlier"]["same"]
    p.compare_ab("visits", "version", "spent", planned=5000)
    p.compare_ab("visits", "version", "spent", chances=True)
    notes = [one["note"] for one in p.test_log()][-2:]
    assert "before the planned number" in notes[0] and "in chances" in notes[1]


def test_the_old_version_has_to_be_named(tmp_path):
    frame = pl.DataFrame({"version": ["red", "blue"] * 50, "bought": [True, False, False, False] * 25})
    p = made(tmp_path, frame, "visits")
    with pytest.raises(PipelineError, match="which version was there before"):
        p.compare_ab("visits", "version", "bought")
    assert p.compare_ab("visits", "version", "bought", control="red")["groups"][0]["group"] == "red"


def test_false_alarms_of_two_versions(tmp_path):
    """One look at the planned number, and nothing between the versions: 4 to 6% of 2,000."""
    rng = np.random.default_rng(12)
    x, y = rng.binomial(800, 0.2, (2, 2000))
    p = [sps.chi2_contingency([[i, 800 - i], [j, 800 - j]], correction=False).pvalue for i, j in zip(x, y, strict=True)]  # fmt: skip
    assert 0.04 <= np.mean(np.array(p) < 0.05) <= 0.06


# ---- on the command line


def test_on_the_command_line(tmp_path, capsys):
    p = shop(tmp_path)
    root = ["--project", str(p.store.path)]

    def say(*words):
        capsys.readouterr()
        assert cli.main([*words, *root]) == 0
        return capsys.readouterr().out

    assert "3,841 rows per group" in say("test", "plan", "share", "--base", "0.1", "--smallest", "0.02")
    out = say("test", "ab", "visits", "version", "bought", "--planned", "1000")
    assert "with 'new' and 10.0% with 'old'" in out
    assert "90% range" in say("test", "groups", "visits", "spent", "version", "--equal-within=-2,5")
    assert "The chance that" in say("test", "groups", "visits", "spent", "version", "--chances")
    found = json.loads(say("test", "groups", "visits", "spent", "version", "--equal-within", "5", "--json"))
    assert found["limits"] == [-5, 5]


# ---- groups without spread, and a few people with many rows


def test_no_spread_is_no_proof_that_a_difference_is_small(tmp_path):
    p = made(tmp_path, pl.DataFrame({"g": ["a"] * 5 + ["b"] * 5, "v": [1.0] * 10}))
    with pytest.raises(PipelineError, match="no spread"):
        p.compare_groups("rows", "v", "g", equal_within=1)


def test_an_assistant_gets_no_share_that_three_people_with_many_rows_make_up(tmp_path, monkeypatch):
    rows = [(i, "old" if i % 2 else "new", "no") for i in range(200)]
    rows += [(1000 + i % 3, "new", "yes") for i in range(30)]
    rows += [(2000 + i, "old", "yes") for i in range(30)] + [(3000, "third", "yes")]
    p = made(tmp_path, pl.DataFrame(rows, schema=["person", "version", "bought"], orient="row"))
    p.roles("rows", person="group")
    ask = lambda: p.compare_ab("rows", "version", "bought", control="old", versions=["old", "new"])  # noqa: E731
    assert ask()["estimate"] == pytest.approx(0)
    monkeypatch.setattr(counted, "least", lambda store: 5)
    with pytest.raises(PipelineError) as error:
        ask()
    assert error.value.code == "not_sent"


def test_a_smallest_difference_is_above_zero(tmp_path):
    for one in (0, -0.02):
        with pytest.raises(PipelineError, match="above 0"):
            shop(tmp_path / str(one)).compare_ab(
                "visits", "version", "bought", planned=1000, smallest_effect=one
            )


def test_limits_in_words_are_refused_in_words(two):
    with pytest.raises(PipelineError):
        two[0].compare_groups("rows", "value", "arm", equal_within="x")


def test_shuffled_groups_of_different_spread_are_warned_about(tmp_path):
    rng = np.random.default_rng(3)
    wide, narrow = 3 * rng.exponential(size=5), rng.exponential(size=8)
    frame = pl.DataFrame({"v": [*narrow, *wide], "g": ["a"] * 8 + ["b"] * 5})
    p = made(tmp_path, frame, "rows")
    found = p.compare_groups("rows", "v", "g", permutation=True)
    assert "spread very differently" in str(found["checks"])
    alike = pl.DataFrame({"v": [*narrow, *(narrow + 1)], "g": ["a"] * 8 + ["b"] * 8})
    p = made(tmp_path / "alike", alike, "rows")
    assert "spread very" not in str(p.compare_groups("rows", "v", "g", permutation=True)["checks"])
    with pytest.raises(PipelineError, match="above 0"):
        p.compare_groups("rows", "v", "g", smallest_effect=-0.1)
