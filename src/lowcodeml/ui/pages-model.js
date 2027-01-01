// Model: a new run on the left; every run ranked on the same rows, and the chosen one in detail, on the right.
import { button, checkbox, checks, choice, closer, copyTable, dialog, empty, facts, field, fold, forget, form, get, h, inTen, input, jumps, kept, list, modelPick, more, namesRows, notice, num, openPanel, pct, plural, problem, range, rowsGone, section, select, split, table, tell, tick, toast, url, when, isType } from "./core.js";
import { brief, columnPicker } from "./columns.js";
import { forecastDetail, forecastSplitForm, forecastTrainForm } from "./pages-forecast.js";
import { bars, chart, curve, heatmap, intervals, legendOf, line, lines, moments, padded, rangeMark, scatterPlot, shareMark, swarm } from "./charts.js";
import { excel } from "./chart-file.js";
import { thenNext } from "./keys.js";
import { handleField, limitPart, rareWords, shareOf } from "./limit.js";
import { fillsNote, inputsOf, leakQuestions, reliesQuestion, vouched } from "./pages-target.js";
import { endings, eventWords, hazardPart, riskOnly, rowCurve, survivalChoices, survivalParts } from "./pages-survival.js";
import { waiting } from "./pages-data.js";
import { categoriesAhead, meaningChoices, triedSteps, withoutMeanings } from "./pages-codes.js";
import { TRAINING, TRAINING_CHOICE, drawingDiffers, networkPage, networkPart, networkSection, networkSetting } from "./pages-network.js";
import { prepForm, prepResult, prepTries } from "./prep.js";
import { bendName } from "./network-canvas.js";
import { testRowsNext } from "./strip.js";
import { scaleWords, targetScale } from "./target-scale.js";
import { likelyChoice, likelyPart } from "./likely.js";
import { LIST_SCORES, listChoices, placesPart } from "./in-lists.js";
import { pairPart } from "./pages-pair.js";
import { answerRules } from "./answer-rules.js";
import { modelCurves } from "./model-curves.js";
import { cardFields } from "./model-card.js";
import { tryParts } from "./pages-try.js";
import { fits, noteButton, star, tagsOf, written } from "./run-notes.js";
import { fill, goOn, kindOf, searchForm, searchResult, trialChoice, withAuto } from "./tuning.js";
import { GOAL, aboutMetric, allScores, byThreshold, chooseBy, costOf, direction, guessed, heldPart, higher, levelPart, makeScore, manageScores, metricName, scoreText, simplest, thresholdPart } from "./scores.js";

const CHOICE = {
  cpu: "CPU", auto: "GPU for large tables, else CPU", cuda: "GPU", rbf: "Curved (rbf)", linear: "Straight (linear)", weighted: "Learned shares", average: "Every model counts the same", poisson: "Counts", tweedie: "Amounts with many zeros", smote: "Made-up rows (SMOTE)", ...TRAINING_CHOICE, ...GOAL,
};
/** Whether a run does better than always the average, or than the simple guess of a forecast. `r`: a run, or its line in the list of runs. */
export const beatsSimple = (r) => {
  const m = r.metric, mine = r.summary[m], simple = r.baseline?.[m], own = r.own?.[m] ?? r.spec?.metrics?.[m];
  return mine == null || simple == null || costOf(m, mine, own) < costOf(m, simple, own);
};
/** How a training ended, in one sentence. */
export const trained = (run) => {
  return `${run.label} is trained. ${metricName(run.metric)} ${scoreText(run.metric, run.summary[run.metric]?.mean)}${run.model === "baseline" ? "" : `, ${beatsSimple(run) ? "better" : "not better"} than ${simplest(run)}`}.`;
};
/** Whether a run loses by its chances although it puts the rows in a useful order. `_no_better` in training.py says the same. */
export const tooBold = (r) => ["log_loss", "brier"].includes(r.metric) && !beatsSimple(r) && r.summary.roc_auc != null && r.summary.roc_auc.mean - 2 * (r.summary.roc_auc.sd ?? 0) > 0.5;
/** The run with the best score, by the score that the latest one was chosen by. */
export const bestOf = (runs) => {
  const m = runs.at(-1).metric, cost = (r) => (r.summary[m] ? costOf(m, r.summary[m], r.own[m]) : Infinity);
  return runs.reduce((best, r) => (cost(r) < cost(best) ? r : best));
};
const SMOTE = "smote"; // the answer "made-up rows" beside the weights per outcome
const SETTING = { objective: "What to aim for", quantile: "Level (0.9: 9 in 10 stay below)", extreme_from: "Extreme from this distance, in usual spreads", class_weight: "How much outcomes count", family: "The target holds" };
export { metricName };
export const person = () => input(localStorage.getItem("person") ?? "", { required: true });
export const remember = (box) => localStorage.setItem("person", box.value);

export async function modelPage(app) {
  const { view } = app, { runs } = view, now = view.split, page = { title: "Model" };
  if (app.query.view === "network") return networkPage(app);
  if (view.task === "analysis") {
    const tables = Object.keys(view.tables), said = h("div", { role: "alert" }), start = (task) => async () => {
      said.replaceChildren();
      try {
        await app.act("task", { task });
      } catch (error) {
        return said.replaceChildren(problem(error)); // beside the buttons: a message in the corner is easily missed
      }
      if (tables.length === 1) return app.go("data", { table: tables[0], choose: "target" });
      await app.go("model", {}, tables.length ? "Saved. Now choose the table that holds the answer." : "Saved. Now add a table.");
      return document.querySelector("#main .empty a")?.focus();
    };
    return { ...page, body: empty("What do you want to predict?", h("p", null, "So far this project answers questions about data. Choose what a model should tell you, then the column that holds it. Your tables and results stay as they are."),
      h("div", { class: "acts" }, button("An outcome or a category", start("classification")), button("A number", start("regression")), button("The next days, weeks or months", start("forecasting")), button("How long until something happens", start("survival"))), said) };
  }
  const names = Object.keys(view.tables), target = (t) => Object.keys(view.tables[t].roles).find((c) => view.tables[t].roles[c] === "target");
  const name = (now && view.tables[now.table] ? now.table : null) ?? names.find(target);
  const chosen = app.query.run && runs.some((r) => r.id === app.query.run) ? await get(`${app.home()}/runs/${app.query.run}`) : null;
  if (!name) return { ...page, body: [names.length ? empty(names.length > 1 ? "Which table holds the answer?" : "What do you want to predict?", h("p", null, names.length > 1 ? "Then you pick the column to predict, the columns to learn from and the test rows." : "Pick the column to predict, the columns to learn from and the test rows."), h("div", { class: "acts" }, names.map((n) => h("a", { href: app.address("data", { table: n, choose: "target" }) }, names.length > 1 ? n : "Choose what to predict…"))), names.length > 1 && filledTables(view.tables)) : empty("Add a table first", h("p", null, "First add a data file on the ", h("a", { href: app.address("data") }, "Data page"), ".")), ...(runs.length ? await ranking(app, runs, now, chosen) : [])] };
  const left = !now || now.stale || !view.tables[now.table]
    ? [h("h2", null, now ? "Make a new split" : "Set test rows aside"), now && h("p", null, "The table changed after the split was made. Runs below stay valid for the rows they used."), splitForm(app, name, view.tables[name], async () => { const next = thenNext(".go"); await app.reload(); tell("The test rows are set aside."); next(".panel form .go > .main"); })]
    : [settingsForm(app, now, !app.query.reuse ? null : app.query.job ? bestBefore(await get(`${app.home()}/jobs/${url(app.query.job)}`), view.tables[now.table]) : chosen)];
  const open = waiting(app, name);
  if (open) left.unshift(notice("warn", `${plural(open, "change")} in ${name} ${open === 1 ? "is" : "are"} not saved, so models do not use ${open === 1 ? "it" : "them"} yet. `, h("a", { href: app.address("data", { table: name }) }, "Go to the columns")));
  const about = `${{ forecasting: "Forecasting", survival: "Predicting how long until" }[view.task] ?? "Predicting"} ${(now?.event?.column ?? (view.task === "survival" && Object.keys(view.tables[name].roles).find((c) => view.tables[name].roles[c] === "event"))) || (now?.target ?? target(name))} in ${name}`;
  if (["classification", "regression", "forecasting"].includes(view.task)) page.actions = [h("a", { href: app.address("model", { view: "network" }) }, "Build a neural network")];
  return { ...page, about, table: name, body: split(left, runs.length ? await ranking(app, runs, now, chosen) : empty(now ? "Train your first model" : "First, set test rows aside", h("p", null, now ? `No runs yet. Start with the simplest model; ${{ forecasting: "a simple guess", survival: "one curve for all rows" }[view.task] ?? "the average"} is always scored next to it.` : `The test rows stay locked until you have chosen a model for "${target(name)}". Models are compared on the other rows.`))) };
}

/** A tuning that was stopped or cut off made no run. Its best trial, in the form that settings are copied from. */
function bestBefore({ id, kept: found, params: asked }, info) {
  if (!found) return null;
  const { best, metric } = found, number = typeof asked.threshold === "number";
  return { id, stopped: true, goes_on: found.goes_on, metric, threshold_rule: number ? null : asked.handle ? "handle" : asked.threshold ?? "weights", suspects: [], trials: [],
    spec: { model: best.model, params: best.params, prep: { ...asked.prep, ...best.prep }, features: asked.features ?? inputsOf(info), seed: asked.seed ?? 42, log_target: Boolean(asked.log_target), target_scale: { ...asked.target_scale, scale: best.target_scale ?? asked.target_scale?.scale ?? "none" }, calibrate: asked.calibrate ?? "auto", learn_weight: asked.learn_weight ?? true, handle: shareOf(asked.handle), threshold: number ? asked.threshold : 0.5, times: [asked.at ?? ""], within: asked.within, top: asked.top } };
}

/** Which tables hold values worked out from all rows, for somebody who chooses among a table and its copies. */
function filledTables(tables) {
  const filled = Object.keys(tables).filter((n) => Object.keys(tables[n].guessed).length);
  return filled.length > 0 && h("p", null, h("small", null, `${filled.join(", ")}: blanks were filled from all rows, also the test rows, so scores can look too good. Better choose the table before that fill.`));
}

/** The settings of a new run stay as they were left while somebody looks at other runs or pages. `old`: a run to copy them from. */
function settingsForm(app, now, old) {
  const calmer = old && app.query.calmer ? old.calmer : null, advised = old && app.query.advised && Object.keys(old.training_advice?.change ?? {}).length ? old.training_advice : null;
  const wanted = old ? `${old.id}${calmer ? ", calmer" : advised ? ", advised" : ""}${app.query.handle ? `, handle ${app.query.handle}` : ""}${app.query.limits ? ", limits" : ""}` : null;
  const info = app.view.tables[now.table], make = () => ({ of: wanted, chose: app.query.choose, network: app.query.network, node: h("div", { class: "form" }, now.settings.strategy === "horizon" ? forecastTrainForm(app, now, old, advised) : trainForm(app, now, info, old, { calmer, advised }, (run) => (part.of = run.id))) });
  const key = ["train", app.id, now.id, app.view.task, info];
  let part = kept(key, make);
  if (old && part.of !== wanted) {
    forget(key);
    part = kept(key, make);
  }
  if (!old) part.of = null; // so that copying the same run again starts from its settings
  // The user's own scores can be made, changed and removed beside the form.
  part.node.querySelector(".choose")?.again(part.chose === app.query.choose ? null : app.query.choose);
  part.chose = app.query.choose;
  // The builder leads here with a network. The rest of the form stays as it was.
  if (app.query.network && part.network !== app.query.network) part.node.querySelector("form").network?.(app.query.network);
  part.network = app.query.network ?? null;
  return part.node;
}

// ---- splitting, also used on the Data page

export function splitForm(app, name, info, done) {
  if (app.view.task === "forecasting") return forecastSplitForm(app, name, info, done);
  const { task } = app.view, has = (role) => Object.values(info.roles).includes(role);
  const strategy = select([
    ["", "Recommended for these columns"], ["random", "Random rows"], ...(task === "classification" ? [["stratified", "Same share of each outcome in every fold"]] : task === "survival" ? [["stratified", "It happened equally often in every fold"]] : []),
    ...(has("group") ? [["group", "Keep groups together"]] : []), ...(has("time") ? [["time", "Learn from earlier rows, check on later rows"]] : []),
  ], "", () => whose());
  const never = info.keepable.filter((o) => o.why), others = info.keepable.filter((o) => !o.why), from = select([...others.map((o) => [o.table, `Keep the test rows of ${o.table}`]), ["", "Draw new ones"]], others[0]?.table ?? "", () => whose());
  const folds = input(5, { type: "number", min: 2, max: 50 }), test = input(20, { type: "number", min: 0, max: 80 }), seed = input(42, { type: "number" });
  const positive = select([["", "The last one in alphabetical order"]], ""), event = task === "survival" && Object.keys(info.roles).find((c) => info.roles[c] === "event"), now = app.view.split?.table === name ? app.view.split.event : null, means = event && endings(app, name, `Value of ${event} that means it happened`, now), which = means?.node ?? field("Outcome to predict", positive, "The model gives the chance of this one.");
  which.hidden = true;
  const share = field("Test rows (%)", test), source = field("Which test rows", from), said = h("p");
  // Where the latest rows are the test, those of another table cannot be kept: models would learn from rows after them.
  const kept = () => (strategy.value === "time" || (!strategy.value && has("time") && !has("group")) ? null : others.find((o) => o.table === from.value));
  const whose = () => {
    const one = kept(), many = info.keepable.map((o) => o.table).join(" and "), cannot = never.map((o) => ` The test rows of ${o.table} cannot be kept: ${o.why}`).join("");
    source.hidden = !others.length || (!one && from.value !== "");
    share.hidden = Boolean(one);
    said.replaceChildren(!many ? "" : one ? `${num(one.rows)} of the ${num(one.of)} test rows of ${one.table} are in ${name} too. They stay the test rows, so the test scores of both tables can be compared. All other rows are to learn from.${one.few ? ` These are few of the ${plural(info.original.rows, "row")} here, so the score on them will be rough.` : ""}` : `Test rows of ${many} are in ${name} too. Models can learn from them here, and each run then says so.${cannot}`);
    said.hidden = !many;
  };
  whose();
  if (task === "classification") outcomes(app, name, info, positive).then((two) => (which.hidden = !two), () => {});
  if (event) {
    which.hidden = false;
    means.show(event).catch((error) => which.replaceWith(problem(error)));
  }
  return form("Set aside", async (say) => {
    const ends = means ? means.read() : { happened: positive.value || null, ended_by: null };
    const made = await app.run("split", { table: name, strategy: strategy.value || null, folds: Number(folds.value), test_size: Number(test.value) / 100, seed: Number(seed.value), positive: ends.happened, ended_by: ends.ended_by, keep: kept()?.table ?? null, move_fills: info.fills_ahead.length > 0 }, "Set test rows aside", { say });
    if (made) done();
  }, fillsNote(name, info), !info.keepable.length && info.aside_before && notice("warn", `${plural(info.aside_before.rows, "row")} of ${name} ${info.aside_before.rows === 1 ? "is a test row" : "are test rows"} already, set aside in ${info.aside_before.in.join(" and ")}. New ones are chosen here, and new models will learn from most of the old ones. So a new model can only be scored on the new test rows.`), source, said, share, field("Method", strategy), which,
  fold("More", h("div", { class: "two" }, field("Folds", folds, "Parts that take turns as the check while a model is chosen."), field("Seed", seed, "The same seed gives the same rows."))),
  app.view.split && h("small", null, "Runs on different splits cannot be ranked against each other."));
}

/** Offer the two values of the target. Resolves with whether there are two. */
async function outcomes(app, name, info, box) {
  const target = Object.keys(info.roles).find((c) => info.roles[c] === "target");
  if (!target || isType(info.types[target], "decimal")) return false;
  const { rows } = await app.act("summarize", { table: name, by: [target], how: "rows", limit: 4 }), values = rows.map((r) => r[target]).filter((v) => v != null);
  if (values.length === 2) { // the one that is taken when nobody chooses, the last in the alphabet, is named instead of explained
    const [other, usual] = values.toSorted((a, b) => (String(a) < String(b) ? -1 : 1)), words = (v) => (v === true ? "yes (true)" : v === false ? "no (false)" : String(v));
    box.options[0].text = words(usual);
    box.append(h("option", { value: String(other) }, words(other)));
  }
  return values.length === 2;
}

// ---- training

