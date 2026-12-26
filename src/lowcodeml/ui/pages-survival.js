// Time until something happens: the two questions on Explore, and what a survival model says and is worth on Model.
import { ApiError, chain, field, fold, form, h, input, num, pct, pText, range, section, select, table } from "./core.js";
import { columnPicker } from "./columns.js";
import { datesLink, madeOf } from "./pages-watched.js";
import { bars, chart, curve, intervals, legendOf, lines, padded, scatterPlot, steps } from "./charts.js";

const TONES = ["--c1", "--c2", "--c3"], REST = "--c-rest";
const NOT_YET = "Share not yet happened";
const ratio = (v) => (v >= 0.001 && v < 1000 ? v.toPrecision(3) : num(v, 3));
/** Names and colours for lines: three colours, and grey for the others, which then carry their names. */
const toned = (list) => list.map((one, i) => ({ ...one, tone: TONES[i] ?? REST }));
const legend = (list) => legendOf([...list.slice(0, 3).map((g) => [g.name, g.tone]), ...(list.length > 3 ? [[list.length > 4 ? "Others" : list[3].name, REST]] : [])]);

/** What each value of the event column means. Two values need one question; with more, each value gets its own. */
const MEANINGS = [["", "Choose what it means"], ["happened", "It happened"], ["ended", "Something else ended it"], ["open", "Still going"]];
export function endings(app, name, label, chosen = null) {
  const one = select([], null), single = field(label, one), node = h("div", { class: "form" }, single);
  let many = null;
  return {
    node,
    async show(column) {
      many = null;
      const found = column ? await app.act("event_values", { table: name, column }) : { values: [] }, { values, likely, open, said } = found;
      if (column && values.length < 2) throw new Error(`${column} has the same value in every row, so it cannot say when something happened.`);
      if (values.length < 3) {
        await fillValues(one, found, chosen?.column === column ? chosen.value : said?.happened);
        node.replaceChildren(single);
        return;
      }
      const known = chosen?.column === column ? { happened: chosen.value, ended_by: chosen.ended_by ?? [], open: chosen.others } : said ?? {};
      const means = (v) => (v === known.happened ? "happened" : known.ended_by?.includes(v) ? "ended" : known.open?.includes(v) || (!known.happened && (open.includes(v) || (likely != null && v !== likely))) ? "open" : "");
      many = values.toReversed().map((v) => [v, select(MEANINGS, means(v))]);
      node.replaceChildren(h("p", null, `What does each value of ${column} mean?`), h("div", { class: "two" }, many.map(([v, box]) => field(WORDS[v] ?? v, box))), h("small", null, "Something else ended it: after that it can no longer happen, such as death before a relapse."));
    },
    read() {
      if (!many) return { happened: one.value || null, ended_by: null };
      const by = (what) => many.filter(([, box]) => box.value === what).map(([v]) => v), yes = by("happened"), unsaid = by("");
      if (unsaid.length) throw new ApiError({ title: `Say what ${unsaid.join(", ")} means.` });
      if (yes.length !== 1) throw new ApiError({ title: "Choose one value that means it happened." });
      return { happened: yes[0], ended_by: by("ended") };
    },
  };
}
const fillValues = (box, { values, likely }, chosen = null) => box.replaceChildren(...(values.length && likely == null && chosen == null ? [h("option", { value: "" }, "Choose which one")] : []), ...values.toReversed().map((v) => h("option", { value: v, selected: v === chosen }, WORDS[v] ?? v)));

/** The column that probably says if something happened, by its name and its few values. `few` tells which ones have few. */
const EVENT_NAMES = /event|status|died|dead|death|censor|progress|relapse|churn|failed|failure/i;
export const likelyEvent = (columns, few) => columns.find((c) => EVENT_NAMES.test(c) && few(c));

