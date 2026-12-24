// Visualize: charts, statistics in plain words, kept results and a one-file report.
import { button, card, checks, chip, copyTable, del, empty, facts, field, form, get, h, input, note, num, pText, pct, plural, put, range, save, select, table, toast, url, when, picker } from "./core.js";
import { bars, chart, intervals, legendOf, line, scatterPlot } from "./charts.js";

const TABS = [["explore", "Explore"], ["statistics", "Statistics"], ["views", "Saved views"], ["report", "Report"]];
const NUMBERS = new Set(["integer", "number", "amount"]);
const DATES = new Set(["date", "date_dmy", "date_mdy", "datetime"]);

export async function visualizePage(app, tab) {
  const names = Object.keys(app.view.tables);
  tab ||= "explore";
  const base = { title: { explore: "Explore", statistics: "Statistics", views: "Saved views", report: "Report" }[tab], tabs: TABS, tab };
  if (tab === "views" || tab === "report") {
    const findings = await get(`${app.home()}/findings`);
    return { ...base, subtitle: plural(findings.length, "kept result"), body: tab === "views" ? viewsTab(app, findings) : reportTab(app, findings) };
  }
  if (!names.length) return { ...base, subtitle: "Nothing to show yet", body: empty("Add a data file first", "Then you can chart and test it here.", h("a", { class: "button main", href: app.address("data") }, "Go to Data")) };
  const name = names.includes(app.query.table) ? app.query.table : names[0];
  const info = app.view.tables[name];
  const columns = {
    all: [...Object.keys(info.types), ...info.derived],
    numbers: [...Object.keys(info.types).filter((c) => NUMBERS.has(info.types[c])), ...info.derived],
    values: [...Object.keys(info.types).filter((c) => NUMBERS.has(info.types[c]) || info.types[c] === "boolean"), ...info.derived],
    dates: Object.keys(info.types).filter((c) => DATES.has(info.types[c])),
    labels: [...Object.keys(info.types).filter((c) => !DATES.has(info.types[c]) && info.types[c] !== "text" && info.roles[c] !== "id"), ...info.derived],
  };
  return {
    ...base,
    subtitle: `${name} · ${app.view.split?.table === name ? "test rows are left out" : plural(info.rows, "row")}`,
    actions: names.length > 1 && picker("Table", names, name, (n) => app.go("visualize", tab, { ...app.query, table: n })),
    body: tab === "explore" ? exploreTab(app, name, columns) : statisticsTab(app, name, columns),
  };
}

const whereField = () => {
  const box = input("", { class: "mono", placeholder: 'country == "NO" and age > 18' });
  return [box, field("Only rows where (optional)", box)];
};

// ---- explore

function exploreTab(app, name, columns) {
  const holder = h("div", { class: "stack" }, empty("Choose what to show", "Pick a summary or two columns on the right, then press Show."));
  const options = h("div");
  const kinds = { summary: summaryForm, scatter: scatterForm };
  const show = (kind) => options.replaceChildren(kinds[kind](app, name, columns, holder));
  show("summary");
  return h("div", { class: "cols" }, holder, card("Chart and method",
    h("div", { class: "form" }, field("Show", select([["summary", "Summary by group or over time"], ["scatter", "Two numbers against each other"]], "summary", show)), options)));
}

