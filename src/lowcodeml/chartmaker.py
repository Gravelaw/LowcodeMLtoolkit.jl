"""The chart builder: columns go in, a fitting chart comes out. A saved chart is its table and its settings.

Numbers are never saved, so a chart that is opened again shows the table as it is now.
"""

from __future__ import annotations

import datetime
import random
import re
import uuid
from typing import Any

import polars as pl

from . import amounts, borders, chartnotes, charts, cluster, codes, explore, shapes
from . import data as tables
from .chartkinds import DATE, KINDS, LABEL, NUMBER, chart_kinds, find_kind, fitting
from .portable import ROW, PipelineError, rename_in_formula
from .project import Store, file_lock, now, read_json, write_json
from .stats import show

RULES = 2  # raise it when the rules below suggest another kind for the same columns
MANY_ROWS = 20_000  # from here on points hide each other
MANY_LABELS = 6
FEW_NUMBERS = 12  # whole numbers with so few different values are codes, such as a phase or a grade
# What can be drawn of a yes or no: its share.
YES_NO = (
    "bars",
    "line",
    "averages",
    "beside",
    "stacked",
    "share",
    "heatmap",
    "slope",
    "gaps",
    "lollipop",
    "map",
)
SAID = {
    "sum": "total",
    "mean": "average",
    "median": "median",
    "min": "lowest value",
    "max": "highest value",
    "unique": "number of different values",
}
SETTINGS = (
    "kind",
    "across",
    "up",
    "also",
    "colour",
    "panels",
    "summary",
    "where",
    "columns",
    "options",
    "notes",
)
MAPS = ("together", "groups", "matrix")  # they take a list of columns
MOST = 30
ORDERED = (
    "bars",
    "beside",
    "stacked",
    "share",
    "box",
    "steps",
    "strip",
    "swarm",
    "averages",
    "gaps",
    "lollipop",
    "lean",
)  # they take `order` and `groups`
PANELS = 12
# Kinds whose panels can be compared. The labels of the others would stand in another order in each panel.
IN_PANELS = (
    "line", "bars", "beside", "stacked", "share", "histogram", "curve", "cumulative", "box", "averages", "scatter",
    "trend", "smooth", "distance", "density", "hexagons", "contours",
)  # fmt: skip
OPTIONS: dict[str, tuple[str, ...]] = {
    "histogram": ("bars", "height"),
    "averages": ("shows", "order", "groups"),
    "together": ("method",),
    "area": ("parts",),
    "calendar": ("week",),
    "lean": ("middle", "order", "groups"),
    "map": ("borders", "names_in", "classes"),
    "curve": ("smoothing",),
    "violin": ("smoothing", "order", "groups"),
    "ridges": ("smoothing", "order", "groups"),
} | {kind: ("order", "groups") for kind in ORDERED if kind not in ("averages", "lean")}
# Kinds with a place for each label, so that a category of the list without rows can have one too.
WITH_PLACES = ("bars", "beside", "stacked", "share", "box", "averages")
OPTIONS |= {kind: (*OPTIONS[kind], "without_rows") for kind in WITH_PLACES}
OPTIONS["gaps"] = (*OPTIONS["gaps"], "dots")
LOOKS, LONGEST = 50, 80  # entries of a legend that can be kept, and letters of a name

__all__ = ["chart", "chart_kinds", "delete_chart", "find_kind", "open_chart", "save_chart", "saved_charts"]


def _holds(lf: pl.LazyFrame, schema: pl.Schema, column: str) -> str:
    """What a column holds for a chart: a date, a number or labels."""
    if column not in schema:
        name, _, period = column.rpartition(":")
        if explore.part_of(column, schema):
            return LABEL
        if name in schema and (period in explore.PERIODS or period == "fit"):
            if not schema[name].is_temporal():
                raise PipelineError(f"'{name}' is not a date, so it cannot be grouped by {period}.")
            return DATE
        raise PipelineError(f"No column named '{column}'.", "column_missing")
    dtype = schema[column]
    if dtype.is_temporal():
        return DATE
    if not dtype.is_numeric():
        return LABEL
    if dtype.is_integer():
        few = lf.select(pl.col(column).drop_nulls().unique().head(FEW_NUMBERS + 1).len()).collect().item()
        return LABEL if few <= FEW_NUMBERS else NUMBER
    return NUMBER


_COURSE = re.compile(
    r"(^|[^a-z])(visit|week|month|day|cycle|wave|stage|year|hour|time|step|round)s?([^a-z]|$)", re.I
)


def _in_steps(store: Store, table: str, schema: pl.Schema, column: str) -> bool:
    """Whether whole numbers have an order, such as visits or a grade, so that a line may join them."""
    if entry := codes.codes_of(store, table).get(column):
        return entry["kind"] == "steps"
    return column in schema and schema[column].is_integer() and _goes_on(store, table, column)


def _goes_on(store: Store, table: str, column: str) -> bool:
    """Whether the steps follow each other in time, by the name of the column or its use."""
    return store.table_entry(table)["roles"].get(column) == "time" or bool(_COURSE.search(column))


def _another_number(store: Store, table: str, schema: pl.Schema, taken: tuple) -> str | None:
    """The first number that could be the size of a bubble or the second of two dots."""
    roles = store.table_entry(table)["roles"]
    for name, dtype in schema.items():
        plain = name not in taken and name != ROW and roles.get(name) not in ("id", "ignore", "weight")
        if plain and dtype.is_numeric() and not tables.names_rows(name):
            return name
    return None


