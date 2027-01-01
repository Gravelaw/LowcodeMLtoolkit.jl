"""A standing check of every tool of an assistant, on every column: nobody's own value may leave the program.

One person earns by far the most and one the least, one came first and one last, one has a name that nobody else has,
and three people have blanks. A new tool fails here until it has calls in `calls`, or a reason in `OTHERWISE`."""

import datetime as dt
import gzip
import json
import re
import zipfile

import polars as pl
import pytest
import xlsxwriter
from test_gate import anyio_backend, ask, server  # noqa: F401
from test_mcp import NO, YES, connect

import lowcodeml as lc
from lowcodeml import assistants, by_place, counted, data, doors, gate, sent
from lowcodeml.project import ACTOR

FIRST, LAST = dt.date(1931, 3, 7), dt.date(2025, 11, 23)
PLANTED = re.compile(
    r"(?<![\w.,])(?:9[78]\d,?\d{3}|-7[67],?\d{3}|9\.[78]\d*e\+?0?5|-7\.[67]\d*e\+?0?4)(?![\w]|,\d)"  # pay
    r"|(?<![\w.,-])(?:61\.7\d*|-17\.\d+)(?![\w])"  # hours
    r"|\b04/09/1931|\b07-03-1931|(?<![\w.,])9\.871\b"  # in files without names
    r"|1931-03|2025-11|2026-03|\b(?:7 March 1931|23 November 2025)\b"
    r"|Zabrinski|Nurse[a-z]+|\b48\d{4}\b|\b48\d,\d{3}\b"
)
COLUMNS = ("badge", "nurse", "ward", "pay", "hours", "kids", "hired", "went", "bonus", "left")
P = {"project": "demo"}
T = {**P, "table": "staff"}
NEXT = {"folder": "shared", "file": "next.csv"}
CONTRACT = '[columns.pay]\ntype = "integer"\nmax = 5000000\n[columns.ward]\ntype = "category"\n'
# Tools that say nothing about the rows of a table, and those that need a yes or something that is not made here.
OTHERWISE = {
    "it is about projects, files, settings or what is saved, and reads no row": {
        *("list_projects", "create_project", "practice_project", "set_project_task", "disk_space", "storage"),
        "rename_project",
        *("free_disk_space", "change_storage", "wait_for_job", "finish_job", "cancel_job", "saved_things"),
        *("add_saved_file", "write_saved_file", "delete_saved_thing", "remove_table", "name_codes"),
        *("model_options", "add_metric", "network_options", "get_network", "check_network", "save_network"),
        *(
            "note_run",
            "export_run",
            "list_dashboards",
            "list_borders",
            "set_question",
            "name_groups",
            "outcomes_arrive",
        ),
        *("use_saved_fixes", "plan_rows"),
    },
    "it is about single rows, so it is refused, which tests/test_gate.py checks": {
        *("explain_prediction", "largest_errors", "rows_to_handle", "suggest_names"),
        *("check_answer_rules", "set_answer_rules"),
    },
    "it needs a forecast of one series": {
        *("backtest", "forecast", "keep_forecast", "kept_forecasts", "correct_forecast", "compare_forecast"),
    },
    "it needs a model in use, which tests/test_gate.py has": {
        *(
            "promote_model",
            "rollback_model",
            "add_model",
            "withdraw_model",
            "put_back_model",
            "model_in_use",
            "add_outcomes",
            "train_again",
            "final_evaluation",
        ),
    },
    "it needs steps with a category that no row has, which tests/test_planted.py has": {"try_known_step"},
    "it needs a list that a person filled in, which tests/test_gate.py has": {"read_check_list"},
}


def staff(people: int) -> pl.DataFrame:
    """`people` with some rows each. Number 0 is first and lowest, the last one is the last and the highest."""
    rows, top = [], people - 1
    for who in range(people):
        for i in range(51 + who if who in (4, 5, 6) else 6 if people > 100 else 41):
            rows.append(
                {
                    "badge": 480_000 + who * 7,
                    "nurse": "Zabrinski"
                    if who == top
                    else f"Nurse{chr(97 + who // 26)}{chr(97 + who % 26)}x",
                    "ward": ("North", "South", "East")[(who + i) % 3],
                    "pay": {0: -76_543, top: 987_654}.get(who, 30_011 + who * 6151 % 40_000),
                    "hours": {0: -17.31, top: 61.77}.get(who, round(8 + who * 0.37 % 9 + i * 0.013, 3)),
                    "kids": who % 3,
                    "hired": {0: FIRST, top: LAST}.get(
                        who, dt.date(2015, 1, 5) + dt.timedelta(days=who * 37 % 2900 + i)
                    ),
                    "went": None if who % 4 == 1 else dt.date(2026 if who == top else 2024, 3, 1 + i % 25),
                    "bonus": None if who in (4, 5, 6) else 10 + (who * 31 + i * 7) % 40,
                    "left": "yes" if (who * 13 + i * 5) % 7 > 3 else "no",
                }
            )
    return pl.DataFrame(rows)


def bare_files(made: pl.DataFrame, folder) -> None:
    """Files without the names of the columns, so that their first row is that of the one who earns most."""
    made = made.sort("pay", descending=True)
    made.write_csv(folder / "bare.csv", include_header=False)
    made.select("nurse", "ward", "left").write_csv(folder / "bare_text.csv", include_header=False)
    made.select("nurse", "hired").write_csv(folder / "bare_dates.csv", include_header=False)
    # Each can be read in two ways, and that question names the columns.
    two_ways = made.select(
        "nurse",
        slash=pl.lit("04/09/1931"),
        dash=pl.lit("07-03-1931"),
        dot=pl.lit("9.871"),
        euro=pl.lit("€987,654"),
        none=pl.lit(None, pl.Int64),
    ).with_row_index("row")
    late = pl.col("row") > 0
    two_ways = two_ways.with_columns(
        slash=pl.when(late).then(pl.format("0{}/05/2001", pl.col("row") % 9 + 1)).otherwise("slash"),
        dash=pl.when(late).then(pl.format("0{}-05-2001", pl.col("row") % 9 + 1)).otherwise("dash"),
        dot=pl.when(late)
        .then(pl.format("{}.{}", pl.col("row") % 9 + 1, pl.col("row") % 800 + 100))
        .otherwise("dot"),
        euro=pl.when(late).then(pl.format("€{}", pl.col("row") + 100)).otherwise("euro"),
        none=pl.when(late).then("row"),
    ).drop("row")
    two_ways.write_csv(folder / "bare_two_ways.csv", include_header=False, separator=";")
    for name in ("slash", "dash", "dot", "euro"):
        two_ways.select("nurse", name, "none").write_csv(
            folder / f"bare_{name}.csv",
            include_header=False,
            separator=";",  # 9.871 is clear between commas
        )
    two_ways.select("nurse", "none").write_csv(folder / "bare_none.csv", include_header=False)
    made.write_excel(folder / "bare.xlsx", include_header=False)
    text = (folder / "bare_text.csv").read_bytes()
    (folder / "bare_packed.csv.gz").write_bytes(gzip.compress(text))
    with zipfile.ZipFile(folder / "bare_packed.zip", "w") as packed:
        packed.writestr("inside/first.csv", text)
    with zipfile.ZipFile(folder / "bare_parts.zip", "w") as packed:
        for name in ("first.csv", "second.csv"):
            packed.writestr(name, text)
    (folder / "bare_folder").mkdir(exist_ok=True)
    for name in ("first.csv", "second.csv"):
        (folder / "bare_folder" / name).write_bytes(text)
    ways = (folder / "bare_two_ways.csv").read_bytes()
    (folder / "bare_ways").mkdir(exist_ok=True)
    with zipfile.ZipFile(folder / "bare_ways.zip", "w") as packed:
        for name in ("first.csv", "second.csv"):
            (folder / "bare_ways" / name).write_bytes(ways)
            packed.writestr(name, ways)
    with xlsxwriter.Workbook(folder / "bare_sheets.xlsx") as book:
        for name in ("first", "second"):
            made.select("nurse", "ward", "left").write_excel(book, name, include_header=False)


