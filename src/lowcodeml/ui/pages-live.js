// Deploy, "Watch": what a watched model was asked and answered over time, how right it was, and how outcomes arrive.
import { bars, chart, heatmap, legendOf, timeline } from "./charts.js";
import { button, closer, dialog, field, fold, form, h, input, notice, num, pct, plural, section, select, table, toast } from "./core.js";
import { metricName } from "./pages-model.js";

const TONE = { warning: "warn", alert: "bad" };
const PERIOD = [["", "Automatic"], ["day", "Per day"], ["week", "Per week"], ["month", "Per month"]];

export function liveSection(app, model, models) {
  const [name, version] = model.split("@"), shown = version ?? app.view.models.find((m) => m.name === name).production; // the record belongs to one version
  const holder = h("div", { class: "form" }), every = select(PERIOD, "", () => draw(), { "aria-label": "Period", style: { width: "auto" } });
  const which = select(models, model, (m) => app.go("deploy", { tab: "watch", model: m }), { "aria-label": "Model", style: { width: "auto" } });
  let latest = 0;
  const draw = async () => {
    const mine = ++latest;
    let shown;
    try {
      shown = liveResult(app, model, await app.act("live_use", { model, every: every.value || null }), changed);
    } catch (error) {
      shown = notice("bad", error.message);
    }
    if (mine === latest) holder.replaceChildren(...[shown].flat(9).filter(Boolean));
  };
  const changed = () => {
    app.lookForAlerts();
    return draw();
  };
  holder.append(h("p", { role: "status" }, "Reading the record…"));
  draw();
  return section(`Record of use: ${name}, version ${shown}`, [which, every], holder);
}

/** One word and a time, as for everything that runs by itself. */
function stateLine(r) {
  const alert = [r.drift, r.accuracy].some((v) => v?.status === "alert"), waits = !r.drift && !r.accuracy;
  const when = r.last_day && (r.quiet_days > 0 ? `last asked on ${r.last_day}, ${plural(r.quiet_days, "whole day")} ago` : `last asked on ${r.last_day}`);
  return h("p", { class: "state-line" }, h("b", { class: alert ? "bad" : null }, alert ? "Alert" : waits ? "No verdict yet" : "Up to date"), when && h("small", null, when));
}

function liveResult(app, model, r, redraw) {
  if (!r.periods.length) return h("p", null, "Nothing recorded yet. The commands under “For programmers” on the tab Use keep a record with ", h("code", null, "--watch"), ", and so does the tick “Count these rows as real use” when you predict there. Then this shows how the rows and answers shift over time, and how right the model was once you add what really happened.");
  const forecast = r.task === "forecasting", names = r.periods.map((p) => (r.every === "month" ? p.from.slice(0, 7) : p.from));
  const scope = `${plural(r.rows, forecast ? "forecast value" : "row")}, per ${r.every}`;
  const keep = (title, text) => (picked) => app.keep({ from: r, title, text, scope: `Model ${model}. ${scope}`, ...picked });
  const at = (get) => r.periods.map((p, i) => [i, get(p) ?? null]), over = { x: forecast ? `The ${r.every} the forecast is for` : `One ${r.every} each, in UTC` };
  const first = { key: "from", label: { day: "Day", week: "Week from", month: "Month" }[r.every], render: (p) => (r.every === "month" ? p.from.slice(0, 7) : p.from) };
  const rows = { key: "rows", label: forecast ? "Values" : "Rows", num: true, sort: true, render: (p) => num(p.rows) };
  return [stateLine(r), verdicts(r), r.question && asked(app, model, r, redraw),
    r.missed > 0 && notice("warn", `${plural(r.missed, "row")} came in faster than they could be recorded and are not counted.`),
    r.left_out > 0 && h("p", null, h("small", null, `Only the last ${r.periods.length} periods are shown.`)),
    accuracyChart(r, names, at, over, [first, rows], keep), averageChart(r, names, at, over, [first, rows], keep),
    shiftChart(r, names, at, over, [first, rows], keep), columnMap(r, names, keep),
    !r.drift && !r.accuracy && titled("Rows in use", { title: "Rows in use", keep: keep("Rows in use", ""), svg: bars("Rows in use", r.periods.map((p, i) => ({ label: names[i], value: p.rows }))), data: { columns: [first, rows], rows: r.periods } }),
    r.drift && fold(`Every column, newest ${r.every} (${r.drift.from})`, table([
      { key: "column", label: "Column" }, { key: "status", label: "Result", render: (c) => h("span", { class: TONE[c.status] }, c.status) }, { key: "psi", label: "Shift", num: true, sort: true, render: (c) => (c.psi == null ? "–" : c.psi.toFixed(3)) },
      { key: "missing_before", label: "Missing then", num: true, render: (c) => pct(c.missing_before) }, { key: "missing_now", label: "Missing now", num: true, sort: true, render: (c) => pct(c.missing_now) }, { key: "new_rows", label: "Rows with a new value", num: true, render: (c) => num(c.new_rows ?? 0) },
    ], r.columns)),
    r.outcome && outcomeForm(app, model, r, redraw), r.arrival && arrivalForm(app, model, r, redraw), keepForm(app, model, r, redraw)];
}

