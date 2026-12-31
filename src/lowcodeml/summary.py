"""What a run is worth, in words: one sentence, the cautions in order of weight, and the whole result for the report.

Everything here is read from what the run and the split have stored. The test rows are never opened, and nothing is
calculated anew except the comparison with other runs, which uses their stored scores per fold. So it works for every
kind of model, and also when the rows were deleted.
"""

from __future__ import annotations

import re
from contextlib import suppress
from typing import Any

from . import data, forecasting, locked, not_in_data, scores, training, weak
from .portable import (
    LIST_SCORES,
    PATTERN_TASKS,
    PipelineError,
    as_names,
    higher_is_better,
    mean_loss,
    read_inputs,
    sha256_file,
)
from .project import Store
from .related import told_copies
from .report import groups_words
from .side_by_side import beside_words
from .words import listed, num, pct, plural

LEVELS = {"stop": "Do not use yet", "care": "Read with care", "know": "Good to know"}
MOST = 3  # cautions that are shown; the rest is folded
PARTS = {
    "tested": "How it was tested",
    "scores": "Scores beside the simple guess",
    "runs": "Other runs on the same rows",
    "columns": "What it relies on",
    "weak": "Where it is weakest",
    "needs": "Columns that new rows need",
}
_ON_ITS_OWN = re.compile(r"^By .+?, this model is not better than .+?\.(\s+|$)")
# How much a note of a run weighs. What nobody thought of here is read with care, so a new note cannot go unnoticed.
_STOP = ("this model is not better than", "no clearer than in shuffled data", data.NOT_KNOWN_YET)
_KNOW = re.compile(
    r"left out: |was left out\b|^Used the (saved preparation|preparation saved)|^Ended by hand|^Stopped \d|^(Best of|Chosen from) [\d,]+ trials|^Continues |^Its settings were chosen among|"
    r"^Weak trials were not stopped|^The search (began|ended|was ended)|^Not tried, because|trials stopped after their first|"
    r"^The best value lies at the edge|^The penalty dropped (no|\d)|^All in all this took|^The time was up before|^Trained on the CPU|^You asked for the|^The largest number tried|"
    r"^Forecasts use past values|from the latest part of the history only|^Not used: |^This model does not use |^In this average, |^Left out of the average: |values to learn from lay more than|rows are flagged, more than asked|"
    r"^The answer is yes from a chance|counts? the same\b|"
    r"^Left out, because another|^No two columns say|^Every .+ has the same number of rows|^All weights in|"
    r"^The trials learned with one seed|^The best model is not a boosted tree|^The first fold learned from|"
    r"^Used [\d,]+ trees, the usual|^Used [\d,]+ steps and not|^A stack gives each model its share by|Its chances were corrected afterwards|^With a direction, each split|^Learned .+ The answers stand for the average|"
    r"^Each row counts by|^Each '.+' counts once|^Every row counted the same\. |^The model keeps [\d,]+ averages|"
    r"categories (has|have) no training rows\. They follow a rule|that somebody said to answer like another"
)


# ---- one sentence


def simplest(run: dict, metric: str | None = None) -> str:
    """The simplest answer, which every model has to beat by this score."""
    if run["task"] == "forecasting":
        return forecasting.guess_of(run)["label"]
    if run["task"] == "survival":
        return "giving every row the same curve"
    return f"always predicting {training.simplest(run, _way(run, metric))}"


def _way(run: dict, metric: str | None = None) -> str | None:
    """What the single number is for a score, see `training.GUESSES`."""
    return run.get("simple_guess", {}).get(metric or run["metric"])


def beats_simple(run: dict) -> bool:
    metric, base = run["metric"], run.get("baseline")
    itself = forecasting.is_guess(run) if run["task"] == "forecasting" else run["model"] == "baseline"
    if itself or not base or metric not in run["summary"] or metric not in base:
        return True
    return mean_loss(metric, run["summary"], run["spec"]) < mean_loss(metric, base, run["spec"])


