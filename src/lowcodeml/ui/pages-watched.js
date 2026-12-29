// Dates in place of a time: when it started, when it happened, and until when the others are known.
import { button, closer, dialog, field, form, h, input, madeDates, notice, num, plural, select, tick, toast, isType } from "./core.js";

const ENDS = /(^|_|\b)(end|ended|left|leave|churn|died|death|fail|failed|closed?|stop|stopped|cancel|relapse|progress)/i, STARTS = /start|begin|began|join|sign|admi|open|built|birth|from|since|enrol|install/i, SEEN = /last|seen|visit|contact|follow/i;
const datesOf = (info) => [...new Set([...madeDates(info), ...Object.keys(info.types).filter((c) => isType(info.types[c], "date", "moment"))])];
/** What a column of step `at` is called today. */
const nameNow = (info, at, name) => info.steps.slice(at + 1).reduce((n, s) => (s.op === "rename" ? s.names[n] ?? n : n), name);
/** What was answered about the dates of a table before, or nothing. */
export const answersOf = (info) => {
  const at = info.steps.findIndex((s) => s.watched?.start);
  return at < 0 ? undefined : Object.fromEntries(Object.entries(info.steps[at].watched).map(([k, v]) => [k, nameNow(info, at, v)]));
};
/** The column that a part of the answers made: "time", "event" or "entry". */
export const madeOf = (info, part) => {
  const at = info.steps.findIndex((s) => s.watched?.part === part);
  return at < 0 ? undefined : nameNow(info, at, info.steps[at].name);
};

/** The link that opens the questions, or nothing when the table has no two dates. `done` runs once the columns are there. */
export const datesLink = (app, name, done, words = "My table has dates instead…") => {
  const info = app.view.tables[name];
  return datesOf(info).length > 1 ? h("p", null, button(answersOf(info) ? "Change how the time is worked out from dates…" : words, async () => (await askDates(app, name)) && done(), "text")) : "";
};

/** Ask for the dates and make the columns. Resolves with what came out, or null. `newer`: the table got a newer file since. */
export function askDates(app, name, newer = null) {
  const info = app.view.tables[name], dates = datesOf(info), old = answersOf(info), fixed = old && !dates.includes(old.until);
  const first = (test, not = []) => dates.find((c) => test.test(c) && !not.includes(c));
  const ended = old?.end ?? first(ENDS) ?? dates[1], began = old?.start ?? first(STARTS, [ended]) ?? dates.find((c) => c !== ended);
  const start = select(dates, began), end = select(dates, ended);
  const until = select([["", "One day for all"], ...dates.map((c) => [c, `Each row has its own, in ${c}`])], old && !fixed ? old.until : old ? "" : first(SEEN, [began, ended]) ?? "");
  const day = input(newer?.latest ?? (fixed ? old.until.slice(0, 10) : ""), { type: "date" }), dayBox = field("Until this day", day, "The latest date in the table, as a guess. If the data was taken later, choose that day.");
  const unit = select(["days", "hours", "months", "years"], old?.unit ?? "days"), entry = input(old?.entry && !dates.includes(old.entry) ? old.entry.slice(0, 10) : "", { type: "date" }), visits = input(old?.visits ?? "", { type: "number", min: 1, step: "any" });
  const whole = h("input", { type: "checkbox", checked: Boolean(old?.from_start) });
  const entryBox = h("div", { class: "form", hidden: !entry.value && !whole.checked }, h("p", null), field("First day of the records", entry), tick("Every row was watched from its start", whole)), visitsBox = field("Days between two visits", visits, "Leave it empty if rows can be lost on any day.");
  visitsBox.hidden = !visits.value;
  const said = h("div", { class: "form", "aria-live": "polite" });
  const read = () => ({ table: name, start: start.value, end: end.value, until: until.value || day.value || null, unit: unit.value, entry: entry.value || (old?.entry && dates.includes(old.entry) ? old.entry : null), from_start: whole.checked, visits: Number(visits.value) || null });
  let turn = 0;
  const look = async () => {
    const mine = ++turn;
    dayBox.hidden = until.value !== "";
    try {
      const r = await app.act("watched", { ...read(), save: false });
      if (mine !== turn) return;
      if (!until.value && !day.value) day.value = r.until;
      if (r.records) {
        entryBox.hidden = false;
        entryBox.firstChild.textContent = `${plural(r.records.rows, "row")} started before ${r.records.begin}, the first day on which anything ended. Were some there before your records begin? Example: your records begin in 2020, but some machines are older. Those that failed before are in no file.`;
      }
      visitsBox.hidden = !r.asks_visits && !visits.value;
      said.replaceChildren(h("p", { class: "lead" }, r.says), ...(r.problems.length ? [notice("warn", `Not used: ${r.problems.map((p) => `${plural(p.rows, "row")} with ${p.what}`).join(", ")}.`), h("small", null, `For example row ${r.problems.flatMap((p) => p.examples).slice(0, 5).map((v) => num(v)).join(", ")}.`)] : []),
        ...(r.asks_visits ? [h("small", null, "Few rows were seen on the last day. Are they only seen at visits? Then say how many days lie between two of them.")] : []));
    } catch (error) {
      if (mine !== turn) return;
      said.replaceChildren(notice("warn", error.message));
    }
  };
  whole.addEventListener("change", () => (entry.value = whole.checked ? "" : entry.value));
  entry.addEventListener("change", () => (whole.checked = whole.checked && !entry.value));
  for (const box of [whole, start, end, until, day, unit, entry, visits]) box.addEventListener("change", look);
  return new Promise((done) => {
    let made = null;
    const { box, close } = dialog(newer ? "Until when do you know about them now?" : "Work out the time from dates", form("Make the columns", async () => {
      const r = await app.act("watched", { ...read(), revision: app.view.revision });
      if (await app.refresh()) made = r;
      toast(`${r.says} New: ${r.time} and ${r.event}.`);
      close();
    }, newer && notice("warn", `${name} has a newer file. Rows where it has not happened yet still count only until ${newer.until}.`),
    field("When did it start?", start), field("When did it happen?", end, "Blank where it has not happened yet."), field("Until when do you know about the others?", until), dayBox, field("Count in", unit), visitsBox, entryBox, said,
    h("small", null, "This adds cleaning steps, which you can undo on the Data page. The day it happened is then no input for a model, because it gives the answer away.")), [closer("Cancel")]);
    box.addEventListener("close", () => done(made));
    look();
  });
}
