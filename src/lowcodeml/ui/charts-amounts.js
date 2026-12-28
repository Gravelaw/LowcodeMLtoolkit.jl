// What the charts of amounts.py look like: areas, slopes, dots with their distance, answers around a middle, bubbles,
// a calendar, a treemap, a pie and every pair of a few numbers. Each works as those in charts.js do.
import { num, pct, s } from "./core.js";
import { frame, inside, ORDERS, references, seen } from "./charts.js";
import { LETTER, THIN, bubble, clip, laneName, lanePlaces, nameBelow, namesAre, numbersBelow, plate, plateWide, shade, stacked, steps, stripe } from "./chart-parts.js";
import { axis, color, ink, padded, plot, short, ticks } from "./chart-plot.js";

const signed = (v) => `${v > 0 ? "+" : ""}${num(v)}`;
const ring = (cx, cy, r, tone) => s("circle", { cx, cy, r, style: { fill: "var(--bg)", stroke: ink(tone) }, "stroke-width": 2.5 });
const brief = (v) => short(+v.toPrecision(4));
const wordsWide = (text, t) => String(text).length * LETTER * t;

/** A path through the places, with a gap where there is none. A place by itself becomes a short line of this width. */
const along = (places, wide) => places.map((p, i) => p && `${places[i - 1] ? "L" : "M"}${p[0]},${p[1]}`).filter(Boolean).join("") + (wide && places[0] ? `h${wide}` : "");

/**
 * Parts on top of each other over time. given: {places, series: [{name, values, tone}], share}. The part that changes
 * least lies at the bottom, because only its top line has a level base.
 */
export const areas = (title, { places, series, share }, labels) => plot("Area chart", title, (view) => {
  const calm = ({ values }) => { const mean = values.reduce((a, b) => a + b, 0) / values.length || 1; return Math.sqrt(values.reduce((a, v) => a + (v - mean) ** 2, 0) / values.length) / mean; };
  const own = series.filter((one) => seen(view, one.tone)), rest = own.filter((one) => one.tone === "--c-rest"), kept = [...own.filter((one) => one.tone !== "--c-rest").sort((a, b) => calm(a) - calm(b)), ...rest];
  const totals = places.map((_, i) => kept.reduce((all, one) => all + one.values[i], 0)), part = (one, i) => (share ? (totals[i] ? one.values[i] / totals[i] : 0) : one.values[i]);
  const highest = ([a, b]) => { let most = 0; for (let i = Math.max(0, Math.floor(a)); i <= Math.min(places.length - 1, Math.ceil(b)); i++) most = Math.max(most, totals[i]); return share ? [0, 100] : [0, most * 1.04 || 1]; };
  const { x, y, box, height, parts, most } = frame(view, [0, Math.max(places.length - 1, 1)], highest([0, places.length]), 300, labels, { names: places, yOf: highest });
  const at = (v) => y(share ? 100 * v : v), first = Math.max(0, Math.floor(x.low)), last = Math.min(places.length - 1, Math.ceil(x.high)), every = Array.from({ length: last - first + 1 }, (_, k) => first + k);
  let under = new Map(every.map((i) => [i, 0]));
  const dots = new Map(every.map((i) => [i, []])), wide = places.length === 1 ? 24 : 0; // one period alone still needs a visible area
  const layers = kept.map((one) => {
    const over = new Map(every.map((i) => [i, under.get(i) + part(one, i)]));
    for (const i of every) dots.get(i).push({ y: at(over.get(i)), tone: one.tone });
    const edge = (ends, back) => (back ? every.toReversed() : every).map((i) => `${x(i) + (back ? wide : 0)},${at(ends.get(i))}`).join("L"), d = `M${edge(over)}L${wide ? `${x(0) + wide},${at(over.get(0))}L` : ""}${edge(under, true)}z`;
    const low = under, middle = (i) => at((low.get(i) + over.get(i)) / 2), thick = (i) => at(low.get(i)) - at(over.get(i));
    under = over;
    return [s("path", { d, style: { ...color(one.tone), stroke: "var(--bg)" }, "stroke-width": 1.5, "stroke-linejoin": "round" }), stripe(one.tone, along(every.map((i) => thick(i) >= THIN && [x(i), middle(i)]), wide), Infinity)];
  });
  const said = (one, i) => `${one.name ? `${one.name}: ` : ""}${num(one.values[i])}${kept.length > 1 && totals[i] ? ` (${pct(one.values[i] / totals[i], 0)})` : ""}`, order = kept.toReversed();
  return {
    height, box, axes: { x, y }, pick: "x", fills: true, can: { tall: true }, tones: [["Area", "--c1"]],
    targets: every.filter((i) => x(i) >= box[0] - 1 && x(i) <= box[2] + 1).map((i, col) => ({ x: x(i), y: at(under.get(i)), dots: dots.get(i), row: 0, col, id: places[i], keys: [null, ...(kept.length > 1 ? [null] : []), ...order.map((one) => ({ tone: one.tone }))],
      tip: [places[i], kept.length > 1 && `all together: ${num(totals[i])}`, ...order.map((one) => said(one, i))].filter(Boolean).join("\n") })),
    marks: [parts, inside(box, layers), most],
  };
});

