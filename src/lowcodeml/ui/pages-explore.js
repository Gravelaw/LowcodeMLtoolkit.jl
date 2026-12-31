// Explore: one question on the left, the answer in plain words on the right. Charts draw at once; tests run on a button.
import { aged, button, chain, checkbox, choice, copyTable, copyText, empty, facts, field, fold, form, h, input, kept, jumps, list, madeDates, namesRows, notice, num, pct, problem, range, save, section, select, split, table, tell, tick, when, isType, toast } from "./core.js";
import { columnPicker } from "./columns.js";
import { icon } from "./icons.js";
import { openClean } from "./pages-quality.js";
import { trendForm } from "./pages-forecast.js";
import { csv, excel } from "./chart-file.js";
import { chart, scatterPlot } from "./charts.js";
import { drawAnswer, findingOf, howItWas, planned } from "./drawings.js";
import { sentence, whereField } from "./pages-charts.js";
import { makerForm } from "./pages-maker.js";
import { overviewPart } from "./pages-overview.js";
import { boardsPage, boardTabs } from "./pages-boards.js";
import { whatStays } from "./pages-saved.js";
import { agreementForm, risingForm, surveyForm } from "./pages-tests.js";
import { curvesForm, paperForm, soonerForm } from "./pages-survival.js";
import { askedBefore, belongs, compared, listed, put, testLog } from "./test-log.js";
import { standoutForm } from "./pages-standout.js";
import { patternForm } from "./pages-patterns.js";

const QUESTIONS = {
  chart: ["Make a chart", makerForm, "Choose the columns and see the chart that fits them: counts, averages, spreads, and how columns go together."],
  pattern: ["Is there a trend or a season?", trendForm, "What a number does over time, and what repeats."],
  glance: ["How do the groups compare at a glance?", glanceForm, "One row per column, one figure per group: the first table of a study."],
  groups: ["Is a difference real?", groupsForm, "Tests whether groups differ, or whether it may be chance."],
  versions: ["Which version is better?", versionsForm, "An A/B test: checks how the visitors were shared out and whether you look too early, then shows the difference."],
  plan: ["How many rows do I need?", planForm, "Plans a test before you collect data, or says what the rows that you have can show."],
  visits: ["Do two groups differ over several visits?", visitsForm, "For the same people measured again and again: the difference at each visit, also when some visits were missed."],
  share: ["Is a share different?", shareForm, "How large a share is, whether it differs from the one you expected, or whether the same people changed."],
  relate: ["Do two things go together?", relateForm, "Tests whether two columns are linked."],
  standout: ["What stands out for this number?", standoutForm, "Its largest groups, how it changed against an earlier time, and the group that moved it."],
  change: ["Why did a number change?", changeForm, "Which parts moved a total or an average between two periods."],
  steps: ["Does it rise or fall by step?", stepsForm, "For steps in an order, such as doses or grades: whether a number or a share goes up or down with them."],
  agree: ["Do raters or instruments agree?", (context) => agreementForm(context, answer), "Whether two or more columns say the same about the same row: kappa for labels, limits for measured numbers."],
  survey: ["What does a survey say?", (context) => surveyForm(context, answer), "Averages, shares and factors with weights, for all that a sample stands for."],
  rising: ["Does it rise or fall over time?", (context) => risingForm(context, answer), "Whether a trend is more than chance, with the season taken out."],
  regression: ["What goes with an outcome, all else equal?", regressionForm, "What each factor does while the others stay the same."],
  howlong: ["How long until it happens?", (context) => curvesForm(context, answer), "Survival curves, for rows that were watched until something happened, or not yet."],
  paper: ["How long, as a table for a paper?", (context) => paperForm(context, answer), "One row per group: events, time watched, half by, shares by some moments, and hazard ratios."],
  sooner: ["What makes it happen sooner?", (context) => soonerForm(context, answer), "How much each factor speeds it up or slows it down, all else equal."],
  alike: ["Which rows are alike?", (context) => patternForm(context, "clustering"), "Puts rows that resemble each other into groups."],
  unusual: ["Which rows are unusual?", (context) => patternForm(context, "anomaly"), "Finds rows that differ from the rest, and says in what."],
};

export async function explorePage(app) {
  const names = Object.keys(app.view.tables), page = { title: "Explore" };
  if (!names.length) return { ...page, body: empty("Nothing to explore yet", h("p", null, h("a", { href: app.address("data") }, "Add a data file"), " first. Then you can chart it and test it here.")) };
  if (app.query.view === "dashboards") return boardsPage(app, page);
  const name = names.includes(app.query.table) ? app.query.table : app.view.split?.table ?? names[0];
  const q = QUESTIONS[app.query.q] ? app.query.q : app.query.chart || app.query.board ? "chart" : null;
  if (!q) return overview(app, page, names, name);
  const was = app.query.again ? await askedBefore(app) : undefined;
  const questions = Object.entries(QUESTIONS).map(([key, [text, , hint]]) => [key, text, hint]);
  const make = () => {
    const holder = h("div", { class: "says" }), log = h("div"), context = { app, name, columns: columnsOf(app, app.view.tables[name]), holder, was, log: () => testLog(app, log, again) };
    holder.append(empty(QUESTIONS[q][0], h("p", null, "Choose the columns, then press the button. The answer shows up here.")));
    const asked = QUESTIONS[q][1](context);
    // These answer on a button, so a change beside an answer makes it an older one.
    if (["glance", "groups", "versions", "plan", "visits", "share", "relate", "change", "steps", "agree", "survey", "rising", "regression", "howlong", "paper", "sooner"].includes(q)) {
      const choices = () => JSON.stringify([...asked.querySelectorAll("input:not([type=search]), select, textarea")].map((n) => (n.type === "checkbox" ? n.checked : n.value)));
      const shown = { answer: null, choices: "" };
      let sent = "";
      asked.addEventListener("submit", () => (sent = choices()));
      for (const kind of ["input", "change"]) asked.addEventListener(kind, (e) => {
        if (e.target.type === "search") return;
        // The last part is a new one when another answer came since. A question that failed leaves the old answer.
        if (shown.answer !== holder.lastElementChild) Object.assign(shown, { answer: holder.lastElementChild, choices: sent });
        aged(holder, choices() === shown.choices ? "" : `This is the answer to your earlier choices. Press ${asked.querySelector("button.main").textContent} for a new one.`);
      });
    }
    if (was) Promise.resolve(asked.ready).then(() => requestAnimationFrame(() => asked.requestSubmit())); // when it is on the page
    return { form: asked, holder, log };
  };
  // The same page again would not run anything, so the form is sent instead.
  const again = (entry, key) => (app.query.again === String(entry.number) ? log.closest(".split").querySelector("form").requestSubmit() : app.go("explore", { q: key, table: entry.table, again: entry.number }));
  // Groups and unusual rows are stored as runs, and the address says which one to show.
  const { form: asked, holder, log } = ["alike", "unusual"].includes(q) ? make() : kept(["explore", app.id, app.view.task, app.view.split?.id, name, app.view.tables[name], q, app.query.chart, app.query.board, app.query.piece, app.query.kind, app.query.across, app.query.up, app.query.colour, app.query.a, app.query.b, app.query.where, app.query.again], make);
  testLog(app, log, again);
  const { outdated } = app.view.tables[name];
  return {
    ...page,
    about: `Ask ${name} a question. The answer comes in plain words, with a chart.`,
    table: name,
    actions: [
      h("a", { href: app.address("explore", { table: name }) }, `Overview of ${name}`),
      names.length > 1 && h("label", { class: "beside" }, h("span", null, "Table"), select(names, name, (n) => app.go("explore", { q, table: n }))),
      button([icon("clean"), "Clean this table"], () => openClean(app, name), "", { title: "Blanks, odd values or mixed spellings" }),
    ],
    body: [boardTabs(app, "questions"), outdated.length > 0 && notice("warn", [`${name} is out of date: ${outdated.join(", ")} changed after it was made. `, h("a", { href: app.address("data", { table: name }) }, "Update it"), "."]), split([choice("Question", questions, q, (key) => app.go("explore", { table: name, q: key })).node, asked], [holder, log, whatStays(app, name)])],
  };
}

