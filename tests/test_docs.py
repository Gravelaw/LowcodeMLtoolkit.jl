"""The docs name commands, options, methods, links and pictures that exist."""

import ast
import contextlib
import importlib.util
import inspect
import io
import re
import shlex
import tomllib
from pathlib import Path

import pytest

import lowcodeml
from lowcodeml.cli import build_parser

ROOT = Path(__file__).parent.parent
DOCS = ROOT / "docs"
PAGES = [ROOT / "README.md", *sorted(p for p in DOCS.rglob("*.md"))]
MADE = {
    "changelog.md",
    "reference/assistant-tools.md",
    "reference/commands.md",
    "reference/python.md",
}  # scripts/docs.py writes them


def _name(page: Path) -> str:
    return page.relative_to(ROOT).as_posix()


def _blocks(page: Path, language: str) -> list[str]:
    return re.findall(rf"^```{language}\n(.*?)^```", page.read_text(encoding="utf-8"), re.S | re.M)


def _anchors(page: Path) -> set[str]:
    text = re.sub(r"^```.*?^```", "", page.read_text(encoding="utf-8"), flags=re.S | re.M)
    heads = re.findall(r"^#+ (.+)$", text, re.M)
    return {re.sub(r"[\s-]+", "-", re.sub(r"[^\w\s-]", "", h).strip().lower()) for h in heads}


@pytest.mark.parametrize("page", PAGES, ids=_name)
def test_links_and_pictures_lead_somewhere(page):
    text = re.sub(r"^```.*?^```", "", page.read_text(encoding="utf-8"), flags=re.S | re.M)
    for link in re.findall(r"\]\(([^)\s]+)\)", text):
        if re.match(r"https?:", link):
            continue
        path, _, anchor = link.partition("#")
        target = (page.parent / path).resolve() if path else page
        if path and target.is_relative_to(DOCS) and target.relative_to(DOCS).as_posix() in MADE:
            continue
        assert target.is_file(), link
        if anchor:
            assert anchor in _anchors(target), link
        if target.name.endswith("-light.png"):
            assert target.with_name(target.name.replace("-light", "-dark")).is_file(), link


@pytest.mark.parametrize("page", PAGES, ids=_name)
def test_commands_can_be_typed_as_they_stand(page):
    text = page.read_text(encoding="utf-8")
    lines = [line for block in _blocks(page, "") for line in block.splitlines()]
    lines += re.findall(r"`(ithax-ml [^`]+)`", text)
    for line in lines:
        if not line.startswith("ithax-ml "):
            continue
        words = shlex.split(line, comments=True)[1:]
        words = words[: next((i for i, w in enumerate(words) if w in ("<", ">", "|")), len(words))]
        if len(words) == 1 or "--help" in words:  # the name of a command in a sentence
            continue
        said = io.StringIO()
        try:
            with contextlib.redirect_stderr(said):
                build_parser().parse_args(words)
        except SystemExit:
            pytest.fail(f"{line}\n{said.getvalue()}")


@pytest.mark.parametrize("page", PAGES, ids=_name)
def test_python_names_methods_and_arguments_that_exist(page):
    code = _blocks(page, "python")
    code += re.findall(r"`((?:p|ix)\.\w+\([^`]*\))`", page.read_text(encoding="utf-8"))
    for block in code:
        for call in ast.walk(ast.parse(block)):
            if not (isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)):
                continue
            owner = getattr(call.func.value, "id", None)
            if owner not in ("p", "ix"):
                continue
            function = getattr(lowcodeml.Project if owner == "p" else lowcodeml, call.func.attr)
            takes = inspect.signature(function).parameters
            if not any(t.kind is t.VAR_KEYWORD for t in takes.values()):
                assert {k.arg for k in call.keywords} <= set(takes), ast.unparse(call)


def test_the_front_page_leads_to_the_site():
    site = tomllib.loads((DOCS / "site" / "zensical.toml").read_text(encoding="utf-8"))["project"]["site_url"]
    links = re.findall(r"https://\w+\.github\.io/[^\s)]*", PAGES[0].read_text(encoding="utf-8"))
    assert links[0] == site
    for link in links[1:]:
        assert link.startswith(site) and (DOCS / f"{link.removeprefix(site).rstrip('/')}.md").is_file(), link


def test_every_command_and_method_has_its_place_in_the_reference():
    spec = importlib.util.spec_from_file_location("docs_script", ROOT / "scripts" / "docs.py")
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)
    assert "### train" in script.commands()
    assert "### final_evaluation" in script.python()
    assert "`list_projects`" in script.assistant_tools()
