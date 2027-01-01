// Deploy: use a model on new rows, watch for drift, and move versions in and out of production.
import { ApiError, blob, button, checkbox, closer, copyText, dialog, empty, field, fold, form, h, inTen, input, list, more, notice, num, pct, plural, save, section, select, split, start, table, tick, toast, upload, url, when } from "./core.js";
import { brief } from "./columns.js";
import { chart, intervals } from "./charts.js";
import { scoreText } from "./scores.js";
import { accuracyResult, futureChart } from "./pages-forecast.js";
import { correctionsSection } from "./pages-corrections.js";
import { liveSection } from "./pages-live.js";
import { cardDialog } from "./model-card.js";
import { tryParts } from "./pages-try.js";
import { metricName, person, remember } from "./pages-model.js";
import { bestRun } from "./strip.js";

const TABS = [["use", "Use"], ["watch", "Watch"], ["versions", "Versions"]];

export async function deployPage(app) {
  const { models } = app.view, tab = TABS.some(([key]) => key === app.query.tab) ? app.query.tab : "use";
  const page = { title: "Deploy", about: "Use a model on new rows, and keep an eye on how it does." };
  const versions = models.flatMap((m) => [...(m.production ? [[m.name, `${m.name}, in production (${m.production})`]] : []), ...m.versions.map((v) => [`${m.name}@${v.version}`, `${m.name}, version ${v.version}${v.withdrawn ? " (taken out of use)" : ""}`])]);
  const parts = { use: usePart, watch: watchPart, versions: versionsPart };
  const to = ([key, words]) => h("a", { href: app.address("deploy", { tab: key, model: app.query.model }), "aria-current": key === tab ? "page" : null }, words, key === "watch" && app.alertCount());
  return { ...page, body: [h("nav", { class: "tabs of-page", "aria-label": "Show" }, TABS.map(to)), parts[tab](app, versions)] };
}

function usePart(app, versions) {
  const runs = [...app.view.runs, ...app.view.patterns].sort((a, b) => a.id.localeCompare(b.id)), inSight = runs.filter((r) => !r.about.hidden || app.query.model === `run:${r.id}`);
  const usable = versions.filter(([key]) => !versionOf(app, key).withdrawn);
  const options = [...usable, ...inSight.toReversed().map((r) => [`run:${r.id}`, `Run ${r.id}, ${r.label} (not registered)`])];
  const first = firstChoice(app, usable);
  if (!options.length) return empty("No model to use yet", h("p", null, "Train a model on the ", h("a", { href: app.address("model") }, "Model page"), ", or find groups or unusual rows on ", h("a", { href: app.address("explore") }, "Explore"), ", first. Then it can answer for new rows here, on a schedule, as a service or in a stream."));
  const model = options.some(([k]) => k === app.query.model) ? app.query.model : first?.key ?? options[0][0], ahead = taskOf(app, model) === "forecasting";
  const result = h("div", { class: "says" }, h("p", null, "The answers come here, with what to know before you use them.")), byHand = ahead && correctionsSection(app, model.startsWith("run:") ? { run: model.slice(4) } : { model });
  return split(useForm(app, options, model, result, ahead, byHand, !app.query.model && first?.why), [result, byHand && byHand.node, elsewhere(app, model, ahead), originPart(app)]);
}

/** What the page starts with when nobody has chosen, and why: production, or the newest version, or the best run. */
function firstChoice(app, versions) {
  const live = app.view.models.find((m) => m.production);
  if (live) return { key: versions.find(([k]) => k === live.name)?.[0] ?? `${live.name}@${live.production}`, why: `${live.name} is in production.` };
  const model = app.view.models.find((m) => m.versions.some((v) => !v.withdrawn)), newest = model?.versions.findLast((v) => !v.withdrawn);
  if (model) return { key: `${model.name}@${newest.version}`, why: `The newest version of ${model.name}. None is in production yet.` };
  const best = bestRun(app);
  return best && { key: `run:${best.run.id}`, why: best.why };
}

const nothing = (app, why) => empty("No registered model yet", h("p", null, why, " Register one from a run on the ", h("a", { href: app.address("model") }, "Model page"), ", or from groups or unusual rows on ", h("a", { href: app.address("explore") }, "Explore"), "."));

function watchPart(app, versions) {
  if (!versions.length) return nothing(app, "Only a registered model can be watched.");
  const known = (m) => versions.some(([key]) => key === m), alert = app.alerts.map((a) => [a.model, `${a.model}@${a.version}`]).flat().find(known);
  return liveSection(app, known(app.query.model) ? app.query.model : alert ?? versions[0][0], versions);
}

const versionsPart = (app) => {
  const add = h("p", { class: "row" }, button("Add a model file…", () => addModel(app)), h("small", null, "From another project or computer, as written by “ithax-ml model package”."));
  return h("div", { class: "says" }, app.view.models.length ? app.view.models.map((m) => versionTable(app, m)) : nothing(app, "A registered version never changes, can be promoted to production, and can be rolled back."), add);
};

// ---- left: predict or check

const BY_HAND = "by/hand", ORIGINALS = "original/tables"; // no table can have these names

