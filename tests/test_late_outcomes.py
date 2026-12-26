"""Accuracy while outcomes are still arriving: no verdict that the missing ones could turn around."""

import json
from datetime import timedelta

import numpy as np
import polars as pl
import pytest
from test_multiclass import medals
from test_multiclass import start as start_medals
from test_watch import DAY, churn, newcomers, on_day, use  # noqa: F401

import lowcodeml as lc
from lowcodeml import portable as core
from lowcodeml import watch
from lowcodeml.cli import main
from lowcodeml.portable import PipelineError


class Model:
    """A model that always tells the true chance."""

    forecasts = False

    def __init__(self, **spec):
        self.spec = {"task": "classification", "classes": ["no", "yes"], "threshold": 0.5, **spec}


def day(rng, rows, rate, share, wrong=1.0, by_chance=False):
    """The answers of a day, and the outcomes of a share of them: all "yes" first, or picked at random."""
    middle = np.log(rate / (1 - rate)) * 1.15
    said = 1 / (1 + np.exp(-(middle + 1.3 * rng.normal(size=rows))))
    real = (rng.random(rows) < np.clip(said * wrong, 0, 1)).astype(float)
    order = rng.permutation(rows) if by_chance else np.lexsort((rng.random(rows), -real))
    known = np.zeros(rows, dtype=bool)
    known[order[: round(share * rows)]] = True
    lines = pl.DataFrame({"a": said, "real": real}).with_columns(pl.all().cast(pl.String))
    return said, real, lines.with_columns(real=pl.when(pl.Series(known)).then("real"))


def usual(rate, metric):
    said, real, _ = day(np.random.default_rng(0), 400_000, rate, 1)
    return core.score_metrics(real, said, "classification")[metric]


@pytest.mark.parametrize("rate", [0.03, 0.14, 0.47])
@pytest.mark.parametrize("metric", ["log_loss", "brier"])
def test_a_perfect_model_is_not_called_worse_while_outcomes_arrive(rate, metric):
    rng, expected = np.random.default_rng(int(rate * 100)), usual(rate, metric)
    for share in (0.2, 0.5, 0.8, 0.95, 1):
        said = [
            watch._accuracy(Model(), day(rng, 1000, rate, share)[2], metric, expected)["verdict"]
            for _ in range(40)
        ]
        assert said.count("worse") <= 4  # 5% are 2 of 40
        assert (said.count("ok") == 0) == (share < 0.95)


def test_a_model_that_got_worse_is_found_on_the_first_complete_day():
    rng, expected = np.random.default_rng(3), usual(0.14, "log_loss")
    found = [
        watch._accuracy(Model(), day(rng, 1000, 0.14, 1, wrong=2)[2], "log_loss", expected) for _ in range(20)
    ]
    assert sum(f["verdict"] == "worse" for f in found) >= 18


def test_a_random_sample_has_a_verdict_from_30_outcomes():
    rng, expected = np.random.default_rng(4), usual(0.14, "log_loss")
    said = [
        watch._accuracy(
            Model(), day(rng, 1000, 0.14, 0.05, by_chance=True)[2], "log_loss", expected, "random"
        )
        for _ in range(40)
    ]
    assert all(f["verdict"] for f in said)
    assert sum(f["verdict"] == "worse" for f in said) <= 6
    few = watch._accuracy(
        Model(), day(rng, 1000, 0.14, 0.029, by_chance=True)[2], "log_loss", expected, "random"
    )
    assert (few["verdict"], few["why"]) == (None, "few")


def test_scores_that_are_no_average_wait_for_every_outcome():
    rng = np.random.default_rng(5)
    for share, verdict, why in ((0.99, None, "all"), (1, "ok", None)):
        found = watch._accuracy(Model(), day(rng, 1000, 0.3, share)[2], "roc_auc", 0.6)
        assert (found["verdict"], found["why"]) == (verdict, why)


def test_the_best_missing_outcome():
    """Tried against every possible outcome, for each kind of score."""
    said = np.linspace(0.01, 0.99, 25)
    costs = {"missed": 4.0, "false_alarm": 1.0, "found": -2.0, "cleared": 0.0}
    own = {"mine": {"kind": "costs", "costs": costs, "better": "lower"}}
    for metric, spec in (
        ("log_loss", {}),
        ("brier", {}),
        ("accuracy", {"threshold": 0.2}),
        ("mine", {"metrics": own}),
    ):
        model = Model(**spec)
        best = watch._best_outcomes(said, metric, model.spec)
        for i in range(len(said)):
            one = [
                watch._with_range(model, metric, said[[i]], np.array([real]), None)["score"]
                for real in (0.0, 1.0)
            ]
            wanted = max(one) if metric == "accuracy" else min(one)
            assert one[int(best[i])] == wanted
    numbers = np.array([-2.0, 0.0, 3.0])
    assert watch._best_outcomes(numbers, "rmse", {"task": "regression"}).tolist() == [-2, 0, 3]
    assert watch._best_outcomes(numbers, "poisson", {"task": "regression"}).tolist() == [0, 0, 3]


def record(p, tmp_path, monkeypatch, rows=3000):
    """A day with answers of a good model, on which the "yes" are known first."""
    on_day(monkeypatch, 0)
    frame = newcomers(rows, 21, 10_000)
    use(p, tmp_path, frame)
    order = frame.select("id", "left").sort(pl.col("left") == "no", maintain_order=True)
    return order


def tell(p, tmp_path, frame):
    frame.write_csv(tmp_path / "truth.csv")
    return p.add_outcomes("churn@1", tmp_path / "truth.csv")


