// How the charts are used: read a value, zoom, move, change axes and colours, with mouse, touch or keys.
// Everything changes the `view` of a plot (see chart-plot.js) and draws it again.
import { beneath, button, copyTable, field, fold, h, heightOf, highest, input, lowerEdge, num, plural, s, save, select, table, tick, toast } from "./core.js";
import { centre, idOf, ink, short } from "./chart-plot.js";
import { notesForm, placeOf } from "./chart-notes.js";
import { copyPicture, csv, excel, picture, png } from "./chart-file.js";

// The sets of colours. Their values are tokens (tokens.css), other ones in light and in dark: --safe-1, --print-rest …
const PALETTES = { "": "Standard", safe: "Easy to tell apart when colour blind", print: "Greys, for printing" };
const remembered = () => {
  try {
    return JSON.parse(localStorage.getItem("chart-look")) ?? {};
  } catch {
    return {};
  }
};
/** Puts the reader's own colours and text size on a chart, or on the copy that becomes an image. */
export function dress(node, { colors = {}, palette, text = 1 }) {
  for (const tone of ["--c1", "--c2", "--c3", "--c-rest", "--ink"]) {
    const chosen = colors[tone] ?? (palette && tone !== "--ink" ? `var(${tone.replace("--c-", `--${palette}-`).replace("--c", `--${palette}-`)})` : null);
    chosen ? node.style.setProperty(`--mine${tone.slice(1)}`, chosen) : node.style.removeProperty(`--mine${tone.slice(1)}`);
  }
  node.style.setProperty("--chart-text", text);
}

/** The words that stand around a chart on its page, up to the next heading or chart, for the full screen. */
function around(box) {
  const ends = (n) => !n || n.matches("header, h2, h3, h4, .chart-box"), above = [], below = [];
  for (let n = box.previousElementSibling; !ends(n); n = n.previousElementSibling) if (n.matches("p, .notice")) above.unshift(n);
  for (let n = box.nextElementSibling; !ends(n) && n.matches("p"); n = n.nextElementSibling) below.push(n);
  return [...above, ...below].filter((n) => !n.hidden).map((n) => h("p", { class: n.matches(".lead") ? "lead" : null }, (n.matches(".notice") ? n.querySelector("p, div, span") ?? n : n).textContent));
}

/** How well a colour stands out from another one: 1 not at all, 21 the most. */
function contrast(a, b) {
  const light = (hex) => {
    const [r, g, blue] = [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16) / 255).map((v) => (v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4));
    return 0.2126 * r + 0.7152 * g + 0.0722 * blue;
  };
  const [x, y] = [light(a), light(b)].sort((p, q) => q - p);
  return (x + 0.05) / (y + 0.05);
}
/** A colour variable as #rrggbb, for the colour field of the browser. */
function hex(node, tone) {
  const pen = h("canvas", { width: 1, height: 1 }).getContext("2d");
  const look = getComputedStyle(node);
  pen.fillStyle = look.getPropertyValue(`--mine${tone.slice(1)}`).trim() || look.getPropertyValue(tone).trim() || "#000000";
  return pen.fillStyle;
}

const KEYS = [["Arrow keys", "go from value to value"], ["Enter", "keep the value beside its mark, or take it away"], ["N", "go from note to note"], ["+ and −", "zoom in and out"], ["Shift and arrow keys", "move the part that is shown"], ["Page up and page down", "go to the same place in another panel"], ["0", "show the whole chart again"], ["Esc", "close the value"]];
const MOUSE = [["Point", "read the values"], ["Click", "keep the value beside its mark, also in images. Click again to take it away"], ["Drag", "zoom into the area. A flat or narrow area changes one axis only"], ["Shift and drag", "move the part that is shown"], ["Ctrl and wheel", "zoom at the pointer. Over the numbers of an axis: only that axis. After a click on the chart, the wheel alone is enough"], ["Double-click", "show the whole chart again"], ["Two fingers", "zoom and move on a touch screen"]];
const ROWS = 1000; // of the numbers behind a chart, in its table and in the report
const uses = (pairs) => h("dl", { class: "facts" }, pairs.map(([k, v]) => [h("dt", null, k), h("dd", null, v)]));

/** What a chart shows, for somebody who cannot see it. captions.py says the same in a report. */
function describe(kind, { columns, rows, total = rows.length }) {
  const named = (c) => (c.label === "rows" || c.label === "Rows" ? "number of rows" : c.label ?? c.key);
  const names = columns.filter((c) => !c.num).map(named).filter(Boolean), numbers = columns.filter((c) => c.num).map(named).filter(Boolean);
  const what = names.length && numbers.length ? `${numbers[0]} by ${names[0]}` : [...names, ...numbers].slice(0, 4).join(", ");
  return `${kind}${what && ` of ${what}`}, ${plural(total, names.length ? "line" : "row")} of numbers.`;
}

/**
 * Wraps a drawing with its title, values on hover, table view and tools. `data` = {columns, rows}.
 * `detail` = async ({x, y}) => {points, note}: more points for the part that is shown, when only a sample was drawn.
 * `notes` are texts at places of the axes (chart-notes.js), and `onNotes(notes)` keeps them when the reader changes them.
 * `looks` are the reader's colours and names for groups, {group: {colour, name}}, and `onLooks(looks)` keeps those.
 * `board()` puts the chart on a dashboard. `choose(pick)`: when the value of a mark that
 * stands for a group is kept, a button "Show only ..." gives {column: name} to it, or one with the words of `choose.said(pick)`. `choose.row` on a dashboard: {name(), charts,
 * resize()}, the name under which the height of its row is kept, and what draws all of the row at that height. `keep()` of the answer does what "Add to report" does.
 */