/** New rows of the tables that were put together for the model: one choice for each. `read` gives {name then: table}. */
function originalTables(app, run) {
  const { tables } = app.view, names = Object.keys(tables), { first, tables: parts } = run.originals;
  const own = (part) => part.earlier ?? part.name; // the earlier rows of a table are those that the project has of it
  const lacks = (part, n) => ((has) => part.columns.filter((c) => !has.has(c)))(new Set(Object.keys(tables[n].original.types)));
  const picked = parts.map((part) => {
    const fits = names.filter((n) => !lacks(part, n).length), newer = own(part) in tables && tables[own(part)].original.imported !== part.imported, stays = part.name !== first && fits.includes(own(part));
    // New rows come in a table like the original one: never the table it learned from, and rather one with few other columns.
    const others = (n) => Object.keys(tables[n].original.types).filter((c) => !part.columns.includes(c)).length;
    const fresh = fits.filter((n) => (n !== own(part) || newer) && n !== run.table).sort((a, b) => others(b) - others(a)), start = part.name === first ? fresh.at(-1) ?? "" : stays ? own(part) : fresh.at(-1) ?? "";
    const label = (n) => (n === run.table ? `${n} (it learned from this one)` : n !== own(part) ? n : n === first && !part.earlier && !newer ? `${n} (it learned from this one)` : `${n}, as it is in the project, imported ${when(tables[n].original.imported ?? part.imported)}`);
    const pick = select([...(start ? [] : [["", fits.length ? "Choose a table" : "No table has its columns"]]), ...fits.map((n) => [n, label(n)])], start);
    pick.required = true;
    return { part, pick, node: field(part.name === first ? `New rows of ${part.name}` : part.earlier ? `Earlier rows of ${part.earlier}` : `Rows of ${part.name}`, pick, part.earlier ? `What came before the new rows. The new rows also count for each other.` : `Like ${part.file}, with ${brief(part.columns)}.`) };
  });
  return {
    node: h("div", { class: "form" }, h("p", null, h("small", null, `Every row of ${first} gets an answer. The tables are cleaned and put together as they were for training.`)), picked.map((p) => p.node)),
    read: () => Object.fromEntries(picked.map((p) => [p.part.name, p.pick.value])),
    first,
  };
}

function useForm(app, options, model, result, ahead, kept, why) {
  const { tables } = app.view, names = Object.keys(tables), isRun = model.startsWith("run:"), { run, inputs } = sourceOf(app, model), learned = run?.table ?? app.view.split?.table;
  // A model keeps the names it learned. Those of the file count, and all that the table gave its columns since.
  const named = (n) => new Set([...Object.keys(tables[n].original.types), ...Object.keys(tables[n].types), ...tables[n].steps.flatMap((s) => (s.op === "rename" ? Object.values(s.names) : []))]);
  const lacks = (n) => ((has) => inputs.filter((c) => !has.has(c)))(named(n)), fits = names.filter((n) => !lacks(n).length);
  // Rows that the model has not learned from come first. A table that lacks its columns can be chosen, to see which.
  const first = (ahead && fits.includes(learned) ? learned : null) ?? fits.findLast((n) => n !== learned) ?? "", about = (n) => (lacks(n).length ? `${n} (misses ${plural(lacks(n).length, "column")})` : n === learned && !ahead ? `${n} (it learned from this one)` : n);
  const rows = select([...(first ? [] : [["", fits.length || !names.length ? "Choose a table" : "No table has its columns"]]), ...names.map((n) => [n, about(n)]), ...(run?.originals?.ready ? [[ORIGINALS, "I have the original tables"]] : []), ...(ahead || !run ? [] : [[BY_HAND, "Type a row by hand"]])], first);
  rows.required = true;
  const misses = h("div", { role: "status" });
  /** Name the columns that the chosen table lacks, with those that may be the same ones. Nothing can be worked out until then. */
  const fit = async () => {
    if (rows.value === BY_HAND || rows.value === ORIGINALS) {
      const main = holder.querySelector(".go > .main");
      if (main) main.disabled = false;
      return misses.replaceChildren();
    }
    const chosen = rows.value, gone = chosen && !rows.same ? lacks(chosen) : [], off = holder.querySelector(".go > .main");
    if (off) off.disabled = gone.length > 0;
    if (rows.same) return;
    misses.replaceChildren();
    if (!gone.length) return;
    const { missing, similar, same, said } = await app.act("missing_columns", { table: chosen, ...(isRun ? { run: model.slice(4) } : { model }) });
    if (rows.value !== chosen) return;
    if (!missing.length) { // answered before, for files with these columns
      if (off) off.disabled = false;
      return misses.replaceChildren(...Object.entries(said).map(([column, wanted]) => usedAs(column, wanted, async () => {
        await app.act("forget_names", { table: chosen, model });
        fit();
      })));
    }
    if (same.length === missing.length) return misses.replaceChildren(sameColumns(chosen, same, rows, () => holder.querySelector(".go > .main")));
    misses.replaceChildren(notice("warn", `${chosen} lacks ${brief(missing)}, which the model needs. ${similar.length ? `Similar in this table: ${brief(similar)}. If one of them is the same column, give it the name of the model on the page for cleaning.` : `Add a file that has ${missing.length > 1 ? "them" : "it"}.`}`));
  };
  const jobs = { predict: predictForm, drift: driftForm };
  const holder = h("div"), typing = h("div");
  const show = (job) => {
    holder.replaceChildren(jobs[job](app, model, rows, result, ahead, kept));
    fit();
  };
  // A row that is typed has no file, so what is asked for a table goes out of sight.
  let tried = null, parts = null;
  const byHand = () => {
    const on = rows.value === BY_HAND;
    if (on && !tried) {
      const hand = tryParts(app, model.replace(/^run:/, ""));
      tried = { fields: hand.fields, answer: section("What the model says", null, hand.answer) };
    }
    rows.originals = null;
    if (rows.value === ORIGINALS) rows.originals = parts ??= originalTables(app, run);
    typing.replaceChildren(...(on ? [tried.fields] : rows.originals ? [parts.node] : []));
    holder.hidden = work.hidden = on;
    if (on) result.replaceChildren(tried.answer);
    else if (tried?.answer.isConnected) result.replaceChildren();
  };
  rows.addEventListener("change", () => {
    delete rows.same; // the answer was about another table
    byHand();
    fit();
  });
  const job = (key, text, off) => tick(text, h("input", { type: "radio", name: "job", checked: key === "predict", disabled: off, onchange: () => show(key) }));
  const work = h("fieldset", { "aria-label": "What to do" }, job("predict", ahead ? "Forecast" : "Predict"), job("drift", `${ahead ? "Check the accuracy on newer rows" : "Compare with the training rows"}${isRun ? " (register the run first)" : ahead ? "" : " (drift)"}`, isRun));
  show("predict");
  const cannot = run?.originals?.why && h("small", null, `New files of the original tables cannot be used: ${run.originals.why}`);
  return [h("h2", null, "Use a model"), field("Model", select(options, model, (m) => app.go("deploy", { model: m })), why), field(ahead ? "History" : "Rows", rows, ahead ? "The forecast starts after the last date in this table." : !first && ["Add the file with new rows on the ", h("a", { href: app.address("data") }, "Data page"), "."]), misses,
    cannot, work, typing, holder];
}

