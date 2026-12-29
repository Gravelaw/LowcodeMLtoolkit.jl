// Two questions on Explore that need no target: which rows are alike, and which are unusual. Each answer is a
// stored run, so it can answer for new rows, be registered and be exported like a model.
import { blob, button, checkbox, closer, copyText, dialog, empty, facts, field, fold, form, get, h, input, list, more, namesRows, notice, num, pct, plural, rowsGone, save, section, select, table, tell, tick, toast, upload, when, isType, byProject } from "./core.js";
import { columnPicker } from "./columns.js";
import { bars, chart, curve, heatmap, histogram, legendOf, padded, scatterPlot } from "./charts.js";
import { TRAINING, TRAINING_CHOICE } from "./pages-network.js";
import { addResult, exportRun, learningPart, notesOf, register } from "./pages-model.js";
import { noteButton, tagsOf, written } from "./run-notes.js";
import { aboutMetric, higher, metricName } from "./scores.js";

const TONES = ["--c1", "--c2", "--c3"];
const text = (v) => (v == null ? "blank" : typeof v === "boolean" ? (v ? "yes" : "no") : num(v));
const names = (all) => (all.length < 2 ? all.join("") : `${all.slice(0, -1).join(", ")} and ${all.at(-1)}`);
/** How much of a group comes back when it is learned from other rows. The limits are those of the checks before promotion. */
const nameOf = (g) => g.name ?? `Group ${g.group}`;
const returns = (g) => (g.comes_back == null ? "too few rows to tell" : `${pct(g.comes_back, 0)}${g.comes_back >= 0.75 ? "" : g.comes_back >= 0.6 ? ", doubtful" : ", do not rely on it"}`);
const changed = ({ prepared }) => [["Long tails pulled in for", prepared?.tails], ["Far values limited in", prepared?.limited]].filter(([, columns]) => columns?.length).map(([words, columns]) => `${words}: ${names(columns)}.`).join(" ");
const capital = (words) => words[0].toUpperCase() + words.slice(1);

