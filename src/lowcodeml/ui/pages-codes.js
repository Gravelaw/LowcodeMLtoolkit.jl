// What the values of a column mean, and names for codes: "Phase III" where the table holds 3. Charts and tables say the name, every calculation keeps the code.
import { bars } from "./charts.js";
import { button, checkbox, closer, dialog, field, fold, form, h, input, list, namesRows, notice, picks, plural, select, table, tick, toast, upload, isType } from "./core.js";

/** The names of a column, from code to name, or undefined. */
export const namesOf = (app, name, column) => {
  const names = app.view.codes?.[name]?.[column]?.names;
  return names && Object.keys(names).length ? names : undefined;
};

const KIND_WORDS = { steps: "steps in an order", labels: "labels", yes_no: "yes or no", amounts: "an amount", counts: "a count" };
const REASON_WORDS = { not_known: "not known", refused: "refused", not_applicable: "does not apply" };

/** What somebody said that a column means, in a few words, or undefined. */
export const meaningOf = (app, name, column) => {
  const entry = app.view.codes?.[name]?.[column];
  return entry?.said ? KIND_WORDS[entry.kind] : undefined;
};

/** The values that stand for a blank, and why, in a few words, or undefined. */
export const reasonsOf = (app, name, column) => {
  const entry = app.view.codes?.[name]?.[column], reasons = Object.entries(entry?.reasons ?? {});
  return reasons.length ? reasons.map(([code, why]) => `${entry.names?.[code] ?? code}: ${REASON_WORDS[why]}`).join(", ") : undefined;
};

/** What a preparation of a run says about the meaning of columns, apart from the rest of it. */
export function withoutMeanings(prep) {
  if (!prep?.columns) return { prep, ways: {} };
  const ways = {}, columns = {};
  for (const [c, { meaning, order, steps, ...rest }] of Object.entries(prep.columns)) {
    if (meaning) ways[c] = steps ?? meaning;
    if (Object.keys(rest).length) columns[c] = rest;
  }
  return { prep: { ...prep, columns }, ways };
}

/** For the Model page: a line for each column with a meaning, and how this training reads it. `ways` are those of an earlier run. */
export function meaningChoices(app, name, columns, ways = {}) {
  const known = app.view.codes?.[name] ?? {}, changed = {};
  const lines = columns.filter((c) => known[c]?.said && ["steps", "labels", "yes_no"].includes(known[c].kind)).map((c) => {
    const { kind } = known[c], steps = kind === "steps", usual = steps ? "steps" : "labels", whole = isType(app.view.tables[name].types[c], "whole");
    const options = [...(steps ? [["steps", "Steps, in their order"], ["place", "Steps, as one number: 1, 2, 3"]] : []), ["labels", "Labels, each by itself"], ...(whole ? [["number", "The code as a number"]] : [])];
    const was = options.some(([way]) => way === ways[c]) ? ways[c] : usual;
    if (was !== usual) changed[c] = was;
    return field(c, select(options, was, (way) => (way === usual ? delete changed[c] : (changed[c] = way))));
  });
  // Nobody said it yet, so it is only a guess, and the model reads the numbers.
  const guessed = columns.filter((c) => known[c] && !known[c].said && ["steps", "labels", "yes_no"].includes(known[c].kind) && isType(app.view.tables[name].types[c], "whole")).map((c) =>
    notice("info", `${c}: probably ${KIND_WORDS[known[c].kind]}. That is a guess, so the model reads its codes as numbers.`, button(`What ${c} means`, () => openNames(app, name, c), "text")));
  const node = lines.length || guessed.length ? fold("What columns mean", lines.length > 0 && h("small", null, "Models follow what you said on the Data page. Here you can change it for this run. Trees split steps along their order; other models get a column for each."), lines, guessed) : null;
  if (node && Object.keys(changed).length) node.open = true;
  return { node, read: (chosen) => {
    const asked = Object.fromEntries(Object.entries(changed).filter(([c]) => chosen.includes(c)));
    return Object.keys(asked).length ? { meanings: asked } : {};
  } };
}

/** What a column says about itself, such as the question of a survey, or undefined. */
export const titleOf = (app, name, column) => app.view.codes?.[name]?.[column]?.title || app.view.titles?.[name]?.[column] || undefined;
/** The same as small words below the name of a column. */
export const saidOf = (app, name, column) => ((title) => title && h("small", { class: "said" }, title))(titleOf(app, name, column));

