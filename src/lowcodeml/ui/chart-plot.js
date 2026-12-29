// The base of every chart: scales, and a drawing that can be made again for another view.
import { noted } from "./chart-notes.js";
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

// ---- dates along an axis

const MINUTE = 6e4, DAY = 864e5, MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
// Round steps, finest first: [length, months]. Weeks start on a Monday; 1 January 1970 was a Thursday.
const STEPS = [...[1, 5, 15, 30, 60, 180, 360, 720].map((n) => [n * MINUTE]), [DAY], [2 * DAY], [7 * DAY, 0, 4 * DAY], ...[1, 3, 6, 12, 24, 60, 120, 240, 600].map((n) => [0, n])];
const floorDate = (ms, [length, months, from = 0]) => {
  if (length) return Math.floor((ms - from) / length) * length + from;
  const d = new Date(ms), all = d.getUTCFullYear() * 12 + d.getUTCMonth();
  return Date.UTC(1970, Math.floor(all / months) * months - 1970 * 12);
};
const read = new WeakMap();
/** The moments behind words such as 2025-02-03 21:30, 2025-02-03 or 2025-02. Null when one of them is no date. */
export function moments(names) {
  if (!names) return null;
  if (!read.has(names)) {
    const found = [];
    for (const name of names) {
      const m = /^(\d{4})-(\d\d)(?:-(\d\d)(?:[ T](\d\d):(\d\d)(?::(\d\d)(?:\.\d+)?)?)?)?$/.exec(name), ms = m ? Date.UTC(m[1], m[2] - 1, m[3] ?? 1, m[4] ?? 0, m[5] ?? 0, m[6] ?? 0) : NaN;
      if (!m || new Date(ms).getUTCMonth() !== m[2] - 1) break;
      found.push(ms);
    }
    read.set(names, found.length && found.length === names.length ? found : null);
  }
  return read.get(names);
}
/**
 * Words for ticks at these moments, [[place, words, below]]. What changes from tick to tick stands above. The day or
 * the year it belongs to stands below, once, where it begins.
 */
function dated(places, times) {
  const parts = times.map((ms) => new Date(ms).toISOString()), clock = parts.some((p) => p.slice(11, 16) !== "00:00"), days = parts.some((p) => p.slice(8, 10) !== "01");
  const month = (p) => MONTHS[p.slice(5, 7) - 1], day = (p) => `${Number(p.slice(8, 10))} ${month(p)}`, year = (p) => p.slice(0, 4);
  const yearly = !clock && !days && parts.every((p) => p.slice(5, 7) === "01"), above = clock ? (p) => p.slice(11, 16) : days ? day : yearly ? year : month, below = clock ? (p) => `${day(p)} ${year(p)}` : yearly ? () => "" : year;
  return parts.map((p, i) => [places[i], above(p), i && below(p) === below(parts[i - 1]) ? "" : below(p)]);
}
const LETTERS = 6.8, wordsWide = (text, t) => text.length * LETTERS * t;
/** Ticks whose words do not touch: of two that would, the later one goes. Words below may also run on to the right. */
export function apart(list, at, t, right) {
  const kept = [];
  let end = -Infinity, endBelow = -Infinity;
  for (const [v, text, below = ""] of list) {
    const wide = wordsWide(text, t), p = at(v), from = p + wide / 2 > right ? right - wide : p - wide / 2;
    if (from < end + 8 * t) continue;
    end = from + wide;
    const start = Math.min(from, right - wordsWide(below, t)), fits = below && start >= endBelow + 10 * t;
    if (fits) endBelow = start + wordsWide(below, t);
    kept.push({ x: from, text, below: fits ? below : "", belowAt: start });
  }
  return kept;
}
const allFit = (list, at, t, right) => {
  const kept = apart(list, at, t, right);
  return kept.length === list.length && kept.filter((k) => k.below).length === list.filter((k) => k[2]).length;
};

