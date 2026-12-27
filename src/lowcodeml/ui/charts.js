// What the charts look like. Each function here makes one kind of chart from its numbers and a `view`: the part
// that is shown, colours, order and so on. chart-view.js changes the view on mouse, keys and forms and draws again.
import { h, num, pct, s } from "./core.js";
import { apart, axis, color, ink, moments, momentTicks, padded, placeTicks, plot, short, ticks } from "./chart-plot.js";

export { moments, padded } from "./chart-plot.js";
export { chart } from "./chart-view.js";
export { picture } from "./chart-file.js";

export const clip = (text, length) => (text.length > length ? text.slice(0, length - 1) + "…" : text);
export const longest = (names, most) => Math.min(most, Math.max(0, ...names.map((n) => String(n).length)));
export const seen = (view, tone) => !view.hidden?.has(tone);
export const LETTER = 6.8; // about the width of one letter
let serial = 0;
/** Marks that must not leave a box, [left, top, right, bottom]. */
export function inside([left, top, right, bottom], ...marks) {
  const id = `clip-${Date.now().toString(36)}-${++serial}`; // several charts can end up in one report
  return [s("clipPath", { id }, s("rect", { x: left, y: top, width: Math.max(0, right - left), height: Math.max(0, bottom - top) })), s("g", { "clip-path": `url(#${id})` }, marks)];
}

/** The names of the colours in a chart, as a legend. Each name hides and shows its part of the chart. */
export const legendOf = (pairs) => h("div", { class: "legend" }, pairs.map(([name, tone, how]) =>
  h("button", { type: "button", class: "key", "data-series": tone, "aria-pressed": "true", title: "Click to hide or show. Double-click to show only this one." }, how == null ? h("span", { class: "dot", style: { background: ink(tone) } }) : sign(tone, how), h("span", null, name))));
/** What tells a line or a point apart besides its colour: dashes, or a shape. */
const sign = (tone, how) => s("svg", { class: "sign", viewBox: "0 0 24 12", "aria-hidden": "true" }, typeof how === "number" ? symbol(12, 6, 4.5, how, { style: color(tone) }) : s("path", { d: "M1,6H23", fill: "none", style: { stroke: ink(tone) }, "stroke-width": 2.5, "stroke-dasharray": how || null }));
/** A point as a circle, a triangle or a square of about the same area. */
const symbol = (cx, cy, r, shape, more) => (!shape ? s("circle", { cx, cy, r, ...more })
  : s("path", { d: shape === 1 ? `M${cx},${cy - 1.3 * r}L${cx + 1.2 * r},${cy + 0.8 * r}H${cx - 1.2 * r}z` : `M${cx - 0.88 * r},${cy - 0.88 * r}h${1.76 * r}v${1.76 * r}h${-1.76 * r}z`, ...more }));
export const DASHES = ["", "7 4", "2 3"];

function barPath(x, y, width, height, side) {
  // Rounded at the end of the bar, square at the baseline.
  const r = Math.max(0, Math.min(4, width / 2, height / 2));
  if (side === "right") return `M${x},${y}h${width - r}a${r},${r} 0 0 1 ${r},${r}v${height - 2 * r}a${r},${r} 0 0 1 ${-r},${r}h${r - width}z`;
  if (side === "left") return `M${x + width},${y}h${r - width}a${r},${r} 0 0 0 ${-r},${r}v${height - 2 * r}a${r},${r} 0 0 0 ${r},${r}h${width - r}z`;
  if (side === "down") return `M${x},${y}v${height - r}a${r},${r} 0 0 0 ${r},${r}h${width - 2 * r}a${r},${r} 0 0 0 ${r},${-r}v${r - height}z`;
  return `M${x},${y + height}v${r - height}a${r},${r} 0 0 1 ${r},${-r}h${width - 2 * r}a${r},${r} 0 0 1 ${r},${r}v${height - r}z`;
}

/** Lines the reader added at a value of their own. */
export const references = (view, { x, y }, [left, top, right, bottom]) => (view.refs ?? []).map((r) => {
  const at = r.axis === "x" ? x : y;
  if (!at || !(r.value >= at.low && r.value <= at.high)) return null;
  const p = at(r.value), words = r.text || short(r.value);
  return r.axis === "x"
    ? [s("path", { class: "mine", d: `M${p},${top}V${bottom}` }), s("text", { class: "value halo", x: p + (p > (left + right) / 2 ? -5 : 5), y: top + 11, "text-anchor": p > (left + right) / 2 ? "end" : "start" }, words)]
    : [s("path", { class: "mine", d: `M${left},${p}H${right}` }), s("text", { class: "value halo", x: right - 4, y: p > top + 18 ? p - 5 : p + 14, "text-anchor": "end" }, words)];
});

/**
 * Axes, grid and scales for charts with two axes. `xs` and `ys` are the whole range of each axis. `names` are the words
 * along the horizontal axis when it counts places. `least` = {x, y}: the smallest value, when it is above zero, so that
 * the axis can be logarithmic. With `labels.dates` the horizontal values are moments in milliseconds.
 */
export function frame(view, xs, ys, usual, labels, { names, least = {}, yOf } = {}) {
  const t = view.text ?? 1, wide = view.wide ?? 640, second = labels.dates || moments(names) ? 14 * t : 0, height = view.tall ?? usual + second;
  const box = [58 * t, 24 * t, wide - 16, height - 44 * t - second], [left, top, right, bottom] = box;
  const spread = (key, whole) => {
    if (!view[key === "x" ? "logX" : "logY"] || !(least[key] > 0)) return [whole, false];
    const most = whole[1], gap = (most / least[key]) ** 0.03;
    return [[least[key] / gap, most * gap], true];
  };
  const [allX, logX] = spread("x", xs), [allY, logY] = spread("y", ys);
  const x = axis(...(view.x ?? allX), left, right, logX), y = axis(...(view.y ?? (view.x && yOf && !logY ? yOf(view.x) : null) ?? allY), bottom, top, logY);
  Object.assign(x, { whole: allX, kind: names ? "place" : "number", names, dates: Boolean(labels.dates), canLog: least.x > 0, words: view.xLabel ?? labels.x });
  Object.assign(y, { whole: allY, kind: "number", canLog: least.y > 0, words: view.yLabel ?? labels.y });
  const many = Math.max(4, Math.round((right - left) / (92 * t)));
  const along = names ? placeTicks(names, x, t, wide - 2) : labels.dates ? momentTicks(x, t, wide - 2) : (!view.x && labels.xTicks) || ticks(x, many).map((v) => [v, short(v)]);
  const grid = view.grid !== false;
  const parts = [
    ticks(y, Math.max(4, Math.round((bottom - top) / 52))).map((v) => [grid && s("path", { class: "grid", d: `M${left},${y(v)}H${right}` }), s("text", { x: left - 7, y: y(v) + 4 * t, "text-anchor": "end" }, short(v))]),
    apart(along, x, t, wide - 2).map((one) => [s("text", { x: one.x + (one.text.length * LETTER * t) / 2, y: bottom + 17 * t, "text-anchor": "middle" }, one.text), one.below && s("text", { class: "when", x: one.belowAt, y: bottom + 31 * t }, one.below)]),
    s("path", { class: "axis", d: `M${left},${bottom}H${right}` }),
    s("text", { class: "name", x: (left + right) / 2, y: height - 8, "text-anchor": "middle" }, x.words),
    s("text", { class: "name", x: 4, y: 11 * t }, y.words),
  ];
  const within = (px, py) => px >= left - 1 && px <= right + 1 && py >= top - 1 && py <= bottom + 1;
  return { x, y, box, height, parts, within, t, most: references(view, { x, y }, box) };
}
/** The range of the values between two places, with some air. Charts of time use it to fill their height after a zoom. */
const airy = (values, zero) => {
  const ends = padded(zero ? [0, ...values] : values, 0.08);
  if (values.length && Math.min(...values) >= 0 && ends[0] < (ends[1] - ends[0]) * 0.6) ends[0] = 0;
  return ends;
};
const smallest = (values) => values.reduce((a, b) => Math.min(a, b), Infinity);

/** Whole bars cut into shares, one per row. rows: [{label, total, parts: [{label, value, tone}]}]. */
export const shares = (title, rows) => plot("Shares of 100%", title, (view) => {
  const t = view.text ?? 1, wide = view.wide ?? 640, left = Math.min(200, 16 + longest(rows.map((r) => r.label), 26) * LETTER) * t, step = 46 * t, targets = [];
  const marks = rows.map((r, i) => {
    let at = left;
    const y = i * step + 4;
    return [s("text", { x: left - 8, y: y + 17, "text-anchor": "end" }, clip(r.label, 26)), r.parts.filter((p) => p.value > 0 && seen(view, p.tone)).map((p, col) => {
      const width = (p.value / r.total) * (wide - left - 8), x = at;
      at += width;
      const words = `${short(p.value)} (${p.value < r.total && p.value / r.total > 0.995 ? "over 99" : p.value / r.total < 0.005 ? "under 1" : Math.round((100 * p.value) / r.total)}%)`;
      targets.push({ box: [x, y, Math.max(1.5, width - 1.5), 24], tip: `${r.label}: ${p.label}\n${num(p.value)} of ${num(r.total)} rows`, tone: p.tone, row: i, col });
      return [s("rect", { x, y, width: Math.max(1.5, width - 1.5), height: 24, style: color(p.tone) }), view.values !== false && width > words.length * 6.6 * t && s("text", { class: "value", x, y: y + 24 + 14 * t }, words)];
    })];
  });
  return { height: rows.length * step, marks, targets, axes: {}, can: { values: true } };
});

