"""What people install: the names, the licences, the changelog and the commands in the texts of the app."""

import importlib.util
import re
import sys
import tomllib
from importlib import metadata
from pathlib import Path

import pytest

import ithax_ml
import lowcodeml
from lowcodeml import assistants, portable, portable_network, testlog, training
from lowcodeml.cli import main

ROOT = Path(__file__).parent.parent
PROJECT = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]


def test_both_names_are_the_same_program():
    assert ithax_ml.Project is lowcodeml.Project and ithax_ml.open is lowcodeml.open
    assert set(lowcodeml.__all__) <= set(ithax_ml.__all__)
    assert ithax_ml.__version__ == lowcodeml.__version__ == metadata.version("ithax-ml") == PROJECT["version"]


def test_records_keep_the_name_that_older_ones_have():
    assert training.environment()["packages"]["lowcodeml"] == lowcodeml.__version__
    assert testlog._versions()["lowcodeml"] == lowcodeml.__version__


def test_the_licences_of_what_is_included_come_along():
    files = {Path(f).name for f in PROJECT["license-files"]}
    assert files == {"LICENSE", "chronos-licence.txt", "OFL.txt"}
    assert all((ROOT / f).is_file() for f in PROJECT["license-files"])


def test_the_changelog_has_this_version():
    spec = importlib.util.spec_from_file_location("release_notes", ROOT / "scripts" / "release_notes.py")
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)
    text = "# Changelog\n\n## 1.0b2 (soon)\n\nNew.\n\n## 1.0b1\n\nFirst.\n"
    assert script.notes(text, "1.0b2") == "New." and script.notes(text, "1.0b1") == "First."
    with pytest.raises(SystemExit, match="nothing about version"):
        script.notes(text, "1.0b")
    assert script.notes((ROOT / "CHANGELOG.md").read_text(encoding="utf-8"), PROJECT["version"])


def test_the_install_texts_name_extras_that_exist():
    said = [assistants.MISSING, portable_network._how_to_install()]
    said += [f.read_text(encoding="utf-8") for f in (ROOT / "README.md", *(ROOT / "docs").rglob("*.md"))]
    for text in said:
        assert "./LowcodeMLtoolkit.jl" not in text
        for extras in re.findall(r"ithax-ml\[([\w,]+)\]", text):
            assert set(extras.split(",")) <= set(PROJECT["optional-dependencies"])


def test_the_dockerfile_installs_the_app(capsys):
    assert main(["model", "dockerfile"]) == 0
    assert 'pip install --no-cache-dir "ithax-ml @ https://github.com/' in capsys.readouterr().out


@pytest.mark.parametrize(
    "system, fix", [("darwin", "brew install libomp"), ("win32", "Visual C++"), ("linux", "libgomp1")]
)
def test_a_computer_without_openmp_is_told_what_to_install(monkeypatch, system, fix):
    class Missing:
        def find_spec(self, name, path=None, target=None):
            if name == "lightgbm":
                raise OSError("Library not loaded: libomp.dylib")

    monkeypatch.delitem(sys.modules, "lightgbm", raising=False)
    monkeypatch.setattr(sys, "meta_path", [Missing(), *sys.meta_path])
    monkeypatch.setattr(sys, "platform", system)
    with pytest.raises(portable.PipelineError, match=re.escape(fix)):
        portable.lightgbm()
