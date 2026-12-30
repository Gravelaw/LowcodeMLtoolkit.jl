// A file before it is added: its first rows, a list with the type under each name, questions where there is doubt.
import { button, checkbox, dayAndClock, field, fitting, fold, follow, h, inList, input, inWords, isType, kindOfType, notice, num, plural, post, problem, progress, select, table, tell, tick, typeGroups, typeWords, upload, url, writtenAs, zoneOf } from "./core.js";
import { oneStop } from "./keys.js";

const SIGNS = [[",", "Comma"], [";", "Semicolon"], ["\t", "Tab"], ["|", "Vertical bar"], [" ", "Space"]];
const LETTERS = [["utf-8", "UTF-8"], ["cp1252", "Western European"], ["cp1250", "Central European"], ["cp1251", "Cyrillic"], ["cp932", "Japanese"], ["utf-16", "UTF-16"]];
const wordFor = (list, value) => (list.find(([v]) => v === value)?.[1] ?? String(value)).replace(/^[A-Z](?=[a-z])/, (c) => c.toLowerCase());
const letters = (code) => LETTERS.find(([v]) => v === code)?.[1] ?? code;
const COLUMNS = 100; // more names than this make the lists slow, and nobody reads them here
const TEXT = ["csv", "tsv", "txt"], BOOKS = ["xlsx", "xls", "xlsm", "xlsb", "ods"], STATISTICS = ["sav", "zsav", "por", "sas7bdat", "xpt", "dta"], DATABASES = ["sqlite", "sqlite3", "db", "duckdb", "ddb"];
const kindOf = (label) => label.toLowerCase().replace(/\.gz$/, "").split(".").at(-1);
/** What the parts of a file are called. */
export const partsOf = (label) => (BOOKS.includes(kindOf(label)) ? "sheet" : DATABASES.includes(kindOf(label)) ? "table" : "file");