/** How far a place is from a line between two others, squared. */
const toLine = ([ax, ay], [bx, by]) => (px, py) => {
  const k = Math.max(0, Math.min(1, ((px - ax) * (bx - ax) + (py - ay) * (by - ay)) / ((bx - ax) ** 2 + (by - ay) ** 2 || 1)));
  return (ax + k * (bx - ax) - px) ** 2 + (ay + k * (by - ay) - py) ** 2;
};
/** Heights for words that would lie on each other: each moves just far enough, and all stay in between the ends. */
function spreadOut(wanted, gap, low, high) {
  const order = wanted.map((y, i) => [y, i]).sort((a, b) => a[0] - b[0]), out = [];
  let last = low - gap;
  for (const one of order) last = one[0] = Math.max(one[0], last + gap);
  let next = high + gap;
  for (const one of order.toReversed()) next = one[0] = Math.min(one[0], next - gap);
  for (const [y, i] of order) out[i] = y;
  return out;
}

/** A line per label from one moment to another. lines: [{name, values: [a, b], rows, pick}], ends: the two moments. */
export const slopes = (title, lines, ends, { by, measure }) => plot("Slope chart", title, (view) => {
  const t = view.text ?? 1, wide = view.wide ?? 640, all = lines.flatMap((one) => one.values), [low, high] = padded(all, 0.05), little = (Math.max(...all) - Math.min(...all)) * 0.03;
  const toneOf = ({ values: [a, b] }) => (Math.abs(b - a) <= little ? "--c-rest" : b > a ? "--c1" : "--c2"), shown = lines.filter((one) => seen(view, toneOf(one)));
  const names = lines.map((one) => clip(one.name, 18)), room = Math.min(wide * 0.36, Math.max(...lines.map((one, i) => wordsWide(`${names[i]} ${brief(one.values[0])}`, t)), 40) + 18);
  const top = 42 * t, height = Math.max(view.tall ?? 0, top + Math.max(240, lines.length * 24) * t + 16), bottom = height - 16, left = room, right = wide - room, y = axis(...(view.y ?? [low, high]), bottom, top);
  const box = [left, top, right, bottom], targets = [], whole = [low, high], put = (k) => spreadOut(shown.map((one) => y(one.values[k])), 15 * t, top, bottom), [before, after] = [put(0), put(1)];
  Object.assign(y, { whole, kind: "number", words: view.yLabel ?? measure });
  const marks = shown.map((one, row) => {
    const [a, b] = one.values, tone = toneOf(one), from = [left, y(a)], to = [right, y(b)], name = clip(one.name, 18);
    targets.push({ x: right, y: y(b), away: toLine(from, to), dots: [{ x: left, y: y(a), tone }, { x: right, y: y(b), tone }], row, col: 0, id: one.name, tone, pick: one.pick, tip: `${by} = ${one.name}\n${ends[0]}: ${num(a)} (${num(one.rows[0])} rows)\n${ends[1]}: ${num(b)} (${num(one.rows[1])} rows)\nchange ${signed(b - a)}` });
    const word = (x, at, k) => s("text", { x, y: at[row] + 4 * t, "text-anchor": k ? "start" : "end" }, k ? `${brief(b)} ${name}` : `${name} ${brief(a)}`);
    return [s("path", { d: `M${from}L${to}`, fill: "none", style: { stroke: ink(tone) }, "stroke-width": 2 * (view.size ?? 1) }), s("circle", { cx: left, cy: y(a), r: 4, style: color(tone) }), s("circle", { cx: right, cy: y(b), r: 4, style: color(tone) }), word(left - 9, before, 0), word(right + 9, after, 1)];
  });
  return {
    height, box, targets, axes: {}, can: { tall: true, size: true, least: Math.round(top + lines.length * 24 * t + 16) },
    marks: [ends.map((name, k) => [s("path", { class: "axis", d: `M${k ? right : left},${top - 4}V${bottom + 4}` }), s("text", { class: "value", x: k ? right : left, y: top - 12 * t, "text-anchor": "middle" }, name)]), s("text", { class: "name", x: 4, y: 12 * t }, y.words), marks],
  };
});

