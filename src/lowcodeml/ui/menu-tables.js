// The tables in the side menu: which one is open, which are being worked on, what uses each one and what it was made from.
import { beneath, button, h, input, jobs, num, pct, plural } from "./core.js";
import { icon } from "./icons.js";

const short = (n) => (n < 1e5 ? num(n) : n.toLocaleString("en-US", { notation: "compact", maximumFractionDigits: 1 }));
/** The tables that `info` was made from. They may be gone by now. */
const madeFrom = ({ source }) => (source.copied ? [source.copied.table] : Object.keys({ ...source.inputs, ...source.made_from }));
const runsOf = (view) => [...view.runs, ...view.patterns];

// ---- which table is open

const predicted = (view) => Object.keys(view.tables).find((n) => Object.values(view.tables[n].roles).includes("target"));
/** The table that Data and Explore open: the one that was looked at last. */
const explored = ({ id, view, looked }) => (looked?.id === id && view.tables[looked.name] ? looked.name : view.split?.table ?? Object.keys(view.tables)[0]);
/** The table that the page on the screen is about, or null when it is about none or several. */
export function openTable(app) {
  const { page, query, view } = app;
  if (page === "data" && ["sql", "combine", "space", "pipelines"].includes(query.view)) return null;
  if (page === "data" || page === "explore") return view.tables[query.table] ? query.table : view.split?.table ?? Object.keys(view.tables)[0];
  if (page === "model") return view.runs.find((r) => r.id === query.run)?.table ?? view.split?.table ?? predicted(view);
  return null;
}

// ---- which table was made from which

/** Every table below the one it was made from, as [name, whether it is a part of the one above]. */
export function ordered(tables) {
  const above = (n) => ((from) => (from.length === 1 && from[0] !== n && tables[from[0]] ? from[0] : null))(madeFrom(tables[n]));
  const names = Object.keys(tables), lines = [], seen = new Set();
  const add = (n, inside) => {
    if (seen.has(n)) return;
    seen.add(n);
    lines.push([n, inside]);
    names.filter((other) => above(other) === n).forEach((other) => add(other, true));
  };
  names.filter((n) => !above(n)).forEach((n) => add(n, false));
  names.forEach((n) => add(n, false)); // tables that were made from each other in a circle
  return lines;
}
/** Said in words where the place in the list does not show it: a copy of a copy, or several tables together. */
function origin(tables, name) {
  const from = madeFrom(tables[name]), single = from.length === 1 && tables[from[0]];
  return !from.length || (single && !madeFrom(tables[from[0]]).some((n) => tables[n])) ? null : `from ${from.join(", ")}`;
}

// ---- what uses a table

/** [a word for the line, the whole sentence, where it happens] for each use. */
export function uses(app, name) {
  const { view } = app, { split, tables } = view, found = [], runs = runsOf(view).filter((r) => r.table === name);
  if (explored(app) === name) found.push(["Explore", "Explore shows this table", app.address("explore", { table: name })]);
  if (split?.table === name) {
    found.push(["model", `New models learn from it and predict ${split.target}`, app.address("model")]);
    found.push(split.stale ? ["old test rows", "The test rows were set aside before its last change", app.address("model")] : ["test rows", `${plural(split.rows.test, "row")} set aside as test rows`, app.address("model")]);
  } else if (!split && predicted(view) === name) found.push(["model", "New models will learn from it", app.address("model")]);
  const live = view.models.filter((m) => m.versions.some((v) => v.production && runs.some((r) => r.id === v.run)));
  if (live.length) found.push([live.length === 1 ? "live model" : `${live.length} live models`, live.map((m) => `The live model ${m.name} learned from it`), app.address("deploy", { tab: "versions" })]);
  for (const p of view.pipelines.filter((one) => one.tables.includes(name))) found.push([p.trouble && p.table === name ? p.trouble : null, `Kept up to date by the pipeline ${p.name}`, app.address("data", { view: "pipelines", name: p.name })]);
  if (runs.length) found.push([null, `${plural(runs.length, "run")} used it`, app.runAddress(runs.at(-1))]);
  for (const from of madeFrom(tables[name])) found.push([null, tables[from] ? `Made from ${from}` : `Made from ${from}, which is removed`, tables[from] && app.address("data", { table: from })]);
  for (const n of Object.keys(tables)) if (madeFrom(tables[n]).includes(name)) found.push([null, `Used to make ${n}`, app.address("data", { table: n })]);
  return found;
}
/** What stands below the name of a table: "Explore, model, test rows", or null. */
function inShort(app, name) {
  const words = [...uses(app, name).map(([word]) => word), origin(app.view.tables, name)].filter(Boolean).join(", ");
  return words && `${words[0].toUpperCase()}${words.slice(1)}`;
}

