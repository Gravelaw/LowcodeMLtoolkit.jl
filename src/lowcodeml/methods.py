"""How the results of a report were made, in sentences, from what the project has recorded.

Every sentence is one fixed form filled from one record, and says which record (`from`). Without the record there is no
sentence. What nobody records, such as how the rows were collected, is a gap that a person fills in. The points a paper
should name about a statistical test follow the SAMPL guidelines (Lang and Altman, 2015).
"""

from __future__ import annotations

import contextlib
from datetime import datetime

from . import __version__, data, further, overview, report, scores, summary, training
from . import portable as core
from .portable import PipelineError
from .project import Store, file_lock
from .testlog import test_log
from .words import listed, num, plural

PARTS = {
    "source": "Where the data came from",
    "changes": "What was changed",
    "blanks": "Blanks",
    "aside": "Rows set aside",
    "tests": "Statistical tests",
    "model": "Model",
    "program": "Program",
}
LENGTHS = ("short", "paper")
# What no record of the program holds. A person answers it, or it stands there as a gap.
GAPS = {
    "collected": "How the rows were collected",
    "one_row": "Who or what one row stands for",
    "how_many": "How the number of rows was chosen",
    "planned": "Which question was asked first, and whether it was planned before looking at the data",
    "level": "The level below which a p-value counts as clear",
    "matters": "The smallest difference that would matter in practice",
    "stopped": "How the network was stopped, which is not recorded",
    "purpose": "What the model is for, and who acts on its answers",
}
_FILLS = {
    "median": "their middle value",
    "mean": "their average",
    "common": "their most common value",
    "zero": "zero",
    "estimate": "a value estimated from the other columns",
    "keep": "a sign of their own",
    "auto": "a value that the program chose for each column",
}
_WAYS = {
    "random": "at random",
    "stratified": "at random with equal shares of the target",
    "group": "with every row of one {group} on the same side",
    "time": "as the latest rows",
}


def settings_of(words: dict) -> dict:
    """What was chosen about this part of a report: its length and the parts that are left out."""
    return {"length": "short", "leave_out": [], "answers": {}, **(words.get("methods") or {})}


def choose(
    store: Store,
    length: str | None = None,
    leave_out: list[str] | None = None,
    answers: dict[str, str] | None = None,
) -> dict:
    """Set the length, `short` or `paper`, the parts that the file leaves out, and `answers` to gaps, by their key in
    `GAPS`. Cautions and the number of tests always stay. An empty answer opens the gap again."""
    if length is not None and length not in LENGTHS:
        raise PipelineError(f"length must be one of: {', '.join(LENGTHS)}.", "usage")
    if wrong := [p for p in leave_out or [] if p not in PARTS]:
        raise PipelineError(f"No part named '{wrong[0]}'. Parts: {', '.join(PARTS)}.", "usage")
    if wrong := [g for g in answers or {} if g not in GAPS]:
        raise PipelineError(f"No gap named '{wrong[0]}'. Gaps: {', '.join(GAPS)}.", "usage")
    with file_lock(store.path / ".findings.lock"):
        said = report.words(store)
        chosen = settings_of(said)
        chosen |= {"length": length} if length else {}
        chosen |= {"leave_out": [p for p in PARTS if p in leave_out]} if leave_out is not None else {}
        told = {**chosen.get("answers", {}), **{k: " ".join(v.split()) for k, v in (answers or {}).items()}}
        chosen["answers"] = {k: v for k, v in told.items() if v}
        report.write_words(store, {**said, "methods": chosen})
    return chosen


