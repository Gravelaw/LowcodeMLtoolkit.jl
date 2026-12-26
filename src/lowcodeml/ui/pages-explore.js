// Explore: one question on the left, the answer in plain words on the right. Charts draw at once; tests run on a button.
import { aged, button, chain, checkbox, choice, copyTable, copyText, empty, facts, field, fold, form, h, input, kept, list, madeDates, namesRows, notice, num, pct, plural, problem, pText, range, save, section, select, split, table, tell, tick, when } from "./core.js";
import { columnPicker } from "./columns.js";
import { icon } from "./icons.js";
import { openClean } from "./pages-quality.js";
import { trendForm } from "./pages-forecast.js";
import { csv } from "./chart-file.js";
import { bars, boxPlot, chart, intervals, legendOf, picture, scatterPlot, timeline } from "./charts.js";
import { sentence, whereField } from "./pages-charts.js";
import { makerForm } from "./pages-maker.js";
import { overviewPart } from "./pages-overview.js";
import { boardsPage, boardTabs } from "./pages-boards.js";
import { whatStays } from "./pages-saved.js";
import { curvesForm, soonerForm } from "./pages-survival.js";
import { askedBefore, belongs, compared, listed, put, testLog } from "./test-log.js";
import { standoutForm } from "./pages-standout.js";
import { patternForm } from "./pages-patterns.js";

const NUMBERS = new Set(["integer", "number", "amount", "amount_comma"]);
const DATES = new Set(["date", "date_dmy", "date_mdy", "datetime"]);
const QUESTIONS = {
  chart: ["Make a chart", makerForm, "Choose the columns and see the chart that fits them: counts, averages, spreads, and how columns go together."],
  pattern: ["Is there a trend or a season?", trendForm, "What a number does over time, and what repeats."],
  glance: ["How do the groups compare at a glance?", glanceForm, "One row per column, one figure per group: the first table of a study."],
  groups: ["Is a difference real?", groupsForm, "Tests whether groups differ, or whether it may be chance."],
  visits: ["Do two groups differ over several visits?", visitsForm, "For the same people measured again and again: the difference at each visit, also when some visits were missed."],
  relate: ["Do two things go together?", relateForm, "Tests whether two columns are linked."],
  standout: ["What stands out for this number?", standoutForm, "Its largest groups, how it changed against an earlier time, and the group that moved it."],
  change: ["Why did a number change?", changeForm, "Which parts moved a total or an average between two periods."],
  regression: ["What goes with an outcome, all else equal?", regressionForm, "What each factor does while the others stay the same."],
  howlong: ["How long until it happens?", (context) => curvesForm(context, answer), "Survival curves, for rows that were watched until something happened, or not yet."],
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
    if (["glance", "groups", "visits", "relate", "change", "regression", "howlong", "sooner"].includes(q)) {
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
  const kind = (c) => info.types[c], typed = Object.keys(info.types);
  // A target with a value of its own in nearly every row makes no groups, so it is not suggested for that.
  const groups = (c) => info.roles[c] === "target" && (!number(c) || (kind(c) === "integer" && app.view.task !== "regression"));
  const target = (names) => [...names.filter(groups), ...names.filter((c) => !groups(c))];
  const number = (c) => NUMBERS.has(kind(c));
  const decimals = [...typed.filter((c) => number(c) && kind(c) !== "integer"), ...typed.filter((c) => kind(c) === "integer")];
  return {
    all: last([...typed, ...info.derived]),
    numbers: last([...decimals, ...info.derived]),
    values: last([...decimals, ...info.derived, ...typed.filter((c) => kind(c) === "boolean")]),
    dates: [...madeDates(info), ...typed.filter((c) => DATES.has(kind(c)))],
    labels: target(last([...typed.filter((c) => ["category", "boolean"].includes(kind(c))), ...typed.filter((c) => kind(c) === "integer"), ...info.derived, ...typed.filter((c) => number(c) && kind(c) !== "integer")])),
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
      section(r.question, [button("Copy", () => copyTable(r.columns, r.rows), "text"), button("Download", () => save(new Blob([csv(r)], { type: "text/csv" }), `${name} by group.csv`), "text", { title: "The table as a CSV file" }), button("Add to report", keep)], h("p", { class: "lead" }, r.sentence),
        look.length > 0 && notice("warn", "Check before you rely on it:", list(look.map((c) => `${sentence(c.check)}: ${c.detail}`))),
        table(data, r.rows, { label: r.question }), h("p", null, h("small", null, r.method))),
      fold("Rows and code", h("p", null, `${r.scope.note}.`), list(r.checks.filter((c) => c.ok).map((c) => c.detail)), h("pre", null, r.code), h("p", null, button("Copy code", () => copyText(r.code), "text"))));
    tell(r.sentence);
    log();
  }, field("Groups in", group, "At most 6 groups."), picked, field("Numbers as", figures), single, ...visitFields, fold("Options", gapLine, testLine, h("small", null, "Each p-value is a test and goes into the test log."), familyBox, whereBox));
}

