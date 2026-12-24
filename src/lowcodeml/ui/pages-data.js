// Explorer, Data and Transform: what is in the project, what the columns mean, and changes to the table.
import { button, card, checks, chip, closer, dialog, empty, facts, field, form, get, h, input, note, num, pct, plural, post, problem, select, size, table, toast, url, when, FINISHED, picker } from "./core.js";
import { bars, chart, histogram } from "./charts.js";

// ---- explorer

export async function explorerPage(app) {
  const { view } = app;
  const [jobs, runs] = await Promise.all([get(`${app.home()}/jobs`), get(`${app.home()}/runs`)]);
  const names = Object.keys(view.tables);
  if (!names.length) return { title: app.id, subtitle: app.taskWords[view.task], body: noData(app) };
  const model = view.task !== "analysis";
  const hasTarget = names.some((t) => Object.values(view.tables[t].roles).includes("target"));
  const done = (ok, text, link) => h("li", null, ok ? chip("Done", "good") : chip("To do"), " ", h("a", { href: link }, text));
  return {
    title: app.id,
    subtitle: `${app.taskWords[view.task]} · ${plural(names.length, "table")} · ${plural(runs.length, "run")}`,
    actions: button("Add data", () => addData(app), "main"),
    body: h("div", { class: "stack" },
      h("div", { class: "pair" },
        card("Answer a question",
          h("ul", { class: "files" },
            [["Is the difference real?", "groups"], ["Do two things go together?", "relate"], ["Why did a number change?", "change"], ["What goes with an outcome?", "regression"]].map(([text, q]) =>
              h("li", null, h("a", { href: app.address("visualize", "statistics", { q }) }, text))),
            h("li", null, h("a", { href: app.address("visualize", "explore") }, "Make a chart or a summary table")))),
        model
          ? card("Build a model", h("ul", { class: "files" },
            done(hasTarget, "Choose the column to predict", app.address("data", "schema")),
            done(!!view.split && !view.split.stale, "Set test rows aside", app.address("data", "splits")),
            done(runs.some((r) => r.model !== "baseline"), "Train and compare models", app.address("studio", "configuration")),
            done(view.split?.evaluations.length > 0, "Do the final evaluation, once", app.address("studio", "runs")),
            done((await get(`${app.home()}/models`)).length > 0, "Register the model you chose", app.address("studio", "artifacts"))))
          : card("Predict something", h("p", { class: "soft" }, "This project answers questions. To train models, change its purpose."),
            h("p", null, h("a", { href: app.address("settings") }, "Change the purpose in Settings")))),
      card("Tables", table([
        { key: "name", label: "Table" }, { key: "file", label: "From file" }, { key: "rows", label: "Rows", num: true },
        { key: "columns", label: "Columns", num: true }, { key: "imported", label: "Added", render: (r) => when(r.imported) },
      ], names.map((name) => ({ name, file: view.tables[name].source.name, rows: view.tables[name].rows, columns: Object.keys(view.tables[name].types).length, imported: view.tables[name].imported })),
      { pick: (r) => app.go("data", "table", { table: r.name }) })),
      jobs.length > 0 && card("Recent work", table([
        { key: "kind", label: "What", render: (j) => j.kind.replaceAll("_", " ") },
        { key: "created", label: "Started", render: (j) => when(j.created) },
        { key: "state", label: "State", render: (j) => chip(j.state, { succeeded: "good", failed: "bad", interrupted: "warn" }[j.state]) },
        { key: "error", label: "Message", wrap: true, render: (j) => j.error?.message ?? "" },
        { key: "cancel", label: "", render: (j) => (FINISHED.has(j.state) ? "" : button("Cancel", async () => { await post(`${app.home()}/jobs/${j.id}/cancel`); app.reload(); }, "plain")) },
      ], jobs.slice(0, 12)))),
  };
}

const noData = (app) => empty("Add a data file", "CSV, Excel, Parquet or SQLite. The file is copied into the project, so the original is never changed.", button("Add data", () => addData(app), "main"));

// ---- adding data

