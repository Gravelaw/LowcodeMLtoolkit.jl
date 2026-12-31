"""Working out a kept result again after its table has changed, and showing the new one beside the old.

Nothing changes by itself. `prepare` answers the stored question once more and lays the new result beside the old one,
`take` puts it in its place, and `keep_old` throws it away. Comments, captions and the place in the report stay.

A picture is drawn by the browser. A result that was worked out elsewhere carries the answer along (`drawing`) until
the report page has drawn it.
"""

from __future__ import annotations

import contextlib
from typing import Any

from . import data, figures, further, holds, report, training, units
from . import portable as core
from .portable import PipelineError
from .portable_network import installed
from .project import Store, now
from .training import Progress, silent
from .words import listed, num, plural

KEPT_FROM_BEFORE = ("comment", "comment_at", "caption", "title")
# Questions about runs that Python can answer again.
_OF_RUNS = {"summary", "importance", "compare_runs", "compare", "find_groups", "try_row"}
_SAME_AS = {
    "relate_numbers": "relate_columns",
    "relate_categories": "relate_columns",
    "compare": "compare_runs",
}
_BY_ITS_PAGE = "This picture is made by its own page. Open it there and add it again."
SHOWN = 5  # changed numbers that stand beside the result; the others are folded


# ---- whether it can be done


def why_not(store: Store, finding: dict) -> str | None:
    """Why a result has no update, or None."""
    asked = finding.get("request")
    if not asked and finding.get("chart"):
        return "It was added from a dashboard. Add it again from there and remove this one."
    if not asked:
        return "It was kept before the program noted what was asked. Make it again and remove this one."
    action, params = asked["action"], asked["params"]
    gone = [t for t in finding.get("made") or {} if t not in store.manifest()["tables"]]
    if gone:
        return f"The table {listed(gone)} is no longer in the project."
    if not finding.get("run") and action not in _OF_RUNS:
        return None if repeatable(action) else _BY_ITS_PAGE
    if action not in _OF_RUNS:
        return (
            f"This picture belongs to run {finding['run']}, and a run never changes. Train the model again and add "
            "the picture of the new run."
        )
    for run in _runs(store, action, params):
        if reason := _why_not_again(store, run):
            return reason
    return None


def repeatable(action: str) -> bool:
    from .actions import BACKGROUND, IMMEDIATE

    return action in report.REPORTED or action in _SAME_AS or action in _READS & {*BACKGROUND, *IMMEDIATE}


# Actions whose answer the report page can draw again, beside those that Python writes.
_READS = {"chart", "describe_groups", "compare_visits"}


def _runs(store: Store, action: str, params: dict) -> list[dict]:
    names = params.get("runs") or params.get("run_ids") or [params.get("run") or params.get("model")]
    return [training.get_run(store, r) for r in names if r is not None]


def _why_not_again(store: Store, run: dict) -> str | None:
    if "spec" not in run or run["task"] in core.PATTERN_TASKS:
        return f"Run {run['id']} looked for a pattern. Look again on the Model page, then add the new run."
    try:
        split = training.get_split(store)
    except PipelineError:
        split = None
    table = run["table"]
    if split is None or split["table"] != table or data.fingerprint(store, table) != _print_of(split):
        return (
            f"{table} has other rows than when its test rows were set aside. Set test rows aside again on the "
            "Data page, then the model can be trained on the present rows."
        )
    if run["model"] == "custom_network" and installed() and not _again_there(store, run, split):
        return "This network needs PyTorch. The old result stays."
    return None


def _print_of(split: dict) -> str:
    from .project import digest

    return digest([split["snapshot"], split["types"], split["steps"]])


# ---- working it out again


def prepare(store: Store, key: str, progress: Progress = silent) -> dict:
    """Answer the question of a kept result again and lay the new one beside it. The report stays as it is."""
    old = _find(store, key)
    if reason := why_not(store, old):
        raise PipelineError(f"{old.get('title') or 'This result'} stays as it is. {reason}", "no_update")
    new = _again(store, old, progress)
    if facts := holds.facts(store, new):
        new["facts"] = facts
    new = units.mark(store, new)
    new |= {"created": now(), "made": report.made_from(store, new)}
    if report.before_the_lock(store, old):
        new["locked_since"] = True

    def lay(finding: dict) -> None:
        finding["next"] = new

    report.change_one(store, key, lay)
    return {"id": key, **beside({**old, "next": new})}


