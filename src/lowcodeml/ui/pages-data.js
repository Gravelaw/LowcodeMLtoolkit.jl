// Data: how a table is made (file, steps, test rows) in a row of cards, its columns or rows below.
import { button, checkbox, closer, dialog, empty, facts, field, fold, form, get, h, input, list, namesRows, notice, num, pct, plural, problem, progress, section, select, size, step, table, tick, toast, upload, url, when } from "./core.js";
import { bars, chart, histogram } from "./charts.js";
import { icon } from "./icons.js";
import { cleanDialog, describeStep, prepDialog, prepWords } from "./pages-clean.js";
import { splitForm } from "./pages-model.js";
import { combinePage } from "./pages-combine.js";
import { spacePage } from "./pages-space.js";
import { sqlPage } from "./pages-sql.js";

export async function dataPage(app) {
  const names = Object.keys(app.view.tables), add = (kind) => button([icon("plus"), "Add data…"], () => addData(app), kind);
  if (app.query.view === "space") return { title: "Disk space", about: "Files that no table uses any more, and what would be lost without them.", actions: h("a", { href: app.address("data") }, "Back to the tables"), body: await spacePage(app) };
  if (!names.length) return { title: "Data", body: empty("Add your first table", h("p", null, "A CSV, Excel, Parquet, SQLite or DuckDB file. It is copied into the project, so the original is never changed."), add("main")) };
  const name = names.includes(app.query.table) ? app.query.table : app.view.split?.table ?? names[0];
  const info = app.view.tables[name], view = app.query.view === "rows" ? "rows" : "columns";
  const to = (query, text, on) => h("a", { href: app.address("data", query), "aria-current": on ? "true" : null }, text);
  const combine = to({ view: "combine", table: ["sql", "combine"].includes(app.query.view) ? null : name }, [icon("join"), "Combine tables"]), sql = to({ view: "sql" }, [icon("sql"), "Query with SQL"]);
  if (app.query.view === "combine") return { title: "Combine tables", about: "Put columns or rows of several tables together. Nothing is saved until you say so.", actions: sql, body: combinePage(app) };
  if (app.query.view === "sql") return { title: "Query with SQL", about: "Ask your tables anything. A query only reads, so it cannot change them.", actions: combine, body: sqlPage(app) };
  const count = plural(Object.keys(info.types).length + info.derived.length, "column"), blanks = h("p", { hidden: true });
  const tabs = h("nav", { class: "tabs", "aria-label": "Show" }, to({ table: name }, count, view === "columns"), to({ table: name, view: "rows" }, "Rows", view === "rows"));
  const cards = made(app, name, info, blanks);
  /** Say on the Clean card how many columns have blanks, once they are counted. */
  const measured = (profile) => {
    const holes = profile.columns.filter((c) => c.missing > 0 && info.roles[c.name] !== "ignore").sort((a, b) => b.missing - a.missing);
    blanks.hidden = !holes.length;
    blanks.textContent = `${holes.length === 1 ? "1 column has" : `${holes.length} columns have`} blanks, most in ${holes[0]?.name}.`;
    blanks.parentElement.classList.toggle("gold", holes.length > 0 && !info.steps.length);
  };
  return {
    title: name,
    about: `${plural(info.rows, "row")} and ${count}`,
    actions: [combine, sql, button([icon("clean"), "Clean this table…"], () => cleanDialog(app, name), "main")],
    table: name,
    body: [h("div", { class: "steps" }, cards), h("section", null, ...(view === "rows" ? [h("header", null, tabs), await rowsView(app, name)] : columnsView(app, name, info, measured, tabs)))],
  };
}

// ---- how the table is made