/** The first view: what stands out in the table, and every question. */
function overview(app, page, names, name) {
  const info = app.view.tables[name], columns = columnsOf(app, info);
  return {
    ...page,
    table: name,
    actions: [
      names.length > 1 && h("label", { class: "beside" }, h("span", null, "Table"), select(names, name, (n) => app.go("explore", { table: n }))),
      button([icon("clean"), "Clean this table"], () => openClean(app, name), "", { title: "Blanks, odd values or mixed spellings" }),
    ],
    body: [boardTabs(app, "questions"), overviewPart(app, name, columns.dates).node, whatStays(app, name)],
  };
}

function columnsOf(app, info) {
  // Numbers that only name a row are never a sensible first choice, so they go last.
  const name = (c) => info.roles[c] === "id" || namesRows(c);
  const last = (names) => [...names.filter((c) => !name(c)), ...names.filter(name)];
  const is = (c, ...families) => isType(info.types[c], ...families), typed = Object.keys(info.types);
  // A target with a value of its own in nearly every row makes no groups, so it is not suggested for that.
  const groups = (c) => info.roles[c] === "target" && (!number(c) || (is(c, "whole") && app.view.task !== "regression"));
  const target = (names) => [...names.filter(groups), ...names.filter((c) => !groups(c))];
  const number = (c) => is(c, "whole", "decimal");
  const decimals = [...typed.filter((c) => is(c, "decimal")), ...typed.filter((c) => is(c, "whole"))];
  return {
    all: last([...typed, ...info.derived]),
    numbers: last([...decimals, ...info.derived]),
    values: last([...decimals, ...info.derived, ...typed.filter((c) => is(c, "yes or no"))]),
    dates: [...madeDates(info), ...typed.filter((c) => is(c, "date", "moment"))],
    labels: target(last([...typed.filter((c) => is(c, "label", "yes or no")), ...typed.filter((c) => is(c, "whole")), ...info.derived, ...typed.filter((c) => is(c, "decimal"))])),
  };
}

// ---- questions

function glanceForm({ app, name, columns, was = {}, holder, log }) {
  const { roles } = app.view.tables[name], usual = columns.all.filter((c) => roles[c] !== "id" && roles[c] !== "group" && !namesRows(c));
  const group = select([["", "No groups"], ...columns.labels], columns.labels.includes(app.query.b) ? app.query.b : columns.labels[0] ?? "");
  if (was.test) put(group, was.group ?? "");
  const picked = columnPicker("Columns to describe", columns.all, was.columns ?? usual.filter((c) => c !== group.value).slice(0, 15));
  const figures = select([["median", "Median and quartiles"], ["mean", "Mean and standard deviation"], ["both", "Both"]], was.figures ?? "median");
  const gap = checkbox(was.difference !== false), tested = checkbox(!!was.p_values), [family, familyBox] = belongs(app, was), [where, whereBox] = whereField(was.where ? { query: was } : app);
  const gapLine = tick("Standardized difference, for two groups", gap), testLine = tick("P-values", tested);
  const person = Object.entries(roles).find(([, role]) => role === "group")?.[0] ?? Object.entries(roles).find(([, role]) => role === "id")?.[0];
  const one = select([["", "Not chosen yet"], ["first", "The first"], ["last", "The last"], ["visit", "The row of one visit"], ["all", "Every row counts"]], was.one_row ?? "");
  const visits = select(columns.all.filter((c) => c !== person), columns.all.find((c) => /visit|week|day|time/i.test(c) && c !== person) ?? columns.all.find((c) => c !== person)), visit = input(was.visit ?? "");
  put(visits, was.visit_column);
  const single = person && field(`Rows with the same ${person}`, one, "They count as one. Say which row stands for them."), visitFields = [field("Column of the visits", visits), field("Visit", visit, "The value in that column.")];
  const fit = () => {
    for (const f of visitFields) f.hidden = one.value !== "visit";
    for (const box of [gap, tested]) box.closest("label").hidden = !group.value;
    familyBox.hidden = !group.value || !tested.checked;
  };
  one.addEventListener("change", fit);
  tested.addEventListener("change", fit);
  group.addEventListener("change", () => {
    fit();
    picked.leaveOut(group.value);
  });
  fit();
  picked.leaveOut(group.value);
  return form("Describe", async () => {
    if (!picked.chosen.length) throw new Error("Tick at least one column to describe.");
    const some = group.value !== "";
    const r = await app.act("describe_groups", {
      table: name, columns: picked.chosen, group: group.value || null, figures: figures.value, difference: gap.checked ? null : false, p_values: some && tested.checked,
      one_row: (single && one.value) || null, ...(one.value === "visit" ? { visit_column: visits.value, visit: visit.value.trim() } : {}), where: where(), family: tested.checked ? family() : "",
    });
    const look = r.checks.filter((c) => !c.ok), data = r.columns.map((c) => ({ ...c, head: c.key === "name" }));
    const keep = () => app.keep({ from: r, table: name, title: r.question, text: r.sentence, scope: r.scope.note, method: r.method, notes: look.map((c) => c.detail), code: r.code, columns: r.columns, rows: r.rows });
    aged(holder);
    holder.replaceChildren(
      section(r.question, [button("Copy", () => copyTable(r.columns, r.rows), "text"), button("Download", () => save(new Blob([csv(r)], { type: "text/csv" }), `${name} by group.csv`), "text", { title: "The table as a CSV file" }), button("Excel", () => excel(r.question, r, `${name} by group`, [["Table", name], ["Rows", r.scope.note], ["Method", r.method]]).catch((error) => toast(error.message, true)), "text", { title: "The table as an Excel file" }), button("Add to report", keep)], h("p", { class: "lead" }, r.sentence),
        look.length > 0 && notice("warn", "Check before you rely on it:", list(look.map((c) => `${sentence(c.check)}: ${c.detail}`))),
        table(data, r.rows, { label: r.question }), h("p", null, h("small", null, r.method))),
      fold("Rows and code", h("p", null, `${r.scope.note}.`), list(r.checks.filter((c) => c.ok).map((c) => c.detail)), h("pre", null, r.code), h("p", null, button("Copy code", () => copyText(r.code), "text"))));
    tell(r.sentence);
    log();
  }, field("Groups in", group, "At most 6 groups."), picked, field("Numbers as", figures), single, ...visitFields, fold("Options", gapLine, testLine, h("small", null, "Each p-value is a test and goes into the test log."), familyBox, whereBox));
}