/** Fields for the time, the event and the value that means it happened, shared by both questions. */
function timeFields({ app, name, columns }) {
  const info = app.view.tables[name], { roles } = info, by = (role) => Object.keys(roles).find((c) => roles[c] === role);
  const known = app.view.task === "survival" ? by("target") : null;
  const time = select(columns.numbers, known ?? madeOf(info, "time") ?? columns.numbers.find((c) => /time|days|months|weeks|duration|tenure|survival/i.test(c)) ?? columns.numbers[0]);
  const likely = columns.labels.filter((c) => c !== time.value);
  const event = select(columns.all, by("event") ?? madeOf(info, "event") ?? likelyEvent(likely, () => true) ?? likely[0]), means = endings(app, name, "The value that means it happened");
  const again = () => means.show(event.value).catch((error) => means.node.replaceChildren(h("p", null, error.message)));
  event.addEventListener("change", again);
  again();
  const came = madeOf(info, "entry"), entry = select([["", "Every row was there from the start"], ...columns.numbers], came ?? "");
  return {
    time, event,
    read: () => ({ table: name, time: time.value, event: event.value, ...means.read(), entry: entry.value || (came ? "" : null) }),
    late: field("Rows count only from", entry, "The time at which a row came into view, when some were there before the records begin."),
    nodes: [field("How long each row was watched", time, "Until it happened, or until nobody looked any more."), field("Column that says if it had happened", event), means.node, datesLink(app, name, () => app.reload())],
  };
}
const whereField = () => {
  const box = input("", { class: "mono", placeholder: 'country == "NO" and age > 18' });
  return [() => box.value.trim() || null, field("Only rows where", box)];
};
const inside = (options, start, hint) => chain("Compare", options, start, { none: "All rows together", words: (c) => `Only rows with the same ${c}`, then: "And the same", hint });

