"""Registered models: versioned, checkable bundles, a production pointer with rollback, and drift checks."""

from __future__ import annotations

import hashlib
import json
import math
import re
import shutil
import tempfile
import zipfile
import zlib
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path

import numpy as np
import polars as pl

from . import (
    against,
    answer_rules,
    as_shown,
    card,
    forecasting,
    insight,
    model_names,
    not_in_data,
    originals,
    own_code,
    patterns,
    portable_chronos,
    pretrained,
    rare,
    related,
    renames,
    scores,
    store_files,
    versions,
)
from . import data as tables
from . import portable as core
from .described import shared_labels
from .notes import in_words
from .portable import ROW, PipelineError
from .project import Store, check_name, file_lock, now, read_json, replace, write_json
from .scoring import Scorer, open_source
from .summary import LEVELS, cautions, relies, verdict
from .target import words as target_words
from .training import (
    GROUP_NAMES,
    _beats,
    get_run,
    get_split,
    learned,
    raw_inputs,
    score_words,
    simple_on_test,
    simplest,
    suspect_words,
)
from .typed import command
from .words import plural

BUNDLE_FORMAT = 1
GOLDEN_ROWS = 20
MIN_DRIFT_ROWS = 1000
BASELINE_ROWS = 100_000  # rows behind the usual predictions of the final model
ROLLED_BACK = "model rolled back"
WITHDRAWN, PUT_BACK = "model taken out of use", "model put back into use"
ELSEWHERE = "Not known: this model was trained in another project."


# ---- making a bundle


def register(
    store: Store,
    run_id: str | int,
    name: str,
    meant_for: str | None = None,
    not_meant_for: str | None = None,
    contact: str | None = None,
) -> dict:
    """Package a run as the next version of a model. A version never changes afterwards. What it is meant for and not
    meant for, and whom to ask, go into its card. Left out, they are those of the version before."""
    name = check_name(name, "model name")
    run = get_run(store, run_id)
    source = store.path / "runs" / run["id"]
    pattern = run["task"] in core.PATTERN_TASKS
    split = None if pattern else get_split(store, run["split"])
    spec = run["spec"]
    about = {"task": run["task"], "target": spec["target"], "event": _event(spec)}
    _same_kind(store.path / "models" / name, {**about, "classes": spec.get("labels") or spec["classes"]})
    given = {"meant_for": meant_for, "not_meant_for": not_meant_for, "contact": contact}
    uses = card.asked(given, card.newest(store.path / "models" / name))
    if (source / "steps.py").is_file() and any(s["op"] == "python" for s in run["spec"].get("steps", [])):
        own_code.require(source / "steps.py")  # before the copy, so that the question names a file that stays
    (store.path / "models" / name).mkdir(parents=True, exist_ok=True)
    with store.new_folder(f"models/{name}") as work:
        for file in ("model.json", *ENGINES, "steps.py", GROUP_NAMES, originals.FILE):
            if (source / file).is_file():
                shutil.copyfile(source / file, work / file)
        pretrained.pack(read_json(work / "model.json")["model"], work)  # so that a version works anywhere
        scorer = Scorer(work, name)
        dev = None
        if pattern:
            answers = store_files.read(source / "rows")
            weight = told = core.row_weights(answers, {"weight": scorer.spec.get("weight") and "weight"})
            rows, answers = answers[ROW], _names(answers["answer"], run["task"])
        else:
            dev = store_files.read(tables.split_file(store, run["split"], "dev"))
            rows = dev[ROW]
            oof = store_files.read(source / "oof")
            weight, answers = core.row_weights(dev, scorer.spec), oof["predicted"]
            told = core.row_weights(oof, {"weight": "weight" if scorer.spec.get("weight") else None})
        if (source / insight.CENTER).is_file():  # the version gives the same reasons as its run
            shutil.copyfile(source / insight.CENTER, work / insight.CENTER)
        elif not pattern and not scorer.forecasts:
            write_json(
                work / insight.CENTER, insight.background(store, run["split"], scorer.fitted, older=True)
            )
        raw = raw_inputs(store, split or run, core.read_inputs(scorer.spec), rows)
        write_json(work / "golden.json", _golden(scorer, raw, dev))
        baseline = make_baseline(as_read(raw.drop(ROW), scorer.spec), answers, weight, told)
        read_from = core.names_before(scorer.spec["steps"], scorer.spec["inputs"])
        for column, rules in core.expected_of(
            scorer.fitted
        ).items():  # they are counted apart, not as a shift
            if shape := baseline["columns"].get(read_from.get(column, column)):
                shape["expected"] = [*rules]
        if dev is not None and not scorer.forecasts:
            some = core.some_rows(dev.height, BASELINE_ROWS, 0)
            much = None if weight is None else weight[some]
            baseline["prediction_final"] = _shape(_answers(scorer, dev[some]), much)
        if not scorer.forecasts:
            baseline["learned"] = learned(store, run, scorer)
        baseline["as_text"] = [
            c
            for c in dict.fromkeys(
                filter(None, (scorer.spec.get("id"), *core.as_names(scorer.spec.get("within"))))
            )
            if (kept := raw.get_column(read_from.get(c, c), default=None)) is not None
            and kept.dtype.is_integer()
            and (kept.abs().max() or 0) > tables.EXACT
        ]
        baseline["shared"] = shared_labels(
            raw, core.read_inputs(scorer.spec), _people(raw, dev, split, scorer.spec)
        )
        if scorer.forecasts:
            until = int(
                forecasting.pf.period_numbers(dev[scorer.spec["split"]["time"]], scorer.spec["split"]).max()
            )
            baseline |= {"mase": [f["mase"] for f in run["folds"]], "trained_until": until}
        write_json(work / "baseline.json", baseline)
        looks = split["evaluations"] if split else []
        evaluation = next((e for e in looks if e["run"] == run["id"] and "scores" in e), None)
        manifest = {
            "bundle_format": BUNDLE_FORMAT,
            "name": name,
            "created": now(),
            "run": run["id"],
            "label": run["label"],
            "task": run["task"],
            "inputs": (needed := core.read_inputs(scorer.spec)),
            "made_by": _made_by(store, run["snapshot"], needed, split or {}),
            "target": scorer.spec["target"],
            "classes": scorer.spec.get("labels") or scorer.spec["classes"],
            "event": _event(scorer.spec),
            **({"codes": run["codes"]} if run.get("codes") else {}),
            **({"expected": run["expected"]} if run.get("expected") else {}),
            "threshold": scorer.spec["threshold"],
            "forecast": _forecast_facts(scorer.spec) if scorer.forecasts else None,
            **({"weights": _weights(run, evaluation)} if "weights" in run else {}),
            "metric": run["metric"],
            "validation": {m: v["mean"] for m, v in run["summary"].items()},
            "validation_error": errors(run["summary"], len(run["folds"])),
            "test": evaluation and evaluation["scores"],
            "lineage": {
                "source": {
                    k: v
                    for k, v in tables.named_now(store, run["table"], run["snapshot"]).items()
                    if k != "made"
                },
                "table": run["table"],
                "snapshot": run["snapshot"],
                "split": run["split"],
                "split_checksum": run["split_checksum"],
                "portable_sha256": run["portable_sha256"],
            },
            "environment": run["environment"],
            "seed": scorer.spec["seed"],
            "uses": uses,
            "runs_project_code": scorer.needs_code,
            "notes": [*([] if pattern or not (w := suspect_words(store, run)) else [w]), *run["notes"]],
        }
        (work / "CARD.md").write_text(
            _card(manifest, run, split, cautions(store, run), (evaluation or {}).get("range")),
            encoding="utf-8",
            newline="\n",
        )
        files = sorted(p for p in work.iterdir() if p.is_file())
        manifest["files"] = {p.name: core.sha256_file(p) for p in files}
        write_json(work / "manifest.json", manifest)
    version = int(store.last_folder)
    store.audit("model registered", model=name, version=version, run=run["id"])
    return {"version": version, **manifest}


def _people(raw: pl.DataFrame, dev: pl.DataFrame | None, split: dict | None, spec: dict) -> pl.Series | None:
    """The column that says which rows are about the same person or thing, in the order of the raw rows."""
    if group := (split or {}).get("settings", {}).get("group"):
        found = raw if group in raw.columns else dev
        if group in found.columns:
            return raw.select(ROW).join(found.select(ROW, group), on=ROW, how="left", maintain_order="left")[
                group
            ]
    key = _id_in_file(spec)
    return raw[key] if key in raw.columns else None


def _made_by(store: Store, snapshot: str, inputs: dict, split: dict) -> dict[str, str]:
    """How some of the inputs were made before they were in the table, so that new rows can be prepared alike."""
    if "came_from" in split:
        return {c: split["came_from"][c] for c in inputs if c in split["came_from"]}
    rules = tables.read_json(store.path / "data" / snapshot / "meta.json")["options"].get("rules", {})
    return {c: rules[c] for c in inputs if c in rules}


def _event(spec: dict) -> dict | None:
    """For survival: what may happen, and the time that the chance is about."""
    if not core.is_survival(spec):
        return None
    kept = {k: spec["event"][k] for k in ("column", "value", "ended_by") if k in spec["event"]}
    return kept if core.no_chances(spec) else {**kept, "at": spec["times"][0]}