function groupsForm({ app, name, columns, was = {}, ...rest }) {
  const { a = was.value, b = was.group } = app.query, words = Object.entries(app.view.codes?.[name] ?? {}).filter(([c, e]) => e.said && e.kind === "steps" && !columns.values.includes(c) && columns.all.includes(c)).map(([c]) => c), numbers = [...columns.values, ...words]; // words with an order are compared by their place
  const value = select(numbers, numbers.includes(a) ? a : columns.values.find((c) => c !== columns.labels[0])), group = select(columns.labels, columns.labels.includes(b) ? b : columns.labels.find((c) => c !== value.value));
  put(value, was.value);
  put(group, was.group);
  const only = input(listed(was.groups).join(", ")), pair = chain("Measured on", columns.all, listed(was.pair), { none: "Different subjects", words: (c) => `Same subjects, matched by ${c}`, then: "And by" });
  const method = select([["mean", "Averages (Welch)"], ["rank", "Typical values, by rank"]], was.method ?? "mean"), usual = () => { // steps are compared by rank, until somebody chooses otherwise
    if (!was.method && !method.touched) method.value = app.view.codes?.[name]?.[value.value]?.said && app.view.codes[name][value.value].kind === "steps" ? "rank" : "mean";
  }, [family, familyBox] = belongs(app, was), smallest = input(was.smallest_effect ?? "", { type: "number", step: "any", min: 0 }), [where, whereBox] = whereField(was.where ? { query: was } : app);
  const shuffle = select([["", "The t distribution"], ["yes", "Shuffled groups"]], was.permutation ? "yes" : ""), person = Object.entries(app.view.tables[name].roles).find(([, role]) => role === "group")?.[0];
  const one = select([["", "Not chosen yet"], ["first", "The first"], ["last", "The last"], ["average", "Their average"]], was.one_row ?? "");
  const shuffled = field("p-value from", shuffle, "Shuffled groups are fairer below 10 rows per group."), single = person && field(`Rows with the same ${person}`, one, "They count as one. Say which row stands for them.");
  const smallestField = field("Smallest difference that matters", smallest, "Decide this before you look.");
  const before = select([["", "No"], ...columns.numbers], ""), control = select([["", "Every group with every other"]], "");
  put(before, was.baseline);
  const beforeField = field("Was there a value before?", before, "Such as the pressure at the start. It is then held equal, and the answer gets more exact."), controlField = field("With three or more groups, compare", control, "One control needs fewer comparisons, so smaller differences show.");
  const want = select([["", "Do they differ?"], ["equal", "Is it small enough to ignore?"], ["chances", "How sure is it that one is larger?"]], was.equal_within != null ? "equal" : was.chances ? "chances" : "");
  const limit = input(listed(was.equal_within).at(-1) ?? "", { type: "number", step: "any", min: 0 }), limitField = field("Largest difference to ignore", limit, "In the unit of the number. Decide it before you look."), methodField = field("Compare", method);
  const labels = async () => {
    [...control.options].slice(1).forEach((o) => o.remove());
    const found = await app.act("column_values", { table: name, column: group.value }).catch(() => null);
    if (found) control.append(...found.values.slice(0, 20).map((v) => h("option", { value: v.value }, `All with ${{ true: "yes", false: "no" }[v.value] ?? v.value}`)));
  };
  group.addEventListener("change", labels);
  const ready = labels().then(() => {
    put(control, was.control);
    fit();
  });
  const ranked = () => method.value === "rank", apart = () => ranked() && !pair.chosen.length;
  const fit = () => {
    const plain = !want.value;
    limitField.hidden = want.value !== "equal";
    methodField.hidden = !plain;
    if (!plain) method.value = "mean";
    beforeField.hidden = !plain || ranked() || pair.chosen.length > 0;
    controlField.hidden = beforeField.hidden || !!before.value;
    shuffled.hidden = !plain || (!beforeField.hidden && !!before.value) || (!controlField.hidden && !!control.value) || (ranked() && !apart());
    if (single) single.hidden = !apart() || person === group.value || person === value.value;
    smallestField.hidden = ranked() || want.value === "equal"; // it is about averages
  };
  method.addEventListener("change", () => (method.touched = true));
  for (const box of [value, want]) box.addEventListener("change", usual);
  for (const box of [method, pair.node, group, value, before, control, want]) box.addEventListener("change", fit);
  usual();
  fit();
  return Object.assign(form("Test", async () => {
    if (want.value === "equal" && !(Number(limit.value) > 0)) throw new Error("Say which difference you would ignore: a number above 0, in the unit of the column.");
    const asked = {
      permutation: !shuffled.hidden && !!shuffle.value, one_row: (single && !single.hidden && one.value) || null,
      table: name, value: value.value, group: group.value, groups: only.value.trim() ? only.value.split(",").map((g) => g.trim()) : null,
      pair: pair.chosen.length ? pair.chosen : null, method: method.value, smallest_effect: !smallestField.hidden && smallest.value ? Number(smallest.value) : null,
      equal_within: want.value === "equal" ? (listed(was.equal_within).length === 2 && Number(limit.value) === was.equal_within[1] ? was.equal_within : Number(limit.value)) : null, chances: want.value === "chances",
      control: (!controlField.hidden && control.value) || null, baseline: (!beforeField.hidden && before.value) || null, where: where(), family: family(),
    };
    const r = await app.act("compare_groups", asked);
    answer({ app, name, ...rest }, r, drawAnswer("compare_groups", r, asked));
  }, field("Number", value), field("Between groups in", group), field("What do you want to know?", want), limitField, beforeField, fold("Options",
    field("Only these groups", only, "Separate with commas."), pair.node, methodField,
    controlField, shuffled, single, smallestField, familyBox, whereBox)), { ready });
}