def in_plain_words(run: dict) -> str:
    """One sentence about how good a run is, without the name of a score."""
    summary, base, curves, spec = run["summary"], run.get("baseline"), run.get("curves") or {}, run["spec"]
    task = run["task"]
    if task == "clustering":
        return groups_words(run)
    if task == "anomaly":
        from .patterns import known_words

        found = run["result"]
        return (
            f"{plural(found['flagged'], 'row')} flagged of {num(run['rows'])} ({pct(found['flagged_share'], 2)}). "
            f"Stability {num(summary['stability']['mean'], 2)}: how much the flagged rows overlap when the method "
            "learns from other rows; 1 means the same rows, 0 none."
        ) + (f" {known_words(run['known'])}" if run.get("known") else "")
    target = spec["target"]
    if task == "forecasting":
        text = f"On average the forecast of {target} is {num(summary['mae']['mean'], 3)} off."
        if forecasting.is_guess(run):
            return f"{text} It is the best of the simple guesses, which every model has to beat."
        simple = simplest(run)
        text += f" {simple[0].upper()}{simple[1:]} is {num(base['mae']['mean'], 3)} off."
        return f"{text} {forecasting.verdict_words(run)}".strip()
    if task == "survival":
        return _survival_words(run)
    if run["metric"] in LIST_SCORES and (places := curves.get("places")):
        top = min(spec["top"], len(places["share"]))
        first = "in first place" if top == 1 else f"among the first {top}"
        return (
            f"In {pct(places['share'][top - 1], 0)} of the lists a right row is {first}. Shuffled lists would manage "
            f"that in {pct(places['chance'][top - 1], 0)}."
        )
    if task == "regression":
        errors = curves["residuals"]
        real = [p + r for p, r in zip(errors["predicted"], errors["residual"], strict=True)]
        text = (
            f"On average a prediction of {target} is {num(summary['mae']['mean'], 3)} off, where {target} is about "
            f"{num(sum(real) / len(real), 3)}."
        )
        if run["model"] == "baseline":
            return text
        return f"{text} Always guessing {training.simplest(run, _way(run, 'mae'))} is {num(base['mae']['mean'], 3)} off."
    if curves.get("classes"):
        if run.get("threshold_rule") == "cheapest":  # then the simple guess is the cheapest answer too
            rows = [c["rows"] for c in curves["classes"]]
            return (
                f"The answer is the one that should cost least, and it is right for "
                f"{pct(summary['accuracy']['mean'], 0)} of the rows. Always the most common one would be right for "
                f"{pct(max(rows) / sum(rows), 0)}, but its mistakes can cost more."
            )
        return (
            f"The answer is right for {pct(summary['accuracy']['mean'], 0)} of the rows. Always the most common one "
            f"would be right for {pct(base['accuracy']['mean'], 0)}."
        )
    x, yes, share = _confusion(curves), _yes(run), curves["prevalence"]
    said, real = x["true_positive"] + x["false_positive"], x["true_positive"] + x["false_negative"]
    if not said:
        return f'This model never says "{yes}", which is the answer for {pct(share, 0)} of the rows.'
    return (
        f'When this model says "{yes}", it is right in {pct(x["true_positive"] / said, 0)} of the cases. It finds '
        f'{pct(x["true_positive"] / real, 0)} of the rows with "{yes}", which are '
        f"{pct(share, 2 if share < 0.01 else 0)} of all rows."
    )


def _confusion(curves: dict) -> dict | None:
    """How often the answer was right and wrong, by weight where rows have one."""
    return curves.get("confusion_by_weight") or curves.get("confusion")


def _yes(run: dict) -> str:
    return (run["spec"].get("labels") or run["spec"]["classes"])[1]


