// ML Studio, Models, Deploy and Monitor.
import { blob, button, card, checks, chip, closer, copyTable, dialog, empty, facts, field, form, get, h, input, note, num, pct, plural, range, save, select, table, toast, url, when, picker } from "./core.js";
import { bars, chart, curve, intervals, scatterPlot } from "./charts.js";
import { ledger } from "./pages-data.js";

const TABS = [["runs", "Runs"], ["configuration", "Configuration"], ["diagnostics", "Diagnostics"], ["artifacts", "Artifacts"]];
const HIGHER = new Set(["roc_auc", "pr_auc", "accuracy", "precision", "recall", "f1", "r2"]);
const METRIC = {
  log_loss: ["Log loss", "how far the predicted chances are from what happened"], roc_auc: ["ROC AUC", "how often a yes is ranked above a no"], pr_auc: ["PR AUC", "precision over all thresholds, useful when yes is rare"],
  brier: ["Brier score", "average squared error of the chances"], accuracy: ["Accuracy", "share of right answers"], f1: ["F1", "balance of precision and recall"], precision: ["Precision", "share of predicted yes that is right"], recall: ["Recall", "share of real yes that is found"],
  rmse: ["RMSE", "typical error, large errors count more"], mae: ["MAE", "average error"], r2: ["R²", "share of variation explained"], rmsle: ["RMSLE", "typical relative error"],
};
const label = (m) => METRIC[m]?.[0] ?? m;
const better = (m) => (HIGHER.has(m) ? "higher is better" : "lower is better");

function gate(app) {
  // What still has to happen before a model can be trained, or null when everything is ready.
  const { view } = app;
  if (view.task === "analysis") return empty("This project answers questions", "To train models, set its purpose to predicting something.", h("a", { class: "button main", href: app.address("settings") }, "Open Settings"));
  if (!view.split) return empty("Set the test rows aside first", "Choose a target column, then split the rows. Models are compared on validation rows, and the test rows stay locked.", h("a", { class: "button main", href: app.address("data", "splits") }, "Go to Splits"));
  return null;
}

export async function studioPage(app, tab) {
  tab ||= "runs";
  const runs = await get(`${app.home()}/runs`);
  const waiting = gate(app);
  const body = waiting && !runs.length ? waiting : tab === "configuration" ? waiting ?? configurationTab(app)
    : !runs.length ? empty("No runs yet", "Train a baseline and one or two models. Every run is kept with its settings and scores.", h("a", { class: "button main", href: app.address("studio", "configuration") }, "Configure a run"))
      : await { runs: runsTab, diagnostics: diagnosticsTab, artifacts: artifactsTab }[tab](app, runs);
  return {
    title: { runs: "Compare runs", configuration: "Configure a run", diagnostics: "Diagnostics", artifacts: "Use a run" }[tab],
    subtitle: app.view.split ? `Predicting ${app.view.split.target} · ${app.view.split.settings.strategy} split · ${app.view.split.settings.folds} folds` : app.taskWords[app.view.task],
    actions: tab !== "configuration" && !waiting && h("a", { class: "button main", href: app.address("studio", "configuration") }, "New run"),
    tabs: TABS, tab, body,
  };
}

// ---- runs

