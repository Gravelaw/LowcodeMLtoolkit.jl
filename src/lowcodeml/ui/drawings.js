// The figures and tables that are made of an answer: on Explore, and again in the report after an update.
import { num, pct, plural, pText, range } from "./core.js";
import { bars, boxPlot, heatmap, intervals, legendOf, line, lines, scatterPlot, steps, timeline } from "./charts.js";
import { picture } from "./chart-file.js";
import { drawChart } from "./pages-charts.js";
import { axis, futureFigure } from "./pages-forecast.js";

const TONES = ["--c1", "--c2", "--c3"], REST = "--c-rest";
export const NOT_YET = "Share not yet happened";
export const ratio = (v) => (v >= 0.001 && v < 1000 ? v.toPrecision(3) : num(v, 3)); // 0.940, not 0.94 beside 0.951
/** Names and colours for lines: three colours, and grey for the others, which then carry their names. */
export const toned = (list) => list.map((one, i) => ({ ...one, tone: TONES[i] ?? REST }));
export const legend = (list) => legendOf([...list.slice(0, 3).map((g) => [g.name, g.tone]), ...(list.length > 3 ? [[list.length > 4 ? "Others" : list[3].name, REST]] : [])]);

const inPoints = (v) => `${num(100 * v)} point${num(100 * v) === "1" ? "" : "s"}`;
/** One difference with its range, beside no difference or the limits that somebody set. */
function gapOf(r, title, label, say, factor = 1) {
  const level = r.range_level ?? 95, [low, high] = r.interval, data = { columns: [{ key: "label", label: "difference", head: true }, { key: "estimate", label: "difference", num: true, render: (t) => say(t.estimate) }, { key: "low", label: `${level}% low`, num: true, render: (t) => say(t.low) }, { key: "high", label: `${level}% high`, num: true, render: (t) => say(t.high) }], rows: [{ label, estimate: r.estimate, low, high }] };
  const row = { label, estimate: factor * r.estimate, interval: [factor * low, factor * high], tip: `${say(r.estimate)}\n${say(low)} to ${say(high)}` };
  return { title, data, svg: intervals(title, [row], r.limits ? { zero: null, limits: r.limits, label: "The dashed lines are your limits." } : { label: `Difference${factor === 100 ? " in points" : ""}. The dashed line means no difference.` }), note: `The line is the ${level}% range.${r.limits ? " Small enough to ignore means that all of it lies between your limits." : ""}${r.assumptions ? ` ${r.assumptions}` : ""}` };
}

/** An A/B test: the difference first, then each version, then who saw which. */
function versions(r, p) {
  const share = r.kind === "share", points = inPoints, [old, fresh] = r.groups.map((g) => g.group), what = share ? `Share of "${r.label}"` : `Average ${p.outcome}`;
  const rows = r.groups.map((g) => ({ group: g.group, n: g.n, value: share ? g.share : g.mean, low: share ? g.interval[0] : g.low, high: share ? g.interval[1] : g.high })), say = share ? (v) => pct(v) : num, by = 100 ** share;
  const each = `${what} by ${p.version}`, cell = (key, label) => ({ key, label, num: true, render: (g) => say(g[key]) });
  const seen = { columns: [{ key: "group", label: p.version, head: true }, { key: "came", label: "visitors", num: true }, { key: "planned", label: "expected", num: true }], rows: r.groups.map((g, i) => ({ group: g.group, came: r.visitors.counts[i], planned: Math.round(r.visitors.expected[i]) })) };
  return { figures: [
    gapOf(r, `${what}: difference`, `${fresh} − ${old}`, share ? points : num, by),
    { title: each, data: { columns: [{ key: "group", label: p.version, head: true }, { key: "n", label: "rows", num: true }, cell("value", share ? "share" : "average"), cell("low", "95% low"), cell("high", "95% high")], rows }, svg: intervals(each, rows.map((g) => ({ label: g.group, estimate: by * g.value, interval: [by * g.low, by * g.high], tip: `${say(g.value)}\n${say(g.low)} to ${say(g.high)}\n${num(g.n)} rows` })), { zero: null, label: share ? `${what} in %` : what }), note: "The lines are the 95% ranges of each version." },
    { title: "Visitors of each version", tableFirst: true, data: seen, svg: bars("Visitors of each version", seen.rows.map((g) => ({ label: g.group, value: g.came, tip: `${num(g.came)} visitors\n${num(g.planned)} planned` }))), note: r.visitors.fair ? "They were shared out as planned." : "They were not shared out as planned. Find out why first." },
  ] };
}

/** How the chance to find a difference grows with the rows, and what other differences need. */
export function planned(r) {
  const title = "Chance to find the difference", unit = r.kind === "average" ? num : inPoints, points = r.curve.map((c) => ({ x: c.rows, y: 100 * c.chance, said: pct(c.chance) }));
  return [
    { title, data: { columns: [{ key: "rows", label: "rows per group", num: true, head: true }, { key: "chance", label: "chance to find it", num: true, render: (c) => pct(c.chance) }], rows: r.curve }, svg: lines(title, [{ name: "Chance", tone: "--c1", points }], { x: "Rows per group", y: "Chance to find it in %" }, { x: r.rows, text: `${num(r.rows)} rows` }, { zero: true, half: 100 * r.power }), note: `The dashed line across is ${pct(r.power, 0)}, the chance that is usual for a plan.` },
    { title: "Rows for other differences", only: "table", data: { columns: [{ key: "smallest", label: "Smallest difference", num: true, head: true, render: (o) => unit(o.smallest) }, { key: "rows", label: "Rows per group", num: true, render: (o) => (o.rows == null ? "over 10 million" : num(o.rows)) }], rows: r.others } },
  ];
}

