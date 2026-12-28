// Columns to rows, and rows to columns: the choices on the left, five rows before and after on the right.
import { ApiError, button, byProject, checkbox, empty, field, fold, form, h, input, notice, num, picks, plural, problem, section, select, split, step, table, tell, tick, toast } from "./core.js";
import { brief, columnPicker } from "./columns.js";
import { wants } from "./pages-combine.js";
import { sqlFrom } from "./pages-sql.js";

const SUMMARIES = [["", "Choose…"], ["first", "The first one"], ["average", "Their average"], ["total", "Their total"], ["lowest", "The lowest"], ["highest", "The highest"]];
const FRESH = { families: {}, counter: "", drop_blank: false, row: null, names: "", values: [], summary: "", most: 200 };
// What was chosen stays while the app is open, also when the page is drawn anew.
const drafts = byProject(new Map());
/** Whether closing the tab would lose choices that somebody began. */
export const unsavedShape = () => [...drafts.values()].some((one) => one.touched);

const cell = (v) => (v == null ? h("i", null, "blank") : typeof v === "number" ? (Number.isInteger(v) ? String(v) : num(v)) : String(v));
const looks = (title, { columns, rows }) => section(title, null, table(columns.map((k) => ({ key: k, num: rows.some((r) => typeof r[k] === "number"), render: (r) => cell(r[k]) })), rows, { label: title }));

