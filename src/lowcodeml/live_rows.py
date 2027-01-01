"""What one row of a live model must look like, as a Pydantic model that is made from the types of its columns. It says
which rows cannot be read, before the values are read, and describes the rows for other programs."""

from __future__ import annotations

import datetime as dt
from decimal import Decimal
from functools import lru_cache
from typing import Annotated, Any, Union

import numpy as np
from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    InstanceOf,
    Strict,
    TypeAdapter,
    ValidationError,
    create_model,
)
from pydantic_core import PydanticCustomError

from . import portable as core


def _whole(text: str) -> str:
    if not text.isascii() and text != text.encode(errors="ignore").decode():
        raise PydanticCustomError("broken_text", "half of a Unicode character")
    return text


# Any single value is taken, because the text of it is read as in a file: "3" and 3 are the same number. Python code may
# also send dates and exact decimals as they are.
Text = Annotated[str, Strict(), AfterValidator(_whole)]
Cell = (
    *(Text, bool, int, float, dt.datetime, dt.date, dt.time, dt.timedelta, Decimal),
    InstanceOf[np.generic],
)
MESSAGES = {
    "missing_column": "column is missing",
    "not_a_value": "must be text, a number, true/false or null",
    "broken_text": "is not valid text (half of a Unicode character)",
}
ORDER = [*MESSAGES]
JSON_TYPES = {
    **dict.fromkeys(core.NUMERIC_TYPES, "number"),
    **dict.fromkeys(core.WHOLE_TYPES, "integer"),
    **dict.fromkeys(core.YES_NO_TYPES, "boolean"),
}


def json_type(kind: str) -> dict:
    """How a program that writes JSON sends a value of this type."""
    if kind in core.CLOCK_TYPES:
        return {"type": "string"}  # "time" would ask for an offset, as "date-time" does below
    if kind in core.DATE_TYPES:
        # "date-time" would ask for an offset, which a time that the clocks showed does not have.
        return {"type": "string"} | ({} if kind in core.MOMENT_TYPES else {"format": "date"})
    return {"type": JSON_TYPES.get(kind, "string")}


@lru_cache(maxsize=32)
def _checker(columns: tuple[tuple[str, str], ...]) -> TypeAdapter:
    """Column names can be anything, such as "2024 sales", so the fields have names of their own."""
    fields: dict[str, Any] = {
        f"c{i}": (
            Annotated[Union[(*Cell, None)], Field(alias=name)],
            ...,
        )
        for i, (name, kind) in enumerate(columns)
    }
    return TypeAdapter(list[create_model("Row", __base__=_Row, **fields)])


class _Row(BaseModel):
    model_config = ConfigDict(extra="ignore")


def problems(rows: list[dict], inputs: dict[str, str]) -> list[dict]:
    """Values that cannot be read at all: `row` from 1, `column`, `message` for people and `code` for programs."""
    try:
        _checker(tuple(inputs.items())).validate_python(rows)
    except ValidationError as error:
        found: dict[tuple[int, str], str] = {}
        for one in error.errors(include_url=False, include_context=False, include_input=False):
            place, column = one["loc"][0], one["loc"][1]
            if one["type"] == "missing":
                code = "missing_column"
            else:
                code = "broken_text" if one["type"] == "broken_text" else "not_a_value"
            # A value is held against every kind of value. Only one of them says that its text is broken.
            if found.get((place, column)) != "broken_text":
                found[place, column] = code
        place = {c: i for i, c in enumerate(inputs)}
        order = sorted(found.items(), key=lambda f: (ORDER.index(f[1]), f[0][0], place[f[0][1]]))
        return [
            {
                **{"row": row + 1, "column": column, "message": MESSAGES[code], "code": code},
                **({} if code == "broken_text" else {"expected": core.TYPES[inputs[column]]}),
            }
            for (row, column), code in order
        ]
    return []
