"""Repeated visits: against cases with a known answer, simulated trials without a difference, and what is refused."""

from pathlib import Path

import numpy as np
import polars as pl
import pytest
import scipy
import statsmodels.api as sm
from test_stats import table

from lowcodeml.portable import PipelineError
from lowcodeml.visits import fit


def trial(patients=60, visits=4, missed=0.1, effect=0.0, seed=0) -> pl.DataFrame:
    """A trial whose spread grows from visit to visit, in rows that are not in order."""
    rng = np.random.default_rng(seed)
    spread = np.linspace(1, 3, visits)
    alike = 0.6 ** np.abs(np.subtract.outer(range(visits), range(visits)))
    base = rng.normal(size=patients)
    noise = rng.normal(size=(patients, visits)) @ np.linalg.cholesky(alike * np.outer(spread, spread)).T
    there = rng.random((patients, visits)) >= missed
    who, when = np.nonzero(there)
    frame = pl.DataFrame(
        {
            "patient": [f"p{i:04}" for i in who],
            "arm": ["placebo" if i % 2 else "drug" for i in who],
            "week": when * 4,
            "before": base[who].round(4),
            "score": (noise[who, when] + 0.5 * base[who] + effect * when * (who % 2 == 0)).round(6),
        }
    )
    return frame.sample(fraction=1, shuffle=True, seed=seed)


def matrices(frame: pl.DataFrame):
    who = frame["patient"].rank("dense").to_numpy().astype(int) - 1
    when = frame["week"].to_numpy() // 4
    drug = (frame["arm"] == "drug").to_numpy()
    visits = when.max() + 1
    x = np.zeros((len(when), 2 * visits))
    x[np.arange(len(when)), when], x[np.arange(len(when)), visits + when] = 1, drug
    return x, frame["score"].to_numpy(), who, when


def test_complete_visits_give_the_t_test_of_each_visit():
    frame = trial(missed=0)
    x, y, who, when = matrices(frame)
    found = fit(x, y, who, when, 4)
    for i in range(4):
        a, b = (
            frame.filter((pl.col("week") == 4 * i) & (pl.col("arm") == arm))["score"]
            for arm in ("drug", "placebo")
        )
        expected = scipy.stats.ttest_ind(a, b)
        contrast = np.eye(8)[4 + i]
        assert found.estimate[4 + i] == pytest.approx(a.mean() - b.mean())
        t = found.estimate[4 + i] / np.sqrt(found.covariance[4 + i, 4 + i])
        assert (t, found.freedom(contrast)) == pytest.approx((expected.statistic, 58), rel=1e-5)


def test_missed_visits_reach_the_top_of_the_likelihood():
    """The likelihood is worked out here patient by patient, as it is written in a textbook."""
    x, y, who, when = matrices(trial(patients=50, visits=3, missed=0.25))
    found = fit(x, y, who, when, 3)

    def likelihood(sigma):
        cross, moment, total = np.zeros((6, 6)), np.zeros(6), 0.0
        for i in range(who.max() + 1):
            rows = who == i
            weight = np.linalg.inv(sigma[np.ix_(when[rows], when[rows])])
            cross += x[rows].T @ weight @ x[rows]
            moment += x[rows].T @ weight @ y[rows]
            total += y[rows] @ weight @ y[rows] - np.linalg.slogdet(weight)[1]
        estimate = np.linalg.solve(cross, moment)
        total += np.linalg.slogdet(cross)[1] - moment @ estimate + (len(y) - 6) * np.log(2 * np.pi)
        return -total / 2, estimate, np.linalg.inv(cross)

    value, estimate, covariance = likelihood(found.visits)
    assert found.log_likelihood == pytest.approx(value)
    assert found.estimate == pytest.approx(estimate)
    assert found.covariance == pytest.approx(covariance)
    rng = np.random.default_rng(1)
    for size in (1e-3, 1e-2, 0.1):
        for _ in range(20):
            turn = np.eye(3) + size * rng.normal(size=(3, 3))
            assert likelihood(turn @ found.visits @ turn.T)[0] < value


def test_the_same_model_in_statsmodels(tmp_path):
    """With two visits, a random level for each patient and visit is the same model."""
    frame = trial(patients=80, visits=2, missed=0, effect=1)
    found = table(tmp_path, frame).compare_visits("t", "score", "patient", "arm", "week", baseline="before")
    ordered = frame.sort("patient", "week")
    x, y, _, _ = matrices(ordered)
    x = np.column_stack([x, ordered["before"].to_numpy()])
    sigma = np.array(found["visit_covariance"])
    weights = np.kron(np.eye(80), sigma)
    other = sm.GLS(y, x, sigma=weights).fit(scale=1, cov_type="nonrobust")
    assert [v["estimate"] for v in found["visits"]] == pytest.approx(other.params[2:4], rel=1e-4)
    assert found["estimate"] == found["visits"][-1]["estimate"]


def test_a_trial_without_a_difference_seldom_shows_one():
    found = 0
    for seed in range(300):
        x, y, who, when = matrices(trial(patients=40, visits=5, seed=seed))
        one = fit(x, y, who, when, 5)
        t = one.estimate[-1] / np.sqrt(one.covariance[-1, -1])
        found += 2 * scipy.stats.t.sf(abs(t), one.freedom(np.eye(10)[-1])) < 0.05
    assert 0.02 < found / 300 < 0.09