function groups(r, p) {
  const data = { columns: [{ key: "group", label: p.group }, { key: "n", label: "rows", num: true }, { key: "mean", label: "average", num: true }, { key: "median", num: true }, { key: "sd", label: "spread (SD)", num: true }], rows: r.groups };
  const figures = [];
  if (r.averages) {
    const title = `Average ${p.value} by ${p.group}, with ${p.baseline} held equal`, raw = Object.fromEntries(r.groups.map((g) => [g.group, g]));
    const rows = r.averages.map((a) => ({ group: a.group, n: raw[a.group].n, before: raw[a.group].before, mean: raw[a.group].mean, estimate: a.estimate, low: a.interval[0], high: a.interval[1] }));
    const wide = { columns: [{ key: "group", label: p.group, head: true }, { key: "n", label: "rows", num: true }, { key: "before", label: p.baseline, num: true }, { key: "mean", label: "average as it is", num: true }, { key: "estimate", label: "held equal", num: true }, { key: "low", label: "95% low", num: true }, { key: "high", label: "95% high", num: true }], rows };
    figures.push({ title, data: wide, svg: intervals(title, rows.map((a) => ({ label: `${p.group} = ${a.group}`, estimate: a.estimate, interval: [a.low, a.high], tip: `${num(a.estimate)}\n${num(a.low)} to ${num(a.high)}\n${num(a.n)} rows` })), { zero: null, label: `Average ${p.value}` }), note: `What each group would average if all had started at ${num(r.average_before)}. The lines are 95% ranges.` });
  } else if (r.differences && r.interval) {
    const title = `${r.boxes ? "Typical" : "Average"} difference in ${p.value} within pairs`;
    figures.push({ title, data, svg: intervals(title, [{ label: "Difference", estimate: r.estimate, interval: r.interval, tip: `${num(r.estimate)}\n${range(r.interval)}` }], { label: "The dashed line means no difference." }) });
  } else if (r.boxes) {
    const title = `${p.value} by ${p.group}`;
    figures.push({ title, data, svg: boxPlot(title, r.boxes, p.value, { by: p.group }), note: "The box holds the middle half of the rows, and the line in it is the middle value. Rings are values far from the rest." });
  } else {
    const title = `Average ${p.value} by ${p.group}`;
    const drawn = r.groups.map((g) => {
      return { label: `${p.group} = ${g.group}`, estimate: g.mean, interval: g.low == null ? null : [g.low, g.high], tip: `Average ${num(g.mean)}\n${g.low == null ? "one row, no range" : `${num(g.low)} to ${num(g.high)}`}\n${num(g.n)} rows` };
    });
    const middle = drawn.reduce((sum, d) => sum + d.estimate, 0) / drawn.length;
    figures.push({ title, data, svg: intervals(title, drawn, { zero: middle, label: `Average ${p.value}. The dashed line is the mean of the groups.` }), note: "The lines are the 95% ranges of each average." });
  }
  if (r.limits || r.assumptions) figures.unshift(gapOf(r, `Average ${p.value}: difference`, `${r.groups[0].group} − ${r.groups[1].group}`, num));
  if (r.pairs?.length && "chance" in r.pairs[0] && r.p != null) {
    const rows = r.pairs.map((t) => ({ label: `${t.first} above ${t.second}`, estimate: t.chance, interval: t.interval, low: t.interval?.[0], high: t.interval?.[1], p: t.p, tip: t.interval ? `${pct(t.chance)}\n${pct(t.interval[0])} to ${pct(t.interval[1])}` : `${pct(t.chance)}\nThe groups do not overlap` }));
    const title = "Which groups differ", share = (key) => (t) => (t[key] == null ? "" : pct(t[key]));
    figures.push({ title, data: { columns: [{ key: "label", label: "pair" }, { key: "estimate", label: "chance", num: true, render: share("estimate") }, { key: "low", num: true, render: share("low") }, { key: "high", num: true, render: share("high") }, { key: "p", label: "p (adjusted)", num: true, render: (t) => pText(t.p) }], rows }, svg: intervals(title, rows, { zero: 0.5, label: "Chance that a value of the first group is larger. At the dashed line it is one half." }), note: "The ranges allow for the number of pairs. A range across the dashed line may be chance." });
  } else if (r.pairs?.some((t) => t.interval)) {
    const rows = r.pairs.map((t) => ({ label: `${t.first} − ${t.second}`, estimate: t.difference, interval: t.interval, low: t.interval?.[0], high: t.interval?.[1], p: t.p, tip: `${num(t.difference)}\n${t.interval ? range(t.interval) : "too few for a range"}` }));
    const title = r.control ? `Each group against ${r.control}` : "Which groups differ";
    figures.push({ title, data: { columns: [{ key: "label", label: "pair" }, { key: "estimate", label: "difference", num: true }, { key: "low", num: true }, { key: "high", num: true }, { key: "p", label: "p (adjusted)", num: true, render: (t) => pText(t.p) }], rows }, svg: intervals(title, rows, { label: `Difference in ${p.value}. A range across the dashed line may be chance.` }) });
  }
  return { figures };
}

function visits(r, p) {
  const [treated, base] = r.arms, title = `Difference in ${p.outcome} at each visit`, along = `${p.outcome} over the visits`;
  const at = (a, v) => r.averages.find((one) => one.arm === a && one.visit === v), tones = ["--c1", "--c2"];
  const rows = r.visits.map((v) => ({ ...v, low: v.interval[0], high: v.interval[1], treated: at(treated, v.visit).estimate, base: at(base, v.visit).estimate, n: v.patients.join(" and ") }));
  const data = { columns: [{ key: "visit", label: p.visit }, { key: "treated", label: `${p.arm} = ${treated}`, num: true }, { key: "base", label: `${p.arm} = ${base}`, num: true }, { key: "estimate", label: "difference", num: true }, { key: "low", label: "95% low", num: true }, { key: "high", label: "95% high", num: true }, { key: "se", label: "std. error", num: true }, { key: "n", label: "patients" }], rows };
  const names = r.visits.map((v) => v.visit), points = (a, keys) => names.map((v, i) => [i, ...keys(at(a, v))]);
  const figures = [
    { title, data, svg: intervals(title, r.visits.map((v) => ({ label: `${p.visit} = ${v.visit}`, estimate: v.estimate, interval: v.interval, tip: `${num(v.estimate)}\n${range(v.interval)}\n${v.patients.join(" and ")} patients` })), { label: `'${treated}' minus '${base}'. The dashed line means no difference.` }), note: `The p-value is that of ${p.visit} = ${r.main_visit}. The ranges of the other visits are not adjusted for looking at several.` },
    { title: along, legend: legendOf(r.arms.map((a, i) => [`${p.arm} = ${a}`, tones[i]])), svg: timeline(along, { times: names, lines: r.arms.map((a, i) => ({ name: a, tone: tones[i], dashed: i === 1, points: points(a, (one) => [one.estimate]) })), bands: r.arms.map((a, i) => ({ name: a, tone: tones[i], points: points(a, (one) => one.interval) })) }, { x: p.visit, y: `Average ${p.outcome}` }),
      data: { columns: [{ key: "visit", label: p.visit }, { key: "arm", label: p.arm }, { key: "patients", num: true }, { key: "estimate", label: "average", num: true }, { key: "low", label: "95% low", num: true }, { key: "high", label: "95% high", num: true }], rows: r.averages.map((a) => ({ ...a, low: a.interval[0], high: a.interval[1] })) }, note: `Averages of the model, also for patients who missed a visit. The bands are 95% ranges. ${r.averages_note ?? ""}`.trim() },
  ];
  return { figures };
}

