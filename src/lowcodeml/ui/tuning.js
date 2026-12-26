// Automatic tuning: what to search on the left, and what the search found on the right.
import { checkbox, checks, field, fold, h, input, num, pct, plural, select, table, tell, tick } from "./core.js";
import { bars, chart, legendOf, lines, scatterPlot, swarm } from "./charts.js";
import { costOf, higher, metricName, scoreText } from "./scores.js";

const AUTO = ["auto", "Find the best model", "Tries several kinds of models and many settings, and keeps the best. A good start when you do not know which one to take."];
/** The choices for "Model", with the one that searches in front. */
export const withAuto = (options) => [AUTO, ...options];

/**
 * The limits and the ranges of a search. `kinds`: [[key, label]] for the model "auto". `boxes`: the fields of the
 * settings of one model by name, hidden while a search looks after them. `space`: its ranges, when they are not the usual ones. `read()` gives what the engine wants.
 */
export function searchForm(app, { task, model, rows, kinds, boxes = {}, names = {}, space = null, others = {}, changed = () => {} }) {
  const info = app.info.search, auto = model === "auto", spaces = info.spaces[task];
  const trials = input(auto ? info.trials.auto : info.trials.one, { type: "number", min: 2, max: info.trials.most }), minutes = input(10, { type: "number", min: 0.1, step: "any" });
  const forecast = task === "forecasting", each = input("", { type: "number", min: 1, step: "any", placeholder: "no limit" });
  const limits = [h("div", { class: "two" }, field("Trials, at most", trials), field("Minutes, at most", minutes)),
    h("small", null, forecast ? "It ends at whichever comes first. Leave the minutes empty for no time limit. No new trial starts after that time, and the one that runs is finished."
      : "It ends at whichever comes first. The model is ready when the minutes are over: a trial that still runs is stopped. Only the first trial and the last training on all rows are always finished. Leave the minutes empty for no time limit."),
    !forecast && fold("A limit for each trial", field("Seconds for one trial, at most", each, "All folds of a trial together. Slower trials are stopped, and the search looks elsewhere."))];
  const number = (box, words) => {
    const value = Number(box.value);
    if (box.value.trim() === "" || Number.isNaN(value)) throw Object.assign(new Error(`${words}: "${box.value}" is not a number.`), { control: box });
    return value;
  };
  const limit = () => ({ trials: number(trials, "Trials"), ...(minutes.value.trim() ? { minutes: number(minutes, "Minutes") } : {}), ...(each.value.trim() ? { trial_seconds: number(each, "Seconds for one trial") } : {}) });
  if (auto) {
    const known = kinds.filter(([key]) => !["baseline", "stack", "custom_network", "average", "pretrained"].includes(key)), usual = info.auto[task].filter((key) => rows <= (info.auto_rows[key] ?? Infinity) && (key !== "xgboost" || info.xgboost));
    const mix = checks("Kinds of models to try", known, usual, "All start with their usual settings. The weaker half drops out after each stage, so most of the time goes to the ones that suit your data."), stack = checkbox(false);
    mix.addEventListener("change", changed);
    return {
      node: h("div", { class: "form" }, limits, fold("Kinds of models", mix), tick(task === "forecasting" ? "Also try the average of the best ones" : "Also try the best ones together (a stack). This needs much of the time", stack)),
      read() {
        if (!mix.chosen.length) throw new Error("Choose at least one kind of model to try.");
        return { ...limit(), models: mix.chosen, ...(stack.checked ? { stack: true } : {}) };
      },
    };
  }
  const line = ([name, place]) => {
    const on = checkbox(true), list = Array.isArray(place), words = names[name] ?? name;
    const low = input(list ? place.join(", ") : place.from, { "aria-label": list ? `${words}: values to try` : `${words}: from` }), high = list ? null : input(place.to, { "aria-label": `${words}: to` });
    const show = () => {
      for (const box of [low, high]) if (box) box.disabled = !on.checked;
      if (boxes[name]) boxes[name].hidden = on.checked;
    };
    on.addEventListener("change", show);
    show();
    return { name, words, on, low, high, node: h("div", { class: "search-range" }, tick(words, on), h("span", { class: "row" }, low, high && "to", high)) };
  };
  const lines_ = Object.entries(space ?? spaces[model] ?? {}).map(line), spot = h("div", { class: "form" }, lines_.map((l) => l.node));
  // Every other setting can be searched too. Each one more needs more trials, so none of them is there from the start.
  const left = Object.keys(others), which = select([["", "Choose a setting"], ...left.map((name) => [name, names[name] ?? name])], "", () => {
    const name = which.value;
    if (!name) return;
    const made = line([name, others[name]]);
    lines_.push(made);
    spot.append(made.node);
    which.querySelector(`option[value="${CSS.escape(name)}"]`).remove();
    which.value = "";
    made.low.focus();
    tell(`${made.words} is searched too.`);
    changed();
  });
  const value = (text) => (text.trim() !== "" && !Number.isNaN(Number(text)) ? Number(text) : text.trim());
  return {
    node: h("div", { class: "form" }, limits, fold("Where to look", h("small", null, "The usual ranges are filled in. A setting without a tick keeps its value from below."), spot, left.length > 0 && field("Search another setting", which, "Each further setting needs more trials. With many trials the best one is partly luck, so check it on the test rows."))),
    names: () => lines_.filter((l) => l.on.checked).map((l) => l.name),
    show: () => lines_.forEach((l) => l.on.dispatchEvent(new Event("change"))),
    read() {
      const space = {};
      for (const l of lines_) if (l.on.checked) space[l.name] = l.high ? { from: number(l.low, `${l.words}, from`), to: number(l.high, `${l.words}, to`) } : l.low.value.split(",").map(value).filter((v) => v !== "");
      return { ...limit(), space };
    },
  };
}

