"""The optional parts of the app, and the command that adds one the way this app was installed."""

from __future__ import annotations

import importlib.util
import os
import re
import sys
import tomllib
from pathlib import Path


def _toml(path: Path) -> dict:
    try:
        return tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _source(tool: dict, extras: list[str]) -> str:
    """The app as uv was told to install it, with these extras: from PyPI, a file or folder, or a repository."""
    named = f"[{','.join(extras)}]" if extras else ""
    if place := next(
        (tool[k] for k in ("path", "directory", "editable") if isinstance(tool.get(k), str)), None
    ):
        return f"{place}{named}"
    if isinstance(tool.get("git"), str):
        address, _, wanted = tool["git"].partition("?")
        found = re.search(r"(?:^|&)(?:rev|tag|branch)=([^&]+)", wanted)
        return f"ithax-ml{named} @ git+{address}{f'@{found[1]}' if found else ''}"
    return f"ithax-ml{named}{tool.get('specifier', '')}"


def command(extra: str | None = None, again: str | None = None) -> str:
    """What to type to add an extra. `uv tool install` replaces the choice from before, so the extras and packages that
    are there are named again. Without an extra it repairs the installation. `again` is a package to fetch anew."""
    home = Path(sys.prefix)
    receipt = _toml(home / "uv-receipt.toml").get("tool", {}).get("requirements", [])
    if tool := next((r for r in receipt if r.get("name") == "ithax-ml"), None):
        extras = sorted({*tool.get("extras", []), extra} - {None, "gpu"})  # gpu is empty by now
        words = ["uv tool install"]
        if not extra:
            words.append("--reinstall")
        elif again:
            words.append(f"--reinstall-package {again}")
        if "networks" in extras:
            words.append("--torch-backend auto")  # else Windows gets a PyTorch without graphics cards
        if "editable" in tool:
            words.append("--editable")
        words += [f'--with "{r["name"]}{r.get("specifier", "")}"' for r in receipt if r is not tool]
        return f'{" ".join(words)} "{_source(tool, extras)}"'
    wanted = f"ithax-ml[{extra}]" if extra else "ithax-ml"
    if (home.parent / "uv.lock").is_file():  # a project of uv, which would remove what it does not know of
        if _toml(home.parent / "pyproject.toml").get("project", {}).get("name") == "ithax-ml":
            return f"uv sync --inexact --extra {extra}" if extra else "uv sync --reinstall"
        return f'uv add "{wanted}"' if extra else "uv sync --reinstall"
    fresh = "" if extra and not again else "--force-reinstall " if not extra else "--upgrade "
    if importlib.util.find_spec("pip"):
        python = f'"{sys.executable}"' if " " in sys.executable else sys.executable
        start = "& " if os.name == "nt" and " " in sys.executable else ""  # PowerShell runs no text in quotes
        return f'{start}{python} -m pip install {fresh}"{wanted}"'
    fresh = fresh.replace("--force-reinstall", "--reinstall")
    card = "--torch-backend auto " if extra == "networks" else ""
    return f'uv pip install {card}{fresh}--python "{sys.executable}" "{wanted}"'


def how_to_install(package: str, extra: str | None = None, again: bool = False) -> str:
    """What to do when a package is missing, or with `again` when it is there in the wrong form. Without the name of its
    extra, it belongs to every installation. The app has to be closed, because Windows does not replace files that are in use."""
    return f"Close the app, run this command in a terminal, and open the app again: {command(extra, package if again else None)}"
