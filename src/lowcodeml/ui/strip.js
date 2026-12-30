// The row strip: which rows are used for what, drawn once at the top of every page, and the one next step.
import { h, num, openPanel, plural } from "./core.js";
import { brief } from "./columns.js";
import { icon } from "./icons.js";
import { cleanFirst } from "./pages-clean.js";
import { beatsSimple, bestOf, tooBold } from "./pages-model.js";
import { guessed, scoreWords } from "./scores.js";

/**
 * The first thing that still has to happen, as [text, address, more], or null. `shown` is the table on the page.
 * more.table: the table it is about; more.does: which button does it on the Model page; more.said: a verdict that is
 * no step and stands before it.
 */
export function nextStep(app, shown) {
  const { view } = app;
  const names = Object.keys(view.tables);
  if (!names.length) return ["Add data", app.address("data")];
  if (view.task === "analysis") return null;
  const table = view.split?.table ?? [shown, ...names].find((t) => Object.values(view.tables[t]?.roles ?? {}).includes("target"));
  if (!table) return ["Choose what to predict", app.address("data", { table: shown ?? names[0], choose: "target" })];
  if (view.task === "forecasting" && !Object.values(view.tables[table]?.roles ?? {}).includes("time")) return ["Choose the date column", app.address("data", { table, choose: "inputs" }), { table }];
  if (view.task === "survival" && !Object.values(view.tables[table]?.roles ?? {}).includes("event")) return ["Choose the column that says if it happened", app.address("data", { table, choose: "target" }), { table }];
  const step = (words, does, run, said, calmer) => [words, app.address("model", { run, ...(calmer ? { reuse: 1, calmer: 1 } : {}) }), { table, does, run, said, calmer }];
  if (!view.split || view.split.stale) return cleanFirst(app, table) ?? step("Set test rows aside", "split");
  const runs = view.runs.filter((r) => r.split === view.split.id && r.model !== "baseline");
  if (!runs.length) return step("Train a model", "train");
  if (view.models.some((m) => m.production)) return null;
  // A model that may have seen the answer is no candidate. Its scores say nothing until somebody has answered.
  const doubted = (r) => (r.suspects ?? []).length > 0, sound = runs.filter((r) => !doubted(r)), latest = runs.at(-1);
  const ask = (r) => {
    const open = r.suspects.filter((s) => !s.out).map((s) => s.column);
    return open.length ? step(`Say whether you know ${brief(open)} before the outcome`, "answer", r.id) : step(`Train again without ${brief(r.suspects.map((s) => s.column))}`, "train");
  };
  const waiting = runs.find((r) => view.models.some((m) => m.versions.some((v) => v.run === r.id && !v.test)));
  if (doubted(latest) || !sound.length) return ask(doubted(latest) ? latest : runs.findLast(doubted));
  if (waiting && doubted(waiting)) return ask(waiting);
  // Opening the test rows for a model that is no use would only spend them.
  if (!view.models.length && !sound.some(beatsSimple)) {
    // The best of them, not the latest: a worse one after it would lead away from the way out.
    const bolds = sound.filter((r) => tooBold(r) && Object.keys(r.calmer).length), bold = bolds.length && bestOf(bolds), same = sound.every((r) => r.metric === latest.metric);
    const said = `No model beats ${{ forecasting: "the simple guess", survival: "one curve for all rows" }[view.task] ?? (same ? guessed(latest.simple_guess?.[latest.metric]) : "a simple guess")}${same ? ` by ${scoreWords(latest.metric)}` : ""} yet.`;
    return bold ? step(`Correct the chances of run ${bold.id}`, "train", bold.id, said, true) : step("Try another model", "train", null, said);
  }
  const { run: best, why } = bestRun(app), test = view.split.rows.test > 0, opened = view.split.evaluations;
  if (waiting && test) return step(`Score the test rows with run ${waiting.id} before you promote it`, "test", waiting.id);
  if (view.models.length) return ["Promote a version", app.address("deploy", { tab: "versions" }), { table }];
  if (runs.length === 1) return step("Train a second model to compare", "train");
  // Looks are counted per file, so they can come from runs on an earlier split.
  if (test && !opened.length) return step(`Score the test rows once with run ${best.id}`, "test", best.id, why);
  const scored = opened.findLast((e) => e.scores && sound.some((r) => r.id === e.run));
  return step(`Register run ${scored?.run ?? best.id}`, "register", scored?.run ?? best.id, scored ? `Run ${scored.run} was scored on the test rows.` : why);
}
/** The run to go on with and why, in words. A run that may know the answer comes last, whatever its score. */
export function bestRun(app) {
  const { split, runs: all } = app.view, any = all.filter((r) => r.model !== "baseline" && r.summary?.[r.metric]), seen = any.filter((r) => !r.about?.hidden), here = seen.length ? seen : any, same = here.filter((r) => r.split === split?.id), of = same.length ? same : here;
  const sound = of.filter((r) => !r.suspects?.length), among = sound.length ? sound : of;
  if (!among.length) return null;
  const run = bestOf(among), one = `Run ${run.id} is the ${among.length === 1 ? "only one" : "best"}`, by = among.length === 1 ? "" : ` of ${among.length} by ${scoreWords(among.at(-1).metric)}`;
  return { run, why: `${one}${by}.` };
}
/** Whether scoring this run on the test rows is what should happen next. Only then is its button filled. */
export const testRowsNext = (app, run) => nextStep(app)?.[2]?.does === "test" && !run.suspects?.length && beatsSimple(run);

