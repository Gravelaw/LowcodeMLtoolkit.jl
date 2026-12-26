// Cleaning one table: what was found in it, fixes to pick without a formula, and the preparation for models.
import { ApiError, asStored, button, closer, dialog, field, fold, form, grouped, h, input, jobs, notice, num, pct, picks, plural, problem, select, table, tell, toast } from "./core.js";
import { bars, blankMap, chart, histogram, legendOf, shareMark } from "./charts.js";
import { brief, columnPicker, families, familyOf } from "./columns.js";
import { fillDialog } from "./pages-fill.js";
import { beforeAfter, changesList, changesOf, saveAsDialog, savedWords } from "./pages-saved.js";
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

// ---- the fixes. Each one gives [read, ...fields]; read() returns the step or says what is missing. `many`: it takes several columns.

const of = (context, ...wanted) => context.columns.filter((c) => wanted.includes(context.kinds[c]) && c !== context.target);
const newName = (context, start) => {
  const box = input(start, { required: true, maxlength: 80 });
  let own = false;
  box.addEventListener("input", () => (own = true));
  return { box, propose: (text) => own || (box.value = text.trim()), read: () => (box.value.trim() === "" ? refuse("Give the new column a name.") : context.columns.includes(box.value.trim()) ? refuse(`There is already a column named "${box.value.trim()}". Choose another name.`) : box.value.trim()) };
};
/** A column picker that says how much of each column is blank, once that is counted. */
const pickColumns = (context, legend, options, start, more) => {
  const picker = columnPicker(legend, options, start, more);
  context.blanks().then(({ rows, each }) => picker.blanks(Object.fromEntries(Object.entries(each).map(([c, n]) => [c, n / Math.max(rows, 1)])))).catch(() => {}); // it also works without
  return picker;
};
const KIND_WORDS = { number: "numbers", text: "text", date: "dates", "yes/no": "yes or no" };
const some = (picked) => (picked.chosen.length ? picked.chosen : refuse("Tick at least one column."));
/** One column. Nothing is chosen when another one was asked for, or several: a fix must not land on a column nobody meant. */
const pickOne = (options, wanted = [], onchange) => {
  const right = !wanted.length || (wanted.length === 1 && options.includes(wanted[0]));
  return select(right ? options : [["", "Choose a column"], ...options], right ? wanted[0] ?? options[0] : "", onchange, { required: true });
};
const math = { "+": "plus", "-": "minus", "*": "times", "/": "divided by" };
const PARTS = { year: "Year", month: "Month (1 to 12)", day: "Day of the month", weekday: "Day of the week (Monday is 1)", hour: "Hour" };

/** A formula as it was typed. A spreadsheet begins one with "=", which is no part of it. */
const formulaOf = (box) => box.value.trim().replace(/^=(?!=)\s*/, "");
/** Columns that the import read as percentages. Its note says so; a formula has to know. */
export const percents = (info) => info.notes.flatMap((n) => n.match(/^'(.+)' is in percent:/)?.[1] ?? []);
const formulaHelp = (app) => fold("How formulas work", h("p", null, "Use column names as they are, or in square brackets when they contain spaces."),
  h("pre", null, '[Total due] / items\nif_else(age < 18, "child", "adult")\nsignup >= "2024-01-01" and country == "NO"\nextract(Name, ", ([A-Za-z ]+)[.]")'), h("small", null, `Functions: ${app.info.functions.join(", ")}`));

