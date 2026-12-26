"""Write the files of the design system in Claude from the style sheets of the app.

The app is the source: `src/lowcodeml/ui/tokens.css` holds every value, the other style sheets are the
parts, and `docs/design-system/` the rules and examples. Run after a change of any of them:

    python scripts/design_system.py build/design-system

Then publish that folder to the design system (the link is in docs/design.md).
"""

import json
import re
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
UI = ROOT / "src/lowcodeml/ui"
DOCS = ROOT / "docs/design-system"
SHEETS = ("style.css", "charts.css", "diagram.css", "query.css", "network.css")

# Name, token of the size, line height, weight, what it is for.
STYLES = (
    ("page-title", "text-title", 1.25, 700, "The title of a page."),
    ("answer", "text-large", 1.25, 600, "The answer in words, the title of a dialog or an empty page."),
    ("panel-heading", "text-heading", 1.25, 600, "The heading of a panel."),
    ("subheading", "text-subheading", 1.25, 600, "A heading inside a panel."),
    ("reading", "text-body", 1.45, 400, "Text, hints of a page and fields."),
    ("button-word", "text-body", 1.45, 500, "The word on a button or tab."),
    ("table-cell", "text-table", 1.45, 400, "Cells of a table."),
    ("hint-words", "text-small", 1.45, 400, "Hints, table heads and units."),
    ("chart-word", "text-tiny", 1.45, 400, "Words in a chart or on the canvas."),
)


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


def plain(value: str) -> str:
    """The page reads no colour with a "/" in it, so a see-through one becomes #rrggbbaa."""

    def short(match: re.Match) -> str:
        red, green, blue, percent = (int(number) for number in match.groups())
        return f"#{red:02x}{green:02x}{blue:02x}{round(percent * 2.55):02x}"

    return re.sub(r"rgb\((\d+) (\d+) (\d+) / (\d+)%\)", short, value)


def tokens_json(every: list[dict]) -> dict:
    def family(prefix: str) -> dict:
        return {
            "tokens": [
                {"name": t["name"], "value": t["light"], "usage": t["note"]}
                for t in every
                if t["name"].startswith(prefix)
            ]
        }

    def both(token: dict) -> dict:
        value = {"light": plain(token["light"])}
        if token["dark"] != token["light"]:
            value["dark"] = plain(token["dark"])
        return {"name": token["name"], "value": value, "usage": token["note"]}

    size = {t["name"]: t["light"] for t in every}
    ranges = re.findall(
        r'url\("(fonts/[^"]+)"\).*?unicode-range: ([^;]+);', (UI / "style.css").read_text("utf-8"), flags=re.S
    )
    return {
        "name": "Ithax-ML",
        "version": 1,
        "color": {
            "themes": [{"id": "light", "name": "Light"}, {"id": "dark", "name": "Dark"}],
            "tokens": [both(t) for t in every if t["themed"] and plain(t["light"]).startswith("#")],
        },
        "type": {
            "fonts": [
                {"family": "Hanken Grotesk", "file": file, "weight": "100 900", "unicodeRange": part}
                for file, part in ranges
            ],
            "families": {"sans": size["font"], "mono": size["mono"]},
            "groups": [
                {
                    "name": "Text",
                    "family": "sans",
                    "styles": [
                        {
                            "name": name,
                            "fontSize": size[token],
                            "lineHeight": high,
                            "fontWeight": weight,
                            "usage": f"{note} Size: {token}.",
                        }
                        for name, token, high, weight, note in STYLES
                    ],
                },
                {
                    "name": "Code",
                    "family": "mono",
                    "styles": [
                        {
                            "name": "code",
                            "fontSize": size["text-small"],
                            "lineHeight": 1.45,
                            "fontWeight": 400,
                            "usage": "Code, queries and commands. Size: text-small.",
                        }
                    ],
                },
            ],
        },
        "spacing": family("space-"),
        "radius": family("radius-"),
        "shadow": {"tokens": [both(t) for t in every if t["name"].startswith("shadow-")]},
        "textSize": family("text-"),
    }