function labels(r, p) {
  if (r.layers) return insideLayers(r, p);
  const { rows, columns: labels, counts, standardized_residuals: residuals } = r.table;
  const data = { columns: [{ key: "row", label: p.first }, ...labels.map((label, i) => ({ key: `c${i}`, label, num: true })), { key: "total", label: "rows", num: true }], rows: rows.map((row, i) => ({ row, i, total: counts[i].reduce((a, b) => a + b, 0), ...Object.fromEntries(labels.map((_, j) => [`c${j}`, counts[i][j]])) })) };
  const part = `Shares within each ${p.first}`, share = (v, total) => (total ? pct(v / total) : "");
  const more = [{ title: part, columns: data.columns, rows: data.rows.map((row) => Object.fromEntries(Object.entries(row).map(([k, v]) => [k, /^c\d/.test(k) ? share(v, row.total) : v]))) }];
  return { figures: [], data, more };
}

const points = (v) => num(100 * v, 1);
/** A share at each moment, or one share, and which moments differ. */
function sharesOf(r, p) {
  const over = p.moment, title = over ? `Share of ${r.label} by ${over}` : `Share of ${r.label} in ${p.outcome}`;
  const data = { columns: [{ key: "group", label: over || "Rows", head: true }, { key: "n", label: over ? "people" : "rows", num: true }, { key: "count", label: `said ${r.label}`, num: true }, ...[["share", "share"], ["low", "95% low"], ["high", "95% high"]].map(([key, label]) => ({ key, label, num: true, render: (g) => pct(g[key]) }))], rows: r.groups };
  const drawn = r.groups.map((g) => ({ label: over ? `${over} = ${g.group}` : `${num(g.n)} rows`, estimate: 100 * g.share, interval: [100 * g.low, 100 * g.high], tip: `${pct(g.share)} (${pct(g.low)} to ${pct(g.high)})\n${num(g.count)} of ${num(g.n)}` }));
  const expected = over || p.expected == null ? null : 100 * p.expected;
  const figures = [{ title, data, svg: intervals(title, drawn, { zero: expected, label: `Share in %${expected == null ? "" : `. The dashed line is the expected ${num(expected)}%.`}` }), note: over ? "The lines are the 95% ranges of each share. They may overlap although the same people changed clearly: the test looks at who changed." : "The line is the 95% range." }];
  if (r.changes) {
    const [before, after] = r.groups.map((g) => g.group), rows = [[`To ${r.label}`, r.changes.gained], [`Away from ${r.label}`, r.changes.lost], ["The same", r.changes.same]].map(([label, value]) => ({ label, value })), changed = `Who changed from ${before} to ${after}`;
    figures.push({ title: changed, svg: bars(changed, rows), data: { columns: [{ key: "label", label: "change", head: true }, { key: "value", label: "people", num: true }], rows } });
  }
  if (r.pairs) {
    const rows = r.pairs.map((t) => ({ label: `${t.first} − ${t.second}`, estimate: 100 * t.estimate, interval: t.interval.map((v) => 100 * v), low: 100 * t.interval[0], high: 100 * t.interval[1], p: t.p, tip: `${points(t.estimate)} points\n${points(t.interval[0])} to ${points(t.interval[1])}` }));
    const which = "Which moments differ";
    figures.push({ title: which, data: { columns: [{ key: "label", label: "pair", head: true }, { key: "estimate", label: "difference", num: true }, { key: "low", num: true }, { key: "high", num: true }, { key: "p", label: "p (adjusted)", num: true, render: (t) => pText(t.p) }], rows }, svg: intervals(which, rows, { label: "Difference in percentage points. A range across the dashed line may be chance." }) });
  }
  return { figures };
}

/** The points behind a correlation, always shown: a curve or one far point changes what the number means. */
function together(r, p) {
  const title = `${p.first} and ${p.second}`, left = p.factors?.length ? `, what ${p.factors.join(", ")} leave${p.factors.length > 1 ? "" : "s"} unexplained` : "", ranked = left && p.method === "spearman" ? " (ranks)" : "";
  const data = { columns: [{ key: "what", label: "figure", head: true }, { key: "estimate", label: "correlation", num: true }, { key: "low", label: "95% low", num: true }, { key: "high", label: "95% high", num: true }, { key: "p", num: true, render: (t) => pText(t.p) }], rows: [{ what: r.method, estimate: r.estimate, low: r.interval?.[0] ?? null, high: r.interval?.[1] ?? null, p: r.p }] };
  if (!r.points) return { figures: [], data };
  const { x, y, of } = r.points;
  return { figures: [{ title, data, svg: scatterPlot(title, x.map((v, i) => ({ x: v, y: y[i] })), { x: `${p.first}${left}${ranked}`, y: `${p.second}${left && ", the same"}${ranked}` }), note: `${x.length < of ? `${num(x.length)} of ${num(of)} rows are drawn. ` : ""}A curve, or one point far from the rest, can make the number misleading.` }] };
}

function change(r) {
  const total = r.how === "sum", word = total ? "total" : "average";
  const [a, b] = total ? ["from_rows", "from_average"] : ["mix", "rate"], [aWords, bWords] = total ? ["from more or fewer rows", "from a different average"] : ["from its share of rows", "from its own average"];
  const top = r.segments.slice(0, 15).map((g) => ({ label: `${g.segment}: ${g.value}`, value: g.contribution, tip: `${num(g.contribution)}\n${aWords}: ${num(g[a])}\n${bWords}: ${num(g[b])}\n${num(g.rows_before)} → ${num(g.rows_after)} rows` }));
  const title = `What moved the ${word} of ${r.value}`;
  const data = { columns: [{ key: "segment", label: "column" }, { key: "value" }, { key: "contribution", label: "change", num: true }, { key: a, label: aWords, num: true }, { key: b, label: bWords, num: true }, { key: "rows_before", num: true, label: "rows before" }, { key: "rows_after", num: true, label: "rows after" }], rows: r.segments };
  const side = (s) => `${num(total ? s.sum : s.mean)} (${plural(s.rows, "row")} ${s.label ? `of ${s.label}` : `where ${s.filter}`})`;
  const periods = [["Before", side(r.before)], ["After", side(r.after)], ["Change", num(r.estimate)], r.interval && ["95% range", range(r.interval)], r.parts && ["Because of the number of rows", num(r.parts.from_rows)], r.parts && ["Because of the average", num(r.parts.from_average)]];
  const text = `${r.sentence} Before: ${side(r.before)}. After: ${side(r.after)}.`;
  return { title, text, periods, figures: [{ title, data, svg: bars(title, top), note: "Within one column, the parts add up to the whole change." }], plain: true };
}

