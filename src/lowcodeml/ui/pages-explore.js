// Explore: one question on the left, the answer in plain words on the right. Charts draw at once; tests run on a button.
import { aged, button, chain, choice, copyTable, copyText, empty, facts, field, fold, form, h, input, kept, list, madeDates, namesRows, notice, num, pct, plural, problem, pText, range, section, select, split, table, tell, tick, when } from "./core.js";
import { columnPicker } from "./columns.js";
import { icon } from "./icons.js";
import { openClean } from "./pages-quality.js";
import { trendForm } from "./pages-forecast.js";
import { bars, boxPlot, chart, curve, heatmap, intervals, legendOf, line, padded, picture, scatterPlot, timeline } from "./charts.js";
import { averageForm, barsForm, boxForm, doubt, gridForm, HOW, sentence, spreadForm, twoLabels, whereField } from "./pages-charts.js";
import { whatStays } from "./pages-saved.js";
import { curvesForm, soonerForm } from "./pages-survival.js";
import { patternForm } from "./pages-patterns.js";

const NUMBERS = new Set(["integer", "number", "amount", "amount_comma"]);
const DATES = new Set(["date", "date_dmy", "date_mdy", "datetime"]);
const QUESTIONS = {
  chart: ["Summarize and chart", chartForm, "Counts, totals and averages, how a number is spread, and how two columns go together."],
  pattern: ["Is there a trend or a season?", trendForm, "What a number does over time, and what repeats."],
  groups: ["Is a difference real?", groupsForm, "Tests whether groups differ, or whether it may be chance."],
  relate: ["Do two things go together?", relateForm, "Tests whether two columns are linked."],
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
  const name = names.includes(app.query.table) ? app.query.table : app.view.split?.table ?? names[0];
  const q = QUESTIONS[app.query.q] ? app.query.q : "chart";
  const questions = Object.entries(QUESTIONS).map(([key, [text, , hint]]) => [key, text, hint]);
  const make = () => {
    const holder = h("div", { class: "says" }), log = h("div"), context = { app, name, columns: columnsOf(app, app.view.tables[name]), holder, log: () => testLog(app, log) };
    holder.append(empty(QUESTIONS[q][0], h("p", null, "Choose the columns, then press the button. The answer shows up here.")));
    const asked = QUESTIONS[q][1](context);
    // These answer on a button, so a change beside an answer makes it an older one.
    if (["groups", "relate", "change", "regression", "howlong", "sooner"].includes(q)) {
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
    return { form: asked, holder, log };
  };
  // Groups and unusual rows are stored as runs, and the address says which one to show.
  const { form: asked, holder, log } = ["alike", "unusual"].includes(q) ? make() : kept(["explore", app.id, app.view.task, app.view.split?.id, name, app.view.tables[name], q], make);
  testLog(app, log);
  const { outdated } = app.view.tables[name];
  return {
    ...page,
    about: `Ask ${name} a question. The answer comes in plain words, with a chart.`,
    table: name,
    actions: [
      names.length > 1 && h("label", { class: "beside" }, h("span", null, "Table"), select(names, name, (n) => app.go("explore", { q, table: n }))),
      button([icon("clean"), "Clean this table"], () => openClean(app, name), "", { title: "Blanks, odd values or mixed spellings" }),
    ],
    body: [outdated.length > 0 && notice("warn", [`${name} is out of date: ${outdated.join(", ")} changed after it was made. `, h("a", { href: app.address("data", { table: name }) }, "Update it"), "."]), split([choice("Question", questions, q, (key) => app.go("explore", { table: name, q: key })).node, asked], [holder, log, whatStays(app, name)])],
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

// ---- charts

function chartForm({ app, name, columns, holder }) {
  const options = h("div");
  const kinds = { summary: summaryForm, spread: spreadForm, boxes: boxForm, averages: averageForm, bars: barsForm, scatter: scatterForm, grid: gridForm, together: togetherForm, groups: groupMapForm };
  let latest = 0; // shared by all kinds, so a slow answer never replaces a chart chosen after it
  const show = (kind) => {
    const [draw, ...fields] = kinds[kind](app, name, columns);
    const redraw = async () => {
      const mine = ++latest, late = setTimeout(() => mine === latest && aged(holder, "Working on the new answer. This is the one before it."), 400);
      let shown;
      try {
        shown = await draw();
      } catch (error) {
        shown = [problem(error)];
      }
      clearTimeout(late);
      if (mine !== latest) return;
      aged(holder);
      holder.replaceChildren(...shown);
      if (mine > 1) tell(holder.querySelector(".notice p, h2").textContent); // the first chart comes with the page
    };
    options.replaceChildren(h("form", { onchange: redraw, onsubmit: (e) => { e.preventDefault(); redraw(); } }, fields));
    redraw();
  };
  show("summary");
  const all = [
    ["summary", "One number per group or period", "Bars, or a line over time."],
    ["spread", "How a number is spread", "Histogram: how many rows have which values."],
    ["boxes", "A number in each group", "Box plot: the middle, the usual range and unusual values."],
    ["averages", "An average with its range", "How sure each average is, or how far the rows spread."],
    ["bars", "Two labels together", "Bars beside each other, stacked, or as shares of 100%."],
    ["scatter", "Two numbers, row by row", "Scatter chart: each point is a row."],
    ["grid", "Where most rows lie", "Density grid: two numbers in a large table."],
    ["together", "Columns that move together", "Clustermap of columns."],
    ["groups", "Groups compared on many columns", "Clustermap of groups."],
  ];
  const kind = field("Show", select(all.map(([key, words]) => [key, words]), "summary", (key) => { hint(key); show(key); }), all[0][2]);
  const hint = (key) => (kind.querySelector("small").textContent = all.find(([k]) => k === key)[2]);
  return h("div", { class: "form" }, kind, options);
}

const byWords = (g) => g.replace(/:(\w+)$/, " by $1");
const byTitle = (g) => g.replace(/^(.*):(\w+)$/, (_, name, period) => (name.toLowerCase() === period ? name : `${period} of ${name}`));
const MONTH = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
/** The start of a period as its name: Sep 2022, Q3 2022 or 2022. */
const periodWords = (day, period) => ({ month: () => `${MONTH[day.slice(5, 7) - 1]} ${day.slice(0, 4)}`, quarter: () => `Q${Math.ceil(day.slice(5, 7) / 3)} ${day.slice(0, 4)}`, year: () => day.slice(0, 4) })[period]?.() ?? day;
function summaryForm(app, name, columns) {
  const groups = [...columns.dates.flatMap((d) => ["month", "week", "day", "quarter", "year"].map((p) => `${d}:${p}`)), ...columns.labels];
  const pairs = groups.map((g) => [g, byWords(g)]);
  const by = select(pairs, groups[0]), then = select([["", "Nothing else"], ...pairs], ""), how = select(Object.entries(HOW), "rows"), value = select(columns.values, columns.values[0]);
  const [where, whereBox] = whereField();
  const which = field("Of", value);
  let chosen = !columns.dates.length; // until someone chooses a period, the span of the dates does
  by.addEventListener("change", () => (chosen = true));
  const draw = async () => {
    const plain = how.value === "rows";
    which.hidden = plain;
    // Two labels get one bar per pair, with both names on the chart. With many of both, all pairs are listed instead.
    const labels = chosen && then.value && then.value !== by.value && ![by, then].some((box) => columns.dates.some((d) => box.value === d || box.value.startsWith(`${d}:`)));
    const pairs = labels && (await twoLabels(app, name, { by: by.value, split: then.value, how: how.value, value: plain ? null : value.value, where: where() }, true));
    if (pairs) return pairs;
    const r = await app.act("summarize", { table: name, by: [chosen ? by.value : `${columns.dates[0]}:fit`, then.value].filter(Boolean), how: how.value, value: plain ? null : value.value, where: where(), chart: true });
    if (!chosen) by.value = r.by[0];
    const measure = plain ? "Number of rows" : `${HOW[how.value]} of ${value.value}`, title = `${measure} by ${r.by.map(byTitle).join(" and ")}`;
    const word = (v) => (v === true ? "yes" : v === false ? "no" : v ?? "(blank)"), tipOf = (row) => `${num(row[r.measure])}${plain ? "" : `\n${num(row.rows)} rows`}`;
    const rows = r.rows.map((row) => ({ label: r.by.map((b) => (b.includes(":") && row[b] ? periodWords(row[b], b.split(":").at(-1)) : `${r.by.length > 1 ? `${b} ` : ""}${word(row[b])}`)).join(", "), value: row[r.measure], tip: tipOf(row) }));
    const data = { columns: r.columns.map((key) => ({ key, num: typeof r.rows[0]?.[key] === "number" })), rows: r.rows, total: r.groups };
    const said = [...r.notes], many = r.places?.length > 1, time = r.by.find((b) => b.includes(":")), open = (i) => (i === 0 && r.unfinished.includes("first")) || (i === r.places.length - 1 && r.unfinished.includes("last"));
    const loose = r.places && r.rows.filter((row) => row[time] == null).reduce((n, row) => n + row.rows, 0);
    if (loose) said.push(`${plural(loose, "row")} without a date ${loose === 1 ? "is" : "are"} not in the chart.`);
    const zero = ["rows", "sum", "unique"].includes(how.value); // the height of a count or a total means something
    let svg, legend;
    if (many && r.lines) {
      const at = new Map(r.places.map((p, i) => [p, i])), tones = ["--c1", "--c2", "--c3"], other = r.by.find((b) => b !== time);
      const lines = r.lines.map((one, k) => {
        const points = r.places.map((_, i) => [i, null]);
        for (const row of one.rows) points[at.get(row[time])][1] = row[r.measure];
        return { name: String(word(one.name)), tone: tones[k], points, open: [0, r.places.length - 1].filter(open) };
      });
      legend = legendOf(lines.map((one) => [one.name, one.tone]));
      svg = timeline(title, { times: r.places, lines }, { x: time.split(":")[0], y: measure }, { zero });
      const more = r.left_out_count - r.left_out.length;
      if (r.left_out_count) said.push(`The chart shows the ${lines.length} largest of ${num(lines.length + r.left_out_count)} values of ${byWords(other)}. Not drawn: ${r.left_out.map(word).join(", ")}${more > 0 ? ` and ${num(more)} more` : ""}. The table has them all.`);
    } else if (many) {
      const known = new Map(r.rows.map((row) => [row[time], row]));
      svg = line(title, r.places.map((p, i) => (known.has(p) ? { label: p, value: known.get(p)[r.measure], tip: tipOf(known.get(p)), open: open(i) } : { label: p, value: null })), { x: time.split(":")[0], y: measure }, null, { zero });
    } else if (r.ordered_by_number && rows.length > 12) {
      const [by] = r.by, points = r.rows.filter((row) => row[by] != null && row[r.measure] != null).map((row) => ({ x: row[by], y: row[r.measure], tip: `${by} ${row[by]}\n${tipOf(row)}` })), ys = points.map((p) => p.y);
      svg = curve(title, points, { x: by, y: measure }, { xs: padded(points.map((p) => p.x), 0.02), ys: padded(zero ? [0, ...ys] : ys) });
      const blank = r.rows.find((row) => row[by] == null);
      if (blank) said.push(`${plural(blank.rows, "row")} with a blank ${by} ${blank.rows === 1 ? "is" : "are"} only in the table.`);
    } else {
      svg = bars(title, rows.slice(0, 30));
      if (r.groups > 30) said.push(`The chart shows the 30 ${r.ordered_by_time ? "first" : "highest"} of ${num(r.groups)} groups.`);
    }
    if (!plain) said.unshift(`Over all these rows: ${num(r.overall)}.`);
    return [section(title, null, doubt(app, name, r), chart({ title, svg, legend, data, note: [`${sentence(r.scope.note)}.`, ...said].join(" "), keep: (extra) => app.keep({ title, table: name, text: "", scope: r.scope.note, notes: [r.doubt].filter(Boolean), ...extra }) }))];
  };
  return [draw, field("The", how), which, field("For each", by), field("And each", then), fold("Options", whereBox)];
}

function scatterForm(app, name, columns) {
  const x = select(columns.numbers, columns.numbers[0]), y = select(columns.numbers, columns.numbers[1] ?? columns.numbers[0]);
  const tint = select([["", "Nothing"], ...columns.labels], ""), [where, whereBox] = whereField();
  const draw = async () => {
    const r = await app.act("scatter", { table: name, x: x.value, y: y.value, color: tint.value || null, where: where() });
    const title = `${r.y} against ${r.x}`, counts = new Map();
    for (const p of r.points) if (r.color) counts.set(String(p[r.color]), (counts.get(String(p[r.color])) ?? 0) + 1);
    // The three largest groups get their own colour; the rest share grey, so colours stay easy to tell apart.
    const top = [...counts].sort((a, b) => b[1] - a[1]).slice(0, 3).map(([v]) => v).sort(), tones = ["--c1", "--c2", "--c3"];
    const legend = r.color ? legendOf([...top.map((v, i) => [v === "null" ? "(blank)" : v, tones[i]]), ...(counts.size > 3 ? [["All others", "--c-rest"]] : [])]) : null;
    const pointsOf = (all) => all.map((p) => ({ x: p[r.x], y: p[r.y], tone: r.color ? tones[top.indexOf(String(p[r.color]))] ?? "--c-rest" : "--c1", tip: `${r.x}: ${num(p[r.x])}\n${r.y}: ${num(p[r.y])}${r.color ? `\n${r.color}: ${p[r.color] ?? "(blank)"}` : ""}` })), points = pointsOf(r.points);
    // Only a sample is drawn of a large table, so zooming in asks for the rows of that area.
    const filter = where(), detail = r.usable > r.points.length && (async (within) => {
      const part = await app.act("scatter", { table: name, x: r.x, y: r.y, color: r.color, where: filter, within });
      return { points: pointsOf(part.points), note: `In this area: ${part.note}.` };
    });
    const scope = `${sentence(r.scope.note)}. ${r.note}.`;
    return [section(title, h("a", { href: app.address("explore", { table: name, q: "relate", a: r.x, b: r.y }) }, "Test whether they go together"), doubt(app, name, r),
      chart({ title, legend, detail, svg: scatterPlot(title, points, { x: r.x, y: r.y }), data: { columns: [...new Set([r.x, r.y, r.color])].filter(Boolean).map((key) => ({ key, num: key !== r.color })), rows: r.points.slice(0, 500) },
        note: `${scope}${r.points.length > 500 ? " The table shows the first 500 points." : ""}${r.usable >= 20000 ? " For so many rows, “Where most rows lie” under Show counts all of them." : ""}`, keep: (extra) => app.keep({ title, table: name, text: "Each point is one row.", scope: r.scope.note, notes: [r.doubt].filter(Boolean), image: extra.image, note: extra.note }) }))];
  };
  return [draw, field("Across", x), field("Up", y), field("Colour by", tint), fold("Options", whereBox)];
}

/** The columns of a clustermap. Until someone ticks a box, the choice is left to the server. */
function columnChoice(options, usual) {
  const box = columnPicker("Columns", options, usual);
  let touched = false;
  box.addEventListener("change", () => (touched = true));
  const chosen = () => {
    if (touched && !box.chosen.length) throw new Error("Tick at least one column.");
    return touched ? box.chosen : null;
  };
  return [chosen, box];
}
const mapNote = (r, more) => [more, sentence(r.scope.note) + ".", ...r.notes].join(" ");

function togetherForm(app, name, columns) {
  const { roles } = app.view.tables[name], plain = (c) => !["id", "ignore"].includes(roles[c]) && (roles[c] || !namesRows(c));
  const holder = h("div");
  let chosen;
  const offer = () => {
    const options = method.value === "strength" ? columns.all : [...new Set([...columns.values, ...columns.dates])];
    const [read, box] = columnChoice(options, options.filter(plain));
    chosen = read;
    holder.replaceChildren(box);
  };
  const method = select([["spearman", "Steady rise or fall (Spearman)"], ["pearson", "Straight line (Pearson)"], ["strength", "Any link, labels too (0 to 1)"]], "spearman", offer), [where, whereBox] = whereField();
  offer();
  const draw = async () => {
    const r = await app.act("clustermap", { table: name, columns: chosen(), method: method.value, where: where() }), title = "Columns that move together";
    const strength = r.method === "strength", pair = (i, j) => `${r.rows[i]}\n${r.columns[j]}\n${r.values[i][j] == null ? "not defined" : num(r.values[i][j], 2)}`;
    const svg = heatmap(title, r, { limit: 1, lowest: strength ? 0 : -1, tip: pair, scaleLabel: strength ? "strength of the link" : "correlation" });
    const text = strength ? "0 means no link, 1 means that one column gives away the other." : "Blue: both rise together. Orange: one falls as the other rises.", best = r.pairs.find((p) => p.value != null);
    const lead = best && `Strongest${r.of_columns > r.looked_at ? ` among the first ${r.looked_at} of ${r.of_columns} columns` : ""}: ${best.first} and ${best.second} (${num(best.value, 2)}).`;
    return [section(title, best && h("a", { href: app.address("explore", { table: name, q: "relate", a: best.first, b: best.second }) }, "Test the strongest pair"), lead && h("p", { class: "lead" }, lead), doubt(app, name, r),
      chart({ title, svg, data: { columns: [{ key: "first" }, { key: "second" }, { key: "value", label: strength ? "strength" : "correlation", num: true, sort: true }, { key: "rows", num: true }], rows: r.pairs },
        note: mapNote(r, `${text} Columns that are alike sit side by side. This is not a test.`), keep: (extra) => app.keep({ title, table: name, text: [lead, text].filter(Boolean).join(" "), scope: r.scope.note, notes: [r.doubt, ...r.notes].filter(Boolean), ...extra }) }))];
  };
  return [draw, field("Look for", method), fold("Options", holder, whereBox)];
}

function groupMapForm(app, name, columns) {
  const { roles } = app.view.tables[name], by = select(columns.labels, columns.labels[0]);
  const [chosen, box] = columnChoice([...new Set([...columns.values, ...columns.dates])], columns.values.filter((c) => !["id", "ignore"].includes(roles[c]) && (roles[c] || !namesRows(c)))), [where, whereBox] = whereField();
  const draw = async () => {
    const picked = chosen()?.filter((c) => c !== by.value) ?? null;
    if (picked && !picked.length) throw new Error("Tick a column other than the one that makes the groups.");
    const r = await app.act("clustermap", { table: name, by: by.value, columns: picked, where: where() }), title = `Groups of ${r.by} compared`;
    const largest = Math.max(...r.values.flat().map((v) => Math.abs(v ?? 0)), 0.1);
    const svg = heatmap(title, r, { limit: largest, scaleLabel: "standard deviations from the average", tip: (i, j) => `${r.by} = ${r.rows[i]} (${plural(r.sizes[i], "row")})\naverage ${r.columns[j]}: ${num(r.averages[i][j])}\n${r.values[i][j] == null ? "no values" : `${num(r.values[i][j], 2)} standard deviations from the average`}` });
    const data = { columns: [{ key: "group", label: r.by }, { key: "size", label: "rows", num: true, sort: true }, ...r.columns.map((c, j) => ({ key: `c${j}`, label: `average ${c}`, num: true, sort: true }))], rows: r.rows.map((group, i) => ({ group, size: r.sizes[i], ...Object.fromEntries(r.columns.map((_, j) => [`c${j}`, r.averages[i][j]])) })) };
    const text = "Blue: the group's average is above that of all rows. Orange: below. Small groups differ more by chance.";
    return [section(title, null, doubt(app, name, r), chart({ title, svg, data, note: mapNote(r, `${text} What is alike sits side by side.`), keep: (extra) => app.keep({ title, table: name, text, scope: r.scope.note, notes: [r.doubt, ...r.notes].filter(Boolean), ...extra }) }))];
  };
  return [draw, field("Groups in", by), fold("Options", box, whereBox)];
}

// ---- questions

function groupsForm({ app, name, columns, ...rest }) {
  const { a, b } = app.query, value = select(columns.values, columns.values.includes(a) ? a : columns.values.find((c) => c !== columns.labels[0])), group = select(columns.labels, columns.labels.includes(b) ? b : columns.labels.find((c) => c !== value.value));
  const only = input(""), pair = chain("Measured on", columns.all, [], { none: "Different subjects", words: (c) => `Same subjects, matched by ${c}`, then: "And by" });
  const method = select([["mean", "Averages (Welch)"], ["rank", "Typical values, by rank"]], "mean"), smallest = input("", { type: "number", step: "any", min: 0 }), [where, whereBox] = whereField();
  const shuffle = select([["", "The t distribution"], ["yes", "Shuffled groups"]], ""), person = Object.entries(app.view.tables[name].roles).find(([, role]) => role === "group")?.[0];
  const one = select([["", "Not chosen yet"], ["first", "The first"], ["last", "The last"], ["average", "Their average"]], "");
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
      pair: pair.chosen.length ? pair.chosen : null, method: method.value, smallest_effect: !ranked() && smallest.value ? Number(smallest.value) : null, where: where(),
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
        const margin = (1.96 * g.sd) / Math.sqrt(g.n);
        return { label: `${group.value} = ${g.group}`, estimate: g.mean, interval: [g.mean - margin, g.mean + margin], tip: `Average ${num(g.mean)}\nabout ${num(g.mean - margin)} to ${num(g.mean + margin)}\n${num(g.n)} rows` };
      });
      const middle = drawn.reduce((sum, d) => sum + d.estimate, 0) / drawn.length;
      figures.push({ title, data, svg: intervals(title, drawn, { zero: middle, label: `Average ${value.value}. The dashed line is the mean of the groups.` }), note: "The lines are approximate 95% ranges for each average." });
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
    shuffled, single, smallestField, whereBox));
}

