// Data: how a table is made (file, steps, test rows) in one slim row, its columns or rows below.
import { asStored, button, checkbox, closer, dialog, empty, facts, field, fold, form, fullScreen, get, h, input, inWords, list, madeBlank, namesRows, notice, num, pct, plural, problem, progress, section, select, size, steady, table, tell, tick, toast, typeGroups, inList, inZone, zoneGroups, zoneOf, withPlaces, kindOfType, writtenAs, url, when, isType, byProject, onePeriod, realTime } from "./core.js";
import { eventWords } from "./pages-survival.js";
import { bars, binEnds, chart, histogram } from "./charts.js";
import { icon } from "./icons.js";
import { thenNext } from "./keys.js";
import { addData } from "./pages-add.js";
import { againDialog } from "./pages-again.js";
import { updateCopy } from "./pages-connect.js";
import { cleanFirst, CARD_WORDS, foundIn, foundParts, foundWords, lookThrough, percents, prepDialog, prepWords } from "./pages-clean.js";
import { mayName, meaningOf, namesOf, openNames, openNamesFile, reasonsOf, saidOf, titleOf } from "./pages-codes.js";
import { combinePage } from "./pages-combine.js";
import { nearPage } from "./pages-near.js";
import { groupsPage } from "./pages-groups.js";
import { earlierPage, fromEarlier } from "./pages-earlier.js";
import { address as pipelineAt, ago, keepUpdated, pipelinesPage } from "./pages-pipelines.js";
import { reshapePage } from "./pages-reshape.js";
import { cleanPage, openClean } from "./pages-quality.js";
import { beforeAfter, changesList, changesOf, saveAsDialog, sinceImport, whereDialog } from "./pages-saved.js";
import { spacePage } from "./pages-space.js";
import { fromWhere } from "./pages-refresh.js";
import { sqlPage } from "./pages-sql.js";
import { inputsOf, targetDialog, targetOf } from "./pages-target.js";
import { testRowsQuestion } from "./test-rows.js";

export async function dataPage(app) {
  const names = Object.keys(app.view.tables), add = (kind) => button([icon("plus"), "Add data…"], () => addData(app), kind);
  if (app.query.view === "space") return { title: "Disk space", about: "Files that no table uses any more, and what would be lost without them.", actions: h("a", { href: app.address("data") }, "Back to the tables"), body: await spacePage(app) };
  if (app.query.view === "pipelines") return pipelinesPage(app);
  const databases = app.view.connections?.length > 0;
  if (!names.length && databases && app.query.view === "sql") return { title: "Query with SQL", about: "Ask your databases anything. A query only reads, so it cannot change them.", body: sqlPage(app) };
  if (!names.length) return { title: "Data", actions: databases && h("a", { href: app.address("data", { view: "sql" }) }, [icon("sql"), "Query with SQL"]), body: empty("Add your first table", h("p", null, "CSV, Excel, JSON, Parquet, SQLite or DuckDB files, one or several at once, or a table of a database. They are copied into the project, so the originals are never changed."), add("main")) };
  const name = names.includes(app.query.table) ? app.query.table : app.view.split?.table ?? names[0];
  const info = app.view.tables[name], view = app.query.view === "rows" ? "rows" : "columns";
  const to = (query, text, on) => h("a", { href: app.address("data", query), "aria-current": on ? "true" : null }, text);
  const combine = to({ view: "combine", table: ["sql", "combine"].includes(app.query.view) ? null : name }, [icon("join"), "Combine tables"]), sql = to({ view: "sql", table: ["sql", "combine"].includes(app.query.view) ? null : name }, [icon("sql"), "Query with SQL"]);
  if (app.query.view === "combine" && (app.query.how === "reshape" || app.view.tables[app.query.from]?.options.reshape)) return { title: "Combine tables", about: "Turn numbered columns into rows, or rows into columns. Nothing is saved until you say so.", actions: sql, body: reshapePage(app) };
  if (app.query.view === "combine" && (app.query.how === "earlier" || fromEarlier(app.view.tables[app.query.from]))) return { title: "Combine tables", about: "Give each row what was known from the rows before it. Nothing is saved until you say so.", actions: sql, body: earlierPage(app) };
  if (app.query.view === "combine" && (app.query.how === "groups" || app.view.tables[app.query.from]?.options.combine?.how === "groups")) return { title: "Combine tables", about: "Summarize one table: one row for each group of its rows. Nothing is saved until you say so.", actions: sql, body: groupsPage(app) };
  if (app.query.view === "combine") return { title: "Combine tables", about: "Put columns or rows of several tables together. Nothing is saved until you say so.", actions: sql, body: combinePage(app) };
  if (app.query.view === "sql") return { title: "Query with SQL", about: "Ask your tables anything. A query only reads, so it cannot change them.", actions: combine, body: sqlPage(app) };
  if (app.query.view === "clean") return cleanPage(app, name);
  if (app.query.view === "near") return { title: `Nearly the same records in ${name}`, about: "Say which rows are the same person or thing. Nothing is merged until you say so.", actions: h("a", { href: app.address("data", { table: name, view: "clean" }) }, "Back to cleaning"), body: nearPage(app, name) };
  const count = plural(Object.keys(info.types).length + info.derived.length, "column"), things = h("div", { class: "found-line" }), inShort = h("span");
  const tabs = h("nav", { class: "tabs", "aria-label": "Show" }, to({ table: name }, count, view === "columns"), to({ table: name, view: "rows" }, "Rows", view === "rows"));
  const known = profiles.get(stateOf(app, name)), steps = made(app, name, info, things, inShort);
  if (app.query.choose) { // a link that opens the dialog. The address forgets it, so the same link works twice.
    const at = app.query.choose;
    delete app.query.choose;
    history.replaceState(null, "", app.address("data", app.query));
    if (app.view.task !== "analysis") setTimeout(() => document.querySelector("dialog") || targetDialog(app, name, at));
  }
  /** Say on the Clean card what else was found, and name it as the next step. Large tables wait until somebody asks. */
  let asked = false, ended = false, holes = null, listed = () => {};
  /** One line that keeps its place, so that the table below does not move while the answer comes in. */
  const told = () => {
    const parts = foundParts(app, name), short = parts.join(", ").length < 50;
    const said = [...(short ? parts : [`${parts.length} ${parts.length === 1 ? "kind" : "kinds"} of problems`]), holes > 0 && `${plural(holes, "column")} with blanks`].filter(Boolean).join(", ");
    things.replaceChildren(h("p", null, said ? `Found: ${said}.${ended ? "" : " Looking for more…"}` : ended ? "Nothing stands out." : "Looking for problems…"));
    const { count } = changesOf(info), open = parts.length > 0 && !count;
    inShort.textContent = count ? plural(count, "change") : parts.length ? (short && parts.length === 1 ? parts[0] : `${plural(parts.length, "kind")} of problems`) : holes > 0 ? `${plural(holes, "column")} with blanks` : ended ? "nothing stands out" : info.rows > QUICK ? "not looked through" : "looking…";
    steps.gold(2, open);
  };
  const look = (say) => lookThrough(app, name, say).then((result) => {
    if (!result) return offer();
    const next = cleanFirst(app, name), link = things.isConnected && next && document.querySelector("#main .next a");
    ended = true;
    told();
    steps.due(true);
    if (foundIn(app, name).size) listed();
    if (link?.textContent === "Set test rows aside") Object.assign(link, { href: next[1], textContent: next[0] });
  });
  const offer = () => {
    const { node, say } = progress();
    told();
    things.replaceChildren(holes > 0 && h("p", null, `Found: ${plural(holes, "column")} with blanks.`), button("Look for problems", () => look(say), "text"), node);
  };
  const findings = () => {
    if (asked) return;
    asked = true;
    if (info.rows > QUICK && !foundWords(app, name)) offer();
    else look().catch(() => things.replaceChildren()); // the page for cleaning looks again, and says what went wrong
  };
  /** Say on the Clean card how many columns have blanks, once they are counted. */
  const measured = (profile) => {
    if (!info.counted && !recounted.has(stateOf(app, name))) { // measuring ran the steps, so the rows are known now
      recounted.add(stateOf(app, name));
      setTimeout(() => app.page === "data" && !document.querySelector("dialog") && app.reload());
    }
    if (holes !== null) return; // drawn again, for example while somebody types in Find column
    holes = profile.columns.filter((c) => c.missing > 0 && info.roles[c.name] !== "ignore").length;
    if (ended || info.rows <= QUICK) told();
    findings(); // after the measuring, which has the list of columns to fill
  };
  told();
  if (known) measured(known);
  else if (view === "rows" || info.rows > QUICK) findings();
  return {
    title: name,
    about: `${plural(info.rows, "row")} and ${count}${sinceImport(info)}`,
    actions: [combine, sql, button([icon("clean"), "Clean this table"], () => openClean(app, name), "main")],
    table: name,
    skip: view === "rows" ? "Skip to the rows" : "Skip to the columns",
    body: [whoNotice(app), steps.node, h("section", null, ...(view === "rows" ? [h("header", null, tabs), ...(await rowsView(app, name))] : columnsView(app, name, info, measured, tabs, (draw) => (listed = draw))))],
  };
}