function versionsForm({ app, name, columns, was = {}, ...rest }) {
  const { types } = app.view.tables[name], like = (words, list) => list.find((c) => words.test(c)), offered = [...new Set([...columns.labels, ...columns.values])];
  const version = select(columns.labels, like(/^(version|variant|ab|bucket|experiment|arm|group|design|page)/i, columns.labels) ?? columns.labels[0]);
  const outcome = select(offered, columns.labels.find((c) => c !== version.value && types[c] === "boolean") ?? offered.find((c) => c !== version.value));
  put(version, was.version);
  put(outcome, was.outcome);
  const control = select([], ""), label = select([], ""), plan = input(was.planned ?? app.query.planned ?? "", { type: "number", min: 2, step: 1 }), part = input(was.control_share == null ? 50 : +(100 * was.control_share).toFixed(6), { type: "number", min: 1, max: 99, step: "any" }), other = select([], "");
  const smallest = input("", { type: "number", min: 0, step: "any" }), how = select([["", "A p-value and a range"], ["chances", "The chance that one is better"]], was.chances ? "chances" : ""), [family, familyBox] = belongs(app, was), [where, whereBox] = whereField(was.where ? { query: was } : app);
  const labelField = field("Share of", label), otherField = field("Compare it with", other), smallestField = field("Smallest difference that matters", smallest), word = (v) => ({ true: "yes", false: "no" })[v] ?? v;
  const read = (column) => app.act("column_values", { table: name, column }).then((r) => r.values.map((v) => v.value), () => []), options = (list, chosen) => list.slice(0, 100).map((v) => h("option", { value: v, selected: v === chosen }, word(v)));
  const sides = async () => {
    // Only a name that says so is proposed. With the versions the wrong way round, a loss would read as a gain.
    const all = await read(version.value), first = all.find((v) => /^(control|a|old|original|baseline|no|false|0)$/i.test(v)) ?? "";
    control.replaceChildren(h("option", { value: "", selected: !first }, "Not chosen yet"), ...options(all, first));
    pick();
    otherField.hidden = all.length < 3;
  };
  const pick = () => {
    const rest = [...control.options].map((o) => o.value).filter((v) => v && v !== control.value), kept = rest.includes(other.value) ? other.value : "";
    other.replaceChildren(h("option", { value: "", selected: !kept }, "Not chosen yet"), ...options(rest, kept));
  };
  const answers = async () => {
    const shares = columns.labels.includes(outcome.value), all = shares ? await read(outcome.value) : [];
    labelField.hidden = !shares;
    smallestField.querySelector("label, span").textContent = `Smallest difference that matters${shares ? ", in points" : ""}`;
    label.replaceChildren(...options(all, all.find((v) => /^(yes|true|1|y|ja|oui|s[ií])$/i.test(v)) ?? all[0]));
  };
  version.addEventListener("change", sides);
  control.addEventListener("change", pick);
  outcome.addEventListener("change", answers);
  const ready = Promise.all([sides(), answers()]).then(() => {
    put(control, was.control);
    pick();
    put(other, was.versions?.find((v) => String(v) !== control.value));
    if (!labelField.hidden) put(label, was.label);
    if (was.smallest_effect != null) smallest.value = labelField.hidden ? was.smallest_effect : +(100 * was.smallest_effect).toFixed(6);
  });
  return Object.assign(form("Compare", async () => {
    await ready; // the lists come from the table
    if (!control.value) throw Object.assign(new Error("Choose the version from before. The answer says what the other one does better or worse."), { control });
    if (!otherField.hidden && !other.value) throw Object.assign(new Error("Choose the version to compare it with."), { control: other });
    const shares = !labelField.hidden, least = smallest.value ? Number(smallest.value) / (shares ? 100 : 1) : null;
    const asked = { table: name, version: version.value, outcome: outcome.value, control: control.value, versions: otherField.hidden ? null : [control.value, other.value], label: shares ? label.value : null, planned: plan.value ? Number(plan.value) : null, control_share: Number(part.value) / 100, smallest_effect: least, chances: !!how.value, where: where(), family: family() };
    const r = await app.act("compare_ab", asked);
    answer({ app, name, ...rest }, r, drawAnswer("compare_ab", r, asked));
  }, field("Version", version), field("The version from before", control), otherField, field("Outcome", outcome), labelField, field("Planned visitors per version", plan, "Decided before the test began. Until it is reached there is no verdict."),
    h("p", null, h("a", { href: app.address("explore", { table: name, q: "plan" }) }, "How many do I need?")),
    fold("Options", smallestField, field("Answer with", how), field("Visitors that the old version should get, in %", part), familyBox, whereBox)), { ready });
}

/** How many rows a test needs. Nothing is written to the test log, because nothing is tested. */
function planForm({ app, name, columns, holder }) {
  const kind = select([["average", "The average of a number"], ["share", "A share, such as buyers"], ["time", "How long until something happens"]], columns.values.length ? "average" : "share"), way = select([["smallest", "How many rows do I need?"], ["rows", "What can my rows show?"]], "smallest");
  const column = select(columns.values, columns.values[0]), spread = input("", { type: "number", min: 0, step: "any" }), base = input("", { type: "number", min: 0, max: 100, step: "any" }), smallest = input("", { type: "number", step: "any" }), rows = input("", { type: "number", min: 2, step: 1 }), power = select([["0.8", "80% of the time"], ["0.9", "90% of the time"]], "0.8");
  const columnField = field("Such as in", column, "Its spread is filled in below."), spreadField = field("How much it varies (standard deviation)", spread), baseField = h("div", null), smallestField = h("div", null), rowsField = field("Rows per group", rows);
  const fit = () => {
    const average = kind.value === "average";
    columnField.hidden = !average || !columns.values.length;
    spreadField.hidden = !average;
    baseField.hidden = average;
    baseField.replaceChildren(field(kind.value === "time" ? "To how many it happens in the first group, in %" : "The share in the first group, in %", base, kind.value === "time" ? "Until you stop watching." : ""));
    smallestField.replaceChildren(field(`Smallest difference that matters${average ? "" : ", in points"}`, smallest, average ? "In the unit of the number. Not the difference that you found." : "From 10% to 12% are 2 points. Use a minus for fewer."));
    smallestField.hidden = way.value === "rows";
    rowsField.hidden = way.value !== "rows";
  };
  const fill = async () => {
    if (kind.value !== "average" || !column.value) return;
    const asked = { table: name, columns: [column.value], figures: "mean" }, found = await app.act("describe_groups", asked).catch(() => app.act("describe_groups", { ...asked, one_row: "all" })).catch(() => null), sd = found?.parts?.[0]?.cells?.[0]?.sd;
    if (sd > 0) spread.value = Number(sd.toPrecision(4));
  };
  for (const box of [kind, way]) box.addEventListener("change", fit);
  for (const box of [kind, column]) box.addEventListener("change", fill);
  fit();
  return Object.assign(form("Work it out", async () => {
    const average = kind.value === "average", needed = way.value === "smallest", least = needed ? smallest : rows;
    if (!least.value) throw new Error(needed ? "Say which difference matters to you. The smaller it is, the more rows you need." : "Say how many rows each group has.");
    if (average ? !(spread.value > 0) : !(base.value > 0 && base.value < 100)) throw new Error(average ? "Say how much the number varies. A column with such numbers fills it in." : "Give the share in the first group, such as 10 for 10%.");
    const r = await app.act("plan_rows", { kind: kind.value, smallest: needed ? Number(smallest.value) / (average ? 1 : 100) : null, rows: needed ? null : Number(rows.value), spread: average ? Number(spread.value) : null, base: average ? null : Number(base.value) / 100, power: Number(power.value) });
    const [curve, others] = r.curve.length ? planned(r) : [], kept = { from: r, title: r.question, table: name, text: r.sentence, scope: "No rows were read for this.", method: r.method, notes: r.notes };
    if (curve) curve.keep = (extra) => app.keep({ ...kept, ...extra });
    aged(holder);
    holder.replaceChildren(section(r.question, button("Add to report", () => app.keep({ ...kept, ...(others?.data && { columns: others.data.columns.map(({ render, ...c }) => c), rows: r.others }) })), h("p", { class: "lead" }, r.sentence), list(r.notes), r.kind !== "time" && needed && h("p", null, h("a", { href: app.address("explore", { table: name, q: "versions", planned: r.rows }) }, `Use ${num(r.rows)} per version in an A/B test`))),
      ...(curve ? [section(curve.title, null, chart(curve)), section(others.title, null, table(others.data.columns, others.data.rows, { label: others.title }))] : []));
    tell(r.sentence);
  }, field("What do you compare between two groups?", kind), field("What do you want to know?", way), columnField, spreadField, baseField, smallestField, rowsField, fold("Options", field("Find such a difference", power))), { ready: fill() });
}