const FIXES = {
  drop_missing: { group: "Blanks", many: true, title: "Remove rows with blanks", make(context, start) {
    const picked = pickColumns(context, "Remove a row when any of these is blank", context.columns, start.columns ?? [], { blanksOnly: true });
    const cost = h("p", { class: "lead", role: "status" });
    let asked = 0, wait;
    const count = async () => {
      const mine = ++asked, { chosen } = picked;
      if (!chosen.length) return void (cost.textContent = "Tick at least one column to see how many rows would go.");
      try {
        const { rows, any } = await context.app.act("count_blanks", { table: context.name, columns: chosen });
        if (mine === asked) cost.textContent = rowCost(any, rows);
      } catch (error) {
        if (mine === asked) cost.textContent = error.message;
      }
    };
    picked.addEventListener("change", () => {
      clearTimeout(wait);
      wait = setTimeout(count, 200);
    });
    count();
    return [() => ({ op: "drop_missing", columns: some(picked) }), picked, cost, h("small", null, "First ask why it is blank. If a blank means that something did not happen, this removes everyone for whom it did not happen.")];
  } },
  mark: { title: "Mark whether something was filled in", make(context, start) {
    const columns = start.columns, name = newName(context, `${familyOf(columns[0]) || columns[0]} filled in`);
    // All these columns are blank in the same rows, so the first one speaks for them.
    return [() => ({ op: "derive", name: name.read(), formula: `if_else(is_missing(${names(context.app, columns[0])}), "no", "yes")` }), h("p", null, `Adds one column that says "no" in rows where ${brief(columns)} ${columns.length > 1 ? "are" : "is"} blank, and "yes" in all others. Nothing else changes.`), field("Name of the new column", name.box)];
  } },
  fill: { group: "Blanks", many: true, title: "Fill in one value by hand", needs: ["number", "text", "date", "yes/no"], make(context, start) {
    const value = input("", { required: true });
    const all = of(context, "number", "text", "date", "yes/no").filter((c) => context.roles[c] !== "id");
    const picked = pickColumns(context, "Columns", all, start.columns ?? [], { blanksOnly: true });
    return [() => ({ op: "fill", columns: some(picked), value: value.value.trim() }), h("p", null, "Only when you know what a blank means. A guess here looks like a measured value to everyone who uses the table. ", context.app.view.task !== "analysis" && context.app.view.task !== "forecasting" && ["For numbers that were not measured, use ", button("Fill blanks by statistics…", () => context.fills(start.columns), "text"), " instead."]),
      picked, field("Fill blanks with", value, 'Such as 0 or "none", when nothing happened.')];
  } },
  blank: { group: "Blanks", many: true, title: "Turn wrong values into blanks", needs: ["number", "text", "date"], make(context, start) {
    const options = of(context, "number", "text", "date"), picked = columnPicker("Columns", options, start.columns ?? []);
    const values = input(start.step?.values.join(", ") ?? ""), below = input(""), above = input(""), limits = h("div", { class: "two" }, field("Also everything below", below), field("Also everything above", above));
    /** A limit needs columns that all hold numbers, or all hold dates. */
    const fit = () => {
      const kinds = new Set(picked.chosen.map((c) => context.kinds[c]));
      limits.hidden = kinds.size !== 1 || kinds.has("text");
      values.placeholder = kinds.has("text") ? "unknown, not available" : "999, -1";
    };
    picked.addEventListener("change", fit);
    fit();
    const read = () => {
      const columns = some(picked), split = values.value.split(",").map((v) => v.trim()).filter(Boolean), limit = (box) => (limits.hidden ? "" : box.value.trim());
      const step = { op: "blank", columns, ...(split.length ? { values: split } : {}), ...(limit(below) ? { below: limit(below) } : {}), ...(limit(above) ? { above: limit(above) } : {}) };
      return Object.keys(step).length > 2 ? step : refuse("Say which values are wrong.");
    };
    return [read, picked, field("Values that mean 'not known'", values, "Separate them with commas."), limits];
  } },
  filter: { group: "Rows", title: "Keep or remove rows", make(context, start) {
    const what = select([["keep", "Keep only the rows where"], ["remove", "Remove the rows where"]], "keep"), tests = conditions(context, start.columns?.[0]);
    // A blank is neither true nor false. Rows are only removed when the condition is really true.
    return [() => ({ op: "filter", formula: what.value === "keep" ? tests.formula() : `not if_missing(${tests.formula()}, False)` }), field("What to do", what), ...tests.nodes,
      context.app.view.task !== "analysis" && h("small", null, "Only removes rows to learn from. New rows to predict always get an answer.")];
  } },
  dedupe: { group: "Rows", title: "Remove repeated rows", make(context) {
    const same = columnPicker("Rows are the same when these match", context.columns, [], { hint: "None ticked means that everything must match. The first row stays." });
    return [() => ({ op: "dedupe", ...(same.chosen.length ? { columns: same.chosen } : {}) }), same];
  } },
  replace: { group: "Values", many: true, title: "Replace values", needs: ["text"], make(context, start) {
    const picked = columnPicker("Columns", of(context, "text"), start.columns ?? []);
    const given = Object.entries(start.step?.values ?? {}).map(([a, b]) => `${a} = ${b}`);
    const pairs = h("textarea", { rows: Math.min(10, Math.max(4, given.length)), required: true, placeholder: "N.Y. = New York\nNYC = New York", value: given.join("\n") });
    const read = () => {
      const columns = some(picked), where = columns.length > 1 ? { columns } : { column: columns[0] };
      if (given.length && pairs.value === given.join("\n")) return { op: "replace", ...where, values: start.step.values }; // exact spaces are kept
      const lines = pairs.value.split("\n").filter((l) => l.trim());
      const wrong = lines.find((l) => !l.includes("="));
      if (wrong) refuse(`Write "old = new" on every line. This line has no "=": ${wrong}`);
      return { op: "replace", ...where, values: Object.fromEntries(lines.map((l) => [l.slice(0, l.indexOf("=")).trim(), l.slice(l.indexOf("=") + 1).trim()])) };
    };
    return [read, picked, field("Old = new, one per line", pairs)];
  } },
  tidy: { group: "Values", many: true, title: "Tidy up text", needs: ["text"], make(context, start) {
    const all = of(context, "text"), picked = columnPicker("Columns", all, start.columns ?? []);
    const letters = select([["", "Leave as they are"], ["title", "First Letter Large"], ["lower", "all small"], ["upper", "ALL LARGE"]], start.step?.case ?? "");
    return [() => ({ op: "tidy", columns: some(picked), ...(letters.value ? { case: letters.value } : {}) }), picked, field("Letters", letters, "So that Oslo, OSLO and oslo count as the same."), h("small", null, "Extra spaces are removed as well.")];
  } },
  math: { group: "New column", title: "Calculate with two columns", needs: ["number"], make(context, start) {
    const { app } = context, all = context.columns.filter((c) => context.kinds[c] === "number" && c !== context.target), name = newName(context, "");
    const first = pickOne(all, start.columns, () => propose()), sign = select(Object.entries(math), "/", () => propose());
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
    const column = pickOne(of(context, "date"), start.columns, () => propose()), part = select(Object.entries(PARTS), "year", () => propose());
    propose();
    return [() => ({ op: "derive", name: name.read(), formula: `${part.value}(${names(context.app, column.value)})` }), field("Date", column), field("Part", part), field("Name of the new column", name.box)];
  } },
  between: { group: "New column", title: "Time between two dates", needs: ["date"], make(context, start) {
    const { app } = context, all = of(context, "date"), name = newName(context, "");
    const from = pickOne(all, start.columns, () => propose()), to = select([...all.map((c) => [c, c]), ["", "a fixed date"]], all.find((c) => c !== from.value) ?? "", () => propose());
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
    const column = pickOne(of(context, "number"), start.columns, () => propose()), cuts = input("", { required: true, placeholder: "18, 40, 65" });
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
  derive: { group: "New column", title: "Write a formula", make(context, start) {
    const name = newName(context, start.step?.name ?? ""), formula = h("textarea", { rows: 3, required: true, class: "mono" }, start.step?.formula ?? "");
    return [() => ({ op: "derive", name: name.read(), formula: formulaOf(formula) }), field("New column", name.box), field("Formula", formula), formulaHelp(context.app)];
  } },
  where: { group: "Rows", title: "Keep rows by a formula", make(context) {
    const formula = h("textarea", { rows: 3, required: true, class: "mono" });
    return [() => ({ op: "filter", formula: formulaOf(formula) }), field("Keep rows where", formula, "Only removes rows to learn from. New rows to predict always get an answer."), formulaHelp(context.app)];
  } },
  python: { group: "New column", title: "Run my Python function", make() {
    const name = input("", { required: true });
    return [() => ({ op: "python", function: name.value.trim() }), field("Function in steps.py", name)];
  } },
};

const rowCost = (gone, rows) => (gone ? `${num(gone)} of ${plural(rows, "row")} would go (${pct(gone / rows)}). ${gone === rows ? "Nothing would be left." : `${num(rows - gone)} would stay.`}` : "No row would go.");

/** What a step does. Many columns are named in short, unless `full`. */
export const describeStep = (step, full = false) => {
  const listed = full ? (step.columns ?? []).join(", ") : brief(step.columns ?? []);
  return {
    derive: () => `new column ${step.name} = ${step.formula}`,
    filter: () => `keep rows where ${step.formula}`,
    replace: () => {
      const pairs = Object.entries(step.values ?? {});
      return `in ${step.columns ? listed : step.column}, replace ${pairs.slice(0, 3).map(([a, b]) => `"${a}" with "${b}"`).join(", ")}${pairs.length > 3 ? ` and ${pairs.length - 3} more` : ""}`;
    },
    fill: () => `fill blanks in ${listed} with ${step.value}`,
    blank: () => `make blank in ${listed}: ${[step.values?.join(", "), step.below != null && `below ${step.below}`, step.above != null && `above ${step.above}`].filter(Boolean).join(", ")}`,
    tidy: () => `tidy the text in ${listed}${step.case ? ` (${{ lower: "small letters", upper: "large letters", title: "first letter large" }[step.case] ?? step.case})` : ""}`,
    drop_missing: () => `remove rows with a blank in ${listed}`,
    dedupe: () => `remove repeated rows${listed ? ` (same ${listed})` : ""}`,
    python: () => `run ${step.function}() from steps.py`,
  }[step.op]();
};

// ---- what was found, for the dialog, the Clean card and the next step

// Looking through a large table takes a while, so the answer is kept until the table changes.
const looked = new Map(), looking = new Map(), seen = new Set();
const lookedAt = (app, name) => {
  if (!app.view.tables[name]) return null; // removed while somebody looked through it
  const { rows, counted, log, ...info } = app.view.tables[name]; // these are only known once the steps have run
  return JSON.stringify([app.id, name, info, app.view.split?.id, app.view.split?.stale, app.view.task]);
};
/** Look through a table once, however many parts of the page ask. Resolves with undefined when it was stopped. */
export async function lookThrough(app, name, say = () => {}) {
  const key = lookedAt(app, name);
  if (looked.has(key)) return looked.get(key);
  let going = looking.get(key);
  if (!going) {
    going = {};
    going.done = app.run("suggest_cleaning", { table: name }, `Look through ${name}`, { always: true, say: (...now) => going.say(...now) }).finally(() => looking.delete(key));
    looking.set(key, going);
  }
  going.say = say;
  const result = await going.done;
  if (result) looked.set(key, result);
  return result;
}
/** What was found in the values of each column, as {kind, evidence}. The list of columns says the same as the Clean card. */
export function foundIn(app, name) {
  const each = new Map();
  for (const { kind, columns, text, why } of looked.get(lookedAt(app, name))?.found ?? []) {
    if (CARD_WORDS[kind]) for (const c of columns) each.set(c, [...(each.get(c) ?? []), { column: c, kind, evidence: `${text}. ${why}` }]);
  }
  return each;
}
export const CARD_WORDS = { spelling: "different spellings", "perhaps the same": "different spellings", unknown: "codes for “not known”", "numbers as text": "numbers kept as text", dates: "dates or times to put right" };
/** What was found in a few words, or nothing. Blanks and columns without content are told elsewhere on the page. */
export const foundWords = (app, name) => (foundParts(app, name).length ? `Found: ${foundParts(app, name).join(", ")}.` : "");
export function foundParts(app, name) {
  const kinds = new Map(), parts = [];
  for (const item of looked.get(lookedAt(app, name))?.found ?? []) {
    if (item.kind === "repeated rows") parts.push(plural(item.rows, "repeated row"));
    const words = CARD_WORDS[item.kind];
    if (words) kinds.set(words, [...new Set([...(kinds.get(words) ?? []), ...item.columns])]);
  }
  for (const [words, columns] of kinds) parts.push(`${words} in ${brief(columns)}`);
  return parts;
}
/** The next step while something was found that nobody has looked at yet, as in `nextStep`, or null. */
export const cleanFirst = (app, name) => (foundWords(app, name) && !seen.has(lookedAt(app, name)) ? [`Look at what was found in ${name}`, app.address("data", { table: name, choose: "clean" })] : null);

// ---- the dialog

/** `start`: {columns} to begin with these columns. */
export function cleanDialog(app, name, start = {}) {
  const box = h("div", { class: "form" }), title = `Clean ${name}`;
  let stop = null, open = true, info = app.view.tables[name], scrolled = 0, atHome = false;
  const { box: frame, close } = dialog(title, box, [closer("Close")]);
  frame.classList.add("large");
  frame.addEventListener("close", () => {
    open = false;
    stop?.();
    app.reload(); // measuring the columns makes way for this dialog, so let it start again
  });

  // Always in sight: what is saved so far, in which table, and the way back.
  const state = h("span", { role: "status" }), row = frame.querySelector(".actions");
  row.classList.add("onward", "saved");
  row.prepend(state);
  const drawState = (words) => {
    const { count, unused } = changesOf(info), last = info.log.length, parts = [count > 0 && `${plural(count, "change")} saved in ${name}`, unused.length > 0 && `${plural(unused.length, "column")} not used`, count > 0 && info.counted && (info.rows < info.original.rows ? `${num(info.rows)} of ${plural(info.original.rows, "row")} left` : `all ${plural(info.rows, "row")} kept`)].filter(Boolean);
    state.replaceChildren(...(words ? [h("b", null, words), " "] : []), ...(parts.length ? [words ? "" : `${parts.join(", ")}. `, ...(last ? [button("Undo the last fix", undoLast, "text")] : [])] : words ? [] : [`Nothing is changed in ${name} yet.`]));
  };
  /** Say at once that it is being saved. Afterwards `changed` says what was saved. */
  async function saving(work) {
    state.replaceChildren(h("b", null, "Saving…"));
    try {
      return await work();
    } catch (error) {
      drawState();
      throw error;
    }
  }
  async function undoLast() {
    const { steps } = await saving(() => app.act("steps", { table: name, steps: info.steps.slice(0, -1), revision: app.view.revision }));
    await changed(steps.length ? `Undone. ${plural(steps.at(-1).after, "row")} now.` : `Undone. ${name} has no fixes left.`);
  }
  drawState();

  async function changed(words) {
    await app.reload();
    info = app.view.tables[name];
    if (!open) return void toast(words);
    drawState(words);
    await home();
  }
  async function saveStep(step) {
    const { steps } = await saving(() => app.act("steps", { table: name, steps: [...info.steps, step], revision: app.view.revision }));
    await changed(savedWords(name, steps));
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
    let counted;
    const blanks = () => (counted ??= app.act("count_blanks", { table: name })), away = (open) => {
      close();
      open();
    }, prepare = () => away(() => prepDialog(app, name)), fills = (columns = []) => away(() => fillDialog(app, name, columns));
    const context = { app, name, kinds, columns: Object.keys(kinds), target, roles: info.roles, blanks, fills };
    const models = !["analysis", "forecasting"].includes(app.view.task);
    const several = start.columns?.length > 1, usable = ([key, fix]) => fix.group && (key !== "python" || app.view.has_code) && (!fix.needs || of(context, ...fix.needs).length);
    const fixes = Object.entries(FIXES).filter(usable);
    /** Buttons for the fixes, by group. */
    const buttons = (some, blanks = models) => h("div", { class: "fixes" }, [...grouped(some, ([, fix]) => fix.group)].map(([group, fixes]) => h("div", null, h("h4", null, group),
      blanks && group === "Blanks" && [button("Fill blanks by statistics…", () => fills(several ? start.columns : []), "text"), h("small", null, "Only for models. The table keeps its blanks.")], fixes.map(([key, fix]) => button(`${fix.title}…`, () => go(key), "text")))));
    const found = h("div", { class: "form looking" }); // keeps room, so that the fixes below do not move away under the mouse
    const go = (key, from = {}) => edit(context, key, { ...start, ...from });
    box.replaceChildren(...[
      changesOf(info).any ? fold("What you changed so far", beforeAfter(info), changesList(app, name, info, changed), h("p", null, button("Save as a new table or file…", () => away(() => saveAsDialog(app, name)), "text")))
        : h("p", null, `Each fix is saved in the table ${name} when you press Save, and you can undo it. ${info.source.inputs || info.source.copied ? "The rows it was made from never change." : `Your file ${info.source.name} never changes.`}`),
      app.view.split?.table === name && !app.view.split.stale && notice("warn", "Test rows are already set aside. After a new step you have to set them aside again."),
      h("h3", null, "Found in this table"), found,
      h("h3", null, start.columns?.length ? `Choose a fix for ${brief(start.columns)}` : "Or choose a fix"),
      buttons(several ? fixes.filter(([, fix]) => fix.many) : fixes),
      several && [h("h3", null, "Fixes for one column, or for whole rows"), buttons(fixes.filter(([, fix]) => !fix.many), false)],
      app.view.task !== "forecasting" && h("p", null, h("small", null, "Scaling, filling with averages, turning labels into numbers and limiting extreme numbers are not here. ", app.view.task === "analysis" ? "Models need those, and this project only explores. " : "They are in "), app.view.task !== "analysis" && button("Preparation…", prepare, "text"))].flat().filter(Boolean));
    await look(context, found, go);
    found.classList.remove("looking");
    atHome = true;
    frame.scrollTop = scrolled; // back to the finding one came from
  }

  /** Another view in the same dialog, with the way back. */
  function view(title, ...body) {
    stop?.();
    if (atHome) scrolled = frame.scrollTop;
    atHome = false;
    box.replaceChildren(h("p", null, button("← All fixes", home, "text")), h("h3", null, title), ...body.filter(Boolean));
    frame.scrollTop = 0;
  }
  async function leaveOut(columns) {
    await saving(() => app.act("roles", { table: name, roles: Object.fromEntries(columns.map((c) => [c, "ignore"])), revision: app.view.revision }));
    await changed(`Saved. ${brief(columns)} ${columns.length > 1 ? "are" : "is"} not used.`);
  }
  /** Leave out many columns at once, except those one wants to keep. */
  function chooseUnused(context, columns, title, why) {
    const picked = pickColumns(context, "Do not use these columns", columns, columns);
    view(title, form("Do not use the ticked columns", () => leaveOut(some(picked)), h("p", null, why, " They stay in the table, and you can use them again at any time."), picked));
  }

  /** What to do about the blanks of one group of columns. Every choice says what it costs. */
  function decide(context, group, rows, go) {
    const { columns } = group, many = columns.length > 1, these = many ? "these columns" : "this column", models = !["analysis", "forecasting"].includes(app.view.task);
    const best = models && group.share >= 0.95 ? "unused" : models && group.share < 0.5 ? "prepare" : "leave", said = (key, words) => (key === best ? `${words} (suggested)` : words);
    const act = {
      leave: ["Leave them blank", app.view.task === "analysis" ? "Averages and counts skip blanks, and nobody mistakes a guess for a measured value." : app.view.task === "forecasting" ? "The table keeps showing what was not measured." : "Models fill blanks by themselves while they learn, from the training rows only.", "Leave as it is", home],
      prepare: models && ["Fill them by statistics", "The app compares ways to fill each column, such as the average or an estimate from the other columns, and shows the effect. Learned from training rows only.", "See the suggestions", () => context.fills(columns)],
      mark: group.together && ["Add one yes/no column", `Says for each row whether ${many ? "they were" : "it was"} filled in. Useful when a blank means "did not happen".`, "Continue", () => go("mark", { columns })],
      unused: app.view.task !== "analysis" && [`Do not use ${these}`, `${group.share >= 0.95 ? "Almost everything is blank, so there is little to learn from. " : ""}${many ? "They stay" : "It stays"} in the table, but models skip ${many ? "them" : "it"}.`, `Do not use ${these}`, () => leaveOut(columns)],
      rows: ["Remove the rows", `${rowCost(group.rows, rows)}${group.rows / rows >= 0.2 ? " That is a large part of the table." : ""}`, "Show what changes", () => go("drop_missing", { columns, now: true })],
      fill: ["Fill in one value by hand", 'The last resort. Only when you know what a blank means, such as 0 or "none".', "Continue", () => go("fill", { columns })],
    };
    const choice = picks("What to do", "blanks", Object.entries(act).filter(([, a]) => a).map(([key, [words, why]]) => [key, said(key, words), why]), best, (key) => (main.textContent = act[key][2]));
    const entry = form(act[best][2], () => act[choice.value][3](), choice.node), main = entry.querySelector("button.main");
    view(`Blanks in ${brief(columns)}`, h("p", null, blankWords(group, rows)), many && h("details", null, h("summary", null, `Show the ${columns.length} columns`), h("p", null, columns.join(", "))), entry);
    entry.querySelector("input:checked").focus();
  }

  /** The blanks of a table: how much, where, and what to do about each group of columns. */
  function blanksPart(context, item, rows, go) {
    const { groups } = item, total = context.columns.length, whole = rows - item.rows, title = "Where the blanks are";
    const line = (g) => h("li", null, h("div", { class: "blank-line" }, h("span", { class: "row" }, shareMark(g.share, "--gold"), h("b", null, pct(g.share))), h("div", null, h("b", null, brief(g.columns)), h("small", null, blankWords(g, rows, true)))),
      h("div", { class: "tools" }, button("What to do…", () => decide(context, g, rows, go), "", { "aria-label": `What to do about blanks in ${brief(g.columns)}` })));
    const level = (title, text, from, to) => {
      const here = groups.filter((g) => g.share >= from && g.share < to), columns = here.flatMap((g) => g.columns);
      if (!here.length) return null;
      return h("section", { "aria-label": title }, h("header", null, h("h4", null, `${title}: ${plural(columns.length, "column")}`), from === 0.5 && app.view.task !== "analysis" && columns.length > 1 && button("Do not use them…", () => chooseUnused(context, columns, "Leave out mostly blank columns", "Models skip the columns you tick."), "text")),
        h("small", null, text), h("ul", { class: "found" }, firstFew(here.map(line), 8)));
    };
    const picture = h("div", { class: "drawing" }, h("p", { role: "status" }, "Drawing where the blanks are…"));
    const shown = [...groups].sort((a, b) => b.share * b.columns.length - a.share * a.columns.length).slice(0, 12).sort((a, b) => b.share - a.share);
    picture.style.setProperty("--lines", shown.length); // the room the drawing will need
    app.run("blank_map", { table: name, groups: shown.map((g) => g.columns) }, title, { always: true }).then((map) => {
      if (!map) return picture.replaceChildren();
      const holder = h("div"), order = select([["alike", "Rows with the same blanks side by side"], ["order", "In the order of the table"]], "alike", () => draw());
      const draw = () => {
        const lines = shown.map((g, i) => ({ label: shortest(g.columns), share: g.share, slices: map[order.value][i] }));
        const text = `${groups.length > shown.length ? `The ${shown.length} largest of ${groups.length} groups of columns. ` : ""}Counted in ${map.note}.`;
        holder.replaceChildren(chart({ title, svg: blankMap(title, lines, map.rows), legend: legendOf([["Blank", "--gold"]]), note: `Each line is a column, or columns that belong together. ${text}`,
          data: { columns: [{ key: "columns" }, { key: "count", label: "number of columns", num: true }, { key: "rows", label: "rows with a blank", num: true }, { key: "blank", label: "share blank" }], rows: shown.map((g) => ({ columns: brief(g.columns), count: g.columns.length, rows: g.rows, blank: pct(g.share) })) },
          keep: (extra) => app.keep({ title: `Blanks in ${name}`, table: name, text: order.value === "alike" ? "Rows with the same blanks are side by side." : "Rows are in the order of the table.", scope: map.note, ...extra }) }));
      };
      draw();
      return picture.replaceChildren(field("Rows", order), holder);
    }).catch((error) => picture.replaceChildren(problem(error))).finally(() => picture.classList.remove("drawing"));
    return h("section", { class: "blanks", "aria-label": "Blanks" }, h("header", null, h("h3", null, "Blanks")),
      h("p", { class: "lead" }, `${num(item.columns.length)} of ${plural(total, "column")} ${item.columns.length === 1 ? "has" : "have"} blanks. ${whole ? `${num(whole)} of ${plural(rows, "row")} ${whole === 1 ? "is" : "are"} complete.` : "No row is complete."}`),
      item.unused > 0 && h("small", null, `${plural(item.unused, "column")} that you do not use ${item.unused === 1 ? "is" : "are"} not counted.`),
      picture,
      level("Mostly blank", "At least half is blank. That is often a sign that something did not happen, not that it was forgotten.", 0.5, 2),
      level("Partly blank", "Models can work with this. Removing rows would cost a noticeable part of the table.", 0.05, 0.5),
      level("Hardly blank", "Less than 5% is blank. Leaving it as it is does little harm.", 0, 0.05));
  }

  async function look(context, found, go) {
    const key = lookedAt(app, name), fresh = !looked.has(key);
    if (fresh) {
      const said = h("p", { role: "status" }, "Looking through the table…");
      found.replaceChildren(said);
      let result;
      for (const j of jobs.going.values()) if (j.kind === "profile") j.cancel().catch(() => {}); // somebody waits for this one
      try {
        result = await lookThrough(app, name, (text, cancel) => {
          stop = text ? cancel : null;
          if (text) said.textContent = `${text}…`;
        });
      } catch (error) {
        return found.replaceChildren(problem(error));
      }
      if (!result) return found.replaceChildren(h("p", null, "Stopped before the end."));
    }
    if (open) seen.add(key);
    const { found: items, note, rows, limits } = looked.get(key), blanks = items.find((i) => i.kind === "blanks");
    const scope = h("small", null, `Looked at ${note}. ${limits}`);
    if (fresh) tell(items.length ? `${plural(items.length, "thing")} found in ${name}.` : `Nothing stands out in ${name}.`);
    const line = (text, why, ...tools) => h("li", null, h("div", null, h("b", null, text), h("small", null, why)), h("div", { class: "tools" }, tools));
    const lines = items.filter((i) => i !== blanks).map((item) => {
      if (item.steps) return line(item.text, item.why, button("Fix…", () => (item.steps[0].op === "dedupe" ? go("dedupe", { step: item.steps[0], now: true }) : go(item.steps[0].op, { columns: item.columns, step: item.steps[0], now: true })), "", { "aria-label": `Fix: ${item.text}` }));
      if (item.types) return line(item.text, item.why, button("Make it a number", async () => {
        await saving(() => app.act("types", { table: name, types: item.types, accept_blanks: true, revision: app.view.revision }));
        await changed(`Saved. ${item.columns[0]} is now a number.`);
      }));
      if (item.kind === "perhaps the same") return line(item.text, item.why, button("Replace…", () => go("replace", { columns: item.columns }), "", { "aria-label": `Replace values in ${item.columns[0]}` }));
      if (!item.roles) return line(item.text, item.why);
      const { columns } = item, many = columns.length > 1, what = many ? `${brief(columns)}. ${item.why}` : item.why;
      return line(item.text, what, many && button("Choose…", () => chooseUnused(context, columns, item.text, item.why), "", { "aria-label": `Choose which of these: ${item.text}` }),
        button(many ? `Do not use these ${columns.length}` : "Do not use it", () => leaveOut(columns), "", { "aria-label": `Do not use ${brief(columns)}` }));
    });
    found.replaceChildren(...[lines.length > 0 ? h("ul", { class: "found" }, firstFew(lines, 8)) : h("p", null, blanks ? "Nothing but blanks stands out." : "Nothing stands out."), blanks && blanksPart(context, blanks, rows, go), scope].filter(Boolean));
  }

  function edit(context, key, from) {
    const fix = FIXES[key], result = h("div", { class: "form" });
    const [read, ...fields] = fix.make(context, from), unfit = fix.needs ? (from.columns ?? []).filter((c) => !of(context, ...fix.needs).includes(c)) : [];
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
      const [lead, ...evidence] = effect(app, name, step, seen), shares = percents(info).filter((c) => step.formula?.includes(c));
      result.replaceChildren(lead, ...shares.map((c) => h("p", { class: "warn" }, `${c} is in percent: 5 means 5%. Divide it by 100 to calculate with it, such as 1 - ${names(app, c)} / 100.`)), h("div", { class: "row" }, button("Save this fix", async () => {
        try {
          await saveStep(step);
        } catch (error) {
          said.replaceChildren(problem(error));
        }
      }, "main")), said, ...evidence);
      result.scrollIntoView({ block: "nearest" });
      return tell(lead.textContent);
    }, fields);
    entry.addEventListener("input", clear);
    entry.addEventListener("change", clear);
    view(fix.title, unfit.length > 0 && notice("warn", `${brief(unfit)} cannot get this fix. It is for columns with ${fix.needs.length > 1 ? `${fix.needs.slice(0, -1).map((k) => KIND_WORDS[k]).join(", ")} or ${KIND_WORDS[fix.needs.at(-1)]}` : KIND_WORDS[fix.needs[0]]}${unfit.includes(context.target) ? ", and never for the column to predict" : ""}.`), entry, result);
    entry.querySelector("select, input, textarea")?.focus();
    if (from.now) entry.requestSubmit();
  }
  home().catch((error) => box.replaceChildren(problem(error)));
}

