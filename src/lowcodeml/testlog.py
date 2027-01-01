"""The record of every statistical test in a project: what was asked, the numbers, and which question it belongs to.

Each test is one line in tests.jsonl. The p-values are adjusted for how many tests were run: over the whole project, or
inside a question that the user named (the `family` of a test).
"""

from __future__ import annotations

import contextlib
import functools
import inspect
import json
import platform
from collections.abc import Callable, Iterator
from contextvars import ContextVar
from importlib import metadata

from . import data as tables
from . import renames
from .portable import PipelineError, rename_in_formula
from .project import ACTOR, Store, file_lock, now

HOLM, FDR = "holm", "fdr"
SAID = {HOLM: "Holm", FDR: "false discovery rate"}
_TESTS: dict[str, Callable] = {}
_asked: ContextVar[dict | None] = ContextVar("asked", default=None)
PART_OF_ANOTHER: ContextVar[bool] = ContextVar("part_of_another", default=False)
# Tests of results that are made ready beside the project, for as long as they are not in it.
_WAITING: ContextVar[list[dict] | None] = ContextVar("tests_waiting", default=None)


@contextlib.contextmanager
def tests_waiting() -> Iterator[list[dict]]:
    """Keep the tests that are run now out of the log. `log_waiting` writes them when their results are in place."""
    waiting: list[dict] = []
    before = _WAITING.set(waiting)
    try:
        yield waiting
    finally:
        _WAITING.reset(before)


def log_waiting(store: Store, waiting: list[dict]) -> None:
    with file_lock(store.path / ".tests.lock"):
        earlier = entries(store)
        last = earlier[-1]["number"] if earlier else 0
        for number, entry in enumerate(waiting, last + 1):
            _write(store, {**entry, "number": number})


def _write(store: Store, entry: dict) -> None:
    path = store.path / "tests.jsonl"
    torn = path.exists() and not path.read_bytes().endswith(b"\n")
    with open(path, "a", encoding="utf-8", newline="\n") as handle:
        handle.write(("\n" if torn else "") + json.dumps(entry, ensure_ascii=False) + "\n")


def logged(test: Callable) -> Callable:
    """Mark a function that writes tests to the log: every argument it was given goes along, to do the test again."""
    signature = inspect.signature(test)

    @functools.wraps(test)
    def run(store: Store, *args, **options):
        from .stats import without_amounts  # it uses this file

        given = signature.bind(store, *args, **options)
        given.apply_defaults()
        settings = {k: v for k, v in list(given.arguments.items())[1:]}
        within = _asked.get() is not None  # another test asked for this one and needs its numbers
        token = _asked.set({"test": test.__name__, "settings": settings})
        try:
            result = test(store, *args, **options)
            return result if within else without_amounts(store, result)
        finally:
            _asked.reset(token)

    _TESTS[test.__name__] = run
    return run


def entries(store: Store) -> list[dict]:
    """The log, with exact repeats of an earlier test marked. A line cut off by a crash is skipped."""
    path, out, seen = store.path / "tests.jsonl", [], {}
    renamed = functools.cache(
        lambda table, names: _new_names(store, {"table": table, "names": json.loads(names)})
    )
    lines = path.read_text(encoding="utf-8").split("\n") if path.exists() else []
    for line in [*lines, *(json.dumps(e, ensure_ascii=False) for e in _WAITING.get() or [])]:
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        same = [entry[k] for k in ("table", "method", "variables", "family", "p", "estimate", "rows")]
        if names := renamed(
            entry["table"], json.dumps(entry.get("names"))
        ):  # the same column under another name
            same[2] = _named_values(entry, names)
        # Without a p-value these say little about the rows, so the table itself must be the same too.
        if entry["p"] is None and entry.get("fingerprint"):
            same.append(entry["fingerprint"])
        first = seen.setdefault(json.dumps(same, sort_keys=True), entry["number"])
        entry["repeat_of"] = first if first != entry["number"] else None
        out.append(entry)
    return out


def _versions() -> dict[str, str]:
    from . import __version__

    names = ("scipy", "statsmodels", "numpy", "polars")
    ours = {"python": platform.python_version(), "lowcodeml": __version__}  # the name that older entries have
    return ours | {n: metadata.version(n) for n in names}


