// Charts as plain SVG. Every chart has the same tools: its numbers as a table, copy, PNG and "keep".
import { button, copyTable, h, num, s, save, table, toast } from "./core.js";

const W = 640;

function scale(low, high, from, to) {
  const span = high - low || 1;
  return (v) => from + ((v - low) / span) * (to - from);
}
function ticks(low, high, count = 5) {
  if (!(high > low)) return [low];
  const raw = (high - low) / count;
  const base = 10 ** Math.floor(Math.log10(raw));
  const step = base * [1, 2, 2.5, 5, 10].find((m) => m * base >= raw);
  const out = [];
  for (let v = Math.ceil(low / step - 1e-9) * step; v <= high + step * 1e-6; v += step) out.push(Math.abs(v) < step / 1e6 ? 0 : v);
  return out;
}
const short = (v) => (Math.abs(v) >= 10000 ? v.toLocaleString("en-US", { notation: "compact", maximumFractionDigits: 1 }) : num(+v.toPrecision(6), 6));
const clip = (text, length) => (text.length > length ? text.slice(0, length - 1) + "…" : text);

/** Wraps a drawing with its title, tooltip, table view and tools. `data` = {columns, rows}. */
export function chart({ title, svg, data, legend, keep, note, tableFirst = false }) {
  const tip = h("div", { class: "tip", hidden: true });
  const view = h("div", null, legend, h("div", { class: "sideways" }, svg), tip);
  const numbers = table(data.columns, data.rows, { label: `Numbers behind ${title}` });
  const figure = h("figure", { class: "chart", "aria-label": title }, view, numbers);
  numbers.hidden = !tableFirst;
  view.hidden = tableFirst;
  const show = (event) => {
    const mark = event.target.closest?.("[data-tip]");
    tip.hidden = !mark;
    if (!mark) return;
    tip.textContent = mark.dataset.tip;
    const [box, at] = [figure.getBoundingClientRect(), mark.getBoundingClientRect()];
    const left = at.left - box.left + at.width / 2 - tip.offsetWidth / 2;
    tip.style.left = `${Math.max(0, Math.min(left, box.width - tip.offsetWidth))}px`;
    tip.style.top = `${Math.max(0, at.top - box.top - tip.offsetHeight - 6)}px`;
  };
  // On the box, not on the drawing: a drawing that listens for focus becomes a stop of its own for the Tab key.
  for (const kind of ["pointerover", "focusin"]) view.addEventListener(kind, show);
  for (const kind of ["pointerleave", "focusout"]) view.addEventListener(kind, () => (tip.hidden = true));
  const toggle = button(tableFirst ? "Chart" : "Table", () => {
    numbers.hidden = !numbers.hidden;
    view.hidden = !view.hidden;
    toggle.textContent = view.hidden ? "Chart" : "Table";
  }, "text");
  const tools = h("div", { class: "tools" }, toggle,
    button("Copy", () => copyTable(data.columns, data.rows), "text"),
    button("Image", () => png(svg, legend, title), "text"),
    keep && button("Add to report", () => keep({ image: picture(svg, legend), ...data }), "text"));
  return h("div", { class: "form" }, figure, note && h("p", null, h("small", null, note)), tools);
}