/**
 * One or two dots on a line for each label. groups: [{name, values, n, pick}], ends: what the dots are. The first of
 * two is a ring. One dot alone stands on a line from zero.
 */
export const dots = (title, groups, ends, { by, measure }) => plot(groups[0]?.values?.length > 1 ? "Dumbbell chart" : "Lollipop chart", title, (view) => {
  const t = view.text ?? 1, wide = view.wide ?? 640, two = ends.length === 2, tones = two ? ["--c-rest", "--c1"] : ["--c1"], show = tones.map((tone) => seen(view, tone));
  const change = (g) => (g.values.every((v) => v != null) ? g.values.at(-1) - (two ? g.values[0] : 0) : null), list = ORDERS[view.order] ? groups.map((g) => ({ ...g, label: g.name, value: two ? change(g) : g.values[0] })).sort(ORDERS[view.order]) : groups;
  const known = groups.flatMap((g) => g.values).filter((v) => v != null), head = 20 * t, { step, bottom, height, left, least } = lanePlaces(view, list.length, [by, ...groups.map((g) => g.name)], { line: 25 * t, head, foot: 42 * t });
  const right = wide - 62 * t, whole = two ? padded(known, 0.06) : [Math.min(0, ...known), Math.max(0, ...known) || 1], room = two || whole[0] < 0 ? 58 * t : 0;
  const x = Object.assign(axis(...(view.x ?? whole), left + room, right), { whole, kind: "number", words: view.xLabel ?? measure }), box = [left + room, head, right, bottom], targets = [], r = 6 * (view.size ?? 1);
  const marks = list.map((g, i) => {
    const y = head + (i + 0.5) * step, [a, b] = g.values, there = g.values.map((v, k) => v != null && show[k] && v >= x.low && v <= x.high), moved = change(g);
    targets.push({ box: [0, y - step / 2, wide, step], at: [x(g.values.findLast((v) => v != null) ?? x.low), y], row: i, col: 0, id: g.name, tone: "--c1", pick: g.pick, tip: [`${by} = ${g.name}`, ...ends.map((end, k) => `${end}: ${g.values[k] == null ? "no value" : `${num(g.values[k])} (${num(g.n[k])} rows)`}`), two && moved != null && `difference ${signed(moved)}`].filter(Boolean).join("\n") });
    const start = two ? a : 0, end = two ? b : a, held = (v) => Math.max(box[0], Math.min(right, x(v))), up = end >= start, words = two ? moved != null && show.every(Boolean) && signed(+moved.toPrecision(3)) : short(a ?? 0);
    return [laneName(g.name, left - 10, y + 4 * t),
      (two ? show.every(Boolean) && moved != null : a != null) && s("path", { d: `M${held(start)},${y}H${held(end)}`, style: { stroke: ink(two ? "--c-rest" : "--c1") }, "stroke-width": two ? 3 : 2, "stroke-opacity": 0.6 }),
      two && there[0] && ring(x(a), y, r - 1, tones[0]), there.at(-1) && s("circle", { cx: x(two ? b : a), cy: y, r, style: color("--c1") }),
      view.values !== false && words && there.at(-1) && s("text", { class: "value", x: x(end) + (up ? r + 5 : -r - 5), y: y + 4 * t, "text-anchor": up ? "start" : "end" }, words)];
  });
  return {
    height, box, targets, axes: { x }, tones: [["Dots", "--c1"]], can: { values: true, order: groups.length > 1, size: true, tall: true, least },
    marks: [numbersBelow(view, x, head, bottom), !two && x.low <= 0 && x.high >= 0 && s("path", { class: "axis", d: `M${x(0)},${head}V${bottom}` }),
      namesAre(view, by), marks, references(view, { x }, box), nameBelow(x.words, box[0], right, height - 6)],
  };
});

/**
 * Shares of answers to the left and to the right of the middle one, which the zero line halves. given: {answers, middle,
 * groups: [{name, shares, rows, left, right, pick}]}.
 */
