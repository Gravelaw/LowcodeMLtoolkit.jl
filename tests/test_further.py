"""Going on from an earlier training: any trial of a run on its own, and a search that was ended or cut off."""

import json

import pytest
from test_forecasting import shops
from test_forecasting import start as start_forecast
from test_target import amounts
from test_trust import BOOSTED, project

import lowcodeml as lc
from lowcodeml import (
    PipelineError,
    folds,
    further,
    kept,
    methods,
    pack,
    renewal,
    report,
    summary,
    training,
    tuning,
)
from lowcodeml.cli import main

SMALL = {"n_estimators": {"from": 10, "to": 40}, "num_leaves": {"from": 3, "to": 15}}
KINDS = ["logistic", "lightgbm", "random_forest"]


class Cut(Exception):
    """The computer goes off."""


def cut_after(monkeypatch, count):
    """End everything by force once so many trials are written down."""
    add, done = kept.Kept.add, []

    def once(self, entry, *more):
        add(self, entry, *more)
        done.append(entry["trial"])
        if len(done) == count:
            raise Cut

    monkeypatch.setattr(kept.Kept, "add", once)
    return add


def tried(run):
    return [(t.get("model"), t["params"], t.get("prep"), t.get("folds")) for t in run["trials"]]


def unfinished(project):
    (one,) = kept.unfinished(project.store)
    return one["file"]


@pytest.mark.parametrize("stop", [None, True])
def test_a_search_that_was_cut_off_ends_like_one_without_a_break(split, monkeypatch, stop):
    if stop:
        monkeypatch.setattr(training, "SMALL_TABLE", 100)
    wanted = {"trials": 24, "models": KINDS, "stop_weak": stop}
    whole = split.tune(**wanted)
    if stop:
        assert any("first_fold" in t for t in whole["trials"])
    add = cut_after(monkeypatch, 11)
    with pytest.raises(Cut):
        split.tune(**wanted)
    monkeypatch.setattr(kept.Kept, "add", add)
    path = unfinished(split)
    assert "11 trials" in kept.unfinished(split.store)[0]["said"] or stop
    fitted = []
    fit = folds._fit
    monkeypatch.setattr(folds, "_fit", lambda df, spec, *a: fitted.append(spec) or fit(df, spec, *a))
    monkeypatch.setattr(folds, "_workers", lambda *_: 1)
    more = split.tune(continue_from=path)
    assert tried(more) == tried(whole)
    assert (more["best_trial"], more["model"], more["summary"]) == (
        whole["best_trial"],
        whole["model"],
        whole["summary"],
    )
    assert more["tuning"]["kinds"] == whole["tuning"]["kinds"]
    assert more["tuning"]["said"] == whole["tuning"]["said"]
    assert len(fitted) <= (24 - 11 + 1) * 5  # nothing is trained twice, except the best trial
    assert more["continues"] == {"file": further.Path(path).name, "trials": 11, "more": 13, "left_out": 0}
    assert not kept.unfinished(split.store)


def test_more_trials_for_a_search_that_was_finished(split):
    first = split.tune(trials=8, models=KINDS[:2])
    assert all(len(t["folds"]) == 5 for t in first["trials"])
    more = split.tune(continue_from=first, trials=8)
    whole = split.tune(trials=16, models=KINDS[:2])
    assert tried(more)[:8] == tried(first)
    assert len(more["trials"]) == 16
    assert more["continues"] == {"run": first["id"], "trials": 8, "more": 8, "left_out": 0}
    assert f"Continues run {int(first['id'])}: 8 trials from there, 8 new." in more["notes"]
    assert whole["tuning"]["ended"] == more["tuning"]["ended"] == "trials"
    third = split.tune(continue_from=more, trials=1)
    assert len(third["trials"]) == 17
    usual = further.go_on(split.store, first["id"])
    assert usual["search"]["trials"] == 8 + further.MORE