/** A self-contained copy of the drawing in light colours, for slides, documents and the report. */
export function picture(svg, legend) {
  const stage = h("div", { "data-theme": "light", class: "plot", style: { position: "absolute", left: "-9999px", width: `${W}px` } });
  const copy = svg.cloneNode(true);
  stage.append(copy);
  document.body.append(stage);
  const inkOf = getComputedStyle(stage);
  const names = legend ? [...legend.querySelectorAll("[data-series]")] : [];
  for (const node of copy.querySelectorAll("*")) {
    const look = getComputedStyle(node);
    for (const key of ["fill", "stroke", "stroke-width", "stroke-dasharray", "fill-opacity", "font-size", "font-family", "text-anchor"]) {
      node.setAttribute(key, look.getPropertyValue(key));
    }
    for (const extra of ["class", "style", "data-tip", "tabindex", "role"]) node.removeAttribute(extra);
  }
  const height = copy.viewBox.baseVal.height;
  const top = names.length ? 24 : 0;
  copy.setAttribute("viewBox", `0 ${-top} ${W} ${height + top}`);
  copy.setAttribute("width", W);
  copy.setAttribute("height", height + top);
  let x = 8;
  for (const name of names) {
    const color = inkOf.getPropertyValue(name.dataset.series);
    copy.append(s("circle", { cx: x + 4, cy: -10, r: 4, fill: color }), s("text", { x: x + 13, y: -6, fill: "#152024", "font-size": 12, "font-family": "sans-serif" }, name.textContent));
    x += 30 + name.textContent.length * 7;
  }
  copy.prepend(s("rect", { x: 0, y: -top, width: W, height: height + top, fill: "#ffffff" }));
  stage.remove();
  return new XMLSerializer().serializeToString(copy);
}
async function png(svg, legend, title) {
  const source = URL.createObjectURL(new Blob([picture(svg, legend)], { type: "image/svg+xml" }));
  const image = new Image();
  image.src = source;
  await image.decode();
  const canvas = h("canvas", { width: image.width * 2, height: image.height * 2 });
  canvas.getContext("2d").drawImage(image, 0, 0, canvas.width, canvas.height);
  URL.revokeObjectURL(source);
  canvas.toBlob((b) => {
    save(b, `${title.replace(/[^\w -]+/g, "").trim() || "chart"}.png`);
    toast("Image saved to your downloads.");
  });
}

const drawing = (height, title, ...marks) => s("svg", { class: "plot", viewBox: `0 0 ${W} ${height}`, role: "group", "aria-label": title }, marks);
const color = (n) => ({ fill: `var(${n})` });
const mark = (tip) => ({ class: "hit", "data-tip": tip, tabindex: 0, role: "img", "aria-label": tip.replaceAll("\n", ", ") });
export const legendOf = (pairs) => h("div", { class: "legend" }, pairs.map(([name, tone]) =>
  h("span", { "data-series": tone }, h("span", { class: "dot", style: { background: `var(${tone})` } }), name)));

function barPath(x, y, width, height, side) {
  // Rounded at the end of the bar, square at the baseline.
  const r = Math.min(4, width / 2, height / 2);
  if (side === "right") return `M${x},${y}h${width - r}a${r},${r} 0 0 1 ${r},${r}v${height - 2 * r}a${r},${r} 0 0 1 ${-r},${r}h${r - width}z`;
  if (side === "left") return `M${x + width},${y}h${r - width}a${r},${r} 0 0 0 ${-r},${r}v${height - 2 * r}a${r},${r} 0 0 0 ${r},${r}h${width - r}z`;
  return `M${x},${y + height}v${r - height}a${r},${r} 0 0 1 ${r},${-r}h${width - 2 * r}a${r},${r} 0 0 1 ${r},${r}v${height - r}z`;
}

/** Whole bars cut into shares, one per row. rows: [{label, total, parts: [{label, value, tone}]}]. */
export function shares(title, rows) {
  const left = Math.min(200, 16 + Math.max(...rows.map((r) => Math.min(r.label.length, 26))) * 6.8), step = 46;
  return drawing(rows.length * step, title, rows.map((r, i) => {
    let at = left;
    const y = i * step + 4;
    return [s("text", { x: left - 8, y: y + 17, "text-anchor": "end" }, clip(r.label, 26)), r.parts.filter((p) => p.value > 0).map((p) => {
      const width = (p.value / r.total) * (W - left - 8), x = at;
      at += width;
      const words = `${short(p.value)} (${p.value < r.total && p.value / r.total > 0.995 ? "over 99" : p.value / r.total < 0.005 ? "under 1" : Math.round((100 * p.value) / r.total)}%)`;
      return s("g", mark(`${r.label}: ${p.label}\n${num(p.value)} of ${num(r.total)} rows`), s("rect", { x, y, width: Math.max(1.5, width - 1.5), height: 24, style: color(p.tone) }),
        width > words.length * 6.6 && s("text", { class: "value", x, y: y + 38 }, words));
    })];
  }));
}

