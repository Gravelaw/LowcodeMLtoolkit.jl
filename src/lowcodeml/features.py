"""What the preparation did to the columns, in a form that can be drawn: before and after, bins, choices."""

from __future__ import annotations

import calendar

import numpy as np
import polars as pl

from . import codes, store_files
from . import data as tables
from . import portable as core
from .portable import FOLD, ROW, PipelineError
from .project import Store

MAX_SHOWN = 15  # labels and words per column
SAMPLE = 20_000  # rows behind the pictures of groups and unusual rows


def preview(
    store: Store,
    model: str,
    prep: dict | str | None = None,
    features: list[str] | None = None,
    log_target: bool = False,
    target_scale: dict | str | None = None,
    seed: int = 42,
    split_id: str | None = None,
    meanings: dict[str, str] | str | None = None,
) -> dict:
    """What these settings would do, learned from all development rows. Nothing is trained or stored."""
    from . import training

    split = training.get_split(store, split_id)
    if split["settings"]["strategy"] == "horizon":
        raise PipelineError(
            "Forecasts learn from past values and the calendar, so there is no preparation to show.", "usage"
        )
    if split["stale"]:
        raise PipelineError("The table changed after this split was made. Create a new split.", "stale_split")
    task = store.manifest()["task"]
    core.check_model(model, task, {})
    if model == "baseline":
        raise PipelineError("The average uses no columns, so there is nothing to prepare.")
    chosen, notes = training.feature_choice(store, split, features, prep)
    if model == "stack":
        notes.append("In a stack every model prepares the columns in its own way. This is what an SVM gets.")
        model = "svm"
    if prep is None:
        prep = training.saved_prep(store, split["table"], chosen)
    meant, said = codes.for_models(
        store,
        split["table"],
        store_files.scan(tables.split_file(store, split["id"], "dev")),
        chosen,
        meanings,
    )
    notes += said
    settings = core.check_prep(
        codes.add_to(training.prep_settings(prep, chosen, training.columns_there(store, split)), meant),
        chosen,
    )
    [settings], chosen, said = training.with_groups(store, split, [settings], chosen)
    notes += said
    spec = {
        "task": task,
        "target": split["target"],
        "event": split.get("event"),
        "classes": split["classes"],
        "labels": split["labels"],
        "log_target": log_target,
        "prep": settings,
    }
    df = store_files.read(
        tables.split_file(store, split["id"], "dev"), [ROW, FOLD, *core.answer_columns(spec), *chosen]
    )
    core.check_pieces(df, chosen, spec["prep"])
    y, learned = core.real_values(df, spec), None
    if wanted := core.check_target_scale(target_scale) if task == "regression" else None:
        learned = core.learn_scale(y, wanted["scale"])
        y = core.to_scale(y, learned)
    if core.is_survival(spec):
        y = core.learning_signal(y)
    options: dict = {"later": split["settings"]["strategy"] == "time"}
    if core.is_multiclass(spec):
        seen, y = np.unique(y, return_inverse=True)
        options |= {"classes": len(seen), "outcomes": [split["classes"][int(c)] for c in seen]}
    state = core.fit_prep(df, chosen, spec["prep"], model, None, y, seed=seed, **options)
    return {
        "model": model,
        "table": split["table"],
        "notes": notes,
        "suggested": suggestions(df.select(chosen), spec["prep"])
        + (suggest(store, chosen, split["id"])["suggested"] if features is None else []),
        **describe(df, {"spec": spec, "prep": state, "target": learned}),
    }