export const ORDERS = { down: (a, b) => (b.value ?? -Infinity) - (a.value ?? -Infinity), up: (a, b) => (a.value ?? Infinity) - (b.value ?? Infinity), name: (a, b) => String(a.label).localeCompare(String(b.label), undefined, { numeric: true }) };
/** Horizontal bars. rows: [{label, value, tip, tone}]. Negative values go left of zero. */
export const bars = (title, rows, { format = (v) => num(v) } = {}) => plot("Bars", title, (view) => {
  const t = view.text ?? 1, wide = view.wide ?? 640, toneOf = (r) => r.tone ?? (r.value < 0 ? "--c2" : "--c1");
  let list = rows.filter((r) => seen(view, toneOf(r)));
  if (ORDERS[view.order]) list = [...list].sort(ORDERS[view.order]);
  if (view.first) list = list.slice(0, view.first);
  const left = Math.min(200, 16 + longest(rows.map((r) => r.label), 26) * LETTER) * t, ends = rows.map((r) => r.value).filter((v) => v != null);
  const whole = [Math.min(0, ...ends), Math.max(0, ...ends)], cut = view.x ?? whole;
  const from = left + (whole[0] < 0 ? 62 * t : 0), to = wide - 74 * t, scaled = Boolean(view.x || view.xLabel || view.refs?.length);
  const foot = scaled ? 42 * t : 0, head = view.refs?.length ? 18 * t : 0, step = Math.max(view.tall ? (view.tall - foot - head - 8) / Math.max(list.length, 1) : 0, 28 * t), thick = Math.min(step - 10, 40), height = head + list.length * step + 8 + foot;
  const x = Object.assign(axis(...cut, from, to), { whole, kind: "number", words: view.xLabel ?? "" }), bottom = height - foot;
  const held = (v) => x(Math.max(cut[0], Math.min(cut[1], v))), base = held(0), box = [from, 0, to, bottom], targets = [];
  const marks = list.map((r, i) => {
    const y = head + i * step + (step - thick) / 2 + 1, end = held(r.value ?? 0), size = Math.abs(end - base), middle = y + thick / 2 + 4 * t;
    targets.push({ box: [0, head + i * step + 1, wide, step], at: [end, y + thick / 2], tip: `${r.label}\n${r.tip ?? format(r.value)}`, tone: toneOf(r), row: i, col: 0, pick: r.pick });
    return [s("text", { x: left - 8, y: middle, "text-anchor": "end" }, clip(String(r.label), 26)),
      size > 0 && s("path", { d: barPath(Math.min(base, end), y, Math.max(size, 1), thick, end < base ? "left" : "right"), style: color(toneOf(r)) }),
      view.values !== false && s("text", { class: "value", x: r.value < 0 ? end - 6 : Math.max(end, base) + 6, y: middle, "text-anchor": r.value < 0 ? "end" : "start" }, r.value == null ? "–" : format(r.value))];
  });
  return {
    height, marks: [
      scaled && [ticks(x, 5).map((v) => [view.grid !== false && s("path", { class: "grid", d: `M${x(v)},0V${bottom}` }), s("text", { x: x(v), y: bottom + 16 * t, "text-anchor": "middle" }, format(v))]), s("text", { class: "name", x: (from + to) / 2, y: height - 4, "text-anchor": "middle" }, x.words)],
      marks, s("path", { class: "axis", d: `M${base},0V${bottom}` }), references(view, { x }, box)],
    targets, box, axes: { x }, cut: cut[0] > 0 || cut[1] < 0,
    tones: ends.some((v) => v < 0) && !rows.some((r) => r.tone) ? [["Above zero", "--c1"], ["Below zero", "--c2"]] : [["Bars", toneOf(rows[0] ?? {})]],
    can: { values: true, order: rows.length > 1, first: rows.length > 5 ? rows.length : 0, tall: true, least: Math.round(head + list.length * 28 * t + 8 + foot) },
  };
});

/** points: [{x, y, tone, tip}]. The chart can be given other points later, such as all rows of the part shown. `trend` = [{x, y, low, high}] is a line through them, with a band if it has a range. */
export function scatterPlot(title, points, labels, { diagonal, zero, logX, trend } = {}) {
  const spread = (key) => padded(zero && key === "y" ? [...points.map((p) => p.y), 0] : points.map((p) => p[key]));
  const both = diagonal ? padded(points.flatMap((p) => [p.x, p.y])) : null, xs = both ?? spread("x"), ys = both ?? spread("y");
  const least = { x: labels.dates ? 0 : smallest(points.map((p) => p.x)), y: smallest(points.map((p) => p.y)) };
  return plot("Points", title, (view) => {
    const { x, y, box, height, parts, within, most } = frame(view, xs, ys, 330, labels, { least }), size = view.size ?? 1;
    const drawn = (view.points ?? points).filter((p) => seen(view, p.tone ?? "--c1") && within(x(p.x), y(p.y))), few = drawn.length <= 60;
    const line = (x1, y1, x2, y2) => s("path", { class: "ref", d: `M${x(x1)},${y(y1)}L${x(x2)},${y(y2)}` });
    // On logarithmic axes a straight reference would need many steps; it is only offered on plain ones.
    const straight = !x.log && !y.log;
    const targets = drawn.map((p) => ({ x: x(p.x), y: y(p.y), tip: p.tip ?? `${labels.x} ${labels.dates ? new Date(p.x).toISOString().slice(0, 16).replace("T", " ") : num(p.x)}\n${labels.y} ${num(p.y)}`, tone: p.tone ?? "--c1", row: 0 })).sort((a, b) => a.x - b.x || a.y - b.y);
    targets.forEach((one, i) => (one.col = i));
    if (trend) targets.push(...trend.filter((p) => within(x(p.x), y(p.y))).map((p, col) => ({ x: x(p.x), y: y(p.y), row: 1, col, id: `line ${col}`, tone: "--c2", tip: `${labels.x}: ${num(p.x)}\n${labels.y} on the line: ${num(p.y)}${p.low == null ? "" : `\n95% range: ${num(p.low)} to ${num(p.high)}`}` })));
    return {
      height, box, axes: { x, y }, targets, tones: [["Points", points[0]?.tone ?? "--c1"]], can: { size: true, tall: true },
      marks: [parts, inside(box, diagonal && straight && line(both[0], both[0], both[1], both[1]), zero && !y.log && s("path", { class: "ref", d: `M${box[0]},${y(0)}H${box[2]}` }),
        // The grey of "all others" is close to some blues and purples for colour-blind readers, so those are rings.
        drawn.map((p) => p.tone === "--c-rest" ? s("circle", { cx: x(p.x), cy: y(p.y), r: (few ? 4 : 2.7) * size, style: { fill: "none", stroke: ink(p.tone) }, "stroke-width": 1.2 }) : symbol(x(p.x), y(p.y), (few ? 5 : 3.5) * size, p.shape, { style: { ...color(p.tone ?? "--c1"), stroke: "var(--bg)" }, "stroke-width": few ? 2 : 0.7, "fill-opacity": few ? 1 : trend ? 0.45 : 0.75 })),
        trend && [trend[0].low != null && s("path", { d: `${trend.map((p, i) => `${i ? "L" : "M"}${x(p.x)},${y(p.high)}`).join("")}${trend.toReversed().map((p) => `L${x(p.x)},${y(p.low)}`).join("")}z`, style: color("--c2"), "fill-opacity": 0.22 }),
          s("path", { d: trend.map((p, i) => `${i ? "L" : "M"}${x(p.x)},${y(p.y)}`).join(""), fill: "none", style: { stroke: ink("--c2") }, "stroke-width": 2.5 * size, "stroke-linejoin": "round" })]), most],
    };
  }, logX ? { logX } : {});
}

const hollow = (cx, cy, r, tone) => s("circle", { cx, cy, r, style: { fill: "var(--bg)", stroke: ink(tone) }, "stroke-width": 2 });
/** One line through ordered labels, such as months. points: [{label, value, tip, open, low, high}], with low and high the ends of a range around the value, `open` when a period is not complete. `range` fixes the vertical axis, `zero` starts it at zero. */
export const line = (title, points, labels, range, { zero = false } = {}) => plot("Line with points", title, (view) => {
  const valuesIn = ([a, b]) => points.filter((p, i) => p.value != null && i >= a && i <= b).flatMap((p) => [p.value, p.low, p.high].filter((v) => v != null)), values = valuesIn([0, points.length]);
  const standing = view.form === "bars", grounded = standing || zero, half = standing ? 0.5 : 0, xs = [-half, Math.max(points.length - 1, 1) + half];
  const { x, y, box, height, parts, most, within } = frame(view, xs, range ?? airy(values, grounded), 300, labels, { names: points.map((p) => p.label), least: { y: smallest(values) }, yOf: range ? null : (part) => (valuesIn(part).length ? airy(valuesIn(part), grounded) : null) });
  let path = "", pen = "M";
  points.forEach((p, i) => {
    if (p.value == null) pen = "M";
    else {
      path += `${pen}${x(i)},${y(p.value)}`;
      pen = "L";
    }
  });
  const known = points.map((p, i) => ({ ...p, i })).filter((p) => p.value != null), inView = known.filter((p) => p.i >= x.low - 0.001 && p.i <= x.high + 0.001);
  const wide = Math.max(1, Math.min(60, (x(1) - x(0)) * 0.8)), ground = y.log ? box[3] : Math.max(box[1], Math.min(box[3], y(0)));
  const dots = view.dots ?? inView.length <= 40, size = view.size ?? 1;
  const ranged = []; // neighbours with a range share one band
  for (const p of known) if (p.low != null) ranged.at(-1)?.at(-1).i === p.i - 1 ? ranged.at(-1).push(p) : ranged.push([p]);
  // A value between two gaps has no line, so it always gets its dot. A period that is not complete has a hollow one.
  const alone = (p) => points[p.i - 1]?.value == null && points[p.i + 1]?.value == null;
  return {
    height, box, axes: { x, y }, pick: "x", tones: [["Line", "--c1"]], can: { size: true, form: true, dots: standing ? null : dots, tall: true }, cut: standing && (y.low > 0 || y.high < 0),
    targets: known.filter((p) => within(x(p.i), box[1])).map((p, col) => ({ x: x(p.i), y: Math.max(box[1], Math.min(box[3], y(p.value))), tip: `${p.label}\n${p.tip ?? num(p.value)}`, tone: "--c1", row: 0, col })),
    marks: [parts, inside([box[0] - 6, box[1] - 6, box[2] + 6, box[3] + (standing ? 0 : 6)], standing
      ? inView.map((p) => s("path", { d: barPath(x(p.i) - wide / 2, Math.min(y(p.value), ground), wide, Math.max(1, Math.abs(ground - y(p.value))), y(p.value) > ground ? "down" : "up"), style: color("--c1") }))
      : [ranged.map((some) => some.length > 1
        ? s("path", { d: `${some.map((p, i) => `${i ? "L" : "M"}${x(p.i)},${y(p.high)}`).join("")}${some.toReversed().map((p) => `L${x(p.i)},${y(p.low)}`).join("")}z`, style: color("--c1"), "fill-opacity": 0.14 })
        : s("path", { d: `M${x(some[0].i)},${y(some[0].low)}V${y(some[0].high)}`, style: { stroke: ink("--c1") }, "stroke-width": 2 * size, "stroke-opacity": 0.4 })), s("path", { d: path, fill: "none", style: { stroke: ink("--c1") }, "stroke-width": 2 * size, "stroke-linejoin": "round" }),
        inView.filter((p) => dots || p.open || alone(p)).map((p) => (p.open ? hollow(x(p.i), y(p.value), 4 * size, "--c1") : s("circle", { cx: x(p.i), cy: y(p.value), r: (dots ? 4 : 2.5) * size, style: { ...color("--c1"), stroke: "var(--bg)" }, "stroke-width": dots ? 2 : 0 })))]), most],
  };
});

/** A curve through numeric points. For ROC and calibration: from 0 to 1 with a dashed diagonal. With `ends` = {xs, ys}: those axes, no diagonal. */
export const curve = (title, points, labels, ends) => plot("Curve", title, (view) => {
  const least = ends ? { x: smallest(points.map((p) => p.x)), y: smallest(points.map((p) => p.y)) } : {};
  const { x, y, box, height, parts, most, within } = frame(view, ends?.xs ?? [0, 1], ends?.ys ?? [0, 1], 320, labels, { least }), size = view.size ?? 1;
  const dots = view.dots ?? points.length <= 20;
  return {
    height, box, axes: { x, y }, tones: [["Line", "--c1"]], can: { size: true, dots, tall: true },
    targets: points.filter((p) => within(x(p.x), y(p.y))).map((p, col) => ({ x: x(p.x), y: y(p.y), tip: p.tip ?? `${num(p.x)}, ${num(p.y)}`, tone: "--c1", row: 0, col })),
    marks: [parts, inside([box[0] - 5, box[1] - 5, box[2] + 5, box[3] + 5], !ends && s("path", { class: "ref", d: `M${x(0)},${y(0)}L${x(1)},${y(1)}` }),
      s("path", { d: points.map((p, i) => `${i ? "L" : "M"}${x(p.x)},${y(p.y)}`).join(""), fill: "none", style: { stroke: ink("--c1") }, "stroke-width": 2 * size }),
      dots && points.map((p) => s("circle", { cx: x(p.x), cy: y(p.y), r: 4 * size, style: color("--c1") }))), most],
  };
});

