"""How long until something happens: curves, hazard ratios, and models that learn from rows it has not happened to yet.

The rows are made up. Expected numbers come from lifelines 0.30 and scikit-survival 0.25 on the same rows.
"""

import subprocess
import sys

import numpy as np
import polars as pl
import pytest
from fastapi.testclient import TestClient

import lowcodeml as lc
from lowcodeml import cli, portable, profile, summary, survival, training
from lowcodeml.portable import PipelineError
from lowcodeml.serve import create_app
from lowcodeml.watch import add_outcomes

FAST = {"n_estimators": 60}


def patients(rows: int = 500, seed: int = 0) -> pl.DataFrame:
    """Older patients and higher grades get worse sooner, the new drug delays it, and some leave the study before."""
    rng = np.random.default_rng(seed)
    age, grade = rng.normal(58, 11, rows).round(), rng.choice([1, 2, 3], rows, p=[0.2, 0.5, 0.3])
    arm, study = (
        rng.choice(["standard", "new drug"], rows),
        rng.choice(["A", "B", "C"], rows, p=[0.5, 0.3, 0.2]),
    )
    risk = 0.04 * (age - 58) + 0.8 * (grade - 2) - 0.6 * (arm == "new drug")
    real, watched = (
        np.ceil(500 * rng.exponential(size=rows) / np.exp(risk)),
        np.ceil(rng.uniform(100, 1300, rows)),
    )
    return pl.DataFrame(
        {
            "patient": [f"P{i:04d}" for i in range(rows)],
            "study": study,
            "arm": arm,
            "age": age,
            "grade": grade,
            "noise": rng.normal(size=rows).round(3),
            "days": np.minimum(real, watched).astype(int),
            "progressed": np.where(real <= watched, "yes", "no"),
        }
    )


# Twelve rows with ties and with rows that left before it happened.
TIME = [5, 8, 8, 12, 16, 16, 23, 27, 30, 33, 43, 45]
EVENT = [1, 1, 0, 1, 1, 1, 0, 1, 1, 0, 1, 1]
GROUP = ["a", "b", "a", "a", "a", "b", "b", "a", "b", "b", "a", "b"]


@pytest.fixture
def few(tmp_path):
    p = lc.create(tmp_path / "few")
    add(
        p,
        pl.DataFrame(
            {"time": TIME, "event": EVENT, "group": GROUP, "x": [3, 1, 4, 1, 5, 9, 2, 6, 5, 3, 5, 8]}
        ),
        "few",
    )
    return p


@pytest.fixture(scope="module")
def trial(tmp_path_factory):
    """One project with a Cox model and a boosted one. The tests only read from it, or add to it."""
    folder = tmp_path_factory.mktemp("trial")
    p = lc.create(folder / "trial", task="survival")
    add(p, patients(), "patients")
    add(p, patients(80, seed=5).drop("days", "progressed"), "new")
    p.roles("patients", days="target", progressed="event", patient="id")
    p.split("patients")
    p.train("cox", within="study", at=300)
    p.train("lightgbm", params=FAST)
    return p


def add(project, rows: pl.DataFrame, name: str) -> None:
    path = project.store.path.parent / f"{name}.csv"
    rows.write_csv(path)
    project.add(path, name)


def run_of(project, number: int) -> dict:
    return training.get_run(project.store, f"{number:04d}")


# ---- without a model


def test_curves_are_the_ones_that_other_software_gives(few):
    r = few.survival_curves("few", "time", "event", at=20)
    one = r["curves"][0]
    # Worked out by hand: 11/12, then 10/11 of that, 8/9, 6/8, 4/5, 3/4 and so on.
    share, expected = 1.0, []
    for left, happened in [(12, 1), (11, 1), (9, 1), (8, 2), (5, 1), (4, 1), (2, 1), (1, 1)]:
        share *= 1 - happened / left
        expected.append(share)
    np.testing.assert_allclose(one["share"], expected)
    assert one["times"] == [5, 8, 12, 16, 27, 30, 43, 45]
    assert one["median"] == r["estimate"] == 27
    assert one["at"]["share"] == pytest.approx(expected[3])
    assert all(low <= s <= high for low, s, high in zip(one["low"], one["share"], one["high"], strict=True))
    assert (one["rows"], one["events"], one["watched"][0]) == (12, 9, 12)
    assert r["p"] is None and "half of the rows by time 27" in r["sentence"]


