// Scores: what each one means, choosing one to train by, and the user's own: costs, a formula or Python.
import { ApiError, button, checkbox, closer, copyText, dialog, field, fold, form, h, input, notice, num, pct, picks, problem, select, table, tick, toast } from "./core.js";
import { chart, legendOf, lines } from "./charts.js";

const refuse = (text) => { throw new ApiError({ title: text }); };

const METRIC = {
  log_loss: ["Log loss", "how far the predicted chances are from what happened"], roc_auc: ["ROC AUC", "how often a yes is ranked above a no"], pr_auc: ["PR AUC", "precision over all thresholds, useful when yes is rare"],
  brier: ["Brier score", "average squared error of the chances"], accuracy: ["Accuracy", "share of right answers"], precision: ["Precision", "share of predicted yes that is right"], recall: ["Recall", "share of real yes that is found"],
  specificity: ["Specificity", "share of real no that is recognized"], balanced_accuracy: ["Balanced accuracy", "share of right answers, every outcome counts the same"],
  f1: ["F1", "balance of precision and recall"], f2: ["F2", "like F1, but finding yes counts more"], f05: ["F0.5", "like F1, but being right about yes counts more"],
  mcc: ["MCC", "how well answers and reality go together: 1 is perfect, 0 is guessing. Fair when an outcome is rare"], kappa: ["Cohen's kappa", "right answers beyond what luck would give: 1 is perfect, 0 is luck"],
  f1_macro: ["F1, average of classes", "balance of precision and recall, every class counts the same"], f1_weighted: ["F1, weighted by rows", "balance of precision and recall, large classes count more"], f1_micro: ["F1, all rows together", "every row counts the same, which is the share of right answers"],
  precision_macro: ["Precision, average of classes", "share of right answers among those given, every class counts the same"], recall_macro: ["Recall, average of classes", "share of each class that is found, every class counts the same"],
  roc_auc_macro: ["ROC AUC, average of classes", "how often a row of a class is ranked above the others"],
  ...Object.fromEntries([2, 3, 5].map((n) => [`top_${n}_accuracy`, [`Right within ${n} guesses`, `share of rows whose class is among the ${n} most likely ones`]])),
  rmse: ["RMSE", "typical error, large errors count more"], mae: ["MAE", "average error"], median_ae: ["Median error", "half of the errors are smaller, so a few large ones do not matter"], max_error: ["Largest error", "the worst single row"],
  mape: ["MAPE", "average error as a share of the real value"], r2: ["R²", "share of variation explained"], rmsle: ["RMSLE", "typical relative error"],
  quantile_10: ["10% level error", "how good a low estimate is that 1 in 10 values should stay below"], quantile_90: ["90% level error", "how good a high estimate is that 9 in 10 values should stay below"],
  poisson: ["Poisson error", "for counts: a miss weighs more where little is expected"], tweedie: ["Tweedie error", "for amounts with many zeros and a long tail, such as claims"],
  wape: ["Error share", "all errors as a share of all real values"], mase: ["Error against usual change", "average error divided by how much the series usually changes"],
  smape: ["sMAPE", "average error as a share of forecast and real value together"], bias: ["Bias", "above 0 the forecasts are too high on average, below 0 too low. Best at 0"],
  concordance: ["Concordance", "of two rows, how often the one where it happens first is named. 1 is perfect, 0.5 is guessing"], concordance_uno: ["Concordance (Uno)", "the same, corrected for rows that were watched for a shorter time"],
  concordance_within: ["Concordance within groups", "how often the right row is named, comparing only rows of the same group, averaged over the groups"], auc_by_time: ["AUC by that time", "how often a row where it had happened by the chosen time is ranked above one where it had not"],
  brier_by_time: ["Brier score at that time", "average squared error of the chances by the chosen time"], brier_integrated: ["Brier score over time", "average squared error of the chances over the whole time"],
  silhouette: ["Silhouette", "how much closer rows are to their own group than to the next"], stability: ["Stability", "how alike the answers are when learned from other rows"],
  davies_bouldin: ["Davies-Bouldin", "how wide groups are against the distance between them"], calinski_harabasz: ["Calinski-Harabasz", "how far groups lie apart against how wide they are"], bic: ["BIC", "how well the groups describe the rows, with a price for every extra group"],
};
const HIGHER = new Set(["roc_auc", "pr_auc", "accuracy", "precision", "recall", "specificity", "f1", "f2", "f05", "mcc", "kappa", "r2", "roc_auc_macro", "balanced_accuracy", "f1_macro", "f1_weighted", "f1_micro", "precision_macro", "recall_macro", "top_2_accuracy", "top_3_accuracy", "top_5_accuracy", "silhouette", "stability", "calinski_harabasz", "concordance", "concordance_uno", "concordance_within", "auc_by_time"]);
const SHARES = new Set(["mape", "smape", "wape"]);
export const GOAL = { drawn: "As drawn, in the Answer block", squared: "The average", huber: "The average, extreme values count less", absolute: "The middle (absolute errors)", percentage: "Small errors in percent", quantile: "A low or high level", poisson: "Counts", tweedie: "Amounts with many zeros", none: "As they come", balanced: "Every outcome counts the same", costs: "By what mistakes cost" };