/** A question about a file: what is asked, what that means, and the answers with the settings that they stand for. */
function asked({ code, text, details, setting }, label) {
  const [first = {}, ...rows] = details ?? [], few = first.lines === 1 ? "it" : "them", these = first.lines === 1 ? "this line" : `these ${num(first.lines ?? 0)} lines`;
  const listed = (names) => names.slice(0, 6).join(", ") + (names.length > 6 ? " …" : "");
  const other = () => select([["", "Another row…"], ...rows.map((r) => [r.row, `Row ${r.row}: ${listed(r.cells.filter(Boolean)) || "empty"}`]), ["0", "The file has no names"]], "", null, { "aria-label": `Row with the column names in ${label}` });
  if (code === "title_rows") return { title: `Are the names in row ${first.header_row}?`, words: `${label} seems to begin with a title.`, answers: [[`Yes, use row ${first.header_row}`, setting]], other: other(), told: (row) => ({ header_row: Number(row) }) };
  if (code === "two_rows") return { title: `Do the names stand in two rows, ${first.header_row} and ${first.header_row + 1}?`, words: "Shown below as one name each.", answers: [["Yes, join them", setting], [`No, only row ${first.header_row}`, { header_row: first.header_row, name_rows: 1 }], [`No, only row ${first.header_row + 1}`, { header_row: first.header_row + 1, name_rows: 1 }]] };
  if (code === "names_or_data") return { title: "Are these the names of the columns?", words: `${listed(first.first_row ?? [])}. They look like the first row of data.`, answers: [["No, they are data", { header_row: 0 }], ["Yes, they are names", { header_row: 1 }]] };
  if (code === "separator") return { title: `Is the ${wordFor(SIGNS, first.separator)} the separator?`, words: "It stands equally often in every line.", answers: [[`Yes, the ${wordFor(SIGNS, first.separator)}`, setting], [`No, the ${wordFor(SIGNS, first.now)}`, { separator: first.now }]] };
  if (code === "encoding") return { title: "Which one is written right?", words: "The file does not say which letters it uses.", answers: details.map((d) => [`${d.reads} (${letters(d.encoding)})`, { encoding: d.encoding }]) };
  const columns = (details ?? []).map((d) => d.column), as = (type) => ({ types: Object.fromEntries(details.map((d) => [d.column, type ?? d.now])) });
  if (code === "day_or_month") return { title: `Does the day or the month come first in ${listed(columns)}?`, words: `${first.value} can be both.`, answers: [["Day first", as("date_dmy")], ["Month first", as("date_mdy")], ["Keep it as text", as()]] };
  if (code === "thousands") return { title: `Does the dot in ${listed(columns)} separate thousands?`, words: `${first.value} is read with a decimal point now.`, answers: [["No, it is a decimal point", "number"], ["Yes, thousands", "amount_comma"]].sort((a, b) => first.types.indexOf(a[1]) - first.types.indexOf(b[1])).map(([words, type]) => [words, as(type)]) };
  if (code === "commas") return { title: `Does the comma in ${listed(columns)} separate thousands?`, words: `${first.value} is read with a decimal comma now.`, answers: [["No, it is a decimal comma", as("amount_comma")], ["Yes, thousands", as("amount")]] };
  // The setting in brackets is for those who type commands; here the answers stand below.
  const said = text.replace(/ Say what to do:.*?\)\. /, " ").replace(/ Leave (it|them) out \(.*?\), or correct the file\./, "").replace(/ \((?:short|long)_lines = \w+\)/g, "");
  if (code === "short_lines") return { title: `Leave out ${these}?`, words: said, answers: [[`Leave ${few} out`, { short_lines: "leave_out" }], [`Keep ${few}, with blanks at the end`, { short_lines: "keep" }]] };
  if (code === "long_lines") return { title: `Leave out ${these}?`, words: `${said} Or correct the file and choose it again.`, answers: [[`Leave ${few} out`, { long_lines: "leave_out" }]] };
  return null;
}
/** Whether a refusal is a question that `asked` can put. */
export const canAsk = (error) => ["title_rows", "two_rows", "names_or_data", "separator", "encoding", "short_lines", "long_lines"].includes(error.code);

/**
 * The preview of one file. `file` has a label and a source: { upload: File or key } or { root, file }. `app` gives the
 * types there are, `around` what the dialog knows: like() names the table whose layout counts, same(code) the other files
 * with this question, changed() draws the dialog again, free(name) makes a table name.
 */
