"""The list of things the browser can ask for. Background actions run as jobs in their own process."""

from __future__ import annotations

import contextlib
import inspect
import json
import shutil
import threading
from collections import OrderedDict
from collections.abc import Callable
from pathlib import Path
from typing import Any

import polars as pl

from . import (
    about,
    alone,
    beside,
    blanks,
    chartmaker,
    charts,
    check,
    checklist,
    clean,
    cluster,
    codes,
    combine,
    connections,
    dashboards,
    data,
    describe,
    explore,
    export,
    features,
    forecasting,
    formulas,
    insight,
    look,
    matches,
    measures,
    networks,
    notes,
    origin,
    outcomes,
    overview,
    own_code,
    parts,
    patterns,
    pipelines,
    places,
    queries,
    rare,
    refresh,
    registry,
    related,
    remote,
    renames,
    renewal,
    reshape,
    samples,
    schedule,
    scores,
    similar,
    space,
    sql,
    standout,
    stats,
    summary,
    survival,
    target,
    testlog,
    training,
    tryrow,
    versus,
    visits,
    watch,
)
from . import locked as test_rows
from . import rules as table_rules
from .portable import PipelineError
from .profile import profile
from .project import TASKS, Store, check_name
from .scoring import Scorer

Progress = Callable[[str, float | None], None]


def import_table(
    store: Store, path: str | Path, name: str | None = None, keep: bool = False, **options: Any
) -> dict:
    """Import a file, see `data.import_table`. An upload from the browser is removed once its rows are in the project,
    unless there is more to `keep` it for, such as other sheets."""
    result = data.import_table(store, path, name, **options)
    if not keep:
        drop_upload(store, Path(path))
    return result


_known = inspect.signature(data.import_table)  # so that `run_action` can refuse a setting that does not exist
import_table.__signature__ = _known.replace(  # type: ignore[attr-defined]
    parameters=[
        *_known.parameters.values(),
        inspect.Parameter("keep", inspect.Parameter.KEYWORD_ONLY, default=False),
    ]
)


def drop_upload(store: Store, path: Path) -> None:
    folder = path.parent
    if folder.parent == store.path / ".tmp" and folder.name.startswith("upload-"):
        shutil.rmtree(folder, ignore_errors=True)


def look_at_file(
    store: Store, path: str, like: str | None = None, progress: Progress | None = None, **options: Any
) -> dict:
    """What a file holds, before it is added. Nothing is saved. With `like`, it is read as the next file of that table."""
    (store.path / ".tmp").mkdir(exist_ok=True)
    before = None
    if like:
        entry = store.table_entry(like)
        given = {k: v for k, v in options.items() if v is not None}
        options = data.settings_like(store, like, Path(path)) | given
        before = lambda found: data.types_like(store, entry, found)  # noqa: E731
    say = progress or training.silent
    return look.look(path, folder=store.path / ".tmp", before=before, progress=say, **options)


def import_together(
    store: Store,
    sources: list[dict],
    name: str,
    source: str,
    progress: Progress | None = None,
    folder: dict | None = None,
    **options: Any,
) -> dict:
    """Several files, or several sheets or tables of files, as one table, see `parts.from_sources`. `folder` has the
    `path` of the folder when the sources are all its files, and the pattern `files` that chose them."""
    if folder:
        found = [Path(s["path"]) for s in sources]
        place = places.of_folder(Path(folder["path"]), found, folder.get("files"))
    else:
        place = places.of_files(store, sources)
    done = parts.import_together(
        store,
        parts.from_sources(sources),
        name,
        source=source,
        place=place,
        progress=progress or training.silent,
        **options,
    )
    for one in sources:
        drop_upload(store, Path(one["path"]))
    return done


