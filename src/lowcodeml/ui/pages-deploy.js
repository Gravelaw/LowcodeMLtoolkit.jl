// Deploy: use a model on new rows, watch for drift, and move versions in and out of production.
import { blob, button, checkbox, closer, copyText, dialog, empty, field, fold, form, h, input, list, notice, num, pct, plural, save, section, select, split, table, tick, toast, url, when } from "./core.js";
import { accuracyResult, futureChart } from "./pages-forecast.js";
import { liveSection } from "./pages-live.js";
import { metricName, person, remember } from "./pages-model.js";

export async function deployPage(app) {
  const { models } = app.view, runs = [...app.view.runs, ...app.view.patterns].sort((a, b) => a.id.localeCompare(b.id)), page = { title: "Deploy", about: "Use a model on new rows, and keep an eye on how it does." };
  const versions = models.flatMap((m) => [...(m.production ? [[m.name, `${m.name}, in production (${m.production})`]] : []), ...m.versions.map((v) => [`${m.name}@${v.version}`, `${m.name}, version ${v.version}`])]);
  const options = [...versions, ...runs.toReversed().map((r) => [`run:${r.id}`, `Run ${r.id}, ${r.label} (not registered)`])];
  if (!options.length) return { ...page, body: empty("No model to use yet", h("p", null, "Train a model on the ", h("a", { href: app.address("model") }, "Model page"), ", or find groups or unusual rows on ", h("a", { href: app.address("explore") }, "Explore"), ", first. Then it can answer for new rows here, on a schedule, as a service or in a stream.")) };
  const model = options.some(([k]) => k === app.query.model) ? app.query.model : options[0][0];
  const ahead = taskOf(app, model) === "forecasting";
  const result = h("div", { class: "says" });
  return { ...page, body: split(useForm(app, options, model, result, ahead), [
    models.length ? models.map((m) => versionTable(app, m)) : section("Registered models", null, h("p", null, "No registered model yet. A registered version never changes, can be promoted to production, and can be rolled back. Register one from a run on the ", h("a", { href: app.address("model") }, "Model page"), ", or from groups or unusual rows on ", h("a", { href: app.address("explore") }, "Explore"), ".")),
    result, !model.startsWith("run:") && liveSection(app, model), elsewhere(app, model, ahead),
  ]) };
}

// ---- left: predict or check

function useForm(app, options, model, result, ahead) {
  const names = Object.keys(app.view.tables), isRun = model.startsWith("run:"), learned = app.view.split?.table;
  const rows = select(names, (ahead && learned) || (names.findLast((n) => n !== learned) ?? names[0]));
  const jobs = { predict: predictForm, drift: driftForm };
  const holder = h("div");
  const show = (job) => holder.replaceChildren(jobs[job](app, model, rows, result, ahead));
  const job = (key, text, off) => tick(text, h("input", { type: "radio", name: "job", checked: key === "predict", disabled: off, onchange: () => show(key) }));
  show("predict");
  return [h("h2", null, "Use a model"), field("Model", select(options, model, (m) => app.go("deploy", { model: m }))), field(ahead ? "History" : "Rows", rows, ahead ? "The forecast starts after the last date in this table." : names.length < 2 && "Add the file with new rows on the Data page."),
    h("fieldset", { "aria-label": "What to do" }, job("predict", ahead ? "Forecast" : "Predict"), job("drift", `${ahead ? "Check the accuracy on newer rows" : "Compare with the training rows"}${isRun ? " (register the run first)" : ahead ? "" : " (drift)"}`, isRun)), holder];
}

/** What a run or a registered version does. */
function taskOf(app, model) {
  if (model.startsWith("run:")) return [...app.view.runs, ...app.view.patterns].find((r) => r.id === model.slice(4)).task;
  return versionOf(app, model).task;
}
function versionOf(app, model) {
  const [name, version] = model.split("@"), { production, versions } = app.view.models.find((m) => m.name === name);
  return versions.find((v) => v.version === Number(version ?? production));
}

