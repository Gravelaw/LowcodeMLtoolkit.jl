"""The description of a model for programmers: the OpenAPI file of its service with every column, its type, the shape of
the answers and of errors, and made-up rows that can be sent as they are."""

from __future__ import annotations

import datetime as dt
from typing import Any

import polars as pl

from . import model_names
from . import portable as core
from . import portable_forecast as pf
from .forecasting import real_time
from .live_rows import MESSAGES, json_type
from .portable import PipelineError
from .project import read_json
from .scoring import NOT_KNOWN, Scorer
from .words import listed, plural

SHARED_BY = 5  # people or rows that must have a label before it is shown
START = dt.datetime(2024, 1, 1)
HISTORY = (30, 120, 400, 1500)  # rows of a made-up history: the first that is long enough


def shared_labels(raw: pl.DataFrame, inputs: dict[str, str], who: pl.Series | None = None) -> dict[str, str]:
    """For each column of labels the most frequent one, if enough people or rows share it. `who` names the people."""
    out = {}
    for name in (c for c, kind in inputs.items() if kind in core.LABEL_TYPES and c in raw.columns):
        rows = pl.DataFrame(
            {"label": raw[name].cast(pl.String), "who": raw[core.ROW] if who is None else who}
        )
        found = (
            rows.drop_nulls("label")
            .group_by("label")
            .agg(rows=pl.len(), who=pl.col("who").n_unique())
            .filter(pl.col("who") >= SHARED_BY)
            .sort(["rows", "label"], descending=[True, False])
        )
        if found.height:
            out[name] = found["label"][0]
    return out


# ---- rows that nobody ever sent


def _middle(shape: dict, whole: bool) -> float | int:
    """About the middle value. The baseline has the nine borders between ten equal parts, fewer if values repeat."""
    edges, share = shape.get("edges") or [0.0], 0.0
    value = edges[-1]
    for edge, part in zip(edges, shape.get("share", []), strict=False):
        share += part
        if share >= 0.5 - 1e-9:
            value = edge
            break
    return round(value) if whole else float(f"{value:.4g}")


def _in_file(spec: dict, name: str | None) -> str | None:
    """What new rows call a column that a table step gave another name."""
    return core.names_before(spec["steps"], spec["inputs"]).get(name, name)


def _value(name: str, kind: str, scorer: Scorer, baseline: dict) -> Any:
    shape = baseline.get("columns", {}).get(name, {})
    if name == _in_file(
        scorer.spec, scorer.spec.get("id")
    ):  # the middle of all customer numbers is still somebody's
        return 1 if kind in core.NUMERIC_TYPES - core.CLOCK_TYPES else "text"
    if kind in core.CLOCK_TYPES:  # its rows hold hours since midnight
        return (START + dt.timedelta(minutes=round(60 * _middle(shape, False)))).time().isoformat()
    if kind in core.NUMERIC_TYPES:
        return _middle(shape, kind in core.WHOLE_TYPES)
    if kind in core.YES_NO_TYPES:
        return True
    if kind in core.DATE_TYPES:
        return START.isoformat() if kind in core.MOMENT_TYPES else START.date().isoformat()
    if kind in core.LABEL_TYPES:
        if "shared" in baseline:
            return baseline["shared"].get(name, "text")
        enough = [k for k, v in shape.get("share", {}).items() if v * baseline.get("rows", 0) >= SHARED_BY]
        return enough[0] if enough else "text"
    return "text"


