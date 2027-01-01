"""How long each row was watched and whether it had happened by then, worked out from dates.

Most tables hold a start and an end, and the end is blank where it has not happened yet. The time then runs until the
row was last seen. `watched` asks for these dates and writes ordinary cleaning steps, which keep the answers. The checks
below look at who left before the records end, because such rows can bend every curve and model.
"""

from __future__ import annotations

import datetime as dt
import json
import re

import numpy as np
import polars as pl
import scipy

from . import data as tables
from . import portable as core
from . import store_files
from .explore import _reference, filtered
from .portable import ROW, PipelineError
from .project import Store
from .typed import command

UNITS = {
    "days": "days_between({0}, {1})",
    "hours": "hours_between({0}, {1})",
    "months": "days_between({0}, {1}) / 30.4375",
    "years": "days_between({0}, {1}) / 365.25",
}
MOST_UNKNOWN = 0.1  # share of the rows that nobody knows the end of
EARLY = 0.05  # share of the starts before the first end, above which the records may have begun later
FEW_WATCHED = 10  # rows still watched below which a curve is rough
MOST_COLUMNS = 20  # inputs that are compared between rows that left and rows that stayed
_BEGINS_LATER = re.compile(r"respon[ds]|transplant|upgrad|switch(ed|er)|crossed.?over", re.IGNORECASE)


def day_words(day: dt.date) -> str:
    return f"{day.day} {day:%B %Y}"


def latest_date(store: Store, table: str) -> dt.date | None:
    """The latest date in a table. One that is still to come, such as 9999-12-31, says nothing about when it was made."""
    lf = store_files.scan(tables.view_path(store, table))
    days = [c for c, kind in lf.collect_schema().items() if kind.is_temporal()]
    return _latest(lf, days)


def _latest(lf: pl.LazyFrame, days: list[str]) -> dt.date | None:
    here = [pl.col(c).cast(pl.Date).filter(pl.col(c).cast(pl.Date) <= dt.date.today()).max() for c in days]
    return (
        max(filter(None, lf.select(here).collect(engine="streaming").row(0)), default=None) if here else None
    )


def answers_of(store: Store, table: str, time: str | None = None) -> dict | None:
    """What was answered about the dates of a table, if its time comes from them."""
    if table not in store.manifest()["tables"]:
        return None
    steps = store.table_entry(table)["steps"]
    for i, step in enumerate(steps):
        if step.get("watched", {}).get("start"):
            now = core.names_after(steps[i + 1 :], [step["name"], *map(str, step["watched"].values())])
            if time in (None, now[step["name"]]):
                return {k: now[v] if isinstance(v, str) else v for k, v in step["watched"].items()}
    return None


def made_of(steps: list[dict]) -> dict[str, str]:
    """The columns that were made from dates, by the names of today: time, event and entry."""
    return {
        s["watched"]["part"]: core.names_after(steps[i + 1 :], [s["name"]])[s["name"]]
        for i, s in enumerate(steps)
        if s.get("watched")
    }


def still_true(store: Store, table: str, time: str) -> None:
    """Stop when the table got a newer file since somebody said until when the rows count."""
    said = answers_of(store, table, time)
    if not said or said["snapshot"] == store.table_entry(table)["snapshot"] or not _is_date(said["until"]):
        return
    latest = latest_date(store, table)
    now = f", and its latest date is {latest}" if latest else ""
    raise PipelineError(
        f"'{table}' holds a newer file{now}. Rows where it has not happened yet still count only until "
        f"{said['until']}. Say again until when you know about them: {_command(table, said, latest)}",
        "watched_again",
        [{"table": table, **said, "latest": str(latest) if latest else None}],
    )


def _command(table: str, said: dict, latest: dt.date | None) -> str:
    until = str(latest or "2025-01-01")
    return (
        f"p.watched({', '.join(map(json.dumps, (table, said['start'], said['end'], until)))}), or on the command line "
        f"{command(None, 'watched', table, '--start', said['start'], '--end', said['end'], '--until', until)}."
    )


