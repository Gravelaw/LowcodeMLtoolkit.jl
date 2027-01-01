"""Build the docs site into build/docs/site: `uv run scripts/docs.py`, or with --serve to read it in the browser.

The pages are the Markdown files in docs/. This adds what the code already says: the colours and font of the app,
the list of commands, the Python reference and the changelog. Read on GitHub, a page shows its light pictures;
the site has the dark one beside each.
"""

import argparse
import asyncio
import inspect
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import lowcodeml
from lowcodeml import doors
from lowcodeml.api import Workspace
from lowcodeml.cli import build_parser

ROOT = Path(__file__).parent.parent
DOCS = ROOT / "docs"
UI = ROOT / "src" / "lowcodeml" / "ui"
OUT = ROOT / "build" / "docs"
ZENSICAL = "zensical==0.1.8"

# What a command is for, in the order of the work. A command that is missing here stops the build.
COMMANDS = {
    "Projects": "ui create practice storage save-all space tables rename delete log runs saved again code",
    "Data": "add connect refresh pipeline accept-rows query combine group-by reshape types roles names measures steps origin formula rules save clean blanks "
    "fills change compare-tables near split-column profile check contract",
    "Explore": "overview about stands-out chart borders dashboard describe test clustermap groups unusual "
    "unusual-side-by-side make-list lists read-list name-groups pattern watched survival",
    "Train and compare": "outcomes split prepare prepared target train metric network models compare weak more-rows answer-rules slices "
    "errors note evaluate limit gpu",
    "Explain and report": "explain importance effect curves try try-step summary report repeat backtest corrections",
    "Use a model": "score stream model serve export drift live lineage",
    "AI assistants": "mcp assistants",
}

# The same for Python: the methods of a project.
METHODS = {
    "Data": "look add refresh update keep_updated pipeline accept_rows query save_query combine group_by try_summary suggest_names unmatched stack match_fixes reshape frame types roles independent count_over names rename "
    "measures steps preview_step origin check_formula rules check save_copy save_file save_tables storage",
    "Clean": "suggest_cleaning similar_spellings blanks suggest_fills usual_space change split_column near_records same_records compare_tables keep_differences "
    "related_rows",
    "Explore": "profile overview overview_since about relate stands_out explain_change summarize one_number "
    "averages histogram boxes density grouped_bars clustermap time_pattern look_again may_explore",
    "Charts and dashboards": "chart save_chart open_chart saved_charts delete_chart dashboard save_dashboard "
    "dashboards add_to_dashboard delete_dashboard add_borders borders remove_borders",
    "Tests": "compare_groups compare_shares compare_ab compare_steps compare_visits regression check_agreement "
    "survey_estimates time_trend plan_rows describe_groups test_log test_again test_questions set_question",
    "Groups and unusual rows": "find_groups find_kind name_groups find_unusual compare_unusual side_by_side "
    "make_list lists read_list",
    "Set aside and prepare": "outcomes split set_aside prep suggest_prep preview_prep prepared save_prepared "
    "look_at_target",
    "Train and tune": "train tune find_values network networks save_network check_network network_code metrics "
    "add_metric remove_metric allow_code",
    "Compare and check": "runs log note compare weak_spots more_rows check_answers answer_rules slices largest_errors out_of_fold limit final_evaluation",
    "Explain": "explain_row explain_rows shap_values importance partial_dependence curves try_row try_known_step",
    "Forecasts": "forecast backtest last_periods keep_forecast kept_forecast kept_forecasts correct_forecast "
    "write_forecast compare_forecast delete_forecast",
    "Time until something happens": "watched survival_curves survival_factors survival_table",
    "Use a model": "predict register models model_card compare_versions promote rollback package add_model withdraw put_back renew renewals export "
    "drift live_use keep_live_use collect_live_use add_outcomes outcomes_arrive lineage beside",
    "Report and keep": "report add_to_report summary save_result save_for_all saved use_fixes again assistants "
    "tables remove_table disk_space free_space rename_project delete",
}