def describe(df: pl.DataFrame, fitted: dict, folds: list[list[dict]] | None = None) -> dict:
    """The fitted preparation with small, plot-ready summaries of the rows it was learned from.

    `folds` holds the preparation of each fold. It shows whether a choice holds or changes with the rows.
    """
    spec, state = fitted["spec"], fitted["prep"]
    learned = fitted.get("target") or (fitted.get("model") or {}).get("target")
    simple = not core.is_multiclass(spec)
    truth = core.real_values(df, {**spec, "log_target": False}) if simple else None
    outcome = (spec["labels"] or spec["classes"])[1] if simple and spec["classes"] else None
    if core.is_survival(spec):  # the share of rows for which it happened while they were watched
        truth, outcome = truth[:, 1], f"{spec['event']['column']} = {spec['event']['value']}"
    out: dict = {
        "rows": df.height,
        "outcome": outcome,
        "columns": [],
        "numbers": [],
        "bins": [],
        "labels": [],
        "dates": [],
        "answers": [],
        "pieces": [],
        "words": [],
        "against": [],
        "products": [],
        "components": [],
        "groups": None,
        "unusual": None,
        "squeezed": None,
        "matrix_columns": len(core.prep_names(state)),
    }
    chosen = any("gain" in s for s in state) or any(s["kind"] == "dropped" for s in state)
    for s in state:
        kind, name = s["kind"], s["name"]
        if kind == "product":
            out["products"].append(
                {"name": name, "strength": s["strength"], **_steady(folds, name, "product")}
            )
            continue
        if kind == "against":
            out["against"].append(_compared(df, s))
            continue
        if kind == "component":
            weights = sorted(zip(s["of"], s["weights"], strict=True), key=lambda w: -abs(w[1]))
            out["components"].append(
                {
                    "name": name,
                    "share": s["share"],
                    "weights": [{"column": c, "weight": w} for c, w in weights],
                }
            )
            continue
        if kind == "group":
            out["groups"] = _row_groups(df, s, truth, folds)
            continue
        if kind == "unusual":
            out["unusual"] = _unusual_rows(df, s, truth)
            continue
        if kind == "squeezed":
            back = [float(np.mean([s["told"][j] for j in at])) for at in core.matrix_columns(s["inner"])]
            told = zip(s["of"], back, s["parts"], strict=True)
            out["squeezed"] = {
                "columns": s["columns"],
                "inputs": sorted(
                    ({"column": c, "back": min(1.0, max(0.0, b)), "share": p} for c, b, p in told),
                    key=lambda one: -one["back"],
                ),
            }
            continue
        row = {"column": name, "kept": kind not in ("dropped", "empty"), "did": _words_for(s, spec)}
        if chosen:
            row |= {"gain": s.get("gain"), "noise": s.get("noise"), **_steady(folds, name, None)}
        out["columns"].append(row)
        if kind == "number" and (s["clip"] or s["power"]):
            shown = _before_after(df[name], s)
            if (
                shown["below"] or shown["above"] or s["power"]
            ):  # limits that touch no value change nothing here
                out["numbers"].append(shown)
        elif kind == "bins":
            out["bins"].append({"column": name, "groups": _bins(df[name], s, truth)})
        elif kind == "target":
            out["labels"].append(_label_averages(df[name], s, spec, out["outcome"], learned))
        elif kind == "date":
            out["dates"].append(_date_parts(df[name], s, truth))
        elif kind == "answers":
            out["answers"].append(_answers(df[name], s, truth))
        elif kind == "pieces":
            out["pieces"].append(_pieces(df[name], s))
        elif kind == "words":
            pairs = list(zip(s["words"], s["share"], strict=True))[:MAX_SHOWN]
            out["words"].append(
                {
                    "column": name,
                    "count": len(s["words"]),
                    "words": [{"word": w, "share": v} for w, v in pairs],
                }
            )
    out["numbers"].sort(key=lambda n: -abs(n["skew_before"]))
    return out