async function runsTab(app, runs) {
  const split = app.view.split?.id ?? runs.at(-1).split;
  const here = runs.filter((r) => r.split === split), other = runs.filter((r) => r.split !== split);
  const list = here.length ? here : runs;
  const metric = list.at(-1).metric, sign = HIGHER.has(metric) ? -1 : 1;
  const score = (r) => r.summary[metric]?.mean;
  const ranked = [...list].sort((a, b) => sign * (score(a) - score(b)));
  const current = runs.find((r) => r.id === app.query.run) ?? ranked[0];
  const base = ranked[0].baseline[metric]?.mean;
  const ticked = new Set((app.query.with ?? ranked.slice(0, 4).map((r) => r.id).join(",")).split(","));
  const comparison = h("div");
  const compare = async () => {
    const ids = ranked.map((r) => r.id).filter((id) => ticked.has(id));
    if (ids.length < 2) return comparison.replaceChildren();
    const r = await app.act("compare", { run_ids: ids, metric });
    const rows = r.runs.map((x) => ({ ...x, name: `${x.run} ${x.label}`, mean: x.score?.mean, sd: x.score?.sd }));
    const against = rows.slice(1).filter((x) => x.interval);
    comparison.replaceChildren(card(`Is the best run really better? (${label(metric)})`,
      table([
        { key: "name", label: "Run", wrap: true }, { key: "mean", label: label(metric), num: true }, { key: "difference", label: `Difference from ${ids[0]}`, num: true, render: (x) => (x.difference == null ? "–" : num(x.difference, 3)) },
        { key: "better_folds", label: "Better folds", num: true, render: (x) => x.better_folds ?? "–" }, { key: "interval", label: "95% range", num: true, render: (x) => range(x.interval) },
        { key: "clear", label: "Verdict", render: (x) => (x.interval ? chip(x.clear ? "Clear difference" : "Could be chance", x.clear ? "tint" : "warn") : "–") },
      ], rows),
      against.length > 0 && chart({ title: `Difference from run ${ids[0]}`, svg: intervals(`Difference from run ${ids[0]}`, against.map((x) => ({ label: x.name, estimate: x.difference, interval: x.interval, tip: `${num(x.difference, 3)}\n${range(x.interval)}` })), { label: `Difference in ${label(metric)}. A range across the dashed line could be chance.` }), data: { columns: [{ key: "name" }, { key: "difference", num: true }, { key: "low", num: true }, { key: "high", num: true }], rows: against.map((x) => ({ ...x, low: x.interval[0], high: x.interval[1] })) } }),
      h("p", { class: "soft small" }, "The range takes into account that folds share training rows. When two runs cannot be told apart, prefer the simpler one.")));
  };
  const tick = (r) => h("input", { type: "checkbox", checked: ticked.has(r.id), "aria-label": `Compare run ${r.id}`, onchange: (e) => { e.target.checked ? ticked.add(r.id) : ticked.delete(r.id); compare(); } });
  await compare();
  const shown = [
    { key: "tick", label: "", render: tick }, { key: "id", label: "Run", render: (r) => h("button", { class: "link", onclick: () => app.go("studio", "runs", { run: r.id }) }, r.id) }, { key: "label", label: "Model", wrap: true },
    { key: "score", label: `${label(metric)} ${sign > 0 ? "↓" : "↑"}`, num: true, render: (r) => `${num(score(r))} ± ${num(r.summary[metric]?.sd, 2)}` },
    { key: "gain", label: "vs average", num: true, render: (r) => (base && sign > 0 ? `${(100 * (score(r) / base - 1)).toFixed(1)}%` : num(score(r) - base, 3)) },
    { key: "trials", label: "Trials", num: true }, { key: "seconds", label: "Seconds", num: true },
    { key: "test", label: "Final test", render: (r) => (app.view.split?.evaluations.some((e) => e.run === r.id) ? chip("Scored", "good") : r.test_exposed ? chip("Seen before", "warn") : "Locked") },
  ];
  return h("div", { class: "cols" }, h("div", { class: "stack" },
    app.view.split?.stale && note("warn", "The data changed after the current split", "New training needs a new split. Runs below are still valid for the data they used."),
    note("", "Comparable evidence", `These runs were validated on the same rows. ${METRIC[metric]?.[1] ? `${label(metric)}: ${METRIC[metric][1]}; ${better(metric)}. ` : ""}The final test does not take part in choosing.`),
    card(["Runs on this split", button("Copy", () => copyTable([{ key: "id" }, { key: "label" }, ...Object.keys(list[0].summary).map((key) => ({ key }))], ranked.map((r) => ({ id: r.id, label: r.label, ...Object.fromEntries(Object.entries(r.summary).map(([k, v]) => [k, v.mean])) }))), "plain")],
      table(shown, ranked, { pick: (r) => app.go("studio", "runs", { run: r.id }), picked: (r) => r === current })),
    comparison,
    card(`Validation ${label(metric)}`, chart({ title: `Validation ${label(metric)}`, note: `${better(metric)}. The grey bar always predicts the average.`, svg: bars(`Validation ${label(metric)}`, [...ranked.filter((r) => r.model !== "baseline").slice(0, 10).map((r) => ({ label: `${r.id} ${r.label}`, value: score(r) })), { label: "Always the average", value: base, tone: "--c-rest" }]), data: { columns: [{ key: "id", label: "run" }, { key: "label", label: "model" }, { key: "value", label: label(metric), num: true }], rows: ranked.map((r) => ({ id: r.id, label: r.label, value: score(r) })) } })),
    other.length > 0 && card("Runs on other splits", h("p", { class: "soft" }, "Validated on different rows, so they are not ranked with the runs above."), table([{ key: "id", label: "Run" }, { key: "label", label: "Model" }, { key: "score", label: "Validation", render: (r) => `${label(r.metric)} ${num(r.summary[r.metric].mean)}` }], other, { pick: (r) => app.go("studio", "runs", { run: r.id }) }))),
  runInspector(app, await get(`${app.home()}/runs/${current.id}`)));
}

