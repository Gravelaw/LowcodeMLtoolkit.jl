// Forecasting: the windows and the model on the left; backtest, error by distance and series on the right.
import { aged, button, closer, copyText, del, dialog, get, post, put, size, toast, checkbox, checks, choice, facts, field, fold, form, h, input, list, modelPick, more, notice, num, pct, plural, rowsGone, section, select, table, tick, when, wrong, isType, onePeriod, realTime } from "./core.js";
import { bars, chart, legendOf, spikes, timeline } from "./charts.js";
import { countFits, exportRun, goesOn, howItLearned, inTwo, insteadOf, learningPart, notesOf, searchFound, SETTINGS, register, scoreTest, testVerdict, trained, worth } from "./pages-model.js";
import { columnPicker } from "./columns.js";
import { TRAINING_CHOICE, networkPart, networkSection } from "./pages-network.js";
import { fillsNote } from "./pages-target.js";
import { testRowsNext } from "./strip.js";
import { fill, searchForm, trialChoice, withAuto } from "./tuning.js";
import { GOAL, allScores, chooseBy, metricName, scoreText, simplest } from "./scores.js";

export const COMBINE = [["", "There is only one"], ["sum", "Add them up"], ["mean", "Take the average"], ["last", "Take the last one"]];
export const GAPS = [["missing", "Unknown"], ["zero", "Zero: nothing happened"]];
const AUTO = [["auto", "Find out"], ["yes", "Yes"], ["no", "No"]];
const LEARNERS = new Set(["ridge", "lightgbm", "xgboost", "catboost", "neural_network", "past_network"]);
const periodWords = (every, n = 2) => (every === "number" ? (n === 1 ? "step" : "steps") : /^\d/.test(every) ? `periods of ${every}` : n === 1 ? every : `${every}s`);
/** What one place on the time axis stands for. */
const eachIs = (every) => (every === "number" ? "" : /^\d/.test(every) ? `Periods of ${every}` : `One ${every} each`);
const KNOWN = { ahead: "Known in advance", until_now: "Known only afterwards", fixed: "Never changing in a series" };
/** Which columns a forecast may use, in a sentence for each way. */
const knownWords = (known, events = 0) => [...Object.entries(KNOWN).map(([use, words]) => [words, Object.keys(known).filter((c) => known[c] === use)]).filter(([, names]) => names.length).map(([words, names]) => `${words}: ${names.join(", ")}.`), events > 0 && `${plural(events, "date")} of holidays and events.`].filter(Boolean).join(" ") + (Object.keys(known).length || events ? " " : "");
const wholeOrNull = (box) => (box.value.trim() === "" ? null : Number(box.value));
export const periodChoices = (app) => [["", "Find it from the dates"], ...Object.keys(app.info.periods).map((p) => [p, p === "number" ? "one step (whole numbers)" : onePeriod(p)])];
/** The first line of that list: what the dates say, once it is known. */
const sayFound = (every, found) => (every.options[0].textContent = found ? `${onePeriod(found)}, found from the dates` : "Find it from the dates");

// ---- windows, also used on the Data page

export function forecastSplitForm(app, name, info, done) {
  const by = Object.fromEntries(Object.entries(info.roles).map(([c, r]) => [r, c])), old = app.view.split?.table === name ? app.view.split.settings : {};
  if (!by.time) return h("p", null, "A forecast needs a date. Set the column with the date to Time on the ", h("a", { href: app.address("data", { table: name }) }, "Data page"), ".");
  const horizon = input(old.horizon ?? "", { type: "number", min: 1 }), every = select(periodChoices(app), old.every ?? ""), combine = select(COMBINE, old.combine ?? ""), gaps = select(GAPS, old.gaps ?? "missing");
  const folds = input("", { type: "number", min: 2, max: 50 }), season = input("", { inputmode: "numeric" }), test = checkbox(true);
  const near = h("span"), length = h("span"), others = [];
  const step = input("", { type: "number", min: 1 }), delay = input(old.delay ?? 0, { type: "number", min: 0 }), level = select([0.5, 0.6, 0.7, 0.8, 0.9, 0.95].map((l) => [l, `${pct(l, 0)} of the values`]), old.level ?? 0.8);
  const kept = old.events ?? { days: [], before: 0, after: 0 }, events = h("textarea", { rows: 4, placeholder: "2024-12-25 Christmas", value: kept.days.map((d) => d.join(" ")).join("\n") });
  const around = ["before", "after"].map((side) => input(kept[side], { type: "number", min: 0, max: 30 }));
  // Only columns above the series can be added up by: not the target, the date or the series itself.
  const above = [...Object.keys(info.types), ...info.derived].filter((c) => ![by.target, by.time, by.group].includes(c)), totals = by.group && above.length > 0 && columnPicker("Also show totals by", above, (old.levels ?? []).filter((c) => above.includes(c)), { hint: "Such as the region of each shop. The parts are forecast and added up, and each total gets a range of its own. The total of all series comes along." });
  // Every number of periods says what it is in real time.
  let one = null, turn = 0;
  const covers = (n) => `${plural(n, "period")} = ${realTime(n, one.every)}`, whole = (text, least) => /^\d+$/.test(text.trim()) && Number(text) >= least && Number.isSafeInteger(Number(text) * 1e6);
  const tell = () => {
    const typed = horizon.value.trim(), n = !one ? null : typed === "" ? one.usual : whole(typed, 1) ? Number(typed) : null;
    near.replaceChildren(...(n == null ? ["How far ahead you need to know. Empty: a usual length for these dates."] : [h("b", null, covers(n)), ` ahead${typed ? "" : ", a usual length for these dates"}.${test.checked ? ` The locked test is the last ${realTime(n, one.every)}.` : ""}`]));
    for (const [box, node] of others) {
      const parts = box.value.split(",");
      node.textContent = one && parts.every((p) => whole(p, 1)) ? ` ${parts.map((p) => covers(Number(p))).join(", ")}.` : "";
    }
  };
  const ask = async () => {
    const mine = ++turn, look = (every) => app.act("find_period", { table: name, every, combine: combine.value || null, gaps: gaps.value });
    try {
      const got = await look(every.value || null);
      if (mine !== turn) return;
      one = got;
      if (!every.value) sayFound(every, got.every);
      length.textContent = "Every number of periods here counts this length.";
    } catch (error) {
      if (mine !== turn) return;
      one = null;
      length.textContent = error.message;
    }
    tell();
  };
  const inReal = (box, words) => {
    const node = h("span");
    others.push([box, node]);
    return h("span", null, words, node);
  };
  const again = () => { ask(); };
  for (const list of [every, combine, gaps]) list.addEventListener("change", again);
  const node = form("Set aside", async (say) => {
    const made = await app.run("split", { table: name, horizon: wholeOrNull(horizon), every: every.value || null, combine: combine.value || null, gaps: gaps.value, folds: wholeOrNull(folds), season: season.value.trim() || null, step: wholeOrNull(step), delay: Number(delay.value || 0), level: Number(level.value) === 0.8 ? null : Number(level.value), events: events.value.trim() || null, before_events: Number(around[0].value || 0), after_events: Number(around[1].value || 0), levels: totals ? totals.chosen : [], test_size: test.checked ? 0.2 : 0, move_fills: info.fills_ahead.length > 0 }, "Set the last periods aside", { say });
    if (made) done();
  }, fillsNote(name, info, true), field("Periods to forecast", horizon, near), field("One period is", every, length), field("Several rows in one period", combine, by.group ? `Per "${by.group}".` : "To forecast several series, give the column that names them the use Group."), field("Periods without rows are", gaps),
  h("small", null, knownWords(Object.fromEntries(Object.entries(info.roles).filter(([, r]) => KNOWN[r])), kept.days.length) || "No other column is used. ", h("a", { href: app.address("data", { table: name, choose: "inputs" }) }, "Say which columns you know in advance")),
  fold("Holidays and events", field("One per line, with the date first", events, "Past ones, so that the model learns what they do, and those to come. Give a day the same name every year."), h("div", { class: "two" }, field("Days before each", around[0]), field("Days after each", around[1]))),
  totals && fold("Totals that add up", totals),
  fold("More", field("How late does your data arrive?", delay, inReal(delay, "Periods between the last known value and the first one you need. 0: at once.")), field("Starts to try from", folds, "From each one, a forecast as long as yours is compared with what happened. Empty: as many as fit, up to 10."), field("Periods between two starts", step, inReal(step, "Empty: a little more than the forecast is long, so that not every start is at the same hour or month.")), field("Periods in a season", season, inReal(season, "Empty: 12 for months, 7 for days, 24 and 168 for hours. 1 for none. Two seasons: 24, 168.")), field("The range holds", level, "A high share needs many starts or series."), tick("Lock the last periods as a test", test)),
  h("small", null, "Every forecast knows only what came before its start."));
  node.addEventListener("input", tell);
  tell();
  length.textContent = "Reading the dates…";
  ask();
  return node;
}

