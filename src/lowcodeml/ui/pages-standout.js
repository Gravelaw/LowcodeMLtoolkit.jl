// What stands out for a number: the group that moved it, how it changed, and its largest groups (standout.py).
import { aged, button, field, fold, form, h, num, pct, progress, problem, section, select, table, tell } from "./core.js";
import { short } from "./chart-plot.js";
import { drawChart, whereField } from "./pages-charts.js";

const LENGTHS = [["", "What the dates allow"], ["1", "The last full month"], ["3", "The last 3 full months"], ["6", "The last 6 full months"], ["12", "The last 12 full months"]];

/** The question answers itself when it is opened, and again on the button. */
export function standoutForm({ app, name, columns, holder }) {
  const { a } = app.query, value = select([["", "Number of rows"], ...columns.values], columns.values.includes(a) ? a : columns.values.find((c) => columns.numbers.includes(c)) ?? "");
  const how = select([["sum", "The total"], ["mean", "The average"]], "sum"), months = select(LENGTHS, ""), against = select([["before", "As many months before"], ["year", "The same months a year earlier"]], "before"), [where, whereBox] = whereField(app);
  const amount = field("As", how), fit = () => (amount.hidden = !value.value);
  value.addEventListener("change", fit);
  fit();
  const ask = async (say) => {
    const params = { table: name, value: value.value || null, how: how.value, months: months.value ? Number(months.value) : null, against: against.value, where: where() };
    const r = await app.run("stands_out", params, `What stands out for ${value.value || "the number of rows"}`, { always: true, say });
    if (!r) return;
    const drawn = r.chart && await app.act("chart", { table: name, ...r.chart }).catch(() => null);
    aged(holder);
    holder.replaceChildren(...answer(app, name, r, drawn).filter(Boolean));
    tell(r.sentences[0]);
  };
  const { node: stage, say } = progress();
  holder.replaceChildren(section("What stands out?", null, stage));
  queueMicrotask(() => ask(say).catch((error) => holder.replaceChildren(problem(error))));
  return form("Show", ask, field("Number", value), amount, columns.dates.length > 0 && field("Look at", months), columns.dates.length > 0 && field("Compared with", against), fold("Options", whereBox));
}

function answer(app, name, r, drawn) {
  const [first, ...rest] = r.sentences, what = r.value ? `${r.how === "mean" ? "average" : "total"} of ${r.value}` : "number of rows", to = (query) => app.address("explore", { table: name, ...query });
  const keep = () => app.keep({ title: `What stands out for the ${what}`, table: name, text: r.sentences.join(" "), scope: r.scope.note, method: r.groups ? `${num(r.groups)} groups compared, each with the rest of the rows.` : undefined });
  const change = (g) => `${g.now > g.before ? "+" : "−"}${g.before > 0 ? pct(Math.abs(g.now - g.before) / g.before, 0) : short(Math.abs(g.now - g.before))}`;
  const group = (g) => h("a", { href: to({ q: "chart", across: g.column, ...(r.value && { up: r.value, summary: r.how }) }) }, `${g.column} = ${g.label}`);
  return [
    section(`What stands out for the ${what}?`, button("Add to report", keep), h("p", { class: "lead" }, first), rest.map((text) => h("p", null, text)), h("p", null, h("small", null, `Counted in ${r.scope.note}. This shows where a change happened, not what caused it.`))),
    r.moved.length > 0 && section("Groups that moved in their own way", r.value && h("a", { href: to({ q: "change", a: r.value }) }, "Why did it change?"), table([
      { key: "label", label: "Group", head: true, render: group },
      { key: "before", label: r.period.before, num: true, render: (g) => short(g.before) },
      { key: "now", label: r.period.now, num: true, render: (g) => short(g.now) },
      { key: "change", label: "Change", num: true, render: change },
      { key: "rows", label: "Rows", num: true, render: (g) => `${num(g.rows_before)} → ${num(g.rows)}` },
    ], r.moved, { label: "Groups that moved in their own way" }), h("p", null, h("small", null, `Out of ${num(r.groups)} groups, these changed in another way than the rest by more than chance explains.`))),
    ...(drawn ? drawChart(app, name, drawn) : []),
    r.largest.length > 0 && section("Largest groups", null, table([
      { key: "label", label: r.how === "mean" ? "Group with the highest average" : "Largest group of each column", head: true, render: group },
      { key: "figure", label: r.value ? `${r.how === "mean" ? "Average" : "Total"}` : "Rows", num: true, render: (g) => short(g.figure) },
      r.how !== "mean" && r.value && { key: "share", label: "Of the total", num: true, render: (g) => pct(g.share, 0) },
      { key: "of_rows", label: "Of the rows", num: true, render: (g) => pct(g.of_rows, 0) },
    ], r.largest.slice(0, 8), { label: "Largest groups" })),
  ];
}