function predictForm(app, model, rows, result, ahead) {
  const names = Object.keys(app.view.tables), contract = select([["", "Standard columns"], ...names.map((n) => [n, `Same as "${n}"`])], ""), file = input("predictions.csv", { required: true });
  const task = taskOf(app, model), found = { clustering: "How well it fits", anomaly: "The score" }[task], choice = found ?? (task === "classification" && "The chance");
  const output = select([["label", "The answer"], ["probability", choice], ["both", "Both"]], found ? "both" : "label"), live = !model.startsWith("run:") && checkbox(false), reasons = select([["0", "No"], ["3", "The 3 strongest"], ["5", "The 5 strongest"]], "0");
  return form(ahead ? "Forecast" : "Predict", async (say) => {
    const source = model.startsWith("run:") ? { run: model.slice(4) } : { model };
    const r = await app.run("score", { ...source, source: rows.value, name: file.value, contract: contract.value || null, ...(ahead ? {} : { reasons: Number(reasons.value) }), ...(choice ? { output: output.value } : {}), ...(live ? { live: live.checked } : {}) }, `${ahead ? "Forecast from" : "Predict"} ${rows.value}`, { say });
    if (!r) return;
    if (live && live.checked) app.liveChanged?.();
    const name = file.value, chart = ahead ? await futureChart(app, source, rows.value) : null;
    result.replaceChildren(section(ahead ? `${num(r.rows)} forecast values from ${rows.value}` : `${num(r.rows)} predictions for ${rows.value}`, button("Download", async () => save(await blob(`${app.home()}/exports/${url(name)}`), name), "main"),
      h("p", null, "Written to ", h("code", null, r.path), ahead ? ", with a manifest beside it." : ", in the original order, with a manifest beside it."), chart, r.warnings?.length > 0 && notice("warn", "Read before you use them:", list(r.warnings))));
  }, choice && field("Write", output, task === "clustering" ? "Every row gets a group, also one that is far from all of them." : task === "anomaly" && "The limit is the one learned from the first rows, so the share that is flagged can differ."), task !== "clustering" && !ahead && field("Reasons for each row", reasons, task === "anomaly" ? "The columns that make the row stand out, with their usual value." : "The columns that pushed the prediction most (SHAP)."), live && tick("Count these rows as real use of the model", live), fold(ahead ? "File name" : "Layout and file name", !ahead && field("Columns", contract, "For a file that must match an example, such as a submission."), field("File name", file)));
}

function driftForm(app, model, rows, result, ahead) {
  const minimum = input(1000, { type: "number", min: 50 });
  return form(ahead ? "Check" : "Compare", async (say) => {
    const r = await app.run("drift", { model, source: rows.value, min_rows: Number(minimum.value) }, "Compare with the training rows", { say });
    if (!r) return;
    if (r.status === "too few rows") return result.replaceChildren(notice("warn", r.message));
    if (r.kind === "forecast") return result.replaceChildren(accuracyResult(app, r, model, rows.value));
    const title = `${rows.value} compared with the training rows of ${model}`, all = [r.prediction, ...r.columns], said = { ok: "No clear change.", warning: "Some columns changed.", alert: "Clear change. Check before you trust the predictions." }[r.status];
    const tone = { warning: "warn", alert: "bad" };
    const columns = [{ key: "column", label: "Column" }, { key: "status", label: "Result", render: (c) => h("span", { class: tone[c.status] }, c.status) }, { key: "psi", label: "Shift", num: true, sort: true, render: (c) => (c.psi == null ? "–" : c.psi.toFixed(3)) }, { key: "missing_before", label: "Missing then", num: true, render: (c) => pct(c.missing_before) }, { key: "missing_now", label: "Missing now", num: true, sort: true, render: (c) => pct(c.missing_now) }, { key: "news", label: "New values", wrap: true, render: (c) => c.news }];
    const lines = all.map((c) => ({ ...c, news: c.new_values?.join(", ") ?? c.note ?? "" })), scope = `${plural(r.rows, "row")} compared with ${num(r.training_rows)} training rows`;
    result.replaceChildren(section(title, button("Add to report", () => app.keep({ title, table: rows.value, text: said, scope, columns, rows: lines })), h("p", { class: "lead" }, said),
      h("p", null, `${scope}. Drift is not accuracy: when outcomes are known, score them too.`), table(columns, lines),
      h("p", null, h("small", null, `Shift is the population stability index: a warning from ${r.limits.warning}, an alert from ${r.limits.alert}.`))));
    return undefined;
  }, ahead ? h("small", null, "The last periods of these rows are forecast from the rows before them, then compared with what happened.") : fold("Options", field("Fewest rows needed", minimum, "Few rows look different by chance.")));
}

// ---- right: versions

