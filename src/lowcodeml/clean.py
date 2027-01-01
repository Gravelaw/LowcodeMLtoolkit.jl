"""What may need cleaning in a table, with a ready step for each finding, and what a step would change.

Nothing here changes a table. Fixes are ordinary table steps, so they work on each row alone and can be
taken back. What must be learned from many rows, such as an average to fill in, belongs to the preparation.
"""

from __future__ import annotations

import contextlib
import re
from pathlib import Path

import numpy as np
import polars as pl

from . import codes, counted, formulas, renames, store_files
from . import data as tables
from . import portable as core
from .measures import LIMIT
from .portable import ROW, PipelineError
from .profile import describe, known_facts
from .project import Store
from .related import equal_rows
from .words import listed, plural

# Words and numbers that people type when they do not know a value. The import already blanks "NA" and "null".
UNKNOWN_WORDS = {
    *("unknown", "not known", "not available", "not applicable", "missing", "unspecified", "undefined"),
    *("tbd", "tba", "n.a.", "n.a", "nil", "blank", "(blank)", "(missing)", "--", "---", ".", "..", "??"),
    *("#value!", "#ref!", "#div/0!", "#name?", "#num!"),
}
UNKNOWN_NUMBERS = [s * n for n in (99, 999, 9999, 99999, 999999) for s in (-1, 1)]
SCALE_CODES = (
    -9,
    -8,
    -7,
)  # only told apart from amounts in numbered columns that hold a scale, such as QOL_1 to 60
FEWEST_CODES = 5  # rows with such a code
FAMILY = 3  # so many numbered columns count as one group
# What the search does not see. Said once, below everything that was found.
LIMITS = "Codes close to real values can be missed, so look at the lowest and highest value of a column too."
MANY_VALUES = 50_000  # a text column with more different values than this is not searched for spellings
MOST_SPELLINGS = 200
MOST_ANSWERS = 12  # a column with more different values than this does not hold a few answers
EXAMPLES = 6
LONGEST_LABEL = 60  # letters of a usual value; longer ones are texts, which nobody counts by their spelling
# What the last row of a printed or exported table says beside its sums. The whole value has to be one of these.
TOTAL_WORDS = {
    *(
        "total",
        "totals",
        "grand total",
        "total sum",
        "overall total",
        "sum",
        "gesamt",
        "gesamtsumme",
        "summe",
    ),
    *("totaal", "somme", "total général", "totale", "total general", "suma", "razem", "sum total", "totalt"),
}
# Ways to write a date. Each is tried on every value. A type reads most columns in the usual forms already at the
# import; they stay text when a word such as "Total" stood among them.
DATE_FORMS = [
    *(f"yy{s}{rest[0]}{s}{rest[1]}" for s in ".-/" for rest in (("dd", "mm"), ("mm", "dd"))),
    *("yyyymmdd", "yyyy.mm.dd", "yyyy.dd.mm", "yyyy-dd-mm", "yyyy/dd/mm", "yyyy-mm", "yyyy/mm", "mm/yyyy"),
    *("mmm yyyy", "mmmm yyyy", "mmm-yyyy"),
    *(
        "dd/mm/yyyy",
        "mm/dd/yyyy",
        "dd.mm.yyyy",
        "mm.dd.yyyy",
        "dd-mm-yyyy",
        "mm-dd-yyyy",
        "yyyy-mm-dd",
        "yyyy-mm-dd hh:mi:ss",
    ),
    *(
        f"{day} {clock}"
        for clock in ("hh:mi:ss", "hh:mi", "hh:mi:ss am", "hh:mi am")
        for day in ("dd/mm/yyyy", "mm/dd/yyyy", "dd.mm.yyyy", "dd-mm-yyyy", "yyyy/mm/dd", "dd mmm yyyy")
    ),
]
QUARTER = r"(?:\d{4}[ /.-]?[Qq][1-4]|[Qq][1-4][ /.-]?\d{4})"
CLOCK = r"^\s*([01]?\d|2[0-3]):[0-5]\d(:[0-5]\d)?(\s*[AaPp][Mm])?\s*$"
UNIX_NAMES = re.compile(
    r"(^|[^a-z])(at|on|ts|time|date|stamp|timestamp|epoch|unix|created|updated)([^a-z]|$)"
)
TELL_APART = 8  # columns that are tried first when looking for copies of rows
SLICES = 100  # how many pieces the picture of the blanks cuts the rows into
MOST_LINES = 12  # and how many groups of columns it shows


def _rows(store: Store, table: str, exact: bool = False) -> tuple[pl.LazyFrame, str]:
    """The rows to look at. Locked test rows stay out."""
    lf, scope = tables.scoped_scan(store, table, exact=exact)
    return lf, scope["note"]


def suggest(
    store: Store, table: str, progress=lambda stage, share=None: None, *, about: str | None = None
) -> dict:
    """Look through a table for what usually needs cleaning. Every finding says what was seen. A finding with
    `steps`, `types` or `roles` can be fixed with exactly those; the others need a choice. With `about`, only the
    findings that name this column, without reading what cannot lead to one."""
    lf, note = _rows(store, table)
    schema = lf.collect_schema()
    names = [c for c in schema if c != ROW]
    entry, imported = store.table_entry(table), tables.table_types(store, table)
    roles, task = entry["roles"], store.manifest()["task"]
    # Table steps may not change these columns.
    fixed = [c for c, r in roles.items() if r == "target" or (r == "event" and task == "survival")]
    fixed = [] if task == "forecasting" else fixed
    total = lf.select(pl.len()).collect().item()
    found: list[dict] = []
    blanks: dict[tuple[int, int], list[str]] = {}
    useless: dict[str, list[str]] = {"empty": [], "constant": []}
    unused = 0  # columns with blanks that nobody uses, so nothing has to be decided

    progress("Looking for repeated rows", 0.0)
    # A checksum per row keeps memory low, because the whole table is never held at once.
    file = tables.scoped_file(store, table)[0]
    facts = known_facts(file)
    needed, beside = _needed_for(about, names, facts) if about else (set(names), set(names))
    apart = [c for c in tables.beside_rows(store, table) if c in schema]
    compared = [c for c in names if c not in apart]
    exact = _rows(store, table, True)[0]  # an hour apart in autumn is no copy
    repeated = _copies(exact, compared, facts, total) if compared and not about else 0
    kind = equal_rows(store, table, repeated) if repeated else None
    if kind == "unsure":  # no `steps`: only somebody who knows the rows can say what they are
        found.append(
            {
                "kind": "repeated rows",
                "columns": [],
                "rows": repeated,
                "text": f"{repeated:,} {'row is' if repeated == 1 else 'rows are'} the same as another row"
                + (f", apart from {listed(apart)}" if apart else ""),
                "why": "If they are copies, they count twice in every total, and a model may be tested on rows it has seen: "
                "remove them. If they are different things with the same values, such as two people with the same answers, "
                "leave them.",
                **({"same": compared} if apart else {}),
            }
        )
    elif kind:
        found.append(
            {
                "kind": "repeated rows",
                "columns": [],
                "rows": repeated,
                "text": f"{repeated:,} {'row is an exact copy' if repeated == 1 else 'rows are exact copies'} of another row"
                + (f", apart from {listed(apart)}" if apart else ""),
                "why": "Copies count twice in every total, and a model may be tested on rows it has seen. Leave them if they "
                "are different things with the same values, such as two people or two sales.",
                "steps": [{"op": "dedupe", **({"columns": compared} if apart else {})}],
                **({"same": compared} if apart else {}),
            }
        )
    totals = _total_row(file, lf, schema, fixed) if not about or schema[about] == pl.String else []
    found += totals
    found += _broken_letters(
        lf, [c for c in names if schema[c] == pl.String and c in needed and c not in fixed]
    )
    for number, name in enumerate(names):
        progress(f"Looking at {name}", (number + 1) / (len(names) + 1))
        if (fact := facts.get(name)) and not fact["missing"] and fact["count"]:
            # The facts of the column are known, and most columns hold nothing odd: no need to read it again.
            if fact["unique"] == 1 and task != "analysis" and not roles.get(name):
                useless["constant"].append(name)
                continue
            if name in fixed or name not in needed or not _worth_reading(name, fact):
                continue
            if schema[name] == pl.String and fact["unique"] == len(fact["top"]):
                counts = [(t["value"], t["count"]) for t in fact["top"]]
                known = pl.DataFrame(counts, {"value": pl.String, "rows": pl.UInt32}, orient="row")
                found += _in_labels(name, known, imported.get(name))
                continue
        if name not in needed and name not in beside:
            continue
        column = lf.select(name, ROW).collect()
        missing = column[name].is_null()
        count = int(missing.sum())
        if count == total:
            if task != "analysis" and roles.get(name) not in ("ignore", "target", "event"):
                useless["empty"].append(name)
            continue
        if count and name in fixed:
            found.append(
                {
                    "kind": "no target",
                    "columns": [name],
                    "rows": count,
                    "text": f"{name}, the column to predict, is blank in {count:,} of {total:,} rows",
                    "why": "A model cannot learn from these rows and leaves them out by itself.",
                }
            )
        elif count and task != "analysis" and roles.get(name) == "ignore":
            unused += 1
        elif count:  # columns that are blank in the same rows belong together
            place = int(column.filter(missing)[ROW].hash().sum())
            blanks.setdefault((count, place), []).append(name)
        values = column[name].drop_nulls()
        if not count and task != "analysis" and not roles.get(name) and (values == values[0]).all():
            useless["constant"].append(name)
            continue
        if name in fixed or name not in needed:
            continue
        if values.dtype == pl.String:
            if any(name in t["columns"] for t in totals):
                values = values.filter(~_says_total(values))
            in_units = _in_units(name, values, schema) or _in_currencies(name, values, schema)
            found += in_units or _in_text(name, values, imported.get(name))
        elif values.dtype.is_numeric():
            found += _in_numbers(name, values)
    found += [_leave_out(kind, columns, total) for kind, columns in useless.items() if columns]
    found += _dates(lf, schema, roles, imported, about)
    if blanks:
        found.append(_blanks(lf, blanks, total) | {"unused": unused})
    kinds = {c: _kind(schema[c]) for c in names}
    found = _broken_rules(store, table) + _not_listed(store, table, lf, fixed) + _per_family(found)
    if about:
        found = [f for f in found if about in f["columns"]]
    return {
        "table": table,
        "rows": total,
        "note": note,
        "kinds": kinds,
        "target": fixed[0] if fixed else None,
        "fixed": fixed,
        "found": found,
        "limits": LIMITS,
    }


