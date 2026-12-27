"""The pretrained forecaster, with a small file of random numbers in place of the real weights."""

import json
import shutil
import urllib.request

import numpy as np
import polars as pl
import pytest
from fastapi.testclient import TestClient
from made_up_weights import CONFIG, write
from test_export import execute
from test_known_ahead import promotions

import lowcodeml as lc
from lowcodeml import portable_chronos as engine
from lowcodeml import portable_forecast as pf
from lowcodeml import pretrained
from lowcodeml.portable import PipelineError
from lowcodeml.scoring import Scorer, score_file


@pytest.fixture
def offline(monkeypatch):
    """Any request fails, and is counted."""
    asked = []

    def refuse(request, **_):
        asked.append(request.full_url)
        raise OSError("no network in a test")

    monkeypatch.setattr(urllib.request, "urlopen", refuse)
    return asked


def project(folder, **split):
    promotions(3, 120, 7).write_csv(folder / "sales.csv")
    p = lc.create(folder / "p", task="forecasting")
    p.add(folder / "sales.csv")
    p.roles(
        "sales", sales="target", day="time", shop="group", promo="ahead", visitors="until_now", kind="fixed"
    )
    p.split("sales", horizon=7, folds=2, **split)
    return p


def fitted_of(p, run):
    return json.loads((p.store.path / "runs" / run["id"] / "model.json").read_text())


def test_nothing_is_asked_for_before_the_yes(tmp_path, made_up_weights, offline):
    p = project(tmp_path)
    with pytest.raises(PipelineError, match=r"Your data stays here\. Made by Amazon") as error:
        p.train("pretrained")
    assert error.value.code == "not_downloaded"
    with pytest.raises(PipelineError, match="Say yes") as error:
        pretrained.get()
    assert error.value.code == "confirm" and offline == []
    assert not pretrained.state()[0]["here"]
    with pytest.raises(PipelineError, match="The download did not work: no network in a test"):
        pretrained.get(yes=True)
    assert offline == [pretrained.MODELS[pretrained.NAME]["url"]]
    assert list(pretrained.folder().iterdir()) == []  # no half file stays


def test_only_the_very_same_file_is_used(tmp_path, made_up_weights, monkeypatch):
    data = made_up_weights.read_bytes()
    changed = tmp_path / "changed.safetensors"
    changed.write_bytes(data[:-1] + bytes([data[-1] ^ 1]))
    with pytest.raises(PipelineError, match="is not the file of Chronos-3 Synth"):
        pretrained.add_file(changed)
    assert not pretrained.state()[0]["here"]

    heard = []
    monkeypatch.setattr(urllib.request, "urlopen", lambda *_, **__: made_up_weights.open("rb"))
    assert pretrained.get(yes=True, progress=lambda words, share: heard.append(share))["here"]
    assert heard[-1] == 1 and (pretrained.folder() / engine.LICENCE).is_file()
    # Changed later, after it was put in its place: refused by training and by the models that use it.
    p = project(tmp_path)
    run = p.train("pretrained")
    shutil.copyfile(changed, pretrained.folder() / engine.WEIGHTS)
    engine._read.clear()
    with pytest.raises(PipelineError, match="was changed, so it is not used"):
        p.train("pretrained")
    with pytest.raises(PipelineError, match="was changed, so it is not used"):
        p.forecast(run, tmp_path / "sales.csv")
    pretrained.remove()
    with pytest.raises(PipelineError, match="weights of the pretrained model are missing"):
        p.forecast(run, tmp_path / "sales.csv")


def test_it_forecasts_with_known_columns_everywhere(tmp_path, made_up_weights, offline):
    pretrained.add_file(made_up_weights)
    p = project(tmp_path, events={"2024-02-01": "Fair"})
    run = p.train("pretrained")
    fitted = fitted_of(p, run)
    assert fitted["model"]["kind"] == "pretrained" and set(fitted["model"]["known"]) == {"promo", "visitors"}
    assert run["explanation"]["permutation"] == []
    said = p.forecast(run, tmp_path / "sales.csv")
    assert said["sales"].is_finite().all() and said["sales"].n_unique() > 7
    planned = p.forecast(run, tmp_path / "sales.csv", plan={"promo": 1})
    assert (planned["sales"] - said["sales"]).abs().max() > 1e-6

    # A version and an export carry the weights and the licence, and work without the copy of the app.
    p.register(run, "demand")
    p.export(run, tmp_path / "exported", score_table="sales")
    pretrained.remove()
    engine._read.clear()
    version = next(f for f in (p.store.path / "models" / "demand").iterdir() if f.is_dir())
    for folder in (version, tmp_path / "exported"):
        assert {engine.WEIGHTS, engine.LICENCE, "portable_chronos.py"} <= {f.name for f in folder.iterdir()}
    score_file(Scorer(version), tmp_path / "sales.csv", tmp_path / "said.csv")
    np.testing.assert_allclose(pl.read_csv(tmp_path / "said.csv")["sales"], said["sales"])
    done = execute(tmp_path / "exported")
    assert done.returncode == 0, done.stdout + done.stderr
    again = pl.read_csv(tmp_path / "exported" / "predictions.csv")
    np.testing.assert_allclose(again["sales"], said["sales"], rtol=1e-9)
    assert offline == []


