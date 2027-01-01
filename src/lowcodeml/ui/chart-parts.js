// Pieces that several kinds of chart share: lanes with a name at the left and numbers below, parts one after another
// (stacks), and fields whose one colour gets stronger with the number.
import { h, s } from "./core.js";
import { color, ink, short, ticks } from "./chart-plot.js";

export const LETTER = 6.8; // about the width of one letter
export const clip = (text, length) => (text.length > length ? text.slice(0, length - 1) + "…" : text);
export const longest = (names, most) => Math.min(most, Math.max(0, ...names.map((n) => String(n).length)));

// ---- lanes

/** Where lanes lie: `line` is the least height of one, `head` what stands above them. `names` are those at the left. */
export function lanePlaces(view, count, names, { line, head = 0, foot, letters = 26, most = 220 }) {
  const t = view.text ?? 1, step = Math.max(line, view.tall ? (view.tall - foot - head) / count : 0), bottom = head + count * step;
  return { step, bottom, height: bottom + foot, left: Math.min(most, 16 + longest(names, letters) * LETTER) * t, least: Math.round(head + count * line + foot) };
}
/** Upright lines with their numbers below the lanes. */
export const numbersBelow = (view, x, top, bottom, say = short) => ticks(x, 5).map((v) => [view.grid !== false && s("path", { class: "grid", d: `M${x(v)},${top}V${bottom}` }), s("text", { x: x(v), y: bottom + 16 * (view.text ?? 1), "text-anchor": "middle" }, say(v))]);
/** What the numbers below are, in the middle under them. */
export const nameBelow = (words, from, to, y) => s("text", { class: "name", x: (from + to) / 2, y, "text-anchor": "middle" }, words);
export const laneName = (text, x, y, letters = 26) => s("text", { x, y, "text-anchor": "end" }, clip(String(text), letters));
/** The column that the lanes are values of, above their names. */
export const namesAre = (view, words) => words && s("text", { class: "name", x: 4, y: 12 * (view.text ?? 1) }, clip(words, 26));

// ---- stacks

/** Where the parts begin and end when they lie one after another: [[from, to]]. */
export function stacked(values, from = 0) {
  let at = from;
  return values.map((v) => [at, (at += v ?? 0)]);
}
export const plateWide = (text, t) => (String(text).length * LETTER + 8) * t;
/** Words inside a coloured part. They stand on a plate, so that they can be read on every colour. */
export const plate = (text, x, y, t) => [
  s("rect", { x: x - plateWide(text, t) / 2, y: y - 8 * t, width: plateWide(text, t), height: 16 * t, rx: 4, style: { fill: "var(--bg)" } }),
  s("text", { class: "value", x, y: y + 4 * t, "text-anchor": "middle" }, text)];

// ---- fields

/** One colour, stronger for a larger `share` from 0 to 1. */
export const shade = (share, tone = "--c1") => ({ fill: ink(tone), "fill-opacity": `calc(${share.toFixed(3)} * var(--heat))` });
/** The steps of the colour as a row of small fields. */
export const steps = (styles, { x, y, wide = 16, gap = 0 }) => styles.map((style, k) => s("rect", { x: x + k * wide, y, width: wide - gap, height: 10, style }));

// ---- what tells groups apart besides their colour

export const DASHES = ["", "7 4", "2 3"];
const PLACE = { "--c1": 0, "--c2": 1, "--c3": 2 };
export const THIN = 8; // a part that is lower than this would be covered by a line along it
/** A light line along a filled part of this height: none for the first colour, dashes for the second, dots for the third. */
export const stripe = (tone, d, tall, wide = 2) => PLACE[tone] > 0 && tall >= THIN && s("path", { d, fill: "none", style: { stroke: "var(--bg)" }, "stroke-width": wide, "stroke-dasharray": DASHES[PLACE[tone]] });
/** A point as a circle, a triangle or a square of about the same area. */
export const symbol = (cx, cy, r, shape, more) => (!shape ? s("circle", { cx, cy, r, ...more })
  : s("path", { d: shape === 1 ? `M${cx},${cy - 1.3 * r}L${cx + 1.2 * r},${cy + 0.8 * r}H${cx - 1.2 * r}z` : `M${cx - 0.88 * r},${cy - 0.88 * r}h${1.76 * r}v${1.76 * r}h${-1.76 * r}z`, ...more }));
/** How the edge of a see-through circle is drawn. The grey of "all others" has only an edge. */
export const bubble = (cx, cy, r, tone) => s("circle", { cx, cy, r, style: { ...(tone === "--c-rest" ? { fill: "none" } : color(tone)), stroke: ink(tone) }, "fill-opacity": 0.35, "stroke-width": 1.5, "stroke-dasharray": DASHES[PLACE[tone]] || null });
/** A full dot with a light middle, for the second of two dots, so that they differ without colour too. */
export const eyed = (cx, cy, r, tone) => [s("circle", { cx, cy, r, style: color(tone) }), s("circle", { cx, cy, r: r * 0.4, style: { fill: "var(--bg)" } })];
/** The sign of a group in the legend: a number for a point of that shape, "eye" for a dot with a light middle, "fill" for a filled part, "ring" or "bubble" for those, dashes for a line. */
export function sign(tone, how) {
  const line = { style: { stroke: ink(tone) }, "stroke-width": 2.5 };
  return s("svg", { class: "sign", viewBox: "0 0 24 12", "aria-hidden": "true" }, typeof how === "number" ? symbol(12, 6, 4.5, how, { style: color(tone) })
    : how === "eye" ? eyed(12, 6, 5, tone)
    : how === "ring" ? s("circle", { cx: 12, cy: 6, r: 4, ...line, fill: "none" })
      : how === "bubble" ? bubble(12, 6, 5, tone)
        : how === "fill" ? [s("rect", { x: 1, y: 0, width: 22, height: 12, rx: 2, style: color(tone) }), stripe(tone, "M1,6H23", 12)]
          : s("path", { d: "M1,6H23", fill: "none", ...line, "stroke-dasharray": how || null }));
}

/** The group that a name in a legend stands for: `arm = new` is the group `new`. */
export const groupOf = (name) => name.split(" = ").slice(1).join(" = ") || name;
/**
 * The names of the groups in a chart, as a legend. Each name hides and shows its part of the chart. `of` is the group
 * under which a colour or a name of the reader is kept, when the name does not say it.
 */
export const legendOf = (pairs) => h("div", { class: "legend" }, pairs.map(([name, tone, how, of]) =>
  h("button", { type: "button", class: "key", "data-series": tone, "data-of": of ?? groupOf(name), "aria-pressed": "true", title: "Click to hide or show. Double-click to show only this one." }, how == null ? h("span", { class: "dot", style: { background: ink(tone) } }) : sign(tone, how), h("span", null, name))));
