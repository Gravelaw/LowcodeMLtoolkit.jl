"""Numbers and lists as people read them. The same rules as `num`, `pct` and `precision` in ui/core.js, so that a
report says the same wherever it is written."""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Iterable
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

_YEAR = re.compile(r"(^|[^A-Za-z])(year|yr)$|[a-z]Year$", re.I)


def _short(value: float) -> Decimal:
    """The number as it is written, 1294.05, and not as the computer holds it, a little below. Browsers round the
    written one in `toLocaleString`, but the held one in `toFixed`."""
    return Decimal(str(float(value)))


def _rounded(value: float | Decimal, places: int, least: int = 0) -> str:
    """At most `places` digits behind the point, at least `least`, with commas. A half is rounded up, as in browsers."""
    # `quantize` needs room for every digit in front of the point as well.
    text = f"{Decimal(value).quantize(Decimal(1).scaleb(-places), ROUND_HALF_UP):,f}"
    if places > least:
        whole, _, rest = text.partition(".")
        rest = rest[:least] + rest[least:].rstrip("0")
        text = f"{whole}.{rest}" if rest else whole
    return "0" if text == "-0" else text


def num(value: Any, digits: int = 4) -> str:
    if value is None or value == "" or (isinstance(value, float) and not math.isfinite(value)):
        return "–"
    if isinstance(value, bool) or not isinstance(value, int | float):
        return str(value).lower() if isinstance(value, bool) else str(value)
    size = abs(value)
    if size < 1e15 and float(value).is_integer():
        return f"{int(value):,}"
    if size < 1e-4 or size >= 1e9:
        if isinstance(value, int):
            return f"{value:,}"
        mantissa, _, power = f"{value:.2e}".partition("e")
        return f"{mantissa}e{int(power):+d}"
    if size >= 1000:
        return _rounded(_short(value), 0 if size >= 1e5 else 1)
    return _rounded(_short(value), max(0, digits - 1 - math.floor(math.log10(size))))


def pct(share: float | None, digits: int = 1) -> str:
    return "–" if share is None else f"{_rounded(100 * share, digits, digits)}%"


def p_text(p: float | None) -> str:
    return "–" if p is None else "< 0.0001" if p < 0.0001 else f"{p:.4f}"


def plural(count: int, word: str) -> str:
    return f"{count:,} {word}{'' if count == 1 else 's'}"


def listed(names: Iterable[str], most: int = 5) -> str:
    names = list(names)
    if len(names) > most:
        return f"{', '.join(names[:most])} and {len(names) - most} more"
    return " and ".join(filter(None, [", ".join(names[:-1]), *names[-1:]]))


def _names_rows(name: str) -> bool:
    from .data import names_rows  # not at the top: data.py needs nothing from here, but it is slow to load

    return names_rows(name)


def precision(values: Iterable[Any], name: str) -> Callable[[Any], str]:
    """One precision for a whole column, so digits line up. A year or a number that names something has no comma."""
    numbers = [v for v in values if isinstance(v, int | float) and not isinstance(v, bool)]
    whole = all(float(v).is_integer() for v in numbers)
    if whole and " " not in name and (_names_rows(name) or _YEAR.search(name)):
        return lambda v: str(int(v)) if isinstance(v, int | float) else str(v)
    if whole:
        return lambda v: num(v, 6)
    largest = max((abs(v) for v in numbers if math.isfinite(v)), default=0) or 1
    digits = min(6, max(0, 3 - math.floor(math.log10(largest))))

    def say(v: Any) -> str:
        if isinstance(v, float) and 1e9 <= abs(v) < 1e15:  # not 2.06e+9 beside 2,140,549,626
            v = math.floor(v + 0.5)
        if not isinstance(v, int | float) or largest >= 1e9 or (v != 0 and abs(v) < 0.5 * 10**-digits):
            return num(v)
        return _rounded(_short(v), digits, digits) if math.isfinite(v) else "–"

    return say
