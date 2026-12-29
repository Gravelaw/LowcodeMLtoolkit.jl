// A map on borders that the user brought: every place with a value gets one of five colours, from pale to dark. With
// values below and above zero there are two colours, each pale near zero.
// The outlines come ready for the screen from the server (borders.py); nothing is loaded from the net.
import { num, s } from "./core.js";
import { clip, inside, LETTER } from "./charts.js";
import { shade } from "./chart-parts.js";
import { axis, plot, short } from "./chart-plot.js";

const PALE = [0.18, 0.38, 0.58, 0.79, 1], FOOT = 44, LEAST = 220, USUAL = 520;
/** The colour of a step. With fewer steps the palest and the darkest stay. */
const pale = (step, count, tone) => shade(PALE[count < 2 ? 2 : Math.round((step * 4) / (count - 1))], tone);

/** Around zero there are two colours, each stronger the further it is from zero. */
function colouring({ limits, turns }) {
  const count = limits.length + 1, zero = limits.indexOf(0) + 1;
  if (!turns) return (step) => pale(step, count);
  return (step) => (step < zero ? pale(zero - 1 - step, zero, "--c2") : pale(step - zero, count - zero));
}

const extent = (rings) => {
  const box = [Infinity, Infinity, -Infinity, -Infinity];
  for (const ring of rings) for (let i = 0; i < ring.length; i += 2) {
    box[0] = Math.min(box[0], ring[i]);
    box[1] = Math.min(box[1], ring[i + 1]);
    box[2] = Math.max(box[2], ring[i]);
    box[3] = Math.max(box[3], ring[i + 1]);
  }
  return box;
};
const size = ([left, top, right, bottom]) => (right - left) * (bottom - top);
/** Where the level line at this height crosses the outline. */
function crossings(rings, y) {
  const out = [];
  for (const ring of rings) for (let i = 0, j = ring.length - 2; i < ring.length; j = i, i += 2) {
    const [ax, ay, bx, by] = [ring[j], ring[j + 1], ring[i], ring[i + 1]];
    if (ay > y !== by > y) out.push(ax + ((y - ay) / (by - ay)) * (bx - ax));
  }
  return out.sort((a, b) => a - b);
}
/** A place inside the outline for a number or a note: the middle of the widest part, half way down its largest piece. */
function heart(rings) {
  const largest = rings.reduce((a, b) => (size(extent([b])) > size(extent([a])) ? b : a)), [left, top, right, bottom] = extent([largest]), at = crossings(rings, (top + bottom) / 2 + 0.01);
  let best = [left, right], wide = 0;
  for (let i = 0; i + 1 < at.length; i += 2) if (at[i + 1] - at[i] > wide && at[i] >= left - 1 && at[i + 1] <= right + 1) [best, wide] = [[at[i], at[i + 1]], at[i + 1] - at[i]];
  return [(best[0] + best[1]) / 2, (top + bottom) / 2, wide || right - left];
}

/** A limit with as few digits as tell it from the others. */
const rough = (limits) => {
  const cut = (digits) => limits.map((v) => Number(v.toPrecision(digits)));
  return cut([3, 4, 5, 6].find((digits) => new Set(cut(digits)).size === limits.length) ?? 7);
};
/** The ends of each colour in words: "up to 12", "12 to 15", "over 15". Zero belongs to the side above it, so "below 0". */
export const stepsOf = (all, say = short, limits = rough(all)) => {
  if (!limits.length) return ["one value"];
  const first = limits[0] === 0 ? "below 0" : `up to ${say(limits[0])}`, last = limits.at(-1) === 0 ? "0 and more" : `over ${say(limits.at(-1))}`;
  return [first, ...limits.slice(1).map((end, i) => `${say(limits[i])} to ${end === 0 ? "below 0" : say(end)}`), last];
};

