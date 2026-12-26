// Time until something happens: the two questions on Explore, and what a survival model says and is worth on Model.
import { chain, field, fold, form, h, input, num, pct, pText, range, section, select, table } from "./core.js";
import { columnPicker } from "./columns.js";
import { datesLink, madeOf } from "./pages-watched.js";
import { bars, chart, curve, intervals, legendOf, lines, padded, steps } from "./charts.js";

const TONES = ["--c1", "--c2", "--c3"], REST = "--c-rest";
const NOT_YET = "Share not yet happened";
const ratio = (v) => (v >= 0.001 && v < 1000 ? v.toPrecision(3) : num(v, 3));
/** Names and colours for lines: three colours, and grey for the others, which then carry their names. */
const toned = (list) => list.map((one, i) => ({ ...one, tone: TONES[i] ?? REST }));
const legend = (list) => legendOf([...list.slice(0, 3).map((g) => [g.name, g.tone]), ...(list.length > 3 ? [[list.length > 4 ? "Others" : list[3].name, REST]] : [])]);

/** Which value of a column means that it happened. The likely one comes first. Resolves with the values. */
export async function eventValues(app, name, column, box, chosen = null) {
  const { values, likely } = column ? await app.act("event_values", { table: name, column }) : { values: [] };
  if (column && values.length < 2) throw new Error(`${column} has the same value in every row, so it cannot say when something happened.`);
  const ask = column && likely == null && chosen == null ? [h("option", { value: "" }, "Choose which one")] : [];
  box.replaceChildren(...ask, ...values.toReversed().map((v) => h("option", { value: v, selected: v === chosen }, WORDS[v] ?? v)));
  return values;
}

/** The column that probably says if something happened, by its name and its few values. `few` tells which ones have few. */
const EVENT_NAMES = /event|status|died|dead|death|censor|progress|relapse|churn|failed|failure/i;
export const likelyEvent = (columns, few) => columns.find((c) => EVENT_NAMES.test(c) && few(c));

/** Fields for the time, the event and the value that means it happened, shared by both questions. */
function timeFields({ app, name, columns }) {
  const info = app.view.tables[name], { roles } = info, by = (role) => Object.keys(roles).find((c) => roles[c] === role);
  const known = app.view.task === "survival" ? by("target") : null;
  const time = select(columns.numbers, known ?? madeOf(info, "time") ?? columns.numbers.find((c) => /time|days|months|weeks|duration|tenure|survival/i.test(c)) ?? columns.numbers[0]);
  const likely = columns.labels.filter((c) => c !== time.value);
  const event = select(columns.all, by("event") ?? madeOf(info, "event") ?? likelyEvent(likely, () => true) ?? likely[0]), happened = select([], null);
  const again = () => eventValues(app, name, event.value, happened).catch(() => happened.replaceChildren(h("option", { value: "" }, "None: every row has the same value")));
  event.addEventListener("change", again);
  again();
  const came = madeOf(info, "entry"), entry = select([["", "Every row was there from the start"], ...columns.numbers], came ?? "");
  return {
    time, event,
    read: () => ({ table: name, time: time.value, event: event.value, happened: happened.value || null, entry: entry.value || (came ? "" : null) }),
    late: field("Rows count only from", entry, "The time at which a row came into view, when some were there before the records begin."),
    nodes: [field("How long each row was watched", time, "Until it happened, or until nobody looked any more."), field("Column that says if it had happened", event), field("The value that means it happened", happened), datesLink(app, name, () => app.reload())],
  };
}
const whereField = () => {
  const box = input("", { class: "mono", placeholder: 'country == "NO" and age > 18' });
  return [() => box.value.trim() || null, field("Only rows where", box)];
};
const inside = (options, start, hint) => chain("Compare", options, start, { none: "All rows together", words: (c) => `Only rows with the same ${c}`, then: "And the same", hint });