def set_task(store: Store, task: str) -> dict:
    if task not in TASKS:
        raise PipelineError(f"Unknown task '{task}'. Use one of: {', '.join(TASKS)}.")

    before, locked = store.manifest()["task"], data.locks(store.manifest())

    def change(manifest: dict) -> None:
        if manifest["task"] != task:
            for entry in manifest["tables"].values():
                data.check_steps(entry["steps"], entry["roles"], task, kept=entry["steps"])
            manifest["task"] = task
            active = manifest.pop("active_split", None)
            if active:  # another question, but the rows stay locked
                manifest.setdefault("locks", {})[active["table"]] = active["id"]
            if task == "analysis" and (
                locked := data.locks(manifest)
            ):  # it needs every row; this is remembered
                released = {*manifest.get("released", []), *locked.values()}
                manifest["released"] = sorted(released)
                manifest.pop("locks", None)
            if task == "analysis":
                for entry in manifest["tables"].values():
                    entry.pop("locked", None)
                    entry.pop("unsure", None)

    store.update(change)
    if before != task:
        store.audit("purpose changed", before=before, after=task)
        if locked and task == "analysis":
            store.audit("test rows released", splits=sorted(locked.values()))
    return {"task": task}


def set_types(
    store: Store, table: str, types: dict, accept_blanks: bool = False, revision: int | None = None
) -> dict:
    return {"blanks": data.set_types(store, table, types, accept_blanks=accept_blanks, revision=revision)}


def set_roles(store: Store, table: str, roles: dict, revision: int | None = None) -> dict:
    data.set_roles(store, table, roles, revision)
    return {"roles": store.table_entry(table)["roles"], "once": data.counts_once(store, table)}


def set_steps(store: Store, table: str, steps: list, revision: int | None = None) -> dict:
    return {"steps": data.set_steps(store, table, steps, revision)}


def set_rules(store: Store, table: str, rules: list, revision: int | None = None) -> dict:
    return {"rules": table_rules.set_rules(store, table, rules, revision)}


def set_prep(store: Store, table: str, prep: dict | str | None, revision: int | None = None) -> dict:
    return {"prep": data.set_prep(store, table, prep, revision)}


def remove_table(store: Store, table: str) -> dict:
    """Take a table out of the project. Its files stay until `space.free_space`, because runs may need them."""
    store.table_entry(table)

    def change(manifest: dict) -> None:
        del manifest["tables"][table]
        data.unlock(manifest, table)
        matches.forget(manifest, table)

    store.update(change)
    store.audit("table removed", table=table)
    return {"removed": table}


def score(
    store: Store,
    source: str,
    model: str | None = None,
    run: str | None = None,
    output: str = "label",
    contract: str | None = None,
    name: str = "predictions.csv",
    reasons: int = 0,
    live: bool = False,
    skip_bad: bool = False,
    rename: dict[str, str] | None = None,
) -> dict:
    """Score a table of the project into its exports folder. `live` counts its rows as use of the model. With `skip_bad`
    rows with a value that does not fit go to a file beside it, instead of stopping the others. `rename` says which
    columns the model knows under another name: {column of the table: input of the model}."""
    if Path(name).name != name or name.startswith("."):
        raise PipelineError("The output needs a plain file name.")
    out = store.path / "exports" / name
    example = None
    if contract:
        meta = data.table_meta(store, contract)
        example = store.path / "data" / meta["id"] / meta["file"]
    recorder = None
    if live and (run or not model):
        raise PipelineError("Only a registered model has a record of its use.", "usage")
    if run:
        run_id = training.get_run(store, run)["id"]
        scorer = Scorer(store.path / "runs" / run_id, f"run {run_id}")
        scorer.learned = training.learned(store, training.get_run(store, run_id), scorer)
    elif model:
        folder = registry.resolve(store, model)
        registry.verify(folder)
        scorer = Scorer(folder, model)
    else:
        raise PipelineError("Choose a run or a registered model.")
    if live:
        recorder = watch.recorder_for(folder)
    columns = data.table_meta(store, source)["columns"]
    try:
        result = export.score_table_file(
            store,
            scorer,
            source,
            out,
            output=output,
            contract=example,
            reasons=reasons,
            recorder=recorder,
            with_ids=True,
            rejects=out.with_name(f"{out.stem}.rejected.csv") if skip_bad else None,
            rename=rename or (None if run else renames.remembered(store, renames.key_of(folder), columns)),
        )
        if rename and not run:  # files with the same columns are read the same way from now on
            renames.remember(store, renames.key_of(folder), columns, result["read_as"])
        export.note_scoring(store, scorer, source, result)
        return result
    finally:
        if recorder:
            recorder.close()