function relateForm({ app, name, columns, ...rest }) {
  const has = (c) => columns.all.includes(c);
  const first = select(columns.all, has(app.query.a) ? app.query.a : columns.labels[0]), second = select(columns.all, has(app.query.b) ? app.query.b : columns.labels[1]);
  const method = select([["pearson", "Straight line (Pearson)"], ["spearman", "Steady rise or fall (Spearman)"], ["kendall", "Steady rise or fall, few rows (Kendall)"]], "pearson");
  const kind = select([["auto", "Decide from the types"], ["numbers", "Two numbers"], ["labels", "Two sets of labels"]], "auto"), [where, whereBox] = whereField();
  return form("Test", async () => {
    const numeric = kind.value === "numbers" || (kind.value === "auto" && columns.numbers.includes(first.value) && columns.numbers.includes(second.value));
    const shared = { table: name, first: first.value, second: second.value, where: where() };
    if (numeric) return answer({ app, name, ...rest }, await app.act("relate_numbers", { ...shared, method: method.value }), []);
    const r = await app.act("relate_categories", shared);
    const { rows, columns: labels, counts, standardized_residuals: residuals } = r.table;
    const data = { columns: [{ key: "row", label: first.value }, ...labels.map((label, i) => ({ key: `c${i}`, label, num: true })), { key: "total", label: "rows", num: true }], rows: rows.map((row, i) => ({ row, i, total: counts[i].reduce((a, b) => a + b, 0), ...Object.fromEntries(labels.map((_, j) => [`c${j}`, counts[i][j]])) })) };
    const shares = data.columns.map((c, j) => (/^c\d/.test(c.key) ? { ...c, render: (row) => [`${pct(row[c.key] / row.total)} `, h("i", null, `(${num(row[c.key])})`), Math.abs(residuals[row.i][j - 1]) > 2 && (residuals[row.i][j - 1] > 0 ? " ▲" : " ▼")] } : c));
    const part = `Shares within each ${first.value}`, share = (v, total) => (total ? pct(v / total) : "");
    r.more = [{ title: part, columns: data.columns, rows: data.rows.map((row) => Object.fromEntries(Object.entries(row).map(([k, v]) => [k, /^c\d/.test(k) ? share(v, row.total) : v]))) }];
    return answer({ app, name, ...rest }, r, [], data, section(`${second.value} within each ${first.value}`, button("Copy", () => copyTable(data.columns, data.rows), "text"), table(shares, data.rows),
      h("p", null, h("small", null, "Shares add up to 100% across a row. ▲ and ▼ mark cells clearly higher or lower than if the two had nothing to do with each other."))));
  }, field("First", first), field("Second", second), fold("Options", field("Treat them as", kind), field("For two numbers, look for", method), whereBox));
}