/** What happens from step to step: the shares with their ranges, or the spread of the numbers. */
function stepped(r, p) {
  if (r.boxes) {
    const title = `${p.outcome} by ${p.steps}`, columns = [{ key: "group", label: p.steps, head: true }, { key: "n", label: "rows", num: true }, { key: "mean", label: "average", num: true }, { key: "median", num: true }, { key: "sd", label: "spread (SD)", num: true }];
    return { figures: [{ title, data: { columns, rows: r.groups }, svg: boxPlot(title, r.boxes, p.outcome, { by: p.steps }), note: "The steps from the lowest to the highest. The box holds the middle half of the rows, and the line in it is the middle value." }] };
  }
  const title = `Share of ${r.label} by ${p.steps}`, columns = [{ key: "group", label: p.steps, head: true }, { key: "n", label: "rows", num: true }, { key: "count", label: `said ${r.label}`, num: true }, ...[["share", "share"], ["low", "95% low"], ["high", "95% high"]].map(([key, label]) => ({ key, label, num: true, render: (g) => pct(g[key]) }))];
  const drawn = r.groups.map((g) => ({ label: `${p.steps} = ${g.group}`, estimate: 100 * g.share, interval: [100 * g.low, 100 * g.high], tip: `${pct(g.share)} (${pct(g.low)} to ${pct(g.high)})\n${num(g.count)} of ${num(g.n)}` }));
  return { figures: [{ title, data: { columns, rows: r.groups }, svg: intervals(title, drawn, { zero: null, label: "Share in %" }), note: "The steps from the lowest to the highest, each with its 95% range." }] };
}