def test_groups_are_compared_with_a_log_rank_test_and_a_hazard_ratio(few):
    r = few.survival_curves("few", "time", "event", group="group")
    time, event, b = np.array(TIME), np.array(EVENT), np.array(GROUP) == "b"
    seen = expected = spread = 0.0
    for t in np.unique(time[event == 1]):  # the log-rank test, step by step
        left, happened = time >= t, (time == t) & (event == 1)
        n, d, share = left.sum(), happened.sum(), (left & b).sum() / left.sum()
        seen, expected = seen + (happened & b).sum(), expected + d * share
        spread += d * share * (1 - share) * (n - d) / (n - 1) if n > 1 else 0
    assert r["statistic"] == pytest.approx((seen - expected) ** 2 / spread)
    assert 0 < r["p"] < 1 and r["df"] == 1
    assert r["interval"][0] < r["estimate"] < r["interval"][1]
    assert any("few rows" in c["detail"] for c in r["checks"])  # under ten events in a group
    logged = few.test_log()
    assert [e["p"] for e in logged] == [r["p"]]


def test_an_effect_that_turns_around_is_found(tmp_path):
    rng = np.random.default_rng(1)
    x, rows = rng.integers(0, 2, 900), 900
    # The group with x = 1 has it sooner at first and later afterwards.
    time = np.where(x == 1, rng.weibull(0.6, rows) * 100, rng.weibull(2.5, rows) * 100).round(1) + 0.1
    p = lc.create(tmp_path / "turning")
    add(
        p,
        pl.DataFrame({"time": time, "event": 1, "x": x, "z": rng.normal(size=rows)}).with_columns(
            event=pl.when(pl.col("z") > 1.5).then(0).otherwise(1)
        ),
        "t",
    )
    r = p.survival_factors("t", "time", "event", ["x", "z"])
    check = next(c for c in r["checks"] if c["check"] == "same effect all the time")
    assert not check["ok"] and "x" in check["detail"]


def test_factors_find_what_the_rows_were_made_with(trial):
    r = trial.survival_factors(
        "patients", "days", "progressed", ["age", "grade", "arm", "noise"], within="study"
    )
    terms = {t["term"]: t for t in r["terms"]}
    for name, real in {"age": 0.04, "grade": 0.8, "arm = standard": 0.6, "noise": 0.0}.items():
        low, high = terms[name]["interval"]
        assert low < real < high, name
        assert terms[name]["hazard_ratio"] == pytest.approx(np.exp(terms[name]["estimate"]))
    assert "arm = new drug" in r["sentence"] and "grade" in r["sentence"]


def test_the_code_of_an_answer_repeats_it(few, tmp_path):
    curves = few.survival_curves("few", "time", "event", group="group")
    factors = few.survival_factors("few", "time", "event", ["group", "x"])
    for r, wanted in [
        (curves, f"{curves['statistic']:.6f}"),
        (factors, f"{factors['terms'][1]['hazard_ratio']:.4f}"),
    ]:
        done = subprocess.run(
            [sys.executable, "-W", "ignore", "-c", r["code"]], cwd=tmp_path, capture_output=True, text=True
        )
        assert done.returncode == 0, done.stderr
        assert wanted in done.stdout


def test_questions_that_cannot_be_answered_say_what_to_do(few):
    with pytest.raises(PipelineError, match="different values"):
        few.survival_curves("few", "x", "time")
    with pytest.raises(PipelineError, match="not numeric"):
        few.survival_curves("few", "group", "event")
    with pytest.raises(PipelineError, match="not a value of"):
        few.survival_curves("few", "time", "event", happened="dead")
    with pytest.raises(PipelineError, match="Choose a different column"):
        few.survival_curves("few", "time", "time")
    with pytest.raises(PipelineError, match="same value"):
        few.survival_factors("few", "time", "event", ["x", "group"], where="group == 'a'")