export function patternForm({ app, name, holder }, task) {
  const groups = task === "clustering", info = app.view.tables[name], q = groups ? "alike" : "unusual";
  const methods = Object.entries(app.info.patterns).filter(([, m]) => m.task === task);
  const once = app.view.once[name], weight = once ?? Object.keys(info.roles).find((c) => info.roles[c] === "weight"), usable = [...Object.keys(info.types), ...info.derived].filter((c) => c !== weight || once);
  const usual = usable.filter((c) => !["id", "ignore", "group", "time", "target"].includes(info.roles[c]) && (info.roles[c] || (!isType(info.types[c], "text") && !namesRows(c))));
  const features = columnPicker("Compare rows by", usable, usual), method = select(groups ? methods.map(([k, m]) => [k, m.label]) : inParts(methods), methods[0][0]);
  const number = input("", { type: "number", min: 2, max: 50, placeholder: "Find a good number" });
  const few = input(10, { type: "number", min: 1, required: true, "aria-label": "Rows you can check", style: { width: "5em" } }), many = input(1000, { type: "number", min: 3, required: true, "aria-label": "Out of how many rows", style: { width: "5em" } });
  const value = select([], null), restChecked = checkbox(false), cases = h("div", { class: "form", hidden: true }, field("The value that marks a known case", value), tick("All other rows were checked too, and are fine", restChecked), h("small", null, "Tick this only if somebody looked at them. Then the app can also say how many flagged rows are wrong."));
  const known = select([["", "None"], ...usable.map((c) => [c, c])], "", () => {
    cases.hidden = !known.value;
    // One value is enough: the other rows may be blank, because nobody knows about them.
    if (known.value) app.act("event_values", { table: name, column: known.value }).then(({ values }) => value.replaceChildren(...values.toReversed().map((v) => h("option", { value: v }, v))), (error) => value.replaceChildren(h("option", { value: "" }, error.message)));
  });
  const by = select([], null), scores = () => {
    const mixture = method.value === "gaussian_mixture";
    by.replaceChildren(...(mixture ? ["bic", ...app.info.group_metrics] : app.info.group_metrics).map((m) => h("option", { value: m }, metricName(m))));
  };
  const near = input(50, { type: "number", min: 10, max: 200, required: true }), nearby = h("div", { hidden: true }, field("Neighbours", near, "More neighbours look at a wider surrounding."));
  const METHODS = { distance: "Finds extreme values and values that do not fit together. The usual choice.", isolation_forest: "Makes no assumption about the shape of the data. Finds some rows between groups.", neighbours: "Finds rows that are odd for their surroundings. For tables from 2,000 rows, best from 20,000.",
    autoencoder: "A network learns what usual rows have in common, also in curves and in readings over time. Rows that do not fit stand out. It takes longer and needs PyTorch. No method is best on every table, so the result also says what the two simpler ones find.",
    ecod: "Finds values far out in single columns, also on the short side of a column with a long tail. Nothing to set.", hbos: "Finds rows with several rare values at once, also where columns have long tails. It is fast. It misses a single extreme value.",
    gmm: "For tables with several kinds of usual rows, such as two machines. Finds rows that fit none of them. It takes a crowd of similar wrong rows for a kind of its own.", mcd: "For tables where many rows are wrong in the same way, up to about one in five. They would pull the average towards them. For numbers rather than labels." }, about_method = h("small");
  const bins = input(app.info.patterns.hbos.params.bins, { type: "number", min: 3, max: 200, required: true }), binned = h("div", { hidden: true }, field("Bars per column", bins, "More bars look at values more closely, and need more rows."));
  const kinds = input("", { type: "number", min: 1, max: 20, placeholder: "Find a good number" }), kinded = h("div", { hidden: true }, field("Kinds of usual rows", kinds, "Empty tries 1 to 6. A kind has at least 5% of the rows.")), lacking = h("div", { hidden: true }, app.info.pyod.missing && notice("warn", app.info.pyod.missing));
  const rebuilding = rebuilder(app);
  const told = () => {
    about_method.textContent = METHODS[method.value] ?? "";
    nearby.hidden = method.value !== "neighbours";
    rebuilding.node.hidden = method.value !== "autoencoder";
    binned.hidden = method.value !== "hbos";
    kinded.hidden = method.value !== "gmm";
    lacking.hidden = !app.info.pyod.missing || app.info.patterns[method.value].needs !== "pyod";
  };
  // Only k-means can count rows by a weight. For the others the box is empty and says why.
  const weigh = checkbox(true), weighs = h("small"), weighing = () => {
    weigh.disabled = method.value !== "kmeans";
    weigh.checked = !weigh.disabled;
    weighs.textContent = weigh.disabled ? "This method counts every row the same. Only groups around a centre (k-means) can use weights." : `${once ? `Each ${once} counts once, however many rows it has` : `Each row counts by ${weight}`}. Shares and averages are then those of the population.`;
  };
  method.addEventListener("change", told);
  told();
  method.addEventListener("change", weighing);
  weighing();
  method.addEventListener("change", scores);
  scores();
  const tails = select([["auto", "Yes, where they are long"], ["none", "No"]], "auto"), far = select([["far", "Limit them"], ["percentile", "Limit the outer 1% on each side"], ["keep", "Keep as they are"]], "far");
  const missing = select([["median", "Median"], ["mean", "Average"], ["zero", "Zero"]], "median"), label = input("", { maxlength: 80 }), seed = input(42, { type: "number" });
  const count = h("span"), counted = () => (count.textContent = `Compare by: ${features.chosen.length} of ${plural(usable.length, "column")}`);
  features.addEventListener("change", counted);
  counted();
  const earlier = app.view.patterns.filter((r) => r.table === name && r.task === task).toReversed(), run = earlier.find((r) => r.id === app.query.run) ?? earlier.find((r) => !r.about.hidden) ?? earlier[0];
  if (run) {
    get(`${app.home()}/runs/${run.id}`).then((full) => holder.replaceChildren(...(groups ? groupsShown : unusualShown)(app, full), earlierRuns(app, earlier, run)))
      .catch((error) => holder.replaceChildren(notice("bad", error.message)));
  } else holder.replaceChildren(empty(groups ? "Which rows are alike?" : "Which rows are unusual?", h("p", null, groups ? "Puts rows that resemble each other into groups and says what sets each group apart. Nothing has to be predicted." : "Ranks rows by how much they differ from the rest and says which columns make them stand out. Nothing has to be predicted.")));
  return form(groups ? "Find groups" : "Find unusual rows", async (say) => {
    const shared = { table: name, method: method.value, features: features.chosen, prep: { numeric_missing: missing.value, ...(groups && { transform: tails.value, outliers: far.value }) }, ...(weight && !weigh.checked ? { learn_weight: false } : {}), seed: Number(seed.value), label: label.value.trim() };
    const made = groups
      ? await app.run("find_groups", { ...shared, groups: number.value ? Number(number.value) : null, metric: number.value ? null : by.value }, "Find groups", { say, at: app.address("explore", { table: name, q }) })
      : await app.run("find_unusual", { ...shared, params: { neighbours: () => ({ neighbours: Number(near.value) }), autoencoder: rebuilding.params, hbos: () => ({ bins: Number(bins.value) }), gmm: () => (kinds.value ? { kinds: Number(kinds.value) } : null) }[method.value]?.() ?? null, handle: [Number(few.value), Number(many.value)], known: known.value ? { column: known.value, value: value.value } : null, rest_checked: Boolean(known.value) && restChecked.checked }, "Find unusual rows", { say, at: app.address("explore", { table: name, q }) });
    if (made) app.go("explore", { table: name, q, run: made.id }, groups ? "The groups are found." : "The unusual rows are found.");
  }, groups ? field("Number of groups", number, "Empty tries 2 to 10 and takes the clearest.") : h("fieldset", null, h("legend", null, "How many rows can you check?"), h("div", { class: "row" }, few, "out of every", many), h("small", null, "Your choice. The data cannot say how many rows are wrong.")),
  !groups && field("Column with known cases", known, "Such as fraud that was found before. It never changes the answer; it only shows how many are found."), !groups && cases,
  groups && field("Clearest by", by), field("Method", method), !groups && about_method, !groups && lacking, !groups && whichFits(), !groups && nearby, !groups && binned, !groups && kinded, !groups && rebuilding.node, weight && h("div", null, tick("Count rows by their weight", weigh), weighs), h("details", null, h("summary", null, count), h("div", { class: "folded" }, features)),
  fold("Options", groups && field("Pull in long tails", tails, "Otherwise a few very large values can decide the groups."), groups && field("Far values", far, "Limiting them can hide a small group that lies far away. A note says when that may have happened."), field("Fill blank numbers with", missing), field("Name of this result", label), field("Seed", seed, "The same seed gives the same answer.")));
}

/** The methods for unusual rows, the usual choice first and those of the optional part last. */
function inParts(methods) {
  const [first, ...others] = methods.map(([k, m]) => ({ needs: m.needs, choice: [k, m.label] }));
  return [{ group: "Start here", options: [first.choice] }, { group: "More ways", options: others.filter((m) => m.needs !== "pyod").map((m) => m.choice) }, { group: "More ways, with PyOD", options: others.filter((m) => m.needs === "pyod").map((m) => m.choice) }];
}

/** What somebody looks for, and the method for it. Each line is a trial with planted rows that the others mostly missed. */
const whichFits = () => fold("Which method fits?", table([{ key: "looked", label: "You look for", wrap: true }, { key: "method", label: "Method", wrap: true }], [
  { looked: "Impossible values, or values that do not go together", method: "Mahalanobis distance" }, { looked: "Rows between groups", method: "Isolation forest, or LOF from 2,000 rows" }, { looked: "Rows unlike the ones around them", method: "LOF" },
  { looked: "Values far out on the short side of a long tail", method: "ECOD" }, { looked: "Several rare values in one row, with long tails", method: "HBOS" }, { looked: "Rows that fit none of several kinds", method: "Gaussian mixture" }, { looked: "Many rows that are wrong in the same way", method: "MCD" },
], { label: "Which method fits?" }), h("small", null, "Not sure? Take the distance first, then a second one, and compare both side by side."));