def _is_date(text: str) -> bool:
    try:
        dt.datetime.fromisoformat(text)
    except (TypeError, ValueError):
        return False
    return True


def _date_column(schema: pl.Schema, column: str, what: str) -> None:
    if column not in schema:
        raise PipelineError(f"No column named '{column}' for {what}.", "column_missing")
    if not schema[column].is_temporal():
        raise PipelineError(
            f"'{column}' is not a date, so it cannot say {what}. Change its type to a date first, on the Data page or "
            f'with p.types("table", {{"{column}": "date"}}).'
        )


def _free(name: str, taken: set[str]) -> str:
    """The name, or the name with a number when the table has one like it."""
    number = 2
    while (free := name if number == 2 else f"{name}_{number - 1}") in taken:
        number += 1
    return free


def _formulas(schema: pl.Schema, answers: dict) -> list[tuple[str, str]]:
    """The columns to make and their formulas: the time, whether it had happened, and the time at entry."""
    start, end = _reference(answers["start"]), _reference(answers["end"])
    until, unit, entry = answers["until"], UNITS[answers["unit"]], answers.get("entry")
    exact = answers["unit"] == "hours"
    if fixed := until not in schema:
        whole = exact and len(until) <= 10  # a day counts until its last minute
        last = f'date("{until} 23:59")' if whole else f'date("{until}")'
    else:
        last = _reference(until)
    stop = f"min({end}, {last})"
    length = unit.format(start, stop)
    begun = f"{stop} >= {start}" if exact else f"days_between({start}, {stop}) >= 0"
    before = f"{end} <= {last}" if exact else f"days_between({end}, {last}) >= 0"
    seen = before if fixed else f"is_missing({last}) or {before}"
    out = [
        ("time", f"if_else({begun}, {length}, None)"),
        ("event", f"if_else(is_missing({end}), False, {seen})"),
    ]
    if entry:
        if entry in schema and not schema[entry].is_temporal():
            came = f"max(0, {_reference(entry)})"
        else:
            day = _reference(entry) if entry in schema else f'date("{entry}")'
            since = unit.format(start, day)
            if not exact:  # what happened on the first day of the records is in them
                days, slash, per = since.partition(" / ")
                since = f"({days} - 1){slash}{per}"
            came = f"max(0, {since})"
        out.append(("entry", came))
    return out