/** The simplest answer that every model has to beat. */
export const simplest = (task) => ({ forecasting: "repeating the last season", survival: "giving every row the same curve" })[task] ?? "always predicting the average";
export const metricName = (m) => METRIC[m]?.[0] ?? m;
/** `own` is the definition of a score of the user's own, such as run.spec.metrics[name]. */
export const higher = (m, own) => (own ? own.better === "higher" : HIGHER.has(m));
/** The score as something where less is better. A bias above and below 0 is equally wrong. */
export const lossOf = (m, value, own) => (m === "bias" ? Math.abs(value) : higher(m, own) ? -value : value);
/** The same for the score of a run, which holds the average over the folds, and for a bias also its average size. */
export const costOf = (m, found, own) => lossOf(m, found?.size ?? found?.mean, own);
/** The name of a score inside a sentence: "log loss", but "RMSE". */
export const scoreWords = (m) => (!METRIC[m] || /^(Brier|Poisson|Tweedie|Cohen|.?[A-Z][A-Z\d²])/.test(metricName(m)) || metricName(m).length < 3 ? metricName(m) : metricName(m)[0].toLowerCase() + metricName(m).slice(1));
export const scoreText = (m, value) => (SHARES.has(m) ? pct(value) : num(value));
const price = (pair) => Object.entries(pair).map(([k, v]) => `${k} ${num(v)}`).join(", ");
export function aboutMetric(m, own) {
  if (!own) return METRIC[m]?.[1] ?? "";
  if (own.kind === "formula") return `your formula ${own.formula}`;
  if (own.kind === "python") return `your function ${own.function} in metrics.py`;
  const c = own.costs;
  if (own.for === "numbers") return `average cost: ${num(c.too_low)} per unit too low, ${num(c.too_high)} per unit too high`;
  if (own.for === "yes_no") return `average cost of a row: a missed yes ${num(c.missed)}, a false alarm ${num(c.false_alarm)}${c.found || c.cleared ? `, a found yes ${num(c.found)}, a right no ${num(c.cleared)}` : ""}`;
  return `average cost of a row. Missing a class costs: ${price(c.classes)}${Object.keys(c.pairs).length ? ", with prices for single mix-ups" : ""}`;
}
export const direction = (m, own) => (m === "bias" ? "closest to 0 is best" : `${higher(m, own) ? "higher" : "lower"} is better`);

const usable = (app) => Object.entries(app.view.own.metrics).filter(([, o]) => o.fits);
const ready = (o) => o.ready !== false;

/**
 * The choice of a score, with what it means, the setting that suits it, and a way to make one. `names`: the usual ones.
 * `model()` gives {can(aim), has(aim), use(aim)} for the model that is chosen now.
 */
