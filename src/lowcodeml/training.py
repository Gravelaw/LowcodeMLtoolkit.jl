"""Splitting, training, tuning, comparing and the one recorded look at the test rows."""

from __future__ import annotations

import contextlib
import itertools
import platform
import re
import sys
import tempfile
import time
from collections.abc import Callable, Iterator
from importlib import metadata
from pathlib import Path

import numpy as np
import polars as pl

from . import cluster, folds, forecasting, own_code, scores
from . import data as tables
from . import portable as core
from .answers import Answers
from .data import MAX_CLASSES
from .features import describe as features_used
from .folds import PeakMemory
from .portable import FOLD, ROW, TEST, PipelineError
from .profile import suspects
from .project import Progress, Store, digest, file_lock, now, read_json, silent, write_json
from .scores import DEFAULT_METRIC

RULES = ("best", "best_f1")  # ways to choose the threshold from validation rows
MAX_TRIALS = 200
SMALL_TABLE = 10_000  # rows


# ---- split


def make_split(
    store: Store,
    table: str,
    strategy: str | None = None,
    *,
    folds: int | None = None,
    test_size: float = 0.2,
    seed: int = 42,
    positive: str | None = None,
    horizon: int | None = None,
    every: str | None = None,
    combine: str | None = None,
    gaps: str = "missing",
    season: int | None = None,
) -> dict:
    """Set test rows aside and assign the others to folds. The two parts are written to separate files.

    The last five options are for forecasting projects. There the test is the last `horizon` periods, unless
    `test_size` is 0, and each fold is a window of the same length before it. `every` is the length of a
    period and is found from the dates. `combine` (sum, mean or last) joins several rows of one period.
    """
    manifest = store.manifest()
    task = manifest["task"]
    roles = store.table_entry(table)["roles"]
    by_role = {r: c for c, r in roles.items()}
    target = by_role.get("target")
    if not target:
        raise PipelineError("Choose the target column first: the column you want to predict.", "no_target")
    if task == "analysis":
        raise PipelineError(
            "Set the project task to classification, regression or forecasting before splitting.", "no_task"
        )
    ahead = {"horizon": horizon, "every": every, "combine": combine, "gaps": gaps, "season": season}
    if task == "forecasting":
        if strategy not in (None, "horizon"):
            raise PipelineError(
                "A forecasting project always tests on the last periods. Leave the strategy out."
            )
        strategy = "horizon"
    elif strategy == "horizon" or any(v not in (None, "missing") for v in ahead.values()):
        raise PipelineError("Horizon, periods and gaps are settings of a forecasting project.", "usage")

    default = "stratified" if task == "classification" else "random"
    natural = "group" if "group" in by_role else "time" if "time" in by_role else default
    strategy = strategy or natural
    warnings = []
    for role in ("group", "time"):
        if role in by_role and role != strategy and strategy != "horizon":
            warnings.append(
                f"'{by_role[role]}' is marked as the {role} column, but the split ignores it. "
                "Scores can look too good."
            )
        if strategy == role and role not in by_role:
            raise PipelineError(f"A {role} split needs a column with the role '{role}'.")
    if strategy == "stratified" and task != "classification":
        raise PipelineError("A stratified split needs a classification target.")

    warnings += tables.outdated_note(store, table)
    settings = {"strategy": strategy, "folds": 5 if folds is None else folds}
    settings |= {"test_size": test_size, "seed": seed}
    if strategy in ("group", "time"):
        settings[strategy] = by_role[strategy]
    view = tables.view_path(store, table)
    # Only the columns that decide membership are read here; the rows are written out as a stream below.
    deciding = {target, *(by_role[r] for r in ("group", "time") if r in by_role)}
    df = pl.read_parquet(view, columns=[ROW, *deciding], glob=False)
    before = df.height
    used = df[target].is_not_null()
    df = df.filter(used)
    if before > df.height:
        warnings.append(f"{before - df.height:,} rows without a target value are not used.")
    labels = _spelling(store, table, target) if df[target].dtype == pl.Boolean else None
    if labels and positive in labels.values():
        positive = next(k for k, v in labels.items() if v == positive)
    classes = _classes(df[target], positive) if task == "classification" else None
    if task in ("regression", "forecasting") and not df[target].dtype.is_numeric():
        advice = " or use classification" if task == "regression" else ""
        raise PipelineError(f"The target '{target}' is not numeric. Change its type{advice}.")
    if (
        strategy == "time"
        and not df[by_role["time"]].dtype.is_temporal()
        and not df[by_role["time"]].dtype.is_numeric()
    ):
        raise PipelineError(f"The time column '{by_role['time']}' must be a date or a number.")

    if strategy == "horizon":
        wanted = {**ahead, "folds": folds, "test_size": test_size, "seed": seed}
        settings, found = forecasting.split_settings(df, by_role, wanted)
        warnings += found
        folds_of_rows = forecasting.pf.assign_windows(df, settings)
    else:
        folds_of_rows = core.assign_folds(df, settings, target)
    if classes and len(classes) > 2:
        warnings += _missing_classes(df[target], classes, folds_of_rows, settings)
    checksum = core.folds_checksum(df[ROW].to_numpy(), folds_of_rows)
    entry = store.table_entry(table)
    split_id = digest([checksum, view.name, entry["snapshot"], settings, target, classes])
    counts = np.bincount(folds_of_rows + 1, minlength=2)
    record = {
        "id": split_id,
        "created": now(),
        "table": table,
        "snapshot": entry["snapshot"],
        "source_sha256": tables.table_meta(store, table)["source"]["sha256"],
        "origins": tables.origins(tables.table_meta(store, table)),
        "view": view.name,
        "types": tables.table_types(store, table),
        "steps": entry["steps"],
        "code_sha256": _code_sha(store, entry["steps"]),
        "target": target,
        "classes": classes,
        "labels": [labels[c] for c in classes] if classes and labels else None,
        "settings": settings,
        "checksum": checksum,
        "rows": {
            "dev": int((folds_of_rows != TEST).sum()),
            "test": int(counts[0]),
            "folds": counts[1:].tolist(),
        },
        "excluded": before - df.height,
        "warnings": warnings,
    }
    with store.new_folder("splits", split_id, key="dev.parquet") as work:
        every = pl.Series(FOLD, folds_of_rows)
        if len(used) > df.height:  # rows without a target have no fold
            every = every.gather(pl.select(pl.when(used).then(used.cum_sum() - 1)).to_series())
        # Side by side, not matched by row number: these are the rows of the same file, in the same order.
        labelled = pl.concat([pl.scan_parquet(view, glob=False), every.to_frame().lazy()], how="horizontal")
        labelled.filter(pl.col(FOLD) != TEST).sink_parquet(work / "dev.parquet")
        labelled.filter(pl.col(FOLD) == TEST).drop(FOLD).sink_parquet(work / "test.parquet")
        write_json(work / "split.json", record)
    store.update(lambda m: m.update(active_split={"id": split_id, "table": table}))
    store.audit(
        "split created", split=split_id, table=table, checksum=checksum, test_rows=record["rows"]["test"]
    )
    return get_split(store, split_id)


def _spelling(store: Store, table: str, target: str) -> dict[str, str] | None:
    """How the file writes yes and no, so predictions use the same words: {"false": "No", "true": "Yes"}."""
    lf = tables.source_scan(store, table)
    if lf.collect_schema().get(target) != pl.String:
        return None
    written = lf.select(
        core.cast_expr(target, "boolean", pl.String()).cast(pl.String).alias("k"),
        core.clean_text(target).alias("v"),
    )
    counts = written.drop_nulls().group_by("k", "v").len().sort("len", "v").collect()
    words = dict(counts.select("k", "v").iter_rows())  # the most common spelling comes last and wins
    return words if len(words) == 2 else None


