"""One control, the same subjects at several times, a value from before, and averages with the others held equal:
against R 4 (friedman.test, lm, emmeans), SciPy and Dunnett's own example."""

import numpy as np
import polars as pl
import pytest
import scipy.stats
import statsmodels.api as sm
from test_shares import MORE
from test_stats import PLANTS, table

from lowcodeml import PipelineError, adjusted, counted, ranks

# R's own example of friedman.test (Hollander and Wolfe, 1973): 22 players, three ways to round first base
ROUND = [
    *(5.40, 5.50, 5.55, 5.85, 5.70, 5.75, 5.20, 5.60, 5.50, 5.55, 5.50, 5.40, 5.90, 5.85, 5.70, 5.45, 5.55, 5.60),
    *(5.40, 5.40, 5.35, 5.45, 5.50, 5.35, 5.25, 5.15, 5.00, 5.85, 5.80, 5.70, 5.25, 5.20, 5.10, 5.65, 5.55, 5.45),
    *(5.60, 5.35, 5.45, 5.05, 5.00, 4.95, 5.50, 5.50, 5.40, 5.45, 5.55, 5.50, 5.55, 5.55, 5.35, 5.45, 5.50, 5.55),
    *(5.50, 5.45, 5.25, 5.65, 5.60, 5.40, 5.70, 5.65, 5.55, 6.30, 6.30, 6.25),
]  # fmt: skip
RUNS = pl.DataFrame(
    {"time": ROUND, "way": ["round out", "narrow", "wide"] * 22, "man": np.repeat(np.arange(22), 3)}
)
# R's data set warpbreaks (Tippett, 1950)
BREAKS = [
    *(
        26,
        30,
        54,
        25,
        70,
        52,
        51,
        26,
        67,
        18,
        21,
        29,
        17,
        12,
        18,
        35,
        30,
        36,
        36,
        21,
        24,
        18,
        10,
        43,
        28,
        15,
        26,
    ),
    *(
        27,
        14,
        29,
        19,
        29,
        31,
        41,
        20,
        44,
        42,
        26,
        19,
        16,
        39,
        28,
        21,
        39,
        29,
        20,
        21,
        24,
        17,
        13,
        15,
        15,
        16,
        28,
    ),
]
WARP = pl.DataFrame(
    {"breaks": BREAKS, "wool": ["A"] * 27 + ["B"] * 27, "tension": (["L"] * 9 + ["M"] * 9 + ["H"] * 9) * 2}
)
CYLINDERS = [6, 6, 4, 6, 8, 6, 8, 4, 4, 6, 6, 8, 8, 8, 8, 8, 8, 4, 4, 4, 4, 8, 8, 8, 8, 4, 4, 4, 8, 6, 8, 4]
MOTORS = MORE.with_columns(cyl=pl.Series([f"c{v}" for v in CYLINDERS]))


# ---- one control


def test_dunnetts_own_example():
    # Blood counts of animals under two drugs (Dunnett, 1955), with one common spread as in SciPy's documentation
    control = np.array([7.40, 8.50, 7.20, 8.24, 9.84, 8.32])
    drugs = [np.array([9.76, 8.80, 7.68, 9.36]), np.array([12.80, 9.68, 12.16, 9.20, 10.55])]
    ours, theirs = (
        adjusted.against(drugs, control, 0.05, equal=True),
        scipy.stats.dunnett(*drugs, control=control),
    )
    ends = theirs.confidence_interval()
    for one, p, low, high in zip(ours, theirs.pvalue, ends.low, ends.high, strict=True):
        assert one["p"] == pytest.approx(p, abs=2e-3)
        assert one["interval"] == pytest.approx([low, high], abs=5e-3)
    assert [round(one["p"], 4) for one in ours] == [0.6201, 0.0058]


def test_with_one_group_it_is_the_t_test():
    rng = np.random.default_rng(1)
    a, b = rng.normal(0, 1, 12), rng.normal(1, 3, 20)
    [one], welch = adjusted.against([a], b, 0.05), scipy.stats.ttest_ind(a, b, equal_var=False)
    assert one["p"] == pytest.approx(welch.pvalue, abs=1e-6)
    assert one["interval"] == pytest.approx(list(welch.confidence_interval()), abs=5e-5)


