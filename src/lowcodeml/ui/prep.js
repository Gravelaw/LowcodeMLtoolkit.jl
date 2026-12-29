// Preparation on the Model page: the settings, and pictures of what they did to each column.
import { blob, button, checkbox, checks, field, fold, h, input, list, notice, num, pct, plural, problem, save, select, table, tick, toast, url } from "./core.js";
import { bars, chart, heatmap, histogram } from "./charts.js";
import { newerNote, savedDialog, stampOf, stampWords } from "./saved.js";

const OUTLIERS = [["keep", "Keep as they are"], ["iqr", "Limit outliers"], ["far", "Limit far outliers only"], ["percentile", "Limit the outer 1% on each side"]];
export const NUMBER_FILLS = [["auto", "What suits each column"], ["median", "Middle value (median)"], ["mean", "Average"], ["common", "Most common value"], ["estimate", "Estimate from the other columns"], ["zero", "Zero"], ["keep", "Leave missing (tree models only)"]];
export const LABEL_FILLS = [["own", "Count as an answer of their own"], ["common", "Most common label"]];
const NEW_LABELS = [["average", "Answer it like an average row, with a note"], ["refuse", "Refuse the row"]];
const TRANSFORM = [["none", "No"], ["auto", "Only skewed columns"], ["power", "Every column"]];
const SCALE = [["standard", "Average and spread"], ["robust", "Middle and quartiles (robust)"], ["minmax", "Lowest to highest (min-max)"], ["off", "Off"]];
/** Runs from before there was a choice hold true or false. */
const scaleOf = (value) => (value === true ? "standard" : value === false ? "off" : value);
const CATEGORIES = [["labels", "One column per label"], ["target", "Average target per label"], ["auto", "Average target if over 20 labels"]];
const TEXT = [["auto", "Count words in sentences"], ["words", "Always count words"], ["labels", "Treat as labels"], ["answers", "Several answers per cell: one column each"], ["pieces", "Pieces of letters, for typing errors and codes"], ["auto_answers", "What suits each column"]];
const DATES = [["number", "One number"], ["parts", "Also hour, weekday and month"]];
const BINS = [["0", "No"], ...[3, 4, 5, 8, 10].map((n) => [String(n), `${n} groups`])];
const KEEP = [["all", "All"], ["auto", "Only columns that help"], ...[5, 10, 20, 50].map((n) => [String(n), `The best ${n}`])];
const PCA = [["0", "No"], ["0.8", "Keep 80% of the variation"], ["0.9", "Keep 90%"], ["0.95", "Keep 95%"], ["2", "2 components"], ["3", "3 components"], ["5", "5 components"]];
const GROUPS = [["0", "No"], ...[2, 3, 4, 5, 6, 8, 10, 15].map((n) => [String(n), `${n} groups`])];
/** What can be tried next to the chosen setting: [setting, value, words]. */
const TRIES = [["outliers", "far", "Limit far outliers"], ["transform", "auto", "Pull in long tails"], ["scale", "robust", "Scale by middle and quartiles"], ["scale", "minmax", "Scale from lowest to highest"], ["bins", 5, "Numbers in 5 groups"], ["categories", "target", "Average target per label"], ["interactions", 5, "Up to 5 products of two numbers"], ["select", "auto", "Only columns that help"], ["pca", 0.9, "Mix numbers into fewer (PCA)"], ["groups", 4, "4 groups of similar rows"], ["groups", 8, "8 groups of similar rows"], ["unusual", true, "How unusual each row is"], ["squeeze", 8, "8 columns that sum up the row (autoencoder)"]];
const OWN = { numeric_missing: ["Fill missing numbers with", NUMBER_FILLS], label_missing: ["Missing labels", LABEL_FILLS], outliers: ["Extreme numbers", OUTLIERS], transform: ["Pull in long tails", TRANSFORM], scale: ["Scale numbers by", SCALE], bins: ["Put numbers in groups", BINS], categories: ["Labels", CATEGORIES], new_labels: ["A label that training never had", NEW_LABELS], text: ["Text", TEXT], dates: ["Dates", DATES] };
const known = (options, value) => (options.some(([k]) => k === String(value)) ? options : [...options, [String(value), String(value)]]);
const plain = (value) => (value !== "" && !Number.isNaN(Number(value)) ? Number(value) : value);

/** The settings. `read()` gives them as the engine wants them. `preview` is called with nothing and shows their effect; without it there is no button for that.
 * `saved`: { app, table, from, newer } offers saved preparations; `from` says which one the settings came from. */