def test_no_verdict_first_and_then_ok(churn, tmp_path, monkeypatch, capsys):  # noqa: F811
    truth = record(churn, tmp_path, monkeypatch)
    assert tell(
        churn, tmp_path, pl.concat([truth.head(1541), pl.DataFrame({"id": [5], "left": ["no"]})])
    ) == {
        "added": 1541,
        "not_answered": 1,
        "model": "churn@1",
    }
    live = churn.live_use("churn@1")
    assert live["accuracy"] is None
    assert live["waiting"]["words"].startswith(
        "No verdict yet: 1,541 of 3,000 outcomes since 2026-03-02 are known."
    )
    assert live["question"] is None  # it is still the same day
    main(["live", "-p", str(churn.store.path), "--model", "churn@1"])
    assert "No verdict yet: 1,541 of 3,000" in capsys.readouterr().out
    tell(churn, tmp_path, truth)
    live = churn.live_use("churn@1")
    assert live["accuracy"]["status"] == "ok"
    assert live["waiting"] is None


def test_silence_is_asked_about_and_can_mean_no(churn, tmp_path, monkeypatch, capsys):  # noqa: F811
    truth, at = record(churn, tmp_path, monkeypatch), ["-p", str(churn.store.path), "--model", "churn@1"]
    on_day(monkeypatch, 40)
    assert churn.live_use("churn@1")["question"] is None  # nobody has started to send outcomes
    monkeypatch.setattr(watch.time, "time", lambda: (DAY + timedelta(days=3)).timestamp())
    monkeypatch.setattr(watch, "clock", lambda: (DAY + timedelta(days=20)).timestamp())
    yes = truth.filter(pl.col("left") == "yes")
    tell(churn, tmp_path, yes)
    assert churn.live_use("churn@1")["question"] is None  # news less than 30 days ago
    monkeypatch.setattr(watch, "clock", lambda: (DAY + timedelta(days=34)).timestamp())
    asked = churn.live_use("churn@1")["question"]
    assert (asked["known"], asked["rows"], asked["since"]) == (yes.height, 3000, "2026-03-05")
    assert "Did it not happen for the others" in asked["words"]

    assert main(["live", *at, "--arrive", "all", "--silence", "no", "--after", "30"]) == 0
    assert f"{3000 - yes.height:,} rows without news count as 'no'" in capsys.readouterr().out
    live = churn.live_use("churn@1")
    assert (live["accuracy"]["status"], live["silent"], live["known"]) == (
        "ok",
        3000 - yes.height,
        yes.height,
    )
    assert churn.store.manifest()["live"]["churn"] == {"arrive": "all", "silence": "no", "after": 30}
    churn.outcomes_arrive("churn", after=60)
    assert churn.live_use("churn@1")["accuracy"] is None  # it is too early to call it silence
    churn.outcomes_arrive("churn", silence="unknown", after=30)
    live = churn.live_use("churn@1")
    assert (live["accuracy"], live["question"], live["silent"]) == (None, None, 0)


def test_only_some_rows_never_give_a_verdict(churn, tmp_path, monkeypatch):  # noqa: F811
    tell(churn, tmp_path, record(churn, tmp_path, monkeypatch))
    churn.outcomes_arrive("churn@1", arrive="some")
    live = churn.live_use("churn@1")
    assert live["accuracy"] is None
    assert live["periods"][0]["score"] is not None
    assert "holds only for these rows" in live["waiting"]["words"]


def test_what_cannot_be_chosen(churn, tmp_path):  # noqa: F811
    for wrong in ({"arrive": "never"}, {"silence": "yes"}, {"after": 0}, {"after": 731}, {"after": True}):
        with pytest.raises(PipelineError, match="must be"):
            churn.outcomes_arrive("churn", **wrong)
    p = start_medals(tmp_path, medals())
    p.split("medals")
    p.register(p.train("logistic"), "medal")
    with pytest.raises(PipelineError, match="yes or no"):
        p.outcomes_arrive("medal", silence="no")
    assert p.outcomes_arrive("medal", arrive="random")["arrive"] == "random"


def test_numbers_wait_too(tmp_path, monkeypatch):
    """For numbers, the best missing outcome is one without error."""
    p = lc.create(tmp_path / "money", task="regression")
    frame = newcomers(500, 1, 0).with_columns(owed=pl.col("income") * 2 + pl.col("age").fill_null(45))
    frame.write_csv(tmp_path / "people.csv")
    p.add(tmp_path / "people.csv")
    p.roles("people", owed="target", id="id", day="ignore", left="ignore")
    p.split("people")
    p.register(p.train("ridge", metric="rmse"), "owed")
    on_day(monkeypatch, 0)
    later = newcomers(1000, 2, 5000).with_columns(
        owed=pl.col("income") * 2 + pl.col("age").fill_null(45) + 300
    )
    use(p, tmp_path, later, "owed")
    told = later.select("id", "owed")
    for share, status in ((0.5, "warning"), (1, "warning")):  # far off, whatever the others are
        told.head(round(share * 1000)).write_csv(tmp_path / "truth.csv")
        p.add_outcomes("owed@1", tmp_path / "truth.csv")
        assert p.live_use("owed@1")["accuracy"]["status"] == status


def test_the_service_matches_answers_it_gave_before(churn, tmp_path):  # noqa: F811
    folder = tmp_path / "record"
    folder.mkdir()
    file, seen = folder / "answers-2026-03-02-aa.jsonl", watch.Answered()
    line = lambda key: json.dumps({"k": key, "at": "2026-03-02", "t": 1.0, "a": "0.5"}) + "\n"  # noqa: E731
    file.write_text(line("one") + line("two")[:20])
    assert seen.among(folder, ["one", "two"]) == {"one"}
    file.write_text(line("one") + line("two"))
    assert seen.among(folder, ["one", "two", "three"]) == {"one", "two"}