def _same_kind(home: Path, new: dict) -> None:
    """A name stands for one question. Its users would not notice when it starts to answer another. `new` has the
    facts about the answer as a manifest does."""
    earlier = sorted(p for p in home.glob("*/manifest.json")) if home.is_dir() else []
    if not earlier:
        return
    last, name = read_json(earlier[-1]), home.name
    before, after = ((m["task"], m["target"], sorted(m["classes"] or [])) for m in (last, new))
    if before != after:
        raise PipelineError(
            f"'{name}' answers another question: {last['task']} of '{last['target']}'. This one is {new['task']} "
            f"of '{new['target']}'. Give it a new name.",
            "usage",
        )
    old, event = last.get("event"), new.get("event")
    if old != event:
        said = [f"{e['column']} = {e['value']} by {e['at']:g}" for e in (old, event)]
        raise PipelineError(
            f"'{name}' gives the chance of {said[0]}, and this one that of {said[1]}. Give it a new name.",
            "usage",
        )


def _names(answers: pl.Series, task: str) -> pl.Series:
    """Group numbers are names, so drift counts them like labels. Scores of unusual rows stay numbers."""
    return answers.cast(pl.String) if task == "clustering" else answers


def _forecast_facts(spec: dict) -> dict:
    """What somebody has to know to ask for a forecast: how far it goes, and which columns need a plan."""
    settings = spec["split"]
    facts = {k: settings[k] for k in ("horizon", "every", "time", "group")}
    if settings.get("delay"):
        facts["delay"] = settings["delay"]
    if known := {c: use for c, use in settings.get("known", {}).items() if use in forecasting.pf.reads(spec)}:
        facts["known"] = known
    return facts


def _golden(scorer: Scorer, raw: pl.DataFrame, dev: pl.DataFrame | None) -> dict:
    """Input rows with known answers, to prove that a bundle predicts the same on another machine.

    Each column is shuffled on its own, so no golden row is a real person or record.
    """
    rng = np.random.default_rng(0)
    if scorer.forecasts:  # a history needs its dates in place, so only the other columns are shuffled
        settings = scorer.spec["split"]
        raw = forecasting.known_rows(raw, dev, scorer.fitted)
        fixed = {settings["time"], settings["group"]}
        mixed = [
            raw[c] if c in fixed else raw[c][rng.permutation(raw.height)].alias(c)
            for c in raw.columns
            if c != ROW
        ]
        # The last periods become the plan, so that the columns known in advance are proven too.
        if forecasting.pf.used_ahead(scorer.spec) and (target := scorer.spec["target"]) in raw.columns:
            when = raw.select(ROW).join(
                dev.select(ROW, settings["time"]), on=ROW, how="left", maintain_order="left"
            )
            at = forecasting.pf.period_numbers(when[settings["time"]], settings)
            plan = pl.Series(at > at.max() - forecasting.pf.reach_of(settings))
            mixed = [
                pl.select(pl.when(~plan).then(m)).to_series().alias(target) if m.name == target else m
                for m in mixed
            ]
    else:
        mixed = [raw[c][rng.integers(0, raw.height, GOLDEN_ROWS)].alias(c) for c in raw.columns if c != ROW]
    rows = tables.json_rows(core.as_clocks(pl.DataFrame(mixed), core.read_inputs(scorer.spec)))
    frame, _ = _records(scorer, rows)
    return {"rows": rows, "predicted": scorer.values(frame).tolist()}


def _records(scorer: Scorer, rows: list[dict]) -> tuple[pl.DataFrame, list[str]]:
    frame, notes = scorer.read_records(rows)
    return scorer.frame(frame.lazy(), refuse_unread=False), notes


def _counts(weights: dict) -> str:
    if weights.get("once"):
        return f"Each {weights['once']} counts once, however many rows it has"
    return f"Each row counts by its weight in {weights['column']}"


def _unweighted_lines(manifest: dict, line: Callable) -> list[str]:
    if not (weights := manifest.get("weights")):
        return []
    found = {"Validation": weights["validation_unweighted"], "Final test": weights["test_unweighted"]}
    return [line(f"{name}, every row counted the same", scores) for name, scores in found.items() if scores]


def errors(summary: dict, folds: int) -> dict:
    """How far each average over the folds can be off by chance: its standard error, and the number of folds."""
    if folds < 2:
        return {}
    return {m: {"error": v["sd"] / folds**0.5, "folds": folds} for m, v in summary.items()}


def _weights(run: dict, evaluation: dict | None) -> dict:
    """The column with the weights, how many equal rows would tell as much, and the scores without them."""
    about = {k: v for k, v in run["weights"].items() if k != "summary"}
    about["validation_unweighted"] = {m: v["mean"] for m, v in run["weights"]["summary"].items()}
    about["validation_unweighted_error"] = errors(run["weights"]["summary"], len(run["folds"]))
    return {**about, "test_unweighted": (evaluation or {}).get("unweighted")}


def _card(
    manifest: dict, run: dict, split: dict | None, known: list[dict], looked: dict | None = None
) -> str:
    def line(name: str, scores: dict | None) -> str:
        return (
            f"| {name} | "
            + (", ".join(f"{k} {v:.4g}" for k, v in scores.items()) if scores else "not done")
            + " |"
        )

    lineage = manifest["lineage"]
    if split is None:
        what, checked = core.PATTERN_TASKS[run["task"]], len(run["folds"])
        scores = [line(f"Learned again from {checked} random halves", manifest["validation"])]
        facts, warnings = _pattern_facts(run), []
        facts += [f"- {said}" for said in not_in_data.sentences(run.get("expected"))]
        intro = f"{run['label']}: finds {what}. There is no target, so there is no accuracy to report."
    else:
        scores = [
            line(f"Validation ({len(run['folds'])} folds)", manifest["validation"]),
            line("Final test", manifest["test"]),
            *_unweighted_lines(manifest, line),
            *([f"| Final test, in words | {looked['words']} |"] if looked else []),
        ]
        top = ", ".join(r["feature"] for r in run["explanation"]["permutation"][:5])
        linked = "; ".join(" + ".join(g["features"]) for g in run["explanation"].get("groups") or [])
        how = ", ".join(f"{k.replace('_', ' ')} {v}" for k, v in split["settings"].items() if v is not None)
        facts = [f"- Split: {how}"]
        if weights := manifest.get("weights"):
            facts.append(
                f"- {_counts(weights)}: {weights['rows']:,} rows, about as precise as "
                f"{weights['effective']:,.0f} equal ones"
                + ("" if weights["learned"] else ". Only the scores use it; the model learned without")
            )
        if ways := run["spec"].get("directions"):
            said = ", ".join(f"{name} only {way}" for name, way in ways.items())
            facts.append(f"- Columns that push the answer one way: {said}, while all others stay the same")
        if many := run.get("averaged"):
            own = f", with {', '.join(f'{n:,}' for n in many['trees'])} trees" if "trees" in many else ""
            seeds = many["seeds"]
            facts.append(f"- Average of {len(seeds)} models with the seeds {seeds[0]} to {seeds[-1]}{own}")
        if said := target_words(run["spec"], run.get("scaled_target")):
            facts.append(f"- {said}")
        if made := run.get("made_up"):
            named = zip(made["outcomes"], made["final"]["real"], made["final"]["made_up"], strict=True)
            shown = [f"{m:,} made-up beside {r:,} real rows with {n}" for n, r, m in named if m][:5]
            facts.append(f"- Learned from {'; '.join(shown)} (SMOTE). Scores and tests use real rows only")
        how = core.scale_of({**core.DEFAULT_PREP, **(run["spec"].get("prep") or {})})
        if how in ("robust", "minmax") and run["model"] not in core.TREES:
            named = {"robust": "middle and quartiles", "minmax": "lowest to highest value"}[how]
            facts.append(f"- Numbers are scaled by {named}")
        if top:
            facts.append(f"- Relies most on: {top}")
        facts += [f"- {said}" for said in not_in_data.sentences(run.get("expected"))]
        if linked:
            facts.append(f"- Columns that say much the same, so they share importance: {linked}")
        if event := manifest["event"]:
            facts.append(
                f"- Answers with the risk (1 is usual, 2 is twice as fast) of {event['column']} = {event['value']}. No "
                f"chances, because {' or '.join(event['ended_by'])} ended many rows first"
                if "at" not in event
                else f"- Answers with the risk (1 is usual, 2 is twice as fast), the chance of {event['column']} = "
                f"{event['value']} by {event['at']:g}, and the time by which that chance is one half"
            )
        if ahead := manifest["forecast"]:
            facts.append(
                f"- Forecasts {plural(ahead['horizon'], 'period')} = "
                f"{forecasting.real_time(ahead['horizon'], ahead['every'])} from the rows it is given"
            )
            if plan := [c for c, use in ahead.get("known", {}).items() if use == "ahead"]:
                facts.append(
                    f"- Needs a plan: rows for the periods to forecast, with {', '.join(plan)} filled in and "
                    f"{manifest['target']} blank"
                )
        warnings = split["warnings"]
        intro = f"{run['label']} predicting **{manifest['target']}** ({run['task']})."
    said = verdict(run)
    warnings = [f"{LEVELS[c['level']]}: {c['text']}" for c in known] + warnings
    written = in_words(run["about"])
    return "\n".join(
        [
            f"# {manifest['name']}",
            "",
            intro,
            "",
            " ".join(filter(None, [said["lead"], said["more"]])),
            "",
            "| Scores | |",
            "| --- | --- |",
            *scores,
            "",
            f"- Trained on `{lineage['source']['name']}` (SHA-256 `{lineage['source']['sha256'][:16]}…`), {run['rows']:,} rows",
            *facts,
            f"- Needs these columns: {', '.join(manifest['inputs'])}",
            *(f"  - {c}: {text}" for c, text in manifest["made_by"].items()),
            "",
            *card.lines(manifest["uses"]),
            *(["## Notes", "", *(f"- {line}" for line in written), ""] if written else []),
            "## Known limits",
            "",
            *([f"- {w}" for w in warnings] or ["- None recorded."]),
            "",
        ]
    )