def _needed_for(column: str, names: list[str], facts: dict[str, dict]) -> tuple[set[str], set[str]]:
    """The columns to look at for the findings about one: itself and the others of its family, which share a finding.
    And those whose blanks count: columns are told together when they are blank in the same rows."""
    family = _family(column)
    needed = {column, *(n for n in names if family and _family(n) == family)}
    if any(n not in facts for n in names):
        return needed, set(names)
    if not facts[column]["missing"]:
        return needed, set()
    counts = {facts[n]["missing"] for n in needed} - {0}
    return needed, {n for n in names if facts[n]["missing"] in counts}


def _not_listed(store: Store, table: str, lf: pl.LazyFrame, fixed: list[str]) -> list[dict]:
    """Values that the list of a column does not have. A mistake only where somebody said that the list is complete.
    Without that, a few names given by hand are no list: then only one that knows more than the rows, or most of them,
    says something."""
    found = []
    schema = lf.collect_schema()
    for column, entry in codes.codes_of(store, table).items():
        if column not in schema or entry["kind"] in codes.NUMBERS or not codes.listed(entry):
            continue
        counts = codes.rows_of(lf, column)
        away, whole = codes.outside(entry, counts), entry.get("complete")
        few = 2 * len(away) > len(counts) and not codes.without_rows(entry, counts)
        if not away or (few and not whole):
            continue
        rows, one = sum(v["rows"] for v in away), len(away) == 1
        some = listed([f'"{v["value"]}"' for v in away[:4]]) + (
            f" and {len(away) - 4} more" if len(away) > 4 else ""
        )
        close = {v["value"]: v["closest"] for v in away if v["closest"]}
        told = [f'"{v}" is close to "{codes.name_of(entry, c)}"' for v, c in [*close.items()][:3]]
        why = (
            "Somebody said that the list is complete, so these are mistakes."
            if whole
            else "They may be mistakes, or categories that the list lacks. Add them to it, or correct them."
        )
        step = {"op": "replace", "column": column, "values": close}
        found.append(
            {
                "kind": "not in the list",
                "columns": [column],
                "rows": rows,
                "text": f"{column} has {len(away)} value{'' if one else 's'} that {'is' if one else 'are'} not in its list of "
                f"categories, in {rows:,} row{'' if rows == 1 else 's'}: {some}",
                "why": " ".join([why, *([f"{listed(told)}."] if told else [])]),
                **(
                    {"steps": [step]} if close and column not in fixed and schema[column] == pl.String else {}
                ),
            }
        )
    return found


def _broken_rules(store: Store, table: str) -> list[dict]:
    """What the saved rules of this table find, first of all: somebody asked for these."""
    from .rules import check_table

    found = []
    for rule in check_table(store, table)["rules"]:
        if "not_checked" not in rule and not rule["broken"]:
            continue
        away = "not_checked" in rule
        few = f"{rule['share']:g}% may break it. " if rule["share"] else ""
        found.append(
            {
                "kind": "rule",
                "columns": rule["columns"],
                "rows": 0 if away else rule["rows"],
                "text": f"A rule cannot be checked: {rule['rule']}"
                if away
                else f"{rule['rows']:,} of {rule['of']:,} {'row breaks' if rule['rows'] == 1 else 'rows break'} the rule "
                f"{rule['rule']}",
                "why": rule["not_checked"]
                if away
                else f"{few}Correct them where the file comes from, or remove the rows.",
                "examples": rule.get("examples", []),
            }
        )
    return found


def _copies(lf: pl.LazyFrame, names: list[str], facts: dict[str, dict], total: int) -> int:
    """Rows that are exact copies of another one. In a wide table the columns with the most different values nearly
    always show that there are none, and then the others are not read."""

    def repeated(columns: list[str]) -> int:
        sums = lf.select(pl.struct(columns).hash().alias("h")).collect(engine="streaming")["h"]
        return total - sums.n_unique()

    if len(names) > 2 * TELL_APART and all(n in facts for n in names):
        most = sorted(names, key=lambda n: -facts[n]["unique"])[:TELL_APART]
        if not repeated(most):
            return 0
    return repeated(names)


def _worth_reading(name: str, fact: dict) -> bool:
    """Whether a column without blanks can hold something odd, seen from its lowest and highest value."""
    if fact["kind"] == "number":
        ends = {fact["min"], fact["max"]}
        return bool(ends & set(UNKNOWN_NUMBERS)) or (bool(_family(name)) and fact["min"] in SCALE_CODES)
    return fact["kind"] == "category" and fact["unique"] <= MANY_VALUES


def _says_total(values: pl.Series) -> pl.Series:
    plain = values.str.strip_chars().str.strip_chars_end(":").str.strip_chars().str.to_lowercase()
    return plain.is_in(list(TOTAL_WORDS)).fill_null(False)


def _total_row(file: Path, lf: pl.LazyFrame, schema: pl.Schema, fixed: list[str]) -> list[dict]:
    """The last row, when it says "Total" and one of its numbers is the sum of all rows above. Both are needed: a
    customer can be called Total, and a last value can be as large as all others by chance."""
    labels = [c for c in schema if schema[c] == pl.String and c not in fixed]
    if not labels or (at := store_files.read(file, [ROW])[ROW].arg_max()) is None:
        return []
    last = store_files.at(file, pl.Series([at]), labels)
    label = next((c for c in labels if _says_total(last[c])[0]), None)
    if label is None:
        return []
    word = last[label][0].strip()
    last = store_files.at(file, pl.Series([at]), list(schema))
    numbers = [c for c in schema if c != ROW and schema[c].is_numeric() and last[c][0]]
    here = f"lower(strip({_in_formula(label)}))"
    formula = f'is_missing({_in_formula(label)}) or {here} != "{word.lower()}"'
    if not numbers:
        return []
    above = [pl.col(c).cast(pl.Float64).sum().alias(c) for c in numbers]
    several = [pl.col(c).count().alias(f"{i} filled") for i, c in enumerate(numbers)]
    sums = core.filter_rows(lf, formula).select(*above, *several).collect(engine="streaming")
    summed = [
        c
        for i, c in enumerate(numbers)
        # Sums in files are often rounded to cents.
        if sums[f"{i} filled"][0] > 1 and abs(sums[c][0] - last[c][0]) <= max(0.0051, 1e-9 * abs(last[c][0]))
    ]
    if not summed:
        return []
    rows = (
        lf.select((pl.col(label).str.strip_chars().str.to_lowercase() == word.lower()).sum()).collect().item()
    )
    more = f" {rows:,} rows say so, and all of them go." if rows > 1 else ""
    others = f" and {len(summed) - 1:,} more" if len(summed) > 1 else ""
    return [
        {
            "kind": "total row",
            "columns": [label],
            "rows": rows,
            "text": f'The last row looks like a total: {label} says "{word}"',
            "why": f"Its {summed[0]}{others} is the sum of the rows above, so every sum is twice too high.{more} "
            "The fix also removes such a row from the next file.",
            "steps": [{"op": "filter", "formula": formula}],
        }
    ]


