"""Take the pictures of the README and the docs again, in light and dark: `uv run scripts/pictures.py`.

It walks through "Your first project" of the docs like a person does, so it also shows whether those steps still
work. The pictures show the practice project only, whose customers are made up. Run it before a release.
LOWCODEML_TEST_BROWSER names a Chromium if Playwright has none of its own.
"""

import os
import re
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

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
        page.screenshot(path=PICTURES / f"{name}-{theme}.png")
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
