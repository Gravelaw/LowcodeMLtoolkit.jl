// Rules of a table: what must be true of its values. They change no rows; they count and show those that break one.

import { button, checkbox, field, fold, h, input, num, plural, select, table, tick } from "./core.js";

const SAYS = { formula: "These conditions are true", limits: "Values lie between two limits", allowed: "Only these labels occur", pattern: "The text has a fixed form", unique: "Values are not repeated" };

/**
 * The part of a form that says what must be true. `tools` are those of the Clean page: `conditions`, `pickOne`, `of`,
 * `some`, `typed` and `refuse`. Returns [read, node]; read() gives the rule.
 */
export function ruleForm(context, tests, start, { conditions, pickOne, of, some, typed, refuse }) {
  const { app, kinds, columns } = context, wanted = start.columns ?? [];
  const what = select(Object.entries(SAYS), "formula", () => draw()), box = h("div", { class: "form" });
  const number = of({ columns, kinds, fixed: [] }, "number", "date"), text = of({ columns, kinds, fixed: [] }, "text");
  const measured = pickOne(context, number, wanted.filter((c) => number.includes(c))), low = input("", { placeholder: "no limit" }), high = input("", { placeholder: "no limit" });
  const named = pickOne(context, text, wanted.filter((c) => text.includes(c))), labels = h("textarea", { rows: 4, placeholder: "open\npaid" });
  const written = pickOne(context, text, wanted.filter((c) => text.includes(c))), pattern = input("", { placeholder: "[A-Z]{2}[0-9]{4}" });
  const same = context.pick("Not repeated together", columns, { hint: "With several columns, only the same values in all of them count as repeated." });
  const limit = (node) => {
    if (!node.value.trim()) return undefined;
    const value = JSON.parse(typed(kinds[measured.value], node.value, measured.value));
    return value;
  };
  const parts = {
    formula: [tests.nodes, () => ({ formula: tests.formula() })],
    limits: [[field("Column", measured), h("div", { class: "row" }, field("Lowest", low), field("Highest", high))], () => {
      const ends = Object.fromEntries([["min", limit(low)], ["max", limit(high)]].filter(([, v]) => v !== undefined));
      if (!Object.keys(ends).length) refuse("Write the lowest value, the highest or both.");
      return { column: measured.value || refuse("Choose a column."), ...ends };
    }],
    allowed: [[field("Column", named), field("Allowed labels", labels, "One on each line, with the same capitals as in the table.")], () => {
      const allowed = labels.value.split("\n").map((l) => l.trim()).filter(Boolean);
      if (!allowed.length) refuse("Write at least one label.");
      return { column: named.value || refuse("Choose a column."), allowed };
    }],
    pattern: [[field("Column", written), field("Form of the text", pattern, "A regular expression for the whole text, such as [A-Z]{2}[0-9]{4} for NO1234.")], () => {
      if (!pattern.value.trim()) refuse("Write the form of the text.");
      return { column: written.value || refuse("Choose a column."), pattern: pattern.value.trim() };
    }],
    unique: [[same], () => ({ unique: some(same) })],
  };
  const draw = () => box.replaceChildren(...parts[what.value][0].filter(Boolean));
  const only = checkbox(false, { onchange: () => (when.hidden = !only.checked) }), chosen = conditions(context, wanted[0]), when = h("div", { class: "form", hidden: true }, chosen.nodes);
  const level = select([["warn", "Warn"], ["stop", "Stop"]], "warn"), share = input(0, { type: "number", min: 0, max: 100, step: "any" });
  draw();
  const node = h("div", { class: "form" }, field("What must be true", what), box, tick("Only for some rows", only), when,
    fold("More", field("When a row breaks it", level, "Stop: a check of the table or of a new file ends as failed, and a model gives no answer for such a row."),
      field("Rows that may break it, in percent", share)),
    h("small", null, `A blank breaks no rule.${["analysis", "forecasting"].includes(app.view.task) ? "" : " Models that learn from this table later take the rule along."}`));
  return [() => ({ ...parts[what.value][1](), ...(only.checked ? { when: chosen.formula() } : {}), ...(level.value === "stop" ? { level: "stop" } : {}), ...(Number(share.value) ? { share: Number(share.value) } : {}) }), node];
}

/** The rows that break a rule, as a table with their row numbers. */
export function brokenRows({ columns, rows, examples }) {
  const shown = columns.filter((c) => examples.some((e) => c in e.values));
  return examples.length > 0 && h("div", null, h("h4", null, examples.length < rows ? `The first ${examples.length} of these rows` : "These rows"),
    table([{ key: "row", label: "Row", num: true, render: (r) => num(r.row) }, ...shown.map((c) => ({ key: c, label: c, num: typeof examples[0].values[c] === "number", render: (r) => (r.values[c] == null ? h("span", { class: "missing" }, "blank") : String(r.values[c])) }))], examples));
}

/** What a rule that is not saved yet finds: a lead, and the rows. */
export function ruleEffect({ rules: [found], note }) {
  const lead = found.rows ? `${num(found.rows)} of ${plural(found.of, "row")} ${found.rows === 1 ? "breaks" : "break"} this.` : `None of ${plural(found.of, "row")} breaks this.`;
  const may = found.rows > 0 && !found.broken && ` That is within the ${found.share}% that may.`;
  return [h("p", { class: "lead" }, lead, may), brokenRows(found), h("small", null, `Counted in ${note}. The rows stay as they are.`)].filter(Boolean);
}

/** The saved rules, each with its way out. */
export const rulesList = (rules, words, drop) => rules.length > 0 && h("ul", { "aria-label": "Rules" }, rules.map((rule, i) => h("li", null, h("span", { class: "mono" }, `rule: ${words(rule)}`),
  h("small", null, rule.level === "stop" ? " stops" : " warns"), h("div", { class: "tools" }, button("Undo", drop(i), "text", { "aria-label": `Undo rule ${i + 1}` })))));

/** A rule in one line, as `rule_words` in portable.py writes it. */
export function ruleWords(rule) {
  const { column, min, max, allowed } = rule;
  const text = rule.formula ?? (rule.unique ? `${rule.unique.join(" + ")}: not repeated`
    : allowed ? `${column}: one of ${allowed.slice(0, 6).join(", ")}${allowed.length > 6 ? ` and ${allowed.length - 6} more` : ""}`
      : rule.pattern ? `${column}: written as ${rule.pattern}` : `${column}: ${min == null ? `at most ${max}` : max == null ? `at least ${min}` : `${min} to ${max}`}`);
  return rule.when ? `${text}, only when ${rule.when}` : text;
}