def _classes(column: pl.Series, positive: str | None) -> list[str]:
    """The labels in a fixed order. With two, the last one is the class whose probability is predicted."""
    values = sorted(column.cast(pl.String).unique().to_list())
    if not 2 <= len(values) <= MAX_CLASSES:
        shown = ", ".join(values[:6])
        advice = (
            "It needs at least two."
            if len(values) < 2
            else f"At most {MAX_CLASSES} classes are supported. To predict an amount, use a regression project; "
            "otherwise join rare values in the source file."
        )
        raise PipelineError(
            f"The target has {len(values):,} different value(s) ({shown}). {advice}", "classes"
        )
    if len(values) > 2:
        if positive is not None:
            raise PipelineError(
                f"The target has {len(values)} classes and each gets its own probability, so there is no single "
                "outcome to choose. Leave that setting empty."
            )
        return sorted(values, key=float) if column.dtype.is_numeric() else values
    if positive is not None and str(positive) not in values:
        raise PipelineError(f"'{positive}' is not a value of the target. Values: {', '.join(values)}.")
    chosen = str(positive) if positive is not None else values[1]
    return [v for v in values if v != chosen] + [chosen]


def _missing_classes(column: pl.Series, classes: list[str], folds: np.ndarray, split: dict) -> list[str]:
    """Classes that some part of the split cannot learn, which group and time splits can cause."""
    codes = core.encode_target(column, {"classes": classes}).astype(int)

    def absent(rows: np.ndarray) -> set[str]:
        return {classes[i] for i in np.flatnonzero(np.bincount(codes[rows], minlength=len(classes)) == 0)}

    never = absent(folds != TEST)
    some = set().union(*(absent(train) for train, _ in core.fold_masks(folds, split))) - never
    notes = []
    if never:
        notes.append(f"Only in the test rows, so no model can learn it: {', '.join(sorted(never))}.")
    if some:
        notes.append(
            f"Missing from the rows that some folds learn from: {', '.join(sorted(some))}. Those folds give it "
            "a probability of 0, which makes the log loss much worse."
        )
    return notes


def get_split(store: Store, split_id: str | None = None) -> dict:
    if split_id is None:
        active = store.manifest().get("active_split")
        if not active:
            raise PipelineError("Split the data first.", "no_split")
        split_id = active["id"]
    path = store.path / "splits" / split_id
    if not (path / "split.json").is_file():
        raise PipelineError(f"Split {split_id} not found.", "not_found")
    split = read_json(path / "split.json")
    split["evaluations"] = [e for e in _evaluations(store) if _same_rows(e, split)]
    entry = store.manifest()["tables"].get(split["table"])
    split["stale"] = entry is None or not (
        all(entry[k] == split[k] for k in ("snapshot", "steps"))
        and entry["roles"].get(split["target"]) == "target"
        and _code_sha(store, split["steps"]) == split["code_sha256"]
        and tables.table_types(store, split["table"]) == split["types"]
    )
    return split


def _same_rows(look: dict, split: dict) -> bool:
    """Whether a look at test rows can have shown rows of this split: they share an imported file, and the
    split was not made from rows that left those test rows out."""
    mine = split.get("origins", {split["source_sha256"]: []})
    theirs = look.get("origins", [look["source_sha256"]])
    return any(sha in mine and look["split"] not in mine[sha] for sha in theirs)


def _evaluations(store: Store) -> list[dict]:
    """Every look at test rows in this project. A look counts for the source file, not for one split:
    another seed or fold count reuses rows that were already seen."""
    path = store.path / "evaluations.json"
    return read_json(path) if path.exists() else []


def _code_sha(store: Store, steps: list[dict]) -> str | None:
    """Checksum of steps.py when a table step uses it."""
    code = store.path / "steps.py"
    uses_code = any(s["op"] == "python" for s in steps)
    return core.sha256_file(code) if uses_code and code.is_file() else None


# ---- features


def feature_choice(
    store: Store, split: dict, features: list[str] | None = None
) -> tuple[list[str], list[str]]:
    """Columns to model with, and notes on columns that were left out."""
    frame = pl.scan_parquet(tables.split_file(store, split["id"], "dev"), glob=False)
    columns = [c for c in frame.collect_schema() if c not in (ROW, FOLD)]
    roles = store.table_entry(split["table"])["roles"]
    unusual = tables.left_out(store, split["table"], split["target"])
    found = tables.found_columns(tables.table_meta(store, split["table"]))
    if features:
        unknown = [f for f in features if f not in columns]
        if unknown:
            raise PipelineError(f"No column named {', '.join(unknown)}.", "column_missing")
        if split["target"] in features:
            raise PipelineError("The target cannot also be a feature.", "target_leak")
        for f in features:
            if split["target"] in found.get(f, []):
                raise PipelineError(
                    f"'{f}' was worked out with '{split['target']}' among its columns, so it already holds the "
                    "answer. Search again without the target, or leave this column out.",
                    "target_leak",
                )
        chosen = list(dict.fromkeys(features))
        return chosen, _found_notes([f for f in chosen if f in found])
    chosen, notes = [], []
    for column in columns:
        role = roles.get(column)
        if column == split["target"] or role in ("id", "ignore", "group", "time", "target"):
            continue
        if role is None and split["types"].get(column) == "text":
            notes.append(
                f"'{column}' is free text and was left out. Give it the role 'feature' to use its words."
            )
            continue
        if why := unusual.get(column):
            words = {
                "names rows": "it only names the rows, and new rows have other names",
                "same rows": f"it was worked out from the same rows as '{split['target']}', and new rows have neither",
            }[why]
            notes.append(f"'{column}' was left out: {words}. Give it the role 'feature' to use it.")
            continue
        if split["target"] in found.get(column, []):
            notes.append(
                f"'{column}' was left out: it was worked out with '{split['target']}' among its columns, so it "
                "already holds the answer."
            )
            continue
        chosen.append(column)
    if not chosen:
        raise PipelineError("There are no feature columns left to train on.", "no_features")
    return chosen, notes + _found_notes([c for c in chosen if c in found])


def _found_notes(columns: list[str]) -> list[str]:
    if not columns:
        return []
    return [
        f"{', '.join(columns)}: found by a search over these rows, test rows included if the search came before "
        "the split. New rows need the same columns, so score them with that search first."
    ]


def saved_prep(store: Store, table: str, chosen: list[str]) -> dict:
    """The preparation kept with the table. Settings for columns that are not inputs do not apply."""
    prep = store.table_entry(table).get("prep", {})
    own = {c: s for c, s in prep.get("columns", {}).items() if c in chosen}
    return {**prep, "columns": own} if own else {k: v for k, v in prep.items() if k != "columns"}


def split_grid(grid: dict[str, list] | None) -> tuple[dict | None, dict]:
    """The settings of the model, and those of the preparation, which are written as `prep.name`."""
    grid = grid or {}
    prep = {k.removeprefix("prep."): v for k, v in grid.items() if k.startswith("prep.")}
    if "columns" in prep:
        raise PipelineError("Settings for single columns cannot be tried in a grid.", "usage")
    return {k: v for k, v in grid.items() if not k.startswith("prep.")} or None, prep


def prep_settings(prep: dict | str | None) -> dict:
    if prep == "auto":
        return dict(core.AUTO_PREP)
    if isinstance(prep, str):
        raise PipelineError('prep must be settings by name, or "auto".')
    return prep or {}


def _group_column(split: dict) -> list[str]:
    """Target averages must not mix rows of one group, so the group column is read with the inputs."""
    return [split["settings"]["group"]] if split["settings"]["strategy"] == "group" else []


def raw_inputs(store: Store, split: dict, inputs: dict[str, str], rows: pl.Series) -> pl.DataFrame:
    """Typed input columns of the chosen rows as they were imported, before table steps."""
    meta = read_json(store.path / "data" / split["snapshot"] / "meta.json")
    lf = core.cast_table(core.scan(tables.source_file(store, split["snapshot"]), meta["dialect"]), inputs)
    return lf.join(rows.to_frame().lazy(), on=ROW, how="semi").sort(ROW).collect(engine="streaming")


