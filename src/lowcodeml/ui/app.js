// The shell: address, top bar, running jobs and which page is shown. Address: #/project/page?table=name
import { ApiError, blame, button, checkbox, closer, connection, dialog, edge, empty, facts, field, fitting, fold, follow, form, get, h, input, inZone, jobs, learnTypes, notice, num, pct, permission, plural, post, problem, put, QUIET, section, select, split, start, steady, table, tell, tick, toast, url, when, zoneGroups, byProject } from "./core.js";
import { icon } from "./icons.js";
import { strip } from "./strip.js";
import { showWork, tableLinks, tableList } from "./menu-tables.js";
import { assistantSections } from "./assistants.js";
import { addData } from "./pages-add.js";
import { dataPage, removeTable, unsaved } from "./pages-data.js";
import { askDates } from "./pages-watched.js";
import { toBoard } from "./pages-boards.js";
import { storedTables } from "./pages-saved.js";
import { deletePart } from "./pages-delete.js";
import { renameProject } from "./pages-rename.js";
import { explorePage } from "./pages-explore.js";
import { modelPage } from "./pages-model.js";
import { deployPage } from "./pages-deploy.js";
import { unsavedFix } from "./pages-quality.js";
import { reportPage, unsavedWords } from "./pages-report.js";
import { queryDone, unsavedQuery } from "./pages-sql.js";
import { unsavedCombination } from "./pages-combine.js";
import { unsavedPairs } from "./pages-near.js";
import { unsavedEarlier } from "./pages-earlier.js";
import { unsavedGroups } from "./pages-groups.js";
import { unsavedShape } from "./pages-reshape.js";
import { unsavedNetwork } from "./pages-network.js";
import { learnNames } from "./scores.js";

const PAGES = { data: ["Data", dataPage], explore: ["Explore", explorePage], model: ["Model", modelPage], deploy: ["Deploy", deployPage], report: ["Report", reportPage] };
const TASK_WORDS = { analysis: "Answer questions about data", classification: "Predict an outcome or a category", regression: "Predict a number", forecasting: "Forecast the next days, weeks or months", survival: "Predict how long until something happens" };
const app = { info: null, id: null, view: null, query: {}, page: null, alerts: [] };

// ---- moving around

app.address = (page, query = {}, project = app.id) => {
  const rest = Object.entries(query).filter(([, v]) => v != null && String(v) !== "");
  return `#/${url(project)}/${page}${rest.length ? `?${new URLSearchParams(rest)}` : ""}`;
};
/** The address of a page from the menu. Data and Explore stay with the table that was looked at last. */
app.place = (page, query = {}) => {
  const { id, name } = app.looked ?? {};
  return app.address(page, { ...(["data", "explore"].includes(page) && id === app.id && app.view.tables[name] ? { table: name } : {}), ...query });
};
/** `words` are read out once the page is there. */
app.go = (page, query, words = "") => {
  const next = app.address(page, query);
  arrived = words;
  if (location.hash === next) return show(false);
  location.hash = next;
};
app.reload = () => show(false);
/** Take in changed tables without drawing the page again. False when another project is open by now. */
app.refresh = async () => {
  const id = app.id, { tables, revision } = await get(app.home());
  if (app.id !== id) return false;
  Object.assign(app.view, { tables, revision });
  bar();
  return true;
};
/** How many models have an alert, in words for the menu and the tab. It is looked up after the page, because a long record takes a while. */
const alertWords = () => (app.alerts.length ? ` (${plural(app.alerts.length, "alert")})` : "");
app.alertCount = () => h("span", { "data-alerts": "" }, alertWords());
app.lookForAlerts = async () => {
  const { id } = app, found = id && app.view.models.length ? await get(`${app.home()}/alerts`).catch(() => []) : [];
  if (app.id !== id) return;
  app.alerts = found;
  for (const place of document.querySelectorAll("[data-alerts]")) place.textContent = alertWords();
};
/** Show new tables in the menu and leave the page alone, because somebody may be typing there. */
app.menu = async () => {
  const id = app.id, { tables, revision } = await get(app.home());
  if (app.id !== id) return;
  // What is typed on the page can still be saved, unless the table it belongs to is not the same any more.
  const shown = app.query.table, same = (one) => JSON.stringify(one[shown]);
  if (!shown || same(tables) === same(app.view.tables)) app.view.revision = revision;
  app.view.tables = tables;
  bar();
};
/** Where a run is shown: groups and unusual rows are answers on Explore, the others are models. */
app.runAddress = (run) => (run.task === "clustering" || run.task === "anomaly" ? app.address("explore", { q: run.task === "clustering" ? "alike" : "unusual", table: run.table, run: run.id }) : app.address("model", { run: run.id }));
app.home = () => `projects/${url(app.id)}`;
// How often a table was given other values, and how many of those `app.view` knows of.
let changes = 0, known = 0, saving = 0;
/** What was asked for each result, so that one in the report can be asked again. */
const requests = new WeakMap();
const asks = (result, action, params) => {
  if (result && typeof result === "object") requests.set(action === "chart" ? result.result : result, { action, params }); // a chart is kept with its numbers
  return result;
};
app.act = async (action, params) => {
  try {
    return await act(action, params);
  } catch (error) {
    if (error.code === "open_times" && error.details[0] && (await askUntil(error))) return act(action, params);
    if (error.code === "watched_again" && error.details[0] && (await askDates(app, error.details[0].table, error.details[0]))) return act(action, params);
    if (error.code === "unsure" && (await mayExplore(error))) return act(action, params);
    if (error.code === "which_zone" && (await askZone(error))) return app.act(action, params);
    throw error;
  }
};
const act = async (action, params) => {
  const other = ["steps", "types"].includes(action) || (action === "use_fixes" && params.save !== false);
  if (!other) return asks(await post(`${app.home()}/actions/${action}`, params), action, params);
  saving++;
  try {
    const result = await post(`${app.home()}/actions/${action}`, params);
    changes++;
    return result;
  } finally {
    saving--;
  }
};
/**
 * Run a job. Resolves with its result when the person is still on the same view, otherwise with undefined;
 * then the message in the corner links to `at`, an address or a function of the result. With `always`, the caller gets
 * the result either way and tells the person itself. With `stays`, there is a message and the result, for a page that is kept.
 * `words`: what to say about the result instead of that it is done.
 */
