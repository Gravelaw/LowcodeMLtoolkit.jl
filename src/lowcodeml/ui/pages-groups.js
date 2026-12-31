// One table, summarized: what one row stands for, how the other columns become one value, and what comes out.
import { ApiError, button, byProject, checkbox, closer, dialog, empty, field, fold, form, h, input, jumps, notice, num, plural, problem, section, select, split, step, table, tell, tick, toast, withOutcome } from "./core.js";
import { equationDialog, equationList } from "./equations.js";
import { wants } from "./pages-combine.js";
import { sqlFrom } from "./pages-sql.js";
import { summaryList, summaryWords } from "./summaries.js";

const FRESH = { by: [], measures: null, own: null, order: null, equations: [] };
const KINDS = { number: "Number", date: "Date and time", "yes/no": "Yes or no", text: "Label" };
const WAYS = { number: [["each", "Each value"], ["width", "Ranges of one width"], ["equal", "Ranges with as many rows each"], ["limits", "Own limits"]], date: [["every", "Steps of time"], ["weekday", "Weekday"], ["hour", "Hour of the day"], ["each", "Each value"]] };
const UNITS = ["minute", "hour", "day", "week", "month", "quarter", "year"], RANGES = ["width", "equal", "limits"];
const MOMENT = /(:\d\d)\.0+(?=$|[+Z-])/; // seconds without a part
const SHOWN = 8; // ranges beside a column
// What was chosen stays while the app is open, also when the page is drawn anew.
const drafts = byProject(new Map());
/** Whether closing the tab would lose a summary that somebody began. */
export const unsavedGroups = () => [...drafts.values()].some((one) => one.touched && one.by.length > 0);

const joined = (names) => (names.length < 2 ? names.join("") : `${names.slice(0, -1).join(", ")} and ${names.at(-1)}`);
const plain = (v) => (v == null ? h("i", null, "blank") : typeof v === "string" || Number.isInteger(v) ? String(v) : num(v)); // ids and years are not amounts

/** Values of a column that become one group: tick them, name the group, and see the groups there are. */
function togetherDialog(app, name, column, old, done) {
  const groups = { ...old }, ticked = new Set(), list = h("div", { class: "form" }), there = h("div", { class: "chosen-ways", role: "group", "aria-label": "Groups" }), wrong = h("div", { role: "alert" }), called = input("", { maxlength: 100, onkeydown: (e) => {
    if (e.key === "Enter") e.preventDefault(), put();
  } });
  let values = [], more = false;
  const draw = () => {
    const used = new Set(Object.values(groups).flat()), rest = values.filter((v) => !used.has(v.value));
    there.replaceChildren(...Object.entries(groups).map(([g, some]) => h("span", { class: "chip" }, `${g}: ${joined(some)}`, button("×", () => {
      delete groups[g];
      draw();
    }, "text", { "aria-label": `Take ${g} apart` }))));
    list.replaceChildren(h("fieldset", { class: "across" }, h("legend", null, `Values of ${column}`), rest.map((v) => tick([v.value, h("small", null, ` ${plural(v.rows, "row")}`)], checkbox(ticked.has(v.value), { onchange: (e) => (e.target.checked ? ticked.add(v.value) : ticked.delete(v.value)) })))),
      ...(more ? [h("small", null, "Only the most common values are listed here. All others stay as they are.")] : []));
  };
  function put() {
    const title = called.value.trim();
    const lacks = !ticked.size ? "Tick the values that belong together." : !title ? "Give the group a name." : null;
    wrong.replaceChildren(...(lacks ? [notice("warn", lacks)] : []));
    if (lacks) return;
    groups[title] = [...(groups[title] ?? []), ...ticked];
    ticked.clear();
    called.value = "";
    draw();
    tell(`${title} is a group now.`);
  }
  dialog(`Values of ${column} that belong together`, h("div", { class: "form" }, h("p", null, "Tick values and give them one name. Every other value stays a group of its own."), there, list, h("div", { class: "row" }, field("Name of the group", called), button("Put together", () => put())), wrong), [
    (close) => button("Use these groups", () => {
      close();
      done(Object.keys(groups).length ? groups : null);
    }, "main"), closer("Cancel")]);
  app.act("column_values", { table: name, column }).then((found) => {
    ({ values, more } = found);
    draw();
  }, (error) => list.replaceChildren(problem(error)));
}