/** The average outcome of each label with the other factors held equal, and which labels differ. */
/** Kappa on its own scale, or the differences of two instruments against their size. */
function agreement(r, p) {
  if (r.limits) {
    const [a, b] = p.columns, title = `${a} minus ${b}, by the size of the value`, [low, high] = r.limits, lines = [["average difference", { value: r.estimate, interval: r.interval }], ["upper limit", high], ["lower limit", low]];
    const data = { columns: [{ key: "what", label: "figure", head: true }, { key: "value", label: `${a} − ${b}`, num: true }, { key: "low", label: "95% low", num: true }, { key: "high", label: "95% high", num: true }], rows: lines.map(([what, { value, interval }]) => ({ what, value, low: interval[0], high: interval[1] })) };
    if (!r.points) return { figures: [], data };
    const levels = lines.map(([what, { value, interval }], i) => ({ y: value, low: interval[0], high: interval[1], tone: i ? "--c3" : "--c2", dashed: i > 0, what }));
    return { figures: [{ title, data, legend: legendOf([["Average difference", "--c2"], ["Limits for 95% of single differences", "--c3"]]), svg: scatterPlot(title, r.points.map(([x, y]) => ({ x, y })), { x: `Average of ${a} and ${b}`, y: `${a} − ${b}` }, { zero: true, levels }), note: `Each point is a row. The shaded strips are the 95% ranges of the three lines.${r.points.length < r.n.used ? ` ${num(r.points.length)} of ${num(r.n.used)} rows are drawn.` : ""}` }] };
  }
  const of = r.raters ? [{ first: "All", second: null, kappa: r.estimate, interval: r.interval, same: r.same_share }, ...r.raters.filter((t) => t.kappa != null)] : [{ first: p.columns[0], second: p.columns[1], kappa: r.estimate, interval: r.interval, same: r.same_share }];
  const title = "How well they agree", rows = of.map((t) => ({ label: t.second == null ? `All ${p.columns.length} together` : `${t.first} and ${t.second}`, same: t.same, estimate: t.kappa, interval: t.interval, low: t.interval?.[0], high: t.interval?.[1], tip: `kappa ${num(t.kappa, 2)} (${t.interval ? range(t.interval) : "no range"})\n${pct(t.same)} the same label` }));
  const data = { columns: [{ key: "label", label: "raters", head: true }, { key: "same", label: "same label", num: true, render: (t) => pct(t.same) }, { key: "estimate", label: "kappa", num: true, render: (t) => num(t.estimate, 2) }, { key: "low", label: "95% low", num: true, render: (t) => num(t.low, 2) }, { key: "high", label: "95% high", num: true, render: (t) => num(t.high, 2) }], rows };
  const figures = [{ title, data, svg: intervals(title, rows, { limits: [1], label: "Kappa: 0 is what chance gives, 1 is always the same" }), note: "The lines are 95% ranges." }];
  if (r.table) {
    const { rows: names, counts } = r.table, [a, b] = p.columns, which = `Labels of ${a} and ${b}`, most = Math.max(...counts.flat());
    figures.push({ title: which, svg: heatmap(which, { rows: names.map((v) => `${a}: ${v}`), columns: names.map((v) => `${b}: ${v}`), values: counts, row_tree: [], column_tree: [] }, { limit: most, lowest: 0, digits: 0, scaleLabel: "rows", tip: (i, j) => `${a}: ${names[i]}\n${b}: ${names[j]}\n${plural(counts[i][j], "row")}` }), data: { columns: [{ key: "row", label: a, head: true }, ...names.map((v, j) => ({ key: `c${j}`, label: `${b}: ${v}`, num: true }))], rows: names.map((row, i) => ({ row, ...Object.fromEntries(names.map((_, j) => [`c${j}`, counts[i][j]])) })) }, note: "Rows on the line from the top left to the bottom right got the same label from both." });
  }
  return { figures };
}
/** Odds ratios of two answers inside each layer, and the one for all of them. */
function insideLayers(r, p) {
  const title = `Odds of ${r.of.label}: ${r.of.rows[0]} against ${r.of.rows[1]}`, all = { layer: "All layers together", n: r.n.used, odds_ratio: r.estimate, interval: r.interval, shares: [null, null] };
  const rows = [...r.layers, all].map((t) => ({ ...t, ratio: t.odds_ratio == null ? "nothing to compare" : `${ratio(t.odds_ratio)}${t.interval ? ` (${t.interval.map(ratio).join(" to ")})` : ""}` }));
  const data = { columns: [{ key: "layer", label: p.within, head: true }, { key: "n", label: "rows", num: true }, ...r.of.rows.map((label, i) => ({ key: `s${i}`, label: `${label}: share of ${r.of.label}`, num: true, render: (t) => (t.shares[i] == null ? "" : pct(t.shares[i])) })), { key: "ratio", label: "odds ratio (95% range)" }], rows: rows.map((t) => ({ ...t, s0: t.shares[0], s1: t.shares[1] })) };
  return { figures: [{ title, data, tableFirst: true, svg: intervals(title, rows.filter((t) => t.interval).map((t) => ({ label: t.layer, estimate: Math.log(t.odds_ratio), interval: t.interval.map(Math.log), tip: `${t.ratio}\n${plural(t.n, "row")}` })), { label: "Logarithm of the odds ratio: right of 0 the odds are higher" }), note: `An odds ratio of 1 means no difference. Without the layers it would be ${ratio(r.without_layers)}.` }] };
}
function survey(r, p) {
  if (r.terms) return factors(r, p);
  const share = r.label != null, say = (v) => (share ? pct(v) : num(v)), by = p.by, what = share ? `Share of ${r.label}` : `Average ${p.outcome}`, title = by ? `${what} by ${by}` : what, f = share ? 100 : 1;
  const data = { columns: [{ key: "group", label: by || "Rows", head: true }, { key: "n", label: "rows", num: true }, ...[["estimate", share ? "share" : "average"], ["low", "95% low"], ["high", "95% high"], ["plain", "without weights"]].map(([key, label]) => ({ key, label, num: true, render: (g) => say(g[key]) })), { key: "design_effect", label: "design effect", num: true, render: (g) => (g.design_effect == null ? "" : num(g.design_effect, 2)) }], rows: r.groups };
  const figures = [{ title, data, svg: intervals(title, r.groups.map((g) => ({ label: by ? `${by} = ${g.group}` : g.group, estimate: f * g.estimate, interval: [f * g.low, f * g.high], tip: `${say(g.estimate)} (${say(g.low)} to ${say(g.high)})\n${plural(g.n, "row")}\nwithout weights ${say(g.plain)}` })), { zero: null, label: share ? "Share in %" : `Average ${p.outcome}` }), note: "The lines are 95% ranges. A design effect of 2 means that the way of drawing the sample costs half of its rows." }];
  if (r.pairs) {
    const rows = r.pairs.map((t) => ({ label: `${t.first} − ${t.second}`, estimate: f * t.estimate, interval: t.interval.map((v) => f * v), low: f * t.interval[0], high: f * t.interval[1], p: t.p, tip: `${num(f * t.estimate, 3)}\n${range(t.interval.map((v) => f * v))}\np ${pText(t.p)}` })), which = "Which groups differ";
    figures.push({ title: which, data: { columns: [{ key: "label", label: "pair", head: true }, { key: "estimate", label: "difference", num: true }, { key: "low", num: true }, { key: "high", num: true }, { key: "p", label: "p (adjusted)", num: true, render: (t) => pText(t.p) }], rows }, svg: intervals(which, rows, { label: `Difference${share ? " in percentage points" : ""}. A range across the dashed line may be chance.` }), note: "Ranges and p-values allow for how many pairs there are." });
  }
  return { figures };
}
function rising(r, p) {
  const title = `${p.value} over time, with its trend`, data = { columns: [{ key: "time", label: p.time }, { key: "value", label: p.value, num: true }, { key: "line", label: "trend", num: true }], rows: r.points ?? [] };
  if (!r.points) return { figures: [], data };
  const [times, at] = axis(r.points);
  return { figures: [{ title, data, legend: legendOf([[p.value, "--ink"], ["Trend (Sen's slope)", "--c1"]]), svg: timeline(title, { times, lines: [{ name: p.value, tone: "--ink", points: r.points.map((t) => [at(t), t.value]) }, { name: "trend", tone: "--c1", points: r.points.map((t) => [at(t), t.line]) }] }, { x: p.time, y: p.value }), note: `${r.season > 1 ? "The season is still in the values shown here. It was taken out for the test. " : ""}The line is the middle of the slopes between all pairs of periods.` }] };
}
function averagesOf(r, p) {
  const chance = r.positive != null, times = chance || r.terms.some((t) => t.rate_ratio != null), title = chance ? `Chance of "${r.positive}" by ${r.average_of}, others held equal` : `Average ${p.outcome} by ${r.average_of}, others held equal`;
  const say = (v) => (v == null ? "" : chance ? pct(v) : num(v)), name = (a) => (a.within ? `${a.group}, ${a.within}` : a.group), size = (v) => (v == null ? null : chance ? 100 * v : v);
  const rows = r.averages.map((a) => ({ label: name(a), estimate: a.estimate, low: a.interval?.[0], high: a.interval?.[1] })), shown = (key, label) => ({ key, label, num: true, render: (a) => (key === "estimate" && a.estimate == null ? "no such rows" : say(a[key])) });
  const pairs = r.pairs.map((t) => {
    const value = times ? t.odds_ratio ?? t.rate_ratio : t.difference;
    return { label: `${t.first} ${times ? "/" : "−"} ${t.second}${t.within ? `, ${t.within}` : ""}`, value, estimate: times ? Math.log(value) : value, interval: times ? t.interval.map(Math.log) : t.interval, low: t.interval[0], high: t.interval[1], p: t.p, tip: `${ratioOr(times, value)}\n${t.interval.map((v) => ratioOr(times, v)).join(" to ")}\nadjusted p ${pText(t.p)}` };
  });
  const which = `Which labels of ${r.average_of} differ`, told = (key, label) => ({ key, label, num: true, render: (t) => ratioOr(times, t[key]) });
  return [
    { title, data: { columns: [{ key: "label", label: r.average_of, head: true }, shown("estimate", chance ? "chance" : "average"), shown("low", "95% low"), shown("high", "95% high")], rows }, svg: intervals(title, rows.filter((a) => a.estimate != null).map((a) => ({ label: a.label, estimate: size(a.estimate), interval: [size(a.low), size(a.high)], tip: `${say(a.estimate)}\n${say(a.low)} to ${say(a.high)}` })), { zero: null, label: chance ? "Chance in %" : `Average ${p.outcome}` }), note: r.weights === "data" ? "The other labels count as often as they are in the rows." : "Each label of the other factors counts the same, and numbers stand at their average." },
    pairs.length > 0 && { title: which, data: { columns: [{ key: "label", label: "pair", head: true }, told("value", chance ? "odds ratio" : times ? "ratio" : "difference"), told("low", "low"), told("high", "high"), { key: "p", label: "p (adjusted)", num: true, render: (t) => pText(t.p) }], rows: pairs }, svg: intervals(which, pairs, { label: `${times ? `Logarithm of the ${chance ? "odds ratio" : "ratio"}` : `Difference in ${p.outcome}`}. A range across the dashed line may be chance.` }), note: "The ranges allow for the number of pairs." },
  ].filter(Boolean);
}
const ratioOr = (chance, v) => (chance ? ratio(v) : num(v));

