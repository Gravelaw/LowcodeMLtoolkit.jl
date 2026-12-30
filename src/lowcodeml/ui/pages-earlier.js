// Columns from the earlier rows of the same person or shop: the choices on the left, what each row gets on the right.
import { ApiError, button, chain, checkbox, empty, field, fold, form, grouped, h, input, notice, num, plural, problem, section, select, split, step, table, tell, tick, toast } from "./core.js";
import { chart, legendOf, shares, timeline } from "./charts.js";
import { brief, columnPicker } from "./columns.js";
import { wants } from "./pages-combine.js";
import { sqlFrom } from "./pages-sql.js";

const FRESH = { who: null, when: null, columns: null, last: 1, average_of: null, change: false, days_since: true, first: false, slope: false, share: false, labels: {}, all: [], back: null, delay: null, given: null };
const ALL = [["average", "Average"], ["lowest", "Lowest"], ["highest", "Highest"]], MOST_BACK = 10, MOST_AVERAGE = 100;
// What was chosen stays while the app is open, also when the page is drawn anew.
const drafts = new Map();
/** Whether closing the tab would lose choices that somebody began. */
export const unsavedEarlier = () => [...drafts.values()].some((one) => one.touched);
/** Whether a table was combined with its own earlier rows, and with nothing else. */
export const fromEarlier = (info) => {
  const made = info?.options.combine, links = made?.links ?? [made];
  return Boolean(made && made.how !== "rows" && links.length === 1 && links[0].tables?.length === 1 && links[0].tables[0] === made.base);
};

const joined = (names) => (names.length < 2 ? names.join("") : `${names.slice(0, -1).join(", ")} and ${names.at(-1)}`);
const cell = (v) => (v == null ? h("i", null, "blank") : typeof v === "number" ? (Number.isInteger(v) ? String(v) : num(v)) : typeof v === "boolean" ? (v ? "yes" : "no") : String(v));
/** "8 hours" as it is, and 30 as a number. */
const span = (text) => (text.trim() === "" ? null : Number.isFinite(Number(text)) ? Number(text) : text.trim());
const whole = (box, least, most, usual) => (box.value = Math.min(most, Math.max(least, Math.round(Number(box.value)) || usual)), Number(box.value));

/** The choices behind a saved table. `given`: its figures, which the command line can choose for each column alone. */
function stateOf(recipe) {
  const link = recipe.links?.[0] ?? recipe, measures = link.measures ?? {}, has = (m) => Object.values(measures).some((list) => list.includes(m));
  const labels = Object.fromEntries(Object.entries(measures).flatMap(([c, list]) => list.filter((m) => m.startsWith("share=")).map((m) => [c, m.slice(6)])));
  return { ...FRESH, table: recipe.base, who: link.on.map(([a]) => a), when: link.known_by, columns: Object.keys(measures).filter((c) => measures[c].some((m) => m !== "days_since")), last: has("rows_back") ? link.rows_back : has("last") ? 1 : 0,
    average_of: has("average_of") ? link.average_of : null, change: has("change"), days_since: has("days_since"), first: has("first"), slope: has("slope"), share: has("share"), labels, all: ALL.map(([m]) => m).filter(has), back: link.back, delay: link.delay, given: measures };
}

