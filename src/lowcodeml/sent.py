"""Where the count of people behind each number of an answer to an assistant comes from.

A number leaves in a project with "results only" when this list says how the people behind it were counted, and when the
count was really made in that call. A number that is not on the list stays here. So a tool that nobody thought of yet
sends no number at all, and a new number of an old tool is missed at once instead of telling about one person.

Each tool has lines for one or more of four ways:

- SETTING: no row is behind it. A setting, a name, a time of day, the size of a file.
- ALL: it is about all rows of the table, or of its filter. The gate counts the people in them.
- GROUPS: it is about groups, and those were made with `counted`, which leaves out groups of a few people.
- GATE: a function of `gate.SHAPES` looks at each one by itself.

A line names the keys of the answer. `a.b` is the key b in a, `*` any key, and `a.**` everything in a.
"""

from __future__ import annotations

import functools
from collections.abc import Sequence

SETTING, ALL, GROUPS, GATE = "setting", "all rows", "groups", "the gate"

# Every tool may give these: they tell about the program, its files and its records.
ANYWHERE = (
    "id run run_id runs version versions revision seed seconds created made made_of made_from saved imported changed "
    "bytes sha256 contract_sha256 input_sha256 inputs.* file path folder job done stage formula where filter code next"
)
SCOPE = "note notes warnings scope.note scope.notes scope.groups scope.total scope.used scopes.*"
TEST = (
    f"{SCOPE} question method estimand sentence verdict doubt estimate interval p df statistic se detail checks.** n.** "
    "effect.** p_value null_value repeat_of earlier.** text missing_by_column.** adjusted smallest_effect.** family.**"
)
RUN = "**"  # a run learned from all rows of its table, and `gate._run` looks at what it says about groups
CATEGORIES = "groups pairs left_out_count left_out_rows blank missing"