app.run = async (kind, params, title, { say, at, always, stays, words } = {}) => {
  const mine = turn;
  const link = at ?? location.hash, before = changes;
  // Measuring belongs to the values that the page knows. Between a save and the new page it would measure others.
  if (QUIET.has(kind) && (saving || known !== changes)) return undefined;
  try {
    const { result } = await start(app.id, kind, params, title, say);
    asks(result, kind, params);
    if (QUIET.has(kind) && (saving || before !== changes)) return undefined;
    if (always || mine === turn) return result;
    toast(result ? words?.(result) ?? `Done: ${title}.` : `Cancelled: ${title}.`, false, !result ? null : typeof link === "function" ? link(result) : link);
    if (stays) return result;
  } catch (error) {
    if (always || mine === turn) {
      if (error.code === "which_zone" && (await askZone(error))) return app.run(kind, params, title, { say, at, always, stays, words });
      const fits = error.code === "misfits" && (await askToFit(error, params.name ?? params.table));
      if (fits || (error.code === "unsure" && (await mayExplore(error)))) return app.run(kind, { ...params, ...fits }, title, { say, at, always, stays, words });
      throw error;
    }
    toast(`Failed: ${title}. ${error.message}`, true);
    if (stays) throw error;
  }
  return undefined;
};
/** New rows no longer fit the types that the table had. Resolves with the settings that let them in, or null. */
function askToFit(error, name) {
  const parts = fitting(error);
  return new Promise((done) => {
    let answer = null;
    const { box, close } = dialog(`The new rows do not fit ${name}`, form("Go on", () => {
      answer = parts.read();
      close();
    }, h("p", null, "Nothing has changed yet. Say what happens to the values that do not fit."), parts.node), [closer("Cancel")]);
    box.addEventListener("close", () => done(answer));
  });
}
/** Rows where it has not happened yet have no time. Resolves with true once they count until a day that the person confirmed. */
function askUntil(error) {
  const { table: name, column, until, before, after } = error.details[0], day = input(until, { type: "date", required: true });
  return new Promise((done) => {
    let yes = false;
    const { box, close } = dialog("Until when do the others count?", form("Count them until this day", async () => {
      const steps = app.view.tables[name].steps.map((s) => (s.op === "derive" && s.name === column ? { ...s, formula: `${before}${day.value}${after}` } : s));
      await act("steps", { table: name, steps, revision: app.view.revision });
      yes = await app.refresh(); // the page asked for this change, so it goes on from the new table
      close();
    }, h("p", null, `Rows where it has not happened yet have no "${column}". Without them, it seems to happen much sooner than it does.`),
    field("Count them until", day, "The latest date in the table. If the data was taken later, choose that day."), h("small", null, `This changes the cleaning step that works out "${column}". You can change it back on the Data page.`)), [closer("Cancel")]);
    box.addEventListener("close", () => done(yes));
  });
}
/** Times without a zone meet times in one. Resolves with true once the person said in which zone they are. */
function askZone(error) {
  const { table: name, column, zone, other, other_column: theirs } = error.details[0], choice = select(zoneGroups(zone), zone);
  return new Promise((done) => {
    let yes = false;
    const { box, close } = dialog(`In which zone are the times of ${column}?`, form("Use this zone", async () => {
      await act("types", { table: name, types: { [column]: inZone(choice.value) }, revision: app.view.revision });
      yes = await app.refresh(); // the page asked for this change, so it goes on from the new table
      close();
    }, h("p", null, `${theirs} in ${other} has times in ${zone.replaceAll("_", " ")}. ${column} in ${name} does not say where its clock was, so nobody can tell which times are the same moment.`),
    field(`The clock of ${column} was in`, choice), h("small", null, `This becomes the type of ${column} in ${name}. You can change it on the Data page.`)), [closer("Cancel")]);
    box.addEventListener("close", () => done(yes));
  });
}
// Several parts of a page can need the same file or table at once: they share one question. A "not now" holds until the next page.
const asked = new Map();
// Here a "not now" holds as long as the app is open in this tab. The overview keeps the question.
const explored = byProject(new Map());
/** A table can show locked test rows and nobody can tell which. Resolves with true once the person says that it may be explored. */
const mayExplore = (error) => {
  const { table, of } = error.details[0], whose = of.join(" and "), key = `${app.id}/${table}/${whose}`;
  if (!explored.has(key)) explored.set(key, new Promise((done) => {
    let yes = false;
    const { box, close } = dialog(`May ${table} be explored with test rows of ${whose}?`, form("Yes, explore it", async () => {
      await act("may_explore", { table });
      yes = true;
      explored.delete(key); // when other rows are locked later, it asks again
      close();
    }, h("p", null, `${table} was made before test rows of ${whose} were set aside, and nobody can tell which of its rows they are. What you see here would spoil the last check of a model.`),
    h("p", null, `Best make ${table} again: then it comes without them.`)), [closer("Not now")]);
    box.addEventListener("close", () => done(yes));
  }));
  return explored.get(key);
};
window.addEventListener("hashchange", () => asked.clear());
/** Show a Python file of the project and ask whether it may run on this computer. */
permission.ask = (project, { file, sha256 }) => {
  if (!asked.has(sha256)) asked.set(sha256, askToRun(project, file, sha256));
  return asked.get(sha256);
};
async function askToRun(project, file, sha256) {
  const act = (action, params) => post(`projects/${url(project)}/actions/${action}`, params);
  const code = await act("show_file", { file }), seen = checkbox(false);
  if (code.allowed) return true;
  return new Promise((done) => {
    let yes = false;
    const { box, close } = dialog("May this code run on your computer?", form("Let it run", async () => {
      if (!seen.checked) throw new ApiError({ title: "Read the code and tick the box first." });
      await act("allow_file", { file, sha256 });
      yes = true;
      close();
    }, h("p", null, "This project has table steps written in Python, and what you asked for needs them. A program like this can do anything you can do on this computer. If you wrote it, just allow it. If the project came from someone else, read it first."),
    h("p", null, h("code", null, code.path)), h("pre", { style: { "max-height": "18em", overflow: "auto" } }, code.text),
    tick("I know this code. Let it run on this computer.", seen), h("small", null, "You are asked once. Only a change to the file asks again.")), [closer("Not now")]);
    box.addEventListener("close", () => done(yes));
  });
}
app.board = (table, settings) => toBoard(app, table, settings);
/** The few numbers of a test that stand in no table. A text of the report can take them in, and an update compares them. */
const of = (from) => (from.estimand ? Object.fromEntries(["estimate", "interval", "p", "statistic", "df", "effect", "n", "r_squared", "estimand", "average", "references"].filter((k) => from[k] != null).map((k) => [k, from[k]])) : null);
/** Keep a result for the report, or only `look` at it. `from` is the answer of the app it was made of. `note` is what stands under a chart; what the finding says already is left out. */
app.keep = async ({ note, total, from, look, ...finding }, quiet = false) => {
  const request = requests.get(from), answer = request && of(from);
  // With `look` nothing is kept: it is told what the result would give away.
  if (look) return look(await post(`${app.home()}/holds`, { findings: [{ ...finding, ...(request && { request }) }] }));
  const id = app.id, said = [finding.text, finding.scope, ...(finding.notes ?? [])].join(" ").toLowerCase();
  const more = (note ?? "").split(/(?<=[.!?]) +(?=[A-Z])/).filter((one) => one && !said.includes(one.toLowerCase().replace(/[.]$/, ""))).join(" ");
  const { count, again } = await put(`${app.home()}/findings/${crypto.randomUUID()}`, { ...finding, ...(more && { note: more }), ...(request && { request }), ...(answer && { answer }) });
  if (app.id === id) {
    app.view.findings = count;
    bar();
    // Someone who opened the report before this was saved is looking at a list without it.
    if (location.hash.split("?")[0] === app.address("report").split("?")[0]) app.reload();
  }
  if (!quiet) toast(again ? "This is already in the report." : "Added to the report.", false, app.address("report", {}, id));
};

