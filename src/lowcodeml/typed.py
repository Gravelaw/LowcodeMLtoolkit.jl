"""Commands that a text tells a person to type: for the right project, and with every name in quotes that needs them.

A name of a table, a column or a file can come from somebody else's file. So nothing in it may act as a command of its own
where a person pastes the line.
"""

from __future__ import annotations

import os
import re
import shlex
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .project import Store

_PLAIN = re.compile(r"[\w+=:./\\-]+", re.ASCII)
_NEVER = re.compile(r'["$`%\n\r]')  # inside quotes these still mean something to cmd or PowerShell


def word(part: Any) -> str:
    """One word of a command as a person types it on this computer."""
    part = str(part)
    if os.name != "nt":
        return shlex.quote(part)
    if _PLAIN.fullmatch(part):
        return part
    return f'"{_NEVER.sub("…", part)}"'


def command(store: Store | None, *parts: Any, also: str = "") -> str:
    """`ithax-ml` with these words, in the project of `store`. `also` goes in as it is, such as `--order …`."""
    said = ["ithax-ml", *map(word, parts), *([also] if also else [])]
    if store is not None:
        said += ["-p", word(store.path)]
    return " ".join(said)