def test_rounds_that_the_clock_made_are_read_from_the_file(split, monkeypatch):
    sizes = iter([8, 8, 5])

    def by_clock(self, enough=None):
        size = next(sizes, 0)
        if not size:
            return []
        first = [] if self.count else [self._standard(k) for k in self.kinds]
        return first + self._more(self.kinds, size - len(first))

    with monkeypatch.context() as clock:
        clock.setattr(tuning.Search, "_next", by_clock)
        run = split.tune("lightgbm", space=SMALL, trials=40)
    assert [len(r["trials"]) for r in run["path"]["rounds"]] == [8, 8, 5]
    more = split.tune(continue_from=run["id"], trials=3)
    assert tried(more)[:21] == tried(run)
    assert [len(r["trials"]) for r in more["path"]["rounds"]] == [8, 8, 5, 3]


def test_other_values_to_try(split):
    run = split.tune("lightgbm", trials=12, space=SMALL)
    narrow = {**SMALL, "num_leaves": {"from": 3, "to": 8}}
    more = split.tune(continue_from=run["id"], trials=4, space=narrow)
    old = [t for t in run["trials"][1:] if t["params"]["num_leaves"] > 8]
    assert old
    assert more["continues"]["left_out"] == len(old)
    assert any("lie outside" in n or "lies outside" in n for n in more["notes"])
    assert all(t["params"]["num_leaves"] <= 8 for t in more["trials"][1:])
    assert len({t["trial"] for t in more["trials"]}) == len(more["trials"]) == 12 - len(old) + 4
    again_ = split.tune(continue_from=more["id"], trials=2)
    assert len(again_["trials"]) == len(more["trials"]) + 2


def test_what_does_not_fit_is_refused(split, monkeypatch):
    single = split.train("logistic")
    run = split.tune("lightgbm", trials=3, space=SMALL)
    for options, words in [
        ({"continue_from": single}, "was no search"),
        ({"continue_from": run, "metric": "roc_auc"}, "metric cannot be given"),
        ({"continue_from": run, "trials": 0}, "whole number from 1"),
        ({"continue_from": run, "trials": 199}, "197 more"),
        ({"continue_from": run, "minutes": 0}, "above 0"),
        ({"continue_from": run, "stack": True}, "keeps its stack"),
        ({"continue_from": "nothing.jsonl"}, "not found"),
    ]:
        with pytest.raises(PipelineError, match=words):
            split.tune(**options)
    fit = training.core.fit_fold

    def otherwise(df, spec, number, state=None):
        found = fit(df, spec, number, state)
        return {**found, "answers": found["answers"] * 0.99}

    monkeypatch.setattr(training.core, "fit_fold", otherwise)
    monkeypatch.setattr(folds, "_workers", lambda *_: 1)
    with pytest.raises(PipelineError, match="cannot be compared"):
        split.tune(continue_from=run, trials=1)
    path = split.store.path / "runs" / run["id"] / "run.json"
    other = json.loads(path.read_text("utf-8"))
    other["environment"]["platform"] = "somewhere"
    path.write_text(json.dumps(other), "utf-8")
    assert any("another device" in n for n in split.tune(continue_from=run, trials=1)["notes"])


def test_any_trial_becomes_a_model_of_its_own(split):
    run = split.tune(
        "lightgbm",
        trials=6,
        space={**SMALL, "prep.bins": [0, 4]},
        threshold="best_f1",
        features=["age", "city"],
    )
    number = next(t["trial"] for t in run["trials"][::-1] if t["trial"] != run["best_trial"])
    one = split.train(from_trial=(run["id"], number))
    trial = run["trials"][number - 1]
    assert one["trials"][0]["folds"] == pytest.approx(trial["folds"], abs=1e-9)
    assert one["spec"]["params"] == trial["params"]
    assert one["spec"]["prep"]["bins"] == trial["prep"]["bins"]
    assert one["spec"]["features"] == ["age", "city"]
    assert one["threshold_rule"] == "best_f1"
    assert one["picked"] == {"run": run["id"], "trial": number, "of": 6}
    assert (
        one["label"] == f"{training.core.MODELS['lightgbm']['label']}, trial {number} of run {int(run['id'])}"
    )
    assert "picked from 6 trials" in one["notes"][0]
    grid = split.tune("logistic", grid={"C": [0.01, 1.0], "prep.outliers": ["keep", "iqr"]})
    one = split.train(from_trial=f"{grid['id']}:4")
    assert one["trials"][0]["folds"] == pytest.approx(grid["trials"][3]["folds"], abs=1e-9)
    with pytest.raises(PipelineError, match="no trial 9"):
        split.train(from_trial=(grid["id"], 9))
    with pytest.raises(PipelineError, match="seed cannot be given"):
        split.train(from_trial=(grid["id"], 1), seed=3)


