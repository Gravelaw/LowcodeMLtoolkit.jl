// Automatic tuning: what to search on the left, and what the search found on the right.
import { button, checkbox, checks, closer, copyTable, dialog, field, fold, form, get, h, input, num, pct, plural, save, select, table, tell, tick } from "./core.js";
import { bars, chart, legendOf, lines, scatterPlot, swarm } from "./charts.js";
import { csv } from "./chart-file.js";
import { GOAL, costOf, higher, metricName, scoreText } from "./scores.js";
import { savedDialog, stampOf, stampWords } from "./saved.js";

const AUTO = ["auto", "Find the best model", "Tries several kinds of models and many settings, and keeps the best. A good start when you do not know which one to take."];
/** The choices for "Model", with the one that searches in front. */
export const withAuto = (options) => [AUTO, ...options];

/** Put settings by name into their boxes, as if somebody had typed them. */
export function fill(boxes, params) {
  for (const [name, value] of Object.entries(params)) {
    if (!boxes[name]) continue;
    boxes[name].value = String(value);
    boxes[name].dispatchEvent(new Event("change", { bubbles: true }));
  }
}

/**
 * The limits and the ranges of a search. `kinds`: [[key, label]] for the model "auto". `boxes`: the fields of the
 * settings of one model by name, hidden while a search looks after them. `space`: its ranges, when they are not the usual ones. `others`: more settings
 * that can be added to them. `more`: the search goes on
 * from an earlier one, so the limits are about what comes on top. `read()` gives what the engine wants.
 * `saved` offers values that are kept for all projects: `params()` are the settings that stay, `apply(params)` sets them.
 */