function groupsForm({ app, name, columns, was = {}, ...rest }) {
  const { a = was.value, b = was.group } = app.query, value = select(columns.values, columns.values.includes(a) ? a : columns.values.find((c) => c !== columns.labels[0])), group = select(columns.labels, columns.labels.includes(b) ? b : columns.labels.find((c) => c !== value.value));
  put(value, was.value);
  put(group, was.group);
  const only = input(listed(was.groups).join(", ")), pair = chain("Measured on", columns.all, listed(was.pair), { none: "Different subjects", words: (c) => `Same subjects, matched by ${c}`, then: "And by" });
  const method = select([["mean", "Averages (Welch)"], ["rank", "Typical values, by rank"]], was.method ?? "mean"), [family, familyBox] = belongs(app, was), smallest = input(was.smallest_effect ?? "", { type: "number", step: "any", min: 0 }), [where, whereBox] = whereField(was.where ? { query: was } : app);
  const shuffle = select([["", "The t distribution"], ["yes", "Shuffled groups"]], was.permutation ? "yes" : ""), person = Object.entries(app.view.tables[name].roles).find(([, role]) => role === "group")?.[0];
  const one = select([["", "Not chosen yet"], ["first", "The first"], ["last", "The last"], ["average", "Their average"]], was.one_row ?? "");
  const shuffled = field("p-value from", shuffle, "Shuffled groups are fairer below 10 rows per group."), single = person && field(`Rows with the same ${person}`, one, "They count as one. Say which row stands for them.");
  const smallestField = field("Smallest difference that matters", smallest, "Decide this before you look.");
  const ranked = () => method.value === "rank", apart = () => ranked() && !pair.chosen.length;
  const fit = () => {
    shuffled.hidden = !apart();
    if (single) single.hidden = !apart() || person === group.value || person === value.value;
    smallestField.hidden = ranked(); // it is about averages
  };
  for (const control of [method, pair.node, group, value]) control.addEventListener("change", fit);
  fit();
  return form("Test", async () => {
    const r = await app.act("compare_groups", {
      permutation: !shuffled.hidden && !!shuffle.value, one_row: (single && !single.hidden && one.value) || null,
      table: name, value: value.value, group: group.value, groups: only.value.trim() ? only.value.split(",").map((g) => g.trim()) : null,
      pair: pair.chosen.length ? pair.chosen : null, method: method.value, smallest_effect: !ranked() && smallest.value ? Number(smallest.value) : null, where: where(), family: family(),
    });
    const data = { columns: [{ key: "group", label: group.value }, { key: "n", label: "rows", num: true }, { key: "mean", label: "average", num: true }, { key: "median", num: true }, { key: "sd", label: "spread (SD)", num: true }], rows: r.groups };
    const figures = [];
    if (r.differences && r.interval) {
      const title = `${r.boxes ? "Typical" : "Average"} difference in ${value.value} within pairs`;
      figures.push({ title, data, svg: intervals(title, [{ label: "Difference", estimate: r.estimate, interval: r.interval, tip: `${num(r.estimate)}\n${range(r.interval)}` }], { label: "The dashed line means no difference." }) });
    } else if (r.boxes) {
      const title = `${value.value} by ${group.value}`;
      figures.push({ title, data, svg: boxPlot(title, r.boxes, value.value, { by: group.value }), note: "The box holds the middle half of the rows, and the line in it is the middle value. Rings are values far from the rest." });
    } else {
      const title = `Average ${value.value} by ${group.value}`;
      const drawn = r.groups.map((g) => {
        return { label: `${group.value} = ${g.group}`, estimate: g.mean, interval: g.low == null ? null : [g.low, g.high], tip: `Average ${num(g.mean)}\n${g.low == null ? "one row, no range" : `${num(g.low)} to ${num(g.high)}`}\n${num(g.n)} rows` };
      });
      const middle = drawn.reduce((sum, d) => sum + d.estimate, 0) / drawn.length;
      figures.push({ title, data, svg: intervals(title, drawn, { zero: middle, label: `Average ${value.value}. The dashed line is the mean of the groups.` }), note: "The lines are the 95% ranges of each average." });
    }
    if (r.pairs?.length && "chance" in r.pairs[0] && r.p != null) {
      const rows = r.pairs.map((p) => ({ label: `${p.first} above ${p.second}`, estimate: p.chance, interval: p.interval, low: p.interval?.[0], high: p.interval?.[1], p: p.p, tip: p.interval ? `${pct(p.chance)}\n${pct(p.interval[0])} to ${pct(p.interval[1])}` : `${pct(p.chance)}\nThe groups do not overlap` }));
      const title = "Which groups differ", share = (key) => (p) => (p[key] == null ? "" : pct(p[key]));
      figures.push({ title, data: { columns: [{ key: "label", label: "pair" }, { key: "estimate", label: "chance", num: true, render: share("estimate") }, { key: "low", num: true, render: share("low") }, { key: "high", num: true, render: share("high") }, { key: "p", label: "p (adjusted)", num: true, render: (p) => pText(p.p) }], rows }, svg: intervals(title, rows, { zero: 0.5, label: "Chance that a value of the first group is larger. At the dashed line it is one half." }), note: "The ranges allow for the number of pairs. A range across the dashed line may be chance." });
    } else if (r.pairs?.length && r.pairs[0].interval) {
      const rows = r.pairs.map((p) => ({ label: `${p.first} − ${p.second}`, estimate: p.difference, interval: p.interval, low: p.interval[0], high: p.interval[1], p: p.p, tip: `${num(p.difference)}\n${range(p.interval)}` }));
      const title = "Which groups differ";
      figures.push({ title, data: { columns: [{ key: "label", label: "pair" }, { key: "estimate", label: "difference", num: true }, { key: "low", num: true }, { key: "high", num: true }, { key: "p", label: "p (adjusted)", num: true, render: (p) => pText(p.p) }], rows }, svg: intervals(title, rows, { label: `Difference in ${value.value}. A range across the dashed line may be chance.` }) });
    }
    answer({ app, name, ...rest }, r, figures);
  }, field("Number", value), field("Between groups in", group), fold("Options",
    field("Only these groups", only, "Separate with commas."), pair.node, field("Compare", method),
    shuffled, single, smallestField, familyBox, whereBox));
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
    const r = await app.act("compare_visits", { table: name, outcome: outcome.value, patient: patient.value, arm: arm.value, visit: visit.value, main_visit: main.value || null, reference: reference.value || null, baseline: baseline.value || null, factors: factors.chosen.length ? factors.chosen : null, where: where(), family: family() });
    const [treated, base] = r.arms, title = `Difference in ${outcome.value} at each visit`, along = `${outcome.value} over the visits`;
    const at = (a, v) => r.averages.find((one) => one.arm === a && one.visit === v), tones = ["--c1", "--c2"];
    const rows = r.visits.map((v) => ({ ...v, low: v.interval[0], high: v.interval[1], treated: at(treated, v.visit).estimate, base: at(base, v.visit).estimate, n: v.patients.join(" and ") }));
    const data = { columns: [{ key: "visit", label: visit.value }, { key: "treated", label: `${arm.value} = ${treated}`, num: true }, { key: "base", label: `${arm.value} = ${base}`, num: true }, { key: "estimate", label: "difference", num: true }, { key: "low", label: "95% low", num: true }, { key: "high", label: "95% high", num: true }, { key: "se", label: "std. error", num: true }, { key: "n", label: "patients" }], rows };
    const names = r.visits.map((v) => v.visit), points = (a, keys) => names.map((v, i) => [i, ...keys(at(a, v))]);
    answer({ app, name, ...rest }, r, [
      { title, data, svg: intervals(title, r.visits.map((v) => ({ label: `${visit.value} = ${v.visit}`, estimate: v.estimate, interval: v.interval, tip: `${num(v.estimate)}\n${range(v.interval)}\n${v.patients.join(" and ")} patients` })), { label: `'${treated}' minus '${base}'. The dashed line means no difference.` }), note: `The p-value is that of ${visit.value} = ${r.main_visit}. The ranges of the other visits are not adjusted for looking at several.` },
      { title: along, legend: legendOf(r.arms.map((a, i) => [`${arm.value} = ${a}`, tones[i]])), svg: timeline(along, { times: names, lines: r.arms.map((a, i) => ({ name: a, tone: tones[i], dashed: i === 1, points: points(a, (one) => [one.estimate]) })), bands: r.arms.map((a, i) => ({ name: a, tone: tones[i], points: points(a, (one) => one.interval) })) }, { x: visit.value, y: `Average ${outcome.value}` }),
        data: { columns: [{ key: "visit", label: visit.value }, { key: "arm", label: arm.value }, { key: "patients", num: true }, { key: "estimate", label: "average", num: true }, { key: "low", label: "95% low", num: true }, { key: "high", label: "95% high", num: true }], rows: r.averages.map((a) => ({ ...a, low: a.interval[0], high: a.interval[1] })) }, note: "Averages of the model, also for patients who missed a visit. The bands are 95% ranges." },
    ]);
  }, field("Number", outcome), field("Measured on", patient, "One row for each patient and visit."), field("Between the two groups in", arm), field("Visit", visit), field("Number before the treatment", baseline, "If there is one, the answer gets more exact."), fold("Options", field("Compare with", reference), field("The visit that counts", main, "Decide this before you look."), factors, familyBox, whereBox)), { ready });
}

