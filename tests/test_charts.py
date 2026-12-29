"""Every kind of chart in a real browser: read values, zoom, keys, axes, colours, files and saved reports.

The charts get small made-up numbers here, so nothing has to be trained first.
"""

import csv
import io

import polars as pl
import pytest
from playwright.sync_api import expect
from test_ui import page, take_kind, workbench  # noqa: F401  fixtures

import lowcodeml as lc
from lowcodeml.explore import scatter
from lowcodeml.portable import PipelineError

KINDS = {
    "bars": 'c.bars(t, [["Rome", 5], ["Oslo", 9], ["Lima", -2]].map(([label, value]) => ({label, value})))',
    "shares": 'c.shares(t, [{label: "a", total: 10, parts: [{label: "in", value: 7, tone: "--c1"},'
    ' {label: "out", value: 3, tone: "--c2"}]}])',
    "scatter": "c.scatterPlot(t, many.map((i) => ({x: i + 1, y: (i * 7) % 50 + 1, tone: i % 2 ? '--c1' : '--c2',"
    " tip: `point ${i}`})), {x: 'across', y: 'up'})",
    "line": "c.line(t, many.map((i) => ({label: `day ${i}`, value: 100 + (i % 9)})), {x: 'day', y: 'sales'})",
    "curve": "c.curve(t, many.map((i) => ({x: i / 80, y: Math.sqrt(i / 80), tip: `at ${i}`})), {x: 'a', y: 'b'})",
    "lines": "c.lines(t, ['--c1', '--c2'].map((tone, k) => ({name: `s${k}`, tone, points: many.map((i) =>"
    " ({x: i, y: i * (k + 1), tip: `p${i}`}))})), {x: 'round', y: 'error'}, {x: 40, text: 'stopped'})",
    "steps": "c.steps(t, ['--c1', '--c2'].map((tone, k) => ({name: `g${k}`, tone, until: 90, points: many.map((i) =>"
    " ({x: i, y: 1 - i / (100 + 50 * k), low: 0.9 - i / 100, high: 1 - i / 200})), said: [{x: 0, y: 1}, {x: 80, y: 0.4}]"
    "})), {x: 'days', y: 'share'}, {at: {x: 40, text: 'here'}, named: true})",
    "histogram": "c.histogram(t, {edges: many, counts: many.slice(1).map((i) => i + 1)}, 'income')",
    "dated": "c.histogram(t, {edges: many.map((i) => `2024-${i}`), counts: many.slice(1)}, 'day')",
    "intervals": "c.intervals(t, [{label: 'x', estimate: 1, interval: [0.5, 1.5], tip: 'one'},"
    " {label: 'y', estimate: -1, interval: [-2, 0.1], tip: 'two'}], {label: 'difference'})",
    "timeline": "c.timeline(t, {times: many.map(String), lines: [{name: 'known', tone: '--ink', points:"
    " many.map((i) => [i, i % 13])}, {name: 'forecast', tone: '--c1', points: [[78, 3], [79, 4]]}],"
    " bands: [{points: [[78, 1, 5], [79, 1, 7]]}], marks: [[70, 'cut']]}, {x: 'month', y: 'sales'})",
    "spikes": "c.spikes(t, many.slice(1, 30).map((lag) => ({lag, value: Math.cos(lag), tip: `lag ${lag}`})),"
    " 0.2, {x: 'apart', y: 'correlation'})",
    "heatmap": "c.heatmap(t, {rows: names, columns: names, values: names.map((_, i) => names.map((_, j) =>"
    " i === 3 && j === 1 ? null : Math.cos(i - j))), row_tree: [{at: [0, 1], height: [0, 0.4, 0.4, 0]"
    ".slice(0, 2)}], column_tree: []}, {limit: 1, scaleLabel: 'link', tip: (i, j) => `${i} and ${j}`})",
    "outlines": "c.outlines(t, {edges: many, groups: ['--c1', '--c2', '--c3'].map((tone, k) => ({name: `g${k}`, tone,"
    " rows: 100, counts: many.slice(1).map((i) => (i * (k + 1)) % 9)}))}, 'income')",
    "boxPlot": "c.boxPlot(t, names.slice(0, 4).map((name, i) => ({name, rows: 9 + i, min: i, q1: 2 + i, median: 3 + i,"
    " q3: 5 + i, max: 14 + i, low: i, high: 8 + i, beyond: 1, few: i === 3, all_points: i > 1, steps: [], points: [[1 + i, false],"
    " [14 + i, true]]})), 'income', {by: 'city'})",
    "grouped": "c.grouped(t, names.slice(0, 4).map((name, i) => ({name, values: [i, null, 5 - 2 * i], rows: [i, 0, 3],"
    " total: 3})), ['--c1', '--c2', '--c3'].map((tone, k) => ({name: `s${k}`, tone})), {by: 'city', measure: 'sales'})",
    "stacked": "c.grouped(t, names.slice(0, 4).map((name, i) => ({name, values: [i + 1, null, 5], rows: [i, 0, 3], total: i + 6})),"
    " ['--c1', '--c2', '--c-rest'].map((tone, k) => ({name: `s${k}`, tone})), {by: 'city', measure: 'rows', form: 'stacked'})",
    "share": "c.grouped(t, names.slice(0, 4).map((name, i) => ({name, values: [i + 1, null, 5], rows: [i, 0, 3], total: i + 6})),"
    " ['--c1', '--c2', '--c-rest'].map((tone, k) => ({name: `s${k}`, tone})), {by: 'city', measure: 'rows', form: 'share'})",
    "densityGrid": "c.densityGrid(t, {x_edges: many.slice(0, 21), y_edges: many.slice(0, 11), cells: many.map((i) =>"
    " [(i * 7) % 20, (i * 3) % 10, i + 1]), most: 80}, {x: 'across', y: 'up'})",
    "manySteps": "c.boxPlot(t, names.slice(0, 3).map((name, i) => ({name, rows: 900, min: i, q1: 6 + i, median: 7 + i,"
    " q3: 8 + i, max: 20 + i, low: 2 + i, high: 12 + i, beyond: 1, few: false, all_points: false, points: [[20 + i, true]],"
    " steps: [[6 + i, 8 + i], [4 + i, 10 + i], [2 + i, 12 + i]]})), 'income', {by: 'city'})",
    "lineWithRange": "c.line(t, many.slice(0, 20).map((i) => ({label: `2024-${i + 1}`, value: i === 7 ? null : i % 5,"
    " low: i === 7 || i > 17 ? null : (i % 5) - 1, high: i === 7 || i > 17 ? null : (i % 5) + 1})), {x: 'month', y: 'average'})",
    "hexagons": "c.densityGrid(t, {x_edges: [-0.5, 10.5], y_edges: [-1, 7], field: [1, 2], most: 80, cells: many.map((i) =>"
    " { const j = Math.floor(i / 11); return [(i % 11) + (j % 2) / 2, j, i + 1]; }).filter(([a]) => a <= 10)}, {x: 'across', y: 'up'})",
    "areas": "c.areas(t, {places: many.map(String), series: ['--c1', '--c2', '--c-rest'].map((tone, k) => ({name: `s${k}`,"
    " tone, values: many.map((i) => (i * (k + 1)) % 9)}))}, {x: 'day', y: 'rows'})",
    "areaShares": "c.areas(t, {places: many.map(String), share: true, series: ['--c1', '--c2'].map((tone, k) => ({name: `s${k}`,"
    " tone, values: many.map((i) => (i * (k + 1)) % 9)}))}, {x: 'day', y: 'Percent'})",
    "slopes": "c.slopes(t, names.slice(0, 6).map((name, i) => ({name, values: [i, 9 - 2 * i], rows: [9, 9]})),"
    " ['May', 'June'], {by: 'city', measure: 'sales'})",
    "dots": "c.dots(t, names.map((name, i) => ({name, values: [i, i === 4 ? null : 9 - i], n: [9, 9]})), ['before', 'after'],"
    " {by: 'city', measure: 'sales'})",
    "lollipop": "c.dots(t, names.map((name, i) => ({name, values: [i - 3], n: [9]})), ['sales'], {by: 'city', measure: 'sales'})",
    "leaning": "c.leaning(t, {answers: ['bad', 'neutral', 'good'], middle: 'neutral', groups: names.slice(0, 3).map((name, i) =>"
    " ({name, shares: [0.2, 0.1 * i, 0.8 - 0.1 * i], rows: [20, 10 * i, 80 - 10 * i], left: 0.2, right: 0.8 - 0.1 * i}))},"
    " {by: 'city', of: 'answer'})",
    "bubbles": "c.bubbleChart(t, many.slice(0, 20).map((i) => ({x: i, y: (i * 7) % 11, size: 20 - i, tone: '--c1', name: `n${i}`,"
    " tip: `bubble ${i}`})), {x: 'across', y: 'up'})",
    "calendar": "c.calendar(t, many.map((i) => [new Date(Date.UTC(2023, 11, 1) + i * 864e5).toISOString().slice(0, 10),"
    " i === 7 ? null : i - 5, 3]), {measure: 'sales', zero: false})",
    "treemap": "c.treemap(t, {fields: many.slice(0, 20).map((i) => ({name: `part ${i}`, upper: `u${i % 4}`, group: i % 4,"
    " value: 20 - i, rows: 5})), groups: ['a', 'b', 'c', 'All others'], total: 210}, {by: 'city', split: 'shop'})",
    "pie": "c.pie(t, {fields: names.slice(0, 6).map((name, i) => ({name, value: 30 - 5 * i, rows: 6 - i, more: i === 5 ? 4 : 0})),"
    " total: 105}, {by: 'city', measure: 'sales'})",
    "donut": "c.pie(t, {fields: names.slice(0, 3).map((name, i) => ({name, value: 97 - 48 * i, rows: 6 - i})), total: 147},"
    " {by: 'city', measure: 'sales', ring: true})",
    "matrix": "c.matrix(t, {columns: ['a', 'b', 'c'], points: many.map((i) => [i, (i * 7) % 50, 80 - i]), spread: names.slice(0, 3)"
    ".map(() => ({edges: [0, 40, 80], counts: [5, 9], rows: 14})), pairs: [['a', 'b'], ['a', 'c'], ['b', 'c']].map(([first, second], i) =>"
    " ({first, second, value: i ? -0.9 : null, rows: 80}))})",
    "panels": "c.panels(t, names.slice(0, 5).map((name, k) => ({name, rows: 80, svg: c.lines(t, ['--c1', '--c2'].map((tone, j) =>"
    " ({name: `s${j}`, tone, points: many.map((i) => ({x: i, y: i * (j + 1) + k, tip: `p${i}`}))})), {x: 'a', y: 'b'})})), {column: 'city'})",
    "panelsOfBars": "c.panels(t, names.slice(0, 4).map((name, k) => ({name, rows: 80, svg: c.bars(t, names.map((label, i) =>"
    " ({label, value: i + k})))})), {column: 'city'})",
    "panelsOfPoints": "c.panels(t, names.slice(0, 3).map((name, k) => ({name, rows: 80, svg: c.scatterPlot(t, many.map((i) =>"
    " ({x: i + 1, y: (i * 7) % 50 + k, tone: '--c1', tip: `point ${i}`})), {x: 'across', y: 'up'})})), {column: 'city'})",
    "swarm": "c.swarm(t, ['age', 'city'].map((label) => ({label, points: many.map((i) => ({x: Math.sin(i),"
    " tone: i % 2 ? '--c1' : '--c2', tip: `${label} ${i}`}))})), 'push')",
}
KINDS["map"] = (
    "c.placesMap(t, {limits: [4, 9], places: names.slice(0, 10).map((name, i) => ({name, value: i * 1.5, rows: 9, at: [i],"
    " step: Math.min(2, Math.floor(i / 4))})), outlines: {wide: 400, high: 300, names, rings: names.map((_, i) =>"
    " { const x = (i % 4) * 100, y = Math.floor(i / 4) * 100; return [[x, y, x + 95, y, x + 95, y + 95, x, y + 95]]; })}},"
    " {measure: 'sales', by: 'city'})"
)
FIXED = {
    "shares",
    "slopes",
    "leaning",
    "calendar",
    "treemap",
    "pie",
    "donut",
    "matrix",
}  # there is no axis to zoom