export function chooseBy(app, names, first, { model, changed = () => {} } = {}) {
  const box = select([], null), about = h("small"), hint = h("div", { class: "form", "aria-live": "polite" });
  const own = () => app.view.own.metrics[box.value], aims = () => own()?.aims ?? app.info.suits[box.value] ?? {};
  const fill = (chosen) => {
    const mine = usable(app).filter(([, o]) => ready(o)).map(([name]) => name);
    box.replaceChildren(...[...names, ...mine].map((m) => h("option", { value: m, selected: m === chosen }, mine.includes(m) ? `${m} (your own)` : metricName(m))));
  };
  const say = () => {
    const words = aboutMetric(box.value, own());
    about.textContent = `${words[0]?.toUpperCase() ?? ""}${words.slice(1)}; ${direction(box.value, own())}.`;
    const aim = aims(), now = model?.();
    hint.replaceChildren();
    if (!now || !Object.keys(aim).length || now.has(aim)) return;
    const goal = aim.quantile != null ? `the ${num(100 * aim.quantile)}% level` : GOAL[aim.objective ?? aim.class_weight].toLowerCase();
    if (now.can(aim)) {
      hint.append(h("small", null, aim.objective ? `This model learns for another goal. It can learn for this score: ${goal}. ` : `Rare outcomes count little while a model learns. It can weigh them: ${goal}. `, button("Use it", () => {
        now.use(aim);
        say();
      }, "text")));
    } else if (aim.quantile != null || ["poisson", "tweedie"].includes(aim.objective)) {
      const fits = aim.quantile != null ? (app.view.task === "forecasting" ? "LightGBM or XGBoost" : "Quantile regression, LightGBM or XGBoost") : "the model for counts and amounts, LightGBM or XGBoost";
      hint.append(h("small", null, `The chosen model cannot learn for this score (${goal}). ${fits} can.`));
    }
  };
  const refresh = () => {
    say();
    changed(box.value, own());
  };
  box.addEventListener("change", refresh);
  fill(first);
  const make = button("Make your own score…", () => makeScore(app, (name) => {
    fill(name);
    refresh();
    toast(`"${name}" is ready and chosen.`, false, app.view.runs.length ? app.address("model", { by: name }) : null);
  }), "text");
  const node = h("div", { class: "form choose" }, field("Choose by", box), about, app.view.task !== "survival" && h("div", null, make), hint);
  /** List the scores there are now, and choose `name` or keep the present one. */
  node.again = (name) => {
    const before = box.value;
    fill(name ?? before);
    if (![...box.options].some((o) => o.selected && o.value === (name ?? before))) box.value = names.includes(first) ? first : names[0];
    refresh();
  };
  return { node, refresh, say, use(name) { box.value = name; refresh(); }, get value() { return box.value; }, get own() { return own(); } };
}

/** Whether the best threshold can be searched for this score. */
export const byThreshold = (app, metric, own) => (own ? own.by_threshold : app.info.label_scores.includes(metric));

// ---- making a score

const TEMPLATE = {
  yes_no: `"""Scores of our own. Each function gets the real and the predicted values, and gives one number."""


def money_lost(actual, predicted):
    """What a row costs on average. 1 is yes and 0 is no."""
    missed = (actual == 1) & (predicted == 0)
    false_alarm = (actual == 0) & (predicted == 1)
    return (500 * missed + 20 * false_alarm).mean()
`,
  classes: `"""Scores of our own. Each function gets the real and the predicted classes, and gives one number."""


def share_right(actual, predicted):
    """Share of rows with the right class."""
    return (actual == predicted).mean()
`,
  numbers: `"""Scores of our own. Each function gets the real and the predicted values, and gives one number."""


def share_far_off(actual, predicted):
    """Share of rows that are more than 10 off."""
    return (abs(actual - predicted) > 10).mean()
`,
};
const EXAMPLES = {
  yes_no: [["Share of wrong answers", "if_else(actual == predicted, 0, 1)", "lower"], ["Average error of the chance", "mean(abs(actual - chance))", "lower"], ["Yes answers that were right, per row", "actual * predicted", "higher"]],
  classes: [["Share of wrong answers", "if_else(actual == predicted, 0, 1)", "lower"], ["Average chance given to the real class", "mean(chance)", "higher"]],
  numbers: [["Error most rows stay under (90%)", "quantile(abs(actual - predicted), 0.9)", "lower"], ["Share within 10%", "if_else(abs(actual - predicted) <= 0.1 * abs(actual), 1, 0)", "higher"], ["Average error", "mean(abs(actual - predicted))", "lower"]],
};
const COLUMNS = {
  yes_no: "actual (1 for yes, 0 for no), predicted (1 or 0) and chance (the predicted chance of yes)",
  classes: "actual and predicted (the names of the classes), chance (what the real class got) and certainty (what the answer got)",
  numbers: "actual and predicted",
};
const READS = { yes_no: [["answers", "Yes or no, as 1 and 0"], ["chances", "The chance of yes"]], classes: [["answers", "The names of the classes"], ["chances", "Class numbers and a table with the chance of each class"]] };

