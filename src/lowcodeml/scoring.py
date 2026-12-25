"""Scoring new rows with a finished run or a registered model, from a file, a list of records or a stream."""

from __future__ import annotations

import tempfile
from pathlib import Path

import numpy as np
import polars as pl

from . import data as tables
from . import portable as core
from . import portable_forecast as pf
from .portable import ROW, PipelineError
from .project import now, read_json, replace, write_json


class Scorer:
    """A fitted pipeline in a folder: a run folder or a registered model version."""

    def __init__(self, folder: str | Path, name: str = ""):
        self.folder = Path(folder)
        if not (self.folder / "model.json").is_file():
            raise PipelineError(f"No model found in {self.folder}.", "not_found")
        self.fitted = read_json(self.folder / "model.json")
        if self.fitted.get("format") != core.FORMAT:
            raise PipelineError("This model was made by an incompatible version of lowcodeml.", "integrity")
        self.spec = self.fitted["spec"]
        self.name = name or self.folder.name
        self.sha256 = core.sha256_file(self.folder / "model.json")
        code = self.folder / "steps.py"
        self.code = code if code.is_file() else None
        manifest = self.folder / "manifest.json"  # only registered versions have one
        self.manifest = read_json(manifest) if manifest.is_file() else {}
        numbered = self.folder.name if self.folder.name.isdigit() else None
        self.run = self.manifest.get("run", numbered)
        self.version = int(numbered) if self.manifest and numbered else None

    @property
    def needs_code(self) -> bool:
        return any(s["op"] == "python" for s in self.spec["steps"])

    @property
    def forecasts(self) -> bool:
        """A forecaster takes a history and answers with the periods after it, not with one row per row."""
        return self.spec["task"] == "forecasting"

    def values(self, frame: pl.DataFrame) -> np.ndarray:
        """Plain predictions, to compare with known answers."""
        if self.forecasts:
            return pf.forecast_rows(self.fitted, frame)[0][self.spec["target"]].to_numpy()
        return core.predict_pipeline(self.fitted, frame)[0]

    def frame(self, lf: pl.LazyFrame) -> pl.DataFrame:
        if self.forecasts:
            return pf.prepare_history(lf, self.spec, self.code)
        return core.prepare_for_scoring(lf, self.spec, self.code)

    def table(self, frame: pl.DataFrame, output: str = "label") -> tuple[pl.DataFrame, list[str]]:
        if output not in ("label", "probability", "both"):
            raise PipelineError("output must be label, probability or both.")
        if self.forecasts:
            result, _, notes = pf.forecast_rows(self.fitted, frame)
            return result, notes
        result, unseen = core.predictions_table(self.fitted, frame, output)
        notes = [
            f"{c}: {n:,} value(s) never seen in training were treated as unknown."
            + (
                " That is every value: check that the column still holds the same labels."
                if n > 1 and n == frame[c].count()
                else ""
            )
            for c, n in unseen.items()
        ]
        return result, notes

    def records(self, rows: list[dict], output: str = "both") -> tuple[list[dict], list[str]]:
        """Score JSON records. They go through the same text-to-type path as a CSV file."""
        frame, notes = records_to_frame(rows, self.spec["inputs"])
        result, more = self.table(self.frame(frame.lazy()), output)
        return tables.json_rows(result), notes + more


