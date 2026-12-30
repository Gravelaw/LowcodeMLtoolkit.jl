// Rules that answers must meet, on the page of a run: which rows, what they must get, and how many of them do.
import { button, closer, dialog, field, form, h, input, num, pct, problem, select, table, toast } from "./core.js";
import { shareMark } from "./charts.js";
import { conditions, refuse } from "./pages-clean.js";

const STATE = { met: ["ok", "Met"], broken: ["bad", "Broken"], unknown: ["warn", "Not checked"] };

export function answerRules(app, run) {
  const holder = h("div", { class: "form", "data-does": "answer-rules" });
  const show = (r) => {
    const save = async (rules) => {
      await app.act("answer_rules", { table: run.table, rules, revision: app.view.revision });
      await app.refresh();
      show(await app.act("check_answer_rules", { run_id: run.id }));
    };
    const drop = (i) => async () => {
      await save(r.given.filter((_, n) => n !== i));
      toast("Saved. The rule is gone.");
    };
    const rows = r.rules.map((one, i) => ({ ...one, i })), broken = rows.filter((one) => one.examples?.length);
    holder.replaceChildren(
      h("p", rows.length ? { class: "lead" } : null, rows.length ? r.sentence : "Do you know some answers beforehand, such as that children never get a loan? Write them as rules. Every run of this table is then checked against them, and so is a model before it goes to production."),
      ...(rows.length ? [table([
        { key: "rule", label: "Rule", head: true, wrap: true },
        { key: "state", label: "Result", wrap: true, render: (one) => [h("span", { class: STATE[one.state][0] }, STATE[one.state][1]), one.why && h("small", null, ` ${one.why}`)] },
        { key: "share", label: "Meet it", num: true, render: (one) => (one.rows ? [shareMark(one.share / 100, one.state === "met" ? "--c1" : "--c2"), ` ${pct(one.share / 100)}`] : "") },
        { key: "needed", label: "Needed", num: true, render: (one) => `${num(one.needed)}%` },
        { key: "rows", label: "Rows", num: true, render: (one) => (one.rows ? num(one.rows) : "") },
        { key: "i", label: "Change", render: (one) => button("Remove", drop(one.i), "text", { "aria-label": `Remove rule ${one.i + 1}` }) },
      ], rows, { label: "Rules that the answers must meet" })] : []),
      ...broken.map((one) => h("p", null, h("small", null, `${one.rule}. Rows that do not, for example: ${one.examples.map((e) => `row ${num(e.row)} got ${typeof e.answer === "number" ? num(e.answer) : e.answer}`).join(", ")}.`))),
      h("div", { class: "tools" }, button("Add a rule…", () => add(r, save)), rows.length > 0 && button("Add to report", async () => app.keep(await app.act("as_finding", { tool: "check_answer_rules", arguments: { run: run.id } })), "text")),
    );
  };
  const add = async (r, save) => {
    const kinds = await app.act("kinds", { table: run.table }), columns = Object.keys(kinds), tests = conditions({ app, kinds, columns }, run.spec.features.find((c) => c in kinds));
    const which = h("div", { class: "form" }, tests.nodes), who = select([["some", "Rows where"], ["all", "All rows"]], "some", () => (which.hidden = who.value === "all"));
    const answer = r.answers.length > 0 && select(r.answers, r.answers[0]), low = input("", { type: "number", step: "any", placeholder: "no limit" }), high = input("", { type: "number", step: "any", placeholder: "no limit" });
    const share = input(100, { type: "number", min: 0.1, max: 100, step: "any", required: true });
    const box = dialog("Add a rule for the answers", form("Save the rule", async () => {
      const rule = { share: Number(share.value), ...(who.value === "all" ? {} : { when: tests.formula() }) };
      if (answer) rule.answer = answer.value;
      else {
        if (low.value) rule.min = Number(low.value);
        if (high.value) rule.max = Number(high.value);
        if (!low.value && !high.value) refuse("Write the lowest number, the highest or both.");
      }
      await save([...r.given, rule]);
      box.close();
    }, field("Which rows", who), which,
    answer ? field("They must get the answer", answer) : h("div", { class: "row" }, field("Lowest answer", low), field("Highest answer", high)),
    field("How many of these rows, in percent", share, "Below 100, a few rows may get another answer.")), [closer("Cancel")]);
  };
  app.act("check_answer_rules", { run_id: run.id }).then(show, (error) => holder.replaceChildren(problem(error)));
  return h("div", { class: "form" }, h("h3", null, "Rules that answers must meet"), holder);
}