/** How long until it happens? Curves, by group if asked. `answer` is the shared layout of Explore. */
export function curvesForm(context, answer) {
  const { app, columns } = context, asked = timeFields(context), group = select([["", "All rows together"], ...columns.labels, ...columns.numbers.filter((c) => !columns.labels.includes(c))], ""), within = inside(columns.labels, [], "When groups are mixed differently over places or studies, compare inside each one."), at = input("", { type: "number", min: 0, step: "any", placeholder: "Halfway" }), after = input("", { type: "number", min: 0, step: "any", placeholder: "The start" }), upto = input("", { type: "number", min: 0, step: "any", placeholder: "As far as all groups go" }), smooth = select([["", "No"], ["best", "The one that fits better"], ["weibull", "Weibull"], ["lognormal", "Log-normal"]], "");
  const [where, whereBox] = whereField();
  const show = () => (within.node.hidden = !group.value);
  group.addEventListener("change", show);
  show();
  return form("Show curves", async () => {
    const r = await app.act("survival_curves", { ...asked.read(), group: group.value || null, within: group.value && within.chosen.length ? within.chosen : null, at: at.value ? Number(at.value) : null, after: after.value ? Number(after.value) : null, upto: upto.value ? Number(upto.value) : null, smooth: smooth.value || null, where: where() });
    const unit = asked.time.value, moment = r.smooth?.at ?? r.curves.find((c) => c.at)?.at.time, title = `How long until ${asked.event.value} is ${r.happened}`;
    // One group that can end in several ways: a line for each way, and one for "nothing yet". They add up to 100%.
    const one = r.outcomes && !group.value ? r.curves[0] : null, moments = one && [0, ...one.times];
    const perOutcome = (c) => [...c.outcomes.map((o) => ({ name: o.outcome, until: c.until, points: moments.map((x, i) => (i ? { x, y: o.share[i - 1], low: o.low[i - 1], high: o.high[i - 1] } : { x, y: 0, low: 0, high: 0 })) })), { name: "Nothing yet", until: c.until, points: moments.map((x, i) => ({ x, y: i ? c.nothing_yet[i - 1] : 1 })) }];
    const begins = Number(after.value) || 0, list = toned(one ? perOutcome(one) : r.curves.map((c, k) => ({ name: c.group ?? "All rows", until: c.until, points: [{ x: begins, y: 1, low: 1, high: 1 }, ...c.times.map((x, i) => ({ x, y: c.share[i], low: c.low[i], high: c.high[i] }))], ...(r.smooth?.groups[k] ? { fitted: r.smooth.groups[k].times.map((x, i) => ({ x, y: r.smooth.groups[k].share[i] })) } : {}) })));
    // Ranges of many lines would cover each other.
    if (list.length > 3) for (const one of list) for (const p of one.points) delete p.low;
    const half = (c) => (c.median == null ? "not by the end" : `${num(c.median)}${c.median_interval[0] != null ? ` (${num(c.median_interval[0])} to ${c.median_interval[1] == null ? "?" : num(c.median_interval[1])})` : ""}`);
    const data = { columns: [{ key: "group", label: group.value || "Rows", head: true }, { key: "rows", label: "Rows", num: true }, { key: "events", label: "Happened", num: true }, { key: "half", label: "Half by (95% range)" }, { key: "by", label: `Happened by ${num(moment)} (95% range)` }, ...(r.curves[0].average ? [{ key: "average", label: `Average up to ${num(r.upto)} (95% range)` }] : [])],
      rows: r.curves.map((c) => ({ group: c.group ?? "All rows", rows: c.rows, events: c.events, half: half(c), average: c.average && `${num(c.average.value)} (${range(c.average.interval)})`, by: c.at ? `${pct(1 - c.at.share)} (${pct(1 - c.at.high, 0)} to ${pct(1 - c.at.low, 0)})` : "not watched so long" })) };
    const watched = table([{ key: "group", label: group.value || "Rows", head: true }, ...r.moments.map((m, i) => ({ key: `m${i}`, label: num(m), num: true }))], r.curves.map((c) => ({ group: c.group ?? "All rows", ...Object.fromEntries(c.watched.map((n, i) => [`m${i}`, n])) })), { label: "Rows still watched" });
    const smoothed = (r.smooth?.groups ?? []).map((g, i) => g && { ...g, tone: list[i].tone, name: g.group ?? "All rows" }).filter(Boolean);
    const fits = smoothed.length > 0 && { title: "Does the smooth curve fit?", legend: group.value ? legend(list) : null, svg: scatterPlot("Does the smooth curve fit?", smoothed.flatMap((g) => g.fits.said.map((x, i) => ({ x, y: g.fits.observed[i], tone: g.tone, tip: `${g.name}\nsmooth ${num(x)}\nreally ${num(g.fits.observed[i])}` }))), { x: `${unit} by the smooth curve`, y: `${unit}, really` }, { diagonal: true }),
      data: { columns: [{ key: "group", label: group.value || "Rows", head: true }, r.smooth.kind === "weibull" ? { key: "shape", label: "Shape (95% range)" } : { key: "width", label: "Width of the logarithm" }, ...(r.smooth.kind === "weibull" ? [{ key: "scale", label: "Scale (95% range)" }] : []), { key: "tenth", label: "10% by (95% range)" }, { key: "halfway", label: "Half by (95% range)" }, { key: "at", label: `Happened by ${num(moment)}` }, { key: "other", label: `By ${num(moment)}, ${r.smooth.kind === "weibull" ? "log-normal" : "Weibull"}` }], rows: smoothed.map((g) => ({ group: g.name, shape: g.shape && figure(g.shape), scale: g.scale && figure(g.scale), width: num(g.width), tenth: figure(g.by[0]), halfway: figure(g.by[1]), at: pct(g.at), other: pct(g.other) })) },
      note: "Each point is a moment at which it happened. The closer the points are to the line, the better the smooth curve fits." };
    answer(context, r, [{ title, data, legend: group.value || one ? legend(list) : null, svg: steps(title, list, { x: unit, y: one ? "Share of all rows" : NOT_YET }, { at: moment != null ? { x: moment, text: num(moment) } : null, named: list.length > 4 || (r.smooth && list.length > 1) }),
      note: one ? `At every moment the lines add up to 100%. Rows that were only watched for a while count until then. The shade is the 95% range.` : `${r.outcomes ? `Rows that ended otherwise (${r.outcomes.slice(1).join(", ")}) stay in the count: there, ${r.outcomes[0]} can no longer happen. ` : ""}Each line starts at 100% and drops when it happens. Rows that were only watched for a while count until then.${r.entry ? " Rows count only from the moment they came into view." : ""}${list.length <= 3 ? " The shade is the 95% range." : ""}${r.smooth ? ` The smooth line is the ${r.smooth.label} curve. It is dashed where nobody was watched any more, which is a guess.` : ""}` }, ...(fits ? [fits] : [])], data,
    ...(r.outcomes ? [section("How it ended", null, outcomeTable(r, group.value, moment), h("small", null, `By ${num(moment)}, as shares of all rows, with 95% ranges.`))] : []),
    section("Rows still watched", null, r.usual_watch != null && h("p", null, `Watched for ${num(r.usual_watch)} (${unit}) in the middle case.`), watched, h("small", null, `From left to right: after so many ${unit}. Where few rows are left, a curve says little.`)),
    section("In numbers", null, table(data.columns, data.rows, { label: "In numbers" }), r.upto != null && h("small", null, `The average time counts every row as if nobody was watched beyond ${num(r.upto)}, because later few are left.`)),
    ...(r.pairs ? [section("Which groups differ", null, table([{ key: "pair", label: "Groups", head: true }, { key: "longer", label: `The second takes longer by, up to ${num(r.upto)} (95% range)` }, { key: "p", label: "p, for all pairs", num: true }], r.pairs.map((q) => ({ pair: `${q.first} and ${q.second}`, longer: q.value == null ? "" : `${num(q.value)} (${range(q.interval)})`, p: pText(q.adjusted) })), { label: "Which groups differ" }), h("small", null, "Among many pairs one seems to differ by chance alone, so p is adjusted for how many there are (Holm)."))] : []));
  }, asked.nodes, field("Compare groups of", group), within.node, fold("Options", field("Read the curve at", at, `In the unit of the time column.`), field("With a smooth curve", smooth, "To read off when 10% have failed, or to look a little beyond the time watched."), field("Count the average time up to", upto, "The last moment that every group reaches, unless you choose one."), field("Begin the curves at", after, "Later when few rows were watched at the beginning. The curves are then about rows that got that far."), asked.late, whereBox));
}