@pytest.fixture
def show(page, workbench):  # noqa: F811
    """show(kind) draws one chart alone on the page and returns its box."""
    problems = []
    page.on("console", lambda m: problems.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: problems.append(str(e)))
    page.goto(workbench)
    expect(page.get_by_role("button", name="New project…")).to_be_visible()

    def draw(code, more="{}"):
        page.evaluate(
            """async ([code, more]) => {
              const c = {...await import("/charts.js"), ...await import("/charts-amounts.js"), ...await import("/charts-panels.js"), ...await import("/charts-map.js")}, t = "Test chart", many = Array.from({length: 80}, (_, i) => i);
              const names = many.slice(0, 12).map((i) => `column ${i}`);
              const svg = new Function("c", "t", "many", "names", `return ${code}`)(c, t, many, names);
              const extra = new Function("c", "many", `return ${more}`)(c, many);
              const data = {columns: [{key: "a", label: "First, one"}, {key: "b", num: true}], rows: [{a: "=1+1", b: 2}]};
              window.c = c;
              window.svg = svg;
              document.getElementById("main").replaceChildren(c.chart({title: t, svg, data, ...extra}));
              await new Promise((done) => setTimeout(done, 60));
            }""",
            [code, more],
        )
        return page.locator(".chart-box")

    yield draw
    assert not problems