/** On the Model page the step can be a button that is already on the screen. A link to the same page would do nothing. */
function go(event, { does, run, calmer } = {}, query = {}) {
  const shown = document.querySelector("[data-run]")?.dataset.run;
  if (calmer) openPanel();
  if ((run && shown !== run) || (calmer && !query.calmer)) return; // the page has to be drawn with other settings first
  const button = document.querySelector(["train", "split"].includes(does) ? ".panel form .go > .main" : `[data-does="${does}"]`);
  if (!button) return;
  event.preventDefault();
  if (button.closest(".panel")) document.querySelector(".split.shut > .pane-open")?.click();
  button.focus({ preventScroll: true });
  button.scrollIntoView({ behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth", block: "center" });
}

export function strip(app, table) {
  const { split } = app.view, info = app.view.tables[table];
  if (!info) return null;
  const [words, address, more] = nextStep(app, table) ?? [];
  const link = words && h("p", { class: "next" }, more?.said && more.table === table && `${more.said} `, more?.table && more.table !== table ? `Next, for ${more.table}: ` : "Next: ", h("a", { href: address, onclick: (e) => app.page === "model" && go(e, more, app.query) }, words));
  if (split?.table !== table) return link && h("div", { class: "strip alone" }, link); // no rows are set aside here, so there is nothing to draw
  const bar = (left, right, ...parts) => h("div", { class: "strip" }, h("div", { class: "strip-words" }, h("p", { class: "learn" }, left), right && h("p", null, right), link), h("div", { class: "strip-bar", "aria-hidden": "true" }, parts));
  const { folds, test, dev } = split.rows, looks = split.evaluations;
  const by = [...new Set(looks.map((e) => e.run))].join(" and ");
  const locked = !test ? "no test rows set aside" : looks.length ? `${num(test)} test rows, opened ${looks.length === 1 ? "once" : `${looks.length} times`}, by run ${by}` : `${num(test)} test rows, locked`;
  const early = ["time", "horizon"].includes(split.settings.strategy), word = split.settings.strategy === "horizon" ? "window" : "fold"; // these never validate their earliest block
  const parts = folds.map((n, i) => h("span", { class: "fold", style: { flex: String(n) } }, (folds.length < 8 || (early && !i)) && h("span", null, early && !i ? "history" : String(early ? i : i + 1))));
  const left = split.stale ? h("span", { class: "warn" }, "This split is out of date: the table changed after it was made") : `${plural(dev, "row")} to learn from, in ${plural(folds.length - (early ? 1 : 0), word)}${split.excluded ? `, ${num(split.excluded)} without a target left out` : ""}`;
  return bar(left, locked, parts, test > 0 && h("span", { class: `test ${looks.length ? "open" : ""}`, style: { flex: String(test) } }, icon("lock", 15), h("span", null, "Test")));
}