def suggest(store: Store, known: list[str] | None = None, split_id: str | None = None) -> dict:
    """What the usual preparation would miss in the rows to learn from: cells with several answers, and dates. Columns
    that are `known` are passed over."""
    from . import training

    split = training.get_split(store, split_id)
    if split["stale"]:
        raise PipelineError("The table changed after this split was made. Create a new split.", "stale_split")
    chosen, _ = training.feature_choice(store, split)
    path = tables.split_file(store, split["id"], "dev")
    types, roles = store_files.schema(path), store.table_entry(split["table"])["roles"]
    kinds = tables.types_after(split["steps"], split["types"])
    texts = [c for c, t in kinds.items() if t in core.TEXT_TYPES and c in types and c not in roles]
    times = [c for c, r in roles.items() if r == "time" and c in types]
    asked = [
        c for c in dict.fromkeys([*chosen, *texts, *times]) if c not in (known or [])
    ]  # texts are left out by themselves
    asked = [c for c in asked if types[c] in (pl.String, pl.Date) or isinstance(types[c], pl.Datetime)]
    if split["settings"]["strategy"] == "horizon" or not asked:
        return {"suggested": []}
    return {"suggested": suggestions(store_files.read(path, asked), core.check_prep({}))}


def suggestions(df: pl.DataFrame, prep: dict) -> list[dict]:
    """Per column a question and the settings that answer it with yes. A large table is judged by a sample."""
    out = []
    some = df[core.some_rows(df.height, SAMPLE, 0)]
    for column in some:
        own, name = {**prep, **prep["columns"].get(column.name, {})}, column.name
        if column.dtype == pl.String and own["text"] in ("auto", "labels"):
            if separator := core.find_separator(column):
                example = column.filter(column.str.contains(separator, literal=True)).drop_nulls()[0]
                example = " ".join(example[:60].split("\n"))
                text = f'{name} seems to hold several answers per cell, such as "{example}". Give each answer its own column?'
                out.append(
                    {"column": name, "text": text, "words": "Split the answers", "prep": {"text": "answers"}}
                )
            elif many := _mostly_once(df[name]):
                text = (
                    f"{name} has {many:,} different spellings, most used once. Compare them by their pieces?"
                )
                out.append(
                    {
                        "column": name,
                        "text": text,
                        "words": "Use pieces of letters",
                        "prep": {"text": "pieces"},
                    }
                )
        elif (
            isinstance(column.dtype, pl.Datetime)
            and own.get("dates") != "parts"
            and column.dt.hour().n_unique() > 2
        ):
            text = f"The model sees {name} as one long number and cannot tell morning from evening. Use its parts?"
            words = "Use hour, weekday and month"
            out.append({"column": name, "text": text, "words": words, "prep": {"dates": "parts"}})
    return out


def _mostly_once(column: pl.Series) -> int:
    """How many different texts there are, when more than half of them occur once and they are no sentences."""
    counts = column.drop_nulls().value_counts(name="__rows")["__rows"]
    if len(counts) < core.MANY_TEXTS or (counts == 1).sum() <= len(counts) / 2:
        return 0
    return 0 if core._is_prose(column, core.MANY_LABELS) else len(counts)


def _date_parts(column: pl.Series, s: dict, truth: np.ndarray | None) -> dict:
    """Rows and the average outcome for each hour, weekday and month."""
    names = {"weekday": calendar.day_abbr, "month": calendar.month_abbr[1:]}
    parts = []
    for part in (p["part"] for p in s["periods"]):
        values, groups = core._date_part(column, part), []
        for value in range(0 if part == "hour" else 1, core.PARTS[part] + (part != "hour")):
            here = values == value
            if rows := int(here.sum()):
                average = float(truth[here].mean()) if truth is not None else None
                label = f"{value}:00" if part == "hour" else names[part][value - 1]
                groups.append({"group": label, "rows": rows, "average": average})
        parts.append({"part": part, "groups": groups})
    return {"column": column.name, "parts": parts}