export function searchForm(app, { task, model, rows, kinds, boxes = {}, names = {}, space = null, others = {}, more = false, rest = false, changed = () => {}, saved = null }) {
  const info = app.info.search, auto = model === "auto", spaces = app.view.spaces ?? info.spaces[task]; // the places follow the table
  const trials = input(rest ? "" : more ? info.trials.more : auto ? info.trials.auto : info.trials.one, { type: "number", min: more ? 1 : 2, max: info.trials.most, ...(rest ? { placeholder: "what was left" } : {}) }), minutes = input(more ? "" : 10, { type: "number", min: 0.1, step: "any" });
  const forecast = task === "forecasting", together = select([["", "No"], ...[3, 5, 10].map((n) => [n, `The best ${n} trials`])], ""), fast = select([["score", "The best score"], ["fast", "The fastest one that is about as good"]], "score"), single = !auto && !forecast && !more && !["stack", "custom_network", "baseline"].includes(model), each = input("", { type: "number", min: 1, step: "any", placeholder: "no limit" }), idle = input("", { type: "number", min: info.trials.without, max: info.trials.most, placeholder: "no limit" });
  // Runs of the same kind of model, the newest first. They can be about other tables of this project.
  const earlier = more ? [] : app.view.runs.filter((r) => r.model !== "baseline" && (auto || r.model === model)).toReversed().slice(0, 50), begin = select([["", "No other run"], ...earlier.map((r) => [r.id, `Run ${r.id}, ${r.label}`])], "");
  const limits = [h("div", { class: "two" }, field(more ? "More trials" : "Trials, at most", trials), field(more ? "More minutes, at most" : "Minutes, at most", minutes)),
    h("small", null, forecast ? "It ends at whichever comes first. Leave the minutes empty for no time limit. No new trial starts after that time, and the one that runs is finished."
      : "It ends at whichever comes first. The model is ready when the minutes are over: a trial that still runs is stopped. Only the first trial and the last training on all rows are always finished. Leave the minutes empty for no time limit."),
    fold("More limits", field("End after this many trials without a better one", idle, "30 is a good start. It saves time when the search has found its place, and can miss a late find."),
      earlier.length > 0 && field("After the usual settings, try the best of", begin, "Its five best settings are tried first. The run can be about another table."),
      !forecast && !more && field("Take", fast, "About as good: within one standard error of the best score over the folds, and in less than half the time. Needs 3 folds."),
      single && field("Also try the best trials together", together, "Each gets a learned share. The mix is kept only when it scores better. It takes longer to train, to answer and to explain."),
      !forecast && !more && field("Seconds for one trial, at most", each, "All folds of a trial together. Slower trials are stopped, and the search looks elsewhere."))];
  const number = (box, words) => {
    const value = Number(box.value);
    if (box.value.trim() === "" || Number.isNaN(value)) throw Object.assign(new Error(`${words}: "${box.value}" is not a number.`), { control: box });
    return value;
  };
  const limit = () => ({ ...(rest && !trials.value.trim() ? {} : { trials: number(trials, "Trials") }), ...(minutes.value.trim() ? { minutes: number(minutes, "Minutes") } : {}), ...(each.value.trim() ? { trial_seconds: number(each, "Seconds for one trial") } : {}), ...(idle.value.trim() ? { no_better: number(idle, "Trials without a better one") } : {}), ...(begin.value ? { start_from: begin.value } : {}), ...(fast.value === "fast" ? { prefer: "fast" } : {}), ...(together.value ? { together: Number(together.value) } : {}) });
  // Values of another project. What this form has no place for, such as preparations to try, is kept and named.
  let from = null, started = "", beside = {};
  const came = h("div", { role: "status" }), stays = (now) => now.fixed ?? saved.params?.() ?? {}, plainly = (read) => JSON.stringify([read(), stays(read())]);
  const whole = (read) => {
    const now = read();
    return Object.keys(beside).length ? { ...now, space: { ...now.space, ...beside } } : now;
  };
  const marked = (read) => {
    const now = whole(read);
    return { ...now, ...(from ? { saved: { ...from, ...(plainly(read) === started ? {} : { changed: true }) } } : {}) };
  };
  const limitsOf = (search) => {
    const first = search.start_from?.run ?? search.start_from ?? "";
    begin.value = earlier.some((r) => r.id === first) ? first : "";
    trials.value = search.trials ?? trials.value;
    minutes.value = search.minutes ?? "";
    each.value = search.trial_seconds ?? "";
    idle.value = search.no_better ?? "";
    fast.value = search.prefer ?? "score";
    if (search.together && ![3, 5, 10].includes(search.together)) together.append(h("option", { value: search.together }, `The best ${search.together} trials`));
    together.value = single ? search.together ?? "" : "";
  };
  const offer = (read, take) => saved && h("div", { class: "form" }, h("div", { class: "row" }, button("Saved…", () => savedDialog(app, "search", {
    keep: { given: () => {
      const { fixed, ...search } = whole(read), stay = Object.entries(stays({ fixed })).filter(([k]) => !(k in (search.space ?? {})));
      return { model, search, params: Object.fromEntries(stay) };
    } },
    fits: (one) => (one.model !== model ? `These values are for ${one.model === "auto" ? "Find the best model" : app.info.models[one.model]?.label ?? app.info.forecasters[one.model]?.label ?? one.model}.` : one.task !== task ? `These values are for ${one.task}.` : null),
    use: (one) => {
      limitsOf(one.search);
      saved.apply?.(one.params);
      beside = take(one.search, one.params);
      from = stampOf(one);
      started = plainly(read);
      const extra = Object.entries(beside).map(([k, v]) => `${names[k] ?? k} (${Array.isArray(v) ? v.join(", ") : `${v.from} to ${v.to}`})`);
      came.replaceChildren(h("small", null, `From ${stampWords(from)}.${extra.length ? ` It also tries ${extra.join("; ")}.` : ""}`));
      changed();
    },
  }), "", { title: "Values to try that you keep for all projects" })), came);
  if (auto && more) return { node: h("div", { class: "form" }, limits), read: limit };
  if (auto) {
    const all = task === "forecasting" ? app.info.forecasters : app.info.models;
    const known = kinds.filter(([key]) => !["baseline", "stack", "custom_network", "average", "pretrained"].includes(key) && !all[key].missing), usual = info.auto[task].filter((key) => rows <= (info.auto_rows[key] ?? Infinity));
    const mix = checks("Kinds of models to try", known, usual, "All start with their usual settings. The weaker half drops out after each stage, so most of the time goes to the ones that suit your data."), stack = checkbox(false);
    const each = Object.fromEntries(known.filter(([key]) => Object.keys(spaces[key] ?? {}).length).map(([key, label]) => [key, kindForm(label.split(" (")[0], spaces[key], { ...all[key].params, ...all[key].also?.[task] }, names, number)]));
    const aim = aims(all, task, () => mix.chosen), card = checkbox(false), onCard = h("div", { hidden: true }, tick("Use the graphics card for XGBoost", card), rows < info.card_rows && h("small", null, `With fewer than ${num(info.card_rows)} rows the processor is faster, so it is used anyway.`));
    let found = null;
    const show = () => {
      for (const [key, one] of Object.entries(each)) one.node.hidden = !mix.chosen.includes(key);
      onCard.hidden = !found || !mix.chosen.includes("xgboost");
      aim.show();
    };
    let others = {}; // settings of a kind that this form has no place for
    const read = () => {
      if (!mix.chosen.length) throw new Error("Choose at least one kind of model to try.");
      const space = {}, params = { ...others, ...aim.read(), ...(card.checked && !onCard.hidden ? { "xgboost.device": "auto" } : {}) };
      for (const key of mix.chosen) {
        const mine = each[key]?.read();
        for (const [k, v] of Object.entries(mine?.space ?? {})) space[`${key}.${k}`] = v;
        for (const [k, v] of Object.entries(mine?.params ?? {})) params[`${key}.${k}`] = v;
      }
      return { ...limit(), models: mix.chosen, ...(stack.checked ? { stack: true } : {}), ...(Object.keys(space).length ? { space } : {}), fixed: params };
    };
    const take = (search, params = {}) => {
      for (const box of mix.querySelectorAll("input")) box.checked = (search.models ?? usual).includes(box.value);
      stack.checked = Boolean(search.stack);
      const left = { ...search.space };
      others = { ...params };
      aim.take(others);
      card.checked = others["xgboost.device"] === "auto";
      if (card.checked) delete others["xgboost.device"];
      for (const [key, one] of Object.entries(each)) one.take(`${key}.`, left, others);
      show();
      return left;
    };
    const kindsFold = fold("Kinds of models", mix, offer(read, take), h("small", null, "Open a kind to change the values to try, or to give a setting one value."), Object.values(each).map((one) => one.node), aim.node, onCard);
    kindsFold.addEventListener("toggle", async () => {
      if (found != null) return;
      found = false;
      found = await get("gpu").then((said) => said.usable, () => false);
      show();
    });
    mix.addEventListener("change", () => {
      show();
      changed();
    });
    show();
    return {
      node: h("div", { class: "form" }, limits, kindsFold, tick(task === "forecasting" ? "Also try the average of the best ones" : "Also try the best ones together (a stack). This needs much of the time", stack)),
      read: () => marked(read),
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
    const take = (wanted) => {
      on.checked = wanted !== undefined;
      if (Array.isArray(wanted)) low.value = wanted.join(", ");
      else if (wanted) [low.value, high.value] = [wanted.from, wanted.to];
      show();
    };
    return { name, words, on, low, high, list, take, node: h("div", { class: "search-range" }, tick(words, on), h("span", { class: "row" }, low, high && "to", high)) };
  };
  const lines_ = Object.entries(space ?? spaces[model] ?? {}).map(line), spot = h("div", { class: "form" }, lines_.map((l) => l.node));
  // Every other setting can be searched too. Each one more needs more trials, so none of them is there from the start.
  const add = (name) => {
    const made = line([name, others[name]]);
    lines_.push(made);
    spot.append(made.node);
    which.querySelector(`option[value="${CSS.escape(name)}"]`).remove();
    return made;
  };
  const further = Object.keys(others), which = select([["", "Choose a setting"], ...further.map((name) => [name, names[name] ?? name])], "", () => {
    if (!which.value) return;
    const made = add(which.value);
    which.value = "";
    made.low.focus();
    tell(`${made.words} is searched too.`);
    changed();
  });
  const value = (text) => (text.trim() !== "" && !Number.isNaN(Number(text)) ? Number(text) : text.trim());
  const read = () => {
    const space = {};
    for (const l of lines_) if (l.on.checked) space[l.name] = l.high ? { from: number(l.low, `${l.words}, from`), to: number(l.high, `${l.words}, to`) } : l.low.value.split(",").map(value).filter((v) => v !== "");
    return { ...limit(), space };
  };
  const take = (search) => {
    const left = { ...search.space };
    for (const name of Object.keys(left)) if (name in others && !lines_.some((l) => l.name === name)) add(name);
    for (const l of lines_) {
      const fits = left[l.name] && l.list === Array.isArray(left[l.name]); // a range where the form has values, or the other way round
      l.take(fits ? left[l.name] : undefined);
      if (fits) delete left[l.name];
    }
    return left;
  };
  return {
    node: h("div", { class: "form" }, limits, fold("Where to look", h("small", null, "The usual ranges are filled in. A setting without a tick keeps its value from below."), spot, further.length > 0 && field("Search another setting", which, "Each further setting needs more trials. With many trials the best one is partly luck, so check it on the test rows."), offer(read, take))),
    names: () => lines_.filter((l) => l.on.checked).map((l) => l.name),
    show: () => lines_.forEach((l) => l.on.dispatchEvent(new Event("change"))),
    read: () => marked(read),
  };
}

const plainValue = (text) => (text.trim() !== "" && !Number.isNaN(Number(text)) ? Number(text) : text.trim());

/** The settings of one kind of model in a search over several: values to try, one value, or its usual one. `read()` gives
 * nothing while all is as usual, so that the engine chooses as it always does. */
function kindForm(label, space, usual, names, number) {
  let touched = false;
  const rows = Object.entries(space).map(([name, place]) => {
    const list = Array.isArray(place), called = (names[name] ?? name).split(",")[0], of = `${label}, ${called}`;
    const low = input(list ? place.join(", ") : place.from, { "aria-label": list ? `${of}: values to try` : `${of}: from` }), high = list ? null : input(place.to, { "aria-label": `${of}: to` }), one = input(usual[name] === "auto" ? place.from ?? place[0] : usual[name], { "aria-label": `${of}: value` });
    const tried = h("span", { class: "row" }, low, high && "to", high), way = select([["try", "Try"], ["fix", "One value"], ["usual", `Do not try (${words(usual[name])})`]], "try", () => {
      tried.hidden = way.value !== "try";
      one.hidden = way.value !== "fix";
    }, { "aria-label": of, style: { width: "auto" } });
    one.hidden = true;
    return { name, of, list, place, low, high, one, way, node: h("div", { class: "search-range" }, h("span", null, called), h("span", { class: "row" }, way, tried, one)) };
  });
  const node = fold(label, rows.map((r) => r.node));
  for (const kind of ["input", "change"]) node.addEventListener(kind, () => (touched = true));
  return {
    node,
    read() {
      const out = { space: {}, params: {} };
      if (!touched) return out;
      for (const r of rows) {
        if (r.way.value === "try") out.space[r.name] = r.list ? r.low.value.split(",").map(plainValue).filter((v) => v !== "") : { from: number(r.low, `${r.of}, from`), to: number(r.high, `${r.of}, to`) };
        else out.params[r.name] = r.way.value === "fix" ? plainValue(r.one.value) : usual[r.name];
      }
      return out;
    },
    /** Put saved values into the form, and take them out of `space` and `params`. */
    take(before, space, params) {
      const named = rows.some((r) => `${before}${r.name}` in space);
      touched = false;
      for (const r of rows) {
        const name = `${before}${r.name}`, wanted = space[name], place = r.list === Array.isArray(wanted) ? wanted : undefined, show = place ?? r.place;
        if (r.list) r.low.value = show.join(", ");
        else [r.low.value, r.high.value] = [show.from, show.to];
        if (!place && name in params) r.one.value = String(params[name]);
        r.way.value = place ? "try" : name in params ? "fix" : named ? "usual" : "try";
        r.way.dispatchEvent(new Event("change"));
        touched ||= Boolean(place) || name in params;
        if (place) delete space[name];
        delete params[name];
      }
    },
  };
}

/** What all kinds of models aim for, asked once. Those that cannot do it are named before the search starts. */
function aims(models, task, chosen) {
  const name = { regression: "objective", forecasting: "objective", classification: "class_weight" }[task], has = (key) => name in { ...models[key].params, ...models[key].also?.[task] };
  const able = name ? Object.keys(models).filter((key) => key !== "custom_network" && models[key].choices?.[name] && has(key)) : [];
  if (!able.length) return { node: "", show() {}, read: () => ({}), take() {} };
  const usual = name === "objective" ? "squared" : "none", level = input(0.9, { type: "number", min: 0.01, max: 0.99, step: "any" }), high = field("Level, 0 to 1", level), said = h("small", { role: "status" });
  const show = () => {
    const out = way.value === usual ? [] : chosen().filter((key) => !able.includes(key));
    high.hidden = way.value !== "quantile";
    said.textContent = out.length ? `Left out, because they cannot do that: ${out.map((key) => models[key].label.split(" (")[0]).join(", ")}.` : "";
  };
  const way = select(models[able[0]].choices[name].map((v) => [v, GOAL[v] ?? v]), usual, () => show());
  return { node: h("div", null, field(name === "objective" ? "What all of them aim for" : "How much outcomes count, for all of them", way), high, said), show, take(params) {
    way.value = params[name] ?? usual;
    if (params.quantile != null) level.value = params.quantile;
    delete params[name];
    delete params.quantile;
    show();
  }, read: () => (way.value === usual ? {} : { [name]: way.value, ...(way.value === "quantile" ? { quantile: Number(level.value) } : {}) }) };
}

// ---- what a search found

const words = (v) => (v === true ? "yes" : v === false ? "no" : typeof v === "number" ? num(v, 4) : String(v));
const settingsOf = (t) => ({ ...t.params, ...Object.fromEntries(Object.entries(t.prep ?? {}).map(([k, v]) => [k === "target.scale" ? k : `prep.${k}`, v])) });

/** Choosing a trial of a list brings up one button, which trains it as a model of its own. `column` is the first one of
 * the list, `node` goes above it. `run.quicker` is a trial that is about as good and much faster. */
export function trialChoice(app, run) {
  const train = async (number) => {
    const made = await app.run("train", { from_trial: [run.id, number] }, `Train trial ${number} of run ${run.id}`, { at: (one) => app.address("model", { run: one.id }) });
    if (made) app.go("model", { run: made.id });
  };
  const offer = (number) => button(`Train trial ${number}`, () => train(number)), chosen = h("div", { class: "row", role: "status" });
  const hint = run.quicker, first = hint && h("div", { class: "row" }, h("span", null, hint.said), offer(hint.trial));
  return {
    node: [first, h("small", null, "Choose a trial by its number to train it as a model of its own, on the same rows and with the same settings."), chosen],
    column: { key: "trial", label: "#", num: true, sort: true, render: (t) => (t.mean == null || t.trial === run.best_trial ? String(t.trial) : button(String(t.trial), () => chosen.replaceChildren(offer(t.trial)), "text", { "aria-label": `Choose trial ${t.trial}` })) },
  };
}

/** A dialog that lets a search go on. `source`: a run, or a job that was stopped. `names`: settings in plain words. */
export function goOn(app, source, { title, task, model, space, names, stopped = false }, open) {
  const part = searchForm(app, { task, model, space, names, more: true, rest: stopped }), before = space && JSON.stringify(part.read().space);
  const { close } = dialog(title, form("Continue", async (say) => {
    const { space: now, ...limits } = part.read();
    const made = await app.run("train", { continue_from: source, search: { ...limits, ...(now && JSON.stringify(now) !== before ? { space: now } : {}) } }, title, { say, at: (one) => app.address("model", { run: one.id }) });
    close();
    if (made) open(made);
  }, h("p", null, "It learns from the trials so far and makes a new run, which keeps them. Rows, columns, score and all other settings stay as they were. The best trial is trained once more, to check that old and new trials can be compared."), part.node), [closer("Cancel")]);
}

/** The kind of model that the settings of a search belong to. Its best trials put together are a stack. */
export const kindOf = (run) => (run.tuning.auto ? run.model : Object.keys(run.tuning.space)[0]);

/** `label(model)` and `setting(name)` give the names in plain words, `pick` is a `trialChoice`. */
export function searchResult(run, keep, { label, setting, pick }) {
  const { tuning } = run, kind = kindOf(run), own = run.spec.metrics?.[run.metric], name = metricName(run.metric), up = higher(run.metric, own);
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
  if (done.length > 2 && done.every((t) => t.seconds > 0)) {
    const title = "Score and speed", before = tuning.instead?.best, spread = done.map((t) => t.seconds), wide = Math.max(...spread) / Math.min(...spread) >= 20;
    const legend = [["The model", "--c2"], before && ["The best score", "--c3"], ["A trial", "--c1"]].filter(Boolean), tone = (t) => (t === best ? "--c2" : t.trial === before ? "--c3" : "--c1");
    parts.push([title, chart({ title, keep: keep(title, before ? tuning.said : "Every trial on the same folds."), legend: legendOf(legend), svg: scatterPlot(title, [...done].sort((a) => (tone(a) === "--c1" ? -1 : 1)).map((t) => ({ x: t.seconds, y: t.mean, tone: tone(t), tip: `${tipOf(t)}\n${num(t.seconds, 1)} seconds` })), { x: "Seconds to train all folds", y: name }, { logX: wide }),
      data: { columns: [{ key: "trial", label: "Trial", num: true }, { key: "seconds", label: "Seconds", num: true }, { key: "mean", label: name, num: true }], rows: done.map((t) => ({ trial: t.trial, seconds: t.seconds, mean: t.mean })) },
      note: `${better} is better, and further left is faster. Trials ran side by side, so the seconds are rough.` })]);
  }
  if (several) {
    const title = "Score by kind of model", lanes = [...tuning.kinds.map((k) => k.model), ...["stack", "average"].filter((m) => done.some((t) => t.model === m))].map((m) => ({ label: label(m), points: done.filter((t) => t.model === m).map((t) => ({ x: t.mean, tone: t === best ? "--c2" : "--c1", tip: tipOf(t) })) })).filter((l) => l.points.length);
    const left = tuning.kinds.filter((k) => k.left_after != null);
    if (lanes.length) parts.push([title, chart({ title, keep: keep(title, "Every trial on the same folds."), legend: legendOf([["A trial", "--c1"], ["The best trial", "--c2"]]), svg: swarm(title, lanes, name, { zero: false }), data: { columns: [{ key: "model", label: "Model" }, { key: "trials", label: "Trials", num: true }, { key: "best", label: `Best ${name}`, num: true }], rows: lanes.map((l) => { const mine = done.filter((t) => label(t.model) === l.label).sort((a, b) => cost(a) - cost(b)); return { model: l.label, trials: mine.length, best: mine[0].mean }; }) },
      note: `${better} is better.${left.length ? ` Dropped on the way, because others did better: ${left.map((k) => `${label(k.model)} after ${plural(k.left_after, "trial")}`).join(", ")}.` : ""}` })]);
  }
  if (tuning.weights.length) {
    const title = "Which settings mattered";
    parts.push([title, chart({ title, keep: keep(title, `Settings of ${label(kind)}.`), legend: null, svg: bars(title, tuning.weights.map((w) => ({ label: setting(w.setting), value: w.share, tip: pct(w.share, 0) })), { format: (v) => pct(v, 0) }), data: { columns: [{ key: "setting", label: "Setting" }, { key: "share", label: "Share", num: true, render: (w) => pct(w.share) }], rows: tuning.weights.map((w) => ({ ...w, setting: setting(w.setting) })) },
      note: "How much a setting separates the good trials from the others. It is an estimate from few trials: trust the order more than the numbers." })]);
  }
  const mine = done.filter((t) => (t.model ?? kind) === kind), numbers = tried(kind).filter((k) => new Set(mine.map((t) => String(t.all[k]))).size > 1);
  if (mine.length > 2 && numbers.length) {
    const spot = h("div"), ranked = [...tuning.weights.map((w) => w.setting).filter((k) => numbers.includes(k)), ...numbers.filter((k) => !tuning.weights.some((w) => w.setting === k))];
    const show = (k) => {
      const title = `Score by ${setting(k).toLowerCase()}`, counted = mine.every((t) => typeof t.all[k] === "number"), legend = legendOf([["A trial", "--c1"], ["The best trial", "--c2"]]), tone = (t) => (t === best ? "--c2" : "--c1");
      const place = tuning.space[kind][k], wide = counted && !Array.isArray(place) && place.from > 0 && place.to / place.from >= 20;
      const svg = counted ? scatterPlot(title, [...mine].sort((a) => (a === best ? 1 : -1)).map((t) => ({ x: t.all[k], y: t.mean, tone: tone(t), tip: tipOf(t) })), { x: setting(k), y: name }, { logX: wide })
        : swarm(title, [...new Set(mine.map((t) => words(t.all[k])))].map((v) => ({ label: v, points: mine.filter((t) => words(t.all[k]) === v).map((t) => ({ x: t.mean, tone: tone(t), tip: tipOf(t) })) })), name, { zero: false });
      spot.replaceChildren(chart({ title, keep: keep(title, `Trials of ${label(kind)}.`), legend, svg, data: { columns: [{ key: "trial", label: "Trial", num: true }, { key: "value", label: setting(k) }, { key: "mean", label: name, num: true }], rows: mine.map((t) => ({ trial: t.trial, value: words(t.all[k]), mean: t.mean })) },
        note: `${better} is better. The other settings changed too, so look for a pattern, not for single dots.${counted && best && !Array.isArray(place) && atEdge(best.all[k], place) ? ` The best value lies at the edge of what was tried (${words(place.from)} to ${words(place.to)}). Try a wider range.` : ""}` }));
    };
    const pick = select(ranked.map((k) => [k, setting(k)]), ranked[0], show, { "aria-label": "Setting", style: { width: "auto" } });
    show(ranked[0]);
    parts.push([h("span", { class: "row" }, "Score by setting", pick), spot]);
    const both = twoTogether(ranked.filter((k) => mine.every((t) => typeof t.all[k] === "number")), { mine, best, cost, name, setting, tipOf, places: tuning.space[kind], keep, kind: label(kind) });
    if (both) parts.push(both);
  }

  const usual = run.trials.length > 1 ? tuning.kinds.length : 0, stopped = rows.filter((t) => t.first_fold != null).length, slow = rows.filter((t) => t.slow).length, failed = rows.filter((t) => t.problem && !t.slow).length;
  const order = [...done].sort((a, b) => cost(a) - cost(b)).concat(rows.filter((t) => t.mean == null)), one = several ? null : tried(kind);
  const every = () => {
    const names = [...new Set(order.flatMap((t) => (["stack", "average"].includes(t.model) ? [] : tried(t.model ?? kind))))];
    return { columns: [{ key: "trial", label: "Trial", num: true }, { key: "model", label: "Model" }, ...names.map((k, i) => ({ key: `s${i}`, label: setting(k) })), { key: "mean", label: name, num: true }, { key: "sd", label: "±", num: true }, { key: "seconds", label: "Seconds", num: true }],
      rows: order.map((t) => ({ trial: t.trial, model: label(t.model ?? kind), ...Object.fromEntries(names.map((k, i) => [`s${i}`, t.all[k] ?? null])), mean: t.mean, sd: t.sd, seconds: t.seconds })) };
  };
  return h("div", { class: "form" },
    run.honest?.expected != null && h("p", { class: "lead" }, `${tuning.instead ? `Chosen from ${done.length} trials` : `Best of ${done.length} trials`}: ${num(run.summary[run.metric].mean)}. Expect about ${num(run.honest.expected)} on new rows${run.honest.luck > 0 ? ", because part of the best score is luck" : ""}.`),
    h("p", null, tuning.said),
    h("div", { class: "pair" }, parts.map(([title, node]) => h("div", { class: "form" }, h("h3", null, title), node))),
    fold(`All ${rows.length} trials, best first`,
      stopped > 0 && h("small", null, `${plural(stopped, "trial")} stopped after the first fold, because it was worse than any fold of the best one. The table shows the score on that fold.`),
      slow > 0 && h("small", null, `${plural(slow, "trial")} took longer than ${num(tuning.asked.trial_seconds)} seconds and ${slow === 1 ? "was" : "were"} stopped.`),
      h("div", { class: "tools" }, button("Copy", () => { const all = every(); copyTable(all.columns, all.rows); }, "text"), button("Download as CSV", () => save(new Blob([csv(every())], { type: "text/csv" }), `trials-run-${run.id}.csv`), "text")),
      pick.node,
      failed > 0 && h("small", null, `${plural(failed, "trial")} could not be trained.`),
      table([pick.column, (several || tuning.asked.together) && { key: "model", label: "Model", render: (t) => label(t.model) },
        ...(one ?? []).map((k) => ({ key: k, label: setting(k), num: true, render: (t) => (t.all[k] === undefined ? "" : words(t.all[k])) })),
        several && { key: "settings", label: "Settings", wrap: true, render: (t) => (t.trial <= usual ? "the usual ones" : tried(t.model).map((k) => `${setting(k).toLowerCase()} ${words(t.all[k])}`).join(", ") || (["stack", "average"].includes(t.model) ? t.params.models.map(label).join(" + ") : "")) },
        { key: "mean", label: name, num: true, render: (t) => (t.mean != null ? scoreText(run.metric, t.mean) : t.slow ? "too slow" : t.problem ? h("span", { class: "bad", title: t.problem }, "failed") : `stopped at ${num(t.first_fold)}`) },
        { key: "sd", label: "±", num: true, render: (t) => (t.sd == null ? "" : num(t.sd)) }, { key: "seconds", label: "Seconds", num: true, render: (t) => num(t.seconds, 1) }].filter(Boolean), order, { label: "All trials", picked: (t) => t.trial === run.best_trial })));
}

/** Two settings together: where in the plane the good trials lie. Null with fewer than two numbers or eight trials. */
function twoTogether(numbers, { mine, best, cost, name, setting, tipOf, places, keep, kind }) {
  if (numbers.length < 2 || mine.length < 8) return null;
  const sorted = [...mine].sort((a, b) => cost(a) - cost(b)), good = new Set(sorted.slice(0, Math.ceil(mine.length / 3)));
  const spot = h("div"), wide = (k) => !Array.isArray(places[k]) && places[k].from > 0 && places[k].to / places[k].from >= 20;
  const draw = () => {
    const x = across.value, y = up.value, title = `${setting(x)} and ${setting(y).toLowerCase()}`, tone = (t) => (t === best ? "--c2" : good.has(t) ? "--c1" : "--c-rest");
    const text = "Each dot is a trial. Where the filled dots lie close together, both settings suit your data. When they lie everywhere, these two matter little.";
    spot.replaceChildren(x === y ? h("p", null, "Choose two different settings.") : chart({ title, keep: keep(title, text, undefined, [`Trials of ${kind}.`]), legend: legendOf([["The best trial", "--c2"], ["Best third", "--c1"], ["Other trials", "--c-rest"]]),
      svg: scatterPlot(title, sorted.toReversed().map((t) => ({ x: t.all[x], y: t.all[y], tone: tone(t), tip: tipOf(t) })), { x: setting(x), y: setting(y) }, { logX: wide(x), logY: wide(y) }),
      data: { columns: [{ key: "trial", label: "Trial", num: true }, { key: "x", label: setting(x), num: true }, { key: "y", label: setting(y), num: true }, { key: "mean", label: name, num: true }], rows: sorted.map((t) => ({ trial: t.trial, x: t.all[x], y: t.all[y], mean: t.mean })) }, note: text }));
  };
  const choice = (value, words) => select(numbers.map((k) => [k, setting(k)]), value, draw, { "aria-label": words, style: { width: "auto" } });
  const across = choice(numbers[0], "Setting across"), up = choice(numbers[1], "Setting upwards");
  draw();
  return [h("span", { class: "row" }, "Two settings together", across, up), spot];
}

/** Within 3% of one end of the range, counted in the steps the search takes. */
function atEdge(value, { from, to }) {
  const flat = from > 0 && to / from >= 20 ? Math.log : (v) => v, at = (flat(value) - flat(from)) / (flat(to) - flat(from));
  return at < 0.03 || at > 0.97;
}