const figure = (f) => `${num(f.value, 3)} (${f.interval.map((v) => num(v, 3)).join(" to ")})`;

/** The share of each outcome by one moment, for each group. */
function outcomeTable(r, group, moment) {
  const columns = [{ key: "group", label: group || "Rows", head: true }, ...r.outcomes.map((o, i) => ({ key: `o${i}`, label: o })), { key: "left", label: "Nothing yet", num: true }];
  const cell = (o) => `${pct(o.at.share)} (${pct(o.at.low, 0)} to ${pct(o.at.high, 0)})`;
  return table(columns, r.curves.map((c) => ({ group: c.group ?? "All rows", ...Object.fromEntries(c.outcomes.map((o, i) => [`o${i}`, o.at ? cell(o) : "not watched so long"])), left: c.at ? pct(Math.max(0, 1 - c.outcomes.reduce((sum, o) => sum + o.at.share, 0))) : "" })), { label: `How it ended by ${num(moment)}` });
}

/** One row per group with what papers show. Every figure is the one of the two other questions. */
export function paperForm(context, answer) {
  const { app, columns } = context, asked = timeFields(context), group = select([...columns.labels, ...columns.numbers.filter((c) => !columns.labels.includes(c))], columns.labels.find((c) => c !== asked.event.value) ?? ""), moments = input("", { placeholder: "12, 24, 36" }), adjust = columnPicker("Held equal in a second ratio", columns.all, []), within = inside(columns.labels, [], "Each kind of row then has a curve of its own."), [where, whereBox] = whereField();
  const without = () => adjust.leaveOut(asked.time.value, asked.event.value, group.value);
  for (const box of [asked.time, asked.event, group]) box.addEventListener("change", without);
  without();
  return form("Make the table", async () => {
    const times = moments.value.split(",").map((v) => v.trim()).filter(Boolean).map(Number);
    if (times.some(Number.isNaN)) throw new ApiError({ title: "Write the moments as numbers, such as 12, 24, 36.", control: moments });
    const r = await app.act("survival_table", { ...asked.read(), group: group.value, moments: times.length ? times : null, adjust: adjust.chosen, within: within.chosen.length ? within.chosen : null, where: where() });
    const unit = asked.time.value, against = (f) => (f ? `${ratio(f.value)} (${f.interval.map(ratio).join(" to ")})` : "1");
    const data = { columns: [{ key: "group", label: group.value, head: true }, { key: "rows", label: "Rows", num: true }, { key: "events", label: "Happened", num: true }, { key: "watched", label: `Watched for (${unit})`, num: true }, { key: "half", label: "Half by (95% range)" }, ...r.moments.map((m, i) => ({ key: `by${i}`, label: `By ${num(m)} (95% range)` })), { key: "ratio", label: "Hazard ratio (95% range)" }, ...(r.adjust.length ? [{ key: "adjusted", label: "Adjusted (95% range)" }] : [])],
      rows: r.rows.map((g) => ({ group: g.group, rows: g.rows, events: g.events, watched: g.usual_watch == null ? "" : num(g.usual_watch), half: g.median == null ? "not by the end" : `${num(g.median)} (${g.median_interval.map((v) => (v == null ? "?" : num(v))).join(" to ")})`, ratio: against(g.ratio), adjusted: against(g.adjusted), ...Object.fromEntries(g.by.map((b, i) => [`by${i}`, b.share == null ? "not watched so long" : `${pct(b.share)} (${pct(b.low, 0)} to ${pct(b.high, 0)})`])) })) };
    answer(context, r, [], data, section("The table", null, table(data.columns, data.rows, { label: "Table for a paper" }), h("small", null, `Hazard ratios are against ${r.reference}: 2 means twice as often at any moment.${r.adjust.length ? ` Adjusted for ${r.adjust.join(", ")}.` : ""} "Watched for" is the middle case.${r.p == null ? "" : ` Log-rank test: p ${r.p < 0.0001 ? "" : "= "}${pText(r.p)}.`}`)));
  }, asked.nodes, field("A row for each", group), field("Shares by these moments", moments, "Up to three, in the unit of the time column. Empty: one, halfway."), adjust, fold("Options", within.node, asked.late, whereBox));
}

