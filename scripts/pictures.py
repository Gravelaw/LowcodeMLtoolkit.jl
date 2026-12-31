"""Take the pictures of the README and the docs again, in light and dark: `uv run scripts/pictures.py`.

It walks through "Your first project" of the docs like a person does, and then through the pages for single tasks, so
it also shows whether those steps still work. The pictures show the practice project only, whose customers are made up. Run it before a release.
LOWCODEML_TEST_BROWSER names a Chromium if Playwright has none of its own.
"""

import os
import re
import subprocess
import sys
import tempfile
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from PIL import Image
from playwright.sync_api import Page, sync_playwright

PICTURES = Path(__file__).parent.parent / "docs" / "images"
SIZE = {"width": 1280, "height": 800}


def walk(page: Page, address: str, theme: str) -> None:
    place = address.split("#")[0] + "#/practice/"
    dialog = page.locator("dialog[open]")

    def take(name: str) -> None:
        page.wait_for_load_state("networkidle")
        page.wait_for_timeout(1500)  # charts are drawn after their numbers came
        for message in page.locator(".toast button[aria-label]").all():
            message.click()
        file = PICTURES / f"{name}-{theme}.png"
        page.screenshot(path=file)
        with Image.open(file) as picture:  # the app has few colours, and this makes the file a third as large
            picture.convert("RGB").quantize(256, dither=Image.Dither.NONE).save(file, optimize=True)
        print(name, theme, flush=True)

    page.goto(address)
    page.get_by_role("button", name="Try it with practice data").click()
    page.get_by_role("button", name=re.compile("^Choose what to predict")).first.click()
    dialog.get_by_role("button", name="Predict left").click()
    dialog.get_by_role("button", name="Next", exact=True).click()
    dialog.locator("button", has_text="No, the order does not matter").wait_for()
    take("learn")
    for answer in ("No, leave it out", "No, the order does not matter"):
        dialog.locator("button", has_text=answer).click()
        dialog.locator("button", has_text=answer).wait_for(state="detached")
        page.wait_for_load_state("networkidle")
    dialog.get_by_role("button", name="Next", exact=True).click()
    dialog.get_by_role("button", name="Set aside", exact=True).click()
    dialog.wait_for(state="detached")
    take("data")

    page.goto(place + "explore")
    page.get_by_text("Add to report").first.wait_for()  # the findings are there, not only their heading
    take("explore")

    page.goto(place + "model")
    page.get_by_role("button", name="Train", exact=True).click()
    page.get_by_role("link", name="0001").first.wait_for()
    page.locator("main select").first.wait_for()
    page.locator("button", has_text="Logistic regression").first.click()
    page.locator("button.option-card", has_text="LightGBM - Gradient-boosted trees").first.click()
    page.get_by_role("button", name="Train", exact=True).click()
    page.get_by_role("link", name="0002").first.wait_for()
    page.goto(place + "model?run=0001")
    take("model")

    page.get_by_role("button", name=re.compile("^Score test rows")).first.click()
    dialog.wait_for()
    take("ask")
    page.keyboard.press("Escape")
    dialog.wait_for(state="detached")

    tasks(page, place, take)


def tasks(page: Page, place: str, take: Callable[[str], None]) -> None:
    """The pictures of the pages for single tasks, in the project that the first walk left."""
    main, dialog = page.locator("main"), page.locator("dialog[open]")

    def choose(label: str, value: str) -> None:
        main.get_by_label(re.compile(f"^{label}")).first.select_option(value)
        page.wait_for_load_state("networkidle")  # the form is drawn again

    page.goto(place + "model?run=0001")
    main.locator("button", has_text="What drives the predictions").click()
    main.get_by_text("Every dot is a row.").first.wait_for()
    take("reasons")

    page.goto(place + "deploy")
    page.wait_for_load_state("networkidle")
    main.get_by_label("Rows", exact=True).select_option("by/hand")
    main.get_by_label("support_calls", exact=True).fill("5")
    page.keyboard.press("Tab")
    main.get_by_text(re.compile(r"was .+, now ")).first.wait_for()
    take("predict")

    page.goto(place + "explore?table=customers&q=chart")
    choose("Across", "contract")
    choose("Up", "support_calls")
    take("chart")

    page.goto(place + "explore?table=customers&q=groups")
    choose("Number", "support_calls")
    choose("Between groups in", "left")
    main.get_by_role("button", name="Test", exact=True).click()
    main.get_by_text("95% range").first.wait_for()
    take("test")

    page.goto(place + "data?table=customers&view=clean")
    main.locator("input[type=checkbox][aria-label*=city]").first.check()
    main.locator("button", has_text=re.compile("^Replace values")).click()
    main.locator("textarea").first.fill("Lisbon = Lisboa")
    main.get_by_role("button", name="Show what changes").click()
    main.get_by_role("button", name="Save this fix").first.wait_for()
    take("clean")

    page.goto(place + "data?table=customers&view=combine")
    main.get_by_text("Rows of customers without a match").first.wait_for()
    take("combine")

    page.goto(place + "data?table=orders&view=combine&how=groups")
    for label, column in (("Group by this column", "product"), ("Group by another column", "day")):
        main.get_by_label(label, exact=True).select_option(column)
        main.locator("p.lead").first.wait_for()
        page.wait_for_load_state("networkidle")
    take("summarize")

    page.goto(place + "project")
    main.get_by_role("heading", name="What an assistant may receive").evaluate("one => one.scrollIntoView()")
    page.mouse.wheel(0, -24)
    take("assistants")

    page.goto(place + "data")
    page.get_by_role("button", name="Add data").first.click()
    visits = "visit;patient;ward;seen;cost\n1;P1;North;03/04/2024;1.200,50\n2;P1;North;12/04/2024;310,00\n"
    visits += "3;P2;South;05/05/2024;89,90\n4;P3;South;07/05/2024;45,00\n"
    dialog.locator("input[type=file]").first.set_input_files(
        {"name": "visits.csv", "mimeType": "text/csv", "buffer": visits.encode()}
    )
    dialog.get_by_role("button", name="Day first").first.wait_for()
    take("add")


def main(theme: str) -> None:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as work:
        port = {"light": "8771", "dark": "8772"}[theme]
        words = [sys.executable, "-m", "lowcodeml.cli", "ui", work, "--no-browser", "--port", port]
        with subprocess.Popen(
            words, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, encoding="utf-8"
        ) as server:
            try:
                address = next(m[0] for line in server.stdout if (m := re.search(r"http://\S+", line)))
                with sync_playwright() as play:
                    browser = play.chromium.launch(executable_path=os.environ.get("LOWCODEML_TEST_BROWSER"))
                    page = browser.new_page(
                        viewport=SIZE, device_scale_factor=2, color_scheme=theme, reduced_motion="reduce"
                    )
                    page.set_default_timeout(20_000)
                    try:
                        walk(page, address, theme)
                    except Exception:
                        page.screenshot(path=Path(tempfile.gettempdir()) / f"stopped-{theme}.png")
                        raise
                    browser.close()
            finally:
                server.terminate()


if __name__ == "__main__":
    PICTURES.mkdir(parents=True, exist_ok=True)
    with ThreadPoolExecutor() as pool:
        list(pool.map(main, ["light", "dark"]))