export function prepForm(info, old, columns, preview, saved = null) {
  const all = { ...info.standard, ...old }, prep = { ...all, scale: scaleOf(all.scale) }, own = structuredClone(prep.columns ?? {});
  for (const [name, settings] of Object.entries(own)) if (settings.only_groups) delete own[name]; // the app sets it by itself
  const choice = (options, key) => select(known(options, prep[key]), String(prep[key]));
  const boxes = {
    numeric_missing: choice(NUMBER_FILLS, "numeric_missing"), label_missing: choice(LABEL_FILLS, "label_missing"), new_labels: choice(NEW_LABELS, "new_labels"), missing_flag: checkbox(prep.missing_flag), scale: choice(SCALE, "scale"), max_categories: input(prep.max_categories, { type: "number", min: 1 }), rare_from: input(prep.rare_from, { type: "number", min: 1 }),
    outliers: choice(OUTLIERS, "outliers"), transform: choice(TRANSFORM, "transform"), bins: choice(BINS, "bins"), categories: choice(CATEGORIES, "categories"), text: choice(TEXT, "text"), max_words: input(prep.max_words, { type: "number", min: 1 }), dates: choice(DATES, "dates"),
    interactions: input(prep.interactions, { type: "number", min: 0, max: 50 }), select: choice(KEEP, "select"), pca: choice(PCA, "pca"), groups: choice(GROUPS, "groups"), unusual: checkbox(prep.unusual), copies: checkbox(prep.copies === "drop"),
    alike: input(prep.alike, { type: "number", min: 0.8, max: 1, step: 0.01 }),
    squeeze: input(prep.squeeze, { type: "number", min: 0, max: 100 }), squeeze_layers: input(prep.squeeze_layers), squeeze_noise: input(prep.squeeze_noise, { type: "number", min: 0, max: 0.9, step: 0.05 }), squeeze_rounds: input(prep.squeeze_rounds, { type: "number", min: 1 }),
  };
  const squeezing = h("div", { class: "form" }, info.no_network && notice("warn", info.no_network), field("Layers before the middle", boxes.squeeze_layers), field("Share of values hidden meanwhile, for these columns", boxes.squeeze_noise), field("Rounds to learn the rows, at most", boxes.squeeze_rounds));
  const howAlike = field("Say the same from this share of rows on", boxes.alike, "0.98: at most 2 of 100 rows differ. For numbers it is the correlation."), more = () => {
    howAlike.hidden = !boxes.copies.checked;
    squeezing.hidden = !Number(boxes.squeeze.value);
  };
  boxes.squeeze.addEventListener("input", more);
  boxes.copies.addEventListener("change", more);
  more();
  const set = (values) => {
    for (const [key, value] of Object.entries(values)) if (boxes[key]) boxes[key].type === "checkbox" ? (boxes[key].checked = value === true || value === "drop") : (boxes[key].value = String(value));
    more();
  };
  // Settings of a saved preparation for columns that are not here. They stay with it, and the engine leaves them out.
  const absent = Object.fromEntries(Object.entries(own).filter(([c]) => saved && !columns.includes(c)));
  for (const c of Object.keys(absent)) delete own[c];
  const values = () => ({ ...Object.fromEntries(Object.entries(boxes).map(([key, box]) => [key, key === "copies" ? (box.checked ? "drop" : "keep") : box.type === "checkbox" ? box.checked : plain(box.value)])), columns: { ...own, ...absent } });
  let from = saved?.from ? stampOf(saved.from) : null, started = "";
  const came = h("div", { role: "status" }), edited = () => Boolean(saved?.from?.changed && from?.checksum === saved.from.checksum) || JSON.stringify(values()) !== started;
  const read = () => ({ ...values(), ...(from ? { saved: { ...from, ...(edited() ? { changed: true } : {}) } } : {}) });
  const said = () => {
    const gone = Object.keys(absent), newer = from && from.version === saved.from?.version && saved.newer?.[from.name];
    const lost = there ? Object.entries(own).filter(([, s]) => s.against && !others.includes(s.against)).map(([c, s]) => ` ${c} is not compared, because there is no ${s.against} here.`).join("") : "";
    came.replaceChildren(...[from && h("p", null, h("small", null, `From ${stampWords({ ...from, changed: edited() })}.${gone.length ? ` Its settings for ${gone.join(", ")} are left out: there is no such input here.` : ""}${lost}`)),
      newer && newerNote(from.name, newer, openSaved)].filter(Boolean));
  };
  function use(one) {
    for (const c of [...Object.keys(own), ...Object.keys(absent)]) delete (c in own ? own : absent)[c];
    for (const [c, settings] of Object.entries(structuredClone(one.prep.columns))) (columns.includes(c) ? own : absent)[c] = settings;
    set({ ...info.standard, ...one.prep });
    from = stampOf(one);
    draw();
    begin();
    node.dispatchEvent(new Event("change", { bubbles: true }));
  }
  const openSaved = (then) => savedDialog(saved.app, "preparation", { name: saved.table, keep: { given: () => ({ table: saved.table, prep: values() }) }, use: (one) => {
    use(one);
    if (typeof then === "function") then();
  } });
  const fresh = (values) => { // no longer the saved one, not even with changes
    set(values);
    from = null;
    for (const c of Object.keys(absent)) delete absent[c];
    said();
  };
  const begin = () => {
    started = JSON.stringify(values());
    said();
  };
  const rows = h("div", { class: "form" }), hint = h("div", { class: "form" });
  /** How the cells of one column are split. An empty field leaves it to the app. */
  const splitting = (settings) => (settings.text === "pieces" ? [["piece_columns", "Columns made of the pieces", "More tell more names apart, above all for linear models.", 30], ["piece_from", "Letters of the shortest piece", "", 3], ["piece_to", "Letters of the longest piece", "", 4], ["max_pieces", "Pieces known", "The most common ones.", 5000]]
    : [["separator", "What stands between the answers", "Found by itself when empty.", ""], ["max_answers", "Answers kept", "The most common ones.", 50], ["fewest", "Rows an answer needs", "", 2]]).map(([key, label, help, usual]) => {
    const box = input(settings[key] ?? "", { ...(usual ? { type: "number", min: 1, placeholder: String(usual) } : { maxlength: 10 }) });
    box.addEventListener("change", () => {
      if (box.value.trim() === "") delete settings[key];
      else settings[key] = usual ? Number(box.value) : box.value;
    });
    return field(label, box, help);
  });
  // Numbers beside the average of their own group. The two settings live with the other settings of the column.
  const there = saved?.app.view.tables[saved.table], kind = (c) => there?.types[c], numbers = columns.filter((c) => !there || !kind(c) || /^(u?int|float|decimal|amount|number)/.test(kind(c)));
  const others = there ? [...Object.keys(there.types), ...there.derived].filter((c) => there.roles?.[c] !== "target") : columns, pairs = h("div", { class: "form" });
  const drawPairs = () => pairs.replaceChildren(...Object.entries(own).filter(([, settings]) => settings.against && (others.includes(settings.against) || !from)).map(([name, settings]) => {
    const extra = input(settings.against_rows ?? 10, { type: "number", min: 0, max: 10000, onchange: () => (settings.against_rows = Math.min(10000, Math.max(0, Number(extra.value) || 0))) });
    return h("fieldset", null, h("legend", null, `${name} compared with others of the same ${settings.against}`), field("Draw small groups to the average of all", extra, "As if so many more rows of each group had the average of all. 0: not at all."), button("Remove", () => {
      delete settings.against;
      delete settings.against_rows;
      if (!Object.keys(settings).length) delete own[name];
      draw();
      node.dispatchEvent(new Event("change", { bubbles: true }));
    }, "text", { "aria-label": `Do not compare ${name}` }));
  }));
  /** `opened`: columns whose other settings were asked for, so that they show although nothing is chosen yet. */
  const number = select([["", "Choose a number"], ...numbers], ""), group = select([["", "Choose a column"], ...others], ""), opened = new Set(), wrong = h("div", { role: "alert" });
  const compare = h("div", { class: "form" }, h("small", null, "One new column: the number minus the average of its group, such as hb compared with others of the same hospital. The averages come from the training rows of each fold, and the number itself stays."), pairs, field("Number", number), field("Within the same", group, "Such as the hospital, the shop or the product."),
    h("div", null, button("Compare", () => {
      const text = !number.value || !group.value ? "Choose a number and a column." : number.value === group.value ? "Choose two different columns." : "";
      wrong.replaceChildren(...(text ? [h("p", { class: "warn" }, text)] : []));
      if (text) return;
      own[number.value] = { ...own[number.value], against: group.value };
      number.value = group.value = "";
      draw();
      node.dispatchEvent(new Event("change", { bubbles: true }));
    })), wrong);
  const draw = () => {
    drawPairs();
    const shown = Object.entries(own).filter(([name, settings]) => !settings.against || opened.has(name) || Object.keys(settings).some((k) => OWN[k]));
    rows.replaceChildren(...shown.map(([name, settings]) => h("fieldset", null, h("legend", null, name),
      Object.entries(OWN).map(([key, [label, options]]) => field(label, select([["", "As for all columns"], ...options], settings[key] == null ? "" : String(settings[key]), (value) => {
        if (value === "") delete settings[key];
        else settings[key] = plain(value);
        if (key === "text") draw();
      }))), ["answers", "pieces"].includes(settings.text) && splitting(settings),
      button("Remove", () => {
        opened.delete(name);
        if (settings.against) own[name] = { against: settings.against, against_rows: settings.against_rows ?? 10 };
        else delete own[name];
        draw();
      }, "text", { "aria-label": `Remove the settings for ${name}` }))));
  };
  draw();
  const add = select([["", "Choose a column"], ...columns], "", (name) => {
    if (name) own[name] ??= {};
    opened.add(name);
    add.value = "";
    draw();
  });
  const single = fold("Other settings for one column", field("Which column", add), rows);
  const node = fold("Preparation",
    h("div", { class: "row" }, button("Automatic", () => fresh({ ...info.standard, ...info.automatic }), "", { title: "Sets everything below so that the training rows decide per column" }), button("Basic", () => fresh(info.standard)), saved && button("Saved…", () => openSaved(), "", { title: "Preparations that you keep for all projects" })), came,
    h("small", null, "Automatic lets the training rows decide for each column. You can still change every setting."),
    field("Fill missing numbers with", boxes.numeric_missing, "What suits each column: hides known values, and takes the way that guesses them best. Tree models then get the blanks as they are."), field("Missing labels", boxes.label_missing), tick("Also mark where a value was missing", boxes.missing_flag),
    field("Extreme numbers", boxes.outliers), field("Pull in long tails", boxes.transform, "Helps linear models, SVMs and neural networks. Trees do not need it."), field("Scale numbers by", boxes.scale, "With robust, a few extreme values do not change the unit. To tame them, set limits above. Lowest to highest gives 0 to 1. Trees ignore this."), field("Put numbers in groups", boxes.bins),
    field("Labels", boxes.categories, "The average is taken over other rows, so a row never sees its own answer."), field("Labels kept per column", boxes.max_categories, "Rarer labels are grouped together."), field("Rows a label needs to stand alone", boxes.rare_from, "Labels with fewer training rows are grouped together. 1 leaves each alone."), field("A label that training never had", boxes.new_labels, "For rows that the finished model gets. Refuse them where a wrong answer costs more than none. Scores of a run don't change."),
    field("Text", boxes.text), field("Dates", boxes.dates, "With only one long number, a model cannot tell morning from evening. The month is used when the rows cover a year."), field("Words kept per column", boxes.max_words),
    field("Products of two numbers to add", boxes.interactions, "Up to this many, and only ones that add something. 0 for none."), field("Columns to keep", boxes.select), tick("Of columns that say the same, keep one", boxes.copies), h("small", null, "Such as a country and its code. Together they share one effect, so each looks unimportant. The one with fewer blanks stays."), howAlike, field("Mix numbers into components (PCA)", boxes.pca),
    field("Tell the model which group of similar rows a row is in", boxes.groups, "The groups are learned from the training rows of each fold, without the target."), tick("Tell the model how unusual each row is", boxes.unusual),
    field("Columns to add that sum up the row (autoencoder)", boxes.squeeze, "A network learns to rebuild each row from so few numbers, and these become columns. 0 for none. It needs PyTorch and takes longer. Try components (PCA) first."), squeezing,
    fold("Compare a number within its group", compare), single,
    preview && [button("Show what this does", preview), h("small", null, "Learned from the training folds only.")]);
  /** Take over a few settings, as an advice names them. */
  const apply = ({ columns: single = {}, ...values }) => {
    set(values);
    for (const [name, settings] of Object.entries(single)) own[name] = { ...own[name], ...settings };
    draw();
    node.dispatchEvent(new Event("change", { bubbles: true }));
  };
  /** Questions about single columns, each with a button that says yes. */
  const ask = (found, use) => {
    const open = found.filter((f) => Object.keys(f.prep).every((k) => own[f.column]?.[k] == null && String(boxes[k].value) !== String(f.prep[k]) && !(f.prep[k] === "answers" && boxes.text.value === "auto_answers")));
    hint.replaceChildren(...open.slice(0, 3).map((f) => {
      const line = h("div", { class: "form" }, h("small", null, f.text), button(f.words, () => {
        use(f.column); // free text is no input until somebody says how to read it
        apply({ columns: { [f.column]: f.prep } });
        node.open = single.open = true;
        line.remove();
      }, "", { "aria-label": `${f.words}: ${f.column}` }));
      return line;
    }), ...(open.length > 3 ? [h("small", null, `${plural(open.length - 3, "more column")} like this.`)] : []));
  };
  if (saved) {
    node.addEventListener("change", said);
    node.addEventListener("click", () => queueMicrotask(said));
    begin();
  }
  return { node, read, apply, hint, ask, openSaved };
}

