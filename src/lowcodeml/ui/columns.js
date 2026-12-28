// Columns by name: many of them in a few words, and choosing among a few up to many hundreds.
import { button, checkbox, describedBy, h, input, pct, plural, tick } from "./core.js";
import { oneStop } from "./keys.js";

/** What numbered columns share: "SAE" for SAE_1 to SAE_40, or "". `_family` in clean.py says the same. */
export const familyOf = (column) => column.match(/^(.*[^\d_ .-])[_ .-]*\d+$/)?.[1] ?? "";

/** Columns in their order, with three or more of one family in one part: [[family or "", [columns]]]. */
export function families(columns) {
  const members = new Map(), done = new Set();
  for (const c of columns) members.set(familyOf(c), [...(members.get(familyOf(c)) ?? []), c]);
  return columns.flatMap((c) => {
    const family = familyOf(c), all = members.get(family);
    if (!family || all.length < 3) return [["", [c]]];
    if (done.has(family)) return [];
    done.add(family);
    return [[family, all]];
  });
}

/** Columns in a few words, such as "SAE (40 columns), age and 3 more". */
export function brief(columns, most = 4) {
  const parts = columns.length <= most ? columns.map((c) => ["", [c]]) : families(columns), shown = parts.length === most + 1 ? parts : parts.slice(0, most);
  const words = shown.map(([family, all]) => (family ? `${family} (${all.length} columns)` : all[0]));
  const rest = columns.length - shown.reduce((n, [, all]) => n + all.length, 0);
  if (rest) words.push(`${rest} more`);
  return words.length > 1 ? `${words.slice(0, -1).join(", ")} and ${words.at(-1)}` : words[0] ?? "";
}

let pickers = 0; // round buttons of one picker belong together, so each picker needs a name of its own

/**
 * Choosing columns. Numbered columns are one line that opens, there is a search, and what is chosen stays in view
 * above the list. Returns a fieldset that sends "change" when the choice changes, with
 *   chosen: the names in the order of `options`;
 *   blanks(shares): write the share of blanks, {column: 0 to 1}, beside each column;
 *   leaveOut(...names): take columns out of the list, and bring back those that were left out before.
 * options: names. start: the names chosen at first. More:
 *   hint: a line under the title; notes: {column: a few words shown beside it};
 *   one: exactly one column can be chosen; blanksOnly: list only columns with blanks once blanks() told which.
 */