/** The settings of the network that rebuilds rows. A drawn one takes the place of the two sizes. */
function rebuilder(app) {
  const { params: usual, choices } = app.info.patterns.autoencoder, WORDS = { ...TRAINING, noise: "Share of values hidden while it learns" };
  const READS = { auto: "Those from Combine tables", yes: "All numbered columns", no: "None" };
  const series = select(choices.over_time.map((c) => [c, READS[c]]), usual.over_time);
  const network = select([["", "Ready-made, by the sizes below"]], ""), middle = input(usual.middle, { type: "number", min: 1, max: 512, required: true }), layers = input(usual.layers, { required: true }), sizes = h("div", { class: "form" },
    field("Numbers in the middle", middle, "Each row has to pass through so few. Fewer lets only the main pattern through."), field("Layers before the middle", layers, "Their sizes, from the row inwards. Behind the middle they come again, the other way round."), field("Columns that are readings in order", series, "Such as speed_back_1 and speed_back_2. It then reads them one after the other, with a memory."));
  network.addEventListener("change", () => (sizes.hidden = network.value !== ""));
  app.act("networks", {}).then(({ networks }) => network.append(...networks.filter((n) => !n.damaged).map((n) => h("option", { value: n.name }, n.name))), () => {}); // without the list, the ready-made one is there
  const others = Object.entries(usual).filter(([key]) => !["network", "middle", "layers", "over_time"].includes(key)).map(([key, value]) => [key, choices[key] ? select(choices[key].map((c) => [c, TRAINING_CHOICE[c]]), value) : input(value, { type: "number", min: 0, step: "any", required: true })]);
  const node = h("div", { class: "form", hidden: true }, app.info.networks.missing && notice("warn", app.info.networks.missing), field("Network", network), sizes, fold("How it learns", h("div", { class: "two" }, others.map(([key, box]) => field(WORDS[key], box)))));
  return { node, params: () => ({ network: network.value, middle: Number(middle.value), layers: layers.value, over_time: series.value, ...Object.fromEntries(others.map(([key, box]) => [key, choices[key] ? box.value : Number(box.value)])) }) };
}

/** What the simpler methods say about the same rows, how the network learned, and which columns it can rebuild. */
function rebuiltShown(app, run) {
  const { beside, learning, rebuilt } = run.result, found = beside.some((b) => b.found != null), title = "Beside two simpler methods", back = "How well each column comes back";
  const [rounds, what] = learningPart(learning, (name, words) => keeper(app, run, name, words));
  const rows = [{ label: run.label, flagged: run.result.flagged, both: run.result.flagged, found: run.known?.found }, ...beside];
  return [section(title, [button("Add to report", () => keeper(app, run, title, `${rows.map((b) => `${b.label}: ${b.why ?? `${plural(b.flagged, "flagged row")}${b.found == null ? "" : `, ${plural(b.found, "known case")} found`}`}`).join(". ")}.`)(), "text", { "aria-label": "Add the simpler methods to the report" })], table([
    { key: "label", label: "Method", wrap: true }, { key: "flagged", label: "Flagged rows", num: true, render: (b) => b.why ?? num(b.flagged) }, { key: "both", label: "Also flagged by the network", num: true, render: (b) => (b.both == null ? "" : num(b.both)) },
    found && { key: "found", label: "Known cases found", num: true, render: (b) => (b.found == null ? "" : num(b.found)) },
  ].filter(Boolean), rows, { label: title }), h("p", null, h("small", null, "The simpler ones take a moment and are easier to explain. The network is worth it where it finds more cases that somebody can confirm."))),
  h("div", { class: "pair" },
    part(rounds, chart({ title: rounds, ...what })),
    part(back, chart({ title: back, svg: bars(back, rebuilt.slice(0, 15).map((c) => ({ label: c.column, value: c.share })), { format: (v) => pct(v, 0) }), data: { columns: [{ key: "column", label: "Column" }, { key: "share", label: "Share that comes back", num: true }], rows: rebuilt }, keep: keeper(app, run, back, ""), note: "Near 0%, a column hangs on no other one. The network then cannot tell if its value fits, only if it is extreme." })))];
}

function earlierRuns(app, all, current) {
  const hidden = all.filter((r) => r.about.hidden && r.id !== current.id), runs = all.filter((r) => !hidden.includes(r));
  if (all.length < 2) return h("span");
  const scores = Object.keys(runs[0].summary), picked = new Set(runs.slice(0, 2).map((r) => r.id)), beside = h("div", { class: "form" }), odd = runs[0].task === "anomaly";
  const pick = (r) => {
    const box = checkbox(picked.has(r.id), { "aria-label": `Compare run ${r.id}` });
    box.addEventListener("change", () => (box.checked ? picked.add(r.id) : picked.delete(r.id)));
    return box;
  };
  const compare = button("Compare side by side", async () => {
    try {
      beside.replaceChildren(...agreement(app, await app.act("compare_unusual", { run_ids: [...picked].sort() })));
    } catch (error) {
      beside.replaceChildren(notice("bad", error.message));
    }
  });
  const listed = (some) => table([
    odd && { key: "pick", label: "Compare", render: pick },
    { key: "id", label: "Run", render: (r) => h("a", { href: app.runAddress(r), "aria-current": r.id === current.id ? "true" : null }, r.id) }, { key: "label", label: "Method", wrap: true, render: (r) => [r.label, tagsOf(r).length > 0 && h("small", { class: "differs row" }, tagsOf(r))] },
    ...scores.map((key) => ({ key, label: metricName(key), num: true, render: (r) => num(r.summary[key]?.mean, 2) })), { key: "created", label: "Made", render: (r) => when(r.created) },
  ], some, { label: "Results", picked: (r) => r.id === current.id });
  return section("Results for this table", odd ? [compare] : null, odd && h("p", null, h("small", null, "Tick two or three results to see which rows they agree on.")), listed(runs), beside, hidden.length > 0 && fold(plural(hidden.length, "hidden result"), listed(hidden)));
}

