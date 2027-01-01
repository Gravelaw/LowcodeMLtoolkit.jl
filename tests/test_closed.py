"""A column that a person closed to assistants, in a project that lets them read rows: every tool is called, and no answer
may hold one of its values. They lie where nothing else does, so that a mean, a limit or a prediction is found too."""

import contextvars
import datetime as dt
import os
import random
import re

import polars as pl
import pytest
from test_gate import FIXES, RIGHT, ask, in_halves, server, staff

import lowcodeml as lc
from lowcodeml import corrections, doors, jobs, library, reuse

pytestmark = pytest.mark.anyio

VALUES = re.compile(
    r"(?<![\w.])93[,.]?45\d[,.]?\d{3}|(?<![\w.])9\.345\d*e\+?0?7|(?<![\w.])179\d(?!\d)|Qx(?:high|low)", re.I
)
P = {"project": "demo"}


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
def home(tmp_path, monkeypatch):
    """Jobs run in this process here: the calls are many, and a process for each takes most of the time."""

    def run(self, store, job_id, small=False):
        contextvars.copy_context().run(jobs.work, str(store.path), job_id)
        os.environ.pop(jobs.JOB, None)

    monkeypatch.setattr(jobs.JobRunner, "_run", run)
    monkeypatch.setenv("ITHAX_ML_HOME", str(tmp_path / "user"))
    for name in ("work", "shared"):
        (tmp_path / name).mkdir()
    return tmp_path


def with_closed(rows: pl.DataFrame) -> pl.DataFrame:
    """`born` stands before the other dates, so a tool that chooses a date by itself would take it."""
    random.seed(5)
    n = range(rows.height)
    closed = pl.DataFrame(
        {
            "pay": [93_450_000 + 20 * a + random.randrange(4000) for a in rows["age"]],
            "born": [dt.date(1791, 1, 1) + dt.timedelta(days=i % 900) for i in n],
            "grade": ["Qxhigh" if a + random.randrange(30) > 60 else "Qxlow" for a in rows["age"]],
        }
    )
    return pl.concat([rows[:, :6], closed, rows[:, 6:]], how="horizontal")


def told(found, calls) -> list:
    return [(t, how, text[max(m.start() - 90, 0) : m.end() + 30]) for (t, _, text), (_, how) in zip(found, calls, strict=True) for m in [VALUES.search(text)] if m]  # fmt: skip


# One call for each tool, and the saved things that a later one needs.
CALLS = [c for n, c in enumerate(RIGHT) if c[0] not in {t for t, _ in RIGHT[:n]} or c[0].startswith("save_")]


async def test_no_tool_tells_a_value_of_a_closed_column(home):
    with_closed(staff()).write_csv(home / "shared" / "staff.csv")
    p = lc.create(home / "work" / "demo", task="classification")
    p.add(home / "shared" / "staff.csv", "staff")
    p.roles("staff", left="target", id="id", patient="group")
    # What a person made with these columns before they were closed.
    p.compare_groups("staff", "pay", "left")
    p.compare_groups("staff", "age", "grade")
    p.relate("staff", "pay", "age")
    p.add_to_report("Pay", "summarize", table="staff", by=["city"], value="pay", how="mean")
    p.steps("staff", FIXES)
    p.overview("staff")  # is kept until the table changes
    p.assistants(never=["pay", "born", "grade"], send="rows")
    far = lc.create(home / "far" / "demo", task="classification")
    far.add(home / "shared" / "staff.csv", "staff")
    far.roles("staff", left="target", id="id", patient="group", pay="ignore", born="ignore", grade="ignore")
    far.split("staff")
    far.register(far.train("logistic"), "moved")
    far.package("moved@1", home / "shared" / "moved.lcml")
    in_halves(home / "shared")
    library.save("fixes", "sent", reuse.fixes_of(p.store, "staff"))
    (home / "shared" / "sent.json").write_text(library.as_file("fixes", "sent")["text"], "utf-8")
    library.delete("fixes", "sent")
    found = await ask(server(home), CALLS)
    assert told(found, CALLS) == []
    assert [text for _, _, text in found if "Error executing" in text or "Unexpected" in text] == []
    silent = {t for t, _ in CALLS} - {t for t, error, _ in found if not error}
    # These need more than this project has. With an answer they would be looked through like the others.
    assert silent <= {
        *("name_outcomes", "suggest_names", "compare_steps", "time_from_dates", "test_again", "set_question"),
        *("read_check_list", "compare_unusual", "try_known_step", "add_outcomes", "train_again"),
        *("rollback_model", "save_report", "free_disk_space"),
    }, silent


