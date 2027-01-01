"""Corrections of a forecast by hand, and whether they made it better.

A forecast that is kept never changes: forecasts/0001/forecast.parquet. What somebody puts in its place stands beside it in
corrections.jsonl, one line for each change, with a reason and a name. Later the same periods are read from a table with
what happened, and both errors are compared. Models never learn from corrections."""

from __future__ import annotations

import json
import math
import shutil
from collections.abc import Iterable
from pathlib import Path
from typing import Any

import numpy as np
import polars as pl

from . import data as tables
from . import forecasting, registry, scoring
from . import portable as core
from . import portable_forecast as pf
from .portable import PipelineError
from .project import Store, append_line, file_lock, now, read_json, read_lines, replace, write_json

YOURS, REASON, PERSON = "your_number", "reason", "person"
MOST_CHANGES = 100_000


def _scorer(store: Store, run: str | int | None, model: str | None) -> scoring.Scorer:
    if run is not None:
        found = scoring.Scorer(store.path / "runs" / forecasting._forecasting_run(store, run)["id"])
    elif model:
        found = scoring.Scorer(registry.resolve(store, model), model)
    else:
        raise PipelineError("Choose a run or a registered model.", "usage")
    if not found.forecasts:
        raise PipelineError("Only a forecast can be corrected by hand.", "usage")
    return found


def keep(
    store: Store,
    source: str,
    run: str | int | None = None,
    model: str | None = None,
    options: dict | None = None,
) -> dict:
    """Make the forecast after the end of a table or file, and keep it as it is, so that it can be corrected."""
    scorer = _scorer(store, run, model)
    spec, settings = scorer.spec, scorer.spec["split"]
    with registry.rows_for(store, scorer, source, options) as lf:
        out, panel, notes = pf.forecast_rows(scorer.fitted, scorer.frame(lf))
    names, target = panel["names"], spec["target"]
    if not names:
        raise PipelineError("No series has recent values, so there is nothing to forecast.", "empty")
    out = out.head(len(names) * settings["horizon"])  # the totals follow; they add up from the series
    numbers = pf.period_numbers(out[settings["time"]], settings)
    kept = pl.DataFrame(
        {
            "series": out[settings["group"]] if settings.get("group") else [target] * out.height,
            "number": numbers,
            "time": out[settings["time"]],
            "forecast": out[target],
            **{
                side: out[f"{target}_{side}"] for side in ("low", "high") if f"{target}_{side}" in out.columns
            },
        }
    )
    version = f"{model.partition('@')[0]}@{scorer.version}" if model else None
    if run is not None:
        run = forecasting._forecasting_run(store, run)["id"]
    about = {
        "created": now(), "source": Path(source).name if source not in store.manifest()["tables"] else source,
        "run": run, "model": version, "model_sha256": scorer.sha256, "target": target, "time": settings["time"],
        "group": settings.get("group"), "every": settings["every"], "level": settings.get("level", pf.LEVEL),
        "spec": {k: spec[k] for k in ("inputs", "steps", "split")},
        "notes": notes,
    }  # fmt: skip
    with store.new_folder("forecasts") as work:
        kept.write_parquet(work / "forecast.parquet")
        write_json(work / "about.json", about)
    name = store.last_folder
    store.audit("forecast kept", forecast=name, run=run, model=version, rows=kept.height)
    return view(store, name)


def _folder(store: Store, forecast: str | int) -> Path:
    name = str(forecast)
    name = name.zfill(4) if name.isdigit() else name
    folder = store.path / "forecasts" / name
    if not name.isdigit() or not (folder / "about.json").is_file():
        raise PipelineError(
            f"There is no kept forecast {forecast}. `kept_forecasts` lists them.", "not_found"
        )
    return folder


def made_from(store: Store, forecast: str | int) -> dict:
    """What a kept forecast was made from: its run or model, and its columns."""
    return read_json(_folder(store, forecast) / "about.json")