// ---- training

const WORDS = { cpu: "CPU", auto: "GPU for large tables, else CPU", cuda: "GPU", ...TRAINING_CHOICE, ...GOAL };
const WHY = {
  baseline: "The same day last week, or month last year.", last_value: "Tomorrow is like today.", season_average: "The usual value for this day or hour. Often hard to beat.", ets: "Follows level, trend and season. A good first model.",
  arima: "Learns how each value follows from the last ones, and what a holiday or a price adds, in words.", average: "Two or three kinds, each with the same share. Often steadier than one alone.",
  related: "For 2 to 10 series that move together, each learned from the past of all.", ridge: "A straight line through earlier values.", lightgbm: "For long histories or many series.", catboost: "As LightGBM, and often slower.", neural_network: "For many series. Tends to beat trees when the history is long.", pretrained: "Learned from made-up series before it saw yours, so nothing is trained. Good for short histories.", past_network: "Reads the past of a series in order and gives all periods at once. For hundreds of series or long ones. Slower than the others.", custom_network: "You put the layers together, or begin with a ready-made one.",
};

/** The pretrained model lies on this computer, or is fetched after a yes. One copy serves all projects. */
function pretrainedPart() {
  const part = h("div", { class: "form" }), say = (...nodes) => part.replaceChildren(...nodes.filter(Boolean));
  const licence = async () => {
    const { text } = await get("pretrained/licence");
    dialog("Licence of the pretrained model", h("pre", { tabindex: 0, "aria-label": "Licence" }, text), [() => button("Copy", () => copyText(text)), closer()]);
  };
  const show = async () => {
    const [one] = await get("pretrained");
    if (one.here) return say(h("small", null, `${one.label} is on this computer (${size(one.bytes)}). It works without the internet, and learns nothing from your data.`), h("div", { class: "row" }, button("Read the licence", licence), button("Remove it…", () => dialog("Remove the pretrained model?", h("p", null, "Registered versions and exports keep their copy. Runs that use it need it again."), [closer("Keep it"), (close) => button("Remove", async () => { await del(`pretrained/${one.name}`); close(); await show(); }, "main")]))));
    const got = async (work) => {
      const told = h("p", { role: "status" }, "Starting…"), clock = setInterval(async () => {
        const { received } = (await get("pretrained").catch(() => [{}]))[0];
        if (received != null) told.textContent = `${size(received)} of ${size(one.bytes)}`;
      }, 700);
      say(told);
      try {
        await work();
        toast("The pretrained model is ready.");
      } catch (error) {
        await show();
        return part.prepend(notice("bad", error.message));
      } finally {
        clearInterval(clock);
      }
      await show();
    };
    const file = h("input", { type: "file", hidden: true, accept: ".safetensors", onchange: (e) => { const [chosen] = e.target.files; if (chosen) got(() => put(`pretrained/${one.name}/file`, chosen)); } });
    say(notice("warn", one.question), h("div", { class: "row" }, button("Download", () => got(() => post(`pretrained/${one.name}`, { yes: true })), "main"), button("Read the licence", licence), button("I have the file…", () => file.click()), file));
  };
  show().catch((error) => say(notice("bad", error.message)));
  return part;
}