/** What several searches for unusual rows agree on, and the place of each row in all of them. */
function agreement(app, found) {
  const { runs, top } = found, title = "Unusual rows side by side", words = `${plural(found.flagged_by_all, "row")} ${found.flagged_by_all === 1 ? "is" : "are"} flagged by ${runs.length === 2 ? "both" : "all three"} results, ${num(found.flagged_by_any)} by at least one.`;
  const named = (r) => `Run ${r.run}: ${r.label}`;
  return [h("h3", null, title), h("p", null, words), table([
    { key: "label", label: "Result", wrap: true, render: named }, { key: "flagged", label: "Flagged rows", num: true }, { key: "alone", label: "Flagged by this one only", num: true },
  ], runs, { label: "Results side by side" }), table([
    { key: "row", label: found.id ?? "Row", render: (t) => String(t.id ?? t.row) },
    ...runs.map((r, i) => ({ key: `r${i}`, label: `Place in run ${r.run}`, num: true, render: (t) => `${num(t.places[i])}${t.flagged[i] ? "" : " (not flagged)"}` })),
  ], top, { label: "Place of each row" }), h("p", null, h("small", null, `Place 1 is the most unusual of ${num(found.rows)} rows. ${found.notes.join(" ")}`)),
  h("div", null, button("Add to report", () => app.keep({ from: found, title: `${title}, ${found.table}`, table: found.table, run: runs[0].run, text: words, scope: `${num(found.rows)} rows`, method: runs.map(named).join("; "), notes: found.notes }), "text", { "aria-label": "Add the comparison to the report" }))];
}

// ---- shared parts

const quality = ({ task, summary, result, known }) => (task === "clustering" ? `Silhouette ${num(summary.silhouette.mean, 2)}, shuffled data ${num(result.shuffled_silhouette, 2)}, stability ${num(summary.stability.mean, 2)}${result.groups.some((g) => g.comes_back != null) ? `, weakest group comes back ${pct(Math.min(...result.groups.map((g) => g.comes_back ?? 1)), 0)}` : ""}` : `Stability ${num(summary.stability.mean, 2)}${known ? `, ${num(known.found)} of ${num(known.known)} known cases found` : ""}`);
const keeper = (app, run, title, words) => (extra) => app.keep({ title: `${title}, run ${run.id}`, table: run.table, run: run.id, text: words, scope: run.scope, method: `${run.label}. ${quality(run)}`, notes: run.notes, ...extra });
const part = (title, ...body) => h("div", { class: "form" }, h("h3", null, title), body);
const heading = (app, run, title, lead, words, ...rest) => section(title, [
  button("Keep as a table…", () => keepTable(app, run)), run.task === "anomaly" && button("Make a list to check…", () => makeList(app, run)), h("a", { href: app.address("deploy", { model: `run:${run.id}` }) }, "Answer for new rows"),
  more(button("Add to report…", () => addResult(app, run)), noteButton(app, run), button("Register…", () => register(app, run)), button("Export…", () => exportRun(app, run))),
], rowsGone(run), h("p", { class: "lead" }, lead), h("p", null, words), written(run), notesOf(run), rest);

function keepTable(app, run) {
  const name = input(`${run.table} ${run.task === "clustering" ? "groups" : "scores"}`.slice(0, 64), { required: true });
  const { close } = dialog("Keep as a table", form("Keep", async (say) => {
    const made = await app.run("save_result", { run_id: run.id, name: name.value }, `Keep ${name.value}`, { say });
    close();
    if (!made) return;
    toast(`Table ${made.table} has ${num(made.rows)} rows.`);
    app.go("explore", { table: made.table });
  }, h("p", null, `Every row with its ${run.task === "clustering" ? "group" : "score"}, as a new table you can chart, test and query.`), field("Table name", name)), [closer("Cancel")]);
}

/** Flagged rows and random others in a file, for somebody to write a verdict on. */
function makeList(app, run) {
  const most = run.result.flagged, few = input(Math.min(most, 500), { type: "number", min: 1, max: most, required: true }), others = input(20, { type: "number", min: 1, max: 100, required: true }), kind = select([["xlsx", "Excel"], ["csv", "CSV, for any program"]], "xlsx", null);
  const body = form("Make the list", async (say) => {
    const made = await app.run("make_list", { run_id: run.id, rows: Number(few.value), others: Number(others.value) / 100, kind: kind.value }, "Make a list to check", { say, always: true });
    if (!made) return;
    listsOf(app, run);
    body.replaceChildren(h("p", { class: "lead" }, `${plural(made.rows, "flagged row")} and ${plural(made.others, "random one")}, mixed`), h("p", null, `Write yes or no in the column ${made.verdict}. Leave it blank when nobody knows. Then come back here and choose "Read the checked list".`),
      ...(made.notes.length ? [list(made.notes)] : []), facts([["On this computer", h("code", null, made.path)]]),
      h("div", { class: "row" }, button("Download", async () => save(await blob(`${app.home()}/exports/${encodeURIComponent(made.file)}`), made.file), "main"), button("Copy the path", () => copyText(made.path)), button("Close", () => close())));
  }, h("p", null, "A file with an empty column for the verdict. It does not say which rows were flagged, so that nobody is swayed."),
  field("Flagged rows", few, `The most unusual first, of ${num(most)}.`), field("Random other rows, per 100 flagged ones", others, "They show how many cases the search missed."), field("Kind of file", kind, "In Excel, each cell of the verdict offers yes and no."));
  const { close } = dialog("Make a list to check", body, [closer("Cancel")]);
}