def looks(column: str) -> list[tuple[str, dict]]:
    c, other = column, "hours" if column != "hours" else "pay"
    return [
        ("about_column", {**T, "column": c}),
        ("about_column", {**T, "column": c, "second": other}),
        ("overview", {**T, "understand": c}),
        ("column_origin", {**T, "column": c}),
        ("similar_spellings", {**T, "column": c}),
        ("split_column", {**T, "column": c}),
        ("find_near_records", {**T, "compare": {c: "code", other: "code"}, "together": [c]}),
        ("split_column", {**T, "column": c, "at": [1]}),
        ("check_formula", {**T, "formula": f"[{c}]"}),
        ("check_formula", {**T, "formula": f"{c} * 2"}),
        ("change_from_base", {**T, "base": c, "columns": ["hours", "kids"], "percent": True, "save": False}),
        ("preview_table_step", {**T, "step": {"op": "derive", "name": "twin", "formula": f"{c} * 1"}}),
        ("preview_table_step", {**T, "step": {"op": "derive", "name": "twin", "formula": c}}),
        ("preview_table_step", {**T, "step": {"op": "drop_missing", "columns": [c]}}),
        (
            "preview_table_step",
            {**T, "step": {"op": "dedupe", "columns": [c], "keep": "highest", "by": other}},
        ),
        ("preview_table_step", {**T, "step": {"op": "columns", "leave_out": [c]}}),
        ("preview_table_step", {**T, "step": {"op": "fill", "column": c, "how": "median"}}),
        ("month_filters", {**T, "date_column": c}),
        ("check_rules", {**T, "rules": [{"column": c, "max": 5}]}),
        ("set_table_rules", {**T, "rules": [{"column": c, "max": 5}]}),
        ("stands_out", {**T, "value": c}),
    ]


def drawn(column: str) -> list[tuple[str, dict]]:
    c = column
    return [
        *(
            ("chart", {**T, "across": c, "kind": k})
            for k in ("histogram", "bars", "box", "steps", "cumulative", "line")
        ),
        ("chart", {**T, "across": c}),
        ("chart", {**T, "across": c, "colour": "left"}),
        ("chart", {**T, "across": c, "panels": "ward"}),
        ("chart", {**T, "across": "ward", "up": c}),
        ("chart", {**T, "across": "ward", "up": c, "kind": "box"}),
        ("chart", {**T, "across": "hired:year", "up": c}),
        ("value_spread", {**T, "column": c}),
        ("value_spread", {**T, "column": c, "by": "ward"}),
        ("value_spread", {**T, "column": c, "by": "ward", "kind": "boxes"}),
        ("averages", {**T, "value": c, "by": "ward"}),
        ("averages", {**T, "value": "hours", "by": c}),
        ("grouped_bars", {**T, "by": "ward", "split": "left", "value": c, "how": "median"}),
        ("summarize", {**T, "by": [c]}),
        *(
            ("summarize", {**T, "by": ["ward"], "value": c, "how": h})
            for h in ("median", "mean", "sum", "min", "max")
        ),
        ("save_chart", {**T, "name": f"c {c}", "settings": {"across": c}}),
        ("add_to_dashboard", {**T, "name": f"d {c}", "settings": {"across": c}}),
        ("add_to_dashboard", {**T, "name": f"d {c}", "settings": {"across": "ward", "up": c}}),
        ("read_dashboard", {**P, "name": f"d {c}"}),
    ]


