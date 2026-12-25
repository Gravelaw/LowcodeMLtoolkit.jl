// The row strip: which rows are used for what, drawn once at the top of every page, and the one next step.
import { h, num, plural } from "./core.js";
import { icon } from "./icons.js";
import { beatsSimple } from "./pages-model.js";

/** The first thing that still has to happen, as [text, address], or null. `shown` is the table on the page. */
export function nextStep(app, shown) {
  const { view } = app;
  const names = Object.keys(view.tables);
  if (!names.length) return ["Add data", app.address("data")];
  if (view.task === "analysis") return null;
  const table = view.split?.table ?? [shown, ...names].find((t) => Object.values(view.tables[t]?.roles ?? {}).includes("target"));
  if (!table) return ["Choose what to predict", app.address("data", { table: shown ?? names[0], choose: "target" })];
  if (view.task === "forecasting" && !Object.values(view.tables[table]?.roles ?? {}).includes("time")) return ["Choose the date column", app.address("data", { table, choose: "inputs" })];
  if (!view.split || view.split.stale) return ["Set test rows aside", app.address("model")];
  const runs = view.runs.filter((r) => r.split === view.split.id && r.model !== "baseline");
  if (!runs.length) return ["Train a model", app.address("model")];
  if (view.models.some((m) => m.production)) return null;
  // Opening the test rows for a model that is no use would only spend them.
  if (!view.models.length && !runs.some(beatsSimple)) return ["No model beats a simple guess yet. Try another model or other columns", app.address("model")];
  const waiting = runs.find((r) => view.models.some((m) => m.versions.some((v) => v.run === r.id && !v.test)));
  if (waiting && view.split.rows.test) return [`Score the test rows with run ${waiting.id} before you promote it`, app.address("model", { run: waiting.id })];
  if (view.models.length) return ["Promote a version", app.address("deploy")];
  if (runs.length === 1) return ["Train a second model to compare", app.address("model")];
  const scored = view.split.evaluations.find((e) => e.scores && runs.some((r) => r.id === e.run));
  if (!scored && view.split.rows.test) return ["Score the test rows once", app.address("model")];
  return ["Register the model", app.address("model", { run: scored?.run })];
}

export function strip(app, table) {
  const { split } = app.view, info = app.view.tables[table];
  if (!info) return null;
  const next = nextStep(app, table);
  const link = next && h("p", { class: "next" }, "Next: ", h("a", { href: next[1] }, next[0]));
  const bar = (left, right, ...parts) => h("div", { class: "strip" }, h("div", { class: "strip-words" }, h("p", { class: "learn" }, left), right && h("p", null, right), link), h("div", { class: "strip-bar", "aria-hidden": "true" }, parts));
  if (split?.table !== table) return bar(`${plural(info.rows, "row")} in ${table}${app.view.task !== "analysis" && !split ? ", none set aside" : ""}`, null, h("span", { class: "fold" }));
  const { folds, test, dev } = split.rows, looks = split.evaluations;
  const by = [...new Set(looks.map((e) => e.run))].join(" and ");
  const locked = !test ? "no test rows set aside" : looks.length ? `${num(test)} test rows, opened ${looks.length === 1 ? "once" : `${looks.length} times`}, by run ${by}` : `${num(test)} test rows, locked`;
  const early = ["time", "horizon"].includes(split.settings.strategy), word = split.settings.strategy === "horizon" ? "window" : "fold"; // these never validate their earliest block
  // A narrow part shows its number only, a very narrow one nothing.
  const part = (kind, size, words, brief, ...before) => h("span", { class: kind, title: words, style: { flex: String(size) } }, before, h("span", { class: "full" }, words), h("span", { class: "brief" }, brief));
  const parts = folds.map((n, i) => part("fold", n, early && !i ? "history" : `${word} ${early ? i : i + 1}`, early && !i ? "" : String(early ? i : i + 1)));
  const left = split.stale ? h("span", { class: "warn" }, "This split is out of date: the table changed after it was made") : `${plural(dev, "row")} to learn from${split.excluded ? `, ${num(split.excluded)} without a target left out` : ""}`;
  return bar(left, locked, parts, test > 0 && part(`test ${looks.length ? "open" : ""}`, test, looks.length ? "Test rows, opened" : "Test rows, locked", "", icon("lock", 15)));
}
