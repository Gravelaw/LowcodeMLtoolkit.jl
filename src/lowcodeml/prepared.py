"""The table a model gets: the learning rows after the preparation, to look at and to save (DP-26).

It is worked out again from the rows and the preparation stored with the run, by the code that made it for the model.
Test rows are never in it.
"""

from __future__ import annotations

import os
import uuid
from pathlib import Path
from typing import Any

import numpy as np
import polars as pl

from . import data as tables
from . import locked
from . import portable as core
from . import store_files as files
from .features import _words_for
from .portable import FOLD, ROW, PipelineError
from .project import Store

NUMBER = "row number"
SHOWN_ROWS, SHOWN_COLUMNS = 100, 60
OWN_FOLDS = (
    "The preparation was learned from all of these rows together. Folds that you make from this file give scores that "
    "are too good: use the scores of the run."
)

COMES_BACK = (
    "Added to this project again as it is, the file is recognised: test rows that you set aside later stay locked in "
    "it. A file that was changed, or that is added to another project, is not recognised and can show them."
)


def _run(store: Store, run_id: str | int) -> tuple[dict, dict]:
    from .training import get_run

    run = get_run(store, run_id)
    if run["task"] == "forecasting":
        raise PipelineError(
            "Forecasts learn from past values and the calendar, so there is no prepared table.", "usage"
        )
    fitted = tables.read_json(store.path / "runs" / run["id"] / "model.json")
    if fitted["spec"]["model"] == "baseline":
        raise PipelineError("The average uses no columns, so there is no prepared table.", "usage")
    return run, fitted


def _part(fitted: dict, member: str | None) -> tuple[dict, list[dict], list[str]]:
    """The settings and the preparation of the model, or of one model of a stack, which each prepare in their own way."""
    spec, members = fitted["spec"], fitted["model"].get("members") or []
    names = [m["name"] for m in members]
    if not members:
        if member:
            raise PipelineError(
                "This run is one model, so leave out which model of a stack you mean.", "usage"
            )
        return spec, fitted["prep"], []
    if member and member not in names:
        raise PipelineError(f"No model '{member}' in this stack. It has {', '.join(names)}.", "not_found")
    one = members[names.index(member) if member else 0]
    return {**spec, "model": one["name"]}, one["prep"], names


def _rows(store: Store, run: dict, spec: dict) -> pl.DataFrame:
    if spec["task"] in core.PATTERN_TASKS:
        from .patterns import learned_rows
        from .training import raw_inputs

        rows, code = learned_rows(store, run)[ROW], store.path / "runs" / run["id"] / "steps.py"
        code = code.read_bytes() if code.is_file() else None
        return core.apply_steps(
            raw_inputs(store, run, run["types"], rows), run["steps"], scoring=True, code=code
        )[0]
    return files.read(tables.split_file(store, run["split"], "dev"))


def _matrix(df: pl.DataFrame, spec: dict, state: list[dict]) -> np.ndarray:
    """The very numbers that the model learned from: the same steps as `_fit_part` in portable.py."""
    if spec["task"] in core.PATTERN_TASKS:
        return core.training_matrix(df, state, None, None)
    if spec.get("target_scale"):
        spec = {**spec, "scaled": core.learn_scale(core.real_values(df, spec), spec["target_scale"]["scale"])}
    y, classes = core.real_values(df, spec), 1
    if core.is_survival(spec):
        y = core.learning_signal(y)
    if core.is_multiclass(spec):
        seen, y = np.unique(y, return_inverse=True)
        classes = len(seen)
    group = (spec.get("split") or {}).get("group")
    return core.training_matrix(
        df,
        state,
        None,
        y,
        classes=classes,
        groups=df[group] if group in df.columns else None,
        seed=spec["seed"],
        weight=core.row_weights(df, spec) if spec.get("learn_weight", True) else None,
    )


def _columns(state: list[dict], spec: dict) -> list[dict]:
    """Per column of the matrix: its plain name, the input it was made from and what was done."""
    out = []
    for s in state:
        kind = s["kind"]
        if kind in ("group", "unusual"):
            source, did = "all numbers", "how the row compares with the others, learned without the target"
        elif kind == "product":
            source, did = " and ".join(dict.fromkeys(s["of"])), "multiplied, then scaled"
        elif kind == "against":
            source, did = s["of"][0], _words_for(s, spec)
        elif kind == "component":
            source, did = ", ".join(s["of"]), f"a mixture that holds {s['share']:.0%} of the variation"
        elif kind == "squeezed":
            source, did = ", ".join(s["of"]), "all numbers squeezed into a few, learned without the target"
        else:
            source, did = s["name"], _words_for(s, spec)
        out += [{"name": name, "input": source, "did": did} for name in core.prep_names([s])]
    return out


def _table(df: pl.DataFrame, spec: dict, state: list[dict]) -> tuple[pl.DataFrame, list[dict]]:
    x, columns = _matrix(df, spec, state), _columns(state, spec)
    answers = [] if spec["task"] in core.PATTERN_TASKS else core.answer_columns(spec)
    front = {NUMBER: df[ROW] + 1}
    if FOLD in df.columns:
        front["fold"] = df[FOLD] + 1
    front |= {name: df[name] for name in dict.fromkeys(answers)}
    taken = set(front)
    for one in columns:
        name, number = one["name"], 2
        while name in taken:
            name, number = f"{one['name']} ({number})", number + 1
        one["name"] = name
        taken.add(name)
    values = [pl.Series(c["name"], x[:, j]) for j, c in enumerate(columns)]
    return pl.DataFrame([s.alias(name) for name, s in front.items()] + values), columns