def methods(
    store: Store,
    findings: list[dict] | None = None,
    length: str | None = None,
    leave_out: list[str] | None = None,
    *,
    steps: str = "keep",
) -> dict:
    """`{"parts": [{"key", "title", "lines": [{"text", "from"}], "gaps": [{"key", "ask"}]}], "cautions": […]}` for the results of the
    report, or for `findings`. With `steps="hide"`, without the values that were typed in steps."""
    chosen = settings_of(report.words(store))
    length, left = length or chosen["length"], chosen["leave_out"] if leave_out is None else leave_out
    if length not in LENGTHS:
        raise PipelineError(f"length must be one of: {', '.join(LENGTHS)}.", "usage")
    findings = report.findings(store) if findings is None else findings
    answers = chosen.get("answers") or {}
    paper = length == "paper"
    runs = _runs(store, findings)
    tables = _tables(store, findings)
    made = {
        "source": _source(store, findings, tables, paper),
        "changes": _changes(store, findings, tables, steps),
        "blanks": _blanks(findings, tables, runs, store),
        "aside": _aside(store, runs, tables, findings),
        "tests": _tests(store, findings, paper),
        "model": _model(runs, store, paper),
        "program": _program(store, runs, paper),
    }
    parts = []
    for key, (lines, gaps) in made.items():
        if key == "tests" and key in left:  # how many there were always stays
            lines, gaps = lines[:1], []
        elif key in left:
            continue
        told = [_line(f"{GAPS[g]}: {answers[g]}", "written by hand") for g in gaps if answers.get(g)]
        still = [g for g in gaps if not answers.get(g)]
        lines, gaps = lines + told, [{"key": g, "ask": GAPS[g]} for g in (still if paper else still[:1])]
        if lines or gaps:
            parts.append({"key": key, "title": PARTS[key], "lines": lines, "gaps": gaps})
    return {"length": length, "parts": parts, "cautions": _cautions(store, runs, findings), "left_out": left}


def in_words(found: dict) -> str:
    """The same as plain text."""
    out = []
    for part in found["parts"]:
        out += [part["title"], *(f"  {line['text']}" for line in part["lines"])]
        out += [f"  {gap['ask']}: please add." for gap in part["gaps"]] + [""]
    if found["cautions"]:
        out += ["Cautions", *(f"  {c}" for c in found["cautions"]), ""]
    return "\n".join(out).rstrip()


def _line(text: str, record: str) -> dict:
    return {"text": text, "from": record}


# ---- the data


def _runs(store: Store, findings: list[dict]) -> list[dict]:
    names = []
    for finding in findings:
        asked = (finding.get("request") or {}).get("params") or {}
        names += [finding.get("run"), *(asked.get("runs") or asked.get("run_ids") or [])]
    out = []
    for name in dict.fromkeys(str(n) for n in names if n):
        with contextlib.suppress(PipelineError):
            out.append(training.get_run(store, name))
    return out


def _tables(store: Store, findings: list[dict]) -> dict[str, dict]:
    """The tables behind the results, each as its newest result found it."""
    out: dict[str, dict] = {}
    for finding in sorted(findings, key=lambda f: f.get("created") or ""):
        for name, was in (finding.get("made") or {}).items():
            out[name] = {**was, "created": finding.get("created")}
    return out


def _day(moment: str) -> str:
    when = datetime.fromisoformat(moment).astimezone()
    return f"{when.day} {when:%B %Y}"


def _source(
    store: Store, findings: list[dict], tables: dict[str, dict], paper: bool
) -> tuple[list[dict], list[str]]:
    lines, known = [], store.manifest()["tables"]
    read_on = {
        (e.get("sha256") or "")[:16]: e
        for e in store.audit_log()
        if e["event"] in ("table imported", "table made with SQL", "table copied")
    }
    for name, was in tables.items():
        if not was.get("file"):
            continue
        entry = read_on.get(was["sha256"])
        when = f" on {_day(entry['time'])}" if entry else ""
        rows = f"{num(was['read'])} rows" if was.get("read") is not None else "its rows"
        meta = data.table_meta(store, name) if name in known else None
        same = meta and meta["source"]["sha256"].startswith(was["sha256"])
        inputs = list(meta["source"].get("inputs") or []) if same else []
        if inputs:
            text = f"The table {name} was made from {listed(inputs, 10)}{when} and had {rows}."
        else:
            text = f"The table {name} was read from the file {was['file']}{when}, with {rows}."
        if was.get("left_out"):
            text += f" {plural(was['left_out'], 'line')} of the file could not be read and {'was' if was['left_out'] == 1 else 'were'} left out."
        if paper:
            text += f" Its SHA-256 starts with {was['sha256']}."
        lines.append(_line(text, f"import of {name}"))
    return lines, ["collected", "one_row", "how_many"] if tables else []