function runInspector(app, run) {
  const main = run.summary[run.metric], split = run.split_info, mine = split.evaluations.find((e) => e.run === run.id && e.scores);
  return h("div", { class: "stack" }, card(`Selected run · ${run.id}`, h("p", { class: "soft small" }, `Validation ${label(run.metric)}`), h("p", { class: "big" }, num(main.mean)), h("p", { class: "soft small" }, `spread over folds ${num(main.sd, 2)} · ${better(run.metric)}`), h("hr"),
    facts([["Model", run.label], ["Data", run.table], ["Inputs", plural(run.spec.features.length, "column")], ["Split", `${split.id.slice(0, 8)} · seed ${split.settings.seed}`], ["Trained", when(run.created)], ["Device", `${run.device.actual}${run.device.reason ? ` (${run.device.reason})` : ""}`], ["Time and memory", `${num(run.seconds)} s · ${num(run.peak_memory_mb)} MB`]]),
    run.notes.length > 0 && h("details", { open: true }, h("summary", null, "Notes"), h("ul", { class: "small" }, run.notes.map((n) => h("li", null, n)))),
    h("details", null, h("summary", null, "Settings"), h("pre", null, JSON.stringify({ params: run.spec.params, prep: run.spec.prep, threshold: run.spec.threshold }, null, 1))),
    h("div", { class: "row", style: { "margin-top": "12px" } }, h("a", { class: "button", href: app.address("studio", "diagnostics", { run: run.id }) }, "Diagnostics"), h("a", { class: "button", href: app.address("studio", "artifacts", { run: run.id }) }, "Use it"))),
  card("Final evaluation", mine
    ? [table([{ key: "m", label: "Score" }, { key: "test", label: "Final test", num: true }, { key: "validation", label: "Validation", num: true }], Object.keys(mine.scores).map((m) => ({ m: label(m), test: mine.scores[m], validation: mine.validation[m] }))),
      h("p", { class: "soft small" }, `${num(mine.rows)} test rows, opened ${when(mine.time)}${mine.by ? ` by ${mine.by}` : ""}.`), mine.warning && note("warn", "Read with care", mine.warning)]
    : split.rows.test
      ? [h("p", null, chip(split.evaluations.length ? "Test rows already used" : "Locked", "warn")), h("p", { class: "small", style: { margin: "8px 0 12px" } }, "Do this once, for the one model you have chosen. The score then says what to expect on new data."), button("Unlock the test rows…", () => unlock(app, run, split), "main")]
      : h("p", { class: "soft" }, "This split set no test rows aside.")));
}

function unlock(app, run, split) {
  const by = input(localStorage.getItem("person") ?? "", { required: true }), sure = h("input", { type: "checkbox", required: true });
  const { close } = dialog("Unlock the test rows?", [
    split.evaluations.length > 0 && note("warn", `Already opened ${split.evaluations.length} time(s) on this split`, "Another look makes the score too optimistic."),
    form("Unlock and score", async () => {
      localStorage.setItem("person", by.value);
      close();
      await app.run("final_evaluation", { run_id: run.id, by: by.value }, `Final evaluation of run ${run.id}`);
      app.reload();
    }, h("p", null, `Run ${run.id} (${run.label}) will be scored on ${num(split.rows.test)} rows it has never seen. This is written to the audit log and cannot be undone.`),
    field("Your name", by), h("label", { class: "check" }, sure, "I am done choosing between models")),
  ], [closer()]);
}

// ---- configuration