// ---- what a search found

const words = (v) => (v === true ? "yes" : v === false ? "no" : typeof v === "number" ? num(v, 4) : String(v));
const settingsOf = (t) => ({ ...t.params, ...Object.fromEntries(Object.entries(t.prep ?? {}).map(([k, v]) => [k === "target.scale" ? k : `prep.${k}`, v])) });

/** `label(model)` and `setting(name)` give the names in plain words. */
export function searchResult(run, keep, { label, setting }) {
  const { tuning } = run, own = run.spec.metrics?.[run.metric], name = metricName(run.metric), up = higher(run.metric, own);
  const rows = run.trials.map((t) => ({ ...t, all: settingsOf(t) })), done = rows.filter((t) => t.mean != null), cost = (t) => costOf(run.metric, t, own);
  const best = done.find((t) => t.trial === run.best_trial), several = tuning.auto, better = run.metric === "bias" ? "Closer to 0" : up ? "Higher" : "Lower";
  const said = (t, keys) => keys.map((k) => `${setting(k)}: ${words(t.all[k])}`).join("\n");
  const tried = (model) => Object.keys(tuning.space[model] ?? {}), tipOf = (t) => `Trial ${t.trial}${several ? `, ${label(t.model)}` : ""}\n${name} ${num(t.mean)} ± ${num(t.sd)}\n${said(t, tried(t.model))}`;
  const parts = [];

  const top = [];
  for (const t of done) top.push({ x: t.trial, y: !top.length || cost(t) < cost(top.at(-1).of) ? t.mean : top.at(-1).y, of: !top.length || cost(t) < cost(top.at(-1).of) ? t : top.at(-1).of });
  if (done.length > 2) {
    const title = "How the search went", series = [{ name: "Best so far", tone: "--c2", points: top }, { name: "A trial", tone: "--c1", loose: true, points: done.map((t) => ({ x: t.trial, y: t.mean, said: tipOf(t).split("\n").slice(1).join("\n").replace(`${name} `, "") })) }];
    parts.push([title, chart({ title, keep: keep(title, tuning.said), legend: legendOf(series.map((one) => [one.name, one.tone])), svg: lines(title, series, { x: "Trial", y: name, head: (i) => `Trial ${i}${several ? `, ${label(done.find((t) => t.trial === i).model)}` : ""}` }),
      data: { columns: [{ key: "trial", label: "Trial", num: true }, several && { key: "model", label: "Model" }, { key: "mean", label: name, num: true }, { key: "sd", label: "±", num: true }].filter(Boolean), rows: done.map((t) => ({ trial: t.trial, model: t.model && label(t.model), mean: t.mean, sd: t.sd })) },
      note: `${better} is better. When the line has long been flat, more trials would hardly help.` })]);
  }
  if (several) {
    const title = "Score by kind of model", lanes = [...tuning.kinds.map((k) => k.model), ...["stack", "average"].filter((m) => done.some((t) => t.model === m))].map((m) => ({ label: label(m), points: done.filter((t) => t.model === m).map((t) => ({ x: t.mean, tone: t === best ? "--c2" : "--c1", tip: tipOf(t) })) })).filter((l) => l.points.length);
    const left = tuning.kinds.filter((k) => k.left_after != null);
    if (lanes.length) parts.push([title, chart({ title, keep: keep(title, "Every trial on the same folds."), legend: legendOf([["A trial", "--c1"], ["The best trial", "--c2"]]), svg: swarm(title, lanes, name, { zero: false }), data: { columns: [{ key: "model", label: "Model" }, { key: "trials", label: "Trials", num: true }, { key: "best", label: `Best ${name}`, num: true }], rows: lanes.map((l) => { const mine = done.filter((t) => label(t.model) === l.label).sort((a, b) => cost(a) - cost(b)); return { model: l.label, trials: mine.length, best: mine[0].mean }; }) },
      note: `${better} is better.${left.length ? ` Dropped on the way, because others did better: ${left.map((k) => `${label(k.model)} after ${plural(k.left_after, "trial")}`).join(", ")}.` : ""}` })]);
  }
  if (tuning.weights.length) {
    const title = "Which settings mattered";
    parts.push([title, chart({ title, keep: keep(title, `Settings of ${label(run.model)}.`), legend: null, svg: bars(title, tuning.weights.map((w) => ({ label: setting(w.setting), value: w.share, tip: pct(w.share, 0) })), { format: (v) => pct(v, 0) }), data: { columns: [{ key: "setting", label: "Setting" }, { key: "share", label: "Share", num: true, render: (w) => pct(w.share) }], rows: tuning.weights.map((w) => ({ ...w, setting: setting(w.setting) })) },
      note: "How much a setting separates the good trials from the others. It is an estimate from few trials: trust the order more than the numbers." })]);
  }
  const mine = done.filter((t) => !several || t.model === run.model), numbers = tried(run.model).filter((k) => new Set(mine.map((t) => String(t.all[k]))).size > 1);
  if (mine.length > 2 && numbers.length) {
    const spot = h("div"), ranked = [...tuning.weights.map((w) => w.setting).filter((k) => numbers.includes(k)), ...numbers.filter((k) => !tuning.weights.some((w) => w.setting === k))];
    const show = (k) => {
      const title = `Score by ${setting(k).toLowerCase()}`, counted = mine.every((t) => typeof t.all[k] === "number"), legend = legendOf([["A trial", "--c1"], ["The best trial", "--c2"]]), tone = (t) => (t === best ? "--c2" : "--c1");
      const place = tuning.space[run.model][k], wide = counted && !Array.isArray(place) && place.from > 0 && place.to / place.from >= 20;
      const svg = counted ? scatterPlot(title, [...mine].sort((a) => (a === best ? 1 : -1)).map((t) => ({ x: t.all[k], y: t.mean, tone: tone(t), tip: tipOf(t) })), { x: setting(k), y: name }, { logX: wide })
        : swarm(title, [...new Set(mine.map((t) => words(t.all[k])))].map((v) => ({ label: v, points: mine.filter((t) => words(t.all[k]) === v).map((t) => ({ x: t.mean, tone: tone(t), tip: tipOf(t) })) })), name, { zero: false });
      spot.replaceChildren(chart({ title, keep: keep(title, `Trials of ${label(run.model)}.`), legend, svg, data: { columns: [{ key: "trial", label: "Trial", num: true }, { key: "value", label: setting(k) }, { key: "mean", label: name, num: true }], rows: mine.map((t) => ({ trial: t.trial, value: words(t.all[k]), mean: t.mean })) },
        note: `${better} is better. The other settings changed too, so look for a pattern, not for single dots.${counted && best && !Array.isArray(place) && atEdge(best.all[k], place) ? ` The best value lies at the edge of what was tried (${words(place.from)} to ${words(place.to)}). Try a wider range.` : ""}` }));
    };
    const pick = select(ranked.map((k) => [k, setting(k)]), ranked[0], show, { "aria-label": "Setting", style: { width: "auto" } });
    show(ranked[0]);
    parts.push([h("span", { class: "row" }, "Score by setting", pick), spot]);
  }

  const usual = run.trials.length > 1 ? tuning.kinds.length : 0, stopped = rows.filter((t) => t.first_fold != null).length, slow = rows.filter((t) => t.slow).length, failed = rows.filter((t) => t.problem && !t.slow).length;
  const order = [...done].sort((a, b) => cost(a) - cost(b)).concat(rows.filter((t) => t.mean == null)), one = several ? null : tried(run.model);
  return h("div", { class: "form" },
    h("p", null, tuning.said),
    h("div", { class: "pair" }, parts.map(([title, node]) => h("div", { class: "form" }, h("h3", null, title), node))),
    fold(`All ${rows.length} trials, best first`,
      stopped > 0 && h("small", null, `${plural(stopped, "trial")} stopped after the first fold, because it was worse than any fold of the best one. The table shows the score on that fold.`),
      slow > 0 && h("small", null, `${plural(slow, "trial")} took longer than ${num(tuning.asked.trial_seconds)} seconds and ${slow === 1 ? "was" : "were"} stopped.`),
      failed > 0 && h("small", null, `${plural(failed, "trial")} could not be trained.`),
      table([{ key: "trial", label: "#", num: true, sort: true }, several && { key: "model", label: "Model", render: (t) => label(t.model) },
        ...(one ?? []).map((k) => ({ key: k, label: setting(k), num: true, render: (t) => words(t.all[k]) })),
        several && { key: "settings", label: "Settings", wrap: true, render: (t) => (t.trial <= usual ? "the usual ones" : tried(t.model).map((k) => `${setting(k).toLowerCase()} ${words(t.all[k])}`).join(", ") || (["stack", "average"].includes(t.model) ? t.params.models.map(label).join(" + ") : "")) },
        { key: "mean", label: name, num: true, render: (t) => (t.mean != null ? scoreText(run.metric, t.mean) : t.slow ? "too slow" : t.problem ? h("span", { class: "bad", title: t.problem }, "failed") : `stopped at ${num(t.first_fold)}`) },
        { key: "sd", label: "±", num: true, render: (t) => (t.sd == null ? "" : num(t.sd)) }, { key: "seconds", label: "Seconds", num: true, render: (t) => num(t.seconds, 1) }].filter(Boolean), order, { label: "All trials", picked: (t) => t.trial === run.best_trial })));
}

/** Within 3% of one end of the range, counted in the steps the search takes. */
function atEdge(value, { from, to }) {
  const flat = from > 0 && to / from >= 20 ? Math.log : (v) => v, at = (flat(value) - flat(from)) / (flat(to) - flat(from));
  return at < 0.03 || at > 0.97;
}