def test_later_values_and_other_series_change_no_forecast(tmp_path, made_up_weights):
    pretrained.add_file(made_up_weights)
    p = project(tmp_path)
    fitted = fitted_of(p, p.train("pretrained", params={"objective": "quantile", "quantile": 0.8}))
    df = pl.read_csv(tmp_path / "sales.csv", try_parse_dates=True)
    panel = pf.build_panel(df, fitted["spec"]["split"], "sales")
    end = panel["first"] + 90
    plain = pf.forecast(fitted, pf.cut(panel, end))[0]
    changed = {**panel, "y": panel["y"].copy()}
    changed["y"][:, 91:] *= 5
    x = changed["known"]["visitors"]["x"] = panel["known"]["visitors"]["x"].copy()
    x[:, 91:] = 99_999
    np.testing.assert_array_equal(plain, pf.forecast(fitted, pf.cut(changed, end))[0])
    changed["y"][1:] *= 3
    np.testing.assert_array_equal(plain[0], pf.forecast(fitted, pf.cut(changed, end))[0][0])


def test_levels_and_blanks(tmp_path, made_up_weights):
    w, y = engine.load(made_up_weights), np.random.default_rng(0).normal(20, 3, (3, 100))
    y[0, :30] = y[1, 40:60] = np.nan
    y[2] = 7
    found = engine.quantiles(w, CONFIG, y, 2)
    assert found.shape == (3, len(CONFIG["levels"]), 32) and np.isfinite(found).all()
    assert (np.diff(found, axis=1) >= 0).all()
    between = engine.at_level(found, CONFIG["levels"], 0.6)
    np.testing.assert_allclose(between, 0.6 * found[:, 3] + 0.4 * found[:, 4])
    np.testing.assert_array_equal(engine.at_level(found, CONFIG["levels"], 0.999), found[:, -1])
    # Series that are read together may stand in any order.
    one = engine.quantiles(w, CONFIG, y, 1, together=True)
    other = engine.quantiles(w, CONFIG, y[[0, 2, 1]], 1, together=True)
    np.testing.assert_allclose(one[0], other[0], rtol=1e-4)


def test_what_it_cannot_do_is_said(tmp_path, made_up_weights):
    pretrained.add_file(made_up_weights)
    p = project(tmp_path)
    for say, how in (
        ("not the average", {"params": {"objective": "squared"}}),
        ("learned nothing from your data", {"search": {"trials": 3}}),
    ):
        with pytest.raises(PipelineError, match=say):
            p.train("pretrained", **how)
    with pytest.raises(PipelineError, match="Pretrained model is worse than"):  # it is made of random numbers
        p.train("average", params={"models": ["ets", "pretrained"]})
    far = fitted_of(p, p.train("pretrained"))["spec"]
    panel = pf.build_panel(
        pl.read_csv(tmp_path / "sales.csv", try_parse_dates=True).filter(pl.col("sales").is_not_null()),
        far["split"],
        "sales",
    )
    two = {**far, "model": "average"}
    two["params"] = pf.check_forecaster("average", {"models": ["last_value", "pretrained"]})
    both = pf.fit_forecaster(panel, two)
    assert pretrained.used_by(both["model"])["name"] == pretrained.NAME
    said = [pf.forecast(one, panel)[0] for one in (both, *pf.fitted_members(both))]
    np.testing.assert_allclose(said[0], (said[1] + said[2]) / 2)
    far["split"] = {**far["split"], "horizon": 1025}
    with pytest.raises(PipelineError, match="at most 1,024 periods"):
        pf._set_pretrained({"known": {}}, far)


def test_an_average_with_a_network_exports_its_engine(tmp_path, torch):
    from lowcodeml import portable as core

    assert core.needs_torch({"model": "average", "params": {"models": ["ets", "past_network"]}})
    assert not core.needs_torch({"model": "average", "params": {"models": ["ets", "arima"]}})


def test_the_page_downloads_only_after_a_yes(tmp_path, made_up_weights, monkeypatch):
    from lowcodeml.api import Workspace, create_app

    monkeypatch.setattr(urllib.request, "urlopen", lambda *_, **__: made_up_weights.open("rb"))
    app = create_app(Workspace(tmp_path, []), "t", 8000)
    with TestClient(app, base_url="http://127.0.0.1:8000", headers={"Authorization": "Bearer t"}) as client:
        at = f"/api/pretrained/{pretrained.NAME}"
        assert client.get("/api/pretrained").json()[0]["here"] is False
        assert "Apache License" in client.get("/api/pretrained/licence").json()["text"]
        assert client.post(at, json={"yes": False}).json()["code"] == "confirm"
        assert client.post(at, json={"yes": True}).json()["here"]
        assert client.delete(at).json() == {"removed": pretrained.NAME}
        assert client.put(f"{at}/file", content=b"something else").status_code == 422
        assert client.put(f"{at}/file", content=made_up_weights.read_bytes()).json()["here"]


def test_the_command_line(tmp_path, made_up_weights, capsys):
    from lowcodeml.cli import main

    assert main(["models", "get", pretrained.NAME]) != 0
    assert "Your data stays here" in capsys.readouterr().err
    assert main(["models", "add", str(made_up_weights)]) == 0
    assert main(["models", "list"]) == 0
    assert "on this computer" in capsys.readouterr().out
    assert main(["models", "licence"]) == 0
    assert "Apache License" in capsys.readouterr().out
    assert main(["models", "remove", pretrained.NAME]) == 0
    assert not pretrained.state()[0]["here"]


def test_another_file_gives_other_answers(tmp_path):
    y = np.arange(50.0)[None]
    one, two = (engine.load(write(tmp_path / f"{s}.st", seed=s)) for s in (0, 1))
    assert np.abs(engine.quantiles(one, CONFIG, y, 1) - engine.quantiles(two, CONFIG, y, 1)).max() > 1e-3