def describe_model(store: Store, model: str) -> dict:
    """The description for programmers (OpenAPI) that a service with this version shows."""
    from .serve import create_app

    return create_app(registry.resolve(store, model)).openapi()


def missing_columns(store: Store, table: str, model: str | None = None, run: str | None = None) -> dict:
    """The columns of a model that a table lacks, and those of the table that may be the same ones under another
    name."""
    if run:
        inputs = training.get_run(store, run)["spec"]["inputs"]
        return {**renames.proposals(store, table, inputs, {}), "said": {}}
    if not model:
        raise PipelineError("Choose a run or a registered model.")
    folder = registry.resolve(store, model)
    inputs = registry.read_json(folder / "manifest.json")["inputs"]
    shapes = registry.read_json(folder / "baseline.json")["columns"]
    said = renames.remembered(store, renames.key_of(folder), data.table_meta(store, table)["columns"])
    return {**renames.proposals(store, table, inputs, shapes, said), "said": said}


def forget_names(store: Store, table: str, model: str) -> dict:
    """Take back which columns stand for inputs of a model, for this table and files with the same columns."""
    folder = registry.resolve(store, model)
    renames.remember(store, renames.key_of(folder), data.table_meta(store, table)["columns"], {})
    return {"forgotten": True}


def rename(
    store: Store,
    table: str,
    names: dict[str, str] | None = None,
    tidy: bool = False,
    save: bool = False,
    revision: int | None = None,
) -> dict:
    """What new names for columns would touch, and with `save` those names."""
    return (
        renames.rename(store, table, names, tidy, revision)
        if save
        else renames.plan(store, table, names, tidy)
    )


def metric_code(store: Store) -> dict:
    """The text of metrics.py, so that the user can read it before allowing it."""
    return scores.metric_code(store, text=True)


def make_block(store: Store, graph: dict, nodes: list[str], name: str, about: str = "") -> dict:
    return networks.make_block(networks.plain(graph), nodes, name, about)


def open_block(store: Store, graph: dict, node: str) -> dict:
    return networks.open_block(networks.plain(graph), node)


def renew_block(store: Store, graph: dict, node: str) -> dict:
    return networks.renew_block(networks.plain(graph), node)


def delete_block(store: Store, name: str) -> dict:
    return networks.delete_block(name)


def tried_row(store: Store, model: str | int, **asked: Any) -> dict:
    """A row that was tried by hand, for the report."""
    from .report import finding_of

    return finding_of(store, "try_row", {"run": model, **asked})


def pack_report(store: Store, name: str = "report") -> dict:
    """The folder to repeat every number of the report, among the exports of the project."""
    from .pack import pack

    place, number = store.path / "exports" / check_name(name, "folder name"), 1
    while place.exists():
        number += 1
        place = place.with_name(f"{name}-{number}")
    return pack(store, place)


def network_code(store: Store, network: str | None = None, graph: dict | None = None) -> dict:
    return {"code": networks.network_code(store, network, graph)}


def drift_check(
    store: Store,
    model: str,
    source: str,
    warn: float = 0.1,
    alert: float = 0.25,
    min_rows: int = 1000,
    options: dict | None = None,
    rename: dict[str, str] | None = None,
) -> dict:
    folder = registry.resolve(store, model)
    scorer, baseline = Scorer(folder, model), registry.read_json(folder / "baseline.json")
    limits = {"warn": warn, "alert": alert, "min_rows": min_rows}
    with registry.rows_for(store, scorer, source, options, rename) as lf:
        return registry.drift(scorer, baseline, lf, **limits)