/** Take a checked list back: what it says, and a table to train on. */
function readList(app, run, one) {
  const chosen = h("span", null, "No file chosen"), file = h("input", { type: "file", hidden: true, accept: ".csv,.tsv,.txt,.xlsx,.xlsm,.xls,.ods,.parquet", "aria-label": "Checked file", onchange: () => (chosen.textContent = file.files[0]?.name ?? "No file chosen") });
  const taken = app.view.tables, usual = `${run.table.slice(0, 55)} checked`, free = (n = 1) => ((at) => (at in taken ? free(n + 1) : at))(n === 1 ? usual : `${usual} ${n}`);
  const name = input(free(), { required: true, maxlength: 64 }), judge = input("", { maxlength: 80 });
  const body = form("Read the list", async (say) => {
    if (!file.files.length) throw new Error("Choose the checked file first.");
    const sent = await upload(app.id, file.files[0], say);
    if (!sent) return;
    const found = await app.run("read_list", { list_id: one.list, upload: sent.upload, name: name.value.trim(), judge: judge.value.trim() }, `Read list ${one.list}`, { say, always: true, stays: true });
    if (!found) return;
    listsOf(app, run);
    body.replaceChildren(h("p", { class: "lead" }, found.words), ...(found.notes.length ? [list(found.notes)] : []), h("div", { class: "row" }, found.table && button("Train a model on it", () => {
      close();
      app.go("model", { table: found.table });
    }, "main"), button("Close", () => close())));
  }, h("p", null, `List ${one.list}: ${plural(one.rows, "flagged row")} and ${plural(one.others, "random one")}. Rows without a verdict are left out; they never count as no.`),
  h("div", { class: "row" }, button("Choose the file…", () => file.click()), file, chosen), field("Name of the new table", name, "It has the verdict as the column to predict."), field("Checked by", judge, "Can stay empty."));
  const { close } = dialog("Read the checked list", body, [closer("Cancel")]);
}

/** The lists made from a search, and what was found on them. Redrawn where it stands. */
const places = byProject(new Map());
function listsOf(app, run) {
  const key = `${app.id}/${run.id}`, box = places.get(key) ?? h("div", { class: "form" });
  places.set(key, box);
  app.act("lists", { run_id: run.id }).then((all) => box.replaceChildren(...(all.length ? [h("h3", null, "Lists to check"), table([
    { key: "list", label: "List", wrap: true, render: (one) => [h("div", null, one.file), h("small", null, `${when(one.created)}, ${plural(one.rows, "flagged row")} and ${plural(one.others, "random one")}`)] },
    { key: "found", label: "What was found", wrap: true, render: (one) => (one.checked.length ? one.checked.map((c) => h("div", null, c.words, c.table ? [" ", h("a", { href: app.address("explore", { table: c.table }) }, c.table)] : null)) : "Not read back yet") },
    { key: "read", label: "", render: (one) => button("Read the checked list…", () => readList(app, run, one), "text", { "aria-label": `Read the checked list ${one.file}` }) },
  ], all, { label: "Lists to check" })] : []))).catch((error) => box.replaceChildren(notice("bad", error.message)));
  return box;
}

/** Every row as a dot on a flat map (principal components). `tone` gives the colour of an answer. */
function rowMap(app, run, title, tone, legend, answer) {
  const m = run.result.map, axis = (i) => (m.axes[i] ? `Mostly ${m.axes[i].map((c) => (c.length > 24 ? `${c.slice(0, 23)}…` : c)).join(" and ")} (${pct(m.share[i], 0)} of the differences)` : "No second direction");
  const rows = m.x.map((x, i) => ({ row: m.row[i], x, y: m.y[i], answer: m.answer[i] })).sort((a, b) => (tone(a.answer) !== "--c-rest") - (tone(b.answer) !== "--c-rest"));
  return chart({
    title, legend, svg: scatterPlot(title, rows.map((r) => ({ ...r, tone: tone(r.answer), tip: `Row ${num(r.row)}\n${answer(r.answer)}` })), { x: axis(0), y: axis(1) }),
    data: { columns: [{ key: "row", label: "Row", num: true }, { key: "answer", label: run.spec.target }, { key: "x", num: true }, { key: "y", num: true }], rows: rows.slice(0, 500) },
    keep: keeper(app, run, title, `The map shows ${pct(m.share[0] + m.share[1], 0)} of the differences between rows.`),
    note: `${plural(rows.length, "row")}. A flat map shows ${pct(m.share[0] + m.share[1], 0)} of the differences, so groups that overlap here can still be apart. Each axis is named after the columns that count most in it.${rows.length > 500 ? " The table shows 500 of them." : ""}`,
  });
}

const about = (run) => fold("Settings, time and memory", facts([["Table", run.table], ["Rows", run.scope], ["Compared by", run.spec.features.join(", ")], ["Made", when(run.created)], ["Time and memory", `${num(run.seconds)} s, ${num(run.peak_memory_mb)} MB`]]), h("pre", null, JSON.stringify({ method: run.model, params: run.spec.params, prep: run.spec.prep, seed: run.spec.seed }, null, 1)));

// ---- groups

