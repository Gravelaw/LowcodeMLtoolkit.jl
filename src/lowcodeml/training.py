"""Splitting, training, tuning, comparing and the one recorded look at the test rows."""

from __future__ import annotations

import contextlib
import inspect
import itertools
import math
import platform
import re
import shutil
import sys
import tempfile
import time
from collections import defaultdict
from collections.abc import Callable, Iterable, Iterator
from importlib import metadata
from pathlib import Path
from typing import Any

import numpy as np
import polars as pl

from . import (
    cluster,
    codes,
    counted,
    each_row,
    folds,
    forecasting,
    further,
    honest,
    kept,
    locked,
    measures,
    model_names,
    networks,
    not_in_data,
    notes,
    originals,
    outcomes,
    own_code,
    past_answers,
    portable_network,
    rare,
    related,
    renames,
    scores,
    store_files,
    tuning,
)
from . import data as tables
from . import portable as core
from . import rules as table_rules
from .answers import Answers, columns_read
from .data import MAX_CLASSES
from .features import describe as features_used
from .folds import PeakMemory
from .portable import FOLD, ROW, TEST, PipelineError
from .profile import suspects
from .project import KNOWN_WHEN, Progress, Store, digest, file_lock, now, read_json, silent, write_json
from .scores import DEFAULT_METRIC
from .survival import (
    check_times,
    entry_of,
    event_said,
    meaning_of,
    still_true,
    usual_watch,
    without_chances,
)
from .target import TRIED, asked_scales, on_scale, scale_of
from .target import advice as target_advice
from .target import words as target_words
from .tuning import MAX_TRIALS
from .watched import FEW_WATCHED, input_checks, older_note
from .words import listed

RULES = (
    "best",
    "best_f1",
    "handle",
    "cheapest",
)  # ways to choose the answer, the first three from validation rows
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
    ended_by: str | list[str] | None = None,
    horizon: int | None = None,
    every: str | None = None,
    combine: str | None = None,
    gaps: str = "missing",
    season: int | str | list[int] | None = None,
    step: int | None = None,
    delay: int = 0,
    level: float | None = None,
    events: str | dict | list | None = None,
    before_events: int = 0,
    after_events: int = 0,
    levels: str | list[str] | None = None,
    move_fills: bool = False,
    balanced: int | None = None,
    keep: str | None = None,
    rows: list[int] | None = None,
) -> dict:
    """Set test rows aside and assign the others to folds. The two parts are written to separate files.

    Horizon, every, combine, gaps, season, step, delay and level are for forecasting projects. There the test is the last
    `horizon` periods, unless `test_size` is 0, and each fold is a window of the same length before it, `step` periods
    after the one before. `every` is the length of a period and is found from the dates. `combine` (sum, mean or last)
    joins several rows of one period. `season` counts its periods, or those of two seasons: [24, 168]. `delay` is how many periods late the data arrives, and `level` the share of values
    that the range around a forecast should hold. `events` are holidays and other special days, each with a date and a
    name, and `before_events` and `after_events` count days around them. `levels` are columns
    such as a region and a shop: totals are shown by each, and of all series.
    `ended_by` is for the time until something happens: the values of the event column after which it cannot happen any
    more. They are remembered for the table.
    A table can come with blanks filled from all rows, when the project only explored before. `move_fills` undoes those
    steps and gives the same way of filling to the preparation, which learns from training rows only.
    A table that a pipeline updates would lose its test rows with the next run. So a copy of it is split, which stays.

    `keep` names another table with the same rows, such as an older version of the file: its test rows are the test
    rows here too, and all others are to learn from. With groups, all rows of a group with a kept row are test rows.
    `balanced` is only for repeating an older split: the way in which its groups were placed. `rows` are the numbers of
    the test rows that were kept, for a project in which the other table is not there.
    """
    from . import pipelines  # it reads runs, which are made here

    asked = {k: v for k, v in locals().items() if k not in ("store", "table", "pipelines")}
    if updated_by := pipelines.of_table(store, table):
        return _split_a_copy(store, table, updated_by[0], asked)
    manifest = store.manifest()
    task = manifest["task"]
    roles = store.table_entry(table)["roles"]
    by_role = {r: c for c, r in roles.items()}
    if strategy == "group" and "group" not in by_role and _comes_again(store, table, by_role.get("id")):
        by_role["group"] = by_role["id"]  # without a group column, the rows of one id stay together
    target = by_role.get("target")
    if not target:
        raise PipelineError("Choose the target column first: the column you want to predict.", "no_target")
    if task == "analysis":
        raise PipelineError(
            "Set the project task to classification, regression, survival or forecasting before splitting.",
            "no_task",
        )
    event = by_role.get("event") if task == "survival" else None
    if task == "survival" and not event:
        raise PipelineError(
            f"Choose the event column too: the one that says if it happened, or if the row was only watched until "
            f"'{target}'. Give it the role 'event'.",
            "no_event",
        )
    ahead = {"horizon": horizon, "every": every, "combine": combine, "gaps": gaps, "season": season}
    ahead |= {"step": step, "delay": delay or None, "level": level, "events": events or None}
    ahead |= {"before_events": before_events or None, "after_events": after_events or None}
    ahead |= {"levels": levels or None}
    if task == "forecasting":
        if strategy not in (None, "horizon"):
            raise PipelineError(
                "A forecasting project always tests on the last periods. Leave the strategy out."
            )
        strategy = "horizon"
    elif strategy == "horizon" or any(v not in (None, "missing") for v in ahead.values()):
        raise PipelineError("Horizon, periods and gaps are settings of a forecasting project.", "usage")

    default = "stratified" if task in ("classification", "survival") else "random"
    natural = "group" if "group" in by_role else "time" if "time" in by_role else default
    chosen, strategy = strategy, strategy or natural
    warnings = []
    for role in ("group", "time"):
        if role in by_role and role != strategy and strategy != "horizon":
            warnings.append(
                f"'{by_role[role]}' is marked as the {role} column, but the split ignores it. "
                "Scores can look too good."
            )
        if strategy == role and role not in by_role:
            raise PipelineError(f"A {role} split needs a column with the role '{role}'.")
    if strategy == "stratified" and default != "stratified":
        raise PipelineError("A stratified split needs a classification target.")
    if keep and strategy in ("time", "horizon"):
        raise PipelineError(
            f"The test rows of {keep} cannot be kept where the latest rows are the test: models would learn from rows that "
            "came after them. Set new ones aside.",
            "keep",
        )

    from . import origin  # it reads runs, which are made here

    past_answers.check_split(store, table, by_role, strategy)
    if fills := tables.fills_ahead(store.table_entry(table)["steps"], task):
        if not move_fills:
            raise _fills_first(table, fills)
        tables.move_fills(store, table)
    unused = {c for c, r in roles.items() if r == "ignore"}
    if made_up := [c for c in tables.guessed(store, table) if c not in unused]:
        warnings.append(
            f"Blanks in {_few(made_up)} were filled from all rows before '{table}' was made, so also from its test "
            "rows. Scores can look too good. Better use the table without that fill and let the preparation do it."
        )
    warnings += tables.outdated_note(store, table)
    warnings += [n for n in tables.table_meta(store, table)["notes"] if tables.NOT_KNOWN_YET in n]
    rows_apart = None
    if strategy != "horizon":
        rows_apart = related.related_rows(store, table)
        asked = [q["column"] for q in rows_apart["questions"]]
        if strategy != "group":
            warnings += related.few_copies(
                store, table, by_role.get("id"), [*asked, *rows_apart["independent"]]
            )
        warnings += _copied_values(store, table, by_role, strategy)
    weight, once = by_role.get("weight"), tables.counts_once(store, table)
    if (weight or once) and (event or strategy == "horizon"):
        kind = "Models of the time until something happens" if event else "Forecasts"
        way = (
            f"Take the use 'weight' away from '{weight}'"
            if weight
            else f"Take back that each {once} counts once"
        )
        raise PipelineError(f"{kind} cannot use weights yet. {way} to go on without them.")
    settings = {"strategy": strategy, "folds": 5 if folds is None else folds}
    settings |= {"test_size": test_size, "seed": seed}
    if strategy in ("group", "time"):
        settings[strategy] = by_role[strategy]
    if strategy == "group" and default == "stratified" and balanced is not False:
        # By the outcome, or in survival by whether it happened.
        settings["balanced"] = core.PLACING if balanced is None else balanced
    if once and strategy == "group":
        settings["once"] = True
    kept, numbers = None, None if rows is None else pl.Series(ROW, rows, pl.UInt32)
    if keep:
        settings["keep"] = keep
        if rows is None:
            kept, numbers = locked.kept_rows(store, table, keep, settings.get("group"))
    elif strategy not in ("time", "horizon"):
        warnings += [_can_keep(store, table, one) for one in locked.keepable(store, table)[:1]]
    if settings.get("balanced") == 1 and test_size and not keep:
        warnings.append(
            f"The test rows were chosen in the way of an older split, so that scores can be compared. That way takes "
            f"the largest groups of '{by_role['group']}' too often. Set test rows aside anew, and train again, for "
            "scores that hold for groups of every size."
        )
    view = tables.view_path(store, table)
    # Only the columns that decide membership are read here; the rows are written out as a stream below.
    deciding = {
        target,
        *filter(None, [event, weight]),
        *(by_role[r] for r in ("group", "time") if r in by_role),
    }
    known = {c: r for c, r in roles.items() if r in KNOWN_WHEN} if task == "forecasting" else {}
    if task == "forecasting":
        ahead["levels"] = forecasting.check_levels(levels, list(store_files.schema(view)), by_role, combine)
        deciding |= set(ahead["levels"])
    if gone := [c for c in (target, event) if c and c not in store_files.schema(view)]:
        many = "columns" if len(gone) > 1 else "column"
        raise PipelineError(
            f"{table} no longer has the {many} {' and '.join(gone)} that it predicts. Choose what to predict again.",
            "column_missing",
        )
    df = store_files.read(view, [ROW, *deciding, *(c for c in known if c not in deciding)])
    before = df.height
    names = outcomes.names_of(store, table)
    if names:
        whole = core.rename_outcomes(df[target], names)
        df = df.with_columns(whole)
    if event:
        said = positive if positive is not None else meaning_of(store, table, event).get("happened")
        check_times(df, target, event, said, store, table)
    used = df[target].is_not_null() & (df[event].is_not_null() if event else True)
    # A period with a blank value is not a period in which nothing happened, so these rows are kept until the periods
    # are known.
    blanks = task == "forecasting" and (combine == "sum" or gaps == "zero")
    if blanks:
        used |= df[by_role["time"]].is_not_null() if "time" in by_role else used
    if keep and rows is None and (blank := (~used & _among(df, numbers)).sum()):
        raise PipelineError(locked.not_kept(keep, locked.no_answer(blank, target)), "keep")
    df = df.filter(used)
    if before > df.height:
        what = f"'{target}' or '{event}'" if event else "a target value"
        if per := tables.counted_over(store.table_entry(table)):
            what = f"{per['count']}, or with {per['over']} blank, 0 or less,"
        warnings.append(f"{before - df.height:,} rows without {what} are not used.")
    if weight:
        warnings += _check_weights(df[weight])
    labels = _spelling(store, table, target) if df[target].dtype == pl.Boolean else None
    if labels and positive in labels.values():
        positive = next(k for k, v in labels.items() if v == positive)
    classes = _classes(df[target], positive) if task == "classification" else None
    if event:
        still_true(store, table, target)
        if came := entry_of(store, table, target, None):
            raise PipelineError(
                f"Rows count only from '{came}', because some were there before the records begin. Models cannot learn "
                "from such rows yet: they would take the long lives of old rows for the usual ones. Use the questions "
                "on Explore, or keep only the rows that started after the records begin.",
                "late_entry",
            )
        event, found = event_said(store, table, df, target, event, positive, ended_by)
        event, ended = without_chances(df, event)
        warnings += [*found, *ended]
        if chosen is None and strategy == "stratified":  # too few of one kind to spread them over the folds
            fewest = df[event["column"]].cast(pl.String).value_counts(name="__rows")["__rows"].min()
            strategy = "stratified" if fewest * (1 - test_size) >= settings["folds"] + 1 else "random"
            settings["strategy"] = strategy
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
        wanted = {**ahead, "known": known, "folds": folds, "test_size": test_size, "seed": seed}
        wanted["zone"] = core.zone_of(tables.table_types(store, table).get(by_role.get("time"), ""))
        settings, found = forecasting.split_settings(df, by_role, wanted)
        warnings += found
        folds_of_rows = forecasting.pf.assign_windows(df, settings)
        if (
            blanks
            and (
                late := forecasting.pf.period_numbers(df[by_role["time"]], settings) > settings["last"]
            ).any()
        ):
            warnings.append(f"{int(late.sum()):,} rows after the last known value are not used.")
            used = used.scatter(used.arg_true().filter(pl.Series(late)), False)
            df, folds_of_rows = df.filter(pl.Series(~late)), folds_of_rows[~late]
        numbers = forecasting.pf.period_numbers(df[by_role["time"]], settings)
        periods = pl.DataFrame({"__period": numbers, "__test": folds_of_rows == TEST})
        if "group" in by_role:
            periods = periods.with_columns(df[by_role["group"]])
        periods = periods.unique()
        if combine and periods.height < df.height:
            tested = int(periods["__test"].sum())
            warnings.append(
                f"Several rows are joined into one period: {df.height:,} rows make {periods.height:,} periods, and "
                f"{tested:,} of them are test periods."
            )
    else:
        # A date that a step made, such as `read_date(...)`, has no type of the file.
        kind = tables.table_types(store, table).get(by_role["time"], "") if strategy == "time" else ""
        zone = core.zone_of(kind)
        if zone and core.shown_twice(df[by_role["time"]].drop_nulls(), zone).any():
            settings["zone"] = zone  # the clocks do not say what came first in that hour
        those = _kept_here(df, numbers, settings, keep, rows is None) if keep else None
        folds_of_rows = core.assign_folds(df, settings, event["column"] if event else target, those)
        if keep and len(those) < locked.FEW * df.height:
            warnings.append(
                f"Only {len(those):,} of {df.height:,} rows are test rows, because those of {keep} were kept. The score on "
                "them rests on few rows."
            )
        test, copied = folds_of_rows == TEST, 0
        if rows_apart["copies"] and test.any():
            copied = related.copied_tests(store, table, used, test)
        if copied and copied >= related.COPIED * test.sum():
            warnings.append(related.copied_words(copied, int(test.sum()), "unsure" in rows_apart))
        else:
            group = by_role["group"] if strategy == "group" else None
            said = related.under_new_numbers(store, table, used, test, group)
            warnings += [said] if said else []
    again = locked.repeats(store, table, view, df[ROW].filter(pl.Series(folds_of_rows == TEST)))
    if again is not None and again.height > (folds_of_rows == TEST).sum():
        warnings.append(
            f"{again.height:,} rows that your steps left out repeat one of the {int((folds_of_rows == TEST).sum()):,} test "
            "rows. They stay locked with them until you set test rows aside again."
        )
    outcome_rows = per_class = None
    if classes:
        warnings += _missing_classes(df[target], classes, folds_of_rows, settings, labels)
        outcome_rows = _outcome_rows(df[target], classes, folds_of_rows)
        per_class = np.sum(outcome_rows["folds"], axis=0).tolist()  # the rows to learn from
    if classes and (
        said := rare.rare_words(
            dict(zip([labels[c] for c in classes] if labels else classes, per_class, strict=True))
        )
    ):
        warnings.append(said)
    seen = None
    if event:
        seen = _how_watched(store, table, view, df.filter(pl.Series(folds_of_rows != TEST)), target, event)
        warnings += seen.pop("notes")
    checksum = core.folds_checksum(df[ROW].to_numpy(), folds_of_rows)
    shares, said = _seen_before(store, table, df[ROW], folds_of_rows)
    warnings += said
    entry = store.table_entry(table)
    unused = {target, *(c for c, r in entry["roles"].items() if r in ("ignore", "id", "event", "weight"))}
    inputs = [c for c in tables.table_types(store, table) if c not in unused]
    came_from, given_away, chosen = origin.for_inputs(
        store, table, [*inputs, *tables.derived_columns(store, table)]
    )
    known = tables.known_before(store, table, target)
    warnings += [text for column, text in given_away.items() if column not in known]
    if within := [c for c in _made_from(entry["steps"], target, inputs) if c not in known]:
        one = len(within) == 1
        warnings.append(
            f"'{target}' is worked out from {_few(within)}, so {'this column gives' if one else 'these columns give'} the "
            f"answer away. Give {'it' if one else 'them'} the use Not used, unless you know {'it' if one else 'them'} before "
            f"{target}."
        )
    if said := _kept_by(entry["steps"], target):
        warnings.append(said)
    if chosen := {c: said for c, said in chosen.items() if c not in known}:
        warnings.append(origin.chosen_by_target(chosen))
    split_id = digest(
        [
            checksum,
            f"{view.stem}.parquet",  # in either form, so that the same split keeps its id
            entry["snapshot"],
            settings,
            target,
            classes,
            *([event] if event else []),
            *([{"weight": weight}] if weight else []),
            *([{"once": once}] if once else []),
            *([{"outcomes": names}] if names else []),
        ]
    )
    counts = np.bincount(folds_of_rows + 1, minlength=2)
    record = {
        "id": split_id,
        "created": now(),
        "table": table,
        "snapshot": entry["snapshot"],
        "source_sha256": tables.table_meta(store, table)["source"]["sha256"],
        "origins": tables.origins(tables.table_meta(store, table)),
        "view": view.name,
        "types": tables.file_types(store, table),
        "steps": entry["steps"],
        "code_sha256": _code_sha(store, entry["steps"]),
        "target": target,
        "event": event,
        **({"weight": weight} if weight else {"weight": f"1 / rows of {once}", "once": once} if once else {}),
        **({"outcomes": names} if names else {}),
        **({"counted": per} if (per := tables.counted_over(entry)) else {}),
        **({"watched": seen} if seen else {}),
        "classes": classes,
        "labels": [labels[c] for c in classes] if classes and labels else None,
        "settings": settings,
        "checksum": checksum,
        "rows": {
            "dev": int((folds_of_rows != TEST).sum()),
            "test": int(counts[0]),
            "folds": counts[1:].tolist(),
        },
        "outcome_rows": outcome_rows,
        "related": rows_apart,
        "came_from": came_from,
        **({"shares": shares} if shares else {}),
        **({"class_rows": per_class} if classes else {}),
        "excluded": before - df.height,
        "warnings": warnings,
        **({"kept": _same_test(_split_record(store, kept))} if kept else {}),
        **({locked.REPEATS: again.height} if again is not None else {}),
    }
    with store.new_folder("splits", split_id, key="dev") as work:
        every = pl.Series(FOLD, folds_of_rows)
        if len(used) > df.height:  # rows without a target have no fold
            every = every.gather(pl.select(pl.when(used).then(used.cum_sum() - 1)).to_series())
        # Side by side, not matched by row number: these are the rows of the same file, in the same order.
        labelled = pl.concat([store_files.scan(view, exact=True), every.to_frame().lazy()], how="horizontal")
        if names:
            order = labelled.collect_schema().names()
            renamed = pl.concat([labelled.drop(target), whole.to_frame().lazy()], how="horizontal")
            labelled = renamed.select(order)
        dev, test = labelled.filter(pl.col(FOLD) != TEST), labelled.filter(pl.col(FOLD) == TEST).drop(FOLD)
        if once:  # each part by itself: how many rows an ID has in the test is not known while learning
            dev, test = (
                part.with_columns(core.once_each(once).alias(record["weight"])) for part in (dev, test)
            )
        store_files.write(store, dev, work / "dev")
        store_files.write(store, test, work / "test")
        if again is not None:
            store_files.write(store, again, work / locked.REPEATS)
        write_json(work / "split.json", record)
    kept_as = store.path / "splits" / split_id / "split.json"
    if "related" not in (old := read_json(kept_as)):  # the same rows were set aside before anybody looked
        more = {"related": rows_apart, "outcome_rows": outcome_rows, "came_from": came_from}
        write_json(kept_as, {**old, **more})
    elif again is not None and locked.REPEATS not in old:  # an older version of the app made it
        store_files.write(store, again, kept_as.with_name(locked.REPEATS))
        write_json(kept_as, {**old, "warnings": warnings, locked.REPEATS: again.height})
    elif (
        old["warnings"] != warnings
    ):  # somebody has answered a question since, or the app has learned to ask it
        write_json(kept_as, {**old, "warnings": warnings})

    held, ends = locked.for_others(store, table, split_id)

    def lock(manifest: dict) -> None:
        if "unsure" in manifest["tables"][table]:  # setting test rows aside again answers it
            locked.settle(
                manifest, [f["split"] for f in manifest["tables"][table]["unsure"]["from"].values()]
            )
        locked.lock(manifest, held)
        manifest["tables"][table].pop("changed_prepared", None)
        manifest["locks"] = {**tables.locks(manifest), table: split_id}  # other tables keep theirs
        manifest["active_split"] = {"id": split_id, "table": table}

    store.update(lock)
    store.audit(
        "split created",
        split=split_id,
        table=table,
        checksum=checksum,
        test_rows=record["rows"]["test"],
        ends=ends,
    )
    return get_split(store, split_id)


def _among(df: pl.DataFrame, numbers: pl.Series) -> pl.Series:
    return df[ROW].is_in(numbers.cast(df[ROW].dtype).implode())


def _kept_here(df: pl.DataFrame, numbers: pl.Series, settings: dict, of: str, new: bool) -> pl.Series:
    """The rows that are the test here, when those of another table are kept. A group stays whole. A `new` split does
    not take far more rows for that."""
    test = first = _among(df, numbers)
    if group := settings.get("group"):
        test = df[group].is_in(df.filter(test)[group].drop_nulls().unique().implode()).fill_null(False) | test
        if new and (why := locked.too_many(test.sum(), first.sum(), group)):
            raise PipelineError(locked.not_kept(of, why), "keep")
    if not test.any():
        raise PipelineError(f"No row with a known target is a test row of {of}. Set new ones aside.", "keep")
    return df.filter(test)[ROW]


def _can_keep(store: Store, table: str, kept: dict) -> str:
    """Said when new test rows are drawn in a table that holds those of another."""
    if why := kept.get("why"):
        return (
            f"Test rows of {kept['table']} are in this table too, and models can learn from them here. They cannot be "
            f"kept: {why}"
        )
    return (
        f"{kept['rows']:,} of the {kept['of']:,} test rows of {kept['table']} are in this table too, and models can learn "
        f"from them here. To keep the same test rows in both tables, choose this when you set rows aside. In Python: "
        f'p.split("{table}", keep="{kept["table"]}"). On the command line: --keep "{kept["table"]}".'
    )


def repeat_split(store: Store, table: str, old: dict) -> tuple[dict, str | None]:
    """Set rows aside in the way of an older split, and what is different now. Rows of another table are kept again
    where they are still found, and otherwise new ones are drawn."""
    how = split_options(old)
    if not (keep := how.get("keep")):
        return make_split(store, table, **how), None
    if any(one["table"] == keep for one in locked.keepable(store, table)):
        try:
            return make_split(store, table, **how), None
        except PipelineError as error:
            if error.code != "keep":
                raise
            said = f"{error} That was done."
    else:
        said = f"The test rows of {keep} are not found in {table} any more, so new ones were set aside."
    del how["keep"]
    return make_split(store, table, **how), said


def test_rows(store: Store, split_id: str) -> list[int]:
    """The numbers of the test rows, for where a split that kept those of another table is made again without it."""
    return store_files.scan(tables.split_file(store, split_id, "test")).select(ROW).collect()[ROW].to_list()


def _split_record(store: Store, split_id: str) -> dict:
    return read_json(store.path / "splits" / split_id / "split.json")


def _same_test(split: dict) -> list[str]:
    """The split, and those whose test rows it kept: who opens the rows of one has seen those of all."""
    return [split["id"], *split.get("kept", [])]