def _earlier(store: Store, log: list[dict], entry: dict) -> dict | None:
    """The last time that the same was asked, and in words what differs since."""
    from .stats import show

    def asked(e: dict) -> str:
        names = _new_names(store, e)
        settings = _by_new_names(e["asked"], names)["settings"].items()
        # A setting that came later says nothing while it stands at its usual value.
        usual = _usual(e["asked"]["test"])
        settings = {k: v for k, v in settings if k != "family" and not (k in usual and v == usual[k])}
        return json.dumps([e["asked"]["test"], settings, e["table"], _named_values(e, names)], sort_keys=True)

    if not entry.get("asked"):
        return None
    before = next((e for e in reversed(log) if e.get("asked") and asked(e) == asked(entry)), None)
    if before is None:
        return None
    number, same = before["number"], all(before[k] == entry[k] for k in ("p", "estimate", "rows"))
    out = {"number": number, "same": same, "p": before["p"], "estimate": before["estimate"]}
    if before["fingerprint"] != entry["fingerprint"]:
        why = f"{entry['table']} changed since"
    elif before["versions"] != entry["versions"]:
        why = "The app or its statistics packages are of another version now"
    else:
        why = None
    if same:
        after = f", although {why[0].lower() if why.startswith('The ') else why[0]}{why[1:]}" if why else ""
        return out | {"text": f"Test {number} asked the same and gave the same numbers{after}."}
    was = [
        f"{name} {show(before[k])}"
        for k, name in (("estimate", "estimate"), ("p", "p"))
        if before[k] is not None
    ]
    was += [f"{before['rows']:,} rows"]
    text = f"Test {number} asked the same and gave other numbers: {', '.join(was)}."
    if before["method"] != entry["method"]:
        text += f" It used another method: {before['method']}."
    return out | {"text": f"{text} {why}, so this counts as a new test." if why else text}


def _usual(test: str) -> dict:
    """The settings of a test that nobody chose."""
    found = inspect.signature(_TESTS[test]).parameters if test in _TESTS else {}
    return {k: v.default for k, v in found.items() if v.default is not inspect.Parameter.empty}


def unweighted(store: Store, table: str, *used: str | None) -> list[str]:
    """What to say where the rows of a table with weights count once each. Nothing if the weights are among `used`."""
    roles = store.table_entry(table)["roles"] if table in store.manifest()["tables"] else {}
    weight = next((c for c, r in roles.items() if r == "weight"), None)
    if not weight or weight in used:
        return []
    return [
        f"Each row counts once here. The weights in {weight} are used by models and by the survey question, so this "
        "tells about the rows of the table and not about what they stand for."
    ]


def record(store: Store, table: str, result: dict, variables: dict, family: str) -> dict:
    """Add the test to tests.jsonl, so a report can say how many tests were run. An answer that only fills cells of
    another one is not a test of its own: the other one is written down."""
    if PART_OF_ANOTHER.get():
        return result
    from . import counted, overview  # they use this file
    from .stats import _check

    n, scope, family = result["n"], result["scope"], (family or "").strip()
    if "groups" in scope:
        scope["note"] += f"; only {scope['groups']}"
    scope |= {"table": table, "used": n["used"]}
    if n["used"] != scope["total"]:
        scope["note"] += f"; {n['used']:,} rows used"
    for text in unweighted(store, table, result.get("weight"), variables.get("exposure")):
        result["checks"].append(_check("weights not used", False, text))
    path, waiting = store.path / "tests.jsonl", _WAITING.get()
    with file_lock(store.path / ".tests.lock"):
        earlier = entries(store)
        effect = result.get("effect") or {}
        entry = {
            "number": earlier[-1]["number"] + 1 if earlier else 1,
            "time": now(),
            "table": table,
            "method": result["method"],
            "variables": {k: v for k, v in variables.items() if v},
            "family": family,
            "p": result["p"],
            "estimate": result["estimate"],
            "interval": result["interval"],
            "rows": n["used"],
            # Repeats are found by the fields above, so what was added later stands apart.
            "statistic": result.get("statistic"),
            "df": result.get("df"),
            "effect": {k: effect.get(k) for k in ("name", "value", "interval")} if effect else None,
            "fingerprint": tables.fingerprint(store, table),
            "versions": _versions(),
            "asked": _asked.get(),
            "names": renames.names_kept(store, table),
        }
        if actor := ACTOR.get():
            entry["by"] = actor
            # Under which rule its groups were counted. None: rows were allowed, so one person can be a group.
            entry["counted"] = {
                "smallest": counted.least(store),
                "people": sorted(counted.people(store, table)),
            }
        if "terms" in result:
            entry["factor_p_values"] = sum(t["term"] != "(intercept)" for t in result["terms"])
        entry = json.loads(json.dumps(entry, ensure_ascii=False, default=str))
        old = path.stat().st_size if path.exists() else 0
        if waiting is None:
            _write(store, entry)
        else:
            waiting.append(entry)
        log = entries(store)
        if family and log[-1]["repeat_of"] is None and _settings(store, family)["closed"]:
            if waiting is not None:
                waiting.pop()
            else:
                with open(path, "r+b") as handle:
                    handle.truncate(old)
            raise PipelineError(
                f"The list of tests of the question '{family}' is closed, and this would be a new one. Open the list "
                "again under the test log, or choose another question.",
                "closed",
            )
    result["number"], result["repeat_of"] = entry["number"], log[-1]["repeat_of"]
    result["earlier"] = _earlier(store, earlier, entry)
    asked = [variables.get(k) for k in ("first", "second", "value", "group") if variables.get(k)]
    if len(asked) == 2 and (seen := overview.same_rows(store, table, *asked)):
        result["checks"].append(_check("same rows", False, seen))
    different = sum(e["repeat_of"] is None and e["p"] is not None for e in log)
    if different >= 5 and result["p"] is not None:
        text = f"{different} different tests were run in this project. Expect about 1 in 20 to look unusual by chance; see the test log for adjusted p-values."
        result["checks"].append(_check("many tests", False, text))
    return result