export function columnPicker(legend, options, start = [], { hint, notes = {}, one = false, blanksOnly = false } = {}) {
  const chosen = new Set(options.filter((c) => start.includes(c)).slice(0, one ? 1 : undefined)), long = options.length > 12, name = `column-${++pickers}`;
  let shares = {}, out = [];
  const search = input("", { type: "search", placeholder: "Search columns", "aria-label": `Search in ${legend}` }), wanted = () => search.value.trim().toLowerCase();
  const said = h("b", { role: "status" }), chips = h("div", { class: "chips" }), none = h("p", { hidden: true }, "No column matches.");
  const only = checkbox(false, { onchange: (e) => {
    e.stopPropagation(); // this changes what is listed, not what is chosen
    draw();
  } }), onlyLine = tick("Only columns with blanks", only);
  onlyLine.hidden = true;
  const listed = (c) => !out.includes(c) && (chosen.has(c) || !only.checked || shares[c] > 0) && c.toLowerCase().includes(wanted());
  const beside = (c) => [notes[c], shares[c] > 0 && `${pct(shares[c])} blank`].filter(Boolean).join(", ");

  function choose(names, on) {
    if (one) chosen.clear();
    for (const c of names) on ? chosen.add(c) : chosen.delete(c);
    draw();
    node.dispatchEvent(new Event("change", { bubbles: true }));
  }
  const box = (checked, act) => h("input", { type: one ? "radio" : "checkbox", name: one ? name : null, checked, onchange: (e) => {
    e.stopPropagation(); // choose() tells it, after the choice is written down
    act(e.target.checked);
  } });
  const lines = families(options).map(([family, members]) => {
    const parts = members.map((c) => {
      const mark = box(chosen.has(c), (on) => choose([c], on)), words = h("small");
      mark.value = c;
      describedBy(mark, words);
      return { c, mark, words, node: h("div", { class: "option", role: "row" }, h("div", { class: "cell", role: "gridcell" }, tick(c, mark), words)) };
    });
    if (!family) return { parts, node: parts[0].node };
    const line = { family, parts, open: false, all: one ? null : box(false, (on) => choose(members.filter(listed), on)), count: h("span"), words: h("small"), inner: h("div", { class: "members" }, parts.map((p) => p.node)) };
    line.more = button("Show", () => {
      line.open = !line.open;
      draw();
    }, "text", { "aria-label": `Show the columns of ${family}` });
    line.node = h("div", { class: "family" }, h("div", { class: "option", role: "row" }, h("div", { class: "cell", role: "gridcell" }, one ? line.count : h("label", { class: "check" }, line.all, line.count), line.words, line.more)), line.inner);
    return line;
  });

  function draw() {
    for (const line of lines) {
      for (const p of line.parts) {
        p.mark.checked = chosen.has(p.c);
        p.node.hidden = !listed(p.c);
        p.words.textContent = beside(p.c);
      }
      if (!line.family) continue;
      const here = line.parts.map((p) => p.c).filter((c) => !out.includes(c)), on = here.filter((c) => chosen.has(c)).length;
      // A search for one of its columns opens the family; a search for its name shows it as a whole.
      const open = line.open || (wanted() !== "" && !line.family.toLowerCase().includes(wanted()));
      const blank = here.map((c) => shares[c] ?? 0), low = pct(Math.min(...blank)), high = pct(Math.max(...blank));
      line.node.hidden = !here.some(listed);
      line.count.textContent = `${line.family}, ${on && on < here.length ? `${on} of ` : ""}${plural(here.length, "column")}`;
      line.words.textContent = !blank.some(Boolean) ? "" : low === high ? `${high} blank` : `${low} to ${high} blank`;
      line.inner.hidden = !open;
      line.more.textContent = open ? "Hide" : "Show";
      line.more.setAttribute("aria-expanded", String(open));
      if (line.all) Object.assign(line.all, { checked: on > 0 && on === here.length, indeterminate: on > 0 && on < here.length });
    }
    none.hidden = lines.some((l) => !l.node.hidden);
    const here = options.filter((c) => chosen.has(c)), parts = families(here), most = 24; // more chips than this would hide the list
    said.textContent = one ? (here[0] ?? "None chosen") : `${here.length.toLocaleString("en-US")} of ${plural(options.length - options.filter((c) => out.includes(c)).length, "column")} chosen`;
    chips.hidden = one || !long || !here.length;
    chips.replaceChildren(...(chips.hidden ? [] : parts.slice(0, most).map(([family, all]) => {
      const words = family ? `${family} (${all.length})` : all[0];
      return h("span", { class: "chip" }, words, button("×", () => choose(all, false), "text", { "aria-label": `Take away ${words}` }));
    })), !chips.hidden && parts.length > most ? h("span", null, `and ${parts.length - most} more`) : "");
  }

  search.addEventListener("input", (e) => {
    e.stopPropagation();
    draw();
  });
  search.addEventListener("change", (e) => e.stopPropagation());
  search.addEventListener("keydown", (e) => e.key === "Enter" && e.preventDefault()); // it must not send the form around it
  const list = h("div", { class: "lines" }, lines.map((l) => l.node));
  const keys = oneStop(list, { lines: () => [...list.querySelectorAll(".option")], grid: list, label: legend, each: "columns", name: (line) => line.querySelector("label, span").textContent });
  oneStop(chips, { lines: () => [chips], label: `${legend}, chosen`, name: () => "" });
  const node = h("fieldset", { class: "columns" }, h("legend", null, legend), hint && h("small", null, hint),
    h("div", { class: "row" }, said, !one && button("All", () => choose(options.filter(listed), true), "text"), !one && button("None", () => choose(wanted() ? options.filter(listed) : options, false), "text")),
    chips, long && search, onlyLine, h("div", { class: "choices" }, list, none), keys);
  draw();
  Object.defineProperty(node, "chosen", { get: () => options.filter((c) => chosen.has(c)) });
  return Object.assign(node, {
    blanks(given) {
      shares = given;
      const some = options.filter((c) => shares[c] > 0).length;
      if (blanksOnly && some && some < options.length) {
        only.checked = true;
        onlyLine.hidden = false;
      }
      draw();
    },
    leaveOut(...columns) {
      out = columns;
      for (const column of columns) chosen.delete(column);
      draw();
    },
  });
}
