"""Watching a model in use: what it is asked, what it answers, and how right it was once outcomes are known.

Every program that answers with a model (the HTTP service, a stream, a scored file) can keep a record in one
folder per model version. Each program writes its own files, so they never wait for each other:

- `counts-<day>-<writer>.json`: per input column and for the answer, how many values fell into each part of
  the training shape. No values of new rows are stored.
- `answers-<day>-<writer>.jsonl`: the answer per row, under a checksum of the row's id that needs a secret
  (`record_keys`).
- `outcomes-<time><writer>.jsonl`: what really happened, under the same checksums. A service writes one file a day.

The same row can be asked about again, such as every customer each month. Each answer then waits for an outcome of its
own: see `_meant`.

Days are in UTC.
"""

from __future__ import annotations

import contextlib
import copy
import io
import json
import os
import re
import shutil
import sys
import threading
import time
import uuid
from collections.abc import Iterable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import numpy as np
import polars as pl

from . import data as tables
from . import late, not_in_data, record_keys, registry, versions
from . import portable as core
from . import portable_forecast as pf
from .portable import ROW, PipelineError
from .project import Store, keep_out_of_git, now, read_json, replace, write_json
from .scoring import Scorer

FLUSH_SECONDS = 10.0
FLUSH_ROWS = 5000
MOST_WAITING = 500_000  # rows held in memory when the disk cannot keep up
MIN_KNOWN = 30  # outcomes needed before a period gets a score
MOST_PERIODS = 60
SETTLED = 600.0  # seconds after which nobody writes to a file of an earlier version of the app any more
SCORED_ROWS = 20_000  # rows per period behind a score; more would not change what the chart shows
EVERY = ("day", "week", "month")
COMPLETE = 0.95  # share of the outcomes that must be known before a period can be called as good as expected
ARRIVE = {
    "all": "for every row, sooner or later",
    "random": "for rows that were picked at random",
    "some": "only for some rows, which are not like the others",
}
SILENCE = {"ask": "ask", "no": "it did not happen", "unknown": "not known"}
USUAL = {"arrive": "all", "silence": "ask", "after": 30}  # and `keep`, the days until a record is deleted
FILES = re.compile(r"(counts-\d{4}-\d\d-\d\d-\w+\.json|(answers-\d{4}-\d\d-\d\d|outcomes)-\w+\.jsonl)")
LINE = {
    "k": pl.String,
    "at": pl.String,
    "t": pl.Float64,
    "a": pl.String,
    "w": pl.Float64,  # what the row counts
    "g": pl.String,  # the list whose rows are compared with each other
    "l": pl.Float64,  # the two ends of the range around a number
    "u": pl.Float64,
    # For the time until something happens, where `a` of an outcome is that time:
    "e": pl.Float64,  # what ended it: 1 is the event of the model, 0 nothing yet
    "h": pl.Float64,  # how far ahead the chance of a row already under way looks
    "s": pl.Float64,  # how long that row had been there when it was asked about
    # For an outcome, the day of the question that it answers. Blank text: the row was asked about on several days, and
    # nobody said which one is meant.
    "o": pl.String,
    "x": pl.String,  # which expected categories without training rows it has: their places in `not_in_data.places`
}
MANY_FILES = 50  # outcomes in more files than this are put together, one file for each finished day
ASKED_AGAIN = (
    "the same id was asked about on several days, and nobody said which day is meant. Say it with the day of the "
    "question (a date, or a column with dates), or use another id for each question, such as customer and month"
)


def clock() -> float:
    return time.time()


def live_folder(model: Path, folder: str | Path | None = None) -> Path:
    """Where the record of a model lives: in its project, or in `folder` for a model without a project."""
    if folder:
        return Path(folder)
    model = model.resolve()
    if model.is_dir() and model.parent.parent.name == "models" and model.name.isdigit():
        return model.parents[2] / "live" / model.parent.name / model.name
    raise PipelineError(
        "This model is not in a project, so say where to keep the record of its use: --watch FOLDER.", "usage"
    )


def _open_folder(folder: Path, scorer: Scorer) -> None:
    """One folder holds the record of one model. Mixing two would compare rows with the wrong training data."""
    folder.mkdir(parents=True, exist_ok=True)
    if project := record_keys.project_of(folder):
        keep_out_of_git(project)
    mark = folder / "model.json"
    if not mark.is_file():
        write_json(mark, {"model": scorer.name, "sha256": scorer.sha256, "sealed": True})
        return
    known = read_json(mark)
    if known["sha256"] != scorer.sha256:
        raise PipelineError(f"{folder} holds the record of another model. Choose another folder.", "usage")
    if not known.get("sealed"):
        with contextlib.suppress(OSError):  # a full disk: the next program that opens it does this
            if _seal(folder):
                write_json(mark, {**known, "sealed": True})


def _seal(folder: Path) -> bool:
    """Give the lines from before there was a secret their secret. False while another program may still write some."""
    secret, done = record_keys.of(folder)[0], True
    for path in [*_files(folder, "answers"), *_files(folder, "outcomes")]:
        lines = _read(path)
        if not lines.height or (lines["k"].str.len_chars() > record_keys.PLAIN).all():
            continue
        if time.time() - path.stat().st_mtime < SETTLED:
            done = False
            continue
        lines = lines.with_columns(record_keys.sealed(lines["k"], secret))
        part = path.with_name(f".{path.name}.part")
        said = [c for c in lines.columns if c in ("k", "at", "t", "a") or lines[c].count()]
        part.write_bytes(lines.select(said).write_ndjson().encode())
        replace(part, path)
    return done


# Kinds of models whose answers cannot be compared with what really happened, row by row, and why.
_NO_TARGET = "Groups and unusual rows have no real outcome to compare with."
NO_OUTCOMES = {
    **dict.fromkeys(core.PATTERN_TASKS, _NO_TARGET),
}


def no_outcomes(spec: dict) -> str | None:
    """Why the answers of a model cannot be compared with what really happened. None for all others."""
    return late.RISK_ONLY if core.no_chances(spec) else NO_OUTCOMES.get(spec["task"])


