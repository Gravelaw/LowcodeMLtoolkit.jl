"""Export a run as a small Python project that reproduces it without Ithax-ML installed."""

from __future__ import annotations

import shutil
import uuid
from importlib import metadata
from pathlib import Path

from . import as_shown, originals, pretrained, store_files
from . import data as tables
from . import portable as core
from . import portable_network as pn
from . import portable_sources as ps
from .forecasting import pf
from .portable import PipelineError
from .project import Store, read_json, replace, write_json
from .scoring import Scorer, refuse_same_file, score_file
from .training import GROUP_NAMES, get_run, get_split, rows_known_to, test_rows

# Both scripts are templates: names in single braces are filled in, double braces stay.
SCRIPT_START = '''\
"""Reproduce {label} (run {run}) of project "{project}" from the data files.

    uv run run.py        or: pip install . && python run.py

Everything the pipeline does is in portable.py. The settings are in pipeline.json.
"""

import json
import os
import sys
from pathlib import Path

for stream in (sys.stdout, sys.stderr):  # Windows writes to a file in letters that lack many signs
    stream.reconfigure(encoding="utf-8")
HERE = Path(__file__).resolve().parent
plan = json.loads((HERE / "pipeline.json").read_text(encoding="utf-8"))
for name in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS"):  # before numpy is loaded
    os.environ[name] = str(plan["spec"]["threads"])

import portable as pipeline  # noqa: E402

spec, expected = plan["spec"], plan["expected"]
code = HERE / "steps.py"

# 1. The data must be the data the run was trained on.
train_file = HERE / "data" / plan["train"]["file"]
if pipeline.sha256_file(train_file) != plan["train"]["sha256"]:
    sys.exit(f"{{train_file}} is not the file this run was trained on.")

# 2. Read every row, apply the chosen types and the table steps.
rows = pipeline.scan(train_file, plan["train"]["dialect"])
table, _ = pipeline.training_table(rows, plan["types"], plan["steps"], plan["target"], code, plan["event"],
    spec.get("outcomes"),
)

'''
COMPARE = '''\
def compared(predictions):
    """What to say about the predictions beside the original ones, and whether they are the same."""
    if pipeline.write_csv(predictions, HERE / "predictions.csv") == expected["predictions_sha256"]:
        return "identical to the original", True
    original = HERE / "expected-predictions.csv"
    if not original.is_file() or pipeline.sha256_file(original) != expected["predictions_sha256"]:
        return "NOT identical", False
    # The same multiplication can end in another last digit, even twice on one computer. That is no other answer.
    pl = pipeline.pl
    ours, theirs = (pl.read_csv(f, infer_schema=False) for f in (HERE / "predictions.csv", original))
    if ours.columns != theirs.columns or ours.height != theirs.height:
        return "NOT identical", False
    for name in ours.columns:
        both = pl.DataFrame({{"a": ours[name], "b": theirs[name]}}).filter(pl.col("a").ne_missing(pl.col("b")))
        # Whole numbers and labels must be equal: one of them can name a person.
        a, b = (both[c].str.extract(r"^(-?\\d+(?:\\.\\d+|(?:\\.\\d+)?e[+-]?\\d+))$").cast(pl.Float64) for c in "ab")
        if not ((a - b).abs() <= 1e-9 * b.abs().clip(1)).fill_null(False).all():
            return "NOT identical", False
    return "the same but for the last digits: every number is within a billionth of the original", True


'''
EACH_ONCE = """\
if once := spec.get("once"):
    table = table.with_columns(pipeline.once_each(once).alias(spec["weight"]))
"""
SPLIT_AGAIN = (
    """\
# 3. Recreate the split: the same rows are set aside for the test.
folds = pipeline.assign_folds(table, spec["split"], plan["event"] or spec["target"], plan.get("test_rows"))
if pipeline.folds_checksum(table[pipeline.ROW].to_numpy(), folds) != expected["split_checksum"]:
    sys.exit("The split differs from the original run.")
table = table.with_columns(pipeline.pl.Series(pipeline.FOLD, folds)).filter(
    pipeline.pl.col(pipeline.FOLD) != pipeline.TEST
)
"""
    + EACH_ONCE
    + "\n"
)
SCORE_AGAIN = (
    COMPARE
    + """\
if plan["score"]:
    if asked := plan["score"].get("under_way"):  # rows that have been there for a while
        fitted = pipeline.ask_under_way(fitted, asked["since"], asked["ahead"])
        spec = fitted["spec"]
    new_rows = pipeline.load_for_scoring(HERE / "data" / plan["score"]["file"], plan["score"]["dialect"], spec, code)
    predictions, _ = pipeline.predictions_table(fitted, new_rows, plan["score"]["output"])
    for note in pipeline.rule_notes(spec, new_rows):
        print(f"warning: {{note}}")
    if (named := HERE / "category-names.json").is_file():  # categories that no training row had
        for note in pipeline.expected_notes(fitted, new_rows, json.loads(named.read_text(encoding="utf-8"))):
            print(note)
    for left in spec.get("rules_not_checked", []):
        print(f"not checked: {{left['rule']}}, because {{left['why']}}")
    names = plan["score"]["columns"]
    predictions = predictions.rename(names["rename"]).select(names["order"])
    said, same = compared(predictions)
    print(f"predictions.csv: {{predictions.height}} rows, {{said}}")
    problems += not same

if problems:
    print("The same results are promised for the same package versions, operating system and processor type:")
    print(json.dumps(expected["environment"], indent=2))
sys.exit(1 if problems else 0)
"""
)
RUN_SCRIPT = (
    SCRIPT_START
    + SPLIT_AGAIN
    + """\
# 4. Cross-validate. Preparation is learned from the training rows of each fold.
gaps = pipeline.np.full(table.height, pipeline.np.nan)  # how far each answer was off, for the ranges
scores, *_ = pipeline.cross_validate(table, spec, **({{"gaps": gaps}} if spec.get("range") else {{}}))
problems = 0
for metric, value in pipeline.summarize(scores).items():
    before = expected["validation"][metric]["mean"]
    same = abs(value["mean"] - before) <= 1e-9 * max(1.0, abs(before))
    problems += not same
    print(f"{{metric:10}} {{value['mean']:.6f}}  {{'matches the run' if same else f'DIFFERS from {{before:.6f}}'}}")

# 5. Refit on all development rows and predict.
fitted = pipeline.fit_pipeline(table, spec)
if spec.get("range") and (found := pipeline.learn_range(table, spec, gaps)[0]):
    fitted["around"] = found
"""
    + SCORE_AGAIN
)
PATTERN_SCRIPT = (
    SCRIPT_START
    + """\
# 3. Leave out the rows that were set aside for a test, if there were any.
if spec["split"]:
    folds = pipeline.assign_folds(table, spec["split"], plan["target"], plan.get("test_rows"))
    table = table.filter(pipeline.pl.Series(folds != pipeline.TEST))
if pipeline.folds_checksum(table[pipeline.ROW].to_numpy(), 0.0 * table[pipeline.ROW].to_numpy()) != expected["rows_checksum"]:
    sys.exit("The rows differ from the original run.")
"""
    + EACH_ONCE
    + """
# 4. Learn from all rows, then again from random halves to see how stable the answer is.
fitted = pipeline.fit_pipeline(table, spec)
problems = 0
for metric, value in pipeline.summarize(pipeline.check_patterns(table, spec, fitted)).items():
    before = expected["validation"][metric]["mean"]
    same = abs(value["mean"] - before) <= 1e-9 * max(1.0, abs(before))
    problems += not same
    print(f"{{metric:10}} {{value['mean']:.6f}}  {{'matches the run' if same else f'DIFFERS from {{before:.6f}}'}}")
answers, _ = pipeline.predictions_table(fitted, table, "both")
pipeline.write_csv(answers, HERE / "answers.csv")
print(f"answers.csv: {{answers.height}} rows")

"""
    + SCORE_AGAIN
)

