"""What each kind of database calls its types, and the queries that the app writes for it.

Nothing here connects. A `Rule` says how a column is read, what it becomes in the project, and which conditions the
server may check itself. A condition is always checked again here afterwards (`source_helper.finish`), so the server may
send too many rows, but never too few.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation

from .portable import PipelineError
from .reading import looks_like_data

# `fields` are those that have to be filled in, `secret` is what opens the door, `period` says that a range of time has to
# be chosen, and `versions` that older states of a table can be read.
KINDS = {
    "postgresql": {
        "label": "PostgreSQL or TimescaleDB",
        "port": 5432,
        "extra": "postgres",
        "fields": ["address", "database", "user"],
        "secret": "Password",
    },
    "clickhouse": {
        "label": "ClickHouse",
        "port": 8443,
        "extra": None,
        "fields": ["address"],
        "secret": "Password",
        "web": True,
    },
    "influxdb": {
        "label": "InfluxDB 3",
        "port": 8181,
        "extra": None,
        "fields": ["address", "database"],
        "secret": "Token",
        "web": True,
        "period": True,
    },
    "oracle": {
        "label": "Oracle",
        "port": 2484,
        "extra": "oracle",
        "fields": ["address", "database", "user"],
        "secret": "Password",
    },
    "delta": {
        "label": "Delta Lake, in a folder",
        "port": None,
        "extra": "delta",
        "fields": ["folder"],
        "secret": None,
        "versions": True,
    },
}
OPS = {
    "=": "is",
    "!=": "is not",
    "<": "is below",
    "<=": "is at most",
    ">": "is above",
    ">=": "is at least",
    "in": "is one of",
    "blank": "is blank",
    "not_blank": "is not blank",
}
UNITS = ("days", "weeks", "months", "years")
EXACT = "exact"  # read as text first, then the narrowest exact type that holds all values
# Names that suggest a person. By name only: what a column really holds is not looked at.
_PERSONAL = re.compile(
    r"(?:^|_)(?:e_?mail|mail|phone|telephone|tel|mobile|cell|fax|street|address|addr|zip_?code|postal_?code|post_?code|"
    r"birth|birth_?date|birth_?day|date_of_birth|dob|born|first_?name|last_?name|sur_?name|full_?name|maiden_?name|"
    r"passport|ssn|social_security|national_id|iban)(?:_|$|\d)"
)


@dataclass
class Rule:
    """How one column travels."""

    name: str
    type: str  # as the server calls it
    target: str  # integer, exact, number, boolean, date, datetime, moment (with a zone) or text; "" cannot be copied
    read: str  # the expression that the server gets
    sent: bool = True  # whether the server may check conditions on it
    note: str = ""
    about: str = ""
    size: tuple[int, int] | None = None  # digits and decimals, when the server knows them
    plain: str = ""  # the column itself, where a condition on it can use an index
    order: str = ""  # the expression whose order is the one of DuckDB, for text
    extra: dict = field(default_factory=dict)


def meant(kind: str, types: dict[str, str]) -> dict[str, str]:
    """What the server knows of its columns that their values alone do not say, by the names of its types: a time of day
    ("clock"), a length of time ("length"), or the zone in which moments are read there."""
    out = {}
    for column, shown in types.items():
        if kind == "postgresql" and re.match(r"time(\(\d\))?( without time zone)?$", shown):
            out[column] = "clock"
        elif (kind == "postgresql" and shown.startswith("interval") and not shown.endswith("]")) or (
            kind == "oracle"
            and shown.startswith("INTERVAL DAY")  # one of years and months has no fixed length
        ):
            out[column] = "length"
        elif kind == "clickhouse" and (
            found := re.fullmatch(r"(?:Nullable\()?DateTime(?:64)?\((?:\d, ?)?'([^']+)'\)+", shown)
        ):
            out[column] = found[1]
    return out


def looks_personal(column: str) -> bool:
    words = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", column)
    return bool(_PERSONAL.search(re.sub(r"[^a-z0-9]+", "_", words.lower())))


_VALUE = re.compile(
    r"[^@\s]+@[^@\s]+\.\w+"  # an e-mail address
    r"|\d{4}-\d{1,2}|\d{4}-?\d{2}-?\d{2}([ T].*)?"
    r"|\d{1,2}[-. ]+[^\W\d]{3,9}[-., ]+\d{4}|[^\W\d]{3,9}[-. ]+\d{1,2}[-., ]+\d{4}"  # 7 March 1931, March 7, 1931
)


def is_value(column: str) -> bool:
    """Whether a name is itself a number, a date or an e-mail address. That is how it looks when a file without names was
    loaded into the database, or when a table was turned, so that its values became columns."""
    name = column.strip().replace("_", "-")
    return looks_like_data(name) or bool(_VALUE.fullmatch(name))


def quoted(kind: str, name: str) -> str:
    if "\0" in name:
        raise PipelineError("A name can't hold this character.")
    if kind == "clickhouse":
        return "`" + name.replace("\\", "\\\\").replace("`", "\\`") + "`"
    return '"' + name.replace('"', '""') + '"'


# ---- PostgreSQL

_PG_WHOLE = {"int2", "int4", "int8"}
_PG_TEXT = {"text", "varchar", "citext", "name"}


def _in_years(q: str, base: str) -> str:
    """PostgreSQL knows dates before Christ and after the year 200000. Nothing here can hold them, so they come as dates
    without an end, which `source_helper.finish` counts and makes blank."""
    return (
        f"case when {q} >= '10000-01-01' then 'infinity'::{base} when {q} < '0001-01-01' then '-infinity'::{base} "
        f"else {q} end"
    )


def postgres_rule(
    name: str, base: str, shown: str, modifier: int, kind: str = "b", category: str = "", about: str = ""
) -> Rule:
    """`base` is the name of the type in pg_type, `modifier` its atttypmod, `kind` and `category` its typtype and
    typcategory."""
    q = quoted("postgresql", name)
    rule = Rule(
        name, shown, "text", f"{q}::text", about=about, plain=f"{q}::text", order=f'{q}::text collate "C"'
    )
    if base in _PG_WHOLE:
        rule.target, rule.read = "integer", q
    elif base == "oid":
        rule.target, rule.read = "integer", f"{q}::bigint"
    elif base == "numeric":
        if (
            modifier >= 4
            and (digits := (modifier - 4) >> 16 & 0xFFFF) <= 38
            and (modifier - 4) & 0x7FF <= digits
        ):
            # A negative number of decimals is stored above 1023 and takes the other way.
            rule.target, rule.read, rule.size = "number", q, (digits, (modifier - 4) & 0x7FF)
        else:
            rule.target = EXACT
    elif base == "money":
        rule.target, rule.read, rule.sent = EXACT, f"{q}::numeric::text", False
        rule.note = "money without its currency sign"
    elif base == "float8":
        rule.target, rule.read = "number", q
    elif base == "float4":
        rule.target, rule.read, rule.sent = "number", q, False
    elif base == "bool":
        rule.target, rule.read = "boolean", q
    elif base == "date":
        rule.target, rule.read = "date", _in_years(q, base)
    elif base == "timestamp":
        rule.target, rule.read = "datetime", _in_years(q, base)
    elif base == "timestamptz":
        rule.target, rule.read = "moment", _in_years(q, base)
    elif base == "bpchar":
        rule.sent = False  # the server ignores spaces at the end when it compares
        rule.read = f"rtrim({q}::text, ' ')"
    elif base in _PG_TEXT:
        rule.plain = q
    elif base == "bytea":
        rule.read, rule.sent = f"encode({q}, 'hex')", False
        rule.note = "bytes, written as hexadecimal text"
    elif kind == "e" or base == "uuid":
        pass
    else:
        rule.sent = False
        if category == "A":
            rule.note = "a list, written as text"
        elif base in ("json", "jsonb", "xml", "hstore"):
            rule.note = f"{base}, written as text"
        elif base not in ("time", "inet", "cidr", "macaddr"):
            rule.note = f"the type {shown} is written as text"
    if rule.target != "text":
        rule.plain = rule.order = f"{q}::bigint" if base == "oid" else q  # -1 is a large number as an oid
    return rule


# ---- ClickHouse

_CH_WHOLE = re.compile(r"U?Int(8|16|32|64)")
_CH_LARGE = re.compile(r"U?Int(128|256)")


def _inside(text: str, wrapper: str) -> str | None:
    start = f"{wrapper}("
    return text[len(start) : -1] if text.startswith(start) and text.endswith(")") else None


def clickhouse_rule(name: str, shown: str, about: str = "") -> Rule:
    base, q = shown, quoted("clickhouse", name)
    while (inner := _inside(base, "Nullable") or _inside(base, "LowCardinality")) is not None:
        base = inner
    rule = Rule(name, shown, "text", f"toString({q})", about=about, plain=q, order=q)
    if _CH_WHOLE.fullmatch(base):
        rule.target, rule.read = "integer", q
    elif _CH_LARGE.fullmatch(base):
        rule.target = EXACT
    elif base in ("Float32", "Float64", "BFloat16"):
        rule.target, rule.read, rule.sent = (
            "number",
            f"toFloat64({q})" if base == "BFloat16" else q,
            base == "Float64",
        )
    elif found := re.fullmatch(r"Decimal\((\d+), ?(\d+)\)", base):
        rule.size = (int(found[1]), int(found[2]))
        rule.target, rule.read = ("number", q) if rule.size[0] <= 38 else (EXACT, f"toString({q})")
    elif base == "Bool":
        rule.target, rule.read = "boolean", q
    elif base in ("Date", "Date32"):
        rule.target, rule.read = "date", f"toDate32({q})"
    elif base.startswith("DateTime64"):
        digits = int(re.match(r"DateTime64\((\d)", base)[1])
        rule.target, rule.read = (
            "moment",
            f"toDateTime64({q}, {3 if digits <= 3 else 6 if digits <= 6 else 9}, 'UTC')",
        )
    elif base.startswith("DateTime"):
        rule.target, rule.read = "moment", f"toDateTime64({q}, 3, 'UTC')"
    elif base == "String":
        rule.read = f"toValidUTF8({q})"
    elif base.startswith("FixedString"):
        rule.read, rule.sent = f"toStringCutToZero({q})", False
    elif base.startswith("Enum") or base == "UUID":
        rule.plain = rule.order = f"toString({q})"
    elif base in ("IPv4", "IPv6") or base.startswith(("Time", "Interval")):
        rule.sent = False
    elif base.startswith(("AggregateFunction", "Nothing", "QBit")):
        rule.target, rule.read, rule.sent = "", "", False
        rule.note = f"the type {shown} can't be copied"
    else:  # Array, Map, Tuple, Nested, JSON, Variant, Dynamic
        rule.read, rule.sent = f"toJSONString({q})", False
        rule.note = "written as text"
    return rule


# ---- Oracle

_ORA_TEXT = {"VARCHAR2", "NVARCHAR2", "VARCHAR", "NCHAR", "CHAR"}


def oracle_rule(
    name: str,
    shown: str,
    digits: int | None = None,
    decimals: int | None = None,
    about: str = "",
    utf8: bool = True,
) -> Rule:
    """All but binary fractions travels as text. The driver would make a fraction of a NUMBER, which changes long
    numbers, and forgets the zone of a time. `utf8` says that the server sorts texts as they are sorted here. The point
    of a number is set for the whole connection, see `source_oracle`."""
    q = quoted("oracle", name)
    base = re.sub(r"\(.*?\)", "", shown)
    rule = Rule(name, shown, "text", q, about=about, plain=q, order=q)
    if base in ("NUMBER", "FLOAT"):
        # Oracle leaves the zero before the point away, and nothing here reads .5 as a number.
        rule.read = rf"regexp_replace(to_char({q}, 'TM9'), '^(-?)\.', '\10.')"
        rule.target, rule.extra = EXACT, {"round": True}
        if base == "FLOAT":
            rule.target, rule.sent, rule.extra = "number", False, {"cast": "double"}
        elif digits and decimals is not None and 0 <= decimals <= digits <= 38:
            whole = decimals == 0 and digits <= 18
            rule.target, rule.size = "integer" if whole else "number", None if whole else (digits, decimals)
            rule.extra = {"cast": "bigint" if whole else f"decimal({digits}, {decimals})"}
    elif base in ("BINARY_DOUBLE", "BINARY_FLOAT"):
        rule.target, rule.sent = "number", base == "BINARY_DOUBLE"
    elif base == "BOOLEAN":
        rule.target, rule.read = "boolean", f"case when {q} then 'true' when not {q} then 'false' end"
        rule.extra = {"cast": "boolean"}
    elif base == "DATE":  # with a time of day, in spite of its name
        rule.target, rule.read = "datetime", _ora_time(q, "")
    elif base == "TIMESTAMP":
        rule.target, rule.read = "datetime", _ora_time(q, ".FF6")
    elif base in ("TIMESTAMP WITH TIME ZONE", "TIMESTAMP WITH LOCAL TIME ZONE"):
        rule.target, rule.read = "moment", _ora_time(f"sys_extract_utc({q})", ".FF6")
    elif base in ("CHAR", "NCHAR"):
        # Filled up with spaces to its size. A text of spaces only then arrives as a blank.
        rule.read, rule.sent, rule.extra = f"rtrim({q}, ' ')", False, {"blank": False}
    elif base in ("CLOB", "NCLOB", "LONG"):
        rule.sent, rule.extra = False, {"blank": base == "LONG", "long": True}
    elif base == "RAW":
        rule.read, rule.sent, rule.note = f"lower(rawtohex({q}))", False, "bytes, written as hexadecimal text"
    elif base in ("ROWID", "UROWID"):
        rule.read, rule.sent = f"rowidtochar({q})", False
    elif base.startswith("INTERVAL"):
        rule.read, rule.sent, rule.note = f"to_char({q})", False, f"the type {shown} is written as text"
        if base.startswith("INTERVAL DAY"):  # +01 02:03:04 as "1 days 02:03:04", with the sign at both parts
            above = rf"regexp_replace(to_char({q}), '^\+0*(\d+) ', '\1 days ')"
            rule.read = rf"regexp_replace({above}, '^-0*(\d+) ', '-\1 days -')"
    elif base in ("JSON", "VECTOR", "XMLTYPE"):
        rule.read = {
            "JSON": f"json_serialize({q} returning clob)",
            "VECTOR": f"from_vector({q} returning clob)",
            "XMLTYPE": f"xmlserialize(content {q} as clob)",
        }[base]
        rule.sent, rule.extra, rule.note = False, {"long": True}, f"{base}, written as text"
    elif base not in _ORA_TEXT:
        rule.target, rule.read, rule.sent = "", "", False
        rule.note = f"the type {shown} can't be copied"
    if rule.target == "text" and (not utf8 or base == "NVARCHAR2"):
        rule.extra["ordered"] = False
    if found := re.match(r"TIMESTAMP\(([789])\)", shown):
        rule.note = f"times with {found[1]} digits after the second, cut after the millionth of a second"
    return rule


def _ora_time(q: str, more: str) -> str:
    """Oracle knows dates before Christ; see `_in_years`."""
    return f"case when {q} < date '0001-01-01' then '-infinity' else to_char({q}, 'YYYY-MM-DD HH24:MI:SS{more}') end"


# ---- InfluxDB 3


def influx_rule(name: str, shown: str) -> Rule:
    q = quoted("influxdb", name)
    rule = Rule(name, shown, "text", f"cast({q} as varchar)", plain=q, order=q)
    if shown == "Int64":
        rule.target, rule.read = "integer", q
    elif shown == "UInt64":
        rule.target, rule.sent = EXACT, False
    elif shown == "Float64":
        rule.target, rule.read = "number", q
    elif shown == "Boolean":
        rule.target, rule.read = "boolean", q
    elif shown.startswith("Timestamp("):  # always UTC, to the billionth of a second
        rule.target, rule.read, rule.extra = "moment", q, {"utc": True}
    elif shown.startswith("Dictionary"):
        rule.type = "tag"
    elif not shown.startswith(("Utf8", "LargeUtf8")):
        rule.sent, rule.note = False, f"the type {shown} is written as text"
    return rule


# ---- Delta Lake, read by DuckDB


def delta_rule(name: str, shown: str) -> Rule:
    q = quoted("delta", name)
    rule = Rule(name, shown.lower(), "text", q, plain=q, order=q)
    if shown in ("TINYINT", "SMALLINT", "INTEGER", "BIGINT"):
        rule.target = "integer"
    elif shown in ("DOUBLE", "FLOAT"):
        rule.target, rule.sent = "number", shown == "DOUBLE"
    elif found := re.fullmatch(r"DECIMAL\((\d+),\s*(\d+)\)", shown):
        rule.target, rule.size = "number", (int(found[1]), int(found[2]))
    elif shown == "BOOLEAN":
        rule.target = "boolean"
    elif shown in ("DATE", "TIMESTAMP", "TIMESTAMP WITH TIME ZONE", "TIMESTAMPTZ"):
        rule.target = {"DATE": "date", "TIMESTAMP": "datetime"}.get(shown, "moment")
        rule.read = _in_years(q, {"date": "date", "datetime": "timestamp"}.get(rule.target, "timestamptz"))
    elif shown == "BLOB":
        rule.read, rule.sent, rule.note = f"lower(hex({q}))", False, "bytes, written as hexadecimal text"
    elif shown != "VARCHAR":
        rule.read, rule.sent = f"to_json({q})::varchar", False
        rule.note = "written as text"
    return rule


def finer(rule: Rule) -> bool:
    """Whether its times come with billionths of a second. Everything here goes by millionths, and leaves the rest off."""
    return rule.target == "moment" and bool(re.search(r"^Timestamp\(|DateTime64\([789]", rule.type))


def cut(time: str) -> str:
    """A TIMESTAMP_NS of DuckDB in whole millionths of a second, always the one before. DuckDB itself would round."""
    n = f"epoch_ns({time})"
    return f"make_timestamp(({n} - (({n} % 1000 + 1000) % 1000)) // 1000)"


def _in_millionths(one: dict) -> list[dict] | None:
    """A condition on such times for the server: it lets through all rows that fit without the rest, and maybe some more.
    None when it can't be said like that."""
    if one["op"] == "in":
        return None
    if one["op"] not in ("=", "<="):
        return [one]
    try:
        after = datetime.fromisoformat(one["value"]) + timedelta(microseconds=1)
    except OverflowError:
        return None
    return [
        *([{**one, "op": ">="}] if one["op"] == "=" else []),
        {**one, "op": "<", "value": after.isoformat(sep=" ")},
    ]


