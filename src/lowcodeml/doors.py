"""One list of the ways into the program: every action of the browser, every command and every tool of an assistant.

A new action or command needs an entry here: the tool that does the same, or the reason why assistants have none.
`tests/test_doors.py` compares the lists with the program, and the table of tools in the guide is written from here."""

from __future__ import annotations

from .portable import PipelineError

GROUPS = {
    "projects": "Projects",
    "data": "Data",
    "explore": "Explore",
    "model": "Models",
    "deploy": "Use a model",
    "report": "Report",
}

# Each tool: its group, and what is written into the record of the project when an assistant has used it.
TOOLS: dict[str, tuple[str, str]] = {
    "list_projects": ("projects", "Listed the projects"),
    "create_project": ("projects", "Made the project"),
    "set_project_task": ("projects", "Changed what the project predicts"),
    "describe_project": ("projects", "Read what is in the project"),
    "disk_space": ("projects", "Read how much space is used"),
    "free_disk_space": ("projects", "Freed disk space"),
    "wait_for_job": ("projects", "Waited for running work"),
    "finish_job": ("projects", "Ended a search and kept the best"),
    "cancel_job": ("projects", "Stopped running work"),
    "list_files": ("data", "Listed data files"),
    "import_file": ("data", "Imported a file"),
    "profile_table": ("data", "Read a profile"),
    "set_columns": ("data", "Read or set types and uses of columns"),
    "name_outcomes": ("data", "Looked at or named outcomes"),
    "rename_columns": ("data", "Gave columns new names"),
    "column_origin": ("data", "Read where a column comes from"),
    "similar_spellings": ("data", "Looked for similar spellings"),
    "check_formula": ("data", "Tried a formula"),
    "check_rules": ("data", "Checked the rules of a table"),
    "set_table_rules": ("data", "Set the rules of a table"),
    "check_file": ("data", "Checked a file against a contract"),
    "suggest_cleaning": ("data", "Looked for faults to clean"),
    "suggest_fills": ("data", "Looked for ways to fill blanks"),
    "preview_table_step": ("data", "Tried a table step"),
    "set_table_steps": ("data", "Set the table steps"),
    "query": ("data", "Asked with SQL"),
    "save_query": ("data", "Saved a query as a table"),
    "try_combine": ("data", "Tried a combination of tables"),
    "save_combine": ("data", "Saved a combination as a table"),
    "try_reshape": ("data", "Tried columns as rows, or back"),
    "save_reshape": ("data", "Saved a reshaped table"),
    "remove_table": ("data", "Removed a table"),
    "month_filters": ("data", "Read the months of a date"),
    "overview": ("explore", "Read an overview of the table"),
    "summarize": ("explore", "Read a summary"),
    "chart": ("explore", "Read a chart"),
    "saved_charts": ("explore", "Listed the saved charts"),
    "save_chart": ("explore", "Saved a chart"),
    "list_dashboards": ("explore", "Listed the dashboards"),
    "read_dashboard": ("explore", "Read a dashboard"),
    "add_to_dashboard": ("explore", "Added a chart to a dashboard"),
    "value_spread": ("explore", "Read how values are spread"),
    "averages": ("explore", "Read averages"),
    "grouped_bars": ("explore", "Compared two labels"),
    "explain_change": ("explore", "Tested a change between two periods"),
    "describe_groups": ("explore", "Described groups side by side"),
    "compare_groups": ("explore", "Tested a difference between groups"),
    "compare_visits": ("explore", "Tested two arms over several visits"),
    "relate_columns": ("explore", "Tested two columns together"),
    "regression": ("explore", "Fitted a regression"),
    "survival_curves": ("explore", "Compared how long until something happens"),
    "survival_factors": ("explore", "Looked for what makes it happen sooner"),
    "test_log": ("explore", "Listed the tests done"),
    "clustermap": ("explore", "Read a map of related columns"),
    "time_pattern": ("explore", "Read the trend and the season"),
    "find_groups": ("explore", "Looked for groups of similar rows"),
    "name_groups": ("explore", "Named groups"),
    "find_unusual": ("explore", "Looked for unusual rows"),
    "compare_unusual": ("explore", "Compared searches for unusual rows"),
    "save_result": ("explore", "Saved groups or scores as a table"),
    "split_data": ("model", "Set test rows aside"),
    "model_options": ("model", "Listed models and settings"),
    "add_metric": ("model", "Made a score"),
    "set_preparation": ("model", "Set the preparation"),
    "preview_preparation": ("model", "Tried the preparation"),
    "network_options": ("model", "Listed networks and their parts"),
    "get_network": ("model", "Read a network"),
    "check_network": ("model", "Checked a network"),
    "save_network": ("model", "Saved a network"),
    "train_model": ("model", "Trained a model"),
    "get_run": ("model", "Read a run"),
    "note_run": ("model", "Wrote a note about a run"),
    "compare_runs": ("model", "Compared runs"),
    "score_by_group": ("model", "Read scores per group"),
    "explain_model": ("model", "Read what a model looks at"),
    "explain_prediction": ("model", "Read why a row got its answer"),
    "try_row": ("model", "Tried a row by hand"),
    "column_effect": ("model", "Read the effect of a column"),
    "rows_to_handle": ("model", "Read what a limit would find"),
    "largest_errors": ("model", "Read the largest errors"),
    "backtest": ("model", "Read past forecasts"),
    "final_evaluation": ("model", "Scored a model on the test rows"),
    "forecast": ("deploy", "Read a forecast"),
    "score_table": ("deploy", "Wrote predictions to a file"),
    "export_run": ("deploy", "Exported a run"),
    "register_model": ("deploy", "Registered a model version"),
    "check_model": ("deploy", "Checked a model version"),
    "promote_model": ("deploy", "Made a model version live"),
    "rollback_model": ("deploy", "Returned to an earlier model version"),
    "check_drift": ("deploy", "Checked new rows for drift"),
    "model_in_use": ("deploy", "Read how a model does in use"),
    "add_outcomes": ("deploy", "Added real outcomes"),
    "draft_contract": ("deploy", "Drafted a data contract"),
    "add_to_report": ("report", "Added a result to the report"),
    "read_report": ("report", "Read the report"),
    "write_report": ("report", "Wrote a heading or a text for the report"),
    "update_report": ("report", "Worked results of the report out again"),
    "save_report": ("report", "Saved the report as a file"),
}