def _suggest(lf: pl.LazyFrame, s: dict, holds: dict, kinds: list[str]) -> str:
    across, up, colour = holds["across"], holds["up"], holds["colour"]
    if s["also"] and (fits := next((k for k in ("bubbles", "gaps") if k in kinds), None)):
        return fits
    if across == LABEL and colour:
        lf = explore.with_parts(lf, [s["across"], s["colour"]])
        sizes = lf.select(
            pl.col(s["across"]).n_unique().alias("a"), pl.col(s["colour"]).n_unique().alias("b")
        )
        if kinds[0] == "line":
            return "line"
        return "heatmap" if min(sizes.collect().row(0)) > MANY_LABELS else "beside"
    if across == LABEL and up == NUMBER:
        return "bars" if s["summary"] else "box"
    if across == NUMBER and up and "density" in kinds:
        rows = lf.select(pl.all_horizontal(pl.col(s["across"], s["up"]).is_not_null()).sum()).collect().item()
        return "density" if rows >= MANY_ROWS else "scatter"
    return kinds[0]


def _checked_dots(dots: Any) -> list:
    if not isinstance(dots, list | tuple) or len(dots) != 2 or len({str(d) for d in dots}) != 2:
        raise PipelineError("dots must name two different values of the colour column.", "usage")
    return list(dots)


def _checked_legend(legend: Any) -> dict[str, dict[str, str]]:
    """Colours and names that somebody gave to the groups of a chart: `{"new": {"colour": "#0072b2", "name": "New"}}`."""
    if not isinstance(legend, dict) or len(legend) > LOOKS:
        raise PipelineError(f"legend must name up to {LOOKS} groups, each with a colour or a name.", "usage")
    out = {}
    for group, look in legend.items():
        if not isinstance(look, dict) or set(look) - {"colour", "name"}:
            raise PipelineError(f"'{group}' in the legend can have a colour and a name.", "usage")
        colour, name = look.get("colour"), look.get("name")
        if colour and not (isinstance(colour, str) and re.fullmatch(r"#[0-9a-fA-F]{6}", colour)):
            raise PipelineError(f"The colour of '{group}' must look like #0072b2.", "usage")
        if name and not (isinstance(name, str) and len(name) <= LONGEST):
            raise PipelineError(f"The name of '{group}' can have up to {LONGEST} letters.", "usage")
        if kept := {k: v for k, v in (("colour", colour), ("name", name)) if v}:
            out[str(group)] = kept
    return out


