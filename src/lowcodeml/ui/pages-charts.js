// The charts of Explore, one function per kind: (app, name of the table, result, settings) => what to show.
// The server counts all rows, chooses the kind (chartmaker.py) and writes the sentence above the chart. The settings
// are those that draw the same chart again, so a saved chart and a chart on a dashboard need nothing else.
import { button, field, fold, h, input, notice, num, pct, plural, section, table } from "./core.js";
import { DASHES, bars, boxPlot, chart, contourLines, curve, densityGrid, grouped, heatmap, histogram, intervals, lanes, legendOf, line, lines, outlines, padded, scatterPlot, timeline } from "./charts.js";
import { areas, bubbleChart, calendar, dots, leaning, matrix, pie, slopes, treemap } from "./charts-amounts.js";
import { placesMap, stepsOf } from "./charts-map.js";
import { panels } from "./charts-panels.js";
import { openClean } from "./pages-quality.js";

export const HOW = { rows: "Number of rows", sum: "Total", mean: "Average", median: "Median", min: "Lowest", max: "Highest", unique: "Different values" };
export const sentence = (text) => text[0].toUpperCase() + text.slice(1);
export const doubt = (app, name, r) => r.doubt && notice("warn", r.doubt, button("Clean this table", () => openClean(app, name)));
export const whereField = (app) => {
  const box = input(app?.query.where ?? "", { class: "mono", placeholder: 'country == "NO" and age > 18' });
  return [() => box.value.trim() || null, field("Only rows where", box)];
};
const TONES = ["--c1", "--c2", "--c3"];

/** Heading, sentence and chart. `more` are further words for the note, `rest` goes to the chart. */
function shown(app, name, r, s, title, { more = [], action, numbers = false, ...rest }) {
  if (app.bare) return { title, ...rest }; // one of several panels
  const note = [`${sentence(r.scope.note)}.`, r.blank && `${plural(r.blank, "row")} without a value ${r.blank === 1 ? "is" : "are"} left out.`, ...more, ...(r.notes ?? [])].filter(Boolean).join(" ");
  const absent = r.absent?.steps && s.options?.without_rows == null;
  // A report shows every step of an order, also one that no row has, so that nobody takes the gap for a mistake.
  const keep = async (extra) => (absent && !extra.look && (await withEveryStep(app, name, s))) || app.keep({ from: r, title, table: name, text: r.sentence, scope: r.scope.note, notes: [r.doubt].filter(Boolean), chart: s, ...extra });
  const drawn = chart({ title, note, keep, board: app.board && (() => app.board(name, s)), choose: app.choose, notes: s.notes ?? [], onNotes: app.noted && ((notes) => app.noted(s, notes)), looks: s.options?.legend ?? {}, onLooks: app.dressed && ((looks) => app.dressed(s, looks)), ...rest });
  // On a dashboard there is no room for the numbers beside a picture; there they are behind “Table”.
  return [section(title, action, h("p", { class: "lead" }, r.sentence), doubt(app, name, r), numbers && !app.choose ? h("div", { class: "with-numbers" }, drawn, table(rest.data.columns.filter((c) => c.key !== "step"), rest.data.rows, { label: `Numbers of ${title}`, few: 100 })) : drawn)];
}
/** The same chart with all steps, for the report. Falls back to the one in sight when it cannot be drawn. */
async function withEveryStep(app, name, s) {
  try {
    const drawn = await app.act("chart", { ...Object.fromEntries(Object.entries(s).filter(([k]) => k !== "rules")), table: name, options: { ...s.options, without_rows: true } });
    const place = h("div", { class: "offstage", "aria-hidden": "true" }, drawChart(app, name, drawn));
    document.querySelector("main").append(place);
    try {
      await place.querySelector(".chart-box").keep();
      return true;
    } finally {
      place.remove();
    }
  } catch {
    return null;
  }
}
const others = (r, column) => r.left_out_count > 0 && `Not drawn: ${plural(r.left_out_rows, "row")} with ${num(r.left_out_count)} other ${r.left_out_count === 1 ? "value" : "values"} of ${column} (${r.left_out.join(", ")}${r.left_out_count > r.left_out.length ? " and more" : ""}).`;
/** A column, or a part of a date, in words: "weekday of signup", "signup by month". */
export const byWords = (g) => g.replace(/^(.*):(hour|weekday)$/, "$2 of $1").replace(/:(day|week|month|quarter|year)$/, " by $1");
const byTitle = (g) => g.replace(/^(.*):(day|week|month|quarter|year|hour|weekday)$/, (_, name, period) => (name.toLowerCase() === period ? name : `${period} of ${name}`));
const MONTH = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
/** The start of a period as its name: Sep 2022, Q3 2022 or 2022. */
const periodWords = (day, period) => ({ month: () => `${MONTH[day.slice(5, 7) - 1]} ${day.slice(0, 4)}`, quarter: () => `Q${Math.ceil(day.slice(5, 7) / 3)} ${day.slice(0, 4)}`, year: () => day.slice(0, 4) })[period]?.() ?? day;
const word = (v) => (v === true ? "yes" : v === false ? "no" : v ?? "(blank)");
/** A link to a test with these two columns filled in. A part of a date is no column, so it has none. */
const testLink = (app, table, q, a, b, words) => ![a, b].some((c) => /:(hour|weekday)$/.test(c)) && h("a", { href: app.address("explore", { table, q, a, b }) }, words);

