// A model with one curve per column, drawn whole: what each value adds to the answer, and pairs that act together.
import { button, field, h, num, plural, problem, select } from "./core.js";
import { bars, chart, curve, heatmap, line, padded } from "./charts.js";

const FIRST = 6;

/** `unit(scale)` names the scale on which the parts add up, `named(column, value)` a code, `classes` are [value, name]. */
export function modelCurves(app, run, keep, { unit, named, classes }) {
  if (run.spec.params?.curves !== "yes") return false;
  const holder = h("div", { class: "form", "data-does": "curves" }, h("p", null, "Drawing the curves…"));
  const signed = (v) => `${v > 0 ? "+" : ""}${num(v, 3)}`, said = (column, p) => String(p.label ?? (typeof p.value === "boolean" ? (p.value ? "yes" : "no") : named(column, p.value)));
  let latest = 0;
  const draw = async (all = false) => {
    const mine = ++latest;
    try {
      const r = await app.act("model_curves", { run_id: run.id, outcome: classes.length ? outcome.value : null });
      if (mine === latest) show(r, all);
    } catch (error) {
      if (mine === latest) holder.replaceChildren(problem(error));
    }
  };
  const show = (r, all) => {
    const words = unit(r.scale), ys = padded([0, ...r.curves.flatMap((c) => [...c.points.map((p) => p.adds), ...(c.missing == null ? [] : [c.missing])])]);
    const one = (c) => {
      const title = `What ${c.column} adds`, points = c.points.map((p) => ({ ...p, tip: `${c.column} ${typeof p.value === "number" && !p.label ? num(p.value) : said(c.column, p)}\nadds ${signed(p.adds)}` })), blank = c.missing == null ? [] : [{ value: "(missing)", adds: c.missing, tip: `${c.column} missing\nadds ${signed(c.missing)}` }];
      const svg = c.kind === "label" ? bars(title, [...points, ...blank].map((p) => ({ label: p === blank[0] ? p.value : said(c.column, p), value: p.adds, tip: p.tip })), { format: signed })
        : c.kind === "date" ? line(title, points.map((p) => ({ label: p.value, value: p.adds, tip: p.tip })), { x: c.column, y: words }, ys)
          : curve(title, points.map((p) => ({ x: p.value, y: p.adds, tip: p.tip })), { x: c.column, y: words }, { xs: padded(points.map((p) => p.value)), ys });
      const more = [c.missing != null && c.kind !== "label" && `When it is missing: ${signed(c.missing)}.`, c.left_out > 0 && `${plural(c.left_out, "rarer label")} left out.`].filter(Boolean).join(" ");
      const note = `Moves the answer by ${num(c.size, 3)} on average. ${more}`.trim();
      return chart({ title, svg, note, keep: keep(title, note), data: { columns: [{ key: "value", label: c.column }, c.points[0]?.label !== undefined && { key: "label", label: "Name" }, { key: "adds", label: `Adds (${words})`, num: true }].filter(Boolean), rows: [...c.points, ...blank] } });
    };
    const pair = (p) => {
      const [a, b] = p.columns, title = `What ${a} and ${b} add together`, of = (name, i) => p.values[i].map((v) => (typeof v === "number" ? num(v, 3) : String(named(name, v)))), rows = of(a, 0), columns = of(b, 1);
      const note = "What comes on top of the two curves when both have these values.";
      return chart({ title, note, keep: keep(title, note), svg: heatmap(title, { rows, columns, values: p.adds, row_tree: [], column_tree: [] }, { limit: Math.max(...p.adds.flat().map(Math.abs)) || 1, tip: (i, j) => `${a} ${rows[i]}, ${b} ${columns[j]}\nadds ${signed(p.adds[i][j])}`, scaleLabel: words, named: [a, b] }),
        data: { columns: [{ key: "a", label: a }, { key: "b", label: b }, { key: "adds", label: `Adds (${words})`, num: true }], rows: p.adds.flatMap((row, i) => row.map((v, j) => ({ a: p.values[0][i], b: p.values[1][j], adds: v }))) } });
    };
    const drawn = all ? r.curves : r.curves.slice(0, FIRST), left = r.curves.length - drawn.length;
    holder.replaceChildren(h("p", null, `This is the whole model. Every answer starts at ${num(r.start)} (${words}). Then each column adds the height of its curve at the value of the row${r.pairs.length ? ", and each pair what stands in its field" : ""}. The strongest come first, all on the same scale.`),
      h("div", { class: "pair" }, drawn.map((c) => h("div", { class: "form" }, h("h4", null, c.column), one(c)))), ...(left > 0 ? [h("div", { class: "tools" }, button(`Show ${left} more`, () => show(r, true)))] : []),
      ...(r.pairs.length ? [h("div", { class: "pair" }, r.pairs.map((p) => h("div", { class: "form" }, h("h4", null, p.columns.join(" and ")), pair(p))))] : []),
      h("p", null, h("small", null, "The curves say how the model answers, not what would happen if somebody changed a value. Columns that move together share what they say.")));
  };
  const outcome = select(classes, classes[0]?.[0], () => draw());
  draw();
  return h("div", { class: "form" }, h("h3", null, "The curve of each column"), classes.length > 0 && field("Class to follow", outcome), holder);
}
