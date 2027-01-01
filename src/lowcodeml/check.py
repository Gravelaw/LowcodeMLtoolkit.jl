"""Data contracts: does this file still look the way the consumer needs it to?"""

from __future__ import annotations

import difflib
import re
import tempfile
import tomllib
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import polars as pl
import tomli_w

from . import counted
from . import data as tables
from . import portable as core
from . import rules as table_rules
from .portable import ROW, PipelineError
from .project import Store
from .scoring import open_source
from .typed import command

VALUES = ("min", "max", "allowed", "pattern")
KEYS = {
    "table": {"name", "key", "extra_columns"},
    "rows": {"min", "expected", "max_drop_pct"},
    "columns": {"type", "max_missing_pct", "optional", "labels", *VALUES},
    "freshness": {"column", "max_age"},
}
_AGE = re.compile(r"(\d+)\s*(m|h|d)")


def draft_contract(store: Store, table: str) -> str:
    """A starting contract from an imported table. Meant to be edited and kept in version control."""
    lf, _ = tables.scoped_scan(store, table, "all")
    now, types = tables.names_now(store, table), tables.file_types(store, table)  # a file has its own names
    in_file, uses = {n: c for c, n in now.items()}, store.table_entry(table)["roles"]
    roles = {in_file.get(c, c): r for c, r in uses.items()}
    nulls = lf.select(pl.col(now[c]).is_null().mean().alias(c) for c in types).collect().row(0, named=True)
    rows = tables.table_meta(store, table)["rows"]  # as a file has them, before any fix
    key = [c for c, r in roles.items() if r == "id"]
    contract = {
        "table": {"name": table, "key": key, "extra_columns": "warn"},
        "rows": {"min": 1, "expected": rows, "max_drop_pct": 50},  # a file that was cut off fails
        "columns": {
            c: {"type": t, "max_missing_pct": 0 if not nulls[c] else min(100, round(nulls[c] * 100 + 5))}
            for c, t in types.items()
        },
    }
    for column in (c for c, r in roles.items() if r in ("target", "event") and c in types):
        contract["columns"][column]["optional"] = True  # rows waiting to be scored have no target yet
    if not key:
        del contract["table"]["key"]
    for column, labels in table_rules.labels(store, table).items():
        contract["columns"][column]["labels"] = labels
    limits, whole, left = table_rules.for_contract(store, table, types)
    for column, settings in limits.items():
        contract["columns"][column] |= settings
    if whole:
        contract["rules"] = whole
    said = ["# Checked with: ithax-ml check FILE --contract this.toml"]
    if left:
        said += [
            "# These rules use columns that the fixes of the table make or change, so a file cannot be checked with",
            f"# them. They are checked in the project, with: {command(None, 'rules', table)}",
            *(f"#   {' '.join(words.split())}" for words in left),
        ]
    return "\n".join(said) + "\n" + tomli_w.dumps(contract)


def _read_contract(path: str | Path) -> dict:
    """Read the rules, and refuse misspelled ones: a rule that is silently ignored protects nobody."""
    try:
        contract = tomllib.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError as error:
        raise PipelineError(f"File not found: {path}", "not_found") from error
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as error:
        raise PipelineError(f"The contract cannot be read: {error}", "usage") from error
    _known(contract, {*KEYS, "rules"}, "the contract")
    whole = contract.get("rules", [])
    if not isinstance(whole, list):
        raise PipelineError("Write each rule under its own [[rules]], with two brackets.", "usage")
    for number, rule in enumerate([*whole, *(r for _, r in _column_rules(contract))], 1):
        try:
            core.check_rule(rule)
        except PipelineError as error:
            where = f"[[rules]] number {number}" if number <= len(whole) else f"[columns.{rule['column']}]"
            raise PipelineError(f"{where}: {error}", "usage") from error
    for section, rules in contract.items():
        if section == "rules":
            continue
        if not isinstance(rules, dict) or (
            section == "columns" and not all(isinstance(r, dict) for r in rules.values())
        ):
            raise PipelineError(f"[{section}] must hold name = value lines.", "usage")
        for where, group in rules.items() if section == "columns" else [(section, rules)]:
            _known(group, KEYS[section], f"[{section}.{where}]" if section == "columns" else f"[{section}]")
    if "max_drop_pct" in contract.get("rows", {}) and "expected" not in contract["rows"]:
        raise PipelineError("rows.max_drop_pct also needs rows.expected.", "usage")
    if "freshness" in contract and set(contract["freshness"]) != KEYS["freshness"]:
        raise PipelineError("[freshness] needs both column and max_age.", "usage")
    return contract


def _column_rules(contract: dict) -> list[tuple[str, dict]]:
    """The limits, allowed labels and patterns that stand with a column, as rules, with the name of the check."""
    found = []
    columns = contract.get("columns", {})
    for column, given in columns.items() if isinstance(columns, dict) else ():
        given = given if isinstance(given, dict) else {}
        limits = {k: given[k] for k in ("min", "max") if k in given}
        for name, settings in [("range", limits), *((k, {k: given[k]}) for k in VALUES[2:] if k in given)]:
            if settings:
                found.append((f"{column}.{name}", {"column": column, **settings, "level": "stop"}))
    return found