/** An answer that was given stays in sight, with the way back. */
const usedAs = (column, wanted, back) => h("p", null, `${column} is used as ${wanted}. `, button("Change", back, "text", { "aria-label": `Change what ${column} is used as` }));

/** Columns that may be those of the model under another name. Nothing is matched before somebody says so. */
function sameColumns(chosen, same, rows, main) {
  const box = h("div", { class: "form" }), left = new Set(same), yes = {};
  const draw = () => box.replaceChildren(...same.map((s) => (left.has(s)
    ? notice("warn", `The model needs ${s.column}. ${chosen} has ${s.candidate}${s.similar_values ? ", with similar values" : s.similar_values === false ? ", but its values look different" : ""}. Is it the same column?`, button(`Yes, use it as ${s.column}`, () => {
      left.delete(s);
      yes[s.candidate] = s.column;
      if (!left.size) {
        rows.same = yes;
        main().disabled = false;
      }
      draw();
      (box.querySelector("button") ?? main()).focus();
    }))
    : usedAs(s.candidate, s.column, () => {
      left.add(s);
      delete yes[s.candidate];
      delete rows.same;
      main().disabled = true;
      draw();
    }))));
  draw();
  return box;
}

const runOf = (app, id) => [...app.view.runs, ...app.view.patterns].find((r) => r.id === id);
/** What a run or a registered version does. */
const taskOf = (app, model) => (model.startsWith("run:") ? runOf(app, model.slice(4)) : versionOf(app, model)).task;
/** The run behind a model, and the columns it needs. */
function sourceOf(app, model) {
  if (model.startsWith("run:")) return { run: runOf(app, model.slice(4)), inputs: runOf(app, model.slice(4)).inputs ?? [] };
  const version = versionOf(app, model);
  return { run: runOf(app, version.run), inputs: Object.keys(version.inputs) };
}
function versionOf(app, model) {
  const [name, version] = model.split("@"), { production, versions } = app.view.models.find((m) => m.name === name);
  return versions.find((v) => v.version === Number(version ?? production)) ?? versions.at(-1);
}