def _survival_words(run: dict) -> str:
    curves, summary, at = run["curves"], run["summary"], run["curves"]["at"]

    def happened(line: dict) -> str:
        known = [s for t, s in zip(line["times"], line["share"], strict=False) if t <= at]
        return pct(1 - known[-1], 0) if known else pct(0, 0)

    if run["model"] == "baseline":
        return f"Every row gets the same curve: by {num(at)}, it has happened for {happened(curves['everyone'])}."
    within = run["metric"] == "concordance_within"
    right = pct(summary["concordance_within" if within else "concordance"]["mean"], 0)
    apart = as_names(run["spec"]["within"]) if within else []
    among = f", comparing only rows with the same {listed(apart)}" if apart else ""
    return (
        f"Of two rows, the model names the one where it happens first in {right} of the cases{among}. Guessing gets "
        f"50%. By {num(at)}, it had happened for {happened(curves['groups'][-1])} of the rows it calls most at risk, "
        f"and for {happened(curves['groups'][0])} of those least at risk."
    )


def verdict(run: dict) -> dict:
    """What the run is worth. One that is no better than a simple guess says so first: other numbers can look good."""
    plain, around = in_plain_words(run), range_words(run)
    if beats_simple(run):
        return {"better": True, "lead": plain, "more": around}
    lead = f"By {scores.in_words(run['metric'])}, this model is not better than {simplest(run)}."
    x = _confusion(run.get("curves") or {})
    if x and (said := x["true_positive"] + x["false_positive"]):
        share = pct(said / (said + x["false_negative"] + x["true_negative"]), 0)
        plain = f'It says "{_yes(run)}" for {share} of the rows. {plain}'
    return {"better": False, "lead": lead, "more": f"{plain} {around}".strip()}


def range_words(run: dict) -> str:
    """How well the ranges around predicted numbers held on rows that had no say in them."""
    if not (found := run.get("range")):
        return ""
    if run["task"] == "classification":
        said = f"The likely classes should hold the real one for {pct(found['share'], 0)} of the rows of each class."
        return said + (
            f" On {found['rows']:,} validation rows they held it for {pct(found['inside'], 0)}."
            if "inside" in found
            else ""
        )
    said = f"Each answer comes with a range that should hold {pct(found['share'], 0)} of the real values."
    if "inside" in found:
        said += f" On {found['rows']:,} validation rows it held {pct(found['inside'], 0)}."
    return said


# ---- cautions

ASKED = 3  # inputs of a run that are asked about at once


def _weight(note: str) -> str:
    if any(words in note for words in _STOP):
        return "stop"
    return "know" if _KNOW.search(note) else "care"


def cautions(store: Store, run: dict) -> list[dict]:
    """What to know before using a run, the most serious first. `about` names those that a page shows in its own way:
    an open question about a column that may give the answer away, and a run that is not better than guessing."""
    found, notes = [], list(run.get("notes") or [])
    if run["task"] not in PATTERN_TASKS:
        suspects = training.open_suspects(store, run)
        out, asked = [s for s in suspects if s["out"]], [s for s in suspects if not s["out"]]
        target = run["spec"]["target"]
        if asked:
            names = listed([s["column"] for s in asked])
            text = (
                f"It learned from {names}, which may give {target} away. Its scores may be too good. Say first "
                f"whether you would know {'this' if len(asked) == 1 else 'these'} before {target}."
            )
            found.append({"level": "stop", "about": "leak", "text": text})
        if out:
            names = listed([s["column"] for s in out])
            text = f"It still learned from {names}, which you left out since. Do not trust its scores. Train again."
            found.append({"level": "stop", "about": "leak", "text": text})
        if columns := relies(store, run):
            these = "it" if len(columns) == 1 else "these"
            text = f"It relies most on {listed(columns)}. Do you know {these} before {target}?"
            level = (
                "care"
                if _leans(run) and columns[0] == run["explanation"]["permutation"][0]["feature"]
                else "know"
            )
            found.append({"level": level, "about": "relies", "text": text})
        if run["model"] != "baseline" and (learned := locked.learned_by(store, run)):
            text = locked.learned_words(learned)
            found.append({"level": "know", "about": "learned", "text": text})
        with suppress(PipelineError):  # its split may be gone
            for text in told_copies(training.get_split(store, run["split"])["warnings"]):
                found.append({"level": "care", "about": None, "text": text})
    for text in not_in_data.sentences(run.get("expected")):
        found.append({"level": "know", "about": "expected", "text": f"{text}."})
    for note in notes:
        about = "worse" if _ON_ITS_OWN.match(note) else None
        found.append({"level": _weight(note), "about": about, "text": note})
    order = list(LEVELS)
    return sorted(found, key=lambda c: order.index(c["level"]))