/** The group behind a mark, for a filter on a dashboard. A part of a date, such as its month, is no value of a column. */
const pick = (...pairs) => (pairs.some(([column]) => /:(day|week|month|quarter|year|hour|weekday)$/.test(column)) ? undefined : Object.fromEntries(pairs.map(([column, value]) => [column, String(word(value))])));

/** One figure per group or period: bars, or a line over time with up to three lines. */
function summary(app, name, r, s) {
  const how = s.summary ?? "rows", plain = how === "rows";
  const measure = plain ? "Number of rows" : `${HOW[how]} of ${s.up}`, title = `${measure} by ${r.by.map(byTitle).join(" and ")}`;
  const tipOf = (row) => `${num(row[r.measure])}${plain ? "" : `\n${num(row.rows)} rows`}`;
  const rows = r.rows.map((row) => ({ label: r.by.map((b) => (b.includes(":") && row[b] ? periodWords(row[b], b.split(":").at(-1)) : `${r.by.length > 1 ? `${b} ` : ""}${word(row[b])}`)).join(", "), value: row[r.measure], tip: tipOf(row), pick: pick(...r.by.map((b) => [b, row[b]])) }));
  const data = { columns: r.columns.map((key) => ({ key, num: typeof r.rows[0]?.[key] === "number" })), rows: r.rows, total: r.groups };
  const said = [], [by] = r.by, many = s.kind === "line" && r.places?.length > 1, time = r.scale ?? r.by.find((b) => b.includes(":")), open = (i) => (i === 0 && r.unfinished.includes("first")) || (i === r.places.length - 1 && r.unfinished.includes("last"));
  const loose = r.places && r.rows.filter((row) => row[time] == null).reduce((n, row) => n + row.rows, 0);
  if (loose) said.push(`${plural(loose, "row")} without a ${r.scale ?? "date"} ${loose === 1 ? "is" : "are"} not in the chart.`);
  const zero = ["rows", "sum", "unique"].includes(how); // the height of a count or a total means something
  let svg, legend;
  if (many && r.lines) {
    const at = new Map(r.places.map((p, i) => [p, i])), tones = ["--c1", "--c2", "--c3"], other = r.by.find((b) => b !== time);
    const lines = r.lines.map((one, k) => {
      const points = r.places.map((_, i) => [i, null]);
      for (const row of one.rows) points[at.get(row[time])][1] = row[r.measure];
      return { name: `${byWords(other)} = ${word(one.name)}`, tone: tones[k], dash: DASHES[k], dashed: k > 0, points, open: [0, r.places.length - 1].filter(open) };
    });
    legend = legendOf(lines.map((one) => [one.name, one.tone, one.dash]));
    svg = timeline(title, { times: r.places, lines }, { x: time.split(":")[0], y: measure }, { zero });
    const more = r.left_out_count - r.left_out.length;
    if (r.left_out_count) said.push(`The chart shows the ${lines.length} largest of ${num(lines.length + r.left_out_count)} values of ${byWords(other)}. Not drawn: ${r.left_out.map(word).join(", ")}${more > 0 ? ` and ${num(more)} more` : ""}. The table has them all.`);
  } else if (many) {
    const known = new Map(r.rows.map((row) => [r.scale ? String(row[time]) : row[time], row]));
    svg = line(title, r.places.map((p, i) => (known.has(p) ? { label: p, value: known.get(p)[r.measure], tip: tipOf(known.get(p)), open: open(i) } : { label: p, value: null })), { x: time.split(":")[0], y: measure }, null, { zero });
  } else if (r.ordered_by_number && rows.length > 12 && s.kind === "bars" && !by.endsWith(":hour")) {
    const points = r.rows.filter((row) => row[by] != null && row[r.measure] != null).map((row) => ({ x: row[by], y: row[r.measure], tip: `${by} ${row[by]}\n${tipOf(row)}` })), ys = points.map((p) => p.y);
    svg = curve(title, points, { x: by, y: measure }, { xs: padded(points.map((p) => p.x), 0.02), ys: padded(zero ? [0, ...ys] : ys) });
    const blank = r.rows.find((row) => row[by] == null);
    if (blank) said.push(`${plural(blank.rows, "row")} with a blank ${by} ${blank.rows === 1 ? "is" : "are"} only in the table.`);
  } else {
    svg = bars(title, rows.slice(0, r.most ?? 30));
    if (rows.length > (r.most ?? 30)) said.push(`The chart shows the ${r.most ?? 30} ${r.ordered_by_time || r.ordered_by_number ? "first" : "highest"} of ${num(r.groups)} groups.`);
  }
  if (!plain) said.unshift(`Over all these rows: ${num(r.overall)}.`);
  const [first, second] = r.by, tested = how === "mean" && !second && !r.places && r.groups > 1 && testLink(app, name, "groups", s.up, first, "Test whether they differ");
  return shown(app, name, r, s, title, { svg, legend, data, more: said, action: tested });
}