def tried_on(column: str) -> list[tuple[str, dict]]:
    c, other = column, "hours" if column != "hours" else "pay"
    ended = {"event": "left", "happened": "yes"}
    report = [
        ("describe_groups", {"columns": [c], "group": "left", "figures": "both"}),
        ("summarize", {"by": ["ward"], "value": c, "how": "median"}),
        ("compare_groups", {"value": c, "group": "ward"}),
        ("relate_columns", {"first": c, "second": "ward"}),
        ("regression", {"outcome": other, "factors": [c]}),
        ("chart", {"across": "hours", "up": c}),
        ("chart", {"across": "ward", "up": c, "kind": "box"}),
    ]
    return [
        ("describe_groups", {**T, "columns": [c], "figures": "both"}),
        ("describe_groups", {**T, "columns": [c], "group": "left"}),
        ("describe_groups", {**T, "columns": [c, "hours"], "group": "ward", "one_row": "all"}),
        ("compare_groups", {**T, "value": c, "group": "ward"}),
        ("compare_groups", {**T, "value": c, "group": "left", "method": "rank"}),
        ("compare_groups", {**T, "value": c, "group": "ward", "control": "North"}),
        ("compare_groups", {**T, "value": c, "group": "left", "baseline": other}),
        ("compare_groups", {**T, "value": other, "group": "ward", "baseline": c}),
        ("relate_columns", {**T, "first": c, "second": other}),
        ("relate_columns", {**T, "first": c, "second": "ward"}),
        ("relate_columns", {**T, "first": c, "second": other, "factors": ["ward"]}),
        ("relate_columns", {**T, "first": "hours", "second": "pay", "factors": [c]}),
        ("relate_columns", {**T, "first": c, "second": "ward", "exact": True}),
        ("compare_groups", {**T, "value": c, "group": "left", "equal_within": 2}),
        ("compare_groups", {**T, "value": c, "group": "left", "chances": True}),
        ("compare_ab", {**T, "version": "left", "outcome": c, "control": "no"}),
        ("compare_ab", {**T, "version": "left", "outcome": c, "control": "no", "planned": 5000}),
        ("compare_shares", {**T, "outcome": c}),
        ("compare_shares", {**P, "table": "visits", "outcome": c, "person": "badge", "moment": "visit"}),
        ("compare_steps", {**T, "outcome": c, "steps": "ward", "order": ["East", "North", "South", "West"]}),
        ("compare_steps", {**T, "outcome": "hours", "steps": c}),
        ("check_agreement", {**T, "columns": [c, "hours"]}),
        ("check_agreement", {**T, "columns": [c, other], "kind": "labels"}),
        ("check_agreement", {**T, "columns": [c, "ward", "left"], "kind": "labels"}),
        ("relate_columns", {**T, "first": "left", "second": c, "within": "ward"}),
        ("relate_columns", {**T, "first": "left", "second": "ward", "within": c}),
        ("survey_estimates", {**T, "outcome": c, "weight": "hours", "by": "ward"}),
        ("survey_estimates", {**T, "outcome": "hours", "weight": c}),
        ("survey_estimates", {**T, "outcome": "hours", "layers": "ward", "units": c}),
        ("survey_estimates", {**T, "outcome": "hours", "layers": "ward", "factors": [c]}),
        ("regression", {**T, "outcome": "hours", "factors": [c, "ward"], "fill_blanks": True}),
        ("regression", {**T, "outcome": c, "factors": ["pay", "ward"], "fill_blanks": True}),
        ("regression", {**T, "outcome": c, "factors": ["hours"], "model": "huber"}),
        ("regression", {**T, "outcome": c, "factors": ["ward"], "model": "poisson"}),
        ("regression", {**T, "outcome": c, "factors": ["hours"]}),
        ("regression", {**T, "outcome": other, "factors": [c]}),
        (
            "regression",
            {**T, "outcome": other, "factors": [c, "ward"], "products": [[c, "ward"]], "averages": "ward"},
        ),
        ("survival_curves", {**T, "time": c, **ended}),
        ("survival_curves", {**T, "time": "bonus", "group": c, **ended}),
        ("survival_curves", {**T, "time": "bonus", "after": 5, **ended}),
        ("survival_table", {**T, "time": c, "group": "ward", **ended}),
        ("survival_factors", {**T, "time": "bonus", "factors": [c], **ended}),
        ("time_from_dates", {**T, "start": c, "end": "went", "until": "2026-06-01", "save": False}),
        ("time_from_dates", {**T, "start": "hired", "until": "2026-06-01", "end": c, "save": False}),
        ("time_pattern", {**T, "time": "hired", "value": c}),
        ("time_trend", {**T, "time": "hired", "value": c}),
        ("time_pattern", {**T, "time": c, "value": "hours"}),
        ("time_trend", {**T, "time": c, "value": "hours"}),
        ("clustermap", {**T, "by": c}),
        (
            "explain_change",
            {**T, "value": c, "before": "left", "after": "not left", "segments": ["ward"]},
        ),
        (
            "explain_change",
            {
                **T,
                "value": "hours",
                "how": "mean",
                "before": "left",
                "after": "not left",
                "segments": [c],
            },
        ),
        (
            "compare_visits",
            {**P, "table": "visits", "outcome": c, "patient": "badge", "arm": "arm", "visit": "visit"},
        ),
        *(
            ("add_to_report", {**P, "title": "", "tool": t, "arguments": {"table": "staff", **a}})
            for t, a in report
        ),
    ]


def models(column: str) -> list[tuple[str, dict]]:
    run = {**P, "run": "1"}
    return [
        ("column_effect", {**run, "column": column}),
        ("score_by_group", {**run, "column": column}),
        ("find_weak_spots", {**run, "columns": [column], "smallest": 10}),
        ("try_row", {**run, "values": {column: 5}}),
    ]