function configurationTab(app) {
  const { split, task, tables } = app.view, info = tables[split.table];
  if (split.stale || !info) return empty("The split is out of date", "The data, types or steps changed after it was made.", h("a", { class: "button main", href: app.address("data", "splits", { table: split.table }) }, "Make a new split"));
  const models = Object.entries(app.info.models).filter(([, m]) => m.tasks.includes(task));
  const usable = [...Object.keys(info.types), ...info.derived].filter((c) => c !== split.target);
  const skipped = new Set(["id", "ignore", "group", "time", "target"]);
  const usual = usable.filter((c) => !skipped.has(info.roles[c]) && !(info.types[c] === "text" && !info.roles[c]));
  const holder = h("div");
  const metric = select(app.info.metrics[task].map((m) => [m, label(m)]), app.info.metrics[task][0]);
  const features = checks("Inputs", usable, usual, "Ticked by role. Identifiers and ignored columns are left out."), name = input("", { maxlength: 80 }), seed = input(42, { type: "number" });
  const missing = select([["median", "Median"], ["mean", "Average"], ["zero", "Zero"], ["keep", "Leave missing (trees only)"]], "median"), flag = h("input", { type: "checkbox", checked: true }), scaled = h("input", { type: "checkbox", checked: true }), rare = input(50, { type: "number", min: 2 });
  const threshold = select([["0.5", "Say yes from 50%"], ["best_f1", "Choose the best F1 on validation rows"]], "0.5"), logTarget = h("input", { type: "checkbox" });
  let read = () => ({});
  const number = (text) => {
    const v = Number(text);
    if (text.trim() === "" || Number.isNaN(v)) throw new Error(`"${text}" is not a number.`);
    return v;
  };
  const show = (key) => {
    const boxes = Object.entries(app.info.models[key].params).map(([p, standard]) => [p, typeof standard === "string" ? select(p === "device" ? [["cpu", "CPU"], ["auto", "GPU if it works, else CPU"], ["cuda", "GPU"]] : [standard], standard) : input(standard), standard]);
    read = () => {
      const params = {}, grid = {};
      for (const [p, box, standard] of boxes) {
        if (typeof standard === "string") params[p] = box.value;
        else if (box.value.includes(",")) grid[p] = box.value.split(",").map(number);
        else params[p] = number(box.value);
      }
      return { params, grid: Object.keys(grid).length ? grid : null };
    };
    holder.replaceChildren(boxes.length ? h("div", { class: "form" }, h("p", { class: "soft small" }, "Type several values with commas, such as 0.03, 0.1, to try every combination."), h("div", { class: "pair" }, boxes.map(([p, box]) => field(p, box)))) : h("p", { class: "soft" }, "This model has no settings."));
  };
  const first = task === "classification" ? "logistic" : "ridge";
  const model = select(models.map(([k, m]) => [k, m.label]), first, show);
  show(first);
  return h("div", { class: "cols" }, card("Model", form("Train", async () => {
    const run = await app.run("train", {
      model: model.value, ...read(), metric: metric.value, features: features.chosen, label: name.value.trim(), seed: Number(seed.value),
      prep: { numeric_missing: missing.value, missing_flag: flag.checked, scale: scaled.checked, max_categories: Number(rare.value) },
      ...(task === "classification" ? { threshold: threshold.value === "best_f1" ? "best_f1" : 0.5 } : { log_target: logTarget.checked }),
    }, `Train ${app.info.models[model.value].label}`);
    app.go("studio", "runs", run ? { run: run.id } : {});
  }, field("Model", model, "Start with the simplest. The average is always scored next to it."), holder, field("Choose by", metric, "The score used to pick the best setting."),
  features, h("details", null, h("summary", null, "Preparation"), h("div", { class: "form" }, field("Fill missing numbers with", missing), h("label", { class: "check" }, flag, "Also mark where a value was missing"), h("label", { class: "check" }, scaled, "Scale numbers (linear models)"), field("Keep this many labels per column", rare, "Rarer labels are grouped together."))),
  h("details", null, h("summary", null, "More"), h("div", { class: "form" }, field("Name of this run", name), task === "classification" ? field("Yes or no", threshold) : h("label", { class: "check" }, logTarget, "Predict the logarithm (for amounts with a long tail)"), field("Seed", seed))))),
  h("div", { class: "stack" }, ledger(split), card("What happens", h("ul", { class: "small", style: { margin: 0, "padding-left": "18px" } }, ["For each fold, preparation and model are learned from the other folds and scored on this one.", "The best setting is then trained again on all training and validation rows.", "The final test rows are in a separate file that training never opens."].map((t) => h("li", null, t))))));
}

// ---- diagnostics