def test_a_control_is_named_and_each_group_stands_beside_it(tmp_path):
    p = table(tmp_path, PLANTS)
    r = p.compare_groups("t", "weight", "group", control="ctrl")
    assert [(t["first"], t["second"]) for t in r["pairs"]] == [("trt1", "ctrl"), ("trt2", "ctrl")]
    assert r["p"] == min(t["p"] for t in r["pairs"])
    for t in r["pairs"]:
        assert (t["interval"][0] <= 0 <= t["interval"][1]) == (t["p"] >= 0.05)
    for options, said in [
        ({"control": "nobody"}, "No group is called 'nobody'"),
        ({"control": "ctrl", "groups": ["ctrl", "trt1"]}, "only one comparison"),
        ({"control": "ctrl", "method": "rank"}, "averages of different subjects"),
    ]:
        with pytest.raises(PipelineError, match=said):
            p.compare_groups("t", "weight", "group", **options)


def test_unequal_spread_gives_no_false_alarms():
    """A small control group with three times the spread. With one common spread it is 27% instead of 5%."""
    rng, alarms = np.random.default_rng(3), 0
    for _ in range(600):
        control, *others = rng.normal(0, 3, 10), rng.normal(0, 1, 30), rng.normal(0, 1, 30)
        alarms += min(one["p"] for one in _only_p(others, control)) < 0.05
    assert 0.025 <= alarms / 600 <= 0.075


def _only_p(others, control):
    noise, own = np.array([g.var(ddof=1) / len(g) for g in others]), control.var(ddof=1) / len(control)
    n, m = np.array([len(g) for g in others]), len(control)
    df = (noise + own) ** 2 / (noise**2 / (n - 1) + own**2 / (m - 1))
    for i, g in enumerate(others):
        away = abs(g.mean() - control.mean()) / np.sqrt(noise[i] + own)
        yield {"p": 1 - adjusted._all_inside(away, own / (noise + own), df[i])}


# ---- the same subjects at three and more times


def test_friedman_as_in_r(tmp_path):
    p = table(tmp_path, RUNS)
    r = p.compare_groups("t", "time", "way", pair="man", method="rank")
    assert (r["statistic"], r["df"]) == (pytest.approx(11.142857, abs=1e-6), 2)
    assert r["p"] == pytest.approx(0.003805041, abs=1e-9)
    assert r["effect"]["value"] == pytest.approx(11.142857 / 44, abs=1e-6)  # Kendall's W
    assert r["n"]["people"] == 22 and len(r["pairs"]) == 3
    wide = np.array(ROUND).reshape(-1, 3)
    first = next(t for t in r["pairs"] if {t["first"], t["second"]} == {"round out", "wide"})
    alone = ranks.within_pairs(wide[:, 0] - wide[:, 2], 0.05 / 3)
    assert first["p"] == pytest.approx(min(1, 3 * alone["p"]))
    assert sorted(map(abs, first["interval"])) == pytest.approx(sorted(map(abs, alone["interval"])))
    with pytest.raises(PipelineError, match="by rank"):
        p.compare_groups("t", "time", "way", pair="man")


def test_who_misses_a_time_is_left_out_and_counted(tmp_path):
    r = table(tmp_path, RUNS.slice(1)).compare_groups("t", "time", "way", pair="man", method="rank")
    assert (r["n"]["people"], r["n"]["without_partner"]) == (21, 2)
    assert "1 lack one" in next(c["detail"] for c in r["checks"] if c["check"] == "complete")


def test_no_change_over_time_is_seldom_called_one():
    rng = np.random.default_rng(5)
    for n, k in ((10, 3), (20, 4), (60, 3)):
        placed = scipy.stats.rankdata(rng.normal(size=(4000, n, k)), axis=2)
        q = 12 * (placed.sum(1) ** 2).sum(1) / (n * k * (k + 1)) - 3 * n * (k + 1)
        assert 0.035 <= (scipy.stats.chi2.sf(q, k - 1) < 0.05).mean() <= 0.06
    one = rng.normal(size=(12, 4))
    ours, theirs = ranks.in_rows(one, 0.05), scipy.stats.friedmanchisquare(*one.T)
    assert (ours["statistic"], ours["p"]) == (pytest.approx(theirs.statistic), pytest.approx(theirs.pvalue))