/** A column is not offered as an explanation of itself. */
function without(choices, box) {
  box.addEventListener("change", () => choices.leaveOut(box.value));
  choices.leaveOut(box.value);
}

function changeForm({ app, name, columns, holder, log }) {
  const value = select(columns.values, columns.values[0]), how = select([["sum", "The total"], ["mean", "The average"]], "sum");
  const before = input("", { class: "mono" }), after = input("", { class: "mono" });
  before.placeholder = after.placeholder = 'period == "2024"';
  const months = h("div", { class: "form" }), own = fold("Other periods", field("Before: rows where", before), field("After: rows where", after));
  if (columns.dates.length) app.act("last_periods", { table: name }).then((found) => {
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
    before.value = found.before.formula;
    after.value = found.after.formula;
  }).catch((error) => months.replaceChildren(problem(error)));
  else own.open = true;
  const inside = columns.labels.filter((c) => !columns.values.includes(c)), segments = columnPicker("Look inside", [...inside, ...columns.labels.filter((c) => !inside.includes(c))], inside.slice(0, 2));
  without(segments, value);
  const [where, whereBox] = whereField();
  own.querySelector(".folded").append(whereBox);
  return form("Explain", async () => {
    if (!before.value.trim() || !after.value.trim()) {
      own.open = true;
      throw new Error("Say which rows are before and which are after.");
    }
    if (!segments.chosen.length) throw new Error("Tick at least one column to look inside.");
    const r = await app.act("explain_change", { table: name, value: value.value, before: before.value, after: after.value, segments: segments.chosen, how: how.value, where: where() });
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
      section(title, null, chart({ title, svg: bars(title, top), data, note: "Within one column, the parts add up to the whole change.", keep: (extra) => app.keep({ title, table: name, text, scope: r.scope.note, notes: r.warnings, ...extra }) })));
    tell(r.sentence);
    log();
  }, field("Explain", how), field("Of", value), months, own, segments);
}