def _pattern_facts(run: dict) -> list[str]:
    found = run["result"]
    if run["task"] == "clustering":
        return [
            f"- {patterns.called(g)} ({g['share']:.0%} of {'the weight' if run['spec'].get('weight') else 'rows'}"
            + (f"; comes back {patterns.returns(g)}" if "comes_back" in g else "")
            + f"): {'; '.join(g['traits']) or 'close to the average row'}"
            + (f". {g['note']}" if g.get("note") else "")
            for g in found["groups"]
        ]
    checked = (
        [f"- Checked with known cases: {patterns.known_words(run['known'])}"] if run.get("known") else []
    )
    return [
        f"- Flags a score from {found['threshold']:.4g}: {found['flagged']:,} of the training rows",
        *checked,
        f"- Relies most on: {', '.join(c['column'] for c in found['columns'][:5])}",
    ]


# ---- checking and moving bundles


def verify(folder: str | Path, *, allow_code: bool = False) -> dict:
    """Check every file's checksum and that the known rows still get their known answers."""
    folder = Path(folder)
    manifest = _read_manifest(folder)
    strange = {p.name for p in folder.iterdir() if p.is_file()} - {*manifest["files"], "manifest.json"}
    if strange:
        raise PipelineError(f"Unexpected file in the bundle: {', '.join(sorted(strange))}.", "integrity")
    for name, sha in manifest["files"].items():
        if not (folder / name).is_file() or core.sha256_file(folder / name) != sha:
            raise PipelineError(
                f"{name} is missing or was changed after the model was registered.", "integrity"
            )
    scorer = Scorer(folder, versions.name_of(folder, manifest), allow_code=allow_code)
    golden = read_json(folder / "golden.json")
    frame, _ = _records(scorer, golden["rows"])
    predicted = scorer.values(frame)
    known = np.array(golden["predicted"], dtype=np.float64)
    gaps = np.abs(predicted - known) / np.maximum(1, np.abs(predicted))
    gaps[np.isnan(predicted) & np.isnan(known)] = 0.0  # a model that only ranks has no chances, then as now
    gap = float(np.max(gaps))
    if not gap <= 1e-9:  # also when it is not a number
        raise PipelineError(
            f"The known rows get different predictions here (largest gap {gap:.2g}).", "integrity"
        )
    return {
        "model": scorer.name,
        "files": len(manifest["files"]),
        "golden_rows": len(golden["rows"]),
        "gap": gap,
    }


def _read_manifest(folder: Path) -> dict:
    if not (folder / "manifest.json").is_file():
        raise PipelineError(f"No model bundle found in {folder}.", "not_found")
    manifest = read_json(folder / "manifest.json")
    if not isinstance(manifest, dict) or not isinstance(manifest.get("files"), dict):
        raise PipelineError("This is not a complete model bundle.", "integrity")
    if manifest.get("bundle_format") != BUNDLE_FORMAT:
        raise PipelineError("This bundle was made by an incompatible version of Ithax-ML.", "integrity")
    for name in manifest["files"]:  # a file elsewhere on the computer is no part of a model
        if not _plain_name(name) or (folder / name).is_symlink():
            raise PipelineError(f"The bundle names a file outside its folder: {name}.", "integrity")
    return manifest


def _plain_name(name: str) -> bool:
    return bool(re.fullmatch(r"\w[\w.-]*", name, re.ASCII))


def package(store: Store, reference: str, out: str | Path) -> Path:
    """Write a version as one .lcml file (a zip) that can be moved to another machine. Its card has the answers and the
    test of today; the version in the project stays as it was registered. As long as these stay the same, a version
    always gives the same file, so its checksum tells whether two packages hold the same model."""
    folder, out = resolve(store, reference), Path(out)
    versions.refuse_withdrawn(folder)
    verify(folder)
    manifest = _read_manifest(folder)
    text = _card_now(store, folder, manifest).encode()
    changed, new = (
        {},
        {**manifest, "version": int(folder.name)},
    )  # a service with this file can say which one it is
    if text != (folder / "CARD.md").read_bytes():
        changed["CARD.md"] = text
        new["files"] = {**manifest["files"], "CARD.md": hashlib.sha256(text).hexdigest()}
        if (uses := card.uses_of(folder, manifest)) is not None:
            new["uses"] = uses
    changed["manifest.json"] = json.dumps(new, ensure_ascii=False, indent=1).encode()
    out.parent.mkdir(parents=True, exist_ok=True)
    part = out.with_name(f".{out.name}.part")
    try:
        with zipfile.ZipFile(part, "w", zipfile.ZIP_DEFLATED) as archive:
            for name in sorted([*manifest["files"], "manifest.json"]):
                about = zipfile.ZipInfo(
                    name
                )  # with a fixed date, and rights that do not depend on the computer
                about.compress_type, about.create_system = zipfile.ZIP_DEFLATED, 3
                about.external_attr = 0o644 << 16
                if name in changed:
                    archive.writestr(about, changed[name])
                    continue
                about.file_size = (folder / name).stat().st_size
                with open(folder / name, "rb") as source, archive.open(about, "w") as target:
                    shutil.copyfileobj(source, target, 1 << 20)
        replace(part, out)
    finally:
        part.unlink(missing_ok=True)
    detail = {"version": int(folder.name), "file": out.name, "sha256": core.sha256_file(out)}
    store.audit("model packaged", model=folder.parent.name, **detail)
    return out


def _card_now(store: Store, folder: Path, manifest: dict) -> str:
    """The card of a version with what was answered and tested since."""
    text = (folder / "CARD.md").read_bytes().decode("utf-8")
    if manifest["test"] is None and manifest["lineage"]["split"] and trained_here(store, folder, manifest):
        text = card.with_test(text, _later_look(store, manifest))
    return card.with_uses(text, card.uses_of(folder, manifest))


ENGINES = ("portable.py", "portable_forecast.py", "portable_network.py", "portable_chronos.py")
# Every file that a version can hold, beside its manifest.
FILES = {
    "model.json",
    *ENGINES,
    portable_chronos.WEIGHTS,
    portable_chronos.LICENCE,
    "steps.py",
    GROUP_NAMES,
    insight.CENTER,
    "golden.json",
    "baseline.json",
    "CARD.md",
    originals.FILE,
}
NEEDED = {  # what the app reads from the description of a version, wherever it was made
    **dict.fromkeys(("name", "created", "run", "label", "task", "metric"), str),
    **dict.fromkeys(("inputs", "validation", "lineage", "files"), dict),
}


def add_model(store: Store, file: str | Path, name: str | None = None, *, allow_code: bool = False) -> dict:
    """Take in a model that was packaged elsewhere, as the next version of its name or of `name`. Nothing goes live.

    A model with Python code of its author only comes in with `allow_code`, because opening it runs that code. The code
    then counts as allowed on this computer."""
    file = Path(file)
    if not file.exists():
        raise PipelineError(f"File not found: {file}", "not_found")
    try:
        bundle = OpenBundle(file, allow_code=allow_code)
    except PipelineError as error:
        if error.code != "code":
            raise
        raise PipelineError(
            f"{file.name} comes with Python code of its author (steps.py), which runs when the model is opened. Read "
            f"that file first. Then add the model on the command line: "
            + command(store, "model", "add", file.name, "--allow-code"),
            "code",
        ) from error
    try:
        return _add(store, file, name, bundle)
    finally:
        bundle.close()


