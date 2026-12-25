"""steps.py is a program that came with the project: it runs only after this user allowed that exact file."""

import pytest

from lowcodeml import PipelineError, own_code
from lowcodeml.cli import main

STEP = {"op": "python", "function": "half"}


def write(project, ran, factor: float = 0.5):
    project.store.path.joinpath("steps.py").write_text(
        f"import polars as pl\nopen({str(ran)!r}, 'a').close()\n"
        f"def half(df):\n    return df.with_columns(half=pl.col('income') * {factor})\n"
    )


@pytest.fixture
def ran(tmp_path):
    return tmp_path / "ran"


@pytest.fixture
def trained(split, ran):
    write(split, ran)
    split.allow_code()
    split.steps("people", [STEP])
    split.split("people")
    split.train("logistic")
    ran.unlink()
    return split


def test_nothing_runs_before_the_yes(project, ran):
    write(project, ran)
    with pytest.raises(PipelineError, match="ithax-ml code allow") as refused:
        project.steps("people", [STEP])
    assert refused.value.code == "code" and refused.value.details[0]["sha256"]
    assert "def half" in own_code.show_file(project.store, "steps.py")["text"]
    assert not ran.exists()
    project.allow_code()
    project.steps("people", [STEP])
    assert ran.exists()
    write(project, ran, factor=0.25)  # a change asks again
    with pytest.raises(PipelineError, match="changed since"):
        project.frame("people")


def test_a_project_from_someone_else_asks_on_every_way_in(trained, ran, csv, tmp_path, monkeypatch):
    """Everything is prepared already, so only the check of new rows and the scoring would still run the file."""
    trained.register(1, "churn")
    ran.unlink()
    monkeypatch.setenv("ITHAX_ML_HOME", str(tmp_path / "another-computer"))
    for work in (
        lambda: trained.train("logistic"),
        lambda: trained.predict(1, csv, tmp_path / "out.csv"),
        lambda: trained.register(1, "again"),
        lambda: trained.promote("churn", 1, by="dana", reason="test", waive=True),
        lambda: trained.find_groups("people", 3),
    ):
        with pytest.raises(PipelineError) as refused:
            work()
        assert refused.value.code == "code", refused.value
    assert not ran.exists()
    assert trained.runs() and trained.frame("people").height == 320  # what is there can still be read

    trained.allow_code()  # once, and everything works, because runs and models keep the same file
    assert trained.predict(1, csv, tmp_path / "out.csv")["rows"] == 400
    assert trained.train("logistic")["id"]


def test_an_older_file_of_a_run_can_be_allowed_too(trained, ran, csv, tmp_path, monkeypatch):
    write(trained, ran, factor=0.25)
    monkeypatch.setenv("ITHAX_ML_HOME", str(tmp_path / "another-computer"))
    trained.allow_code()
    with pytest.raises(PipelineError) as refused:
        trained.predict(1, csv, tmp_path / "out.csv")
    trained.allow_code(refused.value.details[0]["file"])
    assert trained.predict(1, csv, tmp_path / "out.csv")["rows"] == 400


def test_only_code_of_the_project_can_be_shown_or_allowed(project, ran, tmp_path):
    write(project, ran)
    (tmp_path / "steps.py").write_text("x = 1\n")
    for file in ("project.toml", str(tmp_path / "steps.py"), "../steps.py"):
        with pytest.raises(PipelineError, match="can be shown or allowed"):
            own_code.show_file(project.store, file)
    with pytest.raises(PipelineError, match="changed since you looked"):
        own_code.allow_file(project.store, "steps.py", "0" * 64)


def test_the_command_line_shows_and_allows(project, ran, monkeypatch, capsys):
    write(project, ran)
    monkeypatch.chdir(project.store.path)
    assert main(["code", "show"]) == 0
    assert "# not allowed on this computer" in capsys.readouterr().out
    assert main(["code", "allow"]) == 0
    assert main(["code", "show"]) == 0
    assert "# allowed on this computer" in capsys.readouterr().out
    project.steps("people", [STEP])