FORECAST_SCRIPT = (
    '''\
"""Reproduce {label} (run {run}) of project "{project}" from the data files.

    uv run run.py        or: pip install . && python run.py

Everything the forecast does is in portable_forecast.py and portable.py. The settings are in pipeline.json.
"""

import json
import os
import sys
from pathlib import Path

for stream in (sys.stdout, sys.stderr):  # Windows writes to a file in letters that lack many signs
    stream.reconfigure(encoding="utf-8")
HERE = Path(__file__).resolve().parent
plan = json.loads((HERE / "pipeline.json").read_text(encoding="utf-8"))
for name in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS"):  # before numpy is loaded
    os.environ[name] = str(plan["spec"]["threads"])

import portable as pipeline  # noqa: E402
import portable_forecast as forecasting  # noqa: E402

spec, expected = plan["spec"], plan["expected"]
code = HERE / "steps.py"

# 1. The data must be the data the run was trained on.
train_file = HERE / "data" / plan["train"]["file"]
if pipeline.sha256_file(train_file) != plan["train"]["sha256"]:
    sys.exit(f"{{train_file}} is not the file this run was trained on.")

# 2. Read every row, apply the chosen types and the table steps.
rows = pipeline.scan(train_file, plan["train"]["dialect"])
table, _ = pipeline.training_table(rows, plan["types"], plan["steps"], spec["target"], code)

# 3. Recreate the windows: the last periods are set aside for the test.
folds = forecasting.assign_windows(table, spec["split"])
if pipeline.folds_checksum(table[pipeline.ROW].to_numpy(), folds) != expected["split_checksum"]:
    sys.exit("The windows differ from the original run.")
table = table.filter(pipeline.pl.Series(folds != pipeline.TEST))

# 4. Forecast every window from the periods before it, then learn from all development periods.
tested, fitted = forecasting.cross_validate_rows(table, spec)
problems = 0
for metric, value in pipeline.summarize(tested["scores"]).items():
    before = expected["validation"][metric]["mean"]
    same = abs(value["mean"] - before) <= 1e-9 * max(1.0, abs(before))
    problems += not same
    print(f"{{metric:10}} {{value['mean']:.6f}}  {{'matches the run' if same else f'DIFFERS from {{before:.6f}}'}}")

'''
    + COMPARE
    + """\
# 5. Forecast the periods after the end of the chosen history.
if plan["score"]:
    source = pipeline.scan(HERE / "data" / plan["score"]["file"], plan["score"]["dialect"])
    predictions, _, _ = forecasting.forecast_rows(fitted, forecasting.prepare_history(source, spec, code))
    said, same = compared(predictions)
    print(f"predictions.csv: {{predictions.height}} rows, {{said}}")
    problems += not same

if problems:
    print("The same results are promised for the same package versions, operating system and processor type:")
    print(json.dumps(expected["environment"], indent=2))
sys.exit(1 if problems else 0)
"""
)