# ---- p-values that allow for how many tests there were


def _adjusted(tested: list[dict], how: str) -> dict[int, float]:
    if not tested:
        return {}
    values = [e["p"] for e in tested]
    if how == FDR:
        import scipy

        found = scipy.stats.false_discovery_control(values, method="bh")
    else:
        from statsmodels.stats.multitest import multipletests

        found = multipletests(values, method="holm")[1]
    return {e["number"]: float(p) for e, p in zip(tested, found, strict=True)}


def test_log(store: Store, family: str | None = None) -> list[dict]:
    """Every test run so far. `p_adjusted` allows for the other tests of its question, or for all tests of the project
    when it belongs to none, and `adjusted_by` says how. `p_holm` allows for all tests listed here.

    An exact repeat counts once. Regressions hold one p-value per factor and are not adjusted; their
    `note` says so.
    """
    whole = entries(store)
    listed = [e for e in whole if family is None or e["family"] == family]

    def counted(those: list[dict]) -> list[dict]:
        return [e for e in those if e["p"] is not None and e["repeat_of"] is None]

    holm = _adjusted(counted(listed), HOLM)
    names = {e["family"] for e in listed}
    how = {name: _settings(store, name)["adjustment"] if name else HOLM for name in names}
    own = {
        name: _adjusted(counted([e for e in whole if not name or e["family"] == name]), how[name])
        for name in names
    }
    for entry in listed:
        number = entry["repeat_of"] or entry["number"]
        entry["p_holm"] = holm.get(number)
        entry["p_adjusted"] = own[entry["family"]].get(number)
        entry["adjusted_by"] = SAID[how[entry["family"]]]
        entry["note"] = None
        if entry["repeat_of"]:
            entry["note"] = f"The same test as number {entry['repeat_of']}, so it counts once."
        elif "factor_p_values" in entry:
            count = entry["factor_p_values"]
            entry["note"] = f"{count} factor p-value(s), which are not part of the adjustment."
        elif entry["p"] is None:
            entry["note"] = _without_p(entry)
    return listed


test_log.__test__ = False  # not a pytest test


def _without_p(entry: dict) -> str:
    """Why an entry has no p-value."""
    if entry["variables"].get("chances"):
        return "An answer in chances has no p-value."
    if entry["variables"].get("planned"):
        return "Looked at before the planned number was reached, so there is no p-value."
    if "kappa" in entry["method"] or " of a survey" in entry["method"]:
        return "An estimate with a range and no comparison, so there is no p-value."
    if entry["method"].endswith("no test"):
        return "Only shown and not compared, so there is no p-value."
    return "No p-value, because the values do not vary."


# ---- named questions


def _settings(store: Store, name: str) -> dict:
    kept = store.manifest().get("test_questions", {}).get(name, {})
    return {"closed": kept.get("closed", False), "adjustment": kept.get("adjustment", HOLM)}


def _told(changes: list[dict], tests: int) -> list[str]:
    """What was done to the list of a question, one sentence each, such as that it was opened again for more tests."""
    said = []
    for at, one in enumerate(changes):
        after = changes[at + 1]["tests"] if at + 1 < len(changes) else tests
        text = {"closed": "Closed", "opened": "Opened again", "adjustment": "Adjusted"}[one["what"]]
        if one["what"] != "opened":
            text += (
                f" by {SAID[one['adjustment']]}"
                if one["what"] == "adjustment"
                else f", {SAID[one['adjustment']]}"
            )
        text += f", with {one['tests']} test{'' if one['tests'] == 1 else 's'}"
        if one["what"] == "opened" and (more := after - one["tests"]):
            text += f". {more} more {'was' if more == 1 else 'were'} added then"
        said.append(f"{text}.")
    return said


def test_questions(store: Store) -> list[dict]:
    """The named questions of the tests, each with how many different tests it has, whether its list is closed, and
    how its p-values are adjusted."""
    counts: dict[str, int] = {}
    for e in entries(store):
        if e["family"]:
            counts[e["family"]] = counts.get(e["family"], 0) + (e["repeat_of"] is None)
    kept = store.manifest().get("test_questions", {})
    out = []
    for name, tests in counts.items():
        changes = kept.get(name, {}).get("changes", [])
        told = [{"time": c["time"], "text": t} for c, t in zip(changes, _told(changes, tests), strict=True)]
        out.append({"name": name, "tests": tests, **_settings(store, name), "changes": told})
    return out