def _find(store: Store, key: str) -> dict:
    for finding in report.findings(store):
        if finding["id"] == key:
            return finding
    raise PipelineError("This result is no longer in the report.", "not_found")


def _again(store: Store, old: dict, progress: Progress) -> dict:
    action, params = old["request"]["action"], dict(old["request"]["params"])
    tool = _SAME_AS.get(action, action)
    if tool in _OF_RUNS:
        renewed = {run["id"]: training_again(store, run, progress) for run in _runs(store, action, params)}
        for name in ("run", "model"):
            if name in params:
                params[name] = next(iter(renewed.values()))
        for name in ("runs", "run_ids"):
            if name in params:
                params["runs"] = list(renewed.values())
                params.pop("run_ids", None)
        if tool == "try_row":
            params = {k: v for k, v in params.items() if k in ("run", "values", "id", "row", "outcome")}
        return report.finding_of(store, tool, params)
    return ask(store, old, progress)


def answer(store: Store, old: dict) -> dict:
    """The result for a stored question, about a table or about runs that are there."""
    asked = old["request"]
    tool = _SAME_AS.get(asked["action"], asked["action"])
    return report.finding_of(store, tool, asked["params"]) if tool in _OF_RUNS else ask(store, old)


def ask(store: Store, old: dict, progress: Progress = silent) -> dict:
    """The result for the question that is stored in `old`, on the table as it is now. Its columns, pictures and title
    are the pattern."""
    from .actions import run_action

    action, params = old["request"]["action"], old["request"]["params"]
    tool = _SAME_AS.get(action, action)
    if not repeatable(action):
        raise PipelineError(f"The program cannot ask this again by itself: {action}.", "no_update")
    params = {k: v for k, v in params.items() if v is not None}
    if compared := (old.get("answer") or {}).get("references"):
        # "The most common" label can be another one by now, and then no line could be compared with the old ones.
        params["references"] = {**compared, **(params.get("references") or {})}
    if action == "relate_columns":  # which test it takes follows from the types of the two columns
        answer = report.relate(store, **params)
    else:
        answer = run_action(store, action, params, progress=progress)
    known = tool in report.REPORTED
    new = report.finding_from(tool, params, answer) if known else _of_answer(answer, params)
    if "columns" not in new:
        new |= _numbers_as_before(old, answer)
    new["request"] = old["request"]
    for name in ("chart", "query", "kind", "table"):
        if name in old:
            new.setdefault(name, old[name])
    new["title"] = old.get("title")
    pictures = old.get("image") and not ("draw" in new and "draw" in old)  # those are bars of its rows
    if pictures or old.get("more") or ("rows" in old and "rows" not in new):
        new["drawing"] = answer  # the page makes the pictures, and the tables that only it can write
    return new


def _of_answer(answer: dict, params: dict) -> dict:
    """The words of an answer that only the browser has tables and pictures for."""
    found = answer.get("result") if isinstance(answer.get("result"), dict) else answer
    scope = found.get("scope")
    return {
        "table": params.get("table"),
        "text": found.get("sentence") or "",
        "scope": scope["note"] if isinstance(scope, dict) else None,
        "notes": [n for n in [found.get("doubt")] if n],
    }


def _numbers_as_before(old: dict, answer: dict) -> dict:
    """The table of the old result with the numbers of the new answer, where its lines can be found there."""
    if not old.get("columns"):
        return {}
    found = answer.get("result") if isinstance(answer.get("result"), dict) else answer
    lines = next((found[k] for k in ("rows", "groups", "terms", "segments") if _lines(found.get(k))), None)
    if lines is None:
        return {}
    flat = []
    for line in lines:
        low, high = line.get("interval") or (None, None)
        flat.append({**({"low": low, "high": high} if "interval" in line else {}), **line})
    keys = [c["key"] for c in old["columns"]]
    if not all(k in flat[0] for k in keys):
        return {}
    rows = [{k: line.get(k) for k in keys} for line in flat]
    if any(isinstance(v, list | dict) for v in rows[0].values()):
        return {}
    out: dict[str, Any] = {"columns": old["columns"], "rows": rows[: report.KEPT]}
    return out | ({"rows_total": len(rows)} if len(rows) > report.KEPT else {})