def shown(page):  # noqa: F811
    """The drawing without what follows the pointer."""
    page.wait_for_timeout(60)
    return page.evaluate(
        "[...svg.children].filter((g) => !g.matches('.over')).map((g) => g.innerHTML).join('')"
        ".replace(/clip-\\w+-\\d+/g, 'clip')"
    )


def spot(page):  # noqa: F811
    """A place on the page where the chart has a value."""
    return page.evaluate(
        """() => { const {made} = svg.plot, box = svg.getBoundingClientRect(), k = box.width / svg.viewBox.baseVal.width;
        const t = made.targets[Math.floor(made.targets.length / 2)];
        const [x, y] = t.box ? [t.box[0] + t.box[2] / 2, t.box[1] + t.box[3] / 2] : t.at ?? [t.x, t.y];
        return [box.left + x * k, box.top + y * k]; }"""
    )


@pytest.fixture
def strict(page):  # noqa: F811
    """The app's own content policy stops new Function, which only this test needs."""

    def loosen(route):
        answer = route.fetch()
        headers = {k: v for k, v in answer.headers.items() if k.lower() != "content-security-policy"}
        route.fulfill(response=answer, headers=headers)

    page.route("**/*", lambda r: loosen(r) if r.request.resource_type == "document" else r.continue_())