/** Counts are read as a ratio of averages, chances and steps as a ratio of odds. */
const RATIOS = { rate: ["ratio", "How many times as many: the ratio of two averages"], odds: ["odds ratio", "Odds ratio"] };

function factors(r, p) {
  const terms = r.terms.filter((t) => t.term !== "(intercept)"), kind = ["odds", "rate"].find((k) => r.terms.some((t) => t[`${k}_ratio`] != null)), beside = r.terms.some((t) => t.usual);
  const data = { columns: [{ key: "term" }, { key: "estimate", label: kind ? `estimate (log${kind === "odds" ? "-odds" : ""})` : beside ? "estimate, far rows count less" : "estimate", num: true }, { key: "low", label: "95% low", num: true }, { key: "high", label: "95% high", num: true }, { key: "se", label: "std. error", num: true }, { key: "p", num: true, render: (t) => pText(t.p) }, ...(kind ? [{ key: "ratio", label: `${RATIOS[kind][0]} (95% range)` }] : []), ...(beside ? [{ key: "plain", label: "usual regression (95% range)" }] : [])], rows: r.terms.map((t) => ({ ...t, low: t.interval[0], high: t.interval[1], ratio: !kind || t.term === "(intercept)" ? "" : `${ratio(t[`${kind}_ratio`])} (${t[`${kind}_interval`].map(ratio).join(" to ")})`, plain: t.usual ? `${num(t.usual.estimate)} (${range(t.usual.interval)})` : "" })) };
  const adjusted = r.averages && averagesOf(r, p);
  const effects = r.marginal_effects?.map((m) => ({ label: m.term, value: m.average_change_in_probability }));
  const figures = [
    ...(adjusted ?? []),
    { title: `Factors that go with ${p.outcome}`, tableFirst: true, data, svg: intervals("Factors", terms.map((t) => ({ label: t.term, estimate: t.estimate, interval: t.interval, tip: `${num(t.estimate)}\n${range(t.interval)}\np ${pText(t.p)}` })), { label: r.estimand }) },
    beside && { title: "With and without the pull of far rows", svg: intervals("Both regressions", terms.flatMap((t) => [{ label: `${t.term}, far rows count less`, estimate: t.estimate / size(t), interval: t.interval.map((v) => v / size(t)), tip: `${num(t.estimate)}\n${range(t.interval)}` }, { label: `${t.term}, usual`, estimate: t.usual.estimate / size(t), interval: t.usual.interval.map((v) => v / size(t)), tip: `${num(t.usual.estimate)}\n${range(t.usual.interval)}` }]), { label: "Each factor measured by the largest end of its two ranges" }), data: { columns: [data.columns[0], data.columns[1], data.columns.at(-1)], rows: data.rows }, note: "Where the two lines of a factor lie apart, a few far rows make the difference." },
    r.least_rows?.length > 0 && { title: "Rows that count least", here: true, tableFirst: true, svg: bars("Weight of each row", r.least_rows.map((t, i) => ({ label: t.id ?? `Row ${i + 1}`, value: t.weight })), { format: pct }), data: { columns: [...(r.least_rows[0].id != null ? [{ key: "id", label: "ID", head: true }] : []), { key: "value", label: p.outcome, num: true }, { key: "expected", num: true }, { key: "weight", label: "counts as", num: true, render: (t) => pct(t.weight) }], rows: r.least_rows }, note: `${num(r.least_of)} rows count less than a whole row. These ${num(r.least_rows.length)} count least: look whether a value is wrong. They are not sent to assistants and stay out of reports.` },
    r.by_step && r.one_effect_p < 0.05 && { title: "Odds ratio at each step", tableFirst: true, svg: intervals("Odds ratio at each step", r.by_step.flatMap((s) => s.odds_ratios.map((v, i) => ({ label: `${r.by_step_terms[i]}: ${s.step}`, estimate: Math.log(v), interval: null, tip: ratio(v) }))), { label: "Logarithm of the odds ratio" }), data: { columns: [{ key: "step", head: true }, ...r.by_step_terms.map((t, i) => ({ key: `f${i}`, label: t, num: true, render: (s) => ratio(s[`f${i}`]) }))], rows: r.by_step.map((s) => ({ step: s.step, ...Object.fromEntries(s.odds_ratios.map((v, i) => [`f${i}`, v])) })) }, note: "One effect for all steps would show about the same number in each column." },
    effects && { title: `Average change in the chance of "${r.positive}"`, svg: bars("Average change in chance", effects, { format: (v) => `${(100 * v).toFixed(1)} pts` }), data: { columns: [{ key: "label", label: "factor" }, { key: "value", label: "change", num: true }], rows: effects }, note: "Percentage points, for one more unit or compared with the reference label." },
    r.residuals && { title: "Is a straight line a fair description?", svg: scatterPlot("Errors against predictions", r.residuals.predicted.map((x, i) => ({ x, y: r.residuals.residual[i] })), { x: "Predicted", y: "Actual minus predicted" }, { zero: true }), data: { columns: [{ key: "predicted", num: true }, { key: "residual", num: true }], rows: r.residuals.predicted.map((predicted, i) => ({ predicted, residual: r.residuals.residual[i] })) }, note: "A curve or a funnel here means the line misses something." },
  ].filter(Boolean);
  return { figures };
}