/** `advised`: what the training of `old` speaks for. The form then begins with that change. */
export function forecastTrainForm(app, now, run, advised) {
  const old = advised ? { ...run, spec: { ...run.spec, params: { ...run.spec.params, ...advised.change } } } : run;
  const all = app.info.forecasters, spec = old?.spec, holder = h("div", { class: "form" });
  let boxes = {};
  const metric = chooseBy(app, app.info.metrics.forecasting, app.query.choose ?? old?.metric ?? "mae", { model: () => ({
    can: (aim) => Boolean(boxes.objective) && ["absolute", "quantile"].includes(aim.objective), has: (aim) => Object.entries(aim).every(([p, v]) => boxes[p]?.value === String(v)),
    use: (aim) => { for (const [p, v] of Object.entries(aim)) { boxes[p].value = v; boxes[p].dispatchEvent(new Event("change", { bubbles: true })); } },
  }) });
  const name = input("", { maxlength: 80 }), seed = input(spec?.seed ?? 42, { type: "number" }), log = checkbox(spec?.log_target);
  const words = { ...SETTINGS, trend: "Trend", season: "Season", lags: "Past values to use (0: automatic)", orders: "Orders (auto, or six numbers such as 1,1,1,0,1,1)", seasons: "Seasons to average", periods: "Periods in that season (0: as in the split)", objective: "What to aim for", quantile: "Level (0.9: 9 in 10 stay below)" };
  let read = () => ({}), recount = () => {};
  const [few, of] = now.settings.rare ?? [0, 1], zeros = h("div"), warnZeros = () => zeros.replaceChildren(...(few > of / 2 && ["mae", "wape", "mase", "smape"].includes(metric.value) ? [notice("warn", `${of > 1 ? "Most series are 0 in more than half of their periods" : "More than half of the values are 0"}. By ${metricName(metric.value)}, a forecast of 0 would win. Choose by RMSE, or give your costs.`)] : []));
  metric.node.addEventListener("change", warnZeros);
  warnZeros();
  const { settings } = now, leaves = h("small", { role: "status" }), fetched = h("div", { hidden: true });
  /** What the models leave out, and how long they take where that is long. */
  const says = (keys) => {
    fetched.hidden = !keys.includes("pretrained");
    if (!fetched.hidden && !fetched.firstChild) fetched.append(pretrainedPart());
    const reads = new Set(keys.flatMap((k) => (k === "related" && settings.group ? [] : all[k].reads))), cannot = Object.keys(settings.known ?? {}).filter((c) => !reads.has(settings.known[c]));
    if (settings.events && !reads.size) cannot.push("holidays and events");
    const minutes = (of * (settings.folds + 1) * 0.25) / 60, whole = Math.min(1, now.rows.dev / 100_000) * (settings.folds + 1) * 2.2;
    leaves.textContent = [cannot.length && `This model does not use ${cannot.join(", ")}. Ridge, boosted trees and networks do.`, keys.includes("pretrained") && of > 1000 && `The pretrained model takes about ${num((of * (settings.folds + 1) * 0.026) / 60, 2)} minutes for ${num(of)} series.`, keys.includes("arima") && of > 200 && `ARIMA learns each of the ${num(of)} series alone, at every start. That can take about ${num(minutes, 2)} minutes.`, keys.includes("past_network") && (whole > 1 ? `The network learns anew at every start. That can take about ${num(whole, 2)} minutes, several times that for a search.` : "The network learns anew at every start. That takes about a minute.")].filter(Boolean).join(" ");
  };
  /** The boxes for the settings of one model: [name, box, whether it holds words]. */
  const settingsOf = (key, front = "") => {
    const choices = all[key].choices ?? {}, old = front ? spec?.model === "average" : key === spec?.model;
    return Object.entries(all[key].params).map(([p, standard]) => {
      const value = (old ? spec.params[front + p] : null) ?? standard;
      return [p, choices[p] ? select(choices[p].map((c) => [c, WORDS[c] ?? c]), value) : p === "orders" ? input(value) : typeof standard === "string" ? select(AUTO, value) : input(value), typeof standard === "string"];
    });
  };
  const average = () => {
    boxes = {};
    metric.say();
    const kinds = Object.keys(all).filter((k) => !["average", "custom_network"].includes(k)), chosen = spec?.model === "average" ? spec.params.models : all.average.params.models;
    const mix = checks("Models to average", kinds.map((k) => [k, all[k].label]), chosen, "Two or three. One that is worse than the simple guess is left out.");
    const members = kinds.filter((k) => Object.keys(all[k].params).length).map((k) => {
      const rows = settingsOf(k, `${k}.`);
      return { key: k, rows, box: fold(`Settings: ${all[k].label}`, inTwo(Object.fromEntries(rows.map(([p, box]) => [p, field(words[p] ?? p, box)])))) };
    });
    const update = () => {
      members.forEach((m) => (m.box.hidden = !mix.chosen.includes(m.key)));
      says(mix.chosen);
    };
    mix.addEventListener("change", update);
    update();
    read = () => {
      if (mix.chosen.length < 2 || mix.chosen.length > 3) throw new Error("Choose two or three models to average.");
      const params = { models: mix.chosen };
      for (const m of members) if (mix.chosen.includes(m.key)) for (const [p, box, inWords] of m.rows) {
        if (!inWords && (box.value.trim() === "" || Number.isNaN(Number(box.value)))) throw Object.assign(new Error(`"${box.value}" is not a number.`), { control: box });
        params[`${m.key}.${p}`] = inWords ? box.value : Number(box.value);
      }
      return { params, grid: null };
    };
    holder.replaceChildren(mix, ...members.map((m) => m.box));
  };
  /** A drawn network: which one, and the settings of its training. The goal can stand above the one in the drawing. */
  const drawn = () => {
    const rows = settingsOf("custom_network").filter(([p]) => p !== "network"), goal = ["objective", "quantile", "extreme_from"], aims = {};
    boxes = Object.fromEntries(rows);
    const fields = Object.fromEntries(rows.map(([p, box]) => [p, field(words[p] ?? p, box, h("span", { class: "mono" }, p))]));
    for (const p of goal) {
      aims[p] = fields[p];
      delete fields[p];
    }
    const tidy = () => {
      fields.momentum.hidden = boxes.optimizer.value !== "sgd";
      fields.second_memory.hidden = boxes.optimizer.value === "sgd";
      aims.quantile.hidden = boxes.objective.value !== "quantile";
      aims.extreme_from.hidden = boxes.objective.value !== "huber";
    };
    for (const p of ["optimizer", "objective"]) boxes[p].addEventListener("change", tidy);
    tidy();
    const add = (params, grid) => {
      for (const [p, box, inWords] of rows) {
        const values = inWords ? [box.value] : box.value.split(",").map((v) => (v.trim() === "" ? NaN : Number(v)));
        if (values.some((v) => Number.isNaN(v))) throw Object.assign(new Error(`"${box.value}" is not a number.`), { control: box });
        if (values.length > 1) grid[p] = values;
        else params[p] = values[0];
      }
    };
    const own = { fields, tidy, boxes, add, goals: h("div", { class: "form" }, Object.values(aims)), nodes: [h("div", { class: "two" }, Object.values(fields))] };
    const part = networkPart(app, { own, tip: h("small", null, "Several values, such as 0.03, 0.1, try every combination."), stops: "", old, wanted: app.query.network, task: "forecasting", changed: () => recount(), solve: () => {}, now: () => ({ log_target: log.checked }), compares: false });
    says(["custom_network"]);
    metric.say();
    read = part.read;
    holder.replaceChildren(part.node);
  };
  const show = (key) => {
    leaves.textContent = "";
    fetched.hidden = true;
    queueMicrotask(() => recount());
    if (key === "auto") {
      boxes = {};
      metric.say();
      const part = searchForm(app, { task: "forecasting", model: key, rows: now.rows.dev, kinds: Object.entries(all).map(([k, m]) => [k, m.label]), names: SETTINGS, saved: {} });
      read = () => {
        const { fixed, ...search } = part.read();
        return { params: fixed, search };
      };
      holder.replaceChildren(part.node);
      return;
    }
    if (key === "average") return average();
    if (key === "custom_network") return drawn();
    const rows = settingsOf(key);
    says([key]);
    read = () => {
      const params = {}, grid = {};
      for (const [p, box, words_] of rows) {
        const values = p === "orders" ? [box.value.trim() || "auto"] : box.value.split(",").map((v) => (words_ ? v : v.trim() === "" ? NaN : Number(v)));
        if (values.some((v) => Number.isNaN(v))) throw new Error(`"${box.value}" is not a number.`);
        if (values.length > 1) grid[p] = values;
        else params[p] = values[0];
      }
      return { params, grid: Object.keys(grid).length ? grid : null };
    };
    boxes = Object.fromEntries(rows);
    const fields = Object.fromEntries(rows.map(([p, box]) => [p, field(words[p] ?? p, box, SETTINGS[p] && h("span", { class: "mono" }, p))])), aim = boxes.objective;
    const level = () => { if (aim) fields.quantile.hidden = aim.value !== "quantile"; };
    aim?.addEventListener("change", level);
    level();
    metric.say();
    const several = LEARNERS.has(key) && h("small", null, "Several values, such as 0.03, 0.1, try every combination."), own = rows.length ? [...inTwo(fields), several].filter(Boolean) : [];
    const absent = key === "past_network" ? app.info.networks.missing : all[key].missing;
    if (absent) own.unshift(notice("warn", absent));
    if (!app.info.search.spaces.forecasting[key] || !LEARNERS.has(key)) return holder.replaceChildren(...own);
    const part = searchForm(app, { task: "forecasting", model: key, boxes: fields, names: words, saved: { params: () => plain().params, apply: (params) => fill(boxes, params) } }), spot = h("div", { hidden: true }), plain = read;
    const ordinary = () => {
      for (const one of Object.values(fields)) one.hidden = false;
      level();
    };
    ordinary();
    const way = select([["own", "Use the values below"], ["search", "Search for good ones"]], "own", () => {
      spot.hidden = way.value === "own";
      spot.replaceChildren(...(spot.hidden ? [] : [part.node]));
      several.hidden = way.value !== "own";
      if (way.value === "search") part.show();
      else ordinary();
      recount();
    });
    read = () => {
      const asked = plain();
      if (way.value === "own") return asked;
      const search = part.read(), space = { ...asked.grid, ...search.space };
      for (const p of Object.keys(space)) delete asked.params[p];
      return { params: asked.params, search: { ...search, space } };
    };
    holder.replaceChildren(field("Settings", way), spot, ...own);
  };
  const first = app.query.network ? "custom_network" : all[spec?.model] ? spec.model : "ets", model = choice("Model", withAuto(Object.entries(all).map((m) => modelPick(m, WHY))), first, show);
  show(first);
  const parts = [h("h2", null, "New forecast"), old && h("small", null, old.stopped ? "The best settings from before the tuning was stopped." : `Settings copied from run ${old.id}${advised ? `, with ${insteadOf(app, advised, old.network.graph)}` : ""}.`, goesOn(app, old)), h("p", null, h("small", null, `${realTime(settings.horizon, settings.every)} ahead, tried from ${settings.folds} starts. One period is ${onePeriod(settings.every)}.`)),
    now.warnings.length > 0 && notice("warn", "Good to know:", list(now.warnings)),
    form("Train", async (say) => {
      const run = await app.run("train", { model: model.value, ...read(), ...(advised && model.value === old.model ? { advice_from: old.id } : {}), metric: metric.value, label: name.value.trim(), seed: Number(seed.value), log_target: log.checked }, model.value === "auto" ? name.value.trim() || "Find the best model" : `Train ${name.value.trim() || all[model.value].label}`, { say, at: app.address("model"), words: trained });
      if (run) app.go("model", { run: run.id, reuse: 1 }, trained(run));
    }, model.node, leaves, fetched, holder, metric.node, zeros, tick("Work with the logarithm (when swings grow with the level)", log), h("small", null, "Forecasts then stand for the middle, so sums over many periods come out a little low."), fold("More", field("Name of this run", name), field("Seed", seed)))];
  recount = countFits(parts.at(-1), settings.folds, () => read().grid ?? {}, () => read().search?.trials);
  return parts;
}

