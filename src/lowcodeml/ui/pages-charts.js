// The everyday charts of Explore: how a number is spread, two labels side by side or stacked, and where most rows lie.
// Each form returns [draw, ...fields]. The server counts all rows and writes the sentence above the chart.
import { button, field, fold, h, input, notice, num, plural, section, select } from "./core.js";
import { boxPlot, chart, densityGrid, grouped, histogram, legendOf, outlines } from "./charts.js";
import { openClean } from "./pages-quality.js";

export const HOW = { rows: "Number of rows", sum: "Total", mean: "Average", median: "Median", min: "Lowest", max: "Highest", unique: "Different values" };
export const sentence = (text) => text[0].toUpperCase() + text.slice(1);
export const doubt = (app, name, r) => r.doubt && notice("warn", r.doubt, button("Clean this table", () => openClean(app, name)));
export const whereField = () => {
  const box = input("", { class: "mono", placeholder: 'country == "NO" and age > 18' });
  return [() => box.value.trim() || null, field("Only rows where", box)];
};
const TONES = ["--c1", "--c2", "--c3"];

/** Heading, sentence and chart. `more` are further words for the note, `rest` goes to the chart. */
function shown(app, name, r, title, { more = [], action, ...rest }) {
  const note = [`${sentence(r.scope.note)}.`, r.blank && `${plural(r.blank, "row")} without a value ${r.blank === 1 ? "is" : "are"} left out.`, ...more, ...r.notes].filter(Boolean).join(" ");
  const keep = (extra) => app.keep({ from: r, title, table: name, text: r.sentence, scope: r.scope.note, notes: [r.doubt].filter(Boolean), ...extra });
  return [section(title, action, h("p", { class: "lead" }, r.sentence), doubt(app, name, r), chart({ title, note, keep, ...rest }))];
}
const others = (r, column) => r.left_out_count > 0 && `Not drawn: ${plural(r.left_out_rows, "row")} with ${num(r.left_out_count)} other ${r.left_out_count === 1 ? "value" : "values"} of ${column} (${r.left_out.join(", ")}${r.left_out_count > r.left_out.length ? " and more" : ""}).`;
const different = (box, other) => other.find((c) => c !== box.value) ?? other[0];
/** Two lists never name the same column: the other one takes what this one had before, if it has that too. */
function apart(...boxes) {
  const last = new Map(boxes.map((box) => [box, box.value]));
  for (const box of boxes) box.addEventListener("change", () => {
    const other = boxes.find((b) => b !== box), names = [...other.options].map((o) => o.value), before = last.get(box);
    if (other.value === box.value) other.value = names.includes(before) && before !== box.value ? before : names.find((n) => n !== box.value) ?? other.value;
    for (const b of boxes) last.set(b, b.value);
  });
}

export function spreadForm(app, name, columns) {
  const value = select(columns.numbers, columns.numbers[0]), by = select([["", "Nothing"], ...columns.labels], ""), bars = input("", { type: "number", min: 1, max: 100, placeholder: "Decided by the data" });
  const height = select([["share", "Percent of each group"], ["rows", "Number of rows"]], "share"), [where, whereBox] = whereField(), tall = field("Height", height);
  apart(value, by);
  const draw = async () => {
    tall.hidden = !by.value;
    const asked = { table: name, column: value.value, by: by.value || null, bars: bars.value ? Number(bars.value) : null, where: where() }, counted = height.value === "rows";
    const r = await app.act("histogram", asked), title = `How ${r.column} is spread${r.by ? ` by ${r.by}` : ""}`;
    const groups = r.groups?.map((g, i) => ({ ...g, tone: TONES[i], name: `${r.by} = ${g.name}` })), wide = r.edges[1] - r.edges[0];
    const drawing = (part) => (groups ? { edges: part.edges, groups: part.groups.map((g, i) => ({ ...groups[i], counts: g.counts })) } : part);
    const detail = !(r.whole && wide === 1) && (async (within) => {
      const part = await app.act("histogram", { ...asked, within });
      return { points: drawing(part), note: `In this part each bar is ${num(part.edges[1] - part.edges[0])} wide.` };
    });
    const each = (i) => (r.whole ? [r.edges[i] + 0.5, r.edges[i + 1] - 0.5] : [r.edges[i], r.edges[i + 1]]);
    const data = { columns: [{ key: "from", num: true }, { key: "to", num: true }, { key: "rows", num: true }, ...(groups ?? []).map((g, k) => ({ key: `g${k}`, label: g.name, num: true }))], rows: r.counts.map((rows, i) => ({ from: each(i)[0], to: each(i)[1], rows, ...Object.fromEntries((groups ?? []).map((g, k) => [`g${k}`, g.counts[i]])) })) };
    return shown(app, name, r, title, {
      data, detail, legend: groups && legendOf(groups.map((g) => [g.name, g.tone])), more: [`Each bar is ${num(wide)} wide.`, groups && others(r, r.by)],
      svg: groups ? outlines(title, drawing(r), r.column, { counted }) : histogram(title, r, r.column),
    });
  };
  return [draw, field("Number", value), field("Split by", by), fold("Options", field("Number of bars", bars), tall, whereBox)];
}

