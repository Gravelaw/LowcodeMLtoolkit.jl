// Cleaning one table on a page of its own. Left: the ticked columns and what to do with them. Right: every column with
// its quality, where columns are ticked, and what a fix would change. The fixes themselves are in pages-clean.js.
import { blankBar, shortly, valuesOf } from "./column-list.js";
import { button, byProject, checkbox, closer, dialog, field, form, fullScreen, grouped, h, input, kept, notice, num, pct, picks, plural, room, problem, progress, section, select, split, steady, table, tell, tick, toast } from "./core.js";
import { blankMap, chart, histogram, legendOf, shareMark } from "./charts.js";
import { brief, columnPicker, families, familyOf } from "./columns.js";
import { icon } from "./icons.js";
import { blankWords, CARD_WORDS, changeEffect, describeStep, effect, firstFew, FIXES, formulaName, foundIn, KIND_WORDS, lastLook, lookedAt, lookThrough, markSeen, of, percents, prepDialog, rowCost, sameChange, shortest, some } from "./pages-clean.js";
import { columnPicture, factsOf, kindOf, QUICK } from "./pages-data.js";
import { openNames } from "./pages-codes.js";
import { fillDialog } from "./pages-fill.js";
import { chosenRows, marksOf } from "./pages-rows.js";
import { brokenRows, ruleEffect } from "./pages-rules.js";
import { beforeAfter, changesList, changesOf, saveAsDialog, savedFixes, savedWords, sinceImport } from "./pages-saved.js";
import { strip } from "./strip.js";

/** What somebody ticked, searched and opened, per table. It outlives a saved fix, which draws the page again. */
const states = byProject(new Map());
const stateOf = (app, name) => {
  const key = JSON.stringify([app.id, name]);
  if (!states.has(key)) states.set(key, { ticked: new Set(), rows: new Map(), open: new Set(), order: {}, find: "", show: "", together: true, tab: "columns", said: "", asked: null });
  return states.get(key);
};
/** Whether a fix was filled in and not saved. It stays while somebody visits other pages, but not when the tab closes. */
export const unsavedFix = () => [...states.values()].some((s) => s.typed);
/** Open the page, with these columns ticked if there are any. */
/** `fix`: the key of a fix whose form opens at once. */
/** `step`: what this form holds already, such as two values to join. */
export function openClean(app, name, columns = [], fix = null, step = null) {
  Object.assign(stateOf(app, name), { asked: columns, wanted: fix, filled: step, tab: "columns" });
  app.go("data", { table: name, view: "clean" });
}

export function cleanPage(app, name) {
  const info = app.view.tables[name], mine = stateOf(app, name);
  if (app.query.show) { // a link to one of the parts. The address forgets it, so the same link works twice.
    mine.tab = app.query.show;
    delete app.query.show;
    history.replaceState(history.state, "", app.address("data", app.query));
  }
  // The same one as long as the table is the same, so a filled form is still there after a look at another page.
  const part = kept(["clean", lookedAt(app, name)], () => cleaning(app, name, mine));
  part.arrive();
  return {
    title: `Clean ${name}`,
    skip: "Skip to the columns",
    about: `${plural(info.rows, "row")} and ${plural(Object.keys(info.types).length + info.derived.length, "column")}${sinceImport(info)}`,
    actions: [h("a", { href: app.address("data", { table: name }) }, `Back to ${name}`), button("Save as a new table or file…", () => saveAsDialog(app, name))],
    table: name,
    body: part.node,
  };
}

const SHOW = { found: "With something found", blanks: "With blanks", number: "Numbers", text: "Text", date: "Dates", "yes/no": "Yes or no", ticked: "Ticked" };