// ---- one run

export const T = (key, label, more = {}) => ({ key, label, num: true, ...more });
/** Places on one time axis for rows that have a `time`. */
export function axis(...parts) {
  const all = parts.flat(), counted = all.every((p) => typeof p.time === "number"), times = [...new Set(all.map((p) => String(p.time)))].sort((a, b) => (counted ? a - b : a < b ? -1 : 1));
  const place = new Map(times.map((t, i) => [t, i]));
  const days = times.map((t) => t.replace(/[ T]00:00:00.*$/, "").replace(/(:\d\d):00(\.0+)?$/, "$1")), months = days.every((t) => /^\d{4}-\d\d-01$/.test(t));
  return [months ? days.map((t) => t.slice(0, 7)) : days, (p) => place.get(String(p.time))];
}
/** A list has room for the largest series. Any other one can be typed. */
const seriesList = (r, change, first = []) => {
  const names = r.series && !r.names.includes(r.series) ? [r.series, ...r.names] : r.names, look = { width: "auto", "max-width": "100%" };
  const said = h("small", { class: "bad", role: "alert" }), parts = r.names.length - Math.min(r.totals ?? 0, 500);
  return [select([...first, ...names], r.series ?? "", (one) => change(one), { "aria-label": "Series", style: look }),
    r.series_total > parts && [input("", { "aria-label": "Another series", placeholder: "Type another one", style: look, oninput: () => said.replaceChildren(), onchange: async (e) => {
      const box = e.target, one = box.value.trim();
      e.stopPropagation();
      if (!one) return;
      try {
        await change(one, true); // `true`: a name that is wrong is said here, and the answer stays
      } catch (error) {
        said.replaceChildren(error.message);
        wrong(box, said);
      }
    } }), said, h("small", null, `The list has the ${num(parts)} largest of ${num(r.series_total)}.`)]].filter(Boolean);
};
export const picker = (r, change) => r.names.length > 1 && h("div", { class: "row" }, h("span", null, "Series"), seriesList(r, change));

