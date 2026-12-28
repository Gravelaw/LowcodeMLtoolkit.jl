// Notes on a chart: a text at a point, along a line, over a stretch or at a mark. Their places are in the units of the
// axes, so they move with zoom, and a note whose place is gone from the data says so. chartnotes.py checks them.
import { button, field, h, input, num, s, select, toast } from "./core.js";
import { centre, label, moments } from "./chart-plot.js";

const HEIGHT = 15, LINE = 34, LIST = 500; // marks that a list can still offer
const date = (v) => (typeof v === "string" && /^\d{4}-\d\d/.test(v) ? Date.parse(`${v.length === 7 ? `${v}-01` : v.replace(" ", "T")}${v.length > 10 ? "Z" : ""}`) : NaN);
const inWords = (v) => (typeof v === "number" ? num(v) : String(v));
/** Where a note stands, in words. */
export const placeOf = (n) => (n.mark != null ? `at ${n.mark}` : n.x != null && n.y != null ? `at ${inWords(n.x)} and ${inWords(n.y)}`
  : ((key) => (n[`${key}_to`] != null ? `from ${inWords(n[key])} to ${inWords(n[`${key}_to`])}` : `at ${inWords(n[key])}`))(n.x != null ? "x" : "y"));

const headOf = (t) => String(t.tip).split("\n")[0];
/** The marks of a chart by name, such as its bars or the places of a map. Empty when several have the same name. */
function marksOf({ targets, frames }) {
  const known = new Map();
  if (frames) return known;
  for (const t of targets) {
    if (known.has(headOf(t))) return new Map();
    known.set(headOf(t), t);
  }
  return known;
}

/** A value as a place on an axis, or null when the axis does not have it. */
function on(axis, value) {
  if (axis.names) {
    const half = axis.kind === "row" ? 0.5 : 0, at = axis.names.findIndex((n) => String(n) === String(value));
    if (at >= 0) return at + half;
    const times = moments(axis.names), ms = date(value);
    // A day inside a month or a week stands where that period does.
    return times && ms >= times[0] && ms <= times.at(-1) + (times.at(-1) - (times.at(-2) ?? times.at(-1))) ? times.findLastIndex((t) => t <= ms) + half : null;
  }
  const v = axis.dates ? date(value) : typeof value === "number" ? value : NaN;
  return Number.isFinite(v) && v >= axis.whole[0] && v <= axis.whole[1] ? v : null;
}

/** Lines of words that fit on a small sheet. */
function folded(text) {
  const lines = [""];
  // A word longer than a line, such as an address, is cut.
  for (const word of text.split(" ").flatMap((w) => w.match(new RegExp(`.{1,${LINE}}`, "gu")) ?? [w])) lines.at(-1) && lines.at(-1).length + word.length >= LINE ? lines.push(word) : (lines[lines.length - 1] += `${lines.at(-1) && " "}${word}`);
  return lines.join("\n");
}

/** What to draw for the notes of a view: {marks, seen: [{x, y, tip}], lost: [words]}. */
export function noted(view, made, { wide, taken }) {
  const marks = [], seen = [], lost = [], t = view.text ?? 1, known = view.notes?.some((n) => n.mark != null) ? marksOf(made) : null;
  const boxes = made.frames?.map((f) => f.box) ?? [made.box ?? [0, 0, wide, made.height]];
  for (const note of view.notes ?? []) {
    const gone = (what) => lost.push(`The note “${note.text}” stands at ${inWords(what)}, which is not in this chart.`), tip = folded(note.text);
    const sheet = (x, y) => {
      marks.push(s("g", { class: "note" }, label({ x, y, tip }, { wide, height: made.height, text: t, taken })));
      seen.push({ x, y, tip: `${note.text}\n${placeOf(note)}` });
    };
    if (note.mark != null) {
      const target = known.get(note.mark);
      target ? sheet(...centre(target)) : made.hides?.(note.mark) || gone(note.mark);
      continue;
    }
    const at = {}, missing = Object.entries(note).find(([key, value]) => {
      if (key === "text" || value == null) return false;
      const axis = made.axes[key[0]];
      at[key] = axis ? on(axis, value) : null;
      return at[key] == null;
    });
    // Of a stretch, one end may lie beyond the data.
    const stretch = "x_to" in at || note.x_to != null ? "x" : "y_to" in at || note.y_to != null ? "y" : null;
    if (stretch) {
      const axis = made.axes[stretch], ends = [note[stretch], note[`${stretch}_to`]].map((v) => (axis ? on(axis, v) : null)), past = axis && !axis.names && !axis.dates;
      if (!axis || (ends[0] == null && ends[1] == null && !(past && note[stretch] <= axis.whole[0] && note[`${stretch}_to`] >= axis.whole[1]))) {
        gone(note[stretch]);
        continue;
      }
      if (ends.includes(null) && axis.names && !moments(axis.names)) {
        gone(ends[0] == null ? note[stretch] : note[`${stretch}_to`]);
        continue;
      }
      at[stretch] = ends[0] ?? axis.whole[0];
      at[`${stretch}_to`] = ends[1] ?? axis.whole[1] - (axis.names ? 1 : 0);
    } else if (missing) {
      gone(missing[1]);
      continue;
    }
    const place = (key) => (made.axes[key[0]].place ?? made.axes[key[0]])(at[key]), within = (key) => at[key] >= made.axes[key[0]].low && at[key] <= made.axes[key[0]].high;
    boxes.forEach((box, i) => {
      const [left, top, right, bottom] = box, by = [left - boxes[0][0], top - boxes[0][1]], first = i === 0;
      if (at.x != null && at.y != null) {
        if (!within("x") || !within("y")) return;
        const [x, y] = [place("x") + by[0], place("y") + by[1]];
        marks.push(s("circle", { class: "spot", cx: x, cy: y, r: 4.5 }));
        if (first) sheet(x, y);
        return;
      }
      const key = at.x != null ? "x" : "y", low = key === "x" ? left : top, high = key === "x" ? right : bottom, shift = key === "x" ? by[0] : by[1];
      const ends = (stretch ? [key, `${key}_to`] : [key]).map((k) => place(k) + shift).sort((a, b) => a - b), from = Math.max(low, ends[0]), to = Math.min(high, ends.at(-1));
      if (from > to) return; // zoomed elsewhere
      if (stretch) marks.push(s("rect", { class: "span", ...(key === "x" ? { x: from, y: top, width: Math.max(1, to - from), height: bottom - top } : { x: left, y: from, width: right - left, height: Math.max(1, to - from) }) }));
      for (const p of ends) if (p >= low - 0.5 && p <= high + 0.5) marks.push(s("path", { class: "mine", d: key === "x" ? `M${p},${top}V${bottom}` : `M${left},${p}H${right}` }));
      const middle = stretch ? (from + to) / 2 : ends[0];
      if (first) key === "x" ? sheet(middle, top + HEIGHT * 2.2 * t) : sheet(right - 60 * t, middle);
    });
  }
  return { marks, seen, lost };
}