export function addData(app) {
  const names = Object.keys(app.view.tables);
  const name = input("", { maxlength: 64 });
  const like = select([["", "Work it out from the file"], ...names.map((n) => [n, `Same meaning as "${n}"`])], "");
  const sheet = input(""), header = input(1, { type: "number", min: 1 }), sql = h("textarea", { rows: 2 });
  let source = null;
  const chosen = h("p", { role: "status" });
  const choose = (from, label) => {
    source = from;
    chosen.replaceChildren(chip("Chosen", "tint"), " ", label);
    name.value ||= label.replace(/\.[^.]+$/, "").replace(/[^A-Za-z0-9 _-]+/g, "_").replace(/^[^A-Za-z0-9]+/, "").slice(0, 64);
  };
  const picker = h("input", { type: "file", accept: ".csv,.tsv,.txt,.xlsx,.xls,.xlsm,.xlsb,.ods,.parquet,.sqlite,.sqlite3,.db", "aria-label": "Choose a file", onchange: () => picker.files[0] && choose({ upload: picker.files[0] }, picker.files[0].name) });
  const drop = h("div", { class: "drop" }, h("p", null, "Drop a file here, or choose one"), h("div", { style: { margin: "10px auto 0", "max-width": "300px" } }, picker));
  drop.addEventListener("dragover", (e) => { e.preventDefault(); drop.classList.add("over"); });
  drop.addEventListener("dragleave", () => drop.classList.remove("over"));
  drop.addEventListener("drop", (e) => {
    e.preventDefault();
    drop.classList.remove("over");
    const file = e.dataTransfer.files[0];
    if (file) choose({ upload: file }, file.name);
  });
  const { close } = dialog("Add data", form("Import", async () => {
    if (!source) throw new Error("Choose a file first.");
    const params = { name: name.value, like: like.value || null, sheet: sheet.value || null, header_row: Number(header.value) || 1, sql: sql.value.trim() || null };
    if (source.upload) {
      chosen.textContent = `Copying ${source.upload.name} (${size(source.upload.size)})…`;
      params.upload = (await post(`${app.home()}/uploads?name=${url(source.upload.name)}`, source.upload)).upload;
    } else Object.assign(params, source);
    const result = await app.run("import", params, `Import ${name.value}`);
    close();
    if (result) app.go("data", "schema", { table: result.table });
    else app.reload();
  }, drop, h("details", null, h("summary", null, "Open from an approved folder (best for large files)"), browser(app, choose)), chosen,
  field("Table name", name), names.length > 0 && field("Types and roles", like, "For next month's file, or rows to score, reuse a table you already set up."),
  h("details", null, h("summary", null, "File options"), h("div", { class: "form" },
    field("Excel sheet", sheet, "Empty means the first sheet."), field("Row with the column names", header, "Raise this when there are title rows above the table."),
    field("SQL query (SQLite only)", sql, "Use it to join tables or pick columns.")))), [closer()]);
}

function browser(app, choose) {
  const box = h("div");
  async function open(root, path) {
    try {
      const found = await get(`files?root=${url(root)}&path=${url(path)}`);
      const inside = (n) => (path ? `${path}/${n}` : n);
      box.replaceChildren(
        field("Folder", select(Object.keys(app.info.roots), root, (r) => open(r, ""))),
        h("p", { class: "soft small" }, `/${path}`),
        h("ul", { class: "files" },
          path && h("li", null, button("↑ Up", () => open(root, path.split("/").slice(0, -1).join("/")))),
          found.entries.map((e) => h("li", null, button(e.folder ? `▸ ${e.name}` : `${e.name} · ${size(e.bytes)}`, () => (e.folder ? open(root, inside(e.name)) : choose({ root, file: inside(e.name) }, e.name))))),
          !found.entries.length && h("li", { class: "soft" }, "No data files here.")));
    } catch (error) {
      box.replaceChildren(problem(error));
    }
  }
  open(Object.keys(app.info.roots)[0], "");
  return box;
}

// ---- data

const DATA_TABS = [["table", "Table"], ["schema", "Schema"], ["profile", "Profile"], ["quality", "Quality"], ["splits", "Splits"], ["lineage", "Lineage"]];

export async function dataPage(app, tab) {
  const names = Object.keys(app.view.tables);
  if (!names.length) return { title: "Data", subtitle: "Nothing added yet", body: noData(app) };
  const name = names.includes(app.query.table) ? app.query.table : names[0];
  const info = app.view.tables[name];
  tab ||= "table";
  const body = await { table: rowsTab, schema: schemaTab, profile: profileTab, quality: qualityTab, splits: splitsTab, lineage: lineageTab }[tab](app, name, info);
  return {
    title: name,
    subtitle: `${info.source.name} · ${plural(info.rows, "row")} · ${plural(Object.keys(info.types).length, "column")} · original file preserved`,
    actions: [
      names.length > 1 && picker("Table", names, name, (n) => app.go("data", tab, { table: n })),
      button("Add data", () => addData(app)),
    ],
    tabs: DATA_TABS,
    tab,
    body,
  };
}