// ---- which table is being worked on

const DOING = {
  import: "Importing", import_together: "Importing", refresh: "Updating", copy_table: "Copying", update_copy: "Updating", refresh_pipeline: "Updating", profile: "Measuring", suggest_cleaning: "Checking", preview_step: "Checking", blank_map: "Checking", blank_patterns: "Checking", compare_tables: "Comparing", about: "Measuring", stands_out: "Measuring", suggest_fills: "Checking", fill_effect: "Checking", split: "Splitting", preview_prep: "Preparing", train: "Training",
  score_runs: "Scoring", final_evaluation: "Testing", register: "Registering", export: "Exporting", score: "Predicting", drift: "Comparing", add_outcomes: "Comparing", find_groups: "Grouping", find_unusual: "Searching",
  look_again: "Checking", again: "Updating", save_copy: "Copying", save_file: "Writing", prepared: "Preparing", save_prepared: "Writing", save_result: "Saving", report_from_saved: "Asking", keep_differences: "Saving", make_list: "Writing", read_list: "Reading", combine: "Combining", combine_sample: "Combining", save_combine: "Combining", alone: "Combining", save_alone: "Saving", suggest_names: "Comparing", query: "Querying", save_query: "Querying",
};
const MAKES = ["import", "import_together", "copy_table", "save_copy", "save_result", "keep_differences", "read_list", "save_combine", "save_alone", "save_query"]; // `name` is the table that comes out
const OF_THE_SPLIT = ["train", "preview_prep", "score_runs"];
/** The tables that a job reads or writes, also one that is not there yet. */
export function touched(view, { kind, params = {} }) {
  const { table, source, base, tables = [], links = [], sql, run_id: run, name } = params, quoted = (n) => n.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const known = [table, source, base, ...Object.values(tables), ...links.flatMap((l) => l.tables ?? []), runsOf(view).find((r) => r.id === run)?.table, OF_THE_SPLIT.includes(kind) && view.split?.table,
    ...(sql ? Object.keys(view.tables).filter((n) => new RegExp(`\\b(from|join)\\s+"?${quoted(n)}(?![\\w])`, "i").test(sql)) : [])];
  if (kind === "refresh_pipeline") known.push(...(view.pipelines.find((p) => p.name === name)?.tables ?? []));
  return [...new Set([...known.filter((n) => view.tables[n]), MAKES.includes(kind) && name].filter(Boolean))];
}
/** Each table that is being worked on, with what happens to it. A quick look that the page takes by itself is not told. */
function atWork(app) {
  const found = new Map(), now = Date.now();
  for (const job of jobs.going.values()) {
    if (job.project !== app.id || !job.kind || (job.quiet && now - job.since < 1000)) continue;
    for (const name of touched(app.view, job)) if (!found.has(name) || job.running) found.set(name, { word: job.running ? DOING[job.kind] ?? "Busy" : "Waiting", share: job.share, title: job.title });
  }
  return found;
}
/** Say on each line what happens to its table, without drawing the menu again. */
export function showWork(app) {
  const top = document.getElementById("top"), lists = top.querySelectorAll("[data-tables]");
  if (!lists.length || !app.view) return;
  const busy = atWork(app);
  for (const lines of lists) {
    for (const line of [...lines.children]) {
      const { table, coming } = line.dataset, job = busy.get(table), says = line.querySelector("small");
      if (coming && !job) line.remove();
      if (!says) continue;
      const words = job ? job.word : says.dataset.rows;
      if (says.textContent !== words) says.textContent = words;
      says.title = job ? `${job.title}${job.share == null ? "" : `, ${pct(job.share, 0)}`}` : says.dataset.title;
      line.classList.toggle("busy", Boolean(job));
      const bar = line.querySelector(".done-share");
      if (bar) bar.style.width = job?.share == null ? "0" : pct(job.share, 0);
    }
    for (const [name, job] of busy) {
      if (app.view.tables[name] || [...lines.children].some((l) => l.dataset.table === name)) continue;
      const says = h("small", { "data-rows": "", "data-title": "" }, job.word);
      lines.append(lines.localName === "ul" ? h("li", { class: "busy", "data-table": name, "data-coming": "true" }, h("span", { class: "side" }, icon("table", 16), h("span", { class: "name", title: name }, name), says, h("i", { class: "done-share", "aria-hidden": "true" })))
        : h("p", { "data-table": name, "data-coming": "true" }, name, " ", says));
    }
  }
  const opener = top.querySelector(".rail > button");
  if (opener) {
    opener.classList.toggle("busy", busy.size > 0);
    opener.setAttribute("aria-label", busy.size ? `Tables, working on ${[...busy.keys()].join(", ")}` : "Tables");
  }
}