function scatter(app, name, r, s) {
  const title = `${r.y} against ${r.x}`, counts = new Map();
  for (const p of r.points) if (r.color) counts.set(String(p[r.color]), (counts.get(String(p[r.color])) ?? 0) + 1);
  // The three largest groups get their own colour; the rest share grey, so colours stay easy to tell apart.
  const top = r.colours ?? [...counts].sort((a, b) => b[1] - a[1]).slice(0, 3).map(([v]) => v).sort(), tones = ["--c1", "--c2", "--c3"];
  const legend = r.color ? legendOf([...top.map((v, i) => [`${byWords(r.color)} = ${v === "null" ? "(blank)" : v}`, tones[i], i]), ...(counts.size > 3 ? [["All others", "--c-rest", "ring"]] : [])]) : null;
  const pointsOf = (all) => all.map((p) => ({ x: p[r.x], y: p[r.y], tone: r.color ? tones[top.indexOf(String(p[r.color]))] ?? "--c-rest" : "--c1", shape: r.color ? Math.max(0, top.indexOf(String(p[r.color]))) : 0, tip: `${r.x}: ${num(p[r.x])}\n${r.y}: ${num(p[r.y])}${r.color ? `\n${r.color}: ${p[r.color] ?? "(blank)"}` : ""}` })), points = pointsOf(r.points);
  // Only a sample is drawn of a large table, so zooming in asks for the rows of that area.
  const detail = r.usable > r.points.length && (async (within) => {
    const part = await app.act("scatter", { table: name, x: r.x, y: r.y, color: r.color, where: s.where ?? null, within });
    return { points: pointsOf(part.points), note: `In this area: ${part.note}.` };
  });
  return shown(app, name, r, s, title, {
    top, legend, detail, svg: scatterPlot(title, points, { x: r.x, y: r.y }, { trend: r.trend }), data: { columns: [...new Set([r.x, r.y, r.color])].filter(Boolean).map((key) => ({ key, num: key !== r.color })), rows: r.points.slice(0, 500) },
    more: [`${r.note}.`, r.points.length > 500 && "The table shows the first 500 points.", r.trend && !r.smooth && "The band is the 95% range of the line, not of the points."], action: testLink(app, name, "relate", r.x, r.y, "Test whether they go together"),
  });
}

function spread(app, name, r, s) {
  const asked = { table: name, column: r.column, by: r.by, bars: s.options?.bars ?? null, where: s.where ?? null }, counted = s.options?.height === "rows";
  const title = `How ${r.column} is spread${r.by ? ` by ${byWords(r.by)}` : ""}`;
  const groups = r.groups?.map((g, i) => ({ ...g, tone: TONES[i], name: `${byWords(r.by)} = ${g.name}` })), wide = r.edges[1] - r.edges[0];
  const drawing = (part) => (groups ? { edges: part.edges, groups: part.groups.map((g, i) => ({ ...groups[i], counts: g.counts })) } : part);
  const detail = !(r.whole && wide === 1) && (async (within) => {
    const part = await app.act("histogram", { ...asked, within });
    return { points: drawing(part), note: `In this part each bar is ${num(part.edges[1] - part.edges[0])} wide.` };
  });
  const each = (i) => (r.whole ? [r.edges[i] + 0.5, r.edges[i + 1] - 0.5] : [r.edges[i], r.edges[i + 1]]);
  const data = { columns: [{ key: "from", num: true }, { key: "to", num: true }, { key: "rows", num: true }, ...(groups ?? []).map((g, k) => ({ key: `g${k}`, label: g.name, num: true }))], rows: r.counts.map((rows, i) => ({ from: each(i)[0], to: each(i)[1], rows, ...Object.fromEntries((groups ?? []).map((g, k) => [`g${k}`, g.counts[i]])) })) };
  return shown(app, name, r, s, title, {
    data, detail, legend: groups && legendOf(groups.map((g, i) => [g.name, g.tone, DASHES[i]])), more: [`Each bar is ${num(wide)} wide.`, groups && others(r, byWords(r.by ?? ""))],
    svg: groups ? outlines(title, drawing(r), r.column, { counted }) : histogram(title, r, r.column),
  });
}

function boxes(app, name, r, s) {
  const title = r.by ? `${r.column} by ${byWords(r.by)}` : `How ${r.column} is spread`;
  const figures = [["rows", "rows"], ["min", "lowest"], ["q1", "a quarter is below"], ["median", "middle value"], ["q3", "three quarters are below"], ["max", "highest"], ["mean", "average"], ["beyond", r.groups.some((g) => g.steps.length) ? "beyond the boxes" : "beyond the lines"]];
  const data = { columns: [{ key: "name", label: r.by ? byWords(r.by) : "group" }, ...figures.map(([key, label]) => ({ key, label, num: true, sort: true }))], rows: r.groups };
  const test = r.by && r.groups.length > 1 && testLink(app, name, "groups", r.column, r.by, "Test whether they differ");
  return shown(app, name, r, s, title, { data, action: test, more: [others(r, byWords(r.by ?? ""))], svg: boxPlot(title, r.groups.map((g) => ({ ...g, pick: r.by && pick([r.by, g.name]) })), r.column, { by: byWords(r.by ?? "") }) });
}

