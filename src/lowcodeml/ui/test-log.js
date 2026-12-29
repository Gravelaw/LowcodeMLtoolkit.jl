// The record of all tests on Explore: grouped by question, with "Do again", and the field that says where a test belongs.
import { button, checkbox, copyTable, field, fold, h, input, notice, pText, plural, select, table, when } from "./core.js";

/** The question on Explore that asks each kind of test. */
const ASKED = {
  compare_groups: "groups", relate_numbers: "relate", relate_categories: "relate", regression: "regression", compare_visits: "visits", compare_shares: "share", compare_ab: "versions", compare_steps: "steps", check_agreement: "agree", survey_estimates: "survey", time_trend: "rising",
  survival_curves: "howlong", survival_factors: "sooner", survival_table: "paper", describe_groups: "glance", explain_change: "change",
};
const HOW = [["holm", "Holm: at most a 5% chance of any false finding"], ["fdr", "False discovery rate: about 5% of the findings false"]];

/** What the address asks for: the settings of a test to do again, or nothing. */
export async function askedBefore(app) {
  const { test, settings } = (await app.act("logged_test", { number: Number(app.query.again) })).asked;
  return { ...settings, test };
}

/** Choose a value that may not be in the list, such as a column that is not offered first. */
export function put(box, value) {
  if (value == null) return;
  if (![...box.options].some((o) => o.value === String(value))) box.append(h("option", { value: String(value) }, String(value)));
  box.value = String(value);
}
export const listed = (one) => (one == null ? [] : [one].flat());

let lists = 0;
/** The question that a test belongs to: a name of the user's own, or none. */
export function belongs(app, was = {}) {
  const id = `questions-${++lists}`, known = h("datalist", { id }), box = input(was.family ?? "", { list: id, placeholder: "None of its own" });
  app.act("test_questions", {}).then((all) => known.replaceChildren(...all.filter((q) => !q.closed).map((q) => h("option", { value: q.name })))).catch(() => {});
  return [() => box.value.trim(), h("div", null, field("Belongs to question", box, "A name for tests that answer one question. Their p-values are adjusted together."), known)];
}

/** What a test done again says about the first time. */
export const compared = (r) => r.earlier && (r.earlier.same ? h("p", null, r.earlier.text) : notice("warn", r.earlier.text));

const words = (v) => (Array.isArray(v) ? v.join(", ") : v === true ? "yes" : v);

export async function testLog(app, box, again) {
  const [entries, questions] = await Promise.all([app.act("test_log", {}), app.act("test_questions", {})]);
  if (!entries.length) return;
  const different = entries.filter((e) => e.repeat_of == null).length, redraw = () => testLog(app, box, again);
  const doAgain = (e) => e.asked && app.view.tables[e.table] && button("Do again", () => again(e, ASKED[e.asked.test]), "text", { "aria-label": `Do test ${e.number} again` });
  const plain = [
    { key: "number", label: "#", num: true }, { key: "time", label: "When" }, { key: "table", label: "Table" }, { key: "method", label: "Method" }, { key: "said", label: "Columns" },
    { key: "p", num: true }, { key: "p_adjusted", label: "p, adjusted", num: true }, { key: "adjusted_by", label: "Adjusted by" }, { key: "note", label: "Note" },
  ];
  const what = (e) => [h("div", null, e.said), h("small", null, `${e.method}. ${e.table}, ${when(e.time)}.${e.note ? ` ${e.note}` : ""}`)];
  const columns = [
    { key: "number", label: "#", num: true }, { key: "said", label: "Test", wrap: true, render: what }, { key: "p", num: true, render: (e) => pText(e.p) },
    { key: "p_adjusted", label: "p, adjusted", num: true, render: (e) => pText(e.p_adjusted) }, { key: "again", label: "", render: doAgain },
  ];
  const rows = entries.map((e) => ({ ...e, said: Object.entries(e.variables).filter(([, v]) => v != null).map(([k, v]) => `${k.replaceAll("_", " ")}: ${words(v)}`).join(", ") }));
  const copy = (some) => button("Copy", () => copyTable(plain, some), "text");
  const own = questions.map((q) => {
    const some = rows.filter((e) => e.family === q.name), save = async (changes) => {
      await app.act("set_question", { name: q.name, ...changes });
      await redraw();
    };
    const how = select(q.closed ? HOW : HOW.slice(0, 1), q.adjustment, (adjustment) => save({ adjustment }));
    const closed = checkbox(q.closed, { onchange: () => save({ closed: closed.checked }) });
    return h("div", { role: "group", "aria-label": q.name }, h("h3", null, q.name), h("p", null, h("small", null, `${plural(q.tests, "test")}. The adjusted p-value allows for the tests of this question only.`)),
      table(columns, some, { label: `Tests of ${q.name}` }),
      h("div", { class: "row" }, h("label", { class: "check" }, closed, "This list is closed: no new tests"), field("Adjusted by", how, q.closed ? null : "The false discovery rate needs a closed list."), copy(some)),
      q.changes.length > 0 && h("ul", { "aria-label": `What was done to the list of ${q.name}` }, q.changes.map((c) => h("li", null, h("small", null, `${when(c.time)}: ${c.text}`)))));
  });
  const rest = rows.filter((e) => !e.family), open = box.querySelector("details")?.open;
  box.replaceChildren(fold(`${plural(different, "test")} run in this project`, h("p", null, "About 1 in 20 tests looks unusual by chance alone. The adjusted p-value allows for how many you ran."), own,
    rest.length > 0 && h("div", { role: "group", "aria-label": "Tests without a question" }, own.length > 0 && h("h3", null, "Without a question of their own"),
      h("p", null, h("small", null, "The adjusted p-value (Holm) allows for all tests of the project.")), table(columns, rest, { label: "Tests without a question" }), h("p", null, copy(rest)))));
  box.firstChild.open = !!open;
}