def _add(store: Store, file: Path, name: str | None, bundle: OpenBundle) -> dict:
    manifest = bundle.manifest
    if unknown := sorted(set(manifest["files"]) - FILES):
        raise PipelineError(f"The bundle contains an unexpected file: {', '.join(unknown)}.", "integrity")
    wrong = [k for k, kind in NEEDED.items() if not isinstance(manifest.get(k), kind)]
    if (
        wrong
        or not card.readable(manifest.get("uses"))
        or not {"test", "target", "classes"} <= set(manifest)
        or manifest["task"] != bundle.scorer.spec["task"]
    ):
        raise PipelineError(f"{file.name} is not a complete model bundle.", "integrity")
    name = check_name(name or manifest["name"], "model name")
    home, same = store.path / "models" / name, {k: v for k, v in manifest.items() if k != "version"}
    for folder in sorted(p for p in home.glob("[0-9]*") if not versions.deleted(p)):
        if read_json(folder / "manifest.json") == same:
            return {"model": name, "version": int(folder.name), "already_here": True, "note": _here(folder)}
    _same_kind(home, manifest)
    home.mkdir(parents=True, exist_ok=True)
    with store.new_folder(f"models/{name}") as work:
        for part in manifest["files"]:
            shutil.copyfile(bundle.folder / part, work / part)
        write_json(work / "manifest.json", same)  # here it gets a number of its own
    folder = home / store.last_folder
    if (folder / "steps.py").is_file():
        own_code.allow(store, folder / "steps.py", manifest["files"]["steps.py"])
    detail = {"file": file.name, "sha256": bundle.scorer.sha256}
    with file_lock(home / ".lock"):
        versions.keep(folder, added={"time": now(), **detail})
    store.audit("model added", model=name, version=int(folder.name), **detail)
    return {"model": name, "version": int(folder.name), "already_here": False, "note": NOT_LIVE}


NOT_LIVE = "It is not in production yet. Checks that need the project it was trained in are not known here."


def _here(folder: Path) -> str:
    said = versions.withdrawn(folder)
    return f"This model is already here as version {int(folder.name)}." + (f" {said}" if said else "")


def trained_here(store: Store, folder: Path, manifest: dict) -> bool:
    """Whether the run behind a version is in this project. For one that was added from a file, the number of the run
    alone says nothing: every project counts from 1."""
    if "added" not in versions.state(folder):
        return True
    model = store.path / "runs" / str(manifest["run"]) / "model.json"
    return model.is_file() and core.sha256_file(model) == manifest["files"].get("model.json")


# What a damaged file can end in, wherever it is noticed.
BROKEN = (
    LookupError,
    TypeError,
    ValueError,
    AttributeError,
    RuntimeError,  # an archive with a password
    EOFError,
    FileNotFoundError,
    zlib.error,
    pl.exceptions.PolarsError,
)


class OpenBundle:
    """Open a bundle folder or .lcml file, verify it, and clean up afterwards."""

    def __init__(self, path: str | Path, *, allow_code: bool = False):
        path = Path(path)
        self._temporary = None
        if path.is_file():
            self._temporary = tempfile.TemporaryDirectory(prefix="lowcodeml-", ignore_cleanup_errors=True)
        try:
            self._open(path, allow_code)
        except PipelineError:
            raise
        except BROKEN as error:
            raise PipelineError(f"{path.name} is not a complete model bundle.", "integrity") from error
        finally:
            if not hasattr(self, "baseline"):
                self.close()

    def close(self) -> None:
        """Delete the unpacked copy."""
        if self._temporary:
            self._temporary.cleanup()

    def _open(self, path: Path, allow_code: bool) -> None:
        if self._temporary:
            folder = Path(self._temporary.name)
            try:
                with zipfile.ZipFile(path) as archive:
                    members = archive.infolist()
                    size, packed = (
                        sum(getattr(m, k) for m in members) for k in ("file_size", "compress_size")
                    )
                    # A real model shrinks 2 to 10 times. Far more is a file made to fill the disk.
                    if len(members) > 50 or size > 4 << 30 or (size > 50 << 20 and size > 100 * packed):
                        raise PipelineError("The bundle is far larger than a model can be.", "integrity")
                    for member in members:
                        if not _plain_name(member.filename) or member.file_size > 2 << 30:
                            raise PipelineError("The bundle contains an unexpected file.", "integrity")
                        archive.extract(member, folder)
            except zipfile.BadZipFile as error:
                raise PipelineError(f"{path.name} is not a model bundle.", "integrity") from error
            path = folder
        self.folder = path
        self.manifest = _read_manifest(path)
        scorer = Scorer(path, versions.name_of(path, self.manifest), allow_code=allow_code)
        # Judged by the files themselves: the manifest is written by the same author as the code.
        if (scorer.needs_code or (path / "steps.py").exists()) and not allow_code:
            raise PipelineError(
                "This model runs Python code from its author (steps.py). Read that file, then allow it with "
                "--allow-code.",
                "code",
            )
        verify(path, allow_code=allow_code)
        self.scorer = scorer
        self.baseline = read_json(path / "baseline.json")


# ---- versions and production


def version_folder(store: Store, name: str, version: int | str = "production") -> Path:
    home = store.path / "models" / check_name(name, "model name")
    if not home.is_dir():
        names = [m["name"] for m in list_models(store)]
        raise PipelineError(f"No model named '{name}'. Models: {', '.join(names) or 'none'}.", "not_found")
    if version == "production":
        version = _pointer(home)["production"]
        if version is None:
            gone = _last_withdrawn(home)
            said = f" {versions.withdrawn(gone)}" if gone else ""
            raise PipelineError(
                f"No version of '{name}' is in production.{said}", "withdrawn" if gone else "not_found"
            )
    folder = home / f"{int(version):04d}"
    if not folder.is_dir():
        there = ", ".join(str(int(f.name)) for f in sorted(home.iterdir()) if f.name.isdigit()) or "none"
        raise PipelineError(f"'{name}' has no version {version}. Versions: {there}.", "not_found")
    if versions.deleted(folder):
        raise PipelineError(f"The files of version {version} of '{name}' were deleted.", "not_found")
    return folder


def resolve(store: Store, reference: str) -> Path:
    """`churn@3`, `churn@production` or plain `churn` (production)."""
    name, _, version = reference.partition("@")
    if version and version != "production" and not version.isdigit():
        raise PipelineError(f"'{reference}' is not a model reference. Use name@3 or name@production.")
    return version_folder(store, name, version or "production")


def to_serve(store: Store, reference: str) -> Path:
    """The version that a service or stream starts with. When the one in production was taken out of use, that one: it
    says so to whoever asks, and goes along as soon as another version is in production."""
    name, _, version = reference.partition("@")
    home = store.path / "models" / check_name(name, "model name")
    free = version in ("", "production") and home.is_dir() and _pointer(home)["production"] is None
    return (_last_withdrawn(home) if free else None) or resolve(store, reference)


def _last_withdrawn(home: Path) -> Path | None:
    """The version that was in production until it was taken out of use, when nothing took its place."""
    history = _pointer(home)["history"]
    if not history or history[-1]["event"] != WITHDRAWN:
        return None
    folder = home / f"{history[-1]['version']:04d}"
    return None if versions.deleted(folder) or not versions.withdrawn(folder) else folder


def _pointer(home: Path) -> dict:
    path = home / "production.json"
    return read_json(path) if path.is_file() else {"production": None, "previous": [], "history": []}


def list_models(store: Store) -> list[dict]:
    out = []
    for home in sorted(p for p in (store.path / "models").iterdir() if p.is_dir()):
        pointer, known = _pointer(home), versions.states(home)
        found = []
        for folder in sorted(p for p in home.iterdir() if (p / "manifest.json").is_file()):
            if versions.deleted(folder):
                continue
            manifest = read_json(folder / "manifest.json")
            here, about = trained_here(store, folder, manifest), known.get(str(int(folder.name)), {})
            if here and manifest["test"] is None and manifest["lineage"]["split"]:
                manifest["test"] = _later_test(store, manifest)
            live = pointer["production"]
            beside = against.latest(store, home.name, int(folder.name), live) if live else None
            found.append(
                {
                    "version": int(folder.name),
                    "production": int(folder.name) == pointer["production"],
                    **{k: manifest[k] for k in ("task", "created", "metric", "validation", "test", "inputs")},
                    "label": model_names.today(manifest["label"]),
                    "run": manifest["run"] if here else None,
                    "added": about.get("added"),
                    "withdrawn": about.get("withdrawn"),
                    "beside_live": beside,
                    "forecast": manifest.get("forecast"),
                    "runs_project_code": manifest.get("runs_project_code", False),
                }
            )
        if found:
            out.append(
                {
                    "name": home.name,
                    "production": pointer["production"],
                    "back_to": _back_to(home, pointer),
                    "live_since": _live_since(pointer["history"]),
                    "versions": found,
                }
            )
    return out


def _back_to(home: Path, pointer: dict) -> int | None:
    """The version that a roll back returns to: the last one before that can still be used."""
    usable = (v for v in reversed(pointer["previous"]) if not _unusable(home / f"{v:04d}"))
    return next(usable, None)


def _unusable(folder: Path) -> str | None:
    if versions.deleted(folder):
        return f"The files of version {int(folder.name)} were deleted."
    return versions.withdrawn(folder)


def _live_since(history: list[dict]) -> dict | None:
    """The last change of production. After a roll back it has the checks that were set aside for that version."""
    if not history:
        return None
    last = history[-1]
    if last["event"] not in (ROLLED_BACK, PUT_BACK):
        return last
    chosen = [h for h in history if h["version"] == last["version"] and h["event"] == "model promoted"]
    return {**last, "waived": chosen[-1]["waived"] if chosen else []}