/** Costs, a formula or Python: the user picks. What the score says about a run is shown before it is kept. */
export async function makeScore(app, done) {
  const { view } = app, classes = view.split.classes, kind = view.task !== "classification" ? "numbers" : classes.length > 2 ? "classes" : "yes_no", yes = (view.split.labels ?? classes)?.[1];
  const last = view.runs.filter((r) => r.split === view.split.id).at(-1), number = (value, more) => input(value, { type: "number", step: "any", ...more });
  const name = input("", { required: true, maxlength: 40 });
  let named = false;
  name.addEventListener("input", () => (named = name.value !== ""));
  const suggest = (words) => { if (!named) name.value = words.slice(0, 40); };
  const shown = h("div", { "aria-live": "polite" });
  let latest = 0, timer;
  const wait = (work) => { clearTimeout(timer); timer = setTimeout(work, 350); };
  /** Try the score on the latest run. */
  const attempt = async (what) => {
    const mine = ++latest;
    if (!last || !what) return shown.replaceChildren();
    let said;
    try {
      const r = await app.act("try_metric", { run_id: last.id, ...what }), better = r.best && r.best.score < r.score - 1e-12;
      const unit = what.costs ? " per row on average" : "";
      said = h("p", null, h("b", null, `Run ${r.run} (${r.label}) would get ${num(r.score)}${unit}`), r.threshold != null && what.costs ? ` when it says yes from ${pct(r.threshold, 0)}.` : ".", better && ` From ${pct(r.best.threshold, 0)} it would be ${num(r.best.score)}, the lowest. Training can choose that by itself.`);
    } catch (error) {
      said = h("p", { class: "bad" }, error.message);
    }
    if (mine === latest) shown.replaceChildren(said);
  };

  const costs = () => {
    let read;
    const parts = [];
    if (kind === "yes_no") {
      const missed = number(5), alarm = number(1), found = number(0), cleared = number(0);
      read = () => ({ missed: Number(missed.value), false_alarm: Number(alarm.value), found: Number(found.value), cleared: Number(cleared.value) });
      parts.push(h("div", { class: "two" }, field(`A missed "${yes}" costs`, missed), field("A false alarm costs", alarm)),
        fold("Right answers cost or earn something", h("div", { class: "two" }, field(`A found "${yes}"`, found), field("A right no", cleared)), h("small", null, "Such as 20 for a call that is made anyway. Below 0 when it earns something.")));
    } else if (kind === "numbers") {
      const low = number(3, { min: 0 }), high = number(1, { min: 0 });
      read = () => ({ too_low: Number(low.value), too_high: Number(high.value) });
      parts.push(h("div", { class: "two" }, field("Each unit too low costs", low), field("Each unit too high costs", high)), h("small", null, "Such as sales lost to an empty shelf against stock that is left over."));
    } else {
      const names = view.split.labels ?? classes, missing = classes.map(() => number(1, { min: 0 })), pairs = [];
      read = () => ({ classes: Object.fromEntries(classes.map((c, i) => [c, Number(missing[i].value)])), pairs: pairs.reduce((all, [real, said, box]) => (box.value === "" ? all : { ...all, [real]: { ...all[real], [said]: Number(box.value) } }), {}) });
      parts.push(table([{ key: "name", label: "Really" }, { key: "cost", label: "Cost when another class is said", render: (r) => r.box }], names.map((label, i) => ({ name: label, box: Object.assign(missing[i], { ariaLabel: `Cost of missing ${label}` }) })), { label: "Costs per class" }));
      if (classes.length <= 8) {
        const grid = classes.map((real, i) => Object.fromEntries([["real", names[i]], ...classes.map((said, j) => {
          if (i === j) return [`c${j}`, "right"];
          const box = number("", { min: 0, style: { width: "5em" }, "aria-label": `Really ${names[i]}, said ${names[j]}` });
          pairs.push([real, said, box]);
          return [`c${j}`, box];
        })]));
        parts.push(fold("Prices for single mix-ups", h("small", null, "Empty: the price above."), table([{ key: "real", label: "Really" }, ...classes.map((_, j) => ({ key: `c${j}`, label: `Said ${names[j]}`, render: (r) => r[`c${j}`] }))], grid, { label: "Costs per mix-up" })));
      }
    }
    const update = () => {
      const c = read();
      suggest(kind === "yes_no" ? `Cost ${num(c.missed)}:${num(c.false_alarm)}` : kind === "numbers" ? `Cost ${num(c.too_low)}:${num(c.too_high)}` : "Cost of mix-ups");
      wait(() => attempt({ costs: c }));
    };
    const node = h("div", { class: "form", oninput: update }, parts);
    return { node, update, read: () => ({ costs: read() }) };
  };

  const formula = () => {
    const box = h("textarea", { class: "mono", rows: 3, required: true, spellcheck: "false", placeholder: EXAMPLES[kind][0][1] }), better = select([["lower", "Lower is better"], ["higher", "Higher is better"]], "lower");
    const update = () => {
      suggest("My formula");
      const text = box.value.trim();
      wait(() => attempt(text && { formula: text }));
    };
    const node = h("div", { class: "form", oninput: update }, field("Formula", box), h("small", null, `It can use ${COLUMNS[kind]}. A formula about single rows is averaged over all rows.`),
      h("div", { class: "tools" }, EXAMPLES[kind].map(([label, text, way]) => button(label, () => {
        box.value = text;
        better.value = way;
        update();
      }, "text"))), field("What is better", better), fold("Functions", h("p", { class: "mono" }, app.info.score_functions.join(", "))));
    return { node, update, read: () => ({ formula: box.value.trim(), better: better.value }) };
  };

  const python = () => {
    const node = h("div", { class: "form" }, h("p", null, "Looking for metrics.py…"));
    let read = () => { refuse("Write metrics.py first, then look again."); };
    const look = async () => {
      const code = await app.act("metric_code"), names = Object.keys(code.functions), again = button("Look again", look, "text");
      if (!code.exists) {
        read = () => { refuse("Write metrics.py first, then look again."); };
        node.replaceChildren(h("p", null, "Python is written in an editor, not in the browser. Save a file with this name, then look again:"), h("p", null, h("code", null, code.path)), h("p", null, "For example:"), h("pre", null, TEMPLATE[kind]), h("div", { class: "tools" }, button("Copy the example", () => copyText(TEMPLATE[kind]), "text"), again));
        return;
      }
      if (!names.length) {
        read = () => { refuse("metrics.py has no function to use."); };
        node.replaceChildren(notice("bad", code.problem ?? "metrics.py has no function yet. A function starts with def, such as def money_lost(actual, predicted):"), h("pre", null, code.text), again);
        return;
      }
      const which = select(names.map((f) => [f, code.functions[f] ? `${f}: ${code.functions[f]}` : f]), names[0], () => suggest(which.value.replaceAll("_", " "))), better = select([["lower", "Lower is better"], ["higher", "Higher is better"]], "lower");
      const uses = READS[kind] && select(READS[kind], "answers"), seen = checkbox(false);
      suggest(names[0].replaceAll("_", " "));
      read = () => {
        if (!code.allowed && !seen.checked) refuse("Read the code and tick that it may run, or choose another kind of score.");
        return { function: which.value, better: better.value, ...(uses ? { uses: uses.value } : {}), ...(code.allowed ? {} : { allow: code.sha256 }) };
      };
      node.replaceChildren(...[field("Function", which), field("What is better", better), uses && field("The function gets", uses),
        code.allowed ? h("small", null, `${code.path} may run on this computer. After a change you are asked again.`) : notice("warn", "This is a program from the project folder. It can do anything you can do on this computer, so read it first, above all when the project came from someone else.", h("pre", { style: { "max-height": "14em", overflow: "auto" } }, code.text), tick("I have read this code. Let it run on this computer.", seen)), again].filter(Boolean));
    };
    return { node, read: () => read(), update: () => { latest++; shown.replaceChildren(); look().catch((error) => node.replaceChildren(problem(error))); } };
  };

  const kinds = { costs: costs(), formula: formula(), python: python() }, holder = h("div");
  const show = (key) => {
    clearTimeout(timer);
    latest++;
    if (!named) name.value = "";
    shown.replaceChildren();
    holder.replaceChildren(kinds[key].node);
    kinds[key].update();
  };
  const way = picks("How should it be worked out?", "own-score", [["costs", "What mistakes cost", "No code. Best when one kind of mistake is worse than another."], ["formula", "A formula", "No code. Like a formula in a spreadsheet."], ["python", "A Python function", "For everything else. Runs on this computer after you allow it."]], "costs", show);
  const mine = Object.entries(view.own.metrics);
  const { close } = dialog("Make your own score", form("Keep this score", async (say) => {
    const made = await app.run("add_metric", { name: name.value.trim(), ...kinds[way.value].read() }, `Work out ${name.value.trim()}`, { say });
    if (!made) return;
    app.view.own = await app.act("metrics");
    close();
    done(made.name);
  }, h("p", null, "Use it to choose, tune and compare models, like any other score. Runs you already have get it too."), way.node, holder, field("Name", name), shown), [closer("Cancel"), ...(mine.length ? [(end) => button("Your scores…", () => { end(); manageScores(app); }, "text")] : [])]);
  show("costs");
}

