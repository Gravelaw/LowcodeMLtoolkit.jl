// Try a row by hand: one field per input, and what the model says beside its first answer. tryrow.py keeps nothing of it.
import { button, field, fold, form, goTo, h, input, list, notice, num, plural, select, tell } from "./core.js";
import { bars, chart } from "./charts.js";

const SHOWN = 12; // fields in sight; the others are folded
const PAUSE = 450; // milliseconds without typing before the model is asked
const wordOf = (v) => (v == null ? "blank" : typeof v === "boolean" ? (v ? "yes" : "no") : num(v));

/** The control for one input. `read()` gives its value, where nothing is a blank. */
function control(one) {
  const { kind, value, labels } = one, numeric = kind.endsWith("number");
  if (kind === "yes or no") {
    const node = select([["", "blank"], ["true", "yes"], ["false", "no"]], value == null ? "" : String(value));
    return { node, read: () => (node.value === "" ? null : node.value === "true") };
  }
  if (kind === "label" && labels) {
    const node = select([["", "blank"], ...labels.map((l) => [String(l), String(l)])], value == null ? "" : String(value));
    return { node, read: () => (node.value === "" ? null : node.value) };
  }
  const node = input(value ?? "", { type: numeric ? "number" : kind === "date" ? "date" : "text", placeholder: "blank", ...(numeric ? { step: kind === "whole number" ? 1 : "any" } : {}) });
  return { node, read: () => (node.value.trim() === "" ? null : numeric ? Number(node.value) : node.value) };
}
const hintOf = (one) => [one.low != null && `Learned from ${num(one.low)} to ${num(one.high)}.`, one.kind === "label" && !one.labels && "Too many labels for a list.", !one.had_blanks && one.value != null && one.kind === "label" && "Never blank in training."].filter(Boolean).join(" ") || null;

/**
 * Two parts: `fields` with the row, and `answer`. `model` is a run or a registered version. `unit` names the scale of the
 * pushes.
 */
export function tryParts(app, model, { unit = () => "" } = {}) {
  const head = h("div", { class: "form" }), holder = h("div", { class: "form" }), answer = h("div", { class: "form", "data-does": "tried" }), says = h("div", { class: "form" });
  let controls = new Map(), first = {}, start = {}, latest = 0, timer = 0, outcome = "";

  const ask = async () => {
    const mine = (latest += 1), values = Object.fromEntries([...controls].map(([name, c]) => [name, c.read()]).filter(([name, v]) => v !== first[name]));
    let r;
    try {
      r = await app.act("try_row", { model, values, ...start, outcome: outcome || null });
    } catch (error) {
      if (mine === latest) says.replaceChildren(notice("bad", error.message));
      return;
    }
    if (mine !== latest) return; // something else was typed while this was worked out
    const top = r.reasons.slice(0, SHOWN), rest = r.reasons.slice(SHOWN), title = "What pushes this answer", signed = (v) => `${v > 0 ? "+" : ""}${num(v, 3)}`;
    const lines = top.map((c) => ({ label: `${c.feature} = ${wordOf(c.label ?? c.value)}`, value: c.contribution }));
    if (rest.length) lines.push({ label: plural(rest.length, "other input"), value: rest.reduce((sum, c) => sum + c.contribution, 0) });
    says.replaceChildren(h("p", { class: "lead" }, r.said), h("p", null, r.careful), ...(r.notes.length ? [notice("warn", r.notes.length === 1 ? r.notes[0] : list(r.notes))] : []),
      h("div", null, button("Add to report", async () => app.keep(await app.act("tried_row", { model, values, ...start, outcome: outcome || null })), "text", { title: "This keeps the values of this row in the report." })),
      ...(top.length ? [chart({ title, svg: bars(title, lines.map((b) => ({ ...b, tip: signed(b.value) })), { format: signed }), data: { columns: [{ key: "feature", label: "Column" }, { key: "value", label: "Value" }, { key: "contribution", label: `Push${unit(r.scale) ? ` (${unit(r.scale)})` : ""}`, num: true }], rows: r.reasons } })] : []));
    tell(r.said);
  };
  const later = () => {
    clearTimeout(timer);
    timer = setTimeout(ask, PAUSE);
  };
  const begin = async (from) => {
    const f = await app.act("row_form", { model, ...from });
    if (!head.firstChild) head.append(...starts(f.id));
    start = from;
    controls = new Map(f.inputs.map((one) => [one.name, control(one)]));
    first = Object.fromEntries([...controls].map(([name, c]) => [name, c.read()]));
    outcome = "";
    const fields = f.inputs.map((one) => field(one.name, controls.get(one.name).node, hintOf(one))), follow = f.classes.length > 0 && select([["", "The one it predicts at first"], ...f.classes], "", (v) => { outcome = v; ask(); });
    const box = h("div", { class: "form", oninput: later, onchange: later }, h("small", null, `These are the values of ${f.start}. Empty is a blank.`), h("div", { class: "row-fields" }, fields.slice(0, SHOWN)), fields.length > SHOWN && fold(plural(fields.length - SHOWN, "more input"), h("div", { class: "row-fields" }, fields.slice(SHOWN))));
    holder.replaceChildren(box, ...(follow ? [field("Class to follow", follow)] : []), h("div", { class: "to-answer" }, button("Go to the answer", () => goTo(answer), "text")));
    await ask();
  };
  const refused = (error) => says.replaceChildren(notice("bad", error.message));
  /** Where the values come from first: a typical row, or one that the model learned from. */
  const starts = (id) => {
    const which = input("", { required: true, ...(id ? {} : { type: "number", min: 1 }) });
    const own = form("Start from this row", () => begin({ [id ? "id" : "row"]: id ? which.value : Number(which.value) }), field(id ?? "Row number", which, "One of the rows that the model learned from. Locked test rows cannot be used."));
    own.hidden = true;
    return [field("Start from", select([["", "A typical row"], ["own", id ? `A row by its ${id}` : "A row by its number"]], "", (v) => {
      own.hidden = v === "";
      if (v === "") begin({}).catch(refused);
      else which.focus();
    })), own];
  };
  begin({}).catch(refused);
  answer.append(says);
  return { fields: h("div", { class: "form" }, head, holder), answer };
}