/** Factors have different units, so each is measured by its own widest end when they share a picture. */
const size = (t) => Math.max(...t.interval.map(Math.abs), ...t.usual.interval.map(Math.abs)) || 1;

/** The moment at which the curves are read. */
export const momentOf = (r) => r.smooth?.at ?? r.curves.find((c) => c.at)?.at.time;
const figure = (f) => `${num(f.value, 3)} (${f.interval.map((v) => num(v, 3)).join(" to ")})`;

function curves(r, p) {
  const unit = p.time, moment = momentOf(r), title = `How long until ${p.event} is ${r.happened}`;
  // One group that can end in several ways: a line for each way, and one for "nothing yet". They add up to 100%.
  const one = r.outcomes && !p.group ? r.curves[0] : null, moments = one && [0, ...one.times];
  const perOutcome = (c) => [...c.outcomes.map((o) => ({ name: o.outcome, until: c.until, points: moments.map((x, i) => (i ? { x, y: o.share[i - 1], low: o.low[i - 1], high: o.high[i - 1] } : { x, y: 0, low: 0, high: 0 })) })), { name: "Nothing yet", until: c.until, points: moments.map((x, i) => ({ x, y: i ? c.nothing_yet[i - 1] : 1 })) }];
  const begins = p.after || 0, list = toned(one ? perOutcome(one) : r.curves.map((c, k) => ({ name: c.group ?? "All rows", until: c.until, points: [{ x: begins, y: 1, low: 1, high: 1 }, ...c.times.map((x, i) => ({ x, y: c.share[i], low: c.low[i], high: c.high[i] }))], ...(r.smooth?.groups[k] ? { fitted: r.smooth.groups[k].times.map((x, i) => ({ x, y: r.smooth.groups[k].share[i] })) } : {}) })));
  // Ranges of many lines would cover each other.
  if (list.length > 3) for (const one of list) for (const q of one.points) delete q.low;
  const half = (c) => (c.median == null ? "not by the end" : `${num(c.median)}${c.median_interval[0] != null ? ` (${num(c.median_interval[0])} to ${c.median_interval[1] == null ? "?" : num(c.median_interval[1])})` : ""}`);
  const data = { columns: [{ key: "group", label: p.group || "Rows", head: true }, { key: "rows", label: "Rows", num: true }, { key: "events", label: "Happened", num: true }, { key: "half", label: "Half by (95% range)" }, { key: "by", label: `Happened by ${num(moment)} (95% range)` }, ...(r.curves[0].average ? [{ key: "average", label: `Average up to ${num(r.upto)} (95% range)` }] : [])],
    rows: r.curves.map((c) => ({ group: c.group ?? "All rows", rows: c.rows, events: c.events, half: half(c), average: c.average && `${num(c.average.value)} (${range(c.average.interval)})`, by: c.at ? `${pct(1 - c.at.share)} (${pct(1 - c.at.high, 0)} to ${pct(1 - c.at.low, 0)})` : "not watched so long" })) };
  const smoothed = (r.smooth?.groups ?? []).map((g, i) => g && { ...g, tone: list[i].tone, name: g.group ?? "All rows" }).filter(Boolean);
  const fits = smoothed.length > 0 && { title: "Does the smooth curve fit?", legend: p.group ? legend(list) : null, svg: scatterPlot("Does the smooth curve fit?", smoothed.flatMap((g) => g.fits.said.map((x, i) => ({ x, y: g.fits.observed[i], tone: g.tone, tip: `${g.name}\nsmooth ${num(x)}\nreally ${num(g.fits.observed[i])}` }))), { x: `${unit} by the smooth curve`, y: `${unit}, really` }, { diagonal: true }),
    data: { columns: [{ key: "group", label: p.group || "Rows", head: true }, r.smooth.kind === "weibull" ? { key: "shape", label: "Shape (95% range)" } : { key: "width", label: "Width of the logarithm" }, ...(r.smooth.kind === "weibull" ? [{ key: "scale", label: "Scale (95% range)" }] : []), { key: "tenth", label: "10% by (95% range)" }, { key: "halfway", label: "Half by (95% range)" }, { key: "at", label: `Happened by ${num(moment)}` }, { key: "other", label: `By ${num(moment)}, ${r.smooth.kind === "weibull" ? "log-normal" : "Weibull"}` }], rows: smoothed.map((g) => ({ group: g.name, shape: g.shape && figure(g.shape), scale: g.scale && figure(g.scale), width: num(g.width), tenth: figure(g.by[0]), halfway: figure(g.by[1]), at: pct(g.at), other: pct(g.other) })) },
    note: "Each point is a moment at which it happened. The closer the points are to the line, the better the smooth curve fits." };
  const figures = [{ title, data, legend: p.group || one ? legend(list) : null, svg: steps(title, list, { x: unit, y: one ? "Share of all rows" : NOT_YET }, { at: moment != null ? { x: moment, text: num(moment) } : null, named: list.length > 1 }),
    note: one ? `At every moment the lines add up to 100%. Rows that were only watched for a while count until then. The shade is the 95% range.` : `${r.outcomes ? `Rows that ended otherwise (${r.outcomes.slice(1).join(", ")}) stay in the count: there, ${r.outcomes[0]} can no longer happen. ` : ""}Each line starts at 100% and drops when it happens. Rows that were only watched for a while count until then.${r.entry ? " Rows count only from the moment they came into view." : ""}${list.length <= 3 ? " The shade is the 95% range." : ""}${r.smooth ? ` The smooth line is the ${r.smooth.label} curve. It is dashed where nobody was watched any more, which is a guess.` : ""}` }, ...(fits ? [fits] : [])];
  return { figures, data };
}

