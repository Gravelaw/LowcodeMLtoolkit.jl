// Cleaning one table: looking through it, fixes to pick without a formula, and the preparation for models. The page
// that shows them is in pages-quality.js.
import { ApiError, asStored, button, byProject, chain, checkbox, closer, dialog, field, fold, form, h, input, isType, list, namesRows, notice, num, pct, picks, plural, problem, select, table, tell, tick, toast } from "./core.js";
import { bars, chart, histogram, line } from "./charts.js";
import { formulaBox } from "./formula.js";
import { brief, families, familyOf } from "./columns.js";
import { ruleForm, ruleWords } from "./pages-rules.js";
import { prepForm, prepResult } from "./prep.js";
import { stampWords } from "./saved.js";
import { cellForm, columnsEffect, orderForm } from "./pages-rows.js";
import { datesLink } from "./pages-watched.js";

export const refuse = (text) => { throw new ApiError({ title: text }); };

// ---- formulas, written by the forms so that nobody has to type one

const WORDS = new Set(["and", "or", "not", "in", "is", "if", "else", "for", "None", "True", "False", "lambda", "col"]);
export const formulaName = (app, name) => (/^[A-Za-z_]\w*$/.test(name) && !WORDS.has(name) && !app.info.functions.includes(name) ? name : /[[\]"'\\]/.test(name) ? `col(${JSON.stringify(name)})` : `[${name}]`);
/** The step that makes one column of a date and a time of day. */
export const asOneMoment = (app, { day, clock }) => ({ op: "derive", name: `${day}_with_time`, formula: `with_time(${formulaName(app, day)}, ${formulaName(app, clock)})` });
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
export function conditions({ app, kinds, columns }, first) {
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
      const kind = kinds[column.value], value = valueBox(kind, "Value"), alike = columns.filter((c) => c !== column.value && kinds[c] === kind);
      const other = select(alike, alike[0], null, { "aria-label": "Other column" }), against = select([["value", "this value"], ["column", "another column"]], "value", () => fit(), { "aria-label": "Compare with" });
      const test = select(TEST_KEYS[kind].map((k) => [k, TESTS[k][0]]), "=", () => fit(), { "aria-label": "Test" });
      const fit = () => {
        const alone = ["blank", "filled"].includes(test.value), beside = against.value === "column" && !alone && test.value !== "has";
        against.hidden = alone || test.value === "has" || !alike.length;
        [value.hidden, other.hidden] = [alone || beside, !beside];
      };
      fit();
      line.read = () => TESTS[test.value][1](formulaName(app, column.value), !other.hidden ? formulaName(app, other.value) : value.hidden ? "" : typed(kind, value.value, column.value));
      line.node.replaceChildren(...[column, test, against, value, other, lines.length > 1 && button("Remove", () => {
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

export const of = (context, ...wanted) => context.columns.filter((c) => wanted.includes(context.kinds[c]) && !context.fixed.includes(c));
const newName = (context, start, same = false) => {
  const box = input(start, { required: true, maxlength: 80 });
  let own = false;
  box.addEventListener("input", () => (own = true));
  return { box, propose: (text) => own || (box.value = text.trim()), read: () => (box.value.trim() === "" ? refuse("Give the new column a name.") : context.columns.includes(box.value.trim()) && !(same && box.value.trim() === start) ? refuse(`There is already a column named "${box.value.trim()}". Choose another name.`) : box.value.trim()) };
};
/** What leaves the old column out after a new one was made from it. */
const unused = (box, column) => (box.checked ? { then: { op: "columns", leave_out: [column.value] } } : {});
export const KIND_WORDS = { number: "numbers", text: "text", date: "dates", "yes/no": "yes or no" };
export const some = (picked) => (picked.chosen.length ? picked.chosen : refuse("Tick at least one column in the list."));
/**
 * One column. Nothing is chosen when another one was asked for, or several: a fix must not land on a column nobody
 * meant. When one column is ticked in the list later, it is taken here too.
 */
export const pickOne = (context, options, wanted = [], onchange) => {
  const right = !wanted.length || (wanted.length === 1 && options.includes(wanted[0]));
  const box = select(right ? options : [["", "Choose a column"], ...options], right ? wanted[0] ?? options[0] : "", onchange, { required: true });
  context.follow((ticked) => {
    if (ticked.length !== 1 || !options.includes(ticked[0]) || box.value === ticked[0]) return;
    box.value = ticked[0];
    box.dispatchEvent(new Event("change", { bubbles: true }));
  });
  return box;
};
const math = { "+": "plus", "-": "minus", "*": "times", "/": "divided by" };
const ACROSS = { total: ["The total", "total of"], average: ["The average", "average of"], min: ["The smallest", "smallest of"], max: ["The largest", "largest of"], filled: ["How many are filled in", "number filled in of"] };
const PARTS = { year: "Year", month: "Month (1 to 12)", day: "Day of the month", weekday: "Day of the week (Monday is 1)", hour: "Hour" };

/** Columns that the import read as percentages. Its note says so; a formula has to know. */
export const percents = (info) => info.notes.flatMap((n) => n.match(/^'(.+)' is in percent:/)?.[1] ?? []).map((c) => info.renamed[c] ?? c);

export const WAYS = {
  forward: ["The last known value", "Carried forward from the row before."], backward: ["The next known value", "Carried back from the row after."], between: ["Between the two", "On a straight line from the last to the next known number."],
  same: ["The same value as its other rows", "For what never changes, such as the birth year of a patient or the material of a product. Taken from any other row of the same one."],
  median: ["The middle value", "The median. A few extreme numbers cannot pull it away."], mean: ["The average", "For numbers that spread evenly around their middle."], common: ["The most common value", "For text, yes/no and codes."],
};
/** A form that fills blanks from other rows. `ways`: keys of WAYS. With neighbours it matters which row comes first. */
function fromRows(context, start, ways, neighbours) {
  const { app, columns, kinds, fact } = context, picked = context.pick("Columns", columns.filter((c) => !context.fixed.includes(c) || app.view.task === "forecasting"));
  const numbers = picked.chosen.length > 0 && picked.chosen.every((c) => kinds[c] === "number"), way = picks("Fill with", "way", ways.map((k) => [k, ...WAYS[k]]), start.how ?? (neighbours || numbers ? ways[0] : "common"), () => warn());
  // Who the rows are about: a column that names something and occurs more than once.
  const named = columns.filter((c) => context.roles[c] === "id" || context.roles[c] === "group" || namesRows(c)), alone = named.filter((c) => fact(c) && fact(c).unique === fact(c).count && !fact(c).missing), who = named.filter((c) => !alone.includes(c));
  const within = chain("Separately for each", [...who, ...columns.filter((c) => !who.includes(c) && !alone.includes(c) && !context.fixed.includes(c))], neighbours ? who.slice(0, 1) : [], { none: neighbours ? "All rows in one line" : "All rows together", then: "And for each", hint: neighbours ? "So that nothing is copied from one patient, shop or player to another." : "Such as the average of the same age group." });
  const orders = columns.filter((c) => ["date", "number"].includes(kinds[c]) && !context.fixed.includes(c) && !named.includes(c)), usual = orders.find((c) => kinds[c] === "date") ?? orders.find((c) => /day|date|time|visit|week|month|year/i.test(c)) ?? "";
  const order = chain("Which row comes first", orders, usual ? [usual] : [], { none: "The order of the table", then: "If that is the same, by", hint: "The lowest number or the earliest date comes first. Rows that are the same in all of these keep the order of the table." }), care = h("div", { class: "form" });
  const warn = () => {
    const fact = way.value === "same", apart = within.chosen.length > 0;
    order.node.hidden = fact;
    care.replaceChildren(...[
      fact && (apart ? h("small", null, `A blank stays when the same ${within.chosen.join(" and ")} holds different values, or none.`) : notice("warn", "Choose what names the patient or product, so that no value comes from another one.")),
      neighbours && !fact && !apart && notice("warn", alone.length ? `Every row has its own ${alone[0]}. This would copy the value of one ${alone[0]} to the next one.` : "Rows next to each other must belong together, such as visits of one patient or days of one shop."),
      neighbours && !["analysis", "forecasting"].includes(app.view.task) && h("small", null, "For models: the next value may not be known yet when you predict. A single new row has no neighbours, so its blank stays and the preparation fills it."),
      !neighbours && !apart && who.length > 0 && notice("warn", `Several rows have the same ${who[0]}. The value would come from every ${who[0]} together. To stay with the same one, use "${FIXES.fill_rows.title}", or choose it under "Separately for each".`),
      !neighbours && h("small", null, "Every blank gets the same value, so the numbers look less spread out than they are. Charts and tests on this table count them as measured.")
    ].filter(Boolean));
  };
  warn();
  within.node.addEventListener("change", warn);
  const inOrder = () => (order.chosen.length > 1 ? order.chosen : order.chosen[0]); // one column is written as before
  return [() => ({ op: "fill", columns: some(picked), how: way.value, ...(within.chosen.length ? { within: within.chosen } : {}), ...(neighbours && way.value !== "same" && order.chosen.length ? { order: inOrder() } : {}) }),
    picked, way.node, within.node, neighbours && order.node, care];
}

/** Spellings of one column that may be the same, each with a tick and the name that stays. Nothing is ticked before. */
function similar({ app, name, follow }, picked, now = false) {
  const list = h("div", { class: "form" }), said = h("div", { role: "status" }), groups = [];
  const alike = select([["normal", "Normal: typing errors too"], ["strict", "Strict: only capitals, spaces, accents"], ["loose", "Loose: more typing errors"]], "normal");
  const times = input(10, { type: "number", min: 1, max: 100 });
  let of = null;
  const clear = () => {
    groups.length = 0;
    list.replaceChildren();
    said.replaceChildren();
    of = null;
  };
  const draw = (found) => {
    clear();
    of = found.column;
    said.replaceChildren(h("p", null, found.groups.length ? `Are these the same? ${plural(found.groups.length, "group")}, none ticked.${found.more ? ` ${num(found.more)} more are not shown.` : ""}` : "No spellings look alike."));
    for (const kind of ["the same", "perhaps"]) {
      const those = found.groups.filter((g) => g.kind === kind);
      if (!those.length) continue;
      list.append(h("h3", null, kind === "perhaps" ? "Perhaps a typing error" : "Only written differently"), ...those.map((g) => {
        const box = checkbox(false), to = input(g.to, { maxlength: 500, hidden: true, "aria-label": `Name for ${g.to}` });
        box.addEventListener("change", () => (to.hidden = !box.checked));
        groups.push({ box, to, group: g });
        return h("div", { class: "form" }, tick([h("b", null, g.to), ` ${num(g.rows)} `, h("small", null, g.values.slice(0, 6).map((v) => `${v.value} ${num(v.rows)}`).join(", "), g.values.length > 6 && ` and ${g.values.length - 6} more`)], box), to);
      }));
    }
  };
  const find = async (accept_time = false) => {
    clear();
    const [column, ...others] = picked.chosen;
    if (!column || others.length) return void said.replaceChildren(h("p", null, "Tick one column in the list, with text."));
    const say = (text) => said.replaceChildren(...(text ? [h("p", { class: "stage" }, `${text}…`)] : []));
    say("Comparing the spellings");
    try {
      const found = await app.run("similar", { table: name, column, alike: alike.value, times: Math.min(100, Math.max(1, Number(times.value) || 10)), accept_time }, `Similar spellings in ${column}`, { always: true, say });
      if (!found) return clear();
      if (picked.chosen[0] !== column) return clear();
      if (found.asks) return void said.replaceChildren(h("p", null, `${column} has ${num(found.values)} different values. Comparing them takes about ${plural(found.asks.seconds, "second")} or longer.`), button("Compare them", () => find(true)));
      return draw(found);
    } catch (error) {
      return void said.replaceChildren(problem(error));
    }
  };
  follow(() => of && (picked.chosen.length !== 1 || picked.chosen[0] !== of) && clear());
  if (now) queueMicrotask(() => find());
  return {
    node: h("div", { class: "form" }, h("div", { class: "row" }, button("Find similar spellings", () => find())), said, list, fold("How alike", field("Which ones", alike), field("How much rarer", times, "The common spelling has at least so many rows for each row of the rare one."))),
    read: () => Object.fromEntries(groups.filter((g) => g.box.checked).flatMap(({ to, group }) => {
      const name = to.value.trim() || group.to;
      return [group.to, ...group.values.map((v) => v.value)].filter((v) => v !== name).map((v) => [v, name]);
    })),
  };
}

const MOST_NEW = 200; // as in from_base.py: more new columns need a yes
export const FIXES = {
  drop_missing: { group: "Blanks", many: true, blanks: true, title: "Remove rows with blanks", make(context, start) {
    const picked = context.pick("Remove a row when any of these is blank", context.columns);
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
    return [() => ({ op: "derive", name: name.read(), formula: `if_else(is_missing(${formulaName(context.app, columns[0])}), "no", "yes")` }), h("p", null, `Adds one column that says "no" in rows where ${brief(columns)} ${columns.length > 1 ? "are" : "is"} blank, and "yes" in all others. Nothing else changes.`), field("Name of the new column", name.box)];
  } },
  fill_rows: { rows: true, group: "Blanks", many: true, blanks: true, title: "Fill from the row before or after", make: (context, start) => fromRows(context, start, context.app.view.task === "forecasting" ? ["forward"] : ["forward", "backward", "between", "same"], true) },
  fill_statistic: { rows: true, group: "Blanks", many: true, blanks: true, title: "Fill blanks by statistics", task: "analysis", make: (context, start) => fromRows(context, start, ["median", "mean", "common"], false) },
  fill: { rows: true, group: "Blanks", many: true, blanks: true, title: "Fill in one value by hand", needs: ["number", "text", "date", "yes/no"], make(context, start) {
    const value = input("", { required: true });
    const all = of(context, "number", "text", "date", "yes/no").filter((c) => context.roles[c] !== "id");
    const picked = context.pick("Columns", all);
    return [() => ({ op: "fill", columns: some(picked), value: value.value.trim() }), h("p", null, "Only when you know what a blank means. A guess here looks like a measured value to everyone who uses the table. ", context.app.view.task !== "analysis" && context.app.view.task !== "forecasting" && ["For numbers that were not measured, use ", button("Fill blanks by statistics…", () => context.fills(picked.chosen), "text"), " instead."]),
      picked, field("Fill blanks with", value, 'Such as 0 or "none", when nothing happened.')];
  } },
  blank: { rows: true, group: "Blanks", many: true, title: "Turn wrong values into blanks", needs: ["number", "text", "date"], make(context, start) {
    const options = of(context, "number", "text", "date"), picked = context.pick("Columns", options);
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
    return [read, field("Values that mean 'not known'", values, "Such as 99. Separate them with commas."), context.finder(values), picked, limits];
  } },
  filter: { group: "Rows", title: "Keep or remove rows", make(context, start) {
    const what = select([["keep", "Keep only the rows where"], ["remove", "Remove the rows where"], ["rule", "Only warn: set a rule"]], start.rule ? "rule" : "keep", () => draw()), tests = conditions(context, start.columns?.[0]);
    const [rule, asked] = ruleForm(context, conditions(context, start.columns?.[0]), start, { conditions, pickOne, of, some, typed, refuse }), box = h("div", { class: "form" });
    const draw = () => box.replaceChildren(...(what.value === "rule" ? [asked] : [...tests.nodes, context.app.view.task !== "analysis" && h("small", null, "Only removes rows to learn from. New rows to predict always get an answer.")]).filter(Boolean));
    draw();
    // A blank is neither true nor false. Rows are only removed when the condition is really true.
    return [() => (what.value === "rule" ? { op: "rule", rule: rule() } : { op: "filter", formula: what.value === "keep" ? tests.formula() : `not if_missing(${tests.formula()}, False)` }), field("What to do", what), box];
  } },
  dedupe: { group: "Rows", title: "Remove repeated rows", make(context) {
    const same = context.pick("Rows are the same when these match", context.columns, { hint: "None ticked means that everything must match." });
    const ranks = context.columns.filter((c) => ["number", "date"].includes(context.kinds[c])), dates = ranks.filter((c) => context.kinds[c] === "date");
    const keep = select([["first", "The first one"], ["last", "The last one"], ...(ranks.length ? [["highest", "The one with the highest value"], ["lowest", "The one with the lowest value"]] : []), ["none", "None of them"]], "first", () => fit());
    const by = select([...dates, ...ranks.filter((c) => !dates.includes(c))], dates[0] ?? ranks[0]), high = field("Of which column", by, "Such as the newest date. A blank never wins. Of two that are as high, the first one stays.");
    // What the row that stays takes from the others that are the same: nothing, unless somebody says so.
    const takes = context.columns.map((c) => {
      const type = context.app.view.tables[context.name].types[c], whole = isType(type, "whole"), counts = context.kinds[c] === "number" && type !== "time";
      return { c, box: select([["", "Its own value"], ["filled", "Fill a blank from the others"], ...(["number", "date"].includes(context.kinds[c]) ? [["highest", "The highest of all"], ["lowest", "The lowest of all"]] : []), ...(counts ? [...(whole ? [] : [["average", "The average of all"]]), ["total", "The total of all"]] : [])], "") };
    });
    const merging = h("div");
    const fit = () => {
      high.hidden = !["highest", "lowest"].includes(keep.value);
      merging.hidden = !same.chosen.length || keep.value === "none";
    };
    const drawTakes = () => {
      const open = merging.querySelector("details")?.open ?? (same.chosen.length === 1 && context.roles[same.chosen[0]] === "group"), asked = takes.filter((t) => !same.chosen.includes(t.c));
      merging.replaceChildren(fold("Merge: take values from the rows that go", h("div", { class: "row" }, button("Fill all blanks from the others", () => {
        for (const t of asked) t.box.value ||= "filled";
        merging.dispatchEvent(new Event("change", { bubbles: true }));
      }, "text")), ...asked.map((t) => field(t.c, t.box))));
      merging.querySelector("details").open = open;
      fit();
    };
    context.follow(drawTakes);
    drawTakes();
    return [() => ({ op: "dedupe", ...(same.chosen.length ? { columns: same.chosen } : {}), ...(keep.value === "first" ? {} : { keep: keep.value }), ...(high.hidden ? {} : { by: by.value }), ...(!merging.hidden && takes.some((t) => t.box.value && !same.chosen.includes(t.c)) ? { take: Object.fromEntries(takes.filter((t) => t.box.value && !same.chosen.includes(t.c)).map((t) => [t.c, t.box.value])) } : {}) }), same, field("Which row stays", keep), high, merging];
  } },
  cell: { group: "Values", title: "Correct one value", make: cellForm },
  replace: { rows: true, group: "Values", many: true, title: "Replace values", needs: ["text", "number", "date", "yes/no"], make(context, start) {
    const picked = context.pick("Columns", of(context, "text", "number", "date", "yes/no")), { match, any_case, type } = start.step ?? {};
    const quoted = (v) => (/^\s|\s$|^"|^$/.test(v) ? `"${v}"` : v), given = Object.entries(start.step?.values ?? {}).map(([a, b]) => `${quoted(a)} = ${quoted(String(b))}`), alikes = similar(context, picked, start.similar);
    const pairs = h("textarea", { rows: Math.min(10, Math.max(4, given.length)), value: given.join("\n") }), lines = field("Old = new, one per line", pairs, 'Quotes keep a space at the end, or say that nothing stays: " kg" = "".');
    const find = select([["whole", "A whole value"], ["part", "Letters in a value"], ["pattern", "A pattern"]], match ?? "whole", () => fit()), loose = checkbox(Boolean(any_case));
    const becomes = select([["keep", "Stays what it is"], ["number", "Becomes a number with decimals"], ["text", "Becomes text"]], type ?? "keep"), asked = field("A column without text", becomes, "When a new value does not fit, such as a word among numbers.");
    const rules = h("small", null, "In a pattern, \\d is a digit, . is any sign, + means one or more, and ^ and $ are the beginning and the end. $1 in the new text is what the first pair of brackets found.");
    const fit = () => {
      const other = picked.chosen.some((c) => context.kinds[c] !== "text");
      alikes.node.hidden = find.value !== "whole" || other;
      asked.hidden = find.value !== "whole" || !other;
      rules.hidden = find.value !== "pattern";
      pairs.placeholder = { whole: "N.Y. = New York\nNYC = New York", part: 'Str. = Street\n" kg" = ""', pattern: "^0+ = \"\"\n(\\d+) ?kg = $1" }[find.value];
    };
    picked.addEventListener("change", fit);
    fit();
    const side = (text) => (/^\s*".*"\s*$/.test(text) ? text.trim().slice(1, -1) : text.trim());
    const read = () => {
      const columns = some(picked), whole = find.value === "whole", other = columns.filter((c) => context.kinds[c] !== "text"), ticked = alikes.node.hidden ? {} : alikes.read();
      if (!whole && other.length) refuse(`${brief(other)} ${other.length > 1 ? "do" : "does"} not hold text. Only whole values can be replaced there.`);
      const how = { ...(columns.length > 1 ? { columns } : { column: columns[0] }), ...(whole ? {} : { match: find.value }), ...(loose.checked ? { any_case: true } : {}), ...(whole && other.length ? { type: becomes.value } : {}) };
      if (given.length && pairs.value === given.join("\n")) return { op: "replace", ...how, values: { ...ticked, ...start.step.values } };
      const written = pairs.value.split("\n").filter((l) => l.trim());
      const wrong = written.find((l) => !l.includes("="));
      if (wrong) refuse(`Write "old = new" on every line. This line has no "=": ${wrong}`);
      if (!written.length && !Object.keys(ticked).length) refuse(alikes.node.hidden ? "Write what to replace." : "Tick spellings that are the same, or write what to replace.");
      return { op: "replace", ...how, values: { ...ticked, ...Object.fromEntries(written.map((l) => [side(l.slice(0, l.indexOf("="))), side(l.slice(l.indexOf("=") + 1))])) } };
    };
    return [read, picked, field("What to find", find), rules, alikes.node, lines, tick("Capitals make no difference", loose), asked];
  } },
  tidy: { rows: true, group: "Values", many: true, title: "Tidy up text", needs: ["text"], make(context, start) {
    const all = of(context, "text"), picked = context.pick("Columns", all), accents = checkbox(Boolean(start.step?.accents));
    const letters = select([["", "Leave as they are"], ["title", "First Letter Large"], ["lower", "all small"], ["upper", "ALL LARGE"]], start.step?.case ?? "");
    return [() => ({ op: "tidy", columns: some(picked), ...(letters.value ? { case: letters.value } : {}), ...(accents.checked ? { accents: true } : {}) }), picked, field("Letters", letters, "So that Oslo, OSLO and oslo count as the same."), tick("Without accents, so São becomes Sao", accents), h("small", null, "Extra spaces are removed as well.")];
  } },
  letters: { rows: true, group: "Values", many: true, title: "Repair broken letters", needs: ["text"], make(context) {
    const picked = context.pick("Columns", of(context, "text"));
    return [() => ({ op: "letters", columns: some(picked) }), h("p", null, "Turns SÃ£o back into São. That happens when a file is saved in one encoding and read in another. Only a value that can be put right without a loss changes."), picked];
  } },
  split: { group: "New column", title: "Split a column", needs: ["text"], make(context, start) {
    const away = checkbox(false);
    const { app } = context, column = pickOne(context, of(context, "text"), start.columns, () => fresh()), said = h("small", { role: "status" });
    const way = select([["mark", "At a mark"], ["at", "After so many letters"], ["pattern", "By a pattern"], ["entries", "A list, by its entries"]], "mark", () => {
      where.value = "";
      fresh();
    }), where = input(""), places = field("Which mark", where), words = places.firstElementChild, count = input("", { type: "number", min: 2, max: 20 }), names = h("textarea", { rows: 3 });
    let named = false, wait, asked = 0;
    const HINTS = { mark: ["Which mark", "found by itself"], at: ["After how many letters", "3, 5"], pattern: ["Which pattern", "[,;] *"], entries: ["", ""] };
    const find = (own) => app.act("split_column", { table: context.name, column: column.value, ...asks(), ...(own && named ? { into: names.value.split("\n").map((n) => n.trim()).filter(Boolean) } : count.value ? { into: Number(count.value) } : {}) });
    const asks = () => {
      const text = where.value;
      if (way.value === "entries") return { entries: true };
      if (text === "") return way.value === "mark" ? {} : refuse(`Say ${HINTS[way.value][0].toLowerCase()}.`);
      return way.value === "at" ? { at: text.split(",").map((n) => (/^\s*\d+\s*$/.test(n) ? Number(n) : refuse("Write whole numbers with commas, such as 3, 5."))) } : { [way.value]: text };
    };
    const tellParts = (seen) => {
      const left = way.value === "mark" && !seen.entries ? "The last column keeps what is left over." : way.value === "at" ? "" : "What is left over is not kept.";
      const more = seen.more > 0 && `${plural(seen.more, "row")} ${seen.more === 1 ? "has" : "have"} more parts. ${left}`, fewer = seen.fewer > 0 && `${plural(seen.fewer, "row")} ${seen.fewer === 1 ? "has" : "have"} fewer, so the last columns are blank there.`;
      said.textContent = [seen.entries && way.value === "mark" && "These are lists, so each entry gets a column.", seen.mark !== undefined && where.value === "" && `Split at ${JSON.stringify(seen.mark)}.`, more, fewer, !more && !fewer && "Every row has as many parts."].filter(Boolean).join(" ");
    };
    /** Look again after a pause: how many columns there would be, and what they are called. */
    const look = () => {
      const mine = ++asked;
      clearTimeout(wait);
      if (!column.value || (["at", "pattern"].includes(way.value) && where.value === "")) return void (said.textContent = "");
      wait = setTimeout(async () => {
        try {
          const seen = await find(false);
          if (mine !== asked) return;
          if (!named) names.value = seen.steps.map((s) => s.name).join("\n");
          names.rows = Math.min(10, seen.steps.length);
          tellParts(seen);
        } catch (error) {
          if (mine === asked) said.textContent = error.message;
        }
      }, 300);
    };
    const fresh = () => {
      [words.textContent, where.placeholder] = HINTS[way.value];
      places.hidden = way.value === "entries";
      named = false;
      count.value = "";
      look();
    };
    where.addEventListener("input", look);
    count.addEventListener("input", () => {
      named = false;
      look();
    });
    names.addEventListener("input", () => (named = names.value.trim() !== ""));
    fresh();
    const read = async () => {
      if (!column.value) refuse("Choose a column.");
      const seen = await find(true);
      tellParts(seen);
      return { op: "several", steps: seen.steps, said: said.textContent, ...unused(away, column) };
    };
    return [read, field("Column", column), field("Where to split", way), places, field("How many columns", count, "Left empty: as many as the rows need."), field("Names of the new columns, one per line", names), said, tick("Leave the old column out afterwards", away)];
  } },
  join: { group: "New column", many: true, title: "Put columns together", make(context) {
    const picked = context.pick("Columns", context.columns.filter((c) => !context.fixed.includes(c))), mark = input(" ", { maxlength: 20 }), name = newName(context, "");
    const blanks = select([["join", "Leave it out, with its mark"], ["join_all", "Keep its place"]], "join");
    const propose = () => name.propose(picked.chosen.length ? brief(picked.chosen, 3).replace(/ \(\d+ columns\)/g, "") : "");
    picked.addEventListener("change", propose);
    propose();
    const read = () => {
      const columns = some(picked);
      if (columns.length < 2) refuse("Tick at least two columns.");
      return { op: "derive", name: name.read(), formula: `${blanks.value}(${JSON.stringify(mark.value)}, ${columns.map((c) => formulaName(context.app, c)).join(", ")})` };
    };
    return [read, picked, field("What stands between them", mark, "A space, a comma, or nothing."), field("When one is blank", blanks), field("Name of the new column", name.box)];
  } },
  take: { group: "New column", title: "Take a part out of a text", needs: ["text"], make(context, start) {
    const away = checkbox(false), { app } = context, name = newName(context, ""), propose = () => {
      number.hidden = what.value !== "number";
      marks.hidden = what.value !== "inside";
      name.propose(column.value && `${column.value} ${what.value === "number" ? "number" : "part"}`);
    };
    const column = pickOne(context, of(context, "text"), start.columns, () => propose()), what = select([["number", "A number"], ["inside", "What stands between two marks"]], "number", () => propose());
    const which = select([[1, "The first one"], [2, "The second one"], [3, "The third one"], [4, "The fourth one"]], 1), decimal = select([[".", "1,234.5"], [",", "1.234,5"]], "."), number = h("div", { class: "two" }, field("Which number", which), field("Written like", decimal));
    const before = input("("), after = input(")"), marks = h("div", { class: "two" }, field("After", before, "Empty: from the beginning"), field("Before", after, "Empty: to the end"));
    propose();
    const read = () => {
      if (!column.value) refuse("Choose a column.");
      if (what.value === "inside" && !before.value && !after.value) refuse("Write at least one mark.");
      const c = formulaName(app, column.value);
      const step = { op: "derive", name: name.read(), formula: what.value === "number" ? `number_in(${c}, ${which.value}${decimal.value === "," ? ', ","' : ""})` : `inside(${c}, ${JSON.stringify(before.value)}, ${JSON.stringify(after.value)})` };
      return away.checked ? { op: "several", steps: [step], ...unused(away, column) } : step;
    };
    return [read, field("Column", column), field("Take out", what), number, marks, field("Name of the new column", name.box), tick("Leave the old column out afterwards", away)];
  } },
  math: { group: "New column", title: "Calculate with two columns", needs: ["number"], make(context, start) {
    const { app } = context, all = context.columns.filter((c) => context.kinds[c] === "number" && !context.fixed.includes(c)), name = newName(context, "");
    const first = pickOne(context, all, start.columns, () => propose()), sign = select(Object.entries(math), "/", () => propose());
    const second = select([...all, ["", "a fixed number"]], all.find((c) => c !== first.value) ?? "", () => propose()), fixed = input("", { inputmode: "decimal", oninput: () => propose() }), number = field("Fixed number", fixed);
    const propose = () => {
      number.hidden = second.value !== "";
      name.propose(`${first.value} ${math[sign.value]} ${second.value || fixed.value.trim()}`.trim());
    };
    propose();
    return [() => ({ op: "derive", name: name.read(), formula: `${formulaName(app, first.value)} ${sign.value} ${second.value ? formulaName(app, second.value) : typed("number", fixed.value, "the fixed number")}` }),
      field("Column", first), field("Calculation", sign), field("With", second), number, field("Name of the new column", name.box)];
  } },
  across: { group: "New column", many: true, title: "Calculate across several columns", make(context, start) {
    const picked = context.pick("Columns", context.columns.filter((c) => !context.fixed.includes(c))), what = select(Object.entries(ACROSS).map(([key, [words]]) => [key, words]), "total", () => propose()), name = newName(context, "");
    const propose = () => name.propose(picked.chosen.length ? `${ACROSS[what.value][1]} ${brief(picked.chosen, 2).replace(/ \(\d+ columns\)/g, "")}` : "");
    picked.addEventListener("change", propose);
    propose();
    const read = () => {
      const columns = some(picked), other = columns.filter((c) => context.kinds[c] !== "number");
      if (what.value !== "filled" && other.length) refuse(`${brief(other)} ${other.length > 1 ? "do" : "does"} not hold numbers. Only "${ACROSS.filled[0]}" works there.`);
      return { op: "derive", name: name.read(), formula: `${what.value}(${columns.map((c) => formulaName(context.app, c)).join(", ")})` };
    };
    return [read, picked, field("Calculate for each row", what, "Blanks do not count."), field("Name of the new column", name.box)];
  } },
  change: { group: "New column", many: true, needs: ["number"], title: "Change against a base column", make(context, start) {
    const all = of(context, "number"), picked = context.pick("Columns to compare", all), several = checkbox(false), yes = tick("", several), example = h("small", { role: "status" });
    const first = () => (picked.chosen.length > 1 ? picked.chosen[0] : ""), rest = () => picked.chosen.filter((c) => c !== base.value);
    const base = select([["", "Choose a column"], ...all], first(), () => {
      own = true;
      say();
    }, { required: true });
    const way = picks("As", "way", [["difference", "A difference", "The column minus the base, in the unit of the column."], ["percent", "Percent of the base", "A base of 0 gives a blank."]], "difference", () => say());
    let own = false; // the first ticked column is the base until somebody chooses one
    const say = () => {
      const columns = rest(), name = (c) => `${c}_change${way.value === "percent" ? "_percent" : ""}`;
      yes.hidden = columns.length <= MOST_NEW;
      yes.lastChild.textContent = `Yes, make ${plural(columns.length, "new column")}`;
      example.textContent = base.value && columns.length ? `${plural(columns.length, "new column")}, each minus ${base.value}: ${brief(columns.slice(0, 3).map(name), 3)}${columns.length > 3 ? " and so on" : ""}.` : "Such as visit 2 to 40, each against visit 1. Every column gets one new column.";
    };
    picked.addEventListener("change", () => {
      if (!own) base.value = first();
      say();
    });
    say();
    const read = () => {
      if (!base.value) refuse("Choose the column that the others are compared with.");
      const columns = rest();
      if (!columns.length) refuse(`Tick at least one column besides ${base.value}.`);
      if (!yes.hidden && !several.checked) refuse(`This makes ${num(columns.length)} new columns. Say yes to so many, or tick fewer.`);
      return { op: "change", base: base.value, columns, percent: way.value === "percent" };
    };
    return [read, picked, field("Base column", base, "What the others are compared with, such as the first visit."), way.node, example, yes,
      h("small", null, "One row per visit instead? ", h("a", { href: context.app.address("data", { view: "combine", how: "earlier", table: context.name }) }, "Add columns from earlier rows"))];
  } },
  date: { group: "New column", title: "Take a part of a date", needs: ["date"], make(context, start) {
    const name = newName(context, ""), propose = () => name.propose(`${column.value} ${part.value}`);
    const column = pickOne(context, of(context, "date"), start.columns, () => propose()), part = select(Object.entries(PARTS), "year", () => propose());
    propose();
    return [() => ({ op: "derive", name: name.read(), formula: `${part.value}(${formulaName(context.app, column.value)})` }), field("Date", column), field("Part", part), field("Name of the new column", name.box)];
  } },
  between: { group: "New column", title: "Time between two dates", needs: ["date"], make(context, start) {
    const { app } = context, all = of(context, "date"), name = newName(context, "");
    const from = pickOne(context, all, start.columns, () => propose()), to = select([...all.map((c) => [c, c]), ["", "a fixed date"]], all.find((c) => c !== from.value) ?? "", () => propose());
    const fixed = input("", { placeholder: "2024-02-01" }), day = field("Fixed date", fixed), unit = select([["years", "full years"], ["months", "full months"], ["days", "days"]], "years", () => propose());
    const propose = () => {
      day.hidden = to.value !== "";
      name.propose(`${unit.value} since ${from.value}`);
    };
    propose();
    const read = () => {
      const dates = `(${formulaName(app, from.value)}, ${to.value ? formulaName(app, to.value) : `date(${typed("date", fixed.value, "the fixed date")})`})`;
      return { op: "derive", name: name.read(), formula: `${unit.value}_between${dates}` };
    };
    return [read, field("From", from), field("To", to), day, field("In", unit, "From a birth date to a fixed date in years gives an age."), field("Name of the new column", name.box), datesLink(app, context.name, () => app.reload(), "How long until something happened, also where it has not yet…")];
  } },
  groups: { group: "New column", title: "Put numbers into groups", needs: ["number"], make(context, start) {
    const { app } = context, name = newName(context, ""), propose = () => name.propose(`${column.value} group`);
    const column = pickOne(context, of(context, "number"), start.columns, () => propose()), cuts = input("", { required: true, placeholder: "18, 40, 65" });
    propose();
    const read = () => {
      const at = cuts.value.split(",").map((v) => v.trim()).filter(Boolean).map((v) => (Number.isFinite(Number(v)) ? Number(v) : refuse(`"${v}" is not a number.`)));
      if (!at.length || at.some((v, i) => i && v <= at[i - 1])) refuse("Write the limits from low to high, such as 18, 40, 65.");
      const c = formulaName(app, column.value), labels = [`under ${at[0]}`, ...at.slice(1).map((v, i) => `${at[i]} to under ${v}`), `${at.at(-1)} and over`];
      return { op: "derive", name: name.read(), formula: `if_else(is_missing(${c}), None, ${at.reduceRight((rest, v, i) => `if_else(${c} < ${v}, ${JSON.stringify(labels[i])}, ${rest})`, JSON.stringify(labels.at(-1)))})` };
    };
    return [read, field("Column", column), field("Limits", cuts, "18, 40, 65 gives four groups: under 18, 18 to under 40, 40 to under 65, 65 and over."), field("Name of the new column", name.box)];
  } },
  flag: { group: "New column", title: "Mark rows with yes or no", make(context, start) {
    const name = newName(context, ""), columns = context.columns.filter((c) => !context.fixed.includes(c)), tests = conditions({ ...context, columns }, start.columns?.[0]);
    return [() => ({ op: "derive", name: name.read(), formula: `if_else(is_missing(${tests.formula()}), None, if_else(${tests.formula()}, "yes", "no"))` }), h("p", null, "Yes when"), ...tests.nodes, h("small", null, "Where a blank leaves it open, the new column is blank too."), field("Name of the new column", name.box)];
  } },
  units: { group: "New column", title: "Numbers with units", needs: ["text"], make(context, start) {
    const { app } = context, units = Object.values(app.info.units).flat(), known = start.step?.formula?.match(/"([^"]+)"\)$/)?.[1] ?? Object.keys(lastLook(app, context.name)?.found.find((f) => f.kind === "units" && f.columns.includes(start.columns?.[0]))?.units ?? {})[0] ?? "kg";
    const name = newName(context, start.step?.name ?? ""), propose = () => {
      const kind = Object.values(app.info.units).find((all) => all.includes(unit.value));
      plain.replaceChildren(...[["", "stay blank"], ...kind.map((u) => [u, `are in ${u}`])].map(([v, words]) => h("option", { value: v }, words)));
      name.propose(column.value && `${column.value}_in_${unit.value}`);
    };
    const column = pickOne(context, of(context, "text"), start.columns, () => propose()), unit = select(units, known, () => propose()), plain = select([], "");
    propose();
    return [() => ({ op: "derive", name: name.read(), formula: `in_unit(${formulaName(app, column.value)}, ${JSON.stringify(unit.value)}${plain.value ? `, ${JSON.stringify(plain.value)}` : ""})` }),
      field("Column", column, "Such as 52 kg and 10 lb."), field("Turn everything into", unit), field("Numbers without a unit", plain), field("Name of the new column", name.box),
      h("small", null, "A unit that is not known here becomes blank. In new rows to predict, it is an error.")];
  } },
  derive: { group: "New column", title: "Write a formula", make(context, start) {
    const name = newName(context, start.step?.name ?? "", start.at !== undefined), formula = formulaBox(context, start.step?.formula ?? "", { label: "Formula", written: formulaName, at: start.at, refuse });
    return [() => ({ op: "derive", name: name.read(), formula: formula.read() }), field("New column", name.box), formula.node];
  } },
  where: { group: "Rows", title: "Keep rows by a formula", make(context, start) {
    const formula = formulaBox(context, start.step?.formula ?? "", { label: "Keep rows where", hint: "Only removes rows to learn from. New rows to predict always get an answer.", written: formulaName, filters: true, at: start.at, refuse });
    return [() => ({ op: "filter", formula: formula.read() }), formula.node];
  } },
  columns: { group: "Columns", title: "Order or leave out columns", make: orderForm },
  rename: { group: "Columns", title: "Rename a column", make(context, start) {
    const column = pickOne(context, context.columns, start.columns, () => propose()), name = input("", { required: true, maxlength: 200 }), all = checkbox(false, { onchange: () => fit() });
    const one = h("div", { class: "form" }, field("Column", column), field("New name", name));
    const propose = () => (name.value = column.value), fit = () => {
      one.hidden = all.checked;
      column.required = name.required = !all.checked;
    };
    propose();
    const read = () => {
      if (all.checked) return { op: "rename", names: context.tidyNames };
      if (name.value.trim() === "") refuse("Give the column a name.");
      return name.value.trim() === column.value ? refuse("This is its name already.") : { op: "rename", names: { [column.value]: name.value.trim() } };
    };
    const ready = async () => {
      if (all.checked) context.tidyNames = (await context.app.act("rename", { table: context.name, tidy: true })).names;
      return all.checked && !Object.keys(context.tidyNames).length ? refuse("All names are tidy already.") : read();
    };
    return [ready, one, tick("Tidy all names at once", all), h("small", null, "Small letters, no spaces and no signs: Total due (%) becomes total_due_pct. No value changes, and the next file may keep the old names.")];
  } },
  python: { group: "New column", title: "Run my Python function", make() {
    const name = input("", { required: true });
    return [() => ({ op: "python", function: name.value.trim() }), field("Function in steps.py", name)];
  } },
};

export const rowCost = (gone, rows) => (gone ? `${num(gone)} of ${plural(rows, "row")} would go (${pct(gone / rows)}). ${gone === rows ? "Nothing would be left." : `${num(rows - gone)} would stay.`}` : "No row would go.");

/** How many of the last fixes one undo takes back: the changes against one base column were saved together. */
export const sameChange = (steps) => {
  const of = ({ op, name, formula }) => op === "derive" && /_change(_percent)?$/.test(name) && formula.match(/ - (.+)$/)?.[1], last = steps.length ? of(steps.at(-1)) : null;
  return last ? steps.length - 1 - steps.findLastIndex((s) => of(s) !== last) : 1;
};
/** What the new columns of a change against a base column hold. */
export function changeEffect(app, name, step, seen) {
  const title = `Change against ${step.base}`, unit = step.percent ? "Change in percent" : "Change", points = seen.changes.map((c) => ({ label: c.column, value: c.average, low: c.low, high: c.high, tip: `average ${c.average == null ? "blank" : num(c.average)}\nhalf of the rows from ${c.low == null ? "blank" : num(c.low)} to ${c.high == null ? "blank" : num(c.high)}\n${plural(c.rows, "row")}` }));
  return [h("p", { class: "lead" }, seen.sentence), ...seen.notes.map((n) => notice("warn", n)),
    chart({ title, keep: (extra) => app.keep({ from: seen, title: `${title} in ${name}`, table: name, text: seen.sentence, scope: seen.note, ...extra }), svg: line(title, points, { x: "Column", y: `${unit}, average` }, null, { zero: true }),
      data: { columns: [{ key: "column", label: "Column", head: true }, { key: "average", num: true }, { key: "low", label: "a quarter below", num: true }, { key: "middle", label: "middle", num: true }, { key: "high", label: "a quarter above", num: true }, { key: "rows", num: true }], rows: seen.changes },
      note: "The line is the average, the band holds the middle half of the rows." }),
    h("h4", null, "Examples"), table(Object.keys(seen.examples[0] ?? {}).map((key) => ({ key, label: key, num: true, render: (r) => (r[key] == null ? h("i", null, "blank") : num(r[key])) })), seen.examples),
    h("small", null, `Counted in ${seen.note}.`)];
}

/** What a step does. Many columns are named in short, unless `full`. */
export const describeStep = (step, full = false) => `${wordsOf(step, full)}${step.only_where ? `, only where ${step.only_where}` : ""}`;
const wordsOf = (step, full) => {
  const listed = full ? (step.columns ?? []).join(", ") : brief(step.columns ?? []);
  return {
    derive: () => step.watched?.start && !full ? `new column ${step.name}: ${step.watched.unit} from ${step.watched.start} to ${step.watched.end}, or until ${step.watched.until}` : `new column ${step.name} = ${full || step.formula.length <= 200 ? step.formula : `${step.formula.slice(0, 180)}…`}`,
    several: () => [...step.steps, ...(step.then ? [step.then] : [])].map((s) => describeStep(s, full)).join("; "),
    change: () => `${plural(step.columns.length, "new column")}, the change of ${listed} against ${step.base}${step.percent ? " in percent" : ""}. Each is a fix of its own`,
    rule: () => `rule: ${ruleWords(step.rule)}`,
    filter: () => `keep rows where ${step.formula}`,
    replace: () => {
      const pairs = Object.entries(step.values ?? {});
      if (step.alone) return `${step.column}: ${plural(pairs.length, "row")} ${pairs.length === 1 ? "is" : "are"} the same as another one`;
      return `in ${step.columns ? listed : step.column}, replace ${{ part: "the letters ", pattern: "the pattern " }[step.match] ?? ""}${pairs.slice(0, 3).map(([a, b]) => `"${a}" with "${b}"`).join(", ")}${pairs.length > 3 ? ` and ${pairs.length - 3} more` : ""}${step.any_case ? ", capitals or not" : ""}${{ number: ", as numbers with decimals", text: ", as text" }[step.type] ?? ""}`;
    },
    fill: () => (step.how ? `fill blanks in ${listed} with ${WAYS[step.how][0].toLowerCase().replace("between the two", "a straight line between the known ones").replace("the same value as its other rows", "the one known value")}${step.within?.length ? ` of the same ${step.within.join(", ")}` : ""}${step.order?.length ? `, by ${[step.order].flat().join(", then ")}` : ""}` : `fill blanks in ${listed} with ${step.value}`),
    blank: () => `make blank in ${listed}: ${[step.values?.join(", "), step.below != null && `below ${step.below}`, step.above != null && `above ${step.above}`].filter(Boolean).join(", ")}`,
    tidy: () => {
      const how = [step.case && ({ lower: "small letters", upper: "large letters", title: "first letter large" }[step.case] ?? step.case), step.accents && "without accents"].filter(Boolean);
      return `tidy the text in ${listed}${how.length ? ` (${how.join(", ")})` : ""}`;
    },
    letters: () => `repair broken letters in ${listed}`,
    drop_missing: () => `remove rows with a blank in ${listed}`,
    rename: () => {
      const pairs = Object.entries(step.names).map(([a, b]) => `${a} to ${b}`);
      return `rename ${(full ? pairs : pairs.slice(0, 3)).join(", ")}${!full && pairs.length > 3 ? ` and ${pairs.length - 3} more` : ""}`;
    },
    dedupe: () => `remove repeated rows${listed ? ` (same ${listed})` : ""}${{ last: ", keep the last one", none: ", keep none of them", highest: `, keep the one with the highest ${step.by}`, lowest: `, keep the one with the lowest ${step.by}` }[step.keep] ?? ""}${step.take ? `, and take from the others: ${brief(Object.entries(step.take).map(([c, how]) => `${c} (${how})`))}` : ""}`,
    columns: () => (step.leave_out?.length ? `leave out ${full ? step.leave_out.join(", ") : brief(step.leave_out)}${step.order ? ", and order the others" : ""}` : "order the columns"),
    cell: () => `correct ${step.column} from ${step.old ?? "blank"} to ${step.new ?? "blank"} where ${step.id} is ${step.is}, because: ${step.reason}`,
    python: () => `run ${step.function}() from steps.py`,
  }[step.op]();
};

// ---- what was found, for the page for cleaning, the Clean step and the next step

// Looking through a large table takes a while, so the answer is kept until the table or the lists of its categories change.
const looked = byProject(new Map()), looking = byProject(new Map()), seen = byProject(new Set());
export const lookedAt = (app, name) => {
  if (!app.view.tables[name]) return null; // removed while somebody looked through it
  const { rows, counted, log, ...info } = app.view.tables[name]; // these are only known once the steps have run
  return JSON.stringify([app.id, name, info, app.view.codes[name], app.view.split?.id, app.view.split?.stale, app.view.task]);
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
/** What the last look through the table as it is now found, or undefined. */
export const lastLook = (app, name) => looked.get(lookedAt(app, name));
/** Somebody has seen what was found, so it is no longer the next step. */
export const markSeen = (app, name) => seen.add(lookedAt(app, name));
/** What was found in the values of each column, as {kind, evidence}. The list of columns says the same as the page for cleaning. */
export function foundIn(app, name) {
  const each = new Map();
  for (const { kind, columns, text, why } of looked.get(lookedAt(app, name))?.found ?? []) {
    if (CARD_WORDS[kind]) for (const c of columns) each.set(c, [...(each.get(c) ?? []), { column: c, kind, evidence: `${text}. ${why}` }]);
  }
  return each;
}
export const CARD_WORDS = { rule: "rows that break a rule", "not in the list": "values that are not in the list of categories", spelling: "different spellings", "perhaps the same": "different spellings", "broken letters": "broken letters", unknown: "codes for “not known”", "numbers as text": "numbers kept as text", "beyond the limit": "results beyond the limit of measurement", dates: "dates or times to put right", units: "numbers with units", currencies: "several currencies" };
/** What was found in a few words, or nothing. Blanks and columns without content are told elsewhere on the page. */
export const foundWords = (app, name) => (foundParts(app, name).length ? `Found: ${foundParts(app, name).join(", ")}.` : "");
export function foundParts(app, name) {
  const kinds = new Map(), parts = [];
  for (const item of looked.get(lookedAt(app, name))?.found ?? []) {
    if (item.kind === "repeated rows") parts.push(plural(item.rows, "repeated row"));
    if (item.kind === "total row") parts.push("a total in the last row");
    const words = CARD_WORDS[item.kind];
    if (words) kinds.set(words, [...new Set([...(kinds.get(words) ?? []), ...item.columns])]);
  }
  for (const [words, columns] of kinds) parts.push(`${words} in ${brief(columns)}`);
  return parts;
}
/** The next step while something was found that nobody has looked at yet, as in `nextStep`, or null. */
export const cleanFirst = (app, name) => (foundWords(app, name) && !seen.has(lookedAt(app, name)) ? [`Look at what was found in ${name}`, app.address("data", { table: name, view: "clean", show: "found" })] : null);

// ---- pieces of the page for cleaning, pages-quality.js

/** Long lists begin with a few lines, and one button for the others. */
export function firstFew(lines, most) {
  if (lines.length <= most + 2) return lines;
  for (const l of lines.slice(most)) l.hidden = true;
  const more = h("li", null, button(`Show ${lines.length - most} more`, () => {
    for (const l of lines) l.hidden = false;
    more.remove();
  }, "text"));
  return [...lines, more];
}
/** A name for one line of a chart, such as "SAESOC, SAEHLG (58)". */
export const shortest = (columns) => {
  const all = families(columns).map(([family, members]) => family || members[0]);
  return columns.length === 1 ? columns[0] : `${all.slice(0, 2).join(", ")}${all.length > 2 ? "…" : ""} (${columns.length})`;
};
export const blankWords = (g, rows, short = false) => {
  const many = g.columns.length > 1, span = many && !g.together && pct(g.lowest) !== pct(g.highest) ? `${pct(g.lowest)} to ${pct(g.highest)} per column. ` : "";
  return g.together ? `${short ? "" : `${pct(g.share)} blank. `}${num(g.rows)} of ${plural(rows, "row")}${many ? ", the same rows for all of them" : ""}.` : `${span}${num(g.rows)} of ${plural(rows, "row")} have a blank in at least one.`;
};

/** Before and after, in words, pictures and a few rows. */
/** What new names touch: what follows by itself, and what somebody has to change. */
function namesEffect({ names, follows, by_hand, behind, models }) {
  const pairs = Object.entries(names);
  return [h("p", { class: "lead" }, `${plural(pairs.length, "column")} ${pairs.length === 1 ? "gets" : "get"} a new name. No value changes.`),
    pairs.length > 1 && table([{ key: "was", label: "Name now" }, { key: "now", label: "New name" }], pairs.map(([was, now]) => ({ was, now })), { label: "New names" }),
    by_hand.length > 0 && notice("warn", "Change these yourself after you save. They keep the old name until then:", list(by_hand.map((b) => b.text))),
    behind.length > 0 && h("p", null, `Made from this table, and out of date after you save: ${behind.join(", ")}. Make ${behind.length === 1 ? "it" : "them"} again to take the new ${pairs.length === 1 ? "name" : "names"} over.`),
    h("p", null, `${follows.length ? `Follows by itself: ${follows.join("; ")}. ` : ""}Fixes that you add later use the new ${pairs.length === 1 ? "name" : "names"}.${models.length ? ` ${models.join(" and ")} ${models.length === 1 ? "keeps" : "keep"} the name it learned, and still reads this table.` : ""}`)].filter(Boolean);
}

export function effect(app, name, step, seen) {
  if (step.op === "rename") return namesEffect(seen);
  if (step.op === "columns") return columnsEffect(seen);
  if (step.op === "several") return [h("p", { class: "lead" }, `${plural(step.steps.length, "new column")}: ${brief(step.steps.map((s) => s.name))}.${step.said ? ` ${step.said}` : ""}`),
    seen.examples.length > 0 && [h("h4", null, "Examples"), table(Object.keys(seen.examples[0]).map((key) => ({ key, render: (r) => (r[key] == null ? h("i", null, "blank") : asStored(r[key])) })), seen.examples, { label: "Examples" })],
    h("small", null, `Counted in ${seen.note}.`)].flat().filter(Boolean);
  const removed = seen.rows_before - seen.rows_after, rowsOnly = seen.examples_are === "rows that go";
  const many = seen.changed.filter((c) => c.rows > 0), fresh = !seen.before;
  const lead = rowsOnly
    ? (removed ? `${plural(removed, "row")} of ${num(seen.rows_before)} ${removed === 1 ? "goes" : "go"}, ${num(seen.rows_after)} stay.` : "No row would go. This fix changes nothing.")
    : !many.length ? (fresh ? "The new column would be blank in every row." : "No value would change. This fix changes nothing.")
      : fresh ? `The new column has a value in ${num(many[0].rows)} of ${plural(seen.rows_before, "row")}.` : `${many.length > 3 ? `${plural(many.reduce((n, c) => n + c.rows, 0), "value")} in ${brief(many.map((c) => c.column))}` : many.map((c) => `${plural(c.rows, "value")} in ${c.column}`).join(", ")} would change. No row is lost.${seen.still_blank ? ` ${plural(seen.still_blank, "blank")} would stay, ${seen.disagree ? `${seen.disagree === seen.still_blank ? "" : `${num(seen.disagree)} of them `}because the same ${step.within.join(" and ")} holds different values` : "because there is no known value to take"}.` : ""}`;
  const told = [
    rowsOnly && many.length > 0 && h("p", null, `The rows that stay take ${brief(many.map((c) => `${plural(c.rows, "value")} of ${c.column}`))} from those that go.`),
    seen.rows_meant !== undefined && h("p", null, `The condition fits ${plural(seen.rows_meant, "row")}. All others stay as they are.`),
    seen.ties > 0 && h("p", null, `${plural(seen.ties, "time")} the ${step.keep} ${step.by} is there more than once, or all are blank. Of those, the first row stays.`),
    seen.target_differs > 0 && notice("warn", `In ${plural(seen.target_differs, "case")}, the repeated rows have different values of ${seen.target}. Which row stays decides what a model learns there.`),
  ].filter(Boolean);
  const picture = (title, f) => {
    if (!f || f.kind === "empty") return null;
    const keep = (extra) => app.keep({ from: seen, title: `${title} in ${name}`, table: name, text: describeStep(step), scope: seen.note, ...extra });
    if (f.histogram) return h("div", null, h("h4", null, title), chart({ title, keep, svg: histogram(title, f.histogram, seen.column), data: { columns: [{ key: "from" }, { key: "to" }, { key: "rows", num: true }], rows: f.histogram.counts.map((rows, i) => ({ from: f.histogram.edges[i], to: f.histogram.edges[i + 1], rows })) }, note: `Blank in ${plural(f.missing, "row")}.` }));
    const rows = [...f.top.map((t) => ({ label: t.value, value: t.count })), ...(f.other ? [{ label: "All other values", value: f.other, tone: "--c-rest" }] : [])];
    return h("div", null, h("h4", null, title), chart({ title, keep, svg: bars(title, rows), data: { columns: [{ key: "label", label: seen.column }, { key: "value", label: "rows", num: true }], rows }, note: `Blank in ${plural(f.missing, "row")}.` }));
  };
  const examples = seen.examples.length ? table(Object.keys(seen.examples[0]).map((key) => ({ key, label: key === "after" ? (fresh ? seen.column : `${seen.column} after`) : key === "before" ? `${seen.column} before` : key, num: typeof seen.examples[0][key] === "number", render: (r) => (r[key] == null ? h("i", null, "blank") : r[key] === true ? "yes" : r[key] === false ? "no" : asStored(r[key])) })), seen.examples, { label: "Examples" }) : null;
  const one = seen.become_one ?? [], merged = one.length > 0 && notice("warn", one.length < seen.become_one_in_all ? `Different values become the same, in ${num(seen.become_one_in_all)} cases. The largest:` : "Different values become the same:", list(one.map((g) => {
    const from = g.from.filter((v) => v !== g.to), rest = g.values - g.from.length, where = one.some((o) => o.column !== one[0].column) ? `${g.column}: ` : "";
    return `${where}${from.join(", ")}${rest ? ` and ${num(rest)} more` : ""} ${from.length + rest > 1 ? "become" : "becomes"} ${g.to} (${plural(g.rows, "row")} then)`;
  })));
  return [h("p", { class: "lead" }, lead), ...told, ...(seen.notes ?? []).map((n) => notice("warn", n)), merged, examples && h("h4", null, rowsOnly ? "Some of the rows that go" : "Examples"), examples,
    !rowsOnly && many.length > 0 && h("div", { class: "pair" }, picture(fresh ? seen.column : `${seen.column} before`, fresh ? seen.after : seen.before), !fresh && picture(`${seen.column} after`, seen.after)),
    h("small", null, `Counted in ${seen.note}.`)].filter(Boolean);
}

// ---- preparation, from the Data page

/** Whether a table uses the standard preparation, the automatic one or its own. */
export function prepWords(app, info) {
  const { standard, automatic } = app.info.prep, now = { ...standard, ...info.prep };
  const same = (other) => Object.entries({ ...standard, ...other }).every(([k, v]) => JSON.stringify(now[k]) === JSON.stringify(v));
  if (info.prep_from) return [stampWords(info.prep_from), "A saved preparation. Every new model starts from it."];
  return same({}) ? ["Basic", "Blanks filled, numbers scaled, labels turned into numbers."] : same(automatic) ? ["Automatic", "The training rows decide what each column needs."] : ["Your own settings", "Every new model starts from them."];
}

export function prepDialog(app, name) {
  const info = app.view.tables[name], { split } = app.view, ready = split?.table === name && !split.stale;
  const target = Object.keys(info.roles).find((c) => info.roles[c] === "target");
  const usable = [...Object.keys(info.types), ...info.derived].filter((c) => c !== target);
  const result = h("div", { class: "form" });
  const start = info.prep_from ? "own" : { Basic: "basic", Automatic: "auto" }[prepWords(app, info)[0]] ?? "own";
  let mode = start;
  const stamp = info.prep_from, read = () => (mode === "basic" ? {} : mode === "auto" ? app.info.prep.automatic : prep.read());
  const radios = {}, choose = (key) => {
    mode = key;
    radios[key].checked = true;
    prep.node.hidden = key !== "own";
    result.replaceChildren();
  };
  const way = (key, title, text) => h("label", { class: "check" }, (radios[key] = h("input", { type: "radio", name: "prep", checked: key === start, onchange: () => choose(key) })), h("span", null, h("b", null, title), h("br"), text));
  const prep = prepForm(app.info.prep, info.prep, usable, null, { app, table: name, from: stamp, newer: info.newer?.preparation });
  prep.node.addEventListener("change", () => result.replaceChildren());
  prep.node.hidden = start !== "own";
  async function show() {
    const shown = h("p", { role: "status" }, "Looking at the training rows…");
    result.replaceChildren(shown);
    try {
      const seen = await app.run("preview_prep", { model: { classification: "logistic", survival: "cox" }[app.view.task] ?? "ridge", prep: read() }, "Preparation preview", { always: true });
      const keep = (title, text) => (extra) => app.keep({ from: seen, title, table: name, text, scope: "Rows to learn from, without the test rows", method: "Preparation preview", ...extra });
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
  h("p", null, button("Use a saved one…", () => prep.openSaved(() => choose("own")), "text")),
  prep.node, ready ? h("p", null, button("Show what this does", show)) : notice("warn", target ? "To see the effect on your columns, first set test rows aside. You can already save your choice." : 'To see the effect on your columns, first set the column to predict to "Target" and set test rows aside. You can already save your choice.'), result);
  const { box, close } = dialog(`Prepare ${name} for models`, body, [closer("Cancel")]);
  box.classList.add("large");
}