/** Whether a column can hold codes. `f` are its facts. The server has the last word. */
export const mayName = (app, name, f) => (namesOf(app, name, f.name) || (f.unique > 1 && f.unique <= 200 && !isType(f.type, "decimal"))) && isType(f.type, "whole", "label", "text") && app.view.tables[name].roles[f.name] !== "id" && !namesRows(f.name);

/** "1 First", "1, First", "1 = First" and a tab between them all mean the same. A line that is no code of the list is said. */
function pasted(text, codes) {
  const out = new Map(), odd = [];
  for (const line of text.split("\n").map((l) => l.trim()).filter(Boolean)) {
    const code = [...codes].sort((a, b) => b.length - a.length).find((c) => line.startsWith(c) && /^\s*[\s,;:=|]/.test(line.slice(c.length)));
    const said = code === undefined ? "" : line.slice(code.length).replace(/^[\s,;:=|]+/, "").trim();
    said ? out.set(code, said) : odd.push(line);
  }
  return { out, odd };
}

/** What each meaning changes, in one line. The words of the choices come from the server. */
const HINTS = {
  steps: "Charts keep the order, and tests compare ranks. Trees split along the order.",
  labels: "One bar each, compared by shares. A model learns each one by itself.",
  yes_no: "You say which one is the yes. It comes last in charts.",
  amounts: "Averages and a histogram. A model reads 3 as three times 1.",
  counts: "Whole numbers from 0, such as visits. A model reads them as numbers.",
};
const NUMBERS = ["amounts", "counts"];