const HOW = { rows: "Number of rows", sum: "Total", mean: "Average", median: "Median", min: "Lowest", max: "Highest", unique: "Different values" };
function summaryForm(app, name, columns, holder) {
  const groups = [...columns.labels, ...columns.dates.flatMap((d) => ["month", "week", "day", "quarter", "year"].map((p) => `${d}:${p}`))];
  const by = select(groups.map((g) => [g, g.replace(/:(\w+)$/, " by $1")]), groups[0]);
  const then = select([["", "None"], ...groups.map((g) => [g, g.replace(/:(\w+)$/, " by $1")])], "");
  const how = select(Object.entries(HOW), "rows"), value = select(columns.values, columns.values[0]);
  const [where, whereBox] = whereField();
  return form("Show", async () => {
    const plain = how.value === "rows";
    const r = await app.act("summarize", { table: name, by: [by.value, then.value].filter(Boolean), how: how.value, value: plain ? null : value.value, where: where.value.trim() || null });
    const measure = plain ? "Number of rows" : `${HOW[how.value]} of ${value.value}`;
    const title = `${measure} by ${r.by.map((b) => b.replace(/:(\w+)$/, " ($1)")).join(" and ")}`;
    const rows = r.rows.map((row) => ({ label: r.by.map((b) => row[b] === true ? "yes" : row[b] === false ? "no" : row[b] ?? "(missing)").join(" · "), value: row[r.measure], tip: `${num(row[r.measure])}${plain ? "" : `\n${num(row.rows)} rows`}` }));
    const data = { columns: r.columns.map((key) => ({ key, num: typeof r.rows[0]?.[key] === "number" })), rows: r.rows };
    const shown = rows.slice(0, 30);
    const svg = r.ordered_by_time && r.by.length === 1 ? line(title, rows, { x: r.by[0].split(":")[0], y: measure }) : bars(title, shown);
    const notes = [r.groups > 30 && !r.ordered_by_time ? `The chart shows the first 30 of ${num(r.groups)} groups.` : null, r.groups > r.rows.length ? `The table shows ${r.rows.length} of ${num(r.groups)} groups.` : null].filter(Boolean).join(" ");
    holder.replaceChildren(
      card(null, facts([["Rows used", r.scope.note], [`${measure}, all rows`, num(r.overall)]])),
      card(title, chart({ title, svg, data, note: notes, keep: (extra) => app.keep({ title, text: `Over all rows: ${num(r.overall)}. ${notes}`, scope: r.scope.note, ...extra }) })));
  }, field("For each", by), field("And each", then), field("Show the", how), field("Of column", value, "Not used for the number of rows."), whereBox);
}

function scatterForm(app, name, columns, holder) {
  const x = select(columns.numbers, columns.numbers[0]), y = select(columns.numbers, columns.numbers[1] ?? columns.numbers[0]);
  const tint = select([["", "None"], ...columns.labels], ""), [where, whereBox] = whereField();
  return form("Show", async () => {
    const r = await app.act("scatter", { table: name, x: x.value, y: y.value, color: tint.value || null, where: where.value.trim() || null });
    const title = `${r.y} against ${r.x}`;
    const counts = new Map();
    for (const p of r.points) if (r.color) counts.set(String(p[r.color]), (counts.get(String(p[r.color])) ?? 0) + 1);
    // The three largest groups get their own colour; the rest share grey, so colours stay easy to tell apart.
    const top = [...counts].sort((a, b) => b[1] - a[1]).slice(0, 3).map(([v]) => v).sort();
    const tones = ["--c1", "--c2", "--c3"];
    const toneOf = (v) => tones[top.indexOf(v)] ?? "--c-rest";
    const legend = r.color ? legendOf([...top.map((v, i) => [v === "null" ? "(missing)" : v, tones[i]]), ...(counts.size > 3 ? [["All others", "--c-rest"]] : [])]) : null;
    const points = r.points.map((p) => ({ x: p[r.x], y: p[r.y], tone: r.color ? toneOf(String(p[r.color])) : "--c2", tip: `${r.x}: ${num(p[r.x])}\n${r.y}: ${num(p[r.y])}${r.color ? `\n${r.color}: ${p[r.color] ?? "(missing)"}` : ""}` }));
    holder.replaceChildren(
      card(null, facts([["Rows used", r.scope.note], ["Drawn", r.note]])),
      card(title, chart({ title, legend, svg: scatterPlot(title, points, { x: r.x, y: r.y }), data: { columns: [...new Set([r.x, r.y, r.color])].filter(Boolean).map((key) => ({ key, num: key !== r.color })), rows: r.points.slice(0, 500) },
        note: `Each point is one row. ${r.points.length > 500 ? "The table view shows the first 500 points. " : ""}A pattern here does not show that one causes the other.`,
        keep: (extra) => app.keep({ title, text: r.note, scope: r.scope.note, image: extra.image }) }),
      h("p", null, h("a", { href: app.address("visualize", "statistics", { table: name, q: "relate", a: r.x, b: r.y }) }, "Test whether they go together"))));
  }, field("Across", x), field("Up", y), field("Colour by", tint), whereBox);
}

// ---- statistics

