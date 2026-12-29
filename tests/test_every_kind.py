"""Every kind of chart, drawn from a saved chart of a large table in a real browser: keys, table, sentence, picture,
report, names for screen readers, both themes and a phone.

LOWCODEML_AXE can name a copy of axe.min.js. Then its rules for accessibility are checked as well.
"""

import os
import re
from pathlib import Path

import numpy as np
import polars as pl
import pytest
from playwright.sync_api import expect
from test_borders import borders_file
from test_ui import page, workbench  # noqa: F401

import lowcodeml as lc
from lowcodeml.chartkinds import KINDS
from lowcodeml.chartmaker import save_chart

ROWS, MARKS = 25_000, 3_000
NUMBER, NUMBERS = {"across": "amount"}, {"across": "amount", "up": "size"}
LABELS, SPREAD = {"across": "region", "colour": "brand"}, {"across": "shop", "up": "amount"}
SETTINGS = {
    "bars": SPREAD | {"summary": "mean"},
    "line": {"across": "at:month", "up": "amount", "colour": "region", "summary": "mean"},
    **dict.fromkeys(["beside", "stacked", "share", "heatmap"], LABELS),
    **dict.fromkeys(["histogram", "curve", "cumulative"], NUMBER | {"colour": "region"}),
    **dict.fromkeys(["box", "steps", "violin", "ridges", "strip", "swarm", "averages"], SPREAD),
    **dict.fromkeys(["trend", "smooth", "distance", "density", "hexagons", "contours"], NUMBERS),
    "scatter": NUMBERS | {"colour": "brand"},
    "together": {"columns": ["amount", "size", "phase", "region"], "options": {"method": "strength"}},
    "groups": {"across": "region", "columns": ["amount", "size", "phase"]},
    "area": {"across": "at:month", "colour": "region"},
    "slope": {"across": "at:month", "colour": "shop"},
    "gaps": SPREAD | {"also": "size"},
    "lollipop": {"across": "shop"},
    "lean": {"across": "shop", "colour": "phase"},
    "bubbles": NUMBERS | {"also": "phase", "colour": "region"},
    "calendar": {"across": "at"},
    "treemap": {"across": "region", "colour": "shop"},
    "pie": {"across": "region"},
    "donut": {"across": "region"},
    "matrix": {"columns": ["amount", "size", "phase"]},
    "map": {"across": "region", "up": "amount", "summary": "mean"},
}
# What a screen reader finds without a name, and what sticks out of a chart.
FAULTS = """(box) => {
  const faults = [], named = (n) => n.getAttribute("aria-label") || n.textContent.trim() || n.title || n.labels?.length;
  for (const n of box.querySelectorAll("button, select, input, a, [role=application], [role=group]"))
    if (n.checkVisibility() && !named(n)) faults.push("no name: " + n.outerHTML.slice(0, 120));
  const ids = [...document.querySelectorAll("[id]")].map((n) => n.id);
  if (new Set(ids).size < ids.length) faults.push("the same id twice");
  if (document.documentElement.scrollWidth > innerWidth) faults.push("wider than the page");
  const drawn = box.querySelector("svg.plot").outerHTML;
  if (/NaN|undefined|Infinity/.test(drawn)) faults.push("a number is missing");
  return faults;
}"""