/** The user's own scores, to look at and to take off the list. */
export function manageScores(app) {
  const holder = h("div", { class: "form" });
  const draw = () => {
    const rows = Object.entries(app.view.own.metrics).map(([name, o]) => ({ name, o })), { code } = app.view.own;
    const waiting = rows.some(({ o }) => o.kind === "python") && code.exists && !code.allowed;
    holder.replaceChildren(...[rows.length ? table([{ key: "name", label: "Score" }, { key: "about", label: "What it is", wrap: true, render: (r) => `${aboutMetric(r.name, r.o)}; ${direction(r.name, r.o)}` },
      { key: "state", label: "For this target", wrap: true, render: (r) => (!r.o.fits ? "Made for another target" : ready(r.o) ? "yes" : "waits until metrics.py may run") },
      { key: "off", label: "", render: (r) => button("Remove", async () => {
        await app.act("remove_metric", { name: r.name });
        app.view.own = await app.act("metrics");
        draw();
      }, "text", { "aria-label": `Remove ${r.name}` }) }], rows, { label: "Your scores" }) : h("p", null, "None yet."),
    waiting && allowBox(app, draw), h("small", null, "Runs that were scored with a removed score keep their numbers.")].filter(Boolean));
  };
  draw();
  const { box } = dialog("Your own scores", holder);
  box.addEventListener("close", () => app.reload());
}

