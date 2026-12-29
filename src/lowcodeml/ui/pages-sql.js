// "Query with SQL": choices on the left write the query, the pad on the right shows it and can be typed in. Both
// always say the same, or the page says why not. The rows below follow while somebody chooses.
import { ApiError, button, checkbox, closer, copyTable, copyText, dialog, empty, field, form, h, input, kept, namesRows, notice, num, plural, post, problem, progress, section, select, split, table, tell, tick, toast, url, when, isType, byProject } from "./core.js";
import { chart } from "./charts.js";
import { builder, fresh } from "./builder.js";
import { queryChart } from "./drawings.js";
import { diagram } from "./diagram.js";
import { pad } from "./pad.js";
import { answerTo, askingFor } from "./pages-connect.js";
import { sentBy } from "./sources.js";
import { columnsOf, placeColumn, placeTable, quoted, tablesIn, tidy } from "./sql-text.js";

const SHOWN = 200, KEPT = 50, CHARTED = 60, HITS = 60;
const WIDE = 40; // columns drawn at first: hundreds would hold up every click and key
// What was typed stays while the app is open, also when the page is drawn anew.
const drafts = byProject(new Map());
let opened = 0; // queries that came from another page
let known = null; // reserved words, functions and which summary fits what: the same for every project

/** Queries that are also somewhere else: the one a page starts with, and those that were run or saved. */
const safe = byProject(new Set()), nameOf = (id, sql) => JSON.stringify([id, sql.trim()]);
const isSafe = (id, sql) => !sql.trim() || safe.has(nameOf(id, sql)), makeSafe = (id, sql) => safe.add(nameOf(id, sql));
const remember = (id, sql) => post(`projects/${url(id)}/actions/remember_query`, { text: sql }).then(() => makeSafe(id, sql)).catch(() => {});
/** Whether closing the tab would lose a query. */
export const unsavedQuery = () => [...drafts].some(([key, sql]) => !isSafe(JSON.parse(key)[0], sql));

/** Open a query that another page wrote. One that was written here and never run goes to the recent ones. */
export function sqlFrom(app, sql, id = app.id) {
  const key = JSON.stringify([id, null]), old = drafts.get(key);
  if (old && old.trim() !== sql.trim() && !isSafe(id, old)) remember(id, old);
  drafts.set(key, sql);
  makeSafe(id, sql);
  opened += 1;
  const next = app.address("data", { view: "sql" }, id);
  location.hash === next ? app.reload() : (location.hash = next);
}
/** Results of queries that took long, for as long as the project stays the same. */
const finished = byProject(new Map()), resultOf = (id, revision, sql) => JSON.stringify([id, revision, sql.trim()]);
/** A query that went on while the page was loaded again is ready. */
export function queryDone(app, id, sql, result, revision) {
  finished.set(resultOf(id, revision, sql), result);
  sqlFrom(app, sql, id);
}

export const sqlPage = (app) => (Object.keys(app.view.tables).length || app.view.connections?.length ? kept(["sql", app.id, app.query.from, app.view.tables, app.view.split?.id, opened], () => draw(app))
  : empty("No table to ask yet", h("p", null, "Press “Add data…” in the menu first.")));