def _known(given: dict, allowed: set[str], where: str) -> None:
    for key in given:
        if key not in allowed:
            near = difflib.get_close_matches(key, allowed, n=1)
            hint = f"Did you mean '{near[0]}'?" if near else f"Known: {', '.join(sorted(allowed))}."
            raise PipelineError(f"Unknown setting '{key}' in {where}. {hint}", "usage")


def check_file(
    source: str | Path,
    contract_path: str | Path,
    options: dict | None = None,
    people: Callable[[list[str]], list[str]] | None = None,
) -> dict:
    """Run every check and report all problems at once. Never changes or repairs the data.

    `options` are the import options (sheet, header_row, separator, encoding, sql). `people` says which of the columns
    of the file name people: then each check that rows break also says how many people they are about.
    """
    contract = _read_contract(contract_path)
    checks: list[dict] = []

    def add(check: str, passed: bool, expected, actual, *, level: str = "fail", **more) -> None:
        checks.append(
            {
                "check": check,
                "status": "pass" if passed else level,
                "expected": expected,
                "actual": actual,
                **more,
            }
        )

    with tempfile.TemporaryDirectory(prefix="lowcodeml-") as folder:
        lf, origin = open_source(Path(source), Path(folder), options or {})
        schema = lf.collect_schema()
        present = [c for c in schema if c != ROW]
        who = people(present) if people else None

        def behind(rows: pl.LazyFrame, broken: pl.Expr) -> dict:
            if who is None:
                return {}
            found = lf.join(rows.filter(broken).select(ROW), on=ROW, how="semi")
            return {"people": found.select(counted.size(who)).collect(engine="streaming").item()}

        def misfit(column: str, kind: str) -> pl.Expr:
            there = core._had_value(column, schema[column])
            return there & core.cast_expr(column, kind, schema[column]).is_null()

        wanted = contract.get("columns", {})
        missing = [c for c, rule in wanted.items() if c not in present and not rule.get("optional")]
        extra = [c for c in present if c not in wanted]
        hints = {c: near[0] for c in missing if (near := _similar(c, extra))}
        add("columns.missing", not missing, [], missing, **({"looks_renamed": hints} if hints else {}))
        policy = contract.get("table", {}).get("extra_columns", "warn")
        if policy != "allow":
            add("columns.extra", not extra, [], extra, level="fail" if policy == "fail" else "warn")

        rows = lf.select(pl.len()).collect(engine="streaming").item()
        limits = contract.get("rows", {})
        if "min" in limits:
            add("rows.min", rows >= limits["min"], limits["min"], rows)
        if "expected" in limits and "max_drop_pct" in limits:
            drop = round(100 * (1 - rows / max(limits["expected"], 1)), 1)
            add("rows.max_drop_pct", drop <= limits["max_drop_pct"], limits["max_drop_pct"], drop)

        types = {c: r["type"] for c, r in wanted.items() if "type" in r and c in present}
        for column, kind in types.items():
            if kind not in core.TYPES:
                raise PipelineError(f"The contract uses an unknown type '{kind}' for '{column}'.", "usage")
        known = {c: {"labels": list(map(str, r["labels"]))} for c, r in wanted.items() if "labels" in r}
        compared = core.compare(lf, {c: types.get(c, "category") for c in {**types, **known}}, known)
        failures = compared["misfits"]
        for column, kind in types.items():
            stored = schema[column]
            wrong_kind = stored != pl.String and not _storage_fits(stored, kind)
            bad = failures.get(column, {}).get("count", 0)
            if wrong_kind:
                add(f"{column}.type", False, kind, f"stored as {stored}")
            else:
                rows_at = [e["row"] for e in failures.get(column, {}).get("examples", [])][:5]
                add(
                    f"{column}.type",
                    not bad,
                    kind,
                    f"{bad:,} value(s) do not fit" if bad else kind,
                    **({"rows": rows_at} | behind(lf, misfit(column, kind)) if bad else {}),
                )
        empty = {
            c: lf.select(core._had_value(c, schema[c]).not_().mean())
            for c, r in wanted.items()
            if "max_missing_pct" in r and c in present
        }
        for (column, _), frame in zip(empty.items(), pl.collect_all(list(empty.values())), strict=True):
            share = round(100 * (frame.item() or 0), 2)
            limit = wanted[column]["max_missing_pct"]
            blank = core._had_value(column, schema[column]).not_()
            add(f"{column}.missing_pct", share <= limit, limit, share, **(behind(lf, blank) if share else {}))
        key = contract.get("table", {}).get("key", [])
        if absent := [k for k in key if k not in present]:
            add("key.unique", False, 0, f"missing: {', '.join(absent)}")
        elif key:
            duplicates = rows - lf.select(pl.struct(key).n_unique()).collect(engine="streaming").item()
            twice = behind(lf, pl.struct(key).is_duplicated()) if duplicates else {}
            add("key.unique", duplicates == 0, 0, duplicates, **twice)
        for column in (c for c in known if c in present):
            new = compared["labels"].get(column, {"count": 0, "rows": 0, "labels": []})
            shown = (
                f"{new['count']:,} new: {', '.join(new['labels'][:5])}" if new["count"] else "no new labels"
            )
            add(f"{column}.labels", not new["count"], "the labels known before", shown, level="warn")
        _rules(core.cast_table(lf, types, exact=True), contract, wanted, add, behind)
        fresh = contract.get("freshness")
        if fresh:
            _freshness(lf, schema, fresh, wanted.get(fresh["column"], {}).get("type"), add)

    failed = [c for c in checks if c["status"] == "fail"]
    warned = [c for c in checks if c["status"] == "warn"]
    return {
        "status": "fail" if failed else "warn" if warned else "pass",
        "input": origin["name"],
        "input_sha256": origin["sha256"],
        "contract_sha256": core.sha256_file(contract_path),
        "rows": rows,
        "checks": checks,
    }