def test_the_likely_value_that_means_it_happened():
    from lowcodeml.data import event_values

    for values, last in [
        (["no", "yes"], "yes"),
        ([0, 1], "1"),
        (["dead", "censored"], "dead"),
        ([True, False], "true"),
    ]:
        assert event_values(pl.Series(values))[-1] == last, values
    df = pl.DataFrame({"t": [1.0, 2, 3, 4], "e": ["alive", "dead", "moved", "dead"]})
    with pytest.raises(PipelineError, match="Say which one"):
        survival.event_of(df, "t", "e", None)
    event, notes = survival.event_of(df, "t", "e", "dead")
    assert event["others"] == ["alive", "moved"] and any("moved" in n for n in notes)


# ---- scores


def test_concordance_counts_pairs():
    rng = np.random.default_rng(3)
    time, event, risk = (
        rng.integers(1, 30, 120).astype(float),
        rng.integers(0, 2, 120),
        rng.normal(size=120).round(1),
    )
    good = pairs = 0.0
    for i in range(120):
        for j in range(120):
            if event[i] and (time[i] < time[j] or (time[i] == time[j] and not event[j])):
                pairs += 1
                good += 1.0 if risk[i] > risk[j] else 0.5 if risk[i] == risk[j] else 0
    assert portable.concordance(time, event, risk) == pytest.approx(good / pairs)
    assert portable.concordance(time, event, np.zeros(120)) == 0.5


# ---- models


def test_models_beat_one_curve_for_all_and_give_curves(trial):
    for run in (run_of(trial, 1), run_of(trial, 2)):
        assert run["summary"]["concordance"]["mean"] > 0.62 > run["baseline"]["concordance"]["mean"] == 0.5
        assert run["summary"]["brier_integrated"]["mean"] < run["baseline"]["brier_integrated"]["mean"]
        groups = run["curves"]["groups"]
        said = [g["said"][10] for g in groups]
        assert said == sorted(said, reverse=True)  # the higher the risk, the sooner it happens
        for g in groups:
            assert np.all(np.diff(g["said"]) <= 1e-12) and np.all(np.diff(g["share"]) <= 0)
    first = run_of(trial, 1)
    assert first["metric"] == "concordance_within" and first["spec"]["times"][0] == 300
    coefficients = {c["term"]: c["coefficient"] for c in first["explanation"]["coefficients"]}
    assert coefficients["grade"] > 0.2 and coefficients["age"] > 0.2


def test_the_event_and_the_time_never_reach_the_model(trial):
    spec = run_of(trial, 2)["spec"]
    assert not {"days", "progressed", "patient"} & set(spec["features"])
    with pytest.raises(PipelineError):
        trial.train("cox", features=["age", "progressed"])


def test_rows_that_leave_early_are_not_taken_for_the_real_time(tmp_path):
    """With most rows cut short, the average of the times is far too low. The curve is not."""
    rng = np.random.default_rng(0)
    real, watched = rng.exponential(1000, 3000), rng.uniform(0, 1500, 3000)
    p = lc.create(tmp_path / "short")
    add(p, pl.DataFrame({"t": np.minimum(real, watched), "e": (real <= watched).astype(int)}), "t")
    r = p.survival_curves("t", "t", "e")
    assert r["estimate"] == pytest.approx(1000 * np.log(2), rel=0.1)
    assert np.median(np.minimum(real, watched)) < 500