function versionTable(app, m) {
  const score = (scores, v) => (scores ? `${metricName(v.metric)} ${num(scores[v.metric])}` : "not done");
  return section(`Versions of ${m.name}`, m.versions.length > 1 && m.production ? button("Roll back…", () => rollBack(app, m)) : null, table([
    { key: "version", label: "Version", render: (v) => (v.production ? h("b", null, `${v.version}, in production`) : String(v.version)) }, { key: "label", label: "Model", wrap: true }, { key: "run", label: "Run", render: (v) => h("a", { href: app.runAddress(app.view.patterns.find((r) => r.id === v.run) ?? { id: v.run }) }, v.run) },
    { key: "validation", label: "Validation", render: (v) => score(v.validation, v) }, { key: "test", label: "Test rows", render: (v) => (["clustering", "anomaly"].includes(v.task) ? "no target" : score(v.test, v)) }, { key: "created", label: "Registered", render: (v) => when(v.created) },
    { key: "do", label: "", render: (v) => (v.production ? "" : button("Promote…", () => promote(app, m.name, v.version), "text", { "aria-label": `Promote ${m.name} version ${v.version}` })) },
  ], m.versions.toReversed()));
}

async function promote(app, name, version) {
  const gates = await app.act("gates", { name, version }), failed = gates.filter((g) => !g.passed), blocked = failed.some((g) => !g.waivable);
  const by = person(), reason = h("textarea", { rows: 2, required: true }), waive = checkbox(false, { required: true });
  const { close } = dialog(`Promote ${name} version ${version}`, [
    table([{ key: "gate", label: "Check" }, { key: "passed", label: "Result", render: (g) => h("span", { class: g.passed ? "" : "bad" }, g.passed ? "passed" : "failed") }, { key: "detail", label: "Evidence", wrap: true }], gates),
    blocked ? notice("bad", "This version cannot be promoted. A failed check here cannot be set aside.") : form("Promote", async () => {
      remember(by);
      await app.act("promote", { name, version, by: by.value, reason: reason.value, waive: failed.length > 0 });
      close();
      toast(`${name} version ${version} is in production.`);
      app.reload();
    }, field("Your name", by), field("Reason", reason, "Written to the audit log."), failed.length > 0 && tick(`Promote although ${plural(failed.length, "check")} failed. This is recorded.`, waive)),
  ], [closer("Cancel")]);
}

function rollBack(app, model) {
  const by = person(), reason = h("textarea", { rows: 2, required: true });
  const { close } = dialog(`Roll back ${model.name}`, form("Roll back", async () => {
    remember(by);
    const r = await app.act("rollback", { name: model.name, by: by.value, reason: reason.value });
    close();
    toast(`Version ${r.production} is in production again.`);
    app.reload();
  }, h("p", null, "Puts the version back that was in production before this one, after checking its files."), field("Your name", by), field("Reason", reason)), [closer("Cancel")]);
}

// ---- right: commands for other places

function elsewhere(app, model, ahead) {
  const inside = `-p "${app.view.folder}"`, isRun = model.startsWith("run:"), which = isRun ? `--run ${model.slice(4)}` : `--model "${model}"`, own = !isRun && versionOf(app, model).runs_project_code ? " --allow-code" : "", today = new Date().toISOString().slice(0, 10), watched = isRun ? "" : " With --watch, its use shows up under “In use” above.";
  const ways = {
    schedule: ["On a schedule", `lowcodeml score ${inside} ${which} --in new.csv --out predictions.csv --run-key ${today}${isRun ? "" : " --watch"}`, `Scores a file once per key, checks the model first and writes a manifest beside the output.${watched}`],
    ...(isRun ? {} : {
      service: ["As a web service", `lowcodeml serve ${inside} --model "${model}" --port 8080 --watch${own}`, `Other computers can only reach it with an API key.${watched}`],
      ...(ahead ? {} : { stream: ["On a stream", `lowcodeml stream ${inside} --model "${model}" --in events.jsonl --out scored.jsonl --watch${own}`, `Reads JSON lines as they arrive. After a restart, a row can be scored twice but never skipped.${watched}`] }),
      package: ["On another computer", `lowcodeml model package ${inside} "${model}" --out model.lcml\nlowcodeml model verify model.lcml${own}`, "One file with the model, checksums and known answers. The other side checks that it predicts the same."],
      drift: [ahead ? "As a regular accuracy check" : "As a nightly drift check", `lowcodeml drift ${inside} --model "${model}" --in new.csv`, ahead ? "Ends with code 5 when the forecast became much less accurate." : "Ends with code 5 when the rows clearly changed."],
    }),
  };
  const text = h("pre"), about = h("p");
  const show = (way) => {
    text.textContent = ways[way][1];
    about.textContent = ways[way][2];
  };
  const way = select(Object.entries(ways).map(([k, [words]]) => [k, words]), "schedule", show, { "aria-label": "Where to run it", style: { width: "auto" } });
  show("schedule");
  return section("Run it elsewhere", way, about, text, h("p", null, button("Copy command", () => copyText(text.textContent), "text")));
}
