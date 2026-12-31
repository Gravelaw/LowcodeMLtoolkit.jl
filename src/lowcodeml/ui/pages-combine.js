// Combining tables without SQL: numbered choices on the left, and a live picture and preview on the right.
import { ApiError, button, byProject, checkbox, choice, empty, field, fold, form, goTo, h, input, jumps, notice, num, openPanel, pct, plural, problem, s, section, select, split, step, table, tell, tick, toast, withOutcome } from "./core.js";
import { bars, chart, legendOf, shares } from "./charts.js";
import { diagram } from "./diagram.js";
import { equationDialog, equationList } from "./equations.js";
import { sqlFrom } from "./pages-sql.js";
import { summaryList, summaryWords } from "./summaries.js";
import { tableNote } from "./table-notes.js";
import { openAlone, openNearly, pairedNames } from "./pages-alone.js";

/**
 * What is not chosen yet is suggested. `auto`: the match was suggested, not chosen, and `before`: it is that of the last
 * combination of these tables. `idea`: the last suggestion and the
 * share of rows that it matched on both sides. Neither is part of the recipe.
 */
const TIME = { known_by: null, dated: null, until: null, same_day: false, back: null, back_of: null, delay: null, age: true, rows_back: null };
const LATER = { on: null, repeats: null, measures: null, columns: null, fill: null, loose: false, same: null, order: null, own: null, auto: false, before: false, ...TIME };
const LINK = { to: null, keep: "all", ...LATER };
const WEAK = 0.5; // a chosen match is much weaker when it finds less than half of what the suggested one finds
const ALIKE = 0.7; // as in combine.py: tables of one kind share this part of their columns
/** Also reads a combination that was saved when it could have only one link. */
const linksOf = ({ how, base, tables, links, alike, ...link }) => (how === "rows" ? [] : links ?? [{ to: null, ...link, tables }]).map((l) => ({ ...LINK, ...l }));
/** Rows that belong together in time. `before` is a summary, but only of the time before each row. */
const byTime = (l) => ["latest", "nearest", "period"].includes(l.repeats) || Boolean(l.known_by);
/** Whether a table is linked: by columns with the same values, or by the time alone. */
const tied = (l) => Boolean(l?.on && (l.on.length || byTime(l)));
/** "8 hours" as it is, and 30 as a number. */
const span = (text) => (text.trim() === "" ? null : Number.isFinite(Number(text)) ? Number(text) : text.trim());
const SAMPLE = { how: "first", rows: 100, seed: 0, column: null, values: [] }, FEWEST = 100, MOST = 10000, PAGE = 100;
// What was chosen stays while the app is open, also when the page is drawn anew.
const drafts = byProject(new Map());
/** Whether closing the tab would lose a combination that somebody began. */
export const unsavedCombination = () => [...drafts.values()].some((one) => one.touched && (one.how === "rows" ? one.tables : one.links).length > 0);

const plainNumber = (v) => (v == null ? h("i", null, "blank") : Number.isInteger(v) ? String(v) : num(v)); // ids and years are not amounts
const joined = (names) => (names.length < 2 ? names.join("") : `${names.slice(0, -1).join(", ")} and ${names.at(-1)}`);

/** Many rows, a page at a time, because a browser is slow with thousands of them at once. */
function pages(columns, rows, label) {
  const box = h("div"), from = (at) => {
    const last = Math.min(at + PAGE, rows.length);
    box.replaceChildren(table(columns, rows.slice(at, last), { label }), ...(rows.length > PAGE ? [h("div", { class: "row" },
      button("Back", () => from(at - PAGE), "", { "aria-disabled": at === 0 && "true" }), h("span", { role: "status" }, `Rows ${num(at + 1)} to ${num(last)} of ${num(rows.length)}`), button("Next", () => from(last), "", { "aria-disabled": last === rows.length && "true" }))] : []));
  };
  from(0);
  return box;
}

/** The five things this page can do, with a small picture of each. */
export const wants = (now, onchange) => h("fieldset", { class: "pictured", "aria-label": "What do you want?" },
  [["columns", "Add columns from other tables", "More facts about the same people or things"], ["earlier", "Add columns from earlier rows", "The last value of the same patient or shop"], ["rows", "Put tables under each other", "More rows, such as a file per year"],
    ["groups", "Summarize one table", "One row for each machine, hour or age group"], ["reshape", "Turn columns into rows, or back", "One table, such as visit_1 to visit_40"]].map(([how, label, hint]) =>
    h("label", { class: "pick" }, h("input", { type: "radio", name: "how", checked: now === how, onchange: () => onchange(how) }), h("b", null, label), " ", h("small", null, hint), picture(how))));

/** Two small tables and what becomes of them. */
function picture(how) {
  const block = (x, y, width, height, tone) => s("rect", { x, y, width, height, rx: 2, fill: `var(${tone})` });
  const lines = (x, y, rows, tone, width = 24) => Array.from({ length: rows }, (_, i) => block(x, y + i * 7, width, 5, tone));
  return s("svg", { viewBox: "0 0 120 40", width: 120, height: 40, "aria-hidden": "true" },
    how === "columns" ? [lines(0, 7, 4, "--c1"), lines(30, 7, 4, "--c2"), lines(70, 7, 4, "--c1"), lines(95, 7, 4, "--c2")]
      : how === "earlier" ? [lines(0, 7, 4, "--c1", 40), lines(70, 7, 4, "--c1", 28), Array.from({ length: 3 }, (_, i) => block(101, 14 + i * 7, 18, 5, "--c2"))]
      : how === "groups" ? [lines(0, 0, 3, "--c1", 40), lines(0, 21, 3, "--c2", 40), block(70, 7, 28, 5, "--c1"), block(101, 7, 18, 5, "--c3"), block(70, 28, 28, 5, "--c2"), block(101, 28, 18, 5, "--c3")]
      : how === "reshape" ? [["--c1", "--c2", "--c3"].map((tone, i) => lines(i * 18, 14, 2, tone, 15)), ["--c1", "--c2", "--c3"].map((tone, i) => lines(83, i * 14, 2, tone))]
      : [lines(0, 0, 2, "--c1"), lines(0, 24, 2, "--c2"), lines(83, 7, 2, "--c1"), lines(83, 21, 2, "--c2")],
    s("path", { d: "M58,20h6m-3,-3l3,3l-3,3", stroke: "var(--soft)", fill: "none", "stroke-width": 1.5 }));
}

