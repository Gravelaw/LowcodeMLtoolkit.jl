"""The screens take their colours, sizes and distances from the design tokens, and the tokens can be read by everybody."""

import importlib.util
import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
UI = ROOT / "src/lowcodeml/ui"
DOCS = ROOT / "docs/design-system"


def script():
    spec = importlib.util.spec_from_file_location("design_system", ROOT / "scripts/design_system.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


DESIGN = script()
TOKENS = {token["name"]: token for token in DESIGN.tokens()}
SHEETS = sorted(path.name for path in UI.glob("*.css") if path.name != "tokens.css")


def rules(name: str):
    """Every declaration of a style sheet, with its line."""
    text = re.sub(
        r"/\*.*?\*/", lambda note: re.sub(r"[^\n]", " ", note[0]), (UI / name).read_text("utf-8"), flags=re.S
    )
    text = re.sub(r"@font-face \{.*?\n\}", lambda face: re.sub(r"[^\n]", " ", face[0]), text, flags=re.S)
    for found in re.finditer(r"^\s*([\w-]+):\s*([^;{}]+);", text, flags=re.M):
        yield f"{name}:{text[: found.start(1)].count(chr(10)) + 1}", found[1], found[2]


def test_every_token_says_what_it_is_for():
    assert not [name for name, token in TOKENS.items() if not token["note"]]


def test_the_app_and_the_design_system_use_the_same_sheets():
    assert set(DESIGN.SHEETS) == set(SHEETS)


@pytest.mark.parametrize("sheet", SHEETS)
def test_a_style_sheet_has_no_values_of_its_own(sheet):
    """Failing? Take the nearest token of tokens.css, or add one with a note. See docs/design-system/README.md."""
    wrong = []
    for place, name, value in rules(sheet):
        bare = re.sub(r"var\([^()]*\)", "", value)
        if re.search(r"#[0-9a-fA-F]{3,8}\b|\b(rgba?|hsla?|oklch)\(", value) or re.search(
            r"\b(white|black|red|orange|grey|gray|gold|green|blue)\b", bare
        ):
            wrong.append(f"{place} {name}: {value} (a colour)")
        size = re.search(r"\d(px|rem)\b", bare)
        if name in ("font", "font-size") and size and "--chart-text" not in value:
            wrong.append(f"{place} {name}: {value} (a text size)")
        if name.endswith("radius") and any(float(n) > 2 for n in re.findall(r"([\d.]+)px", bare)):
            wrong.append(f"{place} {name}: {value} (a corner)")
        # 1 pixel is a hairline, and more than the largest step is the measure of one thing, not a distance.
        if re.fullmatch(r"gap|row-gap|column-gap|padding(-\w+)*", name) and any(
            1 < float(n) <= 32 for n in re.findall(r"([\d.]+)px", bare)
        ):
            wrong.append(f"{place} {name}: {value} (a distance)")
        weight = re.match(r"([1-9]00)\b", value) if name in ("font", "font-weight") else None
        if weight and weight[1] not in ("400", "500", "600", "700"):
            wrong.append(f"{place} {name}: {value} (a weight)")
    assert not wrong, "\n".join(wrong)


def test_every_name_that_is_used_exists():
    """A misspelt token would silently fall back to nothing."""
    texts = {path.name: path.read_text("utf-8") for path in [*UI.glob("*.css"), *UI.glob("*.js")]}
    known = set(TOKENS) | set(re.findall(r'(?:^|[\s{;"`(])--([\w-]+)["`]?\s*[:,]', "\n".join(texts.values())))
    missing = [
        f"{file}: --{name}"
        for file, text in texts.items()
        for name in re.findall(r"var\(--([\w-]+)[,)]", text)
        if name not in known
    ]
    assert not missing


def test_every_text_size_and_colour_is_used():
    """A token that nobody uses is a rule that nobody needs."""
    used = "\n".join(
        path.read_text("utf-8") for path in [*UI.glob("*.css"), *UI.glob("*.js")] if path.name != "tokens.css"
    )
    made = tuple(f"{part}-" for part in ("safe", "print"))  # chart-view.js puts these names together
    assert not [
        name for name in TOKENS if not name.startswith(made) and not re.search(rf"--{name}\b(?!-)", used)
    ]


def test_colours_in_a_script_are_those_of_the_light_theme():
    """A report and a saved picture stand alone and can't look up a token, so they repeat its value."""
    known = {token["light"].lower() for token in TOKENS.values()} | {"#fff", "#ffffff", "#000", "#000000"}
    strange = []
    for path in [*UI.glob("*.js"), UI.parent / "report_page.py"]:
        for colour in re.findall(r"[\"' :,(](#(?:[0-9a-fA-F]{6}|[0-9a-fA-F]{3}))\b", path.read_text("utf-8")):
            if colour.lower() not in known:
                strange.append(f"{path.name}: {colour}")
    assert not strange


def light(colour: str) -> float:
    parts = [int(colour[i : i + 2], 16) / 255 for i in (1, 3, 5)]
    red, green, blue = (p / 12.92 if p <= 0.04045 else ((p + 0.055) / 1.055) ** 2.4 for p in parts)
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue


def contrast(first: str, second: str) -> float:
    high, low = sorted((light(first), light(second)), reverse=True)
    return (high + 0.05) / (low + 0.05)


WORDS = {
    "ink": "page bg panel tint",
    "soft": "page bg panel tint",
    "accent": "page bg tint",
    "on-accent": "accent",
    "on-gold": "gold",
    "gold-ink": "gold-bg",
    "warn": "bg warn-bg",
    "bad": "bg bad-bg",
    "side-ink": "side side-on",
    "side-text": "side side-on",
    "side-soft": "side side-on",
    "sql-function": "bg",
    "sql-text": "bg",
    "sql-number": "bg",
}
EDGES = {"control": "bg panel", "side-accent": "side side-on", "side-line": "side"} | {
    name: "bg" for name in TOKENS if re.fullmatch(r"c\d|c-rest|(safe|print)-\w+", name)
}


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_words_and_edges_stand_out(theme):
    weak = []
    for pairs, least in ((WORDS, 4.5), (EDGES, 3)):
        for name, grounds in pairs.items():
            for ground in grounds.split():
                found = contrast(TOKENS[name][theme], TOKENS[ground][theme])
                if found < least:
                    weak.append(f"--{name} on --{ground}: {found:.2f}, needs {least}")
    assert not weak


def test_every_part_has_an_example_and_rules():
    styled = "\n".join((UI / name).read_text("utf-8") for name in SHEETS)
    icons = DESIGN.icons()
    parts = [path for path in (DOCS / "components").iterdir() if path.name != "Cover"]
    assert len(parts) > 25
    for part in parts:
        example, words = (part / "preview.html").read_text("utf-8"), (part / "README.md").read_text("utf-8")
        assert re.match(r'<!-- @dsCard group="[^"]+" height=\d+( width=\d+)? -->\n', example), part.name
        assert len(words) > 100, part.name
        classes = {name for found in re.findall(r'class="([^"]+)"', example) for name in found.split()}
        assert not [name for name in classes if f".{name}" not in styled], part.name
        assert not [name for name in re.findall(r"\[\[(\w+)\]\]", example) if name not in icons], part.name
        assert not [name for name in re.findall(r"`--([\w-]+[\w])`", words) if name not in TOKENS], part.name


def test_the_files_for_the_design_system(tmp_path):
    DESIGN.write(tmp_path)
    DESIGN.write(tmp_path)  # a second time over the first
    project = tmp_path / "project"
    data = json.loads((project / "tokens.json").read_text("utf-8"))
    names = [
        token["name"]
        for part in ("color", "spacing", "radius", "shadow", "textSize")
        for token in data[part]["tokens"]
    ]
    assert len(names) == len(set(names))
    assert set(TOKENS) - set(names) == {"heat", "chevron", "chevron-on-gold", "font", "mono"}
    assert not re.search(r"url\(|var\(|rgb\([^)]*/", json.dumps(data))
    ink = next(token for token in data["color"]["tokens"] if token["name"] == "ink")
    assert ink["value"] == {"light": TOKENS["ink"]["light"], "dark": TOKENS["ink"]["dark"]}
    assert ink["usage"] == TOKENS["ink"]["note"]
    for font in data["type"]["fonts"]:
        assert (project / font["file"]).stat().st_size > 1000
    assert "@font-face" not in (project / "components/bundle.css").read_text("utf-8")
    assert "[[" not in (project / "components/SideMenu/preview.html").read_text("utf-8")
