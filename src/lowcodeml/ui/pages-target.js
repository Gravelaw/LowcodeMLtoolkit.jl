// What to predict, which columns to learn from, and the test rows: one dialog with three steps, opened from the Data page.
import { button, checks, closer, dialog, field, h, input, notice, num, plural, problem, progress, select, toast } from "./core.js";
import { splitForm } from "./pages-model.js";
import { factsOf } from "./pages-data.js";

const PURPOSE = { classification: "an outcome or a category", regression: "a number", forecasting: "the next days, weeks or months" };
/** Uses that are not inputs, because the column has another job. */
const OTHER_JOBS = { id: "tells rows apart", group: "keeps rows together", time: "gives the order in time" };
/** Findings that make a column a bad input, worst first: [what is wrong, what to think about]. */
const DOUBTS = {
  answer: ["may give away the answer", "Would you know this before the outcome? If not, leave it out: scores look great now and the model fails later."],
  id: ["tells rows apart, yet goes with the answer", "The order of the rows may give the answer away."],
  identifier: ["different in almost every row", "There is nothing to learn that also holds for new rows."],
  constant: ["the same in every row", "There is nothing to learn from it."],
  empty: ["empty", "There is nothing to learn from it."],
};
const some = (names, most = 6) => `${names.slice(0, most).join(", ")}${names.length > most ? ` and ${num(names.length - most)} more` : ""}`;

export const targetOf = (info) => Object.keys(info.roles).find((c) => info.roles[c] === "target");
/** The columns a model learns from when nobody says otherwise. `feature_choice` in training.py does the same. */
export const inputsOf = (info) => [...Object.keys(info.types), ...info.derived].filter((c) => info.roles[c] === "feature" || (!info.roles[c] && info.types[c] !== "text"));