# The tools that write something into the project. A test compares them with the hints that the server gives.
CHANGES = {
    "name_outcomes",
    "rename_columns",
    "set_table_rules",
    "save_reshape",
    "compare_visits",
    "create_project",
    "set_project_task",
    "import_file",
    "set_columns",
    "set_preparation",
    "set_table_steps",
    "save_query",
    "save_combine",
    "remove_table",
    "free_disk_space",
    "save_chart",
    "add_to_dashboard",
    "explain_change",
    "describe_groups",
    "compare_groups",
    "relate_columns",
    "regression",
    "survival_curves",
    "survival_factors",
    "find_groups",
    "name_groups",
    "find_unusual",
    "compare_unusual",
    "save_result",
    "add_to_report",
    "write_report",
    "update_report",
    "save_report",
    "split_data",
    "add_metric",
    "save_network",
    "train_model",
    "note_run",
    "final_evaluation",
    "score_table",
    "export_run",
    "register_model",
    "promote_model",
    "rollback_model",
    "add_outcomes",
    "finish_job",
    "cancel_job",
}

# ---- reasons why there is no tool

DRAWS = "it only draws or fills in the page"
KEPT = "the page remembers something for the person"
PERSON = "a person decides this"
CODE = "it runs or shows Python code, which a person has to allow"
MACHINE = "it is about this computer, not about a project"
FILES = "it writes a file for a person at the command line"
WHY = (DRAWS, KEPT, PERSON, CODE, MACHINE, FILES)