/** One label for all series at a place: what the place is, then a line for each series with its colour. rows: [{one, text, y}] */
const together = (x, head, rows) => {
  const known = rows.filter((r) => r.y != null), keys = [null];
  const words = rows.flatMap(({ one, text }) => {
    const all = (text === "" ? one.name : `${one.name}: ${text ?? "no value"}`).split("\n");
    keys.push({ tone: one.tone, dashed: one.dashed }, ...all.slice(1).map(() => null));
    return all;
  });
  return { x, y: Math.min(...known.map((r) => r.y)), dots: known.map((r) => ({ y: r.y, tone: r.one.tone })), tip: [head, ...words].join("\n"), keys, row: 0 };
};
/** Several lines over the same axis. `labels.head(x)` names a place, such as "Round 3". `said` of a point is its value in words, or "" when the name says it. series: [{name, tone, points: [{x, y, said}], loose}], where `loose` leaves the points without a line. `at` = {x, text} marks one place. Points with `low` and `high` get a band, a series with `fill` a pale area below it, and `marks` are values that stand as short strokes on the axis. `zero` starts the vertical axis at zero, `half` marks 50. */
export const lines = (title, series, labels, at, { zero = false, half = false } = {}) => plot("Lines", title, (view) => {
  const shown = series.filter((one) => seen(view, one.tone)), all = (shown.length ? shown : series).flatMap((one) => one.points);
  const xs = [smallest(all.map((p) => p.x)), -smallest(all.map((p) => -p.x))], reachOf = (some) => (zero ? [0, -smallest(some.map((p) => -(p.high ?? p.y))) * 1.04 || 1] : padded(some.flatMap((p) => [p.low ?? p.y, p.high ?? p.y])));
  const { x, y, box, height, parts, most, within, t } = frame(view, xs, reachOf(all), 320, labels, { least: { x: xs[0], y: smallest(all.map((p) => p.y)) }, yOf: ([a, b]) => reachOf(all.filter((p) => p.x >= a && p.x <= b)) });
  const known = shown.map((one) => new Map(one.points.map((p) => [p.x, p])));
  const dots = view.dots ?? all.length <= 60, size = view.size ?? 1, back = at && x(at.x) > (box[0] + box[2]) / 2;
  return {
    height, box, axes: { x, y }, pick: "x", can: { size: true, dots, tall: true },
    targets: [...new Set(shown.flatMap((one) => one.points.map((p) => p.x)))].sort((a, b) => a - b).map((at) => {
      const found = shown.map((one, k) => ({ one, p: known[k].get(at) })).map(({ one, p }) => ({ one, text: p && (p.said ?? num(p.y, 3)), y: p && within(x(at), y(p.y)) ? y(p.y) : null }));
      return found.some((f) => f.y != null) && together(x(at), labels.head?.(at) ?? `${labels.x}: ${num(at)}`, found);
    }).filter(Boolean).map((one, col) => ({ ...one, col })),
    marks: [parts, at && at.x >= x.low && at.x <= x.high && [s("path", { class: "ref", d: `M${x(at.x)},${box[1]}V${box[3]}` }), s("text", { x: x(at.x) + (back ? -6 : 6), y: box[1] + 10 * t, "text-anchor": back ? "end" : "start" }, at.text)],
      half && inside(box, s("path", { class: "ref", d: `M${box[0]},${y(50)}H${box[2]}` })),
      inside(box, shown.map((one) => [
        one.fill && s("path", { d: `M${x(one.points[0].x)},${y(0)}${one.points.map((p) => `L${x(p.x)},${y(p.y)}`).join("")}V${y(0)}z`, style: color(one.tone), "fill-opacity": 0.12 }),
        one.points[0]?.low != null && s("path", { d: `${one.points.map((p, i) => `${i ? "L" : "M"}${x(p.x)},${y(p.high)}`).join("")}${one.points.toReversed().map((p) => `L${x(p.x)},${y(p.low)}`).join("")}z`, style: color(one.tone), "fill-opacity": shown.length > 1 ? 0.08 : 0.14 }),
        one.marks && s("path", { d: one.marks.map((v) => `M${x(v)},${box[3]}v${-6 * t}`).join(""), style: { stroke: ink(one.tone) }, "stroke-width": 1, "stroke-opacity": 0.5 }),
        !one.loose && s("path", { d: one.points.map((p, i) => `${i ? "L" : "M"}${x(p.x)},${y(p.y)}`).join(""), fill: "none", style: { stroke: ink(one.tone) }, "stroke-width": 2 * size, "stroke-linejoin": "round", "stroke-dasharray": one.dash || null }),
        (one.loose || (dots && !series.some((other) => other.loose))) && one.points.map((p) => s("circle", { cx: x(p.x), cy: y(p.y), r: 3 * size, style: color(one.tone) }))])), most],
  };
});

/**
 * Shares that fall in steps, such as the share of rows for which something has not happened yet. The vertical axis is
 * always 0 to 1. series: [{name, tone, points: [{x, y, low, high}], until, said: [{x, y}]}]: each point is a step,
 * `until` where the line ends, `fitted` a smooth line [{x, y}] beside the steps, dashed after `until`, `smooth` for one that is only known at these places, `said` a dashed line of what was expected. `at` = {x, text} marks one place. With
 * `named`, the name stands at the end of each line, for more lines than there are colours and
 * for several groups with a smooth line, where a dash means a guess and cannot tell the groups apart.
 */
export const steps = (title, series, labels, { at, named = false } = {}) => plot("Curves over time", title, (view) => {
  const shown = series.filter((one) => seen(view, one.tone)), end = Math.max(...series.flatMap((one) => [one.until, one.fitted?.at(-1).x ?? 0]));
  const { x, y, box, height, parts, most, within, t } = frame(view, [0, end], [0, 1], 340, labels), size = view.size ?? 1, back = at && x(at.x) > (box[0] + box[2]) / 2;
  const stairs = (points, until, key) => points.map((p, i) => (i ? `H${x(p.x)}V${y(p[key])}` : `M${x(p.x)},${y(p[key])}`)).join("") + `H${x(until)}`;
  const straight = (points) => points.map((p, i) => `${i ? "L" : "M"}${x(p.x)},${y(p.y)}`).join("");
  // Every place where a line steps, or 60 of them. Each line has there the value of its last step, until it ends.
  const all = [...new Set(shown.flatMap((one) => [...one.points, ...(one.fitted ?? []).filter((p) => p.x > one.until)].map((p) => p.x)))].filter((v) => v >= x.low && v <= x.high).sort((a, b) => a - b), every = Math.max(1, Math.ceil(all.length / 60));
  const targets = all.filter((_, i) => i % every === 0 || i === all.length - 1).map((at, col) => ({ col, ...together(x(at), `${labels.x} ${num(at)}`, shown.map((one) => {
    const p = at <= one.until ? one.points.findLast((v) => v.x <= at) : null, guess = one.fitted?.find((v) => v.x >= at);
    if (guess) return { one, y: y((p ?? guess).y), text: p ? `${pct(p.y)}, smooth ${pct(guess.y)}` : `${pct(guess.y)} by the smooth curve alone` };
    return { one, y: p && y(p.y), text: p && `${pct(p.y)}${p.low == null || p.x === 0 ? "" : ` (${pct(p.low, 0)} to ${pct(p.high, 0)})`}` };
  })) }));
  const lane = []; // names at the end of the lines, each at least one line below the one above
  const ends = !named ? [] : shown.map((one) => ({ one, to: one.fitted?.at(-1).x > one.until ? one.fitted.at(-1) : { x: one.until, y: one.points.at(-1).y } })).map((e) => ({ ...e, y: y(e.to.y) })).sort((a, b) => a.y - b.y).map(({ one, to, y: wanted }) => {
    lane.push(Math.max(wanted - 5, (lane.at(-1) ?? -Infinity) + 13 * t));
    return s("text", { class: "value halo", x: Math.min(x(to.x), box[2]) - 2, y: lane.at(-1), "text-anchor": "end" }, clip(one.name, 24));
  });
  return {
    height, box, axes: { x, y }, pick: "x", targets, can: { size: true, tall: true },
    marks: [parts, at && at.x >= x.low && at.x <= x.high && [s("path", { class: "ref", d: `M${x(at.x)},${box[1]}V${box[3]}` }), s("text", { x: x(at.x) + (back ? -6 : 6), y: box[1] + 10 * t, "text-anchor": back ? "end" : "start" }, at.text)],
      inside(box, shown.map((one) => one.points[1]?.low != null && s("path", { d: `${stairs(one.points, one.until, "high")}V${y(one.points.at(-1).low)}${one.points.toReversed().map((p, i, all) => (i ? `V${y(p.low)}H${x(p.x)}` : `H${x(p.x)}`)).join("")}z`, style: color(one.tone), "fill-opacity": 0.14 }))),
      inside([box[0], box[1] - 2, box[2], box[3] + 2], shown.map((one) => [
        s("path", { d: one.smooth ? straight(one.points) : stairs(one.points, one.until, "y"), fill: "none", style: { stroke: ink(one.tone) }, "stroke-width": 2 * size, "stroke-linejoin": "round" }),
        one.fitted && [[one.fitted.filter((p) => p.x <= one.until), null], [one.fitted.filter((p) => p.x >= one.until), "5 4"]].map(([part, dash]) => part.length > 1 && s("path", { d: straight(part), fill: "none", style: { stroke: ink(one.tone) }, "stroke-width": 1.6 * size, "stroke-dasharray": dash })),
        one.said && s("path", { d: straight(one.said), fill: "none", style: { stroke: ink(one.tone) }, "stroke-width": 1.6 * size, "stroke-dasharray": "5 4" })])), ends, most],
  };
});

/** The ends of a bar in words. Bars of whole numbers reach from -0.5 to 1.5, which holds 0 and 1. */
export function binEnds(edges) {
  const whole = edges.every((v) => Math.abs(v % 1) === 0.5);
  return edges.slice(1).map((to, i) => (whole ? [edges[i] + 0.5, to - 0.5] : [edges[i], to]));
}
/** Bars side by side make coarser ones. */
function merged(edges, counts, by) {
  if (!(by > 1)) return { edges, counts };
  const kept = edges.filter((_, i) => i % by === 0);
  if (counts.length % by) kept.push(edges[counts.length]);
  return { edges: kept, counts: kept.slice(1).map((_, k) => counts.slice(k * by, (k + 1) * by).reduce((a, b) => a + b, 0)) };
}
/**
 * With `from`, the bars from that value on get the second colour. With `given.known`, how many rows of each bar were
 * measured, the rest of the bar is gold: blanks that were filled in.
 */