/** An assistant waits for an answer that only a person can give, so it is asked where they look first. */
const whoNotice = (app) => app.view.who_is_who?.length > 0 && notice("warn", `Which columns identify people in ${app.view.who_is_who.join(", ")}? An assistant gets no numbers from there until you say it, once for all tables.`, h("a", { href: app.address("project") }, "Answer…"));

// ---- how the table is made

/** Which step somebody opened or closed by hand, for as long as the same one is due. */
const opened = byProject(new Map());

/**
 * The steps of a table in one row, each with where it stands. Only the one that is still to do is open below, on a line
 * of its own, so that the table stays in sight. `inShort` and `things` say what was found, briefly and in full.
 */
function made(app, name, info, things, inShort) {
  const mine = app.view.split?.table === name ? app.view.split : null, models = app.view.task !== "analysis";
  const shape = info.options.reshape, said = info.options.combine ?? shape, from = info.source, lost = madeBlank(info), differs = info.compared?.says ?? [];
  const update = async () => {
    const result = await app.run(shape ? "save_reshape" : "save_combine", { name, ...said }, `Update ${name}`, { always: true });
    if (!result) return;
    toast(`Updated ${name}. ${plural(result.rows, "row")} now.`);
    app.reload();
  };
  const { any, count } = changesOf(info), view = { table: name, view: "rows" };
  const changes = changesList(app, name, info, (words) => {
    toast(words);
    return app.reload();
  });
  const target = targetOf(info), choose = (at) => () => targetDialog(app, name, at), where = () => whereDialog(app, name, () => removeTable(app, name));
  const asked = mine?.related?.questions[0];
  const updated = app.view.pipelines.filter((p) => p.tables.includes(name)), ends = updated.some((p) => p.table === name);
  const kept = [updated.map((p) => h("a", { href: pipelineAt(app, p.name) }, `Kept up to date by ${p.name}${p.last_good ? `, ${ago(p.last_good)}` : ""}`)), !ends && info.refreshable && button("Keep this table up to date…", () => keepUpdated(app, name), "text")];
  const steps = [
    { title: shape ? "Reshaped table" : said ? (said.how === "groups" ? "Summarized table" : "Combined tables") : from.inputs ? "SQL query" : from.copied ? "Copy" : from.remote ? "Database" : "File", now: info.outdated.length ? "out of date" : lost.length ? "some values are blank now" : differs.length ? `${plural(differs.length, "difference")} from ${info.compared.with}` : from.name, gold: info.outdated.length > 0 || lost.length > 0 || Boolean(from.without), body: [
      !info.place && h("p", null, from.name, " ", h("small", null, `${plural(info.original.rows, "row")}, ${size(from.bytes)}`)),
      info.options.in_time && h("p", null, info.options.in_time),
      differs.length > 0 && h("div", { class: "form", style: { flex: "1 0 100%" } }, h("h3", null, `Compared with ${info.compared.with}`), list(differs.slice(0, 3)), differs.length > 3 && fold(`${differs.length - 3} more`, list(differs.slice(3))),
        lost.length > 0 && h("small", null, `Changing the type of ${lost.length === 1 ? lost[0] : "these columns"} shows the values again.`)),
      (from.remote || from.live) && !updated.length && button("Get the rows of now", () => updateCopy(app, name)),
      from.without && notice("warn", `Made without the ${from.without.join(" and ")}. Its totals do not count them.`),
      info.outdated.length > 0 && notice("warn", `Changed since this table was made: ${info.outdated.join(", ")}.${said ? "" : info.options.sql ? " Run the query again and save it to update this table." : " Make it again from the new rows to update this table."}`, said && button("Update this table", update), button("Update everything…", () => againDialog(app, info.outdated.find((t) => app.view.tables[t]) ?? name, true), said ? "text" : "", { title: "Also the other tables, charts, results and, if you like, models that hold the old rows" })),
      from.inputs && h("a", { href: app.address("data", { view: said ? "combine" : "sql", from: name }) }, shape ? "Change the shape" : said ? (said.how === "groups" ? "Change the summary" : "Change the combination") : "Open the query"), kept, ...fromWhere(app, name, info, [!from.inputs && !from.copied && !from.made_from && !from.run && !from.remote && button("Do it again with a new file…", () => againDialog(app, name), "text", { title: "Next month's file, for example: everything made from this table is made again" }), button("Details…", where, "text")])] },
    { title: "Clean", now: inShort, body: [things, any && beforeAfter(info), any && changes,
      h("a", { href: app.address("data", { table: name, view: "clean", show: "found" }) }, "See what to clean"),
      count > 0 && h("a", { href: app.address("data", { ...view, as: "imported" }) }, "See it as imported"),
      any && button("Save as a new table or file…", () => saveAsDialog(app, name), "text"),
      h("small", null, any ? "Saved in this project. " : "Changes are saved in this project. ", `${from.inputs || from.copied ? "The rows it was made from stay" : `${from.name} stays`} as ${from.inputs || from.copied ? "they are" : "it is"}. `, button("Where?", where, "text", { "aria-label": `Where is ${name} saved?` }))] },
    models && { title: "Target and test rows", now: !target ? "not chosen yet" : `${target}, ${mine ? (mine.settings.strategy === "horizon" ? (mine.rows.test ? `last ${realTime(mine.settings.horizon, mine.settings.every)} aside` : "no test") : `${num(mine.rows.test)} aside`) : info.question ? "a question about its test rows" : "no test rows yet"}`, gold: Boolean(info.question) || mine?.warnings.length > 0 || Boolean(asked), body: [
      info.question && testRowsQuestion(app, info.question),
      target ? h("p", null, "Predict ", h("b", null, target), app.view.task === "forecasting" ? "" : ` from ${plural(inputsOf(info).length, "column")}`) : h("p", null, "What do you want to predict, and from which columns?"),
      mine ? h("p", null, mine.settings.strategy === "horizon" ? `${mine.rows.test ? `The last ${realTime(mine.settings.horizon, mine.settings.every)} aside, one period being ${onePeriod(mine.settings.every)}` : "No test"}, ${mine.settings.folds} windows before them` : `${num(mine.rows.test)} aside${mine.settings.keep ? `, those of ${mine.settings.keep}` : ""}${mine.repeats ? `, with ${plural(mine.repeats, "row")} that your steps left out and that repeat them` : ""}, ${mine.settings.folds} folds, ${mine.settings.strategy} split`) : target && !info.question && h("small", null, "No test rows yet. They keep the final score honest."),
      mine?.event && h("small", null, `It happened when ${eventWords(mine.event)}. Other rows count as not yet, until the end of their time.`),
      mine?.classes && h("small", null, mine.classes.length > 2 ? `Predicts the chance of each of the ${mine.classes.length} values of ${mine.target}.` : `Predicts the chance of "${(mine.labels ?? mine.classes)[1]}" in ${mine.target}.`),
      mine?.outcome_rows && outcomeShares(mine),
      mine?.warnings.length > 0 && notice("warn", mine.warnings.join(" ")),
      asked && notice("warn", info.roles[asked.column] === asked.use ? `${asked.column} is used now, but not yet for these test rows. Set them aside again.` : `${asked.question} ${asked.text}`, info.roles[asked.column] !== asked.use && button("Answer…", choose("inputs"))),
      target && button(app.view.task === "forecasting" ? "Change target…" : "Change target or columns…", choose("target"), "text"),
      target ? !info.question && button(mine ? "Change split…" : "Set test rows aside…", choose("rows"), mine ? "text" : "") : button("Choose what to predict…", choose("target"))] },
    ["classification", "regression", "survival"].includes(app.view.task) && { title: "Prepare for models", now: info.prep_from ? prepWords(app, info)[0] : prepWords(app, info)[0].toLowerCase(), body: [
      h("p", null, prepWords(app, info)[1]), button("Scale, fill, encode…", () => prepDialog(app, name), "text")] },
  ].filter(Boolean);
  const heads = steps.map(({ title, now, gold }, i) => h("button", { type: "button", class: gold ? "gold" : null, "aria-expanded": "false", "aria-controls": `step-${i + 1}`, onclick: () => {
    opened.set(key, { due, open: open === i + 1 ? 0 : i + 1 });
    show(open === i + 1 ? 0 : i + 1);
  } }, h("span", { class: "number", "aria-hidden": "true" }, String(i + 1)), h("span", null, h("b", null, title), h("small", null, now))));
  const bodies = steps.map(({ title, body }, i) => h("div", { class: "part", id: `step-${i + 1}`, role: "group", "aria-label": title, hidden: true }, body));
  const key = JSON.stringify([app.id, name]), gold = (step, on) => heads[step - 1].classList.toggle("gold", on);
  let open = 0, due = 0;
  function show(step) {
    open = step;
    heads.forEach((head, i) => head.setAttribute("aria-expanded", String(i + 1 === step)));
    bodies.forEach((body, i) => { body.hidden = i + 1 !== step; });
  }
  /** Open the step that is still to do. `looked`: the search for problems has ended. A choice by hand stays. */
  function setDue(looked) {
    const ready = mine && !mine.stale, clean = !any && !ready && (cleanFirst(app, name) || (!looked && info.rows <= QUICK));
    due = info.outdated.length || lost.length ? 1 : clean ? 2 : models && !ready ? 3 : 0;
    if (!due && looked && open === 2) due = 2; // nothing was found: closing it now would move the table
    const kept = opened.get(key);
    show(kept?.due === due ? kept.open : due);
  }
  setDue(foundIn(app, name).size > 0);
  return { node: h("div", { class: "steps" }, h("div", { class: "step-row" }, heads), bodies), gold, due: setDue };
}