/** The settings of a model in plain words. The name that the libraries use stands below each. */
export const SETTINGS = {
  alpha: "Penalty for large weights", reg_lambda: "Penalty for large weights", C: "Freedom to fit the rows", max_iter: "Steps, at most", n_estimators: "Trees", max_trees: "Trees, at most", max_depth: "Depth, -1 for any", num_leaves: "Leaves per tree", min_child_samples: "Rows per leaf, at least",
  colsample_bynode: "Share of columns per split", colsample_bytree: "Share of columns per tree", subsample: "Share of rows per tree", kernel: "Shape of the border", gamma: "Reach of one row", layers: "Layers", units: "Units per layer",
  l1_share: "Drop columns, 0 to 1", extra_trees: "Borders at random", reg_alpha: "Penalty that empties leaves", min_split_gain: "Gain of a split, at least", min_split_loss: "Gain of a split, at least", cat_smooth: "Care with rare labels", min_child_weight: "Weight per leaf, at least", max_leaves: "Leaves per tree, 0 for any", curves: "One curve per column", pairs: "Pairs that may act together, at most",
  learning_rate: "Size of a step", max_epochs: "Rounds, at most", device: "Runs on", combine: "Weights", ...TRAINING,
};

const WHY = {
  step_trees: "When something matters more early than late, such as early failures beside wear. Slower than the others.", cox: "Says how much each column speeds it up or slows it down. A good first model.", linear: "A straight line through the data.", ridge: "A straight line that copes with many columns. A good first model.", logistic: "Simple and fast. A good first model.",
  random_forest: "Many small trees that vote.", svm: "For smaller tables with curved patterns.", neural_network: "For many rows and curved patterns.", custom_network: "You put the layers together, or begin with a ready-made one.", lightgbm: "Often the strongest on tables.", catboost: "Worth a try when columns hold labels, such as towns or products.", glm: "For counts and amounts that are never below 0.", quantile: "Predicts a low or high level instead of the average.", stack: "Combines the models you pick.",
};