def watched(
    store: Store,
    table: str,
    start: str,
    end: str,
    until: str | None = None,
    *,
    unit: str = "days",
    entry: str | None = None,
    from_start: bool = False,
    visits: float | None = None,
    save: bool = True,
    revision: int | None = None,
) -> dict:
    """Work out how long each row was watched, and whether it had happened by then, from dates.

    `start` and `end` are columns; the end is blank where it has not happened yet. `until` says until when you know
    about those rows: a column with the day each was last seen, or one date for all. `unit` is days, hours, months or
    years. `entry` is for rows that were there before the records begin: that date, or a column with the date or the
    time at which a row came into view. `from_start` says that there are none: every row was watched from its start.
    `visits` is the number of days between two visits, when rows are only seen then.
    The result is two or three cleaning steps, and in a project about time also the target and the event. With `save`
    false, only tell what would come out.
    """
    if unit not in UNITS:
        raise PipelineError(f"The unit must be one of: {', '.join(UNITS)}.", "usage")
    if visits is not None and not visits > 0:
        raise PipelineError("The number of days between two visits must be above 0.", "usage")
    entry_of = store.table_entry(table)
    before = [s for s in entry_of["steps"] if not s.get("watched")]
    old = {s["watched"]["part"]: s["name"] for s in entry_of["steps"] if s.get("watched")}
    first = next((i for i, s in enumerate(entry_of["steps"]) if s.get("watched")), len(before))
    lf = store_files.scan(tables._view(store, table, before))
    schema = lf.collect_schema()
    _date_column(schema, start, "when it started")
    _date_column(schema, end, "when it happened")
    if start == end:
        raise PipelineError("Choose two different columns: one for the start and one for when it happened.")
    dates = [c for c, kind in schema.items() if kind.is_temporal()]
    latest = _latest(lf, dates)
    if not until and not save and latest:
        until = str(latest)  # a guess that the person sees and can change
    if not until:
        raise PipelineError(
            "Until when do you know about the rows where it has not happened yet? Give a column with the day each was "
            f"last seen, or one date for all. The latest date in the table is {latest}.",
            "until",
            [{"latest": str(latest) if latest else None}],
        )
    if until in schema:
        _date_column(schema, until, "when each row was last seen")
        if until in (start, end):
            raise PipelineError("The day a row was last seen needs a column of its own, or one date for all.")
    elif not _is_date(until):
        raise PipelineError(f"'{until}' is neither a column nor a date such as 2025-01-01.", "column_missing")
    elif dt.datetime.fromisoformat(until).date() > dt.date.today() + dt.timedelta(days=1):
        raise PipelineError(f"{until} is still to come. Nobody can know until then who is still there.")
    if entry and entry not in schema and not _is_date(entry):
        raise PipelineError(f"'{entry}' is neither a column nor a date such as 2020-01-01.", "column_missing")
    if entry in schema and not (schema[entry].is_temporal() or schema[entry].is_numeric()):
        raise PipelineError(f"'{entry}' must hold dates or numbers to say when a row came into view.")

    if entry and from_start:
        raise PipelineError("Either some rows were there before the records begin, or none was.", "usage")

    answers = {"start": start, "end": end, "until": until, "unit": unit, "entry": entry or None}
    answers |= {"from_start": True} if from_start else {}
    answers |= {"visits": visits, "snapshot": entry_of["snapshot"]}
    # Columns can have got new names since. The formulas stand before that, so they use the names of their place.
    then = {c: c for c in schema}
    for step in reversed(before[first:]):
        if step["op"] == "rename":
            earlier = {b: a for a, b in step["names"].items()}
            then = {c: earlier.get(n, n) for c, n in then.items()}
    taken = {*schema, *then.values(), *(s["name"] for s in before if s["op"] == "derive")}
    called = {"time": f"{unit}_watched", "event": f"has_{then[end]}", "entry": f"{unit}_at_entry"}
    made, steps = {}, []
    for part, formula in _formulas(schema, answers):
        kept = old.get(part) if part == "event" and old.get(part) == called[part] else None
        made[part] = kept or _free(called[part], taken)
        said = {k: v for k, v in answers.items() if v is not None} if part == "time" else {}
        steps.append(
            {"op": "derive", "name": made[part], "formula": formula, "watched": {"part": part, **said}}
        )
    parts = [core.compile_formula(s["formula"], schema).alias(f"__{s['watched']['part']}") for s in steps]
    df = lf.select(ROW, start, end, *([until] if until in schema else []), *parts).collect()
    steps = [core.rename_step(s, then) for s in steps]
    later, was = core.names_after(before[first:], made.values()), made_of(entry_of["steps"])
    made = {part: later[name] for part, name in made.items()}
    result = _told(df, answers, latest) | made | {"steps": steps, "latest": str(latest) if latest else None}
    result["until"] = until
    if result["records"]:  # until somebody answers, every result repeats the question
        for step in steps:
            if step["watched"]["part"] == "time":
                step["watched"]["older"] = result["records"]
    if not save:
        return result
    roles = {end: "ignore"} | ({until: "ignore"} if until in schema else {})
    if entry:
        roles[made["entry"]] = "ignore"
        if entry in schema:
            roles[entry] = "ignore"
    use = store.manifest()["task"] == "survival"
    if use:
        roles |= {made["time"]: "target", made["event"]: "event"}
    now = entry_of["roles"]
    roles = {c: r for c, r in roles.items() if now.get(c) != r}
    tail = before[first:]
    if gone := [n for n in old.values() if n not in (s["name"] for s in steps)]:
        lost, tail = set(gone), []
        for step in before[first:]:
            if step["op"] == "rename":  # a new name alone does not hold a column here
                names, called_now = step["names"], {step["names"].get(n, n) for n in lost}
                step = {**step, "names": {a: b for a, b in names.items() if a not in lost}}
                lost = called_now
            elif lost & (core.step_columns(step) or set()):
                uses = ", ".join(sorted(lost & core.step_columns(step)))
                raise PipelineError(
                    f"The step '{tables.step_kind(step)}' uses {uses}, which would go away. Undo that step first."
                )
            tail += [step] if step["op"] != "rename" or step["names"] else []
        gone = [was[part] for part, n in old.items() if n in gone]
        if any(c in now for c in gone):
            store.update(
                lambda m: m["tables"][table].update(
                    roles={c: r for c, r in m["tables"][table]["roles"].items() if c not in gone}
                ),
                revision,
            )
            revision = None
    log = tables.set_steps(store, table, [*before[:first], *steps, *tail], revision)
    if roles:
        tables.set_roles(store, table, roles)
    return result | {"log": log}