function groupsShown(app, run) {
  const { groups, columns, shuffled_silhouette: mixed } = run.result, { silhouette, stability } = run.summary, title = `Groups in ${run.table}`;
  const cloud = run.result.one_cloud_silhouette, known = groups.some((g) => g.comes_back != null);
  const words = [`Silhouette ${num(silhouette.mean, 2)}, in shuffled data ${num(mixed, 2)}${cloud == null ? "" : `, in one cloud without groups ${num(cloud, 2)}`}. Stability ${num(stability.mean, 2)}.`, changed(run.result)].filter(Boolean).join(" ");
  const reading = fold("How to read these numbers", list([
    run.spec.weight && `${run.spec.once ? `Each ${run.spec.once} counts once, however many rows it has` : `Each row counts by ${run.spec.weight}`}, also in shares and averages. The silhouette, "Comes back" and the numbers of rows count rows.`,
    "Silhouette: how much closer rows are to their own group than to the next, from -1 to 1. It should be clearly above shuffled data and above one cloud, which have no groups.",
    "Stability: how alike the groups are when learned from other rows. 1 is identical, 0 is chance.",
    known && "Comes back: how much of one group is found again when learned from other rows. A high share is no proof that the group is real.",
    groups[0].sure == null
      ? "Answers for new rows can also hold the column group_distance: how far a row is from the middle of its group. Low is typical."
      : "Answers for new rows can also hold the column group_probability: how sure the group is, from 0 to 1. With k-means this column is group_distance, where low is typical.",
    run.summary.davies_bouldin && `Davies-Bouldin ${num(run.summary.davies_bouldin.mean, 2)}: lower is clearer. Calinski-Harabasz ${num(run.summary.calinski_harabasz.mean, 3)}: higher is clearer.`,
  ].filter(Boolean)));
  const sizes = "Rows per group", many = groups.length > TONES.length;
  const map = h("div"), profile = h("div");
  const paint = (only) => {
    const tone = (g) => (only ? (g === only ? TONES[0] : "--c-rest") : TONES[g - 1] ?? "--c-rest");
    const legend = only ? [[nameOf(groups[only - 1]), TONES[0]], ["All others", "--c-rest"]] : [...groups.slice(0, TONES.length).map((g, i) => [nameOf(g), TONES[i]]), ...(many ? [["All others", "--c-rest"]] : [])];
    map.replaceChildren(rowMap(app, run, only ? `Map of the rows, group ${only}` : "Map of the rows", tone, legendOf(legend), (g) => nameOf(groups[g - 1])));
  };
  const value = (c, v) => (v == null ? "blank" : c.kind === "label" ? `${v.label} ${pct(v.share, 0)}` : c.kind === "yes" ? `yes ${pct(v, 0)}` : num(v));
  const describe = (g) => {
    const name = `What sets group ${g} apart`, rows = columns.map((c) => ({ column: c.column, kind: c.kind, ...c.groups[g - 1], here: value(c, c.groups[g - 1].value), all: c.kind === "label" ? `${c.groups[g - 1].value.label} ${pct(c.groups[g - 1].value.usual, 0)}` : value(c, c.overall) })).sort((a, b) => Math.abs(b.difference) - Math.abs(a.difference));
    profile.replaceChildren(chart({
      title: name, svg: bars(name, rows.slice(0, 15).map((r) => ({ label: r.kind === "label" ? `${r.column} = ${r.value.label}` : r.column, value: r.difference, tone: TONES[g - 1] ?? "--c-rest", tip: `in the group: ${r.here}\nall rows: ${r.all}` })), { format: (v) => `${v > 0 ? "+" : ""}${num(v, 2)}` }),
      data: { columns: [{ key: "column", label: "Column" }, { key: "here", label: nameOf(groups[g - 1]) }, { key: "all", label: "All rows" }, { key: "difference", label: "Difference (SD)", num: true }], rows: rows.map(({ column, here, all, difference }) => ({ column, here, all, difference })) },
      keep: keeper(app, run, name, groups[g - 1].traits.join(". ")), note: "Difference from all rows, in standard deviations, so columns can be compared. For labels: the most common label in the group.",
    }));
  };
  const pick = (choices, change, name) => select(choices, choices[0][0], (v) => change(Number(v)), { "aria-label": name, style: { width: "auto" } });
  paint(0);
  describe(1);
  return [
    heading(app, run, title, `${plural(groups.length, "group")} in ${num(run.rows)} rows`, words, table([
      { key: "group", label: "Group", wrap: true, render: (g) => [button(g.name ? `${g.group}. ${g.name}` : `Group ${g.group}`, () => nameGroup(app, run, g), "text", { "aria-label": `Name group ${g.group}${g.name ? `, now ${g.name}` : ""}` }), g.note && h("small", null, g.note)] }, { key: "rows", label: "Rows", num: true }, { key: "share", label: run.spec.weight ? "Share, by weight" : "Share", num: true, render: (g) => pct(g.share) },
      groups[0].sure != null && { key: "sure", label: "How sure", num: true, render: (g) => pct(g.sure) }, groups[0].comes_back !== undefined && { key: "comes_back", label: "Comes back", num: true, render: returns }, { key: "traits", label: "What stands out", wrap: true, render: (g) => (g.traits.length ? g.traits.join("; ") : "Close to the average row") },
    ], groups, { label: "Groups" }), h("p", null, h("small", null, "Choose a group to give it a name. The name goes along into answers, and into versions you register afterwards.")), offers(app, run), reading),
    h("div", { class: "pair" },
      part("Map of the rows", many && h("label", null, "In colour ", pick([[0, "The three largest"], ...groups.map((g) => [g.group, nameOf(g)])], paint, "Groups in colour")), map),
      part("What sets a group apart", h("label", null, "Group ", pick(groups.map((g) => [g.group, nameOf(g)]), describe, "Group to describe")), profile),
      part(sizes, chart({ title: sizes, svg: bars(sizes, groups.map((g) => ({ label: nameOf(g), value: g.rows, tone: TONES[g.group - 1] ?? "--c-rest", tip: `${num(g.rows)} rows\n${pct(g.share)}` }))), data: { columns: [{ key: "group", label: "Group" }, { key: "rows", label: "Rows", num: true }, { key: "share", label: "Share", num: true }], rows: groups.map((g) => ({ group: nameOf(g), rows: g.rows, share: g.share })) }, keep: keeper(app, run, sizes, "") })),
      run.trials.length > 1 && part("How many groups?", numberChart(app, run))),
    groups.length > 1 && section("All groups side by side", null, sideBySide(app, run, value)),
    fold("All columns in all groups", table([{ key: "column", label: "Column" }, { key: "all", label: "All rows", render: (c) => value(c, c.overall) }, ...groups.map((g, i) => ({ key: `g${i}`, label: nameOf(g), render: (c) => value(c, c.groups[i].value) }))], columns, { label: "All columns in all groups" })),
    about(run),
  ];
}

/** A name and a note for one group. */
function nameGroup(app, run, g) {
  const name = input(g.name ?? "", { maxlength: 60 }), note = h("textarea", { rows: 3, maxlength: 500 }, g.note ?? "");
  const { close } = dialog(`Name group ${g.group}`, form("Save", async () => {
    await app.act("name_groups", { run_id: run.id, names: { [g.group]: name.value }, notes: { [g.group]: name.value.trim() ? note.value : "" } });
    close();
    toast(name.value.trim() ? `Group ${g.group} is now called ${name.value.trim()}.` : `Group ${g.group} has no name.`);
    app.reload();
  }, h("p", null, g.traits.length ? `${g.traits.join("; ")}.` : "Close to the average row."), field("Name", name, "Empty takes the name away."),
  g.suggested && g.suggested !== g.name && h("div", null, button(`Use "${g.suggested}"`, () => {
    name.value = g.suggested;
    name.focus();
  }, "text")), field("Note", note, "Such as what you do for these rows.")), [closer("Cancel")]);
}