def _check_scoring(store: Store, split: dict, df: pl.DataFrame, fitted: dict, code: bytes | None) -> None:
    """Prove that raw rows get the predictions the model gives on the prepared rows it was trained on."""
    sample = df[np.unique(np.linspace(0, df.height - 1, min(200, df.height)).astype(int))].sort(ROW)
    spec = fitted["spec"]
    problem = "the predictions differ"
    with tempfile.TemporaryDirectory(prefix="lowcodeml-") as folder:
        steps = Path(folder) / "steps.py"
        steps.write_bytes(code or b"")
        try:
            raw = raw_inputs(store, split, spec["inputs"], sample[ROW])
            frame = core.apply_steps(raw, spec["steps"], scoring=True, code=steps)[0]
            alone = pl.Series(np.ones(raw.height, dtype=bool))
            for number, step in enumerate(
                spec["steps"]
            ):  # a value from a row outside the sample cannot come back
                if core.reads_neighbours(step):
                    before = core.apply_steps(raw, spec["steps"][:number], scoring=True, code=steps)[0]
                    alone &= before.select(
                        pl.all_horizontal(pl.col(step["columns"]).is_not_null())
                    ).to_series()
            again, expected = (core.predict_pipeline(fitted, f.filter(alone))[0] for f in (frame, sample))
            if np.allclose(again, expected, rtol=1e-6, atol=1e-9):
                return
        except Exception as error:  # a python step is the user's own code
            problem = str(error)
    raise PipelineError(
        f"This model could not score new rows: {problem.rstrip('.')}. A table step must work on each row alone and must "
        "not use the target.",
        "not_scorable",
    )


def scoring_plan(
    steps: list[dict], needed: set[str], types: dict[str, str], target: str
) -> tuple[dict, list[dict]]:
    """Only the raw columns and table steps that new rows really need."""
    kept: list[dict] = []
    needed, everything = set(needed), False
    for step in reversed(steps):
        reads = core.step_columns(step)
        if step["op"] in core.ROW_REMOVING:
            continue
        if reads is None:  # a python step may read anything that exists before it
            needed |= {c for c in types if c != target}
            everything = True
        if everything:
            kept.append(step)
        elif step["op"] == "derive" and step["name"] in needed:
            needed = (needed - {step["name"]}) | reads
            kept.append(step)
        elif core.changes(step) & needed:
            kept.append(core.only_for(step, needed))
            needed |= core.step_columns(kept[-1])  # filling from other rows also reads who and when
    inputs = {c: types[c] for c in types if c in needed}
    return inputs, kept[::-1]


# ---- training