/** What the record holds, and when it is deleted. */
function keepForm(app, model, r, redraw) {
  const name = model.split("@")[0], days = input(r.keep ?? 365, { type: "number", min: 1, max: 36500, required: true }), length = field("Days", days);
  const how = select([["", "Always"], ["days", "For some days"]], r.keep ? "days" : "", () => show());
  const show = () => { length.hidden = !how.value; days.disabled = !how.value; };
  show();
  return fold(`How long is it kept? ${r.keep ? `For ${plural(r.keep, "day")}` : "Always"}`, form("Save", async () => {
    const limit = how.value ? Number(days.value) : null;
    const keep = async () => {
      const done = await app.act("keep_record", { model, days: limit });
      toast(done.deleted_days ? `Saved. ${plural(done.deleted_days, "older day")} deleted.` : "Saved for all versions of this model.");
      await redraw();
    };
    if (!limit || limit >= (r.keep ?? Infinity)) return keep();
    const sure = form("Delete older days", async () => {
      await keep();
      close();
    }, h("p", null, `What was recorded more than ${plural(limit, "day")} ago is deleted for all versions of ${name}, now and with every new day. The earliest day here is ${r.first_day}. It cannot be brought back.`));
    sure.querySelector(".main").classList.add("delete");
    const { close } = dialog(`Keep the record of ${name} for ${plural(limit, "day")}`, sure, [closer("Cancel")]);
    return undefined;
  }, h("p", null, "The record holds no values of the rows. Their ids are stored as checksums that need a secret from the project folder, so the record alone does not tell whose rows they are."), field("Keep the record", how), length));
}

const titled = (title, drawing) => h("div", { class: "form" }, h("h3", null, title), chart(drawing));

function verdicts(r) {
  const drift = r.drift && { ok: "The newest rows look like the training rows.", warning: "Some columns of the newest rows changed.", alert: "The newest rows clearly differ from the training rows. Check before you trust the answers." }[r.drift.status];
  const most = r.drift && r.drift.status !== "ok" && r.columns.filter((c) => c.psi != null).sort((a, b) => b.psi - a.psi)[0];
  const right = r.accuracy && { ok: r.expected == null ? "Outcomes are known." : "Where outcomes are known, the model is about as good as in validation.", warning: "The newest answers with a known outcome were worse than in validation.", alert: "The model has been worse than in validation for two periods in a row. Train again on newer rows." }[r.accuracy.status];
  const waits = [!r.drift && r.task !== "forecasting" && `No verdict on drift yet: that takes ${num(r.limits.rows)} rows in one ${r.every}.`, r.waiting?.words].filter(Boolean);
  return [r.unit && notice("warn", r.unit), right && h("p", { class: `lead ${TONE[r.accuracy.status] ?? ""}` }, right), r.handled && h("p", null, r.handled.words), drift && h("p", { class: `lead ${TONE[r.drift.status] ?? ""}` }, drift, most && ` ${most.column} moved most: a shift of ${most.psi.toFixed(2)}, where an alert starts at ${r.limits.alert}.`), waits.length > 0 && h("p", null, waits.join(" "))];
}

/** The periods with a score that can still change, because outcomes are missing. */
const unfinished = (r) => r.periods.flatMap((p, i) => (p.score != null && p.why && !["few", "some"].includes(p.why) ? [i] : []));

function accuracyChart(r, names, at, over, columns, keep) {
  if (!r.periods.some((p) => p.score != null)) return null;
  const word = metricName(r.metric), title = `${word} in use`, band = r.periods.map((p, i) => [i, p.low ?? null, p.high ?? null]), better = r.higher_is_better ? "Higher is better." : "Lower is better.";
  const open = unfinished(r);
  const lines = [r.expected != null && { name: "in validation", tone: "--ink", dashed: true, points: at(() => r.expected) }, { name: word, tone: "--c1", points: at((p) => p.score), open }].filter(Boolean);
  return titled(title, { title, keep: keep(title, better), legend: legendOf([[`${word}, with its 95% range`, "--c1"], ...(r.expected == null ? [] : [["In validation", "--ink"]])]), svg: timeline(title, { times: names, lines, bands: [{ points: band }] }, { ...over, y: word }),
    data: { columns: [...columns, { key: "known", label: "Known outcomes", num: true, render: (p) => num(p.known) }, ...(r.periods.some((p) => p.asked != null) ? [{ key: "asked", label: "Waited for", num: true, render: (p) => (p.asked == null ? "–" : num(p.asked)) }] : []), ...[["score", word], ["low", "From"], ["high", "To"]].map(([key, label]) => ({ key, label, num: true, render: (p) => (p[key] == null ? "–" : num(p[key])) }))], rows: r.periods },
    note: `${better} The range is what chance alone allows with this many outcomes.${open.length ? " A ring: outcomes are still missing, so the score can change." : ""}` });
}