async function rowsTab(app, name) {
  const holder = h("div");
  const step = 100;
  async function open(offset) {
    const page = await get(`${app.home()}/tables/${url(name)}/rows?offset=${offset}&limit=${step}`);
    holder.replaceChildren(card([`Rows ${num(offset + 1)} to ${num(offset + page.rows.length)} of ${num(page.total)}`,
      button("Previous", () => open(Math.max(0, offset - step)), "", { disabled: offset === 0 }),
      button("Next", () => open(offset + step), "", { disabled: offset + step >= page.total })],
    h("p", { class: "soft small" }, page.note),
    table(page.columns.map((key) => ({ key, num: typeof page.rows[0]?.[key] === "number" })), page.rows, { label: `Rows of ${name}` })));
  }
  await open(0);
  return holder;
}

const ROLE_WORDS = {
  "": "Not set (used as input)", target: "Target: what to predict", id: "Identifier", feature: "Input", ignore: "Ignore", group: "Group: keep its rows together", time: "Time: predict later from earlier",
};
const ROLE_SHORT = { target: "Target", id: "Identifier", feature: "Input", ignore: "Ignored", group: "Group", time: "Time" };

function schemaTab(app, name, info) {
  const columns = [...Object.entries(info.types).map(([column, type]) => ({ column, type })), ...info.derived.map((column) => ({ column, type: "calculated" }))];
  const wanted = app.query.column ?? columns[0].column;
  const current = columns.find((c) => c.column === wanted) ?? columns[0];
  const type = select(Object.entries(app.info.types).map(([k, words]) => [k, `${k}: ${words}`]), current.type);
  const role = select(Object.entries(ROLE_WORDS).filter(([k]) => k || !info.roles[current.column]), info.roles[current.column] ?? "");
  const blanks = h("input", { type: "checkbox" });
  const inspector = card("Column inspector", h("p", { class: "mono lead" }, current.column), form("Save", async () => {
    const before = app.view.revision;
    if (current.type !== "calculated" && type.value !== current.type) {
      await app.act("types", { table: name, types: { [current.column]: type.value }, accept_blanks: blanks.checked, revision: before });
      if (role.value && role.value !== info.roles[current.column]) await app.act("roles", { table: name, roles: { [current.column]: role.value } });
    } else if (role.value && role.value !== info.roles[current.column]) {
      await app.act("roles", { table: name, roles: { [current.column]: role.value }, revision: before });
    }
    toast(`Saved ${current.column}.`);
    app.reload();
  },
  current.type === "calculated" ? h("p", { class: "soft" }, "Calculated by a step on the Transform page.") : [
    field("Data type", type), h("label", { class: "check small" }, blanks, "Turn values that do not fit into blanks")],
  field("Role", role)),
  h("hr"), h("p", { class: "soft small" }, "Postal codes and customer numbers identify things. Keep them as text or category, so leading zeros survive."),
  app.view.split?.table === name && h("p", { class: "soft small" }, "A changed type makes the current split out of date. Existing runs stay as they are."));
  return h("div", { class: "cols" }, h("div", { class: "stack" },
    info.notes.length > 0 && note("warn", "Check these columns", h("ul", null, info.notes.map((n) => h("li", null, n)))),
    card("Columns", table([
      { key: "column", label: "Column" }, { key: "type", label: "Type" },
      { key: "role", label: "Role", render: (c) => ROLE_SHORT[info.roles[c.column]] ?? h("i", null, "not set") },
    ], columns, { pick: (c) => app.go("data", "schema", { table: name, column: c.column }), picked: (c) => c === current }),
    h("p", { class: "soft small" }, "Choose a row to change its type or role.")),
    app.view.split?.table === name && ledger(app.view.split)), inspector);
}

