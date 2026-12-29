// Three questions on Explore: do raters or instruments agree, what does a survey say about everybody, does it rise or fall over time.
import { checkbox, field, fold, form, h, isType, select, tick } from "./core.js";
import { columnPicker } from "./columns.js";
import { drawAnswer } from "./drawings.js";
import { whereField } from "./pages-charts.js";
import { stepOrder, yesOf } from "./pages-explore.js";
import { COMBINE, GAPS, periodChoices } from "./pages-forecast.js";
import { belongs, listed, put } from "./test-log.js";

export function agreementForm({ app, name, columns, was = {}, ...rest }, answer) {
  const like = columns.all.filter((c) => /rater|judge|reader|reviewer|observer|coder|method|device/i.test(c));
  const raters = columnPicker("Raters or instruments", columns.all, was.columns ?? (like.length > 1 ? like.slice(0, 2) : []), { hint: "One column for each, with a row for each thing that was rated or measured. 2 to 10." });
  const kind = select([["", "Decide from the types"], ["labels", "Labels or grades"], ["numbers", "Measured numbers"]], was.kind ?? ""), weights = select([["", "Every difference counts the same"], ["linear", "Labels further apart count more"], ["squared", "Labels further apart count much more"]], was.weights ?? "");
  const [family, familyBox] = belongs(app, was), [where, whereBox] = whereField(was.where ? { query: was } : app), weightsField = field("If two labels differ", weights, "For grades and other labels in an order.");
  const numeric = () => raters.chosen.length > 0 && raters.chosen.every((c) => columns.numbers.includes(c));
  // The words of the first column are asked for their order. All of them are checked when the answer is worked out.
  const first = { get value() { return raters.chosen[0] ?? columns.all[0]; }, addEventListener: (kind_, act) => raters.addEventListener(kind_, act) };
  const order = stepOrder(app, name, first, () => !weightsField.hidden && !!weights.value && !numeric(), was.order);
  const fit = () => {
    weightsField.hidden = raters.chosen.length !== 2 || kind.value === "numbers" || (numeric() && kind.value !== "labels");
    return order.fill();
  };
  for (const box of [raters, kind, weights]) box.addEventListener("change", fit);
  return Object.assign(form("Answer", async () => {
    if (raters.chosen.length < 2) throw new Error("Choose two or more columns, one for each rater or instrument.");
    const weighed = weightsField.hidden ? null : weights.value || null, asked = { table: name, columns: raters.chosen, kind: kind.value || null, weights: weighed, order: weighed ? order.chosen : null, where: where(), family: family() };
    const r = await app.act("check_agreement", asked);
    return answer({ app, name, ...rest }, r, drawAnswer("check_agreement", r, asked));
  }, raters, field("What the columns hold", kind), weightsField, order.box, fold("Options", familyBox, whereBox)), { ready: fit() });
}

