// SQL on the Data page: the tables on the left, the query and its answer on the right.
import { button, copyTable, field, fold, form, h, input, kept, notice, num, plural, section, split, table } from "./core.js";

const SHOWN = 200, KEPT = 50;
// What was typed stays while the app is open, also when the page is drawn anew.
const drafts = new Map();
let opened = 0; // queries that came from another page

const quoted = (name) => (/^[a-z_][a-z0-9_]*$/i.test(name) ? name : `"${name.replaceAll('"', '""')}"`);

/** Open a query that another page wrote. */
export function sqlFrom(app, sql) {
  drafts.set(JSON.stringify([app.id, null]), sql);
  opened += 1;
  app.go("data", { view: "sql" });
}

export const sqlPage = (app) => kept(["sql", app.id, app.query.from, app.view.tables, app.view.split?.id, opened], () => draw(app));

function draw(app) {
  const { tables } = app.view, names = Object.keys(tables);
  const from = tables[app.query.from]?.source.inputs ? app.query.from : null;
  const key = JSON.stringify([app.id, from]);
  const text = h("textarea", { rows: 7, required: true, class: "mono", spellcheck: "false", value: drafts.get(key) ?? (from ? tables[from].options.sql : `SELECT *\nFROM ${quoted(names[0])}`), oninput: () => drafts.set(key, text.value),
    onkeydown: (e) => {
      if (e.key !== "Enter" || !(e.ctrlKey || e.metaKey)) return;
      e.preventDefault();
      run.requestSubmit();
    } });
  const insert = (word) => {
    text.setRangeText(word, text.selectionStart, text.selectionEnd, "end");
    drafts.set(key, text.value);
    text.focus();
  };
  const answer = h("div", { class: "says" });
  const run = form("Run", async (say) => {
    const sql = text.value;
    answer.replaceChildren();
    const result = await app.run("query", { sql, limit: SHOWN }, "SQL query", { say, stays: true });
    if (result) answer.replaceChildren(shown(app, sql, result), save(app, sql, from));
  }, field("Query", text, "Ctrl+Enter runs it. It only reads: your tables cannot be changed from here."));
  return split([
    h("div", { class: "part" }, h("h2", null, "Tables"), h("small", null, "Click a name to put it in the query.")),
    names.map((name) => {
      const list = [...Object.entries(tables[name].types), ...tables[name].derived.map((c) => [c, "calculated"])];
      return h("div", { class: "part" }, button(name, () => insert(quoted(name)), "text"),
        fold(plural(list.length, "column"), h("ul", { class: "files" }, list.map(([column, type]) => h("li", null, button([column, h("small", null, ` ${type.replaceAll("_", " ")}`)], () => insert(quoted(column))))))));
    }),
    h("small", null, "The SQL is DuckDB's. Tables show their steps already applied. Once test rows are set aside, they are left out here too."),
  ], [h("section", null, run), answer]);
}

function shown(app, sql, result) {
  const columns = result.columns.map((key) => ({ key, num: result.rows.some((r) => typeof r[key] === "number") }));
  const count = result.more ? `The first ${num(result.rows.length)} rows` : plural(result.rows.length, "row");
  const keep = () => app.keep({ title: "SQL query", text: result.rows.length > KEPT || result.more ? `The first ${Math.min(KEPT, result.rows.length)} rows of the result.` : "", scope: result.note, notes: result.notes, code: sql, columns, rows: result.rows.slice(0, KEPT) });
  return section(count, result.rows.length > 0 && [button("Copy", () => copyTable(columns, result.rows), "text"), button("Add to report", keep, "text")],
    result.notes.map((n) => notice("warn", n)),
    result.rows.length ? table(columns, result.rows, { label: "Result of the query" }) : h("p", null, "The query works, but no rows match."),
    result.note && h("p", null, h("small", null, `Read from ${result.note}.`)));
}

function save(app, sql, from) {
  const name = input(from ?? "", { maxlength: 64, required: true });
  return section("Keep all rows as a table", null, h("div", { style: { "max-width": "420px" } }, form("Save as table", async (say) => {
    const result = await app.run("save_query", { sql, name: name.value }, `Save ${name.value}`, { say, at: app.address("data", { table: name.value }) });
    if (result) app.go("data", { table: result.table });
  }, field("Table name", name, from ? `Keep the name to replace "${from}". Its types, uses and steps stay.` : "Then you can chart it, test it and train on it like any other table."))));
}