async def test_a_test_with_a_closed_column_is_not_there_for_an_assistant(home):
    with_closed(staff()).write_csv(home / "shared" / "staff.csv")
    p = lc.create(home / "work" / "demo", task="classification")
    p.add(home / "shared" / "staff.csv", "staff")
    p.roles("staff", left="target", id="id", patient="group")
    p.compare_groups("staff", "pay", "left", family="pay")
    p.assistants(never=["pay"], send="rows")
    calls = [("test_again", {**P, "number": n}) for n in (1, 7)]
    here, missing = [text for _, _, text in await ask(server(home), calls)]
    assert here.replace("1", "7") == missing and "pay" not in here


def about_a_run(run: str, name: str) -> list[tuple[str, dict]]:
    r, m, v = {**P, "run": run}, {**P, "model": f"{name}@1"}, {**P, "name": name, "version": 1}
    t = {"table": "staff"}
    return [
        *(
            (tool, r)
            for tool in ("get_run", "explain_model", "largest_errors", "rows_to_handle", "find_weak_spots")
        ),
        *(
            (tool, r)
            for tool in (
                "prepared_table",
                "would_more_rows_help",
                "final_evaluation",
                "export_run",
                "model_curves",
            )
        ),
        *((tool, {**r, "column": "city"}) for tool in ("score_by_group", "column_effect", "try_known_step")),
        ("backtest", r),
        ("explain_prediction", {**r, "row": 5}),
        ("try_row", {**r, "values": {"age": 30}}),
        ("compare_runs", {**P, "runs": [run, run]}),
        ("score_table", {**r, **t, "out": f"{name}.csv"}),
        ("save_result", {**r, "table": f"{name}_rows"}),
        ("check_answer_rules", {**r, "rules": [{"when": "id > 40", "answer": "no"}]}),
        ("note_run", {**r, "note": "fine"}),
        ("register_model", {**r, "name": "again"}),
        ("add_to_report", {**P, "title": "x", "tool": "explain_model", "arguments": {"run": run}}),
        ("model_card", m),
        ("model_in_use", m),
        ("check_model", v),
        ("promote_model", {**v, "reason": "to try it"}),
        ("compare_versions", {**P, "first": f"{name}@1", "second": f"{name}@1"}),
        ("check_drift", {**m, **t}),
        ("add_outcomes", {**m, **t, "key": "id", "actual": "age"}),
        ("train_again", {**m, **t, "actual": "age"}),
        ("forecast", {**r, **t}),
        ("keep_forecast", {**m, **t}),
    ]