export function surveyForm({ app, name, columns, was = {}, ...rest }, answer) {
  const { roles } = app.view.tables[name], none = [["", "None"], ...columns.all], like = (words) => columns.all.find((c) => words.test(c)) ?? "";
  const weight = select(columns.numbers.length ? [["", "None"], ...columns.numbers] : [["", "None"]], Object.keys(roles).find((c) => roles[c] === "weight") ?? columns.numbers.find((c) => /weight|^w$|wgt|^pw$/i.test(c)) ?? "");
  const layers = select(none, like(/strat|layer/i)), units = select([["", "Each row was drawn by itself"], ...columns.all], like(/psu|cluster|village|household/i));
  const used = [weight.value, layers.value, units.value], outcome = select([...new Set([...columns.values, ...columns.labels])], [...columns.values, ...columns.labels].find((c) => !used.includes(c))), label = select([], "");
  const way = select([["", "Everybody together"], ["by", "Groups"], ["factors", "Several factors, all else equal"]], was.by ? "by" : was.factors ? "factors" : ""), by = select(columns.labels, columns.labels.find((c) => c !== outcome.value && !used.includes(c))), factors = columnPicker("Factors", columns.all, listed(was.factors));
  const lone = checkbox(!!was.join_single), [family, familyBox] = belongs(app, was), [where, whereBox] = whereField(was.where ? { query: was } : app);
  for (const [box, value] of [[weight, was.weight], [layers, was.layers], [units, was.units], [outcome, was.outcome], [by, was.by]]) put(box, value);
  const labelField = field("Share of", label, "The answer whose share is meant."), byField = field("Groups of", by), loneLine = h("div", null, tick("Join layers with a single unit", lone), h("small", null, "One unit shows no spread. Join such layers only if they were drawn in a similar way."));
  const fit = () => {
    byField.hidden = way.value !== "by";
    factors.hidden = way.value !== "factors";
    loneLine.hidden = !layers.value;
    factors.leaveOut(outcome.value, weight.value, units.value);
  };
  for (const box of [way, layers, outcome, weight, units]) box.addEventListener("change", fit);
  const fill = () => yesOf(app, name, outcome, label, labelField);
  outcome.addEventListener("change", fill);
  fit();
  return Object.assign(form("Answer", async () => {
    if (way.value === "factors" && !factors.chosen.length) throw new Error("Choose at least one factor.");
    const asked = { table: name, outcome: outcome.value, weight: weight.value || null, layers: layers.value || null, units: units.value || null, label: labelField.hidden ? null : label.value || null, by: way.value === "by" ? by.value : null, factors: way.value === "factors" ? factors.chosen : null, references: way.value === "factors" ? was.references ?? null : null, join_single: !loneLine.hidden && lone.checked, where: where(), family: family() };
    const r = await app.act("survey_estimates", asked);
    return answer({ app, name, ...rest }, r, drawAnswer("survey_estimates", r, asked));
  }, field("Outcome", outcome, "A number, or answers such as yes and no."), labelField, field("Compare", way), byField, factors, field("Weights", weight, "How many people or things each row stands for."), field("Layers", layers, "The strata in which the sample was drawn, such as regions."), field("First units drawn", units, "Such as villages, schools or households. Rows of one unit are often alike."), loneLine, fold("Options", familyBox, whereBox)), { ready: fill().then(() => was.label && put(label, was.label)) });
}

export function risingForm({ app, name, columns, was = {}, ...rest }, answer) {
  const { roles, types } = app.view.tables[name], role = (r) => Object.keys(roles).find((c) => roles[c] === r), dates = [...new Set([role("time"), ...columns.dates, ...Object.keys(types).filter((c) => isType(types[c], "whole"))].filter(Boolean))];
  if (!dates.length || !columns.numbers.length) return h("p", null, "This needs a column with dates and a column with numbers.");
  const given = { value: was.value ?? app.query.a, time: was.time ?? app.query.time, every: was.every ?? app.query.every, combine: was.combine ?? app.query.combine, gaps: was.gaps ?? app.query.gaps, group: was.group ?? app.query.group, series: was.series ?? app.query.series };
  const time = select(dates, dates[0]), value = select(columns.numbers, columns.numbers.find((c) => c !== dates[0])), every = select(periodChoices(app), ""), combine = select([COMBINE[2], COMBINE[1], COMBINE[3]], "mean"), gaps = select(GAPS, "missing");
  const group = select([["", "All rows together"], ...columns.labels], ""), series = select([], ""), seriesField = field("Which one", series), [family, familyBox] = belongs(app, was), [where, whereBox] = whereField(was.where ? { query: was } : app);
  for (const [box, key] of [[value, "value"], [time, "time"], [every, "every"], [combine, "combine"], [gaps, "gaps"], [group, "group"]]) put(box, given[key]);
  const fill = async (wanted) => {
    const of = group.value;
    seriesField.hidden = !of;
    const { values } = of ? await app.act("column_values", { table: name, column: of }).catch(() => ({ values: [] })) : { values: [] };
    if (of !== group.value) return;
    series.replaceChildren(...values.slice(0, 500).map((v) => h("option", { value: v.value }, v.value)));
    put(series, wanted);
  };
  group.addEventListener("change", () => fill());
  return Object.assign(form("Answer", async () => {
    const asked = { table: name, value: value.value, time: time.value, every: every.value || null, combine: combine.value, gaps: gaps.value, group: group.value || null, series: group.value ? series.value : null, where: where(), family: family() };
    const r = await app.act("time_trend", asked);
    return answer({ app, name, ...rest }, r, drawAnswer("time_trend", r, asked));
  }, field("Number", value), field("Over", time), field("Series", group), seriesField, field("One period is", every), field("Several rows in one period", combine, "Add up amounts, such as sales. Average levels, such as prices or positions."), fold("Options", field("Periods without rows are", gaps), familyBox, whereBox)), { ready: fill(given.series) });
}
