// How models fill the blanks of a table: a suggestion per column with its reason, other ways, and the effect.
// The table keeps its blanks. What is chosen here are settings of the preparation, learned from training rows.
import { button, closer, dialog, field, form, h, list, notice, num, pct, picks, plural, problem, select, table, toast } from "./core.js";
import { bars, chart, histogram, legendOf } from "./charts.js";
import { brief, columnPicker } from "./columns.js";

const WAYS = {
  estimate: ["Estimated from the other columns", "Each blank gets its own likely value, worked out from the columns that go with it."],
  mean: ["The average", "Fits numbers that spread evenly around their middle."],
  median: ["The middle value", "The median. A few extreme numbers cannot pull it away."],
  common: ["The most common value", "Fits yes/no and columns with few values. The model can no longer tell that a label was blank."],
  own: ["Kept as an answer of their own", 'Blank labels stay apart as "missing". Nothing is made up, and a model can learn from the fact that something is blank.'],
  zero: ["Zero", "Only when a blank means none."],
};
const WHY = {
  estimate: "Known values were hidden and guessed. The estimate missed by at least 10% less than the average did.",
  even: "The other columns do not say enough to estimate from, and these numbers spread evenly.",
  skewed: "The other columns do not say enough to estimate from, and a long tail pulls the average away.",
  "yes/no": "These columns have two values, so the most common one is a real answer, and an average is not.",
  "mostly blank": "More than half is blank, which is too much to estimate. If a blank means that nothing happened, change this to zero. Otherwise consider not using these columns.",
  few: "There are too few known values to compare ways.",
  label: "A label cannot be averaged, and a guess would hide that it was blank.",
  own: "You chose this.",
};
const forNumbers = ["estimate", "mean", "median", "common", "zero"], forLabels = ["own", "common"];