@pytest.mark.parametrize("group", [list(KINDS)[i::3] for i in range(3)], ids=["one", "two", "three"])
def test_every_kind_shows_values_and_zooms(page, strict, show, group):  # noqa: F811
    for kind in group:
        box = show(KINDS[kind])
        tip, before = box.locator(".tip"), shown(page)
        assert "NaN" not in before and "undefined" not in before, kind
        page.mouse.move(*spot(page))
        expect(tip, kind).to_be_visible()
        words = tip.inner_text()
        assert words.strip(), kind

        # The same values with the keys, and one of them kept beside its mark.
        stage = box.get_by_role("application")
        page.mouse.move(2, 2)
        stage.focus()
        page.keyboard.press("ArrowRight")
        first = tip.inner_text()
        page.keyboard.press("ArrowRight")
        assert box.get_by_role("status").last.inner_text().strip(), kind
        assert kind == "shares" or tip.inner_text() != first, kind
        page.keyboard.press("Enter")
        assert page.locator(".plot .pin").count() == 1, kind
        page.keyboard.press("Enter")
        page.keyboard.press("Escape")
        expect(tip).to_be_hidden()

        page.mouse.move(*spot(page))
        page.keyboard.down("Control")
        page.mouse.wheel(0, -300)
        page.keyboard.up("Control")
        if kind in FIXED:
            assert shown(page) == before
            assert box.get_by_role("button", name="Zoom in").count() == 0
        else:
            closer = shown(page)
            assert closer != before and "NaN" not in closer, kind
            box.get_by_role("button", name="Show the whole chart").click()
            assert shown(page) == before, kind
            page.keyboard.press("Tab")
            stage.focus()
            page.keyboard.press("+")
            page.keyboard.press("Shift+ArrowRight")
            assert shown(page) != before, kind
            for _ in range(8):
                page.keyboard.press("-")
            assert shown(page) == before, kind

        # Every setting that this kind offers can be opened and used.
        box.get_by_role("button", name="Adjust").click()
        panel = box.get_by_role("group", name="Adjust Test chart")
        for tick in panel.get_by_role("checkbox").all():
            tick.click()
        choices = panel.locator("fieldset select")
        for n in range(choices.count()):
            if n < choices.count():  # where a note stands decides what it asks for
                choices.nth(n).select_option(index=choices.nth(n).locator("option").count() - 1)
        drawn = shown(page)
        assert "NaN" not in drawn and "Infinity" not in drawn, kind
        panel.get_by_role("button", name="Back to the standard look").click()
        assert shown(page) == before, kind
        # A file of the chart is a drawing that any program can open.
        kept = page.evaluate("c.picture(svg, null, {tips: true})")
        size = page.evaluate(
            "async (m) => { const i = new Image(); i.src = 'data:image/svg+xml,' + encodeURIComponent(m);"
            " await i.decode(); return i.width; }",
            kept,
        )
        assert size > 300 and "var(" not in kept and "<title>" in kept, kind


MIDDLE = """(key) => { const {axes} = svg.plot.made, a = axes[key[0]], [low, high] = a.whole;
    const v = low + (high - low) * (key.endsWith("_to") ? 0.6 : 0.4), names = a.names;
    return names ? String(names[Math.floor(v)]) : a.dates ? new Date(v).toISOString().slice(0, 10) : String(v); }"""


@pytest.mark.parametrize("group", [list(KINDS)[i::3] for i in range(3)], ids=["one", "two", "three"])
def test_every_kind_takes_a_note_wherever_its_form_offers(page, strict, show, group):  # noqa: F811
    for kind in group:
        box = show(KINDS[kind])
        box.get_by_role("button", name="Adjust").click()
        form = box.locator("fieldset.notes")
        if not form.count():  # neither names nor axes
            assert kind in {"calendar", "leaning", "matrix", "swarm", "treemap"}, kind
            continue
        where = form.get_by_label("Where")
        for way in where.locator("option").evaluate_all("(all) => all.map((o) => o.value)"):
            where.select_option(way)
            keys = {"point": ["x", "y"], "mark": []}.get(way) or (
                [way[0], way] if way.endswith("_to") else [way]
            )
            for n, key in enumerate(keys if way != "mark" else []):
                place = form.locator(".two").locator("input, select").nth(n)
                value = page.evaluate(MIDDLE, key)
                if place.evaluate("(n) => n.tagName") == "SELECT":
                    place.select_option(value)
                else:
                    place.fill(value)
            form.get_by_label("Note").fill("Strike in the harbour")
            form.get_by_role("button", name="Add note").click()
            drawn = shown(page)
            assert "NaN" not in drawn and "Infinity" not in drawn, (kind, way)
            assert page.evaluate("svg.plot.made.lost") == [], (kind, way)
            expect(page.locator(".plot .note"), f"{kind} {way}").to_have_count(1)
            assert "Strike in the harbour" in page.evaluate("c.picture(svg)"), (kind, way)
            box.get_by_role("application").focus()
            page.keyboard.press("n")
            expect(box.get_by_role("status").last).to_contain_text("Note 1 of 1: Strike in the harbour, ")
            form.get_by_role("button", name="Remove the note Strike in the harbour").click()
            expect(page.locator(".plot .note")).to_have_count(0)


