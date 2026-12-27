"""Time until something happens, when something else can end it first, such as death before a relapse."""

import hashlib
import json

import numpy as np
import polars as pl
import pytest
from fastapi.testclient import TestClient

import lowcodeml as lc
from lowcodeml import cli, registry
from lowcodeml import portable as core
from lowcodeml.portable import PipelineError
from lowcodeml.serve import create_app
from lowcodeml.survival import event_of


def made(rows: int, seed: int = 0) -> pl.DataFrame:
    """People for whom a relapse comes at a pace of 0.5 a year and death at 0.65; the arm "new" has fewer relapses."""
    rng = np.random.default_rng(seed)
    age, new = rng.normal(60, 9, rows).round(), rng.random(rows) < 0.5
    relapse = rng.exponential(1 / 0.5, rows) / np.where(new, 0.6, 1.0) / np.exp((age - 60) / 20)
    death, lost = rng.exponential(1 / 0.65, rows), rng.uniform(0.5, 6, rows)
    time = np.minimum(np.minimum(relapse, death), lost)
    end = np.where(lost == time, "still going", np.where(relapse == time, "relapse", "died"))
    return pl.DataFrame(
        {"id": np.arange(rows), "years": time, "end": end, "arm": np.where(new, "new", "old"), "age": age}
    )


@pytest.fixture(scope="module")
def project(tmp_path_factory):
    folder = tmp_path_factory.mktemp("several")
    made(4000).write_csv(folder / "people.csv")
    p = lc.create(folder / "p", task="survival")
    p.add(folder / "people.csv", "people")
    p.roles("people", id="id", years="target", end="event")
    return p


def test_the_shares_are_right_and_add_up(tmp_path):
    rng = np.random.default_rng(3)
    first, other, lost = (
        rng.exponential(1, 20_000),
        rng.exponential(0.77, 20_000),
        rng.uniform(0.2, 6, 20_000),
    )
    time = np.minimum(np.minimum(first, other), lost)
    end = np.where(lost == time, "open", np.where(first == time, "relapse", "died"))
    pl.DataFrame({"t": time, "end": end}).write_csv(tmp_path / "a.csv")
    p = lc.create(tmp_path / "p")
    p.add(tmp_path / "a.csv", "a")
    asked = {"happened": "relapse", "at": 1.4}
    pace = 1 + 1 / 0.77
    true = (1 - np.exp(-pace * 1.4)) / pace
    alone = p.survival_curves("a", "t", "end", **asked)["curves"][0]
    assert 1 - alone["at"]["share"] > true + 0.2  # taking death for "lost" says far too much
    found = p.survival_curves("a", "t", "end", ended_by="died", **asked)
    one = found["curves"][0]
    assert abs(1 - one["at"]["share"] - true) < 0.01
    total = np.sum([o["share"] for o in one["outcomes"]], axis=0) + one["nothing_yet"]
    np.testing.assert_allclose(total, 1, atol=1e-9)
    # the shares that the models are judged by are the same ones
    codes = core.outcome_numbers(pl.Series(end), {"value": "relapse", "ended_by": ["died"]})
    moments, shares = core.shares_of(time, codes)
    at = np.searchsorted(moments, 1.4, side="right") - 1
    assert shares[0][at] == pytest.approx(1 - one["at"]["share"], abs=1e-9)


def test_with_one_outcome_it_is_the_usual_curve():
    from lowcodeml.survival import _curve, _shares

    df = made(500)
    time, status = df["years"].to_numpy(), (df["end"] == "relapse").cast(pl.Int64).to_numpy()
    usual = _curve(None, time, status, np.array([1.0]), 1.5)
    found = _shares(None, time, status, ["relapse", "died"], np.array([1.0]), 1.5)
    for key in ("times", "share", "low", "high"):
        np.testing.assert_allclose(found[key], usual[key], atol=1e-9)
    assert found["median"] == usual["median"]
    assert found["median_interval"] == usual["median_interval"]