function relateForm({ app, name, columns, was = {}, ...rest }) {
  const has = (c) => columns.all.includes(c);
  const first = select(columns.all, has(app.query.a) ? app.query.a : columns.labels[0]), second = select(columns.all, has(app.query.b) ? app.query.b : columns.labels[1]);
  put(first, was.first);
  put(second, was.second);
  const method = select([["pearson", "Straight line (Pearson)"], ["spearman", "Steady rise or fall (Spearman)"], ["kendall", "Steady rise or fall, few rows (Kendall)"]], was.method ?? "pearson"), [family, familyBox] = belongs(app, was);
  const kind = select([["auto", "Decide from the types"], ["numbers", "Two numbers"], ["labels", "Two sets of labels"]], { relate_numbers: "numbers", relate_categories: "labels" }[was.test] ?? "auto"), [where, whereBox] = whereField(was.where ? { query: was } : app);
  return form("Test", async () => {
    const numeric = kind.value === "numbers" || (kind.value === "auto" && columns.numbers.includes(first.value) && columns.numbers.includes(second.value));
    const shared = { table: name, first: first.value, second: second.value, where: where(), family: family() };
    if (numeric) return answer({ app, name, ...rest }, await app.act("relate_numbers", { ...shared, method: method.value }), []);
    const r = await app.act("relate_categories", shared);
    const { rows, columns: labels, counts, standardized_residuals: residuals } = r.table;
    const data = { columns: [{ key: "row", label: first.value }, ...labels.map((label, i) => ({ key: `c${i}`, label, num: true })), { key: "total", label: "rows", num: true }], rows: rows.map((row, i) => ({ row, i, total: counts[i].reduce((a, b) => a + b, 0), ...Object.fromEntries(labels.map((_, j) => [`c${j}`, counts[i][j]])) })) };
    const shares = data.columns.map((c, j) => (/^c\d/.test(c.key) ? { ...c, render: (row) => [`${pct(row[c.key] / row.total)} `, h("i", null, `(${num(row[c.key])})`), Math.abs(residuals[row.i][j - 1]) > 2 && (residuals[row.i][j - 1] > 0 ? " ▲" : " ▼")] } : c));
    const part = `Shares within each ${first.value}`, share = (v, total) => (total ? pct(v / total) : "");
    r.more = [{ title: part, columns: data.columns, rows: data.rows.map((row) => Object.fromEntries(Object.entries(row).map(([k, v]) => [k, /^c\d/.test(k) ? share(v, row.total) : v]))) }];
    return answer({ app, name, ...rest }, r, [], data, section(`${second.value} within each ${first.value}`, button("Copy", () => copyTable(data.columns, data.rows), "text"), table(shares, data.rows),
      h("p", null, h("small", null, "Shares add up to 100% across a row. ▲ and ▼ mark cells clearly higher or lower than if the two had nothing to do with each other."))));
  }, field("First", first), field("Second", second), fold("Options", field("Treat them as", kind), field("For two numbers, look for", method), familyBox, whereBox));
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
    const total = r.how === "sum", word = total ? "total" : "average";
    const [a, b] = total ? ["from_rows", "from_average"] : ["mix", "rate"], [aWords, bWords] = total ? ["from more or fewer rows", "from a different average"] : ["from its share of rows", "from its own average"];
    const top = r.segments.slice(0, 15).map((g) => ({ label: `${g.segment}: ${g.value}`, value: g.contribution, tip: `${num(g.contribution)}\n${aWords}: ${num(g[a])}\n${bWords}: ${num(g[b])}\n${num(g.rows_before)} → ${num(g.rows_after)} rows` }));
    const title = `What moved the ${word} of ${r.value}`;
    const data = { columns: [{ key: "segment", label: "column" }, { key: "value" }, { key: "contribution", label: "change", num: true }, { key: a, label: aWords, num: true }, { key: b, label: bWords, num: true }, { key: "rows_before", num: true, label: "rows before" }, { key: "rows_after", num: true, label: "rows after" }], rows: r.segments };
    const side = (s) => `${num(total ? s.sum : s.mean)} (${plural(s.rows, "row")} where ${s.filter})`;
    const periods = [["Before", side(r.before)], ["After", side(r.after)], ["Change", num(r.estimate)], r.interval && ["95% range", range(r.interval)], r.parts && ["Because of the number of rows", num(r.parts.from_rows)], r.parts && ["Because of the average", num(r.parts.from_average)]];
    const text = `${r.sentence} Before: ${side(r.before)}. After: ${side(r.after)}.`;
    aged(holder);
    holder.replaceChildren(
      section("Answer", null, h("p", { class: "lead" }, r.sentence), facts(periods), list(r.warnings)),
      section(title, null, chart({ title, svg: bars(title, top), data, note: "Within one column, the parts add up to the whole change.", keep: (extra) => app.keep({ from: r, title, table: name, text, scope: r.scope.note, notes: r.warnings, ...extra }) })));
    tell(r.sentence);
    log();
  }, field("Explain", how), field("Of", value), months, own, segments), { ready });
}

