"""New columns of a combined table: one equation for each row of the result, such as weight / height ** 2.

Each one becomes a step of the saved table. So it is worked out again when the table is updated, in a pipeline and for
rows that a model has not seen, and it can also be changed under "Clean this table"."""

from __future__ import annotations

import polars as pl

from . import data, formulas
from . import portable as core
from .portable import PipelineError
from .project import Store
from .words import plural

MARK = {"made_in": "combine"}  # on the steps that came from here
MOST = 100


def checked(equations: list | None) -> list[dict] | None:
    if equations is None:
        return None
    if not isinstance(equations, list) or not all(isinstance(e, dict) for e in equations):
        raise PipelineError(
            'equations is a list, such as [{"name": "bmi", "formula": "weight / height ** 2"}].'
        )
    if len(equations) > MOST:
        raise PipelineError(f"At most {MOST} equations fit into one table.", "too_large")
    out: list[dict] = []
    for one in equations:
        if unknown := one.keys() - {"name", "formula"}:
            raise PipelineError(f"Unknown setting of an equation: {', '.join(sorted(unknown))}.")
        name = str(one.get("name") or "").strip()
        if not name or len(name) > 100 or name.startswith("__") or not name.isprintable():
            raise PipelineError("Give each new column a name of at most 100 letters.", "name")
        if name.lower() in {e["name"].lower() for e in out}:
            raise PipelineError(
                f"Two new columns are called {name}. Give one of them another name.", "exists"
            )
        out.append({"name": name, "formula": str(one.get("formula") or "")})
    return out


def add(
    store: Store, base: str | None, rows: pl.DataFrame, equations: list[dict]
) -> tuple[pl.DataFrame, list[dict]]:
    """The rows of a preview with the new columns, and for each what `formulas.look` says about it. One that does not
    work is left out and says what is `wrong`. An equation can use those before it."""
    roles = store.table_entry(base)["roles"] if base else {}
    roles = {c: r for c, r in roles.items() if c in rows.columns}
    task, out = store.manifest()["task"], []
    for i, one in enumerate(equations):
        name, formula = one["name"], one["formula"]
        if taken := next((c for c in rows.columns if c.lower() == name.lower()), None):
            out.append(
                {
                    **one,
                    "wrong": f"There is a column called {taken} already. Choose another name.",
                    "at": None,
                }
            )
            continue
        found = formulas.look(formula, rows.lazy(), roles, task)
        if "wrong" in found:
            later = {e["name"] for e in equations[i:]}
            try:
                missing = sorted(core.formula_columns(formula) & later - set(rows.columns))
            except PipelineError:
                missing = []
            if missing:
                itself = missing == [name]
                found["wrong"] = (
                    f"{name} cannot use itself."
                    if itself
                    else f"{missing[-1] if missing[-1] != name else missing[0]} comes after {name}. An equation can use the "
                    "new columns above it."
                )
        else:
            rows, _ = core.apply_steps(rows, [{"op": "derive", "name": name, "formula": formula}])
        out.append({**one, **found})
    return rows, out


def refuse_wrong(found: list[dict]) -> None:
    for one in found:
        if "wrong" in one:
            raise PipelineError(f"The new column {one['name']}: {one['wrong']}", "formula")


def of_table(store: Store, table: str) -> list[dict]:
    """The equations of a saved table, as its steps say today."""
    steps = store.table_entry(table)["steps"]
    return [{"name": s["name"], "formula": s["formula"]} for s in steps if s.get("made_in") == "combine"]


def keep(store: Store, table: str, equations: list[dict]) -> list[str]:
    """Make the equations the steps of a table that was just saved, in place of those from before. Says how many
    results are blank."""
    steps, new = [], {e["name"]: e for e in equations}
    for step in store.table_entry(table)["steps"]:
        if step.get("made_in") != "combine":
            steps.append(step)
        elif one := new.pop(step["name"], None):  # where it was, because later steps may need it
            steps.append({**step, "formula": one["formula"]})
    in_order = [e["name"] for e in equations]
    kept = [s["name"] for s in steps if s.get("made_in") == "combine"]
    if kept != [n for n in in_order if n not in new]:  # another order: one may use the other
        steps, new = [s for s in steps if s.get("made_in") != "combine"], {e["name"]: e for e in equations}
    steps += [{"op": "derive", "name": e["name"], "formula": e["formula"], **MARK} for e in new.values()]
    if steps != store.table_entry(table)["steps"]:
        data.set_steps(store, table, steps)
    return blanks(store, table)


def blanks(store: Store, table: str) -> list[str]:
    names = [e["name"] for e in of_table(store, table)]
    rows = data.scoped_scan(store, table)[0]
    names = [n for n in names if n in rows.collect_schema().names()]
    if not names:
        return []
    counts = (
        rows.select(pl.len().alias("__rows"), pl.col(names).null_count())
        .collect(engine="streaming")
        .row(0, named=True)
    )
    return [blank_words(n, counts[n], counts["__rows"]) for n in names if counts[n]]


def blank_words(name: str, blank: int, rows: int) -> str:
    return (
        f"{name} is blank in {blank:,} of {plural(rows, 'row')}, because a part of its equation is blank there or it "
        "would divide by zero."
    )