function made(app, name, info, blanks) {
  const mine = app.view.split?.table === name ? app.view.split : null;
  const said = h("div"), made = info.options.combine;
  const update = async () => {
    const result = await app.run("save_combine", { name, ...made }, `Update ${name}`, { always: true });
    if (!result) return;
    toast(`Updated ${name}. ${plural(result.rows, "row")} now.`);
    app.reload();
  };
  const save = async (steps) => {
    const { steps: log } = await app.act("steps", { table: name, steps, revision: app.view.revision });
    toast(log.length ? `Saved. ${num(log.at(-1).after)} rows after the last step.` : "Saved. No steps left.");
    app.reload();
  };
  const attempt = (steps) => save(steps).catch((error) => said.replaceChildren(problem(error)));
  const move = (i, by) => {
    const next = [...info.steps];
    next.splice(i + by, 0, ...next.splice(i, 1));
    return attempt(next);
  };
  const target = Object.keys(info.roles).find((c) => info.roles[c] === "target");
  const change = () => {
    const { close } = dialog(mine ? "Change the split" : "Set test rows aside", splitForm(app, name, info, () => {
      close();
      app.reload();
    }), [closer("Cancel")]);
  };
  return [
    h("div", { class: "part" }, step(1, made ? "Combined tables" : info.source.inputs ? "SQL query" : "File"), h("p", null, info.source.name),
      info.outdated.length > 0 && notice("warn", `Changed since this table was made: ${info.outdated.join(", ")}.${made ? "" : info.options.sql ? " Run the query again and save it to update this table." : " Make it again from the new rows to update this table."}`, made && button("Update this table", update)),
      info.source.inputs && h("a", { href: app.address("data", { view: made ? "combine" : "sql", from: name }) }, made ? "Change the combination" : "Open the query"), h("small", null, `${plural(info.rows, "row")}, ${size(info.source.bytes)}`), button("Details…", () => fileDetails(app, name, info), "text")),
    h("div", { class: "part" }, step(2, "Clean"), blanks,
      info.steps.length ? h("ol", null, info.steps.map((step, i) => h("li", null, h("span", { class: "mono" }, describeStep(step)), h("div", { class: "tools" },
        i > 0 && button("Up", () => move(i, -1), "text", { "aria-label": `Move step ${i + 1} up` }),
        i < info.steps.length - 1 && button("Down", () => move(i, 1), "text", { "aria-label": `Move step ${i + 1} down` }),
        button("Remove", () => attempt(info.steps.filter((_, n) => n !== i)), "text", { "aria-label": `Remove step ${i + 1}` })))))
        : h("small", null, "Fill blanks, fix spellings, remove rows, add columns."), said),
    app.view.task !== "analysis" && h("div", { class: "part" }, step(3, "Test rows"),
      mine ? [
        h("p", null, mine.settings.strategy === "horizon" ? `${mine.rows.test ? `The last ${mine.settings.horizon} periods of one ${mine.settings.every} aside` : "No test"}, ${mine.settings.folds} windows before them` : `${num(mine.rows.test)} aside, ${mine.settings.folds} folds, ${mine.settings.strategy} split`),
        mine.classes && h("small", null, mine.classes.length > 2 ? `Predicts the chance of each of the ${mine.classes.length} values of ${mine.target}.` : `Predicts the chance of "${(mine.labels ?? mine.classes)[1]}" in ${mine.target}.`),
        mine.warnings.length > 0 && notice("warn", mine.warnings.join(" ")),
      ] : h("small", null, target ? "None yet. They keep the final score honest." : "First choose the column to predict: set it to Target in the list."),
      target && button(mine ? "Change split…" : "Set test rows aside…", change, mine ? "text" : "")),
    ["classification", "regression"].includes(app.view.task) && h("div", { class: "part" }, step(4, "Prepare for models"), h("p", null, prepWords(app, info)[0]), h("small", null, prepWords(app, info)[1]),
      button("Scale, fill, encode…", () => prepDialog(app, name), "text")),
  ];
}