function predictForm(app, model, rows, result, ahead, kept) {
  const names = Object.keys(app.view.tables), contract = select([["", "Standard columns"], ...names.map((n) => [n, `Same as "${n}"`])], ""), file = input("", { required: true });
  // The name says what is in the file, so that the next one does not take its place. It follows the choice of rows until somebody types one.
  let typed = false;
  const [title, version] = model.split("@"), about = model.startsWith("run:") ? `run-${model.slice(4)}` : `${title}-${version ?? app.view.models.find((m) => m.name === title).production}`;
  const suggest = () => { if (!typed) file.value = `${rows.value === ORIGINALS ? "tables" : rows.value || "rows"}-${about}.csv`.replace(/[^\p{L}\p{N}._-]+/gu, "_").replace(/^\.+/, ""); };
  file.addEventListener("input", () => (typed = file.value !== ""));
  rows.onchange = suggest;
  suggest();
  const task = taskOf(app, model), found = { clustering: "How well it fits", anomaly: "The score" }[task], choice = found ?? ({ classification: "The chance", survival: "The chances over time" })[task];
  const ranged = ["regression", "classification"].includes(task) && sourceOf(app, model).run?.settings?.range;
  const output = ranged ? select([["range", `${task === "classification" ? "The answer and the likely classes" : "The answer and its range"} (${inTen(ranged.share)})`], ["label", "The answer"], ...(task === "classification" ? [["both", "Also all chances"]] : [])], "range") : select([["label", task === "survival" ? "The risk" : "The answer"], ["probability", choice], ["both", "Both"]], found ? "both" : "label"), live = !model.startsWith("run:") && checkbox(false), reasons = select([["0", "No"], ["3", "The 3 strongest"], ["5", "The 5 strongest"]], "0");
  const survival = task === "survival", unit = survival && sourceOf(app, model).run?.target, bare = survival && sourceOf(app, model).run?.risk_only, since = select([["", "No, they start now"]], ""), within = input("", { type: "number", min: 0, step: "any", placeholder: "The time of the model" });
  const written = (choice || ranged) && !bare && field("Write", output, ranged ? "The range holds on average, over many rows like those learned from. It does not know of changes that come later." : task === "clustering" ? "Every row gets a group, also one that is far from all of them." : task === "anomaly" && "The limit is the one learned from the first rows, so the share that is flagged can differ." || survival && "A risk of 2 is twice the usual one. The chances say how likely it has happened by each time.");
  since.addEventListener("change", () => (written.hidden = since.value !== "")); // the answer is then this chance
  const suggested = () => since.replaceChildren(...[["", "No, they start now"], ...Object.entries(app.view.tables[rows.value === ORIGINALS ? sourceOf(app, model).run?.table : rows.value]?.types ?? {}).filter(([, kind]) => ["integer", "number"].includes(kind)).map(([c]) => [c, `Yes, for its ${c}`])].map(([value, words]) => h("option", { value }, words)));
  suggested();
  rows.onchange = () => { suggest(); suggested(); };
  const under = survival && !bare && h("div", { class: "form" }, field("Have the new rows already been running for a while?", since, "Choose the column with how long each one has been there."), field(`How far ahead${unit ? ` (${unit})` : ""}`, within, "The answer is then the chance that it happens within this time from now, for a row that got this far. The other columns must say how the row was at its start."));
  const others = !ahead && checkbox(false);
  return form(ahead ? "Forecast" : "Predict", async (say) => {
    if (!rows.value) throw new ApiError({ title: "Choose the table with the rows first." });
    const source = model.startsWith("run:") ? { run: model.slice(4) } : { model }, from = rows.originals ? Object.values(rows.originals.read()).join(", ") : rows.value;
    const r = await app.run("score", { ...source, ...(rows.originals ? { original_tables: rows.originals.read() } : { source: rows.value }), name: file.value, contract: contract.value || null, ...(ahead ? {} : { reasons: Number(reasons.value) }), ...(choice || ranged ? { output: contract.value && ranged ? "label" : output.value } : {}), ...(live ? { live: live.checked } : {}), ...(survival && since.value ? { since: since.value, ahead: Number(within.value) || null } : {}), ...(rows.same ? { rename: rows.same } : {}), ...(others ? { skip_bad: others.checked } : {}) }, `${ahead ? "Forecast from" : "Predict"} ${from}`, { say });
    if (!r) return;
    if (live && live.checked) app.lookForAlerts();
    const last = (path) => path.split(/[\\/]/).at(-1), fetched = (path) => async () => save(await blob(`${app.home()}/exports/${url(last(path))}`), last(path));
    const chart = ahead && !rows.originals ? await futureChart(app, source, rows.value) : null;
    result.replaceChildren(section(ahead ? `${num(r.rows)} forecast values from ${from}` : `${num(r.rows)} predictions for ${from}`, [r.rejected > 0 && button("Download the rows left out", fetched(r.rejects)), button("Download", fetched(r.path), "main")],
      !chart && r.notes.length > 0 && notice("warn", "Read before you use them:", list(r.notes)),
      h("p", null, "Written to ", h("code", null, r.path), ahead ? ", with a manifest beside it." : ", in the original order, with a manifest beside it.", r.replaced && " It took the place of an earlier file with this name.", live && live.checked && [" They count as use of the model, see ", h("a", { href: app.address("deploy", { tab: "watch", model }) }, "Watch"), "."]), chart, kept && h("p", null, button("Correct by hand", () => kept.keep(rows.value)), " ", h("small", null, "Put your own numbers beside it, and see later which were closer.")),
      !chart && r.first && r.rows > r.first.length && h("p", null, `The ${r.under_way ? "highest" : "first"} ${r.first.length} of ${num(r.rows)} rows. All of them are in the file${r.under_way ? ", in the original order" : ""}.`),
      !chart && r.first && table(r.columns.map((key) => ({ key, num: typeof r.first[0]?.[key] === "number", sort: r.rows === r.first.length, ...(r.first.every((x) => Number.isInteger(x[key])) ? { render: (x) => String(x[key]) } : {}) })), r.first, { label: r.rows > r.first.length ? `The first ${r.first.length} of ${num(r.rows)} rows` : "All rows" })));
  }, under, written, task !== "clustering" && !ahead && field("Reasons for each row", reasons, task === "anomaly" ? "The columns that make the row stand out, with their usual value." : "The columns that pushed the prediction most (SHAP)."), live && tick("Count these rows as real use of the model", live), fold(ahead ? "File name" : "Layout and file name", !ahead && field("Columns", contract, "For a file that must match an example, such as a submission."), field("File name", file), others && tick("Leave out rows with a value that does not fit, and answer the others", others)));
}