def _how_watched(store: Store, table: str, view: Path, dev: pl.DataFrame, target: str, event: dict) -> dict:
    """How long rows were watched, and whether the inputs go with who was lost early. Test rows stay unseen."""
    roles, unusual = store.table_entry(table)["roles"], tables.left_out(store, table, target)
    file = store_files.scan(view).join(dev.lazy().select(ROW), on=ROW, how="semi")
    texts = {c for c, kind in tables.table_types(store, table).items() if kind in core.TEXT_TYPES}
    inputs = [
        c
        for c in file.collect_schema()
        if c != ROW
        and (roles.get(c) == "feature" or (c not in roles and c not in unusual and c not in texts))
    ]
    usual = usual_watch(
        dev[target].cast(pl.Float64).to_numpy(), core.happened(dev[event["column"]], event), None
    )
    found = {"usual": usual, **input_checks(store, table, target, event["column"], file, inputs)}
    if older := older_note(store, table, target):
        found |= {"notes": [older, *found["notes"]], "older": older}
    return found


def _made_from(steps: list[dict], target: str, inputs: list[str]) -> list[str]:
    """The inputs that a formula of the table makes the target from, also over other formulas."""
    then = {c: c for c in [*inputs, target]}  # what each was called before the steps from here on
    read = {target}
    for step in reversed(steps):
        if step["op"] == "rename":
            back = {new: old for old, new in step["names"].items()}
            then, read = {c: back.get(n, n) for c, n in then.items()}, {back.get(n, n) for n in read}
        elif step["op"] == "derive" and step["name"] in read and not step.get("watched"):
            read |= core.formula_columns(step["formula"])
    return [c for c in inputs if then[c] in read]


def _kept_by(steps: list[dict], target: str) -> str | None:
    """A word about fixes that choose rows by the target. Leaving out the rows without a target is none of them."""
    name, found = target, []
    for number, step in reversed([*enumerate(steps, 1)]):
        if step["op"] == "rename":
            name = next(iter(core.back_through(step, {name})))
        elif step["op"] == "filter":
            known = {f"not is_missing({n})": "True" for n in (name, core.written(name))}
            rule = step["formula"]
            for old, new in known.items():
                rule = rule.replace(old, new)
            found += [number] if name in core.formula_columns(rule) else []
        elif step["op"] == "dedupe" and step.get("by") == name:
            found.append(number)
    if not found:
        return None
    fixes = (
        f"Fix {found[0]} chooses" if len(found) == 1 else f"Fixes {listed([*map(str, found[::-1])])} choose"
    )
    return (
        f"{fixes} rows by '{target}', the target. New rows cannot be chosen that way, because nobody knows their "
        f"{target} yet. So the scores hold for rows like those that stayed, and can look too good."
    )


def _few(columns: list[str]) -> str:
    more = len(columns) - 5
    return ", ".join(columns[:5]) + (f" and {more} more" if more > 0 else "")


def _check_weights(column: pl.Series) -> list[str]:
    """Refuse weights that say nothing, and warn when a few rows decide everything."""
    name = column.name
    if not column.dtype.is_numeric():
        raise PipelineError(f"The weights in '{name}' must be numbers. Change its type, or its use.")
    found = column.cast(pl.Float64).fill_nan(None)
    wrong = {
        "blank": found.null_count(),
        "zero": int((found == 0).sum()),
        "negative": int((found < 0).sum()),
        "without end": int(found.is_infinite().sum()),
    }
    if any(wrong.values()):
        said = [f"{count:,} {'is' if count == 1 else 'are'} {what}" for what, count in wrong.items() if count]
        raise PipelineError(
            f"Of the weights in '{name}', {' and '.join(said)}. Correct them or remove these rows.",
            "bad_weights",
        )
    weight = found.to_numpy()
    if not len(weight):
        return []
    much, most = core.effective_rows(weight), weight.max() / weight.sum()
    notes = []
    if much < len(weight) / 2:
        wide = " Ranges of scores will be too narrow." if much < len(weight) / 5 else ""
        notes.append(
            f"The weights in '{name}' are uneven: {len(weight):,} rows tell about as much as {much:,.0f} equal ones.{wide}"
        )
    if most > 0.05:
        notes.append(f"One row holds {most:.0%} of all the weight in '{name}'. Check that it is right.")
    return notes


def _copied_values(store: Store, table: str, by_role: dict[str, str], strategy: str) -> list[str]:
    """One lab result that "Combine tables" wrote to every second of its product is still one result."""
    links = renames.copied(store, table)
    said, view = [], store_files.scan(tables.view_path(store, table))
    there, target = view.collect_schema().names(), by_role["target"]
    for link in links:
        by, other = [c for c in link["by"] if c in there], link["table"]
        if link.get("later"):
            said.append(
                f"{link['later']} Scores look too good if a model learns what it cannot know in time."
            )
        if by:
            rows, different = (
                view.select(pl.len(), pl.struct(by).n_unique().alias("n")).collect(engine="streaming").row(0)
            )
            if different >= 0.95 * rows:  # hardly anything was copied
                continue
        if target in link["columns"]:
            said.append(
                f"'{target}' was copied from {other} to many rows, so one answer counts once for every row that got it, and "
                f'scores look surer than they are. To predict it, start from {other} in "Combine tables" and summarize the '
                "other table up to each of its rows."
            )
        if not by and link["moment"] and strategy not in ("time", "group"):
            said.append(
                f"Rows close in time have the same values of {other}, and can end up on both sides of the split, so scores can "
                f"look too good. Give '{link['moment']}' the use Time to test on later rows."
            )
        known = {c for c in by if tables.names_rows(c)} | {by_role.get("id")}
        if by and strategy not in ("time", "group") and not set(by) & known:  # said for those already
            names = " and ".join(f"'{c}'" for c in by)
            said.append(
                f"{names} {'has' if len(by) == 1 else 'have'} {different:,} values in {rows:,} rows, and rows with the same one "
                f"share their values of {other}. They can end up on both sides of the split, so scores can look too good. Give "
                f"'{by[0]}' the use Group to keep them together."
            )
    return said


def _spelling(store: Store, table: str, target: str) -> dict[str, str] | None:
    """How the file writes yes and no, so predictions use the same words: {"false": "No", "true": "Yes"}."""
    lf = tables.source_scan(store, table)
    in_file = {n: c for c, n in tables.names_now(store, table).items()}
    target = in_file.get(target, target)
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
            "otherwise join rare outcomes: see their names."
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


def _missing_classes(
    column: pl.Series, classes: list[str], folds: np.ndarray, split: dict, labels: dict | None = None
) -> list[str]:
    """Outcomes that some part of the split cannot learn or check, which group and time splits can cause."""
    codes = core.encode_target(column, {"task": "classification", "classes": classes}).astype(int)

    def absent(rows: np.ndarray) -> set[str]:
        return {
            (labels or {}).get(classes[i], classes[i])
            for i in np.flatnonzero(np.bincount(codes[rows], minlength=len(classes)) == 0)
        }

    if len(classes) == 2:
        return _one_sided(absent, folds, split)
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


def _known_when(split: dict) -> dict[str, str]:
    """When the other columns of a forecast are known, as it was said before the split."""
    return split["settings"].get("known", {})


def _one_sided(absent: Callable, folds: np.ndarray, split: dict) -> list[str]:
    """With two outcomes, a part that has only one of them cannot be learned from, and gives no ROC AUC."""
    if gone := absent(folds != TEST):
        raise PipelineError(
            f"The rows to learn from hold no '{min(gone)}', so there is nothing to tell apart. All such rows are "
            f"in the test rows. {_OTHER_WAY[split['strategy'] == 'time']}",
            "one_outcome",
        )
    masks = core.fold_masks(folds, split)
    cannot = [i + 1 for i, (train, _) in enumerate(masks) if absent(train)]
    checks = [i + 1 for i, (_, valid) in enumerate(masks) if absent(valid) and i + 1 not in cannot]
    said = []
    if cannot:
        said.append(
            f"The rows that fold {_listed(cannot)} would learn from hold only one outcome, so training will stop. "
            "Use fewer folds."
        )
    if checks:
        rarest = min(set().union(*(absent(masks[i - 1][1]) for i in checks)))
        said.append(
            f"No row with '{rarest}' in fold {_listed(checks)}, so its scores say little. Use fewer folds."
        )
    if (folds == TEST).any() and (gone := absent(folds == TEST)):
        said.append(f"No row with '{min(gone)}' in the test rows, so the final score will say little.")
    return said


_OTHER_WAY = {
    False: "Set fewer rows aside, or try another seed.",
    True: "Set fewer rows aside, so that the time to learn from reaches further.",
}


def _listed(numbers: list[int]) -> str:
    return " and ".join(filter(None, [", ".join(map(str, numbers[:-1])), str(numbers[-1])]))


def _outcome_rows(column: pl.Series, classes: list[str], folds: np.ndarray) -> dict:
    """The rows of each outcome in the test rows and in every fold, in the order of `classes`."""
    codes = core.encode_target(column, {"task": "classification", "classes": classes}).astype(int)
    table = np.zeros((int(folds.max()) + 2, len(classes)), dtype=int)
    np.add.at(table, (folds + 1, codes), 1)
    return {"test": table[0].tolist(), "folds": table[1:].tolist()}


def get_split(store: Store, split_id: str | None = None) -> dict:
    if split_id is None:
        active = store.manifest().get("active_split")
        if not active:
            raise PipelineError(
                "Split the data first. Models and what is said about them come from the rows that are left to learn from.",
                "no_split",
            )
        split_id = active["id"]
    path = store.path / "splits" / split_id
    if not (path / "split.json").is_file():
        raise PipelineError(f"Split {split_id} not found.", "not_found")
    split = read_json(path / "split.json")
    split["evaluations"] = [e for e in _evaluations(store) if _same_rows(e, split)]
    entry = store.manifest()["tables"].get(split["table"])
    if split.get("related"):  # what was answered since is not asked again
        said = (entry or {}).get("independent", [])
        split["related"]["questions"] = [q for q in split["related"]["questions"] if q["column"] not in said]
    split["stale"] = entry is None or not (
        entry["snapshot"] == split["snapshot"]
        and tables.same_values(entry["steps"], split["steps"])
        and entry["roles"].get(split["target"]) == "target"
        and (split.get("outcomes", {}) == outcomes.names_of(store, split["table"]))
        and _counts_rows_as_before(store, split, entry)
        and (not split.get("event") or entry["roles"].get(split["event"]["column"]) == "event")
        and {c: r for c, r in entry["roles"].items() if r in KNOWN_WHEN} == _known_when(split)
        and _code_sha(store, split["steps"]) == split["code_sha256"]
        and tables.file_types(store, split["table"]) == split["types"]
    )
    split["open"] = locked.why_open(store, split)
    if split["settings"]["strategy"] == "horizon":
        split["ahead"] = forecasting.how_far(split["settings"])
    return split


def _counts_rows_as_before(store: Store, split: dict, entry: dict) -> bool:
    """Whether the rows still weigh what they weighed when the split was made."""
    once = tables.counts_once(store, split["table"])
    if once or "once" in split:
        return split.get("once") == once
    return split.get("weight") == next((c for c, r in entry["roles"].items() if r == "weight"), None)


def _seen_before(store: Store, table: str, rows: pl.Series, folds: np.ndarray) -> tuple[list[str], list[str]]:
    """The older splits whose test rows are among those of a new one, although they came with another copy of the source,
    and what a person has to know about those that a model now learns from."""
    entry = store.table_entry(table)
    snapshot, held = entry["snapshot"], (entry.get("locked") or {}).get("from", {}).values()
    # Those of a table that was removed, or whose rows were replaced, were locked here until now.
    ended = {f["split"] for f in held}
    kept = {*tables.locks(store.manifest()).values(), *(e["split"] for e in _evaluations(store)), *ended}
    files = [store.path / "splits" / split_id / "split.json" for split_id in sorted(kept)]
    older = [read_json(path) for path in files if path.is_file()]
    same = [split for split in older if split["snapshot"] == snapshot and split["id"] in ended]
    older = [split for split in older if split["snapshot"] != snapshot]
    found, said = locked.seen_before(store, table, older), []
    numbers = found | {split["id"]: pl.Series(test_rows(store, split["id"])) for split in same}
    for split in [*older, *same]:
        if (at := numbers.get(split["id"])) is not None:
            learned = int((rows.is_in(at.implode()).to_numpy() & (folds != TEST)).sum())
            if learned:
                of = f"{learned:,} of the {split['rows']['test']:,} test rows set aside in {split['table']}"
                said.append(
                    f"{of} are now among the rows to learn from. A new model can only be scored on the new test "
                    "rows, and an older one only on its own."
                )
    return list(found), said


def _same_rows(look: dict, split: dict) -> bool:
    """Whether a look at test rows can have shown rows of this split: they share an imported file, or rows that came
    with two copies of one source, and the split was not made from rows that left those test rows out."""
    mine, opened = {*_same_test(split)}, {look["split"], *look.get("kept", [])}
    if opened & {*mine, *split.get("shares", ())} or mine & {*look.get("shares", ())}:
        return True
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


def _one_word_each(rows: pl.LazyFrame, column: str) -> bool:
    """Whether the texts of a column are codes, such as those of a bank or an account, and not sentences."""
    some = rows.select(pl.col(column).drop_nulls().head(1000).cast(pl.String).str.strip_chars()).collect()
    return bool(some.height) and not some[column].str.contains(r"\s").any()


def feature_choice(
    store: Store, split: dict, features: list[str] | None = None, prep: dict | str | None = None
) -> tuple[list[str], list[str]]:
    """Columns to model with, and notes on columns that were left out. Free text is left out, unless `prep`, or what
    is kept with the table, says how to read it."""
    frame = store_files.scan(tables.split_file(store, split["id"], "dev"))
    columns = [c for c in frame.collect_schema() if c not in (ROW, FOLD)]
    roles = store.table_entry(split["table"])["roles"]
    unusual = tables.left_out(store, split["table"], split["target"])
    few, types = tables.few_values(store, split["table"]), tables.types_after(split["steps"], split["types"])
    answers = [split["target"], *([split["event"]["column"]] if split.get("event") else [])]
    found = tables.found_columns(store, split["table"])
    if features:
        unknown = [f for f in features if f not in columns]
        if unknown:
            raise PipelineError(f"No column named {', '.join(unknown)}.", "column_missing")
        if any(a in features for a in answers):
            also = f" Nor can the event column '{answers[1]}'." if len(answers) > 1 else ""
            raise PipelineError(f"The target cannot also be a feature.{also}", "target_leak")
        if split.get("weight") in features:
            raise PipelineError(
                f"'{split['weight']}' says how many cases a row stands for, so it cannot also be an input."
            )
        for f in features:
            for answer in (a for a in answers if a in found.get(f, [])):
                raise PipelineError(
                    f"'{f}' was worked out with '{answer}' among its columns, so it already holds the "
                    "answer. Search again without the target, or leave this column out.",
                    "target_leak",
                )
        chosen = list(dict.fromkeys(features))
        return chosen, _found_notes([f for f in chosen if f in found])
    chosen, notes = [], []
    how = prep_settings(prep) if prep is not None else store.table_entry(split["table"]).get("prep", {})
    for column in columns:
        role = roles.get(column)
        if column == split.get("weight"):
            continue
        own = how.get("columns", {}).get(column, {}).get("dates")
        parts = role == "time" and own == "parts"
        if (
            parts and column not in answers
        ):  # it orders the rows, and its hours and weekdays are an input all the same
            chosen.append(column)
            continue
        if role == "time" and own is None and how.get("dates") == "parts" and prep != "auto":
            notes.append(
                f"'{column}' puts the rows in order, so its hours and weekdays were left out. To use them, set dates to "
                f"parts for this column itself."
            )
        if column in answers or role in ("id", "ignore", "group", "time", "target", "event", "weight"):
            continue
        if why := unusual.get(column):
            words = {
                "names rows": "it only names the rows, and new rows have other names",
                "empty": "it has no value in any row",
                "table name": "it says which table a row came from, and a file with new rows does not",
                "row number": "it only says where a row stood in the file",
                "same rows": f"it was worked out from the same rows as '{split['target']}', and new rows have neither",
            }[why]
            more = "" if why == "empty" else " Give it the role 'feature' to use it."
            notes.append(f"'{column}' was left out: {words}.{more}")
            continue
        if role is None and column in few and types.get(column) not in core.LABEL_TYPES:
            notes.append(
                f"'{column}' is called an id but has only {few[column]} values, so it is used as an input. If they are "
                "labels, such as kinds or places, give it the type category."
            )
        if role is None and types.get(column) in core.TEXT_TYPES:
            if how.get("columns", {}).get(column, {}).get("text") in ("answers", "words", "pieces"):
                chosen.append(column)
                continue
            if how.get("text") == "auto_answers" and features_of_cells(store, split, column):
                notes.append(
                    f"'{column}' holds several answers per cell, so it is an input: one column per answer."
                )
                chosen.append(column)
                continue
            notes.append(
                f"'{column}' holds many different codes or names and was left out. Give it the role 'feature' to use them."
                if _one_word_each(frame, column)
                else f"'{column}' is free text and was left out. Give it the role 'feature' to use its words."
            )
            continue
        if known := [a for a in answers if a in found.get(column, [])]:
            notes.append(
                f"'{column}' was left out: it was worked out with '{known[0]}' among its columns, so it "
                "already holds the answer."
            )
            continue
        chosen.append(column)
    if not chosen:
        why = "".join(f" {note}" for note in notes[:3])
        raise PipelineError(f"There are no feature columns left to train on.{why}", "no_features")
    return chosen, notes + _found_notes([c for c in chosen if c in found])


def table_of(store: Store, split: dict, features: list[str] | None = None) -> tuning.Table:
    """What the usual places of a search follow. Without `features` the columns are counted by their uses."""
    away = {"id", "ignore", "group", "time", "target", "event", "weight"}
    if features is None and split["settings"]["strategy"] != "horizon":
        roles = store.table_entry(split["table"])["roles"]
        features = [
            c for c in columns_there(store, split) if c not in (ROW, FOLD) and roles.get(c) not in away
        ]
    return tuning.table_of(split, len(set(features or ())) or None)


def settled(model: str, task: str, params: dict) -> dict:
    """The settings of an earlier run with the usual values of those that came to this model since then."""

    try:
        return (
            forecasting.pf.check_forecaster(model, params)
            if task == "forecasting"
            else core.check_model(model, task, params)
        )
    except PipelineError:  # a kind or a value of another version of the app
        return params


def columns_there(store: Store, split: dict) -> list[str]:
    return list(store_files.schema(tables.split_file(store, split["id"], "dev")))


def with_groups(
    store: Store, split: dict, preps: list[dict], chosen: list[str]
) -> tuple[list[dict], list[str], list[str]]:
    """The settings, the inputs with the columns that only say which rows are compared, and notes about them."""
    answers = [split["target"], *([split["event"]["column"]] if split.get("event") else [])]
    pairs = {c: g for p in preps for c, g in core.compared_with(p, chosen).items()}
    schema = store_files.schema(tables.split_file(store, split["id"], "dev")) if pairs else {}
    for one in preps:
        core.check_compared(schema, chosen, one)
    for column, group in pairs.items():
        if group in (*answers, split.get("weight")):
            what = "the target" if group in answers else "the weight of the rows"
            raise PipelineError(
                f"'{column}' cannot be compared within '{group}': that is {what}. Choose a column that is known for "
                "new rows, such as the hospital."
            )
    apart = split["settings"].get("group") if split["settings"]["strategy"] == "group" else None
    alone = [c for c, g in pairs.items() if g == apart]
    notes = []
    if alone:
        it = f"'{alone[0]}'" if len(alone) == 1 else "those columns"
        notes.append(
            f"{listed(alone)}: compared with the average of the same '{apart}', but the test rows are of "
            f"'{apart}' that training never sees. There the new column only repeats {it}, so the scores do not show "
            "what the comparison is worth."
        )
    preps, chosen = core.read_groups(preps, chosen)
    return preps, chosen, notes


def features_of_cells(store: Store, split: dict, column: str) -> bool:
    """Whether the cells of a text column clearly hold several answers each. Automatic never goes by a comma."""
    rows = store_files.scan(tables.split_file(store, split["id"], "dev")).select(column)
    return core.find_separator(rows.head(20_000).collect()[column]) not in (None, ",")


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


def _comes_again(store: Store, table: str, column: str | None) -> bool:
    view = tables.view_path(store, table)
    if not column or column not in store_files.schema(view):
        return False
    return bool(store_files.read(view, [column])[column].drop_nulls().is_duplicated().any())


def _split_a_copy(store: Store, table: str, pipeline: str, asked: dict) -> dict:
    from . import pipelines

    task = store.manifest()["task"]
    if fills := tables.fills_ahead(store.table_entry(table)["steps"], task):
        if not asked["move_fills"]:
            raise _fills_first(table, fills)
        tables.move_fills(store, table)  # the preparation of the copy has them, too
    name = pipelines.fixed_copy(store, table)
    try:
        split = make_split(store, name, **asked)
    except BaseException:
        store.update(lambda m: m["tables"].pop(name))
        raise
    said = f"The pipeline {pipeline} updates {table}. So the test rows were set aside in a copy that stays as it is: {name}."
    return {**split, "warnings": [said, *split["warnings"]]}


def _fills_first(table: str, fills: list[dict]) -> PipelineError:
    columns = ", ".join(dict.fromkeys(c for s in fills for c in s["columns"]))
    return PipelineError(
        f"Blanks in {columns} are filled from rows that a model may not know, such as the test rows, which "
        "makes it look better than it is. Move this to the preparation, which learns from training rows only. "
        f'In Python: p.split("{table}", move_fills=True). On the command line: --move-fills.',
        "fills",
    )


def split_options(split: dict) -> dict[str, Any]:
    """What `make_split` has to be told to set rows aside in the same way again, in another table or project. Every
    setting is used here, or named in `_FROM_THE_TABLE`, so that a new one cannot be lost without a word."""
    how = {k: v for k, v in split["settings"].items() if k not in _FROM_THE_TABLE and v is not None}
    if (
        "group" in split["settings"]
    ):  # a split from before groups were balanced does not say how it placed them
        how["balanced"] = split["settings"].get("balanced", False)
    if longer := how.pop("second_season", None):
        how["season"] = [how["season"], longer]
    if events := how.pop("events", None):
        how |= {"events": events["days"], "before_events": events["before"], "after_events": events["after"]}
    if unknown := how.keys() - inspect.signature(make_split).parameters.keys():
        raise PipelineError(
            f"This version cannot repeat the test rows: it does not know {', '.join(sorted(unknown))}."
        )
    if split["classes"] and len(split["classes"]) == 2:
        how["positive"] = split["classes"][1]
    return how


# Settings of a split that follow from the table: the uses of its columns, its dates and what is remembered about it.
_FROM_THE_TABLE = {
    *("group", "time", "once", "known"),
    *("anchor", "period_end", "moment", "last", "rare", "zone"),
}


def split_grid(grid: dict[str, list] | None) -> tuple[dict | None, dict]:
    """The settings of the model, and those of the preparation, which are written as `prep.name`. The scale of the
    target goes with them, because it too changes what every model learns from."""
    grid = grid or {}
    before = {k: k == TRIED or k.startswith("prep.") for k in grid}
    prep = {k.removeprefix("prep."): v for k, v in grid.items() if before[k]}
    if WHOLE in prep:
        raise PipelineError("Whole preparations are tried as prep, not as prep.prep.", "usage")
    if WHOLE in grid:
        prep[WHOLE] = grid[WHOLE]
        before[WHOLE] = True
    if "columns" in prep:
        raise PipelineError("Settings for single columns cannot be tried in a grid.", "usage")
    return {k: v for k, v in grid.items() if not before[k]} or None, prep


def _tried(spec: dict) -> dict:
    """The preparation of a trial and the scale of its target, by the names that a grid has for them."""
    return {**core.MORE_PREP, **spec["prep"], TRIED: scale_of(spec)} | (
        {WHOLE: spec["prep_tried"]} if "prep_tried" in spec else {}
    )


def prep_settings(
    prep: dict | str | None, chosen: list[str] | None = None, there: list[str] | None = None
) -> dict:
    """The settings of a preparation: "auto", settings by name, or a saved one. With `chosen`, a saved one goes without
    its settings for columns that are not inputs here, and with `there`, all columns of the table, without comparisons
    within a group that is not among them."""
    if prep == "auto":
        return dict(core.AUTO_PREP)
    from . import reuse

    settings, mark = reuse.split_prep(prep)
    if mark and chosen is not None:
        settings, _ = reuse.fitting(settings, chosen)
        if there:
            settings, _ = reuse.comparable(settings, there)
    return settings or {}