# ---- a value from before


def test_the_value_before_is_held_equal(tmp_path):
    p = table(tmp_path, MOTORS)
    r = p.compare_groups("t", "mpg", "cyl", baseline="wt")
    # R: lm(mpg ~ cyl + wt)
    gaps = {(t["first"], t["second"]): t["difference"] for t in r["pairs"]}
    assert gaps["c4", "c6"] == pytest.approx(4.255582402, abs=1e-8)
    assert gaps["c4", "c8"] == pytest.approx(6.070859680, abs=1e-8)
    # The robust error of the first difference, 1.2892891113, worked out in R from the hat values
    limit = scipy.stats.studentized_range.ppf(0.95, 3, 28) / 2**0.5
    first = next(t for t in r["pairs"] if t["second"] == "c6")
    assert (first["interval"][1] - first["interval"][0]) / 2 == pytest.approx(limit * 1.2892891113, abs=1e-6)
    assert [a["group"] for a in r["averages"]] == ["c4", "c6", "c8"]
    assert r["groups"][0]["before"] == pytest.approx(2.2857, abs=1e-4)
    two = p.compare_groups("t", "mpg", "cyl", groups=["c4", "c8"], baseline="wt", smallest_effect=2)
    assert "With wt held equal" in two["sentence"] and "at least 2" in two["verdict"]


def test_it_says_when_the_link_differs_between_the_groups(tmp_path):
    rng = np.random.default_rng(2)
    before, arm = rng.normal(100, 10, 300), np.repeat(["a", "b"], 150)
    slope = np.where(arm == "a", 0.2, 1.4)
    frame = pl.DataFrame({"after": before * slope + rng.normal(0, 5, 300), "before": before, "arm": arm})
    r = table(tmp_path, frame).compare_groups("t", "after", "arm", baseline="before")
    check = next(c for c in r["checks"] if c["check"] == "same slope in every group")
    assert not check["ok"] and "differs between the groups" in check["detail"]


# ---- averages with the others held equal


def _warp(keep=slice(None)):
    wool, tension = WARP["wool"].to_numpy()[keep], WARP["tension"].to_numpy()[keep]
    x = np.column_stack([np.ones(len(wool)), wool == "B", tension == "M", tension == "H"]).astype(float)
    mains, base = {"wool": ["B"], "tension": ["M", "H"]}, {"wool": "A", "tension": "L"}
    design = adjusted.Design(mains, base, x, [("wool", "tension")])
    return design, sm.OLS(np.array(BREAKS)[keep], design.x[:, design.kept]).fit()


def test_averages_as_in_emmeans():
    # R: emmeans(lm(breaks ~ wool * tension, warpbreaks), ~ tension) and its pairs
    design, fit = _warp()
    middles, pairs = adjusted.averages(design, "tension", fit.params, fit.cov_params(), fit.df_resid, 0.05)
    assert [a["estimate"] for a in middles] == pytest.approx([36.38889, 26.38889, 21.66667], abs=1e-5)
    assert middles[0]["interval"] == pytest.approx([31.2, 41.6], abs=0.05)
    assert [t["p"] for t in pairs] == pytest.approx([0.0229, 0.0006, 0.4049], abs=5e-5)
    inside = adjusted.averages(
        design, "wool", fit.params, fit.cov_params(), fit.df_resid, 0.05, within={"tension": "L"}
    )[1]
    assert (inside[0]["difference"], inside[0]["p"]) == (
        pytest.approx(16.33333, abs=1e-5),
        pytest.approx(0.0027, abs=5e-5),
    )