def _pieces(column: pl.Series, s: dict) -> dict:
    """The most common pieces, and texts that look nearly the same to the model though they are written differently."""
    texts = column.drop_nulls().cast(pl.String).value_counts(name="rows")
    texts = texts.sort(["rows", column.name], descending=[True, False]).head(500)
    x = core._piece_matrix(texts[column.name], {**s, "missing": False})[0]
    x /= np.maximum(np.linalg.norm(x, axis=1), 1e-12)[:, None]
    alike = np.triu(x @ x.T, 1)
    pairs = []
    for at in np.argsort(-alike, axis=None, kind="stable")[: 20 * MAX_SHOWN]:
        a, b = divmod(int(at), len(x))
        if alike[a, b] < 0.5 or len(pairs) == 10:
            break
        if not any({a, b} & set(p["at"]) for p in pairs):
            pairs.append({"at": (a, b), "alike": float(alike[a, b])})
    names, rows = texts[column.name], texts["rows"]
    return {
        "column": column.name,
        "count": len(s["pieces"]),
        "columns": s["columns"],
        "told": s["told"],
        "words": [{"word": w, "share": v} for w, v in zip(s["pieces"], s["share"], strict=False)][:MAX_SHOWN],
        "alike": [
            {"one": names[a], "other": names[b], "alike": p["alike"], "rows": int(rows[a] + rows[b])}
            for p in pairs
            for a, b in [p["at"]]
        ],
    }


def _answers(column: pl.Series, s: dict, truth: np.ndarray | None) -> dict:
    """How often each answer was given, and the average outcome where it was."""
    found, rows = core._answer_matrix(column, s)[0], []
    names = [*s["answers"], *([core.OTHER] if s["other"] else []), *([core.MISSING] if s["missing"] else [])]
    for i, name in enumerate(names[:MAX_SHOWN]):
        here = found[:, i] > 0
        average = float(truth[here].mean()) if truth is not None and here.any() else None
        rows.append({"group": name, "rows": int(here.sum()), "average": average})
    return {"column": column.name, "count": len(s["answers"]), "groups": rows}


def _row_groups(df: pl.DataFrame, s: dict, truth: np.ndarray | None, folds: list[list[dict]] | None) -> dict:
    """The groups that became an input: size, average outcome, what sets each apart, and whether they last."""
    rows = core.some_rows(df.height, SAMPLE, 0)
    sample, truth = df[rows], None if truth is None else truth[rows]

    def numbers(entry: dict) -> np.ndarray:
        x = core.apply_prep(sample, entry["inner"])[0]
        return core.group_numbers(core.predict_patterns(entry["model"], x))

    x, own = core.apply_prep(sample, s["inner"])[0], numbers(s)
    names, spread = core.prep_names(s["inner"]), x.std(axis=0)
    away = (np.array(s["model"]["centers"]) - x.mean(axis=0)) / np.where(spread > 0, spread, 1.0)
    shown = np.argsort(-np.abs(away).max(axis=0), kind="stable")[:MAX_SHOWN]
    groups = []
    for i, share in enumerate(s["sizes"]):
        here = own == i + 1
        average = float(truth[here].mean()) if truth is not None and here.any() else None
        groups.append({"group": f"group {i + 1}", "share": share, "average": average})
    out = {
        "groups": groups,
        "columns": [names[j] for j in shown],
        "away": away[:, shown].tolist(),
        "parts": _by_share(s),
        "stability": None,
    }
    if folds:
        from sklearn.metrics import adjusted_rand_score

        others = [e for f in folds for e in f if e["kind"] == "group"]
        if others:
            out["stability"] = float(np.mean([adjusted_rand_score(own, numbers(e)) for e in others]))
    return out


def _unusual_rows(df: pl.DataFrame, s: dict, truth: np.ndarray | None) -> dict:
    """The score that became an input, in ten equal parts from the most ordinary to the most unusual rows."""
    rows = core.some_rows(df.height, SAMPLE, 0)
    score = core.predict_patterns(s["model"], core.apply_prep(df[rows], s["inner"])[0])
    parts = []
    for part in np.array_split(np.argsort(score, kind="stable"), 10):
        if len(part):
            average = None if truth is None else float(truth[rows][part].mean())
            parts.append(
                {"from": float(score[part].min()), "to": float(score[part].max()), "average": average}
            )
    return {"histogram": histogram(score), "tenths": parts, "parts": _by_share(s)}