export const leaning = (title, { answers, middle, groups }, { by, of }) => plot("Likert chart", title, (view) => {
  const t = view.text ?? 1, wide = view.wide ?? 640, centre = middle == null ? -1 : answers.indexOf(middle), half = middle == null ? answers.length / 2 : centre, count = Math.max(half, answers.length - half - (middle == null ? 0 : 1));
  const look = answers.map((_, i) => (i === centre ? { tone: "--c-rest", strength: 0.55 } : i < half ? { tone: "--c2", strength: 1 - (i / count) * 0.6 } : { tone: "--c1", strength: 1 - ((answers.length - 1 - i) / count) * 0.6 }));
  // The key stands in the chart, because one colour in several strengths has one name for each strength.
  let kx = 4, ky = 12 * t;
  const key = answers.map((name, i) => {
    const long = wordsWide(clip(name, 30), t) + 30 * t;
    if (kx > 4 && kx + long > wide) [kx, ky] = [4, ky + 18 * t];
    const at = kx;
    kx += long;
    return [s("rect", { x: at, y: ky - 9 * t, width: 11 * t, height: 11 * t, rx: 2, style: color(look[i].tone), "fill-opacity": look[i].strength }), s("text", { x: at + 16 * t, y: ky }, clip(name, 30))];
  });
  const value = (g) => g.right - g.left, list = ORDERS[view.order] ? groups.map((g) => ({ ...g, label: g.name, value: value(g) })).sort(ORDERS[view.order]) : groups;
  const head = ky + 28 * t, places = lanePlaces(view, list.length, [by, ...groups.map((g) => g.name)], { line: 32 * t, head, foot: 42 * t }), { step, bottom, height, least } = places, tall = Math.min(step - 10 * t, 34 * t);
  const left = places.left + 40 * t, right = wide - 44 * t, split = (g) => (centre < 0 ? 0 : g.shares[centre] / 2), most = Math.max(...groups.map((g) => Math.max(g.left, g.right) + split(g)), 0.05);
  const x = axis(-most, most, left, right), targets = [], box = [left, head, right, bottom];
  const marks = list.map((g, row) => {
    const y = head + row * step + (step - tall) / 2;
    const ends = stacked(g.shares, -g.left - split(g)), from = ends[0][0], at = ends.at(-1)[1], parts = g.shares.map((share, i) => {
      const [a, b] = ends[i].map(x);
      if (!(share > 0)) return null;
      targets.push({ box: [a, y, Math.max(1, b - a), tall], row, col: i, id: `${g.name} ${answers[i]}`, tone: look[i].tone, pick: g.pick, tip: `${by} = ${g.name}\n${of} = ${answers[i]}\n${pct(share)} of ${num(g.rows.reduce((p, q) => p + q, 0))} rows\n${num(g.rows[i])} rows` });
      const text = pct(share, 0);
      return [s("rect", { x: a, y, width: Math.max(0.75, b - a - 1.5), height: tall, rx: 2, style: color(look[i].tone), "fill-opacity": look[i].strength }),
        view.values !== false && b - a > plateWide(text, t) + 6 && plate(text, (a + b) / 2, y + tall / 2, t)];
    });
    return [laneName(g.name, left - 46 * t, y + tall / 2 + 4 * t), parts, s("text", { class: "value", x: x(from) - 5, y: y + tall / 2 + 4 * t, "text-anchor": "end" }, pct(g.left, 0)), s("text", { class: "value", x: x(at) + 5, y: y + tall / 2 + 4 * t }, pct(g.right, 0))];
  });
  return {
    height, box, targets, axes: {}, tones: [["Right of the middle", "--c1"], ["Left of the middle", "--c2"], ...(centre < 0 ? [] : [["The middle", "--c-rest"]])], can: { values: true, order: groups.length > 1, tall: true, least },
    marks: [key, numbersBelow(view, x, head, bottom, (v) => pct(Math.abs(v), 0)),
      marks, s("path", { class: "axis", d: `M${x(0)},${head - 4}V${bottom}` }), nameBelow(`Share of the answers of each ${by}`, left, right, height - 6)],
  };
});

/** Circles whose area is a third number. points: [{x, y, size, tone, name, tip}], the largest first, so that small ones stay on top. */
export const bubbleChart = (title, points, labels) => plot("Bubble chart", title, (view) => {
  const shown = points.filter((p) => seen(view, p.tone)), { x, y, box, height, parts, within, most, t } = frame(view, padded(points.map((p) => p.x), 0.09), padded(points.map((p) => p.y), 0.12), 400, labels);
  const largest = Math.max(...points.map((p) => p.size)) || 1, targets = [], taken = [], names = [];
  const circles = shown.map((p) => {
    const cx = x(p.x), cy = y(p.y), r = Math.max(1.5, 22 * (view.size ?? 1) * Math.sqrt(p.size / largest));
    // Inside two circles the smaller one is meant.
    if (within(cx, cy)) targets.push({ x: cx, y: cy, away: (px, py) => Math.max(0, Math.hypot(px - cx, py - cy) - r) ** 2 + r / 100, row: 0, tone: p.tone, tip: p.tip });
    if (p.name && within(cx, cy)) {
      const words = clip(p.name, 22), w = wordsWide(words, t), left = cx + r + 4 + w > box[2] + 12 ? cx - r - 4 - w : cx + r + 4, area = [left, cy - 7 * t, left + w, cy + 7 * t];
      if (!taken.some((o) => area[0] < o[2] && o[0] < area[2] && area[1] < o[3] && o[1] < area[3])) {
        taken.push(area);
        names.push(s("text", { class: "halo", x: left, y: cy + 4 * t }, words));
      }
    }
    return bubble(cx, cy, r, p.tone);
  });
  return { height, box, axes: { x, y }, targets: targets.sort((a, b) => a.x - b.x).map((one, col) => ({ ...one, col })), tones: [["Bubbles", "--c1"]], can: { size: true, tall: true }, marks: [parts, inside(box, circles), names, most] };
});