def records_to_frame(rows: list[dict], inputs: dict[str, str]) -> tuple[pl.DataFrame, list[str]]:
    if not rows or not all(isinstance(r, dict) for r in rows):
        raise PipelineError("Send at least one row, each as an object with column names.", "empty")
    errors = [
        {"row": i, "column": c, "message": "column is missing"}
        for i, row in enumerate(rows, 1)
        for c in inputs
        if c not in row
    ]
    nested = [
        {"row": i, "column": c, "message": "must be text, a number, true/false or null"}
        for i, row in enumerate(rows, 1)
        for c in inputs
        if isinstance(row.get(c), list | dict)
    ]
    if errors or nested:
        raise PipelineError("Some rows are incomplete.", "column_missing", (errors + nested)[:20])
    extra = sorted({k.encode(errors="replace").decode() for row in rows for k in row} - set(inputs))
    notes = [f"Ignored columns the model does not use: {', '.join(extra)}."] if extra else []

    def as_text(value: object) -> str | None:
        if value is None:
            return None
        return (
            str(int(value))
            if isinstance(value, float) and value.is_integer() and abs(value) < 2**53
            else str(value)
        )

    columns = {}
    for c in inputs:
        texts = [as_text(row[c]) for row in rows]
        try:
            columns[c] = pl.Series(c, texts, dtype=pl.String)
        except UnicodeEncodeError as error:
            broken = [
                {"row": i, "column": c, "message": "is not valid text (half of a Unicode character)"}
                for i, t in enumerate(texts, 1)
                if t is not None and t != t.encode(errors="ignore").decode()
            ]
            raise PipelineError("Some values are not valid text.", "encoding", broken[:20]) from error
    frame = pl.DataFrame({ROW: pl.Series(range(len(rows)), dtype=pl.Int64), **columns})
    return frame, notes


def score_file(
    scorer: Scorer,
    source: str | Path,
    out: str | Path,
    *,
    output: str = "label",
    contract: str | Path | None = None,
    reasons: int = 0,
    run_key: str | None = None,
    options: dict | None = None,
) -> dict:
    """Score a file and write predictions in one step: either the complete file appears or nothing does.

    `contract` is an example of the expected output, such as a Kaggle sample submission. With `run_key`,
    repeating the same request returns the earlier result instead of scoring again. `reasons` adds that many
    columns with what pushed each prediction most.
    """
    source, out = Path(source), Path(out)
    if out.suffix.lower() not in (".csv", ".parquet"):
        raise PipelineError("Write predictions to a .csv or .parquet file.")
    if not 0 <= reasons <= 20:
        raise PipelineError("Ask for 0 to 20 reasons.", "usage")
    if reasons and contract:
        raise PipelineError(
            "Reasons are extra columns, so they cannot go into a file with a fixed layout.", "usage"
        )
    refuse_same_file(out, source, *([contract] if contract else []))
    manifest_path = out.with_name(out.name + ".manifest.json")
    with tempfile.TemporaryDirectory(prefix="lowcodeml-") as folder:
        lf, origin = open_source(source, Path(folder), options or {})
        request = {"input_sha256": origin["sha256"], "model_sha256": scorer.sha256, "output": output}
        request["contract_sha256"] = core.sha256_file(contract) if contract else None
        if run_key and out.is_file() and manifest_path.is_file():
            earlier = read_json(manifest_path)
            same = all(earlier.get(k) == v for k, v in {**request, "run_key": run_key}.items())
            same = same and earlier.get("reasons", 0) == reasons
            if same and earlier["output_sha256"] == core.sha256_file(out):
                return {**earlier, "unchanged": True}
        frame = scorer.frame(lf)
        result, notes = scorer.table(frame, output)
        if reasons:
            from .insight import add_reasons

            result = add_reasons(scorer, frame, result, reasons)
    id_column = scorer.spec.get("id")
    if id_column:
        _check_ids(result[id_column])
    renamed: dict[str, str] = {}
    if contract and scorer.forecasts:
        raise PipelineError("A forecast has its own columns, so it cannot follow an example file.", "usage")
    if contract:
        result, renamed = apply_contract(result, contract, id_column, scorer.spec)
    out.parent.mkdir(parents=True, exist_ok=True)
    temporary = out.with_name(f".{out.name}.part")
    try:
        if out.suffix.lower() == ".csv":
            sha = core.write_csv(result, temporary)
        else:
            result.write_parquet(temporary)
            sha = core.sha256_file(temporary)
        replace(temporary, out)
    except PermissionError as error:
        raise PipelineError(
            f"{out.name} cannot be written. Close it in other programs, such as Excel, and try again.",
            "file_open",
        ) from error
    finally:
        temporary.unlink(missing_ok=True)
    manifest = {
        "created": now(),
        "model": scorer.name,
        "model_name": scorer.manifest.get("name"),
        "model_version": scorer.version,
        "run_id": scorer.run,
        **request,
        "reasons": reasons,
        "input": origin["name"],
        "rows": result.height,
        "output_sha256": sha,
        "columns": result.columns,
        "renamed": renamed,
        "run_key": run_key,
        "notes": notes,
    }
    write_json(manifest_path, manifest)
    return {**manifest, "path": str(out), "unchanged": False}