function visitsForm({ app, name, columns, was = {}, ...rest }) {
  const { roles } = app.view.tables[name], like = (words, list) => list.find((c) => words.test(c));
  const people = Object.entries(roles).find(([, role]) => role === "group")?.[0] ?? like(/patient|subj|person|participant|usubjid/i, columns.all) ?? columns.all.find(namesRows) ?? columns.all[0];
  const whens = [...columns.dates, ...columns.labels, ...columns.all], times = like(/visit|week|month|day|wave|time/i, whens.filter((c) => c !== people));
  const sides = like(/^(arm|trt|treat|group)|arm(cd)?$/i, columns.labels.filter((c) => c !== people && c !== times)) ?? columns.labels.find((c) => c !== people && c !== times);
  const outcome = select(columns.numbers, columns.numbers.find((c) => ![people, times, sides].includes(c))), patient = select(columns.all, people), arm = select(columns.labels, sides), visit = select([...new Set(whens)], times);
  for (const [box, key] of [[outcome, "outcome"], [patient, "patient"], [arm, "arm"], [visit, "visit"]]) put(box, was[key]);
  const baseline = select([["", "None"], ...columns.numbers], ""), reference = select([["", "Placebo, control or the most common"]], ""), main = select([["", "The last one"]], ""), [where, whereBox] = whereField(was.where ? { query: was } : app);
  const factors = columnPicker("Hold equal too", columns.all, listed(was.factors)), [family, familyBox] = belongs(app, was);
  put(baseline, was.baseline);
  /** The labels to choose from belong to the column that is chosen now. */
  const fill = async (box, column) => {
    [...box.options].slice(1).forEach((o) => o.remove());
    const found = column && await app.act("column_values", { table: name, column }).catch(() => null);
    if (found) box.append(...found.values.slice(0, 30).map((v) => h("option", { value: v.value }, v.value)));
  };
  arm.addEventListener("change", () => fill(reference, arm.value));
  visit.addEventListener("change", () => fill(main, visit.value));
  const ready = Promise.all([fill(reference, arm.value), fill(main, visit.value)]).then(() => {
    put(reference, was.reference);
    put(main, was.main_visit);
  });
  return Object.assign(form("Compare", async () => {
    const asked = { table: name, outcome: outcome.value, patient: patient.value, arm: arm.value, visit: visit.value, main_visit: main.value || null, reference: reference.value || null, baseline: baseline.value || null, factors: factors.chosen.length ? factors.chosen : null, where: where(), family: family() };
    const r = await app.act("compare_visits", asked);
    answer({ app, name, ...rest }, r, drawAnswer("compare_visits", r, asked));
  }, field("Number", outcome), field("Measured on", patient, "One row for each patient and visit."), field("Between the two groups in", arm), field("Visit", visit), field("Number before the treatment", baseline, "If there is one, the answer gets more exact."), fold("Options", field("Compare with", reference), field("The visit that counts", main, "Decide this before you look."), factors, familyBox, whereBox)), { ready });
}

function relateForm({ app, name, columns, was = {}, ...rest }) {
  const has = (c) => columns.all.includes(c);
  const first = select(columns.all, has(app.query.a) ? app.query.a : columns.labels[0]), second = select(columns.all, has(app.query.b) ? app.query.b : columns.labels[1]);
  put(first, was.first);
  put(second, was.second);
  const method = select([["pearson", "Straight line (Pearson)"], ["spearman", "Steady rise or fall (Spearman)"], ["kendall", "Steady rise or fall, few rows (Kendall)"]], was.method ?? "pearson"), [family, familyBox] = belongs(app, was);
  const kind = select([["auto", "Decide from the types"], ["numbers", "Two numbers"], ["labels", "Two sets of labels"]], { relate_numbers: "numbers", relate_categories: "labels" }[was.test] ?? "auto"), [where, whereBox] = whereField(was.where ? { query: was } : app);
  const held = columnPicker("Hold equal too", columns.all, listed(was.factors), { hint: "The link that is left when these are the same, up to 10 columns." }), exact = checkbox(!!was.exact);
  const within = select([["", "Compare all rows at once"], ...columns.all], ""), inside = field("Inside each", within, "For two columns with two labels each: compare only rows of the same site, for example (Mantel-Haenszel).");
  put(within, was.within);
  const looks = field("Look for", method), few = h("div", null, tick("Exact test (Fisher)", exact), h("small", null, "Also holds with few rows. The answer says when it is needed."));
  const meant = app.view.codes?.[name] ?? {}, amount = (c) => columns.numbers.includes(c) && !(meant[c]?.said && meant[c].kind === "labels");
  const numeric = () => kind.value === "numbers" || (kind.value === "auto" && amount(first.value) && amount(second.value));
  const fit = () => {
    held.hidden = !numeric();
    looks.hidden = !numeric() || held.chosen.length > 0; // ranks cannot hold others equal
    inside.hidden = numeric();
    few.hidden = numeric() || !!within.value;
    held.leaveOut(first.value, second.value);
  };
  for (const box of [first, second, kind, held, within]) box.addEventListener("change", fit);
  fit();
  return form("Test", async () => {
    const shared = { table: name, first: first.value, second: second.value, where: where(), family: family() };
    if (!numeric()) return linked({ app, name, ...rest }, { ...shared, exact: exact.checked && !within.value, within: within.value || null });
    const asked = { ...shared, method: held.chosen.length ? "pearson" : method.value, factors: held.chosen.length ? held.chosen : null };
    const r = await app.act("relate_numbers", asked);
    return answer({ app, name, ...rest }, r, drawAnswer("relate_numbers", r, asked));
  }, field("First", first), field("Second", second), held, fold("Options", field("Treat them as", kind), looks, inside, few, familyBox, whereBox));
}