/** Names of an earlier search of this table, for groups with nearly the same rows. Only a person takes them. */
function offers(app, run) {
  const found = run.result.groups.filter((g) => g.offered && !g.name);
  if (!found.length || run.result.groups.some((g) => g.name)) return null;
  return h("div", { class: "form" }, h("p", null, `You named groups with nearly the same rows before: ${names(found.map((g) => `group ${g.group} is like "${g.offered.name}" (${pct(g.offered.shared, 0)} the same rows)`))}.`),
    h("div", null, button("Take these names", async () => {
      await app.act("name_groups", { run_id: run.id, offered: true });
      toast("The groups have their names back.");
      app.reload();
    })));
}

/** How far every group is from all rows, in every column. The columns that differ most come first. */
function sideBySide(app, run, value) {
  const { groups, columns } = run.result, title = "All groups side by side", far = (c, i) => c.compared?.differences[i] ?? c.groups[i].difference, largest = (c) => Math.max(...groups.map((_, i) => Math.abs(far(c, i))));
  const shown = [...columns].sort((a, b) => largest(b) - largest(a)).slice(0, 25), names = groups.map((g) => nameOf(g)), called = (c) => (c.compared ? `${c.column} = ${c.compared.label}` : c.column);
  const values = groups.map((_, i) => shown.map((c) => far(c, i)));
  return chart({
    title, svg: heatmap(title, { rows: names, columns: shown.map(called), values, row_tree: [], column_tree: [] }, {
      limit: Math.max(0.1, ...shown.map(largest)), scaleLabel: "standard deviations from all rows",
      tip: (i, j) => `${names[i]} (${plural(groups[i].rows, "row")})\n${called(shown[j])}: ${shown[j].compared ? pct(shown[j].compared.shares[i], 0) : value(shown[j], shown[j].groups[i].value)}\n${num(values[i][j], 2)} standard deviations from all rows`,
    }),
    data: { columns: [{ key: "group", label: "Group" }, ...shown.map((c, j) => ({ key: `c${j}`, label: called(c), num: true }))], rows: names.map((group, i) => ({ group, ...Object.fromEntries(shown.map((_, j) => [`c${j}`, values[i][j]])) })) },
    keep: keeper(app, run, title, "Blue: above all rows. Orange: below."), note: `Blue: above all rows. Orange: below. For labels: how much more or less often the named label occurs.${shown.length < columns.length ? ` The ${shown.length} columns that differ most are shown.` : ""}`,
  });
}

/** The measure that chose the number of groups, for each number tried. */
function numberChart(app, run) {
  const bic = run.trials[0].bic != null, key = run.chosen_by ?? (bic ? "bic" : "silhouette"), all = [...(bic ? ["bic"] : []), ...["silhouette", "davies_bouldin", "calinski_harabasz"].filter((m) => run.trials[0][m] !== undefined)], chosen = run.trials.find((t) => t.chosen), title = "How many groups?", name = `${metricName(key)}, ${higher(key) ? "higher" : "lower"} is better`;
  const points = run.trials.filter((t) => t[key] != null).map((t) => ({ x: t.groups, y: t[key], tip: `${t.groups} groups\n${num(t[key], 3)}${t.chosen ? "\nchosen" : ""}` }));
  const ticks = run.trials.map((t) => [t.groups, String(t.groups)]);
  return chart({
    title, svg: curve(title, points, { x: "Number of groups", y: name, xTicks: ticks }, { xs: padded(points.map((p) => p.x)), ys: padded(points.map((p) => p.y), 0.1) }),
    data: { columns: [{ key: "groups", label: "Groups", num: true }, ...all.map((m) => ({ key: m, label: metricName(m), num: true })), { key: "chosen", label: "Chosen" }], rows: run.trials },
    keep: keeper(app, run, title, `${chosen.groups} groups were chosen.`), note: `${chosen.groups} was chosen by ${metricName(key)}: ${aboutMetric(key)}. The table shows the other scores. When several numbers score about the same, take the one you can use.`,
  });
}

// ---- unusual rows

/** How many known cases are among the flagged rows. */
function knownFound(app, run) {
  const k = run.known, title = "Known cases", sure = k.share_found != null;
  const words = `${num(k.found)} of your ${plural(k.known, "known case")} ${k.found === 1 ? "is" : "are"} among the ${plural(k.flagged, "flagged row")}${sure ? ` (${pct(k.share_found, 0)}, between ${pct(k.low, 0)} and ${pct(k.high, 0)})` : ""}.`;
  return [h("h3", null, title), h("p", { class: "lead" }, words), facts([
    ["Known by", `${k.column} = ${k.value}`], ["Found by chance", `about ${num(k.by_chance, 2)}`],
    ...(k.precision == null ? [] : [["Flagged rows that are known cases", pct(k.precision, 0)], ["PR AUC", `${num(k.pr_auc, 2)}. 1 is perfect, a random order has ${num(k.known / run.rows, 2)}.`]]),
  ]), h("div", null, button("Add to report", () => keeper(app, run, title, words)({}), "text", { "aria-label": "Add the known cases to the report" }))];
}

/** The rows on the list by the columns that count most: whether one value makes a row stand out, or many small ones. */
function standsOut(app, run) {
  const { columns, rows, ids, values } = run.result.stands_out, title = "What stands out in each row", names = rows.map((row, i) => String(ids[i] ?? row)), id = run.spec.id ?? "Row";
  const usual = values.flat().filter((v) => v > 0).sort((a, b) => a - b), limit = Math.max(1e-9, usual[Math.floor(usual.length * 0.95)] ?? 0); // else one huge value leaves the others pale
  return part(title, chart({
    title, svg: heatmap(title, { rows: names, columns, values, row_tree: [], column_tree: [] }, { limit, scaleLabel: "fall in score with the usual value", tip: (i, j) => `${id} ${names[i]}\n${columns[j]}\nscore falls by ${num(values[i][j], 3)}` }),
    data: { columns: [{ key: "row", label: id }, ...columns.map((c, j) => ({ key: `c${j}`, label: c, num: true }))], rows: names.map((row, i) => ({ row, ...Object.fromEntries(columns.map((_, j) => [`c${j}`, values[i][j]])) })) },
    keep: keeper(app, run, title, ""), note: `How much the score of a row falls when the column gets its usual value. ${names.length > 1 ? `The ${names.length} most unusual rows` : "The most unusual row"}, the most unusual first. Orange: the usual value would make the row more unusual.${run.spec.features.length > columns.length ? ` The ${columns.length} columns that count most.` : ""}`,
  }));
}