# ---- which rows


def _fits(rule: Rule, value: object) -> str:
    """A value as plain text of the kind that the column holds. Refuses anything else, so nothing odd gets into a query."""
    text = str(value).strip() if rule.target != "text" else str(value)
    if "\0" in text:
        raise PipelineError(f"'{rule.name}' can't be compared with this value.")
    try:
        if rule.target in ("integer", "number", EXACT):
            number = Decimal(text)
            if not number.is_finite() or abs(number.adjusted()) > 300:
                raise ValueError
            return format(number, "f")
        if rule.target == "boolean":
            return {
                "true": "true",
                "yes": "true",
                "1": "true",
                "false": "false",
                "no": "false",
                "0": "false",
            }[text.lower()]
        if rule.target == "date":
            return date.fromisoformat(
                text[:10] if re.fullmatch(r"\d{4}-\d\d-\d\d[T ]00:00(:00)?", text) else text
            ).isoformat()
        if rule.target in ("datetime", "moment"):
            moment = datetime.fromisoformat(text)
            if moment.tzinfo:
                if rule.target == "datetime":
                    raise PipelineError(
                        f"'{rule.name}' has times without a time zone. Leave the zone out of {text}."
                    )
                moment = moment.astimezone(UTC).replace(tzinfo=None)
            return moment.isoformat(sep=" ")
    except PipelineError:
        raise
    except (ValueError, KeyError, InvalidOperation, OverflowError):
        kinds = {"boolean": "yes or no", "date": "a date such as 2026-03-31"}
        kinds |= dict.fromkeys(
            ("datetime", "moment"), "a date or time such as 2026-03-31 or 2026-03-31 14:30"
        )
        wanted = kinds.get(rule.target, "a number")
        raise PipelineError(f"'{rule.name}' needs {wanted}, not \"{text[:60]}\".") from None
    return text