/** Horizontal bars. rows: [{label, value, tip, tone}]. Negative values go left of zero. */
export function bars(title, rows, { format = (v) => num(v) } = {}) {
  const longest = Math.max(...rows.map((r) => Math.min(String(r.label).length, 26)));
  const left = Math.min(200, 16 + longest * 6.8), step = 28;
  const ends = rows.map((r) => r.value).filter((v) => v != null);
  const low = Math.min(0, ...ends), high = Math.max(0, ...ends);
  const x = scale(low, high, left + (low < 0 ? 62 : 0), W - 74);
  const height = rows.length * step + 8;
  return drawing(height, title,
    rows.map((r, i) => {
      const y = i * step + 6, size = Math.abs(x(r.value ?? 0) - x(0));
      const end = Math.max(x(r.value ?? 0), x(0));
      return s("g", mark(`${r.label}\n${r.tip ?? format(r.value)}`),
        s("rect", { x: 0, y: y - 4, width: W, height: step, fill: "transparent" }),
        s("text", { x: left - 8, y: y + 13, "text-anchor": "end" }, clip(String(r.label), 26)),
        size > 0 && s("path", { d: barPath(Math.min(x(0), x(r.value)), y, Math.max(size, 1), 18, r.value < 0 ? "left" : "right"), style: color(r.tone ?? (r.value < 0 ? "--c2" : "--c1")) }),
        s("text", { class: "value", x: r.value < 0 ? x(r.value) - 6 : end + 6, y: y + 13, "text-anchor": r.value < 0 ? "end" : "start" }, r.value == null ? "–" : format(r.value)));
    }),
    s("path", { class: "axis", d: `M${x(0)},0V${height}` }));
}

function frame(xs, ys, height, labels) {
  // Axes, grid and scales for charts with two numeric axes.
  const x = scale(xs[0], xs[1], 58, W - 16), y = scale(ys[0], ys[1], height - 44, 24);
  const parts = [
    ticks(...ys).map((t) => [s("path", { class: "grid", d: `M58,${y(t)}H${W - 16}` }), s("text", { x: 51, y: y(t) + 4, "text-anchor": "end" }, short(t))]),
    (labels.xTicks ?? ticks(...xs, 6).map((t) => [t, short(t)])).map(([t, text]) => s("text", { x: x(t), y: height - 27, "text-anchor": x(t) + String(text).length * 3.4 > W ? "end" : "middle" }, text)),
    s("path", { class: "axis", d: `M58,${height - 44}H${W - 16}` }),
    s("text", { x: (58 + W - 16) / 2, y: height - 8, "text-anchor": "middle" }, labels.x),
    s("text", { x: 4, y: 9 }, labels.y),
  ].flat(3);
  return { x, y, parts };
}
export const padded = (values, share = 0.04) => {
  let low = Infinity, high = -Infinity;
  for (const v of values) {
    if (v < low) low = v;
    if (v > high) high = v;
  }
  const gap = (high - low || Math.abs(high) || 1) * share;
  return [low - gap, high + gap];
};

