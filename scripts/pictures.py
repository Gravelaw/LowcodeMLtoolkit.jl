"""Take the pictures of the README and the docs again, in light and dark: `uv run scripts/pictures.py`.

They show the practice project only, whose customers are made up. Run it before a release.
LOWCODEML_TEST_BROWSER names a Chromium if Playwright has none of its own.
"""

import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

from playwright.sync_api import sync_playwright

import lowcodeml

PICTURES = Path(__file__).parent.parent / "docs" / "images"
PAGES = {"data": "data", "explore": "explore", "model": "model"}


def prepare(folder: Path) -> None:
    project = lowcodeml.practice(folder / "practice")
    project.roles("customers", left="target", customer_id="id", closing_fee="ignore")
    project.split("customers")
    for model in ("logistic", "lightgbm"):
        project.train(model)


def take(address: str) -> None:
    PICTURES.mkdir(parents=True, exist_ok=True)
    page_address = address.split("#")[0]
    with sync_playwright() as play:
        browser = play.chromium.launch(executable_path=os.environ.get("LOWCODEML_TEST_BROWSER"))
        for theme in ("light", "dark"):
            page = browser.new_page(
                viewport={"width": 1280, "height": 800},
                device_scale_factor=2,
                color_scheme=theme,
                reduced_motion="reduce",
            )
            page.goto(address)
            page.wait_for_load_state("networkidle")
            for name, place in PAGES.items():
                page.goto(f"{page_address}#/practice/{place}")
                page.wait_for_load_state("networkidle")
                page.wait_for_timeout(1500)  # charts are drawn after their numbers came
                page.screenshot(path=PICTURES / f"{name}-{theme}.png")
                print(name, theme)
            page.close()
        browser.close()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as work:
        prepare(Path(work))
        words = [sys.executable, "-m", "lowcodeml.cli", "ui", work, "--no-browser"]
        with subprocess.Popen(
            words, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, encoding="utf-8"
        ) as server:
            try:
                found = next(m for line in server.stdout if (m := re.search(r"http://\S+", line)))
                take(found[0])
            finally:
                server.terminate()