/** How long until it happens? Curves, by group if asked. `answer` is the shared layout of Explore. */
export function curvesForm(context, answer) {
  const { app, columns } = context, asked = timeFields(context), group = select([["", "All rows together"], ...columns.labels, ...columns.numbers.filter((c) => !columns.labels.includes(c))], ""), within = inside(columns.labels, [], "When groups are mixed differently over places or studies, compare inside each one."), at = input("", { type: "number", min: 0, step: "any", placeholder: "Halfway" }), after = input("", { type: "number", min: 0, step: "any", placeholder: "The start" });
  const [where, whereBox] = whereField();
  const show = () => (within.node.hidden = !group.value);
  group.addEventListener("change", show);
  show();
  return form("Show curves", async () => {
    const r = await app.act("survival_curves", { ...asked.read(), group: group.value || null, within: group.value && within.chosen.length ? within.chosen : null, at: at.value ? Number(at.value) : null, after: after.value ? Number(after.value) : null, where: where() });
    const unit = asked.time.value, moment = r.curves.find((c) => c.at)?.at.time, title = `How long until ${asked.event.value} is ${r.happened}`;
    const begins = Number(after.value) || 0, list = toned(r.curves.map((c) => ({ name: c.group ?? "All rows", until: c.until, points: [{ x: begins, y: 1, low: 1, high: 1 }, ...c.times.map((x, i) => ({ x, y: c.share[i], low: c.low[i], high: c.high[i] }))] })));
    // Ranges of many lines would cover each other.
    if (list.length > 3) for (const one of list) for (const p of one.points) delete p.low;
    const half = (c) => (c.median == null ? "not by the end" : `${num(c.median)}${c.median_interval[0] != null ? ` (${num(c.median_interval[0])} to ${c.median_interval[1] == null ? "?" : num(c.median_interval[1])})` : ""}`);
    const data = { columns: [{ key: "group", label: group.value || "Rows", head: true }, { key: "rows", label: "Rows", num: true }, { key: "events", label: "Happened", num: true }, { key: "half", label: "Half by (95% range)" }, { key: "by", label: `Happened by ${num(moment)} (95% range)` }],
      rows: r.curves.map((c) => ({ group: c.group ?? "All rows", rows: c.rows, events: c.events, half: half(c), by: c.at ? `${pct(1 - c.at.share)} (${pct(1 - c.at.high, 0)} to ${pct(1 - c.at.low, 0)})` : "not watched so long" })) };
    const watched = table([{ key: "group", label: group.value || "Rows", head: true }, ...r.moments.map((m, i) => ({ key: `m${i}`, label: num(m), num: true }))], r.curves.map((c) => ({ group: c.group ?? "All rows", ...Object.fromEntries(c.watched.map((n, i) => [`m${i}`, n])) })), { label: "Rows still watched" });
    answer(context, r, [{ title, data, legend: group.value ? legend(list) : null, svg: steps(title, list, { x: unit, y: NOT_YET }, { at: moment != null ? { x: moment, text: num(moment) } : null, named: list.length > 4 }),
      note: `Each line starts at 100% and drops when it happens. Rows that were only watched for a while count until then.${r.entry ? " Rows count only from the moment they came into view." : ""}${list.length <= 3 ? " The shade is the 95% range." : ""}` }], data,
    section("Rows still watched", null, r.usual_watch != null && h("p", null, `Watched for ${num(r.usual_watch)} (${unit}) in the middle case.`), watched, h("small", null, `From left to right: after so many ${unit}. Where few rows are left, a curve says little.`)),
    section("In numbers", null, table(data.columns, data.rows, { label: "In numbers" })));
  }, asked.nodes, field("Compare groups of", group), within.node, fold("Options", field("Read the curve at", at, `In the unit of the time column.`), field("Begin the curves at", after, "Later when few rows were watched at the beginning. The curves are then about rows that got that far."), asked.late, whereBox));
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
export const eventWords = (event) => `${event.column} is ${WORDS[event.value] ?? event.value}`;

const shareAt = (c, at) => c.share[c.times.findLastIndex((t) => t <= at)];

/** The charts of a survival run, as parts of the run on the Model page. */
export function survivalParts(run, keep) {
  const { curves: c, spec } = run, unit = spec.target, parts = [], many = c.groups.length;
  const names = many === 1 ? ["All rows"] : many === 2 ? ["Lower risk", "Higher risk"] : many === 3 ? ["Lowest risk", "Middle", "Highest risk"] : ["Lowest risk", "Low", "High", "Highest risk"];
  const tones = many === 4 ? ["--c1", "--c3", REST, "--c2"] : many === 3 ? ["--c1", "--c3", "--c2"] : TONES;
  const groups = c.groups.map((g, i) => ({ name: names[i], tone: tones[i], until: g.until, points: g.times.map((x, k) => ({ x, y: g.share[k] })), said: c.times.map((x, k) => ({ x, y: g.said[k] })).filter((p) => p.x <= g.until) }));
  const title = many > 1 ? "Does it tell high from low risk?" : "What happened, and what was said", text = `${many > 1 ? "Validation rows in equal parts, by the risk the model gave them while they were held out. The further apart the lines, the better. " : ""}Solid: what happened. Dashed: what the model said.`;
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
  return { at, within, read: () => ({ at: at.value.trim() ? Number(at.value) : null, within: within.chosen.length ? within.chosen : null }),
    nodes: [field(`Give chances for this time (${now.target})`, at, "The model gives a risk, a curve, and the chance that it has happened by this time."), within.node] };
}
