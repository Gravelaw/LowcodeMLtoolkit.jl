// Cleaning one table: what was found in it, fixes to pick without a formula, and the preparation for models.
import { ApiError, button, checks, closer, dialog, field, fold, form, h, input, notice, num, pct, plural, problem, select, table, toast } from "./core.js";
import { bars, chart, histogram } from "./charts.js";
import { prepForm, prepResult } from "./prep.js";

const refuse = (text) => { throw new ApiError({ title: text }); };

// ---- formulas, written by the forms so that nobody has to type one

const WORDS = new Set(["and", "or", "not", "in", "is", "if", "else", "for", "None", "True", "False", "lambda", "col"]);
const names = (app, name) => (/^[A-Za-z_]\w*$/.test(name) && !WORDS.has(name) && !app.info.functions.includes(name) ? name : /[[\]"'\\]/.test(name) ? `col(${JSON.stringify(name)})` : `[${name}]`);
const typed = (kind, text, column) => {
  const value = text.trim();
  if (value === "") refuse(`Fill in a value for ${column}.`);
  if (kind === "number") return Number.isFinite(Number(value)) ? String(Number(value)) : refuse(`"${value}" is not a number, and ${column} holds numbers.`);
  if (kind === "yes/no") return value === "yes" ? "True" : "False";
  if (kind === "date" && !/^\d{4}-\d{2}-\d{2}([ T]\d{2}:\d{2}.*)?$/.test(value)) refuse(`Write the date as year-month-day, such as 2024-02-01, not "${value}".`);
  return JSON.stringify(value);
};
const TESTS = {
  "=": ["is", (c, v) => `${c} == ${v}`], "!=": ["is not", (c, v) => `if_missing(${c} != ${v}, True)`],
  ">": ["is more than", (c, v) => `${c} > ${v}`], ">=": ["is at least", (c, v) => `${c} >= ${v}`], "<": ["is less than", (c, v) => `${c} < ${v}`], "<=": ["is at most", (c, v) => `${c} <= ${v}`],
  has: ["contains", (c, v) => `contains(${c}, ${v})`], blank: ["is blank", (c) => `is_missing(${c})`], filled: ["is filled in", (c) => `not is_missing(${c})`],
};
const TEST_KEYS = { number: ["=", "!=", ">", ">=", "<", "<=", "blank", "filled"], date: ["=", "!=", ">", ">=", "<", "<=", "blank", "filled"], text: ["=", "!=", "has", "blank", "filled"], "yes/no": ["=", "blank", "filled"] };
const valueBox = (kind, label) => (kind === "yes/no" ? select(["yes", "no"], "yes", null, { "aria-label": label }) : input("", { "aria-label": label, placeholder: { number: "a number", date: "2024-02-01", text: "text" }[kind] }));

/** Lines such as "age | is more than | 30". `formula()` joins them. */
function conditions({ app, kinds, columns }, first) {
  const lines = [], box = h("div", { class: "form" });
  const join = select([["and", "All of these are true"], ["or", "At least one is true"]], "and");
  const joined = field("When there are more", join);
  const draw = () => {
    box.replaceChildren(...lines.map((l) => l.node));
    joined.hidden = lines.length < 2;
  };
  const add = (start) => {
    const line = { node: h("div", { class: "condition" }) };
    const column = select(columns, start, () => show(), { "aria-label": "Column" });
    const show = () => {
      const kind = kinds[column.value], value = valueBox(kind, "Value");
      const test = select(TEST_KEYS[kind].map((k) => [k, TESTS[k][0]]), "=", (k) => (value.hidden = ["blank", "filled"].includes(k)), { "aria-label": "Test" });
      line.read = () => TESTS[test.value][1](names(app, column.value), value.hidden ? "" : typed(kind, value.value, column.value));
      line.node.replaceChildren(...[column, test, value, lines.length > 1 && button("Remove", () => {
        lines.splice(lines.indexOf(line), 1);
        draw();
      }, "text", { "aria-label": "Remove this condition" })].filter(Boolean));
    };
    lines.push(line);
    show();
    draw();
  };
  add(first ?? columns[0]);
  return { nodes: [box, joined, h("p", null, button("+ Another condition", () => add(columns[0]), "text"))], formula: () => lines.map((l) => (lines.length > 1 ? `(${l.read()})` : l.read())).join(` ${join.value} `) };
}

// ---- the fixes. Each one gives [read, ...fields]; read() returns the step or says what is missing.

const of = (context, ...wanted) => context.columns.filter((c) => wanted.includes(context.kinds[c]) && c !== context.target);
const newName = (context, start) => {
  const box = input(start, { required: true, maxlength: 80 });
  let own = false;
  box.addEventListener("input", () => (own = true));
  return { box, propose: (text) => own || (box.value = text), read: () => (box.value.trim() === "" ? refuse("Give the new column a name.") : context.columns.includes(box.value.trim()) ? refuse(`There is already a column named "${box.value.trim()}". Choose another name.`) : box.value.trim()) };
};
const some = (picked) => (picked.chosen.length ? picked.chosen : refuse("Tick at least one column."));
const pickOne = (options, wanted, onchange, more) => select(options, options.includes(wanted) ? wanted : options[0], onchange, more);
const math = { "+": "plus", "-": "minus", "*": "times", "/": "divided by" };
const PARTS = { year: "Year", month: "Month (1 to 12)", day: "Day of the month", weekday: "Day of the week (Monday is 1)", hour: "Hour" };

const formulaHelp = (app) => fold("How formulas work", h("p", null, "Use column names as they are, or in square brackets when they contain spaces."),
  h("pre", null, '[Total due] / items\nif_else(age < 18, "child", "adult")\nsignup >= "2024-01-01" and country == "NO"\nextract(Name, ", ([A-Za-z ]+)[.]")'), h("small", null, `Functions: ${app.info.functions.join(", ")}`));

const FIXES = {
  fill: { group: "Blanks", title: "Fill blanks with a value", needs: ["number", "text", "date", "yes/no"], make(context, start) {
    const value = input("", { required: true });
    const all = of(context, "number", "text", "date", "yes/no");
    const picked = checks("Columns", all, all.filter((c) => start.columns?.includes(c)));
    return [() => ({ op: "fill", columns: some(picked), value: value.value.trim() }), picked, field("Fill blanks with", value, 'Such as 0, "none" or a date.'),
      h("small", null, "To fill with the average or the middle value, use Preparation: it works that out from the training rows only, so the test stays fair.")];
  } },
  drop_missing: { group: "Blanks", title: "Remove rows with blanks", make(context, start) {
    const picked = checks("Remove a row when any of these is blank", context.columns, start.columns ?? []);
    return [() => ({ op: "drop_missing", columns: some(picked) }), picked, h("small", null, "First ask why it is blank. Removing all players without a draft round, for example, removes everyone who was not drafted.")];
  } },
  blank: { group: "Blanks", title: "Turn wrong values into blanks", needs: ["number", "text", "date"], make(context, start) {
    const holder = h("div", { class: "form" });
    let read;
    const options = of(context, "number", "text", "date");
    const show = (column) => {
      const numbers = context.kinds[column] !== "text";
      const values = input(start.step?.values.join(", ") ?? "", { placeholder: numbers ? "999, -1" : "unknown, not available" }), below = input(""), above = input("");
      read = () => {
        const split = values.value.split(",").map((v) => v.trim()).filter(Boolean);
        const step = { op: "blank", columns: [column], ...(split.length ? { values: split } : {}), ...(below.value.trim() ? { below: below.value.trim() } : {}), ...(above.value.trim() ? { above: above.value.trim() } : {}) };
        return Object.keys(step).length > 2 ? step : refuse("Say which values are wrong.");
      };
      holder.replaceChildren(field("Values that mean 'not known'", values, "Separate them with commas."), ...(numbers ? [h("div", { class: "two" }, field("Also everything below", below), field("Also everything above", above))] : []));
    };
    const column = pickOne(options, start.columns?.[0], show);
    show(column.value);
    return [() => read(), field("Column", column), holder];
  } },
  filter: { group: "Rows", title: "Keep or remove rows", make(context, start) {
    const what = select([["keep", "Keep only the rows where"], ["remove", "Remove the rows where"]], "keep"), tests = conditions(context, start.columns?.[0]);
    // A blank is neither true nor false. Rows are only removed when the condition is really true.
    return [() => ({ op: "filter", formula: what.value === "keep" ? tests.formula() : `not if_missing(${tests.formula()}, False)` }), field("What to do", what), ...tests.nodes,
      context.app.view.task !== "analysis" && h("small", null, "Only removes rows to learn from. New rows to predict always get an answer.")];
  } },
  dedupe: { group: "Rows", title: "Remove repeated rows", make(context) {
    const same = checks("Rows are the same when these match", context.columns, [], "None ticked means that everything must match. The first row stays.");
    return [() => ({ op: "dedupe", ...(same.chosen.length ? { columns: same.chosen } : {}) }), same];
  } },
  replace: { group: "Values", title: "Replace values", needs: ["text"], make(context, start) {
    const column = pickOne(of(context, "text"), start.columns?.[0]);
    const given = Object.entries(start.step?.values ?? {}).map(([a, b]) => `${a} = ${b}`);
    const pairs = h("textarea", { rows: Math.min(10, Math.max(4, given.length)), required: true, placeholder: "N.Y. = New York\nNYC = New York", value: given.join("\n") });
    const read = () => {
      if (given.length && pairs.value === given.join("\n")) return { ...start.step, column: column.value }; // exact spaces are kept
      const lines = pairs.value.split("\n").filter((l) => l.trim());
      const wrong = lines.find((l) => !l.includes("="));
      if (wrong) refuse(`Write "old = new" on every line. This line has no "=": ${wrong}`);
      return { op: "replace", column: column.value, values: Object.fromEntries(lines.map((l) => [l.slice(0, l.indexOf("=")).trim(), l.slice(l.indexOf("=") + 1).trim()])) };
    };
    return [read, field("Column", column), field("Old = new, one per line", pairs)];
  } },
  tidy: { group: "Values", title: "Tidy up text", needs: ["text"], make(context, start) {
    const all = of(context, "text"), picked = checks("Columns", all, start.columns ?? []);
    const letters = select([["", "Leave as they are"], ["title", "First Letter Large"], ["lower", "all small"], ["upper", "ALL LARGE"]], start.step?.case ?? "");
    return [() => ({ op: "tidy", columns: some(picked), ...(letters.value ? { case: letters.value } : {}) }), picked, field("Letters", letters, "So that Oslo, OSLO and oslo count as the same."), h("small", null, "Extra spaces are removed as well.")];
  } },
  math: { group: "New column", title: "Calculate with two columns", needs: ["number"], make(context, start) {
    const { app } = context, all = context.columns.filter((c) => context.kinds[c] === "number" && c !== context.target), name = newName(context, "");
    const first = pickOne(all, start.columns?.[0], () => propose()), sign = select(Object.entries(math), "/", () => propose());
    const second = select([...all, ["", "a fixed number"]], all.find((c) => c !== first.value) ?? "", () => propose()), fixed = input("", { inputmode: "decimal", oninput: () => propose() }), number = field("Fixed number", fixed);
    const propose = () => {
      number.hidden = second.value !== "";
      name.propose(`${first.value} ${math[sign.value]} ${second.value || fixed.value.trim()}`.trim());
    };
    propose();
    return [() => ({ op: "derive", name: name.read(), formula: `${names(app, first.value)} ${sign.value} ${second.value ? names(app, second.value) : typed("number", fixed.value, "the fixed number")}` }),
      field("Column", first), field("Calculation", sign), field("With", second), number, field("Name of the new column", name.box)];
  } },
  date: { group: "New column", title: "Take a part of a date", needs: ["date"], make(context, start) {
    const name = newName(context, ""), propose = () => name.propose(`${column.value} ${part.value}`);
    const column = pickOne(of(context, "date"), start.columns?.[0], () => propose()), part = select(Object.entries(PARTS), "year", () => propose());
    propose();
    return [() => ({ op: "derive", name: name.read(), formula: `${part.value}(${names(context.app, column.value)})` }), field("Date", column), field("Part", part), field("Name of the new column", name.box)];
  } },
  between: { group: "New column", title: "Time between two dates", needs: ["date"], make(context, start) {
    const { app } = context, all = of(context, "date"), name = newName(context, "");
    const from = pickOne(all, start.columns?.[0], () => propose()), to = select([...all.map((c) => [c, c]), ["", "a fixed date"]], all.find((c) => c !== from.value) ?? "", () => propose());
    const fixed = input("", { placeholder: "2024-02-01" }), day = field("Fixed date", fixed), unit = select(["years", "days"], "years", () => propose());
    const propose = () => {
      day.hidden = to.value !== "";
      name.propose(`${unit.value} since ${from.value}`);
    };
    propose();
    const read = () => {
      const days = `days_between(${names(app, from.value)}, ${to.value ? names(app, to.value) : `date(${typed("date", fixed.value, "the fixed date")})`})`;
      return { op: "derive", name: name.read(), formula: unit.value === "days" ? days : `${days} / 365.25` };
    };
    return [read, field("From", from), field("To", to), day, field("In", unit, "From a birth date to a fixed date in years gives an age."), field("Name of the new column", name.box)];
  } },
  groups: { group: "New column", title: "Put numbers into groups", needs: ["number"], make(context, start) {
    const { app } = context, name = newName(context, ""), propose = () => name.propose(`${column.value} group`);
    const column = pickOne(of(context, "number"), start.columns?.[0], () => propose()), cuts = input("", { required: true, placeholder: "18, 40, 65" });
    propose();
    const read = () => {
      const at = cuts.value.split(",").map((v) => v.trim()).filter(Boolean).map((v) => (Number.isFinite(Number(v)) ? Number(v) : refuse(`"${v}" is not a number.`)));
      if (!at.length || at.some((v, i) => i && v <= at[i - 1])) refuse("Write the limits from low to high, such as 18, 40, 65.");
      const c = names(app, column.value), labels = [`under ${at[0]}`, ...at.slice(1).map((v, i) => `${at[i]} to under ${v}`), `${at.at(-1)} and over`];
      return { op: "derive", name: name.read(), formula: `if_else(is_missing(${c}), None, ${at.reduceRight((rest, v, i) => `if_else(${c} < ${v}, ${JSON.stringify(labels[i])}, ${rest})`, JSON.stringify(labels.at(-1)))})` };
    };
    return [read, field("Column", column), field("Limits", cuts, "18, 40, 65 gives four groups: under 18, 18 to under 40, 40 to under 65, 65 and over."), field("Name of the new column", name.box)];
  } },
  flag: { group: "New column", title: "Mark rows with yes or no", make(context, start) {
    const name = newName(context, ""), columns = context.columns.filter((c) => c !== context.target), tests = conditions({ ...context, columns }, start.columns?.[0]);
    return [() => ({ op: "derive", name: name.read(), formula: `if_else(${tests.formula()}, "yes", "no")` }), h("p", null, "Yes when"), ...tests.nodes, field("Name of the new column", name.box)];
  } },
  derive: { group: "New column", title: "Write a formula", make(context) {
    const name = newName(context, ""), formula = h("textarea", { rows: 3, required: true, class: "mono" });
    return [() => ({ op: "derive", name: name.read(), formula: formula.value.trim() }), field("New column", name.box), field("Formula", formula), formulaHelp(context.app)];
  } },
  where: { group: "Rows", title: "Keep rows by a formula", make(context) {
    const formula = h("textarea", { rows: 3, required: true, class: "mono" });
    return [() => ({ op: "filter", formula: formula.value.trim() }), field("Keep rows where", formula, "Only removes rows to learn from. New rows to predict always get an answer."), formulaHelp(context.app)];
  } },
  python: { group: "New column", title: "Run my Python function", make() {
    const name = input("", { required: true });
    return [() => ({ op: "python", function: name.value.trim() }), field("Function in steps.py", name)];
  } },
};

export const describeStep = (step) => {
  const listed = (step.columns ?? []).join(", ");
  return {
    derive: () => `new column ${step.name} = ${step.formula}`,
    filter: () => `keep rows where ${step.formula}`,
    replace: () => {
      const pairs = Object.entries(step.values ?? {});
      return `in ${step.column}, replace ${pairs.slice(0, 3).map(([a, b]) => `"${a}" with "${b}"`).join(", ")}${pairs.length > 3 ? ` and ${pairs.length - 3} more` : ""}`;
    },
    fill: () => `fill blanks in ${listed} with ${step.value}`,
    blank: () => `make blank in ${listed}: ${[step.values?.join(", "), step.below != null && `below ${step.below}`, step.above != null && `above ${step.above}`].filter(Boolean).join(", ")}`,
    tidy: () => `tidy the text in ${listed}${step.case ? ` (${{ lower: "small letters", upper: "large letters", title: "first letter large" }[step.case] ?? step.case})` : ""}`,
    drop_missing: () => `remove rows with a blank in ${listed}`,
    dedupe: () => `remove repeated rows${listed ? ` (same ${listed})` : ""}`,
    python: () => `run ${step.function}() from steps.py`,
  }[step.op]();
};

// ---- the dialog

// Looking through a large table takes a while, so the answer is kept until the table changes.
const looked = new Map();

/** `start`: {columns} to begin with these columns. */
export function cleanDialog(app, name, start = {}) {
  const box = h("div", { class: "form" }), title = `Clean ${name}`;
  let stop = null, open = true, info = app.view.tables[name];
  const { box: frame, close } = dialog(title, box, [closer("Close")]);
  frame.classList.add("large");
  frame.addEventListener("close", () => {
    open = false;
    stop?.();
    app.reload(); // measuring the columns makes way for this dialog, so let it start again
  });

  async function changed(words) {
    await app.reload();
    info = app.view.tables[name];
    toast(words);
    if (open) await home();
  }
  async function saveStep(step) {
    const { steps } = await app.act("steps", { table: name, steps: [...info.steps, step], revision: app.view.revision });
    await changed(`Saved. ${plural(steps.at(-1).after, "row")} after this step.`);
  }

  async function home() {
    stop?.();
    box.replaceChildren(h("p", { role: "status" }, "Opening the table…"));
    let kinds;
    try {
      kinds = await app.act("kinds", { table: name });
    } catch (error) {
      return box.replaceChildren(problem(error));
    }
    const target = app.view.task === "forecasting" ? null : Object.keys(info.roles).find((c) => info.roles[c] === "target");
    const context = { app, kinds, columns: Object.keys(kinds), target };
    const usable = ([key, fix]) => (key !== "python" || app.view.has_code) && (!fix.needs || of(context, ...fix.needs).length);
    const groups = Object.groupBy(Object.entries(FIXES).filter(usable), ([, fix]) => fix.group);
    const found = h("div", { class: "form" });
    const go = (key, from = {}) => edit(context, key, { ...start, ...from });
    box.replaceChildren(...[
      h("p", null, "Your file never changes. Each fix is a step on this table, and you can remove it again."),
      app.view.split?.table === name && !app.view.split.stale && notice("warn", "Test rows are already set aside. After a new step you have to set them aside again."),
      h("h3", null, "Found in this table"), found,
      h("h3", null, start.columns?.length ? `Choose a fix for ${start.columns.join(", ")}` : "Or choose a fix"),
      h("div", { class: "fixes" }, Object.entries(groups).map(([group, fixes]) => h("div", null, h("h4", null, group), fixes.map(([key, fix]) => button(`${fix.title}…`, () => go(key), "text"))))),
      app.view.task !== "forecasting" && h("p", null, h("small", null, "Scaling, filling with averages, turning labels into numbers and limiting extreme numbers are not here. ", app.view.task === "analysis" ? "Models need those, and this project only explores. " : "They are in "), app.view.task !== "analysis" && button("Preparation…", () => {
        close();
        prepDialog(app, name);
      }, "text"))].filter(Boolean));
    box.querySelector("button")?.focus({ preventScroll: true });
    await look(context, found, go);
  }

  async function look(context, found, go) {
    const key = JSON.stringify([app.id, name, info, app.view.split?.id, app.view.split?.stale, app.view.task]);
    if (!looked.has(key)) {
      const said = h("p", { role: "status" }, "Looking through the table…");
      found.replaceChildren(said);
      let result;
      try {
        result = await app.run("suggest_cleaning", { table: name }, `Look through ${name}`, { always: true, say: (text, cancel) => {
          stop = text ? cancel : null;
          if (text) said.textContent = text === "Waiting" ? "Looking through the table…" : `${text}…`;
        } });
      } catch (error) {
        return found.replaceChildren(problem(error));
      }
      if (!result) return found.replaceChildren(h("p", null, "Stopped before the end."));
      looked.set(key, result);
    }
    const { found: items, note } = looked.get(key);
    if (!items.length) return found.replaceChildren(h("p", null, `Nothing stands out. Looked at ${note} for repeated rows, blanks, stand-ins for "unknown", different spellings and numbers kept as text.`));
    const line = (text, why, ...tools) => h("li", null, h("div", null, h("b", null, text), h("small", null, why)), h("div", { class: "tools" }, tools));
    found.replaceChildren(h("ul", { class: "found" }, items.map((item) => {
      if (item.steps) return line(item.text, item.why, button("Fix…", () => (item.steps[0].op === "dedupe" ? go("dedupe", { step: item.steps[0], now: true }) : go(item.steps[0].op, { columns: item.columns, step: item.steps[0], now: true })), "", { "aria-label": `Fix: ${item.text}` }));
      if (item.types) return line(item.text, item.why, button("Make it a number", async () => {
        await app.act("types", { table: name, types: item.types, accept_blanks: true, revision: app.view.revision });
        await changed(`Saved. ${item.columns[0]} is now a number.`);
      }));
      if (item.roles) return line(item.text, item.why, button("Do not use it", async () => {
        await app.act("roles", { table: name, roles: item.roles, revision: app.view.revision });
        await changed(`Saved. ${item.columns[0]} is not used.`);
      }, "", { "aria-label": `Do not use ${item.columns[0]}` }));
      return item.groups.map((g, i) => line(`${g.columns.join(", ")}: ${pct(g.share)} blank`, `${plural(g.rows, "row")}${g.columns.length > 1 ? ", blank together in the same rows" : ""}.${i ? "" : ` ${item.why}`}`,
        button("Fill…", () => go("fill", { columns: g.columns }), "", { "aria-label": `Fill blanks in ${g.columns.join(", ")}` }), button("Remove rows…", () => go("drop_missing", { columns: g.columns }), "", { "aria-label": `Remove rows with blanks in ${g.columns.join(", ")}` })));
    })), h("small", null, `Looked at ${note}.`));
  }

  function edit(context, key, from) {
    stop?.();
    const fix = FIXES[key], result = h("div", { class: "form", "aria-live": "polite" });
    const [read, ...fields] = fix.make(context, from);
    let asked = 0;
    const clear = () => {
      asked++;
      result.replaceChildren();
    };
    const direct = key === "python";
    const entry = form(direct ? "Save this fix" : "Show what changes", async (say) => {
      clear();
      const mine = asked, step = read();
      if (direct) return saveStep(step);
      const seen = await app.run("preview_step", { table: name, step }, fix.title, { always: true, say: (text, cancel, share) => {
        stop = text ? cancel : null;
        say(text, cancel, share);
      } });
      if (!seen || mine !== asked) return undefined;
      const said = h("div", { role: "alert" });
      const [lead, ...evidence] = effect(app, name, step, seen);
      result.replaceChildren(lead, h("div", { class: "row" }, button("Save this fix", async () => {
        try {
          await saveStep(step);
        } catch (error) {
          said.replaceChildren(problem(error));
        }
      }, "main")), said, ...evidence);
      result.scrollIntoView({ block: "nearest" });
      return undefined;
    }, fields);
    entry.addEventListener("input", clear);
    entry.addEventListener("change", clear);
    box.replaceChildren(h("p", null, button("← All fixes", home, "text")), h("h3", null, fix.title), entry, result);
    entry.querySelector("select, input, textarea")?.focus();
    if (from.now) entry.requestSubmit();
  }
  home();
}

/** Before and after, in words, pictures and a few rows. */
function effect(app, name, step, seen) {
  const removed = seen.rows_before - seen.rows_after, rowsOnly = seen.examples_are === "rows that go";
  const many = seen.changed.filter((c) => c.rows > 0), fresh = !seen.before;
  const lead = rowsOnly
    ? (removed ? `${plural(removed, "row")} of ${num(seen.rows_before)} go, ${num(seen.rows_after)} stay.` : "No row would go. This fix changes nothing.")
    : !many.length ? (fresh ? "The new column would be blank in every row." : "No value would change. This fix changes nothing.")
      : fresh ? `The new column has a value in ${num(many[0].rows)} of ${plural(seen.rows_before, "row")}.` : `${many.map((c) => `${plural(c.rows, "value")} in ${c.column}`).join(", ")} would change. No row is lost.`;
  const picture = (title, f) => {
    if (!f || f.kind === "empty") return null;
    const keep = (extra) => app.keep({ title: `${title} in ${name}`, table: name, text: describeStep(step), scope: seen.note, ...extra });
    if (f.histogram) return h("div", null, h("h4", null, title), chart({ title, keep, svg: histogram(title, f.histogram, seen.column), data: { columns: [{ key: "from" }, { key: "to" }, { key: "rows", num: true }], rows: f.histogram.counts.map((rows, i) => ({ from: f.histogram.edges[i], to: f.histogram.edges[i + 1], rows })) }, note: `Blank in ${plural(f.missing, "row")}.` }));
    const rows = [...f.top.map((t) => ({ label: t.value, value: t.count })), ...(f.other ? [{ label: "All other values", value: f.other, tone: "--c-rest" }] : [])];
    return h("div", null, h("h4", null, title), chart({ title, keep, svg: bars(title, rows), data: { columns: [{ key: "label", label: seen.column }, { key: "value", label: "rows", num: true }], rows }, note: `Blank in ${plural(f.missing, "row")}.` }));
  };
  const examples = seen.examples.length ? table(Object.keys(seen.examples[0]).map((key) => ({ key, label: key === "after" ? (fresh ? seen.column : `${seen.column} after`) : key === "before" ? `${seen.column} before` : key, num: typeof seen.examples[0][key] === "number", render: (r) => (r[key] == null ? h("i", null, "blank") : r[key] === true ? "yes" : r[key] === false ? "no" : String(r[key])) })), seen.examples, { label: "Examples" }) : null;
  return [h("p", { class: "lead" }, lead), examples && h("h4", null, rowsOnly ? "Some of the rows that go" : "Examples"), examples,
    !rowsOnly && many.length > 0 && h("div", { class: "pair" }, picture(fresh ? seen.column : `${seen.column} before`, fresh ? seen.after : seen.before), !fresh && picture(`${seen.column} after`, seen.after)),
    h("small", null, `Counted in ${seen.note}.`)].filter(Boolean);
}

// ---- preparation, from the Data page

/** Whether a table uses the standard preparation, the automatic one or its own. */
export function prepWords(app, info) {
  const { standard, automatic } = app.info.prep, now = { ...standard, ...info.prep };
  const same = (other) => Object.entries({ ...standard, ...other }).every(([k, v]) => JSON.stringify(now[k]) === JSON.stringify(v));
  return same({}) ? ["Basic", "Blanks filled, numbers scaled, labels turned into numbers."] : same(automatic) ? ["Automatic", "The training rows decide what each column needs."] : ["Your own settings", "Every new model starts from them."];
}

export function prepDialog(app, name) {
  const info = app.view.tables[name], { split } = app.view, ready = split?.table === name && !split.stale;
  const target = Object.keys(info.roles).find((c) => info.roles[c] === "target");
  const usable = [...Object.keys(info.types), ...info.derived].filter((c) => c !== target);
  const result = h("div", { class: "form", "aria-live": "polite" });
  const start = { Basic: "basic", Automatic: "auto" }[prepWords(app, info)[0]] ?? "own";
  let mode = start;
  const read = () => (mode === "basic" ? {} : mode === "auto" ? app.info.prep.automatic : prep.read());
  const way = (key, title, text) => h("label", { class: "check" }, h("input", { type: "radio", name: "prep", checked: key === start, onchange: () => {
    mode = key;
    prep.node.hidden = key !== "own";
    result.replaceChildren();
  } }), h("span", null, h("b", null, title), h("br"), text));
  const prep = prepForm(app.info.prep, info.prep, usable, null);
  prep.node.addEventListener("change", () => result.replaceChildren());
  prep.node.hidden = start !== "own";
  async function show() {
    const shown = h("p", { role: "status" }, "Looking at the training rows…");
    result.replaceChildren(shown);
    try {
      const seen = await app.run("preview_prep", { model: app.view.task === "classification" ? "logistic" : "ridge", prep: read() }, "Preparation preview", { always: true });
      const keep = (title, text) => (extra) => app.keep({ title, table: name, text, scope: "Rows to learn from, without the test rows", method: "Preparation preview", ...extra });
      result.replaceChildren(...(seen ? [h("h3", null, "What this does to your columns"), prepResult(seen, target, keep), h("small", null, "Shown for a linear model. Tree models skip scaling.")] : []));
      result.scrollIntoView({ block: "start" });
    } catch (error) {
      shown.replaceWith(problem(error));
    }
  }
  prep.node.open = true;
  const body = form("Save", async () => {
    await app.act("prep", { table: name, prep: read(), revision: app.view.revision });
    close();
    toast("Saved. New models start from this.");
    app.reload();
  }, h("p", null, "Models need columns without gaps, on one scale, and as numbers. This happens each time a model learns, and it is worked out from the training rows only. That way the test rows stay a fair check. Your table itself does not change."),
  h("fieldset", null, h("legend", null, "How to prepare"),
    way("basic", "Basic", "Fills blanks with the middle value, puts all numbers on one scale (standardizing) and turns labels such as cities into numbers. A good start."),
    way("auto", "Automatic", "Basic, and the training rows decide per column what else helps: limit extreme numbers, pull in long tails, add products of columns, drop columns that do not help."),
    way("own", "My own settings", "Choose each part yourself, also for single columns: averages, groups, words from text and more.")),
  prep.node, ready ? h("p", null, button("Show what this does", show)) : notice("warn", target ? "To see the effect on your columns, first set test rows aside. You can already save your choice." : 'To see the effect on your columns, first set the column to predict to "Target" and set test rows aside. You can already save your choice.'), result);
  const { box, close } = dialog(`Prepare ${name} for models`, body, [closer("Cancel")]);
  box.classList.add("large");
}