def _by_share(s: dict) -> list[dict]:
    pairs = sorted(zip(s["of"], s["parts"], strict=True), key=lambda p: -p[1])
    return [{"column": c, "share": v} for c, v in pairs]


def _steady(folds: list[list[dict]] | None, name: str, kind: str | None) -> dict:
    """In how many folds the same choice was made."""
    if not folds:
        return {}
    if kind:
        same = sum(any(s["name"] == name and s["kind"] == kind for s in f) for f in folds)
    else:
        same = sum(any(s["name"] == name and s["kind"] not in ("dropped", "empty") for s in f) for f in folds)
    return {"folds_kept": same, "folds": len(folds)}


def _words_for(s: dict, spec: dict) -> str:
    """One phrase per column for the table."""
    kind = s["kind"]
    if kind == "against":
        return f"minus the average of the same {s['of'][1]}, learned from {len(s['levels']):,} of them"
    if kind == "dropped":
        return f"dropped: {s['why']}"
    if kind == "empty":
        return "left out: no values in the training rows"
    if kind == "bins":
        return f"put in {len(s['edges']) + 1} groups"
    if kind == "target":
        if core.is_survival(spec):
            return "each label replaced by how much sooner it happens there"
        return "each label replaced by its average target"
    if kind == "words":
        return f"{len(s['words'])} words counted"
    if kind == "pieces":
        shortest, longest = s["letters"]
        size = f"{shortest}" if shortest == longest else f"{shortest} to {longest}"
        return f"{len(s['pieces']):,} pieces of {size} letters, reduced to {s['columns']} columns"
    if kind == "answers":
        between = {"\n": "a line break", ",": "a comma", ";": "a semicolon", "|": "a vertical bar"}
        said = f"{len(s['answers'])} answers, each in a column of its own, split at {between.get(s['separator'], s['separator'])}"
        return said + (", rarer ones grouped" if s["other"] else "")
    if kind == "date":
        named = [p["part"] for p in s["periods"]]
        kept = (
            "beside the date itself"
            if s["itself"]
            else "without the date itself, because the split is by time"
        )
        return f"its {', '.join(named[:-1])}{' and ' if named[1:] else ''}{named[-1]}, {kept}"
    held = ", kept because the drawn network cannot do without it" if s.get("held") else ""
    if s.get("place"):
        low, high = (
            f"{s['values'][i][0]:g}" for i in (2, -1)
        )  # places in the whole list, also of steps without rows
        return f"{len(s['levels'])} steps, as one number: {low} is {s['levels'][0]}, {high} is {s['levels'][-1]}{held}"
    if s.get("in_order") and kind != "codes":
        steps = [*s["levels"], *([s["reference"]] if s["reference"] is not None else [])]
        return f"{len(steps)} steps, a column for each{held}"
    if s.get("ordered"):
        return f"{len(s['levels'])} steps, split along their order{held}"
    if kind in ("onehot", "codes"):
        count = len(s["levels"]) + (s["reference"] is not None)
        blank = f", blanks count as {s['common']}" if s.get("common") is not None else ""
        return f"{count} label{'' if count == 1 else 's'}{', rarer ones grouped' if s['other'] else ''}{blank}{held}"
    parts = []
    if s["clip"]:
        parts.append(f"limited to {s['clip'][0]:.4g} to {s['clip'][1]:.4g}")
    if s["power"]:
        parts.append("long tail pulled in")
    if s["flag"]:
        parts.append(f"{_filled(s)} and marked")
    elif s.get("how") == "keep":
        parts.append("blanks left as they are, for the trees to place")
    elif s.get("how"):
        parts.append(_filled(s))
    if how := {
        "robust": "middle and quartiles",
        "minmax": "lowest to highest value",
    }.get(s.get("scale")):
        parts.append(f"scaled by {how}")
    elif s.get("spread", 1.0) != 1.0:
        parts.append("centred and scaled")
    if s.get("hidden"):
        parts.append("mixed into the components")
    return (", ".join(parts) or "used as it is") + held


