// Combine tables: the note beside each added table. What is wrong, how well it fits, and what can be done about it.
import { button, h, num, plural } from "./core.js";
import { icon } from "./icons.js";

const LOOK = 2; // from this weight on a note needs a look, as in link_notes.py
const WAYS = { latest: "The last row known by then", nearest: "The nearest row in time", period: "The row whose period fits" };
const capital = (text) => text[0].toUpperCase() + text.slice(1);

/** The share of rows that find a match. Only all of them are 100%, and only none are 0%. */
export function matched({ matched: n, rows }) {
  if (!rows || n === rows) return rows ? "100%" : "–";
  return n === 0 ? "0%" : n < 0.01 * rows ? "under 1%" : `${Math.floor((100 * n) / rows)}%`;
}

/** What stands in the note when nothing needs a look: how many rows of the added table belong to one of the first. */
function quiet(link, info) {
  const [one] = info.each, most = info.right.most;
  if (WAYS[link.repeats]) return [WAYS[link.repeats], ""];
  if (link.repeats === "summary" && link.known_by) return ["A summary of the time before", `Up to ${plural(most, "row")} per ${one}.`];
  if (most <= 1) return [`One row per ${one}`, ""];
  return [`Up to ${plural(most, "row")} per ${one}`, link.repeats === "summary" ? "They are summarized into one row." : `Rows of ${info.left.table} are repeated.`];
}

const bar = ({ matched: n, rows }) => {
  const part = h("i");
  part.style.width = `${(100 * n) / Math.max(rows, 1)}%`;
  return h("i", { "aria-hidden": "true" }, part);
};
/** Two thin bars: which part of each table finds a match in the other one. */
const bars = (info) => h("div", { class: "match-bars", role: "group", "aria-label": "Rows that find a match" }, h("small", null, "Rows that find a match"),
  [info.left, info.right].map((side) => h("p", null, h("span", { title: side.table }, side.table), bar(side), h("b", null, matched(side)))));

/**
 * One note. name: the added table, title: how it is called; link: its settings; info: what is known about it, or nothing yet; notes: the most serious
 * first; adds: how many columns come along; beside: the added table that it is linked to, if it is not the first one;
 * help(note): the button that helps, or nothing; details(): what the opened note holds.
 */
export function tableNote({ name, title: called, link, info, notes = [], adds, beside, picked, waiting, open, pick, turn, help, details }) {
  const say = (warn, title, text, ...more) => h("div", { class: `link-note ${warn ? "warn" : ""} ${picked ? "on" : ""} ${waiting ? "waiting" : ""}`, role: "group", "aria-label": `About ${called}`, "aria-busy": waiting && "true", onclick: (e) => !e.target.closest("a, button, details, .chart-box, .opened") && pick() },
    h("button", { type: "button", class: "title", "data-key": name, "data-column": "note", "aria-pressed": String(Boolean(picked)), onclick: pick }, warn && icon("warn", 16), h("span", null, title)), text && h("p", null, text), more);
  if (!info) return waiting ? say(false, "Looking for what matches…", "") : say(true, "Not worked out", "See what is said below.");
  const [first] = notes, warn = first?.weight >= LOOK, none = info.linked && info.left.matched === 0 && !WAYS[link.repeats];
  const [title, then] = none ? ["No row matches", "Choose other columns."] : warn ? [first.short, first.then] : info.linked ? quiet(link, info) : ["Not linked yet", ""];
  const others = notes.length - (warn && !none ? 1 : 0), way = none ? help({ do: "match" }) : warn && help(first);
  const text = [then, beside && `Linked to ${beside}.`, info.linked && !none && `${capital(plural(adds, "column"))} added.`].filter(Boolean).join(" ");
  const more = (info.linked || notes.length > 0) && button(open ? "Hide details" : others ? `Details and ${num(others)} more ${others === 1 ? "note" : "notes"}` : "Details", turn, "text", { "data-key": name, "data-column": "details", "aria-expanded": String(open), "aria-label": `${open ? "Hide details" : "Details"} of ${called}${!open && others ? `, ${num(others)} more ${others === 1 ? "note" : "notes"}` : ""}` });
  return say(warn || none, title, text, info.linked && bars(info), h("div", { class: "row" }, way, more), open && h("div", { class: "opened" }, details()));
}