export function preview(file, app, project, around) {
  const node = h("div", { class: "look form" }), going = progress(), label = file.label, kind = kindOf(label);
  const view = { node, chosen: {}, types: {}, parts: [], seen: null, error: null, fits: null, cancel: null, sql: "" };
  let turn = 0, joins = false, lately = null, waits = null, sending = null, shown = null, settingsOpen = false, refused = null, idle = true;

  // ---- reading

  /** Send the file if it is still on this computer. False when somebody cancelled. */
  async function sent(say) {
    if (!(file.source.upload instanceof Blob)) return typesSent(say);
    try {
      const done = await (sending ??= upload(project, file.source.upload, (text, cancel, share) => {
        view.cancel = cancel;
        say(text, cancel, share);
      }));
      if (done) file.source = { upload: done.upload };
      return Boolean(done) && typesSent(say);
    } finally {
      sending = view.cancel = null;
    }
  }
  /** Send the file with the types that belongs to this one, if there is one. */
  async function typesSent(say) {
    const types = file.beside;
    if (!types) return true;
    file.beside = null;
    const done = await upload(project, types, say, file.source.upload);
    if (!done) file.beside = types;
    return Boolean(done);
  }
  /** Read the file again with what is chosen now. The last call wins. */
  view.read = (say = going.say) => {
    const mine = (turn += 1);
    refused = view.fits = view.more = null;
    idle = false;
    return (waits = (async () => {
      node.setAttribute("aria-busy", "true");
      if (!node.contains(going.node)) node.prepend(going.node);
      try {
        if (!(await sent(say))) return void (idle = true);
        if (mine !== turn) return void (await waits);
        const first = file.first ?? file.source;
        const asks = () => ({ ...first, ...view.chosen, ...(shown && !view.chosen.sql ? { sheet: shown } : {}), types: view.types, like: around.like() });
        let seen = await post(`projects/${url(project)}/look`, asks());
        if (mine !== turn) return void (await waits);
        if (seen.job) {
          seen = (await follow(project, seen.job, `Look into ${label}`, (text, cancel, share) => {
            view.cancel = cancel;
            say(text, cancel, share);
          })).result;
          view.cancel = null;
        }
        if (mine !== turn) return void (await waits);
        if (!seen) return void (idle = true);
        const better = seen.misfits[lately]?.written; // the list names a type, and the file writes it in another way
        if (better) view.types[lately] = better;
        lately = null;
        if (better) return void (await view.read(say));
        [view.seen, view.error] = [seen, null];
        inside(seen.parts);
      } catch (error) {
        if (mine === turn) view.error = error;
      } finally {
        if (mine === turn) {
          say("");
          node.removeAttribute("aria-busy");
          draw();
          around.changed();
        }
      }
    })());
  };
  /** Everything is read, as far as it can be. */
  view.settled = async (say) => {
    if (!waits || idle || view.error?.code === "offline") view.read(say);
    await waits;
    return !idle;
  };
  /** The questions that still need an answer. */
  view.open = () => [...(refused ? [refused] : []), ...(view.seen?.questions ?? [])];
  /** A question that only the whole file could raise, or a reason why it was not added. */
  view.refuse = (error) => {
    view.fits = error.code === "misfits" ? fitting(error) : null;
    refused = canAsk(error) ? { code: error.code, text: error.message, details: error.details, setting: error.details?.[0] } : null;
    view.error = view.fits || refused ? null : error;
    draw();
  };
  /** Something else to say about this file, such as parts of a folder that are not alike. */
  view.put = (more) => {
    view.more = more;
    draw();
  };
  /** Take the first answer to a question that several files have. */
  view.agree = (code) => {
    const q = view.open().find((o) => o.code === code);
    return view.answer(asked(q, label).answers[0][1]);
  };
  view.answer = (settings) => {
    const { types, ...rest } = settings;
    Object.assign(view.chosen, rest);
    Object.assign(view.types, types);
    return view.read();
  };

  // ---- what is inside

  function inside(found) {
    if (!found?.length || view.parts.length) return;
    // Parts of one layout belong together. Otherwise nobody knows, and the first one is a beginning.
    const alike = found.every((p) => p.columns === found[0].columns);
    for (const [i, p] of found.entries()) {
      const wanted = partsOf(label) === "file" ? p.name.split("/").at(-1).replace(/(\.gz)?$/i, "").replace(/\.[^.]+$/, "") : p.name;
      view.parts.push({ ...p, title: p.name, on: alike || i === 0, name: input(around.free(wanted), { maxlength: 64, "aria-label": `Table name for ${p.name}`, oninput: () => around.changed() }) });
    }
  }
  view.ticked = () => (view.chosen.sql ? [] : view.parts.filter((p) => p.on));
  function partList() {
    const word = partsOf(label), many = view.ticked().length > 1 && !around.together();
    const all = view.parts.every((p) => p.on), box = h("fieldset", { class: "form" }, h("legend", null, `Which ${word}s?`),
      h("ul", { class: "parts" }, view.parts.map((p) => h("li", null,
        h("label", { class: "check" }, checkbox(p.on, { disabled: Boolean(p.done), "data-key": `tick ${p.title}`, onchange: (e) => {
          p.on = e.target.checked;
          draw();
          around.changed();
        } }), h("span", null, p.title, " ", h("small", null, p.done ? `Added, ${plural(p.done.rows, "row")}` : [p.rows != null && plural(p.rows, "row"), p.columns != null && plural(p.columns, "column")].filter(Boolean).join(", ")))),
        many && p.on && !p.done && p.name,
        button("Show", () => {
          shown = p.title;
          view.read();
        }, "text", { "aria-label": `Show ${p.title}`, "aria-pressed": String(view.seen?.settings.sheet?.value === p.title), "data-key": `show ${p.title}` })))),
      view.parts.length > 3 && h("div", { class: "row" }, button(all ? "Choose none" : `Choose all ${num(view.parts.length)}`, () => {
        for (const p of view.parts) if (!p.done) p.on = !all;
        draw();
        around.changed();
      }, "text", { "data-key": "all parts" })));
    return box;
  }

  // ---- questions

  function questionNode(q) {
    const a = asked(q, label), more = around.same(q.code);
    if (!a) return notice("warn", q.text);
    const answers = a.answers.map(([words, settings], i) => button(words, () => view.answer(settings), "", { "data-key": `answer ${i}` }));
    if (a.other) a.other.onchange = () => a.other.value !== "" && view.answer(a.told(a.other.value));
    if (a.other) a.other.dataset.key = "answer other";
    return h("div", { class: "notice warn", role: "group", "aria-label": a.title }, h("p", null, h("b", null, a.title), " ", a.words, " Nothing was added yet."),
      h("div", { class: "row" }, answers, a.other, more.length > 0 && button(`The first answer for all ${more.length + 1} files`, () => {
        for (const one of more) one.agree(q.code);
        return view.agree(q.code);
      }, "text")));
  }

  // ---- settings

  function settings() {
    const inner = kind === "zip" ? kindOf(shown ?? view.seen?.settings.sheet?.value ?? "") : kind;
    const how = view.seen?.settings ?? {}, text = TEXT.includes(inner), book = BOOKS.includes(inner), db = DATABASES.includes(inner), statistics = STATISTICS.includes(inner);
    if (!text && !book && !db && !statistics) return null;
    const set = (key, value) => {
      if (value === "" || value == null) delete view.chosen[key];
      else view.chosen[key] = value;
      return view.read();
    };
    const pick = (key, words, options, as = "As found") => {
      const found = how[key]?.how !== "chosen" && how[key] ? `${as}: ${wordFor(options, how[key].value)}` : as;
      return field(words, select([["", found], ...options], view.chosen[key] ?? "", (v) => set(key, v), { "data-key": key }));
    };
    const number = (key, words, hint, value = view.chosen[key] ?? "") => {
      const node_ = input(value, { type: "number", min: 0, placeholder: how[key]?.value ?? "", "data-key": key, onchange: () => set(key, node_.value === "" ? null : Number(node_.value)) });
      return field(words, node_, hint);
    };
    const sql = h("textarea", { rows: 2, class: "mono", "data-key": "sql", onchange: () => {
      shown = null;
      set("sql", sql.value.trim());
    } });
    sql.value = view.chosen.sql ?? "";
    const others = around.others().filter((o) => o.kind === kind), mine = ["header_row", "name_rows", "skip_below", "separator", "encoding", "quote", "comment", "short_lines", "long_lines"].filter((k) => view.chosen[k] != null);
    const one = fold("Settings of the file", ...(db ? [field("Read with an SQL query instead", sql, "Leave this empty to choose tables above.")] : statistics ? [
      pick("missing_codes", 'Codes that mean "no answer"', [["blank", "Make them blank"], ["keep", "Keep them as codes"]], "Make them blank"),
      inner === "sas7bdat" && h("p", null, h("small", null, how.catalog ? "The names for codes come from the .sas7bcat file." : "SAS keeps the names for codes in a .sas7bcat file. Choose it too, and they come along.")),
    ].filter(Boolean) : [
      number("header_row", "Row with the column names", "0 means that the file has no names."),
      field("The names stand in", select([["", "One row"], ["2", "Two rows, joined"]], view.chosen.name_rows === 2 || how.name_rows?.value === 2 ? "2" : "", (v) => set("name_rows", v ? 2 : 1), { "data-key": "name_rows" })),
      number("skip_below", "Rows below the names that are no data", "For example a row with units."),
      text && pick("separator", "Values are separated by", SIGNS),
      text && pick("encoding", "Letters", LETTERS),
      text && pick("quote", "Sign around texts", [['"', 'Double quotes "'], ["'", "Single quotes '"], ["none", "None"]]),
      text && field("Leave out lines that begin with", input(view.chosen.comment ?? "", { maxlength: 1, "data-key": "comment", onchange: (e) => set("comment", e.target.value) }), "One sign, such as #."),
      text && pick("short_lines", "Lines with fewer values than names", [["leave_out", "Leave them out"], ["keep", "Keep them, with blanks at the end"]], "Ask when there are many"),
      text && pick("long_lines", "Lines with too many values", [["leave_out", "Leave them out"]], "Ask"),
      others.length > 0 && mine.length > 0 && h("div", { class: "row" }, button(`Use these settings for all ${others.length + 1} files`, () => {
        for (const o of others) o.answer(Object.fromEntries(mine.map((k) => [k, view.chosen[k]])));
        tell(`The settings hold for ${others.length + 1} files now.`);
      })),
    ].filter(Boolean)));
    one.open = settingsOpen;
    one.addEventListener("toggle", () => { settingsOpen = one.open; });
    return one;
  }

  // ---- rows and types

  function rowsNode() {
    const seen = view.seen, columns = seen.columns.slice(0, COLUMNS);
    const numeric = (t) => isType(t, "whole", "decimal");
    const box = table(columns.map((c) => ({ key: c.name, num: numeric(c.type), render: (r) => (r[c.name]?.raw != null ? h("span", { class: "bad" }, String(r[c.name].raw)) : typeof r[c.name] === "boolean" ? (r[c.name] ? "yes" : "no") : r[c.name] == null ? "" : c.names?.[r[c.name]] ? `${c.names[r[c.name]]} (${r[c.name]})` : String(r[c.name])) })), seen.rows, { label: `First rows of ${shown ?? label}` });
    const kinds = columns.map((c) => {
      const mine = view.types[c.name] != null, out = c.type === "leave_out", ways = out ? [] : writtenAs(c.type);
      const take = (t) => {
        if (t === c.found && !around.like()) delete view.types[c.name];
        else view.types[c.name] = t;
        return view.read();
      };
      return h("td", { class: mine ? "changed" : "" }, select([...typeGroups(), ["leave_out", "Leave out"]], out ? c.type : inList(c.type), (t) => {
        lately = c.name;
        return take(!around.like() && t !== "leave_out" && inList(c.found) === t ? c.found : t);
      }, { "aria-label": `Type of ${c.name}`, "data-key": `type ${c.name}` }),
      ways.length > 0 && (mine || kindOfType(c.type).base !== c.type) && select(ways, c.type, take, { "aria-label": `How ${c.name} is written`, "data-key": `written ${c.name}` }),
      zoneOf(c.type) && h("small", null, `in ${zoneOf(c.type).replaceAll("_", " ")}`));
    });
    const heads = box.querySelectorAll("thead th");
    columns.forEach((c, i) => c.title && heads[i].append(h("small", { class: "said" }, c.title)));
    const row = h("tr", { class: "kinds" }, kinds);
    box.querySelector("thead").append(row);
    box.append(oneStop(row, { lines: () => kinds, label: `Types of ${shown ?? label}`, each: "columns", name: (cell) => columns[kinds.indexOf(cell)].name, beside: true }));
    return box;
  }
  /** A date and a time of day in two columns, which a forecast needs in one. A table that is there already keeps its own columns. */
  const apart = () => {
    const pair = around.like() || !view.seen ? null : dayAndClock(view.seen.columns.map((c) => ({ name: c.name, type: c.found === "time" ? c.found : c.type })));
    return pair && !view.seen.columns.some((c) => c.name === `${pair.day}_with_time`) ? pair : null;
  };
  /** The pair to make one column of, when somebody ticked that. */
  view.joined = () => (joins ? apart() : null);
  function together() {
    const pair = apart();
    return pair && h("div", { class: "notice beside" }, tick(`Also make one column of ${pair.day} and ${pair.clock}`, checkbox(joins, { "data-key": "one moment", onchange: (e) => {
      joins = e.target.checked;
      if (!joins || view.types[pair.clock] == null) return undefined;
      delete view.types[pair.clock]; // it has to stay a time of day
      return view.read();
    } })), h("small", null, `${pair.day}_with_time has the date and the time as one moment. A forecast by the hour needs that.`));
  }
  const examples = (rows) => rows.map((r) => `"${String(r.value).trim().slice(0, 40)}"`).join(", ");
  function below() {
    const seen = view.seen, out = Object.entries(seen.misfits).map(([c, f]) => h("p", { class: "bad" }, `${num(f.count)} of the ${plural(f.of, "value")} of ${c} that were read ${f.count === 1 ? "does" : "do"} not fit the type ${typeWords(seen.columns.find((x) => x.name === c).type)}, for example ${examples(f.examples)}.`));
    if (seen.columns.length > COLUMNS) out.push(h("p", null, h("small", null, `Shows ${COLUMNS} of ${plural(seen.columns.length, "column")}. The types of the others can be changed on the Data page.`)));
    if (file.pasted) out.push(h("p", null, h("small", null, "Excel copies only the digits that it shows. For all of them, choose the file itself.")));
    if (seen.notes.length) out.push(fold(plural(seen.notes.length, "note"), h("ul", null, seen.notes.map((n) => h("li", null, inWords(n))))));
    return out;
  }
  /** Size of the table in words, for the line of the file. */
  view.words = () => {
    const seen = view.seen;
    if (!seen) return "";
    if (view.parts.length > 1) return plural(view.parts.length, partsOf(label));
    return `${seen.rows_in_file == null ? "" : `${seen.exact ? "" : "about "}${plural(seen.exact ? seen.rows_in_file : Number(seen.rows_in_file.toPrecision(2)), "row")}, `}${plural(seen.columns.length, "column")}`;
  };
  view.kind = kind;

  function draw() {
    const key = node.contains(document.activeElement) ? document.activeElement.dataset.key : null, at = node.querySelector(".scroll")?.scrollLeft ?? 0;
    const parts = [going.node];
    if (view.parts.length > 1 && !view.chosen.sql) parts.push(partList());
    if (view.error) parts.push(problem(view.error), view.error.code === "offline" && h("div", { class: "row" }, button("Read it again", () => view.read())));
    if (view.more) parts.push(view.more);
    for (const said of view.seen?.warnings ?? []) parts.push(notice("warn", said));
    if (view.fits) parts.push(notice("warn", `${label} does not fit yet. Nothing was added. Choose what happens to these values, then press the button again.`), view.fits.node);
    parts.push(...view.open().slice(0, 3).map(questionNode));
    if (view.seen && !view.error) parts.push(rowsNode(), together(), ...below());
    else if (idle && !view.error) parts.push(h("div", { class: "row" }, button("Read the file", () => view.read())));
    parts.push(settings());
    node.replaceChildren(...parts.filter(Boolean));
    const scroll = node.querySelector(".scroll");
    if (scroll) scroll.scrollLeft = at;
    if (key) ([...node.querySelectorAll("[data-key]")].find((n) => n.dataset.key === key && !n.disabled) ?? node.querySelector(".notice.warn button") ?? around.onward())?.focus({ preventScroll: true });
  }
  view.draw = draw;
  return view;
}