export function chart({ title, svg, data, legend, keep, note, tableFirst = false, detail, board, choose, notes = [], onNotes, looks = {}, onLooks }) {
  const { plot } = svg, look = remembered(), view = plot.view;
  view.colors = { ...look.colors };
  view.palette = look.palette in PALETTES ? look.palette : "";
  view.text = look.text ?? 1;
  view.grid = look.grid ?? true;
  view.pins = [];
  view.notes = notes;
  view.hidden = new Set();
  svg.setAttribute("aria-label", describe(plot.kind, data));
  // What the reader chose for a group goes with the group, whichever place of the chart it has.
  const keys = legend ? [...legend.querySelectorAll("[data-series]")] : [], first = keys.map((k) => k.lastChild.textContent);
  let own = looks;
  for (const key of keys) {
    const { colour, name } = own[key.dataset.of] ?? {};
    if (colour) view.colors[key.dataset.series] = colour;
    if (name) key.lastChild.textContent = name;
  }
  if (!keys.length) for (const [name, tone] of plot.made.tones ?? []) if (own[name]?.colour) view.colors[tone] = own[name].colour;
  const keepLook = (group, change) => {
    const one = Object.fromEntries(Object.entries({ ...own[group], ...change }).filter(([, v]) => v)), { [group]: _, ...rest } = own;
    onLooks?.(own = Object.keys(one).length ? { ...rest, [group]: one } : rest);
  };
  let made = plot.made, current = null, held = false, frameAsked = 0, drawn = {};

  const tip = h("div", { class: "tip", hidden: true }), said = h("div", { class: "unseen", role: "status" });
  const over = s("g", { class: "over" });
  const stage = h("div", { class: "sideways stage-plot", tabindex: 0, role: "application", "aria-roledescription": "interactive chart", "aria-label": `${title}. Arrow keys read the values, plus and minus zoom, 0 shows everything.${notes.length ? " N reads the notes." : ""}${made.frames ? " Page down goes to the same place in the next panel." : ""} The same numbers are under Table.` }, svg);
  // On Explore a chart keeps its height when other columns are chosen.
  const name = () => ((q) => (location.hash.split("/")[2]?.startsWith("explore") ? `chart ${q.get("q") ?? ""}` : title))(new URLSearchParams(location.hash.split("?")[1]));
  // The charts in one row of a dashboard share one height.
  const row = choose?.row, kept = () => heightOf(row ? row.name() : name());
  view.tall = kept();
  const resize = () => {
    view.tall = kept();
    draw();
  };
  const lower = lowerEdge(row ? `${title} and what stands beside it` : title, { name: row ? row.name : name, now: () => Math.round(svg.getBoundingClientRect().height), least: () => made.can?.least ?? 160, most: () => Math.max(made.can?.least ?? 160, highest()), set: () => (row ? row.resize() : resize()) });
  row?.charts.add(resize);
  const viewBox = h("div", null, legend, stage, lower, tip);
  // Thousands of rows take a while to draw, so they wait until somebody asks for the table.
  const numbers = h("div", { class: "form" }), fillNumbers = () => numbers.firstChild || numbers.append(...[table(data.columns, data.rows.slice(0, ROWS), { label: `Numbers behind ${title}` }),
    data.rows.length > ROWS && h("p", null, h("small", null, `The first ${num(ROWS)} of ${num(data.rows.length)} rows. Copy and Download give all of them.`))].filter(Boolean));
  if (tableFirst || data.rows.length <= 100) fillNumbers();
  const figure = h("figure", { class: "chart", "aria-label": title }, viewBox, numbers);
  const state = h("small", { class: "state", role: "status" });
  numbers.hidden = !tableFirst;
  viewBox.hidden = tableFirst;

  // ---- drawing

  const zoomed = () => Boolean(view.x || view.y);
  /** Which part is shown, for a chart that is kept while it is zoomed. */
  function shownPart() {
    if (made.axes.x?.kind === "sheet") return "Zoomed in: only a part of the map.";
    const words = ["x", "y"].filter((key) => view[key] && made.axes[key]).map((key) => {
      const axis = made.axes[key], [a, b] = view[key], place = (v) => Math.max(0, Math.min((axis.names?.length ?? axis.whole[1]) - 1, v));
      const ends = axis.kind === "number" ? [a, b].map((v) => (axis.dates ? new Date(v).toISOString().slice(0, 10) : num(+v.toPrecision(3))))
        : (axis.kind === "row" ? [Math.round(a), Math.round(b) - 1] : [Math.ceil(a - 1e-9), Math.floor(b + 1e-9)]).map(place).map((i) => axis.names?.[i] ?? `row ${i + 1}`);
      return `${axis.words ? `${axis.words} ` : ""}from ${ends[0]} to ${ends[1]}`;
    });
    return `Zoomed in: only ${words.join(" and ")}.`;
  }
  const notesSaid = () => (view.notes.length ? `Notes on the chart: ${view.notes.map((n) => `${n.text}, ${placeOf(n)}`).join("; ")}.` : "");
  function draw() {
    cancelAnimationFrame(frameAsked);
    frameAsked = 0;
    made = plot.made = plot.draw(view);
    drawn = { x: view.x, y: view.y };
    svg.append(over);
    over.replaceChildren();
    lower.hidden = !made.can?.tall;
    if (lower.isConnected) lower.say();
    whole.disabled = !zoomed();
    closer.disabled = further.disabled = !made.axes.x && !made.axes.y;
    svg.setAttribute("aria-label", [describe(plot.kind, data), notesSaid()].filter(Boolean).join(" "));
    state.textContent = [view.said, ...made.lost, made.cut && "An axis is cut off, so the length of the bars does not show their size."].filter(Boolean).join(" ");
    if (current) point(made.targets.find((t) => idOf(t) === idOf(current)) ?? null);
  }
  const later = () => (frameAsked ||= requestAnimationFrame(draw));
  dress(figure, view);

  // ---- reading values

  /** From the screen to the drawing, and how large one unit of the drawing is. */
  const at = (event) => {
    const box = svg.getBoundingClientRect(), size = box.width / svg.viewBox.baseVal.width || 1;
    return [(event.clientX - box.left) / size, (event.clientY - box.top) / size];
  };
  /** With several panels: the one at this place. Its box is where its data is. */
  const frameAt = ([x, y]) => made.frames?.find(({ cell: [left, top, right, bottom] }) => x >= left && x < right && y >= top && y < bottom);
  const boxAt = (place) => frameAt(place)?.box ?? made.box;
  const inBox = ([x, y], slack = 0) => {
    const [left, top, right, bottom] = boxAt([x, y]) ?? [0, 0, Infinity, Infinity];
    return x >= left - slack && x <= right + slack && y >= top - slack && y <= bottom + slack;
  };
  function nearest([x, y]) {
    const frame = frameAt([x, y]), all = frame ? made.targets.filter((t) => t.frame === frame) : made.targets;
    const close = (t) => (t.x - x) ** 2 + (t.y - y) ** 2, dot = all.filter((t) => t.near && close(t) < 81).sort((a, b) => close(a) - close(b))[0];
    if (dot) return dot;
    const boxed = all.find(({ box: b, holds }) => holds?.(x, y) || (b && x >= b[0] && x <= b[0] + b[2] && y >= b[1] && y <= b[1] + b[3]));
    if (boxed) return boxed;
    if (!inBox([x, y], 8)) return null;
    let best = null, least = made.pick === "x" ? Infinity : 28 ** 2; // near enough is enough: nobody hits a small dot
    for (const t of all) {
      if (t.box || t.holds || t.near) continue;
      const far = t.away ? t.away(x, y) : made.pick === "x" ? Math.abs(t.x - x) : (t.x - x) ** 2 + (t.y - y) ** 2;
      if (far < least) [best, least] = [t, far];
    }
    return best;
  }
  function point(target) {
    current = target;
    over.replaceChildren();
    tip.hidden = !target;
    if (!target) return;
    const [x, y] = centre(target), marks = [];
    if (target.line) marks.push(s("path", { class: "cross", d: `M${x},${target.line[0]}V${target.line[1]}` }), s("circle", { cx: x, cy: y, r: 5.5, style: { fill: ink(target.tone), stroke: "var(--bg)" }, "stroke-width": 2 }));
    else if (target.path) marks.push(s("path", { class: "ring", d: target.path, "fill-rule": "evenodd" }));
    else if (target.box) marks.push(s("rect", { class: "ring", x: target.box[0], y: target.box[1], width: target.box[2], height: target.box[3] }));
    else {
      const [left, top, right, bottom] = target.frame?.box ?? made.box ?? [0, 0, 0, 0];
      // Dots with places of their own, such as both ends of a line, need no cross.
      if (target.dots?.[0]?.x == null) marks.push(s("path", { class: "cross", d: `M${x},${top}V${bottom}${made.pick === "x" ? "" : `M${left},${y}H${right}`}` }));
      for (const dot of target.dots ?? [{ y, tone: target.tone }]) marks.push(s("circle", { cx: dot.x ?? x, cy: dot.y, r: 5.5, style: { fill: ink(dot.tone), stroke: "var(--bg)" }, "stroke-width": 2 }));
    }
    over.append(...marks);
    const [first, ...rest] = target.tip.split("\n");
    tip.replaceChildren(h("b", null, first), ...rest.map((line, i) => h("div", { class: target.keys?.[i + 1] ? "of-series" : null }, target.keys?.[i + 1] && h("i", { class: target.keys[i + 1].dashed ? "dash" : null, style: { "border-top-color": ink(target.keys[i + 1].tone) } }), line)));
    const outer = figure.getBoundingClientRect(), box = svg.getBoundingClientRect(), size = box.width / svg.viewBox.baseVal.width;
    const px = box.left - outer.left + x * size, py = box.top - outer.top + (target.box && !target.at ? target.box[1] : y) * size;
    tip.style.left = `${Math.max(0, Math.min(px - tip.offsetWidth / 2, outer.width - tip.offsetWidth))}px`;
    const above = py - tip.offsetHeight - 12;
    tip.style.top = `${above > -40 ? above : py + 16 + (target.box && !target.at ? target.box[3] * size : 0)}px`;
  }
  function pin(target) {
    if (!target) return;
    const old = view.pins.indexOf(idOf(target));
    old < 0 ? view.pins.push(idOf(target)) : view.pins.splice(old, 1);
    if (choose) {
      const { pick } = made.targets.findLast((t) => t.pick && view.pins.includes(idOf(t))) ?? {};
      only.replaceChildren(...(pick ? [button(choose.said?.(pick) ?? `Show only ${Object.values(pick).join(" and ")}`, () => choose(pick))] : []));
    }
    draw();
  }

  // ---- the part that is shown

  const inWhole = (axis, [a, b]) => {
    // Moving and zooming stop at the ends of the data, unless the reader typed a wider range before.
    const now = view[axis === made.axes.x ? "x" : "y"] ?? [axis.low, axis.high];
    const [low, high] = [Math.min(axis.whole[0], now[0]), Math.max(axis.whole[1], now[1])].map(axis.flat), [from, to] = [a, b].map(axis.flat), slack = (high - low) * 1e-6;
    if (from <= low + slack && to >= high - slack) return axis.whole[0] <= now[0] && axis.whole[1] >= now[1] ? undefined : [axis.full(low), axis.full(high)];
    const by = from < low ? low - from : to > high ? high - to : 0;
    return [Math.max(low, from + by), Math.min(high, to + by)].map(axis.full);
  };
  const least = (axis) => (axis.kind === "row" ? 2 : axis.kind === "place" ? 1 : 0);
  function set(range) {
    let changed = false;
    for (const key of ["x", "y"]) {
      if (!(key in range) || !made.axes[key]) continue;
      const next = range[key], axis = made.axes[key];
      if (next && (!next.every(Number.isFinite) || !(next[1] - next[0] > (least(axis) || Math.abs(axis.whole[1] - axis.whole[0]) * 1e-9)))) continue;
      view[key] = next;
      changed = true;
    }
    if (!changed) return false;
    if (!zoomed() && view.points) more({});
    else if (detail) more(view);
    later();
    return true;
  }
  /** Zoom by `factor` around a place of the drawing. Returns whether there was anything left to do. */
  function zoom(factor, [px, py], only, by = [0, 0]) {
    // Keys and wheels can be faster than the drawing. An axis that shows everything again must not start from its old range.
    if ((drawn.x && !view.x) || (drawn.y && !view.y)) draw();
    const next = {};
    for (const [key, p, shift] of [["x", px, by[0]], ["y", py, by[1]]]) {
      const axis = made.axes[key];
      if (!axis || (only && only !== key)) continue;
      const now = view[key] ?? [axis.low, axis.high], range = inWhole(axis, axis.moved(now, p, factor, shift));
      if (range || view[key]) next[key] = range;
      if (key === "x" && !range && !view.x) continue;
    }
    if (fills() && made.axes.y && !only && !view.y) delete next.y;
    return set(next);
  }
  /** Charts of time and of counts fill their height by themselves. Their vertical axis only moves when that is asked for. */
  const fills = () => made.pick === "x" || made.fills;
  const middle = () => {
    if (current) return centre(current);
    const [left, top, right, bottom] = made.box ?? [0, 0, 0, 0];
    return [(left + right) / 2, (top + bottom) / 2];
  };
  const everything = () => {
    view.x = view.y = undefined;
    if (view.points) more({});
    draw();
    fillPanel();
  };
  let asked = 0, waiting;
  /** When only a sample was drawn: fetch the rows of the part that is shown now, once it stands still. */
  function more({ x, y }) {
    clearTimeout(waiting);
    const mine = ++asked;
    if (!x && !y) {
      view.points = view.said = undefined;
      return;
    }
    waiting = setTimeout(async () => {
      try {
        const found = await detail({ x: x ?? null, y: y ?? null });
        if (mine !== asked) return;
        view.points = found.points;
        view.said = found.note;
      } catch (error) {
        if (mine !== asked) return;
        view.said = `More points could not be loaded: ${error.message}`;
      }
      draw();
    }, 350);
  }

  // ---- mouse and touch

  const fingers = new Map();
  const only = h("div", { class: "row" });
  let drag = null, spread = null, touched = null;
  const zone = (place) => ((box) => (!box ? null : place[0] < box[0] && made.axes.y ? "y" : place[1] > box[3] && made.axes.x ? "x" : null))(boxAt(place));
  svg.addEventListener("pointerdown", (event) => {
    fingers.set(event.pointerId, at(event));
    if (event.pointerType === "touch") {
      touched = current;
      if (fingers.size === 2) {
        drag = touched = null;
        spread = [...fingers.values()];
        event.preventDefault();
      }
      return;
    }
    if (event.button || !made.box) return;
    drag = { from: at(event), last: at(event), move: event.shiftKey || moving.getAttribute("aria-pressed") === "true", far: false };
    svg.setPointerCapture(event.pointerId);
  });
  svg.addEventListener("pointermove", (event) => {
    const here = at(event);
    if (fingers.has(event.pointerId)) fingers.set(event.pointerId, here);
    if (spread && fingers.size === 2) {
      const now = [...fingers.values()], gap = ([a, b]) => Math.hypot(a[0] - b[0], a[1] - b[1]) || 1, mid = ([a, b]) => [(a[0] + b[0]) / 2, (a[1] + b[1]) / 2];
      const [was, is] = [mid(spread), mid(now)];
      zoom(gap(spread) / gap(now), is, null, [is[0] - was[0], is[1] - was[1]]);
      spread = now;
      point(null);
      return;
    }
    if (!drag) return point(nearest(here));
    if (!drag.far && Math.hypot(here[0] - drag.from[0], here[1] - drag.from[1]) < 4) return;
    drag.far = true;
    point(null);
    if (drag.move) {
      if (zoomed()) zoom(1, here, zone(drag.from), [here[0] - drag.last[0], here[1] - drag.last[1]]);
      drag.last = here;
    } else {
      drag.area = area(drag.from, here);
      over.replaceChildren(drag.area && s("rect", { class: "area", x: drag.area.x[0], y: drag.area.y[0], width: drag.area.x[1] - drag.area.x[0], height: drag.area.y[1] - drag.area.y[0] }));
    }
  });
  /** The part between two corners. When it is flat or narrow, only one axis is meant. */
  function area(from, to) {
    const [left, top, right, bottom] = boxAt(from), held = (v, low, high) => Math.max(low, Math.min(high, v));
    const x = [from[0], to[0]].map((v) => held(v, left, right)).sort((a, b) => a - b), y = [from[1], to[1]].map((v) => held(v, top, bottom)).sort((a, b) => a - b);
    const along = made.axes.x && zone(from) !== "y" && !(x[1] - x[0] < 12 && y[1] - y[0] > 24), up = made.axes.y && zone(from) !== "x" && !fills() && !(y[1] - y[0] < 12 && x[1] - x[0] > 24);
    const upOnly = made.axes.y && zone(from) === "y";
    return { x: along ? x : [left, right], y: up || upOnly ? y : [top, bottom], along, up: up || upOnly };
  }
  const drop = (event) => {
    fingers.delete(event.pointerId);
    if (fingers.size < 2) spread = null;
    const done = drag;
    drag = null;
    if (event.type === "pointercancel") return done?.area && draw();
    if (event.pointerType === "touch") { // the first tap reads a value, a second one on it does what a click does
      const hit = nearest(at(event));
      point(hit);
      return hit && touched && idOf(hit) === idOf(touched) ? pin(hit) : undefined;
    }
    if (!done) return;
    if (!done.far) {
      held = true; // from now on the wheel alone zooms, until the focus leaves
      return pin(nearest(at(event)));
    }
    if (!done.area) return;
    const { x, y, along, up } = done.area, next = {};
    if (along && x[1] - x[0] > 5) next.x = [made.axes.x.back(x[0]), made.axes.x.back(x[1])].sort((a, b) => a - b);
    if (up && y[1] - y[0] > 5) next.y = [made.axes.y.back(y[0]), made.axes.y.back(y[1])].sort((a, b) => a - b);
    if (!set(next)) draw();
  };
  svg.addEventListener("pointerup", drop);
  svg.addEventListener("pointercancel", drop);
  svg.addEventListener("pointerleave", (event) => event.pointerType !== "touch" && !drag && point(null));
  svg.addEventListener("dblclick", () => {
    // Its two clicks have kept a value and taken it away again.
    everything();
  });
  svg.addEventListener("wheel", (event) => {
    if (!(event.ctrlKey || event.metaKey || held)) return;
    const here = at(event), done = zoom(Math.exp(Math.max(-60, Math.min(60, event.deltaY * (event.deltaMode ? 20 : 1))) * 0.004), here, zone(here));
    if (done || event.ctrlKey || event.metaKey) event.preventDefault(); // when nothing is left to zoom, the page scrolls on
    if (done) point(null);
  }, { passive: false });
  stage.addEventListener("focusout", () => {
    held = false;
    point(null);
  });

  // ---- keys

  stage.addEventListener("keydown", (event) => {
    if (event.ctrlKey || event.metaKey || event.altKey) return;
    const way = { ArrowRight: [1, 0], ArrowLeft: [-1, 0], ArrowDown: [0, 1], ArrowUp: [0, -1] }[event.key], width = made.box ? [made.box[2] - made.box[0], made.box[3] - made.box[1]] : [0, 0];
    if (way && event.shiftKey) zoom(1, middle(), null, [-way[0] * width[0] * 0.15, -way[1] * width[1] * 0.15]);
    else if (way) step(way);
    else if (made.frames && (event.key === "PageDown" || event.key === "PageUp")) turn(event.key === "PageDown" ? 1 : -1);
    else if (event.key === "Home" || event.key === "End") tell(made.targets.at(event.key === "Home" ? 0 : -1));
    else if (event.key === "+" || event.key === "=") zoom(1 / 1.4, middle());
    else if (event.key === "-" || event.key === "_") zoom(1.4, middle());
    else if (event.key === "0") everything();
    else if (event.key === "Enter" || event.key === " ") pin(current);
    else if (event.key.toLowerCase() === "n" && made.noted.length) read = readNote((read + 1) % made.noted.length);
    else if (event.key === "Escape" && current) point(null);
    else return;
    event.preventDefault();
    event.stopPropagation();
  });
  let read = -1;
  /** The next note, for somebody without a mouse or without the picture. */
  function readNote(i) {
    const { x, y, tip: text } = made.noted[i];
    point({ x, y, tip: text, dots: [{ x, y, tone: "--ink" }] });
    current = null; // it is no value that could be kept
    said.textContent = `Note ${i + 1} of ${made.noted.length}: ${text.replaceAll("\n", ", ")}`;
    return i;
  }
  function tell(target) {
    point(target ?? null);
    said.textContent = target ? target.tip.replaceAll("\n", ", ") : "";
  }
  /** To the same place in the next panel, or in the one before. */
  function turn(by) {
    if (!current) return tell(made.targets[0]);
    const now = made.frames.findIndex((f) => f === current.frame), next = made.frames[Math.max(0, Math.min(made.frames.length - 1, now + by))], [x, y] = centre(current);
    const far = (t) => Math.hypot(centre(t)[0] - next.box[0] - (x - current.frame.box[0]), centre(t)[1] - next.box[1] - (y - current.frame.box[1]));
    const there = made.targets.filter((t) => t.frame === next), same = there.filter((t) => t.row === current.row);
    if (there.length) tell((same.length ? same : there).reduce((a, b) => (far(b) < far(a) ? b : a)));
  }
  /** To the next value along its line, or to the same place on the next line. */
  function step([along, down]) {
    const all = current?.frame ? made.targets.filter((t) => t.frame === current.frame) : made.targets;
    if (!current || !all.length) return tell(all[0]);
    const rows = [...new Set(all.map((t) => t.row))].sort((a, b) => a - b), byRow = all.filter((t) => t.row === current.row);
    // In a chart with one value per line, or with one line, both pairs of keys do the same.
    if (byRow.length === 1) down ||= along;
    else if (rows.length === 1) along ||= down;
    if (down && rows.length > 1) {
      const next = rows[Math.max(0, Math.min(rows.length - 1, rows.indexOf(current.row) + Math.sign(down)))], line = all.filter((t) => t.row === next && Boolean(t.near) === Boolean(current.near)), [x] = centre(current);
      return tell((line.length ? line : all.filter((t) => t.row === next)).reduce((a, b) => (Math.abs(centre(b)[0] - x) < Math.abs(centre(a)[0] - x) ? b : a)));
    }
    tell(byRow[Math.max(0, Math.min(byRow.length - 1, byRow.indexOf(current) + Math.sign(along || down)))]);
  }

  // ---- legend

  const showKeys = () => keys.forEach((k) => k.setAttribute("aria-pressed", String(!view.hidden.has(k.dataset.series))));
  for (const key of keys) {
    const tone = key.dataset.series;
    key.addEventListener("click", () => {
      view.hidden.has(tone) ? view.hidden.delete(tone) : view.hidden.add(tone);
      showKeys();
      draw();
    });
    key.addEventListener("dblclick", () => {
      const others = keys.map((k) => k.dataset.series).filter((t) => t !== tone), alone = others.every((t) => view.hidden.has(t));
      view.hidden = new Set(alone ? [] : others);
      showKeys();
      draw();
    });
  }

  // ---- tools

  const small = (text, words, act) => button(text, act, "text", { "aria-label": words, title: words });
  const closer = small("+", "Zoom in", () => zoom(1 / 1.4, middle())), further = small("−", "Zoom out", () => zoom(1.4, middle())), whole = small("Reset zoom", "Reset zoom: show the whole chart", everything);
  const moving = button("Move", () => moving.setAttribute("aria-pressed", String(moving.getAttribute("aria-pressed") !== "true")), "text", { "aria-pressed": "false", title: "Drag moves the chart instead of zooming into an area" });
  const zooms = Boolean(made.axes.x || made.axes.y);
  const finding = () => ({ kind: plot.kind, image: picture(svg, legend, { wide: 640, tips: true }), note: [zoomed() && shownPart(), notesSaid(), ...made.lost, note].filter(Boolean).join(" "), ...data, rows: data.rows.slice(0, ROWS), rows_total: data.total ?? data.rows.length });
  const file = title.replace(/[^\w -]+/g, "").trim() || "chart";
  const image = () => picture(svg, legend);
  const menu = h("div", { class: "menu of-actions", popover: "auto" },
    button("Image (PNG)", () => png(image(), `${file}.png`)), button("Drawing (SVG)", () => { save(new Blob([image()], { type: "image/svg+xml" }), `${file}.svg`); toast("Drawing saved to your downloads."); }),
    button("Numbers (CSV)", () => { save(new Blob([csv(data)], { type: "text/csv" }), `${file}.csv`); toast("Numbers saved to your downloads."); }),
    button("Numbers (Excel)", () => excel(title, data, file, [["Note", note]]).catch((error) => toast(error.message, true))));
  menu.addEventListener("click", () => menu.hidePopover());
  const holds = h("small", { role: "status" });
  if (keep) menu.append(holds);
  const saving = button("Download", () => {
    // Whoever saves a chart sees what goes along: a cloud of points has the values of every row.
    if (keep && !menu.matches(":popover-open")) keep({ ...finding(), look: ({ entries: [one] }) => (holds.textContent = one ? `Holds ${[one.rows?.said, one.groups?.said].filter(Boolean).join(", and ")}.` : "") })?.catch?.(() => {});
    menu.togglePopover();
    beneath(menu, saving);
  }, "text", { "aria-haspopup": "true" });
  const panel = h("div", { class: "adjust", hidden: true, role: "group", "aria-label": `Adjust ${title}` });
  const adjusting = button("Adjust", () => {
    panel.hidden = !panel.hidden;
    adjusting.setAttribute("aria-expanded", String(!panel.hidden));
    fillPanel();
  }, "text", { "aria-expanded": "false" });
  const ofDrawing = [zooms && h("span", { class: "zooms" }, closer, further, whole, moving), adjusting].filter(Boolean);
  const flip = () => ofDrawing.forEach((t) => (t.hidden = viewBox.hidden));
  const toggle = button(tableFirst ? "Chart" : "Table", () => {
    fillNumbers();
    numbers.hidden = !numbers.hidden;
    viewBox.hidden = !viewBox.hidden;
    toggle.textContent = viewBox.hidden ? "Chart" : "Table";
    if (viewBox.hidden) panel.hidden = true;
    adjusting.setAttribute("aria-expanded", String(!panel.hidden));
    flip();
  }, "text");
  flip();
  const larger = button("Full screen", () => (document.fullscreenElement === box ? document.exitFullscreen() : box.requestFullscreen()), "text larger");
  const tools = h("div", { class: "tools chart-tools" }, ofDrawing, toggle,
    button("Copy", () => (viewBox.hidden ? copyTable(data.columns, data.rows) : copyPicture(image(), data)), "text", { title: "Copy the picture, or the numbers when the table is shown" }),
    saving, menu, larger, keep && button("Add to report", () => keep(finding()), "text"), board && button("Add to dashboard", board, "text"),
    zooms && h("small", { class: "hint" }, "Drag to zoom, click to keep a value, Ctrl and wheel to zoom."));
  const words = h("div", { class: "form", hidden: true });
  const box = h("div", { class: "form chart-box" }, words, figure, choose && only, state, note && h("p", null, h("small", null, note)), tools, panel, said);
  box.addEventListener("fullscreenchange", () => {
    const full = document.fullscreenElement === box;
    larger.textContent = full ? "Leave full screen" : "Full screen";
    words.replaceChildren(...(full ? around(box) : []));
    words.hidden = !words.firstChild;
    view.tall = full && made.can?.tall ? Math.max(260, innerHeight - (tools.getBoundingClientRect().bottom - box.getBoundingClientRect().top - svg.clientHeight) - 24) : kept();
    draw();
  });
  // Drawn at the size it has on the page, so letters keep their size. Small changes, such as a scroll bar, do not count.
  new ResizeObserver(() => {
    const now = Math.min(2400, Math.max(280, Math.round(svg.clientWidth)));
    if (!svg.clientWidth || Math.abs(now - (view.wide ?? 640)) < 16) return;
    view.wide = now;
    later(); // with the value that is being read: the first look at the size can come after the first key
  }).observe(svg);

  // ---- the form behind Adjust

  function fillPanel() {
    if (panel.hidden) return;
    const can = made.can ?? {}, change = (key, value) => {
      view[key] = value;
      draw();
    };
    const numeric = (value, words, act) => input(value ?? "", { type: "number", step: "any", "aria-label": words, onchange: (e) => act(e.target.value === "" ? null : Number(e.target.value)) });
    const axisForm = (key, name) => {
      const axis = made.axes[key];
      if (!axis || axis.kind === "sheet") return null;
      const now = view[key] ?? axis.whole, ends = (from, to) => {
        const next = [from ?? axis.whole[0], to ?? axis.whole[1]];
        if (!(next[1] > next[0])) return toast("The axis must end after it starts.", true);
        if (axis.log && !(next[0] > 0)) return toast("A logarithmic axis needs numbers above zero.", true);
        set({ [key]: from == null && to == null ? undefined : next }) || toast("That part is too small to show.", true);
      };
      let from, to;
      if (axis.kind === "number") {
        from = numeric(view[key] && +now[0].toPrecision(6), `${name} from`, () => ends(read(from), read(to)));
        to = numeric(view[key] && +now[1].toPrecision(6), `${name} to`, () => ends(read(from), read(to)));
        from.placeholder = short(axis.whole[0]);
        to.placeholder = short(axis.whole[1]);
      } else {
        const names = axis.names ?? Array.from({ length: axis.whole[1] }, (_, i) => `row ${i + 1}`), cells = axis.kind === "row", start = Math.max(0, Math.round(now[0])), end = Math.min(names.length - 1, Math.round(now[1]) - (cells ? 1 : 0));
        const both = () => ends(Number(from.value), Number(to.value) + (cells ? 1 : 0));
        const every = Math.ceil(names.length / 500), choices = names.map((n, i) => [String(i), String(n)]).filter((_, i) => i % every === 0 || i === start || i === end || i === names.length - 1);
        from = select(choices, String(start), both, { "aria-label": `${name} from` });
        to = select(choices, String(end), both, { "aria-label": `${name} to` });
      }
      return h("fieldset", null, h("legend", null, name), h("div", { class: "two" }, field("From", from), field("To", to)),
        axis.kind !== "row" && field("Name", input(axis.words, { onchange: (e) => change(`${key}Label`, e.target.value) })),
        axis.canLog && tick("Logarithmic (every step multiplies)", h("input", { type: "checkbox", checked: Boolean(view[key === "x" ? "logX" : "logY"]), onchange: (e) => {
          view[key] = undefined;
          change(key === "x" ? "logX" : "logY", e.target.checked);
          fillPanel();
        } })));
    };
    const read = (node) => (node.value === "" ? null : Number(node.value));
    const names = keys.length ? keys.map((k) => [k.lastChild.textContent, k.dataset.series, k]) : made.tones ?? [];
    const warning = h("small", { class: "warn" });
    const colors = names.map(([name, tone, key]) => h("div", { class: "tone" },
      h("input", { type: "color", value: view.colors[tone] ?? hex(figure, tone), "aria-label": `Colour of ${name}`, onchange: (e) => keepLook(key?.dataset.of ?? name, { colour: e.target.value }), oninput: (e) => {
        view.colors[tone] = e.target.value;
        dress(figure, view);
        warning.textContent = contrast(e.target.value, hex(figure, "--bg")) < 3 ? "This colour is hard to see on this background." : "";
      } }),
      key ? input(name, { "aria-label": `Name of ${name}`, maxlength: 80, onchange: (e) => {
        const usual = first[keys.indexOf(key)];
        key.lastChild.textContent = e.target.value.trim() || usual;
        keepLook(key.dataset.of, { name: key.lastChild.textContent === usual ? undefined : key.lastChild.textContent });
      } }) : h("span", null, name)));
    const recolor = (chosen) => {
      Object.assign(view, { colors: {}, palette: chosen });
      if (Object.keys(own).length) onLooks?.(own = Object.fromEntries(Object.entries(own).filter(([, one]) => one.name).map(([group, { name }]) => [group, { name }])));
      dress(figure, view);
      fillPanel();
    };
    const own = Object.keys(view.colors).length > 0;
    const palette = select([...(own ? [["own", "Own colours"]] : []), ...Object.entries(PALETTES)], own ? "own" : view.palette, (k) => k !== "own" && recolor(k));
    const check = (words, on, act) => tick(words, h("input", { type: "checkbox", checked: on, onchange: (e) => act(e.target.checked) }));
    panel.replaceChildren(...[
      field("Title in images", input(view.title ?? "", { placeholder: "None", onchange: (e) => (view.title = e.target.value) })),
      axisForm("x", made.axes.y ? "Horizontal axis" : "Axis"), axisForm("y", "Vertical axis"),
      h("fieldset", null, h("legend", null, "Colours"), field("Set", palette), colors, warning),
      h("fieldset", null, h("legend", null, "Look"),
        can.order && field("Order", select([["", "As calculated"], ["down", "Largest first"], ["up", "Smallest first"], ["name", "By name"]], view.order ?? "", (v) => change("order", v))),
        can.first > 0 && field("How many bars", input(view.first ?? can.first, { type: "number", min: 1, max: can.first, onchange: (e) => change("first", Math.max(1, Math.round(Number(e.target.value))) || undefined) })),
        can.form && field("Draw as", select([["line", "Line"], ["bars", "Columns"]], view.form ?? "line", (v) => { change("form", v); fillPanel(); })),
        can.join && field("Width of the bars", select([["1", "As calculated"], ["2", "2 bars in one"], ["4", "4 bars in one"]], String(view.join ?? 1), (v) => change("join", Number(v)))),
        can.limit != null && field("Strongest colour from", numeric(+can.limit.toPrecision(4), "Strongest colour from", (v) => { change("limit", v > 0 ? v : undefined); fillPanel(); })),
        can.size && field("Size of dots and lines", select([["0.6", "Small"], ["1", "Normal"], ["1.6", "Large"]], String(view.size ?? 1), (v) => change("size", Number(v)))),
        field("Text", select([["1", "Normal"], ["1.2", "Large"], ["1.45", "Largest"]], String(view.text), (v) => { view.text = Number(v); dress(figure, view); draw(); })),
        can.dots != null && check("A dot at every value", can.dots, (on) => change("dots", on)),
        can.values && check("Numbers in the chart", view.values ?? can.values !== "off", (on) => change("values", on)),
        zooms && made.axes.x?.kind !== "sheet" && check("Grid lines", view.grid, (on) => change("grid", on)),
        keys.length > 0 && check("Legend", !legend.hidden, (on) => (legend.hidden = !on))),
      notesForm(made, view.notes, (notes) => {
        view.notes = notes;
        onNotes?.(notes);
        draw();
        fillPanel();
        panel.querySelector(".notes input")?.focus();
      }),
      h("div", { class: "row wide-row" },
        button("Use these colours and text for all charts", () => { localStorage.setItem("chart-look", JSON.stringify({ colors: view.colors, palette: view.palette, text: view.text, grid: view.grid })); toast("Saved. New charts will look like this one."); }, "text"),
        button("Back to the standard look", () => {
          localStorage.removeItem("chart-look");
          for (const key of ["x", "y", "logX", "logY", "xLabel", "yLabel", "order", "first", "form", "join", "limit", "size", "dots", "values", "title", "points", "said"]) view[key] = plot.start[key];
          clearTimeout(waiting);
          asked++;
          Object.assign(view, { colors: {}, palette: "", text: 1, grid: true, pins: [], hidden: new Set() });
          keys.forEach((k, i) => (k.lastChild.textContent = first[i]));
          if (legend) legend.hidden = false;
          if (Object.keys(own).length) onLooks?.(own = {});
          showKeys();
          dress(figure, view);
          draw();
          fillPanel();
        }, "text")),
      h("div", { class: "wide-row" }, fold("Mouse, touch and keys", h("div", { class: "pair" }, uses(MOUSE), uses(KEYS)))),
    ].filter(Boolean));
  }
  plot.redraw = draw;
  draw();
  box.keep = keep && (() => keep(finding()));
  return box;
}