/** The dialog that says what a column means: its kind, the order and the names of its values. `done` runs after saving. */
export async function openNames(app, name, column, done = () => app.reload()) {
  const r = await app.act("codes", { table: name, column }), words = !isType(app.view.tables[name].types[column], "whole");
  const title = input(r.title, { maxlength: 200 }), boxes = new Map(r.codes.map((c) => [c.code, input(c.name, { "aria-label": `Name of ${c.code}`, maxlength: 200, oninput: () => picture() })]));
  let kind = r.kind, { middle, compared } = r, more = false, lines = r.codes.filter((c) => !c.reason), blank = r.codes.filter((c) => c.reason), moved = r.ordered;
  const also = r.alike.map((c) => [c, checkbox()]);
  const list_ = h("textarea", { rows: 4, spellcheck: "false" }), said = h("small", { role: "status" }), place = h("div"), drawn = h("div");
  const take = button("Fill in the names", () => {
    const { out, odd } = pasted(list_.value, [...boxes.keys()]);
    for (const [code, text] of out) boxes.get(code).value = text;
    said.textContent = `${plural(out.size, "name")} filled in.${odd.length ? ` Not understood: ${odd.slice(0, 3).join("; ")}.` : ""}`;
    picture();
  });
  const called = (code) => boxes.get(code).value.trim() || code;
  const picture = () => {
    for (const b of place.querySelectorAll("[data-by]")) b.setAttribute("aria-label", `Move ${called(b.dataset.code)} ${b.dataset.text}`);
    const rows = lines.filter((c) => c.rows).slice(0, 12).map((c) => ({ label: called(c.code), value: c.rows }));
    const away = Object.entries(r.reasons).map(([why, text]) => [blank.filter((c) => c.reason === why).reduce((n, c) => n + c.rows, 0), text.toLowerCase()]).filter(([n]) => n);
    drawn.replaceChildren(...[h("h3", null, "Your column like this"), NUMBERS.includes(kind) ? h("p", null, `Its values stay numbers, from ${lines[0]?.code} to ${lines.at(-1)?.code}.`) : bars(`Rows of ${column}`, rows), away.length > 0 && h("small", null, `Left out as blanks: ${away.map(([n, text]) => `${n.toLocaleString("en-US")} ${text}`).join(", ")}.`)].filter(Boolean));
  };
  const swap = (i, by) => {
    [lines[i], lines[i + by]] = [lines[i + by], lines[i]];
    moved = true;
    draw();
    const again = place.querySelectorAll("tbody tr")[i + by], wanted = again.querySelector(`[data-by="${by}"]`);
    (wanted.disabled ? again.querySelector("button:not(:disabled)") : wanted)?.focus();
    said.textContent = `${lines[i + by].code} is now number ${i + by + 1} of ${lines.length}.`;
  };
  const arrow = (c, by, text) => button(by < 0 ? "↑" : "↓", () => swap(lines.indexOf(c), by), "small", { "data-by": by, "data-code": c.code, "data-text": text, disabled: !lines[lines.indexOf(c) + by] });
  // A value with a reason is a blank, so it leaves the order and stands below the others.
  const countsAs = (c) => select([["", "A value"], ...Object.entries(r.reasons)], c.reason ?? "", (why) => {
    if (!why && c.reason) [blank, lines] = [blank.filter((b) => b !== c), [...lines, c]];
    if (why && !c.reason) [lines, blank] = [lines.filter((b) => b !== c), [...blank, c]];
    c.reason = why || undefined;
    back();
    place.querySelector(`select[aria-label="${CSS.escape(`${c.code} counts as`)}"]`)?.focus();
  }, { "aria-label": `${c.code} counts as` });
  /** What only some charts and tests ask for. */
  const choices = (steps) => {
    const one = (label, hint, nobody, from, now, keep) => field(label, select([["", nobody], ...from.map((c) => [c.code, called(c.code)])], from.some((c) => c.code === now) ? now : "", keep), hint);
    const node = fold("More",
      steps && lines.length > 2 && one("In the middle", "A chart of answers leans to both sides of it.", "By itself", lines.slice(1, -1), middle, (code) => { middle = code; }),
      one("Compared with", "Regressions and comparisons of two groups measure the others against it.", "By itself: placebo, control or the most common", lines, compared, (code) => { compared = code; }));
    node.open = more;
    node.addEventListener("toggle", () => { more = node.open; });
    return node;
  };
  const draw = () => {
    const steps = kind === "steps" && lines.length > 1, two = kind === "yes_no" && lines.length === 2;
    place.replaceChildren(...[
      table([
        steps && { key: "order", label: "Order", render: (c) => !c.reason && h("span", { class: "row" }, arrow(c, -1, "up"), arrow(c, 1, "down")) },
        { key: "code", label: words ? "Value" : "Code", head: true }, { key: "rows", label: "Rows", num: true, render: (c) => c.rows.toLocaleString("en-US") },
        { key: "box", label: "Name", render: (c) => boxes.get(c.code) },
        { key: "reason", label: "Counts as", render: countsAs },
      ], [...lines, ...blank], { label: `Values of ${column}` }),
      steps && h("div", { class: "row" }, h("small", null, "From the lowest at the top to the highest."), button("Turn round", () => { lines.reverse(); moved = true; draw(); }, "text")),
      two && field("The yes", select(lines.map((c) => [c.code, called(c.code)]), lines[1].code, (code) => { if (lines[0].code === code) lines.reverse(); moved = true; draw(); })),
      !NUMBERS.includes(kind) && lines.length > 1 && choices(steps),
      said,
      kind === "yes_no" && !two && notice("warn", `${column} has ${plural(lines.length, "value")}. Yes or no needs exactly two.`),
    ].filter(Boolean));
    picture();
  };
  const back = () => { // numbers have an order of their own until somebody changes it
    if (!moved && !words) lines.sort((a, b) => a.code - b.code);
    draw();
  };
  const save = async () => {
    if (kind === "yes_no" && lines.length !== 2) throw new Error(`Yes or no needs exactly two values, and ${column} has ${lines.length}.`);
    const names = Object.fromEntries([...boxes].map(([code, box]) => [code, box.value.trim()]).filter(([, text]) => text));
    const order = (kind === "steps" && (moved || words)) || kind === "yes_no" ? lines.map((c) => c.code) : [], holds = (code, among) => (among.some((c) => c.code === code) ? code : ""), given = { names, kind, order, middle: kind === "steps" ? holds(middle, lines.slice(1, -1)) : "", compared: NUMBERS.includes(kind) ? "" : holds(compared, lines), reasons: Object.fromEntries(blank.map((c) => [c.code, c.reason])) };
    const columns = [column, ...also.filter(([, box]) => box.checked).map(([c]) => c)];
    // The other columns have the same values. Their title is their own.
    const { notes = [] } = await app.act("name_codes", { table: name, names: Object.fromEntries(columns.map((c) => [c, c === column ? { ...given, title: title.value.trim() } : given])), revision: app.view.revision });
    close();
    toast(`Saved for ${columns.join(", ")}: ${r.kinds[kind].toLowerCase()}. ${blank.length ? `${plural(blank.length, "value")} now ${blank.length === 1 ? "counts as a blank" : "count as blanks"}.` : "The values in the table stay as they are."} New models follow the meaning.${notes.map((n) => ` ${n}`).join("")}`);
    await done();
  };
  const forget = async () => {
    await app.act("name_codes", { table: name, names: { [column]: null }, revision: app.view.revision });
    close();
    toast(`${column} has no meaning and no names any more.`);
    await done();
  };
  const kinds = picks("It holds", "meaning", Object.entries(r.kinds).filter(([k]) => !words || !NUMBERS.includes(k)).map(([k, text]) => [k, text, HINTS[k]]), kind, (k) => { kind = k; back(); });
  back();
  const { close } = dialog(`What ${column} means`, form("Save", save,
    !r.said && h("p", null, r.named ? "Charts use these names already. Models follow the meaning once you save it here." : "This is a suggestion from the values. Nothing follows it before you save."),
    h("div", { class: "pair meaning" }, h("div", { class: "form" }, kinds.node), h("div", { class: "form" }, place, drawn)),
    h("details", null, h("summary", null, "Paste a list of names"), h("div", { class: "folded" }, field("One value with its name in each line", list_, "Such as: 3, Phase III"), h("div", { class: "row" }, take))), 
    field("Title of the column", title, "What the column is called in full. It may stay empty."),
    also.length > 0 && h("fieldset", null, h("legend", null, "The same for other columns with these values"), also.map(([c, box]) => tick(c, box)))),
  [closer("Cancel"), r.named && (() => button("Take the meaning away", forget, "text"))].filter(Boolean));
}