/** Show metrics.py and let the user allow it. */
function allowBox(app, done) {
  const node = h("div", { class: "form" }, h("p", null, "Reading metrics.py…"));
  app.act("metric_code").then((code) => {
    const seen = checkbox(false);
    node.replaceChildren(notice("warn", "metrics.py is new or changed since it was allowed. It can do anything you can do on this computer, so read it first.", h("pre", { style: { "max-height": "14em", overflow: "auto" } }, code.text), tick("I have read this code. Let it run on this computer.", seen),
      button("Allow", async () => {
        if (!seen.checked) refuse("Read the code and tick the box first.");
        await app.act("allow_code", { sha256: code.sha256 });
        await app.run("score_runs", {}, "Work out your scores for earlier runs", { always: true });
        app.view.own = await app.act("metrics");
        done();
      })));
  }).catch((error) => node.replaceChildren(problem(error)));
  return node;
}

// ---- what a run got

/** The chosen score for every threshold, with the one in use. */
export function thresholdPart(run, keep) {
  const t = run.curves.thresholds;
  if (!t) return null;
  const own = run.spec.metrics?.[t.metric], name = metricName(t.metric), title = `${name} by where yes begins`, up = higher(t.metric, own), known = t.score.map((v, i) => ({ x: t.threshold[i], y: v })).filter((p) => p.y != null);
  if (!known.length) return null;
  const best = known.reduce((a, b) => (lossOf(t.metric, b.y, own) < lossOf(t.metric, a.y, own) ? b : a));
  const points = known.map((p) => ({ ...p, tip: `yes from ${pct(p.x, 0)}\n${name} ${num(p.y)}` })), used = run.spec.threshold;
  const chosen = run.threshold_rule === "best" ? `This run says yes from ${pct(used)}, chosen for this score.` : `This run says yes from ${pct(used)}. From ${pct(best.x, 0)} the score would be ${num(best.y)}. To use that, train again with "Say yes" under More set to where the chosen score is best.`;
  const text = `${up ? "Higher" : "Lower"} is better. ${chosen}`;
  return [title, { keep: keep(title, text), svg: lines(title, [{ name, tone: "--c1", points }], { x: "Say yes from this chance", y: name }, { x: used, text: `in use: ${pct(used)}` }), data: { columns: [{ key: "threshold", label: "Yes from", num: true }, { key: "score", label: name, num: true }], rows: known.map((p) => ({ threshold: p.x, score: p.y })) }, note: `${text} Measured on all validation rows together.` }];
}

