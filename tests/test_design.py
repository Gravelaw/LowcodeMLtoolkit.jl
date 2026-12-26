"""The screens take their colours, sizes and distances from the design tokens, and the tokens can be read by everybody."""

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
UI = ROOT / "src/lowcodeml/ui"


def tokens() -> list[dict]:
    """Every token in its order, with its note and its value in light and dark."""
    text = re.sub(r"^/\*.*?\*/", "", (UI / "tokens.css").read_text("utf-8"), flags=re.S)
    dark = text.index('[data-theme="dark"]')
    rest = text.index(":root", dark)
    # A value may hold ";" only inside url("…").
    entry = r'--([\w-]+):\s*((?:url\(".*?"\)|[^;])+);[ \t]*(?:/\*\s*(.*?)\s*\*/)?'
    second = {name: value for name, value, _ in re.findall(entry, text[dark:rest])}
    found = []
    for part, themed in ((text[:dark], True), (text[rest:], False)):
        for name, value, note in re.findall(entry, part):
            found.append(
                {
                    "name": name,
                    "light": value,
                    "dark": second.pop(name, value),
                    "note": note,
                    "themed": themed,
                }
            )
    if second:
        raise ValueError(f"Only the dark theme has {', '.join(second)}")
    return found


TOKENS = {token["name"]: token for token in tokens()}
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


@pytest.mark.parametrize("sheet", SHEETS)
def test_a_style_sheet_has_no_values_of_its_own(sheet):
    """Failing? Take the nearest token of tokens.css, or add one with a note. Its note says what it is for."""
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