export function forecastDetail(app, run, metric) {
  const { split_info: rows, explanation: why, curves } = run, { settings } = rows, mine = rows.evaluations.find((e) => e.run === run.id && e.scores), unit = periodWords(settings.every), real = (n) => realTime(n, settings.every);
  const keep = (title, text) => (extra) => app.keep({ title: `${title}, run ${run.id}`, table: run.table, run: run.id, text, notes: run.notes, scope: `Validation windows of split ${run.split.slice(0, 8)}`, method: `${run.label}, ${plural(run.folds.length, "window")}`, ...extra });
  const windows = h("div", { class: "form" });
  const draw = async (series) => windows.replaceChildren(...backtestChart(run, await app.act("backtest_view", { run_id: run.id, series }), draw, keep));
  draw(null).catch((error) => windows.replaceChildren(notice("bad", error.message)));
  const steps = curves.steps, last = steps.at(-1), parts = [], simple = simplest(run), Simple = simple[0].toUpperCase() + simple.slice(1), tried = run.tried;
  if (steps.length > 1) {
    const at = (key) => steps.map((p, i) => [i, p[key]]), title = "Error by how far ahead";
    parts.push([title, chart({ title, legend: legendOf([[run.label, "--c1"], [Simple, "--c2"]]), svg: timeline(title, { times: steps.map((p) => String(p.step)), lines: [{ name: Simple, tone: "--c2", points: at("baseline") }, { name: run.label, tone: "--c1", points: at("mae") }] }, { x: `${unit[0].toUpperCase()}${unit.slice(1)} ahead`, y: `Average error in ${run.spec.target}` }, { zero: true }),
      keep: keep(title, "Average error in all windows, per step ahead."), data: { columns: [T("step", "Ahead"), T("mae", "Average error"), T("baseline", Simple), T("held", "In the range", { render: (r) => pct(r.held, 0) }), T("rows", "Values")], rows: steps }, note: "Forecasts usually get worse further ahead. Where the lines meet, the model adds nothing." })]);
  }
  if (why.permutation.length) {
    const title = "What it relies on";
    parts.push([title, chart({ title, keep: keep(title, "How much the error grows when this information is shuffled."), svg: bars(title, why.permutation.map((p) => ({ label: p.feature, value: p.importance, tip: `${num(p.importance, 3)} ± ${num(p.sd, 2)}` })), { format: (v) => num(v, 3) }),
      data: { columns: [{ key: "feature", label: "Information" }, T("importance", "Importance"), T("sd", "±")], rows: why.permutation }, note: "How much the error grows, in units of the usual change, when this information is shuffled. Measured on the last window." })]);
  }
  if (run.spec.model === "pretrained") parts.push(["What it relies on", h("p", null, "It learned nothing from your data. It only reads the past of each series and the columns you gave, so there is no importance to measure.")]);
  if (run.learning && !run.network) {
    const [title, what] = learningPart(run.learning, keep);
    parts.push([title, chart({ title, ...what })]);
  }
  if (why.forms) {
    const fades = { steady: "goes on", fading: "fading out", no: "none", "too short": "too short to tell" };
    parts.push([why.orders ? "What smoothing found" : "What it found", [table([{ key: "series", label: "Series" }, { key: "trend", label: "Trend", render: (f) => fades[f.trend] }, { key: "season", label: "Season" }, T("level", "Weight of the newest value", { render: (f) => num(f.level, 2) })], why.forms.slice(0, 50), { label: "Form per series" }), h("p", null, h("small", null, "Chosen for each series with the corrected AIC. A high weight means that the forecast follows the latest values closely."))]]);
  }
  if (why.effects?.length) {
    const first = why.effects[0].series, one = why.effects.filter((e) => e.series === first), several = why.effects.some((e) => e.series !== first), named = settings.group && first;
    parts.push([`What each column does${several ? `, ${named}` : ""}`, [list(one.slice(0, 8).map((e) => e.said)), h("p", null, h("small", null, "In brackets the range that holds the true value in 95 of 100 cases, if the model is right. Other things may change at the same time, so this is no proof of a cause.")),
      (several || one.length > 8) && fold("All series and columns", table([settings.group && { key: "series", label: "Series" }, { key: "said", label: "Effect", wrap: true }].filter(Boolean), why.effects.slice(0, 200), { label: "Effects per series" }))].filter(Boolean)]);
  }
  if (why.related) {
    const { names, lags, changes, periods } = why.related;
    parts.push(["Forecast together", [h("p", null, `${names.join(", ")}: each from the last ${plural(lags, "value")} of all ${names.length}${changes ? ", learned from the changes between periods, because the levels drift" : ""}. Learned from ${realTime(periods, settings.every)}.`), h("p", null, h("small", null, `${settings.group ? "" : `Only ${run.spec.target} is scored. The columns are forecast along, because nobody knows them in advance. `}That one series helps to forecast another does not prove that it is the cause.`))]]);
  }
  if (why.orders) {
    const orders = (r) => (r.why ? `none: ${r.why}` : `(${r.orders.slice(0, 3).join(", ")})${r.season > 1 ? ` (${r.orders.slice(3).join(", ")}) every ${r.season}` : ""}${r.waves.length ? `, waves of ${r.waves.join(" and ")}` : ""}`);
    parts.push(["Orders of ARIMA", [table([{ key: "series", label: "Series" }, { key: "orders", label: "Orders", render: orders }, T("periods", "Periods learned from")], why.orders.slice(0, 50), { label: "Orders per series" }), h("p", null, h("small", null, "How many past values, differences and past errors are used, then the same for the season. On newer data the orders stay, and the weights are learned again."))]]);
  }
  if (curves.levels) {
    const title = "How good the totals are", of = (r) => (r.level == null ? `Each ${settings.group}` : r.level === "all" ? "All together" : `By ${r.level}`), tested = Object.fromEntries((mine?.levels ?? []).map((r) => [r.level, r]));
    parts.push([title, [chart({ title, keep: keep(title, "Error of the series and of their totals, as a share of the size."), svg: bars(title, curves.levels.filter((r) => r.wape != null).map((r) => ({ label: of(r), value: 100 * r.wape })), { format: (v) => `${num(v, 3)}%` }),
      data: { columns: [{ key: "level", label: "Level", render: of }, T("count", "How many"), T("wape", "Error", { render: (r) => pct(r.wape) }), T("held", "In the range", { render: (r) => pct(r.held, 0) }), ...(mine?.levels ? [T("test", "Error in the test", { render: (r) => pct(tested[r.level]?.wape) })] : [])], rows: curves.levels }, note: "Error as a share of the size. Totals are usually easier to forecast, because errors of the parts cancel out." }),
      fold("Every total", table([{ key: "series", label: "Total" }, T("wape", "Error", { sort: true, render: (r) => pct(r.wape) }), T("mae", metricName("mae"), { sort: true }), T("held", "In the range", { sort: true, render: (r) => pct(r.held, 0) })], curves.totals, { label: "Every total" }), curves.totals_total > curves.totals.length && h("small", null, `The ${curves.totals.length} largest of ${num(curves.totals_total)}.`))]]);
  }
  if (curves.series_total > 1) {
    const title = "Which series are hard", hard = curves.series.toSorted((a, b) => b.mase - a.mase);
    parts.push([title, chart({ title, tableFirst: hard.length > 25, keep: keep(title, "Average error per series, in units of its usual change."), svg: bars(title, hard.slice(0, 25).map((r) => ({ label: r.series, value: r.mase })), { format: (v) => num(v, 3) }), data: { columns: [{ key: "series", label: "Series", sort: true }, T("mase", metricName("mase"), { sort: true }), T("wape", metricName("wape"), { sort: true, render: (r) => pct(r.wape) }), T("mae", metricName("mae"), { sort: true }), T("rows", "Values")], rows: hard }, note: `Error divided by how much each series usually changes, so sizes can be compared. Below 1 means smaller than that.${curves.series_total > hard.length ? ` The ${hard.length} largest of ${num(curves.series_total)} series.` : ""}` })]);
  }
  return h("section", { "data-run": run.id },
    h("header", null, h("h2", null, `Run ${run.id}, ${run.label}`), h("div", { class: "tools" },
      !mine && rows.rows.test > 0 && button("Score test rows…", () => scoreTest(app, run, rows), testRowsNext(app, run) ? "main" : "", { "data-does": "test" }), button("Register…", () => register(app, run), "", { "data-does": "register" }),
      h("a", { href: app.address("deploy", { model: `run:${run.id}` }) }, "Forecast"),
      more(button("Export…", () => exportRun(app, run)), h("a", { href: app.address("model", { run: run.id, reuse: 1 }) }, "Reuse settings")))),
    worth(app, run),
    rowsGone(run),
    notesOf(run),
    !mine && run.open && notice("info", run.open),
    mine && h("div", { class: "form" }, testVerdict(mine), h("p", null, `Scored on the last ${realTime(settings.horizon, settings.every)}, ${when(mine.time)}${mine.by ? ` by ${mine.by}` : ""}.${mine.warning ? "" : " Expect about this for later periods, as long as things go on as before."}${mine.in_range != null ? ` ${pct(mine.in_range, 0)} of the values were inside the ${pct(curves.range_level, 0)} range.` : ""}`), mine.warning && notice("warn", mine.warning), run.open && notice("info", run.open),
      table([{ key: "m", label: "Score" }, T("test", "Test periods", { render: (r) => num(r.test) }), mine.simple && T("simple", `${Simple}, test periods`, { render: (r) => num(r.simple) }), T("validation", "Validation", { render: (r) => num(r.validation) })].filter(Boolean), Object.keys(mine.scores).map((m) => ({ m: metricName(m), test: mine.scores[m], simple: mine.simple?.[m], validation: mine.validation[m] })))),
    h("div", { class: "form" }, h("h3", null, "Forecast against what happened"), windows,
      run.totals && h("p", null, `Added up over all starts: forecast ${num(run.totals.forecast)}, really ${num(run.totals.real)}.${mine?.totals ? ` In the test: forecast ${num(mine.totals.forecast)}, really ${num(mine.totals.real)}.` : ""}`),
      h("p", null, curves.in_range != null && `${pct(curves.in_range, 0)} of the real values were inside the shaded range, which should hold ${pct(curves.range_level, 0)}. ${curves.range_right === false ? "Chance does not explain that, so do not rely on the range. " : curves.range_right === null ? "There are too few separate starts to say if the range is right. " : ""}`, curves.bias != null && Math.abs(curves.bias) > 0.1 * (last.mae ?? Infinity) ? `On average the forecast is ${num(Math.abs(curves.bias), 3)} too ${curves.bias > 0 ? "high" : "low"}. ` : "",
        curves.level?.share != null && run.spec.params.objective === "quantile" && `The forecast aims for the value that ${pct(run.spec.params.quantile, 0)} of the real ones stay below. In validation it was ${pct(curves.level.share, 0)}.`)),
    h("div", { class: "pair" }, parts.map(([title, what]) => h("div", { class: "form" }, h("h3", null, title), what))),
    run.network && h("div", { class: "pair" }, networkSection(app, run, keep), howItLearned(app, run, keep)),
    tried && fold(`Tried from ${tried.starts.length} starts`, table([{ key: "from", label: "First period" }, T("score", `${metricName(run.metric)}, this run`, { render: (r) => scoreText(run.metric, r.score) }), T("guess", Simple, { render: (r) => scoreText(run.metric, r.guess) })], tried.starts, { label: "Scores per start" })),
    run.guess && run.guess.all.length > 1 && fold("Simple guesses", table([{ key: "label", label: "Guess" }, T("score", metricName(run.metric), { render: (r) => (r.score == null ? "" : scoreText(run.metric, r.score)) })], run.guess.all, { label: "Simple guesses", picked: (r) => r.label === run.guess.label }), run.guess.too_short_for.length > 0 && h("small", null, `The history before the first start is too short for: ${run.guess.too_short_for.join(", ")}.`)),
    allScores(run, Simple),
    why.gain && fold("Every past value and calendar column", table([{ key: "feature", label: "Column" }, T("share", "Share of the gain", { sort: true, render: (g) => pct(g.share) })], why.gain)),
    why.coefficients && fold("Coefficients", table([{ key: "term", label: "Term" }, T("coefficient", "Coefficient", { sort: true })], why.coefficients)),
    searchFound(app, run, keep),
    run.trials.length > 1 && !run.tuning && fold(`${run.trials.length} settings tried`, (({ node, column }) => [node, table([column, ...Object.keys(run.trials[0].params).map((key) => ({ key, num: true, sort: true, render: (t) => String(t[key]) })), T("mean", metricName(run.metric), { sort: true }), T("sd", "±")], run.trials.map((t) => ({ ...t.params, ...t })), { picked: (t) => t.trial === run.best_trial })])(trialChoice(app, run))),
    fold("Settings, time and memory", facts([["Table", run.table], ["Date", settings.time], settings.group && ["Series", settings.group], settings.levels && ["Totals by", settings.levels.join(", ")], ["One period", onePeriod(settings.every)], ["Windows", `${settings.folds} of ${real(settings.horizon)}, ${real(settings.step ?? settings.horizon)} apart`], ["Season", settings.season > 1 ? [settings.season, settings.second_season].filter(Boolean).map(real).join(" and ") : "none"], (settings.known || settings.events) && ["Other columns", knownWords(settings.known ?? {}, settings.events?.days.length)], settings.delay > 0 && ["Data arrives late by", real(settings.delay)], ["Rows in one period", settings.combine ?? "one"], ["Periods without rows", settings.gaps], ["Trained", when(run.created)], ["Device", `${run.device.actual}${run.device.reason ? ` (${run.device.reason})` : ""}`], ["Time and memory", `${num(run.seconds)} s, ${num(run.peak_memory_mb)} MB`]]), h("pre", null, JSON.stringify({ params: run.spec.params, log: run.spec.log_target }, null, 1))));
}