def _lines(value: Any) -> bool:
    return isinstance(value, list) and bool(value) and isinstance(value[0], dict)


# ---- a run on the present rows


def _how(run: dict) -> dict:
    """What a run was trained with beside its own settings."""
    rule = run.get("threshold_rule")
    # "weights" is what the training finds by itself when nobody says a limit. A limit in numbers has no rule.
    limit = None if rule == "weights" else rule or run["spec"].get("threshold")
    return {
        **{"metric": run["metric"], "threshold": limit, "threads": None},
        **{
            "handle": run["spec"].get("handle"),
            "at": _time_of(run),
            "within": run["spec"].get("within"),
            "top": run["spec"].get("top"),
        },
    }


def _time_of(run: dict) -> float | None:
    """The time that the chances of a survival model are about, unless the program found it. Older runs do not say who
    chose it, so it stays."""
    if not core.is_survival(run["spec"]):
        return None
    return run["at"] if "at" in run else run["spec"]["times"][0]


def _again_there(store: Store, run: dict, split: dict) -> str | None:
    """A run with the same settings on the present split, if there is one."""
    from . import beside as others

    if run["split"] == split["id"]:
        return run["id"]
    if run["task"] == "forecasting":
        return next(
            (r["id"] for r in reversed(training.list_runs(store)) if _same_forecast(r, run, split)), None
        )
    spec, how = run["spec"], _how(run)
    how |= {
        k: spec.get(k) for k in ("prep", "features", "log_target", "seed", "calibrate", "smote", "directions")
    }
    how |= {"learn_weight": spec.get("learn_weight", True), "seeds": spec.get("seeds", 1)}
    how |= {"target_scale": spec.get("target_scale"), "range": others.range_of(run)}
    how["settings_from"] = further.chosen_in(run)
    for one in reversed(training.list_runs(store)):
        with contextlib.suppress(KeyError):
            if one["task"] == run["task"] and others._same(one, split, run["model"], spec["params"], how):
                return one["id"]
    return None


def _same_forecast(one: dict, run: dict, split: dict) -> bool:
    """Whether `one` is this forecast on the other `split`. Its settings and its score say it all."""
    if one["task"] != "forecasting" or one["split"] != split["id"] or len(one["trials"]) > 1:
        return False
    alike = all(one["spec"][k] == run["spec"][k] for k in ("model", "params", "log_target", "seed"))
    return alike and one["metric"] == run["metric"] and further.chosen_in(one) == further.chosen_in(run)


def training_again(store: Store, run: dict, progress: Progress = silent, split: dict | None = None) -> str:
    """The id of a run with the settings of this one on the test and training rows of today, or of another `split`. It
    is trained if there is none yet. The old run stays."""
    from . import beside as others

    if run["task"] in core.PATTERN_TASKS:
        return _patterns_again(store, run, progress)
    split = split or training.get_split(store)
    if known := _again_there(store, run, split):
        return known
    if run["model"] == "custom_network" and installed():
        raise PipelineError("This network needs PyTorch. The old result stays.", "no_update")
    if run["task"] == "forecasting":
        return _forecast_again(store, run, split, progress)
    before = {r["id"] for r in training.list_runs(store)}
    if run["task"] == "forecasting":  # it has its own models, and no inputs or preparation
        spec = run["spec"]
        own = {k: spec[k] for k in ("params", "log_target", "seed")}
        made = {
            "run": training.train(
                store, run["model"], **own, metric=run["metric"], split_id=split["id"], progress=progress
            )["id"]
        }
        store.audit("run trained again", run=made["run"], like=run["id"])
        return made["run"]
    [made] = others.train(store, run["model"], [run["id"]], split, {}, _how(run), progress)
    if made["run"] not in before:
        store.audit("run trained again", run=made["run"], like=run["id"])
    return made["run"]