/** What makes it happen sooner, all else equal? Hazard ratios from a Cox model. */
export function soonerForm(context, answer) {
  const { app, columns } = context, asked = timeFields(context), factors = columnPicker("Factors", columns.all, []), within = inside(columns.labels, [], "Each group then has a curve of its own."), [where, whereBox] = whereField();
  const without = () => factors.leaveOut(asked.time.value, asked.event.value);
  for (const box of [asked.time, asked.event]) box.addEventListener("change", without);
  without();
  return form("Estimate", async () => {
    const r = await app.act("survival_factors", { ...asked.read(), factors: factors.chosen, within: within.chosen.length ? within.chosen : null, where: where() });
    const title = "How much more often it happens";
    const data = { columns: [{ key: "term", label: "Factor", head: true }, { key: "ratio", label: "Hazard ratio (95% range)" }, { key: "p", num: true, render: (t) => pText(t.p) }, { key: "estimate", label: "logarithm", num: true }, { key: "se", label: "std. error", num: true }], rows: r.terms.map((t) => ({ ...t, ratio: `${ratio(t.hazard_ratio)} (${t.hazard_interval.map(ratio).join(" to ")})` })) };
    answer(context, r, [{ title, tableFirst: true, data, svg: intervals(title, r.terms.map((t) => ({ label: t.term, estimate: t.estimate, interval: t.interval, tip: `${ratio(t.hazard_ratio)} times as often\n${t.hazard_interval.map(ratio).join(" to ")}\np ${pText(t.p)}` })), { label: "Logarithm of the hazard ratio: right of 0 it happens sooner" }),
      note: "A hazard ratio of 2 means twice as often at any moment, 0.5 half as often. For a number column it is about one unit more." }]);
  }, asked.nodes, factors, fold("Options", within.node, asked.late, whereBox));
}

// ---- Model page

const WORDS = { true: "yes", false: "no" };
/** A model that says who comes first but no chances, because something else ends many rows. */
export const riskOnly = (spec) => Boolean(spec?.event?.risk_only);
export const eventWords = (event) => `${event.column} is ${WORDS[event.value] ?? event.value}`;

const shareAt = (c, at) => c.share[c.times.findLastIndex((t) => t <= at)];