def _months_before(day: date, months: int) -> date:
    count = day.year * 12 + day.month - 1 - months
    year, month = divmod(count, 12)
    if year < 1:
        raise PipelineError("That is too long ago.")
    for last in range(day.day, 27, -1):
        try:
            return date(year, month + 1, last)
        except ValueError:
            continue
    return date(year, month + 1, day.day)


def period(rule: Rule, since: dict, today: date) -> list[dict]:
    """A period as conditions: {"column", "last": 24, "unit": "months"} or {"column", "from", "to"}; both days count."""
    if rule.target not in ("date", "datetime", "moment"):
        raise PipelineError(f"'{rule.name}' holds no dates, so it can't choose a period.")
    column = rule.name
    if since.get("last") is not None:
        try:
            count = int(since["last"])
        except (TypeError, ValueError):
            count = 0
        unit = since.get("unit", "months")
        if count < 1 or unit not in UNITS:
            raise PipelineError(f"A period is a number of {', '.join(UNITS)}, such as 24 months.")
        try:
            first = (
                today - timedelta(days=count * (7 if unit == "weeks" else 1))
                if unit in ("days", "weeks")
                else _months_before(today, count * (12 if unit == "years" else 1))
            )
        except OverflowError:
            raise PipelineError("That is too long ago.") from None
        return [{"column": column, "op": ">=", "value": first.isoformat()}]
    out = []
    day = Rule(column, "", "date", "")
    first, last = (_fits(day, since[k]) if since.get(k) else None for k in ("from", "to"))
    if not first and not last:
        raise PipelineError("Say from when, or until when.")
    if first and last and first > last:
        raise PipelineError("The period ends before it begins.")
    if first:
        out.append({"column": column, "op": ">=", "value": first})
    if last:
        after = (date.fromisoformat(last) + timedelta(days=1)).isoformat()  # the last day counts to its end
        out.append({"column": column, "op": "<", "value": after})
    return out