class Recorder:
    """Keeps the record while a model is in use. `add` only sets rows aside; a thread of its own counts and
    writes them, so answers do not wait. A crash loses the last seconds of the record."""

    def __init__(self, scorer: Scorer, baseline: dict, folder: str | Path):
        self.folder, self.scorer, self.baseline = Path(folder), scorer, baseline
        _open_folder(self.folder, scorer)
        self.id = scorer.spec.get("id")
        self.writer, self.errors = uuid.uuid4().hex[:12], 0
        self._waiting: list[tuple] = []
        self._rows = self._missed = 0
        self._days: dict[str, dict] = {}
        self._cleared = ""  # the day on which old days were deleted last
        self._lock, self._writing = threading.Lock(), threading.Lock()
        self._wake, self._ended = threading.Event(), False
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    @property
    def needs_keys(self) -> bool:
        """Without an id column, each answer needs a key of its own to find its outcome later."""
        return self.id is None and not self.scorer.forecasts and not no_outcomes(self.scorer.spec)

    def add(self, rows: pl.DataFrame, result: pl.DataFrame, keys: list[str] | None = None) -> None:
        """`rows` as they came, and the predictions with `output="both"`."""
        with self._lock:
            if self._rows and self._rows + rows.height > MOST_WAITING:
                self._missed += rows.height
                return
            self._waiting.append((clock(), rows, result, keys))
            self._rows += rows.height
            full = self._rows >= FLUSH_ROWS
        if full:
            self._wake.set()

    def _run(self) -> None:
        while not self._ended:
            self._wake.wait(FLUSH_SECONDS)
            self._wake.clear()
            self.flush()

    def flush(self) -> None:
        """Write what is waiting. A full disk must not stop the model from answering."""
        with self._writing:
            with self._lock:
                waiting, self._waiting, self._rows = self._waiting, [], 0
                missed, self._missed = self._missed, 0
            by_day: dict[str, list] = {}
            for item in waiting:
                by_day.setdefault(datetime.fromtimestamp(item[0], UTC).date().isoformat(), []).append(item)
            if missed:
                by_day.setdefault(datetime.now(UTC).date().isoformat(), [])
            try:
                for day, items in by_day.items():
                    self._write(day, items, missed)
                    missed = 0
                self._forget_old()
            except Exception as error:
                self.errors += 1
                if self.errors == 1:
                    print(f"The record of live use could not be written: {error}", file=sys.stderr)

    def close(self) -> None:
        self._ended = True
        self._wake.set()
        self._thread.join()
        self.flush()

    def __enter__(self) -> Recorder:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def _write(self, day: str, items: list, missed: int) -> None:
        _open_folder(self.folder, self.scorer)  # it may have been deleted to free up space
        self._days = {k: v for k, v in self._days.items() if k >= day}  # earlier days are complete
        total = self._days.setdefault(day, {"rows": 0, "missed": 0, "columns": {}, "answer": {}})
        total["missed"] += missed
        lines = []
        for stamp, rows, result, keys in items:
            total["rows"] += rows.height
            with_away = not_in_data.found_in(self.scorer, rows)
            for place, away in with_away.items():
                total.setdefault("expected", {}).setdefault(place, 0)
                total["expected"][place] += int(away.sum())
            lines.append(self._answers(day, stamp, result, keys, rows, with_away))
        if items and not self.scorer.forecasts:  # dates and values of a history always move on
            raw = pl.concat([core.typed_inputs(i[1].lazy(), self.scorer.spec).collect() for i in items])
            if set(self.baseline["columns"]) - set(raw.columns):  # not in models from before this was kept
                raw = registry.as_read(raw, self.scorer.spec)
            weight = None
            if any(core.WEIGHT in i[1].columns for i in items):
                parts = [
                    i[1][core.WEIGHT] if core.WEIGHT in i[1].columns else np.ones(i[1].height) for i in items
                ]
                weight = np.concatenate(parts)
            for column, shape in self.baseline["columns"].items():
                if column != self.id:
                    _add_up(total["columns"], column, registry.count_shape(shape, raw[column], weight))
            answers = pl.concat([self._answer(i[2]) for i in items])
            if self.scorer.spec.get("handle"):  # somebody planned for so many rows
                said = (answers >= self.scorer.spec["threshold"]).to_numpy()
                said = int(said.sum()) if weight is None else float(weight[said].sum())
                total["yes"] = total.get("yes", 0) + said
            for name in ("prediction", "prediction_final"):
                if name in self.baseline:
                    _add_up(total["answer"], name, registry.count_shape(self.baseline[name], answers, weight))
        kept = [part for part in lines if part is not None]
        if kept:
            _append(
                self.folder / f"answers-{day}-{self.writer}.jsonl", pl.concat(kept).write_ndjson().encode()
            )
        write_json(self.folder / f"counts-{day}-{self.writer}.json", total)

    def _forget_old(self) -> None:
        """At the start and with each new day, also when nobody asks: the oldest days go, for all versions."""
        if (today := _day(clock())) != self._cleared:
            if project := record_keys.project_of(self.folder):
                forget_old(Store(project))
            self._cleared = today

    def _answer(self, result: pl.DataFrame) -> pl.Series:
        """The answer in the form that drift counts: a number, or a label for three or more classes and groups."""
        spec = self.scorer.spec
        target = spec["target"]
        if spec["task"] == "clustering":
            return result[target].cast(pl.String).alias("a")
        if spec["task"] == "anomaly":
            return result[:, -1].cast(pl.Float64).alias("a")
        if core.is_survival(spec):
            return result[core.survival_columns(spec)["risk"]].log().alias("a")
        if spec["task"] == "classification":
            if core.is_multiclass(spec):
                return result[target].cast(pl.String).alias("a")
            return result[f"{target}_probability"].alias("a")
        return result[target].cast(pl.Float64).alias("a")

    def _answers(
        self,
        day: str,
        stamp: float,
        result: pl.DataFrame,
        keys: list[str] | None,
        rows: pl.DataFrame,
        away: dict[str, np.ndarray],
    ):
        spec = self.scorer.spec
        if no_outcomes(spec):  # there is no outcome to wait for
            return None
        at = pl.Series("at", [day] * result.height, dtype=pl.String)
        if self.scorer.forecasts:
            settings = spec["split"]
            when = result[settings["time"]]
            group = result[settings["group"]] if settings.get("group") else None
            names = _forecast_keys(pf.period_numbers(when, settings), group, spec["target"])
            if when.dtype.is_temporal():
                at = when.dt.date().cast(pl.String).alias("at")
        elif self.id:
            names = result[self.id]
        elif keys:
            names = pl.Series(keys)
        else:
            return None
        found = pl.DataFrame(
            {"a": self._answer(result).cast(pl.String), "at": at, "k": names.cast(pl.String)}
        )
        more = []
        if away and not self.scorer.forecasts:
            which = [pl.when(pl.Series(a)).then(pl.lit(place)) for place, a in away.items()]
            found, more = found.with_columns(x=pl.concat_str(which, separator=",", ignore_nulls=True)), ["x"]
            found = found.with_columns(x=pl.when(pl.col("x") != "").then("x"))
        if core.is_survival(spec):  # the chance is what can be compared, not the risk
            found = found.with_columns(a=result[core.survival_columns(spec)["chance"]].cast(pl.String))
            if asked := self.scorer.under_way:
                since = rows[asked["since"]].cast(pl.Float64, strict=False)
                found = found.with_columns(h=pl.lit(float(asked["ahead"])), s=since)
                more = [*more, "h", "s"]
            found = found.filter(pl.col("a").is_not_null())
        if core.WEIGHT in rows.columns:
            found, more = found.with_columns(w=rows[core.WEIGHT]), [*more, "w"]
        if spec.get("within") and not core.is_survival(spec):
            lists = core.alike(rows, core.as_names(spec["within"]))
            lists = record_keys.sealed(record_keys.plain(lists), record_keys.of(self.folder)[0])
            found, more = found.with_columns(g=lists), [*more, "g"]
        if "around" in self.scorer.fitted and spec["task"] == "regression":
            low, high = (result[c] for c in core.range_columns(spec))
            found, more = found.with_columns(l=low, u=high), [*more, "l", "u"]
        found = found.filter(pl.col("k").is_not_null())
        keys = record_keys.sealed(record_keys.plain(found["k"]), record_keys.of(self.folder)[0])
        return found.select(keys, "at", pl.lit(stamp).alias("t"), "a", *more)


def _forecast_keys(numbers: np.ndarray, group: pl.Series | None, target: str) -> pl.Series:
    names = group.to_list() if group is not None else [target] * len(numbers)
    return pl.Series([f"{n}|{name}" for n, name in zip(numbers, names, strict=True)], dtype=pl.String)


def _add_up(total: dict, name: str, new: dict) -> None:
    new.pop("others", None)  # values of new rows stay out of the record
    old = total.get(name)
    if old is None:
        total[name] = new
        return
    old["rows"] += new["rows"]
    old["missing"] += new["missing"]
    if "expected" in new:
        old["expected"] = old.get("expected", 0) + new["expected"]
    if "counts" in new:
        old["counts"] = [a + b for a, b in zip(old["counts"], new["counts"], strict=True)]


# ---- outcomes


def outcomes_of(
    scorer: Scorer,
    lf: pl.LazyFrame,
    key: str | None = None,
    actual: str | None = None,
    strange: dict[str, int] | None = None,
    time: str | None = None,
    asked_on: str | None = None,
) -> pl.DataFrame:
    """Rows with what really happened, as checksums of their ids and outcomes in the form of the answers.

    Outcomes that the model does not know are counted in `strange`, and the other rows are used. Without it, or when
    nothing else is left, they are refused. For the time until something happens, `actual` is the column that says what
    happened, and `time` the one with how long it took. `asked_on` is the day of the question that they answer, or the
    column with it."""
    if asked_on and not _by_question(scorer.spec):
        raise PipelineError(
            "The day of the question is only needed where each question has an outcome of its own. Leave it out for "
            "this model.",
            "usage",
        )
    if scorer.forecasts:
        spec = scorer.spec
        panel = pf.build_panel(scorer.frame(lf), spec["split"], spec["target"])
        row, step = np.nonzero(np.isfinite(panel["y"]))
        names = pl.Series(np.array(panel["names"], dtype=object)[row], dtype=pl.String)
        keys = _forecast_keys(
            step + panel["first"], names if spec["split"].get("group") else None, spec["target"]
        )
        return _outcome_lines(keys, pl.Series("a", panel["y"][row, step]))
    if core.is_survival(scorer.spec):
        found = _survival_rows(scorer, lf, key, actual, time, strange)
        return _outcome_lines(found["key"], found["a"], found["e"])
    frame = outcome_rows(scorer, lf, key, actual, strange, asked_on=asked_on)
    much = frame["w"] if frame["w"].count() else None
    return _outcome_lines(frame["key"], frame["a"], much=much, day=frame["on"] if asked_on else None)


def day_said(lf: pl.LazyFrame, asked_on: str, steps: list[dict] = ()) -> pl.Expr:
    """The day of the question as text: `asked_on` is a column of the rows, or one day such as 2025-01-31 for all."""
    schema = lf.collect_schema()
    name = asked_on if asked_on in schema else core.names_before(steps, schema).get(asked_on, asked_on)
    if name not in schema:
        try:
            return pl.lit(date.fromisoformat(asked_on).isoformat())
        except ValueError as error:
            raise PipelineError(
                f"'{asked_on}' is neither a column of the rows nor a day such as 2025-01-31.",
                "column_missing",
            ) from error
    found = core.cast_expr(name, "date", schema[name])
    lost = lf.select((found.is_null() & core.clean_text(name).is_not_null()).sum()).collect().item()
    if lost:
        raise PipelineError(
            f"'{name}' has {lost:,} value(s) that are no day. Write days as 2025-01-31.", "type_mismatch"
        )
    return found.cast(pl.Date).cast(pl.String)


def _no_column_missing(missing: list[str], schema: pl.Schema, lasts: bool) -> None:
    if missing:
        raise PipelineError(
            f"The outcomes have no column '{missing[0]}'. They need the id of each row and "
            + (
                "how long it took and what happened. Name the columns with key, time and actual. Dates are turned into both "
                "on the Data page, or with ithax-ml watched"
                if lasts
                else "what really happened. Name the columns with key and actual"
            )
            + f". Found: {', '.join(c for c in schema if c != ROW)}.",
            "column_missing",
        )


def _survival_rows(
    scorer: Scorer,
    lf: pl.LazyFrame,
    key: str | None,
    actual: str | None,
    time: str | None,
    strange: dict[str, int] | None,
) -> pl.DataFrame:
    """The rows that say how long it took and what happened."""
    spec, schema = scorer.spec, lf.collect_schema()
    in_file = core.names_before(spec["steps"], schema)
    names = (
        key or spec.get("id") or "prediction_id",
        actual or spec["event"]["column"],
        time or spec["target"],
    )
    key, actual, time = (c if c in schema else in_file.get(c, c) for c in names)
    _no_column_missing([c for c in (key, actual, time) if c not in schema], schema, True)
    return late.lines_of(spec, lf, key, actual, time, strange)