def test_an_empty_combination_gives_no_number(tmp_path):
    # emmeans calls the average of L nonEst; with weights as in the rows M is 26.9 and H 21.1
    design, fit = _warp((WARP["wool"] != "A").to_numpy() | (WARP["tension"] != "L").to_numpy())
    about = (fit.params, fit.cov_params(), fit.df_resid, 0.05)
    middles, pairs = adjusted.averages(design, "tension", *about)
    assert middles[0]["estimate"] is None and len(pairs) == 1
    weighed = adjusted.averages(design, "tension", *about, weights="data")[0]
    assert [a["estimate"] for a in weighed[1:]] == pytest.approx([26.8666667, 21.0888889], abs=1e-6)
    p = table(tmp_path, WARP)
    options = {"products": [["wool", "tension"]], "averages": "tension"}
    r = p.regression("t", "breaks", ["wool", "tension"], where="wool == 'B' or tension != 'L'", **options)
    [gone] = [a for a in r["averages"] if a["estimate"] is None]
    assert (gone["group"], gone["within"]) == ("L", "wool = A")
    assert "no rows" in next(c["detail"] for c in r["checks"] if c["check"] == "empty combinations")


def test_a_regression_gives_averages_of_a_factor(tmp_path):
    p = table(
        tmp_path,
        MOTORS.with_columns(gear=pl.when(pl.col("qsec") > 18).then(pl.lit("x")).otherwise(pl.lit("y"))),
    )
    r = p.regression("t", "mpg", ["cyl", "wt"], averages="cyl")
    found = {a["group"]: a["estimate"] for a in r["averages"]}
    assert found["c4"] - found["c6"] == pytest.approx(4.255582402, abs=1e-8)
    assert "runs from" in r["sentence"]
    yes = p.regression("t", "gear", ["cyl"], averages="cyl", where="cyl != 'c8'")
    share = MOTORS.filter(pl.col("cyl") == "c4").select((pl.col("qsec") <= 18).mean()).item()
    chance = next(a for a in yes["averages"] if a["group"] == "c4")["estimate"]
    assert chance == pytest.approx(share if yes["positive"] == "y" else 1 - share, abs=1e-6)
    for options, said in [
        ({"averages": "wt"}, "is a number"),
        ({"averages": "hp"}, "not one of the factors"),
        ({"products": [["cyl", "cyl"]]}, "two different"),
        ({"products": [["cyl", "hp"]]}, "choose it as a factor"),
    ]:
        with pytest.raises(PipelineError, match=said):
            p.regression("t", "mpg", ["cyl", "wt"], **options)


# ---- every way in