/** An average per group or period, with how sure it is or how far the rows spread. */
function averages(app, name, r, s) {
  const share = r.figure !== "average", say = share ? (v) => pct(v, 1) : num, of = r.by.includes(":") && r.timed ? r.by.split(":")[0] : byWords(r.by);
  const title = `${share ? "Share of" : "Average"} ${r.value} ${r.timed ? "over time" : `by ${byWords(r.by)}`}`, tip = (g) => !g.rows ? "no rows" : `${say(g.mean)}${g.low == null ? "\none row, no range" : `\n${say(g.low)} to ${say(g.high)}`}\n${num(g.rows)} rows`;
  const data = { columns: [{ key: "name", label: of }, { key: "rows", num: true, sort: true }, { key: "mean", label: r.figure, num: true, sort: true }, { key: "low", label: "from", num: true }, { key: "high", label: "to", num: true }, ...(share ? [] : [{ key: "sd", label: "spread (SD)", num: true }])], rows: r.groups };
  const label = `${share ? "Share of" : "Average"} ${r.value}`;
  const svg = r.timed ? line(title, r.groups.map((g) => ({ label: g.start, value: g.mean, low: g.low, high: g.high, tip: tip(g) })), { x: of, y: label })
    : intervals(title, r.groups.map((g) => ({ label: `${byWords(r.by)} = ${g.name}`, estimate: g.mean, interval: g.low == null ? null : [g.low, g.high], tip: tip(g), pick: g.rows ? pick([r.by, g.name]) : undefined })), { zero: r.overall, label });
  const test = !r.timed && r.groups.length > 1 && testLink(app, name, share ? "relate" : "groups", r.value, r.by, "Test whether they differ");
  return shown(app, name, r, s, title, { data, action: test, more: [!r.timed && "The dashed line is the figure of all rows.", others(r, byWords(r.by ?? ""))], svg });
}

/** How far each row lies from the straight line of two numbers. */
function missed(app, name, r, s) {
  const title = `Distance of ${r.y} from the straight line over ${r.x}`, off = (p) => p[r.y] - (r.intercept + r.slope * p[r.x]);
  const pointsOf = (all) => all.map((p) => ({ x: p[r.x], y: off(p), tone: "--c1", tip: `${r.x}: ${num(p[r.x])}\n${r.y}: ${num(p[r.y])}\n${num(Math.abs(off(p)), 3)} ${off(p) < 0 ? "below" : "above"} the line` }));
  // The heights are distances, so an enlarged part asks for the rows of its width only.
  const detail = r.usable > r.points.length && (async ({ x }) => {
    const part = await app.act("scatter", { table: name, x: r.x, y: r.y, where: s.where ?? null, within: { x } });
    return { points: pointsOf(part.points), note: `Along this part: ${part.note}.` };
  });
  return shown(app, name, r, s, title, {
    detail, svg: scatterPlot(title, pointsOf(r.points), { x: r.x, y: `Distance of ${r.y}` }, { trend: r.trend, zero: true }),
    data: { columns: [r.x, r.y, "distance"].map((key, i) => ({ key: i === 2 ? "off" : key, label: key, num: true, sort: true })), rows: r.points.slice(0, 500).map((p) => ({ [r.x]: p[r.x], [r.y]: p[r.y], off: off(p) })) },
    more: [`${r.note}.`, r.points.length > 500 && "The table shows the first 500 points.", "The straight line is at zero. Where the line through the points leaves zero, a straight line does not fit."], action: testLink(app, name, "relate", r.x, r.y, "Test whether they go together"),
  });
}

/** Smooth curves or the share at or below each value, for all rows or up to three groups. */
function curves(app, name, r, s) {
  const adds = s.kind === "cumulative", title = adds ? `Share of rows up to each ${r.column}` : `Shape of ${r.column}`, full = `${title}${r.by ? ` by ${byWords(r.by)}` : ""}`;
  const series = r.groups.map((g, i) => ({ name: r.by ? `${byWords(r.by)} = ${g.name}` : g.name, tone: TONES[i], dash: DASHES[i], dashed: i > 0, fill: !adds && r.groups.length === 1, marks: g.marks,
    points: g.points.map(([x, y, low, high]) => (adds ? { x, y: 100 * y, low: 100 * low, high: 100 * high, said: `${pct(y)} (${pct(low, 0)} to ${pct(high, 0)})` } : { x, y, said: `${pct(low)} of its rows up to here` })) }));
  const heights = r.groups.map((g) => new Map(g.points.map(([x, y, share]) => [x, adds ? y : share]))), places = [...new Set(heights.flatMap((g) => [...g.keys()]))].sort((a, b) => a - b), data = { columns: [{ key: "x", label: r.column, num: true }, ...series.map((one, i) => ({ key: `g${i}`, label: `${one.name}, share up to here`, num: true, render: (row) => (row[`g${i}`] == null ? "" : pct(row[`g${i}`])) }))], rows: places.map((x) => ({ x, ...Object.fromEntries(heights.map((g, i) => [`g${i}`, g.get(x) ?? null])) })) };
  return shown(app, name, r, s, full, { data, legend: r.by && legendOf(series.map((one) => [one.name, one.tone, one.dash])), more: [r.by && others(r, byWords(r.by)), adds && "The band holds the whole curve 95% of the time.", !adds && r.groups.some((g) => g.marks.length) && "Each short stroke on the axis is a row."],
    svg: lines(full, series, { x: r.column, y: adds ? "Percent of the rows at or below" : "Density", head: (x) => `${adds ? "up to " : ""}${r.column} ${num(x)}` }, null, { zero: true, half: adds }) });
}