PREDICT_SCRIPT = '''\
"""Predict from new files of the original tables: one CSV (UTF-8) or Parquet file for each.

    uv run predict.py patients=new-patients.csv visits=visits.csv

The tables are read with the types and fixes they had, put together by the query in sources.sql, and given to the model
in model.json. The result is in new-predictions.csv.
"""

import json
import os
import sys
import tempfile
from pathlib import Path

for stream in (sys.stdout, sys.stderr):  # Windows writes to a file in letters that lack many signs
    stream.reconfigure(encoding="utf-8")
HERE = Path(__file__).resolve().parent
fitted = json.loads((HERE / "model.json").read_text(encoding="utf-8"))
recipe = json.loads((HERE / "sources.json").read_text(encoding="utf-8"))
recipe["query"] = (HERE / "sources.sql").read_text(encoding="utf-8")
for name in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS"):  # before numpy is loaded
    os.environ[name] = str(fitted["spec"]["threads"])

import portable as pipeline  # noqa: E402
import portable_sources as sources  # noqa: E402

given = dict(a.partition("=")[::2] for a in sys.argv[1:])
if set(given) != set(recipe["tables"]):
    sys.exit("Give one file for each table: " + " ".join(f"{name}=FILE" for name in recipe["tables"]))
names = HERE / "names.json"
if names.is_file():
    groups = json.loads(names.read_text(encoding="utf-8"))
    fitted["spec"]["group_names"] = {key: str(value["name"]) for key, value in groups.items()}
said = {}
try:
    tables = {name: pipeline.scan(path, recipe["tables"][name]["dialect"]) for name, path in given.items()}
    with tempfile.TemporaryDirectory() as folder:
        rows = pipeline.scan(sources.put_together(recipe, tables, Path(folder), said))
        if fitted["spec"]["task"] == "forecasting":
            import portable_forecast as forecasting

            history = forecasting.prepare_history(rows, fitted["spec"], HERE / "steps.py")
            predictions = forecasting.forecast_rows(fitted, history)[0]
        else:
            frame = pipeline.prepare_for_scoring(rows, fitted["spec"], HERE / "steps.py")
            predictions = pipeline.predictions_table(fitted, frame, "both")[0]
            if (named := HERE / "category-names.json").is_file():  # categories that no training row had
                known = json.loads(named.read_text(encoding="utf-8"))
                said |= dict(enumerate(pipeline.expected_notes(fitted, frame, known)))
except pipeline.PipelineError as error:
    sys.exit(str(error))
pipeline.write_csv(predictions, HERE / "new-predictions.csv")
for sentence in said.values():
    print(sentence)
print(f"new-predictions.csv: {predictions.height} rows")
'''