def test_what_was_said_is_remembered_and_new_values_are_named(project, tmp_path):
    first = project.survival_curves("people", "years", "end", happened="relapse", ended_by="died", at=2)
    again = project.survival_curves("people", "years", "end", at=2, group="arm")
    assert again["outcomes"] == first["outcomes"] == ["relapse", "died"]
    assert "points" in again["sentence"] and again["n"]["ended_otherwise"] > 1000
    assert any(c["check"] == "how fast, not how many" for c in again["checks"])
    exec(again["code"].replace(f"open({project.store.path.name!r}", f"open({str(project.store.path)!r}"), {})
    df = made(500).with_columns(end=pl.when(pl.col("id") < 5).then(pl.lit("moved")).otherwise(pl.col("end")))
    df.write_csv(tmp_path / "later.csv")
    p = lc.create(tmp_path / "p")
    p.add(tmp_path / "later.csv", "people")
    p.store.update(
        lambda m: m["tables"]["people"].update(endings=project.store.table_entry("people")["endings"])
    )
    said = p.survival_curves("people", "years", "end")
    assert any("moved" in c["detail"] and not c["ok"] for c in said["checks"])


def test_a_new_name_for_the_column_keeps_the_meaning(project, tmp_path):
    made(300).write_csv(tmp_path / "a.csv")
    p = lc.create(tmp_path / "p")
    p.add(tmp_path / "a.csv", "a")
    p.survival_curves("a", "years", "end", happened="relapse", ended_by="died")
    p.steps("a", [{"op": "rename", "names": {"end": "how"}}])
    assert p.survival_curves("a", "years", "how")["outcomes"] == ["relapse", "died"]


def test_what_does_not_go_together_is_refused(project):
    asked = {"happened": "relapse", "ended_by": ["died"]}
    with pytest.raises(PipelineError, match="do not go together yet"):
        project.survival_curves("people", "years", "end", after=0.5, **asked)
    with pytest.raises(PipelineError, match="not a value"):
        project.survival_curves("people", "years", "end", happened="relapse", ended_by=["gone"])
    with pytest.raises(PipelineError, match="needs another value"):
        project.survival_curves("people", "years", "end", happened="relapse", ended_by=["relapse"])
    _, notes = event_of(made(200), "years", "end", "relapse")
    assert "ended_by" in notes[0]


def test_models_give_a_risk_and_no_chances(project, tmp_path):
    split = project.split("people", positive="relapse", ended_by="died")
    assert split["event"]["risk_only"] and any("no chances" in w for w in split["warnings"])
    with pytest.raises(PipelineError, match="no chances"):
        project.train("cox", at=1)
    with pytest.raises(PipelineError, match="Use concordance"):
        project.train("cox", metric="brier_by_time")
    for model in ("cox", "lightgbm", "baseline"):
        run = project.train(model)
        assert set(run["summary"]) == {"concordance", "concordance_uno"}
        assert run["curves"]["calibration"] is None and run["curves"]["over_time"] == []
        json.dumps(run, allow_nan=False)
        out = tmp_path / f"{model}.csv"
        project.predict(run["id"], "people", out, output="both")
        assert pl.read_csv(out).columns == ["id", "years_risk"]
    run = project.runs()[1]
    follow = project.partial_dependence(run["id"], "age")
    assert follow["by"] is None and follow["points"][-1]["prediction"] > follow["points"][0]["prediction"]
    assert project.largest_errors(run["id"]) and "curve" not in project.explain_row(run["id"], row=3)
    with pytest.raises(PipelineError, match="no chances"):
        project.predict(run["id"], "people", tmp_path / "u.csv", since="age")
    assert "at" not in project.register(run["id"], "relapse")["event"]
    fitted = json.loads((project.store.path / "runs" / run["id"] / "model.json").read_text(encoding="utf-8"))
    assert fitted["format"] == core.CORRECTED  # an older app would give chances