/** A lane for each group, with its shape or its rows. */
function shapes(app, name, r, s) {
  const by = r.by ? byWords(r.by) : "", title = r.by ? `${r.column} by ${by}` : `How ${r.column} is spread`, figures = [["rows", "rows"], ["min", "lowest"], ["q1", "a quarter is below"], ["median", "middle value"], ["q3", "three quarters are below"], ["max", "highest"]];
  const data = { columns: [{ key: "name", label: by || "group" }, ...figures.map(([key, label]) => ({ key, label, num: true, sort: true }))], rows: r.groups };
  return shown(app, name, r, s, title, { data, action: r.by && r.groups.length > 1 && testLink(app, name, "groups", r.column, r.by, "Test whether they differ"), more: [others(r, by)],
    svg: lanes(title, r.groups.map((g) => ({ ...g, pick: r.by && pick([r.by, g.name]) })), r.column, { by, form: r.form }) });
}

function hills(app, name, r, s) {
  const title = `Where the rows lie: ${r.y} against ${r.x}`;
  const data = { columns: [{ key: "share", label: "share of rows inside", render: (row) => pct(row.share, 0) }, { key: "parts", num: true }, { key: "x_from", label: `${r.x} from`, num: true }, { key: "x_to", label: "to", num: true }, { key: "y_from", label: `${r.y} from`, num: true }, { key: "y_to", label: "to", num: true }],
    rows: r.rings.map((ring) => { const all = ring.lines.flat(), ends = (k) => [Math.min(...all.map((p) => p[k])), Math.max(...all.map((p) => p[k]))], [[a, b], [c, d]] = [ends(0), ends(1)]; return { share: ring.share, parts: ring.lines.length, x_from: a, x_to: b, y_from: c, y_to: d }; }) };
  return shown(app, name, r, s, title, { data, svg: contourLines(title, r, { x: r.x, y: r.y }), action: testLink(app, name, "relate", r.x, r.y, "Test whether they go together") });
}

/** Two labels: bars beside each other, stacked or as shares. */
function pairs(app, name, r, s) {
  const plain = r.how === "rows", figure = plain ? HOW.rows : `${HOW[r.how]} of ${s.up}`, share = r.form === "share";
  const title = share ? `${byWords(r.split)} within each ${byWords(r.by)}` : `${figure} by ${byWords(r.by)} and ${byWords(r.split)}`;
  const series = r.series.map((one, k) => ({ name: r.rest && k === r.series.length - 1 ? one : `${byWords(r.split)} = ${one}`, tone: r.rest && k === r.series.length - 1 ? "--c-rest" : TONES[k], unit: plain ? "rows" : "", pick: r.rest && k === r.series.length - 1 ? {} : pick([r.split, one]) }));
  const numeric = (key) => r.rows.some((row) => typeof row[key] === "number");
  const labels = { rows: figure, n: "rows", [r.measure]: figure }, data = { columns: r.columns.map((key) => ({ key, label: labels[key] ?? byWords(key), num: numeric(key), sort: true })), rows: r.rows, total: r.pairs };
  const measure = share ? (plain ? "rows" : `total of ${s.up}`) : figure;
  return shown(app, name, r, s, title, {
    data, legend: legendOf(series.map((one) => [one.name, one.tone, "fill"])), svg: grouped(title, r.groups.map((g) => ({ ...g, pick: pick([r.by, g.name]) })), series, { by: byWords(r.by), measure, form: r.form }),
    more: [share ? "Each bar is 100% of its group." : r.form === "stacked" && "Each bar is as long as the total of its group."],
  });
}

/** Two labels as a table of cells, like ones side by side. */
function crossing(app, name, r, s) {
  const plain = r.how === "rows", figure = plain ? HOW.rows : `${HOW[r.how]} of ${s.up}`, title = `${figure} by ${byWords(r.by)} and ${byWords(r.split)}`;
  const known = r.values.flat().filter((v) => v != null), limit = Math.max(...known.map(Math.abs), 0) || 1, whole = known.every(Number.isInteger);
  const numeric = (key) => r.rows.some((row) => typeof row[key] === "number"), labels = { rows: figure, n: "rows", [r.measure]: figure };
  const data = { columns: r.columns.map((key) => ({ key, label: labels[key] ?? byWords(key), num: numeric(key), sort: true })), rows: r.rows, total: r.pairs };
  const svg = heatmap(title, { ...r, rows: r.row_names, columns: r.column_names }, { limit, lowest: known.some((v) => v < 0) ? -limit : 0, digits: whole ? 0 : 1, scaleLabel: figure.toLowerCase(), named: [byWords(r.by), byWords(r.split)], pick: (i, j) => pick([r.by, r.row_names[i]], [r.split, r.column_names[j]]), tip: (i, j) => `${byWords(r.by)} = ${r.row_names[i]}\n${byWords(r.split)} = ${r.column_names[j]}\n${r.values[i][j] == null ? "no rows" : num(r.values[i][j])}` });
  return shown(app, name, r, s, title, { data, svg, more: [(r.row_tree.length || r.column_tree.length) && "Groups whose rows are shared out alike sit side by side."] });
}