function regressionForm({ app, name, columns, was = {}, ...rest }) {
  const outcome = select([...new Set([...columns.labels, ...columns.values])], columns.labels[0] ?? columns.values[0]);
  put(outcome, was.outcome);
  const [family, familyBox] = belongs(app, was);
  const factors = columnPicker("Factors", [...new Set([...columns.labels, ...listed(was.factors)])], listed(was.factors)), bases = h("div", { class: "form" }), base = new Map(), cluster = chain("Rows that are alike", columns.all, listed(was.cluster), { none: "Every row stands alone", words: (c) => `Rows with the same ${c} are alike`, then: "And the same" }), [where, whereBox] = whereField(was.where ? { query: was } : app);
  without(factors, outcome);
  const kinds = app.act("kinds", { table: name }).catch(() => ({}));
  /** One choice for each factor with labels: the label that the others are compared with. */
  const offer = async () => {
    const known = await kinds, labels = () => factors.chosen.filter((f) => known[f] === "text");
    for (const f of labels()) if (!base.has(f)) {
      const box = select([["", "Placebo, control or the most common"]], "");
      put(box, was.references?.[f]);
      base.set(f, { box, node: field(`Compare ${f} with`, box) });
      app.act("column_values", { table: name, column: f }).then((r) => box.append(...r.values.slice(0, 30).filter((v) => String(v.value) !== was.references?.[f]).map((v) => h("option", { value: v.value }, v.value)))).catch(() => {});
    }
    bases.replaceChildren(...labels().map((f) => base.get(f).node));
  };
  factors.addEventListener("change", offer);
  outcome.addEventListener("change", offer);
  return Object.assign(form("Estimate", async () => {
    const r = await app.act("regression", { table: name, outcome: outcome.value, factors: factors.chosen, cluster: cluster.chosen.length ? cluster.chosen : null, references: Object.fromEntries(factors.chosen.filter((f) => base.get(f)?.box.value).map((f) => [f, base.get(f).box.value])), where: where(), family: family() });
    const ratio = (v) => (v >= 0.001 && v < 1000 ? v.toPrecision(3) : num(v, 3)); // 0.940, not 0.94 beside 0.951
    const terms = r.terms.filter((t) => t.term !== "(intercept)");
    const data = { columns: [{ key: "term" }, { key: "estimate", label: r.positive != null ? "estimate (log-odds)" : "estimate", num: true }, { key: "low", label: "95% low", num: true }, { key: "high", label: "95% high", num: true }, { key: "se", label: "std. error", num: true }, { key: "p", num: true, render: (t) => pText(t.p) }, ...(r.positive != null ? [{ key: "odds_ratio", label: "odds ratio (95% range)" }] : [])], rows: r.terms.map((t) => ({ ...t, low: t.interval[0], high: t.interval[1], odds_ratio: r.positive == null || t.term === "(intercept)" ? "" : `${ratio(t.odds_ratio)} (${t.odds_interval.map(ratio).join(" to ")})` })) };
    const effects = r.marginal_effects?.map((m) => ({ label: m.term, value: m.average_change_in_probability }));
    answer({ app, name, ...rest }, r, [
      { title: `Factors that go with ${outcome.value}`, tableFirst: true, data, svg: intervals("Factors", terms.map((t) => ({ label: t.term, estimate: t.estimate, interval: t.interval, tip: `${num(t.estimate)}\n${range(t.interval)}\np ${pText(t.p)}` })), { label: r.estimand }) },
      effects && { title: `Average change in the chance of "${r.positive}"`, svg: bars("Average change in chance", effects, { format: (v) => `${(100 * v).toFixed(1)} pts` }), data: { columns: [{ key: "label", label: "factor" }, { key: "value", label: "change", num: true }], rows: effects }, note: "Percentage points, for one more unit or compared with the reference label." },
      r.residuals && { title: "Is a straight line a fair description?", svg: scatterPlot("Errors against predictions", r.residuals.predicted.map((x, i) => ({ x, y: r.residuals.residual[i] })), { x: "Predicted", y: "Actual minus predicted" }, { zero: true }), data: { columns: [{ key: "predicted", num: true }, { key: "residual", num: true }], rows: r.residuals.predicted.map((predicted, i) => ({ predicted, residual: r.residuals.residual[i] })) }, note: "A curve or a funnel here means the line misses something." },
    ].filter(Boolean));
  }, field("Outcome", outcome), factors, bases, fold("Options", cluster.node, familyBox, whereBox)), { ready: was.test && offer() });
}