/** Which rows are used for what. Shown wherever rows are chosen or scored. */
export function ledger(split) {
  const { dev, test } = split.rows;
  const parts = [[`Training and validation`, dev, "--c1"], ["Final test", test, "--c-rest"], ["Not used", split.excluded, "--c3"]].filter((p) => p[1]);
  const total = parts.reduce((sum, p) => sum + p[1], 0);
  const opened = split.evaluations.length;
  return card(["Which rows are used", opened ? chip(`Final test opened ${opened}×`, "warn") : test ? chip("Final test locked", "warn") : chip("No test rows", "warn")],
    h("div", { class: "ledger-bar", "aria-hidden": "true" }, parts.map(([, n, tone]) => h("span", { style: { flex: String(n / total), background: `var(${tone})` } }))),
    h("div", { class: "ledger-text" }, parts.map(([label, n, tone]) => h("span", null, h("span", { class: "dot", style: { background: `var(${tone})` } }), `${label} ${num(n)}`))),
    h("p", { class: "soft small" }, `${split.settings.folds} folds · ${split.settings.strategy} split · seed ${split.settings.seed}. Anything learned from data is learned from training rows only.`));
}

// Profiles take time on large tables, so one is kept per table state while the page is open.
const profiles = new Map();
async function profileOf(app, name, fresh) {
  const key = `${app.id}/${name}/${app.view.revision}`;
  if (fresh || !profiles.has(key)) {
    const result = await app.run("profile", { table: name }, `Profile ${name}`);
    if (result) profiles.set(key, result);
  }
  return profiles.get(key);
}
const noProfile = (app) => empty("No profile yet", "The profile was cancelled or is still running.", button("Try again", app.reload, "main"));

async function profileTab(app, name) {
  const p = await profileOf(app, name);
  if (!p) return noProfile(app);
  const current = p.columns.find((c) => c.name === app.query.column) ?? p.columns[0];
  const strength = Object.fromEntries((p.target_relation ?? []).map((r) => [r.column, r.strength]));
  const pick = (c) => app.go("data", "profile", { table: name, column: c.name });
  return h("div", { class: "stack" },
    h("div", { class: "pair" }, columnChart(app, p, current), card(current.name, columnFacts(current))),
    card([`${plural(p.columns.length, "column")}`, h("span", { class: "soft small" }, p.note)], table([
      { key: "name", label: "Column" }, { key: "type", label: "Type" },
      { key: "shape", label: "Shape", render: (c) => (c.histogram ? histogram("", c.histogram, "", true) : c.top ? `${c.top[0]?.value} (${pct(c.top[0]?.count / c.count, 0)})` : "–") },
      { key: "missing_pct", label: "Missing", num: true, render: (c) => (c.missing ? `${c.missing_pct.toFixed(1)}%` : "0%") },
      { key: "unique", label: "Different values", num: true },
      { key: "mean", label: "Average", num: true, render: (c) => num(c.mean) },
      p.target && { key: "link", label: `Goes with ${p.target}`, num: true, render: (c) => (strength[c.name] == null ? "–" : strength[c.name].toFixed(2)) },
    ].filter(Boolean), p.columns, { pick, picked: (c) => c === current }),
    p.target && h("p", { class: "soft small" }, `"Goes with ${p.target}" runs from 0 (not at all) to 1 (exactly). It shows association, not cause.`)));
}
function columnChart(app, p, c) {
  const title = `${c.name} in ${p.table}`;
  const keep = (extra) => app.keep({ title, text: `${c.name}: ${plural(c.count, "value")}, ${pct(c.missing_pct / 100)} missing.`, scope: p.note, ...extra });
  if (c.histogram) {
    const rows = c.histogram.counts.map((n, i) => ({ from: c.histogram.edges[i], to: c.histogram.edges[i + 1], rows: n }));
    return card("Distribution", chart({ title, keep, svg: histogram(title, c.histogram, c.name), data: { columns: [{ key: "from" }, { key: "to" }, { key: "rows", num: true }], rows } }));
  }
  if (!c.top) return card("Distribution", h("p", { class: "soft" }, "Every value is missing."));
  const rows = [...c.top.map((t) => ({ label: t.value, value: t.count })), ...(c.other ? [{ label: "All other values", value: c.other, tone: "--c-rest" }] : [])];
  return card("Most common values", chart({ title, keep, svg: bars(title, rows), data: { columns: [{ key: "label", label: c.name }, { key: "value", label: "rows", num: true }], rows } }));
}
const columnFacts = (c) => facts([
  ["Filled in", num(c.count)], ["Missing", `${num(c.missing)} (${c.missing_pct.toFixed(1)}%)`], ["Different values", num(c.unique)],
  c.kind === "number" && ["Average", num(c.mean)], c.kind === "number" && ["Median", num(c.quantiles["50%"])],
  c.kind === "number" && ["Typical spread (SD)", num(c.sd)], c.min != null && ["Lowest to highest", `${num(c.min)} to ${num(c.max)}`],
  c.kind === "number" && ["Middle half", `${num(c.quantiles["25%"])} to ${num(c.quantiles["75%"])}`], c.kind === "number" && ["Zeros", num(c.zeros)],
  c.kind === "category" && ["Longest text", plural(c.longest, "character")],
]);