let turn = 0, broken = false, arrived = "";
/** How far each visited page was scrolled, by the number its place in the browser's history has. */
const places = new Map();
let visits = 0;
history.scrollRestoration = "manual";
addEventListener("scroll", () => history.state?.visit != null && !leaving && places.set(history.state.visit, scrollY), { passive: true });
let acted = false; // a key or the pointer was used since the menu was drawn for the page that is opening
for (const kind of ["keydown", "pointerdown"]) addEventListener(kind, () => (acted = true), { capture: true, passive: true });
let leaving = false; // the address is the next page, and the old one is still shown
/** Where the shown page is in the browser's history: its address, and how many pages came before it. */
const here = { hash: null, at: history.state?.at ?? 0 };
let returning = false; // the address goes back to the shown page, because its dialog is not to be lost
/** Scroll to where the page was. Charts still make it longer for a while, so try again until it is long enough. */
function back(place) {
  scrollTo(0, place);
  if (scrollY >= place - 1) return;
  const longer = new ResizeObserver(() => {
    scrollTo(0, place);
    if (scrollY >= place - 1) stop();
  }), stop = () => longer.disconnect();
  longer.observe(document.getElementById("main"));
  setTimeout(stop, 5000);
  for (const kind of ["wheel", "pointerdown", "keydown", "hashchange"]) addEventListener(kind, stop, { once: true }); // from here on it is their page
}
async function show(moveFocus = true) {
  const mine = ++turn;
  const [path, search] = location.hash.slice(2).split("?");
  const [id, page = "data"] = path.split("/").map(decodeURIComponent);
  const main = document.getElementById("main"), words = arrived;
  arrived = "";
  // The menu answers the click at once. Everything else changes together when the page is there.
  if (moveFocus && id && id === app.id) for (const link of document.querySelectorAll('#top nav[aria-label="Pages"] a')) {
    link.getAttribute("href").split("?")[0] === app.address(page) ? link.setAttribute("aria-current", "page") : link.removeAttribute("aria-current");
  }
  const slow = moveFocus && setTimeout(() => {
    if (mine !== turn) return; // another page was opened since, and only that one can say that it is there
    main.setAttribute("aria-busy", "true");
    tell("Opening…");
  }, 300);
  const there = () => {
    clearTimeout(slow);
    if (mine === turn) main.removeAttribute("aria-busy");
  };
  try {
    const home = `projects/${url(id)}`, now = changes;
    const [info, view, runs, models, findings] = await Promise.all([get("app"), ...(id ? [home, `${home}/runs`, `${home}/models`, `${home}/findings`].map(get) : [])]);
    if (mine !== turn) return;
    // Everything a button may use changes in one go, so no click can reach a project that is no longer shown.
    const predicts = (r) => !["clustering", "anomaly"].includes(r.task); // the other runs found groups or unusual rows, without a target
    learnNames(info.score_names);
    learnTypes(info.families, info.kinds);
    Object.assign(app, { info, id: id || null, page, query: Object.fromEntries(new URLSearchParams(search)), view: id ? { ...view, runs: runs.filter(predicts), patterns: runs.filter((r) => !predicts(r)), models, findings: findings.length } : null });
    if (id !== app.alertsOf) Object.assign(app, { alerts: [], alertsOf: id });
    known = now;
    bar();
    app.lookForAlerts();
    acted = false;
    if (id) resume(id);
    const draw = !id ? projectsPage : page === "project" ? projectPage : PAGES[page]?.[1];
    if (!draw) throw new Error("There is no such page.");
    // A browser closes a list that is taken out of the page, also when it comes back with a form that is kept.
    const opened = () => main.querySelector(":popover-open"), was = opened();
    const shown = await draw(app);
    if (mine !== turn) return;
    const title = h("h1", { tabindex: -1 }, shown.heading ?? shown.title);
    const skip = shown.skip && button(shown.skip, () => (main.querySelector('.scroll [data-stop="here"]') ?? main.querySelector(".switch button"))?.focus(), "skip");
    const head = h("div", { class: "head" }, h("div", null, title, skip, shown.about && h("p", null, shown.about), app.id && app.view?.practice && h("small", { class: "tag" }, "Made-up data for practice")), shown.actions && h("div", { class: "acts" }, shown.actions));
    const put_ = () => main.replaceChildren(...[head, gone(shown), shown.table && strip(app, shown.table), shown.body].flat().filter(Boolean));
    // A form that is kept is the same one after a click on a result, so its panel stays where it was scrolled to.
    const panel = main.querySelector(".split > .panel"), asked = panel?.querySelector("form"), scrolled = panel?.scrollTop;
    const list = main.contains(was) ? opened() : was;
    moveFocus ? put_() : steady(main, put_);
    if (list && main.contains(list) && !list.matches(":popover-open")) list.showPopover();
    there();
    if (asked && main.contains(asked)) asked.closest(".panel").scrollTop = scrolled;
    broken = false;
    titled = `${shown.title} – Ithax-ML`;
    working();
    if (moveFocus) {
      // Somebody who went on in the menu while the page was made stays there, but not on the link to this page.
      if (!acted || !document.activeElement.matches('#top :not([aria-current="page"])')) title.focus({ preventScroll: true });
      const before = places.get(history.state?.visit); // known when somebody went back or forward to this page
      back(before ?? 0);
      if (history.state?.visit == null) history.replaceState({ visit: (visits += 1), at: here.hash === null ? here.at : here.at + 1 }, "");
      Object.assign(here, { hash: location.hash, at: history.state.at ?? 0 });
      leaving = false;
    }
    if (words) tell(words);
  } catch (error) {
    there();
    if (mine !== turn) return;
    broken = true;
    leaving = false;
    if (!app.info) app.info = { projects: [] };
    main.replaceChildren(h("h1", { tabindex: -1 }, "This could not be opened"), problem(error), h("p", null, h("a", { href: "#/" }, "Go to your projects")));
    if (moveFocus) main.querySelector("h1").focus();
  }
}

