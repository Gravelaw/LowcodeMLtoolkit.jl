// Two runs side by side on the Model page. side_by_side.py works it out from what both have stored; nothing is saved.
import { button, checkbox, h, notice, num, section, select, table, tick } from "./core.js";
import { chart, swarm } from "./charts.js";
import { metricName, scoreText } from "./scores.js";

let differences = true; // stays as chosen while other runs are picked

/** `first` and `second` are numbers of runs, and `words` says a setting of a model in plain words: (name, value) => [name, value]. */
export async function pairPart(app, runs, first, second, metric, words) {
  const all = runs.filter((r) => r.summary[r.metric]), go = (query) => app.go("model", { ...app.query, ...query });
  const pick = (label, value, other, key) => h("label", null, `${label} `, select(all.filter((r) => r.id !== other).map((r) => [r.id, `${r.id}, ${r.label}`]), value, (id) => go({ [key]: id }), { style: { width: "auto" } }));
  const close = button("Close", () => go({ beside: null }), "text", { "aria-label": "Close the comparison" });
  let r;
  try {
    r = await app.act("side_by_side", { first, second, metric });
  } catch (error) {
    return section("Two runs side by side", [close], notice("bad", error.message));
  }
  const [a, b] = r.runs, names = [`Run ${a.id}`, `Run ${b.id}`];
  const lines = r.settings.map((s) => {
    if (!s.param) return s;
    const [name, one] = words(s.param, s.first), [, two] = words(s.param, s.second);
    return { ...s, setting: name, first: one, second: two };
  });
  const columns = [{ key: "setting", label: "Setting", head: true, wrap: true }, { key: "first", label: names[0], wrap: true }, { key: "second", label: names[1], wrap: true }];
  const holder = h("div"), only = checkbox(differences, { onchange: () => draw() });
  const draw = () => {
    differences = only.checked;
    const shown = lines.filter((s) => !only.checked || !s.same);
    holder.replaceChildren(shown.length ? table(columns, shown, { label: "Settings of both runs" }) : h("p", null, "Every setting is the same."));
  };
  draw();
  const keep = button("Add to report", async () => app.keep(await app.act("as_finding", { tool: "compare_runs", arguments: { runs: [a.id, b.id], detail: true, metric: r.metric } })), "text");
  return h("section", { "data-does": "pair" }, h("header", null, h("h2", null, "Two runs side by side"), h("div", { class: "tools" }, pick("First", a.id, b.id, "run"), pick("Second", b.id, a.id, "beside"), keep, close)),
    r.comparable ? h("p", { class: "lead" }, r.sentence) : notice("warn", r.sentence),
    h("div", { class: "pair" },
      h("div", { class: "form" }, h("div", { class: "row" }, h("h3", null, "What differs"), tick("Differences only", only)), holder),
      r.comparable && h("div", { class: "form" }, r.agreement && common(r, names), perFold(r, names))));
}

/** On how many rows both, one or none was right. */
function common({ agreement: same, runs }, names) {
  const line = (label, right, wrong) => ({ label, right, wrong });
  return h("div", { class: "form" }, h("h3", null, "Do they go wrong on the same rows?"),
    table([{ key: "label", label: "Validation rows", head: true }, { key: "right", label: `${names[1]} right`, num: true }, { key: "wrong", label: `${names[1]} wrong`, num: true }],
      [line(`${names[0]} right`, same.both_right, same.only_first), line(`${names[0]} wrong`, same.only_second, same.both_wrong)], { label: "Errors in common" }),
    h("p", null, same.sentence), h("small", null, `${same.rule} When each is often right where the other is wrong, a stack of both can do better.`));
}

/** A dot per fold for the chosen score, and the averages of every score. */
function perFold({ scores, runs }, names) {
  const holder = h("div", { class: "form" });
  const show = (name) => {
    const s = scores.find((one) => one.metric === name), sides = [s.first, s.second], title = `${metricName(name)} in each fold`;
    const lanes = sides.map((side, i) => ({ label: names[i], points: side.folds.map((v, k) => ({ x: v, tone: `--c${i + 1}`, tip: `${names[i]}, fold ${k + 1}\n${scoreText(name, v)}` })).filter((p) => p.x != null) }));
    const rows = s.first.folds.map((v, k) => ({ fold: k + 1, first: v, second: s.second.folds[k] }));
    holder.replaceChildren(chart({ title, svg: swarm(title, lanes, metricName(name), { zero: false }), data: { columns: [{ key: "fold", label: "Fold", num: true }, { key: "first", label: names[0], num: true }, { key: "second", label: names[1], num: true }], rows },
      note: `A dot per fold, on the same rows for both. Average ${scoreText(name, s.first.mean)} ± ${scoreText(name, s.first.sd)} and ${scoreText(name, s.second.mean)} ± ${scoreText(name, s.second.sd)}; ${s.higher_is_better ? "higher" : "lower"} is better.` }));
  };
  if (!scores.length) return false;
  show(scores[0].metric);
  return h("div", { class: "form" }, h("div", { class: "row" }, h("h3", null, "Scores"), h("label", null, "Show ", select(scores.map((s) => [s.metric, metricName(s.metric)]), scores[0].metric, show, { style: { width: "auto" } }))), holder,
    table([{ key: "name", label: "Score", head: true, render: (s) => metricName(s.metric) }, { key: "first", label: names[0], num: true, render: (s) => num(s.first.mean) }, { key: "second", label: names[1], num: true, render: (s) => num(s.second.mean) }], scores, { label: "Scores of both runs" }));
}
