"""What the numbers of a column are in, for the headings of the tables in a report: "average of income (€)".

A unit is said only where it is known. An amount has the one sign that stood in its file, and a column made with
`in_unit(weight, "kg")` has that unit. Copies and new names keep it. Any other formula, SQL and a combined table lose it,
because nobody can tell what they made of the numbers.
"""

from __future__ import annotations

import ast
import re
from typing import Any

from . import data
from . import portable as core
from .portable import PipelineError
from .project import Store

# Figures in the unit of the column that they are about, by the keys of the tables that the page draws.
_OF_VALUES = {"from", "to", "mean", "median", "sd", "q1", "q3", "low", "high", "min", "max"}
_FIGURES = {
    "compare_groups": ("value", _OF_VALUES),
    "compare_visits": ("outcome", {"treated", "base", "estimate", "low", "high", "se"}),
    "explain_change": ("value", {"contribution", "from_rows", "from_average", "mix", "rate"}),
    "chart": ("up", _OF_VALUES),
}
_SUMMARY = r"(?:(?:average|mean|total|sum|median|middle value|min|max|lowest value|highest value) of )?"
_NO_VALUES = {"rows", "unique", "count"}


def of(store: Store, table: str) -> dict[str, str]:
    """The columns of a table whose unit is known, as they are called now."""
    meta, entry = data.table_meta(store, table), store.table_entry(table)
    found = {c: signs[0] for c, signs in (meta.get("signs") or {}).items() if len(signs) == 1}
    types = {**meta["types"], **entry["types"]}
    texts = {
        c for c in found if types.get(c) not in ("amount", "amount_comma")
    }  # read later, by `amount(price)`
    units = {c: u for c, u in found.items() if c not in texts}
    signs = {c: found[c] for c in texts}
    for step in entry["steps"]:
        if step["op"] == "rename":
            units, signs = ({step["names"].get(c, c): u for c, u in one.items()} for one in (units, signs))
        elif step["op"] == "derive":
            unit = _made(step["formula"], units, signs)
            units.pop(step["name"], None)
            units |= {step["name"]: unit} if unit else {}
        elif step["op"] == "python":  # own code can change every column
            units, signs = {}, {}
    return units


def _made(formula: str, units: dict[str, str], signs: dict[str, str]) -> str | None:
    """The unit of a new column: what `in_unit` names, or that of the column it reads or copies."""
    try:
        tree = core._parse_formula(formula)
        columns = core.formula_columns(formula)
    except (PipelineError, SyntaxError):
        return None
    node: Any = getattr(tree, "body", tree)
    called = node.func.id if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) else None
    if called == "in_unit":
        given = node.args[1] if len(node.args) > 1 else None
        return given.value if isinstance(given, ast.Constant) and isinstance(given.value, str) else None
    if len(columns) != 1:
        return None
    [column] = columns
    if called == "amount":
        return signs.get(column) or units.get(column)
    return units.get(column) if isinstance(node, ast.Name) or called == "col" else None


def mark(store: Store, finding: dict) -> dict:
    """The result with the unit of each column of its tables that is in one. `heading` says it."""
    request = finding.get("request") or {}
    action, params, table = request.get("action"), request.get("params") or {}, finding.get("table")
    chart = finding.get("chart") or (params if action == "chart" else {})
    action = "chart" if finding.get("chart") else action
    if action not in ("summarize", "describe_groups", *_FIGURES) or table not in store.manifest()["tables"]:
        return finding
    units = of(store, table)
    if not units:
        return finding
    if action == "describe_groups":
        return {**finding, "rows": [_line(r, units) for r in finding.get("rows") or []]}
    asked, keys = _FIGURES.get(action, (None, set()))
    said = chart if action == "chart" else params
    about = said.get(asked) if asked else None
    if action == "chart" and not about:
        about = said.get("across")  # how the values of one number are spread
    if (said.get("summary") or said.get("how")) in _NO_VALUES:
        return finding

    def part(one: dict) -> dict:
        if not one.get("columns"):
            return one
        chances = any(
            c.get("label") == "chance" for c in one["columns"]
        )  # which group is the larger, in shares
        ends = [column(c, []).get("unit") for c in one["columns"] if c["key"] in ("v0", "v1")]
        return {**one, "columns": [c if chances else column(c, ends) for c in one["columns"]]}

    def column(one: dict, ends: list[str | None]) -> dict:
        if not one.get("num"):
            return one
        label = str(one.get("label") or one["key"])
        named = next(
            (u for c, u in units.items() if re.fullmatch(_SUMMARY + re.escape(c), label, re.I)), None
        )
        own = units.get(about) if one["key"] in keys or label == "difference" else None
        if one["key"] == "gap" and any(ends):  # between two columns: only what both are in
            own = ends[0] if ends[0] == ends[1] else None
        return {**one, "unit": named or own} if named or own else one

    out = part(finding)
    return {**out, "more": [part(p) for p in finding["more"]]} if finding.get("more") else out


def _line(row: dict, units: dict[str, str]) -> dict:
    """ "income, median (quartiles)" of a table that describes groups, with the unit behind the name."""
    name = str(row.get("name") or "")
    for column in sorted(units, key=len, reverse=True):
        if name in (f"{column}, blank", f"{column}, different values"):  # how many
            return row
        if name.startswith(f"{column}, ") and not _says(column, units[column]):
            return {**row, "name": f"{column} ({units[column]}){name[len(column) :]}"}
    return row


def _says(name: str, unit: str) -> bool:
    """Whether a name says its unit already, such as `weight_kg` or "Price (€)"."""
    return bool(re.search(rf"(?:^|[\W_]){re.escape(unit)}\W*$", name, re.I))


def heading(column: dict) -> str:
    """What stands above a column. Like `heading` in ui/core.js."""
    name = str(column.get("label") or column["key"])
    unit = column.get("unit")
    if not unit or _says(name, unit):
        return name
    return f"{name}, {unit}" if name.endswith(")") else f"{name} ({unit})"