def train(
    store: Store,
    model: str,
    *,
    params: dict | None = None,
    grid: dict[str, list] | None = None,
    prep: dict | str | None = None,
    features: list[str] | None = None,
    metric: str | None = None,
    log_target: bool = False,
    threshold: float | str = 0.5,
    seed: int = 42,
    threads: int | None = None,
    split_id: str | None = None,
    label: str = "",
    stop_weak: bool = False,
    progress: Progress = silent,
) -> dict:
    """Cross-validate one setting, or every combination in `grid`, then refit the best on all development rows.

    With `stop_weak`, only the best third of the combinations goes on after the first fold.

    `metric` is one of `scores.METRICS` or a score of the user's own, see `scores.add_metric`. `threshold` is a
    number, or "best" for the one with the best score on out-of-fold predictions ("best_f1": always the best
    F1). `prep` holds preparation
    settings (see `portable.DEFAULT_PREP`), or "auto" to let the training rows decide. The grid can try them
    too, as in `{"C": [0.1, 1], "prep.groups": [0, 4]}`.
    """
    from . import insight  # it reads runs, so it imports this module

    started, clock = now(), time.perf_counter()
    split = get_split(store, split_id)
    if split["stale"]:
        raise PipelineError(
            "The table changed after this split was made (data, types or steps). Create a new split.",
            "stale_split",
        )
    task = store.manifest()["task"]
    metric = metric or DEFAULT_METRIC[task]
    multiclass = core.is_multiclass(split)
    if isinstance(seed, bool) or not isinstance(seed, int) or not 0 <= seed < 2**32:
        raise PipelineError("seed must be a whole number from 0 to 4,294,967,295.")
    grid, prep_grid = split_grid(grid)
    trials_params = _combinations({**(params or {})}, grid)
    if model == "stack" and "models" in (grid or {}):
        trials_params = _own_settings(trials_params)
    if threads is None:
        # Small tables gain nothing from more threads, and idle threads fight with other programs.
        cores = folds.usable_cores()
        # A random forest uses each thread for its own trees, so it gains on small tables too.
        small = split["rows"]["dev"] < SMALL_TABLE and model != "random_forest"
        threads = 1 if small else folds.fitting_threads(model)
    else:
        cores = threads
    if split["settings"]["strategy"] == "horizon":
        if features or prep or prep_grid or threshold != 0.5:
            raise PipelineError(
                "Forecasts learn from past values and the calendar. Inputs, preparation and a threshold do not apply."
            )
        if stop_weak:
            raise PipelineError(
                "Forecasts test every setting on every window. Stopping early does not apply."
            )
        options = {"metric": metric, "log_target": log_target, "seed": seed, "threads": threads}
        return forecasting.train(
            store, split, model, trials=trials_params, label=label, progress=progress, **options
        )
    for one in trials_params:
        core.check_model(model, task, one)
    if log_target and task != "regression":
        raise PipelineError("A log target only makes sense for regression.")
    for one in trials_params if log_target else ():
        goal = one.get("objective")
        if model == "glm" or goal in ("percentage", *core.LOG_OBJECTIVES):
            raise PipelineError(
                f"{goal or model} already works with ratios. Use it without the log target, or another objective."
            )
    if threshold not in RULES and not (isinstance(threshold, int | float) and 0 < threshold < 1):
        raise PipelineError('threshold must be between 0 and 1, "best" or "best_f1".')
    if multiclass and threshold != 0.5:
        raise PipelineError(
            "A threshold only works with two classes. With more, the most likely class is the answer."
        )
    mine, left_out = scores.for_training(store, metric, task, split["classes"])
    scores.check_metric(metric, task, split["classes"], mine)
    chosen, notes = feature_choice(store, split, features)
    unticked = []
    if features:
        with contextlib.suppress(PipelineError):  # a table can have only columns that must be chosen by hand
            unticked = [c for c in feature_choice(store, split)[0] if c not in chosen]
    notes += left_out
    if prep is None and model != "baseline" and (prep := saved_prep(store, split["table"], chosen)):
        notes.append(f"Used the preparation saved for '{split['table']}'.")
    prep = core.check_prep(prep_settings(prep), chosen)
    if prep_grid and model == "baseline":
        raise PipelineError("The average uses no columns, so there is no preparation to try.")
    preps = [core.check_prep(one, chosen) for one in _combinations(prep, prep_grid)]
    if len(preps) * len(trials_params) > MAX_TRIALS:
        raise PipelineError(
            f"The grid has {len(preps) * len(trials_params)} combinations; the limit is {MAX_TRIALS}."
        )
    roles = {r: c for c, r in store.table_entry(split["table"])["roles"].items()}
    target, id_column = split["target"], roles.get("id")
    inputs, steps = scoring_plan(
        split["steps"], {*chosen, *filter(None, [id_column])}, split["types"], target
    )
    spec = {
        "task": task,
        "target": target,
        "target_type": split["types"].get(target, "category"),
        "classes": split["classes"],
        "labels": split["labels"],
        "id": id_column,
        "features": chosen,
        "inputs": inputs,
        "steps": steps,
        "prep": prep,
        "model": model,
        "log_target": log_target,
        "threshold": None if multiclass else threshold if isinstance(threshold, int | float) else 0.5,
        "metric": metric,
        "metrics": mine,
        "split": split["settings"],
        "seed": seed,
        "threads": threads,
    }
    rule = threshold if threshold in RULES else None
    if rule == "best" and not core.uses_threshold(metric, spec):
        raise PipelineError(
            f"{metric} looks at the chances themselves, so no threshold is best for it. Use a number, best_f1, or a "
            "score such as f1, mcc or what mistakes cost."
        )
    own = scores.scorers(store, spec)
    pick = chooser(rule, metric, spec, own)
    code = own_code.require(store.path / "steps.py").read_bytes() if split["code_sha256"] else None
    score_code = scores.code_bytes(store, spec)
    progress("Loading rows", None)
    # Models that split their training rows again also need the column that puts rows in order of time.
    moment = [split["settings"]["time"]] if "time" in split["settings"] and core.checks_itself(model) else []
    wanted = dict.fromkeys([ROW, FOLD, target, *_group_column(split), *moment, *chosen])
    rows = tables.split_file(store, split["id"], "dev")
    df = pl.read_parquet(rows, columns=list(wanted), glob=False)
    if task == "regression":
        scores.check_target(metric, df[target].to_numpy())
    k, total = split["settings"]["folds"], len(trials_params) * len(preps)

    with PeakMemory() as memory:
        # The preparation of a fold does not depend on the settings of the model, so trials with the same one share
        # it. They stand next to each other.
        trials, best, learned = [], None, {folds.prep_key(p): {} for p in preps}
        specs = [
            {**spec, "prep": p, "params": core.check_model(model, task, one)}
            for p in preps
            for one in trials_params
        ]
        took: list[float] = []
        race = _Race(df, specs, metric, k, learned, own, pick) if stop_weak and total > 1 else None
        if race and race.pointless:
            notes.append(race.pointless)
            race = None
        going = race.going if race else [*range(total)]
        results = folds.run_folds(rows, df, specs, k, cores, learned, took, race and race.choose)
        with contextlib.closing(results):  # ends the workers, also when a fold fails
            if race:
                race.start(results, progress)
                notes.append(
                    f"Stopped {total - len(going)} of {total} trials after their first fold, because others did better there."
                )
            for place, number in enumerate(going):
                trial_spec = specs[number]
                before = len(took)

                def on_fold(done: int, of: int, number: int = number, place: int = place) -> None:
                    now_in = min(done + 1, of)  # this is called when a fold is finished
                    stage = (
                        f"Trial {number + 1} of {total}, fold {now_in} of {of}"
                        if total > 1
                        else f"Fold {now_in} of {of}"
                    )
                    ready = total + place * (k - 1) + max(done - 1, 0) if race else place * k + done
                    progress(stage, ready / (race.units if race else total * k + 1))

                on_fold(0, k)

                members = _Members(df, trial_spec)
                found, oof, actual, last = core.cross_validate(
                    df,
                    trial_spec,
                    on_fold,
                    learned[folds.prep_key(trial_spec["prep"])],
                    members.add,
                    race.folds(number, results) if race else results,
                    own,
                )
                used = ~np.isnan(
                    oof[:, 0] if multiclass else oof
                )  # a time split never validates its first block
                if pick:
                    trial_spec = {**trial_spec, "threshold": pick(actual[used], oof[used])}
                    found = _rescore(df, trial_spec, actual, oof, own)
                summary = core.summarize(found)
                if metric not in summary:
                    raise PipelineError(scores.missing_words(metric, spec))
                seconds = sum(took[before:]) + (took[number] if race else 0)
                trials.append(
                    {
                        "trial": number + 1,
                        "params": trial_spec["params"],
                        "prep": {name: trial_spec["prep"][name] for name in prep_grid},
                        "mean": summary[metric]["mean"],
                        "sd": summary[metric]["sd"],
                        "seconds": round(seconds, 3),
                    }
                )
                rank = core.mean_loss(metric, summary, spec)
                if best is None or rank < best["rank"]:
                    best = {
                        "rank": rank,
                        "number": number + 1,
                        "spec": trial_spec,
                        "scores": found,
                        "used": used,
                        "oof": oof,
                        "actual": actual,
                        "last": last,
                        "members": members,
                    }
        if race:
            trials = race.with_stopped(trials, prep_grid, took)
        spec, used = best["spec"], best["used"]
        two = task == "classification" and not multiclass
        suggestion = _best_f1(best["actual"][used], best["oof"][used]) if two else None
        if rule:
            notes.append(
                "The threshold was chosen on the validation rows, so scores of yes and no are slightly optimistic: "
                "accuracy, F1, precision, recall and costs."
            )
        progress("Explaining on validation rows", None)
        explanation = explain(df, best["last"], best["actual"], metric, threshold=spec["threshold"], own=own)
        progress("Refitting on all development rows", None)
        fitted = core.fit_pipeline(df, spec)
        parts = core.members_of(fitted)
        preparation = (
            None
            if model == "baseline" or parts
            else features_used(df, fitted, list(learned[folds.prep_key(spec["prep"])].values()))
        )
    if spec["steps"]:
        progress("Checking that raw rows can be scored", None)
        _check_scoring(store, split, df, fitted, code)

    baseline = core.summarize(_baseline_scores(df, spec, pick, own))
    summary = core.summarize(best["scores"])
    if total > 1:
        notes.append(f"Best of {total} trials, so its validation score is slightly optimistic.")
    notes += fitted["model"]["notes"] + scores.advice(metric, spec)
    if model != "baseline" and not _beats(summary, baseline, metric, spec):
        notes.append(_no_better(metric, spec, summary))

    with store.new_folder("runs") as work:
        engine = Path(core.__file__).read_bytes()
        (work / "portable.py").write_bytes(engine)
        if code is not None:
            (work / "steps.py").write_bytes(code)
        if score_code is not None:
            (work / "metrics.py").write_bytes(score_code)
        write_json(work / "model.json", fitted)
        write_json(work / insight.CENTER, insight.background(store, split["id"], fitted))
        _oof_table(df, spec, best["actual"], best["oof"], used).write_parquet(work / "oof.parquet")
        write_json(
            work / "run.json",
            {
                "created": started,
                "label": label or core.MODELS[model]["label"],
                "task": task,
                "model": model,
                "metric": metric,
                "split": split["id"],
                "split_checksum": split["checksum"],
                "strategy": split["settings"]["strategy"],
                "table": split["table"],
                "snapshot": split["snapshot"],
                "source_sha256": split["source_sha256"],
                "spec": spec,
                "summary": summary,
                "folds": best["scores"],
                "baseline": baseline,
                "trials": trials,
                "best_trial": best["number"],
                "suggested_threshold": suggestion,
                "threshold_rule": rule,
                "explanation": explanation,
                "members": best["members"].report(best["actual"], used, pick, parts, own),
                "learning": fitted["model"].get("learning"),
                "preparation": preparation,
                "suspects": [] if model == "baseline" else suspects(df, target, chosen),
                "left_out": unticked,
                "curves": _curves(best["actual"][used], best["oof"][used], spec, own),
                "rows": df.height,
                "test_exposed": bool(split["evaluations"]),
                "device": fitted["model"].get(
                    "device", {"requested": "cpu", "actual": "cpu", "reason": None}
                ),
                "seconds": round(time.perf_counter() - clock, 2),
                "peak_memory_mb": round(memory.peak / 2**20),
                "environment": environment(),
                "portable_sha256": core.hashlib.sha256(engine).hexdigest(),
                "notes": notes,
            },
        )
    return trained(store, "model trained")


