// This table beside another one, such as the month before: which columns changed by more than chance explains, and which
// rows are new, gone or changed. The server compares and words everything (versus.py).
import { button, chain, closer, dialog, field, fold, form, h, input, notice, num, plural, problem, progress, section, table, tell, toast } from "./core.js";

const SAYS = { new: "New column", gone: "Gone", changed: "Changed" };
const ROWS = { changed: ["Changed rows", "only these, each with the values from before"], new: ["New rows", "the rows that only this table has"], gone: ["Gone rows", "the rows that only the other table has"] };

/** The part of the overview that compares. `leave` takes the comparison away. */
export function versusPart(app, name, other, leave) {
  const holder = h("div", { class: "says" }), { node: stage, say } = progress(), by = app.query.by ? app.query.by.split("\n") : null;
  const params = { table: name, other, ...(by && { by }) };
  const node = section(`Compared with ${other}`, button("Stop comparing", leave, "text"), stage, holder);
  app.run("compare_tables", params, `Compare ${name} with ${other}`, { always: true, say }).then((r) => {
    say("");
    if (!r) return leave();
    holder.replaceChildren(...results(app, name, other, r, params).filter(Boolean));
    tell(r.text);
  }).catch((error) => {
    say("");
    holder.replaceChildren(problem(error), h("div", { class: "row" }, matcher(app, name, other, by)));
  });
  return node;
}

function results(app, name, other, r, params) {
  const moved = r.columns.filter((c) => c.status in SAYS), rest = r.columns.filter((c) => !(c.status in SAYS));
  const list = (columns, label) => table([
    { key: "column", label: "Column", head: true, render: (c) => (c.status === "gone" ? c.column : h("a", { href: app.address("explore", { table: name, q: "chart", across: c.column }) }, c.column)) },
    label === "Changed columns" && { key: "status", label: "What", render: (c) => SAYS[c.status] },
    { key: "text", label: "How", wrap: true },
  ], columns, { label });
  const scope = `${name}: ${r.scopes[name]}. ${other}: ${r.scopes[other]}`;
  const keep = () => app.keep({ title: `${name} compared with ${other}`, table: name, text: r.text, scope, notes: [...r.notes, ...moved.slice(0, 20).map((c) => `${c.column}: ${c.text}`)] });
  return [
    h("p", { class: "lead" }, r.text),
    moved.length > 0 && list(moved, "Changed columns"),
    rest.length > 0 && fold(`Columns that did not change (${num(rest.length)})`, list(rest, "Columns that did not change")),
    r.rows ? Object.keys(ROWS).filter((which) => r.rows[which]).map((which) => rowsOf(app, r, which, params)) : notice("info", r.notes[0]),
    h("div", { class: "row" }, button("Add to report", keep, "text"), matcher(app, name, other, r.rows?.by)),
    h("p", null, h("small", null, `${scope}.${r.rows ? ` ${r.notes.join(" ")}` : ""}`)),
  ].flat();
}

/** Some of the rows, and all of them as a table. Of a changed row only what is different shows. */
function rowsOf(app, r, which, params) {
  const { by } = r.rows, all = r.rows.examples[which], count = r.rows[which], [title] = ROWS[which];
  const said = (v) => (v == null ? "blank" : typeof v === "number" ? num(v, 6) : String(v));
  const columns = which === "changed"
    ? [...by.map((c) => ({ key: c, label: c, head: c === by[0], num: typeof all[0].row[c] === "number", render: (x) => said(x.row[c]) })), { key: "cells", label: "What changed", wrap: true, render: (x) => x.cells.map((c) => h("div", null, `${c.column}: ${said(c.before)} before, ${said(c.now)} now`)) }]
    : Object.keys(all[0]).map((c) => ({ key: c, label: c, num: typeof all[0][c] === "number" }));
  const most = which === "changed" && r.rows.columns.length > 0 && h("p", null, r.rows.columns.slice(0, 5).map((c) => `${c.column} in ${num(c.rows)}`).join(", "), r.rows.columns.length > 5 ? ` and ${plural(r.rows.columns.length - 5, "more column")}.` : ".");
  return fold(`${title} (${num(count)})`, most, table(columns, all, { label: title }), h("div", { class: "row" }, count > all.length && h("small", null, `The first ${all.length} of ${num(count)}.`), button("Keep these rows as a table…", () => keepRows(app, params, which), "", { "aria-label": `Keep these rows as a table: ${title}` })));
}

function keepRows(app, params, which) {
  const name = input(`${params.table} ${which}`.slice(0, 64), { required: true });
  const { close } = dialog("Keep as a table", form("Keep", async (say) => {
    const made = await app.run("keep_differences", { ...params, which, name: name.value }, `Keep ${name.value}`, { say });
    if (!made) return;
    close();
    await app.menu();
    toast(`Table ${made.table} has ${plural(made.rows, "row")}.`, false, app.address("explore", { table: made.table }));
  }, h("p", null, `A new table with ${ROWS[which][1]}.`), field("Table name", name)), [closer("Cancel")]);
}

/** Which columns say which row is which. The app finds them where it can. */
function matcher(app, name, other, by) {
  const info = (t) => [...Object.keys(app.view.tables[t].types), ...app.view.tables[t].derived], theirs = new Set(info(other));
  const both = info(name).filter((c) => theirs.has(c));
  return button(by ? `Rows by ${by.join(" and ")}…` : "Say what names a row…", () => {
    const list = chain("The column that names a row", both, by ?? [], { then: "Together with" });
    const { close } = dialog("What names a row", form("Compare", async () => {
      close();
      app.go("explore", { ...app.query, table: name, with: other, by: list.chosen.join("\n") || undefined });
    }, h("p", null, "Rows of both tables with the same values here are the same row."), list.node), [closer("Cancel")]);
  }, "text");
}