/** Preparations to try beside the chosen one. `grid(prep)` gives them as the engine wants them. */
export function prepTries(standard, tried = {}, saved = null) {
  const key = ([name, value]) => `${name}=${value}`, off = TRIES.filter(([name, value]) => (tried[name] ?? []).includes(value)).map(key);
  const box = checks("Also try", TRIES.map((t) => [key(t), t[2]]), off, "Each tick is tried with and without, together with the others and with the settings of the model.");
  const grid = (prep) => {
    const out = {};
    for (const t of TRIES) {
      if (!box.chosen.includes(key(t))) continue;
      const values = (out[`prep.${t[0]}`] ??= [prep[t[0]]]);
      values.push(values[0] === t[1] ? standard[t[0]] : t[1]); // "without" is the standard when the form already has it
    }
    return Object.fromEntries(Object.entries(out).map(([k, values]) => [k, [...new Set(values)]]).filter(([, values]) => values.length > 1));
  };
  const whole = h("div");
  let others = null;
  saved?.act("saved", { kind: "preparation" }).then(({ saved: found }) => {
    const usable = found.filter((one) => !one.damaged);
    if (!usable.length) return;
    others = checks("Compare with saved ones", usable.map((one) => [`${one.name}@${one.version}`, `${one.name}, version ${one.version}`]), [], "Each is tried whole, beside the one above and on the same folds. This needs fixed settings, not a search for them.");
    whole.replaceChildren(others);
  }, () => {}); // the form works without them
  return { node: fold("Try other preparations too", box, whole), grid, saved: () => others?.chosen ?? [] };
}