function driftForm(app, model, rows, result, ahead) {
  const minimum = input(1000, { type: "number", min: 50 });
  return form(ahead ? "Check" : "Compare", async (say) => {
    if (!rows.value) throw new ApiError({ title: "Choose the table with the rows first." });
    const from = rows.originals ? Object.values(rows.originals.read()).join(", ") : rows.value;
    const r = await app.run("drift", { model, source: rows.originals ? rows.originals.read() : rows.value, min_rows: Number(minimum.value), ...(rows.same ? { rename: rows.same } : {}) }, "Compare with the training rows", { say });
    if (!r) return;
    if (r.status === "too few rows") return result.replaceChildren(notice("warn", r.message));
    if (r.kind === "forecast") return result.replaceChildren(accuracyResult(app, r, model, from));
    const title = `${from} compared with the training rows of ${model}`, all = [r.prediction, ...r.columns], said = { ok: "No clear change.", warning: "Some columns changed.", alert: "Clear change. Check before you trust the predictions." }[r.status];
    const tone = { warning: "warn", alert: "bad" };
    const columns = [{ key: "column", label: "Column" }, { key: "status", label: "Result", render: (c) => h("span", { class: tone[c.status] }, c.status) }, { key: "psi", label: "Shift", num: true, sort: true, render: (c) => (c.psi == null ? "–" : c.psi.toFixed(3)) }, { key: "missing_before", label: "Missing then", num: true, render: (c) => pct(c.missing_before) }, { key: "missing_now", label: "Missing now", num: true, sort: true, render: (c) => pct(c.missing_now) }, { key: "news", label: "New values", wrap: true, render: (c) => c.news }];
    const lines = all.map((c) => ({ ...c, news: c.new_values?.join(", ") ?? c.note ?? "" })), scope = `${plural(r.rows, "row")} compared with ${num(r.training_rows)} training rows`;
    result.replaceChildren(section(title, button("Add to report", () => app.keep({ from: r, title, table: rows.originals ? rows.originals.read()[rows.originals.first] : rows.value, text: said, scope, columns, rows: lines })), h("p", { class: "lead" }, said),
      h("p", null, `${scope}. Drift is not accuracy: when outcomes are known, score them too.${r.read ? ` ${r.read}` : ""}`), table(columns, lines),
      h("p", null, h("small", null, `Shift is the population stability index: a warning from ${r.limits.warning}, an alert from ${r.limits.alert}.`))));
    return undefined;
  }, ahead ? h("small", null, "The last periods of these rows are forecast from the rows before them, then compared with what happened.") : fold("Options", field("Fewest rows needed", minimum, "Few rows look different by chance.")));
}

// ---- where a file comes from

function originPart(app) {
  const holder = h("div", { class: "form" }), file = select([["", "Choose a file"]], "", () => file.value && show(file.value));
  const path = input("", { placeholder: "C:\\work\\predictions.csv" });
  const show = async (name) => {
    holder.replaceChildren();
    const found = await app.act("as_finding", { tool: "origin_of_predictions", arguments: { file: name } });
    holder.replaceChildren(h("p", { class: "lead" }, found.text), table(found.columns.map((c) => ({ ...c, head: c.key === "what", wrap: true })), found.rows, { label: found.title }), h("p", null, h("small", null, found.scope)),
      h("div", { class: "tools" }, button("Add to report", () => app.keep(found), "text"), h("a", { href: app.address("model", { run: found.run }) }, `Open run ${found.run}`)));
  };
  const part = fold("Where does a prediction file come from?", field("File of this project", file), form("Trace", () => show(path.value), field("Or its path on this computer", path, "The manifest that was written with it has to be beside it.")), holder);
  part.addEventListener("toggle", async () => {
    if (part.open) file.replaceChildren(...[["", "Choose a file"], ...(await app.act("prediction_files", {})).map((f) => [f.file, `${f.file}, ${when(f.created)}`])].map(([value, words]) => h("option", { value }, words)));
  });
  return part;
}

// ---- right: versions

/** What is written about the run of a version now. The version itself holds what was written when it was registered. */
const noteOf = (app, id) => runOf(app, id)?.about.note && h("small", { class: "differs" }, runOf(app, id).about.note);

function versionTable(app, m) {
  const score = (scores, v) => (scores ? `${metricName(v.metric)} ${num(scores[v.metric])}` : "not done");
  const last = m.live_since, waived = last?.waived ?? [];
  return section(`Versions of ${m.name}`, m.back_to ? button("Roll back…", () => rollBack(app, m)) : null, table([
    { key: "version", label: "Version", render: (v) => (v.production ? h("b", null, `${v.version}, in production`) : v.withdrawn ? [String(v.version), h("small", { class: "warn" }, ` taken out of use on ${dayOf(v.withdrawn.time)}`)] : String(v.version)) },
    { key: "do", label: "", render: (v) => h("div", { class: "row" }, !v.production && !v.withdrawn && button("Promote…", () => promote(app, m, v.version), "text", { "aria-label": `Promote ${m.name} version ${v.version}` }), v.withdrawn ? button("Put back into use…", () => putBack(app, m, v), "text", { "aria-label": `Put ${m.name} version ${v.version} back into use` }) : others(app, m, v)) },
    // Nobody can tell which rows a version from another project learned from, so it cannot be compared fairly.
    m.versions.find((v) => v.production)?.run && compares(m) && { key: "beside", label: "Beside the live one", wrap: true, render: (v) => (v.production || v.withdrawn || !v.run ? "" : [v.beside_live && h("span", { class: v.beside_live.verdict === "worse" ? "bad" : "" }, `${SAID[v.beside_live.verdict]} `), button(v.beside_live ? "Again…" : "Compare…", () => compareDialog(app, m, v), "text", { "aria-label": `Compare ${m.name} version ${v.version} with the live version` })]) },
    { key: "card", label: "Card", render: (v) => button("Read", () => cardDialog(app, `${m.name}@${v.version}`), "text", { "aria-label": `Read the card of ${m.name} version ${v.version}` }) },
    { key: "label", label: "Model", wrap: true, render: (v) => [v.label, noteOf(app, v.run)] }, { key: "run", label: "Run", render: (v) => (v.run ? h("a", { href: app.runAddress(app.view.patterns.find((r) => r.id === v.run) ?? { id: v.run }) }, v.run) : `from ${v.added.file}`) },
    { key: "validation", label: "Validation", render: (v) => score(v.validation, v) }, { key: "test", label: "Test rows", render: (v) => (["clustering", "anomaly"].includes(v.task) ? "no target" : score(v.test, v)) }, { key: "created", label: "Registered", render: (v) => when(v.created) },
  ].filter(Boolean), m.versions.toReversed()), besideParts(app, m),
  h("p", null, last ? `Version ${last.version} ${HAPPENED[last.event] ?? "went live"} on ${when(last.time)} by ${last.by}: “${last.reason.replace(/\.$/, "")}”.` : "No version is in production yet.",
    waived.length > 0 && h("span", { class: "warn" }, `${last.event === "model promoted" ? "" : " When it was promoted,"} ${plural(waived.length, "check")} did not pass and ${waived.length === 1 ? "was" : "were"} set aside: ${waived.join(", ")}.`), last && [m.production ? " " : " Nothing is in production since. ", h("a", { href: app.address("project") }, "Log")]));
}