@pytest.mark.parametrize("target", ["pay", "grade"])
async def test_a_model_towards_a_closed_outcome_is_refused(home, target):
    """Its errors are the values themselves, and its answers nearly so. A person had made it before."""
    with_closed(staff()).drop("born", "grade" if target == "pay" else "pay").write_csv(
        home / "shared" / "staff.csv"
    )
    p = lc.create(home / "work" / "demo", task="regression" if target == "pay" else "classification")
    p.add(home / "shared" / "staff.csv", "staff")
    p.roles(
        "staff", **{target: "target", "id": "id", "note": "ignore", "email": "ignore", "patient": "ignore"}
    )
    p.split("staff")
    p.register(p.train("ridge" if target == "pay" else "logistic"), "guess")
    p.add_to_report("Model", "largest_errors", run="1")
    p.add_to_report("Again", "score_by_group", run="1", column="city")
    p.rename("staff", {target: "secret"})  # the run keeps the name of its day
    p.assistants(never=["secret"], send="rows")
    refused = [
        *about_a_run("1", "guess"),
        ("split_data", {**P, "table": "staff"}),
        ("train_model", {**P, "model": "lightgbm"}),
        ("preview_preparation", P),
        ("name_outcomes", {**P, "table": "staff"}),
    ]
    others = [("describe_project", P), ("read_report", P), ("model_options", P), ("origin_of_predictions", P)]
    calls = refused + others
    found = await ask(server(home), calls)
    assert told(found, calls) == []
    assert [
        (t, text[:200])
        for t, error, text in found[: len(refused)]
        if not error or "closed to assistants" not in text
    ] == []
    assert not any(error for _, error, _ in found[len(refused) :])


@pytest.mark.parametrize("closed", ["pay", "born"])
async def test_a_forecast_of_a_closed_column_is_refused(home, closed):
    days = range(200)
    rows = {"born": [dt.date(1791, 1, 1) + dt.timedelta(days=i) for i in days]}
    rows |= {"pay": [93_450_000 + 300 * (i % 7) + i for i in days]}
    pl.DataFrame(rows).write_csv(home / "days.csv")
    p = lc.create(home / "work" / "demo", task="forecasting")
    p.add(home / "days.csv", "staff")
    p.roles("staff", pay="target", born="time")
    p.split("staff", horizon=7)
    p.register(p.train("ridge"), "guess")
    corrections.keep(p.store, "staff", run="1")
    p.assistants(never=[closed], send="rows")
    kept = {**P, "forecast": "0001"}
    calls = [
        ("forecast", {**P, "table": "staff", "run": "1"}),
        ("forecast", {**P, "table": "staff", "model": "guess@1"}),
        ("keep_forecast", {**P, "table": "staff", "run": "1"}),
        ("kept_forecasts", kept),
        ("correct_forecast", {**kept, "changes": [{"number": 1, "value": 5}], "by": "Ana"}),
        ("compare_forecast", {**kept, "table": "staff"}),
        *((t, {**P, "run": "1"}) for t in ("backtest", "get_run", "largest_errors", "explain_model")),
        ("split_data", {**P, "table": "staff", "horizon": 7}),
        ("train_model", {**P, "model": "ridge"}),
        ("kept_forecasts", P),
        ("describe_project", P),
    ]
    found = await ask(server(home), calls)
    # Where only the time is closed, the values of the other column may be told.
    shown = [one for one in told(found, calls) if closed == "pay" or re.search(r"179\d", one[2])]
    assert shown == []
    assert [
        (t, text[:200]) for t, error, text in found[:-2] if not error or "closed to assistants" not in text
    ] == []
    assert not found[-1][1] and not found[-2][1]


def test_a_new_tool_is_called_here_too():
    called = {t for t, _ in RIGHT} | {t for t, _ in about_a_run("1", "guess")}
    others = {
        "kept_forecasts",
        "correct_forecast",
        "compare_forecast",
        "wait_for_job",
        "finish_job",
        "cancel_job",
    }
    assert sorted(doors.TOOLS.keys() - called - others - ELSEWHERE) == [], "a new tool: give it calls here"


# They answer without the values of a table, or need a database: see tests/test_ends.py.
ELSEWHERE = {
    *("add_metric", "check_network", "get_network", "save_network", "create_project", "practice_project"),
    "rename_project",
    *("import_file", "set_columns", "set_project_task", "list_database_tables", "describe_database_table"),
    *("copy_database_table", "make_pipeline", "refresh_pipeline"),
}