def test_the_published_example_of_mmrm(tmp_path):
    """Differences, errors, likelihood and degrees of freedom are those of the package's own page. The averages are
    those of R: nlme with emmeans, each label weighed by its rows (weights = "proportional")."""
    frame = pl.read_csv(Path(__file__).parent / "assets" / "mmrm" / "fev_data.csv")
    r = table(tmp_path, frame).compare_visits(
        "t", "FEV1", "USUBJID", "ARMCD", "AVISIT", factors=["RACE", "SEX"], reference="PBO"
    )
    assert (r["n"]["patients"], r["n"]["used"]) == (197, 537)
    assert [round(v["estimate"], 2) for v in r["visits"]] == [3.77, 3.73, 3.08, 4.40]
    assert [round(v["se"], 2) for v in r["visits"]] == [1.07, 0.86, 0.69, 1.68]
    assert [round(v["df"]) for v in r["visits"]] == [146, 145, 131, 133]
    assert r["log_likelihood"] == pytest.approx(-1693.22, abs=0.01)
    by = {arm: [a["estimate"] for a in r["averages"] if a["arm"] == arm] for arm in ("PBO", "TRT")}
    assert by["PBO"] == pytest.approx([32.99275, 37.83234, 43.33491, 48.04653], abs=1e-3)
    assert by["TRT"] == pytest.approx([36.76714, 41.56468, 46.41552, 52.44506], abs=1e-3)


def test_the_answer_names_the_visit_and_goes_into_the_log(tmp_path):
    p = table(tmp_path, trial(effect=1.5))
    r = p.compare_visits("t", "score", "patient", "arm", "week", baseline="before")
    assert (
        r["sentence"].startswith("At week = 12, score averages ")
        and "more with 'drug' than with 'placebo'" in r["sentence"]
    )
    assert [v["visit"] for v in r["visits"]] == ["0", "4", "8", "12"] and r["arms"] == ["drug", "placebo"]
    assert any(c["check"] == "missed visits" and not c["ok"] for c in r["checks"])
    by = {(a["arm"], a["visit"]): a["estimate"] for a in r["averages"]}
    assert by["drug", "12"] - by["placebo", "12"] == pytest.approx(r["estimate"])
    other = p.compare_visits(
        "t", "score", "patient", "arm", "week", baseline="before", reference="drug", main_visit="4"
    )
    assert other["estimate"] == pytest.approx(-r["visits"][1]["estimate"], rel=1e-5)
    assert [e["p"] for e in p.test_log()] == [r["p"], other["p"]]
    assert "us(week | patient)" in r["code"] and "weights" not in r["code"]
    assert r["averages_note"] == "Other factors are held at their average in this table."


def test_the_averages_weigh_each_label_by_its_rows(tmp_path):
    """Added to every average is what the other factor makes in the average row. The differences do not change."""
    frame = trial(effect=1.5, missed=0).with_columns(
        site=pl.when(pl.col("patient").str.slice(1).cast(pl.Int64) % 5 == 0)
        .then(pl.lit("far"))
        .otherwise(pl.lit("near"))
    )
    frame = frame.with_columns(score=pl.col("score") + 10 * (pl.col("site") == "far"))
    p = table(tmp_path, frame)
    r = p.compare_visits("t", "score", "patient", "arm", "week", factors=["site"])
    assert (
        'weights = "proportional"' in r["code"] and "emmeans weighs each label the same" in r["averages_note"]
    )
    for one in r[
        "averages"
    ]:  # with no visit missed and the sites alike in both arms, these are the plain averages
        rows = frame.filter((pl.col("arm") == one["arm"]) & (pl.col("week").cast(pl.String) == one["visit"]))
        assert one["estimate"] == pytest.approx(rows["score"].mean(), abs=1e-5)


def test_visits_in_words_keep_their_order(tmp_path):
    frame = trial(visits=3).with_columns(week=pl.format("visit {}", pl.col("week") * 2 + 2))
    r = table(tmp_path, frame).compare_visits("t", "score", "patient", "arm", "week")
    assert [v["visit"] for v in r["visits"]] == ["visit 2", "visit 10", "visit 18"]


@pytest.mark.parametrize(
    ("change", "said"),
    [
        (lambda f: pl.concat([f, f.head(1)]), "more than one row"),
        (
            lambda f: f.with_columns(
                arm=pl.when(pl.int_range(pl.len()) == 0).then(pl.lit("x")).otherwise("arm")
            ),
            "3 labels",
        ),
        (
            lambda f: f.with_columns(arm=pl.when(pl.col("week") == 0).then(pl.lit("drug")).otherwise("arm")),
            "both arms",
        ),
        (lambda f: f.filter(pl.col("patient") < "p0015"), "At least 10"),
        (lambda f: f.with_columns(week=pl.col("week") + 100 * pl.int_range(pl.len())), "2 to 10 visits"),
        (lambda f: f.filter((pl.col("arm") == "drug") | (pl.col("week") < 12)), "Leave that visit out"),
        (lambda f: f.with_columns(score=pl.lit(1.5)), "same value"),
    ],
)
def test_what_the_model_cannot_take_is_refused(tmp_path, change, said):
    p = table(tmp_path, change(trial()))
    with pytest.raises(PipelineError, match=said):
        p.compare_visits("t", "score", "patient", "arm", "week")
    assert p.test_log() == []


def test_the_likelihood_does_not_depend_on_the_scaling_inside(tmp_path):
    """The columns are scaled to a like size for the search. The answer has the likelihood of the columns as they are:
    published values, such as those of mmrm in R, could not be compared otherwise."""
    frame = trial(patients=70, visits=4, missed=0.15, effect=0.3)
    p = table(tmp_path, frame)
    r = p.compare_visits("t", "score", "patient", "arm", "week", reference="placebo")
    x, y, who, when = matrices(frame)
    assert r["log_likelihood"] == pytest.approx(fit(x, y, who, when, 4).log_likelihood)