const QUESTIONS = {
  groups: ["Is the difference real?", groupsForm],
  relate: ["Do two things go together?", relateForm],
  change: ["Why did a number change?", changeForm],
  regression: ["What goes with an outcome, all else equal?", regressionForm],
  log: ["Which tests did I run?", logForm],
};

function statisticsTab(app, name, columns) {
  const q = QUESTIONS[app.query.q] ? app.query.q : "groups";
  const holder = h("div", { class: "stack" }, empty(QUESTIONS[q][0], "Fill in the form. The answer comes first in plain words, with the size of the effect and the checks behind it."));
  return h("div", { class: "cols" }, holder, card("Question", h("div", { class: "form" },
    field("I want to know", select(Object.entries(QUESTIONS).map(([k, [text]]) => [k, text]), q, (next) => app.go("visualize", "statistics", { table: name, q: next }))),
    QUESTIONS[q][1](app, name, columns, holder))));
}

function groupsForm(app, name, columns, holder) {
  const value = select(columns.values, columns.values[0]), group = select(columns.labels, columns.labels.find((c) => c !== value.value));
  const only = input(""), pair = select([["", "No, different subjects"], ...columns.all.map((c) => [c, `Yes, matched by ${c}`])], "");
  const method = select([["mean", "Averages (Welch)"], ["rank", "Typical values, by rank"]], "mean");
  const smallest = input("", { type: "number", step: "any", min: 0 }), [where, whereBox] = whereField();
  return form("Test", async () => {
    const r = await app.act("compare_groups", {
      table: name, value: value.value, group: group.value, groups: only.value.trim() ? only.value.split(",").map((g) => g.trim()) : null,
      pair: pair.value || null, method: method.value, smallest_effect: smallest.value ? Number(smallest.value) : null, where: where.value.trim() || null,
    });
    const drawn = r.groups.map((g) => {
      const margin = (1.96 * g.sd) / Math.sqrt(g.n);
      return { label: g.group, estimate: g.mean, interval: [g.mean - margin, g.mean + margin], tip: `Average ${num(g.mean)}\nabout ${num(g.mean - margin)} to ${num(g.mean + margin)}\n${num(g.n)} rows` };
    });
    const groupsTable = { columns: [{ key: "group" }, { key: "n", label: "rows", num: true }, { key: "mean", label: "average", num: true }, { key: "median", num: true }, { key: "sd", label: "spread (SD)", num: true }], rows: r.groups };
    const title = `Average ${value.value} by ${group.value}`;
    const pairsRows = r.pairs?.map((p) => ({ label: `${p.first} − ${p.second}`, estimate: p.difference, interval: p.interval, p: p.p, tip: `${num(p.difference)}\n${range(p.interval)}` }));
    answer(app, holder, r, groupsTable,
      card(title, chart({ title, data: groupsTable, svg: groupAxis(title, drawn, value.value), note: "The lines are approximate 95% ranges for each average." })),
      pairsRows && card("Which groups differ", chart({ title: "Differences between groups", data: { columns: [{ key: "label", label: "pair" }, { key: "estimate", label: "difference", num: true }, { key: "low", num: true }, { key: "high", num: true }, { key: "p", label: "p (adjusted)", num: true }], rows: pairsRows.map((p) => ({ ...p, low: p.interval[0], high: p.interval[1] })) }, svg: intervals("Differences between groups", pairsRows, { label: `Difference in ${value.value}. A range that crosses the dashed line may be chance.` }) })));
  }, field("Number to compare", value), field("Between groups in", group), field("Only these groups (optional)", only, "Separate with commas."),
  field("Same subjects measured twice?", pair), field("Compare", method),
  field("Smallest difference that matters (optional)", smallest, "Decide this before you look. The answer then says whether the difference is large enough."), whereBox);
}
// Group averages need no "zero" line, so the dashed line sits at the overall average of the groups.
const groupAxis = (title, rows, label) => intervals(title, rows, { zero: rows.reduce((sum, r) => sum + r.estimate, 0) / rows.length, label: `Average ${label}. The dashed line is the mean of the groups.` });