def _kind(dtype: pl.DataType) -> str:
    if dtype == pl.Boolean:
        return "yes/no"
    return "number" if dtype.is_numeric() else "date" if dtype.is_temporal() else "text"


def kinds(store: Store, table: str) -> dict[str, str]:
    """Whether each column holds numbers, dates, text or yes/no, after the table steps."""
    schema = _rows(store, table)[0].collect_schema()
    return {c: _kind(schema[c]) for c in schema if c != ROW}


FILL_SAMPLE = 20_000  # rows that a suggestion for the blanks looks at


def _inputs(store: Store, table: str, schema: pl.Schema) -> list[str]:
    """The columns a model would learn from. An id is never filled, and the target never helps to fill."""
    roles = store.table_entry(table)["roles"]
    return [c for c in schema if c != ROW and roles.get(c) in (None, "feature")]


def _some(lf: pl.LazyFrame, columns: list[str]) -> pl.DataFrame:
    total = lf.select(pl.len()).collect().item()
    places = pl.int_range(pl.len()) * FILL_SAMPLE // max(total, 1)  # rows at even distances
    picked = (
        lf.select(columns)
        if total <= FILL_SAMPLE
        else lf.select(columns).filter(places != places.shift(1, fill_value=-1))
    )
    return picked.collect(engine="streaming")


def suggest_fills(store: Store, table: str) -> dict:
    """For each column with blanks, how a model should fill them, and why. The figures come from hiding known
    values and guessing them. Nothing is changed: the preparation settings `numeric_missing` and `label_missing`
    do the filling, learned again from the training rows of each run."""
    lf, note = _rows(store, table)
    schema = lf.collect_schema()
    names = _inputs(store, table, schema)
    counted = count_blanks(store, table, names)
    blank = {c: n for c, n in counted["each"].items() if n and n < counted["rows"]}
    df = _some(lf, names) if blank else pl.DataFrame()
    numbers = {c: "auto" for c in blank if core._is_numeric(schema[c])}
    plans = core.plan_fills(df, names, numbers, tree=False) if numbers else {}
    out = []
    for name, count in blank.items():
        row = {"column": name, "kind": _kind(schema[name]), "rows": count, "share": count / counted["rows"]}
        if plan := plans.get(name):
            sources = [s["name"] for s in plan["estimate"]["from"]] if plan["estimate"] else []
            row |= {"method": plan["how"], "reason": plan["why"], "miss": plan["miss"], "from": sources}
        else:
            row |= {"method": "own", "reason": "label", "miss": {}, "from": []}
        out.append(row)
    # What names the patient or product that several rows are about: their blanks can have a better answer.
    roles = store.table_entry(table)["roles"]
    ids = [c for c in schema if c != ROW and (roles.get(c) in ("id", "group") or tables.names_rows(c))]
    repeats = (
        [c for c in ids if lf.select(pl.col(c).drop_nulls().is_duplicated().any()).collect().item()]
        if out
        else []
    )
    return {"table": table, "rows": counted["rows"], "note": note, "columns": out, "repeats": repeats}


def fill_effect(store: Store, table: str, column: str, method: str) -> dict:
    """The values of one column before and after its blanks are filled, as counts for a chart."""
    lf, note = _rows(store, table)
    schema = lf.collect_schema()
    names = _inputs(store, table, schema)
    _known([column], names)
    df = _some(lf, names)
    values, missing = df[column], df[column].is_null().to_numpy()
    out = {"column": column, "rows": df.height, "blank": int(missing.sum()), "note": note}
    if missing.all():
        raise PipelineError(f"{column} is empty, so there is nothing to learn a value from.")
    if not core._is_numeric(schema[column]):
        if method not in core.PREP_CHOICES["label_missing"]:
            raise PipelineError(f"{column} holds labels. Use own or common.")
        counts = values.drop_nulls().cast(pl.String).alias("value").value_counts(name="rows")
        counts = counts.sort(["rows", "value"], descending=[True, False])
        rows = counts.head(12).rows()
        return out | {
            "labels": [{"label": v, "rows": n} for v, n in rows],
            "others": int(counts["rows"].sum()) - sum(n for _, n in rows),
            "filled": rows[0][0] if method == "common" else None,
        }
    settings = {"columns": {column: {"numeric_missing": method}}, "missing_flag": False}
    state = next(s for s in core.fit_prep(df, names, settings, "ridge") if s["name"] == column)
    after = core._numbers(values, state, df.__getitem__)
    before = after[~missing]
    edges = np.histogram_bin_edges(after, bins=min(24, max(5, int(np.sqrt(len(after))))))
    guesses = after[missing]
    return out | {
        "method": state["how"] or method,
        "from": [s["name"] for s in state["estimate"]["from"]] if state["estimate"] else [],
        "value": None if state["estimate"] else state["fill"],
        "low": float(guesses.min()) if len(guesses) else None,
        "high": float(guesses.max()) if len(guesses) else None,
        "spread": [float(before.std()), float(after.std())],
        "edges": edges.tolist(),
        "known": np.histogram(before, edges)[0].tolist(),
        "all": np.histogram(after, edges)[0].tolist(),
    }


def _leave_out(kind: str, columns: list[str], rows: int) -> dict:
    """One finding for all such columns: a wide table can have hundreds."""
    one = len(columns) == 1
    who = columns[0] if one else f"{len(columns):,} columns"
    says = {"empty": "is empty" if one else "are empty"}
    says["constant"] = f"{'has' if one else 'have'} the same value in every row"
    return {
        "kind": kind,
        "columns": columns,
        "rows": rows,
        "text": f"{who} {says[kind]}",
        "why": f"A model cannot learn anything from {'it' if one else 'them'}.",
        "roles": dict.fromkeys(columns, "ignore"),
    }


def _family(name: str) -> str:
    """What numbered columns share: "SAE" for SAE_1 to SAE_40. `familyOf` in core.js says the same."""
    numbered = re.match(r"^(.*[^\d_ .-])[_ .-]*\d+$", name)
    return numbered[1] if numbered else ""


def _any_blank(columns: list[str]) -> pl.Expr:
    return pl.any_horizontal(pl.col(c).is_null() for c in columns)


def _blanks(lf: pl.LazyFrame, blanks: dict[tuple[int, int], list[str]], total: int) -> dict:
    """The columns with blanks, in as few groups as the data allows: those that are blank in the same rows, and
    numbered columns such as visit_1, visit_2 that are blank in different ones."""
    alone: dict[str, list[tuple[int, str]]] = {}
    for (count, _), columns in blanks.items():
        if len(columns) == 1 and (family := _family(columns[0])):
            alone.setdefault(family, []).append((count, columns[0]))
    alone = {family: members for family, members in alone.items() if len(members) >= FAMILY}
    merged = {name for members in alone.values() for _, name in members}
    groups = [
        {"columns": columns, "rows": count, "share": count / total, "together": True}
        for (count, _), columns in blanks.items()
        if columns[0] not in merged
    ]
    one_each = [columns[0] for columns in blanks.values()]
    counted = lf.select(
        _any_blank(one_each).sum().alias("rows"),
        *(_any_blank([c for _, c in m]).sum().alias(f"{i}") for i, m in enumerate(alone.values())),
    ).collect(engine="streaming")
    for i, members in enumerate(alone.values()):
        counts = [count for count, _ in members]
        groups.append(
            {
                "columns": [name for _, name in members],
                "rows": counted[f"{i}"].item(),  # rows with a blank in any of them
                "share": sum(counts) / len(counts) / total,
                "together": False,
                "lowest": min(counts) / total,
                "highest": max(counts) / total,
            }
        )
    groups.sort(key=lambda g: -g["share"])
    columns = [c for g in groups for c in g["columns"]]
    return {
        "kind": "blanks",
        "columns": columns,
        "rows": counted["rows"].item(),
        "groups": groups,
        "text": f"{len(columns):,} column{'' if len(columns) == 1 else 's'} with blanks",
        "why": "A blank can mean something, such as 'has not happened'. Models fill blanks by themselves, from the "
        "rows they learn from. `rows` counts what would go if rows with a blank were removed.",
    }