README = """\
# {label}

Exported from the Ithax-ML project "{project}", run {run}. It does not need Ithax-ML.

    uv run run.py

The script reads `data/`, repeats the training and its checks, and {what}.
It ends with exit code 0 only if everything matches the original run. A number with decimals may be off by a billionth,
which the script then says.

| File | What it is |
| --- | --- |
| `run.py` | the steps, in order |
| {engine} | the functions they use, exactly as they were when the run was trained |
| `pipeline.json` | types, steps, features, settings and expected results |
| `checksums.json` | SHA-256 of every file in this folder |
{tables}{origins}"""
TABLES = """\
| `predict.py`, `sources.sql`, `sources.json`, `portable_sources.py`, `model.json` | predictions from new files of the original tables |

To predict new rows from the original tables: `uv run predict.py {files}`
"""


def _origins(spec: dict, split: dict) -> str:
    """Inputs that were made before they were in the table. This folder holds the result, not how it was made."""
    made = {c: t for c, t in split.get("came_from", {}).items() if c in spec["inputs"]}
    if not made:
        return ""
    return "\n## Where the inputs came from\n\n" + "".join(f"- `{c}`: {t}\n" for c, t in made.items())


def export_run(
    store: Store,
    run_id: str | int,
    out: str | Path | None = None,
    *,
    score_table: str | None = None,
    output="label",
    contract: str | Path | None = None,
    since: str | None = None,
    ahead: float | None = None,
    format: str = "project",
) -> dict:
    """Write the project folder. With `score_table`, it also reproduces the predictions for that table, with
    `since` and `ahead` for rows already under way.

    For a drawn network, `format` can also be "pytorch", for its code with its weights and a short script that goes on
    learning, or "onnx", for a file that programs in other languages read.

    Without `out` the folder is exports/run-0001, then run-0001-2 and so on. It appears only when complete.
    """
    from . import exchange

    run = get_run(store, run_id)
    if format not in exchange.FORMATS:
        raise PipelineError(f"format must be one of: {', '.join(exchange.FORMATS)}.", "usage")
    if format != "project" and (score_table or contract or since or ahead):
        raise PipelineError("Only the Python project repeats predictions for a table.", "usage")
    if contract and not score_table:
        raise PipelineError(
            "A contract checks the rows that are predicted, so it needs a table for them.", "usage"
        )
    if out:
        final = Path(out)
        if final.exists() and (not final.is_dir() or any(final.iterdir())):
            raise PipelineError(f"{final} already exists and is not empty.", "exists")
        final.parent.mkdir(parents=True, exist_ok=True)
    else:
        final = store.path / "exports" / f"run-{run['id']}{'' if format == 'project' else f'-{format}'}"
    work = (final.parent if out else store.work_folder()) / f".export-{uuid.uuid4().hex}"
    try:
        if format == "project":
            result = _build(store, run, work, score_table, output, contract, since, ahead)
        else:
            result = (exchange.write_pytorch if format == "pytorch" else exchange.write_onnx)(
                store, run, work
            )
        if out and final.exists():
            final.rmdir()  # empty, checked above
        copy, base = 1, final.name
        while not out and final.exists():
            copy += 1
            final = final.with_name(f"{base}-{copy}")
        final.parent.mkdir(exist_ok=True)
        replace(work, final)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    store.audit("run exported", run=run["id"], files=len(result), format=format)
    return {"run": run["id"], "path": str(final), "files": result}