def refuse_same_file(out: str | Path, *inputs: str | Path) -> None:
    for path in map(Path, inputs):
        if path.resolve() == Path(out).resolve():
            raise PipelineError(f"{path.name} is also the input. Write to another file.", "usage")


def open_source(source: Path, folder: Path, options: dict) -> tuple[pl.LazyFrame, dict]:
    """Open any supported file for reading. Parquet is read in place; other formats are copied first.

    With `dialect` in the options the file is a copy lowcodeml made at import, so nothing is detected again.
    """
    if "dialect" in options:
        return core.scan(source, options["dialect"]), {
            "name": source.name,
            "sha256": core.sha256_file(source),
        }
    if source.suffix.lower() == ".parquet" and source.is_file() and not options.get("sql"):
        return core.scan(source), {"name": source.name, "sha256": core.sha256_file(source)}
    defaults = {"sheet": None, "header_row": 1, "separator": None, "encoding": None, "sql": None}
    copy, meta = tables._copy_in(source, folder, {**defaults, **options})
    return core.scan(copy, meta["dialect"]), meta["source"]


def _check_ids(ids: pl.Series) -> None:
    if ids.null_count():
        raise PipelineError(f"{ids.null_count():,} row(s) have no id.", "contract")
    repeated = ids.filter(ids.is_duplicated())
    if repeated.len():
        examples = ", ".join(map(str, repeated.unique().head(5).to_list()))
        raise PipelineError(
            f"{repeated.n_unique():,} id(s) appear more than once, for example {examples}.", "contract"
        )


def apply_contract(result: pl.DataFrame, contract: str | Path, id_column: str | None, spec: dict):
    """Make the output match an example file: same columns, same order, and exactly the same ids.

    One probability per class may be named after the class alone (`gold`) or with the target (`medal_gold`).
    """
    with tempfile.TemporaryDirectory(prefix="lowcodeml-") as folder:
        lf, _ = open_source(Path(contract), Path(folder), {})
        example = lf.drop(ROW).collect()
    if not id_column or id_column not in example.columns:
        raise PipelineError(
            f"The output contract needs the id column '{id_column or 'none set'}'.", "contract"
        )
    renamed: dict[str, str] = {}
    wanted = [c for c in example.columns if c not in result.columns]
    spare = [c for c in result.columns if c not in example.columns]
    by_class = {}
    if core.is_multiclass(spec):
        for label, column in zip(spec["classes"], core.probability_columns(spec), strict=True):
            named = [n for n in (label, f"{spec['target']}_{label}") if n in wanted]
            if column in spare and named:
                by_class[column] = named[0]
    if len(wanted) == 1 and len(spare) == 1:
        renamed = {spare[0]: wanted[0]}
    elif wanted and set(by_class.values()) == set(wanted):
        renamed = by_class
    elif wanted:
        raise PipelineError(
            f"The output contract expects columns that are not produced: {', '.join(wanted)}.", "contract"
        )
    expected = example[id_column].cast(pl.String).str.strip_chars()
    actual = result[id_column].cast(pl.String)
    missing, extra = set(expected) - set(actual), set(actual) - set(expected)
    if missing or extra:
        details = [{"id": i, "message": "missing from the predictions"} for i in sorted(missing)[:10]]
        details += [{"id": i, "message": "not in the contract"} for i in sorted(extra)[:10]]
        raise PipelineError(
            f"The ids do not match the contract: {len(missing):,} missing, {len(extra):,} unexpected.",
            "contract",
            details,
        )
    return result.rename(renamed).select(example.columns), renamed