function averageChart(r, names, at, over, columns, keep) {
  if (!r.periods.some((p) => p.average_real != null)) return null;
  const chance = r.task === "classification", title = chance ? "Expected and real share" : "Average answer and what happened", y = chance ? "Share" : r.outcome.actual;
  return titled(title, { title, keep: keep(title, "Rows with a known outcome."), legend: legendOf([["What the model said", "--c1"], ["What happened", "--ink"]]),
    svg: timeline(title, { times: names, lines: [{ name: "happened", tone: "--ink", points: at((p) => p.average_real), open: unfinished(r) }, { name: "said", tone: "--c1", points: at((p) => p.average_answer), open: unfinished(r) }] }, { ...over, y }),
    data: { columns: [...columns, { key: "average_answer", label: "The model said", num: true, render: (p) => (p.average_answer == null ? "–" : num(p.average_answer)) }, { key: "average_real", label: "What happened", num: true, render: (p) => (p.average_real == null ? "–" : num(p.average_real)) }], rows: r.periods },
    note: `Only rows with a known outcome. When the lines part, the answers are too high or too low on the whole.${unfinished(r).length ? " A ring: outcomes are still missing, and the first to arrive are often not like the rest." : ""}` });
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
    toast(`${num(done.added)} matched${done.not_answered ? `, ${num(done.not_answered)} ${done.not_answered === 1 ? "belongs" : "belong"} to no answer` : ""}.${done.note ? ` ${done.note}` : ""}`, Boolean(done.note));
    redraw();
  }, field(forecast ? "The history with the new periods" : "Table with the outcomes", rows, "Import the file on the Data page first. Sending a row again replaces its outcome."), holder));
}

// ---- how outcomes arrive

const ARRIVE = [["all", "For all rows, sooner or later"], ["random", "Only for rows that were picked at random"], ["some", "Only for some rows, such as those that were checked"]];
const HINTS = {
  all: "A verdict waits until 95% are known, because the first to arrive are often not like the rest.",
  random: "The rows that are known speak for all, so a verdict needs only enough of them.",
  some: "The score then holds only for those rows, so there is no verdict.",
};
/** What silence means can only be known by a person. So it is asked once there is some, and nothing is chosen in advance. */
function asked(app, model, r, redraw) {
  const { no } = r.arrival, say = (silence) => async () => {
    await app.act("outcomes_arrive", { model, silence });
    toast("Saved for all versions of this model.");
    await redraw();
  };
  return h("ul", { class: "found" }, h("li", null, h("div", null, h("b", null, "Did it not happen for the others, or do you not know?"), h("small", null, r.question.words.split(/ (?=Did it not)/)[0])),
    h("div", { class: "tools" }, button(`It did not happen (${no})`, say("no")), button("I do not know", say("unknown")))));
}

function arrivalForm(app, model, r, redraw) {
  const { arrive, silence, after, can_be_silent: canBeSilent, no } = r.arrival, days = input(after, { type: "number", min: 1, max: 730, required: true });
  const hint = h("p", null), quiet = h("div", { class: "form" });
  const how = select(ARRIVE, arrive, () => show()), means = select([["ask", "Ask me"], ["no", `It did not happen (${no})`], ["unknown", "Not known"]], silence);
  quiet.append(field("If nothing is heard", means), field("After this many days", days, "Counted from the day of the answer, or from the last outcome of that day."));
  const show = () => {
    hint.textContent = HINTS[how.value];
    quiet.hidden = how.value !== "all" || !canBeSilent;
  };
  show();
  const now = ARRIVE.find(([key]) => key === arrive)[1], heard = arrive === "all" && canBeSilent && silence === "no" ? `. After ${plural(after, "day")} without news: ${no}` : "";
  return fold(`How do outcomes arrive? ${now}${heard}`, form("Save", async () => {
    await app.act("outcomes_arrive", { model, arrive: how.value, ...(quiet.hidden ? {} : { silence: means.value, after: Number(days.value) }) });
    toast("Saved for all versions of this model.");
    await redraw();
  }, field("How do outcomes arrive?", how), hint, quiet));
}