function backtestChart(run, r, draw, keep) {
  const title = `${r.target}${r.names.length ? `, ${r.series}` : ""}: forecast against what happened`, parts = [...r.windows.map((w) => [`window ${w.window}`, w.points]), ...(r.test ? [["test", r.test]] : [])];
  const [times, at] = axis(r.history, ...parts.map(([, points]) => points));
  const real = [...r.history.map((p) => [at(p), p.value]), ...(r.test ?? []).map((p) => [at(p), p.actual])];
  const ranged = parts.some(([, points]) => points.some((p) => p.low != null));
  const svg = timeline(title, { times, lines: [{ name: "really", tone: "--ink", points: real }, ...parts.map(([, points]) => ({ name: "forecast", tone: "--c1", points: points.map((p) => [at(p), p.predicted]) }))], bands: parts.map(([, points]) => ({ points: points.map((p) => [at(p), p.low, p.high]) })), marks: parts.map(([name, points]) => [at(points[0]), name === "test" ? "test" : ""]) }, { x: eachIs(r.every), y: r.target });
  const rows = parts.flatMap(([window, points]) => points.map((p) => ({ window, ...p })));
  return [picker(r, draw), chart({ title, svg, legend: legendOf([["What happened", "--ink"], [ranged ? `Forecast, with the range for ${pct(r.level, 0)} of the values` : "Forecast", "--c1"]]), keep: keep(title, "Each window was forecast only from what came before it."),
    data: { columns: [{ key: "window", label: "Window" }, { key: "time", label: "Period" }, T("predicted", "Forecast"), ...(ranged ? [T("low", "Low"), T("high", "High")] : []), T("actual", "Really")], rows }, note: "At each dashed line a forecast starts that only knew what came before." })].filter(Boolean);
}

// ---- Deploy: the next periods, and whether the accuracy held