export function histogram(title, given, name, small = false, from = Infinity) {
  if (small) {
    const { counts } = given, wide = 120 / counts.length, top = Math.max(...counts, 1);
    return s("svg", { class: "plot", viewBox: "0 0 120 34", style: { width: "120px" }, "aria-hidden": "true" },
      counts.map((c, i) => c > 0 && s("rect", { x: i * wide + 0.5, y: 33 - (c / top) * 32, width: Math.max(wide - 1, 0.6), height: Math.max((c / top) * 32, 1), style: color("--c1") })));
  }
  return plot("Histogram", title, (view) => {
    const now = view.points ?? given, { edges, counts } = merged(now.edges, now.counts, view.join), n = counts.length, dated = typeof edges[0] === "string", toneOf = (i) => (edges[i] >= from ? "--c2" : "--c1"), known = given.known && merged(given.edges, given.known, view.join).counts;
    const ends = dated ? [] : binEnds(edges);
    const place = (i) => (dated ? i : edges[i]), shown = (i) => counts[i] > 0 && seen(view, toneOf(i));
    const highest = ([a, b]) => Math.max(1, ...counts.filter((_, i) => shown(i) && place(i + 1) > a && place(i) < b));
    const { x, y, box, height, parts, most, t } = frame(view, dated ? [0, n] : [given.edges[0], given.edges.at(-1)], [0, highest([-Infinity, Infinity])], 250, { x: name, y: "Rows" }, { names: dated ? edges : null, least: { y: 1 }, yOf: (part) => [0, highest(part)] });
    const targets = [], floor = y.log ? box[3] : Math.min(box[3], y(0));
    const marks = counts.map((c, i) => {
      const a = x(place(i)), b = x(place(i + 1));
      if (!shown(i) || b < box[0] || a > box[2]) return null;
      const span = dated ? `${edges[i]} to ${edges[i + 1]}` : [...new Set(ends[i])].map((v) => num(v)).join(" to "), high = y(c), width = Math.max(b - a - 2, 1);
      const seenFrom = Math.max(a, box[0]), text = short(c);
      targets.push({ box: [seenFrom, box[1], Math.min(b, box[2]) - seenFrom, box[3] - box[1]], at: [(a + b) / 2, Math.max(high, box[1])], tip: `${span}\n${num(c)} rows${known ? `, ${num(c - known[i])} filled in` : ""}`, tone: toneOf(i), row: 0, col: targets.length });
      return [s("path", { d: barPath(a + 1, high, width, Math.max(floor - high, 1), "up"), style: color(known && known[i] < c ? "--gold" : toneOf(i)) }), known && known[i] > 0 && known[i] < c && s("rect", { x: a + 1, y: y(known[i]), width, height: Math.max(floor - y(known[i]), 0), style: color(toneOf(i)) }), view.values && width > text.length * 6 * t && s("text", { class: "value", x: (a + b) / 2, y: Math.max(high - 4, box[1] + 10), "text-anchor": "middle" }, text)];
    });
    return { height, box, axes: { x, y }, targets, fills: true, tones: known ? [["Known values", "--c1"], ["Blanks, filled in", "--gold"]] : [["Bars", "--c1"]], marks: [parts, inside([box[0], 0, box[2], box[3]], marks), most], cut: !y.log && y.low > 0, can: { values: "off", join: given.counts.length >= 8, tall: true } };
  });
}

/** Estimates with their 95% ranges, and a dashed line at "no difference". rows: [{label, estimate, interval, tip}] */
export const intervals = (title, rows, { zero = 0, label = "" } = {}) => plot("Estimates with their range", title, (view) => {
  const t = view.text ?? 1, wide = view.wide ?? 640, step = Math.max(30 * t, view.tall ? (view.tall - 44 * t) / rows.length : 0), size = view.size ?? 1;
  const list = ORDERS[view.order] ? rows.map((r) => ({ ...r, value: r.estimate })).sort(ORDERS[view.order]) : rows, height = rows.length * step + 44 * t, left = (16 + longest(rows.map((r) => r.label), 30) * LETTER) * t;
  const whole = padded([zero, ...rows.flatMap((r) => r.interval ?? (r.estimate == null ? [] : [r.estimate]))], 0.06), bottom = height - 42 * t, box = [left, 0, wide - 20, bottom];
  const x = Object.assign(axis(...(view.x ?? whole), left, wide - 20), { whole, kind: "number", words: view.xLabel ?? label });
  return {
    height, box, axes: { x }, tones: [["Estimates", "--c1"]], can: { order: rows.length > 1, size: true, tall: true, least: Math.round(rows.length * 30 * t + 44 * t) },
    targets: list.map((r, i) => ({ box: [0, i * step, wide, step], at: [Math.max(left, Math.min(wide - 20, x(r.estimate ?? zero))), i * step + step / 2], tip: `${r.label}\n${r.tip}`, tone: "--c1", row: i, col: 0, pick: r.pick })),
    marks: [ticks(x, 5).map((v) => [view.grid !== false && s("path", { class: "grid", d: `M${x(v)},0V${bottom}` }), s("text", { x: x(v), y: bottom + 16 * t, "text-anchor": "middle" }, short(v))]),
      list.map((r, i) => s("text", { x: left - 10, y: i * step + step / 2 + 4, "text-anchor": "end" }, clip(r.label, 30))),
      inside([left - 6, 0, wide - 14, bottom], s("path", { class: "ref", d: `M${x(zero)},0V${bottom}` }), list.map((r, i) => {
        const y = i * step + step / 2;
        return r.estimate != null && [r.interval && s("path", { d: `M${x(r.interval[0])},${y}H${x(r.interval[1])}`, style: { stroke: ink("--c1") }, "stroke-width": 2 * size }),
          s("circle", { cx: x(r.estimate), cy: y, r: 5 * size, style: { ...color("--c1"), stroke: "var(--bg)" }, "stroke-width": 2 })];
      })), references(view, { x }, box), s("text", { class: "name", x: (left + wide - 20) / 2, y: height - 6, "text-anchor": "middle" }, x.words)],
  };
});

/** A small estimate with its range for a table cell. All cells of a column share `ends` = [low, high]. */
export function rangeMark(estimate, interval, ends) {
  const x = axis(Math.min(0, ends[0]), Math.max(0, ends[1]), 6, 114);
  return s("svg", { class: "plot", viewBox: "0 0 120 18", style: { width: "120px" }, "aria-hidden": "true" },
    s("path", { class: "ref", d: `M${x(0)},0V18` }),
    s("path", { d: `M${x(interval[0])},9H${x(interval[1])}`, style: { stroke: "var(--c1)" }, "stroke-width": 2 }),
    s("circle", { cx: x(estimate), cy: 9, r: 4, style: color("--c1") }));
}

/** The unbroken parts of a line between two places. Of every `share` places only the first, lowest, highest and last stay. */
function runs(points, low, high, share) {
  const parts = [];
  let last = null, part = null, few = [];
  const close = () => {
    if (few.length > 4) {
      const values = few.map((p) => p[1]), keep = new Set([0, values.indexOf(Math.min(...values)), values.indexOf(Math.max(...values)), few.length - 1]);
      few = few.filter((_, i) => keep.has(i));
    }
    part?.push(...few);
    few = [];
  };
  for (const point of points) {
    const [i, v] = point;
    if (i < low || i > high) continue;
    if (v == null || last !== i - 1) {
      close();
      part = null;
    } else if (few.length && Math.floor((i - low) / share) !== Math.floor((few[0][0] - low) / share)) close();
    last = v == null ? null : i;
    if (v == null) continue;
    if (!part) parts.push((part = []));
    few.push(point);
  }
  close();
  return parts;
}

/**
 * Lines over ordered times, with shaded ranges. `times` are the labels of the horizontal axis.
 * lines: [{name, tone, points: [[place, value]], dashed, open: places that are not complete}]; bands: [{points: [[place, low, high]], name, tone}], both only if there are several; marks: places of
 * dashed vertical lines, as [place, text]. A place is a position in `times`.
 */
