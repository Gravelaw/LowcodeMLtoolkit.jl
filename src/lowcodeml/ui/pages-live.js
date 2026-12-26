// Deploy, "Record of use": what a watched model was asked and answered over time, and how right it was.
import { bars, chart, heatmap, legendOf, timeline } from "./charts.js";
import { field, fold, form, h, notice, num, pct, plural, section, select, table, toast } from "./core.js";
import { metricName } from "./pages-model.js";

const TONE = { warning: "warn", alert: "bad" };
const PERIOD = [["", "Automatic"], ["day", "Per day"], ["week", "Per week"], ["month", "Per month"]];

export function liveSection(app, model) {
  const [name, version] = model.split("@"), shown = version ?? app.view.models.find((m) => m.name === name).production; // the record belongs to one version
  const holder = h("div", { class: "form" }), every = select(PERIOD, "", () => draw(), { "aria-label": "Period", style: { width: "auto" } });
  let latest = 0;
  const draw = async () => {
    const mine = ++latest;
    let shown;
    try {
      shown = liveResult(app, model, await app.act("live_use", { model, every: every.value || null }), draw);
    } catch (error) {
      shown = notice("bad", error.message);
    }
    if (mine === latest) holder.replaceChildren(...[shown].flat(9).filter(Boolean));
  };
  app.liveChanged = draw;
  draw();
  return section(`Record of use: ${name}, version ${shown}`, every, holder);
}

function liveResult(app, model, r, redraw) {
  if (!r.periods.length) return h("p", null, "Nothing recorded yet. The commands below keep a record with ", h("code", null, "--watch"), ", and so does the tick on the left when you predict here. Then this shows how the rows and answers shift over time, and how right the model was once you add what really happened.");
  const forecast = r.task === "forecasting", names = r.periods.map((p) => (r.every === "month" ? p.from.slice(0, 7) : p.from));
  const scope = `${plural(r.rows, forecast ? "forecast value" : "row")}, per ${r.every}`;
  const keep = (title, text) => (picked) => app.keep({ from: r, title, text, scope: `Model ${model}. ${scope}`, ...picked });
  const at = (get) => r.periods.map((p, i) => [i, get(p) ?? null]), over = { x: forecast ? `The ${r.every} the forecast is for` : `One ${r.every} each, in UTC` };
  const first = { key: "from", label: { day: "Day", week: "Week from", month: "Month" }[r.every], render: (p) => (r.every === "month" ? p.from.slice(0, 7) : p.from) };
  const rows = { key: "rows", label: forecast ? "Values" : "Rows", num: true, sort: true, render: (p) => num(p.rows) };
  return [verdicts(r),
    r.missed > 0 && notice("warn", `${plural(r.missed, "row")} came in faster than they could be recorded and are not counted.`),
    r.left_out > 0 && h("p", null, h("small", null, `Only the last ${r.periods.length} periods are shown.`)),
    accuracyChart(r, names, at, over, [first, rows], keep), averageChart(r, names, at, over, [first, rows], keep),
    shiftChart(r, names, at, over, [first, rows], keep), columnMap(r, names, keep),
    !r.drift && !r.accuracy && titled("Rows in use", { title: "Rows in use", keep: keep("Rows in use", ""), svg: bars("Rows in use", r.periods.map((p, i) => ({ label: names[i], value: p.rows }))), data: { columns: [first, rows], rows: r.periods } }),
    r.drift && fold(`Every column, newest ${r.every} (${r.drift.from})`, table([
      { key: "column", label: "Column" }, { key: "status", label: "Result", render: (c) => h("span", { class: TONE[c.status] }, c.status) }, { key: "psi", label: "Shift", num: true, sort: true, render: (c) => (c.psi == null ? "–" : c.psi.toFixed(3)) },
      { key: "missing_before", label: "Missing then", num: true, render: (c) => pct(c.missing_before) }, { key: "missing_now", label: "Missing now", num: true, sort: true, render: (c) => pct(c.missing_now) }, { key: "new_rows", label: "Rows with a new value", num: true, render: (c) => num(c.new_rows ?? 0) },
    ], r.columns)),
    r.outcome && outcomeForm(app, model, r, redraw)];
}

const titled = (title, drawing) => h("div", { class: "form" }, h("h3", null, title), chart(drawing));

