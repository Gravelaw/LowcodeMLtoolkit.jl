"""What people install: the names, the licences, the changelog and the commands in the texts of the app."""

import ast
import importlib.util
import re
import sys
import tomllib
from importlib import metadata
from pathlib import Path

import pytest

import ithax_ml
import lowcodeml
from lowcodeml import assistants, extras, portable, portable_network, testlog, training
from lowcodeml.cli import main

ROOT = Path(__file__).parent.parent
PROJECT = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]


def test_both_names_are_the_same_program():
    assert ithax_ml.Project is lowcodeml.Project and ithax_ml.open is lowcodeml.open
    assert set(lowcodeml.__all__) <= set(ithax_ml.__all__)
    assert ithax_ml.__version__ == lowcodeml.__version__ == metadata.version("ithax-ml") == PROJECT["version"]


def test_no_function_silently_replaces_another():
    """A second function of the same name in a long file takes the place of the first, and nothing complains."""
    for file in Path(lowcodeml.__file__).parent.glob("**/*.py"):
        body = ast.parse(file.read_text(encoding="utf-8")).body
        names = [n.name for n in body if isinstance(n, (ast.FunctionDef, ast.ClassDef))]
        assert len(names) == len(set(names)), file.name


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
    said = [assistants.missing(), portable_network._how_to_install()]
    said += [f.read_text(encoding="utf-8") for f in (ROOT / "README.md", *(ROOT / "docs").rglob("*.md"))]
    for text in said:
        assert "./LowcodeMLtoolkit.jl" not in text
        for named in re.findall(r"ithax-ml\[([\w,]+)\]", text):
            assert set(named.split(",")) <= set(PROJECT["optional-dependencies"])


@pytest.fixture
def home(tmp_path, monkeypatch):
    """An environment that the app seems to run in."""
    place = tmp_path / "env"
    place.mkdir()
    monkeypatch.setattr(sys, "prefix", str(place))
    monkeypatch.setattr(sys, "executable", "/env/bin/python")
    return place


@pytest.mark.parametrize(
    "receipt, extra, said",
    [
        ('{ name = "ithax-ml" }', "mcp", 'uv tool install "ithax-ml[mcp]"'),
        ('{ name = "ithax-ml", extras = ["gpu"] }', "mcp", 'uv tool install "ithax-ml[mcp]"'),
        ('{ name = "ithax-ml", extras = ["mcp"] }', None, 'uv tool install --reinstall "ithax-ml[mcp]"'),
        (
            '{ name = "ithax-ml", extras = ["mcp"] }, { name = "xlrd", specifier = ">=2" }',
            "networks",
            'uv tool install --torch-backend auto --with "xlrd>=2" "ithax-ml[mcp,networks]"',
        ),
        (
            '{ name = "ithax-ml", extras = ["networks"], specifier = "==0.2.0b1" }',
            "mcp",
            'uv tool install --torch-backend auto "ithax-ml[mcp,networks]==0.2.0b1"',
        ),
        ('{ name = "ithax-ml", path = "/a/i.whl" }', "mcp", 'uv tool install "/a/i.whl[mcp]"'),
        (
            '{ name = "ithax-ml", git = "https://h.org/a.git?rev=main" }',
            "mcp",
            'uv tool install "ithax-ml[mcp] @ git+https://h.org/a.git@main"',
        ),
    ],
)
def test_a_tool_of_uv_keeps_what_it_has(home, receipt, extra, said):
    (home / "uv-receipt.toml").write_text(f"[tool]\nrequirements = [{receipt}]\n", encoding="utf-8")
    assert extras.command(extra) == said


def test_other_installations_get_their_own_command(home, monkeypatch):
    find = importlib.util.find_spec
    monkeypatch.setattr(importlib.util, "find_spec", lambda name, *a: name == "pip" or find(name, *a))
    assert extras.command("mcp") == '/env/bin/python -m pip install "ithax-ml[mcp]"'
    monkeypatch.setattr(
        importlib.util, "find_spec", lambda name, *a: None if name == "pip" else find(name, *a)
    )
    assert extras.command("mcp") == 'uv pip install --python "/env/bin/python" "ithax-ml[mcp]"'
    assert "--torch-backend auto" in extras.command("networks")
    (home.parent / "uv.lock").touch()
    assert extras.command("networks") == 'uv add "ithax-ml[networks]"'
    (home.parent / "pyproject.toml").write_text('[project]\nname = "ithax-ml"\n', encoding="utf-8")
    assert extras.command("networks") == "uv sync --inexact --extra networks"


def test_a_pytorch_without_graphics_cards_is_fetched_anew(home):
    (home / "uv-receipt.toml").write_text(
        '[tool]\nrequirements = [{ name = "ithax-ml", extras = ["networks"] }]\n', encoding="utf-8"
    )
    said = portable_network._how_to_install(again=True)
    assert "uv tool install --reinstall-package torch --torch-backend auto" in said


def test_xgboost_comes_with_the_app_and_its_old_extra_still_works():
    assert any(d.startswith("xgboost") for d in PROJECT["dependencies"])
    assert PROJECT["optional-dependencies"]["gpu"] == []


def test_the_dockerfile_installs_this_version(capsys):
    assert main(["model", "dockerfile"]) == 0
    assert f'"ithax-ml=={PROJECT["version"]}"' in capsys.readouterr().out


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


def test_xgboost_without_openmp_says_so_too(monkeypatch):
    class XGBoostError(ValueError):
        pass

    class Missing:
        def find_spec(self, name, path=None, target=None):
            if name == "xgboost":
                raise XGBoostError("XGBoost Library (libxgboost.dylib) could not be loaded.")

    monkeypatch.delitem(sys.modules, "xgboost", raising=False)
    monkeypatch.setattr(sys, "meta_path", [Missing(), *sys.meta_path])
    monkeypatch.setattr(sys, "platform", "darwin")
    with pytest.raises(portable.PipelineError, match=r"XGBoost needs OpenMP.*brew install libomp"):
        portable.xgboost()