def outcome_rows(
    scorer: Scorer,
    lf: pl.LazyFrame,
    key: str | None = None,
    actual: str | None = None,
    strange: dict[str, int] | None = None,
    need_key: bool = True,
    asked_on: str | None = None,
) -> pl.DataFrame:
    """The rows that say what happened: `key` with their ids and `a` with the outcome in the form of the answers. When
    ids are not needed, `key` can be blank. With `asked_on`, `on` is the day of the question."""
    spec = scorer.spec
    if (per := spec.get("counted")) and actual:
        before = core.names_before(spec["steps"], lf.collect_schema())
        actual = None if actual in (per["count"], before.get(per["count"])) else actual
    if not actual:
        lf = core.with_counts(lf, spec)  # a file can hold the count itself, as the training file did
    key, actual = key or spec.get("id") or "prediction_id", actual or spec["target"]
    schema = lf.collect_schema()
    in_file = core.names_before(spec["steps"], schema)  # the next file can have the names it always had
    key, actual = (c if c in schema else in_file.get(c, c) for c in (key, actual))
    _no_column_missing(
        [c for c in (key, actual) if c not in schema and (need_key or c != key)], schema, False
    )
    if ROW not in schema:
        lf = lf.with_row_index(ROW)
    known = tables.types_after(spec["steps"], spec["inputs"])
    kind = known.get(spec["id"], "text") if spec.get("id") else "text"
    much = in_file.get(spec.get("weight"), spec.get("weight"))
    frame = lf.select(
        ROW,
        *([day_said(lf, asked_on, spec["steps"]).alias("on")] if asked_on else []),
        (core.cast_expr(key, kind, schema[key]) if key in schema else pl.lit(None, dtype=pl.String)).alias(
            "key"
        ),
        core.clean_text(actual).alias("text"),
        (
            core.cast_expr(actual, spec["target_type"], schema[actual])
            if spec["task"] == "regression"
            else pl.lit(None)
        ).alias("a"),
        (core.cast_expr(much, "number", schema[much]) if much in schema else pl.lit(None, pl.Float64)).alias(
            "w"
        ),
    ).collect()
    frame = frame.filter(pl.col("text").is_not_null() & (pl.col("key").is_not_null() | (not need_key)))
    if spec["task"] == "classification":
        if blank := [_as_read(old) for old, new in (spec.get("outcomes") or {}).items() if not new]:
            frame = frame.filter(~_plainly(pl.col("text")).is_in(blank))  # these were unknown in training too
        frame = frame.with_columns(_class_numbers(frame["text"], spec).alias("a"))
    wrong = frame.filter(pl.col("a").is_null())["text"]
    if strange is not None and spec["task"] == "classification" and wrong.len() < frame.height:
        strange |= dict(wrong.value_counts(sort=True).iter_rows())
        frame = frame.filter(pl.col("a").is_not_null())
    elif wrong.len():
        examples = ", ".join(wrong.unique(maintain_order=True).head(3))
        expected = ", ".join(spec.get("labels") or spec["classes"] or []) or "numbers"
        raise PipelineError(
            f"'{actual}' has {wrong.len():,} value(s) that are not an outcome of this model, such as {examples}. "
            f"Expected: {expected}.",
            "type_mismatch",
        )
    return frame


def _class_numbers(text: pl.Series, spec: dict) -> pl.Series:
    """Class numbers for outcomes written as in the training file, as its classes, or as whole decimals."""
    numbers: dict[str, float] = {}
    for names in (spec["classes"], spec.get("labels") or []):
        for i, name in enumerate(names):
            numbers.setdefault(_as_read(name), float(i))
    if (
        spec["target_type"] in core.YES_NO_TYPES
    ):  # a table made from another holds true and false, and new files yes and no
        for i, words in enumerate((core.NO, core.YES)):
            for word in words:
                numbers.setdefault(word, float(i))
    # The names in new files are often the old ones. An old name goes first, as it did in training.
    old = {
        _as_read(k): numbers[_as_read(v)]
        for k, v in (spec.get("outcomes") or {}).items()
        if _as_read(v) in numbers
    }
    plain = text.to_frame("t").select(_plainly(pl.col("t"))).to_series()
    return plain.replace_strict({**numbers, **old}, default=None, return_dtype=pl.Float64)


def _as_read(name: str) -> str:
    return name.strip().lower()


def _plainly(text: pl.Expr) -> pl.Expr:
    return text.str.strip_chars().str.to_lowercase().str.replace(r"^(-?\d+)\.0+$", "$1")


def _outcome_lines(
    keys: pl.Series,
    actual: pl.Series,
    ended: pl.Series | None = None,
    much: pl.Series | None = None,
    day: pl.Series | None = None,
) -> pl.DataFrame:
    moment = clock()
    lines = pl.DataFrame(
        {
            "k": record_keys.plain(keys),
            "at": pl.Series([_day(moment)] * len(keys), dtype=pl.String),
            "t": pl.Series([moment] * len(keys), dtype=pl.Float64),
            "a": actual.cast(pl.String),
        }
    )
    lines = lines if ended is None else lines.with_columns(e=ended)
    lines = lines if much is None else lines.with_columns(w=much)
    lines = lines.with_columns(o=pl.lit(None, pl.String) if day is None else day)
    return lines.unique(["k", "o"], keep="last", maintain_order=True)


def _append(path: Path, data: bytes) -> None:
    """Whole lines or nothing: half a line from a disk that was full would spoil the next one as well."""
    with open(path, "r+b" if path.is_file() else "xb") as handle:
        end = handle.seek(0, os.SEEK_END)
        if end:
            handle.seek(end - 1)
            if handle.read(1) != b"\n":
                handle.seek(0)
                end = handle.read().rfind(b"\n") + 1
                handle.truncate(end)
            handle.seek(end)
        try:
            handle.write(data)
            handle.flush()
        except OSError:
            with contextlib.suppress(OSError):
                os.truncate(path, end)
            raise


def _new_file(folder: Path) -> Path:
    return folder / f"outcomes-{time.time_ns():016x}{uuid.uuid4().hex[:8]}.jsonl"


def write_outcomes(folder: Path, lines: pl.DataFrame) -> None:
    """Lines of `record_keys.under_each`, in a file of their own. Its name starts with the time, so of two outcomes with
    the same moment the one that was written last is the last one read, and counts."""
    folder.mkdir(parents=True, exist_ok=True)
    _append(_new_file(folder), lines.drop("row").write_ndjson().encode())


class Told:
    """The outcomes that a service is told one by one, in one file per day and folder."""

    def __init__(self) -> None:
        self._files: dict[Path, tuple[str, Path]] = {}
        self._lock = threading.Lock()

    def write(self, folder: Path, lines: pl.DataFrame) -> None:
        with self._lock:
            today = _day(clock())
            if self._files.get(folder, ("",))[0] != today:
                self._files[folder] = (today, _new_file(folder))
            folder.mkdir(parents=True, exist_ok=True)
            _append(self._files[folder][1], lines.drop("row").write_ndjson().encode())


class Answered:
    """The rows that were answered, by the checksums of their ids, with the first moment of each day on which they were
    asked about. Only lines that are new since the last look are read, because a service asks with every outcome."""

    def __init__(self) -> None:
        self._keys: dict[Path, dict[str, list[float]]] = {}
        self._read: dict[Path, int] = {}

    def rows(self, folder: Path, lines: pl.DataFrame) -> dict[str, list[float]]:
        """Which of these outcomes, lines of `record_keys.under_each`, belong to an answer, and when that was."""
        found = self.among(folder, lines["k"])
        asked: dict[str, list[float]] = {}
        for key, row in lines.select("k", "row").iter_rows():
            if key in found:
                asked.setdefault(row, []).extend(found[key])
        return asked

    def among(self, folder: Path, keys: Iterable[str]) -> dict[str, list[float]]:
        mine = self._keys.setdefault(folder, {})
        for path in _files(folder, "answers"):
            start = self._read.get(path, 0)
            if path.stat().st_size <= start:
                continue
            with open(path, "rb") as handle:
                handle.seek(start)
                data = handle.read()
            if data := data[: data.rfind(b"\n") + 1]:
                found = _parse(data)
                sealed = record_keys.sealed(found["k"], record_keys.of(folder)[0])
                for key, stamp in zip(sealed, found["t"], strict=True):
                    known = mine.setdefault(key, [])
                    if all(_day(stamp) != _day(t) for t in known):
                        known.append(stamp)
                self._read[path] = start + len(data)
        return {k: mine[k] for k in keys if k in mine}


def told_by_service(
    folders: list[tuple[Path, pl.DataFrame]], answered: Answered, told: Told, days: bool
) -> tuple[set[str], set[str]]:
    """Keep outcomes that a service was sent. `folders` are the records of the version that answers now and of earlier
    ones, each with the lines in its own form. Returns which rows found their answer, and which were asked about on
    several `days` without a word on which one is meant."""
    found = [answered.rows(folder, lines) for folder, lines in folders]
    asked: dict[str, list[float]] = {}
    for one in found:
        for row, stamps in one.items():
            asked.setdefault(row, []).extend(stamps)
    dates = {row: day for _, lines in folders for row, day in lines.select("row", "o").iter_rows()}
    unclear = {
        row for row, stamps in asked.items() if days and not dates[row] and len({_day(t) for t in stamps}) > 1
    }
    matched = {
        row for row, stamps in asked.items() if not dates[row] or min(stamps) < day_ends(dates[row])
    } - unclear
    for number, ((folder, lines), mine) in enumerate(zip(folders, found, strict=True)):
        # The first one also keeps what belongs to no answer yet: another program can be about to write it.
        lines = lines if not number else lines.filter(pl.col("row").is_in(list(mine)))
        if lines.height:
            no_day = pl.when(pl.col("row").is_in(list(unclear))).then(pl.lit("")).otherwise("o")
            told.write(folder, lines.with_columns(o=no_day))
    return matched, unclear