/** points: [{x, y, tone, tip}] */
export function scatterPlot(title, points, labels, { diagonal, zero } = {}) {
  const height = 330;
  const ys = points.map((p) => p.y);
  const both = diagonal ? padded([...points.map((p) => p.x), ...ys]) : null;
  const { x, y, parts } = frame(both ?? padded(points.map((p) => p.x)), both ?? padded(zero ? [...ys, 0] : ys), height, labels);
  const few = points.length <= 60;
  return drawing(height, title, parts,
    diagonal && s("path", { class: "ref", d: `M${x(both[0])},${y(both[0])}L${x(both[1])},${y(both[1])}` }),
    zero && s("path", { class: "ref", d: `M58,${y(0)}H${W - 16}` }),
    points.map((p) => s("circle", {
      ...(few ? mark(p.tip ?? `${num(p.x)}, ${num(p.y)}`) : { "data-tip": p.tip ?? `${num(p.x)}, ${num(p.y)}` }),
      cx: x(p.x), cy: y(p.y), r: few ? 5 : 3.5, style: { ...color(p.tone ?? "--c1"), stroke: "var(--bg)" }, "stroke-width": few ? 2 : 0.7, "fill-opacity": few ? 1 : 0.75,
    })));
}

/** One line through ordered labels, such as months. points: [{label, value, tip}]. `range` fixes the vertical axis. */
export function line(title, points, labels, range) {
  const height = 300, usable = points.filter((p) => p.value != null);
  const every = Math.ceil(points.length / 7);
  const xTicks = points.map((p, i) => [i, p.label]).filter((_, i) => i % every === 0);
  const values = usable.map((p) => p.value);
  const ys = range ?? padded(values, 0.08);
  if (!range && Math.min(...values) >= 0 && ys[0] < (ys[1] - ys[0]) * 0.6) ys[0] = 0;
  const { x, y, parts } = frame([0, Math.max(points.length - 1, 1)], ys, height, { ...labels, xTicks });
  let path = "", pen = "M";
  points.forEach((p, i) => {
    if (p.value == null) pen = "M";
    else {
      path += `${pen}${x(i)},${y(p.value)}`;
      pen = "L";
    }
  });
  return drawing(height, title, parts,
    s("path", { d: path, fill: "none", style: { stroke: "var(--c1)" }, "stroke-width": 2, "stroke-linejoin": "round" }),
    points.map((p, i) => p.value != null && s("g", mark(`${p.label}\n${p.tip ?? num(p.value)}`),
      s("circle", { cx: x(i), cy: y(p.value), r: 12, fill: "transparent" }),
      points.length <= 40 && s("circle", { cx: x(i), cy: y(p.value), r: 4, style: { ...color("--c1"), stroke: "var(--bg)" }, "stroke-width": 2 }))));
}

/** A curve through numeric points. For ROC and calibration: from 0 to 1 with a dashed diagonal. With `ends` = {xs, ys}: those axes, no diagonal. */
export function curve(title, points, labels, ends) {
  const height = 320;
  const { x, y, parts } = frame(ends?.xs ?? [0, 1], ends?.ys ?? [0, 1], height, labels);
  return drawing(height, title, parts,
    !ends && s("path", { class: "ref", d: `M${x(0)},${y(0)}L${x(1)},${y(1)}` }),
    s("path", { d: points.map((p, i) => `${i ? "L" : "M"}${x(p.x)},${y(p.y)}`).join(""), fill: "none", style: { stroke: "var(--c1)" }, "stroke-width": 2 }),
    points.map((p) => s("circle", { ...(points.length <= 20 ? mark(p.tip) : { "data-tip": p.tip }), cx: x(p.x), cy: y(p.y), r: points.length <= 20 ? 4 : 5, ...(points.length <= 20 ? { style: color("--c1") } : { fill: "transparent" }) })));
}