def test_a_column_known_only_afterwards_is_named(tmp_path):
    df = patients(300)
    p = lc.create(tmp_path / "leak", task="survival")
    add(p, df.with_columns(visits=pl.col("days") // 30), "t")
    p.roles("t", days="target", progressed="event", patient="id")
    warned = [w["column"] for w in profile.profile(p.store, "t")["warnings"] if w["kind"] == "answer"]
    assert warned == ["visits"]


def test_the_split_needs_an_event(tmp_path):
    p = lc.create(tmp_path / "none", task="survival")
    add(p, patients(200), "t")
    p.roles("t", days="target")
    with pytest.raises(PipelineError) as error:
        p.split("t")
    assert error.value.code == "no_event"
    p.roles("t", progressed="event")
    made = p.split("t", positive="yes")
    assert made["event"] == {"column": "progressed", "value": "true", "others": ["false"]}


def test_a_stack_and_a_search(trial):
    made = trial.train("stack", params={"models": ["cox", "lightgbm"], "lightgbm.n_estimators": 40})
    assert made["summary"]["concordance"]["mean"] > 0.62 and len(made["members"]) == 2
    found = training.train(trial.store, "auto", search={"trials": 4})
    assert found["summary"]["concordance"]["mean"] > 0.62


def test_explanations_add_up(trial):
    r = trial.explain_row(1, id=trial.largest_errors(1, limit=1)[0]["id"])
    assert r["scale"] == "risk"
    total = r["start"] + sum(c["contribution"] for c in r["contributions"])
    assert np.exp(total) == pytest.approx(r["prediction"])
    curve = r["curve"]
    assert curve["at"] == 300 and 0 < curve["chance"] < 1 and np.all(np.diff(curve["share"]) <= 0)
    worst = trial.largest_errors(1, limit=3)
    assert all(e["actual"].startswith(("after", "not yet")) for e in worst)
    by_grade = trial.partial_dependence(1, "grade")["points"]
    assert by_grade[0]["prediction"] < by_grade[-1]["prediction"]  # the chance by day 300


def test_registered_scored_and_served(trial, tmp_path):
    trial.final_evaluation(1, by="Test")
    trial.register(1, "progress")
    for output, names in {
        "label": ["days_risk"],
        "both": ["days_risk", "progressed_by_300", "days_median"],
    }.items():
        made = pl.read_csv(trial.predict(1, "new", tmp_path / f"{output}.csv", output=output)["path"])
        assert set(names) <= set(made.columns), made.columns
        assert (made["days_risk"] > 0).all()
    folder = trial.store.path / "models" / "progress" / "0001"
    row = patients(1, seed=9).drop("days", "progressed").to_dicts()[0]
    with TestClient(create_app(folder)) as client:
        answer = client.post("/v1/predict", json={"rows": [row]})
    assert answer.status_code == 200, answer.text
    assert answer.json()["predictions"][0]["days_risk"] > 0
    with pytest.raises(PipelineError, match="really took"):
        add_outcomes(trial.store, "progress@1", "patients")


def test_command_line(trial, capsys):
    where = ["--project", str(trial.store.path)]
    assert cli.main(["survival", "patients", "days", "progressed", "--by", "arm", *where]) == 0
    assert "times as often for standard" in capsys.readouterr().out
    assert cli.main(["survival", "patients", "days", "progressed", "--factors", "age,grade", *where]) == 0
    assert "grade" in capsys.readouterr().out
    assert cli.main(["train", "cox", "--at", "250", "--within", "study", *where]) == 0
    assert "oncordance" in capsys.readouterr().out


def test_groups_can_be_named_by_several_columns_together(tmp_path):
    """Two studies with centres of the same names: rows are compared only when both are the same."""
    p = lc.create(tmp_path / "centres", task="survival")
    rows = patients().with_columns(centre=pl.int_range(pl.len()) % 2)
    both = pl.concat_str(["study", "centre"], separator="-")
    add(p, rows.with_columns(both=both), "patients")
    asked = ("patients", "days", "progressed")
    for apart, one in (["study", "centre"], "both"), (["study"], "study"):
        curves = [p.survival_curves(*asked, group="arm", within=w) for w in (apart, one)]
        factors = [p.survival_factors(*asked, ["age", "arm"], within=w) for w in (apart, one)]
        assert curves[0]["p"] == pytest.approx(curves[1]["p"], rel=1e-9)
        assert factors[0]["terms"][0]["interval"] == pytest.approx(factors[1]["terms"][0]["interval"])
    for r in p.survival_curves(*asked, group="arm", within=["study", "centre"]), factors[0]:
        done = subprocess.run(
            [sys.executable, "-W", "ignore", "-c", r["code"]], cwd=tmp_path, capture_output=True, text=True
        )
        assert done.returncode == 0, done.stderr
    p.roles("patients", days="target", progressed="event", patient="id", centre="ignore", both="ignore")
    p.split("patients")
    runs = [p.train("cox", within=w) for w in (["study", "centre"], "both")]
    scores = [run["summary"]["concordance_within"]["mean"] for run in runs]
    assert scores[0] == pytest.approx(scores[1])
    assert "only rows with the same study and centre" in summary.in_plain_words(runs[0])
    with pytest.raises(PipelineError, match="No column named 'nowhere'"):
        p.train("cox", within=["study", "nowhere"])