@pytest.fixture
def charts(tmp_path):
    """A project with a saved chart of every kind: {kind: id}."""
    (tmp_path / "projects").mkdir(exist_ok=True)
    rng, start = np.random.default_rng(0), np.datetime64("2024-01-04T00:00:00")
    amount = rng.normal(50, 10, ROWS)
    pl.DataFrame(
        {
            "at": pl.Series(
                (start + rng.integers(0, 300 * 24, ROWS).astype("timedelta64[h]")).astype("M8[ms]")
            ),
            "amount": amount,
            "size": 5 + 0.05 * amount + rng.normal(0, 1, ROWS),
            "region": rng.choice(["north", "south", "east"], ROWS),
            "shop": [f"shop {i}" for i in rng.integers(0, 24, ROWS)],
            "brand": [f"brand {i}" for i in rng.integers(0, 5, ROWS)],
            "phase": rng.integers(1, 5, ROWS),
        }
    ).write_parquet(tmp_path / "t.parquet")
    project = lc.create(tmp_path / "projects" / "demo")
    project.add(tmp_path / "t.parquet")
    project.add_borders(borders_file(tmp_path, places=["north", "south", "east", "west"]))
    return {k: save_chart(project.store, k, "t", SETTINGS[k] | {"kind": k})["id"] for k in KINDS}


def rules(page, axe):  # noqa: F811
    """What axe finds in the chart, if there is a copy of it."""
    if not axe:
        return []
    page.evaluate(axe)
    found = page.evaluate("axe.run('.chart-box')")
    assert len(found["passes"]) > 5
    return [
        f"{v['id']}: {n['html'][:150]} {n['failureSummary']}"
        for v in found["violations"]
        for n in v["nodes"][:2]
    ]


@pytest.mark.parametrize("part", range(4))
def test_every_kind_works_from_the_keys_to_the_report(page, workbench, charts, part):  # noqa: F811
    assert set(SETTINGS) == set(KINDS), "a new kind needs its settings here"
    axe = os.environ.get("LOWCODEML_AXE")
    axe = axe and Path(axe).read_text(encoding="utf-8")
    problems, faults = [], {}
    page.on("pageerror", lambda e: problems.append(str(e)))
    page.goto(workbench)
    expect(page.get_by_role("link", name="demo")).to_be_visible()
    kinds, home = list(KINDS)[part::4], workbench.split("?")[0].split("#")[0].rstrip("/") + "/#"
    for number, kind in enumerate(kinds, 1):
        page.set_viewport_size({"width": 1360, "height": 860})
        page.emulate_media(color_scheme="light")
        page.goto(f"{home}/")  # so that the chart before this one is gone
        expect(page.locator(".chart-box")).to_have_count(0)
        page.goto(f"{home}/demo/explore?table=t&q=chart&chart={charts[kind]}")
        box = page.locator(".chart-box").first
        stage = box.get_by_role("application")
        expect(stage.locator("svg.plot"), kind).to_be_visible()
        assert len(page.locator(".lead").first.inner_text()) > 15, kind
        marks = stage.locator("svg :is(circle, rect, path):not(defs *)").count()
        assert marks <= MARKS, f"{kind} draws {marks} marks"

        stage.focus()
        page.keyboard.press("ArrowRight")
        expect(box.locator(".tip"), kind).to_be_visible()
        assert box.get_by_role("status").first.inner_text().strip(), kind
        page.keyboard.press("Escape")
        bad = rules(page, axe) + box.evaluate(FAULTS)

        box.get_by_role("button", name="Table", exact=True).click()
        assert box.locator("table tbody tr").count() > 0, kind
        box.get_by_role("button", name="Chart", exact=True).click()
        box.get_by_role("button", name=re.compile("^Add to report")).click()
        expect(page.get_by_role("link", name=f"Report ({number})"), kind).to_be_visible()

        page.set_viewport_size({"width": 390, "height": 844})
        page.emulate_media(color_scheme="dark")
        page.reload()
        expect(stage.locator("svg.plot"), kind).to_be_visible()
        bad += rules(page, axe) + box.evaluate(FAULTS)
        if bad:
            faults[kind] = sorted(set(bad))
    assert not faults, "\n".join(f"{k}: {f}" for k, all in faults.items() for f in all)

    page.set_viewport_size({"width": 1360, "height": 860})
    page.goto(f"{home}/demo/report")
    pictures = page.locator("svg.kept")
    expect(pictures).to_have_count(len(kinds))
    assert not problems