function density(app, name, r, s) {
  const asked = { table: name, x: r.x, y: r.y, form: s.kind === "hexagons" ? "hexagons" : "squares", where: s.where ?? null }, title = `Where most rows lie: ${r.y} against ${r.x}`;
  const middle = (edges, i) => (edges[i] + edges[i + 1]) / 2;
  const data = { columns: [{ key: "x", label: `${r.x}, middle of the field`, num: true }, { key: "y", label: `${r.y}, middle of the field`, num: true }, { key: "rows", num: true, sort: true }], rows: r.cells.map(([i, j, rows]) => r.field ? { x: i, y: j, rows } : ({ x: middle(r.x_edges, i), y: middle(r.y_edges, j), rows })) };
  const detail = async (within) => {
    const part = await app.act("density", { ...asked, within });
    return { points: part, note: `In this area: ${plural(part.used, "row")}, in finer fields.` };
  };
  return shown(app, name, r, s, title, { data, detail, svg: densityGrid(title, r, { x: r.x, y: r.y }), action: testLink(app, name, "relate", r.x, r.y, "Test whether they go together") });
}

function together(app, name, r, s) {
  const title = "Correlation clustermap";
  const strength = r.method === "strength", pair = (i, j) => `${r.rows[i]}\n${r.columns[j]}\n${r.values[i][j] == null ? "not defined" : num(r.values[i][j], 2)}`;
  const svg = heatmap(title, r, { limit: 1, lowest: strength ? 0 : -1, tip: pair, scaleLabel: strength ? "strength of the link" : "correlation" });
  const text = strength ? "0 means no link, 1 means that one column gives away the other." : "Blue: both rise together. Orange: one falls as the other rises.", best = r.pairs.find((p) => p.value != null);
  const link = best && testLink(app, name, "relate", best.first, best.second, "Test the strongest pair");
  return shown(app, name, r, s, title, { svg, action: link, more: [text, "Columns that move together sit side by side. This is not a test."], data: { columns: [{ key: "first" }, { key: "second" }, { key: "value", label: strength ? "strength" : "correlation", num: true, sort: true }, { key: "rows", num: true }], rows: r.pairs } });
}

function groupMap(app, name, r, s) {
  const title = `Group clustermap of ${r.by}`;
  const largest = Math.max(...r.values.flat().map((v) => Math.abs(v ?? 0)), 0.1);
  const svg = heatmap(title, r, { limit: largest, scaleLabel: "standard deviations from the average", pick: (i) => pick([r.by, r.rows[i]]), tip: (i, j) => `${r.by} = ${r.rows[i]} (${plural(r.sizes[i], "row")})\naverage ${r.columns[j]}: ${num(r.averages[i][j])}\n${r.values[i][j] == null ? "no values" : `${num(r.values[i][j], 2)} standard deviations from the average`}` });
  const data = { columns: [{ key: "group", label: r.by }, { key: "size", label: "rows", num: true, sort: true }, ...r.columns.map((c, j) => ({ key: `c${j}`, label: `average ${c}`, num: true, sort: true }))], rows: r.rows.map((group, i) => ({ group, size: r.sizes[i], ...Object.fromEntries(r.columns.map((_, j) => [`c${j}`, r.averages[i][j]])) })) };
  const text = "Blue: the group's average is above that of all rows. Orange: below. Small groups differ more by chance.";
  return shown(app, name, r, s, title, { svg, data, more: [text, "What is alike sits side by side."] });
}

const figureOf = (r, s) => (r.how === "rows" ? HOW.rows : `${HOW[r.how]} of ${s.up}`);
/** The table behind a chart whose numbers come with their columns. */
const tableOf = (r, figure) => ({ columns: r.columns.map((key) => ({ key, label: { rows: figure, n: "rows", [r.measure]: figure }[key] ?? byWords(key), num: r.rows.some((row) => typeof row[key] === "number"), sort: true })), rows: r.rows, total: r.pairs });

function overTime(app, name, r, s) {
  const figure = figureOf(r, s), title = r.share ? `${byWords(r.split)} within each ${r.by.split(":")[1]}` : `${figure} by ${byTitle(r.by)}${r.split ? ` and ${byWords(r.split)}` : ""}`;
  const series = r.series.map((one, k) => ({ ...one, name: !r.split ? "" : r.rest && k === r.series.length - 1 ? one.name : `${byWords(r.split)} = ${one.name}`, tone: r.rest && k === r.series.length - 1 ? "--c-rest" : TONES[k] }));
  return shown(app, name, r, s, title, { data: tableOf(r, figure), legend: r.split && legendOf(series.map((one) => [one.name, one.tone, "fill"])), svg: areas(title, { places: r.places, series, share: r.share }, { x: r.by.split(":")[0], y: r.share ? "Percent" : figure }), more: [r.split && "The part that changes least is at the bottom."] });
}

function change(app, name, r, s) {
  const figure = figureOf(r, s), split = byWords(r.split), title = `${figure} by ${split}, ${r.ends.join(" and ")}`;
  const data = { columns: [{ key: "name", label: split }, { key: "before", label: r.ends[0], num: true, sort: true }, { key: "after", label: r.ends[1], num: true, sort: true }, { key: "change", num: true, sort: true }], rows: r.rows.map((one) => ({ name: one.name, before: one.values[0], after: one.values[1], change: one.values[1] - one.values[0] })) };
  return shown(app, name, r, s, title, { data, svg: slopes(title, r.lines.map((one) => ({ ...one, pick: pick([r.split, one.name]) })), r.ends, { by: split, measure: figure }), more: ["Blue rises, orange falls, grey hardly changes."] });
}

