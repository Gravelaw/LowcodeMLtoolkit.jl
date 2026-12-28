// The same chart once for each group, side by side. Every panel is drawn by the function of its kind (charts.js) and
// gets the same axes, so the same place means the same everywhere.
import { num, s } from "./core.js";
import { clip, LETTER } from "./charts.js";
import { idOf, plot } from "./chart-plot.js";

const HEAD = 22, GAP = 14, NARROW = 220, LIST = 300; // a chart with names at its side needs more width

/** How many panels stand in a row. Four look better as two by two than as three and one. */
function perRow(count, wide, least) {
  const most = Math.max(1, Math.min(4, count, Math.floor(wide / least)));
  return most === 3 && count === 4 ? 2 : most;
}
/** An axis of one panel for a place in the whole drawing. `local` takes that place into the panel. */
const spread = (axis, local, whole) => ({ ...axis, place: axis, whole, back: (p) => axis.back(local(p)), moved: (range, p, factor, by) => axis.moved(range, local(p), factor, by) });

/**
 * parts: [{name, rows, svg}], where svg is the chart of that group. `own` gives each its own axes, and then none can be
 * zoomed, because one part of an axis would mean something else in each. `column` is what the groups are values of.
 */
export function panels(title, parts, { column, own = false }) {
  const known = new Map();
  /** The whole range of each axis over all panels, which depends on hidden colours and on logarithmic axes. */
  const ranges = (view) => {
    const key = JSON.stringify([view.logX, view.logY, [...(view.hidden ?? [])], view.form]);
    if (!known.has(key)) {
      const all = parts.map((p) => p.svg.plot.draw({ ...p.svg.plot.start, ...view, x: undefined, y: undefined, pins: [], notes: [], tall: undefined, order: undefined }, s("g")).axes);
      known.set(key, Object.fromEntries(["x", "y"].map((side) => {
        const ends = all.map((axes) => axes[side]).filter(Boolean);
        return [side, ends.length && ends[0].kind === "number" ? [Math.min(...ends.map((a) => a.whole[0])), Math.max(...ends.map((a) => a.whole[1]))] : undefined];
      })));
    }
    return known.get(key);
  };
  const svg = plot(`${parts[0].svg.plot.kind} side by side`, title, (view) => {
    const t = view.text ?? 1, wide = view.wide ?? 640, whole = own ? {} : ranges(view), first = parts[0].svg.plot.made;
    const across = perRow(parts.length, wide, (first.can?.least ? LIST : NARROW) * t), down = Math.ceil(parts.length / across), cell = (wide - GAP * (across - 1)) / across, head = HEAD * t;
    const tall = view.tall ? Math.floor(view.tall / down - head - GAP) : first.can?.least || !first.can?.tall ? undefined : 230 * t;
    const made = parts.map((p) => p.svg.plot.draw({ ...p.svg.plot.start, ...view, x: view.x ?? whole.x, y: view.y ?? whole.y, wide: cell, tall, pins: [], notes: [], order: undefined, first: undefined }, s("g")));
    const targets = [], frames = [], marks = [], tops = [];
    let top = 0;
    for (let i = 0; i < parts.length; i += across) {
      tops.push(top);
      made.slice(i, i + across).forEach((one, k) => {
        const { name, rows } = parts[i + k], left = k * (cell + GAP), below = top + head, box = one.box ?? [0, 0, cell, one.height], frame = { cell: [left, top, left + cell + GAP, below + one.height + GAP], box: [box[0] + left, box[1] + below, box[2] + left, box[3] + below] };
        frames.push(frame);
        const said = `${num(rows)} row${rows === 1 ? "" : "s"}`, words = clip(name, Math.max(6, Math.floor((cell - said.length * LETTER * t - 12) / (LETTER * 1.08 * t))));
        marks.push(s("g", { transform: `translate(${left},${top})` }, s("text", { class: "value", x: 4, y: 14 * t }, words), s("text", { x: cell - 4, y: 14 * t, "text-anchor": "end" }, said)), s("g", { transform: `translate(${left},${below})` }, one.marks));
        for (const target of one.targets) targets.push(moved(target, left, below, frame, [column, name]));
      });
      top += head + Math.max(...made.slice(i, i + across).map((one) => one.height)) + GAP;
    }
    const row = (p) => Math.max(0, tops.findLastIndex((from) => from <= p)), into = { x: (p) => p - Math.max(0, Math.min(across - 1, Math.floor(p / (cell + GAP)))) * (cell + GAP), y: (p) => p - tops[row(p)] - head };
    const axes = own ? {} : Object.fromEntries(Object.entries(made[0].axes).filter(([, axis]) => axis).map(([side, axis]) => [side, spread(axis, into[side], whole[side] ?? axis.whole)]));
    const can = { ...made[0].can, order: false, first: 0, least: made[0].can?.tall ? Math.ceil(down * (Math.min(...made.map((one) => one.can?.least ?? 150 * t)) + head + GAP)) : undefined };
    return { ...made[0], height: top - GAP, marks, targets, frames, box: frames[0].box, axes, can, cut: made.some((one) => one.cut) };
  });
  svg.classList.add("of-panels");
  return svg;
}

/** A value of a panel, at its place in the whole drawing. Its words begin with the group. */
function moved(target, left, top, frame, [column, name]) {
  const group = `${column} = ${name}`, at = ([x, y]) => [x + left, y + top];
  const out = { ...target, frame, pick: { ...target.pick, [column]: name }, id: `${group}\n${idOf(target)}`, tip: `${group}\n${target.tip}` };
  if (target.x != null) [out.x, out.y] = at([target.x, target.y]);
  if (target.at) out.at = at(target.at);
  if (target.box) out.box = [target.box[0] + left, target.box[1] + top, target.box[2], target.box[3]];
  if (target.line) out.line = target.line.map((y) => y + top);
  if (target.dots) out.dots = target.dots.map((dot) => ({ ...dot, y: dot.y + top, ...(dot.x == null ? {} : { x: dot.x + left }) }));
  if (target.keys) out.keys = [null, ...target.keys];
  if (target.away) out.away = (x, y) => target.away(x - left, y - top);
  return out;
}