DATED = {
    # name: the code of a chart with a date axis
    "quarters": "c.timeline(t, {times: every(18446, (i) => Date.UTC(2024, 7, 1, 20) + i * 9e5, 16), lines: [{name: 'x',"
    " tone: '--c1', points: Array.from({length: 18446}, (_, i) => [i, i % 100 < 12 ? i % 7 : null])}]}, {x: '', y: 'x'})",
    "days": "c.line(t, every(400, (i) => Date.UTC(2023, 10, 20) + i * 864e5, 10).map((label, i) => ({label, value: i})),"
    " {x: 'day', y: 'v'})",
    "month ends": "c.line(t, every(90, (i) => Date.UTC(2019, i + 1, 0), 10).map((label, i) => ({label, value: i})),"
    " {x: 'month', y: 'v'})",
    "odd edges": "c.histogram(t, {edges: every(41, (i) => Date.UTC(2020, 0, 3) + i * 23 * 864e5, 10),"
    " counts: many.slice(1, 41)}, 'day')",
    "moments": "c.scatterPlot(t, many.map((i) => ({x: Date.UTC(2024, 1, 1) + i ** 3 * 36e5, y: i})),"
    " {x: 'when', y: 'v', dates: true})",
    "long names": "c.line(t, many.map((i) => ({label: `a rather long name ${i}`, value: i})), {x: '', y: 'v'})",
}
TOUCHING = """() => {
  const all = [...svg.querySelectorAll("text")].map((n) => [n.textContent, n.getBoundingClientRect()]);
  const meet = ([, a], [, b]) => a.left < b.right - 1 && b.left < a.right - 1 && a.top < b.bottom - 3 && b.top < a.bottom - 3;
  return all.flatMap((a, i) => all.slice(0, i).filter((b) => meet(a, b)).map((b) => [a[0], b[0]]));
}"""
ALONG = "[...svg.querySelectorAll('text')].filter((n) => Math.abs(n.getAttribute('y') - svg.plot.made.box[3] - 17) < 1).map((n) => n.textContent)"


def test_dates_on_an_axis_can_be_read_at_every_width_and_zoom(page, strict, show):  # noqa: F811
    words = "const every = (n, at, length) => Array.from({length: n}, (_, i) => new Date(at(i)).toISOString().replace('T', ' ').slice(0, length)); return "
    for name, code in DATED.items():
        for width in (1700, 1100, 420):
            page.set_viewport_size({"width": width, "height": 860})
            show(f"(() => {{ {words}{code} }})()")
            page.wait_for_timeout(80)
            page.get_by_role("application").focus()
            for zoom in range(14 if width == 1100 else 4):
                assert page.evaluate(TOUCHING) == [], (name, width, zoom)
                assert len(page.evaluate(ALONG)) >= (1 if zoom else 2), (name, width, zoom)
                page.keyboard.press("+")
                page.keyboard.press("Shift+ArrowLeft")
                page.wait_for_timeout(30)

    # Round dates, with the year only where it begins, and no more marks than the screen can show.
    page.set_viewport_size({"width": 1100, "height": 860})
    show(f"(() => {{ {words}{DATED['quarters']} }})()")
    page.wait_for_timeout(80)
    assert page.evaluate(ALONG) == ["Sep", "Oct", "Nov", "Dec", "Jan", "Feb"]
    assert page.evaluate("[...svg.querySelectorAll('.when')].map((n) => n.textContent)") == ["2024", "2025"]
    assert page.evaluate("svg.plot.made.targets.length") < 1100
    assert page.evaluate("svg.querySelectorAll('circle').length") == 0


def test_panels_share_their_axes_and_the_keys_go_between_them(page, strict, show):  # noqa: F811
    page.set_viewport_size({"width": 1100, "height": 860})
    # The third panel has twice the values of the first.
    code = """c.panels(t, ["a", "b", "c"].map((name, k) => ({name, rows: 9, svg: c.scatterPlot(t, many.slice(0, 9).map((i) =>
      ({x: i * (k + 1) / 2, y: i, tone: '--c1', tip: `point ${i}`})), {x: 'across', y: 'up'})})), {column: 'city'OWN})"""
    box = show(code.replace("OWN", ""))
    ends = "svg.plot.made.axes.x && [svg.plot.made.axes.x.low, svg.plot.made.axes.x.high]"
    low, high = page.evaluate(ends)
    assert low <= 0 and 12 <= high < 13
    # The same value stands at the same place in each panel.
    at = """(x) => svg.plot.made.targets.filter((t) => t.tip.endsWith(`point ${x[t.frame === svg.plot.made.frames[0] ? 0
      : t.frame === svg.plot.made.frames[1] ? 1 : 2]}`)).map((t) => t.x - t.frame.box[0])"""
    places = page.evaluate(at, [6, 3, 2])
    assert len(places) == 3 and max(places) - min(places) < 0.01
    page.get_by_role("application").focus()
    page.keyboard.press("ArrowRight")
    tip = box.locator(".tip")
    expect(tip).to_contain_text("city = a")
    page.keyboard.press("PageDown")
    expect(tip).to_contain_text("city = b")
    for _ in range(12):
        page.keyboard.press("ArrowRight")
    expect(tip).to_contain_text("city = b")  # arrows stay in their panel
    page.keyboard.press("PageUp")
    expect(tip).to_contain_text("city = a")

    # A drag in the second panel zooms all of them to that part.
    frame = page.evaluate(
        """() => { const b = svg.plot.made.frames[1].box, s = svg.getBoundingClientRect(), k = s.width / svg.viewBox.baseVal.width;
        return [s.left + b[0] * k, s.top + b[1] * k, s.left + b[2] * k, s.top + b[3] * k]; }"""
    )
    middle, tall = (frame[0] + frame[2]) / 2, frame[3] - frame[1]
    page.mouse.move(middle, frame[1] + 0.2 * tall)
    page.mouse.down()
    page.mouse.move(frame[2] - 4, frame[1] + 0.8 * tall, steps=4)
    page.mouse.up()
    page.wait_for_timeout(60)
    now = page.evaluate(ends)
    assert now[0] == pytest.approx((low + high) / 2, abs=0.2) and now[1] == pytest.approx(high, abs=0.5)

    show(code.replace("OWN", ", own: true"))
    assert not page.evaluate(ends)  # nothing to zoom when each has its own