def chart(
    store: Store,
    table: str,
    across: str | None = None,
    up: str | None = None,
    colour: str | None = None,
    summary: str | None = None,
    *,
    kind: str | None = None,
    where: str | None = None,
    columns: list[str] | None = None,
    options: dict[str, Any] | None = None,
    also: str | None = None,
    panels: str | None = None,
    notes: list[dict] | None = None,
    loose: bool = False,
) -> dict:
    """The chart that fits these columns, or one of the `kind` you name, as numbers and a sentence.

    `across` is a label, a number, or a date with a period such as `signup:month`. `up` is a number; without it rows
    are counted. `summary` (sum, mean, median, min, max, unique) makes one figure per group. `colour` splits by a
    label. `also` is a second number: the size of a bubble, or the other one of two dots. `panels` draws the same
    chart again for each of up to 12 values of a label, all with the same axes. `notes` are texts at places of
    the axes, `{"text", "x", "y", "x_to", "y_to"}` or `{"text", "mark"}`: see chartnotes.py. With `loose`, a kind that does not
    fit gives way to the suggested one instead of being refused.
    The answer has `settings`, which draw the same chart again, and `result`, the numbers of that kind.
    """
    by_title = {k.title.casefold(): key for key, k in KINDS.items()}
    kind = by_title.get(kind.casefold(), kind) if kind else kind
    if kind is not None and kind not in KINDS:
        found = find_kind(kind)
        hint = f" {found[0]['title']}: {found[0]['why']}" if found else f" Use one of: {', '.join(KINDS)}."
        raise PipelineError(f"There is no kind '{kind}'.{hint}")
    if summary not in (None, *(k for k in explore.AGGREGATES if k != "rows")):
        raise PipelineError(f"Unknown summary '{summary}'. Use one of: {', '.join(explore.AGGREGATES)}.")
    options = {k: v for k, v in (options or {}).items() if v is not None}
    known = sorted({"axes", "legend", *(name for names in OPTIONS.values() for name in names)})
    if unknown := [k for k in options if k not in known]:
        raise PipelineError(f"Unknown option '{unknown[0]}'. Use one of: {', '.join(known)}.", "usage")
    axes = options.pop("axes", "same")
    if axes not in ("same", "own"):
        raise PipelineError("axes must be same or own.")
    legend = _checked_legend(options.pop("legend", {}))
    if "dots" in options:
        options["dots"] = _checked_dots(options["dots"])
    notes = chartnotes.checked(notes) if notes else None
    s = {"across": across, "up": up, "colour": colour, "summary": summary if up else None, "also": also}
    lf, _ = explore.filtered(store, table, where)
    schema = lf.collect_schema()
    maps = kind in MAPS
    if not maps and across is None:
        if up is None:
            raise PipelineError("Choose a column to draw.", "column_missing")
        s |= {"across": up, "up": None, "summary": None}
    if maps:
        panels = None
    if panels:
        if panels not in schema or _holds(lf, schema, panels) != LABEL:
            raise PipelineError(f"'{panels}' is not a label of this table, so it cannot make panels.")
        if panels in s.values() or panels == (across or "").rpartition(":")[0]:
            raise PipelineError("Choose another column for the panels than those of the chart.")
    holds = {k: _holds(lf, schema, s[k]) if s[k] and not maps else None for k in ("across", "up", "colour")}
    if holds["across"] == DATE and s["across"] in schema:
        s["across"] += ":fit"
    if s["up"] and not maps:
        if not (
            schema[s["up"]].is_numeric()
            or schema[s["up"]] == pl.Boolean
            or summary in ("min", "max", "unique")
        ):
            raise PipelineError(f"'{s['up']}' is not a number, so it cannot be drawn upwards.")
        holds["up"] = NUMBER
    if s["also"] and not maps:
        if s["also"] not in schema or not schema[s["also"]].is_numeric():
            raise PipelineError(f"'{s['also']}' is not a number of this table. Choose a number.")
        if not s["up"] or s["also"] in (s["across"], s["up"]):
            raise PipelineError("The second number needs another one beside it, under Up.")
    if not maps and s["colour"] and s["colour"] in (s["across"], s["up"]):
        raise PipelineError("Choose another column for the colours.")
    if not maps and s["across"] == s["up"]:
        raise PipelineError("Choose two different columns.")
    if holds["colour"] == DATE:
        raise PipelineError("Colours are for labels. Put the date across.")
    other = None
    if holds["up"] == NUMBER and not s["also"]:
        other = _another_number(store, table, schema, (s["across"], s["up"]))
    yes_no = bool(s["up"]) and schema.get(s["up"]) == pl.Boolean
    if holds["across"] == NUMBER and s["up"] and (summary or yes_no):
        holds["across"] = LABEL  # one figure for each number, such as an average per age
    if kind == "map" and holds["across"] == NUMBER:
        holds["across"] = LABEL  # places often go by number, such as 0301
    if holds["across"] == DATE and s["up"] and not summary:
        s["summary"] = "mean"
    if holds["across"] == LABEL and s["up"] and (s["colour"] or yes_no) and not summary:
        s["summary"] = "mean"
    kinds = fitting(holds["across"], holds["up"], "label" if s["colour"] else None, s["summary"])
    if (
        kinds
        and holds["across"] == LABEL
        and schema.get(s["across"], pl.String()).is_numeric()
        and not s["up"]
        and not s["colour"]
    ):
        kinds.append("histogram")  # few whole numbers: labels, or a number after all
    if holds["across"] == LABEL and _in_steps(store, table, schema, s["across"]):
        # A course over visits reads best as a line. Without a figure for each visit, their spread comes first.
        course = s["up"] and s["summary"] and s["colour"] and _goes_on(store, table, s["across"])
        kinds = ["line", *kinds] if course else [*kinds, "line"]
    if kinds and holds["across"] == LABEL and not s["colour"] and (kind == "map" or borders.borders(store)):
        kinds.append("map")
    if yes_no:
        kinds = [k for k in kinds if k in YES_NO]
        kinds = kinds if s["colour"] else [k for k in kinds if k != "gaps"]
    if "lean" in kinds and kind != "lean":  # a scale has few answers, and one with 20 labels is none
        answers = explore.with_parts(lf, [s["colour"]]).select(pl.col(s["colour"]).drop_nulls().n_unique())
        if not 2 <= answers.collect().item() <= amounts.ANSWERS:
            kinds.remove("lean")
    if panels:
        if kind and kind not in IN_PANELS and not loose:
            raise PipelineError(f"{KINDS[kind].title}: this cannot be drawn in panels. Use another kind.")
        kinds = [k for k in kinds if k in IN_PANELS]
        if not kinds:
            raise PipelineError("These columns cannot be drawn in panels.")
    if not (s["also"] or other):  # nothing for the size of a bubble or for a second dot
        kinds = [k for k in kinds if k != "bubbles" and (k != "gaps" or s["colour"])]
    suggested = None if maps else _suggest(lf, s, holds, kinds)
    if suggested not in kinds and kinds:
        suggested = kinds[0]
    if kind and not maps and kind not in kinds:
        if not loose:
            raise PipelineError(f"{KINDS[kind].title}: this needs {KINDS[kind].needs}.")
        kind = None
    chosen = kind or suggested
    if chosen in ("box", "steps", *shapes.LANES):
        s["summary"] = None
    if chosen == "bubbles" or (chosen == "gaps" and not s["colour"]):
        s["also"] = s["also"] or other
    else:
        s["also"] = None
    one_each = ("line", "bars", "lollipop", "slope", "gaps", "calendar", "map")
    if chosen == "averages" or (chosen in one_each and s["up"] and not s["summary"]):
        s["summary"] = "mean"
    kept = {k: options[k] for k in OPTIONS.get(chosen, ()) if k in options}
    if not s["colour"]:
        kept.pop("dots", None)  # the two dots are two numbers, or there is one
    order, most = _arrangement(kept)
    result = _draw(store, table, chosen, s, where, columns, kept, turn=kind is None)
    if chosen == "map":  # a file of borders that is added later never changes this chart
        kept |= {"borders": result["borders"], "names_in": result["names_in"]}
    if chosen in WITH_PLACES:
        _without_rows(store, table, where, chosen, result, kept.get("without_rows"))
    _arrange(result, order, most)
    result.setdefault("notes", [])
    if panels:
        result |= _panels(store, table, lf, panels, chosen, s, where, kept, result)
        if axes == "own":
            kept["axes"] = axes
            result["notes"].insert(0, "Each panel has axes of its own, so compare shapes and not lengths.")
    if legend:
        kept["legend"] = {codes.name_now(store, table, s["colour"], k): v for k, v in legend.items()}
    if "sentence" not in result:
        result["sentence"] = _sentence(chosen, result)
    for item in (s["across"], s["colour"]):
        if part := explore.part_of(item, schema):
            words = f"{part} of {item.rpartition(':')[0]}"
            result["sentence"] = result["sentence"].replace(item, words)
            result["notes"] = [n.replace(item, words) for n in result.get("notes", [])]
    if s["summary"] in ("sum", "mean", "median") and s["up"] and tables.names_rows(s["up"]):
        about = f"{s['up']} seems to name the rows, so its {SAID[s['summary']]} says nothing."
        result["notes"] = [about, *result.get("notes", [])]
    if chosen == "beside":  # the label with few values got the colours
        s |= {"across": result["by"], "colour": result["split"]}
    if holds["across"] == DATE and "by" in result:
        s["across"] = result["by"][0] if isinstance(result["by"], list) else result["by"]
    settings = {"kind": chosen, **s, "panels": panels, "where": where}
    settings |= {"columns": columns if maps else None, "options": kept, "notes": notes}
    return {
        "table": table,
        "kind": chosen,
        "title": KINDS[chosen].title,
        "suggested": suggested,
        "unused": [k for k in options if k not in kept],
        "unnamed": [] if maps else _unnamed(store, table, schema, [across, s["colour"], panels], holds),
        "kinds": {k: KINDS[k].title for k in kinds},
        "settings": {"rules": RULES} | {k: v for k, v in settings.items() if v not in (None, {})},
        "made_from": tables.fingerprint(store, table),
        "result": result,
    }