export function fillDialog(app, name, start = []) {
  const info = app.view.tables[name], box = h("div", { class: "form" });
  const { box: frame, close } = dialog(`Blanks in ${name}, for models`, box, [closer("Cancel")]);
  frame.classList.add("large");
  let found, stop;
  frame.addEventListener("close", () => stop?.());
  const own = structuredClone(info.prep.columns ?? {});
  const setting = (c) => (c.kind === "text" ? "label_missing" : "numeric_missing");
  /** What the person chose for a column, if it is something else than the suggestion. */
  const chosen = (c) => own[c.column]?.[setting(c)];
  const way = (c) => (["auto", undefined].includes(chosen(c)) ? c.method : chosen(c));
  const set = (c, method) => {
    const settings = (own[c.column] ??= {});
    if (method === c.method) delete settings[setting(c)];
    else settings[setting(c)] = method;
    if (!Object.keys(settings).length) delete own[c.column];
  };

  async function load() {
    const said = h("p", { role: "status" }, "Trying ways to fill the blanks…");
    box.replaceChildren(said);
    try {
      found = await app.run("suggest_fills", { table: name }, `Blanks in ${name}`, { always: true, say: (text, cancel) => (stop = text ? cancel : null) });
      if (found) home();
      else said.textContent = "Stopped before the end.";
    } catch (error) {
      box.replaceChildren(problem(error));
    }
  }

  function home() {
    const { columns, rows, note } = found;
    if (!columns.length) return box.replaceChildren(h("p", null, "No input column has blanks. Ids, the column to predict and columns you do not use are never filled."));
    const groups = new Map();
    for (const c of columns) {
      const mine = way(c) !== c.method, key = `${way(c)} ${mine ? "own" : c.reason}`;
      groups.set(key, [...(groups.get(key) ?? []), c]);
    }
    const order = Object.keys(WAYS), sorted = [...groups].sort(([a], [b]) => order.indexOf(a.split(" ")[0]) - order.indexOf(b.split(" ")[0]));
    const parts = sorted.map(([key, members]) => {
      const method = key.split(" ")[0], why = key.slice(method.length + 1), names = members.map((c) => c.column), title = `${(WAYS[method] ?? ["Left missing"])[0]}${why === "mostly blank" ? ", mostly blank" : ""}`;
      const tried = members.some((c) => c.miss.mean != null);
      return h("section", { "aria-label": `${title}: ${brief(names)}` }, h("header", null, h("h4", null, `${title}: ${plural(names.length, "column")}`), button("Change…", () => change(members), "", { "aria-label": `Change how ${brief(names)} ${names.length > 1 ? "are" : "is"} filled` })),
        h("p", null, brief(names)), h("small", null, WHY[why]),
        h("details", null, h("summary", null, "Details per column"), table([{ key: "column", label: "Column", sort: true }, { key: "share", label: "Blank", num: true, sort: true, render: (c) => pct(c.share) },
          tried && { key: "mean", label: "Average misses by", num: true, render: (c) => num(c.miss.mean) }, tried && { key: "median", label: "Middle value misses by", num: true, render: (c) => num(c.miss.median) }, tried && { key: "estimate", label: "Estimate misses by", num: true, render: (c) => num(c.miss.estimate) },
          members.some((c) => c.from.length) && { key: "from", label: "Estimated from", wrap: true, render: (c) => brief(c.from) }], members, { label: `Details of ${title}` })));
    });
    const drawn = h("div", { class: "form" }), first = columns.find((c) => start.includes(c.column)) ?? [...columns].filter((c) => way(c) === "estimate").sort((a, b) => b.rows - a.rows)[0] ?? columns[0];
    const which = select(columns.map((c) => c.column), first.column, (c) => effect(columns.find((k) => k.column === c), drawn));
    box.replaceChildren(form("Use this for new models", async () => {
      const prep = { ...info.prep, numeric_missing: "auto", columns: own };
      await app.act("prep", { table: name, prep, revision: app.view.revision });
      close();
      toast(`Saved for new models of ${name}, under "Prepare for models". The table keeps its blanks.`);
      app.reload();
    }, h("p", null, "Your table keeps its blanks. Each time a model learns, it works out these values from its training rows only, and gets a mark beside every number that was blank."),
    found.repeats.length > 0 && notice("warn", `Several rows have the same ${found.repeats[0]}. These values are worked out from every ${found.repeats[0]} together. When one of its own rows knows the value, fill that in first: "Fill from the row before or after…" on the page for cleaning.`),
    h("div", { class: "blanks" }, parts),
    h("h3", null, "Before and after"), field("Column", which), drawn,
    h("small", null, `Tree models (LightGBM, XGBoost, CatBoost, random forest) can read a blank as it is, so with the suggestions they get the numbers unfilled. Tried on ${note}${rows > 20000 ? ", with a sample of 20,000" : ""}. "Misses by" is the typical error (root mean square) in the unit of the column.`)));
    effect(first, drawn);
    return undefined;
  }

  function change(members) {
    const names = members.map((c) => c.column), numbers = members.some((c) => c.kind !== "text"), ways = numbers ? forNumbers : forLabels;
    // One suggestion can hold for all; otherwise each column can go back to its own.
    const all = [["suggested", "What was suggested", "For each column its own."], ...ways.map((key) => [key, ...WAYS[key]])];
    const picked = columnPicker("Columns", names, names), choice = picks("Fill their blanks with", "way", all, way(members[0]) === members[0].method ? "suggested" : way(members[0]));
    picked.blanks(Object.fromEntries(members.map((c) => [c.column, c.share])));
    box.replaceChildren(h("p", null, button("← All columns", home, "text")), h("h3", null, `Blanks in ${brief(names)}`), form("Choose this", () => {
      for (const c of members) if (picked.chosen.includes(c.column)) set(c, choice.value === "suggested" ? c.method : choice.value);
      home();
    }, choice.node, picked));
    frame.scrollTop = 0;
  }

  let asked = 0;
  async function effect(c, place) {
    const mine = ++asked, method = way(c);
    if (method === "keep") return place.replaceChildren(h("p", null, "The blanks stay."));
    if (!place.children.length) place.replaceChildren(h("p", { role: "status" }, "Drawing…"));
    try {
      const r = await app.run("fill_effect", { table: name, column: c.column, method }, `Blanks in ${c.column}`, { always: true });
      if (!r || mine !== asked) return undefined;
      const keep = (title) => (extra) => app.keep({ from: r, title, table: name, text: `Blanks: ${WAYS[method][0].toLowerCase()}.`, scope: r.note, ...extra });
      if (r.labels) {
        const title = `${c.column} with its blanks`, rows = r.labels.map((l) => ({ label: l.label, value: l.rows + (l.label === r.filled ? r.blank : 0), tone: l.label === r.filled ? "--gold" : "--c1" }));
        if (r.others) rows.push({ label: "All other labels", value: r.others, tone: "--c-rest" });
        if (r.filled === null) rows.push({ label: "missing", value: r.blank, tone: "--gold" });
        return place.replaceChildren(chart({ title, keep: keep(title), legend: legendOf([[r.filled === null ? "Blanks" : "Label that takes the blanks", "--gold"]]), svg: bars(title, rows), data: { columns: [{ key: "label", label: c.column }, { key: "value", label: "rows", num: true }], rows }, note: `${plural(r.blank, "blank")} in ${plural(r.rows, "row")}.` }));
      }
      const title = `${c.column} with its blanks filled`, [before, after] = r.spread, less = before > 0 ? 1 - after / before : 0;
      return place.replaceChildren(chart({ title, keep: keep(title), legend: legendOf([["Known values", "--c1"], ["Blanks, filled in", "--gold"]]), svg: histogram(title, { edges: r.edges, counts: r.all, known: r.known }, c.column),
        data: { columns: [{ key: "from", num: true }, { key: "to", num: true }, { key: "known", label: "known values", num: true }, { key: "filled", label: "filled in", num: true }], rows: r.all.map((n, i) => ({ from: r.edges[i], to: r.edges[i + 1], known: r.known[i], filled: n - r.known[i] })) } }),
        list([r.value == null ? `${plural(r.blank, "blank")} would get values from ${num(r.low)} to ${num(r.high)}, estimated from ${brief(r.from)}.` : `${plural(r.blank, "blank")} would all become ${num(r.value)}.`,
          less > 0.02 && `The numbers look ${pct(less, 0)} less spread out than they are, because filled values lie close to the middle. The mark beside them lets the model see which ones were filled.`].filter(Boolean)));
    } catch (error) {
      if (mine === asked) place.replaceChildren(problem(error));
      return undefined;
    }
  }
  load();
}