export const timeline = (title, { times, lines, bands = [], marks = [] }, labels, { zero = false } = {}) => plot("Line over time", title, (view) => {
  const shown = lines.filter((l) => seen(view, l.tone)), ranges = bands.filter((b) => seen(view, b.tone ?? "--c1"));
  const valuesIn = ([a, b]) => [...shown.flatMap((l) => l.points.filter((p) => p[0] >= a && p[0] <= b).map((p) => p[1])), ...ranges.flatMap((r) => r.points.filter((p) => p[0] >= a && p[0] <= b).flatMap((p) => [p[1], p[2]]))].filter((v) => v != null);
  const all = valuesIn([0, times.length]);
  const { x, y, box, height, parts, most, t } = frame(view, [0, Math.max(times.length - 1, 1)], airy(all, zero), 300, labels, { names: times, least: { y: smallest(all) }, yOf: (part) => (valuesIn(part).length ? airy(valuesIn(part), zero) : null) });
  const size = view.size ?? 1;
  // More periods than the screen has places: neighbours share one, and their lowest and highest values are drawn.
  const first = Math.max(0, Math.floor(x.low)), final = Math.min(times.length - 1, Math.ceil(x.high)), share = Math.max(1, Math.ceil((final - first + 1) / ((box[2] - box[0]) / 1.5)));
  const drawn = shown.map((l) => ({ ...l, runs: runs(l.points, first - 1, final + 1, share) }));
  // A line to or from a period that is not complete is dashed, as its value can still change.
  const firm = (l) => (l.open?.length && share === 1 ? l.runs.flatMap((run) => run.reduce((all, p, n) => {
    n && !l.open.includes(p[0]) && !l.open.includes(run[n - 1][0]) ? all.at(-1).push(p) : all.push([p]);
    return all;
  }, [])).filter((run) => run.length > 1) : l.runs);
  const loose = (l) => (l.open?.length && share === 1 ? l.runs.flatMap((run) => run.slice(1).map((p, n) => [run[n], p]).filter((two) => two.some(([i]) => l.open.includes(i)))) : []);
  const path = (parts) => parts.map((run) => run.map(([i, v], n) => `${n ? "L" : "M"}${x(i)},${y(v)}`).join("")).join("");
  const alone = (parts) => parts.filter((run) => run.length === 1).map((run) => run[0]);
  const tips = Array.from({ length: Math.max(0, Math.floor((final - first) / share) + 1) }, (_, k) => {
    const from = first + k * share, to = Math.min(final, from + share - 1);
    return { at: (from + to) / 2, keys: [null], words: [to > from ? `${times[from]} to ${times[to]}` : times[from]], dots: [] };
  });
  for (const l of shown) {
    const found = new Map();
    for (const [i, v] of l.points) if (v != null && i >= first && i <= final) {
      const k = Math.floor((i - first) / share), old = found.get(k);
      found.set(k, old ? [Math.min(old[0], v), Math.max(old[1], v)] : [v, v]);
    }
    // A gap inside a line is said. Before its first and after its last value a line has nothing to say.
    const known = [...found.keys()];
    if (l.name && known.length) for (let k = Math.min(...known); k < Math.max(...known); k++) if (!found.has(k)) {
      tips[k].words.push(`${l.name} no value`);
      tips[k].keys.push({ tone: l.tone, dashed: l.dashed });
    }
    for (const [k, [low, high]] of found) {
      tips[k].words.push(`${l.name} ${low < high ? `${num(low)} to ${num(high)}` : num(low)}${share === 1 && l.open?.includes(first + k) ? ", not complete yet" : ""}`);
      tips[k].keys.push({ tone: l.tone, dashed: l.dashed });
      for (const v of low < high ? [low, high] : [low]) if (y(v) >= box[1] && y(v) <= box[3]) tips[k].dots.push({ y: y(v), tone: l.tone });
    }
  }
  for (const b of ranges) for (const [i, low, high] of b.points) if (low != null && share === 1 && i >= first && i <= final) {
    tips[i - first].words.push(`${b.name ? `${b.name} ` : ""}range ${num(low)} to ${num(high)}`);
    if (b.tone) tips[i - first].keys.push({ tone: b.tone });
  }
  const middle = (box[1] + box[3]) / 2;
  return {
    height, box, axes: { x, y }, pick: "x", can: { size: true, dots: Boolean(view.dots), tall: true },
    targets: tips.map(({ at, words, dots, keys }) => ({ keys, x: x(at), y: dots.length ? Math.min(...dots.map((d) => d.y)) : middle, dots, tip: words.join("\n"), row: 0, some: words.length > 1 })).filter((one) => one.some && one.x >= box[0] - 1 && one.x <= box[2] + 1).map((one, col) => ({ ...one, col })),
    marks: [parts, inside(box, ranges.map((b) => {
      const known = b.points.filter((p) => p[1] != null);
      if (!known.length) return null;
      const edge = known.length === 1 ? 4 : 0; // one period alone still needs a visible range
      return s("path", { d: `M${known.map(([i, , high]) => `${x(i) - edge},${y(high)}`).join("L")}${edge ? `h${2 * edge}` : ""}L${known.toReversed().map(([i, low]) => `${x(i) + edge},${y(low)}`).join("L")}${edge ? `h${-2 * edge}` : ""}z`, style: color(b.tone ?? "--c1"), "fill-opacity": 0.18 });
    })),
    marks.filter(([i]) => i >= x.low && i <= x.high).map(([i, text]) => [s("path", { class: "ref", d: `M${x(i)},${box[1]}V${box[3]}` }), text && s("text", { x: x(i) + 4, y: box[1] + 10 * t }, text)]),
    inside([box[0] - 5, box[1] - 5, box[2] + 5, box[3] + 5], drawn.map((l) => [
      s("path", { d: path(firm(l)), fill: "none", style: { stroke: ink(l.tone) }, "stroke-width": 2 * size, "stroke-linejoin": "round", "stroke-dasharray": l.dash || (l.dashed ? "5 4" : null) }),
      loose(l).length > 0 && s("path", { d: path(loose(l)), fill: "none", style: { stroke: ink(l.tone) }, "stroke-width": 2 * size, "stroke-dasharray": "5 4" }),
      (view.dots ? l.runs.flat() : alone(l.runs)).map(([i, v]) => s("circle", { cx: x(i), cy: y(v), r: (share > 1 ? 1.5 : 3.5) * size, style: color(l.tone) })),
      l.points.filter(([i, v]) => v != null && l.open?.includes(i)).map(([i, v]) => hollow(x(i), y(v), 4 * size, l.tone)),
    ])), most],
  };
});

/** Thin upright bars around zero, such as correlations per lag, with dashed lines at what chance alone can give. */
export const spikes = (title, rows, limit, labels) => plot("Spikes", title, (view) => {
  const top = Math.max(1, ...rows.map((r) => Math.abs(r.value))), n = rows.length, low = Math.min(-0.25, -limit * 1.3, ...rows.map((r) => r.value * 1.08));
  const whole = ticks(axis(0, n, 0, 1), 8).filter((v) => v > 0 && v <= n && Number.isInteger(v)).map((v) => [v, String(v)]);
  const { x, y, box, height, parts, most } = frame(view, [0, n + 1], [low, top], 260, { ...labels, xTicks: whole });
  const wide = Math.max(2, Math.min(14, (x(1) - x(0)) * 0.6)), shown = rows.filter((r) => r.lag >= x.low && r.lag <= x.high);
  return {
    height, box, axes: { x, y }, pick: "x", tones: [["Bars", "--c1"]], can: { tall: true },
    targets: shown.map((r, col) => ({ x: x(r.lag), y: Math.max(box[1], Math.min(box[3], y(r.value))), tip: r.tip, tone: "--c1", row: 0, col })),
    marks: [parts, inside(box, [limit, -limit].map((v) => s("path", { class: "ref", d: `M${box[0]},${y(v)}H${box[2]}` })), s("path", { class: "axis", d: `M${box[0]},${y(0)}H${box[2]}` }),
      shown.map((r) => s("rect", { x: x(r.lag) - wide / 2, y: Math.min(y(0), y(r.value)), width: wide, height: Math.max(Math.abs(y(r.value) - y(0)), 1), style: color("--c1"), "fill-opacity": Math.abs(r.value) > limit ? 1 : 0.45 }))), most],
  };
});

/** The lines of a cluster tree. `place` turns a place in the order into a position, `depth` a height into the other one. */
const branches = (tree, place, depth, across) => s("path", { class: "tree", d: tree.map(({ at, height }) =>
  at.map((a, i) => `${i ? "L" : "M"}${across ? `${place(a)},${depth(height[i])}` : `${depth(height[i])},${place(a)}`}`).join("")).join("") });

/** Whole cells only: a zoomed clustermap shows from one row or column to another. */
const cells = (part, count) => {
  if (!part) return [0, count];
  const from = Math.max(0, Math.min(count - 1, Math.round(part[0])));
  return [from, Math.min(count, Math.max(from + 1, Math.round(part[1])))];
};
/** A clustermap: blue above zero, orange below, stronger colour for larger values. A missing value is a small cross. */
export const heatmap = (title, { rows, columns, values, row_tree: rowTree, column_tree: columnTree }, { limit, tip, pick, scaleLabel, digits = 2, rowLabels = true, lowest = -limit, named = null }) => plot("Heatmap", title, (view) => {
  const t = view.text ?? 1, width = view.wide ?? 640, [c0, c1] = cells(view.x, columns.length), [r0, r1] = cells(view.y, rows.length), zoomed = Boolean(view.x || view.y);
  const most = view.limit ?? limit, least = lowest < 0 ? -most : lowest;
  const left = (rowTree.length ? 46 : 0) + (rowLabels ? longest(rows, 24) * LETTER * t + 12 : 8), top = (columnTree.length ? 44 : 6) + (named ? 18 * t : 0);
  const wide = Math.min(zoomed ? 140 : 72, (width - left - 4) / (c1 - c0)), high = rowLabels ? Math.max(15 * t, Math.min(zoomed ? 40 : 26, wide)) : Math.max(2.5, Math.min(zoomed ? 26 : 14, 420 / (r1 - r0)));
  const bottom = top + (r1 - r0) * high, right = left + (c1 - c0) * wide, gap = high > 8 ? 1 : 0;
  const steep = wide < 20 * t, foot = longest(columns, 24) * (steep ? 6.2 : 4.9) * t + 18, height = bottom + foot + (named ? 52 : 34) * t;
  const x = (j) => left + (j - c0 + 0.5) * wide, y = (i) => top + (i - r0 + 0.5) * high, targets = [];
  const cell = (v, more) => s("rect", { ...more, style: { fill: ink(v < 0 ? "--c2" : "--c1"), "fill-opacity": `calc(${Math.min(1, Math.abs(v) / (most || 1)).toFixed(3)} * var(--heat))` } });
  const written = view.values !== false && wide >= 34 * t && high >= 13 * t && (rowLabels || zoomed), scaleAt = (k) => left + k * 16, box = [left, top, right, bottom];
  const steps = Array.from({ length: 9 }, (_, k) => least + (k * (most - least)) / 8);
  const across = Object.assign(axis(c0, c1, left, right), { whole: [0, columns.length], kind: "row", names: columns, words: named?.[1] ?? "Columns" }), down = Object.assign(axis(r0, r1, top, bottom), { whole: [0, rows.length], kind: "row", names: rowLabels ? rows : null, words: named?.[0] ?? "Rows" });
  const inner = values.slice(r0, r1).map((row, i0) => {
    const i = i0 + r0;
    return [rowLabels && s("text", { x: left - 6, y: y(i) + 4 * t, "text-anchor": "end" }, clip(String(rows[i]), 24)), row.slice(c0, c1).map((v, j0) => {
      const j = j0 + c0, place = { x: left + j0 * wide + gap / 2, y: top + i0 * high + gap / 2, width: wide - gap, height: high - gap };
      targets.push({ box: [left + j0 * wide, top + i0 * high, wide, high], tip: tip(i, j), row: i0, col: j0, pick: pick?.(i, j) });
      return v == null ? [s("rect", { ...place, class: "empty" }), high >= 13 && s("text", { x: x(j), y: y(i) + 4 * t, "text-anchor": "middle" }, "×")]
        : [cell(v, place), written && s("text", { class: "value on-cell", x: x(j), y: y(i) + 4 * t, "text-anchor": "middle" }, v.toFixed(digits).replace(/^-(0\.?0*)$/, "$1"))];
    })];
  });
  return {
    height, box, targets, axes: { x: across, y: down }, tones: least < 0 ? [["Above zero", "--c1"], ["Below zero", "--c2"]] : [["Cells", "--c1"]],
    can: { values: true, limit: most },
    marks: [
      rowTree.length > 0 && inside([0, top, left, bottom], branches(rowTree, y, (d) => 40 - d * 36, false)),
      columnTree.length > 0 && inside([left, 0, right, top], branches(columnTree, x, (d) => 38 - d * 34 + (named ? 18 * t : 0), true)),
      named && [s("text", { class: "name", x: 4, y: 12 * t }, clip(named[0], 30)), s("text", { class: "name", x: left, y: bottom + foot + 8 * t }, clip(named[1], 40))],
      s("rect", { class: "empty", x: left, y: top, width: right - left, height: bottom - top }), inner,
      columns.slice(c0, c1).map((name, j) => s("text", { "text-anchor": "end", transform: `translate(${x(j + c0) + 4},${bottom + 12}) rotate(${steep ? -90 : -45})`, class: steep ? "tight" : "" }, clip(String(name), 24))),
      s("rect", { class: "empty", x: scaleAt(0), y: height - 28 * t, width: 9 * 16, height: 10 }),
      steps.map((v, k) => cell(v, { x: scaleAt(k), y: height - 28 * t, width: 16, height: 10 })),
      s("text", { x: scaleAt(0), y: height - 5 }, num(least, 2)), s("text", { x: scaleAt(9), y: height - 5, "text-anchor": "end" }, num(most, 2)),
      s("text", { x: scaleAt(9) + 12, y: height - 28 * t + 9 }, scaleLabel)],
  };
});