const KINDS = { answer: ["May give away the answer", "bad"], id: ["Identifier goes with the target", "warn"], missing: ["Not in the rows to score", "bad"], "new values": ["New values", "warn"], empty: ["Empty", "warn"], constant: ["Never changes", "warn"], "repeated id": ["Repeated identifier", "warn"], identifier: ["Almost all different", "warn"] };
async function qualityTab(app, name, info) {
  const p = await profileOf(app, name);
  if (!p) return noProfile(app);
  const incomplete = p.columns.filter((c) => c.missing).sort((a, b) => b.missing - a.missing);
  const rows = incomplete.slice(0, 25).map((c) => ({ label: c.name, value: c.missing_pct / 100, tip: `${num(c.missing)} rows (${c.missing_pct.toFixed(1)}%)` }));
  const ignore = async (column) => {
    await app.act("roles", { table: name, roles: { [column]: "ignore" } });
    toast(`${column} is now ignored in models.`);
    app.reload();
  };
  return h("div", { class: "stack" },
    card(["Findings", h("span", { class: "soft small" }, p.note)], p.warnings.length
      ? table([
        { key: "column", label: "Column" }, { key: "kind", label: "Finding", render: (w) => chip(...(KINDS[w.kind] ?? [w.kind])) },
        { key: "evidence", label: "Evidence", wrap: true },
        { key: "do", label: "", render: (w) => (info.roles[w.column] === "ignore" ? "Ignored" : button("Ignore in models", () => ignore(w.column), "plain")) },
      ], p.warnings)
      : h("p", null, chip("Nothing suspicious found", "good")),
    h("p", { class: "soft small" }, p.target ? "Nothing is removed for you. A column that is only known after the outcome should be ignored, even when it is not listed here." : "Choose a target column to also check for columns that give the answer away.")),
    info.notes.length > 0 && card("Notes from the import", h("ul", null, info.notes.map((n) => h("li", null, n)))),
    rows.length > 0 && card("Missing values", chart({ title: `Missing values in ${name}`, svg: bars("Missing values", rows, { format: (v) => pct(v) }), data: { columns: [{ key: "name", label: "column" }, { key: "missing", num: true }, { key: "missing_pct", label: "missing %", num: true }], rows: incomplete } })));
}

function splitsTab(app, name, info) {
  const { task, split } = app.view;
  if (task === "analysis") return empty("No split needed", "Splits are for models. To predict something, change the purpose of this project in Settings.", h("a", { class: "button main", href: app.address("settings") }, "Open Settings"));
  const target = Object.keys(info.roles).find((c) => info.roles[c] === "target");
  if (!target) return empty("Choose what to predict", "Give one column the role Target. The split keeps some rows aside, so the final score is honest.", h("a", { class: "button main", href: app.address("data", "schema", { table: name }) }, "Open Schema"));
  const has = (role) => Object.values(info.roles).includes(role);
  const strategy = select([
    ["", "Recommended for these roles"], ["random", "Random rows"], ...(task === "classification" ? [["stratified", "Same share of each outcome in every fold"]] : []),
    ...(has("group") ? [["group", "Keep groups together"]] : []), ...(has("time") ? [["time", "Train on earlier rows, validate on later rows"]] : []),
  ], "");
  const folds = input(5, { type: "number", min: 2, max: 50 }), test = input(20, { type: "number", min: 0, max: 80 }), seed = input(42, { type: "number" }), positive = input("");
  const make = async () => {
    await app.run("split", { table: name, strategy: strategy.value || null, folds: Number(folds.value), test_size: Number(test.value) / 100, seed: Number(seed.value), positive: positive.value || null }, "Split the rows");
    app.reload();
  };
  const mine = split?.table === name ? split : null;
  return h("div", { class: "cols" }, h("div", { class: "stack" },
    mine?.stale && note("warn", "This split is out of date", "The data, types or steps changed after it was made. Create a new one before training."),
    mine?.warnings.length > 0 && note("warn", "Check this split", h("ul", null, mine.warnings.map((w) => h("li", null, w)))),
    mine ? ledger(mine) : empty("No split yet", `The test rows stay locked until you decide on a model for "${target}".`),
    mine && card("Folds", chart({ title: "Rows in each fold", svg: bars("Rows in each fold", mine.rows.folds.map((n, i) => ({ label: `Fold ${i + 1}`, value: n }))), data: { columns: [{ key: "fold" }, { key: "rows", num: true }], rows: mine.rows.folds.map((n, i) => ({ fold: i + 1, rows: n })) } }),
      mine.classes && h("p", { class: "soft small" }, `Predicting the chance of "${(mine.labels ?? mine.classes)[1]}" in ${mine.target}.`))),
  card(mine ? "Make a new split" : "Split the rows", form(mine ? "Create new split" : "Create split", make,
    field("Method", strategy), field("Folds", folds, "Each fold is used once for validation."), field("Final test rows (%)", test, "Locked until the final evaluation."),
    task === "classification" && field("Outcome to predict", positive, "Empty means the last value in alphabetical order."), field("Seed", seed, "The same seed gives the same rows.")),
  mine && h("p", { class: "soft small" }, "Runs on different splits cannot be ranked against each other.")));
}