const DAY = 864e5, MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"], WEEKDAYS = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"];
/** A field for each day, a column for each week, a block for each year. days: [[2024-05-03, value or null, rows]]. */
export const calendar = (title, days, { measure, sunday, zero }) => plot("Calendar heatmap", title, (view) => {
  const t = view.text ?? 1, wide = view.wide ?? 640, found = new Map(days.map(([day, v, n]) => [day, [v, n]])), known = days.map((d) => d[1]).filter((v) => v != null), most = Math.max(...known, 0), least = Math.min(...known), under = least < 0, low = under || zero ? 0 : least, limit = under ? Math.max(most, -least) : most;
  const from = +days[0][0].slice(0, 4), to = +days.at(-1)[0].slice(0, 4), ends = [Date.parse(days[0][0]), Date.parse(days.at(-1)[0])], left = 38 * t, cell = Math.min(20, (wide - left - 4) / 54), head = 34 * t, block = head + 7 * cell + 12, height = (to - from + 1) * block + 34 * t, targets = [], empty = [];
  const shadeOf = (v) => shade(0.14 + 0.86 * Math.min(1, limit === low ? 1 : (Math.abs(v) - low) / (limit - low)), v < 0 ? "--c2" : "--c1"), field = (v, more) => s("rect", { ...more, rx: Math.min(2, cell / 5), style: shadeOf(v) });
  const years = Array.from({ length: to - from + 1 }, (_, k) => {
    const year = from + k, top = k * block + head, begins = Date.UTC(year, 0, 1), length = (Date.UTC(year + 1, 0, 1) - begins) / DAY, skip = (new Date(begins).getUTCDay() + (sunday ? 0 : 6)) % 7;
    const fields = Array.from({ length }, (_, i) => {
      const ms = begins + i * DAY, day = new Date(ms).toISOString().slice(0, 10), row = (skip + i) % 7, col = Math.floor((skip + i) / 7), x = left + col * cell, y = top + row * cell, [v, n] = found.get(day) ?? [null, 0];
      if (ms >= ends[0] && ms <= ends[1]) targets.push({ box: [x, y, cell, cell], row: k * 7 + row, col, id: day, tone: "--c1", tip: `${WEEKDAYS[new Date(ms).getUTCDay()]}, ${day}\n${v == null ? (n ? "no value" : "no rows") : num(v)}${v != null && measure !== "rows" ? `\n${num(n)} rows` : v == null ? "" : " rows"}` });
      if (v == null) return void empty.push(`M${x + 1},${y + 1}h${cell - 2}v${cell - 2}h${2 - cell}z`);
      return field(v, { x: x + 0.75, y: y + 0.75, width: cell - 1.5, height: cell - 1.5 });
    });
    const months = MONTHS.map((name, m) => s("text", { x: left + Math.ceil((skip + (Date.UTC(year, m, 1) - begins) / DAY) / 7) * cell, y: top - 5 * t }, name));
    const names = [1, 3, 5].map((d) => s("text", { x: left - 5, y: top + (sunday ? d + 0.5 : d - 0.5) * cell + 3.5 * t, "text-anchor": "end" }, WEEKDAYS[d].slice(0, 3)));
    return [s("text", { class: "value", x: 4, y: top - 19 * t }, String(year)), months, names, fields];
  });
  const base = height - 26 * t, low_ = under ? -limit : low, scale = Array.from({ length: 9 }, (_, k) => low_ + (k * (limit - low_)) / 8);
  return {
    height, box: [left, 0, left + 54 * cell, height - 34 * t], targets, axes: {}, tones: under ? [["Above zero", "--c1"], ["Below zero", "--c2"]] : [["Days", "--c1"]],
    marks: [years, s("path", { class: "empty", d: empty.join("") }), steps(scale.map(shadeOf), { x: left, y: base, gap: 1 }), s("text", { x: left, y: height - 3 }, short(low_)), s("text", { x: left + 9 * 16, y: height - 3, "text-anchor": "end" }, short(limit)), s("text", { x: left + 9 * 16 + 12, y: base + 9 }, measure)],
  };
});