/** Says that the app does not answer, over everything, and asks again until it does. What was typed stays on the page. */
const lost = h("div", { id: "lost", popover: "manual", role: "alert" });
connection.changed = async () => {
  document.body.append(lost);
  const why = connection.lost;
  if (!why) {
    lost.hidePopover();
    toast("The app answers again.");
    if (broken) show(false);
    return;
  }
  lost.replaceChildren(h("b", null, why === "restarted" ? "Ithax-ML was started again, and this tab belongs to the earlier start." : why === "no key" ? "This address needs the private key at its end." : "Ithax-ML is not answering."),
    h("span", null, why === "restarted" ? "Open the new address from its window in another tab. This tab then goes on by itself, and what you typed stays. Your projects are safe."
      : why === "no key" ? "Open the whole address that the window of Ithax-ML shows. It ends with #token= and a key. After that, every tab works."
      : "Is its window still open? This page goes on by itself when the app answers, and what you typed stays. If you started the app again, go on in the tab that opened then."));
  if (!lost.matches(":popover-open")) lost.showPopover();
  while (connection.lost === "silent") {
    await new Promise((done) => setTimeout(done, 1500));
    await get("app").catch(() => {});
  }
};

// ---- the side menu, which is a bar at the top on a small screen

/** An old link can name a table or a run that is no longer there. The page then shows another one, and says so. */
function gone(shown) {
  if (!app.view || !["data", "explore", "model"].includes(app.page)) return null;
  const { tables, runs, patterns } = app.view, { table, run } = app.query;
  const [what, name] = table && !tables[table] ? ["table", table] : run && ![...runs, ...patterns].some((r) => r.id === run) ? ["run", run] : [];
  if (!what) return null;
  return notice("warn", `There is no ${what} ${name} in this project any more.${what === "table" && !Object.keys(tables).length ? "" : ` What you see below is not about ${what === "table" ? "it" : "that run"}.`}`);
}
const menu = (id, label, name, kind, ...body) => [
  h("button", { type: "button", popovertarget: id, "aria-label": name, class: kind }, label),
  h("div", { id, popover: "auto", class: "menu" }, body),
];
/** The menu at the side becomes a narrow line of icons, and the tables open from one of them. */
function foldMenu() {
  const { dataset } = document.documentElement, shut = dataset.menu !== "folded";
  shut ? (dataset.menu = "folded") : delete dataset.menu;
  if (!tight.matches) localStorage.setItem("menu", shut ? "folded" : "open");
  const held = document.activeElement?.id === "fold-menu";
  bar();
  if (held) document.getElementById("fold-menu").focus();
}
/** Between a phone and a wide window the opened menu lies over the page, until something else is wanted. */
const tight = matchMedia("(width < 1100px)"); // the same as in theme.js and style.css
const lies = () => tight.matches && innerWidth >= 640 && document.documentElement.dataset.menu !== "folded";
tight.addEventListener("change", () => {
  tight.matches || localStorage.getItem("menu") === "folded" ? (document.documentElement.dataset.menu = "folded") : delete document.documentElement.dataset.menu;
  const typing = document.activeElement?.matches("#top .table-search input");
  if (app.info) bar();
  if (!typing) return;
  // The search for a table goes on where the list is now: in the window of the folded menu, or in the menu itself.
  const list = document.getElementById("tables");
  list?.showPopover();
  (list ?? document.querySelector("#top .tables")).querySelector(".table-search input")?.focus();
});
// The keyboard went on to the page: what has the focus must not lie behind the menu.
addEventListener("focusin", (e) => lies() && !e.target.closest("#top, [popover], dialog") && foldMenu());
addEventListener("pointerdown", (e) => lies() && !e.target.closest("#top, [popover], dialog") && foldMenu());
addEventListener("keydown", (e) => {
  if (e.key !== "Escape" || !lies() || document.querySelector("dialog[open], :popover-open:not(#lost)")) return;
  const inside = document.activeElement?.closest("#top");
  foldMenu();
  if (inside) document.getElementById("fold-menu").focus();
});
document.getElementById("top").after(edge("Width of the menu", "menu", { pane: () => document.getElementById("top"), least: 200, usual: 240, most: () => Math.min(480, Math.round(innerWidth * 0.4)),
  shut: () => document.documentElement.dataset.menu === "folded", fold: foldMenu }));
