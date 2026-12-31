"""The same row is asked about again, such as every customer each month: each outcome goes to its own question."""

import json
import os
from datetime import timedelta

import numpy as np
import polars as pl
import pytest
from fastapi.testclient import TestClient
from test_watch import DAY, churn, folder, newcomers, on_day, use  # noqa: F401

from lowcodeml import collected, data, record_keys, registry, store_files, training, watch
from lowcodeml.cli import main
from lowcodeml.portable import PipelineError
from lowcodeml.scoring import Scorer, score_file
from lowcodeml.serve import create_app
from lowcodeml.stream import FileSource, JsonlSink, StdinSource, run_stream

JANUARY, FEBRUARY = (DAY.date().isoformat(), (DAY + timedelta(days=31)).date().isoformat())


def customers(seed: int, rows=400) -> pl.DataFrame:
    """The same customers, with other values in each month and an outcome that belongs to it."""
    return newcomers(rows, seed, 1000)


def tell(p, tmp_path, frame, **how) -> dict:
    frame.select("id", "left", *(c for c in frame.columns if c == "asked")).write_csv(tmp_path / "told.csv")
    return p.add_outcomes("churn@1", tmp_path / "told.csv", **how)


def heard(p) -> pl.DataFrame:
    """The recorded answers with the day they were given on and what is known to have happened."""
    return watch.with_silence(p.store, "churn", folder(p))


@pytest.fixture
def two_months(churn, tmp_path, monkeypatch):  # noqa: F811
    january, february = customers(1), customers(2)
    on_day(monkeypatch, 0)
    use(churn, tmp_path, january)
    on_day(monkeypatch, 20)
    assert tell(churn, tmp_path, january)["added"] == 400
    before = churn.live_use("churn@1")["accuracy"]
    on_day(monkeypatch, 31)
    use(churn, tmp_path, february)
    return churn, january, february, before


def test_asking_again_changes_nothing_that_was_known(two_months, tmp_path, monkeypatch):
    p, _, february, before = two_months
    found = p.live_use("churn@1")
    assert found["accuracy"]["score"] == before["score"] and found["asked_again"] is None
    lines = heard(p)
    assert lines.height == 800 and lines.filter(pl.col("at") == FEBRUARY)["real"].null_count() == 400

    on_day(monkeypatch, 50)
    with pytest.raises(PipelineError, match=r"None of the 400 outcomes was used.*day of the question"):
        tell(p, tmp_path, february)
    assert heard(p)["real"].count() == 400
    assert tell(p, tmp_path, february, asked_on=FEBRUARY)["added"] == 400
    lines = heard(p).filter(pl.col("at") == FEBRUARY)
    right = february.select(k=record_keys.sealed(record_keys.plain(february["id"]), _secret(p)), y="left")
    both = lines.join(right, on="k").select(pl.col("real").cast(pl.Float64) == (pl.col("y") == "yes"))
    assert both.height == 400 and both.to_series().all()


def _secret(p) -> bytes:
    return record_keys.of(watch.live_folder(folder(p)))[0]


def test_the_day_is_a_column_and_goes_to_the_last_question_before_it(two_months, tmp_path, monkeypatch):
    p, january, february, _ = two_months
    on_day(monkeypatch, 50)
    # Written down at the end of the month, some days after the question.
    both = pl.concat(
        [
            january.head(50).with_columns(asked=pl.lit("2026-03-31")),
            february.head(100).with_columns(asked=pl.lit("2026-04-30")),
            february.tail(3).with_columns(asked=pl.lit("2026-01-31")),  # nobody had asked yet
        ]
    )
    done = tell(p, tmp_path, both, asked_on="asked")
    assert (done["added"], done["not_answered"]) == (150, 3)
    assert heard(p).filter(pl.col("at") == FEBRUARY)["real"].count() == 100
    for wrong, words in (("when", "neither a column"), ("2026-13-01", "neither a column")):
        with pytest.raises(PipelineError, match=words):
            tell(p, tmp_path, both, asked_on=wrong)
    with pytest.raises(PipelineError, match="that are no day"):
        tell(p, tmp_path, both.with_columns(asked=pl.lit("soon")), asked_on="asked")