const runPicker = (app, runs, tab, current) => card(null, field("Run", select(runs.toReversed().map((r) => [r.id, `${r.id} · ${r.label} · ${label(r.metric)} ${num(r.summary[r.metric].mean)}`]), current, (id) => app.go("studio", tab, { run: id }))));

async function diagnosticsTab(app, runs) {
  const id = runs.some((r) => r.id === app.query.run) ? app.query.run : runs.at(-1).id;
  const run = await get(`${app.home()}/runs/${id}`);
  const { explanation: why, curves } = run, importance = why.permutation.slice(0, 20);
  const keep = (title, text) => (extra) => app.keep({ title: `${title}, run ${id}`, text, scope: `Validation rows of split ${run.split}`, method: `${run.label}, ${plural(run.folds.length, "fold")}`, ...extra });
  const parts = [card("What the model relies on", chart({ title: "What the model relies on", keep: keep("What the model relies on", "How much the score worsens when a column is shuffled."), svg: bars("What the model relies on", importance.map((p) => ({ label: p.feature, value: p.importance, tip: `${num(p.importance, 3)} ± ${num(p.sd, 2)}` })), { format: (v) => num(v, 3) }), data: { columns: [{ key: "feature" }, { key: "importance", num: true }, { key: "sd", num: true }], rows: why.permutation }, note: `How much worse ${label(why.metric)} gets when the column is shuffled, on ${num(why.rows)} validation rows. Columns that say the same thing share their importance.` }))];
  if (curves.calibration) {
    const c = curves.calibration, yes = (run.spec.labels ?? run.spec.classes)[1], x = curves.confusion;
    const points = c.predicted.map((p, i) => ({ x: p, y: c.observed[i], tip: `Said ${pct(p)}\nhappened ${pct(c.observed[i])}\n${num(c.rows[i])} rows` }));
    const roc = curves.roc.false_positive_rate.map((f, i) => ({ x: f, y: curves.roc.true_positive_rate[i], tip: `False alarms ${pct(f)}\nfound ${pct(curves.roc.true_positive_rate[i])}` }));
    parts.push(
      card("Can you trust the chances?", chart({ title: "Predicted against observed", keep: keep("Predicted chance against what happened", "On the dashed line, a predicted 30% happens 30% of the time."), svg: curve("Predicted against observed", points, { x: `Predicted chance of "${yes}"`, y: "Share that happened" }), data: { columns: [{ key: "predicted", num: true }, { key: "observed", num: true }, { key: "rows", num: true }], rows: c.predicted.map((p, i) => ({ predicted: p, observed: c.observed[i], rows: c.rows[i] })) }, note: "On the dashed line, a predicted 30% happens 30% of the time." })),
      card(`Right and wrong answers at ${pct(run.spec.threshold, 0)}`, table([{ key: "a", label: "" }, { key: "yes", label: `Predicted ${yes}`, num: true }, { key: "no", label: `Predicted not ${yes}`, num: true }], [{ a: `Really ${yes}`, yes: x.true_positive, no: x.false_negative }, { a: `Really not ${yes}`, yes: x.false_positive, no: x.true_negative }]),
        h("p", { class: "soft small" }, `${yes} makes up ${pct(curves.prevalence)} of the validation rows. The threshold with the best F1 is ${pct(run.suggested_threshold)}.`)),
      card("Finding yes without false alarms", chart({ title: "ROC curve", keep: keep("ROC curve", `AUC ${num(run.summary.roc_auc.mean)}`), svg: curve("ROC curve", roc, { x: "False alarms", y: `Share of "${yes}" found` }), data: { columns: [{ key: "false_alarms", num: true }, { key: "found", num: true }], rows: roc.map((p) => ({ false_alarms: p.x, found: p.y })) }, note: `Area under the curve: ${num(run.summary.roc_auc.mean, 3)}. The dashed line is guessing.` })));
  }
  if (curves.residuals) {
    const r = curves.residuals;
    parts.push(card("Where it is wrong", chart({ title: "Errors against predictions", keep: keep("Errors against predictions", "Actual minus predicted."), svg: scatterPlot("Errors against predictions", r.predicted.map((x, i) => ({ x, y: r.residual[i] })), { x: "Predicted", y: "Actual minus predicted" }, { zero: true }), data: { columns: [{ key: "predicted", num: true }, { key: "residual", num: true }], rows: r.predicted.map((predicted, i) => ({ predicted, residual: r.residual[i] })) }, note: "A curve or a funnel shape means the model misses something." })));
  }
  if (why.coefficients) parts.push(card("Coefficients", table([{ key: "term", label: "Term" }, { key: "coefficient", label: "Coefficient", num: true }], why.coefficients), h("p", { class: "soft small" }, why.scaled ? "Numbers were scaled first, so sizes can be compared with each other. For intervals and p-values use Statistics." : "In the units of each column. For intervals and p-values use Statistics.")));
  const sliceBox = h("div"), names = [...Object.keys(app.view.tables[run.table]?.types ?? {}), ...(app.view.tables[run.table]?.derived ?? [])].filter((c) => c !== run.spec.target);
  const column = select(names, names[0]);
  return h("div", { class: "stack" }, runPicker(app, runs, "diagnostics", id), h("div", { class: "pair" }, parts),
    names.length > 0 && card("Is it equally good for everyone?", form("Show", async () => {
      const r = await app.act("slices", { run_id: id, column: column.value });
      const metrics = Object.keys(r.groups[0]).filter((k) => !["value", "rows"].includes(k));
      sliceBox.replaceChildren(table([{ key: "value", label: r.column }, { key: "rows", label: "Rows", num: true }, ...metrics.map((m) => ({ key: m, label: label(m), num: true }))], r.groups), h("p", { class: "soft small" }, "Validation rows. Scores of small groups vary a lot by chance."));
    }, field("Scores for each value of", column)), sliceBox));
}