def checked(rules: dict[str, Rule], where: list[dict]) -> list[dict]:
    """Conditions with values that fit their columns. All of them have to hold."""
    out = []
    for one in where:
        column, op, value = one.get("column"), one.get("op"), one.get("value")
        if column not in rules:
            raise PipelineError(f"There is no column '{column}' to choose rows by.", "column_missing")
        if op not in OPS:
            raise PipelineError(f"Unknown comparison '{op}'. Use one of: {', '.join(OPS)}.")
        rule = rules[column]
        if not rule.target:
            raise PipelineError(f"'{column}' can't be used to choose rows: {rule.note}.")
        if op in ("blank", "not_blank"):
            out.append({"column": column, "op": op})
        elif op == "in":
            values = (
                value
                if isinstance(value, list)
                else [v.strip() for v in str(value or "").split(",") if v.strip()]
            )
            values = [_fits(rule, v) for v in values]
            if not values:
                raise PipelineError(f"Say which values of '{column}' to keep.")
            out.append({"column": column, "op": op, "value": values})
        else:
            if value is None or (str(value).strip() == "" and rule.target != "text"):
                raise PipelineError(f"Say what to compare '{column}' with.")
            if rule.target == "boolean" and op not in ("=", "!="):
                raise PipelineError(f"'{column}' is yes or no, so it can only be equal or not.")
            out.append({"column": column, "op": op, "value": _fits(rule, value)})
    return out