def trained(store: Store, event: str) -> dict:
    """The run that was just finished, noted in the project's log."""
    run = get_run(store, store.last_folder)
    store.audit(event, run=run["id"], table=run["table"], model=run["model"])
    return run


class _Race:
    """The first fold of every trial, and which trials go on after it.

    There is one choice, after all first folds, so the number of workers cannot change the result."""

    def __init__(
        self, df: pl.DataFrame, specs: list[dict], metric: str, count: int, learned: dict, own: dict, pick
    ):
        self.df, self.specs, self.metric, self.count, self.learned = df, specs, metric, count, learned
        self.own, self.pick = own, pick
        self.first: list[dict] = []
        self.scores: list[float | None] = []
        self.going: list[int] = []
        self.units = len(specs) + folds.stay(len(specs)) * (count - 1) + 1  # folds in all, and the last fit
        self.pointless = None
        if df.height < SMALL_TABLE:
            self.pointless = f"Weak trials were not stopped early: with fewer than {SMALL_TABLE:,} rows, one fold says too little."
        elif count < 3 or folds.stay(len(specs)) >= len(specs):
            self.pointless = "Weak trials were not stopped early: that needs at least 4 trials and 3 folds."

    def start(self, results: Iterator[dict], progress: Progress) -> None:
        total, spec = len(self.specs), self.specs[0]
        valid = core.fold_masks(self.df[core.FOLD].to_numpy(), spec["split"])[0][1]
        truth = core.encode_target(
            self.df[spec["target"]].filter(pl.Series(valid)), {**spec, "log_target": False}
        )
        for number in range(total):
            progress(f"Trial {number + 1} of {total}, first fold", number / self.units)
            found = next(results)
            self.learned[folds.prep_key(self.specs[number]["prep"])][0] = found["prep"]
            self.first.append({**found, "fitted": None})  # only the last fold is explained
            said = found["answers"]
            at = self.pick(truth, said) if self.pick else spec["threshold"]
            value = core.score_metrics(truth, said, spec["task"], at, only=self.metric, own=self.own)
            self.scores.append(value.get(self.metric))
        self.going += self._best()

    def _best(self) -> list[int]:
        if None in self.scores:  # the score cannot be computed on this fold; training will say so
            return [*range(len(self.specs))]
        losses = [core.loss(self.metric, score, self.specs[0]) for score in self.scores]
        ranked = sorted(range(len(self.specs)), key=lambda i: (losses[i], i))
        return sorted(ranked[: folds.stay(len(self.specs))])

    def choose(self) -> list[int]:
        return self.going

    def folds(self, number: int, others: Iterator[dict]) -> Iterator[dict]:
        """All folds of one trial, in order."""
        yield self.first[number]
        yield from itertools.islice(others, self.count - 1)

    def with_stopped(self, trials: list[dict], tried: dict, took: list[float]) -> list[dict]:
        """All trials in order. A stopped one has no mean, only what it scored on the first fold."""
        done = {t["trial"] - 1: t for t in trials}
        return [
            {
                **done.get(
                    i,
                    {
                        "trial": i + 1,
                        "params": spec["params"],
                        "prep": {name: spec["prep"][name] for name in tried},
                        "mean": None,
                        "sd": None,
                        "seconds": round(took[i], 3),
                    },
                ),
                "first_fold": self.scores[i],
            }
            for i, spec in enumerate(self.specs)
        ]


class _Members:
    """What each model in a stack says on validation rows, so that it can be scored next to the stack."""

    def __init__(self, df: pl.DataFrame, spec: dict):
        self.df, self.spec = df, spec
        self.names = spec["params"]["models"] if spec["model"] == "stack" else []
        self.oof: dict[int, np.ndarray] = {}
        self.shares: dict[int, list[float]] = {}

    def add(self, fold: int, number: int, rows: np.ndarray, share: float, predicted: np.ndarray) -> None:
        if number not in self.oof:
            self.oof[number] = np.full((self.df.height, *predicted.shape[1:]), np.nan)
        self.oof[number][rows] = predicted
        self.shares.setdefault(number, []).append(share)

    def report(
        self, actual: np.ndarray, used: np.ndarray, pick: Callable | None, parts: list[dict], own: dict
    ) -> list[dict] | None:
        """The share of each member and its own scores: the ones it gets when it is trained alone."""
        out = []
        for i, name in enumerate(self.names):
            spec = self.spec
            if pick:  # each gets its own best threshold, as the stack did
                spec = {**spec, "threshold": pick(actual[used], self.oof[i][used])}
            found = _rescore(self.df, spec, actual, self.oof[i], own)
            entry = {"model": name, "label": core.MODELS[name]["label"], "shares": self.shares[i]}
            entry["share"] = float(np.mean(self.shares[i]))
            entry["preparation"] = features_used(self.df, parts[i])
            entry["learning"] = parts[i]["model"].get("learning")
            out.append({**entry, "summary": core.summarize(found), "folds": found})
        return out or None


def _oof_table(df: pl.DataFrame, spec: dict, actual: np.ndarray, oof: np.ndarray, used: np.ndarray):
    """Validation rows with the real and the predicted value. Three or more classes are written as labels,
    followed by one probability per class."""
    keep = pl.Series(used)
    out = df.select(ROW, FOLD).filter(keep)
    if not core.is_multiclass(spec):
        return out.with_columns(actual=actual[used], predicted=oof[used])
    names = core.probability_columns(spec)
    return out.with_columns(
        df[spec["target"]].filter(keep).cast(pl.String).alias("actual"),
        core.predicted_labels(oof[used], spec).alias("predicted"),
        *(pl.Series(name, oof[used, i]) for i, name in enumerate(names)),
    )


def _rescore(df: pl.DataFrame, spec: dict, actual: np.ndarray, oof: np.ndarray, own: dict) -> list[dict]:
    masks = core.fold_masks(df[FOLD].to_numpy(), spec["split"])
    return [core.score_metrics(actual[v], oof[v], spec["task"], spec["threshold"], own=own) for _, v in masks]


def _baseline_scores(df: pl.DataFrame, spec: dict, pick: Callable | None, own: dict) -> list[dict]:
    """The plain average on the same folds. It gets its own best threshold when the model got one."""
    spec = {**spec, "features": [], "model": "baseline", "params": {}, "prep": {}, "log_target": False}
    found, oof, actual, _ = core.cross_validate(df, spec, own=own)
    if pick:
        used = ~np.isnan(oof)
        found = _rescore(df, {**spec, "threshold": pick(actual[used], oof[used])}, actual, oof, own)
    return found


def chooser(rule: str | None, metric: str, spec: dict, own: dict) -> Callable | None:
    """How the threshold is chosen from answers for held-out rows. None: it is a fixed number."""
    if rule == "best":
        return lambda actual, predicted: core.best_threshold(actual, predicted, metric, spec, own)
    return _best_f1 if rule else None


def _combinations(base: dict, grid: dict[str, list] | None) -> list[dict]:
    if not grid:
        return [base]
    if any(not isinstance(v, list) or not v for v in grid.values()):
        raise PipelineError("Every grid setting needs a list of values.")
    combined = [
        {**base, **dict(zip(grid, values, strict=True))} for values in itertools.product(*grid.values())
    ]
    if len(combined) > MAX_TRIALS:
        raise PipelineError(f"The grid has {len(combined)} combinations; the limit is {MAX_TRIALS}.")
    return combined


def _own_settings(trials: list[dict]) -> list[dict]:
    """When a grid tries several mixes for a stack, each trial keeps only the settings of its own models."""

    def models(params: dict) -> list[str]:
        named = params["models"]
        return re.split(r"[+,\s]+", named.strip()) if isinstance(named, str) else list(named)

    known, out = {m for t in trials for m in models(t)}, []
    for trial in trials:
        away = known - set(models(trial))
        kept = {k: v for k, v in trial.items() if k.partition(".")[0] not in away}
        if kept not in out:
            out.append(kept)
    return out