SENT: dict[str, dict[str, str]] = {
    # projects
    "list_projects": {},
    "create_project": {},
    "practice_project": {},
    "rename_project": {},
    "set_project_task": {},
    "describe_project": {
        GATE: "tables.** active_split.** split.**",
        ALL: "runs.score.**",
        SETTING: "folder runs hidden_runs **.step",
    },
    "disk_space": {SETTING: "**"},
    "free_disk_space": {SETTING: "**"},
    "storage": {SETTING: "**"},
    "change_storage": {SETTING: "**"},
    "wait_for_job": {},  # the answer counts as that of the tool whose work it was
    "finish_job": {},
    "cancel_job": {},
    # data
    "list_files": {SETTING: "**"},
    "import_file": {GATE: "rows rows_before rows_after notes"},
    "import_together": {GATE: "rows rows_before rows_after notes"},
    "refresh_table": {GATE: "rows rows_before rows_after notes said"},
    "list_databases": {SETTING: "**"},
    "list_database_tables": {SETTING: "tables.rows more"},  # what the server has on record, rounded
    "describe_database_table": {SETTING: "**"},
    "copy_database_table": {GATE: "rows rows_before rows_after notes remote.*"},
    "list_pipelines": {GATE: "pipelines.**"},
    "make_pipeline": {GATE: "**"},
    "refresh_pipeline": {GATE: "rows.**"},
    "look_at_file": {GATE: "rows parts.** questions.** columns.** does_not_fit", SETTING: "settings.**"},
    "look_at_new_file": {GATE: "rows before.** says", SETTING: "hangs.** units missing new fits"},
    "do_again": {GATE: "tables.** words", SETTING: "results.place results.changed moved.** fixed"},
    "profile_table": {GATE: "columns.** before.** after.**", ALL: f"{SCOPE} total target_relation.**"},
    "set_columns": {ALL: "rows ids most usual notes text warnings"},
    "name_outcomes": {ALL: "**"},
    "rename_columns": {SETTING: "**"},
    "change_from_base": {SETTING: "**"},
    "name_codes": {SETTING: "**"},
    "column_origin": {SETTING: "**"},
    "find_near_records": {SETTING: "together.**", ALL: "compared likely perhaps equal"},
    "split_column": {SETTING: "at"},
    "similar_spellings": {GATE: "groups.** values rows", SETTING: "times", ALL: f"{SCOPE} more"},
    "check_formula": {ALL: f"{SCOPE} blank looked_at"},
    "check_rules": {GATE: "rules.** status", ALL: SCOPE},
    "set_table_rules": {GATE: "rules.** status", ALL: SCOPE},
    "check_file": {GATE: "rows checks.** status"},
    "suggest_cleaning": {GATE: "**"},
    "suggest_fills": {ALL: "**"},
    "preview_table_step": {GATE: "before.** after.** rows_before rows_after changed.**", ALL: SCOPE},
    "set_table_steps": {GATE: "steps.** rows rows_before rows_after"},
    "query": {GATE: "rows"},
    "save_query": {GATE: "rows"},
    "try_combine": {GATE: "**"},
    "try_own_summary": {},
    "save_combine": {GATE: "rows"},
    "save_unmatched": {GATE: "rows"},
    "suggest_names": {},
    "try_reshape": {
        GATE: "rows rows_before",
        ALL: "columns_after columns_before warnings notes",
        SETTING: "most",
    },
    "save_reshape": {GATE: "rows"},
    "remove_table": {},
    "month_filters": {GROUPS: "after.** before.** months.** quarters.** years.**"},
    "write_table": {ALL: "rows", SETTING: "columns sheets"},
    "saved_things": {GATE: "values_in_it", SETTING: "**"},
    "save_for_all_projects": {GATE: "values_in_it", SETTING: "**"},
    "use_saved_fixes": {
        GATE: "looked_at removed steps.** rows rows_before rows_after",
        SETTING: "columns.** added names.** saved.**",
    },
    "add_saved_file": {GATE: "values_in_it", SETTING: "**"},
    "write_saved_file": {SETTING: "**"},
    "delete_saved_thing": {SETTING: "**"},
    # explore
    "overview": {
        ALL: f"{SCOPE} rows used columns pairs findings.** looked.** questions.** by_person.** rows_per_person total "
        "hint most_rows not_ranked.** smallest with_compared with_found with_smallest found in_order nothing",
        SETTING: "id more aside too_few class",
    },
    "about_column": {
        ALL: f"{SCOPE} text.** sentence counts edges compared hint odd link.** with.** time.** total median middle rows"
    },
    "stands_out": {GROUPS: "**"},
    "compare_tables": {ALL: "**"},
    "summarize": {GROUPS: f"{SCOPE} rows overall groups total", SETTING: "categories_without_rows"},
    "chart": {GROUPS: "result.** pairs.**", SETTING: "settings.** rules left_out"},
    "list_borders": {SETTING: "**"},
    "saved_charts": {SETTING: "**"},
    "save_chart": {SETTING: "**"},
    "list_dashboards": {SETTING: "**"},
    "read_dashboard": {GROUPS: "charts.** rows", SETTING: "filters.**"},
    "add_to_dashboard": {SETTING: "charts"},
    "value_spread": {
        GROUPS: f"{SCOPE} {CATEGORIES} groups.** counts edges mean median q1 q3 quartiles sentence used total",
    },
    "averages": {GROUPS: f"{SCOPE} {CATEGORIES} groups.** overall sentence doubt used total"},
    "grouped_bars": {GROUPS: f"{SCOPE} {CATEGORIES} groups.** series sentence doubt used total"},
    "explain_change": {
        GROUPS: f"{TEST} before.** after.** average.** segments.** parts.** rate mix",
        SETTING: "number",
    },
    "describe_groups": {GATE: "columns.** rows.** sentence notes n groups.**"},
    "compare_groups": {
        GROUPS: f"{TEST} groups.** pairs.** averages.** average_before chance orders.**",
        SETTING: "number limits.** range_level",
    },
    "compare_visits": {GROUPS: f"{TEST} visits.** averages.** lines.**", SETTING: "number main_visit"},
    "compare_shares": {GROUPS: f"{TEST} groups.** pairs.**", SETTING: "number expected"},
    "compare_ab": {GROUPS: f"{TEST} groups.** visitors.** chance", SETTING: "number planned"},
    "compare_steps": {GROUPS: f"{TEST} groups.**", SETTING: "number"},
    "check_agreement": {
        ALL: f"{TEST} same_share seen chance spread correlation limits.**",
        SETTING: "number",
    },
    "survey_estimates": {GROUPS: f"{TEST} groups.** pairs.** terms.** references.**", SETTING: "number"},
    "time_trend": {GROUPS: f"{TEST} total_change carry", SETTING: "number season every"},
    "plan_rows": {SETTING: "**"},
    "relate_columns": {
        GATE: "table.**",
        ALL: f"{TEST} name without_layers layers_differ_p",
        SETTING: "number",
    },
    "regression": {
        ALL: f"{TEST} averages.** pairs.** terms.** adjusted_r_squared r_squared references.** spread extra_spread alike "
        "clusters one_effect_p by_step.** sets marginal_effects.** pseudo_r_squared",
        SETTING: "number",
    },
    "time_from_dates": {ALL: "**"},
    "survival_curves": {
        GROUPS: f"{TEST} curves.** pairs.** hazard_ratio.** difference.** usual_watch upto smooth.** at.**",
        SETTING: "number moments after",
    },
    "survival_table": {
        GROUPS: f"{TEST} rows.** usual_watch references.** reference complete",
        SETTING: "number moments",
    },
    "survival_factors": {
        ALL: f"{TEST} terms.** references.** at.** together.** usual_watch",
        SETTING: "number",
    },
    "test_log": {GATE: "p p_adjusted p_holm note", SETTING: "number repeat_of"},
    "test_again": {},  # the answer counts as that of the test that is done again
    "set_question": {ALL: "**"},
    "clustermap": {
        GROUPS: f"{SCOPE} rows averages values sizes total value found.** pairs.**",
        SETTING: "looked_at of_columns",
    },
    "time_pattern": {
        GROUPS: f"{SCOPE} periods filled value trend season_strength series_total longer sentence lags.** chance_limit "
        "effects.** season_p second.**",
        SETTING: "season lag every",
    },
    "find_groups": {ALL: RUN},
    "name_groups": {ALL: RUN},
    "find_unusual": {ALL: RUN},
    "compare_unusual": {ALL: "**"},
    "make_check_list": {ALL: "**"},
    "check_lists": {GATE: "**"},
    "read_check_list": {GATE: "**"},
    "save_result": {ALL: "rows"},
    # models
    "split_data": {
        GATE: "rows.** outcome_rows.** excluded copies",
        ALL: "found.** related.** text notes warnings partners different",
        SETTING: "settings.** ahead test_size folds",
    },
    "model_options": {SETTING: "**"},
    "add_metric": {SETTING: "**"},
    "set_preparation": {SETTING: "**"},
    "preview_preparation": {ALL: "**"},
    "prepared_table": {ALL: "rows notes columns.did", SETTING: "columns.**"},
    "network_options": {SETTING: "**"},
    "get_network": {SETTING: "**"},
    "check_network": {SETTING: "**"},
    "save_network": {SETTING: "**"},
    "train_model": {ALL: RUN},
    "get_run": {ALL: RUN},
    "note_run": {SETTING: "**"},
    "compare_runs": {ALL: RUN},
    "score_by_group": {GROUPS: "**"},
    "find_weak_spots": {
        GROUPS: "weak.** harder.** sentence",
        ALL: "rows relative groups_tried findable.** findable_words",
        SETTING: "asked.**",
    },
    "try_known_step": {GATE: "steps.**", ALL: "words left_out", SETTING: "fewest"},
    "would_more_rows_help": {
        ALL: "steps.** verdict sentence gain apart.** simple",
        SETTING: "asked.** metric higher_is_better kept",
    },
    "check_answer_rules": {},  # a rule can be about the rows of one person
    "set_answer_rules": {SETTING: "answer_rules.** words.**"},
    "explain_model": {ALL: "**"},
    "explain_prediction": {},
    "try_row": {ALL: "**"},
    "column_effect": {GROUPS: "**"},
    "model_curves": {GATE: "**"},
    "rows_to_handle": {GATE: "**"},
    "largest_errors": {},
    "backtest": {ALL: "**"},
    "final_evaluation": {ALL: "**"},
    # deploy
    "forecast": {ALL: "**"},
    "keep_forecast": {ALL: "**"},
    "kept_forecasts": {ALL: "**"},
    "correct_forecast": {ALL: "**"},
    "compare_forecast": {ALL: "**"},
    "score_table": {ALL: "rows notes"},
    "export_run": {SETTING: "**"},
    "register_model": {ALL: "**"},
    "model_card": {ALL: "**"},
    "compare_versions": {ALL: "**"},
    "origin_of_predictions": {SETTING: "**"},
    "train_again": {ALL: "added rows left_out.** words notes"},
    "check_model": {ALL: "**"},
    "promote_model": {SETTING: "**"},
    "rollback_model": {SETTING: "**"},
    "add_model": {SETTING: "**"},
    "withdraw_model": {SETTING: "**"},
    "put_back_model": {SETTING: "**"},
    "check_drift": {ALL: "**"},
    "model_in_use": {GATE: "**"},
    "add_outcomes": {ALL: "**"},
    "outcomes_arrive": {SETTING: "**"},
    "draft_contract": {ALL: "contract"},
    # report
    "add_to_report": {SETTING: "count"},
    "read_report": {GATE: "**"},
    "write_report": {GATE: "text reads"},
    "update_report": {GATE: "**"},
    "report_from_saved": {SETTING: "**"},
    "save_report": {GATE: "holds", SETTING: "results"},
}


@functools.cache
def _parts(lines: str) -> tuple[tuple[str, ...], ...]:
    return tuple(tuple(one.split(".")) for one in lines.split())


@functools.cache
def way_of(tool: str, path: tuple[str, ...]) -> str | None:
    """How the people behind the number at this place are counted. None: nobody does, so it stays here."""
    if any(_fits(line, path) for line in _parts(ANYWHERE)):
        return SETTING
    found = {
        way: max((len(line) for line in _parts(lines) if _fits(line, path)), default=0)
        for way, lines in SENT.get(tool, {}).items()
    }
    # The line that says most about the place counts: `table.**` before `**`.
    way = max(found, key=lambda w: found[w], default=None)
    return way if way and found[way] else None


def _fits(line: Sequence[str], path: Sequence[str]) -> bool:
    """Whether a line of the list names this place, at any depth of the answer."""
    inside = line[-1] == "**"
    line = line[:-1] if inside else line
    starts = range(len(path) - len(line) + 1)
    if not inside:
        starts = starts[-1:]
    return any(all(a in ("*", b) for a, b in zip(line, path[at:], strict=False)) for at in starts)
