// Deploy, "Watch": what a watched model was asked and answered over time, how right it was, and how outcomes arrive.
import { bars, chart, curve, heatmap, legendOf, timeline } from "./charts.js";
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
  return [stateLine(r), verdicts(r), chancesChart(r, keep), r.question && asked(app, model, r, redraw),
    r.missed > 0 && notice("warn", `${plural(r.missed, "row")} came in faster than they could be recorded and are not counted.`),
    r.left_out > 0 && h("p", null, h("small", null, `Only the last ${r.periods.length} periods are shown.`)),
    accuracyChart(r, names, at, over, [first, rows], keep), averageChart(r, names, at, over, [first, rows], keep),
    shiftChart(r, names, at, over, [first, rows], keep), columnMap(r, names, keep),
    !r.drift && !r.accuracy && titled("Rows in use", { title: "Rows in use", keep: keep("Rows in use", ""), svg: bars("Rows in use", r.periods.map((p, i) => ({ label: names[i], value: p.rows }))), data: { columns: [first, rows], rows: r.periods } }),
    r.drift && fold(`Every column, newest ${r.every} (${r.drift.from})`, table([
      { key: "column", label: "Column" }, { key: "status", label: "Result", render: (c) => h("span", { class: TONE[c.status] }, c.status) }, { key: "psi", label: "Shift", num: true, sort: true, render: (c) => (c.psi == null ? "–" : c.psi.toFixed(3)) },
      { key: "missing_before", label: "Missing then", num: true, render: (c) => pct(c.missing_before) }, { key: "missing_now", label: "Missing now", num: true, sort: true, render: (c) => pct(c.missing_now) }, { key: "new_rows", label: "Rows with a new value", num: true, render: (c) => num(c.new_rows ?? 0) },
    ], r.columns)),
    r.outcome && outcomeForm(app, model, r, redraw), r.arrival && r.collected > 0 && r.outcome.key && againForm(app, model, r), r.arrival && arrivalForm(app, model, r, redraw), keepForm(app, model, r, redraw)];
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

/** Rows with a category that no training row had: how many came, and whether training again would learn it. */
function notLearned(found) {
  if (!found?.length) return null;
  const again = found.filter((one) => one.again);
  return h("div", { class: "form", "data-does": "expected" }, h("h3", null, "Categories the model never learned"), again.length > 0 && notice("info", `${again.map((one) => one.name).join(", ")} ${again.length === 1 ? "has" : "have"} enough rows with a known outcome now. Train again, and the model learns ${again.length === 1 ? "it" : "them"} from these.`),
    table([{ key: "column", label: "Column", head: true }, { key: "name", label: "Category" }, { key: "rows", label: "Rows", num: true, render: (one) => num(one.rows) }, { key: "known", label: "With a known outcome", num: true, render: (one) => num(one.known) }, { key: "words", label: "What the model did", wrap: true }], found, { label: "Categories the model never learned" }));
}

function verdicts(r) {
  const drift = r.drift && { ok: "The newest rows look like the training rows.", warning: "Some columns of the newest rows changed.", alert: "The newest rows clearly differ from the training rows. Check before you trust the answers." }[r.drift.status];
  const most = r.drift && r.drift.status !== "ok" && r.columns.filter((c) => c.psi != null).sort((a, b) => b.psi - a.psi)[0];
  const right = r.accuracy && !r.chances && { ok: r.expected == null ? "Outcomes are known." : "Where outcomes are known, the model is about as good as in validation.", warning: "The newest answers with a known outcome were worse than in validation.", alert: "The model has been worse than in validation for two periods in a row. Train again on newer rows." }[r.accuracy.status];
  const waits = [!r.drift && r.task !== "forecasting" && `No verdict on drift yet: that takes ${num(r.limits.rows)} rows in one ${r.every}.`, r.waiting?.words, r.expected_note, r.counted_same].filter(Boolean);
  const held = r.periods.findLast((p) => p.inside != null), narrow = held && !held.why && held.inside < held.promised - 2 * Math.sqrt(held.promised * (1 - held.promised) / held.known);
  const ranges = held && h("p", { class: narrow ? "warn" : "" }, `${pct(held.inside, 0)} of the newest known outcomes lay inside the range of their answer. ${pct(held.promised, 0)} were promised${narrow ? ", so the ranges are too narrow now. Train again on newer rows" : ""}.`);
  const off = r.chances?.words && [h("p", { class: `lead ${TONE[r.chances.verdict] ?? ""}` }, { ok: "The chances were right, as far as this many outcomes can tell. ", warning: "The chances were off. ", alert: "The chances were clearly off. Train again on newer rows. " }[r.chances.verdict], r.chances.words)];
  return [r.unit && notice("warn", r.unit), r.asked_again && notice("warn", r.asked_again), off, right && h("p", { class: `lead ${TONE[r.accuracy.status] ?? ""}` }, right), ranges, r.handled && h("p", null, r.handled.words), drift && h("p", { class: `lead ${TONE[r.drift.status] ?? ""}` }, drift, most && ` ${most.column} moved most: a shift of ${most.psi.toFixed(2)}, where an alert starts at ${r.limits.alert}.`), waits.length > 0 && h("p", null, waits.join(" ")), notLearned(r.expected_categories)];
}