def _now(folder: Path) -> pl.DataFrame:
    """The forecast with the latest correction of each value, and with what happened where it is known."""
    frame = pl.read_parquet(folder / "forecast.parquet").with_row_index("row")
    lines = _changes(folder)
    schema = {"series": pl.String, "number": pl.Int64, "yours": pl.Float64, "reason": pl.String, "by": pl.String, "at": pl.String}  # fmt: skip
    changes = pl.DataFrame([{k: line[k] for k in schema} for line in lines], schema=schema)
    changes = changes.unique(["series", "number"], keep="last").filter(pl.col("yours").is_not_null())
    frame = frame.join(changes, on=["series", "number"], how="left")
    if (folder / "happened.parquet").is_file():
        frame = frame.join(pl.read_parquet(folder / "happened.parquet"), on=["series", "number"], how="left")
    else:
        frame = frame.with_columns(pl.lit(None, pl.Float64).alias("happened"))
    return frame.sort("row").drop("row")


def _changes(folder: Path) -> list[dict]:
    return [json.loads(line) for line in read_lines(folder / "corrections.jsonl")]


# ---- were they right?


def judge(frame: pl.DataFrame) -> dict:
    """Both errors over the corrected periods whose real value is known: of the forecast, and of the corrections.

    The error is the total error as a share of the total (wape). Where nothing happened at all it is the average error."""
    made = frame.filter(pl.col("yours").is_not_null())
    known = made.filter(pl.col("happened").is_not_null() & pl.col("forecast").is_finite())
    out: dict[str, Any] = {"corrections": made.height, "known": known.height}
    if not known.height:
        return out
    real = known["happened"].to_numpy()
    before, after = (np.abs(known[c].to_numpy() - real) for c in ("forecast", "yours"))
    size = float(np.abs(real).sum())
    share = size > 0
    per = size if share else known.height
    closer, away = int((after < before).sum()), int((after > before).sum())
    out |= {
        "metric": "wape" if share else "mae", "before": float(before.sum()) / per, "after": float(after.sum()) / per,
        "closer": closer, "away": away, "chance": _chance(closer, away),
    }  # fmt: skip
    return out | {"words": _words(out)}


def _chance(closer: int, away: int) -> float:
    """How often a coin would be at least as uneven (sign test, both sides)."""
    n, k = closer + away, max(closer, away)
    return min(1.0, 2 * sum(math.comb(n, i) for i in range(k, n + 1)) / 2**n) if n else 1.0


def _words(found: dict) -> str:
    n, before, after = found["known"], found["before"], found["after"]
    say = (lambda v: f"{100 * v:.3g}%") if found["metric"] == "wape" else (lambda v: f"{v:.3g}")
    what = "1 correction" if n == 1 else f"{n:,} corrections"
    if say(before) == say(after):
        said = f"Your {what} left the error at {say(before)}."
    else:
        said = f"Your {what} {'lowered' if after < before else 'raised'} the error from {say(before)} to {say(after)}."
    if n > 1:
        said += (
            f" {found['closer']:,} came closer to what happened, and {found['away']:,} ended further away."
        )
    if found["chance"] > 0.05:
        said += " This can still be chance."
    return said


def _by(frame: pl.DataFrame, column: str) -> list[dict]:
    """The same for each person or reason, when there are several."""
    kinds = frame[column].drop_nulls().unique(maintain_order=True).to_list()
    if not 1 < len(kinds) <= 30:
        return []
    return [{column: k, **judge(frame.filter(pl.col(column) == k))} for k in kinds]


# ---- to look at


def view(store: Store, forecast: str | int, series: str | None = None) -> dict:
    """A kept forecast with its corrections: the periods of one series, and what is known of all of them."""
    folder = _folder(store, forecast)
    about, frame = read_json(folder / "about.json"), _now(folder)
    names = frame["series"].unique(maintain_order=True).to_list()
    chosen = names[0] if series is None else series
    if chosen not in names:
        raise PipelineError(
            f"'{series}' is not in this forecast. It has: {', '.join(names[:10])}.", "not_found"
        )
    counts = frame.group_by("series", maintain_order=True).agg(pl.col("yours").is_not_null().sum().alias("n"))
    corrected = {n: c for n, c in counts.iter_rows() if c}
    shown = frame.filter(pl.col("series") == chosen).drop("series", "number")
    return {
        "forecast": folder.name,
        **{k: v for k, v in about.items() if k != "spec"},
        "series": chosen,
        "names": names if about["group"] else [],
        "corrected": corrected,
        "rows": tables.json_rows(shown),
        "from": str(frame["time"].min()),
        "to": str(frame["time"].max()),
        "result": judge(frame),
        "by_person": _by(frame, "by"),
        "by_reason": _by(frame, "reason"),
        "compared": read_json(folder / "happened.json") if (folder / "happened.json").is_file() else None,
    }