/** The kinds of usual rows of a mixture, and how their number was chosen. */
function kindsShown(app, run) {
  const { found, tried } = run.result.kinds, title = "Kinds of usual rows", number = "How many kinds?", chosen = found.length;
  return [section(title, null, h("p", null, "A row is unusual when it fits none of these."), table([
    { key: "kind", label: "Kind", render: (k) => `Kind ${k.kind}` }, { key: "rows", label: "Rows", num: true }, { key: "share", label: "Share", num: true, render: (k) => pct(k.share) }, { key: "traits", label: "What sets it apart", wrap: true, render: (k) => (k.traits.length ? k.traits.join("; ") : "Close to the average row") },
  ], found, { label: title })), tried.length > 1 && part(number, chart({
    title: number, svg: curve(number, tried.map((t) => ({ x: t.kinds, y: t.bic, tip: `${plural(t.kinds, "kind")}\n${num(t.bic, 4)}${t.kinds === chosen ? "\nchosen" : ""}` })), { x: "Number of kinds", y: `${metricName("bic")}, lower is better`, xTicks: tried.map((t) => [t.kinds, String(t.kinds)]) }, { xs: padded(tried.map((t) => t.kinds)), ys: padded(tried.map((t) => t.bic), 0.1) }),
    data: { columns: [{ key: "kinds", label: "Kinds", num: true }, { key: "bic", label: metricName("bic"), num: true }, { key: "smallest", label: "Share of the smallest", num: true }], rows: tried },
    keep: keeper(app, run, number, `${plural(chosen, "kind")} chosen.`), note: `${chosen} chosen: the lowest value where each kind has at least 5% of the rows. A smaller one may be the unusual rows themselves.`,
  }))];
}

function unusualShown(app, run) {
  const r = run.result, title = `Unusual rows in ${run.table}`, id = run.spec.id, spread = "Spread of the scores", which = "Columns that make rows unusual", why = h("div", { class: "form" });
  const explain = async (row) => {
    const found = await app.act("explain_row", { run_id: run.id, row }), name = found.id == null ? `row ${found.row}` : `${id} ${found.id}`, words = `Why ${name} is unusual`;
    why.replaceChildren(h("h3", null, words), chart({
      title: words, svg: bars(words, found.reasons.slice(0, 12).map((c) => ({ label: `${c.column} = ${text(c.value)}`, value: c.contribution, tip: `usual value: ${text(c.usual)}\nscore falls by ${num(c.contribution, 3)}` })), { format: (v) => num(v, 2) }),
      data: { columns: [{ key: "column", label: "Column" }, { key: "value", label: "Value" }, { key: "usual", label: "Usual value" }, { key: "contribution", label: "Fall in score", num: true }], rows: found.reasons },
      keep: keeper(app, run, words, `Score ${num(found.score, 3)}; rows are flagged from ${num(found.threshold, 3)}.`), note: "How much the score falls when one column gets its usual value and the others stay. The falls do not add up: some rows are unusual only as a combination.",
    }));
    why.scrollIntoView({ block: "nearest" });
    tell(`Shown: ${words}.`);
  };
  return [
    heading(app, run, title, `${plural(r.flagged, "row")} flagged of ${num(run.rows)} (${pct(r.flagged_share, 2)})`, `Stability ${num(run.summary.stability.mean, 2)}: how much the flagged rows overlap when the method learns from other rows; 1 means the same rows, 0 none.`,
      run.known && knownFound(app, run), listsOf(app, run)),
    section(`The ${r.top.length === 1 ? "most unusual row" : `${r.top.length} most unusual rows`}`, null, table([
      { key: "row", label: id ?? "Row", render: (t) => button(String(t.id ?? t.row), () => explain(t.row), "text", { "aria-label": `Why is ${id ?? "row"} ${t.id ?? t.row} unusual?` }) }, { key: "score", label: "Score", num: true, render: (t) => num(t.score, 3) },
      { key: "reasons", label: "What stands out", wrap: true, render: (t) => t.reasons.map((c) => `${c.column} = ${text(c.value)} (usual: ${text(c.usual)})`).join("; ") || "Only the combination" },
    ], r.top, { label: "Most unusual rows" }), h("p", null, h("small", null, "Choose a row to see why.")), why),
    ...(r.beside ? rebuiltShown(app, run) : []),
    ...(r.kinds ? kindsShown(app, run) : []),
    r.stands_out?.columns.length > 1 && standsOut(app, run),
    h("div", { class: "pair" },
      part(spread, chart({ title: spread, legend: legendOf([[`Flagged, from ${num(r.threshold, 3)}`, "--c2"], ["Other rows", "--c1"]]), svg: histogram(spread, r.scores, "Score, higher is more unusual", false, r.threshold), data: { columns: [{ key: "from", num: true }, { key: "to", num: true }, { key: "rows", num: true }], rows: r.scores.counts.map((rows, i) => ({ from: r.scores.edges[i], to: r.scores.edges[i + 1], rows })) }, keep: keeper(app, run, spread, `${num(r.flagged)} rows are flagged.`), note: "Rows far to the right, apart from the others, are the ones to look at first." })),
      part(which, chart({ title: which, svg: bars(which, r.columns.slice(0, 15).map((c) => ({ label: c.column, value: c.contribution })), { format: (v) => num(v, 2) }), data: { columns: [{ key: "column", label: "Column" }, { key: "contribution", label: "Average fall in score", num: true }], rows: r.columns }, keep: keeper(app, run, which, ""), note: `The average fall in score of ${r.flagged > 200 ? "the 200 most unusual" : "the flagged"} rows when the column gets its usual value.` })),
      part("Map of the rows", rowMap(app, run, "Map of the rows", (a) => (a ? "--c2" : "--c-rest"), legendOf([["Flagged", "--c2"], ["Other rows", "--c-rest"]]), (a) => (a ? "flagged" : "not flagged")))),
    about(run),
  ];
}