def _later_test(store: Store, manifest: dict) -> dict | None:
    """The score on the test rows when the run got it after it was registered. The version itself never changes."""
    return (_later_look(store, manifest) or {}).get("scores")


def _later_look(store: Store, manifest: dict) -> dict | None:
    try:
        looks = get_split(store, manifest["lineage"]["split"])["evaluations"]
    except PipelineError:
        return None  # the split was made elsewhere or is gone
    return next((e for e in looks if e["run"] == manifest["run"] and "scores" in e), None)


def gates(store: Store, name: str, version: int) -> list[dict]:
    """What must hold before a version goes to production. Each failed gate can be waived with a reason."""
    folder = version_folder(store, name, version)
    manifest = _read_manifest(folder)
    checks = []

    def check(gate: str, passed: bool, detail: str, waivable: bool = True) -> None:
        checks.append({"gate": gate, "passed": bool(passed), "detail": detail, "waivable": waivable})

    try:
        result = verify(folder)
        check("intact", True, f"{result['files']} files and {result['golden_rows']} known rows match", False)
    except PipelineError as error:
        if error.code == "code":  # nothing is wrong with the model: its own Python has to be allowed first
            raise
        check("intact", False, str(error), False)
    if said := versions.withdrawn(folder):
        check("in use", False, f"{said} Put it back into use first.", False)
    if (uses := card.uses_of(folder, manifest)) is not None:  # versions from before this was asked have none
        check(card.GATE, *card.gate(uses))
    if not trained_here(store, folder, manifest):
        _same_rows(store, folder, version, manifest, check)
        for gate, told in _not_known(store, name, version, manifest):
            checks.append({"gate": gate, "passed": False, "detail": told, "waivable": True, "known": False})
        return checks
    if manifest["task"] in core.PATTERN_TASKS:
        _same_rows(store, folder, version, manifest, check)
        _pattern_gates(store, name, version, manifest, check)
        return checks
    _same_rows(store, folder, version, manifest, check)
    evaluations = get_split(store, manifest["lineage"]["split"])["evaluations"]
    mine = next((e for e in evaluations if e["run"] == manifest["run"] and "scores" in e), None)
    if mine is None:
        check("final evaluation", False, "The run was never scored on the test rows.")
    else:
        first = mine["number"] == 1
        check("final evaluation", first, "Scored once on untouched test rows." if first else mine["warning"])
    metric, run = manifest["metric"], get_run(store, manifest["run"])
    if "suspects" in run:  # forecasts and runs from before the search for them have none
        doubt = suspect_words(store, run)
        asked = relies(store, run)
        fine = f"Not answered: {', '.join(asked)}." if asked else "No input is in doubt."
        check("does not know the answer beforehand", not doubt, doubt or fine)
    if manifest["task"] != "forecasting":
        apart = related.still_open(store, get_split(store, manifest["lineage"]["split"]))
        unknown = "Not known: the test rows were set aside before this was looked at."
        check(
            "rows that belong together", not apart, unknown if apart is None else apart or "Nothing is open."
        )
    named = score_words(metric, run["spec"])
    named = named[0].upper() + named[1:]
    better = _beats(run["summary"], run["baseline"], metric, run["spec"])
    simple = simplest(run, run.get("simple_guess", {}).get(metric))
    detail = f"{named} {manifest['validation'][metric]:.4g}"
    if run["task"] == "forecasting" and (said := forecasting.verdict_words(run)):
        detail += f". {said}"
    check(f"better than {simple}", better, detail)
    if totals := ((mine or {}).get("totals") or run.get("totals")):
        fits = not forecasting.off_in_total(totals)
        check("adds up to about what came", fits, forecasting.total_words(totals))
    if found := rare.all_the_same(run):
        check("the answers are not nearly all the same", not found[0], found[1])
    if told := answer_rules.gate(store, run):
        check(*told)
    if mine is not None:
        # A run from before may have been tested later, against a harder guess than in its validation.
        way = mine.get("simple_guess", {}).get(metric)
        _beats_on_test(store, run, mine, named, simplest(run, way) if "simple" in mine else simple, check)
    current = _pointer(folder.parent)["production"]
    if current and current != version:
        check("not worse than production", *_beside_live(store, name, version, current, manifest))
    return checks


def _not_known(store: Store, name: str, version: int, manifest: dict) -> list[tuple[str, str]]:
    """The checks that only the project can do in which the model was trained, with what its file says about them."""

    def said(what: str, found: dict | None) -> str:
        metric = manifest["metric"]
        told = f"{score_words(metric, {})} {found[metric]:.4g} {what}" if found and metric in found else None
        return f"{ELSEWHERE} Its file says: {told or 'never scored ' + what}."

    current = _pointer(version_folder(store, name, version).parent)["production"]
    beside = [("not worse than production", ELSEWHERE)] if current and current != version else []
    if manifest["task"] in core.PATTERN_TASKS:
        return [("stable", said("when learned again from half of the rows", manifest["validation"])), *beside]
    # A forecast is compared with one of several simple guesses, and the file does not say which.
    guess = "the simple guess" if manifest["task"] == "forecasting" else simplest(manifest)
    return [
        ("final evaluation", said("on the test rows", manifest["test"])),
        ("does not know the answer beforehand", ELSEWHERE),
        ("rows that belong together", ELSEWHERE),
        (f"better than {guess}", said("in validation", manifest["validation"])),
        *beside,
    ]


def _beside_live(store: Store, name: str, version: int, current: int, manifest: dict) -> tuple[bool, str]:
    """Only a clear difference on the same rows says that a version is worse than the one in production."""
    found = against.latest(store, name, version, current)
    live = version_folder(store, name, current)
    before = _read_manifest(live)
    if not trained_here(store, live, before):
        return False, (
            f"Not known: version {current}, in production, was trained in another project, so nobody can tell which rows "
            "it learned from."
        )
    if found is None and before["lineage"]["split"] == manifest["lineage"]["split"]:
        new, old = (
            Scorer(version_folder(store, name, version), f"{name}@{version}"),
            Scorer(live, f"{name}@{current}"),
        )
        if manifest["task"] in ("regression", "classification"):
            found = against.on_validation(store, new, old)
        else:
            return _by_validation(store, version, current, manifest, before)
    if found is None:
        if manifest["task"] in ("survival", "forecasting"):
            return False, "Validated on different rows, so the scores are not comparable."
        return (
            False,
            "Not known: they were validated on different rows. Compare this version with the live one first.",
        )
    return found["verdict"] in ("better", "same"), found["words"]


def _by_validation(store: Store, version: int, current: int, manifest: dict, live: dict) -> tuple[bool, str]:
    """Forecasts and survival models: the average over the same folds, without a range."""
    metric, run, before = manifest["metric"], get_run(store, manifest["run"]), get_run(store, live["run"])
    named = score_words(metric, run["spec"])
    old, new = live["validation"].get(metric), manifest["validation"][metric]
    if not scores.same_meaning(metric, run, before):
        old = None  # a score of the user's own with this name, but with other costs or another formula
    sizes = [r["summary"].get(metric, {}).get("size", v) for r, v in ((run, new), (before, old))]
    passed = old is not None and core.loss(metric, sizes[0], run["spec"]) <= core.loss(
        metric, sizes[1], run["spec"]
    )
    said = "has none" if old is None else f"{old:.4g}"
    return passed, f"{named[0].upper()}{named[1:]}: version {current} {said}, version {version} {new:.4g}"


def _beats_on_test(store: Store, run: dict, mine: dict, named: str, simple: str, check) -> None:
    """A model can do well in validation and fail on later rows. The simple guess on the same rows tells, and only a
    lead that is more than chance counts."""
    gate, metric = f"better than {simple} on the test rows", run["metric"]
    if found := mine.get("range"):
        check(gate, found["verdict"] == "passed", found["words"])
        return
    try:  # scored by a version of the app that did not work out a range
        guess = (
            mine["simple"] if "simple" in mine else simple_on_test(store, run, get_split(store, run["split"]))
        )
    except PipelineError as error:
        check(gate, False, f"Not known: {error}")
        return
    said = f"{named} {mine['scores'][metric]:.4g}" if metric in mine["scores"] else f"{named} is missing"
    than = f", {simple} {guess[metric]:.4g}" if metric in guess else ""
    detail = f"{said}{than}. Whether that is more than chance is not known, because this run was tested before ranges existed."
    check(gate, False, detail)


def _same_rows(store: Store, folder: Path, version: int, manifest: dict, check) -> None:
    """Running services change with production, so whoever asks them must already send what the new version needs."""
    current = _pointer(folder.parent)["production"]
    if not current or current == version:
        return
    live = _read_manifest(folder.parent / f"{current:04d}")["inputs"]
    new = [c for c in manifest["inputs"] if c not in live]
    detail = f"Needs {', '.join(new[:5])}{f' and {len(new) - 5} more' if len(new) > 5 else ''}, which version {current} does not. "
    detail += "Rows without it are refused, so whoever sends rows has to add it first."
    check("takes the same rows as production", not new, detail if new else "Needs no further column.")