def kept(store: Store, run: str | None = None, model: str | None = None) -> dict:
    """The kept forecasts, the newest first, and how all their corrections did together."""
    out, frames = [], []
    home = store.path / "forecasts"
    for folder in sorted(home.iterdir(), reverse=True) if home.is_dir() else []:
        if not folder.name.isdigit() or not (folder / "about.json").is_file():
            continue
        about = read_json(folder / "about.json")
        name, _, version = (model or "").partition("@")
        of_model = about["model"] and about["model"].partition("@")[0] == name
        if (run is not None and about["run"] != run) or (
            model and not (of_model and (not version.isdigit() or about["model"] == model))
        ):
            continue
        frame = _now(folder)
        frames.append(frame.select("series", "number", "forecast", "yours", "happened"))
        out.append(
            {
                "forecast": folder.name,
                **{k: about[k] for k in ("created", "run", "model", "target", "source")},
                "from": str(frame["time"].min()),
                "to": str(frame["time"].max()),
                "series": frame["series"].n_unique(),
                "result": judge(frame),
            }
        )
    several = sum(1 for one in out if one["result"]["known"]) > 1 and len({one["target"] for one in out}) == 1
    return {"forecasts": out, "together": judge(pl.concat(frames)) if several else None}


# ---- to change


def correct(
    store: Store,
    forecast: str | int,
    changes: list[dict],
    by: str,
    reason: str = "",
    series: str | None = None,
) -> dict:
    """Put other numbers beside a kept forecast. Each change has a `time`, a `value`, and for several series their name as
    `series`. A value of None takes a correction back. `reason` is for all changes that give none of their own."""
    folder = _folder(store, forecast)
    about = read_json(folder / "about.json")
    if not isinstance(changes, list) or not all(isinstance(c, dict) for c in changes):
        raise PipelineError('Give a list of changes, such as {"time": "2024-05-01", "value": 120}.', "usage")
    if not changes:
        raise PipelineError("There is nothing to change.", "usage")
    if len(changes) > MOST_CHANGES:
        raise PipelineError(f"At most {MOST_CHANGES:,} changes at once.", "usage")
    several = about["group"] is not None
    if several and series is None and any(c.get("series") is None for c in changes):
        raise PipelineError("This forecast has several series. Say which one each change is for.", "usage")
    rows = pl.DataFrame(
        {
            "time": pl.Series([str(c.get("time", "")) for c in changes], dtype=pl.String),
            "series": pl.Series(
                [str(c.get("series") or series) if several else about["target"] for c in changes],
                dtype=pl.String,
            ),
        }
    )
    values = [_number(c.get("value"), c.get("time")) for c in changes]
    reasons = [str(c.get("reason") or reason or "").strip() for c in changes]
    return _save(store, folder, about, rows, values, reasons, by)


def _number(value: Any, time: Any) -> float | None:
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        number = math.nan
    if isinstance(value, bool) or not math.isfinite(number):
        raise PipelineError(f"'{value}' for {time} is not a number.", "type_mismatch")
    return number


def _numbers(rows: pl.DataFrame, about: dict) -> list[int | None]:
    """The period of each row. Dates are read as in the training table, so a file may write them as that one did."""
    spec, name = about["spec"], about["time"]
    kind = tables.types_after(spec["steps"], spec["inputs"]).get(name, "text")
    if about["every"] == "number" and kind not in core.DATE_TYPES:
        kind = "integer"
    if (
        rows.schema["time"] == pl.String and kind in core.DATE_TYPES - core.MOMENT_TYPES
    ):  # Excel adds a time of day
        rows = rows.with_columns(pl.col("time").str.replace(r"[ T]0?0:00(:00(\.0+)?)?$", ""))
    read = rows.select(core.cast_expr("time", kind, rows.schema["time"])).to_series()
    known = read.drop_nulls()
    found = iter(pf.period_numbers(known, spec["split"]).tolist() if known.len() else [])
    return [None if v is None else next(found) for v in read]