def add_outcomes(
    store: Store,
    model: str,
    source: str,
    key: str | None = None,
    actual: str | None = None,
    time: str | None = None,
    options=None,
    asked_on: str | None = None,
) -> dict:
    """Tell what really happened to rows that a watched model answered, from a table or a file.

    `key` is the column with the id of each row, `actual` the column with the outcome. Left out, they are the id
    and the target of the training table. For a forecaster, send the history with the new periods. For a model of the time
    until something happens, `actual` is the event column and `time` the one with how long it took; rows where nothing
    happened yet can be left out.

    An outcome counts for the answer that was given before it. When the same id was asked about on several days, `asked_on`
    says which day is meant: a day such as 2025-01-31, or the column with it. It goes to the last answer up to that
    day, in the time zone of this computer. Without it nobody can tell, and the outcome is not used."""
    forget_old(store)
    path = registry.resolve(store, model)
    paths = [path] if model.partition("@")[2].isdigit() else [path, *_others(path)]
    out, faults, answered, rows = {"added": 0, "not_answered": 0, "model": model}, [], set(), set()
    unclear: set = set()
    for one in paths:
        try:
            found = _add_to(store, model, one, source, key, actual, time, options, asked_on)
        except PipelineError as error:
            if one != path and error.code not in ("empty", "not_found"):
                continue  # such as the files of an old version that were changed
            faults.append(error)
            if error.code not in ("empty", "not_found"):
                raise
            continue
        answered |= found["answered"]
        rows |= found["rows"]
        unclear |= found["unclear"]
        out |= {k: found[k] for k in ("strange", "note") if k in found and k not in out}
    unclear -= answered
    if not answered and unclear:
        raise PipelineError(
            f"None of the {len(unclear):,} outcomes was used: {ASKED_AGAIN}.",
            "asked_again",
        )
    if not answered:
        raise max(faults, key=lambda e: e.code == "not_found")
    if unclear:
        text = f"{len(unclear):,} outcome{'s were' if len(unclear) > 1 else ' was'} not used: {ASKED_AGAIN}."
        out |= {"asked_again": len(unclear), "note": " ".join(filter(None, [out.get("note"), text]))}
    return {**out, "added": len(answered), "not_answered": len(rows - answered - unclear)}


NO_KEY = (
    "This model has no identifier column, so rows from a table or a file are only counted. To match outcomes, use a column "
    "as identifier and train again, or ask over HTTP, where answers get an id."
)


def _others(path: Path) -> list[Path]:
    """The other versions of a model with a record. After a promotion, outcomes still arrive for the one before."""
    found = (f for f in sorted(path.parent.glob("[0-9]*")) if f != path and not versions.deleted(f))
    return [f for f in found if (live_folder(f) / "model.json").is_file()]


def _add_to(store: Store, model: str, path: Path, source, key, actual, time, options, asked_on) -> dict:
    scorer, folder = Scorer(path, model), live_folder(path)
    if why := no_outcomes(scorer.spec):
        raise PipelineError(why, "usage")
    answers = _every(folder, "answers")
    if not answers.height:
        text = (
            f"No answers of {model} that can take outcomes were recorded yet, so there is nothing to compare."
        )
        if scorer.spec["task"] != "forecasting" and not scorer.spec.get("id"):
            text += f" {NO_KEY}"
        raise PipelineError(text, "empty")
    wanted = [key or scorer.spec.get("id"), actual or scorer.spec["target"], *core.read_inputs(scorer.spec)]
    if core.is_survival(scorer.spec):
        wanted += [actual or scorer.spec["event"]["column"], time or scorer.spec["target"]]
    if asked_on:
        wanted.append(asked_on)
    with registry.open_rows(store, source, options, list(filter(None, wanted)), scorer) as lf:
        lines = outcomes_of(scorer, lf, key, actual, strange := {}, time, asked_on)
    lines = record_keys.under_each(folder, lines)
    known = lines.join(answers.select("k").unique(), on="k", how="semi")
    if not known.height:
        raise PipelineError(
            "None of these rows was answered by this model version while it was watched. Check that the ids are the "
            "same as in the scored rows.",
            "not_found",
        )
    answered, unclear = set(known["row"].unique()), set()
    if _by_question(scorer.spec):
        meant = _meant(answers, _asked(folder, answers), known)
        answered = set(known["row"].gather(meant["line"].unique()))
        unclear = set(known["row"].filter(_unclear(_asked(folder, answers), known)))
        no_day = pl.when(pl.col("row").is_in(list(unclear))).then(pl.lit("")).otherwise("o")
        known = known.with_columns(o=no_day)
    write_outcomes(folder, known)
    store.audit("outcomes added", model=model, version=scorer.version, rows=len(answered))
    out = {"answered": answered, "rows": set(lines["row"].unique()), "unclear": unclear}
    if strange:
        out |= {"strange": strange, "note": strange_words(strange, scorer.spec)}
    return out


def strange_words(strange: dict[str, int], spec: dict | None = None) -> str:
    """Names the outcomes of new rows that the model has never learned."""
    rows, names = sum(strange.values()), ", ".join(f"{n} ({c:,})" for n, c in list(strange.items())[:5])
    if spec and core.is_survival(spec):
        return f"{rows:,} row{'s' if rows > 1 else ''} where it happened not used: {', '.join(strange)}."
    return (
        f"{rows:,} row{'s' if rows > 1 else ''} not used, because the model does not know the outcome: {names}. "
        "If it is another name for a known one, add it to the names of the outcomes and train again."
    )


def collect(store: Store, model: str, source: str | Path) -> dict:
    """Bring the record of a model that was used on another computer into the project. Doing it again is safe."""
    path, source = registry.resolve(store, model), Path(source)
    files = [p for p in sorted(source.glob("*")) if FILES.fullmatch(p.name)] if source.is_dir() else []
    if not files or not (source / "model.json").is_file():
        raise PipelineError(f"There is no record of live use in {source}.", "not_found")
    scorer = Scorer(path, model)
    if read_json(source / "model.json")["sha256"] != scorer.sha256:
        raise PipelineError(f"The record in {source} belongs to another model than {model}.", "usage")
    folder, secret = live_folder(path), record_keys.place(source)
    texts = [_read(p) for p in files if not p.name.startswith("counts")]
    if any((t["k"].str.len_chars() > record_keys.PLAIN).any() for t in texts):
        if not secret.is_file():
            raise PipelineError(
                f"Copy {secret.name} as well. On the other computer it lies beside the folder with the record. Without "
                "it, outcomes would not find their rows.",
                "not_found",
            )
        record_keys.learn(folder, record_keys.of(source))
    _open_folder(folder, scorer)
    for file in files:
        shutil.copyfile(file, folder / file.name)
        os.utime(
            folder / file.name, (0, 0)
        )  # nobody writes to the copy, so old lines can get their secret at once
    _seal(folder)
    forget_old(store, again=True)
    store.audit("live use collected", model=model, version=scorer.version, files=len(files))
    return {"collected": len(files), "model": model}


# ---- how outcomes arrive


def _can_be_silent(spec: dict) -> bool:
    """Only for yes and no can silence mean something: it did not happen."""
    return spec["task"] == "classification" and not core.is_multiclass(spec)


def arrival(store: Store, model: str) -> dict:
    """How outcomes of a model arrive, and what silence means. Chosen once per model, for all its versions."""
    said = store.manifest().get("live", {}).get(model.partition("@")[0], {})
    return {**USUAL, **said, "keep": said.get("keep") or None}


def set_arrival(
    store: Store,
    model: str,
    arrive: str | None = None,
    silence: str | None = None,
    after: int | None = None,
    complete: str | None = None,
    unit: str | None = None,
) -> dict:
    """Say how outcomes arrive: `all` rows sooner or later, rows picked at `random`, or only `some` rows. `silence` is
    what it means when nothing was heard for `after` days: `ask`, `no` (it did not happen) or `unknown`.

    A model of the time until something happens needs two others instead: `complete`, the day until which the outcomes are
    complete, and `unit`, what its time is counted in, where the app cannot tell."""
    name, scorer = model.partition("@")[0], Scorer(_any_version(store, model), model)
    if why := no_outcomes(scorer.spec):
        raise PipelineError(why, "usage")
    lasts = core.is_survival(scorer.spec)
    if lasts and (silence, after) != (None, None):
        raise PipelineError(
            "For this model, rows without news count as still going until the day up to which the outcomes are complete. "
            "Say that day (complete), and not what silence means.",
            "usage",
        )
    if not lasts and (complete, unit) != (None, None):
        raise PipelineError(
            "The day until which outcomes are complete, and the unit, are for models of the time until something happens.",
            "usage",
        )
    if unit is not None and unit not in late.DAYS:
        raise PipelineError(f"unit must be one of: {', '.join(late.DAYS)}.", "usage")
    if complete is not None:
        try:
            complete = date.fromisoformat(complete).isoformat()
        except (TypeError, ValueError) as error:
            raise PipelineError("The day must be written as 2025-01-31.", "usage") from error
        if complete > _day(clock()):
            raise PipelineError(
                f"{complete} is still to come, so nothing can be complete until then.", "usage"
            )
    if scorer.forecasts:
        raise PipelineError(
            "What really happened to a forecast is in the later rows of its history.", "usage"
        )
    for word, value, known in (("arrive", arrive, ARRIVE), ("silence", silence, SILENCE)):
        if value is not None and value not in known:
            raise PipelineError(f"{word} must be one of: {', '.join(known)}.", "usage")
    if after is not None and (isinstance(after, bool) or not isinstance(after, int) or not 1 <= after <= 730):
        raise PipelineError("after must be a whole number of days from 1 to 730.", "usage")
    if silence == "no" and not _can_be_silent(scorer.spec):
        raise PipelineError(
            "Silence can only mean that it did not happen when the outcome is yes or no. This model has other outcomes.",
            "usage",
        )
    told = {"arrive": arrive, "silence": silence, "after": after, "complete": complete, "unit": unit}
    new = {**arrival(store, name), **{k: v for k, v in told.items() if v is not None}}
    if new != arrival(store, name):
        chosen = {k: v for k, v in new.items() if k != "keep" and v is not None}
        store.update(lambda manifest: manifest.setdefault("live", {}).setdefault(name, {}).update(chosen))
        store.audit("how outcomes arrive", model=name, **chosen)
    return {k: v for k, v in new.items() if k != "keep"}