function relateForm(app, name, columns, holder) {
  const has = (c) => columns.all.includes(c);
  const first = select(columns.all, has(app.query.a) ? app.query.a : columns.labels[0]), second = select(columns.all, has(app.query.b) ? app.query.b : columns.labels[1]);
  const method = select([["pearson", "Straight line (Pearson)"], ["spearman", "Steady rise or fall (Spearman)"], ["kendall", "Steady rise or fall, small samples (Kendall)"]], "pearson");
  const kind = select([["auto", "Decide from the column types"], ["numbers", "Two numbers"], ["labels", "Two sets of labels"]], "auto");
  const [where, whereBox] = whereField();
  return form("Test", async () => {
    const numeric = kind.value === "numbers" || (kind.value === "auto" && columns.numbers.includes(first.value) && columns.numbers.includes(second.value));
    const shared = { table: name, first: first.value, second: second.value, where: where.value.trim() || null };
    if (numeric) return answer(app, holder, await app.act("relate_numbers", { ...shared, method: method.value }));
    const r = await app.act("relate_categories", shared);
    const { rows, columns: labels, counts, standardized_residuals: residuals } = r.table;
    const data = { columns: [{ key: "row", label: first.value }, ...labels.map((l, i) => ({ key: `c${i}`, label: l, num: true })), { key: "total", label: "rows", num: true }], rows: rows.map((label, i) => {
      const total = counts[i].reduce((a, b) => a + b, 0);
      return { row: label, total, ...Object.fromEntries(labels.map((_, j) => [`c${j}`, counts[i][j]])) };
    }) };
    const shares = table(data.columns.map((c, j) => (c.key.startsWith("c") && c.num ? { ...c, render: (row, i) => h("span", null, `${pct(counts[i][j - 1] / row.total)} `, h("i", null, `(${num(counts[i][j - 1])})`), Math.abs(residuals[i][j - 1]) > 2 && ` ${residuals[i][j - 1] > 0 ? "▲" : "▼"}`) } : c)), data.rows);
    answer(app, holder, r, data, card([`${second.value} within each ${first.value}`, button("Copy counts", () => copyTable(data.columns, data.rows), "plain")], shares,
      h("p", { class: "soft small" }, "Shares add up to 100% across a row. ▲ and ▼ mark cells clearly higher or lower than if the two had nothing to do with each other.")));
  }, field("First column", first), field("Second column", second), field("Treat them as", kind), field("For two numbers, look for", method), whereBox);
}

function changeForm(app, name, columns, holder) {
  const value = select(columns.values, columns.values[0]), before = input("", { class: "mono", required: true }), after = input("", { class: "mono", required: true });
  const date = columns.dates[0];
  if (date) {
    before.placeholder = `month(${date}) == 1`;
    after.placeholder = `month(${date}) == 2`;
  } else before.placeholder = after.placeholder = 'period == "2024"';
  const segments = checks("Look inside", columns.labels.filter((c) => c !== value.value), columns.labels.filter((c) => c !== value.value).slice(0, 2), "The change is split over the values of each column.");
  return form("Explain", async () => {
    if (!segments.chosen.length) throw new Error("Tick at least one column to look inside.");
    const r = await app.act("explain_change", { table: name, value: value.value, before: before.value, after: after.value, segments: segments.chosen });
    const top = r.segments.slice(0, 15).map((g) => ({ label: `${g.segment}: ${g.value}`, value: g.contribution, tip: `Adds ${num(g.contribution)}\nits own average changed: ${num(g.rate)}\nits share of rows changed: ${num(g.mix)}\n${num(g.rows_before)} → ${num(g.rows_after)} rows` }));
    const title = `What moved the average of ${r.value}`;
    const data = { columns: [{ key: "segment", label: "column" }, { key: "value" }, { key: "contribution", num: true }, { key: "rate", label: "from its own average", num: true }, { key: "mix", label: "from its share of rows", num: true }, { key: "mean_before", label: "average before", num: true }, { key: "mean_after", label: "average after", num: true }, { key: "rows_before", num: true, label: "rows before" }, { key: "rows_after", num: true, label: "rows after" }], rows: r.segments };
    holder.replaceChildren(
      card("Answer", h("p", { class: "lead" }, r.sentence), h("hr"), facts([["Before", `${num(r.before.mean)} (${num(r.before.rows)} rows)`], ["After", `${num(r.after.mean)} (${num(r.after.rows)} rows)`], ["Change", num(r.estimate)], ["95% range", range(r.interval)], ["Rows used", r.scope.note]])),
      note("warn", "Read with care", h("ul", null, r.warnings.map((w) => h("li", null, w)))),
      card(title, chart({ title, svg: bars(title, top), data, note: "Within one column, the parts add up to the whole change.", keep: (extra) => app.keep({ title, text: r.sentence, scope: r.scope.note, notes: r.warnings, ...extra }) })));
  }, field("Average of", value), field("Before: rows where", before), field("After: rows where", after), segments);
}