/** Whether a chart needs numbers along its axis to say where its notes are. */
export const alongX = (view) => view.notes?.some((n) => n.x != null);

/** The form behind Adjust: the notes there are, and a new one. `change(notes)` draws and keeps them. */
export function notesForm(made, notes, change) {
  const marks = [...marksOf(made).keys()].filter((name) => name.length <= 200), x = made.axes.x?.kind === "sheet" ? null : made.axes.x, y = made.axes.y?.kind === "sheet" ? null : made.axes.y;
  const name = (axis, usual) => axis.words || usual, ways = [
    marks.length > 0 && marks.length <= LIST && !made.pick && ["mark", "At one of the marks"],
    x && y && ["point", "At a point"], x && ["x", y ? "Along an upright line" : "At a value"], x && ["x_to", y ? "From left to right" : "Over a stretch"],
    y && ["y", "Along a level line"], y && ["y_to", "From one height to another"]].filter(Boolean);
  if (!ways.length) return null;
  const words = input("", { maxlength: 200, placeholder: "Strike in the harbour" }), way = select(ways, ways[0][0]), places = h("div", { class: "two" });
  let boxes = {};
  /** One place on an axis: a name from a list, a day, or a number. */
  const box = (axis) => (axis.names && axis.names.length <= LIST ? select(axis.names.map((n) => [String(n), String(n)]), String(axis.names[0])) : axis.names || axis.dates ? input("", { placeholder: "2025-03-31" }) : input("", { type: "number", step: "any" }));
  const fit = () => {
    const now = way.value, one = (key, axis, text) => [key, field(text, (boxes[key] = box(axis)))];
    boxes = {};
    const rows = now === "mark" ? [["mark", field("Mark", (boxes.mark = select(marks.map((m) => [m, m]), marks[0])))]]
      : now === "point" ? [one("x", x, name(x, "Across")), one("y", y, name(y, "Up"))]
        : now.endsWith("_to") ? ((axis) => [one(now[0], axis, "From"), one(now, axis, "To")])(now[0] === "x" ? x : y)
          : [one(now, now === "x" ? x : y, name(now === "x" ? x : y, "At"))];
    places.replaceChildren(...rows.map(([, node]) => node));
  };
  way.addEventListener("change", fit);
  fit();
  const add = () => {
    const text = words.value.trim().replace(/\s+/g, " ");
    if (!text) return toast("Type the text of the note.", true);
    const note = { text };
    for (const [key, node] of Object.entries(boxes)) {
      const value = node.value.trim();
      if (!value) return toast("Say where the note stands.", true);
      note[key] = node.type === "number" ? Number(value) : value;
      if (node.placeholder && Number.isNaN(date(value))) return toast("Write the day as 2025-03-31.", true);
    }
    for (const key of ["x", "y"]) if (typeof note[`${key}_to`] === "number" && !(note[`${key}_to`] > note[key])) return toast("The stretch must end after it starts.", true);
    change([...notes, note]);
  };
  return h("fieldset", { class: "notes" }, h("legend", null, "Notes"),
    notes.length > 0 && h("ul", { class: "files" }, notes.map((note) => h("li", null, h("span", null, `${note.text}, `), h("small", null, placeOf(note)), button("Remove", () => change(notes.filter((n) => n !== note)), "text", { "aria-label": `Remove the note ${note.text}` })))),
    field("Note", words), field("Where", way), places, notes.length < 20 && h("div", { class: "row" }, button("Add note", add)));
}