/** For a model that aims for a level: how many real values stayed below its answers. */
export function levelPart(run, keep) {
  const l = run.curves.level;
  if (!l?.predicted) return null;
  const title = "Does it keep its level?", at = l.predicted.map((_, i) => i + 1);
  const series = [{ name: "Real values below the prediction", tone: "--c1", points: at.map((x, i) => ({ x, y: 100 * l.below[i], tip: `predictions around ${num(l.predicted[i])}\n${pct(l.below[i])} of ${num(l.rows[i])} real values below` })) }, { name: `Aim: ${pct(l.aim, 0)}`, tone: "--c-rest", points: at.map((x) => ({ x, y: 100 * l.aim, tip: `aim ${pct(l.aim, 0)}` })) }];
  const text = `This model aims for the value that ${pct(l.aim, 0)} of the real ones stay below. In validation it was ${pct(l.share)}.`;
  return [title, { keep: keep(title, text), svg: lines(title, series, { x: "Predictions in ten groups, from low to high", y: "Real values below, in %" }), legend: legendOf(series.map((s) => [s.name, s.tone])), data: { columns: [{ key: "predicted", label: "Average prediction", num: true }, { key: "below", label: "Real values below", num: true, render: (r) => pct(r.below) }, { key: "rows", label: "Rows", num: true }], rows: at.map((_, i) => ({ predicted: l.predicted[i], below: l.below[i], rows: l.rows[i] })) }, note: `${text} Where the lines lie apart, the level is too low or too high for that group.` }];
}

/** Every score of a run in plain words, next to the simplest answer. */
export function allScores(run, simple) {
  const mine = run.spec.metrics ?? {}, base = run.baseline ?? {};
  const rows = Object.entries(run.summary).map(([m, v]) => ({ m, name: metricName(m), value: v.mean, sd: v.sd, base: base[m]?.mean, about: `${aboutMetric(m, mine[m])}; ${direction(m, mine[m])}` }));
  rows.sort((a, b) => (b.m === run.metric) - (a.m === run.metric) || (b.m in mine) - (a.m in mine));
  return fold(`All ${rows.length} scores`, table([{ key: "name", label: "Score", render: (r) => (r.m === run.metric ? h("b", null, r.name) : r.name) }, { key: "value", label: "This run", num: true, render: (r) => [scoreText(r.m, r.value), h("i", null, ` ±${scoreText(r.m, r.sd)}`)] }, { key: "base", label: simple, num: true, render: (r) => (r.base == null ? "" : scoreText(r.m, r.base)) }, { key: "about", label: "What it says", wrap: true }], rows, { label: "All scores", picked: (r) => r.m === run.metric }), h("small", null, "Average over the folds, on validation rows. The model was chosen by the first one."));
}