function regressionForm(app, name, columns, holder) {
  const outcome = select(columns.labels, columns.labels.find((c) => app.view.tables[name].roles[c] === "target") ?? columns.values[0]);
  const factors = checks("Factors", columns.labels, []), cluster = select([["", "Rows are independent"], ...columns.all.map((c) => [c, `Rows with the same ${c} are alike`])], "");
  const [where, whereBox] = whereField();
  return form("Estimate", async () => {
    const r = await app.act("regression", { table: name, outcome: outcome.value, factors: factors.chosen.filter((f) => f !== outcome.value), cluster: cluster.value || null, where: where.value.trim() || null });
    const logistic = r.positive != null, terms = r.terms.filter((t) => t.term !== "(intercept)");
    const data = { columns: [{ key: "term" }, { key: "estimate", num: true }, { key: "se", label: "std. error", num: true }, { key: "low", label: "95% low", num: true }, { key: "high", label: "95% high", num: true }, { key: "p", num: true, render: (t) => pText(t.p) }, ...(logistic ? [{ key: "odds_ratio", label: "odds ratio", num: true }] : [])], rows: r.terms.map((t) => ({ ...t, low: t.interval[0], high: t.interval[1] })) };
    const title = `Factors that go with ${outcome.value}`;
    const effects = r.marginal_effects?.map((m) => ({ label: m.term, value: m.average_change_in_probability }));
    answer(app, holder, r, data,
      card(title, chart({ title, tableFirst: true, data, svg: intervals(title, terms.map((t) => ({ label: t.term, estimate: t.estimate, interval: t.interval, tip: `${num(t.estimate)}\n${range(t.interval)}\np ${pText(t.p)}` })), { label: r.estimand }) }),
        Object.keys(r.references).length > 0 && h("p", { class: "soft small" }, `Compared with: ${Object.entries(r.references).map(([f, v]) => `${f} = ${v}`).join(", ")}.`)),
      effects && card(`Average change in the chance of "${r.positive}"`, chart({ title: "Average change in chance", svg: bars("Average change in chance", effects, { format: (v) => `${(100 * v).toFixed(1)} pts` }), data: { columns: [{ key: "label", label: "factor" }, { key: "value", label: "change", num: true }], rows: effects }, note: "Percentage points, for one more unit or compared with the reference label." })),
      r.residuals && card("Is a straight line a fair description?", chart({ title: "Errors against predictions", svg: scatterPlot("Errors against predictions", r.residuals.predicted.map((x, i) => ({ x, y: r.residuals.residual[i] })), { x: "Predicted", y: "Actual minus predicted" }, { zero: true }), data: { columns: [{ key: "predicted", num: true }, { key: "residual", num: true }], rows: r.residuals.predicted.map((predicted, i) => ({ predicted, residual: r.residuals.residual[i] })) }, note: "A curve or a funnel here means the line misses something." })));
  }, field("Outcome", outcome), factors, field("Dependence", cluster), whereBox);
}

function logForm(app, name, columns, holder) {
  app.act("test_log", {}).then((entries) => {
    const shown = [{ key: "number", label: "#", num: true }, { key: "time", label: "When", render: (e) => when(e.time) }, { key: "table", label: "Table" }, { key: "method", label: "Method", wrap: true }, { key: "variables", label: "Columns", wrap: true, render: (e) => Object.entries(e.variables).map(([k, v]) => `${k}: ${v}`).join(", ") }, { key: "p", label: "p", num: true, render: (e) => pText(e.p) }, { key: "p_holm", label: "p, adjusted", num: true, render: (e) => pText(e.p_holm) }];
    const rows = entries.map((e) => ({ ...e, variables: e.variables }));
    holder.replaceChildren(entries.length ? card([plural(entries.length, "test"), button("Copy", () => copyTable(shown, rows.map((e) => ({ ...e, variables: Object.values(e.variables).join(", ") }))), "plain")], table(shown, rows),
      h("p", { class: "soft small" }, "The adjusted p-value (Holm) accounts for the number of tests. Use it when you went looking for anything unusual.")) : empty("No tests yet", "Every test you run is listed here, so a report can say how many were tried."));
  });
  return h("p", { class: "soft small" }, "About 1 in 20 tests looks unusual by chance alone.");
}