export function boxForm(app, name, columns) {
  const value = select(columns.numbers, columns.numbers[0]), by = select([["", "Nothing, all rows together"], ...columns.labels], different(value, columns.labels) ?? ""), [where, whereBox] = whereField();
  apart(value, by);
  const draw = async () => {
    const r = await app.act("boxes", { table: name, column: value.value, by: by.value || null, where: where() }), title = r.by ? `${r.column} by ${r.by}` : `How ${r.column} is spread`;
    const figures = [["rows", "rows"], ["min", "lowest"], ["q1", "a quarter is below"], ["median", "middle value"], ["q3", "three quarters are below"], ["max", "highest"], ["mean", "average"], ["beyond", "beyond the lines"]];
    const data = { columns: [{ key: "name", label: r.by ?? "group" }, ...figures.map(([key, label]) => ({ key, label, num: true, sort: true }))], rows: r.groups };
    const test = r.by && r.groups.length > 1 && h("a", { href: app.address("explore", { table: name, q: "groups", a: r.column, b: r.by }) }, "Test whether they differ");
    return shown(app, name, r, title, { data, action: test, more: [others(r, r.by)], svg: boxPlot(title, r.groups, r.column, { by: r.by ?? "" }) });
  };
  return [draw, field("Number", value), field("For each", by), fold("Options", whereBox)];
}

/** The chart of `grouped_bars`, also for a summary of two labels. With `whole` there is none when it would leave labels out. */
export async function twoLabels(app, name, asked, whole = false) {
  const r = await app.act("grouped_bars", { table: name, ...asked, turn: whole });
  if (whole && r.left_out_count) return null;
  const plain = r.how === "rows", figure = plain ? HOW.rows : `${HOW[r.how]} of ${asked.value}`, share = r.form === "share";
  const title = share ? `${r.split} within each ${r.by}` : `${figure} by ${r.by} and ${r.split}`;
  const series = r.series.map((one, k) => ({ name: r.rest && k === r.series.length - 1 ? one : `${r.split} = ${one}`, tone: r.rest && k === r.series.length - 1 ? "--c-rest" : TONES[k], unit: plain ? "rows" : "" }));
  const numeric = (key) => r.rows.some((row) => typeof row[key] === "number");
  const labels = { rows: figure, n: "rows", [r.measure]: figure }, data = { columns: r.columns.map((key) => ({ key, label: labels[key] ?? key, num: numeric(key), sort: true })), rows: r.rows, total: r.pairs };
  const measure = share ? (plain ? "rows" : `total of ${asked.value}`) : figure;
  return shown(app, name, r, title, {
    data, legend: legendOf(series.map((one) => [one.name, one.tone])), svg: grouped(title, r.groups, series, { by: r.by, measure, form: r.form }),
    more: [share ? "Each bar is 100% of its group." : r.form === "stacked" && "Each bar is as long as the total of its group."],
  });
}
export function barsForm(app, name, columns) {
  const by = select(columns.labels, columns.labels[0]), split = select(columns.labels, columns.labels[1] ?? columns.labels[0]), how = select(Object.entries(HOW), "rows"), value = select(columns.values, columns.values[0]), [where, whereBox] = whereField();
  const form = select([["beside", "Beside each other"], ["stacked", "Stacked"], ["share", "Shares of 100%"]], "beside"), of = field("Of", value);
  apart(by, split);
  const draw = () => {
    of.hidden = how.value === "rows";
    return twoLabels(app, name, { by: by.value, split: split.value, how: how.value, value: how.value === "rows" ? null : value.value, form: form.value, where: where() });
  };
  return [draw, field("For each", by), field("Split by", split), field("Bars", form), fold("Options", field("The", how), of, whereBox)];
}

export function gridForm(app, name, columns) {
  const x = select(columns.numbers, columns.numbers[0]), y = select(columns.numbers, columns.numbers[1] ?? columns.numbers[0]), [where, whereBox] = whereField();
  apart(x, y);
  const draw = async () => {
    const asked = { table: name, x: x.value, y: y.value, where: where() }, r = await app.act("density", asked), title = `Where most rows lie: ${r.y} against ${r.x}`;
    const middle = (edges, i) => (edges[i] + edges[i + 1]) / 2;
    const data = { columns: [{ key: "x", label: `${r.x}, middle of the field`, num: true }, { key: "y", label: `${r.y}, middle of the field`, num: true }, { key: "rows", num: true, sort: true }], rows: r.cells.map(([i, j, rows]) => ({ x: middle(r.x_edges, i), y: middle(r.y_edges, j), rows })) };
    const detail = async (within) => {
      const part = await app.act("density", { ...asked, within });
      return { points: part, note: `In this area: ${plural(part.used, "row")}, in finer fields.` };
    };
    return shown(app, name, r, title, { data, detail, svg: densityGrid(title, r, { x: r.x, y: r.y }), action: h("a", { href: app.address("explore", { table: name, q: "relate", a: r.x, b: r.y }) }, "Test whether they go together") });
  };
  return [draw, field("Across", x), field("Up", y), fold("Options", whereBox)];
}