def test_a_run_from_before_can_give_its_trials_too(split):
    run = split.tune("logistic", grid={"C": [0.01, 1.0]})
    path = split.store.path / "runs" / run["id"] / "run.json"
    old = json.loads(path.read_text("utf-8"))
    del old["asked"]
    for t in old["trials"]:
        del t["folds"]
    path.write_text(json.dumps(old), "utf-8")
    one = split.train(from_trial=(run["id"], 2))
    assert len(one["notes"][0]) and not any("there and" in n for n in one["notes"])
    assert one["summary"]["log_loss"]["mean"] == pytest.approx(run["trials"][1]["mean"], abs=1e-9)
    search = split.tune("lightgbm", trials=3, space=SMALL)
    path = split.store.path / "runs" / search["id"] / "run.json"
    old = json.loads(path.read_text("utf-8"))
    del old["path"]
    path.write_text(json.dumps(old), "utf-8")
    with pytest.raises(PipelineError, match="older version"):
        split.tune(continue_from=search)


def test_a_trial_that_was_stopped_is_no_model(split, monkeypatch):
    monkeypatch.setattr(training, "SMALL_TABLE", 100)
    run = split.tune("logistic", grid={"C": [1e-6, 1e-5, 0.1, 1.0, 2.0]}, stop_weak=True)
    out = next(t["trial"] for t in run["trials"] if t["mean"] is None)
    with pytest.raises(PipelineError, match="stopped after its first fold"):
        split.train(from_trial=(run["id"], out))


def test_the_hint_names_a_fast_trial_that_is_about_as_good():
    run = {"metric": "rmse", "best_trial": 1, "folds": [{}] * 5, "spec": {"task": "regression"}}
    trial = {"mean": 10.0, "sd": 2.0, "seconds": 60.0}
    others = [
        {"trial": 1, **trial},
        {"trial": 2, **trial, "mean": 10.8, "seconds": 10.0},  # within 2 / sqrt(5)
        {"trial": 3, **trial, "mean": 10.95, "seconds": 1.0},  # outside
        {"trial": 4, **trial, "mean": 10.1, "seconds": 29.0},
        {"trial": 5, "mean": None, "sd": None, "seconds": 0.1},
    ]
    found = tuning.quicker({**run, "trials": others})
    assert found["trial"] == 2
    assert found["said"] == "Trial 2 is about as good and 6 times as fast."
    assert tuning.quicker({**run, "trials": others[:1] + others[2:3]}) is None
    assert tuning.quicker({**run, "folds": [{}] * 2, "trials": others}) is None
    assert tuning.quicker({**run, "trials": [others[0], {**others[1], "seconds": 31.0}]}) is None


def test_forecasts_go_on_and_give_their_trials(tmp_path, monkeypatch):
    p = start_forecast(tmp_path, shops())
    p.split("sales", horizon=4, folds=3)
    whole = p.tune("ridge", trials=9)
    add = cut_after(monkeypatch, 3)
    with pytest.raises(Cut):
        p.tune("ridge", trials=9)
    monkeypatch.setattr(kept.Kept, "add", add)
    more = p.tune(continue_from=unfinished(p))
    assert tried(more) == tried(whole)
    assert more["best_trial"] == whole["best_trial"]
    assert more["summary"] == whole["summary"]
    assert len(p.tune(continue_from=whole, trials=2)["trials"]) == 11
    number = 2 if whole["best_trial"] != 2 else 3
    one = p.train(from_trial=(whole["id"], number))
    assert one["trials"][0]["folds"] == pytest.approx(whole["trials"][number - 1]["folds"], abs=1e-9)