/** Two sets of labels: the test, and the shares of one within the other. */
async function linked(context, asked) {
  const { first, second } = asked, r = await context.app.act("relate_categories", asked);
  if (r.layers) return answer(context, r, drawAnswer("relate_categories", r, asked));
  const drawn = drawAnswer("relate_categories", r, asked), { data } = drawn, residuals = r.table.standardized_residuals;
  const shares = data.columns.map((c, j) => (/^c\d/.test(c.key) ? { ...c, render: (row) => [`${pct(row[c.key] / row.total)} `, h("i", null, `(${num(row[c.key])})`), Math.abs(residuals[row.i][j - 1]) > 2 && (residuals[row.i][j - 1] > 0 ? " ▲" : " ▼")] } : c));
  return answer(context, r, drawn, section(`${second} within each ${first}`, button("Copy", () => copyTable(data.columns, data.rows), "text"), table(shares, data.rows),
    h("p", null, h("small", null, "Shares add up to 100% across a row. ▲ and ▼ mark cells clearly higher or lower than if the two had nothing to do with each other."))));
}

function shareForm({ app, name, columns, was = {}, ...rest }) {
  const { roles } = app.view.tables[name], { a = was.outcome } = app.query, people = Object.entries(roles).find(([, role]) => role === "group")?.[0] ?? columns.all.find((c) => /patient|subj|person|participant|customer|user/i.test(c)) ?? columns.all.find(namesRows);
  const outcome = select(columns.labels, columns.labels.includes(a) ? a : columns.labels.find((c) => app.view.tables[name].types[c] === "boolean") ?? columns.labels.find((c) => c !== people)), label = select([], "");
  const against = select([["", "Nothing, only show it"], ["expected", "A share I expected"], ["people", "Other people"], ["moment", "The same people at another time"]], was.moment ? "moment" : was.expected != null ? "expected" : "");
  const expected = input(was.expected == null ? "" : +(100 * was.expected).toFixed(6), { type: "number", step: "any", min: 0, max: 100 });
  const others = columns.labels.filter((c) => c !== outcome.value && c !== people), whens = [...new Set([...columns.dates, ...columns.labels, ...columns.all])].filter((c) => c !== people);
  const group = select(columns.labels, others[0]), person = chain("Who answered", columns.all, was.person ? listed(was.person) : people ? [people] : [], { hint: "The same person needs one row for each time.", then: "And by" });
  const moment = select(whens, whens.find((c) => /visit|week|month|day|wave|time|when|before|phase/i.test(c)) ?? others[0]), moments = input(listed(was.moments).join(", "));
  const [family, familyBox] = belongs(app, was), [where, whereBox] = whereField(was.where ? { query: was } : app);
  put(outcome, was.outcome);
  put(moment, was.moment);
  const labelField = field("Share of", label), only = field("Only these times", moments, "Names with commas between, in order. Empty means all.");
  const parts = { expected: [field("Expected share in %", expected, "Decide it before you look.")], people: [field("Who differ in", group)], moment: [field("Time", moment), person.node, only] };
  const fit = () => {
    for (const [key, boxes] of Object.entries(parts)) for (const box of boxes) box.hidden = against.value !== key;
    labelField.hidden = against.value === "people";
  };
  against.addEventListener("change", fit);
  fit();
  const fill = async () => {
    const { values } = await app.act("column_values", { table: name, column: outcome.value }).catch(() => ({ values: [] })), yes = values.find((v) => /^(yes|true|1|y|ja|oui|s[ií])$/i.test(v.value)) ?? values[0];
    label.replaceChildren(...values.slice(0, 100).map((v) => h("option", { value: v.value, selected: v === yes }, { true: "yes", false: "no" }[v.value] ?? v.value)));
  };
  outcome.addEventListener("change", fill);
  const ready = fill().then(() => put(label, was.label));
  return Object.assign(form("Answer", async () => {
    const shared = { table: name, where: where(), family: family() }, way = against.value;
    if (way === "people") return linked({ app, name, ...rest }, { ...shared, first: group.value, second: outcome.value, exact: false });
    if (way === "expected" && !(expected.value > 0 && expected.value < 100)) throw new Error("Give the expected share, such as 30 for 30%.");
    if (way === "moment" && !person.chosen.length) throw new Error("Choose the column that says who answered. Without it nobody knows whose answer changed.");
    const asked = { ...shared, outcome: outcome.value, label: label.value || null, expected: way === "expected" ? Number(expected.value) / 100 : null, ...(way === "moment" ? { person: person.chosen, moment: moment.value, moments: moments.value.trim() ? moments.value.split(",").map((m) => m.trim()).filter(Boolean) : null } : {}) };
    const r = await app.act("compare_shares", asked);
    return answer({ app, name, ...rest }, r, drawAnswer("compare_shares", r, asked));
  }, field("Column with the answers", outcome), labelField, field("Compare with", against), ...Object.values(parts).flat(), fold("Options", familyBox, whereBox)), { ready });
}

/** A column is not offered as an explanation of itself. */
function without(choices, box) {
  box.addEventListener("change", () => choices.leaveOut(box.value));
  choices.leaveOut(box.value);
}

function changeForm({ app, name, columns, was = {}, holder, log }) {
  const { a } = app.query, value = select(columns.values, columns.values.includes(a) ? a : columns.values[0]), how = select([["sum", "The total"], ["mean", "The average"]], was.how ?? (a ? "mean" : "sum")), [family, familyBox] = belongs(app, was);
  put(value, was.value);
  const before = input("", { class: "mono" }), after = input("", { class: "mono" });
  before.placeholder = after.placeholder = 'period == "2024"';
  const months = h("div", { class: "form" }), own = fold("Other periods", field("Before: rows where", before), field("After: rows where", after));
  let ready;
  if (columns.dates.length) ready = app.act("last_periods", { table: name }).then((found) => {
    if (!found.before) return;
    const all = [["Months", found.months], ["Quarters", found.quarters], ["Years", found.years]];
    const pick = (box, start) => {
      const list = select([["", "Your own, below"], ...all.flatMap(([, some]) => some.map((m) => [m.formula, `${m.label}${m.full ? "" : " (not complete)"}`]))], start.formula, (formula) => {
        if (formula) box.value = formula;
        else own.open = true;
      });
      const options = [...list.options].slice(1);
      for (const [label, some] of all) if (some.length) {
        const part = h("optgroup", { label });
        list.append(part);
        part.append(...options.splice(0, some.length));
      }
      box.addEventListener("input", () => (list.value = [...list.options].some((o) => o.value === box.value.trim()) ? box.value.trim() : ""));
      return list;
    };
    months.replaceChildren(field(`Before (${found.date})`, pick(before, found.before)), field("After", pick(after, found.after)));
    for (const [box, text] of [[before, was.before ?? found.before.formula], [after, was.after ?? found.after.formula]]) {
      box.value = text;
      box.dispatchEvent(new Event("input")); // the list beside it shows the same
    }
  }).catch((error) => months.replaceChildren(problem(error)));
  else own.open = true;
  if (was.before) Object.assign(before, { value: was.before }) && Object.assign(after, { value: was.after });
  const inside = columns.labels.filter((c) => !columns.values.includes(c)), segments = columnPicker("Look inside", [...inside, ...columns.labels.filter((c) => !inside.includes(c))], was.segments ?? inside.slice(0, 2));
  without(segments, value);
  const [where, whereBox] = whereField(was.where ? { query: was } : app);
  own.querySelector(".folded").append(whereBox, familyBox);
  return Object.assign(form("Explain", async () => {
    if (!before.value.trim() || !after.value.trim()) {
      own.open = true;
      throw new Error("Say which rows are before and which are after.");
    }
    if (!segments.chosen.length) throw new Error("Tick at least one column to look inside.");
    const r = await app.act("explain_change", { table: name, value: value.value, before: before.value, after: after.value, segments: segments.chosen, how: how.value, where: where(), family: family() });
    const { title, text, periods, figures: [figure] } = drawAnswer("explain_change", r);
    aged(holder);
    holder.replaceChildren(
      section("Answer", null, h("p", { class: "lead" }, r.sentence), facts(periods), list(r.warnings)),
      section(title, null, chart({ ...figure, keep: (extra) => app.keep({ from: r, title, table: name, text, scope: r.scope.note, notes: r.warnings, ...extra }) })));
    tell(r.sentence);
    log();
  }, field("Explain", how), field("Of", value), months, own, segments), { ready });
}