/** `calmer`: values to try instead of those of `old`, whose chances are too bold. `advised`: what the curves of its training speak for. */
function trainForm(app, now, info, old, { calmer, advised }, done) {
  const { task } = app.view, several = now.classes?.length > 2, survival = task === "survival" && survivalChoices(app, now, info, old?.spec);
  const models = Object.entries(app.info.models).filter(([, m]) => m.tasks.includes(task));
  const usable = [...Object.keys(info.types), ...info.derived].filter((c) => c !== now.target && c !== now.event?.column);
  const usual = inputsOf(info).filter((c) => c !== now.target && c !== now.event?.column);
  const spec = old?.spec;
  const holder = h("div", { class: "form" }), metrics = app.info.metrics[several ? "multiclass" : task].filter((m) => !(several && /^top_/.test(m) && Number(m[4]) >= now.classes.length));
  // What the latest run left out stays out, until somebody takes it back. The Data page may still count it as an input.
  const latest = app.view.runs.findLast((r) => r.table === now.table && r.model !== "baseline"), away = spec ? [] : usual.filter((c) => latest?.left_out.includes(c));
  const gone = (f) => info.roles[f] === "ignore" && old?.suspects.some((s) => s.column === f); // answered with "leave it out" since then
  const features = columnPicker("Inputs", usable, spec?.features.filter((f) => usable.includes(f) && !gone(f)) ?? usual.filter((c) => !away.includes(c))), name = input("", { maxlength: 80 }), seed = input(spec?.seed ?? 42, { type: "number" });
  const threshold = select([["", "Automatic: from 50%, or where the weights balance"], ["0.5", "From a chance of 50%"], ["best", "From where the chosen score is best"], ["best_f1", "From where F1 is best"], ["handle", "For the rows I can handle"]], app.query.handle ? "handle" : old?.threshold_rule === "weights" ? "" : old?.threshold_rule ?? (spec && task === "classification" ? (spec.threshold !== 0.5 ? "best_f1" : (spec.params.class_weight ?? "none") === "none" ? "" : "0.5") : ""));
  const outcomes = now.labels ?? now.classes, scarce = task === "classification" && now.class_rows ? rareWords(Object.fromEntries(outcomes.map((c, i) => [c, now.class_rows[i]]))) : null;
  const handle = handleField(app.query.handle ? app.query.handle / 1000 : spec?.handle, "The answer is yes for about as many new rows, those with the highest chances.");
  const calibrate = select([["auto", "Automatic"], ["yes", "Always"], ["no", "Never"]], spec ? spec.calibrate ?? "no" : "auto"), correct = field("Correct the chances", calibrate, `So that a chance of 30% happens in 30 of 100 cases. ${several ? "With three or more outcomes, automatic does it only for trees and networks whose rows have weights of their own" : "Automatic does it when the model weighs outcomes or learns from made-up rows, and for trees and networks whose rows have weights of their own"}. Training then takes up to six times as long. Known as calibration.`);
  const learnWeight = checkbox(spec ? spec.learn_weight !== false : !app.view.checked.includes(now.table)), weighs = now.weight && h("div", null, tick("Learn with the weights", learnWeight), h("small", null, `${now.once ? `Each ${now.once} counts once, however many rows it has` : `Each row counts by ${now.weight}`}. Scores use it in any case, so you can compare a model that learned without.${app.view.checked.includes(now.table) ? " On a checked list one random row can stand for a thousand, so models usually learn better without." : ""}`));
  const count = h("span"), counted = () => (count.textContent = `Inputs: ${features.chosen.length} of ${usable.length}`);
  const differs = h("small"), differ = () => { // what is not learned from although the Data page has it as an input
    const others = usual.filter((c) => !features.chosen.includes(c)), kept = !spec && others.length > 0 && others.every((c) => away.includes(c));
    differs.hidden = !others.length;
    differs.replaceChildren(`Left out${kept ? `, as in run ${latest.id}` : ""}: ${brief(others)}. The Data page has ${others.length === 1 ? "it as an input" : "them as inputs"}. `, button("Use again", () => {
      for (const box of features.querySelectorAll("input[type=checkbox]")) if (others.includes(box.value) && !box.checked) box.click();
    }, "text"));
  };
  for (const say of [counted, differ]) {
    features.addEventListener("change", say);
    say();
  }
  let read = () => ({}), setter = null, ask = () => {}, ran = () => {}, wantedNetwork = app.query.network;
  const value = (text, standard) => {
    const v = Number(text);
    if (text.trim() !== "" && !Number.isNaN(v)) return v;
    if (typeof standard === "string" && text.trim() === standard) return standard;
    throw new Error(typeof standard === "string" ? `"${text}" is neither a number nor "${standard}".` : `"${text}" is not a number.`);
  };
  // Columns that may push the answer only one way. They are kept while the model changes, and used where they work.
  const DIRECTED = ["lightgbm", "xgboost", "catboost", "random_forest"], AVERAGED = ["lightgbm", "xgboost", "catboost", "auto"], WAYS = [["up", "Only up"], ["down", "Only down"]];
  const directions = { ...spec?.directions }, wayRows = h("div", { class: "form" }), steady = usable.filter((c) => !isType(info.types[c], "label", "text"));
  const drawWays = () => wayRows.replaceChildren(...Object.entries(directions).map(([name, way]) => h("div", { class: "row" }, field(name, select(WAYS, way, (v) => (directions[name] = v))), button("Remove", () => {
    delete directions[name];
    drawWays();
  }, "text", { "aria-label": `Remove the direction of ${name}` }))));
  const addWay = select([["", "Choose a column"], ...steady], "", (name) => {
    if (name) directions[name] ??= "up";
    addWay.value = "";
    drawWays();
  });
  drawWays();
  const forestWays = h("small", { hidden: true }, "A random forest usually gets less exact with a direction. LightGBM, XGBoost and CatBoost lose less.");
  const ways = fold("One direction per column", h("small", null, "For what you know to be true, such as: a higher price never sells more. While all other inputs stay the same, the answer then never moves the other way."), field("Column of numbers", addWay), wayRows, forestWays);
  if (Object.keys(directions).length) ways.open = true;
  const averaged = input(spec?.seeds ?? 1, { type: "number", min: 1, max: 20 }), average = fold("Average several models", field("Models to average", averaged, "The same settings with other seeds. 10 models take about ten times as long. This helps most with a rare outcome. Models only differ when each tree gets a part of the rows or columns, so both shares become 0.8 when they are 1."));
  averaged.addEventListener("change", () => {
    const shares = ["subsample", "colsample_bytree"].map((p) => setter?.[p]);
    if (Number(averaged.value) > 1 && shares.every((box) => box?.value === "1")) for (const box of shares) box.value = "0.8";
  });
  if (spec?.seeds > 1) average.open = true;
  const directed = task !== "survival" && !several && steady.length > 0;
  // Made-up rows keep their settings while the model changes.
  const share = select([["1", "As many as the others"], ["0.5", "Half as many"], ["0.25", "A quarter"], ["0.1", "A tenth"]], String(spec?.smote?.share ?? 1)), neighbours = input(spec?.smote?.neighbours ?? 5, { type: "number", min: 1, max: 50 }), besides = checkbox(true);
  if (spec?.smote && !share.value) share.append(new Option(pct(spec.smote.share), spec.smote.share, true, true));
  const made = h("div", { class: "form" }, h("small", null, "Adds invented rows between real ones, for training only. In studies this seldom ranked cases better than weights, and it distorts the chances, which are then corrected. It is known as SMOTE."),
    h("div", { class: "two" }, field("Rows of a rare outcome", share, "Real and made-up ones together."), field("Neighbours", neighbours, "A new row lies between a real one and one of this many like it.")), tick("Also train it with weights instead, to compare", besides));
  // What a model aims for, and how much outcomes count, stay when another model takes its place.
  const aimed = {};
  const keepAim = (model, value) => {
    const usual = paramsOf(app.info.models[model], task);
    for (const p of Object.keys(SETTING)) if (p in usual && value(p) != null) String(value(p)) === String(usual[p]) ? delete aimed[p] : (aimed[p] = value(p));
    if (value("class_weight") === SMOTE) aimed.class_weight = SMOTE; // also for a model that knows no weights
    else if (aimed.class_weight === SMOTE && value("class_weight") != null) delete aimed.class_weight;
    if (value("objective") === "drawn") delete aimed.objective;
  };
  if (spec) {
    keepAim(spec.model, (p) => spec.params[p]);
    const loss = old.network?.loss;
    if (task === "regression" && loss && loss.loss !== "squared") Object.assign(aimed, { objective: loss.loss }, loss.level != null && { quantile: loss.level });
  }
  /** The settings of one model. In a stack, the names get the model in front, such as "svm.C", and other goals than the average are left out: the shares would not add up. */
  const settings = (key, front = "") => {
    const invents = (p) => p === "class_weight" && !front && key !== "stack"; // weights or made-up rows, never both
    const all = Object.fromEntries(Object.entries(paramsOf(app.info.models[key], task)).filter(([p]) => !front || p in app.info.models[key].params)), old = spec?.model === (front ? "stack" : key) ? spec.params : {};
    const alone = task === "classification" && !front && !["stack", "baseline"].includes(key) && !("class_weight" in all); // this model knows no weights
    const choices = { ...app.info.models[key].choices, ...(alone ? { class_weight: ["none"] } : {}) };
    if (alone) all.class_weight = "none";
    const boxes = Object.entries(all).filter(([p]) => p !== "models" && p !== "network").map(([p, standard]) => {
      const now = calmer?.[p]?.join(", ") ?? (front ? null : advised?.change[p]) ?? (invents(p) && spec?.model === key && spec.smote ? SMOTE : null) ?? old[front + p] ?? (!front && SETTING[p] && (!choices[p] || choices[p].includes(aimed[p]) || (invents(p) && aimed[p] === SMOTE)) ? aimed[p] : null) ?? standard;
      return [p, choices[p] ? select([...choices[p], ...(invents(p) ? [SMOTE] : [])].map((c) => [c, CHOICE[c] ?? c]), now) : input(now), standard];
    });
    const fields = Object.fromEntries(boxes.filter(([p]) => !SETTING[p]).map(([p, box, standard]) => [p, field(SETTINGS[p] ?? p, box, [h("span", { class: "mono" }, p), HINTS[p], p === "n_estimators" && standard === "auto" && ": auto stops in time"])]));
    const of = Object.fromEntries(boxes), tidy = () => {
      if (fields.momentum) fields.momentum.hidden = of.optimizer.value !== "sgd";
      if (fields.pairs) fields.pairs.hidden = of.curves.value !== "yes";
      if (fields.second_memory) fields.second_memory.hidden = of.optimizer.value === "sgd";
      for (const p of ["noise", "noise_kind"]) if (fields[p]) fields[p].hidden = of.rebuild_first.value.trim() === "0"; // only then is anything hidden
    };
    // A usual value that follows another setting changes with it, unless somebody chose a value.
    for (const [p, follows] of Object.entries(app.info.models[key].usual ?? {})) for (const [other, values] of Object.entries(follows)) {
      let before = of[other].value;
      of[other].addEventListener("change", () => {
        const usual = (v) => values[v] ?? all[p];
        if (Number(of[p].value) === usual(before)) of[p].value = usual(of[other].value);
        before = of[other].value;
      });
    }
    of.optimizer?.addEventListener("change", tidy);
    of.curves?.addEventListener("change", tidy);
    of.rebuild_first?.addEventListener("input", tidy);
    tidy();
    const goalsOf = boxes.some(([p]) => SETTING[p]) ? h("div", { class: "form" }, goals(boxes.filter(([p]) => SETTING[p]), !front && made, () => (besides.parentElement.hidden = alone))) : "", absent = app.info.models[key].missing;
    return {
      fields,
      tidy,
      boxes: Object.fromEntries(boxes),
      goals: absent ? h("div", { class: "form" }, notice("warn", absent), goalsOf) : goalsOf,
      nodes: boxes.length ? [...inTwo(fields, "max_trees" in fields ? RARE : []),
        "max_trees" in fields && fold("When the trees stop", h("small", null, "With auto, some training rows are left out while the trees are added. It stops when the error on them no longer falls, then learns from all rows with that number of trees."), h("div", { class: "two" }, RARE.map((p) => fields[p])))].filter(Boolean) : [h("small", null, "Nothing to set.")],
      add(params, grid) {
        for (const [p, box, standard] of boxes) {
          if (p === "class_weight" && alone) continue;
          if (choices[p]) params[front + p] = box.value === SMOTE ? "none" : box.value;
          else if (box.value.includes(",")) grid[front + p] = box.value.split(",").map((v) => value(v, standard));
          else params[front + p] = value(box.value, standard);
        }
      },
    };
  };
  const stopWeak = checkbox(!old?.tuning && old?.trials?.some((t) => t.mean == null)), stopSearch = checkbox(true);
  const stops = tick("Save time: a trial stops when its first fold is worse than any fold of the best one (from 10,000 rows)", stopSearch);
  let recount = () => {};
  const tip = h("div", { class: "form" }, h("small", null, "Several values, such as 0.03, 0.1, try every combination."), tick("Save time: only the best third of the combinations goes on after the first fold (from 10,000 rows)", stopWeak));
  let shown = null;
  const show = (key) => {
    if (setter && shown !== key) keepAim(shown, (p) => setter[p]?.value);
    shown = key;
    ways.hidden = !directed || !DIRECTED.includes(key);
    forestWays.hidden = key !== "random_forest";
    average.hidden = task === "survival" || !AVERAGED.includes(key);
    correct.hidden = key === "stack" || key === "baseline";
    ask = () => {};
    ran = () => {};
    if (key === "auto") {
      setter = null;
      metric.say();
      const part = searchForm(app, { task, model: key, rows: now.rows.dev, kinds: models.map(([k, m]) => [k, m.label]), names: SETTINGS, changed: () => recount(), saved: {} });
      read = () => {
        const { fixed, ...search } = part.read();
        return { params: fixed, grid: null, search };
      };
      part.node.append(stops);
      holder.replaceChildren(part.node);
      queueMicrotask(() => recount());
      return;
    }
    const own = settings(key);
    if (key === "custom_network") {
      setter = own.boxes;
      metric.say();
      const part = networkPart(app, { own, tip, stops, old, advised, wanted: wantedNetwork, task, changed: () => recount(), solve: (change) => prep.apply(change), now: () => ({ features: features.chosen, prep: prep.read(), ...(scaled ? scaled.read() : {}) }) });
      read = part.read;
      ask = part.again;
      ran = part.ran;
      if (advised) part.open();
      return holder.replaceChildren(part.node);
    }
    setter = key === "stack" ? null : own.boxes;
    metric.say();
    queueMicrotask(() => recount());
    if (key === "stack") {
      const parts = models.filter(([k]) => !["baseline", "stack", "custom_network"].includes(k)), kind = (k) => k.split(":")[0];
      // A search can put several of one kind together: xgboost, xgboost:2.
      for (const k of spec?.model === "stack" ? spec.params.models : []) if (kind(k) !== k) parts.splice(parts.findLastIndex(([p]) => kind(p) === kind(k)) + 1, 0, [k, { label: app.info.models[kind(k)].label.replace(/(?= \(|$)/, `, ${k.split(":")[1]}`) }]);
      const usual = app.info.models.stack.params.models, chosen = (spec?.model === "stack" ? spec.params.models : usual).filter((k) => parts.some(([p]) => p === k));
      const mix = checks("Models to combine", parts.map(([k, m]) => [k, m.label]), chosen, "They work best when they are of different kinds.");
      const members = parts.map(([k, m]) => ({ key: k, own: settings(kind(k), `${k}.`), label: m.label }));
      for (const m of members) m.box = fold(`Settings: ${m.label}`, m.own.goals, m.own.nodes);
      const update = () => members.forEach((m) => (m.box.hidden = !mix.chosen.includes(m.key)));
      mix.addEventListener("change", update);
      update();
      read = () => {
        const params = { models: mix.chosen }, grid = {};
        if (mix.chosen.length < 2) throw new Error("Choose at least two models to combine.");
        own.add(params, grid);
        for (const m of members) if (mix.chosen.includes(m.key)) m.own.add(params, grid);
        return { params, grid: Object.keys(grid).length ? grid : null };
      };
      holder.replaceChildren(mix, own.goals, ...own.nodes, ...members.map((m) => m.box), tip, h("small", null, "To learn how much each model counts, every model is trained six times per fold, so a stack takes a while."));
      return;
    }
    read = () => {
      const params = {}, grid = {};
      own.add(params, grid);
      return { params, grid: Object.keys(grid).length ? grid : null };
    };
    const all = paramsOf(app.info.models[key], task), any = Object.keys(all).length;
    const changed = spec?.model === key && Object.entries(all).some(([p, standard]) => !SETTING[p] && String(spec.params[p] ?? standard) !== String(standard)) || (old?.trials?.length > 1 && !old.tuning) || calmer;
    const box = any ? fold("Settings of this model", !changed && h("small", null, "The usual values are filled in. They are a good start."), own.nodes, tip) : "";
    if (any && changed) box.open = true;
    if (!app.info.search.spaces[task][key]) return holder.replaceChildren(own.goals, box);
    const part = searchForm(app, { task, model: key, boxes: own.fields, names: SETTINGS, saved: { params: () => plain().params, apply: (params) => fill(own.boxes, params) } });
    const spot = h("div", { hidden: true }), plain = read, way = select([["own", "Use the values below"], ["search", "Search for good ones"]], "own", () => {
      const searching = way.value === "search";
      spot.hidden = !searching;
      part.node.append(stops);
      spot.replaceChildren(...(searching ? [part.node] : []));
      tip.hidden = searching;
      if (searching) part.show();
      else for (const one of Object.values(own.fields)) one.hidden = false;
      own.tidy();
      recount();
    });
    tip.hidden = false;
    for (const one of Object.values(own.fields)) one.hidden = false;
    own.tidy();
    read = () => {
      const asked = plain();
      if (way.value === "own") return asked;
      const search = part.read(), space = { ...asked.grid, ...search.space };
      for (const p of Object.keys(space)) delete asked.params[p];
      return { params: asked.params, grid: null, search: { ...search, space } };
    };
    holder.replaceChildren(own.goals, field("Settings", way), spot, box);
  };
  let touched = Boolean(old);
  threshold.addEventListener("change", () => (touched = true));
  const answer = select([["", "The most likely class"], ["cheapest", "The class whose mistakes should cost least"]], !old || old.threshold_rule === "cheapest" ? "cheapest" : ""), answers = several && field("The answer is", answer, "By your costs and the chances of all classes. The chances are corrected for it.");
  const chosenFor = h("small", { hidden: true }, "The model will say yes from the chance where this score is best on validation rows. You can change that under More.");
  const metric = chooseBy(app, metrics, app.query.choose ?? old?.metric ?? metrics[0], {
    model: () => ({ can: (aim) => settable(setter, aim), has: (aim) => Boolean(setter) && Object.entries(aim).every(([p, v]) => String((setter.objective?.value === "drawn" ? setter.objective.drawn?.[p] : null) ?? setter[p]?.value) === String(v)), use: (aim) => { for (const [p, v] of Object.entries(aim)) { setter[p].value = v; setter[p].dispatchEvent(new Event("change", { bubbles: true })); } } }),
    changed: (name, own) => {
      if (answers) answers.hidden = own?.kind !== "costs";
      const can = task === "classification" && !several && byThreshold(app, name, own);
      threshold.querySelector('[value="best"]').disabled = !can;
      if (!can && threshold.value === "best") threshold.value = "";
      else if (can && own && !touched) threshold.value = "best"; // costs and scores of one's own are about answers, so 50% is seldom right
      chosenFor.hidden = threshold.value !== "best";
    },
  });
  const limited = () => {
    chosenFor.hidden = threshold.value !== "best";
    handle.node.hidden = threshold.value !== "handle";
  };
  threshold.addEventListener("change", limited);
  limited();
  const near = scarce || threshold.value === "handle"; // needed so often then that it is not kept under More
  const say = task === "classification" && !several && field("Say yes", threshold, "With two outcomes, the model gives a chance. This is where yes begins.");
  const purer = button("Choose by PR AUC", () => metric.use("pr_auc"), "text", { title: "It asks how pure the top of the list is." });
  const first = app.query.network ? "custom_network" : spec && app.info.models[spec.model] ? spec.model : { classification: "logistic", survival: "cox" }[task] ?? "ridge";
  const model = choice("Model", withAuto(models.map((m) => modelPick(m, WHY))), first, (key) => {
    show(key);
    if (survival) chances();
  });
  show(first);
  metric.refresh();
  // Where something else ends many rows, only a model that learns every outcome gives chances, so only it has scores of them.
  const chances = () => {
    const none = survival.about(model.value);
    for (const option of metric.node.querySelectorAll('option[value*="_time"], option[value="brier_integrated"]')) {
      option.disabled = none;
      if (none && metric.value === option.value) metric.use("concordance");
    }
  };
  // The score within groups needs groups, and is what somebody who chose them wants.
  const grouped = () => {
    const option = metric.node.querySelector('option[value="concordance_within"]'), on = survival.within.chosen.length > 0;
    option.disabled = !on;
    if (on ? metric.value === "concordance" : metric.value === "concordance_within") metric.use(on ? "concordance_within" : "concordance");
  };
  if (survival) {
    chances();
    survival.within.node.addEventListener("change", grouped);
    grouped();
  }
  const likely = task === "classification" && likelyChoice(spec);
  const ranged = task === "regression" && !app.view.counted_over[now.table] && rangeFields(spec);
  const scaled = task === "regression" ? targetScale(app, now, spec, triedPreps(old)["target.scale"]) : null;
  const order = !survival && !several && ["regression", "classification"].includes(task) && listChoices(now, info, spec, (on, start) => {
    metric.lock(on ? [] : LIST_SCORES);
    if (!start && on !== LIST_SCORES.includes(metric.value)) metric.use(on ? "ndcg" : metrics[0]);
    scaled?.lists(on);
  });
  if (order) order.show(true);
  const before = withoutMeanings(spec?.prep ?? info.prep), meant = meaningChoices(app, now.table, usable, before.ways);
  const missing = categoriesAhead(app, now.table, usable);
  const prep = prepForm(app.info.prep, before.prep, usable, async () => {
    const title = "Preparation preview", shown = h("p", { role: "status" }, "Looking at the training rows…"), { box } = dialog(title, h("div", { class: "form" }, shown));
    try {
      const seen = await app.run("preview_prep", { model: model.value === "auto" ? models[1][0] : model.value, prep: prep.read(), features: features.chosen, ...meant.read(features.chosen), seed: Number(seed.value), ...(scaled ? scaled.read() : {}) }, title, { always: true });
      if (seen) shown.replaceWith(prepResult(seen, now.target, keepPrep(app, now.table, title, "Rows to learn from, without the test rows")));
      else box.close();
    } catch (error) {
      shown.replaceWith(problem(error));
    }
  }, { app, table: now.table, from: spec ? spec.prep_from : info.prep_from, newer: info.newer?.preparation });
  if (app.query.limits) prep.apply({ outliers: "far" }); // from the note about extreme values
  const tries = prepTries(app.info.prep.standard, triedPreps(old), app);
  const asForm = form("Train", async (say) => {
    const home = app.id, chosen = prep.read(), asked = read(), ways = model.value === "baseline" ? {} : { ...tries.grid(chosen), ...scaled?.grid() }, whole = model.value === "baseline" ? [] : tries.saved(), grid = asked.search ? {} : { ...asked.grid, ...ways, ...(whole.length ? { prep: [chosen, ...whole] } : {}) };
    if (asked.search && whole.length) throw new Error("Saved preparations are compared with fixed settings, not in a search. Take the ticks away, or choose \"Use the values below\".");
    const search = asked.search && { ...asked.search, ...(asked.search.space || Object.keys(ways).length ? { space: { ...asked.search.space, ...ways } } : {}) };
    const invented = setter?.class_weight?.value === SMOTE, beside = [...(asked.beside ?? []), ...(invented && besides.checked && !besides.parentElement.hidden ? ["weights"] : [])];
    const run = await app.run("train", {
      model: model.value, params: asked.params, grid: Object.keys(grid).length ? grid : null, ...(beside.length ? { beside } : {}), ...(advised && model.value === old.model ? { advice_from: old.id } : {}), ...(!ways.hidden && Object.keys(directions).length ? { directions } : {}), ...(!average.hidden && Number(averaged.value) !== 1 ? { seeds: Number(averaged.value) } : {}), ...(invented ? { smote: { neighbours: Number(neighbours.value), share: Number(share.value) } } : {}), ...(search ? { search, stop_weak: stopSearch.checked ? null : false } : { stop_weak: Object.keys(grid).length > 0 && stopWeak.checked }), metric: metric.value, features: features.chosen, label: name.value.trim(), seed: Number(seed.value),
      prep: chosen, ...(model.value === "baseline" ? {} : meant.read(features.chosen)), ...(now.weight ? { learn_weight: learnWeight.checked } : {}), ...(task === "classification" && !correct.hidden ? { calibrate: calibrate.value } : {}),
      ...(survival ? survival.read() : several ? (answers.hidden || !answer.value ? {} : { threshold: answer.value }) : task === "classification" ? threshold.value === "handle" ? { handle: handle.value } : { threshold: threshold.value === "0.5" ? 0.5 : threshold.value || null } : model.value === "baseline" ? {} : scaled.read()),
      ...(ranged && !(scaled?.read().target_scale?.scale === "lists") ? ranged.read() : {}), ...(order ? order.read() : {}), ...(likely ? likely.read() : {}),
    }, model.value === "auto" ? name.value.trim() || "Find the best model" : `Train ${name.value.trim() || app.info.models[model.value].label}`, { say, at: (made) => app.address("model", { run: made.id }, home), words: trained });
    if (!run) return;
    done(run);
    ran(run.id);
    name.value = "";
    app.go("model", { run: run.id, reuse: 1 }, trained(run)); // the form keeps these settings, so one can be changed at a time
  }, model.node, holder, survival && survival.nodes, scarce && h("div", { class: "form" }, h("p", null, scarce), !several && h("div", null, purer)), metric.node, answers, chosenFor, !several && near && [say, handle.node], h("details", null, h("summary", null, count), h("div", { class: "folded" }, features)), differs,
  order && order.node, scaled && scaled.hint, scaled && scaled.node, prep.hint, prep.node, meant.node, missing, tries.node, ways, average,
  fold("More", field("Name of this run", name), several || survival || task !== "classification" ? null : !near && [say, handle.node], task === "classification" && correct, weighs, likely && likely.node, ranged && ranged.nodes, field("Seed", seed)));
  asForm.network = (name) => {
    wantedNetwork = name;
    model.value = "custom_network";
  };
  // Whether a network of one's own is ready depends on the inputs and the preparation.
  let soon = null;
  const later = () => {
    clearTimeout(soon);
    soon = setTimeout(() => ask(), 400);
  };
  app.act("suggest_prep", { split_id: now.id }).then((found) => prep.ask(found.suggested, (column) => {
    for (const box of features.querySelectorAll("input[type=checkbox]")) if (box.value === column && !box.checked) box.click();
  })).catch(() => {}); // only a hint: training says what is wrong with the table
  for (const part of [features, prep.node, ...(scaled ? [scaled.node] : [])]) part.addEventListener("change", later);
  recount = countFits(asForm, now.settings.folds, () => ({ ...read().grid, ...(model.value === "baseline" ? {} : { ...tries.grid(prep.read()), ...scaled?.grid() }) }), () => read().search?.trials);
  const change = advised && insteadOf(app, advised, old.network.graph);
  if (change) return [h("h2", null, "New run"), h("small", { class: "advised" }, `Settings copied from run ${old.id}, with ${change}. `, button("Put the old value back", () => app.go("model", { ...app.query, run: old.id, reuse: 1, advised: null }), "text")), asForm];
  return [h("h2", null, "New run"), old && h("small", null, `${old.stopped ? "The best settings from before the tuning was stopped" : `Settings copied from run ${old.id}`}${calmer ? `, with values that make its chances less bold: ${Object.entries(calmer).map(([p, v]) => `${SETTINGS[p].toLowerCase()} ${v.join(", ")}`).join("; ")}` : ""}.`, goesOn(app, old)), asForm];
}

/** Say beside the button how often a model will be trained, before it starts. `grid` reads the lists of values, `search` the trials of a search. */
export function countFits(box, folds, grid, search = () => null) {
  const words = h("small", { role: "status" });
  const count = () => {
    let tried = 1, most = null;
    try {
      most = search();
      if (!most) tried = Object.values(grid()).reduce((n, values) => n * values.length, 1);
    } catch { /* what is wrong is said when it starts */ }
    words.className = tried > 200 ? "warn" : "";
    words.textContent = tried > 1 ? `${num(tried)} combinations, ${num(tried * folds)} trainings.${tried > 200 ? " The limit is 200." : " You can finish early and keep the best."}` : "";
    if (most) words.textContent = `Up to ${num(most)} trials with ${folds} trainings each. You can finish early and keep the best.`;
  };
  box.querySelector(".go").append(words);
  for (const kind of ["input", "change"]) box.addEventListener(kind, count);
  count();
  return count;
}

/** The settings of a model that exist for this task. */
const RARE = ["max_trees", "patience"];
/** Settings that seldom need a change. They stand together below the others. */
const FINE = ["reg_alpha", "min_split_gain", "min_split_loss", "min_child_weight", "max_leaves", "cat_smooth", "extra_trees"];
const HINTS = { curves: ": the whole model can be read, often a little less exact", pairs: ": 0 to 20, only those that clearly do", l1_share: ": 0 keeps all, 1 drops the most", extra_trees: ": faster and calmer, sometimes less exact", cat_smooth: ": higher trusts labels with few rows less" };
/** The settings of a model below each other, with the fine ones folded. `fields`: by name, `away`: names that stand elsewhere. */
export function inTwo(fields, away = []) {
  const shown = Object.entries(fields).filter(([p]) => !away.includes(p)), fine = shown.filter(([p]) => FINE.includes(p));
  return [h("div", { class: shown.length > 1 ? "two" : null }, shown.filter(([p]) => !FINE.includes(p)).map(([, one]) => one)), fine.length > 0 && fold("Finer settings", h("small", null, "The usual values are right for most tables."), h("div", { class: "two" }, fine.map(([, one]) => one)))].filter(Boolean);
}
const paramsOf = (model, task) => Object.fromEntries(Object.entries({ ...model.params, ...model.also?.[task] }).filter(([p]) => !model.not_for?.[task]?.includes(p)));
/** Whether the chosen model has these settings, such as {objective: "quantile", quantile: 0.9}. */
const settable = (boxes, aim) => Boolean(boxes) && Object.entries(aim).every(([p, v]) => boxes[p] && (boxes[p].tagName !== "SELECT" || [...boxes[p].options].some((o) => o.value === String(v))));
/** Settings about what a model learns for, each on a line of its own. The level only matters when it aims for one. */
function goals(boxes, made, ready) {
  const fields = Object.fromEntries(boxes.map(([p, box]) => [p, field(SETTING[p], box)])), aim = boxes.find(([p]) => p === "objective")?.[1], outcomes = boxes.find(([p]) => p === "class_weight")?.[1];
  const update = () => {
    if (aim && fields.quantile) fields.quantile.hidden = aim.value !== "quantile";
    if (made) made.hidden = outcomes?.value !== SMOTE;
    if (aim && fields.extreme_from) fields.extreme_from.hidden = aim.value !== "huber";
  };
  if (outcomes && made) ready();
  for (const box of [aim, outcomes]) box?.addEventListener("change", update);
  update();
  return [...Object.values(fields), outcomes && made].filter(Boolean);
}

/** How wide the range around a predicted number is. A run from before there were ranges starts with the usual one. */
function rangeFields(spec) {
  const own = spec?.range, shares = [...new Set([0.5, 0.8, 0.9, 0.95, 0.99, ...(own ? [own.share] : [])])].sort();
  const share = select([...shares.map((v) => [v, `${inTen(v)} real values inside`]), ["off", "No range"]], own?.share ?? 0.8, () => (wide.hidden = share.value === "off"));
  const width = select([["row", "Wider for rows that are hard to predict"], ["same", "The same for every row"]], own?.width === "same" ? "same" : "row"), wide = field("Width of the range", width);
  return { nodes: [field("Range around each answer", share, "Worked out from the errors on validation rows. It holds on average, not for a change that comes later."), wide], read: () => ({ range: share.value === "off" ? "off" : { share: Number(share.value), width: width.value } }) };
}

const keepPrep = (app, table, method, scope, run) => (title, text) => (extra) => app.keep({ title, table, run, text, scope, method, ...extra });

// ---- ranking

async function ranking(app, all, now, chosen) {
  const inSight = all.filter((r) => !r.about.hidden || r.id === chosen?.id), hiding = app.query.hidden !== "1" && inSight.length > 0, runs = hiding ? inSight : all, unseen = all.length - runs.length;
  const home = chosen?.split ?? (runs.some((r) => r.split === now?.id) ? now.id : runs.at(-1).split);
  const here = runs.filter((r) => r.split === home), other = runs.filter((r) => r.split !== home);
  const mine = app.view.own.metrics, metrics = [...new Set(here.flatMap((r) => Object.keys(r.summary)))], metric = metrics.includes(app.query.by) ? app.query.by : here.at(-1).metric;
  // Runs are only ranked by one meaning of a score of the user's own: the present one, or else that of the latest run.
  const holds = here.filter((r) => metric in r.summary), now_ = mine[metric]?.id, own = (holds.find((r) => r.own[metric]?.id === now_) ?? holds.at(-1)).own[metric];
  const score = (r) => (r.baseline === true || r.own[metric]?.id === own?.id ? r.summary[metric]?.mean : undefined), cost = (r) => (score(r) == null ? NaN : costOf(metric, r.summary[metric], own)), sign = higher(metric, own) ? -1 : 1;
  const ranked = here.filter((r) => score(r) != null).sort((a, b) => cost(a) - cost(b)), lacking = here.filter((r) => score(r) == null);
  const against = ranked.find((r) => r.id === app.query.against) ?? ranked[0], matters = Number(app.query.matters) > 0 ? Number(app.query.matters) : null;
  const current = chosen ?? (await get(`${app.home()}/runs/${ranked[0].id}`));
  const base = ranked[0].baseline[metric]?.mean, others = ranked.filter((r) => r !== against).slice(0, 30);
  const compared = others.length ? (await app.act("compare", { run_ids: [against.id, ...others.map((r) => r.id)], metric, ...(matters ? { matters } : {}) })).runs : [];
  const difference = new Map(compared.map((c) => [c.run, c]));
  const ends = compared.filter((c) => c.interval).reduce(([low, high], c) => [Math.min(low, c.interval[0]), Math.max(high, c.interval[1])], [0, 0]);
  const looks = current.split_info.evaluations, tested = new Map(looks.filter((e) => e.scores).map((e) => [e.run, e.scores[metric]]));
  const onTest = (r) => looks.find((e) => e.run === r.id && e.scores)?.scores[r.metric];
  const differ = (r) => (r === against ? "" : whatDiffers(r, against));
  const cuts = byThreshold(app, metric, own) && new Set(ranked.map((r) => r.settings.threshold)).size > 1;
  const change = (query) => app.go("model", { run: app.query.run, by: app.query.by, against: app.query.against, hidden: app.query.hidden, matters: app.query.matters, ...query });
  const verdict = (c) => {
    if (!c.interval) return "";
    if (c.small) return "too close to matter";
    if (c.chosen_here) return "it won a search here, may be luck";
    if (c.many) return `could be chance among ${c.many}`;
    if (!c.clear) return "could be chance";
    return (c.difference > 0) === (sign > 0) ? "clearly worse" : "clearly better";
  };
  /** A distance from the simple guess, with its direction in words, because lower is better for some scores only. */
  const simplest = costOf(metric, ranked[0].baseline[metric], own), apart = (r, far) => (cost(r) === simplest ? "the same" : h("span", { class: cost(r) < simplest ? "" : "warn" }, `${far} ${cost(r) < simplest ? "better" : "worse"}`));
  const ahead = here[0].strategy === "horizon", simple = ahead ? ranked[0].guess.label : here[0].task === "survival" ? "the same curve for all" : `always ${guessed(ranked[0].simple_guess?.[metric])}`;
  const rows = [...ranked, { id: "–", label: simple[0].toUpperCase() + simple.slice(1), baseline: true, summary: ranked[0].baseline }];
  const mark = () => ({ key: "star", label: h("span", { class: "unseen" }, "Favourite"), render: (r) => (r.baseline === true ? "" : star(app, r, () => sift())) });
  const inList = table([
    mark(),
    { key: "id", label: "Run", render: (r) => (r.baseline === true ? "–" : h("a", { href: app.address("model", { ...app.query, reuse: null, run: r.id }), "aria-current": r.id === current.id ? "true" : null }, r.id)) },
    { key: "label", label: "Model", wrap: true, head: true, render: (r) => [r.label, r.baseline !== true && differ(r) && h("small", { class: "differs" }, `What differs: ${differ(r)}`), r.suspects?.length > 0 && h("small", { class: "differs warn" }, "May know the answer beforehand"), r.baseline !== true && tagLine(r)] },
    cuts && { key: "threshold", label: "Yes from", num: true, render: (r) => (r.baseline === true ? "" : pct(r.settings.threshold, 0)) },
    { key: "score", label: metricName(metric), num: true, render: (r) => [scoreText(metric, score(r)), r.baseline !== true && h("i", null, ` ±${scoreText(metric, r.summary[metric].sd)}`), difference.get(r.id)?.expected != null && h("small", { class: "differs" }, `Without luck about ${scoreText(metric, difference.get(r.id).expected)}`)] },
    ranked.length > 1 && { key: "difference", label: "Difference and 95% range", render: (r) => {
      const c = difference.get(r.id);
      if (r === against) return h("i", null, "compared with this one");
      return c?.interval ? h("span", { class: "row apart", title: `${num(c.difference, 3)} (${range(c.interval)}), better in ${c.better_folds} folds` }, rangeMark(c.difference, c.interval, ends), h("span", { class: c.clear ? (verdict(c) === "clearly worse" ? "bad" : "") : "soft" }, verdict(c))) : c?.difference != null ? [num(c.difference, 3), h("small", { class: "differs" }, c.reason ?? "Too few parts for a range")] : "";
    } },
    { key: "gain", label: ahead ? "Against the simple guess" : here[0].task === "survival" ? "Against one curve for all" : `Against ${guessed(ranked[0].simple_guess?.[metric])}`, num: true, render: (r) => (r.baseline === true || base == null ? "" : metric !== "bias" && sign > 0 && base > 0 ? apart(r, `${Math.abs(100 * (score(r) / base - 1)).toFixed(1)}%`) : apart(r, num(Math.abs(cost(r) - simplest), 3))) },
    tested.size > 0 && { key: "test", label: "Test rows", num: true, render: (r) => num(tested.get(r.id)) },
    { key: "seconds", label: "Time", num: true, render: (r) => (r.seconds == null ? "" : `${num(r.seconds, 3)} s`) },
  ], rows, { label: "Runs", picked: (r) => r.id === current.id });
  const elsewhere = other.length > 0 && table([mark(), { key: "id", label: "Run", render: (r) => h("a", { href: app.address("model", { run: r.id }) }, r.id) }, { key: "label", label: "Model", head: true, render: (r) => [r.label, tagLine(r)] }, { key: "score", label: "Validation", render: (r) => `${metricName(r.metric)} ${num(r.summary[r.metric].mean)}` }, other.some(onTest) && { key: "test", label: "Test rows", render: (r) => (onTest(r) == null ? "" : num(onTest(r))) }, { key: "created", label: "Trained", render: (r) => when(r.created) }], other, { label: "Runs on other rows" });
  const [seek, sift] = finder(runs, all.length, [inList, elsewhere]);
  const listed = () => ({ columns: [{ key: "id", label: "Run" }, { key: "label", label: "Model" }, ...metrics.map((key) => ({ key }))], rows: ranked.map((r) => ({ id: r.id, label: r.label, ...Object.fromEntries(Object.entries(r.summary).map(([k, v]) => [k, v.mean])) })) });
  return [
    section("Runs on the same rows", [
      h("label", null, "Score ", select(metrics.map((m) => [m, m in mine ? `${m} (your own)` : metricName(m)]), metric, (by) => change({ by, matters: null }), { style: { width: "auto" } })),
      ranked.length > 1 && h("label", null, "Compared with ", select([["", `the best (${ranked[0].id})`], ...ranked.map((r) => [r.id, r.id])], app.query.against ?? "", (id) => change({ against: id || null }), { style: { width: "auto" } })),
      compared.some((c) => c.interval) && h("label", null, "Smallest difference that matters ", input(matters ?? "", { type: "number", min: 0, step: "any", placeholder: "any", style: { width: "6em" }, onchange: (event) => change({ matters: Number(event.target.value) > 0 ? event.target.value : null }) })),
      app.view.task !== "survival" && app.view.split && !app.view.split.stale && button("Make your own score…", () => makeScore(app, (name) => app.go("model", { ...app.query, by: name, choose: name })), "text"),
      Object.keys(mine).length > 0 && button("Your scores…", () => manageScores(app), "text"),
      button("Copy", () => copyTable(listed().columns, listed().rows), "text"),
      button("Excel", () => excel("Runs on the same rows", listed(), "runs", [["Rows", "Validation rows, the average over the folds"]]).catch((error) => toast(error.message, true)), "text", { title: "This list as an Excel file" }),
    ], seek, inList, unseen > 0 && h("p", null, `${plural(unseen, "hidden run")}. `, button("Show", () => change({ hidden: 1 }), "text")), !hiding && all.length > inSight.length && h("p", null, "Hidden runs are shown. ", button("Hide them again", () => change({ hidden: null }), "text")),
    cuts && h("p", null, "These runs say yes from different chances. To compare them fairly, train each with \"Say yes\" under More set to where the chosen score is best."),
    lacking.length > 0 && h("p", null, `${plural(lacking.length, "run")} without this score: ${lacking.map((r) => r.id).join(", ")}. `, button("Work it out", async () => {
      if (await app.run("score_runs", { run_ids: lacking.map((r) => r.id) }, `Work out ${metricName(metric)}`, { always: true })) app.reload();
    }, "text")),
    h("p", null, h("small", null, `${metricName(metric)}: ${aboutMetric(metric, own)}; ${direction(metric, own)}. Measured on validation ${ahead ? "windows" : "rows"}. ${others.length > 1 ? "A difference is only called clear when it holds for all these runs together. " : ""}When two runs cannot be told apart, prefer the simpler one.`)),
    ranked.length > 1 && !app.query.beside && h("p", null, button("Compare in detail", () => app.go("model", { ...app.query, run: current.id, beside: (ranked.find((r) => r.id !== current.id) ?? ranked[0]).id }), "text"), " What differs between two runs, and whether they go wrong on the same rows.")),
    app.query.beside && all.some((r) => r.id === app.query.beside && r.id !== current.id) ? await pairPart(app, all, current.id, app.query.beside, metric in current.summary ? metric : null, settingWords) : null,
    current.task === "forecasting" ? forecastDetail(app, current, metric) : detail(app, current, metric),
    other.length > 0 && fold(`${plural(other.length, "run")} on other rows, not comparable with these`, elsewhere),
  ].filter(Boolean);
}

const tagLine = (r) => tagsOf(r).length > 0 && h("small", { class: "differs row" }, tagsOf(r));

/** A search field over the lists of runs from eight runs on, and a tick for the favourites. The second value looks again. */
function finder(runs, trained, lists) {
  if (trained < 8) return [null, () => {}];
  const words = input("", { type: "search", "aria-label": "Find a run", placeholder: "Find by name, tag or note", oninput: () => sift() }), stars = checkbox(false, { onchange: () => sift() }), count = h("small", { role: "status" });
  const sift = () => {
    const fit = (r) => fits(r, words.value.trim()) && (!stars.checked || r.about.favourite), all = !words.value.trim() && !stars.checked;
    for (const list of lists) if (list) list.only(all ? null : (r) => r.baseline !== true && fit(r));
    count.textContent = all ? "" : `${runs.filter(fit).length} of ${plural(runs.length, "run")}`;
  };
  return [h("div", { class: "row" }, words, tick("Only favourites", stars), count), sift];
}

// ---- one run

function detail(app, run) {
  const { split_info: rows, explanation: why, curves } = run, mine = rows.evaluations.find((e) => e.run === run.id && e.scores);
  const keep = (title, text, scope = `Validation rows of split ${run.split.slice(0, 8)}`, notes = []) => (extra) => app.keep({ title: `${title}, run ${run.id}`, table: run.table, run: run.id, text, scope, notes: [...new Set([...run.notes, ...notes])], method: `${run.label}, ${plural(run.folds.length, "fold")}`, ...extra });
  const parts = [["What it relies on", {
    keep: keep("What the model relies on", "How much the score worsens when a column is shuffled."), svg: bars("What the model relies on", why.permutation.slice(0, 15).map((p) => ({ label: p.feature, value: p.importance, tip: `${num(p.importance, 3)} ± ${num(p.sd, 2)}` })), { format: (v) => num(v, 3) }),
    data: { columns: [{ key: "feature" }, { key: "importance", num: true }, { key: "sd", num: true }], rows: why.permutation }, note: `How much worse ${metricName(why.metric)} gets when a column is shuffled. Columns that say the same thing share their importance.${why.once ? ` This model has many columns, so ${plural(why.once, "column")} that seemed to matter least ${why.once === 1 ? "was" : "were"} shuffled only once.` : ""}`,
  }]];
  if (run.members) parts.push(...stackParts(run, keep));
  for (const one of [run, ...(run.members ?? [])]) if (one.learning && !run.network) parts.push(learningPart(one.learning, keep));
  if (run.task === "survival") parts.push(...survivalParts(run, keep), hazardPart(run, keep));
  else if (curves.calibration) {
    const c = curves.calibration, yes = nameOf(run, run.spec.target, (run.spec.labels ?? run.spec.classes)[1]), x = curves.confusion;
    const points = c.predicted.map((p, i) => ({ x: p, y: c.observed[i], tip: `Said ${pct(p)}\nhappened ${pct(c.observed[i])}\n${num(c.rows[i])} rows` }));
    const roc = curves.roc.false_positive_rate.map((f, i) => ({ x: f, y: curves.roc.true_positive_rate[i], tip: `False alarms ${pct(f)}\nfound ${pct(curves.roc.true_positive_rate[i])}` }));
    const rocCurve = { keep: keep("ROC curve", `AUC ${num(run.summary.roc_auc?.mean)}`), svg: curve("ROC curve", roc, { x: "False alarms", y: `Share of "${yes}" found` }), data: { columns: [{ key: "false_alarms", num: true }, { key: "found", num: true }], rows: roc.map((p) => ({ false_alarms: p.x, found: p.y })) }, note: `ROC curve, area ${num(run.summary.roc_auc?.mean, 3)}. The dashed line is guessing.` };
    parts.push(
      ["Predicted against what happened", { keep: keep("Predicted chance against what happened", "On the dashed line, a predicted 30% happens 30% of the time."), svg: curve("Predicted against observed", points, { x: `Predicted chance of "${yes}"`, y: "Share that happened" }), data: { columns: [{ key: "predicted", num: true }, { key: "observed", num: true }, { key: "rows", num: true }], rows: c.predicted.map((p, i) => ({ predicted: p, observed: c.observed[i], rows: c.rows[i] })) }, note: "On the dashed line, a predicted 30% happens 30% of the time." }],
      thresholdPart(run, keep), curves.handle ? limitPart(app, run, keep, (rows) => app.go("model", { run: run.id, reuse: 1, handle: rows })) : [`Right and wrong from ${pct(run.spec.threshold, 0)}`, [table([{ key: "a", label: "What happened", head: true }, { key: "yes", label: `Predicted ${yes}`, num: true }, { key: "no", label: `Predicted not ${yes}`, num: true }], [{ a: `Really ${yes}`, yes: x.true_positive, no: x.false_negative }, { a: `Really not ${yes}`, yes: x.false_positive, no: x.true_negative }], { label: "Right and wrong answers" }),
        h("p", null, h("small", null, `${yes} makes up ${pct(curves.prevalence)} of the validation rows. The best F1 is at ${pct(run.suggested_threshold)}.`))]],
      ["Finding yes without false alarms", curves.handle && curves.prevalence < 0.05 ? [h("small", null, `This picture looks kind when "${yes}" is rare.`), fold("Show the ROC curve", chart({ title: "ROC curve", ...rocCurve }))] : rocCurve]);
  }
  if (curves.classes) parts.push(...classParts(run, keep));
  if (run.range?.sizes) parts.push(likelyPart(run, keep));
  if (curves.places) parts.push(placesPart(run, keep));
  if (curves.residuals && run.spec.target_scale?.scale !== "lists") {
    const r = curves.residuals;
    parts.push(heldPart(run, keep), levelPart(run, keep), ["Where it is wrong", { keep: keep("Errors against predictions", "Actual minus predicted."), svg: scatterPlot("Errors against predictions", r.predicted.map((x, i) => ({ x, y: r.residual[i] })), { x: "Predicted", y: "Actual minus predicted" }, { zero: true }), data: { columns: [{ key: "predicted", num: true }, { key: "residual", num: true }], rows: r.predicted.map((predicted, i) => ({ predicted, residual: r.residual[i] })) }, note: "A curve or a funnel shape means the model misses something." }]);
  }
  const names = [...Object.keys(app.view.tables[run.table]?.types ?? {}), ...(app.view.tables[run.table]?.derived ?? [])].filter((c) => c !== run.spec.target && c !== run.spec.event?.column && !tellsApart(app.view.tables[run.table], c)), groups = h("div", null);
  let latest = 0;
  const by = select([["-", "Choose a column"], run.task !== "survival" && [WEAKEST, "Where is it weakest?"], ...names].filter(Boolean), "-", async (column) => {
    const mine = ++latest;
    if (column === "-") return groups.replaceChildren();
    if (column === WEAKEST) return weakest(app, run, groups, () => mine === latest);
    const r = await app.act("slices", { run_id: run.id, column });
    if (mine !== latest) return undefined;
    const title = `${metricName(r.metric)} by ${r.column}`, near = (g) => (g.range.low == null ? null : [g.range.low, g.range.high]);
    const said = (g) => (near(g) ? `${scoreText(r.metric, g.range.low)} to ${scoreText(r.metric, g.range.high)}` : g.range.note);
    const drawn = r.groups.filter((g) => g.range.score != null), bare = r.groups.filter((g) => !near(g)).map((g) => g.value);
    const columns = [{ key: "value", label: r.column, head: true }, { key: "rows", num: true }, { key: r.metric, label: metricName(r.metric), num: true, sort: true }, { key: "range", label: "95% range", render: said, wrap: true }, ...keyScores(r).filter((m) => m !== r.metric).map((m) => ({ key: m, label: metricName(m), num: true, sort: true }))];
    return groups.replaceChildren(drawn.length > 1 && r.all.score != null ? h("div", null, chart({ title, keep: async () => app.keep(await app.act("as_finding", { tool: "score_by_group", arguments: { run: run.id, column } })), data: { columns, rows: r.groups }, svg: intervals(title, drawn.map((g) => ({ label: g.value, estimate: g.range.score, interval: near(g), tip: `${scoreText(r.metric, g.range.score)}\n${said(g)}\n${plural(g.rows, "row")}` })), { zero: r.all.score, label: `${metricName(r.metric)}. The dashed line is the score of all rows.` }),
      note: "The lines are the 95% ranges. A group whose range crosses the dashed line may differ by chance only." })) : "",
    table(columns, r.groups, { label: `Scores by ${r.column}` }), bare.length > 0 && h("p", null, `Without a range, because they have too few rows or outcomes: ${brief(bare)}. Read their scores as a hint only.`), h("p", null, h("small", null, `Validation rows. ${higher(r.metric) ? "Higher" : "Lower"} is better. A group can also be harder to predict without a fault of the model: "Where is it weakest?" looks for the groups that could be predicted better.`)));
  }, { "aria-label": "Column", style: { width: "auto" } });
  const learned = run.model !== "baseline", many = learned && manyRows(app, run, keep), one = learned && oneRow(app, run, keep), column = learned && oneColumn(app, run, keep);
  const figures = h("div", { class: "pair" }, parts.filter(Boolean).map(([title, what]) => h("div", { class: "form" }, h("h3", null, title), Array.isArray(what) ? what : chart({ title, ...what }))));
  const fair = names.length > 0 && h("div", { class: "form" }, h("div", { class: "row" }, h("h3", null, "Is it equally good for everyone? Scores by"), by), groups);
  const curved = learned && modelCurves(app, run, keep, { unit: (scale) => unitOf(run, scale), named: (column, v) => nameOf(run, column, v), classes: several(run) ? run.spec.classes.map((c) => [c, nameOf(run, run.spec.target, c)]) : [] });
  const tried = triedSteps(app, run), found = searchFound(app, run, keep), enough = learned && moreRows(app, run), ruled = ["classification", "regression"].includes(run.task) && learned && app.view.tables[run.table] && answerRules(app, run), net = run.network && h("div", { class: "pair" }, networkSection(app, run, keep), howItLearned(app, run, keep));
  return h("section", { "data-run": run.id },
    h("header", null, h("h2", null, `Run ${run.id}, ${run.label}`), h("div", { class: "tools" },
      !mine && rows.rows.test > 0 && button("Score test rows…", () => scoreTest(app, run, rows), testRowsNext(app, run) ? "main" : "", { "data-does": "test" }), button("Register…", () => register(app, run), "", { "data-does": "register" }), h("a", { href: app.address("deploy", { model: `run:${run.id}` }) }, "Predict new rows"),
      more(button("Export…", () => exportRun(app, run)), h("a", { href: app.address("model", { run: run.id, reuse: 1 }), onclick: openPanel }, "Reuse settings")))),
    verdict(app, run),
    rowsGone(run),
    notesOf(run, app),
    !mine && run.open && notice("info", run.open),
    mine && h("div", { class: "form" }, testVerdict(mine), mine.held_range && h("p", null, `The ${run.range?.sizes ? "likely classes held the real one for" : "range held"} ${pct(mine.held_range.held)} of the test rows. They should be ${pct(mine.held_range.share, 0)}.`), h("p", null, `Scored on ${num(mine.rows)} test rows, ${when(mine.time)}${mine.by ? ` by ${mine.by}` : ""}.${mine.warning ? "" : " Expect about this on new rows of the same kind, with the same columns known at that moment."}`), mine.warning && notice("warn", mine.warning), run.open && notice("info", run.open),
      table([{ key: "m", label: "Score", head: true }, { key: "test", label: "Test rows", num: true, render: (r) => num(r.test) }, mine.simple && { key: "simple", label: "Simple guess, test rows", num: true, render: (r) => num(r.simple) }, { key: "validation", label: "Validation", num: true, render: (r) => num(r.validation) }].filter(Boolean), Object.keys(mine.scores).map((m) => ({ m: metricName(m), test: mine.scores[m], simple: mine.simple?.[m], validation: mine.validation[m] })), { label: "Scores on the test rows" })),
    run.beside?.length > 0 && besideParts(app, run, keep),
    allScores(run, run.task === "survival" ? "The same curve for all" : run.simple_guess ? "Simple guess" : "Always the average"),
    jumps([["What the search found", found], ["The network", net], ["The curves", curved], ["What it relies on, how right it is", figures], ["For everyone?", fair], ["Rules for the answers", ruled], ["Would more rows help?", enough], ["Categories without rows", tried], ["What drives the predictions", many], ["One row", one], ["One column", column]]),
    found, net, curved, figures, fair, ruled, enough, tried,
    run.model !== "baseline" && h("div", { class: "pair" }, many, measures(app, run)),
    run.model !== "baseline" && h("div", { class: "pair" }, one, column),
    run.members && run.members.map((m) => fold(`How the columns were prepared for: ${m.label}`, prepResult(m.preparation, run.spec.target, keepPrep(app, run.table, `${m.label}, in run ${run.id}`, "All rows the final model learned from", run.id), { app, run, member: m.model }))),
    run.preparation && fold("How the columns were prepared", prepResult(run.preparation, run.spec.target, keepPrep(app, run.table, `${run.label}, run ${run.id}`, "All rows the final model learned from", run.id), { app, run })),
    why.coefficients && fold("Coefficients", table([{ key: "term", label: "Term" }, why.coefficients[0]?.class != null && { key: "class", label: "Class" }, { key: "coefficient", label: "Coefficient", num: true, sort: true }], why.coefficients, { label: "Coefficients" }), h("small", null, why.coefficients[0]?.class != null && "Compared with the average of all classes. ", why.scaled ? `${SCALED[why.scaled] ?? SCALED.standard}, so sizes can be compared. For ranges and p-values, use Explore.` : "In the units of each column. For ranges and p-values, use Explore.")),
    run.trials.length > 1 && !run.tuning && fold(`${run.trials.length} settings tried`, trialResult(app, run, keep)),
    fold("Settings, time and memory", facts([["Table", run.table], ["Inputs", run.spec.features.join(", ")], run.spec.event && ["It happened when", eventWords(run.spec.event)], ["Split", `${rows.settings.strategy}, seed ${rows.settings.seed}, ${run.split.slice(0, 8)}`], ["Trained", when(run.created)], run.learning?.batch_size && ["Rows per step", num(run.learning.batch_size)], run.averaged && ["Average of", `${run.averaged.seeds.length} models, seeds ${run.averaged.seeds[0]} to ${run.averaged.seeds.at(-1)}${run.averaged.trees ? `, with ${run.averaged.trees.join(", ")} trees` : ""}`], ["Device", `${run.device.name ?? run.device.actual}${run.device.reason ? ` (${run.device.reason})` : ""}`], ["Time and memory", `${num(run.seconds)} s, ${num(run.peak_memory_mb)} MB`]]), h("pre", null, JSON.stringify({ params: run.spec.params, prep: run.spec.prep, threshold: run.spec.threshold }, null, 1))));
}

/** How a run does against those trained beside it, on the same rows and folds. */
function besideParts(app, run, keep) {
  const spot = h("div", { class: "form", role: "status" }, h("small", null, "Comparing with the runs beside it…")), up = higher(run.metric, run.spec.metrics?.[run.metric]);
  const verdict = (c) => {
    if (!c.difference) return "No difference";
    const better = c.difference > 0 === up;
    if (c.chosen_here) return `${better ? "Better" : "Worse"}, but the ${better ? "" : "other "}run won a search on these rows, so it may be luck`;
    if (c.clear) return better ? "Clearly better" : "Clearly worse";
    return c.interval ? "No clear difference" : `Better in ${c.better_folds} folds`;
  };
  const changed = (c) => {
    const other = app.view.runs.find((r) => r.id === c.run), mine = app.view.runs.find((r) => r.id === run.id), words = other && mine ? whatDiffers(mine, other, c.drawing ? ["network", ...Object.keys(mine.settings.params), ...Object.keys(other.settings.params)].filter((k) => k === "network" || k.includes(".")) : []) : "";
    return [...(c.drawing ? drawingDiffers(app, run.network.graph, c.drawing) : []), words].filter(Boolean).join(", ") || (c.as === "tree" ? "another kind of model" : "nothing");
  };
  app.act("beside", { run_id: run.id }).then(({ beside }) => {
    if (!beside.length) return spot.remove();
    const found = beside.filter((c) => c.interval), ends = found.reduce(([low, high], c) => [Math.min(low, c.interval[0]), Math.max(high, c.interval[1])], [0, 0]);
    const name = metricName(run.metric), title = "Compared with the runs beside it", about = `${name}, ${up ? "higher" : "lower"} is better, on the same validation rows. Without a clear difference, prefer the simpler or quicker one.`;
    const add = () => keep(title, about)({
      columns: [{ key: "run", label: "Compared with" }, { key: "changed", label: "What was changed" }, { key: "verdict", label: "Verdict" }, { key: "difference", label: "Difference", num: true }, { key: "range", label: "95% range" }, { key: "score", label: name, num: true }, { key: "theirs", label: `${name}, the other`, num: true }, { key: "seconds", label: "Seconds", num: true }, { key: "their_seconds", label: "Seconds, the other", num: true }],
      rows: beside.map((c) => ({ run: `Run ${c.run}, ${c.label}`, changed: changed(c), verdict: verdict(c), difference: c.difference, range: c.interval ? range(c.interval) : "", score: c.score.mean, theirs: c.their_score.mean, seconds: c.seconds, their_seconds: c.their_seconds })),
    });
    return spot.replaceChildren(h("div", { class: "row" }, h("h3", null, "Is it better?"), button("Add to report", add, "text")), table([
      { key: "run", label: "Compared with", head: true, wrap: true, render: (c) => [h("a", { href: app.address("model", { ...app.query, reuse: null, run: c.run }) }, `Run ${c.run}`), ` ${c.label}`, h("small", { class: "differs" }, `What was changed: ${changed(c)}`)] },
      { key: "verdict", label: "Verdict", wrap: true, render: verdict },
      { key: "difference", label: "Difference and 95% range", render: (c) => (c.interval ? h("span", { class: "row" }, rangeMark(c.difference, c.interval, ends), h("span", null, `${num(c.difference, 3)} (${range(c.interval)})`)) : num(c.difference, 3)) },
      { key: "scores", label: metricName(run.metric), render: (c) => `${scoreText(run.metric, c.score.mean)} instead of ${scoreText(run.metric, c.their_score.mean)}` },
      { key: "time", label: "Time", render: (c) => (Math.max(c.seconds, c.their_seconds) < 10 ? "a few seconds each" : `${num(c.seconds, 3)} s instead of ${num(c.their_seconds, 3)} s`) },
    ], beside, { label: "Compared with the runs beside it" }), h("small", null, about));
  }).catch((error) => spot.replaceChildren(problem(error)));
  return spot;
}

const LEVELS = { stop: "Do not use yet", care: "Read with care", know: "Good to know" };
/** Whether a run may have seen the answer, and then what it is worth. A question that is open comes before any score. */
function verdict(app, run) {
  const open = run.suspects.filter((s) => !s.out);
  const answered = (columns, action, params, said) => async () => {
    await app.act(action, { table: run.table, ...params, revision: app.view.revision });
    if (said) toast(said);
    app.go("model", { ...app.query, run: run.id, reuse: action === "roles" ? 1 : app.query.reuse });
  };
  const { target } = run.spec, someNot = () => {
    const late = checks("Known only afterwards", run.relies, run.relies.length === 1 ? run.relies : []);
    const { close } = dialog(`Which do you not know before ${target}?`, form("Save", async () => {
      const out = late.chosen, known = run.relies.filter((c) => !out.includes(c));
      if (!out.length) throw new Error("Tick at least one, or close this and answer yes.");
      let { revision } = app.view;
      if (known.length) {
        await app.act("known_before", { table: run.table, columns: known, revision });
        await app.menu();
        ({ revision } = app.view);
      }
      await app.act("roles", { table: run.table, roles: Object.fromEntries(out.map((c) => [c, "ignore"])), revision });
      close();
      toast(`${brief(out)} ${out.length > 1 ? "are" : "is"} left out from now on. Train again to see what the model can do without ${out.length > 1 ? "them" : "it"}.`);
      app.go("model", { ...app.query, run: run.id, reuse: 1 });
    }, h("p", null, "What you tick is left out of new models. The others are noted as known before."), late), [closer("Cancel")]);
  };
  const relied = run.relies?.length > 0 && h("ul", { class: "found" }, reliesQuestion(target, run.relies, () => answered(run.relies, "known_before", { columns: run.relies }, "Saved.")(), someNot));
  return [open.length > 0 && h("ul", { class: "found" }, leakQuestions(run.spec.target, open, (columns) => answered(columns, "known_before", { columns }, "Saved.")(),
    (columns) => answered(columns, "roles", { roles: Object.fromEntries(columns.map((c) => [c, "ignore"])) }, `${brief(columns)} is left out from now on. Train again to see what the model can do without it.`)())),
    vouched(run.spec.target, run.known_before.filter((c) => run.spec.features.includes(c)), (columns) => answered(columns, "known_before", { columns, known: false })()),
    worth(app, run), relied];
}

/** What a run is worth, with the way into the report. The words come from summary.py, which every door uses. */
export function worth(app, run) {
  const { lead, more: rest } = run.verdict;
  return h("div", { class: "form" }, h("p", { class: "lead" }, lead), rest && h("p", null, rest), h("div", { class: "row" }, button("Add to report…", () => addResult(app, run), "text", { "data-does": "result" }), noteButton(app, run)), written(run));
}

const PARTS = [["tested", "How it was tested"], ["scores", "Scores beside the simple guess"], ["runs", "Other runs on the same rows"], ["columns", "What it relies on"], ["needs", "Columns that new rows need"]];
/** The whole result of a run for the report. The cautions always go along. */
export function addResult(app, run) {
  const ticks = PARTS.map(([key, words]) => [key, checkbox(true), words]);
  const { close } = dialog(`Add run ${run.id} to the report`, form("Add to report", async () => {
    const result = await app.act("summary", { run: run.id, parts: ticks.filter(([, box]) => box.checked).map(([key]) => key) });
    await app.keep(result);
    close();
  }, h("p", null, "The verdict in words and its cautions, with:"), h("div", null, ticks.map(([, box, words]) => tick(words, box)))), [closer("Cancel")]);
}

/** The cautions of a run: at most three in sight, the most serious first. What the verdict or a question says is left out. */
export function notesOf(run, app) {
  const asked = run.suspects?.some((s) => !s.out);
  const found = run.cautions.filter((c) => !(c.about === "leak" && asked) && !(app && ["relies", "expected"].includes(c.about))).map((c) => (c.about === "worse" ? { ...c, text: c.text.replace(/^By .+?, this model is not better than .+?\.(\s+|$)/, "") } : c)).filter((c) => c.text);
  const say = (c) => [h("b", null, `${LEVELS[c.level]}: `), c.text], first = found.slice(0, 3), rest = found.slice(3), far = app && found.some((c) => c.text.endsWith("Set limits for extreme numbers."));
  return found.length > 0 && notice("warn", first.length === 1 ? say(first[0]) : list(first.map(say)), rest.length > 0 && fold(plural(rest.length, "more note"), list(rest.map(say))), far && button("Limit far outliers…", () => app.go("model", { run: run.id, reuse: 1, limits: 1 }), "text"));
}

/** What one step of a number is, behind a coefficient. */
const SCALED = { standard: "Numbers were scaled first by their average and spread", robust: "Numbers were scaled first by their middle and quartiles", minmax: "Numbers were scaled first from lowest to highest" };

/** A setting of a model and its value in plain words. */
const settingWords = (name, value) => [(SETTINGS[name] ?? SETTING[name] ?? name).split(",")[0], CHOICE[value] ?? value];

/** What one run did otherwise than another, in a few words. */
function whatDiffers(run, other, except = []) {
  const a = run.settings, b = other.settings, same = (x, y) => JSON.stringify(x) === JSON.stringify(y), out = [];
  const less = b.features.filter((f) => !a.features.includes(f)), more = a.features.filter((f) => !b.features.includes(f)), some = (names) => (names.length > 2 ? plural(names.length, "column") : names.join(" and "));
  if (less.length) out.push(`without ${some(less)}`);
  if (more.length) out.push(`with ${some(more)}`);
  if (run.model === other.model) {
    const keys = [...new Set([...Object.keys(a.params), ...Object.keys(b.params)])].filter((k) => !except.includes(k) && !same(a.params[k], b.params[k]));
    out.push(...keys.slice(0, 3).map((k) => `${(SETTINGS[k] ?? SETTING[k] ?? k).split(",")[0].toLowerCase()} ${k in a.params ? CHOICE[a.params[k]] ?? a.params[k] : "as drawn"}`), ...(keys.length > 3 ? [`${keys.length - 3} more settings`] : []));
  }
  if (!same(a.prep, b.prep)) out.push("the preparation");
  if ((a.calibrate ?? "no") !== (b.calibrate ?? "no")) out.push({ yes: "chances always corrected", no: "chances not corrected", auto: "chances corrected when outcomes or rows are weighted, or rows made up" }[a.calibrate ?? "no"]);
  if (a.learn_weight !== b.learn_weight) out.push(a.learn_weight ? "learned with the weights" : "learned without the weights");
  if (!same(a.smote ?? null, b.smote ?? null)) out.push(a.smote ? `made-up rows${b.smote ? `, ${pct(a.smote.share, 0)} and ${plural(a.smote.neighbours, "neighbour")}` : ""}` : "no made-up rows");
  if (!same(a.directions ?? {}, b.directions ?? {})) out.push(Object.keys(a.directions ?? {}).length ? Object.entries(a.directions).map(([c, way]) => `${c} only ${way}`).join(", ") : "no directions");
  if ((a.seeds ?? 1) !== (b.seeds ?? 1)) out.push(a.seeds > 1 ? `average of ${a.seeds} models` : "a single model");
  if (scaleWords(a) !== scaleWords(b)) out.push(scaleWords(a));
  if (a.seed !== b.seed) out.push(`seed ${a.seed}`);
  return out.join(", ");
}

const WEAKEST = " weakest"; // no column starts with a space
/** The groups that could be predicted better, and below them those that are only harder. weak.py works them out. */
async function weakest(app, run, holder, wanted) {
  const look = async (again) => {
    holder.replaceChildren(h("p", null, "Looking for weak spots…"));
    try {
      const found = await app.run("weak_spots", { run_id: run.id, smallest: Number(least.value) || 50, again }, `Weak spots of run ${run.id}`, { always: true });
      if (!wanted()) return;
      if (found) show(found);
      else holder.replaceChildren(button("Look for weak spots", () => look(false)));
    } catch (error) {
      if (wanted()) holder.replaceChildren(problem(error));
    }
  };
  const least = input(50, { type: "number", min: 10, step: 1, required: true, style: { width: "6em" } });
  const lines = (groups) => h("ul", null, groups.map((g) => h("li", null, g.sentence)));
  const show = (r) => {
    least.value = r.asked.smallest;
    const keep = button("Add to report", async () => app.keep(await app.act("as_finding", { tool: "find_weak_spots", arguments: { run: run.id, ...r.asked } })), "text");
    holder.replaceChildren(h("div", { class: "form", "data-does": "weak" }, h("p", { class: "lead" }, r.sentence), r.weak.length > 0 && lines(r.weak),
      r.harder.length > 0 && h("div", { class: "form" }, h("h4", null, "Only harder to predict"), lines(r.harder)),
      r.made && h("p", null, h("small", null, `Looked at ${plural(r.groups_tried, "group")} of ${plural(r.columns.length, "column")} on ${num(r.rows)} validation rows. One half picks the worst groups, the other half says whether a correction helps. That none is found does not mean that there is none, and a group that is harder to predict proves neither a mistake nor unfairness.${r.findable_words ? ` ${r.findable_words}` : ""}`)),
      r.made && fold("Look with other settings", form("Look again", () => look(false), field("Smallest group", least, "Rows in each half of the validation rows."))), r.made && h("div", { class: "tools" }, keep)));
  };
  const before = await app.act("kept_weak_spots", { run_id: run.id });
  if (!wanted()) return;
  if (before) show(before);
  else await look(false);
}

/** Would more rows help? The scores of the run when it learns from parts of its rows. more_rows.py works them out. */
function moreRows(app, run) {
  const holder = h("div", { class: "form", "data-does": "more-rows" });
  const ask = () => h("div", { class: "form" }, h("p", null, "The model learns again from an eighth, a quarter and half of its rows. That takes about twice as long as training it once."), h("div", { class: "tools" }, button("Find out", () => look(false))));
  const look = async (again) => {
    try {
      const found = await app.run("more_rows", { run_id: run.id, again }, `More rows for run ${run.id}`, { always: true });
      if (found) show(found);
    } catch (error) {
      holder.replaceChildren(problem(error), ask());
    }
  };
  const show = (r) => {
    const title = "Score by number of rows", name = metricName(r.metric), keep = async () => app.keep(await app.act("as_finding", { tool: "would_more_rows_help", arguments: { run: run.id, ...r.asked } }));
    const points = r.steps.map((s) => ({ label: num(s.rows), value: s.mean, low: s.mean - s.sd, high: s.mean + s.sd, tip: `${name} ${num(s.mean)} ± ${num(s.sd)} between folds` }));
    holder.replaceChildren(h("p", { class: "lead" }, r.sentence),
      r.steps.length > 1 && chart({ title, keep, svg: line(title, points, { x: r.kept === "newest" ? "Newest rows it learned from" : "Rows it learned from", y: name }), data: { columns: [{ key: "rows", label: "Rows", num: true }, { key: "mean", label: name, num: true }, { key: "sd", label: "Between folds ±", num: true }], rows: r.steps },
        note: `${r.higher_is_better ? "Higher" : "Lower"} is better. Each step doubles the rows, and all steps score the same left-out rows. The band is the usual difference between folds. This speaks of more rows of the same kind, not of rows from another place or time.` }));
  };
  holder.replaceChildren(ask());
  app.act("kept_more_rows", { run_id: run.id }).then((before) => before && show(before), () => {});
  return h("div", { class: "form" }, h("h3", null, "Would more rows help?"), holder);
}

/** A few scores say enough about a group: the chosen one, one's own, and the best known. */
function keyScores({ metric, groups }) {
  const usual = ["accuracy", "balanced_accuracy", "precision", "recall", "f1", "f1_macro", "log_loss", "roc_auc", "roc_auc_macro", "rmse", "mae", "median_ae", "r2", "concordance", "concordance_within", "auc_by_time", "brier_integrated", "ndcg", "hit_rate"], all = new Set(groups.flatMap((g) => Object.keys(g)));
  const known = [...all].filter((m) => !["value", "rows", metric].includes(m) && (usual.includes(m) || metricName(m) === m));
  return [metric, ...known].filter((m) => all.has(m));
}

/** Columns with a value of their own in almost every row. Scores by such a column would be scores of single rows. */
const tellsApart = ({ roles, types }, c) => roles[c] === "id" || (!roles[c] && (namesRows(c) || isType(types[c], "text")));

/** What a search found, for models and forecasts. False for a run without a search. */
export function searchFound(app, run, keep) {
  if (!run.tuning) return false;
  const models = run.task === "forecasting" ? app.info.forecasters : app.info.models;
  const setting = (name) => (run.network && !name.startsWith("prep.") ? networkSetting(app, run.network.graph, name) : name.endsWith("target.scale") ? "Scale of the target" : name.startsWith("prep.") ? `Preparation: ${name.slice(5).replaceAll("_", " ")}` : name.includes(".") ? `${setting(name.split(".")[1])} (${models[name.split(/[.:]/)[0]].label.split(" (")[0]}${name.split(".")[0].includes(":") ? `, ${name.split(".")[0].split(":")[1]}` : ""})` : (SETTINGS[name] ?? name).split(",")[0]);
  const go = () => goOn(app, run.id, { title: `Continue the search of run ${run.id}`, task: run.task, model: run.tuning.auto ? "auto" : kindOf(run), space: run.tuning.auto ? null : run.tuning.space[kindOf(run)], names: Object.fromEntries(Object.keys(run.tuning.space[kindOf(run)] ?? {}).map((k) => [k, setting(k)])) }, (made) => app.go("model", { run: made.id }));
  return h("div", { class: "form" }, h("header", null, h("h3", null, `What the search found in ${plural(run.trials.length, "trial")}`), run.path && h("div", { class: "tools" }, button("Continue this search…", go))), searchResult(run, keep, { label: (m) => { const [key, number] = m.split(":"); return `${models[key]?.label.split(" (")[0] ?? key}${number ? `, ${number}` : ""}`; }, setting, pick: trialChoice(app, run) }));
}

/** For a search that was stopped or cut off: go on where it was. `job` is null when it is about a run. */
export const goesOn = (app, old) => old?.goes_on && [" ", button("Continue this search…", () => goOn(app, old.id, { title: "Continue the search that was stopped", task: app.view.task, model: "auto", stopped: true }, (made) => app.go("model", { run: made.id })), "text")];

/** Settings of a trial by name. The ones of the preparation have "prep." in front, as on the command line. */
const settingsOf = (t) => ({ ...t.params, ...Object.fromEntries(Object.entries(t.prep ?? {}).map(([k, v]) => [k === "target.scale" ? k : `prep.${k}`, v])) });
/** The values of each preparation setting that a run tried. */
function triedPreps(run) {
  const out = {};
  for (const t of run?.trials ?? []) for (const [k, v] of Object.entries(t.prep ?? {})) (out[k] ??= []).push(v);
  return out;
}

/** Every trial in a table, and which value of each setting did well. */
function trialResult(app, run, keep) {
  const rows = run.trials.map((t) => ({ ...settingsOf(t), trial: t.trial, mean: t.mean, sd: t.sd, first: t.first_fold })), done = rows.filter((r) => r.mean != null), keys = Object.keys(settingsOf(run.trials[0])), name = metricName(run.metric);
  const pick = trialChoice(app, run), differ = keys.filter((k) => new Set(rows.map((r) => String(r[k]))).size > 1), title = "Score by setting", words = (v) => (v === true ? "yes" : v === false ? "no" : String(v));
  const lanes = differ.flatMap((k) => [...new Map(done.map((r) => [String(r[k]), r[k]])).values()].map((v) => ({ label: `${k.replace("prep.", "")} = ${words(v)}`, points: done.filter((r) => String(r[k]) === String(v)).map((r) => ({ x: r.mean, tone: r.trial === run.best_trial ? "--c2" : "--c1", tip: `Trial ${r.trial}: ${num(r.mean)} ± ${num(r.sd)}\n${differ.map((d) => `${d.replace("prep.", "")} = ${words(r[d])}`).join("\n")}` })) })));
  return h("div", { class: "form" }, lanes.length > 0 && lanes.length <= 40 && chart({ title, keep: keep(title, `${plural(done.length, "trial")} on the same folds.`), legend: legendOf([["A trial", "--c1"], ["The best trial", "--c2"]]), svg: swarm(title, lanes, name, { zero: false }), data: { columns: [{ key: "trial", label: "#", num: true }, ...differ.map((key) => ({ key })), { key: "mean", label: name, num: true }], rows: done }, note: `Each line holds every trial with that value. ${run.metric === "bias" ? "Closest to 0" : higher(run.metric, run.spec.metrics?.[run.metric]) ? "Further right" : "Further left"} is better. When two lines look alike, the setting matters little. Between folds the best trial varies by ±${num(rows.find((r) => r.trial === run.best_trial)?.sd)}, so smaller gaps can be luck.` }),
    done.length < rows.length && h("small", null, `${plural(rows.length - done.length, "trial")} stopped after the first fold, because others did better there. The table shows their score on that fold.`),
    pick.node,
    table([pick.column, ...(keys.length <= 8 ? keys : differ).map((key) => ({ key, num: true, sort: true, render: (t) => words(t[key]) })), { key: "mean", label: name, num: true, sort: true, render: (t) => (t.mean == null ? `stopped at ${num(t.first)}` : num(t.mean)) }, { key: "sd", label: "±", num: true, render: (t) => (t.sd == null ? "" : num(t.sd)) }], rows, { label: "Settings tried", picked: (t) => t.trial === run.best_trial }));
}

/** How much each model counts in a stack, and whether the stack beats its own models. */
function stackParts(run, keep) {
  const name = metricName(run.metric), up = higher(run.metric, run.spec.metrics?.[run.metric]), of = (r) => r.summary[run.metric]?.mean;
  const members = [...run.members].sort((a, b) => b.share - a.share);
  const rows = [{ label: "The stack", summary: run.summary, stack: true }, ...run.members, { label: run.task === "survival" ? "The same curve for all" : `Always ${guessed(run.simple_guess?.[run.metric])}`, summary: run.baseline }].filter((r) => of(r) != null).sort((a, b) => (up ? of(b) - of(a) : of(a) - of(b)));
  const ahead = rows[0].stack ? "" : ` ${rows[0].label} alone scores better here, and it is simpler.`;
  const about = `Each model gets the score it has when it is trained alone on the same rows. ${up ? "Higher" : "Lower"} is better.`;
  const shares = run.spec.params.combine === "average" ? "Every model counts the same." : "Learned from training rows that the models had not seen. A model with a small share adds little and could be left out.";
  return [
    ["How much each model counts", { keep: keep("How much each model counts", shares), svg: bars("How much each model counts", members.map((m) => ({ label: m.label, value: m.share, tip: `${pct(m.share)}, from ${pct(Math.min(...m.shares))} to ${pct(Math.max(...m.shares))} over the folds` })), { format: (v) => pct(v, 0) }),
      data: { columns: [{ key: "label", label: "Model" }, { key: "share", label: "Share", num: true, render: (m) => pct(m.share) }, { key: "low", label: "Lowest fold", num: true, render: (m) => pct(m.low) }, { key: "high", label: "Highest fold", num: true, render: (m) => pct(m.high) }], rows: members.map((m) => ({ label: m.label, share: m.share, low: Math.min(...m.shares), high: Math.max(...m.shares) })) }, note: `Average over the folds. ${shares}` }],
    ["Is the stack better than its models?", { keep: keep("The stack next to its models", about), svg: bars("The stack next to its models", rows.map((r) => ({ label: r.label, value: of(r), tone: r.stack ? "--c2" : "--c1", tip: `${name} ${num(of(r))} ± ${num(r.summary[run.metric].sd, 2)}` })), { format: (v) => num(v, 3) }),
      data: { columns: [{ key: "label", label: "Model" }, { key: "score", label: name, num: true }, { key: "sd", label: "±", num: true }], rows: rows.map((r) => ({ label: r.label, score: of(r), sd: r.summary[run.metric].sd })) }, note: `${name} on validation rows, best first. ${about}${ahead}` }],
  ];
}

/** What an advice changes, such as "size of a step 0.0003 instead of 0.001". */
export const insteadOf = (app, { change, now }, graph) => Object.entries(change).map(([p, v]) => `${(SETTINGS[p]?.split(",")[0] ?? networkSetting(app, graph, p)).toLowerCase()} ${networkValue(v)} instead of ${networkValue(now[p])}`).join(", ");
const networkValue = (v) => (typeof v === "string" ? bendName(v) : plain(v));
const plain = (v) => (typeof v === "number" ? v.toLocaleString("en-US", { maximumSignificantDigits: 6 }) : String(v));

/** How the training of a drawn network went: a verdict, one thing to try next, and its curves. Runs from before the verdict have only the first curve. */
export function howItLearned(app, run, keep) {
  const { learning, training_advice: advice } = run, tried = Object.entries(advice?.change ?? {}).map(([p, v]) => `Try ${(SETTINGS[p]?.split(",")[0] ?? networkSetting(app, run.network.graph, p)).toLowerCase()} ${networkValue(v)} instead of ${networkValue(advice.now[p])}`).join(", "), [title, what] = learningPart(learning, (name, text, ...more) => keep(name, [advice?.said, tried && `${tried}.`, text].filter(Boolean).join(" "), ...more)), change = Object.entries(advice?.change ?? {});
  const detail = (name, key, y, about) => {
    const points = learning[key].map((v, i) => ({ x: i + 1, y: v }));
    return chart({ title: name, keep: keep(name, about), svg: lines(name, [{ name, tone: "--c1", points }], { x: "Rounds through the training rows", y, head: (i) => `Round ${i}` }), data: { columns: [{ key: "round", label: "Round", num: true }, { key: "value", label: y, num: true }], rows: points.map((p) => ({ round: p.x, value: p.y })) }, note: about });
  };
  return h("div", { class: "form" }, h("h3", null, title),
    run.because && h("p", null, "This run follows what ", h("a", { href: app.address("model", { run: run.because.run }) }, `run ${run.because.run}`), ` said: “${run.because.said}” It used ${insteadOf(app, run.because, run.network.graph)}.`),
    advice && h("p", null, advice.said),
    change.length > 0 && h("p", null, button(tried, () => {
      app.go("model", { run: run.id, reuse: 1, advised: 1 });
      openPanel();
    })),
    chart({ title, ...what }),
    learning.step_size && fold("Step size and gradient",
      detail("Size of a step", "step_size", "Size of a step", "How far the weights move at each step. It is called the learning rate."),
      detail("Length of the gradient", "gradient", "Length, average of the round", `How strongly the errors pull on the weights. ${Number(run.spec.params.gradient_limit ?? 1) ? `${pct(learning.limited, 0)} of the steps were longer than the limit of ${plain(run.spec.params.gradient_limit ?? 1)} and were shortened.` : "It had no limit."}`)));
}

/** The error while trees were added, on the rows they learned from and on those left out. */
function treesPart({ training, validation, best, ended, first_of: several }, keep) {
  const title = "When the trees stopped", every = Math.ceil(training.length / 300), kept = (i) => i % every === 0 || i === best - 1 || i === training.length - 1;
  const line = (name, tone, values) => ({ name, tone, points: values.map((v, i) => ({ x: i + 1, y: v })).filter((_, i) => kept(i)) });
  const series = [line("Rows it learned from", "--c1", training), line("Rows left out", "--c2", validation)];
  const text = `Stopped at ${plural(best, "tree")}, where the error on left-out rows is lowest. ${ended === "patience" ? "More trees only learn their own rows by heart." : "That is close to the most it was allowed to grow."} Then it learned from all rows with ${plural(best, "tree")}.${several ? ` This is the first of ${several} averaged models.` : ""}`;
  return [title, { keep: keep(title, text, "Part of the training rows was left out to watch the error"), svg: lines(title, series, { x: "Trees", y: "Error it learns to lower", head: (i) => plural(i, "tree") }, { x: best, text: `stopped at ${best}` }), legend: legendOf(series.map((one) => [one.name, one.tone])),
    data: { columns: [{ key: "trees", label: "Trees", num: true }, { key: "training", label: "Rows it learned from", num: true }, { key: "validation", label: "Rows left out", num: true }], rows: training.map((v, i) => ({ trees: i + 1, training: v, validation: validation[i] })) }, note: text }];
}

/** The error of a neural network, round by round. */
export function learningPart(learning, keep) {
  if (learning.unit === "trees") return treesPart(learning, keep);
  const { training, validation, best, error, refitted } = learning;
  const title = "How the network learned", y = { log_loss: "Log loss", focal_loss: "Focal loss", percentage_error: "Error in percent", poisson_error: "Poisson loss", tweedie_error: "Tweedie loss", absolute_error: "Absolute error (scaled target)", huber_error: "Error, extreme ones count less (scaled target)", quantile_error: "Error of the level (scaled target)" }[error] ?? "Squared error (scaled target)";
  const line = (name, tone, values) => ({ name, tone, points: values.map((v, i) => ({ x: i + 1, y: v })) });
  const series = [line("Rows it learned from", "--c1", training), line("Rows left out", "--c2", validation)];
  const text = `${best < training.length ? `The network stops learning after round ${best}, where the error on left-out rows is lowest. After that it only learns its own rows by heart.` : "The error on left-out rows is lowest in the last round."} A wide gap between the lines means too few rows, or too large a network.${refitted ? " At the end it learned once more from all rows, for as many rounds." : ""}`;
  return [title, { keep: keep(title, text, "Part of the training rows was left out to watch the error"), svg: lines(title, series, { x: "Rounds through the training rows", y, head: (i) => `Round ${i}` }, { x: best, text: `stopped at ${best}` }), legend: legendOf(series.map((one) => [one.name, one.tone])),
    data: { columns: [{ key: "round", label: "Round", num: true }, { key: "training", label: "Rows it learned from", num: true }, { key: "validation", label: "Rows left out", num: true }], rows: training.map((v, i) => ({ round: i + 1, training: v, validation: validation[i] })) }, note: text }];
}

const said = (run, v) => (run.task === "classification" ? pct(v) : run.task === "survival" ? `${num(v, 3)} times the usual risk` : num(v));
/** The same for one column followed over its values, and for the largest errors: for survival these are chances by the chosen time. */
const saidBy = (run, v) => (run.task === "survival" && !riskOnly(run.spec) ? pct(v) : said(run, v));
const answerName = (run, outcome = (run.spec.labels ?? run.spec.classes)?.[1]) => (run.task === "classification" ? `Chance of "${nameOf(run, run.spec.target, outcome)}"` : run.task === "survival" ? "Risk" : `Predicted ${run.spec.target}`);
const answerBy = (run, outcome) => (run.task === "survival" && !riskOnly(run.spec) ? `Chance that it has happened by ${num(run.spec.times[0])}` : answerName(run, outcome));
const several = (run) => run.spec.classes?.length > 2;

const unitOf = (run, scale) => ({ "log-odds": "log-odds", chance: "chance", score: "score", log: "logarithm", both_sides: `${run.spec.target} on a scale for both sides of 0`, share: `log-odds of ${run.spec.target}`, risk: "logarithm of the risk", target: run.spec.target })[scale];
/** The name that a run kept for a code, or the value itself. */
export const nameOf = (run, column, v) => run.codes?.[column]?.names[v] ?? v;
const wordOf = (v) => (v == null ? "blank" : typeof v === "boolean" ? (v ? "yes" : "no") : num(v));

/** SHAP values of many rows: as dots, as a clustermap, or against the values of one column. */
function manyRows(app, run, keep) {
  const result = h("div", { class: "form" }, h("p", null, "Calculating…"));
  const loaded = new Map(); // one answer per class
  let latest = 0;
  const load = (key) => {
    if (!loaded.has(key)) loaded.set(key, app.act("explain_rows", { run_id: run.id, outcome: key }).catch((error) => { loaded.delete(key); throw error; }));
    return loaded.get(key);
  };
  const views = {
    dots(r, unit, about) {
      const title = "How each column pushes predictions", shown = r.features.filter((f) => f.pushes && f.average_push > 0).slice(0, 12);
      if (!shown.length) return [h("p", null, "No column changes the prediction.")];
      const tone = (level) => (level == null ? "--c-rest" : level < 1 / 3 ? "--c1" : level > 2 / 3 ? "--c2" : "--c-rest");
      const lanes = shown.map((f) => ({ label: f.feature, points: f.pushes.map((push, i) => ({ x: push, tone: tone(f.levels?.[i]), tip: `${f.feature} = ${wordOf(nameOf(run, f.feature, f.values[i]))}\npush ${num(push, 3)}\n${name(r, i)}` })) }));
      const text = `Every dot is a row. Right of the line, the column raises ${about}; left of it, the column lowers it.`;
      return [chart({ title, keep: keep(title, text, scope(r), r.notes), svg: swarm(title, lanes, `Push (${unit})`), legend: legendOf([["Low value", "--c1"], ["Middle value, or a label: point at a dot", "--c-rest"], ["High value", "--c2"]]),
        data: { columns: [{ key: "feature", label: "Column" }, { key: "average_push", label: `Average size (${unit})`, num: true, sort: true }, { key: "direction", label: "Value against push (−1 to 1)", num: true }], rows: r.features }, note: `${text} ${from(r)}` }),
        ...shown.filter((f) => f.kind === "label").slice(0, 3).map((f) => h("p", null, button(`Show the labels of ${f.feature}`, () => {
          [view.value, column.value] = ["column", f.feature];
          draw();
        }, "text")))];
    },
    map(r, unit, about) {
      if (!r.map) return [h("p", null, "No column changes the prediction.")];
      const title = "Rows with the same reasons", m = r.map, sizes = m.values.flat().map(Math.abs).sort((a, b) => a - b), limit = sizes[Math.floor(0.98 * (sizes.length - 1))] || sizes.at(-1);
      const text = `Every line is a row. Blue raises ${about}, orange lowers it. Rows that get their prediction for the same reasons sit together, and so do columns that push the same rows the same way.`;
      const data = { columns: [{ key: "row", label: run.spec.id ?? "Row" }, { key: "prediction", label: answerName(run, r.outcome ?? undefined), num: true }, ...m.columns.map((c, j) => ({ key: `c${j}`, label: c, num: true }))], rows: m.rows.map((at, i) => ({ row: r.ids[at] ?? r.rows[at], prediction: r.predictions[at], ...Object.fromEntries(m.columns.map((_, j) => [`c${j}`, m.values[i][j]])) })) };
      return [chart({ title, keep: keep(title, text, scope(r), r.notes), data, svg: heatmap(title, m, { limit, rowLabels: false, scaleLabel: `push (${unit})`, tip: (i, j) => `${name(r, m.rows[i])}: ${said(run, r.predictions[m.rows[i]])}\n${m.columns[j]} = ${wordOf(r.features.find((f) => f.feature === m.columns[j]).values[m.rows[i]])}\npush ${num(m.values[i][j], 3)}` }), note: `${text} ${plural(m.rows.length, "row")} shown. ${from(r)}` })];
    },
    column(r, unit, about) {
      const f = r.features.find((c) => c.feature === column.value && c.pushes) ?? r.features[0], title = `${f.feature} and its push`;
      const y = `Push (${unit})`, data = { columns: [{ key: "value", label: f.feature }, { key: "push", label: y, num: true }], rows: f.values.map((value, i) => ({ value, push: f.pushes[i] })) };
      const grouped = f.kind === "label" || f.values.every((v) => typeof v === "boolean" || v == null);
      const text = grouped ? `How far ${f.feature} moves ${about}, on average over the rows with each value.` : `How far ${f.feature} moves ${about}, row by row. Dots at the same value that lie apart mean that other columns change its effect.`;
      let svg;
      if (grouped) {
        const groups = Map.groupBy(f.pushes.map((push, i) => ({ push, value: wordOf(nameOf(run, f.feature, f.values[i])) })), (p) => p.value);
        svg = bars(title, [...groups].sort((a, b) => b[1].length - a[1].length).slice(0, 15).map(([label, all]) => ({ label, value: all.reduce((sum, p) => sum + p.push, 0) / all.length, tip: `average push over ${plural(all.length, "row")}` })), { format: (v) => num(v, 3) });
      } else {
        const at = f.kind === "date" ? (v) => moments([v])?.[0] ?? Date.parse(v) : (v) => v, points = f.values.map((v, i) => ({ x: at(v), y: f.pushes[i], tip: `${f.feature} ${wordOf(v)}\npush ${num(f.pushes[i], 3)}\n${name(r, i)}` })).filter((_, i) => f.values[i] != null);
        svg = scatterPlot(title, points, { x: f.feature, y, dates: f.kind === "date" }, { zero: true });
      }
      return [chart({ title, svg, data, keep: keep(title, text, scope(r), r.notes), note: `${text}${f.values.some((v) => v == null) && !grouped ? " Missing values are only in the table." : ""} ${from(r)}` })];
    },
  };
  const name = (r, i) => (r.ids[i] == null ? `row ${r.rows[i]}` : `${run.spec.id} ${r.ids[i]}`);
  const scope = (r) => `${num(r.rows.length)} of the ${num(r.total)} rows the model learned from`;
  const from = (r) => `SHAP values of ${scope(r)}. They explain the model, not the cause of the outcome.`;
  const draw = async () => {
    const mine = ++latest, key = several(run) ? outcome.value : null;
    columnBox.hidden = view.value !== "column";
    let shown;
    try {
      const r = await load(key);
      shown = views[view.value](r, unitOf(run, r.scale), several(run) ? `the score of "${r.outcome}" against the other classes` : run.task === "classification" ? `the chance of "${r.outcome}"` : run.task === "survival" ? "the risk, so it happens sooner" : "the prediction");
      if (r.notes.length) shown.push(notice("warn", r.notes.join(" ")));
    } catch (error) {
      shown = [problem(error)];
    }
    if (mine !== latest) return;
    result.replaceChildren(...shown);
    if (mine > 1) tell(`Shown: ${view.selectedOptions[0].text}.`); // the first one comes with the page
  };
  const view = select([["dots", "Every row as a dot"], ["map", "Rows with the same reasons (clustermap)"], ["column", "One column in detail"]], "dots", draw);
  const outcome = select(several(run) ? run.spec.classes.map((c) => [c, nameOf(run, run.spec.target, c)]) : [], run.spec.classes?.[0], draw), column = select([], null, draw), columnBox = field("Column to show", column);
  columnBox.hidden = true;
  load(several(run) ? outcome.value : null).then((r) => column.append(...r.features.filter((f) => f.pushes).map((f) => h("option", { value: f.feature }, f.feature)))).catch(() => {});
  draw();
  return h("div", { class: "form" }, h("h3", null, "What drives the predictions?"), field("Show", view), several(run) && field("Class to show", outcome), columnBox, result);
}

/** Importance in several measures, because each of them can mislead alone. */
function measures(app, run) {
  const result = h("div", { class: "form" }, h("p", null, "Calculating…"));
  app.act("importance", { run_id: run.id }).then((r) => {
    const most = Math.max(...r.features.map((f) => f.shuffled), 0) || 1, trees = r.features.some((f) => f.gain_share != null), linked = r.features.some((f) => f.moves_with.length);
    const cell = (share, text) => h("span", { class: "row" }, shareMark(share), text);
    const columns = [{ key: "feature", label: "Column", head: true }, { key: "shuffled", label: "When shuffled", sort: true, render: (f) => cell(f.shuffled / most, num(f.shuffled, 2)) }, { key: "push_share", label: "Average push", sort: true, render: (f) => cell(f.push_share, pct(f.push_share, 0)) },
      trees && { key: "gain_share", label: "Gain in trees", sort: true, render: (f) => cell(f.gain_share, pct(f.gain_share, 0)) }].filter(Boolean);
    const rows = r.features;
    const title = `Importance, measured ${trees ? "three" : "two"} ways, run ${run.id}`;
    result.replaceChildren(table(columns, rows, { label: "Importance by column" }),
      ...(r.groups?.length ? [h("p", null, "Shuffled together, columns that move together are worth: ", r.groups.map((g) => `${g.features.join(" + ")}: ${num(g.importance, 2)}`).join("; "), ".")] : []),
      h("p", null, h("small", null, `When shuffled: how much worse ${metricName(r.metric)} gets on validation rows. Average push: the column's share of all SHAP values.${trees ? " Gain: its share of the improvement while the trees were built, which favours columns with many different values." : ""}${linked ? " A column that moves with another can look unimportant when shuffled alone, because the other one fills in." : ""}${r.groups === null ? " This run is from before columns that move together were measured. Train it again to see them." : ""}`)),
      h("div", { class: "tools" }, button("Copy", () => copyTable(columns, rows), "text"), button("Add to report", () => app.keep({ title, table: run.table, run: run.id, notes: run.notes, text: `When shuffled: how much worse ${metricName(r.metric)} gets on validation rows. Average push and gain are shares of the total.`, method: run.label, columns: columns.map(({ key, label }) => ({ key, label, num: key !== "feature" })), rows }), "text")));
  }).catch((error) => result.replaceChildren(problem(error)));
  return h("div", { class: "form" }, h("h3", null, "Do different measures agree on what matters?"), result);
}

/** Why one row got its prediction: a starting point and a push from each column (SHAP). */
function oneRow(app, run, keep) {
  const { id } = run.spec, result = h("div", { class: "form" });
  const others = Object.keys(app.view.tables).filter((t) => t !== run.table);
  const from = select([["", `${run.table}, without the test rows`], ...others.map((t) => [t, t])], "");
  const which = input("", { required: true, ...(id ? {} : { type: "number", min: 1 }) });
  const outcome = select([["", "The predicted one"], ...(several(run) ? run.spec.classes.map((c) => [c, nameOf(run, run.spec.target, c)]) : [])], "");
  const show = async (query) => {
    const r = await app.act("explain_row", { run_id: run.id, ...query, outcome: outcome.value || null }), name = r.id == null ? `row ${r.row}` : `${id} ${r.id}`;
    const unit = unitOf(run, r.scale);
    const signed = (v) => `${v > 0 ? "+" : ""}${num(v, 3)}`;
    const top = r.contributions.slice(0, 12), rest = r.contributions.slice(12);
    const rows = top.map((c) => ({ label: `${c.feature} = ${wordOf(c.label ?? c.value)}`, value: c.contribution }));
    if (rest.length) rows.push({ label: plural(rest.length, "other input"), value: rest.reduce((sum, c) => sum + c.contribution, 0) });
    const lead = `${answerName(run, r.outcome ?? undefined)} for ${name}: ${said(run, r.prediction)}`;
    result.replaceChildren(h("p", { class: "lead" }, lead),
      h("p", null, `Every row starts at ${r.scale === "risk" ? "the usual risk" : said(run, r.start_prediction)}. ${several(run) ? `The columns push "${nameOf(run, run.spec.target, r.outcome)}" up or down against the other classes.` : "The columns push it up or down from there."}`,
        r.actual != null && ` What really happened: ${wordOf(nameOf(run, run.spec.target, r.actual))}.`, r.held_out != null && ` While this row was held out from training, the model said ${said(run, r.held_out)}.`),
      ...(r.notes.length ? [notice("warn", r.notes.join(" "))] : []),
      chart({ title: `Why ${name} got this prediction`, keep: keep(`Why ${name} got its prediction`, lead, `${name} of ${r.table}`, r.notes), svg: bars(`Why ${name} got this prediction`, rows.map((b) => ({ ...b, tip: signed(b.value) })), { format: signed }),
        data: { columns: [{ key: "feature", label: "Column" }, { key: "value", label: "Value" }, { key: "contribution", label: `Push (${unit})`, num: true }], rows: r.contributions },
        note: `SHAP values, in ${{ "log-odds": "log-odds", chance: "chance from 0 to 1", score: "scores against the average of all classes", log: "units of the logarithm", risk: "logarithms of the risk: 0.69 makes it twice as large", target: `units of ${run.spec.target}` }[r.scale]}. ${several(run) ? "The chance can still fall when they add up to a gain, if another class gains more." : "They add up to the prediction."} They explain the model, not the cause of the outcome.` }));
    if (r.curve) result.children[1].after(rowCurve(run, r, name, keep));
    tell(lead);
  };
  const errors = h("div");
  const largest = button("Show the largest errors", async () => {
    const worst = await app.act("largest_errors", { run_id: run.id, limit: 5 }), all = Object.keys(worst[0]?.values ?? {}), shown = all.slice(0, 8);
    errors.replaceChildren(table([{ key: "row", label: id ?? "Row", render: (e) => button(String(e.id ?? e.row), () => show({ row: e.row }), "text") }, { key: "actual", label: "Really", num: run.task === "regression" }, ...(several(run) ? [{ key: "predicted", label: "Predicted" }, { key: "chance", label: "Chance given to the real one", num: true, render: (e) => pct(e.chance) }]
      : [{ key: "predicted", label: answerBy(run), num: true, render: (e) => saidBy(run, e.predicted) }]), ...shown.map((c) => ({ key: `in ${c}`, label: c, num: worst.some((e) => typeof e.values[c] === "number"), render: (e) => (e.values[c] == null ? "" : wordOf(e.values[c])) }))], worst, { label: "Largest errors" }),
      h("p", null, h("small", null, `Validation rows, predicted while they were held out. Choose one to see why. ${shown.length < all.length ? `The ${shown.length} of ${all.length} columns that the model relies on most are shown. ` : ""}Such a row is often a mistake in the data.`)),
      h("div", { class: "tools" }, button("Add to report", async () => app.keep(await app.act("as_finding", { tool: "largest_errors", arguments: { run: run.id, limit: 5 } })), "text"), h("a", { href: app.address("clean", { table: run.table }) }, `Clean ${run.table}`)));
  }, "text");
  const typed = h("div", { class: "form" }), asked = h("div", { class: "form" }, form("Explain", () => show({ [id ? "id" : "row"]: id ? which.value : Number(which.value), table: from.value || null }), others.length > 0 && field("Rows from", from), field(id ?? "Row number", which, !id && "1 is the first data row."), several(run) && field("Class to explain", outcome)),
    h("div", { class: "tools" }, largest), errors, result);
  let tried = null;
  const way = (words, on, show) => tick(words, h("input", { type: "radio", name: "one-row", checked: on, onchange: show }));
  const ways = h("fieldset", { "aria-label": "Which row" }, way(id ? `A row by its ${id}` : "A row by its number", true, () => { asked.hidden = false; typed.hidden = true; }),
    way("Or type a row", false, () => {
      asked.hidden = true;
      typed.hidden = false;
      tried ??= tryParts(app, run.id, { unit: (scale) => unitOf(run, scale) });
      if (!typed.firstChild) typed.append(tried.fields, tried.answer);
    }));
  return h("div", { class: "form" }, h("h3", null, "Why did one row get its prediction?"), ways, asked, typed);
}

/** How the average prediction moves with one column (partial dependence). */
function oneColumn(app, run, keep) {
  const result = h("div", { class: "form" }), usual = run.explanation.permutation.map((p) => p.feature);
  let latest = 0;
  const draw = async () => {
    const mine = ++latest;
    const name = column.value, answer = answerBy(run, several(run) ? outcome.value : undefined);
    if (name === "-") return result.replaceChildren();
    const r = await app.act("partial_dependence", { run_id: run.id, column: name, outcome: several(run) ? outcome.value : null }), title = `How ${name} changes the prediction`;
    if (mine !== latest) return undefined; // another column or class was chosen while this one was worked out
    const named = r.points[0]?.label !== undefined;
    const points = r.points.map((p) => ({ ...p, tip: `${name} ${p.label ?? num(p.value)}\naverage prediction ${saidBy(run, p.prediction)}` }));
    // The axis always covers the usual spread of predictions, so a weak column looks weak.
    const ys = padded([...r.usual_range, ...points.map((p) => p.prediction)]), labels = { x: name, y: answer };
    const missing = r.missing == null ? [] : [{ value: "(missing)", prediction: r.missing }];
    const svg = r.kind === "label" || named ? bars(title, [...points, ...missing].map((p) => ({ label: typeof p.value === "boolean" ? (p.value ? "yes" : "no") : p.label ?? p.value, value: p.prediction, tip: p.tip })), { format: (v) => saidBy(run, v) })
      : r.kind === "date" ? line(title, points.map((p) => ({ label: p.value, value: p.prediction, tip: saidBy(run, p.prediction) })), labels, ys)
      : curve(title, points.map((p) => ({ x: p.value, y: p.prediction, tip: p.tip })), labels, { xs: padded(points.map((p) => p.value)), ys });
    result.replaceChildren(chart({ title, svg, keep: keep(title, "The average prediction when every row gets the same value in this column.", `${num(r.rows)} of the rows the model learned from`),
      data: { columns: [{ key: "value", label: name }, named && { key: "label", label: "Name" }, { key: "prediction", label: answer, num: true }].filter(Boolean), rows: [...r.points, ...missing] },
      note: `The average prediction when all ${num(r.rows)} rows get the same value in this column and keep the others (partial dependence).${r.missing != null && r.kind !== "label" && !named ? ` When it is missing: ${saidBy(run, r.missing)}.` : ""}${r.labels_left_out ? ` ${plural(r.labels_left_out, "rarer label")} left out.` : ""} ${r.linked.length ? `${brief(r.linked)} ${r.linked.length === 1 ? "moves" : "move"} together with ${name} and ${r.linked.length === 1 ? "keeps its" : "keep their"} values here, so the line can look flatter than ${name} matters.` : "Columns that move together can make this misleading."}` }));
    return tell(`Shown: ${title}.`);
  };
  const column = select([["-", "Choose a column"], ...usual], "-", draw), outcome = select(several(run) ? run.spec.classes.map((c) => [c, nameOf(run, run.spec.target, c)]) : [], run.spec.classes?.[0], draw);
  return h("div", { class: "form" }, h("h3", null, "How does one column change the prediction?"), field("Column", column), several(run) && field("Class to follow", outcome), result);
}

/** Three or more classes: how each one does, what is mixed up, and whether the certainty can be trusted. */
function classParts(run, keep) {
  const { classes, matrix, certainty: c } = run.curves, names = classes.map((k) => k.class);
  const share = (key) => ({ num: true, sort: true, render: (r) => pct(r[key]) });
  const mixed = matrix.flatMap((row, i) => row.map((n, j) => ({ real: names[i], said: names[j], rows: n, share: n / (classes[i].rows || 1) })).filter((_, j) => i !== j)).filter((m) => m.rows).sort((a, b) => b.rows - a.rows);
  const points = c.predicted.map((p, i) => ({ x: p, y: c.observed[i], tip: `${pct(p)} sure\nright ${pct(c.observed[i])}\n${num(c.rows[i])} rows` }));
  const whole = [{ key: "real", label: "Really", head: true }, ...names.map((name, j) => ({ key: `c${j}`, label: `Predicted ${name}`, num: true, render: (r) => (r.at === j ? h("b", null, num(matrix[r.at][j])) : num(matrix[r.at][j])) }))];
  return [
    ["Every class on its own", [table([{ key: "class", label: "Class", head: true }, { key: "rows", label: "Rows", num: true, sort: true }, { key: "recall", label: "Found", ...share("recall") }, { key: "precision", label: "Right when predicted", ...share("precision") }, { key: "f1", label: "F1", num: true, sort: true }, { key: "roc_auc", label: "ROC AUC", num: true, sort: true }], classes, { label: "Scores per class" }),
      h("p", null, h("small", null, `Found: share of the real rows of a class that got this answer. The answer is ${run.threshold_rule === "cheapest" ? "the class whose mistakes should cost least" : "the most likely class"}.`))]],
    names.length <= 8
      ? ["What is mixed up", [table(whole, names.map((real, at) => ({ real, at })), { label: "Real and predicted classes" }), h("p", null, h("small", null, "Validation rows. Right answers are in bold."))]]
      : ["Most frequent mistakes", mixed.length ? [table([{ key: "real", label: "Really" }, { key: "said", label: "Predicted" }, { key: "rows", label: "Rows", num: true }, { key: "share", label: "Share of the class", num: true, render: (m) => pct(m.share) }], mixed.slice(0, 15), { label: "Most frequent mistakes" })] : [h("p", null, "None on the validation rows.")]],
    ["How sure against how often right", { keep: keep("Certainty against right answers", "On the dashed line, answers given with 70% certainty are right 70% of the time."), svg: curve("Certainty against right answers", points, { x: "Chance given to the answer", y: "Share that was right" }), data: { columns: [{ key: "certainty", num: true }, { key: "right", num: true }, { key: "rows", num: true }], rows: points.map((p, i) => ({ certainty: p.x, right: p.y, rows: c.rows[i] })) }, note: "On the dashed line, answers given with 70% certainty are right 70% of the time." }],
  ];
}

/** What the locked rows say about the model, with its range. Runs that were tested before ranges existed have none. */
export function testVerdict(mine) {
  if (!mine.range) return h("p", null, "How far this score can be off by chance is not known, because the run was tested before the app worked that out.");
  const { verdict, words, far } = mine.range;
  return verdict === "passed" && !far ? h("p", { class: "lead", "data-test": verdict }, words) : h("div", { "data-test": verdict }, notice("warn", words));
}

export function scoreTest(app, run, rows) {
  const by = person(), sure = checkbox(false, { required: true }), looks = rows.evaluations.length;
  const { close } = dialog("Score the test rows?", [
    run.open && notice("warn", run.open),
    looks > 0 && notice("warn", `Test rows of this file were already used ${looks === 1 ? "once" : `${looks} times`}. Another look makes the score too optimistic.`),
    form("Score test rows", async (say) => {
      remember(by);
      const done = await app.run("final_evaluation", { run_id: run.id, by: by.value }, `Score test rows with run ${run.id}`, { say });
      close();
      if (done) app.go("model", { run: run.id });
    }, h("p", null, `Run ${run.id} (${run.label}) gets ${num(rows.rows.test)} rows it has never seen. This is written to the audit log and cannot be undone.`), field("Your name", by), tick("I am done choosing between models", sure)),
  ], [closer("Cancel")]);
}

export function register(app, run) {
  const name = input(app.view.models[0]?.name ?? app.id.replace(/[^A-Za-z0-9 _-]/g, ""), { required: true, onchange: () => before() }), card = cardFields();
  // The next version of a model is mostly for the same use, so the answers of the last one are offered.
  const before = async () => {
    const last = app.view.models.find((m) => m.name === name.value)?.versions.at(-1);
    if (last) card.fill((await app.act("model_card", { model: `${name.value}@${last.version}` })).uses);
  };
  const { close } = dialog(`Register run ${run.id}`, form("Register", async (say) => {
    const made = await app.run("register", { run_id: run.id, name: name.value, ...card.read() }, `Register ${name.value}`, { say, at: app.address("deploy", { tab: "versions" }) });
    close();
    if (!made) return;
    toast(`Registered ${made.name}, version ${made.version}.`);
    app.go("deploy", { tab: "versions", model: `${made.name}@${made.version}` });
  }, h("p", null, "Makes a numbered version that never changes, with checksums, known answers and a model card."), run.suspects?.length > 0 && h("p", { class: "warn" }, `This run learned from ${brief(run.suspects.map((s) => s.column))}, which may give ${run.spec.target} away. Its scores may be too good.`), field("Model name", name), h("h3", null, "What only people know"), card.body, h("p", null, h("small", null, "They go into the model card. You can answer later, but an empty answer is a failed check before production."))), [closer("Cancel")]);
  before();
}

export function exportRun(app, run) {
  const others = Object.keys(app.view.tables).filter((t) => t !== run.table || run.task === "forecasting"), made = h("div");
  const scored = select([["", "Only the validation scores"], ...others.map((t) => [t, `Also predictions for "${t}"`])], ""), repeats = field("It reproduces", scored);
  const ways = {
    project: ["A Python project", "A small project that repeats this run without Ithax-ML and checks that the results match.", "uv run run.py"],
    pytorch: ["PyTorch code with its weights", `The network to read, use and train further in PyTorch. ${run.task === "forecasting" ? "The columns have to be prepared first." : "It comes with a script that answers for new rows like the app, and a short one that goes on learning."}`, "python check.py"],
    onnx: ["An ONNX file", "The network alone, for programs in other languages. The columns have to be prepared first, as the file beside it says."],
  };
  const about = h("p", null), way = select(Object.entries(ways).map(([k, [label]]) => [k, label]), "project", () => {
    about.textContent = ways[way.value][1];
    repeats.hidden = way.value !== "project";
    made.replaceChildren();
  });
  about.textContent = ways.project[1];
  dialog(run.network ? `Export run ${run.id}` : `Export run ${run.id} as Python`, [form("Export", async (say) => {
    const format = way.value, result = await app.run("export", { run_id: run.id, score_table: (format === "project" && scored.value) || null, ...(format === "project" ? {} : { format }) }, `Export run ${run.id}`, { say, always: true });
    if (result) made.replaceChildren(h("p", null, "Written to ", h("code", null, result.path), ".", ways[format][2] && [" In that folder, run ", h("code", null, ways[format][2]), "."]));
  }, run.network && field("As", way), about, repeats), made]);
}
