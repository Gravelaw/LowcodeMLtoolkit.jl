// What a list of columns shows of each one, on Clean and in the overview: its values in a small picture with the same
// in words, and its blanks. `f` are the facts of the column (profile.py).
import { h, num, pct } from "./core.js";
import { histogram } from "./charts.js";

const said = (value) => ({ true: "yes", false: "no" })[value] ?? value;
export const shortly = (text) => (text.length > 22 ? `${text.slice(0, 21)}…` : text);

/** Whether a few far values press all others into one bar. The picture then says nothing, and the words beside it do. */
const squeezed = ({ counts }) => counts.length > 3 && Math.max(...counts) > 0.95 * counts.reduce((a, b) => a + b, 0);

/** The values of a column: from the lowest to the highest, or the most common ones. */
export function valuesOf(f) {
  if (!f.count) return h("i", null, "all blank");
  if (f.histogram) {
    const q = f.quantiles, [low, high] = [f.min ?? f.histogram.edges[0], f.max ?? f.histogram.edges.at(-1)], write = (v) => (typeof v === "number" ? num(v) : String(v).slice(0, 10));
    return h("span", { class: "values" }, !squeezed(f.histogram) && histogram("", f.histogram, "", true), h("span", null, `${write(low)} to ${write(high)}`, q && (q["5%"] !== f.min || q["95%"] !== f.max) && h("small", { title: "Nine in ten values lie in this range." }, `most ${write(q["5%"])} to ${write(q["95%"])}`)));
  }
  const [first, second] = f.top ?? [];
  if (!first || (first.count <= 0.02 * f.count && f.unique > 20)) return h("i", null, "mostly different");
  const share = (t) => `${shortly(String(said(t.value)))} ${pct(t.count / f.count, 0)}`;
  return h("span", { class: "values" }, h("span", { class: "shares", "aria-hidden": "true" }, f.top.slice(0, 6).map((t, i) => h("i", { style: { width: `${(100 * t.count) / f.count}%`, opacity: 1 - i * 0.15 } }))), h("span", { title: `${first.value}${second ? `, ${second.value}` : ""}` }, share(first), second && h("small", null, share(second))));
}
/** The gold bar of the blanks with its words. */
export const blankBar = (share, text) => (share > 0 ? h("span", { class: "blank" }, h("span", null, h("span", { style: { width: `${share}%` } })), text) : text);