/** For the time until something happens: what was said beside what happened, in three groups by risk. */
function chancesChart(r, keep) {
  const c = r.chances;
  if (!c?.groups.length) return null;
  const when = `${c.ahead ? "within" : "by"} ${num(c.by)}${c.unit ? ` ${c.unit}` : ""}`, title = "What was said, and what happened", names = ["Lowest risk", "Middle", "Highest risk"];
  const note = `On the dashed line, a chance of 30% happens 30% of the time. ${r.arrival.arrive === "all" ? `Rows without news count as still going until ${c.complete}.` : "Only rows with a known outcome."}`;
  return titled(title, { title, keep: keep(title, note), svg: curve(title, c.groups.map((g, i) => ({ x: g.said, y: g.happened, tip: `${names[i]}\nsaid ${pct(g.said)}\nhappened ${pct(g.happened)}, ${pct(g.low)} to ${pct(g.high)}` })), { x: `Said: chance ${when}`, y: `Happened ${when}` }), note,
    data: { columns: [{ key: "name", label: "Rows by risk", head: true }, { key: "rows", label: "Rows", num: true, render: (g) => num(g.rows) }, ...[["said", "Said"], ["happened", "Happened"], ["low", "From"], ["high", "To"]].map(([key, label]) => ({ key, label, num: true, render: (g) => pct(g[key]) }))], rows: [...c.groups.map((g, i) => ({ ...g, name: names[i] })), { ...c.all, name: "All rows" }] } });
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
    data: { columns: [...columns, { key: "average_answer", label: "The model said", num: true, render: (p) => (p.average_answer == null ? "–" : num(p.average_answer)) }, { key: "average_real", label: "What happened", num: true, render: (p) => (p.average_real == null ? "–" : num(p.average_real)) }, ...(r.periods.some((p) => p.inside != null) ? [{ key: "inside", label: "Inside the range", num: true, render: (p) => (p.inside == null ? "–" : pct(p.inside, 0)) }] : [])], rows: r.periods },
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

const SAME_DAY = "\n"; // no column has this name

/** Which question the rows of a table belong to, when the same id was asked about again. */
function dayOfQuestion(types, hint) {
  const dates = Object.keys(types).filter((c) => types[c].startsWith("date")), same = input("", { type: "date" }), sameDay = field("That day", same);
  const day = select([["", "Each id was asked about on one day only"], [SAME_DAY, "The same day for all rows"], ...dates.map((c) => [c, c])], "", () => show());
  const show = () => { sameDay.hidden = same.disabled = day.value !== SAME_DAY; same.required = !same.disabled; };
  show();
  return { fields: [field("Day of the question", day, hint), sameDay], said: () => (day.value ? { asked_on: day.value === SAME_DAY ? same.value : day.value } : {}) };
}

function outcomeForm(app, model, r, redraw) {
  const tables = Object.keys(app.view.tables), forecast = r.task === "forecasting", holder = h("div", { class: "form" }), lasts = Boolean(r.outcome.time);
  const until = input(r.arrival?.complete ?? "", { type: "date" }), unit = select([["", "Choose…"], ...UNITS], "");
  let key, actual, time, day;
  const show = (name) => {
    const columns = Object.keys(app.view.tables[name].types);
    key = select(columns, columns.includes(r.outcome.key) ? r.outcome.key : columns.includes("prediction_id") ? "prediction_id" : columns[0]);
    actual = select(columns, columns.includes(r.outcome.actual) ? r.outcome.actual : columns.at(-1));
    time = select(columns, columns.includes(r.outcome.time) ? r.outcome.time : columns[0]);
    day = dayOfQuestion(app.view.tables[name].types, "Needed when the same id was asked about again, such as every month. The outcome then goes to the last question up to that day.");
    holder.replaceChildren(...(forecast ? [] : [field("Column with the id", key, r.outcome.key ? `Holds the same ids as ${r.outcome.key} in the scored rows.` : "The prediction id that came with each answer over HTTP or on a stream."), field("Column with what happened", actual), ...(lasts ? [] : day.fields), lasts && field("Column with how long it took", time, `In the unit of ${r.outcome.time}, from the start of each row. Rows where nothing happened yet can be left out.`), lasts && field("Complete until", until, HINT_DAY), lasts && !r.chances?.unit && field("The time is counted in", unit)].filter(Boolean)));
  };
  const rows = select(tables, tables.at(-1), show);
  show(rows.value);
  const nameless = !forecast && !r.outcome.key && h("p", null, "This model has no column that names each row. So outcomes can only be added for rows that were asked over HTTP or on a stream, where every answer comes with a prediction id. Rows predicted from a table are counted, but cannot be matched. To match them, use a column as Identifier on the Data page and train again.");
  return fold("Add what really happened", nameless || null, form("Add outcomes", async (say) => {
    const done = await app.run("add_outcomes", { model, source: rows.value, ...(forecast ? {} : { key: key.value, actual: actual.value, ...(lasts ? { time: time.value } : day.said()) }) }, `Add outcomes for ${model}`, { say });
    if (!done) return;
    if (until.value || unit.value) await app.act("outcomes_arrive", { model, ...(until.value ? { complete: until.value } : {}), ...(unit.value ? { unit: unit.value } : {}) });
    toast(`${num(done.added)} matched${done.not_answered ? `, ${num(done.not_answered)} ${done.not_answered === 1 ? "belongs" : "belong"} to no answer` : ""}.${done.note ? ` ${done.note}` : ""}`, Boolean(done.note));
    redraw();
  }, field(forecast ? "The history with the new periods" : "Table with the outcomes", rows, "Import the file on the Data page first. Telling the outcome of a question again replaces it."), holder));
}

/** The live model learns again with the rows whose outcome is known. The new version waits for a comparison. */
function againForm(app, model, r) {
  const tables = Object.keys(app.view.tables), key = r.outcome.key, fits = tables.filter((t) => key in app.view.tables[t].types && t !== app.view.split?.table);
  const holder = h("div", { class: "form" }), result = h("div", { class: "form" });
  let day;
  const show = (name) => {
    day = dayOfQuestion(name ? app.view.tables[name].types : {}, "Needed when the same id was asked about again, such as every month: the day on which these rows were asked about.");
    holder.replaceChildren(...day.fields);
  };
  const rows = select([...(fits.length ? [] : [["", `No other table has the column ${key}`]]), ...fits], fits.at(-1) ?? "", show);
  rows.required = true;
  show(rows.value);
  return fold(`Train again with ${plural(r.collected, "collected outcome")}`, form("Train again", async (say) => {
    const made = await app.run("train_again", { model, source: rows.value, ...day.said(), by: localStorage.getItem("person") ?? "" }, `Train ${model.split("@")[0]} again`, { say });
    if (!made) return;
    result.replaceChildren(h("p", { class: "lead" }, made.words), ...made.notes.map((n) => notice("warn", n)), h("p", null, h("a", { href: app.address("deploy", { tab: "versions" }) }, "Compare it with the live version")));
  }, field("Table with these rows", rows, `The record keeps no values, only what was answered and what happened. So choose the table with the rows that were asked about: the column ${key} tells which outcome belongs to which row.`), holder,
  h("p", null, "The new rows go under those that the live version learned from, in a table of their own. The settings stay the same, and other test rows are set aside. The new version is not in production.")), result);
}

// ---- how outcomes arrive

const UNITS = ["hours", "days", "weeks", "months", "years"].map((u) => [u, u]);
const HINT_DAY = "Everything that happened up to this day is in the outcomes. Rows without news count as still going until then. Without the day there is no verdict.";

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
  if (r.outcome.time) return completeForm(app, model, r, redraw);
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

/** The same question for the time until something happens. There, the day matters up to which nothing is missing. */
function completeForm(app, model, r, redraw) {
  const { arrive, complete, unit } = r.arrival, known = unit ?? r.chances?.unit, until = input(complete ?? "", { type: "date" }), counted = select(known ? UNITS : [["", "Choose…"], ...UNITS], known ?? "");
  const hint = h("p", null), day = field("Complete until", until, HINT_DAY), how = select(ARRIVE, arrive, () => show());
  const show = () => {
    hint.textContent = { all: "", random: HINTS.random, some: "What was said and what happened are shown only for those rows, so there is no verdict." }[how.value];
    day.hidden = how.value !== "all";
  };
  show();
  const now = ARRIVE.find(([key]) => key === arrive)[1], heard = arrive === "all" && complete ? `, complete until ${complete}` : "";
  return fold(`How do outcomes arrive? ${now}${heard}`, form("Save", async () => {
    await app.act("outcomes_arrive", { model, arrive: how.value, ...(!day.hidden && until.value ? { complete: until.value } : {}), ...(counted.value ? { unit: counted.value } : {}) });
    toast("Saved for all versions of this model.");
    await redraw();
  }, field("How do outcomes arrive?", how), hint, day, field("The time is counted in", counted)));
}
