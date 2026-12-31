// The first view of Explore: what stands out in a table, every column at a glance, and all questions in sight.
// The server finds and words everything (overview.py). Here it is only shown, and each finding leads on.
import { button, byProject, empty, fold, h, input, jumps, more, notice, num, plural, room, problem, progress, s, section, select, table, tell, toast } from "./core.js";
import { blankBar, valuesOf } from "./column-list.js";
import { short } from "./chart-plot.js";
import { mayName, meaningOf, namesOf, openNames, saidOf, titleOf } from "./pages-codes.js";
import { kindOf } from "./pages-data.js";
import { openClean } from "./pages-quality.js";
import { targetDialog } from "./pages-target.js";
import { sincePart } from "./overview-since.js";
import { versusPart } from "./pages-versus.js";

const AT_FIRST = 5, COLUMNS = 40, FIRST = 20000, PICKED = 200000;
/** The overview that is being made for a table, so that coming back to the page does not start another one. */
const going = new Map();
/** The search boxes of each table. The page may be drawn again while somebody types, so the box itself is kept. */
const boxes = byProject(new Map());
const findBox = (key, words = "Find column", placeholder = words) => {
  const own = `${words} ${key}`;
  if (!boxes.has(own)) boxes.set(own, input("", { type: "search", placeholder, "aria-label": words, autocomplete: "off" }));
  return boxes.get(own);
};

/** All questions, by what they are about: [key, words, whether it counts as a test, settings]. */
export const STATIONS = [
  ["The whole table", [["overview", "What is in it?"], ["blanks", "Where are the blanks?"]]],
  ["One or two columns", [["chart", "How is a column spread?", false, { kind: "histogram" }], ["chart", "Make a chart"], ["relate", "Do two things go together?", true], ["share", "Is a share different?", true], ["agree", "Do raters or instruments agree?", true]]],
  ["Groups", [["glance", "How do the groups compare at a glance?"], ["groups", "Is a difference real?", true], ["versions", "Which version is better?", true], ["plan", "How many rows do I need?"], ["visits", "Do two groups differ over several visits?", true], ["steps", "Does it rise or fall by step?", true], ["survey", "What does a survey say?", true]]],
  ["Time", [["pattern", "Is there a trend or a season?"], ["rising", "Does it rise or fall over time?", true], ["standout", "What stands out for this number?"], ["change", "Why did a number change?"], ["howlong", "How long until it happens?", true], ["sooner", "What makes it happen sooner?", true], ["paper", "How long, as a table for a paper?", true]]],
  ["Many columns", [["chart", "Which columns move together?", false, { kind: "together" }], ["regression", "What goes with an outcome, all else equal?", true]]],
  ["Rows", [["alike", "Which rows are alike?"], ["unusual", "Which rows are unusual?"]]],
];
const DATED = new Set(["pattern", "rising", "change"]);
/**
 * What statisticians and other programs call the answer to a question, for the search: by its key, or by its kind of
 * chart. Only methods that the answer uses. Where people look for one that it does without, a pair says what it uses.
 */