/** The picture and the numbers of a forecast, made of its answer: on Deploy, and in the report. */
export function futureFigure(r, plan = null) {
  const title = `Forecast of ${r.target}${r.names.length ? `, ${r.series}` : ""}`, ranged = r.forecast.some((p) => p.low != null);
  const [times, at] = axis(r.history, r.not_shown, r.forecast), end = r.history.findLast((p) => p.value != null);
  // The forecast starts at the last known value, so the eye can follow the line.
  const joined = end && at(end) === at(r.forecast[0]) - 1 ? [[at(end), end.value]] : [];
  const other = r.other?.map((v, i) => [at(r.forecast[i]), v]);
  const said = Object.entries(plan ?? {}).map(([c, v]) => `${c} = ${v || "blank"}`).join(", ");
  const svg = timeline(title, { times, lines: [...(other ? [{ name: `with ${said}`, tone: "--c2", points: other }] : []), { name: "forecast", tone: "--c1", points: [...joined, ...r.forecast.map((p) => [at(p), p.predicted])] }, { name: "known", tone: "--ink", points: r.history.map((p) => [at(p), p.value]) }], bands: [{ points: [...(ranged ? joined : []).map(([i, v]) => [i, v, v]), ...r.forecast.map((p) => [at(p), p.low, p.high])] }] }, { x: eachIs(r.every), y: r.target });
  const columns = [{ key: "time", label: "Period" }, T("predicted", "Forecast"), ...(ranged ? [T("low", "Low"), T("high", "High")] : []), ...(other ? [T("other", `With ${said}`)] : [])];
  return { title, said, svg, legend: legendOf([["Known", "--ink"], [ranged ? `Forecast, with the range for ${pct(r.level, 0)} of the values` : "Forecast", "--c1"], ...(other ? [[`With ${said}`, "--c2"]] : [])]), data: { columns, rows: r.forecast.map((p, i) => (other ? { ...p, other: r.other[i] } : p)) }, note: ranged && `About ${pct(r.level, 0)} of the real values should fall in the shaded range, if the future behaves like the past.` };
}

/** `about` is {run} or {model}; `source` a table of the project. */
export async function futureChart(app, about, source, series = null, holder = h("div", { class: "form" }), plan = null) {
  const r = await app.act("forecast_view", { source, ...about, series, plan }), { title, said, ...figure } = futureFigure(r, plan);
  const first = r.forecast[0];
  const text = r.forecast.length === 1 ? `${axis([first])[0][0]}: ${num(first.predicted)}${first.low == null ? "" : `, with a range from ${num(first.low)} to ${num(first.high)}`}.` : `The next ${realTime(r.forecast.length, r.every)}.`;
  // What was found out about the model when it was trained goes along when the forecast is kept.
  const [name, version] = (about.model ?? "").split("@"), versions = app.view.models.find((m) => m.name === name)?.versions ?? [];
  const known = app.view.runs.find((one) => one.id === (about.run ?? versions.find((v) => (Number(version) ? v.version === Number(version) : v.production))?.run))?.notes ?? [];
  const sum = (values) => values.reduce((a, b) => a + (b ?? 0), 0);
  holder.replaceChildren(...[picker(r, (one) => futureChart(app, about, source, one, holder, plan)), r.notes.length > 0 && notice("warn", "Read before you use it:", list(r.notes)),
    chart({ title, ...figure, keep: (extra) => app.keep({ from: r, title, table: source, text, notes: [...new Set([...known, ...r.notes])], method: `Forecast by ${about.model ?? `run ${about.run}`}`, ...extra }) }),
    r.other && h("p", null, `With ${said} the forecast adds up to ${num(sum(r.other))}, and with your plan to ${num(sum(r.forecast.map((p) => p.predicted)))}.`),
    Object.keys(r.ahead).length > 0 && planForm(r, plan, (next) => futureChart(app, about, source, series ?? r.series, holder, next))].filter(Boolean));
  return holder;
}

/** Another value for the columns that are known in advance, to see both forecasts side by side. */
function planForm(r, plan, redraw) {
  const boxes = Object.entries(r.ahead).map(([c, values]) => [c, input(plan?.[c] ?? "", { placeholder: [...new Set(values)].slice(0, 3).map((v) => (v === "" ? "blank" : v)).join(", ") })]);
  return fold("Try another plan", form("Compare", async () => {
    const next = Object.fromEntries(boxes.filter(([, box]) => box.value.trim() !== "").map(([c, box]) => [c, box.value.trim()]));
    if (!Object.keys(next).length) throw new Error("Give at least one column another value.");
    await redraw(next);
  }, boxes.map(([c, box]) => field(c, box, "For all periods to forecast. Empty: as planned.")), h("small", null, "This shows what usually goes together. It does not prove that the plan is the cause.")), plan && button("Back to your plan", () => redraw(null), "text"));
}

export function accuracyResult(app, r, model, source) {
  const title = `Accuracy of ${model} on ${source}`, tone = { warning: "warn", alert: "bad" }[r.status];
  const said = { ok: "The forecast is as accurate as in validation.", warning: "The forecast is less accurate than in validation.", alert: "The forecast is much less accurate than in validation. Train again on newer rows." }[r.status];
  const rows = [{ what: `${r.from} to ${r.to}`, error: r.scores.mase }, { what: "Validation, average window", error: r.usual }, { what: "Validation, worst window", error: r.worst }];
  const columns = [{ key: "what", label: "Periods" }, T("error", metricName("mase"))], scope = `The last periods of ${source}, forecast from the rows before them`;
  return section(title, null, h("p", { class: `lead ${tone ?? ""}` }, said),
    r.notes.length > 0 && notice("warn", r.notes.join(" ")), chart({ title, keep: (picked) => app.keep({ from: r, title, table: source, text: said, scope, ...picked }), svg: bars(title, rows.map((x) => ({ label: x.what, value: x.error }))), data: { columns, rows }, note: "Error divided by the usual change of each series." }),
    r.in_range != null && h("p", null, `${pct(r.in_range, 0)} of the real values were inside the ${pct(r.range_level, 0)} range.`),
    r.series.length > 1 && fold("Per series", table([{ key: "series", label: "Series" }, T("mase", metricName("mase"), { sort: true })], r.series)));
}

// ---- Explore: trend, season and autocorrelation