def _told(df: pl.DataFrame, answers: dict, latest: dt.date | None) -> dict:
    """What comes out, in words, and the rows that do not fit."""
    start, end, until = (answers[k] for k in ("start", "end", "until"))
    fixed = until not in df.columns
    begun, over = df[start].cast(pl.Date), df[end].cast(pl.Date)
    last = (
        pl.Series([dt.datetime.fromisoformat(until).date()] * df.height) if fixed else df[until].cast(pl.Date)
    )
    past = over.is_not_null() & last.is_not_null() & (over > last)
    unknown = begun.is_not_null() & over.is_null() & last.is_null()
    if unknown.sum() > MOST_UNKNOWN * df.height:
        raise PipelineError(
            f"For {unknown.sum():,} rows ({unknown.mean():.0%}) it has not happened, and nobody knows when they were "
            f"last seen, because '{until}' is blank. Without them it seems to happen too soon. Fill in '{until}', or "
            "give one date for all.",
            "last_seen",
        )
    doubts = [
        (f"no start in '{start}'", begun.is_null()),
        ("an end before the start", over < begun),
        ("a start after the day they were last seen", (begun > last) & ~(over < begun).fill_null(False)),
        (f"no end, and nothing in '{until}'", unknown),
    ]
    problems = [
        {
            "what": what,
            "rows": int(which.sum()),
            "examples": (df.filter(which.fill_null(False))[ROW].head(5) + 1).to_list(),
        }
        for what, which in doubts
        if which.sum()
    ]
    if answers.get("entry"):
        late = df.filter((pl.col("__entry") >= pl.col("__time")) & (pl.col("__entry") > 0))
        if late.height:
            raise late_rows(late[ROW].to_list(), "the records begin")
    counted = df.filter(pl.col("__time").is_not_null())
    if counted.is_empty():
        raise PipelineError(
            f"No row has a time: nothing in '{start}' lies before the day rows were last seen."
        )
    happened, later = int(counted["__event"].sum()), int(past.sum())
    still = counted.height - happened
    when = f"on {day_words(dt.datetime.fromisoformat(until).date())}" if fixed else "when last seen"
    says = f"It happened in {happened:,} rows. {still:,} rows were still there {when}."
    if later:
        says += f" In {later:,} of them it happened after that day, which does not count."
    question = None
    if not fixed and not answers.get("visits"):
        open_ = last.filter(~(over <= last).fill_null(False))
        end_of_all = last.max()
        if len(open_) and (open_ == end_of_all).sum() < 0.5 * len(open_.drop_nulls()):
            question = visits_question(end_of_all)
    ends = over.drop_nulls()
    first = ends.min()
    early = int((begun < first).sum()) if len(ends) else 0
    return {
        "says": says,
        "happened": happened,
        "still": still,
        "later": later,
        "problems": problems,
        "asks_visits": question,
        "records": {"rows": early, "begin": str(first)}
        if not answers.get("entry") and not answers.get("from_start") and early > EARLY * df.height
        else None,
    }