def test_area_axes_colours_and_legend(page, strict, show):  # noqa: F811
    legend = "{legend: c.legendOf([['Even', '--c2'], ['Odd', '--c1']])}"
    box = show(KINDS["scatter"], legend)
    dots = page.locator(".plot circle")
    ends = "[svg.plot.made.axes.x.low, svg.plot.made.axes.x.high]"
    assert dots.count() == 80
    box.get_by_role("button", name="Even").click()
    assert dots.count() == 40
    box.get_by_role("button", name="Even").click()
    box.get_by_role("button", name="Odd").dblclick()  # only this one
    assert dots.count() == 40
    box.get_by_role("button", name="Odd").dblclick()  # and all of them again
    assert dots.count() == 80

    # A drag zooms into an area; with Shift it moves the part that is shown.
    size = page.locator(".plot").bounding_box()
    left, top = size["x"] + size["width"] * 0.3, size["y"] + size["height"] * 0.3
    page.mouse.move(left, top)
    page.mouse.down()
    page.mouse.move(left + 200, top + 90, steps=4)
    page.mouse.up()
    page.wait_for_timeout(60)
    low, high = page.evaluate(ends)
    assert 15 < low < 30 and 30 < high < 50 and dots.count() < 40
    page.keyboard.down("Shift")
    page.mouse.move(left + 200, top)
    page.mouse.down()
    page.mouse.move(left + 100, top, steps=4)
    page.mouse.up()
    page.keyboard.up("Shift")
    page.wait_for_timeout(60)
    moved = page.evaluate(ends)
    assert moved[0] > low and moved[1] - moved[0] == pytest.approx(high - low)
    page.locator(".plot").dblclick()
    page.wait_for_timeout(60)
    assert dots.count() == 80 and page.locator(".pin").count() == 0

    box.get_by_role("button", name="Adjust").click()
    box.get_by_label("Horizontal axis from").fill("10")
    box.get_by_label("Horizontal axis to").fill("20")
    box.get_by_label("Horizontal axis to").press("Enter")
    page.wait_for_timeout(60)
    assert page.evaluate(ends) == [10, 20] and dots.count() == 11
    box.get_by_label("Horizontal axis to").fill("5")
    box.get_by_label("Horizontal axis to").press("Enter")
    expect(page.get_by_text("The axis must end after it starts.")).to_be_visible()
    box.get_by_role("button", name="Show the whole chart").click()
    box.get_by_label("Logarithmic").first.check()
    assert page.evaluate("svg.plot.made.axes.x.log") and dots.count() == 80
    box.get_by_label("Colour of Even").fill("#ff0088")
    assert page.evaluate("c.picture(svg)").count("rgb(255, 0, 136)") == 40
    box.get_by_label("Name of Even").fill("Every other")
    box.get_by_label("Name of Even").press("Enter")
    box.get_by_label("Where").select_option("y")
    box.locator(".notes .two input").fill("25")
    box.get_by_label("Note", exact=True).fill("Goal")
    box.get_by_role("button", name="Add note").click()
    kept = page.evaluate("c.picture(svg, document.querySelector('.legend'))")
    assert "Every other" in kept and "Goal" in kept

    # The look can become the usual one.
    box.get_by_role("button", name="Use these colours").click()
    show(KINDS["bars"])
    assert page.evaluate("svg.plot.view.colors['--c2']") == "#ff0088"


def test_keys_faster_than_the_drawing_still_reach_the_whole_chart(page, strict, show):  # noqa: F811
    show(KINDS["heatmap"])
    before = shown(page)
    press = """(keys) => { const stage = document.querySelector("[role=application]");
      for (const key of keys) stage.dispatchEvent(new KeyboardEvent("keydown", {key, bubbles: true})); }"""
    for times in range(2, 9):
        page.evaluate(press, ["+"])
        assert shown(page) != before
        page.evaluate(press, ["-"] * times)  # all within one frame
        assert shown(page) == before, times


def test_bars_are_sorted_and_say_when_they_are_cut(page, strict, show):  # noqa: F811
    box = show(KINDS["bars"])
    box.get_by_role("button", name="Adjust").click()
    names = "svg.plot.made.targets.map((t) => t.tip.split('\\n')[0])"
    box.get_by_label("Order").select_option("down")
    assert page.evaluate(names) == ["Oslo", "Rome", "Lima"]
    box.get_by_label("Order").select_option("name")
    assert page.evaluate(names) == ["Lima", "Oslo", "Rome"]
    expect(box.get_by_text("An axis is cut off")).to_have_count(0)
    box.get_by_label("Axis from").fill("4")
    box.get_by_label("Axis from").press("Enter")
    expect(box.get_by_text("An axis is cut off")).to_be_visible()

    # Zooming into a histogram keeps its bars on the ground and uses the whole height.
    box = show(KINDS["histogram"])
    size = page.locator(".plot").bounding_box()
    page.mouse.move(size["x"] + 100, size["y"] + 80)
    page.mouse.down()
    page.mouse.move(size["x"] + 200, size["y"] + 150, steps=3)
    page.mouse.up()
    page.wait_for_timeout(60)
    y = page.evaluate("[svg.plot.made.axes.y.low, svg.plot.made.axes.y.high]")
    assert y[0] == 0 and 5 < y[1] < 40