def whole(part: str) -> list[tuple[str, dict]]:
    """The calls that are about no column, or about all."""
    sql = "SELECT * FROM staff"
    wide = {"table": "staff", "way": "columns", "row": ["left"], "names": "ward", "values": ["pay"]}
    if part == "look":
        return []
    if part == "tables":
        return [
            ("describe_project", P),
            ("list_files", {"folder": "shared"}),
            ("profile_table", T),
            ("suggest_cleaning", T),
            ("suggest_fills", T),
            ("overview", T),
            ("clustermap", T),
            ("name_outcomes", {**P, "table": "old"}),
            ("month_filters", T),
            ("set_columns", T),
            ("rename_columns", {**T, "tidy": True, "save": False}),
            ("compare_tables", {**T, "other": "old"}),
            ("draft_contract", T),
            ("saved_charts", P),
            ("check_file", {**P, **NEXT, "contract": CONTRACT}),
            ("look_at_new_file", {**T, **NEXT}),
            ("look_at_file", {**P, **NEXT}),
            *(("look_at_file", {**P, "folder": "shared", "file": f}) for f in BARE),
            *(("look_at_file", {**P, "folder": "shared", "file": f, "like": "staff"}) for f in BARE),
            ("import_together", {**P, "folder": "shared", "path": "halves", "table": "halves"}),
            ("profile_table", {**P, "table": "halves"}),
            ("refresh_table", {**P, "table": "halves"}),
            ("refresh_table", {**P, "table": "changed"}),
            ("save_unmatched", {**P, "recipe": UNMATCHED, "table": "rest"}),
            ("profile_table", {**P, "table": "rest"}),
            *(("check_file", {**P, "folder": "shared", "file": f, "contract": CONTRACT}) for f in BARE),
            *(("look_at_new_file", {**T, "folder": "shared", "file": f}) for f in BARE),
            *(("do_again", {**T, "folder": "shared", "file": f}) for f in BARE),
            *(
                ("import_file", {**P, "folder": "shared", "file": f, "table": f"new{i}"})
                for i, f in enumerate(["next.csv"])  # for the others a person is asked first
            ),
            ("query", {**P, "sql": sql}),
            ("query", {**P, "sql": "SELECT max(pay) AS most, min(hired) AS day FROM staff"}),
            ("query", {**P, "sql": "SELECT error(max(nurse)) FROM staff"}),
            ("save_query", {**P, "sql": sql, "table": "copy"}),
            (
                "save_query",
                {**P, "sql": "SELECT ward, max(pay) AS pay FROM staff GROUP BY ward", "table": "most"},
            ),
            ("profile_table", {**P, "table": "copy"}),
            ("profile_table", {**P, "table": "most"}),
            ("try_reshape", {**P, "shape": {**wide, "summary": "highest"}}),
            ("save_reshape", {**P, "shape": {**wide, "summary": "highest"}, "table": "wide"}),
            ("profile_table", {**P, "table": "wide"}),
            (
                "try_combine",
                {**P, "recipe": {"base": "staff", "tables": ["old"], "on": [["badge", "badge"]]}},
            ),
            ("try_own_summary", {**P, "recipe": SUMMED, "sql": "max(pay)"}),
            ("try_own_summary", {**P, "recipe": SUMMED, "sql": "max(CAST(nurse AS INTEGER))"}),
            ("try_combine", {**P, "recipe": SUMMED}),
            ("try_combine", {**P, "recipe": {**SUMMED, "own": [FAILS]}}),
            ("save_combine", {**P, "recipe": {**SUMMED, "own": [FAILS]}, "table": "summed"}),
            ("save_combine", {**P, "recipe": SUMMED, "table": "summed"}),
            ("try_combine", {**P, "recipe": GROUPED}),
            (
                "try_combine",
                {**P, "recipe": {**GROUPED, "by": [{"column": "pay", "way": "equal", "parts": 3}]}},
            ),
            ("save_combine", {**P, "recipe": GROUPED, "table": "by_ward"}),
            ("profile_table", {**P, "table": "by_ward"}),
            ("profile_table", {**P, "table": "summed"}),
            ("save_combine", {**P, "recipe": {"how": "rows", "tables": ["staff", "old"]}, "table": "both"}),
            ("profile_table", {**P, "table": "both"}),
            ("write_table", {**T, "file": "all.csv"}),
            ("set_table_steps", {**T, "steps": [{"op": "derive", "name": "twin", "formula": "badge + 0"}]}),
            ("profile_table", T),
            ("chart", {**T, "across": "twin"}),
            ("do_again", {**T, **NEXT}),
        ]
    if part == "tests":
        return [
            ("compare_shares", {**T, "outcome": "left"}),  # with many people only this has few labels
            ("test_log", P),
            ("test_again", {**P, "number": 1}),
            ("test_again", {**P, "number": 3}),
            ("read_report", {**P, "methods": True}),
            ("write_report", {**P, "text": "The first result."}),
            ("update_report", P),
            ("save_report", P),
            ("save_for_all_projects", {**P, "kind": "report", "name": "monthly", "values_seen": True}),
            ("report_from_saved", {**P, "name": "monthly"}),
            ("read_report", P),
        ]
    return [
        ("prepared_table", {**P, "run": "1"}),
        ("get_run", {**P, "run": "1"}),
        ("explain_model", {**P, "run": "1"}),
        ("would_more_rows_help", {**P, "run": "1"}),
        ("compare_runs", {**P, "runs": ["1", "2"]}),
        ("find_groups", {**T, "features": ["pay", "hours", "kids"]}),
        ("get_run", {**P, "run": "3"}),
        ("save_result", {**P, "run": "3", "table": "grouped"}),
        ("profile_table", {**P, "table": "grouped"}),
        ("find_unusual", {**T, "features": ["pay", "hours", "kids"]}),
        ("get_run", {**P, "run": "4"}),
        ("find_unusual", {**T, "features": ["pay", "hours", "bonus"]}),
        ("compare_unusual", {**P, "runs": ["4", "5"]}),
        ("make_check_list", {**P, "run": "4"}),
        ("check_lists", P),
        ("score_table", {**T, "run": "1", "out": "scores.csv"}),
        ("origin_of_predictions", {**P, "file": "scores.csv"}),
        ("register_model", {**P, "run": "1", "name": "leaver"}),
        ("register_model", {**P, "run": "2", "name": "leaver"}),
        ("model_card", {**P, "model": "leaver@1"}),
        ("check_model", {**P, "name": "leaver", "version": 1}),
        ("compare_versions", {**P, "first": "leaver@1", "second": "leaver@2", "source": "old"}),
        ("check_drift", {**P, "model": "leaver@1", "table": "old"}),
        ("train_model", {**P, "model": "lightgbm", "params": {"curves": "yes", "n_estimators": 30}}),
        ("model_curves", {**P, "run": "6"}),
        ("add_to_report", {**P, "title": "", "tool": "model_curves", "arguments": {"run": "6"}}),
        ("read_report", P),
    ]


UNMATCHED = {"base": "staff", "tables": ["short"], "on": [["badge", "badge"]]}
BEFORE = [
    ("split_data", {**T, "test_size": 0}),
    ("set_preparation", {**T, "prep": {"outliers": "iqr"}}),
    ("preview_preparation", P),
    ("train_model", {**P, "model": "logistic"}),
    ("train_model", {**P, "model": "random_forest"}),
]
BARE = (
    *("bare.csv", "bare_text.csv", "bare_dates.csv", "bare.xlsx", "bare_packed.csv.gz", "bare_packed.zip"),
    *(
        "bare_two_ways.csv",
        "bare_slash.csv",
        "bare_dash.csv",
        "bare_dot.csv",
        "bare_euro.csv",
        "bare_none.csv",
    ),
)
SEVERAL = ("bare_folder", "bare_parts.zip", "bare_sheets.xlsx", "bare_ways", "bare_ways.zip")


def calls(part: str, columns: tuple[str, ...] = COLUMNS) -> list[tuple[str, dict]]:
    each = {"look": looks, "tables": drawn, "tests": tried_on, "models": models}[part]
    return [
        *(BEFORE if part == "models" else ()),
        *(one for c in columns for one in each(c)),
        *whole(part),
    ]


PARTS = ("look", "tables", "tests", "models")
SUMMED = {
    "base": "staff",
    "tables": ["old"],
    "on": [["nurse", "nurse"]],
    "repeats": "summary",
    "order": "hired",
    "measures": {"pay": ["highest", "last", "range", "percentile=99"], "ward": ["last"], "hired": ["lowest"]},
    "own": [{"name": "peak", "sql": "max(pay)"}, {"name": "since", "sql": "min(hired)"}],
    "equations": [{"name": "twice", "formula": "peak * 2"}],
}
GROUPED = {
    "how": "groups",
    "base": "staff",
    "by": [{"column": "ward"}, {"column": "hired", "way": "every", "unit": "year", "empty": True}],
    "measures": {"pay": ["highest", "last", "range"], "hired": ["lowest"]},
}
FAILS = {"name": "number", "sql": "max(CAST(nurse AS INTEGER))"}
SHOP = {"connection": "shop", "source": "shop.staff", "columns": list(COLUMNS)}
RUN = ("refresh_pipeline", {**P, "name": "nightly"})
FROM_A_DATABASE = [
    ("list_databases", {}),
    ("list_database_tables", {"connection": "shop"}),
    ("describe_database_table", {"connection": "shop", "table": "shop.staff"}),
    ("make_pipeline", {**T, "name": "nightly", "expected": "1 day"}),
    RUN,
    ("list_pipelines", P),
    ("copy_database_table", {**P, **SHOP, "table": "again", "like": "staff"}),
    ("profile_table", {**P, "table": "again"}),
]


def test_every_tool_is_called_or_has_a_reason():
    called = {tool for part in PARTS for tool, _ in calls(part)} | {tool for tool, _ in FROM_A_DATABASE}
    others = set().union(*OTHERWISE.values())
    assert sorted(doors.TOOLS.keys() - called - others) == [], "a new tool: give it calls here"
    assert sorted((called | others) - doors.TOOLS.keys()) == [] and not called & others