BACKGROUND: dict[str, Callable] = {
    "import": import_table,
    "copy_table": remote.copy_table,
    "update_copy": remote.update,
    "save_pipeline": pipelines.save,
    "refresh_pipeline": pipelines.refresh,
    "pipeline_proposal": pipelines.proposal,
    "import_together": import_together,
    "refresh": refresh.refresh,
    "look": look_at_file,
    "query": sql.query,
    "save_query": sql.save_query,
    "combine": combine.check,
    "combine_sample": combine.try_sample,
    "save_combine": combine.save,
    "alone": alone.rows,
    "save_alone": alone.save,
    "suggest_names": alone.suggest_names,
    "reshape": reshape.check,
    "save_reshape": reshape.save,
    "profile": profile,
    "suggest_cleaning": clean.suggest,
    "overview": overview.overview,
    "about": about.about,
    "stands_out": standout.stands_out,
    "blank_patterns": blanks.patterns,
    "compare_tables": versus.compare,
    "keep_differences": versus.keep,
    "preview_step": clean.preview_step,
    "check_rules": table_rules.check_table,
    "similar": similar.similar,
    "blank_map": clean.blank_map,
    "suggest_fills": clean.suggest_fills,
    "fill_effect": clean.fill_effect,
    "related_rows": related.related_rows,
    "split": training.make_split,
    "preview_prep": features.preview,
    "train": training.train,
    "add_metric": scores.add_metric,
    "score_runs": scores.score_runs,
    "find_groups": patterns.find_groups,
    "find_unusual": patterns.find_unusual,
    "save_result": patterns.save_result,
    "make_list": checklist.make_list,
    "read_list": checklist.read_list,
    "save_copy": data.save_copy,
    "save_file": data.save_file,
    "final_evaluation": training.final_evaluation,
    "export": export.export_run,
    "register": registry.register,
    "score": score,
    "drift": drift_check,
    "add_outcomes": watch.add_outcomes,
    "free_space": space.free_space,
    "update_report": renewal.prepare_all,
    "pack_report": pack_report,
}
IMMEDIATE: dict[str, Callable] = {
    "connections": remote.about,
    "read_address": lambda store, address: connections.parse_address(address),
    "test_connection": lambda store, connection, password=None: remote.page_test(connection, password),
    "save_connection": lambda store, connection, password=None, before=None: remote.page_save(
        connection, password, before
    ),
    "give_password": lambda store, connection, password: connections.give_password(connection, password),
    "remove_connection": lambda store, connection: remote.forget(connection),
    "remote_tables": lambda store, connection: remote.list_tables(connection),
    "remote_columns": lambda store, connection, table: remote.list_columns(connection, table),
    "remote_estimate": lambda store, connection, table, columns=None, where=None, since=None: remote.estimate(
        connection, table, columns, where, since
    ),
    "remote_preview": lambda store, connection, table, columns=None, where=None, since=None: remote.preview(
        connection, table, columns, where, since
    ),
    "pipelines": pipelines.overview,
    "pipeline_history": lambda store, name, limit=50: {"runs": pipelines.history(store, name, limit)},
    "pipeline_rows": pipelines.broken_rows,
    "pipeline_choices": pipelines.choices,
    "pipeline_schedule": lambda store, name, at="09:00", system=None: schedule.plan(store, name, at, system),
    "pipeline_standing": lambda store, name: (
        (found := schedule.standing(store, name)) | {"says": schedule.in_words(found)}
    ),
    "pipeline_back": pipelines.back,
    "accept_rows": test_rows.accept,
    "remove_pipeline": pipelines.remove,
    "allow_connection": connections.consent,
    "stop_remote": lambda store, connection: remote.stop(connection),
    "task": set_task,
    "types": set_types,
    "roles": set_roles,
    "name_groups": patterns.name_groups,
    "lists": checklist.lists,
    "compare_unusual": patterns.compare_unusual,
    "known_before": data.set_known_before,
    "codes": codes.to_name,
    "name_codes": codes.set_names,
    "names_from_file": codes.from_upload,
    "measures": measures.set_measures,
    "independent": related.set_independent,
    "count_once": data.set_counts_once,
    "rows_per_id": data.rows_per_id,
    "look_at_outcomes": outcomes.look,
    "rename_outcomes": outcomes.rename,
    "steps": set_steps,
    "rules": set_rules,
    "prep": set_prep,
    "query_words": queries.query_words,
    "write_query": queries.write_query,
    "read_query": queries.read_query,
    "try_query": queries.try_query,
    "suggest_link": queries.suggest_link,
    "column_values": queries.column_values,
    "event_values": lambda store, table, column: {
        "values": (values := data.event_choices(store, table, column)),
        "likely": data.likely_event(values),
    },
    "queries": queries.queries,
    "keep_query": queries.keep_query,
    "drop_query": queries.drop_query,
    "remember_query": queries.remember_query,
    "kinds": clean.kinds,
    "check_formula": formulas.check_formula,
    "origin": origin.origin,
    "count_blanks": clean.count_blanks,
    "find_values": clean.find_values,
    "remove_table": remove_table,
    "disk_space": space.disk_space,
    "summarize": explore.summarize,
    "scatter": explore.scatter,
    "histogram": charts.histogram,
    "boxes": charts.boxes,
    "averages": charts.averages,
    "chart": chartmaker.chart,
    "dashboards": dashboards.dashboards,
    "dashboard": dashboards.dashboard,
    "saved_dashboard": dashboards.saved_dashboard,
    "save_dashboard": dashboards.save_dashboard,
    "add_to_dashboard": dashboards.add_to_dashboard,
    "rename_dashboard": dashboards.rename_dashboard,
    "copy_dashboard": dashboards.copy_dashboard,
    "filter_values": dashboards.filter_values,
    "delete_dashboard": dashboards.delete_dashboard,
    "find_kind": lambda store, text: chartmaker.find_kind(text),
    "saved_charts": chartmaker.saved_charts,
    "save_chart": chartmaker.save_chart,
    "open_chart": chartmaker.open_chart,
    "delete_chart": chartmaker.delete_chart,
    "grouped_bars": charts.grouped_bars,
    "density": charts.density,
    "clustermap": cluster.clustermap,
    "last_periods": explore.last_periods,
    "kept_overview": overview.kept_overview,
    "first_look": overview.first_look,
    "set_aside": overview.set_aside,
    "may_explore": data.set_fine,
    "explain_change": explore.explain_change,
    "describe_groups": describe.describe_groups,
    "compare_groups": stats.compare_groups,
    "compare_visits": visits.compare_visits,
    "relate_categories": stats.relate_categories,
    "relate_numbers": stats.relate_numbers,
    "regression": stats.regression,
    "survival_curves": survival.survival_curves,
    "survival_factors": survival.survival_factors,
    "test_log": testlog.test_log,
    "test_questions": testlog.test_questions,
    "set_question": testlog.set_question,
    "logged_test": testlog.logged_test,
    "test_again": testlog.test_again,
    "note_run": lambda store, run, seen=None, **changes: notes.write(store, run, changes, seen=seen),
    "summary": lambda store, run, parts=None: summary.summary(store, run, parts),
    "missing_columns": missing_columns,
    "rename": rename,
    "forget_names": forget_names,
    "metrics": scores.list_metrics,
    "try_metric": scores.try_metric,
    "remove_metric": scores.remove_metric,
    "metric_code": metric_code,
    "allow_code": scores.allow_code,
    "show_file": own_code.show_file,
    "allow_file": own_code.allow_file,
    "networks": networks.options,
    "get_network": networks.get_network,
    "save_network": networks.save_network,
    "check_network": networks.check_network,
    "delete_network": networks.delete_network,
    "network_code": network_code,
    "make_block": make_block,
    "open_block": open_block,
    "renew_block": renew_block,
    "delete_block": delete_block,
    "look_at_target": target.look,
    "suggest_prep": features.suggest,
    "compare": training.compare,
    "beside": beside.show,
    "slices": training.slices,
    "limit": rare.limit,
    "explain_row": insight.explain_row,
    "explain_rows": insight.explain_rows,
    "row_form": tryrow.row_form,
    "try_row": tryrow.try_row,
    "tried_row": lambda store, model, **asked: tried_row(store, model, **asked),
    "importance": insight.importance,
    "largest_errors": insight.largest_errors,
    "partial_dependence": insight.partial_dependence,
    "time_pattern": forecasting.time_pattern,
    "backtest_view": forecasting.backtest_view,
    "forecast_view": forecasting.forecast_view,
    "live_use": watch.live_use,
    "outcomes_arrive": watch.set_arrival,
    "describe_model": describe_model,
    "gates": registry.gates,
    "promote": registry.promote,
    "rollback": registry.rollback,
    "contract": check.draft_contract,
}