function bar() {
  const top = document.getElementById("top"), scrolled = top.querySelector(".tables ul")?.scrollTop ?? 0;
  const typing = document.activeElement?.matches(".tables .table-search input") ? document.activeElement.selectionStart : null;
  const dark = document.documentElement.dataset.theme === "dark", { id, view } = app, shut = document.documentElement.dataset.menu === "folded";
  const side = (words) => (shut ? { title: words } : {}); // the names of the icons
  const link = (to, text, current, kind, more) => h("a", { href: to, class: kind, "aria-current": current ? "page" : null, ...more }, text);
  const others = app.info.projects.filter((p) => p.id !== id && !p.error).slice(0, 8);
  const waits = id && unsaved(id);
  top.dataset.page = app.page ?? "";
  if (id && app.query.table) app.looked = { id, name: app.query.table };
  top.replaceChildren(...[
    h("div", { class: "first" }, h("a", { class: "brand", href: "#/", "aria-label": "Ithax-ML, all projects" }, h("span", { class: "mark", "aria-hidden": "true" }, h("i"), h("i"), h("i")), h("span", null, "Ithax-ML")),
      button(icon(shut ? "unfold" : "menu"), foldMenu, "side", { id: "fold-menu", "aria-label": shut ? "Open the menu" : "Fold the menu", "aria-expanded": String(!shut), "aria-keyshortcuts": "Control+B", title: `${shut ? "Open" : "Fold"} the menu (Ctrl+B)` })),
    id && h("div", { class: "project" }, menu("projects", [icon("folder"), h("span", null, id), h("span", { class: "arrow", "aria-hidden": "true" })], `Project ${id}`, "side",
      link(app.address("project"), "Project settings and log", app.page === "project"),
      button("Rename this project…", () => renameProject(app), "text"),
      link("#/", "All projects"), others.map((p) => link(`#/${url(p.id)}/data`, p.id)))),
    h("nav", { "aria-label": "Pages" }, id ? Object.entries(PAGES).map(([key, [text]]) => link(key === "deploy" && app.alerts.length ? app.place(key, { tab: "watch" }) : app.place(key), [icon(key, 19), h("span", null, key === "report" && view.findings ? `${text} (${view.findings})` : text, key === "deploy" && app.alertCount()), key === "data" && waits && h("span", { class: "waits", title: "Changes are not saved yet" }, h("span", { class: "unseen" }, ", not saved"))], key === app.page, "side", side(text)))
      : link("#/", [icon("folder", 19), h("span", null, "Projects")], true, "side", side("Projects"))),
    id && shut && h("div", { class: "rail" }, menu("tables", [icon("table", 19), h("span", null, "Tables")], "Tables", "side", h("b", null, "Tables"),
      tableLinks(app), button([icon("plus", 16), "Add data…"], () => addData(app), "text"))),
    id && h("nav", { class: "tables", "aria-label": "Tables" }, h("h2", null, "Tables"),
      tableList(app, (name) => removeTable(app, name)),
      button([icon("plus", 16), h("span", null, "Add data…")], () => addData(app), "side", side("Add data…"))),
    h("div", { class: "tail" }, id && [
      h("div", { id: "jobs" }),
      button([icon("search"), h("span", null, "Search"), h("kbd", { "aria-hidden": "true" }, "Ctrl K")], jump, "side", { "aria-keyshortcuts": "Control+K", title: "Search (Ctrl+K)" }),
      link(app.address("data", { view: "space" }), [icon("disk"), h("span", null, "Disk space")], app.page === "data" && app.query.view === "space", "side", { title: "Disk space" })],
    button([icon(dark ? "sun" : "moon"), h("span", null, dark ? "Light colours" : "Dark colours")], () => {
      const next = dark ? "light" : "dark";
      document.documentElement.dataset.theme = next;
      localStorage.setItem("theme", next);
      bar();
      top.querySelector(".tail > :last-child").focus();
    }, "side", { title: dark ? "Light colours" : "Dark colours" })),
  ].filter(Boolean));
  const list = top.querySelector(".tables ul");
  if (list) list.scrollTop = scrolled;
  if (typing !== null) {
    const search = top.querySelector(".tables .table-search input");
    search?.focus();
    search?.setSelectionRange(typing, typing);
  }
  working(); // first, because its line takes room from the list
  showTable();
}
/** Keep the open table in sight, in the menu and in the line it becomes on a small screen. */
function showTable() {
  const list = document.querySelector("#top .tables ul"), here = list?.querySelector("[aria-current]")?.parentElement;
  if (!here) return;
  const below = here.offsetTop - list.offsetTop, room = list.clientHeight - here.offsetHeight;
  if (below < list.scrollTop || below > list.scrollTop + room) list.scrollTop = below - Math.max(0, Math.min(40, room));
  list.parentElement.scrollLeft = here.offsetLeft - 60;
}
app.bar = bar;
let titled = document.title;
function working() {
  const box = document.getElementById("jobs");
  const going = app.id && [...jobs.going.values()].find((j) => !j.quiet && j.project === app.id);
  document.title = going ? `${going.share == null ? "Busy" : pct(going.share, 0)}: ${going.title}` : titled; // to be read from another tab
  if (!box || !app.id) return;
  showWork(app);
  if (going) {
    const words = `${going.title}: ${going.stage}${going.share == null ? "" : `, ${pct(going.share, 0)}`}`;
    const old = box.querySelector(".going");
    if (old) old.textContent = words;
    else {
      box.replaceChildren(h("span", { class: "going" }, words), button("Finish now, keep the best", () => going.enough?.(), "text", { "data-does": "enough" }), button("Cancel", () => going.cancel(), "text"));
      showTable();
    }
    box.querySelector("[data-does=enough]").hidden = !going.enough;
  } else if (!box.querySelector("#recent")) box.replaceChildren(...menu("recent", [icon("jobs"), h("span", null, "Jobs")], "Recent jobs", "side", recentJobs()));
}
jobs.changed = working;
function recentJobs() {
  const box = h("div", null, "Nothing yet.");
  const load = async () => {
    const found = (await get(`${app.home()}/jobs`)).filter((j) => !QUIET.has(j.kind)).slice(0, 10);
    if (found.length) box.replaceChildren(table([
      { key: "kind", label: "Job", render: (j) => (j.run && j.state === "succeeded" ? h("a", { href: app.runAddress({ id: j.run }) }, named(j)) : named(j)) }, { key: "created", label: "Started", render: (j) => when(j.created) },
      { key: "state", label: "State", wrap: true, render: (j) => h("span", { class: j.state === "failed" || j.state === "interrupted" ? "bad" : "" }, j.error ? `${j.state}: ${j.error.message}` : j.state, j.kept && `${j.error ? "" : "."} ${j.kept.said} `, j.kept && h("a", { href: again(app.id, j) }, "Use its settings")) },
    ], found));
  };
  queueMicrotask(() => box.parentElement?.addEventListener("toggle", (e) => e.newState === "open" && load().catch((error) => box.replaceChildren(problem(error)))));
  return box;
}
const JOBS = {
  import: "Import a file", copy_table: "Copy a table of a database", update_copy: "Copy a table once more", refresh_pipeline: "Run a pipeline", save_pipeline: "Keep a pipeline", pipeline_proposal: "Look at what leads to a table", import_together: "Import several files as one table", refresh: "Update a table from its file", look: "Look into a file", query: "SQL query", save_query: "Save a query as a table", combine: "Combine tables", combine_sample: "Try a combination", reshape: "Change the shape of a table", save_reshape: "Save a reshaped table", save_combine: "Save combined tables", alone: "Show rows without a match", save_alone: "Save rows without a match", suggest_names: "Look for nearly the same names", profile: "Measure columns",
  suggest_cleaning: "Look for what needs cleaning", preview_step: "Try a fix", check_rules: "Count the rows that break a rule", similar: "Find similar spellings", near: "Find nearly the same records", blank_map: "Draw the blanks", blank_patterns: "Look at the blanks", compare_tables: "Compare two tables", about: "Look at a column", stands_out: "See what stands out", keep_differences: "Save rows as a table", split: "Set test rows aside", preview_prep: "Preview the preparation", train: "Train a model", find_groups: "Find groups",
  find_unusual: "Find unusual rows", more_rows: "Would more rows help?", save_result: "Save a result as a table", save_copy: "Save a table under a new name", save_file: "Write a table to a file", prepared: "Show the table a model gets", save_prepared: "Write the table a model gets", make_list: "Make a list to check", read_list: "Read a checked list", final_evaluation: "Score the test rows", export: "Export a run", register: "Register a model", add_model: "Add a model file", score: "Predict", drift: "Compare with the training rows", weak_spots: "Look for weak spots", compare_versions: "Compare two versions", train_again: "Train a live model again", look_again: "Look at a new file", again: "Do it again with a new file",
  add_outcomes: "Add outcomes", free_space: "Free up disk space", convert_storage: "Convert the stored tables", save_tables: "Save all tables as files",
};
/** Where the form of the Model page opens with the best settings that a tuning found before it was stopped. */
const again = (project, job) => app.address("model", { job: job.id, reuse: 1 }, project);
jobs.again = (project, job) => ({ words: "Use its settings", act: () => (location.hash = again(project, job).slice(1)) });
const jobWords = (kind) => JOBS[kind] ?? kind.replaceAll("_", " "), named = (job) => job.title ?? jobWords(job.kind);
jobs.words = jobWords;
/** Pick up jobs that were already going when the page was opened. */
const resumed = byProject(new Set());
async function resume(id) {
  if (resumed.has(id)) return;
  resumed.add(id);
  const all = await get(`projects/${url(id)}/jobs`), told = new Set(JSON.parse(localStorage.getItem("interrupted") ?? "[]"));
  // A job that ended because the app closed is told once. The list of jobs keeps it.
  const cut = all.filter((j) => j.state === "interrupted" && j.kind !== "profile" && !told.has(j.id));
  if (cut.length) {
    localStorage.setItem("interrupted", JSON.stringify([...told, ...cut.map((j) => j.id)].slice(-200)));
    toast(`${named(cut[0])}: interrupted, because the app closed. ${cut[0].kept ? cut[0].kept.said : "Nothing was written. Start it again if you still need it."}`, true, cut[0].kept ? jobs.again(id, cut[0]) : null);
  }
  for (const job of all) {
    // The page that shows a profile asks for it itself. Following it here too would draw the page again under the user's hands.
    if (!QUIET.has(job.kind) && ["queued", "running"].includes(job.state) && !jobs.going.has(job.id)) {
      const title = named(job), { revision } = app.view;
      follow(id, job, title).then(({ result }) => {
        toast(`${result ? "Done" : "Cancelled"}: ${title}.`, false, !result ? null : job.kind === "train" ? app.address("model", { run: result.id }, id) : job.kind === "query" ? { words: "Open", act: () => queryDone(app, id, job.params.sql, result, revision) } : null);
        if (app.id === id) app.reload();
      }).catch((e) => toast(`Failed: ${title}. ${e.message}`, true));
    }
  }
}