/** `r` = {places: [{name, value, rows, step, at}], limits, outlines: {wide, high, rings, names}}. `say` writes a value. */
export function placesMap(title, r, { say = num, brief = short, measure, by }) {
  const { wide: width, high, rings, names } = r.outlines, colour = colouring(r), taken = new Set(r.places.flatMap((p) => p.at));
  const places = r.places.map((p, col) => ({ ...p, col, row: 0, rings: p.at.flatMap((i) => rings[i]) }));
  names.forEach((name, i) => taken.has(i) || places.push({ name: name || "No name", value: null, col: i, row: 1, rings: rings[i] }));
  for (const p of places) Object.assign(p, { box: extent(p.rings), heart: heart(p.rings) });
  return plot("Choropleth map", title, (view) => {
    const t = view.text ?? 1, wide = view.wide ?? 640, foot = FOOT * t, tall = view.tall ? view.tall - foot : Math.max(LEAST, Math.min(USUAL, ((wide - 8) * high) / width)), box = [4, 4, wide - 4, tall];
    // Both ways keep one scale, so that no place is stretched. The part that was asked for stands in the middle.
    const [x0, x1] = view.x ?? [0, width], [y0, y1] = view.y ?? [0, high], unit = Math.max((x1 - x0) / (box[2] - box[0]), (y1 - y0) / (box[3] - box[1]));
    const side = (from, to, low, top, whole) => ((middle, half) => Object.assign(axis(middle - half, middle + half, low, top), { whole: [Math.min(0, whole / 2 - half), Math.max(whole, whole / 2 + half)], kind: "sheet" }))((from + to) / 2, ((top - low) * unit) / 2);
    const x = side(x0, x1, box[0], box[2], width), y = side(y0, y1, box[1], box[3], high), f = (v) => v.toFixed(1);
    const seen = places.filter(({ box: [left, top, right, bottom] }) => right >= x.low && left <= x.high && bottom >= y.low && top <= y.high);
    const drawn = (p) => p.rings.map((ring) => {
      let d = "";
      for (let i = 0, last = [-9, -9]; i < ring.length; i += 2) {
        const at = [x(ring[i]), y(ring[i + 1])];
        if (i && Math.abs(at[0] - last[0]) + Math.abs(at[1] - last[1]) < 0.4) continue; // nobody would see this corner
        d += `${i ? "L" : "M"}${f(at[0])},${f(at[1])}`;
        last = at;
      }
      return `${d}z`;
    }).join("");
    const targets = [], words = [], same = new Map(); // all places of a colour are one shape, or thousands of them would be slow
    for (const p of seen) {
      const d = drawn(p), [cx, cy] = [x(p.heart[0]), y(p.heart[1])], [left, top, right, bottom] = p.box;
      const step = p.value == null ? "none" : p.step;
      same.has(step) ? same.get(step).push(d) : same.set(step, [d]);
      targets.push({
        x: Math.max(box[0], Math.min(box[2], cx)), y: Math.max(box[1], Math.min(box[3], cy)), row: p.row, col: p.col, path: d, tone: r.turns && p.value < 0 ? "--c2" : "--c1", pick: p.value == null ? undefined : p.pick,
        tip: `${p.name}\n${p.value == null ? "no value" : `${say(p.value)}\n${num(p.rows)} row${p.rows === 1 ? "" : "s"}`}`,
        away: (px, py) => {
          const [mx, my] = [x.back(px), y.back(py)];
          return mx < left || mx > right || my < top || my > bottom || crossings(p.rings, my).filter((at) => at < mx).length % 2 === 0 ? Infinity : 0;
        },
      });
      const text = p.value == null ? "" : brief(p.value);
      if (view.values && text && text.length * LETTER * t < p.heart[2] / unit && 12 * t < (bottom - top) / unit) words.push(s("text", { class: "value halo", x: cx, y: cy + 4 * t, "text-anchor": "middle" }, text));
    }
    const marks = [...same].map(([step, shapes]) => s("path", { class: step === "none" ? "empty land" : "land", d: shapes.join(""), "fill-rule": "evenodd", ...(step === "none" ? {} : { style: colour(step) }) }));
    const ends = stepsOf(r.limits, brief), field = 18 * t, base = tall + 14;
    let at = 4;
    const key = [...ends.map((end, k) => [end, { style: colour(k) }]), ...(places.some((p) => p.value == null) ? [["no value", { class: "empty land" }]] : [])].map(([end, look]) => {
      const from = at, long = field + 6 + end.length * LETTER * t + 14;
      at += long;
      return [from, long, end, look];
    });
    // On a narrow chart the key takes a second line.
    let line = 0, shift = 0;
    const legend = key.map(([from, long, end, look]) => {
      if (from - shift + long > wide && from > shift) [line, shift] = [line + 1, from - 4];
      const [left, top] = [from - shift, base + line * 17 * t];
      return [s("rect", { x: left, y: top, width: field, height: 11 * t, ...look }), s("text", { x: left + field + 6, y: top + 10 * t }, end)];
    });
    return {
      height: base + (line + 1) * 17 * t + 16 * t, box, axes: { x, y }, targets: targets.sort((a, b) => a.row - b.row || a.col - b.col), tones: r.turns ? [["Above zero", "--c1"], ["Below zero", "--c2"]] : [["Places", "--c1"]],
      can: { tall: true, least: LEAST, values: "off" }, hides: (name) => places.some((p) => p.name === name),
      marks: [inside(box, marks, words), legend, s("text", { class: "name", x: 4, y: base + (line + 1) * 17 * t + 11 * t }, clip(`${measure} by ${by}`, Math.floor(wide / (LETTER * t))))],
    };
  });
}