def _moments(settings: dict, kind: str, count: int) -> list:
    """That many periods after each other, from a made-up start."""
    every = settings["every"]
    if every == "number":
        return list(range(1, count + 1))
    if every in pf.MONTHS:
        months = [i * pf.MONTHS[every] for i in range(count)]
        moments = [START.replace(year=START.year + m // 12, month=m % 12 + 1) for m in months]
    elif every == "weekday":
        days = (START + dt.timedelta(days=i) for i in range(2 * count + 7))
        moments = [d for d in days if d.weekday() < 5][:count]
    else:
        step = dt.timedelta(seconds=pf.EVERY[every][2] or 7 * 86400)
        moments = [START + i * step for i in range(count)]
    return [(m if kind in core.MOMENT_TYPES else m.date()).isoformat() for m in moments]


def example_rows(scorer: Scorer, baseline: dict) -> list[dict]:
    """Made-up rows that the model answers: one, or for a forecast a history that is long enough, and the coming periods
    when the model wants to know something about them."""
    inputs = core.read_inputs(scorer.spec)
    row = {c: _value(c, k, scorer, baseline) for c, k in inputs.items()}
    if not scorer.forecasts:
        return [row]
    settings = scorer.spec["split"]
    time, target = (_in_file(scorer.spec, c) for c in (settings["time"], scorer.spec["target"]))
    low, *_, high = [0.0, *((baseline["columns"].get(target) or {}).get("edges") or [1.0])][-9:]
    rows: list[dict] = []
    coming = int(settings["horizon"]) + pf.delay_of(settings) if pf.used_ahead(scorer.spec) else 0
    for count in HISTORY:
        moments = _moments(settings, inputs[time], count + coming)
        wave = [low + (high - low) * ((7 * i) % 12) / 11 for i in range(count)]
        whole = inputs.get(target) in core.WHOLE_TYPES
        values = [round(v) if whole else float(f"{v:.4g}") for v in wave]
        values += [None] * coming
        made = (dict(zip((time, target), pair, strict=True)) for pair in zip(moments, values, strict=True))
        rows = [row | {c: v for c, v in one.items() if c in inputs} for one in made]
        try:
            scorer.records(rows)
        except PipelineError:
            continue
        break
    return rows


# ---- the description


def _columns(scorer: Scorer, baseline: dict) -> dict:
    """Every column of a row as a schema."""
    refuses = {_in_file(scorer.spec, name) for name in core.refusing(scorer.fitted)}
    out, learned = {}, {_in_file(scorer.spec, c): ends for c, ends in (scorer.learned or {}).items()}
    for name, kind in core.read_inputs(scorer.spec).items():
        as_json = json_type(kind)
        blank = bool(baseline.get("columns", {}).get(name, {}).get("missing"))
        words = [f"{core.TYPES[kind][0].upper()}{core.TYPES[kind][1:]}."]
        if kind in core.DATE_TYPES:
            words = [
                "Date and time, such as 2024-01-31T13:45:00."
                if kind in core.MOMENT_TYPES
                else "Date, such as 2024-01-31."
            ]
            if zone := core.zone_of(kind):
                words.append(
                    f"What the clocks in {zone} show, or with an offset, such as 2024-01-31T13:45:00+01:00."
                )
        elif kind in core.CLOCK_TYPES:
            words = ["Time of day, such as 16:55:00."]
        elif kind in core.SIGNED_TYPES:
            words = ["A number."]
        if name in learned and as_json["type"] != "string":
            words.append("In training from {:.6g} to {:.6g}.".format(*learned[name]))
        words.append("May be null." if blank else "Never blank in training.")
        if name in refuses:
            words.append("A label that was never in training is refused.")
        out[name] = {**as_json, "description": " ".join(words)}
        if blank:
            out[name]["type"] = [as_json["type"], "null"]
    return out


def _answer(scorer: Scorer, rows: list[dict]) -> tuple[dict, list[dict]]:
    """The shape of one answer, from the types of a real one, and the answers to the example."""
    raw, _ = scorer.read_records(rows)
    result, _ = scorer.table(scorer.frame(raw.lazy(), False), "both", None, False, refuse=False)
    spec, properties = scorer.spec, {}
    for name, dtype in result.schema.items():
        kind = "string"
        if dtype.is_numeric():
            kind = "integer" if dtype.is_integer() else "number"
        elif dtype == pl.Boolean:
            kind = "boolean"
        properties[name] = {"type": [kind, "null"]}
    if spec.get("classes") and spec["target"] in properties:
        properties[spec["target"]]["description"] = "One of: " + ", ".join(map(str, spec["classes"])) + "."
    around = scorer.fitted.get("around")
    if around and spec["task"] == "classification":
        properties[core.likely_column(spec)]["description"] = (
            f"The likely classes with a comma between them. They should hold the real one for {around['share']:.0%} of "
            "the rows of each class."
        )
    elif around:
        for name, end in zip(core.range_columns(spec), ("Lower", "Upper"), strict=True):
            properties[name]["description"] = (
                f"{end} end of the range that should hold {around['share']:.0%} of the real values."
            )
    answers = scorer.as_json(result)
    for name in scorer.as_text & properties.keys():
        properties[name] = {
            "type": ["string", "null"],
            "description": "A whole number as text, because it is too large for some programs.",
        }
    if scorer.place in properties:
        properties[scorer.place]["description"] = (
            f"The place among the rows of this request with the same {listed(core.as_names(spec['within']))}, 1 for the highest. "
            "Send all rows of a list together."
        )
    return {"type": "object", "required": list(properties), "properties": properties}, answers


CODES = [
    *MESSAGES,
    *("wrong_type", "unreadable", "rule_broken"),
    *("new_label", "expected_label", "far_outside", "unused_column"),
]  # what single values can have; a row that fails in another way has the code of that error
ERROR = {
    "type": "object",
    "required": ["message"],
    "properties": {
        "row": {"type": "integer", "description": "Which of the rows, from 1."},
        "column": {"type": ["string", "null"]},
        "field": {"type": "string", "description": "The part of the request that has another form."},
        "message": {"type": "string", "description": "What is wrong, for people."},
        "code": {
            "type": "string",
            "description": f"What is wrong, for programs, such as {', '.join(CODES)}.",
        },
        "expected": {"type": "string", "description": "What the column takes, in words."},
        "others": {
            "type": "array",
            "items": {"type": "object"},
            "description": "Further problems of the same row, each with column, message and code.",
        },
    },
}
PROBLEM = {
    "type": "object",
    "required": ["title", "status", "code", "errors"],
    "properties": {
        "title": {"type": "string", "description": "What is wrong, for people."},
        "status": {"type": "integer"},
        "code": {"type": "string", "description": "What is wrong, for programs."},
        "errors": {"type": "array", "items": {"$ref": "#/components/schemas/RowError"}},
    },
}
MODEL = {
    "type": "object",
    "required": ["name", "version", "run", "sha256"],
    "properties": {
        "name": {"type": "string"},
        "version": {"type": ["integer", "null"]},
        "run": {"type": "string"},
        "sha256": {"type": "string"},
    },
}


def _strings(description: str) -> dict:
    return {"type": "array", "items": {"type": "string"}, "description": description}


def with_columns(general: dict, scorer: Scorer, manifest: dict, needs_key: bool = False) -> dict:
    """The general description of the service, filled in for this version of the model."""
    if needs_key:
        general["components"]["securitySchemes"] = {"key": {"type": "http", "scheme": "bearer"}}
        for address, ways in general["paths"].items():
            for about in ways.values() if address != "/health" else ():
                about["security"] = [{"key": []}]
    path = scorer.folder / "baseline.json"
    baseline = read_json(path) if path.is_file() else {}
    rows = example_rows(scorer, baseline)
    try:
        answer, answers = _answer(scorer, rows)
    except PipelineError:  # no made-up row fits, such as text that a step reads a dose from
        answer, answers, rows = {"type": "object", "description": "The answer to one row."}, [], []
    names = {
        "name": scorer.name,
        "version": scorer.version,
        "run": manifest["run"],
        "sha256": scorer.sha256,
    }
    if (manifest.get("codes") or {}).get(scorer.spec["target"]) and "properties" in answer:
        name = "label_name" if "label" in answer["properties"] else "label"
        words = "With `labels`: the name of the answer, which is a code."
        answer["properties"][name] = {"type": ["string", "null"], "description": words}
    columns = _columns(scorer, baseline)
    schemas = general["components"]["schemas"]
    for unused in ("HTTPValidationError", "ValidationError"):
        schemas.pop(unused, None)
    schemas |= {
        "Row": {"type": "object", "required": list(columns), "properties": columns},
        "Answer": answer,
        "Model": MODEL,
        "RowError": ERROR,
        "Problem": PROBLEM,
        "PredictResponse": {
            "type": "object",
            "required": ["model", "predictions", "warnings"],
            "properties": {
                "model": {"$ref": "#/components/schemas/Model"},
                "predictions": {"type": "array", "items": {"$ref": "#/components/schemas/Answer"}},
                "warnings": _strings("What to know before using the answers."),
                **(
                    {
                        "plan_sha256": {
                            "type": "string",
                            "description": "A checksum of what was known ahead. The same plan gives the same one.",
                        }
                    }
                    if scorer.forecasts
                    else {}
                ),
                "prediction_ids": _strings("Names of the answers, to send what really happened later."),
                "rows": {
                    "type": "array",
                    "items": {"type": "integer"},
                    "description": "With on_error skip: the row that each prediction belongs to, from 1.",
                },
                "errors": {
                    "type": "array",
                    "items": {"$ref": "#/components/schemas/RowError"},
                    "description": "With on_error skip: the rows without an answer, and why.",
                },
            },
        },
    }
    for name in ("PredictRequest", "ExplainRequest"):
        if name in schemas:
            schemas[name]["properties"]["rows"]["items"] = {"$ref": "#/components/schemas/Row"}
    fails = {"content": {"application/problem+json": {"schema": {"$ref": "#/components/schemas/Problem"}}}}
    said = {
        "401": "The API key is missing or wrong.",
        "413": "Too many rows, or more than 10 MB.",
        "422": "The rows cannot be answered. The errors say which and why.",
    }
    for address, ways in general["paths"].items():
        for way, about in ways.items():
            if way == "post":
                about["responses"] |= {code: {"description": text, **fails} for code, text in said.items()}
            elif address != "/health":
                about["responses"]["401"] = {"description": said["401"], **fails}
    predict = general["paths"]["/v1/predict"]["post"]
    if rows:
        predict["requestBody"]["content"]["application/json"]["example"] = {"rows": rows}
    predict["responses"]["200"]["content"]["application/json"] = {
        "schema": {"$ref": "#/components/schemas/PredictResponse"},
        **({"example": {"model": names, "predictions": answers, "warnings": []}} if rows else {}),
    }
    general["info"]["description"] = _words(scorer, manifest, bool(rows))
    return general


def _words(scorer: Scorer, manifest: dict, example: bool) -> str:
    version = f", version {scorer.version}" if scorer.version else ""
    text = f"{manifest['name']}{version}: {model_names.today(manifest['label'])}."
    if scorer.forecasts:
        ahead = manifest["forecast"]
        text += (
            f" Send the history of {manifest['target']}, one row per {ahead['every']}. The answer is the next "
            f"{plural(ahead['horizon'], 'value')}, for {real_time(ahead['horizon'], ahead['every'])}."
        )
    elif manifest["target"]:
        text += f" It predicts {manifest['target']}."
    if example:
        text += " The example rows are made up."
    return text if scorer.learned is not None or scorer.forecasts else f"{text} {NOT_KNOWN}"