def _changes(
    store: Store, findings: list[dict], tables: dict[str, dict], steps: str
) -> tuple[list[dict], list[str]]:
    lines = []
    for name, was in tables.items():
        did = was.get("steps") or []
        if did:
            text = f"{plural(len(did), 'step')} changed {name}"
            text += "." if steps == "hide" or did == [plural(len(did), "step")] else f": {'; '.join(did)}."
            if was.get("rows") is not None and was.get("read") is not None:
                same = was["rows"] == was["read"]
                text += (
                    " No row was removed or added."
                    if same
                    else f" {num(was['read'])} rows became {num(was['rows'])}."
                )
        elif was.get("file"):
            text = f"{name} was used as it was read, without cleaning steps."
        else:
            continue
        lines.append(_line(text, f"steps of {name}"))
    total, by = _steps_by_assistants(store)
    if by:
        lines.append(
            _line(
                f"{num(by)} of {plural(total, 'recorded step')} of the project {'was' if by == 1 else 'were'} made by an assistant.",
                "log of the project",
            )
        )
    return lines, []


def _steps_by_assistants(store: Store) -> tuple[int, int]:
    """Changes in the log, and how many of them an assistant made. Only looking is not a step."""
    events = [
        e
        for e in store.audit_log()
        if e["event"] not in ("project created", "assistant call", "assistant asked")
    ]
    return len(events), sum(e.get("by") == "an assistant" for e in events)


def _blanks(
    findings: list[dict], tables: dict[str, dict], runs: list[dict], store: Store
) -> tuple[list[dict], list[str]]:
    lines = []
    for name, was in tables.items():
        for column, count in (was.get("made_blank") or {}).items():
            verb = "was" if count == 1 else "were"
            lines.append(
                _line(
                    f"In {name}, {plural(count, 'value')} of {column} did not fit the type of the column and {verb} "
                    "made blank at the import.",
                    f"import of {name}",
                )
            )
    out = [
        (i, f["answer"]["n"])
        for i, f in enumerate(findings, 1)
        if ((f.get("answer") or {}).get("n") or {}).get("excluded")
    ]
    if out:
        said = listed([f"{num(n['excluded'])} for result {i} ({num(n['used'])} used)" for i, n in out], 20)
        lines.append(_line(f"Rows with a blank in a column of the question were left out: {said}.", "tests"))
    elif any((f.get("answer") or {}).get("n") for f in findings):
        lines.append(_line("No row was left out of a test because of a blank.", "tests"))
    same: dict[str, list[str]] = {}
    for run in runs:
        if run["task"] == "forecasting":  # it has no inputs, so nothing is filled
            continue
        prep = {**core.DEFAULT_PREP, **(run.get("spec", {}).get("prep") or {})} if "spec" in run else None
        if not prep:
            continue
        numbers = _FILLS.get(prep["numeric_missing"], str(prep["numeric_missing"]))
        labels = (
            "counted as a label of their own"
            if prep["label_missing"] == "own"
            else "became the most common label"
        )
        flag = " A column marks where a number was blank." if prep.get("missing_flag") else ""
        text = f"blanks in numbers became {numbers}, and blank labels {labels}, both learned from training rows only.{flag}"
        same.setdefault(text, []).append(run["id"])
    for text, ids in same.items():
        which = f"{'run' if len(ids) == 1 else 'runs'} {listed(ids, 10)}"
        lines.append(_line(f"For {which}, {text}", which))
    return lines, []