def set_keep(store: Store, model: str, days: int | None) -> dict:
    """How long the record of a model is kept, for all its versions: so many days, or always (None). Older days are
    deleted now, and from then on with every new day."""
    name = model.partition("@")[0]
    folder = _any_version(store, model).parent
    if days is not None:
        _check_days(days)
    if days != arrival(store, name)["keep"]:
        store.update(
            lambda manifest: manifest.setdefault("live", {}).setdefault(name, {}).update(keep=days or 0)
        )
        store.audit("how long the record of use is kept", model=folder.name, days=days)
    return {"keep": days, **(forget(store, name, days) if days else {"deleted_days": 0, "bytes": 0})}


def forget(store: Store, model: str, days: int) -> dict:
    """Delete what was recorded more than `days` days ago, for all versions of a model. It cannot be brought back."""
    _check_days(days)
    return _forget_all(store, _any_version(store, model).parent.name, days)


def _forget_all(store: Store, name: str, days: int) -> dict:
    gone, size = set(), 0
    for folder in sorted((store.path / "live" / name).glob("[0-9]*")):
        more, freed = _forget(folder, days)
        gone, size = gone | more, size + freed
    if size:
        store.audit("record of use forgotten", model=name, older_than_days=days, days=len(gone), bytes=size)
    return {"deleted_days": len(gone), "bytes": size}


_cleared: dict[Path, tuple] = {}  # per project: the day and the settings for which old days were deleted


def forget_old(store: Store, again: bool = False) -> None:
    """Delete the days that are older than somebody chose, for every model of the project and all its versions, also
    those that nobody asks any more. Whoever opens a record calls this first. It works once a day, or `again`."""
    said = store.manifest().get("live", {})
    keep = {name: chosen["keep"] for name, chosen in said.items() if chosen.get("keep")}
    mark = (_day(clock()), tuple(sorted(keep.items())))
    if not again and _cleared.get(store.path) == mark:
        return
    try:
        for name, days in keep.items():
            _forget_all(store, name, days)
    except (OSError, PipelineError, pl.exceptions.PolarsError) as error:  # tried again with the next look
        print(f"warning: old days of the record of use could not be deleted: {error}", file=sys.stderr)
        return
    _cleared[store.path] = mark


def _check_days(days: object) -> None:
    if isinstance(days, bool) or not isinstance(days, int) or not 1 <= days <= 36_500:
        raise PipelineError("The number of days must be a whole number from 1.", "usage")


def _forget(folder: Path, days: int) -> tuple[set[str], int]:
    """An outcome goes by the day on which it came. One that is that old belongs to an answer that is older."""
    first, gone, size, failed = _day(clock() - days * 86_400), set(), 0, None
    for path in (p for kind in ("counts", "answers", "outcomes") for p in _files(folder, kind)):
        if path.name.startswith("outcomes"):
            told = _read(path)["t"].max()
            day = _day(told) if told is not None else first
        else:
            day = path.name.split("-", 1)[1][:10]
        if day < first:
            bytes_ = path.stat().st_size
            try:
                path.unlink(missing_ok=True)
            except OSError as error:  # another program has it open; the others go all the same
                failed = error
                continue
            gone, size = gone | {day}, size + bytes_
    if failed:
        raise failed
    return gone, size


def _any_version(store: Store, model: str) -> Path:
    """The version that is meant, or the newest one of a model without one in production."""
    name, _, version = model.partition("@")
    found = next((m for m in registry.list_models(store) if m["name"] == name), None)
    if version or found is None or found["production"]:
        return registry.resolve(store, model)
    return registry.version_folder(store, name, found["versions"][-1]["version"])


def _day(stamp: float) -> str:
    return datetime.fromtimestamp(stamp, UTC).date().isoformat()


def _hear_silence(answers: pl.DataFrame, settings: dict, spec: dict) -> tuple[pl.DataFrame, dict | None]:
    """Days without news for long enough. Their rows count as "it did not happen" when somebody said so; until
    somebody has said what silence means, the second result is the question. A record that never got an outcome is
    not silent: nobody has started to send any."""
    answers = answers.with_columns(silent=pl.lit(False))
    if "unclear" not in answers.columns:
        answers = answers.with_columns(unclear=pl.lit(False))
    nothing = pl.col("real").is_null() & ~pl.col(
        "unclear"
    )  # an outcome that nobody can place is news all the same
    if (
        settings["arrive"] != "all"
        or not _can_be_silent(spec)
        or answers["told"].null_count() == answers.height
    ):
        return answers, None
    last = pl.max_horizontal(
        pl.col("told").max().over("at"),
        (pl.col("at").str.to_date().dt.offset_by("1d").cast(pl.Datetime("us")).dt.epoch("s")).cast(
            pl.Float64
        ),
    )
    quiet = pl.lit(clock()) - last > settings["after"] * 86_400
    answers = answers.with_columns(old=quiet)
    waits = answers.filter(pl.col("old") & (nothing.any().over("at")))
    answers = answers.with_columns(silent=pl.col("old") & nothing).drop("old")
    if settings["silence"] == "no":
        real = pl.when("silent").then(pl.lit("0.0")).otherwise("real")
        return answers.with_columns(real=real), None
    question = None
    if settings["silence"] == "ask" and waits.height:
        since = waits["told"].max()
        known, news = int(waits["real"].is_not_null().sum()), since and _day(since)
        question = {
            "words": f"{known:,} of {waits.height:,} outcomes from {waits['at'].min()} to {waits['at'].max()} are known, "
            f"and {f'none came since {news}' if news else 'none has come so far'}. Did it not happen for the others, or "
            "do you not know?",
            "rows": waits.height,
            "known": known,
            "from": waits["at"].min(),
            "to": waits["at"].max(),
            "since": news,
            "after": settings["after"],
        }
    return answers.with_columns(silent=pl.lit(False)), question


# ---- the view


_looks: dict[tuple, tuple] = {}  # what was worked out last, and from what
_looking: dict[tuple, threading.Lock] = {}