def _forecast_again(store: Store, run: dict, split: dict, progress: Progress) -> str:
    spec = run["spec"]
    how = {"metric": run["metric"], "log_target": spec["log_target"], "seed": spec["seed"]}
    how["settings_from"] = further.chosen_in(run)
    made = training.train(
        store, run["model"], params=spec["params"], split_id=split["id"], progress=progress, **how
    )
    store.audit("run trained again", run=made["id"], like=run["id"])
    return made["id"]


def _patterns_again(store: Store, run: dict, progress: Progress) -> str:
    """Groups, or unusual rows, looked for in the rows of today. A number of groups that was found is found again."""
    from . import patterns

    spec, table = run["spec"], run["table"]
    how = {k: spec[k] for k in ("features", "prep", "seed")} | {"method": run["model"], "progress": progress}
    how["meanings"] = "off"  # what it followed is in its preparation
    if run["task"] == "clustering":
        found = run.get("chosen_by")
        number = None if found else spec["params"]["groups"]
        made = patterns.find_groups(store, table, number, metric=found, **how)
    else:
        case = run.get("known") or {}
        known = {k: case[k] for k in ("column", "value")} if case else None
        size = {"handle": run["handle"]} if run.get("handle") else {"share": spec["share"]}
        more = {"known": known, "rest_checked": bool(case.get("rest_checked"))}
        made = patterns.find_unusual(store, table, params=spec["params"], **size, **more, **how)
    store.audit("run trained again", run=made["id"], like=run["id"])
    return made["id"]


# ---- the new one beside the old


def beside(finding: dict, least: int | None = None) -> dict:
    """The new result with what differs from the old one, in words. With `least`, without single rows and groups
    smaller than that."""
    if least is not None:
        hide = {"rows": "hide", "groups": "hide"}
        new = holds.without(finding["next"], hide, least)
        finding = {**holds.without(finding, hide, least), "next": new}
    new = finding["next"]
    old_numbers, new_numbers = figures.of_result(finding), figures.of_result(new)
    changes = figures.differences(old_numbers, new_numbers)
    if "drawing" in new:  # some of its tables are still missing, so what is not there says nothing
        changes = [c for c in changes if c["now"] is not None]
    lines = [figures.in_words(c) for c in changes]
    text = new.get("text") if (new.get("text") or "") != (finding.get("text") or "") else None
    if not lines:
        said = "No number has changed." if not text else "The numbers in the table are the same."
        lines = [said] if new_numbers or not text else []
    notes = []
    if new.get("locked_since"):
        notes.append("Rows that were set aside as test rows since are left out now.")
    was, is_ = (finding.get("answer") or {}).get("n") or {}, (new.get("answer") or {}).get("n") or {}
    if was.get("used") and is_.get("used") and was["used"] != is_["used"]:
        notes.append(f"It rests on {num(is_['used'])} rows, before on {num(was['used'])}.")
    return {
        "title": finding.get("title") or "Result",
        "date": new["created"],
        "shown": lines[:SHOWN],
        "folded": lines[SHOWN:],
        "text": text,
        "was": finding.get("text") if text else None,
        "notes": notes,
        "changed": len(changes),
        "to_draw": "drawing" in new,
        "by": new.get("by"),
    }


def take(store: Store, key: str) -> dict:
    """Put the new result in the place of the old one."""
    done: dict = {}

    def swap(finding: dict) -> None:
        if not finding.get("next"):
            raise PipelineError("There is no update for this result. Make one first.", "stale")
        new, found = in_place(finding)
        finding.clear()
        finding.update(new)
        done.update(found)

    report.change_one(store, key, swap)
    store.audit("result of the report updated", result=done["title"], numbers=done["changed"])
    return {"id": key, **done}