def _build(
    store: Store, run: dict, out: Path, score_table: str | None, output: str, contract, since=None, ahead=None
) -> list[str]:
    pattern = run["task"] in core.PATTERN_TASKS
    split = run if pattern else get_split(store, run["split"])
    source = store.path / "runs" / run["id"]
    (out / "data").mkdir(parents=True)
    spec = read_json(source / "model.json")["spec"]
    if (source / GROUP_NAMES).is_file():
        spec["group_names"] = Scorer(source).spec["group_names"]

    snapshot = store.path / "data" / split["snapshot"]
    meta = read_json(snapshot / "meta.json")
    train_name = _copy_rows(tables.checked_source(store, split["snapshot"]), out / "data" / "train")
    plan = {
        "spec": spec,
        "types": {c: core.read_as(t) for c, t in split["types"].items()},
        "steps": split["steps"],
        # Without a split, rows with a missing target were used too.
        "target": split["target"] if run["split"] else None,
        "event": split["event"]["column"] if split.get("event") else None,
        "train": {
            "file": train_name,
            "sha256": core.sha256_file(out / "data" / train_name),
            "dialect": meta["dialect"],
            "original": meta["source"],
        },
        "score": None,
        **({"test_rows": test_rows(store, run["split"])} if (spec["split"] or {}).get("keep") else {}),
        "expected": {
            **({"rows_checksum": run["rows_checksum"]} if pattern else {"split_checksum": split["checksum"]}),
            # Without scores that were added or worked out again later: the export repeats the training.
            "validation": read_json(store.path / "runs" / run["id"] / "run.json")["summary"],
            "environment": run["environment"],
        },
    }
    if (source / originals.FILE).is_file():
        _add_sources(source, out)
    if score_table:
        score_meta = tables.table_meta(store, score_table)
        scorer = Scorer(source, f"run {run['id']}")
        shown = as_shown.for_scorer(store, scorer, score_table, more=[since] if since else [])
        if shown.fixes:  # the folder has the rows with the fixes of the table made
            score_name = "score.parquet"
            store_files.save_as(shown.lf.drop(core.ROW), out / "data" / score_name)
        else:
            score_name = _copy_rows(tables.checked_source(store, score_meta["id"]), out / "data" / "score")
        result = score_table_file(
            store,
            scorer,
            score_table,
            out / "predictions.csv",
            output=output,
            contract=contract,
            since=since,
            ahead=ahead,
        )
        (out / "predictions.csv.manifest.json").unlink()
        dialect = {} if shown.fixes else score_meta["dialect"]
        if names := result.get("read_as"):  # this folder knows the names of the model only
            rows = core.scan(out / "data" / score_name, dialect).drop(core.ROW).rename(names)
            store_files.save_as(rows, out / "data" / "renamed.parquet")
            (out / "data" / score_name).unlink()
            score_name, dialect = "score.parquet", {}
            (out / "data" / "renamed.parquet").rename(out / "data" / score_name)
        plan["score"] = {
            "file": score_name,
            "dialect": dialect,
            "output": output,
            **({"under_way": scorer.under_way} if scorer.under_way else {}),
            "columns": {"rename": result["renamed"], "order": result["columns"]},
        }
        plan["expected"]["predictions_sha256"] = result["output_sha256"]
        (out / "predictions.csv").replace(out / "expected-predictions.csv")

    forecasts = run["task"] == "forecasting"
    engine = ["portable.py", *([Path(pf.__file__).name] if forecasts else [])]
    if core.needs_torch(run["spec"]):
        engine.append(Path(pn.__file__).name)
    if pretrained.pack(read_json(source / "model.json")["model"], out):
        engine.append("portable_chronos.py")
    for name in (*engine, "steps.py", "metrics.py"):
        if name in engine or (source / name).is_file():
            shutil.copyfile(source / name, out / name)
    write_json(out / "pipeline.json", plan)
    if away := (run.get("expected") or {}).get("columns"):
        known = run.get("codes", {})
        named = {one["column"]: known.get(one["column"], {}).get("names", {}) for one in away}
        write_json(out / "category-names.json", named)
    names = {"label": run["label"], "run": run["id"], "project": store.manifest()["name"]}
    what = "writes the same `predictions.csv`" if score_table else "checks the validation scores"
    names["engine"] = " and ".join(f"`{name}`" for name in engine)
    behind = ""
    if (out / "sources.sql").is_file():
        recipe = read_json(out / originals.FILE)
        behind = TABLES.format(
            files=" ".join(f'"{n}={n}.csv"' if " " in n else f"{n}={n}.csv" for n in recipe["tables"])
        )
    script = PATTERN_SCRIPT if pattern else FORECAST_SCRIPT if forecasts else RUN_SCRIPT
    (out / "run.py").write_text(script.format(**names), encoding="utf-8", newline="\n")
    (out / "README.md").write_text(
        README.format(**names, what=what, tables=behind, origins=_origins(spec, split)),
        encoding="utf-8",
        newline="\n",
    )
    (out / "pyproject.toml").write_text(_pyproject(run, bool(behind)), encoding="utf-8", newline="\n")
    files = sorted(p for p in out.rglob("*") if p.is_file())
    write_json(out / "checksums.json", {p.relative_to(out).as_posix(): core.sha256_file(p) for p in files})
    return [p.relative_to(out).as_posix() for p in files]


