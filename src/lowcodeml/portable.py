"""The pipeline itself: from a data file to predictions.

RULE: import nothing from lowcodeml here. This file is stored with every run and copied unchanged into
every exported project, which is why the app and the exported script cannot give different answers.
Only the standard library, numpy, polars, scikit-learn, lightgbm and (optionally) xgboost are allowed.

Two kinds of step, never mixed:
  table steps  (derive, filter, replace, dedupe, python) run before the split and learn nothing from data
  preparation  (impute, encode, scale) learns its parameters from training rows only
"""

from __future__ import annotations

import ast
import hashlib
import importlib.util
import json
import math
import re
import warnings
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np
import polars as pl

FORMAT = 1
ROW = "__row"
FOLD = "__fold"
TEST = -1  # fold number of rows set aside for the final evaluation

NULL_TOKENS = ["", "na", "n/a", "nan", "null", "none", "#n/a", "-", "?"]
TYPES = {
    "integer": "whole numbers",
    "number": "decimal numbers",
    "amount": "numbers written with symbols, such as $1,200.50 or 12%",
    "amount_comma": "numbers with a decimal comma, such as 1.200,50 or € 12,5",
    "boolean": "yes or no",
    "date": "dates written year first, or with month names",
    "date_dmy": "dates written day first, 31/12/2024",
    "date_mdy": "dates written month first, 12/31/2024",
    "datetime": "date and time; time zones are converted to UTC",
    "category": "labels with a limited set of values",
    "text": "free text or codes, kept exactly as written",
}
NUMERIC_TYPES = {"integer", "number", "amount", "amount_comma"}
DATE_TYPES = {"date", "date_dmy", "date_mdy", "datetime"}


class PipelineError(ValueError):
    """A problem the user can fix. `details` holds rows or columns that explain it."""

    def __init__(self, message: str, code: str = "invalid", details: list[dict] | None = None):
        super().__init__(message)
        self.code = code
        self.details = details or []


# ---------------------------------------------------------------- reading and types