/** Names for many columns at once from a file: first what does not fit, then what will be named. */
export function openNamesFile(app, name, done = () => app.reload()) {
  const file = h("input", { type: "file", accept: ".csv,.tsv,.txt,.xlsx" }), found = h("div", { role: "status" });
  let key = null;
  const look = async (say) => {
    found.replaceChildren();
    const sent = await upload(app.id, file.files[0], say);
    if (!sent) return;
    const r = await app.act("names_from_file", { table: name, upload: sent.upload });
    key = Object.keys(r.named).length ? sent.upload : null;
    found.replaceChildren(...[r.left_out.length > 0 && notice("warn", `${plural(r.left_out.length, "column")} of the file ${r.left_out.length === 1 ? "does" : "do"} not fit and will be left out.`, list(r.left_out.slice(0, 20).map((i) => i.why)), r.left_out.length > 20 && h("p", null, `And ${r.left_out.length - 20} more.`)),
      key ? h("p", null, `${plural(Object.keys(r.named).length, "column")} will get names: ${Object.keys(r.named).slice(0, 8).join(", ")}${Object.keys(r.named).length > 8 ? " and more" : ""}.`) : h("p", null, "Nothing in this file fits the table.")].filter(Boolean));
    go.textContent = key ? "Save the names" : "Read the file";
  };
  const body = form("Read the file", async (say) => {
    if (key) {
      const r = await app.act("names_from_file", { table: name, upload: key, save: true });
      close();
      toast(`${plural(Object.keys(r.named).length, "column")} now ${Object.keys(r.named).length === 1 ? "has" : "have"} names.`);
      return done();
    }
    if (!file.files.length) throw Object.assign(new Error("Choose a file first."), { control: file });
    await look(say);
  }, field("File with names", file, "A table with the columns column, code and name, or a data dictionary of REDCap."), found);
  const go = body.querySelector("button.main");
  file.addEventListener("change", () => { key = null; go.textContent = "Read the file"; found.replaceChildren(); });
  const { close } = dialog(`Names for the codes of ${name}`, body, [closer("Cancel")]);
}

/** Below a chart whose labels are only numbers. */
export const askNames = (app, name, columns, done) => columns?.length > 0 && h("div", { class: "row" }, h("small", null, `The numbers of ${columns.join(" and ")} have no names.`), columns.map((c) => button(columns.length > 1 ? `Name those of ${c}` : "Name them", () => openNames(app, name, c, done), "text")));