def _copy_rows(file: Path, to: Path) -> str:
    """Copy imported rows to a place without an ending, for scripts that read CSV and Parquet. Returns the name."""
    if file.suffix == store_files.FORMS["duckdb"]:
        out = to.with_name(f"{to.name}.parquet")
        store_files.save_as(store_files.scan(file), out)
    else:
        out = to.with_name(to.name + file.suffix)
        shutil.copyfile(file, out)
    return out.name


def _add_sources(source: Path, out: Path) -> None:
    """What is needed to predict from new files of the original tables: the query, and a small loader."""
    recipe = read_json(source / originals.FILE)
    (out / "sources.sql").write_text(recipe["query"].rstrip() + "\n", encoding="utf-8", newline="\n")
    write_json(out / originals.FILE, recipe)
    for name in ("model.json", GROUP_NAMES):
        if (source / name).is_file():
            shutil.copyfile(source / name, out / name)
    shutil.copyfile(ps.__file__, out / "portable_sources.py")
    (out / "predict.py").write_text(PREDICT_SCRIPT, encoding="utf-8", newline="\n")


def score_table_file(
    store: Store,
    scorer: Scorer,
    table: str,
    out: Path,
    *,
    output="label",
    contract=None,
    reasons=0,
    run_key=None,
    recorder=None,
    with_ids=False,
    plan=None,
    since=None,
    ahead=None,
    rejects=None,
    rename=None,
) -> dict:
    """Score a table that is already in the project, as its page shows it: with its own fixes, see `as_shown`."""
    meta = tables.table_meta(store, table)
    source = tables.checked_source(store, meta["id"])
    shown = as_shown.for_scorer(store, scorer, table, rename, [since] if since else [])
    chosen = {
        "output": output,
        "contract": contract,
        "reasons": reasons,
        "run_key": run_key,
        "recorder": recorder,
        "with_ids": with_ids,
        "plan": plan,
        "since": since,
        "ahead": ahead,
        "rejects": rejects,
        "known_rows": lambda sha: rows_known_to(store, scorer.run, sha, meta["id"], scorer.sha256),
        "rename": shown.names,
    }
    if shown.fixes:
        origin = {
            "name": source.name,
            "sha256": meta["source"]["sha256"],
            "fixes": shown.fixes,
            "notes": shown.notes,
        }
        return score_file(scorer, source, out, **chosen, originals=lambda _: (shown.lf, origin))
    options = {"dialect": meta["dialect"]}
    if source.suffix in store_files.FORMS.values():
        options["sha256"] = meta["source"]["sha256"]
    return score_file(scorer, source, out, **chosen, options=options)