def _aside(
    store: Store, runs: list[dict], tables: dict[str, dict], findings: list[dict]
) -> tuple[list[dict], list[str]]:
    lines = []
    known = store.manifest()["tables"]
    keys = [r["split"] for r in runs if r.get("split") and r["task"] not in core.PATTERN_TASKS]
    keys += [lock for t in tables if t in known and (lock := data.lock_of(store, t))]
    for key in dict.fromkeys(keys):
        with contextlib.suppress(PipelineError, OSError):
            split = training.get_split(store, key)
            rows, how = split["rows"], split["settings"]
            if not rows["test"]:
                lines.append(
                    _line(f"No rows of {split['table']} were set aside for a final test.", f"split {key[:8]}")
                )
                continue
            ahead = how["strategy"] == "horizon"
            way = (
                ""
                if ahead
                else " " + _WAYS.get(how["strategy"], how["strategy"]).format(group=how.get("group"))
            )
            seed = (
                f" (seed {how['seed']})"
                if "seed" in how and how["strategy"] not in ("time", "horizon")
                else ""
            )
            opened = len(split["evaluations"])
            times = (
                "have not been opened"
                if not opened
                else "were opened once"
                if opened == 1
                else f"were opened {opened} times"
            )
            table, kept_away = split["table"], "Charts and tests did not use them."
            if table not in known or data.lock_of(store, table) != key:
                kept_away = "The table has other rows now, and later charts and tests use all of them."
            elif any(report.before_the_lock(store, f) for f in findings if f.get("table") == table):
                kept_away = "Charts and tests with other test rows, or none, may have used some of these."
            what = f"{num(rows['test'])} of {num(rows['dev'] + rows['test'])} rows of {table}"
            if ahead:
                what = f"The last {plural(how['horizon'], 'period')} of {table}, {what},"
            lines.append(
                _line(
                    f"{what} were locked away{way}{seed} on {_day(split['created'])}. {kept_away} They {times}."
                    + (f" They are no longer closed: {split['open']['why']}." if split["open"] else ""),
                    f"split {key[:8]}",
                )
            )
    return lines, []


# ---- tests


def _different(tests: list[dict], key: str) -> list[str]:
    return list(dict.fromkeys(t.get(key) or "" for t in tests))


def _tests(store: Store, findings: list[dict], paper: bool) -> tuple[list[dict], list[str]]:
    log = [t for t in test_log(store) if t["repeat_of"] is None]
    if not log:
        return [_line("No statistical test was run in this project.", "test log")], []
    count = len(log)
    first = (
        f"{plural(count, 'statistical test')} {'was' if count == 1 else 'were'} run in this project, including any not "
        "shown here."
    )
    lines = [_line(first, "test log")]
    adjusted = [t for t in log if t.get("p_adjusted") is not None]
    if len(adjusted) > 1:
        ways = [
            f"the {way}" if way[0].islower() else f"the method of {way}"
            for way in _different(adjusted, "adjusted_by")
        ]
        named = _different(adjusted, "family")
        each = " The tests of each named question are adjusted by themselves." if any(named) else ""
        lines.append(
            _line(
                f"The adjusted p-values allow for how many were run, by {' or '.join(ways)}.{each} A p-value in a "
                "result is not adjusted unless it says so.",
                "test log",
            )
        )
    kinds: dict[str, list[str]] = {}
    for t in log:
        kinds.setdefault(t["method"], []).append(str(t["number"]))
    lines.append(
        _line(
            "Methods: " + "; ".join(f"{way} (test {listed(at, 6)})" for way, at in kinds.items()) + ".",
            "test log",
        )
    )
    looked = [t for t in log if _from_looking(store, t)]
    if looked:
        where = listed([str(t["number"]) for t in looked], 6)
        lines.append(
            _line(
                f"Exploratory: the question of test {where} came from looking at the same rows, so its p-value does not "
                "confirm anything.",
                "overview",
            )
        )
    if paper:
        estimates = {
            f["answer"]["estimand"]: i
            for i, f in enumerate(findings, 1)
            if (f.get("answer") or {}).get("estimand")
        }
        lines += [
            _line(f"Result {i} estimates: {_low(what)}.", f"result {i}") for what, i in estimates.items()
        ]
        checked = [
            f"{i}: {' '.join(f['notes'])}"
            for i, f in enumerate(findings, 1)
            if f.get("notes") and (f.get("answer") or {}).get("n")
        ]
        lines += [_line(f"Checked assumptions of result {c}", "tests") for c in checked]
        lines.append(_line(_sides(list(kinds)), "test log"))
    return lines, ["planned", "level", "matters"]


# Tests that ask whether there is any difference at all, so that their p-values have no two sides.
_NO_SIDES = ("Pearson chi-squared", "Welch's ANOVA", "Kruskal-Wallis", "Kaplan-Meier")