def test_on_the_command_line(split, monkeypatch, capsys):
    folder = str(split.store.path)
    add = cut_after(monkeypatch, 4)
    with pytest.raises(Cut):
        main(["train", "lightgbm", "-p", folder, "--trials", "6", "--range", "num_leaves=3..15"])
    monkeypatch.setattr(kept.Kept, "add", add)
    capsys.readouterr()
    assert main(["runs", "-p", folder]) == 0
    said = capsys.readouterr().err
    name = further.Path(unfinished(split)).name
    assert f"ithax-ml train --continue {name}" in said
    assert main(["train", "-p", folder, "--continue", name, "--json"]) == 0
    run = json.loads(capsys.readouterr().out)
    assert len(run["trials"]) == 6
    assert main(["train", "-p", folder, "--from-trial", f"{run['id']}:1", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["picked"]["trial"] == 1
    assert main(["train", "-p", folder]) == 2


def test_the_first_ctrl_c_keeps_the_best(split, monkeypatch):
    from lowcodeml import cli

    add, seen = kept.Kept.add, []

    def add_and_press(self, *a):
        add(self, *a)
        seen.append(1)
        if len(seen) == 3:
            cli.signal.raise_signal(cli.signal.SIGINT)

    monkeypatch.setattr(kept.Kept, "add", add_and_press)
    folder = str(split.store.path)
    assert main(["train", "lightgbm", "-p", folder, "--trials", "30", "--range", "num_leaves=3..15"]) == 0
    run = split.runs()[-1]
    assert run["tuning"]["ended"] == "stopped"
    assert len(run["trials"]) == 8


@pytest.mark.parametrize("model", BOOSTED)
def test_the_scale_of_the_target_comes_along(tmp_path, model):
    shop = project(tmp_path, amounts().drop("w"), "regression", "price")
    run = shop.tune(model, grid={"max_depth": [2, 3], "target.scale": ["none", "log"]})
    for number in range(1, 5):
        one = shop.train(from_trial=(run["id"], number))
        assert one["trials"][0]["folds"] == pytest.approx(run["trials"][number - 1]["folds"], abs=1e-9)


def test_nothing_is_left_behind_after_two_stops(split, monkeypatch):
    add = cut_after(monkeypatch, 3)
    with pytest.raises(Cut):
        split.tune("logistic", trials=10)
    first = unfinished(split)
    monkeypatch.setattr(kept.Kept, "add", add)
    cut_after(monkeypatch, 5)  # three of them are the old ones
    with pytest.raises(Cut):
        split.train(continue_from=first)
    monkeypatch.setattr(kept.Kept, "add", add)
    (second,) = {one["file"] for one in kept.unfinished(split.store)} - {first}
    run = split.train(continue_from=second)
    assert len(run["trials"]) == 10
    assert not list((split.store.path / kept.FOLDER).iterdir())


@pytest.mark.parametrize("limit", [{}, {"minutes": 30}])
def test_a_search_that_was_cut_off_at_the_very_end_only_trains_the_best(split, monkeypatch, limit):
    limit = {"trials": 5, **limit}
    whole = split.tune("logistic", **limit)
    add = cut_after(monkeypatch, 5)
    with pytest.raises(Cut):
        split.tune("logistic", **limit)
    monkeypatch.setattr(kept.Kept, "add", add)
    run = split.train(continue_from=unfinished(split))
    assert tried(run) == tried(whole) and run["best_trial"] == whole["best_trial"]
    assert run["tuning"]["asked"]["minutes"] == whole["tuning"]["asked"]["minutes"]


def test_a_search_goes_on_until_everything_was_tried(split):
    space = {"num_leaves": [3, 5, 7], "learning_rate": [0.05, 0.1, 0.2], "min_child_samples": [5, 10]}
    run = split.tune("lightgbm", trials=12, space=space)
    assert len(run["trials"]) == 12
    more = split.train(continue_from=run["id"], search={"trials": 20})
    ways = {tuple(t["params"][k] for k in space) for t in more["trials"][1:]}
    assert len(ways) == 18 and any("nothing new was left" in n for n in more["notes"])


def test_a_trial_keeps_the_average_that_its_run_asked_for(split):
    run = split.train("lightgbm", grid={"num_leaves": [3, 7]}, seeds=3)
    one = split.train(from_trial=(run["id"], run["best_trial"]))
    assert one["averaged"] == run["averaged"] and one["summary"] == run["summary"]
    assert any("An average of 3 models" in n for n in one["notes"])


def test_forecasts_put_together_go_on_too(tmp_path, monkeypatch):
    p = start_forecast(tmp_path, shops())
    p.split("sales", horizon=4, folds=3)
    limits = {"trials": 8, "models": ["ets", "last_value", "lightgbm"], "stack": True}
    whole = p.tune(**limits)
    assert whole["trials"][-1]["model"] == "average"
    add = cut_after(monkeypatch, 5)
    with pytest.raises(Cut):
        p.tune(**limits)
    monkeypatch.setattr(kept.Kept, "add", add)
    assert tried(p.train(continue_from=unfinished(p))) == tried(whole)
    more = p.train(continue_from=whole["id"], search={"trials": 2})
    assert sum(t["model"] == "average" for t in more["trials"]) == 1


def test_a_run_whose_settings_came_out_of_a_search_says_so_everywhere(split):
    split.train("lightgbm", search={"trials": 3}, params={"n_estimators": 15}, threads=1)
    split.train(from_trial=(1, 2))
    split.train("logistic")
    more = split.train(continue_from=1, search={"trials": 2})
    [note] = [n for n in more["notes"] if n.startswith("Continues run 1")]
    assert summary._weight(note) == "know"
    split.split("people", seed=5)
    came = {"run": "0001", "of": 3}
    for run in ("0001", "0002"):  # the winner, and a trial that was picked by hand
        old = training.get_run(split.store, run)
        made = training.get_run(split.store, renewal.training_again(split.store, old))
        assert made["settings_from"] == came and further.chosen_in(made) == came
        [note] = [n for n in made["notes"] if "chosen among the 3 trials of run 1" in n]
        assert summary._weight(note) == "know"
        assert methods._tuned(made) == [note] == methods._tuned(training.get_run(split.store, "0002"))
    alone = training.get_run(split.store, "0003")
    made = training.get_run(split.store, renewal.training_again(split.store, alone))
    assert "settings_from" not in made and methods._tuned(made) == ["Its settings were not searched for."]


def test_the_report_shows_the_simple_guess_as_a_number(split):
    for model in ("logistic", "lightgbm"):
        split.train(model)
    found = report._scores(split.store, split.compare(1, 2))
    assert all(isinstance(r["simple"], float) for r in found["rows"])


def test_a_forecast_that_is_made_again_says_that_a_search_chose_its_settings(tmp_path):
    p = start_forecast(tmp_path, shops())
    p.split("sales", horizon=4, folds=3)
    old = p.tune("ridge", trials=3)
    p.split("sales", horizon=3, folds=3)
    made = training.get_run(p.store, renewal.training_again(p.store, old))
    assert made["settings_from"] == {"run": old["id"], "of": len(old["trials"])}
    assert any(n.startswith("Its settings were chosen among") for n in made["notes"])


def test_equal_settings_from_a_search_and_by_hand_stay_two_runs(split):
    split.train("logistic", grid={"C": [0.5, 1.0]})
    winner = training.get_run(split.store, "0001")
    split.train("logistic", params=winner["spec"]["params"])
    split.split("people", seed=5)
    found, by_hand = (
        renewal.training_again(split.store, training.get_run(split.store, r)) for r in ("0001", "0002")
    )
    assert found != by_hand
    for run, came in ((found, {"run": "0001", "of": 2}), (by_hand, None)):
        assert further.chosen_in(training.get_run(split.store, run)) == came
    assert renewal.training_again(split.store, winner) == found  # it is there already


def test_a_report_that_is_repeated_elsewhere_knows_where_settings_came_from(split, csv, tmp_path):
    winner = split.train("logistic", grid={"C": [0.5, 1.0]})
    split.train(from_trial=(1, 3 - winner["best_trial"]))
    split.train("lightgbm", params={"n_estimators": 10})
    for run in (1, 2, 3):
        split.add_to_report(f"Run {run}", "summary", run=run)
    split.report().pack(tmp_path / "pack")
    pack.repeat(tmp_path / "pack", csv.parent, tmp_path / "there")
    store = lc.open(tmp_path / "there").store
    runs = [training.get_run(store, r["id"]) for r in training.list_runs(store)]
    said = [methods._tuned(r)[0] for r in runs if r["split"] != "of the pack"]
    chosen = "among the 2 trials of run 1 in the project that the report came from"
    assert [chosen in s for s in said].count(True) == 2 and said.count(
        "Its settings were not searched for."
    ) == 1