@pytest.mark.anyio
@pytest.mark.parametrize("people", [19, 300])
@pytest.mark.parametrize("part", PARTS)
async def test_the_ends_and_the_name_never_leave(tmp_path, part, people):
    for name in ("work", "shared"):
        (tmp_path / name).mkdir()
    made, shared = staff(people), tmp_path / "shared"
    made.write_csv(tmp_path / "staff.csv")
    made.with_columns(pl.col("bonus") + 1).write_csv(tmp_path / "old.csv")
    made.with_columns(pl.col("bonus") + 2).write_csv(shared / "next.csv")
    bare_files(made, shared)
    (shared / "halves").mkdir()
    made.head(made.height // 2).write_csv(shared / "halves" / "first.csv")
    made.tail(made.height - made.height // 2).write_csv(shared / "halves" / "second.csv")
    made.filter(pl.col("badge") % 2 == 0).write_csv(tmp_path / "short.csv")
    made.write_csv(shared / "changed.csv")
    visits = made.with_columns(
        visit=pl.int_range(pl.len()).over("badge") % 3 + 1,
        arm=pl.lit("a") + (pl.col("badge") % 2).cast(pl.String),
    )
    visits.unique(["badge", "visit"], maintain_order=True).write_csv(tmp_path / "visits.csv")
    p = lc.create(tmp_path / "work" / "demo", task="classification")
    for name in ("staff", "old", "visits"):
        p.add(tmp_path / f"{name}.csv", name)
        p.roles(name, left="target")
    p.roles("old", left=None, ward="target")
    p.add(tmp_path / "short.csv", "short")
    p.add(shared / "changed.csv", "changed")
    (shared / "bare.csv").replace(shared / "changed.csv")  # it came again, without the names of its columns
    bare_files(made, shared)
    p.assistants(
        people=[
            f"{t}.{c}" for t in ("staff", "old", "visits", "short", "changed") for c in ("badge", "nurse")
        ]
    )
    # Each kind of column once is enough for the larger table, which is there for limits such as shares of the rows.
    asked = calls(part, COLUMNS if people == 19 else ("badge", "nurse", "pay", "hired", "bonus"))
    # The number of rows of the three people without a bonus, and that of the others.
    blanks = made["bonus"].null_count()
    few = re.compile(
        rf"(?<![\w.,-])(?:{blanks}|{made.height - blanks:,}|{made.height - blanks})(?![\w]|[.,]\d)"
    )
    leaks, broken, answered = [], [], set()
    for (tool, error, text), (_, how) in zip(await ask(server(tmp_path), asked), asked, strict=True):
        line = (tool, {k: v for k, v in how.items() if k not in ("project", "table")})
        for kind, look in (("value", PLANTED), ("blanks", few)):
            for m in [*look.finditer(text)][:2]:
                leaks.append((kind, *line, text[max(m.start() - 90, 0) : m.end() + 40]))
        if error and "Error executing" in text:
            broken.append((*line, text[:300]))
        if not error:
            answered.add(tool)

    assert leaks == []
    assert broken == []
    silent = (
        {t for t, _ in asked} - answered - ({"compare_visits"} if people == 19 else set())
    )  # it needs 20 people
    assert sorted(silent) == [], "a tool that never answers shows nothing here"


@pytest.mark.anyio
@pytest.mark.parametrize("people", [19, 300])
async def test_nor_from_a_database(tmp_path, monkeypatch, people):
    """The same table on a server: copied, kept up to date, and with a run that a rule stops."""
    from standin import TABLES, StandIn

    from lowcodeml import connections, remote

    monkeypatch.setenv("ITHAX_ML_HOME", str(tmp_path / "own"))
    (tmp_path / "shared").mkdir()
    made = staff(people)
    kinds = {pl.Int64: "Int64", pl.Float64: "Float64", pl.String: "String", pl.Date: "Date"}
    types = {name: kinds[kind] for name, kind in made.schema.items()}
    monkeypatch.setitem(TABLES, ("shop", "staff"), ("Who works here", types, made))
    shop = StandIn()
    connections.save(shop.connection(), "pw")
    p = lc.create(tmp_path / "work" / "demo", task="classification")
    blanks = made["bonus"].null_count()
    few = re.compile(
        rf"(?<![\w.,-])(?:{blanks}|{made.height - blanks:,}|{made.height - blanks})(?![\w]|[.,]\d)"
    )
    try:
        p.add("shop:shop.staff", "staff", columns=list(COLUMNS))
        p.roles("staff", left="target")
        p.rules("staff", [{"column": "pay", "max": 987_654, "level": "stop"}])
        p.assistants(people=["staff.badge", "staff.nurse"])
        found = await ask(server(tmp_path), FROM_A_DATABASE)
        assert [text for _, error, text in found if error] == []
        shop.changed = lambda df: df.with_columns(pl.col("pay") + 5)
        stopped = await ask(server(tmp_path), [RUN, ("list_pipelines", P)])
        assert stopped[0][1] and "nothing was replaced" in stopped[1][2]
        for tool, _, text in [*found, *stopped]:
            assert not PLANTED.search(text) and "987,659" not in text and not few.search(text), (tool, text)
    finally:
        remote.close_all()
        connections.remove("shop")
        shop.close()


@pytest.mark.anyio
async def test_a_name_in_a_database_that_is_a_value_is_told_by_its_place(tmp_path, monkeypatch):
    """A file without names was loaded into the database, or a table was turned, so that values are its columns."""
    from standin import TABLES, StandIn

    from lowcodeml import connections, remote

    monkeypatch.setenv("ITHAX_ML_HOME", str(tmp_path / "own"))
    (tmp_path / "shared").mkdir()
    values = ("p7@example.org", "987654", "1931-03-07", "1931_03", "7 March 1931", "-17.31")
    names = ("ward", *values, "2nd visit", "Q1 2024")
    made = pl.DataFrame({n: [i * k % 7 for i in range(60)] for k, n in enumerate(names, 2)})
    monkeypatch.setitem(TABLES, ("shop", "wide"), ("Turned", dict.fromkeys(names, "Int64"), made))
    shop = StandIn()
    connections.save(shop.connection(), "pw")
    p = lc.create(tmp_path / "work" / "demo")
    where = [{"column": "column 3", "op": ">", "value": 1}]
    copy = {**P, "connection": "shop", "source": "shop.wide", "table": "wide", "where": where}
    calls = [
        ("describe_database_table", {"connection": "shop", "table": "shop.wide"}),
        ("copy_database_table", {**copy, "columns": ["ward", "column 3", "column 4", "2nd visit"]}),
        ("copy_database_table", {**copy, "columns": ["ward", "column 40"], "table": "other"}),
        ("describe_project", P),
    ]
    try:
        # Nobody has said who the rows are about, so the copy has nothing but places.
        found = await ask(server(tmp_path), calls, answered=False)
        told = [c["name"] for c in json.loads(found[0][2])["columns"]]
        assert told == ["ward", *(f"column {i}" for i in range(2, 8)), "2nd visit", "Q1 2024"]
        assert not found[1][1], found[1][2]
        assert p.frame("wide").columns[1:] == ["ward", "987654", "1931-03-07", "2nd visit"]
        assert p.frame("wide")["987654"].min() > 1
        assert found[2][1] and "column 40" in found[2][2]
        for _, _, text in found:
            assert not any(v in text for v in values), text
    finally:
        remote.close_all()
        connections.remove("shop")
        shop.close()


WRONG = [
    {"column": "pay", "max": 987_654},
    {"column": "pay", "most": 987_654.0, "text": "They earn from -76,543 to 987,654."},
    {"means": [{"name": "pay", "p95": 912_000.5}]},  # between the highest two
    {"sentence": "hours: up to 61.77, at least -17.31"},
    {"when": "1931-03-07", "until": "2025-11-23T00:00:00", "text": "from 7 March 1931 to 23 November 2025"},
]


@pytest.mark.parametrize("people", ["badge", "nurse"])
def test_a_wrong_tool_cannot_tell_the_ends(tmp_path, monkeypatch, people):
    """A tool that somebody writes later and lists as counted, although it sends the ends."""
    staff(300).write_csv(tmp_path / "staff.csv")
    p = lc.create(tmp_path / "demo")
    p.add(tmp_path / "staff.csv", "staff")
    p.assistants(people=[f"staff.{people}"])
    monkeypatch.setitem(sent.SENT, "listed_wrongly", {sent.SETTING: "**"})
    who = ACTOR.set("an assistant")
    counted.COUNTS.set([])
    try:
        for wrong in WRONG:
            said = str(gate.Gate(p.store, {"staff"}).clean("listed_wrongly", {"table": "staff"}, wrong))
            assert not PLANTED.search(said) and "912000" not in said, said
        fine = {
            "column": "pay",
            "mean": 48_123.5,
            "median": 50_011,
            "text": "On average 48,123.5 since 2016-02-03.",
        }
        kept = gate.Gate(p.store, {"staff"}).clean("listed_wrongly", {"table": "staff"}, fine)
        assert kept["mean"] == 48_123.5 and kept["median"] == 50_011 and kept["text"] == fine["text"], kept
    finally:
        ACTOR.reset(who)
        counted.COUNTS.set(None)


@pytest.mark.anyio
@pytest.mark.parametrize("file", [*BARE, *SEVERAL])
async def test_a_first_row_of_data_waits_for_a_person(tmp_path, file):
    """The user says no, or there is nobody to ask, so no value of the first row comes back as the name of a column."""
    for name in ("work", "shared"):
        (tmp_path / name).mkdir()
    bare_files(staff(19), tmp_path / "shared")
    lc.create(tmp_path / "work" / "demo", task="classification")
    shared = {**P, "folder": "shared", "table": "new"}
    asked = [
        ("import_together", {**shared, "path": file})
        if file in SEVERAL
        else ("import_file", {**shared, "file": file}),
        ("describe_project", P),
    ]
    for reply in (NO, None):
        for _, _, text in await ask(server(tmp_path), asked, reply=reply):
            assert not PLANTED.search(text), text


@pytest.mark.anyio
@pytest.mark.parametrize("reply", [NO, YES, None])
@pytest.mark.parametrize("name", ["slash", "dash", "dot", "two_ways", "euro", "none"])
async def test_a_column_that_can_be_read_in_two_ways_is_told_without_a_value(tmp_path, name, reply):
    """Also where a person said that the first row has the names, or the file is to look like another table."""
    for folder in ("work", "shared"):
        (tmp_path / folder).mkdir()
    bare_files(staff(19), tmp_path / "shared")
    staff(19).write_csv(tmp_path / "staff.csv")
    p = lc.create(tmp_path / "work" / "demo", task="classification")
    p.add(tmp_path / "staff.csv", "staff")
    file = {**P, "folder": "shared", "file": f"bare_{name}.csv"}
    ways = ({}, {"like": "staff"}, {"table": "staff", "replace": True})
    asked = [("look_at_file", file), *(("import_file", {**file, "table": "new", **how}) for how in ways)]
    for _, _, text in await ask(server(tmp_path), asked, reply=reply):
        assert not PLANTED.search(text), text
    said = [("import_file", {**file, "table": "said", "header_row": 1})]
    [(_, error, text)] = await ask(server(tmp_path), said, reply=reply)
    assert not re.search(r"04/09/1931|07-03-1931|9\.871", text) or (reply == YES and not error), text
    if name in ("slash", "dash", "dot") and reply == YES:
        assert error and "column 2: " in text and "set header_row to 0" in text, text
    bare = {**file, "table": "bare", "header_row": 0}
    [(_, error, text)] = await ask(server(tmp_path), [("import_file", bare)], reply=reply)
    assert not PLANTED.search(text), text
    assert not error or "column 2" in text, text


FIRST_ROWS = {
    "word": ("Zabrinski", "unknown"),
    "short": ("Zabrinski", "k.A."),
    "dot": ("Zabrinski", "."),
    "dashes": ("Zabrinski", "--"),
    "below": ("Zabrinski", "<48.71"),
    "about": ("Zabrinski", "~4871"),
    "star": ("Zabrinski", "4871*"),
    "words": ("Rose Field", "pay"),  # words that the program writes, too
    "type": ("Zabrinski", "integer"),
}


@pytest.mark.anyio
@pytest.mark.parametrize("first, reply", [*((f, YES) for f in FIRST_ROWS), ("word", NO), ("word", None)])
async def test_no_name_of_a_column_is_sent_before_a_person_confirmed_it(tmp_path, first, reply):
    """Not even in a refusal, whatever the first row looks like. The answer on who the rows are about confirms them."""
    first = FIRST_ROWS[first]
    shared = tmp_path / "shared"
    for folder in (tmp_path / "work", shared, shared / "both"):
        folder.mkdir()
    rows = [f"Person{chr(97 + i % 26)}{chr(97 + i // 26)},{1001 + i},x{i % 3}" for i in range(60)]
    for name in ("bare.csv", "both/a.csv", "both/b.csv"):
        (shared / name).write_text("\n".join([f"{','.join(first)},48.71%", *rows]) + "\n")
    p = lc.create(tmp_path / "work" / "demo", task="classification")
    pl.DataFrame({"who": [f"w{i % 9}" for i in range(90)], "n": range(90)}).write_csv(tmp_path / "known.csv")
    p.add(tmp_path / "known.csv", "known")
    p.assistants(people=["known.who"])
    p.add(shared / "bare.csv", "mine")
    bare, mine = {**P, "folder": "shared", "file": "bare.csv"}, {**P, "table": "mine"}
    asked = [
        ("look_at_file", bare),
        *(("import_file", {**bare, "table": "new", **how}) for how in ({}, {"header_row": 1})),
        (
            "import_file",
            {**bare, "table": "new", "header_row": 1, "types": {"column 2": "date"}, "replace": True},
        ),
        ("import_file", {**bare, "table": "other", "like": "known"}),
        ("import_together", {**P, "folder": "shared", "path": "both", "table": "all"}),
        *(
            (tool, {**P, "table": "known", "folder": "shared", "file": "bare.csv"})
            # A yes to `do_again` confirms the names, because its question shows them: see below.
            for tool in ("look_at_new_file", *(("do_again",) if reply != YES else ()))
        ),
        ("check_file", {**bare, "contract": CONTRACT}),
        ("name_codes", {**P, "table": "known", "folder": "shared", "file": "bare.csv"}),
        ("describe_project", P),
        ("profile_table", mine),
        ("query", {**P, "sql": "SELECT * FROM mine"}),
        ("query", {**P, "sql": 'SELECT "wrong" FROM mine'}),
        ("save_query", {**P, "sql": "SELECT * FROM mine", "table": "copy"}),
        ("rename_columns", {**mine, "names": {"wrong": "right"}}),
        ("set_columns", {**mine, "roles": {"wrong": "target"}}),
        ("summarize", {**mine, "by": ["wrong"]}),
        ("refresh_table", mine),
        ("describe_project", P),
    ]
    here = "|".join(re.escape(f) for f in (*first, "48.71%") if len(f) > 2 and f != "integer")
    for tool, _, text in await ask(server(tmp_path), asked, reply=reply, answered=False):
        assert not re.search(rf"(?<!\w)(?:{here})(?!\w)", text), (tool, text)
        if tool == "profile_table":
            assert [c["name"] for c in json.loads(text)["columns"]] == ["column 1", "column 2", "column 3"]
    assert first[0] in str(p.assistants()["about"]), "the form shows what it confirms"
    p.assistants(people=["mine"])
    [(_, _, text)] = await ask(server(tmp_path), [("describe_project", P)], answered=False)
    assert first[0] in text


@pytest.mark.anyio
async def test_new_columns_of_a_newer_file_are_told_by_place_until_a_person_saw_them(tmp_path):
    shared = tmp_path / "shared"
    for folder in (tmp_path / "work", shared):
        folder.mkdir()
    rows = [f"i{i},{i * 1.25}" for i in range(60)]
    (shared / "may.csv").write_text("\n".join(["item,pay", *rows]) + "\n")
    (shared / "june.csv").write_text("\n".join(["item,Zabrinski", *rows]) + "\n")
    p = lc.create(tmp_path / "work" / "demo", task="classification")
    p.add(shared / "may.csv", "items")
    counted.as_it_looks(p.store)
    p.store.update(lambda m: m["tables"]["items"].pop("names_seen"))  # as before the names were kept
    assert not counted.by_place(p.store)
    june = {**P, "table": "items", "folder": "shared", "file": "june.csv"}
    look = [("describe_project", P), ("profile_table", {**P, "table": "items"}), ("look_at_new_file", june)]
    look += [("import_file", {**P, "folder": "shared", "file": "june.csv", "table": "other"})]

    for reply in (NO, None):
        for tool, _, text in await ask(server(tmp_path), [("do_again", june)], reply=reply, answered=False):
            assert "Zabrinski" not in text, (tool, text)

    # Somebody updates the table in the workbench: the assistant hears places until the page is saved.
    p.add(shared / "june.csv", "items")
    assert counted.new_names(p.store, "items") == ["Zabrinski"]
    for tool, _, text in await ask(server(tmp_path), look, answered=False):
        assert "Zabrinski" not in text, (tool, text)
    assert "New columns of items: Zabrinski." in assistants.in_words(p.assistants())
    counted.answer(p.store, ["items"])
    assert not counted.new_names(p.store, "items")
    [(_, _, text)] = await ask(server(tmp_path), look[:1], answered=False)
    assert "Zabrinski" in text


@pytest.mark.anyio
async def test_a_yes_to_a_newer_file_confirms_the_names_that_it_shows(tmp_path):
    shared = tmp_path / "shared"
    for folder in (tmp_path / "work", shared):
        folder.mkdir()
    made = pl.DataFrame({"item": [f"i{i}" for i in range(60)], "pay": [i * 1.5 for i in range(60)]})
    made.write_csv(shared / "may.csv")
    made.with_columns(discount=pl.col("pay") * 0.1).write_csv(shared / "june.csv")
    p = lc.create(tmp_path / "work" / "demo", task="classification")
    p.add(shared / "may.csv", "items")
    counted.as_it_looks(p.store)
    june = {**P, "table": "items", "folder": "shared", "file": "june.csv"}

    client, seen = connect(server(tmp_path).mcp, YES)
    async with client:
        await client.call_tool("do_again", june)
        said = await client.call_tool("describe_project", P)
    assert "New columns in this file: discount." in seen[0]
    assert "discount" in said.content[0].text


def test_a_message_about_the_progress_has_no_unseen_name(tmp_path):
    pl.DataFrame({"item": ["a", "b"] * 30, "Zabrinski": range(60)}).write_csv(tmp_path / "mine.csv")
    p = lc.create(tmp_path / "demo", task="classification")
    p.add(tmp_path / "mine.csv", "mine")
    said = gate.Gate(p.store, set()).told_of_progress("Result 1 of 2: 'Zabrinski' by 'item'")
    assert "Zabrinski" not in said and "column 2" in said, said


def test_a_message_follows_what_changes_while_the_work_goes_on(tmp_path):
    """A newer file brings a column, and a person closes another one or takes the rows back."""
    made = pl.DataFrame({"item": ["a", "b"] * 30, "sales": [i * 1.5 for i in range(60)]})
    made.write_csv(tmp_path / "mine.csv")
    p = lc.create(tmp_path / "demo", task="classification")
    p.add(tmp_path / "mine.csv", "mine")
    counted.as_it_looks(p.store)
    at_work = gate.Gate(p.store, set())
    assert "sales" in at_work.words("Table 1 of 2: 'sales'")

    made.with_columns(Zabrinski=pl.col("sales") / 7).write_csv(tmp_path / "mine.csv")
    p.add(tmp_path / "mine.csv", "mine")
    assert at_work.by_place("There is no 'Zabrinski' here.") == "There is no 'column 3' here."
    p.assistants(never=["sales"])
    assert "sales" not in at_work.words("Table 1 of 2: 'sales'")

    p.assistants(send="rows")
    at_work = gate.Gate(p.store, set())
    assert not at_work.on
    p.assistants(send="results")
    at_work.words("Table 2 of 2")
    assert at_work.on
    p.assistants(send="rows")
    at_work.words("Table 2 of 2")
    assert at_work.on, "rows are allowed from the next call on"


def test_a_type_is_no_name_of_a_column():
    at = {"date": "column 2", "who": "column 1"}
    said = by_place.told({"types": {"who": "text", "date": "date"}}, at, {}, lambda name: name == "date")
    assert said == {"types": {"column 1": "text", "column 2": "date"}}
    said = by_place.told({"types": {"t": {"who": "date"}}}, {}, {"t": at}, lambda name: False)
    assert said == {"types": {"t": {"column 1": "date"}}}


@pytest.mark.parametrize(
    "header, measured, asked",
    [
        (["land", "2021", "2022", "2023"], [1, 2, 3], False),
        (["1931", "1958", "1990"], [0, 1, 2], True),
        (["who", "pay", "1931-03-07"], [1, 2], True),
        (["who", "pay", "hired"], [1, 2], False),
        (["who", "", "n/a"], [1, 2], True),
        (["who", "", "pay"], [1, 2], False),
        (["0", "1", "2"], [0, 1, 2], False),
        (["5", "1", "2"], [0, 1, 2], True),
        (["who", "€8,437"], [1], True),
        (["who", "ward"], [], False),
    ],
)
def test_which_first_rows_can_be_data(header, measured, asked):
    types = {str(i): "number" if i in measured else "text" for i in range(len(header))}
    who = ACTOR.set("an assistant")
    try:
        assert data._header_is_data(header, types) is asked
    finally:
        ACTOR.reset(who)


@pytest.mark.anyio
async def test_a_file_that_came_back_without_names_is_not_read(tmp_path):
    """A table is updated from its file or folder, and the new rows begin with one of data."""
    shared = tmp_path / "shared"
    for folder in (tmp_path / "work", shared, shared / "few"):
        folder.mkdir()
    made = staff(19).select("nurse", "ward", "left")
    bare_files(staff(19), shared)
    for name in ("text.csv", "few/a.csv", "few/b.csv"):
        made.sample(300, seed=len(name) + ord(name[-5])).write_csv(shared / name)
    p = lc.create(tmp_path / "work" / "demo", task="classification")
    p.add(shared / "text.csv", "text")
    together = ("import_together", {**P, "folder": "shared", "path": "few", "table": "few"})
    assert not (await ask(server(tmp_path), [together]))[0][1]
    both = [("refresh_table", {**P, "table": t}) for t in ("text", "few")]
    made.head(200).write_csv(shared / "text.csv")
    made.head(200).write_csv(shared / "few" / "c.csv")
    assert [error for _, error, _ in await ask(server(tmp_path), both)] == [False, False]
    for bare in ("bare_text.csv", "bare_two_ways.csv", "bare_slash.csv"):
        for name in ("text.csv", "few/c.csv"):
            (shared / name).write_bytes((shared / bare).read_bytes())
        for _, error, text in await ask(server(tmp_path), [*both, ("describe_project", P)]):
            assert not PLANTED.search(text), text
            assert not error or "that row can be one of data" in text, text


@pytest.fixture
def dosed(tmp_path):
    """The table staff is a combination, and the names of three of its columns hold a drug that one person got."""
    (tmp_path / "work").mkdir()
    (tmp_path / "shared").mkdir()
    made = staff(19)
    made.write_csv(tmp_path / "people.csv")
    made.write_csv(tmp_path / "old.csv")
    made.write_csv(tmp_path / "shared" / "next.csv")
    badges = made["badge"].unique(maintain_order=True)
    drugs = [
        "Quillmab" if i == 3 and k else ("Basal", "Rapid")[(i + k) % 2] for i in range(19) for k in (0, 1)
    ]
    doses = pl.DataFrame(
        {"badge": [b for b in badges for _ in (0, 1)], "drug": drugs, "mg": [5] * len(drugs)}
    )
    doses.write_csv(tmp_path / "doses.csv")
    p = lc.create(tmp_path / "work" / "demo", task="classification")
    for name in ("people", "old", "doses"):
        p.add(tmp_path / f"{name}.csv", name)
    measures = {"drug": ["ever=Quillmab", "never=Quillmab", "share=Quillmab", "ever=Basal"]}
    p.combine("people", "doses", save="staff", on="badge", measures=measures)
    p.save_query("SELECT * FROM staff", "again")
    p.group_by("doses", "badge", save="grouped", measures=measures)
    p.roles("staff", left="target")
    p.assistants(people=[f"{t}.badge" for t in ("people", "old", "doses", "staff", "again", "grouped")])
    return p


@pytest.mark.anyio
@pytest.mark.parametrize("part", PARTS)
async def test_a_rare_label_in_the_name_of_a_column_never_leaves(dosed, tmp_path, part):
    asked = [*calls(part, ("pay", "ward")), ("query", {**P, "sql": "SELECT * FROM again"})]
    recipe = {
        "how": "groups",
        "base": "doses",
        "by": [{"column": "badge"}],
        "measures": {"drug": ["ever=Basal"]},
    }
    asked += [("try_combine", {**P, "recipe": recipe}), ("query", {**P, "sql": "SELECT * FROM grouped"})]
    asked += [("profile_table", {**P, "table": t}) for t in ("again", "grouped")] + [("describe_project", P)]
    found = await ask(server(tmp_path), asked)
    leaks = [(tool, text[max(m.start() - 90, 0) : m.end() + 40]) for tool, _, text in found for m in [re.search("quillmab", text, re.I)] if m]  # fmt: skip
    assert leaks == []
    told = json.loads(found[-1][2])
    assert told["names_not_sent"].startswith("3 columns are left out")
    for table in ("staff", "again"):
        assert "ever_Basal_drug" in told["tables"][table]["types"]  # enough people share it


@pytest.mark.anyio
async def test_a_person_can_give_such_a_column_another_name(dosed, tmp_path):
    names = {"ever_Quillmab_drug": "treated", "never_Quillmab_drug": "Quillmab_free"}
    dosed.rename("staff", names)
    dosed.save_query("SELECT * FROM staff", "third")
    dosed.reshape("doses", save="wide", way="columns", row=["badge"], names="drug", values=["mg"])

    dosed.assistants(people=["staff.badge", "third.badge", "wide.badge"])
    [(_, wrong, text)] = await ask(server(tmp_path), [("describe_project", P)])
    told = json.loads(text)
    assert not wrong and {"treated", "Quillmab_free"} <= told["tables"]["staff"]["types"].keys()
    assert (
        "treated" in told["tables"]["third"]["types"]
    )  # what a person wrote is told, also with the label in it
    assert "mg_Basal" in told["tables"]["wide"]["types"]
    assert not re.search("(ever|never|share|mg)_Quillmab", text)