async function lineageTab(app, name, info) {
  const [runs, audit] = await Promise.all([get(`${app.home()}/runs`), get(`${app.home()}/audit`)]);
  const mine = runs.filter((r) => r.table === name);
  return h("div", { class: "stack" }, h("div", { class: "pair" },
    card("Where it came from", facts([
      ["File", info.source.name], ["Size", size(info.source.bytes)], ["SHA-256", h("span", { class: "mono" }, info.source.sha256)], ["Added", when(info.imported)], ["Snapshot", h("span", { class: "mono" }, info.id)],
      Object.keys(info.options).length > 0 && ["Options", JSON.stringify(info.options)],
    ])),
    card("What was done with it", facts([
      ["Steps", info.steps.length ? info.steps.map(describeStep).join("; ") : "none"], ["Current split", app.view.split?.table === name ? app.view.split.id : "none"], ["Runs", mine.length ? mine.map((r) => r.id).join(", ") : "none"],
    ]))),
  card("Events", table([{ key: "time", label: "When", render: (e) => when(e.time) }, { key: "event", label: "Event" }], audit.events.filter((e) => e.table === name).toReversed())),
  card("Remove from project", h("p", { class: "soft" }, "The table disappears from the lists. Its files stay on disk, because runs may refer to them."), h("p", null, button("Remove table…", () => dialog(`Remove "${name}"?`, h("p", null, "You can add the file again later."), [closer(), (close) => button("Remove", async () => {
    await app.act("remove_table", { table: name });
    close();
    app.go("explorer");
  }, "main")])))));
}

// ---- transform

export const describeStep = (step) => ({
  derive: () => `${step.name} = ${step.formula}`,
  filter: () => `keep rows where ${step.formula}`,
  replace: () => `in ${step.column}, replace ${Object.entries(step.values ?? {}).map(([a, b]) => `"${a}" with "${b}"`).join(", ")}`,
  dedupe: () => `remove repeated rows${step.columns?.length ? ` (same ${step.columns.join(", ")})` : ""}`,
  python: () => `run ${step.function}() from steps.py`,
})[step.op]();

