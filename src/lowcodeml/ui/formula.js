// The box for a formula: colours, suggestions for columns and functions, and after a short pause what it gives.
import { button, field, fold, h, notice, num, plural, problem, table } from "./core.js";
import { pad } from "./pad.js";

const PIECES = /(\s+)|("(?:\\.|[^"\\])*(?:"|$)|'(?:\\.|[^'\\])*(?:'|$))|(\[[^[\]"']+\])|(\d+(?:\.\d*)?|\.\d+)|([\p{L}_][\p{L}\p{N}_]*)|([\s\S])/gu;
const KINDS = ["space", "text", "quoted", "number", "word", "sign"], WORDS = new Set(["and", "or", "not", "in", "if", "else", "True", "False", "None"]);
const PAUSE = 350; // milliseconds without a key

/** [{kind, text, at, end}], as `tokens` in sql-text.js gives them. */
export function tokens(text) {
  const out = [...text.matchAll(PIECES)].map((m) => ({ kind: KINDS[m.slice(1).findIndex((x) => x !== undefined)], text: m[0], at: m.index, end: m.index + m[0].length }));
  out.forEach((t, i) => {
    if (t.kind === "word") t.kind = WORDS.has(t.text) ? "keyword" : out[i + 1]?.text === "(" ? "function" : "word";
  });
  return out;
}

/** What fits at the caret. `columns`: [[name, kind, how it is written]], `functions`: [[name, what it gives, how to begin]]. */
export function suggest(text, caret, { columns, functions, asked }) {
  const before = text.slice(0, caret), open = before.match(/\[[^[\]"']*$/), now = tokens(text).find((t) => t.at < caret && caret <= t.end);
  if (!open && (now?.kind === "text" || now?.kind === "number")) return null;
  const typing = open || ["word", "function", "keyword"].includes(now?.kind), from = open ? open.index : typing ? now.at : caret, typed = before.slice(from + (open ? 1 : 0)).toLowerCase();
  if (!typed && !asked && !open) return null;
  const all = [...columns.map(([name, kind, insert]) => ({ text: name, note: kind, insert, pick: null })),
    ...(open ? [] : functions.map(([name, gives, insert]) => {
      const end = insert.slice(name.length + 1).search(/[,)]/);
      return { text: name, note: gives, insert, pick: end > 0 ? [name.length + 1, name.length + 1 + end] : null };
    }))];
  const rank = (name) => {
    const at = name.toLowerCase().indexOf(typed);
    return at < 0 ? 9 : at === 0 ? (name.length === typed.length ? 0 : 1) : /[^\p{L}\p{N}]/u.test(name[at - 1]) ? 2 : 3;
  };
  const found = all.map((o, i) => ({ ...o, rank: rank(o.text), i })).filter((o) => o.rank < (typed.length < 2 && !open ? 2 : 9)).sort((a, b) => a.rank - b.rank || a.i - b.i);
  if (!asked && !open && found[0]?.rank === 0) return null; // the word is complete
  const rest = open && text.slice(caret).match(/^[^[\]"'\n]*\]/)?.[0].length;
  return found.length ? { from, to: open ? caret + (rest ?? 0) : typing ? now.end : caret, options: found.slice(0, 60) } : null;
}
const LANGUAGE = { tokens, suggest, TAB_LEAVES: true };

/** An example with columns of this table in place of {number}, {date} and so on. */
function filled(example, { app, columns, kinds }, written) {
  const have = (kind) => columns.filter((c) => kinds[c] === (kind === "time" ? "date" : kind));
  return example.replace(/\{([a-z]+)(2?)\}/g, (_, kind, second) => {
    const some = have(kind), one = second ? some[1] ?? some[0] : some[0];
    return one ? written(app, one) : kind;
  });
}

/**
 * `start`: the formula so far. `written(app, column)`: a column as a formula names it. `filters`: it must be true or false.
 * `at`: the number of the saved fix that it belongs to. `check(formula)`: asks in another way what it gives. Returns { node, read() }.
 */
export function formulaBox(context, start, { label, hint, written, filters = false, at, refuse, check }) {
  const { app, name, columns, kinds } = context, help = Object.entries(app.info.formula_help).map(([f, { example, gives }]) => {
    const whole = filled(example, context, written);
    return [f, gives, whole.slice(whole.indexOf(`${f}(`)), whole];
  });
  const answer = h("div", { class: "formula-answer", role: "status" }), names = columns.map((c) => [c, kinds[c], written(app, c)]);
  let wait, asked = 0;
  const look = async () => {
    const mine = ++asked, formula = paper.text.trim();
    if (!formula) return answer.replaceChildren();
    try {
      const found = await (check ? check(formula) : app.act("check_formula", { table: name, formula, filters, at }));
      if (mine !== asked) return undefined;
      if (found.wrong) {
        paper.mark(found.at);
        return answer.replaceChildren(h("p", { class: "warn" }, found.wrong), found.wrong.includes("Combine tables") && h("p", null, h("a", { href: app.address("data", { view: "combine" }) }, "Combine tables")) || "");
      }
      return answer.replaceChildren(h("p", null, `Gives ${found.kind}. `, h("small", null, found.blank ? `Blank in ${num(found.blank)} of the first ${plural(found.looked_at, "row")}.` : `No blanks in the first ${plural(found.looked_at, "row")}.`)),
        h("div", { class: "form" }, (found.notes ?? []).map((n) => notice("warn", n)), found.asks && notice("warn", found.asks.text, button("Swap them", () => {
          paper.set(found.asks.formula);
          look();
        }, "text"))), table(Object.keys(found.examples[0] ?? {}).map((key) => ({ key, label: key === "result" ? "Result" : key, num: typeof found.examples[0][key] === "number", render: (r) => (r[key] == null ? h("span", { class: "missing" }, "blank") : typeof r[key] === "number" ? num(r[key], 6) : String(r[key])) })), found.examples));
    } catch (error) {
      return mine === asked && answer.replaceChildren(problem(error));
    }
  };
  const paper = pad({
    change() {
      clearTimeout(wait);
      asked++;
      wait = setTimeout(look, PAUSE);
    },
    run: () => paper.field.form?.requestSubmit(),
    suggest: () => ({ columns: names, functions: help }),
    values: async () => ({ values: [] }),
  }, { label, rows: 3, language: LANGUAGE });
  paper.node.classList.add("short");
  paper.set(start);
  if (start) look();
  const put = (words) => {
    const { selectionStart: a, selectionEnd: b } = paper.field, old = paper.text;
    paper.write(old.slice(0, a) + words + old.slice(b), a + words.length);
  };
  const list = fold(`Functions (${help.length})`, h("p", null, "Use column names as they are, or in square brackets when they contain spaces. A formula sees one row at a time."),
    h("dl", { class: "functions" }, help.map(([f, gives, insert, whole]) => [h("dt", null, button(f, () => put(insert), "text", { "aria-label": `Insert ${f}` })), h("dd", null, `${gives[0].toUpperCase()}${gives.slice(1)}. `, h("code", null, whole))])));
  return {
    node: h("div", { class: "form" }, field(label, paper.node), hint && h("small", null, hint), answer, list),
    read: () => paper.text.trim().replace(/^=(?!=)\s*/, "") || refuse("Write a formula."),
  };
}