def _filled(s: dict) -> str:
    if s.get("estimate"):
        names = [f["name"] for f in s["estimate"]["from"]]
        more = f" and {len(names) - 3} more" if len(names) > 3 else ""
        return f"missing estimated from {', '.join(names[:3])}{more}"
    return f"missing filled with {s['fill']:.4g}"


def histogram(values: np.ndarray) -> dict:
    counts, edges = np.histogram(values, bins=min(24, max(5, int(np.sqrt(len(values))))))
    return {"edges": edges.tolist(), "counts": counts.tolist()}


def _before_after(column: pl.Series, s: dict) -> dict:
    present = column.drop_nulls()
    before, after = core._as_float(present), core._numbers(present, s)
    low, high = s["clip"] or (None, None)
    return {
        "column": column.name,
        "clip": s["clip"],
        "below": int((before < low).sum()) if s["clip"] else 0,
        "above": int((before > high).sum()) if s["clip"] else 0,
        "lambda": s["power"]["lambda"] if s["power"] else None,
        "skew_before": core.skewness(before),
        "skew_after": core.skewness(after),
        "before": histogram(before),
        "after": histogram(after),
    }


def _bins(column: pl.Series, s: dict, truth: np.ndarray | None) -> list[dict]:
    code, out = core._bin_codes(column, s), []
    for value, label in [*enumerate(core.bin_labels(s["edges"]), 2), (1, core.MISSING)]:
        here = code == value
        rows = int(here.sum())
        if rows or value != 1:
            average = float(truth[here].mean()) if truth is not None and rows else None
            out.append({"group": label, "rows": rows, "average": average})
    return out


def _compared(df: pl.DataFrame, s: dict) -> dict:
    """The learned averages of the largest groups, as they are taken off."""
    column, group = s["of"]
    away = core._away(s, df[column], core._label_codes(df[group], s["levels"]))
    shown = zip(s["levels"][:MAX_SHOWN], s["rows"], s["values"][2:], strict=False)
    return {
        "name": s["name"],
        "column": column,
        "group": group,
        "smoothing": s["smoothing"],
        "average": s["overall"],
        "count": len(s["levels"]),
        "before": histogram(core._as_float(df[column].drop_nulls())),
        "after": histogram(away[~df[column].is_null().to_numpy()]),
        "groups": [{"label": n, "rows": r, "average": v} for n, r, v in shown],
    }


def _label_averages(
    column: pl.Series, s: dict, spec: dict, outcome: str | None, target: dict | None = None
) -> dict:
    """The learned averages of the most common labels, in units of the target. `target` is the scale it was learned on."""
    model = {"target": {**target, "shift": 0.0}} if target else None  # the correction is about whole answers
    values = np.array(s["values"])
    values = values if s["outcomes"] else core.decode(values, spec, model)
    rows = np.bincount(core._label_codes(column, s["levels"]), minlength=len(values))
    names = [*s["levels"][:MAX_SHOWN], *([core.OTHER] if s["other"] else [])]
    places = [*range(2, len(s["levels"][:MAX_SHOWN]) + 2), *([0] if s["other"] else [])]
    outcomes = s["outcomes"] or ["how much sooner than usual" if core.is_survival(spec) else outcome]
    return {
        "column": column.name,
        "count": len(s["levels"]),
        "outcomes": outcomes,
        "labels": [
            {"label": n, "rows": int(rows[at]), "averages": values[at].tolist()}
            for n, at in zip(names, places, strict=True)
        ],
    }