def relies(store: Store, run: dict) -> list[str]:
    """The inputs a run relies on most, up to three, of which nobody has said yet whether they are known before the
    outcome. No measure can tell: likes and comments explain views well, and only come with them."""
    top = [p for p in (run.get("explanation") or {}).get("permutation") or [] if p["importance"] > 0][:ASKED]
    tables = store.manifest()["tables"]
    if run["model"] == "baseline" or run["task"] in ("forecasting", *PATTERN_TASKS):
        return []
    if not top or run["table"] not in tables or not beats_simple(run):
        return []
    done = {s["column"] for s in run.get("suspects") or []}  # these have a question of their own
    done |= {c for c, role in tables[run["table"]]["roles"].items() if role == "ignore"}
    done |= {*data.known_before(store, run["table"], run["spec"]["target"])}
    return [p["feature"] for p in top if p["feature"] not in done]


def _leans(run: dict) -> bool:
    """Whether a run can hardly do without its first input."""
    top = run["explanation"]["permutation"]
    return len(top) > 1 and top[0]["importance"] >= 5 * top[1]["importance"]


def of_notes(notes: list[str]) -> list[dict]:
    """The notes that went along with a chart of a run, in order of weight."""
    order = list(LEVELS)
    return sorted(({"level": _weight(n), "text": n} for n in notes), key=lambda c: order.index(c["level"]))


# ---- the whole result


def summary(store: Store, run_id: str | int, parts: list[str] | None = None) -> dict:
    """The whole result of a run, in the form the report keeps. Cautions always go along.

    `parts`: any of `PARTS`; all of them if left out.
    """
    if parts is not None and (unknown := [p for p in parts if p not in PARTS]):
        raise PipelineError(f"No part named '{unknown[0]}'. Parts: {', '.join(PARTS)}.", "usage")
    wanted = list(PARTS) if parts is None else [p for p in PARTS if p in parts]
    run = training.get_run(store, run_id)
    # Groups and unusual rows only leave the test rows of a split alone. They have no test of their own.
    split = training.get_split(store, run["split"]) if run["task"] not in PATTERN_TASKS else None
    tested = score_of(run, split)
    made: dict[str, Any] = {
        "tested": _how_tested(run, split, tested),
        "scores": _scores(run, tested),
        "runs": _other_runs(store, run) if "runs" in wanted else None,
        "columns": _relied_on(run),
        "weak": weak.part(found) if (found := weak.kept(store, run["id"])) else None,
        "needs": {"text": _needs(run)},
    }
    more = [{"key": p, "title": PARTS[p], **made[p]} for p in wanted if made[p]]
    checksum = sha256_file(store.path / "runs" / run["id"] / "model.json")
    compared = [r["id"] for r in (made["runs"] or {}).get("rows", []) if r["id"] != run["id"]]
    return {
        "title": f"Run {run['id']}, {run['label']}",
        "table": run["table"],
        "run": run["id"],
        "text": _opening(store, run, split, tested),
        "cautions": [{k: c[k] for k in ("level", "text")} for c in cautions(store, run)],
        "scope": run.get("scope") or f"Validation rows of split {run['split'][:8]}",
        "method": f"{run['label']}, model file {checksum[:12]}",
        "more": more,
        "saved": {"split": run["split"], "model_sha256": checksum, "compared": compared},
        "request": {"action": "summary", "params": {"run": run["id"], "parts": wanted}},
    }