/** Find a page, table, column or run by typing part of its name. */
/** Words people look for, and where the answer is. The last one names the purpose a project needs for it. */
const FEATURES = [
  ["Clean a table (blanks, wrong values, spellings)", "data", { view: "clean" }], ["Charts and clustermaps", "explore", { q: "chart" }], ["Trend and season", "explore", { q: "pattern" }], ["Groups of similar rows (clustering)", "explore", { q: "alike" }],
  ["Unusual rows (anomalies, outliers)", "explore", { q: "unusual" }], ["Compare groups (t-test, ANOVA)", "explore", { q: "groups" }], ["Correlation", "explore", { q: "relate" }], ["Partial correlation", "explore", { q: "relate" }], ["Chi-squared or exact test (Fisher)", "explore", { q: "relate" }], ["A share against an expected one (binomial test)", "explore", { q: "share" }], ["Answers of the same people twice or more (McNemar, Cochran)", "explore", { q: "share" }], ["Regression", "explore", { q: "regression" }], ["Agreement of raters (kappa)", "explore", { q: "agree" }], ["Two instruments (Bland-Altman)", "explore", { q: "agree" }], ["Survey weights, strata and clusters", "explore", { q: "survey" }], ["Trend test (Mann-Kendall, Sen's slope)", "explore", { q: "rising" }], ["Shares inside sites or strata (Mantel-Haenszel)", "explore", { q: "relate" }], ["Blanks filled several times (multiple imputation)", "explore", { q: "regression" }], ["Regression for counts (Poisson, negative binomial)", "explore", { q: "regression" }], ["Regression for ordered steps (proportional odds)", "explore", { q: "regression" }], ["Regression that resists outliers (Huber)", "explore", { q: "regression" }], ["Rows in groups (GEE)", "explore", { q: "regression" }], ["Trend over doses or steps (Cochran-Armitage, Jonckheere-Terpstra)", "explore", { q: "steps" }], ["One control group (Dunnett)", "explore", { q: "groups" }], ["A value from before (ANCOVA)", "explore", { q: "groups" }], ["The same people at three or more times (Friedman)", "explore", { q: "groups" }], ["Small enough to ignore (equivalence, TOST)", "explore", { q: "groups" }], ["Shuffled groups (permutation test)", "explore", { q: "groups" }], ["Adjusted averages (estimated marginal means)", "explore", { q: "regression" }], ["A/B test", "explore", { q: "versions" }], ["Chance that one is larger (Bayes)", "explore", { q: "versions" }], ["Sample size and power", "explore", { q: "plan" }], ["Survival curves (Kaplan-Meier, log-rank test)", "explore", { q: "howlong" }], ["Lifetime curves (Weibull, log-normal)", "explore", { q: "howlong" }], ["Survival table for a paper", "explore", { q: "paper" }], ["Hazard ratios (Cox)", "explore", { q: "sooner" }],
  ["Feature importance and SHAP", "model", {}, "model"], ["Train a model (forest, SVM, network, stack)", "model", {}, "model"], ["Find the best model and settings (tuning, AutoML)", "model", {}, "model"], ["Your own score (costs of mistakes, formula, Python)", "model", {}, "model"], ["Forecast", "model", {}, "forecasting"], ["Survival model (Cox, boosted trees)", "model", {}, "survival"], ["Drift", "deploy", { tab: "watch" }], ["Accuracy of a model in use, alerts, outcomes", "deploy", { tab: "watch" }], ["Promote or roll back a model", "deploy", { tab: "versions" }],
];
function jump() {
  if (!app.id || document.querySelector("dialog")) return;
  const places = [
    ...(Object.keys(app.view.tables).length ? [["page", "Combine tables", app.address("data", { view: "combine" })], ["page", "Query with SQL", app.address("data", { view: "sql" })]] : []),
    ["page", "Disk space", app.address("data", { view: "space" })], ["page", "Project settings and audit log", app.address("project")], ["page", "Delete this project", app.address("project")],
    ...(Object.keys(app.view.tables).length ? FEATURES.filter(([, , , task]) => !task || (task === "model" ? ["classification", "regression", "survival"].includes(app.view.task) : app.view.task === task)).map(([name, page, query]) => ["page", name, app.place(page, query)]) : []),
    ...Object.entries(PAGES).map(([key, [label]]) => ["page", label, app.place(key)]),
    ...Object.entries(app.view.tables).flatMap(([t, info]) => [["table", t, app.address("data", { table: t })], ...[...Object.keys(info.types), ...info.derived].map((c) => ["column", `${c} in ${t}`, app.address("data", { table: t, find: c })])]),
    ...[...app.view.runs, ...app.view.patterns].map((r) => ["run", `${r.id} ${r.label}`, app.runAddress(r)]),
  ];
  const found = h("ul", { class: "files" });
  const refresh = () => {
    const wanted = box.value.toLowerCase();
    const hits = places.filter(([, name]) => name.toLowerCase().includes(wanted)).slice(0, 30);
    found.replaceChildren(...(hits.length ? hits.map(([kind, name, to]) => h("li", null, button([name, h("small", null, ` ${kind}`)], () => {
      close();
      location.hash = to;
    }))) : [h("li", null, "Nothing matches.")]));
  };
  const box = input("", { type: "search", "aria-label": "Page, table, column or run", placeholder: "Page, table, column or run", oninput: refresh, onkeydown: (e) => e.key === "Enter" && found.querySelector("button")?.click() });
  const { close } = dialog("Search", [box, found]);
  refresh();
  box.focus();
}