def count_blanks(store: Store, table: str, columns: list[str] | None = None) -> dict:
    """The blanks of each column, and the rows with a blank in at least one of them."""
    lf, _ = _rows(store, table)
    known = [c for c in lf.collect_schema() if c != ROW]
    columns = known if columns is None else columns
    _known(columns, known)
    counts = [pl.col(c).is_null().sum().alias(f"{i}") for i, c in enumerate(columns)]
    any_blank = [_any_blank(columns).sum().alias("any")] if columns else []
    seen = (
        lf.select(pl.len().alias("rows"), *any_blank, *counts).collect(engine="streaming").row(0, named=True)
    )
    each = {c: seen[f"{i}"] for i, c in enumerate(columns)}
    return {"rows": seen["rows"], "any": seen.get("any", 0), "each": each}


def count_where(store: Store, table: str, where: str) -> dict:
    """How many rows fit a rule, and of how many. Locked test rows are not among them."""
    lf, note = _rows(store, table)
    core.check_kinds(where, lf.collect_schema())
    rows = core.filter_rows(lf, where).select(pl.len()).collect().item()
    return {"rows": rows, "of": lf.select(pl.len()).collect().item(), "note": note}


def find_cell(store: Store, table: str, id: str, row: str | float, column: str) -> dict:
    """The value of one row, found by the column that names it. Refuses a name that no row has, or several."""
    lf, note = _rows(store, table)
    schema = lf.collect_schema()
    _known([id, column], [c for c in schema if c != ROW])
    found = lf.filter(pl.col(id) == core._exactly(row, schema[id], id)).select(id, column).head(2).collect()
    found = core.as_clocks(found, tables.table_types(store, table))
    if found.height != 1:
        said = "stands in more than one row. Choose a column that names each row"
        raise PipelineError(
            f"{id} = {row} {said}." if found.height else f"No row that you can see has {id} = {row}.",
            "twice" if found.height else "absent",
        )
    named, value = (
        found.select(pl.col(id).alias("0"), pl.col(column).alias("1")).pipe(tables.json_rows)[0].values()
    )
    return {"is": named, "value": value, "note": note}


def find_values(store: Store, table: str, values: list) -> dict:
    """The columns that hold any of these values, compared as the step `blank` does it. For numbers and dates also the
    range of all other values: a code such as 99 lies far outside it (`apart`), a real age of 99 does not."""
    lf, note = _rows(store, table)
    schema, types = lf.collect_schema(), tables.table_types(store, table)
    names, wanted, hits = [c for c in schema if c != ROW], [], {}
    for i, name in enumerate(names):
        tests = []
        for value in values:
            if core.is_clock(value) and types.get(name) in core.NUMERIC_TYPES - core.CLOCK_TYPES:
                continue  # 9:30 is not the number 9.5
            with contextlib.suppress(PipelineError):  # a word cannot be in a column of numbers
                tests.append((pl.col(name) == core._exactly(value, schema[name], name)).fill_null(False))
        if schema[name] == pl.Boolean or not tests:
            continue
        hit = pl.any_horizontal(tests)
        wanted.append(hit.sum().alias(f"{i}"))
        if schema[name] != pl.String:
            rest = pl.col(name).filter(~hit)
            wanted += [rest.min().alias(f"{i} low"), rest.max().alias(f"{i} high")]
        hits[i] = hit
    seen = lf.select(wanted).collect(engine="streaming").row(0, named=True) if wanted else {}
    held = [i for i in hits if seen[f"{i}"]]
    ends = {i: (seen[f"{i} low"], seen[f"{i} high"]) for i in held if seen.get(f"{i} low") is not None}
    away = {}  # how far the nearest of these values lies from all the others, and how far those are apart
    for i, (low, high) in ends.items():
        value, low, high = (
            pl.col(names[i]).filter(hits[i]).to_physical(),
            *(_physical(e) for e in (low, high)),
        )
        away[i] = (
            pl.max_horizontal(low - value, value - high).min().cast(pl.Float64).alias(f"{i}"),
            high - low,
        )
    nearest = lf.select([e for e, _ in away.values()]).collect(engine="streaming").row(0) if away else ()
    apart = {i: gap > max(wide, 1) for (i, (_, wide)), gap in zip(away.items(), nearest, strict=True)}
    out = []
    for i in held:
        out.append({"column": names[i], "rows": seen[f"{i}"]})
        if i in ends:
            low, high = (e if isinstance(e, int | float) else str(e) for e in ends[i])
            out[-1] |= {"low": low, "high": high, "apart": apart[i]}
    return {"table": table, "note": note, "columns": out}


def _physical(value) -> float:
    return value if isinstance(value, int | float) else pl.Series([value]).to_physical()[0]


def _known(columns: list[str], known: list[str]) -> None:
    if absent := [c for c in columns if c not in known]:
        raise PipelineError(f"No column named {', '.join(absent)}.", "column_missing")