def in_place(finding: dict) -> tuple[dict, dict]:
    """The new result as it stands in the place of the old one, with what stays of that, and the differences."""
    found = beside(finding)
    new = {**finding["next"], "id": finding["id"], "updated": report._moment()}
    new.pop("locked_since", None)
    new |= {
        k: finding[k] for k in KEPT_FROM_BEFORE if k in finding and k not in finding["next"].get("own", ())
    }
    new.pop("own", None)
    new["former"] = {"date": finding.get("created"), "lines": _former(finding)}
    for part, old in zip(new.get("more") or [], finding.get("more") or [], strict=False):
        if old.get("caption") and old.get("title") == part.get("title"):
            part["caption"] = old["caption"]
    return {k: v for k, v in new.items() if v is not None}, found


def _former(finding: dict) -> list[str]:
    """The numbers that will be replaced, for a file that shows them."""
    changes = figures.differences(figures.of_result(finding), figures.of_result(finding["next"]))
    return [f"{c['name']}: {c['was']}" for c in changes if c["was"] is not None][:20]


def keep_old(store: Store, key: str) -> dict:
    def drop(finding: dict) -> None:
        finding.pop("next", None)

    return report.change_one(store, key, drop)


def settle(store: Store, new: bool, places: list[int] | None = None) -> list[dict]:
    """Take the prepared results, or throw them away, for all that have one or for those at these places."""
    kept = report.findings(store)
    waiting = {i: f for i, f in enumerate(kept, 1) if f.get("next")}
    if missing := [p for p in places or [] if p not in waiting]:
        raise PipelineError(f"There is no update for result {missing[0]}. Make one first.", "stale")
    if not waiting:
        raise PipelineError("There is no update to choose about. Make one first.", "stale")
    out = []
    for place in places or list(waiting):
        key = waiting[place]["id"]
        done = (
            take(store, key)
            if new
            else {"id": key, "title": waiting[place].get("title"), **keep_old(store, key)}
        )
        out.append({"place": place, **done})
    return out


def drawn(store: Store, key: str, made: dict, of_next: bool) -> dict:
    """The tables and pictures that the page made from the answer of an update."""
    keep = {
        k: made[k] for k in ("columns", "rows", "rows_total", "image", "note", "kind", "more") if k in made
    }

    def put(finding: dict) -> None:
        target = finding.get("next") if of_next else finding
        if not target or "drawing" not in target:
            raise PipelineError("This update is no longer there.", "stale")
        target.pop("drawing")
        target.update(report.only_shown(keep))
        if facts := holds.facts(store, target):
            target["facts"] = facts
        target.update(units.mark(store, target))

    return report.change_one(store, key, put)


def changed_results(store: Store) -> list[dict]:
    """The results of the report whose tables have changed, each with why it has no update, if so."""
    out = []
    for place, finding in enumerate(report.findings(store), 1):
        if line := report.changed(store, finding):
            out.append(
                {"id": finding["id"], "place": place, "title": finding.get("title"), "changed": line}
                | {"why_not": why_not(store, finding), "prepared": "next" in finding}
            )
    return out


def prepare_all(
    store: Store, places: list[int] | None = None, keys: list[str] | None = None, progress: Progress = silent
) -> dict:
    """An update for every result whose table has changed, or for those at these places or with these ids. One that has
    none stays and says why."""
    kept = report.findings(store)
    if keys is not None:
        places = [i for i, f in enumerate(kept, 1) if f["id"] in keys]
        if len(places) < len(set(keys)):
            raise PipelineError("This result is no longer in the report.", "not_found")
    wrong = [p for p in places or [] if not 1 <= p <= len(kept)]
    if wrong:
        raise PipelineError(
            f"The report has {plural(len(kept), 'result')}, so there is no number {wrong[0]}.", "usage"
        )
    wanted = [kept[p - 1]["id"] for p in places] if places else [c["id"] for c in changed_results(store)]
    updated, stayed = [], []
    for i, key in enumerate(wanted):
        place = next(n for n, f in enumerate(kept, 1) if f["id"] == key)
        progress(f"Result {i + 1} of {len(wanted)}", i / len(wanted))
        try:
            updated.append({"place": place, **prepare(store, key, progress)})
        except PipelineError as error:
            stayed.append(
                {"place": place, "id": key, "title": kept[place - 1].get("title"), "why": str(error)}
            )
    return {"updated": updated, "stayed": stayed}