def _needs(run: dict) -> str:
    text = f"{', '.join(read_inputs(run['spec']))}."
    if run["task"] == "forecasting" and (plan := forecasting.pf.used_ahead(run["spec"])):
        text += f" For the periods to forecast, rows with {', '.join(plan)} filled in and {run['spec']['target']} blank."
    return text


def score_of(run: dict, split: dict | None) -> dict | None:
    """The final evaluation of a run, once it was done."""
    done = split["evaluations"] if split else []
    return next((e for e in done if e["run"] == run["id"] and "scores" in e), None)


def _opening(store: Store, run: dict, split: dict | None, tested: dict | None) -> str:
    """The verdict. Worse than guessing comes first, then whether it was tested, a question that is still open, and only
    then how good the model looks."""
    said, out = verdict(run), []
    if not said["better"]:
        out.append(said["lead"])
    if split and split["rows"]["test"] and tested is None:
        out.append(f"Not yet scored on the {'' if split['open'] else 'locked '}test rows.")
    if split and not split["rows"]["test"]:
        out.append("No rows were set aside for a final test.")
    out += [c["text"] for c in cautions(store, run) if c["about"] == "leak"]
    return " ".join([*out, *([said["lead"]] if said["better"] else []), said["more"]]).strip()


def _how_tested(run: dict, split: dict | None, tested: dict | None) -> dict:
    if split is None:
        return {"text": f"Learned again from {num(len(run['folds']))} random halves, and compared."}
    settings, rows, opened = split["settings"], split["rows"], len(split["evaluations"])
    if run["task"] == "forecasting":
        text = f"{plural(len(run['folds']), 'window')} of {forecasting.real_time(settings['horizon'], settings['every'])} each, always from the past to later."
    else:
        ways = {"random": "at random", "stratified": "with equal shares of the target"}
        ways |= {"group": f"with each {settings.get('group')} in one part", "time": "from the past to later"}
        text = (
            f"{num(run['rows'])} rows in {plural(len(run['folds']), 'fold')}, "
            f"{ways.get(settings['strategy'], settings['strategy'])}. Each fold was scored by a model that had not seen it."
        )
    if not rows["test"]:
        return {"text": text}
    times = "not scored" if split["open"] else "have not been opened"
    times = times if not opened else f"opened {'once' if opened == 1 else f'{opened} times'}"
    text += f" {num(rows['test'])} test rows were locked away and {times}."
    if tested:
        by = f" by {tested['by']}" if tested.get("by") else ""
        text += f" This run was scored on them on {tested['time'][:10]}{by}."
    if said := locked.open_words(split["open"], tested):
        text += f" {said}"
    return {"text": text, **({"note": tested["warning"]} if tested and tested.get("warning") else {})}


def _scores(run: dict, tested: dict | None) -> dict:
    """Every score that is stored, with the one the run was chosen by first."""
    base, tested = run.get("baseline") or {}, tested or {}
    names = sorted(run["summary"], key=lambda m: m != run["metric"])
    simple, test = tested.get("simple") or {}, tested.get("scores") or {}
    rows = [
        {
            "score": scores.name_of(m),
            "value": run["summary"][m]["mean"],
            "simple": (base.get(m) or {}).get("mean"),
            "test": test.get(m),
            "test_simple": simple.get(m),
        }
        for m in names
    ]
    heads = {"value": "Validation", "simple": "Simple guess"}
    heads |= {"test": "Test rows", "test_simple": "Simple guess, test rows"}
    columns = [{"key": "score", "label": "Score", "num": False}]
    columns += [
        {"key": k, "label": v, "num": True, "each": True}
        for k, v in heads.items()
        if any(r[k] is not None for r in rows)
    ]
    about = scores.NAMES.get(run["metric"], ("", ""))[1]
    better = "higher" if higher_is_better(run["metric"], run["spec"]) else "lower"
    note = f"{scores.name_of(run['metric'])}{': ' + about if about else ''}; {better} is better."
    if run["metric"] == "bias":
        note = f"Bias: {about}."
    if run["task"] not in PATTERN_TASKS:
        note += f" The simple guess is {simplest(run)}."
        if run.get("simple_guess") and not _way(run):
            note += " Scores that count the plain distance are compared with the middle value or the best single number."
    return {"text": _range_words(tested.get("range")), "note": note, "columns": columns, "rows": rows}