# What the browser and the server can call: `actions.py`.
ACTIONS: dict[str, str] = {
    "import": "import_file",
    "query": "query",
    "save_query": "save_query",
    "combine": "try_combine",
    "combine_sample": "try_combine",
    "save_combine": "save_combine",
    "profile": "profile_table",
    "suggest_cleaning": "suggest_cleaning",
    "preview_step": "preview_table_step",
    "blank_map": DRAWS,
    "suggest_fills": "suggest_fills",
    "fill_effect": DRAWS,
    "split": "split_data",
    "preview_prep": "preview_preparation",
    "train": "train_model",
    "add_metric": "add_metric",
    "score_runs": "add_metric",
    "find_groups": "find_groups",
    "find_unusual": "find_unusual",
    "save_result": "save_result",
    "save_copy": PERSON,
    "save_file": PERSON,
    "final_evaluation": "final_evaluation",
    "export": "export_run",
    "register": "register_model",
    "score": "score_table",
    "drift": "check_drift",
    "add_outcomes": "add_outcomes",
    "free_space": "free_disk_space",
    "task": "set_project_task",
    "types": "set_columns",
    "roles": "set_columns",
    "name_groups": "name_groups",
    "compare_unusual": "compare_unusual",
    "known_before": "set_columns",
    "steps": "set_table_steps",
    "prep": "set_preparation",
    "query_words": DRAWS,
    "write_query": DRAWS,
    "read_query": DRAWS,
    "try_query": DRAWS,
    "suggest_link": "try_combine",
    "column_values": DRAWS,
    "event_values": DRAWS,
    "queries": KEPT,
    "keep_query": KEPT,
    "drop_query": KEPT,
    "remember_query": KEPT,
    "kinds": "suggest_cleaning",
    "count_blanks": "profile_table",
    "find_values": DRAWS,
    "remove_table": "remove_table",
    "disk_space": "disk_space",
    "summarize": "summarize",
    "scatter": "chart",
    "histogram": "value_spread",
    "boxes": "value_spread",
    "averages": "averages",
    "chart": "chart",
    "dashboards": "list_dashboards",
    "dashboard": "read_dashboard",
    "saved_dashboard": "read_dashboard",
    "save_dashboard": PERSON,
    "add_to_dashboard": "add_to_dashboard",
    "rename_dashboard": PERSON,
    "copy_dashboard": PERSON,
    "filter_values": DRAWS,
    "delete_dashboard": PERSON,
    "find_kind": DRAWS,
    "saved_charts": "saved_charts",
    "save_chart": "save_chart",
    "open_chart": "chart",
    "delete_chart": PERSON,
    "grouped_bars": "grouped_bars",
    "density": "value_spread",
    "clustermap": "clustermap",
    "last_periods": DRAWS,
    "explain_change": "explain_change",
    "describe_groups": "describe_groups",
    "compare_groups": "compare_groups",
    "relate_categories": "relate_columns",
    "relate_numbers": "relate_columns",
    "regression": "regression",
    "survival_curves": "survival_curves",
    "survival_factors": "survival_factors",
    "test_log": "test_log",
    "note_run": "note_run",
    "summary": "get_run",
    "missing_columns": DRAWS,
    "backtest_view": "backtest",
    "beside": "compare_runs",
    "compare": "compare_runs",
    "contract": "draft_contract",
    "explain_row": "explain_prediction",
    "explain_rows": "explain_model",
    "forecast_view": "forecast",
    "gates": "check_model",
    "importance": "explain_model",
    "largest_errors": "largest_errors",
    "limit": "rows_to_handle",
    "live_use": "model_in_use",
    "partial_dependence": "column_effect",
    "promote": "promote_model",
    "rollback": "rollback_model",
    "row_form": DRAWS,
    "slices": "score_by_group",
    "time_pattern": "time_pattern",
    "tried_row": "add_to_report",
    "try_row": "try_row",
    "metrics": "model_options",
    "metric_code": CODE,
    "try_metric": "add_metric",
    "remove_metric": PERSON,
    "allow_code": CODE,
    "allow_file": CODE,
    "show_file": CODE,
    "networks": "network_options",
    "get_network": "get_network",
    "check_network": "check_network",
    "save_network": "save_network",
    "network_code": CODE,
    "delete_network": PERSON,
    "make_block": PERSON,
    "open_block": DRAWS,
    "renew_block": PERSON,
    "delete_block": PERSON,
    "independent": "set_columns",
    "count_once": "set_columns",
    "rows_per_id": "set_columns",
    "related_rows": "set_columns",
    "look_at_outcomes": "name_outcomes",
    "rename_outcomes": "name_outcomes",
    "rules": "set_table_rules",
    "check_rules": "check_rules",
    "check_formula": "check_formula",
    "origin": "column_origin",
    "kept_overview": "overview",
    "first_look": "overview",
    "overview": "overview",
    "set_aside": PERSON,
    "compare_visits": "compare_visits",
    "rename": "rename_columns",
    "forget_names": PERSON,
    "look_at_target": DRAWS,
    "suggest_prep": DRAWS,
    "reshape": "try_reshape",
    "save_reshape": "save_reshape",
    "similar": "similar_spellings",
    "update_report": "update_report",
    "pack_report": FILES,
}