def grouped(groups: dict[str, str], there: set[str], what: str) -> dict[str, list[str]]:
    named = {title: names.split() for title, names in groups.items()}
    listed = [name for names in named.values() for name in names]
    wrong = {n for n in listed if listed.count(n) > 1} | (set(listed) ^ there)
    if wrong:
        sys.exit(f"scripts/docs.py: each {what} belongs in one group. Look at: {', '.join(sorted(wrong))}")
    return named


def children(parser: argparse.ArgumentParser) -> dict[str, tuple[str, argparse.ArgumentParser]]:
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            said = {choice.dest: choice.help or "" for choice in action._choices_actions}
            return {name: (said.get(name, ""), one) for name, one in action.choices.items()}
    return {}


def cell(text: str) -> str:
    return " ".join(text.split()).replace("|", "\\|").replace("<", "&lt;")


def options(parser: argparse.ArgumentParser) -> list[str]:
    """A table of what a command takes, without what every command takes."""
    rows = []
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction) or action.help == argparse.SUPPRESS:
            continue
        if action.dest in ("help", "project", "json"):
            continue
        value = ""
        if action.nargs != 0:
            value = str(action.metavar or (action.dest.upper() if action.option_strings else action.dest))
        name = f"{', '.join(action.option_strings)} {value}".strip() if action.option_strings else value
        said = (action.help or "") % {**vars(action), "prog": parser.prog} if action.help else ""
        if action.choices and len(action.choices) < 30:
            said = f"{said}{'. ' if said else ''}One of: {', '.join(map(str, action.choices))}"
        rows.append(f"| `{name.replace('|', chr(92) + '|')}` | {cell(said)} |")
    return ["", "| Name | What it does |", "| --- | --- |", *rows, ""] if rows else [""]


def commands() -> str:
    top = build_parser()
    every = children(top)
    groups = grouped(COMMANDS, set(every), "command")
    codes = re.search(r"Exit codes: (.+)", top.description or "", re.S)
    lines = [
        "# Commands",
        "",
        "Every command works on the project in the current folder. `-p folder` names another one, `--json` prints the "
        "full result for a script, and `--help` shows the same as this page.",
        "",
        "Results go to standard output, messages to standard error."
        + (f" The exit code says how it went: {' '.join(codes[1].split())}" if codes else ""),
        "",
    ]
    for title, names in groups.items():
        lines += [f"## {title}", ""]
        for name in names:
            said, parser = every[name]
            lines += [f"### {name}", "", cell(said) + ("" if said.endswith((".", "?")) else ".")]
            under = children(parser)
            lines += options(parser)
            for part, (words, one) in under.items():
                lines += [
                    f"#### {name} {part}",
                    "",
                    cell(words) + ("" if words.endswith((".", "?")) else "."),
                ]
                lines += options(one)
    return "\n".join(lines)


def python() -> str:
    project = lowcodeml.Project
    methods = {n: m for n, m in inspect.getmembers(project, callable) if not n.startswith("_")}
    groups = grouped(METHODS, set(methods), "method")
    lines = [
        "# Python",
        "",
        "```python",
        "import ithax_ml as ix",
        "",
        'p = ix.create("titanic", task="classification")',
        'p.add("titanic.csv", "passengers")',
        "```",
        "",
        "`import lowcodeml` is the same program under its earlier name. Everything below is a method of a project, "
        "`p`. Results are dictionaries and tables that you can print, save or pass on.",
        "",
        "## Open a project",
        "",
    ]

    def entry(name: str, function: object, lead: str) -> None:
        shape = inspect.signature(function)  # type: ignore[arg-type]
        plain = [
            p.replace(annotation=p.empty)
            for n, p in shape.parameters.items()
            if not (n == "self" and lead == "p.")
        ]
        text = inspect.getdoc(function) or ""
        call = f"{lead}{name}{shape.replace(parameters=plain, return_annotation=shape.empty)}"
        lines.extend([f"### {name}", "", "```python", call, "```", "", re.sub(r"<(?=\w)", "&lt;", text), ""])

    for name in ("create", "open", "practice"):
        entry(name, getattr(lowcodeml, name), "ix.")
    for title, names in groups.items():
        lines += [f"## {title}", ""]
        for name in names:
            entry(name, methods[name], "p.")
    return "\n".join(lines)