def _sides(ways: list[str]) -> str:
    without = [w for w in ways if w.startswith(_NO_SIDES)]
    ranges = "Ranges are 95% confidence intervals."
    if not without:
        return f"P-values are two-sided. {ranges}"
    names = listed([w.partition(",")[0].partition(" (")[0] for w in without], 5)
    said = f"The p-values of these have no direction, because they ask for any difference at all: {names}."
    return f"{said} {'' if len(without) == len(ways) else 'The other p-values are two-sided. '}{ranges}"


def _low(text: str) -> str:
    text = text.rstrip(".")
    return text[:1].lower() + text[1:] if not text[:2].isupper() else text


def _from_looking(store: Store, test: dict) -> bool:
    if test["table"] not in store.manifest()["tables"]:
        return False
    asked = [test["variables"].get(k) for k in ("first", "second", "value", "group")]
    asked = [c for c in asked if c]
    if len(asked) != 2:
        return False
    with contextlib.suppress(PipelineError):
        return bool(overview.same_rows(store, test["table"], *asked))
    return False


# ---- models


def _model(runs: list[dict], store: Store, paper: bool) -> tuple[list[dict], list[str]]:
    lines: list[dict] = []
    for run in runs:
        name = f"run {run['id']}"
        if "spec" not in run or run["task"] in core.PATTERN_TASKS:
            what = core.PATTERN_TASKS.get(run["task"], "a pattern")
            columns = run.get("spec", {}).get("features") or []
            of = f" It read {plural(len(columns), 'column')}: {listed(columns, 30)}." if columns else ""
            lines.append(
                _line(
                    f"Run {run['id']}, {run['label']}, looked for {what} in {num(run['rows'])} rows of {run['table']}.{of}",
                    name,
                )
            )
            continue
        spec = run["spec"]
        text = _forecasts(run) if run["task"] == "forecasting" else _predicts(run, paper)
        lines.append(_line(text, name))
        lines += [_line(t, name) for t in _aims(run)]
        split = training.get_split(store, run["split"])
        done = summary.score_of(run, split)
        how = summary._how_tested(run, split, done)
        lines.append(_line(f"{how['text']} It was judged by {scores.in_words(run['metric'])}.", name))
        lines += [_line(t, name) for t in _tuned(run)]
        if run.get("network"):
            lines += [_line(t, name) for t in _network(run, paper)]
        if paper:
            own = {
                k: v for k, v in spec["params"].items() if v is not None and not isinstance(v, dict | list)
            }
            own.pop("network", None)
            if own:
                lines.append(
                    _line(
                        f"Settings of run {run['id']}: {', '.join(f'{k} {v}' for k, v in own.items())}.", name
                    )
                )
            lines.append(_line(f"The seed of run {run['id']} is {spec.get('seed')}.", name))
    never = any(r.get("network") and not (r.get("learning") or {}).get("ended") for r in runs)
    gaps = ["stopped"] if never else []
    if any(r.get("spec", {}).get("target") for r in runs):
        gaps.append("purpose")
    return lines, gaps


def _forecasts(run: dict) -> str:
    from .portable_forecast import LEARNERS

    seen = "its own past values" + (" and the calendar" if run["model"] in LEARNERS else "")
    return f"Run {run['id']}, {run['label']}, forecasts {run['spec']['target']} from {seen}."


def _predicts(run: dict, paper: bool) -> str:
    spec = run["spec"]
    columns = f": {listed(spec['features'], 30)}" if paper or len(spec["features"]) <= 8 else ""
    text = f"Run {run['id']}, {run['label']}, predicts {spec['target']} from {plural(len(spec['features']), 'column')}{columns}."
    if event := spec.get("event"):
        text += f" {spec['target']} is how long each row was watched, and {event['column']} says whether it had happened."
    return text