def _rules(typed: pl.LazyFrame, contract: dict, wanted: dict, add, behind) -> None:
    """Rows that break a rule, counted in the types of the contract. Only a rule that says stop makes a file fail."""
    named = [*_column_rules(contract), *((None, r) for r in contract.get("rules", []))]
    schema = typed.collect_schema()
    # A missing column is told already, unless it may be missing: then its limits have nothing to look at.
    named = [(n, r) for n, r in named if n is None or r["column"] in schema]
    if not named:
        return
    for (name, rule), found in zip(named, core.check_rules(typed, [r for _, r in named], 5), strict=True):
        name, level = name or f"rule: {found['rule']}", "fail" if found["level"] == "stop" else "warn"
        if "not_checked" in found:
            free = all(wanted.get(c, {}).get("optional") for c in found["columns"] if c not in schema)
            free = free and not set(found["columns"]) <= set(schema)
            add(
                name,
                False,
                "checked",
                f"not checked: {found['not_checked']}",
                level="warn" if free else level,
            )
            continue
        expected = f"at most {found['share']:g}% of rows" if found["share"] else "no rows"
        rows = f"{found['rows']:,} of {found['of']:,} rows break it" if found["rows"] else "no rows"
        at = {}
        if found["rows"]:
            at = {"rows": [e["row"] for e in found["examples"]]}
            at |= behind(typed, core.rule_tests(rule, schema)[0])
        add(name, not found["broken"], expected, rows, level=level, **at)


def _similar(name: str, others: list[str]) -> list[str]:
    folded = {re.sub(r"[^a-z0-9]", "", o.lower()): o for o in others}
    key = re.sub(r"[^a-z0-9]", "", name.lower())
    return [folded[m] for m in difflib.get_close_matches(key, folded, n=1, cutoff=0.6)]


def similar_names(name: str, others: list[str]) -> list[str]:
    """Columns that may be the same one under another name: spelled alike, or with this name in theirs."""
    within = [o for o in others if min(len(name), len(o)) > 2]
    within = [o for o in within if name.lower() in o.lower() or o.lower() in name.lower()]
    return list(dict.fromkeys([*_similar(name, others), *within]))[:3]


def _storage_fits(dtype: pl.DataType, kind: str) -> bool:
    if kind in core.WHOLE_TYPES:
        return dtype.is_integer()
    if kind in core.NUMERIC_TYPES:
        return dtype.is_numeric()
    if kind in core.DATE_TYPES:
        return isinstance(dtype, pl.Datetime) if kind in core.MOMENT_TYPES else dtype == pl.Date
    if kind in core.YES_NO_TYPES:
        return dtype == pl.Boolean
    return kind in core.LABEL_TYPES  # numbers stored as numbers may be used as labels, but not as free text


def _freshness(lf: pl.LazyFrame, schema: pl.Schema, rule: dict, kind: str | None, add) -> None:
    age = _AGE.fullmatch(str(rule.get("max_age", "")).strip())
    if not age:
        raise PipelineError("freshness.max_age must look like 90m, 26h or 7d.", "usage")
    limit = timedelta(**{{"m": "minutes", "h": "hours", "d": "days"}[age[2]]: int(age[1])})
    column = rule["column"]
    if column not in schema:
        add("freshness", False, rule["max_age"], f"column '{column}' is missing")
        return
    stamp = core.cast_expr(column, kind if kind in core.DATE_TYPES else "datetime", schema[column])
    newest = lf.select(stamp.cast(pl.Datetime("us")).max()).collect().item()
    if newest is None:
        add("freshness", False, rule["max_age"], "no dates")
        return
    old = datetime.now(UTC).replace(tzinfo=None) - newest
    # A plain date can already be tomorrow in another time zone; a time may only differ by the clocks.
    ahead = timedelta(hours=14) if newest.time() == datetime.min.time() else timedelta(minutes=5)
    future = old < -ahead
    text = f"newest is {newest} UTC{', which is in the future' if future else ''}"
    add("freshness", old <= limit and not future, rule["max_age"], text)