def live_use(
    store: Store,
    model: str,
    every: str | None = None,
    min_rows: int = registry.MIN_DRIFT_ROWS,
    warn: float = 0.1,
    alert: float = 0.25,
) -> dict:
    """How a registered model did in use, per day, week or month: rows, drift, and accuracy where outcomes are
    known. `every` is chosen so that most periods have enough rows to judge.

    A large record takes seconds, and a page asks for it from several places at once. So it is worked out again only
    when something was added, or a minute later."""
    forget_old(store)
    path = registry.resolve(store, model)
    asked = (path, model, every, min_rows, warn, alert)

    def now_there() -> tuple:
        home = live_folder(path).parent
        files = []
        for file in sorted(home.glob("*/*.json*")) if home.is_dir() else []:
            with contextlib.suppress(FileNotFoundError):
                facts = file.stat()
                files.append((str(file), facts.st_size, facts.st_mtime_ns))
        return files, arrival(store, model), int(clock() // 60)

    with _looking.setdefault(asked, threading.Lock()):
        kept = _looks.get(asked)
        if not kept or kept[0] != now_there():
            found = _live_use(store, model, every, min_rows, warn, alert)
            kept = _looks[asked] = (now_there(), found)
        return copy.deepcopy(kept[1])


def _live_use(
    store: Store,
    model: str,
    every: str | None = None,
    min_rows: int = registry.MIN_DRIFT_ROWS,
    warn: float = 0.1,
    alert: float = 0.25,
) -> dict:
    if every not in (None, *EVERY):
        raise PipelineError(f"every must be one of: {', '.join(EVERY)}.", "usage")
    forget_old(store)
    path = registry.resolve(store, model)
    folder, scorer, baseline = live_folder(path), Scorer(path, model), read_json(path / "baseline.json")
    days = _days(folder)
    answers = _matched(folder, scorer.spec)
    forecasts, task = scorer.forecasts, scorer.spec["task"]
    if forecasts:  # a forecast counts for the period it is about, not for the day it was made
        sizes = dict(answers.group_by("at").len().iter_rows())
    else:
        sizes = {day: total["rows"] for day, total in days.items()}
    metric, lasts = _metric(scorer), core.is_survival(scorer.spec)
    expected = scorer.manifest["validation"].get(metric) if metric else None
    unsure = _unsure(store, scorer, metric)
    same = None
    if scorer.spec.get("weight") and not lasts:
        answers, weighed = _weighed(answers)
        plain = (scorer.manifest.get("weights") or {}).get("validation_unweighted") or {}
        if not weighed:  # then the score in validation has to count them the same too
            expected, unsure = plain.get(metric, expected), _unsure(store, scorer, metric, weighted=False)
            known = answers.filter(pl.col("real").is_not_null())
            if known["size"].null_count():
                same = (
                    f"The outcomes do not say how much each row counts ({' and '.join(core.counts_by(scorer.spec))}), so "
                    "here all count the same, also in the score from validation. For a fairer score, add the outcomes "
                    "again with that."
                )
    out = {
        "model": model,
        "version": scorer.version,
        "task": task,
        "rows": sum(sizes.values()),
        "missed": sum(d["missed"] for d in days.values()),
        "known": int(answers["real"].is_not_null().sum()),
        "silent": 0,  # rows that count as "it did not happen", because nothing was heard for long enough
        "arrival": {
            **(told := arrival(store, model)),
            "can_be_silent": _can_be_silent(scorer.spec),
            "no": _by_label(scorer.spec)["classes"][0] if _can_be_silent(scorer.spec) else None,
        }
        if not no_outcomes(scorer.spec) and not forecasts
        else None,
        "question": None,
        "waiting": None,
        "outcome": None
        if no_outcomes(scorer.spec)
        else {
            "key": scorer.spec.get("id"),
            "actual": scorer.spec["target"],
            **({"actual": scorer.spec["event"]["column"], "time": scorer.spec["target"]} if lasts else {}),
        },
        "metric": metric,
        "higher_is_better": metric is not None and core.higher_is_better(metric, scorer.spec),
        "expected": expected,
        "expected_note": None,  # said when it looks worse, and how sure its validation was is not known
        "asked_again": None,  # said when outcomes cannot be placed, because the day of the question is not known
        "counted_same": same,  # said when the rows should count differently and nothing tells how much
        "every": every,
        "limits": {
            "warning": warn,
            "alert": alert,
            "rows": min_rows,
            "known": MIN_KNOWN,
            "complete": COMPLETE,
        },
        "periods": [],
        "left_out": 0,
        "drift": None,
        "accuracy": None,
        "chances": None,  # for the time until something happens, what was said beside what happened
        "columns": [],
        "collected": 0,
        "last_day": max(days, default=None),
        "first_day": min(days, default=None),
        "keep": arrival(store, model)["keep"],  # days, or None for always
        "checked": now(),
    }
    if away := not_in_data.in_use(scorer, days, answers):
        out["expected_categories"] = away
    out["quiet_days"] = quiet_for(out["last_day"], scorer.manifest["created"])
    if not sizes:
        return out
    if lost := int(answers["unclear"].sum()):
        out["asked_again"] = (
            f"{lost:,} answer{'s have' if lost > 1 else ' has'} no outcome yet: {ASKED_AGAIN}."
        )
    if lasts and out["arrival"]:
        out["chances"] = found = late.judge(answers, told, scorer.spec) if answers.height else None
    elif out["arrival"] and answers.height:
        answers, out["question"] = _hear_silence(answers, out["arrival"], scorer.spec)
        out["silent"] = int(answers["silent"].sum())
        out["collected"] = int(answers["real"].is_not_null().sum())
    out["every"] = every = every or _usual_period(sizes, 1 if forecasts else min_rows)
    starts = sorted({_start(day, every) for day in sizes})
    out["left_out"] = max(0, len(starts) - MOST_PERIODS)
    answers = answers.with_columns(
        pl.col("at").replace_strict(
            {d: _start(d, every) for d in answers["at"].unique()}, return_dtype=pl.String
        )
    )
    for start in starts[-MOST_PERIODS:]:
        mine = [d for d in sizes if _start(d, every) == start]
        period = {"from": start, "rows": sum(sizes[d] for d in mine)}
        if scorer.spec.get("handle"):
            period["yes"] = sum(days[d].get("yes", 0) for d in mine)
        if not forecasts:
            period |= _drift(baseline, [days[d] for d in mine], period["rows"], min_rows, warn, alert)
        if metric:
            lines = answers.filter(pl.col("at") == start)
            period |= _accuracy(
                scorer,
                lines,
                metric,
                out["expected"],
                (out["arrival"] or {"arrive": "random"})["arrive"],
                unsure,
            )
            if out["silent"]:
                period["silent"] = int(lines["silent"].sum())
        elif out["chances"]:
            lines = answers.filter(pl.col("at") == start)
            period |= {"known": lines["real"].count(), "events": int((lines["ended"] == 1).sum())}
        out["periods"].append(period)
    judged = [p for p in out["periods"] if p.get("shift")]
    if judged:
        last = judged[-1]
        out["drift"] = {"status": last["status"], "from": last["from"], "rows": last["rows"]}
        out["columns"] = last["details"]
    for period in out["periods"]:
        period.pop("details", None)
    if share := scorer.spec.get("handle"):
        last = out["periods"][-1]
        out["handled"] = {"from": last["from"], "yes": last["yes"], "rows": last["rows"], "planned": share}
        out["handled"]["words"] = (
            f"Called yes: {1000 * last['yes'] / last['rows']:.3g} of every 1,000 rows since {last['from']}; "
            f"you planned {1000 * share:.3g}."
        )
    out["unit"] = _other_unit(scorer.fitted, answers)
    out["accuracy"] = _accuracy_verdict([p for p in out["periods"] if p.get("verdict")])
    worse = out["accuracy"] and out["accuracy"]["status"] != "ok"
    if worse and out["expected"] is not None and not unsure:
        out["expected_note"] = (
            "How far the score from validation can be off by chance is not known for this version. If it was lucky, a "
            "good model looks worse here."
        )
    if metric and out["outcome"]:
        out["waiting"] = _waiting(out)
    if out["chances"]:
        found |= {"words": late.words(found)}
        if found["verdict"]:
            whole = found["all"]
            out["accuracy"] = {
                **{
                    "status": found["verdict"],
                    "from": min(sizes),
                    "known": found["known"],
                    "asked": found["asked"],
                },
                **{
                    "score": whole["happened"],
                    "low": whole["low"],
                    "high": whole["high"],
                    "said": whole["said"],
                },
            }
        else:
            out["waiting"] = {"why": found["why"], "words": late.waiting(found, scorer.spec)}
    return out


def _waiting(live: dict) -> dict | None:
    """Why the newest answers with a known outcome have no verdict, or None when they have one."""
    judged, few = live["accuracy"], f"that takes {MIN_KNOWN} rows with a known outcome in one {live['every']}"
    waits = [p for p in live["periods"] if p.get("known") and not p["verdict"]]
    if judged and (not waits or waits[-1]["from"] < judged["from"]):
        return None
    if not waits or (judged and waits[-1]["why"] == "few"):
        by_id = live["outcome"] is None or live["outcome"]["key"] or live["task"] == "forecasting"
        more = "" if by_id or live["known"] else f" {NO_KEY}"
        return None if judged else {"why": "few", "words": f"No verdict on accuracy yet: {few}.{more}"}
    # A day with only a few outcomes says less than an earlier one that has enough of them.
    last = next((p for p in reversed(waits) if p["why"] != "few"), waits[-1])
    known = f"{last['known']:,} of {last['asked']:,} outcomes since {last['from']} are known"
    more = {
        "few": f"No verdict on accuracy yet: {few}. So far {known}.",
        "some": f"The score holds only for these rows, so there is no verdict: {known}.",
        "missing": f"No verdict yet: {known}. The score is worse than in validation. Could still be the missing outcomes.",
        "all": f"No verdict yet: {known}. This score needs all of them.",
        "incomplete": f"No verdict yet: {known}. The first to arrive are often not like the rest.",
    }
    return {**{k: last[k] for k in ("from", "known", "asked", "why")}, "words": more[last["why"]]}


def quiet_for(last_day: str | None, created: str) -> int:
    """Whole days (UTC) in which nobody asked, since the last answer or, without one, since the version was made."""
    today = datetime.fromtimestamp(clock(), UTC).date()
    return max(0, (today - date.fromisoformat(last_day or created[:10])).days - 1)


def _other_unit(fitted: dict, answers: pl.DataFrame) -> str | None:
    """A question when the newest outcomes are ten times larger or smaller than those learned from."""
    usual = fitted.get("usual")
    if fitted["spec"]["task"] != "regression" or not usual:
        return None
    known = answers.filter(pl.col("real").is_not_null()).sort("t").tail(MIN_KNOWN)["real"]
    middle = float(known.cast(pl.Float64).abs().median() or 0)
    if len(known) < MIN_KNOWN or not middle or usual / 10 < middle < usual * 10:
        return None
    return (
        f"Half of the newest outcomes are under {middle:,.4g}. In training it was {usual:,.4g}. Another unit?"
    )


def _files(folder: Path, kind: str) -> list[Path]:
    return [p for p in sorted(folder.glob(f"{kind}-*")) if FILES.fullmatch(p.name)]


def _days(folder: Path) -> dict[str, dict]:
    days: dict[str, dict] = {}
    for path in _files(folder, "counts"):
        new = read_json(path)
        total = days.setdefault(path.name[7:17], {"rows": 0, "missed": 0, "columns": {}, "answer": {}})
        total["rows"] += new["rows"]
        total["missed"] += new["missed"]
        if "yes" in new:
            total["yes"] = total.get("yes", 0) + new["yes"]
        for place, rows in new.get("expected", {}).items():
            counted = total.setdefault("expected", {})
            counted[place] = counted.get(place, 0) + rows
        for part in ("columns", "answer"):
            for name, counts in new[part].items():
                _add_up(total[part], name, counts)
    return days


def _lines(folder: Path, kind: str) -> pl.DataFrame:
    """The last line of a kind per key."""
    return _every(folder, kind).unique("k", keep="last", maintain_order=True)


def _every(folder: Path, kind: str) -> pl.DataFrame:
    """All lines of a kind in the order of their time. A line that is still being written does not count."""
    if kind == "outcomes":
        _put_together(folder)
    for _ in range(5):
        with contextlib.suppress(
            FileNotFoundError
        ):  # another program has just put its file together with others
            data = b"".join(_whole_lines(path) for path in _files(folder, kind))
            break
    else:
        raise PipelineError(f"The record in {folder} changes all the time. Try again.", "busy")
    lines = _parse(data)
    if lines.height:
        lines = lines.with_columns(record_keys.sealed(lines["k"], record_keys.of(folder)[0]))
    return lines.sort("t", maintain_order=True)


def _whole_lines(path: Path) -> bytes:
    data = path.read_bytes()
    return data[: data.rfind(b"\n") + 1]


def _read(path: Path) -> pl.DataFrame:
    return _parse(_whole_lines(path))


def _parse(data: bytes) -> pl.DataFrame:
    if not data:
        return pl.DataFrame(schema=LINE)
    try:
        return pl.read_ndjson(io.BytesIO(data), schema=LINE)
    except pl.exceptions.PolarsError:  # half a line in the middle, from a disk that was full once
        good, bad = [], 0
        for line in data.splitlines(keepends=True):
            try:
                good.append(line) if isinstance(json.loads(line), dict) else None
            except ValueError:
                bad += 1
        if not bad:
            raise
        print(f"warning: {bad:,} damaged line(s) in a record of use were left out.", file=sys.stderr)
        return _parse(b"".join(good))


def _put_together(folder: Path) -> None:
    """Outcomes that came one by one lie in thousands of files where an older version of the app wrote them. Those of a
    finished day become one. If two programs do this at once, or one is ended, lines are there twice, which changes
    nothing: the same outcome counts once."""
    files = _files(folder, "outcomes")
    if len(files) <= MANY_FILES:
        return
    today, days = _day(time.time()), {}
    for path in files:
        with contextlib.suppress(ValueError, OverflowError, OSError):
            days.setdefault(_day(int(path.stem[9:25], 16) / 1e9), []).append(path)
    for day, mine in days.items():
        if day >= today or len(mine) < 2:
            continue
        with contextlib.suppress(OSError):  # read as they are, and tried again with the next look
            if time.time() - max(p.stat().st_mtime for p in mine) < SETTLED:
                continue
            whole = folder / f"{mine[0].stem[:25]}{uuid.uuid4().hex[:8]}.jsonl"
            part = whole.with_name(f".{whole.name}.part")
            lines = b"".join(_whole_lines(p) for p in mine).splitlines(keepends=True)
            part.write_bytes(
                b"".join(dict.fromkeys(lines))
            )  # a record that is collected each night comes again
            replace(part, whole)
            for path in mine:
                path.unlink(missing_ok=True)


# ---- which answer an outcome belongs to


def _by_question(spec: dict) -> bool:
    """Whether each question has an outcome of its own. A forecast goes by its period, and how long something took fits
    every answer about it."""
    return spec["task"] != "forecasting" and not core.is_survival(spec)


def day_ends(day: str) -> float:
    """When a day is over on this computer."""
    return (datetime.fromisoformat(day) + timedelta(days=1)).timestamp()


def _asked(folder: Path, answers: pl.DataFrame) -> pl.DataFrame:
    """When each id was asked about, by any version of the model: after a promotion the next one answers."""
    home = folder.resolve()
    if record_keys.project_of(folder) or (home.name.isdigit() and (home.parent / "model.json").is_file()):
        home = home.parent
    others = [home, *(p for p in sorted(home.glob("[0-9]*")) if p.is_dir())]
    others = [p for p in others if p != folder.resolve() and (p / "model.json").is_file()]
    parts = [answers, *(_every(p, "answers") for p in others)]
    return pl.concat([p.select("k", "t", "at") for p in parts]).sort("t", maintain_order=True)


def _first_day(asked: pl.DataFrame) -> pl.DataFrame:
    return asked.group_by("k").agg(first=pl.col("at").first())


def _with_day(asked: pl.DataFrame, real: pl.DataFrame) -> pl.DataFrame:
    """Each outcome with its place (`line`), the latest moment of the question that it can answer (`until`), and the day
    of the last question up to then (`day`)."""
    ends = {d: day_ends(d) for d in real["o"].unique() if d}
    until = pl.min_horizontal("t", pl.col("o").replace_strict(ends, default=None, return_dtype=pl.Float64))
    real = real.with_row_index("line").with_columns(until=until).sort("until", maintain_order=True)
    asked = asked.select("k", asked="t", day="at")
    found = real.join_asof(asked, left_on="until", right_on="asked", by="k", check_sortedness=False)
    return found.join(_first_day(asked.select("k", at="day")), on="k", how="left", maintain_order="left")


def _unclear(asked: pl.DataFrame, real: pl.DataFrame) -> pl.Series:
    """Which outcomes say no day although their row was asked about on several days before they were told."""
    found = _with_day(asked, real).sort("line")
    return found.select(
        ((pl.col("o") == "") | (pl.col("o").is_null() & (pl.col("day") != pl.col("first")))).fill_null(False)
    ).to_series()


def _meant(answers: pl.DataFrame, asked: pl.DataFrame, real: pl.DataFrame) -> pl.DataFrame:
    """Which answer each outcome belongs to: `place` in the answers, `line` in the outcomes.

    It never belongs to an answer that was given after it was told. With the day of the question, it goes to the last
    question up to that day. Without it, the row must have been asked about on one day only. To take the oldest answer
    that still waits would shift all outcomes as soon as one month is left out."""
    if not answers.height or not real.height:
        return pl.DataFrame(schema={"place": pl.UInt32, "line": pl.UInt32})
    found = _with_day(asked, real).filter(
        pl.when(pl.col("o").is_null()).then(pl.col("day") == pl.col("first")).otherwise(pl.col("o") != "")
    )
    mine = answers.with_row_index("place").select("place", "k", mine="t", of="at").sort("mine")
    found = found.join_asof(mine, left_on="until", right_on="mine", by="k", check_sortedness=False)
    return found.filter(pl.col("of") == pl.col("day")).select("place", "line")


def _matched(folder: Path, spec: dict) -> pl.DataFrame:
    """The answers of a version, each with its outcome where one is known. A row counts once a day, also when a script
    ran twice."""
    answers, real = _every(folder, "answers"), _every(folder, "outcomes")
    names = {"real": "a", "told": "t", "ended": "e", "size": "w"}
    if not _by_question(spec):
        real = real.unique("k", keep="last", maintain_order=True).select("k", **names)
        answers = answers.unique("k", keep="last", maintain_order=True)
        return answers.join(real, on="k", how="left").with_columns(unclear=pl.lit(False))
    asked = _asked(folder, answers)
    unclear = (
        real.filter(_unclear(asked, real))["k"].unique() if real.height else pl.Series("k", [], pl.String)
    )
    # Of several outcomes for one answer, the one that was told last counts.
    found = _meant(answers, asked, real).sort("line").unique("place", keep="last")
    real = found.join(real.with_row_index("line").select("line", **names), on="line").drop("line")
    lines = answers.with_row_index("place").join(real, on="place", how="left", maintain_order="left")
    lines = lines.sort(pl.col("real").is_not_null(), "t", maintain_order=True)
    lines = lines.unique(["k", "at"], keep="last", maintain_order=True).sort("place").drop("place")
    return lines.with_columns(unclear=pl.col("real").is_null() & pl.col("k").is_in(unclear.implode()))


def _weighed(lines: pl.DataFrame) -> tuple[pl.DataFrame, bool]:
    """What each row counts: as the outcomes say, otherwise as the scored rows said. When neither tells one row from
    another, all count the same, and the answer is False. A single row that was asked about always counts 1."""
    known = lines.filter(pl.col("real").is_not_null())
    size = known["size"].filter((known["size"] > 0).fill_null(False))
    if known.height and len(size) == known.height and size.n_unique() > 1:
        usable = pl.when(pl.col("size") > 0).then(pl.col("size"))
        return lines.with_columns(w=(usable / size.mean()).fill_null(1.0)), True
    if known["w"].count() and known["w"].fill_null(1.0).n_unique() > 1:
        return lines, True
    return lines.with_columns(w=pl.lit(None, pl.Float64)), False


def with_silence(store: Store, model: str, path: Path) -> pl.DataFrame:
    """The answers of one version with what happened, where silence counts as "it did not happen" if somebody said so."""
    scorer = Scorer(path, model)
    return _hear_silence(_matched(live_folder(path), scorer.spec), arrival(store, model), scorer.spec)[0]


def _start(day: str, every: str) -> str:
    if every == "month":
        return day[:7] + "-01"
    if every == "week":
        moment = date.fromisoformat(day)
        return (moment - timedelta(days=moment.weekday())).isoformat()
    return day


def _usual_period(sizes: dict[str, int], min_rows: int) -> str:
    for every in EVERY[:-1]:
        total: dict[str, int] = {}
        for day, rows in sizes.items():
            total[_start(day, every)] = total.get(_start(day, every), 0) + rows
        if len(total) <= MOST_PERIODS and (np.median(list(total.values())) >= min_rows or len(total) == 1):
            return every
    return EVERY[-1]


def _drift(baseline: dict, days: list[dict], rows: int, min_rows: int, warn: float, alert: float) -> dict:
    """Shift of the answers and of every column, or nothing when there are too few rows to tell."""
    if rows < min_rows:
        return {"shift": None}
    columns: dict[str, dict] = {}
    answer: dict[str, dict] = {}
    for day in days:
        for total, part in ((columns, "columns"), (answer, "answer")):
            for name, counts in day[part].items():
                _add_up(total, name, dict(counts))
    # As in a drift check: a real shift of the answers shows against both training shapes.
    found = [registry.judge_shape("(prediction)", baseline[n], c, warn, alert) for n, c in answer.items()]
    prediction = min(found, key=lambda row: row["psi"] or 0)
    details = [registry.judge_shape(n, baseline["columns"][n], c, warn, alert) for n, c in columns.items()]
    details.sort(key=lambda c: -(c["psi"] or 0))
    return {
        "shift": {c["column"]: c["psi"] for c in [prediction, *details]},
        "status": registry.worst(c["status"] for c in [prediction, *details]),
        "details": [prediction, *details],
    }


# Scores for three or more classes that need nothing but the answers.
LABELS_ONLY = {
    *("accuracy", "balanced_accuracy", "f1_macro", "f1_weighted", "f1_micro"),
    *("precision_macro", "recall_macro", "mcc", "kappa"),
}


def _metric(scorer: Scorer) -> str | None:
    """The score to follow: the one the model was chosen by, where single answers are enough to work it out."""
    spec, chosen = scorer.spec, scorer.manifest["metric"]
    if spec["task"] in NO_OUTCOMES or core.is_survival(
        spec
    ):  # chances of times are judged together, see late.py
        return None
    if scorer.forecasts:
        return "wape" if "wape" in scorer.manifest["validation"] else "mae"
    own = (spec.get("metrics") or {}).get(chosen)
    many = core.is_multiclass(spec)
    if own and own["kind"] == "python":  # a registered model never carries the user's own code
        return "mae" if spec["task"] == "regression" else "accuracy"
    if many and own and own["kind"] == "formula":
        used = core.formula_columns(own["formula"])
        return "accuracy" if used & {"chance", "certainty"} else chosen
    if many and not own and chosen not in LABELS_ONLY:
        return "accuracy"  # only the chosen class is kept, not the probability of each
    return chosen


# Scores that are an average over the rows, so that the best that missing outcomes can do is known row by row.
ROW_BY_ROW = {
    *("log_loss", "brier", "accuracy", "f1_micro"),
    *("rmse", "mae", "mape", "rmsle", "quantile_10", "quantile_90", "poisson", "tweedie"),
}


def _accuracy(
    scorer: Scorer,
    lines: pl.DataFrame,
    metric: str,
    expected: float | None,
    arrive: str = "all",
    unsure: tuple[float, int] | None = None,
) -> dict:
    """The score of one period from its answers, `real` being empty where the outcome is not known, and the verdict.

    When outcomes come in for every row sooner or later, the first ones are often not like the rest: a failure is
    known at once, that nothing failed only after weeks. So "worse" is only said when no missing outcome could change
    that, and "ok" only when nearly all are known. `why` says what a period without a verdict waits for."""
    known = lines.filter(pl.col("real").is_not_null())
    out: dict = {"known": known.height, "asked": lines.height, "score": None, "verdict": None, "why": "few"}
    spec, forecasts = scorer.spec, scorer.forecasts
    if known.height < (
        1 if forecasts else MIN_KNOWN
    ):  # a forecast has few values per period, so each one counts
        return out
    some = known[core.some_rows(known.height, SCORED_ROWS, 0)]
    said, real, weight = _said(some, spec), some["real"].cast(pl.Float64).to_numpy(), _counts(some)
    if (around := scorer.fitted.get("around")) and spec["task"] == "regression":
        whole = some.filter(pl.col("l").is_not_null() & pl.col("u").is_not_null())
        if whole.height >= MIN_KNOWN:
            happened, much = whole["real"].cast(pl.Float64), whole["w"].fill_null(1.0)
            held = ((happened >= whole["l"]) & (happened <= whole["u"])).cast(pl.Float64)
            out |= {"inside": float((held * much).sum() / much.sum()), "promised": around["share"]}
    if said.ndim == 1:
        out |= {
            "average_answer": float(np.average(said, weights=weight)),
            "average_real": float(np.average(real, weights=weight)),
        }
    if spec.get("within") and "g" in some.columns:
        real = core.in_lists(real, core.list_numbers(some, {"within": "g"}), spec.get("top"))
    out |= _with_range(scorer, metric, said, real, weight)
    if "low" not in out:
        return out
    worse = expected is not None and _is_worse(out, expected, metric, spec, unsure)
    if arrive == "some":
        return out | {"why": "some"}
    if arrive == "all" and known.height < lines.height:
        own = (spec.get("metrics") or {}).get(metric)
        if metric not in ROW_BY_ROW and (own or {}).get("kind") != "costs":
            return out | {"why": "all"}
        if worse and not _worse_at_best(scorer, lines, metric, expected, unsure):
            return out | {"why": "missing"}
        if not worse and known.height < COMPLETE * lines.height:
            return out | {"why": "incomplete"}
    if expected is not None:
        out["worse"] = worse
    return out | {"verdict": "worse" if worse else "ok", "why": None}


def _said(lines: pl.DataFrame, spec: dict) -> np.ndarray:
    if core.is_multiclass(spec):
        return np.eye(len(spec["classes"]))[core.encode_target(lines["a"], _by_label(spec)).astype(int)]
    return lines["a"].cast(pl.Float64).to_numpy()


def _counts(lines: pl.DataFrame) -> np.ndarray | None:
    """What each row counts, or None when all count the same."""
    return lines["w"].fill_null(1.0).to_numpy() if "w" in lines.columns and lines["w"].count() else None


def _unsure(
    store: Store, scorer: Scorer, metric: str | None, weighted: bool = True
) -> tuple[float, int] | None:
    """How far the score from validation can be off by chance: its standard error, and from how many folds that is
    known. Versions from before it was kept have it in their run, if that is still here."""
    about = scorer.manifest if weighted else scorer.manifest.get("weights") or {}
    kept = about.get("validation_error" if weighted else "validation_unweighted_error")
    if kept is None:
        with contextlib.suppress(PipelineError, OSError, KeyError):
            from .training import get_run

            if registry.trained_here(store, scorer.folder, scorer.manifest):
                run = get_run(store, scorer.manifest["run"])
                summary = run["summary"] if weighted else run["weights"]["summary"]
                kept = registry.errors(summary, len(run["folds"]))
    found = (kept or {}).get(metric)
    return (found["error"], found["folds"]) if found else None


def _is_worse(
    found: dict, expected: float, metric: str, spec: dict, unsure: tuple[float, int] | None = None
) -> bool:
    """Both scores can be off by chance. A lucky one from validation would make a good model look worse for ever."""
    better_high = core.higher_is_better(metric, spec)
    gap = expected - found["score"] if better_high else found["score"] - expected
    side = found["high"] - found["score"] if better_high else found["score"] - found["low"]
    if not unsure:
        return bool(gap > side)
    from scipy.stats import t

    use, known, folds = side / t.ppf(0.975, core.BLOCKS - 1), *unsure
    both = use**2 + known**2
    if not both:
        return bool(gap > 0)
    freedom = both**2 / (use**4 / (core.BLOCKS - 1) + known**4 / (folds - 1))
    return bool(gap > t.ppf(0.975, freedom) * np.sqrt(both))


def _worse_at_best(
    scorer: Scorer,
    lines: pl.DataFrame,
    metric: str,
    expected: float,
    unsure: tuple[float, int] | None = None,
) -> bool:
    """Whether the score is worse than expected even if each missing outcome is the one that suits the model best."""
    lines = lines[core.some_rows(lines.height, SCORED_ROWS, 0)]
    said, spec = _said(lines, scorer.spec), scorer.spec
    real = lines["real"].cast(pl.Float64).to_numpy()
    real = np.where(np.isnan(real), _best_outcomes(said, metric, spec), real)
    found = _with_range(scorer, metric, said, real, _counts(lines))
    return "low" in found and _is_worse(found, expected, metric, spec, unsure)


def _best_outcomes(said: np.ndarray, metric: str, spec: dict) -> np.ndarray:
    """For each answer, the outcome with the best score."""
    if spec["task"] == "regression":  # no error; these three know no values below 0
        return np.maximum(said, 0) if metric in ("rmsle", "poisson", "tweedie") else said
    own = (spec.get("metrics") or {}).get(metric)
    if own is None and said.ndim == 1 and metric != "accuracy":  # a score of the chances
        return (said >= 0.5).astype(float)
    label = said.argmax(axis=1) if said.ndim == 2 else (said >= spec["threshold"]).astype(int)
    if own:  # the outcome that costs least, which need not be the one that was said
        return core.cost_matrix(own["costs"], spec["classes"]).argmin(axis=0)[label].astype(float)
    return label.astype(float)


def _with_range(
    scorer: Scorer, metric: str, said: np.ndarray, real: np.ndarray, weight: np.ndarray | None
) -> dict:
    """The score, and from enough rows how far it can be off by chance."""
    spec, forecasts = scorer.spec, scorer.forecasts
    mine = {n: m for n, m in (spec.get("metrics") or {}).items() if n == metric}
    own = core.own_scores({**spec, "metrics": mine})

    def score(use: np.ndarray) -> float | None:
        if forecasts:
            gap, size = np.abs(said[use] - real[use]), float(np.abs(real[use]).sum())
            return float(gap.mean()) if metric == "mae" else float(gap.sum()) / size if size else None
        much = None if weight is None else weight[use]
        limit = (
            None if said.ndim == 2 else spec["threshold"]
        )  # of three or more classes the answer itself is kept
        return core.score_metrics(real[use], said[use], spec["task"], limit, own=own, weight=much).get(metric)

    whole = score(np.arange(len(real)))
    if whole is None or len(real) < MIN_KNOWN:
        return {"score": whole}
    # Leave out one block of rows after the other (jackknife).
    if metric in core.LIST_SCORES:
        if (block := core.list_blocks(real.lists)) is None:
            return {"score": whole}
    else:
        block = np.random.default_rng(0).permutation(len(real)) % core.BLOCKS
    found = core.leave_out(lambda use: [score(use)], block)[0]
    found = found if forecasts else core.checked_range(found, metric, spec, real, said, weight)[0]
    return {k: v for k, v in found.items() if k != "few"}


def _by_label(spec: dict) -> dict:
    return {**spec, "classes": spec.get("labels") or spec["classes"]}


def _accuracy_verdict(judged: list[dict]) -> dict | None:
    """One period clearly worse than validation is a warning, two in a row are an alert."""
    if not judged:
        return None
    worse = [p["verdict"] == "worse" for p in judged[-2:]]
    status = "ok" if not worse[-1] else "alert" if len(worse) == 2 and all(worse) else "warning"
    last = judged[-1]
    return {"status": status, **{k: last[k] for k in ("from", "known", "asked", "score", "low", "high")}}


def records(store: Store) -> list[dict]:
    """The stored records of live use, one per model version."""
    forget_old(store)
    found = []
    for folder in sorted((store.path / "live").glob("*/*")):
        files = [p for p in sorted(folder.iterdir()) if p.is_file()] if folder.is_dir() else []
        if files:
            found.append({"model": f"{folder.parent.name}@{int(folder.name)}", "files": files})
    return found


def recorder_for(
    path: Path, folder: str | Path | None = None, bundle: registry.OpenBundle | None = None
) -> Recorder:
    """A recorder for a registered version or a bundle, at its place in the project unless `folder` is given."""
    where = live_folder(Path(path), folder)
    if bundle:
        return Recorder(bundle.scorer, bundle.baseline, where)
    return Recorder(Scorer(path), read_json(Path(path) / "baseline.json"), where)