def _pg_value(rule: Rule, value: str) -> str:
    if rule.target == "text":
        # As hexadecimal digits, so that no text can end the value and go on as a query. The bulk copy of PostgreSQL
        # takes no values apart from the query.
        return f"convert_from(decode('{value.encode().hex()}', 'hex'), 'UTF8')"
    kinds = {"boolean": "boolean", "date": "date", "datetime": "timestamp", "moment": "timestamptz"}
    if rule.target in kinds:
        return f"'{value}{'+00' if rule.target == 'moment' else ''}'::{kinds[rule.target]}"
    return f"({value})::float8" if rule.type == "double precision" else f"({value})"


_CH_KINDS = {
    "text": "String",
    "date": "Date32",
    "datetime": "DateTime64(6, 'UTC')",
    "moment": "DateTime64(6, 'UTC')",
    "boolean": "Bool",
}


def _ch_value(rule: Rule, value: str, values: dict[str, str]) -> str:
    name = f"v{len(values)}"
    if rule.target in _CH_KINDS:
        kind = _CH_KINDS[rule.target]
    elif rule.type.removeprefix("Nullable(").startswith("Float64"):
        kind = "Float64"
    else:
        whole, _, rest = value.lstrip("-").partition(".")
        whole_kind = "Int64" if len(whole) < 19 else "Int256"
        kind = f"Decimal({min(76, max(1, len(whole) + len(rest)))}, {len(rest)})" if rest else whole_kind
    values[f"param_{name}"] = (
        value.replace("\\", "\\\\").replace("\t", "\\t").replace("\n", "\\n").replace("\r", "\\r")
    )
    return f"{{{name}:{kind}}}"