def _save(
    store: Store, folder: Path, about: dict, rows: pl.DataFrame, values: Iterable, reasons: Iterable, by: str
) -> dict:
    person = str(by or "").strip()
    if not person:
        raise PipelineError("Say who corrects it.", "usage")
    frame = _now(folder)
    now_ = {(s, n): (y, r) for s, n, y, r in frame.select("series", "number", "yours", "reason").iter_rows()}
    lines, taken = [], 0
    for name, number, said, value, why in zip(
        rows["series"], _numbers(rows, about), rows["time"], values, reasons, strict=True
    ):
        if (name, number) not in now_:
            what = f"{name}, {said}" if about["group"] else said
            first, last = (str(f(frame["time"])) for f in (pl.Series.min, pl.Series.max))
            raise PipelineError(
                f"This forecast has no value for {what}. It goes from {first} to {last}.", "not_found"
            )
        before, reason = now_[name, number]
        if (value is None and before is None) or (value is not None and (before, reason) == (value, why)):
            continue
        if value is not None and not why:
            raise PipelineError("Give a reason, so that later you can see which ones were good.", "usage")
        now_[name, number] = (value, why or None)
        taken += value is None
        lines.append(
            {"at": now(), "by": person, "series": name, "number": number, "yours": value, "reason": why}
        )
    with file_lock(folder / ".lock"):
        for line in lines:
            append_line(folder / "corrections.jsonl", line)
    if lines:
        store.audit("forecast corrected", forecast=folder.name, by=person, corrections=len(lines) - taken, taken_back=taken)  # fmt: skip
    return {
        "forecast": folder.name,
        "changed": len(lines) - taken,
        "taken_back": taken,
        "result": judge(_now(folder)),
    }


# ---- through a file, such as Excel


def write(store: Store, forecast: str | int, out: str | Path | None = None) -> dict:
    """Write a kept forecast as a file with a column for your numbers. The column with the name of the target holds the
    number to use: yours where there is one. Fill in your numbers and reasons, and bring the file back."""
    folder = _folder(store, forecast)
    about, frame = read_json(folder / "about.json"), _now(folder)
    group, taken = about["group"], {about["target"], about["time"], about["group"]}
    clash = taken & {"forecast", "low", "high", YOURS, REASON, PERSON}
    if clash:
        raise PipelineError(
            f"The table has a column '{min(clash)}', which this file needs. Rename it first.", "usage"
        )
    columns = [
        *([pl.col("series").alias(group)] if group else []),
        pl.col("time").alias(about["time"]),
        pl.coalesce("yours", "forecast").alias(about["target"]),
        *(pl.col(c) for c in ("forecast", "low", "high") if c in frame.columns),
        pl.col("yours").alias(YOURS),
        pl.col("reason").alias(REASON),
        pl.col("by").alias(PERSON),
    ]
    path = Path(out) if out else store.path / "exports" / f"forecast-{folder.name}.csv"
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_name(f".{path.name}.part")
    try:
        frame.select(columns).write_csv(part)
        replace(part, path)
    finally:
        part.unlink(missing_ok=True)
    return {"path": str(path), "rows": frame.height}