// ---- projects

function projectsPage() {
  const rows = app.info.projects;
  get("alerts").then((counts) => {
    for (const place of document.querySelectorAll("#main [data-project]")) if (counts[place.dataset.project]) place.textContent = `${plural(counts[place.dataset.project], "alert")}, `;
  }).catch(() => {}); // the list is of use without it
  const begin = button([icon("plus"), "New project…"], newProject, "main");
  return {
    title: "Projects",
    about: `Each project is a folder in ${app.info.workspace}. Nothing leaves this computer.`,
    actions: rows.length > 0 && begin,
    body: [app.info.slow_drive && notice("", "These projects are on a Windows drive, which is slow to read from Linux. Projects in a folder of Linux itself, such as ~/projects, open and calculate faster. Stop the app, move the folder there and start the app with the new folder."), !rows.length ? empty("Start your first project", h("p", null, "A project keeps your tables, charts, models and report together. You choose what you want to find out, then add a file. Without a file at hand, practice data shows how it works: made-up customers of a shop, some of whom leave, and their orders."), h("div", { class: "row" }, begin, button("Try it with practice data", async () => (location.hash = `#/${url((await post("practice", {})).project)}/data`))))
      : h("ul", { class: "cards" }, rows.map((p) => h("li", null,
        h("h2", null, icon("folder", 20), p.error ? p.id : h("a", { href: `#/${url(p.id)}/data` }, p.id)),
        h("p", { class: p.error ? "bad" : "" }, p.error ?? TASK_WORDS[p.task]),
        !p.error && h("small", null, h("b", { class: "bad", "data-project": p.id }), [plural(p.tables, "table"), p.created && `made ${when(p.created)}`].filter(Boolean).join(", ")))))],
  };
}
function newProject() {
  const name = input("", { required: true, maxlength: 64, placeholder: "churn 2025" });
  const task = select(Object.entries(TASK_WORDS), "analysis");
  const { close } = dialog("New project", form("Create project", async () => {
    const made = await blame(name, post("projects", { name: name.value, task: task.value }));
    close();
    location.hash = `#/${url(made.project)}/data`;
  }, field("Name", name, "Used as the folder name."), field("What do you want to do?", task, "You can change this later.")), [closer("Cancel")]);
}