/** Ask, then take a table out of the project. Opened from the menu beside its name and from its details. */
export function removeTable(app, name) {
  const { tables, split: aside } = app.view, project = app.id;
  const made = Object.keys(tables).filter((n) => name in { ...tables[n].source.inputs, ...tables[n].source.made_from });
  const runs = [...app.view.runs, ...app.view.patterns].filter((r) => r.table === name).length;
  const effects = [
    aside?.table === name && "The test rows set aside from it are no longer in use. Training needs a new split.",
    made.length > 0 && `${made.join(", ")} ${made.length === 1 ? "was" : "were"} made from it. The rows stay, but can no longer be updated from this table.`,
    ...app.view.models.filter((m) => m.versions.some((v) => v.production && app.view.runs.some((r) => r.id === v.run && r.table === name))).map((m) => `${m.name}, in production, was trained on it and keeps working.`),
    runs > 0 && `${plural(runs, "run")} used it, and ${runs === 1 ? "keeps" : "keep"} working until you delete its files under Disk space.`,
  ].filter(Boolean);
  const { box, close } = dialog(`Remove ${name}?`, form("Remove table", async () => {
    await app.act("remove_table", { table: name });
    lists.delete(JSON.stringify([app.id, name]));
    if (app.id !== project) return close();
    const { page, query } = app;
    const shown = query.table ?? aside?.table ?? Object.keys(tables)[0];
    // The page shows another table, where changes may not be saved yet. They can be as soon as the question is gone.
    const other = page === "data" && !["sql", "combine", "space"].includes(query.view) && shown !== name && aside?.table !== name;
    if (other) await app.menu();
    close();
    if (app.id !== project) return;
    toast(`${name} is removed. Its files still take up disk space.`, false, app.address("data", { view: "space" }));
    if (!other) await (query.table === name || query.from === name ? app.go(page === "explore" ? "explore" : "data") : app.reload());
    if (document.activeElement === document.body) document.querySelector("#main h1")?.focus({ preventScroll: true }); // the button that was used is gone
  }, h("p", null, `Its ${plural(tables[name].rows, "row")} disappear from the project, with its column types, uses and steps. ${tables[name].source.inputs ? "The tables it was made from stay. To get it back, make it again." : "Your original file is not touched. To get the table back, add the file again."}`),
  effects.length > 0 && notice("warn", "This table is in use.", list(effects)),
  h("p", null, h("small", null, "The project's own copy stays on the disk until you delete it under Disk space."))), [closer("Cancel")]);
  box.querySelector(".go > .main").classList.add("delete");
  box.querySelector(".go > button:not(.main)").focus(); // so that pressing Enter twice removes nothing
}