async function fileDetails(app, name, info) {
  const audit = await get(`${app.home()}/audit`);
  const { close } = dialog(name, [
    facts([[info.source.inputs ? "Made from" : "File", info.source.name], ["Size", size(info.source.bytes)], ["Added", when(info.imported)], ["SHA-256", h("code", null, info.source.sha256)], ["Snapshot", h("code", null, info.id)], !info.source.inputs && Object.keys(info.options).length > 0 && ["Options", JSON.stringify(info.options)]]),
    info.source.inputs && [h("h3", null, "Query"), h("pre", null, info.options.sql)],
    info.notes.length > 0 && [h("h3", null, "From the import"), list(info.notes)],
    h("h3", null, "Events"), table([{ key: "time", label: "When", render: (e) => when(e.time) }, { key: "event", label: "Event" }], audit.events.filter((e) => e.table === name).toReversed().slice(0, 20)),
    fold("Remove this table", h("p", null, "It disappears from the project. Its files stay until you delete them under Disk space, because runs may need them."), h("p", null, button("Remove table", async () => {
      await app.act("remove_table", { table: name });
      close();
      app.go("data");
      toast(`${name} is removed. Its files still take up disk space.`, false, app.address("data", { view: "space" }));
    }))),
  ]);
}

// ---- its rows

async function rowsView(app, name) {
  const holder = h("div"), many = 100;
  async function open(offset) {
    const page = await get(`${app.home()}/tables/${url(name)}/rows?offset=${offset}&limit=${many}`);
    holder.replaceChildren(section(`Rows ${num(offset + 1)} to ${num(offset + page.rows.length)} of ${num(page.total)}`, [
      button("Previous", () => open(Math.max(0, offset - many)), "", { disabled: offset === 0 }), button("Next", () => open(offset + many), "", { disabled: offset + many >= page.total }),
    ], page.note && h("p", null, h("small", null, page.note)), table(page.columns.map((key) => ({ key, num: page.rows.some((r) => typeof r[key] === "number") })), page.rows, { label: `Rows of ${name}` })));
  }
  await open(0);
  return holder;
}

// ---- its columns

const ROLE_WORDS = { feature: "Input", target: "Target: predict this", id: "Identifier", ignore: "Not used", group: "Group: keep together", time: "Time: earlier predicts later" };
const SERIES_WORDS = { ...ROLE_WORDS, target: "Target: forecast this", group: "Group: one series each", time: "Time: the date" };
/** Without anything to predict, a role only says what to leave out when rows are compared. */
const ROW_WORDS = { feature: "Used", id: "Identifier", ignore: "Not used" };
const FINDINGS = { answer: "May give away the answer", id: "Identifier goes with the target", missing: "Not in the rows to score", "new values": "New values", empty: "Empty", constant: "Never changes", "repeated id": "Repeated identifier", identifier: "Almost all different" };
const SHOWN = 300, QUICK = 2_000_000;
// Profiles take time on large tables, so one is kept per table state while the page is open.
const profiles = new Map(), measuring = new Map();

/** What a column holds, at a glance. The words are in the Type column. */
const KINDS = { category: "Ab", text: "T", boolean: "?" };
const kindOf = (type) => (type == null ? "fx" : KINDS[type] ?? (type.startsWith("date") ? "31" : "12"));