function draw(app) {
  const { tables } = app.view, names = Object.keys(tables);
  const from = tables[app.query.from]?.source.inputs ? app.query.from : null, key = JSON.stringify([app.id, from]);
  const start = names.includes(app.query.table) ? app.query.table : names[0];
  let turn = 0, timer = null, reserved = new Set(), functions = {}, saved = {}, answered = "";

  // ---- what the server knows, asked once

  const cache = new Map(), once = (name, params) => {
    const k = JSON.stringify([name, params]);
    if (!cache.has(k)) cache.set(k, app.act(name, params).catch((error) => {
      cache.delete(k);
      throw error;
    }));
    return cache.get(k);
  };
  const values = (t, column) => once("column_values", { table: t, column });
  const link = (t, to) => once("suggest_link", { table: t, to });

  // ---- the pad

  const answer = h("div", { class: "query-answer" }), missing = h("small", { role: "status", class: "warn" }), { node: stage, say } = progress();
  const elsewhere = new Map(); // tables of databases whose columns were opened on the left
  const paper = pad({
    change(text) {
      drafts.set(key, text);
      stale();
      byHand();
    },
    run: () => go.click(),
    suggest: () => ({ tables: { ...tables, ...Object.fromEntries(elsewhere) }, reserved, functions }),
    values,
  }, { label: "Query", describedby: "query-help" });
  const go = button("Run", () => void run(true).catch((error) => toast(error.message, true)), "main"); // a new query may follow while the last one still runs
  const write = (text) => {
    paper.set(text);
    drafts.set(key, text);
  };
  const stale = () => answer.classList.toggle("stale", paper.text.trim() !== answered);

  // ---- the choices, in step with the pad

  const choices = builder(app, {
    change: byChoice, values, link,
    restart() {
      if (paper.text.trim()) remember(app.id, paper.text);
      toast("The query you had is under “Saved and recent”.");
      use(fresh(tablesIn(paper.text, names)[0]?.table ?? start));
    },
  });
  /** Something was chosen: write the query again and show its rows. */
  async function byChoice() {
    if (unread) return; // a link that was suggested late, while somebody types already
    const mine = ++turn, recipe = choices.recipe();
    clearTimeout(timer);
    drawLinks();
    const found = await app.act("write_query", { recipe });
    if (mine !== turn) return;
    choices.learn(found.kinds);
    missing.textContent = found.problem ?? "";
    drawLinks();
    if (found.problem) return;
    write(found.sql);
    stale();
    timer = setTimeout(() => mine === turn && run(false, recipe), 200);
  }
  let unread = false; // the text was changed by hand, and the choices do not know yet
  const locked = (on) => { for (const part of [...choices.parts, lines]) part.inert = on; };
  /** Something was typed: see whether the choices can show it too. Until then a click there would undo the typing. */
  function byHand(wait = 450, quiet = false) {
    const mine = ++turn;
    clearTimeout(timer);
    missing.textContent = "";
    unread = true;
    locked(true);
    timer = setTimeout(async () => {
      const found = await readBack(mine);
      if (mine === turn && found && (found.recipe || quiet)) run(false, found.recipe);
    }, wait);
  }
  async function readBack(mine) {
    let found;
    try {
      found = await app.act("read_query", { text: paper.text });
    } catch (error) {
      if (mine === turn) choices.rest(paper.text.trim() ? "The query on the right cannot be read yet. The choices come back when it is complete." : "The query is empty.");
      if (error.code === "offline") throw error;
    }
    if (mine !== turn) return null;
    unread = false;
    locked(false);
    if (found?.recipe) choices.show(found.recipe, found.kinds);
    else if (found) choices.rest(`${found.beyond}, which the choices cannot show. It works as it is: change it on the right.`);
    drawLinks();
    return found;
  }
  /** Start from a recipe, such as an example. */
  function use(recipe) {
    unread = false;
    locked(false);
    choices.show(recipe, {});
    side("choices");
    return byChoice();
  }
  function open(text) {
    write(text);
    byHand(0, true);
  }

  // ---- asking for the rows

  /** `asked`: somebody pressed Run. Then a slow query goes on as a job, and the query is remembered. */
  async function run(asked, recipe, anew = false) {
    const mine = asked ? ++turn : turn, sql = paper.text;
    if (asked) {
      clearTimeout(timer);
      if (!sql.trim()) return paper.field.focus();
      if (unread) await readBack(mine);
      if (mine !== turn) return;
      remember(app.id, sql); // now, not with the result: that can take minutes, and the page can be closed
    }
    recipe ??= choices.resting ? null : choices.recipe();
    answer.classList.add("waits");
    const wait = setTimeout(() => mine === turn && say("Working out the result"), 400);
    try {
      let result;
      try {
        if (anew) throw Object.assign(new Error(""), { code: "live" });
        result = (!asked && finished.get(resultOf(app.id, app.view.revision, sql))) || await app.act("try_query", { text: sql, recipe, limit: SHOWN });
      } catch (error) {
        if (mine !== turn || !["slow", "memory", "live"].includes(error.code)) throw error;
        if (!asked) {
          answered = sql.trim();
          if (error.code === "live") return void answer.replaceChildren(notice("", error.message));
          return void answer.replaceChildren(notice("", "This takes more than a few seconds, so it does not run while you choose. Press Run when the query is ready."));
        }
        clearTimeout(wait);
        const { id, view: { revision } } = app;
        result = await askingFor(app, "query", { sql, limit: SHOWN, ...(anew && { fresh: true }) }, "SQL query", { say, stays: true, many: "Read all the same" });
        if (!result) {
          if (mine !== turn) return;
          answer.replaceChildren(h("p", null, "Cancelled. Press Run to ask again."));
          return void tell("The query is cancelled.");
        }
        finished.set(resultOf(id, revision, sql), result);
      }
      if (mine !== turn) return;
      paper.mark(null);
      choices.fits(result.links ?? []);
      result = { ...result, notes: [...choices.twice(), ...result.notes] };
      drawLinks(result.links);
      answer.replaceChildren(...[shown(app, sql, result, () => run(true, null, true).catch((error) => toast(error.message, true))), result.rows.length > 0 && keep(app, sql, from)].filter(Boolean));
      answered = sql.trim();
      if (asked) tell(`The query is done. ${answer.querySelector("h2").textContent}.`); // not while somebody chooses or types
    } catch (error) {
      if (mine !== turn) return;
      answered = sql.trim();
      answer.replaceChildren(mistake(error));
      if (asked) tell(`The query did not work. ${error.message}`);
    } finally {
      clearTimeout(wait);
      if (mine === turn) {
        answer.classList.remove("waits");
        say("");
        stale();
      }
    }
  }
  /** What is wrong, with the place marked in the query and a button that puts it right. */
  function mistake(error) {
    const [where] = error.details ?? [], place = where?.near && paper.mark(where);
    const node = problem(error instanceof ApiError ? Object.assign(new ApiError({ title: error.message }), { code: error.code }) : error);
    if (place && where.instead) node.append(h("div", null, button(`Write ${where.instead}`, () => {
      const at = paper.mark(where);
      if (!at) return;
      paper.write(paper.text.slice(0, at[0]) + where.instead + paper.text.slice(at[1]), at[0] + where.instead.length);
      return run(true);
    })));
    else if (place) node.append(h("div", null, button("Show the place", () => {
      paper.field.focus();
      paper.field.setSelectionRange(...place);
    }, "text")));
    return node;
  }

  // ---- how the tables belong together

  const lines = h("div");
  let fitted = [];
  const board = diagram({
    pick: () => {},
    link(a, columnA, b, columnB) {
      // The table that was added later gets its rows from the earlier one.
      const order = choices.used, [near, far, pair] = order.indexOf(a) < order.indexOf(b) ? [a, b, [columnA, columnB]] : [b, a, [columnB, columnA]];
      const old = choices.joins.find((j) => j.table === far), more = old.to === near && !old.on.some(([x, y]) => x === pair[0] || y === pair[1]);
      choices.relink(far, near, more ? [...old.on, pair] : [pair]);
    },
    unlink: (name, at) => choices.relink(name, choices.joins.find((j) => j.table === name).to, choices.joins.find((j) => j.table === name).on.toSpliced(at, 1)),
  });
  function drawLinks(found = fitted) {
    fitted = found;
    const on = !choices.resting && choices.joins.length > 0;
    if (!on) return lines.replaceChildren();
    if (!lines.children.length) lines.append(section("How the tables belong together", null, board.node));
    const words = (fit) => (!fit ? "…" : !fit.matched ? "none match" : fit.matched === fit.rows ? "all match" : `${fit.matched < 0.01 * fit.rows ? "under 1" : Math.floor((100 * fit.matched) / fit.rows)}% match`);
    board.draw({
      boxes: choices.used.map((t) => ({ key: t, title: t, rows: tables[t].rows, columns: choices.columns(t) })),
      links: choices.joins.map((j) => {
        const fit = fitted.find((f) => f.table === j.table && f.to === j.to);
        return { key: j.table, to: j.to, pairs: j.on, words: words(fit), more: fit && `${num(fit.matched)} of ${plural(fit.rows, "row")} of ${j.to} find a match`, bad: fit?.matched === 0 };
      }),
      picked: null,
    });
  }

  // ---- left: the choices, or all names to click

  async function insert(t, column) {
    const used = tablesIn(paper.text, names).map((u) => u.table), place = [paper.field.selectionStart, paper.field.selectionEnd];
    const to = used.length && !used.includes(t) ? await link(t, used) : null, more = { tables, reserved, link: to };
    const next = column === undefined ? placeTable(paper.text, place, t, more) : placeColumn(paper.text, place, t, column, more);
    paper.write(next.sql, next.caret);
    if (next.note) toast(next.note);
  }
  const listed = names.map((name) => [name, columnsOf(tables, name)]), lists = h("div", { class: "form" });
  const entry = (name, [column, type], beside) => h("li", null, button([column, h("small", null, ` ${beside ? `${type}, ${name}` : type}`)], () => insert(name, column)));
  const search = input("", { type: "search", placeholder: "Search tables and columns", "aria-label": "Search tables and columns", oninput: () => list() });
  function list() {
    const wanted = search.value.trim().toLowerCase();
    if (wanted) {
      const hits = listed.flatMap(([name, columns]) => columns.filter(([c]) => c.toLowerCase().includes(wanted)).map((c) => [name, c]));
      const found = names.filter((n) => n.toLowerCase().includes(wanted));
      return lists.replaceChildren(h("ul", { class: "files names" }, found.map((n) => h("li", null, button([n, h("small", null, " table")], () => insert(n)))), hits.slice(0, HITS).map(([name, c]) => entry(name, c, true)),
        !hits.length && !found.length && h("li", null, "Nothing matches."), hits.length > HITS && h("li", null, h("small", null, `and ${num(hits.length - HITS)} more`))));
    }
    lists.replaceChildren(...listed.map(([name, columns]) => {
      const inside = h("ul", { class: "files names" }), details = h("details", { ontoggle: () => details.open && !inside.children.length && inside.append(...columns.map((c) => entry(name, c))) }, h("summary", null, plural(columns.length, "column")), inside);
      return h("div", null, button(name, () => insert(name), "text", { title: "Put this table in the query" }), details);
    }));
  }
  list();
  // Tables of databases, asked for when somebody opens a connection or a table.
  const inSql = (connection, t, column) => [connection, t.schema, t.name, column].filter((x) => x !== undefined).map((x) => quoted(x, reserved)).join(".");
  function type(words) {
    if (!paper.text.trim()) return paper.write(words.includes(".") ? `SELECT *\nFROM ${words}` : words, words.length + 14);
    const { selectionStart: at, selectionEnd: to } = paper.field, before = paper.text.slice(0, at), gap = before && !/[\s(.]$/.test(before) ? " " : "";
    return paper.write(before + gap + words + paper.text.slice(to), at + gap.length + words.length);
  }
  const later = (words, load) => {
    const inside = h("div"), details = h("details", { ontoggle: async () => {
      if (!details.open || inside.childElementCount) return;
      for (;;) {
        inside.replaceChildren(h("small", { role: "status" }, "Asking the database…"));
        try {
          return void inside.replaceChildren(...[await load()].flat());
        } catch (error) {
          const more = await answerTo(app, error);
          if (more === undefined) return void inside.replaceChildren(problem(error));
          if (!more) {
            inside.replaceChildren();
            details.open = false;
            return;
          }
        }
      }
    } }, h("summary", null, words), inside);
    return details;
  };
  const ofTable = (c, t) => h("li", null, button([t.schema === "public" || t.schema === c.database ? t.name : `${t.schema}.${t.name}`, t.rows != null && h("small", null, ` ${plural(t.rows, "row")}`)], () => type(inSql(c.name, t))), later("Columns", async () => {
    const { columns } = await once("remote_columns", { connection: c.name, table: { schema: t.schema, name: t.name } });
    const known = { types: Object.fromEntries(columns.filter((k) => k.usable).map((k) => [k.name, k.type])), derived: [], written: inSql(c.name, t) };
    elsewhere.set([c.name, t.schema, t.name].join("."), known);
    return h("ul", { class: "files names" }, columns.map((k) => h("li", null, k.usable ? button([k.name, h("small", null, ` ${k.type}`)], () => type(quoted(k.name, reserved))) : h("small", null, `${k.name}: ${k.note || k.type}`))));
  }));
  const ofConnection = (c) => later(`${c.name} (${c.label})`, async () => {
    const { tables: found } = await once("remote_tables", { connection: c.name }), box = h("ul", { class: "files names" });
    const draw = (wanted = "") => {
      const hits = found.filter((t) => `${t.schema}.${t.name}`.toLowerCase().includes(wanted));
      box.replaceChildren(...hits.slice(0, HITS).map((t) => ofTable(c, t)), ...(hits.length > HITS ? [h("li", null, h("small", null, `and ${num(hits.length - HITS)} more`))] : hits.length ? [] : [h("li", null, "Nothing matches.")]));
    };
    draw();
    return [found.length > 12 && input("", { type: "search", placeholder: "Search tables", "aria-label": `Search tables of ${c.name}`, oninput: (e) => draw(e.target.value.trim().toLowerCase()) }), box].filter(Boolean);
  });
  const outside = h("div", { class: "form" });
  if (app.view.connections?.length) outside.append(h("h3", null, "Databases"), h("small", null, "They can stand beside your own tables in one query. Only the rows and columns that it needs are read, when you press Run."), ...app.view.connections.map(ofConnection));
  const all = h("div", { class: "part", hidden: true }, h("small", null, "Click a name, and it lands where it belongs in the query. While you type, the pad suggests names too."), names.length > 0 && search, lists, outside,
    h("small", null, "The SQL is DuckDB's. Tables show their steps already applied. Once test rows are set aside, they are left out here too."));
  const tabs = [["choices", "Choose"], ["names", "Tables and columns"]].map(([k, label]) => h("button", { type: "button", "aria-pressed": "false", onclick: () => side(k) }, label));
  const chosen = h("div", { class: "query-choices" }, choices.parts);
  function side(which) {
    tabs.forEach((b, i) => b.setAttribute("aria-pressed", String((i === 0) === (which === "choices"))));
    chosen.hidden = which !== "choices";
    all.hidden = which === "choices";
  }

  // ---- right: the tools of the pad

  const tools = [
    names.length > 0 && button("Examples…", () => examples(app, start, use), "text"),
    button("Saved and recent…", () => library(app, (sql) => {
      makeSafe(app.id, sql);
      open(sql);
    }), "text"),
    button("Save query…", () => nameIt(app, paper.text), "text"),
    button("Tidy up", () => {
      const next = tidy(paper.text);
      if (next === paper.text.trim()) return toast("It is tidy already.");
      if (isSafe(app.id, paper.text)) makeSafe(app.id, next);
      paper.write(next, next.length);
    }, "text", { title: "One part per line, keywords in capitals. The query stays the same." }),
    button("Copy", () => copyText(paper.text), "text"),
  ];
  const help = h("small", { id: "query-help" }, names.length ? "Type here or choose on the left. " : "Type here or click a table on the left. ", "Ctrl+Enter runs it, Ctrl+Space suggests. A query only reads: your tables cannot be changed from here.");

  side(names.length ? "choices" : "names"); // the choices are for tables of the project
  // The first text stands there at once, so that nothing typed in the first moment gets lost or lands behind it.
  const text = drafts.get(key) ?? (from ? tables[from].options.sql : null), first = () => (names.length ? `SELECT *\nFROM ${quoted(start, reserved)}` : ""), begun = text ?? first();
  paper.set(begun);
  (known ? Promise.resolve(known) : app.act("query_words").then((w) => (known = w))).then((w) => {
    reserved = new Set(w.reserved);
    functions = w.functions;
    choices.allow(w.fits);
    if (!text || from) makeSafe(app.id, from ? tables[from].options.sql : first());
    const now = paper.text === begun ? text ?? first() : paper.text;
    if (now) open(now);
  }).catch((error) => answer.replaceChildren(problem(error)));
  return split([h("div", { class: "part" }, names.length > 0 && h("div", { class: "switch", role: "group", "aria-label": "Left side" }, tabs)), chosen, all], [
    section("Query", tools, paper.node, help, h("div", { class: "row go" }, go, missing, stage)), lines, answer,
  ]);
}

// ---- the answer

function shown(app, sql, result, again) {
  const columns = result.columns.map((key) => ({ key, num: result.rows.some((r) => typeof r[key] === "number") })), { rows, total } = result;
  const title = !result.more ? plural(rows.length, "row") : total ? `${plural(total, "row")}, the first ${num(rows.length)} shown` : `The first ${num(rows.length)} rows`;
  const keepIt = () => app.keep({ title: "SQL query", text: rows.length > KEPT || result.more ? `The first ${Math.min(KEPT, rows.length)} rows of the result.` : "", scope: result.note, notes: result.notes, code: sql, query: true, columns, rows: rows.slice(0, KEPT), rows_total: total ?? (result.more ? null : rows.length) });
  return section(title, rows.length > 0 && [button("Copy", () => copyTable(columns, rows), "text"), button("Add to report", keepIt, "text")],
    result.apart && h("p", null, result.apart), result.notes.map((n) => notice("warn", n)), picture(app, sql, result, columns),
    rows.length ? grid(columns, rows) : h("p", null, "The query works, but no rows match."),
    result.sources ? sentBy(result.sources, again) : null,
    result.note && h("p", null, h("small", null, `Read from ${result.note}.`)));
}

function grid(columns, rows) {
  const draw = (some) => table(some, rows, { label: "Result of the query" });
  if (columns.length <= WIDE) return draw(columns);
  const place = h("div", { class: "form" }, h("p", null, h("small", null, `The first ${WIDE} of ${plural(columns.length, "column")}. `), button("Show all", () => place.replaceWith(draw(columns)), "text")), draw(columns.slice(0, WIDE)));
  return place;
}

/** A short result with a name and a number per line, such as an average per city, is easier to read as a chart. */
function picture(app, sql, { rows, more, notes, note }, columns) {
  const numbers = columns.filter((c) => c.num && !namesRows(c.key)), label = columns.find((c) => !c.num);
  if (more || rows.length < 2 || rows.length > CHARTED || !numbers.length || !label || columns.length > 8 || new Set(rows.map((r) => r[label.key])).size < rows.length) return null;
  const place = h("div"), make = (name) => {
    const drawn = queryChart(rows, label.key, name), { title } = drawn;
    place.replaceChildren(chart({ ...drawn, keep: (extra) => app.keep({ title, scope: note, notes, code: sql, query: true, ...extra }) }));
  };
  make(numbers.at(-1).key);
  return h("div", { class: "form" }, numbers.length > 1 && h("div", { class: "query-chart" }, field("Chart of", select(numbers.map((c) => c.key), numbers.at(-1).key, make))), place);
}

function keep(app, sql, from) {
  const name = input(from ?? "", { maxlength: 64, required: true });
  return section("Keep all rows as a table", null, h("div", { style: { "max-width": "420px" } }, form("Save as table", async (say) => {
    const result = await askingFor(app, "save_query", { sql, name: name.value }, `Save ${name.value}`, { say, at: app.address("data", { table: name.value }), many: "Read all the same" });
    if (!result) return;
    makeSafe(app.id, sql);
    app.go("data", { table: result.table });
  }, field("Table name", name, from ? `Keep the name to replace "${from}". Its types, uses and steps stay.` : "Then you can chart it, test it and train on it like any other table."))));
}

// ---- queries to start from

/** Questions about the person's own table, so that the first click already gives a real answer. */
function examples(app, start, use) {
  const about = Object.keys(app.view.tables).find((t) => t === start) ?? start, box = h("div", { class: "form" });
  const { close } = dialog("Examples", [h("p", null, "Each one is a real question about your table. Choose the closest and change it."), h("label", { class: "field" }, h("span", null, "Table"), select(Object.keys(app.view.tables), about, list)), box], [closer("Cancel")]);
  function list(name) {
    const { types } = app.view.tables[name], of = (...wanted) => wanted.flatMap((family) => Object.keys(types).filter((c) => isType(types[c], family) && !namesRows(c)));
    const [label] = of("label", "yes or no"), [amount, second] = of("decimal", "whole"), [day] = of("date", "moment"), [any] = [amount, label, day].filter(Boolean);
    const at = (c) => [name, c], count = { how: "rows", column: null }, average = amount && { how: "average", column: at(amount) };
    const found = [
      label && [`How many rows per ${label}?`, { show: "groups", groups: [{ column: at(label), per: null }], measures: [count], sort: [{ result: 1, down: true }] }],
      label && amount && [`What is the average ${amount} per ${label}?`, { show: "groups", groups: [{ column: at(label), per: null }], measures: [count, average], sort: [{ result: 2, down: true }] }],
      day && [`How many rows per month of ${day}?`, { show: "groups", groups: [{ column: at(day), per: "month" }], measures: [count], sort: [{ result: 0, down: false }] }],
      day && amount && [`How does the average ${amount} change per month?`, { show: "groups", groups: [{ column: at(day), per: "month" }], measures: [average], sort: [{ result: 0, down: false }] }],
      amount && [`Which 10 rows have the highest ${amount}?`, { filters: [{ column: at(amount), is: "filled", values: [] }], sort: [{ column: at(amount), down: true }], limit: 10 }],
      any && [`Which rows have no ${any}?`, { filters: [{ column: at(any), is: "blank", values: [] }] }],
      amount && [`Lowest, average and highest ${second ?? amount} of all rows`, { show: "groups", measures: ["lowest", "average", "highest"].map((how) => ({ how, column: at(second ?? amount) })) }],
      ["All rows and columns", {}],
    ].filter(Boolean);
    box.replaceChildren(h("ul", { class: "files" }, found.map(([words, recipe]) => h("li", null, button(words, () => {
      close();
      return use(fresh(name, recipe));
    })))));
  }
  list(about);
}

async function library(app, open) {
  const box = h("div", { class: "form" }), { close } = dialog("Saved and recent queries", [box], [closer()]);
  const brief = (sql) => sql.replace(/\s+/g, " ").slice(0, 110), pick = (sql, ...words) => button(words, () => {
    close();
    open(sql);
  });
  function list({ saved, recent }) {
    const names = Object.keys(saved).sort((a, b) => a.localeCompare(b));
    box.replaceChildren(h("h3", null, "Saved"), names.length ? h("ul", { class: "files query-saved" }, names.map((name) => h("li", null, pick(saved[name].sql, h("span", null, name, h("br"), h("small", null, brief(saved[name].sql)))),
      button("Remove", async () => {
        list(await app.act("drop_query", { name }));
        toast(`Removed ${name}. Its text is under “Recent”.`);
      }, "text", { "aria-label": `Remove the query ${name}` })))) : h("p", null, "Nothing yet. “Save query…” keeps the text of a query under a name."),
    h("h3", null, "Recent"), recent.length ? h("ul", { class: "files" }, recent.map((r) => h("li", null, pick(r.sql, h("span", null, brief(r.sql), h("br"), h("small", null, when(r.at))))))) : h("p", null, "Queries that you ran with the Run button appear here."));
  }
  list(await app.act("queries"));
}

function nameIt(app, text) {
  const name = input("", { required: true, maxlength: 80 }), replace = checkbox(false), again = tick("Replace the query that has this name", replace);
  again.hidden = true;
  const { close } = dialog("Save this query", form("Save", async () => {
    try {
      await app.act("keep_query", { text, name: name.value, replace: replace.checked });
    } catch (error) {
      again.hidden = error.code !== "exists";
      throw error;
    }
    makeSafe(app.id, text);
    close();
    toast(`Saved ${name.value}. Find it under “Saved and recent”.`);
  }, field("Name", name, "This keeps the question, not the rows. Run again, it answers from the tables as they are then."), again), [closer("Cancel")]);
}