def _aims(run: dict) -> list[str]:
    """What changed how rows, outcomes and the target counted while the model learned."""
    spec, out = run["spec"], []
    if spec.get("weight"):
        by = f"by {spec['weight']}"
        if spec.get("once"):
            by = f"so that every {spec['once']} counts the same, however many rows it has"
        learned = spec.get("learn_weight", True)
        out.append(
            f"Rows counted {by}, {'while the model learned and in its scores' if learned else 'in its scores only'}."
        )
    if spec.get("log_target"):
        out.append(f"It learned the logarithm of {spec['target']}, and its answers are turned back.")
    elif (scaled := spec.get("target_scale")) and scaled["scale"] != "none":
        out.append(
            f"It learned {spec['target']} on another scale ({scaled['scale']}), and its answers are turned back."
        )
    if (counted := spec["params"].get("class_weight", "none")) != "none":
        rare = counted == "balanced"
        out.append(
            f"{'Rarer outcomes counted more' if rare else 'Outcomes did not count the same'} while it learned."
        )
    if made := spec.get("smote"):
        out.append(
            "Made-up rows between real ones (SMOTE) filled up the rarer outcomes, in training rows only: up to "
            f"{made['share']:.0%} of the most common one, from {made['neighbours']} neighbours."
        )
    if any("chances were corrected afterwards" in n for n in run.get("notes") or []):
        out.append("Its chances were corrected afterwards, so that they are shares of real cases.")
    return out


def _tuned(run: dict) -> list[str]:
    trials = [t for t in run.get("trials") or [] if t.get("mean") is not None]
    if len(trials) < 2 and (came := further.chosen_in(run)):
        return [further.chosen_words(came)]
    if len(trials) < 2:
        return ["Its settings were not searched for." if run["model"] != "baseline" else ""][
            : run["model"] != "baseline"
        ]
    return [
        f"{num(len(trials))} settings were tried on the same folds, and the best was kept, so its validation score is a little too good."
    ]


def _network(run: dict, paper: bool) -> list[str]:
    found, learning = run["network"], run.get("learning") or {}
    layers = found.get("layers") or []
    name = found.get("name")
    text = f"The network{f' {name}' if name else ''} has {plural(len(layers), 'layer')} and {num(found['weights'])} weights"
    many = found.get("members") or 1
    text += f", as {many} networks whose answers are averaged." if many > 1 else "."
    out = [text]
    if learning.get("best"):
        text = f"It kept its weights after {num(learning['best'])} {learning.get('unit') or 'passes'} over the training rows"
        reasons = {"patience": "because it got no better on rows it had not learned from"}
        text += f", {reasons[learning['ended']]}." if learning.get("ended") in reasons else "."
        out.append(text)
    if found.get("loss"):
        loss = found["loss"] if isinstance(found["loss"], str) else found["loss"].get("name", "")
        out += [f"It learned with the loss {loss}."] if loss else []
    torch = ((run.get("environment") or {}).get("packages") or {}).get("torch")
    if torch:
        out.append(f"It was trained with PyTorch {torch}.")
    if paper and layers:
        out.append(f"Layers: {'; '.join(_layer(one) for one in layers)}.")
    return out


def _layer(one: dict) -> str:
    return f"{one['kind']}, {one['out']}" + (f", {num(one['weights'])} weights" if one.get("weights") else "")


# ---- the program


def _program(store: Store, runs: list[dict], paper: bool) -> tuple[list[dict], list[str]]:
    lines = [_line(f"All results were made with Ithax-ML {__version__}.", "the program")]
    seen: dict[str, list[str]] = {}
    for run in runs:
        env = run.get("environment") or {}
        packages = {k: v for k, v in (env.get("packages") or {}).items() if k != "lowcodeml"}
        said = f"Python {env.get('python')}"
        if paper and packages:
            said += ", " + ", ".join(f"{k} {v}" for k, v in packages.items())
        if env.get("python"):
            seen.setdefault(said, []).append(run["id"])
    lines += [
        _line(f"Run {listed(ids, 10)} used {said}.", f"run {listed(ids, 10)}") for said, ids in seen.items()
    ]
    return lines, []


def _cautions(store: Store, runs: list[dict], findings: list[dict]) -> list[str]:
    """What a reader must know before using a model of the report. It cannot be left out."""
    out = []
    for run in runs:
        out += [
            f"Run {run['id']}, {_low(summary.LEVELS[c['level']])}: {c['text']}"
            for c in summary.cautions(store, run)
            if c["level"] == "stop"
        ]
    return list(dict.fromkeys(out))