export function reshapePage(app) {
  const { tables } = app.view, names = Object.keys(tables), from = tables[app.query.from]?.options.reshape ? app.query.from : null, made = from && tables[from].options.reshape;
  const key = JSON.stringify([app.id, from]);
  let state = drafts.get(key);
  if (!state || !tables[state.table]) {
    state = { ...FRESH, table: names.includes(app.query.table) ? app.query.table : names[0], way: "rows" };
    if (made && tables[made.table]) state = { ...state, ...made, summary: made.summary ?? "", names: made.names ?? "", values: made.values ?? [], families: made.families ?? {} };
    drafts.set(key, state);
  } else if (!state.touched && !from && tables[app.query.table]) state.table = app.query.table;

  const settings = h("div", { class: "part" }), using = h("span"), status = h("div", { role: "status", class: "working" }), answer = h("div", { class: "says" }), keepAs = h("div", { class: "stay" });
  const rowwise = () => state.way === "rows";
  const complete = () => (rowwise() ? Object.keys(state.families).length > 0 : Boolean(state.names && state.values.length));
  const recipe = () => ({ table: state.table, way: state.way, ...(rowwise() ? { families: complete() ? state.families : null, counter: state.counter.trim() || null, drop_blank: state.drop_blank }
    : { row: state.row, names: state.names || null, values: state.values.length ? state.values : null, summary: state.summary || null, most: state.most }) });

  let asked = 0, timer = null, stop = null, found = null, listed = null, typed = null;
  /** `anew`: other settings belong to this choice, so they are drawn again. */
  function change(update, anew = false) {
    Object.assign(state, update, { touched: true });
    if (anew) {
      listed = null;
      settings.replaceChildren();
    }
    look(anew ? 0 : 400);
  }
  function look(wait = 0) {
    const mine = ++asked;
    clearTimeout(timer);
    stop?.();
    stop = found = null;
    using.textContent = state.table;
    saving();
    answer.style.opacity = 0.45;
    const say = (text, cancel) => {
      if (mine !== asked) return cancel?.();
      stop = cancel;
      status.replaceChildren(...(text ? [h("p", { class: "stage" }, `${text}…`)] : []));
    };
    timer = setTimeout(async () => {
      try {
        if (!settings.children.length) {
          listed = await app.run("reshape", { table: state.table, way: state.way }, "Look at the columns", { say, always: true });
          if (mine !== asked || !listed) return;
          state.row ??= listed.recipe.row ?? null;
          drawSettings();
        }
        const result = complete() ? await app.run("reshape", recipe(), "Try a new shape", { say, always: true }) : listed;
        if (mine !== asked || !result) return;
        found = result;
        answer.replaceChildren(...shown());
        tell(found.sentence);
      } catch (error) {
        if (mine !== asked) return;
        answer.replaceChildren(problem(error));
        tell(error.message);
        if (!settings.children.length) settings.replaceChildren(step(3, "Which columns?", h("span", null, "Not chosen yet")));
      } finally {
        if (mine === asked) {
          stop = null;
          status.replaceChildren();
          answer.style.opacity = 1;
          crowd.hidden = !(found?.crowded || state.summary);
          saving();
        }
      }
    }, wait);
  }

  // ---- left: the choices

  const crowd = h("div", { class: "form", hidden: true });
  function drawSettings() {
    const chosen = h("span"), columns = [...Object.keys(tables[state.table].types), ...tables[state.table].derived];
    const words = () => (chosen.textContent = !complete() ? "Not chosen yet" : rowwise() ? brief(Object.keys(state.families)) : `${brief(state.values)} per ${state.names}`);
    if (rowwise()) {
      const naming = h("div", { class: "form" });
      const renaming = () => naming.replaceChildren(...listed.found.filter((f) => state.families[nameOf(f)]).map((f) => {
        const own = input(nameOf(f), { maxlength: 64, onchange: () => {
          const now = own.value.trim() || f.name;
          if (now !== nameOf(f) && state.families[now]) return (own.value = nameOf(f));
          change({ families: Object.fromEntries(Object.entries(state.families).map(([n, c]) => [same(c, f.columns) ? now : n, c])) });
        } });
        return field(`Name for ${f.name}`, own);
      }));
      const nameOf = (f) => Object.keys(state.families).find((n) => same(state.families[n], f.columns)) ?? f.name;
      const boxes = listed.found.map((f) => tick([f.name, " ", h("small", null, `${plural(f.columns.length, "column")}, ${f.columns[0]} to ${f.columns.at(-1)}`)], checkbox(Boolean(state.families[nameOf(f)]), { onchange: (e) => {
        const families = { ...state.families };
        if (e.target.checked) families[f.name] = f.columns;
        else delete families[nameOf(f)];
        change({ families });
        renaming();
        words();
      } })));
      const counter = input(state.counter, { maxlength: 64, placeholder: "number", onchange: () => change({ counter: counter.value }) });
      renaming();
      settings.replaceChildren(step(3, "Which columns?", chosen),
        boxes.length ? h("fieldset", { class: "form", "aria-label": "Which columns go into rows?" }, boxes) : h("p", null, "None of the columns differ only in a number."),
        ...(boxes.length ? [field("Name for the number", counter, "Such as visit. It says which column a row came from."),
          tick("Leave out rows where all of them are blank", checkbox(state.drop_blank, { onchange: (e) => change({ drop_blank: e.target.checked }) })), fold("Names of the new columns", naming)] : []));
    } else {
      const row = columnPicker("What is one row about?", columns, state.row ?? [], { hint: "Such as the patient. Each combination of these gets one row." });
      row.addEventListener("change", () => change({ row: row.chosen }));
      const values = columnPicker("What fills the new columns?", columns, state.values);
      values.addEventListener("change", () => {
        change({ values: values.chosen });
        words();
      });
      const per = select([["", "Choose…"], ...columns.map((c) => [c, c])], state.names, (names) => {
        change({ names });
        words();
      });
      const most = input(state.most, { type: "number", min: 1, max: 1000, onchange: () => change({ most: Math.min(1000, Math.max(1, Math.round(Number(most.value)) || 200)) }) });
      crowd.replaceChildren(field("When several values fall into one place, take", select(SUMMARIES, state.summary, (summary) => change({ summary }))));
      settings.replaceChildren(step(3, "Which columns?", chosen), field("Make one column per value of", per, "Such as visit or test."), values, row, crowd, fold("More settings", field("New columns allowed", most, "Up to 1,000.")));
    }
    words();
  }

  function saving() {
    const number = h("span", { class: "number", "aria-hidden": "true" }, "4");
    const old = keepAs.querySelector("form");
    if (!found?.ready) {
      if (old && complete()) return void (keepAs.querySelector("button.main").disabled = true);
      return keepAs.replaceChildren(h("div", { class: "save-as" }, number, h("small", null, "Save: possible as soon as there is a result.")));
    }
    const wanted = `${state.table}_${rowwise() ? "long" : "wide"}`.slice(0, 60), rows = found.rows;
    let free = wanted;
    for (let i = 2; tables[free]; i++) free = `${wanted}_${i}`;
    const name = input(typed ?? from ?? free, { maxlength: 64, required: true, oninput: () => {
      typed = name.value;
      words();
    } }), hint = h("small");
    keepAs.replaceChildren(form("Save as a new table", async (say) => {
      if (!found) throw new ApiError({ title: "Wait until the new result is shown." });
      const result = await app.run("save_reshape", { name: name.value, ...recipe() }, `Save ${name.value}`, { say, at: app.address("data", { table: name.value }) });
      if (!result) return;
      drafts.delete(key);
      toast(`Saved ${result.table} with ${plural(result.rows, "row")}.`);
      app.go("data", { table: result.table });
    }, h("label", { class: "save-as" }, number, h("span", null, "Table name"), name), hint));
    const words = () => {
      const replaces = name.value === from;
      keepAs.querySelector("button.main").textContent = replaces ? `Replace ${from}` : "Save as a new table";
      hint.textContent = replaces ? `${from} gets all ${plural(rows, "row")} and keeps its settings. Type another name to keep both.` : `${state.table} stays as it is.`;
    };
    words();
  }

  // ---- right: what becomes of the table

  function shown() {
    const warnings = found.warnings.map((w) => notice("warn", w));
    if (!found.ready) return found.crowded ? [h("p", { class: "lead" }, found.sentence), ...warnings]
      : [empty(rowwise() ? "Which columns belong in rows?" : "Which column gives the names?", h("p", null, !rowwise() ? "Choose it on the left, and what fills the new columns. You will see the result here before anything is saved."
        : listed.found.length ? "Tick them on the left. You will see the result here before anything is saved." : `${found.sentence} Choose another table, or go the other way.`))];
    const person = Object.keys(found.roles)[0];
    return [h("section", null, h("p", { class: "lead" }, found.sentence),
      h("p", null, `${plural(found.rows_before, "row")} and ${plural(found.columns_before, "column")} become ${plural(found.rows, "row")} and ${plural(found.columns_after, "column")}.`),
      person && h("p", null, h("small", null, `${person} gets the use Group, so all rows of one ${person} stay on the same side of a split.`)), ...warnings),
    looks("Before", found.before), looks("After", found.after),
    fold("For experts: the SQL behind this", h("pre", null, found.sql), h("p", null, button("Change it as SQL", () => sqlFrom(app, found.sql), "text")))];
  }

  look();
  const way = picks("Which way?", "way", [["rows", "Make one row per number", "One row for each of visit_1 to visit_40"], ["columns", "Make one column per value", "The way back: one row per patient again"]], state.way, (to) => change({ way: to }, true));
  return split([
    h("div", { class: "part" }, step(1, "What do you want?", h("span", null, "Turn columns into rows, or back")), wants("reshape", (how) => app.go("data", { view: "combine", how, table: state.table }))),
    h("div", { class: "part" }, step(2, "Which table?", using), field("Table", select(names, state.table, (name) => change({ ...FRESH, table: name, way: state.way }, true))), way.node),
    settings, keepAs,
  ], [status, answer]);
}
const same = (a, b) => a.length === b.length && a.every((c, i) => c === b[i]);