/** The shared layout of every test result: answer, numbers, checks, details, code. */
function answer(app, holder, r, data, ...charts) {
  const failed = r.checks.filter((c) => !c.ok);
  const numbers = [
    r.estimate != null && ["Estimate", num(r.estimate)], r.interval && ["95% range", range(r.interval)],
    r.effect?.value != null && [r.effect.name, `${num(r.effect.value, 3)}${r.effect.interval ? ` (${range(r.effect.interval)})` : ""}`],
    r.r_squared != null && ["R² (variation explained)", num(r.r_squared, 3)], r.p != null && ["p-value", pText(r.p)],
    ["Rows used", `${num(r.n.used)} of ${num(r.n.supplied)}`], ["Which rows", r.scope.note],
  ];
  const methods = `${r.method}. ${r.statistic != null ? `Statistic ${num(r.statistic)}${r.df != null ? `, df ${[r.df].flat().map((d) => num(d)).join(", ")}` : ""}, p ${pText(r.p)}. ` : ""}${num(r.n.used)} rows used, ${num(r.n.excluded)} left out for missing values.`;
  holder.replaceChildren(...[
    card([r.question, button("Add to report", () => app.keep({ title: r.question, text: [r.sentence, r.verdict].filter(Boolean).join(" "), scope: r.scope.note, method: methods, notes: failed.map((c) => c.detail), code: r.code, ...(data ?? {}) }), "main")],
      h("p", { class: "lead" }, r.sentence), r.verdict && h("p", null, h("b", null, r.verdict)), h("hr"), facts(numbers)),
    failed.length > 0 && note("warn", "Check before you rely on it", h("ul", null, failed.map((c) => h("li", null, `${c.check}: ${c.detail}`)))),
    ...charts,
    card(null, h("details", null, h("summary", null, "Method, checks and code"), h("p", null, methods), h("p", null, h("b", null, "What is estimated: "), r.estimand),
      h("ul", null, r.checks.map((c) => h("li", null, chip(c.ok ? "OK" : "Look", c.ok ? "good" : "warn"), ` ${c.check}: ${c.detail}`))),
      r.quantile_plot && quantiles(r.quantile_plot), h("pre", null, r.code), button("Copy code", () => navigator.clipboard.writeText(r.code).then(() => toast("Code copied.")), "plain"))),
  ].filter(Boolean));
}
const quantiles = (q) => chart({ title: "Are the values roughly bell-shaped?", svg: scatterPlot("Normal quantile plot", q.expected.map((x, i) => ({ x, y: q.observed[i] })), { x: "Expected if bell-shaped", y: "Observed" }, { diagonal: true }), data: { columns: [{ key: "expected", num: true }, { key: "observed", num: true }], rows: q.expected.map((expected, i) => ({ expected, observed: q.observed[i] })) }, note: "Points near the dashed line mean yes. With many rows this matters little for averages." });

// ---- saved views and the report

const imageOf = (f) => h("img", { alt: `Chart: ${f.title}`, src: `data:image/svg+xml;charset=utf-8,${encodeURIComponent(f.image)}`, style: { width: "100%", "max-width": "640px" } });