/** Long lists begin with a few lines, and one button for the others. */
function firstFew(lines, most) {
  if (lines.length <= most + 2) return lines;
  for (const l of lines.slice(most)) l.hidden = true;
  const more = h("li", null, button(`Show ${lines.length - most} more`, () => {
    for (const l of lines) l.hidden = false;
    more.remove();
  }, "text"));
  return [...lines, more];
}
/** A name for one line of a chart, such as "SAESOC, SAEHLG (58)". */
const shortest = (columns) => {
  const all = families(columns).map(([family, members]) => family || members[0]);
  return columns.length === 1 ? columns[0] : `${all.slice(0, 2).join(", ")}${all.length > 2 ? "…" : ""} (${columns.length})`;
};
const blankWords = (g, rows, short = false) => {
  const many = g.columns.length > 1, span = many && !g.together && pct(g.lowest) !== pct(g.highest) ? `${pct(g.lowest)} to ${pct(g.highest)} per column. ` : "";
  return g.together ? `${short ? "" : `${pct(g.share)} blank. `}${num(g.rows)} of ${plural(rows, "row")}${many ? ", the same rows for all of them" : ""}.` : `${span}${num(g.rows)} of ${plural(rows, "row")} have a blank in at least one.`;
};

/** Before and after, in words, pictures and a few rows. */
function effect(app, name, step, seen) {
  const removed = seen.rows_before - seen.rows_after, rowsOnly = seen.examples_are === "rows that go";
  const many = seen.changed.filter((c) => c.rows > 0), fresh = !seen.before;
  const lead = rowsOnly
    ? (removed ? `${plural(removed, "row")} of ${num(seen.rows_before)} go, ${num(seen.rows_after)} stay.` : "No row would go. This fix changes nothing.")
    : !many.length ? (fresh ? "The new column would be blank in every row." : "No value would change. This fix changes nothing.")
      : fresh ? `The new column has a value in ${num(many[0].rows)} of ${plural(seen.rows_before, "row")}.` : `${many.length > 3 ? `${plural(many.reduce((n, c) => n + c.rows, 0), "value")} in ${brief(many.map((c) => c.column))}` : many.map((c) => `${plural(c.rows, "value")} in ${c.column}`).join(", ")} would change. No row is lost.`;
  const picture = (title, f) => {
    if (!f || f.kind === "empty") return null;
    const keep = (extra) => app.keep({ title: `${title} in ${name}`, table: name, text: describeStep(step), scope: seen.note, ...extra });
    if (f.histogram) return h("div", null, h("h4", null, title), chart({ title, keep, svg: histogram(title, f.histogram, seen.column), data: { columns: [{ key: "from" }, { key: "to" }, { key: "rows", num: true }], rows: f.histogram.counts.map((rows, i) => ({ from: f.histogram.edges[i], to: f.histogram.edges[i + 1], rows })) }, note: `Blank in ${plural(f.missing, "row")}.` }));
    const rows = [...f.top.map((t) => ({ label: t.value, value: t.count })), ...(f.other ? [{ label: "All other values", value: f.other, tone: "--c-rest" }] : [])];
    return h("div", null, h("h4", null, title), chart({ title, keep, svg: bars(title, rows), data: { columns: [{ key: "label", label: seen.column }, { key: "value", label: "rows", num: true }], rows }, note: `Blank in ${plural(f.missing, "row")}.` }));
  };
  const examples = seen.examples.length ? table(Object.keys(seen.examples[0]).map((key) => ({ key, label: key === "after" ? (fresh ? seen.column : `${seen.column} after`) : key === "before" ? `${seen.column} before` : key, num: typeof seen.examples[0][key] === "number", render: (r) => (r[key] == null ? h("i", null, "blank") : r[key] === true ? "yes" : r[key] === false ? "no" : asStored(r[key])) })), seen.examples, { label: "Examples" }) : null;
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
  const result = h("div", { class: "form" });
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
      if (seen) tell("What this does to your columns is shown below.");
    } catch (error) {
      shown.replaceWith(problem(error));
    }
  }
  prep.node.open = true;
  const body = form("Save", async () => {
    await app.act("prep", { table: name, prep: read(), revision: app.view.revision });
    close();
    toast(`Saved for new models of ${name}. The table itself does not change.`);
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