const HAPPENED = { "model rolled back": "was put back", "model put back into use": "was put back into use", "model taken out of use": "was taken out of use" };
const dayOf = (iso) => new Date(iso).toLocaleDateString([], { dateStyle: "medium" });

/** What is seldom done with a version. */
function others(app, m, v) {
  const [opener, menu] = more(button("Take out of use…", () => takeOut(app, m, v)));
  opener.setAttribute("aria-label", `More for ${m.name} version ${v.version}`);
  return [opener, menu];
}

/** A model file from elsewhere becomes the next version. Nothing goes live by it. */
function addModel(app) {
  const file = h("input", { type: "file", accept: ".lcml", required: true }), name = input("", { placeholder: "As in the file" });
  const { close } = dialog("Add a model file", form("Add", async (say) => {
    const sent = await upload(app.id, file.files[0], say);
    if (!sent) return;
    const { result: r } = await start(app.id, "add_model", { upload: sent.upload, name: name.value.trim() || null }, `Add ${file.files[0].name}`, say);
    if (!r) return;
    close();
    toast(r.already_here ? r.note : `${r.model} version ${r.version} was added. It is not in production.`);
    app.reload();
  }, field("Model file (.lcml)", file), field("Name here", name, "A name stands for one question. Give another one when it is taken by a model for something else."),
  h("p", null, "The file is checked first: every checksum, and that known rows get their known answers here too. What only the other project knows, such as how it did on its test rows, you confirm when you promote it.")), [closer("Cancel")]);
}

const COPIES = "One that was started from a copied file cannot know, so stop it yourself.";

function takeOut(app, m, v) {
  const by = person(), reason = h("textarea", { rows: 2, required: true });
  const effect = v.production ? `Version ${v.version} is in production. Services and streams that use this project stop answering within seconds, and nothing takes its place until you ${m.back_to ? `roll back to version ${m.back_to} or ` : ""}promote another version.` : `Services and streams that were started for version ${v.version} of this project stop answering within seconds.`;
  const asked = form("Take out of use", async () => {
    remember(by);
    await app.act("withdraw", { name: m.name, version: v.version, by: by.value, reason: reason.value, expected: m.production ?? 0 });
    close();
    toast(`${m.name} version ${v.version} is out of use.`);
    app.reload();
  }, h("p", null, `${effect} ${COPIES}`), field("Your name", by), field("Reason", reason, "Written to the audit log. Whoever asks a service only sees the date."));
  asked.querySelector(".main").classList.add("delete");
  const { close } = dialog(`Take ${m.name} version ${v.version} out of use`, asked, [closer("Cancel")]);
}

function putBack(app, m, v) {
  const by = person(), reason = h("textarea", { rows: 2, required: true }), again = v.withdrawn.was_live && !m.production;
  const { close } = dialog(`Put ${m.name} version ${v.version} back into use`, form("Put back", async () => {
    remember(by);
    const r = await app.act("put_back", { name: m.name, version: v.version, by: by.value, reason: reason.value });
    close();
    toast(r.production === v.version ? `${m.name} version ${v.version} is in production again.` : `${m.name} version ${v.version} can be used again.`);
    app.reload();
  }, h("p", null, `${v.withdrawn.by} took it out of use on ${when(v.withdrawn.time)}: “${v.withdrawn.reason.replace(/\.$/, "")}”.`),
  h("p", null, again ? "It was in production then and nothing took its place, so it is in production again after a check of its files." : "Services that were started for this version answer again. It does not go to production by this."), field("Your name", by), field("Reason", reason)), [closer("Cancel")]);
}

const SAID = { better: "Clearly better", same: "No clear difference", worse: "Clearly worse", unknown: "Not known" };
const compares = (m) => ["classification", "regression"].includes(m.versions.at(-1).task);

/** Ask on which rows a version is compared with the one in production. against.py works it out. */
function compareDialog(app, m, v) {
  const tables = Object.keys(app.view.tables), by = person(), sure = checkbox(false, { required: true }), opens = tick("Open the locked test rows for both versions", sure);
  const rows = select([["", `The locked test rows of version ${v.version}`], ...tables.map((t) => [t, `${t}, which holds what happened`])], "", () => {
    opens.hidden = rows.value !== "";
    sure.required = rows.value === "";
  });
  const { close } = dialog(`Compare version ${v.version} with version ${m.production}`, form("Compare", async (say) => {
    remember(by);
    const found = await app.run("compare_versions", { first: `${m.name}@${v.version}`, source: rows.value || null, by: by.value }, `Compare ${m.name} version ${v.version} with version ${m.production}`, { say });
    close();
    if (found) app.reload();
  }, h("p", null, "Both versions answer the same rows. Rows that one of them learned from are left out, by id or by date."), field("Rows", rows), opens, field("Your name", by, "Written to the audit log.")), [closer("Cancel")]);
}