# What a person can type: `ithax-ml …`.
COMMANDS: dict[str, str] = {
    "ui": MACHINE,
    "mcp": MACHINE,
    "gpu": MACHINE,
    "serve": MACHINE,
    "stream": MACHINE,
    "assistants": PERSON,
    "log": PERSON,
    "code": CODE,
    "create": "create_project",
    "add": "import_file",
    "query": "query",
    "chart": "chart",
    "dashboard": "read_dashboard",
    "combine": "try_combine",
    "types": "set_columns",
    "roles": "set_columns",
    "steps": "set_table_steps",
    "save": FILES,
    "clean": "suggest_cleaning",
    "fills": "suggest_fills",
    "profile": "profile_table",
    "space": "disk_space",
    "clustermap": "clustermap",
    "describe": "describe_groups",
    "survival": "survival_curves",
    "split": "split_data",
    "prepare": "set_preparation",
    "train": "train_model",
    "groups": "find_groups",
    "unusual": "find_unusual",
    "unusual-side-by-side": "compare_unusual",
    "name-groups": "name_groups",
    "metric": "add_metric",
    "network": "network_options",
    "runs": "describe_project",
    "note": "note_run",
    "compare": "compare_runs",
    "evaluate": "final_evaluation",
    "explain": "explain_model",
    "try": "try_row",
    "backtest": "backtest",
    "pattern": "time_pattern",
    "limit": "rows_to_handle",
    "importance": "explain_model",
    "effect": "column_effect",
    "export": "export_run",
    "score": "score_table",
    "check": FILES,
    "contract": "draft_contract",
    "drift": "check_drift",
    "live": "model_in_use",
    "summary": "get_run",
    "report": "save_report",
    "repeat": FILES,
    "lineage": FILES,
    "model": "register_model",
    "reshape": "try_reshape",
    "outcomes": "name_outcomes",
    "origin": "column_origin",
    "formula": "check_formula",
    "rules": "check_rules",
    "overview": "overview",
    "test": "compare_visits",
    "target": FILES,
}


def groups(chosen: str | list[str] | None) -> list[str] | None:
    """The groups that somebody named, such as "data,explore". The tools for projects are always among them, because
    every other one needs a project."""
    if not chosen:
        return None
    names = [
        n.strip().lower() for n in (chosen.split(",") if isinstance(chosen, str) else chosen) if n.strip()
    ]
    if wrong := [n for n in names if n not in GROUPS]:
        raise PipelineError(f"There is no group of tools '{wrong[0]}'. Groups: {', '.join(GROUPS)}.", "usage")
    return [g for g in GROUPS if g in names or g == "projects"]


def count(group: str) -> dict[str, int]:
    """How many tools a group has, and how many of them only read."""
    names = [t for t, (g, _) in TOOLS.items() if g == group]
    return {"all": len(names), "reading": sum(t not in CHANGES for t in names)}


READS_ONLY = (
    "This connection only reads: no table, model or report changes, and nothing is trained. Ithax-ML still keeps "
    "what it worked out, to be faster next time, and a record of the calls. Both count toward disk space."
)


def left_out(tool: str, read_only: bool, offered: list[str] | None) -> str | None:
    """Why a connection does not offer a tool, or None."""
    group = TOOLS[tool][0] if tool in TOOLS else None
    if read_only and tool in CHANGES:
        return "This connection only reads, so nothing can be changed, trained or tested through it"
    if offered is not None and group not in offered:
        titles = ", ".join(offered)
        return f"This connection only has the tools for: {titles}"
    return None


def did(tool: str) -> str:
    """What the assistant did, in words. A tool of a later version is called by its name."""
    return TOOLS[tool][1] if tool in TOOLS else f"Used {tool}"


def table(traits: dict[str, dict]) -> str:
    """The table of tools for the guide. `traits` says of each tool whether it changes something and whether it asks."""
    lines = ["| About | Tools |", "| --- | --- |"]
    for group, title in GROUPS.items():
        names = [
            f"`{t}`" + "*" * traits[t]["changes"] + " (asks)" * traits[t]["asks"]
            for t, (g, _) in TOOLS.items()
            if g == group
        ]
        lines.append(f"| {title} | {', '.join(names)} |")
    return "\n".join(lines)