def _pattern_gates(store: Store, name: str, version: int, manifest: dict, check) -> None:
    """Without a target there is no score on test rows. What counts is whether the answer holds up."""
    run, scores = get_run(store, manifest["run"]), manifest["validation"]
    needed = patterns.STABLE[run["task"]]
    said = f"Learned again from half of the rows: stability {scores['stability']:.2f}, at least {needed} is needed."
    groups = run["result"]["groups"] if run["task"] == "clustering" else []
    weak = [g for g in groups if (g.get("comes_back") or 1) < needed]  # older runs do not know it
    if weak:
        names = [f"group {g['group']} by {g['comes_back']:.0%}" for g in weak]
        said += f" Each group must come back by at least {needed:.0%}: {patterns.listed(names)}."
    check("stable", scores["stability"] >= needed and not weak, said)
    if run["task"] == "clustering":
        mixed = run["result"]["shuffled_silhouette"]
        detail = f"silhouette {scores['silhouette']:.2f}, shuffled {mixed:.2f}"
        check("clearer than in shuffled data", scores["silhouette"] > mixed, detail)
        if (cloud := run["result"].get("one_cloud_silhouette")) is not None:
            clearer = scores["silhouette"] >= cloud + patterns.CLEARER
            detail = f"silhouette {scores['silhouette']:.2f}, one cloud without groups {cloud:.2f}"
            check("clearer than one cloud", clearer, detail)
    current = _pointer(version_folder(store, name, version).parent)["production"]
    if current and current != version:
        beside = version_folder(store, name, current)
        live = _read_manifest(beside)
        same = live["run"] == manifest["run"] and trained_here(store, beside, live)
        meaning = "Group numbers" if run["task"] == "clustering" else "Scores and flags"
        detail = (
            "The same run."
            if same
            else f"{meaning} do not mean the same as in version {current}. Tell their users."
        )
        check("same meaning as production", same, detail)


FOLLOWS = "Services and streams that were started for production change to it by themselves within seconds."


def promote(
    store: Store,
    name: str,
    version: int,
    *,
    by: str,
    reason: str,
    waive: bool | list[str] = False,
    expected: int | None = None,
) -> dict:
    """Make a version the production version. Failed gates stop it unless they are waived: all of them, or those
    that a list names. `expected` is the version
    that was in production when somebody decided this (0 for none): when that changed, nothing happens."""
    if not by.strip() or not reason.strip():
        raise PipelineError("Say who is promoting the model and why.")
    checks = gates(store, name, version)
    failed = [c for c in checks if not c["passed"]]
    named = [] if isinstance(waive, bool) else waive
    if strange := [w for w in named if w not in {c["gate"] for c in checks}]:
        known = ", ".join(c["gate"] for c in checks if c["waivable"])
        raise PipelineError(f"There is no check {strange[0]!r}. Those are: {known}.", "usage")
    still = [c for c in failed if not c["waivable"] or not (waive is True or c["gate"] in named)]
    if still:
        failed = still
        raise PipelineError(
            f"{len(failed)} {'check' if len(failed) == 1 else 'checks'} failed: "
            + "; ".join(f"{c['gate']} ({c['detail']})" for c in failed),
            "gate",
            failed,
        )
    waived = [c["gate"] for c in failed]
    home = version_folder(store, name, version).parent
    with file_lock(home / ".lock"):
        _as_seen(_pointer(home), expected, "promote")
        if said := _unusable(home / f"{version:04d}"):  # since the checks, which take a while
            raise PipelineError(f"{said} Choose another version.", "gate")
        return _point(store, home, version, by=by, reason=reason, event="model promoted", waived=waived)


def rollback(
    store: Store, name: str, *, by: str, reason: str, to: int | None = None, expected: int | None = None
) -> dict:
    """Return to the previous production version, or to `to`, after checking that its files are intact. `expected`
    is the version that was in production when somebody decided this: when that changed, nothing happens."""
    if not by.strip() or not reason.strip():
        raise PipelineError("Say who is rolling back and why.")
    home = store.path / "models" / check_name(name, "model name")
    if not home.is_dir():
        version_folder(store, name)  # says which models there are. The files of version 1 may be deleted
    with file_lock(home / ".lock"):  # until the pointer has moved, so that nobody comes between
        pointer = _pointer(home)
        _as_seen(pointer, expected, "roll back")
        if to is not None and to not in {h["version"] for h in pointer["history"]}:
            raise PipelineError(f"Version {to} was never in production. Promote it instead.", "gate")
        target = to if to is not None else _back_to(home, pointer)
        if to is not None and (said := _unusable(home / f"{to:04d}")):
            raise PipelineError(f"{said} Choose another version.", "gate")
        if target is None:
            raise PipelineError(f"'{name}' has no earlier production version to return to.", "gate")
        verify(version_folder(store, name, target))
        return _point(store, home, target, by=by, reason=reason, event=ROLLED_BACK, waived=[])


def withdraw(store: Store, reference: str, *, by: str, reason: str, expected: int | None = None) -> dict:
    """Take a version out of use. Services and streams that use this project folder stop answering with it within
    seconds, also those that were started for this very version. In production, nothing takes its place until somebody
    rolls back or promotes another one. `expected` is the version that was in production when somebody decided this:
    when that changed, nothing happens."""
    if not by.strip() or not reason.strip():
        raise PipelineError("Say who takes the model out of use and why.")
    folder = resolve(store, reference)
    home, version = folder.parent, int(folder.name)
    with file_lock(home / ".lock"):
        pointer = _pointer(home)
        _as_seen(pointer, expected, "take it out of use")
        was_live = pointer["production"] == version
        if said := versions.withdrawn(folder):
            raise PipelineError(f"{said} There is nothing to do.", "usage")
        versions.keep(folder, withdrawn=versions.mark(by, reason, was_live=was_live))
        detail = {"version": version, "by": by, "reason": reason, "waived": []}
        store.audit(WITHDRAWN, model=home.name, **detail, before=pointer["production"])
        if was_live:
            pointer["production"] = None
            pointer["history"].append({"event": WITHDRAWN, "time": now(), **detail})
            write_json(home / "production.json", pointer)
        back = _back_to(home, pointer)
    return {"model": home.name, "version": version, "was_live": was_live, "back_to": back, "note": COPIES}


COPIES = (
    "Services and streams that use this project folder stop answering with it within seconds. One that was started "
    "from a copied file cannot know, so stop it yourself."
)


def put_back(store: Store, reference: str, *, by: str, reason: str) -> dict:
    """Let a version that was taken out of use answer again. It goes live again only if it was live when it was taken
    out and nothing took its place."""
    if not by.strip() or not reason.strip():
        raise PipelineError("Say who puts the model back into use and why.")
    folder = resolve(store, reference)
    home, version = folder.parent, int(folder.name)
    with file_lock(home / ".lock"):
        known = versions.state(folder).get("withdrawn")
        if not known:
            raise PipelineError(f"Version {version} of '{home.name}' is in use already.", "usage")
        verify(folder)
        versions.keep(folder, withdrawn=None)
        if known["was_live"] and _pointer(home)["production"] is None:
            return _point(store, home, version, by=by, reason=reason, event=PUT_BACK, waived=[])
        store.audit(PUT_BACK, model=home.name, version=version, by=by, reason=reason)
    return {"model": home.name, "version": version, "production": _pointer(home)["production"]}


def _as_seen(pointer: dict, expected: int | None, what: str) -> None:
    """Refuse a decision that was made while another version was in production."""
    if expected is None or (pointer["production"] or 0) == expected:
        return
    now_ = (
        f"Production is now version {pointer['production']}" if pointer["production"] else "Nothing is live"
    )
    was = f"not {expected}" if expected else "and nothing was before"
    raise PipelineError(f"{now_}, {was}. Look again before you {what}.", "changed")


def _point(
    store: Store, home: Path, version: int, *, by: str, reason: str, event: str, waived: list[str]
) -> dict:
    """Move the pointer. The caller holds the lock."""
    pointer = _pointer(home)
    before, previous = pointer["production"], pointer["previous"]
    # `previous` is a stack: promoting adds to it, rolling back removes from it. So a second rollback
    # goes further back and never returns to the version that was just withdrawn.
    if version in previous:
        previous = previous[: previous.index(version)] if event == ROLLED_BACK else [*previous]
    if event != ROLLED_BACK and before not in (None, version):
        previous = [v for v in previous if v not in (before, version)] + [before]
    pointer["production"], pointer["previous"] = version, previous
    detail = {"version": version, "by": by, "reason": reason, "waived": waived}
    pointer["history"].append({"event": event, "time": now(), **detail})
    store.audit(event, model=home.name, before=before, **detail)
    write_json(home / "production.json", pointer)
    return {"model": home.name, "production": version, "before": before, "waived": waived, "note": FOLLOWS}


# ---- drift


def make_baseline(
    raw: pl.DataFrame,
    predicted: pl.Series,
    weight: np.ndarray | None = None,
    told: np.ndarray | None = None,
) -> dict:
    """Shape of the training data: frozen bins and shares, so later data is measured on the same scale.

    With weights of the rows and of the predictions (`told`), the shares are those of what the rows stand for, because
    rows in use come from there."""
    columns = {c: _shape(raw[c], weight) for c in raw.columns}
    return {"rows": raw.height, "columns": columns, "prediction": _shape(predicted, told)}