export function earlierPage(app) {
  const { tables } = app.view, names = Object.keys(tables), from = fromEarlier(tables[app.query.from]) ? app.query.from : null;
  const key = JSON.stringify([app.id, from]);
  let state = drafts.get(key);
  if (!state || !tables[state.table]) {
    state = { ...FRESH, table: names.includes(app.query.table) ? app.query.table : names[0] };
    if (from && tables[tables[from].options.combine.base]) state = stateOf(tables[from].options.combine);
    drafts.set(key, state);
  } else if (!state.touched && !from && tables[app.query.table]) state.table = app.query.table;

  const settings = h("div", { class: "part" }), using = h("span"), status = h("div", { role: "status", class: "working" }), answer = h("div", { class: "says" }), keepAs = h("div", { class: "stay" });
  const types = () => tables[state.table].types, all = () => [...Object.keys(types()), ...tables[state.table].derived], roles = () => tables[state.table].roles ?? {};
  const complete = () => state.who?.length > 0 && Boolean(state.when);

  /** What each column gives. Only figures that fit it, so that one tick can stand for numbers and labels. */
  function measures() {
    const { fits } = listed.options, out = {};
    for (const c of state.columns ?? []) {
      const can = (m) => fits[c]?.includes(m), text = listed.options.right[c] === "text", some = [];
      if (state.last) some.push(state.last > 1 && can("rows_back") ? "rows_back" : "last");
      for (const m of ["average_of", "change", "first", "slope"]) if (state[m] && can(m)) some.push(m);
      if (state.share && listed.options.right[c] !== "number" && can("share") && (!text || state.labels[c])) some.push(text ? `share=${state.labels[c]}` : "share");
      some.push(...state.all.filter(can));
      if (some.length) out[c] = some;
    }
    if (state.days_since) out[state.when] = [...(out[state.when] ?? []), "days_since"];
    return out;
  }
  function recipe() {
    const link = { tables: [state.table], on: state.who.map((c) => [c, c]), known_by: state.when, dated: state.when, repeats: "summary", age: false, back: state.back, delay: state.delay };
    if (!state.columns) return { base: state.table, links: [link] }; // the first look suggests the figures
    link.measures = state.given ?? measures();
    const has = (m) => Object.values(link.measures).some((some) => some.includes(m));
    if (has("rows_back")) link.rows_back = Math.max(state.last, 1);
    if (has("average_of")) link.average_of = state.average_of;
    return { base: state.table, links: [link] };
  }

  let asked = 0, timer = null, stop = null, found = null, listed = null, typed = null;
  /** `anew`: another table, person or date, so the choices below are drawn again. */
  function change(update, anew = false) {
    Object.assign(state, update, { touched: true });
    if (anew) {
      listed = null;
      drawSettings();
    }
    look(anew ? 0 : 400);
  }
  /** Another figure. It holds for every column, so figures that were chosen one by one end here. */
  const figure = (update) => change({ ...update, given: null });
  function look(wait = 0) {
    const mine = ++asked;
    clearTimeout(timer);
    stop?.();
    stop = found = null;
    using.textContent = state.table;
    saving();
    if (!complete()) {
      status.replaceChildren();
      answer.style.opacity = 1;
      return answer.replaceChildren(empty("Whose earlier rows?", h("p", null, "Choose on the left who or what a row is about, such as the patient or the shop, and the date that says which row came first. You will see the result here before anything is saved.")));
    }
    answer.style.opacity = 0.45;
    const say = (text, cancel) => {
      if (mine !== asked) return cancel?.();
      stop = cancel;
      status.replaceChildren(...(text ? [h("p", { class: "stage" }, `${text}…`)] : []));
    };
    timer = setTimeout(async () => {
      try {
        if (!listed) {
          const first = await app.run("combine", { base: state.table, links: [{ tables: [state.table], on: state.who.map((c) => [c, c]), known_by: state.when, dated: state.when, repeats: "summary" }], sample: { how: "first", rows: 100 } }, "Look at the columns", { say, always: true });
          if (mine !== asked || !first) return;
          listed = first.links[0];
          state.columns ??= Object.keys(first.recipe.links[0].measures).filter((c) => c !== state.when);
          drawSettings();
        }
        if (!Object.keys(state.given ?? measures()).length) return void answer.replaceChildren(empty("What should each row get?", h("p", null, "Tick at least one column and one figure on the left.")));
        const result = await app.run("combine", { ...recipe(), sample: { how: "first", rows: 100 } }, "Work out the earlier rows", { say, always: true });
        if (mine !== asked || !result) return;
        found = result;
        answer.replaceChildren(...shown());
        tell(answer.querySelector(".lead").textContent);
      } catch (error) {
        if (mine !== asked) return;
        answer.replaceChildren(error.code === "delay" ? known() : problem(error));
        tell(error.message);
      } finally {
        if (mine === asked) {
          stop = null;
          status.replaceChildren();
          answer.style.opacity = 1;
          saving();
        }
      }
    }, wait);
  }

  /** The target was ticked: its earlier values were not known at once, so somebody has to say when they were. */
  function known() {
    const target = joined(state.columns.filter((c) => roles()[c] === "target")) || "This column", after = input("", { placeholder: "30 days" });
    return empty(`When is ${target} known?`, h("p", null, `${target} is what the project wants to find out, or was made from it. Its earlier values help only once they are known. Say how long after ${state.when} that is, or 0 if it is always before the next row.`),
      form("Use this time", () => {
        if (after.value.trim() === "") throw new ApiError({ title: "Type a time, such as 30 days, or 0." });
        change({ delay: span(after.value) });
        drawSettings();
      }, field("Known this much later", after)), h("p", null, h("small", null, `Or take the tick at ${target} away.`)));
  }

  // ---- left: the choices

  function drawSettings() {
    const columns = all(), dates = columns.filter((c) => /^(date|datetime)/i.test(types()[c] ?? "")), usual = Object.keys(roles()).find((c) => roles()[c] === "time");
    const about = Object.keys(roles()).find((c) => roles()[c] === "group");
    state.who ??= about ? [about] : null;
    state.when ??= usual ?? (dates.length === 1 ? dates[0] : null);
    const who = chain("Rows with the same", columns.filter((c) => c !== state.when), state.who ?? [], { then: "And the same", hint: "Such as the patient, the shop or the machine." });
    who.node.addEventListener("change", () => change({ who: who.chosen }, true));
    const when = select([["", "Choose a column"], ...dates, ...columns.filter((c) => !dates.includes(c) && !state.who?.includes(c))], state.when ?? "", (c) => change({ when: c || null, given: null }, true));
    const parts = [step(3, "Whose earlier rows?", complete() ? `${joined(state.who)}, by ${state.when}` : "Not chosen yet"), who.node, field("Which row came first", when, "The date or time of the row, or a number that counts up.")];
    if (listed) parts.push(...figures());
    settings.replaceChildren(...parts);
  }
  function figures() {
    const { fits, right } = listed.options, usable = all().filter((c) => fits[c] && c !== state.when && !state.who.includes(c)), words = h("span"), box = (key) => checkbox(state[key], { onchange: (e) => figure({ [key]: e.target.checked }) });
    const say = () => (words.textContent = state.columns.length ? brief(state.columns) : "Not chosen yet");
    const picker = columnPicker("Columns to take from the earlier rows", usable, state.columns);
    picker.addEventListener("change", () => {
      figure({ columns: picker.chosen });
      say();
      drawShares();
    });
    const last = input(state.last || 1, { type: "number", min: 1, max: MOST_BACK, onchange: () => figure({ last: whole(last, 1, MOST_BACK, 1) }) }), many = field("How many values back", last, "2 gives the last one and the one before it, side by side. Up to 10.");
    const over = input(state.average_of ?? 3, { type: "number", min: 2, max: MOST_AVERAGE, onchange: () => figure({ average_of: whole(over, 2, MOST_AVERAGE, 3) }) }), rows = field("Over how many rows", over, "From 2 to 100.");
    const fit = () => {
      many.hidden = !state.last;
      rows.hidden = !state.average_of;
    };
    const lasting = checkbox(state.last > 0, { onchange: (e) => {
      figure({ last: e.target.checked ? whole(last, 1, MOST_BACK, 1) : 0 });
      fit();
    } }), averaging = checkbox(Boolean(state.average_of), { onchange: (e) => {
      figure({ average_of: e.target.checked ? whole(over, 2, MOST_AVERAGE, 3) : null });
      fit();
    } });
    fit();
    const labels = h("div", { class: "form", hidden: !state.share }), drawShares = () => {
      const text = state.columns.filter((c) => right[c] === "text" && fits[c].includes("share"));
      labels.replaceChildren(...text.map((c) => field(`Share of which label of ${c}`, input(state.labels[c] ?? "", { maxlength: 200, onchange: (e) => figure({ labels: { ...state.labels, [c]: e.target.value.trim() } }) }), "Written as in the table. Empty: no share of this column.")));
    };
    drawShares();
    const sharing = checkbox(state.share, { onchange: (e) => {
      labels.hidden = !e.target.checked;
      figure({ share: e.target.checked });
    } });
    const more = fold("More figures", tick("The first value", box("first")), tick("The slope: change per day, by a straight line", box("slope")), tick("The share of yes, or of one label", sharing), labels,
      ALL.map(([m, name]) => tick(`${name} of all earlier rows`, checkbox(state.all.includes(m), { onchange: (e) => figure({ all: ALL.map(([k]) => k).filter((k) => (k === m ? e.target.checked : state.all.includes(k))) }) }))));
    more.open = state.first || state.slope || state.share || state.all.length > 0;
    const { gaps } = listed.time, long = (at, label, hint, placeholder) => field(label, input(state[at] ?? "", { placeholder, onchange: (e) => change({ [at]: span(e.target.value) }) }), hint);
    const time = fold("More about the time", long("back", "Only rows from this long before", gaps && `Two rows of the same one are usually ${gaps.words[0]} apart.`, "all earlier rows"),
      long("delay", "Values are known this much later", "Such as 30 days for an outcome, or 0 if it is always known before the next row.", "at once"));
    time.open = state.back != null || state.delay != null;
    say();
    return [step(4, "What does each row get?", words), state.given && Object.keys(state.given).length > 0 && from && h("small", null, "As it was saved. A new choice below holds for every ticked column."), picker,
      tick("The last value", lasting), many, tick("The average of the last rows", averaging), rows, tick("The change: the last value minus the one before it", box("change")), tick("How long ago the last row was", box("days_since")), more, time].filter(Boolean);
  }

  function saving() {
    const number = h("span", { class: "number", "aria-hidden": "true" }, "5");
    if (!found?.ready) {
      if (keepAs.querySelector("form") && complete()) return void (keepAs.querySelector("button.main").disabled = true);
      return keepAs.replaceChildren(h("div", { class: "save-as" }, number, h("small", null, "Save: possible as soon as there is a result.")));
    }
    const wanted = `${state.table}_earlier`.slice(0, 60), { rows } = found;
    let free = wanted;
    for (let i = 2; tables[free]; i++) free = `${wanted}_${i}`;
    const name = input(typed ?? from ?? free, { maxlength: 64, required: true, oninput: () => {
      typed = name.value;
      words();
    } }), hint = h("small");
    keepAs.replaceChildren(form("Save as a new table", async (say) => {
      if (!found) throw new ApiError({ title: "Wait until the new result is shown." });
      const result = await app.run("save_combine", { name: name.value, ...recipe() }, `Save ${name.value}`, { say, at: app.address("data", { table: name.value }) });
      if (!result) return;
      drafts.delete(key);
      toast(`Saved ${result.table} with ${plural(result.rows, "row")}.`);
      app.go("data", { table: result.table });
    }, h("label", { class: "save-as" }, number, h("span", null, "Table name"), name), hint));
    const words = () => {
      const replaces = name.value === from;
      keepAs.querySelector("button.main").textContent = replaces ? `Replace ${from}` : "Save as a new table";
      hint.textContent = replaces ? `${from} gets all ${plural(rows, "row")} and keeps its settings. Type another name to keep both.` : `All ${plural(rows, "row")}. ${state.table} stays as it is.`;
    };
    words();
  }

  // ---- right: what each row gets

  /** The choices as one sentence. */
  function summary() {
    const used = state.given ?? measures(), of = (m) => Object.keys(used).filter((c) => used[c].some((x) => x === m || x.startsWith(`${m}=`))), said = [];
    const add = (m, words) => of(m).length && said.push(words(brief(of(m))));
    add("last", (c) => `the last ${c}`);
    add("rows_back", (c) => `the last ${num(state.last)} values of ${c}`);
    add("average_of", (c) => `the average ${c} of the ${num(state.average_of)} rows before`);
    add("change", (c) => `the last change of ${c}`);
    add("first", (c) => `the first ${c}`);
    add("slope", (c) => `the slope of ${c}`);
    add("share", (c) => `a share of ${c}`);
    for (const [m, name] of ALL) add(m, (c) => `the ${name.toLowerCase()} ${c} of all rows before`);
    if (of("days_since").length) said.push(`${listed.time.dates ? "the days" : `how much ${state.when} went on`} since the last one`);
    return `For each row of ${state.table}: ${joined(said)}, of the same ${joined(state.who)}.`;
  }
  /** One of them as an example: the values of its rows, and what each row got from those before it. */
  function example(keep) {
    const { rows, columns } = found.preview, own = new Set(all()), same = grouped(rows, (r) => JSON.stringify(state.who.map((c) => r[c])));
    const most = [...same.values()].sort((a, b) => b.length - a.length)[0], number = (c) => most?.filter((r) => typeof r[c] === "number").length > 1, value = (state.columns ?? []).find(number);
    if (!value || most.length < 3) return null;
    const list = most.toSorted((a, b) => (a[state.when] < b[state.when] ? -1 : a[state.when] > b[state.when] ? 1 : 0)), times = list.map((r) => String(r[state.when] ?? "blank"));
    const made = columns.filter((c) => !own.has(c) && c.endsWith(value) && !/^(change|slope|share)_/.test(c) && number(c)).concat(columns.filter((c) => c === `${value}_back_1`)).slice(0, 2);
    if (!made.length) return null;
    const lines = [[value, "--c1"], ...made.map((c, i) => [c, ["--c2", "--c3"][i]])].map(([name, tone]) => ({ name, tone, points: list.map((r, i) => [i, r[name]]) }));
    const title = `${value} of one ${state.who[0]}, row by row`;
    return section(title, null, chart({ title, keep: keep(title), legend: legendOf(lines.map((l) => [l.name, l.tone])), svg: timeline(title, { times, lines }, { x: state.when, y: value }),
      data: { columns: [{ key: state.when, label: state.when }, ...lines.map((l) => ({ key: l.name, label: l.name, num: true }))], rows: list }, note: `${state.who.map((c) => `${c} ${list[0][c]}`).join(", ")}. A row never sees its own value, only those before it.` }));
  }
  function shown() {
    const { left } = found.links[0], keep = (title) => (extra) => app.keep({ title, text: found.sentence, scope: found.scope.note, notes: found.warnings, code: found.sql, query: true, table: state.table, ...extra });
    const title = "Rows that have earlier ones", kinds = [["Has earlier rows", "--c1", left.matched], [state.back != null || state.delay ? "None in that time" : "Comes first", "--c-rest", left.early], ["Nothing to go by", "--c2", left.blank + left.undated + left.old]].filter(([, , n]) => n > 0);
    const list = found.preview.columns, own = new Set(all()), fresh = list.filter((c) => !own.has(c)), first = [...new Set([...state.who, state.when, ...(state.columns ?? [])])].filter((c) => list.includes(c));
    return [h("section", null, h("p", { class: "lead" }, summary()), h("p", null, found.sentence), found.warnings.map((w) => notice("warn", w))),
      section(title, null, chart({ title, keep: keep(title), legend: legendOf(kinds.map(([label, tone]) => [label, tone, "fill"])), svg: shares(title, [{ label: state.table, total: left.rows, parts: kinds.map(([label, tone, value]) => ({ label, tone, value })) }]),
        data: { columns: [{ key: "what", label: "Rows of the table" }, { key: "rows", num: true }], rows: kinds.map(([what, , rows]) => ({ what, rows })) } })),
      example(keep),
      section("The first rows", null, h("p", null, `${plural(fresh.length, "new column")}, at the right. The table keeps its other columns too.`), found.preview.notes.map((n) => notice("warn", n)),
        table([...first, ...fresh].map((k) => ({ key: k, label: k, num: found.preview.rows.some((r) => typeof r[k] === "number"), render: (r) => cell(r[k]) })), found.preview.rows.slice(0, 20), { label: "The first rows" })),
      fold("For experts: the SQL behind this", h("pre", null, found.sql), h("p", null, button("Change it as SQL", () => sqlFrom(app, found.sql), "text")))].filter(Boolean);
  }

  drawSettings();
  look();
  return split([
    h("div", { class: "part" }, step(1, "What do you want?", h("span", null, "Add columns from earlier rows")), wants("earlier", (how) => app.go("data", { view: "combine", how, table: state.table }))),
    h("div", { class: "part" }, step(2, "Which table?", using), field("Table", select(names, state.table, (name) => change({ ...FRESH, table: name }, true)))),
    settings, keepAs,
  ], [status, answer]);
}
