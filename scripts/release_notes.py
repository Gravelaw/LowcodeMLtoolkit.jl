"""Print what CHANGELOG.md says about one version: `python scripts/release_notes.py 0.2.0b1`."""

import re
import sys
from pathlib import Path


def notes(text: str, version: str) -> str:
    """The part under `## 0.2.0b1`, up to the next version."""
    found = re.search(rf"^## {re.escape(version)}(?: [^\n]*)?\n(.*?)(?=^## |\Z)", text, re.M | re.S)
    if not found or not found[1].strip():
        raise SystemExit(f"CHANGELOG.md says nothing about version {version}.")
    return found[1].strip()


if __name__ == "__main__":
    print(notes((Path(__file__).parent.parent / "CHANGELOG.md").read_text(encoding="utf-8"), sys.argv[1]))