// ---- its rows

/** How often the rarest outcome is in the test rows and in each fold: alike parts give scores that can be compared. */
function outcomeShares({ outcome_rows: outcomes, labels, classes, settings }) {
  const names = labels ?? classes, sum = (counts) => counts.reduce((a, b) => a + b, 0), first = settings.strategy === "time" ? 0 : 1;
  const parts = [["Test rows", outcomes.test], ...outcomes.folds.map((counts, i) => [i + first ? `Fold ${i + first}` : "Before the folds", counts])].filter(([, counts]) => sum(counts));
  const all = names.map((_, i) => sum(parts.map(([, counts]) => counts[i]))), rarest = all.indexOf(Math.min(...all));
  const percent = (part) => `${(100 * part).toFixed(1)}%`, share = (counts) => counts[rarest] / sum(counts), shares = parts.filter(([part]) => part.startsWith("Fold")).map(([, counts]) => share(counts)), [low, high] = [Math.min(...shares), Math.max(...shares)].map(percent);
  const folds = low === high ? `${low} of each fold` : `${low} to ${high} of the folds`;
  const columns = [{ key: "part", label: "Part" }, ...(names.length > 12 ? [rarest] : [...names.keys()]).map((i) => ({ key: `${i}`, label: names[i], num: true }))];
  return h("div", { class: "form", style: { flex: "1 0 100%" } }, h("p", null, `"${names[rarest]}" is ${sum(outcomes.test) ? `${percent(share(outcomes.test))} of the test rows and ` : ""}${folds}.`),
    fold("Rows of each outcome", table(columns, parts.map(([part, counts]) => ({ part, ...counts })), { label: "Rows of each outcome" })));
}

/** Where somebody was in the rows of a table, and how they are sorted, for a page that is drawn again. */
const turned = byProject(new Map());
const WIDE = 40; // columns of the rows that are drawn at first: hundreds take a second and nobody reads them all
async function rowsView(app, name) {
  const holder = h("div"), many = 100, imported = app.query.as === "imported", { count } = changesOf(app.view.tables[name]);
  const which = count || imported ? field("Show", select([["", "As it is now, with your changes"], ["imported", "As it was imported"]], imported ? "imported" : "", (as) => app.go("data", { table: name, view: "rows", as }))) : null;
  const find = input("", { type: "search", "aria-label": "Find column", placeholder: "Find column", oninput: () => draw(), style: { width: "200px" } });
  const place = JSON.stringify([app.id, name, imported]), said = h("p", { role: "status", class: "unseen" });
  let page, all = false, draw = () => {}, turn = 0, order = turned.get(place)?.order ?? {}, asked = order;
  /** All rows are sorted, not only those that are shown: lowest first, highest first, and as in the table. A second click counts while the first is under way. */
  async function sorting(key) {
    const next = asked = asked.key !== key ? { key, down: false } : asked.down ? {} : { key, down: true };
    said.textContent = "Sorting…";
    grid.style.opacity = 0.45;
    try {
      await open(0, next);
    } catch (error) {
      if (asked === next) asked = order;
      throw error;
    } finally {
      grid.style.opacity = 1;
    }
    if (asked !== next) return; // another click came after this one
    said.textContent = order.key ? `All ${plural(page.total, "row")} are sorted by ${order.key}, ${order.down ? "highest" : "lowest"} first. Blanks are last.` : "The rows are in the order of the table.";
  }
  holder.dataset.whole = "true"; // turning a page draws the part again
  const grid = h("div");
  async function open(offset, sorted = order) {
    const mine = ++turn, found = await get(`${app.home()}/tables/${url(name)}/rows?${new URLSearchParams({ offset, limit: many, ...(imported ? { imported } : {}), ...(sorted.key ? { sort: sorted.key, down: sorted.down } : {}) })}`);
    if (mine !== turn) return;
    if (!found.rows.length && offset > 0) return open(0, sorted); // rows were removed since
    page = found;
    order = sorted;
    turned.set(place, { offset, order });
    draw = () => {
      const wanted = find.value.trim().toLowerCase(), hits = page.columns.filter((c) => c.toLowerCase().includes(wanted)), few = all ? hits : hits.slice(0, WIDE);
      grid.replaceChildren(few.length ? table(few.map((key) => {
        const number = page.rows.some((r) => typeof r[key] === "number");
        const names = namesOf(app, name, key);
        if (names) return { key, render: (r) => (r[key] == null ? h("i", null, "blank") : names[asStored(r[key])] ? `${names[asStored(r[key])]} (${asStored(r[key])})` : asStored(r[key])) };
        return { key, num: number, render: number ? (r) => (r[key] == null ? h("i", null, "blank") : asStored(r[key])) : null };
      }), page.rows, { label: `Rows of ${name}`, order, sorting: (key) => void sorting(key).catch((error) => toast(error.message, true)) /* a promise would make the heading take no second click */ }) : h("p", null, "No column matches."),
        ...(few.length < hits.length ? [h("p", null, h("small", null, `The first ${WIDE} of ${plural(hits.length, "column")}. `), button("Show all", () => { all = true; draw(); }, "text"))] : []));
    };
    const title = `Rows ${num(offset + 1)} to ${num(offset + page.rows.length)} of ${num(page.total)}${order.key ? `, by ${order.key}, ${order.down ? "highest" : "lowest"} first` : ""}`;
    const show = () => holder.replaceChildren(...[which, section(title, [
      page.columns.length > 12 && find,
      button("Previous", () => turnTo(Math.max(0, offset - many)), "", { "aria-disabled": offset === 0 && "true" }), button("Next", () => turnTo(offset + many), "", { "aria-disabled": offset + many >= page.total && "true" }),
    ], page.note && h("p", null, h("small", null, page.note)), grid)].filter(Boolean));
    steady(holder, () => {
      draw();
      show();
    });
    return title;
  }
  const turnTo = async (offset) => {
    const title = await open(offset);
    if (title) tell(`${title}.`);
  };
  const { offset = 0 } = turned.get(place) ?? {};
  try {
    await open(offset);
  } catch (error) {
    if (!order.key) throw error;
    asked = {};
    await open(0, {}); // the column it was sorted by is gone
  }
  return [holder, said];
}