def older_note(store: Store, table: str, time: str) -> str | None:
    """The question about rows from before the records began, as long as nobody has answered it."""
    said = answers_of(store, table, time)
    if not said or not (older := said.get("older")):
        return None
    return (
        f"{older['rows']:,} rows started before {older['begin']}, the first day on which anything ended. If your records "
        "only begin then, those that ended earlier are in no file, and it seems to take longer than it does. Say on which "
        "day the records begin, or that every row was watched from its start (Data page, or entry and from_start)."
    )


def late_rows(rows: list[int], when: str) -> PipelineError:
    rows = [r + 1 for r in rows]
    shown = ", ".join(map(str, rows[:5])) + (" and more" if len(rows) > 5 else "")
    return PipelineError(
        f"{len(rows):,} rows had already ended by the time {when} (row {shown}), so nobody can have watched them. Correct "
        "the date or the column, or leave these rows out.",
        "late_entry",
        [{"rows": rows[:100]}],
    )


# ---------------------------------------------------------------- who left early


def dates_of(
    store: Store, table: str, time: str, columns: list[str], where: str | None, file=None
) -> pl.DataFrame | None:
    """Start, end and last day seen, in days, of the rows that a question uses. None when the time does not come from
    dates, or when all rows were last seen on one day."""
    said = answers_of(store, table, time)
    if not said or _is_date(said["until"]):
        return None
    lf = file if file is not None else filtered(store, table, where)[0]
    names = {"__start": said["start"], "__end": said["end"], "__until": said["until"]}
    if missing := set(names.values()) - set(lf.collect_schema()):
        raise PipelineError(f"No column named {', '.join(sorted(missing))}.", "column_missing")
    day = [pl.col(c).cast(pl.Date).cast(pl.Int32).cast(pl.Float64).alias(n) for n, c in names.items()]
    return lf.filter(pl.all_horizontal(pl.col(c).is_not_null() for c in columns)).select(day).collect()


def left_early(dates: pl.DataFrame, visits: float | None) -> tuple[np.ndarray, np.ndarray, np.ndarray, dict]:
    """For each row how long it was there until it was lost, and whether it was lost before the records end. Rows with
    visits every so many days count as lost only when a whole visit is missing."""
    start, end, until = (dates[c].fill_null(np.inf).to_numpy() for c in ("__start", "__end", "__until"))
    known = np.isfinite(until)
    if not known.any():
        return start, known, known, {"asks": False, "last": None}
    last = until[known].max()
    open_ = ~(np.isfinite(end) & (end <= until))
    asks = visits is None and open_.any() and (until[open_] == last).mean() < 0.5
    last -= visits or 0
    stop = np.minimum(np.minimum(end, until), last)
    keep = stop >= start
    lost = ~(end <= np.minimum(until, last)) & (until < last)
    day = dt.date(1970, 1, 1) + dt.timedelta(days=float(last))
    return stop - start, lost, keep, {"asks": bool(asks), "last": day}