/** One line of dots per column, a dot per row of data. lanes: [{label, points: [{x, tone, tip}]}] */
export const swarm = (title, lanes, label, { zero = true } = {}) => plot("Points beside each other", title, (view) => {
  const t = view.text ?? 1, wide = view.wide ?? 640, step = Math.max(32 * t, view.tall ? (view.tall - 46 * t) / lanes.length : 0), height = lanes.length * step + 46 * t, left = (16 + longest(lanes.map((l) => l.label), 24) * LETTER) * t, size = view.size ?? 1;
  const whole = padded([...(zero ? [0] : []), ...lanes.flatMap((l) => l.points.map((p) => p.x))]), bottom = height - 42 * t, box = [left, 0, wide - 12, bottom], targets = [];
  const x = Object.assign(axis(...(view.x ?? whole), left, wide - 12), { whole, kind: "number", words: view.xLabel ?? label });
  const dots = lanes.map((lane, i) => {
    const middle = i * step + step / 2, stacks = new Map();
    for (const p of lane.points) {
      if (!seen(view, p.tone) || p.x < x.low || p.x > x.high) continue;
      const bin = Math.round(x(p.x) / 4);
      stacks.has(bin) ? stacks.get(bin).push(p) : stacks.set(bin, [p]);
    }
    const tallest = Math.max(1, ...[...stacks.values()].map((b) => b.length)), space = Math.min(4, (step - 8) / tallest);
    const placed = [...stacks.values()].flatMap((bin) => bin.map((p, k) => ({ x: x(p.x), y: middle + (k % 2 ? 1 : -1) * Math.ceil(k / 2) * space, tip: p.tip, id: `${i} ${p.tip}`, tone: p.tone, row: i }))).sort((a, b) => a.x - b.x);
    placed.forEach((one, col) => targets.push(Object.assign(one, { col })));
    return placed.map((p) => s("circle", { cx: p.x, cy: p.y, r: 2.6 * size, style: color(p.tone) }));
  });
  return {
    height, box, targets, axes: { x }, can: { size: true, tall: true, least: Math.round((lanes.length * 32 + 46) * t) },
    marks: [ticks(x, 5).map((v) => [view.grid !== false && s("path", { class: "grid", d: `M${x(v)},0V${bottom}` }), s("text", { x: x(v), y: bottom + 16 * t, "text-anchor": "middle" }, short(v))]),
      zero && x.low <= 0 && x.high >= 0 && s("path", { class: "axis", d: `M${x(0)},0V${bottom}` }),
      lanes.map((lane, i) => s("text", { x: left - 8, y: i * step + step / 2 + 4, "text-anchor": "end" }, clip(lane.label, 24))), dots,
      references(view, { x }, box), s("text", { class: "name", x: (left + wide - 12) / 2, y: height - 6, "text-anchor": "middle" }, x.words)],
  };
});

/**
 * The outlines of two or three groups in the same classes. groups: [{name, tone, rows, counts}]. The height is the share
 * of each group, or with `counted` its number of rows. Like `histogram` it can be given finer classes after a zoom.
 */
export const outlines = (title, given, name, { counted = false } = {}) => plot("Outlines of the values", title, (view) => {
  const { edges, groups } = view.points ?? given, whole = [given.edges[0], given.edges.at(-1)], ends = binEnds(edges), size = view.size ?? 1;
  const seenGroups = groups.map((g, i) => ({ ...g, dash: DASHES[i] })).filter((g) => seen(view, g.tone)), high = (g, i) => (counted ? g.counts[i] : (100 * g.counts[i]) / g.rows);
  const highest = ([a, b]) => Math.max(0, ...seenGroups.flatMap((g) => g.counts.map((_, i) => (edges[i + 1] > a && edges[i] < b ? high(g, i) : 0)))) * 1.04 || 1;
  const { x, y, box, height, parts, most } = frame(view, whole, [0, highest(whole)], 300, { x: name, y: counted ? "Rows" : "Percent of each group" }, { yOf: (part) => [0, highest(part)] });
  const targets = ends.map((span, i) => {
    const from = Math.max(box[0], x(edges[i])), to = Math.min(box[2], x(edges[i + 1]));
    return { box: [from, box[1], to - from, box[3] - box[1]], row: 0, tone: "--c1", tip: [[...new Set(span)].map((v) => num(v)).join(" to "), ...seenGroups.map((g) => `${g.name}: ${pct(g.counts[i] / g.rows)}, ${num(g.counts[i])} rows`)].join("\n") };
  }).filter((t) => t.box[2] > 0);
  targets.forEach((t, col) => (t.col = col));
  return {
    height, box, axes: { x, y }, targets, fills: true, can: { size: true, tall: true }, cut: y.low > 0,
    marks: [parts, inside([box[0], box[1] - 2, box[2], box[3] + 1], seenGroups.map((g) => {
      const top = g.counts.map((_, i) => `V${y(high(g, i))}H${x(edges[i + 1])}`).join(""), path = `M${x(edges[0])},${y(0)}${top}V${y(0)}`;
      return [s("path", { d: `${path}z`, style: color(g.tone), "fill-opacity": 0.12 }), s("path", { d: path, fill: "none", style: { stroke: ink(g.tone) }, "stroke-width": 2 * size, "stroke-dasharray": g.dash || null, "stroke-linejoin": "round" })];
    })), most],
  };
});

/**
 * A box per group: the middle half, the middle value and lines to the last value that is not unusual.
 * groups: [{name, rows, q1, median, q3, low, high, few, points: [[value, unusual]]}]. A group with `few` rows has no box.
 */
export const boxPlot = (title, groups, label, { by = "" } = {}) => plot("Box plot", title, (view) => {
  const t = view.text ?? 1, wide = view.wide ?? 640, size = view.size ?? 1, head = (by ? 20 : 4) * t;
  const list = ORDERS[view.order] ? groups.map((g) => ({ ...g, label: g.name, value: g.median })).sort(ORDERS[view.order]) : groups;
  const line = (list.some((g) => g.points.length > 1) ? 44 : 34) * t, step = Math.max(line, view.tall ? (view.tall - 42 * t - head) / list.length : 0), bottom = head + list.length * step, height = bottom + 42 * t;
  const left = Math.min(220, 16 + longest([by, ...groups.map((g) => g.name)], 26) * LETTER) * t, right = wide - 16, box = [left, head, right, bottom], targets = [];
  const whole = padded(groups.filter((g) => g.rows).flatMap((g) => [g.min, g.max]), 0.03);
  const x = Object.assign(axis(...(view.x ?? whole), left, right), { whole, kind: "number", words: view.xLabel ?? label });
  const drawn = list.map((g, i) => {
    const middle = head + (i + 0.5) * step, thick = Math.min(26 * t, step * 0.46), top = middle - thick / 2;
    const place = (v) => Math.max(left, Math.min(right, x(v))), summary = `${by ? `${by} = ` : ""}${g.name} (${num(g.rows)} rows)`;
    targets.push({ box: [0, middle - step / 2, wide, step], at: [place(g.median ?? x.low), middle], row: i, col: 0, id: `box ${g.name}`, tone: "--c1", pick: g.rows ? g.pick : undefined,
      tip: !g.rows ? `${by} = ${g.name}\nno rows` : g.few ? `${summary}\nmiddle value ${num(g.median)}\ntoo few rows for a box` : `${summary}\nmiddle value ${num(g.median)}\nmiddle half ${num(g.q1)} to ${num(g.q3)}\n${g.steps?.length ? `last of ${g.steps.length} boxes` : "lines"} from ${num(g.steps?.at(-1)?.[0] ?? g.low)} to ${num(g.steps?.at(-1)?.[1] ?? g.high)}\n${g.beyond ? `${num(g.beyond)} beyond the lines` : "none beyond the lines"}`.replaceAll("beyond the lines", g.steps?.length ? "beyond the last box" : "beyond the lines") });
    // Rows with the same value would hide each other, so dots go up and down a little, in the same way each time.
    const dots = g.points.map(([v, unusual], k) => (v < x.low || v > x.high ? null : { x: x(v), y: middle + (g.few || !g.all_points ? 0 : (((k * 7) % 11) - 5) / 10) * thick, unusual, v })).filter(Boolean);
    // A single row is read at its dot, the group everywhere else on its lane.
    dots.toSorted((a, b) => a.v - b.v).forEach((d, k) => targets.push({ x: d.x, y: d.y, near: true, row: i, col: k + 1, id: `row ${g.name} ${k}`, tone: "--c1", tip: `${label} ${num(d.v)}\n${by ? `${by} = ` : ""}${g.name}\n${d.unusual ? "one row, far from the others" : "one row"}` }));
    return [
      // Many boxes, each narrower than the one before it. They lie on each other, so the middle is the darkest.
      g.steps?.length ? g.steps.map(([a, b], k) => {
        const high = thick * (1 - (0.8 * k) / g.steps.length);
        return s("rect", { x: x(a), y: middle - high / 2, width: Math.max(1, x(b) - x(a)), height: high, style: { ...color("--c1"), stroke: ink("--c1") }, "fill-opacity": 0.9 / (g.steps.length + 1), "stroke-width": size });
      }) : !g.few && [
        s("path", { d: `M${x(g.low)},${middle}H${x(g.q1)}M${x(g.q3)},${middle}H${x(g.high)}M${x(g.low)},${middle - thick / 4}v${thick / 2}M${x(g.high)},${middle - thick / 4}v${thick / 2}`, fill: "none", style: { stroke: ink("--c1") }, "stroke-width": 1.5 * size }),
        s("rect", { x: x(g.q1), y: top, width: Math.max(1, x(g.q3) - x(g.q1)), height: thick, rx: 4, style: { ...color("--c1"), stroke: ink("--c1") }, "fill-opacity": 0.22, "stroke-width": 1.5 * size })],
      dots.map((d) => (d.unusual ? s("circle", { cx: d.x, cy: d.y, r: 3.2 * size, fill: "none", style: { stroke: ink("--c1") }, "stroke-width": 1.4 }) : s("circle", { cx: d.x, cy: d.y, r: 2.2 * size, style: color("--c1"), "fill-opacity": 0.6 }))),
      !g.few && s("path", { d: `M${x(g.median)},${top}v${thick}`, style: { stroke: "var(--ink)" }, "stroke-width": 2.5 * size }),
    ];
  });
  return {
    height, box, targets, axes: { x }, tones: [["Boxes", "--c1"]], can: { order: groups.length > 1, size: true, tall: true, least: Math.round(head + list.length * line + 42 * t) },
    marks: [ticks(x, 5).map((v) => [view.grid !== false && s("path", { class: "grid", d: `M${x(v)},${head}V${bottom}` }), s("text", { x: x(v), y: bottom + 16 * t, "text-anchor": "middle" }, short(v))]),
      by && s("text", { class: "name", x: 4, y: 12 * t }, clip(by, 26)),
      list.map((g, i) => s("text", { x: left - 10, y: head + (i + 0.5) * step + 4 * t, "text-anchor": "end" }, clip(g.name, 26))),
      inside([left - 4, head, right + 4, bottom], drawn), references(view, { x }, box), s("text", { class: "name", x: (left + right) / 2, y: height - 6, "text-anchor": "middle" }, x.words)],
  };
});

/**
 * One bar per pair of two labels. groups: [{name, values, rows, total}], with a value for each of `series` = [{name, tone}].
 * `form`: "beside", "stacked" or "share", where each bar is 100%. `by` names the groups, beside the axis.
 */