def _digits(value: str) -> int:
    return len(value.lstrip("-").replace(".", "").strip("0"))


def _stays(kind: str, rule: Rule, op: str, values: list[str]) -> bool:
    """Whether a condition has to be checked here, because the server would understand it in another way."""
    if not rule.sent or (op in ("<", "<=", ">", ">=") and rule.extra.get("ordered") is False):
        return True
    if kind == "delta":
        # A file notes its largest number without "not a number", which DuckDB takes for the largest of all. It would
        # leave out files that hold such rows.
        return rule.target == "number" and rule.size is None and op in (">", ">=", "!=")
    if kind == "oracle":
        if rule.target == "text":  # an empty text is a blank there, and a long one no text to compare with
            return any(not v or len(v.encode()) > 1000 for v in values)
        if rule.target in ("datetime", "moment", "boolean"):
            return False
        if rule.type.startswith("BINARY"):
            return False
        return any(_digits(v) > 38 or abs(Decimal(v).adjusted()) > 120 for v in values)
    if (
        kind == "influxdb" and rule.target == "integer"
    ):  # it would compare with a fraction, which is not exact
        return any("." in v or len(v.lstrip("-")) > 18 for v in values)
    return False


def _shown(kind: str, rule: Rule, value: str, values: dict[str, str]) -> str:
    """A value in the words of the server. Texts travel beside the query where that is possible."""
    if kind == "postgresql":
        return _pg_value(rule, value)
    if kind == "clickhouse":
        return _ch_value(rule, value, values)
    if kind == "delta":
        return _here(rule, value)
    if rule.target == "text":
        name = f"v{len(values)}"
        values[name] = value
        return f":{name}" if kind == "oracle" else f"${name}"
    if kind == "influxdb":
        return f"timestamp '{value.replace(' ', 'T')}Z'" if rule.target == "moment" else value
    if rule.target == "boolean":
        return value
    if rule.target == "datetime" and rule.type == "DATE" and "." not in value:
        return (
            f"to_date('{value}', 'YYYY-MM-DD HH24:MI:SS')"  # another type would keep an index from being used
        )
    if rule.target in ("datetime", "moment"):
        return f"timestamp '{value}{' +00:00' if rule.target == 'moment' else ''}'"
    if rule.type.startswith("BINARY"):  # 1e300 is no number there without this
        return f"to_binary_double('{value}')"
    return f"({value})"