/** Ticks for places with names: round moments when the names are dates, else every so many places. */
export function placeTicks(names, at, t, right) {
  const from = Math.max(0, Math.ceil(at.low - 1e-9)), to = Math.min(names.length - 1, Math.floor(at.high + 1e-9)), times = moments(names);
  if (to < from) return [];
  const span = Array.from({ length: to - from + 1 }, (_, i) => from + i), most = (at(to) - at(from)) / (24 * t) + 1;
  if (times) {
    for (const step of STEPS) {
      const round = span.filter((i) => floorDate(times[i], step) === times[i]);
      if (round.length < 3 || round.length > most) continue;
      // Days that are missing would leave some ticks far apart, and then counting places reads better.
      // So do months of which only a few happen to begin on a Monday: an end without a tick is no longer than a gap.
      const gaps = round.slice(1).map((i, k) => i - round[k]), widest = Math.max(...gaps), ends = Math.max(round[0] - from, to - round.at(-1));
      if (widest > 2.2 * Math.min(...gaps) || ends > 1.2 * widest) continue;
      const list = dated(round, round.map((i) => times[i]));
      if (allFit(list, at, t, right)) return list;
    }
  }
  for (const every of everyFew(span.length)) {
    if (span.length / every > most) continue;
    const some = span.filter((_, i) => i % every === 0), list = times ? dated(some, some.map((i) => times[i])) : some.map((i) => [i, String(names[i])]);
    if (some.length === 1 || allFit(list, at, t, right)) return list;
  }
  return [];
}
function* everyFew(count) {
  for (let base = 1; ; base *= 10) for (const m of [1, 2, 3, 4, 5, 6, 8]) {
    yield m * base;
    if (m * base >= count) return;
  }
}
/** Ticks for an axis of moments in milliseconds. */
export function momentTicks(at, t, right) {
  for (const step of STEPS) {
    if (step[0] && (at.high - at.low) / step[0] > 100) continue;
    const list = [];
    for (let ms = floorDate(at.low, step), n = 0; ms <= at.high && n < 400; n++) {
      if (ms >= at.low) list.push(ms);
      const next = new Date(ms);
      ms = step[0] ? ms + step[0] : Date.UTC(next.getUTCFullYear(), next.getUTCMonth() + step[1]);
    }
    if (list.length < 2) break;
    const words = dated(list, list);
    if (allFit(words, at, t, right)) return words;
  }
  const middle = [at.low, at.high].map((ms) => Math.round(ms / 1000) * 1000);
  return middle.map((ms) => [ms, new Date(ms).toISOString().slice(0, at.high - at.low < 2 * DAY ? 16 : 10).replace("T", " ")]);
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
export function label({ x, y, tip, keys }, { wide, height, text = 1, taken = [] }) {
  const words = tip.split("\n").map((w) => (w.length > 44 ? w.slice(0, 43) + "…" : w)), size = 11.5 * text, w = Math.max(...words.map((l) => l.length)) * 6.3 * text + 14 + (keys ? 19 * text : 0), tall = words.length * size * 1.3 + 9;
  const beside = Math.max(2, Math.min(wide - w - 2, x + 10)), wanted = Math.max(2, Math.min(height - tall - 2, y - tall - 8 < 2 ? y + 10 : y - tall - 8));
  // Another kept label may lie there. Then this one goes to the nearest free place around the others.
  const free = ([l, at]) => l >= 2 && l + w <= wide - 2 && at >= 2 && at + tall <= height - 2 && !taken.some((o) => l < o.left + o.w + 3 && o.left < l + w + 3 && at < o.top + o.tall + 3 && o.top < at + tall + 3);
  const tops = [wanted, ...taken.flatMap((o) => [o.top - tall - 4, o.top + o.tall + 4])], lefts = [beside, x - w - 10, ...taken.flatMap((o) => [o.left - w - 4, o.left + o.w + 4])];
  const far = ([l, at]) => Math.hypot(l - beside, at - wanted);
  const [left, top] = lefts.flatMap((l) => tops.map((at) => [l, at])).filter(free).sort((a, b) => far(a) - far(b))[0] ?? [beside, wanted];
  taken.push({ left, top, w, tall });
  return s("g", { class: "pin" }, s("path", { d: `M${x},${y}L${Math.max(left, Math.min(left + w, x))},${top > y ? top : top + tall}` }), s("rect", { x: left, y: top, width: w, height: tall, rx: 4 }),
    words.map((line, i) => [keys?.[i] && s("path", { d: `M${left + 7},${top + 4 + size * (0.7 + i * 1.3)}h${14 * text}`, style: { stroke: ink(keys[i].tone) }, "stroke-width": 2.5, ...(keys[i].dashed ? { "stroke-dasharray": "4 3" } : {}) }),
      s("text", { x: left + 7 + (keys ? 19 * text : 0) * (i > 0), y: top + 4 + size * (1.05 + i * 1.3), class: i ? "" : "value" }, line)]));
}
export const centre = (t) => (t.at ? t.at : t.box ? [t.box[0] + t.box[2] / 2, t.box[1] + t.box[3] / 2] : [t.x, t.y]);

/** What a value is found by after the chart was drawn again. */
export const idOf = (t) => t.id ?? t.tip;

/**
 * A chart. `make(view)` returns what to draw and how to use it:
 * marks and height; targets: [{x, y, tip, tone, row, col}] or with `box` = [x, y, width, height] instead of x and y;
 * `keys` of a target: for each line of its tip the colour and dash of its series, {tone, dashed}, or nothing;
 * `dots` = [{x, y, tone}] light up together, and `away(x, y)` says how far a place is, squared, when that is not the distance to x and y;
 * `line` of a target with a box: [top, bottom] of the upright line that shows it instead of the box;
 * `near` on a target without a box: a single dot that lies on a lane with a box of its own;
 * axes: {x, y} for those that can be zoomed; box: where the data is; tones: [[name, tone]] when there is no legend;
 * `path` of a target: the outline that lights up. `lost` and `noted` are added here: see chart-notes.js.
 * pick: "x" when only the horizontal place of the pointer counts; can: which settings make sense.
 */
/** `kind` names the picture for somebody who cannot see it. `start` is how the reader finds the chart, such as {logX: true}. */
export function plot(kind, title, make, start = {}) {
  const svg = s("svg", { class: "plot", role: "img", "aria-label": `${kind}: ${title}` });
  /** Draw into `into` and return what `make` said about it. */
  const draw = (view, into = svg) => {
    const made = make(view), wide = view.wide ?? 640;
    const taken = [];
    const pins = (view.pins ?? []).map((id) => made.targets.find((t) => idOf(t) === id)).filter(Boolean).map((t) => {
      const [x, y] = centre(t);
      return label({ x, y, tip: t.tip, keys: t.keys }, { wide, height: made.height, text: view.text, taken });
    });
    const notes = noted(view, made, { wide, taken });
    Object.assign(made, { lost: notes.lost, noted: notes.seen });
    into.setAttribute("viewBox", `0 0 ${wide} ${Math.ceil(made.height)}`);
    into.replaceChildren(s("g", null, made.marks), s("g", null, notes.marks), s("g", null, pins));
    return made;
  };
  svg.plot = { kind, title, start, view: { ...start }, draw, made: draw({ ...start }) };
  return svg;
}