def _beats(summary: dict, baseline: dict, metric: str, spec: dict) -> bool:
    if metric not in baseline:
        return True
    return core.mean_loss(metric, summary, spec) < core.mean_loss(metric, baseline, spec)


_SHORT = {
    "log_loss": "log loss",
    "brier": "Brier score",
    "roc_auc": "ROC AUC",
    "mcc": "MCC",
    "r2": "R²",
    "bias": "bias",
}


def score_words(metric: str, spec: dict) -> str:
    """The name of a score inside a sentence."""
    if metric in (spec.get("metrics") or {}):
        return f"'{metric}'"
    return _SHORT.get(metric) or (metric.upper() if len(metric) < 6 else metric.replace("_", " "))


# Settings that make chances less bold: the words for them, how far to go from the present value, and where to stop.
CALMER = {
    "C": ("less freedom to fit the rows", (0.001, 0.01, 0.1), 1e-6),
    "n_estimators": ("fewer trees", (0.1, 0.25, 0.5), 5),
    "min_child_samples": ("more rows per leaf", (3, 10), None),
}
_CALMS = {
    "logistic": ["C"],
    "random_forest": ["min_child_samples"],
    "lightgbm": ["n_estimators", "min_child_samples"],
    "xgboost": ["n_estimators"],
}


def calmer(spec: dict) -> dict[str, list]:
    """Values to try for a run whose chances are too bold, starting from its own. Empty when no setting is known to
    help, or when they are as low as they go."""
    out = {}
    for name in _CALMS.get(spec.get("model"), []):
        _, steps, least = CALMER[name]
        now_ = spec["params"].get(name, core.MODELS[spec["model"]]["params"][name])
        values = [float(f"{now_ * s:.6g}") if name == "C" else round(now_ * s) for s in steps]
        if least is not None:
            values = [v for v in values if v >= least]
        if values:
            out[name] = values
    return out


def open_suspects(store: Store, run: dict) -> list[dict]:
    """Inputs of a run that may give the answer away and that nobody has vouched for. `out`: the table leaves the
    column out now, so only this run still has it."""
    found, entries = run.get("suspects") or [], store.manifest()["tables"]
    if not found or run["table"] not in entries:
        return [{**s, "out": False} for s in found]
    known = tables.known_before(store, run["table"], run["spec"]["target"])
    roles = entries[run["table"]]["roles"]
    return [{**s, "out": roles.get(s["column"]) == "ignore"} for s in found if s["column"] not in known]


def suspect_words(store: Store, run: dict) -> str | None:
    """One sentence about the inputs that may give the answer away, with no value of the data in it, or None."""
    names = [s["column"] for s in open_suspects(store, run)]
    if not names:
        return None
    some = ", ".join(names[:5]) + (f" and {len(names) - 5} more" if len(names) > 5 else "")
    return f"This run learned from {some}, which may give {run['spec']['target']} away. Its scores may be too good."


def _no_better(metric: str, spec: dict, summary: dict) -> str:
    """By which score a model loses against the average. A model can lose because its chances are too bold and still
    put the rows in a useful order: then other settings help, and the inputs are not the problem."""
    text = f"By {score_words(metric, spec)}, this model is not better than always predicting the average."
    order = summary.get("roc_auc")
    if metric not in ("log_loss", "brier") or not order or order["mean"] - 2 * (order["sd"] or 0) <= 0.5:
        return text
    words = [f"{CALMER[p][0]} ({', '.join(map(str, v))})" for p, v in calmer(spec).items()]
    advice = f"Try {' and '.join(words)}." if words else "Try a simpler model or fewer inputs."
    return (
        f"{text} It does put the rows in a useful order (ROC AUC {order['mean']:.2f}), but its chances are too bold. "
        f"{advice}"
    )


def rows_known_to(store: Store, run_id: str | None, sha256: str, snapshot: str | None = None) -> list[str]:
    """A note for predictions on the very rows that a run was made from. They look better than they will later."""
    try:
        run = get_run(store, run_id)
        split = get_split(store, run["split"]) if run["split"] and run["task"] != "forecasting" else None
    except PipelineError:
        return []  # the run or its split is not in this project
    if split is None or (snapshot != split["snapshot"] and sha256 != split["source_sha256"]):
        return []
    dev, test = split["rows"]["dev"], split["rows"]["test"]
    text = f"{dev:,} of these rows taught the model, so their predictions look better than they will on new rows."
    if test:
        text += f" {test:,} are test rows set aside: do not judge the model by them, use 'Score test rows' instead."
    return [text]


def _best_f1(actual: np.ndarray, predicted: np.ndarray) -> float:
    from sklearn.metrics import precision_recall_curve

    precision, recall, thresholds = precision_recall_curve(actual, predicted)
    f1 = 2 * precision[:-1] * recall[:-1] / np.maximum(precision[:-1] + recall[:-1], 1e-12)
    return float(np.clip(thresholds[int(np.argmax(f1))], 1e-6, 1 - 1e-6))


def _calibration(predicted: np.ndarray, happened: np.ndarray) -> dict:
    """Ten groups of rows by predicted probability, with the share where it came true."""
    order = np.argsort(predicted, kind="stable")
    bins = [b for b in np.array_split(order, 10) if len(b)]
    return {
        "predicted": [float(predicted[b].mean()) for b in bins],
        "observed": [float(happened[b].mean()) for b in bins],
        "rows": [len(b) for b in bins],
    }


def _class_curves(actual: np.ndarray, predicted: np.ndarray, classes: list[str]) -> dict:
    """How each of three or more classes does, which ones are mixed up, and if the certainty is right."""
    from sklearn.metrics import roc_auc_score

    chosen = predicted.argmax(axis=1)
    matrix = core.confusion_matrix(actual, chosen, len(classes))
    per_class = []
    for i, name in enumerate(classes):
        right, real, said = (int(v) for v in (matrix[i, i], matrix[i].sum(), matrix[:, i].sum()))
        per_class.append(
            {
                "class": name,
                "rows": real,
                "predicted": said,
                "precision": right / said if said else None,
                "recall": right / real if real else None,
                "f1": 2 * right / (real + said) if real + said else None,
                "roc_auc": float(roc_auc_score(actual == i, predicted[:, i]))
                if 0 < real < len(actual)
                else None,
            }
        )
    return {
        "classes": per_class,
        "matrix": matrix.tolist(),
        "certainty": _calibration(predicted.max(axis=1), chosen == actual),
    }


def _threshold_curve(actual: np.ndarray, predicted: np.ndarray, spec: dict, own: dict) -> dict | None:
    """The chosen score for other thresholds."""
    if not core.uses_threshold(spec["metric"], spec):
        return None
    at, found = core.scores_by_threshold(
        actual, predicted, spec["metric"], spec, own, np.arange(1, 100) / 100
    )
    return {
        "metric": spec["metric"],
        "threshold": at.tolist(),
        "score": [float(v) if np.isfinite(v) else None for v in found],
    }


def _level_curve(actual: np.ndarray, predicted: np.ndarray, spec: dict) -> dict | None:
    """For a model that aims for a level instead of the average: how many real values stayed below it."""
    params = spec["params"]
    aims = spec["model"] == "quantile" or params.get("objective") in ("quantile", "absolute")
    if not aims:
        return None
    order = np.argsort(predicted, kind="stable")
    bins = [b for b in np.array_split(order, 10) if len(b)]
    below = actual <= predicted
    return {
        "aim": 0.5 if params.get("objective") == "absolute" else params["quantile"],
        "share": float(below.mean()),
        "predicted": [float(predicted[b].mean()) for b in bins],
        "below": [float(below[b].mean()) for b in bins],
        "rows": [len(b) for b in bins],
    }