// ---- its columns

const ROLE_WORDS = { feature: "Input", target: "Target: predict this", id: "Identifier", ignore: "Not used", group: "Group: keep together", time: "Time: earlier predicts later", weight: "Weight of the row" };
const EVENT_WORDS = { ...ROLE_WORDS, target: "Time: how long until it happened", event: "Event: did it happen?", time: "Date: earlier predicts later" };
const SERIES_WORDS = { ...ROLE_WORDS, target: "Target: forecast this", group: "Group: one series each", time: "Time: the date", feature: "Input: say when you know it", ahead: "Known in advance", until_now: "Known only afterwards", fixed: "Never changes in a series" };
const EVERY_WORD = { ...SERIES_WORDS, ...ROLE_WORDS, event: EVENT_WORDS.event };
/** Without anything to predict, a role says what to leave out, which rows belong together and which date counts. */
const ROW_WORDS = { feature: "Used", id: "Identifier", ignore: "Not used", group: "Group: rows that belong together", time: "Time: the date of the row" };
const FINDINGS = { answer: "May give away the answer", id: "Identifier goes with the target", missing: "Not in the rows to score", "new values": "New values", empty: "Empty", constant: "Never changes", "repeated id": "Repeated identifier", identifier: "Almost all different" };
const FINDING = ({ kind }) => FINDINGS[kind] ?? (CARD_WORDS[kind] ? CARD_WORDS[kind][0].toUpperCase() + CARD_WORDS[kind].slice(1) : kind);
const SHOWN = 300;
export const QUICK = 2_000_000; // larger tables are only measured and looked through when somebody asks
// Profiles take time on large tables, so one is kept per table state while the page is open.
const profiles = byProject(new Map()), measuring = byProject(new Map()), recounted = byProject(new Set());
/** What somebody changed in the list of columns and did not save yet, how it is sorted and what was searched, per table. */
const lists = byProject(new Map());
const listOf = (app, name) => {
  const key = JSON.stringify([app.id, name]);
  if (!lists.has(key)) lists.set(key, { edits: new Map(), open: new Set(), order: {}, find: "", only: false });
  return lists.get(key);
};
/** Whether closing the tab would lose changes, in any project or in this one. */
export const unsaved = (id) => [...lists].some(([key, l]) => l.edits.size > 0 && (id === undefined || JSON.parse(key)[0] === id));
/** How many changes in the list of columns of this table are not saved. */
export const waiting = (app, name) => [...(lists.get(JSON.stringify([app.id, name]))?.edits.values() ?? [])].reduce((n, e) => n + Object.keys(e).length, 0);
const stateOf = (app, name) => JSON.stringify([app.id, app.view.task, name, app.view.tables[name], app.view.split?.id]);
/** What was measured of each column, or undefined when that was cancelled. Shares the work with the list of columns. */
export async function factsOf(app, name, say) {
  const key = stateOf(app, name), going = measuring.get(key), pass = (stage, ...more) => say(`Looking at the columns. ${stage}`, ...more);
  if (!profiles.has(key)) {
    if (going) {
      const { show } = going;
      going.show = (...now) => (show(...now), pass(...now));
      pass(...going.said);
    }
    const result = await (going?.done ?? app.run("profile", { table: name }, `Measure ${name}`, { always: true, say: pass }));
    if (!result) return undefined;
    profiles.set(key, result);
  }
  return profiles.get(key);
}

const CHANGED = { class: "changed", "aria-description": "changed, not saved" };
/** What a column holds, at a glance. The words are in the Type column. */
export const kindOf = (type) => (type == null ? "fx" : isType(type, "label") ? "Ab" : isType(type, "text") ? "T" : isType(type, "yes or no") ? "Y/N" : isType(type, "date", "moment") ? "31" : "12");

/** The findings of a column under its name. Two of one kind, such as sure and likely spellings, are said once. */
const findingWords = (findings) => [...new Set(findings.map(FINDING))].map((words, i, all) => h("small", { class: "warn", title: findings.filter((w) => FINDING(w) === words).map((w) => w.evidence).join("\n") }, words, i < all.length - 1 && ", "));