function regressionForm({ app, name, columns, ...rest }) {
  const outcome = select([...new Set([...columns.labels, ...columns.values])], columns.labels[0] ?? columns.values[0]);
  const factors = columnPicker("Factors", columns.labels, []), bases = h("div", { class: "form" }), base = new Map(), cluster = chain("Rows that are alike", columns.all, [], { none: "Every row stands alone", words: (c) => `Rows with the same ${c} are alike`, then: "And the same" }), [where, whereBox] = whereField();
  without(factors, outcome);
  const kinds = app.act("kinds", { table: name }).catch(() => ({}));
  /** One choice for each factor with labels: the label that the others are compared with. */
  const offer = async () => {
    const known = await kinds, labels = () => factors.chosen.filter((f) => known[f] === "text");
    for (const f of labels()) if (!base.has(f)) {
      const box = select([["", "Placebo, control or the most common"]], "");
      base.set(f, { box, node: field(`Compare ${f} with`, box) });
      app.act("column_values", { table: name, column: f }).then((r) => box.append(...r.values.slice(0, 30).map((v) => h("option", { value: v.value }, v.value)))).catch(() => {});
    }
    bases.replaceChildren(...labels().map((f) => base.get(f).node));
  };
  factors.addEventListener("change", offer);
  outcome.addEventListener("change", offer);
  return form("Estimate", async () => {
    const r = await app.act("regression", { table: name, outcome: outcome.value, factors: factors.chosen, cluster: cluster.chosen.length ? cluster.chosen : null, references: Object.fromEntries(factors.chosen.filter((f) => base.get(f)?.box.value).map((f) => [f, base.get(f).box.value])), where: where() });
    const ratio = (v) => (v >= 0.001 && v < 1000 ? v.toPrecision(3) : num(v, 3)); // 0.940, not 0.94 beside 0.951
    const terms = r.terms.filter((t) => t.term !== "(intercept)");
    const data = { columns: [{ key: "term" }, { key: "estimate", label: r.positive != null ? "estimate (log-odds)" : "estimate", num: true }, { key: "low", label: "95% low", num: true }, { key: "high", label: "95% high", num: true }, { key: "se", label: "std. error", num: true }, { key: "p", num: true, render: (t) => pText(t.p) }, ...(r.positive != null ? [{ key: "odds_ratio", label: "odds ratio (95% range)" }] : [])], rows: r.terms.map((t) => ({ ...t, low: t.interval[0], high: t.interval[1], odds_ratio: r.positive == null || t.term === "(intercept)" ? "" : `${ratio(t.odds_ratio)} (${t.odds_interval.map(ratio).join(" to ")})` })) };
    const effects = r.marginal_effects?.map((m) => ({ label: m.term, value: m.average_change_in_probability }));
    answer({ app, name, ...rest }, r, [
      { title: `Factors that go with ${outcome.value}`, tableFirst: true, data, svg: intervals("Factors", terms.map((t) => ({ label: t.term, estimate: t.estimate, interval: t.interval, tip: `${num(t.estimate)}\n${range(t.interval)}\np ${pText(t.p)}` })), { label: r.estimand }) },
      effects && { title: `Average change in the chance of "${r.positive}"`, svg: bars("Average change in chance", effects, { format: (v) => `${(100 * v).toFixed(1)} pts` }), data: { columns: [{ key: "label", label: "factor" }, { key: "value", label: "change", num: true }], rows: effects }, note: "Percentage points, for one more unit or compared with the reference label." },
      r.residuals && { title: "Is a straight line a fair description?", svg: scatterPlot("Errors against predictions", r.residuals.predicted.map((x, i) => ({ x, y: r.residuals.residual[i] })), { x: "Predicted", y: "Actual minus predicted" }, { zero: true }), data: { columns: [{ key: "predicted", num: true }, { key: "residual", num: true }], rows: r.residuals.predicted.map((predicted, i) => ({ predicted, residual: r.residuals.residual[i] })) }, note: "A curve or a funnel here means the line misses something." },
    ].filter(Boolean));
  }, field("Outcome", outcome), factors, bases, fold("Options", cluster.node, whereBox));
}