def _curves(actual: np.ndarray, predicted: np.ndarray, spec: dict, own: dict) -> dict:
    """Small, plot-ready summaries of the out-of-fold predictions."""
    if core.is_multiclass(spec):
        return _class_curves(actual, predicted, spec["classes"])
    if spec["task"] == "regression":
        rng = np.random.default_rng(0)
        rows = np.sort(rng.choice(len(actual), min(1500, len(actual)), replace=False))
        return {
            "residuals": {
                "predicted": predicted[rows].tolist(),
                "residual": (actual - predicted)[rows].tolist(),
            },
            "level": _level_curve(actual, predicted, spec),
        }
    from sklearn.metrics import roc_curve

    false_rate, true_rate, _ = roc_curve(actual, predicted)
    keep = np.unique(np.linspace(0, len(false_rate) - 1, min(100, len(false_rate))).astype(int))
    said_yes = predicted >= spec["threshold"]
    return {
        "roc": {
            "false_positive_rate": false_rate[keep].tolist(),
            "true_positive_rate": true_rate[keep].tolist(),
        },
        "calibration": _calibration(predicted, actual),
        "confusion": {
            "true_negative": int((~said_yes & (actual == 0)).sum()),
            "false_positive": int((said_yes & (actual == 0)).sum()),
            "false_negative": int((~said_yes & (actual == 1)).sum()),
            "true_positive": int((said_yes & (actual == 1)).sum()),
        },
        "prevalence": float(actual.mean()),
        "thresholds": _threshold_curve(actual, predicted, spec, own),
    }


def explain(
    df: pl.DataFrame,
    fitted: dict,
    actual: np.ndarray,
    metric: str,
    rows: int = 20_000,
    repeats: int = 5,
    *,
    threshold: float | None = None,
    own: dict | None = None,
):
    """What the model relies on, measured on validation rows it was not trained on."""
    spec, model = fitted["spec"], fitted["model"]
    _, valid = core.fold_masks(df[FOLD].to_numpy(), spec["split"])[-1]
    rng = np.random.default_rng(spec["seed"])
    chosen = np.flatnonzero(valid)
    if len(chosen) > rows:
        chosen = np.sort(rng.choice(chosen, rows, replace=False))
    sample, truth = df[chosen], actual[chosen]
    if metric in ("roc_auc", "pr_auc", "roc_auc_macro") and len(np.unique(truth)) < 2:
        metric = "log_loss"
    answers = Answers(fitted, sample)

    def cost(predicted: np.ndarray, metric: str) -> float | None:
        """The score as something where less is better."""
        value = core.score_metrics(truth, predicted, spec["task"], threshold, only=metric, own=own).get(
            metric
        )
        return None if value is None else core.loss(metric, value, spec)

    reference = cost(answers.usual, metric)
    if reference is None:  # these rows alone do not allow it
        metric = DEFAULT_METRIC[spec["task"]]
        reference = cost(answers.usual, metric)

    def shuffle(columns: list[str]) -> dict:
        """How much worse the score gets when these columns are shuffled, all in the same new order."""
        orders = [rng.permutation(sample.height) for _ in range(repeats)]
        found = answers.with_other([sample.select(columns)[order] for order in orders])
        losses = [value for predicted in found if (value := cost(predicted, metric)) is not None]
        worse = [value - reference for value in losses] or [0.0]
        return {"importance": float(np.mean(worse)), "sd": float(np.std(worse))}

    permutation = [{"feature": f, **shuffle([f])} for f in spec["features"]]
    permutation.sort(key=lambda r: -r["importance"])
    out = {"metric": metric, "rows": len(chosen), "permutation": permutation}
    if spec["model"] != "baseline":
        # Shuffling one of two columns that say the same hides what both are worth: the other fills in.
        top = [p["feature"] for p in permutation[: cluster.MAX_COLUMNS]]
        groups = [{"features": names, **shuffle(names)} for names in cluster.linked(sample.select(top))]
        out["groups"] = sorted(groups, key=lambda g: -g["importance"])
    names = core.prep_names(fitted["prep"])
    if "gain" in model:
        total = sum(model["gain"]) or 1.0
        gain = {}
        for name, value in zip(names, model["gain"], strict=True):
            gain[name] = gain.get(name, 0.0) + value / total
        out["gain"] = [{"feature": n, "share": v} for n, v in sorted(gain.items(), key=lambda i: -i[1])]
    elif spec["model"] == "baseline" or model["kind"] != "linear":
        pass  # no weights that a person could read
    elif core.is_multiclass(spec):
        # Only differences between classes matter here, so each term is shown against its average class.
        weights = np.array(model["coef"]) - np.mean(model["coef"], axis=0)
        found = [
            {"term": name, "class": spec["classes"][c], "coefficient": float(weights[i, j])}
            for i, c in enumerate(model["seen"])
            for j, name in enumerate(names)
        ]
        out["coefficients"] = sorted(found, key=lambda r: -abs(r["coefficient"]))[:200]
        out["scaled"] = spec["prep"]["scale"]
    else:
        pairs = sorted(zip(names, model["coef"], strict=True), key=lambda i: -abs(i[1]))
        out["coefficients"] = [{"term": n, "coefficient": c} for n, c in pairs[:200]]
        out["intercept"] = model["intercept"]
        out["scaled"] = spec["prep"]["scale"]
    return out


# ---- reading runs


def get_run(store: Store, run_id: str | int) -> dict:
    run_id = f"{int(run_id):04d}" if str(run_id).isdigit() else str(run_id)
    path = store.path / "runs" / run_id / "run.json"
    if not run_id.isdigit() or not path.is_file():
        raise PipelineError(f"Run {run_id} not found.", "not_found")
    return scores.with_later(store, {"id": run_id, **read_json(path)})


def get_model_run(store: Store, run_id: str | int) -> dict:
    """A run that predicts a target. Groups and unusual rows have no right answer to compare with."""
    run = get_run(store, run_id)
    if run["task"] in core.PATTERN_TASKS:
        raise PipelineError(
            f"Run {run['id']} looks for {core.PATTERN_TASKS[run['task']]} and has no target, so this does not apply.",
            "no_target",
        )
    return run


def list_runs(store: Store) -> list[dict]:
    folders = sorted(p.name for p in (store.path / "runs").iterdir() if (p / "run.json").is_file())
    return [get_run(store, name) for name in folders]