/** Nearly square fields for these parts, largest first, that fill a box: [[x, y, width, height]]. */
export function squares(values, [x, y, width, height]) {
  const out = [], total = values.reduce((a, b) => a + b, 0), sizes = values.map((v) => (v / total) * width * height);
  let i = 0;
  while (i < sizes.length) {
    const side = Math.min(width, height), worst = (row) => { const sum = row.reduce((a, b) => a + b, 0); return Math.max((side ** 2 * Math.max(...row)) / sum ** 2, sum ** 2 / (side ** 2 * Math.min(...row))); };
    const row = [sizes[i++]];
    while (i < sizes.length && worst([...row, sizes[i]]) <= worst(row)) row.push(sizes[i++]);
    const thick = row.reduce((a, b) => a + b, 0) / side || 0;
    let at = 0;
    for (const size of row) {
      const long = size / thick || 0;
      out.push(width >= height ? [x, y + at, thick, long] : [x + at, y, long, thick]);
      at += long;
    }
    if (width >= height) [x, width] = [x + thick, Math.max(0, width - thick)];
    else [y, height] = [y + thick, Math.max(0, height - thick)];
  }
  return out;
}

/** Parts by their area. given: {fields: [{name, value, rows, group, upper, pick}], groups, total}. With groups, each has its own part of the chart. */
export const treemap = (title, { fields, groups, total }, { by, split, rows }) => plot("Treemap", title, (view) => {
  const t = view.text ?? 1, wide = view.wide ?? 640, height = view.tall ?? 380, TONES = ["--c1", "--c2", "--c3", "--c-rest"], targets = [];
  const parts = (groups.length ? groups : [null]).map((name, k) => ({ name, k, own: fields.filter((f) => f.group === k).sort((a, b) => b.value - a.value) })).filter((g) => g.own.length && seen(view, TONES[g.k])).map((g) => ({ ...g, sum: g.own.reduce((a, f) => a + f.value, 0) })).sort((a, b) => b.sum - a.sum);
  const room = squares(parts.map((g) => g.sum), [0, 0, wide, height]), fits = (text, w) => { const most = Math.floor((w - 10 * t) / (LETTER * t)); return text.length <= most || most >= 8 ? clip(text, most) : null; };
  const marks = parts.map((g, row) => {
    const [x, y, w, h] = room[row], heading = g.name && h > 44 * t && (w > wordsWide(g.name, t) + 50 * t ? `${g.name} ${pct(g.sum / total, 0)}` : fits(g.name, w)), head = heading ? 20 * t : 0, tone = TONES[g.k];
    return [heading && s("text", { class: "value", x: x + 5, y: y + 14 * t }, heading), squares(g.own.map((f) => f.value), [x, y + head, w, h - head]).map(([a, b, c, d], col) => {
      const f = g.own[col], name = d > 20 * t && fits(f.name, c), share = pct(f.value / total, f.value / total < 0.1 ? 1 : 0);
      targets.push({ box: [a, b, c, d], row, col, id: `${f.upper ?? ""} ${f.name}`, tone, pick: f.pick, tip: [f.upper != null && `${by} = ${f.upper}`, f.more ? f.name : `${split ?? by} = ${f.name}`, `${num(f.value)}, ${pct(f.value / total)} of all`, !rows && `${num(f.rows)} rows`].filter(Boolean).join("\n") });
      return [s("rect", { x: a + 1, y: b + 1, width: Math.max(0.5, c - 2), height: Math.max(0.5, d - 2), rx: 3, style: { ...color(tone), stroke: ink(tone) }, "fill-opacity": 0.24, "stroke-width": 1 }), name && s("text", { x: a + 6, y: b + 16 * t }, name), name && d > 36 * t && c > 44 * t && s("text", { class: "value", x: a + 6, y: b + 31 * t }, share)];
    })];
  });
  return { height, box: [0, 0, wide, height], targets, axes: {}, tones: [["Fields", "--c1"]], can: { tall: true }, marks };
});