/** The shared layout of every test: the answer first, then what to check, the charts, and the method folded away. */
function answer({ app, name, holder, log }, r, figures, data = figures[0]?.data, ...more) {
  const failed = r.checks.filter((c) => !c.ok);
  const p = r.p != null && `p ${r.p < 0.0001 ? "" : "= "}${pText(r.p)}`;
  const method = `${r.method}. ${r.estimate != null ? `Estimate ${num(r.estimate)}${r.interval ? ` (95% range ${range(r.interval)})` : ""}. ` : ""}${r.statistic != null ? `Statistic ${num(r.statistic)}${r.df != null ? `, df ${[r.df].flat().map((d) => num(d)).join(", ")}` : ""}${p ? `, ${p}` : ""}. ` : ""}${num(r.n.used)} rows used${r.n.pairs ? ` in ${num(r.n.pairs)} pairs` : ""}, ${num(r.n.excluded)} left out for missing values${r.n.not_chosen ? `, ${num(r.n.not_chosen)} in groups you did not choose` : ""}.`;
  const size = r.effect?.value != null && `${r.effect.name} ${num(r.effect.value, 3)}${r.effect.interval ? ` (95% range ${range(r.effect.interval)})` : ""}. `, notes = failed.map((c) => c.detail);
  const drawing = (f) => picture(f.svg, null, { wide: 640, tips: true }), shared = { table: name, scope: r.scope.note, method: `${method} ${size || ""}`.trim(), notes, code: r.code };
  // The whole answer goes along. A cloud of points is only a picture there: its numbers are as many as the rows.
  const parts = [...(r.more ?? []), ...figures.slice(1).map((f) => ({ title: f.title, note: f.note, image: drawing(f), ...(f.data.rows.length <= 200 ? f.data : {}) }))];
  const keep = () => app.keep({ ...shared, title: r.question, text: [r.sentence, r.verdict].filter(Boolean).join(" "), ...(figures[0] ? { image: drawing(figures[0]), note: figures[0].note } : {}), ...(data ?? {}), ...(parts.length ? { more: parts } : {}) });
  for (const f of figures) f.keep = (extra) => app.keep({ ...shared, title: f.title, text: r.question, ...extra });
  aged(holder);
  holder.replaceChildren(
    section(r.question, button("Add to report", keep), h("p", { class: "lead" }, r.sentence), r.verdict && h("p", null, h("b", null, r.verdict)),
      facts([r.effect?.value != null && [r.effect.name, `${num(r.effect.value, 3)}${r.effect.interval ? ` (${range(r.effect.interval)})` : ""}`],
        r.r_squared != null && ["R² (variation explained)", num(r.r_squared, 3)], ["Rows", r.scope.note]]),
      failed.length > 0 && notice("warn", "Check before you rely on it:", list(failed.map((c) => `${c.check}: ${c.detail}`)))),
    ...figures.map((f) => section(f.title, null, chart(f))), ...more,
    fold("Method, checks and code", h("p", null, method), h("p", null, `What is estimated: ${r.estimand}`), list(r.checks.map((c) => `${c.ok ? "OK" : "Look"}: ${c.check}. ${c.detail}`)), r.quantile_plot && quantiles(r.quantile_plot), h("pre", null, r.code), h("p", null, button("Copy code", () => copyText(r.code), "text"))));
  tell([r.sentence, r.verdict].filter(Boolean).join(" "));
  log();
}
const quantiles = (q) => chart({ title: "Are the values roughly bell-shaped?", svg: scatterPlot("Normal quantile plot", q.expected.map((x, i) => ({ x, y: q.observed[i] })), { x: "Expected if bell-shaped", y: "Observed" }, { diagonal: true }), data: { columns: [{ key: "expected", num: true }, { key: "observed", num: true }], rows: q.expected.map((expected, i) => ({ expected, observed: q.observed[i] })) }, note: "Points near the dashed line mean yes. With many rows this matters little for averages." });

async function testLog(app, box) {
  const entries = await app.act("test_log", {}), different = entries.filter((e) => e.repeat_of == null).length;
  if (!entries.length) return;
  const columns = [{ key: "number", label: "#", num: true }, { key: "time", label: "When", render: (e) => when(e.time) }, { key: "table", label: "Table" }, { key: "method", label: "Method", wrap: true }, { key: "asked", label: "Columns", wrap: true }, { key: "p", num: true, render: (e) => pText(e.p) }, { key: "p_holm", label: "p, adjusted", num: true, render: (e) => pText(e.p_holm) }, { key: "note", label: "", wrap: true, render: (e) => e.note ?? "" }];
  const rows = entries.map((e) => ({ ...e, asked: Object.entries(e.variables).filter(([, v]) => v != null).map(([k, v]) => `${k}: ${v}`).join(", ") }));
  const open = box.querySelector("details")?.open;
  box.replaceChildren(fold(`${plural(different, "test")} run in this project`, h("p", null, "About 1 in 20 tests looks unusual by chance alone. The adjusted p-value (Holm) allows for how many you ran."), table(columns, rows), h("p", null, button("Copy", () => copyTable(columns, rows), "text"))));
  box.firstChild.open = !!open;
}