def sent_conditions(
    kind: str, rules: dict[str, Rule], where: list[dict]
) -> tuple[list[str], dict[str, str], list[dict]]:
    """The conditions for the server, the values that travel beside the query, and the conditions that stay here."""
    out, values, left, asked = [], {}, [], []
    for one in where:
        some = _in_millionths(one) if finer(rules[one["column"]]) else [one]
        asked += some or []
        left += [one] if some is None else []
    for one in asked:
        rule, op = rules[one["column"]], one["op"]
        if op in ("blank", "not_blank"):
            column = quoted(kind, rule.name)
            no = "is null" if op == "blank" else "is not null"
            # "Not a number" and dates without end become blanks on the way, so the server cannot count blanks there.
            certain = rule.target in ("text", "integer", "boolean") and rule.extra.get("blank", True)
            if certain or (kind == "clickhouse" and rule.target == "date") or op == "not_blank":
                out.append(f"{column} {no}")
            else:
                left.append(one)
            continue
        values_ = [one["value"]] if op != "in" else one["value"]
        if _stays(kind, rule, op, values_):
            left.append(one)
            continue
        plain = rule.plain
        if kind == "postgresql" and rule.target == "text":
            # A value has a collation, too, and not one that fits every column: the server then refuses some columns,
            # and uses no index for others.
            plain += ' collate "default"'
        shown = [_shown(kind, rule, v, values) for v in values_]
        if op == "in":
            # ClickHouse wants one type for a whole list, and 1.5 among whole numbers is another one. Oracle takes no more
            # than 1,000 values in a list.
            each = " or ".join(f"{rule.plain} = {v}" for v in shown)
            as_list = kind in ("postgresql", "delta")
            text = f"{plain} in ({', '.join(shown)})" if as_list else f"({each})"
        elif op == "!=":
            text = f"({quoted(kind, rule.name)} is null or {rule.order} <> {shown[0]})"
        else:
            text = f"{plain if op == '=' else rule.order} {op} {shown[0]}"
        if kind == "clickhouse" and rule.type.removeprefix("Nullable(").startswith("Float64"):
            text = f"({text} or isNaN({rule.plain}))"  # DuckDB counts it as the largest value, ClickHouse leaves it out
        out.append(text)
    return out, values, left