/** One dot for each label, or two with the distance between them. */
function distances(app, name, r, s) {
  const by = byWords(r.by), alone = r.ends.length === 1, ends = r.ends.map((end) => (r.split ? end.replace(r.split, byWords(r.split)) : r.also ? `${HOW[r.how]} of ${end}`.toLowerCase().replace(end.toLowerCase(), end) : figureOf(r, s)));
  const title = alone ? `${ends[0]} by ${by}` : r.also ? `${HOW[r.how]} of ${s.up} and ${r.also} by ${by}` : `${figureOf(r, s)} by ${by} and ${byWords(r.split)}`;
  const data = { columns: [{ key: "name", label: by }, ...ends.flatMap((end, k) => [{ key: `v${k}`, label: end, num: true, sort: true }, ...(r.how === "rows" ? [] : [{ key: `n${k}`, label: "rows", num: true }])]), ...(alone ? [] : [{ key: "gap", label: "difference", num: true, sort: true }])], rows: r.rows.map((g) => ({ name: g.name, v0: g.values[0], v1: g.values[1], n0: g.n[0], n1: g.n[1], gap: g.values.some((v) => v == null) ? null : g.values[1] - g.values[0] })) };
  return shown(app, name, r, s, title, { data, legend: !alone && legendOf([[ends[0], "--c1", 0], [ends[1], "--c2", "eye"]].map((one, k) => [...one, r.also ? r.ends[k] : undefined])), svg: dots(title, r.groups.map((g) => ({ ...g, pick: pick([r.by, g.name]) })), ends, { by, measure: r.also ? HOW[r.how] : figureOf(r, s) }), more: [!alone && "The dot with a light middle is the second value. Point at a row to read the difference."] });
}

function answers(app, name, r, s) {
  const by = byWords(r.by), of = byWords(r.split), title = `How ${of} leans by ${by}`;
  return shown(app, name, r, s, title, { data: tableOf(r, figureOf(r, s)), svg: leaning(title, { ...r, groups: r.groups.map((g) => ({ ...g, pick: pick([r.by, g.name]) })) }, { by, of }), more: [r.middle == null ? "The numbers at the ends add up each side." : `Half of the answers ${r.middle} stand on each side of zero. The numbers at the ends add up each side without them.`] });
}

function bubbles(app, name, r, s) {
  const title = `${r.y} against ${r.x}, sized by ${r.size}`, sizes = new Map(), split = r.colour && !r.named;
  for (const p of r.points) if (split) sizes.set(word(p[r.colour]), (sizes.get(word(p[r.colour])) ?? 0) + 1);
  const top = [...sizes].sort((a, b) => b[1] - a[1]).slice(0, 3).map(([v]) => v).sort(), toneOf = (p) => (split ? TONES[top.indexOf(word(p[r.colour]))] ?? "--c-rest" : "--c1");
  const points = r.points.map((p) => ({ x: p[r.x], y: p[r.y], size: p[r.size], tone: toneOf(p), name: r.named && word(p[r.colour]), tip: [r.colour && `${byWords(r.colour)} = ${word(p[r.colour])}`, ...[r.x, r.y, r.size].map((c) => `${c}: ${num(p[c])}`)].filter(Boolean).join("\n") }));
  return shown(app, name, r, s, title, { data: { columns: [r.colour, r.x, r.y, r.size].filter(Boolean).map((key) => ({ key, num: key !== r.colour, sort: true })), rows: r.points }, svg: bubbleChart(title, points, { x: r.x, y: r.y }), action: testLink(app, name, "relate", r.x, r.y, "Test whether they go together"),
    legend: split && legendOf([...top.map((v, i) => [`${byWords(r.colour)} = ${v}`, TONES[i], "bubble"]), ...(sizes.size > 3 ? [["All others", "--c-rest", "ring"]] : [])]), more: [`The area of a circle is its ${r.size}. The largest is ${num(r.points[0][r.size])}.`] });
}

function days(app, name, r, s) {
  const figure = figureOf(r, s), title = `${figure} on each day of ${r.column}`;
  return shown(app, name, r, s, title, { data: { columns: [{ key: "day" }, { key: "value", label: figure, num: true, sort: true }, ...(r.how === "rows" ? [] : [{ key: "rows", num: true, sort: true }])], rows: r.days.map(([day, value, rows]) => ({ day, value, rows })) }, svg: calendar(title, r.days, { measure: r.how === "rows" ? "rows" : figure, sunday: r.week === "sunday", zero: ["rows", "sum", "unique"].includes(r.how) }) });
}

function fields(app, name, r, s) {
  const figure = figureOf(r, s), title = `${figure} by ${byWords(r.by)}${r.split ? ` and ${byWords(r.split)}` : ""}`, TOPS = [...TONES, "--c-rest"];
  const own = r.fields.map((f) => ({ ...f, pick: f.more ? undefined : pick(...(r.split ? [[r.by, f.upper], [r.split, f.name]] : [[r.by, f.name]])) }));
  return shown(app, name, r, s, title, { data: tableOf(r, figure), svg: treemap(title, { ...r, fields: own }, { by: byWords(r.by), split: r.split && byWords(r.split), rows: r.how === "rows" }), legend: r.groups.length > 0 && legendOf(r.groups.map((g, k) => [k < 3 ? `${byWords(r.by)} = ${g}` : g, TOPS[k]])) });
}