def compare(store: Store, run_ids: list[str | int], metric: str | None = None) -> dict:
    """Compare runs fold by fold. Runs on different splits are refused a ranking.

    The interval uses the Nadeau-Bengio correction, because folds share training rows and are not independent.
    """
    from scipy import stats

    runs = [get_model_run(store, r) for r in run_ids]
    if len(runs) < 2:
        raise PipelineError("Choose at least two runs to compare.")
    metric = metric or runs[0]["metric"]
    first, rows = runs[0], []
    if not any(metric in r["summary"] for r in runs):
        scores.check_metric(metric, first["task"], first["spec"].get("classes"), scores.own_metrics(store))
        raise PipelineError(
            f"These runs do not have the score '{metric}' yet. Work it out with: ithax-ml metric score",
            "not_scored",
        )
    if not scores.same_meaning(metric, *(r for r in runs if metric in r["summary"])):
        raise PipelineError(
            f"'{metric}' was worked out with different definitions for these runs. Score them again first: open the "
            "score on the Model page, or use: ithax-ml metric score",
            "not_scored",
        )
    if any(metric not in r["summary"] for r in runs) and metric in scores.own_metrics(store):
        lacking = ", ".join(r["id"] for r in runs if metric not in r["summary"])
        raise PipelineError(
            f"Not every run has the score '{metric}' yet: {lacking}. Work it out with: ithax-ml metric score",
            "not_scored",
        )
    comparable = len({r["split_checksum"] for r in runs}) == 1 and len({r["split"] for r in runs}) == 1
    split = get_split(store, first["split"])
    k = len(first["folds"])
    for run in runs:
        same = run["split"] == first["split"]
        row = {
            "run": run["id"],
            "label": run["label"],
            "params": run["spec"]["params"],
            "features": len(run["spec"]["features"]),
            "seconds": run["seconds"],
            "score": run["summary"].get(metric),
            "comparable": same,
        }
        if run is not first and same and metric in run["summary"] and metric in first["summary"]:
            size = abs if metric == "bias" else float  # a bias of -5 is as wrong as one of 5
            diffs = np.array(
                [size(a[metric]) - size(b[metric]) for a, b in zip(run["folds"], first["folds"], strict=True)]
            )
            row["difference"] = float(diffs.mean())
            better = diffs > 0 if core.higher_is_better(metric, first["spec"]) else diffs < 0
            row["better_folds"] = f"{int(better.sum())} of {k}"
            if diffs.std(ddof=1) > 0 and split["settings"]["strategy"] not in ("time", "horizon"):
                error = float(np.sqrt(diffs.var(ddof=1) * (1 / k + 1 / (k - 1))))
                margin = float(stats.t.ppf(0.975, k - 1)) * error
                row["interval"] = [row["difference"] - margin, row["difference"] + margin]
                row["clear"] = abs(row["difference"]) > margin
        rows.append(row)
    message = None if comparable else "Not comparable: these runs were validated on different rows."
    return {
        "metric": metric,
        "higher_is_better": core.higher_is_better(metric, first["spec"]),
        "reference": first["id"],
        "comparable": comparable,
        "message": message,
        "runs": rows,
    }


def _fifths(values: pl.Series) -> tuple[pl.Series, dict[str, int]]:
    """A number cut into five parts of about the same size, named in plain words, and the order of those names."""
    from .stats import show

    known = values.fill_nan(None)
    ends = sorted({float(q) for q in (known.quantile(k / 5) for k in range(1, 5)) if q is not None})
    ends = [e for e in ends if e < known.max()]
    if not ends:
        return known.cast(pl.String), {}
    said = [show(e) for e in ends]
    if len(set(said)) < len(said):
        said = [repr(e) for e in ends]
    names = [
        f"up to {said[0]}",
        *(f"over {a} to {b}" for a, b in itertools.pairwise(said)),
        f"over {said[-1]}",
    ]
    at = np.searchsorted(ends, known.fill_null(0).to_numpy())  # a value on the edge belongs to the lower part
    cut = pl.Series([None if gone else names[i] for i, gone in zip(at, known.is_null(), strict=True)])
    return cut, {name: i for i, name in enumerate(names)}


def slices(store: Store, run_id: str | int, column: str, limit: int = 30) -> dict:
    """Validation scores for each value of a column, for example per hospital or per region."""
    run = get_model_run(store, run_id)
    if run["task"] == "forecasting":
        raise PipelineError("A forecast has scores per series and per step instead: see its curves.", "usage")
    oof = pl.read_parquet(store.path / "runs" / run["id"] / "oof.parquet", glob=False)
    dev = pl.scan_parquet(tables.split_file(store, run["split"], "dev"), glob=False)
    if column not in dev.collect_schema():
        raise PipelineError(f"No column named '{column}'.", "column_missing")
    asked = dev.select(ROW, pl.col(column).alias("__value")).collect()  # it may be called "predicted"
    values = oof.select(ROW).join(asked, on=ROW, how="left", maintain_order="left")["__value"]
    order = None
    if values.dtype.is_float() or (values.dtype.is_numeric() and values.n_unique() > limit):
        values, order = _fifths(values)
    spec = run["spec"]
    if core.is_multiclass(spec):
        actual = core.encode_target(oof["actual"], spec)
        predicted = oof.select(core.probability_columns(spec)).to_numpy()
    else:
        actual, predicted = oof["actual"].to_numpy(), oof["predicted"].to_numpy()
    # The user's own Python only runs in a job, not while a page waits for an answer.
    shown = {n: m for n, m in (spec.get("metrics") or {}).items() if m["kind"] != "python"}
    own = scores.scorers(store, {**spec, "metrics": shown})
    metric = run["metric"]
    if metric in (spec.get("metrics") or {}) and metric not in shown:
        metric = DEFAULT_METRIC[run["task"]]
    places = pl.DataFrame({"value": values, "at": range(len(values))})
    groups = places.group_by("value", maintain_order=True).agg("at", pl.len().alias("rows"))
    out = []
    groups = groups.sort("rows", descending=True)
    if order:  # five ranges of a number are read from low to high
        groups = groups.sort(pl.col("value").replace_strict(order, default=len(order), return_dtype=pl.Int64))
    for value, at, rows in groups.head(limit).iter_rows():
        found = core.score_metrics(actual[at], predicted[at], run["task"], spec["threshold"], own=own)
        out.append({"value": "(missing)" if value is None else str(value), "rows": rows, **found})
    return {"column": column, "metric": metric, "groups": out, "total_groups": groups.height}


def final_evaluation(store: Store, run_id: str | int, by: str = "") -> dict:
    """Score a run on the test rows. Recorded before the rows are opened, so it cannot happen unnoticed."""
    run = get_model_run(store, run_id)
    path, lock = store.path / "evaluations.json", store.path / ".evaluations.lock"
    own = scores.scorers(store, run["spec"], run["id"])
    scores.check_code(store, run["spec"], run["id"])  # before the rows are opened
    with file_lock(lock):
        split = get_split(store, run["split"])
        if split["rows"]["test"] == 0:
            raise PipelineError("This split set no test rows aside.", "no_test")
        earlier = split["evaluations"]
        for old in earlier:
            if old["run"] == run["id"] and "scores" in old:
                return {**old, "repeated": True}
        for part in ("dev", "test"):  # rows that are gone cannot be looked at, so nothing is recorded
            tables.split_file(store, run["split"], part)
        entry = {"run": run["id"], "split": run["split"], "source_sha256": split["source_sha256"]}
        entry["origins"] = list(split.get("origins", [split["source_sha256"]]))
        entry |= {"time": now(), "by": by, "number": len(earlier) + 1}
        store.audit("test rows opened", run=run["id"], split=run["split"], by=by, number=entry["number"])
        write_json(path, [*_evaluations(store), entry])
    opened = dict(entry)
    fitted = read_json(store.path / "runs" / run["id"] / "model.json")
    spec = fitted["spec"]
    if spec["task"] == "forecasting":
        found = forecasting.test_forecast(store, split, fitted, own)
        rows, result = split["rows"]["test"], found["scores"]
        entry["in_range"] = found["in_range"]
    else:
        test = pl.read_parquet(tables.split_file(store, run["split"], "test"), glob=False)
        predicted, _ = core.predict_pipeline(fitted, test)
        actual = core.encode_target(test[spec["target"]], {**spec, "log_target": False})
        rows = test.height
        result = core.score_metrics(actual, predicted, spec["task"], spec["threshold"], own=own)
    entry |= {
        "rows": rows,
        "scores": result,
        "validation": {m: v["mean"] for m, v in run["summary"].items()},
    }
    if earlier:
        entry["warning"] = (
            f"Test rows from this file were already used {len(earlier)} time(s) in this project. "
            "Picking a model by its test score makes that score too optimistic."
        )
    with file_lock(lock):
        write_json(path, [entry if e == opened else e for e in _evaluations(store)])
    return entry


# ---- evidence


def environment() -> dict:
    names = ["lowcodeml", "polars", "numpy", "scikit-learn", "lightgbm", "xgboost", "scipy", "threadpoolctl"]
    versions = {}
    for name in names:
        try:
            versions[name] = metadata.version(name)
        except metadata.PackageNotFoundError:
            continue
    return {
        "python": platform.python_version(),
        "platform": f"{sys.platform}-{platform.machine()}",
        "packages": versions,
    }