const STRENGTHS = [1, 0.72, 0.5, 0.34, 0.2];
/** A slice between two shares of the turn, from twelve o'clock on: its outline, the line of its outer edge, and the gap before it. */
function slice(cx, cy, outer, inner, from, to) {
  const at = (r, share) => { const turn = 2 * Math.PI * share; return `${(cx + r * Math.sin(turn)).toFixed(2)},${(cy - r * Math.cos(turn)).toFixed(2)}`; };
  const end = Math.min(to, from + 0.99999), half = (from + end) / 2; // two arcs each, so that one slice can be the whole circle
  const edge = `M${at(outer, from)}A${outer},${outer} 0 0 1 ${at(outer, half)}A${outer},${outer} 0 0 1 ${at(outer, end)}`;
  return [`${edge}${inner ? `L${at(inner, end)}A${inner},${inner} 0 0 0 ${at(inner, half)}A${inner},${inner} 0 0 0 ${at(inner, from)}` : `L${cx},${cy}`}z`, edge, `M${at(inner, from)}L${at(outer + 1.5, from)}`];
}
/**
 * A few shares of a circle, each with its name and share beside it. given: {fields: [{name, value, rows, more, pick}],
 * total}, the largest first. With `ring` the total stands in the middle. One colour, weaker for smaller shares.
 */
export function pie(title, { fields, total }, { by, measure, rows, ring }) {
  const svg = plot(ring ? "Doughnut chart" : "Pie chart", title, (view) => {
    const t = view.text ?? 1, wide = view.wide ?? 640, height = view.tall ?? Math.round(Math.min(330 * t, Math.max(230, wide * 0.55))), cx = wide / 2, cy = height / 2;
    const outer = Math.min(height / 2 - 22 * t, wide * (wide < 480 ? 0.19 : 0.23)), inner = ring ? outer * 0.62 : 0, elbow = outer + 10, targets = [], labels = [];
    const letters = Math.floor((wide / 2 - elbow - 16) / (LETTER * t)), oneLine = letters >= 20, line = (oneLine ? 18 : 34) * t;
    const parts = stacked(fields.map((f) => f.value / total)).map(([from, to], i) => ({ ...fields[i], from, to, share: to - from, tone: fields[i].more ? "--c-rest" : "--c1", strength: fields[i].more ? 0.45 : STRENGTHS[i] ?? STRENGTHS.at(-1) })).filter((f) => f.value > 0);
    const slices = parts.map((f, col) => {
      const [d, edge, gap] = slice(cx, cy, outer, inner, f.from, f.to), turn = Math.PI * (f.from + f.to), middle = (outer + inner) / 2 + (ring ? 0 : outer * 0.15), whole = parts.length === 1;
      labels.push({ f, right: Math.sin(turn) >= 0, start: [cx + outer * Math.sin(turn), cy - outer * Math.cos(turn)], y: cy - elbow * Math.cos(turn) });
      targets.push({ path: d, at: [cx + middle * Math.sin(turn), cy - middle * Math.cos(turn)], row: 0, col, id: f.more ? "" : f.name, tone: f.tone, pick: f.pick,
        holds: (x, y) => { const far = Math.hypot(x - cx, y - cy), share = (Math.atan2(x - cx, cy - y) / (2 * Math.PI) + 1) % 1; return far <= outer && far >= inner && (whole || (share >= f.from && share < f.to)); },
        tip: [f.more ? `${f.name}, ${num(f.more)} together` : `${by} = ${f.name}`, `${num(f.value)}, ${pct(f.share)} of all`, !rows && `${num(f.rows)} rows`].filter(Boolean).join("\n") });
      return [s("path", { d, style: color(f.tone), "fill-opacity": f.strength }), s("path", { d: edge, fill: "none", style: { stroke: ink(f.tone) }, "stroke-width": 1.5 }), !whole && s("path", { d: gap, style: { stroke: "var(--bg)" }, "stroke-width": 3 })];
    });
    const names = view.values !== false && [true, false].flatMap((right) => {
      const own = labels.filter((one) => one.right === right), places = spreadOut(own.map((one) => one.y), line, line / 2, height - line / 2), way = right ? 1 : -1;
      return own.map(({ f, start }, i) => {
        const y = places[i], x = cx + way * elbow, anchor = right ? "start" : "end", to = x + way * 14, share = pct(f.share, f.share < 0.1 ? 1 : 0), name = clip(String(f.name), oneLine ? letters - share.length - 1 : letters);
        return [s("path", { class: "tree", d: `M${start}L${x},${y}h${way * 9}` }), oneLine ? s("text", { class: "value", x: to, y: y + 4 * t, "text-anchor": anchor }, `${name} ${share}`)
          : [s("text", { x: to, y: y - 3 * t, "text-anchor": anchor }, name), s("text", { class: "value", x: to, y: y + 12 * t, "text-anchor": anchor }, share)]];
      });
    });
    const said = clip(rows ? "rows" : measure.toLowerCase(), Math.floor((2 * inner - 12) / (LETTER * t)));
    return { height, box: [0, 0, wide, height], targets, axes: {}, tones: [["Shares", "--c1"], ...(parts.some((f) => f.more) ? [["All others", "--c-rest"]] : [])], can: { tall: true, values: true },
      marks: [slices, names, ring && [s("text", { class: "total", x: cx, y: cy + 3 * t, "text-anchor": "middle" }, brief(total)), s("text", { x: cx, y: cy + 21 * t, "text-anchor": "middle" }, said)]] };
  });
  svg.classList.add("fits-a-phone");
  return svg;
}