export function trendForm({ app, name, columns, holder }) {
  const info = app.view.tables[name], role = (r) => Object.keys(info.roles).find((c) => info.roles[c] === r);
  const dates = [...new Set([role("time"), ...columns.dates, ...Object.keys(info.types).filter((c) => isType(info.types[c], "whole"))].filter(Boolean))];
  if (!dates.length || !columns.numbers.length) return h("p", null, "This needs a column with dates and a column with numbers.");
  const target = role("target"), value = select(columns.numbers, columns.numbers.includes(target) ? target : columns.numbers.find((c) => c !== dates[0])), time = select(dates, dates[0]), group = select([["", "All rows together"], ...columns.labels.filter((c) => c !== dates[0])], role("group") ?? "");
  const every = select(periodChoices(app), ""), combine = select([COMBINE[2], COMBINE[1], COMBINE[3]], (app.view.split?.table === name && app.view.split.settings.combine) || "mean"), gaps = select(GAPS, "missing"), where = input("", { class: "mono", placeholder: 'country == "NO"' });
  let latest = 0, series = null;
  const draw = async (typed = false, before = null) => {
    const mine = ++latest, late = setTimeout(() => mine === latest && aged(holder, "Working on the new answer. This is the one before it."), 400);
    let shown;
    try {
      const r = await app.act("time_pattern", { table: name, value: value.value, time: time.value, group: group.value || null, series: group.value ? series : null, every: every.value || null, combine: combine.value, gaps: gaps.value, where: where.value.trim() || null });
      if (mine === latest) sayFound(every, every.value ? null : r.every);
      shown = patternResult(app, name, r, (next, byHand) => {
        const was = series;
        series = next || null;
        return draw(byHand, was);
      }, (longer) => {
        every.value = longer;
        return draw();
      }, { group: group.value });
    } catch (error) {
      if (typed) {
        clearTimeout(late);
        if (mine !== latest) return;
        series = before;
        aged(holder);
        throw error;
      }
      shown = [notice("bad", error.message)];
    }
    clearTimeout(late);
    if (mine !== latest) return;
    aged(holder);
    holder.replaceChildren(...shown);
  };
  const change = (event) => {
    if (event.target === group) series = null;
    draw();
  };
  draw();
  return h("form", { class: "form", onchange: change, onsubmit: (e) => { e.preventDefault(); draw(); } }, field("Number", value), field("Over", time), field("Series", group, "Then choose one of them on the right."), field("One period is", every), field("Several rows in one period", combine, "Add up amounts, such as sales. Average levels, such as prices or positions."), fold("Options", field("Periods without rows are", gaps), field("Only rows where", where)));
}

/** Hours repeat with the day, and often with the week too. */
function weekChart(r, about, keep) {
  const title = `What the ${r.second.name} does to ${about}`, words = `It explains ${pct(r.second.strength, 0)} of what the trend and the ${r.season_name} leave open.`;
  return h("div", { class: "form" }, h("h3", null, title), chart({ title, keep: (extra) => keep(title)({ ...extra, text: `${r.sentence} ${words}` }), svg: bars(title, r.second.effects.map((e) => ({ label: e.place, value: e.effect })), { format: (v) => `${v > 0 ? "+" : ""}${num(v, 3)}` }), data: { columns: [{ key: "place", label: "Day" }, T("effect", "Above or below the trend")], rows: r.second.effects }, note: `Average distance from the trend. ${words}` }));
}

function patternResult(app, name, r, pick, lengthen, asked = {}) {
  const about = `${r.value}${r.series ? `, ${r.series}` : ""}`, [times, at] = axis(r.points), unit = periodWords(r.every);
  const keep = (title) => (extra) => app.keep({ from: r, title, table: name, text: r.sentence, scope: r.scope.note, method: "STL decomposition", ...extra });
  const points = (key) => r.points.map((p) => [at(p), p[key]]), over = { x: eachIs(r.every) || r.time };
  const main = `${about} over time`, season = `What the ${r.season_name || "season"} does to ${about}`, acf = `How ${about} goes with its own past`, rest = `What ${r.season_shown ? "trend and season do" : "the trend does"} not explain in ${about}`;
  const said = r.measure === r.value ? r.value : r.measure[0].toUpperCase() + r.measure.slice(1), trend = r.enough;
  const seasonWords = r.season_shown ? `The season explains ${pct(r.strength.season, 0)} of what the trend leaves open.` : "Differences of this size can come from chance.";
  const strong = r.autocorrelation.filter((a) => Math.abs(a.value) > r.chance_limit).length;
  return [
    section(main, r.names.length > 0 && seriesList(r, pick, [["", "All together"]]), h("p", { class: "lead" }, r.sentence), r.longer && h("p", null, button(`Use periods of ${/^\d/.test(r.longer) ? "" : "one "}${r.longer}`, () => lengthen(r.longer), "main")), r.notes.length > 0 && notice("warn", r.notes.join(" ")), trend && (!r.names.length || r.series) && h("p", null, h("a", { href: app.address("explore", { table: name, q: "rising", a: r.value, time: r.time, every: r.every, combine: r.combine, ...(r.series ? { group: asked.group, series: r.series } : {}) }) }, "Is this trend more than chance?")),
      chart({ title: main, legend: legendOf([[said, "--ink"], ...(trend ? [["Trend", "--c1"]] : [])]), svg: timeline(main, { times, lines: [{ name: r.measure, tone: "--ink", points: points("value") }, ...(trend ? [{ name: "trend", tone: "--c1", points: points("trend") }] : [])] }, { ...over, y: said }), keep: keep(main), data: { columns: [{ key: "time", label: r.time }, T("value", said), ...(trend ? [T("trend", "Trend"), r.season_shown && T("season", "Season"), T("rest", "Left over")].filter(Boolean) : [])], rows: trend ? r.points : r.points.filter((p) => p.value != null) }, note: `${r.scope.note[0].toUpperCase()}${r.scope.note.slice(1)}. ${num(r.periods)} ${unit}.` })),
    trend && h("div", { class: "pair" },
      r.effects.length > 0 && h("div", { class: "form" }, h("h3", null, r.season_shown ? season : "No season is shown to repeat"), (r.season_shown ? (one) => one : (one) => fold("Averages per part of the season", one))(chart({ title: season, tableFirst: false, keep: (extra) => keep(season)({ ...extra, text: `${r.sentence} ${seasonWords}` }), svg: r.effects.length > 24 ? timeline(season, { times: r.effects.map((e) => e.place), lines: [{ name: "effect", tone: "--c1", points: r.effects.map((e, i) => [i, e.effect]) }] }, { x: "", y: "Above or below the trend" }) : bars(season, r.effects.map((e) => ({ label: e.place, value: e.effect })), { format: (v) => `${v > 0 ? "+" : ""}${num(v, 3)}` }), data: { columns: [{ key: "place", label: "Part of the season" }, T("effect", "Above or below the trend")], rows: r.effects }, note: `Average distance from the trend. ${seasonWords}` }))),
      r.second && weekChart(r, about, keep),
      r.autocorrelation.length > 0 && h("div", { class: "form" }, h("h3", null, acf), chart({ title: acf, keep: keep(acf), svg: spikes(acf, r.autocorrelation.map((a) => ({ ...a, tip: `${a.lag} ${periodWords(r.every, a.lag)} apart\ncorrelation ${a.value.toFixed(2)}` })), r.chance_limit, { x: `${unit[0].toUpperCase()}${unit.slice(1)} apart`, y: "Correlation" }), data: { columns: [T("lag", "Apart"), T("value", "Correlation")], rows: r.autocorrelation }, note: `Autocorrelation. Bars inside the dashed lines can be chance. ${strong ? "Bars outside them mean that past values help to forecast." : "None is outside, so past values will hardly help to forecast."}` })),
      h("div", { class: "form" }, h("h3", null, rest), chart({ title: rest, keep: keep(rest), svg: timeline(rest, { times, lines: [{ name: "left over", tone: "--c1", points: points("rest") }] }, { ...over, y: "Left over" }, { zero: true }), data: { columns: [{ key: "time", label: r.time }, T("rest", "Left over")], rows: r.points }, note: "A single large spike is an unusual period worth a look." }))),
  ].filter(Boolean);
}