def assistant_tools() -> str:
    from lowcodeml.mcp_server import Server

    with tempfile.TemporaryDirectory() as empty:
        mcp = Server(Workspace(Path(empty))).mcp
        tools = {
            t.name: {
                "changes": not t.annotations.read_only_hint,
                "asks": "answer" in inspect.signature(mcp._tool_manager.get_tool(t.name).fn).parameters,
            }
            for t in asyncio.run(mcp.list_tools())
        }
    return (
        "# Tools for assistants\n\nWhat a connected [AI assistant](../assistants.md) can do. A star marks tools that "
        f'change something, and "asks" those that need your yes.\n\n{doors.table(tools)}\n'
    )


def with_dark(text: str) -> str:
    """Put the dark picture beside each light one; the site shows the one that fits."""
    return re.sub(
        r"!\[([^\]]*)\]\(([^)]+)-light\.png\)",
        r"![\1](\2-light.png#only-light)![\1](\2-dark.png#only-dark)",
        text,
    )


def assemble() -> None:
    if OUT.exists():
        shutil.rmtree(OUT)
    pages = OUT / "pages"
    shutil.copytree(DOCS, pages, ignore=shutil.ignore_patterns("site", "guide.md"))
    for page in pages.rglob("*.md"):
        page.write_text(with_dark(page.read_text(encoding="utf-8")), encoding="utf-8")
    (pages / "reference").mkdir()
    (pages / "reference" / "commands.md").write_text(commands(), encoding="utf-8")
    (pages / "reference" / "python.md").write_text(python(), encoding="utf-8")
    (pages / "reference" / "assistant-tools.md").write_text(assistant_tools(), encoding="utf-8")
    shutil.copy(ROOT / "CHANGELOG.md", pages / "changelog.md")

    assets = pages / "assets"
    shutil.copytree(UI / "fonts", assets / "fonts")
    icon = (UI / "icon.svg").read_text(encoding="utf-8")
    (assets / "icon.svg").write_text(icon, encoding="utf-8")
    (assets / "logo.svg").write_text(
        re.sub(r"<rect[^>]*/>", "", icon), encoding="utf-8"
    )  # it stands on the menu colour
    tokens = (UI / "tokens.css").read_text(encoding="utf-8")
    for app, site in {"light": "default", "dark": "slate"}.items():
        tokens = tokens.replace(f'[data-theme="{app}"]', f'[data-md-color-scheme="{site}"]')
    # Paper is white, also when the site is read in dark colours.
    dark = r'\[data-md-color-scheme="slate"\] \{.*?\n\}'
    tokens = re.sub(dark, r"@media not print {\n\g<0>\n}", tokens, flags=re.S)
    (assets / "tokens.css").write_text(tokens, encoding="utf-8")
    for name in ("site.css", "menu.js"):
        shutil.copy(DOCS / "site" / name, assets / name)
    shutil.copytree(DOCS / "site" / "overrides", OUT / "overrides")
    shutil.copy(DOCS / "site" / "zensical.toml", OUT / "zensical.toml")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--serve", action="store_true", help="show the site in the browser instead")
    serve = parser.parse_args().serve
    assemble()
    words = ["serve", "--open"] if serve else ["build", "--clean", "--strict"]
    sys.exit(subprocess.run(["uvx", ZENSICAL, *words], cwd=OUT).returncode)


if __name__ == "__main__":
    main()