// ---- artifacts

async function artifactsTab(app, runs) {
  const id = runs.some((r) => r.id === app.query.run) ? app.query.run : runs.at(-1).id;
  const run = runs.find((r) => r.id === id), models = await get(`${app.home()}/models`);
  const name = input(models[0]?.name ?? app.id.replace(/[^A-Za-z0-9 _-]/g, "")), others = Object.keys(app.view.tables).filter((t) => t !== run.table);
  const scored = select([["", "Only the validation scores"], ...others.map((t) => [t, `Also predictions for "${t}"`])], ""), made = h("div");
  return h("div", { class: "stack" }, runPicker(app, runs, "artifacts", id), h("div", { class: "pair" },
    card("Register as a model", h("p", { class: "soft" }, "Makes a numbered version that never changes, with checksums, known answers and a model card."), form("Register", async () => {
      const m = await app.run("register", { run_id: id, name: name.value }, `Register ${name.value}`);
      if (m) toast(`Registered ${m.name}, version ${m.version}.`);
      app.go("models");
    }, field("Model name", name))),
    card("Export as Python", h("p", { class: "soft" }, "A small project that repeats this run without lowcodeml and checks that the results match."), form("Export", async () => {
      const r = await app.run("export", { run_id: id, score_table: scored.value || null }, `Export run ${id}`);
      if (r) made.replaceChildren(note("good", "Exported", h("p", { class: "mono" }, `${app.view.folder}/exports/run-${id}`), h("p", null, "Run ", h("span", { class: "mono" }, "uv run run.py"), " in that folder.")));
    }, field("It reproduces", scored)), made),
    predictCard(app, { run: id }, `run ${id}`, run.table)));
}

function predictCard(app, source, from, training) {
  const names = Object.keys(app.view.tables), options = names.filter((n) => n !== training), out = h("div");
  if (!options.length) return card("Predict new rows", h("p", { class: "soft" }, "Add the file with new rows on the Data page. Reuse the types of the training table."), h("p", null, h("a", { href: app.address("data") }, "Go to Data")));
  const what = select(options, options.at(-1)), contract = select([["", "Standard columns"], ...names.map((n) => [n, `Same columns as "${n}"`])], ""), file = input("predictions.csv");
  const output = select([["label", "The answer"], ["probability", "The chance"], ["both", "Both"]], "label");
  return card("Predict new rows", h("p", { class: "soft" }, `Uses ${from}. Every row gets an answer, in the original order.`), form("Predict", async () => {
    const r = await app.run("score", { ...source, source: what.value, name: file.value, contract: contract.value || null, ...(app.view.task === "classification" ? { output: output.value } : {}) }, `Predict ${what.value}`);
    if (r) out.replaceChildren(note("good", `${num(r.rows)} predictions written`, h("p", { class: "mono small" }, r.path), r.warnings?.length > 0 && h("ul", null, r.warnings.map((w) => h("li", null, w))), button("Download", async () => save(await blob(`${app.home()}/exports/${url(file.value)}`), file.value))));
  }, field("Rows to predict", what), app.view.task === "classification" && field("Write", output), field("Column layout", contract, "For a file that must match an example, such as a submission."), field("File name", file)), out);
}