function verdicts(r) {
  const drift = r.drift && { ok: "The newest rows look like the training rows.", warning: "Some columns of the newest rows changed.", alert: "The newest rows clearly differ from the training rows. Check before you trust the answers." }[r.drift.status];
  const most = r.drift && r.drift.status !== "ok" && r.columns.filter((c) => c.psi != null).sort((a, b) => b.psi - a.psi)[0];
  const right = r.accuracy && { ok: r.expected == null ? "Outcomes are known." : "Where outcomes are known, the model is about as good as in validation.", warning: "The newest answers with a known outcome were worse than in validation.", alert: "The model has been worse than in validation for two periods in a row. Train again on newer rows." }[r.accuracy.status];
  const waits = [!r.drift && r.task !== "forecasting" && `No verdict on drift yet: that takes ${num(r.limits.rows)} rows in one ${r.every}.`, !r.accuracy && r.outcome && `No verdict on accuracy yet: that takes ${r.limits.known} rows with a known outcome in one ${r.every}.`].filter(Boolean);
  return [r.unit && notice("warn", r.unit), right && h("p", { class: `lead ${TONE[r.accuracy.status] ?? ""}` }, right), r.handled && h("p", null, r.handled.words), drift && h("p", { class: `lead ${TONE[r.drift.status] ?? ""}` }, drift, most && ` ${most.column} moved most: a shift of ${most.psi.toFixed(2)}, where an alert starts at ${r.limits.alert}.`), waits.length > 0 && h("p", null, waits.join(" "))];
}

function accuracyChart(r, names, at, over, columns, keep) {
  if (!r.periods.some((p) => p.score != null)) return null;
  const word = metricName(r.metric), title = `${word} in use`, band = r.periods.map((p, i) => [i, p.low ?? null, p.high ?? null]), better = r.higher_is_better ? "Higher is better." : "Lower is better.";
  const lines = [r.expected != null && { name: "in validation", tone: "--ink", dashed: true, points: at(() => r.expected) }, { name: word, tone: "--c1", points: at((p) => p.score) }].filter(Boolean);
  return titled(title, { title, keep: keep(title, better), legend: legendOf([[`${word}, with its 95% range`, "--c1"], ...(r.expected == null ? [] : [["In validation", "--ink"]])]), svg: timeline(title, { times: names, lines, bands: [{ points: band }] }, { ...over, y: word }),
    data: { columns: [...columns, { key: "known", label: "Known outcomes", num: true, render: (p) => num(p.known) }, ...[["score", word], ["low", "From"], ["high", "To"]].map(([key, label]) => ({ key, label, num: true, render: (p) => (p[key] == null ? "–" : num(p[key])) }))], rows: r.periods },
    note: `${better} The range is what chance alone allows with this many outcomes.` });
}

function averageChart(r, names, at, over, columns, keep) {
  if (!r.periods.some((p) => p.average_real != null)) return null;
  const chance = r.task === "classification", title = chance ? "Expected and real share" : "Average answer and what happened", y = chance ? "Share" : r.outcome.actual;
  return titled(title, { title, keep: keep(title, "Rows with a known outcome."), legend: legendOf([["What the model said", "--c1"], ["What happened", "--ink"]]),
    svg: timeline(title, { times: names, lines: [{ name: "happened", tone: "--ink", points: at((p) => p.average_real) }, { name: "said", tone: "--c1", points: at((p) => p.average_answer) }] }, { ...over, y }),
    data: { columns: [...columns, { key: "average_answer", label: "The model said", num: true, render: (p) => (p.average_answer == null ? "–" : num(p.average_answer)) }, { key: "average_real", label: "What happened", num: true, render: (p) => (p.average_real == null ? "–" : num(p.average_real)) }], rows: r.periods },
    note: "Only rows with a known outcome. When the lines part, the answers are too high or too low on the whole." });
}