/**
 * Every pair of a few numbers: rows below the diagonal, how each number is spread on it, and how strongly the pair goes
 * together above it. given: {columns, points: [[value of each column]], spread: [{edges, counts, rows}], pairs}.
 */
export const matrix = (title, { columns, points, spread, pairs }) => plot("Scatter matrix", title, (view) => {
  const t = view.text ?? 1, wide = view.wide ?? 640, k = columns.length, left = 46 * t, size = Math.min(210, (wide - left - 4) / k), gap = 6, side = size - gap, height = k * size + 24 * t, targets = [];
  const ends = spread.map(({ edges }) => padded([edges[0], edges.at(-1)], 0.03)), across = (c) => axis(...ends[c], left + c * size, left + c * size + side), up = (c) => axis(...ends[c], c * size + side, c * size);
  const xs = columns.map((_, c) => across(c)), ys = columns.map((_, c) => up(c)), words = (scale) => ticks(scale, 3).slice(0, 3);
  const dotsOf = (p) => columns.flatMap((_, r) => columns.slice(0, r).map((_, c) => ({ x: xs[c](p[c]), y: ys[r](p[r]), tone: "--c1" })));
  const cells = columns.map((name, r) => columns.map((other, c) => {
    const x = left + c * size, y = r * size, middle = [x + side / 2, y + side / 2], field = s("rect", { class: "empty", x, y, width: side, height: side });
    if (r === c) {
      const { edges, counts, rows } = spread[c], most = Math.max(...counts), low = edges[0], high = edges.at(-1);
      targets.push({ box: [x, y, side, side], row: r, col: c, id: name, tone: "--c1", tip: `${name}\n${num(rows)} rows\nfrom ${num(low)} to ${num(high)}` });
      return [field, counts.map((n, i) => n > 0 && s("rect", { x: xs[c](edges[i]), y: y + side - (n / most) * (side - 24 * t), width: Math.max(0.75, xs[c](edges[i + 1]) - xs[c](edges[i]) - 0.75), height: (n / most) * (side - 24 * t), style: color("--c1") })), s("text", { class: "value", x: x + 6, y: y + 15 * t }, clip(name, Math.floor(side / (7.4 * t))))];
    }
    const pair = pairs.find((p) => [p.first, p.second].includes(name) && [p.first, p.second].includes(other));
    if (c > r) {
      targets.push({ box: [x, y, side, side], row: r, col: c, id: `${name} ${other}`, tone: "--c1", tip: `${name} and ${other}\nrank correlation ${pair.value == null ? "not defined" : num(pair.value, 2)}\n${num(pair.rows)} rows` });
      return [field, pair.value != null && s("rect", { x, y, width: side, height: side, style: shade(Math.abs(pair.value), pair.value < 0 ? "--c2" : "--c1") }), s("text", { class: "value on-cell", x: middle[0], y: middle[1] + 4 * t, "text-anchor": "middle" }, pair.value == null ? "–" : pair.value.toFixed(2))];
    }
    points.forEach((p, i) => targets.push({ x: xs[c](p[c]), y: ys[r](p[r]), dots: dotsOf(p), row: r, col: c + i / points.length, id: `${r} ${c} ${i}`, tone: "--c1", tip: `one row, in every field\n${other} ${num(p[c])}\n${name} ${num(p[r])}` }));
    return [field, points.map((p) => s("circle", { cx: xs[c](p[c]), cy: ys[r](p[r]), r: 2 * (view.size ?? 1), style: color("--c1"), "fill-opacity": 0.5 }))];
  }));
  const edge = columns.map((_, c) => [c < k - 1 && words(xs[c]).map((v) => s("text", { x: xs[c](v), y: k * size + 12 * t, "text-anchor": "middle" }, short(v))), c > 0 && words(ys[c]).map((v) => s("text", { x: left - 5, y: ys[c](v) + 4 * t, "text-anchor": "end" }, short(v)))]);
  return { height, box: [left, 0, left + k * size, k * size], targets, axes: {}, tones: [["Above zero", "--c1"], ["Below zero", "--c2"]], can: { size: true }, marks: [cells, edge] };
});