export function groupsPage(app) {
  const { tables } = app.view, names = Object.keys(tables), from = tables[app.query.from]?.options.combine?.how === "groups" ? app.query.from : null;
  const key = JSON.stringify([app.id, from]);
  let state = drafts.get(key);
  if (!state || !tables[state.table]) {
    state = { ...FRESH, table: names.includes(app.query.table) ? app.query.table : names[0] };
    const made = from && tables[from].options.combine;
    if (made && tables[made.base]) state = { ...FRESH, table: made.base, by: made.by, measures: made.measures, own: made.own ?? null, order: made.order ?? null, equations: made.equations ?? [] };
    drafts.set(key, state);
  } else if (!state.touched && !from && tables[app.query.table]) state.table = app.query.table;

  const using = h("span"), status = h("div", { role: "status", class: "working" }), grouping = h("div", { class: "says" }), answer = h("div", { class: "says" }), adding = h("div", { class: "says" }), first = h("div", { class: "says" }), keepAs = h("div", { class: "stay" });
  const types = () => tables[state.table].types, all = () => [...Object.keys(types()), ...tables[state.table].derived];
  const recipe = () => ({ how: "groups", base: state.table, by: state.by, measures: state.measures, own: state.own, order: state.order, equations: state.equations });

  let asked = 0, timer = null, stop = null, found = null, known = null, typed = null, list = null, reopen = null;
  /** `anew`: what one row stands for changed, so the columns that are summarized can be others. */
  function change(update, anew = false) {
    Object.assign(state, update, { touched: true });
    if (anew) {
      adding.replaceChildren();
      drawGrouping();
    }
    look(anew ? 150 : 500);
  }
  const regroup = (at, update) => change({ by: state.by.with(at, { ...state.by[at], ...update }) }, true);
  /** Another way for a column. What the old way needed goes, and the name and what is said about blanks stay. */
  const another = (at, way) => {
    const { column, name, blanks } = state.by[at];
    change({ by: state.by.with(at, { column, way, ...(name && { name }), ...(blanks != null && { blanks }) }) }, true);
  };

  function look(wait = 0) {
    const mine = ++asked;
    clearTimeout(timer);
    stop?.();
    stop = found = null;
    using.textContent = state.table;
    saving();
    if (!state.by.length) {
      known = null;
      status.replaceChildren();
      for (const node of [answer, adding, first]) node.replaceChildren();
      return;
    }
    for (const node of [answer, first]) node.style.opacity = 0.45;
    const say = (text, cancel) => {
      if (mine !== asked) return cancel?.();
      stop = cancel;
      status.replaceChildren(...(text ? [h("p", { class: "stage" }, `${text}…`)] : []));
    };
    timer = setTimeout(async () => {
      say("Working out the result");
      try {
        const result = await app.run("combine", { ...recipe(), sample: { how: "first", rows: 100 } }, `Summarize ${state.table}`, { say, always: true });
        if (mine !== asked || !result) return;
        found = known = result;
        const { by, measures, order = null, own = null } = result.recipe;
        Object.assign(state, { by, measures, order, own });
        drawGrouping();
        if (!adding.children.length) drawAdding();
        answer.replaceChildren(...said());
        first.replaceChildren(...preview());
        tell(result.sentence);
      } catch (error) {
        if (mine !== asked) return;
        tell(error.message);
        const mine_ = error.code === "own_summary" && error.details[0]?.own, [unfit] = error.code === "summary" ? error.details : [];
        const help = mine_ ? h("div", { class: "row" }, button("Change it", () => {
          if (list) return list.change(mine_);
          reopen = state.own.find((o) => o.name === mine_);
          return leaveOut(mine_);
        }), button(`Leave out ${mine_}`, () => leaveOut(mine_))) : unfit ? button(`Leave out ${summaryWords(unfit.measure)} of ${unfit.column}`, () => leaveOut(unfit.measure, unfit.column)) : "";
        answer.replaceChildren(problem(error), help);
        first.replaceChildren();
      } finally {
        if (mine === asked) {
          stop = null;
          status.replaceChildren();
          for (const node of [answer, first]) node.style.opacity = 1;
          saving();
        }
      }
    }, wait);
  }
  const leaveOut = (name, of = null) => {
    adding.replaceChildren();
    if (of) return change({ measures: { ...state.measures, [of]: state.measures[of].filter((m) => m !== name) } });
    return change({ own: state.own.filter((o) => o.name !== name) });
  };

  // ---- what one row stands for

  const kindOf = (c, about) => about?.kind ?? (/^(date|datetime)/i.test(types()[c] ?? "") ? "date" : /^(int|uint|float|decimal|number)/i.test(types()[c] ?? "") ? "number" : "text");
  function line(one, at) {
    const { column, way } = one, about = known?.groups?.by.find((b) => b.column === column && b.way === way), kind = kindOf(column, about), ways = WAYS[kind]?.filter(([w]) => !(w === "hour" && about?.days));
    const name = (words) => ({ "aria-label": `${words} of ${column}` });
    const parts = [ways ? select(ways.map(([w, words]) => [w, words]), way ?? ways[0][0], (w) => another(at, w), name("Kind of groups")) : h("span", null, "Each value")];
    const number = (key_, words, least, most, more = {}) => {
      const box = input(one[key_] ?? "", { type: "number", min: least, max: most, step: key_ === "size" ? "any" : 1, ...name(words), onchange: () => {
        const value = Number(box.value);
        if (box.value !== "" && value > 0) regroup(at, { [key_]: value, ...more });
      } });
      return box;
    };
    if (way === "width") parts.push(h("label", { class: "grouping-ways" }, "each", number("size", "Width of the ranges", 0)));
    if (way === "equal") parts.push(h("label", { class: "grouping-ways" }, number("parts", "Number of ranges", 2, 200, { limits: undefined }), "ranges"));
    if (way === "limits") {
      const box = input((one.limits ?? []).join(", "), { ...name("Limits"), placeholder: "18, 40, 65", onchange: () => {
        const limits = box.value.split(/[;,\s]+/).filter(Boolean).map(Number);
        if (limits.length && limits.every(Number.isFinite)) return regroup(at, { limits });
        return tell("Type numbers with commas between them, such as 18, 40, 65.", true);
      } });
      parts.push(box);
    }
    if (way === "every") {
      parts.push(h("span", { class: "grouping-ways" }, "every", number("number", "Length of a step", 1, 1000), select(UNITS.filter((u) => !(about?.days && ["minute", "hour"].includes(u))).map((u) => [u, one.number > 1 ? `${u}s` : u]), one.unit ?? "day", (unit) => regroup(at, { unit, week: undefined }), name("Unit of the steps"))));
      if (one.unit === "week") parts.push(select([["monday", "from Monday"], ["sunday", "from Sunday"]], one.week ?? "monday", (week) => regroup(at, { week }), name("First day of the week")));
    }
    if (kind === "text" && way === "each") parts.push(button(one.together ? `${plural(Object.keys(one.together).length, "group")} of values…` : "Put values together…", () => togetherDialog(app, state.table, column, one.together, (together) => regroup(at, { together: together ?? undefined })), "text", name("Put values together")));
    if (way === "every" || RANGES.includes(way) || (way === "each" && about?.listed)) parts.push(tick(way === "every" ? "Keep empty steps" : way === "each" ? "Keep categories without rows" : "Keep empty ranges", checkbox(Boolean(one.empty), { onchange: (e) => regroup(at, { empty: e.target.checked || undefined }) })));
    if (about?.blank || one.blanks === false) parts.push(tick(`Leave out rows without ${column}`, checkbox(one.blanks === false, { onchange: (e) => regroup(at, { blanks: e.target.checked ? false : undefined }) })));
    parts.push(button("Remove", () => change({ by: state.by.toSpliced(at, 1) }, true), "text", { "aria-label": `Do not group by ${column}` }));
    const ranges = about?.ranges ?? [], seen = ranges.slice(0, SHOWN).map((r) => `${r.label} (${num(r.rows)})`).join(", ");
    const words = [seen && `${seen}${ranges.length > SHOWN ? ` and ${ranges.length - SHOWN} more` : ""}.`, about?.says].filter(Boolean).join(" ");
    return h("tr", { "data-column": column }, h("th", { scope: "row" }, column), h("td", { class: "what" }, kind === "date" && about?.days ? "Date" : KINDS[kind] ?? ""), h("td", null, h("div", { class: "grouping-ways" }, parts), words && h("small", null, words)));
  }
  function drawGrouping() {
    const used = state.by.map((k) => k.column), dates = all().filter((c) => kindOf(c) === "date");
    const free = all().filter((c) => !used.includes(c) || dates.includes(c)); // a date can give the month and the weekday
    const more = select([["", state.by.length ? "Group by another column…" : "Choose a column…"], ...free], "", (c) => c && change({ by: [...state.by, { column: c, ...(used.includes(c) && { way: "weekday" }) }] }, true), { "aria-label": state.by.length ? "Group by another column" : "Group by this column" });
    const per = known?.groups?.by.map((b) => b.per), title = state.by.length ? `One row for each ${joined(per?.length === state.by.length ? per : used)}` : "What does one row stand for?";
    const told = state.by.map(({ column, way, number: n, unit, limits, size, parts }) => (way === "every" ? `every ${n > 1 ? `${n} ${unit}s` : unit}` : way === "limits" ? `${column} ${(limits ?? []).join(", ")}` : way === "width" && size ? `${column} each ${size}` : way === "equal" && parts ? `${column} in ${parts} ranges` : column)).join(" · ");
    grouping.replaceChildren(section({ title, key: state.by.length ? "One row for each" : title, brief: told }, null, h("p", null, `From the table ${state.table}, ${plural(tables[state.table].rows, "row")}.`),
      state.by.length > 0 && h("table", { class: "summaries groupings", "aria-label": "What one row stands for" }, h("thead", null, h("tr", null, ["Column", "What it is", "Groups"].map((t) => h("th", { scope: "col" }, t)))), h("tbody", null, state.by.map(line))),
      !state.by.length && h("p", null, "Such as each machine, each hour, or ranges of an age. Several columns together give one row for each combination."), h("div", { class: "grouping-ways" }, more)));
  }

  function drawAdding() {
    const info = known.links[0], now = { on: info.on ?? state.by.filter((k) => k.way === "each").map((k) => [k.column, k.column]), dated: null, until: null, age: true, measures: state.measures, own: state.own, order: state.order };
    list = summaryList(app, { info, now, timed: false, change: ({ measures, own, order }) => change({ measures, own, order }), given: recipe, equation: (text) => equation({ text }),
      suggest: () => {
        adding.replaceChildren();
        change({ measures: null, order: null });
      },
      values: async (column) => app.act("column_values", { table: state.table, column }) });
    adding.replaceChildren(list.node);
    if (reopen) list.write(reopen);
    reopen = null;
  }

  // ---- what comes out

  function said() {
    const { groups } = found, sizes = groups.usual != null && `A group usually has ${plural(groups.usual, "row")}, at least ${num(groups.smallest)} and at most ${num(groups.largest)}.`;
    return [h("section", null, h("p", { class: "lead" }, found.sentence), sizes && h("p", null, sizes), groups.fewest?.length > 0 && h("p", null, h("b", null, "Smallest groups: "), groups.fewest.map((g) => `${g.group} (${num(g.rows)})`).join("; ")), found.notes.map((n) => notice(n.weight > 1 ? "warn" : "beside", n.text)))];
  }
  const tryEquations = async (equations) => (await app.act("try_equations", { ...recipe(), sample: { how: "first", rows: 100 }, equations })).equations;
  const setEquations = (equations) => change({ equations });
  const equation = (more = {}) => {
    if (!found?.preview) return toast("Wait until the result is shown.");
    const { columns, kinds } = found.preview;
    return equationDialog(app, { columns, kinds, all: state.equations, check: tryEquations, done: setEquations, ...more });
  };
  function preview() {
    if (!found.preview) return [];
    const { columns, rows, about, notes } = found.preview, cells = columns.map((k) => {
      const number = rows.some((r) => typeof r[k] === "number");
      const whole = number && rows.every((r) => r[k] == null || Number.isInteger(r[k])), moment = rows.some((r) => MOMENT.test(r[k] ?? ""));
      return { key: k, num: number, render: whole ? (r) => plain(r[k]) : moment ? (r) => plain(r[k]?.replace(MOMENT, "$1")) : null };
    });
    return [section({ title: "The result", brief: `${plural(found.rows ?? rows.length, "row")}, ${plural(columns.length, "column")}` }, [button("New column from an equation…", () => equation())], h("p", null, about), equationList(found.equations ?? found.preview.equations ?? [], { change: (at) => equation({ at }), remove: (at) => setEquations(state.equations.toSpliced(at, 1)) }), notes.map((n) => notice("warn", n)), rows.length > 0 && table(cells, rows, { label: "Preview of the result" })),
      fold("For experts: the SQL behind this", h("pre", null, found.sql), h("p", null, button("Change it as SQL", () => sqlFrom(app, found.sql), "text")))];
  }

  function saving() {
    const number = h("span", { class: "number", "aria-hidden": "true" }, "3");
    if (!found?.ready) {
      if (keepAs.querySelector("form") && state.by.length) return void (keepAs.querySelector("button.main").disabled = true);
      return keepAs.replaceChildren(h("div", { class: "save-as" }, number, h("small", null, "Save: possible as soon as there is a result.")));
    }
    const wanted = `${state.table}_by_${state.by.map((k) => k.column).join("_")}`.replace(/[^A-Za-z0-9 _-]+/g, "_").slice(0, 60), { rows } = found;
    let free = wanted;
    for (let i = 2; tables[free]; i++) free = `${wanted}_${i}`;
    const typing = document.activeElement?.tagName === "INPUT" && keepAs.contains(document.activeElement) ? document.activeElement.selectionStart : null;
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
      hint.textContent = replaces ? `${from} gets ${plural(rows, "row")} and keeps its settings. Type another name to keep both.` : `${plural(rows, "row")}. ${state.table} stays as it is.`;
    };
    words();
    if (typing == null) return;
    name.focus({ preventScroll: true });
    name.setSelectionRange(typing, typing);
  }

  drawGrouping();
  look();
  return split([
    h("div", { class: "part" }, step(1, "What do you want?", h("span", null, "Summarize one table")), wants("groups", (how) => app.go("data", { view: "combine", how, table: state.table }))),
    h("div", { class: "part" }, step(2, "Which table?", using), field("Table", select(names.filter((n) => n !== from), state.table, (name) => {
      known = null;
      change({ ...FRESH, table: name }, true);
    }))),
    keepAs,
  ], [jumps([["Groups", grouping], ["Summaries", adding], ["Result", first]]), withOutcome([grouping, adding], [status, answer, first])]);
}