function shiftChart(r, names, at, over, columns, keep) {
  if (!r.drift) return null;
  const title = "Shift from the training rows", most = (p) => (p.shift ? Object.entries(p.shift).filter(([c, v]) => c !== "(prediction)" && v != null).reduce((a, b) => (b[1] > a[1] ? b : a), ["", 0]) : [null, null]);
  return titled(title, { title, keep: keep(title, "Population stability index per period."), legend: legendOf([["The answers", "--c1"], ["The column that shifted most", "--c2"], [`Alert from ${r.limits.alert}`, "--ink"]]),
    svg: timeline(title, { times: names, lines: [{ name: "alert from", tone: "--ink", dashed: true, points: at(() => r.limits.alert) }, { name: "most shifted column", tone: "--c2", points: at((p) => most(p)[1]) }, { name: "answers", tone: "--c1", points: at((p) => p.shift?.["(prediction)"]) }] }, { ...over, y: "Shift (PSI)" }, { zero: true }),
    data: { columns: [...columns, { key: "answers", label: "Answers", num: true, render: (p) => (p.shift ? p.shift["(prediction)"].toFixed(3) : "too few rows") }, { key: "column", label: "Column that shifted most", render: (p) => most(p)[0] ?? "" }, { key: "most", label: "Its shift", num: true, render: (p) => most(p)[1]?.toFixed(3) ?? "–" }], rows: r.periods },
    note: `A warning from ${r.limits.warning}, an alert from ${r.limits.alert}. Periods with fewer than ${num(r.limits.rows)} rows are left out, because few rows differ by chance.` });
}

function columnMap(r, names, keep) {
  const judged = r.periods.map((p, i) => [p, names[i]]).filter(([p]) => p.shift);
  if (judged.length < 2) return null;
  const highest = (c) => Math.max(...judged.map(([p]) => p.shift[c] ?? 0)), all = Object.keys(judged[0][0].shift).filter((c) => c !== "(prediction)" && judged.some(([p]) => p.shift[c] != null)).toSorted((a, b) => highest(b) - highest(a)), shown = all.slice(0, 20);
  if (!shown.length) return null;
  const title = "Which columns shifted, and when", limit = Math.max(2 * r.limits.alert, 0.01);
  return titled(title, { title, keep: keep(title, "Population stability index per column and period."), svg: heatmap(title, { rows: shown, columns: judged.map(([, n]) => n), values: shown.map((c) => judged.map(([p]) => p.shift[c] ?? null)), row_tree: [], column_tree: [] }, { limit, lowest: 0, scaleLabel: "shift (PSI) or more", tip: (i, j) => `${shown[i]}, ${judged[j][1]}\nshift ${judged[j][0].shift[shown[i]]?.toFixed(3) ?? "unknown"}` }),
    data: { columns: [{ key: "column", label: "Column" }, ...judged.map(([, n], j) => ({ key: `p${j}`, label: n, num: true, render: (row) => row[`p${j}`]?.toFixed(3) ?? "–" }))], rows: shown.map((c) => ({ column: c, ...Object.fromEntries(judged.map(([p], j) => [`p${j}`, p.shift[c]])) })) },
    note: all.length > shown.length ? `The ${shown.length} columns that shifted most, of ${all.length}.` : null });
}

function outcomeForm(app, model, r, redraw) {
  const tables = Object.keys(app.view.tables), forecast = r.task === "forecasting", holder = h("div", { class: "form" });
  let key, actual;
  const show = (name) => {
    const columns = Object.keys(app.view.tables[name].types);
    key = select(columns, columns.includes(r.outcome.key) ? r.outcome.key : columns.includes("prediction_id") ? "prediction_id" : columns[0]);
    actual = select(columns, columns.includes(r.outcome.actual) ? r.outcome.actual : columns.at(-1));
    holder.replaceChildren(...(forecast ? [] : [field("Column with the id", key, r.outcome.key ? `Holds the same ids as ${r.outcome.key} in the scored rows.` : "The prediction id that came with each answer over HTTP or on a stream."), field("Column with what happened", actual)]));
  };
  const rows = select(tables, tables.at(-1), show);
  show(rows.value);
  const nameless = !forecast && !r.outcome.key && h("p", null, "This model has no column that names each row. So outcomes can only be added for rows that were asked over HTTP or on a stream, where every answer comes with a prediction id. Rows predicted from a table are counted, but cannot be matched. To match them, use a column as Identifier on the Data page and train again.");
  return fold("Add what really happened", nameless || null, form("Add outcomes", async (say) => {
    const done = await app.run("add_outcomes", { model, source: rows.value, ...(forecast ? {} : { key: key.value, actual: actual.value }) }, `Add outcomes for ${model}`, { say });
    if (!done) return;
    toast(`${plural(done.added, "outcome")} added.${done.not_answered ? ` ${plural(done.not_answered, "row")} had no answer of this model.` : ""}${done.note ? ` ${done.note}` : ""}`, Boolean(done.note));
    redraw();
  }, field(forecast ? "The history with the new periods" : "Table with the outcomes", rows, "Import the file on the Data page first. Sending a row again replaces its outcome."), holder));
}