/** The steps of a column, the lowest first. Numbers have their own order, so it is only asked for words. */
export function stepOrder(app, name, column, wanted, start) {
  const box = h("div", { class: "form" });
  let picked = null, drawn = null;
  const fill = async () => {
    const of = column.value, [known, { values }] = await Promise.all([app.act("kinds", { table: name }), app.act("column_values", { table: name, column: of })]).catch(() => [{}, { values: [] }]);
    if (of !== column.value) return; // another column was chosen in the meantime
    const asked = wanted() && known[column.value] === "text", labels = values.map((v) => String(v.value)), now = asked ? `${of}: ${labels.join("\n")}` : null;
    if (now && now === drawn) return; // a second reply about the same column leaves what was chosen meanwhile
    drawn = now;
    box.hidden = !asked;
    picked = asked && labels.length <= 20 ? chain("Lowest step", labels, listed(start).map(String), { none: "Choose a step", then: "The next step", hint: "Name every step, from the lowest to the highest. From A to Z is no order." }) : null;
    box.replaceChildren(...(picked ? [picked.node] : asked ? [h("small", null, `${column.value} has too many different values to be steps.`)] : []));
  };
  column.addEventListener("change", () => { start = null; return fill(); });
  return { box, fill, get chosen() { return picked?.chosen.length ? picked.chosen : null; } };
}

/** Fill the choice of the answer whose share is meant, where the outcome is no number. */
export async function yesOf(app, name, outcome, label, labelField) {
  const of = outcome.value, [known, { values }] = await Promise.all([app.act("kinds", { table: name }), app.act("column_values", { table: name, column: of })]).catch(() => [{}, { values: [] }]);
  if (of !== outcome.value) return;
  const words = ["text", "yes/no"].includes(known[of]), yes = values.find((v) => /^(yes|true|1|y|ja|oui|s[ií])$/i.test(v.value)) ?? values[0];
  labelField.hidden = !words;
  label.replaceChildren(...(words ? values.slice(0, 100).map((v) => h("option", { value: v.value, selected: v === yes }, { true: "yes", false: "no" }[v.value] ?? v.value)) : []));
}
function stepsForm({ app, name, columns, was = {}, ...rest }) {
  const outcome = select([...new Set([...columns.values, ...columns.labels])], columns.values[0] ?? columns.labels[0]), steps = select(columns.all, columns.all.find((c) => /dose|grade|stage|level|step|severity|class/i.test(c)) ?? columns.labels.find((c) => c !== outcome.value)), label = select([], "");
  const [family, familyBox] = belongs(app, was), [where, whereBox] = whereField(was.where ? { query: was } : app);
  put(outcome, was.outcome);
  put(steps, was.steps);
  const labelField = field("Share of", label, "The answer whose share is meant."), order = stepOrder(app, name, steps, () => true, was.order);
  const fill = () => yesOf(app, name, outcome, label, labelField);
  outcome.addEventListener("change", fill);
  const ready = Promise.all([fill().then(() => was.label && put(label, was.label)), order.fill()]);
  return Object.assign(form("Answer", async () => {
    const asked = { table: name, outcome: outcome.value, steps: steps.value, label: labelField.hidden ? null : label.value || null, order: order.chosen, where: where(), family: family() }, r = await app.act("compare_steps", asked);
    return answer({ app, name, ...rest }, r, drawAnswer("compare_steps", r, asked));
  }, field("Outcome", outcome, "A number, or answers such as yes and no."), labelField, field("Steps", steps), order.box, fold("Options", familyBox, whereBox)), { ready });
}

const MODELS = [["", "An amount, or yes or no"], ["huber", "An amount, and far rows count less"], ["poisson", "A count"], ["negative_binomial", "A count with a wide spread"], ["ordered", "Steps in an order"]];