function columnsView(app, name, info, measured, tabs, redrawn) {
  const model = app.view.task !== "analysis";
  const all = [...Object.entries(info.types).map(([column, type]) => ({ column, type })), ...info.derived.map((column) => ({ column, type: null }))];
  const key = stateOf(app, name);
  const mine = listOf(app, name), { edits, open, order } = mine, ticked = new Set(), unsure = (mine.unsure ??= new Set()); // columns whose values fit two ways of writing
  if (app.query.find) {
    mine.find = app.query.find;
    open.add(app.query.find);
  }
  const grid = h("div", { class: "wide" }), bar = h("div", { class: "holds-savebar" }), top = h("div", { class: "tools" }), whole = fullScreen();
  const find = input(mine.find, { type: "search", "aria-label": "Find column", placeholder: "Find column", oninput: () => { mine.find = find.value; draw(); }, style: { width: "200px" } });
  const only = checkbox(mine.only, { onchange: () => { mine.only = only.checked; draw(); } }), blanks = checkbox();
  let profile = profiles.get(key), last = null, lines, told = waiting(app, name);

  const now = (c) => ({ type: c.type, role: info.roles[c.column] ?? "", ...edits.get(c.column) });
  const edit = (c, change) => {
    const next = { ...edits.get(c.column), ...change };
    if (next.type === c.type) delete next.type;
    if (next.role === (info.roles[c.column] ?? "")) delete next.role;
    Object.keys(next).length ? edits.set(c.column, next) : edits.delete(c.column);
    if (change.role === undefined) return;
    if (change.role === "target") for (const o of all) if (o !== c && now(o).role === "target") {
      mine.took = { by: c.column, from: mine.took?.by === o.column ? mine.took.from : o.column };
      edit(o, { role: "" });
    }
    if (change.role !== "target" && mine.took?.by === c.column) { // only passed by, as with the arrow keys: the target goes back
      const from = all.find((o) => o.column === mine.took.from);
      mine.took = null;
      if (from && now(from).role === "" && !all.some((o) => now(o).role === "target")) edit(from, { role: "target" });
    }
  };
  // Something else may have changed the table since: a column can be gone, or already be what was wanted.
  for (const [column, change] of [...edits]) {
    const c = all.find((o) => o.column === column);
    c ? edit(c, change) : edits.delete(column);
  }
  const words = !model ? ROW_WORDS : ({ forecasting: SERIES_WORDS, survival: EVENT_WORDS })[app.view.task] ?? (Object.values(info.roles).includes("event") ? { ...ROLE_WORDS, event: "Event: only for time until something happens" } : ROLE_WORDS);
  const apart = (c) => info.left_out[c.column];
  const auto = (c) => (apart(c) === "empty" ? "Not used (empty)" : isType(now(c).type, "text") ? "Not used (free text)" : apart(c) ? `Not used (${{ "same rows": "from the same rows as the target", "row number": "counts the rows", "table name": "names the table" }[apart(c)] ?? "names the rows"})` : model ? (app.view.task === "forecasting" ? "Not used (automatic)" : "Input (automatic)") : "Used (automatic)");
  /** A use that this kind of project does not offer, such as one set from Python, is still shown where a column has it. */
  const roleOptions = (c) => [["", auto(c)], ...Object.entries(words), ...[now(c).role].filter((r) => r && !words[r]).map((r) => [r, EVERY_WORD[r] ?? r])];
  const inPercent = new Set(percents(info));
  /** The way of writing, when it is not the usual one, or the question when two ways fit. */
  const written = (c) => {
    const { type } = now(c), { base, example } = kindOfType(type), ways = unsure.has(c.column);
    if (info.came_twice[c.column]) return h("small", null, `${plural(info.came_twice[c.column], "time")} in the hour that came twice in autumn: counted as the first one, in summer time`);
    if (type === "datetime" && info.offsets.includes(c.column)) return h("div", null, h("small", null, "Days are counted in UTC: "), button("Choose the time zone", () => { open.add(c.column); again(c); }, "text", { "aria-label": `Choose the time zone of ${c.column}` }));
    if (zoneOf(type)) return h("div", null, h("small", null, zoneOf(type).replaceAll("_", " ")));
    return ways ? h("div", null, h("small", null, "Fits more than one way of writing: "), button("Choose", () => { open.add(c.column); again(c); }, "text", { "aria-label": `Choose how ${c.column} is written` })) : base !== type && h("div", null, h("small", null, `written ${example}`));
  };
  /** Another type. How the file writes it is found from the values, and asked when two ways fit. */
  const retype = (some, type) => {
    for (const c of some) {
      edit(c, { type });
      unsure.delete(c.column);
      again(c);
      if (writtenAs(type).length) app.act("ways_written", { table: name, column: c.column, kind: type, places: true }).then((r) => {
        if (now(c).type !== type) return; // changed again in the meantime
        edit(c, { type: r.best });
        r.open ? unsure.add(c.column) : unsure.delete(c.column);
        again(c);
        drawBar();
      }).catch((error) => toast(error.message, true));
    }
  };

  const draw = () => steady(grid, drawAll);
  redrawn(() => profile && draw()); // something was found in the values since
  /** One column was changed: only its line is drawn anew, so nothing else moves. */
  const again = (c) => {
    steady(grid, () => lines.again(c));
    drawBar();
  };
  function drawAll() {
    if (profile) measured(profile);
    const facts = new Map((profile?.columns ?? []).map((c) => [c.name, c]));
    const link = new Map((profile?.target_relation ?? []).map((r) => [r.column, r.strength]));
    const found = new Map();
    const known = app.view.known_before[name]?.columns ?? []; // may have been answered since the columns were measured
    for (const w of [...(profile?.warnings ?? []), ...[...foundIn(app, name).values()].flat()]) if (w.kind !== "answer" || !known.includes(w.column)) found.set(w.column, [...(found.get(w.column) ?? []), w]);
    const wanted = find.value.toLowerCase();
    const rows = all.filter((c) => (c.column.toLowerCase().includes(wanted) || titleOf(app, name, c.column)?.toLowerCase().includes(wanted)) && (!only.checked || found.has(c.column)));
    const fact = (c, read) => (facts.has(c.column) ? read(facts.get(c.column)) : profile ? "–" : measuring.has(key) ? h("i", null, "…") : ""); // dots only while the numbers are on their way
    const value = (read) => (c) => (facts.has(c.column) ? read(facts.get(c.column)) : null);
    lines = table([
      { key: "tick", label: "", render: (c) => checkbox(ticked.has(c.column), { "aria-label": `Select ${c.column}`, onclick: (e) => {
        const rows = lines.listed(), between = e.shiftKey && last ? rows.slice(...[rows.indexOf(last), rows.indexOf(c)].sort((a, b) => a - b).map((n, i) => n + i)) : [c];
        for (const r of between) e.target.checked ? ticked.add(r.column) : ticked.delete(r.column);
        last = c;
        between.length > 1 ? draw() : drawTop(rows, found);
        e.target.closest("tr")?.classList.toggle("on", e.target.checked);
      } }) },
      { key: "column", label: "Column", sort: true, head: true, render: (c) => [h("span", { class: "column" }, h("span", { class: "kind", "aria-hidden": "true" }, kindOf(now(c).type)), button(c.column, () => {
        open.has(c.column) ? open.delete(c.column) : open.add(c.column);
        again(c);
      }, "text", { "aria-expanded": String(open.has(c.column)), "aria-description": `used as: ${roleOptions(c).find(([key]) => key === now(c).role)?.[1] ?? now(c).role}`, title: c.column.length > 24 ? c.column : null })), saidOf(app, name, c.column), findingWords(found.get(c.column) ?? [])] },
      { key: "type", label: "Type", render: (c) => c.type ? [select([...typeGroups(), ...(isType(now(c).type, "text", "label") ? [["units", "Numbers with units…"]] : [])], inList(now(c).type), (type) => {
        if (type !== "units") return retype([c], type);
        again(c);
        openClean(app, name, [c.column], "units");
      }, { "aria-label": `Type of ${c.column}`, style: { "max-width": "var(--type-width, 188px)" }, ...(edits.get(c.column)?.type ? CHANGED : {}) }), written(c), inPercent.has(c.column) && h("div", null, h("small", null, "percent: 5 means 5%"))].filter(Boolean) : h("i", null, "calculated") },
      { key: "role", label: "Used as", render: (c) => select(roleOptions(c), now(c).role, (role) => { const target = () => all.find((o) => now(o).role === "target"), before = target(); edit(c, { role }); target() === before ? again(c) : draw(); }, { "aria-label": `${c.column} is used as`, ...(edits.get(c.column)?.role != null ? CHANGED : {}), class: `${now(c).role === "target" ? "target" : ""} ${edits.get(c.column)?.role != null ? "changed" : ""}` }) },
      { key: "shape", label: "Shape", render: (c) => fact(c, (f) => (now(c).role === "id" ? h("i", null, "names the row") : f.histogram ? [histogram("", f.histogram, "", true), h("span", { class: "unseen" }, `${num(f.min ?? f.histogram.edges[0])} to ${num(f.max ?? f.histogram.edges.at(-1))}`)] : f.top?.[0] ? (f.top[0].count > 0.02 * f.count ? `${pct(f.top[0].count / f.count, 0)} ${f.top[0].value}` : h("i", null, "mostly different")) : "–")) },
      { key: "missing", label: "Blank", num: true, sort: value((f) => f.missing), render: (c) => fact(c, (f) => (f.missing ? h("span", { class: "blank" }, h("span", null, h("span", { style: { width: `${f.missing_pct}%` } })), `${f.missing_pct.toFixed(1)}%`) : "0")) },
      { key: "unique", label: "Different", num: true, sort: value((f) => f.unique), render: (c) => fact(c, (f) => num(f.unique)) },
      { key: "average", label: "Average", num: true, render: (c) => fact(c, (f) => num(f.mean)) },
      profile?.target && { key: "link", label: `Goes with ${profile.target}`, num: true, sort: (c) => link.get(c.column) ?? null, render: (c) => (link.has(c.column) ? link.get(c.column).toFixed(2) : "–") },
    ], rows.slice(0, SHOWN), { label: `Columns of ${name}`, each: "columns", order, picked: (c) => ticked.has(c.column), more: (c) => open.has(c.column) && facts.has(c.column) && detail(app, profile, facts.get(c.column), found.get(c.column), c, edit, draw, info, c.type && { type: now(c).type, write: (type) => { unsure.delete(c.column); edit(c, { type }); again(c); } }) });
    grid.replaceChildren(lines);
    if (rows.length > SHOWN) grid.append(h("p", null, h("small", null, `The first ${SHOWN} of ${num(rows.length)} columns. Use Find column for the others.`)));
    drawTop(rows, found);
    drawBar();
  }
  function drawTop(rows, found) {
    const chosen = all.filter((c) => ticked.has(c.column));
    const many = (label, options, key) => select([["-", label], ...options], "-", (v) => { if (key === "type") retype(chosen.filter((c) => c.type), v); else for (const c of chosen) edit(c, { [key]: v }); draw(); }, { "aria-label": label, style: { width: "auto" } });
    if (document.activeElement !== find) top.replaceChildren(find); // keeps the cursor while typing
    while (top.children.length > 1) top.lastChild.remove(); // the button for the full screen comes last again below
    top.append(...(chosen.length ? [h("span", null, `${chosen.length} selected`), many("Set type…", typeGroups(), "type"), many("Set used as…", [["", "Automatic"], ...Object.entries(words).filter(([k]) => [app.view.task === "forecasting" ? "ahead" : "feature", "until_now", "fixed", "ignore"].includes(k))], "role"), button("Clean", () => openClean(app, name, chosen.map((c) => c.column)), "text", { "aria-label": "Clean the selected columns" }), button("Clear", () => { ticked.clear(); draw(); }, "text")]
      : [button("Select all shown", () => { for (const c of rows) ticked.add(c.column); draw(); }, "text"), button("Names from a file", () => openNamesFile(app, name), "text", { title: "Say what codes such as 1, 2 and 3 stand for" }), ...(found.size ? [tick(`Only the ${found.size} with a finding`, only)] : [])]), whole);
  }
  function drawBar() {
    const count = waiting(app, name), before = told;
    told = count;
    if (!count !== !before) app.bar(); // the menu marks Data while something waits
    if (count && count !== before) tell(`${plural(count, "change")} not saved yet. Press Ctrl+S to save.`);
    if (!count) return bar.replaceChildren();
    const types = Object.fromEntries([...edits].filter(([, e]) => e.type).map(([c, e]) => [c, e.type]));
    const roles = Object.fromEntries([...edits].filter(([, e]) => e.role != null).map(([c, e]) => [c, e.role || null]));
    const said = h("div", { role: "alert" });
    bar.replaceChildren(h("div", { class: "savebar" }, h("b", null, plural(count, "unsaved change")),
      Object.keys(types).length > 0 && tick("Turn values that do not fit into blanks", blanks),
      button(["Save", h("kbd", { "aria-hidden": "true" }, "Ctrl S")], async () => {
        let saved = "";
        const next = thenNext(".savebar"); // with Ctrl+S the focus stays in the list
        try {
          if (Object.keys(types).length) {
            await app.act("types", { table: name, types, accept_blanks: blanks.checked, revision: app.view.revision });
            saved = "The types were saved, the uses were not. ";
          }
          if (Object.keys(roles).length) await app.act("roles", { table: name, roles, ...(saved ? {} : { revision: app.view.revision }) });
          edits.clear();
          toast(`Saved in ${name}. Your file stays as it is.`);
          await app.reload();
          next();
        } catch (error) {
          if (error.code === "stale" && !saved) { // the edits stay, as they do after a visit to another page
            await app.reload(); // the message comes when Save works again
            return toast("The project was changed somewhere else in the meantime. Your changes are still here: look at them, then press Save again.", true);
          }
          said.replaceChildren(saved, problem(error));
        }
      }, "main", { "aria-keyshortcuts": "Control+S" }), button("Undo", () => { edits.clear(); draw(); }),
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
  const status = h("div", { class: "measuring" });
  if (!profile && (info.rows <= QUICK || measuring.has(key))) measure();
  else {
    if (!profile) offer(`${plural(info.rows, "row")}: measuring every column takes a while.`);
    draw();
  }
  const notes = info.notes.filter((n) => !info.compared?.says.includes(n)); // those stand under step 1
  return [h("header", null, tabs, status, top), notes.length > 0 && fold(`${plural(notes.length, "note")} from the import`, list(notes.map(inWords))), grid, bar];
}

/** The values of one column: a chart, and its facts beside it. `p`: the profile it comes from. */
/** `pick`: {top(value), bin(from, to, words)} and `choose`, for a page on which a click on a mark leads to its rows. */
export function columnPicture(app, p, f, { pick, choose } = {}) {
  const title = `${f.name} in ${p.table}`;
  const keep = (extra) => app.keep({ from: p, title, table: p.table, text: `${f.name}: ${plural(f.count, "value")}, ${pct(f.missing_pct / 100)} blank.`, scope: p.note, ...extra });
  const ends = f.histogram && binEnds(f.histogram.edges);
  // Codes and steps look the way somebody said: a bar for each value, with its name, in its order.
  const entry = app.view.codes?.[p.table]?.[f.name], each = entry?.said && ["steps", "labels", "yes_no"].includes(entry.kind);
  const values = !each ? null : !f.histogram ? f.top ?? [] : ends.every(([from, to]) => from === to) ? f.histogram.counts.map((count, i) => ({ value: String(ends[i][0]), count })).filter((t) => t.count) : null;
  if (values?.length) {
    const place = (t) => { const at = entry.order?.indexOf(String(t.value)) ?? -1; return at < 0 ? values.length : at; };
    f = { ...f, ...(f.histogram && { kind: "codes", min: null }), histogram: undefined, top: [...values].sort((a, b) => place(a) - place(b)).map((t) => ({ ...t, value: entry.names[t.value] ?? t.value })) };
  }
  const rows = f.histogram ? f.histogram.counts.map((n, i) => ({ from: ends[i][0], to: ends[i][1], rows: n }))
    : [...(f.top ?? []).map((t) => ({ label: t.value, value: t.count, pick: pick?.top(t.value) })), ...(f.other ? [{ label: "All other values", value: f.other, tone: "--c-rest" }] : [])];
  return h("div", { class: "pair" },
      !rows.length ? h("p", null, "Every value is blank.") : f.histogram
        ? chart({ title, keep, choose, svg: histogram(title, pick ? { ...f.histogram, pick: pick.bin } : f.histogram, f.name), data: { columns: [{ key: "from" }, { key: "to" }, { key: "rows", num: true }], rows } })
        : chart({ title, keep, choose, svg: bars(title, rows), data: { columns: [{ key: "label", label: f.name }, { key: "value", label: "rows", num: true }], rows } }),
      facts([meaningOf(app, p.table, f.name) && ["Means", meaningOf(app, p.table, f.name)], ["Filled in", num(f.count)], ["Blank", `${num(f.missing)} (${f.missing_pct.toFixed(1)}%)`], reasonsOf(app, p.table, f.name) && ["Counted as blank", reasonsOf(app, p.table, f.name)], ["Different values", num(f.unique)],
        ...(f.kind === "number" ? [["Average", num(f.mean)], ["Median", num(f.quantiles["50%"])], ["Middle half", `${num(f.quantiles["25%"])} to ${num(f.quantiles["75%"])}`], ["Spread (SD)", num(f.sd)], ["Zeros", num(f.zeros)]] : []),
        f.min != null && ["Lowest to highest", `${num(f.min)} to ${num(f.max)}`], f.kind === "category" && ["Longest text", plural(f.longest, "character")]]));
}

function detail(app, p, f, warnings = [], c, edit, draw, info, how) {
  const unused = info.roles[c.column] === "ignore", kept = how && kindOfType(how.type);
  return h("div", { class: "form" },
    warnings.map((w) => notice("warn", `${FINDING(w)}. ${w.evidence}`, app.view.task !== "analysis" && !unused && FINDINGS[w.kind] && button("Do not use this column", () => { edit(c, { role: "ignore" }); draw(); }, "text"))),
    h("div", { class: "row" }, button(`Clean ${f.name}`, () => openClean(app, p.table, [f.name])), mayName(app, p.table, f) && button(`What ${f.name} means`, () => openNames(app, p.table, f.name))),
    how && writtenAs(how.type).length > 0 && h("div", { class: "row" }, field("Written as", select(writtenAs(how.type), how.type, how.write), "How the file writes these values. It does not change how they are kept."), kept.places != null && field("Places", select(Array.from({ length: 9 }, (_, i) => [String(i + 1), String(i + 1)]), String(kept.places), (n) => how.write(withPlaces(how.type, n))), "Places after the point. A value with more places does not fit.")),
    how && isType(how.type, "moment") && h("div", { class: "row" }, field("Time zone", select([["", "None: as the file writes them"], ...zoneGroups(zoneOf(how.type))], zoneOf(how.type), (zone) => how.write(inZone(zone))), "Days, weeks and hours are counted there. Times with an offset such as +02:00 are converted, others are what the clocks there showed.")),
    columnPicture(app, p, f), how && h("p", null, h("small", null, `Kept as ${kept.native} in Polars and as ${kept.sql} in SQL.${kept.places != null ? " Sums are exact. Models read it as a usual decimal number." : kept.length ? " The rows hold the number, and written files have a Duration." : how.type === "time" ? " Charts and models read it as hours since midnight." : kept.size ? " Written files have this size. The app calculates with the usual one, so nothing overflows." : ""}`)), whereFrom(app, p.table, c.column));
}

/** Where a column comes from, in one sentence, and what uses it. */
function whereFrom(app, name, column) {
  const box = h("div", { class: "form" }, h("p", null, h("small", null, "Looking up where it comes from…")));
  const list = (items) => items.flatMap((x, i) => (i ? [", ", x] : [x]));
  app.act("origin", { table: name, column }).then((o) => {
    const more = o.path.length > 2, others = o.made.length > 8 ? [...o.made.slice(0, 7), null] : o.made;
    box.replaceChildren(...[
      h("p", null, h("b", null, "Where it comes from: "), o.sentence.slice(column.length + 2)),
      more && fold("Step by step", h("ol", null, o.path.map((s) => h("li", null, `${s.words} `, s.table !== name && h("small", null, `in ${s.table}`))))),
      o.reads_target && notice(o.only_earlier ? "info" : "warn", o.only_earlier ? `It holds earlier values of the target (${o.reads_target}). Only those known before each row count.` : `It was made from the target (${o.reads_target}), so a model that gets it can look better than it is.`),
      o.rows_chosen_by && notice("warn", `The target (${o.rows_chosen_by}) chose which rows the other table has. So a model can tell the answer from this column, also from a blank.`),
      o.made.length > 0 && h("p", null, h("b", null, "Made from it: "), ...list(others.map((m) => (m ? h("a", { href: app.address("data", { table: m.table }) }, m.table === name ? m.column : `${m.column} in ${m.table}`) : `${plural(o.made.length - 7, "more column")}`))), "."),
      o.runs.length > 0 && h("p", null, h("b", null, "Used by: "), ...list([...o.models.filter((m) => m.live).map((m) => h("a", { href: app.address("deploy") }, `${m.model}, live`)), ...o.runs.slice(-6).reverse().map((r) => h("a", { href: app.address("model", { run: r.run }) }, `run ${r.run}${r.blocks.length ? ", where a block reads it by name" : ""}`))]), o.runs.length > 6 ? ` and ${plural(o.runs.length - 6, "earlier run")}.` : "."),
    ].filter(Boolean));
  }, (error) => box.replaceChildren(problem(error)));
  return box;
}