/** The shared layout of every test: the answer first, then what to check, the charts, and the method folded away. */
function answer({ app, name, holder, log }, r, figures, data = figures[0]?.data, ...more) {
  const failed = r.checks.filter((c) => !c.ok);
  const p = r.p != null && `p ${r.p < 0.0001 ? "" : "= "}${pText(r.p)}`;
  const method = `${r.method}. ${r.estimate != null ? `Estimate ${num(r.estimate)}${r.interval ? ` (95% range ${range(r.interval)})` : ""}. ` : ""}${r.statistic != null ? `Statistic ${num(r.statistic)}${r.df != null ? `, df ${[r.df].flat().map((d) => num(d)).join(", ")}` : ""}${p ? `, ${p}` : ""}. ` : ""}${num(r.n.used)} rows used${r.n.pairs ? ` in ${num(r.n.pairs)} pairs` : ""}, ${num(r.n.excluded)} left out for missing values${r.n.not_chosen ? `, ${num(r.n.not_chosen)} in groups you did not choose` : ""}.`;
  const size = r.effect?.value != null && `${r.effect.name} ${num(r.effect.value, 3)}${r.effect.interval ? ` (95% range ${range(r.effect.interval)})` : ""}. `, notes = failed.map((c) => c.detail);
  const drawing = (f) => picture(f.svg, null, { wide: 640, tips: true }), shared = { from: r, table: name, scope: r.scope.note, method: `${method} ${size || ""}`.trim(), notes, code: r.code };
  // The whole answer goes along. A cloud of points is only a picture there: its numbers are as many as the rows.
  const parts = [...(r.more ?? []), ...figures.slice(1).map((f) => ({ title: f.title, note: f.note, image: drawing(f), ...(f.data.rows.length <= 200 ? f.data : {}) }))];
  const keep = () => app.keep({ ...shared, title: r.question, text: [r.sentence, r.verdict].filter(Boolean).join(" "), ...(figures[0] ? { image: drawing(figures[0]), note: figures[0].note } : {}), ...(data ?? {}), ...(parts.length ? { more: parts } : {}) });
  for (const f of figures) f.keep = (extra) => app.keep({ ...shared, title: f.title, text: r.question, ...extra });
  aged(holder);
  holder.replaceChildren(
    section(r.question, button("Add to report", keep), h("p", { class: "lead" }, r.sentence), r.verdict && h("p", null, h("b", null, r.verdict)), compared(r),
      facts([r.effect?.value != null && [r.effect.name, `${num(r.effect.value, 3)}${r.effect.interval ? ` (${range(r.effect.interval)})` : ""}`],
        r.r_squared != null && ["R² (variation explained)", num(r.r_squared, 3)], ["Rows", r.scope.note]]),
      failed.length > 0 && notice("warn", "Check before you rely on it:", list(failed.map((c) => `${c.check}: ${c.detail}`)))),
    ...figures.map((f) => section(f.title, null, chart(f))), ...more,
    fold("Method, checks and code", h("p", null, method), h("p", null, `What is estimated: ${r.estimand}`), list(r.checks.map((c) => `${c.ok ? "OK" : "Look"}: ${c.check}. ${c.detail}`)), r.quantile_plot && quantiles(r.quantile_plot), h("pre", null, r.code), h("p", null, button("Copy code", () => copyText(r.code), "text"))));
  tell([r.sentence, r.verdict].filter(Boolean).join(" "));
  log();
}
const quantiles = (q) => chart({ title: "Are the values roughly bell-shaped?", svg: scatterPlot("Normal quantile plot", q.expected.map((x, i) => ({ x, y: q.observed[i] })), { x: "Expected if bell-shaped", y: "Observed" }, { diagonal: true }), data: { columns: [{ key: "expected", num: true }, { key: "observed", num: true }], rows: q.expected.map((expected, i) => ({ expected, observed: q.observed[i] })) }, note: "Points near the dashed line mean yes. With many rows this matters little for averages." });