def test_what_cannot_be_placed_is_no_silence(two_months, tmp_path, monkeypatch):
    """One of the outcomes belongs to a customer who was asked about once, so the others are only counted."""
    p, _, february, _ = two_months
    new = newcomers(5, 3, 9000)
    use(p, tmp_path, new)
    on_day(monkeypatch, 90)
    done = tell(p, tmp_path, pl.concat([february.head(100), new]))
    assert (done["added"], done["asked_again"]) == (5, 100) and "100 outcomes were not used" in done["note"]
    on_day(monkeypatch, 130)
    p.outcomes_arrive("churn", silence="no", after=20)
    lines = heard(p).filter(pl.col("at") == FEBRUARY)
    assert lines["real"].count() == 305 and lines["unclear"].sum() == 100
    assert "100 answers have no outcome yet" in p.live_use("churn@1")["asked_again"]
    assert tell(p, tmp_path, february.head(100), asked_on=FEBRUARY)["added"] == 100
    assert p.live_use("churn@1")["asked_again"] is None


def test_a_script_that_ran_twice_on_a_day_counts_once(churn, tmp_path, monkeypatch):  # noqa: F811
    on_day(monkeypatch, 0)
    use(churn, tmp_path, customers(1))
    use(churn, tmp_path, customers(1))
    on_day(monkeypatch, 3)
    assert tell(churn, tmp_path, customers(1))["added"] == 400
    lines = heard(churn)
    assert lines.height == 400 and lines["real"].null_count() == 0
    assert tell(churn, tmp_path, customers(5))["added"] == 400  # sent again: the later one counts
    known = heard(churn)["real"].cast(pl.Float64).sum()
    assert known == (customers(5)["left"] == "yes").sum()


def test_another_version_that_answered_in_between_is_seen(two_months, tmp_path, monkeypatch):
    p, *_ = two_months
    p.register(p.train("logistic", params={"C": 0.2}), "churn")
    on_day(monkeypatch, 60)
    third = customers(3)
    third.write_parquet(tmp_path / "in.parquet")
    path = p.store.path / "models" / "churn" / "0002"
    with watch.recorder_for(path, None) as recorder:
        score_file(Scorer(path), tmp_path / "in.parquet", tmp_path / "out.csv", recorder=recorder)
    on_day(monkeypatch, 70)
    third.select("id", "left").write_csv(tmp_path / "told.csv")
    with pytest.raises(PipelineError, match="several days"):
        p.add_outcomes("churn@2", tmp_path / "told.csv")
    assert p.add_outcomes("churn@2", tmp_path / "told.csv", asked_on="2026-05-01")["added"] == 400
    assert heard(p).filter(pl.col("at") == FEBRUARY)["real"].count() == 0


def test_the_service_asks_for_the_day(churn, tmp_path, monkeypatch):  # noqa: F811
    path, record = folder(churn), tmp_path / "record"
    rows = customers(1, 3).drop("left").to_dicts()
    with TestClient(create_app(path, watch=record)) as client:
        on_day(monkeypatch, 0)
        client.post("/v1/predict", json={"rows": rows})
        told = lambda n, **more: {"outcomes": [{"id": rows[n]["id"], "actual": "yes", **more}]}  # noqa: E731
        assert client.post("/v1/outcomes", json=told(0)).json()["matched"] == 1
        on_day(monkeypatch, 31)
        client.post("/v1/predict", json={"rows": rows[:2]})
        said = client.post("/v1/outcomes", json=told(1)).json()
        assert (said["matched"], said["unknown"], said["asked_again"]) == (0, 0, 1)
        assert "day of the question" in said["warnings"][0]
        assert client.post("/v1/outcomes", json=told(1, asked_on=JANUARY)).json()["matched"] == 1
        assert client.post("/v1/outcomes", json=told(2)).json()["matched"] == 1  # asked once
        assert client.post("/v1/outcomes", json=told(2, asked_on="2026-01-31")).json()["unknown"] == 1
        assert client.post("/v1/outcomes", json=told(1, asked_on="soon")).status_code == 422
    assert len(list(record.glob("outcomes-*.jsonl"))) == 2  # one file for each day, not for each call
    lines = watch._matched(record, registry.OpenBundle(path).scorer.spec)
    assert lines.filter(pl.col("real").is_not_null())["at"].to_list() == [JANUARY] * 3