# The browser asks for several answers at once, each in its own thread. The modules of statsmodels import each
# other, so two threads that load it for the first time together can lock each other out.
_FIRST_USE = threading.Lock()
_STATISTICS = {
    "compare_visits",
    "describe_groups",
    "compare_groups",
    "relate_categories",
    "relate_numbers",
    "regression",
    "survival_curves",
    "survival_factors",
    "test_again",
    "test_log",
    "time_pattern",
}


def _load_statistics() -> None:
    with _FIRST_USE:
        import statsmodels.api  # noqa: F401


# The Model page asks for these each time it opens a run, and for a large model they take a while. The rows a run
# learned from never change, so neither does the answer.
_KEPT = {"explain_rows", "importance"}
_answers: OrderedDict[str, tuple[threading.Lock, list]] = OrderedDict()
_ANSWERS = threading.Lock()


def _kept(store: Store, name: str, params: dict, work: Callable[[], Any]) -> Any:
    """Work an answer out once. Whoever asks for the same while it is worked out waits for it."""
    run = training.get_run(store, params["run_id"])
    made = (store.path / "runs" / run["id"] / "run.json").stat().st_mtime_ns
    key = json.dumps([str(store.path), made, name, {**params, "run_id": run["id"]}], sort_keys=True)
    with _ANSWERS:
        lock, answer = _answers.setdefault(key, (threading.Lock(), []))
        _answers.move_to_end(key)
        while len(_answers) > 32:
            _answers.popitem(last=False)
    with lock:
        if not answer:
            answer.append(work())
        return answer[0]