def same_pace(
    time: np.ndarray, status: np.ndarray, x: np.ndarray, entry: np.ndarray | None = None
) -> float | None:
    """One p-value for whether anything in `x` goes with how soon it happens: the score test of a Cox model."""
    moving = x.std(axis=0) > 0
    if not status.any() or not moving.any():
        return None
    x = (x[:, moving] - x[:, moving].mean(axis=0)) / x[:, moving].std(axis=0)
    moments, happened = np.unique(time[status > 0], return_counts=True)

    def there(values: np.ndarray) -> np.ndarray:
        """Sums over the rows that are watched at each moment."""
        order = np.argsort(time, kind="stable")
        sums = np.vstack([np.zeros((1, values.shape[1])), np.cumsum(values[order][::-1], axis=0)])
        out = sums[len(time) - np.searchsorted(time[order], moments, side="left")]
        if entry is not None:
            order = np.argsort(entry, kind="stable")
            sums = np.vstack([np.zeros((1, values.shape[1])), np.cumsum(values[order][::-1], axis=0)])
            out = out - sums[len(time) - np.searchsorted(entry[order], moments, side="left")]
        return out

    rows = there(np.ones((len(x), 1)))[:, 0]
    middle = there(x) / rows[:, None]
    pace = np.concatenate([[0.0], np.cumsum(happened / rows)])
    exposed = pace[np.searchsorted(moments, time, side="right")]
    if entry is not None:
        exposed = exposed - pace[np.searchsorted(moments, entry, side="right")]
    score = x[status > 0].sum(axis=0) - happened @ middle
    spread = (x * exposed[:, None]).T @ x - (middle * happened[:, None]).T @ middle
    free = np.linalg.matrix_rank(spread, hermitian=True)
    if not free:
        return None
    p = float(scipy.stats.chi2.sf(score @ np.linalg.pinv(spread, hermitian=True) @ score, free))
    return p if np.isfinite(p) else None


def visits_question(last: dt.date) -> str:
    return (
        f"Under half of the rows where it has not happened were seen on the last day of the records, {day_words(last)}. If "
        "they are only seen at visits, say how many days lie between two visits (visits=90, or --visits 90). Then it can "
        "be checked who left early."
    )


def early_note(p: float | None, last: dt.date, lost: int, who: str) -> str | None:
    if p is None or p >= 0.05:
        return None
    small = "p < 0.001" if p < 0.001 else f"p = {p:.2g}"
    return (
        f"{lost:,} rows were lost before the last day of the records, {day_words(last)}, and {who} ({small}). If those who "
        "left would have had it sooner or later than the others, the curves and chances are off."
    )


def group_notes(names: list[str]) -> list[str]:
    """A group that people only join later has waited for it, which looks like a benefit."""
    return [
        f"Was '{name}' known at the start? Who joins such a group later has been there until then, so the group seems to do "
        "better than it does. Use only what was known at the start."
        for name in names
        if _BEGINS_LATER.search(name)
    ][:3]


def input_checks(
    store: Store, table: str, time: str, event: str, file: pl.LazyFrame, inputs: list[str]
) -> dict:
    """The checks for a model: how long rows were watched, and whether the inputs go with being lost."""
    notes = group_notes(inputs)
    rows = [time, event]
    dates = dates_of(store, table, time, rows, None, file)
    if dates is None:
        return {"notes": notes}
    length, lost, keep, about = left_early(dates, answers_of(store, table, time).get("visits"))
    if about["asks"]:
        return {"notes": [*notes, visits_question(about["last"])]}
    if (n := int(lost[keep].sum())) < 10:
        return {"notes": notes}
    df = file.filter(pl.col(time).is_not_null(), pl.col(event).is_not_null()).select(inputs).collect()
    parts, room = [], min(MOST_COLUMNS, n // 5)
    for c in inputs:
        kind = df[c].dtype
        if kind.is_numeric() or kind.is_temporal() or kind == pl.Boolean:
            column = df[c].cast(pl.Date).cast(pl.Int32) if kind.is_temporal() else df[c]
            column = column.cast(pl.Float64).fill_nan(None)
            found = [column.fill_null(column.median() or 0.0).to_numpy()]
        else:
            text = df[c].cast(pl.String).fill_null("")
            labels = text.unique().sort().to_list()
            found = [] if len(labels) > 10 else [(text == v).cast(pl.Float64).to_numpy() for v in labels[1:]]
        if len(found) <= room:
            parts += found
            room -= len(found)
    p = same_pace(length[keep], lost[keep], np.column_stack(parts)[keep]) if parts else None
    note = early_note(p, about["last"], n, "it goes with the inputs who was lost")
    return {"notes": [*notes, *([note] if note else [])], "left_early": {"rows": n, "p": p}}