export const grouped = (title, groups, series, { by, measure, form = "beside" }) => plot({ stacked: "Stacked bars", share: "Shares of 100%" }[form] ?? "Bars beside each other", title, (view) => {
  const t = view.text ?? 1, wide = view.wide ?? 640, beside = form === "beside", share = form === "share", kept = series.map((one, k) => ({ ...one, k })).filter((one) => seen(view, one.tone));
  const sum = (g) => kept.reduce((all, one) => all + (g.values[one.k] ?? 0), 0);
  const list = ORDERS[view.order] ? groups.map((g) => ({ ...g, label: g.name, value: share ? (g.values[0] ?? 0) / g.total : beside ? Math.max(...kept.map((one) => g.values[one.k] ?? -Infinity)) : sum(g) })).sort(ORDERS[view.order]) : groups;
  const head = 20 * t, thick = (beside ? 17 : 24) * t, gap = 2, room = beside ? 16 * t : 12 * t, line = (beside ? kept.length || 1 : 1) * (thick + gap) + room, step = Math.max(line, view.tall ? (view.tall - head - 42 * t) / list.length : 0), bottom = head + list.length * step, height = bottom + 42 * t;
  const left = Math.min(220, 16 + longest([by, ...groups.map((g) => g.name)], 26) * LETTER) * t, ends = beside ? groups.flatMap((g) => g.values.slice(0, series.length)).filter((v) => v != null) : groups.map((g) => (share ? 1 : g.total));
  const whole = [Math.min(0, ...ends), Math.max(0, ...ends) || 1], cut = view.x ?? whole, from = left + (whole[0] < 0 ? 58 * t : 0), to = wide - (share ? 24 : 70) * t, box = [from, head, to, bottom], targets = [];
  const x = Object.assign(axis(...cut, from, to), { whole, kind: "number", words: view.xLabel ?? (share ? `Share of the ${measure}` : measure) }), held = (v) => x(Math.max(cut[0], Math.min(cut[1], v))), base = held(0);
  const tall = beside ? Math.min(26 * t, (step - room) / (kept.length || 1) - gap) : Math.min(40 * t, step - room);
  const said = (g, one) => { const v = g.values[one.k], part = !beside && g.total ? ` (${pct(v / g.total)})` : ""; return `${by} = ${g.name}\n${one.full ?? one.name}: ${v == null ? "no rows" : num(v)}${v == null ? "" : part}${one.unit === "rows" || v == null ? "" : `\n${num(g.rows[one.k])} rows`}`; };
  const marks = list.map((g, i) => {
    const top = head + i * step + (step - (beside ? kept.length * (tall + gap) - gap : tall)) / 2;
    let at = 0;
    const own = kept.map((one, j) => {
      const v = g.values[one.k], y = beside ? top + j * (tall + gap) : top;
      if (beside) {
        const end = held(v ?? 0), size = Math.abs(end - base), text = v == null ? "–" : short(v);
        targets.push({ box: [left, y - 1, wide - left, tall + gap], at: [end, y + tall / 2], tip: said(g, one), tone: one.tone, row: i, col: j, pick: g.pick && { ...g.pick, ...one.pick } });
        return [size > 0 && s("path", { d: barPath(Math.min(base, end), y, Math.max(size, 1), tall, end < base ? "left" : "right"), style: color(one.tone) }),
          view.values !== false && s("text", { class: "value", x: v < 0 ? end - 5 : Math.max(end, base) + 5, y: y + tall / 2 + 4 * t, "text-anchor": v < 0 ? "end" : "start" }, text)];
      }
      if (!v || !g.total) return null;
      const part = share ? v / g.total : v, a = held(at), b = held((at += part)), width = b - a - gap;
      if (b - a <= 0) return null;
      targets.push({ box: [a, y, Math.max(b - a, 1), tall], tip: said(g, one), tone: one.tone, row: i, col: j, pick: g.pick && { ...g.pick, ...one.pick } });
      const text = share ? pct(part, 0) : short(v), plate = (text.length * LETTER + 8) * t;
      return [s("rect", { x: a, y, width: Math.max(width, 0.75), height: tall, rx: Math.min(2, Math.max(width, 0) / 2), style: color(one.tone) }),
        view.values !== false && width > plate + 4 && [s("rect", { x: a + (width - plate) / 2, y: y + tall / 2 - 8 * t, width: plate, height: 16 * t, rx: 4, style: { fill: "var(--bg)" } }), s("text", { class: "value", x: a + width / 2, y: y + tall / 2 + 4 * t, "text-anchor": "middle" }, text)]];
    });
    const total = !beside && !share && view.values !== false && s("text", { class: "value", x: held(sum(g)) + 5, y: top + tall / 2 + 4 * t }, short(sum(g)));
    return [s("text", { x: left - 10, y: head + (i + 0.5) * step + 4 * t, "text-anchor": "end" }, clip(g.name, 26)), own, total];
  });
  return {
    height, box, targets, axes: { x }, cut: cut[0] > 0 || cut[1] < 0, can: { values: true, order: groups.length > 1, tall: true, least: Math.round(head + list.length * line + 42 * t) },
    marks: [ticks(x, 5).map((v) => [view.grid !== false && s("path", { class: "grid", d: `M${x(v)},${head}V${bottom}` }), s("text", { x: x(v), y: bottom + 16 * t, "text-anchor": "middle" }, share ? pct(v, 0) : short(v))]),
      s("text", { class: "name", x: 4, y: 12 * t }, clip(by, 26)), marks, s("path", { class: "axis", d: `M${base},${head}V${bottom}` }), references(view, { x }, box),
      s("text", { class: "name", x: (from + to) / 2, y: height - 6, "text-anchor": "middle" }, x.words)],
  };
});

/**
 * Where most rows lie: a grid whose fields are stronger for more rows. given: {x_edges, y_edges, cells: [[i, j, n]], most}.
 * The strength follows the logarithm. After a zoom the chart can be given a finer grid of that part.
 */
export const densityGrid = (title, given, labels) => plot("Density grid", title, (view) => {
  const { x_edges: across, y_edges: up, cells: fields, field } = view.points ?? given, t = view.text ?? 1, most = given.fullest ?? Math.max(...fields.map((f) => f[2]), 1), strength = (n) => 0.12 + (0.88 * Math.log(n)) / (Math.log(most) || 1);
  const made = frame(view, [given.x_edges[0], given.x_edges.at(-1)], [given.y_edges[0], given.y_edges.at(-1)], 400, labels), { x, y, box, parts, within } = made;
  const spans = field ? null : [binEnds(across), binEnds(up)].map((all) => all.map((ends) => [...new Set(ends)].map((v) => num(v)).join(" to "))), targets = [], shade = (n) => ({ fill: ink("--c1"), "fill-opacity": `calc(${strength(n).toFixed(3)} * var(--heat))` });
  const tipOf = (n, a, b) => `${num(n)} row${n === 1 ? "" : "s"}\n${labels.x}: ${a}\n${labels.y}: ${b}`, rows = field && [...new Set(fields.map((f) => f[1]))].sort((a, b) => b - a);
  const hexagon = ([a, b, n]) => { // a and b are its middle
    const right = x(a + field[0] / 2) - x(a), low = y(b) - y(b + field[1] / 6), tall = y(b) - y(b + field[1] / 3), [cx, cy] = [x(a), y(b)];
    if (within(cx, cy)) targets.push({ box: [cx - right, cy - low, 2 * right, 2 * low], tip: tipOf(n, `about ${num(a)}`, `about ${num(b)}`), tone: "--c1", row: rows.indexOf(b), col: Math.round(((a - across[0]) / field[0]) * 2) });
    return s("path", { d: `M${cx - right},${cy - low}L${cx},${cy - tall}L${cx + right},${cy - low}V${cy + low}L${cx},${cy + tall}L${cx - right},${cy + low}z`, style: { ...shade(n), stroke: "var(--bg)" }, "stroke-width": 0.5 });
  };
  const marks = field ? fields.map(hexagon) : fields.map(([i, j, n]) => {
    const [a, b, top, bottom] = [x(across[i]), x(across[i + 1]), y(up[j + 1]), y(up[j])];
    if (within((a + b) / 2, (top + bottom) / 2)) targets.push({ box: [a, top, b - a, bottom - top], tip: tipOf(n, spans[0][i], spans[1][j]), tone: "--c1", row: up.length - j, col: i });
    return s("rect", { x: a, y: top, width: Math.max(b - a - 0.5, 0.5), height: Math.max(bottom - top - 0.5, 0.5), style: shade(n) });
  });
  const foot = made.height + 26 * t, steps = 9, narrow = box[2] - box[0] < 300 * t, wide = narrow ? 8 : 16;
  return {
    height: foot, box, targets, axes: { x, y }, tones: [["Fields", "--c1"]], can: { tall: true },
    marks: [parts, inside(box, marks), Array.from({ length: steps }, (_, k) => s("rect", { x: box[0] + k * wide, y: foot - 22 * t, width: wide, height: 10, style: shade(Math.exp((Math.log(most) * k) / (steps - 1))) })),
      s("text", { x: box[0], y: foot - 1 }, "1 row"), s("text", { x: box[0] + steps * wide + 8, y: foot - 22 * t + 9 }, `${short(most)} rows${narrow ? "" : " in the fullest field"}`), made.most],
  };
});

/** Which rows are blank in which columns. rows: [{label, share, slices}], each slice a share of blanks from 0 to 1. */
export const blankMap = (title, rows, total) => plot("Map of the blanks", title, (view) => {
  const t = view.text ?? 1, wide = view.wide ?? 640, left = Math.min(230, 16 + longest(rows.map((r) => r.label), 30) * LETTER) * t, right = wide - 52 * t, high = 26 * t, bottom = rows.length * high + 2, targets = [];
  const count = rows[0].slices.length, x = Object.assign(axis(0, total, left, right), { words: "Rows" }), edge = (k) => Math.round((k * total) / count);
  const marks = rows.map((r, i) => {
    const y = i * high + 3, tall = high - 6, runs = [];
    r.slices.forEach((v, k) => (runs.at(-1)?.v === v ? (runs.at(-1).to = k + 1) : runs.push({ v, from: k, to: k + 1 })));
    return [s("text", { x: left - 8, y: y + tall / 2 + 4 * t, "text-anchor": "end" }, clip(r.label, 30)), s("rect", { class: "empty", x: left, y, width: right - left, height: tall }),
      runs.map(({ v, from, to }, col) => {
        const at = x(edge(from)), width = x(edge(to)) - at;
        targets.push({ box: [at, y, width, tall], tip: `${r.label}\n${v === 1 ? "all blank" : v ? `${pct(v)} blank` : "all filled in"} in these ${num(edge(to) - edge(from))} rows`, tone: "--gold", row: i, col, id: `${i} ${from}` });
        return v > 0 && s("rect", { x: at, y, width, height: tall, style: { fill: ink("--gold"), "fill-opacity": (0.15 + 0.85 * v).toFixed(3) } });
      }), view.values !== false && s("text", { class: "value", x: right + 6, y: y + tall / 2 + 4 * t }, pct(r.share, 0))];
  });
  const at = ticks(x, 5);
  return { height: bottom + 36 * t, box: [left, 0, right, bottom], targets, axes: {}, tones: [["Blank", "--gold"]], can: { values: true },
    marks: [marks, at.map((v) => s("text", { x: x(v), y: bottom + 16 * t, "text-anchor": "middle" }, short(v))), s("text", { class: "name", x: (left + right) / 2, y: bottom + 32 * t, "text-anchor": "middle" }, "Rows")] };
});