def blank_map(store: Store, table: str, groups: list[list[str]]) -> dict:
    """Where the blanks are, for a picture: the share of blanks per group of columns in up to 100 slices of the
    rows. `alike` puts rows with the same blanks side by side, `order` keeps them as they are in the table."""
    if not 0 < len(groups) <= MOST_LINES or not all(groups):
        raise PipelineError(f"Give 1 to {MOST_LINES} groups of columns.")
    lf, note = _rows(store, table)
    _known([c for g in groups for c in g], lf.collect_schema().names())
    total = lf.select(pl.len()).collect().item()
    if not total:
        raise PipelineError("The table has no rows.")
    slices, names = min(SLICES, total), [f"{i}" for i in range(len(groups))]
    shares = lf.select(
        pl.mean_horizontal(pl.col(c).is_null().cast(pl.Float64) for c in g).alias(n)
        for g, n in zip(groups, names, strict=True)
    )
    place = (pl.col("row").cast(pl.Int64) * slices // total).alias("slice")
    order = (shares.with_row_index("row").group_by(place).agg(pl.col(names).mean()).sort("slice")).collect(
        engine="streaming"
    )
    # Rows count as alike when the same groups are more blank than not. That is at most 4,096 kinds of rows.
    mostly = [(pl.col(n) > 0.5).alias(f"mostly {n}") for n in names]
    keys = [f"mostly {n}" for n in names]
    alike = (
        shares.with_columns(mostly)
        .group_by(keys)
        .agg(pl.len().alias("rows"), pl.col(names).mean())
        .sort(keys, descending=True)
    ).collect(engine="streaming")
    ends = np.concatenate([[0], np.cumsum(alike["rows"].to_numpy())])
    cuts = np.linspace(0, total, slices + 1)

    def per_slice(name: str) -> list[float]:
        so_far = np.concatenate([[0], np.cumsum(alike[name].to_numpy() * alike["rows"].to_numpy())])
        return np.round(np.diff(np.interp(cuts, ends, so_far)) * slices / total, 4).tolist()

    return {
        "rows": total,
        "note": note,
        "alike": [per_slice(n) for n in names],
        "order": [order[n].round(4).to_list() for n in names],
    }


def _broken_letters(lf: pl.LazyFrame, names: list[str]) -> list[dict]:
    """Columns with letters that were read in the wrong encoding, such as "SÃ£o" for "São"."""
    if not names:
        return []
    odd = [pl.col(c).str.contains(core.BROKEN).any().alias(f"{i}") for i, c in enumerate(names)]
    found = []
    for name, has in zip(names, lf.select(odd).collect(engine="streaming").row(0), strict=True):
        if not has:
            continue
        column = lf.select(pl.col(name).alias("value")).filter(pl.col("value").str.contains(core.BROKEN))
        each = column.group_by("value").agg(pl.len().alias("rows")).collect(engine="streaming")
        each = each.with_columns(core.all_mended(each["value"]).alias("right"))
        each = each.filter(pl.col("value") != pl.col("right")).sort(
            ["rows", "value"], descending=[True, False]
        )
        if not each.height:
            continue
        old, _, new = each.row(0)
        many = each.height > 1
        found.append(
            {
                "kind": "broken letters",
                "columns": [name],
                "rows": int(each["rows"].sum()),
                "text": f'{name} holds {plural(each.height, "value")} such as "{old}". '
                f'{"They look" if many else "It looks"} like "{new}"',
                "why": "The file was saved in one encoding and read in another. Only values that can be put right without "
                "a loss change.",
                "steps": [{"op": "letters", "columns": [name]}],
            }
        )
    return found


def _in_text(name: str, values: pl.Series, kind: str | None) -> list[dict]:
    each = values.alias("value").to_frame().lazy().group_by("value").agg(pl.len().alias("rows"))
    counts = each.collect(engine="streaming")
    return _in_labels(name, counts, kind) if counts.height <= MANY_VALUES else []


def _in_labels(name: str, counts: pl.DataFrame, kind: str | None) -> list[dict]:
    """The same from the different values and how many rows have each."""
    counts = counts.sort(["rows", "value"], descending=[True, False]).with_columns(
        pl.col("value").str.strip_chars().str.replace_all(r"\s+", " ").str.to_lowercase().alias("same")
    )
    found = []
    words = UNKNOWN_WORDS | ({"unk"} if _unk_is_unknown(counts) else set())
    unknown = counts.filter(pl.col("same").is_in(list(words)))
    if unknown.height and unknown.height < counts.height:
        rows, seen = int(unknown["rows"].sum()), unknown["value"].to_list()
        found.append(
            {
                "kind": "unknown",
                "columns": [name],
                "rows": rows,
                "text": f"{name} says {_quoted(seen)} in {rows:,} rows",
                "why": "As a blank, it counts as missing instead of as an answer.",
                "steps": [{"op": "blank", "columns": [name], "values": seen}],
            }
        )
    known = counts.filter(~pl.col("same").is_in(list(words)))
    if kind in core.WORD_TYPES and (limits := _beyond_measuring(name, known)):
        return found + limits
    if kind in core.WORD_TYPES and (wrong := _nearly_numbers(known)):
        found.append(
            {
                "kind": "numbers as text",
                "columns": [name],
                "rows": wrong["rows"],
                "text": f"{name} holds numbers, except in {wrong['rows']:,} rows, such as {_quoted(wrong['examples'])}",
                "why": "As text it has no average and cannot be compared. Those rows become blanks.",
                "types": {name: wrong["type"]},
            }
        )
        return found
    # The most common spelling wins; ties go to the first in the alphabet, so the answer never varies.
    known = known.sort(["rows", "value"], descending=[True, False]).with_columns(
        pl.col("value").str.strip_chars().str.replace_all(r"\s+", " ").first().over("same").alias("best")
    )
    odd = known.filter((pl.col("value") != pl.col("best")) & (pl.len().over("same") > 1))
    if odd.height and known["value"].str.len_chars().median() <= LONGEST_LABEL:
        rows = int(odd["rows"].sum())
        pairs = dict(zip(odd["value"].to_list(), odd["best"].to_list(), strict=True))
        old, new = next(iter(pairs.items()))
        few = odd.height <= MOST_SPELLINGS
        spaces = (odd["value"].str.strip_chars().str.replace_all(r"\s+", " ") == odd["best"]).all()
        found.append(
            {
                "kind": "spelling",
                "columns": [name],
                "rows": rows,
                "text": f'{name} spells the same value in different ways, such as "{old}" and "{new}"',
                "why": f"They count as different values now. This changes {rows:,} rows"
                + (" to the most common spelling." if few else " to small letters.")
                if few or not spaces
                else f"They count as different values now. This removes the extra spaces from {rows:,} rows.",
                "steps": [
                    {"op": "replace", "column": name, "values": pairs}
                    if few
                    else {"op": "tidy", "columns": [name], **({} if spaces else {"case": "lower"})}
                ],
            }
        )
    return found + _short_and_long(name, known)


def _unk_is_unknown(counts: pl.DataFrame) -> bool:
    """UNK is also an airport. Among other codes of three capitals it is a name like they are."""
    others = counts.filter(pl.col("same") != "unk")["value"]
    return 2 * int(others.str.contains(r"^\s*[A-Z]{3}\s*$").sum()) < max(others.len(), 1)


def _short_and_long(name: str, known: pl.DataFrame) -> list[dict]:
    """One letter beside one word that begins with it, such as M and Male. Only a person knows whether they are the
    same, so there is no ready step."""
    each = known.group_by("same").agg(pl.col("rows").sum(), pl.col("best").first())
    if each.height > MOST_ANSWERS:
        return []
    words = {same: (best, rows) for same, rows, best in each.iter_rows()}
    pairs = []
    for same, (best, _) in words.items():
        longer = [w for w in words if len(w) > 2 and w.startswith(same)]
        if len(same) == 1 and same.isalpha() and len(longer) == 1 and longer[0].isalpha():
            pairs.append((*words[longer[0]], best))
    if not pairs:
        return []
    pairs.sort(key=lambda p: (-p[1], p[0]))
    listed = " and ".join(f'"{long}" beside "{short}"' for long, _, short in pairs[:2])
    rows = sum(rows for _, rows, _ in pairs)
    return [
        {
            "kind": "perhaps the same",
            "columns": [name],
            "rows": rows,
            "text": f"{name} has {listed}. Is that the same?",
            "why": "They count as different values now. If they mean the same, replace one with the other.",
        }
    ]


def _dates(
    lf: pl.LazyFrame, schema: pl.Schema, roles: dict, types: dict[str, str], about: str | None = None
) -> list[dict]:
    """Dates and times that the app does not see as such: a time of day beside its date, a date in an unusual form,
    and the seconds or milliseconds that computers count from 1970. Each comes with a new column that is a date."""
    names = [c for c in schema if c != ROW and roles.get(c) not in ("ignore", "target", "id")]
    days = [c for c in names if schema[c] == pl.Date]
    found = []
    for name in names:
        clock = types.get(name) in core.CLOCK_TYPES
        if about not in (None, name) and not (about in days and (clock or schema[name] == pl.String)):
            continue  # a time of day also names the date beside it
        if clock:
            found += _time_of_day(lf, name, days, list(schema), typed=True)
        elif schema[name].is_integer() or schema[name].is_float():
            found += _computer_time(lf, name) or _odd_date(lf, name, schema)
        elif schema[name] == pl.String:
            first = _first(lf, name, 200)[name]
            if first.len() and first.str.contains(CLOCK).all():
                found += _time_of_day(lf, name, days, list(schema))
            elif about in (None, name) and first.len() and first.str.contains(r"\d{2}").all():
                found += _odd_date(lf, name, schema)
    return [
        f for f in found if f.get("steps", [{}])[0].get("name") not in schema
    ]  # not what was made already


def _as_date(columns: list[str], rows: int, text: str, why: str, name: str, formula: str) -> list[dict]:
    step = {"op": "derive", "name": name, "formula": formula}
    return [{"kind": "dates", "columns": columns, "rows": rows, "text": text, "why": why, "steps": [step]}]


def _in_formula(name: str) -> str:
    return name if name.isidentifier() and name not in {*core.FUNCTIONS, "col"} else f"[{name}]"


def _time_of_day(
    lf: pl.LazyFrame, name: str, days: list[str], order: list[str], typed: bool = False
) -> list[dict]:
    all_fit = pl.lit(True) if typed else pl.col(name).str.contains(CLOCK).all()
    fits, rows = lf.select(fits=all_fit, rows=pl.col(name).count()).collect().row(0)
    if not fits or not days:
        return []
    day = min(days, key=lambda d: abs(order.index(d) - order.index(name)))  # the nearest one
    return _as_date(
        [day, name],
        rows,
        f"{day} has the date and {name} the time of day",
        "Together they are one moment. Trends and forecasts by hour need that.",
        f"{day}_with_time",
        f"with_time({_in_formula(day)}, {_in_formula(name)})",
    )


def _first(lf: pl.LazyFrame, name: str, rows: int) -> pl.DataFrame:
    """The first values of a column. Written like this, reading stops as soon as they are there."""
    return lf.select(name).filter(pl.col(name).is_not_null()).head(rows).collect(engine="streaming")


def _computer_time(lf: pl.LazyFrame, name: str) -> list[dict]:
    words = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", name).replace("_", " ").lower()  # createdAt as "created at"
    if not UNIX_NAMES.search(words):
        return []
    column = pl.col(name)
    seen = lf.select(
        low=column.min(), high=column.max(), rows=column.count(), whole=(column % 1 == 0).all()
    ).collect(engine="streaming")
    low, high, rows, whole = seen.row(0)
    if not rows or not whole or low == high:
        return []
    unit = next(
        (
            u
            for u, size in (("seconds", 1), ("milliseconds", 1000))
            if 5e8 * size < low and high < 4.2e9 * size
        ),
        None,
    )
    if not unit:  # not between 1985 and 2103
        return []
    return _as_date(
        [name],
        rows,
        f"{name} looks like a moment that computers count in {unit} from 1970",
        "As a number it cannot be grouped by day or month, or used for a forecast.",
        f"{name}_as_date",
        f"from_unix({_in_formula(name)})",
    )


def forms_of_dates(lf: pl.LazyFrame, name: str) -> tuple[list[str], pl.DataFrame, int]:
    """The DATE_FORMS in which every value of a text column is a sensible date, with the different values ("v") and how
    many rows have one. Several forms can fit, such as 24.01.02."""
    none = [], pl.DataFrame(schema={"v": pl.String}), 0
    first = _first(lf, name, 1)
    if first.is_empty():
        return none
    one = first.select(pl.col(name).cast(pl.String).str.strip_chars()).item()
    if not (forms := [f for f in DATE_FORMS if re.fullmatch(_shape(f), one)]):
        return none
    values = lf.select(pl.col(name).drop_nulls().cast(pl.String).str.strip_chars().alias("v")).collect()
    rows, values = values.height, values.unique()
    fitting = []
    for form in forms:
        read = values.select(
            pl.col("v").str.contains(f"^{_shape(form)}$"), d=core._read_date(pl.col("v"), form)
        )
        sensible = pl.col("d").cast(pl.Date).dt.year().is_between(1900, 2100)
        if values.height > 1 and read["v"].all() and read.select(sensible.fill_null(False).all()).item():
            fitting.append(form)
    return fitting, values, rows


def _odd_date(lf: pl.LazyFrame, name: str, schema: pl.Schema) -> list[dict]:
    """A column whose every value is a date in one of DATE_FORMS, or a quarter."""
    if schema[name].is_float():
        return []
    first = _first(lf, name, 1)
    if first.is_empty():
        return []
    one = first.select(pl.col(name).cast(pl.String).str.strip_chars()).item()
    if quarter := re.fullmatch(QUARTER, one):
        return _quarters(lf, name, quarter)
    fitting, values, rows = forms_of_dates(lf, name)
    if len(fitting) == 1:
        return _as_date(
            [name],
            rows,
            f'{name} holds dates written as {fitting[0]}, such as "{values["v"].min()}"',
            "Like this they cannot be grouped by month or used for a forecast.",
            f"{name}_as_date",
            f'read_date({_in_formula(name)}, "{fitting[0]}")',
        )
    if not fitting or f"{name}_as_date" in schema:
        return []
    text = f"{name} holds dates that can be read as {' or '.join(fitting)}"
    # The first value where the forms do not agree. 01/01/2024 would ask nothing.
    both = values.sort("v").with_columns(core._read_date(pl.col("v"), f).alias(f) for f in fitting[:2])
    one = both.filter(pl.col(fitting[0]) != pl.col(fitting[1])).head(1)["v"].to_list()
    one = one[0] if one else both["v"][0]
    choices = []
    for form in fitting:
        read = pl.select(core._read_date(pl.lit(one), form)).item()
        step = {
            "op": "derive",
            "name": f"{name}_as_date",
            "formula": f'read_date({_in_formula(name)}, "{form}")',
        }
        choices.append({"label": f"{read.day} {read:%B %Y}", "form": form, "steps": [step]})
    why = f"Which day is {one}? Only you know. The fix makes a new column with the date."
    return [{"kind": "dates", "columns": [name], "rows": rows, "text": text, "why": why, "choices": choices}]


def _quarters(lf: pl.LazyFrame, name: str, first: re.Match) -> list[dict]:
    """1998 Q1 or Q1/1998: the first day of the quarter."""
    held = pl.col(name).str.strip_chars()
    fits, rows = lf.select(held.str.contains(f"^{QUARTER}$").all(), rows=held.count()).collect().row(0)
    if not fits:
        return []
    column = _in_formula(name)
    month = rf'text(whole(number(extract({column}, "[Qq]([1-4])")) * 3 - 2))'
    return _as_date(
        [name],
        rows,
        f'{name} holds quarters, such as "{first[0]}"',
        "Like this they have no order in time and cannot be used for a forecast.",
        f"{name}_as_date",
        rf'read_date(concat(extract({column}, "(\d{{4}})"), "-", {month}), "yyyy-mm")',
    )


def _shape(form: str) -> str:
    """What a value in this form looks like, as a pattern."""
    two = r"\d{2}" if form.isalpha() else r"\d{1,2}"
    words = {
        "yyyy": r"\d{4}",
        "yy": r"\d{2}",
        "mmmm": r"[A-Za-z]{4,9}",
        "mmm": r"[A-Za-z]{3}",
        "am": "[AaPp][Mm]",
    }
    parts = re.split(r"(yyyy|yy|mmmm|mmm|mm|dd|hh|mi|ss|am)", form)
    return "".join(words.get(p, two if i % 2 else re.escape(p)) for i, p in enumerate(parts))


def _beyond_measuring(name: str, known: pl.DataFrame) -> list[dict]:
    """Results such as <12 among numbers: the device could not measure less. Which number stands for that is a choice
    that only a person can make, so there are two ways and no ready step."""
    beyond = known.filter(pl.col("value").str.contains(LIMIT))
    numbers = known.filter(pl.col("value").cast(pl.Float64, strict=False).is_finite().fill_null(False))
    if not beyond.height or numbers["rows"].sum() < 10 or beyond.height + numbers.height < known.height:
        return []
    rows, below = int(beyond["rows"].sum()), beyond["value"].str.contains("<", literal=True)
    side = "below" if below.all() else "beyond" if below.any() else "above"
    column = _in_formula(name)
    bare = f'replace(replace(replace(replace({column}, "<", ""), ">", ""), "=", ""), " ", "")'
    mark = " or ".join(
        f'contains({column}, "{sign}")' for sign, has in (("<", below.any()), (">", not below.all())) if has
    )
    marked = f"{name}_{side}_limit"
    said = _quoted(beyond["value"].to_list())
    return [
        {
            "kind": "beyond the limit",
            "columns": [name],
            "rows": rows,
            "text": f"{name} is {side} the limit of measurement in {rows:,} rows, such as {said}",
            "why": "As text it has no average. A blank forgets that the result was low or high. The limit keeps it, "
            "with a second column that marks these rows.",
            "choices": [
                {"label": "Make them blank", "types": {name: "number"}},
                {
                    "label": "Use the limit and mark it",
                    "steps": [
                        {"op": "derive", "name": f"{name}_number", "formula": f"number({bare})"},
                        {"op": "derive", "name": marked, "formula": mark},
                    ],
                },
            ],
        }
    ]


def _in_units(name: str, values: pl.Series, schema: pl.Schema) -> list[dict]:
    """Numbers with a unit behind them, such as 52 kg and 10 lb. A few that cannot be read may stand between them."""
    first = values.head(200)
    if not first.len() or 2 * first.str.contains(r"^\s*[+-]?[\d.,]+\s*[^\d\s.,]").sum() < first.len():
        return []
    number, unit = core.with_unit(pl.col("v"))
    each = values.alias("v").to_frame().lazy().group_by("v").agg(rows=pl.len())  # a text is read once
    seen = each.select("v", "rows", n=number, u=unit).collect(engine="streaming")
    read = seen.filter(pl.col("n").is_not_null() & pl.col("u").is_not_null())
    counts = read.group_by("u").agg(pl.col("rows").sum())
    found = {u: n for u, n in counts.sort(["rows", "u"], descending=[True, False]).iter_rows()}
    bare = found.pop("", 0)
    kind = next((k for k in core.UNITS.values() if next(iter(found), None) in k), None)
    if not kind:
        return []
    found = {u: n for u, n in found.items() if u in kind}
    rows, new = sum(found.values()), f"{name}_in_{next(iter(found))}"
    if rows < 10 or rows + bare < 0.9 * values.len() or any(c.startswith(f"{name}_in_") for c in schema):
        return []
    bad = seen.filter(pl.col("n").is_null() | pl.col("u").is_null() | ~pl.col("u").is_in([*found, ""]))
    unread = int(bad["rows"].sum())
    text = f"{name} holds numbers with units: {', '.join(f'{n:,} {u}' for u, n in found.items())}"
    text += f", and {bare:,} without one" if bare else ""
    why = "As text it has no average and cannot be compared. The fix makes a new column in one unit."
    if unread:
        few = (
            "1 value cannot be read and becomes"
            if unread == 1
            else f"{unread:,} values cannot be read and become"
        )
        why += f" {few} blank, such as {_quoted(bad['v'].sort().head(3).to_list())}."
    if bare:
        why += " Numbers without a unit stay blank, unless you say what they are in."
    step = {"op": "derive", "name": new, "formula": f'in_unit({_in_formula(name)}, "{next(iter(found))}")'}
    return [
        {"kind": "units", "columns": [name], "rows": rows, "text": text, "why": why, "steps": [step]}
        | {"units": found, "without": bare}
    ]


def _in_currencies(name: str, values: pl.Series, schema: pl.Schema) -> list[dict]:
    """Amounts in several currencies. They are never converted, because the rate depends on the day."""
    money = [m for m in core.SIGNS if m != "%"]
    signed = values.str.extract(f"([{''.join(money)}])").drop_nulls().alias("sign")  # it may be named "count"
    counts = signed.value_counts(name="rows").sort(["rows", "sign"], descending=[True, False])
    if counts.height < 2 or f"{name}_currency" in schema or f"{name}_amount" in schema:
        return []
    if pl.select(core._amount(pl.lit(values))).to_series().null_count() > 0.1 * values.len():
        return []
    shown = ", ".join(f"{n:,} {sign}" for sign, n in counts.iter_rows())
    column = _in_formula(name)
    steps = [
        {"op": "derive", "name": f"{name}_currency", "formula": f'extract({column}, "([{"".join(money)}])")'},
        {"op": "derive", "name": f"{name}_amount", "formula": f"amount({column})"},
    ]
    return [
        {
            "kind": "currencies",
            "columns": [name],
            "rows": int(counts["rows"].sum()),
            "text": f"{name} holds amounts in several currencies: {shown}",
            "why": "The fix makes one column with the sign and one with the amount. Nothing is converted, so do not add "
            "up amounts with different signs.",
            "steps": steps,
        }
    ]


def _nearly_numbers(counts: pl.DataFrame) -> dict | None:
    """A text column where a few entries keep it from being a number. Codes such as 007 stay text."""
    if not counts.height or counts["value"].str.contains(r"^\s*0\d").any():
        return None
    plain = counts.select(
        "value",
        "rows",
        pl.col("value").cast(pl.Float64, strict=False).is_finite().fill_null(False).alias("number"),
        core._plain_number(pl.col("value"), comma=False)
        .cast(pl.Float64, strict=False)
        .is_not_null()
        .alias("amount"),
    )
    total = int(plain["rows"].sum())
    for kind in ("number", "amount"):
        wrong = plain.filter(~pl.col(kind))
        rows = int(wrong["rows"].sum())
        if 0 < rows <= 0.1 * total and total - rows >= 10:
            return {"type": kind, "rows": rows, "examples": wrong["value"].to_list()}
    return None


def _in_numbers(name: str, values: pl.Series) -> list[dict]:
    """A number such as 999 that stands far from all others and occurs more than once."""
    ends = {values.min(), values.max()} & set(UNKNOWN_NUMBERS)
    found = []
    for odd in sorted(ends):
        rest = values.filter(values != odd)
        rows = values.len() - rest.len()
        if rest.len() < 10 or rows < 2:
            continue
        low, high = float(rest.min()), float(rest.max())
        gap = low - odd if odd < low else odd - high
        if gap <= max(high - low, 1):
            continue
        shown = int(odd) if float(odd).is_integer() else odd
        found.append(
            {
                "kind": "unknown",
                "columns": [name],
                "rows": rows,
                "text": f"{name} is {shown} in {rows:,} rows, while all others are {low:g} to {high:g}",
                "why": "Such a number often means 'not known', and it pulls the average away.",
                "between": (low, high),
                "steps": [{"op": "blank", "columns": [name], "values": [shown]}],
            }
        )
    return found or _codes_beside_a_scale(name, values)


def _codes_beside_a_scale(name: str, values: pl.Series) -> list[dict]:
    """-9, -8 or -7 beside whole numbers that fill a short scale from 0 or 1. One such column can be honest, for
    example points with a penalty, so `_per_family` keeps this only when several numbered columns have it."""
    if not _family(name) or values.min() not in SCALE_CODES:
        return []
    values = values.cast(pl.Float64)  # averages have decimals, and polars compares only within one type
    is_code = values.is_in([float(c) for c in SCALE_CODES])
    rest, rows = values.filter(~is_code), int(is_code.sum())
    if rest.len() < 10 or rows < FEWEST_CODES:
        return []
    steps = rest.unique().sort()
    low, high = steps[0], steps[-1]
    if (
        low not in (0, 1)
        or not 3 <= steps.len() <= 11
        or steps.to_list() != list(range(int(low), int(high) + 1))
    ):
        return []
    codes = [int(c) for c in values.filter(is_code).unique().sort()]
    if low - codes[-1] <= high - low:
        return []
    return [
        {
            "kind": "unknown",
            "columns": [name],
            "rows": rows,
            "of a family": True,
            "between": (int(low), int(high)),
            "steps": [{"op": "blank", "columns": [name], "values": codes}],
        }
    ]


def sure_of(item: dict, lf: pl.LazyFrame) -> bool:
    """Whether a finding about one column holds by itself. A code beside a scale needs its neighbours to have it too."""
    if not item.get("of a family"):
        return True
    schema, family, own = lf.collect_schema(), _family(item["columns"][0]), item["columns"][0]
    alike = [c for c in schema if c != own and schema[c].is_numeric() and _family(c) == family][: 2 * FAMILY]
    if len(alike) < FAMILY - 1:
        return False
    frame = lf.select(alike).collect(engine="streaming")
    return sum(bool(_codes_beside_a_scale(c, frame[c].drop_nulls())) for c in alike) >= FAMILY - 1


def scale_words(item: dict) -> str:
    codes, (low, high) = item["steps"][0]["values"], item["between"]
    said = " or ".join(str(c) for c in codes)
    return f"{item['columns'][0]} is {said} in {item['rows']:,} rows, while all others are {low} to {high}"


def _per_family(found: list[dict]) -> list[dict]:
    """One finding for numbered columns with the same code, at the place of the first of them."""
    groups: dict[tuple, list[dict]] = {}
    out: list[dict] = []
    for item in found:
        family = _family(item["columns"][0]) if "between" in item else ""
        if not family:
            out.append(_told(item))
            continue
        scale = item.get("of a family", False)
        key = (family, None if scale else item["steps"][0]["values"][0])
        if key not in groups:
            groups[key] = []
            out.append({"group": key})
        groups[key].append(item)
    return [x for item in out for x in (_one_finding(groups[item["group"]]) if "group" in item else [item])]


def _one_finding(items: list[dict]) -> list[dict]:
    """What is left of the findings about one family."""
    if len(items) < FAMILY:
        return [_told(i) for i in items if not i.get("of a family")]
    columns = [c for i in items for c in i["columns"]]
    codes = sorted({v for i in items for v in i["steps"][0]["values"]})
    low, high = min(i["between"][0] for i in items), max(i["between"][1] for i in items)
    counts = [i["rows"] for i in items]
    rows = f"{min(counts):,}" if min(counts) == max(counts) else f"{min(counts):,} to {max(counts):,}"
    said = f"{', '.join(map(str, codes[:-1]))} or {codes[-1]}" if codes[1:] else f"{codes[0]}"
    return [
        {
            "kind": "unknown",
            "columns": columns,
            "rows": sum(counts),
            "text": f"{_family(columns[0])} ({len(columns)} columns) is {said} in {rows} rows of each column, while "
            f"all others are {low:g} to {high:g}",
            "why": "Such a number often means 'not known', and it pulls the average away.",
            "steps": [{"op": "blank", "columns": columns, "values": codes}],
        }
    ]


def _told(item: dict) -> dict:
    return {k: v for k, v in item.items() if k != "between"}


def _quoted(words: list[str], most: int = 3) -> str:
    more = len(words) - most
    return ", ".join(f'"{w}"' for w in words[:most]) + (f" and {more:,} more" if more > 0 else "")


def _pictured(store: Store, table: str, lf: pl.LazyFrame, df: pl.DataFrame, column: str) -> dict:
    """What a column looks like. An assistant hears no figure that is about a few people, nor a point that is the value
    of one of them, which `counted` finds out."""
    found = describe(df[column])
    if counted.least(store) is None:
        return found
    who = [c for c in counted.people(store, table) if c in lf.collect_schema() and c not in df.columns]
    rows = df.lazy().join(lf.select(ROW, *who), on=ROW, how="left") if who else df.lazy()
    if not counted.is_enough(store, table, rows, pl.col(column).is_not_null()):
        return {k: v for k, v in found.items() if k in ("kind", "missing", "missing_pct")}
    points = {k: v for k, v in (found.get("quantiles") or {}).items() if isinstance(v, int | float)}
    if points:
        fine = counted.on_both_sides(store, table, rows, column, [(None, v) for v in points.values()])
        found["quantiles"] = {k: v for (k, v), ok in zip(points.items(), fine, strict=True) if ok}
    return {k: v for k, v in found.items() if k not in ("min", "max")}


def _become_one(before: pl.DataFrame, after: pl.DataFrame, names: list[str]) -> dict:
    """Different values that a fix makes the same, such as "N.Y." and "NYC". That may be the aim, or a mistake."""
    out = []
    for name in names:
        pairs = pl.DataFrame({"old": before[name].cast(pl.String), "new": after[name].cast(pl.String)})
        one = pairs.lazy().drop_nulls().group_by("new", "old").agg(pl.len().alias("rows"))
        one = one.filter(pl.len().over("new") > 1).sort(["rows", "old"], descending=[True, False])
        groups = one.group_by("new", maintain_order=True).agg("old", pl.col("rows").sum()).collect()
        out += [
            {"column": name, "to": to, "from": old[:EXAMPLES], "values": len(old), "rows": rows}
            for to, old, rows in groups.sort(["rows", "new"], descending=[True, False]).iter_rows()
        ]
    return {"become_one": out[:MOST_ANSWERS], "become_one_in_all": len(out)} if out else {}


def _columns_after(store: Store, table: str, lf: pl.LazyFrame, steps: list[dict], step: dict) -> dict:
    """The columns that a new order or leaving some out would give."""
    tables.check_left_out(store, table, [*steps, step])
    names = [c for c in lf.collect_schema() if c != ROW]
    left = core.in_order(names, step)
    if left == names:
        raise PipelineError("The columns are in this order already.", "nothing")
    return {"columns_before": names, "columns_after": left, "gone": [c for c in names if c not in left]}


def _which_repeats(store: Store, table: str, lf: pl.LazyFrame, before: pl.DataFrame, step: dict) -> dict:
    """What to know before one of several repeated rows is chosen: how often the highest value is there twice, so the
    first of them stays, and how often the target is not the same in all of them."""
    same = step.get("columns") or [c for c in before.columns if c != ROW]
    out: dict = {}
    if by := step.get("by"):
        high = core.ranked(before, by)
        best = high.max() if step["keep"] == "highest" else high.min()
        groups = (
            before.lazy().group_by(same).agg((high == best).sum().alias("__best"), pl.len().alias("__rows"))
        )
        ties = groups.filter((pl.col("__rows") > 1) & (pl.col("__best") != 1))
        out["ties"] = ties.select(pl.len()).collect().item()
    roles = store.table_entry(table)["roles"]
    target = next((c for c, r in roles.items() if r == "target" and c in lf.collect_schema()), None)
    if target and target not in same:
        differs = lf.group_by(same).agg(pl.col(target).n_unique().alias("__answers"))
        differs = differs.filter(pl.col("__answers") > 1).select(pl.len()).collect().item()
        out |= {"target": target, "target_differs": differs}
    return out


def preview_step(
    store: Store, table: str, step: dict, at: int | None = None, more: list[dict] | None = None
) -> dict:
    """What one more step would do: rows before and after, changed values, and a few examples. Nothing is
    saved. With `at`, the step takes the place of that saved one, counted from 0, and sees the rows before it. `more`
    are new columns that are made together with it, such as the other parts of a text."""
    more = more or []
    if any(s.get("op") != "derive" for s in [step, *more]) and more:
        raise PipelineError("Only new columns can be looked at together.", "usage")
    entry = store.table_entry(table)
    before_it, task = entry["steps"] if at is None else entry["steps"][:at], store.manifest()["task"]
    kept = [s for s in before_it if s != step]
    tables.check_steps([*before_it, step, *more], entry["roles"], task, kept=kept)
    if step.get("op") == "python":
        raise PipelineError("A step in Python can only be saved, not previewed.")
    if step["op"] == "rename":
        if at is not None:
            raise PipelineError("Undo the old name first, then give the new one.", "usage")
        return renames.plan(store, table, step["names"])
    lf, note = _rows(store, table, True) if at is None else tables.rows_at(store, table, at, exact=True)
    if step["op"] == "columns":
        return _columns_after(store, table, lf, before_it, step) | {"note": note}
    tables.check_merges(store, table, [step], before_it)
    if step["op"] in ("cell", "fill", "blank"):
        tables.check_cells(store, table, [*before_it, step], before_it)
    names = [c for c in lf.collect_schema() if c != ROW]
    reads = core.step_columns(step) if step.get("op") in core.STEPS else set()
    made = [s["name"] for s in more]
    for other in more:
        reads = reads | (core.step_columns(other) - {step["name"], *made})
    if absent := sorted(
        c
        for c in [step.get("column"), step.get("by"), *step.get("columns", []), *step.get("take", {})]
        if c and c not in names
    ):
        raise PipelineError(f"No column named {', '.join(absent)}.", "column_missing")
    used = [c for c in names if c in reads or c == step.get("name")]
    # An unknown column gets its message from the step itself.
    before = lf.select(ROW, *(used if reads or step.get("op") != "dedupe" else names)).collect()
    try:
        seen = core.widened(before)
        if rule := step.get("formula") or step.get("only_where"):
            core.check_kinds(rule, seen.schema)
        step, types = tables.keeps_type(step, seen.schema), tables.table_types(store, table)
        if at is None:
            tables.check_replaced(step, seen.schema, types)
        after, _ = core.steps_done(before, [step, *more], types)
    except PipelineError as error:
        raise PipelineError(str(error).removeprefix("Step 1: "), error.code, error.details) from error
    repeats = _which_repeats(store, table, lf, before, step) if step["op"] == "dedupe" else {}
    lf, before, after = core.widened(lf), core.widened(before), core.widened(after)
    out = {"note": note, "rows_before": before.height, "rows_after": after.height, "changed": []}
    if step["op"] == "derive":
        out |= formulas.places(step["formula"], before)
    if step["op"] in core.ROW_REMOVING:
        out |= repeats
        if take := step.get("take"):
            stays = before.join(after.select(ROW), on=ROW, how="semi")
            now = after.sort(ROW)
            out["changed"] = [
                {"column": c, "rows": int(stays.sort(ROW)[c].ne_missing(now[c]).sum())} for c in take
            ]
        gone = before.select(ROW).join(after.select(ROW), on=ROW, how="anti")[ROW].sort().head(EXAMPLES)
        # A few of the blank columns are enough; the others say which rows these are.
        reasons = used[:3] if step["op"] == "drop_missing" else used
        shown = [*reasons, *(c for c in names if c not in used)][:8]
        examples = lf.filter(pl.col(ROW).is_in(gone.implode())).select(shown).collect()
        examples = tables.json_rows(core.as_clocks(examples, types))
        return out | {"examples": examples, "examples_are": "rows that go"}
    if step.get("only_where"):
        out["rows_meant"] = (
            core.filter_rows(before.lazy(), step["only_where"]).select(pl.len()).collect().item()
        )
    main, most, places = None, 0, None
    for name in (
        [step["name"], *made] if step["op"] == "derive" else [step.get("column"), *step.get("columns", [])]
    ):
        if name is None:
            continue
        if name not in before.columns:  # a new column: every row that gets a value
            differs = after[name].is_not_null()
        elif before.schema[name] == after.schema[name]:
            differs = before[name].ne_missing(after[name])
        elif before.schema[name].is_numeric() and after.schema[name].is_numeric():  # an average has decimals
            differs = before[name].cast(pl.Float64).ne_missing(after[name].cast(pl.Float64))
        else:
            differs = before[name].cast(pl.String).ne_missing(after[name].cast(pl.String))
        rows = int(differs.sum())
        out["changed"].append({"column": name, "rows": rows})
        if main is None or rows > most:
            main, most, places = name, rows, differs
    if step["op"] in ("replace", "tidy", "letters"):
        shown = (core.as_clocks(df, types) for df in (before, after))
        out |= _become_one(*shown, [c["column"] for c in out["changed"] if c["rows"]])
    if step["op"] == "fill":
        out["still_blank"] = sum(after[c].null_count() for c in step["columns"])
        if step.get("how") == "same":
            keys = step["within"]
            named = pl.all_horizontal(pl.col(k).is_not_null() for k in keys)
            unsure = [
                (pl.col(c).is_null() & named & (pl.col(c).drop_nulls().n_unique().over(keys) > 1))
                .sum()
                .alias(c)
                for c in step["columns"]
            ]
            out["disagree"] = sum(before.select(unsure).row(0))
    if more:
        names = [step["name"], *made]
        rows = after.filter(pl.any_horizontal(pl.col(n).is_not_null() for n in names))
        shown = rows.select(*[c for c in used if c not in names][:3], *names).unique(maintain_order=True)
        return out | {
            "examples": tables.json_rows(core.as_clocks(shown.head(EXAMPLES), types)),
            "examples_are": "new columns",
        }
    here = after.filter(places).select(*[c for c in used if c != main][:5], pl.col(main).alias("after"))
    if main in before.columns:
        here = here.with_columns(before.filter(places)[main].alias("before"))
    different = here.unique(maintain_order=True).head(EXAMPLES)
    order = [c for c in different.columns if c not in ("before", "after")]
    order += [c for c in ("before", "after") if c in different.columns]
    pictures = {"after": _pictured(store, table, lf, after, main)}
    if main in before.columns:
        pictures["before"] = _pictured(store, table, lf, before, main)
    named = {**types, **{c: types[main] for c in ("before", "after") if main in types}}
    examples = tables.json_rows(core.as_clocks(different.select(order), named))
    return out | {"examples": examples, "examples_are": "values that change", "column": main, **pictures}