/** The charts of a survival run, as parts of the run on the Model page. */
export function survivalParts(run, keep) {
  const { curves: c, spec } = run, unit = spec.target, parts = [], many = c.groups.length;
  const names = many === 1 ? ["All rows"] : many === 2 ? ["Lower risk", "Higher risk"] : many === 3 ? ["Lowest risk", "Middle", "Highest risk"] : ["Lowest risk", "Low", "High", "Highest risk"];
  const tones = many === 4 ? ["--c1", "--c3", REST, "--c2"] : many === 3 ? ["--c1", "--c3", "--c2"] : TONES;
  const groups = c.groups.map((g, i) => ({ name: names[i], tone: tones[i], until: g.until, points: g.times.map((x, k) => ({ x, y: g.share[k] })), said: g.said && c.times.map((x, k) => ({ x, y: g.said[k] })).filter((p) => p.x <= g.until) }));
  const title = many > 1 ? "Does it tell high from low risk?" : "What happened, and what was said", text = `${many > 1 ? "Validation rows in equal parts, by the risk the model gave them while they were held out. The further apart the lines, the better. " : ""}${riskOnly(spec) ? `What happened. The model gives no chances, because ${spec.event.ended_by.join(" or ")} ended many rows first.` : "Solid: what happened. Dashed: what the model said."}`;
  parts.push([title, { keep: keep(title, text), svg: steps(title, groups, { x: unit, y: NOT_YET }, { at: { x: c.at, text: num(c.at) } }), legend: legendOf(groups.map((g) => [g.name, g.tone])), note: text,
    data: { columns: [{ key: "name", label: "Risk", head: true }, { key: "rows", label: "Rows", num: true }, { key: "events", label: "Happened", num: true }, { key: "median", label: "Half by", num: true, render: (g) => (g.median == null ? "not by the end" : num(g.median)) }, { key: "by", label: `Happened by ${num(c.at)}`, num: true, render: (g) => pct(g.by) }], rows: c.groups.map((g, i) => ({ name: names[i], rows: g.rows, events: g.events, median: g.median, by: g.until >= c.at ? 1 - shareAt(g, c.at) : null })) } }]);
  if (c.calibration && c.calibration.rows.length > 1) {
    const k = c.calibration, about = `Can the chances by ${num(c.at)} be trusted?`, note = "On the dashed line, a predicted 30% happens 30% of the time.";
    parts.push([about, { keep: keep(about, note), svg: curve(about, k.predicted.map((x, i) => ({ x, y: k.observed[i], tip: `Said ${pct(x)}\nhappened ${pct(k.observed[i])}\n${num(k.rows[i])} rows` })), { x: `Predicted chance by ${num(c.at)}`, y: "Share that happened" }), note,
      data: { columns: [{ key: "predicted", num: true }, { key: "observed", num: true }, { key: "rows", num: true }], rows: k.predicted.map((predicted, i) => ({ predicted, observed: k.observed[i], rows: k.rows[i] })) } }]);
  }
  const over = c.over_time ?? [], auc = over.filter((o) => o.auc != null), columns = [{ key: "time", label: unit, num: true }, { key: "auc", label: "AUC", num: true }, { key: "brier", label: "Error of the chances", num: true }, { key: "simple", label: "Same curve for every row", num: true }];
  if (run.model !== "baseline" && auc.length > 1) {
    const about = "Is it better early or late?", note = "How often a row where it had happened by then got a higher risk than one where it had not. 0.5 is guessing.";
    parts.push([about, { keep: keep(about, note), svg: curve(about, auc.map((o) => ({ x: o.time, y: o.auc, tip: `at ${num(o.time)}\nAUC ${num(o.auc, 3)}` })), { x: unit, y: "AUC at that time" }, { xs: padded(auc.map((o) => o.time)), ys: padded([0.5, ...auc.map((o) => o.auc)]) }), note, data: { columns, rows: over } }]);
  }
  const brier = over.filter((o) => o.brier != null && o.simple != null);
  if (run.model !== "baseline" && brier.length > 1) {
    const about = "How far are the chances off, over time?", note = "Average squared error of the chances (Brier score). Lower is better. Where the lines meet, the model adds nothing to one curve for all.";
    const line = (name, tone, key) => ({ name, tone, points: brier.map((o) => ({ x: o.time, y: o[key] })) }), both = [line("This model", "--c1", "brier"), line("The same curve for every row", "--c2", "simple")];
    parts.push([about, { keep: keep(about, note), svg: lines(about, both, { x: unit, y: "Squared error" }), legend: legendOf(both.map((b) => [b.name, b.tone])), note, data: { columns, rows: over } }]);
  }
  return parts;
}