/** Pictures of a fitted preparation, one at a time. `keep(title, text)` adds the shown one to the report. */
/** The first rows as the model got them, with a file of all of them. `from`: {app, run, member}. */
function received({ app, run, member }) {
  const place = h("div", { class: "form" }, h("p", { role: "status" }, "Preparing the rows again…")), what = "The table the model gets";
  const write = (kind) => async () => {
    const file = `prepared-${run.id}${member ? `-${member}` : ""}-${Date.now().toString(36)}.${kind}`, made = await app.run("save_prepared", { run_id: run.id, name: file, member }, `Write ${file}`, { always: true });
    if (!made) return;
    save(await blob(`${app.home()}/exports/${url(made.file)}`), made.file);
    toast(`Saved ${plural(made.rows, "row")} to your downloads, and as ${made.file} in the exports folder.`);
  };
  app.run("prepared", { run_id: run.id, member }, what, { always: true }).then((seen) => {
    if (!seen) return place.replaceChildren(h("p", null, h("small", null, "Stopped.")));
    const number = new Set([...seen.front.slice(0, 2), ...seen.columns.map((c) => c.name)]);
    place.replaceChildren(...[
      h("p", null, `${plural(seen.rows, "learning row")} and ${plural(seen.columns.length, "column")}. No test rows.`),
      notice("warn", seen.notes[0]), seen.notes.length > 1 && list(seen.notes.slice(1)),
      h("div", { class: "row" }, button("Save as CSV", write("csv")), button("Save as Parquet", write("parquet"))),
      h("h4", null, `The first ${plural(seen.first.length, "row")}`),
      table(seen.shown.map((key) => ({ key, label: key, num: number.has(key) })), seen.first, { label: what }),
      seen.columns.length + seen.front.length > seen.shown.length && h("p", null, h("small", null, `${plural(seen.columns.length + seen.front.length - seen.shown.length, "more column")} in the file.`)),
      fold("What each column is", table([{ key: "name", label: "Column", head: true }, { key: "input", label: "Made from", wrap: true }, { key: "did", label: "What was done", wrap: true }], seen.columns, { label: "What each column is" }))].filter(Boolean));
  }).catch((error) => place.replaceChildren(problem(error)));
  return place;
}