/** One row per group with what papers show. */
function paper(r, p) {
  const against = (f) => (f ? `${ratio(f.value)} (${f.interval.map(ratio).join(" to ")})` : "1");
  const data = { columns: [{ key: "group", label: p.group, head: true }, { key: "rows", label: "Rows", num: true }, { key: "events", label: "Happened", num: true }, { key: "watched", label: `Watched for (${p.time})`, num: true }, { key: "half", label: "Half by (95% range)" }, ...r.moments.map((m, i) => ({ key: `by${i}`, label: `By ${num(m)} (95% range)` })), { key: "ratio", label: "Hazard ratio (95% range)" }, ...(r.adjust.length ? [{ key: "adjusted", label: "Adjusted (95% range)" }] : [])],
    rows: r.rows.map((g) => ({ group: g.group, rows: g.rows, events: g.events, watched: g.usual_watch == null ? "" : num(g.usual_watch), half: g.median == null ? "not by the end" : `${num(g.median)} (${g.median_interval.map((v) => (v == null ? "?" : num(v))).join(" to ")})`, ratio: against(g.ratio), adjusted: against(g.adjusted), ...Object.fromEntries(g.by.map((b, i) => [`by${i}`, b.share == null ? "not watched so long" : `${pct(b.share)} (${pct(b.low, 0)} to ${pct(b.high, 0)})`])) })) };
  return { figures: [], data };
}

function hazards(r) {
  const title = "How much more often it happens";
  const data = { columns: [{ key: "term", label: "Factor", head: true }, { key: "ratio", label: "Hazard ratio (95% range)" }, { key: "p", num: true, render: (t) => pText(t.p) }, { key: "estimate", label: "logarithm", num: true }, { key: "se", label: "std. error", num: true }], rows: r.terms.map((t) => ({ ...t, ratio: `${ratio(t.hazard_ratio)} (${t.hazard_interval.map(ratio).join(" to ")})` })) };
  const figures = [{ title, tableFirst: true, data, svg: intervals(title, r.terms.map((t) => ({ label: t.term, estimate: t.estimate, interval: t.interval, tip: `${ratio(t.hazard_ratio)} times as often\n${t.hazard_interval.map(ratio).join(" to ")}\np ${pText(t.p)}` })), { label: "Logarithm of the hazard ratio: right of 0 it happens sooner" }),
    note: "A hazard ratio of 2 means twice as often at any moment, 0.5 half as often. For a number column it is about one unit more." }];
  return { figures };
}

/** The rows of a query with one label and one number: a line over time, or bars. */
export function queryChart(rows, label, name) {
  const title = `${name} by ${label}`, dates = rows.filter((r) => r[label] != null);
  const points = rows.map((r) => ({ label: r[label] ?? "blank", value: r[name] })), inTime = dates.length > 1 && dates.every((r) => /^\d{4}-\d\d-\d\d/.test(r[label]));
  const ordered = points.filter((p) => p.label !== "blank" && p.value != null).sort((a, b) => (a.label < b.label ? -1 : 1));
  return { title, svg: inTime ? line(title, ordered, { x: label, y: name }) : bars(title, points), data: { columns: [{ key: "label", label }, { key: "value", label: name, num: true }], rows: points } };
}

const DRAW = { compare_groups: groups, compare_visits: visits, relate_categories: labels, relate_numbers: together, compare_shares: sharesOf, compare_ab: versions, compare_steps: stepped, check_agreement: agreement, survey_estimates: survey, time_trend: rising, explain_change: change, regression: factors, survival_curves: curves, survival_table: paper, survival_factors: hazards };
/** What is shown for an answer: `figures`, each with its numbers, and the table of the whole answer (`data`). `asked` are the inputs of the question. */
export function drawAnswer(action, r, asked = {}) {
  const drawn = DRAW[action]?.(r, asked) ?? { figures: [] };
  return { data: drawn.figures[0]?.data, ...drawn };
}

export function howItWas(r) {
  const p = r.p != null && `p ${r.p < 0.0001 ? "" : "= "}${pText(r.p)}`;
  return `${r.method}. ${r.estimate != null ? `Estimate ${num(r.estimate)}${r.interval ? ` (${r.range_level ?? 95}% range ${range(r.interval)})` : ""}. ` : ""}${r.statistic != null ? `Statistic ${num(r.statistic)}${r.df != null ? `, df ${[r.df].flat().map((d) => num(d)).join(", ")}` : ""}${p ? `, ${p}` : ""}. ` : ""}${num(r.n.used)} rows used${r.n.pairs ? ` in ${num(r.n.pairs)} pairs` : ""}, ${num(r.n.excluded)} left out for missing values${r.n.not_chosen ? `, ${num(r.n.not_chosen)} in groups you did not choose` : ""}.`;
}

const drawing = (f) => picture(f.svg, null, { wide: 640, tips: true });
/** The whole answer as a result of the report. */
export function findingOf(r, { figures, data, more = [], text, plain }) {
  const size = !plain && r.effect?.value != null && `${r.effect.name} ${num(r.effect.value, 3)}${r.effect.interval ? ` (95% range ${range(r.effect.interval)})` : ""}. `;
  // A cloud of points is only a picture there: its numbers are as many as the rows.
  const parts = [...more, ...figures.slice(1).map((f) => ({ title: f.title, note: f.note, image: drawing(f), ...(f.data.rows.length <= 200 ? f.data : {}) }))];
  return {
    title: r.question, text: text ?? [r.sentence, r.verdict].filter(Boolean).join(" "), method: plain ? undefined : `${howItWas(r)} ${size || ""}`.trim(), notes: plain ? r.warnings : r.checks.filter((c) => !c.ok).map((c) => c.detail),
    ...(figures[0] ? { image: drawing(figures[0]), note: figures[0].note } : {}), ...(data ?? {}), ...(parts.length ? { more: parts } : {}),
  };
}

const asPart = (f) => ({ ...f.data, rows: f.data.rows.slice(0, 200), rows_total: f.data.rows.length, note: f.note, image: drawing(f) });

/** The pictures and tables of an update, made of its answer. `old` is the kept result: one chart of an answer stays one chart. */
export async function drawAgain(app, old, answer) {
  const { action, params } = old.request;
  if (action === "chart") {
    if (answer.kind === "number") return {}; // a tile with one number is only words
    let kept;
    const box = document.createElement("div");
    box.append(...drawChart({ ...app, board: null, choose: null, keep: (finding) => (kept = finding) }, params.table, answer).filter(Boolean));
    [...box.querySelectorAll("*")].find((n) => n.keep)?.keep();
    return kept;
  }
  if (action === "forecast_view") return asPart(futureFigure(answer, params.plan));
  if (action === "query") return (old.image || old.drawing) && old.columns?.length === 2 ? asPart(queryChart(answer.rows, old.columns[0].label, old.columns[1].label)) : {};
  const drawn = drawAnswer(action, answer, params), one = drawn.figures.find((f) => f.title === old.title);
  if (one && !drawn.plain) return asPart(one);
  return findingOf(answer, drawn);
}
