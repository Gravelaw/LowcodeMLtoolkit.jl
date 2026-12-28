"""Figures from what came before a row: the first value, the slope, the change, the average of the last few, the days
since the last one, and the share of a label. And the earlier rows of the same table, such as the visits before this one
of the same patient.

`combine.py` puts these into its query. A table that is added to itself goes through the same query as any other
summary of the time before each row, so a row never finds itself, nor another one of the same moment.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import polars as pl

from . import data, in_time, store_files
from .portable import PipelineError
from .portable_sources import EARLIER
from .store_files import quoted

if TYPE_CHECKING:
    from .combine import _Link
    from .project import Store

MEASURES = ("first", "share", "slope", "change", "average_of", "days_since")
DATED = ("first", "slope", "change", "average_of", "days_since")  # they need to know when each row was
USUAL_AVERAGE = 3


def plain(measure: str) -> str:
    """share for "share=late", the share of one label."""
    return "share" if measure.startswith("share=") else measure


def _label(measure: str) -> str:
    return measure.partition("=")[2]


def name_of(column: str, measure: str, recipe: dict) -> str:
    if measure == "days_since":
        return "days_since_last"
    if measure == "average_of":
        return f"average_of_last_{recipe.get('average_of') or USUAL_AVERAGE}_{column}"
    if plain(measure) == "share" and _label(measure):
        return f"share_{_label(measure)}_{column}"
    return f"{measure}_{column}"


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
    text = link.right[column] == "text"
    for measure in wanted:
        if plain(measure) == "share" and bool(_label(measure)) != text:
            raise PipelineError(
                f"Say whose share of {column} it is, such as share=late."
                if text
                else f"{column} is yes or no, and share is that of yes. Leave out the label."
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


# ---- pieces of the query


def once_more(table: str) -> str:
    """The table a second time. The name says which of the two holds the earlier rows, see `originals.py`."""
    return f"{quoted(table)} AS {quoted(EARLIER)}"


def figure(link: _Link, column: str, measure: str, alias: str, over: str) -> str:
    """One of these measures over a group, or over a window."""
    value, there = f"{alias}{quoted(column)}", f"{alias}{quoted(column)} IS NOT NULL"
    then, order = f"{alias}{in_time.THEN}", f"({alias}{in_time.THEN}, {alias}{in_time.NR})"
    if measure == "first":
        return f"arg_min({value}, {order}){over}"
    if measure == "days_since":  # `InTime.since` takes it from the moment of the row
        return f"max({then}){over}"
    if plain(measure) == "share":
        is_it = f"{value} = {_text(_label(measure))}" if _label(measure) else value
        return f"avg(CASE WHEN {there} THEN CAST({is_it} AS INTEGER) END){over}"
    if measure == "change":
        value = f"CAST({value} AS BIGINT)" if column in link.other.whole else value
        last = f"arg_max({value}, {order}, 2) FILTER ({there}){over}"
        return f"({last})[1] - ({last})[2]"
    if measure == "average_of":
        value = f"CAST({value} AS INTEGER)" if link.right[column] == "yes/no" else value
        rows = f"arg_max(struct_pack(v := {value}), {order}, {link.recipe['average_of']}) FILTER ({then} IS NOT NULL)"
        return f"list_avg([r.v for r in ({rows}{over})])"
    at = f"epoch({then}) / 86400" if link.time.dates else then
    low, high = (f"{f}({at}) FILTER ({there}){over}" for f in ("min", "max"))
    return f"CASE WHEN {low} < {high} THEN regr_slope({value}, {at}){over} END"  # one moment has no slope


def _text(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


# ---- in words


def told(column: str | None, how: str | None, link: _Link) -> str | None:
    """The beginning of the rule of a column, up to the rows that it comes from."""
    if how is None or plain(how) not in MEASURES:
        return None
    if how == "days_since":
        unit = "days" if link.time.dates else link.recipe["known_by"]
        return f"{unit} since the last row, from"
    if plain(how) == "share":
        return f"share of {_label(how) or 'yes'} of {column} in"
    if how == "slope":
        per = "day" if link.time.dates else f"1 of {link.recipe['dated']}"
        return f"slope of {column} (its change per {per}, by a straight line) in"
    if how == "change":
        return f"last value minus the one before of {column} in"
    if how == "average_of":
        return f"average of {column} over the last {link.recipe['average_of']} of"
    return f"first value of {column} in"


def sentence(link: _Link) -> str:
    """What each row gets from the earlier rows of its own table, and how many have none."""
    left, on = link.facts["left"], in_time.listed([a for a, _ in link.recipe["on"]] or ["time"])
    same = f" with the same {on}" if link.recipe["on"] else ""
    back = link.recipe["back"]
    within = f" in the {in_time.in_words(back, link.time.dates)} before" if back is not None else ""
    out = f"{left['matched']:,} of the {in_time.counted(left['rows'])} of {link.base} get figures from earlier rows{same}{within}."
    first = "have none" if back is not None or link.recipe["delay"] else "come first"
    why = [
        (left["early"], first),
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
    if not k or not (fewer := link.time.facts.get("fewer")):
        return out
    return [
        *out,
        f"{in_time.counted(fewer)} of {link.base} {'has' if fewer == 1 else 'have'} fewer than {k} rows before "
        f"{'it' if fewer == 1 else 'them'}. There, the average is over those that there are.",
    ]


# ---- before a model learns


def check_split(store: Store, table: str, by_role: dict[str, str], strategy: str) -> None:
    """Earlier answers are inputs that hold the answers of other rows. With test rows from anywhere, those of test rows
    would reach the rows to learn from."""
    from .origin import Origins  # it reads runs, which are made with this

    known = Origins(store).of(table)
    if by_role["target"] not in known:
        return
    target, unused = known[by_role["target"]], {"ignore", "id", "target", "event", "weight"}
    itself = target.reads - target.sources
    roles = store.table_entry(table)["roles"]
    found = [c for c, trail in known.items() if trail.earlier & itself and roles.get(c) not in unused]
    if strategy == "horizon":
        ahead = [c for c, trail in known.items() if roles.get(c) == "ahead" and (trail.earlier or c in found)]
        if ahead:
            one = len(ahead) == 1
            raise PipelineError(
                f"{in_time.few(ahead)} {'comes' if one else 'come'} from earlier rows, so nobody knows "
                f"{'it' if one else 'them'} for the whole time ahead. Give {'it' if one else 'them'} the use 'until_now' "
                "(known only afterwards).",
                "past_answers",
            )
        return
    if (
        not found
        or (strategy == "time" and _same_order(store, table, by_role["time"]))
        or (strategy == "group" and _stays_inside(store, table, by_role["group"]))
    ):
        return
    one = len(found) == 1
    raise PipelineError(
        f"{in_time.few(found)} {'holds' if one else 'hold'} earlier values of {by_role['target']}. With these test rows, "
        f"their answers would reach the rows to learn from through {'it' if one else 'them'}. Set the last rows aside "
        f"instead (give the date that says which rows came earlier the use Time), keep all rows of one person or shop together (the use Group), or give "
        f"{'it' if one else 'them'} the use Not used.",
        "past_answers",
    )


def _own_links(store: Store, table: str) -> tuple[list[dict], dict[str, str]]:
    """How a table was combined with its own earlier rows, and the names that the columns of the first table have now."""
    meta = data.table_meta(store, table)
    if copied := meta["source"].get("copied"):
        return (
            _own_links(store, copied["table"]) if copied["table"] in store.manifest()["tables"] else ([], {})
        )
    recipe, made = meta["options"].get("combine") or {}, meta["source"].get("made") or {}
    links = [x for x in recipe.get("links", [recipe]) if x.get("tables") == [recipe.get("base")]]
    called = data.names_now(store, table)
    now = {m["from"][0][1]: called.get(c, c) for c, m in made.items() if len(m["from"]) == 1 and not m["how"]}
    return links, now


def _same_order(store: Store, table: str, time: str) -> bool:
    """Whether the rows are split by the date that said which rows came earlier."""
    links, now = _own_links(store, table)
    return all(now.get(link["dated"]) == time for link in links)


def _stays_inside(store: Store, table: str, group: str) -> bool:
    """Whether every row found its earlier rows in its own group, so that no answer leaves it."""
    links, now = _own_links(store, table)
    rows = store_files.scan(data.view_path(store, table))
    there = rows.collect_schema()
    for link in links:
        on = [now.get(a) for a, _ in link["on"]]
        if not on or None in on or not {*on, group} <= {*there}:
            return False
        if group in on:
            continue
        of_one = (
            rows.select(*on, group)
            .drop_nulls(on)
            .group_by(on)
            .agg(pl.col(group).n_unique().alias("__groups"))
        )
        if of_one.select((pl.col("__groups") > 1).any()).collect(engine="streaming").item():
            return False
    return bool(links)