/** What the comparisons with the version in production say, each with its range. */
function besideParts(app, m) {
  return m.versions.filter((v) => v.beside_live && !v.production).toReversed().map((v) => {
    const r = v.beside_live, model = `${m.name}@${v.version}`, title = `Version ${v.version} beside version ${m.production}, in production`, sign = r.higher ? 1 : -1;
    const keep = async () => app.keep(await app.act("as_finding", { tool: "compare_versions", arguments: { first: model } }));
    const ends = r.low == null ? null : [sign * r.low, sign * r.high].sort((a, b) => a - b), name = metricName(r.metric);
    const rows = [{ what: `Version ${v.version}`, score: r.score }, { what: `Version ${m.production}`, score: r.other }, { what: "Difference", score: sign * r.lead, low: ends?.[0], high: ends?.[1] }];
    return h("div", { class: "form" }, h("h3", null, title), h("p", { class: "lead" }, r.words),
      ends ? chart({ title, keep, svg: intervals(title, [{ label: "Difference", estimate: sign * r.lead, interval: ends, tip: `${scoreText(r.metric, sign * r.lead)}\n${scoreText(r.metric, ends[0])} to ${scoreText(r.metric, ends[1])}` }], { label: `${name}: version ${v.version} minus version ${m.production}. The dashed line means no difference.` }),
        data: { columns: [{ key: "what", label: "Version" }, { key: "score", label: name, num: true }, { key: "low", num: true }, { key: "high", num: true }], rows }, note: `${r.higher ? "Right" : "Left"} of the dashed line, version ${v.version} is better. The line is the 95% range.` })
        : h("div", { class: "tools" }, button("Add to report", keep, "text")));
  });
}

/** Do what was decided in a dialog. When production changed since the page was drawn, the page shows it behind the message. */
async function decide(app, action, params) {
  try {
    return await app.act(action, params);
  } catch (error) {
    if (error.code === "changed") app.reload();
    throw error;
  }
}
const FOLLOWS = "Services and streams that were started for production change to it by themselves within seconds.";

async function promote(app, m, version) {
  const { name } = m, gates = await app.act("gates", { name, version }), failed = gates.filter((g) => !g.passed), blocked = failed.some((g) => !g.waivable);
  const by = person(), reason = h("textarea", { rows: 2, required: true }), waive = checkbox(false, { required: true });
  const { close } = dialog(`Promote ${name} version ${version}`, [
    table([{ key: "gate", label: "Check" }, { key: "passed", label: "Result", render: (g) => h("span", { class: g.passed ? "" : g.known === false ? "warn" : "bad" }, g.passed ? "passed" : g.known === false ? "not known" : "failed") }, { key: "detail", label: "Evidence", wrap: true }], gates),
    blocked ? notice("bad", "This version cannot be promoted. A failed check here cannot be set aside.") : form("Promote", async () => {
      remember(by);
      await decide(app, "promote", { name, version, by: by.value, reason: reason.value, waive: failed.length > 0, expected: m.production ?? 0 });
      close();
      toast(`${name} version ${version} is in production.`);
      app.reload();
    }, h("p", null, `${m.production ? `Production goes from ${m.production} to ${version}. ${FOLLOWS}` : `Version ${version} is the first one in production.`}`), field("Your name", by), field("Reason", reason, "Written to the audit log."), failed.length > 0 && tick(`Promote although ${plural(failed.length, "check")} ${failed.some((g) => g.known !== false) ? "did not pass" : failed.length === 1 ? "is not known here" : "are not known here"}. This is recorded.`, waive)),
  ], [closer("Cancel")]);
}

function rollBack(app, model) {
  const by = person(), reason = h("textarea", { rows: 2, required: true });
  const { close } = dialog(`Roll back ${model.name}`, form("Roll back", async () => {
    remember(by);
    const r = await decide(app, "rollback", { name: model.name, by: by.value, reason: reason.value, expected: model.production ?? 0 });
    close();
    toast(`Version ${r.production} is in production again.`);
    app.reload();
  }, h("p", null, `${model.production ? `Production goes from ${model.production} back to ${model.back_to}` : `Version ${model.back_to} goes back to production`}, after a check of its files. ${FOLLOWS}`), field("Your name", by), field("Reason", reason)), [closer("Cancel")]);
}

// ---- right: commands for other places