export async function transformPage(app, tab) {
  const names = Object.keys(app.view.tables);
  if (!names.length) return { title: "Transform", subtitle: "Nothing to change yet", body: noData(app) };
  const name = names.includes(app.query.table) ? app.query.table : names[0];
  const info = app.view.tables[name];
  tab ||= "steps";
  const base = {
    title: `Steps for ${name}`,
    subtitle: "Applied in order, before any split. Steps learn nothing from the data, so they cannot leak.",
    actions: names.length > 1 && picker("Table", names, name, (n) => app.go("transform", tab, { table: n })),
    tabs: [["steps", "Steps"], ["preview", "Preview"]],
    tab,
  };
  if (tab === "preview") return { ...base, body: await rowsTab(app, name, info) };
  const result = h("div");
  const saveSteps = async (steps) => {
    const { steps: log } = await app.act("steps", { table: name, steps, revision: app.view.revision });
    const last = log.at(-1);
    toast(last ? `Saved. ${num(last.after)} rows after the last step.` : "Saved. No steps left.");
    app.reload();
  };
  const attempt = (steps) => saveSteps(steps).catch((error) => result.replaceChildren(problem(error)));
  const move = (i, by) => {
    const next = [...info.steps];
    next.splice(i + by, 0, ...next.splice(i, 1));
    attempt(next);
  };
  return {
    ...base,
    body: h("div", { class: "cols" }, h("div", { class: "stack" },
      app.view.split?.table === name && note("", "This table is already split", "Changing steps makes the split out of date. You will need a new split before training again."),
      card("Ordered list", info.steps.length ? table([
        { key: "n", label: "", render: (_, i) => String(i + 1) }, { key: "what", label: "Step", wrap: true, render: (step) => h("span", { class: "mono" }, describeStep(step)) },
        { key: "do", label: "", render: (step, i) => h("div", { class: "row" },
          button("↑", () => move(i, -1), "plain", { disabled: i === 0, "aria-label": `Move step ${i + 1} up` }),
          button("↓", () => move(i, 1), "plain", { disabled: i === info.steps.length - 1, "aria-label": `Move step ${i + 1} down` }),
          button("Remove", () => attempt(info.steps.filter((_, n) => n !== i)), "plain", { "aria-label": `Remove step ${i + 1}` })) },
      ], info.steps) : h("p", { class: "soft" }, "No steps yet. The table is used as it was imported."), result),
      card("How formulas work", h("p", null, "Use column names directly, or in square brackets when they contain spaces: ", h("span", { class: "mono" }, "[Total due] / items"), "."),
        h("pre", null, 'if_else(age < 18, "child", "adult")\nyear(signup) >= 2024 and country == "NO"\nextract(Name, ", ([A-Za-z ]+)[.]")'),
        h("details", null, h("summary", null, "All functions"), h("p", { class: "mono" }, app.info.functions.join(", ")))),
      card("Filling gaps and scaling", h("p", { class: "soft" }, "Missing values, label encoding and scaling are chosen when you train a model. They are learned from the training rows of each fold only."))),
    card("Add a step", stepForm(app, info, (step) => saveSteps([...info.steps, step])))),
  };
}

function stepForm(app, info, add) {
  const columns = [...Object.keys(info.types), ...info.derived];
  const holder = h("div");
  const kinds = {
    derive: () => {
      const name = input("", { required: true }), formula = h("textarea", { rows: 3, required: true, class: "mono" });
      return [() => ({ op: "derive", name: name.value.trim(), formula: formula.value.trim() }), field("New column", name), field("Formula", formula)];
    },
    filter: () => {
      const formula = h("textarea", { rows: 3, required: true, class: "mono" });
      return [() => ({ op: "filter", formula: formula.value.trim() }), field("Keep rows where", formula, "Only removes training data. New rows to score are never dropped.")];
    },
    replace: () => {
      const column = select(columns, columns[0]), pairs = h("textarea", { rows: 4, required: true, class: "mono", placeholder: "N.Y. = New York\nNYC = New York" });
      return [() => ({ op: "replace", column: column.value, values: Object.fromEntries(pairs.value.split("\n").filter((l) => l.includes("=")).map((l) => l.split("=").map((p) => p.trim())).map(([a, ...b]) => [a, b.join("=")])) }), field("Column", column), field("Old = new, one per line", pairs)];
    },
    dedupe: () => {
      const same = checks("Rows are the same when these match", columns, [], "None ticked means all columns.");
      return [() => ({ op: "dedupe", ...(same.chosen.length ? { columns: same.chosen } : {}) }), same];
    },
    ...(app.view.has_code ? { python: () => {
      const name = input("", { required: true });
      return [() => ({ op: "python", function: name.value.trim() }), field("Function in steps.py", name)];
    } } : {}),
  };
  const words = { derive: "Calculate a new column", filter: "Keep some rows", replace: "Replace values", dedupe: "Remove repeated rows", python: "Run my Python function" };
  const show = (kind) => {
    const [read, ...fields] = kinds[kind]();
    holder.replaceChildren(form("Add step", () => add(read()), ...fields));
  };
  show("derive");
  return h("div", { class: "form" }, field("Kind", select(Object.keys(kinds).map((k) => [k, words[k]]), "derive", show)), holder);
}