WHOLE = "prep"  # in a grid: whole preparations to try, each as in `prep`


def _whole_preps(
    prep_grid: dict[str, list],
    prep: Any,
    chosen: list[str],
    table: str,
    there: list[str],
    again_so: bool = False,
) -> tuple[list, list[str]]:
    """The preparations that trials start from, as (settings, stamp, words), and notes about them. `again_so`: they
    come from an earlier run, so their stamps stay as they are."""
    from . import reuse

    out, notes = [], []
    values = prep_grid.get(WHOLE, [prep])
    if not isinstance(values, list) or not values:
        raise PipelineError("Every grid setting needs a list of values.")
    for number, one in enumerate(values, 1):
        settings, mark = reuse.split_prep(one)
        if mark and again_so:
            mark = one["saved"]
        if settings == "auto":
            settings = dict(core.AUTO_PREP)
        words = "auto" if one == "auto" else f"settings {number}"
        if mark:
            settings, said = reuse.for_columns(settings, mark, chosen, table, there)
            words = f"{mark['name']}@{mark['version']}"
            notes += said
        out.append((core.check_prep(settings or {}, chosen), mark, words))
    if len({w for _, _, w in out}) < len(out):
        raise PipelineError("The same preparation is in the grid twice.", "usage")
    return out, notes


def _group_column(split: dict) -> list[str]:
    """Target averages must not mix rows of one group, so the group column is read with the inputs."""
    return [split["settings"]["group"]] if split["settings"]["strategy"] == "group" else []


def _weight_column(spec: dict) -> list[str]:
    return [spec["weight"]] if spec.get("weight") else []


def learned(store: Store, run: dict, scorer: Any) -> dict | None:
    """Between which numbers each column lay in the rows that a run learned from. None when they were deleted."""
    if scorer.forecasts:
        return None
    try:
        if run["task"] in core.PATTERN_TASKS:
            rows = store_files.read(store.path / "runs" / run["id"] / "rows", [ROW])
            frame = scorer.frame(
                raw_inputs(store, run, scorer.spec["inputs"], rows[ROW], scorer.spec["steps"]).lazy()
            )
        else:
            frame = store_files.read(tables.split_file(store, run["split"], "dev"))
    except (PipelineError, OSError):
        return None
    return each_row.learned_from(frame, scorer.spec)


def raw_inputs(
    store: Store, split: dict, inputs: dict[str, str], rows: pl.Series, steps: Iterable[dict] = ()
) -> pl.DataFrame:
    """Typed input columns of the chosen rows as they were imported, before table steps. With the `steps` of the model
    also the columns by which these find a row that got one value corrected."""
    lf = core.cast_table(
        tables.source_rows(store, split["snapshot"]), {**core.names_of_rows(steps), **inputs}
    )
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
            raw = raw_inputs(store, split, spec["inputs"], sample[ROW], spec["steps"])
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
    steps: list[dict], needed: set[str], types: dict[str, str], *answers: str, weight: str | None = None
) -> tuple[dict, list[dict]]:
    """Only the raw columns and table steps that new rows really need. `types` have the names of the file. New rows can
    have the weights, but need not."""
    kept: list[dict] = []
    in_file, known = core.names_before(steps, types), {*answers, *filter(None, [weight])}
    needed, everything, answers = set(needed), False, {in_file.get(c, c) for c in answers}
    for at in range(len(steps) - 1, -1, -1):
        step = steps[at]
        reads = core.step_columns(step)
        if step["op"] in core.ROW_REMOVING or (step["op"] == "columns" and not everything):
            continue
        if step["op"] == "cell" and not everything:
            if step["column"] in needed:
                kept.append(step := _cell_for_new_rows(steps[:at], step, types))
                # New rows can say who they are. Only what works out an ID makes it a column that they must have.
                (known if step.get("in_file") else needed).add(step["id"])
            continue
        if reads is None:  # a python step may read anything that exists before it
            needed |= {c for c in types if c not in answers}
            everything = True
        if step["op"] == "rename":
            # New rows have no answer, but a file that says later what happened calls it by its older name too.
            if everything or set(step["names"].values()) & (needed | known):
                kept.append(step if everything else core.only_for(step, needed | known))
            needed, known = core.back_through(step, needed), core.back_through(step, known)
        elif everything:
            kept.append(step)
        elif step["op"] == "derive" and step["name"] in needed:
            needed = (needed - {step["name"]}) | reads
            kept.append(step)
        elif core.changes(step) & needed:
            kept.append(core.only_for(step, needed))
            needed |= core.step_columns(kept[-1])  # filling from other rows also reads who and when
    inputs = {c: core.read_as(types[c]) for c in types if c in needed}
    return inputs, kept[::-1]


def _cell_for_new_rows(before: list[dict], step: dict, types: dict[str, str]) -> dict:
    """A corrected value with what the file calls the column that names the row, unless other steps make that name."""
    name = step["id"]
    for other in reversed(before):
        if other["op"] == "python" or name in core.changes(other) or name == other.get("name"):
            return step
        name = next(iter(core.back_through(other, {name})))
    return {**step, "in_file": name, "kind": types[name]} if name in types else step


# ---- training