def _id_in_file(spec: dict) -> str | None:
    """What the column with the ids is called before the table steps."""
    key = spec.get("id")
    return core.names_before(spec["steps"], spec["inputs"]).get(key, key)


def as_read(raw: pl.DataFrame, spec: dict) -> pl.DataFrame:
    """The rows that came in, with text such as "52 kg" as the numbers that a fix reads from it. As text, a weight is
    a list of labels that never repeat, and a shift of 20% hardly shows."""
    made = {
        s["name"]: s["formula"]
        for s in spec["steps"]
        if s["op"] == "derive" and core.reads_numbers(s["formula"])
    }
    if not made:
        return raw
    # A blank filled from another row is no news about the rows that came in, and own Python may not run here.
    steps = [s for s in spec["steps"] if s["op"] != "python" and not core.reads_neighbours(s)]
    try:
        frame = core.apply_steps(raw, steps, scoring=True)[0]
    except PipelineError:  # one of these steps needs a column that own Python makes
        return raw
    read = [c for c in made if frame[c].dtype.is_numeric()]
    sources = {c for name in read for c in core.formula_columns(made[name])}
    texts = [c for c in raw.columns if c in sources and raw[c].dtype == pl.String and c != _id_in_file(spec)]
    return raw.drop(texts).with_columns(frame[c] for c in read)


def _numbers(column: pl.Series) -> np.ndarray:
    return core._as_float(column.drop_nulls())


def _counted(column: pl.Series, weight: np.ndarray | None) -> tuple[float, np.ndarray | None]:
    """How many values are blank, and what each of the others counts."""
    if weight is None:
        return column.null_count(), None
    blank = column.is_null().to_numpy()
    return float(weight[blank].sum()), weight[~blank]


def _per_label(column: pl.Series, weight: np.ndarray | None) -> pl.DataFrame:
    """Each label and its count, the most frequent first."""
    known = column.drop_nulls().cast(pl.String)
    if weight is None:
        return known.value_counts(sort=True, name="__rows")
    counts = known.to_frame().with_columns(__rows=weight).group_by(column.name).agg(pl.col("__rows").sum())
    return counts.sort(["__rows", column.name], descending=[True, False])


def _shape(column: pl.Series, weight: np.ndarray | None = None) -> dict:
    blank, much = _counted(column, weight)
    missing = blank / max(column.len(), 1)
    if core._is_numeric(column.dtype):
        values = _numbers(column)
        edges = np.unique(np.quantile(values, np.linspace(0, 1, 11)[1:-1])) if len(values) else np.array([])
        places = np.searchsorted(edges, values, side="left")
        total = max(len(values), 1) if much is None else max(much.sum(), 1e-300)
        share = np.bincount(places, much, minlength=len(edges) + 1) / total
        return {"kind": "number", "missing": missing, "edges": edges.tolist(), "share": share.tolist()}
    counts = _per_label(column, much)
    unique = counts.height
    if unique > 0.5 * max(column.len(), 1) and unique > 50:
        return {"kind": "identifier", "missing": missing}
    top = counts.head(30)
    total = max(counts["__rows"].sum() or 0, 1)
    share = dict(zip(top[column.name].to_list(), (top["__rows"] / total).to_list(), strict=True))
    return {
        "kind": "category",
        "missing": missing,
        "share": share,
        "other": max(0.0, 1 - sum(share.values())),
    }


def _psi(expected: np.ndarray, actual: np.ndarray) -> float:
    e, a = np.maximum(expected, 1e-4), np.maximum(actual, 1e-4)
    return float(np.sum((a - e) * np.log(a / e)))


def count_shape(base: dict, column: pl.Series, weight: np.ndarray | None = None) -> dict:
    """How many values fall into each part of a baseline shape. Counts of several batches can be added up. Categories that
    the dictionary lists and no training row had are counted apart: nobody can say how many of them are usual."""
    total, apart = column.len(), 0
    if base.get("expected"):
        away = column.cast(pl.String).is_in(base["expected"]).fill_null(False)
        apart = int(away.sum())
        column, weight = column.filter(~away), None if weight is None else weight[~away.to_numpy()]
    blank, much = _counted(column, weight)
    out: dict = {"rows": total, "missing": blank, **({"expected": apart} if apart else {})}
    if base["kind"] == "number":
        values, edges = _numbers(column), np.array(base["edges"])
        out["counts"] = np.bincount(
            np.searchsorted(edges, values, side="left"), much, minlength=len(edges) + 1
        ).tolist()
    elif base["kind"] == "category":
        found = dict(_per_label(column, much).iter_rows())
        known = [found.pop(k, 0) for k in base["share"]]
        out["counts"] = [*known, sum(found.values())]  # the last part holds all other values
        out["others"] = sorted(found, key=lambda k: -found[k])[:5]
    return out


def judge_shape(name: str, base: dict, now: dict, warn: float, alert: float) -> dict:
    """Compare counted values with the training shape. `now` comes from `count_shape`."""
    missing = now["missing"] / max(now["rows"], 1)
    row = {
        "column": name,
        "missing_before": base["missing"],
        "missing_now": missing,
        "psi": None,
        "status": "ok",
    }
    if now.get("expected"):
        row["expected_rows"] = now["expected"]
    if base["kind"] == "identifier":
        return {
            **row,
            "status": "skipped",
            "note": "Almost every value is different, so a shift means nothing.",
        }
    counts, unknown = np.array(now["counts"]), 0
    if base["missing"] >= 1:  # there is no shape to compare with, and the model does not use the column
        if missing < 1:
            row |= {"status": "warning", "note": "Always empty in training, so the model does not use it."}
        return row
    if not counts.sum():  # nothing but blanks has no shape either: only how many there are can say something
        gone = missing - base["missing"]
        return {**row, "status": "alert" if gone >= 0.2 else "warning" if gone >= 0.05 else "ok"}
    expected = base["share"]
    if base["kind"] == "category":
        expected = [*base["share"].values(), base["other"]]
        unknown = 0 if base["other"] else math.ceil(counts[-1])
    row["psi"] = _psi(np.array(expected), counts / max(counts.sum(), 1))
    if unknown:
        row["new_rows"] = unknown
        if now.get("others"):
            row["new_values"] = now["others"]
    if row["psi"] >= alert or missing - base["missing"] >= 0.2:
        row["status"] = "alert"
    elif row["psi"] >= warn or missing - base["missing"] >= 0.05 or unknown:
        row["status"] = "warning"
    return row


def _compare_shape(
    name: str, base: dict, column: pl.Series, warn: float, alert: float, weight: np.ndarray | None = None
) -> dict:
    return judge_shape(name, base, count_shape(base, column, weight), warn, alert)


def worst(statuses: Iterable[str]) -> str:
    found = set(statuses)
    return next((s for s in ("alert", "warning") if s in found), "ok")


def _answers(scorer: Scorer, frame: pl.DataFrame) -> pl.Series:
    """What the model says about these rows, in the form that drift counts. With three or more classes that is
    the predicted class, for survival the logarithm of the risk."""
    predicted, _ = core.predict_pipeline(scorer.fitted, frame)
    if scorer.spec["task"] == "clustering":
        return _names(pl.Series("p", core.group_numbers(predicted)), "clustering")
    if core.is_multiclass(scorer.spec):
        return core.predicted_labels(predicted, scorer.spec)
    return pl.Series("p", predicted[:, 0] if core.is_survival(scorer.spec) else predicted)


@contextmanager
def open_rows(
    store: Store,
    source: str,
    options: dict | None = None,
    wanted: Iterable[str] = (),
    scorer: Scorer | None = None,
) -> Iterator[pl.LazyFrame]:
    """`source` is a table of the project or a file; `options` say how to read a file, as in an import. A table comes with
    its own fixes, but those that the model of `scorer` makes itself are left to it. Columns that are `wanted` under a
    name that the table gave them come with that name."""
    if source in store.manifest()["tables"]:
        if scorer:
            found = as_shown.for_scorer(store, scorer, source, more=wanted)
        else:
            found = as_shown.rows(store, source, {}, [], more=wanted)
        yield found.named
        return
    with tempfile.TemporaryDirectory(prefix="lowcodeml-") as work:
        yield open_source(Path(source), Path(work), options or {})[0]


@contextmanager
def rows_for(
    store: Store, scorer: Scorer, source: str, options: dict | None = None, rename: dict | None = None
) -> Iterator[pl.LazyFrame]:
    """Rows with the names that a registered model learned, by what the table itself says, by `rename`, or by what was
    said before about files with the same columns."""
    inputs, model = core.read_inputs(scorer.spec), renames.key_of(scorer.folder)
    if source in store.manifest()["tables"]:
        columns = tables.table_meta(store, source)["columns"]
        found = as_shown.for_scorer(
            store, scorer, source, rename or renames.remembered(store, model, columns)
        )
        yield renames.as_learned(found.lf, found.names, inputs)
        if rename:
            renames.remember(store, model, columns, found.names)
        return
    with open_rows(store, source, options) as lf:
        yield renames.for_version(store, model, lf, inputs, rename)