def test_people_under_way_have_neither_relapsed_nor_died(project, tmp_path):
    """At a steady pace, how long somebody has been there changes nothing about the next year."""
    project.split("people", positive="relapse", ended_by="died")
    run = project.train("step_trees", at=1)
    people = made(20_000, 3)
    pace = 0.5 * np.where(people["arm"] == "new", 0.6, 1.0) * np.exp((people["age"].to_numpy() - 60) / 20)
    people = people.with_columns(true=pace / (pace + 0.65) * -np.expm1(-pace - 0.65))
    for so_far in (0.0, 1.0, 2.0):
        here = people.filter(pl.col("years") > so_far)  # those who are still there
        here.select("id", "arm", "age", sofar=pl.lit(so_far)).write_csv(tmp_path / "now.csv")
        project.predict(run["id"], tmp_path / "now.csv", tmp_path / "said.csv", since="sofar", ahead=1)
        said = pl.read_csv(tmp_path / "said.csv")["end_within_1"]
        assert said.mean() == pytest.approx(here["true"].mean(), abs=0.04), so_far


def test_a_model_that_only_ranks_can_be_put_to_use(project):
    project.split("people", positive="relapse", ended_by="died")
    run = project.train("cox")
    project.final_evaluation(run["id"], by="Ana")
    project.register(run["id"], "ranks", meant_for="planning", not_meant_for="prices", contact="Ada")
    folder = project.store.path / "models" / "ranks" / "0001"
    assert registry.verify(folder)["gap"] <= 1e-9
    assert project.promote("ranks", 1, by="Ana", reason="first")
    client = TestClient(create_app(registry.resolve(project.store, "ranks@1")))
    answer = client.post("/v1/predict", json={"rows": [{"id": 1, "arm": "new", "age": 70}]}).json()
    assert list(answer["predictions"][0]) == ["id", "years_risk"]
    # A blank beside a number is still a difference.
    golden = json.loads((folder / "golden.json").read_text(encoding="utf-8"))
    golden["predicted"][0][0] = None
    changed = json.dumps(golden).encode()
    (folder / "golden.json").write_bytes(changed)
    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    manifest["files"]["golden.json"] = hashlib.sha256(changed).hexdigest()
    (folder / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(PipelineError, match="different predictions"):
        registry.verify(folder)


def test_a_few_other_endings_leave_the_chances(tmp_path):
    rows = made(3000)
    few = rows.with_columns(
        end=pl.when((pl.col("end") == "died") & (pl.col("id") % 30 > 0))
        .then(pl.lit("still going"))
        .otherwise("end")
    )
    few.write_csv(tmp_path / "a.csv")
    p = lc.create(tmp_path / "p", task="survival")
    p.add(tmp_path / "a.csv", "a")
    p.roles("a", id="id", years="target", end="event")
    split = p.split("a", positive="relapse", ended_by="died")
    assert "risk_only" not in split["event"] and any("little" in w for w in split["warnings"])
    run = p.train("cox")
    assert {"brier_by_time", "auc_by_time", "brier_integrated"} <= set(run["summary"])


def test_scores_count_other_endings_as_known():
    """The chances that the rows were made with get the error that an unlimited look at them gives."""
    rng = np.random.default_rng(5)
    pace, rows = rng.uniform(0.2, 1.5, 40_000), 40_000
    first, other, lost = rng.exponential(1 / pace), rng.exponential(1 / 0.8, rows), rng.uniform(0, 3, rows)
    chance = pace / (pace + 0.8) * (1 - np.exp(-(pace + 0.8)))
    truth = (first < 1) & (first < other)
    time = np.minimum(np.minimum(first, other), lost)
    code = np.where(lost == time, 0, np.where(first == time, 1, 2)).astype(float)
    actual = np.column_stack([time, code == 1, np.full(rows, np.nan), code])
    found = core.happened_by(actual, chance, 1.0)
    assert found["brier"] == pytest.approx(((chance - truth) ** 2).mean(), abs=0.004)
    from sklearn.metrics import roc_auc_score

    assert found["auc"] == pytest.approx(roc_auc_score(truth, chance), abs=0.01)


def test_command_line(project, capsys):
    folder = str(project.store.path)
    asked = ["survival", "people", "years", "end", "--happened", "relapse", "--ended-by", "died", "--at", "2"]
    assert cli.main([*asked, "--project", folder]) == 0
    assert "nothing yet" in capsys.readouterr().out


# ---- average time up to a moment, and pairs


def test_average_time_up_to_a_moment(tmp_path):
    """The example of the NIST handbook: twenty units, ten failures, watched for 500 hours. lifelines gives 388.55."""
    failed = [54, 187, 216, 240, 244, 335, 361, 373, 375, 386]
    pl.DataFrame({"hours": failed + [500] * 10, "failed": ["yes"] * 10 + ["no"] * 10}).write_csv(
        tmp_path / "a.csv"
    )
    p = lc.create(tmp_path / "p")
    p.add(tmp_path / "a.csv", "a")
    found = p.survival_curves("a", "hours", "failed", upto=500)
    assert found["curves"][0]["average"]["value"] == pytest.approx(388.55)
    assert "on average" in found["sentence"] and found["upto"] == 500
    with pytest.raises(PipelineError, match="Not every group"):
        p.survival_curves("a", "hours", "failed", upto=501)


def test_the_range_of_a_difference_holds_the_truth():
    from lowcodeml.survival import _average

    rng, hit, tries = np.random.default_rng(0), 0, 600
    grid = np.linspace(0, 24, 20_001)
    true = np.trapezoid(np.exp(-((grid / 27) ** 0.9)) - np.exp(-((grid / 20) ** 1.3)), grid)
    for _ in range(tries):
        x = np.append(20 * rng.weibull(1.3, 100), 27 * rng.weibull(0.9, 100))
        until, first = rng.uniform(25, 60, 200), np.arange(200) < 100
        time, status = np.minimum(x, until), (x <= until).astype(int)
        (a, sa), (b, sb) = (_average(time[g], status[g], 24.0) for g in (first, ~first))
        hit += abs(b - a - true) <= 1.96 * np.hypot(sa, sb)
    assert 0.925 < hit / tries < 0.975


def test_groups_side_by_side(tmp_path):
    rng = np.random.default_rng(1)
    group = rng.choice(["a", "b", "c"], 900)
    size, form = np.where(group == "c", 45, 20), np.where(group == "b", 0.7, 1.8)
    life, seen = size * rng.weibull(form), rng.uniform(5, 60, 900)
    df = pl.DataFrame({"m": np.minimum(life, seen), "e": np.where(life <= seen, "yes", "no"), "g": group})
    df.write_csv(tmp_path / "a.csv")
    p = lc.create(tmp_path / "p")
    p.add(tmp_path / "a.csv", "a")
    whole = p.survival_curves("a", "m", "e", group="g")
    assert [(q["first"], q["second"]) for q in whole["pairs"]] == [("a", "b"), ("a", "c"), ("b", "c")]
    assert all(q["adjusted"] >= q["p"] for q in whole["pairs"]) and "These pairs differ" in whole["sentence"]
    # a and b cross, so one hazard ratio says little and the average time comes first
    crossing = p.survival_curves("a", "m", "e", group="g", groups=["a", "b"], upto=24)
    assert crossing["sentence"].startswith("Up to 24") and "on average" in crossing["estimand"]
    assert crossing["hazard_ratio"]["value"] and crossing["estimate"] == crossing["difference"]["value"]
    later = p.survival_curves("a", "m", "e", group="g", groups=["a", "c"], after=4, upto=30)
    assert later["curves"][0]["average"]["value"] < 26