function columnsView(app, name, info, measured, tabs) {
  const model = app.view.task !== "analysis";
  const all = [...Object.entries(info.types).map(([column, type]) => ({ column, type })), ...info.derived.map((column) => ({ column, type: null }))];
  const key = JSON.stringify([app.id, name, info, app.view.split?.id]);
  const edits = new Map(), ticked = new Set(), open = new Set(app.query.find ? [app.query.find] : []);
  const grid = h("div", { class: "wide" }), bar = h("div"), top = h("div", { class: "tools" });
  const find = input(app.query.find ?? "", { type: "search", "aria-label": "Find column", placeholder: "Find column", oninput: () => draw(), style: { width: "200px" } });
  const only = checkbox(false, { onchange: () => draw() }), blanks = checkbox();
  let profile = profiles.get(key), last = null;

  const now = (c) => ({ type: c.type, role: info.roles[c.column] ?? "", ...edits.get(c.column) });
  const edit = (c, change) => {
    const next = { ...edits.get(c.column), ...change };
    if (next.type === c.type) delete next.type;
    if (next.role === (info.roles[c.column] ?? "")) delete next.role;
    Object.keys(next).length ? edits.set(c.column, next) : edits.delete(c.column);
    if (change.role === "target") for (const o of all) if (o !== c && now(o).role === "target") edit(o, { role: "" });
  };
  const words = !model ? ROW_WORDS : app.view.task === "forecasting" ? SERIES_WORDS : ROLE_WORDS;
  const auto = (c) => (now(c).type === "text" ? "Not used (free text)" : model ? "Input (automatic)" : namesRows(c.column) ? "Not used (names the rows)" : "Used (automatic)");
  const roleOptions = (c) => [["", auto(c)], ...Object.entries(words)];
  const typeOptions = Object.keys(app.info.types).map((k) => [k, k.replaceAll("_", " ")]);

  function draw() {
    if (profile) measured(profile);
    const facts = new Map((profile?.columns ?? []).map((c) => [c.name, c]));
    const link = new Map((profile?.target_relation ?? []).map((r) => [r.column, r.strength]));
    const found = new Map();
    for (const w of profile?.warnings ?? []) found.set(w.column, [...(found.get(w.column) ?? []), w]);
    const wanted = find.value.toLowerCase();
    const rows = all.filter((c) => c.column.toLowerCase().includes(wanted) && (!only.checked || found.has(c.column)));
    const fact = (c, read) => (facts.has(c.column) ? read(facts.get(c.column)) : profile ? "–" : measuring.has(key) ? h("i", null, "…") : ""); // dots only while the numbers are on their way
    const value = (read) => (c) => (facts.has(c.column) ? read(facts.get(c.column)) : null);
    grid.replaceChildren(table([
      { key: "tick", label: "", render: (c) => checkbox(ticked.has(c.column), { "aria-label": `Select ${c.column}`, onclick: (e) => {
        const between = e.shiftKey && last ? rows.slice(...[rows.indexOf(last), rows.indexOf(c)].sort((a, b) => a - b).map((n, i) => n + i)) : [c];
        for (const r of between) e.target.checked ? ticked.add(r.column) : ticked.delete(r.column);
        last = c;
        between.length > 1 ? draw() : drawTop(rows, found);
      } }) },
      { key: "column", label: "Column", sort: true, render: (c) => [h("span", { class: "column" }, h("span", { class: "kind", "aria-hidden": "true" }, kindOf(now(c).type)), button(c.column, () => {
        open.has(c.column) ? open.delete(c.column) : open.add(c.column);
        draw();
      }, "text", { "aria-expanded": String(open.has(c.column)) })), (found.get(c.column) ?? []).map((w) => h("small", { class: "warn", title: w.evidence }, FINDINGS[w.kind] ?? w.kind))] },
      { key: "type", label: "Type", render: (c) => c.type ? select(typeOptions, now(c).type, (type) => { edit(c, { type }); draw(); }, { "aria-label": `Type of ${c.column}`, class: edits.get(c.column)?.type ? "changed" : "" }) : h("i", null, "calculated") },
      { key: "role", label: "Used as", render: (c) => select(roleOptions(c), now(c).role, (role) => { edit(c, { role }); draw(); }, { "aria-label": `${c.column} is used as`, class: `${now(c).role === "target" ? "target" : ""} ${edits.get(c.column)?.role != null ? "changed" : ""}` }) },
      { key: "shape", label: "Shape", render: (c) => fact(c, (f) => (f.histogram ? histogram("", f.histogram, "", true) : f.top?.[0] ? (f.top[0].count > 0.02 * f.count ? `${pct(f.top[0].count / f.count, 0)} ${f.top[0].value}` : h("i", null, "mostly different")) : "–")) },
      { key: "missing", label: "Missing", num: true, sort: value((f) => f.missing), render: (c) => fact(c, (f) => (f.missing ? h("span", { class: "blank" }, h("span", null, h("span", { style: { width: `${f.missing_pct}%` } })), `${f.missing_pct.toFixed(1)}%`) : "0")) },
      { key: "unique", label: "Different", num: true, sort: value((f) => f.unique), render: (c) => fact(c, (f) => num(f.unique)) },
      { key: "average", label: "Average", num: true, render: (c) => fact(c, (f) => num(f.mean)) },
      profile?.target && { key: "link", label: `Goes with ${profile.target}`, num: true, sort: (c) => link.get(c.column) ?? null, render: (c) => (link.has(c.column) ? link.get(c.column).toFixed(2) : "–") },
    ], rows.slice(0, SHOWN), { label: `Columns of ${name}`, picked: (c) => ticked.has(c.column), more: (c) => open.has(c.column) && facts.has(c.column) && detail(app, profile, facts.get(c.column), found.get(c.column), c, edit, draw, info) }));
    if (rows.length > SHOWN) grid.append(h("p", null, h("small", null, `The first ${SHOWN} of ${num(rows.length)} columns. Use Find column for the others.`)));
    drawTop(rows, found);
    drawBar();
  }
  function drawTop(rows, found) {
    const chosen = all.filter((c) => ticked.has(c.column));
    const many = (label, options, key) => select([["-", label], ...options], "-", (v) => { for (const c of chosen) if (key === "role" || c.type) edit(c, { [key]: v }); draw(); }, { "aria-label": label, style: { width: "auto" } });
    if (document.activeElement !== find) top.replaceChildren(find); // keeps the cursor while typing
    while (top.children.length > 1) top.lastChild.remove();
    top.append(...(chosen.length ? [h("span", null, `${chosen.length} selected`), many("Set type…", typeOptions, "type"), many("Set used as…", [["", "Automatic"], ...Object.entries(words).filter(([k]) => ["feature", "ignore"].includes(k))], "role"), button("Clean…", () => cleanDialog(app, name, { columns: chosen.map((c) => c.column) }), "text", { "aria-label": "Clean the selected columns" }), button("Clear", () => { ticked.clear(); draw(); }, "text")]
      : [button("Select all shown", () => { for (const c of rows) ticked.add(c.column); draw(); }, "text"), ...(found.size ? [tick(`Only the ${found.size} with a finding`, only)] : [])]));
  }
  function drawBar() {
    if (!edits.size) return bar.replaceChildren();
    const types = Object.fromEntries([...edits].filter(([, e]) => e.type).map(([c, e]) => [c, e.type]));
    const roles = Object.fromEntries([...edits].filter(([, e]) => e.role != null).map(([c, e]) => [c, e.role || null]));
    const said = h("div", { role: "alert" });
    bar.replaceChildren(h("div", { class: "savebar" }, h("b", null, plural(Object.keys(types).length + Object.keys(roles).length, "unsaved change")),
      Object.keys(types).length > 0 && tick("Turn values that do not fit into blanks", blanks),
      button("Save", async () => {
        let saved = "";
        try {
          if (Object.keys(types).length) {
            await app.act("types", { table: name, types, accept_blanks: blanks.checked, revision: app.view.revision });
            saved = "The types were saved, the uses were not. ";
          }
          if (Object.keys(roles).length) await app.act("roles", { table: name, roles, ...(saved ? {} : { revision: app.view.revision }) });
          toast("Saved.");
          app.reload();
        } catch (error) {
          said.replaceChildren(saved, problem(error));
        }
      }, "main"), button("Undo", () => { edits.clear(); draw(); }),
      app.view.split?.table === name && h("small", null, "A changed type or target makes the split out of date."), said));
  }
  async function measure() {
    const { node, say } = progress();
    let going = measuring.get(key);
    if (!going) {
      going = { said: ["Waiting"] };
      const pass = (stage, cancel, share) => going.show(...(going.said = [stage, () => { going.stopped = true; return cancel(); }, share]));
      going.done = app.run("profile", { table: name }, `Measure ${name}`, { always: true, say: pass }).finally(() => measuring.delete(key));
      measuring.set(key, going);
    }
    // The work outlives this view: whoever comes back to the table sees how far it is.
    going.show = (stage, ...more) => say(`Measuring the columns. ${stage}`, ...more);
    going.show(...going.said);
    status.replaceChildren(node);
    draw();
    try {
      const result = await going.done;
      if (!result) {
        offer(going.stopped ? "Measuring was cancelled." : "Measuring made way for other work.");
        return draw();
      }
      status.replaceChildren();
      profiles.set(key, result);
      profile = result;
      draw();
    } catch (error) {
      status.replaceChildren(problem(error));
      draw();
    }
  }
  const offer = (why) => status.replaceChildren(h("p", null, `${why} `, button("Measure the columns", measure, "text")));
  const status = h("div");
  if (!profile && (info.rows <= QUICK || measuring.has(key))) measure();
  else {
    if (!profile) offer(`${plural(info.rows, "row")}: measuring every column takes a while.`);
    draw();
  }
  return [h("header", null, tabs, top), info.notes.length > 0 && fold(`${plural(info.notes.length, "note")} from the import`, list(info.notes)), status, grid, bar];
}