def test_many_small_files_of_finished_days_become_one(two_months, tmp_path, monkeypatch):
    p, *_ = two_months
    home = watch.live_folder(folder(p))
    [file] = home.glob("outcomes-*.jsonl")
    lines, stamp = file.read_text().splitlines(keepends=True), int(DAY.timestamp() * 1e9)
    file.unlink()
    for i, line in enumerate(lines):
        (home / f"outcomes-{stamp + i:016x}{i:08x}.jsonl").write_text(line)
    before = heard(p)["real"].count()
    assert before == 400 and len(list(home.glob("outcomes-*.jsonl"))) == 400  # they are new: still written to
    for one in home.glob("outcomes-*.jsonl"):
        os.utime(one, (1, 1))
    assert heard(p)["real"].count() == 400 and len(list(home.glob("outcomes-*.jsonl"))) == 1
    assert not list(home.glob("*.part"))


def test_half_a_line_spoils_nothing(two_months, capsys):
    p, *_ = two_months
    home = watch.live_folder(folder(p))
    [file] = home.glob("outcomes-*.jsonl")
    whole = file.read_bytes()
    file.write_bytes(whole + b'{"k": "ab')
    watch._append(file, whole.splitlines(keepends=True)[0])
    assert file.read_bytes() == whole + whole.splitlines(keepends=True)[0]
    file.write_bytes(whole[:-9] + b"\n" + whole)
    assert heard(p)["real"].count() == 400 and "1 damaged line" in capsys.readouterr().err


def test_a_new_version_learns_from_the_right_month(two_months, tmp_path, monkeypatch):
    p, january, february, _ = two_months
    p.promote("churn", 1, by="Ada", reason="first", waive=True)
    rows = january.drop("left")
    rows.write_csv(tmp_path / "january.csv")
    with pytest.raises(PipelineError, match="400 with an id that was asked about on several days"):
        p.renew("churn", tmp_path / "january.csv")
    with pytest.raises(PipelineError, match="400 without a known outcome"):
        p.renew("churn", tmp_path / "january.csv", asked_on=FEBRUARY)
    assert main(
        ["model", "renew", "churn", "--rows", str(tmp_path / "january.csv"), "--asked-on", JANUARY, "-p", str(p.store.path)]
    ) == 0  # fmt: skip
    table = _learned(p, january)
    assert (table["left"] == (table["y"] == "yes")).all() and table.height == 400

    # The file with the outcomes of February in it wins over what the record says about January.
    february.write_csv(tmp_path / "february.csv")
    p.promote("churn", 2, by="Ada", reason="second", waive=True)
    out = p.renew("churn", tmp_path / "february.csv")
    assert out["added"] == 400 and "came back" in out["notes"][0]  # the same customers, with other values
    table = _learned(p, february)
    assert (table["left"] == (table["y"] == "yes")).all() and table.height == 400
    split = training.get_split(p.store, training.get_run(p.store, out["run"])["split"])
    assert split["settings"]["group"] == "id" and split["settings"]["strategy"] == "group"
    folds = pl.concat([_part(p, split, part) for part in ("dev", "test")])
    assert folds.group_by("id").agg(pl.col("part").n_unique())["part"].max() == 1

    p.promote("churn", 3, by="Ada", reason="third", waive=True)
    with pytest.raises(PipelineError, match="400 that the model has learned from"):
        p.renew("churn", tmp_path / "february.csv")
    assert p.renew("churn", _next(tmp_path))["added"] == 400  # and a split by id can be repeated


def _next(tmp_path):
    customers(4).write_csv(tmp_path / "march.csv")
    return tmp_path / "march.csv"


def _part(p, split, part):
    rows = store_files.scan(data.split_file(p.store, split["id"], part)).select("id").collect()
    return rows.with_columns(part=pl.lit(part))


def _learned(p, month):
    """The rows of a month in the newest table, beside what happened in it."""
    name = list(p.store.manifest()["tables"])[-1]
    table = store_files.read(data.view_path(p.store, name))
    return table.join(month.select("id", "income", y="left"), on=["id", "income"], how="inner")


