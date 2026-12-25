// The base of every chart: scales, and a drawing that can be made again for another view.
import { num, s } from "./core.js";

/** The colour of a series. Readers can choose another one: it is then set on the chart as --mine-c1 and so on. */
export const ink = (tone) => `var(--mine${tone.slice(1)}, var(${tone}))`;
export const color = (tone) => ({ fill: ink(tone) });
export const short = (v) => (Math.abs(v) >= 10000 ? v.toLocaleString("en-US", { notation: "compact", maximumFractionDigits: 1 }) : num(+v.toPrecision(6), 6));

/** A function from values to positions, which also goes back and can move or zoom its range. */
export function axis(low, high, from, to, log = false) {
  const flat = log ? Math.log10 : (v) => v, full = log ? (v) => 10 ** v : (v) => v;
  const start = flat(low), span = flat(high) - start || 1;
  const at = (v) => (log && !(v > 0) ? from : from + ((flat(v) - start) / span) * (to - from));
  const back = (p) => full(start + ((p - from) / (to - from)) * span);
  /** The range after a zoom around position `p`, where less than 1 is closer, and a move by `by` positions. */
  const moved = ([a, b], p, factor, by = 0) => {
    const centre = flat(back(p)), shift = (by / (to - from)) * (flat(b) - flat(a));
    return [a, b].map((v) => full(centre + (flat(v) - centre) * factor - shift));
  };
  return Object.assign(at, { low, high, log, back, moved, flat, full });
}

const tidy = (v, step) => (Math.abs(v) < step / 1e6 ? 0 : +v.toPrecision(12));
export function ticks({ low, high, log }, count = 5) {
  if (!(high > low)) return [low];
  if (log && high / low > 20) {
    const out = [], decades = Math.log10(high / low), inner = decades < count / 2.5 ? [1, 2, 5] : [1], every = Math.max(1, Math.ceil(decades / count));
    for (let e = Math.floor(Math.log10(low)); e <= Math.log10(high); e += every) for (const m of inner) if (m * 10 ** e >= low && m * 10 ** e <= high) out.push(+(m * 10 ** e).toPrecision(3));
    return out;
  }
  const raw = (high - low) / count, base = 10 ** Math.floor(Math.log10(raw)), step = base * [1, 2, 2.5, 5, 10].find((m) => m * base >= raw * 0.999), out = [];
  for (let i = Math.ceil(low / step - 1e-9); i * step <= high + step * 1e-6 && out.length < 50; i++) out.push(tidy(i * step, step));
  return out;
}

/** The range of the values with some air around it. */
export const padded = (values, share = 0.04) => {
  let low = Infinity, high = -Infinity;
  for (const v of values) {
    if (v < low) low = v;
    if (v > high) high = v;
  }
  if (low > high) return [0, 1];
  const gap = (high - low || Math.abs(high) || 1) * share;
  return [low - gap, high + gap];
};

/** A short note beside a point: what it says, on a small sheet. */
export function label({ x, y, tip }, { wide, height, text = 1 }) {
  const words = tip.split("\n").map((w) => (w.length > 44 ? w.slice(0, 43) + "…" : w)), size = 11.5 * text, w = Math.max(...words.map((l) => l.length)) * 6.3 * text + 14, tall = words.length * size * 1.3 + 9;
  const left = Math.max(2, Math.min(wide - w - 2, x + 10)), top = Math.max(2, Math.min(height - tall - 2, y - tall - 8 < 2 ? y + 10 : y - tall - 8));
  return s("g", { class: "pin" }, s("path", { d: `M${x},${y}L${Math.max(left, Math.min(left + w, x))},${top > y ? top : top + tall}` }), s("rect", { x: left, y: top, width: w, height: tall, rx: 4 }),
    words.map((line, i) => s("text", { x: left + 7, y: top + 4 + size * (1.05 + i * 1.3), class: i ? "" : "value" }, line)));
}
export const centre = (t) => (t.at ? t.at : t.box ? [t.box[0] + t.box[2] / 2, t.box[1] + t.box[3] / 2] : [t.x, t.y]);

/** What a value is found by after the chart was drawn again. */
export const idOf = (t) => t.id ?? t.tip;

/**
 * A chart. `make(view)` returns what to draw and how to use it:
 * marks and height; targets: [{x, y, tip, tone, row, col}] or with `box` = [x, y, width, height] instead of x and y;
 * axes: {x, y} for those that can be zoomed; box: where the data is; tones: [[name, tone]] when there is no legend;
 * pick: "x" when only the horizontal place of the pointer counts; can: which settings make sense.
 */
export function plot(title, make) {
  const svg = s("svg", { class: "plot", role: "img", "aria-label": title });
  /** Draw into `into` and return what `make` said about it. */
  const draw = (view, into = svg) => {
    const made = make(view), wide = view.wide ?? 640;
    const pins = (view.pins ?? []).map((id) => made.targets.find((t) => idOf(t) === id)).filter(Boolean).map((t) => {
      const [x, y] = centre(t);
      return label({ x, y, tip: t.tip }, { wide, height: made.height, text: view.text });
    });
    into.setAttribute("viewBox", `0 0 ${wide} ${Math.ceil(made.height)}`);
    into.replaceChildren(s("g", null, made.marks), s("g", null, pins));
    return made;
  };
  svg.plot = { title, view: {}, draw, made: draw({}) };
  return svg;
}