/** `from` names the run behind it: then the prepared rows themselves can be seen too. */
export function prepResult(prep, target, keep, from) {
  const place = h("div", { class: "form", "aria-live": "polite" }), views = [];
  const typical = prep.outcome != null ? `share of "${prep.outcome}"` : `average ${target}`, value = (v) => (prep.outcome != null ? pct(v) : num(v));
  const steady = prep.columns.some((c) => c.folds), scored = prep.columns.some((c) => c.gain != null);
  const inFolds = (c) => (c.folds ? `${c.folds_kept} of ${c.folds}` : "");
  views.push(["What happened to each column", () => [
    scored && chart({
      title: "How useful each column is", keep: keep("How useful each column is", "Columns that did not beat a shuffled copy of themselves were dropped."),
      legend: null, svg: bars("How useful each column is", prep.columns.filter((c) => c.gain != null).sort((a, b) => b.gain - a.gain).slice(0, 25).map((c) => ({ label: c.kept ? c.column : `${c.column} (dropped)`, value: c.gain, tone: c.kept ? "--c1" : "--c2", tip: `${pct(c.gain)}, its shuffled copy ${pct(c.noise)}\n${c.did}` })), { format: (v) => pct(v) }),
      data: { columns: [{ key: "column", label: "Column" }, { key: "kept", label: "Kept" }, { key: "gain", label: "Usefulness", num: true }, { key: "noise", label: "Shuffled copy", num: true }, { key: "did", label: "What happened", wrap: true }], rows: prep.columns },
      note: "Share of the improvement in small tree models. The rest went to shuffled copies of the columns, which is pure luck.",
    }),
    table([{ key: "column", label: "Column" }, { key: "did", label: "What happened", wrap: true }, steady && { key: "folds_kept", label: "Kept in folds", num: true, render: inFolds }], prep.columns, { label: "What happened to each column" }),
    h("p", null, h("small", null, `${plural(prep.columns.length, "input")} became ${plural(prep.matrix_columns, "column")} for the model.${steady ? " A column kept in only some folds is a close call." : ""}`)),
  ]]);
  for (const n of prep.numbers) views.push([`${n.column}: before and after`, () => {
    const did = [n.clip && `${plural(n.below + n.above, "value")} pulled in to ${num(n.clip[0])} to ${num(n.clip[1])}`, n.lambda != null && `Yeo-Johnson curve with λ = ${num(n.lambda, 2)}`].filter(Boolean).join("; ");
    const one = (title, part, name) => chart({ title: `${n.column} ${title}`, keep: keep(`${n.column} ${title}`, did), svg: histogram(`${n.column} ${title}`, part, name), data: { columns: [{ key: "from", num: true }, { key: "to", num: true }, { key: "rows", num: true }], rows: part.counts.map((rows, i) => ({ from: part.edges[i], to: part.edges[i + 1], rows })) } });
    return [h("div", { class: "pair" }, one("before", n.before, n.column), one("after", n.after, n.lambda != null ? `${n.column}, on the new scale` : n.column)),
      h("p", null, h("small", null, `${did}. Skewness went from ${num(n.skew_before, 2)} to ${num(n.skew_after, 2)}; 0 is symmetric.`))];
  }]);
  for (const b of prep.bins) views.push([`${b.column}: groups`, () => {
    const known = b.groups.some((g) => g.average != null), title = known ? `${b.column}: ${typical} per group` : `${b.column}: rows per group`;
    return chart({ title, keep: keep(title, "Groups with about the same number of rows."), svg: bars(title, b.groups.map((g) => ({ label: g.group, value: known ? g.average : g.rows, tip: `${plural(g.rows, "row")}${known && g.average != null ? `\n${typical} ${value(g.average)}` : ""}` })), { format: known ? value : num }),
      data: { columns: [{ key: "group", label: b.column }, { key: "rows", num: true }, known && { key: "average", label: typical, num: true }].filter(Boolean), rows: b.groups }, note: "The groups were cut so that each holds about the same number of rows. Many equal values can make them uneven." });
  }]);
  for (const l of prep.labels) views.push([`${l.column}: averages`, () => {
    const spot = h("div"), many = l.outcomes.length > 1;
    const show = (outcome) => {
      const at = many ? l.outcomes.indexOf(outcome) : 0, title = `${l.column}: ${many ? `share of "${outcome}"` : typical} per label`, say = many ? (v) => pct(v) : value;
      spot.replaceChildren(chart({ title, keep: keep(title, "The number that takes the place of each label."), svg: bars(title, l.labels.map((r) => ({ label: r.label, value: r.averages[at], tip: `${say(r.averages[at])}\n${plural(r.rows, "row")}` })), { format: say }),
        data: { columns: [{ key: "label", label: l.column }, { key: "rows", num: true }, { key: "average", num: true }], rows: l.labels.map((r) => ({ label: r.label, rows: r.rows, average: r.averages[at] })) },
        note: `The number that takes the place of each label. Labels with few rows are drawn towards the overall average.${l.count > l.labels.length ? ` The most common of ${num(l.count)} labels are shown.` : ""}` }));
    };
    const pick = select(l.outcomes.map((o) => o ?? ""), l.outcomes[0] ?? "", show);
    show(l.outcomes[0]);
    return [many && field("Class", pick), spot];
  }]);
  const byGroup = (title, note, groups) => {
    const known = groups.some((g) => g.average != null), name = `${title}: ${known ? typical : "rows"}`;
    return chart({ title: name, keep: keep(name, note), svg: bars(name, groups.map((g) => ({ label: g.group, value: known ? g.average ?? 0 : g.rows, tip: `${plural(g.rows, "row")}${g.average != null ? `\n${typical} ${value(g.average)}` : ""}` })), { format: known ? value : num }),
      data: { columns: [{ key: "group", label: title }, { key: "rows", num: true }, known && { key: "average", label: typical, num: true }].filter(Boolean), rows: groups }, note });
  };
  for (const a of prep.answers ?? []) views.push([`${a.column}: answers`, () => byGroup(a.column, `One cell can hold several answers. ${plural(a.count, "answer")} became a column each.`, a.groups)]);
  for (const d of prep.dates ?? []) for (const p of d.parts) views.push([`${d.column}: ${p.part}`, () => byGroup(`${d.column}, ${p.part}`, "In the time that the table is in. Times with a zone were turned into UTC when the file was read.", p.groups)]);
  for (const p of prep.pieces ?? []) views.push([`${p.column}: pieces of letters`, () => {
    const title = `Pieces of letters in ${p.column}`, twins = `Written differently, nearly the same to the model: ${p.column}`;
    return [chart({ title, keep: keep(title, "Share of texts that hold the piece."), svg: bars(title, p.words.map((r) => ({ label: r.word.replaceAll(" ", "␣"), value: r.share })), { format: (v) => pct(v) }), data: { columns: [{ key: "word", label: "Piece" }, { key: "share", num: true }], rows: p.words },
      note: `Share of texts that hold the piece; ␣ is the edge of a word. ${plural(p.count, "piece")} became ${plural(p.columns, "column")}, which keep ${pct(p.told)} of the differences between the texts.` }),
    p.alike.length > 0 && h("div", { class: "form" }, h("h4", null, twins), table([{ key: "one", label: "Text" }, { key: "other", label: "Nearly the same" }, { key: "alike", label: "How alike", num: true, render: (r) => pct(r.alike) }, { key: "rows", num: true }], p.alike))];
  }]);
  for (const w of prep.words) views.push([`${w.column}: words`, () => {
    const title = `Words in ${w.column}`;
    return chart({ title, keep: keep(title, "Share of texts that use the word."), svg: bars(title, w.words.map((r) => ({ label: r.word, value: r.share })), { format: (v) => pct(v) }), data: { columns: [{ key: "word" }, { key: "share", num: true }], rows: w.words },
      note: `Share of texts that use the word. ${plural(w.count, "word")} became a column. Words in only one text, or in more than half of them, are left out.` });
  }]);
  if (prep.products.length) views.push(["Products that were added", () => chart({ title: "Products that were added", keep: keep("Products that were added", "Correlation with what the columns alone leave unexplained."), svg: bars("Products that were added", prep.products.map((p) => ({ label: p.name, value: p.strength, tip: `${num(p.strength, 3)}${p.folds ? `\nfound in ${inFolds(p)} folds` : ""}` })), { format: (v) => num(v, 2) }),
    data: { columns: [{ key: "name", label: "Product" }, { key: "strength", num: true }, ...(steady || prep.products[0].folds ? [{ key: "folds_kept", label: "Found in folds", num: true }] : [])], rows: prep.products }, note: "Correlation with what straight lines through the columns leave unexplained." })]);
  if (prep.components.length) views.push(["Components (PCA)", () => {
    const c = prep.components, names = c[0].weights.map((w) => w.column).sort(), total = c.reduce((sum, p) => sum + p.share, 0);
    const weights = c.map((p) => names.map((n) => p.weights.find((w) => w.column === n).weight));
    return [chart({ title: "Variation in each component", keep: keep("Variation in each component", `Together ${pct(total)} of the variation.`), svg: bars("Variation in each component", c.map((p) => ({ label: p.name, value: p.share })), { format: (v) => pct(v) }), data: { columns: [{ key: "name", label: "Component" }, { key: "share", num: true }], rows: c }, note: `Together they hold ${pct(total)} of the variation in ${plural(names.length, "number column")}.` }),
      chart({ title: "What each component is made of", keep: keep("What each component is made of", "Weight of each column."), svg: heatmap("What each component is made of", { rows: c.map((p) => p.name), columns: names, values: weights, row_tree: [], column_tree: [] }, { limit: 1, scaleLabel: "weight", tip: (i, j) => `${c[i].name}, ${names[j]}\n${num(weights[i][j], 2)}` }), data: { columns: [{ key: "component" }, { key: "column" }, { key: "weight", num: true }], rows: c.flatMap((p) => p.weights.map((w) => ({ component: p.name, ...w }))) } })];
  }]);
  for (const a of prep.against ?? []) views.push([`${a.column} compared within ${a.group}`, () => {
    const title = `Average ${a.column} per ${a.group}`, part = (name, counts, label) => chart({ title: name, keep: keep(name, `Each value minus the average of its ${a.group}.`), svg: histogram(name, counts, label), data: { columns: [{ key: "from", num: true }, { key: "to", num: true }, { key: "rows", num: true }], rows: counts.counts.map((rows, i) => ({ from: counts.edges[i], to: counts.edges[i + 1], rows })) } });
    return [h("h3", null, title), chart({ title, keep: keep(title, "What is taken off the value of each row."), svg: bars(title, [...a.groups.map((g) => ({ label: g.label, value: g.average, tip: `${num(g.average)}\n${plural(g.rows, "row")}` })), { label: "All rows", value: a.average, tone: "--c-rest", tip: `${num(a.average)}\nfor a ${a.group} that training never saw` }]),
      data: { columns: [{ key: "label", label: a.group }, { key: "rows", num: true }, { key: "average", num: true }], rows: a.groups }, note: `Taken off the value of each row. Small groups are drawn to the average of all, ${num(a.average)}, as if ${plural(a.smoothing, "more row")} had it. A new ${a.group} gets that one.${a.count > a.groups.length ? ` The largest of ${num(a.count)} are shown.` : ""}` }),
    h("div", { class: "pair" }, part(`${a.column} before`, a.before, a.column), part(`${a.column} compared`, a.after, `${a.column} minus its average`))];
  }]);
  if (prep.groups) views.push(["Groups of similar rows", () => {
    const g = prep.groups, known = g.groups.some((r) => r.average != null), title = known ? `${typical[0].toUpperCase()}${typical.slice(1)} per group of rows` : "Size of each group of rows", apart = "What sets the groups apart", limit = Math.max(...g.away.flat().map(Math.abs), 0.1);
    const steadyWords = g.stability == null ? "" : ` Learned again in each fold, the groups agree ${num(g.stability, 2)}, where 1 is the same groups and 0 is chance.${g.stability < 0.5 ? " So they depend much on which rows are seen." : ""}`;
    return [h("h3", null, title), chart({ title, keep: keep(title, "Groups of similar rows, learned without the target."), svg: bars(title, g.groups.map((r) => ({ label: r.group, value: known ? r.average ?? 0 : r.share, tip: `${pct(r.share)} of the rows${known && r.average != null ? `\n${typical} ${value(r.average)}` : ""}` })), { format: known ? value : (v) => pct(v) }), data: { columns: [{ key: "group", label: "Group" }, { key: "share", label: "Share of rows", num: true }, known && { key: "average", label: typical, num: true }].filter(Boolean), rows: g.groups }, note: `The model sees which group a row is in.${known ? " Groups with about the same bar tell it little." : ""}${steadyWords}` }),
      h("h3", null, apart), chart({ title: apart, keep: keep(apart, "Distance from the average row, in standard deviations."), svg: heatmap(apart, { rows: g.groups.map((r) => r.group), columns: g.columns, values: g.away, row_tree: [], column_tree: [] }, { limit, scaleLabel: "standard deviations from the average", tip: (i, j) => `${g.groups[i].group}, ${g.columns[j]}\n${num(g.away[i][j], 2)} from the average` }), data: { columns: [{ key: "group", label: "Group" }, ...g.columns.map((c, j) => ({ key: `c${j}`, label: c, num: true }))], rows: g.groups.map((r, i) => ({ group: r.group, ...Object.fromEntries(g.away[i].map((v, j) => [`c${j}`, v])) })) } })];
  }]);
  if (prep.unusual) views.push(["How unusual each row is", () => {
    const u = prep.unusual, title = "How unusual the rows are", along = `${typical[0].toUpperCase()}${typical.slice(1)}, from ordinary to unusual rows`, known = u.tenths.some((t) => t.average != null), part = (_, i) => (i === 0 ? "most ordinary tenth" : i === u.tenths.length - 1 ? "most unusual tenth" : `tenth ${i + 1}`);
    return [h("h3", null, title), chart({ title, keep: keep(title, "Distance from the average row."), svg: histogram(title, u.histogram, "distance from the average row"), data: { columns: [{ key: "from", num: true }, { key: "to", num: true }, { key: "rows", num: true }], rows: u.histogram.counts.map((rows, i) => ({ from: u.histogram.edges[i], to: u.histogram.edges[i + 1], rows })) }, note: "The distance takes into account how the columns usually go together." }),
      known && h("h3", null, along), known && chart({ title: along, keep: keep(along, "Ten parts with the same number of rows."), svg: bars(along, u.tenths.map((t, i) => ({ label: part(t, i), value: t.average, tip: `score ${num(t.from)} to ${num(t.to)}\n${typical} ${value(t.average)}` })), { format: value }), data: { columns: [{ key: "part", label: "Rows" }, { key: "from", num: true }, { key: "to", num: true }, { key: "average", label: typical, num: true }], rows: u.tenths.map((t, i) => ({ part: part(t, i), ...t })) }, note: "If the bars are about the same, the score tells the model little on its own." })];
  }]);
  if (prep.squeezed) views.push(["Columns that sum up the row", () => {
    const { columns, inputs } = prep.squeezed, title = "How well each column comes back", about = `A network gives each row back from ${plural(columns, "number")}. Near 0%, a column hangs on no other one and is not in them.`;
    return [chart({ title, keep: keep(title, about), svg: bars(title, inputs.slice(0, 20).map((c) => ({ label: c.column, value: c.back, tip: `makes up ${pct(c.share)} of the new columns` })), { format: (v) => pct(v, 0) }), data: { columns: [{ key: "column", label: "Column" }, { key: "back", label: "Share that comes back", num: true }, { key: "share", label: "Part of the new columns", num: true }], rows: inputs }, note: about })];
  }]);
  if (from) views.push(["The table the model gets", () => received(from)]);
  const show = (at) => place.replaceChildren(...[views[Number(at)][1]()].flat().filter(Boolean));
  show(0);
  return h("div", { class: "form" }, prep.notes?.length > 0 && notice("warn", prep.notes.join(" ")), views.length > 1 && field("Show", select(views.map(([label], i) => [String(i), label]), "0", show, { "aria-label": "Show" })), place);
}
