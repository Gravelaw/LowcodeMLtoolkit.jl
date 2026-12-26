"""Alerts of models in use: seen in the menu, and told once by a command of the user's own."""

import json
import sys

import polars as pl
import pytest
from test_watch import churn, folder, newcomers, on_day, use  # noqa: F401

from lowcodeml import alerts
from lowcodeml.api import Workspace, create_app
from lowcodeml.cli import main
from lowcodeml.portable import PipelineError

SCRIPT = """
import json, pathlib, sys
here = pathlib.Path(sys.argv[0]).parent
if (here / "broken").exists():
    sys.exit(3)
with open(here / "told.jsonl", "a") as out:
    out.write(json.dumps(json.load(sys.stdin)) + "\\n")
"""


@pytest.fixture
def night(churn, tmp_path, capsys):  # noqa: F811
    """What a schedule runs every night. Returns its exit code and the messages so far."""
    (tmp_path / "tell.py").write_text(SCRIPT)
    command = f'"{sys.executable}" "{tmp_path / "tell.py"}"'

    def run(*more):
        code = main(["live", "-p", str(churn.store.path), "--model", "churn@1", "--on-alert", command, *more])
        told = tmp_path / "told.jsonl"
        return code, [json.loads(line) for line in told.read_text().splitlines()] if told.exists() else []

    return run


def strange(rows, seed, first):
    return newcomers(rows, seed, first).with_columns(pl.col("income") * 3)


def test_seven_nights_with_one_alert_give_one_message(churn, night, tmp_path, monkeypatch):  # noqa: F811
    for number in range(7):
        on_day(monkeypatch, number)
        use(churn, tmp_path, strange(1200, number, 10_000 * (number + 1)))
        code, told = night()
        assert (code, len(told)) == (5, 1)
    assert told[0]["project"] == "demo"
    assert told[0]["model"] == "churn@1"
    assert [a["kind"] for a in told[0]["alerts"]] == ["drift"]
    assert "income" in told[0]["alerts"][0]["text"]
    on_day(monkeypatch, 7)
    use(churn, tmp_path, newcomers(1200, 50, 100_000))
    assert night()[0] == 0  # fine again, so the next alert is news
    on_day(monkeypatch, 8)
    use(churn, tmp_path, strange(1200, 51, 110_000))
    assert len(night()[1]) == 2


def test_a_command_that_fails_is_started_again_the_next_night(churn, night, tmp_path, monkeypatch, capsys):  # noqa: F811
    on_day(monkeypatch, 0)
    use(churn, tmp_path, strange(1200, 1, 10_000))
    (tmp_path / "broken").touch()
    assert night() == (5, [])
    assert "ended with code 3" in capsys.readouterr().err
    (tmp_path / "broken").unlink()
    assert len(night()[1]) == 1
    assert len(night()[1]) == 1


def test_nobody_asked(churn, night, tmp_path, monkeypatch, capsys):  # noqa: F811
    on_day(monkeypatch, 0)
    use(churn, tmp_path, newcomers(50, 1, 10_000))
    on_day(monkeypatch, 2)
    assert night("--quiet-days", "2") == (0, [])
    for number in (3, 4):
        on_day(monkeypatch, number)
        code, told = night("--quiet-days", "2")
        assert (code, len(told)) == (5, 1)
    assert told[0]["alerts"] == [{"kind": "quiet", "text": "Nobody has asked the model since 2026-03-02."}]
    use(churn, tmp_path, newcomers(50, 2, 20_000))
    assert night("--quiet-days", "2")[0] == 0
    on_day(monkeypatch, 8)
    assert len(night("--quiet-days", "2")[1]) == 2


def test_commands_that_cannot_be_started(monkeypatch):
    assert "cannot be started" in alerts.run_command("no-such-program-here", {})
    monkeypatch.setattr(alerts, "WAIT_SECONDS", 0.2)
    assert "did not end" in alerts.run_command(f'"{sys.executable}" -c "import time; time.sleep(5)"', {})
    with pytest.raises(PipelineError, match="empty"):
        alerts.run_command(" ", {})


def test_the_menu_counts_alerts_and_works_them_out_once(churn, tmp_path, monkeypatch):  # noqa: F811
    from fastapi.testclient import TestClient

    on_day(monkeypatch, 0)
    assert alerts.current(churn.store) == []
    use(churn, tmp_path, strange(1200, 1, 10_000))
    (one,) = alerts.current(churn.store)
    assert (one["model"], one["version"], one["alerts"][0]["kind"]) == ("churn", 1, "drift")
    with monkeypatch.context() as patch:
        patch.setattr(alerts.watch, "live_use", None)  # not asked again
        assert alerts.current(churn.store) == [one]
    app = create_app(Workspace(churn.store.path.parent), "secret", 8765)
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        client.headers["Authorization"] = "Bearer secret"
        assert client.get("/api/alerts").json() == {"demo": 1}
        assert client.get("/api/projects/demo/alerts").json() == [one]
    churn.register(churn.train("logistic", params={"C": 0.1}), "churn")
    churn.promote("churn", 2, by="me", reason="newer", waive=True)
    assert alerts.current(churn.store) == []  # the new version has done nothing wrong yet
