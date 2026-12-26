// The pad for SQL: a normal text field with the same text in colours behind it, suggestions at the caret and a mark
// at the place of a mistake. The browser keeps doing what it does best: selecting, undoing, reading aloud.
import { h, heightOf, highest, lowerEdge } from "./core.js";
import * as SQL from "./sql-text.js";

/**
 * on: { change(text), run(), suggest(): what `suggest` in sql-text.js needs, values(table, column): a promise of texts }.
 * `language`: how to read the text and what to suggest, as { tokens, suggest } in sql-text.js.
 * Returns { node, field, text, set(text, caret), write(text, caret), mark({line, near, column}) }. `set` replaces everything without a
 * trace. `write` can be undone with Ctrl+Z.
 */
export function pad(on, { label, describedby, rows = 1, language = SQL }) {
  const { tokens, suggest } = language;
  const colours = h("pre", { "aria-hidden": "true" }), id = `pad-${Math.random().toString(36).slice(2, 8)}`;
  const box = h("ul", { id, class: "suggestions", role: "listbox", "aria-label": "Suggestions", hidden: true });
  const field = h("textarea", { id: `${id}-text`, class: "mono", spellcheck: "false", autocapitalize: "off", autocomplete: "off", rows, "aria-label": label, "aria-describedby": describedby, "aria-autocomplete": "list", "aria-controls": id });
  const area = h("div", { class: "pad-text" }, colours, field), high = (size) => (size ? area.style.setProperty("--pane-height", `${size}px`) : area.style.removeProperty("--pane-height"));
  const node = h("div", { class: "pad" }, area, language === SQL && lowerEdge("the query", { name: () => "query", now: () => area.offsetHeight, most: highest, set: high }), box);
  if (language === SQL) high(heightOf("query"));
  let wrong = null, found = null, chosen = 0, asked = 0;

  function paint() {
    const at = wrong && place(wrong);
    let done = 0;
    colours.replaceChildren(...tokens(field.value).map((t) => {
      const bad = at && t.at < at[1] && t.end > at[0];
      done = t.end;
      return bad || !["space", "word", "sign"].includes(t.kind) ? h("span", { class: `is-${t.kind} ${bad ? "is-wrong" : ""}` }, t.text) : t.text;
    }), field.value.length === done && (done === 0 || field.value.endsWith("\n")) ? "\u200b" : "");
  }
  /** Where a mistake is, as [from, to], or null when the text there is another one by now. */
  function place({ line, column, near, from: start, to }) {
    if (start !== undefined) return field.value.slice(start, to) === near ? [start, to] : null;
    const lines = field.value.split("\n");
    if (line > lines.length) return null;
    const from = lines.slice(0, line - 1).reduce((n, l) => n + l.length + 1, 0) + [...lines[line - 1]].slice(0, column - 1).join("").length;
    return near && field.value.startsWith(near, from) ? [from, from + near.length] : null;
  }

  // ---- suggestions

  const close = () => {
    found = null;
    box.hidden = true;
    field.removeAttribute("aria-activedescendant");
  };
  function choose(i) {
    chosen = i;
    [...box.children].forEach((n, k) => n.setAttribute("aria-selected", String(k === i)));
    box.children[i].scrollIntoView({ block: "nearest" });
    field.setAttribute("aria-activedescendant", box.children[i].id);
  }
  function show(next) {
    if (!next?.options.length) return close();
    found = next;
    box.replaceChildren(...next.options.map((o, i) => h("li", { id: `${id}-${i}`, role: "option", onpointerdown: (e) => {
      e.preventDefault(); // the field keeps the keyboard
      take(o);
    } }, h("span", null, o.text), h("small", null, o.note))));
    box.hidden = false;
    const spot = spotOf(next.from), area = node.getBoundingClientRect();
    box.style.left = `${Math.max(0, Math.min(spot.left - area.left, area.width - box.offsetWidth))}px`;
    box.style.top = `${spot.bottom - area.top + 4}px`;
    choose(0);
  }
  /** The place of a letter on the screen, measured in the coloured copy. */
  function spotOf(at) {
    const range = document.createRange(), walk = document.createTreeWalker(colours, NodeFilter.SHOW_TEXT);
    let text = walk.nextNode(), left = at;
    while (text && left > text.length) {
      left -= text.length;
      text = walk.nextNode() ?? null;
    }
    if (!text) return colours.getBoundingClientRect();
    range.setStart(text, left);
    range.setEnd(text, left);
    return range.getClientRects()[0] ?? text.parentElement.getBoundingClientRect();
  }
  async function offer(all = false) {
    const mine = ++asked;
    if (field.selectionStart !== field.selectionEnd) return close();
    const next = suggest(field.value, field.selectionStart, { ...on.suggest(), asked: all });
    if (!next?.value) return show(next);
    const { values } = await on.values(...next.value).catch(() => ({ values: [] }));
    if (mine !== asked || document.activeElement !== field) return;
    const hits = values.filter((v) => v.value.toLowerCase().includes(next.typed));
    if (!all && hits.some((v) => v.value.toLowerCase() === next.typed)) return close();
    show({ ...next, options: hits.map((v) => ({ text: v.value, note: `${v.rows.toLocaleString("en-US")} rows`, insert: `'${v.value.replaceAll("'", "''")}'` })) });
  }
  function take(option) {
    const { from, to } = found;
    close();
    field.setSelectionRange(from, to);
    typed(option.insert);
    const at = option.pick ? option.pick.map((n) => from + n) : [from + option.insert.length, from + option.insert.length];
    field.setSelectionRange(...at);
    if (/^(FROM|JOIN|LEFT JOIN)$/.test(option.insert)) {
      typed(" ");
      offer();
    }
  }

  // ---- changing the text

  /** Type for the person, so that Ctrl+Z takes it back. */
  function typed(words) {
    field.focus();
    if (!(words ? document.execCommand("insertText", false, words) : document.execCommand("delete"))) {
      field.setRangeText(words, field.selectionStart, field.selectionEnd, "end");
      changed();
    }
  }
  function changed() {
    wrong = null;
    paint();
    on.change(field.value);
  }
  field.addEventListener("input", (e) => {
    changed();
    if (e.inputType === "insertText" || e.inputType === "deleteContentBackward") offer();
    else close();
  });
  field.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) {
      e.preventDefault();
      close();
      return on.run();
    }
    if (e.key === " " && e.ctrlKey) {
      e.preventDefault();
      return void offer(true);
    }
    if (!found) return;
    const to = { ArrowDown: chosen + 1, ArrowUp: chosen - 1, PageDown: chosen + 8, PageUp: chosen - 8 }[e.key], last = found.options.length - 1;
    if (to !== undefined) choose(to > last ? (e.key === "ArrowDown" ? 0 : last) : to < 0 ? (e.key === "ArrowUp" ? last : 0) : to);
    else if (e.key === "Enter" || (e.key === "Tab" && !language.TAB_LEAVES)) take(found.options[chosen]);
    else if (e.key === "Escape") close();
    else return;
    e.preventDefault();
    e.stopPropagation();
  });
  field.addEventListener("blur", close);
  field.addEventListener("pointerdown", close);
  field.addEventListener("keyup", (e) => ["ArrowLeft", "ArrowRight", "Home", "End"].includes(e.key) && close());

  return {
    node, field,
    get text() { return field.value; },
    set(text) {
      field.value = text;
      wrong = null;
      paint();
      close();
    },
    /** Change only the part that differs, so that one Ctrl+Z takes back one step. */
    write(text, caret) {
      const old = field.value;
      let from = 0, to = 0;
      while (from < old.length && old[from] === text[from]) from += 1;
      while (to < old.length - from && to < text.length - from && old.at(-1 - to) === text.at(-1 - to)) to += 1;
      field.focus();
      if (old !== text) {
        field.setSelectionRange(from, old.length - to);
        typed(text.slice(from, text.length - to));
      }
      if (caret !== undefined) field.setSelectionRange(caret, caret);
      close();
    },
    mark(where) {
      wrong = where;
      paint();
      return where && place(where);
    },
  };
}