def tokens_css(data: dict) -> str:
    """The same tokens as a style sheet, laid out as the page of the design system writes it."""
    themed = data["color"]["tokens"] + data["shadow"]["tokens"]
    single = [t for part in ("spacing", "radius", "textSize") for t in data[part]["tokens"]]
    lines = ["/* Ithax-ML — generated from tokens.json */", ':root, [data-theme="light"] {']
    lines += [f"  --{t['name']}: {t['value']['light']};" for t in themed]
    lines += ["}", '[data-theme="dark"] {']
    lines += [f"  --{t['name']}: {t['value']['dark']};" for t in themed if "dark" in t["value"]]
    lines += ["}", ":root {"]
    lines += [f"  --{t['name']}: {t['value']};" for t in single]
    lines += [f"  --font-{key}: {value};" for key, value in data["type"]["families"].items()]
    lines += ["}"]
    for group in data["type"]["groups"]:
        for style in group["styles"]:
            lines.append(
                f".{style['name']} {{ font-family: var(--font-{group['family']}); font-size: {style['fontSize']}; "
                f"line-height: {style['lineHeight']}; font-weight: {style['fontWeight']}; }}"
            )
    for font in data["type"]["fonts"]:
        lines.append(
            f'@font-face {{ font-family: "{font["family"]}"; src: url("{font["file"]}") format("woff2"); '
            f"font-weight: {font['weight']}; font-display: swap; unicode-range: {font['unicodeRange']}; }}"
        )
    return "\n".join(lines) + "\n"


def bundle_css(every: list[dict], known: set[str]) -> str:
    """The style sheets of the app, for the examples. What tokens.json can't hold is declared here."""

    def left(theme: str) -> str:
        missing = [
            t for t in every if t["name"] not in known and (theme == "light" or t["dark"] != t["light"])
        ]
        return "".join(f"  --{t['name']}: {t[theme]};\n" for t in missing) + f"  color-scheme: {theme};\n"

    sheets = "\n".join((UI / name).read_text("utf-8") for name in SHEETS)
    sheets = re.sub(r"@font-face \{.*?\n\}\n", "", sheets, flags=re.S)
    return (
        "/* The style sheets of the app, generated by scripts/design_system.py. */\n"
        f':root, [data-theme="light"] {{\n{left("light")}}}\n[data-theme="dark"] {{\n{left("dark")}}}\n{sheets}\n'
        "/* An example stands on its own, not beside the menu. */\n"
        "body { display: block; min-height: 0; padding: var(--space-20); background: var(--bg); }\n"
    )


def icons() -> dict[str, str]:
    source = (UI / "icons.js").read_text("utf-8")
    return dict(re.findall(r'^  (\w+): "([^"]+)",$', source, flags=re.M))


def drawing(path: str, look: str) -> str:
    return f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" {look}><path d="{path}"/></svg>'


def write(folder: Path) -> None:
    project = folder / "project"
    if project.exists():
        shutil.rmtree(project)
    (project / "components").mkdir(parents=True)
    every, paths = tokens(), icons()
    data = tokens_json(every)
    known = {t["name"] for part in data.values() if isinstance(part, dict) for t in part.get("tokens", ())}

    def put(name: str, text: str) -> None:
        target = project / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, "utf-8", newline="\n")

    put("tokens.json", json.dumps(data, indent=1, ensure_ascii=False) + "\n")
    put("tokens.css", tokens_css(data))
    put("components/bundle.css", bundle_css(every, known))
    put("README.md", (DOCS / "README.md").read_text("utf-8"))
    put("principles.md", (ROOT / "docs/design.md").read_text("utf-8"))
    for font in data["type"]["fonts"]:
        (project / "fonts").mkdir(exist_ok=True)
        shutil.copy(UI / font["file"], project / font["file"])
    ink = next(t["light"] for t in every if t["name"] == "ink")
    look = f'fill="none" stroke="{ink}" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"'
    for name, path in paths.items():
        put(f"assets/Icons/{name}.svg", drawing(path, look))
    put(
        "assets/Icons/README.md",
        "The line icons of the app, in `ink`. In the app they take the colour of the words beside them: `icon(name)` in `icons.js`.\n",
    )
    put("assets/Logos/ithax-ml-mark.svg", (UI / "icon.svg").read_text("utf-8"))
    put(
        "assets/Logos/README.md",
        "The mark: three bars in `gold` on `side`. The name beside it is set in Hanken Grotesk, weight 700.\n",
    )
    for part in sorted((DOCS / "components").iterdir()):
        for file in sorted(part.iterdir()):
            text = file.read_text("utf-8")
            if file.suffix == ".html":
                text = re.sub(
                    r"\[\[(\w+)\]\]",
                    lambda m: drawing(paths[m[1]], 'class="icon" width="18" height="18" aria-hidden="true"'),
                    text,
                )
            put(f"components/{part.name}/{file.name}", text)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("Give the folder to write to: python scripts/design_system.py build/design-system")
    write(Path(sys.argv[1]))
    print(f"Written to {sys.argv[1]}")