/** The coefficients of a Cox model as hazard ratios. */
export function hazardPart(run, keep) {
  const all = run.explanation.coefficients;
  if (run.model === "step_trees") return ["What makes it happen sooner", [h("p", null, "Effects change over time here, so there is no single hazard ratio per column. See what the model relies on, or let effects be the same all the time with Cox regression.")]];
  if (run.model !== "cox" || !all?.length) return null;
  const top = all.slice(0, 15).map((c) => ({ ...c, ratio: Math.exp(c.coefficient) })), scaled = run.explanation.scaled, title = "What makes it happen sooner";
  const note = `Right of 0 it happens sooner${scaled ? `, per ${{ robust: "distance between the quartiles", minmax: "way from the lowest to the highest value" }[scaled] ?? "usual step (one standard deviation)"} of a number` : ""}. The labels give how many times as often. Large weights are held back by the penalty, so for ranges and p-values use Explore.`;
  return [title, { keep: keep(title, note), svg: bars(title, top.map((c) => ({ label: c.term, value: c.coefficient, tip: `${ratio(c.ratio)} times as often` })), { format: (v) => `× ${ratio(Math.exp(v))}` }), note,
    data: { columns: [{ key: "term", label: "Term" }, { key: "ratio", label: "Times as often", num: true, render: (c) => ratio(c.ratio) }, { key: "coefficient", label: "Logarithm", num: true, sort: true }], rows: all.map((c) => ({ ...c, ratio: Math.exp(c.coefficient) })) } }];
}

/** The curve of one row beside the curve of all rows, for "Why did one row get its prediction?". */
export function rowCurve(run, r, name, keep) {
  const { at, chance, times, share } = r.curve, all = run.curves.everyone, title = `When it may happen for ${name}`, until = times.at(-1);
  const series = [{ name, tone: "--c2", until, smooth: true, points: [{ x: 0, y: 1 }, { x: at, y: 1 - chance }, ...times.map((x, i) => ({ x, y: share[i] }))].sort((a, b) => a.x - b.x) }, { name: "All rows", tone: "--c1", until: Math.min(until, all.until), points: all.times.map((x, i) => ({ x, y: all.share[i] })).filter((p) => p.x <= until) }];
  const note = `The chance that it has happened by ${num(at)} is ${pct(chance)}.`;
  return chart({ title, keep: keep(title, note, name, r.notes), svg: steps(title, series, { x: run.spec.target, y: "Chance of not yet" }, { at: { x: at, text: num(at) } }), legend: legendOf(series.map((s) => [s.name, s.tone])), note, data: { columns: [{ key: "time", label: run.spec.target, num: true }, { key: "share", label: "Chance of not yet", num: true, render: (p) => pct(p.share) }], rows: times.map((time, i) => ({ time, share: share[i] })) } });
}

/** The two choices that only survival models have. `use(name)` chooses a score. */
export function survivalChoices(app, now, info, spec) {
  const at = input(spec ? spec.times[0] : "", { type: "number", min: 0, step: "any", placeholder: "Halfway" });
  const groups = Object.keys(info.types).filter((c) => c !== now.target && c !== now.event.column && ["category", "boolean", "integer"].includes(info.types[c]) && info.roles[c] !== "id");
  const within = inside(groups, [spec?.within ?? []].flat(), "Which rows the concordance puts in order. Choose a column when each study or place is judged on its own.");
  const bare = h("p", { hidden: true }, riskOnly(now) && `${now.event.ended_by.join(" or ")} ended many rows before it could happen, so most models say who comes first but give no chances. Trees that let effects change give both.`);
  const when = field(`Give chances for this time (${now.target})`, at, "The model gives a risk, a curve, and the chance that it has happened by this time.");
  /** Show what fits this model. True when it gives no chances. */
  const about = (model) => (when.hidden = !(bare.hidden = !(riskOnly(now) && model !== "step_trees")));
  about(spec?.model ?? "cox");
  return { at, within, about, nodes: [bare, when, within.node], read: () => ({ at: at.value.trim() && !when.hidden ? Number(at.value) : null, within: within.chosen.length ? within.chosen : null }) };
}