async function projectPage() {
  const { machine, roots, version, workspace } = app.info;
  const [audit, assistants, stored] = await Promise.all([get(`${app.home()}/audit`), assistantSections(app), app.act("storage")]);
  const purpose = select(Object.entries(TASK_WORDS), app.view.task);
  const gpu = h("span", null, button("Check", async () => {
    gpu.textContent = "Checking…";
    const found = await get("gpu");
    gpu.textContent = `XGBoost: ${found.usable ? "the NVIDIA GPU works" : found.reason} Networks of your own: ${found.networks ?? "the NVIDIA GPU works."}`;
  }, "text"));
  const events = audit.events.toReversed().map(({ time, event, previous, ...rest }) => ({ time, event, detail: Object.entries(rest).filter(([, v]) => v != null && String(v) !== "").map(([k, v]) => `${k.replaceAll("_", " ")}: ${Array.isArray(v) ? v.join("; ") : v}`).join(", ") }));
  return {
    title: "Project settings and log",
    about: "What this project is for, how AI assistants may work in it, and a log of its main events.",
    actions: button("Rename…", () => renameProject(app)),
    body: [split([
      form("Save purpose", async () => {
        await app.act("task", { task: purpose.value });
        toast("Saved.");
        app.reload();
      }, field("What do you want to do?", purpose, app.view.task !== "analysis" && "Changing this ends the split in use, if there is one. Test rows stay locked, except when you choose to answer questions about data. Then they can be seen again, and the project remembers it.")),
      storedTables(app, stored),
      fold("This computer", facts([["Processor cores", machine.cores], ["Memory", `${machine.memory_gb} GB`], ["Limit for one job", `${machine.job_limit_gb} GB`], ["GPU", gpu], ["Ithax-ML", version]])),
      fold("Folders the app may open", table([{ key: "name", label: "Name" }, { key: "path", label: "Folder", wrap: true }], Object.entries(roots).map(([name, path]) => ({ name, path }))),
        h("p", null, `Projects are in ${workspace}. To allow another folder, start the app with `, h("code", null, "ithax-ml ui --root FOLDER"), ".")),
      deletePart(app),
    ], assistants), section("Audit log", audit.intact ? "No line was changed or removed in the middle." : null,
      h("p", null, "It lists imports, new, copied, saved and removed tables, cleaning steps and their undo, changes of name and purpose, splits, trainings, predictions for a table or a file, opened test rows, exports, registered models and their use, your own scores and code, how tables are stored, and freed disk space. It names columns, never values from your data. Statistical tests have their own list on ", h("a", { href: app.address("explore") }, "Explore"), "."),
      audit.total > audit.events.length && h("p", null, h("small", null, `The last ${num(audit.events.length)} of ${num(audit.total)} lines. All of them are in audit.jsonl in the project's folder.`)),
      !audit.intact && notice("bad", "A line in this log was changed or removed. Do not rely on it as evidence."),
      table([{ key: "time", label: "When", render: (e) => when(e.time) }, { key: "event", label: "Event" }, { key: "detail", label: "Detail", wrap: true, render: ({ detail }) => (detail.length > 300 ? fold(`${detail.slice(0, 160)}…`, detail) : detail) }], events, { label: "Audit log" }))],
  };
}

addEventListener("beforeunload", (e) => (unsaved() || unsavedQuery() || unsavedCombination() || unsavedShape() || unsavedEarlier() || unsavedGroups() || unsavedPairs() || unsavedFix() || unsavedNetwork() || unsavedWords()) && e.preventDefault());
addEventListener("hashchange", () => {
  if (/^#(token|start)=/.test(location.hash)) return location.reload(); // the address of a new start, pasted into this tab
  if (returning && location.hash === here.hash) return void (returning = false);
  returning = false;
  const open = [...document.querySelectorAll("dialog[open]")].reverse();
  if (here.hash !== location.hash && open.some((box) => !box.mayClose("What you filled in here is not saved. Do the same again to leave without it."))) {
    returning = true;
    return history.go(here.at - (history.state?.at ?? here.at + 1));
  }
  leaving = true;
  if (lies()) foldMenu();
  for (const box of open) box.close(); // it belongs to the page that is left
  if (here.hash !== location.hash) document.querySelector("#main :popover-open")?.hidePopover(); // and so does an open list
  show();
});
addEventListener("keydown", (event) => {
  if ((event.ctrlKey || event.metaKey) && !event.altKey && !event.shiftKey && event.key.toLowerCase() === "s" && document.querySelector(".savebar")) {
    event.preventDefault();
    if (!document.querySelector("dialog[open]")) document.querySelector(".savebar .main").click();
  }
  if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "k") {
    event.preventDefault();
    jump();
  }
  if ((event.ctrlKey || event.metaKey) && !event.altKey && !event.shiftKey && event.key.toLowerCase() === "b" && innerWidth >= 640 && !document.querySelector("dialog[open]")) {
    event.preventDefault();
    foldMenu();
  }
});
show();