def score_originals(
    store: Store | None,
    scorer: Scorer,
    given: dict[str, str | Path],
    out: str | Path,
    *,
    file_options: dict | None = None,
    **options,
) -> dict:
    """Score new files of the tables behind the table that a model learned from: {"patients": file or table, ...}.
    Options are those of `score_file`."""
    refuse_same_file(out, *(p for p in given.values() if p and Path(p).is_file()))
    if options.pop("rename", None):
        raise PipelineError(originals.OWN_NAMES, "usage")
    rows, said = originals.open_originals(store, scorer.folder, given, file_options), {}

    def opened(folder: Path) -> tuple:
        lf, origin = rows(folder)
        said.update(origin)
        return lf, origin

    def known(_sha: str) -> list[str]:
        if not (store and said["learned"]):
            return []
        try:
            run = get_run(store, scorer.run)
        except PipelineError:
            return []  # the model is from another project
        return rows_known_to(store, run["id"], said["sha256"], run["snapshot"])

    return score_file(scorer, "tables", out, known_rows=known, originals=opened, **options)


def note_scoring(store: Store, scorer: Scorer, source: str, result: dict) -> None:
    """Write in the project's log that rows were scored. Repeating the same request scores nothing."""
    if not result["unchanged"]:
        store.audit("rows scored", model=scorer.name, source=source, rows=result["rows"])


def _pyproject(run: dict, tables: bool = False) -> str:
    wanted = ["polars", "numpy", "scikit-learn", "scipy", "threadpoolctl"]
    chooses = run["model"] != "baseline" and run["spec"]["prep"].get("select", "all") != "all"
    needed = set(core.packages(run["spec"])) | (
        {"lightgbm"} if chooses else set()
    )  # it also ranks the columns
    if core.needs_torch(run["spec"]):  # the export trains it again
        needed.add("torch")
    wanted += sorted(needed)
    packages = run["environment"]["packages"]
    if tables:
        wanted.append("duckdb")
        packages = {"duckdb": metadata.version("duckdb"), **packages}
    # What follows a plus, as in 2.6.0+cu126, says where a package came from. PyPI does not know it.
    pins = "".join(
        f'  "{name}=={packages[name].partition("+")[0]}",\n' for name in wanted if name in packages
    )
    python = ".".join(run["environment"]["python"].split(".")[:2])
    return (
        f'[project]\nname = "run-{run["id"]}"\nversion = "1.0.0"\nrequires-python = "=={python}.*"\n'
        f"dependencies = [\n{pins}]\n\n[tool.uv]\npackage = false\n"
    )