def sha256_file(path: str | Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while chunk := handle.read(8 << 20):
            digest.update(chunk)
    return digest.hexdigest()


def scan(path: str | Path, dialect: dict | None = None) -> pl.LazyFrame:
    """Lazily read a CSV (every column as text) or Parquet file and number its rows from 0."""
    path = Path(path)
    if path.suffix.lower() == ".parquet":
        return pl.scan_parquet(path, glob=False).with_row_index(ROW).with_columns(pl.col(ROW).cast(pl.Int64))
    dialect = dialect or {}
    return pl.scan_csv(
        path,
        separator=dialect.get("separator", ","),
        quote_char=dialect.get("quote", '"'),
        skip_lines=dialect.get("skip_rows", 0),  # plain lines: a title row may hold a lone quote
        infer_schema=False,
        row_index_name=ROW,
        new_columns=dialect.get("columns"),
        glob=False,
    ).with_columns(pl.col(ROW).cast(pl.Int64))


def clean_text(name: str) -> pl.Expr:
    value = pl.col(name).cast(pl.String).str.strip_chars()
    return pl.when(value.str.to_lowercase().is_in(NULL_TOKENS)).then(None).otherwise(value)


def _plain_number(value: pl.Expr, comma: bool) -> pl.Expr:
    """Text such as "$1,200.50" or "1.200,50" as "1200.50". Separators in odd places do not fit: null."""
    value = value.str.replace_all(r"[$€£¥₹%\s]", "").str.replace(r"^\((.*)\)$", "-$1")
    if comma:
        fits = value.str.contains(r"^[+-]?(\d{1,3}(\.\d{3})+|\d+)(,\d+)?$")
        plain = value.str.replace_all(".", "", literal=True).str.replace(",", ".", literal=True)
    else:  # groups of two are Indian: 12,34,567
        fits = ~value.str.contains(",", literal=True) | value.str.contains(
            r"^[+-]?\d{1,3}(,\d{2,3})*,\d{3}(\.\d+)?$"
        )
        plain = value.str.replace_all(",", "", literal=True)
    return pl.when(fits).then(plain)


def _parse_dates(value: pl.Expr, formats: list[str]) -> pl.Expr:
    return pl.coalesce([value.str.to_date(f, strict=False) for f in formats])


def cast_expr(name: str, kind: str, dtype: pl.DataType) -> pl.Expr:
    """Turn a source column into `kind`. Values that do not fit become null; `cast_failures` counts them."""
    if kind not in TYPES:
        raise PipelineError(f"Unknown type '{kind}' for column '{name}'. Use one of: {', '.join(TYPES)}.")
    source = pl.col(name)
    if dtype.is_numeric() and kind in NUMERIC_TYPES:
        if kind == "integer":
            whole = source.cast(pl.Int64, strict=False)
            return pl.when(whole == source).then(whole).otherwise(None).alias(name)
        out = source.cast(pl.Float64, strict=False)
        return pl.when(out.is_finite()).then(out).otherwise(None).alias(name)
    if dtype == pl.Boolean and kind == "boolean":
        return source
    if dtype == pl.Date and kind in DATE_TYPES:
        return (source.cast(pl.Datetime("us")) if kind == "datetime" else source).alias(name)
    if isinstance(dtype, pl.Datetime) and kind in DATE_TYPES:
        stamp = source
        if dtype.time_zone:
            stamp = stamp.dt.convert_time_zone("UTC").dt.replace_time_zone(None)
        stamp = stamp.dt.cast_time_unit("us")
        return (stamp if kind == "datetime" else stamp.dt.date()).alias(name)

    value = clean_text(name)
    if dtype.is_float():  # labels 1, 2, 3 become 1.0, 2.0, 3.0 in files where a blank forced decimals
        whole = (source == source.floor()) & (source.abs() < 2**53)
        value = pl.when(whole).then(source.cast(pl.Int64, strict=False).cast(pl.String)).otherwise(value)
    if kind == "integer":
        out = value.cast(pl.Int64, strict=False)
    elif kind in NUMERIC_TYPES:
        if kind != "number":
            value = _plain_number(value, comma=kind == "amount_comma")
        out = value.cast(pl.Float64, strict=False)
        out = pl.when(out.is_finite()).then(out).otherwise(None)
    elif kind == "boolean":
        lower = value.str.to_lowercase()
        out = (
            pl.when(lower.is_in(["true", "t", "yes", "y", "1"]))
            .then(True)
            .when(lower.is_in(["false", "f", "no", "n", "0"]))
            .then(False)
            .otherwise(None)
        )
    elif kind == "date":
        out = _parse_dates(value, ["%Y-%m-%d", "%Y/%m/%d", "%d %b %Y", "%d %B %Y", "%b %d, %Y", "%d-%b-%Y"])
    elif kind == "date_dmy":
        out = _parse_dates(value, ["%d/%m/%Y", "%d-%m-%Y", "%d.%m.%Y", "%Y-%m-%d"])
    elif kind == "date_mdy":
        out = _parse_dates(value, ["%m/%d/%Y", "%m-%d-%Y", "%Y-%m-%d"])
    elif kind == "datetime":
        plain = ["%Y-%m-%dT%H:%M:%S%.f", "%Y-%m-%d %H:%M:%S%.f", "%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M"]
        zoned = value.str.replace(r"Z$", "+0000")
        attempts = [value.str.to_datetime(f, strict=False, time_unit="us") for f in plain]
        attempts += [
            zoned.str.to_datetime(f, strict=False, time_unit="us")
            .dt.convert_time_zone("UTC")
            .dt.replace_time_zone(None)
            for f in ("%Y-%m-%dT%H:%M:%S%.f%z", "%Y-%m-%d %H:%M:%S%.f%z")
        ]
        attempts.append(value.str.to_date("%Y-%m-%d", strict=False).cast(pl.Datetime("us")))
        out = pl.coalesce(attempts)
    else:
        out = value
    return out.alias(name)


def _had_value(name: str, dtype: pl.DataType) -> pl.Expr:
    return pl.col(name).is_not_null() if dtype != pl.String else clean_text(name).is_not_null()


def require_columns(schema: pl.Schema, types: dict[str, str]) -> None:
    missing = [c for c in types if c not in schema]
    if missing:
        raise PipelineError(
            f"Missing column{'s' if len(missing) > 1 else ''}: {', '.join(missing)}.",
            "column_missing",
            [{"column": c, "message": "column is missing"} for c in missing],
        )


def cast_table(lf: pl.LazyFrame, types: dict[str, str]) -> pl.LazyFrame:
    schema = lf.collect_schema()
    require_columns(schema, types)
    return lf.select([pl.col(ROW), *(cast_expr(c, k, schema[c]) for c, k in types.items())])


def cast_failures(lf: pl.LazyFrame, types: dict[str, str], limit: int = 20) -> dict[str, dict]:
    """Values that were present but do not fit the chosen type, with row numbers (1 = first data row)."""
    schema = lf.collect_schema()
    checks = {
        c: _had_value(c, schema[c]) & cast_expr(c, k, schema[c]).is_null()
        for c, k in types.items()
        if k not in ("text", "category")
    }
    if not checks:
        return {}
    counts = (
        lf.select([e.sum().alias(c) for c, e in checks.items()])
        .collect(engine="streaming")
        .row(0, named=True)
    )
    report = {}
    for column, count in counts.items():
        if count:
            sample = (
                lf.filter(checks[column])
                .select(pl.col(ROW) + 1, pl.col(column).cast(pl.String))
                .head(limit)
                .collect()
            )
            report[column] = {
                "count": int(count),
                "examples": [{"row": r, "value": v} for r, v in sample.iter_rows()],
            }
    return report


# ---------------------------------------------------------------- table steps

_BINARY = {
    ast.Add: lambda a, b: a + b,
    ast.Sub: lambda a, b: a - b,
    ast.Mult: lambda a, b: a * b,
    ast.Div: lambda a, b: a / b,
    ast.FloorDiv: lambda a, b: a // b,
    ast.Mod: lambda a, b: a % b,
    ast.Pow: lambda a, b: a**b,
}
_COMPARE = {
    ast.Eq: lambda a, b: a == b,
    ast.NotEq: lambda a, b: a != b,
    ast.Lt: lambda a, b: a < b,
    ast.LtE: lambda a, b: a <= b,
    ast.Gt: lambda a, b: a > b,
    ast.GtE: lambda a, b: a >= b,
}


def _text(value: pl.Expr) -> pl.Expr:
    return value.cast(pl.String)


def _date(text: str) -> pl.Expr:
    """`date("2024-02-01")`, or with a time: `date("2024-02-01 08:30")`."""
    try:
        moment = datetime.fromisoformat(text)
    except (TypeError, ValueError):
        raise PipelineError(f"Write dates as year-month-day, for example 2024-02-01, not {text!r}.") from None
    return pl.lit(moment.replace(tzinfo=None) if len(text) > 10 else moment.date())


# Every function works on one row at a time, so none of them can leak information between rows.
FUNCTIONS = {
    "log": lambda a: a.log(),
    "log1p": lambda a: a.log1p(),
    "exp": lambda a: a.exp(),
    "sqrt": lambda a: a.sqrt(),
    "abs": lambda a: a.abs(),
    "round": lambda a, digits=0: a.round(digits),
    "min": lambda *a: pl.min_horizontal(*a),
    "max": lambda *a: pl.max_horizontal(*a),
    "lower": lambda a: _text(a).str.to_lowercase(),
    "upper": lambda a: _text(a).str.to_uppercase(),
    "strip": lambda a: _text(a).str.strip_chars(),
    "length": lambda a: _text(a).str.len_chars(),
    "contains": lambda a, part: _text(a).str.contains(part, literal=True),
    "extract": lambda a, pattern: _text(a).str.extract(pattern, 1),
    "replace": lambda a, old, new: _text(a).str.replace_all(old, new, literal=True),
    "concat": lambda *a: pl.concat_str([_text(x) for x in a]),
    "date": _date,
    "year": lambda a: a.dt.year(),
    "month": lambda a: a.dt.month(),
    "day": lambda a: a.dt.day(),
    "weekday": lambda a: a.dt.weekday(),
    "hour": lambda a: a.dt.hour(),
    "days_between": lambda a, b: (b.cast(pl.Date) - a.cast(pl.Date)).dt.total_days(),
    "is_missing": lambda a: a.is_null(),
    "if_missing": lambda a, b: pl.coalesce(a, b),
    "if_else": lambda test, yes, no: pl.when(test).then(yes).otherwise(no),
    "number": lambda a: a.cast(pl.Float64, strict=False),
    "text": _text,
}
_PLAIN_ARGUMENTS = {"date": {0}, "round": {1}, "contains": {1}, "extract": {1}, "replace": {1, 2}}


# Text in quotes is left alone; [Column name] becomes col("Column name"); a list after `in` stays a list.
_BRACKETS = re.compile(
    r"""("(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|\bin\s*\[[^\]]*\])|\[([^\[\]]+)\]""",
)


def _parse_formula(formula: str) -> ast.expr:
    source = _BRACKETS.sub(lambda m: m.group(1) or f"col({m.group(2)!r})", formula.strip())
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")  # a pattern such as "\." is fine here
            return ast.parse(source, mode="eval").body
    except (SyntaxError, ValueError, RecursionError, MemoryError) as error:
        raise PipelineError(f"Cannot read the formula: {formula[:200]}") from error


def formula_columns(formula: str) -> set[str]:
    """Names of the columns a formula reads."""
    found = set()
    for node in ast.walk(_parse_formula(formula)):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "col":
            if len(node.args) != 1 or not isinstance(node.args[0], ast.Constant):
                raise PipelineError('col(...) takes one column name in quotes, such as col("Total due").')
            found.add(str(node.args[0].value))
        elif isinstance(node, ast.Name) and node.id not in FUNCTIONS and node.id != "col":
            found.add(node.id)
    return found


def compile_formula(formula: str, schema: pl.Schema) -> pl.Expr:
    """Compile a formula such as `if_else(age < 18, "child", "adult")` or `[Total due] / items`.

    Text next to a date column is read as a date, so `day >= "2024-02-01"` works as it does in SQL."""

    def is_date(node: ast.expr) -> bool:
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "col":
            node = (
                ast.Name(str(node.args[0].value))
                if len(node.args) == 1 and isinstance(node.args[0], ast.Constant)
                else node
            )
        return isinstance(node, ast.Name) and node.id in schema and schema[node.id].is_temporal()

    def side(node: ast.expr, other: ast.expr) -> pl.Expr:
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and is_date(other):
            return _date(node.value)
        return walk(node)

    def literal(value: Any) -> pl.Expr:
        return pl.lit(value)

    def walk(node: ast.expr) -> pl.Expr:
        if isinstance(node, ast.Constant) and isinstance(node.value, str | int | float | bool | None):
            return literal(node.value)
        if isinstance(node, ast.Name):
            return column(node.id)
        if isinstance(node, ast.BinOp) and type(node.op) in _BINARY:
            return _BINARY[type(node.op)](walk(node.left), walk(node.right))
        if isinstance(node, ast.UnaryOp):
            inner = walk(node.operand)
            if isinstance(node.op, ast.USub):
                return -inner
            if isinstance(node.op, ast.Not):
                return ~inner
        if isinstance(node, ast.BoolOp):
            parts = [walk(v) for v in node.values]
            return pl.all_horizontal(parts) if isinstance(node.op, ast.And) else pl.any_horizontal(parts)
        if isinstance(node, ast.IfExp):
            return pl.when(walk(node.test)).then(walk(node.body)).otherwise(walk(node.orelse))
        if isinstance(node, ast.Compare):
            return compare(node)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and not node.keywords:
            return call(node)
        raise PipelineError(f"The formula uses something that is not supported: {ast.unparse(node)}")

    def compare(node: ast.Compare) -> pl.Expr:
        parts, left = [], node.left
        for op, right in zip(node.ops, node.comparators, strict=True):
            if isinstance(op, ast.In | ast.NotIn) and isinstance(right, ast.List | ast.Tuple):
                tests = [walk(left) == side(item, left) for item in right.elts]
                test = pl.any_horizontal(tests) if tests else pl.lit(False)
                parts.append(~test if isinstance(op, ast.NotIn) else test)
            elif type(op) in _COMPARE:
                parts.append(_COMPARE[type(op)](side(left, right), side(right, left)))
            else:
                raise PipelineError(f"Comparison not supported: {ast.unparse(node)}")
            left = right
        return parts[0] if len(parts) == 1 else pl.all_horizontal(parts)

    def call(node: ast.Call) -> pl.Expr:
        name = node.func.id
        if name == "col" and len(node.args) == 1 and isinstance(node.args[0], ast.Constant):
            return column(str(node.args[0].value))
        if name not in FUNCTIONS:
            raise PipelineError(f"Unknown function '{name}'. Available: {', '.join(sorted(FUNCTIONS))}.")
        plain = _PLAIN_ARGUMENTS.get(name, set())
        try:
            args = [ast.literal_eval(a) if i in plain else walk(a) for i, a in enumerate(node.args)]
            return FUNCTIONS[name](*args)
        except PipelineError:
            raise
        except (TypeError, ValueError) as error:
            raise PipelineError(f"Wrong arguments for {name}(...) in: {formula}") from error

    def column(name: str) -> pl.Expr:
        if name not in schema:
            raise PipelineError(f"The formula refers to '{name}', which is not a column.")
        return pl.col(name)

    try:
        return walk(_parse_formula(formula))
    except PipelineError:
        raise
    except (IndexError, TypeError, ValueError, OverflowError, RecursionError) as error:
        raise PipelineError(f"Cannot read the formula: {formula[:200]}") from error


def filter_rows(lf: pl.LazyFrame, formula: str) -> pl.LazyFrame:
    """Rows where a formula is true. A formula that cannot work on this table is refused here, in words."""
    schema = lf.collect_schema()
    test = compile_formula(formula, schema)
    try:
        kind = pl.DataFrame(schema=schema).select(test.alias("test")).schema["test"]
    except pl.exceptions.PolarsError as error:
        raise PipelineError(
            f"This filter mixes types that cannot be compared: {formula}. Text needs quotes, numbers do not."
        ) from error
    if kind != pl.Boolean:
        raise PipelineError(f"A filter must be true or false for each row, such as age > 30. Got: {formula}")
    return lf.filter(test)


STEPS = {"derive", "filter", "replace", "dedupe", "python"}
ROW_REMOVING = {"filter", "dedupe"}  # applied to training data only: scoring must answer every row


def step_columns(step: dict) -> set[str] | None:
    """Columns a step reads, or None when that cannot be known (python steps)."""
    op = step["op"]
    if op in ("derive", "filter"):
        return formula_columns(step["formula"])
    if op == "replace":
        return {step["column"]}
    return set(step.get("columns", [])) if op == "dedupe" else None


def apply_steps(df: pl.DataFrame, steps: list[dict], *, scoring: bool = False, code: Path | None = None):
    """Run table steps in order. Returns the table and a before/after row count for each step."""
    log = []
    for number, step in enumerate(steps, 1):
        before, op = df.height, step.get("op")
        try:
            if op not in STEPS:
                raise PipelineError(f"Unknown step '{op}'. Use one of: {', '.join(sorted(STEPS))}.")
            if scoring and op in ROW_REMOVING:
                log.append({"step": number, "op": op, "before": before, "after": before, "skipped": True})
                continue
            if op == "derive":
                df = df.with_columns(compile_formula(step["formula"], df.schema).alias(step["name"]))
            elif op == "filter":
                df = filter_rows(df.lazy(), step["formula"]).collect()
            elif op == "replace":
                old, new = list(step["values"]), list(step["values"].values())
                column = pl.col(step["column"]).cast(pl.String)
                df = df.with_columns(column.replace(old, new).alias(step["column"]))
            elif op == "dedupe":
                subset = step.get("columns") or [c for c in df.columns if c != ROW]
                df = df.unique(subset=subset, keep="first", maintain_order=True)
            else:
                df = _python_step(df, step, code)
        except PipelineError as error:
            raise PipelineError(f"Step {number}: {error}", error.code, error.details) from error
        except (pl.exceptions.PolarsError, KeyError) as error:
            raise PipelineError(f"Step {number} ({op}) failed: {error}") from error
        log.append({"step": number, "op": op, "before": before, "after": df.height})
    return df, log


def _python_step(df: pl.DataFrame, step: dict, code: Path | None) -> pl.DataFrame:
    if code is None or not Path(code).is_file():
        raise PipelineError("this step needs steps.py in the project folder.")
    spec = importlib.util.spec_from_file_location("project_steps", code)
    module = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
        function = getattr(module, step["function"], None)
        if function is None:
            raise PipelineError(f"steps.py has no function '{step['function']}'.")
        out = function(df)
    except (PipelineError, MemoryError):
        raise
    except Exception as error:  # any mistake in the user's own code
        raise PipelineError(
            f"{step['function']} in steps.py failed: {type(error).__name__}: {error}"
        ) from error
    if not isinstance(out, pl.DataFrame) or ROW not in out.columns or not out[ROW].equals(df[ROW]):
        raise PipelineError(
            f"{step['function']} must return a DataFrame with the same rows in the same order."
        )
    return out


# ---------------------------------------------------------------- splitting

STRATEGIES = {
    "random": "rows are shuffled",
    "stratified": "each fold has the same share of each class",
    "group": "all rows of a group stay together",
    "time": "validation rows always come after the rows trained on",
}


def assign_folds(df: pl.DataFrame, split: dict, target: str) -> np.ndarray:
    """Give each row a fold number, or TEST. Depends only on the data, the settings and the seed."""
    strategy, k, seed = split["strategy"], int(split["folds"]), int(split["seed"])
    share, n = float(split["test_size"]), df.height
    if strategy not in STRATEGIES:
        raise PipelineError(f"Unknown split strategy '{strategy}'. Use one of: {', '.join(STRATEGIES)}.")
    if not 2 <= k <= 50 or not 0 <= share < 0.9:
        raise PipelineError("Use 2 to 50 folds and a test share from 0 up to 0.9.")
    if n < 2 * k:
        raise PipelineError(f"{n} rows are too few for {k} folds.")
    rng = np.random.default_rng(seed)
    folds = np.empty(n, dtype=np.int16)
    if strategy == "random":
        order = rng.permutation(n)
        n_test = round(n * share)
        folds[order[:n_test]] = TEST
        folds[order[n_test:]] = np.arange(n - n_test) % k
    elif strategy == "stratified":
        labels = df[target].cast(pl.String).to_numpy()
        offset = 0
        sizes = sorted(df[target].cast(pl.String).value_counts().iter_rows())
        rare = [f"'{label}' ({size})" for label, size in sizes if size - round(size * share) < k]
        if rare:
            raise PipelineError(
                f"Too few rows for {k} folds in {len(rare)} class(es): {', '.join(rare[:10])}. Use fewer folds, "
                "join rare classes in the source file, or leave them out with a filter step."
            )
        for label, _ in sizes:
            rows = rng.permutation(np.flatnonzero(labels == label))
            n_test = round(len(rows) * share)
            folds[rows[:n_test]] = TEST
            folds[rows[n_test:]] = (np.arange(len(rows) - n_test) + offset) % k
            offset += len(rows) - n_test
    elif strategy == "group":
        groups = df[split["group"]]
        if groups.null_count():
            raise PipelineError(f"Group column '{split['group']}' has missing values.")
        names, codes = np.unique(groups.cast(pl.String).to_numpy(), return_inverse=True)
        if len(names) < k + (1 if share else 0):
            raise PipelineError(f"{len(names)} groups are too few for {k} folds and a test set.")
        sizes = np.bincount(codes)
        order = rng.permutation(len(names))
        place, taken = np.empty(len(names), dtype=np.int16), 0
        rest = []
        for g in order:
            if share and taken + sizes[g] / 2 <= n * share and len(order) - len(rest) > k:
                place[g], taken = TEST, taken + sizes[g]
            else:
                rest.append(g)
        if share and taken == 0:  # every group is larger than the requested share: hold out the smallest
            smallest = min(rest, key=lambda g: (sizes[g], g))
            place[smallest] = TEST
            rest.remove(smallest)
        load = np.zeros(k)
        for g in sorted(
            rest, key=lambda g: -sizes[g]
        ):  # largest first keeps folds even; ties keep the shuffle
            place[g] = int(np.argmin(load))
            load[place[g]] += sizes[g]
        folds = place[codes]
    else:
        when = df[split["time"]]
        if when.null_count():
            raise PipelineError(f"Time column '{split['time']}' has missing values.")
        _, codes = np.unique(when.to_physical().to_numpy(), return_inverse=True)
        end = np.cumsum(np.bincount(codes)) / n  # share of rows up to and including each moment
        block = np.minimum((end - 1e-12) / (1 - share) * (k + 1), k + 1).astype(int)
        place = (
            np.where(end <= 1 - share + 1e-12, np.minimum(block, k), TEST) if share else np.minimum(block, k)
        )
        folds = place.astype(np.int16)[codes]  # fold 0 is training-only history; 1..k are validated in turn
        if len(set(folds.tolist()) - {TEST}) < k + 1 or (share and not (folds == TEST).any()):
            raise PipelineError(f"'{split['time']}' has too few distinct moments for {k} folds.")
    return folds


def folds_checksum(rows: np.ndarray, folds: np.ndarray) -> str:
    return hashlib.sha256(rows.astype("<i8").tobytes() + folds.astype("<i2").tobytes()).hexdigest()


def fold_masks(folds: np.ndarray, split: dict) -> list[tuple[np.ndarray, np.ndarray]]:
    """(training rows, validation rows) for each fold. Test rows are in neither."""
    k = int(split["folds"])
    if split["strategy"] == "time":
        return [((folds >= 0) & (folds < f), folds == f) for f in range(1, k + 1)]
    return [((folds >= 0) & (folds != f), folds == f) for f in range(k)]


# ---------------------------------------------------------------- preparation (learned from training rows)

DEFAULT_PREP = {
    "numeric_missing": "median",  # median | mean | zero | keep (trees only)
    "missing_flag": True,  # add a 0/1 column where training values were missing
    "scale": True,  # standardize numbers; trees ignore this, SVMs and neural networks need it
    "max_categories": 50,  # rarer labels are grouped as "(other)"
}
OTHER, MISSING = "(other)", "(missing)"
TREES = {"random_forest", "lightgbm", "xgboost"}  # they read labels as codes and need no scaling


def _as_float(column: pl.Series) -> np.ndarray:
    if column.dtype == pl.Date:
        column = column.to_physical()
    elif isinstance(column.dtype, pl.Datetime):
        column = column.dt.epoch("s") / 86400
    return column.cast(pl.Float64).to_numpy()


def _is_numeric(dtype: pl.DataType) -> bool:
    return dtype.is_numeric() or dtype == pl.Boolean or dtype.is_temporal()


def fit_prep(df: pl.DataFrame, features: list[str], prep: dict, model: str, mask: np.ndarray | None = None):
    """Learn fill values, scaling and category levels. `mask` selects the training rows."""
    prep = {**DEFAULT_PREP, **prep}
    tree = model in TREES
    keep_rows = None if mask is None else pl.Series(mask)
    state = []
    for name in features:
        column = df[name] if keep_rows is None else df[name].filter(keep_rows)
        if column.null_count() == column.len():
            state.append({"name": name, "kind": "empty"})
            continue
        if _is_numeric(column.dtype):
            values = _as_float(column.drop_nulls())
            how, had_missing = prep["numeric_missing"], column.null_count() > 0
            if how == "keep" and not tree:
                raise PipelineError(
                    "Only tree models can keep missing values. Fill them with median, mean or zero."
                )
            fill = {"median": np.median, "mean": np.mean, "zero": lambda v: 0.0, "keep": np.median}[how](
                values
            )
            full = values if not had_missing else np.append(values, np.full(column.null_count(), fill))
            scale = bool(prep["scale"]) and not tree
            spread = float(np.std(full)) if scale else 1.0
            state.append(
                {
                    "name": name,
                    "kind": "number",
                    "fill": None if how == "keep" and had_missing else float(fill),
                    "flag": bool(prep["missing_flag"]) and had_missing and how != "keep",
                    "center": float(np.mean(full)) if scale else 0.0,
                    "spread": spread if spread > 0 else 1.0,
                }
            )
        else:
            counts = (
                column.drop_nulls()
                .cast(pl.String)
                .value_counts()
                .sort(["count", name], descending=[True, False])
            )
            cap = min(int(prep["max_categories"]), 250 if tree else 10_000)
            levels = counts[name].head(cap).to_list()
            state.append(
                {
                    "name": name,
                    "kind": "codes" if tree else "onehot",
                    "levels": levels[1:] if model == "linear" else levels,
                    "reference": levels[0] if model == "linear" else None,
                    "other": counts.height > cap,
                    "missing": column.null_count() > 0,
                }
            )
    return state


def prep_names(state: list[dict]) -> list[str]:
    """Name of each matrix column, in order."""
    names = []
    for s in state:
        if s["kind"] in ("number", "codes"):
            names.append(s["name"])
            if s.get("flag"):
                names.append(f"{s['name']} is missing")
        elif s["kind"] == "onehot":
            extra = ([OTHER] if s["other"] else []) + ([MISSING] if s["missing"] else [])
            names += [f"{s['name']} = {level}" for level in [*s["levels"], *extra]]
    return names


def apply_prep(df: pl.DataFrame, state: list[dict], mask: np.ndarray | None = None):
    """Build the model matrix. Also returns how many values had a label never seen in training."""
    keep_rows = None if mask is None else pl.Series(mask)
    n = df.height if mask is None else int(mask.sum())
    width = len(prep_names(state))
    dtype = np.float64 if n * width <= 50_000_000 else np.float32
    x = np.zeros((n, width), dtype=dtype, order="F")
    unseen, j = {}, 0
    for s in state:
        if s["kind"] == "empty":
            continue
        column = df[s["name"]] if keep_rows is None else df[s["name"]].filter(keep_rows)
        if s["kind"] == "number":
            missing = column.is_null().to_numpy()
            values = np.array(_as_float(column), dtype=np.float64)
            if s["fill"] is not None:
                values[missing] = s["fill"]
            x[:, j] = (values - s["center"]) / s["spread"]
            j += 1
            if s["flag"]:
                x[:, j] = missing
                j += 1
            continue
        known = s["levels"] if s.get("reference") is None else [*s["levels"], s["reference"]]
        codes = pl.Series(range(2, len(known) + 2), dtype=pl.Int32)
        text = column.cast(pl.String)
        code = text.replace_strict(pl.Series(known, dtype=pl.String), codes, default=0, return_dtype=pl.Int32)
        code = np.where(text.is_null().to_numpy(), 1, code.fill_null(0).to_numpy())
        surprises = int((code == 0).sum())
        if surprises and not s["other"]:
            unseen[s["name"]] = surprises
        if s["kind"] == "codes":
            x[:, j] = code
            j += 1
            continue
        for i in range(len(s["levels"])):
            x[:, j + i] = code == i + 2
        j += len(s["levels"])
        for present, value in ((s["other"], 0), (s["missing"], 1)):
            if present:
                x[:, j] = code == value
                j += 1
    return x, unseen


# ---------------------------------------------------------------- models

MODELS: dict[str, dict] = {
    "baseline": {
        "label": "Baseline (always predicts the average)",
        "tasks": ["regression", "classification"],
        "params": {},
    },
    "linear": {"label": "Linear regression", "tasks": ["regression"], "params": {}},
    "ridge": {"label": "Ridge regression", "tasks": ["regression"], "params": {"alpha": 1.0}},
    "logistic": {
        "label": "Logistic regression",
        "tasks": ["classification"],
        "params": {"C": 1.0, "max_iter": 1000},
    },
    "random_forest": {
        "label": "Random forest",
        "tasks": ["regression", "classification"],
        "params": {
            "n_estimators": 300,
            "max_depth": -1,
            "min_child_samples": 3,
            "colsample_bynode": 0.4,  # share of the columns that each split may choose from
            "subsample": 0.632,  # share of the rows that each tree sees
        },
    },
    "svm": {
        "label": "Support vector machine",
        "tasks": ["regression", "classification"],
        "params": {"kernel": "rbf", "C": 1.0, "gamma": "scale"},
        "choices": {"kernel": ["rbf", "linear"]},
    },
    "neural_network": {
        "label": "Neural network",
        "tasks": ["regression", "classification"],
        "params": {"layers": 2, "units": 64, "alpha": 0.001, "learning_rate": 0.001, "max_epochs": 200},
    },
    "lightgbm": {
        "label": "Gradient-boosted trees (LightGBM)",
        "tasks": ["regression", "classification"],
        "params": {
            "n_estimators": 200,
            "learning_rate": 0.05,
            "num_leaves": 31,
            "max_depth": -1,
            "min_child_samples": 20,
            "subsample": 1.0,
            "colsample_bytree": 1.0,
            "reg_lambda": 0.0,
        },
    },
    "xgboost": {
        "label": "Gradient-boosted trees (XGBoost, can use an NVIDIA GPU)",
        "tasks": ["regression", "classification"],
        "params": {
            "n_estimators": 200,
            "learning_rate": 0.05,
            "max_depth": 6,
            "subsample": 1.0,
            "colsample_bytree": 1.0,
            "reg_lambda": 1.0,
            "device": "cpu",
        },
        "choices": {"device": ["cpu", "auto", "cuda"]},
    },
    "stack": {
        "label": "Stack of several models",
        "tasks": ["regression", "classification"],
        # Settings of a member are written with its name in front, such as "lightgbm.max_depth".
        "params": {"models": ["ridge", "logistic", "random_forest", "lightgbm"], "combine": "weighted"},
        "choices": {"combine": ["weighted", "average"]},
    },
}
_LIMITS = {  # lowest and highest value for each setting of the forest, the SVM and the network
    "random_forest": {
        "n_estimators": (1, 10_000),
        "min_child_samples": (1, 1_000_000),
        "colsample_bynode": (0.001, 1),
        "subsample": (0.01, 0.999),
    },
    "svm": {"C": (1e-9, 1e9)},
    "neural_network": {
        "layers": (1, 10),
        "units": (1, 4096),
        "alpha": (0, 1e6),
        "learning_rate": (1e-7, 1),
        "max_epochs": (1, 10_000),
    },
}
SVM_ROWS = 20_000  # the time of a curved SVM grows with the square of the rows, or faster
WEIGHT_ROWS = 200_000  # rows that decide the shares in a stack


def check_model(name: str, task: str, params: dict) -> dict:
    """Fill in defaults and reject unknown models, tasks and settings."""
    if name not in MODELS:
        raise PipelineError(f"Model '{name}' is not available. Use one of: {', '.join(MODELS)}.")
    entry = MODELS[name]
    if task not in entry["tasks"]:
        raise PipelineError(f"{entry['label']} does not support {task}.")
    if name == "stack":
        return _check_stack(task, params)
    unknown = set(params) - set(entry["params"])
    if unknown:
        allowed = ", ".join(entry["params"]) or "none"
        raise PipelineError(
            f"{entry['label']} has no setting {', '.join(sorted(unknown))}. Settings: {allowed}."
        )
    params = {**entry["params"], **params}
    for key, allowed in entry.get("choices", {}).items():
        if params[key] not in allowed:
            raise PipelineError(f"{key} must be one of: {', '.join(allowed)}.")
    for key, (low, high) in _LIMITS.get(name, {}).items():
        value = params[key]
        if not isinstance(value, int | float) or isinstance(value, bool) or not low <= value <= high:
            raise PipelineError(f"{entry['label']}: {key} must be a number from {low:g} to {high:g}.")
    if name == "svm" and params["gamma"] != "scale":
        gamma = params["gamma"]
        if not isinstance(gamma, int | float) or isinstance(gamma, bool) or not 0 < gamma < math.inf:
            raise PipelineError('gamma must be a number above 0, or "scale" to follow the data.')
    return params


def _check_stack(task: str, params: dict) -> dict:
    """The members, how they are combined, and every setting of every member."""
    standard = MODELS["stack"]["params"]
    names = params.get("models") or [m for m in standard["models"] if task in MODELS[m]["tasks"]]
    names = re.split(r"[+,\s]+", names.strip()) if isinstance(names, str) else list(names)
    wrong = [str(n) for n in names if n not in MODELS or n in ("baseline", "stack")]
    if wrong:
        fitting = [m for m in MODELS if m not in ("baseline", "stack") and task in MODELS[m]["tasks"]]
        raise PipelineError(f"A stack cannot use {', '.join(wrong)}. Choose from: {', '.join(fitting)}.")
    if len(set(names)) < 2 or len(set(names)) < len(names):
        raise PipelineError("Choose at least two different models for a stack.")
    out = {"models": names, "combine": params.get("combine", standard["combine"])}
    if out["combine"] not in MODELS["stack"]["choices"]["combine"]:
        raise PipelineError("combine must be one of: weighted, average.")
    own: dict[str, dict] = {n: {} for n in names}
    for key, value in params.items():
        if key in standard:
            continue
        member, dot, setting = key.partition(".")
        if not dot or member not in own:
            raise PipelineError(
                f"A stack has no setting '{key}'. Write the model in front, such as {names[0]}.setting, and "
                f"use only models in the stack: {', '.join(names)}."
            )
        own[member][setting] = value
    for n in names:
        out |= {f"{n}.{k}": v for k, v in check_model(n, task, own[n]).items()}
    return out


def member_params(params: dict, member: str) -> dict:
    """The settings of one member of a stack, without the name in front."""
    return {k.partition(".")[2]: v for k, v in params.items() if k.startswith(f"{member}.")}


def checks_itself(name: str) -> bool:
    """Whether a model splits its training rows again while it learns."""
    return name in ("svm", "neural_network", "stack")


def says_the_same(fitted: dict) -> bool:
    """Whether every row gets the same answer, because no column has any values to learn from."""
    parts = members_of(fitted) or [fitted]
    return fitted["spec"]["model"] == "baseline" or not any(prep_names(p["prep"]) for p in parts)


def packages(spec: dict) -> list[str]:
    """Extra packages that a run needs, besides those that every run needs."""
    names = spec["params"]["models"] if spec["model"] == "stack" else [spec["model"]]
    needed = {{"random_forest": "lightgbm"}.get(n, n) for n in names}
    return sorted(needed & {"lightgbm", "xgboost"})


def fit_model(
    name: str,
    task: str,
    params: dict,
    x: np.ndarray,
    y: np.ndarray,
    state: list[dict],
    seed: int,
    threads: int,
    classes: int = 1,
    inner: Any = None,
):
    """Fit one model and return it as plain JSON data. Nothing is pickled.

    `classes` above 1 means: `y` holds class numbers from 0, and the model gives a probability for each.
    `inner(k)` splits these training rows again, for models that must check themselves while they learn.
    """
    from threadpoolctl import threadpool_limits

    params = check_model(name, task, params)
    classify = task == "classification"
    if classes > 1 and (name == "baseline" or x.shape[1] == 0):
        shares = (np.bincount(y.astype(int), minlength=classes) / len(y)).tolist()
        coef = [[0.0] * x.shape[1] for _ in shares]
        return {"kind": "linear", "link": "identity", "coef": coef, "intercept": shares, "notes": []}
    if name == "baseline" or x.shape[1] == 0:
        mean = float(np.mean(y))
        return {
            "kind": "linear",
            "link": "identity",
            "coef": [0.0] * x.shape[1],
            "intercept": mean,
            "notes": [],
        }
    if name in ("linear", "ridge", "logistic"):
        from sklearn.linear_model import LinearRegression, LogisticRegression, Ridge

        estimator = {
            "linear": lambda: LinearRegression(),
            "ridge": lambda: Ridge(alpha=float(params["alpha"])),
            "logistic": lambda: LogisticRegression(C=float(params["C"]), max_iter=int(params["max_iter"])),
        }[name]()
        with threadpool_limits(threads), warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            estimator.fit(x, y)
        notes = (
            ["Did not fully converge. Raise max_iter."]
            if any("converge" in str(w.message) for w in caught)
            else []
        )
        if classes > 1:
            weights, start = _class_weights(estimator)
            return {
                "kind": "linear",
                "link": "softmax",
                "coef": weights.tolist(),
                "intercept": start.tolist(),
                "notes": notes,
            }
        coef = np.ravel(estimator.coef_).astype(float).tolist()
        intercept = float(np.ravel(estimator.intercept_)[0])
        link = "logit" if classify else "identity"
        return {"kind": "linear", "link": link, "coef": coef, "intercept": intercept, "notes": notes}

    if name in ("svm", "neural_network"):
        fit = _fit_svm if name == "svm" else _fit_network
        with threadpool_limits(threads):
            return fit(params, classify, x.astype(np.float64, copy=False), y, seed, classes, inner)
    names = prep_names(state)
    categorical = [names.index(s["name"]) for s in state if s["kind"] == "codes"]
    several = {"num_class": classes} if classes > 1 else {}
    if name == "random_forest":
        return _fit_forest(params, classify, x, y, categorical, seed, threads, classes)
    if name == "lightgbm":
        import lightgbm as lgb

        settings = {
            "objective": "multiclass" if several else "binary" if classify else "regression",
            **several,
            "learning_rate": float(params["learning_rate"]),
            "num_leaves": int(params["num_leaves"]),
            "max_depth": int(params["max_depth"]),
            "min_child_samples": int(params["min_child_samples"]),
            "subsample": float(params["subsample"]),
            "subsample_freq": 1 if float(params["subsample"]) < 1 else 0,
            "colsample_bytree": float(params["colsample_bytree"]),
            "reg_lambda": float(params["reg_lambda"]),
            "seed": seed,
            "num_threads": threads,
            "deterministic": True,
            "force_col_wise": True,
            "verbosity": -1,
        }
        data = lgb.Dataset(x, y, categorical_feature=categorical or "auto", params={"verbosity": -1})
        booster = lgb.train(settings, data, num_boost_round=int(params["n_estimators"]))
        gain = booster.feature_importance("gain").astype(float).tolist()
        return {"kind": "lightgbm", "text": booster.model_to_string(), "gain": gain, "notes": []}
    goal = "multi:softprob" if several else "binary:logistic" if classify else "reg:squarederror"
    return _fit_xgboost(params, {"objective": goal, **several}, x, y, categorical, seed, threads)


def _class_weights(estimator: Any) -> tuple[np.ndarray, np.ndarray]:
    weights, start = estimator.coef_.astype(float), estimator.intercept_.astype(float)
    if len(weights) == 1:  # scikit-learn keeps one row for two classes: the second against the first
        return np.vstack([0 * weights, weights]), np.append(0.0, start)
    return weights, start


def _fit_forest(params, classify, x, y, categorical, seed, threads, classes):
    """A random forest grown by LightGBM. Each tree sees its own rows, each split its own columns.

    For a chance, the trees average zeros and ones: the share of each leaf, as in a classic forest. With
    three or more classes, each class gets a forest.
    """
    import lightgbm as lgb

    leaf = int(params["min_child_samples"])
    settings = {
        "objective": "regression",
        "boosting": "rf",
        "bagging_fraction": float(params["subsample"]),
        "bagging_freq": 1,
        "feature_fraction_bynode": float(params["colsample_bynode"]),
        "max_depth": int(params["max_depth"]),
        "num_leaves": max(2, min(1023, len(y) // leaf)),
        "min_child_samples": leaf,
        "cat_l2": 0.0,
        "seed": seed,
        "num_threads": threads,
        "deterministic": True,
        "force_col_wise": True,
        "verbosity": -1,
    }
    trees, texts, gain = int(params["n_estimators"]), [], np.zeros(x.shape[1])
    targets = [(y == c).astype(np.float64) for c in range(classes)] if classes > 1 else [y]
    data = lgb.Dataset(
        x,
        targets[0],
        categorical_feature=categorical or "auto",
        params={"verbosity": -1, "min_data_in_leaf": leaf},
        free_raw_data=False,
    )
    for target in targets:
        data.set_label(target)
        booster = lgb.train(settings, data, num_boost_round=trees)
        texts.append(booster.model_to_string())
        gain += booster.feature_importance("gain")
    prior = [float(t.mean()) for t in targets] if classify else None
    return {
        "kind": "forest",
        "texts": texts,
        "trees": trees,
        "prior": prior,
        "gain": gain.tolist(),
        "notes": [],
    }


def _standard(y: np.ndarray) -> tuple[float, float]:
    return float(np.mean(y)), float(np.std(y)) or 1.0


def _fit_svm(params, classify, x, y, seed, classes, inner):
    """A support vector machine: one score per class, or one for two classes and for numbers.

    An SVM gives no chances, so scores become chances with a logistic curve (Platt). The curve is learned
    from rows that the SVM had not seen, because its scores are too sure on its own training rows.
    """
    from sklearn.linear_model import LogisticRegression
    from sklearn.svm import SVC, SVR, LinearSVC, LinearSVR

    curved, cost = params["kernel"] == "rbf", float(params["C"])
    if curved and len(y) > SVM_ROWS:
        raise PipelineError(
            f"An SVM with the rbf kernel is too slow for {len(y):,} training rows; the limit is {SVM_ROWS:,}. "
            "Use the linear kernel, or another model.",
            "too_large",
        )
    wide = float(x.var()) * x.shape[1]
    gamma = float(params["gamma"]) if params["gamma"] != "scale" else 1 / wide if wide > 0 else 1.0
    center, spread = (0.0, 1.0) if classify else _standard(y)
    targets = [(y == c).astype(float) for c in range(classes)] if classes > 1 else [(y - center) / spread]
    slow = False

    def fit(rows: Any, target: np.ndarray) -> Any:
        nonlocal slow
        if curved:
            kind = SVC if classify else SVR
            machine = kind(C=cost, gamma=gamma, cache_size=500)
        elif classify:
            machine = LinearSVC(C=cost, dual=False, max_iter=5000)
        else:
            machine = LinearSVR(
                C=cost, epsilon=0.1, dual=False, loss="squared_epsilon_insensitive", max_iter=5000
            )
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            machine.fit(x[rows], target[rows])
        slow |= any("converge" in str(w.message) for w in caught)
        return machine

    machines = [fit(slice(None), t) for t in targets]
    if curved:
        used = np.unique(np.concatenate([m.support_ for m in machines]))
        weights = np.zeros((len(machines), len(used)))
        for row, m in zip(weights, machines, strict=True):
            row[np.searchsorted(used, m.support_)] = m.dual_coef_[0]
    else:
        weights = np.array([np.ravel(m.coef_) for m in machines])
    start = np.array([float(np.ravel(m.intercept_)[0]) for m in machines])
    link = "identity"
    if not classify:
        weights, start = weights * spread, start * spread + center
    else:
        scores, truth = [], []
        for learn, check in inner(3):
            if all(len(np.unique(t[learn])) == 2 for t in targets):
                scores.append(np.column_stack([fit(learn, t).decision_function(x[check]) for t in targets]))
                truth.append(y[check])
        if not truth or len(np.unique(np.concatenate(truth))) < 2:
            raise PipelineError(
                "There are too few rows of some class to turn the scores of the SVM into chances. "
                "Use another model, or fewer folds."
            )
        curve = LogisticRegression(max_iter=1000).fit(np.vstack(scores), np.concatenate(truth))
        if classes == 1:
            slope, shift, link = curve.coef_, curve.intercept_, "logit"
        else:
            slope, shift, link = np.zeros((classes, classes)), np.zeros(classes), "softmax"
            found, (some, other) = curve.classes_.astype(int), _class_weights(curve)
            slope[found], shift[:] = some, other.min() - 10  # a class never checked stays very unlikely
            shift[found] = other
        start, weights = slope @ start + shift, slope @ weights
    model = {"kind": "kernel", "link": link, "notes": []} if curved else {"kind": "linear", "link": link}
    if curved:
        model |= {"gamma": gamma, "vectors": x[used].tolist()}
    model |= {"notes": ["Did not fully converge. Lower C, or scale the numbers."] if slow else []}
    if classes == 1:
        return {**model, "coef": weights[0].tolist(), "intercept": float(start[0])}
    return {**model, "coef": weights.tolist(), "intercept": start.tolist()}


def _fit_network(params, classify, x, y, seed, classes, inner):
    """A neural network for tables (a multilayer perceptron).

    It first learns with some training rows left out, and watches the error on those. The number of rounds
    with the lowest error is then used to learn from all training rows. The left-out rows follow the
    split: whole groups, or the latest rows.
    """
    from sklearn.neural_network import MLPClassifier, MLPRegressor

    center, spread = (0.0, 1.0) if classify else _standard(y)
    target = y.astype(int) if classify else (y - center) / spread
    labels = np.arange(max(classes, 2))
    rounds, patience = int(params["max_epochs"]), 15

    def start(rows: int) -> Any:
        return (MLPClassifier if classify else MLPRegressor)(
            hidden_layer_sizes=(int(params["units"]),) * int(params["layers"]),
            alpha=float(params["alpha"]),
            learning_rate_init=float(params["learning_rate"]),
            batch_size=min(rows, max(32, min(1024, rows // 50))),
            random_state=np.random.RandomState(seed % 2**32),
        )

    def step(net: Any, rows: Any) -> None:
        net.partial_fit(x[rows], target[rows], **({"classes": labels} if classify else {}))

    def error(net: Any, rows: np.ndarray) -> float:
        if not classify:
            return float(np.mean((net.predict(x[rows]) - target[rows]) ** 2))
        chance = net.predict_proba(x[rows])[np.arange(int(rows.sum())), target[rows]]
        return float(-np.mean(np.log(np.clip(chance, 1e-15, 1.0))))

    learn, check = inner(5)[-1]
    net, curve = start(int(learn.sum())), {"training": [], "validation": []}
    for done in range(1, rounds + 1):
        step(net, learn)
        curve["training"].append(error(net, learn))
        curve["validation"].append(error(net, check))
        if done - 1 - int(np.argmin(curve["validation"])) >= patience:
            break
    best = int(np.argmin(curve["validation"])) + 1
    curve |= {"best": best, "error": "log_loss" if classify else "squared_error"}
    net = start(len(y))
    for _ in range(best):
        step(net, slice(None))
    layers = [
        {"weights": w.copy(), "start": b.copy()} for w, b in zip(net.coefs_, net.intercepts_, strict=True)
    ]
    if not classify:
        layers[-1] = {
            "weights": layers[-1]["weights"] * spread,
            "start": layers[-1]["start"] * spread + center,
        }
    if not all(np.isfinite(part).all() for layer in layers for part in layer.values()):
        raise PipelineError("The neural network did not settle. Lower learning_rate, or scale the numbers.")
    link = "softmax" if classes > 1 else "logit" if classify else "identity"
    if classes == 2:  # two of the classes were seen: one output, the second against the first
        weights, begin = layers[-1]["weights"], layers[-1]["start"]
        layers[-1] = {"weights": np.hstack([0 * weights, weights]), "start": np.append(0.0, begin)}
    return {
        "kind": "network",
        "link": link,
        "layers": [{k: v.tolist() for k, v in layer.items()} for layer in layers],
        "learning": curve,
        "notes": ["The error was still falling at the last round. Raise max_epochs."]
        if best == rounds
        else [],
    }


def probe_cuda() -> str | None:
    """None when a tiny real fit ran on the GPU, otherwise the reason it did not.

    XGBoost trains on the CPU with only a warning when CUDA is requested but absent, so the device is read
    back from the fitted booster instead of trusting the request.
    """
    try:
        import xgboost as xgb
    except ImportError:
        return "XGBoost is not installed. Install lowcodeml[gpu]."
    if not xgb.build_info().get("USE_CUDA"):
        return "This XGBoost build has no CUDA support."
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            data = xgb.DMatrix(np.arange(20.0).reshape(10, 2), np.arange(10.0))
            booster = xgb.train({"device": "cuda", "verbosity": 0}, data, 1)
    except xgb.core.XGBoostError as error:
        return f"GPU test fit failed: {str(error).splitlines()[0][:200]}"
    return None if _xgb_device(booster).startswith("cuda") else "No usable NVIDIA GPU was found."


def _xgb_device(booster: Any) -> str:
    return json.loads(booster.save_config())["learner"]["generic_param"]["device"]


def _fit_xgboost(params, objective, x, y, categorical, seed, threads):
    try:
        import xgboost as xgb
    except ImportError as error:
        raise PipelineError("XGBoost is not installed. Install lowcodeml[gpu], or use lightgbm.") from error
    requested, reason = str(params["device"]), None
    if requested not in ("cpu", "auto", "cuda"):
        raise PipelineError("device must be cpu, auto or cuda.")
    if requested != "cpu":
        reason = probe_cuda()
        if reason and requested == "cuda":
            raise PipelineError(f"GPU training was required but is not possible. {reason}", "gpu_unavailable")
    device = "cpu" if requested == "cpu" or reason else "cuda"
    settings = {
        **objective,
        "eta": float(params["learning_rate"]),
        "max_depth": int(params["max_depth"]),
        "subsample": float(params["subsample"]),
        "colsample_bytree": float(params["colsample_bytree"]),
        "lambda": float(params["reg_lambda"]),
        "tree_method": "hist",
        "device": device,
        "seed": seed,
        "nthread": threads,
        "verbosity": 0,
    }
    kinds = ["c" if i in categorical else "q" for i in range(x.shape[1])]
    names = [f"f{i}" for i in range(x.shape[1])]
    data = xgb.DMatrix(
        x, y, feature_names=names, feature_types=kinds, enable_categorical=True, nthread=threads
    )
    booster = xgb.train(settings, data, int(params["n_estimators"]))
    actual = _xgb_device(booster)
    score = booster.get_score(importance_type="total_gain")
    return {
        "kind": "xgboost",
        "text": booster.save_raw("json").decode(),
        "gain": [float(score.get(n, 0.0)) for n in names],
        "feature_types": kinds,
        "device": {"requested": requested, "actual": actual, "reason": reason},
        "notes": [f"Trained on the CPU instead of the GPU. {reason}"] if reason else [],
    }


_BOOSTERS: dict[tuple[str, int], Any] = {}
_LGB_HEADER = {
    *("version", "num_class", "num_tree_per_iteration", "label_index", "max_feature_idx", "objective"),
    *("feature_names", "monotone_constraints", "feature_infos", "tree_sizes"),
}
_LGB_NODES = {  # one value per split
    *("split_feature", "split_gain", "threshold", "decision_type", "left_child", "right_child"),
    *("internal_value", "internal_weight", "internal_count"),
}
_LGB_LEAVES = {"leaf_value", "leaf_weight", "leaf_count"}  # one value per leaf
_LGB_OTHER = {"Tree", "num_leaves", "num_cat", "cat_boundaries", "cat_threshold", "is_linear", "shrinkage"}


def _lgb_fields(block: str, allowed: set[str]) -> dict[str, str]:
    fields: dict[str, str] = {}
    for line in block.rstrip("\n").split("\n"):  # LightGBM stops at an empty line, so none may be inside
        key, equals, value = line.partition("=")
        if not equals or key not in allowed or key in fields:
            raise ValueError(f"unexpected line {line[:40]!r}")
        fields[key] = value
    return fields


_NUMBER = r"-?(?:[0-9]+(?:\.[0-9]+)?(?:e[-+]?[0-9]{1,3})?|inf|nan)"


def _lgb_numbers(text: str, count: int) -> np.ndarray:
    if not re.fullmatch(rf"{_NUMBER}( {_NUMBER})*", text) or text.count(" ") != count - 1:
        raise ValueError("a list has the wrong length or a value that is not a number")
    return np.array(text.split(" "), dtype=np.float64)


def _lgb_whole(text: str) -> np.ndarray:
    if not re.fullmatch(r"(-?[0-9]{1,18}( -?[0-9]{1,18})*)?", text):
        raise ValueError("a whole number is not valid")
    return np.array(text.split(), dtype=np.int64)


def _lgb_tree(block: str, number: int, features: int) -> None:
    tree = _lgb_fields(block, _LGB_NODES | _LGB_LEAVES | _LGB_OTHER)
    leaves, cats = (int(_lgb_whole(tree[k])[0]) for k in ("num_leaves", "num_cat"))
    if tree["Tree"] != str(number) or tree.get("is_linear", "0") != "0" or leaves < 1 or cats < 0:
        raise ValueError("a tree has an unknown form")
    _lgb_numbers(tree["shrinkage"], 1)
    if leaves == 1:  # no split: LightGBM reads only the value of the leaf
        _lgb_numbers(tree["leaf_value"], 1)
        return
    for keys, count in ((_LGB_NODES, leaves - 1), (_LGB_LEAVES, leaves)):
        for key in keys:
            _lgb_numbers(tree[key], count)
    children = np.concatenate([_lgb_whole(tree["left_child"]), _lgb_whole(tree["right_child"])])
    # Every node below the first has exactly one parent, so following the children always ends at a leaf.
    if not np.array_equal(np.sort(children), np.r_[-leaves:0, 1 : leaves - 1]):
        raise ValueError("a split points to a node that does not exist")
    used, kinds = _lgb_whole(tree["split_feature"]), _lgb_whole(tree["decision_type"])
    if used.min() < 0 or used.max() >= features or kinds.min() < 0 or kinds.max() > 15:
        raise ValueError("a split uses a column that does not exist")
    limits = _lgb_numbers(tree["threshold"], leaves - 1)[(kinds & 1) == 1]
    if not np.isin(limits, np.arange(cats)).all():
        raise ValueError("a split uses labels that do not exist")
    if cats:
        bounds, words = _lgb_whole(tree["cat_boundaries"]), _lgb_whole(tree["cat_threshold"])
        whole = len(bounds) == cats + 1 and bounds[0] == 0 and bounds[-1] == len(words)
        if not whole or (np.diff(bounds) < 1).any() or words.min() < 0 or words.max() >= 2**32:
            raise ValueError("a list of labels is not valid")


def check_lightgbm_text(text: str, features: int, classes: int = 1, forest: bool = False) -> None:
    """Refuse a damaged or crafted model before LightGBM reads it.

    LightGBM (up to 4.7.0, CVE-2026-92786) believes the positions written in a model file, so a crafted
    file can make it touch memory outside its lists. The walk over `tree_sizes` below is the one LightGBM
    does itself, so both read the same trees.
    """
    try:
        if not text.isascii() or "\0" in text or "\r" in text:
            raise ValueError("unexpected characters")
        at = text.index("\nTree=") + 1
        kind, _, lines = text[:at].partition("\n")
        if forest:  # this line without a value tells LightGBM to average the trees
            before, average, after = lines.partition("\naverage_output\n")
            if not average:
                raise ValueError("this is not a forest")
            lines = f"{before}\n{after}"
        header = _lgb_fields(lines, _LGB_HEADER)
        fits = all(header[k] == str(classes) for k in ("num_class", "num_tree_per_iteration"))
        names = header["feature_names"].split(" ")
        if kind != "tree" or not fits or header["max_feature_idx"] != str(features - 1):
            raise ValueError("the header does not fit this pipeline")
        column = rf"none|\[{_NUMBER}:{_NUMBER}\]|-?[0-9]+(?::-?[0-9]+)*"
        infos = header["feature_infos"].split(" ")
        if len(names) != features or len(infos) != features:
            raise ValueError("the header does not fit this pipeline")
        if not all(re.fullmatch(column, info) for info in infos):
            raise ValueError("a column range is not valid")
        objectives = (
            {f"multiclass num_class:{classes}"} if classes > 1 else {"regression", "binary sigmoid:1"}
        )
        if header["objective"] not in objectives:
            raise ValueError("unknown objective")
        sizes = _lgb_whole(header["tree_sizes"]).tolist()
        if len(sizes) % classes:
            raise ValueError("some classes have fewer trees than others")
        for number, size in enumerate(sizes):
            block = text[at : at + size]
            if size < 1 or not block.startswith("Tree=") or not block.endswith("\n"):
                raise ValueError("the trees are not where the header says")
            _lgb_tree(block, number, features)
            at += size
        if not text.startswith("end of trees\n", at) or "Tree=" in text[at:]:
            raise ValueError("the trees are not where the header says")
    except (ValueError, KeyError, IndexError, OverflowError) as error:
        raise PipelineError(f"The LightGBM model is damaged or was changed: {error}.", "integrity") from error


def load_boosters(model: dict, features: int) -> list[Any]:
    """The LightGBM or XGBoost models inside a model, read once and then kept. Only a forest has several."""
    classes, forest = len(model.get("seen", [0])), model["kind"] == "forest"
    texts = model["texts"] if forest else [model["text"]]
    if len(texts) != (classes if forest else 1):
        raise PipelineError("The forest does not fit the classes of this pipeline.", "integrity")
    digest = hashlib.sha256()
    for text in texts:
        digest.update(hashlib.sha256(text.encode()).digest())
    key = (digest.hexdigest(), classes, model["kind"])
    if key not in _BOOSTERS:
        if len(_BOOSTERS) > 16:
            _BOOSTERS.clear()
        if model["kind"] == "xgboost":
            import xgboost as xgb

            loaded = [xgb.Booster(model_file=bytearray(model["text"].encode()))]
            loaded[0].set_param({"device": "cpu"})
        else:
            import lightgbm as lgb

            for text in texts:
                check_lightgbm_text(text, features, 1 if forest else classes, forest)
            loaded = [lgb.Booster(model_str=text) for text in texts]
        _BOOSTERS[key] = loaded
    return _BOOSTERS[key]


def load_booster(model: dict, features: int) -> Any:
    return load_boosters(model, features)[0]


def xgb_matrix(model: dict, x: np.ndarray) -> Any:
    import xgboost as xgb

    names = [f"f{i}" for i in range(x.shape[1])]
    return xgb.DMatrix(x, feature_names=names, feature_types=model["feature_types"], enable_categorical=True)


def _weighted(x: np.ndarray, weights: np.ndarray, start: np.ndarray) -> np.ndarray:
    """`x @ weights + start`, summed column by column: BLAS results depend on the batch size."""
    total = np.tile(start, (x.shape[0], 1))
    for j, row in enumerate(weights):
        total += x[:, j, None].astype(np.float64) * row
    return total


def _linked(scores: np.ndarray, link: str) -> np.ndarray:
    if link == "logit":
        with np.errstate(over="ignore"):
            return 1.0 / (1.0 + np.exp(-scores))
    if link == "softmax":
        scores = np.exp(scores - scores.max(axis=1, keepdims=True))
        return scores / scores.sum(axis=1, keepdims=True)
    return scores


def _in_parts(x: np.ndarray, rows: int, answer: Any) -> np.ndarray:
    """Work through a large matrix in pieces, so that the memory stays small."""
    rows = max(1, rows)
    return np.concatenate([answer(x[i : i + rows]) for i in range(0, max(len(x), 1), rows)])


def _predict_kernel(model: dict, x: np.ndarray) -> np.ndarray:
    vectors = np.array(model["vectors"], dtype=np.float64, order="F")
    weights, start = np.atleast_2d(np.array(model["coef"])), np.atleast_1d(model["intercept"])

    def scores(part: np.ndarray) -> np.ndarray:
        part = part.astype(np.float64)
        near = np.zeros((len(part), len(vectors)))
        for j in range(vectors.shape[1]):
            gap = part[:, j, None] - vectors[:, j]
            gap *= gap
            near += gap
        near = np.exp(-model["gamma"] * near)
        return np.column_stack([(near * w).sum(axis=1) + b for w, b in zip(weights, start, strict=True)])

    out = _linked(_in_parts(x, 1_000_000 // max(len(vectors), 1), scores), model["link"])
    return out if model["link"] == "softmax" else out[:, 0]


def _predict_network(model: dict, x: np.ndarray) -> np.ndarray:
    layers = [(np.array(v["weights"], np.float64), np.array(v["start"], np.float64)) for v in model["layers"]]

    def scores(part: np.ndarray) -> np.ndarray:
        for weights, start in layers[:-1]:
            part = np.maximum(_weighted(part, weights, start), 0.0)
        return _weighted(part, *layers[-1])

    out = _linked(_in_parts(x, 4096, scores), model["link"])
    return out if model["link"] == "softmax" else out[:, 0]


def _predict_forest(model: dict, x: np.ndarray) -> np.ndarray:
    raw = [np.asarray(b.predict(x), dtype=np.float64) for b in load_boosters(model, x.shape[1])]
    if model["prior"] is None:
        return raw[0]
    # The average counts as one more tree. Without it a forest can call something impossible that is only
    # rare, and one such row ruins the log loss.
    shares = np.clip(np.column_stack(raw), 0.0, 1.0)
    shares = (shares * model["trees"] + np.array(model["prior"])) / (model["trees"] + 1)
    return shares / shares.sum(axis=1, keepdims=True) if len(raw) > 1 else shares[:, 0]


def predict_model(model: dict, x: np.ndarray) -> np.ndarray:
    """Predictions for a matrix: one number per row, or one probability per class seen in training.

    A row gets the same answer alone or in a batch of millions.
    """
    kind = model["kind"]
    if kind == "linear":
        many = len(model.get("seen", [0])) > 1
        weights = np.array(model["coef"], dtype=np.float64)
        start = np.atleast_1d(np.array(model["intercept"], dtype=np.float64))
        out = _linked(_weighted(x, weights.T if many else weights[:, None], start), model["link"])
        return out if many else out[:, 0]
    if kind == "kernel":
        return _predict_kernel(model, x)
    if kind == "network":
        return _predict_network(model, x)
    if kind == "forest":
        return _predict_forest(model, x)
    booster = load_booster(model, x.shape[1])
    if kind == "lightgbm":
        return np.asarray(booster.predict(x), dtype=np.float64)
    return booster.predict(xgb_matrix(model, x)).astype(np.float64)


# ---------------------------------------------------------------- whole pipeline


def is_multiclass(spec: dict) -> bool:
    return len(spec.get("classes") or []) > 2


def encode_target(column: pl.Series, spec: dict) -> np.ndarray:
    """Target as numbers: 0/1 for two classes, the position in `classes` for more, or the (optionally
    logged) value for regression."""
    if is_multiclass(spec):
        names = pl.Series(spec["classes"], dtype=pl.String)
        numbers = pl.Series(range(len(names)), dtype=pl.Float64)
        return column.cast(pl.String).replace_strict(names, numbers).to_numpy()
    if spec["task"] == "classification":
        return (column.cast(pl.String) == spec["classes"][1]).cast(pl.Float64).to_numpy()
    y = column.cast(pl.Float64).to_numpy()
    if spec.get("log_target"):
        if y.min() <= -1:
            raise PipelineError("A log target needs values above -1.")
        return np.log1p(y)
    return y


def decode(values: np.ndarray, spec: dict) -> np.ndarray:
    return np.expm1(values) if spec["task"] == "regression" and spec.get("log_target") else values


def inner_folds(df: pl.DataFrame, spec: dict, mask: np.ndarray | None, k: int) -> list:
    """Split the training rows again, in the way of the main split: groups stay whole, time goes forward."""
    split = {"strategy": "random", **spec.get("split", {}), "test_size": 0, "seed": spec["seed"]}
    wanted = {spec["target"], *(split[r] for r in ("group", "time") if r in split)}
    rows = df.select(sorted(wanted))
    rows = rows if mask is None else rows.filter(pl.Series(mask))
    ways = [split["strategy"], *(["random"] if split["strategy"] == "stratified" else [])]
    for strategy in ways:  # a class can be too rare to be in every part
        for folds in range(k, 1, -1):
            again = {**split, "strategy": strategy, "folds": folds}
            try:
                return fold_masks(assign_folds(rows, again, spec["target"]), again)
            except PipelineError:
                continue
    raise PipelineError(
        f"{MODELS[spec['model']]['label']}: this model splits its training rows again to check itself, and "
        "there are too few rows, groups or moments for that. Use a simpler model, or fewer folds."
    )


def _fit_part(df: pl.DataFrame, spec: dict, mask: np.ndarray | None) -> dict:
    """Preparation and model, learned from the training rows."""
    target = df[spec["target"]] if mask is None else df[spec["target"]].filter(pl.Series(mask))
    y = encode_target(target, spec)
    if spec["task"] == "classification" and len(np.unique(y)) < 2:
        raise PipelineError("The training rows contain only one class.")
    if spec["model"] == "stack":
        return _fit_stack(df, spec, mask, y)
    state = fit_prep(df, spec["features"], spec["prep"], spec["model"], mask)
    x, _ = apply_prep(df, state, mask)
    settings = (spec["model"], spec["task"], spec["params"], x)

    def inner(k: int) -> list:
        return inner_folds(df, spec, mask, k)

    if is_multiclass(spec):
        # A group or time split can keep a class out of the training rows. The model learns the others.
        seen, y = np.unique(y, return_inverse=True)
        model = fit_model(*settings, y, state, spec["seed"], spec["threads"], len(seen), inner)
        model["seen"] = seen.astype(int).tolist()
    else:
        model = fit_model(*settings, y, state, spec["seed"], spec["threads"], inner=inner)
    if spec["model"] in ("svm", "neural_network") and not {**DEFAULT_PREP, **spec["prep"]}["scale"]:
        model["notes"].append("The numbers were not scaled. This kind of model usually needs scaling.")
    return {"prep": state, "model": model}


def _fit_stack(df: pl.DataFrame, spec: dict, mask: np.ndarray | None, y: np.ndarray) -> dict:
    """Several models whose answers are added up, each with a share of the say.

    The shares are learned from training rows that the members had not seen. Every member is then fitted
    again on all training rows.
    """
    params = check_model("stack", spec["task"], spec["params"])
    subs = [{**spec, "model": n, "params": member_params(params, n)} for n in params["models"]]
    notes, shares = [], np.full(len(subs), 1 / len(subs))
    if params["combine"] == "weighted":
        places = np.arange(df.height) if mask is None else np.flatnonzero(mask)
        answers, used = [], []
        for learn, check in inner_folds(df, spec, mask, 5):
            if spec["task"] == "classification" and len(np.unique(y[learn])) < 2:
                continue
            here, there = (np.isin(np.arange(df.height), places[rows]) for rows in (learn, check))
            parts = [_answer(_fit_part(df, sub, here), sub, df, there)[0] for sub in subs]
            answers.append(np.stack(parts, axis=1))  # rows by members, and by classes when there are many
            used.append(y[check])
        if used:
            shares = _shares(np.concatenate(answers), np.concatenate(used), spec)
        else:
            notes.append("There were too few rows to learn the shares, so every model counts the same.")
    members = []
    for sub, share in zip(subs, shares, strict=True):
        part = _fit_part(df, sub, mask)
        members.append({"name": sub["model"], "share": float(share), **part})
        label = MODELS[sub["model"]]["label"]
        notes += [f"{label}: {n}" for n in part["model"]["notes"]]
    model = {"kind": "stack", "members": members, "notes": notes}
    for member in members:
        if "device" in member["model"]:
            model["device"] = member["model"]["device"]
    if is_multiclass(spec):
        model["seen"] = np.unique(y).astype(int).tolist()
    return {"prep": [], "model": model}


def _shares(answers: np.ndarray, y: np.ndarray, spec: dict) -> np.ndarray:
    """Shares of at least 0 that add up to 1 and give the lowest log loss, or the lowest squared error."""
    if len(y) > WEIGHT_ROWS:
        rows = np.random.default_rng(spec["seed"]).choice(len(y), WEIGHT_ROWS, replace=False)
        answers, y = answers[rows], y[rows]
    count = answers.shape[1]
    if spec["task"] == "regression":
        from sklearn.linear_model import LinearRegression

        # Least squares without negative weights. One heavy extra row makes them add up to 1.
        heavy = 1e3 * max(1.0, float(np.abs(answers - y[:, None]).max())) * np.sqrt(len(y))
        rows = np.vstack([answers - y[:, None], np.full(count, heavy)])
        fitted = LinearRegression(positive=True, fit_intercept=False).fit(rows, np.r_[0 * y, heavy])
        found = np.maximum(fitted.coef_, 0)
        return found / found.sum() if found.sum() > 0 else np.full(count, 1 / count)
    if answers.ndim == 3:
        chance = answers[np.arange(len(y)), :, y.astype(int)]
    else:
        chance = np.where(y[:, None] == 1, answers, 1 - answers)
    chance = np.maximum(chance, 1e-15)
    shares = np.full(count, 1 / count)
    for _ in range(
        2000
    ):  # expectation-maximization; the log loss falls in every round and has one lowest point
        better = shares * (chance / (chance @ shares)[:, None]).mean(axis=0)
        done = np.abs(better - shares).max() < 1e-7
        shares = better
        if done:
            break
    return shares / shares.sum()


def fit_pipeline(df: pl.DataFrame, spec: dict, mask: np.ndarray | None = None) -> dict:
    """Fit preparation and model on the training rows. `spec` is a plain dict, stored with the run."""
    return {"format": FORMAT, "spec": spec, **_fit_part(df, spec, mask)}


def _answer(part: dict, spec: dict, df: pl.DataFrame, mask: np.ndarray | None = None):
    """What a fitted model says, before a log target is turned back. Also reports unseen labels."""
    model = part["model"]
    if model["kind"] == "stack":
        total, unseen = 0.0, {}
        for member in model["members"]:
            values, new = _answer(member, spec, df, mask)
            total, unseen = total + member["share"] * values, unseen | new
        return total, unseen
    x, unseen = apply_prep(df, part["prep"], mask)
    if is_multiclass(spec):
        out = np.zeros((x.shape[0], len(spec["classes"])))
        out[:, model["seen"]] = predict_model(model, x)
        return out, unseen
    return predict_model(model, x), unseen


def predict_pipeline(fitted: dict, df: pl.DataFrame, mask: np.ndarray | None = None):
    """Predicted probability of the positive class, or predicted value. Also reports unseen labels.

    With three or more classes: a table with one probability per class, in the order of `classes`.
    """
    values, unseen = _answer(fitted, fitted["spec"], df, mask)
    return decode(values, fitted["spec"]), unseen


def members_of(fitted: dict) -> list[dict]:
    """The members of a stack as pipelines of their own."""
    return [{**fitted, "prep": m["prep"], "model": m["model"]} for m in fitted["model"].get("members", [])]


def confusion_matrix(actual: np.ndarray, predicted: np.ndarray, classes: int) -> np.ndarray:
    """Rows are the real classes, columns the predicted ones."""
    pairs = actual.astype(np.int64) * classes + predicted
    return np.bincount(pairs, minlength=classes**2).reshape(classes, classes)


def _score_classes(actual: np.ndarray, predicted: np.ndarray) -> dict[str, float]:
    """Scores for three or more classes. Macro: every class counts the same, however rare it is."""
    from sklearn.metrics import roc_auc_score

    rows, k = predicted.shape
    matrix = confusion_matrix(actual, predicted.argmax(axis=1), k)
    right, real, said = np.diag(matrix), matrix.sum(axis=1), matrix.sum(axis=0)
    own = predicted[np.arange(rows), actual.astype(int)]  # probability given to what really happened
    here, used = real > 0, real + said > 0
    out = {
        "log_loss": float(-np.mean(np.log(np.clip(own, 1e-15, 1.0)))),
        "brier": float(np.mean((predicted**2).sum(axis=1) - 2 * own + 1)),
        "accuracy": float(right.sum() / rows),
        "balanced_accuracy": float(np.mean(right[here] / real[here])),
        "f1_macro": float(np.mean(2 * right[used] / (real + said)[used])),
    }
    mixed = np.flatnonzero(here & (real < rows))
    if len(mixed):
        out["roc_auc_macro"] = float(np.mean([roc_auc_score(actual == c, predicted[:, c]) for c in mixed]))
    return out


def score_metrics(
    actual: np.ndarray, predicted: np.ndarray, task: str, threshold: float = 0.5
) -> dict[str, float]:
    """`actual` is 0/1 for two classes, a class number for more, and the original value for regression."""
    if predicted.ndim == 2:
        return _score_classes(actual, predicted)
    from sklearn import metrics as m

    if task == "regression":
        out = {
            "rmse": float(np.sqrt(np.mean((actual - predicted) ** 2))),
            "mae": float(np.mean(np.abs(actual - predicted))),
        }
        if len(actual) > 1 and np.ptp(actual) > 0:
            out["r2"] = float(m.r2_score(actual, predicted))
        if actual.min() > -1:
            out["rmsle"] = float(
                np.sqrt(np.mean((np.log1p(actual) - np.log1p(np.maximum(predicted, 0))) ** 2))
            )
        return out
    label = (predicted >= threshold).astype(float)
    out = {
        "log_loss": float(m.log_loss(actual, np.clip(predicted, 1e-15, 1 - 1e-15), labels=[0, 1])),
        "brier": float(np.mean((actual - predicted) ** 2)),
        "accuracy": float(np.mean(actual == label)),
        "precision": float(m.precision_score(actual, label, zero_division=0)),
        "recall": float(m.recall_score(actual, label, zero_division=0)),
        "f1": float(m.f1_score(actual, label, zero_division=0)),
    }
    if 0 < actual.mean() < 1:
        out["roc_auc"] = float(m.roc_auc_score(actual, predicted))
        out["pr_auc"] = float(m.average_precision_score(actual, predicted))
    return out


HIGHER_IS_BETTER = {
    *("roc_auc", "pr_auc", "accuracy", "precision", "recall", "f1", "r2"),
    *("roc_auc_macro", "balanced_accuracy", "f1_macro"),
}


def cross_validate(df: pl.DataFrame, spec: dict, on_fold=None, on_member=None):
    """Fit and score every fold. Returns fold metrics, out-of-fold predictions and the last fold's fit.

    For a stack, `on_member(fold, number, rows, share, predictions)` also gets what each member said.
    """
    masks = fold_masks(df[FOLD].to_numpy(), spec["split"])
    raw_target = df[spec["target"]]
    actual = encode_target(raw_target, {**spec, "log_target": False})
    oof = np.full((df.height, len(spec["classes"])) if is_multiclass(spec) else df.height, np.nan)
    scores, fitted = [], None
    for number, (train, valid) in enumerate(masks):
        fitted = fit_pipeline(df, spec, train)
        oof[valid], _ = predict_pipeline(fitted, df, valid)
        scores.append(score_metrics(actual[valid], oof[valid], spec["task"], spec["threshold"]))
        if on_member:
            for i, alone in enumerate(members_of(fitted)):
                share = fitted["model"]["members"][i]["share"]
                on_member(number, i, valid, share, predict_pipeline(alone, df, valid)[0])
        if on_fold:
            on_fold(number + 1, len(masks))
    return scores, oof, actual, fitted


def predicted_labels(values: np.ndarray, spec: dict) -> pl.Series:
    """The answer for each row: the most likely class, or for two classes the one the threshold gives."""
    names = np.array(spec.get("labels") or spec["classes"])
    chosen = values.argmax(axis=1) if values.ndim == 2 else (values >= spec["threshold"]).astype(int)
    return pl.Series(spec["target"], names[chosen], dtype=pl.String)


def probability_columns(spec: dict) -> list[str]:
    """Column names for the probabilities of three or more classes."""
    return [f"{spec['target']}_probability_{c}" for c in spec["classes"]]


def predictions_table(fitted: dict, df: pl.DataFrame, output: str = "label"):
    """Prediction table for rows that already went through the table steps, in input order."""
    spec = fitted["spec"]
    values, unseen = predict_pipeline(fitted, df)
    target, columns = spec["target"], []
    if spec.get("id"):
        columns.append(df[spec["id"]])
    if spec["task"] == "classification":
        label = predicted_labels(values, spec)
        if spec["target_type"] == "integer":
            label = label.cast(pl.Int64)
        if output in ("label", "both"):
            columns.append(label)
        if output in ("probability", "both") and is_multiclass(spec):
            names = probability_columns(spec)
            columns += [pl.Series(name, values[:, i]) for i, name in enumerate(names)]
        elif output in ("probability", "both"):
            columns.append(pl.Series(target if output == "probability" else f"{target}_probability", values))
    else:
        columns.append(pl.Series(target, values))
    return pl.DataFrame(columns), unseen


def load_for_scoring(
    path: str | Path, dialect: dict | None, spec: dict, code: Path | None = None
) -> pl.DataFrame:
    """Read new rows exactly as training rows were read. Bad values stop the run; they never become blanks."""
    return prepare_for_scoring(scan(path, dialect), spec, code)


def prepare_for_scoring(lf: pl.LazyFrame, spec: dict, code: Path | None = None) -> pl.DataFrame:
    require_columns(lf.collect_schema(), spec["inputs"])
    failures = cast_failures(lf, spec["inputs"])
    if failures:
        details = [
            {"row": e["row"], "column": c, "message": f"does not fit type {spec['inputs'][c]}"}
            for c, f in failures.items()
            for e in f["examples"]
        ]
        summary = "; ".join(f"{c}: {f['count']}" for c, f in failures.items())
        raise PipelineError(
            f"Some values do not fit the training types ({summary}).", "type_mismatch", details
        )
    df = cast_table(lf, spec["inputs"]).collect()
    return apply_steps(df, spec["steps"], scoring=True, code=code)[0]


def write_csv(df: pl.DataFrame, path: str | Path) -> str:
    """Write bytes that are identical on every platform and return their SHA-256."""
    data = df.write_csv(line_terminator="\n").encode()
    Path(path).write_bytes(data)
    return hashlib.sha256(data).hexdigest()


def training_table(lf: pl.LazyFrame, types: dict, steps: list, target: str | None, code: Path | None = None):
    """Typed rows after the table steps, without rows whose target is missing."""
    df, log = apply_steps(cast_table(lf, types).collect(), steps, code=code)
    if target:
        before = df.height
        df = df.filter(pl.col(target).is_not_null())
        if df.height < before:
            log.append(
                {"step": len(log) + 1, "op": "target is missing", "before": before, "after": df.height}
            )
    return df, log


def summarize(scores: list[dict[str, float]]) -> dict[str, dict[str, float]]:
    """Mean and standard deviation of each metric over the folds that have it."""
    out = {}
    for name in scores[0]:
        values = [s[name] for s in scores if name in s and math.isfinite(s[name])]
        if len(values) == len(scores):
            out[name] = {
                "mean": float(np.mean(values)),
                "sd": float(np.std(values, ddof=1)) if len(values) > 1 else 0.0,
            }
    return out