/** Several lines over the same axis. series: [{name, tone, points: [{x, y}]}]. `at` = {x, text} marks one place. */
export function lines(title, series, labels, at) {
  const height = 320, all = series.flatMap((one) => one.points);
  const xs = [Math.min(...all.map((p) => p.x)), Math.max(...all.map((p) => p.x))];
  const { x, y, parts } = frame(xs, padded(all.map((p) => p.y)), height, labels);
  const few = all.length <= 60;
  return drawing(height, title, parts,
    at && [s("path", { class: "ref", d: `M${x(at.x)},24V${height - 44}` }), s("text", { x: x(at.x) + (x(at.x) > W / 2 ? -6 : 6), y: 34, "text-anchor": x(at.x) > W / 2 ? "end" : "start" }, at.text)],
    series.map((one) => [
      s("path", { d: one.points.map((p, i) => `${i ? "L" : "M"}${x(p.x)},${y(p.y)}`).join(""), fill: "none", style: { stroke: `var(${one.tone})` }, "stroke-width": 2, "stroke-linejoin": "round" }),
      one.points.map((p) => s("circle", { ...(few ? mark(`${one.name}\n${p.tip}`) : { "data-tip": `${one.name}\n${p.tip}` }), cx: x(p.x), cy: y(p.y), r: few ? 3 : 5, ...(few ? { style: color(one.tone) } : { fill: "transparent" }) })),
    ]));
}

/** With `from`, the bars from that value on get the second colour. */
export function histogram(title, { edges, counts }, name, small = false, from = Infinity) {
  const height = small ? 34 : 250, dated = typeof edges[0] === "string";
  const top = Math.max(...counts, 1);
  if (small) {
    const wide = 120 / counts.length;
    return s("svg", { class: "plot", viewBox: "0 0 120 34", style: { width: "120px" }, "aria-hidden": "true" },
      counts.map((c, i) => c > 0 && s("rect", { x: i * wide + 0.5, y: 33 - (c / top) * 32, width: Math.max(wide - 1, 0.6), height: Math.max((c / top) * 32, 1), style: color("--c1") })));
  }
  const n = counts.length, at = dated ? null : [edges[0], edges[n]];
  const xTicks = dated ? edges.map((e, i) => [i, e]).filter((_, i) => i % Math.ceil(n / 5) === 0) : null;
  const { x, y, parts } = frame(at ?? [0, n], [0, top], height, { x: name, y: "Rows", xTicks });
  return drawing(height, title, parts, counts.map((c, i) => {
    const [a, b] = dated ? [x(i), x(i + 1)] : [x(edges[i]), x(edges[i + 1])];
    const span = dated ? `${edges[i]} to ${edges[i + 1]}` : `${num(edges[i])} to ${num(edges[i + 1])}`;
    return c > 0 && s("path", { ...mark(`${span}\n${num(c)} rows`), d: barPath(a + 1, y(c), Math.max(b - a - 2, 1), y(0) - y(c), "up"), style: color(edges[i] >= from ? "--c2" : "--c1") });
  }));
}

/** Estimates with their 95% ranges, and a dashed line at "no difference". rows: [{label, estimate, interval, tip}] */
export function intervals(title, rows, { zero = 0, label = "" } = {}) {
  const step = 30, height = rows.length * step + 44;
  const longest = Math.max(...rows.map((r) => Math.min(r.label.length, 30)));
  const left = 16 + longest * 6.8;
  const [low, high] = padded([zero, ...rows.flatMap((r) => r.interval ?? [r.estimate])], 0.06);
  const x = scale(low, high, left, W - 20);
  return drawing(height, title,
    ticks(low, high, 5).map((t) => [s("path", { class: "grid", d: `M${x(t)},0V${height - 42}` }), s("text", { x: x(t), y: height - 26, "text-anchor": "middle" }, short(t))]),
    s("path", { class: "ref", d: `M${x(zero)},0V${height - 42}` }),
    rows.map((r, i) => {
      const y = i * step + 15;
      return s("g", mark(`${r.label}\n${r.tip}`),
        s("rect", { x: 0, y: y - 15, width: W, height: step, fill: "transparent" }),
        s("text", { x: left - 10, y: y + 4, "text-anchor": "end" }, clip(r.label, 30)),
        r.interval && s("path", { d: `M${x(r.interval[0])},${y}H${x(r.interval[1])}`, style: { stroke: "var(--c1)" }, "stroke-width": 2 }),
        s("circle", { cx: x(r.estimate), cy: y, r: 5, style: { ...color("--c1"), stroke: "var(--bg)" }, "stroke-width": 2 }));
    }),
    s("text", { x: (left + W - 20) / 2, y: height - 6, "text-anchor": "middle" }, label));
}