def test_touch_and_files(page, strict, show):  # noqa: F811
    box = show(KINDS["scatter"])
    page.evaluate(
        """() => { const b = svg.getBoundingClientRect(), send = (kind, id, x) => svg.dispatchEvent(new PointerEvent(kind,
        {pointerId: id, pointerType: "touch", clientX: b.left + b.width * x, clientY: b.top + 150, bubbles: true, cancelable: true}));
        send("pointerdown", 1, 0.45); send("pointerdown", 2, 0.55);
        send("pointermove", 1, 0.3); send("pointermove", 2, 0.7); send("pointerup", 1, 0.3); send("pointerup", 2, 0.7); }"""
    )
    page.wait_for_timeout(60)
    assert page.evaluate("svg.plot.made.axes.x.high - svg.plot.made.axes.x.low") < 40
    for name, start in (("Image", b"\x89PNG"), ("Drawing", b"<svg"), ("Numbers (CSV)", b"\xef\xbb\xbf")):
        box.get_by_role("button", name="Download").click()
        with page.expect_download() as saved:
            box.get_by_role("button", name=name).click()
        assert saved.value.path().read_bytes().startswith(start)
    rows = list(csv.reader(io.StringIO(saved.value.path().read_text("utf-8-sig"))))
    assert rows == [["First, one", "b"], ["'=1+1", "2"]]  # a spreadsheet must not run it


def test_a_zoom_into_a_large_table_loads_its_rows(page, workbench, tmp_path):  # noqa: F811
    project = lc.create(tmp_path / "projects" / "big")
    n = 30_000
    pl.DataFrame({"a": [i / 100 for i in range(n)], "b": [(i * 37) % 1000 for i in range(n)]}).write_csv(
        tmp_path / "t.csv"
    )
    project.add(tmp_path / "t.csv")
    whole = scatter(project.store, "t", "a", "b")
    part = scatter(project.store, "t", "a", "b", within={"x": [10, 12], "y": None})
    assert whole["usable"] == n and part["usable"] == len(part["points"]) == 201
    with pytest.raises(PipelineError, match="lowest and a highest"):
        scatter(project.store, "t", "a", "b", within={"x": [3, 1]})

    page.goto(workbench)
    page.get_by_role("link", name="big").first.click()
    page.get_by_role("navigation").get_by_role("link", name="Explore").click()
    page.get_by_role("link", name="Make a chart").click()
    choice = 'label.field:has(> span:text-is("{}")) > select'
    page.locator(choice.format("Across")).select_option("a")
    page.locator(choice.format("Up")).select_option("b")
    expect(page.locator(".says .lead")).to_contain_text(
        "Half of the rows lie in"
    )  # so many rows become a grid
    take_kind(page, "scatter")
    expect(page.locator(".says .lead")).to_contain_text("rank correlation")
    figure = page.get_by_role("figure", name="b against a")
    expect(figure).to_be_visible()
    box = page.locator(".chart-box")
    box.get_by_role("button", name="Adjust").click()
    box.get_by_label("Horizontal axis from").fill("10")
    box.get_by_label("Horizontal axis to").fill("12")
    box.get_by_label("Horizontal axis to").press("Enter")
    expect(box.get_by_text("In this area: 201 of 201 points drawn.")).to_be_visible()
    assert figure.locator(".plot circle").count() == 201
    box.get_by_role("button", name="Show the whole chart").click()
    expect(box.get_by_text("In this area")).to_have_count(0)

    # The report keeps the values: in the app, and in the saved file without the app.
    # Opening the report before the chart is saved must not leave it looking empty.
    saving = []
    page.route("**/findings/*", saving.append)
    box.get_by_role("button", name="Add to report").click()
    page.get_by_role("navigation").get_by_role("link", name="Report").click()
    expect(page.get_by_role("heading", name="Your report is empty")).to_be_visible()
    saving[0].continue_()
    kept = page.locator("svg.kept")
    expect(kept).to_be_visible()
    page.unroute("**/findings/*")
    with page.expect_download() as saved:
        page.get_by_role("button", name="Save as HTML").click()
        page.get_by_label("2,000 single rows").select_option("keep")
        page.get_by_role("button", name="Save the file").click()
    saved.value.save_as(tmp_path / "report.html")
    page.goto((tmp_path / "report.html").as_uri())
    dot = kept.locator("g circle").last
    dot.hover(force=True)
    expect(page.locator(".kept-tip")).to_contain_text("a: ")
    size = kept.get_attribute("viewBox")
    page.keyboard.down("Control")
    page.mouse.wheel(0, -200)
    page.keyboard.up("Control")
    assert kept.get_attribute("viewBox") != size
    kept.dblclick()
    assert kept.get_attribute("viewBox") == size


def test_a_kept_picture_cannot_bring_scripts(page, workbench):  # noqa: F811
    page.goto(workbench)
    made = page.evaluate(
        """async () => (await import("/chart-file.js")).drawn(`<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 9 9"
        onload="alert(1)"><script>alert(1)</script><a href="javascript:alert(1)"><text>x</text></a><image href="https://x.test/"/>
        <foreignObject><b>y</b></foreignObject><rect width="9" height="9" onclick="alert(1)" fill="url(https://x.test/a)"/>
        <text>&lt;b&gt;fine</text></svg>`, "t").outerHTML"""
    )
    for bad in ("script", "alert", "href", "x.test", "foreignObject", "onclick", "<b>"):
        assert bad not in made
    assert "&lt;b&gt;fine" in made