def test_known_outcomes_say_the_day(two_months):
    p, *_ = two_months
    known = collected.known_outcomes(p.store, "churn")
    assert known.height == 800 and known["what"].count() == 400
    assert set(known.filter(pl.col("what").is_not_null())["at"]) == {JANUARY}


def test_prediction_ids_do_not_come_again(split, tmp_path, monkeypatch):
    """The next file with the same name, or the next start, must not take over the outcomes of the one before."""
    split.roles("people", id="ignore")
    split.split("people")
    split.register(split.train("logistic"), "nameless")
    path = split.store.path / "models" / "nameless" / "0001"
    rows = newcomers(5, 1, 0).drop("left", "id").to_dicts()
    (tmp_path / "in.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))

    def run(at, out):
        with watch.recorder_for(path, None) as recorder:
            sinks = JsonlSink(tmp_path / out), JsonlSink(tmp_path / "bad.jsonl")
            run_stream(
                recorder.scorer, FileSource(tmp_path / "in.jsonl", tmp_path / at), *sinks,
                follow=False, recorder=recorder, max_rows=2,
            )  # fmt: skip
        return [json.loads(line)["prediction_id"] for line in (tmp_path / out).read_text().splitlines()]

    first, second = run("a.json", "a.jsonl"), run("b.json", "b.jsonl")
    assert len({*first, *second}) == 10
    with open(tmp_path / "in.jsonl", "a") as handle:
        handle.write(json.dumps(rows[0]) + "\n")
    more = run("a.json", "a.jsonl")
    assert more[:5] == first and more[5].split(":")[1] == first[0].split(":")[1]
    old = json.loads((tmp_path / "b.json").read_text())
    old.pop("mark")
    (tmp_path / "b.json").write_text(json.dumps(old))
    assert run("b.json", "c.jsonl")[0].count(":") == 1  # a stream that began before goes on as it was
    assert StdinSource().mark != StdinSource().mark


def test_a_lucky_validation_is_no_alert():
    spec = {"task": "regression"}
    found = {"score": 1.10, "low": 1.04, "high": 1.16}
    assert watch._is_worse(found, 1.0, "rmse", spec)
    assert not watch._is_worse(found, 1.0, "rmse", spec, (0.05, 5))
    assert watch._is_worse(found, 1.0, "rmse", spec, (0.001, 5))
    assert watch._is_worse({"score": 1.6, "low": 1.5, "high": 1.7}, 1.0, "rmse", spec, (0.05, 5))


def test_a_version_knows_how_sure_its_validation_is(churn, tmp_path, monkeypatch):  # noqa: F811
    file = folder(churn) / "manifest.json"
    about, run = json.loads(file.read_text()), training.get_run(churn.store, 1)
    summary = run["summary"]["roc_auc"]
    error = about["validation_error"]["roc_auc"]
    assert np.isclose(error["error"], summary["sd"] / np.sqrt(len(run["folds"]))) and error["folds"] == 5
    use(churn, tmp_path, customers(1))
    assert churn.live_use("churn@1")["expected_note"] is None
    scorer = registry.OpenBundle(folder(churn)).scorer
    old = {k: v for k, v in scorer.manifest.items() if k != "validation_error"}
    monkeypatch.setattr(type(scorer), "manifest", property(lambda self: old), raising=False)
    metric = next(iter(about["validation"]))
    assert watch._unsure(churn.store, scorer, metric)[1] == 5  # from its run, for a version from before


def test_the_record_is_worked_out_once(two_months, monkeypatch):
    p, *_ = two_months
    calls, real = [], watch._live_use
    monkeypatch.setattr(watch, "_live_use", lambda *a: calls.append(1) or real(*a))
    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(6) as pool:
        found = list(pool.map(lambda _: p.live_use("churn@1"), range(6)))
    assert len(calls) == 1 and all(f == found[0] for f in found)
    found[0]["periods"].clear()
    assert p.live_use("churn@1")["periods"]
    p.outcomes_arrive("churn", arrive="random")
    assert p.live_use("churn@1")["arrival"]["arrive"] == "random" and len(calls) == 2