function cleaning(app, name, mine) {
  const info = app.view.tables[name], models = !["analysis", "forecasting"].includes(app.view.task), large = info.rows > QUICK;
  const state = h("div", { class: "part clean-state" }), body = h("div", { class: "part" }), evidence = h("div", { class: "evidence" }), pane = h("div", { class: "form" });
  const tabs = h("div", { class: "switch", role: "group", "aria-label": "Show" }), { node: stage, say } = progress(), measuring = h("div", { class: "measuring" }, stage);
  const rowsHere = chosenRows(app, name, () => context.kinds, mine.rows, (what) => {
    if (what) return edit("where", { step: { op: "filter", formula: what === "keep" ? rowsHere.formula() : `not if_missing(${rowsHere.formula()}, False)` }, now: true });
    if (context) follow();
    if (!beside.matches && rowsHere.any) panel.scrollIntoView({ block: "nearest" });
    return undefined;
  });
  const node = split([state, rowsHere.node, body], [evidence, h("section", null, h("header", null, tabs, measuring, fullScreen()), pane)]);
  const { ticked } = mine;
  let context, profile, facts = new Map(), stop = null, words = mine.said, fix = null, suggested = "", hits = null, called = "", followers = [], blanksDrawn = null, trouble = null, looking = false, again = false;
  mine.said = "";
  let measure;
  const measured = new Promise((done) => (measure = done)); // for a form that needs to know how the columns look
  // While the next page is being drawn, `app` already has the table after a fix. That one is not measured here.
  const own = lookedAt(app, name), current = () => lookedAt(app, name) === own;

  // ---- what is saved, always in sight

  const live = () => app.view.tables[name] ?? info;
  function drawState(now = words) {
    const { count, unused } = changesOf(info), { counted, rows } = live();
    const parts = [count > 0 && `${plural(count, "change")} saved in ${name}`, unused.length > 0 && `${plural(unused.length, "column")} not used`, count > 0 && counted && (rows < info.original.rows ? `${num(rows)} of ${plural(info.original.rows, "row")} left` : `all ${plural(rows, "row")} kept`)].filter(Boolean);
    const text = now || (parts.length ? `${parts.join(", ")}.` : `Nothing is changed in ${name} yet.`);
    state.replaceChildren(h("p", { role: "status" }, now ? h("b", null, text) : text, info.steps.length > 0 && [" ", button(sameChange(info.steps) > 1 ? `Undo the last ${num(sameChange(info.steps))} fixes` : "Undo the last fix", undoLast, "text")]));
  }
  async function saving(work) {
    drawState("Saving…");
    try {
      return await work();
    } catch (error) {
      drawState();
      throw error;
    }
  }
  /** The table is another one now, so the page is drawn anew. What was ticked stays ticked. */
  async function changed(said) {
    if (!node.isConnected) {
      toast(said);
      return app.reload();
    }
    mine.said = said;
    mine.typed = false;
    await app.reload();
    return tell(said);
  }
  async function undoLast() {
    const { steps } = await saving(() => app.act("steps", { table: name, steps: info.steps.slice(0, -sameChange(info.steps)), revision: app.view.revision }));
    await changed(steps.length ? `Undone. ${plural(steps.at(-1).after, "row")} now.` : `Undone. ${name} has no fixes left.`);
  }
  async function saveStep(step, at = info.steps.length) {
    if (step.op === "rule") {
      const { rules } = await saving(() => app.act("rules", { table: name, rules: [...info.rules, step.rule], revision: app.view.revision })), { rows } = rules.at(-1);
      return changed(`Saved. ${rows ? `${plural(rows, "row")} in ${name} ${rows === 1 ? "breaks" : "break"} this rule.` : `No row in ${name} breaks this rule.`}`);
    }
    if (step.op === "change") {
      const { op, ...asked } = step, made = await saving(() => app.run("change_columns", { table: name, ...asked, many: true, save: true, revision: app.view.revision }, "Save the new columns", { always: true }));
      return made && changed(`Saved. ${plural(made.names.length, "new column")} in ${name}. Each is a fix of its own.`);
    }
    if (step.op === "filter") mine.rows.clear(); // they are gone, or all there is
    const { steps } = await saving(() => app.act("steps", { table: name, steps: [...info.steps.slice(0, at), ...(step.op === "several" ? [...step.steps, ...(step.then ? [step.then] : [])] : [step]), ...info.steps.slice(at + 1)], revision: app.view.revision }));
    await changed(at < info.steps.length ? `Saved. Fix ${at + 1} of ${name} is changed.` : savedWords(name, steps));
  }
  async function leaveOut(columns) {
    await saving(() => app.act("roles", { table: name, roles: Object.fromEntries(columns.map((c) => [c, "ignore"])), revision: app.view.revision }));
    await changed(`Saved. ${brief(columns)} ${columns.length > 1 ? "are" : "is"} not used.`);
  }

  // ---- the ticked columns

  const chosen = () => context.columns.filter((c) => ticked.has(c));
  const fits = (c) => !fix?.many || !fix.needs || of(context, ...fix.needs).includes(c);
  function setTicks(columns, on = true, only = false) {
    if (only) ticked.clear();
    for (const c of columns) on ? ticked.add(c) : ticked.delete(c);
    drawList();
    tell(`${plural(chosen().length, "column")} ticked.`);
    follow();
  }
  const follow = () => {
    for (const f of [...followers]) f(chosen());
  };
  const chips = (columns) => {
    const parts = families(columns), most = 12;
    return columns.length > 0 && h("div", { class: "chips" }, parts.slice(0, most).map(([family, all]) => {
      const text = family ? `${family} (${all.length})` : all[0];
      return h("span", { class: "chip" }, text, button("×", () => setTicks(all, false), "text", { "aria-label": `Take away ${text}` }));
    }), parts.length > most && h("span", null, `and ${parts.length - most} more`));
  };
  /** What a fix is for: the ticked columns that can get it. It stands in the form instead of a list of its own. */
  function pick(legend, options, { hint } = {}) {
    const box = h("div", { class: "ticked", role: "group", "aria-label": legend }), can = new Set(options), here = () => chosen().filter((c) => can.has(c));
    const draw = () => {
      const now = here(), unfit = chosen().filter((c) => !can.has(c));
      box.replaceChildren(...[h("div", { class: "row" }, h("b", null, legend), h("small", { role: "status" }, now.length ? plural(now.length, "column") : "none ticked"), ticked.size > 0 && button("Clear", () => setTicks([...ticked], false), "text")),
        chips(now), !now.length && h("p", null, icon("table", 16), " Tick one or more columns in the list, or choose them here."), h("p", null, button(now.length ? "Add or remove columns…" : "Choose columns…", () => chooseHere(legend, options, now), "text")), hint && h("small", null, hint),
        unfit.length > 0 && notice("warn", unfitWords(unfit))].filter(Boolean));
    };
    followers.push(() => {
      draw();
      box.dispatchEvent(new Event("change", { bubbles: true }));
    });
    draw();
    Object.defineProperty(box, "chosen", { get: here });
    return box;
  }
  /** The same ticks in a window of their own, for when the list at the right is not in sight. */
  function chooseHere(legend, options, now) {
    const picker = columnPicker(legend, options, now, { blanksOnly: Boolean(fix?.blanks) });
    picker.blanks(Object.fromEntries(options.map((c) => [c, (facts.get(c)?.missing_pct ?? 0) / 100])));
    dialog("Choose columns", picker, [(end) => button("Use these columns", () => {
      end();
      const wanted = new Set(picker.chosen);
      for (const c of options) if (!wanted.has(c)) ticked.delete(c);
      setTicks([...wanted]);
    }, "main"), closer("Cancel")]);
  }
  const unfitWords = (columns) => {
    const kinds = (fix?.needs ?? []).map((k) => KIND_WORDS[k]), target = columns.some((c) => context.fixed.includes(c));
    const why = [kinds.length && columns.some((c) => !fix.needs.includes(context.kinds[c])) ? ` It is for columns with ${kinds.length > 1 ? `${kinds.slice(0, -1).join(", ")} or ${kinds.at(-1)}` : kinds[0]}.` : "", target && fix.needs ? ` The column to predict never gets it.` : ""].join("");
    return `${brief(columns)} cannot get this fix.${why}`;
  };
  /** Below the box for values that mean "not known": which columns hold them. */
  function finder(box) {
    const said = h("div", { class: "form", role: "status" }), can = new Set(of(context, "number", "text", "date"));
    let wait, asked = 0;
    const look = async () => {
      const values = box.value.split(",").map((v) => v.trim()).filter(Boolean), mineNow = ++asked;
      if (!values.length) return show(null, "");
      const { columns } = await app.act("find_values", { table: name, values });
      if (mineNow !== asked || !box.isConnected) return undefined;
      return show(columns.filter((c) => can.has(c.column)), values.join(" or "));
    };
    const show = (found, text) => {
      hits = found?.length ? new Map(found.map((c) => [c.column, c])) : null;
      called = text;
      suggested = hits ? "hits" : "";
      drawList();
      if (!found) return said.replaceChildren();
      const all = found.map((c) => c.column), apart = found.filter((c) => c.apart).map((c) => c.column), inside = found.filter((c) => c.apart === false).length;
      if (!all.length) return said.replaceChildren(h("p", null, `No column holds ${text}.`));
      return said.replaceChildren(...[h("p", null, h("b", null, `${text} is in ${plural(all.length, "column")}.`), inside > 0 && ` In ${apart.length ? num(inside) : all.length === 1 ? "it" : inside === all.length ? "all" : num(inside)}${apart.length ? " of them" : ""} it lies among the other values, so it can be a real one.`),
        h("div", { class: "row" }, apart.length > 0 && inside > 0 && button(`Tick the ${num(apart.length)} where it stands apart`, () => setTicks(apart, true, true)), button(all.length > 1 ? `Tick all ${num(all.length)}` : `Tick ${all[0]}`, () => setTicks(all, true, true), apart.length > 0 && inside > 0 ? "text" : ""))].filter(Boolean));
    };
    const start = button("Find the columns that hold it", look, "text");
    box.addEventListener("input", () => {
      clearTimeout(wait);
      asked++;
      if (large) return said.replaceChildren(start);
      wait = setTimeout(() => look().catch((error) => said.replaceChildren(problem(error))), 500);
    });
    return said;
  }

  // ---- left: choosing a fix, and its settings

  const beside = room(700, node, () => context && (place(), !fix && home())), panel = node.querySelector(".panel");
  /** On a narrow screen the list comes first and the fixes wait folded at the lower edge. A form comes first itself. */
  function place() {
    const under = !beside.matches && !fix;
    node.classList.toggle("list-first", under);
    if (under !== (node.lastElementChild === panel)) under ? node.append(panel) : node.prepend(panel);
  }

  const openSaved = () => savedFixes(app, name, live(), changed);
  function leave() {
    stop?.();
    stop = null;
    const had = fix || hits;
    [fix, suggested, hits, followers] = [null, "", null, []];
    mine.typed = false;
    evidence.replaceChildren();
    if (had) drawList();
  }
  function home() {
    leave();
    const line = h("div", { class: "ticked", role: "group", "aria-label": "Ticked columns" }), fixes = h("div", { class: "form" });
    const draw = () => {
      const columns = chosen(), several = columns.length > 1;
      line.replaceChildren(...[h("div", { class: "row" }, h("h3", null, columns.length ? `${plural(columns.length, "column")} ticked` : "Choose a fix"), columns.length > 0 && button("Clear", () => setTicks(columns, false), "text"), button("Saved…", openSaved, "text", { title: "Fixes and new columns that you keep for all projects" })), chips(columns), !columns.length && h("small", null, "Tick columns in the list first, or start with a fix.")].filter(Boolean));
      const only = rowsHere.any, usable = Object.entries(FIXES).filter(([key, f]) => f.group && (!only || f.rows) && (!f.task || f.task === app.view.task) && (key !== "python" || app.view.has_code) && (!f.needs || (f.many && columns.length ? columns.some((c) => of(context, ...f.needs).includes(c)) : of(context, ...f.needs).length)));
      const buttons = (list, more = {}) => h("div", { class: "fixes" }, [...grouped(list, ([, f]) => f.group)].map(([group, all]) => h("div", null, h("h4", null, group),
        group === "Blanks" && models && more.fill && !only && [button("Fill blanks by statistics…", () => fillDialog(app, name, columns), "text"), h("small", null, "Only for models. The table keeps its blanks.")], all.map(([key, f]) => button(`${f.title}…`, () => edit(key), "text")),
        group === "Rows" && !only && button("Find nearly the same records…", () => app.go("data", { table: name, view: "near" }), "text"))));
      fixes.replaceChildren(...[
        several && h("h4", null, "For the ticked columns"), buttons(several ? usable.filter(([, f]) => f.many) : usable, { fill: true }),
        columns.length > 0 && !only && app.view.task !== "analysis" && h("div", { class: "fixes" }, h("div", null, h("h4", null, "Leave out"), button(several ? "Do not use these columns…" : "Do not use this column…", () => unuse(columns, "Do not use these columns", "Models skip the ticked columns."), "text"))),
        several && !only && [h("h4", null, "For one column, or for whole rows"), buttons(usable.filter(([, f]) => !f.many))],
        app.view.task !== "forecasting" && h("p", null, h("small", null, "Scaling, averages for blanks, turning labels into numbers and limiting extreme numbers are not here. ", app.view.task === "analysis" ? "Models need those, and this project only explores." : "They are learned while a model trains: "), app.view.task !== "analysis" && button("Preparation…", () => prepDialog(app, name), "text"))].flat().filter(Boolean));
    };
    const folded = h("summary"), count = () => (folded.textContent = chosen().length ? `Choose a fix for ${plural(chosen().length, "column")}` : "Choose a fix");
    followers.push(draw, count);
    draw();
    count();
    const warned = app.view.split?.table === name && !app.view.split.stale && notice("warn", "Test rows are already set aside. After a new fix you have to set them aside again.");
    place();
    body.replaceChildren(...(beside.matches ? [warned, line, fixes] : [h("details", null, folded, h("div", { class: "folded" }, warned, line, fixes))]).filter(Boolean));
  }
  /** Another view of the panel, with the way back. */
  function view(title, ...parts) {
    body.replaceChildren(h("p", null, button("← All fixes", home, "text")), h("h3", null, title), ...parts.filter(Boolean));
    place();
    panel.scrollTop = 0;
    if (!beside.matches) panel.scrollIntoView({ block: "start" });
  }
  /** Leave out many columns at once, except those one takes the tick away from. */
  function unuse(columns, title, why) {
    leave();
    fix = { many: true };
    setTicks(columns, true, true);
    show("columns");
    const picked = pick("Columns", context.columns);
    view(title, form("Do not use the ticked columns", () => leaveOut(some(picked)), h("p", null, `${why} They stay in the table, and you can use them again at any time.`), picked));
  }

  function edit(key, from = {}) {
    leave();
    fix = FIXES[key];
    if (from.columns) setTicks(from.columns, true, true);
    if (fix.many && !ticked.size) show("columns");
    if (fix.blanks && !ticked.size) suggested = "blanks";
    const begin = { ...from, columns: chosen() }, [read, ...fields] = fix.make(context, begin);
    const unfit = !fix.many && fix.needs ? begin.columns.filter((c) => !of(context, ...fix.needs).includes(c)) : [], direct = key === "python";
    const entry = form(direct ? "Save this fix" : "Show what changes", async (saying) => {
      clear();
      const now = asked, given = await read(), step = fix?.rows && rowsHere.any ? { ...given, only_where: rowsHere.formula() } : given;
      if (direct) return saveStep(step, from.at);
      const isRule = step.op === "rule", isChange = step.op === "change", [work, more] = isRule ? ["check_rules", { rules: [step.rule] }] : isChange ? ["change_columns", { base: step.base, columns: step.columns, percent: step.percent, many: true }] : ["preview_step", { ...(step.op === "several" ? { step: step.steps[0], more: step.steps.slice(1) } : { step }), ...(from.at === undefined ? {} : { at: from.at }) }];
      const seen = await app.run(work, { table: name, ...more }, fix.title, { always: true, say: (text, cancel, share) => {
        stop = text ? cancel : null;
        saying(text, cancel, share);
      } }).finally(look);
      if (!seen || now !== asked) return undefined;
      const [lead, ...proof] = isRule ? ruleEffect(seen) : isChange ? changeEffect(app, name, step, seen) : effect(app, name, step, seen), shares = percents(info).filter((c) => step.formula?.includes(c)), said = h("div", { role: "alert" }), had = go.contains(document.activeElement);
      const save = button(isRule ? "Save this rule" : isChange ? `Save ${plural(seen.names.length, "new column")}` : "Save this fix", async () => {
        try {
          await saveStep(step, from.at);
        } catch (error) {
          said.replaceChildren(problem(error));
        }
      }, "main");
      outcome.replaceChildren(lead, ...shares.map((c) => h("p", { class: "warn" }, `${c} is in percent: 5 means 5%. Divide it by 100 to calculate with it, such as 1 - ${formulaName(app, c)} / 100.`)), h("div", { class: "row" }, save), said);
      main.hidden = true; // one button to press, for what comes next
      if (had) save.focus({ preventScroll: true });
      evidence.replaceChildren(section(isRule ? "What breaks this rule" : "What changes", null, h("p", null, h("small", null, `If you save it: ${describeStep(step)}.`)), proof));
      evidence.scrollIntoView({ block: "nearest" });
      return tell(lead.textContent);
    }, fields);
    const go = entry.querySelector(".go"), main = go.querySelector(".main"), outcome = h("div", { class: "outcome" });
    go.prepend(outcome);
    let asked = 0;
    const clear = () => {
      asked++;
      outcome.replaceChildren();
      evidence.replaceChildren();
      main.hidden = false;
    };
    entry.addEventListener("input", () => {
      mine.typed = true;
      clear();
    });
    entry.addEventListener("change", clear);
    const limited = fix.rows && h("p", { class: "limited" }), sayWhich = () => limited && limited.replaceChildren(...(rowsHere.any ? [h("b", null, "Only for the chosen rows. "), h("small", null, `${rowsHere.words()}.`)] : []));
    sayWhich();
    followers.push(() => {
      clear();
      sayWhich();
    });
    view(from.at === undefined ? fix.title : `Change fix ${from.at + 1}`, limited, unfit.length > 0 && notice("warn", unfitWords(unfit)), entry);
    drawList();
    entry.querySelector("select, input, textarea")?.focus({ preventScroll: true });
    if (from.now) entry.requestSubmit();
  }

  /** What to do about the blanks of one group of columns. Every choice says what it costs. */
  function decide(group, rows) {
    const { columns } = group, many = columns.length > 1, these = many ? "these columns" : "this column";
    leave();
    setTicks(columns, true, true);
    const best = models && group.share >= 0.95 ? "unused" : models && group.share < 0.5 ? "prepare" : "leave", said = (key, text) => (key === best ? `${text} (suggested)` : text);
    const act = {
      leave: ["Leave them blank", app.view.task === "analysis" ? "Averages and counts skip blanks, and nobody mistakes a guess for a measured value." : app.view.task === "forecasting" ? "The table keeps showing what was not measured." : "Models fill blanks by themselves while they learn, from the training rows only.", "Leave as it is", home],
      prepare: models && ["Fill them by statistics", "The app compares ways to fill each column, such as the average or an estimate from the other columns, and shows the effect. Learned from training rows only.", "See the suggestions", () => fillDialog(app, name, columns)],
      statistic: app.view.task === "analysis" && ["Fill them by statistics", "With the average, the middle or the most common value, of all rows or of each group.", "Continue", () => edit("fill_statistic", { columns })],
      neighbours: ["Fill from the row before or after", "Carry the last or the next known value over, for example per patient and by date.", "Continue", () => edit("fill_rows", { columns })],
      mark: group.together && ["Add one yes/no column", `Says for each row whether ${many ? "they were" : "it was"} filled in. Useful when a blank means "did not happen".`, "Continue", () => edit("mark", { columns })],
      unused: app.view.task !== "analysis" && [`Do not use ${these}`, `${group.share >= 0.95 ? "Almost everything is blank, so there is little to learn from. " : ""}${many ? "They stay" : "It stays"} in the table, but models skip ${many ? "them" : "it"}.`, `Do not use ${these}`, () => leaveOut(columns)],
      rows: ["Remove the rows", `${rowCost(group.rows, rows)}${group.rows / rows >= 0.2 ? " That is a large part of the table." : ""}`, "Show what changes", () => edit("drop_missing", { columns, now: true })],
      fill: ["Fill in one value by hand", 'The last resort. Only when you know what a blank means, such as 0 or "none".', "Continue", () => edit("fill", { columns })],
    };
    const choice = picks("What to do", "blanks", Object.entries(act).filter(([, a]) => a).map(([key, [text, why]]) => [key, said(key, text), why]), best, (key) => (main.textContent = act[key][2]));
    const entry = form(act[best][2], () => act[choice.value][3](), choice.node), main = entry.querySelector("button.main");
    view(`Blanks in ${brief(columns)}`, h("p", null, blankWords(group, rows)), many && h("details", null, h("summary", null, `Show the ${columns.length} columns`), h("p", null, columns.join(", "))), entry);
    entry.querySelector("input:checked").focus({ preventScroll: true });
  }

  // ---- right: the columns and their quality

  const list = h("div", { class: "wide quality" }), top = h("div", { class: "tools" }), counted = h("small", { role: "status" });
  const find = input(mine.find, { type: "search", "aria-label": "Find column", placeholder: "Find column", oninput: () => {
    mine.find = find.value;
    drawList();
  }, style: { width: "200px" } });
  const showing = h("span");
  let lines = null, last = null;
  /** Findings of a column in short, as [words, evidence]. */
  const findingsOf = (c) => {
    const f = facts.get(c), out = (context.found.get(c) ?? []).map((w) => [CARD_WORDS[w.kind], w.evidence]);
    if (f?.count === 0) out.push(["empty", "Every value is blank."]);
    else if (f?.unique === 1 && !f.missing) out.push(["never changes", "Every row has the same value."]);
    return out;
  };
  const matches = {
    found: (c) => findingsOf(c).length > 0, blanks: (c) => facts.get(c)?.missing > 0, ticked: (c) => ticked.has(c), hits: (c) => hits?.has(c),
    ...Object.fromEntries(["number", "text", "date", "yes/no"].map((k) => [k, (c) => context.kinds[c] === k])),
  };
  const SORTS = {
    column: null,
    values: (c) => facts.get(c)?.max ?? null,
    missing: (c) => facts.get(c)?.missing ?? null,
    unique: (c) => facts.get(c)?.unique ?? null,
    hits: (c) => hits?.get(c)?.rows ?? null,
  };
  function sorted(units) {
    const { key, down } = mine.order;
    if (!key || (key === "hits" && !hits)) return units;
    const of = SORTS[key], most = (all) => all.map(of).filter((v) => typeof v === "number").reduce((a, b) => Math.max(a, b), -Infinity);
    const compare = (a, b) => {
      if (!of) return (down ? -1 : 1) * a.name.localeCompare(b.name, undefined, { numeric: true });
      const [x, y] = [most(a.all), most(b.all)];
      return x === y ? 0 : x === -Infinity ? 1 : y === -Infinity ? -1 : down ? y - x : x - y; // without a number: last, both ways
    };
    return [...units].sort(compare);
  }
  /** The first click on a number shows the most, because that is where the trouble is. The third gives the order of the table back. */
  function sorting(key) {
    const first = key !== "column", { order } = mine;
    mine.order = order.key !== key ? { key, down: first } : order.down === first ? { key, down: !first } : {};
    drawList();
  }

  const spread = (all, read, write) => {
    const values = all.map((c) => facts.get(c)).filter(Boolean).map(read);
    if (!values.length) return profile ? "–" : h("i", null, "…");
    const [low, high] = [Math.min(...values), Math.max(...values)];
    return write(low) === write(high) ? write(high) : `${write(low)} to ${write(high)}`;
  };
  const valuesHere = (c) => (facts.has(c) ? valuesOf(facts.get(c)) : profile ? "–" : h("i", null, "…"));
  function drawList() {
    if (!context || mine.tab !== "columns") return;
    const filter = mine.show && (mine.show !== "hits" || hits) ? mine.show : suggested, wanted = find.value.trim().toLowerCase();
    const listed = context.columns.filter((c) => c.toLowerCase().includes(wanted) && (!matches[filter] || matches[filter](c)));
    const grown = families(context.columns).some(([family]) => family), fold = grown && mine.together;
    const units = sorted((fold ? families(listed) : listed.map((c) => ["", [c]])).map(([family, all]) => ({ name: family || all[0], family, all })));
    const rows = units.flatMap((u) => {
      const inside = (deep) => u.all.map((c) => ({ c, all: [c], deep }));
      if (!u.family) return inside(false);
      const open = mine.open.has(`${u.family}*`) || (wanted !== "" && !u.family.toLowerCase().includes(wanted));
      const members = open ? sorted(u.all.map((c) => ({ name: c, all: [c] }))).map(({ name: c }) => ({ c, all: [c], deep: true })) : [];
      for (const m of members) m.head = u;
      return [Object.assign(u, { open }), ...members];
    });
    const canTick = listed.filter(fits), box = (row) => {
      const on = row.all.filter((c) => ticked.has(c)).length, mark = checkbox(on > 0 && on === row.all.length, { "aria-label": row.c ? `Tick ${row.c}` : `Tick all of ${row.family}`, onclick: (e) => {
        const now = lines.listed(), between = e.shiftKey && last && now.includes(last) ? now.slice(...[now.indexOf(last), now.indexOf(row)].sort((a, b) => a - b).map((n, i) => n + i)) : [row];
        last = row;
        for (const r of between) for (const c of r.all) e.target.checked ? ticked.add(c) : ticked.delete(c);
        if (between.length > 1 || row.family || row.head) drawList();
        else {
          e.target.closest("tr")?.classList.toggle("on", e.target.checked);
          drawTop(canTick, listed);
        }
        follow();
      } });
      mark.indeterminate = on > 0 && on < row.all.length;
      return mark;
    };
    const unused = (c) => info.roles[c] === "ignore";
    const blank = (row) => {
      const share = Math.max(0, ...row.all.map((c) => facts.get(c)?.missing_pct ?? 0)), text = spread(row.all, (f) => f.missing_pct, (v) => (v ? `${v.toFixed(row.c ? 1 : 0)}%` : "0"));
      return blankBar(share, text);
    };
    const found = (row) => {
      const each = new Map(row.all.flatMap(findingsOf));
      return each.size > 0 && h("small", { class: "warn", title: [...each.values()].join("\n") }, [...each.keys()].join(", "));
    };
    lines = table([
      { key: "tick", label: "", sort: false, render: box },
      { key: "column", label: "Column", head: true, render: (row) => {
        const key = row.c ?? `${row.family}*`, open = row.c ? mine.open.has(key) : row.open;
        const opener = button(row.c ?? `${row.family}, ${plural(row.all.length, "column")}`, () => {
          mine.open.has(key) ? mine.open.delete(key) : mine.open.add(key);
          drawList();
        }, "text", { "aria-expanded": String(open), title: row.c ? "Show its values" : "Show its columns" });
        const tag = row.c && (context.fixed.includes(row.c) ? h("span", { class: "tag gold" }, row.c === context.target ? "target" : "event") : unused(row.c) && h("span", { class: "tag" }, "not used"));
        return [h("span", { class: `column ${row.deep ? "deep" : ""}` }, h("span", { class: "kind", "aria-hidden": "true" }, row.c ? kindOf(info.types[row.c]) : "···"), opener, tag), found(row)].filter(Boolean);
      } },
      { key: "values", label: "Values", render: (row) => (row.c ? valuesHere(row.c) : row.all.every((c) => facts.get(c)?.kind === "number") ? `${num(Math.min(...row.all.map((c) => facts.get(c).min)))} to ${num(Math.max(...row.all.map((c) => facts.get(c).max)))}` : "")},
      { key: "missing", label: "Blank", num: true, render: blank },
      { key: "unique", label: "Different", num: true, render: (row) => spread(row.all, (f) => f.unique, num) },
      hits && { key: "hits", label: `Rows with ${shortly(called)}`, num: true, render: (row) => {
        const here = row.all.map((c) => hits.get(c)).filter(Boolean);
        if (!here.length) return "0";
        const [one] = here, counts = here.map((o) => o.rows), [low, high] = [Math.min(...counts), Math.max(...counts)];
        return [low === high ? num(low) : `${num(low)} to ${num(high)}`, here.length === 1 && one.low != null && h("small", { class: one.apart ? null : "warn" }, `others ${num(one.low)} to ${num(one.high)}`)].filter(Boolean);
      } },
    ], rows, { label: `Columns of ${name}`, each: "columns", order: mine.order, sorting, picked: (row) => row.all.some((c) => ticked.has(c)), more: (row) => row.c && mine.open.has(row.c) && facts.has(row.c) && h("div", { class: "form" }, findingsOf(row.c).map(([, why]) => notice("warn", why)), h("div", { class: "row" }, button("Rename…", () => edit("rename", { columns: [row.c] }), "", { "aria-label": `Rename ${row.c}` }), facts.get(row.c).missing > 0 && facts.get(row.c).count > 0 && button("Choose the rows with a blank", () => rowsHere.add(row.c, { blank: true }), "", { "aria-label": `Choose the rows with a blank in ${row.c}` })),
      columnPicture(app, profile, facts.get(row.c), { pick: marksOf(facts.get(row.c), context.kinds[row.c]), choose: Object.assign((one) => rowsHere.add(row.c, one), { said: (one) => `Choose these rows: ${one.words ?? one.is}` }) })) });
    steady(list, () => list.replaceChildren(rows.length ? lines : h("p", null, "No column matches.")));
    drawTop(canTick, listed, grown);
  }
  function drawTop(canTick, listed, grown = families(context.columns).some(([family]) => family)) {
    const filter = mine.show && (mine.show !== "hits" || hits) ? mine.show : suggested, { columns } = context;
    const count = (key) => columns.filter(matches[key]).length;
    const options = [["all", `All ${plural(columns.length, "column")}`], ...(hits ? [["hits", `Holding ${shortly(called)} (${hits.size})`]] : []), ...Object.entries(SHOW).map(([key, text]) => [key, text, count(key)]).filter(([key, , n]) => n > 0 || key === filter).map(([key, text, n]) => [key, `${text} (${num(n)})`])];
    const chosenHere = canTick.filter((c) => ticked.has(c)).length, all = canTick.length > 0 && chosenHere === canTick.length;
    showing.replaceChildren(select(options, filter || "all", (key) => {
      mine.show = key;
      drawList();
    }, { "aria-label": "Which columns to show" }));
    counted.textContent = listed.length < columns.length ? `${num(listed.length)} of ${plural(columns.length, "column")} shown.` : "";
    const rest = [showing, canTick.length > 0 && button(all ? `Untick all ${num(canTick.length)}` : `Tick all ${num(canTick.length)}`, () => setTicks(canTick, !all), "text", { "aria-label": `${all ? "Untick" : "Tick"} all ${num(canTick.length)} shown` }),
      grown && tick("Numbered columns in one line", checkbox(mine.together, { onchange: (e) => {
        mine.together = e.target.checked;
        drawList();
      } })), counted].filter(Boolean);
    find.hidden = columns.length < 12 && !mine.find; // a short list is read at a glance
    if (find.parentElement !== top) top.replaceChildren(find); // keeps the cursor while typing
    while (top.children.length > 1) top.lastChild.remove();
    top.append(...rest);
  }

  // ---- right: what was found, the blanks, and what was changed

  function foundPane(result) {
    const items = result.found, blanks = items.find((i) => i.kind === "blanks");
    const line = (text, why, ...tools) => h("li", null, h("div", null, h("b", null, text), h("small", null, why)), h("div", { class: "tools" }, tools));
    const all = items.filter((i) => i !== blanks).map((item) => {
      if (item.kind === "rule") return line(item.text, item.why, item.examples.length > 0 && button("Show the rows", () => {
        evidence.replaceChildren(section("What breaks this rule", null, brokenRows(item)));
        evidence.scrollIntoView({ block: "nearest" });
      }, "", { "aria-label": `Show the rows: ${item.text}` }));
      if (item.kind === "total row") return line(item.text, item.why, button(item.rows > 1 ? "Remove these rows…" : "Remove this row…", () => edit("where", { step: item.steps[0], now: true })));
      if (item.kind === "currencies") return line(item.text, item.why, button("Make two columns", async () => {
        const { steps } = await saving(() => app.act("steps", { table: name, steps: [...info.steps, ...item.steps], revision: app.view.revision }));
        await changed(savedWords(name, steps));
      }, "", { "aria-label": `Make two columns from ${item.columns[0]}` }));
      if (item.kind === "units") return line(item.text, item.why, button("Fix…", () => edit("units", { columns: item.columns, step: item.steps[0], now: !item.without }), "", { "aria-label": `Fix: ${item.text}` }));
      if (item.kind === "spelling" && item.steps[0].op === "replace") return line(item.text, item.why, button("Fix…", () => edit("replace", { columns: item.columns, similar: true }), "", { "aria-label": `Fix: ${item.text}` }));
      // Beside a column that numbers the rows, the other columns are ticked: those are to be the same.
      if (item.kind === "repeated rows") return line(item.text, item.why, button(item.steps ? "Fix…" : "Remove them…", () => edit("dedupe", { columns: item.same ?? [], now: Boolean(item.steps) }), "", { "aria-label": `${item.steps ? "Fix" : "Remove them"}: ${item.text}` }));
      if (item.steps && item.kind === "not in the list") return line(item.text, item.why, button("Fix…", () => edit("replace", { columns: item.columns, step: item.steps[0], now: true }), "", { "aria-label": `Fix: ${item.text}` }), button("Open the list", () => openNames(app, name, item.columns[0]), "text", { "aria-label": `Open the list of ${item.columns[0]}` }));
      if (item.steps) return line(item.text, item.why, button("Fix…", () => edit(item.steps[0].op, { columns: item.columns, step: item.steps[0], now: true }), "", { "aria-label": `Fix: ${item.text}` }));
      if (item.kind === "not in the list") return line(item.text, item.why, button("Open the list", () => openNames(app, name, item.columns[0]), "", { "aria-label": `Open the list of ${item.columns[0]}` }));
      if (item.types) return line(item.text, item.why, button("Make it a number", async () => {
        await saving(() => app.act("types", { table: name, types: item.types, accept_blanks: true, revision: app.view.revision }));
        await changed(`Saved. ${item.columns[0]} is now a number.`);
      }));
      // Several ways and none is right for everybody, so each has its own button. Leaving it as text is no step.
      if (item.choices) return line(item.text, item.why, item.choices.map(({ label, steps, types }) => button(label, async () => {
        if (steps?.length === 1) return edit("derive", { columns: item.columns, step: steps[0], now: true });
        await saving(() => (types ? app.act("types", { table: name, types, accept_blanks: true, revision: app.view.revision }) : app.act("steps", { table: name, steps: [...info.steps, ...steps], revision: app.view.revision })));
        await changed(`Saved. ${types ? `${item.columns[0]} is now a number.` : `New columns: ${steps.map((one) => one.name).join(" and ")}.`}`);
      }, "", { "aria-label": `${label}: ${item.columns[0]}` })));
      if (item.kind === "perhaps the same") return line(item.text, item.why, button("Replace…", () => edit("replace", { columns: item.columns }), "", { "aria-label": `Replace values in ${item.columns[0]}` }));
      if (!item.roles) return line(item.text, item.why);
      const { columns } = item, many = columns.length > 1;
      return line(item.text, many ? `${brief(columns)}. ${item.why}` : item.why, many && button("Choose…", () => unuse(columns, item.text, item.why), "", { "aria-label": `Choose which of these: ${item.text}` }),
        button(many ? `Do not use these ${columns.length}` : "Do not use it", () => leaveOut(columns), "", { "aria-label": `Do not use ${brief(columns)}` }));
    });
    return [all.length > 0 ? h("ul", { class: "found" }, firstFew(all, 12)) : h("p", null, blanks ? "Nothing but blanks stands out." : "Nothing stands out."),
      blanks && h("p", null, `${plural(blanks.columns.length, "column")} with blanks. `, button("See where they are", () => show("blanks"), "text")), h("small", null, `Looked at ${result.note}. ${result.limits}`)].filter(Boolean);
  }

  /** The blanks of the table: how much, where, and what to do about each group of columns. */
  function blanksPane({ found, rows }) {
    const item = found.find((i) => i.kind === "blanks");
    if (!item) return [h("p", null, "No column that you use has blanks.")];
    const { groups } = item, total = context.columns.length, whole = rows - item.rows, title = "Where the blanks are";
    const line = (g) => h("li", null, h("div", { class: "blank-line" }, h("span", { class: "row" }, shareMark(g.share, "--gold"), h("b", null, pct(g.share))), h("div", null, h("b", null, brief(g.columns)), h("small", null, blankWords(g, rows, true)))),
      h("div", { class: "tools" }, button("What to do…", () => decide(g, rows), "", { "aria-label": `What to do about blanks in ${brief(g.columns)}` })));
    const level = (words, text, from, to) => {
      const here = groups.filter((g) => g.share >= from && g.share < to), columns = here.flatMap((g) => g.columns);
      if (!here.length) return null;
      return h("section", { "aria-label": words }, h("header", null, h("h4", null, `${words}: ${plural(columns.length, "column")}`), from === 0.5 && app.view.task !== "analysis" && columns.length > 1 && button("Do not use them…", () => unuse(columns, "Leave out mostly blank columns", "Models skip the ticked columns."), "text")),
        h("small", null, text), h("ul", { class: "found" }, firstFew(here.map(line), 8)));
    };
    const picture = h("div", { class: "drawing" }, h("p", { role: "status" }, "Drawing where the blanks are…"));
    const shown = [...groups].sort((a, b) => b.share * b.columns.length - a.share * a.columns.length).slice(0, 12).sort((a, b) => b.share - a.share);
    picture.style.setProperty("--lines", shown.length); // the room the drawing will need
    app.run("blank_map", { table: name, groups: shown.map((g) => g.columns) }, title, { always: true }).then((map) => {
      if (!map) return picture.replaceChildren();
      const holder = h("div"), order = select([["alike", "Rows with the same blanks side by side"], ["order", "In the order of the table"]], "alike", () => draw());
      const draw = () => {
        const marks = shown.map((g, i) => ({ label: shortest(g.columns), share: g.share, slices: map[order.value][i] }));
        const text = `${groups.length > shown.length ? `The ${shown.length} largest of ${groups.length} groups of columns. ` : ""}Counted in ${map.note}.`;
        holder.replaceChildren(chart({ title, svg: blankMap(title, marks, map.rows), legend: legendOf([["Blank", "--gold"]]), note: `Each line is a column, or columns that belong together. ${text}`,
          data: { columns: [{ key: "columns" }, { key: "count", label: "number of columns", num: true }, { key: "rows", label: "rows with a blank", num: true }, { key: "blank", label: "share blank" }], rows: shown.map((g) => ({ columns: brief(g.columns), count: g.columns.length, rows: g.rows, blank: pct(g.share) })) },
          keep: (extra) => app.keep({ from: map, title: `Blanks in ${name}`, table: name, text: order.value === "alike" ? "Rows with the same blanks are side by side." : "Rows are in the order of the table.", scope: map.note, ...extra }) }));
      };
      draw();
      return picture.replaceChildren(field("Rows", order), holder);
    }).catch((error) => picture.replaceChildren(problem(error))).finally(() => picture.classList.remove("drawing"));
    // Whether filling is fair: do the rows with a blank differ from the others?
    const clues = h("div", { class: "form" }, h("p", { role: "status" }, "Looking at what the blanks go with…"));
    app.run("blank_patterns", { table: name }, `What goes with the blanks in ${name}`, { always: true }).then((r) => {
      if (!r) return clues.replaceChildren();
      const said = r.groups.filter((g) => g.clue).map((g) => h("li", null, h("div", null, h("b", null, brief(g.columns)), h("small", null, `${g.clue} ${g.why}`)), g.link && h("div", { class: "tools" }, h("a", { href: app.address("explore", { table: name, q: "chart", across: g.link.column }), "aria-label": `See ${g.link.column}` }, `See ${g.link.column}`))));
      clues.replaceChildren(h("section", { "aria-label": "What the blanks go with" }, h("header", null, h("h4", null, "What the blanks go with")), said.length > 0 && h("ul", { class: "found" }, firstFew(said, 8)), r.note && h("small", null, said.length ? `For the others, no column says which rows are blank. That does not prove that it is chance.` : r.note)));
    }).catch((error) => clues.replaceChildren(problem(error)));
    return [h("div", { class: "blanks", role: "region", "aria-label": "Blanks" },
      h("p", { class: "lead" }, `${num(item.columns.length)} of ${plural(total, "column")} ${item.columns.length === 1 ? "has" : "have"} blanks. ${whole ? `${num(whole)} of ${plural(rows, "row")} ${whole === 1 ? "is" : "are"} complete.` : "No row is complete."}`),
      item.unused > 0 && h("small", null, `${plural(item.unused, "column")} that you do not use ${item.unused === 1 ? "is" : "are"} not counted.`),
      picture,
      clues,
      level("Mostly blank", "At least half is blank. That is often a sign that something did not happen, not that it was forgotten.", 0.5, 2),
      level("Partly blank", "Models can work with this. Removing rows would cost a noticeable part of the table.", 0.05, 0.5),
      level("Hardly blank", "Less than 5% is blank. Leaving it as it is does little harm.", 0, 0.05))];
  }
  const changesPane = () => [beforeAfter(live()), changesList(app, name, live(), changed, (step, at) => edit(step.op === "derive" ? "derive" : "where", { step, at })) ?? h("p", null, "Nothing yet."),
    h("p", null, h("small", null, `Each fix is saved in the table ${name} when you press Save, and you can undo it. ${info.source.inputs || info.source.copied ? "The rows it was made from never change." : `${info.source.remote ? "The table" : "Your file"} ${info.source.name} never changes.`}`)),
    changesOf(info).count > 0 && h("p", null, h("a", { href: app.address("data", { table: name, view: "rows", as: "imported" }) }, "See it as imported")),
    live().steps.length > 0 && h("p", null, button("Save them for all projects…", openSaved, "text"))].filter(Boolean);

  /** The next step at the top depends on what was found, and on whether somebody has seen it. */
  function next() {
    const now = node.isConnected && document.querySelector("#main > .strip"), then = now && strip(app, name);
    if (then) now.replaceWith(then);
  }
  function drawTabs() {
    const result = lastLook(app, name), blanks = result?.found.find((i) => i.kind === "blanks"), { steps, types, unused, rules } = changesOf(info), changes = steps.length + types.length + rules.length + (unused.length ? 1 : 0);
    const parts = [["columns", `Columns (${num(context.columns.length)})`], ["found", result ? `Found (${num(result.found.length - (blanks ? 1 : 0))})` : "Found"], ["blanks", result ? `Blanks (${num(blanks?.columns.length ?? 0)})` : "Blanks"], ["changes", `Changes (${num(changes)})`]];
    tabs.replaceChildren(...parts.map(([key, text]) => button(text, () => show(key), "", { "aria-pressed": String(key === mine.tab) })));
  }
  function show(tab) {
    mine.tab = tab;
    drawTabs();
    const result = lastLook(app, name);
    if (tab === "columns") {
      pane.replaceChildren(top, list);
      return drawList();
    }
    if (tab === "changes") return pane.replaceChildren(...changesPane());
    if (!result) return pane.replaceChildren(h("div", { class: "looking" }, trouble ? problem(trouble) : h("p", { role: "status" }, "Looking through the table…")));
    if (tab === "found") {
      markSeen(app, name);
      next();
    }
    return pane.replaceChildren(...(tab === "found" ? foundPane(result) : (blanksDrawn ??= blanksPane(result))));
  }

  // ---- beginning

  async function open() {
    pane.replaceChildren(h("p", { role: "status" }, "Opening the table…"));
    drawState();
    const kinds = await app.act("kinds", { table: name }), target = app.view.task === "forecasting" ? null : Object.keys(info.roles).find((c) => info.roles[c] === "target");
    // No fix may change the column to predict, nor the one that says whether it had happened.
    const fixed = Object.keys(info.roles).filter((c) => c === target || (info.roles[c] === "event" && app.view.task === "survival"));
    context = { app, name, kinds, columns: Object.keys(kinds), target, fixed, roles: info.roles, pick, finder, follow: (f) => followers.push(f), fact: (c) => facts.get(c), fills: (columns = []) => fillDialog(app, name, columns), edit: (key) => edit(key), measured, found: foundIn(app, name) };
    for (const c of [...ticked]) if (!(c in kinds)) ticked.delete(c); // it is gone since
    for (const c of [...mine.rows.keys()]) if (!(c in kinds)) mine.rows.delete(c);
    rowsHere.begin();
    begin();
    show(mine.tab);
    look();
  }
  /** Go on with measuring. It makes way for a job that somebody asked for, so it is asked again after each of them. */
  function look() {
    again = looking; // the one at work may be about to stop
    if (looking || !context || !current() || (profile && lastLook(app, name))) return; // the Data page may have looked, but this page has not measured
    looking = true;
    trouble = null;
    measuring.replaceChildren(stage);
    work().catch((error) => {
      trouble = error;
      measuring.replaceChildren(problem(error));
      if (["found", "blanks"].includes(mine.tab)) show(mine.tab);
    }).finally(() => {
      looking = false;
      if (again && node.isConnected) look();
    });
  }
  /** Measure the columns, then look through their values. Both are kept, so a second visit is immediate. */
  async function work() {
    const cut = (what) => measuring.replaceChildren(h("p", null, `${what} was stopped. `, button("Go on", look, "text")));
    const answer = await factsOf(app, name, say);
    if (!answer) return cut("Measuring");
    profile = answer;
    facts = new Map(profile.columns.map((f) => [f.name, f]));
    measure();
    drawList();
    if (!current()) return cut("Looking");
    const result = await lookThrough(app, name, (text, cancel, share) => say(text && `Looking for problems. ${text}`, cancel, share));
    say("");
    if (!result || !current()) return cut("Looking");
    context.found = foundIn(app, name);
    drawTabs();
    next();
    const others = result.found.filter((i) => i.kind !== "blanks").length;
    if (node.isConnected) tell(others ? `${plural(others, "thing")} found in ${name}.` : `Nothing stands out in ${name}.`);
    if (mine.tab !== "changes") show(mine.tab);
    if (!live().counted && node.isConnected && !document.querySelector("dialog")) app.reload(); // the steps have run, so the rows are known now
    return undefined;
  }
  function begin() {
    if (mine.asked?.length) {
      ticked.clear();
      for (const c of mine.asked) if (c in context.kinds) ticked.add(c);
    }
    const { asked, wanted, filled } = mine;
    mine.asked = mine.wanted = mine.filled = null;
    wanted ? edit(wanted, { columns: asked, ...(filled ? { step: filled, now: true } : {}) }) : home();
  }
  open().catch((error) => pane.replaceChildren(problem(error)));
  return { node, arrive() {
    if (context && mine.asked) begin();
    if (context && !node.isConnected) {
      [words, mine.said] = [mine.said, ""]; // after an undo this is the page from before the fix
      show(mine.tab);
    }
    drawState();
    look();
  } };
}