def train(
    store: Store,
    model: str | None = None,
    *,
    params: dict | None = None,
    grid: dict[str, list] | None = None,
    prep: dict | str | None = None,
    features: list[str] | None = None,
    metric: str | None = None,
    log_target: bool = False,
    target_scale: dict | str | None = None,
    threshold: float | str | None = None,
    handle: float | str | None = None,
    calibrate: str = "auto",
    learn_weight: bool | None = None,
    smote: dict | bool | None = None,
    directions: dict[str, str] | None = None,
    meanings: dict[str, str] | str | None = None,
    seeds: int = 1,
    range: float | str | dict | None = None,
    seed: int = 42,
    threads: int | None = None,
    split_id: str | None = None,
    label: str = "",
    stop_weak: bool | None = None,
    search: dict | bool | None = None,
    at: float | None = None,
    within: str | list[str] | None = None,
    top: int | None = None,
    beside: list[str | int] | None = None,
    advice_from: str | int | None = None,
    from_trial: Any = None,
    continue_from: str | int | None = None,
    link: further.Picked | further.Earlier | None = None,
    settings_from: dict | None = None,
    progress: Progress = silent,
) -> dict:
    """Cross-validate one setting, every combination in `grid`, or the trials of a `search`, then refit the best on
    all development rows.

    `search` finds good settings by itself. It is true or a dictionary: `trials` and `minutes` limit it, `space`
    says which settings to try and where, as in `{"num_leaves": {"from": 8, "to": 128}, "prep.groups": [0, 4]}`.
    The model "auto" searches over several kinds of models, `models` names them, and `stack` also tries the best ones
    together. Settings in `params` stay as they are.

    With `stop_weak`, only the best third of a grid goes on after the first fold. In a search, a trial stops when its
    first fold is worse than the worst fold of the best trial so far. Left out, that is on in a search over
    10,000 rows or more.

    `metric` is one of `scores.METRICS` or a score of the user's own, see `scores.add_metric`. `threshold` is a
    number, or "best" for the one with the best score on out-of-fold predictions ("best_f1": always the best
    F1). With three or more classes it can be "cheapest": the class whose mistakes should cost least, by a score with costs. `prep` holds preparation
    settings (see `portable.DEFAULT_PREP`), or "auto" to let the training rows decide. The grid can try them
    too, as in `{"C": [0.1, 1], "prep.groups": [0, 4]}`.

    `calibrate` corrects the chances of a model, so that 30% happens in 30 of 100 cases: "yes", "no", or "auto" for
    two outcomes that were weighted while the model learned (`class_weight`), and for trees and networks when the
    rows of one outcome weigh more than those of another.

    `smote` adds made-up rows of a rare outcome while the model learns (SMOTE): true, or settings such as
    `{"neighbours": 5, "share": 1.0}`. Scores and tests use real rows only.

    `directions` says which columns may push the answer only one way while all others stay the same, such as
    `{"price": "down"}`. For boosted trees and the random forest.

    Columns whose meaning was said (see `codes`) are read by it: labels each for itself, steps in their order.
    `meanings` changes that for this run: "off", or by column "labels", "steps", "place" (1, 2, 3 as one number) or
    "number".

    `seeds` trains LightGBM, XGBoost or CatBoost so many times, with the seeds that follow `seed`, and averages the answers. It
    takes as many times as long. A search or a grid tries its trials with one seed and averages only the best one.

    `range` says how many of the real values should lie in the range around a predicted number: 0.8 when left out,
    0.5 to 0.99, or "off". `{"share": 0.9, "width": "same"}` gives every row the same width; otherwise rows that are hard
    to predict get a wider one. It comes from the errors on validation rows. For outcomes it is off when left out;
    0.9 gives each row its likely classes, which hold the real one for 9 in 10 rows of each class.

    `target_scale` learns a target of numbers on another scale: "log", "both_sides" of 0 or "share", or
    `{"scale": "log", "answer": "average"}`. The answer is the average (usual for RMSE and R²) or the middle. All scores
    stay in the units of the target. A grid tries scales as `{"target.scale": ["none", "log"]}`. The older `log_target`
    takes the logarithm of 1 + the value and answers with the middle.

    When the split has a column with weights, scores count each row by its weight. `learn_weight` false makes the model
    learn as if all rows counted the same; the scores stay weighted, so both can be compared. Left out, models learn
    with the weights, except from a list that was checked: there one random row can stand for a thousand.

    The next two are for survival projects. `at` is the time that chances are about: 365 for "has it happened within
    365 days?". Left out, it is the time by which half of the events had happened. `within` names a column, or several: the
    concordance is then also worked out within each of its groups and averaged, and that is the score to choose by
    unless `metric` says otherwise.

    For a target of numbers or with two outcomes, `within` names the column, or several, with the lists whose rows are to
    be put in order, such as the race of each horse or the search of each product. The run then also gets scores within
    each list, chooses by `ndcg` unless `metric` says otherwise, and predictions tell the place of each row in its list.
    `top` is how many places at the top these scores look at, 5 when left out. `target_scale` "lists" learns only the
    differences within each list, which helps where whole lists are high or low for reasons that no column tells.

    `beside` names what this run is to be compared with on the same rows: "tree" for a boosted tree with its usual
    settings, the number of a run, or for drawn networks another one, such as "churn@1". What is missing is trained
    first. `beside.show` tells how they compare.

    `advice_from` is the run whose `training_advice` this run follows. Its sentence is then kept as `because`, if the
    settings of the best trial do what it said.
    `from_trial` trains one trial of an earlier run as a model of its own, such as (12, 7) or "12:7". `continue_from`
    goes on with the search of a run, or with one that was cut off. Both keep everything else as it was. For a search,
    `search` may say how many more `trials` and `minutes`, and other values to try as `space`. `link` is set by these two, and
    `settings_from` where a run is trained again whose settings came out of a search.
    """
    request = further.settings(train, dict(locals()))
    if from_trial is not None or continue_from is not None:
        options = further.options_of(store, train, request, from_trial, continue_from, label)
        return train(store, **options, progress=progress)
    if model is None:
        raise PipelineError("Name a model, or auto.", "usage")
    from . import beside as others
    from . import (  # they read runs, so they import this module
        insight,
        origin,  # as in `make_split`
        reuse,
    )

    started, clock = now(), time.perf_counter()
    advised = networks.advice_of(get_run(store, advice_from)) if advice_from is not None else None
    if handle is not None:
        if threshold not in (None, "handle"):
            raise PipelineError("Give either a threshold or the rows you can handle, not both.")
        handle, threshold = rare.share_of(handle), "handle"
    elif threshold == "handle":
        raise PipelineError("Say how many rows you can handle, such as handle=20/1000.")
    unsaid = threshold is None  # 50%, or where the weights of the outcomes put it
    threshold = 0.5 if unsaid else threshold
    split = get_split(store, split_id)
    if learn_weight is None:
        learn_weight = not tables.was_checked(store, split["table"])
        request["learn_weight"] = learn_weight  # a search that goes on keeps it
    if split["stale"] and link:
        raise PipelineError(
            "The table changed after these trials, so they cannot be trained again. Split the table again and start a new "
            "search.",
            "stale_split",
        )
    if split["stale"]:
        raise PipelineError(
            "The table changed after this split was made (data, types or steps). Create a new split.",
            "stale_split",
        )
    task = store.manifest()["task"]
    if range is not None and core.check_range(range) and task not in ("regression", "classification"):
        raise PipelineError(
            "A forecast has its own range already."
            if task == "forecasting"
            else "Only a predicted number has a range, and a predicted class its likely classes. Leave it out.",
            "usage",
        )
    around = core.check_range(0.8 if range is None else range) if task == "regression" else None
    if task == "classification" and (likely := core.check_range(range)):
        around = {"share": likely["share"]}
    if around and (per := split.get("counted")):
        if range is not None:
            raise PipelineError(
                f"There is no range yet around {per['count']} counted over {per['over']}: a row that covers little "
                "varies much more than one that covers a lot. Leave the range out.",
                "usage",
            )
        around = None
    if link:  # what came from saved values to try is said as it was, even when they are gone by now
        search, saved = dict(search) if isinstance(search, dict) else search, None
        if (
            isinstance(search, dict)
            and (saved := search.pop("saved", None))
            and getattr(link, "changed", False)
        ):
            saved = {**saved, "changed": True}
        params, searched = dict(params or {}), saved and {"mark": saved}
    else:
        params, search, searched = reuse.split_search(model, task, params, search)
    request["params"] = params
    apart, listed = core.as_names(within), "concordance_within" if task == "survival" else "ndcg"
    metric = metric or (listed if apart else DEFAULT_METRIC[task])
    if task != "survival" and at is not None:
        raise PipelineError("The setting `at` is for survival projects.", "usage")
    within = apart if len(apart) > 1 else (apart or [None])[0]
    if metric == "concordance_within" and not within:
        raise PipelineError(
            "concordance_within compares rows of the same group. Name the column with the groups: `within`.",
            "usage",
        )
    multiclass = core.is_multiclass(split)
    notes_on_lists, top = _check_lists(store, split, task, apart, top, metric)
    if isinstance(seed, bool) or not isinstance(seed, int) or not 0 <= seed < 2**32:
        raise PipelineError("seed must be a whole number from 0 to 4,294,967,295.")
    plan, graphs, usual = None, {}, None
    if model == "custom_network" and task in (*core.MODELS[model]["tasks"], "forecasting"):
        if why := portable_network.installed():
            raise PipelineError(why, "missing_package")
        search = {} if search is True else search
        space = search.get("space") if isinstance(search, dict) else None
        params, tried, graphs = networks.chosen(store, params or {}, grid or space, link and link.drawings)
        request["params"] = params
        if not link:
            reuse.check_drawing(searched, graphs)
        grid = tried if grid else grid
        request["grid"] = grid
        if isinstance(search, dict) and not grid:
            search = {**search, **({"space": tried} if space else {})}
            request["search"] = search
            if len(graphs) == 1:
                [graph] = graphs.values()
                seen = networks.look(
                    store, features, prep, log_target, split["id"], target_scale, graph, meanings
                )
                aim = params.get("optimizer", "adamw")
                usual = networks.ranges(graph, seen["inputs"], seen["outputs"], aim, seen.get("ahead", False))
    if search not in (None, False) or model == "auto":
        if grid:
            raise PipelineError(
                "Use a grid or a search, not both. A search takes lists of values too.", "usage"
            )
        plan = tuning.plan(
            model, task, params, search, split["rows"]["dev"], usual, table_of(store, split, features)
        )
        if isinstance(search, dict) and (first := search.get("start_from")) is not None:
            known = (
                forecasting.pf.check_forecaster
                if task == "forecasting"
                else lambda m, p: core.check_model(m, task, p)
            )
            usually = {m: known(m, plan.fixed_of(m)) for m in plan.models}
            if graphs:
                usually[model] |= networks.drawn_settings(graphs, plan.space[model])
            plan.starts = tuning.starts_of(
                first if isinstance(first, dict) else get_model_run(store, first), plan, usually
            )
            search = request["search"] = {**search, "start_from": plan.starts}
        params, plan.saved = plan.fixed, searched and searched["mark"]
        if searched:  # the values themselves, with the stamp that says where they came from
            request["search"] = {**search, "saved": searched["mark"]}
    kinds = plan.models if plan else [model]
    wanted_beside = others.check(beside, model)
    if wanted_beside and split["settings"]["strategy"] == "horizon":
        raise PipelineError("Forecasts are compared in the list of runs. Leave `beside` out.", "usage")
    grid, prep_grid = split_grid(grid)
    trials_params = _combinations({**(params or {})}, grid)
    if model == "stack" and "models" in (grid or {}):
        trials_params = _own_settings(trials_params)
    parts = {core.kind_of(m) for one in trials_params for m in core.as_names(one.get("models"))}
    if why := next(filter(None, map(core.missing_part, sorted({*kinds, *parts}))), None):
        raise PipelineError(why, "missing_package")
    cores, asked_threads = threads or folds.usable_cores(), threads

    def threads_for(name: str) -> int:
        # Small tables gain nothing from more threads, and idle threads fight with other programs.
        # A random forest uses each thread for its own trees, so it gains on small tables too.
        small = split["rows"]["dev"] < SMALL_TABLE and name != "random_forest"
        return asked_threads or (1 if small else folds.fitting_threads(name))

    threads = threads_for(kinds[0])
    smote = _check_smote(smote, task, model, trials_params, plan)
    forecast = split["settings"]["strategy"] == "horizon"
    fits = next((name for name in kinds if name in core.AVERAGED), kinds[0])
    seeds = core.check_seeds(seeds, fits, "forecasting" if forecast else task)
    if split["settings"]["strategy"] == "horizon":
        if target_scale or TRIED in prep_grid:
            raise PipelineError("Forecasts know one other scale, the logarithm: use log_target.", "usage")
        if features or prep or prep_grid or threshold != 0.5:
            raise PipelineError(
                "Forecasts learn from past values and the calendar. Inputs, preparation and a threshold do not apply."
            )
        if stop_weak:
            raise PipelineError(
                "Forecasts test every setting on every window. Stopping early does not apply."
            )
        options = {"metric": metric, "log_target": log_target, "seed": seed, "threads": threads}
        options |= {"plan": plan, "label": label, "graphs": graphs, "advised": advised}
        options |= {
            "link": link,
            "settings_from": settings_from,
            "asked": {**request, "metric": metric, "split_id": split["id"]},
        }
        options["progress"] = _Rounds(progress)
        for one in _with_ends(plan, trials_params) if graphs else ():
            networks.check_trial({k: v for k, v in one.items() if k != "lags"}, graphs, "regression")
        return forecasting.train(store, split, kinds[0], trials=trials_params, **options)
    for name in kinds:
        for one in trials_params:
            core.check_model(name, task, one)
    for one in _with_ends(plan, trials_params) if graphs else ():
        networks.check_trial(one, graphs, task)
        if split.get("counted") and networks.loss_of(one, graphs, task) == "range":
            raise PipelineError(networks.no_range(split["counted"]), "usage")
    if log_target and task != "regression":
        raise PipelineError("A log target only makes sense for regression.")
    for one in (list(plan.own.values()) or [plan.fixed] if plan else trials_params) if log_target else ():
        goal = networks.loss_of(one, graphs, task) if graphs else one.get("objective")
        if model == "glm" or goal in ("percentage", *core.LOG_OBJECTIVES):
            raise PipelineError(
                f"{goal or model} already works with ratios. Use it without the log target, or another objective."
            )
    scales = _target_scales(target_scale, task, model, metric, log_target, prep_grid, plan)
    if any(one["scale"] == "lists" for one in scales):
        if not apart:
            raise PipelineError(
                "To learn the differences within each list, name the column with the lists: `within`.",
                "usage",
            )
        if model == "glm" or any(p.get("objective") in core.LOG_OBJECTIVES for p in trials_params):
            raise PipelineError(
                "Differences within a list go below 0, which goals for counts and amounts cannot learn. Choose another "
                "goal, or learn the target as it is."
            )
        if around and range is not None:
            raise PipelineError(
                "Answers that only tell the order within a list have no range around them. Leave the range out.",
                "usage",
            )
        around = None
    said_answer = isinstance(target_scale, dict) and bool(target_scale.get("answer"))
    if threshold not in RULES and not (isinstance(threshold, int | float) and 0 < threshold < 1):
        raise PipelineError('threshold must be between 0 and 1, "best", "best_f1", "handle" or "cheapest".')
    if threshold == "cheapest" and calibrate == "auto" and model != "stack" and not (plan and plan.stack):
        calibrate = "yes"  # what a mistake is expected to cost needs chances that are right
    if calibrate not in core.CALIBRATE:
        raise PipelineError(f"calibrate must be one of: {', '.join(core.CALIBRATE)}.")
    if calibrate == "yes" and (task != "classification" or model == "stack" or (plan and plan.stack)):
        raise PipelineError(
            "The chances of a stack are not corrected yet. Leave calibrate out, or train one of its models alone."
            if task == "classification"
            else "Only chances can be corrected (calibrate), so the target needs two or more outcomes."
        )
    if task == "survival" and threshold != 0.5:
        raise PipelineError(
            "The answer is a risk and a curve over time, not yes or no. Leave the threshold out."
        )
    if multiclass and threshold not in (0.5, "cheapest"):
        raise PipelineError(
            "A threshold only works with two classes. With more, the most likely class is the answer, or the cheapest one "
            "(threshold cheapest)."
        )
    if threshold == "cheapest" and not multiclass:
        raise PipelineError(
            "The cheapest answer is for three or more classes. With two, use the threshold best and a score with costs."
        )
    if core.no_chances(split) and kinds == [core.STEP_TREES] and not (plan and plan.stack):
        # This model learns every outcome, so its chances are right although something else ends many rows.
        split = {**split, "event": {k: v for k, v in split["event"].items() if k != "risk_only"}}
    mine, left_out = scores.for_training(store, metric, task, split["classes"])
    scores.check_metric(metric, task, split["classes"], mine)
    if core.no_chances(split) and (metric in scores.OF_CHANCES or at is not None):
        raise PipelineError(
            "Something else ends many rows before it can happen, so this model says who comes first but gives no "
            "chances. Trees that let effects change (step_trees) give them. "
            + ("Leave `at` out." if at is not None else f"Use concordance in place of {metric}."),
            "usage",
        )
    chosen, notes = feature_choice(store, split, features, prep)
    notes += notes_on_lists
    how = split["settings"]  # the uses of the columns can have changed since the test rows were set aside
    uses = {"target": split["target"], "event": (split.get("event") or {}).get("column")}
    uses |= {r: how.get(r) for r in ("time", "group")}
    past_answers.check_split(store, split["table"], uses, how["strategy"], chosen)
    meant, said = ({}, [])
    if model != "baseline":
        rows = store_files.scan(tables.split_file(store, split["id"], "dev"))
        meant, said = codes.for_models(store, split["table"], rows, chosen, meanings)
    notes += said
    directions = core.check_directions(directions, chosen, model, task, len(split["classes"] or []))
    today = tables.types_after(split["steps"], split["types"])
    today |= {c: "category" if how["meaning"] == "labels" else "integer" for c, how in meant.items()}
    if directions and (named := [c for c in directions if today.get(c) in core.WORD_TYPES]):
        raise PipelineError(
            f"{named[0]} holds labels, so there is no higher or lower. Leave its direction out."
        )
    unticked = []
    if features:
        with contextlib.suppress(PipelineError):  # a table can have only columns that must be chosen by hand
            unticked = [c for c in feature_choice(store, split)[0] if c not in chosen]
    notes += left_out + measures.warning(store, split["table"], [*chosen, split["target"]])
    if per := split.get("counted"):
        notes.append(
            f"It predicts {per['count']} for one of {per['over']}. For a whole row, multiply the answer with {per['over']}."
        )
    kept_mark = None
    if (
        WHOLE not in prep_grid
        and prep is None
        and model != "baseline"
        and (prep := saved_prep(store, split["table"], chosen))
    ):
        kept_mark = store.table_entry(split["table"]).get("prep_from")
        came = f", which came from {reuse.mark_words(kept_mark)}" if kept_mark else ""
        notes.append(f"Used the preparation saved for '{split['table']}'{came}.")
    bases, said = _whole_preps(
        prep_grid, prep, chosen, split["table"], columns_there(store, split), bool(link)
    )
    notes += said
    bases = [(codes.add_to(settings, meant), mark, words) for settings, mark, words in bases]
    request["meanings"] = "off"  # they are in the preparation now
    prep, marks = bases[0][0], [(mark or kept_mark, words) for _, mark, words in bases]
    parts_tried = {k: v for k, v in prep_grid.items() if k != WHOLE}
    if set(prep_grid) - {TRIED} and model == "baseline":
        raise PipelineError("The average uses no columns, so there is no preparation to try.")
    preps = [
        (core.check_prep({k: v for k, v in one.items() if k != TRIED}, chosen), one.get(TRIED))
        for base, _, _ in bases
        for one in _combinations(base, parts_tried)
    ]
    marks = [m for m in marks for _ in preps[:: len(marks)]]  # one for each of them
    for name in (n for n in plan.prep if n != TRIED) if plan else ():
        for value in plan.space[kinds[0]][f"prep.{name}"]:
            core.check_prep({**prep, name: value}, chosen)
    if len(preps) * len(trials_params) > MAX_TRIALS:
        raise PipelineError(
            f"The grid has {len(preps) * len(trials_params)} combinations; the limit is {MAX_TRIALS}."
        )
    total = len(preps) * len(trials_params)
    if WHOLE in prep_grid:
        whole = ["auto" if w == "auto" else {**s, "saved": m} if m else s for s, m, w in bases]
        request["grid"] = {**(request["grid"] or {}), WHOLE: whole}
    elif marks[0][0]:
        request["prep"] = {**prep, "saved": marks[0][0]}
    else:
        request["prep"] = prep
    request |= {"features": chosen, "metric": metric, "split_id": split["id"]}
    if isinstance(link, further.Earlier):
        link.check(split, mine)
    linked = []
    if wanted_beside:
        same = {"prep": preps[0][0], "features": chosen, "metric": metric, "log_target": log_target}
        same |= {
            "threshold": None if unsaid else threshold,
            "seed": seed,
            "threads": asked_threads,
            "at": at,
            "within": within,
        }
        same |= {"calibrate": calibrate, "handle": handle, "learn_weight": learn_weight, "smote": smote}
        same |= {"directions": directions, "seeds": seeds, "target_scale": scales[0] if scales else None}
        same["meanings"] = "off"
        if handle is not None:
            same["threshold"] = None
        linked = others.train(store, model, wanted_beside, split, trials_params[0], same, progress)
        started, clock = now(), time.perf_counter()  # their time is not that of this run
    only, chosen, said = with_groups(store, split, [p for p, _ in preps], chosen)
    preps, prep = [(p, scale) for p, (_, scale) in zip(only, preps, strict=True)], only[0]
    notes += said
    roles = {r: c for c, r in store.table_entry(split["table"])["roles"].items()}
    target, id_column = split["target"], roles.get("id")
    event = split.get("event")
    inputs, steps = scoring_plan(
        split["steps"],
        {*chosen, *filter(None, [id_column]), *([] if event else apart)},
        split["types"],
        target,
        *([event["column"]] if event else []),
        weight=split.get("once") or split.get("weight"),  # what a file can have of it
    )
    spec = {
        "task": task,
        "target": target,
        "target_type": _target_type(split),
        "classes": split["classes"],
        "labels": split["labels"],
        **({"outcomes": split["outcomes"]} if split.get("outcomes") else {}),
        "id": id_column,
        **({"within": within, "top": top} if within and not event else {}),
        "features": chosen,
        "inputs": inputs,
        "steps": steps,
        "prep": prep,
        **({"prep_from": marks[0][0]} if marks[0][0] else {}),
        "model": kinds[0],
        **({"networks": graphs} if graphs else {}),
        "log_target": log_target,
        **({"calibrate": calibrate} if task == "classification" else {}),
        "threshold": None
        if multiclass or event
        else threshold
        if isinstance(threshold, int | float)
        else 0.5,
        **({"handle": handle} if handle is not None else {}),
        **({"range": around} if around else {}),
        **({"weight": split["weight"]} if split.get("weight") else {}),
        **({"once": split["once"]} if split.get("once") else {}),
        **({"counted": split["counted"]} if split.get("counted") else {}),
        **({"learn_weight": False} if split.get("weight") and not learn_weight else {}),
        **({"smote": smote} if smote else {}),
        **({"directions": directions} if directions else {}),
        **({"seeds": seeds} if seeds > 1 and not plan and total == 1 else {}),
        "metric": metric,
        "metrics": mine,
        "split": split["settings"],
        "seed": seed,
        "threads": threads,
        **table_rules.for_model(store, split["table"], split["steps"], inputs, steps),
        **table_rules.learned_signs(store, split["table"], inputs, steps),
    }
    rows = tables.split_file(store, split["id"], "dev")
    if event:
        spec |= {"event": event, "within": within}
        spec["times"], spec["longest"], thin = _moments(rows, spec, at)
        thin += filter(None, [split.get("watched", {}).get("older")])
        notes = [*notes, *thin]
    rule = threshold if threshold in RULES else None
    if rule == "cheapest":
        if (mine.get(metric) or {}).get("kind") != "costs":
            raise PipelineError(
                "The cheapest answer needs to know what mistakes cost. Make a score with costs and choose the model by it.",
                "usage",
            )
        spec["threshold"] = {"prices": core.cost_matrix(mine[metric]["costs"], spec["classes"]).tolist()}
        notes = [
            *notes,
            f"The answer is the class whose mistakes should cost least by {metric}, not always the most likely.",
        ]
    if rule == "best" and not core.uses_threshold(metric, spec):
        raise PipelineError(
            f"{metric} looks at the chances themselves, so no threshold is best for it. Use a number, best_f1, or a "
            "score such as f1, mcc or what mistakes cost."
        )
    own = scores.scorers(store, spec)
    pick = chooser(rule, metric, spec, own)
    code = own_code.approved(store.path / "steps.py") if split["code_sha256"] else None
    score_code = scores.code_bytes(store, spec)
    progress("Loading rows", None)
    # Models that split their training rows again also need the column that puts rows in order of time.
    resplit = event or (plan and plan.stack) or any(core.checks_itself(name) for name in kinds)
    resplit = resplit or scales or task == "classification"  # correcting chances splits them again too
    moment = [split["settings"]["time"]] if "time" in split["settings"] and resplit else []
    wanted = dict.fromkeys([ROW, FOLD, *core.answer_columns(spec), *_weight_column(spec)])
    wanted |= dict.fromkeys([*_group_column(split), *moment, *chosen])
    df = store_files.read(rows, list(wanted))
    for one, _ in preps:
        core.check_pieces(df, chosen, one)
    if task == "regression":
        scores.check_target(metric, df[target].to_numpy())
        for one in scales:
            if why := core.misfits(df[target].cast(pl.Float64).to_numpy(), one["scale"]):
                raise PipelineError(why)
    k, keep = split["settings"]["folds"], None
    if plan or total > 1:
        about = further.head(request, plan, split, mine, label, graphs, link)
        keep = kept.Kept(store, getattr(progress, "trials", None), metric, score_words(metric, spec), about)
        if honest.fits(spec, split["settings"]["strategy"]):
            keep.answers = honest.Answers(kept.answers_of(keep.path))
    if graphs:
        progress = _Rounds(progress)

    with PeakMemory() as memory, portable_network.watched_by(progress.round if graphs else None):
        # The preparation of a fold does not depend on the settings of the model, so trials with the same one share
        # it. They stand next to each other.
        trials, learned = [], defaultdict(dict)
        specs = [
            _trial_spec(
                {
                    **{k: v for k, v in spec.items() if k != "prep_from"},
                    "prep": p,
                    **({"prep_from": mark[0]} if mark[0] else {}),
                    **({"prep_tried": mark[1]} if WHOLE in prep_grid else {}),
                    "params": core.check_model(model, task, one),
                },
                next((s for s in scales if s["scale"] == scale), scales[0] if scales else None),
                said_answer,
            )
            for (p, scale), mark in (() if plan else zip(preps, marks, strict=True))
            for one in trials_params
        ]
        took: list[float] = []
        judge = _Judge(df, spec, learned, own, pick, took)
        judge.keep, judge.unsaid = keep, unsaid
        if plan:
            wants = stop_weak if stop_weak is not None else df.height >= SMALL_TABLE
            hunt = _Hunt(
                judge, plan, spec, threads_for, k, wants, stop_weak, seed, scales, said_answer, seeds, link
            )
            trials = hunt.run(rows, specs, cores, progress)
            notes += hunt.notes
        else:
            race = _Race(judge, specs, k) if stop_weak and total > 1 else None
            if race and race.pointless:
                notes.append(race.pointless)
                race = None
            going = race.going if race else [t for t, _ in enumerate(specs)]
            results = folds.run_folds(
                rows, df, specs, k, cores, learned, took, race and race.feed, race and race.ahead
            )
            enough, by_hand = _enough(progress), 0
            with contextlib.closing(results):  # ends the workers, also when a fold fails
                if race:
                    race.start(results, progress)
                    notes.append(
                        f"Stopped {total - len(going)} of {total} trials after their first fold, because others did better there."
                    )
                for place, number in enumerate(going):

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
                    entry = judge.score(
                        number, specs[number], race.folds(number, results) if race else results, on_fold
                    )
                    if race:
                        entry["seconds"] = round(entry["seconds"] + took[number], 3)
                    trials.append({**entry, "prep": {name: entry["prep"][name] for name in prep_grid}})
                    if enough() and place + 1 < len(going):
                        by_hand = place + 1
                        break
            if race:
                trials = race.with_stopped(trials, prep_grid, took)
            if by_hand:
                notes.append(f"Ended by hand after {by_hand} of {len(going)} trials.")
        if seeds > 1 and "seeds" not in spec:
            if judge.best["spec"]["model"] in core.AVERAGED:
                judge.average(seeds, rows, k, cores, progress)
                notes.append(
                    f"The trials learned with one seed each. The best one is an average of {seeds} models."
                )
            else:
                name = core.MODELS[judge.best["spec"]["model"]]["label"]
                notes.append(
                    f"The best model is not a boosted tree ({name}), so nothing was averaged over seeds."
                )
        best = judge.best
        model, total = best["spec"]["model"], len(trials)
        spec, used = best["spec"], best["used"]
        if spec.get("prep_from") and spec["prep"] not in [settings for settings, _, _ in bases]:
            spec = best["spec"] = {**spec, "prep_from": {**spec["prep_from"], "changed": True}}
        if graphs:  # the run keeps the one drawing it learned with
            ref = spec["params"]["network"]
            spec = best["spec"] = {**spec, "networks": {ref: graphs[ref]}}
        two = task == "classification" and not multiclass
        much = judge.weight if judge.weight is None else judge.weight[used]
        held = best["actual"][used], best["oof"][used]
        suggestion = _best_f1(*held, much) if two else None
        if unsaid and spec["threshold"] is not None and core.undoes_weights(spec):
            rule = "weights"
            notes.append(
                f"The answer is yes from a chance of {spec['threshold']:.1%}: there "
                + (
                    "both outcomes were seen equally often"
                    if smote
                    else "the weights of the outcomes balance"
                )
                + ". Choose another limit with the threshold."
            )
        elif rule and rule != "cheapest":
            notes.append(
                "The threshold was chosen on the validation rows, so scores of yes and no are slightly optimistic: "
                "accuracy, F1, precision, recall and costs."
            )
        if rule == "handle":
            at = rare.counts(*held, spec["threshold"], much)
            notes.append(f"{rare.words(at, rare.yes_label(spec))} Counted on validation rows; new rows vary.")
        if two and (few := int(best["actual"][used].sum())) < rare.SWINGS:
            notes.append(
                f"Only {few} validation rows have {rare.yes_label(spec)}, so the scores swing by chance."
            )
        progress("Explaining on validation rows", None)
        rest = hunt.rest(time.perf_counter() - clock) if plan else None
        asked = {"threshold": spec["threshold"], "own": own, "seconds": rest}
        explanation = explain(df, best["last"], best["actual"], metric, **asked)
        progress("Refitting on all development rows", None)
        fitted = core.fit_pipeline(df, spec)
        if spec.get("range"):
            found_range, why = core.learn_range(df, spec, best["gaps"])
            if found_range:
                fitted["around"] = found_range
                fitted["format"] = core.format_of(fitted)
            else:
                notes.append(why)
        if unread := _not_read(split, spec, fitted):
            spec["unread"] = unread  # the fitted model holds the same settings
        parts = core.members_of(fitted)
        preparation = (
            None
            if model == "baseline" or parts
            else features_used(df, fitted, list(learned[folds.prep_key(spec)].values()))
        )
    if plan and (said := tuning.over_time(plan, time.perf_counter() - clock)):
        notes.append(said)
    if graphs and (read := networks.ranges_read(df, fitted)):
        fitted["model"]["ranges"] = read
    if spec["steps"]:
        progress("Checking that raw rows can be scored", None)
        _check_scoring(store, split, df, fitted, code)

    plain = None
    if spec.get("weight"):
        plain = core.summarize(_rescore(df, {**spec, "weight": None}, best["actual"], best["oof"], own))
        notes += _weight_notes(spec, plain, core.summarize(best["scores"]), judge.weight)
    if task == "regression" and (said := target_advice(df[target].cast(pl.Float64).to_numpy(), spec, scales)):
        notes.append(said)
    if said := target_words(spec, fitted["model"].get("target")):
        notes.append(said)
    notes += _about_copies(spec, fitted)
    notes += _about_pieces(fitted) + _about_many_labels(fitted)
    made_up = _made_up(df, spec) if smote and model != "baseline" else None
    if made_up:
        notes.append(_made_up_words(made_up))
    alone = {**spec, "threshold": 0.5} if rule == "weights" else spec
    baseline = core.summarize(_baseline_scores(df, alone, pick, own))
    summary = core.summarize(best["scores"])
    luck = None
    if total > 1:
        luck = _luck(df, split, best, trials, keep, own, hunt.search if plan else None, summary)
        up = "higher" if core.higher_is_better(metric, spec) else "lower"
        notes.append(honest.said_of_best(luck, total, summary[metric]["mean"], score_words(metric, spec), up))
        if plan and hunt.instead:  # not the best one
            notes[-1] = notes[-1].replace("Best of", "Chosen from", 1)
    if settings_from:
        notes = [further.chosen_words(settings_from), *notes]
    if isinstance(link, further.Picked):
        notes = link.note(metric, best["scores"]) + notes
    notes += _about_corrected(split, spec) + fitted["model"]["notes"] + scores.advice(metric, spec)
    each = int(df.height * (1 - 1 / len(best["scores"])))  # the rows that a model of one fold learns from
    if model != "baseline" and (said := never_answered(spec, best["actual"][used], best["oof"][used], each)):
        notes.append(said)
    if model != "baseline" and not _beats(summary, baseline, metric, spec):
        notes.append(_no_better(metric, spec, summary, fitted["model"].get("trees")))

    tuned = (
        against(
            hunt.search, best["number"], hunt.tests, spec, split["settings"]["strategy"], luck, hunt.instead
        )
        if plan
        else None
    )
    if plan and (said := edge_note(tuned, best["number"], trials, model)):
        notes.append(said)

    held_range = None
    if best["ends"] is not None:
        much = None if judge.weight is None else judge.weight[used]
        wanted = fitted["model"]["loss"]["share"]
        held_range = {
            "share": wanted,
            **core.held_in(best["actual"][used], best["ends"][used], best["oof"][used], much),
        }
        fitted["around"]["inside"] = held_range["held"]
        if abs(held_range["held"] - wanted) > 0.05:
            notes.append(
                f"The range should hold {wanted:.0%} of the rows, and held {held_range['held']:.0%} of the validation rows. "
                f"Count on the second number, or ask for a {'larger' if held_range['held'] < wanted else 'smaller'} share."
            )

    naming = codes.kept_for(store, split["table"], [*spec["inputs"], *core.answer_columns(spec)])
    away = (
        not_in_data.missing_outcomes(naming.get("codes", {}).get(target), df[target])
        if split["classes"]
        else []
    )
    if away:
        notes.append(not_in_data.outcome_note(target, len(away), len(split["classes"])))

    with store.new_folder("runs") as work:
        engine = Path(core.__file__).read_bytes()
        (work / "portable.py").write_bytes(engine)
        if core.needs_torch(fitted["spec"]):
            shutil.copyfile(portable_network.__file__, work / "portable_network.py")
        if code is not None:
            (work / "steps.py").write_bytes(code)
        if score_code is not None:
            (work / "metrics.py").write_bytes(score_code)
        write_json(work / "model.json", fitted)
        write_json(work / insight.CENTER, insight.background(store, split["id"], fitted))
        store_files.write(
            store, _oof_table(df, spec, best["actual"], best["oof"], used, best["ends"]), work / "oof"
        )
        if keep and keep.answers:
            keep.answers.move(work / kept.ANSWERS)
        behind = originals.remember(store, split["snapshot"], fitted["spec"], work)
        write_json(
            work / "run.json",
            {
                **behind,
                "created": started,
                "label": label or _usual_label(model, spec),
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
                **naming,
                **not_in_data.of_run(best["spec"], fitted, naming.get("codes", {}), away),
                "summary": summary,
                **({"weights": _about_weights(spec, judge.weight, df.height, plain)} if plain else {}),
                **({"made_up": made_up} if made_up else {}),
                **({"scaled_target": fitted["model"]["target"]} if "target" in fitted["model"] else {}),
                "folds": best["scores"],
                "baseline": baseline,
                **({"simple_guess": guesses} if (guesses := _guesses(spec, baseline)) else {}),
                "trials": trials,
                "best_trial": best["number"],
                "asked": request,
                **({"honest": luck} if luck else {}),
                **({"path": hunt.path} if plan else {}),
                **({"drawings": graphs} if graphs else {}),
                **further.linked(link, len(trials)),
                **({"settings_from": settings_from} if settings_from else {}),
                "beside": linked,
                "tuning": tuned,
                "suggested_threshold": suggestion,
                "threshold_rule": rule,
                "held_range": held_range,
                **({"at": at} if event else {}),  # None: nobody chose the time that chances are about
                "handled": rare.counts(*held, spec["threshold"], much) if two else None,
                "explanation": explanation,
                "members": best["members"].report(best["actual"], used, pick, parts, own),
                "learning": fitted["model"].get("learning"),
                "trees": fitted["model"].get("trees") if model in core.BOOSTED else None,
                **({"range": _about_range(fitted["around"], held[1], spec)} if "around" in fitted else {}),
                **({"averaged": _averaged(fitted["model"])} if "seeds" in fitted["model"] else {}),
                "training_advice": networks.training_advice(best["spec"], fitted["model"])
                if graphs
                else None,
                **networks.because(advised, best["spec"]["params"]),
                "network": network_of(fitted) if graphs else None,
                "preparation": preparation,
                "suspects": []
                if model == "baseline"
                else origin.with_chosen(
                    store,
                    split["table"],
                    chosen,
                    suspects(
                        df,
                        [target, *([event["column"]] if event else [])],
                        chosen,
                        next(iter(_group_column(split)), None),
                    ),
                ),
                "left_out": unticked,
                "curves": _curves(*held, spec, own, much),
                "rows": df.height,
                "test_exposed": bool(split["evaluations"]),
                **({"learned_from": learned} if (learned := locked.learned(store, split)) else {}),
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
    if keep:
        keep.done()
    further.finished(link)
    return trained(store, "model trained")


def _luck(
    df: pl.DataFrame,
    split: dict,
    best: dict,
    trials: list[dict],
    keep: kept.Kept | None,
    own: dict,
    search: tuning.Search | None,
    summary: dict,
) -> dict | None:
    """What is left of the best score, and of the gain over the usual settings, without the luck of the choice."""
    done, spec = [t for t in trials if t["mean"] is not None], best["spec"]
    if not (keep and keep.answers) or len(done) < honest.LEAST_TRIALS:
        return None
    numbers = [t["trial"] for t in done]
    if (said := keep.answers.read(numbers)) is None:
        return None
    other = None
    if search and best["number"] in numbers:
        winner, usual, _ = _rival(search, best["number"])
        other = [n for n in numbers if n != best["number"]] if winner == "stack" else usual
        other = other if winner == "stack" or other in said else None
    settings, used = split["settings"], best["used"]
    group = settings["group"] if settings["strategy"] == "group" else None
    weight = core.row_weights(df, spec)
    found = honest.check(
        {t: one[used] for t, one in said.items()},
        {t["trial"]: t.get("threshold", spec["threshold"]) for t in done},
        best["actual"][used],
        spec,
        own,
        honest.units_of(df, group)[used],
        best["number"],
        other if other != best["number"] else None,
        None if weight is None else weight[used],
        df[core.FOLD].to_numpy()[used],
        grouped=group is not None,
    )
    if found and "luck" in found:
        up, mean = core.higher_is_better(spec["metric"], spec), summary[spec["metric"]]["mean"]
        found["expected"] = mean - found["luck"] if up else mean + found["luck"]
    return found


def _rival(search: tuning.Search, best: int, strategy: str = "") -> tuple[str, int, str]:
    """The kind of the best trial, and the number and the name of the trial that it is compared with."""
    winner = next((k.model for k in search.kinds for t in k.trials if t.number == best - 1), "stack")
    if winner == "stack":
        single = search.ranked()[0].best
        known = forecasting.pf.FORECASTERS if strategy == "horizon" else core.MODELS
        return winner, single.number + 1, known[single.model]["label"].partition(" (")[0]
    return (
        winner,
        next(k for k in search.kinds if k.model == winner).trials[0].number + 1,
        "the usual settings",
    )


def _trial_spec(spec: dict, scale: dict | None, said_answer: bool = False) -> dict:
    return core.with_own_range(on_scale(spec, scale, said_answer))


def _about_range(found: dict, said: np.ndarray, spec: dict) -> dict:
    """What a run says about the ranges of its answers, without the small model that finds their width. For classes: how
    many rows have one, two and more likely ones."""
    if spec["task"] == "classification":
        many = core.likely_classes(said, found, spec["threshold"]).sum(axis=1)
        sizes = np.bincount(many, minlength=len(spec["classes"]) + 1)[1:] / len(many)
        return {k: found[k] for k in ("share", "rows", "inside", "least", "few") if k in found} | {
            "sizes": sizes.tolist()
        }
    return {k: found[k] for k in ("share", "width", "rows", "inside") if k in found}


def _averaged(model: dict) -> dict:
    """The seeds of an average, and how many trees each of its models has, when they found that themselves."""
    return {"seeds": model["seeds"], **({"trees": model["each"]} if "each" in model else {})}


def _target_type(split: dict) -> str:
    """What the answers are written as. Whole numbers that got names are not numbers any more."""
    known = core.read_as(tables.types_after(split["steps"], split["types"]).get(split["target"], "category"))
    if known in core.WHOLE_TYPES and split.get("outcomes"):
        numbers = all(re.fullmatch(r"-?\d+", c) for c in split["classes"])
        return known if numbers else "category"
    return known


def _target_scales(
    asked: Any, task: str, model: str, metric: str, log_target: bool, tried: dict, plan: Any
) -> list[dict]:
    """The scales of the target to learn on, or none when it is learned as it always was."""
    names = tried.get(TRIED)
    if plan and TRIED in plan.prep:
        names = plan.space[plan.models[0]][f"prep.{TRIED}"]
    if not asked and not names:
        # A vector machine aims near the middle, so its sums would be too low for a score about averages.
        usual = task == "regression" and model == "svm" and metric in ("rmse", "r2") and not log_target
        return [{"scale": "none", "answer": "average"}] if usual else []
    if task != "regression":
        raise PipelineError(
            "Another scale is for a target of numbers. Outcomes have no amounts, and for the time until something "
            "happens only the order counts."
        )
    if log_target:
        raise PipelineError("Use either log_target or target_scale, not both.")
    if model == "baseline":
        raise PipelineError("The average needs no scale. Choose another model.")
    return asked_scales(asked, metric, names)


def _check_smote(smote: Any, task: str, model: str, params: list[dict], plan: Any) -> dict | None:
    smote = core.check_smote(smote)
    if not smote:
        return None
    if task != "classification":
        raise PipelineError("Made-up rows (SMOTE) are for a rare outcome, so the target must be an outcome.")
    if model == "stack" or (plan and plan.stack):
        raise PipelineError(
            "Made-up rows do not work with a stack yet, because the chances of a stack are not corrected. Train one of "
            "its models alone."
        )
    if model == "baseline":
        raise PipelineError("The average learns nothing from made-up rows. Choose another model.")
    params = [*params, *(plan.own.values() if plan else ())]
    asked = [v for one in params for k, v in one.items() if k.split(".")[-1] == "class_weight"]
    for space in plan.space.values() if plan else ():
        asked += [v for k, vs in space.items() if k.split(".")[-1] == "class_weight" for v in vs]
    if any(v != "none" for v in asked):
        raise PipelineError(
            "Use either made-up rows or weights per outcome (class_weight), not both: a rare outcome would count twice."
        )
    return smote


def _made_up(df: pl.DataFrame, spec: dict) -> dict:
    """How many real and made-up rows of each outcome every fold and the final model learned from."""
    codes, count = core.real_values(df, spec).astype(int), len(spec["classes"])

    def one(rows: Any) -> dict:
        real, made = core.smote_counts(spec, codes[rows], count)
        return {"real": real.tolist(), "made_up": made.tolist()}

    masks = core.fold_masks(df[core.FOLD].to_numpy(), spec["split"])
    return {
        "outcomes": spec["labels"] or spec["classes"],
        "folds": [one(learn) for learn, _ in masks],
        "final": one(slice(None)),
    }


def _made_up_words(found: dict) -> str:
    parts = [
        f"{found['folds'][0]['real'][i]:,} real and {made:,} made-up rows with {name}"
        for i, (name, made) in enumerate(zip(found["outcomes"], found["folds"][0]["made_up"], strict=True))
        if made
    ]
    said = "; ".join(parts[:3]) + (f"; and {len(parts) - 3} more outcomes" if len(parts) > 3 else "")
    return f"The first fold learned from {said or 'real rows only'}. Validation and test: real rows only."


def _not_read(split: dict, spec: dict, fitted: dict) -> list[str]:
    """Raw columns that new rows do without, because another column says the same."""
    twins = {
        s["name"] for p in core.members_of(fitted) or [fitted] for s in p.get("prep") or [] if "twin" in s
    }
    if not (twins := twins - columns_read(fitted)):
        return []
    answers = [spec["target"], *([split["event"]["column"]] if split.get("event") else [])]
    wanted = {*(c for c in spec["features"] if c not in twins), *filter(None, [spec["id"]])}
    needed, _ = scoring_plan(split["steps"], wanted, split["types"], *answers)
    return [c for c in spec["inputs"] if c not in needed]


def _about_pieces(fitted: dict) -> list[str]:
    """The model file holds parts of the texts, which whoever gives it away has to know."""
    entries = [s for part in core.members_of(fitted) or [fitted] for s in part.get("prep") or []]
    names = dict.fromkeys(s["name"] for s in entries if s["kind"] == "pieces")
    if not names:
        return []
    return [
        f"The model holds pieces of the texts in {', '.join(names)}, a few letters long. They can be parts of real "
        "names, so give the model only to people who may see these texts."
    ]


def _about_corrected(split: dict, spec: dict) -> list[str]:
    """Answers that somebody corrected by hand. Whoever reads the scores should know that they are not as they came."""
    steps, out = split["steps"], []
    for name in dict.fromkeys(n for n in (spec["target"], (spec.get("event") or {}).get("column")) if n):
        times = 0
        for at, step in enumerate(steps):
            if step["op"] == "cell":
                times += core.names_after(steps[at:], [step["column"]])[step["column"]] == name
        if times:
            what = f"1 value of {name} was" if times == 1 else f"{times:,} values of {name} were"
            out.append(f"{what} corrected by hand in the table. The changes of the table say which, and why.")
    return out


def _about_many_labels(fitted: dict) -> list[str]:
    """Columns with so many rare labels that the model file does not list them, so a new one goes unnoticed."""
    entries = [s for part in core.members_of(fitted) or [fitted] for s in part.get("prep") or []]
    names = dict.fromkeys(s["name"] for s in entries if s.get("other") and "rare" not in s)
    if not names:
        return []
    return [
        f"More than {core.MOST_RARE:,} labels are rare in {', '.join(names)}, too many to keep with the model. A label "
        "that is new there is answered like a rare one, and is not counted or named when the model is used."
    ]


def _about_copies(spec: dict, fitted: dict) -> list[str]:
    """Which columns were left out because another one says the same."""
    if spec["prep"].get("copies") != "drop":
        return []
    entries = {s["name"]: s for part in core.members_of(fitted) or [fitted] for s in part.get("prep") or []}
    twins = [f"{name} {s['why']}" for name, s in entries.items() if "twin" in s]
    said = "; ".join(twins[:5]) + (f"; and {len(twins) - 5} more" if len(twins) > 5 else "")
    notes = [
        f"Left out, because another column says the same: {said}. New rows do not need them."
        if twins
        else "No two columns say the same, so none was left out."
    ]
    labels = sum(s["kind"] in ("codes", "onehot", "target") or "twin" in s for s in entries.values())
    if labels > core.MANY_COLUMNS:
        notes.append(f"Only the first {core.MANY_COLUMNS} columns with labels were compared with each other.")
    return notes


def _about_weights(spec: dict, weight: np.ndarray | None, rows: int, plain: dict) -> dict:
    """What a run says about its weights: the column, if the model learned with them, how many equal rows would tell
    as much, and the scores if every row counted the same."""
    return {
        "column": spec["weight"],
        **({"once": spec["once"]} if spec.get("once") else {}),
        "learned": spec.get("learn_weight", True),
        "rows": rows,
        "effective": rows if weight is None else round(core.effective_rows(weight), 1),
        "summary": plain,
    }


def _weight_notes(spec: dict, plain: dict, summary: dict, weight: np.ndarray | None) -> list[str]:
    if weight is None and spec.get("once"):
        return [f"Every {spec['once']} has the same number of rows, so counting each once changes nothing."]
    if weight is None:
        return [f"All weights in '{spec['weight']}' are the same, so they change nothing."]
    metric = spec["metric"]
    said = score_words(metric, spec)
    how = (
        f"with each {spec['once']} counted once"
        if spec.get("once")
        else f"with the weights in '{spec['weight']}'"
    )
    notes = [
        f"{said[0].upper()}{said[1:]} {short_number(summary[metric]['mean'])} {how}"
        + (f"; {short_number(plain[metric]['mean'])} if every row counts the same" if metric in plain else "")
        + f". {len(weight):,} rows, about as precise as {core.effective_rows(weight):,.0f} equal ones."
    ]
    if not spec.get("learn_weight", True):
        notes.append("The model learned as if every row counts the same. Only the scores use the weights.")
    return notes


TREES_NEED = 100  # rows to learn from, or the usual leaves of 20 rows leave no room for splits


def never_answered(
    spec: dict, actual: np.ndarray, predicted: np.ndarray, learned: int | None = None
) -> str | None:
    """A note that names the outcomes that occur in the validation rows, but that the model never gives as its
    answer. A good score can hide this when an outcome is rare."""
    if spec["task"] != "classification":
        return None
    names = np.array(spec.get("labels") or spec["classes"])
    given = set(core.predicted_labels(predicted, spec))
    rows = np.bincount(actual.astype(int), minlength=len(names))
    lost = [
        f"'{name}' ({count:,} rows)"
        for name, count in zip(names, rows, strict=True)
        if count and name not in given
    ]
    if not lost:
        return None
    if learned is not None and learned < TREES_NEED and "min_child_samples" in spec["params"]:
        least = spec["params"]["min_child_samples"]
        return (
            f"On the validation rows the model never answers {', '.join(lost[:10])}, though it occurs there. There are only "
            f"{learned:,} rows to learn from, and each leaf of a tree needs {least} of them, so the trees can hardly split. "
            "Set the rows per leaf (min_child_samples) to about 5, or use logistic regression."
        )
    said = ", ".join(lost[:10]) + (f" and {len(lost) - 10} more" if len(lost) > 10 else "")
    way = (
        "Look at the chances, or choose another threshold."
        if len(names) == 2
        else "Look at the chances, or let rare outcomes count more with class weights."
    )
    return f"On the validation rows the model never answers {said}, though it occurs there. {way}"


def _check_lists(
    store: Store, split: dict, task: str, within: list[str], top: Any, metric: str
) -> tuple[list[str], int | None]:
    """What to know about the lists whose rows are put in order, and how many first places count."""
    if metric in core.LIST_SCORES and not within:
        raise PipelineError(
            f"{scores.name_of(metric)} looks at the order within lists. Name the column with the lists: `within`.",
            "usage",
        )
    if not within or task == "survival":
        if top is not None:
            raise PipelineError("`top` is for rows that are put in order within lists (`within`).", "usage")
        return [], None
    if task not in ("regression", "classification") or core.is_multiclass(split):
        raise PipelineError(
            "Rows can be put in order within lists (`within`) by a number or by the chance of one of two outcomes. "
            "This project predicts something else.",
            "usage",
        )
    top = core.FIRST_ROWS if top is None else top
    if isinstance(top, bool) or not isinstance(top, int) or not 1 <= top <= 1000:
        raise PipelineError("`top` is how many first places count: a whole number from 1 to 1,000.", "usage")
    path = tables.split_file(store, split["id"], "dev")
    schema, target = store_files.schema(path), split["target"]
    if absent := [c for c in within if c not in schema or c in (ROW, FOLD)]:
        raise PipelineError(f"No column named '{', '.join(absent)}'.", "column_missing")
    if target in within:
        raise PipelineError("The lists cannot be told by the column to predict. Choose another column.")
    df, named = store_files.read(path, list(dict.fromkeys([*within, target, FOLD]))), " and ".join(within)
    lists = pl.Series("list", core.list_numbers(df, {"within": within}))
    found = (
        df.select(pl.col(target).cast(pl.String), FOLD)
        .with_columns(lists)
        .group_by("list")
        .agg(pl.len().alias("rows"), pl.col(target).n_unique() > 1, pl.col(FOLD).n_unique() > 1)
    )
    usable = found.filter(pl.col(target))
    if usable.height < 2:
        raise PipelineError(
            f"There is no order to learn within '{named}': fewer than 2 of its {found.height:,} lists have rows with "
            f"different values of {target}."
        )
    notes = []
    if (same := found.height - usable.height) > found.height / 10:
        notes.append(
            f"{same:,} of {found.height:,} lists ({named}) have one row or the same {target} in all rows. They say "
            "nothing about the order, so the scores within lists leave them out."
        )
    if (cut := usable[FOLD].sum()) > usable.height / 20 and split["settings"]["strategy"] != "time":
        notes.append(
            f"{cut:,} of {usable.height:,} lists ({named}) are cut apart by the folds, so their scores look at parts of "
            f"lists. Set the test rows aside again by group, with {named} as the group, and each list stays whole."
        )
    return notes, top


def _moments(rows: Path, spec: dict, at: float | None) -> tuple[list[float], float, list[str]]:
    """The time that chances are about, then twenty moments spread over the time that was watched; the longest time; and
    what to know."""
    columns = core.answer_columns(spec)
    if within := core.as_names(spec["within"]):
        schema = store_files.schema(rows)
        if absent := [c for c in within if c not in schema or c in (ROW, FOLD)]:
            raise PipelineError(f"No column named '{', '.join(absent)}'.", "column_missing")
        if {*within} & {spec["target"], spec["event"]["column"]}:
            raise PipelineError("The groups cannot be the time or the event itself. Choose another column.")
    df = store_files.read(rows, columns)
    if within and (count := core.alike(df, within).n_unique()) > min(MAX_CLASSES, df.height // 4):
        raise PipelineError(
            f"'{', '.join(within)}' has {count:,} different values, which leaves too few rows in each group to compare."
        )
    real = core.real_values(df, spec)
    times = real[real[:, 1] == 1, 0]
    first, last = float(np.quantile(times, 0.1)), float(np.quantile(real[:, 0], 0.9))
    if not first < last:
        first, last = float(times.min()), float(real[:, 0].max())
    if at is None:
        at = float(np.median(times))
        near = float(f"{at:.2g}")  # 540 is easier to talk about than 537
        at = near if times.min() < near < real[:, 0].max() else at
    elif isinstance(at, bool) or not isinstance(at, int | float) or not times.min() <= at < real[:, 0].max():
        raise PipelineError(
            f"`at` must be a time from {times.min():g}, when it first happened, to below {real[:, 0].max():g}, the "
            f"longest that any row was watched. Nothing is known about later times.",
            "usage",
        )
    still = len(real) if core.no_chances(spec) else int((real[:, 0] >= at).sum())
    note = f"Only {still} rows were still watched at {at:g}, so the chances by then are rough. Choose an earlier time."
    longest = float(real[:, 0].max())
    return [float(at), *np.linspace(first, last, 20).tolist()], longest, [note] if still < FEW_WATCHED else []


def trained(store: Store, event: str) -> dict:
    """The run that was just finished, noted in the project's log."""
    run = get_run(store, store.last_folder)
    store.audit(event, run=run["id"], table=run["table"], model=run["model"])
    from .summary import relies  # it reads runs, so it imports this module

    return {**run, **({"relies": asked} if (asked := relies(store, run)) else {})}


class _Rounds:
    """Adds the round to what `progress` says while a drawn network learns, about twice a second. Other models learn in
    one go. Folds that run side by side are not heard."""

    def __init__(self, progress: Progress):
        self.progress, self.last, self.time = progress, ("", None), 0.0
        self.enough = _enough(progress)

    def __call__(self, stage: str, share: float | None = None) -> None:
        self.last = stage, share
        self.progress(stage, share)

    def round(self, what: str, done: int, of: int, error: float) -> None:
        if time.monotonic() - self.time > 0.5:
            self.time = time.monotonic()
            stage, share = self.last
            words = (
                f"round {done} of {of}, now from all rows"
                if what == "again"
                else f"round {done} of {of}, giving the rows back"
                if what == "rebuilding"
                else f"round {done} of at most {of}"
            )
            self.progress(f"{stage}: {words}", share)


def _with_ends(plan: tuning.Plan | None, trials: list[dict]) -> list[dict]:
    """Every trial of a grid. Of a search, each choice and both ends of each range, one at a time."""
    if not plan:
        return trials
    places = {k: v for k, v in plan.space[plan.models[0]].items() if not k.startswith("prep.")}
    several = places.pop("network", None) or [plan.fixed.get("network")]
    base = [{**plan.fixed, "network": ref} for ref in several]
    ends = ((k, v) for k, p in places.items() for v in (p if isinstance(p, list) else p[:2]))
    return base + [{**one, k: v} for k, v in ends for one in base]


def _usual_label(model: str, spec: dict) -> str:
    """What a run is called when the user gives it no name."""
    if model != "custom_network":
        curved = spec["params"].get("curves") == "yes"
        return core.MODELS[model]["label"] + (", one curve per column" if curved else "")
    name, _, version = spec["params"]["network"].rpartition("@")
    return model_names.network(name, version)


def kind_of(run: dict) -> str:
    """The kind of model of a run, whatever name the run has."""
    if run["task"] == "forecasting":
        from .portable_forecast import FORECASTERS

        return FORECASTERS[run["model"]]["label"]
    return _usual_label(run["model"], run["spec"])


def network_of(fitted: dict) -> dict | None:
    """What is worth showing of a trained network, without its weights."""
    model, params = fitted["model"], fitted["spec"]["params"]
    if model["kind"] != "graph":
        return None
    counts = {
        s["id"]: sum(
            math.prod(w["shape"]) for n, w in s["weights"].items() if n not in ("mean", "spread", "edges")
        )
        for s in model["steps"]
    }
    shapes, steps = {s["id"]: s["out"] for s in model["steps"]}, []
    for s in model["steps"]:
        steps.append({**s, "count": counts[s["id"]], "in": [shapes[f] for f in s["from"]]})
    return {
        "name": params["network"],
        "graph": portable_network.graph_of(fitted["spec"]),
        "weights": model["count"],
        "layers": networks.layers(steps),
        "ranges": model.get("ranges"),
        "inside": model.get("inside"),
        "loss": model.get("loss"),
        "members": portable_network.members_of(model["steps"]),
    }


def _enough(progress: Progress) -> Callable[[], bool]:
    """Whether somebody asked to end the tuning and keep the best so far. Only a job can be asked."""
    return getattr(progress, "enough", lambda: False)


class _Judge:
    """Scores trials on the folds and remembers the best one."""

    def __init__(
        self, df: pl.DataFrame, spec: dict, learned: dict, own: dict, pick: Callable | None, took: list
    ):
        self.df, self.spec, self.metric, self.learned = df, spec, spec["metric"], learned
        self.own, self.pick, self.took = own, pick, took
        self.best: dict | None = None
        self.unsaid = False  # nobody chose a threshold
        self.keep: kept.Kept | None = None  # writes finished trials down, when there are several
        self.last: tuple[float, list[dict]] = (0.0, [])  # the loss and the fold scores of the latest trial
        self.truth: np.ndarray | None = None
        self.weight = core.row_weights(df, spec)
        self.metric_needs_limit = core.uses_threshold(self.metric, spec)

    @staticmethod
    def _limit(spec: dict, truth: np.ndarray, much: np.ndarray | None) -> float:
        """The limit that fits what the model learned. Weights that only the scores use have no say in it."""
        return core.weighted_limit(spec, truth, much if spec.get("learn_weight", True) else None)

    def _much(self, rows: np.ndarray) -> np.ndarray | None:
        return None if self.weight is None else self.weight[rows]

    def score(self, number: int, spec: dict, results: Iterator[dict], on_fold: Callable) -> dict:
        """Score all folds of one trial. `results` gives what `portable.fit_fold` found for each."""
        before, members, devices = len(self.took), _Members(self.df, spec), set()

        def watched() -> Iterator[dict]:
            for one in results:
                devices.add(one.get("device", "cpu"))
                yield one

        ends: dict = {}
        gaps = np.full(self.df.height, np.nan) if spec.get("range") else None
        learned = self.learned[folds.prep_key(spec)]
        found, oof, actual, last = core.cross_validate(
            self.df, spec, on_fold, learned, members.add, watched(), self.own, ends, gaps
        )
        # A time split never validates its first block.
        used = ~np.isnan(oof[:, 0] if oof.ndim == 2 else oof)
        if self.pick:
            spec = {**spec, "threshold": self.pick(actual[used], oof[used], self._much(used))}
            found = _rescore(self.df, spec, actual, oof, self.own)
        elif self.unsaid and core.undoes_weights(spec):
            spec = {**spec, "threshold": self._limit(spec, actual[used], self._much(used))}
            found = _rescore(self.df, spec, actual, oof, self.own)
        summary = core.summarize(found)
        if self.metric not in summary:
            raise PipelineError(scores.missing_words(self.metric, spec))
        rank = core.mean_loss(self.metric, summary, spec)
        self.last = rank, found
        if self.best is None or rank < self.best["rank"]:
            self.best = {"rank": rank, "number": number + 1, "spec": spec, "scores": found, "used": used}
            self.best |= {"oof": oof, "actual": actual, "last": last, "members": members, "gaps": gaps}
            self.best["ends"] = ends.get("rows")
        entry = {
            "trial": number + 1,
            "params": spec["params"],
            "prep": _tried(spec),
            "mean": summary[self.metric]["mean"],
            "sd": summary[self.metric]["sd"],
            "folds": [one[self.metric] for one in found],
            **{k: summary[self.metric][k] for k in ("size",) if k in summary[self.metric]},
            "seconds": round(sum(self.took[before:]), 3),
        }
        if self.metric_needs_limit and spec["threshold"] is not None:
            entry["threshold"] = spec["threshold"]
        if gpu := devices - {"cpu"}:
            entry["device"] = min(gpu)
        if self.keep:
            if self.keep.answers:
                self.keep.answers.add(number + 1, oof)
            self.keep.add(entry, spec["model"], rank)
        return entry

    def average(self, seeds: int, rows: Path, count: int, cores: int, progress: Progress) -> None:
        """Put an average of several seeds in the place of the best trial, with its own scores on the folds."""
        number, spec = self.best["number"], {**self.best["spec"], "seeds": seeds}
        self.best = self.keep = None
        results = folds.run_folds(rows, self.df, [spec], count, cores, self.learned, self.took)
        with contextlib.closing(results):
            self.score(
                number - 1,
                spec,
                results,
                lambda done, of: progress(
                    f"Averaging {seeds} models, fold {min(done + 1, of)} of {of}", None
                ),
            )

    def first(self, spec: dict, found: dict) -> float | None:
        """The score of a trial on the first fold alone, or None when that fold does not allow it."""
        self.learned[folds.prep_key(spec)][0] = found["prep"]
        if self.truth is None:
            valid = core.fold_masks(self.df[core.FOLD].to_numpy(), spec["split"])[0][1]
            self.truth = core.real_values(self.df, {**spec, "log_target": False}, valid)
            self.first_much = self._much(valid)
        said, much = found["answers"], self.first_much
        at = self.pick(self.truth, said, much) if self.pick else spec["threshold"]
        if self.unsaid and not self.pick and core.undoes_weights(spec):
            at = self._limit(spec, self.truth, much)
        asked = {"only": self.metric, "own": self.own, "times": spec.get("times"), "weight": much}
        value = core.score_metrics(self.truth, said, spec["task"], at, **asked)
        return value.get(self.metric)

    def loss(self, score: float) -> float:
        return core.loss(self.metric, score, self.spec)


class _Folds:
    """The folds of one trial, in order. When one could not be computed, the others are passed over."""

    def __init__(self, results: Iterator[dict], count: int):
        self.results, self.left = results, count

    def __iter__(self) -> _Folds:
        return self

    def __next__(self) -> dict:
        if not self.left:
            raise StopIteration
        self.left -= 1
        found = next(self.results)
        if "problem" in found:
            for _ in range(self.left):
                next(self.results)
            self.left = 0
            raise found["problem"]
        return found


class _Hunt:
    """Carries out a search: asks for trials, scores them round by round and tells how they did.

    A round has the same trials on every computer, so the number of workers cannot change the result."""

    def __init__(
        self,
        judge: _Judge,
        plan: tuning.Plan,
        spec: dict,
        threads_for: Callable[[str], int],
        count: int,
        stop: bool,
        asked_to_stop: bool | None,
        seed: int,
        scales: list[dict],
        said_answer: bool,
        seeds: int = 1,
        earlier: further.Earlier | None = None,
    ):
        self.seeds, self.earlier, self.waiting = seeds, earlier, []
        self.judge, self.plan, self.spec, self.threads_for, self.count = judge, plan, spec, threads_for, count
        self.standards = {m: core.check_model(m, spec["task"], plan.fixed_of(m)) for m in plan.models}
        if graphs := spec.get("networks"):  # the search starts from the settings in the drawing
            self.standards[plan.models[0]] |= networks.drawn_settings(graphs, plan.space[plan.models[0]])
        self.scales = {s["scale"]: s for s in scales}
        for (
            name,
            params,
        ) in self.standards.items():  # a goal that does not fit is said before anything is trained
            for one in scales:
                on_scale({**spec, "model": name, "params": params}, one, said_answer)
        first = scales[0]["scale"] if scales else "none"

        def new() -> tuning.Search:
            return tuning.Search(plan, self.standards, {**core.MORE_PREP, **spec["prep"], TRIED: first}, seed)

        self.entries: dict[int, dict] = {}
        self.tests: dict[int, list[dict]] = {}  # fold scores of each finished trial, by its number from 1
        self.notes: list[str] = [f"Not tried: {one['why']}" for one in plan.unfit]
        self.notes += [tuning.starts_words(plan.starts)] if plan.starts else []
        if earlier:
            self.search, self.waiting = further.take_up(new, earlier, self._made, spec["metric"], spec, seed)
        else:
            self.search = new()
        if judge.keep:
            judge.keep.clock = lambda: self.search.seconds
            judge.keep.head |= {} if self.search.exact else {"adopted": True}
        small = judge.df.height < SMALL_TABLE
        self.stop = stop and not small and count >= 3
        if asked_to_stop and not self.stop:
            self.notes.append(
                f"Weak trials were not stopped early: that needs {SMALL_TABLE:,} rows and 3 folds, or one fold says too "
                "little."
            )

    @property
    def path(self) -> dict:
        """How the search went, so that another one can go on from it."""
        return {"rounds": self.search.rounds, "exact": self.search.exact, "seconds": self.took}

    def _made(self, trial: tuning.Trial) -> dict:
        spec = self.spec_of(trial)
        return {"params": spec["params"], "prep": {k: _tried(spec)[k] for k in self.plan.prep}}

    def _resume(
        self, specs: list[dict], queue: list, results: Iterator[dict], progress: Progress
    ) -> list[tuning.Trial]:
        """Take over the trials of an earlier search, after its best one gave its old scores again. Gives the trials
        that it could not finish."""
        search, judge, earlier, keep = self.search, self.judge, self.earlier, self.judge.keep
        metric, best = judge.metric, earlier.best
        for entry in earlier.trials:
            self.entries[entry["trial"] - 1] = {k: v for k, v in entry.items() if k != "loss"}
            if entry["mean"] is not None:
                self.tests[entry["trial"]] = [{metric: v} for v in entry["folds"]]
        further.write_down(keep, earlier, search)
        known = {t.number: t for kind in search.kinds for t in kind.trials}
        specs += [self.spec_of(known.get(n, known[0])) for n in range(search.count)]
        number, judge.keep = best["trial"] - 1, None
        queue += [(number, n) for n in range(self.count)]
        found = judge.score(
            number,
            specs[number],
            _Folds(results, self.count),
            lambda done, of: progress(
                f"Training the best trial of {earlier.name} again, fold {min(done + 1, of)} of {of}", None
            ),
        )
        earlier.still_so(found, further.device_of(judge.best["last"]), environment())
        judge.keep = keep
        self.tests[best["trial"]] = judge.last[1]
        self._reserve()
        return self.waiting[: max(0, self.plan.trials - len(earlier.trials))]

    def _worst(self, first: int) -> float | None:
        """The worst fold of the best trial that was finished before the round that began with trial `first`."""
        done = {n: tests for n, tests in self.tests.items() if n <= first}
        if not done:
            return None
        metric = self.judge.metric
        best = min(done, key=lambda n: (further.loss_of(self.entries[n - 1], metric, self.spec), n))
        return max(self.judge.loss(s[metric]) for s in done[best] if metric in s)

    def spec_of(self, trial: tuning.Trial) -> dict:
        params = trial.params if trial.model == "stack" else self.standards[trial.model] | trial.params
        for name, follows in core.MODELS[trial.model].get("usual", {}).items():
            if name not in {**self.plan.fixed_of(trial.model), **trial.params} and set(follows) & set(
                trial.params
            ):
                params = {k: v for k, v in params.items() if k != name}  # the usual value for what is tried
        prep = {**self.spec["prep"], **trial.prep}
        scale = prep.pop(TRIED, next(iter(self.scales), "none"))
        return _trial_spec(
            {
                **self.spec,
                "model": trial.model,
                "prep": prep,
                "params": core.check_model(trial.model, self.spec["task"], params),
                "threads": self.threads_for(trial.model),
            },
            self.scales.get(scale),
        )

    def run(self, rows: Path, specs: list[dict], cores: int, progress: Progress) -> list[dict]:
        k, search, judge = self.count, self.search, self.judge
        queue: list[tuple[int, int]] = []

        def feed() -> list[tuple[int, int]]:
            out = queue[:]
            queue.clear()
            return out

        largest = [self.spec_of(t) for t in search.largest()]
        limit = None
        if self.plan.minutes or self.plan.trial_seconds:
            # One model has to be finished, or there would be nothing to show for the time.
            limit = folds.Limit(
                lambda: judge.best is not None and search.time_left() <= 0,
                lambda: judge.best is not None,
                self.plan.trial_seconds,
            )

        def work() -> Iterator[dict]:
            return folds.run_folds(
                rows,
                judge.df,
                specs,
                k,
                cores,
                judge.learned,
                judge.took,
                feed,
                lambda: (search.left() * k, largest),
                True,
                limit,
            )

        trials: list[tuning.Trial] = []
        results = work()
        try:
            waiting = self._resume(specs, queue, results, progress) if self.earlier else []
            if dropped := self.waiting[len(waiting) :]:
                search.forget(dropped)
            while trials := waiting or search.round(_enough(progress)):
                if not waiting:
                    specs += [self.spec_of(t) for t in trials]
                    if judge.keep:
                        judge.keep.round(search.rounds[-1])
                waiting = []
                worst = self._worst(search.rounds[-1]["trials"][0]) if self.stop else None
                if worst is None:
                    queue += [(t.number, n) for t in trials for n in range(k)]
                    for trial in trials:
                        self._score(trial, specs[trial.number], _Folds(results, k), progress)
                    continue
                queue += [(t.number, 0) for t in trials]
                going = []
                for trial in trials:
                    self._say(progress, trial, 0)
                    if (first := self._first(trial, specs[trial.number], next(results), worst)) is not None:
                        going.append((trial, first))
                queue += [(t.number, n) for t, _ in going for n in range(1, k)]
                for trial, first in going:
                    rest = itertools.chain([first], _Folds(results, k - 1))
                    self._score(trial, specs[trial.number], rest, progress)
        except folds.TimeUpError:
            queue.clear()
            search.cut([t for t in trials if t.number not in self.entries])
        finally:
            results.close()
        self.took = round(search.seconds, 3)
        self._stack(work, queue, specs, progress)
        self._prefer(work, queue, specs, progress)
        if judge.best is None:
            raise next(e["error"] for e in self.entries.values() if "error" in e)
        stopped = sum("first_fold" in e for e in self.entries.values())
        slow = sum("slow" in e for e in self.entries.values())
        failed = [e for e in self.entries.values() if "error" in e and "slow" not in e]
        if self.earlier:
            old = len(self.earlier.trials)
            self.notes.append(
                f"Continues {self.earlier.name}: {old} trials from there, {search.tried - old} new."
            )
            self.notes += self.earlier.notes
        if said := search.words():
            self.notes.append(said)
        if never := [core.MODELS[t.model]["label"].partition(" (")[0] for t in search.never()]:
            self.notes.append(f"Not tried, because the time was up: {', '.join(never)}. Allow more minutes.")
        if stopped:
            self.notes.append(
                f"{stopped} of {len(self.entries)} trials stopped after their first fold, which was worse than any fold of the best trial then."
            )
        if slow:
            self.notes.append(
                f"{slow} of {len(self.entries)} trials were stopped, because they took longer than {self.plan.trial_seconds:g} seconds."
            )
        if limit and not limit.held:
            self.notes.append(
                "The limit is only approximate: a trial that ran when its time was up was finished first, because the memory left no room to train in a process of its own."
            )
        if failed:
            self.notes.append(
                f"{len(failed)} of {len(self.entries)} trials could not be trained. The first reason: {failed[0]['error']}"
            )
        out = []
        for number in sorted(self.entries):
            entry = {k: v for k, v in self.entries[number].items() if k != "error"}
            out.append({**entry, "prep": {name: entry["prep"][name] for name in self.plan.prep}})
        return out

    def _stack(self, work: Callable, queue: list, specs: list[dict], progress: Progress) -> None:
        """Try the best models together, if that was asked for and there is time."""
        search, k = self.search, self.count
        together = search.stack(lambda t: self.spec_of(t)["params"])
        if not together:
            return
        search.aside = self._refit(True) + EXPLAIN_SHARE * (self.plan.minutes or 0) * 60
        together.number = len(specs)  # some numbers may belong to trials that were cut off
        specs.append(self.spec_of(together))
        queue += [(together.number, n) for n in range(k)]
        with contextlib.closing(work()) as results:
            try:
                self._score(together, specs[-1], _Folds(results, k), progress)
            except folds.TimeUpError:
                self.notes.append(
                    "The time was up before the best models could be tried together. Allow more minutes for a stack."
                )

    def _prefer(self, work: Callable, queue: list, specs: list[dict], progress: Progress) -> None:
        """Take the fastest trial that is about as good as the best one, if that was asked for. Its folds are trained
        once more, because only the best trial's answers were kept."""
        self.instead, judge, k = None, self.judge, self.count
        if self.plan.prefer != "fast" or judge.best is None:
            return
        trials = [self.entries[n] for n in sorted(self.entries)]
        found = tuning.quicker(
            {
                **{"folds": judge.best["scores"], "trials": trials, "best_trial": judge.best["number"]},
                **{"metric": judge.metric, "spec": self.spec},
            }
        )
        if not found:
            self.notes.append(
                "Score and speed: the best trial was kept. No other one was about as good in less than half the time."
                if k >= 3
                else "Score and speed: the best trial was kept, because it takes 3 folds to tell what is about as good."
            )
            return
        old, number, keep = judge.best, found["trial"] - 1, judge.keep
        judge.best = judge.keep = None
        queue += [(number, n) for n in range(k)]
        with contextlib.closing(work()) as results:
            try:
                self._again(number, specs[number], _Folds(results, k), progress)
            except PipelineError as error:  # such as a limit for one trial that it just met before
                judge.best, judge.keep = old, keep
                self.notes.append(
                    f"Score and speed: the best trial was kept. Trial {number + 1} failed: {error}"
                )
                return
        judge.keep = keep
        self.instead = {**found, "best": old["number"], "mean": self.entries[old["number"] - 1]["mean"]}

    def _again(self, number: int, spec: dict, results: _Folds, progress: Progress) -> None:
        self.judge.score(
            number,
            spec,
            results,
            lambda done, of: progress(
                f"Training the fast trial again, fold {min(done + 1, of)} of {of}", None
            ),
        )

    def _refit(self, stack: bool) -> float:
        """About how many seconds it takes to train the best model on all rows, at most half of the time limit."""
        if not self.plan.minutes:
            return 0.0
        one = {t.number: self.entries[t.number]["seconds"] / self.count for t in self.search.leading()}
        # A stack trains each of its models six times. All rows are a little more than those of one fold.
        fits = (
            6 * sum(one.values())
            if stack
            else self.entries[self.judge.best["number"] - 1]["seconds"] / self.count
        )
        name = self.judge.best["spec"]["model"]
        averaged = self.seeds if not stack and name in core.AVERAGED else 1
        return min(1.5 * fits * averaged, self.plan.minutes * 30)

    def rest(self, seconds: float) -> float | None:
        """How many seconds there are to explain the best model, when so many are over and the last fit is to come."""
        if not self.plan.minutes:
            return None
        left = self.plan.minutes * 60 - seconds - self._refit(self.judge.best["spec"]["model"] == "stack")
        return max(left, EXPLAIN_SHARE * self.plan.minutes * 60)

    def _reserve(self) -> None:
        """Keep some of the time for the last fit, and for the stack before it."""
        if self.plan.minutes and self.judge.best:
            aside = self._refit(self.plan.stack)
            if self.plan.stack:  # its folds run side by side
                aside += 2 * sum(self.entries[t.number]["seconds"] for t in self.search.leading())
            best = self.judge.best
            if (
                self.seeds > 1 and best["spec"]["model"] in core.AVERAGED
            ):  # the average is scored on the folds too
                aside += self.seeds * self.entries[best["number"] - 1]["seconds"]
            aside += EXPLAIN_SHARE * self.plan.minutes * 60
            if self.plan.prefer == "fast":
                aside += self.entries[best["number"] - 1]["seconds"] / 2
            self.search.aside = min(aside, self.plan.minutes * 30)

    def _say(self, progress: Progress, trial: tuning.Trial, share: float) -> None:
        search, best = self.search, self.judge.best
        done = min(1.0, (len(self.entries) + share) / self.plan.trials)
        if self.plan.minutes:
            done = min(1.0, max(done, search.seconds / 60 / self.plan.minutes))
        of = "" if self.plan.minutes else f" of {self.plan.trials}"
        stage = f"Trial {trial.number + 1}{of}: {core.MODELS[trial.model]['label'].partition(' (')[0]}"
        if trial.model == "stack":
            stage = "Trying the best models together"
        if best:
            mean = core.summarize(best["scores"])[self.judge.metric]["mean"]
            stage += f". Best so far: {score_words(self.judge.metric, self.spec)} {mean:.4g}"
        progress(stage, 0.95 * done)

    def _first(self, trial: tuning.Trial, spec: dict, found: dict, worst: float) -> dict | None:
        """What the first fold found when the trial may go on."""
        entry = {
            "trial": trial.number + 1,
            "model": trial.model,
            "params": spec["params"],
            "prep": _tried(spec),
        }
        entry |= {"mean": None, "sd": None, "seconds": round(self.judge.took[-1], 3)}
        if "problem" in found:
            self._failed(trial, entry, found["problem"])
            return None
        score = self.judge.first(spec, found)
        if score is None or (loss := self.judge.loss(score)) <= worst:
            return found
        self.entries[trial.number] = {**entry, "first_fold": score}
        self._keep(trial)
        self.search.tell(trial, None, first=loss)
        return None

    def _keep(self, trial: tuning.Trial) -> None:
        """Write down a trial that was stopped or failed. The judge does so for the finished ones."""
        if self.judge.keep and trial.model != "stack":
            self.judge.keep.add(self.entries[trial.number], trial.model)

    def _failed(self, trial: tuning.Trial, entry: dict, error: Exception) -> None:
        if trial.standard and not self.plan.auto:  # the user should hear at once that this model does not fit
            raise error
        slow = isinstance(error, folds.TrialTimeError)
        if slow:
            entry |= {"slow": True, "seconds": self.plan.trial_seconds}
        self.entries[trial.number] = {**entry, "problem": str(error), "error": error}
        self._keep(trial)
        if trial.model != "stack":
            self.search.tell(trial, None, problem=str(error), slow=slow)

    def _score(self, trial: tuning.Trial, spec: dict, results: Iterator[dict], progress: Progress) -> None:
        self._say(progress, trial, 0)
        try:
            entry = self.judge.score(
                trial.number, spec, results, lambda done, of: self._say(progress, trial, min(done / of, 0.99))
            )
        except PipelineError as error:
            entry = {
                "trial": trial.number + 1,
                "model": trial.model,
                "params": spec["params"],
                "prep": _tried(spec),
            }
            self._failed(trial, {**entry, "mean": None, "sd": None, "seconds": 0.0}, error)
            return
        self.entries[trial.number] = {**entry, "model": trial.model}
        loss, self.tests[trial.number + 1] = self.judge.last
        if trial.model != "stack":
            self.search.tell(trial, loss)
            self._reserve()


def against(
    search: tuning.Search,
    best: int,
    tests: dict[int, list[dict]],
    spec: dict,
    strategy: str,
    luck: dict | None = None,
    instead: dict | None = None,
) -> dict:
    """How a search went, and what it was worth: the best trial against the usual settings of its kind, or a stack
    against the best single model. `tests` holds the scores of each trial per fold, by its number from 1.
    The gain is clear only when it holds over the folds, whose training rows differ, and over other draws of rows,
    which know that the winner was chosen (`luck`, see `honest`)."""
    metric, words = spec["metric"], score_words(spec["metric"], spec)
    winner, other, name = _rival(search, best, strategy)
    out = search.record(winner)
    if instead:
        out["instead"] = instead
        times = f"{instead['times']:.0f}" if instead["times"] >= 3 else f"{instead['times']:.1f}"
        start = (
            f"Trial {best} is the model: it is {times} times as fast as trial {instead['best']}, the best one with "
            f"{instead['mean']:.4g}, and about as good. Seconds differ from computer to computer, so another one may "
            "choose another trial. "
        )
        rest = against(search, best, tests, spec, strategy, luck)
        said = "It has the usual settings." if other == best else rest["said"]
        return {**out, **rest, "instead": instead, "said": start + said}
    if other == best:
        return out | {"against": None, "said": "No trial was better than the usual settings."}
    if other not in tests:
        return out | {
            "against": None,
            "said": "The usual settings could not be scored, so there is nothing to compare with.",
        }
    before, after = (core.summarize(tests[n])[metric]["mean"] for n in (other, best))
    found = {"trial": other, "name": name, "mean": before}
    found |= _apart(tests[best], tests[other], metric, spec, strategy)
    parts = "windows" if strategy == "horizon" else "folds"
    said = f"The search brought {words} from {before:.4g} ({name}) to {after:.4g}, better in {found['better_folds']} {parts}."
    if "clear" in found and luck and (luck["gain"] or luck.get("why")):
        found["clear"] = bool(found["clear"] and luck["gain"] and luck["gain"]["low"] > 0)
        said += f" {honest.said_of_gain(luck, name, found['clear'])}"
    elif found.get("clear") is False:
        said += " A difference of this size can be chance."
    return out | {"against": found, "said": said}


def edge_note(tuned: dict, best: int, trials: list[dict], model: str) -> str | None:
    """Writes into the record of a search which best values lie at the edge of their range, and says so."""
    found = tuning.at_edges({"tuning": tuned, "best_trial": best, "trials": trials, "model": model})
    tuned["edges"] = found
    return tuning.edge_words(found)


class _Race:
    """The first fold of every trial of a grid, and which trials go on after it.

    There is one choice, after all first folds, so the number of workers cannot change the result."""

    def __init__(self, judge: _Judge, specs: list[dict], count: int):
        self.judge, self.specs, self.count = judge, specs, count
        self.first: list[dict] = []
        self.scores: list[float | None] = []
        self.going: list[int] = []
        self.rounds = 0
        self.units = len(specs) + folds.stay(len(specs)) * (count - 1) + 1  # folds in all, and the last fit
        self.pointless = None
        if judge.df.height < SMALL_TABLE:
            self.pointless = f"Weak trials were not stopped early: with fewer than {SMALL_TABLE:,} rows, one fold says too little."
        elif count < 3 or folds.stay(len(specs)) >= len(specs):
            self.pointless = "Weak trials were not stopped early: that needs at least 4 trials and 3 folds."

    def start(self, results: Iterator[dict], progress: Progress) -> None:
        total = len(self.specs)
        for number, spec in enumerate(self.specs):
            progress(f"Trial {number + 1} of {total}, first fold", number / self.units)
            found = next(results)
            self.scores.append(self.judge.first(spec, found))
            self.first.append({**found, "fitted": None})  # only the last fold is explained
        self.going += self._best()

    def _best(self) -> list[int]:
        if None in self.scores:  # the score cannot be computed on this fold; training will say so
            return [*range(len(self.specs))]
        losses = [self.judge.loss(score) for score in self.scores]
        ranked = sorted(range(len(self.specs)), key=lambda i: (losses[i], i))
        return sorted(ranked[: folds.stay(len(self.specs))])

    def feed(self) -> list[tuple[int, int]]:
        self.rounds += 1
        if self.rounds == 1:
            return [(t, 0) for t in range(len(self.specs))]
        return [(t, n) for t in self.going for n in range(1, self.count)] if self.rounds == 2 else []

    def ahead(self) -> tuple[int, list[dict]]:
        """For `folds.run_folds`: how many folds `feed` will still give, and which trials may be among them."""
        return (folds.stay(len(self.specs)) * (self.count - 1) if self.rounds < 2 else 0), self.specs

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
                        "prep": {name: _tried(spec)[name] for name in tried},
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
        out, weight = [], core.row_weights(self.df, self.spec)
        for i, name in enumerate(self.names):
            spec = self.spec
            if pick:  # each gets its own best threshold, as the stack did
                spec = {
                    **spec,
                    "threshold": pick(
                        actual[used], self.oof[i][used], None if weight is None else weight[used]
                    ),
                }
            found = _rescore(self.df, spec, actual, self.oof[i], own)
            entry = {"model": name, "label": core.member_label(name), "shares": self.shares[i]}
            entry["share"] = float(np.mean(self.shares[i]))
            entry["preparation"] = features_used(self.df, parts[i])
            entry["learning"] = parts[i]["model"].get("learning")
            out.append({**entry, "summary": core.summarize(found), "folds": found})
        return out or None


def _oof_table(
    df: pl.DataFrame,
    spec: dict,
    actual: np.ndarray,
    oof: np.ndarray,
    used: np.ndarray,
    ends: np.ndarray | None = None,
):
    """Validation rows with the real and the predicted value. Three or more classes are written as labels,
    followed by one probability per class."""
    keep = pl.Series(used)
    out = df.select(ROW, FOLD).filter(keep)
    if getattr(actual, "lists", None) is not None:  # `scores.from_oof` reads it
        out = out.with_columns(within=pl.Series(actual.lists[used]))
    if spec.get("weight"):  # `scores.held_out` reads it
        out = out.with_columns(weight=df[spec["weight"]].cast(pl.Float64).filter(keep))
    if core.is_survival(spec):  # `scores.from_oof` reads it
        names = ("actual", "happened", "within", "ended")[: actual.shape[1]]
        real = {n: actual[used, i] for i, n in enumerate(names)}
        chances = {f"chance_{i}": oof[used, i + 1] for i in range(len(spec["times"]))}
        return out.with_columns(**real, predicted=oof[used, 0], **chances)
    if not core.is_multiclass(spec):
        more = {} if ends is None else {"low": ends[used, 0], "high": ends[used, 1]}
        return out.with_columns(actual=actual[used], predicted=oof[used], **more)
    names = core.probability_columns(spec)
    return out.with_columns(
        df[spec["target"]].filter(keep).cast(pl.String).alias("actual"),
        core.predicted_labels(oof[used], spec).alias("predicted"),
        *(pl.Series(name, oof[used, i]) for i, name in enumerate(names)),
    )


def _rescore(df: pl.DataFrame, spec: dict, actual: np.ndarray, oof: np.ndarray, own: dict) -> list[dict]:
    masks = core.fold_masks(df[FOLD].to_numpy(), spec["split"])
    asked = {"own": own, "times": spec.get("times")}
    weight = core.row_weights(df, spec)
    parts = [(actual[v], oof[v], None if weight is None else weight[v]) for _, v in masks]
    return [
        core.score_metrics(real, said, spec["task"], spec["threshold"], **asked, weight=much)
        for real, said, much in parts
    ]


def _baseline_scores(df: pl.DataFrame, spec: dict, pick: Callable | None, own: dict) -> list[dict]:
    """The simple guess on the same folds: the average, or for some scores of numbers another single number, see
    `GUESSES`. It gets its own best threshold when the model got one."""
    spec = _simple_spec(spec)
    found, oof, actual, _ = core.cross_validate(df, spec, own=own)
    if pick:
        used, weight = ~np.isnan(oof), core.row_weights(df, spec)
        at = pick(actual[used], oof[used], None if weight is None else weight[used])
        found = _rescore(df, {**spec, "threshold": at}, actual, oof, own)
    if spec["task"] in ("regression", "classification"):
        # The average is a poor guess for some scores, which would flatter every model.
        weight = core.row_weights(df, spec)
        for scored, (train, valid) in zip(
            found, core.fold_masks(df[FOLD].to_numpy(), spec["split"]), strict=True
        ):
            much, mine = (None if weight is None else weight[rows] for rows in (train, valid))
            for metric in _guessed(spec, scored):
                if (value := single_answer(metric, spec, own, actual[train], much)) is not None:
                    said = _for_all(value, int(valid.sum()))
                    scored |= _only(metric, actual[valid], said, mine, spec, own)
    return found


def _simple_spec(spec: dict) -> dict:
    """The settings of the simple guess. It counts the rows as the scores do, also when the model learned without the
    weights."""
    plain = {"features": [], "model": "baseline", "params": {}, "prep": {}, "log_target": False}
    return {**spec, **plain, "learn_weight": True}


def _guessed(spec: dict, scored: Iterable[str]) -> list[str]:
    """The scores whose simple guess is not the average: those of `GUESSES` and those that the user made."""
    known = GUESSES if spec["task"] == "regression" else {}
    return [m for m in scored if m in known or m in (spec.get("metrics") or {})]


def _for_all(value: Any, rows: int) -> np.ndarray:
    return np.full(rows, value) if np.ndim(value) == 0 else np.tile(value, (rows, 1))


def single_answer(
    metric: str, spec: dict, own: dict, actual: np.ndarray, weight: np.ndarray | None = None
) -> Any:
    """The one answer for every row that does best by a score. None: the average does, or nothing is known.

    For a score of the user's own, likely answers are tried: with outcomes, the shares and each outcome for sure, and
    with numbers, the average and numbers between the lowest and the highest."""
    definition = (spec.get("metrics") or {}).get(metric)
    numbers = spec["task"] == "regression"
    if definition is None:
        return best_guess(metric, actual, weight) if numbers else None
    if numbers and definition["kind"] == "costs":
        low, high = (definition["costs"][k] for k in ("too_low", "too_high"))
        return _level(actual, low / (low + high), weight)
    if metric not in own:
        return None
    if numbers:
        tries = [np.average(actual, weights=weight), *(_level(actual, i / 20, weight) for i in range(21))]
    elif core.is_multiclass(spec):
        count = len(spec["classes"])
        shares = np.bincount(actual.astype(int), weights=weight, minlength=count)
        tries = [shares / shares.sum(), *np.eye(count)]
    else:
        tries = [np.average(actual, weights=weight), 0.0, 1.0]
    if len(actual) > GUESS_ROWS:
        step = len(actual) // GUESS_ROWS + 1
        actual, weight = actual[::step], None if weight is None else weight[::step]
    best, least = None, np.inf
    for one in tries:
        found = _only(metric, actual, _for_all(one, len(actual)), weight, spec, own).get(metric)
        if found is not None and (loss := core.loss(metric, found, spec)) < least:
            best, least = one, loss
    return best


GUESS_ROWS = 20_000  # rows are enough to tell which single answer is the best by a score of the user's own


def _level(actual: np.ndarray, at: float, weight: np.ndarray | None) -> float:
    return float(np.quantile(actual, at)) if weight is None else core.weighted_level(actual, weight, at)


# The best single number for a score, where that is not the average.
GUESSES = {
    **dict.fromkeys(("mae", "median_ae"), "middle"),
    **dict.fromkeys(("mape", "max_error", "rmsle", "quantile_10", "quantile_90"), "best"),
}


def best_guess(metric: str, actual: np.ndarray, weight: np.ndarray | None = None) -> float | None:
    """The one number that does best by a score when it is the answer for every row. None: the average does."""

    def level(at: float, much: np.ndarray | None) -> float:
        return _level(actual, at, much)

    if metric in ("mae", "median_ae"):
        return level(0.5, weight)
    if metric in ("quantile_10", "quantile_90"):
        return level(int(metric[-2:]) / 100, weight)
    if metric == "max_error":
        return float((actual.min() + actual.max()) / 2)
    if metric == "mape" and (actual != 0).all():  # an error counts by the size of the real value
        return level(0.5, (1.0 if weight is None else weight) / np.abs(actual))
    if metric == "rmsle" and actual.min() > -1:
        return float(np.expm1(np.average(np.log1p(actual), weights=weight)))
    return None


def _only(
    metric: str,
    actual: np.ndarray,
    said: np.ndarray,
    weight: np.ndarray | None,
    spec: dict,
    own: dict,
) -> dict[str, float]:
    asked = {"only": metric, "own": own, "weight": weight}
    found = core.score_metrics(actual, said, spec["task"], spec["threshold"], **asked)
    return {metric: found[metric]} if metric in found else {}


def chooser(rule: str | None, metric: str, spec: dict, own: dict) -> Callable | None:
    """How the threshold is chosen from answers for held-out rows. None: it is a fixed number."""
    if rule == "best":
        return lambda actual, predicted, weight=None: core.best_threshold(
            actual, predicted, metric, spec, own, weight
        )
    if rule == "handle":
        return lambda actual, predicted, weight=None: rare.limit_for(predicted, spec["handle"], weight)
    return _best_f1 if rule == "best_f1" else None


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


def _guesses(spec: dict, scored: Iterable[str]) -> dict[str, str]:
    """For which scores the simple guess is not the average. Older runs do not have this, and took the average."""
    if spec["task"] not in ("regression", "classification"):
        return {}
    usual = "best" if spec["task"] == "regression" else "answer"
    return {m: GUESSES.get(m, usual) for m in _guessed(spec, scored)}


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
    "concordance_uno": "Uno's concordance",
    "concordance_within": "the concordance within groups",
    "ndcg": "NDCG",
    "first_right": "the first right place",
    "hit_rate": "the hit rate",
    "auc_by_time": "the AUC by the chosen time",
    "brier_by_time": "the Brier score by the chosen time",
    "brier_integrated": "the Brier score over time",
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
    "catboost": ["n_estimators"],
    "step_trees": ["n_estimators", "min_child_samples"],
}


def calmer(spec: dict, trees: int | None = None) -> dict[str, list]:
    """Values to try for a run whose chances are too bold, starting from its own. Empty when no setting is known to
    help, or when they are as low as they go. `trees` is the number that a model with automatic trees found."""
    out = {}
    for name in _CALMS.get(spec.get("model"), []):
        _, steps, least = CALMER[name]
        now_ = spec["params"].get(name, core.MODELS[spec["model"]]["params"][name])
        if now_ == "auto":
            now_ = trees or core.USUAL_TREES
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


def _no_better(metric: str, spec: dict, summary: dict, trees: int | None = None) -> str:
    """By which score a model loses against the average. A model can lose because its chances are too bold and still
    put the rows in a useful order: then other settings help, and the inputs are not the problem."""
    same = (
        "giving every row the same curve"
        if core.is_survival(spec)
        else f"always predicting {simplest(spec, _guesses(spec, {metric}).get(metric))}"
    )
    text = f"By {score_words(metric, spec)}, this model is not better than {same}."
    order = summary.get("roc_auc")
    if metric not in ("log_loss", "brier") or not order or order["mean"] - 2 * (order["sd"] or 0) <= 0.5:
        return text
    words = [f"{CALMER[p][0]} ({', '.join(map(str, v))})" for p, v in calmer(spec, trees).items()]
    advice = f"Try {' and '.join(words)}." if words else "Try a simpler model or fewer inputs."
    return (
        f"{text} It does put the rows in a useful order (ROC AUC {order['mean']:.2f}), but its chances are too bold. "
        f"{advice}"
    )


def rows_known_to(
    store: Store, run_id: str | None, sha256: str, snapshot: str | None = None, model: str | None = None
) -> list[str]:
    """A note for predictions on the very rows that a run was made from. They look better than they will later.
    `model` is the checksum of the model that predicts: one from another project can have the same number of a run."""
    file = store.path / "runs" / str(run_id) / "model.json"
    if model and file.is_file() and core.sha256_file(file) != model:
        return []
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


def _best_f1(actual: np.ndarray, predicted: np.ndarray, weight: np.ndarray | None = None) -> float:
    from sklearn.metrics import precision_recall_curve

    precision, recall, thresholds = precision_recall_curve(actual, predicted, sample_weight=weight)
    f1 = 2 * precision[:-1] * recall[:-1] / np.maximum(precision[:-1] + recall[:-1], 1e-12)
    return float(np.clip(thresholds[int(np.argmax(f1))], 1e-6, 1 - 1e-6))


def _average(values: np.ndarray, weight: np.ndarray | None, rows: np.ndarray | slice = slice(None)) -> float:
    """The average of some rows, each counted by its weight."""
    return float(values[rows].mean() if weight is None else np.average(values[rows], weights=weight[rows]))


def _calibration(predicted: np.ndarray, happened: np.ndarray, weight: np.ndarray | None = None) -> dict:
    """Ten groups of rows by predicted probability, with the share where it came true."""
    order = np.argsort(predicted, kind="stable")
    bins = [b for b in np.array_split(order, 10) if len(b)]
    return {
        "predicted": [_average(predicted, weight, b) for b in bins],
        "observed": [_average(happened, weight, b) for b in bins],
        "rows": [len(b) for b in bins],
    }


def _class_curves(
    actual: np.ndarray,
    predicted: np.ndarray,
    classes: list[str],
    weight: np.ndarray | None = None,
    threshold: Any = None,
) -> dict:
    """How each of three or more classes does, which ones are mixed up, and if the certainty is right."""
    from sklearn.metrics import roc_auc_score

    chosen = core.chosen_class(predicted, threshold)
    matrix = core.confusion_matrix(actual, chosen, len(classes))
    much = matrix if weight is None else core.confusion_matrix(actual, chosen, len(classes), weight)
    per_class = []
    for i, name in enumerate(classes):
        rows, answers = int(matrix[i].sum()), int(matrix[:, i].sum())
        right, real, said = (v.item() for v in (much[i, i], much[i].sum(), much[:, i].sum()))
        per_class.append(
            {
                "class": name,
                "rows": rows,
                "predicted": answers,
                "precision": right / said if said else None,
                "recall": right / real if real else None,
                "f1": 2 * right / (real + said) if real + said else None,
                "roc_auc": float(roc_auc_score(actual == i, predicted[:, i], sample_weight=weight))
                if 0 < rows < len(actual)
                else None,
            }
        )
    return {
        "classes": per_class,
        "matrix": matrix.tolist(),
        "certainty": _calibration(predicted.max(axis=1), chosen == actual, weight),
    }


def _threshold_curve(
    actual: np.ndarray, predicted: np.ndarray, spec: dict, own: dict, weight: np.ndarray | None = None
) -> dict | None:
    """The chosen score for other thresholds."""
    if not core.uses_threshold(spec["metric"], spec):
        return None
    at, found = core.scores_by_threshold(
        actual, predicted, spec["metric"], spec, own, np.arange(1, 100) / 100, weight
    )
    return {
        "metric": spec["metric"],
        "threshold": at.tolist(),
        "score": [float(v) if np.isfinite(v) else None for v in found],
    }


def _level_curve(
    actual: np.ndarray, predicted: np.ndarray, spec: dict, weight: np.ndarray | None = None
) -> dict | None:
    """For a model that aims for a level instead of the average: how many real values stayed below it."""
    goal, level = core.goal_of(spec)
    if goal not in ("quantile", "absolute"):
        return None
    order = np.argsort(predicted, kind="stable")
    bins = [b for b in np.array_split(order, 10) if len(b)]
    below = actual <= predicted
    return {
        "aim": 0.5 if goal == "absolute" else level,
        "share": _average(below, weight),
        "predicted": [_average(predicted, weight, b) for b in bins],
        "below": [_average(below, weight, b) for b in bins],
        "rows": [len(b) for b in bins],
    }


def _steps(real: np.ndarray, most: int = 200) -> dict:
    """A survival curve to draw: the share for which it had not happened yet, from each moment on. `real` holds the
    time, whether it happened, and in a fourth column what ended it where that can be something else."""
    time, event = real[:, 0], real[:, 1]
    if real.shape[1] > 3 and (real[:, 3] > 1).any():
        moments, shares = core.shares_of(time, real[:, 3])
        share = 1 - shares[0]
    else:
        moments, share = core.watched_share(time, event)
    if len(moments) > most:
        keep = np.unique(np.linspace(0, len(moments) - 1, most).astype(int))
        moments, share = moments[keep], share[keep]
    half = np.flatnonzero(share <= 0.5)
    return {
        "rows": len(time),
        "events": int(event.sum()),
        "times": [0.0, *moments.tolist()],
        "share": [1.0, *share.tolist()],
        "until": float(time.max()),
        "median": float(moments[half[0]]) if len(half) else None,
    }


def _share_at(steps: dict, at: float) -> float:
    return steps["share"][int(np.searchsorted(steps["times"], at, side="right")) - 1]


def _survival_curves(actual: np.ndarray, predicted: np.ndarray, spec: dict) -> dict:
    """What happened beside what was said, for rows in order of their risk and for each moment."""
    time, event, times = actual[:, 0], actual[:, 1], np.array(spec["times"])
    order, events = np.argsort(predicted[:, 0], kind="stable"), int(event.sum())
    alike = np.ptp(predicted[:, 0]) == 0
    count = 1 if alike else 4 if events >= 80 else 3 if events >= 45 else 2
    groups = []
    for rows in np.array_split(order, count):
        said = predicted[rows][:, 2:].mean(axis=0)
        groups.append({**_steps(actual[rows]), "said": None if np.isnan(said).any() else said.tolist()})
    by = 1 - predicted[:, 1]
    parts = 0 if np.isnan(by).any() else 1 if alike else int(np.clip(events // 15, 2, 10))
    checks = []
    for rows in np.array_split(np.argsort(by, kind="stable"), max(parts, 1)) if parts else ():
        if time[rows].max() < times[0]:  # nobody in this part was watched for that long
            continue
        real = 1 - _share_at(_steps(actual[rows], 10**9), times[0])
        checks.append((float(by[rows].mean()), real, len(rows)))
    whole = _steps(actual, 10**9)
    plain = np.array([_share_at(whole, t) for t in times])
    same = np.column_stack([np.zeros(len(time)), np.tile(plain, (len(time), 1))])
    simple = {s["time"]: s["brier"] for s in core.scores_over_time(actual, same, spec["times"])}
    over = core.scores_over_time(actual, predicted, spec["times"])
    return {
        "groups": groups,
        "times": times[1:].tolist(),
        "at": float(times[0]),
        "calibration": dict(
            zip(("predicted", "observed", "rows"), map(list, zip(*checks, strict=True)), strict=True)
        )
        if checks
        else None,
        "over_time": [{**s, "simple": simple.get(s["time"])} for s in over],
        "everyone": _steps(actual),
    }


SHOWN_PLACES = 20


def _places(actual: np.ndarray, predicted: np.ndarray) -> dict | None:
    """In how many lists a right row is among the first 1, 2, 3 and more places, and how often that would be so if the
    rows of each list were shuffled."""
    lists = np.unique(actual.lists, return_inverse=True)[1]
    count, real = np.bincount(lists), np.asarray(actual)
    most, least = np.full(len(count), -np.inf), np.full(len(count), np.inf)
    np.maximum.at(most, lists, real)
    np.minimum.at(least, lists, real)
    best, known = real == most[lists], most > least
    if not known.any():
        return None
    first = np.full(len(count), np.inf)
    np.minimum.at(first, lists[best], core.places_in_lists(predicted, lists)[best])
    rows, right = count[known], np.bincount(lists[best], minlength=len(count))[known]
    share, chance, missed = [], [], np.ones(len(rows))
    for place in range(min(SHOWN_PLACES, int(rows.max()))):
        share.append(float(np.mean(first[known] <= place + 1)))
        left = rows - place  # rows not looked at yet
        missed *= np.where(left > 0, np.maximum(left - right, 0) / np.maximum(left, 1), 0.0)
        chance.append(float(1 - missed.mean()))
    return {"lists": len(rows), "rows": float(np.median(rows)), "share": share, "chance": chance}


def _curves(
    actual: np.ndarray, predicted: np.ndarray, spec: dict, own: dict, weight: np.ndarray | None = None
) -> dict:
    """Small, plot-ready summaries of the out-of-fold predictions."""
    if getattr(actual, "lists", None) is not None:
        places = _places(actual, predicted)
        return _curves(np.asarray(actual), predicted, spec, own, weight) | (
            {"places": places} if places else {}
        )
    if core.is_survival(spec):
        return _survival_curves(actual, predicted, spec)
    if core.is_multiclass(spec):
        return _class_curves(actual, predicted, spec["classes"], weight, spec["threshold"])
    if spec["task"] == "regression":
        rng = np.random.default_rng(0)
        rows = np.sort(rng.choice(len(actual), min(1500, len(actual)), replace=False))
        return {
            "residuals": {
                "predicted": predicted[rows].tolist(),
                "residual": (actual - predicted)[rows].tolist(),
            },
            "level": _level_curve(actual, predicted, spec, weight),
        }
    from sklearn.metrics import roc_curve

    false_rate, true_rate, _ = roc_curve(actual, predicted, sample_weight=weight)
    keep = np.unique(np.linspace(0, len(false_rate) - 1, min(100, len(false_rate))).astype(int))
    said_yes = predicted >= spec["threshold"]
    cells = {
        "true_negative": ~said_yes & (actual == 0),
        "false_positive": said_yes & (actual == 0),
        "false_negative": ~said_yes & (actual == 1),
        "true_positive": said_yes & (actual == 1),
    }
    shares = {} if weight is None else {k: float(weight[c].sum() / weight.sum()) for k, c in cells.items()}
    return {
        "roc": {
            "false_positive_rate": false_rate[keep].tolist(),
            "true_positive_rate": true_rate[keep].tolist(),
        },
        "calibration": _calibration(predicted, actual, weight),
        "confusion": {k: int(c.sum()) for k, c in cells.items()},
        **({"confusion_by_weight": shares} if shares else {}),
        "prevalence": _average(actual, weight),
        "handle": rare.curve(actual, predicted, spec["threshold"], weight),
        "thresholds": _threshold_curve(actual, predicted, spec, own, weight),
    }


READINGS_ASKED = 120_000_000  # one to four minutes on a small processor
EXPLAIN_SHARE = 0.1  # of a time limit, kept for what the best model relies on
EXPLAIN_LEAST = 1000  # rows
CLOSELY = 500  # columns that are shuffled several times; with more, the others are shuffled once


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
    seconds: float | None = None,
):
    """What the model relies on, measured on validation rows it was not trained on. With `seconds`, a first look at a
    few rows says how many can be used in that time, but never fewer than `EXPLAIN_LEAST`.

    A model that looks at more than `CLOSELY` columns has each of them shuffled once, and those that matter most then
    `repeats` times more. `once` says how many were shuffled only once."""
    spec, model = fitted["spec"], fitted["model"]
    _, valid = core.fold_masks(df[FOLD].to_numpy(), spec["split"])[-1]
    rng = np.random.default_rng(spec["seed"])
    chosen = np.flatnonzero(valid)
    if seconds is not None and len(chosen) > EXPLAIN_LEAST:
        few = df[rng.choice(chosen, EXPLAIN_LEAST, replace=False)]
        look, features = Answers(fitted, few), spec["features"]
        took = 0.0
        for name in features[:: max(1, len(features) // 5)]:  # some columns may not be used at all
            begun = time.perf_counter()
            look.with_other([few.select(name).reverse()] * repeats)
            took = max(took, time.perf_counter() - begun)
        # Linked columns are shuffled once more together, at most half as many times as there are columns.
        needs = 1.5 * min(len(features), CLOSELY + len(features) / repeats) * took
        rows = min(rows, max(EXPLAIN_LEAST, int(EXPLAIN_LEAST * seconds / max(needs, 1e-6))))
    if model["kind"] == "graph" and (lines := portable_network.lines_read(model["steps"])):
        # Each column is one more pass over all readings of each row, so many columns are measured on fewer rows.
        rows = min(rows, max(500, READINGS_ASKED // (lines * len(spec["features"]) * repeats)))
    if len(chosen) > rows:
        chosen = np.sort(rng.choice(chosen, rows, replace=False))
    sample, truth = df[chosen], actual[chosen]
    if metric in ("roc_auc", "pr_auc", "roc_auc_macro") and len(np.unique(truth)) < 2:
        metric = "log_loss"
    answers, much = Answers(fitted, sample), core.row_weights(sample, spec)

    def cost(predicted: np.ndarray, metric: str) -> float | None:
        """The score as something where less is better."""
        asked = {"only": metric, "own": own, "times": spec.get("times"), "weight": much}
        value = core.score_metrics(truth, predicted, spec["task"], threshold, **asked).get(metric)
        return None if value is None else core.loss(metric, value, spec)

    reference = cost(answers.usual, metric)
    if reference is None:  # these rows alone do not allow it
        metric = DEFAULT_METRIC[spec["task"]]
        reference = cost(answers.usual, metric)

    def shuffle(columns: list[str], repeats: int = repeats) -> dict:
        """How much worse the score gets when these columns are shuffled, all in the same new order."""
        orders = [rng.permutation(sample.height) for _ in range(repeats)]
        if not answers.reads(columns):
            return {"importance": 0.0, "sd": 0.0}
        found = answers.with_other([sample.select(columns)[order] for order in orders])
        losses = [value for predicted in found if (value := cost(predicted, metric)) is not None]
        worse = [value - reference for value in losses] or [0.0]
        return {"importance": float(np.mean(worse)), "sd": float(np.std(worse))}

    read = [f for f in spec["features"] if answers.reads([f])]
    first = {f: shuffle([f], 1) for f in read} if len(read) > CLOSELY else {}
    closely = {*sorted(first, key=lambda f: -first[f]["importance"])[:CLOSELY]}
    permutation = [
        {"feature": f, **(first[f] if f in first and f not in closely else shuffle([f]))}
        for f in spec["features"]
    ]
    permutation.sort(key=lambda r: -r["importance"])
    out = {"metric": metric, "rows": len(chosen), "permutation": permutation}
    if first:
        out["once"] = len(first) - len(closely)
    if spec["model"] != "baseline":
        # Shuffling one of two columns that say the same hides what both are worth: the other fills in.
        top = [p["feature"] for p in permutation[: cluster.MAX_COLUMNS]]
        groups = [{"features": names, **shuffle(names)} for names in cluster.linked(sample.select(top))]
        out["groups"] = sorted(groups, key=lambda g: -g["importance"])
    names = [
        n
        for s in fitted["prep"]
        for n in ([f"{s['name']} (pieces)"] * s["columns"] if s["kind"] == "pieces" else [])
        + core.prep_names([s])[s["columns"] if s["kind"] == "pieces" else 0 :]
    ]  # one of the columns made of pieces means nothing by itself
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
            if not name.endswith(" (pieces)")
        ]
        out["coefficients"] = sorted(found, key=lambda r: -abs(r["coefficient"]))[:200]
        out["scaled"] = _scaled(spec)
    else:
        pairs = [p for p in zip(names, model["coef"], strict=True) if not p[0].endswith(" (pieces)")]
        pairs.sort(key=lambda i: -abs(i[1]))
        out["coefficients"] = [{"term": n, "coefficient": c} for n, c in pairs[:200]]
        out["intercept"] = model["intercept"]
        out["scaled"] = _scaled(spec)
    return out


def _scaled(spec: dict) -> str | None:
    """How the numbers behind the coefficients were scaled, or nothing."""
    how = core.scale_of({**core.DEFAULT_PREP, **spec["prep"]})
    return None if how == "off" else how


# ---- reading runs


GROUP_NAMES = "names.json"  # beside a run or in a version: names that people gave to its groups


def get_run(store: Store, run_id: str | int) -> dict:
    run_id = f"{int(run_id):04d}" if str(run_id).isdigit() else str(run_id)
    path = store.path / "runs" / run_id / "run.json"
    if not run_id.isdigit() or not path.is_file():
        home = path.parent.parent
        last = sorted((f.parent.name for f in home.glob("*/run.json")), reverse=True)[:5]
        raise PipelineError(f"Run {run_id} not found. Newest runs: {', '.join(last) or 'none'}.", "not_found")
    run = scores.with_later(store, {"id": run_id, **read_json(path)})
    run["label"] = model_names.today(run["label"])
    for member in run.get("members") or []:
        member["label"] = model_names.today(member["label"])
    if (names := path.with_name(GROUP_NAMES)).is_file():
        for number, given in read_json(names).items():
            run["result"]["groups"][int(number) - 1] |= given
    return notes.with_note(store, run)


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


def _apart(mine: list[dict], other: list[dict], metric: str, spec: dict, strategy: str) -> dict:
    """How far two sets of fold scores are apart, with a range when the folds allow one."""
    from scipy import stats

    k, size = len(mine), abs if metric == "bias" else float  # a bias of -5 is as wrong as one of 5
    diffs = np.array([size(a[metric]) - size(b[metric]) for a, b in zip(mine, other, strict=True)])
    better = diffs > 0 if core.higher_is_better(metric, spec) else diffs < 0
    out: dict = {"difference": float(diffs.mean()), "better_folds": f"{int(better.sum())} of {k}"}
    if k > 1 and diffs.std(ddof=1) > 0 and strategy not in ("time", "horizon"):
        error = float(np.sqrt(diffs.var(ddof=1) * (1 / k + 1 / (k - 1))))
        margin = float(stats.t.ppf(0.975, k - 1)) * error
        out["interval"] = [out["difference"] - margin, out["difference"] + margin]
        out["clear"] = abs(out["difference"]) > margin
        out["p"] = float(2 * stats.t.sf(abs(out["difference"]) / error, k - 1))
    return out


def _among_many(rows: list[dict]) -> None:
    """With several runs beside one, some differ by chance alone. So a difference is only called clear when it still is
    after Holm's correction for all of them. `many` marks those that would be clear for two runs alone."""
    known = [r for r in rows if "p" in r]
    if len(known) < 2:
        return
    highest = 0.0
    for place, row in enumerate(sorted(known, key=lambda r: r["p"])):
        highest = max(highest, min(1.0, row["p"] * (len(known) - place)))
        row["p_among"] = highest
        if row["clear"] and highest > 0.05:
            row |= {"clear": False, "many": len(known)}


def compare(
    store: Store, run_ids: list[str | int], metric: str | None = None, matters: float | None = None
) -> dict:
    """Compare runs fold by fold. Runs on different splits are refused a ranking.

    With more than two runs, "clear" holds for all of them together (Holm). `matters` is the smallest difference that
    is worth something, in the unit of the score: a difference whose whole range is smaller is marked `small`.

    The interval uses the Nadeau-Bengio correction, because folds share training rows and are not independent.
    A run that won a search was chosen for its scores on these very folds, so its lead is never called clear.
    """
    runs = [get_model_run(store, r) for r in run_ids]
    if len(runs) < 2:
        raise PipelineError("Choose at least two runs to compare.")
    if matters is not None and not (np.isfinite(matters) and matters > 0):
        raise PipelineError("The smallest difference that matters has to be above 0.", "usage")
    metric = metric or runs[0]["metric"]
    first, rows = runs[0], []
    if not any(metric in r["summary"] for r in runs):
        scores.check_metric(metric, first["task"], first["spec"].get("classes"), scores.own_metrics(store))
        raise PipelineError(
            f"These runs do not have the score '{metric}' yet. Work it out with: ithax-ml metric score",
            "not_scored",
        )
    if said := scores.other_times(metric, [r for r in runs if metric in r["summary"]]):
        raise PipelineError(said, "other_times")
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
            **({"expected": run["honest"]["expected"]} if _expects(run, metric) else {}),
        }
        if run is not first and same and metric in run["summary"] and metric in first["summary"]:
            row |= _apart(run["folds"], first["folds"], metric, first["spec"], split["settings"]["strategy"])
            if matters and "interval" in row and max(map(abs, row["interval"])) < matters:
                row["small"] = True
            ahead = (row["difference"] > 0) == core.higher_is_better(metric, first["spec"])
            if row.get("clear") and len((run if ahead else first)["trials"]) > 1:
                row |= {"clear": False, "chosen_here": True}
        rows.append(row)
    _among_many(rows)
    message = None if comparable else "Not comparable: these runs were validated on different rows."
    return {
        "metric": metric,
        "higher_is_better": core.higher_is_better(metric, first["spec"]),
        "reference": first["id"],
        **({"matters": matters} if matters else {}),
        "comparable": comparable,
        "message": message,
        "runs": rows,
    }


def _expects(run: dict, metric: str) -> bool:
    """Whether the run knows what its best score is worth without luck."""
    return metric == run["metric"] and "expected" in run.get("honest", {})


def _fifths(values: pl.Series) -> tuple[pl.Series, dict[str, int]]:
    """A number cut into five parts of about the same size, named in plain words, and the order of those names."""
    codes, names = fifths(values)
    if names is None:
        return values.fill_nan(None).cast(pl.String), {}
    return pl.Series([*names, None], dtype=pl.String)[codes], {name: i for i, name in enumerate(names)}


def fifths(values: pl.Series) -> tuple[np.ndarray, list[str] | None]:
    """The part of each value, counted from 0 up, and the names of the parts. A blank gets the number after the last
    one. No names: nearly every value is the same."""
    from .stats import show

    known = values.fill_nan(None)
    ends = sorted({float(q) for q in (known.quantile(k / 5) for k in range(1, 5)) if q is not None})
    ends = [e for e in ends if e < known.max()]
    if not ends:
        return np.zeros(len(known), dtype=np.int64), None
    said = [show(e) for e in ends]
    if len(set(said)) < len(said):
        said = [repr(e) for e in ends]
    names = [
        f"up to {said[0]}",
        *(f"over {a} to {b}" for a, b in itertools.pairwise(said)),
        f"over {said[-1]}",
    ]
    at = np.searchsorted(ends, known.fill_null(0).to_numpy())  # a value on the edge belongs to the lower part
    return np.where(known.is_null().to_numpy(), len(names), at), names


def slices(store: Store, run_id: str | int, column: str, limit: int = 30) -> dict:
    """Validation scores for each value of a column, for example per hospital or per region. The score of the run gets
    a 95% range in each group and in all rows, in the same way as on the test rows. Without a range, `note` says why."""
    run = get_model_run(store, run_id)
    if run["task"] == "forecasting":
        raise PipelineError("A forecast has scores per series and per step instead: see its curves.", "usage")
    oof = store_files.read(store.path / "runs" / run["id"] / "oof")
    dev = store_files.scan(tables.split_file(store, run["split"], "dev"))
    if column not in dev.collect_schema():
        raise PipelineError(f"No column named '{column}'.", "column_missing")
    how = get_split(store, run["split"])["settings"]
    apart = [how["group"]] if isinstance(how.get("group"), str) else list(how.get("group") or [])
    apart = apart if how["strategy"] == "group" else [how["time"]] if how["strategy"] == "time" else []
    asked = dev.select(ROW, pl.col(column).alias("__value"), *apart).collect()  # it may be called "predicted"
    rows_of = oof.select(ROW).join(asked, on=ROW, how="left", maintain_order="left")
    values = rows_of["__value"]
    order = None
    if values.dtype.is_float() or (values.dtype.is_numeric() and values.n_unique() > limit):
        values, order = _fifths(values)
    spec = run["spec"]
    actual, predicted = scores.from_oof(oof, spec)
    weight = core.row_weights(oof, {"weight": "weight" if spec.get("weight") else None})
    # The user's own Python only runs in a job, not while a page waits for an answer.
    shown = {n: m for n, m in (spec.get("metrics") or {}).items() if m["kind"] != "python"}
    own = scores.scorers(store, {**spec, "metrics": shown})
    metric = run["metric"]
    if metric in (spec.get("metrics") or {}) and metric not in shown:
        metric = DEFAULT_METRIC[run["task"]]
    places = pl.DataFrame({"value": values, "at": range(len(values))})
    if counted.least(store):  # then only groups of enough people are scored
        rows = (
            pl.concat([places, oof.select(ROW)], how="horizontal")
            .lazy()
            .join(dev.drop("value", "at", strict=False), on=ROW)
        )
        places = (
            counted.enough(store, run["table"], rows, ["value"]).select("value", "at").sort("at").collect()
        )
    groups = places.group_by("value", maintain_order=True).agg("at", pl.len().alias("rows"))
    out = []
    # A range takes 20 scores of its rows. The large groups, which need it least, do without when that takes long.
    sizes = sorted([*groups["rows"].to_list(), len(actual)])
    most = max(
        [n for n, so_far in zip(sizes, itertools.accumulate(sizes), strict=True) if so_far <= RANGED],
        default=0,
    )
    ranged = (metric, spec, rows_of, how, actual, predicted, weight, own, most)
    whole = _slice_range(*ranged)
    groups = groups.sort("rows", descending=True)
    if order:  # five ranges of a number are read from low to high
        groups = groups.sort(pl.col("value").replace_strict(order, default=len(order), return_dtype=pl.Int64))
    for value, at, rows in groups.head(limit).iter_rows():
        asked = {"own": own, "times": spec.get("times"), "weight": None if weight is None else weight[at]}
        found = core.score_metrics(actual[at], predicted[at], run["task"], spec["threshold"], **asked)
        near = _slice_range(*ranged, np.asarray(at))
        out.append(
            {"value": "(missing)" if value is None else str(value), "rows": rows, **found, "range": near}
        )
    return {"column": column, "metric": metric, "groups": out, "total_groups": groups.height, "all": whole}


RANGED = 2_000_000  # rows of all groups together that get a range


def _slice_range(
    metric: str,
    spec: dict,
    rows: pl.DataFrame,
    how: dict,
    actual: np.ndarray,
    predicted: np.ndarray,
    weight: np.ndarray | None,
    own: dict,
    most: int,
    at: np.ndarray | None = None,
) -> dict:
    """The score of some validation rows with its 95% range, or with a `note` where there is none."""
    if at is not None:
        rows, actual, predicted = rows[at], actual[at], predicted[at]
        weight = None if weight is None else weight[at]
    asked = {"only": metric, "own": own, "times": spec.get("times")}

    def score(use: np.ndarray) -> list[float | None]:
        with contextlib.suppress(ValueError):  # these rows hold one outcome only
            much = None if weight is None else weight[use]
            found = core.score_metrics(
                actual[use], predicted[use], spec["task"], spec["threshold"], **asked, weight=much
            )
            return [found.get(metric)]
        return [None]

    out: dict = {"score": score(np.arange(len(actual)))[0], "low": None, "high": None, "note": ""}
    if rows.height > most:
        return out | {"note": "Not worked out: with so many rows, chance hardly plays a role."}
    kind, block = core.test_blocks(rows, how, weight, metric, actual)
    if out["score"] is None:
        out["note"] = "This score cannot be worked out here."
    elif metric in core.NO_RANGE:
        out["note"] = "This score hangs on a few rows, so no range is known."
    elif block is None:
        least = f"{core.BLOCKS} {kind}" if kind in ("groups", "lists") else f"{core.LEAST_ROWS} rows"
        out["note"] = f"Too few for a range: that needs {least}."
    else:
        found = core.leave_out(score, block)[0]
        known = "low" in found
        found, note = core.checked_range(found, metric, spec, actual, predicted, weight, kind)
        if "low" in found:
            out["low"], out["high"] = _within(metric, spec, found["low"], found["high"])
            out["note"] = shaky(spec, metric, actual, predicted, weight, note).replace(
                " of the test rows", ""
            )
        elif known:
            out["note"] = note
        else:
            out["note"] = "Without some of the rows this score cannot be worked out, so no range is known."
    return out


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
        entry |= {"shares": split["shares"]} if split.get("shares") else {}
        entry |= {"kept": split["kept"]} if split.get("kept") else {}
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
        entry |= {"totals": found["totals"]} if found["totals"] else {}
        entry |= {"levels": found["levels"]} if "levels" in found else {}
        predicted = None
    else:
        test = store_files.read(tables.split_file(store, run["split"], "test"))
        predicted, _ = core.predict_pipeline(fitted, test)
        actual = core.real_values(test, {**spec, "log_target": False})
        rows, asked = test.height, {"own": own, "times": spec.get("times")}
        much = core.row_weights(test, spec)
        if spec["task"] == "classification" and (around := fitted.get("around")):
            likely = core.likely_classes(predicted, around, spec["threshold"])
            held = likely[np.arange(len(actual)), np.asarray(actual).astype(int)].astype(np.float64)
            entry["held_range"] = {
                **{"share": around["share"], "rows": len(held)},
                "held": float(np.average(held, weights=much)),
            }
        if (ends := core.range_of(fitted, test)) is not None:
            entry["held_range"] = {
                "share": fitted["model"]["loss"]["share"],
                **core.held_in(actual, ends, predicted, much),
            }
        result = core.score_metrics(actual, predicted, spec["task"], spec["threshold"], **asked, weight=much)
        if much is not None:
            entry["effective"] = round(core.effective_rows(much), 1)
            with contextlib.suppress(PipelineError):
                entry["unweighted"] = core.score_metrics(
                    actual, predicted, spec["task"], spec["threshold"], **asked
                )
    entry |= {
        "rows": rows,
        "scores": result,
        "validation": {m: v["mean"] for m, v in run["summary"].items()},
    }
    with contextlib.suppress(PipelineError):  # the score itself must not get lost for it
        entry["simple"], guess = _simple_answers(store, run, split, own)
        if guesses := _guesses(spec, entry["simple"]):
            entry["simple_guess"] = guesses
        entry["range"] = (
            _one_window(run, entry)
            if guess is None
            else _ranged(run, spec, split, entry, test, predicted, guess, own)
        )
        if same := (entry.get("unweighted") or {}).get(run["metric"]):
            entry["range"]["words"] += (
                f" With every row counted the same it would be {short_number(same)}. The {rows:,} test rows are about as "
                f"precise as {entry['effective']:,.0f} equal ones."
            )
    if run["split"] in store.manifest().get("released", []):
        entry["warning"] = (
            "These test rows were open to everybody for a while, because the purpose of the project was changed to "
            "analysis after they were set aside. The score is only fair if nobody used what they saw."
        )
    if earlier:
        entry["warning"] = (
            f"Test rows from this file were already used {len(earlier)} time(s) in this project. "
            "Picking a model by its test score makes that score too optimistic."
        )
    with file_lock(lock):
        write_json(path, [entry if e == opened else e for e in _evaluations(store)])
    return entry


def simple_on_test(store: Store, run: dict, split: dict, own: dict | None = None) -> dict[str, float]:
    """What the simple guess scores on the same test rows: the average, one curve for all or an earlier season, learned
    from the rows to learn from. Only for a run that has already been scored on them, so it opens nothing new."""
    return _simple_answers(store, run, split, own)[0]


def _simple_answers(store: Store, run: dict, split: dict, own: dict | None) -> tuple[dict, dict | None]:
    """The scores of the simple guess on the test rows, and its answers there. A forecast has one window to compare."""
    own = scores.scorers(store, run["spec"], run["id"]) if own is None else own
    spec = _simple_spec(run["spec"])
    if spec["task"] == "forecasting":
        return forecasting.test_simple(
            store, split, {**spec, **forecasting.plain(forecasting.guess_of(run))}, own
        ), None
    wanted = [FOLD, *core.answer_columns(spec), *_weight_column(spec)]
    dev = store_files.read(tables.split_file(store, split["id"], "dev"), wanted)
    test = store_files.read(tables.split_file(store, split["id"], "test"), wanted[1:])
    fitted = core.fit_pipeline(dev, spec)
    if pick := chooser(run.get("threshold_rule"), run["metric"], spec, own):
        spec["threshold"] = pick(
            core.real_values(dev, spec), core.predict_pipeline(fitted, dev)[0], core.row_weights(dev, spec)
        )
    elif run.get("threshold_rule") == "weights":  # they are about the model, not about the average
        spec["threshold"] = 0.5
    said, actual = core.predict_pipeline(fitted, test)[0], core.real_values(test, spec)
    asked = {"own": own, "times": spec.get("times"), "weight": core.row_weights(test, spec)}
    found = core.score_metrics(actual, said, spec["task"], spec["threshold"], **asked)
    if spec["task"] in ("regression", "classification"):
        known, much = core.real_values(dev, spec), core.row_weights(dev, spec)
        for metric in _guessed(spec, found):
            if (value := single_answer(metric, spec, own, known, much)) is not None:
                one = _for_all(value, test.height)
                found |= _only(metric, actual, one, asked["weight"], spec, own)
                said = one if metric == run["metric"] else said
    return found, {"answers": said, "threshold": spec["threshold"]}


def simplest(run: dict, way: str | None = None) -> str:
    """What the simple guess is, in the words of the task. `run` can be a spec too. `way`: see `GUESSES`."""
    if run["task"] == "forecasting":
        return forecasting.guess_of(run)["label"]
    if run["task"] == "survival":
        return "the same curve for every row"
    ways = {
        "middle": "the middle value",
        "best": "the best single number",
        "answer": "the best single answer",
    }
    return ways.get(way or "", "the average")


def _one_window(run: dict, entry: dict) -> dict:
    """A forecast is tested on one stretch of time. There is nothing to leave out, so only the better one is named."""
    metric = run["metric"]
    score, guess = entry["scores"].get(metric), entry["simple"].get(metric)
    out = _no_range(metric, score, guess, "There is one stretch of time to test on, so no range is known.")
    out["verdict"] = _plain_verdict(run, score, guess)
    return {**out, "words": range_words(run, out)}


def _no_range(metric: str, score: float | None, guess: float | None, note: str) -> dict:
    out = {"metric": metric, "score": score, "low": None, "high": None, "simple": guess}
    out["difference"] = None if score is None or guess is None else score - guess
    return out | {
        "difference_low": None,
        "difference_high": None,
        "verdict": "unclear",
        "note": note,
        "blocks": None,
    }


def _plain_verdict(run: dict, score: float | None, guess: float | None) -> str:
    if score is None:
        return "unclear"
    if guess is None:  # such as precision, for a guess that never says yes
        return "passed"
    ours, theirs = (core.loss(run["metric"], s, run["spec"]) for s in (score, guess))
    return "passed" if ours < theirs else "failed"


def _ranged(
    run: dict,
    spec: dict,
    split: dict,
    entry: dict,
    test: pl.DataFrame,
    said: np.ndarray,
    guess: dict,
    own: dict,
) -> dict:
    """The score on the test rows with a 95% range, and the same for its distance from the simple guess."""
    metric, plain = run["metric"], {**spec, "log_target": False}
    actual = core.real_values(test, plain)
    score, simple = entry["scores"].get(metric), entry["simple"].get(metric)
    out = _no_range(metric, score, simple, "")
    if way := entry.get("simple_guess", {}).get(metric):
        out["guess"] = way
    weight = core.row_weights(test, spec)
    kind, block = core.test_blocks(test, split["settings"], weight, metric, actual)
    if score is None:
        note = f"{score_words(metric, spec)} cannot be worked out on the test rows."
    elif metric in core.NO_RANGE:
        out["verdict"] = _plain_verdict(run, score, simple)
        note = "This score hangs on a few rows, so no range is known."
    elif block is None:
        least = f"{core.BLOCKS} {kind}" if kind in ("groups", "lists") else f"{core.LEAST_ROWS} rows"
        least += "" if weight is None or kind in ("groups", "lists") else " of equal weight"
        note = f"The test rows are too few for a range: that needs {least}."
    else:
        out["blocks"] = kind
        asked = {"only": metric, "own": own, "times": spec.get("times")}

        def both(use: np.ndarray) -> list[float | None]:
            with contextlib.suppress(ValueError):  # these rows hold one outcome only
                much = None if weight is None else weight[use]
                mine, theirs = (
                    core.score_metrics(actual[use], a[use], spec["task"], at, **asked, weight=much).get(
                        metric
                    )
                    for a, at in ((said, spec["threshold"]), (guess["answers"], guess["threshold"]))
                )
                if mine is not None:
                    worse = (
                        None
                        if theirs is None
                        else core.loss(metric, mine, spec) - core.loss(metric, theirs, spec)
                    )
                    return [mine, worse]
            return [None, None]

        whole, against = core.leave_out(both, block)
        plainly = whole
        whole, note = core.checked_range(whole, metric, spec, actual, said, weight, kind)
        if "low" in plainly and "low" not in whole:
            out["verdict"] = _plain_verdict(run, score, simple)
        elif "low" not in whole:
            note = "Without some of the rows this score cannot be worked out, so no range is known."
        else:
            note = shaky(spec, metric, actual, said, weight, note)
            out["low"], out["high"] = _within(metric, spec, whole["low"], whole["high"])
            if simple is None:
                out["verdict"] = "passed"
            elif "low" in against:
                low, high = against["low"], against["high"]
                if whole.get("few"):  # leaving rows out says too little about the distance as well
                    ends = [
                        core.loss(metric, whole[k], spec) - core.loss(metric, simple, spec)
                        for k in ("low", "high")
                    ]
                    low, high = min(low, *ends), max(high, *ends)
                out["verdict"] = "passed" if high < 0 else "failed" if low >= 0 else "unclear"
                turned = core.higher_is_better(metric, spec)
                out["difference"] = -against["score"] if turned else against["score"]
                out["difference_low"], out["difference_high"] = (-high, -low) if turned else (low, high)
            out["far"] = _far(run, whole)
    return {**out, "note": note, "words": range_words(run, {**out, "note": note})}


def _within(metric: str, spec: dict, low: float, high: float) -> tuple[float, float]:
    """A range does not go where the score cannot."""
    if metric in (spec.get("metrics") or {}):
        return low, high
    if core.higher_is_better(metric, spec):
        return low if metric in ("r2", "mcc", "kappa") else max(low, 0.0), min(high, 1.0)
    return max(low, 0.0), high


def shaky(
    spec: dict,
    metric: str,
    actual: np.ndarray,
    said: np.ndarray,
    weight: np.ndarray | None = None,
    known: str = "",
) -> str:
    """Why the range may be too narrow, or nothing. `known` is what `checked_range` said already."""
    if weight is not None and (much := core.effective_rows(weight)) < len(weight) / 5:
        return (
            f"The weights are very uneven: these rows tell about as much as {much:,.0f} equal ones, so the real range "
            "is wider."
        )
    if known:
        return known
    if spec["task"] == "classification" and not core.is_multiclass(spec):
        yes = int(np.sum(actual == 1))
        flagged = int(np.sum(said >= spec["threshold"]))
        if metric == "precision" and flagged < core.LEAST_ROWS <= yes:
            return f"Only {flagged} of the test rows are flagged as {spec['classes'][1]}, so the real range is wider."
        if yes < core.LEAST_ROWS:
            return f"Only {yes} of the test rows {'is' if yes == 1 else 'are'} {spec['classes'][1]}, so the real range is wider."
    if spec["task"] == "regression" and metric in ("rmse", "r2"):
        gaps = np.sort((actual - said) ** 2 * (1.0 if weight is None else weight))[::-1]
        if gaps[: max(1, len(gaps) // 100)].sum() > gaps.sum() / 2:
            return "A hundredth of the rows makes more than half of the error, so the real range is wider."
    return ""


def _far(run: dict, whole: dict) -> bool:
    """Whether the test score is further from validation than chance explains. Both are uncertain."""
    from scipy.stats import t

    metric, folds = run["metric"], len(run["folds"])
    fold = run["summary"][metric]
    if metric not in run["summary"] or folds < 2:
        return False
    # The side that points to validation counts: a share near 1 has far more room below than above.
    side = whole["high"] - whole["score"] if fold["mean"] > whole["score"] else whole["score"] - whole["low"]
    test = side / t.ppf(0.975, core.BLOCKS - 1)
    known = fold["sd"] / np.sqrt(folds)
    both = test**2 + known**2
    if not both:
        return bool(whole["score"] != fold["mean"])
    freedom = both**2 / (test**4 / (core.BLOCKS - 1) + known**4 / (folds - 1))
    return bool(abs(whole["score"] - fold["mean"]) > t.ppf(0.975, freedom) * np.sqrt(both))


def range_words(run: dict, found: dict) -> str:
    """The result of the test in one or two sentences, the same on every page and in every command."""
    metric, spec = run["metric"], run["spec"]
    named, simple = score_words(metric, spec), simplest(run, found.get("guess"))
    named = named[0].upper() + named[1:]
    if found["score"] is None:
        return found["note"]
    said = f"{named} on the test rows: {short_number(found['score'])}"
    if found["low"] is not None:
        said += f", between {short_number(found['low'])} and {short_number(found['high'])} (95% range)"
    said += f". {simple[0].upper()}{simple[1:]}: {'none' if found['simple'] is None else short_number(found['simple'])}. "
    clear = found["low"] is not None and found["simple"] is not None
    if found["verdict"] == "unclear":
        said += "Whether the model is better is unclear."
    elif found["verdict"] == "passed":
        # Without a range nobody can tell it from luck.
        stretch = "one stretch of time" if run["task"] == "forecasting" else "one set of rows"
        side = "Higher" if core.higher_is_better(metric, spec) else "Lower"
        said += "Clearly better." if clear else f"{side} on this {stretch}, which can be luck."
    else:
        said += "Not better."
    if found.get("far"):
        said += (
            f" Validation is far from the test: it said {short_number(run['summary'][metric]['mean'])}. The test rows "
            "differ from the others, or an input knows the answer, or it is chance, as in 1 of 20 tests."
        )
    return f"{said} {found['note']}".strip()


def short_number(value: float) -> str:
    return f"{value:,.0f}" if abs(value) >= 1000 else f"{value:.3g}"


# ---- evidence


def environment() -> dict:
    from . import __version__

    names = [
        "polars",
        "numpy",
        "scikit-learn",
        "lightgbm",
        "xgboost",
        "catboost",
        "optuna",
        "torch",
        "scipy",
        "threadpoolctl",
    ]
    versions = {"lowcodeml": __version__}  # the name that older runs have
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