function regressionForm({ app, name, columns, was = {}, ...rest }) {
  const outcome = select([...new Set([...columns.labels, ...columns.values])], columns.labels[0] ?? columns.values[0]);
  put(outcome, was.outcome);
  const [family, familyBox] = belongs(app, was);
  const factors = columnPicker("Factors", [...new Set([...columns.labels, ...listed(was.factors)])], listed(was.factors)), bases = h("div", { class: "form" }), base = new Map(), cluster = chain("Rows that are alike", columns.all, listed(was.cluster), { none: "Every row stands alone", words: (c) => `Rows with the same ${c} are alike`, then: "And the same" }), [where, whereBox] = whereField(was.where ? { query: was } : app);
  without(factors, outcome);
  const kinds = app.act("kinds", { table: name }).catch(() => ({}));
  /** One choice for each factor with labels: the label that the others are compared with. */
  const offer = async () => {
    const known = await kinds, meant = app.view.codes?.[name] ?? {}, coded = (f) => meant[f]?.said && ["steps", "labels", "yes_no"].includes(meant[f].kind), labels = () => factors.chosen.filter((f) => known[f] === "text" || coded(f));
    for (const f of labels()) if (!base.has(f)) {
      const usual = meant[f]?.compared, box = select([["", usual ? `${meant[f].names[usual] ?? usual}, as chosen for the column` : "Placebo, control or the most common"]], "");
      put(box, was.references?.[f]);
      base.set(f, { box, node: field(`Compare ${f} with`, box) });
      app.act("column_values", { table: name, column: f }).then((r) => box.append(...r.values.slice(0, 30).filter((v) => String(v.value) !== was.references?.[f]).map((v) => h("option", { value: v.value }, meant[f]?.names[v.value] ?? v.value)))).catch(() => {});
    }
    bases.replaceChildren(...labels().map((f) => base.get(f).node));
  };
  const averages = select([["", "None"]], ""), weights = select([["equal", "Each label counts the same"], ["data", "As often as in the rows"]], was.weights ?? "equal");
  const averagesField = field("Averages for each", averages, "The average outcome of each label, with the other factors held equal."), weightsField = field("Labels of the other factors", weights);
  const crossed = new Set((was.products ?? []).map((two) => JSON.stringify(two))), crossings = h("fieldset", { class: "form" });
  /** What depends on the chosen factors: which can have averages, and which pairs can depend on each other. */
  const offerMore = async () => {
    const known = await kinds, chosen = factors.chosen, wanted = averages.value || (averages.options.length === 1 ? was.averages : "") || "";
    averages.replaceChildren(h("option", { value: "" }, "None"), ...chosen.filter((f) => known[f] === "text").map((f) => h("option", { value: f, selected: f === wanted }, f)));
    averagesField.hidden = averages.options.length === 1;
    weightsField.hidden = averagesField.hidden || !averages.value;
    const pairs = chosen.slice(0, 6).flatMap((a, i) => chosen.slice(i + 1, 6).map((b) => [a, b]));
    crossings.hidden = !pairs.length;
    crossings.replaceChildren(h("legend", null, "Effects that depend on each other"), ...pairs.map((two) => {
      const key = [two, two.toReversed()].map((v) => JSON.stringify(v)).find((k) => crossed.has(k)) ?? JSON.stringify(two), box = checkbox(crossed.has(key), { onchange: () => (box.checked ? crossed.add(key) : crossed.delete(key)) });
      return tick(two.join(" and "), box);
    }));
  };
  const model = select(MODELS, was.model ?? ""), exposure = select([["", "Every row counts the same time or people"], ...columns.values], was.exposure ?? ""), alike = checkbox(!!was.alike), fills = checkbox(!!was.fill_blanks);
  put(exposure, was.exposure);
  const exposureField = field("Counted out of", exposure, "Such as the days or the people behind each count. It must be above 0."), alikeLine = tick("Rows that are alike resemble each other in the calculation, too (GEE, from 20 groups on)", alike), order = stepOrder(app, name, outcome, () => model.value === "ordered", was.order), counts = () => ["poisson", "negative_binomial"].includes(model.value);
  const fillsLine = h("div", null, tick("Fill blanks in the factors 20 times", fills), h("small", null, "Otherwise rows with a blank are left out. The ranges allow for how much the fills differ. It is for this answer only and never for a model."));
  /** Which other fields a kind of outcome needs. */
  const fit = () => {
    exposureField.hidden = !counts();
    cluster.node.hidden = ["negative_binomial", "huber"].includes(model.value);
    alikeLine.hidden = cluster.node.hidden || !cluster.chosen.length || model.value === "ordered";
    fillsLine.hidden = !!model.value || cluster.chosen.length > 0 || !!averages.value || products().length > 0;
    if (model.value === "ordered") averagesField.hidden = weightsField.hidden = true;
    else averagesField.hidden = averages.options.length === 1;
  };
  model.addEventListener("change", () => { fit(); order.fill(); });
  for (const box of [cluster.node, factors, averages, crossings]) box.addEventListener("change", fit);
  const products = () => [...crossed].map((k) => JSON.parse(k)).filter((two) => two.every((f) => factors.chosen.includes(f)));
  averages.addEventListener("change", offerMore);
  for (const box of [factors, outcome]) for (const act of [offer, offerMore]) box.addEventListener("change", act);
  const ready = Promise.all([offer(), offerMore(), order.fill()]).then(fit);
  return Object.assign(form("Estimate", async () => {
    const r = await app.act("regression", { table: name, outcome: outcome.value, factors: factors.chosen, cluster: !cluster.node.hidden && cluster.chosen.length ? cluster.chosen : null, references: Object.fromEntries(factors.chosen.filter((f) => base.get(f)?.box.value).map((f) => [f, base.get(f).box.value])), products: products().length ? products() : null, averages: averagesField.hidden ? null : averages.value || null, weights: averages.value ? weights.value : "equal", model: model.value || null, exposure: counts() && exposure.value ? exposure.value : null, order: model.value === "ordered" ? order.chosen : null, alike: !alikeLine.hidden && alike.checked, fill_blanks: !fillsLine.hidden && fills.checked, where: where(), family: family() });
    answer({ app, name, ...rest }, r, drawAnswer("regression", r, { outcome: outcome.value }));
  }, field("Outcome", outcome), field("What the outcome is", model), exposureField, order.box, factors, bases, averagesField, weightsField, fold("Options", crossings, cluster.node, alikeLine, fillsLine, familyBox, whereBox)), { ready });
}

/** The shared layout of every test: the answer first, then what to check, the charts, and the method folded away. */
function answer({ app, name, holder, log }, r, drawn, ...more) {
  const failed = r.checks.filter((c) => !c.ok);
  const { figures } = drawn, method = howItWas(r), { notes, method: whole, ...finding } = findingOf(r, drawn), shared = { from: r, table: name, scope: r.scope.note, method: whole, notes, code: r.code };
  const keep = () => app.keep({ ...shared, ...finding });
  for (const f of figures) if (!f.here) f.keep = (extra) => app.keep({ ...shared, title: f.title, text: r.question, ...extra });
  aged(holder);
  const parts = [
    section(r.question, button("Add to report", keep), h("p", { class: "lead" }, r.sentence), r.verdict && h("p", null, h("b", null, r.verdict)), compared(r),
      facts([r.effect?.value != null && [r.effect.name, `${num(r.effect.value, 3)}${r.effect.interval ? ` (${range(r.effect.interval)})` : ""}`],
        r.r_squared != null && ["R² (variation explained)", num(r.r_squared, 3)], ["Rows", r.scope.note]]),
      failed.length > 0 && notice("warn", "Check before you rely on it:", list(failed.map((c) => `${c.check}: ${c.detail}`)))),
    ...figures.map((f) => section(f.title, null, chart(f))), ...more];
  const folding = parts.filter((part) => part && part.querySelector?.(":scope > header > .folder"));
  holder.replaceChildren(folding.length > 3 ? jumps(folding.map((part, i) => [i ? part.querySelector("h2").textContent : "Answer", part])) : "", ...parts.filter(Boolean),
    fold("Method, checks and code", h("p", null, method), h("p", null, `What is estimated: ${r.estimand}`), list(r.checks.map((c) => `${c.ok ? "OK" : "Look"}: ${c.check}. ${c.detail}`)), r.quantile_plot && quantiles(r.quantile_plot), h("pre", null, r.code), h("p", null, button("Copy code", () => copyText(r.code), "text"))));
  tell([r.sentence, r.verdict].filter(Boolean).join(" "));
  log();
}
const quantiles = (q) => chart({ title: "Are the values roughly bell-shaped?", svg: scatterPlot("Normal quantile plot", q.expected.map((x, i) => ({ x, y: q.observed[i] })), { x: "Expected if bell-shaped", y: "Observed" }, { diagonal: true }), data: { columns: [{ key: "expected", num: true }, { key: "observed", num: true }], rows: q.expected.map((expected, i) => ({ expected, observed: q.observed[i] })) }, note: "Points near the dashed line mean yes. With many rows this matters little for averages." });
