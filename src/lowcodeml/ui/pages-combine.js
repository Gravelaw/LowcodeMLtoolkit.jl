// Combining tables without SQL: numbered choices on the left, and a live picture and preview on the right.
import { ApiError, button, checkbox, empty, field, fold, form, h, input, notice, num, plural, problem, s, section, select, split, step, table, tick, toast } from "./core.js";
import { bars, chart, legendOf, shares } from "./charts.js";
import { sqlFrom } from "./pages-sql.js";

const WORDS = { average: "average", total: "total", lowest: "lowest", highest: "highest", median: "median", spread: "spread (SD)", different: "how many different", most_common: "most common" };
const LATER = { on: null, repeats: null, measures: null, columns: null, loose: false, alike: null };
const SAMPLE = { how: "first", rows: 100, seed: 0, column: null, values: [] }, FEWEST = 100, MOST = 10000, PAGE = 100;
// What was chosen stays while the app is open, also when the page is drawn anew.
const drafts = new Map();

const plainNumber = (v) => (v == null ? h("i", null, "missing") : Number.isInteger(v) ? String(v) : num(v)); // ids and years are not amounts
const joined = (names) => (names.length < 2 ? names.join("") : `${names.slice(0, -1).join(", ")} and ${names.at(-1)}`);

/** Many rows, a page at a time, because a browser is slow with thousands of them at once. */
function pages(columns, rows, label) {
  const box = h("div"), from = (at) => {
    const last = Math.min(at + PAGE, rows.length);
    box.replaceChildren(table(columns, rows.slice(at, last), { label }), ...(rows.length > PAGE ? [h("div", { class: "row" },
      button("Back", () => from(at - PAGE), "", { disabled: at === 0 }), h("span", { role: "status" }, `Rows ${num(at + 1)} to ${num(last)} of ${num(rows.length)}`), button("Next", () => from(last), "", { disabled: last === rows.length }))] : []));
  };
  from(0);
  return box;
}

/** Two small tables and what becomes of them. */
function picture(how) {
  const block = (x, y, width, height, tone) => s("rect", { x, y, width, height, rx: 2, fill: `var(${tone})` });
  const lines = (x, y, rows, tone) => Array.from({ length: rows }, (_, i) => block(x, y + i * 7, 24, 5, tone));
  return s("svg", { viewBox: "0 0 120 40", width: 120, height: 40, "aria-hidden": "true" },
    how === "columns" ? [lines(0, 7, 4, "--c1"), lines(30, 7, 4, "--c2"), lines(70, 7, 4, "--c1"), lines(95, 7, 4, "--c2")]
      : [lines(0, 0, 2, "--c1"), lines(0, 24, 2, "--c2"), lines(83, 7, 2, "--c1"), lines(83, 21, 2, "--c2")],
    s("path", { d: "M58,20h6m-3,-3l3,3l-3,3", stroke: "var(--soft)", fill: "none", "stroke-width": 1.5 }));
}

