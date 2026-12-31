"""How the record of live use names its rows without telling whose they are.

Ids can be names, addresses or numbers that anybody can count through. So a row is stored under a checksum that needs a
secret, and the secret never lies in the folder of the record: `live-secrets.json` in the project, or a file beside the
folder of a model that has no project. Who has only the record cannot find out whose rows they are by trying all ids.

In memory rows go by a plain checksum. It gets its secret where a line is written, and lines from before there was a
secret (their keys are shorter) get it when they are read.
"""

from __future__ import annotations

import hashlib
import secrets as chance
from pathlib import Path

import polars as pl

from .project import file_lock, read_json, write_json

PLAIN = 16  # letters of a checksum without a secret; one with a secret has 24
IN_PROJECT = "live-secrets.json"


def plain(keys: pl.Series) -> pl.Series:
    found = [hashlib.sha256(k.encode()).hexdigest()[:PLAIN] for k in keys.cast(pl.String).to_list()]
    return pl.Series("k", found, dtype=pl.String)


def project_of(folder: Path) -> Path | None:
    """The project that a record of live use lies in, or None for one that was kept without a project."""
    home = folder.resolve().parents
    inside = len(home) > 2 and home[1].name == "live" and (home[2] / "project.toml").is_file()
    return home[2] if inside else None


def place(folder: Path) -> Path:
    """The file with the secrets for the record in this folder."""
    folder = folder.resolve()
    if project := project_of(folder):
        return project / IN_PROJECT
    if folder.name.isdigit() and (folder.parent / "model.json").is_file():
        folder = folder.parent  # the next version of a model, inside the record of the one before
    return folder.with_name(f"{folder.name}.secret.json")


def of(folder: Path) -> list[bytes]:
    """The secrets of a record: first the one for new rows, then those of records that were brought from elsewhere."""
    path = place(folder)
    if not path.is_file():
        path.parent.mkdir(parents=True, exist_ok=True)
        with file_lock(path.with_name(f".{path.name}.lock")):
            if not path.is_file():  # another program was faster
                _write(path, [chance.token_hex(32)])
    return [bytes.fromhex(s) for s in read_json(path)["secrets"]]


def learn(folder: Path, more: list[bytes]) -> None:
    """Remember the secrets of a record that was brought here, so that outcomes find its rows."""
    of(folder)
    path = place(folder)
    with file_lock(path.with_name(f".{path.name}.lock")):
        known = read_json(path)["secrets"]
        _write(path, [*known, *(s.hex() for s in more if s.hex() not in known)])


def _write(path: Path, secrets: list[str]) -> None:
    """Other users of the computer cannot read it. A group that shares the project still can. Windows goes by the
    rights of the folder."""
    write_json(path, {"secrets": secrets})
    path.chmod(path.stat().st_mode & 0o770)


def sealed(keys: pl.Series, secret: bytes) -> pl.Series:
    """Checksums with a secret. A key that has one already stays."""
    if not (keys.str.len_chars() == PLAIN).any():
        return keys.alias("k")
    return pl.Series(
        "k",
        [
            hashlib.blake2b(k.encode(), key=secret, digest_size=12).hexdigest() if len(k) == PLAIN else k
            for k in keys.to_list()
        ],
        dtype=pl.String,
    )


def under_each(folder: Path, lines: pl.DataFrame) -> pl.DataFrame:
    """Each line under every secret of the record, because nobody knows on which computer its row was answered. `row`
    tells which lines are the same one."""
    day = pl.concat_str(pl.lit("|"), "o").fill_null("") if "o" in lines.columns else pl.lit("")
    lines = lines.with_columns(row=pl.col("k") + day)
    return pl.concat([lines.with_columns(sealed(lines["k"], secret)) for secret in of(folder)])