def with_unused(drawn: dict) -> dict:
    """The same chart with a note on options that its kind does not have, and on notes whose place is gone. Not for the page: there the settings of
    other kinds stay on purpose, for when somebody changes the kind back."""
    drawn["result"].pop("choices", None)  # only the lists on the page need them
    if drawn["unused"]:
        names = " and ".join(drawn["unused"])
        drawn["result"]["notes"].append(
            f"Not used: {names}. A chart of the kind {drawn['kind']} has no such option."
        )
    drawn["result"]["notes"] += chartnotes.lost(drawn["settings"].get("notes") or [], drawn["result"])
    return drawn


def _unnamed(store: Store, table: str, schema: pl.Schema, items: list[str | None], holds: dict) -> list[str]:
    """Columns whose numbers stand as labels in this chart and have no names yet."""
    known = codes.codes_of(store, table)
    return [
        c
        for c in dict.fromkeys(items)
        if c in schema
        and schema[c].is_integer()
        and c not in known
        and not tables.names_rows(c)
        and not _COURSE.search(c)  # visit 3 is a name already
        and (c != items[0] or holds["across"] == LABEL)
    ]


def _thin(kind: str, result: dict, most: int) -> bool:
    """Of the rows that a panel draws one by one, keep at most `most`, chosen at random. Say whether any went."""
    single = kind in ("scatter", "trend", "smooth", "distance")
    holders = [result] if single else result["groups"] if kind == "box" else []
    before = sum(len(one["points"]) for one in holders)
    if before <= most:
        return False
    for one in holders:
        keep, pick = max(1, most * len(one["points"]) // before), random.Random(0)
        held = one["points"]
        one["points"] = [held[i] for i in sorted(pick.sample(range(len(held)), min(keep, len(held))))]
    if single:
        result["note"] = f"{len(result['points']):,} of {result['usable']:,} points drawn"
    return True


def _panels(
    store: Store,
    table: str,
    lf: pl.LazyFrame,
    panels: str,
    kind: str,
    s: dict,
    where: str | None,
    options: dict,
    whole: dict,
) -> dict:
    """The same chart for the largest groups of `panels`. What the whole table shows decides which labels are drawn and
    in which order, so that the same place means the same in every panel."""
    from .dashboards import condition

    known = codes.codes_of(store, table)
    lf, _ = explore.groups_of(store, table, lf, {"note": ""}, [panels], s["up"])
    sizes = lf.group_by(panels).agg(n=pl.len()).collect(engine="streaming")
    ranked = sizes.sort(["n", panels], descending=[True, False], nulls_last=True)
    shown = ranked.head(PANELS)
    if explore.has_order(shown.schema[panels]) and known.get(panels, {}).get("kind") != "labels":
        shown = shown.sort(panels, nulls_last=True)
    names = charts._names(codes.named(shown.lazy(), known, [panels]).collect()[panels])
    limits = [f"({where})"] if where else []
    drawn_labels = _colours(whole, kind)
    if s["colour"] and drawn_labels is not None:
        if kind in ("stacked", "share") and whole["rest"]:
            raise PipelineError(
                f"In panels a stack needs a colour with at most {charts.SERIES} values, and {s['colour']} has more."
            )
        if explore.part_of(s["colour"], lf.collect_schema()) is None:
            limits.append(f"({condition(lf, {'column': s['colour'], 'values': drawn_labels}, known)})")
    across = whole["by"][0] if isinstance(whole.get("by"), list) else s["across"]
    # Beside each other the label with few values may have got the colours. The panels keep that.
    own = s | ({"across": whole["by"], "colour": whole["split"]} if kind == "beside" else {"across": across})
    out, empty = [], []
    for name, rows in zip(names, shown["n"], strict=True):
        only = " and ".join([*limits, f"({condition(lf, {'column': panels, 'values': [name]}, known)})"])
        try:
            one = _draw(store, table, kind, own, only, None, options, turn=False, like=whole)
        except PipelineError as error:
            if error.code != "empty":
                raise
            empty.append(name)
            continue
        said = one["sentence"] if "sentence" in one else _sentence(kind, one)
        _same_places(one, whole, kind)
        for part in ("doubt", "sentence"):
            one.pop(part, None)
        out.append({"name": name, "rows": rows, "sentence": said, "result": one})
    if not out:
        raise PipelineError(f"No value of {panels} has rows to draw.", "empty")
    each = charts.MARKS // len(out)
    thinned = [_thin(kind, one["result"], each) for one in out]
    if "most" in whole and kind in (
        "density",
        "hexagons",
    ):  # one strength of colour for the same number of rows
        fullest = max(one["result"]["most"] for one in out)
        for one in out:
            one["result"]["fullest"] = fullest
    notes = list(whole["notes"])
    if ranked.height > PANELS:
        notes.append(f"Drawn are the {PANELS} largest of {ranked.height:,} values of {panels}.")
    if drawn_labels and (whole.get("left_out_count") or whole.get("rest")):
        notes.append(f"The panels show {', '.join(drawn_labels)} of {s['colour']}.")
    if any(thinned):
        notes.append(f"Each panel draws at most {each:,} single rows, chosen at random.")
    if empty:
        notes.append(f"Nothing to draw for {panels} = {', '.join(empty)}.")
    return {"panels": out, "panels_of": panels, "notes": notes}


def _colours(whole: dict, kind: str) -> list[str] | None:
    """The labels that have a colour in the chart of all rows, as they are named there."""
    if kind == "line":
        return [_named(one["name"]) for one in whole["lines"]] if "lines" in whole else None
    if "series" in whole:
        return [n for n in whole["series"] if n != charts.REST]
    if kind in ("histogram", "curve", "cumulative") and whole.get("by"):
        return [g["name"] for g in whole["groups"]]
    return None


def _named(value: Any) -> str:
    return (
        {True: "yes", False: "no", None: charts.BLANK}.get(value, str(value))
        if not isinstance(value, float)
        else show(value)
    )


def _same_places(one: dict, whole: dict, kind: str) -> None:
    """Give a panel the periods or labels of the whole chart, also those without rows."""
    if kind == "line":
        one["places"], one["unfinished"] = whole["places"], whole["unfinished"]
        if "lines" in whole:
            known = {_named(line["name"]): line for line in one.get("lines", [])}
            one["lines"] = [known.get(_named(w["name"]), w | {"rows": []}) for w in whole["lines"]]
            one["left_out"], one["left_out_count"] = [], 0
        return
    if kind in ("histogram", "curve", "cumulative"):  # a group keeps its colour
        if whole.get("by"):
            known = {g["name"]: g for g in one["groups"]}
            empty = {"rows": 0, "points": [], "marks": [], "counts": [0] * len(one.get("counts", []))}
            one["groups"] = [known.get(g["name"], empty | {"name": g["name"]}) for g in whole["groups"]]
        return
    if kind == "bars":
        if whole.get("ordered_by_time") or whole.get("ordered_by_number"):
            return
        [by], counts = whole["by"], one["measure"] == "rows"
        known = {row[by]: row for row in one["rows"]}
        none = {k: None for k in whole["rows"][0]} | {"rows": 0} | ({one["measure"]: 0} if counts else {})
        one["rows"] = [known.get(row[by], none | {by: row[by]}) for row in whole["rows"][:MOST]]
        return
    if (
        kind in ("beside", "stacked", "share", "box", "averages")
        and whole.get("by")
        and not whole.get("timed")
    ):
        if (
            "series" in one
        ):  # the colours in the order of the whole chart, also those this group does not have
            wanted = [n for n in whole["series"] if n != charts.REST]
            held = [one["series"].index(n) if n in one["series"] else None for n in wanted]
            for group in one["groups"]:
                for part in ("values", "rows"):
                    lost = 0 if part == "rows" else None
                    group[part] = [lost if i is None else group[part][i] for i in held]
            one["series"] = wanted
        known = {g["name"]: g for g in one["groups"]}
        count = len(one.get("series", []))
        none = _no_rows(kind, count)
        one["groups"] = [known.get(g["name"], none | {"name": g["name"]}) for g in whole["groups"]]


def _no_rows(kind: str, series: int) -> dict:
    """What a group without rows holds: 0 where rows are counted, nothing where a figure needs one."""
    return {
        "box": charts._NO_ROWS,
        "averages": {"start": None, "rows": 0, **dict.fromkeys(("mean", "sd", "low", "high"))},
    }.get(kind, {"values": [None] * series, "rows": [0] * series, "total": 0})


def _without_rows(
    store: Store, table: str, where: str | None, kind: str, result: dict, show_them: bool | None
) -> None:
    """Say which categories of the list have no row here, and give them a place when that is asked. They count 0, and an
    average of none stays empty."""
    if show_them not in (None, True, False):
        raise PipelineError("without_rows must be true or false.", "usage")
    column = result.get("by")
    column = column[0] if isinstance(column, list) and len(column) == 1 else column
    entry = codes.codes_of(store, table).get(column) if isinstance(column, str) else None
    if not entry:
        return
    named, _ = explore.filtered(store, table, where, names=[column])
    if not (found := codes.not_there(entry, named, column)):
        return
    order = {name: i for i, name in enumerate(found.pop("order"))}
    result["absent"] = found
    if not show_them:
        return
    if "sentence" not in result:
        result["sentence"] = _sentence(kind, result)
    result.setdefault("notes", []).append(
        f"Without rows: {', '.join(found['names'][:12])}{' and more' if len(found['names']) > 12 else ''}. "
        f"{'They count 0' if kind != 'averages' and kind != 'box' else 'They have no figure'}."
    )
    if kind == "bars":
        result["rows"] += explore.none_of(found["names"], column, result["measure"], result["columns"])
        if result["ordered_by_number"]:
            result["rows"].sort(key=lambda r: order.get(r[column], len(order)))
        return
    none = _no_rows(kind, len(result.get("series", [])))
    result["groups"] += [none | {"name": name} for name in found["names"]]
    if entry["kind"] in ("steps", "yes_no"):
        result["groups"].sort(key=lambda g: order.get(g["name"], len(order)))


def _arrangement(options: dict) -> tuple[str, int]:
    order, most = options.get("order") or "size", options.get("groups", MOST)
    if order not in ("size", "name"):
        raise PipelineError("order must be size or name.")
    if not isinstance(most, int) or not 1 <= most <= MOST:
        raise PipelineError(f"A chart can show 1 to {MOST} groups. The table below it has them all.")
    return order, most


def _arrange(result: dict, order: str, most: int) -> None:
    """The groups to draw, in the order that was asked. The largest ones stay when there are too many."""
    if order == "size" and most == MOST:
        return
    if (
        "rows" in result and "ordered_by_time" in result
    ):  # a summary: the page draws the first `most` of its rows
        by = result["by"][0]
        if not (result["ordered_by_time"] or result["ordered_by_number"]) and order == "name":
            first = result["rows"][:most]
            result["rows"] = sorted(first, key=lambda r: _by_name(r[by])) + result["rows"][most:]
        result["most"] = most
        return
    groups = result.get("groups")
    if not isinstance(groups, list) or result.get("timed"):
        return

    def size(group: dict) -> float:
        rows = group.get("n", group.get("rows"))
        return sum(rows) if isinstance(rows, list) else rows

    if len(groups) > most:
        largest = {id(g) for g in sorted(groups, key=size, reverse=True)[:most]}
        result["groups"] = [g for g in groups if id(g) in largest]
        result["notes"] = [*result.get("notes", []), f"Drawn are the {most} largest of {len(groups)} groups."]
    if order == "name":
        result["groups"].sort(key=lambda g: _by_name(g["name"]))


def _by_name(name: Any) -> tuple:
    """2 before 10, any case, and what has no name at the end."""
    if name in (None, charts.BLANK):
        return (2, 0, "")
    try:
        return (0, float(name), "")
    except (TypeError, ValueError):
        return (1, 0, str(name).casefold())


# ---- what a chart shows, for the kinds that do not say it themselves


def _sentence(kind: str, r: dict) -> str:
    if kind in ("line", "bars"):
        return _summary_sentence(r)
    if kind == "scatter":
        return _scatter_sentence(r)
    if kind == "together":
        best = next((p for p in r["pairs"] if p["value"] is not None), None)
        if not best:
            return "No two columns have enough rows in common."
        among = f" among the first {r['looked_at']} of {r['of_columns']} columns"
        among = among if r["of_columns"] > r["looked_at"] else ""
        return f"Strongest{among}: {best['first']} and {best['second']} ({best['value']:.2f})."
    cells = [(v, i, j) for i, row in enumerate(r["values"]) for j, v in enumerate(row) if v is not None]
    if not cells:
        return "No group has values to compare."
    v, i, j = max(cells, key=lambda c: abs(c[0]))
    where = "above" if v > 0 else "below"
    return (
        f"Furthest from the average: {r['columns'][j]} of {r['by']} = {r['rows'][i]}, "
        f"{abs(v):.2f} standard deviations {where} it."
    )


def _summary_sentence(r: dict) -> str:
    by, measure = r["by"], r["measure"]
    period = by[0].rpartition(":")[2] if r.get("places") and not r.get("scale") else None
    rows = [x for x in r["rows"] if x[measure] is not None]
    if r.get("places"):  # a period that is not over yet is no low point
        ends = {"first": r["places"][0], "last": r["places"][-1]}
        skip = {ends[e] for e in r.get("unfinished", [])}
        rows = [x for x in rows if x[by[0]] is not None]
        rows = [x for x in rows if str(x[by[0]]) not in skip] or rows
    if not rows:
        return "No group has a value."

    def named(row: dict) -> str:
        words = []
        for b in by:
            value = row[b]
            if value is None:
                words.append(f"{b} {charts.BLANK}")
            elif period and b == by[0]:
                words.append(explore.period_name(datetime.date.fromisoformat(str(value)[:10]), period))
            else:
                value = {True: "yes", False: "no"}[value] if isinstance(value, bool) else value
                words.append(f"{b} = {value}")
        return ", ".join(words)

    top = max(rows, key=lambda x: x[measure])
    low = min(rows, key=lambda x: x[measure])
    adds_up = measure == "rows" or measure.startswith("sum of ")
    empty = []
    if period and adds_up and low[measure] >= 0:  # a month without any row is the lowest of all
        there = {str(x[by[0]]) for x in r["rows"]}
        empty = [p for p in r["places"] if p is not None and str(p) not in there | skip]
    how, _, column = measure.partition(" of ")
    figure = f"{SAID[how]} of {column}" if column else "number of rows"
    if not period and adds_up and low[measure] >= 0 and r["overall"]:
        of = "all rows" if measure == "rows" else f"the {figure}"
        return f"{named(top)} makes up {top[measure] / r['overall']:.1%} of {of} ({show(top[measure])})."
    if empty:
        first = explore.period_name(datetime.date.fromisoformat(str(empty[0])[:10]), period)
        others = f" and {len(empty) - 1} more" if len(empty) > 1 else ""
        return f"The {figure} is highest for {named(top)} ({show(top[measure])}). No rows at all in {first}{others}."
    if top[measure] == low[measure]:
        return f"The {figure} is {show(top[measure])} everywhere."
    return f"The {figure} is highest for {named(top)} ({show(top[measure])}) and lowest for {named(low)} ({show(low[measure])})."


def _scatter_sentence(r: dict) -> str:
    x, y, points = r["x"], r["y"], r["points"]
    if len(points) < cluster.MIN_PAIR:
        return f"Only {len(points)} rows have both numbers."
    ranks = pl.DataFrame({"x": [p[x] for p in points], "y": [p[y] for p in points]}, strict=False)
    link = ranks.select(pl.corr("x", "y", method="spearman")).item()
    if link is None or link != link:
        return "One of the two numbers is the same in every row."
    of = " of the points drawn" if r["usable"] > len(points) else ""
    if abs(link) < 0.1:
        return f"{y} neither rises nor falls steadily with {x} (rank correlation{of} {link:.2f})."
    how = "rises" if link > 0 else "falls"
    much = "" if abs(link) >= 0.7 else "tends to " if abs(link) >= 0.3 else "tends slightly to "
    verb = how if not much else how[:-1]
    return f"{y} {much}{verb} as {x} rises (rank correlation{of} {link:.2f})."


def _draw(
    store: Store,
    table: str,
    kind: str,
    s: dict,
    where: str | None,
    columns: list | None,
    options: dict,
    turn: bool,
    like: dict | None = None,
) -> dict:
    across, up, colour, summary, also = (s[k] for k in ("across", "up", "colour", "summary", "also"))
    figure = {"how": summary or "rows", "value": up if summary else None, "where": where}
    if kind in ("line", "bars"):
        by = [across, *([colour] if colour else [])]
        scale = kind == "line" and ":" not in across
        return explore.summarize(store, table, by, **figure, chart=True, scale=scale)
    if kind in charts.FORMS:
        turned = turn and kind == "beside"
        return charts.grouped_bars(store, table, across, colour, **figure, form=kind, turn=turned)
    if kind == "area":
        share = options.get("parts") == "share"
        return amounts.area(store, table, across, colour, share=share, **figure)
    if kind == "slope":
        return amounts.slope(store, table, across, colour, **figure)
    if kind in ("gaps", "lollipop"):
        one = kind == "lollipop"
        return amounts.gaps(
            store,
            table,
            across,
            split=None if also else colour,
            also=also,
            one=one,
            dots=options.get("dots"),
            **figure,
        )
    if kind == "lean":
        return amounts.lean(store, table, across, colour, middle=options.get("middle"), **figure)
    if kind == "calendar":
        return amounts.calendar(store, table, across, week=options.get("week", "monday"), **figure)
    if kind == "map":
        return borders.places_map(store, table, across, **figure, **options)
    if kind == "treemap":
        return amounts.treemap(store, table, across, colour, **figure)
    if kind in ("pie", "donut"):
        return amounts.pie(store, table, across, ring=kind == "donut", **figure)
    if kind == "bubbles":
        return amounts.bubbles(store, table, across, up, also, colour=colour, where=where)
    if kind == "matrix":
        return amounts.matrix(store, table, columns, where=where)
    if kind == "heatmap":
        return charts.crossing(store, table, across, colour, **figure)
    if kind == "histogram":
        return charts.histogram(
            store, table, across, by=colour, where=where, bars=options.get("bars"), like=like
        )
    if kind in ("box", "steps"):
        number, by = (up, across) if up else (across, None)
        return charts.boxes(store, table, number, by, steps=kind == "steps", where=where)
    if kind == "curve":
        return shapes.curves(store, table, across, by=colour, where=where, **options)
    if kind == "cumulative":
        return shapes.cumulative(store, table, across, by=colour, where=where)
    if kind in shapes.LANES:
        number, by = (up, across) if up else (across, None)
        smoothing = options.get("smoothing")
        return shapes.lanes(store, table, number, by, form=kind, smoothing=smoothing, where=where)
    if kind in ("trend", "smooth"):
        return shapes.trend(store, table, across, up, smooth=kind == "smooth", where=where)
    if kind == "distance":
        return shapes.distance(store, table, across, up, where=where)
    if kind == "contours":
        return shapes.contours(store, table, across, up, where=where)
    if kind == "averages":
        return charts.averages(store, table, up, across, where=where, shows=options.get("shows", "range"))
    if kind == "scatter":
        return explore.scatter(store, table, across, up, color=colour, where=where)
    if kind in ("density", "hexagons"):
        form = "hexagons" if kind == "hexagons" else "squares"
        return charts.density(store, table, across, up, form=form, where=where, like=like)
    if kind == "groups":
        if not across:
            raise PipelineError("Choose the column that makes the groups.", "column_missing")
        return cluster.clustermap(store, table, columns, by=across, where=where)
    return cluster.clustermap(store, table, columns, where=where, **options)


# ---- saved charts


def _read(store: Store) -> dict:
    path = store.path / "charts.json"
    return read_json(path) if path.is_file() else {"revision": 0, "charts": []}


def saved_charts(store: Store) -> dict:
    """The charts that were saved, with their settings, and the revision to name when you change one."""
    known = store.manifest()["tables"]
    held = _read(store)
    return held | {"charts": [c | {"table_gone": c["table"] not in known} for c in held["charts"]]}


def _change(store: Store, revision: int | None, change) -> dict:
    with file_lock(store.path / ".charts.lock"):
        held = _read(store)
        if revision is not None and revision != held["revision"]:
            raise PipelineError(
                "The saved charts changed since you loaded them. Reload and try again.", "stale"
            )
        held = {"revision": held["revision"] + 1, "charts": change(held["charts"])}
        write_json(store.path / "charts.json", held)
    return held


def save_chart(
    store: Store, name: str, table: str, settings: dict, *, id: str | None = None, revision: int | None = None
) -> dict:
    """Save the settings of a chart under a name. With the `id` of a saved chart, that one is changed."""
    name = name.strip()
    if not name or len(name) > 80:
        raise PipelineError("Give the chart a name of 1 to 80 characters.")
    unknown = set(settings) - {"rules", *SETTINGS}
    if unknown:
        raise PipelineError(
            f"Unknown settings: {', '.join(sorted(unknown))}. A saved chart holds no numbers. Settings: {', '.join(SETTINGS)}."
        )
    # It has to draw, and what it decided by itself is saved, so that new rules never change an old chart.
    fixed = draw_from(store, table, settings)["settings"]
    one = {"id": id or uuid.uuid4().hex[:12], "name": name, "table": table, "settings": fixed, "saved": now()}

    def change(items: list[dict]) -> list[dict]:
        if any(c["name"].casefold() == name.casefold() and c["id"] != one["id"] for c in items):
            raise PipelineError(f"There is a chart named '{name}' already. Choose another name.", "exists")
        if id is None:
            return [*items, one]
        if all(c["id"] != id for c in items):
            raise PipelineError("This chart is no longer saved.", "not_found")
        return [one if c["id"] == id else c for c in items]

    return one | {"revision": _change(store, revision, change)["revision"]}


def renamed(settings: dict, names: dict[str, str]) -> dict:
    """The settings of a chart after columns of its table got other names."""

    def name(column: str) -> str:
        if column in names:
            return names[column]
        plain, _, part = column.rpartition(":")  # such as signup:month
        return f"{names[plain]}:{part}" if plain in names else column

    out = {
        k: name(v) if k in ("across", "up", "also", "colour", "panels") and v else v
        for k, v in settings.items()
    }
    if out.get("columns"):
        out["columns"] = [name(c) for c in out["columns"]]
    if out.get("also") and (
        legend := (out.get("options") or {}).get("legend")
    ):  # two numbers, each with a dot
        both = (settings["up"], settings["also"])
        legend = {name(k) if k in both else k: v for k, v in legend.items()}
        out["options"] = out["options"] | {"legend": legend}
    if out.get("where"):
        out["where"] = rename_in_formula(out["where"], names)
    return out


def follow_names(store: Store, table: str, names: dict[str, str]) -> None:
    """Let the saved charts of a table use the new names of its columns."""
    if any(
        renamed(c["settings"], names) != c["settings"] for c in _read(store)["charts"] if c["table"] == table
    ):

        def change(items: list[dict]) -> list[dict]:
            return [
                c | {"settings": renamed(c["settings"], names)} if c["table"] == table else c for c in items
            ]

        _change(store, None, change)


def _find(store: Store, chart: str) -> dict:
    items = _read(store)["charts"]
    found = next((c for c in items if chart == c["id"]), None) or next(
        (c for c in items if c["name"].casefold() == chart.casefold()), None
    )
    if not found:
        known = ", ".join(c["name"] for c in items) or "none yet"
        raise PipelineError(f"No saved chart named '{chart}'. Saved: {known}.", "not_found")
    return found


def delete_chart(store: Store, chart: str, *, revision: int | None = None) -> dict:
    """Forget a saved chart. Its table stays as it is."""
    found = _find(store, chart)
    held = _change(store, revision, lambda items: [c for c in items if c["id"] != found["id"]])
    return {"deleted": found["name"], "revision": held["revision"]}


def draw_from(store: Store, table: str, settings: dict) -> dict:
    given = {k: v for k, v in settings.items() if k in SETTINGS}
    return chart(store, table, **given)


def open_chart(store: Store, chart: str) -> dict:
    """Draw a saved chart from the table as it is now. `chart` is its name or its id."""
    found = _find(store, chart)
    drawn = draw_from(store, found["table"], found["settings"])
    return drawn | {"id": found["id"], "name": found["name"]}