/** A share as a small bar for a table cell. */
export const shareMark = (share, tone = "--c1") => s("svg", { class: "plot", viewBox: "0 0 60 12", style: { width: "60px" }, "aria-hidden": "true" },
  s("rect", { x: 0, y: 2, width: Math.max(share > 0 ? 1 : 0, 60 * Math.min(1, share)), height: 8, rx: 2, style: color(tone) }));

const named = (g) => `${clip(g.name, 20)} (${num(g.rows)})`;
/** Where the dots of a swarm lie: by value, each as near the middle as it can without touching another one. */
function side(xs, wide) {
  const placed = [];
  return xs.map((at) => {
    const near = placed.filter((p) => at - p.x < wide), tries = [0, ...near.flatMap((p) => { const up = Math.sqrt(wide ** 2 - (at - p.x) ** 2) + 1e-6; return [p.y + up, p.y - up]; })];
    const free = tries.filter((y) => near.every((p) => (at - p.x) ** 2 + (y - p.y) ** 2 >= wide ** 2)).sort((a, b) => Math.abs(a) - Math.abs(b))[0];
    placed.push({ x: at, y: free });
    return free;
  });
}
/**
 * One lane per group with its shape or its rows. groups: [{name, rows, q1, median, q3, min, max, shape: [[value, 0 to 1]],
 * points: [value]}]. `form`: "violin" mirrors the shape, "ridges" lets it stand on a line and reach into the lane above,
 * "strip" shakes the rows a little, "swarm" sets them side by side.
 */
export const lanes = (title, groups, label, { by = "", form = "violin" } = {}) => plot(form === "ridges" ? "Ridges" : form === "violin" ? "Violins" : "Rows in strips", title, (view) => {
  const t = view.text ?? 1, wide = view.wide ?? 640, size = view.size ?? 1, ridges = form === "ridges", head = (by ? 20 : 4) * t + (ridges ? 26 * t : 0), alone = groups.length === 1 ? 2.5 : 1;
  const list = ORDERS[view.order] ? groups.map((g) => ({ ...g, label: g.name, value: g.median })).sort(ORDERS[view.order]) : groups;
  const left = Math.min(220, 16 + longest([by, ...groups.map(named)], 32) * LETTER) * t, right = wide - 16, targets = [];
  const whole = padded(groups.flatMap((g) => [g.min, g.max]), 0.03), x = Object.assign(axis(...(view.x ?? whole), left, right), { whole, kind: "number", words: view.xLabel ?? label });
  // A swarm takes the height that it needs. Without room for all of its lanes, all of them become strips.
  const within = (g) => g.points.filter((v) => v >= x.low && v <= x.high).map(x), usual = (ridges ? 34 : 56) * t * alone, tallest = Math.max(480, view.tall ?? 0) * t;
  const swarms = form === "swarm" ? list.map((g) => side(within(g), 5.4 * size)) : [], need = Math.max(usual, ...swarms.map((ups) => (2 * Math.max(3, ...ups.map(Math.abs)) + 8) / 0.84));
  const crowded = need * list.length > tallest, lane = crowded ? usual : need;
  const step = Math.max(lane, view.tall ? (view.tall - 42 * t - head) / list.length : 0), bottom = head + list.length * step, height = bottom + 42 * t, box = [left, head, right, bottom];
  const drawn = list.map((g, i) => {
    const middle = head + (i + 0.5) * step, room = step * 0.84, base = ridges ? head + (i + 1) * step - 4 * t : middle, high = ridges ? step * (list.length > 1 ? 1.6 : 0.9) : room / 2;
    const at = (v) => Math.max(left, Math.min(right, x(v))), words = `${by ? `${by} = ` : ""}${g.name} (${num(g.rows)} rows)`;
    // On a ridge an upright line follows the pointer. The other forms are read as a whole lane.
    if (ridges && g.shape.length) targets.push(...g.shape.filter(([v]) => v >= x.low && v <= x.high).map(([v, k, share], col, all) => {
      const from = col ? (x(all[col - 1][0]) + x(v)) / 2 : left, to = col < all.length - 1 ? (x(all[col + 1][0]) + x(v)) / 2 : right;
      return { box: [from, base - step, to - from, step], at: [x(v), base - k * high], line: [base - k * high, base], row: i, col, id: `lane ${g.name} ${v}`, tone: "--c1", pick: g.pick, tip: `${words}\n${label} ${num(v)}\n${pct(share)} of its rows up to here\nmiddle value ${num(g.median)}` };
    }));
    else targets.push({ box: [0, middle - step / 2, wide, step], at: [at(g.median), middle], row: i, col: 0, id: `lane ${g.name}`, tone: "--c1", pick: g.pick, tip: `${words}\nmiddle value ${num(g.median)}\nmiddle half ${num(g.q1)} to ${num(g.q3)}\nfrom ${num(g.min)} to ${num(g.max)}` });
    if (g.shape.length) {
      const top = g.shape.map(([v, k], n) => `${n ? "L" : "M"}${x(v)},${base - k * high}`).join(""), path = `${top}${ridges ? `L${x(g.shape.at(-1)[0])},${base}H${x(g.shape[0][0])}` : g.shape.toReversed().map(([v, k]) => `L${x(v)},${base + k * high}`).join("")}z`;
      const tall = (v) => { const k = Math.max(1, g.shape.findIndex(([a]) => a >= v)), [[a, p], [b, q]] = [g.shape[k - 1], g.shape[k]]; return (p + ((q - p) * (v - a)) / (b - a || 1)) * high; };
      const stroke = (v, part, width) => s("path", { d: `M${x(v)},${base - tall(v) * part}V${ridges ? base : base + tall(v) * part}`, style: { stroke: "var(--ink)" }, "stroke-width": width * size });
      return [ridges && s("path", { d: path, style: { fill: "var(--bg)" } }), s("path", { d: path, style: { ...color("--c1"), stroke: ink("--c1") }, "fill-opacity": 0.24, "stroke-width": 1.5 * size, "stroke-linejoin": "round" }), stroke(g.q1, 0.55, 1.2), stroke(g.q3, 0.55, 1.2), stroke(g.median, 1, 2.5)];
    }
    const values = g.points.filter((v) => v >= x.low && v <= x.high), places = values.map(x), swarm = form === "swarm" && !crowded;
    const ups = swarm ? swarms[i] : values.map((_, k) => (((k * 0.618) % 1) - 0.5) * room * 0.7);
    values.forEach((v, k) => targets.push({ x: places[k], y: middle + ups[k], near: true, row: i, col: k + 1, id: `row ${g.name} ${k}`, tone: "--c1", tip: `${label} ${num(v)}\n${by ? `${by} = ` : ""}${g.name}\none row` }));
    return [places.map((p, k) => s("circle", { cx: p, cy: middle + ups[k], r: 2.6 * size, style: color("--c1"), "fill-opacity": swarm ? 0.85 : 0.55 })),
      s("path", { d: `M${x(g.median)},${middle - room / 2.4}V${middle + room / 2.4}`, style: { stroke: "var(--ink)" }, "stroke-width": 2.5 * size })];
  });
  return {
    height, box, targets, axes: { x }, tones: [["Lanes", "--c1"]], can: { order: groups.length > 1, size: true, tall: true },
    marks: [ticks(x, 5).map((v) => [view.grid !== false && s("path", { class: "grid", d: `M${x(v)},${head}V${bottom}` }), s("text", { x: x(v), y: bottom + 16 * t, "text-anchor": "middle" }, short(v))]),
      by && s("text", { class: "name", x: 4, y: 12 * t }, clip(by, 26)), crowded && s("text", { class: "value", x: right, y: 12 * t, "text-anchor": "end" }, "Too many rows to sit side by side, so they overlap."),
      list.map((g, i) => s("text", { x: left - 10, y: head + (i + (ridges ? 0.86 : 0.5)) * step + 4 * t, "text-anchor": "end" }, named(g))),
      inside([left - 4, 0, right + 4, bottom], drawn), references(view, { x }, box), s("text", { class: "name", x: (left + right) / 2, y: height - 6, "text-anchor": "middle" }, x.words)],
  };
});

/** Lines around the fullest places of two numbers. given: {rings: [{share, lines: [[[x, y]]]}], top, x_ends, y_ends}, the innermost ring first. */
export const contourLines = (title, given, labels) => plot("Contour lines", title, (view) => {
  const { x, y, box, height, parts, most, within, t } = frame(view, given.x_ends, given.y_ends, 400, labels), size = view.size ?? 1, targets = [];
  const [tx, ty] = given.top, add = (px, py, tip) => within(px, py) && targets.push({ x: px, y: py, tip, tone: "--c1", row: 0 });
  add(x(tx), y(ty), `the fullest place\n${labels.x} about ${num(tx)}\n${labels.y} about ${num(ty)}`);
  const rings = given.rings.toReversed().map((ring) => {
    const path = ring.lines.map((line) => `${line.map(([a, b], i) => `${i ? "L" : "M"}${x(a)},${y(b)}`).join("")}z`).join("");
    return s("path", { d: path, "fill-rule": "evenodd", style: { ...color("--c1"), stroke: ink("--c1") }, "fill-opacity": 0.14, "stroke-width": 1.6 * size, "stroke-linejoin": "round" });
  });
  const names = given.rings.map((ring) => {
    const [a, b] = ring.lines[0].reduce((best, p) => (p[1] > best[1] ? p : best)), px = x(a), py = y(b);
    return within(px, py) && s("text", { class: "value halo", x: px, y: Math.max(py + 4 * t, box[1] + 10 * t), "text-anchor": "middle" }, pct(ring.share, 0));
  });
  // Every place inside the lines names the innermost one around it.
  const crosses = (line, a, b) => line.filter(([x1, y1], i) => { const [x2, y2] = line[(i + 1) % line.length]; return y1 > b !== y2 > b && a < x1 + ((b - y1) * (x2 - x1)) / (y2 - y1); }).length;
  for (let py = box[1] + 7, row = 1; py < box[3]; py += 14, row++) for (let px = box[0] + 7, col = 0; px < box[2]; px += 14, col++) {
    const ring = given.rings.find((one) => one.lines.reduce((all, line) => all + crosses(line, x.back(px), y.back(py)), 0) % 2);
    if (ring) targets.push({ x: px, y: py, row, col, id: `place ${row} ${col}`, tone: "--c1", tip: `${pct(ring.share, 0)} of the rows\nlie inside this line` });
  }
  return { height, box, axes: { x, y }, targets, tones: [["Lines", "--c1"]], can: { size: true, tall: true }, marks: [parts, inside(box, rings, within(x(tx), y(ty)) && s("path", { d: `M${x(tx) - 5},${y(ty)}h10M${x(tx)},${y(ty) - 5}v10`, style: { stroke: "var(--ink)" }, "stroke-width": 1.6 })), names, most] };
});
