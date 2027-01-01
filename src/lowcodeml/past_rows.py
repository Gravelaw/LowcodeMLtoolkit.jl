"""Figures from what came before a row: the first value, the slope, the change, the average of the last few, the days
since the last one, and the share of a label. And the earlier rows of the same table, such as the visits before this one
of the same patient.

`combine.py` puts these into its query. A table that is added to itself goes through the same query as any other
summary of the time before each row, so a row never finds itself, nor another one of the same moment.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import polars as pl

from . import data, in_time, store_files, summaries
from .portable import PipelineError
from .portable_sources import EARLIER
from .store_files import quoted

if TYPE_CHECKING:
    from .combine import _Link
    from .project import Store

MEASURES = ("first", "share", "slope", "change", "first_to_last", "average_of", "days_since")
# These need to know when each row was.
DATED = ("first", "slope", "change", "first_to_last", "average_of", "days_since")
USUAL_AVERAGE = 3
SLOW = ("median", "rows_back")  # these take long for one patient with many rows
MANY = 50_000


def plain(measure: str) -> str:
    """share for "share=late", the share of one label."""
    return summaries.plain(measure)


def _label(measure: str) -> str:
    return measure.partition("=")[2]


def name_of(column: str, measure: str, recipe: dict) -> str:
    if measure == "days_since":
        return "days_since_last"
    if measure == "average_of":
        return f"average_of_last_{recipe.get('average_of') or USUAL_AVERAGE}_{column}"
    return summaries.name_of(column, measure) or f"{measure}_{column}"


# ---- the settings


def checked(store: Store, base: str, link: dict) -> dict:
    """The settings of a table that is added to itself, with who a row is about and its date filled in where only one
    thing can be meant."""
    store.table_entry(base)
    if link["to"] not in (None, base):
        raise PipelineError(f"The earlier rows of '{base}' belong to {base} itself. Leave out to.")
    if link["repeats"] not in (None, "summary"):
        raise PipelineError(
            f"The earlier rows of '{base}' are summarized for each row, so they need repeats='summary'. To put the last "
            "ones side by side, use rows_back."
        )
    if link.get("same_day"):
        raise PipelineError(
            "same_day cannot be used with the earlier rows of the same table: a row would count itself."
        )
    known_by, dated = link.get("known_by"), link.get("dated")
    if known_by and dated and known_by != dated:
        raise PipelineError(
            f"The earlier rows of the same table need one date, not both {known_by} and {dated}. If the "
            "values were known later than that, say how much later with delay."
        )
    roles = {r: c for c, r in store.table_entry(base)["roles"].items()}
    on, when = link["on"], known_by or dated or roles.get("time")
    if on is None:
        if "group" not in roles:
            raise PipelineError(
                f"Say who or what a row of {base} is about, such as the patient or the shop. Its earlier rows are those "
                "with the same one. Choose the column with on.",
                "who",
            )
        on = [[roles["group"], roles["group"]]]
    if not when:
        types = store_files.schema(data.view_path(store, base))
        dates = [c for c, t in types.items() if t in (pl.Date, pl.Datetime) and c not in {a for a, _ in on}]
        if len(dates) != 1:
            has = f"has several dates: {in_time.few(dates)}" if dates else "has no date"
            raise PipelineError(
                f"{base} {has}. Choose the one that says which row came first, with known_by.", "when"
            )
        when = dates[0]
    ending = link.get("ending") or f"earlier_{base}"
    return {**link, "on": on, "repeats": "summary", "known_by": when, "dated": when, "ending": ending}


def check_measures(link: _Link, column: str, wanted: list[str]) -> None:
    for measure in wanted:
        summaries.check(column, link.right[column], measure)
    if "days_since" in wanted and not link.time:
        raise PipelineError(
            "days_since counts up to the moment of each row. Choose the dates with known_by and dated.",
            "when",
        )
    if "days_since" in wanted and column != link.recipe["dated"]:
        raise PipelineError(
            f"days_since counts from the last row, by its date {link.recipe['dated']}. Ask for it with that column, not "
            f"with {column}."
        )


def settle(link: _Link, measures: dict[str, list[str]]) -> None:
    """The number of rows for the average of the last ones, and whether earlier answers may be used."""
    if any("average_of" in wanted for wanted in measures.values()):
        link.recipe["average_of"] = link.recipe.get("average_of") or USUAL_AVERAGE
    else:
        link.recipe.pop("average_of", None)
    if not link.other.again or link.recipe["delay"] is not None:
        return
    if told := [c for c in measures if c in link.answers]:
        one = len(told) == 1
        raise PipelineError(
            f"{in_time.few(told)} {'is' if one else 'are'} what the project wants to find out, or {'was' if one else 'were'} "
            f"made from it. Its earlier values can only help once they are known. Say how long after {link.recipe['dated']} "
            "that is, with delay: '30 days', or 0 if it is always before the next row.",
            "delay",
        )


def refuse_single(link: _Link) -> None:
    who = in_time.listed([a for a, _ in link.recipe["on"]])
    raise PipelineError(
        f"No two rows of {link.base} have the same {who}, so no row has an earlier one. Choose the column that says who "
        "or what a row is about, such as the patient or the shop, and that comes back in several rows.",
        "who",
    )


# ---- pieces of the query


def once_more(table: str) -> str:
    """The table a second time. The name says which of the two holds the earlier rows, see `originals.py`."""
    return f"{quoted(table)} AS {quoted(EARLIER)}"


def figure(link: _Link, column: str, measure: str, alias: str, over: str) -> str:
    """One of these measures over a group, or over a window."""
    value, there = f"{alias}{quoted(column)}", f"{alias}{quoted(column)} IS NOT NULL"
    then, order = f"{alias}{in_time.THEN}", f"({alias}{in_time.THEN}, {alias}{in_time.NR})"
    if (
        not link.time and plain(measure) != "share"
    ):  # a row that does not say when it was is neither the first nor the last one
        there = f"{there} AND {then} IS NOT NULL"
    if measure == "first":
        return f"arg_min({value}, {order}){'' if link.time else f' FILTER ({there})'}{over}"
    if measure == "days_since":  # `InTime.since` takes it from the moment of the row
        return f"max({then}){over}"
    if plain(measure) == "share":
        is_it = summaries.same(link, column, measure, value)
        return f"avg(CASE WHEN {there} THEN CAST({is_it} AS INTEGER) END){over}"
    if measure == "change":
        value = f"CAST({value} AS BIGINT)" if column in link.other.whole else value
        last = f"arg_max({value}, {order}, 2) FILTER ({there}){over}"
        return f"({last})[1] - ({last})[2]"
    if measure == "first_to_last":  # one value alone has not changed
        value = f"CAST({value} AS BIGINT)" if column in link.other.whole else value
        last, first = (f"{f}({value}, {order}) FILTER ({there}){over}" for f in ("arg_max", "arg_min"))
        return f"CASE WHEN count(*) FILTER ({there}){over} > 1 THEN {last} - {first} END"
    if measure == "average_of":
        value = f"CAST({value} AS INTEGER)" if link.right[column] == "yes/no" else value
        rows = f"arg_max(struct_pack(v := {value}), {order}, {link.recipe['average_of']}) FILTER ({then} IS NOT NULL)"
        return f"list_avg([r.v for r in ({rows}{over})])"
    at = f"epoch({then}) / 86400" if link.by_dates() else then
    low, high = (f"{f}({at}) FILTER ({there}){over}" for f in ("min", "max"))
    return f"CASE WHEN {low} < {high} THEN regr_slope({value}, {at}){over} END"  # one moment has no slope


# ---- in words


def told(column: str | None, how: str | None, link: _Link) -> str | None:
    """The beginning of the rule of a column, up to the rows that it comes from."""
    if how is None or plain(how) not in MEASURES:
        return summaries.told(column, how) if how and column else None
    if how == "days_since":
        unit = "days" if link.time.dates else link.recipe["known_by"]
        return f"{unit} since the last row, from"
    if plain(how) == "share":
        return f"share of {_label(how) or 'yes'} of {column} in"
    if how == "slope":
        per = "day" if link.by_dates() else f"1 of {link.recipe['dated'] or link.recipe['order']}"
        return f"slope of {column} (its change per {per}, by a straight line) in"
    if how == "change":
        return f"last value minus the one before of {column} in"
    if how == "first_to_last":
        return f"last value minus the first one of {column} in"
    if how == "average_of":
        return f"average of {column} over the last {link.recipe['average_of']} of"
    return f"first value of {column} in"


def sentence(link: _Link) -> str:
    """What each row gets from the earlier rows of its own table, and how many have none."""
    left, on = link.facts["left"], in_time.listed([a for a, _ in link.recipe["on"]] or ["time"])
    pairs = link.recipe["on"] or []
    same = f" with the same {on}" if pairs else ""
    if any(a != b for a, b in pairs):  # such as the payments that came in before one went out
        same = f" whose {in_time.listed([f'{b} is their {a}' for a, b in pairs])}"
    back = link.recipe["back"]
    within = f" in the {in_time.in_words(back, link.time.dates)} before" if back is not None else ""
    out = f"{left['matched']:,} of the {in_time.counted(left['rows'])} of {link.base} get figures from earlier rows{same}{within}."
    first = "have none" if back is not None or link.recipe["delay"] else "come first"
    why = [
        (left["early"], first),
        (left["alone"], f"have no row{same}"),
        (left["blank"], f"have no {on}"),
        (left["undated"], f"have no {link.recipe['known_by']}"),
    ]
    if why := [f"{n:,} {text}" for n, text in why if n]:
        stay = "stay blank" if link.recipe["keep"] == "all" else "are left out"
        out += f" The others {stay}: {in_time.listed(why)}."
    return out


def notes(link: _Link) -> list[str]:
    out, k = [], link.recipe.get("average_of")
    if told := [c for c in link.recipe["measures"] or {} if c in link.answers]:
        out.append(
            f"The new columns hold earlier values of {in_time.few(told)}. A model may only learn from them when the last "
            f"rows by {link.recipe['dated']} are the test rows, or when all rows with the same "
            f"{in_time.listed([a for a, _ in link.recipe['on']])} stay together."
        )
    asked = {plain(m) for wanted in (link.recipe["measures"] or {}).values() for m in wanted}
    if (most := link.facts["right"]["most"]) >= MANY and (slow := [m for m in SLOW if m in asked]):
        out.append(
            f"There are up to {most:,} rows with the same {in_time.listed([a for a, _ in link.recipe['on']] or ['time'])}. "
            f"For each of them, {in_time.listed([m.replace('_', ' ') for m in slow])} "
            f"{'looks' if len(slow) == 1 else 'look'} through all earlier ones, so saving can take a minute or more."
        )
    if not k or not (fewer := link.time.facts.get("fewer")):
        return out
    return [
        *out,
        f"{in_time.counted(fewer)} of {link.base} {'has' if fewer == 1 else 'have'} fewer than {k} rows before "
        f"{'it' if fewer == 1 else 'them'}. There, the average is over those that there are.",
    ]