// ---- models

export async function modelsPage(app) {
  const models = await get(`${app.home()}/models`);
  if (!models.length) return { title: "Models", subtitle: "Registered versions", body: empty("No registered models", "Register the run you chose. A registered version never changes and can be promoted, moved and rolled back.", h("a", { class: "button main", href: app.address("studio", "artifacts") }, "Choose a run")) };
  return { title: "Models", subtitle: plural(models.length, "registered model"), body: h("div", { class: "stack" }, models.map((m) => card([m.name, m.production ? chip(`Version ${m.production} in production`, "good") : chip("Not in production", "warn"), m.versions.length > 1 && m.production && button("Roll back…", () => rollBack(app, m))],
    table([
      { key: "version", label: "Version", num: true }, { key: "label", label: "Model", wrap: true }, { key: "run", label: "Run", render: (v) => h("a", { href: app.address("studio", "runs", { run: v.run }) }, v.run) },
      { key: "validation", label: "Validation", render: (v) => `${label(v.metric)} ${num(v.validation[v.metric])}` }, { key: "test", label: "Final test", render: (v) => (v.test ? `${label(v.metric)} ${num(v.test[v.metric])}` : "not done") }, { key: "created", label: "Registered", render: (v) => when(v.created) },
      { key: "do", label: "", render: (v) => (v.production ? chip("Production", "good") : button("Promote…", () => promote(app, m.name, v.version).catch((e) => toast(e.message)))) },
    ], m.versions.toReversed())))) };
}

const people = () => [input(localStorage.getItem("person") ?? "", { required: true }), h("textarea", { rows: 2, required: true })];
async function promote(app, name, version) {
  const gates = await app.act("gates", { name, version }), failed = gates.filter((g) => !g.passed), blocked = failed.some((g) => !g.waivable);
  const [by, reason] = people(), waive = h("input", { type: "checkbox", required: true });
  const { close } = dialog(`Promote ${name} version ${version}`, [
    table([{ key: "gate", label: "Check" }, { key: "passed", label: "Result", render: (g) => chip(g.passed ? "Passed" : "Failed", g.passed ? "good" : "bad") }, { key: "detail", label: "Evidence", wrap: true }], gates), h("hr"),
    blocked ? note("bad", "This version cannot be promoted", "A failed check here cannot be waived.") : form("Promote to production", async () => {
      localStorage.setItem("person", by.value);
      await app.act("promote", { name, version, by: by.value, reason: reason.value, waive: failed.length > 0 });
      close();
      toast(`${name} version ${version} is in production.`);
      app.reload();
    }, field("Your name", by), field("Reason", reason, "Written to the audit log."), failed.length > 0 && h("label", { class: "check" }, waive, `Promote although ${plural(failed.length, "check")} failed. This is recorded.`)),
  ], [closer()]);
}
function rollBack(app, model) {
  const [by, reason] = people(), to = select([["", "The previous production version"], ...model.versions.filter((v) => !v.production).map((v) => [String(v.version), `Version ${v.version}`])], "");
  const { close } = dialog(`Roll back ${model.name}`, form("Roll back", async () => {
    localStorage.setItem("person", by.value);
    const r = await app.act("rollback", { name: model.name, by: by.value, reason: reason.value, to: to.value ? Number(to.value) : null });
    close();
    toast(`Version ${r.production} is in production again.`);
    app.reload();
  }, field("Return to", to), field("Your name", by), field("Reason", reason)), [closer()]);
}

// ---- deploy and monitor

const versionsOf = (models) => models.flatMap((m) => [...(m.production ? [[m.name, `${m.name}, production (version ${m.production})`]] : []), ...m.versions.map((v) => [`${m.name}@${v.version}`, `${m.name}, version ${v.version}`])]);
const needModel = (app) => empty("Register a model first", "Then it can predict files here, answer requests or read a stream.", h("a", { class: "button main", href: app.address("studio", "artifacts") }, "Choose a run"));
const command = (text) => h("div", null, h("pre", null, text), button("Copy", () => navigator.clipboard.writeText(text).then(() => toast("Command copied.")), "plain"));

