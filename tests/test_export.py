"""An exported run is executed by a Python that cannot import lowcodeml. Its exit code is the verdict."""

import os
import subprocess
import sys
from types import SimpleNamespace

import polars as pl
import pytest

from lowcodeml import PipelineError
from lowcodeml import portable as core
from lowcodeml.export import COMPARE

HIDE = """\
import runpy, sys
class Hidden:
    def find_spec(self, name, path=None, target=None):
        if name.partition(".")[0] == "lowcodeml":
            raise ModuleNotFoundError("lowcodeml is hidden for this test")
sys.meta_path.insert(0, Hidden())
sys.path.insert(0, ".")
runpy.run_path("run.py", run_name="__main__")
"""


def execute(folder) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-c", HIDE], cwd=folder, capture_output=True, text=True)


@pytest.fixture
def exported(tmp_path, split, csv):
    """A run with table steps, a chosen threshold and predictions in the shape of an example file."""
    split.store.path.joinpath("steps.py").write_text(
        "import polars as pl\ndef half(df):\n    return df.with_columns((pl.col('income') / 2).alias('half'))\n"
    )
    split.allow_code()
    split.steps(
        "people",
        [
            {"op": "filter", "formula": "income < 150"},
            {"op": "derive", "name": "older", "formula": "age > 50"},
            {"op": "python", "function": "half"},
        ],
    )
    split.split("people")
    new = pl.read_csv(csv).drop("left").head(50)
    new.write_csv(tmp_path / "new.csv")
    split.add(tmp_path / "new.csv", "new", like="people")
    new.select("id", pl.lit("no").alias("Prediction")).write_csv(tmp_path / "example.csv")
    run = split.train("logistic", threshold="best_f1", features=["older", "half", "city"])
    split.export(run, tmp_path / "out", score_table="new", contract=tmp_path / "example.csv")
    return tmp_path / "out"


def test_export_reproduces_the_run_without_lowcodeml(exported):
    done = execute(exported)
    assert done.returncode == 0, done.stdout + done.stderr
    assert "DIFFERS" not in done.stdout
    assert "identical to the original" in done.stdout
    assert (exported / "predictions.csv").read_bytes() == (exported / "expected-predictions.csv").read_bytes()
    assert pl.read_csv(exported / "predictions.csv").columns == ["id", "Prediction"]


def test_changed_data_or_settings_fail(exported):
    plan = exported / "pipeline.json"
    original = plan.read_text()
    plan.write_text(original.replace('"C": 1.0', '"C": 0.001'))
    done = execute(exported)
    assert done.returncode == 1
    assert "DIFFERS" in done.stdout
    plan.write_text(original)
    with open(exported / "data" / "train.csv", "a") as handle:
        handle.write("999,50,50,Rome,1,2024-01-01,yes\n")
    done = execute(exported)
    assert done.returncode == 1
    assert "not the file this run was trained on" in done.stderr


NUMBERS = "id,chance,answer\n1000000000001,0.25,yes\n1000000000002,1e-5,no\n"


@pytest.mark.parametrize(
    "now, same",
    [
        (NUMBERS, True),
        (NUMBERS.replace("0.25", "0.25000000000000006").replace("1e-5", "0.000010000000000000003"), True),
        (NUMBERS.replace("0.25", "0.25000001"), False),
        (NUMBERS.replace("0.25", ""), False),
        (NUMBERS.replace("0.25", "NaN"), False),
        (NUMBERS.replace("0002,", "0003,"), False),  # so close to the other that a share would let it pass
        (NUMBERS.replace("yes", "no"), False),
        (NUMBERS.replace("answer", "other"), False),
        (NUMBERS + "1000000000003,0.5,no\n", False),
    ],
)
def test_only_the_last_digits_may_differ(tmp_path, now, same):
    original = tmp_path / "expected-predictions.csv"
    original.write_text(NUMBERS, newline="\n")
    pipeline = SimpleNamespace(
        pl=pl,
        sha256_file=core.sha256_file,
        write_csv=lambda text, path: path.write_text(text, newline="\n") and core.sha256_file(path),
    )
    known = {
        "pipeline": pipeline,
        "HERE": tmp_path,
        "expected": {"predictions_sha256": core.sha256_file(original)},
    }
    exec(COMPARE.format(), known)
    said, found = known["compared"](now)
    assert found is same
    assert said.startswith(
        "identical" if now == NUMBERS else "the same but for the last digits" if same else "NOT"
    )
    if now != NUMBERS:  # an original that was changed proves nothing
        original.write_text(now, newline="\n")
        known["expected"]["predictions_sha256"] = "0"
        assert known["compared"](now) == ("NOT identical", False)


@pytest.mark.slow
def test_export_runs_in_its_own_environment(tmp_path, split):
    split.export(split.train("lightgbm"), tmp_path / "out")
    environment = {k: v for k, v in os.environ.items() if k != "VIRTUAL_ENV"}
    done = subprocess.run(
        ["uv", "run", "run.py"], cwd=tmp_path / "out", capture_output=True, text=True, env=environment
    )
    assert done.returncode == 0, done.stdout + done.stderr
    assert (tmp_path / "out" / ".venv").is_dir()


def test_an_existing_folder_is_not_overwritten(split, tmp_path):
    run = split.train("baseline")
    split.export(run, tmp_path / "out")
    with pytest.raises(PipelineError, match="already exists"):
        split.export(run, tmp_path / "out")


def test_exports_are_numbered_and_failures_leave_nothing(split, csv):
    run = split.train("baseline")
    exports = split.store.path / "exports"
    with pytest.raises(PipelineError):
        split.export(run, score_table="missing")
    assert not list(exports.iterdir())
    split.export(run)
    assert split.export(run, score_table="people")["path"] == str(exports / "run-0001-2")
    assert sorted(p.name for p in exports.iterdir()) == ["run-0001", "run-0001-2"]