def test_several_lines_are_read_with_one_label(page, strict, show):  # noqa: F811
    box = show(KINDS["lines"])
    tip = box.locator(".tip")
    box.get_by_role("application").focus()
    page.keyboard.press("ArrowRight")
    page.keyboard.press("ArrowRight")
    assert tip.inner_text().split("\n") == ["round: 1", "s0: 1", "s1: 2"]
    assert tip.locator(".of-series i").count() == 2
    assert page.locator(".over circle").count() == 2  # a dot on each line

    # A step holds until the next one, so every line has a value at every place, and none after its end.
    ends = (
        "c.steps(t, [{name: 'a', tone: '--c1', until: 9, points: [{x: 0, y: 1}, {x: 4, y: 0.5}]},"
        " {name: 'b', tone: '--c2', until: 5, points: [{x: 0, y: 1}, {x: 3, y: 0.8}, {x: 5, y: 0.7}]},"
        " {name: 'c', tone: '--c3', until: 9, points: [{x: 0, y: 1}, {x: 8, y: 0.1}]}], {x: 'days', y: 'share'})"
    )
    show(ends)
    words = page.evaluate("svg.plot.made.targets.map((t) => t.tip.split('\\n'))")
    assert [w[0] for w in words] == [f"days {n}" for n in (0, 3, 4, 5, 8)]
    assert words[2][1:] == ["a: 50.0%", "b: 80.0%", "c: 100.0%"]
    assert words[4][1:] == ["a: 50.0%", "b: no value", "c: 10.0%"]

    # A gap in one line is said, its dashes are in the label.
    show(
        "c.timeline(t, {times: ['1', '2', '3'], lines: [{name: 'a', tone: '--c1', dashed: true,"
        " points: [[0, 5], [1, null], [2, 7]]}, {name: 'b', tone: '--c2', points: [[0, 1], [1, 2], [2, 3]]}]}, {x: 'x', y: 'y'})"
    )
    assert "a no value" in page.evaluate("svg.plot.made.targets[1].tip")
    assert page.evaluate("svg.plot.made.targets[0].keys[1].dashed") is True


def test_single_rows_beside_a_box_are_read_and_kept_labels_do_not_cover_each_other(page, strict, show):  # noqa: F811
    box = show(KINDS["boxPlot"])
    at = page.evaluate(
        "(() => { const t = svg.plot.made.targets.find((t) => t.near), b = svg.getBoundingClientRect(),"
        " k = b.width / svg.viewBox.baseVal.width; return [b.left + t.x * k, b.top + t.y * k]; })()"
    )
    page.mouse.move(*at)
    expect(box.locator(".tip")).to_contain_text("one row")
    page.mouse.move(at[0] + 40, at[1])
    expect(box.locator(".tip")).to_contain_text("rows)")

    box.get_by_role("application").focus()
    page.keyboard.press("Home")
    for _ in range(3):
        page.keyboard.press("Enter")
        page.keyboard.press("ArrowDown")
    pins = "[...document.querySelectorAll('.plot .pin rect')].map((r) => ['x', 'y', 'width', 'height'].map((k) => +r.getAttribute(k)))"
    kept = page.evaluate(pins)
    assert len(kept) == 3
    for i, (x, y, w, h) in enumerate(kept):
        for x2, y2, w2, h2 in kept[i + 1 :]:
            assert x + w <= x2 or x2 + w2 <= x or y + h <= y2 or y2 + h2 <= y


def test_months_that_begin_on_a_monday_are_not_the_only_ones_named(page, strict, show):  # noqa: F811
    # January, April and July 2024 do. The axis stopped after them.
    show(
        "c.timeline(t, {times: many.slice(0, 13).map((i) => new Date(Date.UTC(2024, i, 1)).toISOString().slice(0, 10)),"
        " lines: [{name: 'a', tone: '--c1', points: many.slice(0, 13).map((i) => [i, i])}]}, {x: 'x', y: 'y'})"
    )
    page.evaluate("svg.plot.draw({wide: 324})")
    words = page.evaluate("[...svg.querySelectorAll('text')].map((t) => t.textContent)")
    assert [w for w in words if w[:1] in "JAO"] == ["Jan", "Apr", "Jul", "Oct", "Jan"]
    assert "2025" in words


def test_a_second_tap_keeps_the_value(workbench, page, strict, show):  # noqa: F811
    box = show(KINDS["bars"])
    x, y = spot(page)
    tap = (
        "([x, y]) => { for (const type of ['pointerdown', 'pointerup'])"
        " svg.dispatchEvent(new PointerEvent(type, {pointerType: 'touch', pointerId: 5, clientX: x, clientY: y, bubbles: true})); }"
    )
    page.evaluate(tap, [x, y])
    expect(box.locator(".tip")).to_be_visible()
    assert page.locator(".plot .pin").count() == 0
    page.evaluate(tap, [x, y])
    assert page.locator(".plot .pin").count() == 1