export function combinePage(app) {
  const { tables } = app.view, names = Object.keys(tables);
  if (names.length < 2) return empty("One more table is needed", h("p", null, "This needs two tables. Press “Add data…” in the menu, where you can add several files at once, then come back."),
    h("p", null, h("a", { href: app.address("data", { view: "combine", how: "reshape", table: names[0] }) }, "Turn columns into rows, or back"), ", ", h("a", { href: app.address("data", { view: "combine", how: "groups", table: names[0] }) }, "Summarize one table"), " and ", h("a", { href: app.address("data", { view: "combine", how: "earlier", table: names[0] }) }, "Add columns from earlier rows"), " need only one."));
  const from = tables[app.query.from]?.options.combine ? app.query.from : null;
  if (from && tables[from].options.combine.links?.some((l) => l.tables.includes(tables[from].options.combine.base))) return empty("This table was combined on the command line or in Python", h("p", null, `${from} takes columns from its own earlier rows and from other tables at once. This page can do only one of the two at a time, so change it where it was made.`), h("p", null, h("a", { href: app.address("data", { table: from }) }, `Back to ${from}`)));
  const under = (app.query.under ?? "").split(",").filter((n) => tables[n]); // files that were just added together
  const key = JSON.stringify([app.id, from, under]);
  const inUse = (one) => (one.how === "rows" ? one.tables : [one.base, ...one.links.flatMap((l) => l.tables)]);
  let state = drafts.get(key);
  if (!state || inUse(state).some((n) => !tables[n])) {
    const base = names.includes(app.query.table) ? app.query.table : names[0];
    const links = names.length === 2 ? [{ ...LINK, tables: names.filter((n) => n !== base) }] : [];
    const fresh = { how: "columns", base, tables: [], equations: [], links, sample: SAMPLE, picked: 0 };
    state = under.length > 1 || app.query.how === "rows" ? { ...fresh, how: "rows", tables: under, links: [] } : fresh;
    const made = from && tables[from].options.combine;
    if (made) state = { ...fresh, how: made.how, base: made.base ?? base, tables: made.how === "rows" ? made.tables : [], links: linksOf(made), equations: made.equations ?? [], rename: made.rename, read: made.read };
    if (inUse(state).some((n) => !tables[n])) state = { ...fresh, links: [] };
    drafts.set(key, state);
  } else if (!from && app.query.table && tables[app.query.table] && state.base !== app.query.table && !state.links.length) state.base = app.query.table;

  const pick = h("div", { class: "form" }), match = h("div", { class: "part" }), wanting = h("span"), using = h("span"), between = h("span"), status = h("div", { role: "status", class: "working" }), answer = h("div", { class: "says" }), drawing = h("div"), lead = h("div", { class: "form" }), adding = h("div", { class: "says" }), trying = h("div"), first = h("div", { class: "says" }), keepAs = h("div", { class: "stay" });
  const guide = jumps([["Diagram", drawing], ["What matches", answer], ["New columns", adding], ["The result", first]]);
  /** What the folded steps say, and which parts of the answer there are to go to. */
  const sum = () => {
    wanting.textContent = state.how === "rows" ? "Put tables under each other" : "Add columns from other tables";
    using.textContent = complete() ? (state.how === "rows" ? joined(state.tables) : `${state.base} with ${joined(state.links.flatMap((l) => l.tables))}`) : "Not chosen yet";
    between.textContent = plural(1 + state.links.flatMap((l) => l.tables).length, "table");
    [drawing, answer, adding, first].forEach((part, i) => (guide.children[i].hidden = !part.children.length));
    guide.hidden = !first.children.length;
  };
  const complete = () => (state.how === "rows" ? state.tables.length > 1 : state.links.length > 0);
  const columnsOf = (name) => [...Object.keys(tables[name].types), ...tables[name].derived].map((c) => c.toLowerCase()).sort().join("\n");

  const own = (name) => [...Object.keys(tables[name].types), ...tables[name].derived];
  /** What was said about columns of tables that are still there. */
  const under_ = () => {
    const rename = Object.fromEntries(Object.entries(state.rename ?? {}).filter(([n, names]) => state.tables.includes(n) && Object.keys(names).length));
    return { ...(Object.keys(rename).length && { rename }), ...(Object.keys(state.read ?? {}).length && { read: state.read }) };
  };
  const recipe = () => ({ ...(state.how === "rows" ? { how: "rows", tables: state.tables, ...under_() } : { base: state.base, links: state.links.map(({ auto, before, idea, ...link }) => link) }), equations: state.equations });
  /** The link whose settings are shown, and what is known about it. */
  const chosen = () => state.links[state.picked], facts = () => found?.links?.[state.picked];
  /** What hangs on each table, so that a change can be seen. */
  function passed() {
    const behind = (l) => state.links.filter((x) => x !== l && tied(x) && l.tables.includes(x.to)).map((x) => [x.tables, x.on, x.keep, x.repeats, x.measures, x.columns, x.known_by, x.age, behind(x)]);
    return new Map(state.links.map((l) => [l.tables[0], JSON.stringify(behind(l))]));
  }
  const holder = (name) => state.links.find((l) => l.tables.includes(name));

  /** The rows to show. Until a value is typed, these are the first ones. */
  const wanted = () => {
    const { how, rows, seed, column, values } = state.sample;
    return how !== "chosen" ? { how, rows, seed } : values.length ? { how, rows, column, values } : { how: "first", rows };
  };

  // ---- asking for the result, again after every change

  let anew = false; // the settings of the match depend on the next answer
  let asked = 0, timer = null, stop = null, found = null, failed = false, typed = null;
  let known = new Map(); // what the last answer said about each added table, which stays in sight until the next one
  const opened = new Set(); // the tables whose note is open
  /** `all`: the tables or the match changed, so the choices below them are suggested again. */
  function change(update, all = false) {
    const before = passed();
    Object.assign(state, update, { touched: true });
    // The choices of a table can name columns that another one passes on to it. They change together.
    const now = passed();
    state.links = state.links.map((l) => ((l.measures || l.columns) && before.get(l.tables[0]) !== now.get(l.tables[0]) ? { ...l, renew: true } : l));
    state.picked = Math.max(0, Math.min(state.picked, state.links.length - 1));
    if (all) {
      found = null;
      drawMatch();
      adding.replaceChildren();
      trying.replaceChildren();
    }
    look(all ? 150 : 500);
    drawDiagram();
  }
  /** Change the link that is shown. */
  const relink = (update, all = false) => change({ links: state.links.with(state.picked, { ...chosen(), ...update }) }, all);
  /** Reports on a job, and cancels it when something newer was asked for. */
  const saying = (mine) => (text, cancel) => {
    if (mine !== asked) return cancel?.();
    stop = cancel;
    status.replaceChildren(...(text ? [h("p", { class: "stage" }, `${text}…`)] : []));
  };
  function look(wait = 0) {
    const mine = ++asked;
    clearTimeout(timer);
    stop?.();
    stop = null;
    found = null;
    failed = false;
    saving(true);
    sum();
    if (!complete()) {
      status.replaceChildren();
      first.replaceChildren();
      trying.replaceChildren();
      for (const node of [answer, first]) node.style.opacity = 1;
      answer.replaceChildren(empty(state.how === "rows" ? "Which tables belong under each other?" : "Which table has the other columns?", h("p", null, state.how === "rows" ? "Tick the tables that hold the same kind of rows, such as one file per year." : `Tick the tables whose columns you want to add to ${state.base}. You will see the result here before anything is saved.`)));
      return;
    }
    for (const node of [lead, answer, first]) node.style.opacity = 0.45;
    timer = setTimeout(async () => {
      const say = saying(mine);
      say("Working out the result");
      try {
        const result = await app.run("combine", { ...recipe(), sample: wanted() }, "Combine tables", { say, always: true });
        if (mine !== asked) return;
        if (!result) return;
        found = result;
        const guessed = state.links.some((l) => !l.on || (l.on.length && !l.repeats));
        if (state.how === "columns") state.links = linksOf(result.recipe).map((l, i) => {
          const auto = result.links[i].suggested || state.links[i].auto;
          return { ...l, auto, before: result.links[i].before || (auto && state.links[i].before), idea: auto && result.links[i].linked ? { to: l.to, on: l.on, shares: sharesOf(result.links[i]) } : state.links[i].idea };
        });
        known = new Map(result.links?.map((info, i) => [state.links[i].tables.join(), { link: state.links[i], info, notes: result.notes.filter((n) => n.of === i) }]));
        if (guessed || anew || !match.querySelector("select")) drawMatch();
        anew = false;
        if (guessed || !adding.children.length) drawAdding();
        drawDiagram();
        if (!result.ready) trying.replaceChildren();
        else if (!trying.children.length) drawTrying();
        answer.replaceChildren(...shown().flat());
        first.replaceChildren(...preview());
        tell((state.how === "rows" ? answer : lead).querySelector(".lead")?.textContent ?? "The answer is ready.");
      } catch (error) {
        if (mine !== asked) return;
        tell(error.message);
        failed = true;
        known = new Map();
        drawDiagram();
        // A column that was chosen here is gone, for example because the step that made it was undone.
        const again = error.code === "column_missing" && state.how === "columns" && button("Suggest the columns again", () => change({ links: state.links.map((l) => ({ ...l, ...LATER })) }, true));
        const mine_ = error.code === "own_summary" && error.details[0]?.own; // one that somebody wrote does not work any more
        if (mine_) return void answer.replaceChildren(problem(error), h("div", { class: "row" }, button("Change it", () => {
          if (list) return list.change(mine_);
          reopen = state.links.flatMap((l) => l.own ?? []).find((o) => o.name === mine_);
          return leaveOut(mine_);
        }), button(`Leave out ${mine_}`, () => leaveOut(mine_))));
        const [unfit] = error.code === "summary" ? error.details : []; // one from the list does not fit the column any more
        if (unfit) return void answer.replaceChildren(problem(error), button(`Leave out ${summaryWords(unfit.measure)} of ${unfit.column}`, () => leaveOut(unfit.measure, unfit.column)));
        answer.replaceChildren(problem(error), ...(again ? [h("p", null, "The table changed after you made these choices. Your tables stay ticked. What to match on and what to add is suggested anew. ", again)] : []));
        first.replaceChildren();
        lead.replaceChildren();
      } finally {
        if (mine === asked) {
          stop = null;
          status.replaceChildren();
          for (const node of [lead, answer, first]) node.style.opacity = 1;
          saving();
          sum();
        }
      }
    }, wait);
  }

  const sharesOf = ({ left, right }) => [left, right].map((side) => side.matched / Math.max(side.rows, 1));
  /** A match that somebody chose and that finds far fewer rows than the suggested one, as a note with the way back. */
  function weaker(l, info) {
    const { idea } = l;
    if (l.auto || !idea || !info?.linked || JSON.stringify([l.to, l.on]) === JSON.stringify([idea.to, idea.on])) return [];
    const now = sharesOf(info), side = [1, 0].find((n) => now[n] < WEAK * idea.shares[n]);
    if (side === undefined) return [];
    const table = [info.left, info.right][side].table, pair = (on) => joined(on.map(([a, b]) => `${a} = ${b}`));
    return [{ weight: 3, do: "suggested", short: "The suggested match finds more rows", then: `${pct(idea.shares[side], 0)} of the rows of ${table}, not ${pct(now[side], 0)}.`,
      text: `${pair(l.on)} finds a match for ${pct(now[side], 0)} of the rows of ${table}. The suggested ${pair(idea.on)} finds one for ${pct(idea.shares[side], 0)}.` }];
  }

  /** The same combination for other rows. Nothing is counted again, so this is quicker than `look`. */
  async function again() {
    if (!found?.ready) return look(150);
    const mine = ++asked, now = found;
    clearTimeout(timer);
    stop?.();
    first.style.opacity = 0.45;
    const say = saying(mine);
    say("Working out the sample");
    try {
      const result = await app.run("combine_sample", { ...recipe(), sample: wanted() }, "Show other rows", { say, always: true });
      if (mine !== asked || !result) return;
      Object.assign(now, { preview: result, equations: result.equations });
      first.replaceChildren(...preview());
    } catch (error) {
      if (mine === asked) first.replaceChildren(problem(error));
    } finally {
      if (mine === asked) {
        stop = null;
        status.replaceChildren();
        first.style.opacity = 1;
      }
    }
  }

  // ---- left: the choices

  const radios = (name, value, options, onchange) => h("fieldset", { "aria-label": name }, options.map(([k, label]) => tick(label, h("input", { type: "radio", name, checked: k === value, onchange: () => onchange(k) }))));

  /** Whether two tables hold the same kind of rows, such as a file per year. */
  function alike(a, b) {
    const [x, y] = [a, b].map((n) => new Set(own(n).map((c) => c.toLowerCase())));
    return [...x].filter((c) => y.has(c)).length >= ALIKE * Math.max(x.size, y.size);
  }
  function add(name) {
    const at = state.links.findIndex((l) => alike(l.tables[0], name));
    board.show(at < 0 ? name : state.links[at].tables[0]);
    if (at < 0) return change({ links: [...state.links, { ...LINK, tables: [name] }], picked: state.links.length }, true);
    // What was chosen for one year still holds when another year is added, except that a match can now have several rows.
    const link = state.links[at];
    change({ links: state.links.with(at, { ...link, tables: names.filter((n) => n === name || link.tables.includes(n)), repeats: link.repeats === "each" ? null : link.repeats }), picked: at }, true);
  }
  function remove(name) {
    const links = state.links.map((l) => ({ ...l, tables: l.tables.filter((n) => n !== name) })).filter((l) => l.tables.length);
    const there = (n) => n === state.base || links.some((l) => l.tables.includes(n));
    // A column can be gone with its table, so the choices that name columns are suggested again.
    change({ links: links.map((l) => {
      const old = holder(l.tables[0]);
      if (l.to === name && !there(name)) return { ...l, ...LATER, to: holder(name).tables.find((n) => n !== name) ?? null };
      return old.tables.length === l.tables.length ? l : { ...l, ...LATER };
    }) }, true);
  }

  function drawPick() {
    const wide = state.how === "columns", others = names.filter((n) => n !== from && (!wide || n !== state.base));
    const used = wide ? state.links.flatMap((l) => l.tables) : state.tables;
    const group = wide ? chosen()?.tables ?? [] : state.tables;
    const same = group.length ? others.filter((n) => !used.includes(n) && columnsOf(n) === columnsOf(group[0])) : [];
    const toggle = (list, on) => {
      if (wide) for (const n of list) on ? add(n) : remove(n);
      else change({ tables: others.filter((n) => (list.includes(n) ? on : used.includes(n))) }, true);
      drawPick();
    };
    const stacked = state.links.filter((l) => l.tables.length > 1);
    pick.replaceChildren(...[
      wide && field("Start from", select(names.filter((n) => n !== from), state.base, (base) => {
        const rest = state.links.map((l) => l.tables.filter((n) => n !== base)).filter((list) => list.length);
        change({ base, links: rest.map((list) => ({ ...LINK, tables: list })), sample: { ...state.sample, column: null, values: [] } }, true);
        drawPick();
      }), "Its rows are the rows of the result."),
      h("fieldset", null, h("legend", null, wide ? "Add columns from" : "Put under each other"),
        h("div", { class: "choices" }, others.map((n) => tick([n, h("small", null, ` ${plural(tables[n].rows, "row")}`)], checkbox(used.includes(n), { onchange: (e) => toggle([n], e.target.checked) }))))),
      same.length > 0 && h("div", { class: "form" }, h("small", null, `${joined(same)} ${same.length === 1 ? "has" : "have"} the same columns as ${group[0]}.`), button(`Use ${same.length === 1 ? "it" : "them"} too`, () => toggle(same, true), "text")),
      ...(wide ? stacked : []).map((l) => h("div", { class: "form" }, h("small", null, `${joined(l.tables)} hold the same kind of rows, so they are put under each other first.`), button("Add them separately", () => {
        change({ links: state.links.flatMap((x) => (x === l ? l.tables.map((n) => ({ ...LINK, to: l.to, tables: [n] })) : [x])) }, true);
        drawPick();
      }, "text"))),
    ].filter(Boolean));
  }

  /** The table or group with this name in the diagram. */
  const boxOf = (name) => (name == null || name === state.base ? state.base : holder(name)?.tables[0]);
  /** Whether `name` gets its place in the diagram through `other`. */
  function below(name, other) {
    for (let at = name, steps = 0; at !== state.base && steps <= state.links.length; steps++) {
      const link = holder(at);
      if (!tied(link)) return false;
      at = boxOf(link.to);
      if (at === other) return true;
    }
    return false;
  }
  /** A line between two columns. The table farther from the start gives its columns to the nearer one. */
  function link(a, columnA, b, columnB) {
    const linked = (n) => n === state.base || tied(holder(n));
    /** How far a table is from the start. One without a line is the farthest. */
    const steps = (n, seen = 0) => (n === state.base ? 0 : !linked(n) || seen > state.links.length ? Infinity : 1 + steps(boxOf(holder(n).to), seen + 1));
    const beside = (n, other) => n !== state.base && linked(n) && boxOf(holder(n).to) === other;
    // Whether b gives its columns to a. Tables that are linked already keep their direction, otherwise the far one moves.
    const hangs = beside(b, a) || (!beside(a, b) && b !== state.base && (a === state.base || steps(b) > steps(a)));
    const [near, far, pair] = hangs ? [a, b, [columnA, columnB]] : [b, a, [columnB, columnA]];
    const at = state.links.indexOf(holder(far)), old = state.links[at];
    // A second line narrows the match down. A line at a column that has one, or beside a suggested one, replaces it.
    const more = old.on?.length && !old.auto && boxOf(old.to) === near && !old.on.some(([x, y]) => x === pair[0] || y === pair[1]);
    change({ links: state.links.with(at, { ...old, ...LATER, loose: old.loose, to: near, on: more ? [...old.on, pair] : [pair] }), picked: at }, true);
    drawPick();
  }
  /** Show the settings of another added table. */
  function show(name) {
    if (!holder(name)) return; // taken away a moment ago
    state.picked = state.links.indexOf(holder(name));
    drawPick();
    drawMatch();
    drawAdding();
    drawDiagram();
  }
  /** How many columns a table adds. */
  const adds = (l, info) => {
    if (l.repeats === "summary") return (info.picked ? 0 : 1) + Object.values(l.measures ?? {}).flat().reduce((n, m) => n + (m === "rows_back" ? l.rows_back : 1), 0) + (l.rows_back && l.age && !info.picked ? l.rows_back : 0);
    return (l.columns ?? Object.keys(info.options.right).filter((c) => !l.on.some(([, b]) => b === c))).length + (byTime(l) && l.age && !info.picked ? 1 : 0);
  };
  /** Lead to the step of the left panel where the rows, or the columns to match on, of a table are chosen. */
  function toMatch(name, where) {
    show(name);
    openPanel();
    match.querySelector('.folder[aria-expanded="false"]')?.click();
    const part = match.querySelector(where) ?? match, control = part.querySelector("input:checked") ?? part.querySelector("select, input");
    part.scrollIntoView({ block: "center" });
    control?.focus({ preventScroll: true });
  }
  /** The button that helps with a note. */
  function help(l, info, note) {
    const name = l.tables[0], title = joined(l.tables), i = state.links.indexOf(l), at = (words) => ({ "aria-label": `${words}: ${title}` });
    const go = (words, act) => button(words, act, "text", at(words));
    if (note.do === "rows") return go("Choose which row counts", () => toMatch(name, ".rows-that-count"));
    if (note.do === "match") return go("Choose what to match on", () => toMatch(name, ".pairs"));
    if (note.do === "summaries") return go("Choose the summaries", () => (show(name), goTo(adding)));
    if (note.do === "clean") return h("a", { href: app.address("data", { table: name, view: "clean" }) }, `Clean ${name}`);
    if (note.do === "loose") return go("Match them too", () => {
      change({ links: state.links.with(i, { ...l, loose: true }) });
      match.replaceChildren();
    });
    if (note.do === "old" && l.back == null && info.time?.gaps?.suggest != null) return go(`Use ${info.time.gaps.suggest}`, () => {
      anew = true;
      change({ links: state.links.with(i, { ...l, back: info.time.gaps.suggest }), picked: i });
    });
    return note.do === "suggested" && go("Use the suggested match", () => {
      change({ links: state.links.with(i, { ...l, ...LATER, loose: l.loose, to: l.idea.to, on: l.idea.on, auto: true }), picked: i }, true);
      drawPick();
    });
  }
  /** Everything about an added table: all notes in full, the chart, examples and what to do with the rows left over. */
  function details(l, info, notes) {
    const said = notes.map((n) => h("li", null, n.text, " ", help(l, info, n)));
    return [said.length > 0 && h("ul", { class: "notes" }, said), info.linked && state.links.length > 1 && h("p", null, info.sentence), info.linked && matches(l, info)].flat().filter(Boolean);
  }
  const made = new WeakMap(); // the opened details of an answer, so that a chart is not drawn again for every click
  function noteOf(l) {
    const { info, notes = [], link = l } = known.get(l.tables.join()) ?? {}, name = l.tables[0], all = info ? [...weaker(link, info), ...notes] : [];
    const look = () => {
      if (!found) return h("p", null, "Working out the result…");
      if (!made.has(info)) made.set(info, h("div", { class: "form" }, details(l, info, all)));
      return made.get(info);
    };
    return tableNote({ name, title: joined(l.tables), link, info, notes: all, adds: info?.linked ? adds(link, info) : 0, beside: boxOf(link.to) !== state.base && link.to, picked: chosen() === l, waiting: !found && !failed, open: opened.has(name),
      pick: () => show(name), help: (n) => help(l, info, n), details: look, turn: () => {
        opened.has(name) ? opened.delete(name) : opened.add(name);
        show(name);
      } });
  }
  const board = diagram({
    pick: show,
    link,
    unlink(name, at) {
      const i = state.links.indexOf(holder(name)), old = state.links[i];
      change({ links: state.links.with(i, { ...old, ...LATER, loose: old.loose, on: old.on.toSpliced(at, 1) }), picked: i }, true);
    },
  });
  function drawDiagram() {
    if (state.how === "rows" || !complete()) return drawing.replaceChildren();
    if (!drawing.children.length) drawing.append(section({ title: "How the tables belong together", brief: between }, null, lead, board.node));
    if (found) {
      const look = state.links.filter((l) => [...known.get(l.tables.join()).notes, ...weaker(l, known.get(l.tables.join()).info)].some((n) => n.weight > 1)).length;
      lead.replaceChildren(h("p", { class: "lead" }, found.sentence, look > 0 && ` ${plural(look, "table")} ${look === 1 ? "needs" : "need"} a look.`), ...found.notes.filter((n) => n.of == null).map((n) => notice("warn", n.text)));
    }
    board.draw({
      boxes: [{ key: state.base, title: state.base, rows: tables[state.base].rows, columns: own(state.base) }, ...state.links.map((l) => ({
        key: l.tables[0], title: joined(l.tables), rows: l.tables.reduce((sum, n) => sum + tables[n].rows, 0), columns: [...new Set(l.tables.flatMap(own))],
      }))],
      links: state.links.map((l, i) => ({ key: l.tables[0], to: boxOf(l.to), pairs: l.on?.length ? l.on : tied(l) && l.known_by ? [[l.known_by, l.dated]] : [], bad: found?.links?.[i]?.left?.matched === 0, note: noteOf(l), waiting: !found })),
      picked: chosen()?.tables[0],
    });
  }

  function drawMatch() {
    if (state.how === "rows") return match.replaceChildren();
    const info = facts(), now = chosen();
    if (!info) return match.replaceChildren(step(3, "Match rows"), h("small", null, "The columns that belong together are suggested once you tick a table."));
    const near = boxOf(now.to), far = info.other, left = info.options.left, right = Object.fromEntries(info.own.map((c) => [c, info.options.right[c]]));
    const pairs = now.on?.length ? now.on : [["", ""]];
    const drawn = (on) => {
      const full = on.filter(([a, b]) => a && b);
      hint.textContent = `Left: ${near}. Right: ${far}.`;
      if (full.length) {
        relink({ ...LATER, loose: now.loose, to: near, on: full });
        adding.replaceChildren();
      }
      pairsBox.replaceChildren(...rows(on));
    };
    const rows = (on) => [on.map(([a, b], i) => h("div", { class: "match" },
      select([["", "Choose…"], ...Object.keys(left)], a, (v) => drawn(on.with(i, [v, b || (v in right ? v : "")])), { "aria-label": `Column of ${near}, match ${i + 1}` }), h("span", null, "="),
      select([["", "Choose…"], ...Object.keys(right)], b, (v) => drawn(on.with(i, [a || (v in left ? v : ""), v])), { "aria-label": `Column of ${far}, match ${i + 1}` }),
      on.length > 1 && button("Remove", () => drawn(on.toSpliced(i, 1)), "text", { "aria-label": `Remove match ${i + 1}` }))),
    button("+ Also match on…", () => pairsBox.replaceChildren(...rows([...on, ["", ""]]).flat()), "text")].flat();
    const pairsBox = h("div", { class: "form pairs" }, rows(pairs));
    const text = pairs.some(([a, b]) => left[a] === "text" && right[b] === "text");
    const [mine, theirs] = info.moments, timed = mine.length > 0 && theirs.length > 0, alone = now.on?.length === 0 && byTime(now);
    const hint = h("small", null, `Left: ${near}. Right: ${far}. ${info.linked && now.auto ? (now.before ? "As in the last combination of these tables." : "Suggested, because the names and values fit. Change it if it is wrong.") : ""}`);
    const nears = [state.base, ...state.links.filter((l) => l !== now && tied(l) && !below(l.tables[0], now.tables[0])).map((l) => l.tables[0])];
    const parts = [...[step(3, "Match rows where", now.on?.length ? now.on.map(([a, b]) => (a === b ? a : `${a} = ${b}`)).join(", ") : alone ? "The time" : "Not chosen yet"),
      state.links.length > 1 && field("Table to link", select(state.links.map((l) => [l.tables[0], joined(l.tables)]), now.tables[0], show)),
      nears.length > 1 && field("Link it to", select(nears, near, (to) => relink({ ...LATER, loose: now.loose, to }, true))),
      ...(alone ? [] : [hint, pairsBox]),
      (timed || alone) && tick("They only share the time", checkbox(alone, { onchange: (e) => relink({ ...LATER, loose: now.loose, to: near, ...(e.target.checked && { on: [], repeats: "latest" }) }, true) })),
      text && tick("Ignore capitals and spaces", checkbox(now.loose, { onchange: (e) => relink({ loose: e.target.checked }) })),
      now.same && pairedNames(now.same, pair)].filter(Boolean)];
    if (info.linked && (info.left.matched || byTime(now))) {
      const keys = joined(pairs.map(([a]) => a)), several = info.right.most > 1, same = alone ? "" : ` with the same ${keys}`;
      const every = several ? ["each", "Keep them all", `Rows of ${near} are repeated.`] : ["each", `The one row${same}`, "On all rows, also on those before it was known."];
      const ways = [["summary", several ? "Summarize them" : "A summary", "No row is repeated."], every];
      if (timed) ways.unshift(["latest", "The last one known by then", "For results that come now and then: a lab test, a visit."], ["before", "A summary of the time before", "For a log beside results: the average of the last 8 hours."]);
      if (timed) ways.push(["nearest", "The nearest in time", "Looks ahead too. To describe, not to predict."]);
      if (timed && theirs.length > 1) ways.push(["period", "The period around the row", "For a batch, a shift or a treatment, with a start and an end."]);
      const way = now.repeats === "summary" && now.known_by ? "before" : now.repeats, offered = alone ? ways.filter(([k]) => !["each", "summary"].includes(k)) : ways;
      const end = theirs.find((c) => /end|until|stop/i.test(c)) ?? theirs.at(-1);
      const to = (key) => {
        adding.replaceChildren();
        anew = true;
        relink({ ...TIME, repeats: key === "before" ? "summary" : key, measures: null, columns: null, fill: null, ...(key === "before" && { known_by: now.known_by ?? mine[0], dated: now.dated ?? theirs[0] }), ...(key === "period" && { dated: theirs.find((c) => c !== end), until: end }) });
      };
      const title = "Which rows count";
      if (timed) parts.push(h("div", { class: "more-on-match rows-that-count" }, choice(title, offered, way, to).node, byTime(now) && timing(info, now, near, far)));
      else if (several) parts.push(h("div", { class: "more-on-match rows-that-count" }, h("h3", null, "Several rows for one match"), h("small", null, `One ${keys} has up to ${num(info.right.most)} rows in ${far}.`),
        radios("Several rows for one match", now.repeats, [["summary", "Summarize them. No row is repeated."], ["each", `Keep them all. Rows of ${near} are repeated.`]], to)));
      if (now.repeats === "summary") parts.push(button("Choose what to calculate", () => goTo(adding), "text"));
      parts.push(h("div", { class: "more-on-match" }, h("h3", null, `Rows of ${near} without a match`),
        radios("Rows without a match", now.keep, [["all", "Keep them, with blanks"], ["matching", "Leave them out"]], (keep) => relink({ keep }))));
    }
    match.replaceChildren(...parts);
  }

  /** What says when, how old a value may be, and how much later than its moment it was known. */
  function timing(info, now, near, far) {
    const [mine, theirs] = info.moments, before = now.repeats === "summary", period = now.repeats === "period", facts = info.time;
    const set = (update) => {
      anew = true;
      relink(update);
    };
    const own = (list, at) => (list.includes(at) || !at ? list : [at, ...list]); // a number that counts up
    const when = (key, list, label, hint) => field(label, select(own(list, now[key]), now[key], (v) => set({ [key]: v })), hint);
    const long = (key, label, hint, placeholder) => field(label, input(now[key] ?? "", { placeholder, onchange: (e) => set({ [key]: span(e.target.value) }) }), hint);
    const gaps = facts?.gaps, usual = gaps && now.back == null && !period && (before || now.repeats === "latest") ? gaps.suggest : null;
    const limits = Object.entries(now.back_of ?? {}), rest = Object.keys(info.options.right).filter((c) => !(c in (now.back_of ?? {})) && ![now.dated, ...now.on.map(([, b]) => b)].includes(c));
    const limit = (c, v) => {
      const { [c]: _, ...others } = now.back_of ?? {};
      set({ back_of: v == null ? (Object.keys(others).length ? others : null) : { ...others, [c]: v } });
    };
    return h("div", { class: "form" },
      when("known_by", mine, `When, in ${near}`),
      when("dated", theirs, period ? `Start, in ${far}` : `When, in ${far}`, before || period ? null : "When the result was there, not when the sample was taken."),
      period && when("until", theirs, `End, in ${far}`, "A blank means that it still goes on."),
      !period && long("back", before ? "How much time before" : now.repeats === "nearest" ? "At most this far away" : "At most this old", gaps && `Two rows of ${before ? near : far} are usually ${gaps.words[0]} apart.`, before ? "everything before" : "no limit"),
      usual != null && button(`Use ${usual}`, () => set({ back: usual }), "text"),
      ["latest", "summary"].includes(now.repeats) && fold("More about the time",
        long("delay", "Known this much later", `Such as 2 hours, if ${now.dated} says when a sample was taken.`, "at once"),
        (before || facts?.by_day) && tick(facts?.by_day ? "The same day counts too" : "The same moment counts too", checkbox(now.same_day, { onchange: (e) => set({ same_day: e.target.checked }) })),
        !before && h("div", { class: "form" }, h("small", null, "A limit for one column, where values stay true for longer or shorter:"),
          limits.map(([c, v]) => field(c, input(v, { onchange: (e) => limit(c, span(e.target.value)) }), facts?.gaps_of?.[c] && `Usually ${facts.gaps_of[c].words[0]} apart.`)),
          rest.length > 0 && select([["", "Add a column…"], ...rest], "", (c) => c && limit(c, facts?.gaps_of?.[c]?.suggest ?? now.back ?? usual ?? (facts?.dates ? "1 day" : 1)), { "aria-label": "Add a limit for a column" }))),
      !before && !info.picked && tick("Add a column with its age", checkbox(now.age, { onchange: (e) => relink({ age: e.target.checked }) })));
  }

  /** `working`: a new result is on its way. */
  function saving(working = false) {
    const number = h("span", { class: "number", "aria-hidden": "true" }, state.how === "rows" ? "3" : "4");
    // While the result is worked out again, a name that is being typed stays, but it cannot be saved yet.
    if (working && keepAs.querySelector("form") && complete()) return void (keepAs.querySelector("button.main").disabled = true);
    if (!found?.ready) return keepAs.replaceChildren(h("div", { class: "save-as" }, number, h("small", null, "Save: possible as soon as there is a result.")));
    const name = input(typed ?? from ?? suggestion(), { maxlength: 64, required: true, oninput: () => {
      typed = name.value;
      words();
    } });
    const hint = h("small");
    const caret = keepAs.contains(document.activeElement) && document.activeElement.tagName === "INPUT" ? document.activeElement.selectionStart : null;
    keepAs.replaceChildren(form("Save as a new table", async (say) => {
      if (!found) throw new ApiError({ title: "Wait until the new result is shown." });
      const result = await app.run("save_combine", { name: name.value, ...recipe() }, `Save ${name.value}`, { say, at: app.address("data", { table: name.value }) });
      if (!result) return;
      drafts.delete(key);
      toast(`Saved ${result.table} with ${plural(result.rows, "row")}.`);
      app.go("data", { table: result.table });
    }, h("label", { class: "save-as" }, number, h("span", null, "Table name"), name), hint));
    const words = () => {
      if (!found) return;
      const replaces = name.value === from;
      keepAs.querySelector("button.main").textContent = replaces ? `Replace ${from}` : "Save as a new table";
      hint.textContent = replaces ? `${from} gets all ${plural(found.rows, "row")} and keeps its settings. Type another name to keep both.` : `All ${plural(found.rows, "row")}, not only the sample.`;
    };
    words();
    if (caret == null) return;
    name.focus({ preventScroll: true });
    name.setSelectionRange(caret, caret);
  }
  function suggestion() {
    const wanted = (state.how === "rows" ? `${found.label ?? state.tables[0]}_all` : `${state.base}_${state.links.length > 1 ? "combined" : found.links[0].other}`).replace(/[^A-Za-z0-9 _-]+/g, "_").slice(0, 60);
    let name = wanted;
    for (let i = 2; tables[name]; i++) name = `${wanted}_${i}`;
    return name;
  }

  // ---- right: what the data says

  /** What a chart takes along to the report. */
  const keep = (extra) => app.keep({ title: `Combined: ${joined(inUse(state))}`, text: found.sentence, scope: found.scope.note, notes: found.warnings, code: found.sql, query: true, ...extra });
  /** The chart of an added table: how many rows of both sides find a match, with examples of those that don't. */
  function matches(l, info) {
    const sides = [info.left, info.right].map((x) => ({ ...x, off: (x.early ?? 0) + (x.old ?? 0), blank: x.blank + (x.undated ?? 0) }));
    const title = `How many rows of ${sides[0].table} and ${sides[1].table} find a match`;
    const kinds = [["Match", "--c1", "matched"], ["No match", "--c-rest", "alone"], ...(sides.some((x) => x.blank) ? [["Nothing to match on", "--c2", "blank"]] : []), ...(sides.some((x) => x.off) ? [["Not at that time", "--c3", "off"]] : [])];
    const data = { columns: [{ key: "table" }, { key: "rows", num: true }, ...kinds.map(([label, , k]) => ({ key: k, label: label.toLowerCase(), num: true }))], rows: sides };
    return [chart({ title, keep, legend: legendOf(kinds.map(([label, tone]) => [label, tone, "fill"])), svg: shares(title, sides.map((x) => ({ label: x.table, total: x.rows, parts: kinds.map(([label, tone, k]) => ({ label, tone, value: x[k] })) }))), data }),
      h("div", null, sides.map((x) => x.examples.length > 0 && h("p", null, h("b", null, `Only in ${x.table}: `), `${joined(x.examples)}${x.keys - x.matched_keys > x.examples.length ? `, and ${num(x.keys - x.matched_keys - x.examples.length)} more` : ""}`))),
      leftOver(l, info, sides)];
  }

  function shown() {
    if (state.how !== "rows") return []; // it stands above the diagram, and in the note of each table
    const asks = new Map([...found.perhaps, ...found.mixed].map((one) => [one.said, one]));
    const parts = [h("section", null, h("p", { class: "lead" }, found.sentence), found.warnings.filter((w) => !asks.has(w)).map((w) => notice("warn", w)))];
    const rows = found.tables.map((t) => ({ label: t.table, value: t.rows }));
    parts.push(chart({ title: "Rows from each table", keep, svg: bars("Rows from each table", rows), data: { columns: [{ key: "label", label: "table" }, { key: "value", label: "rows", num: true }], rows } }));
    if (asks.size) parts.splice(1, 0, section("One column or two?", null, [...asks.values()].map(question)));
    if (found.partly.length) parts.push(fold("Columns that are not in every table", table([{ key: "column", label: "Column" }, { key: "missing", label: "Missing in", wrap: true, render: (p) => joined(p.missing_in) },
      { key: "same", label: "Same as", render: (p) => sameAs(p) }], found.partly)));
    const said = Object.entries(under_().rename ?? {}).flatMap(([n, names]) => Object.entries(names).map(([was, name]) => [`${was} of ${n} is ${name}`, () => change({ rename: { ...state.rename, [n]: Object.fromEntries(Object.entries(names).filter(([k]) => k !== was)) } })]));
    said.push(...Object.entries(state.read ?? {}).map(([c, how]) => [`${c} is ${how === "text" ? "kept as text" : "read as numbers"}`, () => change({ read: Object.fromEntries(Object.entries(state.read).filter(([k]) => k !== c)) })]));
    if (said.length) parts.push(fold(`${plural(said.length, "choice")} about columns`, said.map(([words, undo]) => h("div", { class: "row" }, h("span", null, words), button("Undo", undo, "text", { "aria-label": `Undo: ${words}` })))));
    return parts;
  }

  /** Say that a column of some tables is one of the others under another name. */
  const rename = (tables_, was, name) => change({ rename: { ...state.rename, ...Object.fromEntries(tables_.map((n) => [n, { ...state.rename?.[n], [was]: name }])) } });
  /** Columns that may be the same one, or that are numbers here and text there. */
  const question = (one) => (one.other
    ? notice("warn", one.said, button(`Yes, call it ${one.column}`, () => rename(one.other_in, one.other, one.column), "text"))
    : notice("warn", one.said, button("Read as numbers", () => change({ read: { ...state.read, [one.column]: "number" } }), "text"), button("Keep as text", () => change({ read: { ...state.read, [one.column]: "text" } }), "text")));
  const sameAs = (p) => {
    const free = found.partly.filter((o) => o !== p && !o.in.some((n) => p.in.includes(n))).map((o) => o.column);
    return free.length > 0 && select([["", "Choose…"], ...free], "", (name) => name && rename(p.in, p.column, name), { "aria-label": `${p.column} is the same as` });
  };

  const pair = (same) => {
    relink({ same });
    drawMatch();
  };
  /** What to do with the rows that found no match: look at them, or find their partner under another spelling. */
  function leftOver(link, info, [mine, theirs]) {
    const { on } = link, given = () => ({ ...recipe(), of: link.tables[0] }), { left, right } = info.options;
    const named = on?.some(([a, b]) => left[a] === "text" && right[b] === "text");
    const keepOf = (x, side) => x.alone + (x.off ?? 0) + x.blank > 0 && on?.length > 0 && button(`Rows of ${x.table} without a match…`, () => openAlone(app, { ...given(), side }, x.table), "text");
    return h("div", { class: "row" }, keepOf(mine, "first"), keepOf(theirs, "other"),
      mine.alone > 0 && named && button("Look for nearly the same names…", () => (show(link.tables[0]), openNearly(app, given(), link, pair)), "text"));
  }

  function preview() {
    const parts = [];
    if (found.preview) {
      const { columns, rows } = found.preview, list = columns.map((k) => {
        const number = rows.some((r) => typeof r[k] === "number");
        return { key: k, num: number, render: number && rows.every((r) => r[k] == null || Number.isInteger(r[k])) ? (r) => plainNumber(r[k]) : null };
      });
      parts.push(section({ title: "The result for these rows", brief: `${plural(rows.length, "row")}, ${plural(columns.length, "column")}` }, [button("New column from an equation…", () => equation())], h("p", null, found.preview.about), equationList(found.equations ?? found.preview.equations ?? [], { change: (at) => equation({ at }), remove: (at) => setEquations(state.equations.toSpliced(at, 1)) }), found.preview.notes.map((n) => notice("warn", n)), rows.length > 0 && pages(list, rows, "Preview of the result")));
      parts.push(fold("For experts: the SQL behind this", h("pre", null, found.sql), h("p", null, button("Change it as SQL", () => sqlFrom(app, found.sql), "text"))));
    }
    return parts;
  }

  /** Which rows the preview shows. It is not drawn again while the result changes, so typing goes on. */
  function drawTrying() {
    const sample = state.sample, set = (update) => {
      state.sample = { ...state.sample, ...update };
      again();
    };
    const all = found.columns;
    const rows = input(sample.rows, { type: "number", min: FEWEST, max: MOST, step: 1, onchange: () => {
      rows.value = Math.min(MOST, Math.max(FEWEST, Math.round(Number(rows.value)) || FEWEST));
      set({ rows: Number(rows.value) });
    } });
    const example = () => found?.preview?.rows.map((r) => r[column.value]).find((v) => v != null);
    const hint = () => (values.placeholder = example() == null ? "" : `such as ${example()}`);
    const column = select(all, all.includes(sample.column) ? sample.column : all[0], () => {
      values.value = "";
      hint();
      set({ column: column.value, values: [] });
    });
    const values = h("textarea", { rows: 3, value: sample.values.join("\n"), onchange: () => set({ column: column.value, values: values.value.split("\n").map((v) => v.trim()).filter(Boolean) }) });
    const looking = h("div", { class: "row" }, field("Column", column), field("Values, one per line", values), button("Show these rows", () => {}));
    const other = button("Other random rows", () => set({ seed: state.sample.seed + 1 }));
    const fit = (how) => {
      looking.hidden = how !== "chosen";
      other.hidden = how !== "random";
      hint();
    };
    const what = state.how === "columns" ? `rows of ${state.base}` : "rows of each table";
    trying.replaceChildren(section({ title: "Try it on a sample", brief: sample.how === "chosen" ? "Rows with certain values" : `${sample.how === "random" ? "Random" : "The first"} ${num(sample.rows)} ${what}` }, null, h("p", null, h("small", null, "The sample is only for looking. The saved table gets all rows.")),
      h("div", { class: "sample" }, radios("Rows of the sample", sample.how, [["first", `The first ${what}`], ["random", `Random ${what}`], ["chosen", "Rows with certain values, such as a few names"]], (how) => {
        fit(how);
        set({ how });
      }), h("div", { class: "row" }, field("How many rows", rows, `From ${FEWEST} to ${num(MOST)}`), other)), looking));
    fit(sample.how);
  }

  let list = null; // the summaries of the table that is shown
  let reopen = null; // one's own summary that has to be changed as soon as the list is there
  const leaveOut = (name, of = null) => {
    adding.replaceChildren();
    change({ links: state.links.map((l) => {
      if (of) return l.measures?.[of]?.includes(name) ? { ...l, measures: { ...l.measures, [of]: l.measures[of].filter((m) => m !== name) } } : l;
      return l.own?.some((o) => o.name === name) ? { ...l, own: l.own.filter((o) => o.name !== name) } : l;
    }) });
  };
  /** Ask what equations give, for the rows that are shown. */
  const tryEquations = async (equations) => (await app.act("try_equations", { ...recipe(), sample: wanted(), equations })).equations;
  const setEquations = (equations) => {
    Object.assign(state, { equations, touched: true });
    again();
  };
  const equation = (more = {}) => {
    if (!found?.preview) return toast("Wait until the result is shown.");
    const { columns, kinds } = found.preview;
    return equationDialog(app, { columns, kinds, all: state.equations, check: tryEquations, done: setEquations, ...more });
  };

  /** Which columns the other table gives. It stays on screen while the result is worked out again. */
  function drawAdding() {
    const info = facts(), now = chosen();
    if (state.how === "rows" || !info?.linked || !(info.left.matched || byTime(now))) return adding.replaceChildren();
    const { right, fits, other } = info.options, used = new Set([...now.on.map(([, b]) => b), now.dated, now.until]);
    const columns = Object.keys(right).filter((c) => !used.has(c));
    list = null;
    if (now.repeats === "summary") {
      list = summaryList(app, { info, now, timed: byTime(now), change: relink, given: recipe, equation: (text) => equation({ text }),
        suggest: () => {
          adding.replaceChildren();
          relink({ measures: null, order: null });
        },
        values: async (column) => app.act("column_values", { table: now.tables[0], column }) });
      adding.replaceChildren(list.node);
      if (reopen) list.write(reopen);
      reopen = null;
    } else {
      const filled = new Set(now.fill ?? []), same = (a, b) => a.toLowerCase() === b.toLowerCase(), isFilled = (c) => [...filled].some((f) => same(f, c));
      const free = columns.filter((c) => !isFilled(c)), ticked = new Set(now.columns ?? free);
      const fills = info.fills.length > 0 && h("fieldset", { class: "across" }, h("legend", null, `${boxOf(now.to)} has these too. Fill their blanks, and add no second column`), info.fills.map((c) => tick(c, checkbox(filled.has(c), { onchange: (e) => {
        e.target.checked ? filled.add(c) : filled.delete(c);
        adding.replaceChildren();
        relink({ fill: [...filled], columns: columns.filter((x) => (same(x, c) ? !e.target.checked : ticked.has(x))) });
      } }))));
      adding.replaceChildren(section({ title: `Columns to add from ${other}`, key: "Columns to add", brief: `${ticked.size} of ${free.length} ticked` }, null, h("fieldset", { class: "across", "aria-label": `Columns to add from ${other}` }, free.map((c) => tick(c, checkbox(ticked.has(c), { onchange: (e) => {
        e.target.checked ? ticked.add(c) : ticked.delete(c);
        relink({ columns: free.filter((x) => ticked.has(x)) });
      } })))), fills));
    }
  }

  drawPick();
  drawMatch();
  look();
  drawDiagram();
  return split([
    h("div", { class: "part" }, step(1, "What do you want?", wanting), wants(state.how, (how) => {
      if (["reshape", "earlier", "groups"].includes(how)) return app.go("data", { view: "combine", how, table: state.base });
      change({ how, tables: [], links: [], sample: { ...state.sample, column: null, values: [] } }, true);
      drawPick();
    })),
    h("div", { class: "part" }, step(2, "Which tables?", using), pick), match, keepAs,
  ], [guide, drawing, withOutcome([adding], [status, answer, trying, first])]);
}