function elsewhere(app, model, ahead) {
  const inside = `-p "${app.view.folder}"`, isRun = model.startsWith("run:"), which = isRun ? `--run ${model.slice(4)}` : `--model "${model}"`, own = !isRun && versionOf(app, model).runs_project_code ? " --allow-code" : "", today = new Date().toISOString().slice(0, 10), watched = isRun ? "" : " With --watch, its use shows up under Watch.";
  const follows = isRun || model.includes("@") ? " It stays on this version." : " It changes by itself when another version goes to production, and names its version in every answer.";
  const ways = {
    schedule: ["On a schedule", `ithax-ml score ${inside} ${which} --in new.csv --out predictions.csv --run-key ${today}${ahead ? "" : " --rejects rejected.csv"}${isRun ? "" : " --watch"}`, `Scores a file once per key, checks the model first and writes a manifest beside the output.${ahead ? "" : " Rows with a value that does not fit go to rejected.csv with the reason. Without --rejects, one such row stops the file."}${watched}`],
    ...(isRun ? {} : {
      service: ["As a web service", `ithax-ml serve ${inside} --model "${model}" --port 8080 --watch${own}`, `Other computers can only reach it with an API key. Its description with every column, for programs and programmers, is at /openapi.json.${ahead ? "" : " One bad row refuses the request. Send \"on_error\": \"skip\" with the rows, and the others get their answers."}${follows}${watched}`],
      ...(ahead ? {} : { stream: ["On a stream", `ithax-ml stream ${inside} --model "${model}" --in events.jsonl --out scored.jsonl --watch${own}`, `Reads JSON lines as they arrive. For a new file per day, write a pattern such as --in "events-*.jsonl": the files are read in order of name. A row that cannot be scored goes to scored.jsonl.rejects.jsonl. After a restart, a row can be scored twice but never skipped.${follows}${watched}`] }),
      always: ["Always, on this computer"],
      alert: ["As a message when something is wrong", `ithax-ml live ${inside} --model "${model}" --on-alert "python tell.py"`, "Run it every night. It starts your command once per alert and gives it the verdict as JSON on its standard input. Your command can send an e-mail or a message; the app itself sends nothing."],
      package: ["On another computer", `ithax-ml model package ${inside} "${model}" --out model.lcml\nithax-ml model verify model.lcml${own}`, "One file with the model, checksums and known answers. “ithax-ml model add model.lcml” takes it into a project there, or the button “Add a model file…” on the tab Versions. Both check first that it predicts the same."],
      ...(ahead || !compares(app.view.models.find((m) => m.name === model.split("@")[0])) ? {} : { month: ["Every month, with training", [
        `ithax-ml score ${inside} --model "${model}" --in new.csv --out predictions.csv --watch`, `ithax-ml live ${inside} --model "${model}" --outcomes outcomes.csv`,
        `ithax-ml drift ${inside} --model "${model}" --in new.csv`, `ithax-ml model renew ${inside} "${model}" --rows new.csv --compare`].join("\n"),
      "Put these lines into monthly.sh on Linux or a Mac, and into monthly.cmd on Windows. They score the new rows, add what happened, look for drift, train again and compare the new version with this one. Then let the computer start the file, on Linux with cron (0 2 1 * * sh /path/monthly.sh), on Windows with the Task Scheduler (schtasks /Create /TN monthly /SC MONTHLY /D 1 /ST 02:00 /TR C:\\path\\monthly.cmd). A person promotes the new version."] }),
      drift: [ahead ? "As a regular accuracy check" : "As a nightly drift check", `ithax-ml drift ${inside} --model "${model}" --in new.csv`, ahead ? "Ends with code 5 when the forecast became much less accurate." : "Ends with code 5 when the rows clearly changed."],
    }),
  };
  const text = h("pre"), about = h("p"), always = h("div", { class: "form" });
  const once = h("div", { class: "form" }, about, text, h("p", { class: "row" }, button("Copy command", () => copyText(text.textContent), "text")));
  const show = (way) => {
    [once.hidden, always.hidden] = [way === "always", way !== "always"];
    if (way === "always") return always.hasChildNodes() || always.append(...keepRunning(app, model, ahead));
    text.textContent = ways[way][1];
    about.textContent = ways[way][2];
    return undefined;
  };
  const way = select(Object.entries(ways).map(([k, [words]]) => [k, words]), "schedule", show, { "aria-label": "Where to run it", style: { width: "auto" } });
  show("schedule");
  const describe = async () => save(new Blob([JSON.stringify(await app.act("describe_model", { model }), null, 2)], { type: "application/json" }), `${model.replace("@", "-")}-openapi.json`);
  return fold("For programmers", h("p", null, way), once, always, !isRun && h("p", { class: "row" }, button("Save the description of the service (OpenAPI)", describe, "text")));
}

const SYSTEMS = [["systemd", "Linux (systemd)"], ["task", "Windows, as a scheduled task"], ["winsw", "Windows, as a service (WinSW)"]];

/** The file and the commands that keep a model running, also after a restart. The app only writes them. */
function keepRunning(app, model, ahead) {
  const jobs = [["service", "The web service"], ...(ahead ? [] : [["stream", "The stream"]])], holder = h("div", { class: "form" });
  const job = select(jobs, "service", () => draw()), system = select(SYSTEMS, navigator.userAgent.includes("Windows") ? "task" : "systemd", () => draw());
  const user = input("", { placeholder: "You", onchange: () => draw() }), boot = checkbox(true, { onchange: () => draw() });
  let latest = 0;
  const part = (title, text) => [h("h3", null, title), h("pre", null, text), h("p", { class: "row" }, button("Copy", () => copyText(text), "text", { "aria-label": `Copy: ${title}` }))];
  const draw = async () => {
    const mine = ++latest;
    let shown;
    try {
      const r = await app.act("keep_running", { model, job: job.value, system: system.value, user: user.value.trim() || null, with_computer: boot.checked });
      shown = [h("h3", null, `1. The file ${r.file}`), h("pre", null, r.text), h("p", { class: "row" }, button("Save the file", () => save(new Blob([r.text], { type: "text/plain" }), r.file), "text")),
        r.note && h("p", null, r.note), part("2. Install and start it, in the folder of the file", r.commands), part("See how it does", r.look), part("Take it away again", r.remove)];
    } catch (error) {
      shown = [notice("bad", error.message)];
    }
    if (mine === latest) holder.replaceChildren(...shown.flat(9).filter(Boolean));
  };
  draw();
  return [h("p", null, "It keeps running when nobody is signed in, and starts again after a fault. The app only writes the text, because installing it takes an administrator."),
    ...(jobs.length > 1 ? [field("What", job)] : []), field("System", system), field("User it runs as", user, "Use one that may read this project folder."), tick("Start it with the computer", boot), holder];
}