def read(
    store: Store, forecast: str | int, source: str, by: str, reason: str = "", options: dict | None = None
) -> dict:
    """Take the numbers of a filled-in file: the columns `your_number` and `reason` of the file that `write` made. Rows
    without a number change nothing."""
    folder = _folder(store, forecast)
    about = read_json(folder / "about.json")
    wanted = [about["time"], *([about["group"]] if about["group"] else []), YOURS]
    with registry.open_rows(store, source, options, wanted) as lf:
        schema = lf.collect_schema()
        if missing := [c for c in wanted if c not in schema]:
            raise PipelineError(
                f"The file has no column '{missing[0]}'. It needs {', '.join(wanted)}, and a {REASON}.",
                "column_missing",
            )
        told = core.clean_text(YOURS)
        rows = lf.select(
            pl.col(about["time"]).alias("time"),
            (core.clean_text(about["group"]) if about["group"] else pl.lit(about["target"])).alias("series"),
            core.cast_expr(YOURS, "number", schema[YOURS]).alias("value"),
            told.alias("told"),
            (core.clean_text(REASON) if REASON in schema else pl.lit(None, pl.String)).alias("reason"),
        ).filter(pl.col("told").is_not_null()).collect()  # fmt: skip
    if wrong := rows.filter(pl.col("value").is_null())["told"].to_list():
        raise PipelineError(f"'{wrong[0]}' in {YOURS} is not a number.", "type_mismatch")
    if not rows.height:
        raise PipelineError(f"The column {YOURS} is empty, so there is nothing to take over.", "empty")
    reasons = [r or reason.strip() for r in rows["reason"].to_list()]
    return _save(store, folder, about, rows, rows["value"].to_list(), reasons, by)


# ---- later


def compare(store: Store, forecast: str | int, source: str, options: dict | None = None) -> dict:
    """Compare a kept forecast and its corrections with what happened: the history again, with the new periods."""
    folder = _folder(store, forecast)
    about = read_json(folder / "about.json")
    scorer = _scorer(store, about["run"], about["model"])  # it reads the new rows as it read the history
    spec, settings = scorer.spec, scorer.spec["split"]
    with registry.rows_for(store, scorer, source, options) as lf:
        rows = scorer.frame(lf)
    panel = pf.build_panel(rows, settings, spec["target"])
    row, step = np.nonzero(np.isfinite(panel["y"]))
    names = np.array(panel["names"], dtype=object)[row] if about["group"] else [spec["target"]] * len(row)
    happened = pl.DataFrame(
        {
            "series": pl.Series(names, dtype=pl.String),
            "number": pl.Series(step + panel["first"], dtype=pl.Int64),
            "happened": panel["y"][row, step],
        }
    )
    frame = _now(folder)
    happened = happened.join(frame.select("series", "number"), on=["series", "number"], how="semi")
    if not happened.height:
        raise PipelineError(
            f"{Path(source).name} has no value yet for the periods of this forecast, {frame['time'].min()} to "
            f"{frame['time'].max()}.",
            "empty",
        )
    seen = happened.height
    happened = _in_sight(store, source, happened)
    if not happened.height:
        raise PipelineError(
            "These periods are locked test rows. They can be compared after the final evaluation.", "usage"
        )
    happened.write_parquet(folder / "happened.new")
    (folder / "happened.new").replace(folder / "happened.parquet")
    write_json(
        folder / "happened.json",
        {
            "source": Path(source).name,
            "at": now(),
            "values": happened.height,
            "locked": seen - happened.height,
            "notes": pf.partial_period(rows, settings, spec["target"]),
        },
    )
    store.audit("forecast compared", forecast=folder.name, source=Path(source).name, values=happened.height)
    return view(store, folder.name)


def _in_sight(store: Store, source: str, happened: pl.DataFrame) -> pl.DataFrame:
    """Without the periods that the split has locked as a test, until the final evaluation."""
    if source not in store.manifest()["tables"] or not (lock := tables.lock_of(store, source)):
        return happened
    from .training import get_split

    split = get_split(store, lock)
    settings = split["settings"]
    if split["evaluations"] or settings["strategy"] != "horizon" or not split["rows"]["test"]:
        return happened
    last = settings["last"]
    return happened.filter(~pl.col("number").is_between(last - settings["horizon"] + 1, last))


def delete(store: Store, forecast: str | int) -> dict:
    """Delete a kept forecast with its corrections. It cannot be brought back."""
    folder = _folder(store, forecast)
    made = len(_changes(folder))
    shutil.rmtree(folder)
    store.audit("kept forecast deleted", forecast=folder.name, changes=made)
    return {"deleted": folder.name}