/** `at`: "target", "inputs" or "rows", the step to begin with. */
export function targetDialog(app, name, at = "target") {
  const ahead = app.view.task === "forecasting", box = h("div", { class: "form" });
  const { box: frame, close } = dialog(`Choose what to predict from ${name}`, box, [closer("Close")]);
  frame.classList.add("large");
  const steps = { target: ["What to predict", target], inputs: [ahead ? "Dates" : "Columns to learn from", ahead ? dates : inputs], rows: ["Test rows", rows] };
  const table = () => app.view.tables[name];
  let turn = 0;

  function go(step) {
    const mine = ++turn, chosen = targetOf(table());
    const body = h("div", { class: "form" });
    box.replaceChildren(h("ol", { class: "path" }, Object.entries(steps).map(([key, [words]], i) => h("li", { "aria-current": key === step ? "step" : null }, h("span", { class: "number", "aria-hidden": "true" }, String(i + 1)),
      key === step || (key !== "target" && !chosen) ? h("span", null, words) : button(words, () => go(key), "text")))), body);
    frame.scrollTop = 0;
    steps[step][1](body, () => mine === turn && frame.open).catch((error) => body.replaceChildren(problem(error)));
  }
  /** Save, then draw the page behind the dialog again, so that both show the same. */
  async function save(action, params) {
    await app.act(action, { table: name, ...params, revision: app.view.revision });
    await app.reload();
  }
  const roles = async (change) => Object.keys(change).length > 0 && save("roles", { roles: change });
  /** The button that goes on, with room for what went wrong. */
  function onward(words, act) {
    const said = h("div", { role: "alert" });
    const next = button(words, async () => {
      next.disabled = true;
      said.replaceChildren();
      try {
        await act();
      } catch (error) {
        said.replaceChildren(problem(error));
      } finally {
        next.disabled = false;
      }
    }, "main");
    return { next, node: (...more) => h("div", { class: "onward" }, h("div", { class: "row" }, next, more), said) };
  }
  const outdates = () => app.view.split?.table === name && !app.view.split.stale && h("small", null, "Test rows are already set aside. After a change here you have to set them aside again.") || "";

  // ---- 1: the column to predict

  async function target(body, here) {
    const info = table(), before = targetOf(info), types = [...Object.entries(info.types), ...info.derived.map((c) => [c, "calculated"])];
    const list = h("div", { class: "choices tall" }), guess = h("div", { class: "form" }), picked = h("b", null), { node: stage, say } = progress();
    const find = input("", { type: "search", "aria-label": "Find column", placeholder: "Find column", oninput: () => draw() });
    let chosen = before, facts = new Map(), likely = [];
    const { next, node } = onward("Next", async () => {
      if (chosen !== before) await roles({ [chosen]: "target" });
      go("inputs");
    });
    const show = () => {
      picked.textContent = chosen ? `Predict ${chosen}` : "Nothing chosen yet";
      next.disabled = !chosen;
    };
    const about = (column, type) => {
      const f = facts.get(column);
      if (!f) return type.replaceAll("_", " ");
      return f.unfit_target ?? [type.replaceAll("_", " "), `${plural(f.unique, "different value")}${f.top && f.unique <= 4 ? ` (${f.top.map((t) => t.value).join(", ")})` : ""}`, f.missing > 0 && `${f.missing_pct.toFixed(1)}% missing`].filter(Boolean).join(", ");
    };
    const choice = (column, type, why) => h("label", { class: "check" }, h("input", { type: "radio", name: "target", value: column, checked: column === chosen, disabled: !!facts.get(column)?.unfit_target && column !== before, onchange: () => {
      chosen = column;
      show();
    } }), h("span", null, h("b", null, column), " ", h("small", null, why ? `${about(column, type)}. ${why}` : about(column, type))));
    function draw() {
      const wanted = find.value.trim().toLowerCase(), hits = types.filter(([c]) => c.toLowerCase().includes(wanted));
      const first = wanted ? [] : likely.filter((l) => types.some(([c]) => c === l.column));
      guess.replaceChildren(...(first.length ? [h("h3", null, "Perhaps"), ...first.map((l) => choice(l.column, info.types[l.column] ?? "calculated", l.why)), h("small", null, "Only a guess. You know what the table is about, the app does not.")] : []));
      const rest = hits.filter(([c]) => !first.some((l) => l.column === c));
      list.replaceChildren(...(rest.length ? rest.map(([c, type]) => choice(c, type)) : [h("p", null, "No column has that in its name.")]));
    }
    body.replaceChildren(h("p", null, ahead ? "Which number do you want to know in advance?" : "Which column holds the answer you want to know in advance, for rows where you do not have it yet?"),
      stage, guess, h("div", { class: "finder" }, h("h3", null, plural(types.length, "column")), find), list,
      h("p", null, h("small", null, `This project predicts ${PURPOSE[app.view.task]}. `, h("a", { href: app.address("project") }, "Change that"), ` if you want to predict ${app.view.task === "classification" ? "an amount" : "something else"}.`)), node(picked), outdates());
    show();
    draw();
    find.focus();
    const seen = await factsOf(app, name, say);
    say("");
    if (!seen || !here()) return;
    facts = new Map(seen.columns.map((f) => [f.name, f]));
    likely = seen.likely_targets;
    const place = list.scrollTop, focused = document.activeElement;
    draw();
    list.scrollTop = place;
    if (focused?.name === "target" && !focused.isConnected) box.querySelector("input[name=target]:checked")?.focus();
  }

  // ---- 2: the columns to learn from

  async function inputs(body, here) {
    const info = table(), goal = targetOf(info), all = [...Object.keys(info.types), ...info.derived];
    const usable = all.filter((c) => c !== goal && !OTHER_JOBS[info.roles[c]]), jobs = all.filter((c) => OTHER_JOBS[info.roles[c]]);
    const { node: stage, say } = progress();
    body.replaceChildren(stage);
    let facts = new Map(), doubts = [], codes = [];
    const seen = await factsOf(app, name, say);
    if (!here()) return;
    say("");
    if (seen) {
      facts = new Map(seen.columns.map((f) => [f.name, f]));
      codes = seen.maybe_codes.filter((c) => info.types[c]);
      doubts = Object.keys(DOUBTS).map((kind) => [kind, [...new Set(seen.warnings.filter((w) => w.kind === kind && usable.includes(w.column)).map((w) => w.column))]]).filter(([, columns]) => columns.length);
    }
    const doubt = new Map(doubts.toReversed().flatMap(([kind, columns]) => columns.map((c) => [c, DOUBTS[kind][0]])));
    const note = (c) => {
      const f = facts.get(c);
      return [doubt.get(c), info.types[c] === "text" && "free text", f?.missing > 0 && `${f.missing_pct.toFixed(0)}% missing`].filter(Boolean).join(", ");
    };
    const now = new Set(inputsOf(info)), count = h("b", null), found = h("ul", { class: "found" });
    const picker = picking(usable, usable.filter((c) => now.has(c)), note, () => show());
    const { next, node } = onward("Next", async () => {
      await roles(change());
      go("rows");
    });
    /** Only what differs, so that columns nobody touched stay automatic. */
    const change = () => {
      const chosen = new Set(picker.chosen);
      return Object.fromEntries(usable.filter((c) => chosen.has(c) !== now.has(c)).map((c) => [c, !chosen.has(c) ? "ignore" : info.types[c] === "text" ? "feature" : null]));
    };
    const line = (text, why, tool) => h("li", null, h("div", null, h("b", null, text), h("small", null, why)), h("div", { class: "tools" }, tool));
    function show() {
      const chosen = new Set(picker.chosen);
      count.textContent = `Learn from ${num(chosen.size)} of ${plural(usable.length, "column")}`;
      next.disabled = !chosen.size;
      const left = doubts.map(([kind, columns]) => [kind, columns.filter((c) => chosen.has(c))]).filter(([, columns]) => columns.length);
      found.replaceChildren(...left.map(([kind, columns]) => line(`${some(columns)}: ${DOUBTS[kind][0]}`, DOUBTS[kind][1], button(columns.length > 1 ? `Leave these ${columns.length} out` : "Leave it out", () => picker.set(picker.chosen.filter((c) => !columns.includes(c))), "", { "aria-label": `Leave out ${some(columns)}` }))),
        ...(codes.length ? [line(`${plural(codes.length, "column")} may hold codes: ${some(codes)}`, "Whole numbers with few different values. A model reads them as amounts, so 3 is more than 2. That is wrong when 1, 2 and 3 stand for names.", button("Choose which are codes…", () => labels(body, codes, facts, async () => roles(change()))))] : []));
      found.hidden = !found.children.length;
    }
    body.replaceChildren(h("p", null, "A model learns ", h("b", null, goal), " from the columns you tick. Keep those you will also have for new rows."), found, picker.node,
      ...(jobs.length ? [h("small", null, `Not in the list: ${jobs.map((c) => `${c} (${OTHER_JOBS[info.roles[c]]})`).join(", ")}.`)] : []), node(count), outdates());
    show();
  }

  /** Tick the number columns that are really names, and turn them into categories in one go. */
  async function labels(body, codes, facts, first) {
    const about = (c) => {
      const f = facts.get(c);
      return `${f.unique} different values, ${num(f.min)} to ${num(f.max)}`;
    };
    const count = h("span"), picker = picking(codes, [], about, () => show());
    const { next, node } = onward("Treat as codes", async () => {
      const types = Object.fromEntries(picker.chosen.map((c) => [c, "category"]));
      await first(); // the columns ticked in the step before
      await save("types", { types });
      toast(`Saved. ${plural(Object.keys(types).length, "column")} now ${Object.keys(types).length === 1 ? "holds" : "hold"} codes.`);
      go("inputs");
    });
    const show = () => {
      count.textContent = `${picker.chosen.length} chosen`;
      next.disabled = !picker.chosen.length;
    };
    body.replaceChildren(h("p", null, "Tick the columns whose numbers stand for names, such as 1 = Asian, 2 = Black, 3 = White."), h("p", null, h("small", null, "Leave out counts, such as the number of children, and scales where more means more, such as age groups or the stage of a disease.")),
      picker.node, node(count, button("Back", () => go("inputs"), "text")));
    show();
  }

  // ---- 2, for a forecast: when each row happened

  async function dates(body) {
    const info = table(), goal = targetOf(info), by = Object.fromEntries(Object.entries(info.roles).map(([c, r]) => [r, c]));
    const all = Object.keys(info.types).filter((c) => c !== goal), dated = all.filter((c) => info.types[c].startsWith("date"));
    const time = select([["", "Choose a column"], ...dated, ...all.filter((c) => !dated.includes(c))], by.time ?? (dated.length === 1 ? dated[0] : ""), () => show());
    const series = select([["", "The table is one series"], ...all], by.group ?? "");
    const { next, node } = onward("Next", async () => {
      if (time.value === series.value) throw new Error("The date and the series cannot be the same column.");
      const change = {};
      if (time.value !== by.time) change[time.value] = "time";
      if (series.value !== (by.group ?? "")) change[series.value || by.group] = series.value ? "group" : null;
      await roles(change);
      go("rows");
    });
    const show = () => (next.disabled = !time.value);
    body.replaceChildren(h("p", null, "A forecast of ", h("b", null, goal), " learns from its own past and the calendar."), field("Column with the date", time), field("Column that names the series", series, "Such as the shop, when every shop gets its own forecast."), node(), outdates());
    show();
  }

  // ---- 3: the test rows

  async function rows(body) {
    const now = app.view.split?.table === name && !app.view.split.stale ? app.view.split : null;
    body.replaceChildren(h("p", null, ahead ? "The last periods are locked away. At the end you forecast them once and see how good the model really is." : "Some rows are locked away. At the end you predict them once and see how good the model really is, on rows it has never seen."),
      now && h("p", null, `Now ${num(now.rows.test)} rows are set aside. Setting rows aside again makes a new choice.`) || "",
      splitForm(app, name, table(), () => {
        close();
        app.reload();
        toast("The test rows are set aside. Next: train a model.", false, app.address("model"));
      }));
  }
  go(at !== "target" && targetOf(table()) ? at : "target");
}

/** Many columns to tick, with a note for each. */
function picking(columns, chosen, note, onchange) {
  const node = h("div");
  let list;
  const set = (names) => {
    list = checks("Columns", columns.map((c) => [c, note(c) ? `${c} (${note(c)})` : c]), names);
    list.addEventListener("change", onchange);
    list.addEventListener("click", () => queueMicrotask(onchange));
    node.replaceChildren(list);
  };
  set(chosen);
  return { node, get chosen() { return list.chosen; }, set(names) { set(names); onchange(); } };
}