export async function deployPage(app) {
  const options = versionsOf(await get(`${app.home()}/models`)), page = { title: "Deploy", subtitle: "One model, the same answers in a file, a service or a stream" };
  if (!options.length) return { ...page, body: needModel(app) };
  const model = options.some(([k]) => k === app.query.model) ? app.query.model : options[0][0];
  const inside = `-p "${app.view.folder}"`;
  return { ...page, actions: picker("Model", options, model, (m) => app.go("deploy", "", { model: m })), body: h("div", { class: "pair" },
    predictCard(app, { model }, model, null),
    card("Schedule it", h("p", null, "Scores a file only once per key, checks the bundle first and writes a manifest next to the output."), command(`lowcodeml score ${inside} --model "${model}" --in new.csv --out predictions.csv --run-key 2025-01`)),
    card("Answer requests", h("p", null, "Starts a small web service on this computer. Other computers can only reach it with an API key."), command(`lowcodeml serve ${inside} --model "${model}" --port 8080`)),
    card("Read a stream", h("p", null, "Reads JSON lines as they arrive. After a restart it continues where it stopped; a row can be scored twice, never skipped."), command(`lowcodeml stream ${inside} --model "${model}" --in events.jsonl --out scored.jsonl`)),
    card("Move it to another computer", h("p", null, "One file with the model, checksums and known answers. The other side checks that it predicts the same."), command(`lowcodeml model package ${inside} "${model}" --out model.lcml\nlowcodeml model verify model.lcml`))) };
}

export async function monitorPage(app) {
  const options = versionsOf(await get(`${app.home()}/models`)), names = Object.keys(app.view.tables), page = { title: "Monitor", subtitle: "Do new rows still look like the training rows?" };
  if (!options.length) return { ...page, body: needModel(app) };
  const model = select(options, options[0][0]), source = select(names, names.at(-1)), minimum = input(1000, { type: "number", min: 50 });
  const holder = h("div", { class: "stack" }, empty("Check for drift", "Choose recent rows. Each input and the predictions are compared with the training data."));
  return { ...page, body: h("div", { class: "cols" }, holder, card("Check", form("Check", async () => {
    const r = await app.run("drift", { model: model.value, source: source.value, min_rows: Number(minimum.value) }, "Compare with the training data");
    if (!r) return;
    if (r.status === "too few rows") return holder.replaceChildren(note("warn", "Too few rows", r.message));
    const title = `Drift of ${source.value} against ${model.value}`, tone = { ok: "good", warning: "warn", alert: "bad", skipped: "" }, all = [r.prediction, ...r.columns];
    const said = { ok: "No clear change", warning: "Some columns changed", alert: "Clear change: check before you trust the predictions" }[r.status];
    holder.replaceChildren(note(tone[r.status], said, `${num(r.rows)} rows compared with ${num(r.training_rows)} training rows.`),
      card(title, chart({ title, svg: bars(title, all.filter((c) => c.psi != null).slice(0, 25).map((c) => ({ label: c.column, value: c.psi })), { format: (v) => num(v, 2) }), note: `Population stability index. Warning from ${r.limits.warning}, alert from ${r.limits.alert}.`, keep: (extra) => app.keep({ title, text: said, scope: `${num(r.rows)} rows of ${source.value}`, ...extra }), data: { columns: [{ key: "column" }, { key: "psi", num: true }, { key: "status" }], rows: all } }),
        table([{ key: "column", label: "Column" }, { key: "status", label: "Status", render: (c) => chip(c.status, tone[c.status]) }, { key: "psi", label: "Shift", num: true, render: (c) => num(c.psi, 2) }, { key: "missing_now", label: "Missing now", num: true, render: (c) => `${pct(c.missing_now)} (was ${pct(c.missing_before)})` }, { key: "new_values", label: "New values", wrap: true, render: (c) => c.new_values?.join(", ") ?? c.note ?? "" }], all)),
      note("", "Drift is not accuracy", "A changed input can be harmless, and a model can get worse without drift. When outcomes are known, score them too."));
  }, field("Model", model), field("New rows", source), field("Fewest rows needed", minimum, "Small samples look different by chance.")), h("hr"), h("p", { class: "soft small" }, "To check every night, schedule ", h("span", { class: "mono" }, "lowcodeml drift"), ". It ends with code 5 on an alert."))) };
}