// ---- drawing

const MANY = 15; // from here on the list has a search field
let sought = { id: null, text: "" }; // it stays while the menu is drawn again
/** `list`, with a field above it that leaves only the tables whose name has the text. */
function searched(app, list) {
  const lines = [...list.children];
  if (lines.length < MANY) return [list];
  if (sought.id !== app.id) sought = { id: app.id, text: "" };
  const said = h("small", { role: "status" }), look = () => {
    const text = sought.text.trim().toLowerCase();
    for (const line of lines) line.hidden = !line.dataset.table.toLowerCase().includes(text);
    said.textContent = text ? `${num(lines.filter((l) => !l.hidden).length)} of ${plural(lines.length, "table")}` : "";
  };
  const field = input(sought.text, { type: "search", "aria-label": "Search tables", placeholder: "Search tables", autocomplete: "off", oninput: (e) => {
    sought.text = e.target.value;
    look();
  } });
  look();
  return [h("div", { class: "table-search" }, field, said), list];
}

/** The lines of the list. `remove` asks whether a table may go. */
export function tableList(app, remove) {
  const { tables } = app.view, open = openTable(app), here = app.page === "data" ? "page" : "true";
  const about = h("div", { id: "uses", popover: "auto", class: "menu", role: "group" });
  let shown = null;
  about.addEventListener("toggle", (e) => {
    shown?.setAttribute("aria-expanded", String(e.newState === "open"));
    if (e.newState === "open") beneath(about, shown);
  });
  // One menu for all lines, filled when it is asked for.
  const tellUses = (name) => (e) => {
    const was = shown === e.currentTarget && about.matches(":popover-open");
    if (about.matches(":popover-open")) about.hidePopover();
    if (was) return;
    shown?.setAttribute("aria-expanded", "false");
    shown = e.currentTarget;
    about.setAttribute("aria-label", `What uses ${name}`);
    about.replaceChildren(h("b", null, name), ...uses(app, name).map(([, words, to]) => (to ? h("a", { href: to }, Array.isArray(words) ? words.map((w) => h("div", null, w)) : words) : h("p", null, words))));
    about.showPopover({ source: shown });
  };
  const line = ([name, inside]) => {
    const { rows } = tables[name], count = plural(rows, "row"), words = inShort(app, name), from = madeFrom(tables[name]);
    return h("li", { "data-table": name, class: inside ? "inside" : null },
      h("a", { href: app.address("data", { table: name }), class: "side", "aria-current": name === open ? here : null, title: [name, from.length && `made from ${from.join(", ")}`].filter(Boolean).join(", ") },
        icon("table", 16), h("span", { class: "name" }, name), h("small", { title: count, "data-rows": short(rows), "data-title": count }, short(rows)), h("i", { class: "done-share", "aria-hidden": "true" })),
      button(icon("bin", 16), () => remove(name), "bin", { "aria-label": `Remove the table ${name}`, title: "Remove…" }),
      words && h("button", { type: "button", class: "uses", "aria-label": `${words}. What uses ${name}`, "aria-expanded": "false", onclick: tellUses(name) }, words));
  };
  return [...searched(app, h("ul", { "data-tables": "true" }, ordered(tables).map(line))), about];
}
/** The same tables for the folded menu, whose links stand in a menu of their own. */
export function tableLinks(app) {
  const { tables } = app.view, open = openTable(app);
  return searched(app, h("div", { "data-tables": "true" }, ordered(tables).map(([name, inside]) => {
    const count = plural(tables[name].rows, "row"), words = inShort(app, name);
    return h("a", { href: app.address("data", { table: name }), "data-table": name, class: inside ? "inside" : null, "aria-current": name === open ? (app.page === "data" ? "page" : "true") : null },
      name, " ", h("small", { "data-rows": count, "data-title": "" }, count), words && h("span", { class: "of-use" }, words));
  })));
}
