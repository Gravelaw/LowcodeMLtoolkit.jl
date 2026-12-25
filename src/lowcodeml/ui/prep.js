// Preparation on the Model page: the settings, and pictures of what they did to each column.
import { button, checkbox, field, fold, h, input, notice, num, pct, plural, select, table, tick } from "./core.js";
import { bars, chart, heatmap, histogram } from "./charts.js";

const OUTLIERS = [["keep", "Keep as they are"], ["iqr", "Limit outliers"], ["far", "Limit far outliers only"], ["percentile", "Limit the outer 1% on each side"]];
const TRANSFORM = [["none", "No"], ["auto", "Only skewed columns"], ["power", "Every column"]];
const CATEGORIES = [["labels", "One column per label"], ["target", "Average target per label"], ["auto", "Average target if over 20 labels"]];
const TEXT = [["auto", "Count words in sentences"], ["words", "Always count words"], ["labels", "Treat as labels"]];
const BINS = [["0", "No"], ...[3, 4, 5, 8, 10].map((n) => [String(n), `${n} groups`])];
const KEEP = [["all", "All"], ["auto", "Only columns that help"], ...[5, 10, 20, 50].map((n) => [String(n), `The best ${n}`])];
const PCA = [["0", "No"], ["0.8", "Keep 80% of the variation"], ["0.9", "Keep 90%"], ["0.95", "Keep 95%"], ["2", "2 components"], ["3", "3 components"], ["5", "5 components"]];
const OWN = { outliers: ["Extreme numbers", OUTLIERS], transform: ["Pull in long tails", TRANSFORM], bins: ["Put numbers in groups", BINS], categories: ["Labels", CATEGORIES], text: ["Text", TEXT] };
const known = (options, value) => (options.some(([k]) => k === String(value)) ? options : [...options, [String(value), String(value)]]);
const plain = (value) => (value !== "" && !Number.isNaN(Number(value)) ? Number(value) : value);

/** The settings. `read()` gives them as the engine wants them. `preview` is called with nothing and shows their effect; without it there is no button for that. */
export function prepForm(info, old, columns, preview) {
  const prep = { ...info.standard, ...old }, own = structuredClone(prep.columns ?? {});
  const choice = (options, key) => select(known(options, prep[key]), String(prep[key]));
  const boxes = {
    numeric_missing: select([["median", "Median"], ["mean", "Average"], ["zero", "Zero"], ["keep", "Leave missing (tree models only)"]], prep.numeric_missing), missing_flag: checkbox(prep.missing_flag), scale: checkbox(prep.scale), max_categories: input(prep.max_categories, { type: "number", min: 1 }),
    outliers: choice(OUTLIERS, "outliers"), transform: choice(TRANSFORM, "transform"), bins: choice(BINS, "bins"), categories: choice(CATEGORIES, "categories"), text: choice(TEXT, "text"), max_words: input(prep.max_words, { type: "number", min: 1 }),
    interactions: input(prep.interactions, { type: "number", min: 0, max: 50 }), select: choice(KEEP, "select"), pca: choice(PCA, "pca"),
  };
  const set = (values) => {
    for (const [key, value] of Object.entries(values)) if (boxes[key]) boxes[key].type === "checkbox" ? (boxes[key].checked = value) : (boxes[key].value = String(value));
  };
  const read = () => ({ ...Object.fromEntries(Object.entries(boxes).map(([key, box]) => [key, box.type === "checkbox" ? box.checked : plain(box.value)])), columns: own });
  const rows = h("div", { class: "form" });
  const draw = () => rows.replaceChildren(...Object.entries(own).map(([name, settings]) => h("fieldset", null, h("legend", null, name),
    Object.entries(OWN).map(([key, [label, options]]) => field(label, select([["", "As for all columns"], ...options], settings[key] == null ? "" : String(settings[key]), (value) => {
      if (value === "") delete settings[key];
      else settings[key] = plain(value);
    }))),
    button("Remove", () => {
      delete own[name];
      draw();
    }, "text", { "aria-label": `Remove the settings for ${name}` }))));
  draw();
  const add = select([["", "Choose a column"], ...columns], "", (name) => {
    if (name) own[name] ??= {};
    add.value = "";
    draw();
  });
  const node = fold("Preparation",
    h("div", { class: "row" }, button("Automatic", () => set({ ...info.standard, ...info.automatic }), "", { title: "Sets everything below so that the training rows decide per column" }), button("Basic", () => set(info.standard))),
    h("small", null, "Automatic lets the training rows decide for each column. You can still change every setting."),
    field("Fill missing numbers with", boxes.numeric_missing), tick("Also mark where a value was missing", boxes.missing_flag), tick("Scale numbers (tree models ignore this)", boxes.scale),
    field("Extreme numbers", boxes.outliers), field("Pull in long tails", boxes.transform, "Helps linear models, SVMs and neural networks. Trees do not need it."), field("Put numbers in groups", boxes.bins),
    field("Labels", boxes.categories, "The average is taken over other rows, so a row never sees its own answer."), field("Labels kept per column", boxes.max_categories, "Rarer labels are grouped together."),
    field("Text", boxes.text), field("Words kept per column", boxes.max_words),
    field("Products of two numbers to add", boxes.interactions, "Up to this many, and only ones that add something. 0 for none."), field("Columns to keep", boxes.select), field("Mix numbers into components (PCA)", boxes.pca),
    fold("Other settings for one column", field("Which column", add), rows),
    preview && [button("Show what this does", preview), h("small", null, "Learned from the training folds only.")]);
  return { node, read };
}

/** Pictures of a fitted preparation, one at a time. `keep(title, text)` adds the shown one to the report. */
export function prepResult(prep, target, keep) {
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
  const show = (at) => place.replaceChildren(...[views[Number(at)][1]()].flat().filter(Boolean));
  show(0);
  return h("div", { class: "form" }, prep.notes?.length > 0 && notice("warn", prep.notes.join(" ")), views.length > 1 && field("Show", select(views.map(([label], i) => [String(i), label]), "0", show, { "aria-label": "Show" })), place);
}