/** A few shares of a circle, and the way to the chart in which small differences show. */
function slices(app, name, r, s) {
  const figure = figureOf(r, s), by = byWords(r.by), title = `${figure} by ${by}`, { across, up, summary, where } = s;
  const action = h("a", { href: app.address("explore", { table: name, q: "chart", kind: "bars", across, up, summary, where }) }, "Show as a bar chart");
  return shown(app, name, r, s, title, { action, data: tableOf(r, figure), svg: pie(title, { ...r, fields: r.fields.map((f) => ({ ...f, pick: f.more ? undefined : pick([r.by, f.name]) })) }, { by, measure: figure, rows: r.how === "rows", ring: s.kind === "donut" }) });
}

function everyPair(app, name, r, s) {
  const title = `Scatter matrix of ${r.columns.slice(0, -1).join(", ")} and ${r.columns.at(-1)}`, best = r.pairs.filter((p) => p.value != null).sort((a, b) => Math.abs(b.value) - Math.abs(a.value))[0];
  const action = best && h("a", { href: app.address("explore", { table: name, q: "chart", kind: "scatter", across: best.first, up: best.second }) }, `Open ${best.first} and ${best.second}`);
  return shown(app, name, r, s, title, { action, data: { columns: [{ key: "first" }, { key: "second" }, { key: "value", label: "rank correlation", num: true, sort: true }, { key: "rows", num: true }], rows: r.pairs }, svg: matrix(title, r) });
}

/** One figure for each place, inside the borders that the user brought. */
function places(app, name, r, s) {
  const by = byWords(r.by), say = r.share ? (v) => pct(v, 1) : num, figure = r.share ? `Share of ${s.up}` : figureOf(r, s), title = `${figure} by ${by} on a map`;
  const steps = stepsOf(r.limits, r.share ? (v) => pct(v, 0) : undefined), rows = [...r.places.map((p) => ({ ...p, step: steps[p.step] })), ...r.without.map((p) => ({ ...p, step: "not in the borders" }))];
  const data = { columns: [{ key: "name", label: by, head: true }, { key: "value", label: figure, num: true, sort: true, ...(r.share ? { render: (row) => say(row.value) } : {}) }, ...(r.how === "rows" ? [] : [{ key: "rows", num: true, sort: true }]), { key: "step", label: "colour" }], rows };
  return shown(app, name, r, s, title, { data, numbers: true, svg: placesMap(title, { ...r, places: r.places.map((p) => ({ ...p, pick: pick([r.by, p.name]) })) }, { say, brief: r.share ? (v) => pct(v, 0) : undefined, measure: figure, by }),
    more: [`Borders: ${r.borders}, matched by ${r.names_in}.`, r.turns && "Values below and above zero have a colour of their own, pale near zero.", r.limits.length > 0 && !r.turns && (r.classes === "width" ? "Each colour is as wide as the others." : "Each colour has about as many places as the others.")] });
}

const DRAW = { map: places, line: summary, bars: summary, beside: pairs, stacked: pairs, share: pairs, heatmap: crossing, histogram: spread, box: boxes, steps: boxes, averages, curve: curves, cumulative: curves, violin: shapes, ridges: shapes, strip: shapes, swarm: shapes, scatter, trend: scatter, smooth: scatter, distance: missed, contours: hills, density, hexagons: density, together, groups: groupMap, area: overTime, slope: change, gaps: distances, lollipop: distances, lean: answers, bubbles, calendar: days, treemap: fields, pie: slices, donut: slices, matrix: everyPair };

/**
 * A chart of any kind, or the same chart for each group. `drawn` = {kind, title, result, settings}. The heading says what
 * is in it, and the usual name of the chart stands below, so that it is found again under the name that was chosen.
 */
export function drawChart(app, name, drawn) {
  const shown = drawing(app, name, drawn), [box] = shown;
  if (drawn.title && !box.querySelector("h2").textContent.startsWith(drawn.title)) box.querySelector(".lead").before(h("p", { class: "called" }, h("small", null, drawn.title)));
  return shown;
}
function drawing(app, name, { kind, result: r, settings: s }) {
  if (!r.panels) return DRAW[kind](app, name, r, s);
  const bare = Object.assign(Object.create(app), { bare: true }), whole = DRAW[kind](bare, name, r, s), column = r.panels_of;
  // The colours belong to the same groups in every panel, also in one where another group is larger.
  const parts = r.panels.map((p) => ({ ...p, ...DRAW[kind](bare, name, { ...p.result, colours: whole.top }, s) }));
  const [first] = parts, title = `${whole.title}, for each ${column}`;
  const data = { columns: [{ key: "panel_of", label: column }, ...first.data.columns], rows: parts.flatMap((p) => p.data.rows.map((row) => ({ panel_of: p.name, ...row }))) };
  const svg = panels(title, parts, { column, own: s.options?.axes === "own" });
  const words = fold("Each panel in words", h("ul", null, r.panels.map((p) => h("li", null, h("b", null, `${column} = ${p.name}: `), p.sentence))));
  return [...shown(app, name, r, s, title, { svg, data, legend: whole.legend }), words];
}