function detail(app, p, f, warnings = [], c, edit, draw, info) {
  const title = `${f.name} in ${p.table}`, unused = info.roles[c.column] === "ignore";
  const keep = (extra) => app.keep({ title, table: p.table, text: `${f.name}: ${plural(f.count, "value")}, ${pct(f.missing_pct / 100)} missing.`, scope: p.note, ...extra });
  const rows = f.histogram ? f.histogram.counts.map((n, i) => ({ from: f.histogram.edges[i], to: f.histogram.edges[i + 1], rows: n }))
    : [...(f.top ?? []).map((t) => ({ label: t.value, value: t.count })), ...(f.other ? [{ label: "All other values", value: f.other, tone: "--c-rest" }] : [])];
  return h("div", { class: "form" },
    warnings.map((w) => notice("warn", `${FINDINGS[w.kind] ?? w.kind}. ${w.evidence}`, app.view.task !== "analysis" && !unused && button("Do not use this column", () => { edit(c, { role: "ignore" }); draw(); }, "text"))),
    h("div", { class: "row" }, button(`Clean ${f.name}…`, () => cleanDialog(app, p.table, { columns: [f.name] }))),
    h("div", { class: "pair" },
      !rows.length ? h("p", null, "Every value is missing.") : f.histogram
        ? chart({ title, keep, svg: histogram(title, f.histogram, f.name), data: { columns: [{ key: "from" }, { key: "to" }, { key: "rows", num: true }], rows } })
        : chart({ title, keep, svg: bars(title, rows), data: { columns: [{ key: "label", label: f.name }, { key: "value", label: "rows", num: true }], rows } }),
      facts([["Filled in", num(f.count)], ["Missing", `${num(f.missing)} (${f.missing_pct.toFixed(1)}%)`], ["Different values", num(f.unique)],
        ...(f.kind === "number" ? [["Average", num(f.mean)], ["Median", num(f.quantiles["50%"])], ["Middle half", `${num(f.quantiles["25%"])} to ${num(f.quantiles["75%"])}`], ["Spread (SD)", num(f.sd)], ["Zeros", num(f.zeros)]] : []),
        f.min != null && ["Lowest to highest", `${num(f.min)} to ${num(f.max)}`], f.kind === "category" && ["Longest text", plural(f.longest, "character")]])));
}