/** A small estimate with its range for a table cell. All cells of a column share `ends` = [low, high]. */
export function rangeMark(estimate, interval, ends) {
  const x = scale(Math.min(0, ends[0]), Math.max(0, ends[1]), 6, 114);
  return s("svg", { class: "plot", viewBox: "0 0 120 18", style: { width: "120px" }, "aria-hidden": "true" },
    s("path", { class: "ref", d: `M${x(0)},0V18` }),
    s("path", { d: `M${x(interval[0])},9H${x(interval[1])}`, style: { stroke: "var(--c1)" }, "stroke-width": 2 }),
    s("circle", { cx: x(estimate), cy: 9, r: 4, style: color("--c1") }));
}

/**
 * Lines over ordered times, with shaded ranges. `times` are the labels of the horizontal axis.
 * lines: [{name, tone, points: [[place, value]], dashed}]; bands: [{points: [[place, low, high]]}]; marks: places of
 * dashed vertical lines, as [place, text]. A place is a position in `times`.
 */
export function timeline(title, { times, lines, bands = [], marks = [] }, labels, { zero = false } = {}) {
  const height = 300, all = [...lines.flatMap((l) => l.points.map((p) => p[1])), ...bands.flatMap((b) => b.points.flatMap((p) => [p[1], p[2]]))].filter((v) => v != null);
  const ys = padded(zero ? [0, ...all] : all, 0.08);
  if (all.length && Math.min(...all) >= 0 && ys[0] < (ys[1] - ys[0]) * 0.6) ys[0] = 0;
  const every = Math.ceil(times.length / 7), xTicks = times.map((t, i) => [i, t]).filter((_, i) => i % every === 0);
  const { x, y, parts } = frame([0, Math.max(times.length - 1, 1)], ys, height, { ...labels, xTicks });
  const path = (points) => {
    let d = "", last = null;
    for (const [i, v] of points) {
      if (v != null) d += `${last === i - 1 ? "L" : "M"}${x(i)},${y(v)}`;
      last = v == null ? null : i;
    }
    return d;
  };
  const alone = (points) => points.filter(([i, v], n) => v != null && !(points[n - 1]?.[0] === i - 1 && points[n - 1][1] != null) && !(points[n + 1]?.[0] === i + 1 && points[n + 1][1] != null));
  const tips = times.map((t) => [t]);
  for (const l of lines) for (const [i, v] of l.points) if (v != null) tips[i].push(`${l.name} ${num(v)}`);
  for (const b of bands) for (const [i, low, high] of b.points) if (low != null) tips[i].push(`range ${num(low)} to ${num(high)}`);
  const wide = (W - 74) / Math.max(times.length - 1, 1);
  return drawing(height, title, parts,
    bands.map((b) => {
      const known = b.points.filter((p) => p[1] != null);
      if (!known.length) return null;
      const edge = known.length === 1 ? 4 : 0; // one period alone still needs a visible range
      return s("path", { d: `M${known.map(([i, , high]) => `${x(i) - edge},${y(high)}`).join("L")}${edge ? `h${2 * edge}` : ""}L${known.toReversed().map(([i, low]) => `${x(i) + edge},${y(low)}`).join("L")}${edge ? `h${-2 * edge}` : ""}z`, style: color(b.tone ?? "--c1"), "fill-opacity": 0.18 });
    }),
    marks.map(([i, text]) => [s("path", { class: "ref", d: `M${x(i)},24V${height - 44}` }), text && s("text", { x: x(i) + 4, y: 34 }, text)]),
    lines.map((l) => [
      s("path", { d: path(l.points), fill: "none", style: { stroke: `var(${l.tone})` }, "stroke-width": 2, "stroke-linejoin": "round", ...(l.dashed ? { "stroke-dasharray": "5 4" } : {}) }),
      alone(l.points).map(([i, v]) => s("circle", { cx: x(i), cy: y(v), r: 3.5, style: color(l.tone) })),
    ]),
    tips.map((words, i) => words.length > 1 && s("rect", { ...(times.length <= 60 ? mark(words.join("\n")) : { "data-tip": words.join("\n") }), x: x(i) - wide / 2, y: 24, width: wide, height: height - 68, fill: "transparent" })));
}