def query(
    kind: str,
    table: dict,
    rules: dict[str, Rule],
    columns: list[str],
    where: list[dict],
    limit: int | None = None,
) -> tuple[str, dict[str, str], list[dict]]:
    """The one query for a table: its columns and the rows that are wanted. With the values beside it, and the
    conditions that the server is not asked to check. Their columns come along, under a name that is taken out later."""
    conditions, values, left = sent_conditions(kind, rules, where)
    extra = [c for c in dict.fromkeys(one["column"] for one in where) if c not in columns]
    names = [*columns, *extra]
    chosen = ", ".join(f"{rules[c].read} as {quoted(kind, f'c{i}')}" for i, c in enumerate(names))
    source = f"{quoted(kind, table['schema'])}.{quoted(kind, table['name'])}"
    if kind == "delta":
        source = f"delta_scan({_text(table['place'])}, version = {int(table['version'])})"
    text = f"select {chosen} from {source}"
    if table.get("versions"):  # ClickHouse keeps old versions of a row for a while in these tables
        text += " final"
    if conditions:
        text += " where " + " and ".join(conditions)
    if limit:
        text += f" fetch first {int(limit)} rows only" if kind == "oracle" else f" limit {int(limit)}"
    return text, values, left


# ---- the same conditions in DuckDB, over what arrived


def _text(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _here(rule: Rule, value: str) -> str:
    casts = {"date": "date", "datetime": "timestamp", "moment": "timestamptz", "boolean": "boolean"}
    if rule.target == "text":
        return _text(value)
    if rule.target in casts:
        return f"{_text(value + ('+00' if rule.target == 'moment' else ''))}::{casts[rule.target]}"
    return f"({value})"


def local_conditions(rules: dict[str, Rule], where: list[dict], names: dict[str, str]) -> list[str]:
    """The conditions once more, for DuckDB. `names` is what the columns are called there."""
    out = []
    for one in where:
        rule, op, column = rules[one["column"]], one["op"], names[one["column"]]
        if finer(rule):
            column = cut(f"{column} at time zone 'UTC'")

        def shown(value: str, rule: Rule = rule) -> str:
            return _here(rule, value)

        if op in ("blank", "not_blank"):
            out.append(f"{column} is {'' if op == 'blank' else 'not '}null")
        elif op == "in":
            out.append(f"{column} in ({', '.join(shown(v) for v in one['value'])})")
        elif op == "!=":
            out.append(f"{column} is distinct from {shown(one['value'])}")
        else:
            out.append(f"{column} {op} {shown(one['value'])}")
    return out


def in_words(where: list[dict]) -> str:
    """The conditions as a sentence, for a question and for the origin of a table."""
    parts = []
    for one in where:
        value = one.get("value")
        shown = (
            "" if value is None else f" {', '.join(map(str, value)) if isinstance(value, list) else value}"
        )
        parts.append(f"{one['column']} {OPS[one['op']]}{shown}")
    return " and ".join(parts)