def _range_words(found: dict | None) -> str:
    """How sure the test score is. Only there once the final evaluation has worked it out."""
    if not found:
        return ""
    if found.get("words"):  # with the lead over the simple guess
        return found["words"]
    metric = found["metric"]
    text = f"On the test rows, {scores.in_words(metric)} is {scores.said(metric, found['score'])}"
    if found.get("low") is not None and found.get("high") is not None:
        low, high = (scores.said(metric, found[k]) for k in ("low", "high"))
        text += f" (95% range {low} to {high})"
    return " ".join(filter(None, [f"{text}.", found.get("note")]))


def _other_runs(store: Store, run: dict, most: int = 5) -> dict | None:
    if run["task"] in PATTERN_TASKS:
        return None
    metric = run["metric"]
    others = [
        r
        for r in training.list_runs(store)
        if r["split"] == run["split"]
        and r["id"] != run["id"]
        and metric in r["summary"]
        and scores.same_meaning(metric, run, r)
    ]
    if not others:
        return None
    best = sorted(others, key=lambda r: mean_loss(metric, r["summary"], r["spec"]))[:most]
    found = training.compare(store, [run["id"], *(r["id"] for r in best)], metric)
    up = found["higher_is_better"]
    rows = []
    for row in found["runs"]:
        said = "this run"
        if row["run"] != run["id"]:
            said = beside_words(row, up)
        rows.append(
            {
                "id": row["run"],
                "run": f"Run {row['run']}, {row['label']}",
                "value": row["score"]["mean"],
                "said": said,
            }
        )
    left = len(others) - len(best)
    return {
        "note": f"The {len(best)} best of {len(others)} other runs." if left else "",
        "columns": [
            {"key": "run", "label": "Run", "num": False},
            {"key": "value", "label": scores.name_of(metric), "num": True},
            {"key": "said", "label": "Beside this run", "num": False},
        ],
        "rows": rows,
    }


def _relied_on(run: dict) -> dict | None:
    """The five columns that count most, and how much."""
    if run["task"] == "clustering":
        far = [
            {"column": c["column"], "value": max(abs(g["difference"]) for g in c["groups"])}
            for c in run["result"]["columns"]
        ]
        rows, said = sorted(far, key=lambda r: -r["value"])[:5], "Largest distance of a group from all rows"
        note = "In standard deviations."
    elif run["task"] == "anomaly":
        rows = [{"column": c["column"], "value": c["contribution"]} for c in run["result"]["columns"][:5]]
        said, note = "Average fall in score", "How much the score falls when the column gets its usual value."
    else:
        top = run["explanation"]["permutation"][:5]
        rows = [{"column": p["feature"], "value": p["importance"]} for p in top]
        worse = scores.in_words(run["explanation"].get("metric") or run["metric"])
        said, note = (
            "Importance",
            f"How much worse {worse} gets on validation rows when a column is shuffled.",
        )
    if not rows:
        return None
    return {
        "note": note,
        "columns": [
            {"key": "column", "label": "Column", "num": False},
            {"key": "value", "label": said, "num": True},
        ],
        "rows": rows,
        "draw": {"label": "column", "value": "value", "note": note},
    }