export function combinePage(app) {
  const { tables } = app.view, names = Object.keys(tables);
  if (names.length < 2) return empty("One more table is needed", h("p", null, "This needs two tables. Press “Add data…” in the menu, where you can add several files at once, then come back."));
  const from = tables[app.query.from]?.options.combine ? app.query.from : null;
  const under = (app.query.under ?? "").split(",").filter((n) => tables[n]); // files that were just added together
  const key = JSON.stringify([app.id, from, under]);
  let state = drafts.get(key);
  if (!state || [state.base, ...state.tables].some((n) => n && !tables[n])) {
    const base = names.includes(app.query.table) ? app.query.table : names[0];
    state = { how: "columns", keep: "all", base, tables: names.length === 2 ? names.filter((n) => n !== base) : [], sample: SAMPLE, ...LATER, ...(under.length > 1 ? { how: "rows", tables: under } : {}), ...(from ? tables[from].options.combine : {}) };
    if (from && [state.base, ...state.tables].some((n) => n && !tables[n])) state = { ...state, base: names[0], tables: [], ...LATER };
    drafts.set(key, state);
  } else if (!from && app.query.table && tables[app.query.table] && state.base !== app.query.table && !state.tables.length) state.base = app.query.table;

  const pick = h("div", { class: "form" }), match = h("div", { class: "form" }), status = h("div", { role: "status", class: "working" }), answer = h("div", { class: "says" }), adding = h("div"), trying = h("div"), first = h("div", { class: "says" }), keepAs = h("div", { class: "part" });
  const complete = () => (state.how === "rows" ? state.tables.length > 1 : state.base && state.tables.length > 0);
  const columnsOf = (name) => [...Object.keys(tables[name].types), ...tables[name].derived].map((c) => c.toLowerCase()).sort().join("\n");

  const recipe = () => {
    const { sample, ...rest } = state;
    return { ...rest, base: state.how === "rows" ? null : state.base };
  };
  /** The rows to show. Until a value is typed, these are the first ones. */
  const wanted = () => {
    const { how, rows, seed, column, values } = state.sample;
    return how !== "chosen" ? { how, rows, seed } : values.length ? { how, rows, column, values } : { how: "first", rows };
  };

  // ---- asking for the result, again after every change

  let asked = 0, timer = null, stop = null, found = null, typed = null;
  /** `anew`: the tables or the match changed, so the choices below them are suggested again. */
  function change(update, anew = false) {
    Object.assign(state, update);
    if (anew) {
      found = null;
      drawMatch();
      adding.replaceChildren();
      trying.replaceChildren();
    }
    look(anew ? 150 : 500);
  }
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
    saving();
    if (!complete()) {
      status.replaceChildren();
      first.replaceChildren();
      trying.replaceChildren();
      for (const node of [answer, first]) node.style.opacity = 1;
      answer.replaceChildren(empty(state.how === "rows" ? "Which tables belong under each other?" : "Which table has the other columns?", h("p", null, state.how === "rows" ? "Tick the tables that hold the same kind of rows, such as one file per year." : `Tick the table whose columns you want to add to ${state.base}. You will see the result here before anything is saved.`)));
      return;
    }
    for (const node of [answer, first]) node.style.opacity = 0.45;
    timer = setTimeout(async () => {
      const say = saying(mine);
      say("Working out the result");
      try {
        const result = await app.run("combine", { ...recipe(), sample: wanted() }, "Combine tables", { say, always: true });
        if (mine !== asked) return;
        if (!result) return;
        found = result;
        const guessed = !state.on || !state.repeats;
        Object.assign(state, result.recipe, { base: state.base });
        if (guessed || !match.querySelector("select")) drawMatch();
        if (guessed || !adding.children.length) drawAdding();
        if (!result.ready) trying.replaceChildren();
        else if (!trying.children.length) drawTrying();
        answer.replaceChildren(...shown().flat());
        first.replaceChildren(...preview());
      } catch (error) {
        if (mine !== asked) return;
        answer.replaceChildren(problem(error));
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
      now.preview = result;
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

  function drawPick() {
    const others = names.filter((n) => n !== from && (state.how === "rows" || n !== state.base));
    const alike = state.tables.length ? others.filter((n) => !state.tables.includes(n) && columnsOf(n) === columnsOf(state.tables[0])) : [];
    const chosen = (list) => {
      // What was chosen for one year still holds when another year is added.
      const there = new Set(list.flatMap((n) => columnsOf(n).split("\n")));
      const used = [...(state.on ?? []).map(([, b]) => b), ...Object.keys(state.measures ?? {}), ...(state.columns ?? [])];
      const fits = state.on?.length && list.length && used.every((c) => there.has(c.toLowerCase()));
      const summary = fits && state.repeats === "each" ? { repeats: null } : {}; // more tables can mean several rows for one match
      change(fits ? { tables: list, alike: null, ...summary } : { tables: list, ...LATER }, true);
      drawPick();
    };
    pick.replaceChildren(
      state.how === "columns" && field("Start from", select(names.filter((n) => n !== from), state.base, (base) => {
        change({ base, tables: state.tables.filter((n) => n !== base), sample: { ...state.sample, column: null, values: [] }, ...LATER }, true);
        drawPick();
      }), "Its rows are the rows of the result."),
      h("fieldset", null, h("legend", null, state.how === "columns" ? "Add columns from" : "Put under each other"),
        others.map((n) => tick([n, h("small", null, ` ${plural(tables[n].rows, "row")}`)], checkbox(state.tables.includes(n), { onchange: (e) => chosen(others.filter((o) => (o === n ? e.target.checked : state.tables.includes(o)))) })))),
      alike.length > 0 && h("div", { class: "form" }, h("small", null, `${joined(alike)} ${alike.length === 1 ? "has" : "have"} the same columns as ${state.tables[0]}.`), button(`Use ${alike.length === 1 ? "it" : "them"} too`, () => chosen(others.filter((n) => state.tables.includes(n) || alike.includes(n))), "text")),
      state.how === "columns" && state.tables.length > 1 && h("small", null, "Tables of one kind are put under each other first, then matched."));
    for (const node of [...pick.childNodes]) if (node.nodeType === 3) node.remove(); // "false" of a part that is not shown
  }

  function drawMatch() {
    if (state.how === "rows") return match.replaceChildren();
    if (!found?.options) return match.replaceChildren(h("div", { class: "part" }, step(3, "Match rows"), h("small", null, "The columns that belong together are suggested once you tick a table.")));
    const { left, right, other } = found.options;
    const pairs = state.on?.length ? state.on : [["", ""]];
    const drawn = (on) => {
      const full = on.filter(([a, b]) => a && b);
      hint.textContent = `Left: ${state.base}. Right: ${other}.`;
      if (full.length) change({ on: full, repeats: null, measures: null, columns: null }, false);
      const again = found;
      found = again ?? { options: { left, right, other } };
      pairsBox.replaceChildren(...rows(on));
      found = again;
    };
    const rows = (on) => [on.map(([a, b], i) => h("div", { class: "match" },
      select([["", "Choose…"], ...Object.keys(left)], a, (v) => drawn(on.with(i, [v, b || (v in right ? v : "")])), { "aria-label": `Column of ${state.base}, match ${i + 1}` }), h("span", null, "="),
      select([["", "Choose…"], ...Object.keys(right)], b, (v) => drawn(on.with(i, [a || (v in left ? v : ""), v])), { "aria-label": `Column of ${other}, match ${i + 1}` }),
      on.length > 1 && button("Remove", () => drawn(on.toSpliced(i, 1)), "text", { "aria-label": `Remove match ${i + 1}` }))),
    button("+ Also match on…", () => pairsBox.replaceChildren(...rows([...on, ["", ""]]).flat()), "text")].flat();
    const pairsBox = h("div", { class: "form" }, rows(pairs));
    const text = pairs.some(([a, b]) => left[a] === "text" && right[b] === "text");
    const hint = h("small", null, `Left: ${state.base}. Right: ${other}. ${found.ready && found.suggested ? "Suggested, because the names and values fit. Change it if it is wrong." : ""}`);
    const parts = [h("div", { class: "part" }, step(3, "Match rows where"), hint, pairsBox,
      text && tick("Ignore capitals and spaces", checkbox(state.loose, { onchange: (e) => change({ loose: e.target.checked }) })))];
    if (found.ready) {
      const keys = joined(pairs.map(([a]) => a));
      if (found.right.most > 1) parts.push(h("div", { class: "part" }, h("h3", null, "Several rows for one match"), h("small", null, `One ${keys} has up to ${num(found.right.most)} rows in ${other}.`),
        radios("Several rows for one match", state.repeats, [["summary", ["Summarize them. No row is repeated.", h("br"), h("small", null, "Choose what to calculate on the right.")]], ["each", `Keep them all. Rows of ${state.base} are repeated.`]], (repeats) => {
          adding.replaceChildren();
          change({ repeats, measures: null, columns: null });
        })));
      parts.push(h("div", { class: "part" }, h("h3", null, `Rows of ${state.base} without a match`),
        radios("Rows without a match", state.keep, [["all", "Keep them, with blanks"], ["matching", "Leave them out"]], (keep) => change({ keep }))));
    }
    match.replaceChildren(...parts);
  }

  function saving() {
    if (!found?.ready) return keepAs.replaceChildren(step(state.how === "rows" ? 3 : 4, "Save"), h("small", null, "Possible as soon as the result is shown on the right."));
    const name = input(typed ?? from ?? suggestion(), { maxlength: 64, required: true, oninput: () => {
      typed = name.value;
      words();
    } });
    const hint = h("small");
    keepAs.replaceChildren(step(state.how === "rows" ? 3 : 4, "Save"), form("Save as a new table", async (say) => {
      if (!found) throw new ApiError({ title: "Wait until the new result is shown." });
      const result = await app.run("save_combine", { name: name.value, ...recipe() }, `Save ${name.value}`, { say, at: app.address("data", { table: name.value }) });
      if (!result) return;
      drafts.delete(key);
      toast(`Saved ${result.table} with ${plural(result.rows, "row")}.`);
      app.go("data", { table: result.table });
    }, field("Table name", name), hint));
    const words = () => {
      const replaces = name.value === from;
      keepAs.querySelector("button.main").textContent = replaces ? `Replace ${from}` : "Save as a new table";
      hint.textContent = replaces ? `The table ${from} gets all ${plural(found.rows, "row")} of this result. Settings you made on it stay. Type another name to keep both.` : `This makes a new table with all ${plural(found.rows, "row")}, not only the sample. ${joined([state.how === "rows" ? null : state.base, ...state.tables].filter(Boolean))} stay as they are.`;
    };
    words();
  }
  function suggestion() {
    const wanted = (state.how === "rows" ? `${found.label ?? state.tables[0]}_all` : `${state.base}_${found.options.other}`).replace(/[^A-Za-z0-9 _-]+/g, "_").slice(0, 60);
    let name = wanted;
    for (let i = 2; tables[name]; i++) name = `${wanted}_${i}`;
    return name;
  }

  // ---- right: what the data says

  function shown() {
    const keep = (extra) => app.keep({ title: `Combined: ${joined([state.base, ...state.tables].filter(Boolean))}`, text: found.sentence, scope: found.scope.note, notes: found.warnings, code: found.sql, ...extra });
    if (found.kinds) return [h("section", null, h("p", { class: "lead" }, found.sentence), h("p", null, "Which one first? Save the result, then start from it to add the next one."),
      h("div", { class: "row" }, found.kinds.map((kind) => button(`Add ${joined(kind)}`, () => {
        change({ tables: kind, ...LATER }, true);
        drawPick();
      }))),
      h("p", null, button("They hold the same kind of rows. Put them under each other first.", () => change({ alike: true }, true), "text")))];
    const parts = [h("section", null, h("p", { class: "lead" }, found.sentence), found.warnings.map((w) => notice("warn", w, found.would_match > 0 && w.includes("if capitals") && button("Match them too", () => {
      change({ loose: true });
      match.replaceChildren();
    }, "text"))))];
    if (state.how === "rows") {
      const rows = found.tables.map((t) => ({ label: t.table, value: t.rows }));
      parts.push(chart({ title: "Rows from each table", keep, svg: bars("Rows from each table", rows), data: { columns: [{ key: "label", label: "table" }, { key: "value", label: "rows", num: true }], rows } }));
      if (found.partly.length) parts.push(fold("Columns that are not in every table", table([{ key: "column", label: "Column" }, { key: "missing", label: "Missing in", wrap: true }], found.partly.map((p) => ({ column: p.column, missing: joined(p.missing_in) })))));
    } else if (found.left) {
      const sides = [found.left, found.right];
      const blank = sides.some((x) => x.blank), title = "How many rows find a match";
      const kinds = [["Match", "--c1", "matched"], ["No match", "--c-rest", "alone"], ...(blank ? [["Nothing to match on", "--c2", "blank"]] : [])];
      const data = { columns: [{ key: "table" }, { key: "rows", num: true }, ...kinds.map(([label, , k]) => ({ key: k, label: label.toLowerCase(), num: true }))], rows: sides };
      parts.push(section("What matches", null,
        chart({ title, keep, legend: legendOf(kinds), svg: shares(title, sides.map((x) => ({ label: x.table, total: x.rows, parts: kinds.map(([label, tone, k]) => ({ label, tone, value: x[k] })) }))), data }),
        h("div", null, sides.map((x) => x.examples.length > 0 && h("p", null, h("b", null, `Only in ${x.table}: `), `${joined(x.examples)}${x.keys - x.matched_keys > x.examples.length ? `, and ${num(x.keys - x.matched_keys - x.examples.length)} more` : ""}`)))));
    }
    return parts;
  }

  function preview() {
    const parts = [];
    if (found.preview) {
      const { columns, rows } = found.preview, list = columns.map((k) => {
        const number = rows.some((r) => typeof r[k] === "number");
        return { key: k, num: number, render: number && rows.every((r) => r[k] == null || Number.isInteger(r[k])) ? (r) => plainNumber(r[k]) : null };
      });
      parts.push(section("The result for these rows", null, h("p", null, found.preview.about), found.preview.notes.map((n) => notice("warn", n)), rows.length > 0 && pages(list, rows, "Preview of the result")));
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
    const all = state.how === "columns" ? Object.keys(found.options.left) : found.columns;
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
    trying.replaceChildren(section("Try it on a sample", null, h("p", null, h("small", null, "The sample is only for looking. The saved table gets all rows.")),
      radios("Rows of the sample", sample.how, [["first", `The first ${what}`], ["random", `Random ${what}`], ["chosen", "Rows with certain values, such as a few names"]], (how) => {
        fit(how);
        set({ how });
      }), looking, h("div", { class: "row" }, field("How many rows", rows, `From ${FEWEST} to ${num(MOST)}`), other)));
    fit(sample.how);
  }

  /** Which columns the other table gives. It stays on screen while the result is worked out again. */
  function drawAdding() {
    if (state.how === "rows" || !found?.ready) return adding.replaceChildren();
    const { right, fits, other } = found.options, used = new Set(state.on.map(([, b]) => b));
    const columns = Object.keys(right).filter((c) => !used.has(c));
    if (state.repeats === "summary") {
      const measures = { ...state.measures }, all = Object.keys(WORDS);
      const toggle = (c, m, on) => {
        const now = all.filter((x) => (x === m ? on : measures[c]?.includes(x)));
        now.length ? (measures[c] = now) : delete measures[c];
        change({ measures: { ...measures } });
      };
      adding.replaceChildren(section(`How to summarize ${other}`, null, h("p", null, h("small", null, `Each tick becomes one new column. The number of rows is always added.`)),
        table([{ key: "column", label: "Column" }, ...all.map((m) => ({ key: m, label: WORDS[m], render: (r) => fits[r.column].includes(m) ? checkbox(measures[r.column]?.includes(m), { "aria-label": `${WORDS[m]} of ${r.column}`, onchange: (e) => toggle(r.column, m, e.target.checked) }) : h("i", { "aria-hidden": "true" }, "–") }))], columns.map((column) => ({ column })), { label: `How to summarize ${other}` })));
    } else {
      const chosen = new Set(state.columns ?? columns);
      adding.replaceChildren(section(`Columns to add from ${other}`, null, h("fieldset", { class: "across", "aria-label": `Columns to add from ${other}` }, columns.map((c) => tick(c, checkbox(chosen.has(c), { onchange: (e) => {
        e.target.checked ? chosen.add(c) : chosen.delete(c);
        change({ columns: columns.filter((x) => chosen.has(x)) });
      } }))))));
    }
  }

  drawPick();
  drawMatch();
  look();
  return split([
    h("div", { class: "part" }, step(1, "What do you want?"), h("fieldset", { class: "form", "aria-label": "What do you want?" },
      [["columns", "Add columns from another table", "The same people or things, with more facts about each"], ["rows", "Put tables under each other", "The same columns, with more rows: a file per year"]].map(([how, label, hint]) =>
        h("label", { class: "pick" }, h("input", { type: "radio", name: "how", checked: state.how === how, onchange: () => {
          change({ how, base: state.base ?? names[0], tables: [], sample: { ...state.sample, column: null, values: [] }, ...LATER }, true);
          drawPick();
        } }), h("b", null, label), " ", h("small", null, hint), picture(how))))),
    h("div", { class: "part" }, step(2, "Which tables?"), pick), match, keepAs,
  ], [status, answer, adding, trying, first]);
}