const CALLED = {
  overview: ["Exploratory data analysis (EDA)", "Data profile", "Summary statistics", "Data quality report"],
  blanks: ["Missing values", "Missing data", "Null values", "NaN"],
  histogram: ["Histogram", "Distribution", "Density plot", "Skewness"],
  chart: ["Plot", "Graph", "Visualization", "Diagram"],
  relate: ["Correlation", "Pearson correlation", "Spearman correlation", "Kendall correlation", "Chi-squared test", ["Chi-square test", "Chi-squared test"], ["Chi2 test", "Chi-squared test"], ["χ² test", "Chi-squared test"], "Fisher's exact test", "Partial correlation", "Mantel-Haenszel test", "Breslow-Day test", "Cramér's V", "Odds ratio", "Contingency table", "Association"],
  glance: ["Table 1", ["Table one", "Table 1"], "Averages for each group", "Means for each group", "Baseline characteristics", "Descriptive statistics", "Standardized difference"],
  groups: ["t-test", "Welch's t-test", ["Student's t-test", "Welch's t-test, in place of Student's"], "Comparison of averages", "Comparison of means", "Paired t-test", "ANOVA", "Wilcoxon signed-rank test", "Kruskal-Wallis test", "Brunner-Munzel test", ["Mann-Whitney U test", "Brunner-Munzel test, in place of Mann-Whitney"], ["Wilcoxon rank-sum test", "Brunner-Munzel test, in place of the rank-sum test"], "Games-Howell test", ["Tukey test", "Games-Howell test, in place of Tukey"], "Dunnett test", "ANCOVA", "Analysis of covariance", "Friedman test", "Equivalence test", "TOST", "Bayesian comparison", "Permutation test", "Effect size", "Significance test", "p-value"],
  share: ["Proportion", "Binomial test", "Wilson range", "Confidence interval of a share", "McNemar test", "Cochran's Q test"],
  versions: ["A/B test", ["Split test", "A/B test"], "Conversion rate", "Sample ratio mismatch"],
  plan: ["Sample size", "Power analysis", "Smallest detectable difference"],
  steps: ["Cochran-Armitage test", "Jonckheere-Terpstra test", "Dose response"],
  agree: ["Cohen's kappa", "Fleiss' kappa", "Bland-Altman", "Limits of agreement", "Inter-rater reliability"],
  survey: ["Survey weights", "Weighted mean", "Design effect", "Stratified sample", "Cluster sample"],
  rising: ["Mann-Kendall test", "Sen's slope", "Trend test"],
  visits: ["MMRM", "Mixed model for repeated measures", "Repeated measures", "Longitudinal data"],
  pattern: ["Trend", "Seasonality", "Time series", "STL decomposition", "Autocorrelation"],
  standout: ["Top groups", "Key figures", "KPI", "Change against last year"],
  change: ["Decomposition of a change", "Mix and rate", "Root cause", "Drivers"],
  howlong: ["Kaplan-Meier curve", "Survival analysis", "Log-rank test", "Time to event", "Churn"],
  sooner: ["Cox regression", "Hazard ratio", "Proportional hazards", "Survival analysis"],
  paper: ["Survival table", "Hazard ratio", "Median survival", "Kaplan-Meier estimate"],
  together: ["Correlation matrix", "Correlation clustermap", "Heatmap"],
  regression: ["Linear regression", "Logistic regression", "OLS", "Multiple regression", "Poisson regression", "Negative binomial regression", "Ordinal regression", ["Ordered logit", "Ordinal regression"], "Huber regression", "Robust regression", "GEE", "Multiple imputation", "Adjusted averages", ["Estimated marginal means", "Adjusted averages"], "Interaction", "Odds ratio", "Adjusted effect"],
  alike: ["Clustering", "Segmentation", "k-means"],
  unusual: ["Anomaly detection", "Outliers", "Isolation forest"],
};
const bare = (text) => text.normalize("NFD").toLowerCase().replace(/[^\p{L}\p{N}]/gu, "");
/** What was typed, and the same without a plural s. */
const forms = (typed) => (typed.length > 3 && /[^s]s$/.test(typed) ? [typed, typed.slice(0, -1)] : [typed]);
/** Whether a word of the text begins what was typed, however its parts are joined: "t test" is in "Welch's t-test", not in "exact test". */
const holds = (text, typed) => [...text.matchAll(/(?<![\p{L}\p{N}’'])[\p{L}\p{N}]/gu)].some(({ index }) => forms(typed).some((form) => bare(text.slice(index)).startsWith(form)));
/** Whether a question is meant by these words: "" when its own words say so, a usual name when that does, else null. */
function meant(asked, [key, words, , settings]) {
  const text = bare(asked), names = (CALLED[settings?.kind ?? key] ?? []).map((one) => (Array.isArray(one) ? one : [one, one]));
  if (holds(words, text)) return "";
  const hit = names.find(([name]) => forms(text).some((form) => bare(name).startsWith(form))) ?? names.find(([name]) => holds(name, text));
  if (hit) return hit[1];
  const all = asked.split(/\s+/).map(bare).filter(Boolean);
  return all.length > 1 && all.every((word) => holds(words, word)) ? "" : null;
}

function questionList(app, name, dates) {
  const one = ([key, words, tested, settings], called) => h("li", null,
    key === "overview" ? h("a", { href: app.address("explore", { table: name }), "aria-current": "page" }, words) : key === "blanks" ? h("a", { href: app.address("data", { table: name, view: "clean", show: "blanks" }) }, words) : h("a", { href: app.address("explore", { table: name, q: key, ...settings }) }, words, called && [" ", h("small", null, called)]),
    tested && h("small", { title: "Its p-value is written to the test log" }, "test"), DATED.has(key) && !dates.length && h("small", null, "needs a date column"));
  // On a small screen the list would push the findings out of sight, so there it opens on a tap.
  const count = STATIONS.reduce((n, [, all]) => n + all.length, 0);
  const search = findBox(JSON.stringify([app.id, name]), "Search the questions", "Search: t-test, trend, histogram"), said = h("p", { class: "unseen", role: "status" }), list = h("div", { class: "questions" });
  const group = (title, lines) => lines.length > 0 && [h("h2", null, title), h("ul", null, lines)];
  let mine = 0;
  const find = async () => {
    const now = ++mine, asked = search.value.trim(), hits = STATIONS.map(([station, all]) => [station, all.map((q) => [q, asked ? meant(asked, q) : ""]).filter(([, called]) => called !== null).map(([q, called]) => one(q, called))]);
    const found = hits.reduce((n, [, all]) => n + all.length, 0), nodes = (parts) => parts.flat().filter(Boolean);
    list.replaceChildren(...nodes(hits.map(([title, lines]) => group(title, lines))));
    said.textContent = "";
    if (!asked) return;
    // A kind of chart is found by its name, too, and opens at once.
    const charts = bare(asked).length > 2 ? await app.act("find_kind", { text: asked }).catch(() => []) : [];
    if (now !== mine) return;
    // One that holds only some of the words is a guess, for when there is nothing better.
    const drawn = charts.filter((c) => c.drawn && (c.whole || !found)), out = found || drawn.length ? [] : charts.slice(0, 1);
    list.append(...nodes([group("Kinds of chart", drawn.map((c) => h("li", null, h("a", { href: app.address("explore", { table: name, q: "chart", kind: c.kind }) }, c.title)))), out.map((c) => h("p", null, `${c.title}: ${c.why}`)), !found && !charts.length && h("p", null, "No question goes by these words.")]));
    said.textContent = [`${plural(found, "question")}${drawn.length ? ` and ${plural(drawn.length, "kind")} of chart` : ""} found.`, ...out.map((c) => `${c.title}: ${c.why}`)].join(" ");
  };
  search.oninput = find;
  const links = () => [...list.querySelectorAll("a")];
  search.onkeydown = (e) => {
    if (e.key === "Enter" && search.value.trim()) links()[0]?.click();
    else if (e.key === "ArrowDown") {
      e.preventDefault();
      links()[0]?.focus();
    } else if (e.key === "Escape" && search.value) {
      e.preventDefault();
      search.value = "";
      find();
    }
  };
  list.addEventListener("keydown", (e) => {
    const way = { ArrowDown: 1, ArrowUp: -1 }[e.key], at = links().indexOf(e.target);
    if (!way || at < 0) return;
    e.preventDefault();
    (links()[at + way] ?? (way < 0 ? search : e.target)).focus();
  });
  find();
  const folded = h("details", { open: room(800).matches }, h("summary", null, "Ask a question ", h("small", null, `${count} to choose from`)), h("div", { class: "find-question" }, search), said, list);
  room(800, folded, (wide) => (folded.open = wide));
  return h("nav", { class: "stations", "aria-label": "Ask a question" }, folded);
}

/** The sentence as a small picture: two amounts, or the shape of one column. */
function pictureOf(f, facts) {
  const sides = f.amounts?.sides ?? [], size = { class: "plot", viewBox: "0 0 176 52", "aria-hidden": "true" };
  if (sides.length) {
    const { counted } = f.amounts, most = Math.max(...sides.map((one) => Math.abs(one.value))) || 1;
    const label = (one) => (one.name === "label" ? { true: "yes", false: "no" }[one.label] ?? String(one.label) : one.name === "highest" ? "Highest" : "Lowest");
    return s("svg", size, sides.map((one, i) => {
      const y = 5 + 26 * i, wide = Math.max(1, (76 * Math.abs(one.value)) / most), words = label(one);
      return [s("text", { x: 0, y: y + 12 }, words.length > 9 ? `${words.slice(0, 8)}…` : words), s("rect", { x: 58, y, width: wide, height: 16, rx: Math.min(4, wide / 2), style: { fill: "var(--c1)" } }), s("text", { x: 64 + wide, y: y + 12 }, counted == null ? short(one.value) : num(Math.round(100 * one.value)))];
    }));
  }
  const shape = f.columns.length === 1 && f.kind === "long tail" && facts.get(f.columns[0])?.histogram;
  if (!shape) return null;
  const top = Math.max(...shape.counts, 1), each = 176 / shape.counts.length;
  return s("svg", size, shape.counts.map((n, i) => n > 0 && s("rect", { x: i * each + 0.5, y: 51 - (50 * n) / top, width: Math.max(each - 1, 0.6), height: Math.max((50 * n) / top, 1), style: { fill: "var(--c1)" } })));
}

/** Where a finding leads. The first is the link of the card, the others stand under More. */
function leads(app, name, f, target) {
  const to = (query) => app.address("explore", { table: name, ...query }), out = [];
  if (f.chart) out.push([f.class === 2 || f.class === 3 ? "See the chart" : "See how it is spread", to({ q: "chart", ...f.chart })]);
  for (const step of f.next) {
    if (step.do === "clean") out.unshift([step.text, app.address("data", { table: name, view: "clean" }), () => openClean(app, name, f.columns)]);
    else if (step.do === "blanks") out.unshift([step.text, app.address("data", { table: name, view: "clean", show: "blanks" })]);
    else if (step.do === "test") out.push([step.text, to({ ...(step.question === "groups" ? { q: "groups", a: step.value, b: step.group } : { q: "relate", a: step.first, b: step.second }), ...(f.where && { where: f.where }) })]);
    else if (step.do === "change") out.unshift([step.text, to({ q: "change", ...(step.value && { a: step.value }), ...(f.where && { where: f.where }) })]);
    else if (step.do === "together") out.unshift([step.text, to({ q: "chart", kind: "together" })]);
    else if (step.do === "prepare") out.push([step.text, async () => {
      const now = app.view.tables[name].prep ?? {}, [[column, own]] = Object.entries(step.prep.columns);
      await app.act("prep", { table: name, prep: { ...now, columns: { ...now.columns, [column]: { ...now.columns?.[column], ...own } } } });
      toast(`Models will do this with ${column}. You can change it on Model.`, false, app.address("model"));
    }]);
    else if (step.do === "train") out.push([`${step.text}: on Model`, app.address("model")]);
  }
  return out;
}

function card(app, name, r, f, facts, redraw) {
  const steps = leads(app, name, f, r.target), sentence = f.sentence, [first] = steps;
  // A step to another page is a link, also where it takes something along. The rest are buttons.
  const lead = ([words, where, take], text = words) => (typeof where === "string" ? h("a", { href: where, ...(take && { onclick: (e) => { e.preventDefault(); take(); } }) }, text) : button(text, where, "text"));
  const keep = () => app.keep({ title: f.columns.length ? f.columns.join(" and ") : "Rows", table: name, text: sentence, scope: `${r.scope.note[0].toUpperCase()}${r.scope.note.slice(1)}`, method: f.hint && `Strength ${f.hint}, from 0 to 1.`, notes: [f.sample && `From ${num(r.looked.used)} rows picked at random.`].filter(Boolean), overview: { id: f.id, understand: r.understand, ...(r.where && { where: r.where }) } });
  const aside = async () => {
    await app.act("set_aside", { table: name, finding: f.id, understand: r.understand, where: r.where });
    toast("Set aside. It comes back if the table changes and this does too.", false, { words: "Undo", act: async () => {
      await app.act("set_aside", { table: name, finding: f.id, aside: false });
      redraw();
    } });
    redraw();
  };
  const sure = f.word ? [`${f.word[0].toUpperCase()}${f.word.slice(1)}. `, h("small", null, `${plural(f.rows, "row")}${f.where ? `, where ${f.where}` : ""}.`), f.sample && [" ", h("span", { class: "tag" }, "from a sample")]] : f.why ? h("small", null, f.where ? `Where ${f.where}. ${f.why}` : f.why) : (f.class !== 4 || f.where) && h("small", null, `Counted in ${r.scope.note}.`);
  return h("li", { class: "finding", "data-id": f.id }, h("h3", null, first ? lead(first, sentence) : sentence), sure && h("p", null, sure), f.inside && h("p", null, f.inside.text),
    h("div", { class: "row" }, first && lead(first), button("Add to report", keep, "text", { "aria-label": `Add to report: ${sentence}` }), more(...steps.slice(1).map((one) => lead(one)), button("Set aside", aside, "text"))), pictureOf(f, facts));
}

/** The exact findings in the places of the first ones, so that nothing moves away under somebody who reads. What is not
 * true for all rows leaves. Another order, and what is new, wait for a click. */
function inPlace(first, exact) {
  const of = new Map(exact.findings.map((f) => [f.id, f])), kept = first.findings.map((f) => of.get(f.id)).filter(Boolean);
  return kept.every((f, i) => f === exact.findings[i]) ? exact : { ...exact, findings: kept, exact };
}

/** At most one question stands over the findings: something only the reader knows, and that changes them. */
function questionPart(app, name, r, redraw, make) {
  const [q] = r.questions;
  if (!q || r.old) return null;
  const answer = ({ text, action, params }) => button(text, async () => {
    await app.act(action, { table: name, ...params });
    make();
  });
  const later = button("Not now", async () => {
    await app.act("set_aside", { table: name, finding: q.id, understand: r.understand, where: r.where });
    toast("The question comes again when the table changes.");
    redraw();
  }, "text", { "aria-label": `Not now: ${q.text}` });
  return h("div", { class: "notice ask", role: "group", "aria-label": "A question" }, h("div", null, h("p", null, h("b", null, q.text)), h("p", null, q.why)), h("div", { class: "row" }, q.answers.map(answer), later));
}

function findingsPart(app, name, r, redraw, show) {
  const facts = new Map(r.columns.map((c) => [c.name, c])), all = r.findings, holder = h("ul", { class: "findings" });
  const { pairs, with_compared: withGoal } = r.looked, compared = r.understand && withGoal ? `${plural(withGoal, "column")} compared with ${r.understand}` : pairs ? `${plural(pairs, "pair")} of columns compared` : "";
  const rest = button(`Show ${all.length - AT_FIRST} more`, () => {
    rest.remove();
    holder.append(...all.slice(AT_FIRST).map((f) => card(app, name, r, f, facts, redraw)));
    holder.children[AT_FIRST].querySelector("a, button")?.focus();
  });
  holder.append(...all.slice(0, AT_FIRST).map((f) => card(app, name, r, f, facts, redraw)));
  const notes = [compared && `${compared[0].toUpperCase()}${compared.slice(1)}.`, ...r.notes, "What goes together is not always a cause."].filter(Boolean).join(" ");
  const waiting = r.exact && r.exact.findings.length - all.length;
  return section({ title: "Worth a look", brief: plural(all.length, "finding") }, null, r.exact && h("div", { class: "row" }, h("span", null, waiting ? `Now from all rows, with ${plural(waiting, "more finding")}.` : "Now from all rows."), button("Show the final order", () => show(r.exact), "text")), all.length ? holder : h("p", { class: "lead" }, r.nothing), all.length > AT_FIRST && rest,
    r.asleep && h("p", null, h("a", { href: app.address("model") }, "Set test rows aside"), `, then see what goes with ${r.target}.`), h("p", null, h("small", null, notes)));
}

/** The columns of the table. Until `update` gets an overview, names and types stand, and the rest follows in place: the
 * box stays where it is, so nobody loses a letter while typing. */
function columnsPart(app, name, find) {
  const order = {}, from = h("p", { hidden: true });
  let r = null, codes = new Set(), all = [], link = new Map();
  const { types, roles, derived } = app.view.tables[name], holder = h("div", { class: "wide quality" }), said = h("small", { role: "status" }), narrow = innerWidth < 640;
  const known = (render) => (f) => (r ? render(f) : h("i", null, "…")), goes = (f) => (link.has(f.name) ? `${link.get(f.name).word}, ${Math.abs(link.get(f.name).strength).toFixed(2)}` : "–");
  const draw = () => {
    const wanted = find.value.trim().toLowerCase(), left = all.filter((f) => f.name.toLowerCase().includes(wanted) || titleOf(app, name, f.name)?.toLowerCase().includes(wanted));
    said.textContent = wanted ? `${plural(left.length, "column")} left` : "";
    holder.replaceChildren(table([
      { key: "name", label: "Column", sort: true, head: true, render: (f) => h("span", { class: "column" }, h("span", { class: "kind", "aria-hidden": "true" }, kindOf(types[f.name])), h("a", { href: app.address("explore", { table: name, q: "chart", across: f.name }), title: f.name.length > 24 ? f.name : null }, f.name), roles[f.name] === "target" && h("span", { class: "tag gold" }, "target"), saidOf(app, name, f.name)) },
      // On a phone the other columns would push the table out of the screen, so blanks and a link stand below the values.
      { key: "values", label: "Values", render: known((f) => [roles[f.name] === "id" ? h("i", null, "names the row") : [namesOf(app, name, f.name) ? h("span", null, Object.values(namesOf(app, name, f.name)).slice(0, 4).join(", ")) : valuesOf(f), codes.has(f.name) && mayName(app, name, f) && !namesOf(app, name, f.name) && button("Name the codes", () => openNames(app, name, f.name), "text", { "aria-label": `Name the codes of ${f.name}` }), meaningOf(app, name, f.name) && h("small", null, meaningOf(app, name, f.name))], narrow && f.missing > 0 && h("small", null, `${f.missing_pct.toFixed(1)}% blank`), narrow && link.has(f.name) && h("small", null, `Goes with ${r.understand}: ${goes(f)}`)].filter(Boolean)) },
      !narrow && { key: "missing_pct", label: "Blank", num: true, sort: true, render: known((f) => blankBar(f.missing_pct, f.missing ? `${f.missing_pct.toFixed(1)}%` : "0")) },
      !narrow && { key: "unique", label: "Different", num: true, sort: true, render: known((f) => num(f.unique)) },
      !narrow && r?.understand && { key: "link", label: `Goes with ${r.understand}`, sort: (f) => link.get(f.name)?.low ?? null, render: goes },
    ], left.slice(0, COLUMNS), { label: `Columns of ${name}`, order }), left.length > COLUMNS ? h("p", null, h("small", null, `The first ${COLUMNS} of ${num(left.length)}. Use Find column for the others.`)) : "");
  };
  const update = (now) => {
    r = now;
    codes = new Set(r?.maybe_codes ?? []);
    all = r?.columns ?? [...Object.keys(types), ...derived].map((c) => ({ name: c }));
    link = new Map((r?.with ?? []).map((k) => [k.columns.find((c) => c !== r.understand) ?? r.understand, k]));
    from.hidden = !r?.first;
    if (r?.first) from.replaceChildren(h("small", null, `From ${num(r.first)} of ${num(r.scope.total)} rows. The exact numbers follow.`));
    draw();
  };
  find.oninput = draw;
  update(null);
  const node = section({ title: "Columns", brief: plural(all.length, "column") }, null, all.length >= 12 && h("div", { class: "row" }, find, said), from, holder);
  return { node, update };
}

function linksPart(app, name, r) {
  const { families = [] } = r, best = r.links.slice(0, 8);
  if (!best.length) return null;
  const to = ([a, b]) => app.address("explore", { table: name, q: "relate", a, b });
  return section({ title: "Go together", brief: `${plural(best.length, "pair")}, first ${best[0].columns.join(" and ")}` }, h("a", { href: app.address("explore", { table: name, q: "chart", kind: "together" }) }, "Open the clustermap"), table([
    { key: "pair", label: "Columns", head: true, render: (k) => h("a", { href: to(k.columns) }, `${k.columns[0]} and ${k.columns[1]}`) },
    { key: "word", label: "Link", render: (k) => k.word },
    { key: "strength", label: "Strength, 0 to 1", num: true, render: (k) => Math.abs(k.strength).toFixed(2) },
    { key: "range", label: "Likely", render: (k) => `${k.low.toFixed(2)} to ${k.high.toFixed(2)}` },
    { key: "rows", label: "Rows", num: true },
  ], best, { label: "Columns that go together" }), families.length > 0 && fold("Columns that say nearly the same", h("ul", null, families.map((f) => h("li", null, f.join(", "))))),
  r.looked.found > best.length && h("p", null, h("small", null, `The ${best.length} strongest of ${num(r.looked.found)}.`)));
}

/** Without a target: what a model could learn to predict, each with the reason. */
function predictPart(app, name, r) {
  if (!r.could_predict?.length) return null;
  const explores = app.view.task === "analysis";
  const go = (c) => (explores ? h("a", { href: app.address("explore", { table: name, understand: c }) }, `See what goes with ${c}`) : button("Predict it…", () => targetDialog(app, name), "text", { "aria-label": `Predict ${c}…` }));
  return section({ title: "What could you predict?", brief: r.could_predict.map((c) => c.column).join(", ") }, null, h("ul", { class: "found" }, r.could_predict.map((c) => h("li", null, h("div", null, h("b", null, c.column), h("small", null, `${c.why} ${c.task === "regression" ? "A number." : "A label."}`)), h("div", { class: "tools" }, go(c.column))))),
    h("p", null, h("small", null, explores ? ["This project explores. To train a model, choose another purpose in the ", h("a", { href: app.address("project") }, "project settings"), "."] : "These are guesses from names and links. Only you know what is worth knowing in advance.")));
}

/** Several measures in one column: each by itself, because together their numbers say nothing. */
function measuresPart(app, name, r, make) {
  return (r.measures ?? []).map((m) => section(`${m.column}, one measure per ${m.by}`, null, table([
    { key: "label", label: m.by, head: true },
    { key: "rows", label: "Rows", num: true, render: (p) => num(p.rows) },
    { key: "min", label: "Smallest", num: true, render: (p) => (p.min == null ? "–" : short(p.min)) },
    { key: "low", label: "Middle half", num: true, render: (p) => (p.low == null ? "–" : `${short(p.low)} to ${short(p.high)}`) },
    { key: "median", label: "Median", num: true, render: (p) => (p.median == null ? "–" : short(p.median)) },
    { key: "max", label: "Largest", num: true, render: (p) => (p.max == null ? "–" : short(p.max)) },
    m.unit && { key: "units", label: "Unit", render: (p) => p.units.join(", ") },
    m.parts.some((p) => p.beyond) && { key: "beyond", label: "Beyond the limit", num: true, render: (p) => num(p.beyond ?? 0) },
  ].filter(Boolean), m.parts, { label: `${m.column} for each ${m.by}` }),
  m.repeats.length > 0 && fold(`Entered twice (${num(m.repeated)})`, h("ul", null, m.repeats.map((one) => h("li", null, one.text))), m.repeated > m.repeats.length && h("small", null, `The first ${m.repeats.length}.`)),
  h("div", { class: "row" }, h("a", { href: app.address("explore", { table: name, q: "chart", across: m.column, panels: m.by }) }, `A chart for each ${m.by}`), button("It is one measure", async () => {
    await app.act("measures", { table: name, columns: { [m.column]: false } });
    make();
  }, "text"))));
}

/** The page: the questions at the left, what the table holds at the right. */
export function overviewPart(app, name, dates) {
  const key = JSON.stringify([app.id, name]), find = findBox(key), wanted = app.query.understand || null, where = app.query.where || null, holder = h("div", { class: "says" }), { node: stage, say } = progress(), id = JSON.stringify([key, wanted, where]);
  const { types, roles, derived, rows } = app.view.tables[name], target = Object.keys(roles).find((c) => roles[c] === "target");
  const waits = target && app.view.task !== "analysis" && app.view.split?.table !== name;
  const all = [...Object.keys(types), ...derived].filter((c) => !["id", "ignore", "weight"].includes(roles[c]) && !(waits && c === target));
  /** The same page with something else chosen above it. */
  const again = (change) => app.go("explore", { ...app.query, table: name, ...change });
  const asked = select([["", target && !waits ? `${target}, the target` : "Nothing in particular"], ...all.filter((c) => c !== target).map((c) => [c, c])], wanted ?? "", (c) => again({ understand: c }));
  const params = { table: name, ...(wanted && { understand: wanted }), ...(where && { where }) };
  const only = input(where ?? "", { class: "mono", placeholder: "All rows", title: 'A formula, such as region == "West"' });
  only.addEventListener("change", () => only.value.trim() !== (where ?? "") && again({ where: only.value.trim() }));
  const mine = new Set([...Object.keys(types), ...derived]), other = app.query.with in app.view.tables && app.query.with !== name ? app.query.with : null;
  const others = Object.entries(app.view.tables).filter(([n, t]) => n !== name && [...Object.keys(t.types), ...t.derived].some((c) => mine.has(c))).map(([n]) => n);
  const against = others.length > 0 && select([["", "No other table"], ...others.map((n) => [n, n])], other ?? "", (n) => again({ with: n, by: null }));
  // On a phone these two would push the findings out of sight.
  const narrow = matchMedia("(width < 700px)").matches, further = [h("label", { class: "beside understand" }, h("span", null, "Only rows where"), only), against && h("label", { class: "beside understand" }, h("span", null, "Compare with"), against)];
  const versus = other && versusPart(app, name, other, () => again({ with: null, by: null }));
  const say_ = (r) => tell(r.findings.length ? `Overview ready, ${plural(r.findings.length, "finding")}.` : r.nothing);
  const columns = columnsPart(app, name, find);
  /** Everything but the columns is drawn anew, around them. */
  const around = (above, below = []) => {
    for (const old of [...holder.children]) if (old !== columns.node) old.remove();
    if (columns.node.parentElement !== holder) holder.append(columns.node);
    columns.node.before(...above.filter(Boolean));
    columns.node.after(...below.filter(Boolean));
  };
  const show = (r, ...above) => {
    const at = document.activeElement, card_ = at?.closest?.(".finding"), place = card_ ? [...card_.querySelectorAll("a, button")].indexOf(at) : -1;
    columns.update(r);
    const found = findingsPart(app, name, r, load, show), measured = measuresPart(app, name, r, make), together = linksPart(app, name, r), predicts = predictPart(app, name, r);
    around([jumps([["Worth a look", found], ["Columns", columns.node], ["Measures", measured[0]], ["Go together", together], ["What to predict", predicts]]), ...above, r.old && notice("warn", "The table or its settings changed after this overview was made.", button("Update", () => make(true))), questionPart(app, name, r, load, make), found, !r.first && !r.old && sincePart(app, name, params)], [...measured, together, predicts]);
    // The keyboard stays where it was when the exact numbers replace the first ones.
    if (card_) holder.querySelector(`[data-id="${card_.dataset.id}"]`)?.querySelectorAll("a, button")[place]?.focus();
  };
  async function load() {
    try {
      const r = await app.act("kept_overview", { ...params, old: true });
      r ? show(r) : await make();
    } catch (error) {
      holder.replaceChildren(problem(error));
    }
  }
  async function make(again = false) {
    if (!again) {
      columns.update(null);
      around([section("Worth a look", null, stage, h("p", null, `Looking at ${plural(rows, "row")} and ${plural(Object.keys(types).length + derived.length, "column")}. You can ask a question in the meantime.`))]);
    } else holder.prepend(stage);
    let work = going.get(id);
    if (!work) {
      work = { said: ["Waiting"], show: () => {} };
      work.done = app.run("overview", params, `Overview of ${name}`, { always: true, say: (...now) => work.show(...(work.said = now)) }).finally(() => going.delete(id));
      going.set(id, work);
    }
    work.show = (stage_, cancel, share) => say(stage_, cancel, share);
    work.show(...work.said);
    // Of a large table 20,000 rows are looked at first, which takes a few seconds.
    let first = null, done = false;
    const look = () => app.act("first_look", params).then((r) => {
      if (done || !holder.isConnected) return;
      if (!r) return void (rows > PICKED && setTimeout(look, 2000)); // some rows are still being picked
      first = r;
      show(r, stage);
      tell(`First look at ${num(r.first)} rows, ${plural(r.findings.length, "finding")}. The exact numbers follow.`);
    }).catch(() => {}); // the overview itself says what is wrong
    if (!again && rows > FIRST) look();
    const stopped = (why, words) => (first ? show(first, notice("warn", `${words} This is from ${num(first.first)} rows only.`, button("Try again", () => make()))) : holder.replaceChildren(...why));
    try {
      const r = await work.done;
      done = true;
      say("");
      if (!r) return stopped([empty("No overview yet", h("p", null, "The work was cancelled, or made way for something else."), button("Try again", () => make(), "main"))], "The work was cancelled, or made way for something else.");
      show(first ? inPlace(first, r) : r);
      say_(r);
    } catch (error) {
      done = true;
      say("");
      stopped([problem(error), button("Try again", () => make())], error.message);
    }
  }
  load();
  return { node: h("div", { class: "overview" }, questionList(app, name, dates), h("div", { class: "says" }, h("div", { class: "row" }, h("label", { class: "beside understand" }, h("span", null, "What do you want to understand?"), asked), narrow && !where && !other ? fold("Only some rows, or another table", ...further) : further), versus, holder)) };
}