/** Thin upright bars around zero, such as correlations per lag, with dashed lines at what chance alone can give. */
export function spikes(title, rows, limit, labels) {
  const height = 260, top = Math.max(1, ...rows.map((r) => Math.abs(r.value))), n = rows.length;
  const low = Math.min(-0.25, -limit * 1.3, ...rows.map((r) => r.value * 1.08));
  const { x, y, parts } = frame([0, n + 1], [low, top], height, { ...labels, xTicks: ticks(0, n, 8).filter((t) => t > 0 && t <= n && Number.isInteger(t)).map((t) => [t, String(t)]) });
  const wide = Math.max(2, Math.min(14, ((W - 74) / (n + 1)) * 0.6));
  return drawing(height, title, parts,
    [limit, -limit].map((v) => s("path", { class: "ref", d: `M58,${y(v)}H${W - 16}` })),
    s("path", { class: "axis", d: `M58,${y(0)}H${W - 16}` }),
    rows.map((r) => s("rect", { ...(n <= 60 ? mark(r.tip) : { "data-tip": r.tip }), x: x(r.lag) - wide / 2, y: Math.min(y(0), y(r.value)), width: wide, height: Math.max(Math.abs(y(r.value) - y(0)), 1), style: color("--c1"), "fill-opacity": Math.abs(r.value) > limit ? 1 : 0.45 })));
}

/** The lines of a cluster tree. `place` turns a place in the order into a position, `depth` a height into the other one. */
const branches = (tree, place, depth, across) => s("path", { class: "tree", d: tree.map(({ at, height }) =>
  at.map((a, i) => `${i ? "L" : "M"}${across ? `${place(a)},${depth(height[i])}` : `${depth(height[i])},${place(a)}`}`).join("")).join("") });