test_questions.__test__ = False


def set_question(store: Store, name: str, closed: bool | None = None, adjustment: str | None = None) -> dict:
    """Close the list of tests of a question or open it again, and choose how its p-values are adjusted.

    The false discovery rate says how many of the findings are false, so it only means something for a list that no
    longer grows. An open list has Holm's adjustment.
    """
    names = {q["name"]: q for q in test_questions(store)}
    if name not in names:
        raise PipelineError(f"No test belongs to a question '{name}'.", "missing")
    if adjustment not in (None, HOLM, FDR):
        raise PipelineError(f"Choose {HOLM} or {FDR} as the adjustment.", "usage")
    closed = names[name]["closed"] if closed is None else closed
    if adjustment == FDR and not closed:
        raise PipelineError(
            "The false discovery rate needs a list of tests that no longer grows. Close the list first.",
            "open",
        )
    settings = {"closed": closed, "adjustment": (adjustment or names[name]["adjustment"]) if closed else HOLM}
    before = {k: names[name][k] for k in settings}
    if settings != before:
        what = "adjustment" if closed == before["closed"] else "closed" if closed else "opened"
        one = {
            "time": now(),
            "what": what,
            "adjustment": settings["adjustment"],
            "tests": names[name]["tests"],
        }

        def change(manifest: dict) -> None:
            kept = manifest.setdefault("test_questions", {})
            kept[name] = {**settings, "changes": [*kept.get(name, {}).get("changes", []), one]}

        store.update(change)
        store.audit("test question", question=name, **{k: v for k, v in one.items() if k != "time"})
    return next(q for q in test_questions(store) if q["name"] == name)


# ---- do again


def logged_test(store: Store, number: int) -> dict:
    """What one test of the log asked: the kind of test and every setting."""
    entry = next((e for e in entries(store) if e["number"] == number), None)
    if entry is None:
        raise PipelineError(f"There is no test {number} in the log.", "missing")
    if not entry.get("asked"):
        text = f"Test {number} was run by an older version of the app, which did not save every setting. Ask it anew."
        raise PipelineError(text, "missing")
    if names := _new_names(store, entry):
        entry["asked"] = _by_new_names(entry["asked"], names)
    return entry


def _new_names(store: Store, entry: dict) -> dict[str, str]:
    """Columns of its table that got another name since the test: {name then: name now}."""
    if entry["table"] not in store.manifest()["tables"]:
        return {}
    return renames.since(store, entry["table"], entry.get("names"))


# The settings of tests that name columns. `visit` is one too, but in a description of groups it is a moment.
_COLUMNS = {
    "value",
    "group",
    "pair",
    "one_row",
    "first",
    "second",
    "outcome",
    "factors",
    "steps",
    "cluster",
    "references",
}
_COLUMNS |= {"time", "event", "within", "columns", "visit_column", "segments", "patient", "arm", "baseline"}
_COLUMNS |= {
    "entry",
    "adjust",
    "person",
    "moment",
    "products",
    "averages",
    "version",
    "steps",
    "exposure",
    "weight",
    "layers",
    "units",
    "by",
}


def _named(value, names: dict[str, str]):
    if isinstance(value, str):
        return names.get(value, value)
    if isinstance(value, list):
        return [_named(v, names) for v in value]
    return {_named(k, names): v for k, v in value.items()} if isinstance(value, dict) else value


def _named_values(entry: dict, names: dict[str, str]) -> dict:
    formulas = {k for k in ("where", "before", "after") if isinstance(entry["variables"].get(k), str)}
    return {
        k: rename_in_formula(v, names) if names and k in formulas else _named(v, names)
        for k, v in entry["variables"].items()
    }


def _by_new_names(asked: dict, names: dict[str, str]) -> dict:
    out = dict(asked["settings"])
    for k, v in out.items():
        if k in _COLUMNS or (k == "visit" and asked["test"] == "compare_visits"):
            out[k] = _named(v, names)
        elif k in ("where", "before", "after") and isinstance(v, str) and v:
            out[k] = rename_in_formula(v, names)
    return asked | {"settings": out}


def test_again(store: Store, number: int) -> dict:
    """Do a test of the log again with the same settings. `earlier` in the answer compares the two."""
    from . import (  # noqa: F401  they hold the tests
        ab_tests,
        describe,
        explore,
        share_tests,
        stats,
        survival,
        visits,
    )

    entry = logged_test(store, number)
    return _TESTS[entry["asked"]["test"]](store, **entry["asked"]["settings"])


test_again.__test__ = False