// ---- adding data

export function addData(app) {
  const names = Object.keys(app.view.tables);
  const name = input("", { maxlength: 64, required: true });
  const like = select([["", "Work it out from the file"], ...names.map((n) => [n, `Same as "${n}"`])], "");
  const sheet = input(""), header = input(1, { type: "number", min: 1 }), sql = h("textarea", { rows: 2, class: "mono" });
  let source = null;
  const chosen = h("p", { role: "status" });
  const choose = (from, label) => {
    source = from;
    chosen.textContent = `Chosen: ${label}`;
    name.value = label.replace(/\.[^.]+$/, "").replace(/[^A-Za-z0-9 _-]+/g, "_").replace(/^[^A-Za-z0-9]+/, "").slice(0, 64);
  };
  const file = h("input", { type: "file", accept: ".csv,.tsv,.txt,.xlsx,.xls,.xlsm,.xlsb,.ods,.parquet,.sqlite,.sqlite3,.db,.duckdb,.ddb", "aria-label": "Choose a file", onchange: () => file.files[0] && choose({ upload: file.files[0] }, file.files[0].name) });
  const drop = h("div", { class: "drop form" }, h("p", null, "Drop a file here, or choose one"), file,
    fold("Open from an approved folder (best for large files)", browser(app, choose)));
  drop.addEventListener("dragover", (e) => { e.preventDefault(); drop.classList.add("over"); });
  drop.addEventListener("dragleave", () => drop.classList.remove("over"));
  drop.addEventListener("drop", (e) => {
    e.preventDefault();
    drop.classList.remove("over");
    if (e.dataTransfer.files[0]) choose({ upload: e.dataTransfer.files[0] }, e.dataTransfer.files[0].name);
  });
  const options = fold("File options", field("Excel sheet", sheet, "Empty means the first sheet."), field("Row with the column names", header, "Raise this when there are title rows above the table."), field("SQL query (SQLite and DuckDB files only)", sql, "Needed when the file holds more than one table. For other files, import them first and then use Query with SQL."));
  const { close } = dialog("Add data", form("Import", async (say) => {
    if (!source) throw new Error("Choose a file first.");
    const params = { name: name.value, like: like.value || null, sheet: sheet.value || null, header_row: Number(header.value) || 1, sql: sql.value.trim() || null };
    if (source.upload instanceof Blob) {
      const sent = await upload(app.id, source.upload, say);
      if (!sent) return;
      source = { upload: sent.upload };
    }
    try {
      const result = await app.run("import", { ...params, ...source }, `Import ${name.value}`, { say, at: app.address("data", { table: name.value }) });
      if (!result) return;
      close();
      app.go("data", { table: result.table });
    } catch (error) {
      if (error.code === "title_rows") {
        options.open = true;
        header.value = error.details?.[0]?.header_row ?? header.value;
      }
      throw error;
    }
  }, drop, chosen, field("Table name", name), names.length > 0 && field("Types and uses", like, "For next month's file or rows to predict, reuse a table you already set up."), options), [closer()]);
}

function browser(app, choose) {
  const box = h("div", { class: "form" });
  async function open(root, path) {
    try {
      const found = await get(`files?root=${url(root)}&path=${url(path)}`);
      const inside = (n) => (path ? `${path}/${n}` : n);
      box.replaceChildren(field("Folder", select(Object.keys(app.info.roots), root, (r) => open(r, ""))), h("small", null, `/${path}`),
        h("ul", { class: "files" }, path && h("li", null, button("↑ Up", () => open(root, path.split("/").slice(0, -1).join("/")))),
          found.entries.map((e) => h("li", null, button(e.folder ? `▸ ${e.name}` : `${e.name}, ${size(e.bytes)}`, () => (e.folder ? open(root, inside(e.name)) : choose({ root, file: inside(e.name) }, e.name))))),
          !found.entries.length && h("li", null, "No data files here.")));
    } catch (error) {
      box.replaceChildren(problem(error));
    }
  }
  open(Object.keys(app.info.roots)[0], "");
  return box;
}