def test_the_code_of_every_new_comparison_runs(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    p = table(tmp_path, PLANTS)
    for name, frame in (("runs", RUNS), ("motors", MOTORS), ("warp", WARP)):
        frame.write_parquet(tmp_path / f"{name}.parquet")
        p.add(tmp_path / f"{name}.parquet", name)
    crossed = {"products": [["wool", "tension"]], "averages": "tension"}
    for r, seen in (
        (p.compare_groups("t", "weight", "group", control="ctrl"), "0.08618865"),
        (p.compare_groups("runs", "time", "way", pair="man", method="rank"), "11.142857"),
        (p.compare_groups("motors", "mpg", "cyl", baseline="wt"), "-4.2556"),
        (p.regression("motors", "mpg", ["cyl", "wt"], averages="cyl", weights="data"), "19.42"),
        (p.regression("warp", "breaks", ["wool", "tension"], **crossed), "44.555556"),
    ):
        capsys.readouterr()
        exec(r["code"], {})
        assert seen in capsys.readouterr().out, r["code"]
    log = p.test_log()
    again = p.test_again(log[-1]["number"])
    assert again["averages"][0]["estimate"] == pytest.approx(r["averages"][0]["estimate"])


def test_from_the_command_line(tmp_path, capsys):
    from lowcodeml.cli import main

    p = table(tmp_path, PLANTS)
    for name, frame in (("motors", MOTORS), ("warp", WARP)):
        frame.write_parquet(tmp_path / f"{name}.parquet")
        p.add(tmp_path / f"{name}.parquet", name)
    for given, said in [
        (["groups", "t", "weight", "group", "--control", "ctrl"], "trt2 - ctrl"),
        (["groups", "motors", "mpg", "cyl", "--baseline", "wt"], "With wt held equal"),
        (["regression", "warp", "breaks", "wool", "tension", "--product", "wool,tension", "--averages", "tension"], "L, wool = A"),
    ]:  # fmt: skip
        assert main(["test", *given, "--project", str(p.store.path)]) == 0
        assert said in capsys.readouterr().out


def test_pairs_of_survival_curves_as_in_statsmodels(tmp_path):
    from statsmodels.duration.survfunc import survdiff
    from statsmodels.stats.multitest import multipletests

    rng = np.random.default_rng(8)
    group = np.repeat(["a", "b", "c"], 40)
    time = rng.exponential(np.where(group == "a", 10, np.where(group == "b", 16, 30))).round(2) + 0.01
    died = rng.random(120) < 0.8
    frame = pl.DataFrame({"days": time, "died": died, "arm": group})
    r = table(tmp_path, frame).survival_curves("t", "days", "died", group="arm")
    raw = []
    for q in r["pairs"]:
        rows = np.isin(group, [q["first"][-1], q["second"][-1]])
        raw.append(survdiff(time[rows], died[rows].astype(int), group[rows])[1])
        assert q["p"] == pytest.approx(raw[-1], abs=1e-9)
    assert [q["adjusted"] for q in r["pairs"]] == pytest.approx(list(multipletests(raw, method="holm")[1]))
    assert r["p"] is not None  # the common p-value stands beside them


@pytest.mark.parametrize("times", [2, 3])
def test_an_assistant_gets_nothing_about_a_few_complete_subjects(tmp_path, times, monkeypatch):
    """Every group has 23 people, but only 3 were measured each time."""
    rows = [
        (f"P{i}", t, float(i + t)) for t in range(times) for i in [0, 1, 2, *range(20 * t + 3, 20 * t + 23)]
    ]
    frame = pl.DataFrame(rows, schema=["patient", "week", "pain"], orient="row")
    p = table(tmp_path, frame.with_columns(week=pl.format("week {}", "week")))
    asked = {"pair": "patient", "method": "rank"}
    assert p.compare_groups("t", "pain", "week", **asked)["p"] is not None
    monkeypatch.setattr(counted, "least", lambda *_: 5)
    with pytest.raises(PipelineError, match="fewer than 5 subjects"):
        p.compare_groups("t", "pain", "week", **asked)


# ---- very small groups, and counts of a few people


def test_a_group_of_two_does_not_stop_the_comparison_with_a_value_from_before(tmp_path):
    rng = np.random.default_rng(3)
    before = rng.normal(size=24)
    p = table(tmp_path, pl.DataFrame({"g": ["a"] * 22 + ["b"] * 2, "was": before, "v": before + rng.normal(size=24)}))  # fmt: skip
    found = p.compare_groups("t", "v", "g", baseline="was")
    low, high = found["interval"]
    assert low < found["estimate"] < high and (found["p"] < 0.05) == (low > 0 or high < 0)
    slopes = next(c for c in found["checks"] if c["check"] == "same slope in every group")
    assert not slopes["ok"] and "too few rows" in slopes["detail"]


def test_an_assistant_does_not_hear_how_few_lack_a_moment(tmp_path, monkeypatch):
    rows = [(w, m, w * 0.1 + m + (w * m) % 5) for w in range(20) for m in (1, 2, 3)][:-1]
    p = table(tmp_path, pl.DataFrame(rows, schema=["who", "week", "v"], orient="row"))
    assert "19 subjects" in p.compare_groups("t", "v", "week", pair="who", method="rank")["sentence"]
    monkeypatch.setattr(counted, "least", lambda store: 5)
    found = p.compare_groups("t", "v", "week", pair="who", method="rank")
    said = " ".join(c["detail"] for c in found["checks"]) + found["sentence"]
    assert found["n"] == {} and "19" not in said and "A few lack a value" in said
    assert not any({"n", "count"} & set(g) for g in found["groups"])