_NEW_ROWS = {
    "import",
    "import_together",
    "refresh",
    "copy_table",
    "update_copy",
    "save_query",
    "save_combine",
    "save_alone",
    "save_copy",
    "split",
}


def _quick_look(store: Store, done: Any, progress: Progress) -> None:
    """Pick the sample of a large new table now, so that Explore answers within seconds. It is only a shortcut: without
    it the overview picks the rows itself."""
    table = done.get("table") if isinstance(done, dict) else None
    if table in store.manifest()["tables"]:
        progress("Picking some rows for a quick look")
        with contextlib.suppress(OSError, PipelineError, pl.exceptions.PolarsError):
            samples.prepare(store, table)


def run_action(store: Store, name: str, params: dict, progress: Progress | None = None) -> Any:
    """Every action of the browser, of background jobs and of AI assistants runs here."""
    from . import advice

    try:
        return _run(store, name, params, progress)
    except PipelineError as error:
        better = advice.helped(store, error, params)
        if better is error:
            raise
        raise better from error


def _run(store: Store, name: str, params: dict, progress: Progress | None) -> Any:
    function = BACKGROUND.get(name) or IMMEDIATE.get(name)
    if function is None:
        raise PipelineError(f"Unknown action '{name}'.", "not_found")
    try:
        inspect.signature(function).bind(store, **params)
    except TypeError as error:
        raise PipelineError(f"{name}: {error}.", "usage") from error
    if name in _STATISTICS:
        _load_statistics()
    if name in _KEPT and not params.get("table"):
        return _kept(store, name, params, lambda: function(store, **params))
    if "progress" in inspect.signature(function).parameters:
        done = function(store, progress=progress or training.silent, **params)
        if name in _NEW_ROWS:
            _quick_look(store, done, progress or training.silent)
        return done
    if progress:
        progress("Working", None)
    return function(store, **params)