/** A clustermap: blue above zero, orange below, stronger colour for larger values. A missing value is a small cross. */
export function heatmap(title, { rows, columns, values, row_tree: rowTree, column_tree: columnTree }, { limit, tip, scaleLabel, digits = 2, rowLabels = true, lowest = -limit }) {
  const longest = (names, most) => Math.min(most, Math.max(...names.map((n) => String(n).length)));
  const left = (rowTree.length ? 46 : 0) + (rowLabels ? longest(rows, 24) * 6.8 + 12 : 8), top = columnTree.length ? 44 : 6;
  const wide = Math.min(72, (W - left - 4) / columns.length), high = rowLabels ? Math.max(15, Math.min(26, wide)) : Math.max(2.5, Math.min(14, 420 / rows.length));
  const bottom = top + rows.length * high, right = left + columns.length * wide, gap = high > 8 ? 1 : 0;
  const steep = wide < 20, foot = longest(columns, 24) * (steep ? 6.2 : 4.9) + 18, height = bottom + foot + 34;
  const x = (j) => left + (j + 0.5) * wide, y = (i) => top + (i + 0.5) * high;
  const cell = (v, more) => s("rect", { ...more, style: { fill: v < 0 ? "var(--c2)" : "var(--c1)", "fill-opacity": `calc(${Math.min(1, Math.abs(v) / (limit || 1)).toFixed(3)} * var(--heat))` } });
  const written = rowLabels && wide >= 34, scaleAt = (k) => left + k * 16;
  const steps = Array.from({ length: 9 }, (_, k) => lowest + (k * (limit - lowest)) / 8);
  return drawing(height, title,
    rowTree.length > 0 && branches(rowTree, y, (d) => 40 - d * 36, false),
    columnTree.length > 0 && branches(columnTree, x, (d) => 38 - d * 34, true),
    s("rect", { class: "empty", x: left, y: top, width: right - left, height: bottom - top }),
    values.map((row, i) => [
      rowLabels && s("text", { x: left - 6, y: y(i) + 4, "text-anchor": "end" }, clip(String(rows[i]), 24)),
      row.map((v, j) => {
        const place = { x: left + j * wide + gap / 2, y: top + i * high + gap / 2, width: wide - gap, height: high - gap, "data-tip": tip(i, j) };
        return v == null ? [s("rect", { ...place, class: "empty" }), s("text", { x: x(j), y: y(i) + 4, "text-anchor": "middle" }, "×")]
          : [cell(v, place), written && s("text", { class: "value under", x: x(j), y: y(i) + 4, "text-anchor": "middle" }, v.toFixed(digits).replace(/^-(0\.?0*)$/, "$1"))];
      }),
    ]),
    columns.map((name, j) => s("text", { "text-anchor": "end", transform: `translate(${x(j) + 4},${bottom + 12}) rotate(${steep ? -90 : -45})`, class: steep ? "tight" : "" }, clip(String(name), 24))),
    s("rect", { class: "empty", x: scaleAt(0), y: height - 28, width: 9 * 16, height: 10 }),
    steps.map((v, k) => cell(v, { x: scaleAt(k), y: height - 28, width: 16, height: 10 })),
    s("text", { x: scaleAt(0), y: height - 5 }, num(lowest, 2)), s("text", { x: scaleAt(9), y: height - 5, "text-anchor": "end" }, num(limit, 2)),
    s("text", { x: scaleAt(9) + 12, y: height - 19 }, scaleLabel));
}

/** One line of dots per column, a dot per row of data. lanes: [{label, points: [{x, tone, tip}]}] */
export function swarm(title, lanes, label, { zero = true } = {}) {
  const step = 32, height = lanes.length * step + 46, left = 16 + Math.max(...lanes.map((l) => Math.min(l.label.length, 24))) * 6.8;
  const [low, high] = padded([...(zero ? [0] : []), ...lanes.flatMap((l) => l.points.map((p) => p.x))]);
  const x = scale(low, high, left, W - 12);
  return drawing(height, title,
    ticks(low, high, 5).map((t) => [s("path", { class: "grid", d: `M${x(t)},0V${height - 42}` }), s("text", { x: x(t), y: height - 26, "text-anchor": "middle" }, short(t))]),
    zero && s("path", { class: "axis", d: `M${x(0)},0V${height - 42}` }),
    lanes.map((lane, i) => {
      const middle = i * step + step / 2, stacks = new Map();
      for (const p of lane.points) {
        const bin = Math.round(x(p.x) / 4);
        stacks.set(bin, [...(stacks.get(bin) ?? []), p]);
      }
      const tallest = Math.max(...[...stacks.values()].map((b) => b.length)), space = Math.min(4, (step - 8) / tallest);
      return [
        s("text", { x: left - 8, y: middle + 4, "text-anchor": "end" }, clip(lane.label, 24)),
        [...stacks.values()].flatMap((bin) => bin.map((p, k) => s("circle", { "data-tip": p.tip, cx: x(p.x), cy: middle + (k % 2 ? 1 : -1) * Math.ceil(k / 2) * space, r: 2.6, style: color(p.tone) }))),
      ];
    }),
    s("text", { x: (left + W - 12) / 2, y: height - 6, "text-anchor": "middle" }, label));
}

/** A share as a small bar for a table cell. */
export const shareMark = (share) => s("svg", { class: "plot", viewBox: "0 0 60 12", style: { width: "60px" }, "aria-hidden": "true" },
  s("rect", { x: 0, y: 2, width: Math.max(share > 0 ? 1 : 0, 60 * Math.min(1, share)), height: 8, rx: 2, style: color("--c1") }));
