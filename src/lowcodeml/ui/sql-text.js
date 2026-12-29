// The text of a query as words: colours, where a clicked name belongs, what to suggest and how to lay it out.
// Nothing here touches the page. The server still decides whether a query is right.

const KEYWORDS = new Set(("SELECT DISTINCT FROM WHERE GROUP BY HAVING ORDER LIMIT OFFSET AS AND OR NOT IN IS NULL LIKE ILIKE BETWEEN JOIN LEFT RIGHT FULL INNER OUTER CROSS ON USING "
  + "UNION ALL EXCEPT INTERSECT WITH RECURSIVE CASE WHEN THEN ELSE END ASC DESC NULLS FIRST LAST OVER PARTITION QUALIFY FILTER EXCLUDE REPLACE CAST TRY_CAST EXISTS TRUE FALSE VALUES INTERVAL SEMI ANTI ANY").split(" "));
/** These can also be the name of a column, and are one unless they stand where SQL has them. */
const ALSO_NAMES = new Set(["FIRST", "LAST", "REPLACE", "FILTER", "VALUES", "OFFSET", "INTERVAL", "RECURSIVE", "EXCLUDE", "PARTITION", "OVER", "NULLS"]);
const CALLED = new Set(["FILTER", "VALUES", "EXCLUDE", "OVER"]);
const PIECES = /(\s+)|(--[^\n]*|\/\*[\s\S]*?(?:\*\/|$))|('(?:[^']|'')*(?:'|$))|("(?:[^"]|"")*(?:"|$))|(\d+(?:\.\d*)?(?:[eE][+-]?\d+)?|\.\d+)|([\p{L}_][\p{L}\p{N}_$]*)|(<>|<=|>=|!=|\|\||::|[\s\S])/gu;
const KINDS = ["space", "comment", "text", "quoted", "number", "word", "sign"];

/** [{kind, text, at, end, up}]. Kinds: space, comment, text, quoted, number, keyword, function, word, sign. */
export function tokens(sql) {
  const out = [...sql.matchAll(PIECES)].map((m) => ({ kind: KINDS[m.slice(1).findIndex((x) => x !== undefined)], text: m[0], at: m.index, end: m.index + m[0].length, up: "" }));
  const solid = out.filter((t) => t.kind !== "space" && t.kind !== "comment");
  solid.forEach((t, i) => {
    if (t.kind !== "word") return;
    const up = t.text.toUpperCase(), next = solid[i + 1]?.text;
    if (solid[i - 1]?.text === "." && solid[i - 1].end === t.at) return;
    if (KEYWORDS.has(up) && (!ALSO_NAMES.has(up) || next?.toUpperCase() === "BY" || (next === "(" && CALLED.has(up)) || solid[i - 1]?.up === "NULLS")) Object.assign(t, { kind: "keyword", up });
    else if (next === "(") t.kind = "function";
  });
  return out;
}
const solidOf = (all) => all.filter((t) => t.kind !== "space" && t.kind !== "comment");
const isName = (t) => t && (t.kind === "word" || t.kind === "quoted");
export const unquoted = (text) => (text[0] === '"' ? text.slice(1, text.length > 1 && text.at(-1) === '"' ? -1 : undefined).replaceAll('""', '"') : text);

/** A name as people write it: in quotes only where SQL needs them. `reserved`: words that cannot be a plain name. */
export const quoted = (name, reserved) => (/^[a-z_][a-z0-9_]*$/i.test(name) && !reserved.has(name.toLowerCase()) ? name : `"${name.replaceAll('"', '""')}"`);

const same = (a, b) => a.toLowerCase() === b.toLowerCase();

/** The tables a query reads, of those that exist: [{table, called}], where `called` is the short name it has there. */
export function tablesIn(sql, known) {
  const all = solidOf(tokens(sql)), out = [];
  let inFrom = false;
  all.forEach((t, i) => {
    if (t.kind === "keyword") inFrom = ["FROM", "JOIN"].includes(t.up) || (inFrom && t.up === "AS");
    const before = all[i - 1];
    if (!isName(t) || !(["FROM", "JOIN"].includes(before?.up) || (inFrom && before?.text === ","))) return;
    let end = i; // a table of a database has its place in front: shop.public.orders
    while (all[end + 1]?.text === "." && isName(all[end + 2])) end += 2;
    const name = all.slice(i, end + 1).filter(isName).map((x) => unquoted(x.text)).join("."), table = known.find((k) => same(k, name));
    if (!table) return;
    const alias = all[end + 1]?.up === "AS" ? all[end + 2] : all[end + 1];
    out.push({ table, called: isName(alias) ? alias.text : all[end].text });
  });
  return out;
}

const HEADS = { SELECT: "SELECT", FROM: "FROM", WHERE: "WHERE", GROUP: "GROUP BY", HAVING: "HAVING", ORDER: "ORDER BY", LIMIT: "LIMIT", QUALIFY: "QUALIFY", UNION: "UNION", EXCEPT: "UNION", INTERSECT: "UNION" };
/** The parts of the query around `caret`, outside brackets: [{name, at, from, to, items}]. */
function clauses(all, caret, length) {
  let depth = 0;
  const parts = [];
  for (const [i, t] of all.entries()) {
    if (t.text === ")") depth -= 1;
    if (depth === 0 && HEADS[t.up]) {
      const by = ["GROUP", "ORDER"].includes(t.up), last = by && all[i + 1]?.up === "BY" ? all[i + 1] : t.up === "SELECT" && all[i + 1]?.up === "DISTINCT" ? all[i + 1] : t;
      parts.push({ name: HEADS[t.up], at: t.at, from: last.end, to: length, items: [] });
      if (parts.length > 1) parts.at(-2).to = t.at;
    } else if (parts.length && t.end > parts.at(-1).from && t.text !== ";") {
      const part = parts.at(-1);
      if (depth === 0 && t.text === ",") part.items.push(null);
      else {
        if (!part.items.at(-1)) part.items.splice(part.items.length ? -1 : 0, part.items.length ? 1 : 0, { at: t.at, end: t.end, texts: [] });
        const item = part.items.at(-1);
        item.end = t.end;
        item.texts.push(t.text);
      }
    } else if (t.text === ";" && parts.length) parts.at(-1).to = Math.min(parts.at(-1).to, t.at);
    if (t.text === "(") depth += 1;
  }
  // Of queries put together with UNION, only the one with the caret counts.
  const unions = parts.map((p, i) => (p.name === "UNION" ? i : -1)).filter((i) => i >= 0), next = unions.find((i) => parts[i].at >= caret) ?? parts.length;
  return parts.slice((unions.filter((i) => i < next).at(-1) ?? -1) + 1, next);
}
const WAITS = new Set("SELECT DISTINCT WHERE AND OR NOT ON BY HAVING IN BETWEEN WHEN THEN ELSE CASE LIKE ILIKE".split(" "));
/** Whether something has to follow this word: a name put here is where it belongs. */
const waits = (t) => t && (WAITS.has(t.up) || (t.kind === "sign" && !([")", "]", ";", "."].includes(t.text))));

const put = (sql, from, to, words, caret = from + words.length) => ({ sql: sql.slice(0, from) + words + sql.slice(to), caret });
/** Put a word at the caret with spaces around it where they are needed. */
function loose(sql, from, to, word) {
  const left = from && !/[\s(.]$/.test(sql.slice(0, from)) ? " " : "", right = sql[to] && !/^[\s),;.]/.test(sql.slice(to)) ? " " : "";
  return put(sql, from, to, left + word + right, from + left.length + word.length);
}
/** An item that stands for all columns, such as `*` or `t.* EXCLUDE (id)`. Whoever clicks a column wants that one instead. */
const whole = ({ texts }) => /^([^*]+\.)?\*(EXCLUDE\(.*\))?$/i.test(texts.join(""));
/** Add to a list such as the one after SELECT: after the item at the caret, or at the end. */
function listed(sql, part, caret, word) {
  const items = part.items.filter(Boolean);
  if (!items.length) return put(sql, part.from, part.from, ` ${word}${/^\s/.test(sql.slice(part.from)) || part.from === sql.length ? "" : " "}`, part.from + 1 + word.length);
  if (part.name === "SELECT" && items.every(whole)) return put(sql, items[0].at, items.at(-1).end, word);
  const after = items.find((i) => caret >= i.at && caret <= i.end) ?? items.at(-1);
  const gap = sql.slice(part.from, items.at(-1).end).includes("\n") ? ",\n  " : ", ";
  return put(sql, after.end, after.end, gap + word);
}

/**
 * Put the name of a column where it makes sense. `link`: the words after JOIN for a table that is not in the query yet.
 * Returns {sql, caret} and, when nothing had to change, a `note`.
 */
export function placeColumn(sql, [from, to], table, column, { tables, reserved, link }) {
  const name = quoted(column, reserved), known = Object.keys(tables);
  if (!solidOf(tokens(sql)).length) return put("", 0, 0, `SELECT ${name}\nFROM ${quoted(table, reserved)}`, 7 + name.length);
  let used = tablesIn(sql, known), here = { sql, caret: from };
  if (used.length && !used.some((u) => u.table === table) && link) {
    here = placeTable(sql, [from, to], table, { tables, reserved, link });
    if (!link.on.length) return here;
    from = to = here.was ?? here.caret;
    used = tablesIn(here.sql, known);
  }
  sql = here.sql;
  const called = used.find((u) => u.table === table)?.called ?? quoted(table, reserved), word = used.length > 1 || (used.length && !used.some((u) => u.table === table)) ? `${called}.${name}` : name;
  if (to > from) return loose(sql, from, to, word);
  const all = solidOf(tokens(sql)), before = all.filter((t) => t.end <= from).at(-1), parts = clauses(all, from, sql.length);
  const part = parts.filter((p) => p.at < from).at(-1) ?? parts[0], items = part?.items.filter(Boolean) ?? [];
  const star = before?.text === "*" && part?.name === "SELECT" && items.some((i) => i.end === before.end && whole(i));
  if (part && part.name !== "FROM" && waits(before) && !star) return loose(sql, from, to, word);
  if (part?.name === "FROM" && waits(before) && ["ON", "AND", "=", "("].includes(before.up || before.text)) return loose(sql, from, to, word);
  const goal = ["SELECT", "GROUP BY", "ORDER BY"].includes(part?.name) ? part : parts.find((p) => p.name === "SELECT");
  if (!goal) return loose(sql, from, to, word);
  const twice = goal.items.filter(Boolean).find((i) => same(i.texts.join(""), word));
  if (twice) return { sql, caret: twice.end, note: `${column} is in the query already.` };
  return listed(sql, goal, from, word);
}

/** Put the name of a table where it makes sense: after FROM, or linked to the tables that are there. */
export function placeTable(sql, [from, to], table, { tables, reserved, link }) {
  const name = quoted(table, reserved), all = solidOf(tokens(sql)), known = Object.keys(tables);
  if (!all.length) return put("", 0, 0, `SELECT *\nFROM ${name}`);
  if (to > from) return loose(sql, from, to, name);
  const before = all.filter((t) => t.end <= from).at(-1), used = tablesIn(sql, known);
  if (["FROM", "JOIN"].includes(before?.up)) return loose(sql, from, to, name);
  if (used.some((u) => u.table === table)) return { sql, caret: from, note: `${table} is in the query already.` };
  const parts = clauses(all, from, sql.length), part = parts.find((p) => p.name === "FROM"), last = part?.items.filter(Boolean).at(-1);
  if (part && !last) return loose(sql, part.from, part.from, name);
  if (!part) {
    const select = parts.find((p) => p.name === "SELECT");
    if (!select) return loose(sql, from, to, name);
    const end = select.items.filter(Boolean).at(-1)?.end ?? select.from;
    return put(sql, end, end, `\nFROM ${name}`);
  }
  if (!link) return loose(sql, from, to, name);
  if (!link.on.length) return { ...put(sql, last.end, last.end, `\nLEFT JOIN ${name} ON `), note: `Now choose which columns of ${table} and ${link.to} belong together.` };
  const first = used.find((u) => u.table === link.to)?.called ?? quoted(link.to, reserved);
  const on = link.on.map(([a, b]) => `${first}.${quoted(a, reserved)} = ${name}.${quoted(b, reserved)}`).join(" AND ");
  const placed = put(sql, last.end, last.end, `\nLEFT JOIN ${name} ON ${on}`);
  return named({ ...placed, was: from <= last.end ? from : from + placed.sql.length - sql.length }, last.end, placed.sql.length - sql.length, all, used, table, tables);
}
/** A column that the new table has too needs the name of its table in front, or nobody knows which one is meant. */
function named({ sql, caret, was }, end, added, all, used, table, tables) {
  const has = (t, name) => columnsOf(tables, t).some(([c]) => same(c, name));
  for (const [i, t] of [...all.entries()].reverse()) {
    if (!isName(t) || all[i - 1]?.text === "." || all[i + 1]?.text === "." || ["AS", "FROM", "JOIN"].includes(all[i - 1]?.up) || !has(table, unquoted(t.text))) continue;
    const owner = used.find((u) => has(u.table, unquoted(t.text)));
    if (!owner || same(owner.called, t.text)) continue;
    const at = t.at < end ? t.at : t.at + added;
    sql = `${sql.slice(0, at)}${owner.called}.${sql.slice(at)}`;
    if (at < caret) caret += owner.called.length + 1;
    if (at < was) was += owner.called.length + 1;
  }
  return { sql, caret, was };
}

// ---- suggestions while typing

const AFTER = ["SELECT", "FROM", "WHERE", "GROUP BY", "ORDER BY", "HAVING", "LIMIT", "LEFT JOIN", "JOIN", "ON", "AND", "OR", "NOT", "IN", "BETWEEN", "IS NULL", "IS NOT NULL", "IS DISTINCT FROM", "AS", "DISTINCT", "DESC", "ASC", "LIKE", "ILIKE", "UNION ALL", "WITH", "CASE", "WHEN", "THEN", "ELSE", "END"];
/**
 * `tables` can hold tables of databases, too, each with `written`: its name in SQL, such as shop.public.orders.
 * What could stand at the caret: {from, to, options: [{text, note, insert, pick}]} or null. `pick` is the part of what
 * was inserted that is selected, to be typed over. `value`: [table, column] when a value of that column is wanted.
 */
export function suggest(sql, caret, { tables, reserved, functions, asked }) {
  const all = tokens(sql), at = all.findIndex((t) => t.at < caret && caret <= t.end), now = all[at];
  if (now?.kind === "comment" || now?.kind === "number") return null;
  const known = Object.keys(tables), used = tablesIn(sql, known), before = all.slice(0, now && now.kind !== "space" && now.kind !== "sign" ? at : at + 1).filter((t) => t.kind !== "space" && t.kind !== "comment");
  const last = before.at(-1);
  if (now?.kind === "text") {
    let i = before.length - 1; // back over IN ( 'a', to the column
    while (i >= 0 && (before[i].text === "," || before[i].kind === "text" || before[i].text === "(" || ["IN", "NOT"].includes(before[i].up) || /^(=|<>|!=)$/.test(before[i].text))) i -= 1;
    if (i === before.length - 1 || !isName(before[i])) return null;
    const column = unquoted(before[i].text), owner = before[i - 1]?.text === "." ? unquoted(before[i - 2]?.text ?? "") : null;
    const table = used.find((u) => (owner ? same(unquoted(u.called), owner) : columnsOf(tables, u.table).some(([c]) => same(c, column))))?.table;
    const real = table && columnsOf(tables, table).find(([c]) => same(c, column))?.[0];
    return real ? { from: now.at, to: now.end, typed: now.text.slice(1, caret - now.at).toLowerCase(), value: [table, real], options: [] } : null;
  }
  const typing = isName(now) || now?.kind === "keyword" || now?.kind === "function", from = typing ? now.at : caret, typed = typing ? unquoted(sql.slice(from, caret)).toLowerCase() : "";
  const options = [], word = (name) => quoted(name, reserved);
  const add = (text, note, insert = text, pick = null) => options.push({ text, note, insert, pick });
  const dotted = last?.text === ".";
  if (dotted) {
    const owner = unquoted(before.at(-2)?.text ?? ""), table = used.find((u) => same(unquoted(u.called), owner))?.table ?? known.find((k) => same(k, owner));
    if (!table) return null;
    for (const [c, type] of columnsOf(tables, table)) add(c, type, word(c));
  } else if (["FROM", "JOIN"].includes(last?.up)) for (const t of known) add(t, "table", tables[t].written ?? word(t));
  else {
    if (!typed && !asked) return null;
    if (last?.up === "AS") return null;
    const from_ = used.length ? used : known.filter((t) => !tables[t].written).map((table) => ({ table, called: word(table) })), several = used.length > 1;
    for (const { table, called } of from_) for (const [c, type] of columnsOf(tables, table)) add(c, several || !used.length ? `${type}, ${table}` : type, several ? `${called}.${word(c)}` : word(c));
    if (several) for (const u of used) add(unquoted(u.called), "table", u.called);
    for (const [text, note] of Object.entries(functions)) {
      const x = text.search(/\bx\b/);
      add(text, note, text, x < 0 ? null : [x, x + 1]);
    }
    for (const k of AFTER) add(k, "", k);
  }
  const rank = ({ text }) => {
    const low = text.toLowerCase(), i = low.indexOf(typed);
    return i < 0 ? 9 : i === 0 ? (low.length === typed.length ? 0 : 1) : /[^\p{L}\p{N}]/u.test(low[i - 1]) ? 2 : 3;
  };
  const found = options.map((o, i) => ({ ...o, rank: rank(o), i })).filter((o) => o.rank < (typed.length < 2 && !dotted ? 2 : 9)).sort((a, b) => a.rank - b.rank || a.i - b.i);
  if (!asked && found[0]?.rank === 0) return null; // the word is complete, so Enter is a new line again
  return found.length ? { from, to: typing ? now.end : caret, options: found.slice(0, 60) } : null;
}
export const columnsOf = (tables, name) => [...Object.entries(tables[name].types).map(([c, type]) => [c, type.replaceAll("_", " ")]), ...tables[name].derived.map((c) => [c, "calculated"])];

// ---- layout

const NEW_LINE = new Set(["FROM", "WHERE", "GROUP", "HAVING", "ORDER", "LIMIT", "QUALIFY", "UNION", "EXCEPT", "INTERSECT", "SELECT"]);
const JOINS = new Set(["LEFT", "RIGHT", "FULL", "INNER", "CROSS", "SEMI", "ANTI"]);
/** The same query, one part per line and keywords in capitals. Only spaces and capitals of keywords change. */
export function tidy(sql) {
  const all = tokens(sql).filter((t) => t.kind !== "space");
  const levels = [{ select: true, indent: 0, part: "" }]; // one per open bracket
  let out = "", fresh = true, between = false;
  const line = (indent) => {
    if (out) out = `${out.trimEnd()}\n${"  ".repeat(indent)}`;
    fresh = true;
  };
  all.forEach((t, i) => {
    const level = levels.at(-1), before = all[i - 1], next = all[i + 1], gap = before && sql.slice(before.end, t.at);
    if (t.kind === "comment") {
      const indent = level.indent + (level.part === "SELECT" ? 1 : 0);
      if (gap?.includes("\n")) line(indent);
      out += `${fresh ? "" : " "}${t.text.trimEnd()}`;
      fresh = false;
      return void (t.text.startsWith("--") && line(indent));
    }
    if (t.text === ")") {
      levels.pop();
      if (level.select) line(levels.at(-1).indent);
    } else if (level.select && t.kind === "keyword") {
      const joined = JOINS.has(before?.up) || before?.up === "OUTER";
      if ((NEW_LINE.has(t.up) && !(t.up === "FROM" && before?.up === "DISTINCT")) || ((JOINS.has(t.up) || t.up === "JOIN") && !joined)) {
        line(level.indent);
        level.part = t.up;
      } else if ((t.up === "AND" && !between) || t.up === "OR") if (["WHERE", "HAVING", "QUALIFY"].includes(level.part)) line(level.indent + 1);
      if (t.up === "BETWEEN") between = true;
      else if (t.up === "AND") between = false;
    }
    const sign = before?.kind === "sign" ? before.text : "";
    const unary = (sign === "-" || sign === "+") && gap === "" && (!all[i - 2] || all[i - 2].kind === "keyword" || (all[i - 2].kind === "sign" && all[i - 2].text !== ")"));
    const tight = [",", ")", ";", ".", "::", "["].includes(t.text) || ["(", ".", "::", "["].includes(sign) || unary || (t.text === "(" && before?.kind !== "keyword" && before?.kind !== "sign") || (t.text === "(" && ["CAST", "TRY_CAST"].includes(before?.up)) || (t.text === "]");
    out += `${fresh || tight || !before ? "" : " "}${t.kind === "keyword" ? t.up : t.text}`;
    fresh = false;
    if (t.text === "(") {
      const inner = ["SELECT", "WITH", "FROM"].includes(next?.up);
      levels.push({ select: inner, indent: level.indent + (level.select ? 1 : 0), part: "" });
      if (inner) line(level.indent + 1);
    } else if (level.select && level.part === "SELECT") {
      // Several columns stand under each other.
      if (["SELECT", "DISTINCT"].includes(t.up) && next?.up !== "DISTINCT" && next?.text !== "(" && several(all, i)) line(level.indent + 1);
      else if (t.text === ",") line(level.indent + 1);
    }
  });
  return out.trimEnd();
}
function several(all, i) {
  for (let depth = 0, k = i + 1; k < all.length; k++) {
    const { text, up } = all[k];
    if (text === "(") depth += 1;
    else if (text === ")" && --depth < 0) return false;
    else if (depth === 0 && text === ",") return true;
    else if (depth === 0 && NEW_LINE.has(up)) return false;
  }
  return false;
}