function viewsTab(app, findings) {
  if (!findings.length) return empty("Nothing kept yet", "Press “Add to report” on a chart or a test to keep it here with its scope and method.", h("a", { class: "button main", href: app.address("visualize", "explore") }, "Make a chart"));
  return h("div", { class: "stack" }, findings.map((f) => {
    const comment = h("textarea", { rows: 2, "aria-label": `Your comment on ${f.title}` }, f.comment ?? "");
    return card([f.title, button("Remove", async () => { await del(`${app.home()}/findings/${url(f.id)}`); app.reload(); }, "plain")],
      h("p", null, f.text), h("p", { class: "soft small" }, `${f.scope} · ${when(f.created)}`), f.image && imageOf(f),
      f.rows && h("details", null, h("summary", null, "Data"), table(f.columns, f.rows)),
      field("Your comment", comment), h("div", { class: "row", style: { "margin-top": "8px" } }, button("Save comment", async () => {
        await put(`${app.home()}/findings/${url(f.id)}`, { ...f, comment: comment.value });
        toast("Comment saved.");
      })));
  }));
}

function reportTab(app, findings) {
  if (!findings.length) return viewsTab(app, findings);
  const title = input(`${app.id}: findings`), summary = h("textarea", { rows: 4 });
  return h("div", { class: "cols" }, card("What goes in", table([{ key: "title", label: "Result", wrap: true }, { key: "text", label: "Says", wrap: true }], findings), h("p", { class: "soft small" }, "Change comments or remove results under Saved views.")),
    card("Make the report", form("Save report", async () => {
      const tests = await app.act("test_log", {});
      save(new Blob([buildReport(app, title.value, summary.value, findings, tests)], { type: "text/html" }), `${title.value.replace(/[^\w -]+/g, "").trim() || "report"}.html`);
      toast("Report saved to your downloads.");
    }, field("Title", title), field("Summary", summary, "One or two sentences for people who read nothing else."),
    h("p", { class: "soft small" }, "One HTML file with charts, numbers, scope and methods. It opens in any browser, works offline and prints to PDF."))));
}

const REPORT_STYLE = "body{font:15px/1.55 system-ui,sans-serif;color:#161d2a;max-width:760px;margin:32px auto;padding:0 16px}h1{font-size:26px}h2{font-size:18px;margin-top:36px}table{border-collapse:collapse;font-size:13px}td,th{border-bottom:1px solid #d9dfe8;padding:4px 10px;text-align:left}.s{color:#536075;font-size:13px}img{max-width:100%}pre{background:#f3f5f8;padding:10px;overflow:auto;font-size:12px}section{break-inside:avoid}";
export function buildReport(app, title, summary, findings, tests) {
  const page = document.implementation.createHTMLDocument(title);
  page.documentElement.lang = "en";
  const style = page.createElement("style"); // made in the new page, where this app's content policy does not apply
  style.textContent = REPORT_STYLE;
  page.head.append(h("meta", { charset: "utf-8" }), style);
  const sources = Object.entries(app.view.tables).map(([name, t]) => ({ name, file: t.source.name, rows: t.rows, sha256: t.source.sha256.slice(0, 16) }));
  const grid = (columns, rows) => h("table", null, h("tr", null, columns.map((c) => h("th", null, c.label ?? c.key))), rows.map((r) => h("tr", null, columns.map((c) => h("td", null, r[c.key] == null ? "" : typeof r[c.key] === "number" ? num(r[c.key]) : String(r[c.key]))))));
  page.body.append(h("h1", null, title), h("p", { class: "s" }, `Made ${new Date().toLocaleDateString([], { dateStyle: "long" })} with lowcodeml ${app.info.version}.`), h("p", null, summary),
    ...findings.map((f) => h("section", null, h("h2", null, f.title), h("p", null, f.text), f.comment && h("p", null, f.comment), f.image && imageOf(f),
      f.notes?.length > 0 && h("p", { class: "s" }, `Read with care: ${f.notes.join(" ")}`), h("p", { class: "s" }, [f.scope, f.method].filter(Boolean).join(". ")),
      f.rows && h("details", null, h("summary", null, "Numbers"), grid(f.columns, f.rows.slice(0, 200))), f.code && h("details", null, h("summary", null, "Code to repeat it"), h("pre", null, f.code)))),
    h("h2", null, "Data and tests"), grid([{ key: "name", label: "Table" }, { key: "file", label: "File" }, { key: "rows", label: "Rows" }, { key: "sha256", label: "SHA-256 starts with" }], sources),
    h("p", { class: "s" }, `${plural(tests.length, "statistical test")} ${tests.length === 1 ? "was" : "were"} run in this project, including any not shown here.`));
  return `<!doctype html>\n${page.documentElement.outerHTML}`;
}