def _behind(spec: dict, state: list[dict]) -> list[list[str]]:
    """Per column of the matrix all columns of the table that its values were worked out from, the target included."""
    answers = [] if spec["task"] in core.PATTERN_TASKS else core.answer_columns(spec)
    by_target = {s["name"] for one in state for s in (one, *one.get("inner", [])) if s["kind"] == "target"}
    out = []
    for s in state:
        sources = list(dict.fromkeys(s.get("of") or [s["name"]]))
        behind = [*sources, *(answers if by_target & set(sources) else [])]
        out += [behind] * len(core.prep_names([s]))
    return out


def _origin(store: Store, run: dict, spec: dict, state: list[dict], columns: list[dict]) -> dict:
    """What a table made from this file has to know: its files, the rows that it never saw, and where its columns come
    from."""
    if spec["task"] in core.PATTERN_TASKS:
        files, steps = run["origins"], run["steps"]
    else:
        split = tables.read_json(store.path / "splits" / run["split"] / "split.json")
        files = split.get("origins", {split["source_sha256"]: []})
        files, steps = {sha: sorted({*left, split["id"]}) for sha, left in files.items()}, split["steps"]
    return {
        "origins": files,
        "of_run": {"run": run["id"], "table": run["table"], "steps": steps},
        "prepared": {"snapshot": run["snapshot"], "number": NUMBER},
        "found": {c["name"]: behind for c, behind in zip(columns, _behind(spec, state), strict=True)},
    }


def prepared_table(store: Store, run_id: str | int, member: str | None = None) -> tuple[pl.DataFrame, dict]:
    """All learning rows as the model got them, and what each column is."""
    return _with_origin(store, run_id, member)[:2]


def _with_origin(store: Store, run_id: str | int, member: str | None) -> tuple[pl.DataFrame, dict, dict]:
    run, fitted = _run(store, run_id)
    spec, state, members = _part(fitted, member)
    frame, columns = _table(_rows(store, run, spec), spec, state)
    notes = [OWN_FOLDS, COMES_BACK]
    if spec.get("smote"):
        notes.append(
            "The rows that were made up for the rare outcome are not in it. They exist only while it learns."
        )
    if any(s["kind"] == "target" for s in state):
        notes.append(
            "An average target per label is worked out from the other rows here, so one label can have several values."
        )
    if members:
        notes.append(f"Every model of the stack gets its own table. This is the one of {spec['model']}.")
    about = {"run": run["id"], "model": spec["model"], "members": members, "rows": frame.height}
    about = {
        **about,
        "columns": columns,
        "front": frame.columns[: frame.width - len(columns)],
        "notes": notes,
    }
    return frame, about, _origin(store, run, spec, state, columns)


def prepared(store: Store, run_id: str | int, member: str | None = None, rows: int = SHOWN_ROWS) -> dict:
    """The first rows as the model got them. Never test rows."""
    if not 0 <= rows <= 1000:
        raise PipelineError("Show 0 to 1,000 rows, and save the others as a file.", "usage")
    frame, about = prepared_table(store, run_id, member)
    shown = [*about["front"], *(c["name"] for c in about["columns"][:SHOWN_COLUMNS])]
    return {**about, "shown": shown, "first": tables.json_rows(frame.head(rows).select(shown))}


def save_prepared(store: Store, run_id: str | int, out: str | Path, member: str | None = None) -> dict:
    """Write all learning rows as the model got them to a .csv or .parquet file."""
    out = Path(out)
    if out.suffix.lower() not in (".csv", ".parquet"):
        raise PipelineError("The name must end in .csv or .parquet, which keep every digit.", "usage")
    if out.exists():
        raise PipelineError(f"{out} exists already. Give another name.", "exists")
    frame, about, origin = _with_origin(store, run_id, member)
    out.parent.mkdir(exist_ok=True)
    temporary = out.with_name(f"{uuid.uuid4().hex[:8]}.part")
    try:
        if out.suffix.lower() == ".csv":
            frame.write_csv(temporary, include_bom=True)
        else:
            frame.write_parquet(temporary)
        locked.remember(store, core.sha256_file(temporary), origin)
        os.replace(temporary, out)
    finally:
        temporary.unlink(missing_ok=True)
    store.audit("prepared table written to a file", run=about["run"], file=out.name, rows=frame.height)
    done: dict[str, Any] = {k: about[k] for k in ("run", "model", "rows", "notes")}
    return {
        **done,
        "columns": len(about["columns"]),
        "file": out.name,
        "path": str(out),
        "bytes": out.stat().st_size,
    }


def export_prepared(store: Store, run_id: str | int, name: str, member: str | None = None) -> dict:
    """The same into the exports folder of the project, where the app can fetch it."""
    if Path(name.replace("\\", "/")).name != name or name.startswith("."):
        raise PipelineError("The file needs a plain name, without a folder.", "usage")
    tables.check_name(Path(name).stem, "file name")
    return save_prepared(store, run_id, store.path / "exports" / name, member)