def drift(
    scorer: Scorer,
    baseline: dict,
    lf: pl.LazyFrame,
    *,
    warn: float = 0.1,
    alert: float = 0.25,
    min_rows: int = MIN_DRIFT_ROWS,
    unusual: dict[str, str] | None = None,
) -> dict:
    """Compare new rows with the training data. Small samples are refused, because PSI is noisy there.

    `unusual` holds what putting the original tables together found: a sentence per column or table.
    A forecaster is checked on its accuracy instead: dates always move on, so their shift means nothing.
    """
    if scorer.forecasts:
        return forecasting.accuracy_check(scorer, baseline, lf)
    unusual = unusual or {}
    raw = core.typed_inputs(lf, scorer.spec).collect()
    if raw.height < min_rows:
        return {
            "status": "too few rows",
            "rows": raw.height,
            "message": f"{raw.height:,} rows are too few to judge drift; {min_rows:,} are needed.",
            "columns": [],
        }
    ids, weight = _id_in_file(scorer.spec), core.weights_of(lf, scorer.spec)
    much = None if weight is None else weight.to_numpy()
    read = as_read(raw, scorer.spec) if set(baseline["columns"]) - set(raw.columns) else raw
    columns = [
        _compare_shape(c, shape, read[c], warn, alert, much)
        for c, shape in baseline["columns"].items()
        if c != ids
    ]
    for column, said in {**unusual, **core.sign_words(lf, scorer.spec)}.items():
        row = next((c for c in columns if c["column"] == column), None)
        if row is None:  # only the steps or the original tables have it, so its shape is not known
            row = {
                "column": column,
                "missing_before": None,
                "missing_now": raw[column].null_count() / raw.height if column in raw.columns else None,
            }
            columns.append(row | {"psi": None, "status": "alert", "note": said})
        else:
            row |= {"status": "alert", "note": said}
    whole = core.with_unread(raw.lazy(), scorer.spec).collect()
    frame = core.apply_steps(whole, scorer.spec["steps"], scoring=True, code=scorer.code)[0]
    answers = _answers(scorer, frame)
    # Usual predictions are known twice: from the models of the folds, for rows they had not seen, and from the
    # final model, for the rows it learned from. Each alone gives false alarms: the final model steps at other
    # places than the folds, and some models are too sure of their own rows. A real shift shows in both.
    shapes = [baseline[k] for k in ("prediction", "prediction_final") if k in baseline]
    found = [_compare_shape("(prediction)", shape, answers, warn, alert, much) for shape in shapes]
    prediction = min(found, key=lambda row: row["psi"] or 0)
    status = worst(c["status"] for c in [*columns, prediction])
    columns.sort(key=lambda c: -(c["psi"] or 0))
    return {
        "status": status,
        "rows": raw.height,
        "training_rows": baseline["rows"],
        "prediction": prediction,
        "columns": columns,
        "limits": {"warning": warn, "alert": alert},
        "checked": now(),
    }


def model_card(store: Store, model: str, **answers: str | None) -> dict:
    """The card of a version, such as "churn@2". With answers (`meant_for`, `not_meant_for`, `contact`) it is completed
    first. The version itself stays as it is."""
    folder = resolve(store, model)
    manifest = _read_manifest(folder)
    if unknown := set(answers) - set(card.USES):
        raise PipelineError(f"A card has {', '.join(card.USES)}. Not '{min(unknown)}'.", "usage")
    if any(v is not None for v in answers.values()):
        card.complete(store, folder, manifest, answers)
    uses = card.uses_of(folder, manifest)
    return {
        "model": folder.parent.name,
        "version": int(folder.name),
        "run": manifest["run"] if trained_here(store, folder, manifest) else None,
        "uses": uses or dict.fromkeys(card.USES, ""),
        "text": _card_now(store, folder, manifest),
    }


def prediction_files(store: Store) -> list[dict]:
    """The prediction files in the project's folder for exports, the newest first."""
    found = []
    for sidecar in (store.path / "exports").glob("*.manifest.json"):
        out = sidecar.with_name(sidecar.name.removesuffix(".manifest.json"))
        record = read_json(sidecar)
        if out.is_file() and "model_sha256" in record:
            found.append({"file": out.name, "created": record["created"], "rows": record["rows"]})
    return sorted(found, key=lambda f: f["created"], reverse=True)


def lineage(store: Store, prediction_file: str | Path) -> dict:
    """From a prediction file back to the model, run, split and training data. A name alone means a file in the
    project's folder for exports, unless there is one here."""
    path = Path(prediction_file)
    if path.name == str(prediction_file) and not path.is_file():
        path = store.path / "exports" / path.name
    if not path.is_file():
        raise PipelineError(f"There is no file {prediction_file}.", "not_found")
    sidecar = path.with_name(path.name + ".manifest.json")
    if not sidecar.is_file():
        raise PipelineError(f"{sidecar.name} is missing, so the origin of this file is unknown.", "not_found")
    record = read_json(sidecar)
    if core.sha256_file(path) != record["output_sha256"]:
        raise PipelineError("The prediction file was changed after it was written.", "integrity")
    runs = [
        p.parent.name
        for p in sorted((store.path / "runs").glob("*/model.json"))
        if core.sha256_file(p) == record["model_sha256"]
    ]
    if not runs:
        raise PipelineError("The model that made this file is not in this project.", "not_found")
    # Two runs with the same settings make identical models, so the recorded run decides.
    run = get_run(store, record["run_id"] if record.get("run_id") in runs else runs[0])
    split = get_split(store, run["split"]) if run["split"] else None
    versions = [
        {"model": m["name"], "version": v["version"], "production": v["production"]}
        for m in list_models(store)
        for v in m["versions"]
        if v["run"] == run["id"]
    ]
    approvals = [
        e
        for e in store.audit_log()
        if e["event"].startswith("model ")
        and e.get("version")
        and any(e["model"] == v["model"] and e["version"] == v["version"] for v in versions)
    ]
    source = tables.read_json(store.path / "data" / run["snapshot"] / "meta.json")["source"]
    of = next(
        (
            f"{v['model']}@{v['version']}"
            for v in versions
            if (v["model"], v["version"])
            == (record.get("model_name") or v["model"], record.get("model_version"))
        ),
        None,
    )
    same = (
        t
        for t in store.manifest()["tables"]
        if tables.table_meta(store, t)["source"]["sha256"] == record["input_sha256"]
    )
    rows = next(same, Path(str(record["input"])).name)
    by = f"run {run['id']}, {run['label']}" + (f" ({of})" if of else "")
    return {
        "file": path.name,
        "rows_from": rows,
        "sentence": f"{path.name} holds {record['rows']:,} predictions for {rows}, made by {by}, "
        f"which learned from {source['name']}.",
        "predictions": {
            k: record[k]
            for k in ("created", "input", "input_sha256", "sources", "rows", "output_sha256")
            if k in record
        },
        "run": {k: run[k] for k in ("id", "created", "label", "metric", "summary", "environment")},
        "training_data": source,
        "steps": (split or run)["steps"],
        "split": split and {"id": split["id"], "checksum": split["checksum"], **split["settings"]},
        "test_evaluations": split["evaluations"] if split else [],
        "model_version": record.get("model_version"),
        "registered": versions,
        "approvals": approvals,
        "audit_log_intact": store.audit_intact(),
    }


def _moment(time: str) -> str:
    """A time as people read it. All records are in UTC."""
    return f"{time[:16].replace('T', ' ')} UTC"


def origin(store: Store, file: str) -> dict:
    """The origin of a prediction file in the form the report keeps."""
    found = lineage(store, file)
    made, data_, split, tests = (
        found[k] for k in ("predictions", "training_data", "split", "test_evaluations")
    )
    lines = [
        ("Made on", _moment(made["created"])),
        ("Rows it answered for", f"{made['rows']:,} from {found['rows_from']}"),
        ("Checksum of these rows", made["input_sha256"]),
        ("Run", f"{found['run']['id']}, {found['run']['label']}, trained {_moment(found['run']['created'])}"),
        (
            "Registered as",
            ", ".join(f"{v['model']}@{v['version']}" for v in found["registered"]) or "not registered",
        ),
        ("Learned from", data_["name"]),
        ("Checksum of that file", data_["sha256"]),
        ("Steps on the table", str(len(found["steps"]))),
        ("Test rows", f"set aside by {split['strategy']}, seed {split['seed']}" if split else "none"),
        ("Test rows opened", str(len(tests))),
        (
            "What happened to the version",
            "; ".join(f"{e['event']}, {_moment(e['time'])}" for e in found["approvals"]) or "nothing",
        ),
        ("Audit log", "complete" if found["audit_log_intact"] else "was changed by hand"),
    ]
    return {
        "title": f"Origin of {found['file']}",
        "table": get_run(store, found["run"]["id"])["table"],
        "run": found["run"]["id"],
        "text": found["sentence"],
        "scope": "The file is as it was written: its checksum matches.",
        "columns": [
            {"key": "what", "label": "What", "num": False},
            {"key": "value", "label": "Value", "num": False},
        ],
        "rows": [{"what": a, "value": b} for a, b in lines],
    }
